"""协议与消息解析纯函数（从 main.py 抽离）。

涵盖：
- 消息时间线打点（_timeline_*）
- @ 判定、意图路由视图、事件身份与引用目标解析
- 宿主上下文噪声清洗与历史孤儿轮剔除
- 图片/表情包/附件/合并转发解析与本地暂存箱（image_inbox）
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Mapping

from ..core.json_actions import join_wrapped
from ..core.state import FORWARD_SUMMARY_MARK
from ..core.timeline import TIMELINE_SPAN_LABELS

VW_INCOMING_EXTRA = "vw_incoming_record"
VW_SELF_SENT_EXTRA = "vw_self_sent_hook"
VW_BRIDGED_REPLY_EXTRA = "vw_bridged_reply_hook"
VW_EVENT_ID_EXTRA = "vw_event_id"
VW_TIMELINE_EXTRA = "vw_timeline_record"


def _main_override(name: str, default: Any) -> Any:
    """兼容单测直接对 main 模块属性打桩（如 module._host_image_base64 = ...）。"""

    pkg = (__package__ or "").split(".")[0]
    if pkg:
        for mod_name in (f"{pkg}.main", pkg):
            mod = sys.modules.get(mod_name)
            if mod is not None and hasattr(mod, name):
                return getattr(mod, name)
    return default


# 打点名 → 给用户看的中文见 `core/timeline.TIMELINE_SPAN_LABELS`（日志页共用同一份）


def _timeline_marks(event: Any) -> list[Any]:
    """取（必要时建）挂在这一条消息上的打点列表。

    挂在事件自身（``get_extra``）而不是插件上：同一个 event 对象会依次经过
    旁观钩子和 LLM 钩子，打点自然连成一条线。
    """

    record = event.get_extra(VW_TIMELINE_EXTRA, None)
    if not isinstance(record, dict):
        record = {"marks": []}
        event.set_extra(VW_TIMELINE_EXTRA, record)
    marks = record.get("marks")
    if not isinstance(marks, list):
        marks = []
        record["marks"] = marks
    return marks


def _timeline_mark(event: Any, name: str) -> None:
    """记一个时间点。同名的只记第一次——同一条消息可能从多个出口报到。"""

    try:
        marks = _timeline_marks(event)
    except Exception:  # noqa: BLE001 - 打点出问题绝不影响回话
        return
    if any(isinstance(item, dict) and item.get("name") == name for item in marks):
        return
    marks.append({"name": str(name), "at": time.time()})


def _timeline_detail(marks: Any) -> dict[str, Any]:
    """把打点压成「总时长 + 每一段多少秒」。数据不够（少于两个点）返回空。"""

    if not isinstance(marks, list):
        return {}
    ordered = sorted(
        (item for item in marks if isinstance(item, dict) and item.get("name")),
        key=lambda item: float(item.get("at") or 0.0),
    )
    if len(ordered) < 2:
        return {}
    start = float(ordered[0].get("at") or 0.0)
    spans: dict[str, float] = {}
    previous = start
    for item in ordered[1:]:
        at = float(item.get("at") or 0.0)
        spans[str(item.get("name"))] = round(at - previous, 2)
        previous = at
    return {"total": round(previous - start, 2), "spans": spans}


def _timeline_text(marks: Any) -> str:
    """给人看的一行：``共 12.4s｜到达→模型钩子 3.2s｜调模型与动作 8.4s``。"""

    detail = _timeline_detail(marks)
    spans = detail.get("spans") or {}
    parts = [
        f"{TIMELINE_SPAN_LABELS.get(str(key), str(key))} {float(value):.1f}s"
        for key, value in spans.items()
        if isinstance(value, (int, float))
    ]
    total = float(detail.get("total") or 0.0)
    return f"共 {total:.1f}s" + ("｜" + "｜".join(parts) if parts else "")


def _timeline_spans_text(marks: Any) -> str:
    """分段单独一行，最长的那段带标记：``安静期 0.2s｜调模型 30.0s←最长｜动作与写库 3.4s``。

    总时长和分段挤在一行时会被读成"其中某一段 36.1s"（用户 m30538 的误读），
    所以告警里总时长单独一行、分段另起一行；加标记是为了不用自己比数字。
    """

    detail = _timeline_detail(marks)
    spans = detail.get("spans") or {}
    measured = [
        (str(key), float(value))
        for key, value in spans.items()
        if isinstance(value, (int, float))
    ]
    if not measured:
        return ""
    slowest = max(measured, key=lambda item: item[1])[0]
    parts = []
    for key, value in measured:
        piece = f"{TIMELINE_SPAN_LABELS.get(key, key)} {value:.1f}s"
        if key == slowest:
            piece += "←最长"
        parts.append(piece)
    return "｜".join(parts)



def _is_at_bot(event: Any) -> bool:
    """这条消息里是不是真的 @ 了她。

    不能只看 ``event.is_wake_up()``：意图路由那类插件会在放行时把 ``is_wake`` 置 True，
    那是"要交给大模型"，不等于"有人在跟她说话"。

    同样不能只看消息链里有没有 @：意图路由为了绕过宿主门禁，会往链头**补一个假的 @ 她自己**
    （见 :func:`_is_soft_wake`）。那个 @ 不是人打的，不剔掉的话 ``is_mentioned`` 会一直是
    True，``reply_addressing`` 第一行就返回 ``direct``——"顺着话题对她说"（``soft``）那条
    分支永远走不到，提示词还会写成「xxx 对你说：」，她就端着一副被点名的口气回话。
    2026-10-19 现场：群里有人发图、没人叫她，她回得像被点名了。
    """

    if _is_soft_wake(event):
        return False
    self_id = str(getattr(event, "get_self_id", lambda: "")() or "")
    if not self_id:
        return False
    message_obj = getattr(event, "message_obj", None)
    for component in list(getattr(message_obj, "message", []) or []):
        if type(component).__name__ != "At":
            continue
        qq = str(getattr(component, "qq", "") or "")
        if qq and qq == self_id:
            return True
    return False


def _is_soft_wake(event: Any) -> bool:
    """意图路由放行时补的 @ 是假的：原话里没人 @ 她，只是"顺着话题对她说"。"""

    try:
        return bool(event.get_extra("intent_router_no_at", False))
    except Exception:
        return False


def _router_float(value: Any) -> float:
    """路由给的分数（拿不到就当 0）。"""

    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _router_view(event: Any) -> dict:
    """意图路由放行时交过来的事前判定（拿不到 / 形状不对就是空 dict）。

    路由在重投那一刻把**整批**判定挂在事件上（见它的 README「交给她的事前判定」）：
    ``batch`` 按到达顺序列出这一批每一条，含被合并成一次回复、正文根本没进请求的
    那几条，``released`` 标出真正放行的。价值在于「这句是不是冲她说的」这件事
    **回复之前**就有答案了——不用等她回完再让主模型自己猜（那是 ``addressing``，
    见 :meth:`Engine._mark_reply_addressing`）。

    这里只做形状校验和取值：判定本身是路由给的，本插件不重新解释。
    """

    try:
        raw = event.get_extra("intent_router_decision", None)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    rows = raw.get("batch")
    if not isinstance(rows, list):
        return {}
    batch: list[dict] = []
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        batch.append(
            {
                "sender": str(entry.get("sender") or ""),
                "sender_id": str(entry.get("sender_id") or ""),
                "message_id": str(entry.get("message_id") or ""),
                "text": str(entry.get("text") or ""),
                "released": bool(entry.get("released")),
                "worth": bool(entry.get("worth")),
                "directed": bool(entry.get("directed")),
                "to": str(entry.get("to") or ""),
                "reply_score": _router_float(entry.get("reply_score")),
                "reason": str(entry.get("reason") or ""),
            }
        )
    if not batch:
        return {}
    return {"policy": str(raw.get("policy") or ""), "batch": batch}


def _group_name(event: Any) -> str:
    """平台报的群名（拿不到就返回空串，提示词里就只显示群号 / 备注）。"""

    getter = getattr(event, "get_group_name", None)
    if callable(getter):
        try:
            value = " ".join(str(getter() or "").split())
        except Exception:
            value = ""
        if value:
            return value[:40]
    group = getattr(getattr(event, "message_obj", None), "group", None)
    for attr in ("group_name", "name"):
        value = " ".join(str(getattr(group, attr, "") or "").split())
        if value:
            return value[:40]
    return ""


#: 宿主内置的 ``astrbot`` 星在「只 @ 了她、正文一个字没有」时走 ``empty_mention``
#: 分支，把一段**写给我们这些插件作者看的提示**当成用户输入塞进 LLM 请求
#: （``AstrBot/astrbot/builtin_stars/astrbot/main.py`` 的 ``empty_mention``）。
#: 她照着那段话回答就成了客服腔：「请问有什么可以帮您」。用户要的只是她知道
#: 「被 @ 了一下」，上下文她自己会联系（用户 m00001）。
_HOST_EMPTY_MENTION_MARKERS = ("只是通过@来唤醒你", "仅需要输出要回复用户的内容")
#: 删的时候认宽一点：宿主哪怕改了措辞（或中间的标点变了、整句匹配不上），
#: 靠这些碎片按句兜底，也不能漏下一句「回复要符合人设」。
_HOST_EMPTY_MENTION_TELLS = (
    *_HOST_EMPTY_MENTION_MARKERS,
    "你正在社交媒体上中与用户进行聊天",
    "但并未在这条消息中输入内容",
    "他可能会在接下来一条",
    "回复要符合人设",
    "不要太过机械化",
    "用户想要聊些什么",
    "不要输出其他任何东西",
)
#: 宿主那三句（首尾相接直接拼起来，中间没有分隔符）。整句删比按特征串切更干净。
_HOST_EMPTY_MENTION_SENTENCES = (
    "注意，你正在社交媒体上中与用户进行聊天，用户只是通过@来唤醒你，"
    "但并未在这条消息中输入内容，他可能会在接下来一条发送他想发送的内容。",
    "你友好地询问用户想要聊些什么或者需要什么帮助，回复要符合人设，不要太过机械化。",
    "请注意，你仅需要输出要回复用户的内容，不要输出其他任何东西",
)
#: 剔掉宿主提示后替她填的这一轮「用户文本」：只说她被叫了一下，不催她发问，
#: 也不许她照着这句话回（那是旁白，不是台词）。
HOST_EMPTY_MENTION_TEXT = "（TA 只 @ 了你一下，还没说事）"


def strip_host_empty_mention_note(text: str) -> tuple[str, bool]:
    """剔掉宿主「只 @ 了一下」的人机提示，返回 ``(清洗后文本, 有没有剔到)``。

    宿主在「只 @ 了她、没有任何文字」时会把一段提示当成用户输入丢进来。这段话
    是写给开发者的（「你友好地询问用户想要聊些什么」），她照做就成了机器人。

    还有真实文字（``@她 在吗``）时**只删提示、正文原样留下、不加说明句**——加了
    她就以为那句「在吗」不是人说的。
    """

    raw = str(text or "")
    if not any(marker in raw for marker in _HOST_EMPTY_MENTION_MARKERS):
        return raw, False
    cleaned = raw
    for sentence in _HOST_EMPTY_MENTION_SENTENCES:
        # 字符间允许空白：宿主拼串时可能顺手加了空格/换行
        pattern = r"\s*".join(re.escape(char) for char in sentence)
        cleaned = re.sub(pattern, " ", cleaned)
    # 兜底：宿主改了措辞时按句切，带特征串的句子整句删掉
    if any(marker in cleaned for marker in _HOST_EMPTY_MENTION_TELLS):
        parts = re.split(r"(?<=[。！？!?\n])", cleaned)
        cleaned = "".join(
            part
            for part in parts
            if not any(marker in part for marker in _HOST_EMPTY_MENTION_TELLS)
        )
    # 删完留下的多空格并掉，但保留原来的分行（多行正文别被压成一行）
    cleaned = "\n".join(" ".join(line.split()) for line in cleaned.splitlines()).strip()
    # 只剩标点/空白 → 这一轮她其实没收到任何文字
    if not re.sub(r"[\s。，、；：！？…—－·,.;:!?~～（）()\[\]【】\"'“”‘’]", "", cleaned):
        return HOST_EMPTY_MENTION_TEXT, True
    return cleaned, True


def _mention_note(event: Any) -> str:
    """这条消息 @ 了谁——只说结论，不讲平台怎么处理正文。

    她不知道自己的 QQ 号，所以别人 @ 她的时候，光看文本里的 ``@昵称`` 她分不清
    那是不是在叫她。这里直接用「你」标出"有没有 @ 她"，再点出"@ 的别人不是在
    叫她"，别把别人的话揽到自己身上。

    第三个坑：**意图路由补的那个 @ 是假的**（它只是为了让消息重新走通管道）。
    照着它写"这条消息 @ 了你"，她会以为对方真的点了她——而用户看到的是一句
    平白多出来的"@ 了你"。这种消息只留一句"是顺着话题说到你的"。

    以前这里还会解释「平台把开头的 @ 自己省掉了」「你说的这段正文里可能看不到
    那一下」——那段是写给开发者看的，她只要知道结论就够了，去掉。
    """

    self_id = str(getattr(event, "get_self_id", lambda: "")() or "")
    soft = _is_soft_wake(event)
    message_obj = getattr(event, "message_obj", None)
    others: list[str] = []
    mine = False
    everyone = False
    for component in list(getattr(message_obj, "message", []) or []):
        if type(component).__name__ not in ("At", "AtAll"):
            continue
        qq = str(getattr(component, "qq", "") or "").strip()
        if soft and qq == self_id:
            # 路由补的假 @：不算"点了她"，也别写进记录
            continue
        name = str(getattr(component, "name", "") or "").strip()
        if qq == "all":
            everyone = True
            continue
        label = _at_label(name, qq)
        if not label:
            continue
        if qq and self_id and qq == self_id:
            mine = True
            continue
        # @ 的是别人：这段不能让她以为是在叫她
        others.append(label)
    if soft and not others and not everyone:
        # 别写成"说到你的"：群里可能在聊别的人别的事（甚至另一个机器人），
        # 说死了会让她把别人的话当成在叫她（用户 m07347 的现场就是这样）。
        return "这条没 @ 你：是群里在聊的话，可能根本没说到你；要接就顺着聊，别当成在叫你"
    if not mine and not others and not everyone:
        return ""
    named = "、".join(dict.fromkeys(others))
    all_note = "；还 @ 了所有人" if everyone else ""
    if mine:
        if named:
            return f"这条消息 @ 了你；同一条里 @ 的 {named} 不是你{all_note}"
        return "这条消息 @ 了你，也 @ 了所有人" if everyone else "这条消息 @ 了你"
    if everyone:
        return (
            f"这条消息 @ 了所有人，还有 {named}（都不是在 @ 你）"
            if named
            else "这条消息 @ 了所有人（包括你）"
        )
    return f"这条消息 @ 的 {named} 不是你（别揽到自己身上）"


def _at_label(name: str, qq: str) -> str:
    """@ 目标的标签：名字和号码尽量都给，但别写成 ``2829449702(2829449702)``。"""

    clean_name = " ".join(str(name or "").split())
    clean_qq = str(qq or "").strip()
    if not clean_name:
        return clean_qq
    if not clean_qq or clean_name == clean_qq:
        return clean_name
    return f"{clean_name}({clean_qq})"


def _message_id(event: Any) -> str:
    """平台给的消息 id（拿不到就是空串）。

    这个 id 只用来**认"是不是同一个事件"**，不参与"这个平台支不支持某功能"的判定，
    所以不像引用段那样先按平台名挡一道。
    """

    message_obj = getattr(event, "message_obj", None)
    return str(getattr(message_obj, "message_id", "") or "").strip()


def _stable_event_id(event: Any) -> str:
    """没有平台 message_id 时，为这条消息生成一个**稳定**的内部事件 id。

    存在 event extra 里：旁观监听和 LLM 请求两个钩子拿到的是同一个 event 对象，
    所以两边拿到的是同一个 id——正文被注解改过也不会变成"另一条消息"。
    """

    getter = getattr(event, "get_extra", None)
    if callable(getter):
        try:
            existing = str(getter(VW_EVENT_ID_EXTRA, "") or "")
        except Exception:
            existing = ""
        if existing:
            return existing
    created = f"{int(time.time_ns())}-{id(event)}"
    setter = getattr(event, "set_extra", None)
    if callable(setter):
        try:
            setter(VW_EVENT_ID_EXTRA, created)
        except Exception:
            return created
    return created


def _sender_card(event: Any) -> str:
    """这个人在**当前这个群**的群名片（拿不到就退成昵称）。

    用户 m14014：同一个人在 A 群叫「阿清」、在 B 群叫「清神」，通讯录要按群各存一份，
    她才认得出"这几张名片是同一个人"。协议端的 sender 里 ``card`` 就是群名片。
    """

    sender = getattr(getattr(event, "message_obj", None), "sender", None)
    for key in ("card", "nickname"):
        value = sender.get(key) if isinstance(sender, dict) else getattr(sender, key, "")
        text = " ".join(str(value or "").split())
        if text:
            return text[:40]
    getter = getattr(event, "get_sender_name", None)
    text = ""
    if callable(getter):
        try:
            text = " ".join(str(getter() or "").split())
        except Exception:  # noqa: BLE001 - 拿不到就当没有
            text = ""
    return text[:40]


def _incoming_identity(event: Any, raw_text: str) -> dict:
    """一条消息的事件身份 + 结构化标注（登记待回队列、写留档都用它）。

    有平台 ``message_id`` 时按 ``origin + message_id`` 认同一个事件；没有就用
    :func:`_stable_event_id` 生成的内部 id。``raw_text`` 是注解**之前**的原文——
    事件身份认的是这条消息本身，注解（图片说明 / @ / 转发摘要）改不了它。
    """

    message_id = _message_id(event)
    event_id = "" if message_id else _stable_event_id(event)
    targets = _at_targets(event)
    reply_to = _reply_target(event)
    self_id = ""
    getter = getattr(event, "get_self_id", None)
    if callable(getter):
        try:
            self_id = str(getter() or "")
        except Exception:
            self_id = ""
    sender_id = ""
    getter = getattr(event, "get_sender_id", None)
    if callable(getter):
        try:
            sender_id = str(getter() or "")
        except Exception:
            sender_id = ""
    sender_name = ""
    getter = getattr(event, "get_sender_name", None)
    if callable(getter):
        try:
            sender_name = str(getter() or "")
        except Exception:
            sender_name = ""
    return {
        "message_id": message_id,
        "event_id": event_id,
        "user_id": sender_id,
        "user_name": sender_name,
        "raw_text": str(raw_text or ""),
        "at_targets": targets,
        "reply_to": reply_to,
        "addressing": _addressing_kind(targets, reply_to, self_id),
    }


def _reply_identity(event: Any) -> str:
    """这条消息的身份（回复去重用）：优先平台 ``message_id``，没有就用内部稳定 id。

    用户 m19362 的现场：意图路由把同一条消息吞下去再重投、旁观与 LLM 请求两个钩子
    又各记一次，第二次进来时上一轮还握着锁——于是它把**自己**打断了，然后自己又被
    "已并入上一条"挡掉，谁都没回。这里给它一个能在两次投递之间对上的身份。
    """

    if event is None:
        return ""
    message_id = _message_id(event)
    if message_id:
        return "m:" + message_id
    try:
        stable = _stable_event_id(event)
    except Exception:  # noqa: BLE001 - 拿不到身份就当"认不出"，照旧走老路
        stable = ""
    return ("e:" + stable) if stable else ""


def _at_targets(event: Any) -> list[dict]:
    """这条消息 @ 了谁（含她自己），结构化一份。

    意图路由为了让消息重新走通管道，会往消息链里**补一个假的 @ 她自己**
    （见 `_is_soft_wake`）。那个 @ 不是用户打的，必须剔掉——否则她的记录里
    会出现"这条消息 @ 了你"，而她明明只是顺着话题被叫起来。
    """

    self_id = str(getattr(event, "get_self_id", lambda: "")() or "")
    soft = _is_soft_wake(event)
    message_obj = getattr(event, "message_obj", None)
    targets: list[dict] = []
    for component in list(getattr(message_obj, "message", []) or []):
        if type(component).__name__ not in ("At", "AtAll"):
            continue
        qq = str(getattr(component, "qq", "") or "").strip()
        if soft and qq == self_id:
            continue
        name = " ".join(str(getattr(component, "name", "") or "").split())
        if qq == "all":
            targets.append({"id": "all", "name": "所有人", "self": False})
            continue
        if not qq and not name:
            continue
        targets.append(
            {
                "id": qq,
                "name": name or qq,
                "self": bool(qq and self_id and qq == self_id),
            }
        )
    return targets


def _reply_target(event: Any) -> dict:
    """这条消息引用 / 回复的是谁（拿不到就是空的）。"""

    message_obj = getattr(event, "message_obj", None)
    for component in list(getattr(message_obj, "message", []) or []):
        if type(component).__name__ != "Reply":
            continue
        uid = str(
            getattr(component, "sender_id", "") or getattr(component, "qq", "") or ""
        ).strip()
        name = " ".join(
            str(
                getattr(component, "sender_nickname", "")
                or getattr(component, "sender_name", "")
                or ""
            ).split()
        )
        if uid or name:
            return {"id": uid, "name": name or uid}
    return {}


def _addressing_kind(
    targets: list[dict], reply_to: dict, self_id: str
) -> str:
    """这句是冲谁说的：``me``（点了她）/ ``others``（在叫别人）/ ``""``（看不出来）。

    只用来标注，不参与"要不要回复"的判定——那个还是走 ``ctx.is_mentioned`` 那一套。
    """

    mine = any(item.get("self") for item in targets or [])
    if str((reply_to or {}).get("id") or "") and str((reply_to or {}).get("id")) == str(
        self_id or ""
    ):
        mine = True
    if mine:
        return "me"
    if targets or reply_to:
        return "others"
    return ""


def _is_command(text: str) -> bool:
    """看起来是一条指令（/xxx、！xxx 这类）。指令永远不该被她睡觉挡住。"""

    stripped = (text or "").lstrip()
    return bool(stripped) and stripped[0] in "/!！.。"


_ASTRBOT_PERSONA_HEAD = "# Persona Instructions"
# AstrBot 自己的「这个会话不设人格」哨兵（`astrbot/core/persona_mgr.py:110-135`）。
ASTRBOT_NO_PERSONA = "[%None]"


def _astrbot_persona_block(persona_prompt: str) -> str:
    """宿主追加到 system_prompt 里的那一段人设，逐字（`astr_main_agent.py:574`）。"""

    return f"\n{_ASTRBOT_PERSONA_HEAD}\n\n{persona_prompt}\n"


_HOST_CONTEXT_BRACKET_TOOLS = (
    "send_ai_voice",
    "search_wyc_tools",
    "call_wyc_tools",
    "run_wyc_tool",
)
"""``[重要工具使用规范]`` / ``[AI语音配置]`` 这类段落提名的工具。

