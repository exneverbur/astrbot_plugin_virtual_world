"""Event-driven advisor trust engine: settlement, roll modifiers, and prompt rendering."""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

TRUST_PHRASES: tuple[tuple[float, str], ...] = (
    (0.6, "遇事问他最靠谱，他出的主意基本没让你失望过"),
    (0.3, "他出主意挺稳当，拿不准的事很值得听听他的"),
    (0.1, "他平时给的建议还算靠谱"),
    (-0.1, ""),
    (-0.3, "他出主意偶尔会带偏，听的时候自己多掂量一下"),
    (-0.6, "他给的建议不太稳妥，多半得自己再拿主意"),
    (-1.1, "遇事别轻信他的鬼主意，之前听他的翻过不少车"),
)

_ACTIONABLE_KINDS = frozenset({"advice", "fact", "offer"})
_SELF_IDS = frozenset({"__self__", "self", "bot", "solis"})
_KIND_PRIORITY = {"advice": 4, "fact": 3, "offer": 3, "joke": 2, "cheer": 1, "unrelated": 0}


def trust_phrase(value: Any) -> str:
    """Map numeric trust (-1.0..1.0) to natural advisor-reliability wording."""

    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    if math.isnan(num) or math.isinf(num):
        return ""
    for floor, text in TRUST_PHRASES:
        if num >= floor:
            return text
    return ""


def format_trust_reason_tail(notes: Any, *, limit: int = 2) -> str:
    """Format up to ``limit`` recent event reasons into a concise parenthetical clause."""

    reasons: list[str] = []
    for item in list(notes or []):
        if isinstance(item, Mapping):
            text = " ".join(str(item.get("reason") or "").split())[:60]
        else:
            text = " ".join(str(item or "").split())[:60]
        if text and text not in reasons:
            reasons.append(text)
            if len(reasons) >= max(1, int(limit or 1)):
                break
    return f"（过往经历：{'；'.join(reasons)}）" if reasons else ""


def _trust_enabled(profiles: Any) -> bool:
    if profiles is None:
        return False
    enabled_fn = getattr(profiles, "enabled", None)
    if callable(enabled_fn) and not enabled_fn():
        return False
    cfg = getattr(profiles, "config", None)
    if cfg is not None and hasattr(cfg, "trust_enabled"):
        return bool(getattr(cfg, "trust_enabled", True))
    return True


def current_step_contributions(
    thread: Mapping[str, Any] | None, *, step: int | None = None
) -> list[dict[str, Any]]:
    """Return contributions attributable to the current event step."""

    if not isinstance(thread, Mapping):
        return []
    rows = [dict(r) for r in list(thread.get("contributions") or []) if isinstance(r, Mapping)]
    if not rows:
        return []
    target_step = int(step) if step is not None else max(
        (int(r.get("step") or 0) for r in rows), default=0
    )
    matched = [r for r in rows if int(r.get("step") or 0) == target_step]
    return matched or [r for r in rows if int(r.get("step") or 0) == 0]


def trust_roll_modifier(
    profiles: Any,
    session_id: str,
    contributions: Iterable[Mapping[str, Any]] | None,
) -> tuple[str, float] | None:
    """Compute a mild check multiplier based on trusted/untrusted actionable advisors."""

    if not _trust_enabled(profiles):
        return None
    trust_vals: list[float] = []
    for item in contributions or ():
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        uid = str(item.get("who") or "").strip()
        if kind not in _ACTIONABLE_KINDS or not uid or uid.lower() in _SELF_IDS:
            continue
        trust_vals.append(float(profiles.trust_of(session_id, uid) or 0.0))
    if not trust_vals:
        return None
    high = max(trust_vals)
    low = min(trust_vals)
    if high >= 0.6:
        return ("铁杆军师加持", 1.08)
    if high >= 0.3:
        return ("靠谱建议加持", 1.05)
    if low <= -0.3 and high < 0.1:
        return ("不太靠谱的主意", 0.95)
    return None


def _delta_and_reason(role: str, tier: str, title: str) -> tuple[float, str]:
    label = " ".join(str(title or "这件事").split())[:24] or "这件事"
    if role in _ACTIONABLE_KINDS:
        if tier == "great":
            return 0.12, f"在「{label}」里出的主意大获成功"
        if tier == "success":
            return 0.07, f"在「{label}」里出的主意派上了用场"
        if tier == "narrow":
            return 0.02, f"在「{label}」里给的建议勉强帮上了忙"
        if tier == "fail":
            return -0.08, f"听信在「{label}」里给的建议，结果翻车了"
    if role == "joke" and tier == "fail":
        return -0.05, f"在「{label}」遇事时只顾着起哄，结果翻车了"
    return 0.0, ""


