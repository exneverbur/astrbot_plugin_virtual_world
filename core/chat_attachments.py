"""Bounded chat attachment references. No signed URL, raw event or path enters model data."""
from __future__ import annotations

import time
import hashlib
from functools import partial
from collections import OrderedDict
from dataclasses import dataclass, field
import re


def label(value):
    text = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*\u202a-\u202e\u2066-\u2069]', '_', str(value or ''))
    return text.strip(' .')[-76:].strip(' .') or '附件'


@dataclass(frozen=True)
class Ref:
    session: str
    sender: str
    message: str
    name: str
    kind: str
    at: int
    caption: str = ''
    size: int = 0
    group: str = ''
    file_id: str = field(default='', repr=False)
    busid: int = 0
    url: str = field(default='', repr=False)
    media: str = field(default='', repr=False)
    local: str = field(default='', repr=False)
    folder: str = ''
    uploader: str = ''
    image_key: str = field(default='', repr=False)


@dataclass
class Window:
    session: str
    user: str
    group: str
    message: str
    quote: str
    refs: list[Ref]
    call: object = field(repr=False)
    marks: dict = field(default_factory=dict)
    folders: list = field(default_factory=list)
    pending: object = field(default=None, repr=False)
    revision: dict = field(default_factory=dict, repr=False)
    previous_tasks: tuple = field(default=(), repr=False)

    def describe(self):
        return [{k: v for k, v in row.items() if v != ''} for row in self._rows()]

    def _rows(self):
        return [dict(index=i, name=r.name, folder=r.folder, uploader=r.uploader, kind=r.kind, sender=r.sender, size=r.size,
                     time=time.strftime('%Y-%m-%d %H:%M', time.localtime(r.at)) if r.at else '', caption=r.caption,
                     source='引用' if self.quote and r.message == self.quote else
                     '本条' if r.message == self.message else '群文件' if not r.message else '之前',
                     image=self.marks.get(r.media, '') if r.media else '') for i, r in enumerate(self.refs)]


def _raw_files(obj):
    raw = getattr(obj, 'raw_message', None)
    parts = raw.get('message') if isinstance(raw, dict) else getattr(raw, 'message', None)
    return [x['data'] for x in parts or [] if isinstance(x, dict) and x.get('type') == 'file'
            and isinstance(x.get('data'), dict)] if isinstance(parts, (list, tuple)) else []


