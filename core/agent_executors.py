"""SOLIS 后台执行协议。执行器不持有消息通道，任务事实只从原账本读取。"""
from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

from . import agent_tasks as ledger
from .ports import AgentRunnerPort, AgentRunResult
from .agent_local_cli import EXECUTOR_NAMES, LOCAL_EXECUTORS, LocalCliExecutor, settings_from, dispatch_policy, PERMISSIONS
from pathlib import Path


@dataclass(frozen=True)
class ExecutionRequest:
    session_id: str
    task_id: str
    goal: str
    prompt: str
    system_prompt: str
    allowed_tools: Mapping[str, str]
    internal_handlers: Mapping[str, Any]
    max_steps: int
    call_timeout: float
    total_seconds: float
    on_step: Callable
    on_progress: Callable
    cancel_requested: Callable[[], bool]
    workspace: Path | None = None
    on_text: Callable | None = None
    text_artifact_name: str = ""
    permission: str = "workspace-write"
    reflection: bool = False
    input_images: tuple[str, ...] = ()
    dialogue: dict[str, Any] | None = None
    live_instructions: bool = False
    codex_backend: str = ""


class TaskExecutor(Protocol):
    executor_id: str
    available: bool
    capabilities: frozenset[str]

    async def start_task(self, request: ExecutionRequest) -> AgentRunResult: ...
    def send_instruction(self, task_id: str, text: str) -> bool: ...
    def cancel_task(self, task_id: str) -> bool: ...


class AstrBotExecutor:
    """兼容既有宿主端口；不把 SOLIS 的等待恢复误报为宿主原生暂停/恢复。"""

    executor_id = ledger.DEFAULT_EXECUTOR_ID

    def __init__(self, runner: AgentRunnerPort | None):
        self.runner = runner
        run = getattr(runner, "run_task", None)
        self.available = callable(run)
        self.workspace_for_session = getattr(runner, "workspace_for_session", None)
        capabilities = set()
        if self.available:
            capabilities.add("start_task")
            try:
                params = inspect.signature(run).parameters
            except (TypeError, ValueError):
                params = {}
            capabilities.update({"on_step", "on_progress", "cancel_requested", "on_text", "dialogue", "input_images"}.intersection(params))
            if callable(getattr(runner, "follow_up", None)):
                capabilities.add("send_instruction")
            if callable(getattr(runner, "request_stop", None)):
                capabilities.add("cancel_task")
        self.capabilities = frozenset(capabilities)

    async def start_task(self, request: ExecutionRequest) -> AgentRunResult:
        if not self.available:
            return AgentRunResult(used_official_runner=False, error="no_agent_runner")
        callbacks = {key: getattr(request, key) for key in ("on_step", "on_progress", "cancel_requested", "on_text", "dialogue", "input_images")
                     if key in self.capabilities}
        return await self.runner.run_task(
            session_id=request.session_id, task_id=request.task_id, goal=request.goal,
            prompt=request.prompt, system_prompt=request.system_prompt,
            allowed_tools=request.allowed_tools, internal_handlers=request.internal_handlers,
            max_steps=request.max_steps, call_timeout=request.call_timeout,
            total_seconds=request.total_seconds, **callbacks,
        )

    def send_instruction(self, task_id: str, text: str) -> bool:
        return "send_instruction" in self.capabilities and bool(self.runner.follow_up(task_id, text))

    def cancel_task(self, task_id: str) -> bool:
        return "cancel_task" in self.capabilities and bool(self.runner.request_stop(task_id))


@dataclass
class Execution:
    """从排队到收尾固定同一个实例；运行中替换宿主只影响后续任务。"""

    task_id: str
    session_id: str
    executor: TaskExecutor | None
    phase: str = "queued"
    pending_inputs: dict | None = None
    requester: str = ''
    inbound: dict = field(default_factory=dict, repr=False)
    replacement: Any = field(default=None, repr=False)
    superseded_by: str = ''
    stop_delivery: bool = False

    async def start_task(self, request: ExecutionRequest) -> AgentRunResult:
        if (self.phase != "queued" or not self.executor or
                (request.task_id, request.session_id) != (self.task_id, self.session_id)):
            raise ValueError("执行器绑定不匹配或任务已启动")
        self.phase = "running"
        try:
            return await self.executor.start_task(request)
        finally:
            self.phase = 'settling' if self.requester else 'finishing'

    @property
    def can_cancel(self) -> bool:
        return self.phase in ("queued", "settling") or bool(
            self.phase == "running" and self.executor
            and {"cancel_task", "cancel_requested"} & self.executor.capabilities
        )

    @property
    def can_instruct(self) -> bool:
        if self.phase != 'running' or not self.executor or self.replacement or self.superseded_by:
            return False
        probe = getattr(self.executor, 'instruction_open', None)
        return bool('send_instruction' in self.executor.capabilities or probe and probe(self.task_id))

    def control(self, operation: str, text: str = "") -> str:
        # 排队取消由引擎消费。追加要求不能冒充审批、回答问题或恢复执行。
        if self.phase in ("queued", "settling") and operation == "cancel_task":
            return "queued"
        if self.phase != "running" or self.executor is None:
            return "inactive"
        caps = self.executor.capabilities
        try:
            if operation == "send_instruction" and operation in caps and text:
                return "accepted" if self.executor.send_instruction(self.task_id, text) else "rejected"
            if operation == "cancel_task":
                if operation in caps and self.executor.cancel_task(self.task_id):
                    return "accepted"
                # AstrBot 在准备 provider 时还没有原生 runner，可在首次调用前检查取消。
                if "cancel_requested" in caps:
                    return "pending"
                if operation in caps:
                    return "rejected"
        except Exception:
            return "failed"
        return "unsupported"


