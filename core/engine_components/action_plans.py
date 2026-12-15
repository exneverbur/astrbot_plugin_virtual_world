"""动作候选、发言落点与计划队列。"""

from __future__ import annotations

import uuid
from typing import Any
from ..json_actions import PlannedAction, extract_json_object
from ..models import ActionDef
from ..pathfinding import nearest_node
from ..planner import active_plan, create_plan
from ..state import WorldState
from ._base import TickOutcome, _clip_text, _to_int_or_default
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def _available_action_ids(self: ActionAgentSubsystem, node_id: str) -> set[str]:
    return {
        action.id
        for action in self.world.actions_in(node_id)
        if self._action_usable_now(action)
    }


def _usable_action_ids(self: ActionAgentSubsystem, state: WorldState, node_id: str) -> set[str]:
    """这一轮真的能用的动作：地点 + 时段 + 没配额用尽。"""

    blocked = self.exhausted_actions(state)
    return {
        action.id for action in self.world.actions_in(node_id) if action.id not in blocked
    }


def _action_usable_now(self: ActionAgentSubsystem, action: Any) -> bool:
    """这个动作现在这个时段能不能用。

    - 非夜晚不给「睡觉」（提示词不提供、解析也拒掉）；
    - 夜晚不给「小睡」（该睡整觉时不再优先小睡）。
    日程 / 手动投递这类明确指令不受影响——那是用户自己安排的。
    """

    aid = str(getattr(action, "id", ""))
    if aid == "sleep":
        return self.world.sleep_allowed_now(self.local_now().hour)
    if aid == "nap":
        return self.world.nap_allowed_now(self.local_now().hour)
    return True


def _nearest_node_with_action(self: ActionAgentSubsystem, node_id: str, definition: ActionDef) -> str:
    """哪个可达地点能做这个动作（挑最近的）。"""

    candidates = [
        node.id for node in self.world.nodes if definition.available_in(node.id)
    ]
    if not candidates:
        return ""
    return nearest_node(self.world.adjacent(), node_id, candidates) or ""


def _parseable_action_ids(
    self: ActionAgentSubsystem, node_id: str, *, blocked: set[str] | None = None
) -> set[str]:
    """解析模型输出时认可的动作集合。

    默认 = 当前地点能做的动作。开启「允许她想去别处做某事」后，
    可达地点能做的动作也算数——她写出来，插件负责带她过去。
    ``blocked`` 是这一轮要挡掉的（配额用尽那批）：提示词里不列、解析也拒。
    ``collect_meme`` 不在世界动作表里，由 :meth:`_meme_action_ids` 按总开关并进来；
    B3 的 ``agent_task`` 同理，由 :meth:`_agent_action_ids` 按它自己的总开关并进来；
    A6 的 ``inspect_capability`` 由 :meth:`_inspect_action_ids` 按**它自己的**
    独立开关并进来（默认关，与 Agent 总开关无关）。
    """

    extra = (
        self._meme_action_ids(blocked)
        | self._agent_action_ids(blocked)
        | self._agent_collab_action_ids(blocked)
        | self._inspect_action_ids(blocked)
    )
    if not bool(self.world.remote_action_travel):
        ids = self._available_action_ids(node_id)
        return {item for item in ids if item not in (blocked or set())} | extra
    ids = {
        action.id
        for action in self.world.actions
        if self._action_usable_now(action)
        and (
            action.available_in(node_id)
            or self._nearest_node_with_action(node_id, action)
        )
    }
    return {item for item in ids if item not in (blocked or set())} | extra


def _plan_has_pending_step(state: WorldState) -> bool:
    """这一步是否还有安排（计划里还有没做的步骤）。

    只看、不动状态：``peek_step`` 会在计划结束时顺手清掉计划，
    这里只想知道"落地之后是不是还有事要做"。
    """

    plan = active_plan(state)
    if not isinstance(plan, dict):
        return False
    steps = plan.get("steps") or []
    return int(plan.get("current_step", 0)) < len(steps)


