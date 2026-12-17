"""On-demand QQ catalogue and bounded, content-verified copies of selected chat files."""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .chat_attachments import label

LIMIT = 32 * 1024**2
KEEP = 35 * 86400  # longer than the scheduler's maximum delay


async def catalogue(win, folder=None):
    from .group_catalogue import page
    return (await page(win, {'folder': folder}, {}))['folders']


def _public(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_global and not address.is_multicast


async def download(url, limit, *, metadata=False):
    import aiohttp
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    if (parts.scheme not in ('https','http') or parts.username is not None or parts.port not in (None,80,443)
            or not (_public(host) or host.endswith(('.qq.com','.qpic.cn','.gtimg.cn','.qlogo.cn','.myqcloud.com')))):
        raise ValueError('unsupported download source')

    class PublicResolver(aiohttp.ThreadedResolver):
        async def resolve(self, *args, **kwargs):
            addresses = await super().resolve(*args, **kwargs)
            if not addresses or not all(_public(a['host']) for a in addresses):
                raise ValueError('unavailable address')
            return addresses

    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=PublicResolver()),
                                     timeout=aiohttp.ClientTimeout(total=30), auto_decompress=False,
                                     headers={'Accept-Encoding':'identity'}) as client:
        method = client.head if metadata else client.get
        async with method(url, allow_redirects=False) as response:
            if metadata:
                return int(response.content_length or 0) if response.status==200 else 0
            if (response.status != 200 or (response.content_length or 0) > limit
                    or response.headers.get('Content-Encoding','identity') != 'identity'):
                raise ValueError('unavailable file')
            blob = bytearray()
            async for block in response.content.iter_chunked(65536):
                if len(blob)+len(block) > limit:
                    raise ValueError('file too large')
                blob.extend(block)
            return bytes(blob)


def bounded(path, limit):
    path = Path(path)
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError('not a regular attachment')
    with path.open('rb') as stream:
        data = stream.read(limit+1)
    if not 0 < len(data) <= limit:
        raise ValueError('file size')
    return data


def _upload(source):
    from astrbot.core.utils.astrbot_path import get_astrbot_data_path
    root = Path(get_astrbot_data_path()).resolve()
    if source.startswith('file:'):
        uri = urlsplit(source)
        if uri.netloc:
            raise ValueError('invalid host')
        source = url2pathname(uri.path)
    path = Path(source)
    if path.parent not in (root/'attachments', root/'webchat'/'imgs') or ':' in path.name:
        raise ValueError('not a chat upload')
    return path


def webchat_file(source, limit):
    return bounded(_upload(source),limit)


async def estimate(engine,ref, *, headers=True):
    if ref.size>0:
        return ref.size
    try:
        path = await asyncio.to_thread(engine.media_store().get,ref.media) if ref.media else None
        if not path and ref.local:
            path = _upload(ref.local)
        if path and path.resolve()==path and path.is_file():
            return path.stat().st_size
        if headers and ref.url:
            return await asyncio.wait_for(download(ref.url,0,metadata=True),3)
    except Exception:
        pass
    return 0


async def fetch(engine, win, ref, limit):
    if ref.session != win.session or ref.group != win.group or ref.size > limit or limit <= 0:
        raise ValueError('invalid selection')
    if ref.media:
        path = engine.media_store().get(ref.media)
        if path:
            return await asyncio.to_thread(bounded, path, limit)
    if ref.local:
        return await asyncio.to_thread(webchat_file, ref.local, limit)
    if ref.url:
        try:
            data = await download(ref.url,limit)
            if data and (not ref.size or len(data)==ref.size):
                return data
        except Exception:
            if not ref.file_id:
                raise
    if ref.file_id and callable(win.call):
        args = dict(file_id=ref.file_id)
        if win.group:
            args.update(group_id=int(win.group),busid=ref.busid)
        obj = await asyncio.wait_for(win.call(action='get_group_file_url' if win.group else
                                    'get_private_file_url',**args),10)
        return await download(obj['url'],limit)
    raise ValueError('source unavailable')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _cache_root(base):
    root = Path(base).absolute() / 'chat_inputs'
    # Two SHA-256 components alone cost 130 characters. Keep the same on-disk
    # names, but let Win32 address long local cache paths, including during GC.
    if (os.name == 'nt' and len(str(root)) + 130 >= 248
            and len(root.drive) == 2 and root.resolve() == root):
        return Path('\\\\?\\' + str(root))
    return root


def cache_path(base, session, sha):
    if not re.fullmatch('[0-9a-f]{64}',sha):
        raise ValueError('invalid fingerprint')
    path = _cache_root(base)/digest(session.encode())/sha
    if path.resolve()!=path:
        raise ValueError('redirected cache')
    return path


def picture(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if data.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return '.gif'
    if data[:4]==b'RIFF' and data[8:12]==b'WEBP':
        return '.webp'
    return ''


def save(base, ref, blob):
    if not 0 < len(blob) <= LIMIT or ref.size and ref.size!=len(blob):
        raise ValueError('size mismatch')
    ext = picture(blob)
    if ref.kind=='image' and not ext:
        raise ValueError('not an image')
    sha = digest(blob)
    path = cache_path(base, ref.session, sha)
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists() and bounded(path, LIMIT) == blob:
        path.touch()
    else:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as tmp:
            tmp.write(blob)
        try:
            os.replace(tmp.name,path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    name = label(ref.name)
    if ext and not name.lower().endswith((ext,'.jpeg' if ext=='.jpg' else ext)):
        name = label(name + ext)
    return dict(name=name,kind='image' if ext else ref.kind,size=len(blob),sha=sha)


def read(base,session,item):
    data = bounded(cache_path(base,session,item['sha']), LIMIT)
    if digest(data)!=item['sha'] or len(data)!=item['size']:
        raise ValueError('changed input')
    return data


def prune(base):
    root = _cache_root(base)
    if root.resolve()!=root or not root.is_dir():
        return
    for folder in root.iterdir():
        if folder.resolve()!=folder or not re.fullmatch('[a-f0-9]{64}',folder.name) or not folder.is_dir():
            continue
        for path in folder.iterdir():
            if (re.fullmatch('[a-f0-9]{64}',path.name) and path.resolve()==path and path.is_file()
                    and path.stat().st_mtime < time.time()-KEEP):
                path.unlink(missing_ok=True)
