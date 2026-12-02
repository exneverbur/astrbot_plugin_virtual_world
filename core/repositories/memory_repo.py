"""Repository module: memory_repo."""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import sqlite3
import struct
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

from ..source_events import REALITY_REAL
from ..source_events import SCHEMA_VERSION as SOURCE_EVENTS_SCHEMA_VERSION
from ..source_events import Share, SourceEvent, share_id_for
from ..ports import SEND_ACCEPTED, SEND_FAILED, SEND_UNKNOWN
from .. import agent_tasks
from ..commitments import COMMITMENT_TASK_CHARS, clip_task_text
from ..experience import (
    CLAIM_ACTIVE,
    CLAIM_EXPIRED,
    CLAIM_STATUSES,
    EXPERIENCE_SCHEMA_VERSION,
    SOURCE_KINDS,
    PROACTIVE_ACTS,
    COMMUNICATIVE_ACTS,
    SOURCE_KIND_CHAT,
    TOPIC_AVAILABLE,
    TOPIC_DELETED,
    TOPIC_EXPIRED,
    TOPIC_STATUSES,
    ShareClaim,
    Topic,
    claim_id_for,
    is_empty_declaration,
    merge_visibility,
    normalize_visibility,
    visibility_sensitivity,
)
from .. import skills as skill_policy
from ..host_log import logger  # noqa: PLC2701

from ._base import RepoComponent, _db_override
from ._base import _as_int, _run_ddl, pack_vector

MEMORY_VECTOR_COLUMNS = (
    "memory_id",
    "memory_revision",
    "provider_id",
    "space_fingerprint",
    "recipe_version",
    "dim",
    "text_hash",
    "vector",
    "status",
    "persona_id",
    "created_at",
    "updated_at",
)


MEMORY_VECTOR_KEY_COLUMNS = (
    "memory_id",
    "memory_revision",
    "provider_id",
    "space_fingerprint",
    "recipe_version",
)


MEMORY_VECTOR_DEFAULT_STATUS = "ready"


_MEMORY_VECTORS_DDL = f"""
CREATE TABLE IF NOT EXISTS memory_vectors (
    memory_id INTEGER NOT NULL,
    memory_revision INTEGER NOT NULL,
    provider_id TEXT NOT NULL,
    space_fingerprint TEXT NOT NULL,
    recipe_version TEXT NOT NULL,
    dim INTEGER NOT NULL,
    text_hash TEXT NOT NULL,
    vector BLOB NOT NULL,
    status TEXT NOT NULL DEFAULT '{MEMORY_VECTOR_DEFAULT_STATUS}',
    persona_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (memory_id, memory_revision, provider_id, space_fingerprint, recipe_version)
);
CREATE INDEX IF NOT EXISTS idx_memory_vectors_space
    ON memory_vectors (provider_id, space_fingerprint, status);
"""


def _migrate_memory_vectors(conn: sqlite3.Connection) -> None:
    """建 ``memory_vectors`` 表与 ``idx_memory_vectors_space`` 索引（可重复调用）。

    空库 / 旧库 / 已迁移库都能跑；失败整体回滚后抛出去，不静默降级。
    """

    _run_ddl(conn, _MEMORY_VECTORS_DDL)


def upsert_memory_vector(
    conn: sqlite3.Connection,
    *,
    memory_id: int,
    memory_revision: int,
    provider_id: str,
    recipe_version: str,
    space_fingerprint: str,
    dim: int,
    text_hash: str,
    vector: Iterable[float],
    status: str = MEMORY_VECTOR_DEFAULT_STATUS,
    persona_id: str = "",
    now: float = 0.0,
) -> bool:
    """写一行记忆向量（同一五列主键则覆盖 dim / text_hash / vector / status / updated_at）。

    返回 True 表示确实落了盘；``vector`` 走 :func:`pack_vector`，坏输入抛 ValueError。
    """

    if not provider_id or not space_fingerprint or not recipe_version:
        raise ValueError("memory vector needs provider / space / recipe")
    blob = pack_vector(vector)
    stamp = float(now or time.time())
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO memory_vectors (
                    memory_id, memory_revision, provider_id, space_fingerprint,
                    recipe_version, dim, text_hash, vector, status, persona_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (memory_id, memory_revision, provider_id, space_fingerprint,
                             recipe_version) DO UPDATE SET
                    dim = excluded.dim,
                    text_hash = excluded.text_hash,
                    vector = excluded.vector,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    int(memory_id),
                    int(memory_revision),
                    provider_id,
                    space_fingerprint,
                    recipe_version,
                    int(dim),
                    text_hash,
                    blob,
                    status,
                    persona_id,
                    stamp,
                    stamp,
                ),
            )
    except sqlite3.Error:
        return False
    return True


