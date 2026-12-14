"""VW 的流程型 skill（P4-2）：**一种"这类事按这几步做"的可复用方法**。

和经验（P3）的区别：经验是「做过一次，知道大概怎么做」；skill 是「已经验证过、
可以照着走的一串步骤，而且知道自己需要哪些能力」。2026-10 重写：**每个字段都要
进得了提示词才算数**，以前 `summary / when_not / verify / tags` 一个字都不进
提示词，等于白写。

* ``when_to_use``：什么时候该用（触发词，最短 2 个字——1 个字的触发词会误伤一切）；
* ``when_not``：什么时候**不该**用。命中即否决，比正向命中更硬；
* ``steps``：一步一步做什么，每步带 ``action``（对得上的动作/工具 id，没有就空串）；
* ``capabilities``：缺了就不能执行——**绝不假装可执行**；
* ``verify``：做完拿什么检查；
* ``status / version / hash / use_count / last_used_at``：能不能用、哪一版、用过几次；
* ``scope / source``：这条流程管多大范围、是谁写的（内置 / 派生 / Agent 提炼）。

内置 skill（official）与派生/Agent 提炼的（derived/agent）在数据上分开，
内置的**不允许被覆盖**——派生版本另存一条，源不同、身份不同。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

#: 这张表的形状版本。改了列/含义就 +1——启动时旧版本会先归档再重建（见 db.py）。
SCHEMA_VERSION = 2

STATUS_CANDIDATE = "candidate"
STATUS_ACTIVE = "active"
STATUS_REVOKED = "revoked"
STATUSES = (STATUS_CANDIDATE, STATUS_ACTIVE, STATUS_REVOKED)

STATUS_LABELS = {
    STATUS_CANDIDATE: "候选",
    STATUS_ACTIVE: "可用",
    STATUS_REVOKED: "已撤销",
}

SOURCE_OFFICIAL = "official"
SOURCE_DERIVED = "derived"
SOURCE_AGENT = "agent"
SOURCES = (SOURCE_OFFICIAL, SOURCE_DERIVED, SOURCE_AGENT)

SOURCE_LABELS = {
    SOURCE_OFFICIAL: "内置",
    SOURCE_DERIVED: "派生副本",
    SOURCE_AGENT: "Agent 提炼",
}

DEFAULT_SCOPE = "general"

#: 触发词最短长度。1 个字的触发词（「查」「做」）会把什么都捞进来。
MIN_TRIGGER_CHARS = 2
#: 一次最多丢几条候选进提示词（以前是硬编码 [:3]，通用条会把专用条挤掉）。
MAX_CANDIDATES = 8
#: 候选块的总字数上限。超了从**末尾**整条丢，别把一句话砍成半句。
MAX_BLOCK_CHARS = 900
#: 空 situation（自主轮）时只列「名字 + 一句话」，最多几条。
IDLE_CANDIDATES = 3
#: 空 situation 的清单按会话节流（秒）。tick 是 5 秒一拍，不节流会把 token 吃干。
IDLE_INJECT_SECONDS = 600.0

HEADER = "【这类事可以照着做】"
IDLE_HEADER = "【这些事有现成做法】"
LEARNED_HEADER = "【我实操跑通过的拿手能力（同类型任务我都做得到，不限于上次的具体主题）】"


def _text(value: Any) -> str:
    return str(value or "").strip()


_TERM_SPLIT = re.compile(r"[/|、,;，；]+")


def _split_terms(value: Any) -> tuple[str, ...]:
    """把「a/b、c」这种写法拆成一个个词（触发词、能力、标签都用它）。

    传进来的是 JSON 解出来的列表也行：每一项再按分隔符拆一次，去空去重保序。
    """

    if isinstance(value, str):
        raw: list[str] = [value]
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw = [str(item) for item in value]
    else:
        raw = []
    seen: set[str] = set()
    terms: list[str] = []
    for item in raw:
        for piece in _TERM_SPLIT.split(str(item or "")):
            piece = piece.strip()
            if piece and piece not in seen:
                seen.add(piece)
                terms.append(piece)
    return tuple(terms)


def _json_list(value: Any) -> list[Any]:
    """库里的 json 列 → 列表（容忍已经是列表、或者不是 json 的旧值）。"""

    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return [raw]
        if isinstance(parsed, list):
            return list(parsed)
        return [parsed]
    return []


@dataclass(frozen=True)
class Step:
    """一步：做什么（给人看）+ 用哪个动作/工具（给机器对）。"""

    text: str = ""
    action: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"text": self.text, "action": self.action}

    def __str__(self) -> str:  # noqa: D105 —— 拼 md / 拼提示词时当字符串用
        return self.text


def _step(value: Any) -> Step:
    if isinstance(value, Step):
        return value
    if isinstance(value, Mapping):
        return Step(
            text=_text(value.get("text") or value.get("step") or value.get("title")),
            action=_text(value.get("action") or value.get("tool")),
        )
    return Step(text=_text(value), action="")


def _steps(value: Any) -> tuple[Step, ...]:
    if isinstance(value, str):
        raw: list[Any] = [value]
    else:
        raw = list(value or ())
    out = tuple(step for step in (_step(item) for item in raw) if step.text)
    return out


def identity_of(title: Any, steps: Iterable[Any]) -> str:
    body = _text(title) + "\u0000" + "\u0000".join(_step(step).text for step in steps or ())
    return "skill_" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def content_hash(title: Any, steps: Iterable[Any], caps: Iterable[Any]) -> str:
    payload = {
        "title": _text(title),
        "steps": [_step(step).as_dict() for step in steps or ()],
        "caps": sorted(_text(item) for item in (caps or ())),
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]


@dataclass(frozen=True)
class Skill:
    """一个 skill（形状与库里的行一致；``file`` 只有内置才有）。"""

    skill_id: str = ""
    title: str = ""
    summary: str = ""
    when_to_use: tuple[str, ...] = ()
    when_not: str = ""
    steps: tuple[Step, ...] = ()
    capabilities: tuple[str, ...] = ()
    verify: str = ""
    tags: tuple[str, ...] = ()
    scope: str = DEFAULT_SCOPE
    source: str = SOURCE_AGENT
    version: int = 1
    hash: str = ""
    status: str = STATUS_CANDIDATE
    use_count: int = 0
    last_used_at: float = 0.0
    note: str = ""
    file: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0

    @property
    def active(self) -> bool:
        return self.status == STATUS_ACTIVE

    @property
    def builtin(self) -> bool:
        return self.source == SOURCE_OFFICIAL

    @property
    def step_texts(self) -> tuple[str, ...]:
        return tuple(step.text for step in self.steps)

    def as_dict(self) -> dict[str, Any]:
        """库行（``vw_skills`` 的列；``file`` 不入库）。"""

        return {
            "skill_id": self.skill_id,
            "title": self.title,
            "summary": self.summary,
            "when_to_use": json.dumps(list(self.when_to_use), ensure_ascii=False),
            "when_not": self.when_not,
            "steps": json.dumps([step.as_dict() for step in self.steps], ensure_ascii=False),
            "capabilities": json.dumps(list(self.capabilities), ensure_ascii=False),
            "verify": self.verify,
            "tags": json.dumps(list(self.tags), ensure_ascii=False),
            "scope": self.scope,
            "source": self.source,
            "version": int(self.version),
            "hash": self.hash,
            "status": self.status,
            "use_count": int(self.use_count),
            "last_used_at": float(self.last_used_at),
            "note": self.note,
            "created_at": float(self.created_at),
            "updated_at": float(self.updated_at),
            "schema_version": SCHEMA_VERSION,
        }

    def view_dict(self) -> dict[str, Any]:
        """给前端/接口的形状（列表已是列表，步骤是 {text, action}）。"""

        return {
            "skill_id": self.skill_id,
            "title": self.title,
            "summary": self.summary,
            "when_to_use": list(self.when_to_use),
            "when_not": self.when_not,
            "steps": [step.as_dict() for step in self.steps],
            "capabilities": list(self.capabilities),
            "verify": self.verify,
            "tags": list(self.tags),
            "scope": self.scope,
            "source": self.source,
            "source_label": SOURCE_LABELS.get(self.source, self.source),
            "version": int(self.version),
            "hash": self.hash,
            "status": self.status,
            "status_label": STATUS_LABELS.get(self.status, self.status),
            "use_count": int(self.use_count),
            "last_used_at": float(self.last_used_at),
            "note": self.note,
            "file": self.file,
            "builtin": self.builtin,
            "created_at": float(self.created_at),
            "updated_at": float(self.updated_at),
        }


def build(
    *,
    title: Any,
    when_to_use: Any = (),
    steps: Any,
    capabilities: Any = (),
    summary: Any = "",
    when_not: Any = "",
    verify: Any = "",
    tags: Any = (),
    scope: Any = "",
    source: str = SOURCE_AGENT,
    status: str = STATUS_CANDIDATE,
    note: Any = "",
    version: int = 1,
    use_count: int = 0,
    last_used_at: float = 0.0,
    file: Any = "",
    now: float = 0.0,
) -> Skill:
    """造一条 skill；没有标题或没有步骤 → 返回空 Skill（调用方按 ``skill_id`` 判）。"""

    name = _text(title)
    body = _steps(steps)
    if not name or not body:
        return Skill()
    triggers = _split_terms(when_to_use) or (name,)
    caps = _split_terms(capabilities)
    stamp = float(now or 0.0)
    return Skill(
        skill_id=identity_of(name, body),
        title=name,
        summary=_text(summary),
        when_to_use=triggers,
        when_not=_text(when_not),
        steps=body,
        capabilities=caps,
        verify=_text(verify),
        tags=_split_terms(tags),
        scope=_text(scope) or DEFAULT_SCOPE,
        source=_text(source) or SOURCE_AGENT,
        version=int(version or 1),
        hash=content_hash(name, body, caps),
        status=_text(status) or STATUS_CANDIDATE,
        use_count=int(use_count or 0),
        last_used_at=float(last_used_at or 0.0),
        note=_text(note),
        file=_text(file),
        created_at=stamp,
        updated_at=stamp,
    )


def from_row(row: Any) -> Skill | None:
    """库行 → Skill；读不动返回 None（旧行/坏 JSON 不该把整块提示词带崩）。"""

    if row is None:
        return None
    try:
        if isinstance(row, Mapping):
            data = dict(row)
        else:
            data = {key: row[key] for key in row.keys()}
    except Exception:
        return None
    if not data:
        return None
    try:
        title = _text(data.get("title"))
        steps = _steps(_json_list(data.get("steps")))
        if not title or not steps:
            return None
        caps = _split_terms(_json_list(data.get("capabilities")))
        return Skill(
            skill_id=_text(data.get("skill_id")) or identity_of(title, steps),
            title=title,
            summary=_text(data.get("summary")),
            when_to_use=_split_terms(_json_list(data.get("when_to_use"))) or (title,),
            when_not=_text(data.get("when_not")),
            steps=steps,
            capabilities=caps,
            verify=_text(data.get("verify")),
            tags=_split_terms(_json_list(data.get("tags"))),
            scope=_text(data.get("scope")) or DEFAULT_SCOPE,
            source=_text(data.get("source")) or SOURCE_AGENT,
            version=int(data.get("version") or 1),
            hash=_text(data.get("hash")),
            status=_text(data.get("status")) or STATUS_CANDIDATE,
            use_count=int(data.get("use_count") or 0),
            last_used_at=float(data.get("last_used_at") or 0.0),
            note=_text(data.get("note")),
            file=_text(data.get("file")),
            created_at=float(data.get("created_at") or 0.0),
            updated_at=float(data.get("updated_at") or 0.0),
        )
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 选择：when_not 否决 → 触发词命中长度 → 能力齐 → 用过多少次
# ---------------------------------------------------------------------------


def _veto(skill: Skill, situation: str) -> bool:
    """``when_not`` 里任何一个词出现在情境里 → 这条不能用。"""

    for piece in _split_terms(skill.when_not):
        if len(piece) >= MIN_TRIGGER_CHARS and piece in situation:
            return True
    return False


def match_length(skill: Skill, situation: Any) -> int:
    """命中长度（所有命中触发词的字数之和）；0 = 不命中，<0 不用（这里返回 0）。"""

    text = _text(situation)
    if len(text) < MIN_TRIGGER_CHARS or not skill.when_to_use:
        return 0
    if _veto(skill, text):
        return 0
    total = 0
    for trigger in skill.when_to_use:
        for piece in _split_terms(trigger):
            if len(piece) >= MIN_TRIGGER_CHARS and piece in text:
                total += len(piece)
    return total


def matches(skill: Skill, situation: Any) -> bool:
    """"这个情境该不该用这条"（只看正向 + 否决，不看能力）。"""

    return match_length(skill, situation) > 0


CAPABILITY_ALIASES: dict[str, tuple[str, ...]] = {
    # 能力名 ≠ 工具名：内置流程写的是「要一次搜索」，宿主里那件工具叫
    # `deepseek_web_search`（用户 m5221：内置两条一直显示"缺 web_search / agent_task"）。
    "web_search": ("web_search", "web_fetch", "search", "browse"),
    "agent_task": ("agent_task",),
    "astrbot_file_write_tool": ("astrbot_file_write_tool", "vw_write_artifact", "write_file", "file_write"),
    "astrbot_upload_file": ("astrbot_upload_file", "vw_send_artifact", "send_file", "send_artifact"),
    "vw_write_artifact": ("vw_write_artifact", "astrbot_file_write_tool"),
    "vw_send_artifact": ("vw_send_artifact", "astrbot_upload_file"),
}


def capability_present(capability: Any, available: Iterable[Any]) -> bool:
    """手上有没有这个能力：先按同名/词根认，再按别名认。

    认的规则（由窄到宽）：全名相同 → 名字尾段相同（`deepseek_web_search` 里的
    `web_search`）→ 别名命中同一段。**不用子串硬碰**，免得 `search` 把
    `research_writer` 之类也当上。
    """

    key = _text(capability)
    if not key:
        return True
    pool = {_text(item) for item in (available or ()) if _text(item)}
    if key in pool:
        return True
    for name in pool:
        segments = name.split("_")
        if name.endswith("_" + key) or key in segments:
            return True
    for alias in CAPABILITY_ALIASES.get(key, ()):
        for name in pool:
            if name == alias or alias in name.split("_"):
                return True
    return False


def missing_capabilities(skill: Skill, available: Iterable[Any]) -> tuple[str, ...]:
    """缺哪些能力（空 = 能执行）。**缺能力就不许假装能跑。**"""

    return tuple(
        cap for cap in skill.capabilities if not capability_present(cap, available)
    )


def usable(skill: Skill, *, available: Iterable[Any] = ()) -> bool:
    return skill.active and not missing_capabilities(skill, available)


def _rank_key(pair: tuple[Skill, int]) -> tuple[int, int, float, str]:
    skill, length = pair
    return (-length, -int(skill.use_count), -float(skill.updated_at), skill.title)


def candidates(
    skills: Iterable[Skill], situation: Any, available: Iterable[Any] = ()
) -> list[tuple[Skill, int]]:
    """按情境排好序的 (skill, 命中长度)；缺能力的不进候选。"""

    text = _text(situation)
    if not text:
        return []
    rows: list[tuple[Skill, int]] = []
    for skill in skills or ():
        if missing_capabilities(skill, available):
            continue
        length = match_length(skill, text)
        if length <= 0:
            continue
        rows.append((skill, length))
    rows.sort(key=_rank_key)
    return rows


def pick(
    skills: Iterable[Skill],
    situation: Any,
    available: Iterable[Any] = (),
    *,
    limit: int = MAX_CANDIDATES,
    idle_limit: int = IDLE_CANDIDATES,
) -> list[Skill]:
    """这一轮该把哪几条摆到她面前。

    * 有 situation：命中 + 能力齐的那些，最多 ``limit`` 条；
    * 空 situation（自主轮）：不挑，按 ``use_count`` 降序摆 ``idle_limit`` 条，
      好让她在没人说话的时候也记得自己会什么。
    """

    text = _text(situation)
    if not text:
        rows = [skill for skill in (skills or ()) if not missing_capabilities(skill, available)]
        rows.sort(key=lambda skill: (-int(skill.use_count), -float(skill.updated_at), skill.title))
        return rows[: max(0, int(idle_limit))]
    return [skill for skill, _ in candidates(skills, text, available)[: max(0, int(limit))]]


# ---------------------------------------------------------------------------
# 渲染：全部候选一行一条；只有第 1 名带步骤 + 做完检查
# ---------------------------------------------------------------------------


def _clip(value: Any, limit: int) -> str:
    text = _text(value)
    if limit <= 0 or len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def render_line(skill: Skill) -> str:
    """一行：``- 名字：一句话（什么时候用：…；什么时候不用：…）``。"""

    line = f"- {skill.title}"
    if skill.summary:
        line += f"：{_clip(skill.summary, 80)}"
    notes: list[str] = []
    if skill.when_to_use:
        notes.append("什么时候用：" + "、".join(skill.when_to_use[:3]))
    if skill.when_not:
        notes.append("什么时候不用：" + _clip(skill.when_not, 48))
    if notes:
        line += "（" + "；".join(notes) + "）"
    return line


def render_steps(skill: Skill) -> str:
    """第 1 名才带：``1. … / 2. … / 做完检查：…``。"""

    lines = [
        f"{index}. {step.text}" + (f"（{step.action}）" if step.action else "")
        for index, step in enumerate(skill.steps, 1)
    ]
    if not lines:
        return ""
    if skill.verify:
        lines.append("做完检查：" + skill.verify)
    return "\n".join(lines)


def prompt_block(
    picked: Iterable[Skill],
    *,
    available: Iterable[Any] = (),
    header: str = HEADER,
    with_steps: bool = True,
) -> str:
    """候选块。总字数 ≤ :data:`MAX_BLOCK_CHARS`，超了从末尾整条丢。

    ``with_steps=False``（空情境的"我会什么"清单）只出「名字 + 一句话」，不展开步骤。
    """

    skills = [skill for skill in (picked or ()) if skill and skill.title]
    if not skills:
        return ""
    budget = MAX_BLOCK_CHARS - len(header) - 1
    lines: list[str] = []
    for skill in skills:
        line = render_line(skill)
        if budget - (len(line) + 1) < 0:
            break
        lines.append(line)
        budget -= len(line) + 1
    if not lines:
        return ""
    first = skills[0]
    if with_steps and not missing_capabilities(first, available):
        for line in render_steps(first).split("\n"):
            if not line:
                continue
            if budget - (len(line) + 1) < 0:
                break
            lines.append(line)
            budget -= len(line) + 1
    return header + "\n" + "\n".join(lines)


def pick_learned(
    skills: Iterable[Skill],
    *,
    situation: Any = "",
    available: Iterable[Any] = (),
    limit: int = 5,
) -> list[Skill]:
    """选出实操验证过的「同类泛化能力」（source=agent/derived、可用且能力齐全）。"""

    usable_rows = [
        skill
        for skill in (skills or ())
        if skill
        and skill.active
        and skill.source in (SOURCE_AGENT, SOURCE_DERIVED)
        and not missing_capabilities(skill, available)
    ]
    if not usable_rows:
        return []
    text = _text(situation)
    scored: list[tuple[int, int, float, Skill]] = []
    for skill in usable_rows:
        mlen = match_length(skill, text) if text else 0
        scored.append((-mlen, -int(skill.use_count), -float(skill.updated_at), skill))
    scored.sort(key=lambda item: (item[0], item[1], item[2], item[3].title))
    return [item[3] for item in scored[: max(1, int(limit or 5))]]


def learned_capability_block(
    skills: Iterable[Skill],
    *,
    situation: Any = "",
    available: Iterable[Any] = (),
    max_chars: int = 700,
) -> str:
    """渲染她已经跑通并沉淀下来的「同类能力清单」，让她在陌生话题里也认得自己能办。"""

    picked = pick_learned(skills, situation=situation, available=available, limit=5)
    if not picked:
        return ""
    budget = max(120, int(max_chars or 700)) - len(LEARNED_HEADER) - 1
    lines: list[str] = []
    for skill in picked:
        line = f"- {skill.title}"
        if skill.summary:
            line += f"：{_clip(skill.summary, 110)}"
        if skill.note:
            line += f"（{_clip(skill.note, 64)}）"
        if budget - (len(line) + 1) < 0:
            break
        lines.append(line)
        budget -= len(line) + 1
    if not lines:
        return ""
    text = _text(situation)
    first = picked[0]
    if text and match_length(first, text) > 0:
        for line in render_steps(first).split("\n"):
            if not line:
                continue
            if budget - (len(line) + 1) < 0:
                break
            lines.append(line)
            budget -= len(line) + 1
    return LEARNED_HEADER + "\n" + "\n".join(lines)


def render(skill: Skill, *, include_steps: bool = True) -> str:
    """一条 skill 的完整渲染（详情页/测试用；提示词走 :func:`prompt_block`）。"""

    text = render_line(skill)
    if include_steps:
        steps = render_steps(skill)
        if steps:
            text += "\n" + steps
    return text


# ---------------------------------------------------------------------------
# 生命周期
# ---------------------------------------------------------------------------


def promote(skill: Skill, *, now: float = 0.0) -> Skill:
    if skill.status == STATUS_REVOKED:
        return skill
    stamp = float(now or skill.updated_at or 0.0)
    return Skill(
        **{
            **skill.__dict__,
            "status": STATUS_ACTIVE,
            "version": skill.version + 1,
            "updated_at": stamp,
        }
    )


def revoke(skill: Skill, *, note: str = "", now: float = 0.0) -> Skill:
    stamp = float(now or skill.updated_at or 0.0)
    return Skill(
        **{
            **skill.__dict__,
            "status": STATUS_REVOKED,
            "note": _text(note) or skill.note,
            "version": skill.version + 1,
            "updated_at": stamp,
        }
    )


#: 内置 skill：稳定的方法，随插件发布，**不允许被派生版本覆盖**。
#:
#: 每条都必须有 summary（≤40字） / when_not / verify / 3~5 条 steps（每步对齐真实动作或工具 id），
#: 因为这些字段都会直接进提示词并接受工具能力检查。
BUILTIN_SKILLS: tuple[dict[str, Any], ...] = (
    {
        "title": "查清一件事再回答",
        "summary": "拿不准的事先查，用自己话讲；没查到就直说。",
        "when_to_use": ("查一下", "搜一下", "最新消息", "查清楚"),
        "when_not": "日常闲聊、情绪陪伴、已经确定答案的小事——这种时候去搜反而生分。",
        "steps": (
            {"text": "先提炼清楚要核实的关键词（人名/时间/方面）", "action": ""},
            {"text": "用搜索工具检索一手资料", "action": "web_search"},
            {"text": "对照来源用自己口吻讲清，查不到就直说没查到", "action": ""},
        ),
        "capabilities": ("web_search",),
        "verify": "提到的数字、日期或出处均可在搜索回执里找到依据。",
        "tags": ("搜索", "核实"),
        "scope": "info",
        "note": "通用信息检索与事实核实方法",
    },
    {
        "title": "缺关键信息先问一句",
        "summary": "缺关键信息就问最核心那一句，别自己瞎编前提。",
        "when_to_use": ("不太确定", "没说明白", "要哪种", "选哪个"),
        "when_not": "对方在倾诉情绪、闲聊调侃或参数已经齐全——直接回应，别盘问。",
        "steps": (
            {"text": "先确认手头是不是真缺决定方案的关键条件", "action": ""},
            {"text": "只问最核心的那个选择或参数，一句话问清", "action": ""},
            {"text": "拿到明确答复后再动手执行", "action": ""},
        ),
        "capabilities": (),
        "verify": "只追问一次最关键的问题，不重复发散询问。",
        "tags": ("澄清",),
        "scope": "talk",
        "note": "关键前提澄清方法",
    },
    {
        "title": "派 Agent 动手并当好甲方",
        "summary": "要动手的活交给执行器，看回执追派或组合收尾。",
        "when_to_use": ("整理一份", "生成一份", "写一份", "写个脚本", "查并整理"),
        "when_not": "一句话就能说清的闲聊问答，不必大动干戈开任务。",
        "steps": (
            {"text": "先说清目标与期望成品，调执行器动手去做", "action": "agent_task"},
            {"text": "拿到回执先当甲方审阅成果质量，不足时按 parent_task_id 追派", "action": "agent_task"},
            {"text": "验收满意后按需组合收尾：记重点结论或私聊发给主人", "action": "save_note"},
        ),
        "capabilities": ("agent_task",),
        "verify": "任务状态 succeeded，且交付前审阅过真实工具回执，不编造不存在的文件。",
        "tags": ("执行器", "审阅"),
        "scope": "work",
        "note": "多轮 Agent 甲方协作方法",
    },
    {
        "title": "交出去之前先验成品",
        "summary": "发文件前先核对字节、回执和正文，别交半成品。",
        "when_to_use": ("发文件", "交给我", "传给我", "发出来"),
        "when_not": "随口发一句文字或普通表情包，不需要文件验收。",
        "steps": (
            {"text": "核对任务回执里的产物文件名、字节数与完成状态", "action": ""},
            {"text": "确认核心要点完整无占位符（TODO/空段落）", "action": ""},
            {"text": "调用发文件动作/工具将确认可用的产物发出", "action": "astrbot_upload_file"},
        ),
        "capabilities": ("astrbot_file_write_tool", "astrbot_upload_file"),
        "verify": "发送回执成功且文件名与最新产出版本完全对应。",
        "tags": ("验收", "交付"),
        "scope": "work",
        "note": "产物交付前自检方法",
    },
    {
        "title": "出问题先看回执再换路子",
        "summary": "先读真实报错原因再换方案，不拿错参数死磕。",
        "when_to_use": ("失败了", "没做成", "报错", "卡住了"),
        "when_not": "别人只是抱怨心情不好，先接情绪不用急着排错。",
        "steps": (
            {"text": "先读取工具或动作回执里的真实报错细节", "action": ""},
            {"text": "分清是缺权限/没开工具、缺资料还是参数格式错", "action": ""},
            {"text": "换一种可行做法或如实向对方说明卡点在哪", "action": ""},
        ),
        "capabilities": (),
        "verify": "能说出明确具体的卡点原因，而不是空泛说「出错了」。",
        "tags": ("诊断",),
        "scope": "work",
        "note": "故障排查与止损方法",
    },
    {
        "title": "请示主人后写或改插件",
        "summary": "想添或改长期插件能力时，先私聊问主人再进工坊。",
        "when_to_use": ("做个插件", "写个插件", "改一下插件", "加个工具", "以后都能"),
        "when_not": "一次性查资料或写文档用普通任务就行，不需要专门开发插件。",
        "steps": (
            {"text": "先用 send_to 私聊主人说明想做什么/改什么功能，得到同意再动手", "action": "send_to"},
            {"text": "若是修改已有工坊插件，先读清已有源码与结构", "action": "vw_plugin_read"},
            {"text": "调 vw_plugin_draft 写骨架或逐文件修改并通过校验", "action": "vw_plugin_draft"},
        ),
        "capabilities": ("vw_plugin_draft",),
        "verify": "动手前已有主人同意记录，且草稿 main.py 与 metadata.yaml 校验通过。",
        "tags": ("插件", "工坊"),
        "scope": "build",
        "note": "插件工坊：先请示再开发/改造",
    },
    {
        "title": "装上插件并当场试跑验收",
        "summary": "装好插件后立刻真调一次工具验收，再汇报主人。",
        "when_to_use": ("装上插件", "装好试试", "启用插件"),
        "when_not": "草稿校验没通过或主人未批准自动安装时，绝不强行安装。",
        "steps": (
            {"text": "确认主人允许安装且草稿校验已通过", "action": ""},
            {"text": "调用 vw_plugin_install 装入宿主并挂载成世界动作", "action": "vw_plugin_install"},
            {"text": "立刻真试一次新工具证明可用，再向主人回报结果", "action": ""},
        ),
        "capabilities": ("vw_plugin_install",),
        "verify": "安装与实测调用回执均为 ok，新动作与工具可正常响应。",
        "tags": ("插件", "验收"),
        "scope": "build",
        "note": "插件工坊：安装与上线验收",
    },
    {
        "title": "给世界加新场景或新动作",
        "summary": "想扩充世界地图或新动作，先看现有再备份改并实走。",
        "when_to_use": ("加个场景", "加个地方", "新场景", "加个动作", "改世界", "新地区"),
        "when_not": "只是在当前房间逛逛或正常聊天，不必改动世界结构。",
        "steps": (
            {"text": "改动敏感或较大时先征询主人意见，再用 vw_world_inspect 看清现有 id", "action": "vw_world_inspect"},
            {"text": "调用 vw_world_edit 添或改场景/连线/动作（自动备份并热加载）", "action": "vw_world_edit"},
            {"text": "新场景建好后顺路走过去看一眼验收可达性", "action": "walk_to"},
        ),
        "capabilities": ("vw_world_edit",),
        "verify": "世界编辑器/配置备份已生成，热加载无警告，且新场景连通可达。",
        "tags": ("世界", "扩展"),
        "scope": "world",
        "note": "Solis 世界地图与自定义动作扩展流程",
    },
    {
        "title": "把跑通的做法与结论留下来",
        "summary": "事实与方法分开保存，复用前先核实经验是否适用。",
        "when_to_use": ("记下来", "学会了", "以后这样", "总结规律"),
        "when_not": "还没做成验证、或无意义闲聊，不要往知识笔记和技能里硬塞。",
        "steps": (
            {"text": "先核对刚才任务与工具回执里的真实经历依据", "action": "vw_experience_lookup"},
            {"text": "有长期价值的事实或参数用 save_note 记成笔记", "action": "save_note"},
            {"text": "复用前核实已审方法的适用条件，不从一次成功推断通用能力", "action": "vw_experience_lookup"},
        ),
        "capabilities": ("agent_task",),
        "verify": "笔记不编造未核实数字；新技能不绑死单个主题词且步骤对齐工具。",
        "tags": ("沉淀", "复用"),
        "scope": "meta",
        "note": "经验记笔记与技能泛化方法",
    },
    {
        "title": "读书与知识库要点提炼",
        "summary": "读书先翻知识库原文提炼心得；库空时私聊请主人放书。",
        "when_to_use": ("看书", "读书", "知识库", "翻翻书", "查书里"),
        "when_not": "纯闲聊放松、并不打算检索或学习知识库内容时不必强行翻书。",
        "steps": (
            {"text": "先调用 read_knowledge 按主题检索 AstrBot 原生知识库原文", "action": "read_knowledge"},
            {"text": "严格对照检出的原文段落摘录与反思，绝不编造书名", "action": "save_note"},
            {"text": "若知识库为空或搜不到内容，主动 send_to 私聊主人请帮忙放点书", "action": "send_to"},
        ),
        "capabilities": (),
        "verify": "要么引用了真实知识库片段并存成心得，要么已诚实私聊请主人补书。",
        "tags": ("读书", "知识库"),
        "scope": "info",
        "note": "阅读知识库与空库求补书方法",
    },
    {
        "title": "查资料并写一份可交付文档",
        "summary": "检索核实资料再写成结构化文档，自检无误后发出。",
        "when_to_use": ("攻略", "调研报告", "对比表", "学习笔记", "清单指南"),
        "when_not": "只需两句口头解释的问题，不用专门写文档。",
        "steps": (
            {"text": "先搜集并交叉核实关键事实与参数，避免主观臆测", "action": "web_search"},
            {"text": "整理为结构清晰、可直接阅读的文档写进任务产物目录", "action": "astrbot_file_write_tool"},
            {"text": "确认内容完整无占位后发给对方或私聊主人分享", "action": "astrbot_upload_file"},
        ),
        "capabilities": ("web_search", "astrbot_file_write_tool"),
        "verify": "文档结构完整无 TODO，关键数据来自真实检索且已成功产出或发送。",
        "tags": ("文档", "调研"),
        "scope": "work",
        "note": "通用调研整理写文档交付流程",
    },
    {
        "title": "翻聊天留档与复盘过往经历",
        "summary": "回顾聊过什么或最近干了啥，先翻真实记录再回答。",
        "when_to_use": ("之前说过", "上次聊", "聊天记录", "最近干了啥", "翻记录"),
        "when_not": "要回顾的话就在眼皮底下的最近几句里，直接看当前对话即可。",
        "steps": (
            {"text": "按关键词或时间翻查真实聊天留档记录", "action": "vw_history_lookup"},
            {"text": "需要对照做过的事时再翻每日经历账确认细节", "action": "vw_experience_lookup"},
            {"text": "只按查到的记录转述，查不到范围如实说没找到", "action": ""},
        ),
        "capabilities": ("vw_history_lookup",),
        "verify": "引用的原话或事件都在查询回执里存在，未靠印象猜细节。",
        "tags": ("记录", "复盘"),
        "scope": "info",
        "note": "历史留档与日常经历真实回溯方法",
    },
    {
        "title": "盘点自己会什么与能力边界",
        "summary": "被问能做什么或闲暇自省时，盘点真能力并诚实说明边界。",
        "when_to_use": ("你会什么", "你能干什么", "能做哪些", "行不行", "盘点技能"),
        "when_not": "已经明确在干某一件事的半路上，不必突然打断停下来盘点清单。",
        "steps": (
            {"text": "先用 reflect_skills 汇总已学会的泛化技能、内置能力与宿主 Skill", "action": "reflect_skills"},
            {"text": "对具体的某个动作或工具拿不准时用 inspect_capability 查清门槛", "action": "inspect_capability"},
            {"text": "把同类型能办到的活和真实短板边界清晰坦诚地告诉对方", "action": ""},
        ),
        "capabilities": (),
        "verify": "说清了跑通过的整类能力与依赖门槛，没答应目前未开通的权限。",
        "tags": ("自省", "边界"),
        "scope": "meta",
        "note": "全局能力自省与边界告知方法",
    },
    {
        "title": "开发与挂载 Solis 扩展插件",
        "summary": "按 Solis v2 扩展标准编写 WorldExtension 插件草稿并校验安装。",
        "when_to_use": ("Solis扩展", "开发扩展", "写扩展", "WorldExtension", "扩展插件", "加个扩展"),
        "when_not": "只是给世界加一个普通场景、路径或静态动作时，优先用 vw_world_edit 直接改世界配置，不必写扩展插件。",
        "steps": (
            {"text": "先读取内置官方开发规范技能 solis-extension-dev（WorldExtension、solis_ext 总线与锁安全红线）", "action": "vw_official_skill_manage"},
            {"text": "查看已有插件草稿避免重复造轮子", "action": "vw_plugin_read"},
            {"text": "按规范编写 Star + WorldExtension 的 main.py 与 metadata.yaml 并校验保存草稿", "action": "vw_plugin_draft"},
            {"text": "若已开启自装开关则装入宿主生效，否则请主人在 WebUI 插件草稿页审阅安装", "action": "vw_plugin_install"},
        ),
        "capabilities": ("vw_plugin_draft",),
        "verify": "草稿通过语法与规范校验，包含 WorldExtension 注册与 terminate 注销逻辑、遵守锁安全规范，并已保存草稿或成功加载。",
        "tags": ("扩展", "插件"),
        "scope": "work",
        "note": "Solis v2 扩展插件标准开发与挂载流程",
    },
)


# ---------------------------------------------------------------------------
# 文件层：skills/*.md（内置以文件为准，改了文件就改了注入）
# ---------------------------------------------------------------------------

FILE_SUFFIX = ".md"

#: 「## 小节名」→ 字段名。用户改文件时按这套小标题走，顺序随便。
SECTION_KEYS = {
    "什么时候用": "when_to_use",
    "触发": "when_to_use",
    "需要的能力": "capabilities",
    "能力": "capabilities",
    "一句话": "summary",
    "什么时候不用": "when_not",
    "步骤": "steps",
    "做完检查": "verify",
    "验收": "verify",
    "标签": "tags",
    "范围": "scope",
}

LIST_FIELDS = ("when_to_use", "capabilities", "steps", "tags")

SKILL_FILE_HEADER = "<!-- 这一条是内置流程，可以直接改；改坏了点「恢复内置」会还原成默认。 -->"

#: 步骤行的「文字 → 动作」分隔符；没有就不写。
STEP_ACTION_SEP = " → "


def skill_file_text(item: Mapping[str, Any]) -> str:
    """把一条 skill 写成给人看、也给人改的 Markdown。

    步骤写成 ``1. 做什么 → 动作id``：右边是给机器对的，左边是给人看的。
    """

    lines = ["# " + _text(item.get("title")), "", SKILL_FILE_HEADER]

    def block(name: str, key: str, *, numbered: bool = False) -> None:
        values = item.get(key) or ()
        if isinstance(values, str):
            values = (values,) if values.strip() else ()
        usable = [_text(value) for value in values if _text(value)]
        if not usable:
            return
        lines.extend(["", "## " + name])
        for index, value in enumerate(usable, 1):
            lines.append(f"{index}. {value}" if numbered else "- " + value)

    block("什么时候用", "when_to_use")
    block("需要的能力", "capabilities")
    summary = _text(item.get("summary"))
    if summary:
        lines.extend(["", "## 一句话", summary])
    when_not = _text(item.get("when_not"))
    if when_not:
        lines.extend(["", "## 什么时候不用", when_not])
    steps = _steps(item.get("steps"))
    if steps:
        lines.extend(["", "## 步骤"])
        for index, step in enumerate(steps, 1):
            body = step.text + (STEP_ACTION_SEP + step.action if step.action else "")
            lines.append(f"{index}. {body}")
    verify = _text(item.get("verify"))
    if verify:
        lines.extend(["", "## 做完检查", verify])
    block("标签", "tags")
    scope = _text(item.get("scope"))
    if scope:
        lines.extend(["", "## 范围", scope])
    return chr(10).join(lines).rstrip() + chr(10)


def _unbullet(value: str) -> str:
    text = value.strip()
    if text.startswith("- "):
        return text[2:].strip()
    head, _, rest = text.partition(". ")
    if head.isdigit() and rest:
        return rest.strip()
    return text


def parse_skill_file(text: str) -> dict[str, Any] | None:
    """读回一份 skill；没有标题或没有步骤就当无效（返回 None）。"""

    title = ""
    current = ""
    buckets: dict[str, list[str]] = {}
    body = str(text or "").replace(chr(13) + chr(10), chr(10)).replace(chr(13), chr(10))
    for raw in body.split(chr(10)):
        line = raw.strip()
        if not line or line.startswith("<!--"):
            continue
        if line.startswith("## "):
            current = SECTION_KEYS.get(line[3:].strip(), "")
            if current:
                buckets.setdefault(current, [])
            continue
        if line.startswith("# ") and not title:
            title = line[2:].strip()
            continue
        if not current:
            continue
        value = _unbullet(line)
        if value:
            buckets.setdefault(current, []).append(value)
    if not title:
        return None
    item: dict[str, Any] = {"title": title}
    for key, values in buckets.items():
        if key == "steps":
            parsed: list[Step] = []
            for value in values:
                head, sep, action = value.partition(STEP_ACTION_SEP)
                parsed.append(Step(text=head.strip(), action=action.strip() if sep else ""))
            item["steps"] = tuple(parsed)
        elif key in LIST_FIELDS:
            item[key] = tuple(values)
        else:
            item[key] = " ".join(values).strip()
    if not item.get("steps"):
        return None
    return item


def default_skill_files() -> tuple[tuple[str, str], ...]:
    """默认的几份文件（文件名固定，方便「恢复内置」按名字写回）。"""

    return tuple(
        (f"skill_{index:02d}{FILE_SUFFIX}", skill_file_text(item))
        for index, item in enumerate(BUILTIN_SKILLS, 1)
    )


def builtin_skills(*, now: float = 0.0) -> list[Skill]:
    """内置 skill 列表（source=official、status=active、不可被覆盖）。"""

    rows: list[Skill] = []
    for item in BUILTIN_SKILLS:
        skill = build(
            title=item.get("title"),
            when_to_use=item.get("when_to_use"),
            steps=item.get("steps"),
            capabilities=item.get("capabilities"),
            summary=item.get("summary", ""),
            when_not=item.get("when_not", ""),
            verify=item.get("verify", ""),
            tags=item.get("tags", ()),
            scope=item.get("scope", ""),
            source=SOURCE_OFFICIAL,
            status=STATUS_ACTIVE,
            note=item.get("note", ""),
            file=item.get("file", ""),
            now=now,
        )
        if skill.skill_id:
            rows.append(skill)
    return rows
