"""Dual-path semantic rerank + 2-hop rubber-band associative memory recall."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable
from dataclasses import is_dataclass, replace
from datetime import datetime
from typing import Any

from ..engine_components._base import _memory_text_hash
from ..host_log import logger
from ..memory import ACTION_SCENE_PREFIX
from .timeline_render import (
    _default_stamp,
    cluster_and_order_memories,
    cosine,
    render_memory_timeline,
)

_DEFAULT_TIMEOUT = 2.0
_RECENCY_HALF_LIFE_DAYS = 45.0
_RECENCY_FLOOR = 0.15
_SELF_IDS = frozenset({"__self__", "self", "bot", "solis"})
_RECALL_TRACE_MAX = 80
_EMPTY_MEMORY_PROMPT = "（这附近还没有什么特别让你想起的事）"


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


def _trace_store(engine: Any) -> deque[dict[str, Any]] | None:
    if engine is None:
        return None
    buf = getattr(engine, "_memory_recall_traces", None)
    if not isinstance(buf, deque):
        buf = deque(maxlen=_RECALL_TRACE_MAX)
        try:
            setattr(engine, "_memory_recall_traces", buf)
        except Exception:
            return None
    return buf


def record_recall_trace(engine: Any, trace: dict[str, Any]) -> None:
    """Append a structured recall trace into the engine's in-memory ring buffer."""

    buf = _trace_store(engine)
    if buf is None or not isinstance(trace, dict):
        return
    seq = int(getattr(engine, "_memory_recall_trace_seq", 0) or 0) + 1
    try:
        setattr(engine, "_memory_recall_trace_seq", seq)
    except Exception:
        pass
    entry = dict(trace)
    entry["id"] = seq
    buf.append(entry)