def _step_to_action(self: ActionAgentSubsystem, step: dict[str, Any]) -> PlannedAction:
    return PlannedAction(
        type=str(step.get("action", "")),
        interject=bool(step.get("interject", False)),
        messages=list(step.get("messages") or []),
        target=str(step.get("target", "") or ""),
        target_node=str(step.get("target_node", "") or ""),
        content=str(step.get("content", "") or ""),
        intent=str(step.get("intent", "") or ""),
        params=dict(step.get("params") or {}),
        duration=int(step.get("duration", 0) or 0),
        queries=[str(item) for item in (step.get("queries") or []) if str(item)],
        search_depth=str(step.get("search_depth", "") or ""),
        read_pages=_to_int_or_default(step.get("read_pages"), -1),
        send_to=str(step.get("send_to", "") or ""),
        raw=step,
    )


def _speech_target(
    self: ActionAgentSubsystem, state: WorldState, action: PlannedAction, outcome: TickOutcome
) -> str | None:
    """这一步说给哪个会话听。

    - 她没写落点：跟着这一轮的落点走；
    - 写了、而且对得上：发到那个会话；
    - 写了、但对不上（例如「私聊某个不在名单里的人」）：``None``，
      这句话干脆不说——总比把她想私下说的话发到群里强。
    - **日程锁**（``outcome.locked_targets``）：这一轮是用户排的日程，落点已经
      定死在勾选的会话（勾组 = 组里全部成员）。她写的 ``send_to`` 只要越出这个
      集合就不发——不然"只勾了一个私聊"的日程会被模型那句 ``send_to`` 改发到
      没勾的会话去（单目标时 ``broadcast_targets`` 是空的，光看它拦不住）。
      非日程路径不会设这个锁，跨会话 ``send_to``（"去群里说声晚安"）照旧有效。
    """

    raw = str(getattr(action, "send_to", "") or "").strip()
    if not raw:
        # 没写落点：她"正在说的那个会话"优先（动作续说、亲昵动作都跟着它走）
        return outcome.home()
    target = self.resolve_send_to(
        state, raw, fallback="", here=str(outcome.home() or "")
    )
    if not target:
        # 解析不出来（名字不在通讯录、或写成了一条不存在的会话）就**不说**这句，
        # 但留一笔：不然用户只看到"她答应了却没动"，日志里什么也没有（2026-10-22）
        outcome.notes.append(f"落点「{raw}」没对上任何会话，这句没说")
        outcome.target_notes.append(
            {"raw": raw, "target": "", "label": "", "home": outcome.home(), "ok": False}
        )
        self._log("warning", f"落点「{raw}」没对上任何会话，这句没说")
        return None
    allowed = {str(outcome.home()), *(str(item) for item in (outcome.broadcast_targets or []))}
    locked = {
        str(item)
        for item in (getattr(outcome, "locked_targets", None) or [])
        if str(item).strip()
    }
    if locked and target not in locked:
        outcome.notes.append(f"日程落点限制：忽略未选中的 send_to {target}")
        outcome.target_notes.append(
            {"raw": raw, "target": target, "label": self.session_label(target, state),
             "home": outcome.home(), "ok": False, "why": "日程只勾了别的会话"}
        )
        return None
    if outcome.broadcast_targets and not locked and target not in allowed:
        outcome.notes.append(f"日程落点限制：忽略未选中的 send_to {target}")
        outcome.target_notes.append(
            {"raw": raw, "target": target, "label": self.session_label(target, state),
             "home": outcome.home(), "ok": False, "why": "日程只勾了别的会话"}
        )
        return None
    outcome.target_notes.append(
        {"raw": raw, "target": target, "label": self.session_label(target, state),
         "home": outcome.home(), "ok": True}
    )
    return target


def _plan_target(
    self: ActionAgentSubsystem,
    state: WorldState,
    outcome: TickOutcome,
    plan: dict[str, Any],
    *,
    fallback: str,
) -> str:
    """计划级的落点：她写了就用她的，写不出来就留在当前会话（并记一笔）。"""

    raw = str((plan or {}).get("send_to") or "").strip()
    if not raw:
        return str(fallback)
    target = self.resolve_send_to(
        state, raw, fallback="", here=str(fallback or "")
    )
    if target:
        return target
    outcome.notes.append(
        f"落点「{raw}」不在她能说话的地方里，这一轮按当前会话处理"
    )
    return str(fallback)


