"""One-shot download consent. No network bodies, tasks or approvals while waiting."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, replace

from . import agent_dispatch, agent_queue, agent_supervision as supervision, agent_tasks as ledger
from . import agent_inputs, attachment_store as store
from .ports import SEND_ACCEPTED, SEND_DELIVERED

ASK_BYTES = 8 * 1024**2
ASK_COUNT = 5
TTL = 300


@dataclass
class Pending:
    window: object
    groups: list
    tasks: list
    amendment: str
    question: str
    at: float = 0
    message_ids: tuple = ()
    direct: bool = True
    proposal: bool = False
    request: str = ''
    revision: int = 0
    presented: bool = False
    replacement: object = None


async def prepare(engine, win, groups, tasks, amendment='', *, confirm=False):
    """Count shared references once, before requesting even the first file body."""
    indices = list(dict.fromkeys(i for group in groups for i in group))
    if not indices and not confirm:
        return []
    if len(groups) != len(tasks):
        raise ValueError('invalid task set')
    refs = [win.refs[i] for i in indices]
    if any(r.session != win.session or r.group != win.group or r.size < 0 for r in refs):
        raise ValueError('invalid source')
    sizes = await asyncio.gather(*(store.estimate(engine, r, headers=len(refs) < ASK_COUNT) for r in refs))
    # Freeze known sizes, including those learned from HEAD. Never broaden a
    # preflight estimate to the full batch budget if a URL changes later.
    refs = [replace(r, size=n) for r, n in zip(refs, sizes, strict=True)]
    reduced = replace(win, refs=refs, call=None, folders=[], marks={}, pending=None, revision={}, previous_tasks=())
    remapped = [[indices.index(i) for i in group] for group in groups]
    total = sum(sizes)
    remaining = _remaining(engine, tasks[0]) if amendment else store.LIMIT
    if total > remaining:
        raise ValueError('over batch limit')
    unknown = sizes.count(0)
    needs_download = len(refs) >= ASK_COUNT or total >= ASK_BYTES or unknown
    if confirm or needs_download:
        goal = ledger.checkpoint_of(tasks[0]).get('plan', {}).get('title') or tasks[0]['goal']
        question = supervision.short(confirm, 280)
        if needs_download or not question:
            answer = await supervision.ask(engine, win.session, 'download_request', dict(
                goal=goal[:250], count=len(refs), known_bytes=total, confirm_plan=bool(confirm),
                recent=await supervision.chat_context(engine, win.session, win.user, limit=10),
                known_mib=round(total / 1024**2, 2), unknown_size_count=unknown))
            question = supervision.short(answer.get('message'), 280)
        question = ' '.join(question.splitlines())
        if not question:
            raise ValueError('no confirmation')
        win.pending = Pending(reduced, remapped, tasks, amendment, question, proposal=bool(confirm),
                              request=(ledger.checkpoint_of(tasks[0]).get('criteria') or agent_dispatch.origin_request(win.session))[:8000],
                              revision=win.revision.get('round', 0))
        return None
    return await agent_inputs.load(engine, replace(reduced, call=win.call), remapped, limit=min(remaining, ASK_BYTES-1))


def _remaining(engine, row):
    active = engine.agent_executors.active(row['task_id'])
    pending = (active.pending_inputs or {}) if active else {}
    items = [*ledger.checkpoint_of(row).get('inputs', []), *pending.get('items', [])]
    return store.LIMIT - sum(item['size'] for item in items)


def arm(engine, win, lines, receipt, *, require_presentation=False):
    pending = getattr(win,'pending',None)
    if (not pending or require_presentation and not pending.presented
            or getattr(receipt,'status',None) not in (SEND_ACCEPTED,SEND_DELIVERED)
            or getattr(receipt,'partial',False)):
        return
    # The host may split a question across adjacent messages. Never bind a
    # different message from that same send, or infer delivery from a substring.
    parts = [''.join(str(line).split()) for line in lines]
    question = ''.join(pending.question.split())
    span = None
    for start in range(len(parts)):
        text = ''
        for end in range(start, len(parts)):
            text += parts[end]
            if not question.startswith(text):
                break
            if text == question:
                span = (start, end + 1)
                break
        if span:
            break
    if not span:
        return
    cache = engine.agent_executors.downloads
    pending.at = engine._now()
    ids = tuple(str(x) for x in getattr(receipt, 'platform_message_ids', ()) or ())
    segments = getattr(receipt, 'segment_receipts', ()) or ()
    if len(segments) == len(parts):
        matched = segments[slice(*span)]
        if any(m.get('status') not in (SEND_ACCEPTED, SEND_DELIVERED) for m in matched):
            return
        pending.message_ids = tuple(str(x) for m in matched for x in m.get('platform_message_ids') or ())
    else:
        pending.message_ids = ids[slice(*span)] if len(ids) == len(parts) else ()
    pending.direct = span == (0, len(parts))
    for key,old in list(cache.items()):
        if pending.at-old.at > TTL:
            cache.pop(key,None)
    if pending.replacement and not pending.replacement.bind(engine.agent_executors, TTL):
        return
    replaced = cache.pop((win.session, win.user), None)
    if replaced:
        pending.direct = False
    elif len(cache) >= 32:
        replaced = cache.pop(next(iter(cache)))
    if replaced and replaced.replacement and replaced.replacement is not pending.replacement:
        replaced.replacement.close(engine.agent_executors)
    cache[win.session,win.user] = pending
    win.pending = None


async def respond(engine,session,user,body,quote_id,message_id,competing):
    current = agent_dispatch.origin_attachments(session,user)
    if not current:
        return None
    cache = engine.agent_executors.downloads
    pending = cache.pop((session,user),None)
    if not pending:
        return None
    try:
        return await _answer(engine, session, user, body, quote_id, message_id, competing, current, pending)
    finally:
        link = pending.replacement
        if link and not (current.pending and current.pending.replacement is link
                         or cache.get((session, user)) is pending):
            link.close(engine.agent_executors)


async def _answer(engine, session, user, body, quote_id, message_id, competing, current, pending):
    age = engine._now()-pending.at
    old = pending.window
    # Quoting a selected original can identify the proposal, never grant consent.
    # Require an explicit, separately grounded target and stance in that case.
    quoted_input = bool(quote_id and quote_id not in pending.message_ids and pending.proposal
                        and quote_id == current.quote and any(
                            r.message == quote_id and r.sender == user for r in old.refs))
    if (not 0<=age<=TTL or current.group!=old.group or current.message==old.message
            or quote_id and quote_id not in pending.message_ids and not quoted_input):
        return None
    if not engine.is_enabled(session) or engine.temp_ended(session) or not engine._passes_safety(body):
        return None
    state = await engine.load_state(session,cold_start=False)
    intervening = [m for m in engine._chat_rows_for(state,session,only_here=True)[-8:]
              if not m.get('internal') and float(m.get('at') or 0)>pending.at
              and not (message_id and str(m.get('message_id'))==message_id and m.get('user_id')==user)
              and not (m.get('is_self') and (str(m.get('message_id') or '') in pending.message_ids
                   or str(m.get('text', '')).strip() == pending.question))]
    direct = not quoted_input and (bool(quote_id) or (pending.direct and not competing and not intervening and age<=120))
    from . import agent_proposal
    recent = await supervision.chat_context(engine, session, user, state=state, message=message_id, quote=quote_id)
    result = await supervision.ask(engine,session,'proposal' if pending.proposal else 'download',dict(
        question=pending.question, utterance=body, direct=direct, competing=competing,
        quoted_proposal_input=quoted_input,
        plan=agent_proposal.snapshot(pending),
        recent=recent))
    if result.get('intent')=='chat':
        if pending.replacement:
            pending.direct = False
            engine.agent_executors.downloads[session, user] = pending
        return None
    if result.get('intent') == 'revise':
        return await agent_proposal.revise(engine, current, pending, result, body, state)
    decisions = supervision.decisions(result,[dict(kind='owner',direct=direct)],body)
    if not decisions or (decisions[0][1] == 'approve' and any(r.message==current.message for r in current.refs)):
        question = supervision.short(result.get('question'), 280) or pending.question
        if question:
            question = ' '.join(question.splitlines())
            current.pending = replace(pending, question=question, presented=False)
        return dict(action='clarify',reason=question)
    if decisions[0][1]=='deny':
        if pending.replacement:
            return dict(action='answered', ok=True, ack=await supervision.notice(
                engine, session, recent=recent, utterance=body, fact='仅放弃新的替代方案，原任务仍按原安排处理。'))
        return dict(action='answered', ok=True, ack=supervision.short(result.get('ack'), 280) or
                    await supervision.notice(engine, session, recent=recent, utterance=body, fact='已放弃这次待确认的请求，没有下载或提交。'))
    agent = agent_queue._agent(engine)
    try:
        if (not agent.agent_action_enabled() or not agent.is_enabled(session) or engine.temp_ended(session)
                or not 0 <= engine._now()-pending.at <= TTL
                or not all(row['session_id']==session and ledger.checkpoint_of(row).get('requested_by')==user
                           and agent.agent_executors.authorized(row,agent.owner_user_id()) for row in pending.tasks)):
            raise ValueError('authorization changed')
        if pending.replacement:
            pending.replacement.validate(agent, pending.tasks)
            original = await engine.db.call('get_agent_task', pending.replacement.task_id)
            if (not original or original['status'] != 'running' or original['session_id'] != session
                    or ledger.checkpoint_of(original).get('requested_by') != user
                    or not agent.agent_executors.authorized(original, agent.owner_user_id())):
                raise ValueError('origin changed')
            if await engine.db.call('kv_get', ledger.delivery_hold_key(original)):
                for task in pending.tasks:
                    cp = ledger.checkpoint_of(task)
                    cp.update(delivery_policy='withhold', send_files=[], send_requested=False)
                    task['checkpoint_json'] = json.dumps(cp, ensure_ascii=False)
        if pending.amendment:
            row = pending.tasks[0]
            live = await engine.db.call('get_agent_task',row['task_id'])
            if (not live or live['status'] not in ('queued','running') or live['session_id'] != session
                    or ledger.checkpoint_of(live).get('requested_by') != user
                    or not agent.agent_executors.authorized(live, agent.owner_user_id())
                    or live['status'] == 'queued' and live['revision'] != row['revision']):
                raise ValueError('stale task')
            remaining = _remaining(agent, live)
        else:
            ok, used, limit = await agent._agent_task_quota(session, now=agent._now())
            if not ok or used + len(pending.tasks) > limit:
                raise ValueError('quota changed')
            remaining = store.LIMIT
        if remaining <= 0 or sum(r.size for r in old.refs) > remaining:
            raise ValueError('insufficient space')
        groups = await agent_inputs.load(agent, replace(old, call=current.call), pending.groups, limit=remaining)
        if pending.amendment:
            response = await agent_inputs.supplement(agent,row,user,pending.amendment,groups[0])
            fact = response.get('status') or response.get('reason')
        else:
            attach(pending.tasks,groups)
            await agent_queue.enqueue(agent,pending.tasks,agent._now(), replacement=pending.replacement)
            await agent_queue.pump(agent)
            labels = {'astrbot': 'AstrBot', 'codex': 'Codex', 'dsh': 'DSH', 'agy': 'Antigravity'}
            exec_names = list(dict.fromkeys(
                labels.get(ledger.executor_id_of(t), ledger.executor_id_of(t))
                for t in pending.tasks if ledger.executor_id_of(t)
            ))
            exec_text = '、'.join(exec_names)
            ack = supervision.short(result.get('ack'), 280)
            if ack and (not exec_names or any(n.lower() in ack.lower() for n in exec_names)):
                return dict(action='answered', ok=True, ack=ack)
            if exec_text:
                fact = (
                    f'已同意并把任务交给 {exec_text} 入队处理。用你自己的口吻自然回应一句并顺口提一句交给了 {exec_text}，'
                    '不要像系统通知或客服，也不要承诺已经完成。'
                )
            else:
                fact = '任务已入队。还不能承诺已开始或已完成。'
    except Exception as exc:
        engine._log('warning',f'附件确认后未能提交：{type(exc).__name__}')
        fact = '附件或任务状态无法核实，未能确认提交，不能断言原图缺失或要求重新上传。'
    return dict(action='answered',ok=True,ack=await supervision.notice(engine, session, recent=recent, utterance=body, fact=fact))


def attach(tasks,groups):
    for task,items in zip(tasks,groups,strict=True):
        cp = ledger.checkpoint_of(task)
        cp['inputs'] = items
        task['checkpoint_json'] = json.dumps(cp,ensure_ascii=False)
