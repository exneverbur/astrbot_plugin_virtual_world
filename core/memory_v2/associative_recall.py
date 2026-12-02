"""Dual-path semantic rerank + 2-hop rubber-band associative memory recall."""

from __future__ import annotations

import asyncio
from dataclasses import is_dataclass, replace
from typing import Any

from ..engine_components._base import _memory_text_hash
from ..host_log import logger
from ..memory import ACTION_SCENE_PREFIX
from .timeline_render import cosine, render_memory_timeline

_DEFAULT_TIMEOUT = 2.0
_RECENCY_HALF_LIFE_DAYS = 45.0
_RECENCY_FLOOR = 0.15
_SELF_IDS = frozenset({"__self__", "self", "bot", "solis"})


def build_proactive_query(
    recent_chat: Any,
    *,
    extra_text: str = "",
    focus_user: str = "",
    max_chars: int = 240,
) -> tuple[str, str]:
    """Extract a concise semantic recall query and focus user from proactive context."""

    snippets: list[str] = []
    resolved_user = str(focus_user or "").strip()
    if extra_text and str(extra_text).strip():
        snippets.append(" ".join(str(extra_text).split()))
    rows = list(recent_chat or ())
    tail_texts: list[str] = []
    for item in reversed(rows):
        if isinstance(item, dict):
            uid = str(item.get("user_id") or "").strip()
            if bool(item.get("is_self")) or uid.lower() in _SELF_IDS:
                continue
            msg = " ".join(str(item.get("text") or item.get("content") or "").split())
            if msg:
                tail_texts.append(msg)
                if not resolved_user and uid:
                    resolved_user = uid
        elif isinstance(item, str):
            line = " ".join(item.split())
            if line:
                tail_texts.append(line)
        if len(tail_texts) >= 3:
            break
    snippets.extend(reversed(tail_texts))
    query = " ".join(part for part in snippets if part).strip()
    cap = max(32, int(max_chars or 240))
    return (query[:cap].rstrip(), resolved_user)


def _with_score(item: Any, value: float) -> Any:
    if is_dataclass(item) and hasattr(item, "score"):
        return replace(item, score=round(float(value), 4))
    try:
        setattr(item, "score", round(float(value), 4))
    except Exception:
        pass
    return item


async def _fetch_vectors(
    engine: Any, items: list[Any], *, query: str
) -> tuple[list[float] | None, dict[int, list[float]]]:
    runtime = getattr(engine, "embedding_runtime", None)
    queue = getattr(engine, "topic_index_queue", None)
    space = getattr(queue, "space", None)
    if runtime is None or space is None:
        return None, {}
    provider = str(getattr(queue, "provider_id", "") or getattr(runtime, "provider_id", "") or "")
    fingerprint = str(getattr(space, "fingerprint", "") or "")

    ids = [int(getattr(m, "id", 0) or 0) for m in items]
    cached_rows = await engine._memory_vectors_cached(ids, provider, fingerprint)
    cached: dict[int, list[float]] = {}
    for item in items:
        mid = int(getattr(item, "id", 0) or 0)
        if mid in cached_rows:
            thash, vec = cached_rows[mid]
            if vec and thash == _memory_text_hash(engine._memory_vector_text(item)):
                cached[mid] = list(vec)

    texts = [query]
    pending: list[Any] = []
    for item in items:
        mid = int(getattr(item, "id", 0) or 0)
        if mid in cached:
            continue
        pending.append(item)
        texts.append(engine._memory_vector_text(item))

    timeout = float(
        engine._retrieval_seconds(
            engine._retrieval_config(), "request_timeout_seconds", _DEFAULT_TIMEOUT
        )
    )
    batch = await asyncio.wait_for(
        runtime.embed(texts, provider_id=provider, space=space), timeout
    )
    vectors = list(getattr(batch, "vectors", ()) or ())
    if not getattr(batch, "ok", False) or len(vectors) != len(texts):
        return None, {}

    query_vec = list(vectors[0])
    vec_map: dict[int, list[float]] = dict(cached)
    fresh: list[tuple[Any, list[float]]] = []
    for item, vec in zip(pending, vectors[1:]):
        mid = int(getattr(item, "id", 0) or 0)
        vlist = list(vec)
        vec_map[mid] = vlist
        fresh.append((item, vlist))
    if fresh:
        await engine._memory_vectors_store(fresh, provider, fingerprint)
    return query_vec, vec_map


