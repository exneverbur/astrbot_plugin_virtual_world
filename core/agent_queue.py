"""Persistent admission and scheduling. Only the short scheduling transitions hold the lock."""
from __future__ import annotations

import asyncio
from . import agent_tasks as ledger


def _agent(component):
    from .engine import subsystems_for
    return subsystems_for(getattr(component, '_engine', component)).action_agent


def _lock(agent):
    if not hasattr(agent, '_agent_queue_lock'):
        agent._agent_queue_lock = asyncio.Lock()
    return agent._agent_queue_lock


def slots(agent):
    if not hasattr(agent, '_agent_slots'):
        agent._agent_slots = {}
    return agent._agent_slots


def active_ids(agent, session):
    return [tid for tid in slots(agent) if (ex := agent.agent_executors.active(tid)) and ex.session_id == session]


def has_room(agent, key):
    limit = min(8, max(1, int(agent._agent_number('max_parallel_tasks', 3, int))))
    return (not getattr(agent, '_agent_queue_stopping', False) and not agent._agent_task_in_flight.get(key)
            and sum(k == key for k in slots(agent).values()) < limit)


def reserve(agent, key, tid):
    if tid in slots(agent) or not has_room(agent, key):
        return False
    slots(agent)[tid] = key
    return True


def release(agent, tid):
    if slots(agent).pop(tid, None) is None or getattr(agent, '_agent_queue_stopping', False):
        return
    if not hasattr(agent, '_background_agent_reports'):
        agent._background_agent_reports = set()
    job = asyncio.create_task(pump(agent), name='vw-queue')
    agent._background_agent_reports.add(job)
    job.add_done_callback(agent._background_agent_reports.discard)


async def enqueue(agent, tasks, now, *, replacement=None):
    sid = tasks[0]['session_id']
    async with _lock(agent):
        ok, used, limit = await agent._agent_task_quota(sid, now=now)
        if not ok or used + len(tasks) > limit:
            raise ValueError(f'这一小时开的任务到上限了或剩余额度不足（已用 {used}/{limit}，本次需要 {len(tasks)}）。')
        if replacement:
            original = replacement.validate(agent, tasks)
        await agent.db.call('enqueue_agent_batch', tasks, now=now)
        if replacement:
            original.superseded_by = tasks[0]['task_id']
            replacement.close(agent.agent_executors)


async def _close(agent, row, error, note):
    task = ledger.finish_task(row, status=ledger.TASK_CANCELLED, error=error, note=note, now=agent._now())
    task['_interrupt_status'] = 'queued'
    saved = await agent.db.call('save_agent_task', task=task, now=agent._now())
    if saved:
        getattr(agent, '_active_briefs', {}).pop(row['task_id'], None)
        agent._queue_background_terminal_report(saved, note)
    return bool(saved)


def order(row):
    cp = ledger.checkpoint_of(row)
    return -float(cp.get('priority', 0)), row['created_at']


async def pump(component, initial=None):
    agent = _agent(component)
    if getattr(agent, '_agent_queue_stopping', False) or not agent.agent_action_enabled():
        return
    try:
        async with _lock(agent):
            rows = await agent.db.call('agent_queue_rows')
            for row in sorted(rows, key=order):
                sid, tid = row['session_id'], row['task_id']
                key, cp = agent.state_key(sid), ledger.checkpoint_of(row)
                if tid in slots(agent) or not agent.is_enabled(sid):
                    continue
                if cp.get('plan', {}).get('after'):
                    from .agent_plan import dependencies
                    ready, _ = await dependencies(agent, row)
                    if ready == 'failed':
                        await _close(agent, row, 'dependency_failed', '前置任务未通过验收，本步骤未执行。')
                    if ready != 'ready':
                        continue
                if cp.get('not_before', 0) > agent._now() or not has_room(agent, key):
                    continue
                if cp.get('continues_from'):
                    from . import agent_turn
                    ready = await agent_turn.predecessor(agent, row)
                    if ready == 'failed':
                        await _close(agent, row, 'dialogue_unavailable', '无法安全续接原会话，未重新开工。')
                    if ready != 'ready':
                        continue
                params, depth = initial[1:] if initial and initial[0] == tid else ({}, 0)
                agent._launch_background_agent(row, busy_key=key, params=params, depth=depth)
    except Exception as exc:
        agent._log('warning', f'任务队列暂未推进：{exc}')


