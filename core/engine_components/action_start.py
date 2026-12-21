"""动作启动、扩展检查、暂停恢复和持续动作。"""

from __future__ import annotations

from typing import Any
from .. import history_lookup
from ..json_actions import PlannedAction
from ..models import ActionDef, NodeDef, ToolStatus
from ..pathfinding import find_path, path_ticks
from ..planner import advance
from ..state import STATE_IDLE, WorldState
from ._base import PAUSE_MAX_TICKS, TickOutcome
from .action_output import finish_instant
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


async def _extension_start(
    self: ActionAgentSubsystem,
    state: WorldState,
    outcome: TickOutcome,
    definition: ActionDef,
    action: PlannedAction,
    *,
    depth: int = 0,
) -> bool:
    # 扩展要的会话是**这一轮实际回话的会话**，不是"状态所属会话"：
    # 状态是整组共用的一份（``state.session_id`` 常是主页那个会话），扩展拿它去发卡
    # 就会发进主页私聊——2026-10 真机问题：群里要的卡发到了 WebUI 私聊
    # （platform_message_history 那条的 platform_id=webchat，而这一轮其实在群里）。
    # 落点优先级：本轮回话会话（``outcome.home()`` = speech_home → 轮次会话）→ 状态所属会话兜底。
    # 门（gate）与下面"记一笔"（action_note）必须用同一个键，否则会出现"门说能做、
    # 落点却在另一个会话"的不一致；所以先算落点，再判定。
    state_session = str(getattr(state, "session_id", "") or "")
    try:
        target_session = str(outcome.home() or "") or state_session
    except Exception:
        # 取落点失败绝不能拦住动作：退回老口径
        target_session = state_session
    # 这里是所有动作真正开始执行的唯一入口（计划 / 日程 / 自主行为 / 工具后续都走这里），
    # 因此把「能不能做」的校验统一放在这里，避免某条路径绕过检查。
    blocked = self._extension_gate(definition, state, target_session)
    if blocked:
        # 扩展说了不让做（例如"这个动作只能在私聊里做"）：跳过并留痕
        outcome.notes.append(f"动作 {definition.id} 被扩展拦下：{blocked}")
        await self._log_event(
            state,
            "skip",
            {"action": definition.id, "note": f"「{definition.id}」被扩展拦下：{blocked}"},
            outcome=outcome,
        )
        return False
    # 扩展想在"这件事真的做起来"时记一笔（返回的话顺口说出去）
    try:
        act_params = getattr(action, "params", None)
        try:
            note = self.extensions.action_note(
                definition, state, target_session, act_params
            )
        except TypeError:
            note = self.extensions.action_note(definition, state, target_session)
    except Exception:
        note = ""
    emit_fn = getattr(self.extensions, "emit_event", None)
    if callable(emit_fn):
        try:
            await emit_fn(
                "action.started",
                session_id=target_session,
                payload={"action_id": str(definition.id), "node_id": str(state.node_id)},
            )
        except Exception:
            pass
    # 一个动作一行（debug）：下次"卡发错地方"能一眼看出扩展拿到的是哪个 umo
    if self.extensions.installed():
        self._log(
            "debug",
            f"扩展动作 {definition.id}：落点 {target_session or '(空)'}"
            f"，状态所属 {state_session or '(空)'}"
            + ("" if target_session == state_session else "（不同，按本轮回话会话）"),
        )
    if note:
        outcome.add_speech(note, outcome.home())
    take_fu = getattr(self.extensions, "take_followups", None)
    followups = list(take_fu() or ()) if callable(take_fu) else []
    if (
        followups
        and not bool(getattr(self, "_silent_followup", False))
        and getattr(self, "llm", None) is not None
        and int(getattr(outcome, "_ext_continuations", 0)) < 1
        and depth <= int(getattr(self.world.limits, "max_action_chain_depth", 5) or 5)
    ):
        detail, hint = followups[0]
        outcome._ext_continuations = int(getattr(outcome, "_ext_continuations", 0)) + 1
        node = self.node(getattr(state, "node_id", "")) or self.node(self.default_node_id())
        eff_hint = hint or (
            f"她刚执行了「{definition.name or definition.id}」并看到了上面的内部信息。"
            "现在根据这些信息直接继续后续动作或自然回应对方，不要把内部清单原文念出来。"
        )
        try:
            await self._llm_followup(state, node, outcome, eff_hint, detail, depth=depth + 1)
        except Exception as exc:
            self._log("debug", f"扩展动作续接失败（{definition.id}）：{exc}")
    return True


