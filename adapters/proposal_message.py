"""Render the frozen proposal in the originating chat, never fetch a remote preview."""
from __future__ import annotations

import asyncio
import base64
import io
import time

from ..core import agent_dispatch, agent_proposal, attachment_store
from ..core.ports import SEND_UNKNOWN, SendReceipt


def _size(n):
    if not n:
        return '大小未知'
    if n < 1024:
        return f'{n} B'
    return f'{n / 1024:.1f} KiB' if n < 1024**2 else f'{n / 1024**2:.1f} MiB'


def sections(pending):
    if getattr(pending, 'replacement', None):
        yield '调整现有任务 · 确认后按新方案执行，原方案不再交付。未确认则保留原安排。', ''
    if pending.amendment:
        yield '补充资料 · ' + pending.amendment, ''
    else:
        for i, step in enumerate(agent_proposal.steps(pending), 1):
            name = {'astrbot': 'AstrBot', 'codex': 'Codex', 'dsh': 'DSH', 'agy': 'Antigravity'}.get(step['executor'], step['executor'])
            lines = [f"{i}. {name} · {step['goal']}"]
            if step.get('after'):
                lines.append('接续步骤：' + '、'.join(str(j+1) for j in step['after']))
            if step.get('not_before'):
                lines.append('最早开始：' + time.strftime('%m-%d %H:%M', time.localtime(step['not_before'])))
            if step.get('inputs'):
                lines.append('使用资料：' + '、'.join(str(j+1) for j in step['inputs']))
            if step.get('files'):
                lines.append(('中间文件：' if step.get('intermediate') else '交付：') + '、'.join(step['files']))
            if step.get('policy') == 'only':
                lines.append('仅发送：' + '、'.join(step['send_files']))
            elif step.get('policy') == 'withhold':
                lines.append('不发送附件')
            elif step.get('files'):
                lines.append('验收后发回本会话')
            yield '\n'.join(lines), ''
    for i, ref in enumerate(pending.window.refs, 1):
        source = f' · {ref.folder}' if ref.folder else ''
        yield f'资料 {i} · {ref.name} · {_size(ref.size)}{source}', ref.media if ref.kind == 'image' else ''


def _thumb(engine, media):
    from PIL import Image, ImageOps
    path = engine.media_store().get(media)
    if not path:
        return None
    raw = attachment_store.bounded(path, 8 * 1024**2)
    with Image.open(io.BytesIO(raw), formats=['PNG', 'JPEG', 'GIF', 'WEBP']) as im:
        if im.width * im.height > 24_000_000:
            return None
        im.thumbnail((640, 640))
        buf = io.BytesIO()
        ImageOps.exif_transpose(im).convert('RGB').save(buf, format='JPEG', quality=80)
        return 'base64://' + base64.b64encode(buf.getvalue()).decode('ascii')


def current(event, session):
    getter = getattr(event, 'get_sender_id', None)
    return agent_dispatch.origin_attachments(session, str(getter() or '')) if callable(getter) else None


async def send(engine, event, window, content, fallback):
    """One transport attempt within the existing outbox/receipt lifecycle."""
    pending = getattr(window, 'pending', None)
    if not pending or content.strip() != pending.question:
        return await fallback(None)
    # Only this path renders the frozen details. Arming also requires a successful receipt.
    pending.presented = True
    rows = list(sections(pending))
    if not rows:
        return await fallback(None)
    plain = '\n\n'.join([*(text for text, _ in rows), content])
    raw = getattr(getattr(event, 'message_obj', None), 'raw_message', None)
    target = window.group or window.user
    if (not callable(window.call) or not target.isdecimal() or not isinstance(raw, dict)
            or raw.get('post_type') != 'message' or str(raw.get('user_id')) != window.user
            or str(raw.get('group_id') or '') != window.group or not str(raw.get('self_id', '')).isdecimal()):
        return await fallback(plain)
    try:
        state = await engine.load_state(window.session, cold_start=False)
        name = state.bot_current_nickname or state.bot_base_nickname or event.get_self_id()
        nodes = []
        previews = 0
        for text, media in rows:
            parts = [dict(type='text', data=dict(text=text))]
            if media and previews < 6:
                try:
                    thumb = await asyncio.to_thread(_thumb, engine, media)
                except Exception:
                    thumb = None
                if thumb:
                    parts.append(dict(type='image', data=dict(file=thumb)))
                    previews += 1
            nodes.append(dict(type='node', data=dict(uin=str(raw['self_id']), name=str(name), content=parts)))
    except Exception:
        return await fallback(plain)
    kwargs = {'group_id' if window.group else 'user_id': int(target)}
    action = 'send_group_forward_msg' if window.group else 'send_private_forward_msg'
    try:
        result = await asyncio.wait_for(window.call(action=action, messages=nodes, **kwargs), 15)
    except Exception as exc:
        # Explicit platform refusal permits a plain alternative; timeout may have sent it already.
        from aiocqhttp.exceptions import ActionFailed
        if isinstance(exc, ActionFailed):
            return await fallback(plain)
        return SendReceipt(target=window.session, status=SEND_UNKNOWN)
    if result is False or isinstance(result, dict) and result.get('status') == 'failed':
        return await fallback(plain)
    if isinstance(result, dict) and result.get('message_id'):
        try:
            await fallback(None)
        except Exception:
            pass
        return result
    return SendReceipt(target=window.session, status=SEND_UNKNOWN)