2026-10-20 实机取证：某台的提示词里有 ``[重要工具使用规范]``，要求她先
``search_wyc_tools`` 再 ``call_wyc_tools`` 再 ``run_wyc_tool``——可她手上一个都没有。
这种"教她调用不存在的工具"的段落只会让她空转，按工具存在性决定去留。
"""


def _filter_host_context(text: str, available: Any = None) -> str:
    """摘掉「其他插件提供的上下文」里跟她无关的段落，认不出的原样保留。

    只处理三类确定的噪声（2026-10-20 实机取证，见 ``ContextConfig.filter_host_context``）：

    1. AstrBot 内置技能清单 ``## Skills``（documents / pdf / skill-creator / spreadsheets），
       以及紧跟其后的「必须先用 shell ``cat`` 读 SKILL.md」规则；
    2. 宿主运行环境说明 ``You have access to the host local environment`` 到
       ``Current workspace: …`` 那几行（Linux、shell 会话、workspace 路径）；
    3. ``[重要工具使用规范]``：里面点名的工具一个都不在 ``available`` 里就整段删；
       ``[AI语音配置]``：没有 ``send_ai_voice`` 时删。

    ``[System Note…]``（昵称不是身份）、``[系统状态]``、``[当前群身份]`` 一律保留。
    ``available`` 拿不到（``None``）时保守处理：工具相关的段落都留着。
    """

    body = str(text or "")
    if not body.strip():
        return ""
    names: set[str] = set(available) if isinstance(available, dict) else set()
    lines = body.split("\n")
    out: list[str] = []
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index]
        head = line.strip()
        if head == "## Skills":
            index += 1
            while index < total:
                nxt = lines[index].strip()
                if nxt.startswith("[") or nxt.startswith("# ") or nxt.startswith(
                    "You have access to the host local environment"
                ):
                    break
                index += 1
            continue
        if head.startswith("You have access to the host local environment"):
            index += 1
            while index < total:
                cur = lines[index].strip()
                index += 1
                if cur.startswith("["):
                    break
                if cur.startswith("Current workspace:"):
                    # workspace 那行后面还跟着两句"文件工具怎么解析相对路径"，一起丢
                    while index < total and lines[index].strip() and not lines[index].strip().startswith("["):
                        index += 1
                    break
            continue
        if head.startswith("[AI语音配置]"):
            if names and "send_ai_voice" not in names:
                index += 1
                continue
        if head.startswith("[重要工具使用规范]"):
            block: list[str] = [line]
            index += 1
            while index < total and not lines[index].strip().startswith("["):
                block.append(lines[index])
                index += 1
            if names and not (names & set(_HOST_CONTEXT_BRACKET_TOOLS)):
                continue
            out.extend(block)
            continue
        out.append(line)
        index += 1
    cleaned = "\n".join(out)
    # 段落删掉之后常留下三四个空行：收成最多一个空行。
    while "\n\n\n" in cleaned:
        cleaned = cleaned.replace("\n\n\n", "\n\n")
    return cleaned.strip()


def _strip_persona_instructions(text: str, persona_prompt: str = "") -> str:
    """按精确文本摘掉 AstrBot 那份「人格设定」，认不出来就原样不动。

    AstrBot 是 ``req.system_prompt += f"\\n# Persona Instructions\\n\\n{prompt}\\n"``
    逐字追加的，所以只要拿到这一轮真正生效的那份 persona 就能精确删掉。
    拿不到就别猜——以前那版从标记砍到「下一个一级标题」：人设自己带一级标题时
    会漏（半段人设留在「其他插件提供的上下文」里念给她听），后面没有一级标题时
    又会把别的插件写在 persona 之后的内容整段删掉。

    其余插件写进 system_prompt 的内容（上下文理解、记忆…）原样保留。
    """

    body = str(text or "")
    prompt = str(persona_prompt or "")
    if prompt and _ASTRBOT_PERSONA_HEAD in body:
        body = body.replace(_astrbot_persona_block(prompt), "", 1)
    return body.strip()


def _strip_webchat_default_persona(text: str) -> str:
    """webchat 那条「特殊默认人格」不带标记，只能按常量精确删。"""

    body = str(text or "")
    try:
        from astrbot.core.astr_main_agent_resources import (  # noqa: PLC0415
            CHATUI_SPECIAL_DEFAULT_PERSONA_PROMPT,
        )
    except Exception:
        return body
    marker = str(CHATUI_SPECIAL_DEFAULT_PERSONA_PROMPT or "")
    if marker and marker in body:
        body = body.replace(marker, "", 1)
    return body.strip()


def _shared_preferences() -> Any:
    """AstrBot 的会话偏好存储（`astrbot.api.sp`）；拿不到就当没有。"""

    try:
        from astrbot.api import sp  # noqa: PLC0415
    except Exception:
        return None
    return sp


def _persona_begin_dialogs(persona: Any) -> list[Any]:
    """宿主拼进 ``req.contexts`` 开头的那段人设示例对话（`astr_main_agent.py:576`）。"""

    if isinstance(persona, dict):
        dialogs = persona.get("_begin_dialogs_processed")
    else:
        dialogs = getattr(persona, "_begin_dialogs_processed", None)
        if dialogs is None and hasattr(persona, "get"):
            dialogs = persona.get("_begin_dialogs_processed")
    return list(dialogs) if isinstance(dialogs, (list, tuple)) else []


def _drop_begin_dialogs(history: Any, dialogs: list[Any]) -> list[Any]:
    """把历史开头那段人设示例对话摘掉；对不上就一条都不动。

    宿主是 ``req.contexts[:0] = copy.deepcopy(begin_dialogs)`` 把它们插在最前面的，
    所以从第 0 条起逐条按**整体内容**比对；一旦对不上立刻停下——绝不按"看起来像对话"
    去猜，宁可让她多看一眼，也不能把真实历史删掉。
    """

    items = list(history) if isinstance(history, (list, tuple)) else []
    head = 0
    while dialogs and head < len(items) and head < len(dialogs):
        if items[head] != dialogs[head]:
            break
        head += 1
    return items[head:]


_ASTRBOT_CHECKPOINT_ROLE = "_checkpoint"


def _history_role(message: Any) -> str:
    """历史里一条记录的 role（dict 和 Message 两种形态都认）。"""

    if isinstance(message, dict):
        return str(message.get("role") or "")
    return str(getattr(message, "role", "") or "")


def _drop_orphan_checkpoint_rounds(history: Any) -> list[Any]:
    """摘掉宿主留下的"孤儿轮"：一条 user 后面直接跟 `_checkpoint`，中间没有 assistant。

    宿主在**模型调用失败/被打断**时也会把这一轮落库（`internal.py:478-500`：`user` +
    `_checkpoint`，没有 assistant）。送到 provider 之前，框架只丢掉 `_checkpoint` 那一条
    （`provider.py:193`），于是那条 user 会以纯文本留在她的上下文里——她会看到一句
    "自己没回过的话"，还以为是没理人。
    正常一轮是 `user → assistant → _checkpoint`，所以只认这一种形状；认不出来就一条都不动。
    """

    items = list(history) if isinstance(history, (list, tuple)) else []
    kept: list[Any] = []
    index = 0
    while index < len(items):
        item = items[index]
        nxt = items[index + 1] if index + 1 < len(items) else None
        if (
            _history_role(item) == "user"
            and _history_role(nxt) == _ASTRBOT_CHECKPOINT_ROLE
        ):
            index += 2
            continue
        kept.append(item)
        index += 1
    return kept


def _history_text(message: Any) -> str:
    """历史里一条记录的正文（抠不出来就返回空串，**绝不猜**）。"""

    if isinstance(message, dict):
        raw = message.get("content")
    else:
        raw = getattr(message, "content", None)
        if raw is None:
            raw = getattr(message, "message_str", None)
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, (list, tuple)):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, str):
                parts.append(item)
                continue
            text = getattr(item, "text", None)
            if text is None and isinstance(item, dict):
                text = item.get("text")
            if text:
                parts.append(str(text))
        return "\n".join(part for part in parts if part).strip()
    return ""


def _note_unknown_direct_sends(engine: Any, history: Any, session_id: str) -> int:
    """阶段A3「未知直发」：历史里她那一侧的话，**不是我们发的**就标 bot_external。

    宿主历史里的 assistant 一条，可能是别的东西直接发出去的（另一个插件自己调平台、
    宿主兜底回复……）。这些不是她"主动选的动作"，所以既不能算进她自己的发言账，
    也要按 ``bot_external`` 留痕，免得下次当成"我说过这句"。
    认人的办法只有一种：这条正文在捕获账里出现过（我们发的 / 扩展发的 / 钩子见过的）。
    认不出来的时候宁可不记，也不改历史内容。
    """

    if engine is None:
        return 0
    try:
        from ..core.capture import CAPTURE_UNKNOWN_DIRECT, capture_identity
    except Exception:  # pragma: no cover - 导入失败就当没这功能
        return 0
    captures = getattr(engine, "captures", None)
    if captures is None:
        return 0
    noted = 0
    for item in list(history or []):
        if _history_role(item) != "assistant":
            continue
        text = _history_text(item)
        if not text:
            continue
        identity = capture_identity(session_id=session_id, texts=[text])
        if not identity or captures.seen(identity):
            continue
        if captures.note(
            CAPTURE_UNKNOWN_DIRECT,
            session_id=session_id,
            texts=[text],
            text=text,
            origin="host_history",
            aliases=(identity,),
        ):
            noted += 1
    return noted


def _result_chain_texts(event: Any) -> list[str]:
    """这条事件"刚刚发出去"的正文（从结果链里抠；抠不出来返回空列表）。

    只读，不改任何东西：钩子跑在 ``event.clear_result()`` 之前，结果还在。
    """

    try:
        result = event.get_result()
    except Exception:
        return []
    chain = list(getattr(result, "chain", None) or [])
    texts: list[str] = []
    for comp in chain:
        text = getattr(comp, "text", None)
        if text is None and isinstance(comp, dict):
            text = comp.get("text")
        if text and str(text).strip():
            texts.append(str(text).strip())
    return texts


def _is_command_event(event: Any) -> bool:
    """这条消息是不是一条插件指令（`/vw …`、`/help` …）。

    AstrBot 在"唤醒检查"那一步就把唤醒前缀从 ``message_str`` 里摘掉了
    （`/vw event h` 到了插件手里只剩 `vw event h`），所以光看开头是不是 `/` 认不出来。
    框架会把**命中的指令参数**塞进 ``handlers_parsed_params``，用它来认最准。
    """

    try:
        if event.get_extra("handlers_parsed_params"):
            return True
    except Exception:
        pass
    try:
        text = str(event.get_message_str() or "")
    except Exception:
        text = ""
    return _is_command(text)


_IMAGE_COMPONENT_NAMES = (
    "Image",
    "MarketFace",
    "Marketface",
    "Mface",
    "Sticker",
    "CustomFace",  # 协议端自定义表情：有的会带 url/file，能当图片读
)
"""会被当成"图"处理的组件：普通图片 + QQ 商城表情 / 表情包。

