"""Repository module: profile_repo."""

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
from ._base import _as_int, _float_or, _json_list, _meme_int, _meme_text, _run_ddl

def _profile_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    try:
        payload = json.loads(item.get("payload") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    item["payload"] = payload if isinstance(payload, dict) else {}
    item["affinity"] = float(item.get("affinity") or 0.0)
    return item


def _fact_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["mentions"] = _json_list(item.get("mentions"))
    item["pinned"] = bool(item.get("pinned"))
    item["confidence"] = float(item.get("confidence") or 0.0)
    # 同 _memory_row：老库可能没有这两列，补默认值让调用方永远拿得到键
    item["status"] = str(item.get("status") or "active")
    item["superseded_by"] = str(item.get("superseded_by") or "")
    try:
        item["superseded_at"] = float(item.get("superseded_at") or 0.0)
    except (TypeError, ValueError):
        item["superseded_at"] = 0.0
    try:
        item["expires_at"] = float(item.get("expires_at") or 0.0)
    except (TypeError, ValueError):
        item["expires_at"] = 0.0
    return item


_FOLLOW_UPS_DDL = """
CREATE TABLE IF NOT EXISTS follow_ups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    scope_id TEXT NOT NULL DEFAULT '',
    said_text TEXT NOT NULL DEFAULT '',
    target_user TEXT NOT NULL DEFAULT '',
    due_at REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_times INTEGER NOT NULL DEFAULT 2,
    status TEXT NOT NULL DEFAULT 'open',
    reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_follow_ups_due
    ON follow_ups (status, due_at);
CREATE INDEX IF NOT EXISTS idx_follow_ups_session
    ON follow_ups (session_id, status, created_at DESC);
"""


def _migrate_follow_ups(conn: sqlite3.Connection) -> None:
    """建追问表（可重复调用，**只建表不写数据**），老库补上"在等谁"那一列。"""

    _run_ddl(conn, _FOLLOW_UPS_DDL)
    try:
        columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(follow_ups)").fetchall()
        }
    except sqlite3.Error:
        return
    if "target_user" not in columns:
        # 老库：加一列，已有行留空（空 = 没记下具体是谁，按"谁都算接话"处理）
        try:
            conn.execute(
                "ALTER TABLE follow_ups ADD COLUMN target_user TEXT NOT NULL DEFAULT ''"
            )
            conn.commit()
        except sqlite3.Error:
            pass


_TEMP_SESSIONS_DDL = """
CREATE TABLE IF NOT EXISTS temp_sessions (
    umo TEXT PRIMARY KEY,
    origin TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'private',
    state TEXT NOT NULL DEFAULT 'active',
    created_at INTEGER NOT NULL DEFAULT 0,
    expires_at INTEGER NOT NULL DEFAULT 0,
    rounds INTEGER NOT NULL DEFAULT 0,
    ended_at INTEGER NOT NULL DEFAULT 0,
    end_reason TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    relation_at_end TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_temp_sessions_state
    ON temp_sessions (state, expires_at);
"""


_TEMP_SESSIONS_COLUMNS: tuple[tuple[str, str], ...] = (
    ("origin", "TEXT NOT NULL DEFAULT ''"),
    ("source", "TEXT NOT NULL DEFAULT 'private'"),
    ("state", "TEXT NOT NULL DEFAULT 'active'"),
    ("created_at", "INTEGER NOT NULL DEFAULT 0"),
    ("expires_at", "INTEGER NOT NULL DEFAULT 0"),
    ("rounds", "INTEGER NOT NULL DEFAULT 0"),
    ("ended_at", "INTEGER NOT NULL DEFAULT 0"),
    ("end_reason", "TEXT NOT NULL DEFAULT ''"),
    ("summary", "TEXT NOT NULL DEFAULT ''"),
    ("relation_at_end", "TEXT NOT NULL DEFAULT ''"),
    ("archived", "INTEGER NOT NULL DEFAULT 0"),
)


def _migrate_temp_sessions(conn: sqlite3.Connection) -> None:
    """建临时会话表（可重复调用，**只建表不写数据**）。"""

    _run_ddl(conn, _TEMP_SESSIONS_DDL)
    try:
        columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(temp_sessions)").fetchall()
        }
    except sqlite3.Error:
        return
    if not columns:
        return
    for name, ddl in _TEMP_SESSIONS_COLUMNS:
        if name in columns:
            continue
        try:
            conn.execute(f"ALTER TABLE temp_sessions ADD COLUMN {name} {ddl}")
            conn.commit()
        except sqlite3.Error:
            pass


_DEFERRED_COMMITMENTS_DDL = """
CREATE TABLE IF NOT EXISTS deferred_commitments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT '',
    task_text TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    due_at REAL NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'pending',
    nudges INTEGER NOT NULL DEFAULT 0,
    last_nudge_at REAL NOT NULL DEFAULT 0,
    closed_at REAL NOT NULL DEFAULT 0,
    close_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_deferred_commitments_due
    ON deferred_commitments (session_id, state, due_at);
"""


_DEFERRED_COMMITMENTS_COLUMNS: tuple[tuple[str, str], ...] = (
    ("session_id", "TEXT NOT NULL DEFAULT ''"),
    ("origin", "TEXT NOT NULL DEFAULT ''"),
    ("task_text", "TEXT NOT NULL DEFAULT ''"),
    ("created_at", "REAL NOT NULL DEFAULT 0"),
    ("due_at", "REAL NOT NULL DEFAULT 0"),
    ("state", "TEXT NOT NULL DEFAULT 'pending'"),
    ("nudges", "INTEGER NOT NULL DEFAULT 0"),
    ("last_nudge_at", "REAL NOT NULL DEFAULT 0"),
    ("closed_at", "REAL NOT NULL DEFAULT 0"),
    ("close_reason", "TEXT NOT NULL DEFAULT ''"),
)


