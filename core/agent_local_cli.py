"""Local-only CLI transports. No shell or remote transport."""
from __future__ import annotations

import asyncio
import re
import os
import secrets
import time
from pathlib import Path
import signal
import subprocess
import tempfile
from typing import Any, Callable
import json

from .agent_cli_discovery import local_command, path_hint
from .agent_cli_models import codex_config, resolve_agy_model, validate_effort
from .agent_tools import ARTIFACT_WRITE_TOOL, TIER_ARTIFACT, TIER_CODE
from .ports import AgentRunResult, AgentStepRecord

EXECUTOR_NAMES = {"astrbot": "AstrBot 官方 Agent", "codex": "Codex", "dsh": "DeepSeek Harness", "agy": "Antigravity"}
LOCAL_EXECUTORS = ("codex", "dsh", "agy")
SETTINGS_KEY = "agent-executor-settings-v1"
DSH_QUOTA_MESSAGE = "DSH 当前模型的账户余额不足或额度已用尽（QUOTA），请检查账户余额或更换模型。"
MAX_LINE = 1024 * 1024
MAX_RUN_SECONDS = 3600  # 本地进程硬上限，实际时限取与单次任务预算的较小值。
# Windows text-artifact compatibility uses Codex' --output-last-message file.
# Keep the transport bounded by bytes, not the old 16,000-character event preview.
MAX_TEXT_ARTIFACT_BYTES = 4 * 1024 * 1024


PERMISSIONS = ('read-only', 'workspace-write', 'danger-full-access')


def dispatch_policy(raw, enabled):
    # Old settings did not authorize launching third-party CLIs for other users.
    if raw is None:
        return dict(access='all', ids=[], permission='workspace-write', choose=False,
                    overrides={'member': 'astrbot', 'self': 'astrbot'})
    if not isinstance(raw, dict) or raw.get('access') not in ('owner', 'all', 'allow', 'deny'):
        raise ValueError('请选择使用范围')
    ids = raw.get('ids', [])
    if not isinstance(ids, list) or len(ids) > 500 or any(
            not isinstance(i, str) or not re.fullmatch(r'[^\s,，]{1,128}', i) for i in ids):
        raise ValueError('用户 ID 无效（最多 500 个）')
    mode = raw.get('permission', 'workspace-write')
    overrides = raw.get('overrides', {})
    if (mode not in PERMISSIONS or not isinstance(raw.get('choose', False), bool)
            or not isinstance(overrides, dict) or any(role not in ('owner', 'member', 'self')
            or kind not in ['astrbot', *enabled] for role, kind in overrides.items())):
        raise ValueError('权限或执行器选择无效')
    policy = dict(access=raw['access'], ids=list(dict.fromkeys(ids)), permission=mode,
                  choose=raw.get('choose', False), overrides=dict(overrides))
    if mode == 'danger-full-access':
        # Never transfer a desktop grant to a new owner or a matching ID on another platform.
        scope = raw.get('full_scope')
        if (not isinstance(scope, dict) or any(not isinstance(scope.get(k), str) or not scope[k].strip()
                                               for k in ('platform', 'owner'))):
            raise ValueError('请在主人所在平台的会话中重新确认完全访问')
        policy['full_scope'] = {k: scope[k] for k in ('platform', 'owner')}
    return policy


def settings_from(value: Any) -> dict[str, Any]:
    value = value if isinstance(value, dict) else {}
    model_settings = value.get('models') if isinstance(value.get('models'), dict) else {}
    models = {}
    for kind in LOCAL_EXECUTORS:
        row = model_settings.get(kind) if isinstance(model_settings.get(kind), dict) else {}
        model = str(row.get('model') or '').strip()
        provider = str(row.get('provider') or '').strip()
        if kind == 'dsh' and '/' in model and not provider:
            provider, model = model.split('/', 1)
        if len(provider) > 96 or any(ord(ch) < 32 for ch in provider):
            provider = ''
        effort = str(row.get('reasoning_effort') or '').strip()
        if len(model) > 128 or any(ord(ch) < 32 for ch in model):
            model = ''
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', effort):
            effort = ''
        models[kind] = {'provider': provider, 'model': model, 'reasoning_effort': effort,
                        'cli_path': str(row.get('cli_path') or '').strip().strip('"')}
    guidance = str(value.get('routing_prompt') or '').strip()[:4000]
    enabled = value.get("enabled") if isinstance(value.get("enabled"), list) else []
    enabled = [kind for kind in LOCAL_EXECUTORS if kind in enabled]
    default = value.get("default")
    extra = {}
    if 'policy' in value:
        try:
            extra['policy'] = dispatch_policy(value['policy'] or {}, enabled)
        except ValueError:
            enabled = []
            extra['policy'] = dispatch_policy({'access': 'owner', 'permission': 'read-only'}, [])
    astrbot_pid = str(value.get('astrbot_provider_id') or '').strip()
    if len(astrbot_pid) > 128 or any(ord(ch) < 32 for ch in astrbot_pid):
        astrbot_pid = ''
    return {**extra, "enabled": enabled, "default": default if default in enabled else "astrbot",
            "astrbot_provider_id": astrbot_pid,
            "record_text": True, "models": models, "routing_prompt": guidance}


