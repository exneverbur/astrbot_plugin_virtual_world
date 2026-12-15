"""表情包选择、复核、发送与回执；平台投递只走消息端口。"""

from __future__ import annotations

import asyncio
from typing import Any, Mapping
from ..db import (
    MEME_ID_PREFIX,
    MEME_USAGE_ATTEMPTED,
    MEME_USAGE_FAILED,
    MEME_USAGE_REJECTED,
    MEME_USAGE_SENT,
)
from ..json_actions import PlannedAction
from ..models import ToolResult, ToolStatus
from ..ports import SEND_ACCEPTED, SEND_DELIVERED, SEND_FAILED, SendReceipt
from ..meme_settings import (
    CONFIG_DISABLED,
    DAY_LIMITED,
    GATE_OK,
    RATE_LIMITED,
    SEND_LIMIT,
    STATE_UNKNOWN,
)
from ..meme_store import (
    CANDIDATE_REF_PREFIX,
    HOUR_SECONDS,
    IMAGE_REF_PREFIX,
    PHASE_SEARCH,
    SEND_ACTION_ID,
    MemeStore,
    send_rejection_receipt,
    send_result_receipt,
)
from ..state import WorldState
from ._base import TickOutcome
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def pick_candidate(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """从这一轮检索到的候选里挑一张"最像她要的"（挑不出给空）。

    只在**关键词真的命中**的候选里挑：纯语义相似的头一条经常是"图片风格像、
    意思不像"，自动发出去比不发更糟。同分时按检索器给的顺序（它已经按
    rank_score / 向量相似排过）。
    """

    best: dict[str, Any] = {}
    best_score = 0.0
    for item in list(candidates or ()):
        entry_id = str(item.get("entry_id") or "")
        if not entry_id:
            continue
        try:
            score = float(item.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        if score <= 0:
            continue
        if score > best_score:
            best = dict(item)
            best_score = score
    return best


def resolve_candidate(raw: Any, candidates: list[dict[str, Any]]) -> str:
    """她写的 ``meme_id`` → 真实收藏编号（认不出来给空串，**绝不猜**）。

    只认三种来源，全都要能在**代码给出的清单**里对上（方案 §1）：

    * 真实编号 ``meme_0xx``（格式由 ``core.db`` 定，这里只做形状检查，
      真伪由 :meth:`MemeStore.send_view` 查库判）；
    * 这一轮 ``find_meme`` 候选里的「候选N」（``candidates``；
      用户 2026-10-23 起候选编号前缀是「候选」，老会话里写「图N」也照样认）；
    * 候选里的真实编号（写全了也认）。
    """

    text = str(raw or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    for item in list(candidates or ()):
        if not isinstance(item, Mapping):
            continue
        entry_id = str(item.get("entry_id") or "")
        if not entry_id:
            continue
        label = str(item.get("label") or "")
        aliases = {entry_id.lower(), label.lower()}
        if label:
            for prefix in (IMAGE_REF_PREFIX, CANDIDATE_REF_PREFIX):
                if label.startswith(prefix):
                    aliases.add(label[len(prefix) :].strip().lower())
            aliases.add(
                label.replace(CANDIDATE_REF_PREFIX, "")
                .replace(IMAGE_REF_PREFIX, "")
                .lower()
            )
        if lowered in aliases - {""}:
            return entry_id
    if lowered.startswith(MEME_ID_PREFIX) and lowered[len(MEME_ID_PREFIX) :].isdigit():
        return lowered
    return ""


async def _needs_candidates(store: MemeStore, entry_id: str) -> bool:
    """只为缺失的编号搜候选；禁用、复核失败不能被替代发送绕过。"""
    if not entry_id:
        return True
    try:
        probe = await asyncio.to_thread(store.send_view, entry_id)
    except Exception:
        return False
    return not probe.get("ok") and str(probe.get("reason") or "") == STATE_UNKNOWN


async def _record_send(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome, *,
    entry_id: str, target: str, receipt: str, ok: bool, sent: dict[str, Any], params: dict[str, Any],
) -> None:
    outcome.notes.append(receipt)
    if ok and sent:
        outcome.meme_sent.append(sent)
    await self._record_tool_result(
        state,
        ToolResult(
            tool_call_id=f"meme-send-{int(round(self._now() * 1000))}-{entry_id}",
            task_id="",
            action=SEND_ACTION_ID,
            status=ToolStatus.OK if ok else ToolStatus.FAILED,
            started_at=self._now(),
            finished_at=self._now(),
            target=target,
            summary=receipt,
            content=receipt,
            truncated=False,
        ),
        tool=SEND_ACTION_ID,
        params=params,
    )


async def _find_and_choose(
    self: ActionAgentSubsystem, store: MemeStore, state: WorldState, outcome: TickOutcome,
    action: PlannedAction, *, intent: str, target: str, params: dict[str, Any],
) -> None:
    ok = False
    sent: dict[str, Any] = {}
    # meme_id 里的"想要什么"要交给检索那条路：它只认 params.intent
    action.params = {**dict(action.params or {}), "intent": intent}
    await self._run_find_meme(state, outcome, action)
    # 两轮设计本来就是给她自己挑（用户 m14731 明确要求）：看得见图时，
    # 候选的缩略图会附在续接那次请求里，她照编号挑一张就行。
    if getattr(self, "sees_images", True):
        outcome.notes.append(
            "（按你的意思找了候选，附图那几条在下一轮给你；你看一眼再决定发哪张。）"
        )
        return
    # 主模型看不见图（纯文字模型）时"凭意愿挑"根本无从谈起：这时才按
    # 检索命中分数替她挑一张，并在回执里说清挑了哪张、为什么。
    picked = self._auto_pick_meme(outcome)
    if not picked:
        outcome.notes.append(
            "（按你的意思找了一圈，没找到合适的；这次就不发了。）"
        )
        return
    entry_id = str(picked.get("entry_id") or "")
    try:
        view = await asyncio.to_thread(store.send_view, entry_id)
    except Exception as exc:
        self._log("debug", f"自动挑图复核失败：{exc}")
        view = {"ok": False, "reason": STATE_UNKNOWN, "media_id": "", "name": ""}
    if not view.get("ok"):
        receipt = send_rejection_receipt(
            reason=view.get("reason"),
            entry_id=entry_id,
            name=view.get("name") or str(picked.get("name") or ""),
        )
    else:
        receipt, _status, ok, sent = await self._meme_deliver(
            store, state, outcome, view, target=target
        )
    await _record_send(
        self, state, outcome, entry_id=entry_id or "auto", target=target,
        receipt=receipt, ok=ok, sent=sent, params=params,
    )


def _auto_pick_meme(self: ActionAgentSubsystem, outcome: TickOutcome) -> dict[str, Any]:
    return pick_candidate(outcome.meme_candidates)


def _resolve_meme_id(self: ActionAgentSubsystem, raw: Any, outcome: TickOutcome) -> str:
    return resolve_candidate(raw, outcome.meme_candidates)


async def _run_send_meme(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome, action: PlannedAction
) -> None:
    """内置动作「把这张表情发出去」（M3，方案 §6 ``send_meme``）。

    发送前复核（§6）与**真实回执**是这条路径的全部意义：

    * 编号只能是代码给过的（查不到 → ``state_unknown`` 那一句）；
    * 五态与范围先判（被停用 / 记录删了 / 文件没了 → 各回各的话）；
    * 配额三档分开（这一轮 / 这一小时 / 今天），数的是 ``meme_usage`` 里
      **平台真收下**的那些（没发出去的不占额度）；
    * 真发走插件既有的发送端口 ``MessagePort.send_images``，拿回执说话：
      ``accepted`` / ``delivered`` / ``failed`` / ``unknown`` **分开**，
      ``unknown`` 不算成功、也不自动重发。

    发失败只说失败，绝不写进 ``outcome.meme_sent``（"没发出去"不能算发过）。

    **免编号的"想要一张这样的"（用户 m01106 方案 A）**：她手里没有编号是常态——
    编号只能来自这一轮的候选。所以 ``meme_id`` 空着、但写了 ``params.intent``
    （或 ``query`` / ``meaning``）时，这里不判失败，而是走 :meth:`_run_find_meme`
    同一条检索，把候选交给同轮续接（``_maybe_continue_meme``）让她挑一张再发：
    一次"想要"，最多两次调用，链路和 ``find_meme`` → ``send_meme`` 完全一致。
    """

    # 用户 m19492：按计划顺序发。她排在"发表情包"前面的那几句（"等我找张图"）
    # 要先出去——不然图当场发了、字还压在收尾，群里就是图先到、话后到。
    # 这句话已经在队列里没发出去时才真的动；没攒下话时是空调用。
    await self._flush_say(outcome)
    params = dict(action.params or {})
    raw_id = str(
        params.get("meme_id")
        or params.get("id")
        or params.get("entry_id")
        or action.target
        or ""
    ).strip()
    intent = " ".join(
        str(
            params.get("intent")
            or params.get("query")
            or params.get("meaning")
            or params.get("describe")
            or ""
        ).split()
    )
    target = str(outcome.home() or "")
    entry_id = self._resolve_meme_id(raw_id, outcome)
    # 用户 m11090：meme_id 既能抄编号、也能直接写"想要什么样的"。
    # 先按编号认，认不出来就把这段字当成意图（不是失败），交给第二轮挑图。
    if not entry_id and raw_id:
        intent = intent or " ".join(raw_id.split())
    store = self._meme_store_or_none()
    view: dict[str, Any] = {}
    ok = False
    sent: dict[str, Any] = {}
    if store is not None and store.settings.enabled and intent and await _needs_candidates(store, entry_id):
        await _find_and_choose(self, store, state, outcome, action, intent=intent, target=target, params=params)
        return
    if store is None:
        receipt = "发不了：收藏功能暂时用不了（已记进日志）。"
    elif not store.settings.enabled:
        receipt = send_rejection_receipt(reason=CONFIG_DISABLED, entry_id=entry_id)
    elif not entry_id:
        receipt = send_rejection_receipt(reason=STATE_UNKNOWN, entry_id=raw_id)
    else:
        try:
            view = await asyncio.to_thread(store.send_view, entry_id)
        except Exception as exc:
            self._log("debug", f"发送前复核失败：{exc}")
            view = {"ok": False, "reason": STATE_UNKNOWN, "media_id": "", "name": ""}
        settings = store.settings
        if not view.get("ok"):
            receipt = send_rejection_receipt(
                reason=view.get("reason"),
                entry_id=entry_id,
                name=view.get("name"),
            )
            await self._meme_record_usage(
                store,
                entry_id,
                kind=MEME_USAGE_REJECTED,
                session_id=target,
                reason=str(view.get("reason") or ""),
                detail={"state": str(view.get("state") or "")},
            )
        else:
            # 配额：这一轮 / 这一小时 / 今天（都数"真发出去"的那些）
            now = self._now()
            try:
                sent_hour = await asyncio.to_thread(
                    store.sent_count, window_seconds=HOUR_SECONDS, now=now
                )
                sent_day = await asyncio.to_thread(
                    store.sent_count, since=self._meme_day_start(now), now=now
                )
            except Exception as exc:
                self._log("debug", f"表情包配额数不出来，按发过算：{exc}")
                sent_hour = settings.send_meme_per_hour
                sent_day = settings.max_send_per_day
            gate = settings.gate_resend(
                sent_this_reply=len(outcome.meme_sent),
                sent_this_hour=sent_hour,
                sent_this_day=sent_day,
            )
            if gate != GATE_OK:
                limit = {
                    SEND_LIMIT: settings.send_limit_per_reply,
                    RATE_LIMITED: settings.send_meme_per_hour,
                    DAY_LIMITED: settings.max_send_per_day,
                }.get(gate, 0)
                receipt = send_rejection_receipt(
                    reason=gate,
                    entry_id=entry_id,
                    name=view.get("name"),
                    limit=limit,
                )
                await self._meme_record_usage(
                    store,
                    entry_id,
                    kind=MEME_USAGE_REJECTED,
                    session_id=target,
                    reason=gate,
                    detail={"sent_hour": sent_hour, "sent_day": sent_day},
                )
            else:
                receipt, _status, ok, sent = await self._meme_deliver(
                    store, state, outcome, view, target=target
                )
    await _record_send(
        self, state, outcome, entry_id=entry_id or "x", target=target,
        receipt=receipt, ok=ok, sent=sent, params=params,
    )


async def _meme_deliver(
    self: ActionAgentSubsystem,
    store: MemeStore,
    state: WorldState,
    outcome: TickOutcome,
    view: Mapping[str, Any],
    *,
    target: str,
) -> tuple[str, str, bool, dict[str, Any]]:
    """真发一张：取本机文件 → 走发送端口 → 按平台回执分态（§6）。

    返回 ``(回执, 平台状态, 算不算发成功, 记账条目)``。取不到本机文件时**不假装
    发过**：那说明资产库里的文件没了，回执与"文件缺失"同一族。
    """

    entry_id = str(view.get("entry_id") or "")
    name = str(view.get("name") or "")
    media_id = str(view.get("media_id") or "")
    # 唯一一处"真的把图发出去"的取图：缩图只在这里发生。关着/失败时
    # 返回的是 ``media_file_source`` 的原值，下面的失败分支与记账一字未动。
    ref = await self.meme_send_source(media_id)
    if not ref:
        await self._meme_record_usage(
            store,
            entry_id,
            kind=MEME_USAGE_FAILED,
            session_id=target,
            reason="file_unreadable",
            detail={"media_id": media_id},
        )
        return (
            send_result_receipt(
                status="failed",
                entry_id=entry_id,
                name=name,
                error="本机取不到这张图的文件",
            ),
            "failed",
            False,
            {},
        )
    await self._meme_record_usage(
        store,
        entry_id,
        kind=MEME_USAGE_ATTEMPTED,
        session_id=target,
        phase_id=PHASE_SEARCH,
        detail={"media_id": media_id},
    )
    try:
        receipt = await self._send_group_images(target, [ref])
    except Exception as exc:  # pragma: no cover - _send_group_images 自己兜了
        self._log("warning", f"发表情包失败：{exc}")
        receipt = SendReceipt(
            target=target,
            status=SEND_FAILED,
            attachments=1,
            error=f"{type(exc).__name__}: {exc}",
        )
    status = str(getattr(receipt, "status", "") or "")
    confirmed = status in (SEND_ACCEPTED, SEND_DELIVERED)
    detail = {
        "media_id": media_id,
        "status": status,
        "platform_message_ids": list(
            getattr(receipt, "platform_message_ids", []) or []
        ),
        "phase_id": PHASE_SEARCH,
    }
    if confirmed:
        await self._meme_record_usage(
            store,
            entry_id,
            kind=MEME_USAGE_SENT,
            session_id=target,
            phase_id=PHASE_SEARCH,
            outcome=status,
            detail=detail,
        )
        # 她刚发了一张图：留档里要能看见（下一轮她自己/别人引用它才对得上）
        try:
            self._note_own_image(
                state,
                f"表情包：{name or entry_id}",
                target,
                media_ids=[media_id],
                kind="meme",
            )
        except Exception as exc:
            self._log("debug", f"发表情包后写留档失败：{exc}")
        sent = {"entry_id": entry_id, "media_id": media_id, "name": name, "status": status}
    else:
        await self._meme_record_usage(
            store,
            entry_id,
            kind=MEME_USAGE_FAILED,
            session_id=target,
            phase_id=PHASE_SEARCH,
            outcome=status,
            reason=str(getattr(receipt, "error", "") or ""),
            detail=detail,
        )
        sent = {}
    return (
        send_result_receipt(
            status=status,
            entry_id=entry_id,
            name=name,
            error=str(getattr(receipt, "error", "") or ""),
        ),
        status,
        confirmed,
        sent,
    )


async def _meme_record_usage(
    self: ActionAgentSubsystem,
    store: MemeStore,
    entry_id: Any,
    *,
    kind: Any,
    session_id: Any = "",
    phase_id: Any = "",
    outcome: Any = "",
    reason: Any = "",
    detail: Mapping[str, Any] | None = None,
) -> int:
    """记一条用法（记账失败绝不影响发送本身）。"""

    try:
        return int(
            await asyncio.to_thread(
                store.record_usage,
                entry_id,
                kind=kind,
                session_id=session_id,
                phase_id=phase_id,
                outcome=outcome,
                reason=reason,
                detail=detail,
                now=self._now(),
            )
        )
    except Exception as exc:  # pragma: no cover - 记账是旁路
        self._log("debug", f"表情包用法记录没写进去：{exc}")
        return 0
