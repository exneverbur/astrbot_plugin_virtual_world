"""Reactive EventBus for SOLIS Extension System v2.

Allows extensions to react to host domain events (``tool.completed``, ``action.started``,
``action.completed``, ``reply.sent``, ``sleep.changed``, ``tick.completed``) without
polling SQLite tables.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Callable

if "." in (__package__ or ""):
    from ..core.host_log import logger
else:
    from core.host_log import logger  # type: ignore[no-redef]


@dataclass(frozen=True)
class ExtensionEvent:
    """Immutable domain event emitted by the VirtualWorldEngine."""

    topic: str
    session_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


class EventBus:
    """Fail-soft async/sync event dispatcher scoped by extension ID."""

    def __init__(self) -> None:
        # topic -> list of (ext_id, callback)
        self._subscribers: dict[str, list[tuple[str, Callable[..., Any]]]] = {}

    def subscribe(self, ext_id: str, topic: str, handler: Callable[..., Any]) -> None:
        key = str(topic or "").strip()
        if not key or not callable(handler):
            return
        bucket = self._subscribers.setdefault(key, [])
        bucket.append((str(ext_id), handler))

    def unsubscribe_extension(self, ext_id: str) -> None:
        target = str(ext_id or "")
        for topic in list(self._subscribers):
            kept = [(eid, fn) for eid, fn in self._subscribers[topic] if eid != target]
            if kept:
                self._subscribers[topic] = kept
            else:
                self._subscribers.pop(topic, None)

    def topics(self) -> list[str]:
        return sorted(self._subscribers)

    async def publish(
        self,
        topic: str,
        *,
        session_id: str = "",
        payload: dict[str, Any] | None = None,
        sdk_lookup: Callable[[str], Any] | None = None,
    ) -> int:
        """Publish an event to matching subscribers (including wildcard ``*``)."""
        key = str(topic or "").strip()
        if not key:
            return 0
        listeners = [
            *self._subscribers.get(key, ()),
            *self._subscribers.get("*", ()),
        ]
        if not listeners:
            return 0
        event = ExtensionEvent(
            topic=key,
            session_id=str(session_id or ""),
            payload=dict(payload or {}),
        )
        delivered = 0
        for ext_id, handler in listeners:
            try:
                sdk = sdk_lookup(ext_id) if callable(sdk_lookup) else None
                try:
                    res = handler(event, sdk)
                except TypeError:
                    res = handler(event)
                if hasattr(res, "__await__"):
                    await res
                delivered += 1
            except Exception as exc:
                logger.warning(
                    "[vw-ext] 扩展「%s」处理事件 %s 出错：%s", ext_id, key, exc
                )
        return delivered