def _check_text_artifact_payload(reply: str) -> None:
    """Bound the compatibility transport without imposing the old 16k event limit."""
    if len(reply.encode("utf-8")) > MAX_TEXT_ARTIFACT_BYTES:
        raise ValueError('返回正文超过安全大小上限')


def text_delivery_body(reply: str, expected_name: str) -> str:
    """Accept only a complete, task-bound text result, not free-form status messages."""
    if not expected_name:
        raise ValueError('缺少文件名或返回正文可能被截断')
    _check_text_artifact_payload(reply)
    item = json.loads(reply)
    if (not isinstance(item, dict) or set(item) != {'name', 'content'} or item['name'] != expected_name
            or not isinstance(item['content'], str) or not item['content'].strip() or '\x00' in item['content']):
        raise ValueError('返回的文本成品与指定文件不符')
    return item['content']


TEXT_OUTPUTS = {
    '.txt', '.md', '.csv', '.tsv', '.rtf', '.svg', '.html', '.htm', '.css', '.scss', '.less',
    '.xml', '.json', '.jsonl', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.sql', '.graphql',
    '.tex', '.mmd', '.py', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx', '.vue', '.svelte',
    '.java', '.kt', '.go', '.rs', '.c', '.h', '.cpp', '.hpp', '.cs', '.rb', '.php', '.swift', '.r',
    '.bat', '.cmd', '.ps1', '.sh',
}


def text_bundle(reply, expected):
    if not expected:
        raise ValueError('输出缺失或超限')
    _check_text_artifact_payload(reply)
    items = json.loads(reply)
    if len(expected) == 1:
        items = [items]
    if not isinstance(items, list) or len(items) != len(expected):
        raise ValueError('交付物数量不一致')
    return [(name, text_delivery_body(json.dumps(item, ensure_ascii=False), name))
            for name, item in zip(expected, items)]


def read_native_output(path: Path) -> str:
    """Read the complete Codex last-message file used by the Windows bridge."""
    resolved = path.resolve()
    stat = path.stat()
    if resolved != path or stat.st_nlink != 1 or stat.st_size > MAX_TEXT_ARTIFACT_BYTES:
        raise ValueError('临时正文文件不符合安全约束')
    content = path.read_text('utf-8').strip()
    if not content:
        raise ValueError('临时正文文件为空')
    _check_text_artifact_payload(content)
    return content


def checked_options(kind, raw):
    if not isinstance(raw, dict):
        raise ValueError('执行器设置无效。')
    row = settings_from({'models': {kind: raw}})['models'][kind]
    for key in ('model', 'provider', 'reasoning_effort', 'cli_path'):
        value = raw.get(key, '')
        if not isinstance(value, str) or any(ord(ch) < 32 for ch in value):
            raise ValueError('执行器设置包含无效字符。')
        if key in ('model', 'provider', 'reasoning_effort') and value.strip() and not row[key]:
            raise ValueError('模型或推理强度无效。')
    if kind == 'dsh' and '/' in raw.get('model', '') and not row['provider']:
        raise ValueError('请填写有效的提供方标识。')
    if row['model'].startswith('-') or (kind == 'dsh' and row['provider'] and not row['model']):
        raise ValueError('请填写有效的模型标识。')
    manual = row['cli_path']
    if manual and (len(manual) > 1024 or not local_command(kind, manual)[0]):
        raise ValueError('此路径不可用。' + path_hint(kind))
    validate_effort(kind, row)
    return row


def local_workspace(data_dir):
    if not data_dir or not Path(data_dir).is_absolute():
        raise ValueError('本地执行器缺少可用的插件数据目录')
    return (Path(data_dir) / 'local_agent_workspaces').resolve()


def _codex_restrictions(config):
    flags = []
    for key in ('features.hooks', 'features.apps', 'features.plugins',
                'sandbox_workspace_write.network_access'):
        flags.extend(('-c', key + '=false'))
    flags.extend(('-c', 'sandbox_workspace_write.writable_roots=[]', '-c', 'notify=[]'))
    servers = config.get('mcp_servers', {})
    if not isinstance(servers, dict):
        raise ValueError('请检查 Codex 的 MCP 配置。')
    for server in servers:
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', server):
            raise ValueError('请检查 Codex 的 MCP 名称配置。')
        flags.extend(('-c', f'mcp_servers.{server}.enabled=false'))
    return flags


def _codex_args(policy, model, effort, *, reflection=False):
    flags = ['--ignore-user-config']
    if not reflection:
        _, config = codex_config()
        # Native provider authentication stays inside Codex. Never copy credentials to argv.
        if config.get('model_provider') not in (None, '', 'openai'):
            flags = _codex_restrictions(config)
        else:
            model = model or config.get('model')
            effort = effort or config.get('model_reasoning_effort')
    if model and (not isinstance(model, str) or model.startswith('-')):
        raise ValueError('请检查 Codex 模型设置。')
    if model:
        flags.extend(('--model', model))
    if effort:
        flags.extend(('-c', 'model_reasoning_effort=' + json.dumps(effort)))
    return ('exec', *flags, '-c', 'approval_policy="never"', '--sandbox', policy,
            '--skip-git-repo-check', '--ephemeral', '--json', '-')


