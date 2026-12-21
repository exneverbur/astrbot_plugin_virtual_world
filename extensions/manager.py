"""ExtensionManager v2 — Host orchestrator for SOLIS ``WorldExtension`` plugins."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Callable

if "." in (__package__ or ""):
    from ..core.host_log import logger
else:
    from core.host_log import logger  # type: ignore[no-redef]
from .base import WorldExtension
from .bus import get_solis_ext_bus
from .context import ActionContext, StagedEffects, StagedOutbound, TurnContext
from .events import EventBus
from .schema import (
    ADJUSTABLE,
    EXTENSION_API_VERSION,
    EXTENSION_CAPABILITIES,
    MAX_JSON_FIELDS,
    MEMORY_KINDS,
    MODEL_SLOTS,
    SETTINGS_FILE,
    ActionSpec,
    DebugEventDef,
    OutputField,
    SettingField,
    _keep_paragraphs,
    normalize_output_field,
)
from .sdk import HostSDK
from .web_gateway import ExtensionWebGateway


@dataclass
class _RegistrySpecView:
    """Read-only view adapter consumed by ``core.action_registry.extension_action_pairs``."""

    name: str
    title: str
    version: str
    actions: list[dict[str, Any]]


class ExtensionManager:
    """Clean-slate v2 host orchestrator managing ``WorldExtension`` lifecycle & hooks."""

    def __init__(self, plugin: Any = None) -> None:
        self.plugin = plugin
        self._extensions: dict[str, WorldExtension] = {}
        self._sdks: dict[str, HostSDK] = {}
        self._action_owners: dict[str, tuple[str, ActionSpec]] = {}
        self._settings: dict[str, dict[str, Any]] | None = None
        self.events = EventBus()
        self.web_gateway = ExtensionWebGateway()
        self._post_turn_outbox: dict[str, list[StagedOutbound]] = {}
        self._pending_followups: list[tuple[str, str]] = []

    # ---------------- Bus Binding & Registration ----------------

    def bind_bus(self) -> None:
        """Bind this manager to ``sys.modules['solis_ext']`` and attach waiting extensions."""
        get_solis_ext_bus().bind_host(self)

    def unbind_bus(self) -> None:
        """Detach from ``sys.modules['solis_ext']`` on plugin termination."""
        get_solis_ext_bus().unbind_host(self)

    def _detach_all(self) -> None:
        for ext_id, ext in list(self._extensions.items()):
            self.events.unsubscribe_extension(ext_id)
            try:
                res = ext.on_detach()
                if hasattr(res, "__await__"):
                    self._schedule_coro(res)
            except Exception as exc:
                logger.warning("[vw-ext] 扩展「%s」on_detach 异常：%s", ext_id, exc)
        self._extensions.clear()
        self._sdks.clear()
        self._action_owners.clear()

    @staticmethod
    def _schedule_coro(coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(coro)
        except RuntimeError:
            try:
                coro.close()
            except Exception:
                pass

    @staticmethod
    def _is_world_extension(ext: Any) -> bool:
        """Accept both live ``WorldExtension`` instances and hot-reloaded instances."""
        if isinstance(ext, WorldExtension):
            return True
        return (
            ext is not None
            and isinstance(getattr(ext, "ext_id", None), str)
            and callable(getattr(ext, "on_attach", None))
            and callable(getattr(ext, "on_detach", None))
            and callable(getattr(ext, "collect_actions", None))
            and callable(getattr(ext, "collect_event_handlers", None))
        )

    def register(self, ext: WorldExtension, *, sync_bus: bool = False) -> WorldExtension:
        if not self._is_world_extension(ext):
            raise TypeError(
                f"ExtensionManager v2 requires a WorldExtension instance, got {type(ext).__name__}"
            )
        ext_id = str(ext.ext_id or "").strip()
        if not ext_id:
            raise ValueError("WorldExtension.ext_id must not be empty")

        if ext_id in self._extensions:
            self.unregister(ext_id, notify_bus=False)

        sdk = HostSDK(self, ext_id)
        self._extensions[ext_id] = ext
        self._sdks[ext_id] = sdk

        for act_id, act_spec in ext.collect_actions().items():
            self._action_owners.setdefault(act_id, (ext_id, act_spec))

        for topic, handler in ext.collect_event_handlers():
            self.events.subscribe(ext_id, topic, handler)

        try:
            res = ext.on_attach(sdk)
            if hasattr(res, "__await__"):
                self._schedule_coro(res)
        except Exception as exc:
            logger.warning("[vw-ext] 扩展「%s」on_attach 异常：%s", ext_id, exc)

        if sync_bus:
            bus = get_solis_ext_bus()
            bus._extensions[ext_id] = ext

        engine = self._engine()
        if engine is not None and hasattr(engine, "reload_config"):
            try:
                engine.reload_config()
            except Exception:
                pass
        return ext

    def unregister(self, ext_id: str, *, notify_bus: bool = False) -> None:
        key = str(ext_id or "").strip()
        ext = self._extensions.pop(key, None)
        self._sdks.pop(key, None)
        self.events.unsubscribe_extension(key)
        if ext is not None:
            try:
                res = ext.on_detach()
                if hasattr(res, "__await__"):
                    self._schedule_coro(res)
            except Exception as exc:
                logger.warning("[vw-ext] 扩展「%s」on_detach 异常：%s", key, exc)
        # Rebuild action owner index cleanly in registration order
        self._action_owners.clear()
        for eid, item in self._extensions.items():
            for aid, aspec in item.collect_actions().items():
                self._action_owners.setdefault(aid, (eid, aspec))
        if notify_bus:
            get_solis_ext_bus()._extensions.pop(key, None)
        engine = self._engine()
        if engine is not None and hasattr(engine, "reload_config"):
            try:
                engine.reload_config()
            except Exception:
                pass

    @property
    def specs(self) -> dict[str, _RegistrySpecView]:
        """Read-only view compatible with ``core.action_registry`` inspection."""
        return {
            eid: _RegistrySpecView(
                name=eid,
                title=ext.title or eid,
                version=ext.version,
                actions=[dict(a.definition) for a in ext.collect_actions().values()],
            )
            for eid, ext in self._extensions.items()
        }

    def get(self, ext_id: str) -> WorldExtension | None:
        return self._extensions.get(str(ext_id or "").strip())

    def sdk_for(self, ext_id: str) -> HostSDK | None:
        return self._sdks.get(str(ext_id or "").strip())

    def names(self) -> list[str]:
        return list(self._extensions)

    def installed(self) -> bool:
        return bool(self._extensions)

    def _engine(self) -> Any:
        return getattr(self.plugin, "engine", None)

    def _db(self) -> Any:
        db = getattr(self.plugin, "db", None)
        if db is not None:
            return db
        return getattr(self._engine(), "db", None)

    # ---------------- Declarative Settings ----------------

    @staticmethod
    def _setting_dicts(ext: WorldExtension) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in ext.settings_schema or ():
            if isinstance(item, SettingField):
                out.append(item.to_dict())
            elif callable(getattr(item, "to_dict", None)) and str(getattr(item, "key", "") or ""):
                out.append(item.to_dict())
            elif isinstance(item, dict) and str(item.get("key") or ""):
                out.append(dict(item))
        return out

    def settings_path(self) -> Path | None:
        store = getattr(self.plugin, "store", None)
        data_dir = getattr(store, "data_dir", None)
        if data_dir is None:
            return None
        return Path(data_dir) / SETTINGS_FILE

    def _load_settings(self) -> dict[str, dict[str, Any]]:
        if self._settings is not None:
            return self._settings
        data: dict[str, dict[str, Any]] = {}
        path = self.settings_path()
        if path is not None and path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                raw = {}
            if isinstance(raw, dict):
                data = {
                    str(k): dict(v)
                    for k, v in raw.items()
                    if isinstance(v, dict)
                }
        self._settings = data
        return data

    def settings(self, name: str) -> dict[str, Any]:
        key = str(name or "")
        saved = dict(self._load_settings().get(key) or {})
        ext = self._extensions.get(key)
        if ext is None:
            return saved
        for item in self._setting_dicts(ext):
            skey = str(item.get("key") or "")
            if skey and skey not in saved:
                saved[skey] = item.get("default")
        return saved

    def save_settings(
        self,
        payload: dict[str, Any],
        *,
        errors: list[str] | None = None,
    ) -> dict[str, Any]:
        data = self._load_settings()
        for name, values in dict(payload or {}).items():
            ext = self._extensions.get(str(name))
            if ext is None or not isinstance(values, dict):
                continue
            allowed = {str(item.get("key") or "") for item in self._setting_dicts(ext)}
            picked = {k: v for k, v in values.items() if k in allowed}
            data[str(name)] = {**(data.get(str(name)) or {}), **picked}
        self._settings = data
        path = self.settings_path()
        if path is None:
            if errors is not None:
                errors.append("找不到数据目录，设置只在内存里生效")
            return data
        try:
            path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as exc:
            if errors is not None:
                errors.append(f"设置没写进磁盘：{type(exc).__name__}: {exc}")
        return data

    # ---------------- Staged Side-Effect Application ----------------

    def _make_turn_ctx(self, ext_id: str, state: Any, session_id: str = "") -> TurnContext:
        sid = str(session_id or getattr(state, "session_id", "") or "")
        sdk = self._sdks.get(ext_id) or HostSDK(self, ext_id)
        return TurnContext(ext_id=ext_id, state=state, session_id=sid, sdk=sdk)

    def _apply_sync_effects(self, ctx: TurnContext) -> None:
        effects: StagedEffects = ctx.effects
        engine = self._engine()
        state = ctx.state
        if state is not None:
            for body in effects.self_notes:
                self.note_self(state, body, ctx.session_id)
            if engine is not None:
                for minutes, reason in effects.sleep_delays:
                    if hasattr(engine, "delay_sleep"):
                        try:
                            engine.delay_sleep(
                                state, minutes=minutes, reason=reason, by=ctx.ext_id
                            )
                        except Exception:
                            pass
                if effects.sleep_relief > 0 and hasattr(engine, "relieve_sleep_pressure"):
                    try:
                        engine.relieve_sleep_pressure(
                            state, effects.sleep_relief, reason=f"ext:{ctx.ext_id}"
                        )
                    except Exception:
                        pass
            for mem in effects.memories:
                self.remember(
                    state,
                    mem.text,
                    kind=mem.kind,
                    weight=mem.weight,
                    emotion=mem.emotion,
                    node_id=mem.node_id,
                )
        if effects.outbox:
            for item in effects.outbox:
                self._post_turn_outbox.setdefault(item.session_id, []).append(item)
            effects.outbox.clear()

    async def _apply_all_effects(self, ctx: TurnContext) -> None:
        self._apply_sync_effects(ctx)
        if ctx.state is not None and ctx.effects.events:
            pending = list(ctx.effects.events)
            ctx.effects.events.clear()
            for ev in pending:
                await self.log(ctx.state, ev.kind, ev.detail)

    async def flush_post_turn(self, session_id: str = "") -> int:
        """Flush outbound messages staged during locked hooks AFTER state lock releases."""
        if session_id:
            items = self._post_turn_outbox.pop(str(session_id), [])
        else:
            items = [
                entry
                for batch in self._post_turn_outbox.values()
                for entry in batch
            ]
            self._post_turn_outbox.clear()
        sent = 0
        for item in items:
            ok = False
            if item.kind == "say":
                ok = await self.say(None, item.text, session_id=item.session_id)
            elif item.kind == "image":
                ok = await self.image(item.session_id, item.source)
            elif item.kind == "card":
                ok = await self.card(
                    item.session_id,
                    item.title,
                    item.desc,
                    item.url,
                    cover=item.cover,
                )
            if ok:
                sent += 1
        return sent

    # ---------------- Actions, Gates, Prompts & Panels ----------------

    def actions(self) -> list[dict[str, Any]]:
        picked: list[dict[str, Any]] = []
        for ext in self._extensions.values():
            for spec in ext.collect_actions().values():
                picked.append(dict(spec.definition))
        return picked

    def action_groups(self) -> list[dict[str, Any]]:
        groups: list[dict[str, Any]] = []
        for eid, ext in self._extensions.items():
            ids = list(ext.collect_actions().keys())
            if ids:
                groups.append(
                    {"name": eid, "title": ext.title or eid, "ids": ids}
                )
        return groups

    def owned_actions(self) -> set[str]:
        return set(self._action_owners.keys())

    def prompt_text(self, state: Any, session_id: str = "") -> str:
        blocks: list[str] = []
        for eid, ext in self._extensions.items():
            ctx = self._make_turn_ctx(eid, state, session_id)
            try:
                text = str(ext.prompt_block(ctx) or "").strip()
            except Exception:
                continue
            self._apply_sync_effects(ctx)
            if text:
                blocks.append(text)
        return "\n\n".join(blocks)

    def gate_reason(self, definition: Any, state: Any, session_id: str = "") -> str:
        act_id = str(getattr(definition, "id", "") or "")
        sid = str(session_id or getattr(state, "session_id", "") or "")

        # 1. Scoped gate on the owning extension (fast, isolated, no cross-action leakage)
        owner_entry = self._action_owners.get(act_id)
        if owner_entry is not None:
            owner_id, act_spec = owner_entry
            ext = self._extensions.get(owner_id)
            if ext is not None:
                sdk = self._sdks.get(owner_id) or HostSDK(self, owner_id)
                act_ctx = ActionContext(
                    ext_id=owner_id,
                    state=state,
                    session_id=sid,
                    sdk=sdk,
                    action=definition,
                )
                if act_spec.gate_fn is not None:
                    try:
                        reason = str(act_spec.gate_fn(ext, act_ctx) or "").strip()
                    except Exception:
                        reason = ""
                    if reason:
                        return reason
                try:
                    reason = str(ext.can_use_action(act_ctx) or "").strip()
                except Exception:
                    reason = ""
                if reason:
                    return reason

        # 2. Optional global gate across extensions (e.g., global scene override)
        for eid, ext in self._extensions.items():
            sdk = self._sdks.get(eid) or HostSDK(self, eid)
            act_ctx = ActionContext(
                ext_id=eid,
                state=state,
                session_id=sid,
                sdk=sdk,
                action=definition,
            )
            try:
                reason = str(ext.gate_global_action(act_ctx) or "").strip()
            except Exception:
                continue
            if reason:
                return reason
        return ""

    def action_note(
        self,
        definition: Any,
        state: Any,
        session_id: str = "",
        params: dict[str, Any] | None = None,
    ) -> str:
        act_id = str(getattr(definition, "id", "") or "")
        sid = str(session_id or getattr(state, "session_id", "") or "")
        owner_entry = self._action_owners.get(act_id)
        if owner_entry is not None:
            owner_id, act_spec = owner_entry
            ext = self._extensions.get(owner_id)
            if ext is not None and act_spec.handler_name:
                handler = getattr(ext, act_spec.handler_name, None)
                if callable(handler):
                    sdk = self._sdks.get(owner_id) or HostSDK(self, owner_id)
                    ctx = ActionContext(
                        ext_id=owner_id,
                        state=state,
                        session_id=sid,
                        sdk=sdk,
                        action=definition,
                        params=params,
                    )
                    try:
                        res = handler(ctx)
                        if hasattr(res, "__await__"):
                            self._schedule_coro(res)
                            res = ""
                    except Exception as exc:
                        logger.warning("[vw-ext] 扩展动作 %s 执行异常：%s", act_id, exc)
                        res = ""
                    else:
                        self._apply_sync_effects(ctx)
                        if ctx.effects.followups:
                            for fu in list(ctx.effects.followups):
                                self._pending_followups.append((fu.detail, fu.hint))
                            ctx.effects.followups.clear()
                        if ctx.state is not None and ctx.effects.events:
                            for ev in list(ctx.effects.events):
                                self._schedule_coro(self.log(ctx.state, ev.kind, ev.detail))
                            ctx.effects.events.clear()
                    if str(res or "").strip():
                        return str(res).strip()

        for eid, ext in self._extensions.items():
            sdk = self._sdks.get(eid) or HostSDK(self, eid)
            ctx = ActionContext(
                ext_id=eid,
                state=state,
                session_id=sid,
                sdk=sdk,
                action=definition,
                params=params,
            )
            try:
                note = str(ext.on_any_action(ctx) or "").strip()
            except Exception:
                continue
            self._apply_sync_effects(ctx)
            if note:
                return note
        return ""

    def take_followups(self) -> list[tuple[str, str]]:
        """Pop staged extension follow-up continuations produced by the last action."""
        items = list(self._pending_followups)
        self._pending_followups.clear()
        return items

    def hidden_actions(self, state: Any, session_id: str = "") -> set[str]:
        picked: set[str] = set()
        for eid, ext in self._extensions.items():
            ctx = self._make_turn_ctx(eid, state, session_id)
            try:
                vals = ext.hidden_actions(ctx) or set()
            except Exception:
                continue
            picked.update(str(v) for v in vals if str(v))
        return picked

    async def on_tick(self, state: Any, world: Any, now: float) -> list[str]:
        notes: list[str] = []
        sid = str(getattr(state, "session_id", "") or "")
        for eid, ext in self._extensions.items():
            ctx = self._make_turn_ctx(eid, state, sid)
            try:
                res = ext.on_tick(ctx, world, now)
                if hasattr(res, "__await__"):
                    res = await res
            except Exception as exc:
                notes.append(f"扩展「{eid}」这一拍出错：{exc}")
                continue
            await self._apply_all_effects(ctx)
            if isinstance(res, str) and res.strip():
                notes.append(res.strip())
            elif isinstance(res, list):
                notes.extend(str(item) for item in res if str(item).strip())
        return notes

    def bucket(self, state: Any, name: str) -> dict[str, Any]:
        store = getattr(state, "ext_data", None)
        if not isinstance(store, dict):
            store = {}
            try:
                state.ext_data = store
            except Exception:
                return {}
        slot = store.get(str(name))
        if not isinstance(slot, dict):
            slot = {}
            store[str(name)] = slot
        return slot

    def panel(self, state: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for eid, ext in self._extensions.items():
            sdk = self._sdks.get(eid) or HostSDK(self, eid)
            try:
                data = ext.panel_data(state, sdk)
                out[eid] = dict(data) if isinstance(data, dict) else {}
            except Exception:
                out[eid] = {}
        return out

    def status_text(self, state: Any, session_id: str = "") -> str:
        for eid, ext in self._extensions.items():
            ctx = self._make_turn_ctx(eid, state, session_id)
            try:
                text = str(ext.status_badge(ctx) or "").strip()
            except Exception:
                continue
            if text:
                return text
        return ""

    # ---------------- Debug Events ----------------

    @staticmethod
    def _debug_defs(ext: WorldExtension) -> list[DebugEventDef]:
        defs: list[DebugEventDef] = []
        for item in ext.debug_events or ():
            if isinstance(item, DebugEventDef) and item.type:
                defs.append(item)
            elif not isinstance(item, dict) and str(getattr(item, "type", "") or "").strip():
                t = str(getattr(item, "type", "")).strip()
                render_fn = getattr(item, "render", None)
                defs.append(
                    DebugEventDef(
                        type=t,
                        label=str(getattr(item, "label", "") or t),
                        icon=str(getattr(item, "icon", "") or "•"),
                        hint=str(getattr(item, "hint", "") or ""),
                        render=render_fn if callable(render_fn) else None,
                    )
                )
            elif isinstance(item, dict) and str(item.get("type") or "").strip():
                defs.append(
                    DebugEventDef(
                        type=str(item["type"]).strip(),
                        label=str(item.get("label") or item["type"]),
                        icon=str(item.get("icon") or "•"),
                        hint=str(item.get("hint") or ""),
                        render=item.get("render") if callable(item.get("render")) else None,
                    )
                )
        return defs

    def debug_events(self) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        seen: set[str] = set()
        for eid, ext in self._extensions.items():
            title = ext.title or eid
            for d in self._debug_defs(ext):
                if d.type in seen:
                    continue
                seen.add(d.type)
                rows.append(d.to_meta(title))
        return rows

    def debug_event_types(self) -> set[str]:
        return {row["type"] for row in self.debug_events()}

    def debug_event_text(self, kind: str, detail: Any) -> str:
        key = str(kind or "").strip()
        if not key:
            return ""
        for ext in self._extensions.values():
            for d in self._debug_defs(ext):
                if d.type != key or d.render is None:
                    continue
                try:
                    text = str(d.render(dict(detail or {})) or "").strip()
                except Exception:
                    return ""
                if text:
                    return text
        return ""

    # ---------------- Generic OutputFields, Reply Guards & Vital Interceptors ----------------

    @staticmethod
    def _declared_fields(ext: WorldExtension) -> list[OutputField]:
        picked: list[OutputField] = []
        for raw in ext.output_fields or ():
            f = normalize_output_field(raw)
            if f is not None:
                picked.append(f)
        return picked

    def json_fields(self) -> list[OutputField]:
        picked: dict[str, OutputField] = {}
        for ext in self._extensions.values():
            for f in self._declared_fields(ext):
                picked.setdefault(f.name, f)
                if len(picked) >= MAX_JSON_FIELDS:
                    return list(picked.values())
        return list(picked.values())

    async def extra(
        self,
        state: Any,
        values: dict[str, Any],
        *,
        session_id: str = "",
    ) -> tuple[bool, str]:
        """Dispatch parsed ``output_fields`` to extensions; returns ``(handled, trailing_text)``."""
        picked = {
            str(k): v
            for k, v in dict(values or {}).items()
            if str(k) and v not in (None, "", [], {})
        }
        if not picked:
            return False, ""
        handled = False
        trailing = ""
        for eid, ext in self._extensions.items():
            fields = self._declared_fields(ext)
            if not fields:
                continue
            f_map = {f.name: f for f in fields}
            mine = {k: v for k, v in picked.items() if k in f_map}
            if not mine:
                continue
            ctx = self._make_turn_ctx(eid, state, session_id)
            for fname in mine:
                relief = f_map[fname].relieve_sleep
                if relief > 0:
                    ctx.relieve_sleep_pressure(relief)
            try:
                res = ext.on_output_fields(ctx, mine)
                if hasattr(res, "__await__"):
                    res = await res
                handled = True
                if not trailing and res:
                    trailing = _keep_paragraphs(res)
            except Exception as exc:
                logger.warning("[vw-ext] 扩展「%s」on_output_fields 异常：%s", eid, exc)
                continue
            await self._apply_all_effects(ctx)
        return handled, trailing

    async def reply_extra(
        self, state: Any, values: dict[str, Any], *, session_id: str = ""
    ) -> str:
        """Compatibility helper when caller queries trailing text separately."""
        return ""

    def tone_scale(self, state: Any, tone: str, session_id: str = "") -> float:
        for eid, ext in self._extensions.items():
            ctx = self._make_turn_ctx(eid, state, session_id)
            try:
                res = ext.intercept_vital("tone_scale", 1.0, ctx, meta=str(tone or ""))
            except Exception:
                continue
            if res is None:
                continue
            try:
                return max(0.0, min(1.5, float(res)))
            except (TypeError, ValueError):
                continue
        return 1.0

    def contact_relief_scale(
        self, definition: Any, state: Any, session_id: str = ""
    ) -> float:
        scale = 1.0
        for eid, ext in self._extensions.items():
            ctx = self._make_turn_ctx(eid, state, session_id)
            try:
                res = ext.intercept_vital(
                    "desire_relief", 1.0, ctx, action=definition
                )
            except Exception:
                continue
            if res is None:
                continue
            try:
                num = 1.0 if res is True else (0.0 if res is False else float(res))
            except (TypeError, ValueError):
                continue
            scale = min(scale, max(0.0, min(1.0, num)))
        return scale

    def reply_is_bad(self, state: Any, raw: str, session_id: str = "") -> bool:
        text = str(raw or "")
        for eid, ext in self._extensions.items():
            ctx = self._make_turn_ctx(eid, state, session_id)
            try:
                if ext.guard_reply(ctx, text):
                    return True
            except Exception:
                continue
        return False

    async def reply_replace(
        self, state: Any, raw: str, *, session_id: str = ""
    ) -> str | None:
        text = str(raw or "")
        for eid, ext in self._extensions.items():
            ctx = self._make_turn_ctx(eid, state, session_id)
            try:
                res = ext.transform_reply(ctx, text)
                if hasattr(res, "__await__"):
                    res = await res
            except Exception:
                continue
            await self._apply_all_effects(ctx)
            if res is None:
                continue
            return str(res)
        return None

    async def command_event(self, session_id: str, text: str) -> str | None:
        seed = " ".join(str(text or "").split())
        engine = self._engine()
        state = None
        if engine is not None and str(session_id or ""):
            try:
                state = await engine.load_state(str(session_id), cold_start=False)
            except Exception:
                state = None
        for eid, ext in self._extensions.items():
            ctx = self._make_turn_ctx(eid, state, session_id)
            try:
                res = ext.on_command_event(ctx, seed)
                if hasattr(res, "__await__"):
                    res = await res
            except Exception:
                continue
            await self._apply_all_effects(ctx)
            if res is not None:
                await self.flush_post_turn(str(session_id or ""))
                return str(res)
        return None

    # ---------------- EventBus Emission & Web Gateway ----------------

    async def emit_event(
        self,
        topic: str,
        *,
        session_id: str = "",
        payload: dict[str, Any] | None = None,
    ) -> int:
        return await self.events.publish(
            topic,
            session_id=session_id,
            payload=payload,
            sdk_lookup=self.sdk_for,
        )

    async def dispatch_web(
        self,
        ext_id: str,
        subpath: str = "",
        *,
        method: str = "GET",
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        key = str(ext_id or "").strip()
        return await self.web_gateway.dispatch(
            self.get(key),
            self.sdk_for(key),
            ext_id=key,
            subpath=subpath,
            method=method,
            query=query,
            body=body,
        )

    # ---------------- Host Primitives Backing HostSDK ----------------

    async def delay_sleep(
        self,
        state: Any = None,
        minutes: int | float | None = None,
        reason: str = "",
        *,
        session_id: str = "",
        by: str = "",
    ) -> int:
        engine = self._engine()
        if engine is None or not hasattr(engine, "delay_sleep"):
            return 0
        if state is not None:
            return int(engine.delay_sleep(state, minutes=minutes, reason=reason, by=by))
        sid = str(session_id or "")
        if not sid:
            return 0
        async with engine.session_state(sid) as live:
            return int(engine.delay_sleep(live, minutes=minutes, reason=reason, by=by))

    async def photo(
        self,
        state: Any = None,
        *,
        session_id: str = "",
        intent: str = "",
        reason: str = "",
    ) -> str:
        engine = self._engine()
        if engine is None or not hasattr(engine, "photo_now"):
            return ""
        if state is not None:
            return str(await engine.photo_now(state, intent=intent, reason=reason) or "")
        sid = str(session_id or "")
        if not sid:
            return ""
        async with engine.session_state(sid) as live:
            return str(await engine.photo_now(live, intent=intent, reason=reason) or "")

    def llm(self) -> Any:
        engine = self._engine()
        return getattr(engine, "helper_llm", None) or getattr(engine, "llm", None)

    def capabilities(self) -> dict[str, Any]:
        return {
            "api_version": EXTENSION_API_VERSION,
            "capabilities": list(EXTENSION_CAPABILITIES),
        }

    @staticmethod
    def _warn(message: str) -> None:
        logger.warning("[vw-ext] %s", message)

    def _send_channel(self) -> Any:
        return getattr(self._engine(), "messenger", None)

    def _image_target(self, source: str) -> str:
        ref = str(source or "").strip()
        if not ref:
            return ""
        if ref.lower().startswith(("http://", "https://", "base64://", "data:", "file://")):
            return ref
        try:
            path = Path(ref).expanduser()
            if path.is_file():
                return str(path.resolve())
        except OSError:
            pass
        lookup = getattr(self._engine(), "media_file_source", None)
        if lookup is None:
            return ""
        try:
            found = str(lookup(ref) or "").strip()
        except Exception:
            return ""
        if not found:
            return ""
        try:
            return found if Path(found).is_file() else ""
        except OSError:
            return ""

    def _receipt_ok(self, receipt: Any, session_id: str) -> bool:
        try:
            if "." in (__package__ or ""):
                from ..core.ports import as_receipt  # noqa: PLC0415
            else:
                from core.ports import as_receipt  # type: ignore[no-redef]

            ok = bool(as_receipt(receipt, target=session_id))
        except Exception as exc:
            self._warn(f"扩展发东西的回执看不懂：{type(exc).__name__}: {exc}")
            return False
        if not ok:
            self._warn(f"扩展这一条没发到 {session_id}")
        return ok

    @staticmethod
    def _mark_ok(messenger: Any, session_id: str) -> None:
        hook = getattr(messenger, "mark_sent", None)
        if hook is None:
            return
        try:
            hook(session_id)
        except Exception:
            pass

    @staticmethod
    def _card_chain(image: str, text: str) -> Any:
        try:
            from astrbot.api.event import MessageChain  # noqa: PLC0415
            from astrbot.api.message_components import Image, Plain  # noqa: PLC0415

            return MessageChain(chain=[Image(file=image), Plain(text)])
        except Exception:
            return None

    async def _send_text_card(self, messenger: Any, session_id: str, text: str) -> bool:
        if messenger is None or not hasattr(messenger, "send_text"):
            self._warn("扩展要发卡，但宿主没有文字发送链路")
            return False
        try:
            receipt = await messenger.send_text(session_id, [text])
        except Exception as exc:
            self._warn(f"扩展发卡失败：{type(exc).__name__}: {exc}")
            return False
        return self._receipt_ok(receipt, session_id)

    async def image(self, session_id: str, source: str) -> bool:
        sid = str(session_id or "").strip()
        target = self._image_target(source)
        if not sid or not target:
            self._warn(f"扩展要发图，但认不出这张图：会话={sid!r} 图={str(source or '')[:120]!r}")
            return False
        messenger = self._send_channel()
        if messenger is None or not hasattr(messenger, "send_images"):
            self._warn("扩展要发图，但宿主没有图片发送链路")
            return False
        try:
            receipt = await messenger.send_images(sid, [target])
        except Exception as exc:
            self._warn(f"扩展发图失败：{type(exc).__name__}: {exc}")
            return False
        ok = self._receipt_ok(receipt, sid)
        if not ok:
            return False
        engine = self._engine()
        if engine is not None and hasattr(engine, "session_state"):
            try:
                async with engine.session_state(sid) as fresh:
                    fresh.note_chat(
                        user_id="__self__",
                        name=fresh.bot_current_nickname or fresh.bot_base_nickname or "她",
                        text="[图片]",
                        now=engine._now(),
                        keep=engine.chat_history_limit(),
                        is_self=True,
                        images=[target],
                        origin=sid,
                    )
                    try:
                        engine._tag_chat_origin(fresh, sid)
                    except Exception:
                        pass
            except Exception:
                pass
        return True

    async def card(
        self,
        session_id: str,
        title: str,
        desc: str,
        url: str,
        cover: str = "",
    ) -> bool:
        sid = str(session_id or "").strip()
        head = _keep_paragraphs(title)
        body = _keep_paragraphs(desc)
        link = str(url or "").strip()
        if link and not link.lower().startswith(("http://", "https://")):
            link = ""
        text = "\n".join(part for part in (head, body, link) if part)
        if not sid or not text:
            self._warn(f"扩展要发卡，但没写清楚：会话={sid!r} 标题={str(title or '')[:60]!r}")
            return False
        context = getattr(self.plugin, "context", None)
        messenger = self._send_channel()
        if context is None and messenger is None:
            self._warn("扩展要发卡，但宿主没有可用的发送通道")
            return False
        image = self._image_target(cover) if cover else ""
        if image and context is not None:
            chain = self._card_chain(image, text)
            if chain is not None:
                try:
                    result = await context.send_message(sid, chain)
                except Exception as exc:
                    self._warn(f"扩展发卡（带封面）失败，改发文字：{type(exc).__name__}: {exc}")
                else:
                    if result:
                        self._mark_ok(messenger, sid)
                        return True
                    self._warn("扩展发卡（带封面）平台没有接收，改发文字")
        return await self._send_text_card(messenger, sid, text)

    def _model_channel(self, slot: str = "") -> Any:
        key = str(slot or "").strip().lower()
        engine = self._engine()
        if engine is None:
            return self.llm()
        if key in ("llm", "main"):
            return getattr(engine, "llm", None) or self.llm()
        if not key or key not in MODEL_SLOTS:
            return self.llm()
        return getattr(engine, f"{key}_llm", None) or self.llm()

    def model_slots(self) -> dict[str, str]:
        getter = getattr(self.plugin, "_provider_slots", None)
        if getter is None:
            return {}
        try:
            return {str(k): str(v) for k, v in dict(getter()).items()}
        except Exception:
            return {}

    async def generate(
        self,
        session_id: str,
        *,
        system_prompt: str,
        prompt: str,
        temperature: float | None = None,
        slot: str = "",
    ) -> str:
        channel = self._model_channel(slot)
        if channel is None:
            return ""
        try:
            reply = await channel.generate(
                session_id=session_id,
                system_prompt=system_prompt,
                prompt=prompt,
                temperature=temperature,
            )
        except Exception:
            return ""
        if not getattr(reply, "ok", False):
            return ""
        return str(getattr(reply, "text", "") or "").strip()

    def is_private(self, session_id: str) -> bool:
        engine = self._engine()
        if engine is None:
            return False
        session = engine.session_config(str(session_id or ""))
        return str(getattr(session, "type", "") or "") == "private"

    def node(self, state: Any) -> Any:
        engine = self._engine()
        node_id = str(getattr(state, "node_id", "") or "")
        if engine is None or not node_id:
            return None
        try:
            return engine.node(node_id)
        except Exception:
            return None

    def place_text(self, state: Any) -> str:
        n = self.node(state)
        if n is None:
            return str(getattr(state, "node_id", "") or "")
        return str(getattr(n, "name", "") or getattr(n, "id", "") or "")

    def recent_user_image(self, state: Any, session_id: str = "") -> str:
        """Return latest non-self, non-meme image source/path in this session's chat history."""
        if state is None:
            return ""
        engine = self._engine()
        sid = str(session_id or getattr(state, "session_id", "") or "").strip()
        if engine is not None and hasattr(engine, "chat_window"):
            try:
                rows = list(engine.chat_window(state, sid) or [])
            except Exception:
                rows = list(getattr(state, "recent_chat", None) or [])
        else:
            rows = list(getattr(state, "recent_chat", None) or [])
        state_sid = str(getattr(state, "session_id", "") or "").strip()

        def _pick(strict_origin: bool) -> str:
            for item in reversed(rows):
                if not isinstance(item, dict):
                    continue
                if bool(item.get("is_self")):
                    continue
                if str(item.get("image_kind") or "") == "meme":
                    continue
                origin = str(item.get("origin") or state_sid).strip()
                if strict_origin and sid and origin and origin != sid:
                    continue
                refs = [str(v or "").strip() for v in (item.get("images") or [])]
                ids = [str(v or "").strip() for v in (item.get("media_ids") or [])]
                for idx in range(max(len(refs), len(ids)) - 1, -1, -1):
                    ref = refs[idx] if idx < len(refs) else ""
                    mid = ids[idx] if idx < len(ids) else ""
                    if mid and engine is not None and hasattr(engine, "media_file_source"):
                        try:
                            local_src = str(engine.media_file_source(mid) or "").strip()
                            if local_src:
                                return local_src
                        except Exception:
                            pass
                    if ref:
                        return ref
            return ""

        return _pick(strict_origin=True) or _pick(strict_origin=False)

    def nodes(self) -> list[dict[str, str]]:
        world = getattr(self._engine(), "world", None)
        picked: list[dict[str, str]] = []
        for item in getattr(world, "nodes", []) or []:
            picked.append(
                {
                    "id": str(getattr(item, "id", "")),
                    "name": str(getattr(item, "name", "") or getattr(item, "id", "")),
                }
            )
        return picked

    def is_home_zone(self, node_id: str = "", *, state: Any = None) -> bool:
        world = getattr(self._engine(), "world", None)
        if world is None or not hasattr(world, "is_home_zone"):
            return False
        nid = str(node_id or (getattr(state, "node_id", "") if state is not None else "") or "").strip()
        if not nid:
            return False
        try:
            return bool(world.is_home_zone(nid))
        except Exception:
            return False

    def home_node_ids(self) -> list[str]:
        world = getattr(self._engine(), "world", None)
        if world is None or not hasattr(world, "home_zone_id") or not hasattr(world, "nodes_in_zone"):
            return []
        try:
            hz = world.home_zone_id()
            if not hz:
                return []
            return [
                str(getattr(n, "id", "")).strip()
                for n in (world.nodes_in_zone(hz) or [])
                if str(getattr(n, "id", "")).strip()
            ]
        except Exception:
            return []

    def pronoun(self) -> str:
        world = getattr(self._engine(), "world", None)
        try:
            if "." in (__package__ or ""):
                from ..core.models import pronoun_for  # noqa: PLC0415
            else:
                from core.models import pronoun_for  # type: ignore[no-redef]

            return pronoun_for(getattr(world, "gender", "female"))
        except Exception:
            return "她"

    def person(self, state: Any, user_id: str) -> dict[str, Any]:
        store = getattr(self._engine(), "profiles", None)
        uid = str(user_id or "").strip()
        if store is None or not uid:
            return {}
        session_id = str(getattr(state, "session_id", "") or "")
        try:
            view = store.view(session_id, uid)
        except Exception:
            view = None
        if view is None:
            return {}
        facts: list[dict[str, str]] = []
        for item in list(getattr(view, "facts", None) or []):
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if text:
                facts.append({"kind": str(item.get("kind") or ""), "text": text})
        return {
            "user_id": uid,
            "name": str(getattr(view, "name", "") or ""),
            "call_him": str(getattr(view, "call_him", "") or ""),
            "affinity": float(getattr(view, "affinity", 0.0) or 0.0),
            "level": str(getattr(view, "level", "") or ""),
            "facts": facts,
        }

    async def persona_text(self, state: Any, session_id: str = "") -> str:
        engine = self._engine()
        sid = str(session_id or getattr(state, "session_id", "") or "")
        hook = getattr(engine, "_persona_text", None)
        if hook is None or not sid:
            return ""
        try:
            return str(await hook(sid) or "")
        except Exception:
            return ""

    def sessions(self) -> list[dict[str, Any]]:
        engine = self._engine()
        items = getattr(getattr(engine, "sessions", None), "sessions", None) or []
        groups = getattr(getattr(engine, "sessions", None), "groups", None) or []
        enabled = {
            str(getattr(item, "session_id", "") or ""): item
            for item in items
            if str(getattr(item, "session_id", "") or "")
            and bool(getattr(item, "enabled", True))
        }
        picked: list[dict[str, Any]] = []
        covered: set[str] = set()
        for group in groups:
            members = [
                str(item)
                for item in (getattr(group, "sessions", None) or [])
                if str(item)
            ]
            main = str(getattr(group, "main_session", "") or "")
            target = main if main in enabled else next(
                (item for item in members if item in enabled), ""
            )
            if not target:
                continue
            name = str(getattr(group, "name", "") or getattr(group, "id", "") or "")
            picked.append(
                {
                    "session_id": target,
                    "type": "group",
                    "note": name,
                    "label": f"【会话组】{name or target}（{len(members) or 1} 个会话）",
                    "members": members,
                    "group_id": str(getattr(group, "id", "") or ""),
                }
            )
            covered.update(members)
        for item in items:
            session_id = str(getattr(item, "session_id", "") or "")
            if not session_id or not bool(getattr(item, "enabled", True)):
                continue
            if session_id in covered:
                continue
            note = str(getattr(item, "note", "") or "")
            picked.append(
                {
                    "session_id": session_id,
                    "type": str(getattr(item, "type", "") or ""),
                    "note": note,
                    "label": f"{note or session_id}（{str(getattr(item, 'type', '') or '会话')}）",
                    "members": [],
                }
            )
        return picked

    async def state(self, session_id: str) -> Any:
        engine = self._engine()
        if engine is None or not str(session_id or ""):
            return None
        try:
            return await engine.load_state(str(session_id), cold_start=False)
        except Exception:
            return None

    async def update_state(self, session_id: str, mutate: Callable[[Any], Any]) -> Any:
        engine = self._engine()
        if engine is None or not str(session_id or ""):
            return None
        async with engine.session_state(str(session_id)) as live:
            res = mutate(live)
            if hasattr(res, "__await__"):
                res = await res
            return res

    def adjust(self, state: Any, **deltas: float) -> dict[str, float]:
        applied: dict[str, float] = {}
        for key, delta in deltas.items():
            if key not in ADJUSTABLE:
                continue
            try:
                step = float(delta)
            except (TypeError, ValueError):
                continue
            if step != step:
                continue
            before = float(getattr(state, key, 0.0) or 0.0)
            after = max(0.0, min(1.0, before + step))
            try:
                setattr(state, key, after)
            except Exception:
                continue
            applied[key] = round(after - before, 4)
        return applied

    def remember(
        self,
        state: Any,
        text: str,
        *,
        kind: str = "scene",
        weight: float = 0.4,
        emotion: str = "",
        node_id: str = "",
    ) -> bool:
        body = " ".join(str(text or "").split())
        memory = getattr(self._engine(), "memory", None)
        if memory is None or not body:
            return False
        if kind not in MEMORY_KINDS:
            kind = "scene"
        try:
            memory.remember(
                session_id=str(getattr(state, "session_id", "") or ""),
                persona_id="",
                node_id=str(node_id or getattr(state, "node_id", "") or ""),
                content=body[:220],
                memory_type=kind,
                emotion=str(emotion or getattr(state, "mood", "") or ""),
                weight=max(0.0, min(1.0, float(weight))),
                affect=float(getattr(state, "affect", 0.0) or 0.0),
                valence=float(getattr(state, "valence", 0.5) or 0.5),
            )
        except Exception:
            return False
        return True

    async def log(self, state: Any, kind: str, detail: dict[str, Any] | None = None) -> None:
        engine = self._engine()
        if engine is None:
            return
        try:
            await engine._log_event(state, str(kind), dict(detail or {}))
        except Exception:
            pass

    def add_affinity(
        self,
        state: Any,
        user_id: str,
        delta: float,
        *,
        reason: str = "",
        source: str = "extension",
    ) -> float:
        store = getattr(self._engine(), "profiles", None)
        uid = str(user_id or "")
        amount = float(delta or 0.0)
        if store is None or not uid or not amount:
            return 0.0
        try:
            sid = str(getattr(state, "session_id", "") or "")
            view = store.view(sid, uid)
            before = float(getattr(view, "affinity", 0.0) or 0.0)
            result = store.adjust_affinity(
                sid, uid, amount, reason=str(reason or ""), source=str(source or "extension")
            )
            after = float((result or {}).get("value") or before)
            return after - before
        except Exception:
            return 0.0

    def note_self(self, state: Any, text: str, session_id: str = "") -> None:
        body = " ".join(str(text or "").split())
        if not body:
            return
        engine = self._engine()
        keep = engine.chat_history_limit() if engine is not None else 50
        try:
            state.note_chat(
                user_id="",
                name="（她自己）",
                text=body,
                now=engine._now() if engine is not None else 0.0,
                keep=keep,
                internal=True,
                origin=str(session_id or ""),
            )
        except Exception:
            pass

    async def say(self, state: Any, text: str, session_id: str = "") -> bool:
        body = _keep_paragraphs(text)
        if not body:
            return False
        engine = self._engine()
        sid = str(session_id or getattr(state, "session_id", "") or "")
        if engine is None or not sid:
            return False
        delivered = False
        for name in ("say_sink", "debug_sink"):
            sink = getattr(engine, name, None)
            if sink is None:
                continue
            try:
                if await sink(sid, body):
                    delivered = True
                    break
            except Exception:
                continue
        if not delivered:
            return False
        try:
            if "." in (__package__ or ""):
                from ..core.capture import CAPTURE_EXTENSION, capture_identity  # noqa: PLC0415
            else:
                from core.capture import CAPTURE_EXTENSION, capture_identity  # type: ignore[no-redef]

            engine.captures.note(
                CAPTURE_EXTENSION,
                session_id=sid,
                operation_id=engine.capture_code(f"ext:{sid}"),
                text=body,
                origin="extension",
                aliases=(capture_identity(session_id=sid, texts=[body]),),
            )
        except Exception:
            pass
        try:
            async with engine.session_state(sid) as fresh:
                fresh.note_chat(
                    user_id="__self__",
                    name=fresh.bot_current_nickname or fresh.bot_base_nickname or "她",
                    text=body,
                    now=engine._now(),
                    keep=engine.chat_history_limit(),
                    is_self=True,
                    origin=sid,
                )
                try:
                    engine._tag_chat_origin(fresh, sid)
                except Exception:
                    pass
                try:
                    await self.log(
                        fresh,
                        "extension_say",
                        {"text": body[:240], "note": body[:240], "origin": sid},
                    )
                except Exception:
                    pass
        except Exception:
            return True
        return True

    async def followup_say(
        self,
        session_id: str,
        *,
        hint: str,
        detail: str = "",
        image_path: str = "",
    ) -> bool:
        """Run SOLIS's native ``_llm_followup`` pipeline so background actions speak in full persona."""
        engine = self._engine()
        sid = str(session_id or "").strip()
        if engine is None or not sid or not hasattr(engine, "_llm_followup"):
            return False
        if "." in (__package__ or ""):
            from ..core.engine_components._base import TickOutcome  # noqa: PLC0415
        else:
            from core.engine_components._base import TickOutcome  # type: ignore[no-redef]

        speeches: list[tuple[str, str]] = []
        try:
            async with engine.session_state(sid) as live:
                node = engine.node(getattr(live, "node_id", "")) or engine.node(engine.default_node_id())
                outcome = TickOutcome(sid)
                outcome.speech_home = sid
                outcome.speech_kind = "reply"
                img_urls = [str(image_path).strip()] if str(image_path or "").strip() else None
                await engine._llm_followup(
                    live,
                    node,
                    outcome,
                    str(hint or "").strip(),
                    str(detail or "").strip(),
                    image_urls=img_urls,
                    depth=1,
                )
                for item in list(getattr(outcome, "speeches", None) or []):
                    if isinstance(item, tuple) and len(item) >= 2:
                        t_sid, txt = str(item[0] or sid), str(item[1] or "").strip()
                    elif isinstance(item, dict):
                        t_sid = str(item.get("session_id") or sid)
                        txt = str(item.get("text") or "").strip()
                    else:
                        t_sid, txt = sid, str(getattr(item, "text", item) or "").strip()
                    if txt:
                        speeches.append((t_sid or sid, txt))
        except Exception as exc:
            logger.warning("[vw-ext] 原生续说 followup_say 失败：%s", exc)
            return False

        delivered = False
        for target_sid, txt in speeches:
            if await self.say(None, txt, session_id=target_sid):
                delivered = True
        return delivered

    def snapshot(self, state: Any = None) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for eid, ext in self._extensions.items():
            routes = [
                {"path": spec.path, "methods": list(spec.methods)}
                for spec, _ in ext.collect_web_routes()
            ]
            items.append(
                {
                    "name": eid,
                    "title": ext.title or eid,
                    "version": ext.version,
                    "description": ext.description,
                    "settings": self._setting_dicts(ext),
                    "values": self.settings(eid),
                    "routes": routes,
                }
            )
        return {
            "api_version": EXTENSION_API_VERSION,
            "extensions": items,
            "panel": self.panel(state) if state is not None else {},
            "meta": {
                "sessions": self.sessions(),
                "nodes": self.nodes(),
                "model_slots": self.model_slots(),
            },
        }


# Clean alias for existing host wiring
ExtensionHost = ExtensionManager
