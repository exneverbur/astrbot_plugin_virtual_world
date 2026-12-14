"""Repository module: state_kv_repo."""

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
from ._base import _strict_json_object, get_schema_version




class StateKvRepository(RepoComponent):
    """Domain repository for state_kv_repo."""

    def get_state(self, session_id: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT payload FROM world_state WHERE session_id = ?", (session_id,)
        )
        if not rows:
            return None
        try:
            return json.loads(rows[0]["payload"])
        except json.JSONDecodeError:
            return None

    def save_state(
        self, session_id: str, payload: dict[str, Any], updated_at: float | None = None
    ) -> None:
        blob = json.dumps(payload, ensure_ascii=False)
        self._execute(
            "INSERT INTO world_state (session_id, payload, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET payload = excluded.payload, "
            "updated_at = excluded.updated_at",
            (session_id, blob, updated_at if updated_at is not None else time.time()),
        )

    def list_state_ids(self) -> list[str]:
        return [row["session_id"] for row in self._query("SELECT session_id FROM world_state")]

    def delete_state(self, session_id: str) -> None:
        self._execute("DELETE FROM world_state WHERE session_id = ?", (session_id,))

    def add_state_history(
        self,
        *,
        session_id: str,
        world_time: int = 0,
        at: float,
        values: dict[str, Any] | None = None,
    ) -> None:
        """记一帧数值快照。

        每个 tick 一行（默认 1 分钟），一个会话一天 1440 行——为了画"她这几天
        过得怎么样"的曲线，这是最便宜的存法。
        """

        data = dict(values or {})
        self._execute(
            "INSERT INTO state_history (session_id, world_time, at, affect, valence, energy,"
            " loneliness, curiosity, boredom) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                int(world_time),
                float(at),
                self._as_float(data.get("affect"), 0.0),
                self._as_float(data.get("valence"), 0.5),
                self._as_float(data.get("energy"), 0.0),
                self._as_float(data.get("loneliness"), 0.0),
                self._as_float(data.get("curiosity"), 0.0),
                self._as_float(data.get("boredom"), 0.0),
            ),
        )

    def query_state_history(
        self, *, session_id: str, since: float = 0.0, limit: int = 6000
    ) -> list[dict[str, Any]]:
        """按时间正序取一段历史（越靠后越新）。"""

        rows = self._query(
            "SELECT world_time, at, affect, valence, energy, loneliness, curiosity, boredom"
            " FROM state_history WHERE session_id = ? AND at >= ? ORDER BY at ASC LIMIT ?",
            (session_id, float(since), int(limit)),
        )
        return [dict(row) for row in rows]

    def trim_state_history(self, *, session_id: str, keep: int) -> int:
        """只保留最近 N 行。"""

        limit = max(1, int(keep))
        cursor = self._execute(
            "DELETE FROM state_history WHERE session_id = ? AND id NOT IN ("
            " SELECT id FROM state_history WHERE session_id = ? ORDER BY id DESC LIMIT ?)",
            (session_id, session_id, limit),
        )
        return int(cursor.rowcount or 0)

    def trim_state_history_before(self, *, before: float) -> int:
        """按**时间**裁 ``state_history``：删 ``at < before`` 的行，返回删了几行。

        和上面的 ``trim_state_history``（按条数）互补：条数上限管不住"很久以前、
        但总数还没到上限"的那部分，所以 2026-10 事故复盘后补了时间维度。
        """

        cursor = self._execute("DELETE FROM state_history WHERE at < ?", (float(before),))
        return int(cursor.rowcount or 0)

    def ensure_incremental_vacuum(
        self, *, data_dir: str = "", disk_usage: Any = None
    ) -> dict[str, Any]:
        """一次性把库切到 ``auto_vacuum=INCREMENTAL``（备份 + 一次完整 ``VACUUM``）。

        失败只返回 ``{"status": "failed", ...}``，不抛——启动路径要 fail-soft。
        """

        from ..storage_vacuum import ensure_incremental_vacuum

        with self._lock:
            self._ensure_open()
            return ensure_incremental_vacuum(
                self._conn,
                data_dir=data_dir or str(Path(self.path).parent),
                disk_usage=disk_usage,
            )

    def incremental_vacuum(
        self,
        *,
        max_pages: int | None = None,
        deadline_seconds: float | None = None,
    ) -> dict[str, Any]:
        """搬走最多 ``max_pages`` 个空闲页（有 deadline，可中断；返回统计不抛）。"""

        from ..storage_vacuum import (
            DEFAULT_DEADLINE_SECONDS,
            DEFAULT_MAX_PAGES,
            incremental_vacuum,
        )

        with self._lock:
            self._ensure_open()
            return incremental_vacuum(
                self._conn,
                max_pages=DEFAULT_MAX_PAGES if max_pages is None else int(max_pages),
                deadline_seconds=(
                    DEFAULT_DEADLINE_SECONDS
                    if deadline_seconds is None
                    else float(deadline_seconds)
                ),
            )

    def freelist_snapshot(self) -> dict[str, int]:
        """``{"freelist", "page_size", "db_bytes"}``：``/vw status`` 用，只读、不抛。"""

        from ..storage_vacuum import freelist_snapshot

        with self._lock:
            self._ensure_open()
            return freelist_snapshot(self._conn)

    def mark_schedule_fired(
        self, *, session_id: str, schedule_id: str, day_key: str, slot: str = ""
    ) -> bool:
        """记录一次日程触发；同一个「日期 + 时间点」触发过就返回 False。

        ``slot`` 是配置里的时间（``HH:MM``）：把时间也纳入去重键之后，
        「当天改完触发时间」也能正常再触发一次。
        """

        try:
            self._execute(
                "INSERT INTO schedule_fire (session_id, schedule_id, day_key, slot, fired_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, schedule_id, day_key, str(slot or ""), time.time()),
            )
            return True
        except sqlite3.IntegrityError:
            return False

    def schedule_fire_stats(
        self, *, session_id: str, schedule_id: str, day_key: str
    ) -> dict[str, Any]:
        """这条日程「今天」触发了几次、上一次是什么时候（限流闸门用）。

        频率从"一天一条"变成"一天几百条"之后，必须有一道刹车：
        分钟级的日程在 tick 被拖慢、或者她把某件事拖长的时候不该连炸一片。
        """

        rows = self._query(
            "SELECT COUNT(*) AS n, MAX(fired_at) AS last FROM schedule_fire "
            "WHERE session_id = ? AND schedule_id = ? AND day_key = ?",
            (session_id, schedule_id, str(day_key)),
        )
        row = rows[0] if rows else {}
        return {
            "count": int(row.get("n") or 0),
            "last": float(row.get("last") or 0.0),
        }

    def clear_schedule_fires(self, older_than_days: int = 7) -> None:
        self._execute(
            "DELETE FROM schedule_fire WHERE fired_at < ?",
            (time.time() - older_than_days * 86400,),
        )

    def kv_get(self, key: str, default: Any = None) -> Any:
        rows = self._query("SELECT value FROM kv WHERE key = ?", (key,))
        if not rows:
            return default
        try:
            return json.loads(rows[0]["value"])
        except json.JSONDecodeError:
            return default

    @staticmethod
    def _report_event(conn: sqlite3.Connection, key: str, value: dict[str, Any]) -> None:
        """Keep the phase only. Rewriting the outbox binding isn't another transition."""
        phase = value.get('report_status')
        if phase not in ('reviewing', 'delegated', 'pending_delivery', 'fallback_pending', 'accepted',
                         'delivered', 'failed', 'retrying', 'partial', 'blocked', 'unknown'):
            return
        conn.execute(
            "INSERT INTO agent_task_events(task_id,session_id,kind,status,at)"
            " SELECT t.task_id,t.session_id,'report',?,? FROM agent_tasks t"
            " WHERE t.task_id=? AND t.session_id=? AND t.status=? AND ? IS NOT "
            " (SELECT status FROM agent_task_events WHERE task_id=t.task_id AND kind='report'"
            " ORDER BY seq DESC LIMIT 1)",
            (phase, value.get('updated_at') or time.time(), key.split(':', 1)[1],
             value.get('session_id'), value.get('status'), phase),
        )

    def recover_unclaimed_agent_reports(self, now: float) -> None:
        # Only transitions actually witnessed by this version qualify. Do not contact
        # old sessions, rerun a review, or guess whether an external effect happened.
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT t.task_id,t.session_id,t.status FROM agent_tasks t"
                " WHERE t.status IN ('failed','cancelled','succeeded') AND t.session_id<>''"
                " AND NOT EXISTS (SELECT 1 FROM kv WHERE key='agent-terminal-report:' || t.task_id)"
                " AND EXISTS (SELECT 1 FROM agent_task_events e WHERE e.task_id=t.task_id"
                " AND e.session_id=t.session_id AND e.kind='task' AND e.status=t.status)"
            ).fetchall()
            for row in rows:
                key = 'agent-terminal-report:' + row['task_id']
                value = dict(status=row['status'], session_id=row['session_id'], report_status='unknown',
                             reason='missing_review', updated_at=now)
                conn.execute('INSERT INTO kv(key,value,updated_at) VALUES(?,?,?)', (key, json.dumps(value), now))
                self._report_event(conn, key, value)

    def kv_set(self, key: str, value: Any) -> None:
        if key.startswith('agent-terminal-report:') and isinstance(value, dict):
            with self.transaction() as conn:
                conn.execute('INSERT INTO kv(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key)'
                             ' DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                             (key, json.dumps(value, ensure_ascii=False), time.time()))
                self._report_event(conn, key, value)
            return
        self._execute(
            "INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), time.time()),
        )

    def kv_put_if_absent(self, key: str, value: dict[str, Any]) -> dict[str, Any]:
        """Atomic first-write claim; never overwrite or silently repair old facts."""
        if not isinstance(key, str) or not key.strip():
            raise ValueError('nonempty KV claim key required')
        payload = _strict_json_object(value)
        with self.transaction() as conn:
            cursor = conn.execute('INSERT OR IGNORE INTO kv(key,value,updated_at) VALUES(?,?,?)',
                                  (key, payload, time.time()))
            row = conn.execute('SELECT value FROM kv WHERE key=?', (key,)).fetchone()
            if row is None:
                raise RuntimeError('KV claim persistence failed')
            winner = json.loads(row['value'])
            _strict_json_object(winner)
            if cursor.rowcount == 1 and key.startswith('agent-terminal-report:'):
                self._report_event(conn, key, winner)
            return {'created': cursor.rowcount == 1, 'value': winner}

    @staticmethod
    def _report_rows(conn: sqlite3.Connection, *, due_only: bool = False):
        # No JSON1 dependency. GLOB restricts the key range; only scheduled rows
        # need JSON decoding on the periodic path. Recheck types before claiming.
        sql = "SELECT key, value FROM kv WHERE key GLOB 'agent-terminal-report:*'"
        if due_only:
            sql += " AND instr(value, '\"retry_at\"') > 0"
        for row in conn.execute(sql + ' ORDER BY updated_at'):
            try:
                record = json.loads(row['value'])
            except (TypeError, ValueError):
                continue
            if isinstance(record, dict):
                yield row['key'], record

    def claim_agent_report_retry(self, now: float) -> dict[str, Any] | None:
        """BEGIN IMMEDIATE covers selection and claim across engine instances."""
        with self.transaction() as conn:
            for key, record in self._report_rows(conn, due_only=True):
                due, retries = record.get('retry_at'), record.get('retries', 0)
                if (record.get('report_status') != 'failed' or type(due) not in (int, float)
                        or not 0 < due <= now or type(retries) is not int or not 0 <= retries < 2):
                    continue
                record.update(report_status='retrying', updated_at=now, retries=retries + 1)
                record.pop('retry_at')
                conn.execute('UPDATE kv SET value=?, updated_at=? WHERE key=?',
                             (json.dumps(record, ensure_ascii=False), time.time(), key))
                self._report_event(conn, key, record)
                return dict(record, task_id=key.split(':', 1)[1])
        return None

    def check_agent_report(self, task_id: str, phase: str, stamp: float, result: str) -> bool:
        """Annotate a settled report once. Never mint a delivery receipt or enqueue work."""
        if (not task_id or phase not in ('unknown', 'partial', 'blocked', 'failed')
                or result not in ('confirmed', 'handled') or type(stamp) not in (float, int)
                or stamp <= 0):
            return False
        key = f'agent-terminal-report:{task_id}'
        with self.transaction() as conn:
            row = conn.execute('SELECT kv.value, t.status, t.session_id FROM kv '
                               'JOIN agent_tasks t ON t.task_id=? WHERE kv.key=?', (task_id, key)).fetchone()
            if not row or row['status'] not in agent_tasks.TERMINAL_STATUSES:
                return False
            try:
                record = json.loads(row['value'])
            except (ValueError, TypeError):
                return False
            if (not isinstance(record, dict) or record.get('report_status') != phase
                    or record.get('session_id') != row['session_id'] or record.get('status') != row['status']
                    or record.get('updated_at') != stamp or 'retry_at' in record or 'manual_result' in record):
                return False
            now = time.time()
            record.update(manual_result=result, checked_at=now)
            conn.execute('UPDATE kv SET value=?, updated_at=? WHERE key=?',
                         (json.dumps(record, ensure_ascii=False), now, key))
            return True

    def recover_agent_reports(self, now: float) -> None:
        """Startup only. A lost claim is not proof that a send failed."""
        with self.transaction() as conn:
            for key, record in self._report_rows(conn):
                if record.get('report_status') not in ('reviewing', 'pending_delivery', 'fallback_pending', 'retrying'):
                    continue
                phase = 'unknown'
                segment = record.get('segment_id')
                if isinstance(segment, str) and segment:
                    row = conn.execute(
                        'SELECT status, decision_id, target_session_id FROM outbox_segments WHERE segment_id=?',
                        (segment,),
                    ).fetchone()
                    if (row and row['decision_id'] == record.get('decision_id')
                            and row['target_session_id'] == record.get('session_id')
                            and row['status'] in ('accepted', 'delivered')):
                        phase = 'accepted'
                record.pop('retry_at', None)
                record.update(report_status=phase, updated_at=now,
                              reason='outbox_confirmed' if phase == 'accepted' else 'interrupted_check_required')
                self._report_event(conn, key, record)
                conn.execute('UPDATE kv SET value=?, updated_at=? WHERE key=?',
                             (json.dumps(record, ensure_ascii=False), time.time(), key))

    def kv_delete(self, key: str) -> None:
        self._execute("DELETE FROM kv WHERE key = ?", (key,))

    def get_schema_version(self) -> int:
        """见模块级 :func:`get_schema_version`（缺省 0）。"""

        with self._lock:
            self._ensure_open()
            return get_schema_version(self._conn)
