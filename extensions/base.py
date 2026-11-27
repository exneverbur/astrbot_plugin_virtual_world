"""WorldExtension OOP base class & decorators (``@action``, ``@on_event``, ``@web_route``)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Sequence

from .schema import ActionSpec, DebugEventDef, OutputField, SettingField, WebRouteSpec

if TYPE_CHECKING:
    from .context import ActionContext, TurnContext
    from .sdk import HostSDK
    from .web_gateway import WebRequestContext


def action(
    id: str,
    name: str,
    *,
    description: str = "",
    cost_minutes: int = 5,
    locations: Sequence[str] = (),
    intimacy: float = 0.0,
    extra: dict[str, Any] | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Declare a world action owned by a ``WorldExtension`` method.

    Supports an optional ``@<method>.gate`` decorator for action-scoped gating::

        @action(id="kiss", name="亲吻", description="...", intimacy=0.8)
        def do_kiss(self, ctx: ActionContext) -> str:
            ctx.adjust(valence=0.05)
            return ""

        @do_kiss.gate
        def _gate_kiss(self, ctx: ActionContext) -> str:
            return "" if ctx.sdk.is_private(ctx.session_id) else "只能在私聊里做"
    """
    action_id = str(id).strip()
    if not action_id:
        raise ValueError("@action requires a non-empty id")

    payload: dict[str, Any] = {
        "id": action_id,
        "name": str(name or action_id),
        "description": str(description or ""),
        "cost_minutes": int(cost_minutes),
    }
    if locations:
        payload["locations"] = [str(loc) for loc in locations if str(loc)]
    if intimacy:
        payload["intimacy"] = float(intimacy)
    if extra:
        payload.update(extra)

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        spec = ActionSpec(
            id=action_id,
            name=payload["name"],
            description=payload["description"],
            definition=payload,
            handler_name=fn.__name__,
        )
        setattr(fn, "__solis_action__", spec)

        def attach_gate(gate_fn: Callable[..., str]) -> Callable[..., str]:
            spec.gate_fn = gate_fn
            return gate_fn

        setattr(fn, "gate", attach_gate)
        return fn

    return decorator