def _freeze_plan_target(
    self: ActionAgentSubsystem,
    state: WorldState,
    outcome: TickOutcome,
    plan: dict[str, Any],
    *,
    fallback: str,
) -> str:
    """把"这份计划要在哪儿说"当场定死，写进计划和每一步。

    不定死的话，落点是**执行那一刻**按"谁在推进这一拍"算的：一个会话组里几个
    群 / 私聊共用同一份状态，她在私聊里决定要说的话，可能被群里那一拍捡去执行，
    说出口的地方就跟着变了（日志写着私聊、消息却出现在群里）。
    每一步上的 ``session`` 就是执行时用的落点，``send_to`` 留给人看。
    """

    target = self._plan_target(state, outcome, plan, fallback=fallback)
    plan["send_to"] = str(target or "")
    for step in plan.get("steps") or []:
        if not isinstance(step, dict):
            continue
        raw = str(step.get("send_to") or "").strip()
        if raw:
            # 她自己给某一步单独写了落点（"先去群里说，再私聊告诉他"）
            picked = self.resolve_send_to(
                state, raw, fallback="", here=str(outcome.home() or "")
            )
            if not picked:
                outcome.notes.append(
                    f"这一步想说到「{raw}」，但那儿不在她能说话的地方里，"
                    "改按整份计划的落点处理"
                )
                step["send_to"] = ""
                picked = str(target or "")
        else:
            picked = str(target or "")
        if not str(step.get("session") or "").strip():
            step["session"] = picked
    return str(target or "")


def talking_session(self: ActionAgentSubsystem, state: WorldState) -> str:
    """最近别人是在哪个会话里说话的。

    她想接话、想找人聊的时候，落点看这个：会话组里几个群 / 私聊共用一份状态，
    「群里正热闹」里的"群里"是**那个真的有人在说话的会话**，不是碰巧在推进的这一拍。
    """

    for item in reversed(self.chat_window(state)):
        if item.get("is_self"):
            continue
        origin = str(item.get("origin") or "")
        if origin and self.is_enabled(origin):
            return origin
    return str(state.session_id)


def _plan_home_for(
    self: ActionAgentSubsystem, state: WorldState, plan: dict[str, Any], fallback: str
) -> str:
    """这份计划没写落点时该落在哪儿。

    规则决策里"她主动开口"的动机（群里热闹想接一句、孤独了想找人说话）本来就来自
    某个人在某个会话里说的话，那就落在那个会话；其余情况留在决定它的地方。
    """

    steps = [step for step in (plan.get("steps") or []) if isinstance(step, dict)]
    if not steps:
        return str(fallback)
    wants_people = any(step.get("interject") for step in steps)
    if not wants_people and str(plan.get("source") or "") == "rule":
        # 规则排的"去大厅找人说话"这类计划：没有 interject 标记，但同样是冲着人去的
        wants_people = any(
            str(step.get("action") or "") == "say" for step in steps
        )
    if not wants_people and str(plan.get("source") or "") == "rule":
        # 用户 m13187：好奇心高"查一查"这类拍，计划里没有 say，但动作收尾会调一次
        # 大模型再说一句——那也是说给人听的。以前这种拍一律留在"这一拍恰好在哪个
        # 会话里被推进"（组主页可能是测试私聊 / 也可能刚好不是有人在聊的那个），
        # 于是群里刚在聊供暖、她搜完那句却落到私聊。同样按"最近谁在说话"落点。
        wants_people = self._plan_may_speak(state, plan)
    if not wants_people:
        return str(fallback)
    return self.talking_session(state) or str(fallback)


def _said_so_far(self: ActionAgentSubsystem, outcome: Any) -> list[str]:
    """这一轮她已经出口 / 已经排好队的全部台词（续说用它防止复读）。

    用户 m19948：续说是同一轮里的第二次独立调用，必须知道"刚才说了什么"。
    ``TickOutcome.said_messages`` 是正路；测试里的替身没有这个方法时退回
    ``live_messages`` + ``messages`` 两个字段，两个都没有就当作没说过。
    """

    method = getattr(outcome, "said_messages", None)
    if callable(method):
        try:
            return [str(item) for item in (method() or [])]
        except Exception:  # noqa: BLE001 - 取不到就当没说过，不耽误这一句
            return []
    lines: list[str] = []
    for name in ("live_messages", "messages"):
        value = getattr(outcome, name, None)
        if isinstance(value, (list, tuple)):
            lines.extend(str(item) for item in value)
    return lines


