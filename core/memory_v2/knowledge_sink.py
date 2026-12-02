"""Unified knowledge-card recall (keyword fast path + semantic synonym fallback)."""

from __future__ import annotations

import asyncio
from typing import Any

from .. import knowledge_card
from .timeline_render import cosine

_SEMANTIC_THRESHOLD = 0.45
_DEFAULT_TIMEOUT = 2.0


async def recall_knowledge_note(engine: Any, text: str, state: Any) -> str:
    """Recall relevant knowledge cards via keyword overlap first, then semantic vector match."""

    config = getattr(engine.world, "knowledge", None)
    if config is None or not bool(getattr(config, "enabled", True)):
        return ""
    query = str(text or "").strip()
    if not query:
        return ""
    session_id = str(getattr(state, "session_id", "") or "")
    now = float(engine._now())
    min_overlap = max(1, int(getattr(config, "min_overlap", 2) or 2))
    limit = max(1, int(getattr(config, "max_cards_in_prompt", 3) or 3))

    cards: list[dict[str, Any]] = []
    keywords = knowledge_card.keywords_for(query)
    if len(keywords) >= min_overlap:
        try:
            cards = list(
                await engine.db.call(
                    "find_knowledge_cards",
                    session_id=session_id,
                    keywords=keywords,
                    limit=limit,
                    min_overlap=min_overlap,
                    now=now,
                )
                or []
            )
        except Exception as exc:  # noqa: BLE001
            engine._log_throttled(
                "warning",
                "knowledge-recall",
                f"知识卡查不出来（下次再试）：{type(exc).__name__}: {exc}",
            )
            return ""

    if len(cards) < limit and _semantic_ready(engine):
        cards = await _augment_semantic_cards(
            engine,
            session_id=session_id,
            query=query,
            existing=cards,
            limit=limit,
            now=now,
        )

    if not cards:
        return ""
    section = knowledge_card.render_section(cards, now=now, max_cards=limit)
    for card in cards[:limit]:
        try:
            await engine.db.call("touch_knowledge_card", int(card.get("id") or 0), now=now)
        except Exception as exc:  # noqa: BLE001
            engine._log("warning", f"知识卡计数没写进去：{type(exc).__name__}: {exc}")
    return section


def _semantic_ready(engine: Any) -> bool:
    checker = getattr(engine, "_memory_semantic_ready", None)
    try:
        return bool(checker()) if callable(checker) else False
    except Exception:
        return False


async def _augment_semantic_cards(
    engine: Any,
    *,
    session_id: str,
    query: str,
    existing: list[dict[str, Any]],
    limit: int,
    now: float,
) -> list[dict[str, Any]]:
    try:
        all_cards = await engine.db.call(
            "list_knowledge_cards", session_id, include_expired=False
        ) or []
    except Exception:
        return existing

    seen_ids = {int(c.get("id") or 0) for c in existing}
    remaining = [
        c for c in all_cards
        if int(c.get("id") or 0) not in seen_ids
        and str(c.get("status") or "active") == "active"
        and (not float(c.get("expires_at") or 0.0) or float(c.get("expires_at") or 0.0) > now)
    ]
    if not remaining:
        return existing

    runtime = getattr(engine, "embedding_runtime", None)
    queue = getattr(engine, "topic_index_queue", None)
    space = getattr(queue, "space", None)
    if runtime is None or space is None:
        return existing
    provider = str(getattr(queue, "provider_id", "") or getattr(runtime, "provider_id", "") or "")
    fingerprint = str(getattr(space, "fingerprint", "") or "")

    cache = getattr(engine, "_knowledge_vec_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        setattr(engine, "_knowledge_vec_cache", cache)

    texts = [query]
    uncached: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for card in remaining:
        key = (
            int(card.get("id") or 0),
            float(card.get("updated_at") or 0.0),
            provider,
            fingerprint,
        )
        if key not in cache:
            uncached.append((key, card))
            subj = str(card.get("subject") or "").strip()
            summ = str(card.get("summary") or "").strip()
            texts.append(f"{subj}：{summ}" if subj else summ)

    timeout = float(
        engine._retrieval_seconds(
            engine._retrieval_config(), "request_timeout_seconds", _DEFAULT_TIMEOUT
        )
    )
    try:
        batch = await asyncio.wait_for(
            runtime.embed(texts, provider_id=provider, space=space), timeout
        )
    except Exception:
        return existing
    vectors = list(getattr(batch, "vectors", ()) or ())
    if not getattr(batch, "ok", False) or len(vectors) != len(texts):
        return existing
    query_vec = list(vectors[0])
    for (key, _card), vec in zip(uncached, vectors[1:]):
        cache[key] = list(vec)

    scored: list[tuple[float, dict[str, Any]]] = []
    for card in remaining:
        key = (
            int(card.get("id") or 0),
            float(card.get("updated_at") or 0.0),
            provider,
            fingerprint,
        )
        cvec = cache.get(key)
        if not cvec:
            continue
        sim = cosine(query_vec, cvec)
        if sim >= _SEMANTIC_THRESHOLD:
            scored.append((sim, card))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    merged = list(existing)
    for _sim, card in scored:
        if len(merged) >= limit:
            break
        merged.append(card)
    return merged
