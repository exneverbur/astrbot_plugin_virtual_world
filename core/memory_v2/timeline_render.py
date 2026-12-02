"""Timeline clustering & chronological rendering for coherent multi-stage recall."""

from __future__ import annotations

import math
from dataclasses import is_dataclass, replace
from datetime import datetime
from typing import Any, Callable, Mapping, Sequence


def cosine(a: Sequence[float] | None, b: Sequence[float] | None) -> float:
    """Safe cosine similarity between two embedding vectors."""

    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        na += fx * fx
        nb += fy * fy
    denom = math.sqrt(na) * math.sqrt(nb)
    return (dot / denom) if denom > 1e-12 else 0.0


def _default_stamp(ts: float) -> str:
    if ts <= 0:
        return ""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%m-%d")
    except (OSError, OverflowError, ValueError):
        return ""


def _is_dream(item: Any) -> bool:
    mtype = str(getattr(item, "memory_type", "") or "").strip().lower()
    content = str(getattr(item, "content", "") or "").strip()
    return mtype == "dream" or content.startswith("做了个梦")


def _mark_latest(item: Any) -> Any:
    if is_dataclass(item) and hasattr(item, "latest_in_chain"):
        return replace(item, latest_in_chain=True)
    try:
        setattr(item, "latest_in_chain", True)
    except Exception:
        pass
    return item


def cluster_and_order_memories(
    memories: list[Any],
    *,
    vectors: Mapping[int, Sequence[float]] | None = None,
    sim_threshold: float = 0.55,
) -> list[list[Any]]:
    """Group related memories (vector similarity or supersede link) and order oldest -> newest."""

    n = len(memories or ())
    if n == 0:
        return []
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    id_to_idx: dict[int, int] = {}
    for i, item in enumerate(memories):
        mid = int(getattr(item, "id", 0) or 0)
        if mid > 0:
            id_to_idx[mid] = i
    for i, item in enumerate(memories):
        sup = str(getattr(item, "superseded_by", "") or "").strip()
        if sup.isdigit() and int(sup) in id_to_idx:
            union(i, id_to_idx[int(sup)])

    vec_map = vectors or {}
    for i in range(n):
        if _is_dream(memories[i]):
            continue
        mi = int(getattr(memories[i], "id", 0) or 0)
        vi = vec_map.get(mi)
        if not vi:
            continue
        for j in range(i + 1, n):
            if _is_dream(memories[j]):
                continue
            mj = int(getattr(memories[j], "id", 0) or 0)
            vj = vec_map.get(mj)
            if vj and cosine(vi, vj) >= sim_threshold:
                union(i, j)

    groups: dict[int, list[Any]] = {}
    for i, item in enumerate(memories):
        groups.setdefault(find(i), []).append(item)

    clusters: list[list[Any]] = []
    for items in groups.values():
        ordered = sorted(
            items,
            key=lambda m: (
                float(getattr(m, "created_at", 0.0) or 0.0),
                int(getattr(m, "id", 0) or 0),
            ),
        )
        clusters.append(ordered)

    clusters.sort(
        key=lambda grp: (
            max(float(getattr(m, "score", 0.0) or 0.0) for m in grp),
            max(float(getattr(m, "created_at", 0.0) or 0.0) for m in grp),
        ),
        reverse=True,
    )
    return clusters


def render_memory_timeline(
    memories: list[Any],
    *,
    vectors: Mapping[int, Sequence[float]] | None = None,
    now: float = 0.0,
    sim_threshold: float = 0.55,
    stamp_fn: Callable[[float], str] | None = None,
) -> tuple[list[Any], str]:
    """Order memories into coherent chronological timelines and mark the latest update."""

    del now
    if not memories:
        return [], ""
    clusters = cluster_and_order_memories(
        memories, vectors=vectors, sim_threshold=sim_threshold
    )
    fmt = stamp_fn or _default_stamp
    flat: list[Any] = []
    lines: list[str] = []
    for grp in clusters:
        if len(grp) >= 2:
            grp = [*grp[:-1], _mark_latest(grp[-1])]
        for item in grp:
            flat.append(item)
            stamp = fmt(float(getattr(item, "created_at", 0.0) or 0.0))
            if callable(getattr(item, "render", None)):
                line = item.render(stamp=stamp)
            else:
                line = f"- [{stamp}] {getattr(item, 'content', '')}"
            lines.append(line)
    return flat, "\n".join(lines)