def _speech_places(self: ActionAgentSubsystem, state: WorldState) -> list[tuple[str, str]]:
    """她现在真能说话的地方：``[(会话 id, 名字)]``，只算收得到的。

    「名字」优先用通讯录里的称呼，没有就退回会话自己的标签——给模型挑地方用的
    清单必须跟 :meth:`resolve_send_to` 认得出来的写法一致。
    """

    labels = self.session_labels(state)
    places: list[tuple[str, str]] = []
    for session_id in self.group_sessions(state.session_id):
        sid = str(session_id or "")
        if not sid or not self.is_enabled(sid):
            continue
        if not self.delivery_usable(sid):
            continue
        label = str(labels.get(sid) or "").strip() or self.session_label(sid, state)
        places.append((sid, label or sid))
    return places


def _plan_may_speak(self: ActionAgentSubsystem, state: WorldState, plan: dict[str, Any]) -> bool:
    """这一拍有没有可能开口（现在说，或者动作做完以后续说）。

    规则拍的落点要在生成之前定死，所以"会不会说话"只能提前估：计划里有
    say / interject 一定算；其余看这一步动作的 ``on_complete.trigger``——
    写着 ``llm_followup`` 的动作（拍照、相册、查一查…）做完就会调模型说一句。
    """

    if self.plan_speaks(plan):
        return True
    mapping = self.world.action_map()
    for step in (plan.get("steps") or []):
        if not isinstance(step, dict):
            continue
        definition = mapping.get(str(step.get("action") or ""))
        if definition is None:
            continue
        trigger = str(getattr(definition.on_complete, "trigger", "") or "")
        if trigger == "llm_followup":
            return True
    return False


async def _plan_home_offer(
    self: ActionAgentSubsystem,
    state: WorldState,
    outcome: TickOutcome,
    plan: dict[str, Any],
    *,
    fallback: str,
) -> str:
    """规则拍在冻结落点之前，让她自己挑这一句说给哪个会话（用户 m11608）。

    优先级：她挑的地方真收得到 > 动机兜底（``fallback``，通常就是刚跟她说话的
    那个会话）> 这一拍所在的会话。只在她真能说话的地方 ≥ 2 时才问——只有一个
    地方就没什么可挑的，不该为此多花一次调用。
    """

    places = self._speech_places(state)
    if len(places) < 2 or self.llm is None:
        return str(fallback)
    if not self._llm_text_allowed(state):
        return str(fallback)
    # 清单里带一句"最近在这儿说了什么"：跟日程挑落点同一口径（见
    # :meth:`_pick_schedule_session`）——同一个她、几个地方，只给名字她分不清。
    # 取的是**每个地方自己的**最近几行，不走 ``chat_window`` 那份合并视图：
    # 后者按"这里 / 别处"分配条数，私聊聊得多的时候群里刚说的话会被挤掉，于是
    # 她会以为群里"最近没人说话"（用户 m13187：群里刚在聊供暖，落点却选了私聊）。
    try:
        minutes = max(1, int(self.world.decider.chat_window_minutes))
    except Exception:
        minutes = 30
    raw_rows = state.chat_window(now=self._now(), seconds=minutes * 60)
    rows: list[tuple[str, str]] = []
    for index, (session_id, label) in enumerate(places, start=1):
        recent = ""
        for row in reversed(raw_rows):
            if row.get("is_self") or row.get("internal"):
                continue
            origin = self._chat_origin(row, state)
            if origin != session_id:
                continue
            text = " ".join(str(row.get("text") or "").split())
            if not text:
                continue
            who = str(row.get("name") or row.get("user_id") or "")
            body = _clip_text(text, 40)
            recent = f"{who}：「{body}」" if who else f"「{body}」"
            break
        line = f"{index}. {label}"
        line += (
            f" —— 最近在这儿说：{recent}"
            if recent
            else " ——（最近没人在这儿说话）"
        )
        rows.append((session_id, line))
    reason = str(plan.get("reason") or "").strip()
    steps: list[str] = []
    for step in plan.get("steps") or []:
        if not isinstance(step, dict):
            continue
        action_id = str(step.get("action") or "").strip()
        intent = str(step.get("intent") or "").strip()
        if action_id:
            steps.append(f"{action_id}" + (f"（{intent}）" if intent else ""))
    speaker_id = self.last_speaker_id(state)
    speaker = ""
    if speaker_id:
        record = (getattr(state, "user_presence", None) or {}).get(speaker_id) or {}
        # 档案里存的是 ``name``（``user_name`` 是早些时候的键），两个都认。
        who = " ".join(
            str((record or {}).get("name") or (record or {}).get("user_name") or "").split()
        )[:12]
        session_id = self.talking_session(state)
        where = next((label for sid, label in places if sid == session_id), "")
        name = f"{who}（{speaker_id}）" if who else f"QQ {speaker_id}"
        speaker = name + (f"，在「{where}」" if where else "")
    system, user = self.prompts.build_plan_home_prompt(
        reason=reason,
        steps="；".join(steps[:4]),
        places=rows,
        current=str(outcome.home() or state.session_id or ""),
        last_speaker=speaker,
    )
    reply = await self._ask_llm(state.session_id, system, user)
    self._count_llm_text(state)
    payload = extract_json_object(str(reply or "")) if reply else None
    raw = ""
    if isinstance(payload, dict):
        raw = str(payload.get("send_to") or "").strip()
    picked = ""
    if raw.isdigit():
        # 写编号：按清单顺序取
        index = int(raw)
        if 1 <= index <= len(places):
            picked = places[index - 1][0]
    elif raw:
        picked = str(
            self.resolve_send_to(
                state, raw, fallback="", here=str(outcome.home() or "")
            )
            or ""
        )
    allowed = {session_id for session_id, _label in places}
    if not picked or picked not in allowed or not self.delivery_usable(picked):
        picked = str(fallback)
    await self._log_event(
        state,
        "plan_home",
        {
            "proposed": str(fallback),
            "raw": raw[:60],
            "picked": picked,
            "reason": reason[:60],
        },
        outcome=outcome,
    )
    return picked