def _agy_args(policy, model, effort, *, reflection=False):
    flags = ['--input-format', 'stream-json', '--output-format', 'stream-json', '--disable-slash-commands']
    if policy == 'danger-full-access' and not reflection:
        flags.extend(('--mode', 'auto', '--dangerously-skip-permissions'))
    elif policy == 'workspace-write' and not reflection:
        flags.extend(('--mode', 'auto', '--sandbox', '--dangerously-skip-permissions'))
    else:
        flags.append('--sandbox')
    actual_model, actual_effort = resolve_agy_model(model, effort)
    if actual_model:
        if not isinstance(actual_model, str) or actual_model.startswith('-'):
            raise ValueError('请检查 Antigravity 模型设置。')
        flags.extend(('--model', actual_model))
    if actual_effort:
        flags.extend(('--effort', actual_effort))
    return tuple(flags)


def _dsh_args(policy, model, provider, effort, *, directory=None, live=False):
    args = ('headless', '--json', '--permission-mode', policy, '--approval-policy', 'never', '-')
    config = {k: v for k, v in [('model', model), ('provider', provider), ('reasoningEffort', effort)] if v}
    if not config and not live:
        return args, None
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='solis-model-',
                                     suffix='.yml', dir=directory, delete=False) as stream:
        path = Path(stream.name)
        try:
            if live:
                from .agent_cli_live import dsh_patch
                stream.write(dsh_patch())
                if config:
                    stream.write('- id: agent-default-model\n  config: ' + json.dumps(config) + '\n')
            else:
                json.dump([{'id': 'agent-default-model', 'config': config}], stream, ensure_ascii=False)
        except OSError:
            stream.close()
            path.unlink(missing_ok=True)
            raise
    return (args[0], '--patch', str(path), *args[1:]), path


def probe_local_version(kind: str, manual='') -> dict[str, Any]:
    """Only run the installed CLI's version flag. Never return stdout or local paths."""
    return _probe_version(kind, *local_command(kind, manual))


def _windows_hidden_kwargs() -> dict[str, Any]:
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0), "startupinfo": si}


def _probe_version(kind, command, extra):
    if not command:
        return {"ok": False, "reason": "CLI 不可用，请自动搜索或手动指定。" + path_hint(kind)}
    try:
        result = subprocess.run(
            (*command, "--version"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=8, env={**os.environ, **extra},
            **_windows_hidden_kwargs(),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "启动超时，请检查本机 CLI。"}
    except OSError:
        return {"ok": False, "reason": "命令无法启动，请检查宿主账号的运行权限。"}
    version = re.fullmatch(rb"(?:(?:codex-cli|dsh|agy) )?(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]{1,32})?)", result.stdout.strip())
    if result.returncode or not version:
        return {"ok": False, "reason": "未取得有效版本，请检查 CLI 安装。"}
    return {"ok": True, "version": version[1].decode("ascii")}


async def probe_local_connection(kind: str, registry=None, *, options=None, workspace=None) -> dict[str, Any]:
    """Probe the current draft without changing settings or enabling the executor."""
    model_settings = options if options is not None else getattr(registry, 'models', {}).get(kind, {})
    launcher = await asyncio.to_thread(local_command, kind, model_settings.get('cli_path', ''))
    version = await asyncio.to_thread(_probe_version, kind, *launcher)
    if not version.get('ok'):
        return version
    try:
        result = await _probe_local_model(kind, version["version"], model_settings, *launcher)
        if result.get('ok') and kind == 'codex' and os.name == 'nt':
            from .agent_codex_windows import probe
            result['workspace_backend'] = await probe(*launcher, workspace) or 'unverified'
        return result
    except (OSError, ValueError, RuntimeError):
        return {"ok": False, "reason": "无法安全启动连接测试。"}


def _probe_model_result(events: RunEvents, token: str, returncode: int | None, version: str,
                        elapsed_ms: int) -> dict[str, Any]:
    if events.error == "quota":
        return {"ok": False, "reason": DSH_QUOTA_MESSAGE}
    if events.error == "missing_credential":
        return {"ok": False, "reason": "未检测到可用的模型登录。"}
    if returncode != 0 or not events.ok or events.failed or events.text.strip() != token:
        return {"ok": False, "reason": "执行器已启动，但未取得有效模型响应；请检查登录状态与网络连接。"}
    return {"ok": True, "version": version, "latency_ms": elapsed_ms}


async def _probe_local_model(kind, version, model_settings, command, extra) -> dict[str, Any]:
    token = "SOLIS-CHECK-" + secrets.token_hex(6)
    prompt = f"仅回复这一串校验码，不要添加其他内容：{token}"
    model_settings = model_settings if isinstance(model_settings, dict) else {}
    model = str(model_settings.get("model") or "").strip()
    provider = str(model_settings.get("provider") or "").strip()
    effort = str(model_settings.get("reasoning_effort") or "").strip()
    env = {**os.environ, **extra}
    if kind != "dsh":
        env.pop("DEEPSEEK_API_KEY", None)
    started = time.perf_counter()
    events = RunEvents(kind)
    with tempfile.TemporaryDirectory(prefix="solis-connection-check-") as workdir:
        if kind == 'codex':
            args = _codex_args('read-only', model, effort)
        elif kind == 'agy':
            args = _agy_args('read-only', model, effort)
        else:
            args, _ = _dsh_args('read-only', model, provider, effort, directory=workdir)
        try:
            if os.name == "nt":
                proc = await _start_windows((*command, *args), workdir, env)
            else:
                proc = await asyncio.create_subprocess_exec(
                    *command, *args, cwd=workdir, env=env, stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    start_new_session=True, limit=MAX_LINE,
                )
        except (OSError, NotImplementedError):
            return {"ok": False, "reason": "无法启动本地执行器。"}

        async def collect() -> None:
            assert proc.stdin is not None and proc.stdout is not None
            payload = (json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
                       if kind == 'agy' else prompt)
            proc.stdin.write(payload.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()
            async for raw in proc.stdout:
                try:
                    event = json.loads(raw)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(event, dict):
                    events.consume(event)

        try:
            await asyncio.wait_for(collect(), timeout=45)
            await asyncio.wait_for(proc.wait(), timeout=3)
        except asyncio.TimeoutError:
            return {"ok": False, "reason": "模型连接测试超时。"}
        finally:
            if proc.returncode is None:
                job = getattr(proc, "solis_job", None)
                if job is not None:
                    job.close()
                else:
                    _stop_process(proc)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3)
                except asyncio.TimeoutError:
                    pass
            else:
                job = getattr(proc, "solis_job", None)
                if job is not None:
                    job.close()

    result = _probe_model_result(events, token, proc.returncode, version,
                                 round((time.perf_counter() - started) * 1000))
    return result


def _native_turn(kind, args, native_id):
    """仅使用本任务由 CLI 返回的会话 ID，永不选择最近会话。保留本次执行权限。"""
    if kind == 'codex':
        flags = tuple(arg for arg in args[:-1] if arg != '--ephemeral')
        if not native_id:
            return (*flags, '-')
        if not re.fullmatch(r'[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}', native_id):
            raise ValueError('invalid thread')
        return (*flags, 'resume', native_id, '-')
    if kind == 'agy':
        if not native_id:
            return args
        if not re.fullmatch(r'[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}', native_id):
            raise ValueError('invalid conversation')
        return (*args, '--conversation', native_id)
    if not native_id:
        return args
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}', native_id):
        raise ValueError('invalid session')
    return (*args[:-1], '--session-id', native_id, '-')