class Inbox:
    def __init__(self):
        self.recent = OrderedDict()

    def forget(self,session,message):
        for key,ref in list(self.recent.items()):
            if ref.session==session and ref.message==message:
                self.recent.pop(key,None)

    def capture(self, event, session, identity, sources, ids, marks, owner, *, positions=None):
        user = str(event.get_sender_id() or '')
        group = str(event.get_group_id() or '')
        obj = event.message_obj
        message = str(identity.get('message_id') or identity.get('event_id') or id(obj))
        parts = list(obj.message or [])
        reply = next((x for x in parts if type(x).__name__ == 'Reply'), None)
        quote = str(getattr(reply, 'id', '') or '')
        sender = str(getattr(reply, 'sender_id', '') or getattr(reply, 'qq', '') or '')
        now = int(time.time())
        call = getattr(getattr(event, 'bot', None), 'call_action', None)
        raw_event = getattr(obj, 'raw_message', None)
        if callable(call) and isinstance(raw_event, dict) and raw_event.get('self_id'):
            call = partial(call, self_id=raw_event['self_id'])
        caption = ' '.join(str(getattr(event, 'message_str', '') or '').split())[:160]
        raw_files = _raw_files(obj)
        # A failed OneBot URL lookup can remove a segment. Do not pair the
        # remaining component URLs with the wrong raw file IDs by position.
        incomplete = len(raw_files) > sum(type(x).__name__ == 'File' for x in parts)
        raw = iter(raw_files) if not incomplete else iter(())
        # A later text/quote turn has marks for older images but no matching current sources.
        # Keep a digest, not another copy of an inline image or a signed address.
        image_map = dict(zip(sources, ids))
        def image_key(src):
            return hashlib.sha256(src.encode('utf-8', 'surrogatepass')).hexdigest()
        keys = {mid: image_key(src) for src, mid in image_map.items() if mid}
        found = []
        def collect(chain, mid, uid, quoted=False):
            for item in chain:
                kind = {'Image':'image','File':'file','Record':'audio','Video':'video'}.get(type(item).__name__)
                if not kind:
                    continue
                if incomplete and kind == 'file' and not quoted:
                    continue
                data = next(raw, {}) if kind == 'file' and not quoted else {}
                source = str(getattr(item, 'url', '') or '')
                local = str(getattr(item, 'file_' if kind == 'file' else 'file', '') or '')
                media = (image_map.get(source) or image_map.get(local) or '') if kind == 'image' else ''
                if kind == 'image' and positions is not None:
                    index = positions.get(id(item))
                    media = ids[index] if index is not None and 0 <= index < len(ids) else ''
                if kind == 'image' and positions is None and not media and len(sources) == 1 and sum(type(x).__name__ == 'Image' for x in [*parts, *(getattr(reply,'chain',None) or [])]) == 1:
                    media = image_map.get(sources[0], '')
                if not source and local.startswith(('http://','https://')):
                    source, local = local, ''
                if len(source) > 8192 or not source.startswith(('http://','https://')):
                    source = ''
                if len(local) > 1024 or not session.lower().startswith('webchat'):
                    local = ''
                if quoted and any(r.session == session and r.message == mid for r in self.recent.values()):
                    continue
                name = getattr(item, 'name', '') or data.get('file_name') or {'image':'图片','audio':'语音.amr','video':'视频.mp4'}.get(kind, '附件')
                found.append(Ref(session, uid, mid, label(name), kind, now, '' if quoted else caption,
                                 int(data.get('file_size') or data.get('size') or 0), group, str(data.get('file_id') or ''),
                                 int(data.get('busid') or 0), source, media, local, image_key=keys.get(media, '')))
        collect(parts, message, user)
        if incomplete:
            for f in raw_files[:32]:
                url = str(f.get('url') or '')
                if not url.startswith(('https://', 'http://')) or len(url) > 8192:
                    url = ''
                name = label(f.get('file_name') or f.get('name') or f.get('file'))
                found.append(Ref(session, user, message, name, 'file', now, caption,
                                 int(f.get('file_size') or f.get('size') or 0), group,
                                 str(f.get('file_id') or ''), int(f.get('busid') or 0), url))
        notice = raw_event
        if isinstance(notice,dict) and group and notice.get('notice_type')=='group_upload':
            f = notice.get('file') or {}
            if f.get('id') and str(notice.get('group_id'))==group and str(notice.get('user_id'))==user:
                found.append(Ref(session,user,message,label(f.get('name')),'file',now,caption,
                                 int(f.get('size') or 0),group,str(f['id']),int(f.get('busid') or 0)))
        if quote:
            collect(getattr(reply, 'chain', None) or [], quote, sender, True)
        for i,r in enumerate(found[:32]):
            key = (session,'qq-file',group,r.file_id) if r.file_id else (session,r.message,r.sender,i)
            self.recent[key] = r
            self.recent.move_to_end(key)
        while self.recent and (len(self.recent)>512 or next(iter(self.recent.values())).at < now-86400):
            self.recent.popitem(last=False)
        rows = [r for r in self.recent.values() if r.session == session and r.group == group and
                (r.sender == user or quote and r.message == quote or group and owner)]
        rows.sort(key=lambda r: (r.message == message, r.message == quote, r.sender == user))
        labels = {image_key(src): label for src, label in marks.items()}
        return Window(session,user,group,message,quote,rows[-24:],call,
                      {r.media: labels[r.image_key] for r in rows[-24:] if r.media and r.image_key in labels})


def capture(plugin, event, session, identity, sources, ids, marks=None, *, positions=None):
    try:
        if not hasattr(plugin, '_attachment_inbox'):
            plugin._attachment_inbox = Inbox()
        return plugin._attachment_inbox.capture(event, session, identity, sources, ids, marks or {},
                                                plugin.engine.is_owner(str(event.get_sender_id())), positions=positions)
    except Exception as exc:
        plugin.logger.debug(f'附件索引不可用：{type(exc).__name__}')
        return None