QQ 的表情包（大表情）在协议端不是 ``Image``：它常常只有一个 ``summary``（那句文案）、
``emoji_id`` 和一个拿不到的 ``key``，所以以前"这张图"就整个丢了——识图模型收到空地址，
只能回一句"未提供图片"。这里把它一起收进来，取不到图时至少把文案当文字用。
"""

_FACE_COMPONENT_NAMES = ("Face", "FaceEmoji", "MarketFace", "Marketface", "Mface")
"""系统小黄脸 / 表情包：没有图可读时，用它的名字或文案当文字描述。"""


def _component_named(component: Any, name: str) -> bool:
    return type(component).__name__ == name


def _is_image_component(component: Any) -> bool:
    return type(component).__name__ in _IMAGE_COMPONENT_NAMES


#: OneBot v11 里"表情包"的两种出现方式：`image` 段带 ``sub_type=1``，或者
#: 干脆是 ``mface`` / ``marketface`` / ``face`` 段（商城表情、小黄脸）。
#: 归一化里这两种都会变成 AstrBot 的 ``Image`` 组件，所以只能在原始段里认。
_STICKER_SEGMENTS = frozenset({"mface", "marketface", "face", "faceemoji"})
"""原始消息段里代表"表情"的类型名（小写比较）。"""


def _raw_segments(event: Any) -> list[dict[str, Any]]:
    """取这条消息的原始 OneBot 段（拿不到就给空表：任何平台都能退化成"认不出"）。"""

    raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
    if raw is None:
        raw = getattr(event, "raw_message", None)
    for source in (raw, getattr(raw, "message", None), getattr(raw, "data", None)):
        if isinstance(source, dict):
            segments = source.get("message")
            if isinstance(segments, list):
                return [item for item in segments if isinstance(item, dict)]
        elif isinstance(source, list) and source and isinstance(source[0], dict):
            return [item for item in source if isinstance(item, dict)]
    return []


def _segment_is_sticker(segment: Mapping[str, Any]) -> bool:
    """这一段是不是表情包（`sub_type=1` / `mface` / 带「表情」文案的 summary）。"""

    kind = str(segment.get("type") or "").strip().lower()
    if kind in _STICKER_SEGMENTS:
        return True
    data = segment.get("data")
    if not isinstance(data, dict):
        return False
    sub_type = str(data.get("sub_type", "") or "").strip()
    if kind == "image" and sub_type == "1":
        return True
    summary = str(data.get("summary", "") or "")
    if kind == "image" and summary and "表情" in summary:
        return True
    return False


def _sticker_marks(event: Any, count: int) -> list[bool]:
    """按 ``_image_components`` 的顺序给出「这张是表情包」的标记。

    两边的顺序是一致的（归一化按原始段顺序产出组件）；对不上（数量不等、或被引用
    消息里的图掺进来）就整批当"认不出"——宁可漏标，也不能把普通照片标成表情包。
    """

    marks = [False for _ in range(max(0, int(count)))]
    if count <= 0:
        return marks
    positions = [
        index
        for index, segment in enumerate(_raw_segments(event))
        if str(segment.get("type") or "").strip().lower() in {"image", *_STICKER_SEGMENTS}
    ]
    if len(positions) != count:
        return marks
    for slot, position in enumerate(positions):
        segment = _raw_segments(event)[position]
        marks[slot] = _segment_is_sticker(segment)
    return marks


def _sticker_hint(marks: list[bool]) -> str:
    """给看图模型的一句话：哪几张是平台标记的表情包。"""

    picked = [str(index + 1) for index, flag in enumerate(marks) if flag]
    if not picked:
        return ""
    where = "、".join(picked)
    return (
        f"这批图里第 {where} 张是平台标记的**表情包**（QQ 的 mface / emoji，不是照片）："
        "类型按表情包写，别当实拍照片描述。"
    )


def _image_components(event: Any) -> list[Any]:
    """这条消息里的图片组件，以及**被引用消息**里的图片组件。

    引用（回复）消息的图片挂在 ``Reply.chain`` 上，只看当前消息会漏掉
    「引用了一张图再问她」这种最常见的用法。
    """

    message_obj = getattr(event, "message_obj", None)
    found: list[Any] = []
    for component in list(getattr(message_obj, "message", []) or []):
        if _is_image_component(component):
            found.append(component)
            continue
        if _component_named(component, "Reply"):
            for inner in list(getattr(component, "chain", None) or []):
                if _is_image_component(inner):
                    found.append(inner)
    return found


def _image_ref_candidates(component: Any) -> list[str]:
    """组件身上所有可能是图片地址的字段（每样都留着，取不到就换下一个试）。

    QQ 那边同一条消息里出现的图，``url`` 往往带有时效签名（``rkey`` 之类），
    过几分钟就 403；而协议端同时给的 ``file`` / ``path`` 常是本地缓存副本。
    老写法只看第一个非空字段（``url`` 在最前），于是本地明明有图也跟着去下载
    一个过期地址。这里把所有字段都收下来，由调用方按"本地先、网上下载后"挑。
    """

    seen: list[str] = []
    for attr in ("file", "path", "url", "url_image", "image_url", "emoji_url"):
        value = str(getattr(component, attr, "") or "").strip()
        if not value:
            continue
        if attr in ("file", "path") and "://" not in value:
            try:
                value = Path(value).resolve().as_uri()
            except Exception:
                pass
        if value not in seen:
            seen.append(value)
    return seen


def _raw_image_ref(component: Any) -> str:
    """组件里最稳的现成地址：本地的真图片优先，其次 http(s)/base64。"""

    candidates = _image_ref_candidates(component)
    for ref in candidates:
        if _looks_like_image_file(ref):
            return ref
    for ref in candidates:
        if ref.startswith(("http://", "https://", "base64://", "data:")):
            return ref
    for ref in candidates:
        if _readable_local_file(ref):
            return ref
    return candidates[0] if candidates else ""


_IMAGE_MAGIC = (
    b"\x89PNG\r\n\x1a\n",  # PNG
    b"\xff\xd8\xff",  # JPEG
    b"GIF87a",
    b"GIF89a",
    b"BM",  # BMP
    b"II*\x00",
    b"MM\x00*",  # TIFF
)


def _looks_like_image_file(ref: str) -> bool:
    """本地文件且头几个字节像图片（资产库里的文件名是内容 id，没有扩展名）。

    宿主判断"能不能当图片用"看的是扩展名；我们自己的资产库按内容 id 存盘，
    文件名天然没有 ``.png``。这里按内容嗅一遍，免得把刚存好的图当成"取不到"。
    """

    candidates: list[str] = []
    if ref.startswith("file://"):
        try:
            from urllib.parse import urlparse
            from urllib.request import url2pathname

            candidates.append(url2pathname(urlparse(ref).path))
        except Exception:
            candidates.append(ref[len("file://") :])
    elif "://" in ref:
        return False
    else:
        candidates.append(ref)
    for name in candidates:
        try:
            target = Path(name)
            if not target.is_file():
                continue
            with target.open("rb") as handle:
                head = handle.read(16)
        except OSError:
            continue
        if head.startswith(_IMAGE_MAGIC):
            return True
        # WEBP：RIFF....WEBP
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            return True
    return False


def _local_path_of(ref: str) -> str:
    """``file:///C:/…`` → ``C:/…``（Windows 上直接切掉 ``file://`` 会剩一个前导斜杠）。

    2026-10-20 真机：SnowLuma/OneBot 的图都是 ``file:///C:/…/data/temp/*.png``，
    旧写法读成 ``/C:/…`` → `Path.is_file()` 恒为假 →「图片未能取得有效本地资产」。
    """

    text = str(ref or "")
    prefix = "file://"
    if not text.startswith(prefix):
        return text
    tail = text[len(prefix) :]
    try:
        from urllib.parse import unquote
        from urllib.request import url2pathname

        path = url2pathname(unquote(tail))
    except Exception:
        path = unquote(tail)
    if path[:1] in ("/", "\\") and len(path) > 2 and path[2:3] == ":":
        path = path[1:]
    return path


def _readable_local_file(ref: str, limit: int = 0) -> bool:
    """这个地址是不是「现在就读得到的本地文件」（``limit`` > 0 时还要求不太大）。"""

    name = _local_path_of(ref)
    if "://" in name:
        return False
    try:
        target = Path(name)
        if not target.is_file():
            return False
        if limit > 0 and target.stat().st_size > limit:
            return False
    except OSError:
        return False
    return True


def _local_file_problem(ref: str, limit: int = 0) -> str:
    """本地文件为什么读不成（用户 2026-10-23，问题3）：给可诊断的原因，不吞成一句。

    "文件不存在"和"文件太大"是完全不同的两件事：前者是临时文件被清理（主因），
    后者要调 ``media_max_file_bytes``——以前都报成"未能取得有效本地资产"。
    """

    name = _local_path_of(ref)
    if "://" in name:
        return "download_failed（没下载到本地）"
    try:
        target = Path(name)
        if not target.is_file():
            return "file_missing（本地临时文件不存在）"
        size = target.stat().st_size
    except OSError:
        return "file_missing（文件读不出来）"
    if limit > 0 and size > limit:
        return f"too_large（{size} 字节 > 上限 {limit} 字节）"
    return "file_missing（文件读不出来）"


def _is_usable_image_ref(ref: str) -> bool:
    """这个地址能不能直接交给 AstrBot 的模型调用（它自己会去下载/解码）。"""

    if not ref:
        return False
    try:
        from astrbot.core.utils.image_ref_utils import is_supported_image_ref
    except Exception:
        # 老宿主/测试桩里没有这个工具：网络地址与内联 base64 一律先信，
        # 本地文件仍然要按文件头认（"abc.image" 这种名字不能算图）。
        return ref.startswith(("http://", "https://", "base64://")) or (
            _looks_like_image_file(ref)
        )
    try:
        if is_supported_image_ref(ref):
            return True
    except Exception:
        return False
    return _looks_like_image_file(ref)


def _host_fetchable_ref(ref: str) -> bool:
    """这个地址宿主（AstrBot）自己还能去取吗——``http(s)`` 才算（用户 2026-10-23 续）。

    插件这边没取到本地字节时，远程地址仍然把原地址交出去让宿主再试一次（它自己会
    下载，今天就是这条链路）；本地地址 / 无 scheme 的地址没有字节就是真的没有，
    再交出去只会重现"图没到、注解却说送到了"。``base64://`` 是已经抓在手里的
    内容，不算"还要宿主去取"。
    """

    return str(ref or "").strip().lower().startswith(("http://", "https://"))


MAX_SENT_IMAGES = 9
"""一条消息里最多贴几张结果图（和引擎那边的上限对齐，防刷屏）。"""

IMG_CAPTION_WAIT_SECONDS = 10.0
"""老口径：一轮最多等转述多久（用户 2026-10-23 第二次调整：1.5 → 10 秒）。