class _CliProgress:
    """Only project public step boundaries and tool names, never commands or query payloads."""

    def __init__(self, request):
        self.request = request
        self.serial = 0
        self.pending: dict[str, AgentStepRecord] = {}

    async def _start(self, call_id: str, name: str, kind: str) -> None:
        if call_id in self.pending or len(self.pending) >= 200:
            return
        self.serial += 1
        stamp = time.time()
        self.pending[call_id] = AgentStepRecord(tool=name, kind=kind, started_at=stamp, progress_key=self.serial)
        await self.request.on_progress(self.serial, kind, name, stamp)

    async def _finish(self, call_id: str, ok: bool) -> None:
        record = self.pending.pop(call_id, None)
        if record is None:
            return
        record.finished_at = time.time()
        record.ok = ok
        await self.request.on_step(record)

    async def consume(self, event: dict[str, Any]) -> None:
        kind = event.get('type')
        if kind in ('item.started', 'item.completed'):
            item = event.get('item')
            if not isinstance(item, dict):
                return
            name = {'web_search': '网页搜索', 'command_execution': '执行命令',
                    'file_change': '修改文件', 'mcp_tool_call': '调用 MCP 工具'}.get(item.get('type'))
            call_id = item.get('id')
            if not name or not isinstance(call_id, str) or not 0 < len(call_id) <= 512:
                return
            await self._start(call_id, name, 'tool')
            if kind == 'item.completed':
                await self._finish(call_id, item.get('status') not in ('failed', 'error')
                                   and item.get('exit_code') in (None, 0) and not item.get('error'))
            return
        phase = event.get('phase') if kind == 'status' else None
        # A DSH step includes both the model and its tools. The first visible response
        # or tool call ends model latency. A failed step can end before turn_end.
        if phase == 'step_start':
            await self._finish('', True)
            await self._start('', '模型请求', 'model')
        elif kind == 'text':
            await self._finish('', True)
        elif kind in ('tool_call', 'tool_result'):
            call_id = event.get('callId')
            if not isinstance(call_id, str) or not 0 < len(call_id) <= 512:
                return
            if kind == 'tool_call':
                await self._finish('', True)
                name = event.get('tool')
                if not isinstance(name, str) or not re.fullmatch(r'[\w.:/-]{1,128}', name):
                    name = 'DSH 工具'
                await self._start(call_id, name, 'tool')
            elif event.get('status') in ('completed', 'error'):
                await self._finish(call_id, event['status'] == 'completed')
        elif phase == 'turn_end' or kind == 'final':
            reason = event.get('reason')
            if isinstance(reason, dict):
                await self._finish('', reason.get('kind') == 'completed')
        elif event.get('event') == 'step_update':
            upd = event.get('step_update')
            if not isinstance(upd, dict):
                return
            stype = str(upd.get('step_type') or '')
            state = str(upd.get('state') or '')
            if stype in ('', 'user_input'):
                return
            if stype == 'agent_response':
                if state == 'DONE':
                    await self._finish('', True)
                elif '' not in self.pending:
                    await self._start('', '模型请求', 'model')
                return
            raw_tool = str(upd.get('tool_name') or stype or '')
            call_id = f"agy:{upd.get('step_index', '')}:{raw_tool}"
            name = raw_tool if re.fullmatch(r'[\w.:/-]{1,128}', raw_tool) else 'Antigravity 工具'
            await self._start(call_id, name, 'tool')
            if state in ('DONE', 'ERROR', 'CANCELLED'):
                await self._finish(call_id, state == 'DONE')
        elif event.get('event') == 'result':
            res = event.get('result')
            ok = isinstance(res, dict) and res.get('status') == 'SUCCESS'
            await self._finish('', ok)