def _step_payload(
    self: ActionAgentSubsystem, item: PlannedAction, session: str = "", kind: str = ""
) -> dict[str, Any]:
    """把待执行动作转成计划里的一步。

    注意 ``intent`` 一定要带上：工具型动作的参数就是靠它补出来的，
    少了它这一步到点执行时只会得到「没有给出想做什么」。

    ``kind`` 记的是这一步的来路（``reply`` = 当时有人在跟她说话）：
    排队到后面才轮到时，这种话不该被"主动发言冷却"吞掉。
    """

    execution_id = f'plan-execution:{uuid.uuid4().hex}'
    if getattr(item, '_trusted_internal_action', False) is True:
        if not hasattr(self, '_trusted_plan_executions'):
            self._trusted_plan_executions = set()
        self._trusted_plan_executions.add(execution_id)
    return {
        "generation_execution_id": execution_id,
        "generation_phase_id": getattr(getattr(item, '_generation_topic_context', None), 'phase_id', ''),
        "action": item.type,
        "kind": str(kind or ""),
        "interject": bool(item.interject),
        "messages": list(item.messages or []),
        "target": item.target,
        "target_node": item.target_node,
        "duration": item.duration,
        "content": item.content,
        "intent": item.intent,
        "params": dict(item.params or {}),
        "queries": list(item.queries or []),
        "search_depth": str(item.search_depth or ""),
        "read_pages": int(item.read_pages),
        "send_to": str(item.send_to or ""),
        # 这一步是"在哪儿安排的"：轮到她做的时候，说话回那儿
        "session": str(session or ""),
        "status": "pending",
    }


def _plan_remaining_steps(
    plan: dict[str, Any] | None,
    *,
    skip_current: bool = False,
    after: int | None = None,
) -> list[dict[str, Any]]:
    """一份计划里还没做完的步骤。

    ``skip_current=True`` 用于"正在执行计划里这一步"的场景：那一步已经拿在手上了，
    再排一遍会重复执行。
    ``after`` 直接指定从哪一步之后开始算：她自己那一步正在跑时必须用它，
    光看 ``current_step`` 已经不准了（中途可能往队里插过新的动作）。
    """

    if not isinstance(plan, dict):
        return []
    steps = plan.get("steps") or []
    if after is None:
        index = max(0, int(plan.get("current_step", 0) or 0))
        if skip_current:
            index += 1
    else:
        index = max(0, int(after) + 1)
    return [
        dict(step)
        for step in steps[index:]
        if isinstance(step, dict) and step.get("action")
    ]


