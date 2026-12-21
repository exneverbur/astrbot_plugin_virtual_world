"""Lock-safe TurnContext & ActionContext for SOLIS Extension System v2.

Eliminates v1's re-entrant ``session_state`` lock deadlocks by staging state mutations
directly on the already-locked ``WorldState`` and queuing outbound messages / async DB
logs into a ``StagedEffects`` buffer flushed by ``ExtensionManager`` at safe boundaries.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .schema import ADJUSTABLE, MEMORY_KINDS, _keep_paragraphs

if TYPE_CHECKING:
    from .sdk import HostSDK


@dataclass
class StagedMemory:
    text: str
    kind: str = "scene"
    weight: float = 0.4
    emotion: str = ""
    node_id: str = ""


@dataclass
class StagedEventLog:
    kind: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class StagedFollowup:
    detail: str
    hint: str = ""


@dataclass
class StagedOutbound:
    kind: str  # "say" | "image" | "card"
    session_id: str
    text: str = ""
    source: str = ""
    title: str = ""
    desc: str = ""
    url: str = ""
    cover: str = ""


@dataclass
class StagedEffects:
    """Side-effects accumulated during an extension hook invocation."""

    memories: list[StagedMemory] = field(default_factory=list)
    events: list[StagedEventLog] = field(default_factory=list)
    outbox: list[StagedOutbound] = field(default_factory=list)
    sleep_delays: list[tuple[float | int | None, str]] = field(default_factory=list)
    sleep_relief: float = 0.0
    self_notes: list[str] = field(default_factory=list)
    followups: list[StagedFollowup] = field(default_factory=list)


class TurnContext:
    """Execution context passed into turn/tick hooks (never re-acquires session_state lock)."""

    def __init__(
        self,
        *,
        ext_id: str,
        state: Any,
        session_id: str,
        sdk: HostSDK,
        effects: StagedEffects | None = None,
    ) -> None:
        self.ext_id = str(ext_id)
        self.state = state
        self.session_id = str(session_id or getattr(state, "session_id", "") or "")
        self.sdk = sdk
        self._effects = effects if effects is not None else StagedEffects()

    @property
    def bucket(self) -> dict[str, Any]:
        """Extension-private state dictionary inside ``state.ext_data[ext_id]``."""
        if self.state is None:
            return {}
        store = getattr(self.state, "ext_data", None)
        if not isinstance(store, dict):
            store = {}
            try:
                self.state.ext_data = store
            except Exception:
                return {}
        slot = store.get(self.ext_id)
        if not isinstance(slot, dict):
            slot = {}
            store[self.ext_id] = slot
        return slot

    @property
    def settings(self) -> dict[str, Any]:
        return self.sdk.settings()

    @property
    def effects(self) -> StagedEffects:
        return self._effects

    def adjust(self, **deltas: float) -> dict[str, float]:
        """Mutate clamped [0, 1] world vitals directly on ``self.state``."""
        applied: dict[str, float] = {}
        if self.state is None:
            return applied
        for key, delta in deltas.items():
            if key not in ADJUSTABLE:
                continue
            try:
                step = float(delta)
            except (TypeError, ValueError):
                continue
            if step != step:
                continue
            before = float(getattr(self.state, key, 0.0) or 0.0)
            after = max(0.0, min(1.0, before + step))
            try:
                setattr(self.state, key, after)
            except Exception:
                continue
            applied[key] = round(after - before, 4)
        return applied

    def remember(
        self,
        text: str,
        *,
        kind: str = "scene",
        weight: float = 0.4,
        emotion: str = "",
        node_id: str = "",
    ) -> None:
        body = " ".join(str(text or "").split())
        if not body:
            return
        mem_kind = kind if kind in MEMORY_KINDS else "scene"
        self._effects.memories.append(
            StagedMemory(
                text=body[:220],
                kind=mem_kind,
                weight=max(0.0, min(1.0, float(weight))),
                emotion=str(emotion or ""),
                node_id=str(node_id or ""),
            )
        )

    def log_event(self, kind: str, detail: dict[str, Any] | None = None) -> None:
        ev_kind = str(kind or "").strip()
        if not ev_kind:
            return
        self._effects.events.append(StagedEventLog(kind=ev_kind, detail=dict(detail or {})))

    def delay_sleep(self, minutes: float | int | None = None, *, reason: str = "") -> None:
        self._effects.sleep_delays.append((minutes, str(reason or self.ext_id)))

    def relieve_sleep_pressure(self, amount: float = 0.2) -> None:
        try:
            val = max(0.0, float(amount))
        except (TypeError, ValueError):
            val = 0.0
        self._effects.sleep_relief += val

    def note_self(self, text: str) -> None:
        body = " ".join(str(text or "").split())
        if body:
            self._effects.self_notes.append(body)

    def followup(self, detail: str, *, hint: str = "") -> None:
        """Stage a bounded same-turn LLM continuation with private inspection results."""
        body = str(detail or "").strip()
        if body:
            self._effects.followups.append(
                StagedFollowup(detail=body[:2400], hint=str(hint or "").strip()[:400])
            )

    def queue_say(self, text: str, *, session_id: str = "") -> None:
        """Stage an outbound message to be sent safely after the state lock releases."""
        body = _keep_paragraphs(text)
        target = str(session_id or self.session_id)
        if body and target:
            self._effects.outbox.append(
                StagedOutbound(kind="say", session_id=target, text=body)
            )

    def queue_image(self, source: str, *, session_id: str = "") -> None:
        ref = str(source or "").strip()
        target = str(session_id or self.session_id)
        if ref and target:
            self._effects.outbox.append(
                StagedOutbound(kind="image", session_id=target, source=ref)
            )

    def queue_card(
        self,
        title: str,
        desc: str,
        url: str,
        *,
        cover: str = "",
        session_id: str = "",
    ) -> None:
        target = str(session_id or self.session_id)
        if target and (title or desc or url):
            self._effects.outbox.append(
                StagedOutbound(
                    kind="card",
                    session_id=target,
                    title=str(title or ""),
                    desc=str(desc or ""),
                    url=str(url or ""),
                    cover=str(cover or ""),
                )
            )


class ActionContext(TurnContext):
    """Execution context passed into ``@action`` gate & execute methods."""

    def __init__(
        self,
        *,
        ext_id: str,
        state: Any,
        session_id: str,
        sdk: HostSDK,
        action: Any,
        params: dict[str, Any] | None = None,
        effects: StagedEffects | None = None,
    ) -> None:
        super().__init__(
            ext_id=ext_id,
            state=state,
            session_id=session_id,
            sdk=sdk,
            effects=effects,
        )
        self.action = action
        self.params = dict(params or {})

    @property
    def action_id(self) -> str:
        return str(getattr(self.action, "id", "") or "")