def list_memory_vectors_for(
    conn: sqlite3.Connection,
    memory_ids: Iterable[int],
    *,
    provider_id: str,
    space_fingerprint: str,
    recipe_version: str,
) -> list[dict[str, Any]]:
    """按记忆 id 批量取向量行（只取同一个空间 / 配方的，别的空间一概不碰）。"""

    ids = [int(value) for value in memory_ids]
    if not ids:
        return []
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"""
        SELECT memory_id, memory_revision, dim, text_hash, vector, status
        FROM memory_vectors
        WHERE provider_id = ? AND space_fingerprint = ? AND recipe_version = ?
          AND memory_id IN ({placeholders})
        """,
        [provider_id, space_fingerprint, recipe_version, *ids],
    ).fetchall()
    return [
        {
            "memory_id": row[0],
            "memory_revision": row[1],
            "dim": row[2],
            "text_hash": row[3],
            "vector": row[4],
            "status": row[5],
        }
        for row in rows
    ]


def count_memory_vectors(
    conn: sqlite3.Connection,
    *,
    provider_id: str = "",
    space_fingerprint: str = "",
) -> int:
    """数向量行：给了 provider/space 就只数那一格，都不给数全表。"""

    clauses = []
    params: list[Any] = []
    if provider_id:
        clauses.append("provider_id = ?")
        params.append(provider_id)
    if space_fingerprint:
        clauses.append("space_fingerprint = ?")
        params.append(space_fingerprint)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    row = conn.execute(f"SELECT COUNT(*) FROM memory_vectors{where}", params).fetchone()
    return int(row[0] or 0) if row else 0


def delete_memory_vectors_for_space(
    conn: sqlite3.Connection,
    *,
    provider_id: str,
    space_fingerprint: str,
) -> int:
    """清掉「某一个向量空间」的全部记忆向量行（换模型后清旧缓存用），返回条数。"""

    with conn:
        cursor = conn.execute(
            "DELETE FROM memory_vectors WHERE provider_id = ? AND space_fingerprint = ?",
            [provider_id, space_fingerprint],
        )
    return int(cursor.rowcount or 0)


def delete_memory_vectors_not_in_space(
    conn: sqlite3.Connection,
    *,
    provider_id: str,
    space_fingerprint: str,
) -> int:
    """清掉「不属于当前空间」的全部记忆向量行（一键重建 = 只清别的空间）。"""

    with conn:
        cursor = conn.execute(
            "DELETE FROM memory_vectors WHERE NOT (provider_id = ? AND space_fingerprint = ?)",
            [provider_id, space_fingerprint],
        )
    return int(cursor.rowcount or 0)


_MEMORY_RETENTION_COLUMNS = (
    ("occurrence", "ALTER TABLE node_memory ADD COLUMN occurrence INTEGER NOT NULL DEFAULT 0"),
)


_MEMORY_RETENTION_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_session_created ON node_memory (session_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_session_weight ON node_memory (session_id, weight)",
)


def _migrate_memory_retention(conn: sqlite3.Connection) -> None:
    """给 ``node_memory`` 补 ``occurrence`` 列与两条保留策略索引（可重复调用）。

    空库（表还没建）、老库（没有这一列）、已经迁移过的库都能跑；既有数据一行不动，
    权重/时间都不改写。
    """

    columns = {row["name"] for row in conn.execute("PRAGMA table_info(node_memory)")}
    if not columns:
        return
    for name, ddl in _MEMORY_RETENTION_COLUMNS:
        if name not in columns:
            conn.execute(ddl)
    for ddl in _MEMORY_RETENTION_INDEXES:
        conn.execute(ddl)
    conn.commit()


_MEMORY_SUPERSEDE_COLUMNS = (
    ("status", "ALTER TABLE node_memory ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"),
    (
        "superseded_by",
        "ALTER TABLE node_memory ADD COLUMN superseded_by TEXT NOT NULL DEFAULT ''",
    ),
    (
        "superseded_at",
        "ALTER TABLE node_memory ADD COLUMN superseded_at REAL NOT NULL DEFAULT 0",
    ),
)


_MEMORY_SUPERSEDE_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_memory_status ON node_memory (status)",
)


_FACT_SUPERSEDE_COLUMNS = (
    ("status", "ALTER TABLE user_fact ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"),
    (
        "superseded_by",
        "ALTER TABLE user_fact ADD COLUMN superseded_by TEXT NOT NULL DEFAULT ''",
    ),
    (
        "superseded_at",
        "ALTER TABLE user_fact ADD COLUMN superseded_at REAL NOT NULL DEFAULT 0",
    ),
    (
        "expires_at",
        "ALTER TABLE user_fact ADD COLUMN expires_at REAL NOT NULL DEFAULT 0",
    ),
)


_FACT_SUPERSEDE_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_fact_status ON user_fact (status)",
)


