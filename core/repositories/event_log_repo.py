"""Repository module: event_log_repo."""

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
from ._base import _int_or

_EVENT_LOG_TOOL_CALL_ID_COLUMN = "tool_call_id"


def _migrate_event_log_tool_call_id(conn: sqlite3.Connection) -> None:
    """给 ``event_log`` 补 ``tool_call_id`` 列与索引（可重复调用）。

    空库（表还没建）、老库（没有这一列）、已经迁移过的库都能跑；既有数据一行不动。
    只加列与索引，不写任何数据。
    """

    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(event_log)")
    }
    if columns and _EVENT_LOG_TOOL_CALL_ID_COLUMN not in columns:
        conn.execute(
            "ALTER TABLE event_log ADD COLUMN tool_call_id TEXT NOT NULL DEFAULT ''"
        )
    if columns:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_event_tool_call ON event_log (tool_call_id)"
        )
    conn.commit()


_EVENT_LOG_ORIGIN_SESSION_COLUMN = "origin_session"


def _migrate_event_log_origin_session(conn: sqlite3.Connection) -> None:
    """给 ``event_log`` 补 ``origin_session`` 列（可重复调用）。

    空库（表还没建）、老库（没有这一列）、已经迁移过的库都能跑；既有数据一行不动。
    只加列，不写任何数据、不建索引。
    """

    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(event_log)")
    }
    if columns and _EVENT_LOG_ORIGIN_SESSION_COLUMN not in columns:
        conn.execute(
            "ALTER TABLE event_log ADD COLUMN origin_session TEXT NOT NULL DEFAULT ''"
        )
    conn.commit()


def prune_orphan_events(
    conn: sqlite3.Connection, *, before: float, limit: int = 1000
) -> int:
    """清掉**没有会话归属**（``session_id = ''``）且早于 ``before`` 的事件行，返回删了几条。

    为什么需要它（B1 收尾第 3 条）：``prune_session_events`` 是按会话裁的，会话为空就
    直接返回 0；而**页面级操作**（管理员在表情包页上传图，失败时那条 ``media_cache``）
    没有会话可写，于是那些行既不参与会话裁剪、也没有别的清理路径——会一直堆着。
    这里给它们一个按时间的出口（和会话级裁剪是**两个池子**，互不影响）。

    ``before`` 是 epoch 秒；``<= 0`` 或非数（NaN）直接返回 0、**一行不删**（调用方算不出
    截止时刻时不许清库）。``limit`` 夹在 1..10000，只删最老的那么多条——一次别把库按住
    太久（下一轮再接着删）。
    """

    try:
        cutoff = float(before)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(cutoff) or cutoff <= 0:
        return 0
    wanted = max(1, min(10000, _int_or(limit, 1000)))
    removed = int(
        conn.execute(
            "DELETE FROM event_log WHERE id IN ("
            " SELECT id FROM event_log WHERE session_id = '' AND created_at < ?"
            " ORDER BY id ASC LIMIT ?)",
            (cutoff, wanted),
        ).rowcount
        or 0
    )
    conn.commit()
    return removed


