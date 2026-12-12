"""Order background Agent dispatch after the originating chat's send attempt."""

from __future__ import annotations

import asyncio
import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar

# A stuck platform send cannot hold durable work indefinitely. This wait is
# separate from the Agent execution budget, which begins at dispatch.
ACK_WAIT_SECONDS = 90
_origin: ContextVar[tuple[str, asyncio.Event] | None] = ContextVar(
    "agent_origin_reply", default=None,
)


@asynccontextmanager
async def agent_origin_reply(session_id: str) -> AsyncIterator[None]:
    released = asyncio.Event()
    token = _origin.set((session_id, released))
    try:
        yield
    finally:
        released.set()
        _origin.reset(token)


def goal_key(goal: str) -> str:
    """Normalize formatting, not meaning: similar topics are not task identity."""
    return " ".join(unicodedata.normalize("NFC", goal).split())


def agent_dispatch_gate(session_id: str) -> asyncio.Event | None:
    origin = _origin.get()
    return origin[1] if origin is not None and origin[0] == session_id else None
