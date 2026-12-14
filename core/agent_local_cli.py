"""Local-only CLI transports. No shell, remote transport, or web-supplied executable."""
from __future__ import annotations

import asyncio
import re
import os
import secrets
import time
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
from typing import Any, Callable
import json

from .agent_tools import ARTIFACT_WRITE_TOOL, TIER_ARTIFACT, TIER_CODE
from .ports import AgentRunResult

EXECUTOR_NAMES = {"astrbot": "AstrBot 官方 Agent", "codex": "Codex", "dsh": "DeepSeek Harness"}
LOCAL_EXECUTORS = ("codex", "dsh")
SETTINGS_KEY = "agent-executor-settings-v1"
MAX_LINE = 1024 * 1024
MAX_RUN_SECONDS = 900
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
        if kind != 'codex' or effort not in ('minimal', 'low', 'medium', 'high', 'xhigh'):
            effort = ''
        models[kind] = {'provider': provider, 'model': model, 'reasoning_effort': effort}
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
    return {**extra, "enabled": enabled, "default": default if default in enabled else "astrbot",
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


TEXT_OUTPUTS = {'.txt', '.md', '.csv', '.json', '.py', '.html', '.css', '.js', '.ts'}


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


def local_command(kind: str) -> tuple[tuple[str, ...], dict[str, str]]:
    """Use an explicit absolute path, PATH, or the fixed installed DSH launcher."""
    if kind not in LOCAL_EXECUTORS:
        raise ValueError("未知的本地执行器")
    setting = str(os.environ.get(f"SOLIS_{kind.upper()}_CLI", "") or "").strip()
    path = Path(setting) if setting else Path(shutil.which(kind) or "")
    if not setting and kind == "dsh" and os.name == "nt" and not path.is_file():
        path = Path.home() / "AppData/Local/Programs/DeepSeek Harness/resources/runtime/cli/bin/dsh.cmd"
    if not path.is_absolute() or not path.is_file():
        return (), {}
    try:
        path = path.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        return (), {}
    if os.name == "nt":
        if kind == "dsh" and path.name.lower() == "dsh.cmd" and path.parent.parts[-4:] == ("resources", "runtime", "cli", "bin"):
            resources = path.parents[3]
            executable = resources.parent / "DeepSeek Harness.exe"
            entry = resources / "app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
            if executable.is_file() and (resources / "app.asar").is_file():
                return (str(executable), "--expose-internals", str(entry)), {"ELECTRON_RUN_AS_NODE": "1"}
            return (), {}
        if path.suffix.lower() != ".exe":
            return (), {}
    elif not os.access(path, os.X_OK):
        return (), {}
    return (str(path),), {}


def probe_local_version(kind: str) -> dict[str, Any]:
    """Only run the installed CLI's version flag. Never return stdout or local paths."""
    command, extra = local_command(kind)
    if not command:
        return {"ok": False, "reason": "宿主未找到可用的 CLI，请检查命令路径。"}
    try:
        result = subprocess.run(
            (*command, "--version"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=8, env={**os.environ, **extra},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "启动超时，请检查本机 CLI。"}
    except OSError:
        return {"ok": False, "reason": "命令无法启动，请检查宿主账号的运行权限。"}
    version = re.fullmatch(rb"(?:(?:codex-cli|dsh) )?(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]{1,32})?)", result.stdout.strip())
    if result.returncode or not version:
        return {"ok": False, "reason": "未取得有效版本，请检查 CLI 安装。"}
    return {"ok": True, "version": version[1].decode("ascii")}


async def probe_local_connection(kind: str, registry=None) -> dict[str, Any]:
    """Verify the configured CLI/model can obtain a response without accessing task files."""
    version = await asyncio.to_thread(probe_local_version, kind)
    if not version.get("ok"):
        return version
    try:
        model_settings = getattr(registry, "models", {}).get(kind, {}) if registry is not None else {}
        return await _probe_local_model(kind, version["version"], model_settings)
    except (OSError, ValueError, RuntimeError):
        return {"ok": False, "reason": "无法安全启动连接测试。"}


def _probe_model_result(events: RunEvents, token: str, returncode: int | None, version: str,
                        elapsed_ms: int) -> dict[str, Any]:
    if events.error == "missing_credential":
        return {"ok": False, "reason": "未检测到可用的模型登录。"}
    if returncode != 0 or not events.ok or events.failed or events.text.strip() != token:
        return {"ok": False, "reason": "执行器已启动，但未取得有效模型响应；请检查登录状态与网络连接。"}
    return {"ok": True, "version": version, "latency_ms": elapsed_ms}


async def _probe_local_model(kind: str, version: str, model_settings=None) -> dict[str, Any]:
    command, extra = local_command(kind)
    if not command:
        return {"ok": False, "reason": "未找到可用的本地执行器。"}
    token = "SOLIS-CHECK-" + secrets.token_hex(6)
    prompt = f"仅回复这一串校验码，不要添加其他内容：{token}"
    model_settings = model_settings if isinstance(model_settings, dict) else {}
    model = str(model_settings.get("model") or "").strip()
    provider = str(model_settings.get("provider") or "").strip()
    effort = str(model_settings.get("reasoning_effort") or "").strip()
    args = (("exec", "--ignore-user-config", "-c", 'approval_policy="never"', "--sandbox", "read-only",
             "--skip-git-repo-check", "--ephemeral", "--json", "-") if kind == "codex" else
            ("headless", "--json", "--permission-mode", "read-only", "--approval-policy", "never", "-"))
    if kind == "codex" and model:
        args = (*args[:-1], "--model", model, "-")
    if kind == "codex" and effort:
        args = (*args[:-1], "-c", f'model_reasoning_effort="{effort}"', "-")
    patch_file = None
    if kind == "dsh" and model:
        try:
            patch_file = Path(tempfile.mkstemp(prefix="solis-model-check-", suffix=".yml")[1])
            config = {"model": model}
            if provider:
                config["provider"] = provider
            patch_file.write_text(json.dumps([{"id": "agent-default-model", "config": config}], ensure_ascii=False), encoding="utf-8")
            args = (args[0], "--patch", str(patch_file), *args[1:])
        except OSError:
            return {"ok": False, "reason": "无法准备本次 DSH 模型设置。"}
    def cleanup_patch():
        if patch_file is not None:
            patch_file.unlink(missing_ok=True)
    env = {**os.environ, **extra}
    if kind != "dsh":
        env.pop("DEEPSEEK_API_KEY", None)
    started = time.perf_counter()
    events = RunEvents(kind)
    with tempfile.TemporaryDirectory(prefix="solis-connection-check-") as workdir:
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
            cleanup_patch()
            return {"ok": False, "reason": "无法启动本地执行器。"}

        async def collect() -> None:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(prompt.encode("utf-8"))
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
            cleanup_patch()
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
    cleanup_patch()
    return result


class RunEvents:
    """Recognize only structured terminal events and public assistant text."""

    def __init__(self, kind: str):
        self.kind = kind
        self.ok = False
        self.failed = False
        self.text = ""
        self.error = ""
        self.turn = 0
        self.last_text = ""

    def consume(self, event: dict[str, Any]) -> tuple[int, str] | None:
        kind = event.get("type")
        text = None
        if self.kind == "codex":
            if kind == "turn.started":
                self.turn += 1
            elif kind == "turn.completed":
                self.ok = True
            elif kind in ("turn.failed", "error"):
                self.failed = True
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
            elif kind == "final":
                reason = event.get("reason")
                self.ok = isinstance(reason, dict) and reason.get("kind") == "completed"
                self.failed = not self.ok
                error = reason.get("error") if isinstance(reason, dict) else None
                if isinstance(error, dict) and error.get("code") == "MISSING_CREDENTIAL":
                    self.error = "missing_credential"
                if self.ok and isinstance(event.get("text"), str):
                    self.text = event["text"][:16000]
                    if not self.last_text:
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
    """One-shot CLI runs; neither adapter claims native approvals or live steering."""

    def __init__(self, kind: str, root: Callable[[], str], *, enabled: bool, model_settings=None):
        self.executor_id = kind
        self._root = root
        self.enabled = enabled
        model_settings = model_settings if isinstance(model_settings, dict) else {}
        self.provider = str(model_settings.get('provider') or '')
        self.model = str(model_settings.get('model') or '')
        self.reasoning_effort = str(model_settings.get('reasoning_effort') or '')
        self.command, self.env = local_command(kind)
        self._active: dict[str, asyncio.subprocess.Process] = {}
        self._stopped: set[str] = set()
        self.available = bool(self.command and enabled)
        self.capabilities = frozenset({"start_task", "cancel_task"} if self.available else ())

    async def workspace_for_session(self, _session_id: str) -> Path:
        root = self._root()
        if not root or not Path(root).is_absolute():
            raise ValueError("本地执行器缺少可用的插件数据目录")
        return Path(root) / "local_agent_workspaces"

    def send_instruction(self, task_id: str, text: str) -> bool:
        return False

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
        native_output = None
        if self.executor_id == "codex":
            # In text-delivery mode SOLIS owns the write; the worker needs no file access.
            if request.text_artifact_name:
                policy = "read-only"
            args = ("exec", "--ignore-user-config", "-c", 'approval_policy="never"', "--sandbox", policy,
                    "--skip-git-repo-check", "--ephemeral", "--json", "-")
            if self.model:
                args = (*args[:-1], "--model", self.model, "-")
            if self.reasoning_effort:
                args = (*args[:-1], "-c", f'model_reasoning_effort="{self.reasoning_effort}"', "-")
            if request.text_artifact_name and write and os.name == 'nt':
                # CLI writes only its final result to an exclusive staging file, never a user-provided path.
                folder = Path(task_dir) / 'intermediate'
                if folder.resolve() != folder or not folder.is_dir():
                    return AgentRunResult(error='artifact_validation_failed')
                with tempfile.NamedTemporaryFile(dir=folder, delete=False, suffix='.json') as stream:
                    native_output = Path(stream.name)
                args = (*args[:-1], '--output-last-message', str(native_output), '-')
        else:
            args = ("headless", "--json", "--permission-mode", policy, "--approval-policy", "never", "-")
        patch_file = None
        if self.executor_id == "dsh" and self.model:
            try:
                fd, patch_name = tempfile.mkstemp(prefix="solis-model-", suffix=".yml")
                with os.fdopen(fd, "w", encoding="utf-8") as patch_stream:
                    config = {"model": self.model}
                    if self.provider:
                        config["provider"] = self.provider
                    patch_stream.write(json.dumps([{"id": "agent-default-model", "config": config}], ensure_ascii=False))
                patch_file = Path(patch_name)
                args = (args[0], "--patch", str(patch_file), *args[1:])
            except OSError:
                return AgentRunResult(error="local_executor_config_failed", final_text="无法准备本次 DSH 模型设置。")
        try:
            env = {**os.environ, **self.env}
            if reflection:
                if self.executor_id == 'dsh':
                    # No user-installed tools, session or shared DSH work history.
                    env.update(HOME=str(task_dir), USERPROFILE=str(task_dir), DSH_HOME=str(task_dir))
                else:
                    args = (*args[:-1], '--ignore-rules', '-c', 'features.shell_tool=false', '-')
            if self.executor_id != "dsh":
                env.pop("DEEPSEEK_API_KEY", None)
            if os.name == "nt":
                proc = await _start_windows(command + args, task_dir, env)
            else:
                proc = await asyncio.create_subprocess_exec(*command, *args, cwd=task_dir,
                    env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, start_new_session=True, limit=MAX_LINE)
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

        async def drive() -> None:
            async def feed() -> None:
                try:
                    proc.stdin.write((request.system_prompt + "\n\n" + request.prompt).encode("utf-8"))
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    proc.stdin.close()

            writer = asyncio.create_task(feed())
            try:
                async for raw in proc.stdout:
                    try:
                        event = json.loads(raw)
                    except (ValueError, UnicodeError):
                        continue
                    observed = events.consume(event) if isinstance(event, dict) else None
                    if observed and request.on_text:
                        await request.on_text("assistant", observed[0], observed[1])
                await proc.wait()
                await writer
            finally:
                writer.cancel()
                await asyncio.gather(writer, return_exceptions=True)

        try:
            # Cap unattended runs even if the legacy budget is unlimited.
            await asyncio.wait_for(drive(), min(request.total_seconds or MAX_RUN_SECONDS, MAX_RUN_SECONDS))
            if request.task_id in self._stopped:
                return AgentRunResult(cancelled=True)
            final_text = events.text
            if native_output is not None:
                # The event stream is a progress channel and historically clipped at 16k.
                # Codex's output-last-message file is the authoritative complete response.
                try:
                    final_text = read_native_output(native_output)
                except (OSError, UnicodeError, ValueError):
                    return AgentRunResult(error='artifact_validation_failed')
            if proc.returncode == 0 and events.ok and not events.failed and final_text.strip():
                return AgentRunResult(ok=True, final_text=final_text)
            if events.error == "missing_credential":
                return AgentRunResult(error="dsh_missing_credential", final_text="DSH headless 缺少当前模型凭据；请在 AstrBot 同一运行账号下的 DSH 模型设置中配置后重试。")
            return AgentRunResult(error="local_executor_failed", final_text="本地 CLI 未返回成功终态，请检查本机登录及 CLI 设置。")
        except asyncio.TimeoutError:
            return AgentRunResult(error="local_executor_timeout", final_text="本地 CLI 超时，未自动重跑。")
        except ValueError:
            return AgentRunResult(error="local_executor_output_limit", final_text="本地 CLI 输出单行超限，已结束执行。")
        finally:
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


async def _start_windows(args, cwd, env):
    from .agent_windows_job import WindowsJob

    job = WindowsJob()
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(*args, cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=MAX_LINE)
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
