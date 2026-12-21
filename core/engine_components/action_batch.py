"""按顺序执行动作批次，处理取消、移动、临睡和排队。"""

from __future__ import annotations

from typing import Any, Mapping
from .. import agent_tasks as agent_ledger
from .. import agent_supervision as supervision
from .. import delivery
from ..json_actions import PlannedAction
from ..models import ActionDef, NodeDef
from ..planner import active_plan, advance, create_plan
from ..prompt import INSPECT_CAPABILITY_ACTION_ID
from ..ports import SEND_UNKNOWN, SEND_FAILED, SendReceipt, as_receipt
from ..meme_store import COLLECT_ACTION_ID, MEME_ACTION_IDS, SEARCH_ACTION_ID
from ..state import STATE_DROWSY, WorldState
from ._base import TickOutcome, _clip_log
from enum import Enum, auto
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


class _Builtin(Enum):
    WORLD_ACTION = auto()
    CONTINUE = auto()
    STOP = auto()  # 未入队，不把本次尝试算作已执行，也不发后续承诺。
    STOP_EXECUTED = auto()


async def _run_builtin(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome, action: PlannedAction,
    *, depth: int, autonomous: bool,
) -> _Builtin:
    if action.type in MEME_ACTION_IDS:
        # 表情包动作不在世界动作表里（见 _meme_action_ids），在这里单独收口，
        # 不走下面的 definition 查表——查表必然拿到 None。
        # M3：``find_meme`` 只找不发（候选交给这一轮的续接），
        # ``send_meme`` 当场发（真回执：平台收了没有，§6）。
        if action.type == COLLECT_ACTION_ID:
            await self._run_collect_meme(state, outcome, action)
        elif action.type == SEARCH_ACTION_ID:
            await self._run_find_meme(state, outcome, action)
        else:
            await self._run_send_meme(state, outcome, action)
        return _Builtin.CONTINUE
    if action.type == agent_ledger.AGENT_TASK_ACTION_ID:
        # B3 的受限执行器：同样不在世界动作表里（见 `_agent_action_ids`），
        # 在这里单独收口。总开关关着时根本解析不进来，真到了这里也只回一句
        # 中文拒绝（`_run_agent_task` 自己再查一次，绝不让它炸掉这一轮 tick）。
        prev_ctx = (
            getattr(outcome, "_agent_depth", None),
            getattr(outcome, "_agent_autonomous", None),
        )
        outcome._agent_depth = depth
        outcome._agent_autonomous = autonomous
        try:
            await self._run_agent_task(state, outcome, action)
        finally:
            outcome._agent_depth, outcome._agent_autonomous = prev_ctx
        if not getattr(action, "_commitment_created", None):
            # 本批发言可能是接单承诺；入队失败绝不能照发。
            return _Builtin.STOP
        return _Builtin.CONTINUE
    if action.type == agent_ledger.SEND_ARTIFACT_ACTION_ID:
        await self._run_send_artifact(state, outcome, action)
        if not outcome.agent_review_active and not outcome.agent_attachment_accepted:
            line = await supervision.notice(self, outcome.session_id, fact='未确认附件发出，不自动重发')
            if not line:
                return _Builtin.STOP_EXECUTED
            outcome.add_speech(
                line,
                generation_context=getattr(action, "_generation_topic_context", None),
                delivery_decision_id=getattr(action, "_delivery_decision_id", ""),
                execution_id=getattr(action, "_generation_execution_id", ""),
            )
            return _Builtin.STOP_EXECUTED
        return _Builtin.CONTINUE
    if action.type == agent_ledger.SAVE_NOTE_ACTION_ID:
        await self._run_save_note(state, outcome, action)
        return _Builtin.CONTINUE
    if action.type == agent_ledger.SAVE_SKILL_ACTION_ID:
        await self._run_save_skill(state, outcome, action)
        return _Builtin.CONTINUE
    if action.type == agent_ledger.REFLECT_SKILLS_ACTION_ID:
        await self._run_reflect_skills(state, outcome, action, depth=depth)
        return _Builtin.CONTINUE
    if action.type == INSPECT_CAPABILITY_ACTION_ID:
        # A6 的只读详情：同样不在世界动作表里（见 `_inspect_action_ids`）。
        # 开关关着时根本解析不进来；真到了这里也只回一句中文原因——
        # **纯只读**：不执行、不改世界状态、不写库（见 `_run_inspect_capability`）。
        await self._run_inspect_capability(state, outcome, action, depth=depth)
        return _Builtin.CONTINUE
    return _Builtin.WORLD_ACTION


