"""锁外模型调用、表达校验、解析修复与来源绑定。"""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from ..generation_topics import bind_generation_actions
from ..json_actions import ParseResult, PlannedAction, parse_action_payload
from ..response_variation import validate_variation
from ..state import WorldState
from .reply_stream import BubbleStream, retry_bad_header, whole_reply
from ._base import REPLY_INTERRUPTED, REPLY_LLM_WAIT_SECONDS, ReplyOutcome

if TYPE_CHECKING:
    from .reply_pipeline import ReplySubsystem
    from .reply_intake import ReplyTurn
    from .reply_prompt import ReplyPrompt, RetryState


@dataclass(frozen=True, slots=True)
class ModelReply:
    raw: str
    started: float
    retry_whole: bool = False


@dataclass(frozen=True, slots=True)
class ReplyPlan:
    parsed: ParseResult
    actions: list[PlannedAction]
    finish_reason: str
    silent: bool
    silent_reason: str


@dataclass(slots=True)
class ActiveReply:
    started: float
    keys: frozenset[str]
    task: asyncio.Task
    interrupted: bool = False

    def interrupt(self, incoming, key):
        if (self.interrupted or self.task.done() or not key or key in self.keys
                or incoming.get('picked') or incoming.get('absorbed') or incoming.get('interrupt_ignored')
                or float(incoming.get('at') or 0) <= self.started):
            return
        self.interrupted = self.task.cancel()


async def generate(
    self: ReplySubsystem, turn: ReplyTurn, state: WorldState, prompt: ReplyPrompt,
    history: list[dict[str, Any]] | None,
) -> ModelReply | ReplyOutcome:
    """不持会话锁。区分生成时中断、生成后取消以及调用失败。"""
    ctx, batch, decision_id = turn.ctx, turn.batch, turn.decision_id
    system_prompt, user_prompt = prompt.system_prompt, prompt.user_prompt
    blocked_actions = prompt.blocked_actions
    stream = BubbleStream(self, turn, prompt) if prompt.bubbles else None
    # 时间线打点（用户 m30538：34.4s 那段拆不开）：``llm_start`` 落在
    # "提示词拼好、真正发请求"之前，``llm_done`` 用 finally 保证模型返回或
    # 抛错都打上。其余准备、委托、续接与写库在各自边界单独计时。
    # 一次回复可能重问（continue），``_mark_timeline`` 只留第一次，量的是主回复。
    self._mark_timeline(ctx, "llm_start")
    # 用户 m09264：**这一轮新的模型请求就从这里开始**。她别的出口（追问、
    # 事件发言、看图说话、主动开口、日程发言）准备到一半、还没发出去的话，
    # 从这里起算作废——只有"又发起了请求"才算打断，单纯来条消息不算。
    self.note_new_request(ctx.session_id)
    started = time.monotonic()
    # 生成是最慢的一步：新消息进来时不能等它写完整段才作废，
    # 这里让这次调用和取消请求赛跑（被取消时立刻放弃等待）。
    request = self._ask_llm(
        ctx.session_id,
        system_prompt,
        user_prompt,
        contexts=history,
        image_urls=list(ctx.image_urls) or None,
        **({"bubble_stream": stream} if stream is not None else {}),
        call_kind="vw_reply",
        stage="reply",
        persona_id=str(getattr(ctx, "persona_id", "") or ""),
        # 这一轮**真的**进去了哪几块（后面调试页按它显示 included）
        included=self._reply_included_blocks(state, ctx, blocked_actions),
        # 没进去的逐条给理由：关着 / 没工具 / 预算 / 没图片 / 没候选 / 权限受限
        excluded=self._reply_excluded_blocks(state, ctx, blocked_actions),
    )
    # 只取消本轮模型等待。相同用户组的工具、私聊和群聊可能共用 state_key。
    active = ActiveReply(started, frozenset(prompt.context_keys), asyncio.create_task(request))
    self._reply_generations[ctx.session_id] = active
    try:
        try:
            raw_ok, raw = await self._await_cancellable(
                ctx.session_id, active.task, what="这一轮回复", timeout=REPLY_LLM_WAIT_SECONDS,
            )
        except asyncio.CancelledError:
            if not active.interrupted or asyncio.current_task().cancelling():
                raise
            raw_ok, raw = False, None
    except asyncio.CancelledError:
        if stream is not None and stream.attempted:
            await self.db.call('seal_outbox', decision_id, now=self._now())
        raise
    except Exception as exc:  # noqa: BLE001 - 生成炸了按失败处理，别吞掉
        self._log("warning", f"这一轮生成没走成：{exc}")
        raw_ok, raw = True, None
    finally:
        if self._reply_generations.get(ctx.session_id) is active:
            self._reply_generations.pop(ctx.session_id)
        self._mark_timeline(ctx, "llm_done")
    if active.interrupted:
        raw_ok, raw = False, None  # 即使 Provider 吞掉取消，也不采用旧稿。
    if stream is not None:
        try:
            spoken = await stream.finish(raw, not raw_ok or self.cancel_pending(ctx.session_id))
        except (Exception, asyncio.CancelledError):
            if stream.attempted:
                await self.db.call('seal_outbox', decision_id, now=self._now())
            raise
        if spoken is not None:
            self.finish_meme_exposures(ctx, delivered=raw is not None)
            return spoken
    if not raw_ok or self.cancel_pending(ctx.session_id) or (stream and stream.status == 'yielded'):
        # 只有等待模型期间被抢断才计入连续打断次数，两种情况都必须回退决策。
        if not raw_ok:
            self._note_interrupt(ctx.session_id)
        self._abort_records(ctx.session_id, list(batch))
        self.clear_cancel_request(ctx.session_id)
        try:
            await self.db.call(
                "cancel_decision_for_regeneration", decision_id, now=self._now()
            )
        except Exception as exc:  # noqa: BLE001
            self._log("debug", f"被打断的这一轮没能回退决策：{exc}")
        return ReplyOutcome(
            ok=False,
            error=REPLY_INTERRUPTED,
            debug_messages=self.take_pending_echo(ctx.session_id),
        )
    if raw is None:
        # 请求失败：这一轮的图没提交给模型，账上记 failed（下一轮可以重试，
        # 方案 §3.3——只有 delivered 才封死这一次出现）
        self.finish_meme_exposures(ctx, delivered=False)
        return ReplyOutcome(ok=False, error="大模型调用失败")
    # 请求确实发出去了（附件已经跟着提交）：认领到的这一次出现就此封死。
    self.finish_meme_exposures(ctx, delivered=True)
    normalized = whole_reply(raw, prompt.say_limit, enabled=stream is not None)
    if normalized is None:
        if stream is not None and not stream.attempted and retry_bad_header(raw, prompt.say_limit):
            return ModelReply(raw='', started=started, retry_whole=True)
        await self.db.call('finish_decision', decision_id, 'failed', now=self._now())
        return ReplyOutcome(ok=False, error='即时发言格式不符合本轮约定')
    return ModelReply(raw=normalized, started=started)


