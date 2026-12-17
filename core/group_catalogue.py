"""Session-local, read-only directory pages; this path never resolves a file URL."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date, datetime, time, timedelta

from . import agent_supervision as supervision
from .agent_dispatch import origin_attachments, origin_request
from .chat_attachments import Ref, label

ACTION = 'group_files'
HINT = ('只查本群文件目录、版本、上传记录：仅用 group_files，不读正文。'
        'params 可选 name、uploader、since/until（YYYY-MM-DD）。')
PAGE = 24


def available(session, user):
    win = origin_attachments(session, user)
    if win and win.user and win.group.isdecimal() and callable(win.call) and origin_request(session):
        return win
    return None


def _day(raw, end=False):
    if not raw:
        return None
    day = date.fromisoformat(raw)
    return datetime.combine(day + timedelta(days=int(end)), time.min).timestamp()


async def page(win, query, cache):
    folder = query.get('folder')
    number = query.get('page', 0)
    if (not win.group.isdecimal() or not callable(win.call) or type(number) is not int
            or not 0 <= number < 1000):
        raise ValueError('invalid group or page')
    params = dict(group_id=int(win.group))
    directory = '根目录'
    if folder is not None:
        if type(folder) is not int or not 0 <= folder < len(win.folders):
            raise ValueError('invalid folder')
        params['folder_id'], directory = win.folders[folder]
    if folder not in cache:
        op = 'get_group_root_files' if folder is None else 'get_group_files_by_folder'
        result = await asyncio.wait_for(win.call(action=op, **params), 8)
        if not isinstance(result, dict) or not ('files' in result or 'folders' in result):
            raise ValueError('catalogue unavailable')
        cache[folder] = result
    result = cache[folder]
    known = {fid for fid, _ in win.folders}
    for row in result.get('folders') or []:
        fid = str(row.get('folder_id') or '')
        if fid and fid not in known and len(win.folders) < 80:
            known.add(fid)
            title = label(row.get('folder_name'))
            win.folders.append((fid, title if folder is None else f'{directory}/{title}'))

    start, until = _day(query.get('since')), _day(query.get('until'), True)
    owner = str(query.get('uploader') or '').strip()[:80]
    name = str(query.get('name') or '').strip().casefold()[:80]
    selected = []
    for row in result.get('files') or []:
        stamp = int(row.get('upload_time') or 0)
        if start is not None and stamp < start or until is not None and (not stamp or stamp >= until):
            continue
        if owner and owner not in (str(row.get('uploader')), str(row.get('uploader_name'))):
            continue
        if name and name not in str(row.get('file_name') or '').casefold():
            continue
        if row.get('file_id'):
            selected.append(row)
    selected.sort(key=lambda row: int(row.get('upload_time') or 0), reverse=True)
    offset = PAGE * number
    indices = []
    positions = {r.file_id: i for i, r in enumerate(win.refs) if r.file_id}
    for row in selected[offset:offset + PAGE]:
        fid = str(row['file_id'])
        if fid in positions:
            indices.append(positions[fid])
            continue
        if len(win.refs) >= 120:
            continue
        positions[fid] = len(win.refs)
        indices.append(len(win.refs))
        win.refs.append(Ref(win.session, str(row.get('uploader') or ''), '', label(row.get('file_name')),
                            'file', int(row.get('upload_time') or 0), size=int(row.get('file_size') or 0),
                            group=win.group, file_id=fid, busid=int(row.get('busid') or 0), folder=directory,
                            uploader=label(row['uploader_name']) if row.get('uploader_name') else ''))
    return dict(directory=directory, page=number, more=offset + PAGE < len(selected),
                indices=indices, matches=len(selected), folders=[name for _, name in win.folders])


async def answer(engine, win, query):
    # Folder identifiers are never model input. Start at the actual group root.
    view = replace(win, refs=[], folders=[], call=win.call)
    cache = {}
    request = origin_request(win.session)
    data = dict(request=request, sender=win.user, today=date.today().isoformat(),
                recent=await supervision.chat_context(engine, win.session, win.user))
    query = {k: v for k, v in query.items() if k != 'folder'}
    for i in range(4):
        if not engine.is_enabled(win.session) or not request:
            return ''
        try:
            data['result'] = await page(view, query, cache)
            indices = data['result'].pop('indices')
            rows = view.describe()
            data['files'] = [rows[i] for i in indices]
            data['remaining'] = 3 - i
        except (ValueError, KeyError, TypeError, OSError, OverflowError, RuntimeError):
            data.update(result='目录查询失败', files=[], remaining=0)
        except Exception as exc:
            engine._log('warning', f'群文件查询未完成：{type(exc).__name__}')
            data.update(result='平台未能提供目录', files=[], remaining=0)
        result = await supervision.ask(engine, win.session, 'catalogue', data)
        if result.get('intent') != 'browse' or not data['remaining']:
            return supervision.short(result.get('message'), 1200)
        # A small extract for comparisons, not the complete earlier pages.
        keep = result.get('keep', [])
        if isinstance(keep, list):
            data['saved'] = [r for r in view.describe() if r['index'] in keep[:6]]
        query = result
    return ''