async def _available_definition(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome, action: PlannedAction,
    *, autonomous: bool, skip_drowsy: bool,
) -> ActionDef | None:
    """先查动作和生活状态；地点不符时是否补移动由批次决定。"""
    definition = self.world.action_map().get(action.type)
    if definition is None:
        outcome.notes.append(f"动作 {action.type} 不存在，已跳过")
        return None
    if not definition.enabled:
        # 停用 = 当作根本没有这个动作
        outcome.notes.append(f"动作 {action.type} 已停用，已跳过")
        await self._log_event(
            state,
            "skip",
            {
                "action": action.type,
                "note": f"「{definition.name or action.type}」已停用",
            },
            outcome=outcome,
        )
        return None
    has_am_fn = getattr(self, "has_aftermath", None)
    get_am_fn = getattr(self, "active_aftermath", None)
    if callable(has_am_fn) and callable(get_am_fn):
        if definition.id in ("walk_to", "teleport") and has_am_fn(state, "lock_move"):
            am = get_am_fn(state, "lock_move") or {}
            reason = str(am.get("label") or "眼下走不开")
            outcome.notes.append(f"走不开（{reason}），这次移动跳过")
            await self._log_event(
                state,
                "skip",
                {"action": action.type, "note": f"滞留状态（{reason}）：取消移动"},
                outcome=outcome,
            )
            return None
        photo_act = getattr(self, "_photo_action_id", lambda: "")()
        if has_am_fn(state, "lock_photo") and definition.id in {
            x
            for x in (
                photo_act,
                "take_photo",
                "selfie",
                "photo",
                "wardrobe_take_photo",
                "wardrobe_selfie",
                "wardrobe_leg_photo",
                "photo_with_target",
                "wardrobe_try_image",
            )
            if x
        }:
            am = get_am_fn(state, "lock_photo") or {}
            reason = str(am.get("label") or "这会儿没法拍照")
            outcome.notes.append(f"没法拍照（{reason}）")
            await self._log_event(
                state,
                "skip",
                {"action": action.type, "note": f"拍照受限（{reason}）"},
                outcome=outcome,
            )
            return None
    if (
        definition.id in self.DEDUPE_ACTION_IDS
        and str(state.state) == STATE_DROWSY
        and autonomous
    ):
        # 临睡期里她自己又排了一次睡觉：那一觉已经揣在临睡期里了。
        # 再走一遍要么又排一个"睡觉"进计划（堆成四个），要么当场躺下
        # （好好的临睡期就被跳过了）——两种都不对，直接跳过并留痕。
        outcome.notes.append(
            f"她已经在临睡期里了，「{definition.name or definition.id}」这一步跳过"
        )
        await self._log_event(
            state,
            "skip",
            {
                "action": definition.id,
                "note": "已经在临睡期里（那一觉揣在临睡期里了），不再排一次",
            },
            outcome=outcome,
        )
        return None
    if definition.id in self.DEDUPE_ACTION_IDS and state.sleep_delayed:
        # 「等会儿再睡」：**不管这一路是谁推来的**（日程、大模型、被动回合）
        # 都不睡——她说好了再待一会儿。日程那条路（autonomous=False）也在这里拦下，
        # 不然 23:30 的 night_sleep 一到，答应的话就白说了。
        left = self.sleep_delay_minutes(state)
        outcome.notes.append(
            f"刚说了「等会儿再睡」（还有 {left} 分钟），这一步不睡"
        )
        await self._log_event(
            state,
            "skip",
            {
                "action": definition.id,
                "note": f"「等会儿再睡」的窗口里（还剩 {left} 分钟），这一步不睡",
            },
            outcome=outcome,
        )
        return None
    if (
        definition.id in self.DEDUPE_ACTION_IDS
        and autonomous
        and not skip_drowsy
        and int(state.world_time or 0) < int(state.no_sleep_until or 0)
    ):
        # 刚被叫醒 / 刚睡醒的保护期里她自己不再睡回去（规则决策那边本来就拦着，
        # 大模型这一路也得拦）——不然"叫醒她"等于没叫，精力满满也一直躺着。
        left = max(
            0,
            int(
                (int(state.no_sleep_until) - int(state.world_time))
                * self.tick_seconds
                // 60
            ),
        )
        outcome.notes.append(
            f"刚醒没多久（还有 {left} 分钟保护期），这次不睡"
        )
        await self._log_event(
            state,
            "skip",
            {
                "action": definition.id,
                "note": f"刚醒的保护期里（还剩 {left} 分钟），这一步不睡",
            },
            outcome=outcome,
        )
        return None
    return definition