class RunEvents:
    """Recognize only structured terminal events and public assistant text."""

    def __init__(self, kind: str):
        self.kind = kind
        self.ok = False
        self.failed = False
        self.diagnostics = 0
        self.text = ""
        self.error = ""
        self.turn = 0
        self.last_text = ""
        self.native_id = ""
        self._agy_buf = ""

    def consume(self, event: dict[str, Any]) -> tuple[int, str] | None:
        if self.kind == 'agy':
            ev = event.get('event')
            cid = event.get('conversation_id')
            if isinstance(cid, str) and cid:
                if self.native_id and self.native_id != cid:
                    self.failed = True
                self.native_id = cid
            if ev == 'step_update':
                upd = event.get('step_update')
                if isinstance(upd, dict):
                    stype = upd.get('step_type')
                    if stype == 'user_input' and upd.get('state') == 'DONE':
                        self.turn += 1
                    elif stype == 'agent_response':
                        delta = upd.get('text_delta')
                        if isinstance(delta, str) and delta:
                            self._agy_buf = (self._agy_buf + delta)[:16000]
                        if upd.get('state') == 'DONE' and self._agy_buf.strip():
                            self.last_text = self._agy_buf
                            return self.turn or 1, self.last_text
            elif ev == 'result':
                res = event.get('result')
                if isinstance(res, dict):
                    rcid = res.get('conversation_id')
                    if isinstance(rcid, str) and rcid:
                        if self.native_id and self.native_id != rcid:
                            self.failed = True
                        self.native_id = rcid
                    status = str(res.get('status') or '')
                    self.ok = status == 'SUCCESS'
                    err = str(res.get('error') or '')
                    if err:
                        low = err.lower()
                        if 'auth' in low or 'login' in low or 'credential' in low or 'sign in' in low:
                            self.error = 'missing_credential'
                        elif 'quota' in low or 'rate limit' in low:
                            self.error = 'quota'
                    self.failed = self.failed or not self.ok or bool(self.error)
                    resp = res.get('response')
                    final_body = resp if isinstance(resp, str) and resp.strip() else self._agy_buf
                    if self.ok and isinstance(final_body, str) and final_body.strip():
                        self.text = final_body[:16000]
                        if self.text != self.last_text:
                            self.last_text = self.text
                            return self.turn or 1, self.last_text
            return None
        kind = event.get("type")
        text = None
        if ((self.kind == 'codex' and kind == 'thread.started') or
                (self.kind == 'dsh' and kind in ('session', 'final'))):
            value = event.get('thread_id' if self.kind == 'codex' else 'sessionId')
            if isinstance(value, str) and value:
                if self.native_id and self.native_id != value:
                    self.failed = True
                self.native_id = value
        if self.kind == "codex":
            if kind == "turn.started":
                self.turn += 1
                self.ok = False
                self.text = ""
            elif kind == "turn.completed":
                self.ok = True
            elif kind == "turn.failed":
                self.failed = True
            elif kind == "error":
                # An intermediate stream diagnostic can precede a successful retry.
                # Require a subsequent completion, a final answer AND a clean exit.
                self.diagnostics += 1
                self.ok = False
            elif kind == "item.completed":
                item = event.get("item")
                if isinstance(item, dict) and item.get("type") == "agent_message":
                    text = item.get("text")
                    if item.get("phase") in (None, "final_answer") and isinstance(text, str):
                        self.text = text[:16000]
        else:
            if kind == "status" and event.get("phase") == "step_start":
                self.turn += 1
            elif kind == "text":
                text = event.get("text")
            elif kind == "final" or (kind == "status" and event.get("phase") == "turn_end"):
                reason = event.get("reason")
                error = reason.get("error") if isinstance(reason, dict) else None
                if isinstance(error, dict):
                    if error.get("code") == "QUOTA" or error.get("status") == 402:
                        self.error = "quota"
                    elif error.get("code") == "MISSING_CREDENTIAL":
                        self.error = "missing_credential"
                if kind == "final":
                    self.ok = isinstance(reason, dict) and reason.get("kind") == "completed"
                    self.failed = self.failed or not self.ok or bool(self.error)
                    if self.ok and isinstance(event.get("text"), str):
                        self.text = event["text"][:16000]
                        if self.text != self.last_text:
                            text = self.text
        if isinstance(text, str) and text.strip():
            self.last_text = text[:16000]
            return self.turn or 1, self.last_text
        return None