**现在回复链不再用它**（见 :data:`IMG_CAPTION_GRACE_SECONDS`）：等 10 秒等于把
"回话速度"押在转述上，而转述是后台的活。留着这个常量是给"必须等完"的调用方
（后台协程传 ``None`` 表示一直等到看完）。
"""

IMG_CAPTION_GRACE_SECONDS = 1.5
"""**回复链**最多等转述多久（用户 2026-10-28：图还在转述就别卡着不说话）。

用户口径："还在转述就把描述暂时写成图片还在加载之类的，不要阻塞"。带图的那一轮
以前最多等 10 秒才去调模型，实测一条带图的群消息连转述带排队能拖出几分钟；
现在只给 1.5 秒（够命中缓存 / 够快的模型），没转述完就**先按"还在加载"注记一句**，
后台继续看完（描述落缓存，下一轮直接用）。纯文字轮次仍然传 0：一秒都不多等。
"""

IMAGE_REPLY_ROUNDS = 2
"""「字节已经不在」时，原图最多往回带几轮（用户 2026-10-23）。

以前是"聊天窗口里最近 ``image_max`` 张无条件重发"：今天这轮附过的图又被记回 pending，
下一轮再取回来再附一遍，永远退不出去（实测一张 33 小时前、临时文件早被删掉的图还在
被当成"最近 3 张"发给主模型）。

