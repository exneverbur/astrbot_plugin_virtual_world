"""Authenticated task dialogue attachments. Call only after exact session/task scope check."""
import asyncio
import base64
import io
import time
from urllib.parse import quote

from astrbot.api.web import error_response, json_response, stream_response
from ...core import agent_artifacts, agent_inputs, attachment_store


def preview(blob, large):
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(blob),formats=['JPEG','PNG','WEBP','GIF']) as original:
        if original.width*original.height>32000000:
            raise ValueError('image too large')
        side = 1920 if large else 288
        original.thumbnail((side,side))
        image = ImageOps.exif_transpose(original).convert('RGB')
        output = io.BytesIO()
        image.save(output,format='JPEG',quality=88)
        return 'data:image/jpeg;base64,'+base64.b64encode(output.getvalue()).decode('ascii')


def output_bytes(row):
    path = agent_artifacts.verified_path(row)
    if not path or not row.get('sha256'):
        raise ValueError('unverified output')
    data = attachment_store.bounded(path,attachment_store.LIMIT)
    if attachment_store.digest(data)!=row['sha256']:
        raise ValueError('changed output')
    return data


async def response(controller,session,task_id,query,cp):
    try:
        if query.get('artifact'):
            files = await controller.db.call('list_agent_artifacts',session_id=session,task_id=task_id,limit=50)
            row = next((r for r in files if r['artifact_id']==query['artifact']),None)
            if not row or row.get('expires_at') and row['expires_at']<time.time():
                raise ValueError('expired')
            name = row['name']
            blob = await asyncio.to_thread(output_bytes,row)
        else:
            seq,index = int(query['seq']),int(query['input'])
            if not 0<seq<2**63-1 or index<0:
                raise ValueError('invalid turn')
            rows = await controller.db.call('list_agent_task_text',session,task_id,before=seq+1,now=time.time())
            agent_inputs.annotate(rows,cp)
            if not rows or rows[0]['seq']!=seq or not any(f['index']==index for f in rows[0].get('attachments',[])):
                raise ValueError('missing turn')
            item = cp['inputs'][index]
            name = item['name']
            blob = await asyncio.to_thread(attachment_store.read,controller.store.data_dir,session,item)
        headers = {'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}
        if query.get('file') in ('thumb','preview'):
            src = await asyncio.to_thread(preview,blob,query['file']=='preview')
            return json_response(dict(ok=True,src=src),headers=headers)
        headers['Content-Disposition'] = "attachment; filename*=UTF-8''"+quote(name,safe='')
        return stream_response(iter([blob]),content_type='application/octet-stream',headers=headers)
    except Exception:
        return error_response('附件已过期、不可读取或不属于该轮对话。',status_code=404)