class EventLogRepository(RepoComponent):
    """Domain repository for event_log_repo."""

    TOOL_RECEIPT_EVENT_TYPE = "tool_receipt"

    TOOL_RECEIPT_KEEP_DIVISOR = 10

    TOOL_RECEIPT_KEEP_MIN = 50

    def delete_events_by_ids(self, ids: list[int]) -> int:
        """按 id 批量删除事件日志。返回删除条数。"""

        clean = [int(item) for item in (ids or [])]
        if not clean:
            return 0
        placeholders = ",".join("?" * len(clean))
        cursor = self._execute(
            f"DELETE FROM event_log WHERE id IN ({placeholders})", clean
        )
        return int(cursor.rowcount or 0)

    def clear_events(self, session_id: str | None = None) -> int:
        """清空事件日志（可按会话）。返回删除条数。"""

        if session_id:
            cursor = self._execute(
                "DELETE FROM event_log WHERE session_id = ?", (session_id,)
            )
        else:
            cursor = self._execute("DELETE FROM event_log")
        return int(cursor.rowcount or 0)

    def add_event(
        self,
        *,
        session_id: str,
        persona_id: str = "",
        world_time: int = 0,
        event_type: str,
        detail: dict[str, Any] | None = None,
        tool_call_id: str = "",
        origin_session: str = "",
    ) -> int:
        """写一条事件。

        ``tool_call_id`` 是给工具调用回执用的串联列（E1 加）：**默认空串**，
        所以老的调用方逐字节不变；只有工具那条权威边界会填。

        ``origin_session`` 是"这条事件由哪个会话（umo）触发"的来源列：``session_id``
        记的是状态键（同组会话共用主会话那一行），所以只看它无法追溯来源。
        同样是**默认空串**，老的调用方与老数据逐字节不变。
        """

        cursor = self._execute(
            "INSERT INTO event_log (session_id, persona_id, world_time, event_type, detail, "
            "created_at, tool_call_id, origin_session) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                persona_id,
                int(world_time),
                event_type,
                json.dumps(detail or {}, ensure_ascii=False),
                time.time(),
                str(tool_call_id or ""),
                str(origin_session or ""),
            ),
        )
        return int(cursor.lastrowid or 0)

    def trim_events_before(self, *, before: float) -> int:
        """按**时间**裁 ``event_log``：删 ``created_at < before`` 的行。"""

        cursor = self._execute("DELETE FROM event_log WHERE created_at < ?", (float(before),))
        return int(cursor.rowcount or 0)

    def query_events(
        self,
        *,
        session_id: str | None = None,
        limit: int = 100,
        event_type: str | None = None,
        keyword: str | None = None,
        before_id: int | None = None,
        after_id: int | None = None,
        tool_call_id: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM event_log WHERE 1 = 1"
        params: list[Any] = []
        if session_id:
            sql += " AND session_id = ?"
            params.append(session_id)
        if event_type:
            sql += " AND event_type = ?"
            params.append(event_type)
        if tool_call_id:
            # 按工具调用 id 取那一条（或者它那一串）：E1 的串联列
            sql += " AND tool_call_id = ?"
            params.append(str(tool_call_id))
        if keyword:
            sql += " AND detail LIKE ?"
            params.append(f"%{keyword}%")
        if before_id:
            sql += " AND id < ?"
            params.append(int(before_id))
        if after_id is not None:
            sql += " AND id > ?"
            params.append(int(after_id))
        if after_id is not None and not before_id:
            sql += " ORDER BY id ASC LIMIT ?"
        else:
            sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        rows = self._query(sql, params)
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["detail"] = json.loads(item.get("detail") or "{}")
            except json.JSONDecodeError:
                item["detail"] = {}
            result.append(item)
        return result

    def count_events_since(
        self,
        *,
        event_type: str,
        since: float,
        session_id: str | None = None,
    ) -> int:
        """某类事件在 ``since``（epoch 秒）之后有几条（用户 m30450：主动私聊的日限额）。

        用 ``created_at``（墙上时间）而不是世界时钟：配额是"一天最多几次"这种
        真实时间口径，跟世界时钟压缩多少无关。
        """

        sql = "SELECT COUNT(*) AS n FROM event_log WHERE event_type = ? AND created_at >= ?"
        params: list[Any] = [str(event_type), float(since)]
        if session_id:
            sql += " AND session_id = ?"
            params.append(str(session_id))
        row = self._query(sql, params)
        try:
            return int(row[0]["n"] if row else 0)
        except (KeyError, IndexError, TypeError, ValueError):
            return 0

    def list_agent_runs(
        self,
        *,
        session_id: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
        only_failed: bool = False,
    ) -> list[dict[str, Any]]:
        """取最近几次工具调用（倒序），不传 ``session_id`` 就是全部会话。

        ``only_failed`` 用 ``detail NOT LIKE '%"status": "ok"%'`` 判：与
        :meth:`query_events` 的 ``keyword`` 同一套办法（都对 ``detail`` 做 LIKE），
        代价是不给 ``event_log`` 加列；代价的另一面是"缺 status 字段的行"也会算进去，
        那正好符合"只有 ok 才算成功"（:attr:`ToolResult.ok`）的口径。
        """

        sql = (
            "SELECT id, session_id, world_time, event_type, detail, created_at, tool_call_id"
            " FROM event_log WHERE event_type = ?"
        )
        params: list[Any] = [self.TOOL_RECEIPT_EVENT_TYPE]
        if session_id:
            sql += " AND session_id = ?"
            params.append(str(session_id))
        if before_id:
            sql += " AND id < ?"
            params.append(int(before_id))
        if only_failed:
            sql += " AND detail NOT LIKE ?"
            params.append('%"status": "ok"%')
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        rows = self._query(sql, params)
        result = []
        for row in rows:
            item = dict(row)
            try:
                detail = json.loads(item.get("detail") or "{}")
            except json.JSONDecodeError:
                detail = {}
            item["detail"] = detail if isinstance(detail, dict) else {}
            result.append(item)
        return result

    def prune_events(self, keep_per_session: int = 500) -> None:
        """全局兜底裁剪：只留最新的 N 条（**所有事件类型挤在同一个池子里**）。

        这个池子不分类型：``tool_receipt`` 与普通事件一起计数。它**没有生产调用方**
        ——会话级裁剪走 :meth:`prune_session_events`（引擎每写够 100 条事件调一次），
        这条留着是给手工兜底用的；分池的配额在会话级那条上（见它的 docstring）。

        删除条数不返回：它就是"清到还剩这么多"，调用方也不需要知道删了多少。
        """

        self._execute(
            "DELETE FROM event_log WHERE id NOT IN "
            "(SELECT id FROM event_log ORDER BY id DESC LIMIT ?)",
            (int(keep_per_session) * 50,),
        )

    @classmethod
    def tool_receipt_keep_for(cls, keep: int) -> int:
        """普通事件配额 ``keep`` 对应的回执配额：更小、但有**下限**（不会变成 0）。

        下限的意义：配额再小也总得留着最近几次工具调用的回执，不然对上
        ``tool_result`` 视图这一步立刻就没证据了。
        """

        return max(
            cls.TOOL_RECEIPT_KEEP_MIN,
            max(50, int(keep)) // cls.TOOL_RECEIPT_KEEP_DIVISOR,
        )

    def prune_session_events(
        self, session_id: str, keep: int = 1500, *, receipt_keep: int | None = None
    ) -> int:
        """只保留某个会话最近 N 条事件，防止日志无限增长。返回删除条数。

        **两个池子各算各的**（B1 收尾）：``keep`` 只管 ``tool_receipt`` 之外的普通事件，
        回执由 ``receipt_keep`` 单独管（默认 :meth:`tool_receipt_keep_for`）。这样每轮
        多出来的那两行回执不会削掉普通事件的保留窗口，普通事件也挤不掉回执；这个会话的
        ``event_log`` 因此是**有界**的：至多 ``keep + receipt_keep`` 行（默认 1500+150）。

        裁剪由引擎每写够 100 条事件触发一次（``_emit_event`` 里那个计数），所以触发间隔
        内两个池子都可能短暂超出各自配额几条——超出量跟着"这 100 条里写了什么"走，是软的
        上限，不是无界增长。
        """

        if not session_id:
            return 0
        limit = max(50, int(keep))
        receipts = (
            self.tool_receipt_keep_for(limit)
            if receipt_keep is None
            else max(1, int(receipt_keep))
        )
        # 普通事件：把「回执之外」的裁到 limit 行
        removed = int(
            self._execute(
                "DELETE FROM event_log WHERE session_id = ? AND event_type <> ? AND id NOT IN "
                "(SELECT id FROM event_log WHERE session_id = ? AND event_type <> ? "
                "ORDER BY id DESC LIMIT ?)",
                (
                    session_id,
                    self.TOOL_RECEIPT_EVENT_TYPE,
                    session_id,
                    self.TOOL_RECEIPT_EVENT_TYPE,
                    limit,
                ),
            ).rowcount
            or 0
        )
        # 回执：独立配额，和普通事件互不挤占
        removed += int(
            self._execute(
                "DELETE FROM event_log WHERE session_id = ? AND event_type = ? AND id NOT IN "
                "(SELECT id FROM event_log WHERE session_id = ? AND event_type = ? "
                "ORDER BY id DESC LIMIT ?)",
                (
                    session_id,
                    self.TOOL_RECEIPT_EVENT_TYPE,
                    session_id,
                    self.TOOL_RECEIPT_EVENT_TYPE,
                    receipts,
                ),
            ).rowcount
            or 0
        )
        return removed

    def prune_orphan_events(self, *, before: float, limit: int = 1000) -> int:
        """见模块级 :func:`prune_orphan_events`：清掉**没有会话归属**的旧事件行。

        B1 收尾第 3 条的后半截：`prune_session_events` 是按会话裁的（`session_id` 为空
        直接返回 0），所以"页面级操作"（管理员上传表情包失败那条 `media_cache`）写下的
        无会话行**永远不会被任何一条路径清掉**。这里给它一个按时间的出口。
        """

        with self._lock:
            self._ensure_open()
            return prune_orphan_events(self._conn, before=before, limit=limit)

    def event_types(self, *, session_id: str | None = None) -> list[str]:
        """该会话出现过的所有事件类型（给日志页的筛选下拉用）。"""

        if session_id:
            rows = self._query(
                "SELECT DISTINCT event_type FROM event_log WHERE session_id = ? "
                "ORDER BY event_type",
                (session_id,),
            )
        else:
            rows = self._query("SELECT DISTINCT event_type FROM event_log ORDER BY event_type")
        return [str(row["event_type"]) for row in rows]