async def _prepare_step(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome,
    definition: ActionDef, action: PlannedAction, *, autonomous: bool, from_schedule: bool,
) -> bool:
    ok, reason = self._check_preconditions(state, definition)
    if not ok:
        outcome.notes.append(f"动作 {action.type} 前置条件不满足（{reason}），已跳过")
        await self._log_event(
            state,
            "skip",
            {"action": action.type, "note": f"「{action.type}」前置条件不满足：{reason}"},
            outcome=outcome,
        )
        return False
    if definition.llm_level == "tool":
        # 主模型只给了"想干什么"，参数交给辅助模型按工具定义补全
        if not await self._prepare_tool_action(
            state, definition, action, outcome
        ):
            return False
    if self._is_slow_action(definition):
        # 「等我两分钟～」这类排在慢动作前面说的话：先发出去，再去做这件慢事
        await self._flush_say(outcome)
    if (
        autonomous
        and not from_schedule
        and action.target
        and str(getattr(definition, "target_type", "")) == "user"
        and bool(getattr(self.world.profile, "enabled", True))
    ):
        # 她**主动**对某个人做事（抱抱、戳一戳这些）受"这一级每天最多主动找他几次"限制：
        # 陌生 / 客气级别是 0 次（不主动动手），越亲近额度越大。
        view = self.profiles.view(state.session_id, action.target)
        left = self.profiles.proactive_quota_left(state.session_id, action.target)
        if left <= 0:
            cap = getattr(getattr(view, "level", None), "proactive_per_day", 0)
            outcome.notes.append(
                f"主动找 {action.target} 的次数今天用完了（这一级最多 {cap} 次），跳过这一步"
            )
            await self._log_event(
                state,
                "skip",
                {
                    "action": action.type,
                    "note": f"主动找 {action.target} 的今日额度用完了（这一级 {cap} 次）",
                },
                outcome=outcome,
            )
            return False
        self.profiles.note_proactive(
            state.session_id, action.target, now=self._now()
        )
    return True


async def _queue_after_drowsy(
    self: ActionAgentSubsystem, state: WorldState, node: NodeDef | None, outcome: TickOutcome,
    rest: list[PlannedAction], carried: list[dict[str, Any]], *, depth: int, autonomous: bool,
    from_plan: bool, allow_remote_travel: bool, from_schedule: bool, skip_drowsy: bool,
) -> None:
    # 这一步没真做，被揣进临睡期了：得从计划里划掉，否则醒来还会再做一遍。
    # 同一串里排在它后面的动作接在睡觉之后，等她睡下再继续。
    #
    # 但"说话"是瞬时动作（用户 2026-10-22 真机报的：临睡期里她回了一句
    # 「我发过去了」，这句被排到睡醒之后，对方那边整轮什么都没有）——
    # 临睡期里也要当场说完，只有真的要动手的（移动/工具/持续动作）才等。
    if from_plan:
        advance(state)
    speech = [item for item in rest if item.type in ("say", "share")]
    later = [item for item in rest if item.type not in ("say", "share")]
    if speech:
        await self._run_action_batch(
            state,
            node,
            outcome,
            speech,
            depth=depth,
            autonomous=autonomous,
            from_plan=False,
            allow_remote_travel=allow_remote_travel,
            from_schedule=from_schedule,
            skip_drowsy=skip_drowsy,
        )
    if later:
        self._queue_steps(
            state,
            outcome,
            later,
            carried,
            kind="" if autonomous else "reply",
            note=(
                f"她正要睡下，剩下的 {len(later)} 个动作排在她睡下之后"
            ),
        )


