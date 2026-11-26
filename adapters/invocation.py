"""工具与指令调用共享的事件克隆、会话切换与返回值解析辅助函数。"""

from __future__ import annotations

import copy
import json
import os
import sys
import time
from typing import Any

from ..protocol import INVOCATION_GRACE_SECONDS, _component_named, _resolve_image_ref


def _main_override(name: str, default: Any) -> Any:
    """兼容单测直接替换 main 模块上的辅助函数（如 _caption_result_images）。"""

    pkg = (__package__ or "").split(".")[0]
    if pkg:
        for mod_name in (f"{pkg}.main", pkg):
            mod = sys.modules.get(mod_name)
            if mod is not None and hasattr(mod, name):
                return getattr(mod, name)
    return default


def _safe_deepcopy(value: Any) -> Any:
    """能深拷就深拷，拷不动就原样用。

    事件对象里偶尔挂着拷不了的东西（2026-10-19 真机 S9a：宿主 webchat 事件的某个
    字段里带着 ``_asyncio.Future``，``copy.deepcopy`` 直接抛
    ``cannot pickle '_asyncio.Future' object``，于是她连记事本都写不进去）。
    这些字段只是给工具当上下文用的，拷不了时共用一份不会伤到分发。
    """

    try:
        return copy.deepcopy(value)
    except Exception:
        return value


def _invocation_event(event: Any, session_id: str):
    """Isolate an exact-session event and collect cooperative sends.

    Args:
        event: A real event from the execution session.
        session_id: Frozen execution target.

    Returns:
        Independent event, collected messages, and lifetime closer.

    Raises:
        ValueError: The event does not match the actual target route.
    """
    wanted = str(session_id or "").strip()
    origin = str(getattr(event, "unified_msg_origin", "") or "").strip()
    if event is None or (wanted and origin != wanted):
        raise ValueError("目标会话没有匹配的事件上下文，不能借用其他会话执行")
    parts = wanted.split(":", 2)
    group_getter = getattr(event, "get_group_id", None)
    sender_getter = getattr(event, "get_sender_id", None)
    if len(parts) == 3 and callable(group_getter):
        group = str(group_getter() or "")
        if parts[1] == "GroupMessage" and group != parts[2]:
            raise ValueError("目标群与事件实际群不一致，拒绝执行")
        if parts[1] in ("FriendMessage", "PrivateMessage"):
            sender = str(sender_getter() or "") if callable(sender_getter) else ""
            # 私聊的第三段不一定是裸 user_id：webchat 那边是
            # ``webchat:FriendMessage:webchat!astrbot!vwprivate``，人只是其中一节。
            # 以前要求整段相等，于是私聊里**所有**宿主工具（查资料、记事本、出图）
            # 都被判"路由不一致"拒掉——2026-10-19 真机 S9a 逮到的。
            segments = [seg for seg in parts[2].replace(":", "!").split("!") if seg]
            if group or (sender and sender not in segments):
                raise ValueError("目标私聊与事件实际路由不一致，拒绝执行")
    cloned = copy.copy(event)
    for field in ("message_obj", "session", "new_session", "_extras", "_result", "raw_message"):
        if hasattr(event, field):
            setattr(cloned, field, _safe_deepcopy(getattr(event, field)))
    sent: list[Any] = []
    active = True

    async def collect(message: Any, *args: Any, **kwargs: Any) -> Any:
        """收下这次发送。

        返回**消息本身**而不是 ``None``：不少插件会写 ``if not await event.send(...)``
        来判断成没成，返回 None 会被当成失败（2026-10-20 实机：拍照插件"生成成功但
        发送失败"，就是它拿 VW 借给它的这个假 send 的返回值当真了）。

        ``close()`` 之后还有一小段宽限期：插件常在处理器返回后由后台任务补发结果
        （出图、合成语音）。宽限期内的补发**直接走真事件发出去**——收进 ``sent``
        已经没人读了，转发才是它真的想做的事；超过宽限期才报错。
        """

        sent.append(message)
        if active:
            return message
        remains = INVOCATION_GRACE_SECONDS - (time.monotonic() - float(closed_at[0] or 0.0))
        if remains <= 0:
            raise RuntimeError("日程调用已结束，不支持后台延迟发送")
        forward = getattr(original, "send", None)
        if callable(forward):
            try:
                await forward(message)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"日程调用已结束，补发失败：{exc}") from exc
        return message

    async def no_stream(generator: Any = None, *args: Any, **kwargs: Any) -> Any:
        """流式发送：收下不抛。

        以前这里直接 ``raise``，插件一旦用 ``send_streaming`` 报进度（出图插件很常见），
        就会把整次调用当失败（2026-10-20 实机自拍事故）。现在把流读完、只留最后一段，
        当成一次普通发送记下来。
        """

        last: Any = None
        if generator is not None:
            try:
                async for chunk in generator:
                    last = chunk
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"流式发送失败：{exc}") from exc
        if last is not None:
            await collect(last)
        return last

    def close() -> None:
        nonlocal active
        active = False
        closed_at[0] = time.monotonic()

    original = event
    closed_at = [0.0]
    cloned.send = collect
    cloned.send_streaming = no_stream
    return cloned, sent, close


