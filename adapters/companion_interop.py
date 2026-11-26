"""面向平级配套插件（如 intent_router）的跨插件联动公开契约实现。"""

from __future__ import annotations

from typing import Any
from ..core.ports import SEND_ACCEPTED
from ..core.ports import SEND_DELIVERED
import time

from .component_base import PluginComponent


class CompanionInterop(PluginComponent):
    async def pending_intervention(self, session_id: str) -> float:
        """联动接口：她正在等群友拿主意吗？返回等待截止时间戳（0 = 不在等）。

        「意图路由」在等待期间会把这个会话的消息**合并放行、跳过回复冷却**，
        让群友的回应尽快交到她手里；查不到或出错一律返回 0，路由照旧工作。
        """

        if not session_id:
            return 0.0
        try:
            return float(await self.engine.pending_intervention(session_id))
        except Exception:
            return 0.0

    async def get_routing_context(self, session_id: str, *, exclude_event_ids=(), max_messages: int = 20, max_chars: int = 8000) -> dict[str, Any] | None:
        """Exact-session read-only context; disabled sessions have no snapshot."""
        if not self.enabled or not session_id or session_id not in self.engine.enabled_session_ids():
            return {"api_version": 1, "status": "not_managed", "session_id": session_id, "messages": []}
        return self.engine.routing_context.snapshot(session_id, exclude_event_ids=exclude_event_ids,
            max_messages=max_messages, max_chars=max_chars)

    def _notify_routing_sent_context(self, session_id: str, text: str, *, operation_id: str, segment_id: str, status: str, message_ids=()) -> None:
        if status not in {SEND_ACCEPTED, SEND_DELIVERED}:
            return
        try:
            from astrbot.core.star.star import star_map
            for meta in star_map.values():
                peer = getattr(meta, "star_cls", None)
                callback = getattr(peer, "record_sent_context", None)
                if callable(callback):
                    callback(session_id, send_operation_id=operation_id, segment_id=segment_id,
                        text=text, message_id=str(next(iter(message_ids or ()), "")), delivery=status,
                        occurred_at=time.time())
        except Exception as exc:
            self.logger.debug(f"[virtual_world] 路由发送上下文通知失败：{exc}")

    async def social_snapshot(self, session_id: str) -> dict[str, Any] | None:
        """某个会话当前的状态快照，供其他插件联动（例如意图路由按社交欲调阈值）。

        会话没启用本插件时返回 None，调用方应当回落到自己的默认行为。
        """

        if not self.enabled or not session_id:
            return None
        try:
            if not self.engine.is_enabled(session_id):
                return None
            state = await self.engine.load_state(session_id, cold_start=False)
        except Exception:
            return None
        return {
            # affect 是「心潮」；social 是老名字，保留给还没更新的联动方
            "affect": round(state.affect, 4),
            "social": round(state.affect, 4),
            # 效价：心情好坏（0.5 中性）。联动方可以据此区分"孤独想聊"和"恼火想怼"
            "valence": round(state.valence, 4),
            "storm": bool(state.storm),
            "loneliness": round(state.loneliness, 4),
            "energy": round(state.energy, 4),
            "curiosity": round(state.curiosity, 4),
            "boredom": round(state.boredom, 4),
            "willingness": round(self.engine.willingness(state), 4),
            "mood": state.mood,
            "state": state.state,
            "style_cell": state.last_style_cell,
            # 睡着时联动方最好直接不判断（意图路由会拿它当硬门）
            "sleeping": bool(self.engine.is_asleep(state)),
            "node_id": state.node_id,
            "world_time": state.world_time,
            "interject_enabled": bool(self.engine.world.decider.enabled),
        }

    async def reply_willingness(self, session_id: str) -> float | None:
        """她对「现在该不该开口」的整体意愿（0~1）。

        综合孤独感、无聊、好奇、心潮与疲惫、被冷落等因素，
        不启用本插件的会话返回 None，调用方应回落到自己的默认行为。
        """

        snapshot = await self.social_snapshot(session_id)
        if snapshot is None:
            return None
        return float(snapshot.get("willingness") or 0.0)