async def _expand_cross_room_pool(engine: Any, rows: list[Any]) -> list[Any]:
    mem_engine = getattr(engine, "memory", None)
    if mem_engine is None or not rows:
        return rows
    first_id = int(getattr(rows[0], "id", 0) or 0)
    if first_id <= 0:
        return rows
    seed_rows = await engine._memory_db_call("get_memories_by_ids", [first_id]) or []
    if not seed_rows:
        return rows
    sid = str(seed_rows[0].get("session_id") or "")
    pid = str(seed_rows[0].get("persona_id") or "")
    if not sid:
        return rows
    raw_rows = await engine._memory_db_call(
        "query_memories",
        session_ids=mem_engine.sessions(sid),
        persona_id=pid,
        limit=200,
    ) or []
    return _scope_recalled_items(engine, rows, raw_rows)


async def rerank_memories(
    engine: Any, memories: list[Any], *, query: str, limit: int
) -> list[Any]:
    """RRF rerank over lexical + cross-room semantic channels, filtering near-zero cosine noise."""

    rows = [m for m in (memories or []) if str(getattr(m, "content", "") or "").strip()]
    fallback = rows[:limit]
    text = str(query or "").strip()
    if not text or len(rows) < 2 or limit <= 0 or not engine._memory_semantic_ready():
        return fallback
    try:
        from ..embedding_index import rank_by_cosine

        pool = await _expand_cross_room_pool(engine, rows)
        query_vec, vec_map = await _fetch_vectors(engine, pool, query=text)
        if not query_vec or len(vec_map) < 2:
            return fallback

        lexical_rank = {int(getattr(m, "id", 0) or 0): i for i, m in enumerate(rows)}
        ranked = rank_by_cosine(
            query_vec,
            [{"topic_id": str(mid), "vector": vec} for mid, vec in vec_map.items()],
            limit=len(vec_map),
        )
        if not ranked:
            return fallback
        semantic_rank = {int(key): idx for idx, (key, _sc) in enumerate(ranked)}
        semantic_score = {int(key): float(sc) for key, sc in ranked}
        k = int(getattr(engine, "MEMORY_SEMANTIC_RRF_K", 60))

        def fused(item: Any) -> tuple[float, float, int]:
            mid = int(getattr(item, "id", 0) or 0)
            sim = semantic_score.get(mid, 0.0)
            lex_part = 1.0 / (k + lexical_rank.get(mid, len(rows)))
            sem_part = (
                (1.0 / (k + semantic_rank[mid]))
                if (mid in semantic_rank and sim > 0.15)
                else 0.0
            )
            return (lex_part + sem_part, sim, -mid)

        ordered = sorted(pool, key=fused, reverse=True)
        return ordered[:limit]
    except Exception as exc:
        engine._log_throttled("debug", "memory:semantic", f"记忆语义重排跳过（沿用原序）：{exc}")
        return fallback


def _scope_recalled_items(
    engine: Any,
    base_cands: list[Any],
    raw_rows: list[dict[str, Any]],
) -> list[Any]:
    by_id: dict[int, Any] = {
        int(getattr(m, "id", 0) or 0): m for m in base_cands if int(getattr(m, "id", 0) or 0) > 0
    }
    out: list[Any] = list(base_cands)
    seen = set(by_id.keys())
    for row in raw_rows or []:
        mid = int(row.get("id") or 0)
        if mid <= 0 or mid in seen:
            continue
        text = str(row.get("content") or "").strip()
        if not text or text.startswith(ACTION_SCENE_PREFIX):
            continue
        seen.add(mid)
        out.append(engine.memory._to_recalled(float(row.get("weight") or 0.5), row))
    return out