def settle_event_trust(
    profiles: Any,
    *,
    session_id: str,
    thread: Mapping[str, Any],
    package: Any,
    check: Any,
    now: float = 0.0,
) -> list[dict[str, Any]]:
    """Deterministically settle advisor trust from committed random-event outcomes."""

    if not _trust_enabled(profiles) or not isinstance(thread, Mapping):
        return []
    tier = str(getattr(check, "tier", "") or "").strip().lower()
    if not tier or tier == "skip":
        return []

    steps = list(thread.get("steps") or [])
    step_no = max(len(steps) - 1, 0)
    # Match rows stamped before append_step (step == len(steps_before_append))
    rows = current_step_contributions(thread, step=step_no) or current_step_contributions(thread)
    if not rows:
        return []

    per_user: dict[str, dict[str, Any]] = {}
    for row in rows:
        uid = str(row.get("who") or "").strip()
        if not uid or uid.lower() in _SELF_IDS:
            continue
        kind = str(row.get("kind") or "advice").strip().lower()
        prio = _KIND_PRIORITY.get(kind, 0)
        prev = per_user.get(uid)
        if prev is None or prio > _KIND_PRIORITY.get(str(prev.get("kind") or ""), 0):
            per_user[uid] = dict(row)

    title = str(getattr(package, "title", "") or thread.get("title") or "这件事")
    thread_id = str(thread.get("id") or "thread")
    applied: list[dict[str, Any]] = []
    for uid, row in per_user.items():
        role = str(row.get("kind") or "advice").strip().lower()
        delta, reason = _delta_and_reason(role, tier, title)
        if abs(delta) < 1e-9 or not reason:
            continue
        outcome = profiles.adjust_trust(
            session_id,
            uid,
            delta,
            reason=reason,
            source="event",
            channel="event",
            kind=role if role in ("advice", "joke") else "help",
            evidence=str(row.get("point") or "")[:80],
            source_kind="event",
            source_id=f"{thread_id}:step:{step_no}",
            now=now or None,
        )
        if outcome.get("applied"):
            applied.append(
                {
                    "user_id": uid,
                    "name": str(row.get("who_name") or uid),
                    "role": role,
                    "delta": round(float(outcome.get("delta") or 0.0), 4),
                    "value": round(float(outcome.get("value") or 0.0), 4),
                    "reason": reason,
                }
            )
    return applied


def build_event_trust_block(profiles: Any, session_id: str, *, limit: int = 3) -> str:
    """Render concise advisor reliability memory for help-asking & event decision prompts."""

    if not _trust_enabled(profiles):
        return ""
    rows = profiles.trust_ranking(session_id, limit=limit)
    if not rows:
        return ""
    lines: list[str] = []
    for item in rows[: max(1, int(limit or 3))]:
        phrase = trust_phrase(item.get("trust"))
        if not phrase:
            continue
        name = str(item.get("name") or item.get("user_id") or "有人")
        notes = item.get("notes")
        if notes is None:
            notes = profiles.trust_notes(session_id, str(item.get("user_id") or ""), limit=1)
        tail = format_trust_reason_tail(notes, limit=2)
        lines.append(f"- {name}：{phrase}{tail}")
    if not lines:
        return ""
    return (
        "# 遇事时你心里对谁更放心（仅作参考，最终仍由你自己拿主意）\n"
        + "\n".join(lines)
    )


def annotate_suggestions_with_trust(
    profiles: Any,
    session_id: str,
    contributions: Iterable[Mapping[str, Any]] | None,
    fallback_block: str,
) -> str:
    """Annotate group suggestions with speaker reliability hints when trust is non-neutral."""

    if not _trust_enabled(profiles):
        return fallback_block
    rows = [dict(r) for r in (contributions or ()) if isinstance(r, Mapping) and str(r.get("point") or "").strip()]
    if not rows:
        return fallback_block
    lines: list[str] = []
    for item in rows:
        kind = str(item.get("kind") or "advice").strip().lower()
        if kind == "unrelated":
            continue
        name = str(item.get("who_name") or item.get("who") or "有人")
        uid = str(item.get("who") or "").strip()
        hint = trust_phrase(profiles.trust_of(session_id, uid)) if uid else ""
        tags: list[str] = []
        if kind == "joke":
            tags.append("起哄")
        elif kind == "cheer":
            tags.append("打气")
        if hint:
            tags.append(hint)
        label = f"{name}（{'；'.join(tags)}）" if tags else name
        lines.append(f"- {label}：{item.get('point')}")
    return "\n".join(lines) if lines else fallback_block
