"""消息队列、回复编排与宿主兼容入口。"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Iterable, Mapping, Sequence

from .. import json_actions
from ..json_actions import (
    RAW_DROPPED_LIMIT,
    RAW_WARN_LIMIT,
    ParseResult,
    PlannedAction,
    extract_json_object_with_repair,
    raw_output_fields,
    scrub_secrets,
)
from ..models import pronoun_for as pronounce_for
from ..prompt import (
    ECHO_MIN_COUNT,
    ECHO_MIN_SENDERS,
    ECHO_WINDOW_SECONDS,
    _echo_key,
    _is_image_echo_row,
    image_captions_of,
)
from ..typo import apply_liveliness_quirks
from ..source_events import chat_row_to_source_event
from ..state import STATE_AWAKENING, STATE_IDLE, WorldState, chat_event_key
from . import reply_batch
from ._base import (
    EngineComponent,
    BANTER_GROUP_CAP,
    BANTER_PRIVATE_CAP,
    BANTER_WINDOW_MINUTES,
    DIRECT_MERGE_MAX_SECONDS,
    DIRECT_MERGE_WINDOW_SECONDS,
    IMAGE_REACTION_LATE_GRACE_SECONDS,
    INCOMING_DUPLICATE_WINDOW_SECONDS,
    INTERRUPT_STREAK_MAX,
    INTERRUPT_STREAK_WINDOW_SECONDS,
    MERGE_MAX_RESTARTS,
    MERGE_MAX_TEXTS,
    MERGE_WINDOW_SECONDS,
    MessageContext,
    REPLY_GUARD_RETRIES,
    REPLY_MUTED,
    REPLY_REPAIR_WARNING_MARKS,
    ReplyOutcome,
    TickOutcome,
    _clip_log,
)
from . import reply_effects, reply_generation, reply_intake
from .reply_prompt import RetryState, prepare_prompt
from .reply_completion import finish_turn


class ReplySubsystem(EngineComponent):
    """会话消息入口、队列和回复流程编排。"""

    def merge_scope(self, session_id: str) -> str:
        """合并/打断按"她"算，不按会话算。

        同一个会话组里的群和私聊是同一个她，所以一条在群里、一条在私聊也能
        互相合并 / 互相打断；不然"连说两句"永远各回一次。
        """

        return self.state_key(session_id)

    def register_incoming(
        self,
        session_id: str,
        text: str,
        *,
        identity: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """记下"这条消息刚进来"。

        如果她正在为前一条调模型，这条可能会被**并进那一次回复**（窗口很短），
        调用方拿到这个记录后，排队轮到自己时要问一句 :meth:`was_absorbed`。

        ``identity``（可选）带这条消息的**事件身份**：``message_id`` / ``event_id``
        / ``user_id`` / ``user_name`` / ``raw_text`` / ``at_targets`` / ``reply_to``
        / ``addressing`` / ``images`` / ``wall_at``。有身份时同事件只登记一条，
        依据是身份而不是正文——正文一样的两条是用户真的说了两遍，不能被吞。
        """

        scope = self.merge_scope(session_id)
        queue = [
            item
            for item in self._pending_replies.get(scope, [])
            if not item.get("absorbed") and not item.get("picked")
        ]
        info = dict(identity or {})
        origin = str(session_id or "")
        message_id = str(info.get("message_id") or "").strip()
        event_id = str(info.get("event_id") or "").strip()
        event_key = chat_event_key(origin, message_id, event_id)
        text_value = str(text or "")
        now = time.monotonic()
        # 同一条消息被两个钩子（或同一个事件被记了两次）各记一次时只留一条：
        # 留两条的话提示词里会出现"对方把同一句话说了两遍"。
        for item in reversed(queue):
            if str(item.get("session") or "") != origin:
                continue
            item_key = self.event_key_of(item)
            if event_key:
                # 有身份：**只按身份**认同一个事件（正文一样也不当同一条）
                if item_key == event_key:
                    return item
                continue
            if item_key:
                # 队列里那条有身份、这条没有：认不出来就别猜
                continue
            # 两样都没有（老路径）：退回到"同一个人、短时间内、内容基本一样"的有限兜底
            if str(item.get("user_id") or "") and str(info.get("user_id") or ""):
                if str(item.get("user_id")) != str(info.get("user_id")):
                    break
            if " ".join(str(item.get("text") or "").split()) != " ".join(
                text_value.split()
            ):
                break
            if now - float(item.get("at") or 0.0) <= MERGE_WINDOW_SECONDS:
                return item
            break
        # 内容指纹兜底（**只在"上一条已经被答复过"时生效**）：同一句原文、同一个人、
        # 30 秒内又进来一次，而上一条确有答复凭证（睡觉门发过文案 / 那一轮 decision
        # 已 sent）——那这一条就是同一句话又投了一遍，直接吞掉，不入队。
        #
        # 硬约束：**不能**无条件按正文去重。正文一样的两条完全可能是他真的说了两遍
        # （连发两次「在吗」），那种要各回一次；判据是"上一条回过没有"，不是"像不像"。
        # 也不能据此跳过 :meth:`remember_source_event`——那个契约是"只登记、绝不跳过处理"。
        duplicate_text = self._duplicate_answered_before(
            origin,
            str(info.get("user_id") or ""),
            str(info.get("raw_text") or text_value),
            now=self._now(),
        )
        seq = int(getattr(self, "_incoming_seq", 0) or 0) + 1
        self._incoming_seq = seq
        record = {
            # ``text`` 是"给模型看的正文"（注解后），老调用方都读这个键
            "text": text_value,
            # 注解前的原文：事件身份认的是消息本身，注解改不了它
            "raw_text": str(info.get("raw_text") or text_value),
            "model_text": str(info.get("model_text") or text_value),
            # 这条是从哪个会话来的：合并只认同一个会话的连发
            # （跨会话并成一条会在群里答私聊的话），跨会话靠"按她分锁"串行就够
            "session": origin,
            "origin": origin,
            "message_id": message_id,
            "event_id": event_id,
            "user_id": str(info.get("user_id") or ""),
            "user_name": str(info.get("user_name") or ""),
            # 到达顺序：batch 按它排（``at`` 是单调钟，只用来算窗口/安静期）
            "arrival_order": seq,
            "seq": seq,
            "wall_at": float(info.get("wall_at") or self._now()),
            "at_targets": list(info.get("at_targets") or []),
            "reply_to": dict(info.get("reply_to") or {}),
            "addressing": str(info.get("addressing") or ""),
            "images": list(info.get("images") or []),
            "at": now,
            "absorbed": False,
            "picked": False,
        }
        if duplicate_text:
            # 只标记、不入队：入队就等于"还等着回"，那正是同一句话被回两遍的来路
            record["absorbed"] = True
            record["picked"] = True
            record["absorb_reason"] = "duplicate_text"
            # 这是同步方法，落库交给 async 那边（handle_incoming 会补写，见 flush_absorbed_incoming）
            self._queue_absorb_log(record, reason="duplicate_text")
            return record
        queue.append(record)
        self._pending_replies[scope] = queue[-8:]
        return record

    async def remember_source_event(
        self, record: dict[str, Any] | None, *, event_kind: str = "message"
    ) -> bool:
        """把一条进来的消息登记成 ``source_events`` 里的"输入事实"（阶段 A1）。

        只登记、**绝不据此跳过处理**：同一条消息被两个钩子记过、或被路由重投时
        事件身份一样，``record_source_event`` 是 ``INSERT OR IGNORE``，库里仍然只有
        一行（X03）；而"这一条要不要回"仍由既有的路由与合并逻辑决定——路由重投的
        那一份**正是要回的那一份**，在这里跳过会让 @ 消息永远没人应。

        返回 True 表示这次真的插进去了（第一次见到这条消息），不是"处理成功"。
        登记失败不抛：这只是一种留痕，坏了也不该影响回复。
        """

        if not isinstance(record, dict):
            return False
        try:
            from ..topic_policy import build_policy
            secured_record = dict(record)
            secured_record["visibility"] = build_policy(scope_id=self.topic_scope(str(record.get("origin") or "")),
                origin_session_id=str(record.get("origin") or ""), sensitivity="person", authority="trusted_rule")
            event = chat_row_to_source_event(
                secured_record,
                scope_id=self.topic_scope(str(record.get("origin") or "")),
                origin_session_id=str(record.get("origin") or ""),
                occurred_at=float(record.get("wall_at") or self._now()),
                event_kind=event_kind,
            )
            if event is None:
                return False
            from ..routing_context import RoutingMessage
            self.routing_context.record(RoutingMessage(event_id=self.event_key_of(record),
                origin_session_id=str(record.get("origin") or ""), text=str(record.get("model_text") or record.get("text") or ""),
                message_id=str(record.get("message_id") or ""), sender_id=str(record.get("user_id") or ""),
                sender_name=str(record.get("user_name") or ""), occurred_at=time.time(),
                sequence=int(record.get("arrival_order") or 0), reply_to=dict(record.get("reply_to") or {})))
            return bool(await self.db.call("record_source_event", event))
        except Exception as exc:
            self._log("debug", f"输入事件登记失败：{exc}")
            return False

    def refresh_incoming(
        self,
        record: dict[str, Any] | None,
        text: str,
        *,
        identity: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """把监听侧登记的那条记录补全成 LLM hook 看到的样子。

        预处理（图片说明、转发摘要、@ 注解）会改正文，所以这里更新 ``text`` /
        ``model_text`` / ``raw_text`` 和身份里**能补的**字段；``message_id`` /
        ``event_id`` / ``arrival_order`` / ``at`` **只增不改**——事件身份绝不能
        因为正文被注解过就变成另一条消息。
        """

        if not isinstance(record, dict):
            return record
        info = dict(identity or {})
        value = str(text or "")
        if value:
            record["text"] = value
            record["model_text"] = value
        raw = str(info.get("raw_text") or "")
        if raw:
            record["raw_text"] = raw
        for field_name in ("message_id", "event_id", "user_id", "user_name"):
            if not str(record.get(field_name) or "").strip() and str(
                info.get(field_name) or ""
            ).strip():
                record[field_name] = str(info[field_name]).strip()
        for field_name in ("at_targets", "reply_to", "addressing", "images"):
            incoming = info.get(field_name)
            if not record.get(field_name) and incoming:
                record[field_name] = (
                    dict(incoming) if isinstance(incoming, dict) else list(incoming)
                )
        return record

    @staticmethod
    def event_key_of(record: dict[str, Any] | None) -> str:
        return reply_batch.event_key_of(record)

    @staticmethod
    def was_absorbed(record: dict[str, Any] | None) -> bool:
        return reply_batch.was_absorbed(record)

    def _take_merge_texts(
        self,
        session_id: str,
        started_at: float,
        *,
        exclude_keys: set[str] | None = None,
        exclude_text: str = "",
        window: float | None = None,
        limit: int = MERGE_MAX_TEXTS,
    ) -> list[dict[str, Any]]:
        """调用期间到达、且还在窗口内的新消息（会被并进这次请求）。

        ``exclude_keys``：事件身份键——**这一轮正在答的那条（以及已经进了 batch 的）
        按身份排除**，不再拿正文比（触发消息被注解过、正文和 ``ctx.text`` 对不上时，
        拿正文比会把它当成"调用期间新来的"，于是同一句话被答两遍）。

        返回的记录会标 ``picked=True``（同一轮里不会再被捞第二次）。**最多返回
        ``limit`` 条**：超出的留在队列里（``picked`` / ``absorbed`` 都不动），
        各自那一轮的钩子会照常把它们当触发消息处理，不会被丢掉。
        """

        scope = self.merge_scope(session_id)
        budget = max(0, int(limit))
        if budget <= 0:
            return []
        window_seconds = float(MERGE_WINDOW_SECONDS if window is None else window)
        queue = self._pending_replies.get(scope) or []
        picked = reply_batch.take_merge_candidates(
            queue,
            origin=str(session_id or ""),
            started_at=started_at,
            exclude_keys=exclude_keys,
            exclude_text=exclude_text,
            window=window_seconds,
            limit=budget,
        )
        self._pending_replies[scope] = [
            item for item in queue if not item.get("absorbed")
        ]
        return picked

    @staticmethod
    def _incoming_text_key(text: str) -> str:
        """正文指纹：去掉尾部注解再压空白。

        **必须拿注解前的原文算**（``record["raw_text"]``）：``main`` 拼的注解
        （``［这条消息 @ 了你］``）只是这一次的临时说明，重投时拼不拼得上取决于
        那个钩走没走；拿注解后的正文做键，同一句话永远对不上。
        """

        lines = str(text or "").replace("\r\n", "\n").split("\n")
        while lines:
            tail = lines[-1].strip()
            # 注解永远是最后一行、整行包在［］里（见 main.py:_annotate_message）
            if len(tail) >= 2 and tail.startswith("［") and tail.endswith("］"):
                lines.pop()
                continue
            break
        return " ".join(" ".join(lines).split())

    def note_incoming_answered(self, record: dict[str, Any] | None) -> None:
        """记下"这条**确实有过答复凭证**"：同一句话再来一次就可以吞。

        凭证只有两种：睡觉门把固定文案真的发出去了，或者这一轮 decision 已经
        ``sent``。调用点都在"已经发出去之后"，所以这里不再判断一次。
        """

        if not isinstance(record, dict):
            return
        origin = str(record.get("origin") or record.get("session") or "")
        user_id = str(record.get("user_id") or "")
        key = self._incoming_text_key(
            record.get("raw_text") or record.get("text") or ""
        )
        if not origin or not key:
            return
        now = self._now()
        self._answered_incoming[(origin, user_id, key)] = now
        # 只留窗口内那几条：这是"刚刚答过"的短命标记，不是缓存
        horizon = now - INCOMING_DUPLICATE_WINDOW_SECONDS - 30.0
        for stale, at in list(self._answered_incoming.items()):
            if float(at) < horizon:
                self._answered_incoming.pop(stale, None)
        while len(self._answered_incoming) > 64:
            oldest = min(self._answered_incoming, key=lambda item: self._answered_incoming[item])
            self._answered_incoming.pop(oldest, None)

    def _duplicate_answered_before(
        self, origin: str, user_id: str, text: str, *, now: float
    ) -> bool:
        """这条正文是不是**刚被答过**（同她、同一个人、30 秒内）。

        没有凭证就返回 False——"他没说两遍"这件事只能由"回过没有"来判，
        不能由"正文像不像"来判。
        """

        key = self._incoming_text_key(text)
        if not key:
            return False
        at = self._answered_incoming.get(
            (str(origin or ""), str(user_id or ""), key)
        )
        if at is None:
            return False
        gap = float(now) - float(at)
        return 0.0 <= gap <= INCOMING_DUPLICATE_WINDOW_SECONDS

    async def absorb_incoming(
        self,
        record: dict[str, Any] | None,
        *,
        reason: str,
        session_id: str = "",
        replied: bool = False,
    ) -> bool:
        """把一条待回记录**收掉**：它已经有归宿了（睡觉门答过 / 是同一句话的重投）。

        两件事必须一起做，缺一个就会漏：
        - 标 ``absorbed`` + ``picked``，并把它从 ``_pending_replies`` 里摘掉——
          只标不摘，它会永远挂在队列里（谁也选不中，还占着末尾那 8 个位置）；
        - ``replied=True`` 时记一条"已答复"指纹，下一次同样的正文才算重复。

        动不到在场 / 记忆 / ``note_dialogue``：这条不是"没发生"，只是"已经答过了"。
        ``session_id`` 只用来开状态写日志；记录自己有 ``origin`` 就按它算。
        """

        if not isinstance(record, dict):
            return False
        scope = self.merge_scope(
            str(record.get("origin") or record.get("session") or session_id or "")
        )
        record["absorbed"] = True
        record["picked"] = True
        record["absorb_reason"] = str(reason or "")
        self._pending_replies[scope] = [
            item
            for item in self._pending_replies.get(scope, [])
            if item is not record and not item.get("absorbed")
        ]
        if replied:
            self.note_incoming_answered(record)
        self._log(
            "debug",
            f"吞掉一条待回：{reason}（{self.event_key_of(record) or record.get('seq')}）",
        )
        await self._log_absorbed(record, reason=reason, session_id=session_id)
        return True

    def is_incoming_recalled(self, session_id: str, message_id: str) -> bool:
        """查询某条刚进来的消息在合并等待期间是否已被对方撤回。"""

        mid = str(message_id or "").strip()
        if not mid:
            return False
        recalled_set = getattr(self, "_recalled_incoming_ids", None) or ()
        if f"{self.merge_scope(session_id)}|{mid}" in recalled_set or mid in recalled_set:
            return True
        scope = self.merge_scope(session_id)
        for item in self._pending_replies.get(scope, []):
            if str(item.get("message_id") or "") == mid and bool(item.get("recalled")):
                return True
        return False

    async def cancel_recalled_incoming(self, session_id: str, message_id: str) -> bool:
        """若被撤回的消息还留在连发合并队列里，标记并从待回队列摘掉，免得对着空气答。"""

        mid = str(message_id or "").strip()
        if not mid:
            return False
        scope = self.merge_scope(session_id)
        recalled_set = getattr(self, "_recalled_incoming_ids", None)
        if recalled_set is None:
            recalled_set = set()
            self._recalled_incoming_ids = recalled_set
        recalled_set.add(f"{scope}|{mid}")
        if len(recalled_set) > 256:
            recalled_set.clear()
            recalled_set.add(f"{scope}|{mid}")
        cancelled = False
        for item in list(self._pending_replies.get(scope, [])):
            if str(item.get("message_id") or "") != mid:
                continue
            item["recalled"] = True
            await self.absorb_incoming(item, reason="recalled", session_id=session_id, replied=False)
            cancelled = True
        return cancelled

    async def note_message_recalled(
        self,
        session_id: str,
        message_id: str,
        *,
        user_id: str = "",
        operator_id: str = "",
        now: float | None = None,
    ) -> bool:
        """检测到群友/好友撤回消息时静默打标（不主动发消息）。"""

        mid = str(message_id or "").strip()
        if not mid or not session_id:
            return False
        stamp = float(now if now is not None else self._now())
        await self.cancel_recalled_incoming(session_id, mid)
        roll = self.typo_rng.random() if hasattr(self, "typo_rng") else self.rng.random()
        marked = False
        async with self.session_state(session_id) as state:
            marked = state.mark_chat_recalled(
                mid,
                now=stamp,
                operator_id=operator_id or user_id,
                origin=session_id,
                roll=roll,
            )
            if marked:
                await self._log_event(
                    state,
                    "chat_recall",
                    {
                        "message_id": mid,
                        "user_id": str(user_id or ""),
                        "operator_id": str(operator_id or ""),
                    },
                    outcome=None,
                    target=session_id,
                )
        return marked

    def _queue_absorb_log(self, record: dict[str, Any], *, reason: str) -> None:
        """同步路径吞掉一条：先把日志记在内存里，等 async 那边补写。

        ``register_incoming`` 是同步方法（可能从同步回调里调），而事件日志是
        async 落库的；在这里 await 不了，所以只能攒着（见 :meth:`flush_absorbed_incoming`）。
        """

        self._pending_absorb_logs.append(
            {"record": record, "reason": str(reason or "")}
        )
        del self._pending_absorb_logs[:-16]

    @staticmethod
    def _absorb_log_target(record: Any) -> str:
        if not isinstance(record, dict):
            return ""
        return str(record.get("origin") or record.get("session") or "")

    def _take_absorb_logs(self, session_id: str) -> list[dict[str, Any]]:
        """取走这个会话攒下的待补日志（同步、不落库）。"""

        target = str(session_id or "")
        if not target:
            return []
        taken = [
            item
            for item in self._pending_absorb_logs
            if self._absorb_log_target(item.get("record")) == target
        ]
        if not taken:
            return []
        self._pending_absorb_logs = [
            item for item in self._pending_absorb_logs if item not in taken
        ]
        return taken

    async def _write_absorb_logs(
        self, state: WorldState, logs: list[dict[str, Any]]
    ) -> None:
        """把攒下的吞并记录写成 ``incoming_absorbed``（手上已经有状态时用）。"""

        for item in logs:
            record = item.get("record")
            if not isinstance(record, dict):
                continue
            try:
                await self._log_event(
                    state,
                    "incoming_absorbed",
                    {
                        "reason": str(item.get("reason") or ""),
                        "event_seq": int(record.get("seq") or 0),
                        "user": str(
                            record.get("user_name") or record.get("user_id") or ""
                        ),
                        "text": str(
                            record.get("raw_text") or record.get("text") or ""
                        )[:120],
                        "session": str(record.get("session") or ""),
                    },
                    silent=True,
                    origin_session=str(record.get("session") or ""),
                )
            except Exception as exc:  # noqa: BLE001 - 记账失败不影响"已经答过"
                self._log("warning", f"记 incoming_absorbed 失败：{exc}")

    async def flush_absorbed_incoming(self, session_id: str) -> int:
        """把 :meth:`register_incoming` 攒下的 ``incoming_absorbed`` 补写进事件日志。

        返回补写了几条（没有就 0，不碰库）。
        """

        target = str(session_id or "")
        if not target or not self._pending_absorb_logs:
            return 0
        logs = self._take_absorb_logs(target)
        if not logs:
            return 0
        try:
            async with self.session_state(target) as state:
                await self._write_absorb_logs(state, logs)
        except Exception as exc:  # noqa: BLE001 - 日志坏了不该影响收消息
            self._log("warning", f"补记 incoming_absorbed 失败：{exc}")
        return len(logs)

    async def _log_absorbed(
        self, record: dict[str, Any], *, reason: str, session_id: str = ""
    ) -> None:
        """单独写一条 ``incoming_absorbed``（async 调用点用；失败只记 debug）。"""

        target = str(
            session_id or record.get("origin") or record.get("session") or ""
        )
        if not target:
            return
        try:
            async with self.session_state(target) as state:
                await self._write_absorb_logs(
                    state, [{"record": record, "reason": reason}]
                )
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"写 incoming_absorbed 失败：{exc}")

    def pending_reply_count(self, session_id: str) -> int:
        """尚未消费的调度触发数。不是模型看到的待回复消息数。"""

        scope = self.merge_scope(session_id)
        origin = str(session_id or "")
        return sum(
            1
            for item in (self._pending_replies.get(scope) or [])
            if isinstance(item, dict)
            and not item.get("absorbed")
            and str(item.get("session") or "") == origin
            and str(item.get("text") or "").strip()
        )

    def pending_reply_texts(self, session_id: str) -> list[dict[str, str]]:
        """这个会话"还在等回"的那几条原文（被打断之后自动补偿用）。

        和 :meth:`pending_reply_count` 同一套过滤：没被吸收、没被挑走、属于这个会话、
        有正文。返回 ``[{text, user_id, user_name}]``，按到达先后排好。
        """

        scope = self.merge_scope(session_id)
        origin = str(session_id or "")
        rows: list[dict[str, str]] = []
        for item in self._pending_replies.get(scope) or []:
            if not isinstance(item, dict):
                continue
            if item.get("absorbed") or item.get("picked"):
                continue
            if str(item.get("session") or "") != origin:
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            rows.append(
                {
                    "text": text,
                    "user_id": str(item.get("user_id") or ""),
                    "user_name": str(item.get("user_name") or ""),
                }
            )
        rows.sort(key=lambda row: float(row.get("at") or 0.0) if row.get("at") else 0.0)
        return rows

    def _latest_incoming_at(self, session_id: str) -> float:
        """这个"她"最近一条还在等着的消息是什么时候到的（安静期用）。"""

        return max(self._pending_stamps(session_id), default=0.0)

    def _pending_stamps(self, session_id: str) -> list[float]:
        queue = self._pending_replies.get(self.merge_scope(session_id)) or []
        return [
            float(item.get("quiet_at") or item.get("at") or 0.0)
            for item in queue
            if not item.get("absorbed")
            and not item.get("picked")
            and str(item.get("session") or "") == str(session_id or "")
        ]

    def _abort_records(
        self, session_id: str, records: list[dict[str, Any]]
    ) -> None:
        """这一轮被新消息打断作废：把它名下的消息还给下一次接管。

        和普通 :meth:`_release_records` 的区别只有一点：这些记录**不能再被当成
        "生成期间新来的"**去打断下一轮（``interrupt_ignored``）——它们已经在聊天记录
        里了，下一轮该把它们当上下文，而不是当触发。否则被打断的那一轮会把
        后来的每一轮都连环打断，最后谁都不说话。
        """

        self._release_records(session_id, records)
        for record in records:
            if isinstance(record, dict):
                record["interrupt_ignored"] = True

    def _adopt_interrupted_records(self, session_id: str) -> list[dict[str, Any]]:
        """把上一轮被打断时还回来的消息并进这一轮（用户 m09370）。

        它们上一轮本来就要被回答，只是那一轮作废了——所以这一轮必须把它们当
        "还没回过的话"接着读。标记 ``interrupt_ignored`` 还在（别再当触发，
        否则会连环打断），但这一次要真的进 batch。
        """

        scope = self.merge_scope(session_id)
        origin = str(session_id or "")
        adopted: list[dict[str, Any]] = []
        for item in self._pending_replies.get(scope, []):
            if not isinstance(item, dict):
                continue
            if not item.get("interrupt_ignored"):
                continue
            if item.get("absorbed") or item.get("picked"):
                continue
            if str(item.get("session") or "") != origin:
                continue
            if not str(item.get("text") or "").strip():
                continue
            item["picked"] = True
            adopted.append(item)
        return adopted

    async def _answered_event_keys(
        self, session_id: str, keys: list[str]
    ) -> set[str]:
        """这些事件里，哪些**已经被某个批次真回过了**（``sent``）。

        用户 m10822 实机：一轮跑了 127 秒、接管没生效，那一轮其实已经把话发出去了，
        可放回队列的记录还留着 → 下一轮把"已经回过的话"又拼进新 batch，
        ``begin_decision`` 直接抛 ``event already answered by another batch``，
        整批白跑。这里在拼批之前先问一次库，把已回过的挑出去。
        """

        answered: set[str] = set()
        if not keys:
            return answered
        scope = self.topic_scope(session_id)
        for key in keys:
            status_row = None
            try:
                status_row = await self.db.call(
                    "event_processing_status",
                    str(key),
                    scope_id=scope,
                    session_id=str(session_id),
                )
            except Exception:
                status_row = None
            if not isinstance(status_row, dict):
                continue
            if str(status_row.get("status") or "") != "sent":
                continue
            answered.add(str(key))
        return answered

    def _release_records(
        self, session_id: str, records: list[dict[str, Any]]
    ) -> None:
        """这一轮作废了：把并进来的那几条恢复成"还没回过"。

        被作废的那次生成等于没发生，所以它带上的消息必须还给下一次接管——
        否则那几条会既没被回过、又谁都不再管。
        """

        scope = self.merge_scope(session_id)
        queue = [
            item
            for item in self._pending_replies.get(scope, [])
            if not item.get("absorbed") and not item.get("picked")
        ]
        for record in records:
            if not isinstance(record, dict):
                continue
            record.pop('trigger', None)  # 上轮触发者被合并后只作前文，不抢新一轮的身份。
            record["absorbed"] = False
            record["picked"] = False
            if not any(item is record for item in queue):
                queue.append(record)
        queue.sort(key=lambda item: float(item.get("at") or 0.0))
        self._pending_replies[scope] = queue[-8:]

    @staticmethod
    def _record_text(record: dict[str, Any] | None) -> str:
        return reply_batch.record_text(record)

    def _sort_reply_batch(
        self, records: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """batch 按**真实到达顺序**排（同一事件只留一条）。

        到达顺序用 ``arrival_order``（登记时递增的内部序号）；老记录没有就退回
        ``at``（单调钟）。同一条记录被两个钩子各记一次时，这里按事件身份只留一份。
        """

        return reply_batch.dedupe_and_sort(records)

    def _start_reply_batch(self, ctx: MessageContext) -> list[dict[str, Any]]:
        """这一轮的触发记录：优先拿监听侧登记的那条（带完整身份）。

        拿不到（没经过旁观钩子、或队列里已经被吸收/清掉）就按 ``ctx`` 现场合成
        一条——合成记录同样带上身份字段，只是不进待回队列。合成的那条**排在最前**
        （``arrival_order`` 取 0）：它是这一轮的起点，而"找不到"最常见的原因就是
        它被待回队列的长度上限挤掉了——挤掉它的都是比它晚到的。
        """

        scope = self.merge_scope(ctx.session_id)
        key = ctx.event_key
        record: dict[str, Any] | None = None
        if key:
            for item in self._pending_replies.get(scope, []):
                if item.get("absorbed"):
                    continue
                if self.event_key_of(item) == key:
                    record = item
                    break
        if record is None:
            record = {
                "text": str(ctx.text or ""),
                "raw_text": str(ctx.raw_text or ctx.text or ""),
                "model_text": str(ctx.text or ""),
                "session": str(ctx.session_id or ""),
                "origin": str(ctx.session_id or ""),
                "message_id": str(ctx.message_id or ""),
                "event_id": str(ctx.event_id or ""),
                "user_id": str(ctx.user_id or ""),
                "user_name": str(ctx.user_name or ""),
                # 0 = 「这一轮的第一条」：合成记录没有真实到达序号，见上面的说明
                "arrival_order": 0,
                "seq": 0,
                "wall_at": self._now(),
                "at_targets": list(ctx.at_targets or []),
                "reply_to": dict(ctx.reply_to or {}),
                "addressing": str(ctx.addressing or ""),
                "images": [*(ctx.chat_images or [])],
                "media_ids": [*(ctx.chat_media_ids or [])],
                "at": 0.0,
                # 触发消息本身是这一轮的主角：不放进待回队列，只进 batch
                "absorbed": False,
                "picked": False,
                "synthetic": True,
            }
        # 这条是触发者：渲染时它的名字/身份决定"这句是冲谁说的"那一层
        record["trigger"] = True
        # 意图路由的事前判定跟着触发者走（留档那条由 _note_presence 盖，
        # 待回队列这条在这儿盖，渲染时两边都看得到）
        record.update(self._router_row_fields(self._router_row_for(ctx)))
        return [record]

    def reply_batch_entries(
        self,
        batch: list[dict[str, Any]],
        *,
        chat_rows: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """把 batch 转成渲染用的结构化条目（``build_reply_user_prompt`` 的入参）。

        每条都带 ``name`` / ``user_id`` / ``text`` / ``at`` / ``origin`` 和
        ``at_targets`` / ``reply_to`` / ``addressing`` ——渲染器和背景共用同一套
        `「- [HH:MM] 名字(id): 正文」` 输出与分组规则。

        ``chat_rows``：本会话的留档（``state.recent_chat``）。一条消息带的图和它的
        图转述都存在**留档那一行**上（附件范围按留档算、转述也挂回它自己那条），
        所以本轮 batch 里同事件的那几条**借留档的图和转述**——同一个事件只在一处
        存这两样数据。给不出留档时（老调用方）就只用记录自带的。
        """

        stored: dict[str, dict[str, Any]] = {}
        for row in chat_rows or []:
            if not isinstance(row, dict):
                continue
            row_key = self.event_key_of(row)
            if row_key:
                stored.setdefault(row_key, row)
        entries: list[dict[str, Any]] = []
        fallback_at = self._now()
        for record in batch:
            if not isinstance(record, dict):
                continue
            at = float(record.get("wall_at") or 0.0) or fallback_at
            images = [str(ref) for ref in (record.get("images") or []) if str(ref)]
            captions = {
                str(ref): str(value)
                for ref, value in image_captions_of(record).items()
            }
            row = stored.get(self.event_key_of(record)) if stored else None
            if row is not None:
                if not images:
                    images = [str(ref) for ref in (row.get("images") or []) if str(ref)]
                if not captions:
                    captions = {
                        str(ref): str(value)
                        for ref, value in image_captions_of(row).items()
                    }
            entries.append(
                {
                    "name": str(record.get("user_name") or ""),
                    "user_id": str(record.get("user_id") or ""),
                    "text": self._record_text(record),
                    "raw_text": str(record.get("raw_text") or ""),
                    "at": at,
                    "origin": str(
                        record.get("origin") or record.get("session") or ""
                    ),
                    "at_targets": list(record.get("at_targets") or []),
                    "reply_to": dict(record.get("reply_to") or {}),
                    "addressing": str(record.get("addressing") or ""),
                    # 意图路由的事前判定（没装路由 / 那条没判定就没有这几个键）：
                    # 待回队列里那几条是**判定之前**登记的，自己没这份数据，就借留档
                    # 那一份——`_stamp_router_view` 在触发那条到达时已经把整批的判定
                    # 补盖到留档上了（没有留档时才真的没有）。
                    **(
                        self._router_row_fields(record)
                        or self._router_row_fields(row)
                    ),
                    "images": list(images),
                    "captions": dict(captions),
                    "captions_version": (row or record).get("captions_version", 0),
                    "captions_key": (row or record).get("captions_key", ""),
                    "is_trigger": bool(record.get("trigger")),
                    "event_key": self.event_key_of(record),
                    # 平台的消息 id：她写 ``quote: 3`` 时，引用动作靠它才找得到那条
                    # （用户 m09933：只认编号，所以这两列必须一起带出来）
                    "message_id": str(
                        record.get("message_id")
                        or (row or {}).get("message_id")
                        or ""
                    ).strip(),
                }
            )
        return entries

    async def _wait_for_quiet(self, session_id: str, *, direct: bool = False,
                              private: bool = False, routed_batch: bool = False) -> None:
        """安静期：先等几秒看对方还有没有下文；有新消息就重新计时（有硬顶）。

        这是"像真人打字"的核心——连发两句她会听完一起回，而不是答一句、再答一句。
        只算**同一个会话**里的话：群里说一句、私聊里说一句是两件事，
        并成一条会让她在群里答私聊的问题（跨会话只靠"按她分锁"串行）。

        ``direct``（群里真的 @ 了她）：安静期换成
        :attr:`~core.models.ReplyStyle.mention_wait_seconds`
        （硬顶 :attr:`~core.models.ReplyStyle.mention_wait_max_seconds`，默认 3 / 10 秒）。
        @ 的意思是"现在答我"，压满一整个安静期只是把延迟叠在延迟上；但也不能不等——
        @ 完紧跟着补一句是常态，给他这点时间比答两遍体面，紧随其后的第二句仍会被
        :meth:`_take_merge_texts` 并进同一轮。
        """

        style = getattr(self.world, "reply_style", None)
        window = float(getattr(style, "merge_wait_seconds", 0.0) or 0.0)
        if direct:
            window = min(
                window,
                float(getattr(style, "mention_wait_seconds", DIRECT_MERGE_WINDOW_SECONDS) or 0.0),
            )
        if window <= 0:
            return
        cap = float(getattr(style, "merge_wait_max_seconds", 0.0) or 0.0)
        if direct:
            cap = min(
                cap if cap > 0 else window,
                float(getattr(style, "mention_wait_max_seconds", DIRECT_MERGE_MAX_SECONDS) or 0.0),
            )
        first = min(self._pending_stamps(session_id), default=time.monotonic())
        deadline = first + (cap if cap > 0 else window)
        while True:
            delay = reply_batch.quiet_delay(self._pending_stamps(session_id), time.monotonic(),
                window=window, deadline=deadline, private=private, routed_batch=routed_batch)
            if delay <= 0:
                return
            await asyncio.sleep(min(0.25, delay))

    def _apply_reply_replacement(
        self, outcome: ReplyOutcome, picked: str, *, session_id: str = "", raw: str = ""
    ) -> None:
        """扩展把这一轮整段正文改写了：换掉文字，也换掉它对应的段落身份。

        ``reply_replace``（H 模式）拿到的是她**这一轮全部话拼成的一段**，回一段新文字；
        而 ``pending_speech_bindings`` 是按句记的（2 句 = 2 个生成段落）。
        以前只改 ``messages`` 不动绑定，收尾时 ``_phase_payload`` 发现
        「1 段文字 vs 2 个绑定」就抛 ``generation bindings lost``——消息生成了却发不出去
        （2026-10-21 用户 m12524 的原报障）。

        改写后的文字已经不是模型当时写的那些句子，别再拿旧身份硬套：
        - 本会话的逐句绑定丢掉、``requires_generation_bindings`` 关掉，
          改用「可信身份」这条现成路径（按 decision 重新落一条 outbox 段）；
        - 说给**别的会话**的绑定保留（那几句没被改写，主流程照旧按它们发）；
        - 原样还回来（一字未改）时什么都不动：绑定、句数都照旧，别平白降级身份。
        """

        text = str(picked)
        if raw and text.strip() == str(raw).strip():
            return
        outcome.messages = [text]
        outcome.keep_single_message = True
        home = str(session_id or "")
        if home:
            outcome.pending_speech_bindings.pop(home, None)
        outcome.requires_generation_bindings = False
        outcome.generated_speech = []

    def interrupt_allowed(self, session_id: str) -> bool:
        """对外的一层：这一轮还允许被新消息打断吗（连打次数上限）。

        插件层在发取消请求之前会先问一句——上限到了就不打断，让她把手上这轮说完，
        免得刷屏的人让她永远开不了口（用户 m09726：别一直被无限打断）。
        """

        return self._interrupt_allowed(session_id)

    def _interrupt_allowed(self, session_id: str) -> bool:
        """连着被打断太多次就先让她说完，免得刷屏的人让她永远开不了口。"""

        scope = self.merge_scope(session_id)
        count, at = self._interrupt_streak.get(scope, (0, 0.0))
        if time.monotonic() - float(at or 0.0) > INTERRUPT_STREAK_WINDOW_SECONDS:
            return True
        return count < INTERRUPT_STREAK_MAX

    def _note_interrupt(self, session_id: str) -> None:
        """记一次打断（连着打断的计数）。"""

        scope = self.merge_scope(session_id)
        count, at = self._interrupt_streak.get(scope, (0, 0.0))
        now = time.monotonic()
        if now - float(at or 0.0) > INTERRUPT_STREAK_WINDOW_SECONDS:
            count = 0
        self._interrupt_streak[scope] = (int(count) + 1, now)

    def _is_banter_line(self, text: str) -> bool:
        """（启发式）这一句像不像在怼人 / 带刺。

        只用来数"她最近说了几句带刺的"，不参与别的判断：句子里有人称指向「你」，
        并且带一个带刺标记（反问式说法、才不、少来……）。宁可漏判也别误判——把
        「你别忘了吃饭」「你到了？」这种当带刺，闸会偏早关、她显得冷。
        """

        body = " ".join(str(text or "").split())
        if not body or len(body) > 80:
            return False
        if "你" not in body:
            return False
        # 「别人」不是人称指向：先摘掉，免得把「别」当成带刺标记
        probe = body.replace("别人", "").replace("别的", "")
        return any(
            word in probe
            for word in (
                "才不",
                "少来",
                "少管",
                "凭什么",
                "想得美",
                "谁让",
                "管好",
                "倒是",
                "至于",
                "哼",
            )
        )

    def _user_is_hurting(self, state: WorldState) -> bool:
        """（启发式）对方这一轮是不是在说难受的事。

        现有状态里没有"他难过"这个枚举：``state.last_user_tone`` 只认
        praise / hug / attack / refuse / normal（见 ``core/state.py`` 的
        ``clamp``），所以这里读三样：
        - ``last_user_tone == "refuse"``：他明确叫停，这一轮不该再逗；
        - 他**最近这一句**（:data:`BANTER_WINDOW_MINUTES` 分钟内）带
          :attr:`USER_HURT_WORDS` 里的词；
        - 或者最近 **3 条**他的消息里有一条带这些词——说完难过后跟一个「嗯」，
          不能就把这当成"他没事了"。
        """

        tone = str(getattr(state, "last_user_tone", "") or "").strip().lower()
        if tone == "refuse":
            return True
        now = self._now()
        window = BANTER_WINDOW_MINUTES * 60.0
        seen = 0
        for item in reversed(list(getattr(state, "recent_chat", []) or [])):
            if not isinstance(item, dict) or item.get("is_self"):
                continue
            at = float(item.get("at") or 0.0)
            if at and now - at > window:
                break
            body = str(item.get("text") or "")
            if any(word in body for word in self.USER_HURT_WORDS):
                return True
            seen += 1
            if seen >= 3:
                break
        return False

    def _banter_gate(self, state: WorldState, scope: str) -> bool:
        """这一轮该不该收住玩笑：True = 直答、不挤对（``handle_reply`` 追加 DIRECT_LEAD）。

        只用已有状态，不建表、不加配置：
        1. 他在难受 / 明确叫停 → 收住（见 :meth:`_user_is_hurting`）；
        2. 最近 :data:`BANTER_WINDOW_MINUTES` 分钟里她自己带刺的话到上限
           （群聊 :data:`BANTER_GROUP_CAP` 条、私聊 :data:`BANTER_PRIVATE_CAP` 条）→ 收住；
        3. 例外：``negative_tone_streak >= 2``（被对方连着怼）时允许还一次嘴。

        取数出任何错都当"放行"：闸门宁可少关，也不能因为读状态失败把回复卡掉。
        """

        try:
            if self._user_is_hurting(state):
                return True
            cap = (
                BANTER_PRIVATE_CAP
                if str(scope or "") == "private"
                else BANTER_GROUP_CAP
            )
            now = self._now()
            window = BANTER_WINDOW_MINUTES * 60.0
            count = 0
            for item in list(getattr(state, "recent_chat", []) or []):
                # 只数她自己说的话：对方说的带刺是"他在怼"，不是她在挤对
                if not isinstance(item, dict) or not item.get("is_self"):
                    continue
                at = float(item.get("at") or 0.0)
                if not at or now - at > window:
                    continue
                if self._is_banter_line(str(item.get("text") or "")):
                    count += 1
            if count < cap:
                return False
            # 被连着怼的时候允许还一次嘴：这一轮先放行
            return not (int(getattr(state, "negative_tone_streak", 0) or 0) >= 2)
        except Exception:
            return False

    @staticmethod
    def _mark_timeline(ctx: MessageContext, name: str) -> None:
        """给这条消息的时间线打一个点（fail-safe：打点失败绝不能影响回复）。

        插件侧通过 ``ctx.timeline_marker`` 把"往这一条消息的 extra 里追加打点"
        传进来；纯引擎调用（自主 tick / 老测试）没有这个回调，这里就静默跳过。
        """

        marker = getattr(ctx, "timeline_marker", None)
        if marker is None:
            return
        try:
            marker(str(name))
        except Exception:  # 时间线回调失败不影响回复；静态方法没有引擎实例。
            pass

    async def handle_reply(
        self,
        ctx: MessageContext,
        *,
        history: list[dict[str, Any]] | None = None,
    ) -> ReplyOutcome:
        """接管一次回复：自己调大模型 → 解析 reasoning/actions → 执行 → 返回要发的话。

        ``ok=False`` 表示本插件没能完成这次回复（没有模型、调用失败、模型没给出任何动作），
        调用方**不该**换人来答：这一条就不回了，只在日志页留一条记录——不能让她中途换成
        主人格的腔调，宁可少回一条。

        注意：调用方应当先调用 ``handle_incoming()``（记录存在感/数值/互动记忆），
        本方法只负责"读状态 → 生成回复 → 执行动作"。

        状态记录、prompt 组装在锁内完成；大模型调用放在锁外，避免拖住世界时钟。
        """

        early = await reply_intake.preflight(self, ctx)
        self._mark_timeline(ctx, 'preflight_done')
        if early is not None:
            return early
        turn = await reply_intake.begin_turn(self, ctx)
        self._mark_timeline(ctx, 'batch_ready')
        if isinstance(turn, ReplyOutcome):
            return turn

        retry = RetryState(incoming_notes=self._incoming_notes.pop(ctx.session_id, []))
        guard_strikes = 0
        # 每次合并或重试都重建提示词。主模型等待与格式修复不得占用会话锁。
        for attempt in range(MERGE_MAX_RESTARTS + 1 + REPLY_GUARD_RETRIES):
            async with self.session_state(ctx.session_id) as state:
                prompt = await prepare_prompt(self, turn, state, retry, history)
            # 在召回/拼提示词期间收到的待回消息，不值得为旧提示词发起一次请求。
            if self._latest_incoming_at(ctx.session_id) > 0:
                changed = await reply_intake.merge_arrivals(self, turn, attempt=attempt, started=turn.wait_started)
                if isinstance(changed, ReplyOutcome):
                    return changed
                if changed:
                    continue
            result = await reply_generation.generate(self, turn, state, prompt, history)
            if isinstance(result, ReplyOutcome):
                return result
            if result.retry_whole:
                # 尚未投递的坏首帧：丢弃原文，用原人格与现场按整轮协议重问一次。
                retry.whole_only = True
                self._log('debug', '即时首帧不完整，回退到整轮回复')
                continue
            raw = result.raw
            # 扩展可以判"这一轮是废的"（模型丢了一句"我不能生成这类内容"）：
            # 不解析、不执行、不发送，直接重问一次；问满次数就这一轮不出声。
            if self.extensions.reply_is_bad(state, raw):
                guard_strikes += 1
                self._log(
                    "debug",
                    f"这一轮被扩展判为拒答/废输出，重新生成（第 {guard_strikes} 次）",
                )
                if guard_strikes <= REPLY_GUARD_RETRIES:
                    continue
                return ReplyOutcome(
                    ok=False,
                    error=REPLY_MUTED,
                    warnings=["模型拒答，重试后仍失败：这一轮不出声"],
                )
            if reply_generation.retry_as_direct(self, turn, state, prompt, retry, raw):
                continue
            merged = await reply_intake.merge_arrivals(
                self, turn, attempt=attempt, started=result.started
            )
            if isinstance(merged, ReplyOutcome):
                return merged
            if not merged:
                break
        else:
            # 合并、扩展否决和变奏重试共用预算。耗尽时不能执行最后一版已否决的动作。
            return ReplyOutcome(ok=False, error=REPLY_MUTED, warnings=["回复重试次数已用尽"])

        plan = await reply_generation.parse_plan(self, turn, state, prompt, raw)
        self._mark_timeline(ctx, 'plan_ready')
        if isinstance(plan, ReplyOutcome):
            return plan
        outcome = reply_effects.new_outcome(self, turn, prompt)
        started = time.monotonic()
        async with self.session_state(ctx.session_id) as state:
            stopped = await reply_effects.apply_plan(
                self, turn, state, plan, outcome, started=started,
                persona_text=prompt.persona_text, variation_record=retry.variation_record,
            )
            if stopped is not None:
                return stopped

        self._mark_timeline(ctx, 'state_saved')
        return await finish_turn(self, turn, state, prompt, plan, outcome)

    @staticmethod
    def _reply_needs_repair(
        parsed: ParseResult, actions: list[PlannedAction]
    ) -> bool:
        """这一轮要不要让模型把动作 JSON 重写一次。

        只在"动作有硬伤"时触发：被丢弃 / 不可用 / 目标节点不存在 / 目标不认识 /
        动作写成文本，或者干脆一个动作都没给。``silent``（她自己写了不开口）不算问题；
        只有"台词条数超过建议"这类无伤警告也不算。
        """

        if parsed.silent:
            return False
        if not actions:
            return True
        return any(
            mark in str(warning)
            for warning in parsed.warnings
            for mark in REPLY_REPAIR_WARNING_MARKS
        )

    async def _log_dropped_json(
        self,
        state: WorldState,
        session_id: str,
        parsed: ParseResult,
        *,
        finish_reason: str = "",
    ) -> None:
        """坏 JSON 整段丢掉时写一条 ``reply_dropped_json``（用户 m00001，10-26 事故）。

        这一轮**一个字都没发出去**：模型给的是"像 JSON 的原文"，又抢救不出可读台词。
        原文全文进 ``raw_output``（:data:`RAW_DROPPED_LIMIT` = 2 万字，同 ``reply`` 事件的
        口径），:func:`raw_output_fields` 顺带给出 ``raw_len`` / ``raw_head``——线上再出现时
        照着这条事件就能把原文捞回来，不用再靠群里已经发出去的半句去反推。
        """

        raw_fields = raw_output_fields(parsed.raw_text, limit=RAW_DROPPED_LIMIT)
        if not raw_fields:
            return
        try:
            await self._log_event(
                state,
                "reply_dropped_json",
                {
                    "session_id": session_id,
                    "warnings": [str(item)[:160] for item in parsed.warnings[:6]],
                    "actions": 0,
                    # 拿不到就写 null：不编一个 "stop" 出来
                    "finish_reason": finish_reason or None,
                    **raw_fields,
                },
            )
        except Exception as exc:  # 观测不许盖过真正的失败
            self._log("debug", f"写 reply_dropped_json 事件失败（{session_id}）：{exc}")

    async def _warn_unusable_reply(self, session_id: str, raw_text: str) -> None:
        """模型这一轮的输出没法用：打一条**带原文**的 WARN（用户 m00001）。

        只在失败路径调用：正常成功的那一轮由 ``reply`` 事件记 ``raw``。
        日志里留 500 字，全文（2 万字以内）进事件库的 ``raw_output``。
        前缀必须带会话与 world_time——线上要能对上"哪一刻、哪个会话"。
        """

        if not raw_output_fields(raw_text):
            return
        try:
            state = await self.load_state(session_id, cold_start=False)
            world_time = int(getattr(state, "world_time", 0) or 0)
        except Exception as exc:  # 观测不许盖过真正的失败
            world_time = 0
            self._log("debug", f"读 world_time 失败（{session_id}）：{exc}")
        self._log(
            "warning",
            f"{session_id} 模型这一轮的输出没法用（world_time={world_time}）："
            + _clip_log(scrub_secrets(raw_text), RAW_WARN_LIMIT),
        )

    async def _record_user_message(
        self, state: WorldState, ctx: MessageContext
    ) -> tuple[list[str], bool]:
        """记录一条用户消息带来的全部影响，返回要给提示词的额外说明。

        接管回复和自主行为共用这一段，保证两条路径的状态演化完全一致。
        第二个返回值表示这次是不是把她叫醒了（调用方负责写一条事件日志）。
        """

        now = self._now()
        self._note_images(state, self._unattached_images(ctx), origin=ctx.session_id)
        state.touch_user(
            ctx.user_id or "unknown",
            name=ctx.user_name,
            anchor="near:bot" if ctx.is_wake else "topic_center",
            max_tracked=self.world.limits.max_active_users_tracked,
        )
        if not self.is_plugin_command(ctx.text):
            # 插件自己的指令（/vw …）不算"群里说的话"：它是管理入口，不是有人在跟她讲话。
            # 不挡的话她会把「/vw event 逛街被跟了」当成"主人讲给我听的事"。
            recorded = state.note_chat(
                user_id=ctx.user_id or "unknown",
                name=ctx.user_name,
                text=ctx.text,
                now=now,
                keep=self.chat_history_limit(),
                images=ctx.chat_images,
                media_ids=ctx.chat_media_ids,
                origin=ctx.session_id,
                message_id=ctx.message_id,
                event_id=ctx.event_id,
            )
            self._tag_chat_origin(state, ctx.session_id, recorded)
        self._note_session_activity(state, ctx)
        state.last_user_activity_at = now
        self.engagement.on_user_replied(state)
        # 名字/昵称也在这儿再刷一次（不带计数，免得和 note_presence 里那次重复）
        # 临时会话（还没熟）：不写档案，也不写"聊过"（用户 m00001 需求 7）。
        skip_profile = self._temp_skip_memory(ctx.session_id, ctx.user_id)
        if not skip_profile:
            self.profiles.touch(
                ctx.session_id, ctx.user_id, ctx.user_name, now=now, count_message=False
            )
        if ctx.is_wake or ctx.is_mentioned or ctx.is_private:
            # 他直接跟她说话了：对他的想念清零（群里别人聊得再热都不算）
            state.miss[str(ctx.user_id or "")] = 0.0
            # 而且下一次"想他"也要重新随机等一段时间，别刚聊完转头又惦记
            state.miss_ready_at[str(ctx.user_id or "")] = self._next_miss_open_at(now)
            # 「聊过」和「见过」分开记：想念只认"他直接跟她说过话"
            if not skip_profile:
                self.profiles.note_talked(ctx.session_id, ctx.user_id, now=now)
        # 这一轮确实聊过了，推进心情版本
        state.bump_mood_version()
        self.dynamics.apply_event(state, "topic_engaged", now=now)
        # 对方的口吻**由主模型判**（`tone` 字段），在回复生成之后统一落地
        # （见 ``handle_reply`` 里的 ``_apply_tone_pulse``）。
        # 这里只做「有人叫了她」这一件事：口吻不再在这里二次触发，
        # 否则同一句"亲亲"会被算两次脉冲。
        if ctx.is_wake:
            self.dynamics.apply_event(state, "mention_bot", now=now)
        # 群里热闹这条**要限流**：以前每来一条消息就结算一次，刷屏时把孤独一路扣光。
        # 现在每 5 分钟最多算一次，而且它只给一点心潮——孤独与无聊都不动
        # （无聊驱动她换地方，不能因为群里吵就一直待着）。
        if (
            ctx.is_group_lively or self._group_is_lively(state, now=now)
        ) and self._group_lively_allowed(ctx.session_id, now):
            self.dynamics.apply_event(state, "group_lively", now=now)
            if not ctx.is_wake:
                # 群里在聊、但没人在跟她说话：更闷、更想找人说两句
                self.dynamics.apply_event(state, "left_out", now=now)

        # 醒来：冷启动之后第一次有消息，从"刚醒"转成空闲
        if state.state == STATE_AWAKENING and state.world_time > 0:
            state.state = STATE_IDLE

        notes: list[str] = []
        woke = False
        # 睡眠中被明确叫醒 -> 打断睡眠
        if self._is_asleep(state) and self._wake_hit(ctx):
            await self._wake_up_state(state, ctx)
            if state.wake_note:
                notes.append(state.wake_note)
            woke = True
        # 「等会儿再睡」：说话算数——她说好了再待一会儿，就真的把这轮睡眠往后推。
        # 放在 sleep_notes 之前：这一轮给她的说明就该是"别催他"那版。
        delay_word = self._sleep_delay_hit(ctx, state)
        if delay_word:
            self.delay_sleep(
                state,
                reason=f"他说「{delay_word}」",
                by=str(ctx.user_name or ctx.user_id or ""),
            )
        if not state.is_sleeping:
            # 有人跟她说话本身就压一点困意：聊起来了就不会一下就困死过去
            self.relieve_sleep_pressure(state)
        notes.extend(self.sleep_notes(state))
        if not state.cold_start_done:
            notes.append(
                "你刚从沉睡中苏醒，还有点迷糊。说话可以简短、带点困意。"
                "这是你第一次在这个会话里醒来。"
            )
            state.cold_start_done = True
        return notes, woke

    async def note_presence(self, ctx: MessageContext) -> None:
        """轻量记录「谁在说话」，不触发任何 LLM 调用。

        群聊里大部分消息不会走到主人格，但 Bot 需要知道谁在场，因此单独提供这个入口。
        每条消息都会记一笔（存在感 + 最近聊天上下文），状态体量很小、写入在 SQLite WAL 下开销可控。
        """

        if not self.is_enabled(ctx.session_id):
            return
        if not ctx.user_id:
            return
        now = self._now()
        async with self.session_state(ctx.session_id) as state:
            self._note_presence(state, ctx)
            # 到达记录只在调试模式下写：正常运行时"谁说了什么、判断成什么"
            # 由意图路由插件那本流水负责，这边不用再留一份。
            if self.debug:
                await self._log_event(
                    state,
                    "incoming",
                    {
                        "user": ctx.user_name or ctx.user_id,
                        "user_id": ctx.user_id,
                        "text": _clip_log(ctx.text),
                        "wake": bool(ctx.is_wake),
                        "mentioned": bool(ctx.is_mentioned),
                        "soft": bool(ctx.is_soft_wake),
                        "private": bool(ctx.is_private),
                        "images": len(list(ctx.image_urls or [])),
                    },
                    origin_session=ctx.session_id,
                )

    def _resolve_say_at_targets(self, state: WorldState, raw_targets: Sequence[str]) -> list[str]:
        """把 say 动作里的 ``at`` 目标解析成真实平台 user_id（支持直接写 ID 或最近群聊昵称）。"""

        self_id = str(getattr(state, "bot_qq", "") or "").strip()
        name_to_id: dict[str, str] = {}
        known_ids: set[str] = set()
        for uid, info in (getattr(state, "user_presence", None) or {}).items():
            uid_text = str(uid or "").strip()
            if not uid_text or uid_text in ("__self__", "unknown", self_id):
                continue
            known_ids.add(uid_text)
            if isinstance(info, dict):
                uname = str(info.get("name") or "").strip()
                if uname:
                    name_to_id[uname] = uid_text
        for row in reversed(list(getattr(state, "recent_chat", None) or [])):
            if not isinstance(row, dict) or row.get("is_self") or row.get("internal"):
                continue
            uid_text = str(row.get("user_id") or "").strip()
            uname = str(row.get("name") or "").strip()
            if not uid_text or uid_text in ("__self__", "unknown", self_id):
                continue
            known_ids.add(uid_text)
            if uname and uname not in name_to_id:
                name_to_id[uname] = uid_text
        resolved: list[str] = []
        seen: set[str] = set()
        for item in raw_targets:
            token = str(item or "").strip().lstrip("@＠").strip()
            if not token or token in ("__self__", self_id):
                continue
            uid = token if token in known_ids else name_to_id.get(token, token)
            if uid in ("__self__", self_id) or uid in seen:
                continue
            seen.add(uid)
            resolved.append(uid)
            if len(resolved) >= 5:
                break
        return resolved

    def _maybe_inject_typo(self, state: WorldState, outcome: TickOutcome) -> None:
        """按配置概率为这一轮的 ``messages`` 注入活人手滑（错字 / 拼音误触 / 劈半句）及撤回或纠偏。"""

        style = getattr(self.world, "reply_style", None)
        if style is None or not bool(getattr(style, "typo_enabled", False)):
            return
        if not outcome.messages:
            return
        # 待确认问题与转发预览、回执按原文绑定，不能随机拆句或改字。
        from ..agent_dispatch import origin_attachments
        window = origin_attachments(outcome.session_id, outcome.requester_user)
        if window and window.pending:
            return
        has_shaky_fn = getattr(self, "has_aftermath", None)
        shaky = bool(callable(has_shaky_fn) and has_shaky_fn(state, "shaky_typing"))
        affect = float(getattr(state, "affect", 0.0) or 0.0)
        if shaky:
            prob = float(getattr(style, "typo_shaky_probability", 0.14) or 0.14)
        elif affect >= 0.7:
            prob = float(getattr(style, "typo_high_arousal_probability", 0.08) or 0.0)
        else:
            prob = float(getattr(style, "typo_base_probability", 0.03) or 0.0)
        min_len = int(getattr(style, "typo_min_message_length", 6) or 6)
        max_n = int(getattr(style, "typo_max_per_conversation", 1) or 1)
        allow_recall = bool(getattr(style, "typo_recall_enabled", True)) and callable(
            getattr(self.messenger, "recall_message", None)
        )
        updated, edits = apply_liveliness_quirks(
            outcome.messages,
            enabled=True,
            probability=prob,
            min_length=min_len,
            max_per_conversation=max_n,
            typo_enabled=True,
            pinyin_enabled=bool(getattr(style, "typo_pinyin_enabled", True)),
            split_enabled=bool(getattr(style, "typo_split_enabled", True)),
            allow_recall=allow_recall,
            valence=float(getattr(state, "valence", 0.0) or 0.0),
            rng=self.typo_rng,
        )
        if not edits:
            return
        outcome.messages = updated
        inserted_indices: list[int] = []
        recall_map = dict(getattr(outcome, "recall_quirks", {}) or {})
        for ed in edits:
            if ed.resolution == "recall_resend":
                recall_map[ed.index] = {
                    "kind": ed.kind,
                    "sent_text": ed.sent_text,
                    "original": ed.original,
                    "followup_text": ed.followup_text,
                    "delay_seconds": ed.delay_seconds,
                }
            elif ed.resolution in ("followup", "split"):
                inserted_indices.append(ed.index)
        outcome.recall_quirks = recall_map
        if inserted_indices and outcome.requires_generation_bindings:
            bindings = outcome.pending_speech_bindings.get(outcome.session_id)
            if isinstance(bindings, list):
                for idx in reversed(inserted_indices):
                    if 0 <= idx <= len(bindings):
                        bindings.insert(idx + 1, None)

    def _cold_accounting_enabled(self) -> bool:
        cfg = getattr(self.world, "cold_accounting", None)
        return bool(getattr(cfg, "enabled", True)) if cfg is not None else False

    def _cold_split_active(self) -> bool:
        if not self._cold_accounting_enabled():
            return False
        if self.helper_llm is None:
            return False
        allow_shared = bool(
            getattr(getattr(self.world, "cold_accounting", None), "allow_shared_llm", False)
        )
        return bool(
            self._has_dedicated_helper_llm
            or self.helper_llm is not self.llm
            or allow_shared
        )

    def _cold_mood_refine_enabled(self) -> bool:
        cfg = getattr(self.world, "cold_accounting", None)
        return bool(getattr(cfg, "mood_refine_enabled", True)) if cfg is not None else True

    def _should_run_cold_accounting(
        self, ctx: MessageContext, parsed: ParseResult, outcome: TickOutcome
    ) -> bool:
        if not self._cold_split_active():
            return False
        if bool(getattr(parsed, "silent", False)):
            return False
        if not (outcome.said_messages() or outcome.routed):
            return False
        if self.is_plugin_command(getattr(ctx, "text", "") or ""):
            return False
        return True

    def _maybe_spawn_cold_accounting(
        self,
        *,
        state: WorldState,
        ctx: MessageContext,
        parsed: ParseResult,
        outcome: TickOutcome,
        persona_text: str,
        intimate: bool,
    ) -> None:
        if not self._should_run_cold_accounting(ctx, parsed, outcome):
            return
        uid = str(getattr(ctx, "user_id", "") or "")
        inline_filled = {
            "memory": bool(str(parsed.memory or "").strip()),
            "chat_note": bool(str(parsed.chat_note or "").strip()),
            "open_topic": bool(str(parsed.open_topic or "").strip()),
            "heart_knot": bool(str(parsed.heart_knot or "").strip()),
            "grudge": bool(str(parsed.grudge or "").strip() or parsed.forgive),
            "own_topic": bool(str(parsed.own_topic or "").strip() or parsed.own_topic_done),
            "affinity_delta": abs(float(parsed.affinity_delta or 0.0)) > 1e-9,
        }
        grudge_row = self.grudge_for(state, uid) if uid else None
        job = {
            "session_id": str(ctx.session_id),
            "user_id": uid,
            "user_name": str(getattr(ctx, "user_name", "") or ""),
            "is_private": bool(getattr(ctx, "is_private", False)),
            "user_text": str(getattr(ctx, "text", "") or ""),
            "dialogue": outcome.accounting.dialogue if outcome.accounting else "",
            "bot_messages": [] if outcome.accounting else list(outcome.said_messages()),
            "persona_brief": str(persona_text or "")[:300],
            "existing_open_topics": [
                str(item.get("text") or "")
                for item in (state.open_topics or [])
                if isinstance(item, dict) and str(item.get("who") or "") == uid
            ],
            "existing_own_topics": [
                str(item.get("text") or "")
                for item in (state.own_topics or [])
                if isinstance(item, dict)
            ],
            "existing_grudge": str((grudge_row or {}).get("reason") or ""),
            "hot_tone": str(parsed.tone or ""),
            "hot_valence_delta": float(parsed.valence_delta or 0.0),
            "snapshot_mood_version": int(getattr(state, "mood_version", 0) or 0),
            "intimate": bool(intimate),
            "now_ts": float(self._now()),
            "inline_filled": inline_filled,
        }
        if outcome.accounting is not None:
            outcome.accounting.job = job
        else:
            reply_effects.spawn_cold(self, job)

    async def drain_cold_tasks(self) -> None:
        """等待所有在飞冷路径记账任务结束（主要用于测试与优雅停机）。"""

        pending = [t for t in list(self._cold_tasks) if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _run_cold_accounting(self, job: dict[str, Any]) -> None:
        """冷路径异步记账：调用打杂模型抽取记忆/好感/话题等，再持锁写库（情绪带乐观锁）。"""

        session_id = str(job.get("session_id") or "")
        if not session_id:
            return
        try:
            now_dt = datetime.fromtimestamp(float(job.get("now_ts") or self._now()))
        except (OSError, OverflowError, ValueError):
            now_dt = None
        pronoun = pronounce_for(getattr(self.world, "gender", "female"))
        sys_p, user_p = self.prompts.build_cold_accounting_prompt(
            user_id=str(job.get("user_id") or ""),
            user_name=str(job.get("user_name") or ""),
            is_private=bool(job.get("is_private", False)),
            user_text=str(job.get("user_text") or ""),
            bot_messages=list(job.get("bot_messages") or []),
            dialogue=str(job.get("dialogue") or ""),
            now=now_dt,
            persona_brief=str(job.get("persona_brief") or ""),
            existing_open_topics=list(job.get("existing_open_topics") or []),
            existing_own_topics=list(job.get("existing_own_topics") or []),
            existing_grudge=str(job.get("existing_grudge") or ""),
            hot_tone=str(job.get("hot_tone") or ""),
            hot_valence_delta=float(job.get("hot_valence_delta") or 0.0),
            profile_enabled=bool(getattr(self.world.profile, "enabled", True)),
            mood_refine_enabled=self._cold_mood_refine_enabled(),
            pronoun=pronoun,
        )
        raw = await self._ask_helper(session_id, sys_p, user_p)
        if not raw:
            return
        payload, _rep, _nl = extract_json_object_with_repair(raw)
        if not isinstance(payload, dict):
            return

        inline = dict(job.get("inline_filled") or {})
        mem = "" if inline.get("memory") else json_actions.parse_memory(payload.get("memory"))
        chat_note = (
            "" if inline.get("chat_note") else json_actions._clean_note(payload.get("chat_note"))
        )
        open_topic = (
            "" if inline.get("open_topic") else json_actions._clean_note(payload.get("open_topic"))
        )
        heart_knot = (
            "" if inline.get("heart_knot") else json_actions._clean_note(payload.get("heart_knot"))
        )
        grudge = "" if inline.get("grudge") else json_actions._clean_note(payload.get("grudge"))
        forgive = False if inline.get("grudge") else json_actions._as_bool(payload.get("forgive"))
        own_topic = (
            "" if inline.get("own_topic") else json_actions._clean_note(payload.get("own_topic"))
        )
        own_topic_done = (
            False
            if inline.get("own_topic")
            else json_actions._as_bool(payload.get("own_topic_done"))
        )
        affinity_delta = (
            0.0
            if inline.get("affinity_delta")
            else json_actions._parse_affinity_delta(payload.get("affinity_delta"))
        )
        valence_refine = max(
            -0.3,
            min(0.3, json_actions._parse_valence_delta(payload.get("valence_refine"))),
        )

        uid = str(job.get("user_id") or "")
        uname = str(job.get("user_name") or "")
        snap_ver = int(job.get("snapshot_mood_version") or 0)
        now_ts = float(job.get("now_ts") or self._now())
        mood_applied = False
        mood_stale = False

        try:
            async with self.session_state(session_id) as state:
                if mem:
                    self.note_memory_hint(state, mem)
                if chat_note:
                    self.note_chat_note(state, chat_note, session_id)
                if open_topic:
                    cold_ctx = SimpleNamespace(
                        user_id=uid, user_name=uname, session_id=session_id
                    )
                    self.note_open_topic(state, cold_ctx, open_topic)
                if heart_knot:
                    self.note_heart_knot(state, heart_knot, about=uid)
                if forgive and uid:
                    self.resolve_grudge(state, user_id=uid)
                elif grudge and uid:
                    self.note_grudge(
                        state,
                        grudge,
                        user_id=uid,
                        user_name=uname,
                        session_id=session_id,
                    )
                if own_topic_done:
                    self.mark_own_topic_done(state, user_id=uid)
                if own_topic:
                    self.note_own_topic(
                        state,
                        own_topic,
                        user_id=uid,
                        user_name=uname,
                        session_id=session_id,
                    )
                if abs(affinity_delta) > 1e-9 and uid:
                    self.profiles.apply_reply_affinity(
                        session_id,
                        uid,
                        affinity_delta,
                        reason=(mem or "冷路径结算")[:60],
                        now=now_ts,
                    )
                if self._cold_mood_refine_enabled() and abs(valence_refine) > 1e-9:
                    cur_ver = int(getattr(state, "mood_version", 0) or 0)
                    if cur_ver == snap_ver:
                        self._apply_valence_delta(
                            state, valence_refine, intimate=bool(job.get("intimate"))
                        )
                        mood_applied = True
                    else:
                        mood_stale = True
                        self._log(
                            "debug",
                            f"[cold_accounting] 丢弃过期情绪精修 snapshot={snap_ver} current={cur_ver}",
                        )
                await self._log_event(
                    state,
                    "cold_accounting",
                    {
                        "user": uname or uid,
                        "memory": mem,
                        "open_topic": open_topic,
                        "heart_knot": heart_knot,
                        "grudge": grudge,
                        "forgive": forgive,
                        "own_topic": own_topic,
                        "affinity_delta": round(affinity_delta, 3),
                        "valence_refine": round(valence_refine, 3),
                        "mood_applied": mood_applied,
                        "mood_stale": mood_stale,
                    },
                    origin_session=session_id,
                )
        except Exception as exc:  # noqa: BLE001 - 冷路径失败不影响主流程
            self._log("debug", f"[cold_accounting] 异步记账失败：{exc}")

    async def evaluate_echo_fast_path(
        self, session_id: str, *, now: float | None = None
    ) -> dict[str, Any] | None:
        """接龙/复读快通道（v3.1.0）：识别文字与图片复读，带简短人设与当前状态调裁判模型决定跟/打断/潜水。"""

        if not self.is_enabled(session_id) or self.temp_ended(session_id):
            return None
        cfg = getattr(self.world, "echo_reply", None)
        if cfg is None or not bool(getattr(cfg, "enabled", True)):
            return None
        key_lock = f"{self.state_key(session_id)}|{session_id}"
        if key_lock in self._echo_inflight:
            return None
        self._echo_inflight.add(key_lock)
        try:
            cur_now = float(now if now is not None else self._now())
            window = max(10.0, float(getattr(cfg, "window_seconds", ECHO_WINDOW_SECONDS) or ECHO_WINDOW_SECONDS))
            min_text = max(2, int(getattr(cfg, "trigger_threshold", ECHO_MIN_COUNT) or ECHO_MIN_COUNT))
            min_senders = max(1, int(getattr(cfg, "min_senders", ECHO_MIN_SENDERS) or ECHO_MIN_SENDERS))
            img_enabled = bool(getattr(cfg, "image_echo_enabled", True))
            min_img = max(2, int(getattr(cfg, "image_echo_threshold", min_text) or min_text))

            async with self.session_state(session_id) as state:
                if self._is_asleep(state) or not self._passive_reply_allowed(state):
                    return None
                rows = [
                    item
                    for item in list(state.recent_chat or [])
                    if isinstance(item, dict)
                    and str(item.get("origin") or state.session_id) == str(session_id)
                ]
                if not rows:
                    return None
                tail_item = rows[-1]
                if tail_item.get("is_self") or tail_item.get("internal"):
                    return None
                tail_seq = int(tail_item.get("seq") or 0)
                if tail_seq > 0 and tail_seq <= int(getattr(state, "last_echo_handled_seq", 0) or 0):
                    return None

                tail_text = str(tail_item.get("text") or "")
                is_img = bool(img_enabled and _is_image_echo_row(tail_item, tail_text))
                tail_key = "" if is_img else _echo_key(tail_text)
                if not is_img and not tail_key:
                    return None

                tail_at = float(tail_item.get("at") or 0.0)
                run = [tail_item]
                for item in reversed(rows[:-1]):
                    if item.get("is_self") or item.get("internal"):
                        break
                    item_at = float(item.get("at") or 0.0)
                    if tail_at and item_at and abs(tail_at - item_at) > window:
                        break
                    row_text = str(item.get("text") or "")
                    if is_img:
                        if not _is_image_echo_row(item, row_text):
                            break
                    else:
                        if _is_image_echo_row(item, row_text) or _echo_key(row_text) != tail_key:
                            break
                    run.append(item)
                run.reverse()
                senders = {
                    str(item.get("user_id") or item.get("name") or "")
                    for item in run
                    if str(item.get("user_id") or item.get("name") or "")
                }
                threshold = min_img if is_img else min_text
                if len(run) < threshold or len(senders) < min_senders:
                    return None

                join_cd = max(0.0, float(getattr(cfg, "join_cooldown_seconds", 180.0) or 0.0))
                break_cd = max(0.0, float(getattr(cfg, "break_cooldown_seconds", 300.0) or 0.0))
                max_joins = max(0, int(getattr(cfg, "max_consecutive_joins", 2) or 0))
                consecutive = int(getattr(state, "echo_consecutive_joins", 0) or 0)
                join_allowed = (
                    (cur_now - float(getattr(state, "last_echo_at", 0.0) or 0.0) >= join_cd)
                    and (consecutive < max_joins)
                )
                break_allowed = (
                    cur_now - float(getattr(state, "last_echo_break_at", 0.0) or 0.0) >= break_cd
                )
                if not join_allowed and not break_allowed:
                    return None
                if tail_seq > 0:
                    state.last_echo_handled_seq = tail_seq

                names = list(
                    dict.fromkeys(
                        str(item.get("name") or item.get("user_id") or "").strip()
                        for item in run
                        if str(item.get("name") or item.get("user_id") or "").strip()
                    )
                )
                chain_kind = "image" if is_img else "text"
                tail_images = [
                    str(ref).strip()
                    for ref in (tail_item.get("images") or [])
                    if str(ref).strip()
                ]
                if is_img:
                    caps = [
                        str(v).strip()
                        for v in image_captions_of(tail_item).values()
                        if str(v).strip()
                    ]
                    chain_summary = f"连续发图/表情包（最后一张：{caps[0] if caps else '未知画面'}）"
                else:
                    chain_summary = f"「{tail_text.strip()[:40]}」"
                state_snapshot = WorldState.from_payload(state.to_payload(), state.session_id)

            if self.judge_llm is None and self.helper_llm is None:
                return None
            persona_text = await self._persona_text(session_id)
            pronoun = pronounce_for(getattr(self.world, "gender", "female"))
            sys_p, user_p = self.prompts.build_echo_judge_prompt(
                persona_brief=persona_text,
                state=state_snapshot,
                chain_kind=chain_kind,
                chain_summary=chain_summary,
                chain_count=len(run),
                senders=names,
                consecutive_joins=consecutive,
                join_allowed=join_allowed,
                break_allowed=break_allowed,
                pronoun=pronoun,
            )
            raw = await self._ask_judge(session_id, sys_p, user_p)
            if not raw:
                return None
            payload, _rep, _nl = extract_json_object_with_repair(raw)
            if not isinstance(payload, dict):
                return None
            mode = str(payload.get("mode") or "lurk").strip().lower()
            if mode == "join" and not join_allowed:
                mode = "lurk"
            if mode == "break" and not break_allowed:
                mode = "lurk"
            if mode not in ("join", "break"):
                return None

            reply_text = " ".join(str(payload.get("text") or "").split())[:60]
            reply_images: list[str] = []
            if mode == "join":
                if chain_kind == "image" and tail_images:
                    reply_images = list(tail_images[-1:])
                elif chain_kind == "text" and not reply_text:
                    reply_text = tail_text.strip()[:60]
            if not reply_text and not reply_images:
                return None

            async with self.session_state(session_id) as state:
                if self._is_asleep(state):
                    return None
                if mode == "join":
                    state.last_echo_at = cur_now
                    state.echo_consecutive_joins = int(getattr(state, "echo_consecutive_joins", 0) or 0) + 1
                else:
                    state.last_echo_break_at = cur_now
                    state.echo_consecutive_joins = 0
                chat_line = reply_text or "（跟着发了一张图）"
                recorded = state.note_chat(
                    user_id="__self__",
                    name=state.bot_current_nickname or state.bot_base_nickname or "你",
                    text=chat_line,
                    now=cur_now,
                    keep=self.chat_history_limit(),
                    is_self=True,
                    images=reply_images or None,
                    origin=session_id,
                )
                state.note_reply(chat_line, session_id=session_id)
                self._tag_chat_origin(state, session_id, recorded)
                self._count_passive_reply(state)
                await self._log_event(
                    state,
                    "echo_reply",
                    {
                        "mode": mode,
                        "kind": chain_kind,
                        "count": len(run),
                        "text": reply_text,
                        "images": len(reply_images),
                    },
                    place=session_id,
                    origin_session=session_id,
                )
            return {
                "mode": mode,
                "kind": chain_kind,
                "count": len(run),
                "text": reply_text,
                "images": reply_images,
            }
        finally:
            self._echo_inflight.discard(key_lock)

    async def offer_image_reaction(
        self,
        session_id: str,
        *,
        images: Iterable[str],
        captions: Iterable[str] = (),
        score: int | None = None,
        event_id: str = "",
        sender: str = "",
        now: float = 0.0,
    ) -> dict[str, Any]:
        """插件侧看完图后，把"这张图有点意思"交给她这一拍去决定说不说。

        只**登记意愿**：不调模型、不发消息。同一张图只记一份（``event_id`` 相同就覆盖）。

        ``score`` 不给（``None``）就等 :meth:`_maybe_react_to_images` 用判断模型评一次；
        给了就沿用调用方的判断（0~3）。
        """

        media = self.world.media
        if not media.reaction_enabled:
            return {"ok": False, "reason": "看图接话关着"}
        pictures = [str(url or "").strip() for url in images if str(url or "").strip()]
        if not pictures:
            return {"ok": False, "reason": "没有图片"}
        limit = max(1, int(media.reaction_max_images))
        stamp = float(now or self._now())
        async with self.session_state(session_id) as state:
            gap = max(0.0, float(media.reaction_cooldown_minutes) * 60.0)
            last = float(state.image_spoke_at or 0.0)
            if gap and last and stamp - last < gap:
                return {"ok": False, "reason": "同群间隔还没到"}
            if not self._within_hourly_limit(state):
                return {"ok": False, "reason": "这一小时主动说话够多了"}
            state.image_reaction = {
                "event_id": str(event_id or ""),
                "session_id": session_id,
                "images": pictures[:limit],
                "captions": [str(item or "") for item in captions][:limit],
                "score": None if score is None else max(0, min(3, int(score))),
                "sender": str(sender or ""),
                "at": stamp,
            }
            await self._log_event(
                state,
                "image_seen",
                {"images": len(pictures), "sender": str(sender or "")},
            )
        return {"ok": True}

    async def _maybe_react_to_images(self, state: WorldState, outcome: TickOutcome) -> None:
        """这一拍要不要因为一张图主动接一句（只看登记过的那一张）。"""

        picture = dict(state.image_reaction or {})
        if not picture:
            return
        media = self.world.media
        if not media.reaction_enabled:
            state.image_reaction = {}
            return
        stamp = self._now()
        received = float(picture.get("at") or 0.0)
        window = max(1.0, float(media.reaction_window_minutes) * 60.0)
        if received and stamp - received > window:
            # 窗口刚过、她这会儿正好空下来：再给**一次**机会。过期判断在忙判据之前，
            # 宽限期内每拍都会进来，所以放行标记必须落进状态里（``late_pass``）——
            # 下一拍就算她还空着也直接丢，免得每拍都去调判断模型。
            if (
                not bool(picture.get("late_pass"))
                and stamp - received <= window + IMAGE_REACTION_LATE_GRACE_SECONDS
                and not self._is_asleep(state)
                and not (state.current_action or state.current_plan)
            ):
                picture["late_pass"] = True
                state.image_reaction = dict(picture)
            else:
                # 图已经过去太久：这会儿再冒一句"刚才那图"就很怪
                state.image_reaction = {}
                await self._log_event(
                    state,
                    "image_reaction_skip",
                    {"action": "image_reaction", "note": "看了张图，没插话"},
                    outcome=outcome,
                )
                return
        # 手头有事 / 睡着 / 被冷落冷却：留着，等下一拍（窗口过了就自己丢）
        # 2026-11-03（用户）：**刚聊过不算**——看见张图顺口接一句本来就是聊天的一部分，
        # 拦它反而奇怪。所以这里不再看 ``proactive_blocked`` / ``conversation_active``。
        if self._is_asleep(state):
            return
        if state.current_action or state.current_plan:
            return
        if state.cooldown_until and state.world_time < int(state.cooldown_until):
            return
        if not self._within_hourly_limit(state):
            state.image_reaction = {}
            await self._log_event(
                state,
                "image_reaction_skip",
                {"action": "image_reaction", "note": "这一小时主动说话够多了，这张图不说了"},
                outcome=outcome,
            )
            return
        home = str(picture.get("session_id") or state.session_id or "")
        if not home or not self.is_enabled(home):
            state.image_reaction = {}
            return
        threshold = max(0, int(media.reaction_interest))
        score = picture.get("score")
        if threshold and score is None:
            # 有趣分没给：让判断模型评一次（每张图最多一次，评价就记回状态里）
            judged = await self._image_interest_score(home, picture)
            if judged is not None:
                picture["score"] = judged
                state.image_reaction = dict(state.image_reaction or {}, score=judged)
            score = judged
        if threshold:
            if score is None:
                state.image_reaction = {}
                await self._log_event(
                    state,
                    "image_reaction_skip",
                    {"action": "image_reaction", "note": "看不出这图有没有意思，先不冒泡"},
                    outcome=outcome,
                )
                return
            if int(score) < threshold:
                state.image_reaction = {}
                await self._log_event(
                    state,
                    "image_reaction_skip",
                    {
                        "action": "image_reaction",
                        "note": f"这图不太有意思（{int(score)}/3，够 {threshold} 才说）",
                    },
                    outcome=outcome,
                )
                return
        node = self.node(state.node_id)
        messages = await self._generate_text_actions(
            state,
            node,
            self._image_reaction_instruction(picture),
            session_id=home,
            autonomy=True,
            only_here=True,
        )
        if not messages:
            state.image_reaction = {}
            await self._log_event(
                state,
                "image_reaction_skip",
                {"action": "image_reaction", "note": "她看了图，觉得没什么可说的，没吭声"},
                outcome=outcome,
            )
            return
        for text in messages:
            outcome.add_speech(text, home)
        state.image_spoke_at = stamp
        state.image_reaction = {}
        self._count_autonomous(state)
        state.add_event("image", {"score": int(score or 0)})
        await self._log_event(
            state,
            "image_reaction",
            {"score": int(score or 0), "messages": list(messages)},
            outcome=outcome,
            target=home,
        )

    async def _image_interest_score(
        self, session_id: str, picture: Mapping[str, Any]
    ) -> int | None:
        """这张图值不值得接一句（0~3）。判断不出来就返回 ``None``。

        走判断模型通道（``_ask_judge``，没配判断模型就跟随打杂模型），与别的轻判断
        同一个口径；**只回一个数字**，别让它在这一步开始聊天。
        """

        captions = [
            str(item or "").strip() for item in (picture.get("captions") or [])
        ]
        captions = [line for line in captions if line]
        if not captions:
            return None
        system_prompt = (
            "你是一个打分器：判断一张群聊图片值不值得有人接一句话。"
            "你看不到图本身、只看得到画面的文字描述，所以不要因为「可爱」「好看」加分。"
            "只回一个 0~3 的整数，不要解释、不要标点、不要别的字。"
        )
        prompt = "\n".join(
            [
                "群里有人发了张图，画面是：",
                *[f"- {line}" for line in captions[:4]],
                "",
                "打分标准（先在心里找「一开口能说什么」，再给分）：",
                "0 = 没什么可聊的：截图、文件、看不清、纯文字图、纯风景照；",
                "1 = 一眼就过去：普通自拍、普通立绘、没有可聊的点；",
                "2 = 有可以接一句的抓手：某个人或东西的状态很明显（猫压着键盘、饭糊了）；",
                "3 = 有一个「一开口就能笑、能吐槽」的抓手：图上有字有梗、动作或表情夸张、"
                "有明显反差（贵东西配便宜货、认真的表情配搞笑的事）。",
                "额外规则：",
                "- 看不出来的地方按 1 分算，不要替它想象。",
                "- 人物立绘、插画、自拍、明星图，最多 2 分，除非图上有字或有梗。",
                "- 拿不准的时候给低的那一档。",
                "",
                "只回数字。",
            ]
        )
        text = await self._ask_judge(session_id, system_prompt, prompt)
        match = re.search(r"[0-3]", str(text or ""))
        if not match:
            return None
        return int(match.group(0))

    def _image_reaction_instruction(self, picture: Mapping[str, Any]) -> str:
        """看图接话那一句的指令：这一句必须落在"这张图"上。

        用户 m20487：自主开口那套提示词没问题，但要对图片更聚焦——图里有内容就聊图，
        图里没什么可说的就不吭声。所以这里做三件事：①把画面单独列成一块，明确
        "这一句就说这个"；②点名禁止转到别的话题、也禁止把别处（私聊/别的群）刚聊的
        事搬过来；③带上是谁发的，让她那句有"对着这张图/这个人"的落点。
        """

        sender = str(picture.get("sender") or "").strip()
        captions = [str(item or "").strip() for item in (picture.get("captions") or [])]
        captions = [line for line in captions if line]
        lines = ["群里有人刚发了一张图，你瞄了一眼。"]
        lines.append("画面里的东西（你这一句就说这里面的东西）：")
        if captions:
            for line in captions[:4]:
                lines.append(f"- {line}")
        else:
            lines.append("- （没看清：只说画面里一眼能看见的东西，别替它编细节）")
        if sender:
            lines.append(f"（这张图是 {sender} 发的）")
        lines.extend(
            [
                "",
                "先在心里点出最想说的那一点——画面里的人、写的字、小物件、表情、哪里好笑——"
                "然后就着这一点随口接一句：5~20 个字，可以只有半句、可以只吐槽一句；"
                "不用解释你在说什么，也别硬凑。",
                "别转去别的话题：不要把别处（私聊、别的群）刚聊的事搬到这里说，"
                "也不要借着这张图开始打听别的事。",
                "图里没什么可说的、或者已经过时了，就返回空的动作列表，这一轮别出声。",
            ]
        )
        return "\n".join(lines)
