"""SOLIS Extension System v2 public package.

Importing this package also ensures ``sys.modules['solis_ext']`` is installed so
companion plugins can ``import solis_ext`` regardless of plugin load order.
"""

from __future__ import annotations

from .base import WorldExtension, action, on_event, web_route
from .bus import BUS_MODULE_NAME, SolisExtBus, get_solis_ext_bus
from .context import ActionContext, StagedEffects, TurnContext
from .events import EventBus, ExtensionEvent
from .manager import ExtensionHost, ExtensionManager
from .schema import (
    ADJUSTABLE,
    EXTENSION_API_VERSION,
    EXTENSION_CAPABILITIES,
    JSON_FIELD_KINDS,
    MAX_JSON_FIELDS,
    MEMORY_KINDS,
    MODEL_SLOTS,
    RESERVED_JSON_KEYS,
    SETTINGS_FILE,
    ActionSpec,
    DebugEventDef,
    JsonField,
    OutputField,
    SettingField,
    WebRouteSpec,
    _keep_paragraphs,
    normalize_json_field,
    normalize_output_field,
)
from .sdk import HostSDK
from .web_gateway import ExtensionWebGateway, WebRequestContext

# Ensure the process-global handshake bus is registered on package import
solis_ext_bus = get_solis_ext_bus()

__all__ = [
    "ADJUSTABLE",
    "BUS_MODULE_NAME",
    "EXTENSION_API_VERSION",
    "EXTENSION_CAPABILITIES",
    "JSON_FIELD_KINDS",
    "MAX_JSON_FIELDS",
    "MEMORY_KINDS",
    "MODEL_SLOTS",
    "RESERVED_JSON_KEYS",
    "SETTINGS_FILE",
    "ActionContext",
    "ActionSpec",
    "DebugEventDef",
    "EventBus",
    "ExtensionEvent",
    "ExtensionHost",
    "ExtensionManager",
    "ExtensionWebGateway",
    "HostSDK",
    "JsonField",
    "OutputField",
    "SettingField",
    "SolisExtBus",
    "StagedEffects",
    "TurnContext",
    "WebRequestContext",
    "WebRouteSpec",
    "WorldExtension",
    "_keep_paragraphs",
    "action",
    "get_solis_ext_bus",
    "normalize_json_field",
    "normalize_output_field",
    "on_event",
    "solis_ext_bus",
    "web_route",
]