async def _execute_actions(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    outcome: TickOutcome,
    actions: list[PlannedAction],
    *,
    depth: int,
    autonomous: bool,
    from_plan: bool = False,
    allow_remote_travel: bool = True,
    from_schedule: bool = False,
    skip_drowsy: bool = False,
    trusted_internal: bool = False,
) -> bool:
    """执行一串动作；这一段跑着的时候，世界时钟那一拍会让开动作相关的几段。

    真正干活的在 :meth:`_run_action_batch`。这里只做"她手头这件事正在做"的登记：
    慢工具 / 慢模型会把世界状态锁让出去（见 :meth:`state_lock_yielded`），锁一空，
    世界时钟那一拍就可能挤进来推进同一个动作（把还在外面跑的持续动作收尾、把同一步
    计划再做一遍）。登记之后那一拍只走数值演化，不再驱动动作。

    这一批开始前缓存、还等着发出去的图片会按会话钉住（阶段 B4：活跃任务与待发送的
    引用不能被清理清掉），这一批不管成没成、被打断还是抛错，都在这里统一放开。
    """

    if trusted_internal:
        for action in actions:
            action._trusted_internal_action = True
    delivery = getattr(outcome, "topic_delivery", None)
    if delivery is not None and actions:
        decision = await self.db.call("get_decision", delivery.decision_id)
        await self.db.call("set_decision_status", delivery.decision_id, decision["status"],
            side_effects={f"action_batch:{depth}": "attempted"}, now=self._now())
    ref = self.media_pin_ref(state.session_id)
    executed = False
    try:
        with self.action_in_flight(state.session_id):
            executed = await self._run_action_batch(
                state,
                node,
                outcome,
                actions,
                depth=depth,
                autonomous=autonomous,
                from_plan=from_plan,
                allow_remote_travel=allow_remote_travel,
                from_schedule=from_schedule,
                skip_drowsy=skip_drowsy,
            )
        # 「等会儿」的待办（用户 m00001）：这一轮真跑完之后统一看一眼她做了没有。
        # 判定自己有 try/except（fail-soft），不会改这里的返回值，也不会挡住发送。
        await self._close_done_commitments(state, actions)
        return executed
    except Exception as exc:
        # 兜底（用户 m30124）：动作这一串里冒出来的意外以前只记一条日志，
        # 用户那边是"她说要做，然后什么都没发生"。这里先记账，再让她用自己的
        # 口吻说一句——已经说过话的那一轮不重复开口（避免一句话两遍）。
        self._log("warning", f"动作执行出错：{exc}")
        if not (outcome.live_messages or outcome.messages):
            await self._report_trouble(
                state,
                node,
                outcome,
                what="刚才那件事",
                detail=str(exc),
            )
        else:
            await self._log_event(
                state,
                "trouble",
                {"what": "动作执行", "detail": _clip_log(str(exc))},
                outcome=outcome,
            )
        return False
    finally:
        self.release_media_ref(ref)


