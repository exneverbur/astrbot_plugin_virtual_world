"""自主决策：场景上下文、规则与模型选项、计划提交和推进、自主发言。由 TickScheduleSubsystem 共享引擎状态。"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict
from typing import Any, Mapping

from ..action_selection import (
    PURPOSE_TEXT,
    build_candidates as build_action_candidates,
    filter_eligible as filter_action_candidates,
    layer_view as action_layer_view,
    reselect_once as reselect_action_once,
    select_from_view as select_action_from_view,
)
from .. import idle_activity as idle_pool
from ..events import parse_json_object
from ..generation_topics import GenerationTopicContext, bind_generation_actions
from ..json_actions import PlannedAction, parse_messages, parse_plan_payload
from .. import memory_supersede
from ..memory_v2.associative_recall import build_proactive_query
from ..models import NodeDef
from ..pathfinding import find_path, travel_cost
from ..planner import active_plan, advance, create_plan, peek_step
from ..prompt import REPLY_BATCH_LINE_CHARS, period_of
from ..state import STATE_DROWSY, STATE_IDLE, WorldState, chat_item_is_fresh
from ._base import (
    IDLE_SKIP_REASONS,
    IDLE_SKIP_THROTTLE_SECONDS,
    LAYERED_COMMAND_EVENT_KINDS,
    LAYERED_SKIP_ACTIONS,
    TickOutcome,
    _clip_text,
    is_solo_action,
)


class AutonomousDecisionMixin:
    """自主决策：场景上下文、规则与模型选项、计划提交和推进、自主发言。"""

    async def _autonomous_system_prompt(
        self,
        state: WorldState,
        *,
        home: str,
        say_limit: int,
        style_text: str,
        blocked_actions: set[str],
        persona_text: str,
        extra_notes: list[str] | None = None,
        agent_actions_override: set[str] | None = None,
    ) -> str:
        """「她主动开口」那一套系统提示词（续说 / 追问共用一份）。

        抽出来的目的只有一个：追问以前走的是另写的小提示词，没有 人设 / 状态 /
        最近聊天，写出来不像她（用户 m28852）。现在两条路用**同一份**，差别只在
        用户提示词里那段现场说明。
        """

        # 旧槽升级（VW-T19）：追问 / 续说不经过 tick，也保证她看到的是结构化进度，
        # 而不是一句得自己猜集数的旧话（幂等，升级过就跳过）。
        await self._upgrade_serial_slots(state)
        # 上一拍有句话没送到：续说 / 追问这一轮也告诉她（取走即清，同一条只说一次）
        miss = self._take_delivery_miss_note(state)
        notes = ([miss] if miss else []) + list(extra_notes or [])
        recent_chat = self.chat_window(state, home)
        proactive_q, focus_uid = build_proactive_query(recent_chat)
        recalled_memories, _ = await self.recall_memories_for_reply(
            session_id=state.session_id,
            persona_id="",
            node_id=state.node_id,
            focus_user=focus_uid,
            query=proactive_q,
            limit=3,
            exclude_action_scenes=True,
            include_superseded=memory_supersede.wants_history(proactive_q),
            now=self._now(),
            source="followup",
        )
        return self.prompts.build_autonomous_system_prompt(
            persona_text=persona_text,
            state=state,
            node=self.node(state.node_id),
            available_tools=self.available_tools(),
            memories=recalled_memories,
            engagement_hint=self.engagement.hint(state),
            max_messages=say_limit,
            # 取窗口的会话必须**和 current_session 是同一个**：不然这里按代表会话
            # 的额度取（目标会话的话被挤进"别处听到的"），她续说时聊的根本不是
            # 自己刚在说话的那个地方，已回应过的历史也补不齐。
            recent_chat=recent_chat,
            reasoning=True,
            style_block=style_text,
            **self._stable_prompt_kwargs(
                state,
                current_session=home,
                blocked_actions=blocked_actions,
                agent_actions_override=agent_actions_override,
            ),
            # 她此刻是在哪个会话里说话：这里/别处的划分、水位线都按它算
            current_session=home,
            session_labels=self.session_labels(state),
            profile_text=self.profile_block(state),
            extra_notes=notes,
            # 用户 m21391：续说/追问也是每拍都在变的调用，处境放 user，
            # system 里只留不动的部分；调用方把 last_runtime_block 拼到 user 前。
            runtime_in_user=True,
            **await self.runtime_notes(
                state.session_id,
                situation=self._skill_situation(state),
                path="tick",
            ),
        )

    async def _tick_plan(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        *,
        depth: int,
        allow_drowsy: bool = False,
    ) -> None:
        if depth > self.world.limits.max_action_chain_depth:
            return
        if state.state == STATE_DROWSY and not allow_drowsy:
            # 临睡期里计划不推进：她正打着盹，"睡觉"那一步已经揣在手里了，
            # 这时候放计划往前走就等于当晚没打盹——下一拍又直接躺下了。
            return
        if state.current_action is not None:
            return
        await self._expire_plan(state)
        step = peek_step(state)
        if step is None:
            return
        if step.get('status') == 'blocked_generation_authority':
            return
        action = self._step_to_action(step)
        phase_id = str(step.get('generation_phase_id') or '')
        trusted_registration = await self.db.call('kv_get', f"plan-execution:{step.get('generation_execution_id', '')}")
        trusted_internal = (isinstance(trusted_registration, dict)
            and trusted_registration.get('trusted_internal') is True
            and self._immutable_plan_step(trusted_registration.get('step', {})) == self._immutable_plan_step(step))
        if not phase_id and not trusted_internal and str((active_plan(state) or {}).get('source') or '') in {'llm', 'pending', 'auto_travel'} and (action.messages or action.type in {'say', 'share'}):
            step['status'] = 'blocked_generation_authority'
            outcome.notes.append('模型计划缺失原始生成权限，等待重新生成')
            return
        if phase_id:
            frozen = await self.db.call('kv_get', f'generation-phase:{phase_id}')
            if not isinstance(frozen, dict) or frozen.get('phase_id') != phase_id:
                step['status'] = 'blocked_generation_authority'
                outcome.notes.append('计划生成身份缺失，拒绝复用其它轮权限')
                return
            try:
                context = GenerationTopicContext.capture(phase_id=frozen['phase_id'],
                    decision_id=frozen['decision_id'], origin_session_id=frozen['origin_session_id'],
                    generated_at=frozen['generated_at'], topics=json.loads(frozen['topics_json']),
                    sources=json.loads(frozen['sources_json']), communicative_act=frozen['communicative_act'],
                    request_event_id=frozen.get('request_event_id', ''), request_text=frozen.get('request_text', ''),
                    input_event_ids=frozen.get('input_event_ids', ()))
                decision = await self.db.call('get_decision', context.decision_id)
                # 落点可能被主动路径改过（`retarget_plan` 会留 `retargeted_from`）：
                # 那一句仍然是在原来那个 scope 里生成的，权限就按原落点算，
                # 只是投递到解析出来的会话去——不然"想他"这类话一律被判死、一个字也发不出去。
                step_home = str(step.get('session') or outcome.session_id)
                origin_home = str(step.get('retargeted_from') or step_home)
                same_scope = (self.topic_scope(step_home) == decision.get('scope_id')) if decision else False
                origin_scope_ok = (bool(step.get('retargeted_from'))
                    and self.topic_scope(origin_home) == (decision.get('scope_id') if decision else ''))
                valid = (decision and decision.get('session_id') == context.origin_session_id
                    and decision.get('scope_id') == self.topic_scope(context.origin_session_id)
                    and (same_scope or origin_scope_ok)
                    and set(context.input_event_ids).issubset({str(row['event_id']) for row in decision.get('inputs', [])}))
            except (ValueError, TypeError, KeyError):
                valid = False
            if not valid:
                step['status'] = 'blocked_generation_authority'
                outcome.notes.append('计划生成身份不属于原始处理批次')
                return
            # Persisted planned speech retains its own original decision and phase.
            bind_generation_actions([action], context)
            execution_id = str(step.get('generation_execution_id') or '')
            registration = await self.db.call('kv_get', f'plan-execution:{execution_id}') if execution_id else None
            if not registration or registration.get('phase_id') != context.phase_id or self._immutable_plan_step(registration.get('step', {})) != self._immutable_plan_step(step):
                step['status'] = 'blocked_generation_authority'
                outcome.notes.append('计划执行身份未由产品持久登记')
                return
            try:
                child = await self.db.call('begin_decision', execution_id,
                    scope_id=decision['scope_id'], session_id=context.origin_session_id, event_ids=[],
                    config_version=registration['config_version'], now=self._now())
            except ValueError as exc:
                step['status'] = 'blocked_generation_authority'
                outcome.notes.append(f'计划执行权限失效：{exc}')
                return
            association = {'execution_id': execution_id, 'authority_decision_id': context.decision_id, 'generation_phase_id': context.phase_id}
            if child.get('side_effects') and child['side_effects'] != association:
                step['status'] = 'blocked_generation_authority'
                return
            await self.db.call('finish_decision', execution_id, child['status'],
                side_effects=association, now=self._now())
            action._delivery_decision_id = execution_id
            action._generation_execution_id = execution_id
        step_home = str(step.get("session") or "")
        previous_home = outcome.speech_home
        # 和 `_finish_action` 同一口径：这一步的落点只在做这一步期间有效，
        # 做完把会话/锁定/广播一并还原，别让下一步或这一轮收尾按它发（用户 m11361）。
        previous_session = outcome.session_id
        previous_locked = list(outcome.locked_targets or [])
        previous_broadcast = list(outcome.broadcast_targets or [])
        if step_home:
            outcome.speech_home = step_home
        if step.get("locked_targets"):
            outcome.locked_targets = list(step["locked_targets"])
            outcome.broadcast_targets = list(step.get("broadcast_targets") or [])
            outcome.session_id = step_home or outcome.session_id
        if str(step.get("kind") or "") == "reply":
            # 这一句是当时有人跟她说话时排下的：轮到时按"回话"发，不算她主动开口
            outcome.speech_kind = "reply"
        if str(action.type or "") in {"say", "share"} and not action.messages:
            # ①（自主流）：这一步真轮到了，再用一段短提示词单独生成这一句。
            # 拿不到台词**不跳过这一步**：交回原有执行路径，它自己知道怎么补
            # （少说一句可以，少做一步不行）。
            lines_now = await self._autonomous_line(state, node, action, outcome)
            if lines_now:
                action.messages = lines_now
        executed = await self._execute_actions(
            state,
            node,
            outcome,
            [action],
            depth=depth,
            autonomous=True,
            from_plan=True,
            # 日程排下来的步骤同样不算"她自己想找他"
            from_schedule=str((active_plan(state) or {}).get("source") or "") == "schedule",
        )
        outcome.speech_home = previous_home
        outcome.session_id = previous_session
        outcome.locked_targets = previous_locked
        outcome.broadcast_targets = previous_broadcast
        if not executed:
            # 这一步被跳过了（地点/前置条件/缺工具…）。不推进的话它会每个 tick 重试一次。
            outcome.notes.append(f"计划里的「{action.type}」没做成，跳过这一步")
            advance(state)

    async def maybe_decide(
        self, session_id: str, *, force: bool = False
    ) -> TickOutcome | None:
        """决策器评估：规则优先，必要时（低频抽样）才问 LLM。

        ``force=True``（编辑器里手动点"触发决策"）会跳过间隔节流，
        但仍然尊重"她正在忙 / 在睡觉"这些硬条件——只是不再静默吞掉。
        """

        if not self.is_enabled(session_id):
            return None
        if self.action_busy(session_id):
            # 她手头那件事正在做（动作轮里的慢工具让出了锁，见 state_lock_yielded）：
            # 这一拍别再另起一件事——两个动作批次同时改 current_action 会互相踩。
            # 放在限流之前：这一拍跳过了，下一拍（不用等一个间隔）就该重新评估。
            return None
        now = self._now()
        # 节流按"这一整个她"算，不按会话：同一个组的几个会话共用一个她
        pace_key = self.state_key(session_id)
        last = self._last_decider_at.get(pace_key, 0.0)
        if not force and now - last < self.decider_interval:
            return None
        self._last_decider_at[pace_key] = now

        outcome = TickOutcome(session_id=session_id)
        outcome.place = session_id
        # 本轮起点：写库失败的提示只认「这一轮」的失败（见 notify_write_failure）；
        # 这一轮也要记"新发起了一次请求"，好让她别处还没发出去的旧台词作废（用户 m09264）。
        outcome.round_started_at = self.note_new_request(session_id)
        pushed = False
        async with self.session_state(session_id) as state:
            echo_marker = await self._event_marker(state)
            node = self.node(state.node_id) or self.node(self.default_node_id())
            if state.current_action is not None or active_plan(state) is not None:
                return None
            if state.is_sleeping or state.state == STATE_DROWSY:
                return None
            # 这一组的主会话可能根本收不到她的话（线上那回：组主页挂在 WebUI 测试私聊上，
            # 25 段主动开口全进了那儿，主人一条没收到）。开口之前先把"他现在在哪个会话"
            # 解析出来，让这一轮的生成权限、谈资范围和投递落点都以那儿为准——
            # 生成完再改道会被 `prepare_topic_reply` 的 scope 校验判死（见 2026-10-26 事故）。
            if not self.delivery_usable(outcome.session_id):
                home = await self.resolve_proactive_target(
                    state,
                    outcome,
                    path="tick_home",
                    person=self.last_speaker_id(state),
                    fallback=session_id,
                    allow_fallback=False,
                )
                if home:
                    outcome.session_id = home
                # 解析不出来也不在这里拦：miss_push / follow_up 还会按"那个人"再解析一次；
                # 真到投递那一步还没有能收的地方，`_deliver` 会拦下并写 delivery_skipped。
            # 生理兜底优先：不开口的规则睡觉（困意/深夜低精力）不受发言冷却与每小时自主上限阻挡。
            sleep_plan = self.decider.rule_plan(
                state,
                group_chatting=False,
                interject_allowed=False,
                deterministic_only=True,
            )
            if sleep_plan is not None and not self.plan_speaks(sleep_plan):
                await self._commit_plan(state, node, outcome, sleep_plan, session_id)
            else:
                # T20：冷却期不该连「一个人找点事做」一起拦——池子里只有不冲人开口的
                # 动作（见 ``is_solo_action``），做这些不会变成变相搭话。先把独处活动
                # 试完；池子没备好（返回 False）就照原样走 engagement 分支，行为不变。
                solo = await self._idle_during_cooldown(state, node, outcome, session_id)
                if solo:
                    # 已经按正常落地路径排好这一拍，不再走 engagement 分支。
                    pass
                elif not self.engagement.can_speak(state):
                    outcome.notes.append("处于冷却期，跳过自主行为")
                elif not self._within_hourly_limit(state):
                    outcome.notes.append("达到每小时自主行为上限")
                else:
                    # 长期低落会关掉「想被注意到」这条动机（带最小关闭时长）
                    self._refresh_interject_closed(state)
                    # 先看"是不是想他想得不行了"：软推她自己去找他一次（在哪说由她决定）
                    pushed = await self._maybe_miss_push(state, node, outcome, session_id)
                    if not pushed:
                        # 想被碰一碰：同样是"交给她自己决定"，但要排在"想他"后面
                        pushed = await self._maybe_desire_push(
                            state, node, outcome, session_id
                        )
                    if not pushed:
                        await self._decide_normally(state, node, outcome, session_id)
            if not (outcome.messages or outcome.routed or outcome.live_messages
                    or outcome.debug_messages or outcome.narration):
                # ③（自主流）：空拍必须留下原因，不然"这一拍为什么没说"查不出来。
                # 但「规则和抽样都没选出要做的事」是**正常作息**——一天里大部分拍都
                # 是它，逐拍记一条只会把时间线刷满（用户 2026-10-29：能不能不显示）。
                # 这类常规空拍只在内存里计数，留给调试用；真正值得看一眼的
                # （冷却、上限、没落点、动作没做成…）才落事件。
                reason = self._idle_reason(outcome)
                self._idle_counts[reason] = self._idle_counts.get(reason, 0) + 1
                if reason not in self.QUIET_IDLE_REASONS:
                    outcome.notes.append(f"这一拍没开口：{reason}")
                    await self._log_event(
                        state, "autonomy_idle",
                        {"reason": reason, "notes": [str(n) for n in outcome.notes[-3:]]},
                        outcome=outcome,
                    )
            await self._echo_events_since(state, outcome, echo_marker)
        # 发消息这件事必须在**出锁之后**做：_deliver 自己还要拿这把会话锁
        if outcome.narration:
            # ④（自主流）：这一拍还有别的话，旁白并进第一句，不单独成条
            if outcome.messages:
                outcome.messages[0] = f"{outcome.narration}{outcome.messages[0]}"
            elif outcome.routed:
                first = next(iter(outcome.routed))
                if outcome.routed[first]:
                    outcome.routed[first][0] = f"{outcome.narration}{outcome.routed[first][0]}"
            elif not outcome.live_messages:
                outcome.add_speech(outcome.narration, outcome.narration_target)
            outcome.narration = ""
        if (
            outcome.messages
            or outcome.routed
            or outcome.images
            or outcome.routed_images
            or outcome.live_messages
            or outcome.debug_messages
        ):
            await self._deliver(outcome)
        return outcome

    def _idle_reason(self, outcome: TickOutcome) -> str:
        """③（自主流）：把"这一拍为什么没说"归到一个可数的原因上。"""

        text = " ".join(str(note) for note in outcome.notes)
        for marker, reason in self._IDLE_REASON_MARKERS:
            if marker in text:
                return reason
        if not outcome.notes:
            return "规则和抽样都没选出这一拍要做的事"
        return "这一拍只做了不需要开口的事"

    async def _decide_normally(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        session_id: str,
    ) -> None:
        """没被软推打断时的常规自主决策（规则优先，低频抽样才问 LLM）。"""

        # 「她想插话但被拦住」按闸门分类计数：单看频率数字没法知道是谁在限流
        gate = self.interject_gate(state)
        group_chatting = self.group_is_chatting(state)
        wants_interject = group_chatting and float(
            state.loneliness
        ) >= float(self.world.decider.interject_threshold)
        if wants_interject:
            self._count_interject_gate(state, gate)
        # 阶段 D 开着的时候，规则只负责"非做不可"的那两层（插话 / 睡觉），
        # 剩下的软候选交回分层抽样——规则留着当候选生产器，不再替她掷骰。
        layered = self.action_selection_enabled()
        # T20「无聊上网池」：闲且无聊到一定程度时，先看动作自己声明的那些候选
        # （``idle_activity``）。它只认字段、不认 id，有扩展声明就自动进池子。
        # 池子先于软规则，但排在"非做不可"（插话 / 睡觉）后面——所以这一拍规则只
        # 走 deterministic 那两层；池子空的时候再把软规则照原样问一遍。
        idle_ready = self._idle_online_ready(state)
        plan = self.decider.rule_plan(
            state,
            group_chatting=group_chatting,
            interject_allowed=gate == "",
            deterministic_only=layered or idle_ready,
        )
        chosen = None
        if plan is None and idle_ready:
            plan, chosen = await self._idle_online_plan(
                state, node, session_id, gate=gate
            )
        if plan is None and idle_ready and not layered:
            plan = self.decider.rule_plan(
                state,
                group_chatting=group_chatting,
                interject_allowed=gate == "",
                deterministic_only=False,
            )
        if plan is None and layered:
            plan, chosen = await self._layered_action_plan(
                state, node, session_id, gate=gate
            )
        # 要不要交给大模型，由「决策意愿」算出的概率决定；
        # 规则决策不受影响（plan 非空且非分层抽样候选时），命中就直接执行，不被大模型覆盖。
        if (plan is None or chosen is not None) and self.decider.should_ask_llm(state):
            hint = self._selection_refine_hint(chosen) if chosen is not None else ""
            llm_plan = await self._ask_llm_for_plan(state, node, outcome, hint=hint)
            if llm_plan is not None and chosen is not None and not self._refine_keeps_direction(
                llm_plan, chosen
            ):
                # D4：细化可以改说法、改参数、改去哪儿，但不许把方向整个换掉——
                # 那样就退回到"规则/抽样决定的被无约束的模型计划覆盖"了。
                outcome.notes.append("大模型想换掉刚选定的方向，这一步仍按抽中的来")
                await self._log_event(
                    state,
                    "selection",
                    {
                        "note": "细化被拒：换掉了抽中的动作",
                        "chosen": str(getattr(chosen, "candidate_id", "") or ""),
                        "attempt": [
                            str(step.get("action") or "")
                            for step in (llm_plan.get("steps") or [])
                            if isinstance(step, dict)
                        ],
                    },
                    outcome=outcome,
                )
            else:
                plan = llm_plan or plan
        if plan is not None and self.plan_speaks(plan):
            # 刚被搭话、她也回过了：这段时间别主动开口，免得跟被动回复挤在一起
            if self.conversation_active(state):
                outcome.notes.append("刚回过话，这轮不主动搭话")
                await self._log_event(
                    state,
                    "engagement",
                    {"reason": "刚回过话，跳过主动发言"},
                )
                plan = None
        if plan is not None:
            await self._commit_plan(state, node, outcome, plan, session_id)

    async def _commit_plan(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        plan: dict[str, Any],
        session_id: str,
    ) -> None:
        """把定下来的计划挂到状态上并推进第一步（规则层 / 无聊池 / 分层共用）。

        抽出来是为了让"冷却期也做独处活动"走**同一条**落地路径：目的地解析、
        发给谁、记账、推进第一步都在这里，独处活动不会因为绕过冷却而少做一半。
        """

        # 「换个地方发呆」「出门走走」这两条：去哪由大模型说一句（用户 m26298）。
        # 放在真正排队之前——已经点了「中断动作」的那一拍不必问：这一批马上就会停。
        if not self.cancel_pending(state.session_id):
            plan = await self._resolve_llm_destination(state, plan, outcome)
        # 她想说给谁：她自己在计划里挑了一个会话就发那儿；没挑就按动机定——
        # 「因为别人在说话所以她想接一句」要落在**那个说话的会话**，
        # 其余情况落在这一次是在哪儿决定的。
        chosen = self.plan_send_to(state, plan)
        fallback = self._plan_home_for(state, plan, session_id)
        # 用户 m11608：规则排的拍（好奇去查一查、无聊发呆…）以前落点定死在"这一拍在哪儿"，
        # 她连"发给谁"都没有选项。落点仍要在生成之前定死（见 _freeze_plan_target 的
        # 注释），所以在这里先问一句：这句话她想说给哪个会话；问不出来就按动机兜底。
        if (
            not chosen
            and str(plan.get("source") or "") != "llm"
            and self._plan_may_speak(state, plan)
            and not self.cancel_pending(state.session_id)
        ):
            fallback = await self._plan_home_offer(
                state, outcome, plan, fallback=fallback
            )
        frozen = self._freeze_plan_target(state, outcome, plan, fallback=fallback)
        # 组主页是 WebUI 测试会话时，她自己说了什么也不能落那儿（线上那回主人一条
        # 都收不到）。她/他指得出真能收的地方就改道，指不出来才留在原地并留一条痕。
        target = await self.resolve_proactive_target(
            state,
            outcome,
            path="commit_plan",
            chosen=chosen,
            fallback=fallback,
            allow_fallback=True,
        )
        if not target:
            outcome.notes.append("这一轮没说：找不到一个真能收到的会话")
            await self.note_delivery_skipped(
                state,
                outcome,
                path="commit_plan",
                chosen=chosen,
                fallback=fallback,
            )
            return
        self.retarget_plan(plan, frozen, target)
        outcome.session_id = target
        await self._apply_plan(state, node, outcome, plan)
        self._count_autonomous(state)
        await self._tick_plan(state, node, outcome, depth=0)

    async def _idle_during_cooldown(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        session_id: str,
    ) -> bool:
        """冷却期里先试一把「一个人找点事做」；真做成了返回 True。

        为什么能绕过冷却：``engagement`` 的冷却拦的是「她一直主动说话、没人回应」，
        不该连「她一个人找点事做」一起拦——池子里只有不冲人开口的动作（见
        :func:`is_solo_action`），做这些事不会变成变相搭话。池子没备好（没声明 /
        全在冷却 / 无聊不够）就返回 False，让调用方照原样走 engagement 分支。
        """

        if self.engagement.can_speak(state):
            return False
        # 回滚点：``world.boredom_online.during_cooldown=false`` 就回到旧行为——
        # 冷却期什么都不做，池子只在正常决策里出现（其余部分不受影响）。
        section = getattr(self.world, "boredom_online", None)
        if section is not None and not bool(
            getattr(section, "during_cooldown", True)
        ):
            return False
        if not self._idle_online_ready(state):
            return False
        try:
            plan, _chosen = await self._idle_online_plan(
                state, node, session_id, gate=self.interject_gate(state)
            )
        except Exception as exc:  # 池子出什么岔子都不能挡住这一轮决策
            self._log("debug", f"冷却期无聊池尝试失败：{exc}")
            return False
        if plan is None:
            return False
        if self.plan_speaks(plan):
            # 兜底：真抽到"对人开口"的计划也不在冷却里发，留一条痕就交给原分支。
            await self._idle_skip(state, session_id, "gated")
            return False
        await self._commit_plan(state, node, outcome, plan, session_id)
        return True

    def _destination_options(self, state: WorldState, kind: str) -> list[dict[str, str]]:
        """这条动机现在能去哪些地方（含到了那儿做什么），只列走得到的。

        - ``wander``：能发呆的地方（跟 ``Decider._pick_idle_node`` 同一口径）
        - ``outdoor``：家以外、到了真有事可做的地点（跟 ``_pick_outdoor_node`` 同一口径）
        """

        graph = self.world.adjacent()
        rows: list[dict[str, str]] = []
        for item in self.world.nodes:
            if item.id == state.node_id:
                continue
            if find_path(graph, state.node_id, item.id) is None:
                continue
            if kind == "outdoor" and self.world.is_home_zone(item.id):
                continue
            usable = [
                action
                for action in self.world.actions_in(item.id)
                if bool(getattr(action, "enabled", True))
                and str(getattr(action, "scope", "")) == "node"
            ]
            if kind == "wander":
                if not any(action.id == "stare" for action in usable):
                    continue
                rows.append({"node": item.id, "name": item.name, "action": "stare"})
                continue
            if not usable:
                continue
            action = usable[0]
            rows.append({"node": item.id, "name": item.name, "action": action.id})
        return rows

    async def _resolve_llm_destination(
        self, state: WorldState, plan: dict[str, Any], outcome: TickOutcome
    ) -> dict[str, Any]:
        """计划上挂着 ``llm_dest`` 时，问一次模型"去哪"，然后把步骤换成那一条。

        问不出来（没模型 / 答的不是候选 / 路上不通）就**原样用规则挑的兜底**，
        并在 ``outcome.notes`` 里写清为什么——不悄悄换掉她的目的地。
        """

        marker = plan.get("llm_dest") if isinstance(plan, dict) else None
        if not isinstance(marker, dict):
            return plan
        kind = str(marker.get("kind") or "")
        why = str(marker.get("why") or "")
        options = self._destination_options(state, kind)
        if not options:
            return plan
        picked: dict[str, str] | None = None
        replied = ""
        if self.llm is not None:
            system = (
                "你在替「虚拟世界」里的一个角色决定下一步去哪。"
                "只回一个 JSON：{\"node\": \"<地点 id>\"}，不要解释、不要加别的键。"
            )
            listing = "\n".join(
                f"- {row['node']}（{row['name']}｜到了可以做 {row['action']}）"
                for row in options
            )
            here = self.node(state.node_id)
            prompt = (
                f"她现在在：{getattr(here, 'name', state.node_id) or state.node_id}"
                f"（{state.node_id}）\n"
                f"她现在想：{why}\n"
                f"能去的地方：\n{listing}\n"
                f"她的状态：无聊 {float(state.boredom):.2f}、"
                f"好奇 {float(state.curiosity):.2f}、精力 {float(state.energy):.2f}\n"
                "请只回 JSON。"
            )
            try:
                replied = (
                    await self._ask_llm(
                        state.session_id,
                        system,
                        prompt,
                        call_kind="autonomous",
                        stage="destination",
                    )
                    or ""
                )
            except Exception as exc:  # noqa: BLE001 - 问路失败不该打断这一拍
                self._log("warning", f"问目的地失败：{exc}")
                replied = ""
            picked = self._pick_destination_from_reply(replied, options)
        if picked is None:
            outcome.notes.append(
                "没说清去哪（这一拍按规则挑的地方走）" if replied else "没有可用的模型，去哪按规则挑"
            )
            await self._log_event(
                state,
                "destination",
                {"kind": kind, "via": "rule", "reason": why, "reply": replied[:120]},
                outcome=outcome,
            )
            return plan
        steps = self.decider._travel_then(state.node_id, picked["node"], self.world.adjacent())
        if picked["node"] != state.node_id:
            if not steps:
                outcome.notes.append("模型挑的地方走不过去，这一拍按规则挑的走")
                return plan
        if picked.get("action"):
            steps.append({"action": picked["action"]})
        else:
            steps.append({"action": "stare"})
        plan["steps"] = steps
        plan["reason"] = f"{why}（去了{picked['name']}）" if why else f"去了{picked['name']}"
        await self._log_event(
            state,
            "destination",
            {
                "kind": kind,
                "via": "llm",
                "node": picked["node"],
                "action": picked.get("action", ""),
                "reason": why,
            },
            outcome=outcome,
        )
        return plan

    @staticmethod
    def _pick_destination_from_reply(
        reply: str, options: list[dict[str, str]]
    ) -> dict[str, str] | None:
        """把模型的回复对回一个候选（只认候选里的 id，别的一律当没答）。"""

        by_id = {row["node"]: row for row in options}
        text = str(reply or "").strip()
        if not text:
            return None
        chunk = parse_json_object(text)
        if isinstance(chunk, dict):
            node = str(chunk.get("node") or chunk.get("node_id") or "").strip()
            if node in by_id:
                return by_id[node]
        for row in options:
            if re.search(rf"(?<![\w-]){re.escape(row['node'])}(?![\w-])", text):
                return row
        return None

    def action_selection_enabled(self) -> bool:
        """阶段 D 的分层候选开没开（默认开着；关掉就退回原来的顺序）。"""

        part = getattr(self.world, "action_selection", None)
        return bool(getattr(part, "enabled", False))

    def _selection_seed(self, state: WorldState) -> int:
        """这一拍抽样的种子：同一个会话、同一个世界时刻，抽出来的必然是同一件。

        用自己的哈希（不用 Python 的 ``hash``：它每次进程启动都不一样），
        这样"她为什么做了这件事"在日志里能原样回放。
        """

        text = f"vw-selection|{state.session_id}|{int(state.world_time or 0)}"
        return int.from_bytes(hashlib.sha1(text.encode("utf-8")).digest()[:8], "big")

    def _selection_reachable(self, node_id: str) -> dict[str, int]:
        """从这儿出发，各个房间要走多少（够不着的不列）。"""

        graph = self.world.adjacent()
        reachable: dict[str, int] = {}
        for item in self.world.nodes:
            cost = travel_cost(graph, node_id, item.id)
            if cost is not None:
                reachable[item.id] = int(cost)
        return reachable

    def _selection_quota_used(self, state: WorldState) -> dict[str, dict[str, int]]:
        """各动作今天 / 这周 / 这个月已经用了几次（按 ``_usage_keys`` 的周期口径）。"""

        keys = self._usage_keys()
        used: dict[str, dict[str, int]] = {}
        for action_id, table in dict(getattr(state, "action_usage", None) or {}).items():
            row = dict(table or {})
            used[str(action_id)] = {
                period: int(row.get(key, 0) or 0) for period, key in keys.items()
            }
        return used

    def _selection_facts(
        self, state: WorldState, session_id: str, *, gate: str = ""
    ) -> dict[str, Any]:
        """把这一拍**已知**的硬事实整理成分层候选认的形状。

        「不知道」的东西一律不写进去：那边把缺省当"不限制"，
        我们不能拿一个空字典冒充"她什么工具都没有"（见 :class:`Facts`）。
        """

        node_id = str(state.node_id or "")
        facts: dict[str, Any] = {
            "node_id": node_id,
            "now": self._now(),
            "scope": "group" if self.chat_is_group(session_id) else "private",
            "hidden": tuple(self._hidden_actions(state, session_id)),
            "quota_used": self._selection_quota_used(state),
            "reachable": self._selection_reachable(node_id),
        }
        if gate:
            # 闸门只拦"她主动开口"这一步，不拦别的动作
            facts["gate_reasons"] = {"say": gate}
        if self.tools is not None:
            facts["available_tools"] = tuple(self.available_tools())
        return facts

    def _selection_todo(self, state: WorldState, candidate: Any) -> float:
        """她自己记着的事里提到过这件事 → 说明这是她本来就打算做的。"""

        haystack = " ".join(
            str(item.get("text") or "")
            for item in (getattr(state, "own_topics", None) or [])
            if isinstance(item, dict)
        )
        if not haystack:
            return 0.0
        for token in (
            str(getattr(candidate, "name", "") or ""),
            str(getattr(candidate, "action_id", "") or ""),
        ):
            if token and token in haystack:
                return 1.0
        return 0.0

    def _selection_freshness(self, state: WorldState, action_id: str) -> float:
        """刚做过的事别马上再做（读最近事件，跟 ``Decider.searched_recently`` 一个路子）。

        返回 0~1：没做过 = 1（新鲜），刚做完 = 0，中间按时间线性回来。
        """

        if not action_id:
            return 1.0
        window = 1800.0 / max(1.0, float(getattr(self.decider, "tick_seconds", 1.0) or 1.0))
        if window <= 0:
            return 1.0
        now = int(getattr(state, "world_time", 0) or 0)
        for item in reversed(list(getattr(state, "recent_events", None) or [])):
            detail = item.get("detail") if isinstance(item, dict) else None
            if not isinstance(detail, dict):
                continue
            if str(detail.get("action") or detail.get("type") or "") != action_id:
                continue
            gap = now - int(item.get("world_time") or 0)
            return max(0.0, min(1.0, gap / window))
        return 1.0

    def _command_quiet_seconds(self) -> float:
        """指令型动作的同类冷却窗口（秒）。

        读世界配置里的 ``action_selection.command_quiet_minutes``；
        写 0 或负数 = 关掉这条冷却（想让她连着指挥外部插件的人可以关）。
        """

        part = getattr(self.world, "action_selection", None)
        try:
            minutes = float(getattr(part, "command_quiet_minutes", 30.0) or 0.0)
        except (TypeError, ValueError):
            minutes = 30.0
        if minutes <= 0:
            return 0.0
        return minutes * 60.0

    def _command_quiet_text(self) -> str:
        """冷却窗口的人话写法（"30 分钟" / "1 小时"）。"""

        seconds = self._command_quiet_seconds()
        if seconds >= 3600.0:
            return f"{seconds / 3600.0:.1f}".rstrip("0").rstrip(".") + " 小时"
        return f"{seconds / 60.0:.0f} 分钟"

    def _selection_recent_command(self, state: WorldState) -> str:
        """冷却窗口内最近一次真的做过的指令型动作（返回名字；没有就是空串）。

        只看真发生过的事（``action`` / ``action_start`` / ``action_done``）：
        抽签没抽中、抽中又被复核否掉，都不算"指挥过外部插件"。
        ``selection`` 那几行的 ``detail`` 里也有 ``action`` 键，所以不能只认 detail。
        """

        seconds = self._command_quiet_seconds()
        if seconds <= 0:
            return ""
        window = seconds / max(1.0, float(getattr(self.decider, "tick_seconds", 1.0) or 1.0))
        if window <= 0:
            return ""
        now = int(getattr(state, "world_time", 0) or 0)
        try:
            table = self.world.action_map()
        except Exception:  # 配置坏了就当没指挥过，别把抽签整条链拖下水
            return ""
        for item in reversed(list(getattr(state, "recent_events", None) or [])):
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "")
            if kind not in LAYERED_COMMAND_EVENT_KINDS:
                continue
            detail = item.get("detail")
            if not isinstance(detail, dict):
                continue
            action_id = str(detail.get("action") or detail.get("type") or "")
            definition = table.get(action_id)
            if definition is None:
                continue
            if str(getattr(definition, "llm_level", "") or "") != "command":
                continue
            gap = now - int(item.get("world_time") or 0)
            if gap >= window:  # 正好到窗口边界就放开（"30 分钟"含开头不含结尾）
                return ""
            return str(getattr(definition, "name", "") or action_id)
        return ""

    def _selection_mood(self, state: WorldState, purpose: str, branches: Mapping[str, float]) -> float:
        """今天的基调偏向这件事吗（``1.0`` = 跟平常一样，比平常想的收成 1）。"""

        branch = {
            "social": "reach_out",
            "errand": "search",
            "explore": "wander",
            "light": "read",
        }.get(str(purpose or ""), "")
        if not branch:
            return 0.5
        try:
            weight = float((branches or {}).get(branch, 1.0) or 1.0)
        except (TypeError, ValueError):
            return 0.5
        return max(0.0, min(1.0, 0.5 + (weight - 1.0) * 0.5))

    def _selection_soft(
        self, state: WorldState, candidate: Any, *, branches: Mapping[str, float] | None = None
    ) -> dict[str, float]:
        """这一拍她有多想做这件事（D4 的软因素：需求 / 兴趣 / 已有事项 / 新鲜度 / 今日基调）。

        动作自己在配置里写了 ``score_components`` 的，那一项以**声明的为准**：
        用户写下的数不该被我们猜出来的盖掉。
        """

        purpose = str(getattr(candidate, "purpose", "") or "other")
        energy = float(getattr(state, "energy", 0.5) or 0.0)
        boredom = float(getattr(state, "boredom", 0.3) or 0.0)
        curiosity = float(getattr(state, "curiosity", 0.5) or 0.0)
        loneliness = float(getattr(state, "loneliness", 0.5) or 0.0)
        sleep_pressure = float(getattr(state, "sleep_pressure", 0.0) or 0.0)

        def clamp(value: float) -> float:
            return max(0.0, min(1.0, float(value)))

        need = 0.0
        if purpose == "rest":
            need = max(clamp(sleep_pressure), clamp(1.0 - energy))
        elif purpose == "social":
            need = clamp(loneliness)
        elif purpose == "explore":
            need = max(clamp(curiosity), clamp(boredom))
        elif purpose == "light":
            need = clamp(boredom)
        components: dict[str, float] = {
            "need": need,
            "interest": clamp(curiosity) if purpose in ("explore", "errand") else 0.0,
            "todo": self._selection_todo(state, candidate),
            "freshness": self._selection_freshness(
                state, str(getattr(candidate, "action_id", "") or "")
            ),
            "mood": self._selection_mood(state, purpose, branches or {}),
        }
        declared = dict(getattr(candidate, "score_components", None) or {})
        for key, value in declared.items():
            if value is None:
                continue
            try:
                components[str(key)] = float(value)
            except (TypeError, ValueError):
                continue
        return components

    def _selection_steps(self, state: WorldState, candidate: Any) -> list[dict[str, Any]]:
        """把抽中的候选摊成计划步骤：够不着就先走过去（D2 的"复合移动 + 动作"）。"""

        node_id = str(getattr(candidate, "node_id", "") or "")
        action_id = str(getattr(candidate, "action_id", "") or "")
        if not action_id:
            return []
        steps: list[dict[str, Any]] = []
        if node_id and node_id != str(state.node_id or ""):
            steps.extend(
                self.decider._travel_then(state.node_id, node_id, self.world.adjacent())
            )
            if not steps:
                # 路走不通：这个候选其实到不了（可达性那关应该已经拦下了）
                return []
        step: dict[str, Any] = {"action": action_id}
        duration = int(getattr(candidate, "duration", 0) or 0)
        if duration > 0:
            step["duration"] = duration
        definition = self.world.action_map().get(action_id)
        if definition is not None and definition.llm_level in ("tool", "command"):
            # 工具 / 指令型动作没有"想干什么"会直接被跳过，这里补一句
            step["intent"] = (
                str(getattr(candidate, "description", "") or "").strip()
                or self.fallback_intent(definition)
            )
            step["params"] = {}
        steps.append(step)
        return steps

    def _selection_refine_hint(self, candidate: Any) -> str:
        """交给大模型细化时，把"已经抽中的方向"写在最前面（D4 的第二步）。"""

        label = str(getattr(candidate, "name", "") or "") or str(
            getattr(candidate, "action_id", "") or ""
        )
        where = str(getattr(candidate, "node_id", "") or "")
        place = f"（地点：{self.node_label(where)}）" if where else ""
        return (
            f"按你自己的意愿，这一轮最想做的是「{label}」{place}。"
            "把它细化成一组具体步骤：怎么去、做多久、要不要说点什么；"
            "不要换成别的动作。"
        )

    def _refine_keeps_direction(self, plan: Mapping[str, Any], candidate: Any) -> bool:
        """模型细化后的计划有没有守住刚抽中的方向（D4：不许自由换掉全部动作）。"""

        wanted = str(getattr(candidate, "action_id", "") or "")
        if not wanted:
            return True
        allowed = {wanted, "walk_to", "say", "reply", ""}
        steps = [step for step in (plan.get("steps") or []) if isinstance(step, dict)]
        if not steps:
            return False
        if any(str(step.get("action") or "") not in allowed for step in steps):
            return False
        # 光是走过去、把那件事丢了也不行：抽中的动作得还在计划里
        return any(str(step.get("action") or "") == wanted for step in steps)

    def _selection_candidates(
        self,
        state: WorldState,
        session_id: str,
        *,
        gate: str = "",
        near_radius: float = 2.0,
        expand_limit: int = 3,
    ) -> tuple[dict[str, Any], list[Any]]:
        """这一拍能做的事的**原始候选**（当前地点 + 就近地点），还没硬过滤。

        分层抽样与无聊上网池共用这一份口径：两处"能做什么"必须一模一样，
        否则池子会抽到硬过滤之后本来就会被剔掉的动作（前置条件不满足、配额用完）。
        """

        facts = self._selection_facts(state, session_id, gate=gate)
        node_id = str(facts["node_id"])
        # 当前地点 + 就近地点的动作都算候选（够得着的才展开成具体动作）；
        # 更远的地方由 `layer_view` 折成"名字 + 一句用途 + 成本"的摘要，别挤掉能做的。
        actions: list[Any] = list(self.world.actions_in(node_id))
        if bool(self.world.remote_action_travel):
            near: list[tuple[float, str]] = []
            for item in self.world.nodes:
                if item.id == node_id:
                    continue
                cost = facts["reachable"].get(item.id)
                if cost is None or float(cost) > near_radius:
                    continue
                near.append((float(cost), item.id))
            for _cost, other_id in sorted(near)[:expand_limit]:
                actions.extend(
                    (definition, other_id)
                    for definition in self.world.actions_in(other_id)
                )
        candidates = build_action_candidates(
            actions, nodes=self.world.nodes, state=state, **facts
        )
        return facts, candidates

    def _idle_online_settings(self) -> tuple[bool, float, float]:
        """``(总开关, 多无聊才动手, 两次之间至少隔几分钟)``。"""

        part = getattr(self.world, "boredom_online", None)
        enabled = bool(getattr(part, "enabled", True))
        try:
            min_boredom = float(getattr(part, "min_boredom", 0.55) or 0.0)
        except (TypeError, ValueError):
            min_boredom = 0.55
        try:
            min_gap = float(getattr(part, "min_gap_minutes", 20.0) or 0.0)
        except (TypeError, ValueError):
            min_gap = 20.0
        return enabled, max(0.0, min_boredom), max(0.0, min_gap)

    def _idle_online_ready(self, state: WorldState) -> bool:
        """这一拍该不该去看池子：开着 + 闲着 + 无聊够了 + 离上次够久了。

        只做便宜的三件事（读三个数 + 比一个时刻），真正建候选是后面的
        :meth:`_idle_online_plan`；这里返回 False 就完全走原来的路。
        """

        enabled, min_boredom, min_gap = self._idle_online_settings()
        if not enabled:
            return False
        if str(getattr(state, "state", "") or "") != STATE_IDLE:
            return False
        try:
            boredom = float(getattr(state, "boredom", 0.0) or 0.0)
        except (TypeError, ValueError):
            return False
        if boredom < min_boredom:
            return False
        session_id = str(getattr(state, "session_id", "") or "")
        return idle_pool.gap_ready(
            now=self._now(),
            last_at=self._idle_last_at.get(session_id),
            min_gap_minutes=min_gap,
        )

    def _idle_last_used(self, session_id: str) -> dict[str, float]:
        """这个会话里各动作上次被抽中的时刻（键在别处一律写 ``(会话, 动作)``）。"""

        sid = str(session_id or "")
        return {
            action_id: at
            for (key_session, action_id), at in self._idle_cooldowns.items()
            if key_session == sid
        }

    def _idle_note_pick(self, session_id: str, action_id: str, now: float) -> None:
        """记账：这个会话刚把这一件从池子里抽走了。"""

        sid = str(session_id or "")
        action = str(action_id or "")
        self._idle_cooldowns[(sid, action)] = float(now)
        self._idle_last_at[sid] = float(now)
        self._idle_last_action[sid] = action

    def _idle_declarations(self, eligible: list[Any]) -> dict[str, Any]:
        """合格候选里，哪些动作声明了 ``idle_activity``（只认字段，不认 id）。"""

        definitions = self.world.action_map()
        declarations: dict[str, Any] = {}
        for candidate in eligible:
            action_id = str(getattr(candidate, "action_id", "") or "")
            if not action_id or action_id in declarations:
                continue
            definition = definitions.get(action_id)
            # T20 冷却期护栏：池子只收"一个人也能做"的动作。`say` / `think` 这类
            # 就算声明了也不进池——否则"冷却期也做独处活动"会变成变相主动发言。
            if not is_solo_action(definition):
                continue
            declaration = idle_pool.parse_declaration(
                getattr(definition, "idle_activity", None)
            )
            if declaration is not None:
                declarations[action_id] = declaration
        return declarations

    async def _idle_skip(
        self,
        state: WorldState,
        session_id: str,
        reason: str,
        *,
        candidates: int = 0,
    ) -> None:
        """T20 可观测：池子没走通时写一条 ``idle_skip``（同会话同原因 10 分钟节流）。

        键固定用 ``state.session_id``：一个组里几个会话共用同一个她，池子的冷却
        本来也是按这个键记的；用调用方的 ``session_id`` 会出现"这个群写、那个群
        读"的对不上。``detail.session`` 仍记这一次真实的调用会话，方便定位。
        """

        key = (str(getattr(state, "session_id", "") or ""), str(reason))
        reason = str(reason or "")
        if reason not in IDLE_SKIP_REASONS:
            # 只记一笔：原因写歪了也不该挡住决策，更不该让一条日志变成异常。
            self._log("debug", f"idle_skip 收到未登记的原因：{reason}")
        now = self._now()
        last = self._idle_skip_at.get(key)
        if last is not None and now - last < IDLE_SKIP_THROTTLE_SECONDS:
            return
        self._idle_skip_at[key] = now
        _enabled, min_boredom, _min_gap = self._idle_online_settings()
        try:
            await self._log_event(
                state,
                "idle_skip",
                {
                    "reason": str(reason),
                    "boredom": round(
                        float(getattr(state, "boredom", 0.0) or 0.0), 3
                    ),
                    "min_boredom": round(float(min_boredom), 3),
                    "candidates": int(candidates),
                    "at": self.node_label(str(getattr(state, "node_id", "") or "")),
                    "session": str(session_id or getattr(state, "session_id", "") or ""),
                },
                target=str(session_id or ""),
            )
        except Exception as exc:  # 日志失败绝不能挡住决策
            self._log("debug", f"写 idle_skip 失败：{exc}")

    async def _idle_online_plan(
        self,
        state: WorldState,
        node: NodeDef | None,
        session_id: str,
        *,
        gate: str = "",
    ) -> tuple[dict[str, Any] | None, Any]:
        """无聊上网池的主路径：合格候选 → 收窄成池子 → 带种子加权抽一件。

        返回 ``(计划, 抽中的候选)``；池子空（没谁声明 / 全在冷却 / 还没到间隔）
        时返回 ``(None, None)``，并写一条 ``idle_skip`` 说明是哪一步没走通——
        调用方接着走原来的规则层。
        """

        enabled, min_boredom, min_gap = self._idle_online_settings()
        if not enabled:
            return None, None
        session_id = str(session_id or getattr(state, "session_id", "") or "")
        now = self._now()
        last_at = self._idle_last_at.get(session_id)
        if not idle_pool.gap_ready(
            now=now, last_at=last_at, min_gap_minutes=min_gap
        ):
            return None, None
        part = getattr(self.world, "action_selection", None)
        facts, candidates = self._selection_candidates(
            state,
            session_id,
            gate=gate,
            near_radius=max(0.0, float(getattr(part, "near_radius", 2.0) or 0.0)),
            expand_limit=max(1, int(getattr(part, "expand_limit", 3) or 3)),
        )
        node_id = str(facts["node_id"])
        # 硬过滤复用分层抽样那一套：前置条件、配额、地点、可达性都在这里判定。
        eligible, _rejected = filter_action_candidates(candidates)
        pool = idle_pool.build_pool(
            eligible,
            self._idle_declarations(eligible),
            boredom=float(getattr(state, "boredom", 0.0) or 0.0),
            loneliness=float(getattr(state, "loneliness", 0.0) or 0.0),
            now=now,
            last_at=last_at,
            min_gap_minutes=min_gap,
            min_boredom=min_boredom,
            last_used=self._idle_last_used(session_id),
        )
        if not pool.entries:
            # 池子空也要留痕，否则"没走到"和"走到了但空池"在日志里没法分辨。
            # ``blocked`` / ``declared`` 非零 = 有动作声明过但被池子自己的门槛挡住
            # （动作冷却、单动作无聊下限），算 not_ready；一个声明都没有才是 pool_empty。
            await self._idle_skip(
                state,
                session_id,
                "not_ready" if (pool.blocked or pool.declared) else "pool_empty",
                candidates=len(eligible),
            )
            return None, None
        entry = idle_pool.pick(
            pool.entries,
            seed_text=f"vw-idle|{session_id}|{int(state.world_time or 0)}",
            avoid_action=self._idle_last_action.get(session_id, ""),
        )
        if entry is None:
            await self._idle_skip(
                state, session_id, "pick_none", candidates=len(pool.entries)
            )
            return None, None
        chosen = entry.candidate
        steps = self._selection_steps(state, chosen)
        if not steps:
            await self._idle_skip(
                state, session_id, "no_steps", candidates=len(pool.entries)
            )
            return None, None
        purpose = str(getattr(chosen, "purpose", "") or "")
        label = str(getattr(chosen, "name", "") or "") or entry.action_id
        plan = create_plan(
            steps=steps,
            world_time=state.world_time,
            valid_for=self.decider._plan_valid(),
            reason=f"无聊得慌，自己找点事做：{label}",
            source="layered",
        )
        # 先确认这一拍真的能走（有计划、有步骤）再记账：抽中了却排不出步骤时，
        # 不该让她白等一个冷却。
        self._idle_note_pick(session_id, entry.action_id, now)
        await self._log_event(
            state,
            "idle_pick",
            {
                "action": entry.action_id,
                "boredom": round(float(getattr(state, "boredom", 0.0) or 0.0), 3),
                "weight": round(float(entry.weight), 3),
                "candidates": len(pool.entries),
                "why": idle_pool.WHY_WEIGHTED_RANDOM,
                "at": self.node_label(node_id),
                "purpose": purpose,
            },
        )
        return plan, chosen

    async def _layered_action_plan(
        self,
        state: WorldState,
        node: NodeDef | None,
        session_id: str,
        *,
        gate: str = "",
    ) -> tuple[dict[str, Any] | None, Any]:
        """阶段 D 的主路径：硬过滤 → 分层展开 → 带种子的加权抽样 → 执行前复核。

        返回 ``(计划, 抽中的候选)``。没得做时是 ``(None, None)``——
        「这轮先什么都不做」本来就是一条合法的结果，不该硬塞一件事给她。
        """

        part = getattr(self.world, "action_selection", None)
        top_k = max(1, int(getattr(part, "top_k", 4) or 4))
        near_radius = max(0.0, float(getattr(part, "near_radius", 2.0) or 0.0))
        expand_limit = max(1, int(getattr(part, "expand_limit", 3) or 3))
        facts, candidates = self._selection_candidates(
            state,
            session_id,
            gate=gate,
            near_radius=near_radius,
            expand_limit=expand_limit,
        )
        node_id = str(facts["node_id"])
        # 睡/小睡不进抽签池（见 ``LAYERED_SKIP_ACTIONS``）：它们由规则层按困意与精力
        # 决定；被排除的照样带理由进日志，排查时看得到"为什么这一步没抽它"。
        pondering: list[Any] = []
        kept: list[Any] = []
        for candidate in candidates:
            if str(getattr(candidate, "action_id", "") or "") not in LAYERED_SKIP_ACTIONS:
                kept.append(candidate)
                continue
            candidate.reasons = ["睡觉/小睡由困意和精力决定，不参与抽签"]
            candidate.eligible = False
            pondering.append(candidate)
        candidates = kept
        # 同类冷却：刚指挥过外部插件，这一拍不再指挥它。三个拍照动作是三个不同的
        # ``action_id``，按 id 算的"新鲜度"拦不住它们轮流中签——这里按"是不是指令型"
        # 统一冷却一次（见 ``LAYERED_COMMAND_QUIET_SECONDS``）。
        recent_command = self._selection_recent_command(state)
        if recent_command:
            kept = []
            for candidate in candidates:
                if str(getattr(candidate, "llm_level", "") or "") != "command":
                    kept.append(candidate)
                    continue
                candidate.reasons = [
                    f"刚指挥过「{recent_command}」，{self._command_quiet_text()}内不再指挥外部插件"
                ]
                candidate.eligible = False
                pondering.append(candidate)
            candidates = kept
        branches: dict[str, float] = {}
        try:
            branches = dict(self.decider.branch_weights(state) or {})
        except Exception as exc:  # 今天基调算不出来不影响她做决定
            self._log("debug", f"今天的基调没算出来，按平常处理：{exc}")
        for candidate in candidates:
            candidate.score_components = self._selection_soft(
                state, candidate, branches=branches
            )
        eligible, rejected = filter_action_candidates(candidates)
        rejected.extend(pondering)
        view = action_layer_view(
            eligible,
            current_node=node_id,
            distance=dict(facts["reachable"]),
            near_radius=near_radius,
            expand_limit=expand_limit,
            top_k=top_k,
            nodes=self.world.nodes,
        )
        seed = self._selection_seed(state)
        factors = dict(getattr(part, "factors", None) or {})
        result = select_action_from_view(
            view,
            seed=seed,
            factors=factors,
            rejected={item.candidate_id: "；".join(item.reasons) for item in rejected},
        )
        chosen = result.chosen
        # 执行前复核：抽中之后到真要动手之间，状态可能已经变了（D4）。
        reselects = 0
        if chosen is not None:
            chosen, again = reselect_action_once(
                chosen, view.near, state=facts, factors=factors, seed=seed
            )
            reselects = int(getattr(again, "reselects", 0) or 0)
        await self._log_event(
            state,
            "selection",
            {
                "at": self.node_label(node_id),
                "seed": seed,
                "dice": result.dice,
                "chosen": str(getattr(chosen, "candidate_id", "") or ""),
                "action": str(getattr(chosen, "action_id", "") or ""),
                "node": str(getattr(chosen, "node_id", "") or node_id),
                "purpose": str(getattr(chosen, "purpose", "") or ""),
                "weights": result.scores,
                "eligible": [item.candidate_id for item in view.near],
                "rejected": result.rejected,
                "far": [item.node_id for item in view.far],
                "reselects": reselects,
                "declined": result.decline_reason or "",
            },
            outcome=None,
        )
        if chosen is None:
            return None, None
        steps = self._selection_steps(state, chosen)
        if not steps:
            return None, None
        purpose = str(getattr(chosen, "purpose", "") or "")
        label = str(getattr(chosen, "name", "") or "") or str(
            getattr(chosen, "action_id", "") or ""
        )
        plan = create_plan(
            steps=steps,
            world_time=state.world_time,
            valid_for=self.decider._plan_valid(),
            reason=f"{PURPOSE_TEXT.get(purpose, '') or '想做点什么'}：{label}",
            source="layered",
        )
        return plan, chosen

    async def _apply_plan(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        plan: dict[str, Any],
        *,
        preserve_drowsy: bool = False,
    ) -> None:
        """把一份计划挂到状态上并记日志（自主决策与「抵达新地点」共用）。"""

        if any(step.get("interject") for step in plan.get("steps", [])):
            state.last_interject_at = self._now()
        # 临睡期里攒下的"真的睡"和这份计划是两回事：计划里明说了要小睡（或要做什么），
        # 就该按计划走——不然那一步会一直揣着，计划一步都不推进，最后照样睡满一整觉。
        # 2026-10-21 实机：清晨她说「再赖十分钟」，计划里是 say → think → nap(600s) → walk，
        # 结果临睡期把整份计划挡在门外，4 分钟后照样睡了 8 小时，那句话也没发出去。
        # 例外：睡前说「晚安」走 preserve_drowsy=True，不撤销临睡期里攒好的那一觉。
        if not preserve_drowsy and str(state.state) == STATE_DROWSY and state.drowsy_sleep_step:
            wanted = {
                str(step.get("action") or "") for step in plan.get("steps", [])
                if isinstance(step, dict)
            }
            if wanted:
                state.drowsy_sleep_step = {}
                state.drowsy_started_world_time = 0
                state.drowsy_started_at = 0.0
                state.state = STATE_IDLE
                state.add_event("drowsy", {"cancelled": True, "reason": "改主意了"})
                await self._log_event(
                    state,
                    "drowsy",
                    {
                        "cancelled": True,
                        "note": "她改了主意：临睡期攒的那一觉撤销，按新计划走",
                        "steps": sorted(wanted),
                    },
                    outcome=outcome,
                )
        await self._register_plan_executions(plan)
        await self._cancel_plan_executions(state.current_plan,
            keep_execution_ids=[str(step.get('generation_execution_id') or '') for step in plan.get('steps', [])])
        state.current_plan = plan
        # 留一份「最近一次生成的计划」：做完之后提示词里还要能提到它
        state.last_plan = {
            "steps": [
                {
                    "action": str(step.get("action") or ""),
                    "target_node": str(step.get("target_node") or ""),
                }
                for step in plan.get("steps", [])
                if isinstance(step, dict)
            ],
            "reason": str(plan.get("reason") or ""),
            "source": str(plan.get("source") or ""),
            "at": int(state.world_time),
            "send_to": str(plan.get("send_to") or ""),
        }
        if plan.get("reason"):
            state.note_reasoning({"intent": str(plan.get("reason"))}, source="plan")
        state.add_event(
            "plan", {"reason": plan.get("reason"), "source": plan.get("source")}
        )
        # 这份计划要说的话落在哪个会话：日志里跟着一起写出来，
        # 免得"决定在私聊"和"话说在群里"看起来对不上
        target = str(plan.get("send_to") or "").strip()
        target_label = self.session_label(target, state) if target else ""
        await self._log_event(
            state,
            "plan",
            {
                "reason": plan.get("reason"),
                "source": plan.get("source"),
                "steps": plan.get("steps"),
                "send_to": target_label,
                "raw": _clip_text(plan.get("raw"), 200),
            },
            outcome=outcome,
        )

    async def decide_after_arrival(
        self, state: WorldState, node: NodeDef | None, outcome: TickOutcome
    ) -> None:
        """刚走到一个新地方：立刻看看这儿能做什么。

        「特地走过去」本身就是一次明确的意图，所以这一步直接问大模型，
        不看那条概率抽样、也不占「每小时最多自主行动次数」的额度；
        但仍然守冷却和一个专门的每小时上限，避免来回走 + 反复决策把 token 烧光。
        """

        if not self.world.decider.enabled or state.is_sleeping or state.state == STATE_DROWSY:
            return
        if state.current_plan is not None or state.current_action is not None:
            return
        if not self.engagement.can_speak(state):
            outcome.notes.append("抵达新地点，但处于冷却期，不做决策")
            return
        if not self._arrival_decision_allowed(state):
            outcome.notes.append("抵达新地点的决策次数已达每小时上限")
            return
        self._count_arrival_decision(state)
        plan = self.decider.rule_plan(
            state,
            group_chatting=self.group_is_chatting(state),
            interject_allowed=self.interject_allowed(state),
        )
        if plan is not None and self.plan_speaks(plan) and self.conversation_active(state):
            outcome.notes.append("刚回过话，到了新地方也不主动搭话")
            plan = None
        # 她特地走过来通常是有目的的：把刚才的打算和她现在能做什么摆在最前面，
        # 免得这次调用还在"重新规划整段时间"。
        where = (node.name if node else "") or state.node_id
        intent = str((state.last_reasoning or {}).get("intent") or "").strip()
        here = "、".join(
            f"{item.id}（{item.name or item.id}）" for item in self.world.actions_in(state.node_id)
        )
        hint = f"你刚刚特地走到了「{where}」"
        hint += f"，因为你打算：{intent}。" if intent else "。"
        hint += (
            f"这里能做：{here or '没什么特别的'}。"
            "直接安排你到了这里要做的那件事；如果你只是随便走走，就挑一件这儿能做的事。"
        )
        llm_plan = await self._ask_llm_for_plan(
            state, node, outcome, force=True, hint=hint
        )
        plan = llm_plan or plan
        if plan is None:
            return
        outcome.notes.append("抵达新地点，就地决定接下来做什么")
        outcome.session_id = self._freeze_plan_target(
            state,
            outcome,
            plan,
            fallback=self._plan_home_for(state, plan, outcome.session_id),
        )
        await self._apply_plan(state, node, outcome, plan)
        await self._tick_plan(state, node, outcome, depth=0)

    async def _ask_llm_for_plan(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        *,
        force: bool = False,
        hint: str = "",
        with_extension: bool = True,
    ) -> dict[str, Any] | None:
        if self.llm is None:
            return None
        if not force and not self._llm_plan_allowed(state):
            outcome.notes.append("LLM 计划预算已用完，本轮只用规则决策")
            return None
        if outcome.topic_delivery is None:
            if not await self._begin_autonomous_producer(outcome, outcome.operation_id or f'plan:{uuid.uuid4().hex}'):
                return None
        persona_text = await self._persona_text(state.session_id)
        _cell, say_limit, style_text = self.style_for(state, state.session_id)
        # Candidate authority is frozen before the model can choose a destination.
        from ..topic_policy import PolicyTarget, authorize
        audiences = list(dict.fromkeys([outcome.session_id, *self.member_sessions(outcome.session_id)]))
        audiences = [sid for sid in audiences if self.is_enabled(sid)]
        plan_query = await self.query_topic_candidates(state, session_id=outcome.session_id,
            limit=self._proactive_limit(), max_rows=2000, max_seconds=0.5)
        candidates = plan_query['candidates']
        candidate_snapshot = await self.db.call('get_topic_snapshot', [item.topic.topic_id for item in candidates],
            scope_id=self.topic_scope(outcome.session_id), now=self._now())
        plan_topics = [item.topic for item in candidates if audiences and all(authorize(item.topic,
            candidate_snapshot['sources'], PolicyTarget(scope_id=self.topic_scope(sid), session_id=sid),
            'introduce', now=self._now()) for sid in audiences)]
        plan_sources = {key: json.dumps(row, sort_keys=True, ensure_ascii=False)
            for key, row in candidate_snapshot['sources'].items()
            if any(key in topic.source_event_ids for topic in plan_topics)}
        authority_id = outcome.topic_delivery.decision_id
        durable = await self.db.call('get_decision', authority_id)
        plan_context = GenerationTopicContext.capture(phase_id=uuid.uuid4().hex,
            decision_id=authority_id, origin_session_id=outcome.session_id,
            generated_at=self._now(), topics=[topic.to_row() for topic in plan_topics], sources=plan_sources,
            communicative_act='introduce',
            input_event_ids=[str(row['event_id']) for row in durable.get('inputs', [])])
        await self.db.call('kv_set', f'generation-phase:{plan_context.phase_id}', asdict(plan_context))
        await self.db.call('kv_set', 'topic-query:' + plan_context.phase_id, plan_query['coverage'])
        await self._note_topic_recall(outcome.session_id, 'introduce', plan_context.phase_id, plan_query)
        plan_topic_note = '\n'.join(
            f"可选谈资 {row['topic_id']}（来源类型 {row.get('source_kind') or ''}）：{row['summary']}"
            for row in plan_context.topics())
        if not plan_topic_note:
            # T8-2 接回：没有候选谈资时用"顺口提一句"（她自己判断提不提）
            plan_topic_note = await self.topic_hint(state, session_id=outcome.session_id)
        # 配额用尽的动作：计划里既不列出来，也不接受模型写它
        blocked_actions = self._hidden_actions(state)
        plan_memories, _ = await self.recall_memories_for_reply(
            session_id=state.session_id,
            persona_id="",
            node_id=state.node_id,
            query="",
            limit=4,
            exclude_action_scenes=False,
            now=self._now(),
            source="plan",
        )
        stable_kw = self._stable_prompt_kwargs(
            state,
            current_session=state.session_id,
            blocked_actions=blocked_actions,
            include_meme=False,
        )
        agent_actions = stable_kw["agent_actions"]
        system_prompt = self.prompts.build_autonomous_system_prompt(
            persona_text=persona_text,
            state=state,
            node=node,
            available_tools=self.available_tools(),
            memories=plan_memories,
            engagement_hint=self.engagement.hint(state),
            max_messages=say_limit,
            # 计划轮**没有**明确目标会话（她还没决定说给谁）：故意不传 session_id，
            # 按代表会话取一份窗口、别处的当背景——这就是"全组视图"的语义。
            # 别照抄这条到定向入口上（那些地方必须传目标会话，见 chat_window 的说明）。
            recent_chat=self.chat_window(state),
            mode="plan",
            reasoning=True,
            style_block=style_text,
            **stable_kw,
            current_session=state.session_id,
            session_labels=self.session_labels(state),
            profile_text=self.profile_block(state),
            # 这是"她自己决定下一步做什么"的那一轮：好奇心可以推动她去问人
            extra_notes=[
                note
                for note in [
                    self.extra_reminders(state, autonomy=True),
                    # 上一拍有句话没送到：让她自己决定要不要重说（取走即清）
                    self._take_delivery_miss_note(state),
                    plan_topic_note,
                ]
                if note
            ],
            **await self.runtime_notes(
                state.session_id,
                situation=self._skill_situation(state),
                path="autonomous_plan",
            ),
            # 用户 m21391：第 5 层（时间/地点/手头/心情/记忆/事件/日程/搜索）搬进
            # user 最前面。计划轮每 N 分钟一次，system 每拍都变 = 这份前缀缓存一次
            # 都命中不了；搬完只在换地点/改动作时变。
            runtime_in_user=True,
        )
        # 立刻取走：后面还有 await（扩展层），期间别的协程渲染会覆盖这个属性
        plan_scene = str(getattr(self.prompts, "last_runtime_block", "") or "")
        # 装了扩展（注册了提示词层的那种）就把它的那一层也带上：
        # 她自己决定这一轮做什么的时候，得看得见扩展那几个数值。
        if with_extension:
            layer = self._extension_prompt(state, state.session_id)
            if layer:
                system_prompt = f"{system_prompt}\n\n{layer}"
        note = self.autonomous_prompt_note(state)
        prompt = (
            (f"{hint}\n\n" if hint else "")
            + ("\n\n" + note + "\n\n" if note else "")
            + "按你自己的节奏决定接下来做什么，输出计划 JSON：\n"
            '{"plan":[{"action":"walk_to","target_node":"window"},'
            '{"action":"stare","duration":600},{"action":"think","content":"..."}],'
            '"valid_until":1800,"reason":"为什么这样安排"}\n'
            "计划的长度由你决定：可以是几分钟的小事，也可以睡一整晚"
            "（duration 是这一步持续多少秒，睡觉是 28800；valid_until 是这份计划大概管多少秒）。\n"
            "结合上面的日期时间、你的状态和作息挑一件最合适的事："
            "夜里或凌晨、或者困得撑不住了，才去睡整觉（28800 秒）；"
            "白天只是犯困就先小睡一会儿（10~60 分钟，睡多久你自己定），缓过来接着过，"
            "别在白天一睡八小时——那样醒来正好是半夜。\n"
            "计划只写「做什么」；台词不用写，等你真做到这一步的时候再想。\n"
            + (
                "如果你注意到最近聊起过值得查证/整理的事、心里有好奇想深挖、想整理一份笔记/文档给主人，或者想盘点一下自己现在能干什么，"
                "可以直接在 plan 里排 {\"action\":\"agent_task\",\"params\":{\"goal\":\"具体目标\"}} "
                "或 {\"action\":\"reflect_skills\"}（不要机械照抄上面去窗边发呆的示例，按当下最值得做的事来排）。\n"
                if agent_actions
                else ""
            )
            + self.prompts.AUTONOMOUS_MANNERS
            + "只输出 JSON。"
        )
        # 现场在前、触发原因在后（顺序反了模型会把现场当成新的触发）
        prompt = self._with_scene(prompt, plan_scene)
        outcome.requires_generation_bindings = True
        reply = await self._ask_llm(
            state.session_id, system_prompt, prompt,
            call_kind="vw_autonomous", stage="plan_actions",
        )
        outcome.llm_calls += 1
        self._count_llm_plan(state)
        if reply is None:
            return None
        plan, _warnings = parse_plan_payload(
            reply,
            available_actions=self._parseable_action_ids(
                state.node_id, blocked=blocked_actions
            ),
            valid_nodes=set(self.world.node_map()),
            # ①（自主流）：提示词要求计划不写台词；模型照做时这里天然为空，
            # 到执行那一步再用短提示词单独生成。模型没照做也不丢话——收下直接用。
            allow_messages=True,
        )
        if plan:
            plan_home = self.resolve_send_to(state, str(plan.get('send_to') or ''), fallback=outcome.home())
            if plan_home not in audiences or not self.is_enabled(plan_home):
                outcome.notes.append('计划落点不属于生成前允许的受众，拒绝计划')
                return None
            for step in plan.get('steps', []):
                # Parser strips reserved fields; only this product assignment is authoritative.
                step['generation_phase_id'] = plan_context.phase_id
                step['generation_execution_id'] = f'plan-execution:{uuid.uuid4().hex}'
                step['session'] = plan_home
            created = create_plan(
                steps=plan.get("steps", []),
                world_time=state.world_time,
                valid_for=int(plan.get("valid_for", self.world.limits.plan_valid_duration)),
                reason=str(plan.get("reason", "")),
                source="llm",
                send_to=str(plan.get("send_to") or ""),
            )
            if created is not None:
                # 留下模型原话，日志页里能看到"她为什么这么安排"
                created["raw"] = _clip_text(reply, 240)
            return created
        return None

    @staticmethod
    def _speech_opener(text: str) -> str:
        """一句话的开头（去掉标点空白后 6 个字）：去重按它算。"""

        opened = [
            ch
            for ch in str(text or "")
            if not ch.isspace() and ch not in '。，！？…、；：“”‘’（）()《》.,!?;:"\''
        ]
        return "".join(opened)[:6]

    def _recent_openers(self, state: WorldState, *, window: float = 1800.0) -> set[str]:
        """最近半小时说过的开头（⑤）：代码级时间窗，不靠提示词自觉。"""

        now = self._now()
        openers: set[str] = set()
        for row in (state.recent_replies or []):
            if not isinstance(row, dict):
                continue
            at = float(row.get("at") or 0.0)
            if at and now - at > window:
                continue
            opener = self._speech_opener(str(row.get("text") or ""))
            if opener:
                openers.add(opener)
        return openers

    def _with_scene(self, prompt: str, block: str = "") -> str:
        """把「这一轮的现场」拼到 user 消息最前面（用户 m21391）。

        搬运对象是 ``PromptBuilder.last_runtime_block``——调用方刚用
        ``build_autonomous_system_prompt(runtime_in_user=True)`` 渲染出来的那一整段
        原文。**不是重写**：少一行她就不知道现在几点、人在哪，计划就会挑错事。

        放在 user 里而不是 system：这些都每拍在变（时间/心情/记忆/事件），留在
        system 等于把最贵的部分放在最容易失效的位置，还会连带废掉别的插件注入的
        system 前缀缓存。
        """

        text = str(block or "").strip() or str(
            getattr(self.prompts, "last_runtime_block", "") or ""
        ).strip()
        if not text:
            return prompt
        return "# 这一轮的现场" + chr(10) + text + chr(10) + chr(10) + prompt

    def _speech_situation(self, state: WorldState, node: NodeDef | None) -> str:
        """台词那一步的"处境摘要"（用户 m12961）。

        台词是独立的一次小调用，不重发一万多字的系统提示，所以至少要把**此刻**说清：
        现在几点、她在做什么、最近的经历与照日程做过的事。只写事实，不写规则——规则
        在台词提示词自己的"说话的分寸"里。
        """

        rows: list[str] = []
        try:
            now = self.local_now()
            at = now.strftime("%H:%M")
            period = str(period_of(now.hour) or "").strip()
            rows.append(f"- 现在 {at}{('（' + period + '）') if period else ''}")
        except Exception:
            pass
        action = state.current_action or {}
        doing = str(action.get("desc") or action.get("type") or "").strip()
        if doing:
            rows.append(f"- 手上在做：{doing}")
        elif state.state == "sleeping":
            rows.append("- 正在睡觉")
        elif state.state == "napping":
            rows.append("- 正在小睡")
        try:
            mood = str(state.mood or "").strip()
            if mood:
                rows.append(
                    f"- 心情 {mood}（体力 {float(state.energy or 0) * 100:.0f}%"
                    f" / 无聊 {float(state.boredom or 0) * 100:.0f}%）"
                )
        except Exception:
            pass
        blocks: list[str] = []
        if rows:
            blocks.append("# 此刻的处境\n" + "\n".join(rows))
        for block in (
            self.prompts._event_digest_block(state),
            self.prompts._schedule_digest_block(state),
        ):
            if block:
                blocks.append(block)
        return "\n\n".join(blocks)

    async def _autonomous_line(
        self,
        state: WorldState,
        node: NodeDef | None,
        action: PlannedAction,
        outcome: TickOutcome,
    ) -> list[str]:
        """这一步真轮到了，再单独决定这一句说什么（自主流 §1）。

        计划里不写台词，所以「做什么」和「这口气怎么说」分成两次调用：这里只带
        「这一步在做什么 + 为什么 + 最近说过什么」，没有工具清单和动作契约，短得多。
        """

        if self.llm is None:
            return []
        definition = self.world.action_map().get(str(action.type or ""))
        label = str(getattr(definition, "name", "") or action.type or "").strip()
        if definition is None:
            # ``say`` / ``share`` 是内置动词，不在世界动作表里：给一个能读的名字，
            # 否则计划里的 say 步骤永远被判成「没话可说」。
            label = {"say": "顺口说一句", "share": "分享一件事"}.get(str(action.type or ""), label)
        if not label:
            return []
        _cell, say_limit, style_text = self.style_for(state, state.session_id)
        recent = [
            str(row.get("text") or "")
            for row in (state.recent_replies or [])
            if isinstance(row, dict)
        ]
        scene_bits = [str(getattr(node, "name", "") or "")]
        state_line = (
            f"你现在的状态：{state.mood or '平静'}；"
            f"体力 {float(state.energy or 0) * 100:.0f}%；无聊 {float(state.boredom or 0) * 100:.0f}%"
        )
        # 用户 m10820：人就在客厅却说「快到家了」。原因是这句台词只拿到「做什么 + 为什么」，
        # 没有任何一条能盖住「为什么」里那半句想象出来的场景。补三件事实：她在哪、
        # 说给谁、那边刚说了什么。
        where = str(getattr(node, "name", "") or "")
        if where:
            where += "（在家）" if bool(getattr(node, "indoor", False)) else ""
        home = str(outcome.home() or "") or str(state.session_id or "")
        audience_label = ""
        try:
            audience_label = self.session_label(home, state)
        except Exception:
            audience_label = ""
        # 用户 m12604：这里以前读 ``row["user_name"]``——聊天留档里根本没有这个键
        # （``core/state.py:note_chat`` 写的是 ``name``），于是**每一行都被标成「对方」**，
        # 连她自己刚说过的话都成了"对方说的"：群里接自己的话（没头没尾），私聊里问人
        # "你是不是发串了 / 自己跟自己聊起来了"。现在：① 只放本会话的行，别处听到的
        # 不进台词；② 她自己说过的话不进来（「你最近说过的话」那段已经负责）；③ 名字
        # 按留档里的 ``name`` 写。
        recent_chat: list[str] = []
        try:
            window = self.chat_window(state, home)
        except Exception:
            window = []
        # 这一拍本来就是在回应（有人刚跟她说话、她还没答）才要求"先接住那一句"；
        # 纯冒泡（那边的都已经答过）就不许硬接。用水位线判，不靠猜。
        try:
            replied_until, replied_seq = self._watermark(state, home)
        except Exception:
            replied_until, replied_seq = 0.0, 0
        pending_line = False
        chat_rows: list[dict[str, Any]] = []
        for row in window:
            if not isinstance(row, dict):
                continue
            text_line = " ".join(str(row.get("text") or "").split())
            if not text_line:
                continue
            if bool(row.get("is_self")):
                continue
            try:
                if self._chat_origin(row, state) != home:
                    continue
            except Exception:
                continue
            speaker = " ".join(
                str(row.get("name") or row.get("user_name") or "对方").split()
            )[:12]
            recent_chat.append(f"{speaker or '对方'}：{text_line}")
            chat_rows.append(dict(row))
            if not pending_line and not bool(row.get("recalled")):
                try:
                    pending_line = bool(
                        chat_item_is_fresh(
                            row, replied_until=replied_until, replied_seq=replied_seq
                        )
                    )
                except Exception:
                    pending_line = False
        bridge = pending_line
        # 用户 m12961：台词这一步的信息量要和被动回复对齐。聊天不在这里自己拼"名字：
        # 正文"，而是走**同一个渲染器**（时间、发言人、@ / 引用、图片转述都在），
        # 再加上一段处境摘要和几条想起来的事。
        chat_lines: list[str] = []
        if chat_rows:
            try:
                chat_lines, _marks_used = self.prompts.render_chat_rows(
                    chat_rows[-10:],
                    REPLY_BATCH_LINE_CHARS,
                    current_session=home,
                )
            except Exception:
                chat_lines = []
        situation = self._speech_situation(state, node)
        proactive_q, focus_uid = build_proactive_query(
            chat_rows or recent_chat,
            extra_text=str(getattr(action, "intent", "") or ""),
            focus_user=str(getattr(action, "target", "") or ""),
        )
        try:
            remembered, _ = await self.recall_memories_for_reply(
                session_id=state.session_id,
                persona_id="",
                node_id=state.node_id,
                focus_user=focus_uid,
                query=proactive_q,
                limit=4,
                exclude_action_scenes=True,
                include_superseded=memory_supersede.wants_history(proactive_q),
                now=self._now(),
                source="proactive",
            )
        except Exception:
            remembered = []
        system_prompt, prompt = self.prompts.build_autonomous_speech_prompt(
            persona_text=await self._persona_text(state.session_id),
            action_label=label,
            intent=str(getattr(action, "intent", "") or ""),
            scene="".join(bit for bit in scene_bits if bit),
            state_line=state_line,
            recent_said=recent,
            max_messages=say_limit,
            style_block=style_text,
            location=where,
            audience=audience_label,
            recent_chat=recent_chat,
            bridge=bridge,
            chat_lines=chat_lines,
            situation=situation,
            memories=remembered,
        )
        recent_openers = self._recent_openers(state)
        clash = ""
        for attempt in range(2):
            ask_prompt = prompt
            if attempt:
                ask_prompt = (
                    f"{prompt}" + chr(10) + chr(10)
                    + f"注意：别再拿「{clash}」开头——刚才已经这么说过一次了，换个说法。"
                )
            reply = await self._ask_llm(
                state.session_id,
                system_prompt,
                ask_prompt,
                call_kind="vw_autonomous",
                stage="say_line",
            )
            outcome.llm_calls += 1
            if reply is None:
                return []
            lines_out = parse_messages(reply, limit=say_limit)
            if not lines_out:
                outcome.notes.append(f"「{label}」这一下没想出话说")
                return []
            clash = next(
                (opener for opener in map(self._speech_opener, lines_out) if opener in recent_openers),
                "",
            )
            if not clash:
                return lines_out
        # ⑤（自主流）：同一个开头在半小时里第二次出现就不说了，别让她像复读机
        outcome.notes.append(f"「{label}」那句又是拿「{clash}」开头的，这一拍不说了")
        return []
