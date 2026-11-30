"""Declarative schemas for SOLIS Extension System v2."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

SETTINGS_FILE = "extensions.json"
ADJUSTABLE = ("energy", "loneliness", "curiosity", "affect", "valence", "boredom")
MEMORY_KINDS = ("scene", "relation", "event", "inner", "interaction")
MODEL_SLOTS = ("helper", "creator", "llm", "event", "judge", "consolidate")

EXTENSION_API_VERSION = 2
EXTENSION_CAPABILITIES = (
    "world_extension_v2",
    "solis_ext_bus",
    "turn_context",
    "action_context",
    "event_bus",
    "host_sdk",
    "scoped_kv",
    "event_cursor_after_id",
    "web_gateway",
    "output_fields",
    "vital_interceptor",
    "say",
    "log",
    "image",
    "card",
    "generate",
    "model_slots",
)

JSON_FIELD_KINDS = ("list", "str", "text", "num", "bool")
JSON_FIELD_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
MAX_JSON_FIELDS = 6
MAX_JSON_FIELD_PROMPT = 140
MAX_JSON_FIELD_ITEMS = 5
MAX_JSON_FIELD_CHARS = 24
MAX_JSON_FIELD_TEXT = 1200

# Note: "touch" is intentionally NOT reserved in v2 — extensions declare it via OutputField.
RESERVED_JSON_KEYS = frozenset(
    {
        "reasoning",
        "memory",
        "chat_note",
        "open_topic",
        "heart_knot",
        "grudge",
        "forgive",
        "own_topic",
        "own_topic_done",
        "tone",
        "addressing",
        "valence_delta",
        "affinity_delta",
        "actions",
        "cancel",
        "plan_mode",
        "response",
        "response_reason",
        "expects_reply",
        "topic_proposal",
        "used_topic_ids",
        "communicative_act",
    }
)

SETTING_KINDS = (
    "string",
    "text",
    "textarea",
    "number",
    "slider",
    "bool",
    "select",
    "multiselect",
    "session_select",
    "node_multiselect",
    "model_slot",
)


def _keep_paragraphs(text: Any) -> str:
    """Normalize multi-paragraph text while preserving single blank-line paragraph breaks."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    lines = [line.rstrip() for line in raw.split("\n")]
    out: list[str] = []
    blank = 0
    for line in lines:
        if line:
            blank = 0
            out.append(line)
            continue
        blank += 1
        if blank <= 1:
            out.append("")
    return "\n".join(out).strip()


@dataclass(frozen=True)
class OutputField:
    """Structured JSON field requested from the main LLM turn by an extension."""

    name: str
    kind: str = "list"
    prompt: str = ""
    empty: str = ""
    max_items: int = MAX_JSON_FIELD_ITEMS
    max_chars: int = 12
    example: str = ""
    relieve_sleep: float = 0.0
    """Optional sleep-pressure relief applied automatically when this field is non-empty."""

    def render(self) -> str:
        note = " ".join(str(self.prompt or "").split())[:MAX_JSON_FIELD_PROMPT]
        blank = " ".join(str(self.empty or "").split())
        if blank:
            note = f"{note}（{blank}）" if note else f"（{blank}）"
        if self.kind == "list":
            return f'  "{self.name}": [{note}]\n'
        if self.kind == "bool":
            return f'  "{self.name}": false,{"（" + note + "）" if note else ""}\n'
        if self.kind == "num":
            return f'  "{self.name}": 0,{"（" + note + "）" if note else ""}\n'
        return f'  "{self.name}": "{note}",\n'


# Alias for PromptBuilder / json_actions compatibility
JsonField = OutputField