现在的第一判据是**原图字节还在不在**（本地临时文件 / 资产库副本，见
``_image_bytes_available``）：字节在、且这张图还在 :data:`IMAGE_ATTACH_ROUNDS` 轮以内，
就照原图附；字节已经不在时，只有"最近 2 轮内、而且还没转述过"的图才再试一次原图
（宿主自己会去下载远程地址），其余只给转述文字。
"""

IMAGE_ATTACH_ROUNDS = 3
"""原图作为附件往回带几轮（用户 m10816）。

2026-10-30 先按"只附带上来那一轮"改过一版，用户第二天改了口径：**最近几轮对话内
都该把原图发给她看**——刚到手看一眼，之后几轮还在聊这件事的时候，她得能回头再看
原图和细节；超过这个窗口就不再附，改用一次性转述的文字（``captions`` 逐条复用）。
2026-11-13 用户又收紧了：群友发的图只往回带 3 轮（6 轮时视觉 token 太贵）。

同一条口径还有后半句（m10817）：**一轮里新到的图全部附**，不占 ``image_max`` 的
额度——一次发十几张也要一次看完、不许漏看；从下一轮起才回到"最近 3 张"的上限。
"""

IMAGE_FRESH_MAX = 24
"""一轮里最多附几张新图（兜底，防止一次几百张把请求撑爆）。

用户 m10817 要的是"全部发送一次"，正常的连发（几张到十几张）都在这个数以内；
真超了就把多出来的那几张留到下一轮——它们还在窗口里，下一轮会按上限轮进附件。
"""

REPLY_ROUND_GAP_SECONDS = 120.0
"""她连发几条气泡算**同一轮**的间隔（秒）：超过这个间隔就算"她又回了一轮"。"""

IMG_CAPTION_FAILURE_TTL_SECONDS = 6 * 3600.0
"""转述失败后多久内不再重试、也不再重复注记（用户 2026-10-23）。

