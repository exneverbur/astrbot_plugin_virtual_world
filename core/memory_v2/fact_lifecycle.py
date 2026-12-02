"""Short-term user_fact TTL calculation, read filtering, and sleep archival."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable, Mapping

EPHEMERAL_KINDS = frozenset({"近况", "约定", "计划", "行程", "状态", "recent", "schedule"})
LONG_TERM_KINDS = frozenset({"喜好", "厌恶", "习惯", "基本信息", "关系", "性格", "职业", "生日"})

DEFAULT_EPHEMERAL_TTL_SECONDS = 7.0 * 86400.0
DATE_GRACE_SECONDS = 2.0 * 86400.0

_ISO_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _latest_date_end_ts(text: str) -> float:
    best = 0.0
    for y, m, d in _ISO_DATE_RE.findall(str(text or "")):
        try:
            dt = datetime(int(y), int(m), int(d), 23, 59, 59)
            ts = dt.timestamp()
        except (ValueError, OSError, OverflowError):
            continue
        if ts > best:
            best = ts
    return best


def compute_expires_at(
    kind: str,
    text: str,
    *,
    now: float,
    pinned: bool = False,
) -> float:
    """Compute expiration timestamp (0.0 = permanent) for a user fact."""

    if pinned:
        return 0.0
    k = str(kind or "").strip()
    if k in LONG_TERM_KINDS:
        return 0.0
    date_end = _latest_date_end_ts(str(text or ""))
    if date_end > 0.0:
        return date_end + DATE_GRACE_SECONDS
    if k in EPHEMERAL_KINDS and float(now or 0.0) > 0.0:
        return float(now) + DEFAULT_EPHEMERAL_TTL_SECONDS
    return 0.0


def is_fact_expired(fact: Mapping[str, Any], *, now: float) -> bool:
    """Return True iff an active non-pinned fact has passed its TTL."""

    if bool(fact.get("pinned")):
        return False
    stamp = float(now or 0.0)
    if stamp <= 0.0:
        return False
    try:
        exp = float(fact.get("expires_at") or 0.0)
    except (TypeError, ValueError):
        exp = 0.0
    if exp > 0.0:
        return stamp > exp
    kind = str(fact.get("kind") or "").strip()
    if kind in EPHEMERAL_KINDS:
        try:
            ref = float(fact.get("last_confirmed_at") or fact.get("first_at") or 0.0)
        except (TypeError, ValueError):
            ref = 0.0
        inferred = compute_expires_at(kind, str(fact.get("text") or ""), now=ref, pinned=False)
        return inferred > 0.0 and stamp > inferred
    return False


def filter_active_facts(
    facts: Iterable[Mapping[str, Any]],
    *,
    now: float,
    include_expired: bool = False,
) -> list[dict[str, Any]]:
    """Filter out expired active facts from profile prompt views."""

    rows = [dict(item) for item in (facts or ())]
    if include_expired:
        return rows
    kept: list[dict[str, Any]] = []
    for item in rows:
        status = str(item.get("status") or "active")
        if status == "active" and is_fact_expired(item, now=now):
            continue
        kept.append(item)
    return kept
