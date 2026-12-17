"""Order background Agent dispatch after the originating chat's send attempt."""

from __future__ import annotations

import asyncio
import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

# A stuck platform send cannot hold durable work indefinitely. This wait is
# separate from the Agent execution budget, which begins at dispatch.
ACK_WAIT_SECONDS = 90


@dataclass
class _Origin:
    session_id: str
    released: asyncio.Event
    request: str
    attempts: set[str] = field(default_factory=set)
    admitted: bool = False
    attachments: object = None
    chat: bool = False
    marker: object = None


_origin: ContextVar[_Origin | None] = ContextVar(
    "agent_origin_reply", default=None,
)


@asynccontextmanager
async def agent_origin_reply(session_id: str, request: str = '', *, attachments=None, chat=False, marker=None) -> AsyncIterator[None]:
    released = asyncio.Event()
    origin = _Origin(session_id, released, request, attachments=attachments,
                     chat=bool(chat or request or attachments is not None), marker=marker)
    token = _origin.set(origin)
    try:
        yield
    finally:
        origin.marker = None  # Background jobs inherit the context, not the incoming event.
        released.set()
        _origin.reset(token)


def claim_history_attachment(session_id: str, artifact_id: str) -> bool:
    """One attempt per file in this turn, even for concurrent actions or an unknown receipt."""
    origin = _origin.get()
    if (not origin or origin.session_id != session_id or origin.released.is_set()
            or not artifact_id or artifact_id in origin.attempts):
        return False
    origin.attempts.add(artifact_id)
    return True


def claim_commission(session_id: str) -> bool:
    """One user utterance may admit one batch, including on hosts without message IDs."""
    origin = _origin.get()
    if not origin or origin.session_id != session_id or origin.released.is_set() or not origin.chat:
        return True
    if origin.admitted:
        return False
    origin.admitted = True
    return True


def origin_attachments(session, user):
    origin = _origin.get()
    if origin and origin.session_id == session and not origin.released.is_set():
        win = origin.attachments
        if win and win.session == session and win.user == str(user):
            return win
    return None


def mark_origin(session_id: str, stage: str) -> None:
    origin = _origin.get()
    if origin and origin.session_id == session_id and not origin.released.is_set() and callable(origin.marker):
        try:
            origin.marker(stage)
        except Exception:
            pass  # Telemetry must not change dispatch.


def is_chat_origin(session_id: str) -> bool:
    origin = _origin.get()
    return bool(origin and origin.chat and origin.session_id == session_id and not origin.released.is_set())


def origin_request(session_id: str) -> str:
    origin = _origin.get()
    if origin and origin.session_id == session_id and not origin.released.is_set():
        return origin.request
    return ''


def goal_key(goal: str) -> str:
    """Normalize formatting, not meaning: similar topics are not task identity."""
    return " ".join(unicodedata.normalize("NFC", goal).split())


def agent_dispatch_gate(session_id: str) -> asyncio.Event | None:
    origin = _origin.get()
    return origin.released if origin is not None and origin.session_id == session_id else None