def _swap_event_session(event: Any, session_id: str):
    """临时把事件的会话换成真正要跑的那条，返回还原用的回调。

    指令处理器和工具（出图、发语音这类）常常按事件的会话把结果直接发出去。
    借来的事件如果还挂在别的会话上，结果就会跑错地方——私聊里让她拍照、
    图却发到群里就是这么来的。借同组事件时把它指到真正的落点上再跑，
    跑完立刻还原（事件还连着 AstrBot 的分发，不能一直留着改动）。
    """

    wanted = str(session_id or "").strip()
    previous = getattr(event, "session", None)
    previous_new = getattr(event, "new_session", None)
    try:
        current = str(getattr(event, "unified_msg_origin", "") or "")
    except Exception:
        current = ""
    if not wanted or current == wanted:
        return lambda: None

    def restore() -> None:
        # 真实事件里 ``unified_msg_origin`` 是从 ``session`` 算出来的，换回
        # session 就够了；有的实现（以及测试替身）只是个普通属性，所以两边
        # 都还原一次，哪种都不会留下改过的会话。
        try:
            event.session = previous
        except Exception:
            pass
        try:
            event.new_session = previous_new
        except Exception:
            pass
        try:
            if str(getattr(event, "unified_msg_origin", "") or "") != current:
                event.unified_msg_origin = current
        except Exception:
            pass

    try:
        event.unified_msg_origin = wanted
    except Exception:
        return lambda: None
    return restore


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    for attr in ("completion_text", "text", "message"):
        found = getattr(value, attr, None)
        if isinstance(found, str) and found:
            return found
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _tool_result_text(value: Any) -> str:
    """把工具返回值变成文本。

    MCP 工具和 AstrBot 的部分内置工具返回的是 ``CallToolResult``（内容是若干 TextContent），
    直接 ``str()`` 会得到一串对象表示，这里把里面的文本挑出来。
    """

    if value is None:
        return ""
    content = getattr(value, "content", None)
    if isinstance(content, (list, tuple)) and content:
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text")
            else:
                text = getattr(item, "text", None)
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
        if parts:
            return "\n".join(parts)
    return _stringify(value)


MAX_RESULT_CHARS = 800
#: 读网页这类工具一次会带回来上万字。800 字的上限是给"聊天里的工具回执"用的，
#: 套在正文抓取上等于只看到开头，整理时只能猜（用户 m14731 的「内容过长已截断」）。
#: 阅读工具单独放宽，抓下来之后由整理那一步再压。
MAX_PAGE_CHARS = 12000
#: 名字里带这些词的，按"阅读类工具"放宽截断。
READER_TOOL_HINTS = ("fetch", "read_web", "read_page", "read_url", "browse", "crawl", "webpage", "web_page")
"""工具 / 指令返回内容进提示词前的截断长度（日志里另有一份更短的）。"""


async def _chain_text_and_images(value: Any) -> tuple[str, list[str]] | None:
    """把 ``MessageChain`` / ``MessageEventResult`` 拆成「人话」和「图片地址」。

    直接 ``str()`` 会得到一坨 dataclass 表示：里面虽然夹着正文，但也塞满了
    ``Plain(type=...)`` 之类的噪音，既费 token，模型还容易照抄。这里按组件类型
    老老实实还原——文本归文本、@ 归 @、图片挑出来单独交给多模态模型看。

    返回 ``None`` 表示"这个值不是消息链"，交给别的分支处理。
    """

    chain = getattr(value, "chain", None)
    if not isinstance(chain, (list, tuple)):
        return None
    texts: list[str] = []
    images: list[str] = []
    for component in chain:
        if _component_named(component, "Plain"):
            text = str(getattr(component, "text", "") or "")
            if text:
                texts.append(text)
        elif _component_named(component, "At"):
            who = str(getattr(component, "name", "") or "").strip()
            qq = str(getattr(component, "qq", "") or "").strip()
            texts.append(f"@{who or qq}")
        elif _component_named(component, "Image"):
            ref = await _resolve_image_ref(component)
            if ref and ref not in images:
                images.append(ref)
            texts.append(f"［图片{len(images)}］" if images else "［图片］")
        elif _component_named(component, "Face"):
            texts.append("［表情］")
        elif _component_named(component, "Reply"):
            continue
        else:
            # 其它组件（语音、文件、转发…）只报个类型名，别把对象表示塞进提示词
            name = type(component).__name__
            if name:
                texts.append(f"［{name}］")
    return "".join(texts).strip(), images


