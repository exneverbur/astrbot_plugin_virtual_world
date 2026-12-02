"""Bounded background queue indexing newly written memories into ``memory_vectors``."""

from __future__ import annotations

import asyncio
from collections import deque
from types import SimpleNamespace
from typing import Any

from ..engine_components._base import _memory_text_hash
from ..host_log import logger
from ..memory import ACTION_SCENE_PREFIX


def _row_to_vec_item(row: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        id=int(row.get("id") or 0),
        revision=int(row.get("revision") or 0),
        content=str(row.get("content") or ""),
        context=str(row.get("context") or ""),
    )


class MemoryIndexQueue:
    """Debounced O(1)-enqueue queue that embeds new/merged memories off the write hot path."""

    def __init__(self, engine: Any, *, max_pending: int = 256) -> None:
        self._engine = engine
        self._max_pending = max(16, int(max_pending or 256))
        self._pending: deque[int] = deque()
        self._queued: set[int] = set()

    def enqueue(self, memory_id: int) -> None:
        mid = int(memory_id or 0)
        if mid <= 0 or mid in self._queued:
            return
        if len(self._pending) >= self._max_pending:
            dropped = self._pending.popleft()
            self._queued.discard(dropped)
        self._pending.append(mid)
        self._queued.add(mid)

    def pending_count(self) -> int:
        return len(self._pending)

    def _requeue(self, ids: list[int]) -> None:
        for mid in reversed(ids):
            if mid > 0 and mid not in self._queued and len(self._pending) < self._max_pending:
                self._pending.appendleft(mid)
                self._queued.add(mid)

    async def drain(self, *, limit: int = 32, timeout: float = 10.0) -> int:
        if not self._pending:
            return 0
        eng = self._engine
        if not callable(getattr(eng, "_memory_semantic_ready", None)) or not eng._memory_semantic_ready():
            return 0
        runtime = getattr(eng, "embedding_runtime", None)
        queue = getattr(eng, "topic_index_queue", None)
        space = getattr(queue, "space", None)
        if runtime is None or space is None:
            return 0
        provider = str(
            getattr(queue, "provider_id", "") or getattr(runtime, "provider_id", "") or ""
        )
        fingerprint = str(getattr(space, "fingerprint", "") or "")
        if not provider or not fingerprint:
            return 0

        batch_ids: list[int] = []
        cap = max(1, int(limit or 32))
        while self._pending and len(batch_ids) < cap:
            mid = self._pending.popleft()
            self._queued.discard(mid)
            batch_ids.append(mid)
        if not batch_ids:
            return 0

        try:
            rows = await eng._memory_db_call("get_memories_by_ids", batch_ids) or []
            active_items: list[SimpleNamespace] = []
            for row in rows:
                if str(row.get("status") or "active") != "active":
                    continue
                content = str(row.get("content") or "").strip()
                if not content or content.startswith(ACTION_SCENE_PREFIX):
                    continue
                active_items.append(_row_to_vec_item(row))
            if not active_items:
                return 0

            cached = await eng._memory_vectors_cached(
                [item.id for item in active_items], provider, fingerprint
            )
            missing: list[SimpleNamespace] = []
            texts: list[str] = []
            for item in active_items:
                vtext = eng._memory_vector_text(item)
                thash = _memory_text_hash(vtext)
                hit = cached.get(item.id)
                if hit and hit[0] == thash and hit[1]:
                    continue
                missing.append(item)
                texts.append(vtext)
            if not missing:
                return 0

            batch = await asyncio.wait_for(
                runtime.embed(texts, provider_id=provider, space=space),
                timeout=max(1.0, float(timeout or 10.0)),
            )
            vectors = list(getattr(batch, "vectors", ()) or ())
            if not getattr(batch, "ok", False) or len(vectors) != len(missing):
                self._requeue([item.id for item in missing])
                return 0
            pairs = [(item, list(vec)) for item, vec in zip(missing, vectors)]
            stored = await eng._memory_vectors_store(pairs, provider, fingerprint)
            return len(pairs) if stored else 0
        except Exception as exc:
            logger.debug("异步记忆向量索引失败（稍后重试）：%s", exc)
            self._requeue(batch_ids)
            return 0
