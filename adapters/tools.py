"""AstrBot 函数工具与 MCP 工具调用适配器（ToolPort 实现）。"""

from __future__ import annotations

import inspect
import types
from typing import TYPE_CHECKING, Any

from ..core.ports import ToolCallResult, ToolInfo
from .invocation import (
    _as_tool_result,
    _audio_refs,
    _invocation_event,
    _main_override,
    _result_text,
)
from .vision import _caption_result_images

if TYPE_CHECKING:
    from ..main import VirtualWorldPlugin


def _tool_owner(tool: Any) -> str:
    """这个工具是哪个插件注册的（拿不到线索时返回空串，编辑器会归到「插件 · 其它」）。"""

    module_path = str(getattr(tool, "handler_module_path", "") or "")
    if not module_path:
        return ""
    try:
        from astrbot.core.star.star import star_map

        metadata = star_map.get(module_path)
    except Exception:
        return ""
    return str(getattr(metadata, "name", "") or "")



class AstrBotTools:
    """ToolPort 实现。"""

    def __init__(self, plugin: "VirtualWorldPlugin") -> None:
        self.plugin = plugin

    def has_context(self) -> bool:
        """手上有没有一条真实消息事件：工具调用要拿它当上下文，没有就只能等。"""

        return self.plugin.last_event_any() is not None

    def list_tools(self) -> list[ToolInfo]:
        manager = self._manager()
        if manager is None:
            return []
        tools: list[ToolInfo] = []
        seen: set[str] = set()
        for tool in list(getattr(manager, "func_list", []) or []):
            name = getattr(tool, "name", "") or ""
            if not name or name in seen:
                continue
            seen.add(name)
            tools.append(
                ToolInfo(
                    name=name,
                    description=str(getattr(tool, "description", "") or ""),
                    parameters=dict(getattr(tool, "parameters", {}) or {}),
                    source="plugin",
                    plugin=_tool_owner(tool),
                )
            )
        # AstrBot 自带的内置工具不在 func_list 里（官方明确把它们单独放），
        # 但搜索、知识库这些正好是最常用的，所以一并列出来，标成「官方」。
        for tool in self._builtin_tools(manager):
            name = getattr(tool, "name", "") or ""
            if not name or name in seen:
                continue
            seen.add(name)
            tools.append(
                ToolInfo(
                    name=name,
                    description=str(getattr(tool, "description", "") or ""),
                    parameters=dict(getattr(tool, "parameters", {}) or {}),
                    source="official",
                    plugin=_tool_owner(tool),
                )
            )
        return tools

    @staticmethod
    def _builtin_tools(manager) -> list[Any]:
        """AstrBot 的内置工具列表（兼容 v4.20-v4.29 iter_builtin_tools 与 v4.30+ 运行时电脑工具）。"""

        picked: list[Any] = []
        seen: set[str] = set()
        iterator = getattr(manager, "iter_builtin_tools", None)
        if callable(iterator):
            try:
                for t in iterator() or ():
                    name = str(getattr(t, "name", "") or "").strip()
                    if name and name not in seen:
                        seen.add(name)
                        picked.append(t)
            except Exception:
                pass
        if not picked:
            try:
                from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor

                getter = getattr(FunctionToolExecutor, "_get_runtime_computer_tools", None)
                if callable(getter):
                    for rt in ("local", "sandbox"):
                        raw = getter(rt, None)
                        items = list(raw.values()) if isinstance(raw, dict) else list(raw or ())
                        for t in items:
                            name = str(getattr(t, "name", "") or "").strip()
                            if name and name not in seen:
                                seen.add(name)
                                picked.append(t)
            except Exception:
                pass
        return picked

    def _manager(self):
        try:
            return self.plugin.context.get_llm_tool_manager()
        except Exception:
            return None

    async def call_tool(
        self, name: str, params: dict[str, Any], session_id: str = ""
    ) -> ToolCallResult:
        """调用工具。返回结构化结果，失败时带上原因（会写进事件日志，方便排查）。"""

        manager = self._manager()
        if manager is None:
            return ToolCallResult(ok=False, error="拿不到 AstrBot 的工具管理器", tool=name)
        tool = None
        getter = getattr(manager, "get_func", None)
        if callable(getter):
            try:
                tool = getter(name)
            except Exception:
                tool = None
        if tool is None:
            for candidate in list(getattr(manager, "func_list", []) or []):
                if getattr(candidate, "name", "") == name:
                    tool = candidate
                    break
        if tool is None:
            # 没注册 = 环境没这个工具，不是她调错了：算 infrastructure，不扣心情。
            return ToolCallResult(
                ok=False,
                error=f"工具「{name}」没有注册",
                tool=name,
                infrastructure=True,
            )
        # 工具及钩子只使用明确执行目标自身的事件，缺失时不能借同组其他会话。
        event = self.plugin.nearby_event(session_id)
        if event is None:
            # 插件刚启动 / 刚重载、群里还没人说话时，一个真实事件都没有。
            # 这时候硬调只会让工具内部炸出「'NoneType' object has no attribute ...」，
            # 看不出到底为什么失败——直接说清楚，日志里一眼能懂。
            return ToolCallResult(
                ok=False,
                error=(
                    "刚启动还没收到过消息，工具需要一条消息当上下文；"
                    "等群里有人说一句，或者先让她做别的事"
                ),
                tool=name,
                # 工具一次都没被调用：这是环境没就绪，不是她动作失败。文案原样
                # 留给模型看（她得知道为什么没成，好改走别的动作），只是别拿它
                # 去扣心情、锁变奏闸。
                infrastructure=True,
            )
        call_params = self._filter_params(name, params, tool)
        # AstrBot 的工具其实有三种写法：@filter.llm_tool 的 handler、新版 call()、
        # 以及老的 run()。MCP 工具和新式工具都没有 handler，只能走 call()。
        # 这里跟 AstrBot 自己的执行器保持同一套优先级，否则只会报「没有可调用的 handler」。
        invoke = _tool_invoker(tool)
        if invoke is None:
            # 工具在册却没有可调用的入口：同样是环境问题，算 infrastructure。
            return ToolCallResult(
                ok=False,
                error=f"工具「{name}」没有可调用的 handler",
                tool=name,
                infrastructure=True,
            )
        # 借来的事件要指到这个会话上再调：工具可能自己往事件的会话发东西
        try:
            event, direct_results, close_invocation = _invocation_event(event, session_id)
        except Exception as exc:
            return ToolCallResult(ok=False, error=str(exc), tool=name)
        try:
            # 工具前后也补一遍钩子：有些插件靠它们显示"正在用工具 / 用完了"
            await self.plugin._fire_hook(
                event, "OnUsingLLMToolEvent", tool, dict(call_params)
            )
            result = invoke(event, call_params, self.plugin)
            images: list[str] = []
            if inspect.isasyncgen(result):
                pieces: list[str] = []
                async for item in result:
                    body, item_images = await _result_text(item, tool=name)
                    if body and body not in pieces:
                        pieces.append(body)
                    images.extend(image for image in item_images if image not in images)
                text = "\n".join(pieces)
            elif inspect.isawaitable(result):
                text, images = await _result_text(await result, tool=name)
            else:
                text, images = await _result_text(result, tool=name)
            for item in direct_results:
                body, item_images = await _result_text(item, tool=name)
                if body and body not in text.split("\n"):
                    text = "\n".join(part for part in (text, body) if part)
                images.extend(image for image in item_images if image not in images)
            images = list(dict.fromkeys(images))
            await self.plugin._fire_hook(
                event,
                "OnLLMToolRespondEvent",
                tool,
                dict(call_params),
                _as_tool_result(text),
            )
        except Exception as exc:
            self.plugin.logger.warning(f"[virtual_world] 工具 {name} 调用失败：{exc}")
            # 工具的报错经常是「event 是 None」这种内部细节，补一句人话更好排查
            hint = ""
            if isinstance(exc, AttributeError) and "NoneType" in str(exc):
                hint = "（工具拿不到消息上下文：插件刚启动或刚重载过，等群里有人说一句再试）"
            return ToolCallResult(
                ok=False, error=f"调用出错：{exc}{hint}", tool=name, params=call_params
            )
        finally:
            close_invocation()
        for item in direct_results:
            body, item_images = await _result_text(item, tool=name)
            if body and body not in text.split("\n"):
                text = "\n".join(part for part in (text, body) if part)
            images.extend(image for image in item_images if image not in images)
        audios: list[str] = list(await _audio_refs(result))
        for item in direct_results:
            for ref in await _audio_refs(item):
                if ref not in audios:
                    audios.append(ref)
        captions, pending_images = await _main_override("_caption_result_images", _caption_result_images)(
            self.plugin, images, scene=str(name), session_id=session_id
        )
        if captions:
            text = "\n".join([part for part in (text, "；".join(captions)) if part])
        text = (text or "").strip()
        if audios and (not text or text.strip() in {"［Record］", "[Record]", "［File］"}):
            # 只回了一条语音：别让她读到 "［Record］" 这种占位，直接说清这是什么
            text = "（用语音说了一句）"
        if not text and not pending_images and not audios:
            return ToolCallResult(
                ok=False, error="工具返回了空结果", tool=name, params=call_params
            )
        if not text:
            text = "（工具返回了一张图片）" if pending_images else "（工具返回了一段语音）"
        return ToolCallResult(
            ok=True,
            text=text,
            tool=name,
            params=call_params,
            image_urls=pending_images,
            # 原图另存一份：转述成功时 image_urls 会空，但这张图还是得发到群里
            attachments=list(images),
            audios=audios,
        )

    def _filter_params(
        self, name: str, params: dict[str, Any], tool: Any = None
    ) -> dict[str, Any]:
        """只把工具自己声明过的参数传给它。

        参数是辅助模型按 schema 填的，难免多塞一两个没声明的键；
        直接透传会让工具的 handler 抛 TypeError，最后表现为"工具没返回任何东西"。
        """

        given = dict(params or {})
        if not given:
            return {}
        if tool is None:
            manager = self._manager()
            for candidate in list(getattr(manager, "func_list", []) or []):
                if getattr(candidate, "name", "") == name:
                    tool = candidate
                    break
        schema = dict(getattr(tool, "parameters", {}) or {})
        properties = dict(schema.get("properties") or {})
        if not properties:
            return given
        return {key: value for key, value in given.items() if key in properties}


