"""编辑器和调试命令共用的世界快照片段。只读取本轮状态，不推进时间或加载其他会话。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import topic_steer
from .events import ABILITIES, ABILITY_LABELS, ability_hint, normalize_abilities, thread_step_lines
from .mood import day_mood_info

if TYPE_CHECKING:
    from .models import StateDynamics, WorldConfig
    from .state import WorldState


def day_mood_view(state: WorldState, dynamics: StateDynamics) -> dict[str, Any]:
    info = day_mood_info(state.day_mood)
    return {
        "id": str(state.day_mood or ""),
        "label": info.label if info is not None else "",
        "hint": info.hint if info is not None else "",
        "day": str(state.day_mood_day or ""),
        "enabled": bool(getattr(dynamics, "daily_mood_enabled", True)),
    }


def sleep_view(state: WorldState, world: WorldConfig, *, delay_minutes: int, hour: int) -> dict[str, Any]:
    """沿用世界的夜间判定和当前会话的推迟时间，不另建睡眠时钟。"""
    return {
        "sleep": {
            "pressure": round(
                max(0.0, min(1.0, float(state.sleep_pressure or 0.0))), 4
            ),
            "threshold": float(
                getattr(getattr(world, "sleep", None), "pressure_threshold", 0.85)
                or 0.85
            ),
            "delayed": bool(state.sleep_delayed),
            "delay_until": int(state.sleep_delay_until or 0),
            "delay_minutes": delay_minutes,
            "delay_reason": str(state.sleep_delay_reason or ""),
            "delay_by": str(state.sleep_delay_by or ""),
            "no_sleep_until": int(state.no_sleep_until or 0),
        },
        # 夜里没有 / 她正睡着的时候，编辑器把「睡眠压力」那一条藏起来：
        # 判定跟主插件自己用的那套（``world.night`` + 本地时钟）保持一致
        "night": {
            "now": bool(world.is_night_time(hour)),
            "sleeping": bool(state.is_sleeping),
            "start_hour": int(getattr(getattr(world, "night", None), "start_hour", 23) or 0),
            "end_hour": int(getattr(getattr(world, "night", None), "end_hour", 7) or 0),
        },
    }


def event_view(state: WorldState, world: WorldConfig) -> dict[str, Any]:
    values = normalize_abilities(state.abilities or world.abilities.initial)
    return {
        "abilities": {
            name: {
                "label": ABILITY_LABELS[name],
                "value": round(values[name], 3),
                "hint": ability_hint(values[name]),
            }
            for name in ABILITIES
        },
        "event_threads": [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "status": item.get("status"),
                "tier": item.get("tier"),
                "steps": thread_step_lines(item),
                "pending_followup": item.get("pending_followup"),
                "next_step_at": item.get("next_step_at"),
                "updated_at": item.get("updated_at"),
            }
            for item in list(state.event_threads or [])[-4:][::-1]
            if isinstance(item, dict)
        ],
        "pending_help": {
            "state": str((state.pending_help or {}).get("state") or ""),
            "title": str((state.pending_help or {}).get("title") or ""),
            "until": float(
                (state.pending_help or {}).get("active_until")
                or (state.pending_help or {}).get("idle_until")
                or 0.0
            ),
        },
        "event_digest": list(state.event_digest or []),
        # T15-S1：日程流水账跟事件分列表，调试时分开看
        "schedule_digest": list(getattr(state, "schedule_digest", None) or []),
        "events_enabled": bool(getattr(world.events, "enabled", True)),
    }


def conversation_view(state: WorldState, dynamics: StateDynamics) -> dict[str, Any]:
    """聊天情绪额度、未完话题和人际记录，仅保留原展示字段。"""
    return {
        "chat_mood": {
            "turn_cap": round(
                float(getattr(dynamics, "chat_valence_cap", 0.05) or 0.0),
                4,
            ),
            "daily_cap": round(
                float(
                    getattr(dynamics, "chat_valence_daily_cap", 0.15)
                    or 0.0
                ),
                4,
            ),
            "spent": round(float(state.chat_valence_spent or 0.0), 4),
            "day": str(state.chat_day or ""),
        },
        # 「还没聊完的事」：状态页能看到她在惦记什么
        "open_topics": [
            {
                "text": str(item.get("text") or ""),
                "who": str(item.get("who") or ""),
                "who_name": str(item.get("who_name") or ""),
                "asked": int(item.get("asked") or 0),
                "next_ask_at": float(item.get("next_ask_at") or 0.0),
            }
            for item in (state.open_topics or [])
            if isinstance(item, dict)
        ],
        # 「她记着的账」与「她自己的事」：状态页/调试里也能看见
        "grudges": [
            {
                "user_id": str(item.get("user_id") or ""),
                "who_name": str(item.get("who_name") or ""),
                "reason": str(item.get("reason") or ""),
                "at": float(item.get("at") or 0.0),
                "until": float(item.get("until") or 0.0),
            }
            for item in (state.grudges or [])
            if isinstance(item, dict)
        ],
        "own_topics": [
            {
                "text": str(item.get("text") or ""),
                "who": str(item.get("who") or ""),
                "who_name": str(item.get("who_name") or ""),
                "at": float(item.get("at") or 0.0),
            }
            for item in (state.own_topics or [])
            if isinstance(item, dict)
        ],
    }


def pending_topics_view(state: WorldState) -> dict[str, Any]:
    pending = topic_steer.pending(state)
    return {
        "topic_steer": {
            "line": topic_steer.visible_line(pending),
            "row": pending,
        },
        "heart_knots": [
            {
                "text": str(item.get("text") or ""),
                "about": str(item.get("about") or ""),
                "since": float(item.get("since") or 0.0),
            }
            for item in (state.heart_knots or [])
            if isinstance(item, dict)
        ],
    }
