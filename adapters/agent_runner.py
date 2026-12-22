"""AstrBot 官方 ToolLoopAgentRunner 适配层（AgentRunnerPort 实现，支持中途打断与 Follow-up 插话）。"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any, Mapping

from ..core import agent_tools as agent_policy
from ..core.defaults import DEFAULT_AGENT_TOOL_TIMEOUT
from ..core.ports import AgentRunResult, AgentStepRecord

if TYPE_CHECKING:
    from ..main import VirtualWorldPlugin

_ARTIFACT_TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "astrbot_file_write_tool": {
        "description": "把生成的 Markdown/文本产物写入当前任务专属的产物目录（必填 name 和 content）。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "纯文件名（不含路径斜杠），如 guide.md"},
                "content": {"type": "string", "description": "文件完整正文内容"},
            },
            "required": ["name", "content"],
        },
    },
    "astrbot_file_edit_tool": {
        "description": "更新写入当前任务产物目录的文件（提供 name 和更新后的 content）。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "文件名"},
                "content": {"type": "string", "description": "文件正文内容"},
            },
            "required": ["name", "content"],
        },
    },
    "astrbot_upload_file": {
        "description": "发送当前任务已生成的产物文件给用户（不传 filename 时默认发最近一份产物）。",
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "产物文件名"},
                "caption": {"type": "string", "description": "附带说明文字（可选）"},
            },
        },
    },
}


def _extract_call_result_text(tool_result: Any) -> tuple[bool, str]:
    """从 MCP CallToolResult 提取 (ok, 文本摘要)。"""

    if tool_result is None:
        return True, ""
    is_error = bool(getattr(tool_result, "isError", False))
    parts: list[str] = []
    for item in list(getattr(tool_result, "content", None) or ()):
        txt = getattr(item, "text", None)
        if txt:
            parts.append(str(txt))
    text = "\n".join(parts).strip()
    return (not is_error), text


def _build_internal_bridge_tool(name: str, spec: Mapping[str, Any], handler: Any) -> Any:
    """把插件内部能力封装成 AstrBot FunctionTool，交由 ToolLoopAgentRunner 统一调度。"""

    import mcp
    from astrbot.core.agent.tool import FunctionTool

    class _VWBridgeTool(FunctionTool):
        async def call(self, context: Any, **kwargs: Any) -> mcp.types.CallToolResult:
            fn = object.__getattribute__(self, "_vw_handler")
            res = await fn(dict(kwargs or {}))
            if isinstance(res, tuple) and len(res) == 2:
                ok_flag, body = bool(res[0]), str(res[1] or "")
            else:
                ok_flag, body = True, str(res or "")
            return mcp.types.CallToolResult(
                isError=not ok_flag,
                content=[mcp.types.TextContent(type="text", text=body or ("完成" if ok_flag else "失败"))],
            )

    params = dict(spec.get("parameters") or {"type": "object", "properties": {}})
    if "type" not in params:
        params["type"] = "object"
    params.setdefault("properties", {})
    tool = _VWBridgeTool(
        name=name,
        description=str(spec.get("description") or name),
        parameters=params,
    )
    object.__setattr__(tool, "_vw_handler", handler)
    return tool


_HOST_COMPUTER_TOOL_NAMES = (
    agent_policy.CODE_TOOL_NAMES
    | agent_policy.ARTIFACT_TOOL_NAMES
    | (agent_policy.SEND_TOOL_NAMES - {"send_message_to_user"})
    | {"astrbot_file_read_tool", "astrbot_grep_tool", "astrbot_get_execution_history"}
)


_SEARCH_CONFIG = {
    **{f"web_search_{name}": f"websearch_{name}_key" for name in
       ("tavily", "bocha", "brave", "firecrawl", "exa", "anysearch")},
    "web_search_baidu": "websearch_baidu_app_builder_key",
    "tavily_extract_web_page": "websearch_tavily_key",
    "firecrawl_extract_web_page": "websearch_firecrawl_key",
    "exa_get_contents": "websearch_exa_key",
}


def _import_computer_tools_util() -> Any:
    """Import AstrBot computer_tools.util across v4.20-v4.29 and v4.30+."""
    try:
        from astrbot.core.astr_agent_runtime.tools.computer_tools import util as mod

        return mod
    except ImportError:
        from astrbot.core.tools.computer_tools import util as mod

        return mod


def _runtime_computer_tools_v430(settings: Mapping[str, Any] | None) -> list[Any]:
    """Load dynamic runtime computer-use tools introduced in AstrBot v4.30+."""
    cfg = settings or {}
    runtime = str(cfg.get("computer_use_runtime") or "").strip()
    if runtime not in ("local", "sandbox"):
        return []
    try:
        from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor

        getter = getattr(FunctionToolExecutor, "_get_runtime_computer_tools", None)
        if not callable(getter):
            return []
        sandbox_cfg = cfg.get("sandbox")
        booter = sandbox_cfg.get("booter") if isinstance(sandbox_cfg, Mapping) else None
        raw = getter(runtime, booter)
        if isinstance(raw, Mapping):
            return list(raw.values())
        return list(raw or ())
    except Exception:
        return []


def _blocked_computer_tools(settings: Mapping[str, Any], run_context: Any) -> set[str]:
    """按宿主对当前角色的实际许可缩减工具，不改变事件角色或宿主设置。"""
    admin_only = settings.get("computer_use_require_admin", True) and (
        getattr(run_context.context.event, "role", None) != "admin"
    )
    local_exec = {"astrbot_execute_shell", "astrbot_shell_session", "astrbot_execute_python"}
    local_files = agent_policy.ARTIFACT_TOOL_NAMES | {"astrbot_file_read_tool", "astrbot_grep_tool"}
    denied = set(_HOST_COMPUTER_TOOL_NAMES - local_exec - local_files) if admin_only else set()
    if settings.get("computer_use_runtime") == "local":
        try:
            util_mod = _import_computer_tools_util()
            policy = util_mod.get_local_permission_policy(run_context)
            if policy.filesystem_scope == "none":
                denied.update(local_files)
            if not policy.allow_execution:
                denied.update(local_exec)
        except (ImportError, AttributeError, TypeError, KeyError):
            # 旧版没有本地策略接口，保留管理员门槛；最终权限仍由宿主检查。
            if admin_only:
                denied.update(local_exec | local_files)
    elif admin_only:
        denied.update(local_exec)
    return denied


def _collect_host_tools(
    manager: Any, allowed: Mapping[str, str], skip: set[str], *, computer_enabled: bool,
    settings: Mapping[str, Any] | None = None,
) -> list[Any]:
    """从 AstrBot FunctionToolManager（及 v4.30+ 运行时电脑工具）挑出当前允许且可用的宿主 / 插件 / MCP 工具。"""

    if manager is None and not computer_enabled:
        return []
    found: list[Any] = []
    seen = set(skip)
    candidates: list[Any] = list(getattr(manager, "func_list", None) or ()) if manager is not None else []
    iterator = getattr(manager, "iter_builtin_tools", None) if manager is not None else None
    if callable(iterator):
        try:
            candidates.extend(list(iterator() or ()))
        except Exception:
            pass
    if computer_enabled:
        candidates.extend(_runtime_computer_tools_v430(settings))
    for tool in candidates:
        tname = str(getattr(tool, "name", "") or "").strip()
        if not tname or tname in seen or tname not in allowed:
            continue
        tmod = str(type(tool).__module__ or "")
        is_computer_mod = (
            tmod.startswith("astrbot.core.tools.computer_tools.")
            or tmod.startswith("astrbot.core.astr_agent_runtime.tools.computer_tools.")
        )
        if not computer_enabled and (tname in _HOST_COMPUTER_TOOL_NAMES or is_computer_mod):
            continue
        # 只过滤 AstrBot 内置搜索。第三方同名工具可能使用自己的配置。
        is_builtin_search_mod = tmod in (
            "astrbot.core.tools.web_search_tools",
            "astrbot.core.astr_agent_runtime.tools.web_search_tools",
        )
        if is_builtin_search_mod and tname in _SEARCH_CONFIG and not (settings or {}).get(_SEARCH_CONFIG[tname]):
            continue
        if not bool(getattr(tool, "active", True)):
            continue
        seen.add(tname)
        found.append(tool)
    return found


def _append_native_skills_hint(system_prompt: str, tool_set: Any, *, skills_root: Any = None) -> str:
    """若宿主激活了原生 SKILL.md 且当前有读取/执行/官方技能管理工具，拼接官方 Skills 清单。"""

    has_reader = any(
        tool_set.get_tool(name) is not None
        for name in (
            agent_policy.OFFICIAL_SKILL_MANAGE_TOOL,
            "astrbot_file_read_tool",
            "astrbot_execute_shell",
            "astrbot_shell_session",
        )
    )
    if not has_reader:
        return system_prompt
    try:
        from astrbot.core.skills.skill_manager import build_skills_prompt

        from ..core.astrbot_skills_bridge import _manager

        mgr = _manager(skills_root)
        skills = mgr.list_skills(active_only=True)
        if not skills:
            return system_prompt
        block = build_skills_prompt(skills)
        if block:
            return (system_prompt + "\n\n" + block).strip()
    except Exception:
        pass
    return system_prompt


class AstrBotAgentRunner:
    """直接驱动 AstrBot 官方 ``ToolLoopAgentRunner``，支持工具执行、打断与插话。"""

    def __init__(self, plugin: "VirtualWorldPlugin") -> None:
        self.plugin = plugin
        self._active_runners: dict[str, Any] = {}

    async def workspace_for_session(self, session_id: str):
        """Use the same host workspace as the local computer tools (v4.20-v4.30+ compatible)."""
        from pathlib import Path
        import tempfile

        db = getattr(self.plugin.context, "_db", None)
        if db is not None:
            try:
                from astrbot.core.workspace import resolve_workspace_root_for_umo

                return await resolve_workspace_root_for_umo(session_id, db)
            except Exception:
                pass
        try:
            util_mod = _import_computer_tools_util()
            return util_mod.workspace_root(session_id)
        except Exception:
            pass
        # Fallback when AstrBot v4.30+ relocates internal workspace helpers
        safe_sid = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(session_id or "default"))[:64]
        base = Path(getattr(self.plugin, "data_dir", None) or tempfile.gettempdir()) / "agent_workspaces" / (safe_sid or "default")
        base.mkdir(parents=True, exist_ok=True)
        return base

    def request_stop(self, task_id: str) -> bool:
        runner = self._active_runners.get(str(task_id or ""))
        if runner is None or not hasattr(runner, "request_stop"):
            return False
        runner.request_stop()
        return True

    def follow_up(self, task_id: str, message_text: str) -> bool:
        runner = self._active_runners.get(str(task_id or ""))
        if runner is None or not hasattr(runner, "follow_up"):
            return False
        ticket = runner.follow_up(message_text=str(message_text or ""))
        return ticket is not None

    async def _resolve_provider_id(self, context: Any, session_id: str) -> str:
        getter = getattr(self.plugin, "_configured_agent_provider_id", None)
        pid = str(getter() if callable(getter) else "" or "").strip()
        if not pid:
            pid = str(getattr(self.plugin, "llm_provider_id", "") or "").strip()
        if not pid and session_id:
            try:
                pid = str(await context.get_current_chat_provider_id(session_id) or "").strip()
            except Exception:
                pid = ""
        return pid

    async def run_task(
        self,
        *,
        session_id: str,
        task_id: str,
        goal: str,
        prompt: str,
        system_prompt: str,
        allowed_tools: Mapping[str, str],
        internal_handlers: Mapping[str, Any],
        max_steps: int,
        call_timeout: float,
        total_seconds: float,
        on_step: Any = None,
        on_progress: Any = None,
        on_text: Any = None,
        cancel_requested: Any = None,
        dialogue: dict[str, Any] | None = None,
        input_images: tuple[str, ...] = (),
    ) -> AgentRunResult:
        context = getattr(self.plugin, "context", None)
        if context is None or not hasattr(context, "provider_manager"):
            return AgentRunResult(ok=False, used_official_runner=False, error="no_context")
        target_event = self.plugin.nearby_event(session_id)  # 仅精确匹配，兜底事件不得启用宿主电脑。
        event = target_event if target_event is not None else self.plugin.last_event_any()
        if event is None:
            return AgentRunResult(ok=False, used_official_runner=False, error="no_event")
        provider_id = await self._resolve_provider_id(context, session_id)
        if not provider_id:
            return AgentRunResult(ok=False, used_official_runner=False, error="no_provider")

        try:
            from astrbot.core.agent.hooks import BaseAgentRunHooks
            from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
            from astrbot.core.agent.tool import ToolSet
            from astrbot.core.astr_agent_context import AgentContextWrapper, AstrAgentContext
            try:
                from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
            except ImportError:
                from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
            from astrbot.core.provider.entities import ProviderRequest
            from astrbot.core.provider.provider import Provider
        except ImportError as exc:
            return AgentRunResult(
                ok=False,
                used_official_runner=False,
                error=f"astrbot_agent_api_incompatible:{exc}",
                final_text="当前 AstrBot 版本的内置 Agent 接口与本插件不兼容，请在设置中切换其他本地执行器或更新插件。",
            )

        prov = await context.provider_manager.get_provider_by_id(provider_id)
        if not prov or not isinstance(prov, Provider):
            return AgentRunResult(
                ok=False,
                used_official_runner=True,
                error="provider_not_found",
                final_text=f"找不到指定的模型提供商：{provider_id}",
            )

        tool_set = ToolSet()
        registered: set[str] = set()
        handlers_dict = dict(internal_handlers or {})
        fallback_host_aliases = {"astrbot_file_write_tool", "astrbot_file_edit_tool", "astrbot_upload_file"}

        # 1) 先注册插件自建 vw_* 核心内部工具（包括 vw_write_artifact / vw_send_artifact）
        for tname, handler in handlers_dict.items():
            if tname in fallback_host_aliases or tname not in allowed_tools:
                continue
            spec = agent_policy.INTERNAL_TOOL_SPECS.get(tname) or _ARTIFACT_TOOL_SCHEMAS.get(tname)
            if not spec:
                continue
            tool_set.add_tool(_build_internal_bridge_tool(tname, spec, handler))
            registered.add(tname)

        # 缓存的 builtin 工具不代表当前会话启用了宿主电脑。读任务目标的设置，
        # 不借用兜底事件所在会话的设置；配置不可用时也不注入电脑工具。
        run_context = AgentContextWrapper(
            context=AstrAgentContext(context=context, event=event),
            tool_call_timeout=max(5, int(call_timeout or DEFAULT_AGENT_TOOL_TIMEOUT)),
        )
        computer_enabled = False
        settings = {}
        with contextlib.suppress(Exception):
            target = session_id or event.unified_msg_origin
            settings = context.get_config(umo=target).get("provider_settings") or {}
            computer_enabled = (target_event is not None
                                and settings.get("computer_use_runtime") in ("local", "sandbox"))
        denied = _blocked_computer_tools(settings, run_context) if computer_enabled else set()

        # 2) 再接入 AstrBot 宿主 / 沙盒电脑 / MCP / 插件工具。
        manager = None
        try:
            manager = context.get_llm_tool_manager()
        except Exception:
            manager = None
        for host_tool in _collect_host_tools(
            manager, allowed_tools, registered | denied, computer_enabled=computer_enabled, settings=settings
        ):
            tool_set.add_tool(host_tool)
            registered.add(str(getattr(host_tool, "name", "") or ""))

        # 3) 只有开启宿主电脑时才保留历史兼容别名；关闭后产物走原生 vw_* 名称。
        if computer_enabled:
            for alias in fallback_host_aliases:
                if alias in denied or alias in registered or alias not in allowed_tools or alias not in handlers_dict:
                    continue
                spec = _ARTIFACT_TOOL_SCHEMAS.get(alias)
                if spec:
                    tool_set.add_tool(_build_internal_bridge_tool(alias, spec, handlers_dict[alias]))
                    registered.add(alias)

        if tool_set.empty():
            return AgentRunResult(
                ok=False,
                used_official_runner=True,
                error="no_tools",
                final_text="当前任务没有任何允许调用的工具，无法动手执行。",
            )

        skills_root = getattr(self.plugin, "_official_skills_root", None)
        if not skills_root and getattr(self.plugin, "engine", None) is not None:
            skills_root = getattr(self.plugin.engine, "_official_skills_root", None)
        final_sys = _append_native_skills_hint(system_prompt, tool_set, skills_root=skills_root)

        if dialogue and dialogue.get('provider') != provider_id:
            return AgentRunResult(error='dialogue_unavailable', final_text='原执行模型提供方已更改。')
        request = ProviderRequest(
            contexts=(dialogue or {}).get('messages', []),
            prompt=prompt,
            image_urls=list(input_images),
            func_tool=tool_set,
            system_prompt=final_sys,
        )
        with contextlib.suppress(Exception):
            util_mod = _import_computer_tools_util()
            LOCAL_NETWORK_POLICY_NOTICE = util_mod.LOCAL_NETWORK_POLICY_NOTICE
            get_local_permission_policy = util_mod.get_local_permission_policy
            is_local_runtime = util_mod.is_local_runtime

            if (
                any(
                    (t := tool_set.get_tool(n)) is not None and t.active
                    for n in ("astrbot_execute_shell", "astrbot_shell_session", "astrbot_execute_python")
                )
                and is_local_runtime(run_context)
            ):
                local_policy = get_local_permission_policy(run_context)
                if (
                    local_policy.allow_execution
                    and not local_policy.allow_network
                    and LOCAL_NETWORK_POLICY_NOTICE not in request.system_prompt
                ):
                    request.system_prompt += f"\n{LOCAL_NETWORK_POLICY_NOTICE}\n"

        starts: dict[str, deque[tuple[int, float]]] = defaultdict(deque)
        steps: list[AgentStepRecord] = []
        sequence = 0

        async def begin(kind: str, name: str) -> tuple[int, float]:
            nonlocal sequence
            sequence += 1
            key, stamp = sequence, time.time()
            if on_progress is not None:
                await on_progress(key, kind, name, stamp)
            return key, stamp

        class _VWRecordingHooks(BaseAgentRunHooks):
            async def on_tool_start(self, rc: Any, tool: Any, tool_args: dict | None) -> None:
                name = str(getattr(tool, "name", "") or "")
                starts[name].append(await begin("tool", name))

            async def on_tool_end(
                self, rc: Any, tool: Any, tool_args: dict | None, tool_result: Any
            ) -> None:
                tname = str(getattr(tool, "name", "") or "")
                q = starts.get(tname)
                key, started_at = q.popleft() if q else (0, time.time())
                ok_flag, text = _extract_call_result_text(tool_result)
                record = AgentStepRecord(
                    tool=tname,
                    params=dict(tool_args or {}),
                    ok=ok_flag,
                    summary=text[:200],
                    started_at=started_at,
                    finished_at=time.time(),
                    progress_key=key,
                )
                steps.append(record)
                if on_step is not None:
                    await on_step(record)

        model_round = 0
        initial_prompt_recorded = False
        follow_up_notices: list[str] = []

        class _VWProgressRunner(ToolLoopAgentRunner):
            def _consume_follow_up_notice(self, *args, **kwargs) -> str:
                fn = getattr(super(), "_consume_follow_up_notice", None)
                notice = fn(*args, **kwargs) if callable(fn) else ""
                if notice and on_text is not None:
                    follow_up_notices.append(notice)
                return notice

            async def _iter_llm_responses_with_fallback(self, *args, **kwargs):
                # Record the logical request once, including any host-side retries.
                nonlocal model_round, initial_prompt_recorded
                model_round += 1
                if on_text is not None and not initial_prompt_recorded:
                    initial_prompt_recorded = True
                    await on_text("prompt", model_round, request.system_prompt + "\n\n" + prompt)
                while follow_up_notices:
                    await on_text("prompt", model_round, follow_up_notices.pop(0))
                key, stamp = await begin("model", "模型请求")
                async with contextlib.aclosing(super()._iter_llm_responses_with_fallback(*args, **kwargs)) as responses:
                    async for response in responses:
                        if not response.is_chunk:
                            ok = response.role != "err"
                            if on_text is not None and ok:
                                await on_text("assistant", model_round, str(getattr(response, "completion_text", "") or ""))
                            record = AgentStepRecord(
                                tool="模型请求", kind="model", progress_key=key,
                                ok=ok, summary="模型已返回" if ok else "模型请求失败",
                                started_at=stamp, finished_at=time.time(),
                            )
                            steps.append(record)
                            if on_step is not None:
                                await on_step(record)
                        yield response

        agent_runner = _VWProgressRunner() if on_progress is not None or on_text is not None else ToolLoopAgentRunner()
        tool_executor = FunctionToolExecutor()
        extra_kw: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            from astrbot.core.utils.astrbot_path import get_astrbot_system_tmp_path

            if tool_set.get_tool("astrbot_file_read_tool") is not None:
                extra_kw["tool_result_overflow_dir"] = get_astrbot_system_tmp_path()
                extra_kw["read_tool"] = tool_set.get_tool("astrbot_file_read_tool")

        await agent_runner.reset(
            provider=prov,
            request=request,
            run_context=run_context,
            tool_executor=tool_executor,
            agent_hooks=_VWRecordingHooks(),
            streaming=False,
            **extra_kw,
        )
        # Provider resolution and reset await before request_stop can find this runner.
        if cancel_requested is not None and cancel_requested():
            return AgentRunResult(ok=False, cancelled=True)
        self._active_runners[str(task_id)] = agent_runner
        set_self = getattr(self.plugin, "set_self_initiated", None)
        token = set_self() if callable(set_self) else None

        async def _drive() -> None:
            async for _ in agent_runner.step_until_done(max(1, int(max_steps or 1))):
                pass

        try:
            limit_s = float(total_seconds or 0.0)
            await (asyncio.wait_for(_drive(), timeout=limit_s) if limit_s > 0 else _drive())
        except asyncio.TimeoutError:
            agent_runner.request_stop()
            return AgentRunResult(
                ok=False,
                steps=steps,
                used_official_runner=True,
                error="time_budget",
                final_text=f"官方 Agent 运行超过总耗时上限（{total_seconds:.0f} 秒），已中止。",
            )
        except Exception as exc:
            return AgentRunResult(
                ok=False,
                steps=steps,
                used_official_runner=True,
                error="runner_error",
                final_text=f"官方 Agent 执行异常：{exc}",
            )
        finally:
            self._active_runners.pop(str(task_id), None)
            if dialogue is not None:
                # 与宿主同样的历史序列化协议，包含 assistant.tool_calls、tool 与压缩检查点。
                # 不保留旧系统提示或工具对象，下一轮按实时授权重新绑定。
                dialogue.clear()
                try:
                    try:
                        from astrbot.core.agent.message import dump_messages_with_checkpoints as _dump_msgs
                    except ImportError:
                        from astrbot.core.agent.message import dump_messages as _dump_msgs
                    messages = _dump_msgs([
                        m for m in run_context.messages if m.role != 'system' and not getattr(m, '_no_save', False)
                    ])
                    dialogue.update(provider=provider_id, messages=messages)
                except (ImportError, ValueError, TypeError, AttributeError):
                    # 无法还原原生消息时不回退到截断的工具摘要。
                    pass
            clear_self = getattr(self.plugin, "reset_self_initiated", None)
            if token is not None and callable(clear_self):
                try:
                    clear_self(token)
                except Exception:
                    pass

        if agent_runner.was_aborted():
            return AgentRunResult(
                ok=False,
                cancelled=True,
                steps=steps,
                used_official_runner=True,
                error="user_cancelled",
                final_text="任务已在中途按请求停止（已完成的步骤已记录）。",
            )
        llm_resp = agent_runner.get_final_llm_resp()
        if not llm_resp:
            return AgentRunResult(
                ok=False,
                steps=steps,
                used_official_runner=True,
                error="empty_response",
                final_text="官方 Agent 未返回最终结论。",
            )
        text = str(getattr(llm_resp, "completion_text", "") or "").strip()
        return AgentRunResult(
            ok=True,
            final_text=text or "已完成任务。",
            steps=steps,
            used_official_runner=True,
        )