_AUDIO_SUFFIXES = (".wav", ".mp3", ".silk", ".amr", ".ogg", ".flac", ".m4a", ".aac", ".opus")
"""语音文件的常见后缀：工具回一个文件路径时，靠它认出"这是语音"。"""


def _looks_like_audio(ref: str) -> bool:
    body = str(ref or "").strip().lower()
    if not body:
        return False
    return body.split("?")[0].split("#")[0].endswith(_AUDIO_SUFFIXES)


async def _resolve_audio_ref(component: Any) -> str:
    """``Record`` / 语音 ``File`` 组件 → 一个能发出去的地址（file:// / http / 本机路径）。"""

    for name in ("file", "path", "url"):
        raw = str(getattr(component, name, "") or "").strip()
        if raw:
            return raw
    return ""


async def _audio_refs(value: Any) -> list[str]:
    """工具 / 指令返回值里的语音（合成语音的工具走这条路）。

    三种形态都认：``Record`` 组件、带音频后缀的 ``File``、以及直接返回的音频路径。
    用户 m20677：他想接生成语音的插件当动作，结果里必须是"语音"，不能只是
    ``［Record］`` 这段占位文字。
    """

    if value is None:
        return []
    name = type(value).__name__
    if name == "Record":
        ref = await _resolve_audio_ref(value)
        return [ref] if ref else []
    if name == "File":
        ref = await _resolve_audio_ref(value)
        return [ref] if ref and _looks_like_audio(ref) else []
    chain = getattr(value, "chain", None)
    if isinstance(chain, (list, tuple)):
        found: list[str] = []
        for component in chain:
            kind = type(component).__name__
            if kind == "Record":
                ref = await _resolve_audio_ref(component)
            elif kind == "File":
                ref = await _resolve_audio_ref(component)
                if not _looks_like_audio(ref):
                    ref = ""
            else:
                ref = ""
            if ref and ref not in found:
                found.append(ref)
        return found
    if isinstance(value, str) and _looks_like_audio(value):
        return [value]
    return []


def _exception_where(exc: BaseException) -> str:
    """异常最后落在哪个文件:行（哪个函数）：给别人看的"这是谁的锅"。"""

    tb = exc.__traceback__
    last = None
    while tb is not None:
        last = tb
        tb = tb.tb_next
    if last is None:
        return ""
    frame = last.tb_frame
    name = os.path.basename(str(frame.f_code.co_filename or ""))
    return f"{name}:{last.tb_lineno} {frame.f_code.co_name}"


def _is_reader_tool(name: str) -> bool:
    """这个工具是不是"读网页"这一类（决定正文留多长）。"""

    lowered = str(name or "").lower()
    return any(hint in lowered for hint in READER_TOOL_HINTS)


async def _result_text(value: Any, *, tool: str = "") -> tuple[str, list[str]]:
    """工具 / 指令的返回值 → (文字, 图片地址)。

    ``tool`` 只影响截断长度：阅读类工具留 :data:`MAX_PAGE_CHARS`，其余留
    :data:`MAX_RESULT_CHARS`。
    """

    limit = MAX_PAGE_CHARS if _is_reader_tool(tool) else MAX_RESULT_CHARS
    if value is None:
        return "", []
    parts = await _chain_text_and_images(value)
    if parts is not None:
        text, images = parts
        return _clip_brief(text, limit=limit), images
    if _component_named(value, "Image"):
        ref = await _resolve_image_ref(value)
        return "", ([ref] if ref else [])
    return _clip_brief(_tool_result_text(value), limit=limit), []


def _clip_brief(text: Any, *, limit: int = MAX_RESULT_CHARS) -> str:
    """返回内容截断：进提示词和进日志都用它，别让一坨 base64 撑爆上下文。"""

    body = str(text or "").strip()
    if len(body) <= limit:
        return body
    return body[:limit] + "…（内容过长已截断）"


def _as_tool_result(text: str) -> Any:
    """把工具返回的文字包装成 AstrBot 钩子认的 ``CallToolResult``。"""

    try:
        from mcp.types import CallToolResult, TextContent
    except Exception:
        return None
    try:
        return CallToolResult(
            content=[TextContent(type="text", text=str(text or ""))],
            isError=False,
        )
    except Exception:
        return None
