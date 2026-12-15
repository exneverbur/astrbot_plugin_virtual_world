"""日程编辑、时间解析及即时动作。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any
from ..json_actions import MAX_SAY_LINES_HARD, PlannedAction, extract_json_object
from ..models import ActionDef, NodeDef
from ..state import WorldState
from ._base import (
    FAILURE_HINT,
    TickOutcome,
    _RELATIVE_WHEN,
    _clip_text,
    _duration_number,
    _spoken_hour,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def schedule_text(self: ActionAgentSubsystem) -> str:
    """把所有日程渲染成一行行给模型看的文本。"""

    items = list(getattr(self.schedules, "schedules", None) or [])
    if not items:
        return "（现在没有任何日程）"
    lines = []
    for item in items:
        chain = " → ".join(step.type for step in (item.action_chain or []) if step.type)
        days = "/".join(item.days or [])
        who = "她自己加的" if str(getattr(item, "created_by", "") or "") == "bot" else "用户配的"
        state = "启用" if item.enabled else "停用"
        when = f"{item.date} " if (item.once and item.date) else ""
        line = (
            f"- {item.id}｜{when}{item.time}｜{days}｜{chain or '（空）'}｜{state}｜{who}"
            + ("｜只做这一次" if item.once else "")
            + ("｜到点自动先走过去" if item.auto_travel else "")
        )
        landed = [
            str(value) for value in (getattr(item, "sessions", None) or []) if str(value)
        ]
        if landed:
            line += "｜落点：" + "、".join(
                self.session_label(value) if ":" in value else f"会话组 {value}"
                for value in landed
            )
        else:
            line += "｜落点：每个会话各自跑"
        note = " ".join(str(getattr(item, "note", "") or "").split())
        if note:
            line += f"｜当初为什么排：{note}"
        lines.append(line)
    return "\n".join(lines)


async def _record_schedule_edit(
    self: ActionAgentSubsystem,
    *,
    op: str,
    ok: bool,
    note: str,
    session_id: str = "",
    item: dict[str, Any] | None = None,
) -> None:
    """日程增删的**权威落库**（E1 第 ⑤ 件）。

    以前只有 ``schedule_fire``（到点跑过）会落库，而增删改只写
    ``data/schedules.json``：日程被谁加、什么时候加的、加的是什么，账里查不到。
    这里补上这一笔。

    事件类型复用既有的 ``schedule_edit``（它已经有图标与时间线渲染，
    ``core/timeline.py`` 读的就是 ``op`` / ``ok`` / ``note``），**只多一个
    ``source`` 键**标明这笔是从哪条路进来的：
    ``"api"`` = 直接调 :meth:`schedule_add` / :meth:`schedule_remove` 的调用方
    （例如 ``main.py`` 的 ``vw_schedule_add`` / ``vw_schedule_remove`` 工具）。

    动作路径（:meth:`_run_schedule_action`）自己已经发一条 ``schedule_edit``
    并带回显，所以它传 ``record=False`` —— 一条日程操作**只留一行**，
    不制造第二个「今天发生了什么」的写点。

    ``session_id`` 可能为空（``main.py`` 的工具拿不到会话）：那样这行不进任何
    会话的裁剪范围。日程操作一天没几次，不构成容量问题。
    """

    detail: dict[str, Any] = {
        "op": str(op),
        "ok": bool(ok),
        "note": _clip_text(note, 200),
        "source": "api",
    }
    if item:
        detail["schedule_id"] = str(item.get("id") or "")
        detail["time"] = str(item.get("time") or "")
        detail["days"] = list(item.get("days") or [])
        detail["once"] = bool(item.get("once"))
        detail["date"] = str(item.get("date") or "")
        detail["actions"] = [
            str(step.get("type") or "")
            for step in item.get("action_chain") or []
            if isinstance(step, dict)
        ]
        detail["sessions"] = list(item.get("sessions") or [])
    try:
        await self.db.call(
            "add_event",
            session_id=str(session_id or ""),
            persona_id="",
            world_time=0,
            event_type="schedule_edit",
            detail=detail,
        )
    except Exception as exc:  # 落库失败不许影响日程本身
        try:
            self._log("debug", f"[virtual_world] 日程事件没写进库：{exc}")
        except Exception:
            pass


async def schedule_add(
    self: ActionAgentSubsystem, payload: dict[str, Any], *, session_id: str = "", record: bool = True
) -> tuple[bool, str]:
    """加一条她自己安排的日程（校验时间、星期、动作链）。

    ``record=False`` 只给动作路径用（它自己发事件，见
    :meth:`_record_schedule_edit`）；其余调用方一律保持默认，
    这样不管成没成，账里都留得下这一笔。
    """

    ok, note, added = await self._schedule_add_inner(payload, session_id=session_id)
    if record:
        await self._record_schedule_edit(
            op="add", ok=ok, note=note, session_id=session_id, item=added
        )
    return ok, note


async def _schedule_add_inner(
    self: ActionAgentSubsystem, payload: dict[str, Any], *, session_id: str = ""
) -> tuple[bool, str, dict[str, Any] | None]:
    """``schedule_add`` 的本体：第三个返回值是**加进去的那条**（没加成是 ``None``）。"""

    raw = self.store.raw_schedules()
    items = list(raw.get("schedules") or [])
    time_text = " ".join(str(payload.get("time") or "").split())
    # 常见写法都收："7:05" / "07:5" / "7:5" 统一成 HH:MM
    if not re.match(r"^\d{1,2}:\d{1,2}$", time_text):
        return False, f"时间「{time_text or '（空）'}」看不懂，要写成 HH:MM", None
    hour, minute = (int(part) for part in time_text.split(":"))
    if hour > 23 or minute > 59:
        return False, f"时间「{time_text}」不对", None
    time_text = f"{hour:02d}:{minute:02d}"

    days = [
        str(day)
        for day in (payload.get("days") or [])
        if str(day) in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    ]
    if not days:
        days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

    chain: list[dict[str, Any]] = []
    for step in payload.get("action_chain") or []:
        if not isinstance(step, dict):
            continue
        action_id = str(step.get("type") or step.get("action") or "").strip()
        definition = self.world.action_map().get(action_id)
        if definition is None or not definition.enabled:
            return False, f"动作「{action_id or '（空）'}」不存在或已停用，这条日程没加成", None
        if action_id in self.SCHEDULE_ACTION_IDS:
            # 日程里再去排日程是个死循环，只会到点报错
            return False, "日程里不能再排日程，换个到点要做的动作", None
        item: dict[str, Any] = {"type": action_id}
        for key in ("target_node", "target", "content", "duration", "messages", "params"):
            if step.get(key):
                item[key] = step[key]
        chain.append(item)
    if not chain:
        return False, "日程里至少要有一个动作", None
    if len(chain) > max(1, int(self.world.limits.max_action_chain_depth) + 2):
        return False, "日程里的动作太多了，拆成两条吧", None

    schedule_id = str(payload.get("id") or "").strip()
    if not schedule_id:
        schedule_id = f"bot_{int(self._now())}"
    if any(str(item.get("id")) == schedule_id for item in items):
        return False, f"已经有一条叫「{schedule_id}」的日程了", None

    # 一次性日程：只在那一天跑一遍，跑完就删。日期写不出来就退化成「每天」，
    # 免得模型给个看不懂的日期之后这条日程永远不会到点。
    once = bool(payload.get("once"))
    date_text = str(payload.get("date") or "").strip()
    if once and date_text:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_text):
            once, date_text = False, ""
        else:
            try:
                datetime.strptime(date_text, "%Y-%m-%d")
            except ValueError:
                once, date_text = False, ""
    note = " ".join(str(payload.get("note") or "").split())[:120]
    # 落点：她可能写的是会话名 / 群号 / 备注，也可能直接写会话组 id
    landed = self.resolve_session_refs(payload.get("sessions"), session_id=session_id)

    items.append(
        {
            "id": schedule_id,
            "enabled": True,
            "time": time_text,
            "days": days,
            "action_chain": chain,
            "once": once,
            "date": date_text if once else "",
            "note": note,
            "auto_travel": bool(payload.get("auto_travel", True)),
            "conditions": dict(payload.get("conditions") or {}),
            "sessions": landed,
            "priority": 5,
            "created_by": "bot",
        }
    )
    self.store.save_schedules(
        {**raw, "schedules": items}, reason="她给自己加了日程"
    )
    self.reload_config()
    names = " → ".join(
        (self.world.action_map().get(step["type"]).name or step["type"])
        if self.world.action_map().get(step["type"])
        else step["type"]
        for step in chain
    )
    when = f"{date_text} {time_text}（只做这一次）" if once else f"{time_text} 的日程"
    return True, f"{when}加好了：{names}", items[-1]


def _drop_schedule(self: ActionAgentSubsystem, schedule_id: str) -> bool:
    """按 id 摘掉一条日程（一次性日程跑完就用这个收尾）。"""

    raw = self.store.raw_schedules()
    items = list(raw.get("schedules") or [])
    kept = [item for item in items if str(item.get("id")) != str(schedule_id)]
    if len(kept) == len(items):
        return False
    self.store.save_schedules({**raw, "schedules": kept}, reason="日程跑完了回收")
    self.reload_config()
    return True


def _prune_once_schedules(self: ActionAgentSubsystem, day_key: str) -> None:
    """日期已经过去的一次性日程留着没用，顺手清掉（每天只扫一次）。"""

    if day_key == self._once_pruned_day:
        return
    self._once_pruned_day = day_key
    raw = self.store.raw_schedules()
    items = list(raw.get("schedules") or [])
    kept = [
        item
        for item in items
        if not (
            item.get("once")
            and str(item.get("date") or "")
            and str(item.get("date")) < day_key
        )
    ]
    if len(kept) == len(items):
        return
    self.store.save_schedules(
        {**raw, "schedules": kept}, reason="清理过期的一次性日程"
    )
    self.reload_config()


async def schedule_remove(
    self: ActionAgentSubsystem,
    selector: dict[str, Any],
    *,
    session_id: str = "",
    record: bool = True,
) -> tuple[bool, str]:
    """删掉她自己加的一条日程（用户配的动不了）。

    ``record`` / ``session_id`` 的语义同 :meth:`schedule_add`。
    """

    ok, note, removed = await self._schedule_remove_inner(selector)
    if record:
        await self._record_schedule_edit(
            op="remove", ok=ok, note=note, session_id=session_id, item=removed
        )
    return ok, note


async def _schedule_remove_inner(
    self: ActionAgentSubsystem, selector: dict[str, Any]
) -> tuple[bool, str, dict[str, Any] | None]:
    """``schedule_remove`` 的本体：第三个返回值是**被删掉的那条**（没删成是 ``None``）。"""

    raw = self.store.raw_schedules()
    items = list(raw.get("schedules") or [])
    target_id = str(selector.get("id") or "").strip()
    time_text = str(selector.get("time") or "").strip()
    keyword = str(selector.get("keyword") or "").strip()
    matched = None
    for item in items:
        if target_id and str(item.get("id")) == target_id:
            matched = item
            break
        if time_text and str(item.get("time")) == time_text:
            matched = item
            break
        if keyword:
            blob = " ".join(
                [str(item.get("id") or ""), str(item.get("time") or "")]
                + [str(step.get("type") or "") for step in item.get("action_chain") or []]
            )
            if keyword in blob:
                matched = item
                break
    if matched is None:
        return False, "没找到那条日程", None
    if str(matched.get("created_by") or "") != "bot":
        return False, "那条是用户自己配的日程，我删不了", None
    items = [item for item in items if item is not matched]
    self.store.save_schedules(
        {**raw, "schedules": items}, reason="她自己删了一条日程"
    )
    self.reload_config()
    return True, f"删掉了 {matched.get('time')} 那条日程", matched


async def _run_schedule_action(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    outcome: TickOutcome,
    definition: ActionDef,
    action: PlannedAction,
) -> None:
    """日程三件套。

    「提醒类」日程直接在代码里拼好（模型只要给时间 + 到时候说什么），
    复杂的（到点做一串动作）才交给辅助模型解析——那条路会改写她的原话，
    一条单纯的提醒没必要绕一圈。
    """

    op = {
        "schedule_list": "list",
        "schedule_add": "add",
        "schedule_remove": "remove",
    }.get(definition.id, "list")
    intent = (action.intent or action.content or "").strip()
    payload: dict[str, Any] = {}
    if op in ("add", "remove"):
        if not intent:
            await self._log_event(
                state,
                "schedule_edit",
                {"op": op, "ok": False, "note": "没有说清要做什么"},
                outcome=self._echo_into(outcome, state),
            )
            outcome.notes.append("日程动作没有给出意图，已跳过")
            return
        payload = None
        if op == "add":
            payload = self._schedule_from_action(action, intent)
        if payload is None:
            payload = await self._parse_schedule_intent(state, op, intent)

    if op == "list":
        ok, note = True, self.schedule_text()
    elif op == "add":
        # record=False：这一趟下面自己就发一条 schedule_edit（带回显），
        # 别再让内层重复落一行（见 _record_schedule_edit）
        ok, note = await self.schedule_add(
            payload, session_id=state.session_id, record=False
        )
    else:
        ok, note = await self.schedule_remove(
            payload, session_id=state.session_id, record=False
        )

    if op == "add" and ok:
        # 「等会儿」的完成判定只认动作侧（core/engine.py 的
        # _commitment_action_evidence）：真正建成了日程才留下这条记录。
        try:
            setattr(action, "_commitment_created", {"note": note, "raw": payload})
        except (AttributeError, TypeError):
            pass

    await self._log_event(
        state,
        "schedule_edit",
        {"op": op, "ok": bool(ok), "note": note, "raw": payload},
        outcome=self._echo_into(outcome, state),
    )
    outcome.notes.append(f"日程 {op}：{note}")
    hint = (
        "用一句自然的话说说你刚安排的这件事（或者刚刚看到的日程），别念清单。"
        if ok
        else FAILURE_HINT
    )
    await self._llm_followup(state, node, outcome, hint, note,
        execution_id=getattr(action, '_generation_execution_id', ''))


def _param_lines(value: Any) -> list[str]:
    """把模型给的台词参数（字符串 / 列表）整理成一行行。"""

    if isinstance(value, str):
        items: list[Any] = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return []
    lines: list[str] = []
    for item in items:
        text = " ".join(str(item or "").split())
        if text:
            lines.append(text)
    return lines[:MAX_SAY_LINES_HARD]


def _when_payload(
    self: ActionAgentSubsystem, target: datetime, base: datetime, *, recurring: bool
) -> dict[str, Any]:
    """把"什么时候"整理成日程字段：一次性写 once + date，循环的只写 time。"""

    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    once = not recurring
    return {
        "time": target.strftime("%H:%M"),
        "days": list(days),
        "once": once,
        "date": target.strftime("%Y-%m-%d") if once else "",
    }


def _parse_when_text(self: ActionAgentSubsystem, text: str, *, now: datetime | None = None) -> dict[str, Any] | None:
    """从一句话里读「什么时候」：相对时间（十分钟后）或绝对时刻（21:30 / 晚上八点）。

    读不出来返回 ``None``，调用方会回落到辅助模型。
    """

    body = " ".join(str(text or "").split())
    if not body:
        return None
    base = now if isinstance(now, datetime) else self.local_now()
    recurring = any(
        word in body for word in ("每天", "天天", "每晚", "每早", "每周", "每周一")
    )
    relative = _RELATIVE_WHEN.search(body)
    if relative:
        amount = _duration_number(relative.group("num"))
        if amount:
            unit = relative.group("unit") or ""
            minutes = int(round(amount * (60.0 if unit in ("小时", "钟头") else 1.0)))
            if minutes > 0:
                return self._when_payload(
                    base + timedelta(minutes=minutes), base, recurring=recurring
                )
    absolute = re.search(r"(\d{1,2})\s*[:：]\s*(\d{1,2})", body)
    if absolute:
        hour, minute = int(absolute.group(1)), int(absolute.group(2))
        if hour <= 23 and minute <= 59:
            target = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if "明天" in body or target <= base:
                target += timedelta(days=1)
            return self._when_payload(target, base, recurring=recurring)
    spoken = _spoken_hour(body)
    if spoken is not None:
        hour, minute = spoken
        target = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if "明天" in body or target <= base:
            target += timedelta(days=1)
        return self._when_payload(target, base, recurring=recurring)
    return None


def _schedule_from_action(
    self: ActionAgentSubsystem, action: PlannedAction, intent: str
) -> dict[str, Any] | None:
    """「提醒类」日程：时间 + 到时候说的话都在模型给的参数里，直接拼，不用辅助模型。

    少一次模型调用，也不会把她的原话改写走样（"提醒她喝水"被写成
    "提醒自己不要喝水"这种事就是这么来的）。拼不出来返回 None。
    """

    params = dict(action.params or {})
    when = self._parse_when_text(
        str(params.get("at") or params.get("when") or params.get("time") or "")
        or intent
    )
    if not when:
        return None
    lines = self._param_lines(
        params.get("say")
        or params.get("messages")
        or params.get("content")
        or params.get("text")
    )
    if not lines:
        return None
    payload: dict[str, Any] = {
        **when,
        "action_chain": [{"type": "say", "messages": lines}],
        "note": intent,
        "auto_travel": False,
    }
    sessions = params.get("sessions")
    if sessions:
        payload["sessions"] = (
            sessions if isinstance(sessions, list) else [sessions]
        )
    return payload


async def _parse_schedule_intent(
    self: ActionAgentSubsystem, state: WorldState, op: str, intent: str
) -> dict[str, Any]:
    """让辅助模型把「每天七点查新闻」翻成结构化日程参数。"""

    if self.helper_llm is None or not self._tool_param_allowed(state):
        return {"raw": intent}
    action_lines = [
        f"- {item.id}：{item.name or item.id}"
        for item in self.world.actions
        if item.enabled
    ]
    system_prompt, prompt = self.prompts.build_schedule_action_prompt(
        op=op,
        intent=intent,
        actions=action_lines,
        current=self.schedule_text(),
        now=self.local_now(),
        sessions=self.session_directory(state),
    )
    reply = await self._ask_judge(state.session_id, system_prompt, prompt)
    self._count_tool_param(state)
    payload = extract_json_object(reply) if reply else None
    return payload if isinstance(payload, dict) else {"raw": intent}