async def manage(component, row, operation, *, delay=0, amendment=''):
    agent = _agent(component)
    sid, tid = row['session_id'], row['task_id']
    async with _lock(agent):
        current = await agent.db.call('get_agent_task', tid)
        if not current or current['session_id'] != sid or not agent.is_enabled(sid):
            return dict(ok=False, reason='当前窗口无法操作这项任务')
        if tid in active_ids(agent, sid):
            ex = agent.agent_executors.active(tid)
            if operation == 'cancel' and ex.phase == 'reviewing' and current['status'] == 'succeeded':
                ex.stop_delivery = True
                return dict(ok=True, status='执行已结束，停止本次审阅后的交付和返工')
            if operation in ('cancel', 'amend') and current['status'] in ('queued', 'running'):
                return agent.request_agent_task_control(sid, task_id=tid, cancel=operation == 'cancel', amend=amendment)
            return dict(ok=False, reason='任务已开始，不能调整顺序')
        if (current['status'] != 'queued' or current['revision'] != row['revision'] or
                not ledger.checkpoint_of(current).get('scheduled')):
            return dict(ok=False, reason='任务状态已变化，请刷新')
        if operation == 'cancel':
            ok = await _close(agent, current, ledger.REASON_USER_CANCELLED, '已从队列取消，未执行。')
        elif operation == 'first' or (operation == 'defer' and type(delay) is int and 0 < delay <= 2592000):
            now = agent._now()
            ok = await agent.db.call('edit_agent_queue', tid, sid, current['revision'],
                                     priority=now if operation == 'first' else 0,
                                     not_before=now + delay if operation == 'defer' else 0)
        else:
            return dict(ok=False, reason='等待中的任务可取消、优先执行或指定延期时间')
    await pump(agent)
    return dict(ok=ok, task_id=tid, status=operation if ok else 'stale')