async def _start_continuous(
    self: ActionAgentSubsystem, state: WorldState, node: NodeDef | None, outcome: TickOutcome,
    definition: ActionDef, action: PlannedAction, *, depth: int, from_plan: bool,
) -> None:
    duration_ticks = self._duration_ticks(definition, action, state)
    if duration_ticks <= 0:
        duration_ticks = 1
    payload: dict[str, Any] = {
        "type": definition.id,
        "params": dict(action.params),
        "intent": action.intent,
        "target": action.target,
        "target_node": action.target_node,
        "content": action.content,
        "duration_ticks": duration_ticks,
        "elapsed_ticks": 0,
        "interruptible": bool(definition.interruptible),
        "visible": bool(definition.visible),
        "depth": depth,
        "persona_id": "",
        "from_plan": bool(from_plan),
        # 这个动作是在哪个会话里被安排/触发的：做完的续说回那儿
        "session": outcome.home(),
        # 这次动作是什么时候开始的：续说去重的"这件事"身份靠它（阶段C3），
        # 不能现造随机 id，否则重启/重试就认不出是同一件事了
        "started_at": int(getattr(state, "world_time", 0) or 0),
        "desc": definition.name or definition.id,
    }
    # 账里的身份与开始时刻（epoch 毫秒，来自 ClockPort）：
    # 与上面那个 tick 计数器 ``started_at`` 区分开，别混着用
    self.start_action_ledger(payload)
    if outcome.locked_targets:
        payload["locked_targets"] = list(outcome.locked_targets)
        payload["broadcast_targets"] = list(outcome.broadcast_targets)
    if from_plan and isinstance(state.current_plan, dict):
        # 记下"这一步属于哪份计划的第几步"：计划中途可能被插进新的安排，
        # 只凭下标认不出自己，做完时就可能把别人的步骤当成自己的推掉
        payload["plan_created_at"] = int(state.current_plan.get("created_at") or 0)
        payload["plan_index"] = int(state.current_plan.get("current_step") or 0)
    if definition.id == "walk_to":
        target = action.target_node or action.target
        if target in self.world.node_map():
            graph = self.world.adjacent()
            path = find_path(graph, state.node_id, target)
            if path is None:
                outcome.notes.append(f"无法从 {state.node_id} 走到 {target}")
                return
            payload["duration_ticks"] = max(1, path_ticks(graph, path))
            payload["target_node"] = target
            payload["desc"] = f"正在走去{self.world.node_map()[target].name}"
        else:
            outcome.notes.append(f"找不到目标 {target}，移动取消")
            return
    # 正在做的事被顶掉时留个痕迹：以前是"无声替换"，
    # 日志里既看不到她原本在干什么，心情上也没有任何反应。
    if definition.during.state:
        state.state = definition.during.state
    if definition.id in ("sleep", "nap"):
        # 一段新的睡眠：多久、被吵醒过几次、噪音计数都从这里重新算
        state.sleep_started_at = int(state.world_time or 0)
        state.startled_count = 0
        state.startled_until = 0
        state.startled_note = ""
        state.sleep_noise_at = 0.0
        state.sleep_noise_count = 0
        state.sleep_named_count = 0
        # 真的躺下了：临睡期里揣着的那一步就此消化掉。
        # 不清的话它会留到醒来以后，提示词里那句"你困得不行了"会一直挂着
        # （精力满着也整天说困），而且当天再也进不了临睡期。
        state.drowsy_sleep_step = {}
        state.drowsy_started_world_time = 0
        state.drowsy_started_at = 0.0
    previous = state.current_action if isinstance(state.current_action, dict) else None
    # 先暂停，做完再回去（用户 m30124）：喂着鸽子让她拍张照，不该把喂鸽子
    # 记成"失败"。判据见 :meth:`_pause_worthy`。
    paused = False
    if previous and self._pause_worthy(
        previous, duration_ticks, definition, action
    ):
        stashed = dict(previous)
        stashed["paused_at_world"] = int(state.world_time or 0)
        stashed["paused_elapsed_ticks"] = int(previous.get("elapsed_ticks") or 0)
        state.paused_action = stashed
        paused = True
        state.add_event("pause", {"action": previous.get("type")})
        await self._log_event(
            state,
            "pause",
            {
                "action": previous.get("type"),
                "desc": previous.get("desc") or "",
                "note": f"她正在做「{previous.get('desc') or previous.get('type')}」，"
                f"先停一下去做「{definition.name or definition.id}」，做完再接着做",
            },
            outcome=outcome,
        )
        outcome.notes.append(
            f"「{previous.get('desc') or previous.get('type')}」先暂停，"
            f"做完「{definition.name or definition.id}」再接着做"
        )
    # 被顶掉的那条也要有终态：先按住，等下面的事件发完再补（顺序上先起后终）
    superseded = None if paused else previous
    if previous and not paused and str(previous.get("type") or "") != definition.id:
        self.dynamics.apply_event(state, "interrupted", now=self._now())
        state.add_event("interrupt", {"action": previous.get("type")})
        await self._log_event(
            state,
            "interrupt",
            {
                "action": previous.get("type"),
                "note": f"她正在做「{previous.get('desc') or previous.get('type')}」，"
                f"这一步把它顶掉了",
            },
            outcome=outcome,
        )
    if previous and previous.get("from_plan") and not paused:
        # 被顶掉的那一步别再捡回来接着做：从计划里划掉，
        # 否则新动作做完之后又会回到旧动作，看着像"同一件事做了两遍"
        index = self._running_plan_index(state, state.current_plan)
        if index is not None:
            advance(state)
            outcome.notes.append(
                f"「{previous.get('desc') or previous.get('type')}」被打断，"
                "计划里那一步不再接着做"
            )
    state.current_action = payload
    state.add_event("action_start", {"type": definition.id})
    await self._log_event(
        state,
        "action_start",
        {
            "type": definition.id,
            "duration_ticks": duration_ticks,
            "target_node": payload.get("target_node") or "",
            "params": dict(action.params or {}),
            # 账用的身份与开始时刻（epoch 毫秒）：只有这两样，终态才有地方接
            "action_id": payload.get("action_id") or "",
            "started_at_ms": int(payload.get("started_at_ms") or 0),
            "status": ToolStatus.OK.value,
        },
        outcome=outcome,
    )
    if superseded is not None:
        # 被顶掉的那条：终态 failed（不是"做完了"），原因写清是被谁顶的
        await self.finish_action_ledger(
            state,
            superseded,
            status=ToolStatus.FAILED,
            reason=(
                f"被「{definition.name or definition.id}」顶掉了"
                f"（原本在做「{superseded.get('desc') or superseded.get('type')}」）"
            ),
            outcome=outcome,
            silent=True,
        )
    # 工具 / 指令型的持续动作：**当场**就把工具、指令跑掉，出图也立刻发出去，
    # 剩下的时间只是占位。不然图要等到持续时间走完才出来，
    # 而"做完再补一句"反而会赶在图片前面。
    if definition.llm_level in ("tool", "command"):
        await self._start_live_call(state, node, outcome, definition, action, payload)
    if (
        definition.llm_level == "template"
        and str(definition.template or "").strip()
        and self._action_speaks(definition)
    ):
        # ④ 撤回：模板旁白仍然当场发。改成攒在 outcome 里等合并，会让
        # tick 路径（不经过 maybe_decide）的旁白彻底发不出去。
        outcome.add_speech(
            self.render_template(definition.template, state, node, action),
            self._speech_target(state, action, outcome),
        )
    if definition.id in ("search_web", "check_weather"):
        outcome.notes.append(f"开始 {definition.id}")