def retry_as_direct(
    self: ReplySubsystem, turn: ReplyTurn, state: WorldState, prompt: ReplyPrompt,
    retry: RetryState, raw: str,
) -> bool:
    """只有首次保真校验失败能触发直答重试；直答本身不再走校验。"""
    ctx, batch = turn.ctx, turn.batch
    node_id, blocked_actions = prompt.node_id, prompt.blocked_actions
    say_limit, user_prompt = prompt.say_limit, prompt.user_prompt
    if retry.variation_brief is None or retry.variation_direct_only:
        return False
    trial = parse_action_payload(
        raw,
        available_actions=self._parseable_action_ids(
            node_id, blocked=blocked_actions
        ),
        valid_nodes=set(self.world.node_map()),
        max_actions=self.world.limits.max_actions_per_message,
        max_messages=say_limit,
        json_fields=self.extensions.json_fields(),
    )
    tease = dict(trial.tease or {})
    if not tease.get("on"):
        return False

    gate = retry.variation_gate
    style = str(tease.get("style") or "").strip().lower()
    if gate is None or not gate.allowed or retry.variation_banter_off:
        ignored = (
            "这一轮已经明说要收着（_banter_gate），tease 按忽略处理"
            if retry.variation_banter_off else "这一轮闸或冷却没过，tease 按忽略处理"
        )
    else:
        # 模型只选了开启时，使用本轮允许的首个风格。
        style = style or (gate.styles[0] if gate.styles else "")
        if not style:
            ignored = "没有可用的风格，tease 按忽略处理"
        elif not gate.allows(style):
            ignored = f"风格 {style} 不在本轮允许范围里"
        else:
            ignored = ""
    if gate is None or ignored:
        retry.variation_record = {
            **(gate.to_dict() if gate is not None else {}),
            "allowed": False, "applied": False, "ignored": ignored,
        }
        return False

    # 只验证模型已有的表达，不替她改写台词。
    completed, failed = self._variation_turn_actions(state)
    ok, reasons = validate_variation(
        "\n".join(
            text
            for item in trial.actions
            if item.type == "say"
            for text in (item.messages or [])
        ),
        retry.variation_brief,
        strategy=style,
        evidence=self._variation_evidence(
            state, ctx, batch=batch, prompt=user_prompt
        ),
        actions=[str(item.type) for item in trial.actions],
        completed=completed,
        failed=failed,
    )
    if ok:
        retry.variation_record = {
            **gate.to_dict(), "strategy": style, "target": str(tease.get("target") or ""),
            "allowed": True, "applied": True, "source": "model",
        }
        return False
    self._log(
        "debug", "表达变奏没通过保真校验，这一轮退回直答：" + "；".join(reasons or ["内容与事实对不上"]),
    )
    retry.variation_record = {
        **gate.to_dict(), "strategy": style, "allowed": False, "applied": False,
        "downgraded": "保真校验没过，这一轮退回直答",
    }
    retry.variation_direct_only = True
    return True