def _migrate_memory_supersede(conn: sqlite3.Connection) -> None:
    """给 ``node_memory`` / ``user_fact`` 补 supersede 三列与 ``(status)`` 索引。

    幂等 + fail-soft：``PRAGMA table_info`` 判列，缺才 ``ALTER TABLE``；空库（表还
    没建）直接跳过；任何一步失败只 ``logger.warning``，**绝不把插件挡在启动外**。
    既有数据一行不动——新列的默认值让老行一律 ``status='active'``，行为与升级前一致。
    """

    for table, columns, indexes in (
        ("node_memory", _MEMORY_SUPERSEDE_COLUMNS, _MEMORY_SUPERSEDE_INDEXES),
        ("user_fact", _FACT_SUPERSEDE_COLUMNS, _FACT_SUPERSEDE_INDEXES),
    ):
        try:
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        except sqlite3.Error as exc:  # 迁移只该"尽力而为"，不该挡启动
            logger.warning("记忆作废：读不到 %s 的列，跳过（%s）", table, exc)
            continue
        if not existing:
            continue
        for name, ddl in columns:
            if name in existing:
                continue
            try:
                conn.execute(ddl)
            except sqlite3.Error as exc:
                logger.warning("记忆作废：给 %s 补 %s 失败，跳过（%s）", table, name, exc)
        for ddl in indexes:
            try:
                conn.execute(ddl)
            except sqlite3.Error as exc:
                logger.warning("记忆作废：给 %s 建索引失败，跳过（%s）", table, exc)
    conn.commit()


