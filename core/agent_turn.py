"""Per-execution turn boundaries. A chat never waits for a worker to finish."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace

from . import agent_tasks as ledger

# A listener can see events the host never forwards to the reply hook.
ARRIVAL_TTL = 25
TURN_TTL = 95
_current = ContextVar('agent_inbound', default=())


def arrived(engine, session, user, identity, ttl=ARRIVAL_TTL):
    registry = getattr(engine, 'agent_executors', None)
    if not user or not identity or not hasattr(registry, 'in_session'):
        return ()
    now = time.monotonic()
    tickets = []
    for ex in registry.in_session(session):
        if (ex.phase not in ('running', 'queued', 'settling', 'reviewing') or not ex.requester
                or user != ex.requester and not engine.is_owner(user)):
            continue
        key = user, identity
        for old, (expires, event) in list(ex.inbound.items()):
            if expires <= now:
                event.set()
                ex.inbound.pop(old)
        if key not in ex.inbound and len(ex.inbound) >= 32:
            continue
        expires, event = ex.inbound.get(key, (0, asyncio.Event()))
        ex.inbound[key] = (max(expires, now + ttl), event)
        tickets.append((ex, key, event))
    return tickets


def release():
    for ex, key, event in _current.get():
        if ex.inbound.get(key, (None, None))[1] is event:
            ex.inbound.pop(key)
        event.set()


@asynccontextmanager
async def handling(engine, session, user, identity):
    token = _current.set(arrived(engine, session, user, identity, TURN_TTL))
    try:
        yield
    finally:
        release()
        _current.reset(token)


async def trace(agent, row, operation, reason, accepted):
    """Log only the verified operation, never the model response or raw user message."""
    if not hasattr(agent, '_log_event'):
        return
    try:
        session = row['session_id']
        state = await agent.load_state(session, cold_start=False)
        await agent._log_event(state, 'agent_control', {
            'task_id': row.get('task_id', ''), 'operation': operation,
            'accepted': accepted, 'reason': str(reason or '')[:160],
        }, origin_session=session, place=session, silent=True)
    except Exception as exc:
        agent._log('warning', f'任务操作留档失败：{type(exc).__name__}')


async def settle(agent, ex, cancelled):
    """Close amendment admission atomically with taking the pending batch."""
    from . import agent_queue
    if ex.phase != 'reviewing':
        ex.phase = 'settling'
    deadline = time.monotonic() + TURN_TTL
    while True:
        async with agent_queue._lock(agent):
            now = time.monotonic()
            pending = [(min(exp, deadline), ev) for exp, ev in ex.inbound.values()
                       if not ev.is_set() and min(exp, deadline) > now]
            change = ex.replacement
            if change and change.expires > now and not change.done.is_set():
                pending.append((change.expires, change.done))
            if not pending or cancelled() or ex.superseded_by:
                ex.phase = 'finishing'
                ex.replacement = None
                batch, ex.pending_inputs = ex.pending_inputs, None
                return batch
            expires, event = min(pending, key=lambda pair: pair[0])
        try:
            await asyncio.wait_for(event.wait(), max(0, expires - time.monotonic()))
        except asyncio.TimeoutError:
            pass


@dataclass
class Replacement:
    """Only a delivered proposal can pause a particular worker at its turn boundary."""
    task_id: str
    expires: float = 0
    done: asyncio.Event = field(default_factory=asyncio.Event)

    def bind(self, registry, ttl):
        ex = registry.active(self.task_id)
        if not ex or ex.phase not in ('running', 'settling') or ex.superseded_by:
            return False
        if ex.replacement is not None and ex.replacement is not self:
            return False
        if self.done.is_set():
            return False
        self.expires = time.monotonic() + ttl
        ex.replacement = self
        return True

    def close(self, registry):
        ex = registry.active(self.task_id)
        if ex and ex.replacement is self:
            ex.replacement = None
        self.done.set()

    def validate(self, agent, tasks):
        ex = agent.agent_executors.active(self.task_id)
        if (not ex or ex.replacement is not self or ex.superseded_by or self.done.is_set()
                or ex.phase not in ('running', 'settling') or self.expires <= time.monotonic()
                or agent._agent_task_control.get(self.task_id, {}).get('cancel')
                or any(t['session_id'] != ex.session_id or ledger.checkpoint_of(t).get('requested_by') != ex.requester
                       for t in tasks)):
            raise ValueError('原任务状态已改变，未替换')
        return ex


async def replan(agent, row, user, text, answer, clarify):
    """Convert one running commission into a new proposal, never a second live order."""
    from . import agent_dispatch, agent_proposal, download_consent
    session = row['session_id']
    win = agent_dispatch.origin_attachments(session, user)
    cp = ledger.checkpoint_of(row)
    ex = agent.agent_executors.active(row['task_id'])
    if (not win or not ex or ex.phase not in ('running', 'settling') or ex.superseded_by
            or ex.replacement or cp.get('autonomous') or cp.get('requested_by') != user
            or cp.get('plan') or cp.get('parent_task_id') or cp.get('retry_of')
            or ex.pending_inputs and ex.pending_inputs.get('items')):
        return await clarify('当前不能直接替换这项任务。说明尚未修改，问清是否另外安排，不自行取消。')
    if answer.get('withhold') is True:
        await agent.db.call('kv_set', ledger.delivery_hold_key(row), True)
    if await agent.db.call('kv_get', ledger.delivery_hold_key(row)):
        cp.update(delivery_policy='withhold', send_files=[], send_requested=False)
        row = dict(row, checkpoint_json=cp)
    original = '\n'.join([cp.get('criteria') or row['goal'], *cp.get('input_notes', []),
                          *(ex.pending_inputs or {}).get('notes', [])])
    pending = download_consent.Pending(replace(win, refs=[], call=None), [[]], [row], '', '',
        at=agent._now(), proposal=True, request=original, replacement=Replacement(row['task_id']))
    state = await agent.load_state(session, cold_start=False)
    try:
        result = await agent_proposal.revise(agent, win, pending, {
            'goal': answer.get('goal'), 'executor': answer.get('executor')}, text, state)
    except Exception as exc:
        win.pending = None
        agent._log('warning', f'任务重新拟案失败：{type(exc).__name__}')
        return await clarify('新方案未能核实，原委托不变，询问需要如何调整。')
    if win.pending:
        await trace(agent, row, 'replan', '新方案待确认，原任务尚未替换', False)
    return result.get('reason') or await clarify('暂时没能形成新方案，原任务没有替换，请确认调整范围。')


async def predecessor(agent, row):
    """Resolve a server-bound successor after the original dialogue has been saved."""
    cp = ledger.checkpoint_of(row)
    old_id = cp.get('continues_from')
    if not old_id or cp.get('worker_turn'):
        return 'ready'
    if agent.agent_executors.active(old_id):
        return 'waiting'
    prior = await agent.db.call('get_agent_task', old_id)
    old = ledger.checkpoint_of(prior)
    if (not prior or prior['session_id'] != row['session_id'] or prior.get('error') != 'superseded'
            or old.get('superseded_by') != row['task_id'] or old.get('requested_by') != cp.get('requested_by')
            or old.get('permission') != cp.get('permission') or old.get('worker_turn') != old_id
            or not old.get('worker_session') or ledger.executor_id_of(prior) != ledger.executor_id_of(row)):
        return 'failed'
    cp.update(worker_turn=old_id, worker_session=old['worker_session'], parent_task_id=old_id)
    row['checkpoint_json'] = json.dumps(cp, ensure_ascii=False)
    return 'ready'
