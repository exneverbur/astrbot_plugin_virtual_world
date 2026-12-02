"""Orthogonal two-pass sleep consolidation & cold/night dedup policy helpers."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from ..consolidate_jobs import (
    SELF_IDS,
    source_event_to_chat_row,
    window_chat_rows,
)
from ..json_actions import extract_json_object

PASS1_MEMORY_KEYS = frozenset({"memories", "merge", "supersede", "forget", "talk", "notes"})
PASS2_PROFILE_KEYS = frozenset(
    {"facts", "retire_facts", "relations", "digests", "affinity", "trust", "dream"}
)

_PASS1_INSTRUCTION = (
    "\n\n[阶段1·仅整理记忆与谈资]\n"
    "本次只需专注提取和整理 JSON 中的 memories / merge / supersede / forget / talk / notes 字段，"
    "请勿输出 facts / retire_facts / relations / digests / affinity / trust。"
)
_PASS2_INSTRUCTION = (
    "\n\n[阶段2·仅从纯用户发言更新画像并清理完结旧印象]\n"
    "下方记录已过滤 Bot 自身动作与发言，请只输出 JSON 中的 facts / retire_facts / relations / digests / dream"
    "{extra_fields}；请勿输出 memories / merge / supersede / forget / talk。\n"
    "注意对照文末列出的「现有活跃事实与印象」：若对方明确表示某件旧计划/烦心事/待办已经完事、"
    "取消或改变（如牙已治好、项目已结束、改了主意），请在 retire_facts 输出 "
    '{{"fact_id": 编号, "user_id": "QQ号", "reason": "简短原因"}} 让旧事实退场，并同步在 digests 更新其最新印象。'
)


def should_skip_night_affinity(world: Any) -> bool:
    """Return True when cold accounting already settles post-reply affinity."""

    cold = getattr(world, "cold_accounting", None)
    return bool(getattr(cold, "enabled", False))


def should_run_night_trust(world: Any) -> bool:
    """Trust v2 is strictly event-driven; nighttime consolidation never guesses trust from chat."""

    del world
    return False


def filter_pure_user_events(
    event_rows: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Keep only authentic non-self user events for Pass 2 profile extraction."""

    kept: list[dict[str, Any]] = []
    for raw in event_rows or ():
        if not isinstance(raw, Mapping):
            continue
        chat = source_event_to_chat_row(raw)
        if not chat or chat.get("is_self"):
            continue
        uid = str(chat.get("user_id") or "").strip()
        if not uid or uid.lower() in SELF_IDS:
            continue
        kept.append(dict(raw))
    return kept


def strip_disallowed_proposal_fields(
    payload: dict[str, Any],
    *,
    world: Any,
    skipped: list[str] | None = None,
) -> dict[str, Any]:
    """Remove fields already owned by active hot/cold pipelines (prevent double-counting)."""

    if should_skip_night_affinity(world) and payload.get("affinity"):
        payload.pop("affinity", None)
        if isinstance(skipped, list):
            skipped.append("冷路径已启用，夜间整理跳过好感重复结算")
    return payload