async def _run_action_batch(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    outcome: TickOutcome,
    actions: list[PlannedAction],
    *,
    depth: int,
    autonomous: bool,
    from_plan: bool = False,
    allow_remote_travel: bool = True,
    from_schedule: bool = False,
    skip_drowsy: bool = False,
) -> bool:
    """执行一串动作。返回"有没有真的执行到至少一个"。

    ``allow_remote_travel=False`` 时不做「她想去别处做这件事」的兜底：
    日程链的地点限制由日程自己的开关决定，不能偷偷替它补一步移动。
    ``from_schedule=True``：这串动作是**用户排的日程**，不是她自己临时起意——
    「每天最多主动找他几次」那套额度只管她自己想找人，不该卡用户配好的日程。
    """

    if depth > self.world.limits.max_action_chain_depth:
        outcome.notes.append("动作链超过深度上限，已停止")
        return False
    executed = False
    max_actions = (
        max(int(self.world.limits.max_actions_per_message or 3), 4)
        if getattr(outcome, "agent_review_active", False)
        else self.world.limits.max_actions_per_message
    )
    queued_actions = list(actions)[:max_actions]
    # 先确认任务已落库，再执行本轮模型生成的接单发言。
    # 这里等的是入队，不是后台执行结果。
    if any(item.type == agent_ledger.AGENT_TASK_ACTION_ID for item in queued_actions):
        queued_actions.sort(key=lambda item: item.type != agent_ledger.AGENT_TASK_ACTION_ID)
    # A resend can fail even when the model already wrote “sent”. Check the
    # receipt before allowing that speech, including when say was listed first.
    if not outcome.agent_review_active:
        queued_actions.sort(key=lambda item: item.type != agent_ledger.SEND_ARTIFACT_ACTION_ID)
    # 进入这一轮之前她自己没做完的安排：这一轮要排队时接在它们前面，而不是把它们顶掉。
    # 正在执行计划里的某一步时要跳过那一步，否则它会做第二遍。
    existing_plan = active_plan(state)
    # 她自己那一步还握在手上：那一步既不能再排一遍（会做两遍），
    # 也不能算进"还没做完的步骤"里
    running_index = self._running_plan_index(state, existing_plan)
    if running_index is not None:
        carried = self._plan_remaining_steps(existing_plan, after=running_index)
    else:
        carried = self._plan_remaining_steps(existing_plan, skip_current=from_plan)
    # 这一批是"有人跟她说话"（被动回复）还是她自己想做什么：
    # 排队久了以后，被动回复那几句不该被"主动发言冷却"当成刷屏吞掉
    batch_kind = "" if autonomous else "reply"
    # 这一批里有没有动作把她的"手头那件事"换掉：只有那种情况才需要排队——
    # 她原来就在做的事不该拦住"说一句话"这种瞬时动作，否则对方等的是几分钟后的回话
    started_here = False
    for index, action in enumerate(queued_actions):
        if not getattr(action, '_generation_execution_id', ''):
            context = getattr(action, '_generation_topic_context', None)
            action._generation_execution_id = (f'{context.phase_id}:action:{index}' if context is not None
                else f'{outcome.operation_id or state.session_id}:action:{depth}:{index}')
        # 取消检查点：网页点了「中断动作」就在这里停下。请求是**锁外**写的，
        # 所以哪怕这一刻正握着世界状态锁（慢工具在做），她也能立刻知道要停。
        stop_reason = self._take_cancel(state) or (
            "刚刚被打断" if outcome.cancelled else ""
        )
        if stop_reason:
            await self._stop_actions_for_cancel(state, outcome, stop_reason)
            return executed
        result = await _run_builtin(self, state, outcome, action, depth=depth, autonomous=autonomous)
        if result is _Builtin.STOP:
            return executed
        if result is _Builtin.STOP_EXECUTED:
            return True
        if result is _Builtin.CONTINUE:
            executed = True
            continue
        definition = await _available_definition(
            self, state, outcome, action, autonomous=autonomous, skip_drowsy=skip_drowsy,
        )
        if definition is None:
            continue
        if not definition.available_in(state.node_id):
            # A2 兜底：她想去别处做这件事，自己又没写移动 —— 插件带她过去
            target = (
                self._nearest_node_with_action(state.node_id, definition)
                if bool(self.world.remote_action_travel) and allow_remote_travel
                else ""
            )
            if target:
                await self._travel_then_continue(
                    state,
                    outcome,
                    definition,
                    target,
                    queued_actions[index:],
                    carried=carried,
                )
                return True
            outcome.notes.append(f"动作 {action.type} 在 {state.node_id} 不可用，已跳过")
            await self._log_event(
                state,
                "skip",
                {"action": action.type, "note": f"「{action.type}」在 {state.node_id} 不可用"},
                outcome=outcome,
            )
            continue
        if not await _prepare_step(
            self, state, outcome, definition, action, autonomous=autonomous, from_schedule=from_schedule,
        ):
            continue
        before_action = state.current_action
        was_drowsy = state.state == STATE_DROWSY and bool(state.drowsy_sleep_step)
        await self._start_action(
            state,
            node,
            outcome,
            definition,
            action,
            depth,
            autonomous,
            from_plan=from_plan,
            skip_drowsy=skip_drowsy,
        )
        if state.current_action is not before_action:
            # 她手头换成了这一批里的动作：后面的才需要排队等它做完
            started_here = True
        if not was_drowsy and state.state == STATE_DROWSY and state.drowsy_sleep_step:
            await _queue_after_drowsy(
                self, state, node, outcome, queued_actions[index + 1:], carried,
                depth=depth, autonomous=autonomous, from_plan=from_plan, allow_remote_travel=allow_remote_travel,
                from_schedule=from_schedule, skip_drowsy=skip_drowsy,
            )
            return True
        if action.type != "walk_to" and state.pending_arrival:
            # 走到这儿之后紧接着就有安排（同一串动作 / 计划里的下一步）：
            # 「落地后再问一次大模型」是给"只移动、没说到了做什么"兜底的，
            # 这里已经有要做的事，就别再花一次调用
            state.pending_arrival = False
            outcome.notes.append(
                f"落地后已经有「{definition.name or definition.id}」，不再额外决策"
            )
        executed = True
        # 她开始做一个要花时间的动作时，后面的动作不能立刻抢着执行，
        # 更不能把它顶掉——转成计划，等她忙完再做。
        #
        # 「她本来就忙着」是另一回事：手上的事不是这一批开的，就不该拦住一句
        # 瞬时的话（那是对方正等着的回话，排到十几分钟后就没意义了）。
        if state.current_action is not None:
            rest = queued_actions[index + 1 :]
            if rest and started_here:
                self._queue_steps(
                    state,
                    outcome,
                    rest,
                    carried,
                    kind=batch_kind,
                    note="",
                )
                note = (
                    f"她开始「{definition.name or definition.id}」，"
                    f"剩下的 {len(rest)} 个动作排队等它做完"
                )
                if carried:
                    note += f"；原来没做完的 {len(carried)} 步接在它们后面"
                outcome.notes.append(note)
                return True
            if not rest:
                return True
            # 剩下的是她正等着的回话：这一批里继续做掉，不排队
    if not outcome.cancelled:
        # 这一批跑完了：刚好卡在最后一个动作期间点进来的取消请求没人认领，
        # 不能留到下一轮去砍她正常回话的动作（见 CANCEL_REQUEST_TTL_SECONDS）
        self.clear_cancel_request(state.session_id)
    return executed


