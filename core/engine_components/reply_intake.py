"""回复入口：前置判断、批次登记和原子合并。"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .. import agent_tasks as agent_ledger, agent_supervision as supervision
from ..db import silent_decision_reclaimable
from ._base import (
    MERGE_MAX_RESTARTS,
    MERGE_MAX_TEXTS,
    MERGE_WINDOW_SECONDS,
    MessageContext,
    REPLY_INTERRUPTED,
    REPLY_MUTED,
    ReplyOutcome,
)

if TYPE_CHECKING:
    from .reply_pipeline import ReplySubsystem


@dataclass(slots=True)
class ReplyTurn:
    """一次登记、可能多次生成的消息批次。只在本次 handle_reply 内持有。"""

    ctx: MessageContext
    decision_id: str
    input_event_ids: list[str]
    batch: list[dict[str, Any]]
    texts: list[str]
    ctx_key: str
    wait_started: float
    restarts: int = 0


async def preflight(self: ReplySubsystem, ctx: MessageContext) -> ReplyOutcome | None:
    """在合并消息前处理拒绝、正在运行的任务、回复限额和求助事件。"""
    if not self.is_enabled(ctx.session_id):
        return ReplyOutcome(ok=False, error="会话未启用")
    # 临时会话已经收尾（``ended``）：这条消息本该在适配层就被吞掉，这里再兜一层，
    # 免得别的入口（自主行为、测试直调）又把她说的话发出去（需求 5）。
    if self.temp_ended(ctx.session_id):
        return ReplyOutcome(ok=False, error="临时会话已结束")
    if not self._passes_safety(ctx.text):
        return ReplyOutcome(ok=False, error="命中内容安全屏蔽词")

    # Only the initiator or account owner may steer this exact live task.
    tid = self.agent_task_id(ctx.session_id)
    if tid and ctx.user_id:
        task = await self.db.call('get_agent_task', tid)
        cp = agent_ledger.checkpoint_of(task)
        owner = self.is_owner(ctx.user_id)
        if (task and task.get('session_id') == ctx.session_id and
                (owner or (ctx.user_id == cp.get('requested_by') and
                           self.agent_executors.permits('member', ctx.user_id, ctx.session_id)))):
            intent = await supervision.ask(self, ctx.session_id, 'control', {
                'goal': task.get('goal'), 'utterance': ctx.text})
            choice = intent.get('intent')
            amendment = supervision.short(intent.get('amend'), 200)
            if choice == 'clarify':
                question = supervision.short(intent.get('question'), 280)
                return ReplyOutcome(ok=True, messages=[question] if question else [])
            if (choice == 'cancel' or (choice == 'amend' and amendment and amendment in ctx.text)):
                if (self.agent_task_id(ctx.session_id) != tid or not self.is_enabled(ctx.session_id)
                        or not (self.is_owner(ctx.user_id) or (ctx.user_id == cp.get('requested_by')
                                and self.agent_executors.permits('member', ctx.user_id, ctx.session_id)))):
                    return ReplyOutcome(ok=True, messages=[])
                applied = self.request_agent_task_control(ctx.session_id, cancel=choice == 'cancel',
                                                          amend=amendment if choice == 'amend' else '')
                line = await supervision.notice(self, ctx.session_id, operation=choice,
                    accepted=applied['ok'], status=applied.get('status'), reason=applied.get('reason'),
                    fact='这里只确认是否接收控制请求，不代表任务已停止或完成')
                return ReplyOutcome(ok=True, messages=[line] if line else [])

    # 压测护栏：本小时被动回复额度用完了就接管但静默（不落回主人格）
    async with self.session_state(ctx.session_id) as state:
        allowed = self._passive_reply_allowed(state)
        if not allowed:
            used, limit = self.reply_quota(state)
            await self._log_event(
                state,
                "engagement",
                {"reason": "被动回复触顶，这条静默", "used": used, "limit": limit},
                place=ctx.session_id,
            )
    if not allowed:
        return ReplyOutcome(ok=False, error=REPLY_MUTED)

    # 她正在等群友拿主意：这条回应先给事件线看一眼。
    # 能消化（是冲着这件事说的）就由事件线走完剩下的流程；完全无关就照常回复。
    try:
        consumed = await self._consume_help_reply(ctx)
    except Exception as exc:
        self._log("warning", f"处理求助回应失败：{exc}")
        consumed = None
    return consumed


async def begin_turn(self: ReplySubsystem, ctx: MessageContext) -> ReplyTurn | ReplyOutcome:
    """选取尚未回答的输入，先登记决策，再允许生成。"""
    # 「合并重启」：她还在调模型时又来了新消息，就把几条并成一次请求重新发起。
    # 只在还没开始发送的窗口里做（最多 MERGE_MAX_RESTARTS 次），所以不会有"说了半句又改口"。
    # 先等一个「安静期」：对方连着打字就等他打完，一起回（新消息会刷新计时）
    # 真的 @ 了她（群里的 @）就不等：@ 的意思是现在答我。私聊不算——那里
    # 连着打三行是常态，合并窗口正是为它准备的。
    direct_mention = bool(ctx.is_mentioned and not ctx.is_private)
    wait_started = time.monotonic()
    await self._wait_for_quiet(ctx.session_id, direct=direct_mention)
    # 这一轮要回的就是一个**显式 batch**：触发她的那条 + 安静期里并进来的几条。
    # batch 是这一轮唯一的数据源（排序 / 去重 / 渲染 / 释放都看它），
    # 后面合并重启也只是往同一个 batch 里追加。
    batch = self._start_reply_batch(ctx)
    ctx_key = ctx.event_key
    early = self._take_merge_texts(
        ctx.session_id,
        wait_started,
        exclude_keys={ctx_key} if ctx_key else set(),
        exclude_text="" if ctx_key else ctx.text,
        window=max(MERGE_WINDOW_SECONDS, time.monotonic() - wait_started + 1.0),
        limit=max(0, MERGE_MAX_TEXTS - len(batch)),
    )
    # 上一轮被打断时还回来的那几句：它们本来就该被回答，这一轮要接着读（m09370）
    revived = self._adopt_interrupted_records(ctx.session_id)
    # 按真实到达顺序排：她要回的是"对方连着说的这几句"，顺序反了模型会读成两轮对话
    batch = self._sort_reply_batch([*batch, *early, *revived])
    for record in batch:
        record["absorbed"] = True
        record["picked"] = True
    if self.is_event_command(ctx.text):
        # 「/vw event h」这种指令是开关，不是他说的话：原样交给她，她会一本正经地
        # 回一句"你怎么又敲这指令"。换成一句世界内的话，让她按"他刚把这一场开了起来"往下接。
        command_record = next(
            (record for record in batch if record.get("trigger")), None
        )
        if command_record is not None:
            command_record["text"] = "（他把这一场开了起来）"
            command_record["model_text"] = command_record["text"]
            batch = [command_record]
    # 已经回过的消息不许再进这一批（用户 m10822：上一轮被打断但话其实发出去了，
    # 记录被还回队列，下一轮再拼进来就撞 "event already answered by another batch"）。
    answered = await self._answered_event_keys(
        ctx.session_id,
        [self.event_key_of(record) for record in batch],
    )
    if answered:
        kept = [
            record
            for record in batch
            if self.event_key_of(record) not in answered
        ]
        dropped = len(batch) - len(kept)
        self._log(
            "debug",
            f"[virtual_world] {dropped} 条消息已经被别的批次回过，这一轮不再拼进 batch",
        )
        for record in batch:
            if self.event_key_of(record) in answered:
                record["answered_elsewhere"] = True
        batch = kept
        if not batch:
            return ReplyOutcome(
                ok=False,
                error="这几句已经被回过了，不再重复生成",
            )
    texts = [self._record_text(record) for record in batch]
    # 这一轮实际回了哪几条：等真的发出去了再拿去推水位线
    self._remember_replied_batch(batch)
    input_event_ids = list(dict.fromkeys(self.event_key_of(record) for record in batch if self.event_key_of(record)))
    decision_id = hashlib.sha256(json.dumps([ctx.session_id, input_event_ids], ensure_ascii=False).encode()).hexdigest() if input_event_ids else uuid.uuid4().hex
    config_version = hashlib.sha256(self.world.model_dump_json().encode()).hexdigest()
    try:
        for record in batch:
            await self.remember_source_event(record)
        existing_decision = await self.db.call("get_decision", decision_id)
        if existing_decision:
            status = str(existing_decision.get("status") or "")
            # 上一次同一个批次没走完（被打断 / 出错），库里只留了个 pending：
            # 那一轮什么都没发出去，同一个批次重跑一次是**重试**，不是重复生成。
            # 只有真发出去过（outbox 封口）或真动过外部东西（side_effects）才拦。
            # 被打断的那一轮落的是 ``cancelled`` + ``cancelled_for_regeneration``：
            # outbox 没封、没有副作用，它同样"什么都没发出去"，同一个批次
            # （被打断的话 + 新来的话）当然要能重新生成（用户 m09370）。
            cancelled_for_regeneration = (
                status == "cancelled"
                and str(existing_decision.get("error") or "")
                == "cancelled_for_regeneration"
            )
            retryable = (
                (status in ("pending", "failed") or cancelled_for_regeneration)
                and not existing_decision.get("outbox_sealed")
                and not existing_decision.get("side_effects")
            )
            # 沉默终态不是"这件事办完了"：同一条消息被平台重投时身份完全相同
            # （``decision_id = sha256(会话 + 事件集合)``），这里不放宽就一定早退 →
            # 用户看到的是"她没回"。过了接管窗口（``DECISION_SILENT_RECLAIM_SECONDS``）
            # 就当重做一次；窗口内仍然安静，免得一轮生成还没跑完就被重复接手。
            if (
                not retryable
                and status == "decided_silent"
                and not existing_decision.get("outbox_sealed")
                and silent_decision_reclaimable(
                    status, existing_decision.get("updated_at"), self._now()
                )
            ):
                retryable = True
                self._log("debug", "同一批消息重投且沉默终态已过接管窗口，允许重做")
            if not retryable:
                self._replied_batch_keys.pop(ctx.session_id, None)
                self._drop_replied_batch_texts(ctx.session_id)
                return ReplyOutcome(ok=False, decision_id=decision_id, input_event_ids=input_event_ids,
                    error=f"持久批次已存在（{existing_decision.get('status', 'unknown')}），停止重复生成和副作用，等待恢复处理")
            self._log("debug", f"同一批次上次没走完（{status or 'unknown'}），这一轮重试")
        await self.db.call("begin_decision", decision_id, scope_id=self.topic_scope(ctx.session_id), session_id=ctx.session_id,
                           event_ids=input_event_ids, config_version=config_version, now=self._now(),
                           # 同一批消息在配置变更之后重试：身份（会话 + 事件集合）没变，
                           # 变的只是配置哈希——那是合法的新快照，不该判成漂移把这一轮回掉
                           refresh_config_version=True)
    except Exception as exc:
        self._replied_batch_keys.pop(ctx.session_id, None)
        self._drop_replied_batch_texts(ctx.session_id)
        return ReplyOutcome(ok=False, error=f"无法持久登记处理批次：{exc}")
    return ReplyTurn(
        ctx=ctx, decision_id=decision_id, input_event_ids=input_event_ids,
        batch=batch, texts=texts, ctx_key=ctx_key, wait_started=wait_started,
    )


async def merge_arrivals(
    self: ReplySubsystem, turn: ReplyTurn, *, attempt: int, started: float
) -> bool | ReplyOutcome:
    """True 重问，False 沿用已生成的回复；被打断时直接返回本轮结果。"""
    ctx, batch = turn.ctx, turn.batch
    ctx_key, decision_id = turn.ctx_key, turn.decision_id
    wait_started = turn.wait_started
    if attempt >= MERGE_MAX_RESTARTS or len(batch) >= MERGE_MAX_TEXTS:
        return False
    # 轮次总预算：这一轮已经拖得太久，就别再为新到的消息重来一版。
    # 手上这一版是好的，照发；新那几条不在这一批里、水位线也不会推它们，
    # 它们会走自己那一轮（宁可她分两次答，也不让一条回复拖成几分钟）。
    budget = float(
        getattr(self.world.limits, "reply_round_budget_seconds", 0.0) or 0.0
    )
    if budget > 0 and (time.monotonic() - wait_started) >= budget:
        self._log(
            "debug",
            f"这一轮回复已经花了 {time.monotonic() - wait_started:.1f} 秒"
            f"（上限 {budget:.0f} 秒），不等新消息了，先答手上这几条",
        )
        return False
    merged = self._take_merge_texts(
        ctx.session_id,
        started,
        exclude_keys={
            key for key in (self.event_key_of(item) for item in batch) if key
        },
        exclude_text="" if ctx_key else ctx.text,
        limit=max(0, MERGE_MAX_TEXTS - len(batch)),
    )
    if not merged:
        return False
    if self.cancel_pending(ctx.session_id) or (
        self._interrupt_pending() and self._interrupt_allowed(ctx.session_id)
    ):
        if self.cancel_pending(ctx.session_id):
            self._abort_records(ctx.session_id, [*batch, *merged])
        else:
            self._release_records(ctx.session_id, [*batch, *merged])
        self._note_interrupt(ctx.session_id)
        self.clear_cancel_request(ctx.session_id)
        await self.db.call("cancel_decision_for_regeneration", decision_id, now=self._now())
        return ReplyOutcome(ok=False, error=REPLY_INTERRUPTED, debug_messages=self.take_pending_echo(ctx.session_id))
    merged_event_ids = list(dict.fromkeys(self.event_key_of(record) for record in merged if self.event_key_of(record)))
    try:
        for record in merged:
            await self.remember_source_event(record)
        extended = await self.db.call("extend_decision_inputs", decision_id, event_ids=merged_event_ids, now=self._now())
    except Exception as exc:
        self._log("warning", f"无法原子扩展回复批次：{exc}")
        extended = False
    if not extended:
        self._release_records(ctx.session_id, merged)
        return False
    turn.restarts += 1
    batch = self._sort_reply_batch([*batch, *merged])
    for record in merged:
        record["absorbed"] = True
        record["picked"] = True
    turn.batch = batch
    turn.input_event_ids = list(dict.fromkeys([*turn.input_event_ids, *merged_event_ids]))
    turn.texts = [self._record_text(record) for record in batch]
    self._remember_replied_batch(batch)
    self._log("debug", f"又来了一条消息，合并成一次回复重新发起（共 {len(batch)} 条）")
    return True
