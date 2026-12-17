"""持锁回复阶段：执行动作、检查晚到打断、记忆与记账。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from .. import agency as agency_rules
from ..json_actions import ParseResult, PlannedAction, raw_output_fields
from ..experience import SOURCE_KIND_CHAT
from ..state import WorldState
from ..mood import keyword_signal
from ._base import (
    MERGE_MAX_RESTARTS,
    MERGE_MAX_TEXTS,
    MessageContext,
    REPLY_INTERRUPTED,
    ReplyAccounting,
    ReplyOutcome,
    TickOutcome,
    _thought_text,
)

if TYPE_CHECKING:
    from .reply_pipeline import ReplySubsystem
    from .reply_intake import ReplyTurn
    from .reply_prompt import ReplyPrompt
    from .reply_generation import ReplyPlan


def new_outcome(self: ReplySubsystem, turn: ReplyTurn, prompt: ReplyPrompt) -> TickOutcome:
    """输出和引用按本轮决策隔离，不能挂到同组的其它会话。"""
    ctx, decision_id, input_event_ids = turn.ctx, turn.decision_id, turn.input_event_ids
    topic_snapshot, topic_source_snapshot = prompt.topic_snapshot, prompt.topic_source_snapshot
    outcome = TickOutcome(session_id=ctx.session_id)
    if ctx.receipt_driven:
        outcome.accounting = ReplyAccounting(
            session_id=ctx.session_id, user_id=ctx.user_id, user_name=ctx.user_name, dialogue=prompt.dialogue,
        )
    # 这一轮是**针对哪条会话**发生的：回显、工具执行、附带的图都跟它走。
    # 以前这里不设，落到 `_image_home` 的兜底就成了"代表会话"——群里的问题
    # 被回答在私聊就是这么来的（用户报的真机问题，2026-10-17）。
    outcome.speech_home = ctx.session_id
    # 触发这一轮的那句话：追问要拿它当上下文（她回的是哪一句、对方问的是什么）
    outcome.incoming_text = str(ctx.text or "")
    outcome.requester_user = str(getattr(ctx, "user_id", "") or "")
    outcome.topic_delivery = ReplyOutcome(ok=True, decision_id=decision_id, input_event_ids=input_event_ids,
        topic_snapshot=topic_snapshot, topic_source_snapshot=topic_source_snapshot,
        topic_request_text=ctx.text, topic_request_event_id=ctx.event_key)
    # 编号表按决策存（用户 m09933）：执行动作时要能换回**这一轮**渲染时的那张表，
    # 否则私聊/群聊各自渲染一次就会互相覆盖，她写的编号会指到别人头上。
    outcome.decision_id = decision_id
    outcome.live_segment_counter = 0
    # 这一轮真正交出去的图（编号 + 收藏状态 + 展示记账），M2 的续接要拿它当输入
    outcome.meme_images = list(ctx.meme_images or [])
    # 用户 m21077：预选清单里的「候选N」要能被 send_meme 认出来，否则她照着清单
    # 写编号也发不出去。find_meme 真跑过时以它给的候选为准。
    try:
        presets = getattr(self, "_meme_presets_by_decision", {}).pop(
            str(decision_id), []
        )
    except Exception:
        presets = []
    if presets and not outcome.meme_candidates:
        outcome.meme_candidates = [dict(item) for item in presets]
    # 这一轮是在哪儿发生的：日志里要标出来（她的存档与日志挂在组代表会话名下）
    outcome.place = ctx.session_id
    return outcome


async def apply_plan(
    self: ReplySubsystem, turn: ReplyTurn, state: WorldState, plan: ReplyPlan,
    outcome: TickOutcome, *, started: float, persona_text: str,
    variation_record: dict[str, Any], confirmed_decision: agency_rules.AgencyDecision | None = None,
) -> ReplyOutcome | None:
    """持锁执行。晚到消息可能废弃本次发言，检查通过前不能写聊天记录。"""
    ctx, parsed = turn.ctx, plan.parsed
    echo_marker = await self._event_marker(state)
    actions = await _execute(self, ctx, state, plan, outcome, confirmed_decision=confirmed_decision)
    if isinstance(actions, ReplyOutcome):
        return actions
    interrupted = await _late_interrupt(self, turn, state, outcome, started)
    if interrupted is not None:
        return interrupted
    await _extension_output(self, ctx, state, parsed, outcome)
    intimate = await _remember_turn(self, ctx, state, parsed, actions, outcome, echo_marker,
                                    already_recorded=confirmed_decision is not None)
    await _record_topics(self, turn, state, parsed)
    await _account_turn(
        self, ctx, state, parsed, actions, outcome, intimate=intimate,
        persona_text=persona_text, variation_record=variation_record,
    )
    return None


def _immediate_reply(actions: list[PlannedAction], parsed: ParseResult, session: str) -> list[PlannedAction]:
    """仅处理被动回话中的「出发 + 原窗答话」，不改日程、计划及跨窗发言。"""
    if (len(actions) == 2 and actions[0].type == "walk_to" and actions[1].type == "say"
            and not parsed.plan_mode and not parsed.cancel and not actions[1].interject
            and not actions[1].duration and actions[1].send_to in ("", session)):
        return [actions[1], actions[0]]
    return actions


def agency_preview(self, ctx, state, parsed):
    """只读预判。即时发言在首句前判定一次，收尾不得重掷。"""
    kind = agency_rules.normalize_kind(parsed.request_kind)
    profile = None
    if kind and kind not in agency_rules.AGENCY_HARD_KINDS and ctx.user_id:
        profile = self.profiles.view(ctx.session_id, ctx.user_id)
    return self._agency_gate(state, parsed, profile, now=self._now())


async def _execute(
    self: ReplySubsystem, ctx: MessageContext, state: WorldState, plan: ReplyPlan,
    outcome: TickOutcome, *, confirmed_decision: agency_rules.AgencyDecision | None = None,
) -> list[PlannedAction] | ReplyOutcome:
    parsed, actions, finish_reason = plan.parsed, plan.actions, plan.finish_reason
    node = self.node(state.node_id) or self.node(self.default_node_id())
    state.note_reasoning(parsed.reasoning, source="reply")
    self._log_reasoning_skips(parsed.reasoning, actions)
    # 这一轮她对**当前说话人**的好感变化（模型自己判断，代码再削一次上限）
    if ctx.user_id:
        applied = self.profiles.apply_reply_affinity(
            ctx.session_id,
            ctx.user_id,
            parsed.affinity_delta,
            reason=str((parsed.reasoning or {}).get("intent") or "聊了这一轮")[:60],
            now=self._now(),
        )
        if abs(applied) > 1e-9:
            outcome.notes.append(f"好感 {applied:+.2f}")
    # 被吵醒的迷糊窗口里只准说话：不然她一边"半睡半醒"一边出门逛街，看着很假
    if self._startled_active(state):
        allowed = {"say", "think"}
        kept = [item for item in actions if item.type in allowed]
        dropped = [item.type for item in actions if item.type not in allowed]
        if dropped:
            parsed.warnings.append(
                "被吵醒的这一轮只让她说话 / 想事情，已丢掉："
                + "、".join(dict.fromkeys(dropped))
            )
        actions = kept
        if not actions:
            return ReplyOutcome(
                ok=False,
                reasoning=parsed.reasoning,
                warnings=parsed.warnings,
                error="被吵醒的这一轮只允许说话",
                raw_text=parsed.raw_text,
                finish_reason=finish_reason,
                parse_repaired=parsed.parse_repaired,
                in_string_newlines=int(parsed.in_string_newlines or 0),
            )
    # T12 Step 1：她可以先问一句 / 说等会儿 / 只做一半——这是"真正的预期违背"。
    # 三条边界都由 `core/agency.py` 的纯函数管死：求助与急事永远照做、7 天最多
    # 2 次、本轮本来就有失败（warnings）就直接照做。放在 apply_cancel 之前、
    # 动作执行之前：这一轮要执行的动作集合在这里定下来，后面不再改。
    try:
        agency_kind = agency_rules.normalize_kind(
            getattr(parsed, "request_kind", "")
        )
        decision = confirmed_decision or agency_preview(self, ctx, state, parsed)
        # 用户 m00001：说出口的「等会儿」必须先落成一条真待办，才允许她这么回。
        # 落库失败就退回 comply——宁可不摆架子，也不许说一句兑现不了的承诺。
        decision = await self._commitment_decision(state, parsed, decision)
        # T12 Step 2：拦截点手里同时有"闸门改之前"和"改之后"的动作——只有这里
        # 才拿得到**真的** diff，这也是 agency_choice 里那对列表的唯一来源。
        agency_before = self._agency_action_signature(actions)
        agency_kept: list[str] = []
        agency_dropped: list[str] = []
        if decision.mode != "comply":
            agency_extra: list[str] = []
            agency_kept, agency_dropped = self._agency_apply(
                parsed, decision, extra_notes=agency_extra
            )
            # 只从**已经算好的**这一轮动作里剔掉被没收的那些（按对象身份比）：
            # 前面"被吵醒"之类的闸可能已经减过一次，从 parsed 重建会把它们放回来。
            actions = self._agency_visible_actions(parsed, actions)
            if agency_extra:
                outcome.notes.append(
                    f"自主选择（{decision.mode}）：{'；'.join(agency_extra)}"
                )
        agency_after = self._agency_action_signature(actions)
        # 只有"这一句真的在让她做事"（有点任务味）或者"她这轮没照做"才留流水：
        # 普通闲聊每轮都记一条，卡片会被"照做/没请求"刷满，反而看不出她的选择。
        if agency_kind or decision.mode != "comply":
            await self._record_agency_choice(
                state,
                decision,
                kind=agency_kind,
                kept=agency_kept,
                dropped=agency_dropped,
                actions_before=agency_before,
                actions_after=agency_after,
                request=agency_rules.clip_text(ctx.text, 40),
                intention_id=self._agency_current_intention_id(state),
                outcome=outcome,
            )
    except Exception as exc:  # noqa: BLE001 —— 出岔子就当"照做"，别弄丢这一轮
        self._log("warning", f"自主选择这一步没走成，按「照做」继续：{exc}")
    # T12 Step 3（E2）话题层：这一轮她有没有把话拐到自己身上、拐的那件事接上了没有。
    # **只记账 + 写待兑现，一个动作都不动**：字段不合规最多退回"照原样发出"。
    try:
        await self._apply_topic_steer(state, ctx, parsed, outcome=outcome)
    except Exception as exc:  # noqa: BLE001 —— 记不上账也不能挡住这一轮发言
        self._log("debug", f"话题层这一步没走成，按接话处理：{exc}")
    if confirmed_decision is not None:
        # 只有经确认的本窗纯 say 才走这里；发件箱、留档已逐句完成。
        self._mark_timeline(ctx, 'actions_done')
        return actions
    # 对方明确要求停下时，先把她的动作/安排停掉，再执行这一轮的动作
    await self.apply_cancel(state, parsed.cancel, ctx.text, outcome)
    actions = _immediate_reply(actions, parsed, ctx.session_id)
    await self._execute_actions(
        state, node, outcome, actions, depth=0, autonomous=False
    )
    # M3：同轮续接**一轮最多一次**（方案 §7）——她刚 `find_meme` 找到候选、
    # 或者刚收下一张而且说要发，就把候选 / 新编号交回给她（第二次调用）。
    # 放在动作执行之后、发送之前：她这一轮说的话和续接说的话同一批发出去。
    self._mark_timeline(ctx, 'actions_done')
    if await self._maybe_continue_meme(state, node, outcome):
        self._mark_timeline(ctx, 'meme_followup')
    return actions


async def _late_interrupt(
    self: ReplySubsystem, turn: ReplyTurn, state: WorldState, outcome: TickOutcome,
    phase3_started: float,
) -> ReplyOutcome | None:
    ctx, batch, decision_id = turn.ctx, turn.batch, turn.decision_id
    ctx_key, restarts = turn.ctx_key, turn.restarts
    # 「只要还没发出去就能打断」：动作这一段可能花很久，期间来的新消息
    # 仍然可以把这一轮作废——注意这时她的话还没写进留档、更没发出去。
    # 慢动作前已送达的发言不能再按“整轮未发生”释放；新输入留给下一轮。
    if outcome.live_messages or restarts >= MERGE_MAX_RESTARTS:
        return None
    # 取候选会把消息标记为已挑选；不允许打断时要原样留给下一轮。
    request = self.cancel_requested(ctx.session_id)
    if request is None and not (
        self._interrupt_pending() and self._interrupt_allowed(ctx.session_id)
    ):
        return None
    late = self._take_merge_texts(
        ctx.session_id,
        phase3_started,
        exclude_keys={
            key for key in (self.event_key_of(item) for item in batch) if key
        },
        exclude_text="" if ctx_key else ctx.text,
        limit=max(0, MERGE_MAX_TEXTS - len(batch)),
    )
    if not late:
        return None
    if request is not None:
        self._abort_records(ctx.session_id, [*batch, *late])
    else:
        self._release_records(ctx.session_id, [*batch, *late])
    self._log(
        "debug",
        f"这一轮还没发出去，被新消息打断（共 {len(late)} 条待回）",
    )
    self._note_interrupt(ctx.session_id)
    self.clear_cancel_request(ctx.session_id)
    # 用户要求「打断＝那一轮没发生过」：这一轮的决策作废，下一轮
    # 从同样的水位线重新读、重新生成。
    try:
        await self.db.call(
            "cancel_decision_for_regeneration", decision_id, now=self._now()
        )
    except Exception as exc:  # noqa: BLE001 - 回退失败也别卡住这一轮
        self._log("debug", f"被打断的这一轮没能回退决策：{exc}")
    # 被打断的不只是"这一轮"，还有她已经想好的那几句：不记下来，
    # 用户只会看到"她说了一半就没了"（2026-10-28 实机：两条 say
    # 已经生成，回合被新消息打断，聊天里和日志里都找不到）。
    dropped = [
        str(item).strip()
        for item in (outcome.messages or ())
        if str(item or "").strip()
    ]
    # 用户明确要求「打断＝那一轮等于没发生过」：新消息打断时不留
    # delivery_miss_note（她会以为自己说过、然后去补一句），
    # 只记事件用于排查。别的打断来源（脚本、控制台）仍保留那句话。
    # 先前捕获的请求已从引擎清除。只有晚到消息、没有显式取消时也是消息打断。
    caused_by_message = request is None or request.get("source") == "incoming_message"
    if dropped:
        try:
            if not caused_by_message:
                state.delivery_miss_note = (
                    "你刚才本来想把这几句说完，被新消息打断、没发出去："
                    + "；".join(f"「{text}」" for text in dropped[:3])
                    + "。想接着说就接着说完，不想提就算了。"
                )
                state.delivery_miss_at = self._now()
            await self._log_event(
                state,
                "speech_dropped",
                {"reason": "interrupted", "texts": [t[:120] for t in dropped]},
            )
        except Exception as exc:  # noqa: BLE001 - 记不上不连累这一轮
            self._log("debug", f"被打断的发言没记上：{exc}")
    return ReplyOutcome(
        ok=False,
        error=REPLY_INTERRUPTED,
        # 慢动作之前她已经说出口的那几句已经发出去了：调用方别再发，
        # 但也别当成"什么都没发生"
        live_messages=list(outcome.live_messages),
        live_sent=bool(outcome.live_messages),
        debug_messages=self.take_pending_echo(ctx.session_id),
    )


async def _extension_output(
    self: ReplySubsystem, ctx: MessageContext, state: WorldState, parsed: ParseResult,
    outcome: TickOutcome,
) -> None:
    # 扩展声明的结构化输出字段（v2 OutputField）：主插件不解释具体语义，
    # 只按声明形状清洗后统一转交；若扩展返回追加段落，接在本轮消息末尾（进留档、不占条数上限）。
    extra_text = ""
    if parsed.extra:
        here_sid = str(getattr(ctx, "session_id", "") or "")
        try:
            ext_res = await self.extensions.extra(
                state, parsed.extra, session_id=here_sid
            )
        except TypeError:
            ext_res = await self.extensions.extra(state, parsed.extra)
        if isinstance(ext_res, tuple):
            handled, extra_text = bool(ext_res[0]), str(ext_res[1] or "")
        else:
            handled = bool(ext_res)
        if handled:
            await self._log_event(
                state,
                "ext_fields",
                {
                    "fields": dict(parsed.extra),
                    "by": ctx.user_name or ctx.user_id,
                },
                outcome=outcome,
            )
        if not extra_text and hasattr(self.extensions, "reply_extra"):
            extra_text = await self.extensions.reply_extra(
                state, parsed.extra, session_id=here_sid
            )
    if extra_text:
        outcome.messages.append(extra_text)
        await self._log_event(
            state,
            "ext_reply_extra",
            {"chars": len(extra_text), "text": extra_text[:200]},
            outcome=outcome,
        )


async def _remember_turn(
    self: ReplySubsystem, ctx: MessageContext, state: WorldState, parsed: ParseResult,
    actions: list[PlannedAction], outcome: TickOutcome, echo_marker: int, *, already_recorded: bool = False,
) -> bool:
    # 宿主的普通气泡须等最终改写和平台回执；即时发言已由动作路径发送。
    messages = outcome.live_messages if ctx.receipt_driven else outcome.said_messages()
    if not already_recorded:
        remember_speech(self, state, ctx.session_id, messages, parsed.reasoning, outcome.at_targets)
    # 水位线不在这里推进：改成**确实发出去之后**由发送方通知
    # （见 main.py 里的 mark_chat_replied_by_session）。这样被丢弃的、
    # 或发送失败的回复不会把"这批消息已经回过"记下来，下一轮还会看到它们。
    if outcome.accounting is None:
        self.note_chat_note(state, parsed.chat_note, ctx.session_id)
    else:
        outcome.accounting.draft = tuple(outcome.said_messages())
        outcome.accounting.chat_note = parsed.chat_note
        outcome.accounting.memory = parsed.memory
        outcome.accounting.open_topic = parsed.open_topic
        outcome.accounting.own_topic = parsed.own_topic
        outcome.accounting.own_topic_done = parsed.own_topic_done
        outcome.accounting.intent = parsed.intent
        outcome.accounting.has_open_topics = bool(state.open_topics)
    # 这一轮算不算"亲密互动"：亲昵口吻 / 肢体接触动作走更宽的效价量程
    # （闲聊那本账一点没松，见 _intimate_turn）。
    intimate = self._intimate_turn(state, parsed, actions)
    # 模型自己标的心情变化（主路径）：只在这一轮是她真的跟人说话时接受，
    # 自主轮不写，免得她凭空给自己加心情。
    if parsed.valence_delta:
        self._apply_valence_delta(state, parsed.valence_delta, intimate=intimate)
    # 「他还有件没说完的事」：记下来，之后到点可以接一句
    if outcome.accounting is None:
        self.note_open_topic(state, ctx, parsed.open_topic)
    # 「你心里搁着的事」：她自己的事，挂着，会自己淡掉
    if parsed.heart_knot:
        self.note_heart_knot(state, parsed.heart_knot, about=str(ctx.user_id or ""))
    # 「他这笔账我记着了」：冲人的，会让她对他冷一档，而且只在他面前提
    if parsed.grudge:
        self.note_grudge(
            state,
            parsed.grudge,
            user_id=str(getattr(ctx, "user_id", "") or ""),
            user_name=str(getattr(ctx, "user_name", "") or ""),
            session_id=str(getattr(ctx, "session_id", "") or ""),
        )
    # 「他道歉了 / 补上了」：那笔账划掉
    if parsed.forgive:
        self.resolve_grudge(state, user_id=str(getattr(ctx, "user_id", "") or ""))
    if outcome.accounting is None:
        await _remember_promises(self, state, ctx, parsed)
    # 对方的口吻：模型判的优先，没判才用关键词表兜底（表只认字面，会认错反话）
    # 带上"谁说的"：同样一句难听的，亲近的人说她更受伤（见 _tone_magnitude）
    await self._apply_tone_pulse(
        state,
        parsed.tone or keyword_signal(ctx.text),
        user_id=str(getattr(ctx, "user_id", "") or ""),
        outcome=outcome,
        intimate=intimate,
    )
    # 「这一轮她确实在被人陪着说话」：孤独感落一小截（有每小时上限）。
    # 群里没点到她的旁观、插件命令、以及她这轮压根没接话，都不算。
    dropped = self._company_relief(state, ctx, parsed)
    if dropped > 0:
        outcome.notes.append(f"有人陪着说话：孤独感 -{dropped:.3f}")
    # 记下来给下一轮抽声音样例用：模型判的口吻比关键词表准得多
    state.last_user_tone = str(parsed.tone or "")
    # 主模型判的"这句在跟谁说话"：它比结构化信息看得多（没有 @ 的一句
    # 「你倒是说啊」它也能判出来），所以它说是别人就信它
    self._mark_reply_addressing(state, ctx, parsed.addressing)
    await self._echo_events_since(state, outcome, echo_marker)
    # 模型顺手给的总结只当"写记忆时的提示"，不单独落成一条记忆
    if outcome.accounting is None:
        self.note_memory_hint(state, parsed.memory)
    return intimate


async def _record_topics(
    self: ReplySubsystem, turn: ReplyTurn, state: WorldState, parsed: ParseResult,
) -> None:
    ctx, batch = turn.ctx, turn.batch
    # Only a validated proposal becomes a topic; memory retains its own role.
    if parsed.topic_proposal and self.topics_enabled():
        from ..topic_proposal import validate_topic_proposal
        allowed_source_ids = [self.event_key_of(record) for record in batch if self.event_key_of(record)]
        try:
            sources = await self.db.call("get_source_events_by_ids", allowed_source_ids, scope_id=self.topic_scope(ctx.session_id))
            proposal_result = validate_topic_proposal(parsed.topic_proposal, allowed_source_event_ids=allowed_source_ids, sources=sources, scope_id=self.topic_scope(ctx.session_id), now=self._now())
            proposal = proposal_result.proposal
            if proposal:
                data = proposal if isinstance(proposal, dict) else vars(proposal)
                await self.register_source_topic(state, summary=data["summary"], source_kind=SOURCE_KIND_CHAT,
                    facts=tuple(str(row.get("raw_text") or row.get("model_text") or "") for row in sources.values()),
                    source_event_ids=data["source_event_ids"], importance=0.6,
                    details={"session": ctx.session_id, "share_angle": data.get("share_angle", ""), "relevant_contexts": data.get("relevant_contexts", [])},
                    sensitivity=data.get("visibility", {}).get("sensitivity", "private"),
                    # 当事人只认说话的人：这一轮是 ctx.user_id 在说
                    person_ids=(str(ctx.user_id or ""),),
                    persons=data.get("visibility", {}).get("subject_ids", ()),
                    origin_session_id=ctx.session_id)
        except Exception as exc:
            self._log("warning", f"谈资提案来源不可验证，拒绝登记：{exc}")
    # T8-2 即时通道：这一轮听到/想到的一件事，过质量闸后做成谈资（每轮最多 1 条）。
    # 来源就是本轮这批消息；同一 source 只说一次由 record_chat_share 判。
    if parsed.share and self.topics_enabled():
        from ..topic_policy import HEARD_IN_GROUP, HEARD_IN_PRIVATE
        share_sources = [self.event_key_of(record) for record in batch if self.event_key_of(record)]
        share_facts: list[str] = []
        try:
            if share_sources:
                share_rows = await self.db.call("get_source_events_by_ids", share_sources, scope_id=self.topic_scope(ctx.session_id))
                share_facts = [str(row.get("raw_text") or row.get("model_text") or "")
                               for row in (share_rows or {}).values()]
        except Exception as exc:
            self._log("debug", f"谈资来源读不出来，这次只按摘要记：{exc}")
        await self.record_chat_share(
            state, parsed.share, source_event_ids=share_sources,
            facts=tuple(share_facts), session_id=ctx.session_id,
            heard_in=(HEARD_IN_PRIVATE if ctx.is_private else HEARD_IN_GROUP),
            speaker=str(ctx.user_id or ""),
        )


async def _remember_promises(self, state, ctx, parsed):
    # 「我自己答应过的事」：她自己的账本，跟 open_topic 正好对称
    if parsed.own_topic:
        self.note_own_topic(
            state,
            parsed.own_topic,
            user_id=str(getattr(ctx, "user_id", "") or ""),
            user_name=str(getattr(ctx, "user_name", "") or ""),
            session_id=str(getattr(ctx, "session_id", "") or ""),
        )
    if parsed.own_topic_done:
        self.mark_own_topic_done(
            state, user_id=str(getattr(ctx, "user_id", "") or "")
        )
    # C（T12 Step 2 修）：她自己说"我要去做某件事"才算她自己的打算。
    # 以前这一步是系统从 own_topics 里猜的；现在只有回复里真的写了 intent
    # 才立（空话/占位在解析层就被挡掉了，见 json_actions._parse_self_intent）。
    if parsed.intent:
        await self._note_self_intention(
            state,
            parsed.intent,
            session_id=str(getattr(ctx, "session_id", "") or ""),
        )
    self.mark_open_topics_asked(state, ctx)


def spawn_cold(self, job):
    task = asyncio.create_task(self._run_cold_accounting(job))
    self._cold_tasks.add(task)
    task.add_done_callback(self._cold_tasks.discard)


async def confirm_accounting(engine, outcome: ReplyOutcome, session_id: str, lines: list[str]):
    """本窗最后一次回执后消费一次；外发到别处的内容不属于这里。"""
    pending = getattr(outcome, 'accounting', None)
    if pending is None or pending.session_id != session_id:
        return
    outcome.accounting = None
    if not lines:
        return
    job = pending.job
    if pending.draft == tuple(lines):
        if (pending.chat_note or pending.memory or pending.open_topic or pending.has_open_topics
                or pending.own_topic or pending.own_topic_done or pending.intent):
            async with engine.session_state(session_id) as state:
                engine.note_chat_note(state, pending.chat_note, session_id)
                engine.note_memory_hint(state, pending.memory)
                engine.note_open_topic(state, pending, pending.open_topic)
                await _remember_promises(engine, state, pending, pending)
    elif job:
        # 改写、拒收、未知或让话：不能采用含未发尾句的整轮摘要。
        job['inline_filled'].update(memory=False, chat_note=False, open_topic=False, own_topic=False)
    if job:
        job['bot_messages'] = list(lines)
        spawn_cold(engine, job)


async def _account_turn(
    self: ReplySubsystem, ctx: MessageContext, state: WorldState, parsed: ParseResult,
    actions: list[PlannedAction], outcome: TickOutcome, *, intimate: bool,
    persona_text: str, variation_record: dict[str, Any],
) -> None:
    if variation_record.get("applied"):
        # 这一轮真的损了一句：把轮次号写进 state（键 = state.session_id），
        # 接着这几轮不再换说法（min_gap）。写进 state 才扛得住重启——
        # 上一版写在内存 dict 里，而且写用 ctx.session_id、读用 state.session_id。
        self._mark_variation(state, int(getattr(state, "chat_seq", 0) or 0))
    # v3.1.0 冷路径异步记账：热路径保留 intent 与核心回复，事后记账（记忆/好感/话题等）
    # 冻结 mood_version；宿主回执模式先挂到结果上，发送完成后再启动。
    self._maybe_spawn_cold_accounting(
        state=state,
        ctx=ctx,
        parsed=parsed,
        outcome=outcome,
        persona_text=persona_text,
        intimate=intimate,
    )
    await self._log_event(
        state,
        "reply",
        {
            "user": ctx.user_name or ctx.user_id,
            "wake": ctx.is_wake,
            # 已经即时发出去的那几句也要算：日志里记的是她这一轮说过的全部话
            "messages": outcome.said_messages(),
            "reasoning": parsed.reasoning,
            "actions": [item.type for item in actions],
            "plan_mode": parsed.plan_mode,
            "cancel": parsed.cancel,
            # 模型原话 + 解析时丢掉的东西：以后排查"她为什么没做这件事"不用再猜
            # 原始 JSON 不再截成 500 字（用户 m5973：要"原原本本看整个 json"）。
            # 调试页要真能照原样读，事件库也留得下；只有极端长才截到 2 万。
            # 用户 m00001 的 M2：**保留换行**（以前走 `_clip_text` 会把裸换行压成
            # 半角空格，日志里就看不出模型到底在哪折了行）。`raw_output_fields`
            # 不碰换行，顺带把密钥擦掉、超限时标出总字数；空文本返回 {}。
            "raw": raw_output_fields(parsed.raw_text, limit=20000).get("raw_output", ""),
            "warnings": list(parsed.warnings),
            # 用户 m00001：这一轮的 JSON 是靠**修复**才读出来的（字符串里的裸换行 /
            # 被换开的键名）。只在真修过时才写这两个键，干净轮次的事件结构不变；
            # ``in_string_newlines`` 就是"今天又撞上折行节点几次"的统计口径。
            **(
                {
                    "parse_repaired": parsed.parse_repaired,
                    "in_string_newlines": int(parsed.in_string_newlines or 0),
                }
                if parsed.parse_repaired
                else {}
            ),
            # 用户 m00001：**有警告**的这一轮（动作被丢弃 / 不可用 / 目标不认识）
            # 额外留一份结构化原文（长度 + 头 200 字），和 reply_repair 事件对齐；
            # 干净的成功轮次只有上面那条 "raw"，不再多存一份。
            **(raw_output_fields(parsed.raw_text) if parsed.warnings else {}),
            "auto_travel": list(outcome.auto_travel),
            # 这一轮用的是哪个表达格、实际允许几条：日志页能直接对照
            "style_cell": state.last_style_cell,
            "say_limit": int(state.last_say_limit or 0),
            # 模型自己标的心情变化（正 = 变好，负 = 变差）
            "valence_delta": round(float(parsed.valence_delta or 0.0), 3),
            # 对方这一轮的口吻（模型判的）：信号不对时，日志里能一眼看出来
            "tone": str(parsed.tone or ""),
            # 这句是在跟谁说话（模型判的）：判成 "others" 时这一条会被标出来
            "addressing": str(parsed.addressing or ""),
            # 这一轮生成出来的图（生图 / 出图的动作）：日志里能看出贴了几张
            "images": len(self._group_images(outcome)),
            # 模型有没有说她这句在等人回话（用户 m14293：日志里要能看见）。
            # ``None`` = 模型没给这个字段，后端会退回字面判断。
            "expects_reply": parsed.expects_reply,
            # 模型写的 send_to 最后落到哪（raw → 会话标签 → 发/不发）
            "targets": list(outcome.target_notes),
            # 她这一轮想引用哪句、对上了没有（用户 m14293）
            "quote": dict(outcome.quote_log or {}),
            "at_targets": list(outcome.at_targets or []),
            # 这一轮的表达变奏（阶段G）：为什么换 / 没换、用了哪种说法、
            # 力度、筛子点数、依据的事实来源。没开变奏时是空表。
            "variation": dict(variation_record),
        },
        persona_id=ctx.persona_id,
        place=ctx.session_id,
        origin_session=ctx.session_id,
    )


def remember_speech(self, state, session_id, messages, reasoning, at_targets):
    """调用者持有会话锁。只在决定发送结果后更新三个对话视图。"""
    thought = _thought_text(reasoning)
    at_records_for_chat = [
        {
            "id": str(uid),
            "name": self._user_label(state, str(uid)) or str(uid),
            "self": False,
        }
        for uid in list(at_targets or [])
        if str(uid).strip()
    ]
    for seg_idx, message in enumerate(messages):
        recorded = state.note_chat(
            user_id="__self__",
            name=state.bot_current_nickname or state.bot_base_nickname or "你",
            text=message,
            now=self._now(),
            keep=self.chat_history_limit(),
            is_self=True,
            thought=thought,
            at=at_records_for_chat if seg_idx == 0 and at_records_for_chat else None,
            origin=session_id,
        )
        state.note_reply(message, session_id=session_id)
        self.note_dialogue(state, text=message, is_self=True)
        # 这句话是在哪个会话里说的：留档只有一份，来源要标出来。
        # 用 note_chat 的返回值定位那一条（重复没记时是 None → 什么都不改）
        self._tag_chat_origin(state, session_id, recorded)
