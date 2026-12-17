"""Single-owner stdio for one local turn. Only explicit rejection allows replay."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import uuid4


class ProtocolError(Exception):
    pass


class ScopeError(ProtocolError):
    pass


def dsh_patch():
    # Only static references are evaluated by Cordis. User content travels on stdin.
    module = Path(__file__).with_name('agent_dsh_steer.mjs').resolve(strict=True)
    return f'''- insert:
    - id: solis-steer
      name: {json.dumps(module.as_uri())}
      inject: [headlessStartup]
- id: headless-runner
  inject: [headlessStartup, solisInput]
  config:
    task: !!js ctx.solisInput.task
    sessionId: !!js ctx.headlessStartup.sessionId
    json: true
'''


def _text(text):
    return dict(type='text', text=text, text_elements=[])


def _tool_event(method, item):
    name = {'commandExecution': 'command_execution', 'fileChange': 'file_change',
            'mcpToolCall': 'mcp_tool_call', 'webSearch': 'web_search'}.get(item.get('type'))
    if name:
        return dict(type=method.replace('/', '.'), item=dict(type=name, id=item.get('id'),
                    status=item.get('status'), exit_code=item.get('exitCode'), error=item.get('error')))


class CodexRPC:
    """Shared framing for Codex sessions and the local (no model) self-test."""

    codex = True

    def _write(self, data):
        self.proc.stdin.write((json.dumps(data, ensure_ascii=False) + '\n').encode())

    async def _read(self):
        while True:
            raw = await self.proc.stdout.readline()
            if not raw:
                raise ProtocolError('eof')
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ProtocolError('frame')
            if not (self.codex and 'id' in data and 'method' in data):
                return data
            # A server request is never a reply or a grant of additional permissions.
            self._write(dict(id=data['id'], error=dict(code=-32601, message='Not supported')))
            await self.proc.stdin.drain()

    async def _rpc(self, num, method, params):
        self._write(dict(id=num, method=method, params=params))
        await self.proc.stdin.drain()
        while True:
            msg = await self._read()
            if msg.get('id') == num:
                if 'error' in msg or not isinstance(msg.get('result'), dict):
                    raise ProtocolError(method)
                return msg['result']
            if num == 3 and msg.get('method') in ('item/started', 'item/completed', 'turn/completed'):
                if len(self.early) >= 32:
                    raise ProtocolError('too many early events')
                self.early.append(msg)

    async def initialize(self, proc):
        self.proc = proc
        await self._rpc(1, 'initialize', dict(clientInfo=dict(name='solis', version='1.0')))
        self._write(dict(method='initialized'))


class LiveTurn(CodexRPC):
    """One reader orders receipts, public progress and completion for the same worker."""

    def __init__(self, executor, request, policy):
        self.executor, self.request, self.policy = executor, request, policy
        self.codex = executor.executor_id == 'codex'
        self.sid = request.dialogue.get('native_id', '')
        self.turn = ''
        self.submitted = self.open = False
        self.pending = {}
        self.unapplied = set()
        self.early = []
        self.final_text = ''

    async def connect(self, proc):
        self.proc = proc
        if not self.codex:
            if (await self._read()).get('type') != 'solis.ready':
                raise ProtocolError('dsh')
            return
        await self.initialize(proc)
        options = dict(cwd=str(self.request.workspace), approvalPolicy='never', sandbox=self.policy)
        if self.executor.model:
            options['model'] = self.executor.model
        if self.sid:
            options.update(threadId=self.sid, excludeTurns=True)
        result = await self._rpc(2, 'thread/resume' if self.sid else 'thread/start', options)
        sid = result['thread']['id']
        sandbox = result['sandbox']
        expected = {'workspace-write': 'workspaceWrite', 'read-only': 'readOnly',
                    'danger-full-access': 'dangerFullAccess'}[self.policy]
        if (not sid or self.sid and sid != self.sid or result['approvalPolicy'] != 'never'
                or Path(result['cwd']).resolve() != Path(self.request.workspace).resolve()
                or sandbox.get('networkAccess') or sandbox.get('writableRoots')):
            raise ScopeError('scope')
        if sandbox['type'] != expected:
            if sandbox['type'] == 'readOnly' and expected == 'workspaceWrite':
                # Windows without an initialized sandbox can report a read-only downgrade.
                raise ProtocolError('unsupported workspace')
            raise ScopeError('scope')
        self.sid = sid

    def offer(self, note):
        if not self.open or self.proc.returncode is not None or self.request.cancel_requested():
            return None
        text = ('【原任务补充】以下是委托人的原文。同一事项以最新要求为准，权限、收件人、交付范围不变。'
                '请在本轮纳入并提交完整结果。\n' + note)
        key = str(uuid4())
        receipt = asyncio.get_running_loop().create_future()
        self.pending[key] = (receipt, text)
        self.unapplied.add(key)
        try:
            if self.codex:
                self._write(dict(id=key, method='turn/steer', params=dict(threadId=self.sid,
                                 expectedTurnId=self.turn, clientUserMessageId=key, input=[_text(text)])))
            else:
                self._write(dict(id=key, sessionId=self.sid, text=text))
        except (OSError, RuntimeError):
            self.close()
        return receipt

    def close(self):
        self.open = False
        for receipt, _ in self.pending.values():
            if not receipt.done():
                receipt.set_result('unknown')

    async def _ack(self, key, accepted):
        receipt, text = self.pending.pop(key)
        if receipt.done():
            raise ProtocolError('ambiguous receipt')
        receipt.set_result('accepted' if accepted else 'rejected')
        if not accepted:
            self.unapplied.discard(key)
        elif self.request.on_text:
            await self.request.on_text('prompt', 0, text)

    async def stream(self):
        prompt = self.request.system_prompt + '\n\n' + self.request.prompt
        self.submitted = True
        if self.codex:
            inputs = [_text(prompt), *(dict(type='localImage', path=p) for p in self.request.input_images)]
            params = dict(threadId=self.sid, input=inputs)
            if self.executor.reasoning_effort:
                params['effort'] = self.executor.reasoning_effort
            result = await self._rpc(3, 'turn/start', params)
            self.turn = result['turn']['id']
            if not self.turn:
                raise ProtocolError('turn')
            self.open = True
            yield dict(type='thread.started', thread_id=self.sid)
            yield dict(type='turn.started')
            async for event in self._codex_events():
                yield event
        else:
            self._write(dict(text=prompt))
            await self.proc.stdin.drain()
            async for event in self._dsh_events():
                yield event
        if self.pending or self.unapplied:
            raise ProtocolError('receipt')

    async def _dsh_events(self):
        while True:
            msg = await self._read()
            kind = msg.get('type')
            if kind == 'session':
                if (not msg.get('sessionId') or self.sid and msg['sessionId'] != self.sid
                        or msg.get('cwd') and Path(msg['cwd']).resolve() != Path(self.request.workspace).resolve()):
                    raise ProtocolError('session')
                self.sid = msg['sessionId']
            elif kind in ('solis.accepted', 'solis.rejected', 'solis.applied'):
                if msg['sessionId'] != self.sid:
                    raise ProtocolError('session')
                if kind == 'solis.applied':
                    self.unapplied.remove(msg['id'])
                else:
                    await self._ack(msg['id'], kind == 'solis.accepted')
                continue
            elif kind == 'status' and msg.get('phase') == 'step_start':
                self.open = bool(self.sid)
            elif kind == 'final' or kind == 'status' and msg.get('phase') == 'turn_end':
                self.open = False
            yield msg
            if kind == 'final':
                self.proc.stdin.close()
                await self.proc.wait()
                return

    async def _codex_events(self):
        done = False
        while not done or self.pending:
            if self.early:
                msg = self.early.pop(0)
            else:
                msg = await asyncio.wait_for(self._read(), 3) if done else await self._read()
            key = msg.get('id')
            if key in self.pending:
                if 'error' in msg:
                    # Internal failures may follow a write. Only a protocol-level refusal
                    # before admission is safe to route to M10.
                    if msg['error'].get('code') not in (-32601, -32602) or key not in self.unapplied:
                        raise ProtocolError('uncertain steering')
                    await self._ack(key, False)
                elif msg['result']['turnId'] == self.turn:
                    await self._ack(key, True)
                else:
                    raise ProtocolError('turn')
                continue
            method, params = msg.get('method'), msg.get('params') or {}
            if params.get('threadId') != self.sid:
                continue
            if method == 'turn/completed' and params['turn']['id'] == self.turn:
                self.open = False
                done = True
                ok = params['turn']['status'] == 'completed' and self.final_text.strip()
                yield dict(type='turn.completed' if ok else 'turn.failed')
            elif method in ('item/started', 'item/completed') and params.get('turnId') == self.turn:
                item = params['item']
                if method == 'item/completed' and item['type'] == 'userMessage':
                    if item.get('clientId') in self.unapplied:
                        self.unapplied.remove(item['clientId'])
                        # Earlier partial answers cannot serve as the post-edit result.
                        self.final_text = ''
                elif method == 'item/completed' and item['type'] == 'agentMessage':
                    if item.get('phase') in (None, 'final_answer'):
                        self.final_text = item['text']
                    yield dict(type='item.completed', item=dict(type='agent_message', text=item['text'],
                                                                phase=item.get('phase')))
                elif event := _tool_event(method, item):
                    yield event