def _is_slow_action(definition: ActionDef) -> bool:
    """这个动作会不会花上一会儿：要调工具 / 指令 / 模型，或者要持续一段时间。"""

    if str(getattr(definition, "category", "instant")) != "instant":
        return True
    return str(getattr(definition, "llm_level", "")) in ("tool", "command")


def _says_before_agent_task(actions: list[PlannedAction]) -> list[PlannedAction]:
    """把 ``say`` 挪到第一个 ``agent_task`` 之前，别的动作相对顺序不动。

    为什么只对 ``agent_task`` 这么做：它最长能跑十分钟（用户 m25774 定的预算），
    她这一轮的话就是"我这就去做"这句答应；要是模型把 ``say`` 写在它后面，
    群里会先看到产物、几秒后才听见这句话（用户 m26864 报的就是这个顺序）。
    别的慢动作不在这里动：它们最多几秒，``_flush_say`` 按原顺序发就够。
    """

    says = [item for item in actions if item.type == "say"]
    if not says:
        return actions
    first = next(
        (
            index
            for index, item in enumerate(actions)
            if item.type == agent_ledger.AGENT_TASK_ACTION_ID
        ),
        None,
    )
    if first is None:
        return actions
    head = actions[:first]
    tail = actions[first:]
    if not any(item.type == "say" for item in tail):
        return actions
    # 只动"排在任务后面"的那几句；原本就在任务前面的 say 与别的动作保持原位
    moved = [item for item in tail if item.type == "say"]
    rest = [item for item in tail if item.type != "say"]
    return [*head, *moved, *rest]


def _quote_message_for(
    self: ActionAgentSubsystem,
    state: WorldState,
    wanted: str,
    session_id: str = "",
    quote_index: Mapping[str, str] | None = None,
    decision_id: str = "",
) -> str:
    """她说要引用哪句：**只认这一批的编号**，对不上就不引用（用户 m09933）。

    以前还有两条兜底（抄几个字、按"倒数第 N 条"猜），都会引错人：
    「哈哈哈」这种能被任何一句命中，倒数第 N 条还与渲染时的编号方向相反。
    用户的决定是宁可少一个引用，也不要一个错的——所以这里只做编号查表。
    """

    text = " ".join(str(wanted or "").split())
    # 允许她把渲染里的方括号一起抄下来（"[3]" 与 "3" 都是第 3 条）
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    if not text.isdigit():
        return ""
    indexed: Mapping[str, str] = {}
    if quote_index:
        indexed = dict(quote_index)
    elif decision_id:
        stored = getattr(self, "_quote_indexes", {}) or {}
        indexed = dict(stored.get(str(decision_id)) or {})
    if not indexed:
        return ""
    number = text.lstrip("0") or "0"
    return str(indexed.get(number) or indexed.get(text) or "").strip()