def _pause_worthy(
    self: ActionAgentSubsystem,
    previous: dict[str, Any],
    duration_ticks: int,
    definition: ActionDef,
    action: PlannedAction | None = None,
) -> bool:
    """这个新动作该不该只是"先暂停"，而不是把她在做的事顶掉（用户 m30124）。

    判据只有两条：原来那件是**要花时间的**（不是一拍就完的即时活），插进来的这件
    是**很快结束的**（指令/工具型，或者只占一拍）。这种组合在她那边最刺眼：
    喂着鸽子让她拍张照，结果喂鸽子被记成"失败"，人也没拍成。

    睡觉/小睡不算：被打断就是醒了，没有"回头接着睡"这回事。
    """

    if str(previous.get("type") or "") in ("sleep", "nap"):
        return False
    # 要挪地方的事不算"插队做一件小事"：走过去就意味着离开原地，
    # 半路"暂停"然后回来接着做饭是说不通的（用户 m30124 的例子里她只是拍照，
    # 人没走）。所以带 target_node 的动作、以及 walk_to 一律照旧"顶掉"。
    if str(getattr(action, "target_node", "") or "").strip():
        return False
    if str(getattr(definition, "id", "")) == "walk_to":
        return False
    try:
        old_ticks = int(previous.get("duration_ticks") or 0)
        new_ticks = int(duration_ticks or 0)
    except (TypeError, ValueError):
        return False
    if old_ticks <= 1:
        return False
    short_new = str(getattr(definition, "llm_level", "")) in ("tool", "command")
    if not short_new and new_ticks <= 1:
        # 一拍就完的原地动作（发呆之类）也不值得把她手头的事记成失败
        short_new = True
    return bool(short_new)