def get_recall_traces(
    engine: Any,
    *,
    session_ids: Iterable[str] | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Return recent recall traces (newest first), optionally filtered by sessions."""

    buf = getattr(engine, "_memory_recall_traces", None)
    if not buf:
        return []
    allowed = {str(s).strip() for s in (session_ids or ()) if str(s or "").strip()}
    cap = max(1, min(int(limit or 30), _RECALL_TRACE_MAX))
    out: list[dict[str, Any]] = []
    for row in reversed(list(buf)):
        if allowed and str(row.get("session_id") or "").strip() not in allowed:
            continue
        out.append(dict(row))
        if len(out) >= cap:
            break
    return out


def clear_recall_traces(
    engine: Any,
    *,
    session_ids: Iterable[str] | None = None,
) -> int:
    """Clear recorded recall traces (all or matching session_ids); returns removed count."""

    buf = getattr(engine, "_memory_recall_traces", None)
    if not buf:
        return 0
    allowed = {str(s).strip() for s in (session_ids or ()) if str(s or "").strip()}
    if not allowed:
        removed = len(buf)
        buf.clear()
        return removed
    kept = [row for row in buf if str(row.get("session_id") or "").strip() not in allowed]
    removed = len(buf) - len(kept)
    buf.clear()
    buf.extend(kept)
    return removed


def _serialize_recall_item(
    item: Any,
    *,
    origin: str = "",
    latest: bool | None = None,
) -> dict[str, Any]:
    mid = int(getattr(item, "id", 0) or 0)
    is_latest = bool(getattr(item, "latest_in_chain", False)) if latest is None else bool(latest)
    return {
        "id": mid,
        "content": str(getattr(item, "content", "") or ""),
        "node_id": str(getattr(item, "node_id", "") or ""),
        "type": str(getattr(item, "memory_type", "") or ""),
        "emotion": str(getattr(item, "emotion", "") or ""),
        "weight": round(float(getattr(item, "weight", 0.0) or 0.0), 4),
        "score": round(float(getattr(item, "score", 0.0) or 0.0), 4),
        "created_at": float(getattr(item, "created_at", 0.0) or 0.0),
        "related_users": [str(u) for u in (getattr(item, "related_users", ()) or ()) if u],
        "status": str(getattr(item, "status", "active") or "active"),
        "tier": str(getattr(item, "tier", "raw") or "raw"),
        "origin": origin,
        "latest_in_chain": is_latest,
    }


def _render_prompt_memory_block(engine: Any, items: list[Any], stamp: float) -> str:
    """Render the exact memory section shown to the main LLM in runtime_context."""

    ordered = sorted(
        list(items or ()), key=lambda m: float(getattr(m, "created_at", 0.0) or 0.0)
    )
    prompts = getattr(engine, "prompts", None)
    stamp_fn = getattr(prompts, "_memory_stamp", None)
    now_dt: datetime | None = None
    if stamp > 0:
        try:
            now_dt = datetime.fromtimestamp(float(stamp))
        except (OSError, OverflowError, ValueError):
            now_dt = None
    lines: list[str] = []
    for item in ordered:
        created = float(getattr(item, "created_at", 0.0) or 0.0)
        if callable(stamp_fn):
            tag = str(stamp_fn(created, now_dt) or "")
        else:
            tag = _default_stamp(created)
        if callable(getattr(item, "render", None)):
            lines.append(item.render(stamp=tag))
        else:
            lines.append(f"- [{tag}] {getattr(item, 'content', '')}")
    body = "\n".join(lines) if lines else _EMPTY_MEMORY_PROMPT
    return (
        "# 这里让你想起（会影响你的情绪和语气，但不一定要说出来；"
        "按时间从早到晚，越靠下的事情发生得越近）：\n"
        f"{body}"
    )


def _build_trace_clusters(
    final_items: list[Any],
    *,
    vectors: dict[int, list[float]] | None,
    origin_map: dict[int, str],
) -> list[list[dict[str, Any]]]:
    if not final_items:
        return []
    clusters = cluster_and_order_memories(
        final_items,
        vectors=vectors or None,
        sim_threshold=0.55,
    )
    out: list[list[dict[str, Any]]] = []
    for grp in clusters:
        grp_rows: list[dict[str, Any]] = []
        for idx, item in enumerate(grp):
            mid = int(getattr(item, "id", 0) or 0)
            is_latest = bool(getattr(item, "latest_in_chain", False)) or (
                len(grp) >= 2 and idx == len(grp) - 1
            )
            grp_rows.append(
                _serialize_recall_item(
                    item,
                    origin=origin_map.get(mid, "path_a"),
                    latest=is_latest,
                )
            )
        out.append(grp_rows)
    return out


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
    source: str = "",
) -> tuple[list[Any], str]:
    """Dual-path anchor retrieval + local 2-hop rubber-band spreading + chronological timeline."""

    stamp = float(now if now is not None else engine._now())
    wanted = max(1, int(limit or 5))
    semantic_ready = bool(engine._memory_semantic_ready())
    idx_q = getattr(engine, "memory_index_queue", None)
    if idx_q is not None and idx_q.pending_count() > 0 and semantic_ready:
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
    path_a_trace = [_serialize_recall_item(m, origin="path_a") for m in base_cands]

    def _finish(
        items: list[Any],
        timeline_text: str,
        *,
        mode: str,
        fallback_reason: str = "",
        pool_size: int | None = None,
        hop1_trace: list[dict[str, Any]] | None = None,
        hop2_trace: list[dict[str, Any]] | None = None,
        hop2_near_miss: list[dict[str, Any]] | None = None,
        origin_map: dict[int, str] | None = None,
        vectors: dict[int, list[float]] | None = None,
    ) -> tuple[list[Any], str]:
        origins = origin_map or {}
        ordered_final = sorted(
            list(items or ()),
            key=lambda m: (
                float(getattr(m, "created_at", 0.0) or 0.0),
                int(getattr(m, "id", 0) or 0),
            ),
        )
        record_recall_trace(
            engine,
            {
                "ts": stamp,
                "session_id": str(session_id or ""),
                "source": str(source or ""),
                "node_id": str(node_id or ""),
                "focus_user": str(focus_user or ""),
                "query": text,
                "limit": wanted,
                "semantic_ready": semantic_ready,
                "mode": mode,
                "fallback_reason": fallback_reason,
                "pool_size": len(base_cands) if pool_size is None else int(pool_size),
                "path_a": path_a_trace,
                "hop1": list(hop1_trace or ()),
                "hop2": list(hop2_trace or ()),
                "hop2_near_miss": list(hop2_near_miss or ()),
                "clusters": _build_trace_clusters(
                    ordered_final, vectors=vectors, origin_map=origins
                ),
                "final_items": [
                    _serialize_recall_item(
                        m,
                        origin=origins.get(int(getattr(m, "id", 0) or 0), "path_a"),
                    )
                    for m in ordered_final
                ],
                "timeline_text": timeline_text,
                "prompt_text": _render_prompt_memory_block(engine, ordered_final, stamp),
            },
        )
        return items, timeline_text

    if not text or not semantic_ready:
        flat, tl = render_memory_timeline(base_cands[:wanted], now=stamp)
        reason = "empty_query" if not text else "semantic_not_ready"
        return _finish(flat, tl, mode="sql_only", fallback_reason=reason)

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
            return _finish([], "", mode="empty_scope", pool_size=0)

        query_vec, vec_map = await _fetch_vectors(engine, scope_items, query=text)
        if not query_vec or not vec_map:
            flat, tl = render_memory_timeline(base_cands[:wanted], now=stamp)
            return _finish(
                flat,
                tl,
                mode="sql_only",
                fallback_reason="embedding_unavailable",
                pool_size=len(scope_items),
            )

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
        hop1_parts: dict[int, tuple[float, float, float, float]] = {}
        for m in hop1_pool:
            mid = int(getattr(m, "id", 0) or 0)
            age_days = max(0.0, (stamp - float(getattr(m, "created_at", stamp) or stamp)) / 86400.0)
            recency = max(_RECENCY_FLOOR, 0.5 ** (age_days / _RECENCY_HALF_LIFE_DAYS))
            in_node = 1.0 if (node_id and getattr(m, "node_id", "") == node_id) else 0.0
            users = set(getattr(m, "related_users", ()) or ()) | set(getattr(m, "participants", ()) or ())
            in_user = 1.0 if (focus_user and focus_user in users) else 0.0
            ctx_bonus = 0.5 * in_node + 0.5 * in_user
            w_val = min(1.0, float(getattr(m, "weight", 0.5) or 0.5))
            sq = max(0.0, sim_q.get(mid, 0.0))
            hop1_parts[mid] = (sim_q.get(mid, 0.0), recency, w_val, ctx_bonus)
            hop1_scores[mid] = (
                0.72 * sq
                + 0.14 * recency
                + 0.08 * w_val
                + 0.06 * ctx_bonus
            )

        hop1_sorted = sorted(hop1_pool, key=lambda m: hop1_scores.get(int(m.id), 0.0), reverse=True)
        seeds = [m for m in hop1_sorted if sim_q.get(int(m.id), 0.0) >= 0.38][: min(wanted, 3)]
        seed_ids = {int(m.id) for m in seeds}

        hop1_trace = []
        for m in hop1_sorted[:20]:
            mid = int(getattr(m, "id", 0) or 0)
            sq_raw, rec, wv, cb = hop1_parts.get(mid, (0.0, 0.0, 0.0, 0.0))
            hop1_trace.append(
                {
                    "id": mid,
                    "content": str(getattr(m, "content", "") or ""),
                    "sim_q": round(float(sq_raw), 4),
                    "recency": round(float(rec), 4),
                    "weight": round(float(wv), 4),
                    "ctx_bonus": round(float(cb), 4),
                    "hop1_score": round(float(hop1_scores.get(mid, 0.0)), 4),
                    "in_path_a": mid in base_ids,
                    "passed_threshold": sq_raw >= 0.38,
                    "is_seed": mid in seed_ids,
                    "created_at": float(getattr(m, "created_at", 0.0) or 0.0),
                }
            )

        # Hop 1 semantic anchors + Hop 2 local 0-API rubber-band spreading activation
        picked: dict[int, tuple[float, Any]] = {}
        origin_map: dict[int, str] = {}
        for m in hop1_sorted:
            mid = int(m.id)
            if sim_q.get(mid, 0.0) >= 0.38:
                picked[mid] = (hop1_scores[mid], _with_score(m, hop1_scores[mid] + 1.0))
                origin_map[mid] = "hop1"

        hop2_trace: list[dict[str, Any]] = []
        near_miss_map: dict[int, dict[str, Any]] = {}
        for seed in seeds:
            sid_num = int(seed.id)
            s_vec = vec_map.get(sid_num)
            if not s_vec:
                continue
            seed_content = str(getattr(seed, "content", "") or "")
            for cand in scope_items:
                cid = int(cand.id)
                if cid in picked:
                    continue
                c_vec = vec_map.get(cid)
                q_sim = sim_q.get(cid, 0.0)
                if not c_vec:
                    continue
                s_sim = cosine(c_vec, s_vec)
                if q_sim < 0.35 or s_sim < 0.55:
                    if q_sim >= 0.20 and s_sim >= 0.40:
                        reason = "s_sim<0.55" if q_sim >= 0.35 else ("q_sim<0.35" if s_sim >= 0.55 else "q_sim<0.35 & s_sim<0.55")
                        cand_score = 0.60 * s_sim + 0.40 * q_sim
                        prev = near_miss_map.get(cid)
                        if prev is None or cand_score > prev["assoc_score"]:
                            near_miss_map[cid] = {
                                "seed_id": sid_num,
                                "seed_content": seed_content,
                                "target_id": cid,
                                "target_content": str(getattr(cand, "content", "") or ""),
                                "s_sim": round(float(s_sim), 4),
                                "q_sim": round(float(q_sim), 4),
                                "assoc_score": round(float(cand_score), 4),
                                "reason": reason,
                            }
                    continue
                assoc_score = 0.60 * s_sim + 0.40 * q_sim
                picked[cid] = (assoc_score, _with_score(cand, assoc_score + 1.0))
                origin_map[cid] = "hop2"
                hop2_trace.append(
                    {
                        "seed_id": sid_num,
                        "seed_content": seed_content,
                        "target_id": cid,
                        "target_content": str(getattr(cand, "content", "") or ""),
                        "s_sim": round(float(s_sim), 4),
                        "q_sim": round(float(q_sim), 4),
                        "assoc_score": round(float(assoc_score), 4),
                        "created_at": float(getattr(cand, "created_at", 0.0) or 0.0),
                    }
                )

        near_misses = sorted(
            near_miss_map.values(),
            key=lambda row: row["assoc_score"],
            reverse=True,
        )[:6]

        semantic_items = [
            pair[1] for pair in sorted(picked.values(), key=lambda pair: pair[0], reverse=True)
        ][:wanted]
        selected_ids = {int(m.id) for m in semantic_items}
        final_items = list(semantic_items)
        for m in base_cands:
            if len(final_items) >= wanted:
                break
            mid = int(m.id)
            if mid not in selected_ids:
                selected_ids.add(mid)
                origin_map[mid] = "path_a"
                final_items.append(m)
        flat, tl = render_memory_timeline(final_items, vectors=vec_map, now=stamp, sim_threshold=0.55)
        return _finish(
            flat,
            tl,
            mode="assoc_2hop",
            pool_size=len(scope_items),
            hop1_trace=hop1_trace,
            hop2_trace=hop2_trace,
            hop2_near_miss=near_misses,
            origin_map=origin_map,
            vectors=vec_map,
        )
    except Exception as exc:
        engine._log_throttled("debug", "memory:assoc", f"2跳关联召回降级为路径A：{exc}")
        flat, tl = render_memory_timeline(base_cands[:wanted], now=stamp)
        return _finish(
            flat,
            tl,
            mode="fallback",
            fallback_reason=str(exc),
        )