async def _flush_say(self: ActionAgentSubsystem, outcome: TickOutcome) -> None:
    """慢动作开始前，把她已经说出口的话**当场发出去**。

    没有这一步，「坐好等我两分钟～」会等整段检索（含读正文、补查）跑完，
    和结果一起冒出来——群里看起来就是她半天不吭声、然后一口气说三句。
    发出去的那几句记进 ``live_messages``：收尾只发剩下的，日志与聊天记录里算她说过话。
    ``say`` 排在慢动作后面（本来就是"做完再说"）时不受影响。
    """

    # Terminal review speech must reach the sealed outbox as a single batch.
    # A live flush before a tool could otherwise lose a failed/unknown segment.
    if outcome.agent_report_id or self.say_sink is None or not outcome.messages:
        return
    lines = outcome.take_messages()
    sent_count = 0
    bindings = outcome.pending_speech_bindings.pop(outcome.session_id, [])
    if outcome.requires_generation_bindings and len(bindings) != len(lines):
        raise ValueError('required live generation bindings lost')
    for position, line in enumerate(lines):
        # 用户 m08857：即时发言也是"还没发出去的话"——准备这几句的这段时间里有人
        # 说了新话，剩下的就先别发了（已经发出去的那几句收不回来，照常记账）。
        if str(outcome.speech_kind or "") != "reply" and self.new_request_since(
            outcome.session_id, float(outcome.round_started_at or 0.0)
        ):
            rest = lines[position:]
            if rest:
                outcome.notes.append("有人刚说了新的话，后半截即时发言没发")
                self._log("info", f"[virtual_world] 新消息到了，剩下 {len(rest)} 句即时发言作废")
            break
        binding = bindings[position] if position < len(bindings) else None
        if binding is not None:
            try:
                receipt = await self.send_generated_speech(binding,
                    sender=lambda: self.say_sink(outcome.home(), line))
                if receipt:
                    outcome.live_messages.append(line)
                    outcome.confirmed_live_receipts.append(receipt)
                    outcome.confirmed_live_records.append({'segment_id': binding.segment_id + ':0',
                        'target': binding.target_session_id, 'text': line, 'receipt': receipt, 'durable': True})
            except Exception as exc:
                self._log('warning', f'phase 即时发送或回执持久化失败，保留原段：{exc}')
            # The durable identity owns both failed and uncertain attempts.
            # Never copy the line into a fresh deferred identity.
            sent_count += 1
            continue
        attempted = False
        try:
            delivery = getattr(outcome, "topic_delivery", None)
            if delivery is not None:
                index = getattr(outcome, "live_segment_counter", 0)
                outcome.live_segment_counter = index + 1
                prefix = f"{delivery.decision_id}:live:{index}"
                frozen = await self.prepare_topic_reply(delivery, outcome.home(), [line], segment_prefix=prefix)
                receipt = SendReceipt(target=outcome.home(), status=SEND_FAILED)
                if frozen and await self.db.call("begin_segment_send", f"{prefix}:0", now=self._now()):
                    attempted = True
                    try:
                        receipt = as_receipt(await self.say_sink(outcome.home(), line), target=outcome.home())
                    except Exception as exc:
                        receipt = SendReceipt(target=outcome.home(), status=SEND_UNKNOWN if isinstance(exc, (TimeoutError, ConnectionError)) else SEND_FAILED)
                    await self.record_topic_reply_receipt(delivery, outcome.home(), frozen, receipt, segment_prefix=prefix, finish=False)
                if attempted and not receipt:
                    # Retain the original failed/unknown segment for recovery, never copy it.
                    sent_count += 1
                    continue
                sent = bool(receipt)
            else:
                receipt = as_receipt(await self.say_sink(outcome.home(), line), target=outcome.home())
                sent = bool(receipt)
        except Exception as exc:
            self._log("debug", f"即时发言失败：{exc}")
            if attempted:
                sent_count += 1
                continue
            sent = False
        if not sent:
            # 发不出去（会话没配 / 平台在冷却里）：从这里开始都留到收尾一起发，别丢
            break
        outcome.live_messages.append(line)
        outcome.confirmed_live_receipts.append(receipt)
        outcome.confirmed_live_records.append({'segment_id': f'{prefix}:0' if delivery is not None else self.capture_code('trusted-live'),
            'target': outcome.home(), 'text': line, 'receipt': receipt, 'durable': delivery is not None})
        sent_count += 1
    if sent_count >= len(lines):
        return
    outcome.messages = lines[sent_count:]
    outcome.pending_speech_bindings[outcome.session_id] = bindings[sent_count:]
    # 回显的位置是"排在第几句之后"：前面几句已经当场发出去了，位置整体往前挪
    outcome.debug_positions = [
        max(0, int(position) - sent_count) for position in outcome.debug_positions
    ]