def normalize_output_field(raw: Any) -> OutputField | None:
    if isinstance(raw, OutputField) or (
        not isinstance(raw, dict)
        and hasattr(raw, "name")
        and hasattr(raw, "kind")
        and hasattr(raw, "prompt")
    ):
        data: dict[str, Any] = {
            "name": getattr(raw, "name", ""),
            "kind": getattr(raw, "kind", "list"),
            "prompt": getattr(raw, "prompt", ""),
            "empty": getattr(raw, "empty", False),
            "max_items": getattr(raw, "max_items", MAX_JSON_FIELD_ITEMS),
            "max_chars": getattr(raw, "max_chars", MAX_JSON_FIELD_CHARS),
            "example": getattr(raw, "example", ""),
            "relieve_sleep": getattr(raw, "relieve_sleep", 0.0),
        }
    elif isinstance(raw, dict):
        data = dict(raw)
    else:
        return None
    name = " ".join(str(data.get("name") or "").split())
    if not JSON_FIELD_NAME_RE.match(name) or name in RESERVED_JSON_KEYS:
        return None
    kind = str(data.get("kind") or "list").strip().lower()
    if kind not in JSON_FIELD_KINDS:
        kind = "list"
    upper_chars = MAX_JSON_FIELD_TEXT if kind == "text" else MAX_JSON_FIELD_CHARS
    try:
        max_items = int(data.get("max_items") or MAX_JSON_FIELD_ITEMS)
    except (TypeError, ValueError):
        max_items = MAX_JSON_FIELD_ITEMS
    try:
        max_chars = int(data.get("max_chars") or upper_chars)
    except (TypeError, ValueError):
        max_chars = upper_chars
    try:
        relieve_sleep = max(0.0, min(1.0, float(data.get("relieve_sleep") or 0.0)))
    except (TypeError, ValueError):
        relieve_sleep = 0.0
    return OutputField(
        name=name,
        kind=kind,
        prompt=str(data.get("prompt") or "")[:MAX_JSON_FIELD_PROMPT],
        empty=str(data.get("empty") or ""),
        max_items=max(1, min(MAX_JSON_FIELD_ITEMS, max_items)),
        max_chars=max(1, min(upper_chars, max_chars)),
        example=str(data.get("example") or ""),
        relieve_sleep=relieve_sleep,
    )


normalize_json_field = normalize_output_field


@dataclass(frozen=True)
class SettingField:
    """Declarative setting field rendered automatically in World Editor's Extensions tab."""

    key: str
    label: str
    kind: str = "string"
    default: Any = None
    hint: str = ""
    choices: Sequence[tuple[str, str] | dict[str, Any] | str] = ()
    min: float | int | None = None
    max: float | int | None = None
    step: float | int | None = None
    group: str = ""

    def to_dict(self) -> dict[str, Any]:
        norm_choices: list[dict[str, str]] = []
        for item in self.choices or ():
            if isinstance(item, dict):
                val = str(item.get("value") if "value" in item else item.get("id") or "")
                lbl = str(item.get("label") or val)
                norm_choices.append({"value": val, "label": lbl})
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                norm_choices.append({"value": str(item[0]), "label": str(item[1])})
            else:
                norm_choices.append({"value": str(item), "label": str(item)})
        out: dict[str, Any] = {
            "key": str(self.key),
            "label": str(self.label or self.key),
            "kind": str(self.kind if self.kind in SETTING_KINDS else "string"),
            "default": self.default,
            "hint": str(self.hint or ""),
        }
        if norm_choices:
            out["choices"] = norm_choices
        if self.min is not None:
            out["min"] = self.min
        if self.max is not None:
            out["max"] = self.max
        if self.step is not None:
            out["step"] = self.step
        if self.group:
            out["group"] = str(self.group)
        return out


@dataclass(frozen=True)
class DebugEventDef:
    """Custom event_log type metadata & optional Chinese formatter registered by an extension."""

    type: str
    label: str = ""
    icon: str = "•"
    hint: str = ""
    render: Callable[[dict[str, Any]], str] | None = None

    def to_meta(self, ext_title: str) -> dict[str, str]:
        return {
            "type": str(self.type),
            "label": str(self.label or self.type),
            "icon": str(self.icon or "•"),
            "hint": str(self.hint or ""),
            "ext": str(ext_title),
        }


@dataclass
class ActionSpec:
    """Action definition & bound handler/gate metadata attached via ``@action``."""

    id: str
    name: str
    description: str = ""
    definition: dict[str, Any] = field(default_factory=dict)
    handler_name: str = ""
    gate_fn: Callable[..., str] | None = None


@dataclass(frozen=True)
class WebRouteSpec:
    """Sub-route metadata attached via ``@web_route``."""

    path: str
    methods: tuple[str, ...] = ("GET",)
    handler_name: str = ""
