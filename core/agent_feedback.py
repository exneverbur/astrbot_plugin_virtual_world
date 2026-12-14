"""Attribute explicit feedback without consuming chat or saving a second transcript."""
from __future__ import annotations

import asyncio

from . import agent_learning as learning, agent_supervision as supervision, agent_tasks
from .experience_miner import digest, reviewed_chain


async def _match(engine, sid, sender, quote):
    from .engine_components.outbound_context import OutboundContextSubsystem

    if not engine.agent_action_enabled() or not engine.is_enabled(sid):
        return None
    rows = await engine.db.call('list_agent_tasks', session_id=sid, status=agent_tasks.TASK_SUCCEEDED, limit=24)
    matches = []
    for task in rows:
        cp = agent_tasks.checkpoint_of(task)
        if (cp.get('autonomous') or cp.get('requested_by') != sender
                or engine._now() - task['created_at'] > 7 * 86400):
            continue
        tid = task['task_id']
        report = await engine.db.call('kv_get', 'agent-terminal-report:' + tid) or {}
        if (report.get('report_status') != 'accepted' or not report.get('binding')
                or not report.get('decision_id') or not report.get('segment_id')):
            continue
        parts = await engine.db.call('list_outbox_segments', decision_id=report['decision_id'], limit=2)
        part = parts[0] if len(parts) == 1 else None
        if (not part or part['target_session_id'] != sid or part['segment_id'] != report['segment_id']
                or part['status'] not in ('accepted', 'delivered') or quote not in part['platform_message_ids']):
            continue
        phase = report.get('phase_id')
        frozen = await engine.db.call('kv_get', 'generation-phase:' + phase) if phase else None
        if report['binding'] != OutboundContextSubsystem._report_binding(tid, part, frozen):
            continue
        chain = await reviewed_chain(engine, task)
        if chain['ok'] and chain['persona'] == digest(await engine._persona_text(sid)):
            matches.append((chain, part['text']))
    return matches[0] if len(matches) == 1 else None


async def assess(engine, sid, sender, quote, event_id, text):
    if not (sender and quote and event_id and text.strip()) or len(text) > 1600:
        return
    match = await _match(engine, sid, sender, quote)
    if not match:
        return
    chain, spoken = match
    version = chain['version']
    if chain['user_feedback'] == 'disputed':
        return
    claim = 'reflection:reply:' + digest([sid, sender, event_id])
    if not (await engine.db.call('kv_put_if_absent', claim, {'at': engine._now()}))['created']:
        return
    answer = await supervision.ask(engine, sid, 'assessment', {'report': spoken, 'reply': text})
    result = answer.get('result')
    if result not in ('confirmed', 'disputed'):
        return
    current = await _match(engine, sid, sender, quote)
    if not current or current[0]['version'] != version or current[1] != spoken:
        return
    # A later objection takes precedence. No points, grants or automatic task retries.
    key = 'reflection:feedback:' + version
    record = {'result': result, 'at': engine._now()}
    if result == 'confirmed':
        await engine.db.call('kv_put_if_absent', key, record)
        return
    await engine.db.call('kv_set', key, record)
    for item in await learning.existing(engine, sid, limit=200):
        if item.status in ('active', 'candidate') and any(r.endswith('|' + version) for r in item.evidence):
            await learning.retire(engine, item, '委托人对来源结果提出异议，需补证')


def observe(engine, sid, sender, quote, event_id, text):
    """A real platform quote is a linkage, not an expression of approval."""
    if not quote or not event_id or not sender or not text:
        return
    jobs = getattr(engine, '_background_agent_reports', None)
    if jobs is None:
        jobs = engine._background_agent_reports = set()
    if len(jobs) >= 4:
        return

    async def run():
        try:
            await assess(engine, sid, sender, quote, event_id, text)
        except Exception as exc:
            engine._log('warning', f'未采用委托评价：{type(exc).__name__}')

    job = asyncio.create_task(run(), name='vw-agent-feedback')
    jobs.add(job)
    job.add_done_callback(jobs.discard)
