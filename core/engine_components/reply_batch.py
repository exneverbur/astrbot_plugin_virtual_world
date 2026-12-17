"""R2 对话批次的纯逻辑。

这里不碰引擎、数据库或发送端口，只定义批次身份、去重、排序和合并候选。
ReplySubsystem 负责窗口生命周期与副作用；本模块负责可复验的批次契约。
"""
from __future__ import annotations

from typing import Any, Iterable

from ..state import chat_event_key


def event_key_of(record: dict[str, Any] | None) -> str:
    if not isinstance(record, dict):
        return ""
    stored = str(record.get("event_key") or "").strip()
    if stored:
        return stored
    return chat_event_key(
        str(record.get("origin") or record.get("session") or ""),
        str(record.get("message_id") or ""),
        str(record.get("event_id") or ""),
    )


def was_absorbed(record: dict[str, Any] | None) -> bool:
    return bool(record and record.get("absorbed"))


def record_text(record: dict[str, Any] | None) -> str:
    if not isinstance(record, dict):
        return ""
    return str(record.get("model_text") or record.get("text") or "")


def dedupe_and_sort(records: Iterable[dict[str, Any] | None]) -> list[dict[str, Any]]:
    """按真实到达顺序保留每个事件一条记录。"""
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    seen_ids: set[int] = set()
    for record in records:
        if not isinstance(record, dict) or id(record) in seen_ids:
            continue
        key = event_key_of(record)
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        seen_ids.add(id(record))
        ordered.append(record)
    ordered.sort(key=lambda item: (
        int(item.get("arrival_order") or 0),
        float(item.get("at") or 0.0),
    ))
    return ordered


def take_merge_candidates(
    queue: list[dict[str, Any]],
    *,
    origin: str,
    started_at: float,
    exclude_keys: set[str] | None = None,
    exclude_text: str = "",
    window: float,
    limit: int,
) -> list[dict[str, Any]]:
    """标记并取出本轮可合并消息；超出上限的记录保持原状态。"""
    budget = max(0, int(limit))
    if budget <= 0:
        return []
    picked: list[dict[str, Any]] = []
    keys = {str(item) for item in (exclude_keys or set()) if str(item)}
    current = " ".join(str(exclude_text or "").split())
    for item in queue:
        if len(picked) >= budget:
            break
        if item.get("absorbed") or item.get("picked") or item.get("interrupt_ignored"):
            continue
        if str(item.get("session") or "") != origin:
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        key = event_key_of(item)
        if key:
            if key in keys:
                item["picked"] = True
                continue
        elif current and " ".join(text.split()) == current:
            item["picked"] = True
            continue
        if float(item.get("at") or 0.0) - float(started_at) > float(window):
            continue
        item["picked"] = True
        picked.append(item)
    return picked


def quiet_delay(stamps, now, *, window, deadline, private=False, routed_batch=False):
    """Debounce only pending inputs, using their original monotonic arrival times."""
    if not stamps or window <= 0 or now >= deadline:
        return 0.0
    stamps = sorted(stamps)
    quiet = window
    if private:
        # Short first pause; preserve space for a slower multi-message contribution.
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        scale = max(1.0, window / 5.0)
        quiet = min(window, max(3.25 * scale, max(gaps) * 1.5) if gaps else 2.6 * scale)
    elif routed_batch and len(stamps) == 1:
        # The router already selected a batch. A separate pending wake still gets its full window.
        quiet = min(window, 1.5)
    return max(0.0, min(deadline, stamps[-1] + quiet) - now)