class ExecutorRegistry:
    """注册表只保存能力与活动绑定。查询不依赖在线执行器，也不重建第二份任务历史。"""

    def __init__(self, db: Any):
        self._db = db
        self._executors: dict[str, TaskExecutor] = {}
        self._active: dict[str, Execution] = {}
        self.default_id = ledger.DEFAULT_EXECUTOR_ID
        self.astrbot_provider_id = ""
        self.record_text = True
        self.models = {kind: {"model": "", "reasoning_effort": ""} for kind in LOCAL_EXECUTORS}
        self.routing_prompt = ""
        self.policy = dispatch_policy(None, [])
        self.legacy = True
        self.text_epoch = 0
        self.clarifications: dict[tuple[str, str], dict] = {}
        self.downloads: dict[tuple[str, str], Any] = {}

    def configure(self, raw: Any, root: Callable[[], str]) -> dict[str, Any]:
        settings = settings_from(raw)
        for kind in LOCAL_EXECUTORS:
            self.register(LocalCliExecutor(kind, root, enabled=kind in settings["enabled"], model_settings=settings["models"].get(kind)), replace=True)
        self.default_id = settings["default"]
        self.astrbot_provider_id = settings.get("astrbot_provider_id", "")
        self.models = settings["models"]
        self.routing_prompt = settings["routing_prompt"]
        self.legacy = 'policy' not in settings
        self.policy = settings.get('policy') or dispatch_policy(None, [])
        if raw is None:
            # No previous executor settings: all sources follow the official default.
            # Only a persisted, pre-policy installation needs compatibility overrides.
            self.policy['overrides'] = {}
        if self.record_text != settings["record_text"]:
            self.text_epoch += 1
            self.record_text = settings["record_text"]
        return settings

    def full_permits(self, session, owner):
        platform, sep, _ = str(session or '').partition(':')
        return bool(sep and owner and self.policy.get('full_scope') == {'platform': platform, 'owner': owner})

    def permits(self, role, user, session=''):
        if role in ('owner', 'self'):
            return True
        if role != 'member':
            return False
        access = self.policy['access']
        if not user:
            return self.legacy
        platform, sep, _ = str(session or '').partition(':')
        listed = ('/' not in user and user in self.policy['ids']) or bool(
            sep and f'{platform}/{user}' in self.policy['ids'])
        return access == 'all' or (access == 'allow' and listed) or (access == 'deny' and not listed)

    def select(self, role, preference=''):
        if role in self.policy['overrides']:
            return self.policy['overrides'][role]
        if (self.policy['choose'] and preference in EXECUTOR_NAMES and self.available(preference)):
            return preference
        return self.default_id

    def permission(self, role, previous=None):
        ceiling = PERMISSIONS.index(self.policy['permission'])
        if role != 'owner':
            ceiling = min(ceiling, 1)
        if previous is not None:
            granted = previous.get('permission', 'workspace-write')
            ceiling = min(ceiling, PERMISSIONS.index(granted) if granted in PERMISSIONS else 0)
        return PERMISSIONS[ceiling]

    def authorized(self, task, owner):
        cp = ledger.checkpoint_of(task)
        user = str(cp.get('requested_by') or task.get('requested_by') or '')
        role = 'self' if cp.get('autonomous') is True else 'owner' if user and user == owner else 'member'
        if not self.permits(role, user, task.get('session_id')):
            return False
        kind = ledger.executor_id_of(task)
        if kind not in LOCAL_EXECUTORS:
            return True
        if not owner or (role != 'owner' and (self.legacy or not cp.get('permission') or cp['permission'] == 'danger-full-access')):
            return False
        if cp.get('permission') == 'danger-full-access' and not self.full_permits(task.get('session_id'), owner):
            return False
        if not self.legacy:
            # A local permission is a single capability. Artifact registration alone
            # cannot authorize a different CLI mode after settings have changed.
            if cp.get('permission') != self.permission(role, cp):
                return False
            if f"{kind}:{cp['permission']}" not in ledger.scoped_tools(task, self.local_tools(kind, role, cp)):
                return False
        return self.available(kind) and (kind == self.select(role) or (
            self.policy['choose'] and role not in self.policy['overrides']))

    def local_tools(self, kind, role, previous=None):
        from . import agent_tools as tools
        mode = self.permission(role, previous)
        result = {f'{kind}:{mode}': tools.TIER_CODE}
        if mode != 'read-only':
            result[tools.ARTIFACT_WRITE_TOOL] = tools.TIER_ARTIFACT
        return result

    def register(self, executor: TaskExecutor, *, replace: bool = False) -> None:
        key = executor.executor_id
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", key):
            raise ValueError("无效执行器标识")
        if key in self._executors and not replace:
            raise ValueError(f"执行器已注册：{key}")
        self._executors[key] = executor

    def resolve(self, executor_id: str) -> TaskExecutor | None:
        return self._executors.get(executor_id)

    def available(self, executor_id: str) -> bool:
        executor = self.resolve(executor_id)
        return bool(executor and executor.available and "start_task" in executor.capabilities)

    def describe(self) -> list[dict[str, Any]]:
        return [{"id": key, "name": EXECUTOR_NAMES.get(key, key), "available": self.available(key),
                 "detected": bool(getattr(executor, "command", executor.available)),
                 "enabled": bool(getattr(executor, "enabled", True)),
                 "default": key == self.default_id,
                 "capabilities": sorted(executor.capabilities - {"on_text"})}
                for key, executor in sorted(self._executors.items())]

    def bind(self, task: Mapping[str, Any]) -> Execution:
        key = str(task["task_id"])
        if key in self._active:
            raise ValueError("任务已有执行器绑定")
        execution = Execution(key, str(task["session_id"]), self.resolve(ledger.executor_id_of(task)))
        execution.requester = str(ledger.checkpoint_of(task).get('requested_by') or '')
        self._active[key] = execution
        return execution

    def in_session(self, session: str) -> tuple[Execution, ...]:
        return tuple(ex for ex in self._active.values() if ex.session_id == session)

    def active(self, task_id: str) -> Execution | None:
        return self._active.get(task_id)

    def release(self, execution: Execution) -> None:
        if self.active(execution.task_id) is execution:
            del self._active[execution.task_id]

    def _native(self, session_id: str, task_id: str, operation: str, *args: str) -> str:
        """Only a live adapter may accept native operations. Never fall back to free text."""
        binding = self.active(task_id)
        if not binding or binding.session_id != session_id or binding.phase != "running":
            return "inactive"
        adapter = binding.executor
        if adapter is None or operation not in adapter.capabilities:
            return "unsupported"
        method = getattr(adapter, operation, None)
        if not callable(method) or inspect.iscoroutinefunction(method):
            return "unsupported"
        if not all(arg.strip() for arg in args):
            return "rejected"
        try:
            return "accepted" if method(task_id, *args) is True else "rejected"
        except Exception:
            return "failed"

    def pause_task(self, session_id: str, task_id: str) -> str:
        return self._native(session_id, task_id, "pause_task")

    def resume_task(self, session_id: str, task_id: str) -> str:
        return self._native(session_id, task_id, "resume_task")

    def answer_question(self, session_id: str, task_id: str, question_id: str = "", answer: str = "") -> str:
        return self._native(session_id, task_id, "answer_question", question_id, answer)

    def resolve_approval(self, session_id: str, task_id: str, approval_id: str = "", decision: str = "") -> str:
        return self._native(session_id, task_id, "resolve_approval", approval_id, decision)

    async def get_status(self, session_id: str, task_id: str, *, detail: bool = False) -> dict[str, Any] | None:
        if not session_id.strip() or not task_id.strip():
            return None
        row = await self._db.call("get_agent_task", task_id)
        if not row or row.get("session_id") != session_id or row.get("task_id") != task_id:
            return None
        return ledger.task_view(row, detail=detail)

    async def get_events(self, session_id: str, task_id: str) -> list[dict[str, Any]] | None:
        """持久化变化按序排列，附最近步骤快照；不返回原始参数、摘要或检查点。"""
        view = await self.get_status(session_id, task_id)
        if view is None:
            return None
        events = await self._db.call("agent_task_events", session_id, task_id)
        return events + [dict(kind="step", tool=step["tool"], status=step["status"],
                              at=step["started_at"], duration_ms=step["duration_ms"])
                         for step in view["step_log"]]

    async def get_result(self, session_id: str, task_id: str) -> dict[str, Any] | None:
        view = await self.get_status(session_id, task_id)
        return view if view and view["done"] else None

    async def get_artifacts(self, session_id: str, task_id: str) -> list[dict[str, Any]] | None:
        if not await self.get_status(session_id, task_id):
            return None
        rows = await self._db.call("list_agent_artifacts", session_id=session_id, task_id=task_id, limit=50)
        return [{k: v for k, v in ledger.artifact_view(row).items() if k != "path"} for row in rows]