def _migrate_deferred_commitments(conn: sqlite3.Connection) -> None:
    """建「等会儿」待办表（可重复调用，**只建表不写数据**）。"""

    _run_ddl(conn, _DEFERRED_COMMITMENTS_DDL)
    try:
        columns = {
            str(row["name"])
            for row in conn.execute(
                "PRAGMA table_info(deferred_commitments)"
            ).fetchall()
        }
    except sqlite3.Error:
        return
    if not columns:
        return
    for name, ddl in _DEFERRED_COMMITMENTS_COLUMNS:
        if name in columns:
            continue
        try:
            conn.execute(f"ALTER TABLE deferred_commitments ADD COLUMN {name} {ddl}")
            conn.commit()
        except sqlite3.Error:
            pass


def open_follow_up(
    conn: sqlite3.Connection,
    *,
    session_id: Any,
    scope_id: Any = "",
    said_text: Any = "",
    target_user: Any = "",
    due_at: Any = 0.0,
    max_times: Any = 2,
    now: Any = 0.0,
) -> dict[str, Any] | None:
    """登记一条"她在等回话"。同一个会话只留一条：旧的先以 ``superseded`` 收口。"""

    sid = _meme_text(session_id)
    if not sid:
        return None
    stamp = _float_or(now, 0.0)
    conn.execute(
        "UPDATE follow_ups SET status = 'done', reason = 'superseded', updated_at = ?"
        " WHERE session_id = ? AND status = 'open'",
        (stamp, sid),
    )
    conn.execute(
        "INSERT INTO follow_ups (session_id, scope_id, said_text, target_user, due_at,"
        " attempts, max_times, status, reason, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 0, ?, 'open', '', ?, ?)",
        (
            sid,
            _meme_text(scope_id),
            _meme_text(said_text),
            _meme_text(target_user),
            _float_or(due_at, 0.0),
            max(0, _meme_int(max_times, 2)),
            stamp,
            stamp,
        ),
    )
    conn.commit()
    return get_open_follow_up(conn, session_id=sid)


def get_open_follow_up(conn: sqlite3.Connection, *, session_id: Any) -> dict[str, Any] | None:
    sid = _meme_text(session_id)
    if not sid:
        return None
    row = conn.execute(
        "SELECT * FROM follow_ups WHERE session_id = ? AND status = 'open'"
        " ORDER BY id DESC LIMIT 1",
        (sid,),
    ).fetchone()
    return dict(row) if row is not None else None


