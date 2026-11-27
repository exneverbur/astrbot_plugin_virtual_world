"""Process-global bidirectional handshake bus (``sys.modules["solis_ext"]``).

Solves two classic multi-plugin headaches in AstrBot:
1. **Load-order independence**: An extension plugin loaded *before* ``astrbot_plugin_virtual_world``
   can register its ``WorldExtension`` into ``solis_ext`` immediately; when the host initializes,
   it binds to the bus and attaches all waiting extensions automatically.
2. **Hot-reload resilience**: Reloading ``astrbot_plugin_virtual_world`` calls ``unbind_host()``
   on the old ``ExtensionManager`` and ``bind_host(new_manager)`` on the new one — automatically
   re-attaching all active companion extensions without restarting them!
"""

from __future__ import annotations

import sys
import types
from typing import TYPE_CHECKING, Any

from .base import WorldExtension, action, on_event, web_route
from .context import ActionContext, TurnContext
from .events import ExtensionEvent
from .schema import (
    EXTENSION_API_VERSION,
    DebugEventDef,
    OutputField,
    SettingField,
)
from .web_gateway import WebRequestContext

if TYPE_CHECKING:
    from .manager import ExtensionManager

BUS_MODULE_NAME = "solis_ext"


class SolisExtBus(types.ModuleType):
    """Singleton module installed at ``sys.modules['solis_ext']``."""

    def __init__(self, name: str = BUS_MODULE_NAME) -> None:
        super().__init__(name)
        self.API_VERSION = EXTENSION_API_VERSION
        self._extensions: dict[str, WorldExtension] = {}
        self._host: ExtensionManager | None = None

        # Export core authoring primitives right on `import solis_ext`!
        self.WorldExtension = WorldExtension
        self.ActionContext = ActionContext
        self.TurnContext = TurnContext
        self.ExtensionEvent = ExtensionEvent
        self.WebRequestContext = WebRequestContext
        self.SettingField = SettingField
        self.OutputField = OutputField
        self.DebugEventDef = DebugEventDef
        self.action = action
        self.on_event = on_event
        self.web_route = web_route

    def register(self, ext: WorldExtension) -> WorldExtension:
        """Register (or hot-update) a ``WorldExtension`` across the process."""
        if not isinstance(ext, WorldExtension) and not getattr(ext, "ext_id", ""):
            raise TypeError("solis_ext.register() expects a WorldExtension instance")
        ext_id = str(ext.ext_id).strip()
        if not ext_id:
            raise ValueError("WorldExtension.ext_id must not be empty")
        prev = self._extensions.get(ext_id)
        if prev is not None and prev is not ext and self._host is not None:
            self._host.unregister(ext_id, notify_bus=False)
        self._extensions[ext_id] = ext
        if self._host is not None:
            self._host.register(ext, sync_bus=False)
        return ext

    def unregister(self, ext_id: str) -> None:
        """Unregister an extension when its companion plugin unloads."""
        key = str(ext_id or "").strip()
        if not key:
            return
        self._extensions.pop(key, None)
        if self._host is not None:
            self._host.unregister(key, notify_bus=False)

    def get_extension(self, ext_id: str) -> WorldExtension | None:
        return self._extensions.get(str(ext_id or "").strip())

    def list_extensions(self) -> list[WorldExtension]:
        return list(self._extensions.values())

    def host(self) -> ExtensionManager | None:
        return self._host

    def bind_host(self, host: ExtensionManager) -> None:
        """Bind the active ``ExtensionManager`` and attach all registered extensions."""
        if self._host is not None and self._host is not host:
            self._host._detach_all()
        self._host = host
        for ext in list(self._extensions.values()):
            host.register(ext, sync_bus=False)

    def unbind_host(self, host: ExtensionManager | None = None) -> None:
        """Unbind host during ``terminate()`` while keeping extensions registered in bus."""
        if host is not None and self._host is not host:
            return
        if self._host is not None:
            self._host._detach_all()
            self._host = None

    def clear_for_tests(self) -> None:
        """Reset bus state in isolated unit tests."""
        if self._host is not None:
            self._host._detach_all()
        self._extensions.clear()
        self._host = None


def get_solis_ext_bus() -> SolisExtBus:
    existing = sys.modules.get(BUS_MODULE_NAME)
    if isinstance(existing, SolisExtBus):
        return existing
    bus = SolisExtBus(BUS_MODULE_NAME)
    # Preserve registered extensions if module class reloaded in-process
    if existing is not None and hasattr(existing, "_extensions"):
        for k, v in dict(getattr(existing, "_extensions", {})).items():
            bus._extensions[str(k)] = v
    sys.modules[BUS_MODULE_NAME] = bus
    return bus