async def _resume_paused_action(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome
) -> bool:
    """短动作做完了：回去接着做刚才暂停的那件事（用户 m30124）。"""

    paused = state.paused_action if isinstance(state.paused_action, dict) else None
    if not paused:
        return False
    state.paused_action = {}
    action_type = str(paused.get("type") or "")
    definition = self.world.action_map().get(action_type)
    label = (definition.name or definition.id) if definition else action_type
    started = int(paused.get("paused_at_world") or state.world_time or 0)
    waited = max(0, int(state.world_time or 0) - started)
    if definition is None or not definition.enabled:
        await self.finish_action_ledger(
            state,
            paused,
            status=ToolStatus.FAILED,
            reason=f"暂停的「{label}」现在做不了了（动作被改过或停用）",
            outcome=outcome,
            silent=True,
        )
        outcome.notes.append(f"刚才暂停的「{label}」做不了了，这件事就到这儿")
        return False
    if waited > PAUSE_MAX_TICKS:
        await self.finish_action_ledger(
            state,
            paused,
            status=ToolStatus.FAILED,
            reason=f"暂停了 {waited} 拍（超过 {PAUSE_MAX_TICKS} 拍），这件事就不接着做了",
            outcome=outcome,
            silent=True,
        )
        outcome.notes.append(f"暂停的「{label}」搁太久了，不接着做了")
        return False
    payload = dict(paused)
    payload["elapsed_ticks"] = int(paused.get("paused_elapsed_ticks") or 0)
    payload["resumed"] = True
    state.current_action = payload
    state.state = str(definition.during.state or "") or STATE_IDLE
    state.add_event("resume", {"action": action_type})
    await self._log_event(
        state,
        "resume",
        {
            "action": action_type,
            "desc": payload.get("desc") or "",
            "waited_ticks": waited,
            "note": f"接着做「{payload.get('desc') or label}」",
        },
        outcome=outcome,
    )
    outcome.notes.append(f"接着做「{payload.get('desc') or label}」")
    return True