def merge_two_pass_payloads(
    pass1: Mapping[str, Any] | None,
    pass2: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Combine Pass 1 (memory) and Pass 2 (profile) JSON objects along orthogonal keys."""

    merged: dict[str, Any] = {}
    if isinstance(pass1, Mapping):
        for key in PASS1_MEMORY_KEYS:
            if key in pass1 and pass1[key]:
                merged[key] = pass1[key]
    if isinstance(pass2, Mapping):
        for key in PASS2_PROFILE_KEYS:
            if key in pass2 and pass2[key]:
                merged[key] = pass2[key]
    return merged


def _active_facts_appendix(
    engine: Any, session_id: str, pure_events: list[dict[str, Any]]
) -> str:
    """Summarize each speaker's active facts (with #id) and digest for Pass 2 retirement."""

    profiles = getattr(engine, "profiles", None)
    if profiles is None:
        return ""
    seen: list[str] = []
    for raw in pure_events:
        chat = source_event_to_chat_row(raw)
        uid = str((chat or {}).get("user_id") or "").strip()
        if uid and uid not in seen and uid.lower() not in SELF_IDS:
            seen.append(uid)
            if len(seen) >= 12:
                break
    lines: list[str] = []
    for uid in seen:
        try:
            view = profiles.view(session_id, uid)
        except Exception:
            view = None
        if view is None:
            continue
        active = [
            f for f in (view.facts or ())
            if str(f.get("status") or "active") == "active" and not bool(f.get("pinned"))
        ]
        if not active and not view.digest:
            continue
        fact_bits = "；".join(
            f"#{int(f.get('id') or 0)}[{f.get('kind') or 'other'}]{str(f.get('text') or '')[:48]}"
            for f in active[:12]
            if int(f.get("id") or 0) > 0
        )
        name = str(view.name or uid)
        lines.append(
            f"- QQ {uid}（{name}）当前印象：{view.digest or '暂无'}；活跃事实：{fact_bits or '无'}"
        )
    if not lines:
        return ""
    return "\n\n## 现有活跃事实与印象（已完事/过期可填入 retire_facts 并刷新 digests）\n" + "\n".join(lines)


async def ask_two_pass_consolidation(
    engine: Any,
    *,
    session_id: str,
    records: list[dict[str, Any]],
    event_rows: list[dict[str, Any]],
    mode: str,
    now: float,
    persona_id: str,
    persona_text: str,
    pending: list[str],
    session_labels: dict[str, str],
    current_node: str,
) -> tuple[dict[str, Any] | None, str]:
    """Run Pass 1 (memories) and Pass 2 (pure-user profiles) and merge into one proposal."""

    sys1, usr1 = engine.consolidator.build_prompt(
        session_id=session_id,
        records=records,
        mode=mode,
        persona_text=persona_text,
        pending=pending,
        session_labels=session_labels,
        current_session=session_id,
        now=now,
        current_node=current_node,
        persona_id=persona_id,
    )
    if not sys1:
        return None, ""
    raw1 = await engine._ask_consolidate(session_id, sys1 + _PASS1_INSTRUCTION, usr1)
    if not raw1:
        return None, ""
    p1 = extract_json_object(raw1)

    pure_events = filter_pure_user_events(event_rows)
    p2: dict[str, Any] | None = None
    raw2 = ""
    if pure_events:
        user_records = window_chat_rows(pure_events)
        sys2, usr2 = engine.consolidator.build_prompt(
            session_id=session_id,
            records=user_records,
            mode=mode,
            persona_text=persona_text,
            pending=[],
            session_labels=session_labels,
            current_session=session_id,
            now=now,
            current_node=current_node,
            persona_id=persona_id,
        )
        if sys2:
            extras = []
            if not should_skip_night_affinity(engine.world):
                extras.append("affinity")
            if should_run_night_trust(engine.world):
                extras.append("trust")
            extra_str = (" / " + " / ".join(extras)) if extras else ""
            usr2_full = usr2 + _active_facts_appendix(engine, session_id, pure_events)
            raw2 = await engine._ask_consolidate(
                session_id, sys2 + _PASS2_INSTRUCTION.format(extra_fields=extra_str), usr2_full
            ) or ""
            p2 = extract_json_object(raw2)

    if not isinstance(p1, dict) and not isinstance(p2, dict):
        return None, raw1
    if not raw2 and isinstance(p1, dict):
        # 兼容单轮测试桩或 Pass 2 瞬时超时的优雅降级
        return dict(p1), raw1
    combined = merge_two_pass_payloads(
        p1 if isinstance(p1, dict) else None,
        p2 if isinstance(p2, dict) else None,
    )
    combined_raw = raw1 if not raw2 else f"[P1] {raw1[:280]}\n[P2] {raw2[:280]}"
    return combined, combined_raw