class _ToolRunContext:
    """新版工具的 ``call(context, **kwargs)`` 需要的运行上下文。

    等价于 AstrBot 的 ``ContextWrapper[AstrAgentContext]``：工具真正用到的只有
    ``context.context.event``、``context.context.context`` 和 ``context.tool_call_timeout``。
    拿得到 AstrBot 自己的类时用真的，拿不到（老版本 / 单测环境）就用这个替身。
    """

    def __init__(self, plugin: "VirtualWorldPlugin", event: Any) -> None:
        try:
            from astrbot.core.agent.run_context import ContextWrapper
            from astrbot.core.astr_agent_context import AstrAgentContext

            inner = AstrAgentContext(context=plugin.context, event=event)
            self._wrapper = ContextWrapper(context=inner, tool_call_timeout=120)
        except Exception:
            self._wrapper = None
        self.context = types.SimpleNamespace(context=plugin.context, event=event)
        self.messages: list[Any] = []
        self.tool_call_timeout = 120

    def __getattr__(self, name: str) -> Any:
        wrapper = self.__dict__.get("_wrapper")
        if wrapper is not None:
            return getattr(wrapper, name)
        raise AttributeError(name)


def _tool_invoker(tool: Any):
    """按 AstrBot 的优先级挑出调用方式，返回 ``fn(event, params, plugin)``。"""

    handler = getattr(tool, "handler", None)
    if callable(handler):

        def call_handler(event: Any, params: dict[str, Any], plugin: Any):
            return handler(event, **params)

        return call_handler

    call = getattr(tool, "call", None)
    if callable(call) and _is_call_override(call):

        def call_method(event: Any, params: dict[str, Any], plugin: Any):
            return call(_ToolRunContext(plugin, event), **params)

        return call_method

    run = getattr(tool, "run", None)
    if callable(run):

        def call_run(event: Any, params: dict[str, Any], plugin: Any):
            return run(event, **params)

        return call_run

    return None


def _is_call_override(call: Any) -> bool:
    """判断 ``call`` 是工具自己实现的，而不是 ``FunctionTool`` 那个只抛错的默认版。"""

    func = getattr(call, "__func__", None)
    if func is None:
        return True
    try:
        from astrbot.core.agent.tool import FunctionTool

        return func is not FunctionTool.call
    except Exception:
        return not str(getattr(func, "__qualname__", "")).endswith("FunctionTool.call")