async def _travel_then_continue(
    self: ActionAgentSubsystem,
    state: WorldState,
    outcome: TickOutcome,
    definition: ActionDef,
    target_node: str,
    pending: list[PlannedAction],
    *,
    carried: list[dict[str, Any]] | None = None,
) -> None:
    """她想去别处做某件事、自己又没写移动：先送她过去，剩下的排进计划。

    与规则决策器里的「先走再做」是同一套逻辑，只是这里替大模型补上那一步。
    """

    outcome.notes.append(
        f"她想做「{definition.name or definition.id}」，但当前地点做不了，"
        f"先带她去{self._node_name(target_node)}"
    )
    outcome.auto_travel.append(target_node)
    # 她把"说一句"排在移动后面时，这一轮会一个字都不发、还会被判定成接管失败。
    # 瞬时动作不占时间，先执行掉——用户立刻看到回应，剩下的等走过去再做。
    # 只有当前地点就做得成的才算：要换地方才做得成的那一步正是"为什么先走过去"。
    instant = []
    for item in pending:
        candidate = self.world.action_map().get(item.type)
        if candidate is None or candidate.category != "instant":
            continue
        if candidate.available_in(state.node_id):
            instant.append(item)
    for item in instant:
        await self._start_action(
            state,
            self.node(state.node_id),
            outcome,
            self.world.action_map()[item.type],
            item,
            0,
            False,
        )
    pending = [item for item in pending if item not in instant]
    if not pending:
        return
    tail = carried if carried is not None else self._plan_remaining_steps(active_plan(state))
    steps, dropped = self._dedupe_queued_steps(
        [self._step_payload(item, outcome.home()) for item in pending], tail
    )
    if dropped:
        outcome.notes.append(f"「睡觉」这一类动作已经排过了，重复的 {dropped} 步丢掉")
    if not steps:
        return
    await self._log_event(
        state,
        "plan",
        {
            "reason": f"为了做「{definition.name or definition.id}」先移动过去",
            "source": "auto_travel",
            "steps": [{"action": item.get("action")} for item in steps],
        },
        outcome=outcome,
    )
    walk = PlannedAction(type="walk_to", target_node=target_node)
    await self._start_action(
        state, self.node(state.node_id), outcome, self.world.action_map()["walk_to"],
        walk, 0, False,
    )
    if state.current_action is None:
        return
    # 她自己原来没做完的安排接在后面：主人这一轮的要求先做，再回去做她自己的事
    state.current_plan = create_plan(
        steps=steps + tail,
        world_time=state.world_time,
        valid_for=self.world.limits.plan_valid_duration,
        reason=f"到了{self._node_name(target_node)}之后要做的事",
        source="auto_travel",
    )


def _node_name(self: ActionAgentSubsystem, node_id: str) -> str:
    node = self.node(node_id)
    return (node.name or node.id) if node else node_id


def _check_preconditions(self: ActionAgentSubsystem, state: WorldState, definition: ActionDef) -> tuple[bool, str]:
    pre = definition.preconditions
    if pre.not_state and state.state in pre.not_state:
        return False, f"不能在 {state.state} 状态执行"
    if pre.min_energy is not None and state.energy < pre.min_energy:
        return False, "精力不足"
    return True, ""
