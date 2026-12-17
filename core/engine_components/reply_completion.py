"""回复收尾：扩展替换、静默、额度与投递结果。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..state import WorldState
from ._base import ReplyOutcome, TickOutcome

if TYPE_CHECKING:
    from .reply_pipeline import ReplySubsystem
    from .reply_intake import ReplyTurn
    from .reply_prompt import ReplyPrompt
    from .reply_generation import ReplyPlan


async def finish_turn(
    self: ReplySubsystem, turn: ReplyTurn, state: WorldState, prompt: ReplyPrompt,
    plan: ReplyPlan, outcome: TickOutcome,
) -> ReplyOutcome:
    """完成决策并交回待投递结果；这里不把 ready_to_send 当成发送成功。"""
    ctx, decision_id, input_event_ids = turn.ctx, turn.decision_id, turn.input_event_ids
    topic_snapshot, topic_source_snapshot = prompt.topic_snapshot, prompt.topic_source_snapshot
    parsed, by_model, reason = plan.parsed, plan.silent, plan.silent_reason
    # 前面的门禁（被叫醒等）攒下的回显排在最前面——它们本来就发生在这轮之前。
    pending = self.take_pending_echo(ctx.session_id)
    # 引用不再有"档位"（用户 m09933）：不默认引用触发她的那条，只有她自己
    # 写了编号才引用。所以这里没有 quote_hint 要算了。
    if outcome.said_messages() or outcome.routed or outcome.routed_images:
        # 她真的开口了（哪怕只是私下补了一句）：记进本小时的被动回复额度
        # 锁内更新额度；扩展和错字处理仍使用动作阶段传入的 state。
        async with self.session_state(ctx.session_id) as locked_state:
            self._count_passive_reply(locked_state)
    # 扩展可以决定"这一轮她**到底发什么**"（H 模式：整段正文由扩展写出来）。
    # 返回 None = 照常发；返回空串 = 这一轮她的独立发言被静默（什么都不发）；
    # 返回文本 = 用这段原样替换她本来要发的内容。
    silenced = False
    if outcome.messages:
        raw_text = "\n".join(
            str(item) for item in outcome.messages if str(item).strip()
        )
        try:
            picked = await self.extensions.reply_replace(
                state, raw_text, session_id=ctx.session_id
            )
        except Exception:
            picked = None  # 扩展出错 = 不干预：绝不能因为扩展有问题就发不出话
        if picked is not None:
            if str(picked).strip():
                self._apply_reply_replacement(outcome, str(picked), session_id=ctx.session_id, raw=raw_text)
            else:
                # 静默：连"只说给别的会话"的那几句也一起收掉——这一轮她什么都没发。
                # 只消费本次调度，不推进实际发言水位线。
                outcome.messages = []
                outcome.routed = {}
                outcome.routed_images = {}
                outcome.live_messages = []
                silenced = True
        else:
            # 仅在未被扩展接管改写时，才对日常短回复按概率注入错字 + 正字自纠
            self._maybe_inject_typo(state, outcome)
    if by_model:
        # 她自己说了这一轮不开口：要说的话在解析时已经丢掉（别的动作上面照常跑完了），
        # 这里只把这一轮标成"回过话但不发声"。交给调用方的语义和扩展静默一样
        # （结束调度、别再发、也别落回主人格），日志上靠 silent_by_model 区分是谁的主意。
        silenced = True
    if outcome.said_messages() and not silenced:
        async with self.session_state(ctx.session_id) as locked_state:
            await self._promote_queued_help_after_reply(locked_state, outcome, ctx.session_id)
    await self.db.call("finish_decision", decision_id,
        "decided_silent" if silenced and not (self._group_images(outcome) or outcome.routed_images or outcome.routed or outcome.live_messages or outcome.messages) else "ready_to_send",
        now=self._now())
    flush_fn = getattr(self.extensions, "flush_post_turn", None)
    if callable(flush_fn):
        try:
            await flush_fn(str(ctx.session_id or ""))
        except Exception:
            pass
    emit_fn = getattr(self.extensions, "emit_event", None)
    if callable(emit_fn):
        try:
            await emit_fn(
                "reply.sent",
                session_id=str(ctx.session_id or ""),
                payload={
                    "messages": list(outcome.said_messages()),
                    "silenced": bool(silenced),
                    "user_id": str(ctx.user_id or ""),
                },
            )
        except Exception:
            pass
    allowed_topic_ids = {str(row.get("topic_id") or "") for row in topic_snapshot}
    validated_used_ids = [key for key in parsed.used_topic_ids if key in allowed_topic_ids]
    return ReplyOutcome(
        decision_id=decision_id, input_event_ids=input_event_ids,
        topic_snapshot=topic_snapshot, used_topic_ids=validated_used_ids,
        topic_source_snapshot=topic_source_snapshot,
        topic_request_text=ctx.text, topic_request_event_id=ctx.event_key,
        incoming_text=str(ctx.text or ""),
        receipt_driven=ctx.receipt_driven, context_keys=prompt.context_keys,
        accounting=outcome.accounting,
        yield_between_bubbles=bool(ctx.receipt_driven and plan.actions and not silenced
            and all(a.type == 'say' and not a.send_to for a in plan.actions)
            and not (outcome.routed or outcome.routed_images or outcome.live_messages
                     or outcome.recall_quirks or pending or outcome.debug_messages)),
        expects_reply=parsed.expects_reply,
        addressed_user=str(ctx.user_id or ""),
        pending_speech_bindings={target: list(rows) for target, rows in outcome.pending_speech_bindings.items()},
        requires_generation_bindings=outcome.requires_generation_bindings,
        # 只要她在**任何地方**说了话，这一轮就算成立（不然只写私聊那句时
        # 会被判成"没产生对外发言"，交回主人格又多回一条）；被静默的一轮
        # 也算成立——那句话已经处理过了，只是没发出去。
        ok=bool(
            outcome.said_messages() or outcome.routed or outcome.routed_images
        )
        or silenced,
        silenced=silenced,
        silent_by_model=by_model,
        silent_reason=reason,
        # 静默时只标记调度处理完毕：只算当前会话，别处那几句已经被收掉了
        replied_sessions=[str(ctx.session_id)] if silenced else [],
        messages=list(outcome.messages),
        # 已经即时发出去的那几句：调用方别再发一遍，但日志与额度要算上
        live_messages=list(outcome.live_messages),
        live_sent=bool(outcome.live_messages),
        images=self._group_images(outcome),
        routed={
            str(key): list(value)
            for key, value in (outcome.routed or {}).items()
            if list(value)
        },
        routed_images={
            str(key): list(value)
            for key, value in (outcome.routed_images or {}).items()
            if list(value)
        },
        # 引用不再有档位（用户 m09933）：不默认引用，只响她自己写的编号
        quote_message_id=str(getattr(outcome, "quote_message_id", "") or ""),
        at_targets=list(getattr(outcome, "at_targets", []) or []),
        recall_quirks=dict(getattr(outcome, "recall_quirks", {}) or {}),
        reasoning=parsed.reasoning,
        warnings=parsed.warnings,
        tail=parsed.tail,
        leading_text=parsed.leading_text,
        debug_messages=pending + list(outcome.debug_messages),
        debug_positions=[0] * len(pending) + list(outcome.debug_positions),
        error=(
            ""
            if (
                outcome.said_messages()
                or outcome.routed
                or outcome.routed_images
                or by_model
            )
            else "模型没有产生对外发言"
        ),
    )