def _stop_process(proc: asyncio.subprocess.Process) -> None:
    try:
        if os.name == "nt":
            if proc.returncode is None:
                proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class LocalCliExecutor:
    """Run native turns when available, otherwise use the original single-shot transport."""

    def __init__(self, kind: str, root: Callable[[], str], *, enabled: bool, model_settings=None):
        self.executor_id = kind
        self._root = root
        self.enabled = enabled
        model_settings = model_settings if isinstance(model_settings, dict) else {}
        self.provider = str(model_settings.get('provider') or '')
        self.model = str(model_settings.get('model') or '')
        self.reasoning_effort = str(model_settings.get('reasoning_effort') or '')
        self.cli_path = model_settings.get('cli_path', '')
        self.refresh_launcher(*local_command(kind, self.cli_path))
        self._active: dict[str, asyncio.subprocess.Process] = {}
        self._stopped: set[str] = set()
        self._live = {}
        self._verified_workspace = None

    async def workspace_for_session(self, _session_id: str) -> Path:
        return local_workspace(self._root())

    async def probe_workspace(self):
        if os.name != 'nt' or self.executor_id != 'codex' or not self.available:
            return ''
        from .agent_codex_windows import probe
        try:
            root = local_workspace(self._root())
            home, _ = codex_config()
            config = home / 'config.toml'
            key = (self.command, root, config, config.stat().st_mtime_ns if config.is_file() else None,
                   Path(self.command[0]).stat().st_mtime_ns)
            cached = self._verified_workspace
            if cached and cached[0] == key and time.monotonic() < cached[1]:
                return cached[2]
            backend = await probe(self.command, self.env, root)
            if backend:
                self._verified_workspace = (key, time.monotonic() + 180, backend)
            return backend
        except (OSError, ValueError, RuntimeError):
            return ''

    def refresh_launcher(self, command, env):
        self.command, self.env = command, env
        self.available = bool(command and self.enabled)
        self.capabilities = frozenset({'start_task', 'cancel_task', 'dialogue'} if self.available else ())

    def send_instruction(self, task_id: str, text: str) -> bool:
        # Legacy synchronous runner contract cannot represent an async receipt.
        return False

    def instruction_open(self, task_id):
        channel = self._live.get(task_id)
        return bool(channel and channel.open)

    def offer_instruction(self, task_id, note):
        channel = self._live.get(task_id)
        return channel.offer(note) if channel else None

    def cancel_task(self, task_id: str) -> bool:
        proc = self._active.get(task_id)
        if "cancel_task" not in self.capabilities or not proc or proc.returncode is not None:
            return False
        self._stopped.add(task_id)
        job = getattr(proc, "solis_job", None)
        if job is not None:
            job.close()
        else:
            _stop_process(proc)
        return True

    async def start_task(self, request: Any) -> AgentRunResult:
        started = time.monotonic()
        native = getattr(request, 'live_instructions', False) is True
        result = await self._run_task(request, native=native)
        if result is not None:
            return result
        # Only a failed *pre-submission* handshake can reach this branch.
        remaining = min(request.total_seconds or MAX_RUN_SECONDS, MAX_RUN_SECONDS) - (time.monotonic() - started)
        if remaining <= 0:
            return AgentRunResult(error='local_executor_timeout')
        return await self._run_task(request, native=False, remaining=remaining)

    async def _run_task(self, request, *, native, remaining=None):
        from .agent_cli_live import LiveTurn, ProtocolError, ScopeError
        binary = Path(self.command[0]) if self.command else None
        if self.enabled and (not binary or (binary.is_absolute() and not binary.is_file())):
            self.refresh_launcher(*await asyncio.to_thread(local_command, self.executor_id, self.cli_path))
        command = self.command
        task_dir = request.workspace
        if not self.available or not task_dir or TIER_CODE not in request.allowed_tools.values():
            return AgentRunResult(error="local_executor_not_authorized", final_text="本地 CLI 需要独立工作目录和执行代码权限。")
        if request.cancel_requested():
            return AgentRunResult(cancelled=True)
        write = request.allowed_tools.get(ARTIFACT_WRITE_TOOL) == TIER_ARTIFACT
        policy = request.permission
        if policy not in PERMISSIONS:
            return AgentRunResult(error='local_executor_not_authorized')
        if not write and policy == 'workspace-write':
            policy = 'read-only'

        reflection = getattr(request, 'reflection', False) is True
        if reflection and (policy != 'read-only' or write or request.text_artifact_name or request.internal_handlers):
            return AgentRunResult(error='local_executor_not_authorized')
        dialogue = None if reflection else getattr(request, 'dialogue', None)
        if not isinstance(dialogue, dict):
            dialogue = None
        native_id = (dialogue or {}).get('native_id', '')
        if dialogue is not None:
            try:
                _native_turn(self.executor_id, ('-',), native_id)
            except (ValueError, TypeError):
                return AgentRunResult(error='dialogue_unavailable')
            if native_id and dialogue.get('cwd') != str(task_dir):
                return AgentRunResult(error='dialogue_unavailable')
        if self.executor_id == 'codex' and request.text_artifact_name:
            # SOLIS owns all writes in text-delivery mode.
            policy = 'read-only'
        live = None
        if native and dialogue is not None and self.executor_id in ('codex', 'dsh') and Path(command[0]).is_absolute():
            live = LiveTurn(self, request, policy)
        native_output = None
        if self.executor_id == "codex":
            try:
                from .agent_codex_windows import allow_mxc, server_args
                backend = (getattr(request, 'codex_backend', '') if os.name == 'nt'
                           and policy == 'workspace-write' and not reflection else '')
                if live:
                    args = server_args(policy, backend)
                else:
                    args = _codex_args(policy, self.model, self.reasoning_effort, reflection=reflection)
                    if backend == 'mxc' and allow_mxc(codex_config()[1]):
                        args = (*args[:-1], '-c', 'windows.sandbox="mxc"', '-')
            except ValueError as exc:
                return AgentRunResult(error='local_executor_config_failed', final_text=str(exc))
            if not live and request.text_artifact_name and write and os.name == 'nt':
                # CLI writes only its final result to an exclusive staging file, never a user-provided path.
                folder = Path(task_dir) / 'intermediate'
                if folder.resolve() != folder or not folder.is_dir():
                    return AgentRunResult(error='artifact_validation_failed')
                with tempfile.NamedTemporaryFile(dir=folder, delete=False, suffix='.json') as stream:
                    native_output = Path(stream.name)
                args = (*args[:-1], '--output-last-message', str(native_output), '-')
            patch_file = None
        elif self.executor_id == "agy":
            try:
                args = _agy_args(policy, self.model, self.reasoning_effort, reflection=reflection)
            except ValueError as exc:
                return AgentRunResult(error='local_executor_config_failed', final_text=str(exc))
            patch_file = None
        else:
            try:
                args, patch_file = _dsh_args(policy, self.model, self.provider, self.reasoning_effort, live=bool(live))
            except OSError:
                if live:
                    return None
                return AgentRunResult(error='local_executor_config_failed', final_text='无法准备本次 DSH 模型设置。')
        if dialogue is not None and not (live and live.codex):
            args = _native_turn(self.executor_id, args, native_id)
        # DSH headless reads workspace files; Codex can also receive original image bytes.
        images = getattr(request,'input_images',())
        if self.executor_id == 'codex' and not live and not reflection and isinstance(images,tuple) and images:
            args = (*args[:-1], *(f'--image={path}' for path in images), '-')
        try:
            env = {**os.environ, **self.env}
            if reflection:
                if self.executor_id == 'dsh':
                    # No user-installed tools, session or shared DSH work history.
                    env.update(HOME=str(task_dir), USERPROFILE=str(task_dir), DSH_HOME=str(task_dir))
                elif self.executor_id == 'codex':
                    args = (*args[:-1], '--ignore-rules', '-c', 'features.shell_tool=false', '-')
            if self.executor_id != "dsh":
                env.pop("DEEPSEEK_API_KEY", None)
            line_limit = 6 * MAX_TEXT_ARTIFACT_BYTES + MAX_LINE if live and live.codex else MAX_LINE
            if os.name == "nt":
                options = {'limit': line_limit} if line_limit != MAX_LINE else {}
                proc = await _start_windows(command + args, task_dir, env, **options)
            else:
                proc = await asyncio.create_subprocess_exec(*command, *args, cwd=task_dir,
                    env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, start_new_session=True, limit=line_limit)
        except (OSError, NotImplementedError):
            if patch_file is not None:
                patch_file.unlink(missing_ok=True)
            if native_output is not None and native_output.resolve() == native_output:
                native_output.unlink(missing_ok=True)
            return AgentRunResult(error="local_executor_launch_failed", final_text="无法安全启动本地 CLI，请检查运行账号、路径与系统权限。")
        self._active[request.task_id] = proc
        if request.cancel_requested():
            self.cancel_task(request.task_id)
        events = RunEvents(self.executor_id)
        progress = (_CliProgress(request) if not reflection
                    and getattr(request, 'on_step', None) and getattr(request, 'on_progress', None) else None)

        async def observe(event):
            observed = events.consume(event)
            if observed and request.on_text:
                await request.on_text("assistant", observed[0], observed[1])
            if progress:
                await progress.consume(event)

        async def drive() -> None:
            async def feed() -> None:
                try:
                    full_prompt = request.system_prompt + "\n\n" + request.prompt
                    payload = (json.dumps({"event": "user", "message": {"content": full_prompt}}, ensure_ascii=False) + "\n"
                               if self.executor_id == 'agy' else full_prompt)
                    proc.stdin.write(payload.encode("utf-8"))
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    proc.stdin.close()

            if live:
                await asyncio.wait_for(live.connect(proc), 15)
                if request.cancel_requested() or request.task_id in self._stopped:
                    return
                self._live[request.task_id] = live
                async for event in live.stream():
                    await observe(event)
                return
            writer = asyncio.create_task(feed())
            try:
                async for raw in proc.stdout:
                    try:
                        event = json.loads(raw)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    await observe(event)
                await proc.wait()
                await writer
            finally:
                writer.cancel()
                await asyncio.gather(writer, return_exceptions=True)

        try:
            # Cap unattended runs even if the legacy budget is unlimited.
            await asyncio.wait_for(drive(), remaining or min(request.total_seconds or MAX_RUN_SECONDS, MAX_RUN_SECONDS))
            if request.task_id in self._stopped or request.cancel_requested():
                return AgentRunResult(cancelled=True)
            if native_id and events.native_id != native_id:
                return AgentRunResult(error='dialogue_unavailable')
            final_text = events.text
            rpc_completed = live and live.codex
            if rpc_completed and request.text_artifact_name:
                final_text = live.final_text
                if len(final_text.encode('utf-8')) > MAX_TEXT_ARTIFACT_BYTES:
                    return AgentRunResult(error='artifact_validation_failed')
            if native_output is not None:
                # The event stream is a progress channel and historically clipped at 16k.
                # Codex's output-last-message file is the authoritative complete response.
                try:
                    final_text = read_native_output(native_output)
                except (OSError, UnicodeError, ValueError):
                    return AgentRunResult(error='artifact_validation_failed')
            if (rpc_completed or proc.returncode == 0) and events.ok and not events.failed and final_text.strip():
                if dialogue is not None and events.native_id:
                    dialogue.update(native_id=events.native_id, cwd=str(task_dir))
                return AgentRunResult(ok=True, final_text=final_text)
            if events.error == "quota":
                return AgentRunResult(error="dsh_quota_exhausted", final_text=DSH_QUOTA_MESSAGE)
            if events.error == "missing_credential":
                return AgentRunResult(error="dsh_missing_credential", final_text="DSH headless 缺少当前模型凭据；请在 AstrBot 同一运行账号下的 DSH 模型设置中配置后重试。")
            if self.executor_id == 'codex':
                # Keep bounded protocol facts for diagnosis, never stderr, commands or account data.
                status = '明确失败或会话不一致' if events.failed else '已完成' if events.ok else '未确认完成'
                source = 'Codex' if rpc_completed else f'Codex 退出码 {proc.returncode}'
                detail = (f'{source}，轮次{status}，'
                          f'最终回复{"非空" if final_text.strip() else "为空"}，异常事件 {events.diagnostics} 次。')
                return AgentRunResult(error='local_executor_failed', final_text=detail)
            return AgentRunResult(error="local_executor_failed", final_text="本地 CLI 未返回成功终态，请检查本机登录及 CLI 设置。")
        except (asyncio.TimeoutError, ValueError, ProtocolError, OSError, KeyError, TypeError, AttributeError) as exc:
            if request.task_id in self._stopped or request.cancel_requested():
                return AgentRunResult(cancelled=True)
            if isinstance(exc, ScopeError):
                return AgentRunResult(error='dialogue_unavailable', final_text='执行器返回的会话或授权不一致，未派单。')
            if live and not live.submitted:
                return None
            if isinstance(exc, asyncio.TimeoutError):
                return AgentRunResult(error="local_executor_timeout", final_text="本地 CLI 超时，未自动重跑。")
            if live:
                return AgentRunResult(error='local_executor_failed', final_text='执行连接中断或回执不完整，未自动重跑。')
            if not isinstance(exc, ValueError):
                raise
            return AgentRunResult(error="local_executor_output_limit", final_text="本地 CLI 输出单行超限，已结束执行。")
        finally:
            if live:
                live.close()
                self._live.pop(request.task_id, None)
                proc.stdin.close()
            if native_output is not None and native_output.resolve() == native_output:
                try:
                    native_output.unlink(missing_ok=True)
                except OSError:
                    pass
            if patch_file is not None:
                try:
                    patch_file.unlink(missing_ok=True)
                except OSError:
                    pass
            self._active.pop(request.task_id, None)
            self._stopped.discard(request.task_id)
            job = getattr(proc, "solis_job", None)
            if job is not None:
                job.close()
            else:
                _stop_process(proc)
            # A paused stdout transport can otherwise hold Process.wait open.
            if not proc.stdout.at_eof():
                try:
                    await asyncio.wait_for(proc.stdout.read(), 2)
                except (ValueError, asyncio.TimeoutError):
                    pass
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except asyncio.TimeoutError:
                pass


async def _start_windows(args, cwd, env, *, limit=MAX_LINE):
    from .agent_windows_job import WindowsJob

    job = WindowsJob()
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(*args, cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=limit,
            **_windows_hidden_kwargs())
        # Attach before sending the task. If nested jobs are forbidden, fail closed.
        job.assign(proc.pid)
        proc.solis_job = job
        return proc
    except BaseException:
        job.close()
        if proc is not None:
            _stop_process(proc)
            await proc.communicate()
        raise