def list_due_follow_ups(
    conn: sqlite3.Connection, *, now: Any = 0.0, limit: int = 20
) -> list[dict[str, Any]]:
    """到点该追一句的那些（``due_at`` 已经过了）。"""

    try:
        rows = conn.execute(
            "SELECT * FROM follow_ups WHERE status = 'open' AND due_at <= ?"
            " ORDER BY due_at ASC LIMIT ?",
            (_float_or(now, 0.0), max(1, int(limit))),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def bump_follow_up(
    conn: sqlite3.Connection,
    follow_up_id: Any,
    *,
    attempts: Any = 0,
    due_at: Any = None,
    now: Any = 0.0,
) -> dict[str, Any] | None:
    """追了一句之后推进：记次数，排下一次的时间（``due_at=None`` 就不动时间）。"""

    key = _meme_int(follow_up_id, 0)
    if key <= 0:
        return None
    stamp = _float_or(now, 0.0)
    if due_at is None:
        conn.execute(
            "UPDATE follow_ups SET attempts = ?, updated_at = ? WHERE id = ?",
            (max(0, int(attempts)), stamp, key),
        )
    else:
        conn.execute(
            "UPDATE follow_ups SET attempts = ?, due_at = ?, updated_at = ? WHERE id = ?",
            (max(0, int(attempts)), _float_or(due_at, 0.0), stamp, key),
        )
    conn.commit()
    row = conn.execute("SELECT * FROM follow_ups WHERE id = ?", (key,)).fetchone()
    return dict(row) if row is not None else None


def close_follow_up(
    conn: sqlite3.Connection,
    follow_up_id: Any,
    *,
    reason: Any = "",
    now: Any = 0.0,
) -> int:
    """收口一条（终态）。返回改了几行。"""

    key = _meme_int(follow_up_id, 0)
    if key <= 0:
        return 0
    cursor = conn.execute(
        "UPDATE follow_ups SET status = 'done', reason = ?, updated_at = ?"
        " WHERE id = ? AND status = 'open'",
        (_meme_text(reason), _float_or(now, 0.0), key),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def cancel_follow_ups(
    conn: sqlite3.Connection, *, session_id: Any, reason: Any = "", now: Any = 0.0
) -> int:
    """对方开口了 / 换了一句话：这个会话里所有"还在等"的都收口。"""

    sid = _meme_text(session_id)
    if not sid:
        return 0
    cursor = conn.execute(
        "UPDATE follow_ups SET status = 'done', reason = ?, updated_at = ?"
        " WHERE session_id = ? AND status = 'open'",
        (_meme_text(reason), _float_or(now, 0.0), sid),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def add_commitment(
    conn: sqlite3.Connection,
    *,
    session_id: Any,
    origin: Any = "",
    task_text: Any = "",
    due_at: Any = 0.0,
    now: Any = 0.0,
) -> dict[str, Any] | None:
    """落一条待办；同会话已有 pending 就复用它（``due_at`` 取更晚的那个）。

    返回落库后的整行；``None`` = 没落成（空会话 / 写库失败）。调用方拿到 ``None``
    必须把这一轮退回 ``comply``——宁可当场照做，也不许说一句兑现不了的"等会儿"。
    """

    sid = _meme_text(session_id)
    if not sid:
        return None
    text = clip_task_text(task_text, COMMITMENT_TASK_CHARS)
    stamp = _float_or(now, 0.0)
    due = _float_or(due_at, 0.0)
    if due <= 0:
        due = stamp + 15 * 60.0
    try:
        row = conn.execute(
            "SELECT * FROM deferred_commitments"
            " WHERE session_id = ? AND state = 'pending'"
            " ORDER BY id DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if row is not None:
            item = dict(row)
            later = max(_float_or(item.get("due_at"), 0.0), due)
            conn.execute(
                "UPDATE deferred_commitments SET due_at = ?, task_text = ?"
                " WHERE id = ? AND state = 'pending'",
                (later, text or str(item.get("task_text") or ""), int(item["id"])),
            )
            conn.commit()
            item["due_at"] = later
            item["task_text"] = text or str(item.get("task_text") or "")
            item["reused"] = True
            return item
        cursor = conn.execute(
            "INSERT INTO deferred_commitments"
            " (session_id, origin, task_text, created_at, due_at, state, nudges)"
            " VALUES (?, ?, ?, ?, ?, 'pending', 0)",
            (sid, _meme_text(origin), text, stamp, due),
        )
        conn.commit()
        new_id = int(cursor.lastrowid or 0)
    except sqlite3.Error:
        return None
    try:
        created = conn.execute(
            "SELECT * FROM deferred_commitments WHERE id = ?", (new_id,)
        ).fetchone()
    except sqlite3.Error:
        return None
    return dict(created) if created is not None else None


def due_commitments(
    conn: sqlite3.Connection, *, now: Any = 0.0, limit: int = 20
) -> list[dict[str, Any]]:
    """到点该提醒的那些（``state='pending' AND due_at <= now``）。"""

    try:
        rows = conn.execute(
            "SELECT * FROM deferred_commitments"
            " WHERE state = 'pending' AND due_at <= ?"
            " ORDER BY due_at ASC LIMIT ?",
            (_float_or(now, 0.0), max(1, int(limit))),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def list_commitments(
    conn: sqlite3.Connection,
    *,
    session_id: Any,
    states: Any = ("pending",),
    limit: int = 20,
) -> list[dict[str, Any]]:
    """这个会话里指定状态的待办（默认只看 pending，最近建的在前）。"""

    sid = _meme_text(session_id)
    if not sid:
        return []
    wanted = [
        str(item)
        for item in (states or ())
        if str(item) in {"pending", "done", "dropped"}
    ]
    if not wanted:
        wanted = ["pending"]
    marks = ",".join("?" for _ in wanted)
    try:
        rows = conn.execute(
            "SELECT * FROM deferred_commitments"
            f" WHERE session_id = ? AND state IN ({marks})"
            " ORDER BY id DESC LIMIT ?",
            (sid, *wanted, max(1, int(limit))),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def nudge_commitment(
    conn: sqlite3.Connection,
    commitment_id: Any,
    *,
    now: Any = 0.0,
    due_at: Any = 0.0,
) -> int:
    """记一次提醒，并把下一次到期时间往后挪（返回新的 ``nudges``；0 = 没改到行）。"""

    try:
        ident = int(commitment_id or 0)
    except (TypeError, ValueError):
        return 0
    if ident <= 0:
        return 0
    stamp = _float_or(now, 0.0)
    next_due = _float_or(due_at, 0.0)
    try:
        if next_due > 0:
            cursor = conn.execute(
                "UPDATE deferred_commitments"
                " SET nudges = nudges + 1, last_nudge_at = ?, due_at = ?"
                " WHERE id = ? AND state = 'pending'",
                (stamp, next_due, ident),
            )
        else:
            cursor = conn.execute(
                "UPDATE deferred_commitments"
                " SET nudges = nudges + 1, last_nudge_at = ?"
                " WHERE id = ? AND state = 'pending'",
                (stamp, ident),
            )
        conn.commit()
        if not int(cursor.rowcount or 0):
            return 0
        row = conn.execute(
            "SELECT nudges FROM deferred_commitments WHERE id = ?", (ident,)
        ).fetchone()
    except sqlite3.Error:
        return 0
    return int(row["nudges"]) if row is not None else 0


def close_commitment(
    conn: sqlite3.Connection,
    commitment_id: Any,
    *,
    reason: Any = "",
    now: Any = 0.0,
) -> int:
    """关闭一条待办：``reason="done"`` 记完成，其它（如 ``forgotten``）记放弃。"""

    try:
        ident = int(commitment_id or 0)
    except (TypeError, ValueError):
        return 0
    if ident <= 0:
        return 0
    reason_text = _meme_text(reason)
    target = "done" if reason_text == "done" else "dropped"
    cursor = conn.execute(
        "UPDATE deferred_commitments SET state = ?, closed_at = ?, close_reason = ?"
        " WHERE id = ? AND state = 'pending'",
        (target, _float_or(now, 0.0), reason_text, ident),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def _temp_state(value: Any, default: str = "ended") -> str:
    """临时会话状态只认四种；写坏了按 ``ended``（宁可不理，也不冒充活跃）。"""

    text = _meme_text(value).lower()
    return text if text in {"active", "expired", "ended", "released"} else default


def upsert_temp_session(
    conn: sqlite3.Connection,
    *,
    umo: Any,
    origin: Any = "",
    source: Any = "private",
    state: Any = "active",
    created_at: Any = 0.0,
    expires_at: Any = 0.0,
    rounds: Any = 0,
    summary: Any = "",
    relation: Any = "",
) -> dict[str, Any] | None:
    """登记 / 重新激活一条临时会话（同一个 umo 只留一行）。

    再次出站到同一个 umo 时**复用**这一行：轮数归零、状态回到 ``active``、
    ``archived`` 复位；但 ``created_at`` 与 ``summary`` 留着——摘要是"上次聊到
    哪儿"的唯一凭据，重新启用时要注回提示词（需求 9）。

    ``origin`` 是"发起这条临时会话的那个会话 umo"（用户 m00001 追加需求）：临时
    会话共用它的状态与画像。**空串是合法的**（不知道来源 / 来源就是自己）：早先
    这里写成 ``_meme_text(origin) or key``，把空串折回 umo 自己，等于"自己指向
    自己"，state_key 就无从映射——空串必须能原样落库。
    """

    key = _meme_text(umo)
    if not key:
        return None
    conn.execute(
        "INSERT INTO temp_sessions (umo, origin, source, state, created_at, expires_at,"
        " rounds, ended_at, end_reason, summary, relation_at_end, archived)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?, 0)"
        " ON CONFLICT(umo) DO UPDATE SET origin = excluded.origin,"
        " source = excluded.source, state = excluded.state,"
        " expires_at = excluded.expires_at, rounds = excluded.rounds,"
        " ended_at = 0, end_reason = '',"
        " summary = CASE WHEN excluded.summary != '' THEN excluded.summary"
        " ELSE temp_sessions.summary END,"
        " relation_at_end = excluded.relation_at_end, archived = 0",
        (
            key,
            # 空串 = 不知道来源：原样存空，绝不折回 umo 自己（那等于"自己指自己"）
            _meme_text(origin),
            _meme_text(source) or "private",
            _temp_state(state, "active"),
            int(_float_or(created_at, 0.0)),
            int(_float_or(expires_at, 0.0)),
            max(0, _meme_int(rounds, 0)),
            _meme_text(summary),
            _meme_text(relation),
        ),
    )
    conn.commit()
    return get_temp_session(conn, umo=key)


def get_temp_session(conn: sqlite3.Connection, *, umo: Any) -> dict[str, Any] | None:
    key = _meme_text(umo)
    if not key:
        return None
    try:
        row = conn.execute("SELECT * FROM temp_sessions WHERE umo = ?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row is not None else None


def list_temp_sessions(
    conn: sqlite3.Connection, *, state: Any = "", limit: int = 500
) -> list[dict[str, Any]]:
    """编辑器用：默认最近登记的在前（``state`` 给空串就是全部）。"""

    sql = "SELECT * FROM temp_sessions"
    params: list[Any] = []
    text = _meme_text(state).lower()
    if text:
        sql += " WHERE state = ?"
        params.append(_temp_state(text, text))
    sql += " ORDER BY created_at DESC, umo ASC LIMIT ?"
    params.append(max(1, int(limit)))
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def list_due_temp_sessions(
    conn: sqlite3.Connection, *, now: Any = 0.0, limit: int = 50
) -> list[dict[str, Any]]:
    """到点该置 ``expired`` 的那些（``expires_at <= now``，0 表示长期保留）。"""

    try:
        rows = conn.execute(
            "SELECT * FROM temp_sessions WHERE state = 'active' AND expires_at > 0"
            " AND expires_at <= ? ORDER BY expires_at ASC LIMIT ?",
            (int(_float_or(now, 0.0)), max(1, int(limit))),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def bump_temp_session_rounds(
    conn: sqlite3.Connection, *, umo: Any, relation: Any = ""
) -> dict[str, Any] | None:
    """记一轮（她的回复真的发出去了之后才调），返回更新后的行。

    用 ``rounds = rounds + 1`` 自增，而不是"读出来 + 1 再整值写回"：
    ``main.py`` 的 ``_reply_turn`` 等锁超时后照样继续发，两条回复可以真并发，
    只有原子自增才不丢轮。``WHERE state = 'active'`` 是第二道闸——已经
    ``expired`` / ``ended`` / ``released`` 的行不再计数。

    返回 ``None`` = 没改到行（行没了 / 不是 active）：调用方这时**不能**拿手里
    那份旧行写回内存缓存（那会造出"内存 active、DB ended"的假活口），要以 DB
    为准重新读一次。
    """

    key = _meme_text(umo)
    if not key:
        return None
    cursor = conn.execute(
        "UPDATE temp_sessions SET rounds = rounds + 1, relation_at_end = ?"
        " WHERE umo = ? AND state = 'active'",
        (_meme_text(relation), key),
    )
    conn.commit()
    if not int(cursor.rowcount or 0):
        return None
    return get_temp_session(conn, umo=key)


_TEMP_ALLOWED_FROM: dict[str, tuple[str, ...]] = {
    "ended": ("active", "expired", "ended"),
    "expired": ("active",),
    "released": ("active", "expired", "ended", "released"),
}


def finish_temp_session(
    conn: sqlite3.Connection,
    *,
    umo: Any,
    state: Any = "ended",
    ended_at: Any = 0.0,
    end_reason: Any = "",
    summary: Any = None,
    relation: Any = "",
) -> dict[str, Any] | None:
    """收尾：写状态、收尾时刻、原因；``summary`` 不为 None 时才动摘要那一列。

    迁移方向受 ``_TEMP_ALLOWED_FROM`` 限制；没改到行时返回 ``None``，调用方据此
    知道"别人先收尾了"，应回读 DB 而不是把旧行写回缓存。
    """

    key = _meme_text(umo)
    if not key:
        return None
    target = _temp_state(state)
    allowed = _TEMP_ALLOWED_FROM.get(target, ())
    if not allowed:
        return None
    marks = ",".join("?" for _ in allowed)
    stamp = int(_float_or(ended_at, 0.0))
    reason = _meme_text(end_reason)
    relation_text = _meme_text(relation)
    params: tuple[Any, ...]
    if summary is None:
        sql = (
            "UPDATE temp_sessions SET state = ?, ended_at = ?, end_reason = ?,"
            " relation_at_end = ? WHERE umo = ? AND state IN (" + marks + ")"
        )
        params = (target, stamp, reason, relation_text, key, *allowed)
    else:
        sql = (
            "UPDATE temp_sessions SET state = ?, ended_at = ?, end_reason = ?,"
            " summary = ?, relation_at_end = ? WHERE umo = ? AND state IN (" + marks + ")"
        )
        params = (target, stamp, reason, _meme_text(summary), relation_text, key, *allowed)
    cursor = conn.execute(sql, params)
    conn.commit()
    if not int(cursor.rowcount or 0):
        return None
    return get_temp_session(conn, umo=key)


def extend_temp_session(conn: sqlite3.Connection, *, umo: Any, expires_at: Any = 0.0) -> int:
    """熟人及以上不参与到期：把期限往后推（只动 ``active`` 行）。"""

    key = _meme_text(umo)
    if not key:
        return 0
    cursor = conn.execute(
        "UPDATE temp_sessions SET expires_at = ? WHERE umo = ? AND state = 'active'",
        (int(_float_or(expires_at, 0.0)), key),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def set_temp_session_archived(
    conn: sqlite3.Connection, *, umo: Any, archived: Any = False
) -> int:
    """归档 / 恢复（编辑器里的"默认收起"）。返回改了几行。"""

    key = _meme_text(umo)
    if not key:
        return 0
    cursor = conn.execute(
        "UPDATE temp_sessions SET archived = ? WHERE umo = ?",
        (1 if bool(archived) else 0, key),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def set_temp_session_origin(conn: sqlite3.Connection, *, umo: Any, origin: Any = "") -> int:
    """改写一条临时会话的 ``origin``（历史数据自愈用，用户 m00001 追加需求）。

    只动这一列：``state`` / ``expires_at`` / ``rounds`` / ``summary`` 一律不碰——
    自愈不该顺手把一条 ``expired`` 会话重新激活，也不该把轮数清零。
    返回改了几行（0 = 没有这条 / 值没变）。
    """

    key = _meme_text(umo)
    if not key:
        return 0
    cursor = conn.execute(
        "UPDATE temp_sessions SET origin = ? WHERE umo = ?",
        (_meme_text(origin), key),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


class ProfileRepository(RepoComponent):
    """Domain repository for profile_repo."""

    def upsert_relation(
        self,
        *,
        session_id: str,
        persona_id: str,
        user_id: str,
        memories: list[str] | None = None,
        affinity: float | None = None,
    ) -> None:
        existing = self.get_relation(
            session_id=session_id, persona_id=persona_id, user_id=user_id
        )
        if existing is None:
            self._execute(
                "INSERT INTO user_relation (session_id, persona_id, user_id, memories, "
                "affinity, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    persona_id,
                    user_id,
                    json.dumps(list(memories or []), ensure_ascii=False),
                    float(affinity if affinity is not None else 0.5),
                    time.time(),
                ),
            )
            return
        merged = list(existing.get("memories") or [])
        for item in memories or []:
            if item not in merged:
                merged.append(item)
        self._execute(
            "UPDATE user_relation SET memories = ?, affinity = ?, updated_at = ? "
            "WHERE session_id = ? AND persona_id = ? AND user_id = ?",
            (
                json.dumps(merged[-50:], ensure_ascii=False),
                float(affinity if affinity is not None else existing.get("affinity", 0.5)),
                time.time(),
                session_id,
                persona_id,
                user_id,
            ),
        )

    def get_relation(
        self, *, session_id: str, persona_id: str, user_id: str
    ) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT * FROM user_relation WHERE session_id = ? AND persona_id = ? AND user_id = ?",
            (session_id, persona_id, user_id),
        )
        if not rows:
            return None
        item = dict(rows[0])
        try:
            item["memories"] = json.loads(item.get("memories") or "[]")
        except json.JSONDecodeError:
            item["memories"] = []
        return item

    def get_user_profile(self, *, group_id: str, user_id: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT * FROM user_profile WHERE group_id = ? AND user_id = ?",
            (group_id, user_id),
        )
        return _profile_row(rows[0]) if rows else None

    def profile_rows_for_user(self, *, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """同一个 QQ 号在**各个群**里的画像行（跨群对名片用，用户 m14014）。"""

        rows = self._query(
            "SELECT * FROM user_profile WHERE user_id = ? "
            "ORDER BY last_seen_at DESC LIMIT ?",
            (str(user_id), max(1, int(limit))),
        )
        return [_profile_row(row) for row in rows]

    def list_user_profiles(self, *, group_id: str, limit: int = 200) -> list[dict[str, Any]]:
        """这个组里认识的人，最近说过话的排前面（编辑器与"缩略版画像"用）。"""

        rows = self._query(
            "SELECT * FROM user_profile WHERE group_id = ? "
            "ORDER BY last_seen_at DESC LIMIT ?",
            (group_id, max(1, int(limit))),
        )
        return [_profile_row(row) for row in rows]

    def upsert_user_profile(
        self,
        *,
        group_id: str,
        user_id: str,
        payload: dict[str, Any],
        affinity: float,
        first_seen_at: float,
        last_seen_at: float,
        message_count: int,
        digest: str,
    ) -> None:
        self._execute(
            "INSERT INTO user_profile (group_id, user_id, payload, affinity, first_seen_at, "
            "last_seen_at, message_count, digest, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(group_id, user_id) DO UPDATE SET payload = excluded.payload, "
            "affinity = excluded.affinity, first_seen_at = excluded.first_seen_at, "
            "last_seen_at = excluded.last_seen_at, message_count = excluded.message_count, "
            "digest = excluded.digest, updated_at = excluded.updated_at",
            (
                group_id,
                user_id,
                json.dumps(payload or {}, ensure_ascii=False),
                float(affinity),
                float(first_seen_at or 0.0),
                float(last_seen_at or 0.0),
                int(message_count or 0),
                str(digest or ""),
                time.time(),
            ),
        )

    def delete_user_profile(self, *, group_id: str, user_id: str) -> int:
        """把一个人整个忘掉（画像 + 事实 + 关系 + 好感日志 + 信赖观测）。"""

        removed = 0
        for table in ("user_profile", "user_fact", "user_bond", "affinity_log"):
            cursor = self._execute(
                f"DELETE FROM {table} WHERE group_id = ? AND user_id = ?",
                (group_id, user_id),
            )
            removed += int(cursor.rowcount or 0)
        # 信赖观测的主键列叫 person_id（不是 user_id），单独清一遍：
        # 忘了这个人还留着他的结算凭据，下次加回来就再也涨不起来了。
        cursor = self._execute(
            "DELETE FROM trust_observations WHERE group_id = ? AND person_id = ?",
            (group_id, user_id),
        )
        removed += int(cursor.rowcount or 0)
        return removed

    def add_user_fact(
        self,
        *,
        group_id: str,
        user_id: str,
        kind: str = "other",
        text: str,
        evidence: str = "",
        context: str = "",
        confidence: float = 0.6,
        status: str = "active",
        source_session: str = "",
        pinned: bool = False,
        mentions: list[str] | None = None,
        first_at: float | None = None,
        expires_at: float = 0.0,
    ) -> int:
        now = time.time()
        stamp = float(first_at if first_at is not None else now)
        cursor = self._execute(
            "INSERT INTO user_fact (group_id, user_id, kind, text, evidence, context, "
            "confidence, status, source_session, pinned, mentions, first_at, last_confirmed_at, "
            "expires_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                group_id,
                user_id,
                str(kind or "other"),
                str(text or "").strip(),
                str(evidence or ""),
                str(context or ""),
                float(confidence),
                str(status or "active"),
                str(source_session or ""),
                1 if pinned else 0,
                json.dumps(list(mentions or []), ensure_ascii=False),
                stamp,
                stamp if status == "active" else 0.0,
                float(expires_at or 0.0),
                now,
            ),
        )
        return int(cursor.lastrowid or 0)

    def list_user_facts(
        self, *, group_id: str, user_id: str, statuses: list[str] | None = None,
        limit: int = 200,
        include_superseded: bool = False,
    ) -> list[dict[str, Any]]:
        """取关于这个人的事实。

        默认**只给还算数的**（``active`` / ``candidate``）：被新说法覆盖掉的旧事实
        （``status='superseded'``）不再进提示词，否则"明天要去体检"和"体检完了"
        会一起写进画像。``include_superseded=True`` 时连旧说法一起给（渲染时标
        「（旧说法）」），她提到「以前 / 之前」用得上。
        """

        wanted = [str(item) for item in (statuses or ["active", "candidate"]) if str(item)]
        if include_superseded and "superseded" not in wanted:
            wanted.append("superseded")
        marks = ",".join("?" for _ in wanted) or "?"
        params: list[Any] = [group_id, user_id, *wanted]
        rows = self._query(
            "SELECT * FROM user_fact WHERE group_id = ? AND user_id = ? "
            f"AND status IN ({marks}) ORDER BY pinned DESC, last_confirmed_at DESC, id DESC LIMIT ?",
            (*params, max(1, int(limit))),
        )
        return [_fact_row(row) for row in rows]

    def list_group_facts(
        self, *, group_id: str, user_ids: list[str], limit: int = 120
    ) -> list[dict[str, Any]]:
        """这一轮涉及的几个人的事实一起取（提示词注入用）。"""

        wanted = [str(item) for item in (user_ids or []) if str(item)]
        if not wanted:
            return []
        marks = ",".join("?" for _ in wanted)
        rows = self._query(
            "SELECT * FROM user_fact WHERE group_id = ? AND user_id IN "
            f"({marks}) AND status = 'active' "
            "ORDER BY pinned DESC, last_confirmed_at DESC, id DESC LIMIT ?",
            (group_id, *wanted, max(1, int(limit))),
        )
        return [_fact_row(row) for row in rows]

    def update_user_fact(
        self,
        *,
        fact_id: int,
        text: str | None = None,
        kind: str | None = None,
        status: str | None = None,
        pinned: bool | None = None,
        confidence: float | None = None,
        last_confirmed_at: float | None = None,
        expires_at: float | None = None,
    ) -> bool:
        sets: list[str] = []
        params: list[Any] = []
        if text is not None:
            sets.append("text = ?")
            params.append(str(text))
        if kind is not None:
            sets.append("kind = ?")
            params.append(str(kind))
        if status is not None:
            sets.append("status = ?")
            params.append(str(status))
        if pinned is not None:
            sets.append("pinned = ?")
            params.append(1 if pinned else 0)
        if confidence is not None:
            sets.append("confidence = ?")
            params.append(float(confidence))
        if last_confirmed_at is not None:
            sets.append("last_confirmed_at = ?")
            params.append(float(last_confirmed_at))
        if expires_at is not None:
            sets.append("expires_at = ?")
            params.append(float(expires_at))
        if not sets:
            return False
        sets.append("updated_at = ?")
        params.append(time.time())
        cursor = self._execute(
            f"UPDATE user_fact SET {', '.join(sets)} WHERE id = ?",
            (*params, int(fact_id)),
        )
        return bool(cursor.rowcount)

    def delete_user_fact(self, *, fact_id: int) -> bool:
        cursor = self._execute("DELETE FROM user_fact WHERE id = ?", (int(fact_id),))
        return bool(cursor.rowcount)

    def supersede_user_fact(
        self,
        *,
        fact_id: int,
        by: object = "",
        when: float | None = None,
        why: str = "",
        via: str = "rule",
        group_id: str = "",
        user_id: str = "",
    ) -> bool:
        """把一条通讯录事实标成 ``superseded``（旧说法退位，**不删行**）。

        ``group_id`` / ``user_id`` 只用于事件记账；不传就从行里读。
        """

        number = _as_int(fact_id)
        if number <= 0 or not getattr(self, "_fact_has_status", False):
            return False
        stamp = float(when if when is not None else time.time())
        with self._lock:
            row = self._query(
                "SELECT group_id, user_id, text, status FROM user_fact WHERE id = ?",
                (number,),
            )
            if not row:
                return False
            if str(row[0]["status"] or "active") != "active":
                return False  # 已经作废 / 曾经 / 候选：不重复记账
            self._conn.execute(
                "UPDATE user_fact SET status = 'superseded', superseded_by = ?, "
                "superseded_at = ?, updated_at = ? WHERE id = ? AND status = 'active'",
                (str(by or ""), stamp, time.time(), number),
            )
            self._conn.commit()
            self.add_event(
                session_id="",
                event_type="memory_superseded",
                detail={
                    "old": number,
                    "by": _as_int(by),
                    "why": str(why or ""),
                    "via": str(via or "rule"),
                    "kind": "user_fact",
                    "group_id": str(group_id or row[0]["group_id"] or ""),
                    "user_id": str(user_id or row[0]["user_id"] or ""),
                    "text": str(row[0]["text"] or "")[:120],
                },
            )
        return True

    def restore_user_fact(self, *, fact_id: int, when: float | None = None) -> bool:
        """把一条被覆盖的通讯录事实恢复成 ``active``。"""

        number = _as_int(fact_id)
        if number <= 0 or not getattr(self, "_fact_has_status", False):
            return False
        stamp = float(when if when is not None else time.time())
        with self._lock:
            cursor = self._execute(
                "UPDATE user_fact SET status = 'active', superseded_by = '', "
                "superseded_at = 0, last_confirmed_at = ?, updated_at = ? "
                "WHERE id = ? AND status = 'superseded'",
                (stamp, stamp, number),
            )
            self._conn.commit()
            if int(cursor.rowcount or 0) <= 0:
                return False
            self.add_event(
                session_id="",
                event_type="memory_restored",
                detail={"id": number, "at": stamp, "kind": "user_fact"},
            )
        return True

    def add_user_bond(
        self,
        *,
        group_id: str,
        user_id: str,
        type: str,
        slot: str = "",
        status: str = "current",
        since: float = 0.0,
        evidence: str = "",
        confidence: float = 0.6,
        asserted_by: str = "",
    ) -> int:
        cursor = self._execute(
            "INSERT INTO user_bond (group_id, user_id, type, slot, status, since, until, "
            "evidence, confidence, asserted_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
            (
                group_id,
                user_id,
                str(type),
                str(slot or ""),
                str(status or "current"),
                float(since or time.time()),
                str(evidence or ""),
                float(confidence),
                str(asserted_by or ""),
                time.time(),
            ),
        )
        return int(cursor.lastrowid or 0)

    def list_user_bonds(
        self,
        *,
        group_id: str,
        user_id: str = "",
        statuses: list[str] | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        where = ["group_id = ?"]
        params: list[Any] = [group_id]
        if user_id:
            where.append("user_id = ?")
            params.append(user_id)
        wanted = [str(item) for item in (statuses or []) if str(item)]
        if wanted:
            marks = ",".join("?" for _ in wanted)
            where.append(f"status IN ({marks})")
            params.extend(wanted)
        rows = self._query(
            f"SELECT * FROM user_bond WHERE {' AND '.join(where)} "
            "ORDER BY status = 'current' DESC, since DESC, id DESC LIMIT ?",
            (*params, max(1, int(limit))),
        )
        return [dict(row) for row in rows]

    def get_user_bond(self, *, bond_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM user_bond WHERE id = ?", (int(bond_id),))
        return dict(rows[0]) if rows else None

    def close_user_bond(self, *, bond_id: int, until: float | None = None, status: str = "past") -> bool:
        cursor = self._execute(
            "UPDATE user_bond SET status = ?, until = ?, updated_at = ? WHERE id = ?",
            (str(status), float(until or time.time()), time.time(), int(bond_id)),
        )
        return bool(cursor.rowcount)

    def delete_user_bond(self, *, bond_id: int) -> bool:
        cursor = self._execute("DELETE FROM user_bond WHERE id = ?", (int(bond_id),))
        return bool(cursor.rowcount)

    def add_affinity_log(
        self,
        *,
        group_id: str,
        user_id: str,
        delta: float,
        value_after: float,
        reason: str = "",
        source: str = "",
        at: float | None = None,
    ) -> int:
        cursor = self._execute(
            "INSERT INTO affinity_log (group_id, user_id, at, delta, value_after, reason, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                group_id,
                user_id,
                float(at if at is not None else time.time()),
                float(delta),
                float(value_after),
                str(reason or ""),
                str(source or ""),
            ),
        )
        return int(cursor.lastrowid or 0)

    def list_affinity_logs(
        self, *, group_id: str, user_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM affinity_log WHERE group_id = ? AND user_id = ? "
            "ORDER BY at DESC, id DESC LIMIT ?",
            (group_id, user_id, max(1, int(limit))),
        )
        return [dict(row) for row in rows]

    def add_trust_observation(
        self,
        *,
        group_id: str,
        person_id: str,
        delta: float,
        kind: str = "advice",
        value_after: float = 0.0,
        evidence: str = "",
        source_kind: str = "",
        source_id: str = "",
        reason: str = "",
        applied: bool = True,
        at: float | None = None,
    ) -> bool:
        """记一条信赖观测；**同一个来源只收一次**。

        返回 ``True`` = 这次真的记下了（调用方可以去改信赖值）；
        ``False`` = 这个 ``(source_kind, source_id, person_id)`` 已经结算过，
        调用方必须**原地停手**，不许再加分——幂等全靠这一条 SQL 的唯一约束。
        """

        cursor = self._execute(
            "INSERT INTO trust_observations (group_id, person_id, kind, delta, value_after, "
            "evidence, source_kind, source_id, reason, applied, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(source_kind, source_id, person_id) DO NOTHING",
            (
                str(group_id or ""),
                str(person_id or ""),
                str(kind or "advice"),
                float(delta),
                float(value_after or 0.0),
                str(evidence or ""),
                str(source_kind or ""),
                str(source_id or ""),
                str(reason or ""),
                int(bool(applied)),
                float(at if at is not None else time.time()),
            ),
        )
        return bool(cursor.rowcount)

    def list_trust_observations(
        self, *, group_id: str, person_id: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        """这个人最近的信赖观测（倒序）：调试与"为什么涨/跌"用。"""

        rows = self._query(
            "SELECT * FROM trust_observations WHERE group_id = ? AND person_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (str(group_id or ""), str(person_id or ""), max(1, int(limit))),
        )
        return [dict(row) for row in rows]

    def open_follow_up(self, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return open_follow_up(self._conn, **kwargs)

    def get_open_follow_up(self, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return get_open_follow_up(self._conn, **kwargs)

    def list_due_follow_ups(self, **kwargs: Any) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            return list_due_follow_ups(self._conn, **kwargs)

    def bump_follow_up(self, follow_up_id: Any, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return bump_follow_up(self._conn, follow_up_id, **kwargs)

    def close_follow_up(self, follow_up_id: Any, **kwargs: Any) -> int:
        with self._lock:
            self._ensure_open()
            return close_follow_up(self._conn, follow_up_id, **kwargs)

    def cancel_follow_ups(self, **kwargs: Any) -> int:
        with self._lock:
            self._ensure_open()
            return cancel_follow_ups(self._conn, **kwargs)

    def add_commitment(self, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return add_commitment(self._conn, **kwargs)

    def due_commitments(self, **kwargs: Any) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            return due_commitments(self._conn, **kwargs)

    def list_commitments(self, **kwargs: Any) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            return list_commitments(self._conn, **kwargs)

    def nudge_commitment(self, commitment_id: Any, **kwargs: Any) -> int:
        with self._lock:
            self._ensure_open()
            return nudge_commitment(self._conn, commitment_id, **kwargs)

    def close_commitment(self, commitment_id: Any, **kwargs: Any) -> int:
        with self._lock:
            self._ensure_open()
            return close_commitment(self._conn, commitment_id, **kwargs)

    def upsert_temp_session(self, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return upsert_temp_session(self._conn, **kwargs)

    def get_temp_session(self, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return get_temp_session(self._conn, **kwargs)

    def list_temp_sessions(self, **kwargs: Any) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            return list_temp_sessions(self._conn, **kwargs)

    def list_due_temp_sessions(self, **kwargs: Any) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            return list_due_temp_sessions(self._conn, **kwargs)

    def bump_temp_session_rounds(self, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return bump_temp_session_rounds(self._conn, **kwargs)

    def finish_temp_session(self, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return finish_temp_session(self._conn, **kwargs)

    def extend_temp_session(self, **kwargs: Any) -> int:
        with self._lock:
            self._ensure_open()
            return extend_temp_session(self._conn, **kwargs)

    def set_temp_session_archived(self, **kwargs: Any) -> int:
        with self._lock:
            self._ensure_open()
            return set_temp_session_archived(self._conn, **kwargs)

    def set_temp_session_origin(self, **kwargs: Any) -> int:
        with self._lock:
            self._ensure_open()
            return set_temp_session_origin(self._conn, **kwargs)
