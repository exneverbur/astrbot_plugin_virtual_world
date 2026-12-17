"""Bounded views of unsubmitted work. A revision is a new validated commission."""
from __future__ import annotations

import json

from . import agent_queue, agent_supervision as supervision, agent_tasks as ledger


def steps(pending):
    rows = []
    for task, indices in zip(pending.tasks, pending.groups, strict=True):
        cp = ledger.checkpoint_of(task)
        plan = cp.get('plan') or {}
        row = dict(goal=task['goal'], executor=ledger.executor_id_of(task),
                   after=plan.get('predecessors'), inputs=indices, files=cp.get('outputs'),
                   intermediate=plan.get('intermediate'), policy=cp.get('delivery_policy'),
                   send_files=cp.get('send_files'), not_before=cp.get('not_before'))
        rows.append({k: v for k, v in row.items() if v})
    return rows


def snapshot(pending):
    view = {'steps': steps(pending)}
    if pending.window.refs:
        view['inputs'] = [r.name for r in pending.window.refs]
    if pending.amendment:
        view['amendment'] = pending.amendment
    return view


def _identity(r):
    return ('id', r.file_id) if r.file_id else (r.message, r.name, r.media, r.url, r.local)


async def revise(engine, win, pending, result, body, state):
    from .engine_components._base import TickOutcome
    from .json_actions import PlannedAction
    from .download_consent import TTL

    first = ledger.checkpoint_of(pending.tasks[0])
    agent = agent_queue._agent(engine)
    goal = supervision.short(result.get('goal'), 1600)
    if (not goal or pending.amendment or pending.revision >= 5 or first.get('retry_of')
            or first.get('parent_task_id') or not agent.agent_action_enabled()
            or not 0 <= engine._now() - pending.at <= TTL
            or not agent.is_enabled(win.session) or engine.temp_ended(win.session)
            or not engine._passes_safety(body) or not engine._passes_safety(goal)
            or not all(t['session_id'] == win.session and ledger.checkpoint_of(t).get('requested_by') == win.user
                       and agent.agent_executors.authorized(t, agent.owner_user_id()) for t in pending.tasks)):
        question = await supervision.notice(engine, win.session, utterance=body,
            recent=await supervision.chat_context(engine, win.session, win.user, state=state),
            fact='未更改或启动任务，请对方重新说明完整要求。')
        return dict(action='clarify', reason=question)

    # Previous numbers keep their meaning; no URL or task ID comes from the model.
    prior = pending.window.refs
    keys = {_identity(ref) for ref in prior}
    win.refs = [*prior, *(ref for ref in win.refs if _identity(ref) not in keys)]
    proceed = supervision.short(result.get('proceed_quote'), 160)
    win.previous_tasks = tuple(pending.tasks)
    win.revision = dict(snapshot(pending), request=pending.request, round=pending.revision + 1,
                        force_confirm=not (proceed and proceed == body.strip() and result.get('minor') is True))
    if pending.replacement:
        win.revision.update(force_confirm=True, replacing=True)
    params = dict(goal=goal, executor=supervision.short(result.get('executor'), 24) or ledger.executor_id_of(pending.tasks[0]),
                  owner_check=any(ledger.checkpoint_of(t).get('owner_check') for t in pending.tasks))
    action = PlannedAction(type=ledger.AGENT_TASK_ACTION_ID, params=params)
    out = TickOutcome(session_id=win.session, requester_user=win.user)
    await agent._run_agent_task(state, out, action, autonomous=False)
    if win.pending:
        if pending.replacement:
            win.pending.replacement = pending.replacement
            head = win.pending.tasks[0]
            cp = ledger.checkpoint_of(head)
            old = await agent.db.call('get_agent_task', pending.replacement.task_id)
            ex = agent.agent_executors.active(pending.replacement.task_id)
            if (old and ex and 'dialogue' in ex.executor.capabilities and
                    ledger.executor_id_of(old) == ledger.executor_id_of(head)):
                cp['continues_from'] = pending.replacement.task_id
                head['checkpoint_json'] = json.dumps(cp, ensure_ascii=False)
        return dict(action='clarify', reason=win.pending.question)
    if getattr(action, '_commitment_created', None):
        return dict(action='answered', ok=True, ack=await supervision.notice(
            engine, win.session, utterance=body, goal=goal,
            recent=await supervision.chat_context(engine, win.session, win.user, state=state),
            fact='按刚才的修改提交了，还没有完成。'))
    return dict(action='clarify', reason='\n'.join(out.said_messages()))


def inherit_limits(contract, tasks):
    """A correction is not permission to send extra files or start earlier."""
    checkpoints = [ledger.checkpoint_of(t) for t in tasks]
    contract['_prior_constraints'] = list(dict.fromkeys(
        text for t in tasks for text in ledger.brief_from_row(t).constraints))
    earliest = max(cp.get('not_before', 0) for cp in checkpoints)
    if earliest:
        contract['not_before'] = max(earliest, contract.get('not_before', 0))
    original = [cp for cp in checkpoints if not cp.get('plan', {}).get('intermediate')]
    if any(cp.get('delivery_policy') in ('withhold', 'only') for cp in original):
        allowed = {f for cp in original if cp.get('delivery_policy') == 'only' for f in cp.get('send_files', [])}
        requested = contract['send_files'] if contract['delivery_policy'] == 'only' else contract['outputs']
        subset = [f for f in requested if f in allowed and contract['send_requested']]
        contract.update(delivery_policy='only' if subset else 'withhold', send_files=subset,
                        send_requested=bool(subset))


def verify_scope(win, tasks, groups):
    """Compare actual worker grants before any download, including on minor edits."""
    previous = win.previous_tasks
    changed = len(tasks) != len(previous) or len(tasks) != 1
    for task in tasks:
        worker = ledger.executor_id_of(task)
        prior = [t for t in previous if ledger.executor_id_of(t) == worker]
        permission = ledger.checkpoint_of(task)['permission']
        if not prior:
            if permission == 'danger-full-access':
                raise ValueError('更换为完全访问执行器需重新发起委托。')
            changed = True
            continue
        if len(previous) == 1 and ledger.checkpoint_of(task).get('outputs') != ledger.checkpoint_of(previous[0]).get('outputs'):
            changed = True
        tools = set(ledger.brief_from_row(task).tools)
        if not any(ledger.checkpoint_of(t)['permission'] == permission and
                   tools.issubset(ledger.brief_from_row(t).tools) for t in prior):
            raise ValueError('执行权限已变化，请重新发起委托。')
    return changed or any(i >= len(win.revision.get('inputs', [])) for group in groups for i in group)