def _running_plan_index(
    self: ActionAgentSubsystem, state: WorldState, plan: dict[str, Any] | None
) -> int | None:
    """她手上正在做的那一步在这份计划里的下标。

    计划中途可能被插进新的安排（``current_step`` 会指到别的地方），所以不能只看
    下标；这里要求动作是**从这份计划**起跑的，计划号和下标都对得上才算数。
    """

    if not isinstance(plan, dict):
        return None
    action = state.current_action if isinstance(state.current_action, dict) else None
    if not action or not action.get("from_plan"):
        return None
    recorded = action.get("plan_created_at")
    if recorded is None:
        return None
    try:
        if int(recorded) != int(plan.get("created_at") or 0):
            return None
        index = int(action.get("plan_index") or 0)
    except (TypeError, ValueError):
        return None
    if 0 <= index < len(plan.get("steps") or []):
        return index
    return None


def _plan_queue_anchor(self: ActionAgentSubsystem, state: WorldState, plan: dict[str, Any]) -> int:
    """新排的动作插在计划的第几步：她手上那一步正跑就插在它后面，否则插在当前步上。

    插进去而不是"重建一份计划"，是为了让正在跑的那一步还认得出自己——
    重建会把它的下标冲掉，等它做完时一推进就会误伤排在前面的新动作。
    """

    steps = plan.get("steps") or []
    running = self._running_plan_index(state, plan)
    if running is not None:
        index = running + 1
    else:
        index = int(plan.get("current_step", 0) or 0)
    return max(0, min(index, len(steps)))


def _queue_steps(
    self: ActionAgentSubsystem,
    state: WorldState,
    outcome: TickOutcome,
    rest: list[PlannedAction],
    carried: list[dict[str, Any]],
    *,
    kind: str,
    note: str,
) -> None:
    """把这一批里还没做的动作排进计划：接在她手头那一步之后，原来的安排照样保住。"""

    fresh = [self._step_payload(item, outcome.home(), kind) for item in rest]
    if outcome.locked_targets:
        for step in fresh:
            step["locked_targets"] = list(outcome.locked_targets)
            step["broadcast_targets"] = list(outcome.broadcast_targets)
    plan = state.current_plan if isinstance(state.current_plan, dict) else None
    # 「睡觉 / 小睡」排第二遍没有意义：临睡期里她每回一句都可能再排一次，
    # 计划里就会堆成"睡觉 ×4"（真到了点也只该睡一觉）。
    fresh, dropped = self._dedupe_queued_steps(
        fresh, list((plan or {}).get("steps") or []) + carried
    )
    if dropped:
        outcome.notes.append(f"「睡觉」这一类动作已经排过了，重复的 {dropped} 步丢掉")
    if plan is None:
        state.current_plan = create_plan(
            steps=fresh + carried,
            world_time=state.world_time,
            valid_for=self.world.limits.plan_valid_duration,
            reason="同一轮里还没做完的动作",
            source="pending",
        )
    else:
        anchor = self._plan_queue_anchor(state, plan)
        steps = list(plan.get("steps") or [])
        steps[anchor:anchor] = fresh
        plan["steps"] = steps
        # 新排的动作有自己的有效期，别一排队就过期
        plan["valid_until"] = max(
            int(plan.get("valid_until") or 0),
            int(state.world_time) + max(60, int(self.world.limits.plan_valid_duration)),
        )
    if note:
        outcome.notes.append(note)


def _dedupe_queued_steps(
    self: ActionAgentSubsystem,
    steps: list[dict[str, Any]],
    existing: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """把"排第二遍没意义"的动作去掉，返回 ``(留下的步骤, 丢掉几个)``。"""

    seen = {
        str(item.get("action") or "")
        for item in (existing or [])
        if isinstance(item, dict)
    }
    kept: list[dict[str, Any]] = []
    dropped = 0
    for step in steps:
        if not isinstance(step, dict):
            continue
        action_id = str(step.get("action") or "")
        if action_id in self.DEDUPE_ACTION_IDS:
            if action_id in seen:
                dropped += 1
                continue
            seen.add(action_id)
        kept.append(step)
    return kept, dropped
