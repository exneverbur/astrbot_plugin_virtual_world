"""Transient conversational evidence for the persona. Never a second transcript or a grant."""
from __future__ import annotations

from .agent_dispatch import origin_attachments


def _entry(row, user, now, quoted):
    role = 'self' if row.get('is_self') else 'sender' if user and str(row.get('user_id')) == user else 'other'
    text = str(row.get('text') or '').strip()
    limit = 1800 if quoted else 600
    item = {'speaker': role, 'text': text if len(text) <= limit else text[:limit - 120] + '…' + text[-120:]}
    if quoted:
        item['quoted'] = True
    if row.get('at'):
        item['minutes_ago'] = max(0, int((now - float(row['at'])) / 60))
    name = row.get('name')
    if name and name != row.get('user_id') and role != 'self':
        item['name'] = str(name)[:48]
    reply = row.get('reply_to')
    if isinstance(reply, dict) and reply.get('name'):
        item['reply_to'] = str(reply['name'])[:48]
    if row.get('addressing') in ('me', 'others'):
        item['addressed_to'] = row['addressing']
    return item


async def _restore_requests(engine, session, user, rows):
    """Recent chat is a display excerpt. Restore only visible, same-sender original text."""
    keys = [r['event_key'] for r in rows if r.get('event_key') and not r.get('is_self')
            and user and str(r.get('user_id')) == user and len(str(r.get('text') or '')) >= 200]
    if not keys or not callable(getattr(engine, 'topic_scope', None)):
        return rows
    try:
        events = await engine.db.call('get_source_events_by_ids', keys, scope_id=engine.topic_scope(session))
    except Exception:
        return rows
    result = []
    for row in rows:
        event = (events or {}).get(row.get('event_key'))
        if (event and not row.get('is_self') and str(row.get('user_id')) == user
                and event.get('origin_session_id') == session and event.get('sender_id') == user
                and event.get('event_kind') == 'message' and not event.get('deleted_at')):
            raw = str((event.get('payload') or {}).get('raw_text') or '').strip()
            excerpt = str(row.get('text') or '').strip()
            if len(raw) > 200 and excerpt.startswith(raw[:200]):
                row = {**row, 'text': raw}
        result.append(row)
    return result


async def recent(engine, session, user, *, state=None, message='', quote='', participants=False, limit=18):
    """Use the existing window, favour the interlocutors, and anchor explicit quotes.

    Participant-only views are for later work on a specific commission. Neither
    thoughts, media URLs, other windows nor internal events are model inputs here.
    """
    user = str(user or '')
    win = origin_attachments(session, user)
    if win:
        message, quote = message or getattr(win, 'message', ''), quote or getattr(win, 'quote', '')
    if not session or participants and not user:
        return []
    try:
        if state is None:
            state = await engine.load_state(session, cold_start=False)
        def visible(row):
            return (not row.get('internal') and row.get('text')
                    and (row.get('origin') or state.session_id) == session
                    and not (message and str(row.get('message_id')) == message
                             and str(row.get('user_id')) == user and not row.get('is_self')))

        rows = [row for row in engine._chat_rows_for(state, session, only_here=True) if visible(row)]
        # A reply may point outside the normal time/line window but still be retained.
        anchor = next((r for r in reversed(state.recent_chat or [])
                       if visible(r) and str(r.get('message_id')) == quote), None) if quote else None
        if anchor:
            rows = [r for r in rows if str(r.get('message_id')) != quote]
        primary = [i for i, row in enumerate(rows) if row.get('is_self') or str(row.get('user_id')) == user]
        chosen = set(primary[-limit:] if participants else primary[-(limit // 2):])
        if not participants:
            for i in reversed(range(len(rows))):
                if len(chosen) >= limit:
                    break
                chosen.add(i)
        now = engine._now()
        selected = [rows[i] for i in sorted(chosen)]
        if anchor and (not participants or anchor.get('is_self') or str(anchor.get('user_id')) == user):
            selected.append(anchor)
        visible_rows = await _restore_requests(engine, session, user, selected)
        return [_entry(row, user, now, i == len(chosen)) for i, row in enumerate(visible_rows)]
    except Exception as exc:
        if callable(getattr(engine, '_log', None)):
            engine._log('debug', f'未取得同窗聊天背景：{type(exc).__name__}')
        return []