async def _start_action(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    outcome: TickOutcome,
    definition: ActionDef,
    action: PlannedAction,
    depth: int,
    autonomous: bool,
    *,
    from_plan: bool = False,
    skip_drowsy: bool = False,
) -> None:
    if not await _extension_start(self, state, outcome, definition, action, depth=depth):
        return
    if not definition.available_in(state.node_id):
        outcome.notes.append(
            f"动作 {definition.id} 在 {state.node_id} 不可用，已跳过"
        )
        await self._log_event(
            state,
            "skip",
            {"action": definition.id, "note": f"「{definition.id}」在 {state.node_id} 不可用"},
            outcome=outcome,
        )
        return
    ok, reason = self._check_preconditions(state, definition)
    if not ok:
        outcome.notes.append(f"动作 {definition.id} 前置条件不满足（{reason}），已跳过")
        await self._log_event(
            state,
            "skip",
            {
                "action": definition.id,
                "note": f"「{definition.id}」前置条件不满足：{reason}",
            },
            outcome=outcome,
        )
        return
    if self.action_quota_left(state, definition) <= 0:
        # 配额用尽：这一步不做（日志里写清是哪个周期到顶了）
        outcome.notes.append(f"动作 {definition.id} 今天/本周/本月的次数已用完，已跳过")
        await self._log_event(
            state,
            "skip",
            {
                "action": definition.id,
                "note": f"「{definition.name or definition.id}」的使用次数已达上限",
            },
            outcome=outcome,
        )
        return
    self._count_action_use(state, definition)
    if self._should_drowse(state, definition, skip_drowsy=skip_drowsy):
        # 睡前先进临睡期：不立刻躺下（见 _enter_drowsy）
        await self._enter_drowsy(state, node, outcome, definition, action, depth)
        return
    if definition.llm_level == "tool":
        if not await self._prepare_tool_action(state, definition, action, outcome):
            return
    if definition.id == "share" and not self._share_allowed(state):
        outcome.notes.append("超过每小时分享上限，跳过分享")
        await self._log_event(
            state,
            "skip",
            {"action": definition.id, "note": "超过每小时分享上限"},
            outcome=outcome,
        )
        return

    if definition.category == "continuous":
        await _start_continuous(self, state, node, outcome, definition, action, depth=depth, from_plan=from_plan)
        return

    # 瞬时动作
    if definition.id == "recall":
        # 主动回忆：翻记忆 → 带着结果再问她一次（她只需要在续说里讲话）
        await self._run_recall(state, node, outcome, action)
    elif definition.id in self.SCHEDULE_ACTION_IDS:
        # 日程三件套：同样"做完再问她一次"，她只负责说话
        await self._run_schedule_action(state, node, outcome, definition, action)
    elif definition.id == "remember":
        # 当场记住：她判断值得记的事直接写进通讯录（事实 / 关系 / 好感）
        await self._run_remember(state, outcome, action)
    elif definition.id == history_lookup.LOOKUP_ACTION_ID:
        # 内置「翻聊天记录」（用户 2026-10-26）：不依赖 agent 那条链，翻完再问她一次
        await self._run_lookup_history(state, node, outcome, action)
    elif definition.id == "poke":
        # 戳一戳：能戳就戳（群里什么都没说也看得出来她在闹），戳不了就退化成一句文案
        await self._run_poke(state, node, outcome, definition, action)
    elif definition.llm_level == "command":
        # 指令触发：拼一条指令交给 AstrBot 跑，再把结果交回给她
        payload = {"type": definition.id, "session": outcome.home()}
        await self._run_command_action(
            state, node, outcome, definition, action, remember=payload
        )
        # 指令型动作也能记状态槽（生图插件的「刷新穿搭」走的就是这条路）
        await self._remember_external_state(state, definition, payload, outcome)
    elif definition.llm_level == "tool":
        # 瞬时工具动作也要真的调工具：当场调用 → 就着结果说一句。
        # from_plan 交回下面统一处理，避免计划被推进两次。
        payload: dict[str, Any] = {
            "type": definition.id,
            "params": dict(action.params),
            "tool_params": dict(getattr(action, "tool_params", {}) or {}),
            "intent": action.intent,
            "target": action.target,
            "content": action.content,
            "queries": list(getattr(action, "queries", []) or []),
            "depth": depth,
            "elapsed_ticks": 0,
            "duration_ticks": 0,
            "from_plan": False,
            # 同"连续动作"那份 payload：续说去重的身份要确定性、能读回来
            "started_at": int(getattr(state, "world_time", 0) or 0),
            "desc": definition.name or definition.id,
        }
        # 瞬时动作没有"开始"等待期，但**也有**开始与终态：账里一样要成对
        self.start_action_ledger(payload)
        await self._finish_action(state, node, outcome, payload)
    else:
        await finish_instant(self, state, node, outcome, definition, action)

    # 计划推进
    if from_plan and state.current_plan is not None:
        advance(state)
        await self._tick_plan(state, node, outcome, depth=depth + 1)
