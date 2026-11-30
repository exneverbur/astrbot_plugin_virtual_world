"""Shared prompt constants, token/echo helpers, and PromptLayerComponent proxy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from typing import Any, Callable, Sequence

from .. import serial_state
from ..memory import RecalledMemory
from ..models import NodeDef, WorldConfig, pronoun_for
from ..mood import day_mood_info, desire_text
from ..extensions import JsonField, normalize_json_field
from ..state import (
    ANNOTATION_KEEP_CHARS,
    FORWARD_SUMMARY_MARK,
    INTENTION_TERMINAL_STATES,
    THOUGHT_KEEP_CHARS,
    WorldState,
    chat_core_text,
    chat_item_is_fresh,
    group_chat_items,
    split_annotation,
    take_last_chat_groups,
)
from ..pathfinding import travel_cost
from ..tool_policy import allowed_tools
from ..agent_tasks import AGENT_TASK_ACTION_ID
from ..meme_store import (
    COLLECT_ACTION_ID,
    COLLECT_BATCH_ACTION_ID,
    SEARCH_ACTION_ID,
    SEND_ACTION_ID,
)


NO_MEMORY_TEXT = "（这里没有特别让你想起什么）"


AGENT_PLAN_SYSTEM_PROMPT = (
    "你在替自己跑一件小事：一次只走一步，每一步只能用系统列给你的那几个工具，"
    "不能凭空说你做了什么。你只输出一个 JSON 对象，不解释、不寒暄。"
    "工具没成功就如实说，绝不把没做成说成做成了；也绝不编造工具名或参数。"
    "拿不准该怎么做、或者刚才那一步没做成时，**先用能查资料的工具查一次**"
    "（网页搜索 / 知识库），照查到的东西再动手——别硬猜参数、别重复同一招。"
)


ANSWERED_CHAT_MAX = 30


ELSEWHERE_CHAT_MAX = 12


CHATTY_EVENT_ACTIONS = ("say", "think", "share")


NOTABLE_EVENT_KINDS = frozenset(
    {
        "action",
        "action_start",
        "move",
        "plan",
        "tool",
        "tool_call",
        "tool_result",
        "chain",
        "schedule",
        "interrupt",
        "wake_up",
        "startled",
        "event",
        "event_help",
    }
)


CHAT_LINE_CHARS = 100


MINE_LINE_CHARS = 100


FORWARD_LINE_CHARS = 420


MEME_DESC_CHARS = 120


REPLY_BATCH_LINE_CHARS = 500


GROUP_NORMS_DEFAULT = (
    "# 群聊是怎么运转的"
    "\n"
    "\n"
    "- 群里经常不是「一个话题谈完再谈下一个」：几个话题同时在跑，话说一半被岔开、"
    "过一会儿又被拎回来，都是常态。**话题突然跳到别处，不代表谁在针对你，"
    "不用惊讶，也不用问「怎么突然说这个」。**"
    "\n"
    "- 一个话题会像潮水一样起来又退下去：热闹一阵，然后自然安静下来，"
    "没有人会宣布「聊完了」。没人接话的那一小段，不代表冷场，也不代表被讨厌。"
    "\n"
    "- 有人会连着发好几条（补一句、改口、或者干脆把上一个话题顶掉），这在群里很正常；"
    "别把每一条都当成新的问题逐条回答。"
    "\n"
    "- 一句话被好几个人重复（复读、接龙）是群里的集体玩法：可以跟着来一句、"
    "发个表情包，也可以不接。**别对着每一条重复都回一遍。**"
    "\n"
    "- 群里很多人只是看着不说话；真正一直在聊的往往就三五个人。"
    "\n"
    "- 在群里开口就是当众讲，私聊才是私下的：同一件事在群里会说得含糊、轻一点。"
)


ECHO_WINDOW_SECONDS = 120.0


ECHO_MIN_COUNT = 3


ECHO_MIN_SENDERS = 2


ECHO_TEXT_CHARS = 24


INSPECT_CAPABILITY_ACTION_ID = "inspect_capability"


CAPABILITY_INDEX_MAX_CHARS = 1200


CAPABILITY_INDEX_MAX_CONSTRAINTS = 2


CAPABILITY_INDEX_HEADING = (
    "# 动作索引（代码按你此刻的位置、手上的东西与状态筛过；每条只有一句）"
)


CAPABILITY_INDEX_AGENT_HEADING = "# 自己动手（Agent）"


CAPABILITY_INDEX_TRUNCATED_NOTE = "（这一轮索引超出预算，排在后面的动作已省略）"


@dataclass(frozen=True)
class CapabilityIndex:
    """一次索引渲染的结果：给模型看的文本 + 给调试输出看的账。"""

    text: str
    kept: tuple[str, ...]
    dropped: tuple[tuple[str, str], ...]
    """``(动作 id, 为什么没进索引)``。可以为空（没有截断），但**每一条都必须带原因**
    ——"少了一个动作却没有说法"是不允许的。"""

    chars: int
    approx_tokens: int
    max_chars: int
    truncated: bool
    agent_included: bool
    heading: str

    @property
    def empty(self) -> bool:
        return not self.text


def approx_tokens(text: Any) -> int:
    """粗略 token 数：CJK / 全角标点按 1 个算，其余按 4 个字符 1 个算。

    够用来做预算与观测（两者都是数量级判断），**不冒充**任何具体分词器的结果：
    真要精确值就用真 tokenizer，那是另一件事（不许为新功能引依赖）。
    """

    body = str(text or "")
    wide = 0
    for char in body:
        if "\u2e80" <= char <= "\u9fff" or "\uff00" <= char <= "\uffef":
            wide += 1
    narrow = len(body) - wide
    return int(wide + (narrow + 3) // 4)


NEWLINE = chr(10)


UNLIMITED_BUDGET = 10 ** 9


CONSTRAINT_MERGE_MIN_HITS = 4


_CONSTRAINT_BUCKETS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "person",
        ("指定", "某个人", "对方", "目标对象", "一个目标"),
        "互动类动作都要指定某个人",
    ),
    ("place", ("地点", "换地方", "哪个房间"), "要换地方先写 walk_to"),
)


def _constraint_bucket(text: str) -> str:
    body = str(text or "")
    for name, keys, _note in _CONSTRAINT_BUCKETS:
        if any(key in body for key in keys):
            return name
    return ""


def merge_repeated_constraints(text: str) -> str:
    """把散落在每一行里的同一条限制并成一句，放在索引开头。

    "互动类动作都要指定某个人"这条限制在 34 行里各写了一遍——加起来比它服务的
    信息还长。归并之后每行只留这条动作**真正独有**的限制，通用约束在开头说一次。
    一个字都不删：被并掉的那句原文意思仍然在开头那一行里。
    """

    body = str(text or "")
    if not body:
        return body
    lines = body.split(NEWLINE)
    hits: dict[str, int] = {}
    parsed: list[tuple[str, list[str]]] = []
    for line in lines:
        head, sep, rest = line.partition(" 限制：")
        if not sep:
            parsed.append((line, []))
            continue
        frags = [item for item in rest.split("；") if item.strip()]
        parsed.append((head, frags))
        for frag in frags:
            bucket = _constraint_bucket(frag)
            if bucket:
                hits[bucket] = hits.get(bucket, 0) + 1
    merged = {name for name, count in hits.items() if count >= CONSTRAINT_MERGE_MIN_HITS}
    if not merged:
        return body
    out: list[str] = []
    for (line, frags) in parsed:
        if not frags:
            out.append(line)
            continue
        keep = [f for f in frags if not (_constraint_bucket(f) in merged)]
        out.append(line + (" 限制：" + "；".join(keep) if keep else ""))
    notes = [note for name, _keys, note in _CONSTRAINT_BUCKETS if name in merged]
    note_line = "（" + "；".join(notes) + "）"
    if out and out[0].startswith("#"):
        out.insert(1, note_line)
    else:
        out.insert(0, note_line)
    return NEWLINE.join(out)


def render_grouped_capability_index(
    groups: Sequence[tuple[str, Sequence[tuple[str, str]]]],
    *,
    agent_line: str = "",
    heading: str = CAPABILITY_INDEX_HEADING,
    agent_heading: str = CAPABILITY_INDEX_AGENT_HEADING,
    max_chars: int = CAPABILITY_INDEX_MAX_CHARS,
) -> CapabilityIndex:
    """按**用途**分组渲染动作索引（P0-5）。预算与截断规则与平铺版一致。

    与平铺版的差别只有两处：

    1. 每组前面有一行小标题（``【交流互动】``），**标题也算预算**（用过一次只算一次）；
    2. 条目按**轮转**挑（每轮各取组里下一条），不是"一组放完再下一组"——
       否则排在前面的那一组会把预算吃光，后面的组一个都看不见（方案 §10.9
       明确要求"不让某组高优先级耗尽全部额度"）。挑完再按用途顺序输出，
       所以同一组的小标题只出现一次。

    组内顺序就是传入顺序（调用方已按可用性/优先级排好）；组与组之间的先后
    由调用方给的分组顺序决定。空组直接跳过。
    """

    try:
        budget = int(max_chars)
    except (TypeError, ValueError):
        budget = CAPABILITY_INDEX_MAX_CHARS
    if budget < 0:
        budget = CAPABILITY_INDEX_MAX_CHARS
    unlimited = budget == 0

    clean: list[tuple[str, list[tuple[str, str]]]] = []
    dropped: list[tuple[str, str]] = []
    for label, rows in list(groups or ()):
        keep: list[tuple[str, str]] = []
        for item in list(rows or ()):
            try:
                action_id, line = item
            except (TypeError, ValueError):
                dropped.append(("", "bad_entry"))
                continue
            key = str(action_id or "").strip()
            body = str(line or "").strip()
            if not key or not body:
                dropped.append((key, "empty_entry"))
                continue
            keep.append((key, body))
        if keep:
            clean.append((str(label or ""), keep))

    agent_text = ""
    line = str(agent_line or "").strip()
    if line:
        agent_text = agent_heading + NEWLINE + line
    spent = len(agent_text) + (1 if agent_text else 0)
    # 组与组之间还要各加一个换行：先把这部分预留出来，否则最后整段会超预算几个字符
    separators = max(0, len(clean) - 1)
    body_budget = (
        UNLIMITED_BUDGET
        if unlimited
        else max(0, budget - spent - (len(heading) + 1) - separators)
    )

    # 轮转挑条目：每轮每组各挑一条。挑中的先记 id，输出时再按用途成组排列。
    chosen: list[tuple[str, str]] = []   # (组名, id)
    used = 0
    heading_cost: dict[str, int] = {}
    cursors = [0] * len(clean)
    while True:
        progressed = False
        for index, (label, rows) in enumerate(clean):
            if cursors[index] >= len(rows):
                continue
            action_id, body = rows[cursors[index]]
            extra = heading_cost.setdefault(label, len("【" + label + "】") if label else 0)
            if label in heading_cost and heading_cost[label] == extra and extra and (
                sum(1 for item_label, _id in chosen if item_label == label) == 0
            ):
                extra = extra  # 第一次用到这个组：标题要算钱
            else:
                extra = 0
            cost = len(body) + 1 + extra
            if used + cost > body_budget:
                continuing = False
                break
            cursors[index] += 1
            chosen.append((label, action_id))
            used += cost
            progressed = True
        if not progressed:
            break

    # 没被挑中的都记 over_budget（有说法，不许静默消失）
    kept_ids = {action_id for _label, action_id in chosen}
    for label, rows in clean:
        for action_id, _body in rows:
            if action_id not in kept_ids:
                dropped.append((action_id, "over_budget"))

    blocks: list[str] = []
    current = ""
    lines: list[str] = []
    for label, rows in clean:
        body_rows = [body for action_id, body in rows if action_id in kept_ids]
        if not body_rows:
            continue
        block: list[str] = []
        if label:
            block.append("【" + label + "】")
        block.extend(body_rows)
        blocks.append(NEWLINE.join(block))
    parts: list[str] = []
    if agent_text:
        parts.append(agent_text)
    if blocks:
        parts.append(heading + NEWLINE + NEWLINE.join(blocks))
    text = NEWLINE.join(parts)
    truncated = any(reason == "over_budget" for _id, reason in dropped)
    if text and truncated:
        note = CAPABILITY_INDEX_TRUNCATED_NOTE
        if len(text) + 1 + len(note) <= budget:
            text += NEWLINE + note
    return CapabilityIndex(
        text=text,
        kept=tuple(action_id for _label, action_id in chosen),
        dropped=tuple(dropped),
        chars=len(text),
        approx_tokens=max(1, len(text) // 2) if text else 0,
        max_chars=budget,
        truncated=truncated,
        agent_included=bool(agent_text),
        heading=heading,
    )


def render_capability_index(
    entries: Sequence[tuple[str, str]],
    *,
    agent_line: str = "",
    heading: str = CAPABILITY_INDEX_HEADING,
    agent_heading: str = CAPABILITY_INDEX_AGENT_HEADING,
    max_chars: int = CAPABILITY_INDEX_MAX_CHARS,
) -> CapabilityIndex:
    """把**已经排好序**的 ``(动作 id, 一行文本)`` 渲染成有预算的索引段（纯函数）。

    参数
    ----
    * ``entries``：优先级**从高到低**（最该被看见的在最前）。顺序由调用方（引擎）
      决定，因为排序要用地点 / 状态 / 优先级这些权威条件，不该在这一层猜；
    * ``agent_line``：``agent_task`` 那一行（Agent 关着时传空串 → 整块不出现）；
    * ``max_chars``：整段字符上限。

    截断规则（超预算先砍谁）
    ------------------------

    1. **Agent 那一块先占预算**：它是"她自己动手"的能力，最该被看见（用户口径），
       所以先扣掉它的长度；哪怕剩下的预算不够，Agent 块也照留（它只有一行）；
    2. 普通条目从**队尾**开始砍——队尾就是优先级最低、最不常用的那些；
    3. 砍了就在段末加一句「已省略」，并把 ``(id, "over_budget")`` 记进
       :attr:`CapabilityIndex.dropped`：**少一个动作必须有说法**（调试输出读它）。

    坏输入（``entries`` 不是序列、元素不是二元组、``max_chars`` 不是正数）一律降级：
    认不出的条目跳过并记进 ``dropped``，绝不抛。
    """

    try:
        budget = int(max_chars)
    except (TypeError, ValueError):
        budget = CAPABILITY_INDEX_MAX_CHARS
    if budget < 0:
        budget = CAPABILITY_INDEX_MAX_CHARS
    unlimited = budget == 0

    cleaned: list[tuple[str, str]] = []
    dropped: list[tuple[str, str]] = []
    for item in list(entries or ()):
        try:
            action_id, line = item
        except (TypeError, ValueError):
            dropped.append(("", "bad_entry"))
            continue
        key = str(action_id or "").strip()
        body = str(line or "").strip()
        if not key or not body:
            dropped.append((key, "empty_entry"))
            continue
        cleaned.append((key, body))

    agent_text = ""
    line = str(agent_line or "").strip()
    if line:
        agent_text = f"{agent_heading}\n{line}"

    spent = len(agent_text) + (1 if agent_text else 0)
    # 标题也算进预算：不算的话整段会稳定超上限一整行标题（离线测量里一眼就能看出来）
    body_budget = (
        UNLIMITED_BUDGET if unlimited else max(0, budget - spent - (len(heading) + 1))
    )
    kept_lines: list[str] = []
    used = 0
    for index, (key, body) in enumerate(cleaned):
        cost = len(body) + (1 if kept_lines else 0)
        if used + cost > body_budget:
            # 从队尾砍：这一条放不下，它和它后面的全部省略（保持"优先级从高到低"的可解释性）
            for later_id, _later in cleaned[index:]:
                dropped.append((later_id, "over_budget"))
            break
        kept_lines.append(body)
        used += cost

    parts: list[str] = []
    if agent_text:
        parts.append(agent_text)
    if kept_lines:
        parts.append(heading + "\n" + "\n".join(kept_lines))
    text = "\n".join(parts)
    any_over_budget = any(reason == "over_budget" for _id, reason in dropped)
    if text and any_over_budget:
        note = CAPABILITY_INDEX_TRUNCATED_NOTE
        # 提示句自己也可能把整段顶过预算：那就**不加**这句（宁可少一句话，也不把
        # 句子从中间切断——截半句在提示词里比没有更糟）。砍了谁永远在调试账里。
        if len(text) + 1 + len(note) <= budget:
            text += "\n" + note
    kept = tuple(key for key, _body in cleaned[: len(kept_lines)])
    return CapabilityIndex(
        text=text,
        kept=kept,
        dropped=tuple(dropped),
        chars=len(text),
        approx_tokens=approx_tokens(text),
        max_chars=budget,
        truncated=any_over_budget,
        agent_included=bool(agent_text),
        heading=heading,
    )


WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


PERIOD_RANGES = (
    (5, "凌晨"),
    (8, "清晨"),
    (11, "上午"),
    (13, "中午"),
    (17, "下午"),
    (19, "傍晚"),
    (23, "晚上"),
    (24, "深夜"),
)


def period_of(hour: int) -> str:
    """把小时换算成「凌晨 / 清晨 / 上午 / …」。"""

    for limit, name in PERIOD_RANGES:
        if hour < limit:
            return name
    return PERIOD_RANGES[-1][1]


def clock_text(now: datetime) -> str:
    """「日期 + 星期 + 时间 + 时段」。提示词与编辑器共用同一套写法。"""

    return (
        f"{now.strftime('%Y-%m-%d')}（{WEEKDAY_NAMES[now.weekday()]}）"
        f"{now.strftime('%H:%M')} —— {period_of(now.hour)}"
    )


def clock_line(now: datetime) -> str:
    """写进提示词的那一行：``现在是：…``。"""

    return f"现在是：{clock_text(now)}"


def prompt_section_index(text: str) -> list[dict[str, Any]]:
    """给一份提示词做分段索引：每段标题 + 字符数。

    提示词动辄三四千字，直接丢进聊天窗口很容易被平台或查看器截掉尾巴——
    有了索引就能一眼看出「哪一段在、哪一段是空的、总共多长」。
    """

    sections: list[dict[str, Any]] = []
    title = "（开头）"
    size = 0
    for line in (text or "").splitlines():
        stripped = line.strip()
        heading = ""
        if stripped.startswith("# ==========") and "：" in stripped:
            heading = stripped.strip("#= ").strip()
        elif stripped.startswith("# ") and not stripped.startswith("# ===="):
            heading = stripped[2:].strip()
        if heading:
            if "（" in heading and len(heading) > 16:
                heading = heading.split("（", 1)[0] + "…"
            heading = heading.rstrip("：: ")
            if size or sections:
                sections.append({"title": title, "chars": size})
            title = heading
            size = 0
            continue
        size += len(line) + 1
    if size or not sections:
        sections.append({"title": title, "chars": size})
    return sections


_REASONING_ORDER = ("env", "state", "mood", "who", "inner", "intent")


_REASONING_LABELS = {
    "env": "在哪",
    "state": "状态",
    "mood": "心情",
    "who": "在和谁说话",
    "inner": "心里想的",
    "intent": "打算怎么办",
}


CHAT_THOUGHT_PREFIX = "\n［你当时心里想的："


CHAT_THOUGHT_RULE = (
    "带「［你当时心里想的：…］」的是你自己说那句话之前脑子里冒出来的念头："
    "它只帮你接上自己当时的打算，**不要照着念出来**，也不要当成别人说过的话。\n"
)


def _mentions_me(text: str, names: list[str]) -> bool:
    """这条群聊记录里有没有点名找她：@ 了她，或者叫了她的名字/名片。

    别人消息里的「你」不算——中文里那个「你」几乎总是指群里另一个人。
    """

    body = str(text or "")
    if not body:
        return False
    # 新旧措辞都认：留档里可能还存着旧版的注解（那是历史数据，不会自己改写）
    if "@ 了你" in body or "@ 了：你" in body or "你（" in body:
        return True
    return any(name and name in body for name in names)


_TOOL_CATEGORY_ORDER = ("查资料", "记事", "写文件", "插件", "别的")


_TOOL_CATEGORY_WORDS = (
    ("查资料", ("search", "fetch", "extract", "browse", "crawl", "web", "http")),
    ("记事", ("memo", "note", "remember", "memory")),
    ("写文件", ("file", "artifact", "write", "read_", "edit_", "download")),
    ("插件", ("plugin", "forge", "install", "skill")),
)


def _tool_category(name: str) -> str:
    """工具属于哪一类：只按名字猜，猜不出就归「别的」（用户 m11096 第 13 条）。"""

    lowered = str(name or "").lower()
    for label, words in _TOOL_CATEGORY_WORDS:
        if any(word in lowered for word in words):
            return label
    return "别的"


def _one_line(value: Any, limit: int = 140) -> str:
    """把任意内容压成一行：转发、引用、多段文本在提示词里都会把排版撑乱。"""

    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


_SENTENCE_TAILS = ("。", "！", "？", "；", "…", ".", "!", "?", ";")


def clip_line(value: Any, limit: int) -> str:
    """聊天记录里的一行：太长就截断，并写清"这条还有多少字没显示"。

    只留一个光秃秃的「…」会让她以为对方话说到一半（"你倒是说完啊"），
    所以截断时把还剩多少字一并写出来，而且尽量切在句末。

    ``［…］`` 那段注释（@ 了谁、引用了什么）**不跟着正文掐**：
    它是"这句到底冲谁说的"的关键，掐掉半句（"（其中 老普机器人… 还有 12 字没显示"）
    反而会让她把别人的话当成在叫自己。
    """

    text = " ".join(str(value or "").split())
    limit = max(1, int(limit or 0))
    body, note = split_annotation(text)
    kept_note = note[:ANNOTATION_KEEP_CHARS]
    if len(body) <= limit:
        return f"{body}{kept_note}"
    cut = body[:limit]
    for tail in _SENTENCE_TAILS:
        position = cut.rfind(tail)
        # 别为了断句砍掉太多：至少留一半
        if position >= limit // 2:
            cut = cut[: position + 1]
            break
    return f"{cut}…（这条还有 {len(body) - len(cut)} 字没显示）{kept_note}"


def _addressing_labels(item: dict[str, Any]) -> str:
    """这一条是冲谁说的：@ 名单 + 引用对象（看不清就留空，不猜）。

    群里问一句「你倒是说啊」，不写清楚很容易被她当成在问自己。
    ``at`` / ``reply_to`` 是收到消息时就结构化存下的，所以这里不用再猜。
    """

    targeted = [
        entry for entry in (item.get("at_targets") or []) if isinstance(entry, dict)
    ]
    reply = item.get("reply_to") if isinstance(item.get("reply_to"), dict) else {}
    labels: list[str] = []
    for entry in targeted:
        if entry.get("self"):
            labels.append("你")
            continue
        if str(entry.get("id") or "") == "all":
            labels.append("所有人")
            continue
        name = " ".join(str(entry.get("name") or entry.get("id") or "").split())
        if name:
            labels.append(f"@{name}")
    if reply:
        who = " ".join(str(reply.get("name") or reply.get("id") or "").split())
        if who:
            labels.append(f"引用 {who}")
    return "、".join(dict.fromkeys(labels))


def _addressing_hint(item: dict[str, Any]) -> str:
    """确定不是在跟她说话时，替她点一句——省得她把别人的话揽到自己身上。"""

    kind = str(item.get("addressing") or "")
    if kind == "me":
        return ""
    if kind == "others":
        return "　（这句是冲别人说的，不是在问你）"
    return ""


def _router_hint(item: dict[str, Any]) -> str:
    """意图路由的**事前**判定：回复之前就知道这句是不是冲她说的。

    和 :func:`_addressing_hint` 分开：那个是主模型回完之后自己标的（只认 @ 和引用），
    这个在消息到达时就由意图路由的判断模型给出来了——一批里被合并掉、正文根本没进
    请求的那几条，只有这份判定能说明它们冲谁说。已经有 ``addressing`` 时不叠一句
    （结构化的 @ / 引用更硬），两边都留空就不写。
    """

    if "router_directed" not in item:
        return ""
    if str(item.get("addressing") or ""):
        return ""
    to = " ".join(str(item.get("router_to") or "").split())
    if item.get("router_directed"):
        return "　（意图路由判定这句是冲你说的）"
    if to and to not in ("机器人", "不确定", "大家", "所有人"):
        return f"　（意图路由判定这句是冲 {to} 说的）"
    if to == "不确定":
        # 路由自己都说没看准：别替它把话说死成"不是在跟你说话"
        return "　（意图路由不确定这句是不是冲你说的）"
    return "　（意图路由判定这句不是在跟你说话）"


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """取字段：既认 ``PersonView`` 这种对象，也认引擎拼好的 dict。"""

    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _dwell_text(minutes: float) -> str:
    """「多久」说成人话：45 分钟 / 2 小时 / 3 小时 20 分。"""

    value = max(0, int(round(float(minutes or 0.0))))
    if value < 60:
        return f"{value} 分钟"
    hours = value // 60
    rest = value % 60
    return f"{hours} 小时" + (f" {rest} 分" if rest else "")


def _duration_text(seconds: Any) -> str:
    """把秒数说成人话（动作时长范围那一行用）。"""

    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return ""
    hours, rest = divmod(total, 3600)
    minutes = rest // 60
    if hours and minutes:
        return f"{hours} 小时 {minutes} 分"
    if hours:
        return f"{hours} 小时"
    return f"{minutes} 分钟"


def lean_prompt(text: str) -> str:
    """去掉"劝导语"，只留事实与格式——给 A/B 实验用的**纯后处理**。

    删的是三块"提醒她该怎么做人"的话（不删功能，规则本体还在格式段里）：
    1. 「你最近说过的话」那段负向约束；
    2. 「最后确认」那段近因锚点；
    3. 输出格式里"关于 reasoning / memory / chat_note / open_topic / valence_delta /
       affinity_delta"这一串字段劝导（JSON 示例与 actions 规范都留着）。

    放在这里而不是做成开关，是为了**不动生产路径**：只有测评会用它。
    """

    lines = str(text or "").splitlines()
    kept: list[str] = []
    skipping_section = False
    skipping_fields = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("# 你最近说过的话") or stripped.startswith("# 最后确认"):
            skipping_section = True
            continue
        if skipping_section:
            if stripped.startswith("# "):
                skipping_section = False
            else:
                continue
        if stripped.startswith("关于 ") and stripped.endswith("："):
            skipping_fields = True
            continue
        if skipping_fields:
            if stripped.startswith("actions 是你要执行的动作列表") or stripped.startswith("# "):
                skipping_fields = False
            else:
                continue
        kept.append(line)
    return "\n".join(kept)


_CAPTION_BLIND_MARKERS = (
    "无法查看图片",
    "无法查看",
    "看不到图",
    "看不清图片",
    "看不清",
    "看不出来",
    "无法识别",
    "无法读取",
    "无法辨认",
    "没有图片",
    "图片无法显示",
)


def readable_caption(text: str) -> str:
    """转述结果其实是"没看清"时，换成一句人话。

    弱一点的多模态模型经常照格式回一句「无法查看图片｜其它｜文字模糊/部分可辨」——
    原样塞进提示词既占地方，又容易让她以为"这张图里没什么东西"。
    """

    body = " ".join(str(text or "").split())
    if not body:
        return ""
    head = body.split("｜")[0].split("|")[0].strip()
    if len(head) <= 24 and any(marker in head for marker in _CAPTION_BLIND_MARKERS):
        return "这张图没读清楚（转述模型没看清画面）"
    return body


def image_captions_of(item: dict[str, Any]) -> dict[str, str]:
    """Read derived captions, excluding legacy failure reports and topic relations."""

    captions: dict[str, str] = {}
    for ref, value in dict(item.get("captions") or {}).items():
        text = str(value or "").strip()
        if not text or "这张图没读清楚（转述模型没看清画面）" in text or readable_caption(text) != text:
            continue
        # Numbered legacy captions may hide the failure behind their image label.
        body = text.split("：", 1)[-1] if text.startswith("第") else text
        if readable_caption(body) != body:
            continue
        if item.get("captions_version") != 2:
            for marker in ("与话题的关系", "和话题的关系", "与当前话题", "关系："):
                if marker in text:
                    text = text.split(marker, 1)[0].rstrip(" ｜|，,。;；")
        if text:
            captions[str(ref)] = text
    return captions


def _fingerprint(text: str) -> str:
    """给一句话算个"指纹"：只留字母数字，用来干掉提示词里的重复行。"""

    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


_PARAM_KEY_WORDS = frozenset(
    {
        "user",
        "text",
        "evidence",
        "kind",
        "bond",
        "goal",
        "at",
        "say",
        "url",
        "keyword",
        "days",
        "limit",
        "queries",
        "search_depth",
        "meme_id",
        "intent",
        "action_id",
    }
)


def _row_has_pictures(item: Any) -> bool:
    """这一行记录里有没有图（直接带的，或者只有转述的）。"""

    if not isinstance(item, dict):
        return False
    if any(str(ref).strip() for ref in (item.get("images") or [])):
        return True
    return any(str(value).strip() for value in image_captions_of(item).values())


def _echo_key(text: str) -> str:
    """接龙判定的"这句话是不是同一句"：去掉标点空白、截短，只比内容。"""

    core = "".join(ch for ch in str(text or "") if ch.isalnum())
    return core[:ECHO_TEXT_CHARS]


def _is_image_echo_row(item: dict[str, Any], text: str) -> bool:
    """这一行是不是纯图片/表情包（没有独立文字正文）的发言。"""

    if not _row_has_pictures(item):
        return False
    raw = str(item.get("text") or "").strip()
    if not raw:
        return True
    stripped = re.sub(
        r"（(?:发了\s*\d*\s*张图|发了一张图|见图[^）]*|图片：[^）]*)）", "", raw
    ).strip()
    stripped = re.sub(r"［[^］]*(?:图|表情包)[^］]*］", "", stripped).strip()
    return not stripped


def collapse_echo_chains(
    rendered: list[tuple[dict[str, Any], str]],
    *,
    window: float = ECHO_WINDOW_SECONDS,
    min_count: int = ECHO_MIN_COUNT,
    min_senders: int = ECHO_MIN_SENDERS,
    image_echo_enabled: bool = True,
    image_echo_threshold: int = ECHO_MIN_COUNT,
) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    """把"接龙/复读"折成一行，并给出一句说明（用户 2026-11-14，v3.1.0 扩展图片接龙）。

    群聊里同一句话（或连着发图/斗图）被几个人连着刷，是集体玩法而不是
    "好几个人分别说了同样的话"。原样逐条列出来，模型会当成信息量，逐条回应——
    那是当前最明显的读错场景。

    返回 ``(折叠后的行, 需要追加到聊天记录末尾的说明)``：

    - 文字接龙：连续（时间窗内、彼此相邻）的同一句、至少 ``min_count`` 条、
      至少 ``min_senders`` 个不同的人 → 合成一行
      ``- [12:04] 小明、小红、阿杰: （接龙）「哈哈哈哈」×5``；
    - 图片接龙：开启 ``image_echo_enabled`` 时，连续纯图片/表情包达到
      ``image_echo_threshold`` 张且至少 ``min_senders`` 人 → 合成一行
      ``- [12:04] 小明、小红、阿杰: （图片接龙，最后：…）×3``；
    - 说明只写一句，讲清"他们在接龙、可以跟一句或不接"，不重复正文。

    她自己说的话不参与接龙：她连说两句同一句话是重复，不是群里的玩法。
    """

    if not rendered:
        return rendered, []
    min_c = max(2, int(min_count or ECHO_MIN_COUNT))
    min_s = max(1, int(min_senders or ECHO_MIN_SENDERS))
    img_c = max(2, int(image_echo_threshold or min_c))
    kept: list[tuple[dict[str, Any], str]] = []
    notes: list[str] = []
    index = 0
    total = len(rendered)
    while index < total:
        item, text = rendered[index]
        if item.get("is_self") or item.get("internal"):
            kept.append(rendered[index])
            index += 1
            continue
        is_img = bool(image_echo_enabled and _is_image_echo_row(item, text))
        key = "" if is_img else _echo_key(text)
        if not key and not is_img:
            kept.append(rendered[index])
            index += 1
            continue
        run = [rendered[index]]
        senders = {str(item.get("user_id") or item.get("name") or "")}
        first_at = float(item.get("at", 0) or 0.0)
        cursor = index + 1
        while cursor < total:
            nxt_item, nxt_text = rendered[cursor]
            if nxt_item.get("is_self") or nxt_item.get("internal"):
                break
            if is_img:
                if not _is_image_echo_row(nxt_item, nxt_text):
                    break
            else:
                if _is_image_echo_row(nxt_item, nxt_text) or _echo_key(nxt_text) != key:
                    break
            nxt_at = float(nxt_item.get("at", 0) or 0.0)
            # 窗口按**第一句**算，不是相邻两句的间隔：否则"每两分钟一句"能一路串下去，
            # 把半小时里零散的重复都当成一次接龙。
            if first_at and nxt_at and abs(nxt_at - first_at) > window:
                break
            run.append(rendered[cursor])
            senders.add(str(nxt_item.get("user_id") or nxt_item.get("name") or ""))
            cursor += 1
        threshold = img_c if is_img else min_c
        if len(run) < threshold or len(senders) < min_s:
            kept.extend(run)
            index = cursor
            continue
        names: list[str] = []
        for one, _t in run:
            name = str(one.get("name") or one.get("user_id") or "").strip()
            if name and name not in names:
                names.append(name)
        head, _t = run[0]
        tail_item, _tail_t = run[-1]
        who = "、".join(names[:4]) + ("等" if len(names) > 4 else "")
        merged = {
            "name": who,
            "user_id": "",
            "at": float(tail_item.get("at", 0) or 0.0),
            "origin": head.get("origin"),
            "internal": False,
            "is_self": False,
            "echo": True,
            "echo_kind": "image" if is_img else "text",
        }
        if is_img:
            caps = [
                str(v).strip()
                for v in image_captions_of(tail_item).values()
                if str(v).strip()
            ]
            tail_desc = clip_line(caps[0], ECHO_TEXT_CHARS) if caps else "发了一张图"
            body = f"（图片接龙，最后：{tail_desc}）×{len(run)}"
            notes.append(
                f"（他们在图片接龙/斗图：{len(names)} 个人连发了 {len(run)} 张图——"
                f"可以跟着来一张、接一句，也可以不接；不用逐张回应）"
            )
        else:
            body = (
                f"（接龙）「{clip_line(str(head.get('text') or ''), ECHO_TEXT_CHARS)}」"
                f"×{len(run)}"
            )
            notes.append(
                f"（他们在接龙：同一句「"
                f"{clip_line(str(head.get('text') or ''), ECHO_TEXT_CHARS)}"
                f"」被 {len(names)} 个人刷了 {len(run)} 次——可以跟着来一句、"
                f"发个表情包，也可以不接；不用逐条回应）"
            )
        kept.append((merged, body))
        index = cursor
    return kept, notes[:2]


def _short(detail: Any, limit: int = 60) -> str:
    text = str(detail)
    return text if len(text) <= limit else text[:limit] + "…"


def _affect_hint(affect: float) -> str:
    """把心潮数值翻译成给大模型看的程度描述（边界与 mood.BAND_CUTS 对齐）。"""

    value = float(affect or 0.0)
    if value >= 0.8:
        return "情绪翻涌，几乎压不住"
    if value >= 0.62:
        return "明显被勾起情绪"
    if value >= 0.45:
        return "心里有点起伏"
    if value >= 0.25:
        return "比较平静"
    return "情绪很淡，不太想表达"


def _valence_hint(valence: float) -> str:
    """把效价数值翻译成给大模型看的方向描述（边界与 mood.BAND_CUTS 对齐）。"""

    value = float(valence if valence is not None else 0.5)
    if value >= 0.8:
        return "心情很好"
    if value >= 0.62:
        return "心情偏好"
    if value >= 0.45:
        return "心情一般"
    if value >= 0.25:
        return "心情有点差"
    return "心情很差"


def _energy_hint(energy: float) -> str:
    """把精力（活动劲头，不等于困不困）翻译成当下体感与表达/行动倾向。"""

    value = float(energy if energy is not None else 0.5)
    if value < 0.25:
        return (
            "身上发沉、提不起劲——说话慢半拍、简短省力，"
            "只想找个舒服的地方靠着或躺下，折腾人的事一概不想动"
        )
    if value < 0.45:
        return "有点累了，劲头不太足——聊得动但懒得长篇大论，更愿意做点不费神的轻动作（窝着、听歌、发呆）"
    if value < 0.75:
        return "精力够用、状态松弛——说话自然，手头空闲时顺着兴致挑件喜欢的小事做会挺舒坦"
    return "精神头很足、手痒想动——语气可以轻快一点，愿意主动折腾点事、出门走走或接长一点的话题"


def _loneliness_hint(loneliness: float) -> str:
    """把孤独感翻译成当下体感与社交倾向。"""

    value = float(loneliness if loneliness is not None else 0.3)
    if value < 0.30:
        return "一个人待着挺自在，不急着找人——有人搭话就自然接，没人找也能安心干自己的事"
    if value < 0.55:
        return "不算孤单，但有人聊两句也不错——看到有意思的事可以顺手分享，不强求回应"
    if value < 0.75:
        return "有点安静过头、心里挂念着人——语气会比平时更愿意留住话题，或者想主动戳一下熟悉的人说句话"
    return "很想有人搭理自己——容易主动找话头、凑到人多的地方，或者直接跟在意的人表达想聊一会"


def _curiosity_hint(curiosity: float) -> str:
    """把好奇心翻译成当下体感与探索倾向。"""

    value = float(curiosity if curiosity is not None else 0.5)
    if value < 0.30:
        return "现在对新东西没什么兴致，更偏向熟悉、省心的日常动作或随便聊点近况"
    if value < 0.55:
        return "心态开放——平时不刻意找事，但如果话题勾起兴趣或手头有空，愿意顺手看一眼、试一下"
    if value < 0.75:
        return "心里冒出不少小念头——聊天时容易追问细节，独处时想搜点感兴趣的东西或换件新鲜事做"
    return "对新鲜事劲头很足——特别想查资料、琢磨新话题，或者把刚发现的有意思的事分享出去"


def _boredom_hint(boredom: float) -> str:
    """把无聊感翻译成当下体感与换境/找事倾向。"""

    value = float(boredom if boredom is not None else 0.3)
    if value < 0.30:
        return "手头和心里都不空，能踏实待在原地，不需要刻意找乐子"
    if value < 0.50:
        return "稍微有点空下来了——可以顺手找件轻松的事打发时间，或者跟人闲扯两句"
    if value < 0.75:
        return "已经有点坐不住了——容易叹气、吐槽无聊，很想立刻找点具体的事干或去别的房间转转"
    return "在原地实在待不下去了——优先换个地方、出门透气，或者主动挑起个新动静把这股闷劲破掉"


def _prompt_builder_cls() -> type | None:
    import sys

    pkg_parent = (__package__ or "").rsplit(".", 1)[0]
    mod = sys.modules.get(f"{pkg_parent}.prompt") if pkg_parent else None
    if mod is None:
        mod = sys.modules.get("core.prompt")
    return getattr(mod, "PromptBuilder", None) if mod is not None else None


class PromptLayerComponent:
    """Base component proxy delegating state and helper lookups to ``PromptBuilder``."""

    FACT_KIND_ORDER = ("基本信息", "关系", "约定", "喜好", "厌恶", "习惯", "近况", "other")
    FACT_KIND_LABELS = {
        "基本信息": "关于他",
        "关系": "他身边的人",
        "约定": "你们的约定",
        "喜好": "他喜欢",
        "厌恶": "他不喜欢",
        "习惯": "他的习惯",
        "近况": "他最近",
        "other": "其他",
    }
    TRUST_PHRASES: tuple[tuple[float, str], ...] = (
        (0.6, "他说的话你基本不用怀疑"),
        (0.3, "他说的话你大体信得过"),
        (0.1, "他说的话你多半会信"),
        (-0.1, ""),
        (-0.3, "他说的话你会多留个心眼"),
        (-0.6, "他说的话你不太信"),
        (-1.1, "他说的话你基本不信"),
    )
    AUTONOMOUS_MANNERS = (
        "# 说话时的分寸（自己开口时都按这个来）\n"
        "- 这几句是**你自己想说**的，不是被谁问到的：别写成在向全场吆喝、招呼、招揽；\n"
        "- 不要推销、不要讨好（例如「想吃吗」「吱一声」「要的扣 1」「我给你留了一份」）；\n"
        "- 不要和最近说过的话重复，换一种说法和句式；\n"
        "- 某个话题还留在你的记忆 / 备忘里，**不代表要再答一遍**：那只是你还记得；\n"
        "- 只有别人又说了新话、有个问题还没答完、或者真出了新事情，才接着往下说；\n"
        "- 你上一句没人接时，优先说你自己的状态或正在做的事，要不就安静；\n"
        "- 真要延续旧话题就用「刚才那个……」补新的信息，别把上次的结论再讲一遍；\n"
        "- 真没什么想说的就**保持安静**——不开口比硬找一句更像真人。\n"
    )
    VOICE_SCENES = (
        ("daily", "日常闲聊：对方随口问候、聊近况或日常小事时的自然接话"),
        ("ask", "主动开口：想找对方聊两句、问一件事或主动提个小要求"),
        ("share", "顺口分享：刚做完一件小事、看到好玩的东西，随口跟对方提一句"),
        ("group", "群聊插话：群里大家正在聊某个话题，顺势插一句（非一对一）"),
        ("quiet", "简短敷衍：没什么可说的、懒得展开时的极短回应"),
        ("tease", "被撩或被夸：面对夸奖、调侃或亲近试探时的反应"),
        ("praise", "小得意：做成一件事或被认可时流露出的开心或得意"),
        ("snap", "被怼或冒犯：面对调侃过头、杠精或吐槽时的回击方式"),
        ("ignored", "冷场收尾：说完一句话没人接时怎么自然收住"),
        ("boundary", "拒绝越界：遇到不方便、不想做或越线请求时的拒绝语气"),
        ("comfort", "安慰对方：对方心情低落、抱怨或难过时的陪伴方式"),
        ("night", "深夜困倦：夜深犯困、准备休息或道晚安时的说话状态"),
    )
    INTENT_CHOICES = (
        "闲聊",
        "夸她",
        "阴阳/挤对",
        "试探",
        "开玩笑",
        "求安慰",
        "求助",
        "越界越线",
        "邀约/叫你做事",
        "别的",
    )

    def __init__(self, builder: Any) -> None:
        object.__setattr__(self, "_builder", builder)

    def __getattribute__(self, name: str) -> Any:
        if name == "_builder" or (name.startswith("__") and name.endswith("__")):
            return object.__getattribute__(self, name)
        builder = object.__getattribute__(self, "_builder")
        if builder is not None:
            pb_cls = _prompt_builder_cls()
            b_dict = getattr(builder, "__dict__", None)
            if b_dict is not None and name in b_dict:
                val = b_dict[name]
                if pb_cls is None or getattr(val, "__func__", None) is not getattr(
                    pb_cls, name, None
                ):
                    return val
            if (
                pb_cls is not None
                and isinstance(builder, pb_cls)
                and type(builder) is not pb_cls
                and hasattr(type(builder), name)
                and getattr(type(builder), name, None) is not getattr(pb_cls, name, None)
            ):
                return getattr(builder, name)
        try:
            return object.__getattribute__(self, name)
        except AttributeError:
            if builder is None:
                raise
            return getattr(builder, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "_builder":
            object.__setattr__(self, name, value)
            return
        builder = object.__getattribute__(self, "_builder")
        setattr(builder, name, value)