主因是临时文件已被清理 / 超过 10MB / 根本不是图片——这几件事在几小时内不会自己
变好。以前负缓存只有 60 秒，坏图每轮重试、每轮往用户文本里拼一句"这几张图没读出
内容"，听着像她一直没收到图。
"""


def _reply_round_starts(rows: list[dict[str, Any]]) -> list[float]:
    """她从最早到最近**回过的那几轮**的起点时间（秒）。

    "一轮" = 她连续发的几条气泡（相邻两条间隔 ≤ :data:`REPLY_ROUND_GAP_SECONDS`）；
    对方插话或间隔较长后，她再说话才算新一轮。连续追问本身不增加轮数。
    """

    starts: list[float] = []
    last = None
    for item in sorted(rows or [], key=lambda row: float(row.get("at") or 0.0)):
        if item.get('internal'):
            continue
        if not item.get("is_self"):
            last = None
            continue
        at = float(item.get("at") or 0.0)
        if last is None or at - last > REPLY_ROUND_GAP_SECONDS:
            starts.append(at)
        last = at
    return starts


def _rounds_since(at: float, starts: list[float]) -> int:
    """这张图之后她又回了几轮（``0`` = 她还没回过）。"""

    moment = float(at or 0.0)
    return len([start for start in (starts or []) if float(start) > moment + 1e-6])


def _round_recent_images(
    window: list[dict[str, Any]],
    all_urls: list[str],
    round_starts: list[float],
    rounds: int = IMAGE_REPLY_ROUNDS,
) -> list[str]:
    """``all_urls`` 里**最近 ``rounds`` 轮内**的那些图。

    留档里的图按它自己的到达时间算"几轮前"；不在留档里的（这一条消息刚带的、
    以及 pending 里还没入档的）一律算本轮——它们就是刚到的。

    用户 2026-10-23（问题1）：超过 2 轮的图一律只用转述文字，不再附原图。
    用户 m10816（2026-10-30）：往回带原图的窗口改成 :data:`IMAGE_ATTACH_ROUNDS`
    轮——同一个函数用 ``rounds`` 参数区分"字节还在"与"字节已经不在"两条判据。
    """

    at_of: dict[str, float] = {}
    for item in window or []:
        url = str(item.get("url") or "").strip()
        if url and url not in at_of:
            at_of[url] = float(item.get("at") or 0.0)
    fresh: list[str] = []
    for url in all_urls or []:
        text = str(url or "").strip()
        if not text:
            continue
        at = at_of.get(text)
        if at is None or _rounds_since(at, round_starts) < max(1, int(rounds)):
            fresh.append(text)
    return fresh


INVOCATION_GRACE_SECONDS = 900.0
"""借事件跑指令/工具时，处理器返回后还允许补发多久（秒）。

出图、合成语音这类插件常在处理器里返回、由后台任务稍后把结果发出来。以前
``close()`` 之后立刻抛「日程调用已结束」，于是"生成成功但发送失败"（2026-10-20
实机自拍事故）。宽限期内的补发直接走真事件发出去。
"""

AVATAR_URL = "https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100"
"""QQ 头像（用户 m13421）：通讯录里每个人配一张，取 100 像素那档。"""

AVATAR_TTL = 86400.0
"""头像缓存一天。换头像是很慢的事，没必要每次打开通讯录都去要。"""

AVATAR_MAX_BYTES = 512 * 1024
"""单张头像的上限；超过就当没取到（防止被塞个大文件进来）。"""


def _sendable_images(images: list[str] | None) -> list[str]:
    """挑出能真正发出去的图片地址：去重、限量、丢掉取不到的。"""

    picked: list[str] = []
    for item in list(images or []):
        ref = str(item or "").strip()
        if not ref or ref in picked:
            continue
        if not _is_usable_image_ref(ref):
            continue
        picked.append(ref)
        if len(picked) >= MAX_SENT_IMAGES:
            break
    return picked


def _result_message_ids(result: Any) -> list[str]:
    """从 AstrBot 的发送返回值里尽量抠出平台消息 id（有就记，没有不算失败）。

    返回值长什么样取决于适配器：可能是 True、一条消息 id、一个 id 列表，
    也可能是带 ``message_id`` 的对象。这里只做"能认就认"：认不出来返回空列表，
    **绝不**因为抠不到 id 就把这次发送判成失败（计划 §4.4）。
    """

    def _one(item: Any) -> str:
        if isinstance(item, str):
            return item.strip()
        if isinstance(item, dict):
            for key in ("message_id", "id", "msg_id"):
                value = item.get(key)
                if value not in (None, ""):
                    return str(value).strip()
            return ""
        for attr in ("message_id", "id", "msg_id"):
            value = getattr(item, attr, None)
            if value not in (None, ""):
                return str(value).strip()
        return ""

    found: list[str] = []
    items = result if isinstance(result, (list, tuple, set)) else [result]
    for item in items:
        mid = _one(item)
        if mid and mid not in found:
            found.append(mid)
    return found


async def _host_image_base64(ref: str) -> str:
    """请 AstrBot 自己的取图器把它变成 base64（会走它配置的下载与代理）。

    这是「多试一种办法」里的第二种：``urllib`` 直连失败（403 / 证书 / 代理 /
    IPv6）时，宿主那条路往往还是通的；它同时认 http、file、base64 三种写法。
    """

    if not ref:
        return ""
    try:
        from astrbot.core.utils.media_utils import MediaResolver
    except Exception:
        return ""
    try:
        data = await MediaResolver(ref, media_type="image").to_base64()
    except Exception:
        return ""
    text = str(data or "").strip()
    return f"base64://{text}" if text else ""


async def _resolve_image_ref(component: Any) -> str:
    """把一个图片组件换成「模型能吃到」的地址（依次试几种取法）。

    顺序：本地真图片 → 现成的 http/base64 → 组件的 ``convert_to_base64()``
    → 宿主的 ``MediaResolver``。越往后越慢，但越往后越不容易因为地址过期、
    协议端改名、代理设置而失败；全都失败就把原地址交回去，让注解去说明。
    """

    ref = _raw_image_ref(component)
    if _looks_like_image_file(ref) or _is_usable_image_ref(ref):
        return ref
    converter = getattr(component, "convert_to_base64", None)
    if callable(converter):
        try:
            data = await converter()
        except Exception:
            data = ""
        if data:
            return f"base64://{data}"
    for candidate in _image_ref_candidates(component):
        # 原始地址也要过一遍宿主的取图器：它认 http / file:// / base64，
        # 还走宿主自己配的代理与超时（协议端只给文件名时这是最后的办法）。
        converted = await _main_override("_host_image_base64", _host_image_base64)(candidate)
        if converted:
            return converted
    return ref


IMAGE_INBOX_DIR = "image_inbox"
"""插件自己的图片暂存目录（相对插件数据目录）。