async def control(component, session, user, text):
    """A model may point into this snapshot, never supply an arbitrary task ID."""
    from . import agent_supervision as supervision, agent_turn
    agent = _agent(component)

    def permits(row):
        cp = ledger.checkpoint_of(row)
        return (row['session_id'] == session and (agent.is_owner(user) or
                (cp.get('requested_by') == user and agent.agent_executors.permits('member', user, session))))

    try:
        rows = await agent.db.call('agent_queue_rows', session_id=session, pending=True)
    except Exception as exc:
        agent._log('warning', f'读取任务列表失败，转回对话：{type(exc).__name__}')
        return None
    seen = {row['task_id'] for row in rows}
    for tid in active_ids(agent, session):
        if tid not in seen:
            live = await agent.db.call('get_agent_task', tid)
            ex = agent.agent_executors.active(tid)
            if live and (live['status'] in ('queued', 'running') or
                         ex and ex.phase == 'reviewing' and live['status'] == 'succeeded'):
                rows.append(live)
    rows = sorted(filter(permits, rows), key=lambda row: (row['status'] != 'running', order(row)))
    if not rows:
        return None
    now = agent._now()
    from . import agent_inputs
    tasks = []
    for row in rows:
        cp = ledger.checkpoint_of(row)
        active = agent.agent_executors.active(row['task_id'])
        status = row['status']
        if active:
            if active.superseded_by:
                status = '已由确认的新方案替换，不再交付旧稿'
            elif active.replacement:
                status = '新方案待核对，旧稿暂缓交付'
            elif active.pending_inputs:
                status = agent_inputs.amendment_status(active.pending_inputs)
            elif active.phase == 'reviewing':
                status = '审阅中，尚未交付'
        tasks.append(dict(goal=(cp.get('commission') or row['goal'])[:360], status=status,
                          outputs=cp.get('outputs', []),
                          executor=ledger.executor_id_of(row), delay=max(0, int(cp.get('not_before', 0)-now)),
                          dependencies=len(cp.get('plan', {}).get('after', []))))
    recent = await supervision.chat_context(agent, session, user)

    async def respond(**facts):
        return await supervision.notice(agent, session, recent=recent, utterance=text, **facts)

    try:
        answer, window = await agent_inputs.decide(agent, session, user, 'control', dict(
            tasks=tasks, utterance=text, recent=recent, local_time=local_time(now)))
    except Exception as exc:
        agent._log('warning', f'任务意图未能判定，转回对话：{type(exc).__name__}')
        return None
    action = answer.get('intent')

    async def clarify(reason):
        # No operation has been committed. If there is no usable question, return to normal chat.
        await agent_turn.trace(agent, rows[0] if len(rows) == 1 else {'session_id': session},
                               'clarify', reason, False)
        return await respond(fact=reason, tasks=tasks) or None

    if action == 'clarify':
        question = supervision.short(answer.get('question'), 280)
        if question:
            await agent_turn.trace(agent, {'session_id': session}, 'clarify', '任务指代或修改范围待确认', False)
            return question
        return await clarify('尚未操作。结合前文简短问清对方想怎么做，不要求任务编号。')
    if action == 'status':
        return supervision.short(answer.get('message'), 600) or await respond(
            tasks=tasks, fact='只说明当前执行和排队情况，不改变任务') or None
    if action not in ('cancel', 'amend', 'replan', 'withhold', 'first', 'defer'):
        return None
    index = answer.get('index', 0 if len(rows) == 1 else None)
    if type(index) is not int or not 0 <= index < len(rows):
        return await clarify('指代不明确，请简短问是哪件事，不索要编号')
    row = rows[index]
    if not permits(row) or not agent.is_enabled(session):
        return None
    if action == 'replan':
        return await agent_turn.replan(agent, row, user, text, answer, clarify)
    amend = ''
    items = []
    if action == 'amend':
        from .agent_dispatch import origin_request
        raw = origin_request(session) if window else origin_request(session) or text
        proposed = raw if answer.get('whole') is True else answer.get('amend')
        amend = supervision.short(proposed, 4000)
        if proposed and (not amend or amend not in raw):
            return await clarify('没能核实本次修改的原文，尚未改动。结合语境确认修改范围，不要求对方复述整段话。')
        try:
            from . import download_consent
            try:
                groups = agent_inputs.select(window,answer)
            except ValueError:
                return await agent_inputs.assignment_issue(agent, session, recent)
            if any(groups):
                if ledger.checkpoint_of(row).get('requested_by')!=user:
                    return await respond(fact='只能补充本人发起的任务')
                if answer.get('withhold') is True:
                    await agent.db.call('kv_set',ledger.delivery_hold_key(row),True)
                loaded = await download_consent.prepare(agent,window,groups,[row],amend or '补充本次任务参考附件')
                if loaded is None:
                    return window.pending.question
                items = loaded[0]
        except Exception:
            return await agent_inputs.issue(agent,session)
        if not amend and not items:
            return await clarify('尚未改动，问清具体想修改什么。')
    hold = action == 'withhold' or (action == 'amend' and answer.get('withhold') is True)
    if hold:
        await agent.db.call('kv_set', ledger.delivery_hold_key(row), True)
        if action == 'withhold':
            await agent_turn.trace(agent, row, action, '停止后续附件发送', True)
            return await respond(fact='已取消本次任务后续附件发送，制作未取消')
    active = agent.agent_executors.active(row['task_id'])
    if action == 'amend' and active and (active.replacement or active.superseded_by):
        return await respond(fact='原方案已被替换或在等待核对，未修改旧任务。请对方确认要改的方案。')
    # The official runner has a synchronous control API. CLI receipts, files and
    # deferred edits all share one ordered batch and one authorization check.
    if action == 'amend' and (items or not active or not active.can_instruct
                              or 'send_instruction' not in active.executor.capabilities):
        result = await agent_inputs.supplement(agent,row,user,amend or '补充本次任务参考附件',items)
    else:
        result = await manage(agent, row, action, delay=answer.get('delay_seconds'), amendment=amend)
    accepted = result.get('confirmed', result['ok'])
    await agent_turn.trace(agent, row, action, result.get('reason') or result.get('status'), accepted)
    reply = await respond(operation=action, goal=tasks[index]['goal'],
        accepted=accepted, status=result.get('status'), reason=result.get('reason'),
        fact='已取消后续附件发送，其余修改以执行器回执为准' if hold else '只确认操作结果，不把停止请求说成已停止')
    return reply if reply or result['ok'] or hold else None


def local_time(now):
    from datetime import datetime
    return datetime.fromtimestamp(now).astimezone().isoformat(timespec='seconds')