def on_event(topic: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Subscribe a ``WorldExtension`` method to an ``EventBus`` topic."""
    clean_topic = str(topic or "").strip()
    if not clean_topic:
        raise ValueError("@on_event requires a non-empty topic")

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        topics: list[str] = list(getattr(fn, "__solis_events__", ()))
        topics.append(clean_topic)
        setattr(fn, "__solis_events__", tuple(topics))
        return fn

    return decorator


def web_route(
    path: str,
    *,
    methods: Sequence[str] = ("GET",),
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Expose an authenticated Web endpoint under ``/{plugin}/ext/<ext_id>/<path>``."""
    norm_path = "/" + str(path or "").strip().lstrip("/")
    norm_methods = tuple(str(m).upper() for m in (methods or ("GET",)) if str(m).strip())

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        routes: list[WebRouteSpec] = list(getattr(fn, "__solis_routes__", ()))
        routes.append(
            WebRouteSpec(
                path=norm_path,
                methods=norm_methods or ("GET",),
                handler_name=fn.__name__,
            )
        )
        setattr(fn, "__solis_routes__", tuple(routes))
        return fn

    return decorator


class WorldExtension:
    """Clean-slate v2 base class for SOLIS companion extensions."""

    ext_id: str = ""
    title: str = ""
    version: str = "0.1.0"
    description: str = ""

    settings_schema: Sequence[SettingField | dict[str, Any]] = ()
    output_fields: Sequence[OutputField | dict[str, Any]] = ()
    debug_events: Sequence[DebugEventDef | dict[str, Any]] = ()
    extra_actions: Sequence[dict[str, Any]] = ()

    def __init__(self) -> None:
        self.sdk: HostSDK | None = None
        if not self.ext_id:
            raise ValueError(f"{type(self).__name__} must define a non-empty ext_id")

    # ---------------- Introspection of Decorated Members ----------------

    def collect_actions(self) -> dict[str, ActionSpec]:
        out: dict[str, ActionSpec] = {}
        for item in self.extra_actions or ():
            if isinstance(item, dict) and str(item.get("id") or "").strip():
                aid = str(item["id"]).strip()
                out[aid] = ActionSpec(
                    id=aid,
                    name=str(item.get("name") or aid),
                    description=str(item.get("description") or ""),
                    definition=dict(item),
                )
        for cls in reversed(type(self).__mro__):
            for attr_name, obj in cls.__dict__.items():
                spec: ActionSpec | None = getattr(obj, "__solis_action__", None)
                if spec is not None:
                    out[spec.id] = ActionSpec(
                        id=spec.id,
                        name=spec.name,
                        description=spec.description,
                        definition=dict(spec.definition),
                        handler_name=attr_name,
                        gate_fn=spec.gate_fn,
                    )
        return out

    def collect_event_handlers(self) -> list[tuple[str, Callable[..., Any]]]:
        pairs: list[tuple[str, Callable[..., Any]]] = []
        for cls in reversed(type(self).__mro__):
            for attr_name, obj in cls.__dict__.items():
                topics: tuple[str, ...] = getattr(obj, "__solis_events__", ())
                if topics:
                    bound = getattr(self, attr_name)
                    for t in topics:
                        pairs.append((t, bound))
        return pairs

    def collect_web_routes(self) -> list[tuple[WebRouteSpec, Callable[..., Any]]]:
        routes: list[tuple[WebRouteSpec, Callable[..., Any]]] = []
        for cls in reversed(type(self).__mro__):
            for attr_name, obj in cls.__dict__.items():
                specs: tuple[WebRouteSpec, ...] = getattr(obj, "__solis_routes__", ())
                if specs:
                    bound = getattr(self, attr_name)
                    for sp in specs:
                        routes.append((sp, bound))
        return routes

    # ---------------- Lifecycle & Turn Hooks (Override as needed) ----------------

    def on_attach(self, sdk: HostSDK) -> Any:
        """Called when bound (or re-bound after hot-reload) to the live SOLIS host."""
        self.sdk = sdk

    def on_detach(self) -> Any:
        """Called when the SOLIS host terminates or unregisters this extension."""
        self.sdk = None

    def prompt_block(self, ctx: TurnContext) -> str:
        """Return dynamic prompt block for this turn (empty string = omit)."""
        return ""

    def status_badge(self, ctx: TurnContext) -> str:
        """Return editor-only live status badge (never leaks into group nickname)."""
        return ""

    def panel_data(self, state: Any, sdk: HostSDK) -> dict[str, Any]:
        """Return read-only status dictionary displayed in the Extensions tab."""
        return {}

    def can_use_action(self, ctx: ActionContext) -> str:
        """Scoped gate called ONLY for actions owned by this extension (empty = allow)."""
        return ""

    def gate_global_action(self, ctx: ActionContext) -> str:
        """Optional global gate across ALL world actions (empty = allow)."""
        return ""

    def on_any_action(self, ctx: ActionContext) -> str:
        """Optional observer/annotator called when any world action starts."""
        return ""

    def hidden_actions(self, ctx: TurnContext) -> set[str]:
        """Additional action IDs to hide in this session/state."""
        return set()

    def on_tick(self, ctx: TurnContext, world: Any, now: float) -> str | list[str] | None:
        """Advance extension state once per world tick."""
        return None

    def on_output_fields(self, ctx: TurnContext, values: dict[str, Any]) -> str | None:
        """Receive parsed ``output_fields``; optionally return trailing reply paragraph."""
        return None

    def guard_reply(self, ctx: TurnContext, raw: str) -> bool:
        """Return True if raw LLM output is invalid/refused and should trigger a retry."""
        return False

    def transform_reply(self, ctx: TurnContext, raw: str) -> str | None:
        """Return ``None`` (keep), ``""`` (silence round), or replacement text."""
        return None

    def intercept_vital(
        self,
        kind: str,
        value: float,
        ctx: TurnContext,
        *,
        action: Any = None,
        meta: str = "",
    ) -> float | None:
        """Intercept vital impulses (``kind="tone_scale"`` or ``kind="desire_relief"``)."""
        return None

    def on_command_event(self, ctx: TurnContext, text: str) -> str | None:
        """Claim ``/vw event <text>``; return ``None`` to pass, or reply string."""
        return None

    async def handle_web_request(
        self, req: WebRequestContext, sdk: HostSDK
    ) -> dict[str, Any] | None:
        """Fallback handler for unmatched ``/ext/<ext_id>/*`` sub-routes."""
        return None