async def parse_plan(
    self: ReplySubsystem, turn: ReplyTurn, state: WorldState, prompt: ReplyPrompt, raw: str,
) -> ReplyPlan | ReplyOutcome:
    """只修复和绑定最后一版生成；还不执行动作。"""
    ctx = turn.ctx
    node_id, blocked_actions = prompt.node_id, prompt.blocked_actions
    say_limit, generation_context = prompt.say_limit, prompt.generation_context
    from .. import group_catalogue
    win = group_catalogue.available(ctx.session_id, ctx.user_id)
    allowed = self._parseable_action_ids(node_id, blocked=blocked_actions)
    parsed = parse_action_payload(
        raw,
        available_actions=allowed | {group_catalogue.ACTION} if win else allowed,
        valid_nodes=set(self.world.node_map()),
        max_actions=self.world.limits.max_actions_per_message,
        max_messages=say_limit,
        json_fields=self.extensions.json_fields(),
    )
    # 这一通调用的完成原因（stop / length …）：解析失败时要靠它区分"模型自己
    # 收尾了但格式坏了"和"被 max_tokens 截断了"。拿不到就是空串 → 日志写 null。
    finish_reason = str(
        (self._last_llm.get(ctx.session_id) or {}).get("finish_reason") or ""
    )
    # 空内容的 say 直接丢掉：模型没想好要说什么时不该发一条空气泡
    actions = [
        item
        for item in parsed.actions
        if not (item.type == "say" and not item.messages)
    ]
    lookups = [item for item in actions if item.type == group_catalogue.ACTION]
    if win and lookups:
        # Resolve a read-only directory request outside the session lock and bind
        # just the resulting speech to the normal delivery decision.
        if any(item.type == 'agent_task' for item in actions):
            actions = [item for item in actions if item not in lookups]
        else:
            ok, text = await self._await_cancellable(ctx.session_id,
                group_catalogue.answer(self, win, lookups[0].params),
                what='查询群文件', timeout=REPLY_LLM_WAIT_SECONDS)
            if not ok or not text or self.cancel_pending(ctx.session_id):
                return ReplyOutcome(ok=False, error='群文件查询已中止或未取得有效回复')
            actions = [PlannedAction(type='say', messages=[text])]
            parsed.silent = False
            parsed.warnings = []
        parsed.actions = actions
    # 动作被丢弃 / 不可用 / 目标不认识 / 干脆没给动作：同槽位再问一次，
    # 只让它把这一轮的 JSON 修正重写（硬上限一次）。超时、异常、再解析失败
    # 都退回上面这份结果——重写只许变好，不许变差。
    if self._reply_needs_repair(parsed, actions):
        repaired = await self._repair_reply_actions(
            state,
            parsed,
            actions,
            session_id=ctx.session_id,
            node_id=node_id,
            blocked_actions=blocked_actions,
            say_limit=say_limit,
            finish_reason=finish_reason,
        )
        if repaired is not None:
            parsed, actions = repaired
    if not actions and not parsed.silent:
        # 用户 m00001：这一轮"她保持安静"是最难查的一种。事件日志里必须留下
        # 模型到底给了什么（原文 + 长度 + 头 200 字），否则只剩一句转述。
        await self._warn_unusable_reply(ctx.session_id, parsed.raw_text)
        # 10-26 事故：坏 JSON 又抢救不出台词 → 整段丢掉，绝不是"发原文"。
        # 单独一条事件，线上照着 detail.raw_output 就能把原文捞回来。
        if parsed.dropped_json:
            await self._log_dropped_json(
                state, ctx.session_id, parsed, finish_reason=finish_reason
            )
        return ReplyOutcome(
            ok=False,
            reasoning=parsed.reasoning,
            warnings=parsed.warnings,
            error="模型没有给出任何动作",
            raw_text=parsed.raw_text,
            finish_reason=finish_reason,
            parse_repaired=parsed.parse_repaired,
            in_string_newlines=int(parsed.in_string_newlines or 0),
        )
    # 模型明确写了「这一轮不开口」（response: false）：要说的话在解析时就已经丢掉了，
    # 别的动作**照常执行**（她可能还想接着想、想换个地方、想记点什么）——
    # 所以这里不 return，只是在最后把这一轮标成"她自己没接话"。
    by_model = bool(parsed.silent)
    reason = str(parsed.silent_reason or "") if by_model else ""
    if by_model:
        # 只结束本轮调度，不推进实际发言水位线，
        # 也**不能记成"接管失败"**——那是我们这边出了问题，这是她自己的选择。
        self._log(
            "debug",
            f"{ctx.session_id}：她这一轮没接话（{reason or '模型没写原因'}）"
            + (f"，另有 {len(actions)} 个动作照常执行" if actions else ""),
        )

    bind_generation_actions(actions, generation_context)
    await self.db.call('kv_set', f'generation-phase:{generation_context.phase_id}', asdict(generation_context))
    return ReplyPlan(parsed, actions, finish_reason, by_model, reason)