协议端给的图是**临时文件**（``data/temp/media_image_*.png``）：等识图/转述真正跑起来时，
它可能已经被宿主清理掉了，日志里就是「图1 file_missing（本地临时文件不存在）」（用户 m07965）。
所以在收到消息的那一刻就把字节复制进这里，之后一直读这一份。
"""

_INBOX_KEEP_SECONDS = 7 * 24 * 3600
_INBOX_MAX_FILES = 400


def _keep_image_file(data_dir: str, ref: str, *, limit: int = 0, now: float = 0.0) -> str:
    """把本地临时图复制成插件目录里的一份副本，返回可长期读取的地址。

    不是本地文件（``http``/``base64``）、读不到、或超过上限时原样返回 ``ref``：
    这些情况本来就有别的路径处理，不该在这里把地址弄丢。
    """

    name = _local_path_of(str(ref or ""))
    if not name or "://" in name:
        return ref
    try:
        source = Path(name)
        if not source.is_file():
            return ref
        size = source.stat().st_size
        if size <= 0 or (limit > 0 and size > limit):
            return ref
        payload = source.read_bytes()
    except OSError:
        return ref
    digest = hashlib.sha256(payload).hexdigest()
    suffix = source.suffix.lower()
    if not suffix or len(suffix) > 6:
        suffix = ".png"
    root = Path(data_dir) / IMAGE_INBOX_DIR
    try:
        root.mkdir(parents=True, exist_ok=True)
        target = root / f"{digest}{suffix}"
        if not target.exists():
            tmp = root / f".{digest}.tmp"
            tmp.write_bytes(payload)
            os.replace(tmp, target)
    except OSError:
        return ref
    _trim_inbox(root, now=now)
    return str(target)


def _trim_inbox(root: Path, *, now: float = 0.0) -> None:
    """顺手清理：太旧的删掉，最多留 ``_INBOX_MAX_FILES`` 份。失败不影响取图。"""

    try:
        stamp = float(now or time.time())
        rows: list[tuple[float, Path]] = []
        for path in root.glob("*"):
            if path.name.startswith(".") or not path.is_file():
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if _INBOX_KEEP_SECONDS > 0 and stamp - mtime > _INBOX_KEEP_SECONDS:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            rows.append((mtime, path))
        if len(rows) <= _INBOX_MAX_FILES:
            return
        rows.sort()
        for _mtime, path in rows[: len(rows) - _INBOX_MAX_FILES]:
            try:
                path.unlink()
            except OSError:
                pass
    except Exception:  # noqa: BLE001 - 清理是顺手的事
        return


async def _image_sources(event: Any, *, positions: dict[int, int] | None = None) -> list[str]:
    """挑出这条消息里的图片，返回可以喂给多模态模型的地址。"""

    sources: list[str] = []
    for component in _image_components(event):
        ref = await _resolve_image_ref(component)
        # 只交"真的能取到"的地址：拿不到时留给 _face_note / 注解去说清，
        # 不然识图模型会收到一个取不到的名字，回一句"未提供图片"（等于白花一次调用）
        if ref and _is_usable_image_ref(ref):
            if ref not in sources:
                sources.append(ref)
            # Bind before a resolver or the local inbox changes the source address.
            if positions is not None:
                positions[id(component)] = sources.index(ref)
    return sources


def _sticker_note(event: Any) -> str:
    """QQ 表情 / 表情包：没有图可读时，用它的名字或文案写成一句人话。

    ``Face`` 是系统小黄脸（只有 id / 名字），``MarketFace`` 是商城表情包
    （通常带一句 ``summary``，例如「笑死」）。这些以前直接丢失，她只看到空气。
    """

    message_obj = getattr(event, "message_obj", None)
    parts: list[str] = []
    for component in list(getattr(message_obj, "message", []) or []):
        if not _component_named_any(component, _FACE_COMPONENT_NAMES):
            continue
        summary = " ".join(
            str(
                getattr(component, "summary", "")
                or getattr(component, "name", "")
                or getattr(component, "text", "")
                or ""
            ).split()
        )
        face_id = str(
            getattr(component, "face_id", "")
            or getattr(component, "id", "")
            or getattr(component, "emoji_id", "")
            or ""
        ).strip()
        kind = "表情包" if _component_named(component, "MarketFace") else "表情"
        label = summary or (f"{kind} {face_id}" if face_id else kind)
        parts.append(f"对方发了个{kind}：{label}" if summary else f"对方发了个{kind}（{label}）")
    if not parts:
        return ""
    return "；".join(dict.fromkeys(parts))


_ATTACHMENT_TEXTS = frozenset({"<attachment>", "[attachment]", "[附件]", "[文件]"})
"""协议端把「只发了一个文件」写成这些占位符（用户 m27012 的真机日志就是 ``<attachment>``）。"""

_ATTACHMENT_COMPONENTS = ("File", "Record", "Video", "Attachment")
"""这些组件里的内容插件读不到——图片是 ``Image``，走的是另一条识图的路。"""


def _attachment_note(event: Any, text: str) -> str:
    """只有附件、没有正文的一条消息：告诉她"这是文件，不是空消息"。

    她看到 ``<attachment>`` 这种占位符只会反问"你刚刚发了什么过来呀 我这边没显示出来"
    （用户 m27012 的真机日志就是这样）。留一句人话，她起码能说清"这个我打不开"。
    """

    body = " ".join(str(text or "").split())
    if body and body.lower() not in _ATTACHMENT_TEXTS:
        return ""
    if _image_components(event):
        return ""
    message_obj = getattr(event, "message_obj", None)
    kinds: list[str] = []
    for component in list(getattr(message_obj, "message", []) or []):
        name = type(component).__name__
        if any(word in name for word in _ATTACHMENT_COMPONENTS):
            kinds.append(name)
    if not kinds and not body:
        return ""
    kind = "语音" if any("Record" in name for name in kinds) else "文件"
    if any("Video" in name for name in kinds):
        kind = "视频"
    return f"对方发来了一条附件（{kind}）。仅凭附件名称不能断言内容，结合上下文判断是否需要交给执行器。"


def _component_named_any(component: Any, names: tuple[str, ...]) -> bool:
    return type(component).__name__ in names


def _provider_supports_images(provider: Any) -> bool | None:
    """这个 Provider 勾选的模态里有没有「图像」。

    AstrBot 把勾选结果记在 ``provider_config['modalities']``：空列表是"没配"
    （按老版本行为当作支持），没有这一项就读不到——那就交给配置里的开关决定。
    """

    config = getattr(provider, "provider_config", None)
    if not isinstance(config, dict):
        return None
    modalities = config.get("modalities", None)
    if modalities == []:
        return True
    if isinstance(modalities, list):
        return "image" in modalities
    return None


def _image_components_debug(event: Any) -> str:
    """取不到图片地址时留下的线索：协议端到底给了什么字段。"""

    parts: list[str] = []
    for component in _image_components(event):
        fields = {
            key: str(getattr(component, key, "") or "")
            for key in ("file", "url", "path", "_type")
        }
        parts.append(" ".join(f"{key}={value}" for key, value in fields.items() if value))
    return " / ".join(part for part in parts if part)


def _is_forwarded(event: Any) -> bool:
    """这条消息是不是「合并转发」。"""

    message_obj = getattr(event, "message_obj", None)
    for component in list(getattr(message_obj, "message", []) or []):
        if type(component).__name__ in ("Forward", "Node", "Nodes"):
            return True
        if type(component).__name__ == "Json" and _multimsg_text(component):
            return True
    text = str(getattr(message_obj, "message_str", "") or "")
    return "[合并转发]" in text or "[聊天记录]" in text


# ---------------- 合并转发：读内容 → 交给多模态模型压成摘要 ----------------

MAX_FORWARD_NODES = 60
"""一条转发最多读多少条消息（再多也没人在意，摘要也放不下）。"""

MAX_FORWARD_IMAGES = 6
"""转发里的图最多送几张给多模态模型。"""

MAX_FORWARD_TEXT_CHARS = 1500
"""送进摘要提示词的原文上限（防一条转发把上下文撑爆）。"""

_FORWARD_PLACEHOLDER_RE = re.compile(
    r"[\[【(（]\s*(?:合并转发|转发消息|转发|聊天记录|message\s*record|forward(?:\s*message)?)\s*[\]】)）]",
    re.IGNORECASE,
)
"""渲染出来的转发占位符：摘要替换正文时要把这些清掉。"""


def _multimsg_text(component: Any) -> str:
    """QQ 的「合并转发」有时是一个 multimsg JSON：把里面的条目读成文本。"""

    data = getattr(component, "data", None)
    if isinstance(data, str):
        try:
            data = json.loads(data.replace("&#44;", ","))
        except Exception:
            return ""
    return _multimsg_text_from(data)


def _multimsg_text_from(data: Any) -> str:
    """multimsg 的 JSON 负载（dict）→ 里面的条目文本。"""

    if not isinstance(data, dict):
        return ""
    if str(data.get("app") or "") != "com.tencent.multimsg":
        return ""
    meta = data.get("meta")
    detail = meta.get("detail") if isinstance(meta, dict) else None
    news = detail.get("news") if isinstance(detail, dict) else None
    if not isinstance(news, list):
        return ""
    lines: list[str] = []
    for item in news:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").replace("[图片]", "").strip()
        if text:
            lines.append(text)
    return "\n".join(lines).strip()


def _strip_forward_placeholders(text: str) -> str:
    """去掉正文里的「[转发消息]」这类占位符，剩下的才是对方自己写的话。

    用户 m00001 的 M4：以前占位符一律换成**半角空格**，于是 ``看看[转发消息]吧``
    被改成 ``看看 吧``——中文句子中间凭空多一个空格。现在按接缝两侧的类型决定：
    任一侧是中文就直粘（:func:`join_wrapped`，和折行修复同一套规则），两侧都是
    ASCII 才补一个空格；占位符在开头 / 结尾时不补任何东西。
    """

    def _drop(match: "re.Match[str]") -> str:
        whole = match.string
        start, end = match.span()
        prev_char = whole[start - 1] if start > 0 else ""
        next_char = whole[end] if end < len(whole) else ""
        if not prev_char or not next_char:
            # 占位符顶在开头 / 结尾：直接删掉，别留前导或尾随空格
            return ""
        return join_wrapped(prev_char, next_char)

    cleaned = _FORWARD_PLACEHOLDER_RE.sub(_drop, str(text or ""))
    return " ".join(cleaned.split()).strip()


def _component_to_segment(component: Any) -> dict[str, Any] | None:
    """AstrBot 的消息组件 → OneBot 那样的 ``{"type":…, "data":…}``。

    转发内容的两种来源（协议端拉回来的 JSON、AstrBot 已经解析好的组件）
    归一成同一种写法，后面只需要一套走法。
    """

    if isinstance(component, dict):
        return component
    name = type(component).__name__
    if name == "Plain":
        return {"type": "text", "data": {"text": str(getattr(component, "text", "") or "")}}
    if name == "Image":
        ref = _raw_image_ref(component)
        return {"type": "image", "data": {"file": ref, "url": ref}}
    if name == "At":
        return {
            "type": "at",
            "data": {
                "name": str(getattr(component, "name", "") or ""),
                "qq": str(getattr(component, "qq", "") or ""),
            },
        }
    if name == "Face":
        return {"type": "face", "data": {}}
    if name == "File":
        return {"type": "file", "data": {"name": str(getattr(component, "name", "") or "")}}
    if name == "Json":
        return {"type": "json", "data": {"data": getattr(component, "data", "")}}
    if name:
        return {"type": name.lower(), "data": {}}
    return None


def _as_node(item: Any) -> dict[str, Any]:
    """AstrBot 的 Node 组件 / OneBot 的节点字典 → 统一的节点字典。"""

    if isinstance(item, dict):
        return item
    name = type(item).__name__
    if name == "Node":
        sender = str(getattr(item, "name", "") or getattr(item, "uin", "") or "").strip()
        content = list(getattr(item, "content", None) or [])
        return {
            "sender": {"nickname": sender},
            "content": [
                segment for segment in (_component_to_segment(c) for c in content)
                if segment is not None
            ],
        }
    return {}


def _node_list(value: Any) -> list[dict[str, Any]]:
    """把各种形态的转发内容归一成节点列表。"""

    if isinstance(value, dict):
        data = value.get("data") if isinstance(value.get("data"), dict) else value
        nodes = (
            data.get("messages")
            or data.get("message")
            or data.get("nodes")
            or data.get("nodeList")
        )
        if isinstance(nodes, list):
            return [_as_node(item) for item in nodes if _as_node(item)]
        return [_as_node(value)] if _as_node(value) else []
    if isinstance(value, (list, tuple)):
        return [_as_node(item) for item in value if _as_node(item)]
    return []


def _node_segments(node: dict[str, Any]) -> list[dict[str, Any]]:
    """节点的内容（可能是段列表，也可能是一段 JSON 文本）。"""

    raw = node.get("message") or node.get("content") or []
    if isinstance(raw, str):
        body = raw.strip()
        if not body:
            return []
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = None
        if isinstance(parsed, list):
            raw = parsed
        else:
            raw = [{"type": "text", "data": {"text": body}}]
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _collect_forward(
    nodes: list[dict[str, Any]],
    *,
    out_text: list[str],
    out_images: list[str],
    out_ids: list[str],
    depth: int = 0,
) -> None:
    """把节点列表摊成「谁说了什么」+ 图片地址（嵌套转发只记 id，等着再去拉）。"""

    if depth > 3:
        return
    for node in nodes:
        if len(out_text) >= MAX_FORWARD_NODES:
            return
        sender = node.get("sender") if isinstance(node.get("sender"), dict) else {}
        who = str(
            sender.get("nickname")
            or sender.get("card")
            or sender.get("user_id")
            or node.get("name")
            or node.get("uin")
            or ""
        ).strip()
        parts: list[str] = []
        for segment in _node_segments(node):
            kind = str(segment.get("type") or "").lower()
            data = segment.get("data") if isinstance(segment.get("data"), dict) else {}
            if kind in ("text", "plain"):
                parts.append(str(data.get("text") or ""))
            elif kind == "image":
                ref = str(data.get("url") or data.get("file") or "").strip()
                if ref:
                    out_images.append(ref)
                    parts.append(f"［图片{len(out_images)}］")
                else:
                    parts.append("［图片］")
            elif kind == "at":
                parts.append(f"@{str(data.get('name') or data.get('qq') or '').strip()}")
            elif kind == "file":
                parts.append(f"［文件:{str(data.get('name') or data.get('file') or '').strip()}］")
            elif kind == "face":
                parts.append("［表情］")
            elif kind == "video":
                parts.append("［视频］")
            elif kind == "record":
                parts.append("［语音］")
            elif kind in ("forward", "forward_msg"):
                fid = data.get("id") or data.get("message_id")
                if fid:
                    out_ids.append(str(fid))
                    parts.append("［里面还有一条转发］")
                else:
                    _collect_forward(
                        _node_list(data.get("content")),
                        out_text=out_text,
                        out_images=out_images,
                        out_ids=out_ids,
                        depth=depth + 1,
                    )
            elif kind == "json":
                nested = _multimsg_text_from(data.get("data"))
                if nested:
                    parts.append(nested)
            elif kind == "nodes":
                _collect_forward(
                    _node_list(data.get("content")),
                    out_text=out_text,
                    out_images=out_images,
                    out_ids=out_ids,
                    depth=depth + 1,
                )
        body = "".join(parts).strip()
        if body:
            out_text.append(f"{who}：{body}" if who else body)


async def _fetch_forward(event: Any, forward_id: str) -> dict[str, Any] | None:
    """去协议端把一条转发拉回来（拿不到就返回 None，调用方保持原样）。"""

    bot = getattr(event, "bot", None)
    api = getattr(bot, "api", None)
    call_action = getattr(api, "call_action", None)
    if not callable(call_action):
        return None
    candidates: list[dict[str, Any]] = [{"message_id": forward_id}, {"id": forward_id}]
    if str(forward_id).isdigit():
        candidates.extend([{"message_id": int(forward_id)}, {"id": int(forward_id)}])
    for params in candidates:
        try:
            result = await call_action("get_forward_msg", **params)
        except Exception:
            continue
        if isinstance(result, dict):
            return result
    return None


async def _forward_digest(event: Any) -> tuple[str, list[str], list[str]]:
    """这条消息里的合并转发 → (原文摘要, 图片地址, 转发 id)。

    三种形态都认：自带内容的 Node/Nodes、只给了 id 的 Forward（去协议端拉一次）、
    QQ 的 multimsg JSON。读不出来就返回空串，调用方保持原来的那句提示。
    """

    forward_ids: list[str] = []
    nodes: list[dict[str, Any]] = []
    multimsg: list[str] = []
    message_obj = getattr(event, "message_obj", None)
    for component in list(getattr(message_obj, "message", []) or []):
        name = type(component).__name__
        if name == "Forward":
            fid = str(getattr(component, "id", "") or "").strip()
            if fid:
                forward_ids.append(fid)
        elif name == "Node":
            nodes.extend(_node_list(component))
        elif name == "Nodes":
            nodes.extend(_node_list(list(getattr(component, "nodes", None) or [])))
        elif name == "Json":
            text = _multimsg_text(component)
            if text:
                multimsg.append(text)
    for fid in list(forward_ids):
        payload = await _fetch_forward(event, fid)
        if payload is None:
            continue
        nodes.extend(_node_list(payload))
    out_text: list[str] = []
    out_images: list[str] = []
    nested_ids: list[str] = []
    _collect_forward(nodes, out_text=out_text, out_images=out_images, out_ids=nested_ids)
    for fid in nested_ids:
        payload = await _fetch_forward(event, fid)
        if payload is None:
            continue
        _collect_forward(
            _node_list(payload), out_text=out_text, out_images=out_images, out_ids=[]
        )
    if not out_text and not out_images and multimsg:
        out_text = list(multimsg)
    digest = "\n".join(out_text).strip()[:MAX_FORWARD_TEXT_CHARS]
    return digest, out_images, forward_ids


def _forward_fingerprint(forward_ids: list[str], digest: str, images: list[str]) -> str:
    """同一条转发的指纹：协议端给了 id 就用 id，否则按内容算。"""

    ids = sorted({str(item).strip() for item in forward_ids if str(item).strip()})
    key = "|".join(ids) if ids else f"{digest}#{'|'.join(images)}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def _clean_forward_summary(text: str, limit: int) -> str:
    """转发摘要的收尾：压成一行、去掉模型爱加的「摘要：」开头、按配置截断。"""

    body = " ".join(str(text or "").split()).strip()
    if not body:
        return ""
    for prefix in ("摘要：", "摘要:", "内容摘要：", "内容摘要:", "总结：", "总结:"):
        if body.startswith(prefix):
            body = body[len(prefix) :].strip()
            break
    body = body.strip("「」“”\"'` ")
    if not body:
        return ""
    if len(body) > limit:
        body = body[: max(1, limit - 1)].rstrip() + "…"
    return body


def _with_forward_summary(text: str, summary: str) -> str:
    """把转发摘要拼进正文：清掉占位符，摘要跟在对方自己写的话后面。"""

    base = _strip_forward_placeholders(text)
    body = f"{FORWARD_SUMMARY_MARK}{summary}"
    return f"{base}\n{body}" if base else body


def _quoted_parts(event: Any) -> tuple[str, str]:
    """这条消息引用了谁说的什么：返回 ``(谁, 内容)``；没有引用就返回两个空串。

    两件容易漏的事：

    - 引用的那条可能**只有图片**（她刚发的照片），这时 ``message_str`` 是空的，
      只照着文本读会得到空串——她会完全不知道对方在指什么；
    - 引用的那条可能就是**她自己**发的：昵称她并不认识，要明确写成「你自己」。
    """

    message_obj = getattr(event, "message_obj", None)
    self_id = str(getattr(event, "get_self_id", lambda: "")() or "")
    for component in list(getattr(message_obj, "message", []) or []):
        if type(component).__name__ != "Reply":
            continue
        text = " ".join(str(getattr(component, "message_str", "") or "").split())
        if not text:
            text = _chain_plain_text(component)
        if not text:
            continue
        sender_id = str(getattr(component, "sender_id", "") or "").strip()
        who = str(getattr(component, "sender_nickname", "") or "").strip()
        if self_id and sender_id and sender_id == self_id:
            who = "你自己"
        return who, text
    return "", ""


def _quoted_text(event: Any) -> str:
    """引用消息压成一行（``小明：晚上吃鱼``）：给看图那一步当背景用。"""

    who, text = _quoted_parts(event)
    if not text:
        return ""
    return f"{who}：{text}" if who else text


def _chain_plain_text(component: Any) -> str:
    """把被引用消息的消息链压成一行（图片写［图片］，表情写［表情］）。

    用户 m00001 的 M4：以前每段之间一律补半角空格，两段中文（``在海`` + ``滨步道``）
    拼出来就是 ``在海 滨步道``。现在接缝交给 :func:`join_wrapped`：任一侧是中文就
    直粘，两侧都是 ASCII 才补一个空格（英文 / 数字的分隔照旧）。

    但 ``@某人`` 是这条中文规则唯一的例外：``@Tom`` + ``你好`` 曾按"中文直粘"
    拼成 ``@Tom你好``，把 @ 贴进了正文。现在**只看前一段是不是以 ``@`` 开头**，
    是就一律补一个半角空格（与后一段是什么语言无关），且后一段先 ``lstrip()``
    再接，避免本来就带前导空白时冒出双空格。
    """

    parts: list[str] = []
    for inner in list(getattr(component, "chain", None) or []):
        if _component_named(inner, "Plain"):
            text = str(getattr(inner, "text", "") or "").strip()
            if text:
                parts.append(text)
        elif _component_named(inner, "Image"):
            parts.append("［图片］")
        elif _component_named(inner, "Face"):
            parts.append("［表情］")
        elif _component_named(inner, "At"):
            name = str(getattr(inner, "name", "") or getattr(inner, "qq", "") or "").strip()
            if name:
                parts.append(f"@{name}")
    merged = ""
    prev_at = False
    """上一段是不是 ``@某人``：是则接缝强制一个半角空格（与下一段的语言无关）。"""
    for part in (" ".join(part.split()) for part in parts if part):
        if not merged:
            merged = part
        elif prev_at:
            merged = merged + " " + part.lstrip()
        else:
            merged = merged + join_wrapped(merged[-1], part[0]) + part
        prev_at = part.startswith("@")
    return merged


def _finish_reason_of(response: Any) -> str:
    """从 AstrBot 的 ``LLMResponse`` 里尽量抠出 ``finish_reason``（用户 m00001）。

    AstrBot 只把原始响应塞在 ``raw_completion`` 里（OpenAI 兼容是 ``choices[0]``，
    其它 Provider 结构各不相同），所以这里一律**防御式**取：拿不到就返回空串，
    由调用方按 ``null`` 记日志——**绝不**编一个 ``stop`` 出来假装正常收尾。
    """

    if response is None:
        return ""
    seen: list[Any] = [getattr(response, "raw_completion", None), response]
    for item in seen:
        if item is None:
            continue
        reason = getattr(item, "finish_reason", None)
        if isinstance(item, dict):
            reason = item.get("finish_reason", reason)
        if isinstance(reason, str) and reason.strip():
            return reason.strip()[:40]
        choices = getattr(item, "choices", None)
        if choices is None and isinstance(item, dict):
            choices = item.get("choices")
        try:
            first = choices[0] if choices else None
        except Exception:
            first = None
        if first is None:
            continue
        reason = getattr(first, "finish_reason", None)
        if isinstance(first, dict):
            reason = first.get("finish_reason", reason)
        if isinstance(reason, str) and reason.strip():
            return reason.strip()[:40]
    return ""

