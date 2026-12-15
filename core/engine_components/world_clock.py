"""R3 世界时间与持续动作的纯计算契约。"""
from __future__ import annotations
from typing import Any, Mapping


def elapsed_ticks_by_wall_clock(action: Mapping[str, Any], *, now: float, tick_seconds: float) -> int:
    try:
        started_ms = int(action.get("started_at_ms") or 0)
    except (TypeError, ValueError):
        return 0
    if started_ms <= 0 or now - started_ms / 1000.0 <= 0 or tick_seconds <= 0:
        return 0
    return int((now - started_ms / 1000.0) // tick_seconds)


def action_real_minutes(action: Mapping[str, Any], *, now: float, tick_seconds: float) -> float:
    ticks_minutes = max(0.0, int(action.get("elapsed_ticks", 0) or 0) * tick_seconds / 60.0)
    try:
        started_ms = int(action.get("started_at_ms") or 0)
    except (TypeError, ValueError):
        started_ms = 0
    if started_ms <= 0:
        return ticks_minutes
    return max(ticks_minutes, max(0.0, (now - started_ms / 1000.0) / 60.0))