class MemoryRepository(RepoComponent):
    """Domain repository for memory_repo."""

    def add_memory(
        self,
        *,
        session_id: str,
        persona_id: str,
        scope: str,
        node_id: str,
        content: str,
        memory_type: str = "scene",
        related_users: list[str] | None = None,
        emotion: str = "",
        weight: float = 0.5,
        source: str = "runtime",
        created_at: float | None = None,
        tier: str = "raw",
        context: str = "",
        participants: list[str] | None = None,
        keywords: list[str] | None = None,
        next_review_at: float = 0.0,
        pinned: bool = False,
    ) -> int:
        cursor = self._execute(
            "INSERT INTO node_memory (session_id, persona_id, scope, node_id, content, "
            "type, related_users, emotion, weight, created_at, last_recalled, recall_count, source, "
            "tier, context, participants, keywords, next_review_at, pinned, folded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, 0)",
            (
                session_id,
                persona_id,
                scope,
                node_id,
                content,
                memory_type,
                json.dumps(list(related_users or []), ensure_ascii=False),
                emotion,
                float(weight),
                created_at if created_at is not None else time.time(),
                source,
                str(tier or "raw"),
                str(context or ""),
                json.dumps(list(participants or []), ensure_ascii=False),
                json.dumps(list(keywords or []), ensure_ascii=False),
                float(next_review_at or 0.0),
                1 if pinned else 0,
            ),
        )
        return int(cursor.lastrowid or 0)

    def query_memories(
        self,
        *,
        session_id: str | None = None,
        session_ids: list[str] | None = None,
        persona_id: str | None = None,
        node_id: str | None = None,
        include_empty_node: bool = False,
        scope: str | None = None,
        memory_type: str | None = None,
        min_weight: float | None = None,
        tiers: list[str] | None = None,
        participants: list[str] | None = None,
        due_review_before: float | None = None,
        limit: int = 200,
        order: str = "created_at DESC",
        include_superseded: bool = False,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM node_memory WHERE 1 = 1"
        params: list[Any] = []
        if not include_superseded and getattr(self, "_memory_has_status", False):
            # 默认只用"现在还算数"的记忆：被同主题新说法覆盖掉的旧条目（status=
            # 'superseded'）不再进召回，否则她会把"明天要去体检"和"体检完了"
            # 一起想起来，混着说。老库缺列时（迁移 fail-soft 失败）不过滤，
            # 行为与升级前一致。
            sql += " AND status = 'active'"
        if session_id is not None:
            sql += " AND session_id = ?"
            params.append(session_id)
        if session_ids:
            # 会话组的召回：组里几个会话的记忆一起看（记忆本身还是各存各的）
            marks = ",".join("?" for _ in session_ids)
            sql += f" AND session_id IN ({marks})"
            params.extend([str(item) for item in session_ids])
        if persona_id is not None:
            sql += " AND persona_id = ?"
            params.append(persona_id)
        if node_id is not None:
            if include_empty_node:
                # 空 node_id = 全局记忆（整理/做梦产出的条目就是这个形状）：
                # 节点过滤不能把它挡在外面，否则整批 gist 永远召不回来
                sql += " AND (node_id = ? OR node_id = '')"
                params.append(node_id)
            else:
                sql += " AND node_id = ?"
                params.append(node_id)
        if scope is not None:
            sql += " AND scope = ?"
            params.append(scope)
        if memory_type is not None:
            sql += " AND type = ?"
            params.append(memory_type)
        if min_weight is not None:
            sql += " AND weight >= ?"
            params.append(float(min_weight))
        if tiers:
            marks = ",".join("?" for _ in tiers)
            sql += f" AND tier IN ({marks})"
            params.extend([str(item) for item in tiers])
        if due_review_before is not None:
            sql += " AND next_review_at > 0 AND next_review_at <= ?"
            params.append(float(due_review_before))
        sql += f" ORDER BY {order} LIMIT ?"
        params.append(int(limit))
        rows = [self._memory_row(row) for row in self._query(sql, params)]
        wanted = [str(item) for item in (participants or []) if str(item)]
        if wanted:
            rows = [
                row
                for row in rows
                if any(
                    user in [str(entry) for entry in (row.get("participants") or [])]
                    or user in [str(entry) for entry in (row.get("related_users") or [])]
                    for user in wanted
                )
            ]
        return rows

    def get_memories_by_ids(self, memory_ids: Iterable[int]) -> list[dict[str, Any]]:
        """按 id 批量取记忆行，用于异步向量索引队列精准批处理。"""

        ids: list[int] = []
        for raw in memory_ids or ():
            val = _as_int(raw)
            if val > 0 and val not in ids:
                ids.append(val)
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        rows = self._query(f"SELECT * FROM node_memory WHERE id IN ({marks})", ids)
        return [self._memory_row(row) for row in rows]

    @staticmethod
    def _memory_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        try:
            item["related_users"] = json.loads(item.get("related_users") or "[]")
        except json.JSONDecodeError:
            item["related_users"] = []
        for key in ("participants", "keywords"):
            try:
                item[key] = json.loads(item.get(key) or "[]")
            except json.JSONDecodeError:
                item[key] = []
        item["pinned"] = bool(item.get("pinned"))
        item["tier"] = str(item.get("tier") or "raw")
        # 三列可能不在（迁移 fail-soft 失败的老库）：补默认值，调用方永远拿得到键
        item["status"] = str(item.get("status") or "active")
        item["superseded_by"] = str(item.get("superseded_by") or "")
        try:
            item["superseded_at"] = float(item.get("superseded_at") or 0.0)
        except (TypeError, ValueError):
            item["superseded_at"] = 0.0
        return item

    def update_memory(self, memory_id: int, **fields: Any) -> None:
        if not fields:
            return
        columns: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            columns.append(f"{key} = ?")
            if key in ("related_users", "participants", "keywords") and isinstance(
                value, (list, tuple)
            ):
                # 这三列都是 JSON 数组（跨节点去重合并时要把人名/关键词并起来）
                value = json.dumps(list(value), ensure_ascii=False)
            params.append(value)
        params.append(int(memory_id))
        self._execute(
            f"UPDATE node_memory SET {', '.join(columns)} WHERE id = ?", params
        )

    def supersede_memory(
        self,
        memory_id: int,
        *,
        by: object = "",
        when: float | None = None,
        why: str = "",
        via: str = "rule",
    ) -> bool:
        """把一条记忆标成 ``superseded``：返回是否真的改了一行（已经作废过 = False）。"""

        number = _as_int(memory_id)
        if number <= 0 or not getattr(self, "_memory_has_status", False):
            return False
        stamp = float(when if when is not None else time.time())
        with self._lock:
            row = self._query(
                "SELECT session_id, persona_id, content, status FROM node_memory WHERE id = ?",
                (number,),
            )
            if not row:
                return False
            if str(row[0]["status"] or "active") != "active":
                return False  # 已经作废 / 已被删：幂等，不重复记账
            self._conn.execute(
                "UPDATE node_memory SET status = 'superseded', superseded_by = ?, "
                "superseded_at = ? WHERE id = ? AND status = 'active'",
                (str(by or ""), stamp, number),
            )
            self._conn.commit()
            detail = {
                "old": number,
                "by": _as_int(by),
                "why": str(why or ""),
                "via": str(via or "rule"),
                "text": str(row[0]["content"] or "")[:200],
            }
            self.add_event(
                session_id=str(row[0]["session_id"] or ""),
                persona_id=str(row[0]["persona_id"] or ""),
                event_type="memory_superseded",
                detail=detail,
            )
        return True

    def restore_memory(self, memory_id: int, *, when: float | None = None) -> bool:
        """把一条被覆盖的记忆恢复成 ``active``（手动作废/恢复的另一半）。"""

        number = _as_int(memory_id)
        if number <= 0 or not getattr(self, "_memory_has_status", False):
            return False
        stamp = float(when if when is not None else time.time())
        with self._lock:
            cursor = self._execute(
                "UPDATE node_memory SET status = 'active', superseded_by = '', "
                "superseded_at = 0 WHERE id = ? AND status = 'superseded'",
                (number,),
            )
            self._conn.commit()
            if int(cursor.rowcount or 0) <= 0:
                return False
            self.add_event(
                session_id="",
                event_type="memory_restored",
                detail={"id": number, "at": stamp},
            )
        return True

    def supersede_links(self) -> dict[str, str]:
        """``{旧记忆 id: 覆盖它的新 id}`` 的现成链（整理判环用）。"""

        if not getattr(self, "_memory_has_status", False):
            return {}
        rows = self._query(
            "SELECT id, superseded_by FROM node_memory "
            "WHERE status = 'superseded' AND superseded_by != ''"
        )
        return {
            str(row["id"]): str(row["superseded_by"])
            for row in rows
            if str(row["superseded_by"] or "")
        }

    def memory_supersede_candidates(
        self,
        *,
        session_ids: list[str] | None = None,
        persona_id: str | None = None,
        memory_type: str = "",
        since: float = 0.0,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """写入时判覆盖用的候选：同会话（组）、同人格、同类型、最近 ``since`` 之后、仍 active。"""

        if not getattr(self, "_memory_has_status", False):
            return []
        sql = "SELECT * FROM node_memory WHERE status = 'active'"
        params: list[Any] = []
        if session_ids:
            marks = ",".join("?" for _ in session_ids)
            sql += f" AND session_id IN ({marks})"
            params.extend([str(item) for item in session_ids])
        if persona_id is not None:
            sql += " AND persona_id = ?"
            params.append(str(persona_id))
        if memory_type:
            sql += " AND type = ?"
            params.append(str(memory_type))
        if since > 0:
            sql += " AND created_at >= ?"
            params.append(float(since))
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        return [self._memory_row(row) for row in self._query(sql, params)]

    def mark_recalled(self, ids: list[int], when: float | None = None) -> None:
        """召回 = 提取练习：被想起来的记忆**加强**一点（同时记下时间）。"""

        if not ids:
            return
        stamp = when if when is not None else time.time()
        with self._lock:
            self._conn.executemany(
                "UPDATE node_memory SET last_recalled = ?, recall_count = recall_count + 1, "
                "weight = MIN(1.0, weight + 0.02) "
                "WHERE id = ?",
                [(stamp, int(i)) for i in ids],
            )
            self._conn.commit()

    def find_action_memory(
        self,
        *,
        session_id: str,
        persona_id: str,
        node_id: str,
        content: str,
        since: float,
        scope: str | None = None,
    ) -> dict[str, Any] | None:
        """取「同会话 + 同节点 + 同样一句动作」最近的一条（``created_at >= since``）。

        动作记忆（``在这里{地点}``）每个 tick 都会写一条，同一个人在同一处反复发呆
        会被灌成几十行。引擎拿它做合并：命中就刷新这一行，不再新增。
        """

        sql = (
            "SELECT * FROM node_memory WHERE session_id = ? AND persona_id = ? "
            "AND node_id = ? AND content = ? AND created_at >= ?"
        )
        params: list[Any] = [
            str(session_id),
            str(persona_id or ""),
            str(node_id or ""),
            str(content),
            float(since),
        ]
        if scope is not None:
            sql += " AND scope = ?"
            params.append(str(scope))
        sql += " ORDER BY created_at DESC LIMIT 1"
        rows = self._query(sql, params)
        if not rows:
            return None
        return self._memory_row(rows[0])

    def touch_action_memory(self, memory_id: int, *, when: float | None = None) -> None:
        """刷新一条动作记忆的时间戳并把 ``occurrence`` +1（不新增行、不提权重）。"""

        stamp = float(when if when is not None else time.time())
        self._execute(
            "UPDATE node_memory SET created_at = ?, occurrence = occurrence + 1 WHERE id = ?",
            (stamp, int(memory_id)),
        )

    def fold_memory(self, memory_id: int, *, text: str = "", when: float | None = None) -> None:
        """把一条记忆"折叠"成要点：原文进 ``context``，正文换成更短的要点的。

        遗忘只做这一步，**不删**：她还能看到当时那句话，只是不再占着大段原文。
        """

        row = None
        rows = self._query("SELECT * FROM node_memory WHERE id = ?", (int(memory_id),))
        if rows:
            row = dict(rows[0])
        if row is None:
            return
        stamp = float(when if when is not None else time.time())
        body = " ".join(str(text or "").split()) or str(row.get("content") or "")
        context = str(row.get("context") or "").strip()
        if not context:
            context = str(row.get("content") or "")
        self.update_memory(
            int(memory_id),
            content=body[:200],
            context=context[:600],
            tier="gist",
            folded_at=stamp,
        )

    def delete_memories(
        self,
        *,
        memory_id: int | None = None,
        session_id: str | None = None,
        persona_id: str | None = None,
        user_id: str | None = None,
        node_id: str | None = None,
        topic: str | None = None,
    ) -> int:
        """按条件删除记忆，返回删除条数。

        user_id 按「记忆关联的用户」过滤（related_users），与其它条件取交集，
        这样 /bot forget me 只删与该用户有关的记忆，不会误删整个会话。
        """

        rows = self.query_memories(
            session_id=session_id,
            persona_id=persona_id,
            node_id=node_id,
            limit=100000,
            # 「彻底忘掉」必须连被覆盖的旧说法一起删：否则 /bot forget me 之后，
            # 那些 status='superseded' 的行还留在库里，她一翻旧账又想起来了。
            include_superseded=True,
        )
        if memory_id is not None:
            rows = [row for row in rows if int(row["id"]) == int(memory_id)]
        if topic:
            rows = [row for row in rows if topic in str(row.get("content", ""))]
        if user_id:
            rows = [
                row
                for row in rows
                if user_id in [str(u) for u in row.get("related_users") or []]
            ]
        ids = [int(row["id"]) for row in rows]
        if not ids:
            return 0
        placeholders = ",".join("?" * len(ids))
        self._execute(f"DELETE FROM node_memory WHERE id IN ({placeholders})", ids)
        self._delete_memory_vectors(ids)
        return len(ids)

    def _delete_memory_vectors(self, ids: list[int]) -> None:
        """联动清理孤儿向量（容忍未建向量表的精简旧库）。"""

        clean = [int(item) for item in (ids or []) if int(item) > 0]
        if not clean:
            return
        for start in range(0, len(clean), 400):
            batch = clean[start : start + 400]
            placeholders = ",".join("?" * len(batch))
            try:
                self._execute(
                    f"DELETE FROM memory_vectors WHERE memory_id IN ({placeholders})",
                    batch,
                )
            except sqlite3.OperationalError:
                break

    def delete_memories_by_ids(self, ids: list[int]) -> int:
        """按 id 批量删除记忆（编辑器里多选删除）。返回删除条数。"""

        clean = [int(item) for item in (ids or [])]
        if not clean:
            return 0
        placeholders = ",".join("?" * len(clean))
        cursor = self._execute(
            f"DELETE FROM node_memory WHERE id IN ({placeholders})", clean
        )
        self._delete_memory_vectors(clean)
        return int(cursor.rowcount or 0)

    def clear_memories(self, session_id: str | None = None) -> int:
        """清空记忆（可按会话）。返回删除条数。"""

        if session_id:
            try:
                self._execute(
                    "DELETE FROM memory_vectors WHERE memory_id IN ("
                    "SELECT id FROM node_memory WHERE session_id = ?)",
                    (session_id,),
                )
            except sqlite3.OperationalError:
                pass
            cursor = self._execute(
                "DELETE FROM node_memory WHERE session_id = ?", (session_id,)
            )
        else:
            try:
                self._execute("DELETE FROM memory_vectors")
            except sqlite3.OperationalError:
                pass
            cursor = self._execute("DELETE FROM node_memory")
        return int(cursor.rowcount or 0)

    def memory_stats(
        self, session_id: str | None = None, session_ids: list[str] | None = None
    ) -> dict[str, Any]:
        # 会话组：把组里几个会话的记忆合起来统计
        wanted = [str(item) for item in (session_ids or []) if str(item)]
        if wanted:
            marks = ",".join("?" for _ in wanted)
            where = f"WHERE session_id IN ({marks})"
            params: tuple[Any, ...] = tuple(wanted)
        elif session_id:
            where = "WHERE session_id = ?"
            params = (session_id,)
        else:
            where = ""
            params = ()
        total = self._query(f"SELECT COUNT(*) AS c FROM node_memory {where}", params)[0]["c"]
        by_type = {
            row["type"]: row["c"]
            for row in self._query(
                f"SELECT type, COUNT(*) AS c FROM node_memory {where} GROUP BY type", params
            )
        }
        by_scope = {
            row["scope"]: row["c"]
            for row in self._query(
                f"SELECT scope, COUNT(*) AS c FROM node_memory {where} GROUP BY scope", params
            )
        }
        day_ago = time.time() - 86400
        extra = "AND" if where else "WHERE"
        today_added = self._query(
            f"SELECT COUNT(*) AS c FROM node_memory {where} {extra} created_at >= ?",
            params + (day_ago,),
        )[0]["c"]
        today_recalled = self._query(
            f"SELECT COUNT(*) AS c FROM node_memory {where} {extra} last_recalled >= ?",
            params + (day_ago,),
        )[0]["c"]
        avg = self._query(f"SELECT AVG(weight) AS a FROM node_memory {where}", params)[0]["a"]
        return {
            "total": int(total or 0),
            "by_type": by_type,
            "by_scope": by_scope,
            "today_added": int(today_added or 0),
            "today_recalled": int(today_recalled or 0),
            "avg_weight": round(float(avg or 0.0), 3),
        }

    def decay_memories(
        self,
        *,
        session_id: str,
        half_life_days: float = 30.0,
        floor: float = 0.1,
        idle_days: float = 30.0,
        now: float | None = None,
        limit: int = 5000,
    ) -> int:
        """时间衰减：**只降权重，绝不删除**。

        锚点是 ``last_recalled``（从没被召回过就用 ``created_at``）：距现在不超过
        ``idle_days`` 的记忆一动不动——最近用过的东西不该被罚；超过之后才按
        ``half_life_days`` 半衰，权重**最低停在 floor**。

        和旧实现的两点不同（旧实现低于 floor 且没被召回就直接 DELETE）：
        删除是不可逆的，而她"想不起来"和"这条不在了"是两件事——真删只由容量闸
        （:meth:`core.memory.MemoryEngine._enforce_limit`）按明确的淘汰顺序做，
        衰减只负责把权重压下去。返回权重被改写的条数。
        """

        stamp = float(now if now is not None else time.time())
        rows = self.query_memories(session_id=session_id, limit=limit)
        updated = 0
        for row in rows:
            if bool(row.get("pinned")):
                continue
            anchor = float(row.get("last_recalled") or 0.0) or float(
                row.get("created_at") or 0.0
            )
            idle = max(0.0, (stamp - anchor) / 86400.0)
            if idle <= max(0.1, float(idle_days)):
                continue
            factor = 0.5 ** ((idle - float(idle_days)) / max(0.1, float(half_life_days)))
            new_weight = max(float(floor), float(row["weight"]) * factor)
            if new_weight >= float(row["weight"]):
                continue
            if abs(new_weight - float(row["weight"])) <= 1e-4:
                continue
            self._execute(
                "UPDATE node_memory SET weight = ? WHERE id = ?",
                (new_weight, row["id"]),
            )
            updated += 1
        return updated

    def get_image_caption(
        self, *, fingerprint: str, max_age_seconds: float = 0.0
    ) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT caption, prefix, model, hits, created_at, last_used_at"
            " FROM image_cache WHERE fingerprint = ?",
            (str(fingerprint or ""),),
        )
        if not rows:
            return None
        row = dict(rows[0])
        if max_age_seconds > 0 and time.time() - float(row.get("created_at") or 0) > float(
            max_age_seconds
        ):
            return None
        return row

    def put_image_caption(
        self,
        *,
        fingerprint: str,
        caption: str,
        prefix: str = "",
        model: str = "",
    ) -> None:
        now = time.time()
        self._execute(
            "INSERT INTO image_cache (fingerprint, caption, prefix, model, hits, created_at,"
            " last_used_at) VALUES (?, ?, ?, ?, 0, ?, ?)"
            " ON CONFLICT(fingerprint) DO UPDATE SET caption = excluded.caption,"
            " prefix = excluded.prefix, model = excluded.model, created_at = excluded.created_at",
            (
                str(fingerprint or ""),
                str(caption or ""),
                str(prefix or ""),
                str(model or ""),
                now,
                now,
            ),
        )

    def touch_image_caption(self, *, fingerprint: str) -> None:
        """命中一次：计数 +1，并刷新使用时间（用来做 LRU 与"省了多少次"）。"""

        self._execute(
            "UPDATE image_cache SET hits = hits + 1, last_used_at = ? WHERE fingerprint = ?",
            (time.time(), str(fingerprint or "")),
        )

    def trim_image_cache(self, *, keep: int, max_age_seconds: float = 0.0) -> int:
        limit = max(1, int(keep))
        if max_age_seconds > 0:
            self._execute(
                "DELETE FROM image_cache WHERE created_at < ?",
                (time.time() - float(max_age_seconds),),
            )
        cursor = self._execute(
            "DELETE FROM image_cache WHERE fingerprint NOT IN ("
            " SELECT fingerprint FROM image_cache ORDER BY last_used_at DESC LIMIT ?)",
            (limit,),
        )
        return int(cursor.rowcount or 0)

    def image_cache_stats(self) -> dict[str, Any]:
        rows = self._query(
            "SELECT COUNT(*) AS entries, COALESCE(SUM(hits), 0) AS hits FROM image_cache"
        )
        if not rows:
            return {"entries": 0, "hits": 0}
        return {"entries": int(rows[0]["entries"] or 0), "hits": int(rows[0]["hits"] or 0)}

    def record_image_caption_failures(
        self, fingerprints: list[str], reason: str, ttl_seconds: float
    ) -> int:
        now = time.time()
        keys = [str(item) for item in (fingerprints or []) if str(item)]
        for key in keys:
            self._execute(
                "INSERT INTO image_caption_failure (fingerprint, reason, failed_at)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(fingerprint) DO UPDATE SET reason = excluded.reason,"
                " failed_at = excluded.failed_at",
                (key, str(reason or ""), now),
            )
        # 顺手清掉过期的：这张表只用来挡 TTL 内的重试，不必留历史
        if float(ttl_seconds or 0) > 0:
            self._execute(
                "DELETE FROM image_caption_failure WHERE failed_at < ?",
                (now - float(ttl_seconds),),
            )
        return len(keys)

    def recent_image_caption_failures(
        self, fingerprints: list[str], ttl_seconds: float
    ) -> list[str]:
        keys = [str(item) for item in (fingerprints or []) if str(item)]
        if not keys:
            return []
        placeholders = ",".join("?" for _ in keys)
        floor = time.time() - max(0.0, float(ttl_seconds or 0))
        rows = self._query(
            f"SELECT fingerprint FROM image_caption_failure"
            f" WHERE failed_at >= ? AND fingerprint IN ({placeholders})",
            (floor, *keys),
        )
        return [str(row["fingerprint"]) for row in rows or []]

    def clear_image_caption_failures(self, fingerprints: list[str]) -> int:
        keys = [str(item) for item in (fingerprints or []) if str(item)]
        if not keys:
            return 0
        placeholders = ",".join("?" for _ in keys)
        cursor = self._execute(
            f"DELETE FROM image_caption_failure WHERE fingerprint IN ({placeholders})",
            tuple(keys),
        )
        return int(cursor.rowcount or 0)

    def get_forward_summary(
        self, *, fingerprint: str, max_age_seconds: float = 0.0
    ) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT summary, model, hits, created_at, last_used_at"
            " FROM forward_cache WHERE fingerprint = ?",
            (str(fingerprint or ""),),
        )
        if not rows:
            return None
        row = dict(rows[0])
        if max_age_seconds > 0 and time.time() - float(row.get("created_at") or 0) > float(
            max_age_seconds
        ):
            return None
        return row

    def put_forward_summary(
        self, *, fingerprint: str, summary: str, model: str = ""
    ) -> None:
        now = time.time()
        self._execute(
            "INSERT INTO forward_cache (fingerprint, summary, model, hits, created_at,"
            " last_used_at) VALUES (?, ?, ?, 0, ?, ?)"
            " ON CONFLICT(fingerprint) DO UPDATE SET summary = excluded.summary,"
            " model = excluded.model, created_at = excluded.created_at",
            (str(fingerprint or ""), str(summary or ""), str(model or ""), now, now),
        )

    def touch_forward_summary(self, *, fingerprint: str) -> None:
        """命中一次：计数 +1，并刷新使用时间（用来做 LRU）。"""

        self._execute(
            "UPDATE forward_cache SET hits = hits + 1, last_used_at = ?"
            " WHERE fingerprint = ?",
            (time.time(), str(fingerprint or "")),
        )

    def trim_forward_cache(self, *, keep: int, max_age_seconds: float = 0.0) -> int:
        limit = max(1, int(keep))
        if max_age_seconds > 0:
            self._execute(
                "DELETE FROM forward_cache WHERE created_at < ?",
                (time.time() - float(max_age_seconds),),
            )
        cursor = self._execute(
            "DELETE FROM forward_cache WHERE fingerprint NOT IN ("
            " SELECT fingerprint FROM forward_cache ORDER BY last_used_at DESC LIMIT ?)",
            (limit,),
        )
        return int(cursor.rowcount or 0)

    def upsert_memory_vector(self, **kwargs: Any) -> bool:
        """见模块级 :func:`upsert_memory_vector`：True = 这次真的写进去了。"""

        with self._lock:
            self._ensure_open()
            return upsert_memory_vector(self._conn, **kwargs)

    def list_memory_vectors_for(self, memory_ids: Any, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_memory_vectors_for`（``vector`` 是原始 BLOB）。"""

        with self._lock:
            self._ensure_open()
            return list_memory_vectors_for(self._conn, memory_ids, **kwargs)

    def ensure_memory_vectors(self) -> None:
        """把 ``memory_vectors`` 表补上（幂等）。

        为什么需要它：迁移只在 ``Database`` **打开**的时候跑一遍，而已经跑着的实例
        不会因为插件更新就重开库——于是"新加的表"在这个进程里根本不存在。预热要写
        这张表，所以先补一次（``_run_ddl`` 与迁移共用同一份 DDL）。
        """

        with self._lock:
            self._ensure_open()
            _migrate_memory_vectors(self._conn)

    def count_memory_vectors(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_memory_vectors`（空表 = 0）。"""

        with self._lock:
            self._ensure_open()
            return count_memory_vectors(self._conn, **kwargs)

    def delete_memory_vectors_for_space(self, **kwargs: Any) -> int:
        """见模块级 :func:`delete_memory_vectors_for_space`：返回删掉的向量行数。"""

        with self._lock:
            self._ensure_open()
            return delete_memory_vectors_for_space(self._conn, **kwargs)

    def delete_memory_vectors_not_in_space(self, **kwargs: Any) -> int:
        """见模块级 :func:`delete_memory_vectors_not_in_space`：返回删掉的向量行数。"""

        with self._lock:
            self._ensure_open()
            return delete_memory_vectors_not_in_space(self._conn, **kwargs)