async def recall_with_association(
    engine: Any,
    *,
    session_id: str,
    persona_id: str = "",
    node_id: str = "",
    focus_user: str = "",
    query: str = "",
    limit: int = 5,
    exclude_action_scenes: bool = True,
    include_superseded: bool = False,
    now: float | None = None,
) -> tuple[list[Any], str]:
    """Dual-path anchor retrieval + local 2-hop rubber-band spreading + chronological timeline."""

    stamp = float(now if now is not None else engine._now())
    wanted = max(1, int(limit or 5))
    idx_q = getattr(engine, "memory_index_queue", None)
    if idx_q is not None and idx_q.pending_count() > 0 and engine._memory_semantic_ready():
        try:
            await idx_q.drain(limit=32)
        except Exception:
            pass

    pool = engine._memory_semantic_pool(wanted)
    base_cands = engine.memory.recall(
        session_id=session_id,
        persona_id=persona_id,
        node_id=node_id,
        focus_user=focus_user,
        limit=pool,
        exclude_action_scenes=exclude_action_scenes,
        include_superseded=include_superseded,
        now=stamp,
    )
    text = str(query or "").strip()
    if not text or not engine._memory_semantic_ready():
        return render_memory_timeline(base_cands[:wanted], now=stamp)

    try:
        sessions = engine.memory.sessions(session_id)
        raw_rows = await engine._memory_db_call(
            "query_memories",
            session_ids=sessions,
            persona_id=persona_id,
            limit=200,
            include_superseded=include_superseded,
        ) or []
        scope_items = _scope_recalled_items(engine, base_cands, raw_rows)
        if not scope_items:
            return [], ""

        query_vec, vec_map = await _fetch_vectors(engine, scope_items, query=text)
        if not query_vec or not vec_map:
            return render_memory_timeline(base_cands[:wanted], now=stamp)

        sim_q: dict[int, float] = {}
        for item in scope_items:
            mid = int(getattr(item, "id", 0) or 0)
            vec = vec_map.get(mid)
            if vec:
                sim_q[mid] = cosine(vec, query_vec)

        base_ids = {int(getattr(m, "id", 0) or 0) for m in base_cands}
        hop1_pool = [
            m for m in scope_items
            if int(getattr(m, "id", 0) or 0) in base_ids or sim_q.get(int(getattr(m, "id", 0) or 0), 0.0) >= 0.38
        ]
        hop1_scores: dict[int, float] = {}
        for m in hop1_pool:
            mid = int(getattr(m, "id", 0) or 0)
            age_days = max(0.0, (stamp - float(getattr(m, "created_at", stamp) or stamp)) / 86400.0)
            recency = max(_RECENCY_FLOOR, 0.5 ** (age_days / _RECENCY_HALF_LIFE_DAYS))
            in_node = 1.0 if (node_id and getattr(m, "node_id", "") == node_id) else 0.0
            users = set(getattr(m, "related_users", ()) or ()) | set(getattr(m, "participants", ()) or ())
            in_user = 1.0 if (focus_user and focus_user in users) else 0.0
            ctx_bonus = 0.5 * in_node + 0.5 * in_user
            hop1_scores[mid] = (
                0.72 * max(0.0, sim_q.get(mid, 0.0))
                + 0.14 * recency
                + 0.08 * min(1.0, float(getattr(m, "weight", 0.5) or 0.5))
                + 0.06 * ctx_bonus
            )

        hop1_sorted = sorted(hop1_pool, key=lambda m: hop1_scores.get(int(m.id), 0.0), reverse=True)
        seeds = [m for m in hop1_sorted if sim_q.get(int(m.id), 0.0) >= 0.38][: min(wanted, 3)]

        # Hop 1 semantic anchors + Hop 2 local 0-API rubber-band spreading activation
        picked: dict[int, tuple[float, Any]] = {}
        for m in hop1_sorted:
            mid = int(m.id)
            if sim_q.get(mid, 0.0) >= 0.38:
                picked[mid] = (hop1_scores[mid], _with_score(m, hop1_scores[mid] + 1.0))

        for seed in seeds:
            s_vec = vec_map.get(int(seed.id))
            if not s_vec:
                continue
            for cand in scope_items:
                cid = int(cand.id)
                if cid in picked:
                    continue
                c_vec = vec_map.get(cid)
                q_sim = sim_q.get(cid, 0.0)
                if not c_vec or q_sim < 0.35:
                    continue
                s_sim = cosine(c_vec, s_vec)
                if s_sim < 0.55:
                    continue
                assoc_score = 0.60 * s_sim + 0.40 * q_sim
                picked[cid] = (assoc_score, _with_score(cand, assoc_score + 1.0))

        semantic_items = [
            pair[1] for pair in sorted(picked.values(), key=lambda pair: pair[0], reverse=True)
        ][:wanted]
        selected_ids = {int(m.id) for m in semantic_items}
        final_items = list(semantic_items)
        for m in base_cands:
            if len(final_items) >= wanted:
                break
            if int(m.id) not in selected_ids:
                selected_ids.add(int(m.id))
                final_items.append(m)
        return render_memory_timeline(final_items, vectors=vec_map, now=stamp, sim_threshold=0.55)
    except Exception as exc:
        engine._log_throttled("debug", "memory:assoc", f"2跳关联召回降级为路径A：{exc}")
        return render_memory_timeline(base_cands[:wanted], now=stamp)
