"""Formal HostSDK for SOLIS Extension System v2.

Provides each ``WorldExtension`` with a clean, capability-scoped interface to:
- Read extension settings & isolated KV storage (``ext:<ext_id>:<key>``),
- Query ``event_log`` incrementally via ``after_id`` forward cursor,
- Read sessions, nodes, personas, user profiles, and world state,
- Invoke host LLM slots & outbound media/card/text channels from background tasks or web routes.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if "." in (__package__ or ""):
    from ..core.host_log import logger
else:
    from core.host_log import logger  # type: ignore[no-redef]
from .schema import (
    EXTENSION_API_VERSION,
    EXTENSION_CAPABILITIES,
    MODEL_SLOTS,
    _keep_paragraphs,
)

if TYPE_CHECKING:
    from .manager import ExtensionManager


class HostSDK:
    """Scoped host service facade bound to a single ``ext_id``."""

    def __init__(self, manager: ExtensionManager, ext_id: str) -> None:
        self._manager = manager
        self.ext_id = str(ext_id)

    @property
    def api_version(self) -> int:
        return EXTENSION_API_VERSION

    def capabilities(self) -> dict[str, Any]:
        return {
            "api_version": EXTENSION_API_VERSION,
            "capabilities": list(EXTENSION_CAPABILITIES),
        }

    # ---------------- Settings & Isolated KV ----------------

    def settings(self) -> dict[str, Any]:
        return self._manager.settings(self.ext_id)

    def _kv_key(self, key: str) -> str:
        clean = str(key or "").strip()
        if not clean:
            raise ValueError("KV key must not be empty")
        return f"ext:{self.ext_id}:{clean}"

    async def kv_get(self, key: str, default: Any = None) -> Any:
        db = self._manager._db()
        if db is None:
            return default
        ns_key = self._kv_key(key)
        if hasattr(db, "call"):
            return await db.call("kv_get", ns_key, default)
        return db.kv_get(ns_key, default)

    async def kv_set(self, key: str, value: Any) -> None:
        db = self._manager._db()
        if db is None:
            return
        ns_key = self._kv_key(key)
        if hasattr(db, "call"):
            await db.call("kv_set", ns_key, value)
        else:
            db.kv_set(ns_key, value)

    async def kv_delete(self, key: str) -> None:
        db = self._manager._db()
        if db is None:
            return
        ns_key = self._kv_key(key)
        if hasattr(db, "call"):
            await db.call("kv_delete", ns_key)
        else:
            db.kv_delete(ns_key)

    # ---------------- Event Log Incremental Cursor ----------------

    async def query_events(
        self,
        *,
        session_id: str | None = None,
        event_type: str | None = None,
        after_id: int | None = None,
        before_id: int | None = None,
        keyword: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query ``event_log`` (pass ``after_id`` for chronological forward cursor)."""
        db = self._manager._db()
        if db is None:
            return []
        kwargs = {
            "session_id": session_id,
            "event_type": event_type,
            "after_id": after_id,
            "before_id": before_id,
            "keyword": keyword,
            "limit": max(1, min(500, int(limit))),
        }
        if hasattr(db, "call"):
            return await db.call("query_events", **kwargs)
        return db.query_events(**kwargs)

    # ---------------- World, Session, Persona & Profile Readers ----------------

    def sessions(self) -> list[dict[str, Any]]:
        return self._manager.sessions()

    def is_private(self, session_id: str) -> bool:
        return self._manager.is_private(session_id)

    def nodes(self) -> list[dict[str, str]]:
        return self._manager.nodes()

    def is_home_zone(self, node_id: str = "", *, state: Any = None) -> bool:
        return self._manager.is_home_zone(node_id=node_id, state=state)

    def home_node_ids(self) -> list[str]:
        return self._manager.home_node_ids()

    def node(self, state: Any) -> Any:
        return self._manager.node(state)

    def place_text(self, state: Any) -> str:
        return self._manager.place_text(state)

    def recent_user_image(self, state: Any, session_id: str = "") -> str:
        return self._manager.recent_user_image(state, session_id=session_id)

    def pronoun(self) -> str:
        return self._manager.pronoun()

    def person(self, state: Any, user_id: str) -> dict[str, Any]:
        return self._manager.person(state, user_id)

    async def persona_text(self, state: Any = None, session_id: str = "") -> str:
        return await self._manager.persona_text(state, session_id=session_id)

    async def get_state(self, session_id: str) -> Any:
        return await self._manager.state(session_id)

    async def update_state(self, session_id: str, mutate: Callable[[Any], Any]) -> Any:
        """Out-of-band state mutation (only call from background tasks / web routes!)."""
        return await self._manager.update_state(session_id, mutate)

    # ---------------- LLM & Outbound Channels ----------------

    def model_slots(self) -> dict[str, str]:
        return self._manager.model_slots()

    async def generate(
        self,
        session_id: str,
        *,
        system_prompt: str,
        prompt: str,
        temperature: float | None = None,
        slot: str = "helper",
    ) -> str:
        return await self._manager.generate(
            session_id,
            system_prompt=system_prompt,
            prompt=prompt,
            temperature=temperature,
            slot=slot if slot in MODEL_SLOTS else "",
        )

    async def say(self, session_id: str, text: str, *, state: Any = None) -> bool:
        return await self._manager.say(state, _keep_paragraphs(text), session_id=session_id)

    async def followup_say(
        self,
        session_id: str,
        *,
        hint: str,
        detail: str = "",
        image_path: str = "",
    ) -> bool:
        """Trigger SOLIS's native ``_llm_followup`` reply pipeline from a background task."""
        return await self._manager.followup_say(
            session_id,
            hint=hint,
            detail=detail,
            image_path=image_path,
        )

    async def log_event(
        self,
        session_id: str,
        kind: str,
        detail: dict[str, Any] | None = None,
        *,
        state: Any = None,
    ) -> None:
        """Write an extension event record into SOLIS ``event_log``."""
        live = state
        if live is None and session_id:
            live = await self.get_state(session_id)
        if live is None:
            return
        await self._manager.log(live, kind, detail)

    async def send_image(self, session_id: str, source: str) -> bool:
        return await self._manager.image(session_id, source)

    async def send_card(
        self,
        session_id: str,
        title: str,
        desc: str,
        url: str,
        cover: str = "",
    ) -> bool:
        return await self._manager.card(session_id, title, desc, url, cover=cover)

    async def trigger_photo(
        self,
        session_id: str,
        *,
        state: Any = None,
        intent: str = "",
        reason: str = "",
    ) -> str:
        return await self._manager.photo(
            state, session_id=session_id, intent=intent, reason=reason
        )

    def add_affinity(
        self,
        state: Any,
        user_id: str,
        delta: float,
        *,
        reason: str = "",
    ) -> float:
        return self._manager.add_affinity(
            state, user_id, delta, reason=reason, source=f"ext:{self.ext_id}"
        )

    def data_dir(self) -> Path | None:
        """Dedicated persistent folder under ``<vw_data_dir>/ext_data/<ext_id>/``."""
        base = self._manager.settings_path()
        if base is None:
            return None
        folder = base.parent / "ext_data" / self.ext_id
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("[vw-ext] 创建扩展目录失败 %s: %s", folder, exc)
            return None
        return folder
