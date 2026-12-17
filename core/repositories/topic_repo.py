"""Repository module: topic_repo."""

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
from ._base import _SCHEMA_META_DDL, _TransactionConnection, _float_or, _int_or, _json_dict, _json_list, _json_object_text, _json_text_list, _meme_int, _meme_text, _now_or, _run_ddl, _strict_json_object, ensure_schema_meta, get_schema_version, pack_vector, set_schema_version

_SOURCE_EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS source_events (
    event_id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL DEFAULT '',
    origin_session_id TEXT NOT NULL DEFAULT '',
    sender_id TEXT NOT NULL DEFAULT '',
    event_kind TEXT NOT NULL DEFAULT '',
    occurred_at REAL NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    reality_kind TEXT NOT NULL DEFAULT 'real',
    visibility_json TEXT NOT NULL DEFAULT '{}',
    operation_id TEXT NOT NULL DEFAULT '',
    schema_version INTEGER NOT NULL DEFAULT 1,
    deleted_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_source_events_scope
    ON source_events (scope_id, occurred_at);
-- 部分唯一索引：只对非空 operation_id 生效（大量事件本来就没有 operation_id）
CREATE UNIQUE INDEX IF NOT EXISTS idx_source_events_operation
    ON source_events (operation_id) WHERE operation_id != '';
"""


_SOURCE_EVENTS_SOFT_DELETE_DDL = """
ALTER TABLE source_events ADD COLUMN deleted_at REAL NOT NULL DEFAULT 0;
"""


def _migrate_source_event_soft_delete(conn: sqlite3.Connection) -> None:
    """给老库的 ``source_events`` 补 ``deleted_at``（幂等；补过就什么都不做）。

    为什么要这一列：来源被**撤回/纠错**时，派生出来的谈资要跟着作废（清单 §2.4 的
    「来源撤回连坐」），而"这条来源还算不算数"必须是一个**存在库里的事实**，
    不能靠删行——删了行就再也说不清"当时到底有没有这一条"。
    """

    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='source_events'"
    ).fetchone():
        return
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(source_events)")}
    if "deleted_at" in columns:
        return
    try:
        conn.execute(_SOURCE_EVENTS_SOFT_DELETE_DDL)
        conn.commit()
    except sqlite3.Error:  # pragma: no cover - 并发补列时别人已经加上了
        conn.rollback()


def _source_event_row(row: Any) -> dict[str, Any]:
    """source_events 一行 → dict（payload / visibility 解成对象，坏 JSON 降级空 dict）。"""

    item = dict(row)
    for key in (
        "event_id",
        "scope_id",
        "origin_session_id",
        "sender_id",
        "event_kind",
        "reality_kind",
        "operation_id",
    ):
        item[key] = str(item.get(key) or "")
    try:
        item["occurred_at"] = float(item.get("occurred_at") or 0.0)
    except (TypeError, ValueError):
        item["occurred_at"] = 0.0
    try:
        item["schema_version"] = int(item.get("schema_version") or 0)
    except (TypeError, ValueError):
        item["schema_version"] = 0
    item["payload"] = _json_dict(item.get("payload_json"))
    item["visibility"] = _json_dict(item.get("visibility_json"))
    return item


def record_source_event(conn: sqlite3.Connection, event: Any) -> bool:
    """登记一条输入事件（``INSERT OR IGNORE``）。

    **返回 True 表示这次真的插进去了，False 表示这条 event_id 已经存在**
    ——这就是 X03 去重的证据，不是「操作成功/失败」。

    传进来的可以是 :class:`core.source_events.SourceEvent`，也可以是任何能
    被 ``SourceEvent.from_row`` 吃下的行（dict / sqlite3.Row）。``event_id`` 为空
    （"不知道身份"）时不写库，直接返回 False：空身份由调用方按保守规则处理，
    不在这里造一个假身份。
    """

    row = event.to_row() if hasattr(event, "to_row") else SourceEvent.from_row(event).to_row()
    event_id = str(row.get("event_id") or "").strip()
    if not event_id:
        return False
    cursor = conn.execute(
        "INSERT OR IGNORE INTO source_events (event_id, scope_id, origin_session_id, sender_id,"
        " event_kind, occurred_at, payload_json, reality_kind, visibility_json, operation_id,"
        " schema_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            event_id,
            str(row.get("scope_id") or ""),
            str(row.get("origin_session_id") or ""),
            str(row.get("sender_id") or ""),
            str(row.get("event_kind") or ""),
            float(row.get("occurred_at") or 0.0),
            str(row.get("payload_json") or "{}"),
            str(row.get("reality_kind") or REALITY_REAL),
            str(row.get("visibility_json") or "{}"),
            str(row.get("operation_id") or ""),
            int(row.get("schema_version") or SOURCE_EVENTS_SCHEMA_VERSION),
        ),
    )
    conn.commit()
    return int(cursor.rowcount or 0) > 0


def _cell_of(row: Any, key: str, default: Any = "") -> Any:
    """从任意行形状里取一列（dict / sqlite3.Row / 对象都认，坏形状给 default）。"""

    if row is None:
        return default
    if isinstance(row, Mapping):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return getattr(row, key, default)


def set_source_event_visibility(
    conn: sqlite3.Connection, event: Any, visibility: Mapping[str, Any]
) -> bool:
    with _storage_transaction(conn):
        return _set_source_event_visibility(_TransactionConnection(conn), event, visibility)


def _set_source_event_visibility(
    conn: sqlite3.Connection, event: Any, visibility: Mapping[str, Any]
) -> bool:
    """把一条来源事件的可见性声明写进 ``visibility_json``（清单 §2.2）。

    返回 True 表示这次真的落库了。**"它已经在库里、但当时没有声明"** 也要补写——
    这正是登记谈资时顺手给来源补声明的场景（``record_source_event`` 是
    ``INSERT OR IGNORE``，只补不覆盖正文）。

    **只写更严**：新声明会与库里已存的声明取最严（见 :func:`merge_visibility`），
    所以"先按 normal 记过、后来才发现是私密"能收紧，反过来收不松——模型只能建议
    更严的限制（计划 §1 第 4 条）。

    **空声明不写**（T8）：没传 / ``{}`` / 全 None 表示"这次没有声明"，不是"声明
    谁都不许看"；这种调用直接返回 False，一行都不碰（根因与历史数据修复见
    :func:`_migrate_source_visibility_empty_declaration_repair`）。
    """

    event_id = _source_event_id_of(event)
    if not event_id:
        return False
    if is_empty_declaration(visibility):
        return False
    existing: dict[str, Any] = {}
    present = False
    if _source_events_has_visibility(conn):
        row = conn.execute(
            "SELECT visibility_json FROM source_events WHERE event_id = ?", (event_id,)
        ).fetchone()
        if row is not None:
            present = True
            existing = _json_dict(row["visibility_json"])
    merged = merge_visibility(existing, visibility)
    payload = json.dumps(dict(merged), ensure_ascii=False, default=str, sort_keys=True)
    unchanged = existing == dict(merged)
    if not present:
        # 库里还没有这条事件：只补一条**只带可见性**的门牌，
        # 不去编造正文字段（"不知道身份/正文"的来源由调用方按保守规则处理）。
        conn.execute(
            "INSERT OR IGNORE INTO source_events (event_id, scope_id, origin_session_id,"
            " visibility_json, schema_version) VALUES (?, ?, ?, ?, ?)",
            (
                event_id,
                str(_cell_of(event, "scope_id", "") or merged.get("scope") or ""),
                str(_cell_of(event, "origin_session_id", "") or merged.get("origin_session_id") or ""),
                payload,
                SOURCE_EVENTS_SCHEMA_VERSION,
            ),
        )
    else:
        conn.execute(
            "UPDATE source_events SET visibility_json = ?, policy_revision = policy_revision + "
            "? WHERE event_id = ?",
            (payload, 0 if unchanged else 1, event_id),
        )
    conn.commit()
    return True


def _source_event_id_of(event: Any) -> str:
    """行 / 字典 / 对象 / **裸 id 字符串** → event_id（取不到就是空串）。

    允许裸字符串是为了让调用方少写一层 ``{"event_id": ...}``：这个函数的入参
    语义本来就是"哪条来源"，不是"一整行来源"。
    """

    if isinstance(event, str):
        return event.strip()
    return str(_cell_of(event, "event_id", "")).strip()


def _source_events_has_visibility(conn: sqlite3.Connection) -> bool:
    """``source_events`` 建出来没有（没建出来就别去查它）。"""

    return bool(
        conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='source_events'"
        ).fetchone()
    )


def source_event_visibility(conn: sqlite3.Connection, event_id: str) -> dict[str, Any]:
    """按 event_id 精确读一条来源的可见性声明（读不到 / 坏 JSON → ``{}``）。

    ``{}`` 的含义是**"库里没有这条来源，或者它从来没声明过"**——调用方必须把它
    当成"查不到许可"来处理，而不是当成"公开"（清单 §2.3 的 fail-closed）。
    """

    target = str(event_id or "").strip()
    if not target or not _source_events_has_visibility(conn):
        return {}
    row = conn.execute(
        "SELECT visibility_json FROM source_events WHERE event_id = ?", (target,)
    ).fetchone()
    if row is None:
        return {}
    return _json_dict(row["visibility_json"])


def source_events_visibility(
    conn: sqlite3.Connection, event_ids: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """按候选 ID 批量精确查可见性声明（清单 §2.3：不再靠"前 1000 条"当全量）。

    只返回**真的在库里**的那些 id；没查到的 id 由调用方按"读不出来 → 不推荐"处理。
    返回 ``{event_id: visibility}``，重复 id 只查一次。
    """

    wanted = []
    seen: set[str] = set()
    for raw in event_ids or ():
        key = str(raw or "").strip()
        if key and key not in seen:
            seen.add(key)
            wanted.append(key)
    if not wanted or not _source_events_has_visibility(conn):
        return {}
    found: dict[str, dict[str, Any]] = {}
    step = 200  # 离 SQLite 的变量上限还有很大余量，也避免一条 SQL 太长
    for start in range(0, len(wanted), step):
        chunk = wanted[start : start + step]
        marks = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT event_id, visibility_json FROM source_events WHERE event_id IN ({marks})",
            tuple(chunk),
        ).fetchall()
        for row in rows:
            found[str(row["event_id"])] = _json_dict(row["visibility_json"])
    return found


def soft_delete_source_event(conn: sqlite3.Connection, event_id: str, *, now: float = 0.0) -> bool:
    """软删一条来源事件（清单 §2.4 的"来源撤回"）。

    soft delete 只是**阻止未来使用**，不删行、不删原始消息（计划 §4）：
    这样"当时到底说过没有"永远还在，而派生出来的谈资可以借它作废。
    返回 True 表示这次真的把它标成了已撤回。
    """

    target = str(event_id or "").strip()
    if not target or not _source_events_has_deleted_at_column(conn):
        return False
    cursor = conn.execute(
        "UPDATE source_events SET deleted_at = ? WHERE event_id = ? AND COALESCE(deleted_at, 0) = 0",
        (float(now or 0.0), target),
    )
    conn.commit()
    return int(cursor.rowcount or 0) > 0


def _source_events_has_deleted_at_column(conn: sqlite3.Connection) -> bool:
    """``source_events`` 有没有软删列（老库可能还没迁移过）。"""

    if not _source_events_has_visibility(conn):
        return False
    try:
        return "deleted_at" in {row["name"] for row in conn.execute("PRAGMA table_info(source_events)")}
    except sqlite3.Error:  # pragma: no cover
        return False


def retract_source_event(
    conn: sqlite3.Connection, event_id: str, *, now: float = 0.0
) -> list[str]:
    """撤回一条来源，并**连坐**作废由它派生出来的谈资（清单 §2.4）。

    返回这次被连坐作废的 ``topic_id``（可能为空）。"发现来源错了"和"用户要求别再用
    这件事"都走这里：来源标软删，派生谈资转 ``deleted``——否则谈资池里那一条会一直
    被当成有效素材讲下去，而它的事实来源已经不算数了。
    """

    target = str(event_id or "").strip()
    if not target:
        return []
    with _storage_transaction(conn):
        stamp = float(now or time.time())
        cursor = conn.execute('UPDATE source_events SET deleted_at=?,policy_revision=policy_revision+1 '
                              'WHERE event_id=? AND COALESCE(deleted_at,0)=0', (stamp, target))
        if not cursor.rowcount:
            return []
        # The proxy suppresses commit in the legacy helper, preserving atomicity.
        return _db_override('soft_delete_topics_for_source_event', soft_delete_topics_for_source_event)(_TransactionConnection(conn), target)


def soft_delete_topics_for_source_event(conn: sqlite3.Connection, event_id: str) -> list[str]:
    """把"引用了这条来源"的谈资全部软删，返回被删的 ``topic_id``。

    判定用 JSON 里的 id 精确匹配（``"<event_id>"`` 连着引号查），而不是 LIKE 模糊
    匹配：来源 id 之间常有公共前缀，模糊匹配会误伤别人的谈资。
    """

    target = str(event_id or "").strip()
    if not target:
        return []
    rows = conn.execute(
        "SELECT topic_id FROM topics WHERE status != ? AND EXISTS "
        "(SELECT 1 FROM json_each(CASE WHEN json_valid(source_event_ids_json) "
        "THEN source_event_ids_json ELSE '[]' END) WHERE value = ?)",
        (TOPIC_DELETED, target),
    ).fetchall()
    removed: list[str] = []
    for row in rows:
        topic_id = str(row["topic_id"] or "")
        if not topic_id:
            continue
        cursor = conn.execute(
            "UPDATE topics SET status = ?, version = version + 1 WHERE topic_id = ? AND status != ?",
            (TOPIC_DELETED, topic_id, TOPIC_DELETED),
        )
        if int(cursor.rowcount or 0) > 0:
            removed.append(topic_id)
    conn.commit()
    return removed


def get_source_event(conn: sqlite3.Connection, event_id: str) -> dict[str, Any] | None:
    """按 event_id 取一条（``payload`` / ``visibility`` 已经解成对象）。"""

    target = str(event_id or "").strip()
    if not target:
        return None
    row = conn.execute(
        "SELECT * FROM source_events WHERE event_id = ?", (target,)
    ).fetchone()
    return _source_event_row(row) if row is not None else None


def list_source_events(
    conn: sqlite3.Connection, *, scope_id: str = "", since: float = 0.0, limit: int = 100
) -> list[dict[str, Any]]:
    """按发生时间升序取一段事件（``scope_id`` 为空表示不限范围）。

    ``limit`` 上限 500：这个表会一直长，别让一次查询把整个历史拉进内存。
    """

    sql = "SELECT * FROM source_events"
    where: list[str] = []
    params: list[Any] = []
    if str(scope_id or ""):
        where.append("scope_id = ?")
        params.append(str(scope_id))
    try:
        floor = float(since or 0.0)
    except (TypeError, ValueError):
        floor = 0.0
    if floor:
        where.append("occurred_at >= ?")
        params.append(floor)
    if where:
        sql += " WHERE " + " AND ".join(where)
    try:
        size = int(limit)
    except (TypeError, ValueError):
        size = 100
    sql += " ORDER BY occurred_at ASC, event_id ASC LIMIT ?"
    params.append(max(1, min(size, 500)))
    return [_source_event_row(row) for row in conn.execute(sql, tuple(params))]


def list_source_events_window(
    conn: sqlite3.Connection,
    *,
    after_seq: int = 0,
    to_seq: int = 0,
    limit: int = 200,
    scope_id: str = "",
    session_ids: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """按**登记顺序**取 ``(after_seq, to_seq]`` 这一段输入事件（阶段F1）。

    游标是单调的登记序号（sqlite 的 ``rowid``），不是发生时间：时间会被回拨、
    也会并列，序号不会。``to_seq`` 为 0 表示"一直取到最新"；调用方通常先冻结
    一个 ``to_seq`` 再读，整理期间新到的事件留到下一次作业（计划 §10 F1）。
    返回的每一行都带 ``seq``。
    """

    try:
        low = max(0, int(after_seq or 0))
    except (TypeError, ValueError):
        low = 0
    try:
        high = max(0, int(to_seq or 0))
    except (TypeError, ValueError):
        high = 0
    try:
        size = int(limit)
    except (TypeError, ValueError):
        size = 200
    scope = str(scope_id or "").strip()
    sids: list[str] = []
    for sid in session_ids or ():
        item = str(sid or "").strip()
        if item and item not in sids:
            sids.append(item)
    sql = "SELECT rowid AS seq, * FROM source_events WHERE rowid > ?"
    params: list[Any] = [low]
    if high:
        sql += " AND rowid <= ?"
        params.append(high)
    filters: list[str] = []
    if scope:
        filters.append("scope_id = ?")
        params.append(scope)
    if sids:
        placeholders = ", ".join("?" for _ in sids)
        filters.append(f"origin_session_id IN ({placeholders})")
        params.extend(sids)
    if filters:
        sql += " AND (" + " OR ".join(filters) + ")"
    sql += " ORDER BY rowid ASC LIMIT ?"
    params.append(max(1, min(size, 500)))
    return [_source_event_row(row) for row in conn.execute(sql, tuple(params))]


def latest_source_event_seq(conn: sqlite3.Connection) -> int:
    """当前最新的登记序号（一条都没有时是 0）。"""

    row = conn.execute(
        "SELECT COALESCE(MAX(rowid), 0) AS seq FROM source_events"
    ).fetchone()
    return int(row[0] or 0) if row is not None else 0


_APPLIED_OPERATIONS_DDL = """
CREATE TABLE IF NOT EXISTS applied_operations (
    operation_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    applied_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_applied_operations_session
    ON applied_operations (session_id, applied_at);
"""


def _migrate_applied_operations(conn: sqlite3.Connection) -> None:
    """建 ``applied_operations``（幂等：空库 / 旧库 / 已迁移库都能跑）。"""

    try:
        conn.executescript(_APPLIED_OPERATIONS_DDL)
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


def record_operations(
    conn: sqlite3.Connection,
    keys: Iterable[str],
    *,
    kind: str = "",
    session_id: str = "",
    now: float = 0.0,
) -> set[str]:
    """抢一批 operation key，返回**这次真正认领到的**那些。

    已经记过的 key 抢不到（``INSERT OR IGNORE`` + ``rowcount``），调用方据此
    跳过重复提交。空 key 不算数也不抢。在事务里调用时不会提前提交。
    """

    claimed: set[str] = set()
    for key in keys or ():
        value = str(key or "")
        if not value:
            continue
        cursor = conn.execute(
            "INSERT OR IGNORE INTO applied_operations"
            " (operation_key, kind, session_id, applied_at) VALUES (?, ?, ?, ?)",
            (value, str(kind or ""), str(session_id or ""), float(now or 0.0)),
        )
        if cursor.rowcount:
            claimed.add(value)
    conn.commit()
    return claimed


def has_operation(conn: sqlite3.Connection, key: str) -> bool:
    """这个幂等键是不是已经记过了（**只读**：不抢占、不写库）。"""

    value = str(key or "")
    if not value:
        return False
    row = conn.execute(
        "SELECT 1 FROM applied_operations WHERE operation_key = ? LIMIT 1", (value,)
    ).fetchone()
    return row is not None


def list_applied_operations(
    conn: sqlite3.Connection, *, session_id: str = "", limit: int = 200
) -> list[dict[str, Any]]:
    """已经结算过的 operation key（面板/排查用，新的在前）。"""

    size = max(1, min(int(limit or 200), 1000))
    if str(session_id or ""):
        rows = conn.execute(
            "SELECT * FROM applied_operations WHERE session_id = ?"
            " ORDER BY applied_at DESC, operation_key DESC LIMIT ?",
            (str(session_id), size),
        )
    else:
        rows = conn.execute(
            "SELECT * FROM applied_operations"
            " ORDER BY applied_at DESC, operation_key DESC LIMIT ?",
            (size,),
        )
    return [dict(row) for row in rows]


def count_source_events(conn: sqlite3.Connection, *, scope_id: str = "") -> int:
    """这个范围里已经登记了多少条事件。"""


    if str(scope_id or ""):
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM source_events WHERE scope_id = ?", (str(scope_id),)
        ).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) AS c FROM source_events").fetchone()
    return int(row[0] or 0) if row is not None else 0


def attach_operation(
    conn: sqlite3.Connection, event_id: str, operation_id: str
) -> bool:
    """给已存在的事件补上 operation_id。

    ``False`` 有三种情况：事件不存在、参数为空、或**该 operation_id 已被别的事件
    占用**（部分唯一索引 ``idx_source_events_operation`` 抛 ``sqlite3.IntegrityError``，
    这里捕获后回滚，绝不覆盖原归属）。
    """

    target = str(event_id or "").strip()
    operation = str(operation_id or "").strip()
    if not target or not operation:
        return False
    try:
        cursor = conn.execute(
            "UPDATE source_events SET operation_id = ? WHERE event_id = ?",
            (operation, target),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return False
    return int(cursor.rowcount or 0) > 0


def find_event_by_operation(
    conn: sqlite3.Connection, operation_id: str
) -> dict[str, Any] | None:
    """operation 幂等查询：这个 operation_id 已经落在哪条事件上了。"""

    operation = str(operation_id or "").strip()
    if not operation:
        return None
    row = conn.execute(
        "SELECT * FROM source_events WHERE operation_id = ? LIMIT 1", (operation,)
    ).fetchone()
    return _source_event_row(row) if row is not None else None


def _migrate_source_events(conn: sqlite3.Connection) -> None:
    """建 ``source_events`` / ``schema_meta`` 并写版本号。

    可重复调用：空库、只有旧表的旧库、已迁移过的库都能跑，重复执行不报错、
    不丢数据；失败整体回滚（旧库保持可用）后把异常抛出去，不静默降级。
    """

    try:
        conn.executescript(_SOURCE_EVENTS_DDL + _SCHEMA_META_DDL)
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise
    if get_schema_version(conn) < SOURCE_EVENTS_SCHEMA_VERSION:
        set_schema_version(conn, SOURCE_EVENTS_SCHEMA_VERSION)


_SHARES_DDL = """
CREATE TABLE IF NOT EXISTS shares (
    share_id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    information_revision INTEGER NOT NULL DEFAULT 0,
    session_id TEXT NOT NULL DEFAULT '',
    communicative_act TEXT NOT NULL DEFAULT '',
    operation_id TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    media_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'accepted',
    platform_message_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL DEFAULT 0,
    sent_at REAL
);
CREATE INDEX IF NOT EXISTS idx_shares_scope
    ON shares (scope_id, created_at);
CREATE INDEX IF NOT EXISTS idx_shares_source
    ON shares (source_id, information_revision);
CREATE INDEX IF NOT EXISTS idx_shares_session
    ON shares (session_id, created_at);
"""


def _share_row(row: Any) -> dict[str, Any] | None:
    """shares 一行 → dict（两个 id 列表解成数组，坏 JSON 降级空列表）。"""

    if row is None:
        return None
    item = dict(row)
    for key in (
        "share_id",
        "scope_id",
        "source_id",
        "session_id",
        "communicative_act",
        "operation_id",
        "content_hash",
        "text",
        "status",
    ):
        item[key] = str(item.get(key) or "")
    for key in ("information_revision",):
        try:
            item[key] = int(item.get(key) or 0)
        except (TypeError, ValueError):
            item[key] = 0
    try:
        item["created_at"] = float(item.get("created_at") or 0.0)
    except (TypeError, ValueError):
        item["created_at"] = 0.0
    sent = item.get("sent_at")
    try:
        item["sent_at"] = None if sent is None else float(sent)
    except (TypeError, ValueError):
        item["sent_at"] = None
    item["media_ids"] = _json_text_list(item.get("media_ids_json"))
    item["platform_message_ids"] = _json_text_list(
        item.get("platform_message_ids_json")
    )
    return item


def record_share(conn: sqlite3.Connection, share: Any) -> bool:
    """登记一次分享（``INSERT OR IGNORE``）。

    **返回 True 表示这次真的插进去了，False 表示同一件事已经登记过**（``share_id``
    已存在）或**根本拿不出身份**（不编一个假 key 塞进库里）。

    传进来的可以是 :class:`core.source_events.Share`，也可以是任何能被
    ``Share.from_row`` 吃下的行（dict / sqlite3.Row）。``share_id`` 为空时按
    ``share_id_for(...)`` 从 scope / session / 来源 / revision / 用途 / 正文 hash
    现算——同一个 operation 重复提交仍落到同一行。
    """

    row = share.to_row() if hasattr(share, "to_row") else Share.from_row(share).to_row()
    share_id = str(row.get("share_id") or "").strip()
    scope_id = str(row.get("scope_id") or "")
    source_id = str(row.get("source_id") or "")
    session_id = str(row.get("session_id") or "")
    communicative_act = str(row.get("communicative_act") or "")
    operation_id = str(row.get("operation_id") or "")
    content_hash = str(row.get("content_hash") or "")
    try:
        revision = int(row.get("information_revision") or 0)
    except (TypeError, ValueError):
        revision = 0
    if not share_id:
        share_id = share_id_for(
            scope_id=scope_id,
            session_id=session_id,
            source_id=source_id,
            information_revision=revision,
            communicative_act=communicative_act,
            operation_id=operation_id,
            content_hash=content_hash,
        )
    if not share_id:
        return False
    status = str(row.get("status") or "") or SEND_ACCEPTED
    # 失败 / 无法确认的发送**不算分享**："对方没听到"不能进登记（计划 §5 A2 / X04）。
    # 库层直接挡掉，避免调用方手滑；accepted / delivered / legacy_observed 才落库。
    if status in (SEND_FAILED, SEND_UNKNOWN):
        return False
    try:
        created_at = float(row.get("created_at") or 0.0)
    except (TypeError, ValueError):
        created_at = 0.0
    sent_at = row.get("sent_at")
    try:
        sent_at = None if sent_at is None else float(sent_at)
    except (TypeError, ValueError):
        sent_at = None
    cursor = conn.execute(
        "INSERT OR IGNORE INTO shares (share_id, scope_id, source_id, information_revision,"
        " session_id, communicative_act, operation_id, content_hash, text, media_ids_json,"
        " status, platform_message_ids_json, created_at, sent_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            share_id,
            scope_id,
            source_id,
            revision,
            session_id,
            communicative_act,
            operation_id,
            content_hash,
            str(row.get("text") or ""),
            json.dumps(_json_text_list(row.get("media_ids_json")), ensure_ascii=False),
            str(row.get("status") or "") or SEND_ACCEPTED,
            json.dumps(
                _json_text_list(row.get("platform_message_ids_json")),
                ensure_ascii=False,
            ),
            created_at,
            sent_at,
        ),
    )
    conn.commit()
    return cursor.rowcount == 1


def get_share(conn: sqlite3.Connection, share_id: str) -> dict[str, Any] | None:
    """按 ``share_id`` 取一行；没有就是 ``None``。"""

    target = str(share_id or "").strip()
    if not target:
        return None
    row = conn.execute("SELECT * FROM shares WHERE share_id = ?", (target,)).fetchone()
    return _share_row(row)


def list_shares(
    conn: sqlite3.Connection,
    *,
    scope_id: str = "",
    source_id: str = "",
    session_id: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    """按 scope / 来源 / 会话筛，时间倒序，``limit`` 上限（默认 100）。"""

    sql = "SELECT * FROM shares"
    where: list[str] = []
    args: list[Any] = []
    if str(scope_id or ""):
        where.append("scope_id = ?")
        args.append(str(scope_id))
    if str(source_id or ""):
        where.append("source_id = ?")
        args.append(str(source_id))
    if str(session_id or ""):
        where.append("session_id = ?")
        args.append(str(session_id))
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC, share_id DESC LIMIT ?"
    try:
        count = max(1, int(limit))
    except (TypeError, ValueError):
        count = 100
    args.append(count)
    return [_share_row(row) or {} for row in conn.execute(sql, tuple(args)).fetchall()]


def count_shares(
    conn: sqlite3.Connection,
    *,
    scope_id: str = "",
    source_id: str = "",
    session_id: str = "",
) -> int:
    """同 :func:`list_shares` 的筛法，返回条数。"""

    sql = "SELECT COUNT(*) AS c FROM shares"
    where: list[str] = []
    args: list[Any] = []
    if str(scope_id or ""):
        where.append("scope_id = ?")
        args.append(str(scope_id))
    if str(source_id or ""):
        where.append("source_id = ?")
        args.append(str(source_id))
    if str(session_id or ""):
        where.append("session_id = ?")
        args.append(str(session_id))
    if where:
        sql += " WHERE " + " AND ".join(where)
    row = conn.execute(sql, tuple(args)).fetchone()
    return int(row[0]) if row is not None else 0


def shares_for_source(
    conn: sqlite3.Connection, source_id: str, *, revision: int | None = None
) -> list[dict[str, Any]]:
    """某一来源（``source_id``）已经分享过的记录，时间倒序。

    ``revision`` 给了就只看这一版——阶段 C 用它判断"这份信息的这一版是不是已经
    介绍过了"（X12：同一 revision 不重复介绍）。
    """

    target = str(source_id or "").strip()
    if not target:
        return []
    if revision is None:
        rows = conn.execute(
            "SELECT * FROM shares WHERE source_id = ?"
            " ORDER BY created_at DESC, share_id DESC",
            (target,),
        ).fetchall()
    else:
        try:
            number = int(revision)
        except (TypeError, ValueError):
            return []
        rows = conn.execute(
            "SELECT * FROM shares WHERE source_id = ? AND information_revision = ?"
            " ORDER BY created_at DESC, share_id DESC",
            (target, number),
        ).fetchall()
    return [_share_row(row) or {} for row in rows]


def mark_share_sent(
    conn: sqlite3.Connection,
    share_id: str,
    *,
    status: str = "",
    platform_message_ids: Any = (),
    sent_at: float | None = None,
) -> bool:
    """补一次分享的送达事实（``accepted`` → ``delivered`` + 平台消息 id）。

    只改 ``status`` / ``platform_message_ids`` / ``sent_at``，**绝不**动
    ``source_id`` / ``information_revision`` / ``content_hash``（"说过什么"是事实，
    回执只是补充）。True = 真的改到了行。
    """

    target = str(share_id or "").strip()
    if not target:
        return False
    sets: list[str] = []
    args: list[Any] = []
    if str(status or ""):
        sets.append("status = ?")
        args.append(str(status))
    ids = _json_text_list(platform_message_ids)
    if ids:
        sets.append("platform_message_ids_json = ?")
        args.append(json.dumps(ids, ensure_ascii=False))
    if sent_at is not None:
        try:
            sets.append("sent_at = ?")
            args.append(float(sent_at))
        except (TypeError, ValueError):
            pass
    if not sets:
        return False
    args.append(target)
    cursor = conn.execute(
        f"UPDATE shares SET {', '.join(sets)} WHERE share_id = ?", tuple(args)
    )
    conn.commit()
    return cursor.rowcount == 1


def ensure_shares(conn: sqlite3.Connection) -> None:
    """建 ``shares`` 与索引（幂等）。"""

    conn.executescript(_SHARES_DDL)
    conn.commit()


def _migrate_shares(conn: sqlite3.Connection) -> None:
    """建 ``shares``（可重复调用；失败整体回滚后把异常抛出去）。"""

    try:
        conn.executescript(_SHARES_DDL)
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


_TOPICS_DDL = """
CREATE TABLE IF NOT EXISTS topics (
    topic_id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL DEFAULT '',
    episode_id TEXT NOT NULL DEFAULT '',
    source_event_ids_json TEXT NOT NULL DEFAULT '[]',
    information_revision INTEGER NOT NULL DEFAULT 1,
    summary TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}',
    source_kind TEXT NOT NULL DEFAULT 'chat',
    status TEXT NOT NULL DEFAULT 'available',
    pinned INTEGER NOT NULL DEFAULT 0,
    expires_at REAL,
    importance REAL NOT NULL DEFAULT 0,
    user_edited INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    schema_version INTEGER NOT NULL DEFAULT 1
);
-- 按范围取 / 按范围 + 状态取（会话维度归一到 scope_id，见上面的注）
CREATE INDEX IF NOT EXISTS idx_topics_scope_status
    ON topics (scope_id, status);
-- 按范围 + 信息版本取（"这份信息的第几版落库了"）
CREATE INDEX IF NOT EXISTS idx_topics_scope_revision
    ON topics (scope_id, information_revision);
-- 分页/快照的稳定排序键（与 experience._sort_key 同序：updated_at, topic_id）
CREATE INDEX IF NOT EXISTS idx_topics_page
    ON topics (updated_at DESC, topic_id DESC);
-- 按段落回查（episode_id 是可选的经历分段标记）
CREATE INDEX IF NOT EXISTS idx_topics_episode
    ON topics (episode_id);
"""


_SHARE_CLAIMS_DDL = f"""
CREATE TABLE IF NOT EXISTS share_claims (
    claim_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    session_id TEXT NOT NULL DEFAULT '',
    intent_class TEXT NOT NULL DEFAULT '',
    owner_operation_id TEXT NOT NULL DEFAULT '',
    lease_until REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active'
);
-- 并发抢锁的兜底：同一 (source_id, revision, session_id) 至多一个活跃 claim。
-- 部分唯一索引只约束 status='active' 的行，done / released / expired 的历史行可以并存。
CREATE UNIQUE INDEX IF NOT EXISTS idx_share_claims_active
    ON share_claims (source_id, revision, session_id)
    WHERE status = '{CLAIM_ACTIVE}';
CREATE INDEX IF NOT EXISTS idx_share_claims_source
    ON share_claims (source_id, revision);
CREATE INDEX IF NOT EXISTS idx_share_claims_session
    ON share_claims (session_id, status);
-- 过期清理扫的就是"还是活跃 + 租约已到期"这一片
CREATE INDEX IF NOT EXISTS idx_share_claims_lease
    ON share_claims (status, lease_until);
"""


def _as_topic_row(topic: Any) -> dict[str, Any] | None:
    """任意行（:class:`Topic` / dict / ``sqlite3.Row``）→ ``to_row()`` 形状的 dict。

    认不出来的（None、字符串、结构不对的东西）给 ``None``，调用方据此返回 False：
    **不编一条空谈资塞进库里**（同 ``record_share`` 不编假 share_id 的口径）。
    """

    try:
        if hasattr(topic, "to_row"):
            return dict(topic.to_row())
        return dict(Topic.from_row(topic).to_row())
    except (TypeError, ValueError, AttributeError, KeyError, IndexError):
        return None


def _as_claim_row(claim: Any) -> dict[str, Any] | None:
    """同 :func:`_as_topic_row`，换成 :class:`ShareClaim`。"""

    try:
        if hasattr(claim, "to_row"):
            return dict(claim.to_row())
        return dict(ShareClaim.from_row(claim).to_row())
    except (TypeError, ValueError, AttributeError, KeyError, IndexError):
        return None


def _topic_row(row: Any) -> dict[str, Any] | None:
    """``topics`` 一行 → dict（键与 :meth:`Topic.to_row` 一致，JSON 列保持文本）。

    JSON 列**原样**给字符串：返回的 dict 直接喂 ``Topic.from_row`` 就能还原
    ``details`` / ``corrections`` / ``source_event_ids``，中间不再解一次再拼一次。
    """

    if row is None:
        return None
    item = dict(row)
    for key in (
        "topic_id",
        "scope_id",
        "episode_id",
        "source_event_ids_json",
        "summary",
        "details_json",
        "source_kind",
        "status",
    ):
        item[key] = str(item.get(key) or "")
    for key, default in (
        ("information_revision", 1),
        ("pinned", 0),
        ("user_edited", 0),
        ("version", 1),
        ("schema_version", EXPERIENCE_SCHEMA_VERSION),
    ):
        item[key] = _int_or(item.get(key), default)
    for key in ("importance", "created_at", "updated_at"):
        item[key] = _float_or(item.get(key), 0.0)
    expires = item.get("expires_at")
    item["expires_at"] = None if expires is None else _float_or(expires, 0.0)
    return item


def _claim_row(row: Any) -> dict[str, Any] | None:
    """``share_claims`` 一行 → dict（键与 :meth:`ShareClaim.to_row` 一致）。"""

    if row is None:
        return None
    item = dict(row)
    for key in (
        "claim_id",
        "source_id",
        "session_id",
        "intent_class",
        "owner_operation_id",
        "status",
    ):
        item[key] = str(item.get(key) or "")
    item["revision"] = _int_or(item.get("revision"), 0)
    item["lease_until"] = _float_or(item.get("lease_until"), 0.0)
    return item


def ensure_topics(conn: sqlite3.Connection) -> None:
    """建 ``topics`` / ``share_claims`` 与索引（幂等，一个事务）。"""

    _run_ddl(conn, _TOPICS_DDL + _SHARE_CLAIMS_DDL)


def _migrate_topics(conn: sqlite3.Connection) -> None:
    """建 ``topics`` / ``share_claims`` 并把 ``schema_meta.schema_version`` 推到阶段C。

    可重复调用：空库、没有这两张表的旧库、已迁移过的库都能跑，旧数据一行不动。
    版本号**只增不减**（已经不小于 :data:`EXPERIENCE_SCHEMA_VERSION` 时一个字节
    都不写）；失败整体回滚（旧库保持可用）后把异常抛出去，不静默降级。
    """

    _run_ddl(conn, _TOPICS_DDL + _SHARE_CLAIMS_DDL + _SCHEMA_META_DDL)
    if get_schema_version(conn) < EXPERIENCE_SCHEMA_VERSION:
        set_schema_version(conn, EXPERIENCE_SCHEMA_VERSION)


def record_topic(conn: sqlite3.Connection, topic: Any) -> bool:
    """登记一条谈资（``INSERT OR IGNORE``）。

    **True = 这次真的插进去了**；False = 同一个 ``topic_id`` 已经登记过，或者
    ``topic_id`` 为空 / 这行认不出来 / ``status`` 不在
    :data:`core.experience.TOPIC_STATUSES` 里 / ``source_kind`` 不在
    :data:`core.experience.SOURCE_KINDS` 里（认不出就不落库，不编一条空谈资）。

    传进来的可以是 :class:`core.experience.Topic`，也可以是任何能被
    ``Topic.from_row`` 吃下的行（``get_topic`` 的返回值 / dict / ``sqlite3.Row``），
    所以"读出来改一改再写回去"不用手工拼列。
    """

    row = _as_topic_row(topic)
    if row is None:
        return False
    topic_id = str(row.get("topic_id") or "").strip()
    if not topic_id:
        return False
    status = str(row.get("status") or "") or TOPIC_AVAILABLE
    if status not in TOPIC_STATUSES:
        return False
    source_kind = str(row.get("source_kind") or "") or SOURCE_KIND_CHAT
    if source_kind not in SOURCE_KINDS:
        return False
    expires = row.get("expires_at")
    cursor = conn.execute(
        "INSERT OR IGNORE INTO topics (topic_id, scope_id, episode_id,"
        " source_event_ids_json, information_revision, summary, details_json, source_kind,"
        " status, pinned, expires_at, importance, user_edited, version, created_at,"
        " updated_at, schema_version)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            topic_id,
            str(row.get("scope_id") or ""),
            str(row.get("episode_id") or ""),
            json.dumps(
                _json_text_list(row.get("source_event_ids_json")), ensure_ascii=False
            ),
            _int_or(row.get("information_revision"), 1),
            str(row.get("summary") or ""),
            _json_object_text(row.get("details_json")),
            source_kind,
            status,
            1 if _int_or(row.get("pinned"), 0) else 0,
            None if expires is None else _float_or(expires, 0.0),
            _float_or(row.get("importance"), 0.0),
            1 if _int_or(row.get("user_edited"), 0) else 0,
            _int_or(row.get("version"), 1),
            _float_or(row.get("created_at"), 0.0),
            _float_or(row.get("updated_at"), 0.0),
            _int_or(row.get("schema_version"), EXPERIENCE_SCHEMA_VERSION),
        ),
    )
    conn.commit()
    return int(cursor.rowcount or 0) > 0


def get_topic(conn: sqlite3.Connection, topic_id: str) -> dict[str, Any] | None:
    """按 ``topic_id`` 取一行；没有就是 ``None``。

    软删除的行**照样取得到**（行还在），要不要用看 ``status``——默认查询会把它
    藏起来，这里不藏，审计和恢复都要靠它。
    """

    target = str(topic_id or "").strip()
    if not target:
        return None
    row = conn.execute("SELECT * FROM topics WHERE topic_id = ?", (target,)).fetchone()
    return _topic_row(row)


def _topic_filters(
    *, session_id: str = "", scope_id: str = "", status: str = "", source_kind: str = ""
) -> tuple[list[str], list[Any]]:
    """``list_topics`` / ``count_topics`` 共用的 WHERE 片段。

    坑：``topics`` 表**没有 session_id 列**（列名必须等于 ``Topic.to_row()`` 的键，
    而 ``Topic`` 上只有 ``scope_id`` / ``episode_id``），会话维度落在 ``shares`` /
    ``share_claims`` 上。engine 的 ``scope_id(session_id)`` 在没分组时就等于
    ``session_id``，所以这里把 ``session_id`` 当**范围兜底**：只有没给 ``scope_id``
    时才拿它去比 ``scope_id``（``scope_id`` 优先）。分了组的会话要按组查，得由调用方
    自己换算成 ``scope_id``——库层没有分组表，不猜。

    ``status`` 不给（空串）时**排除软删除的行**；要看被删的，显式传 ``deleted``。
    """

    where: list[str] = []
    args: list[Any] = []
    target_scope = str(scope_id or "")
    target_session = str(session_id or "")
    if target_scope:
        where.append("scope_id = ?")
        args.append(target_scope)
    elif target_session:
        where.append("scope_id = ?")
        args.append(target_session)
    wanted = str(status or "")
    if wanted:
        where.append("status = ?")
        args.append(wanted)
    else:
        where.append("status != ?")
        args.append(TOPIC_DELETED)
    if source_kind:
        # Topic's persisted primary classification, not UI labels or event_kind.
        where.append('source_kind = ?')
        args.append(str(source_kind))
    return where, args


def list_topics(
    conn: sqlite3.Connection,
    *,
    session_id: str = "",
    scope_id: str = "",
    status: str = "",
    cursor: str = "",
    now: float = 0.0,
    limit: int = 100,
    source_kind: str = "",
) -> list[dict[str, Any]]:
    """按范围 / 状态筛谈资，``updated_at DESC, topic_id DESC``（与分页游标同序）。

    默认**不返回软删除**（``status=deleted``）的行；``limit`` 至少 1，默认 100。
    筛法与坑见 :func:`_topic_filters`。

    ``cursor`` 是上一页最后一条的**位置**（见 :func:`encode_topic_cursor`）：给了它
    就只查严格排在它后面的行——SQL 层下推，不再"把前 1000 条读进内存再切片"
    （清单 §2.5 / 计划 §4）。``now`` 大于 0 时额外跳过**已经到有效期**的非置顶行，
    这样过期的谈资连"读出来"这一步都到不了，不靠调用方自觉。

    排序键是 ``(updated_at, topic_id)`` 双键倒序，所以游标必须带两个值：只带
    ``topic_id`` 会在"同一秒写过很多条"时跳行或重复（见 :func:`_topic_cursor_clause`）。
    """

    where, args = _topic_filters(
        session_id=session_id, scope_id=scope_id, status=status, source_kind=source_kind
    )
    stamp = 0.0
    try:
        stamp = float(now or 0.0)
    except (TypeError, ValueError):
        stamp = 0.0
    if stamp > 0:
        where.append("(pinned != 0 OR expires_at IS NULL OR expires_at > ?)")
        args.append(stamp)
    clause, cursor_args = _topic_cursor_clause(cursor)
    if clause:
        where.append(clause)
        args.extend(cursor_args)
    sql = "SELECT * FROM topics WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC, topic_id DESC LIMIT ?"
    try:
        count = max(1, int(limit))
    except (TypeError, ValueError):
        count = 100
    args.append(count)
    return [_topic_row(row) or {} for row in conn.execute(sql, tuple(args)).fetchall()]


def encode_topic_cursor(row: Any) -> str:
    """一行谈资 → 分页游标（``"<updated_at>|<topic_id>"``，与 ``list_topics`` 同序）。

    ``updated_at`` 用 ``repr(float)`` 存：它必须能**逐字**还原成同一个浮点数，
    否则"小于游标"的比较会在边界上跳行或重复。
    """

    updated = _float_or(_cell_of(row, "updated_at", 0.0), 0.0)
    topic_id = str(_cell_of(row, "topic_id", "") or "")
    if not topic_id:
        return ""
    return f"{updated!r}|{topic_id}"


def _topic_cursor_clause(cursor: str) -> tuple[str, list[Any]]:
    """游标 → SQL 条件（只认自己写的形状；认不出的游标当"没有游标"）。"""

    raw = str(cursor or "").strip()
    if not raw:
        return "", []
    head, _, tail = raw.partition("|")
    if not tail:
        # 只有 id 的旧形状：退化成"id 排在它后面"，不猜时间
        return "topic_id < ?", [head]
    try:
        updated = float(head)
    except (TypeError, ValueError):
        return "topic_id < ?", [tail]
    return "(updated_at < ? OR (updated_at = ? AND topic_id < ?))", [updated, updated, tail]


def list_visible_topics(
    conn: sqlite3.Connection,
    *,
    session_id: str = "",
    scope_id: str = "",
    status: str = "",
    now: float = 0.0,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """:func:`list_topics` 的"只要能用的"版本：**连 expired 的都不返回**。

    主动候选是"现在要拿去说的话"，所以它要比页面列表更严：过期的、已经软删的
    都不该进候选池（清单 §2.4）。状态列写死的 ``!= deleted`` 与 ``!= expired``
    是为了让"忘了读 expires_at"也不可能把过期素材推出去。
    """

    stamp = 0.0
    try:
        stamp = float(now or 0.0)
    except (TypeError, ValueError):
        stamp = 0.0
    where, args = _topic_filters(
        session_id=session_id, scope_id=scope_id, status=status or TOPIC_AVAILABLE
    )
    if stamp > 0:
        where.append("(pinned != 0 OR expires_at IS NULL OR expires_at > ?)")
        args.append(stamp)
    sql = "SELECT * FROM topics WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC, topic_id DESC LIMIT ?"
    try:
        count = max(1, int(limit))
    except (TypeError, ValueError):
        count = 100
    args.append(count)
    return [_topic_row(row) or {} for row in conn.execute(sql, tuple(args)).fetchall()]


def count_topics(
    conn: sqlite3.Connection,
    *,
    session_id: str = "",
    scope_id: str = "",
    status: str = "",
    source_kind: str = "",
    now: float = 0.0,
) -> int:
    """同 :func:`list_topics` 的筛法（不含 ``limit``），返回条数。"""

    where, args = _topic_filters(
        session_id=session_id, scope_id=scope_id, status=status, source_kind=source_kind
    )
    if float(now) > 0:
        where.append('(pinned != 0 OR expires_at IS NULL OR expires_at > ?)')
        args.append(float(now))
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM topics WHERE " + " AND ".join(where), tuple(args)
    ).fetchone()
    return int(row[0] or 0) if row is not None else 0


def expire_topics_due(conn: sqlite3.Connection, *, now: float) -> int:
    """把到期谈资批量转 ``expired``，返回条数（清单 §2.4 的"按时转状态"）。

    权威判定放在 SQL 里，而不是只在内存池上过一遍：池子只装了"前 1000 条"那个
    快照，快照之后新建的谈资它根本看不见，靠它过期会**漏掉**——而漏掉的恰恰是
    最该按时清掉的那几条（刚登记的）。所以 tick 调的是这个函数。

    只动 ``available`` 且 ``expires_at <= now`` 的行；``pinned`` 豁免（"固定只
    影响自然过期"，与 ``TopicPool.expire_due`` 同口径）。``version`` 跟着 +1，
    这样页面上"刚过了一会儿"看得出版本变了。
    """

    stamp = 0.0
    try:
        stamp = float(now or 0.0)
    except (TypeError, ValueError):
        stamp = 0.0
    if stamp <= 0:
        return 0
    cursor = conn.execute(
        "UPDATE topics SET status = ?, version = version + 1 "
        "WHERE status = ? AND pinned = 0 AND expires_at IS NOT NULL AND expires_at <= ?",
        (TOPIC_EXPIRED, TOPIC_AVAILABLE, stamp),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def update_topic(
    conn: sqlite3.Connection, topic: Any, *, expected_version: int | None = None
) -> bool:
    """整行覆盖写一条谈资，带**乐观锁**。

    - ``expected_version`` 给了就只更新 ``version`` 正好等于它的那一行
      （``WHERE topic_id = ? AND version = ?``）：**版本冲突返回 False，库里的行
      一个字段都不动**，调用方重新读一次再改。
    - 不论给不给 ``expected_version``，``version`` 都**不许回退**
      （``WHERE version <= 新 version``）：拿旧快照去覆盖新版本一律 False。
    - 行不存在 / ``topic_id`` 为空 / 认不出的输入 / 状态或来源类型不在词表里，
      也是 False（同 :func:`record_topic` 的"认不出就不写"口径）。

    整行覆盖是为了让"读出来 → 改 → 写回"这条路上没有半截更新；要改单个字段就
    拿 ``get_topic`` 的行改完再传回来。
    """

    row = _as_topic_row(topic)
    if row is None:
        return False
    topic_id = str(row.get("topic_id") or "").strip()
    if not topic_id:
        return False
    status = str(row.get("status") or "") or TOPIC_AVAILABLE
    if status not in TOPIC_STATUSES:
        return False
    source_kind = str(row.get("source_kind") or "") or SOURCE_KIND_CHAT
    if source_kind not in SOURCE_KINDS:
        return False
    version = _int_or(row.get("version"), 1)
    if expected_version is not None and version < _int_or(expected_version, 0):
        return False
    expires = row.get("expires_at")
    sql = (
        "UPDATE topics SET scope_id = ?, episode_id = ?, source_event_ids_json = ?,"
        " information_revision = ?, summary = ?, details_json = ?, source_kind = ?,"
        " status = ?, pinned = ?, expires_at = ?, importance = ?, user_edited = ?,"
        " version = ?, created_at = ?, updated_at = ?, schema_version = ?"
        " WHERE topic_id = ? AND version <= ?"
    )
    args: list[Any] = [
        str(row.get("scope_id") or ""),
        str(row.get("episode_id") or ""),
        json.dumps(
            _json_text_list(row.get("source_event_ids_json")), ensure_ascii=False
        ),
        _int_or(row.get("information_revision"), 1),
        str(row.get("summary") or ""),
        _json_object_text(row.get("details_json")),
        source_kind,
        status,
        1 if _int_or(row.get("pinned"), 0) else 0,
        None if expires is None else _float_or(expires, 0.0),
        _float_or(row.get("importance"), 0.0),
        1 if _int_or(row.get("user_edited"), 0) else 0,
        version,
        _float_or(row.get("created_at"), 0.0),
        _float_or(row.get("updated_at"), 0.0),
        _int_or(row.get("schema_version"), EXPERIENCE_SCHEMA_VERSION),
        topic_id,
        version,
    ]
    if expected_version is not None:
        sql += " AND version = ?"
        args.append(_int_or(expected_version, -1))
    cursor = conn.execute(sql, tuple(args))
    conn.commit()
    return int(cursor.rowcount or 0) > 0


def delete_topic(conn: sqlite3.Connection, topic_id: str, *, soft: bool = True) -> bool:
    """删一条谈资；``soft=True``（默认）是**软删除**。

    软删除只把 ``status`` 改成 ``deleted`` 并把 ``version`` +1（手上还拿着旧版本的
    写入者立刻变成版本冲突），行本身留着，默认查询不再返回它；已经删过的再删一次
    返回 False。``soft=False`` 才是真 DELETE。

    库里不取时钟，所以软删除**不动** ``updated_at``；要留删除时间由调用方改完
    （或先用 :func:`update_topic` 写一版）再说。
    """

    target = str(topic_id or "").strip()
    if not target:
        return False
    if soft:
        cursor = conn.execute(
            "UPDATE topics SET status = ?, version = version + 1"
            " WHERE topic_id = ? AND status != ?",
            (TOPIC_DELETED, target, TOPIC_DELETED),
        )
    else:
        cursor = conn.execute("DELETE FROM topics WHERE topic_id = ?", (target,))
    conn.commit()
    return int(cursor.rowcount or 0) > 0


def record_claim(conn: sqlite3.Connection, claim: Any) -> bool:
    """抢一个续说 key（``INSERT OR IGNORE``）。

    **True = 真的抢到了**；False = 这个 ``(source_id, revision, session_id)`` 已经有
    活跃 claim（部分唯一索引 ``idx_share_claims_active`` 拦下，并发下也只有一个赢家；
    失败**不抛**，抢不到就是抢不到）、``claim_id`` 推不出来（来源和会话都空，不编假
    key）、状态不在 :data:`core.experience.CLAIM_STATUSES` 里，或 ``claim_id`` 已存在。

    ``claim_id`` 为空时按 :func:`core.experience.claim_id_for` 从
    ``(source_id, revision, session_id)`` 现算——与纯逻辑
    ``FollowupCoordinator.claim_id()`` 是同一个 key，先抢后落库不会错位。
    """

    row = _as_claim_row(claim)
    if row is None:
        return False
    source_id = str(row.get("source_id") or "")
    session_id = str(row.get("session_id") or "")
    revision = _int_or(row.get("revision"), 0)
    claim_id = str(row.get("claim_id") or "").strip()
    if not claim_id:
        if not source_id.strip() and not session_id.strip():
            return False
        claim_id = claim_id_for(
            source_id=source_id.strip(),
            revision=revision,
            session_id=session_id.strip(),
        )
    status = str(row.get("status") or "") or CLAIM_ACTIVE
    if status not in CLAIM_STATUSES:
        return False
    try:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO share_claims (claim_id, source_id, revision,"
            " session_id, intent_class, owner_operation_id, lease_until, status)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                claim_id,
                source_id,
                revision,
                session_id,
                str(row.get("intent_class") or ""),
                str(row.get("owner_operation_id") or ""),
                _float_or(row.get("lease_until"), 0.0),
                status,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:  # pragma: no cover - OR IGNORE 已经先兜一层
        conn.rollback()
        return False
    return int(cursor.rowcount or 0) > 0


def get_claim(conn: sqlite3.Connection, claim_id: str) -> dict[str, Any] | None:
    """按 ``claim_id`` 取一行；没有就是 ``None``（历史状态照样取得到）。"""

    target = str(claim_id or "").strip()
    if not target:
        return None
    row = conn.execute(
        "SELECT * FROM share_claims WHERE claim_id = ?", (target,)
    ).fetchone()
    return _claim_row(row)


def list_claims(
    conn: sqlite3.Connection,
    *,
    source_id: str = "",
    session_id: str = "",
    status: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    """按来源 / 会话 / 状态筛续说 claim，``limit`` 默认 100。

    表里没有创建时间列，排序用 ``lease_until DESC, claim_id DESC``（租约最晚的在
    最前，同值按 id 稳定）；``status`` 空串表示不筛状态（**活跃和历史都返回**，
    要看"谁抢到了"就传 ``active``）。
    """

    sql = "SELECT * FROM share_claims"
    where: list[str] = []
    args: list[Any] = []
    if str(source_id or ""):
        where.append("source_id = ?")
        args.append(str(source_id))
    if str(session_id or ""):
        where.append("session_id = ?")
        args.append(str(session_id))
    if str(status or ""):
        where.append("status = ?")
        args.append(str(status))
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY lease_until DESC, claim_id DESC LIMIT ?"
    try:
        count = max(1, int(limit))
    except (TypeError, ValueError):
        count = 100
    args.append(count)
    return [_claim_row(row) or {} for row in conn.execute(sql, tuple(args)).fetchall()]


def update_claim(conn: sqlite3.Connection, claim: Any) -> bool:
    """整行覆盖写一个 claim（状态在行内流转：``active`` → ``done`` / ``released`` / ``expired``）。

    False 四种情况：``claim_id`` 为空、找不到那一行、状态不在
    :data:`core.experience.CLAIM_STATUSES` 里，以及**改完会撞上"同一 key 至多一个
    活跃"的部分唯一索引**（``sqlite3.IntegrityError`` 捕获后回滚，绝不静默把别人的
    活跃 claim 挤掉）。
    """

    row = _as_claim_row(claim)
    if row is None:
        return False
    claim_id = str(row.get("claim_id") or "").strip()
    if not claim_id:
        return False
    status = str(row.get("status") or "") or CLAIM_ACTIVE
    if status not in CLAIM_STATUSES:
        return False
    try:
        cursor = conn.execute(
            "UPDATE share_claims SET source_id = ?, revision = ?, session_id = ?,"
            " intent_class = ?, owner_operation_id = ?, lease_until = ?, status = ?"
            " WHERE claim_id = ?",
            (
                str(row.get("source_id") or ""),
                _int_or(row.get("revision"), 0),
                str(row.get("session_id") or ""),
                str(row.get("intent_class") or ""),
                str(row.get("owner_operation_id") or ""),
                _float_or(row.get("lease_until"), 0.0),
                status,
                claim_id,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return False
    return int(cursor.rowcount or 0) > 0


def expire_claims(
    conn: sqlite3.Connection, *, now: float, ttl: float | None = None
) -> int:
    """把过期的活跃 claim 标成 ``expired``，返回本次改到几条。

    判定口径与纯逻辑 ``FollowupCoordinator.expire_due`` 一致：还是 ``active`` **且**
    ``lease_until <= now`` 才算过期——活着的租约绝不动。``now`` 必须由调用方显式传
    （库里不取时钟）；``now`` 不是数字时返回 0，什么都不动。

    ``ttl`` 与 ``FollowupCoordinator.claim`` 里的 ttl 同义（**租期**），只对
    ``lease_until`` 没写过（``<= 0``）的行生效：给了正数表示这些行按"从 ``now`` 起
    还有 ttl 秒租期"算，**这次不清**；不给就按上面的口径一起清掉。
    """

    try:
        stamp = float(now)
    except (TypeError, ValueError):
        return 0
    sql = "UPDATE share_claims SET status = ? WHERE status = ? AND lease_until <= ?"
    args: list[Any] = [CLAIM_EXPIRED, CLAIM_ACTIVE, stamp]
    grace = None if ttl is None else _float_or(ttl, 0.0)
    if grace is not None and grace > 0:
        sql += " AND lease_until > 0"
    cursor = conn.execute(sql, tuple(args))
    conn.commit()
    return int(cursor.rowcount or 0)


TOPICS_STORAGE_VERSION = 3


_DECISION_STATUSES = frozenset({'pending', 'decided_silent', 'ready_to_send',
                              'partially_sent', 'sent', 'failed', 'cancelled'})


_PROCESSED_STATUSES = frozenset({'decided_silent', 'sent', 'cancelled'})


DECISION_SILENT_RECLAIM_SECONDS = 30.0


_RECEIPT_STATUSES = frozenset({'generated', 'accepted', 'delivered', 'failed', 'unknown', 'cancelled'})


_TOPICS_STORAGE_DDL = """
CREATE INDEX IF NOT EXISTS idx_topics_scope_page ON topics(scope_id, status, updated_at DESC, topic_id DESC);
CREATE TABLE IF NOT EXISTS decision_batches (
 decision_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, session_id TEXT NOT NULL,
 config_version TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 created_at REAL NOT NULL, updated_at REAL NOT NULL, error TEXT NOT NULL DEFAULT '',
 side_effects_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS decision_inputs (
 scope_id TEXT NOT NULL, session_id TEXT NOT NULL, event_id TEXT NOT NULL,
 event_seq INTEGER NOT NULL, decision_id TEXT NOT NULL,
 PRIMARY KEY(scope_id,session_id,event_id)
);
CREATE INDEX IF NOT EXISTS idx_decision_inputs_batch ON decision_inputs(decision_id,event_seq);
CREATE INDEX IF NOT EXISTS idx_source_scope_session_seq ON source_events(scope_id,origin_session_id);
CREATE TABLE IF NOT EXISTS processed_cursors (
 scope_id TEXT NOT NULL, session_id TEXT NOT NULL, event_seq INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(scope_id,session_id)
);
CREATE TABLE IF NOT EXISTS outbox_segments (
 segment_id TEXT PRIMARY KEY, decision_id TEXT NOT NULL, target_session_id TEXT NOT NULL,
 text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'generated', receipt_id TEXT NOT NULL DEFAULT '',
 platform_message_ids_json TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL,
 updated_at REAL NOT NULL, error TEXT NOT NULL DEFAULT '', attempt_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_outbox_decision ON outbox_segments(decision_id,status);
CREATE TABLE IF NOT EXISTS outbox_topic_mappings (
 segment_id TEXT NOT NULL, topic_id TEXT NOT NULL, information_revision INTEGER NOT NULL,
 policy_revision INTEGER NOT NULL, source_ids_json TEXT NOT NULL,
 PRIMARY KEY(segment_id,topic_id)
);
CREATE TABLE IF NOT EXISTS plan_execution_cancellations (
 execution_id TEXT PRIMARY KEY, association_json TEXT NOT NULL, cancelled_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS segment_exposure_finalizations (
 segment_id TEXT PRIMARY KEY, communicative_act TEXT NOT NULL, finalized_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS topic_claims (
 scope_id TEXT NOT NULL, source_id TEXT NOT NULL, revision INTEGER NOT NULL,
 session_id TEXT NOT NULL, usage_family TEXT NOT NULL, owner_operation_id TEXT NOT NULL,
 lease_until REAL NOT NULL, status TEXT NOT NULL DEFAULT 'active',
 PRIMARY KEY(scope_id,source_id,revision,session_id,usage_family)
);
"""


@contextlib.contextmanager
def _storage_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Works with both raw connections and Database.transaction's commit proxy."""
    owned = not conn.in_transaction
    if owned:
        conn.execute('BEGIN IMMEDIATE')
    try:
        yield conn
    except BaseException:
        if owned:
            conn.rollback()
        raise
    else:
        if owned:
            conn.commit()


def _migrate_topics_storage(conn: sqlite3.Connection) -> None:
    # A separate meta key avoids breaking existing domain schema versions.
    with _storage_transaction(conn):
        columns = {str(row[1]) for row in conn.execute('PRAGMA table_info(source_events)')}
        if 'policy_revision' not in columns:
            conn.execute('ALTER TABLE source_events ADD COLUMN policy_revision INTEGER NOT NULL DEFAULT 1')
        for statement in _db_override('_TOPICS_STORAGE_DDL', _TOPICS_STORAGE_DDL).split(';'):
            if statement.strip():
                conn.execute(statement)
        # T0-b：孤儿决策回收按 (created_at, status) 找候选。老库在这里补建，
        # ``IF NOT EXISTS`` 保证空库 / 旧库 / 已迁移库重复跑都不报错。
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_decision_batches_created'
            ' ON decision_batches(created_at, status)'
        )
        batch_columns = {str(row[1]) for row in conn.execute('PRAGMA table_info(decision_batches)')}
        if 'outbox_sealed' not in batch_columns:
            conn.execute('ALTER TABLE decision_batches ADD COLUMN outbox_sealed INTEGER NOT NULL DEFAULT 0')
            # Historical completed work remains completed; pending legacy work
            # must explicitly finish its producer, never guess completion.
            conn.execute("UPDATE decision_batches SET outbox_sealed=1 WHERE status='sent'")
        if 'released_inputs_json' not in batch_columns:
            conn.execute("ALTER TABLE decision_batches ADD COLUMN released_inputs_json TEXT NOT NULL DEFAULT '[]'")
        segment_columns = {str(row[1]) for row in conn.execute('PRAGMA table_info(outbox_segments)')}
        if 'communicative_act' not in segment_columns:
            conn.execute("ALTER TABLE outbox_segments ADD COLUMN communicative_act TEXT NOT NULL DEFAULT 'reference'")
            conn.execute('UPDATE outbox_segments SET communicative_act=(SELECT communicative_act FROM segment_exposure_finalizations f '
                         'WHERE f.segment_id=outbox_segments.segment_id) WHERE EXISTS '
                         '(SELECT 1 FROM segment_exposure_finalizations f WHERE f.segment_id=outbox_segments.segment_id)')
        conn.execute("INSERT INTO schema_meta(key,value) VALUES('topics_storage_version',?) "
                     "ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),excluded.value)",
                     (TOPICS_STORAGE_VERSION,))


def _exact_ids(values: Iterable[str]) -> list[str]:
    if isinstance(values, str):
        values = [values]
    return list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))


def _id_chunks(values: Iterable[str]) -> Iterator[list[str]]:
    ids = _exact_ids(values)
    for start in range(0, len(ids), 400):
        yield ids[start:start + 400]


def query_topics_metadata(conn: sqlite3.Connection, *, scope_id: str,
                          query_terms: Iterable[str], now: float, status: str = 'available',
                          source_kind: str = '', limit: int = 200,
                          max_metadata_rows: int = 20000, timeout_seconds: float = 0.25) -> dict[str, Any]:
    """Bounded literal lexical shortlist, never an authorization or semantic rank.

    Owns a short deferred read transaction and progress handler. Raw-connection
    callers must not concurrently use the connection or install another handler.
    Database's wrapper serializes access. SQL failures propagate; only our own
    deadline interruption returns partial metadata from completed pages.
    """
    import heapq
    import math
    if not isinstance(scope_id, str) or not isinstance(status, str) or not isinstance(source_kind, str):
        raise ValueError('metadata filters must be strings')
    if isinstance(now, bool) or isinstance(timeout_seconds, bool):
        raise ValueError('invalid metadata time')
    stamp, seconds = float(now), float(timeout_seconds)
    if not math.isfinite(stamp) or not math.isfinite(seconds) or seconds <= 0 or seconds > 10:
        raise ValueError('invalid metadata time/budget')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError('metadata limit must be 1..1000')
    if isinstance(max_metadata_rows, bool) or not isinstance(max_metadata_rows, int) or not 1 <= max_metadata_rows <= 100000:
        raise ValueError('metadata row budget must be 1..100000')
    if isinstance(query_terms, (str, bytes)):
        raise ValueError('metadata terms require an iterable of strings')
    terms = []
    for term_index, term in enumerate(query_terms):
        if term_index >= 128:
            raise ValueError('metadata raw terms exceed budget')
        if not isinstance(term, str):
            raise ValueError('metadata term must be a string')
        term = term.strip()
        if not 2 <= len(term) <= 32:
            raise ValueError('metadata term length must be 2..32')
        if term not in terms:
            terms.append(term)
        if len(terms) > 8 or sum(map(len, terms)) > 128:
            raise ValueError('metadata terms exceed budget')
    if not terms:
        raise ValueError('empty metadata terms use neutral topic pagination')
    patterns = ['%' + term.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%' for term in terms]
    details = "CASE WHEN json_valid(details_json) THEN details_json ELSE '{}' END"
    contexts = "CASE WHEN json_type(" + details + ", '$.details.relevant_contexts')='array' THEN json_extract(" + details + ", '$.details.relevant_contexts') ELSE '[]' END"
    hit = "CASE WHEN substr(summary,1,512) LIKE ? ESCAPE '!' OR EXISTS (SELECT 1 FROM json_each(" + contexts + ") c WHERE CAST(c.key AS INTEGER)<8 AND c.type='text' AND substr(c.value,1,64) LIKE ? ESCAPE '!') THEN 1 ELSE 0 END"
    score_sql = ' + '.join(hit for _ in terms)
    pattern_args = [pattern for pattern in patterns for _ in range(2)]
    where, filter_args = _topic_filters(scope_id=scope_id, status=status, source_kind=source_kind)
    if not scope_id:
        where.append('scope_id=?')
        filter_args.append('')
    if stamp > 0:
        where.append('(pinned != 0 OR expires_at IS NULL OR expires_at > ?)')
        filter_args.append(stamp)
    where.append('rowid>?')
    sql = 'SELECT rowid AS scan_seq,topic_id,information_revision,version,source_kind,importance,updated_at,(' + score_sql + ') AS lexical_hits FROM topics WHERE ' + ' AND '.join(where) + ' ORDER BY rowid LIMIT ?'
    started = time.monotonic()
    deadline = started + seconds
    interrupted = False
    def progress() -> int:
        nonlocal interrupted
        if time.monotonic() >= deadline:
            interrupted = True
            return 1
        return 0
    owned = not conn.in_transaction
    scanned = matched = last_seq = 0
    exhausted = False
    reason = 'metadata_row_budget'
    heap = []
    if owned:
        conn.execute('BEGIN')
    try:
        conn.set_progress_handler(progress, 1000)
        while scanned < max_metadata_rows:
            if time.monotonic() >= deadline:
                reason = 'time_budget'
                break
            size = min(256, max_metadata_rows - scanned)
            try:
                rows = conn.execute(sql, (*pattern_args, *filter_args, last_seq, size)).fetchall()
            except sqlite3.OperationalError as exc:
                if interrupted and 'interrupted' in str(exc).lower():
                    reason = 'time_budget'
                    break
                raise
            for raw in rows:
                row = dict(raw)
                last_seq = row.pop('scan_seq')
                scanned += 1
                if row['lexical_hits'] <= 0:
                    continue
                matched += 1
                for key in ('importance', 'updated_at'):
                    value = _float_or(row[key], 0.0)
                    row[key] = value if math.isfinite(value) else 0.0
                rank = (row['lexical_hits'], row['importance'], row['updated_at'], row['topic_id'])
                entry = (rank, row)
                if len(heap) < limit:
                    heapq.heappush(heap, entry)
                elif rank > heap[0][0]:
                    heapq.heapreplace(heap, entry)
            if len(rows) < size:
                exhausted = True
                reason = 'exhausted'
                break
        # Exact budget-size exhaustion needs one cheap lookahead, not a fake full
        # scan. Handler remains bounded by the same deadline.
        if not exhausted and reason != 'time_budget' and scanned == max_metadata_rows:
            try:
                more = conn.execute('SELECT 1 FROM topics WHERE ' + ' AND '.join(where) + ' LIMIT 1', (*filter_args, last_seq)).fetchone()
                if more is None:
                    exhausted, reason = True, 'exhausted'
            except sqlite3.OperationalError as exc:
                if interrupted and 'interrupted' in str(exc).lower():
                    reason = 'time_budget'
                else:
                    raise
        conn.set_progress_handler(None, 0)
        if owned:
            conn.commit()
    except BaseException:
        conn.set_progress_handler(None, 0)
        if owned:
            conn.rollback()
        raise
    finally:
        conn.set_progress_handler(None, 0)
    truncated = matched > limit
    if exhausted and truncated:
        reason = 'shortlist_limit'
    return {'items': [entry[1] for entry in sorted(heap, key=lambda entry: entry[0], reverse=True)],
            'coverage': {'status': 'complete' if exhausted and not truncated else 'partial',
                         'reason': reason, 'ranking': 'lexical_substring',
                         'consistency': 'request_read_snapshot', 'scanned_metadata_rows': scanned,
                         'matched_metadata_rows': matched, 'shortlist_rows': len(heap),
                         'metadata_exhausted': exhausted, 'shortlist_truncated': truncated,
                         'query_now': stamp, 'field_recipe_version': 1,
                         'semantic_coverage': 'not_measured',
                         'elapsed_seconds': time.monotonic() - started}}


def resolve_topic_page_now(*, scope_id: str, now: float, status: str = '',
                           source_kind: str = '', cursor: str = '', query_version: int = 1) -> float:
    """HTTP pagination adapter: recover frozen time, never relax query bindings.

    Pass the result to BOTH list_topics_page and count_topics. This cursor is not
    an authorization token; callers must still authorize scope independently.
    """
    import base64
    import math
    stamp = float(now)
    if not math.isfinite(stamp):
        raise ValueError('non-finite topic query time')
    if not cursor:
        return stamp
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        binding = payload['binding']
        if not isinstance(binding, list) or len(binding) != 6:
            raise ValueError('invalid topic cursor binding')
        frozen = binding[2]
        if isinstance(frozen, bool) or not isinstance(frozen, (int, float)) or not math.isfinite(frozen):
            raise ValueError('invalid frozen topic query time')
        expected = [str(scope_id), str(status), frozen, int(query_version), TOPICS_STORAGE_VERSION, str(source_kind)]
        if binding != expected:
            raise ValueError('topic cursor binding mismatch')
        at, topic_id = payload['at'], payload['id']
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
            raise ValueError('invalid topic cursor position')
        if not isinstance(topic_id, str) or not topic_id:
            raise ValueError('invalid topic cursor id')
        return float(frozen)
    except (KeyError, TypeError, ValueError, UnicodeError, OverflowError) as exc:
        raise ValueError('invalid or mismatched topic cursor') from exc


def list_topics_page(conn: sqlite3.Connection, *, scope_id: str, status: str = '',
                     now: float = 0.0, cursor: str = '', limit: int = 100,
                     query_version: int = 1, source_kind: str = '') -> dict[str, Any]:
    """Bound composite keyset; changing filters requires restarting at page one.

    now=0 is inventory mode; a positive, fixed now is expiry-filtered mode. The
    cursor freezes that value, not a database snapshot: concurrent edits may move
    rows, so consistent exports must run inside a caller-owned read transaction.
    """
    import base64
    import math
    size = max(1, min(int(limit), 1000))
    stamp = float(now)
    if not math.isfinite(stamp):
        raise ValueError('non-finite topic query time')
    binding = [str(scope_id), str(status), stamp, int(query_version), TOPICS_STORAGE_VERSION, str(source_kind)]
    where, args = _topic_filters(scope_id=scope_id, status=status, source_kind=source_kind)
    if not scope_id:
        # Empty scope is an exact legacy namespace, never an all-scope query.
        where.append('scope_id = ?')
        args.append('')
    if stamp > 0:
        where.append('(pinned != 0 OR expires_at IS NULL OR expires_at > ?)')
        args.append(stamp)
    if cursor:
        try:
            payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
            if payload['binding'] != binding or not math.isfinite(float(payload['at'])):
                raise ValueError('topic cursor binding mismatch')
            topic_id = payload['id']
            if not isinstance(topic_id, str) or not topic_id:
                raise ValueError('invalid topic cursor id')
            at = float(payload['at'])
        except (KeyError, TypeError, ValueError, UnicodeError) as exc:
            raise ValueError('invalid or mismatched topic cursor') from exc
        where.append('(updated_at < ? OR (updated_at = ? AND topic_id < ?))')
        args.extend((at, at, topic_id))
    rows = conn.execute('SELECT * FROM topics WHERE ' + ' AND '.join(where) +
                        ' ORDER BY updated_at DESC, topic_id DESC LIMIT ?', (*args, size + 1)).fetchall()
    more = len(rows) > size
    items = [_topic_row(row) for row in rows[:size]]
    next_cursor = ''
    if more and items:
        last = items[-1]
        next_cursor = base64.urlsafe_b64encode(json.dumps(
            {'binding': binding, 'at': last['updated_at'], 'id': last['topic_id']},
            ensure_ascii=False, separators=(',', ':')).encode()).decode()
    return {'items': items, 'next_cursor': next_cursor, 'has_more': more}


def get_source_events_by_ids(conn: sqlite3.Connection, event_ids: Iterable[str], *,
                             scope_id: str = '') -> dict[str, dict[str, Any]]:
    """Missing IDs are absent; corrupt policy is {}, SQL failure propagates."""
    found = {}
    for ids in _id_chunks(event_ids):
        sql = 'SELECT rowid AS seq,* FROM source_events WHERE event_id IN (' + ','.join('?' for _ in ids) + ')'
        args: list[Any] = list(ids)
        if scope_id:
            sql += ' AND scope_id=?'
            args.append(scope_id)
        for row in conn.execute(sql, args):
            item = _source_event_row(row)
            item['policy_revision'] = int(row['policy_revision'])
            item['deleted_at'] = row['deleted_at']
            found[item['event_id']] = item
    return found


def shares_for_sources(conn: sqlite3.Connection, source_ids: Iterable[str], *, scope_id: str = '',
                       session_id: str = '') -> list[dict[str, Any]]:
    """All exposure rows for a finite source set, with no global row limit."""
    found = []
    for ids in _id_chunks(source_ids):
        sql = 'SELECT * FROM shares WHERE source_id IN (' + ','.join('?' for _ in ids) + ')'
        args: list[Any] = list(ids)
        for column, value in (('scope_id', scope_id), ('session_id', session_id)):
            if value:
                sql += ' AND ' + column + '=?'
                args.append(value)
        found.extend(_share_row(row) for row in conn.execute(sql, args))
    return sorted(found, key=lambda row: (row['created_at'], row['share_id']))


def get_topic_snapshot(conn: sqlite3.Connection, topic_ids: Iterable[str], *, scope_id: str,
                       now: float) -> dict[str, Any]:
    with _storage_transaction(conn):
        topics = {}
        for ids in _id_chunks(topic_ids):
            rows = conn.execute('SELECT * FROM topics WHERE scope_id=? AND status=? '
                                'AND (pinned!=0 OR expires_at IS NULL OR expires_at>?) AND topic_id IN (' +
                                ','.join('?' for _ in ids) + ')', (scope_id, TOPIC_AVAILABLE, float(now), *ids))
            for row in rows:
                topics[row['topic_id']] = _topic_row(row)
        sources = get_source_events_by_ids(conn, [source for row in topics.values()
                        for source in _json_text_list(row['source_event_ids_json'])], scope_id=scope_id)
        return {'topics': topics, 'sources': sources,
                'shares': shares_for_sources(conn, [*topics, *sources], scope_id=scope_id)}


def get_decision(conn: sqlite3.Connection, decision_id: str) -> dict[str, Any] | None:
    row = conn.execute('SELECT * FROM decision_batches WHERE decision_id=?', (decision_id,)).fetchone()
    if row is None:
        return None
    result = dict(row)
    result['inputs'] = [dict(item) for item in conn.execute(
        'SELECT event_id,event_seq FROM decision_inputs WHERE decision_id=? ORDER BY event_seq', (decision_id,))]
    result['side_effects'] = _json_dict(result['side_effects_json'])
    result['released_inputs'] = _json_list(result['released_inputs_json'])
    return result


def _registered_plan_association(conn: sqlite3.Connection, execution_id: str) -> dict[str, str] | None:
    row = conn.execute('SELECT value FROM kv WHERE key=?', ('plan-execution:' + execution_id,)).fetchone()
    if row is None:
        return None
    registration = json.loads(row[0])
    if not isinstance(registration, dict):
        raise ValueError('invalid plan registration object')
    step = registration.get('step', {})
    phase_id = registration.get('phase_id')
    if not phase_id and registration.get('trusted_internal') is True:
        return None  # This narrow phaseful API does not grant internal phase authority.
    if not isinstance(step, dict) or step.get('generation_execution_id') != execution_id or not phase_id or step.get('generation_phase_id') != phase_id:
        raise ValueError('unsupported or invalid phaseful plan registration')
    phase_row = conn.execute('SELECT value FROM kv WHERE key=?', ('generation-phase:' + phase_id,)).fetchone()
    if phase_row is None:
        raise ValueError('missing plan generation phase')
    phase = json.loads(phase_row[0])
    if not isinstance(phase, dict):
        raise ValueError('invalid plan generation phase object')
    parent = get_decision(conn, phase.get('decision_id', ''))
    if not parent or phase.get('phase_id') != phase_id or parent['session_id'] != phase.get('origin_session_id'):
        raise ValueError('plan authority origin mismatch')
    if parent.get('error') == 'cancelled_for_regeneration':
        raise ValueError('released plan generation authority')
    ids = _exact_ids(phase.get('input_event_ids', ()))
    owned = {item['event_id']: item['event_seq'] for item in parent['inputs']}
    sources = get_source_events_by_ids(conn, ids, scope_id=parent['scope_id'])
    if any(event not in owned or event not in sources or sources[event]['origin_session_id'] != parent['session_id'] or sources[event]['seq'] != owned[event] for event in ids):
        raise ValueError('plan authority input snapshot mismatch')
    association = {'execution_id': execution_id, 'authority_decision_id': parent['decision_id'],
                   'generation_phase_id': phase_id, 'scope_id': parent['scope_id'],
                   'origin_session_id': parent['session_id'], 'config_version': registration.get('config_version')}
    if any(not isinstance(value, str) or not value for value in association.values()):
        raise ValueError('invalid plan association fields')
    return association


def _check_plan_child(conn: sqlite3.Connection, decision_id: str) -> bool:
    """Validate explicit registered child; return False for a durable cancellation."""
    row = get_decision(conn, decision_id)
    effects = row['side_effects'] if row else {}
    execution_id = effects.get('execution_id') or decision_id
    association = _registered_plan_association(conn, execution_id)
    if association is None:
        if effects.get('execution_id'):
            raise ValueError('missing explicitly linked plan registration')
        return True
    if execution_id != decision_id:
        raise ValueError('plan child ID must equal execution ID')
    if row:
        if (row['scope_id'], row['session_id'], row['config_version']) != (association['scope_id'], association['origin_session_id'], association['config_version']) or row['inputs']:
            raise ValueError('plan child snapshot mismatch')
        expected = {key: association[key] for key in ('execution_id','authority_decision_id','generation_phase_id')}
        legacy = {key: association[key] for key in ('authority_decision_id','generation_phase_id')}
        if effects not in ({}, legacy, expected):
            raise ValueError('plan child association drift')
        if effects == legacy:
            conn.execute('UPDATE decision_batches SET side_effects_json=? WHERE decision_id=?', (json.dumps(expected), decision_id))
    tombstone = conn.execute('SELECT association_json FROM plan_execution_cancellations WHERE execution_id=?', (execution_id,)).fetchone()
    if tombstone:
        if json.loads(tombstone[0]) != association:
            raise ValueError('cancelled plan association drift')
        return False
    return True


def cancel_plan_execution(conn: sqlite3.Connection, execution_id: str, *, association: dict[str, Any], now: float) -> dict[str, Any]:
    with _storage_transaction(conn):
        registered = _registered_plan_association(conn, execution_id)
        if registered is None or association != registered:
            raise ValueError('plan cancellation association mismatch')
        existing = conn.execute('SELECT association_json FROM plan_execution_cancellations WHERE execution_id=?', (execution_id,)).fetchone()
        if existing and json.loads(existing[0]) != association:
            raise ValueError('plan cancellation association drift')
        _check_plan_child(conn, execution_id)
        conn.execute('INSERT OR IGNORE INTO plan_execution_cancellations VALUES(?,?,?)', (execution_id, _strict_json_object(association), float(now)))
        ids = [row[0] for row in conn.execute("SELECT segment_id FROM outbox_segments WHERE decision_id=? AND status='generated' AND attempt_count=0", (execution_id,))]
        conn.execute("UPDATE outbox_segments SET status='cancelled',error='plan_execution_cancelled',updated_at=? WHERE decision_id=? AND status='generated' AND attempt_count=0", (float(now), execution_id))
        return {'cancelled': True, 'cancelled_segment_ids': ids}


def silent_decision_reclaimable(status: Any, updated_at: Any, now: float) -> bool:
    """这条沉默终态是否已经过了接管窗口（``:data:`DECISION_SILENT_RECLAIM_SECONDS```）。

    ``decided_silent`` 是"当时没接"，不是"办完了"：重投进来的同一批消息超过窗口就
    允许重开；``sent`` / ``cancelled`` 是真正的终态，永远不接管。
    """

    if str(status or '') != 'decided_silent':
        return False
    try:
        stamp = float(updated_at or 0.0)
    except (TypeError, ValueError):
        return False
    try:
        current = float(now or 0.0)
    except (TypeError, ValueError):
        return False
    return current - stamp > DECISION_SILENT_RECLAIM_SECONDS


def begin_decision(conn: sqlite3.Connection, decision_id: str, *, scope_id: str, session_id: str,
                   event_ids: Iterable[str], config_version: str = '', now: float = 0.0,
                   refresh_config_version: bool = False) -> dict[str, Any]:
    """开一次决策（幂等：同一个 ``decision_id`` 再来一次就返回既有那行）。

    ``refresh_config_version``（2026-10-16 真机事故修）：**只有** ``config_version``
    对不上时，把库里那行刷成新值并当同一次决策返回，而不是抛"快照漂移"。

    为什么非要有这个开关，见 ``core/engine.py:_tick_session`` 的 tick 身份：
    ``tick:<scope>:<session>:<world_time+1>`` 里**不含配置版本**，所以玩家一改世界配置
    （哪怕只是加了一个旋钮），同一个 ``world_time`` 的 tick 身份不变、配置哈希变了
    → 守卫抛 ``decision id reused with a different snapshot`` → 这一拍在 ``begin_decision``
    就炸掉、``world_time`` 永远推进不了 → **同一个 id 每 5 秒再炸一次，这个会话从此不动**。
    配置变更是**合法**的新快照（不是漂移），所以这里认它、并且把新版本记下来。

    ``scope_id`` / ``session_id`` / 事件集合对不上仍然抛（那才是真的漂移 / 撞号）；
    事件集合为空且已有 ``side_effects`` 的行照旧原样返回——调用方靠它避免重复产生外部动作。
    """

    ids = _exact_ids(event_ids)
    if not decision_id or not scope_id or not session_id:
        raise ValueError('decision identity requires decision_id/scope_id/session_id')
    with _storage_transaction(conn):
        registered = _registered_plan_association(conn, decision_id)
        if registered:
            if ids or (scope_id, session_id, str(config_version)) != (registered['scope_id'], registered['origin_session_id'], registered['config_version']):
                raise ValueError('plan child creation snapshot mismatch')
            if not _check_plan_child(conn, decision_id):
                raise ValueError('plan execution cancelled')
        existing = get_decision(conn, decision_id)
        if (
            existing is not None
            and (existing['scope_id'], existing['session_id']) == (scope_id, session_id)
            and set(ids) == {item['event_id'] for item in existing['inputs']}
            and not existing['outbox_sealed']
            and silent_decision_reclaimable(existing['status'], existing['updated_at'], now)
        ):
            # 同一条决策（同会话 + 同一组事件）落在沉默终态、且已经过了接管窗口：把这一批
            # 重开成 pending，让调用方照常生成。归属本来就在它名下，不用动 decision_inputs。
            # （真机 2026-10-23：平台把同一条群消息投递了两次，第一次落了 decided_silent，
            # 第二次撞幂等原样返回沉默 → 用户看到的是"她没回"。）
            conn.execute(
                'UPDATE decision_batches SET status=?, config_version=?, updated_at=?, error=? '
                'WHERE decision_id=?',
                (
                    'pending',
                    str(config_version) if refresh_config_version else str(existing.get('config_version') or ''),
                    float(now),
                    '',
                    decision_id,
                ),
            )
            return get_decision(conn, decision_id)
        reclaimed = False
        if (
            existing
            and not existing['inputs']
            and (
                existing['status'] not in _PROCESSED_STATUSES
                # 被打断的那一轮（``cancel_decision_for_regeneration``）：状态是终态
                # ``cancelled``、输入已释放、outbox 没封、没有任何副作用——它就是
                # "什么都没发出去"。同样这几条消息再来一次（会话 + 事件集合算出同一个
                # decision_id）必须能把归属拿回来重做，否则用户看到的就是"被打断之后
                # 那一轮的话永远没人回"（用户 m09370 的例子）。
                or (
                    str(existing.get('error') or '') == 'cancelled_for_regeneration'
                    and not existing['outbox_sealed']
                    and not existing['side_effects']
                )
            )
        ):
            # 这一批的输入曾被后来的一批接管走（见下面的 ``adopted``）：decision_id
            # 由"会话 + 事件集合"唯一决定，能再算出同一个 id 就说明同样的几条消息又
            # 回来了——把归属还回来，别报成"撞号"。
            conn.execute(
                'UPDATE decision_batches SET status=?, config_version=?, updated_at=?, error=? '
                'WHERE decision_id=?',
                ('pending', str(config_version), float(now), '', decision_id),
            )
            existing = get_decision(conn, decision_id)
            reclaimed = True
        if existing and not reclaimed:
            same_identity = (
                (existing['scope_id'], existing['session_id']) == (scope_id, session_id)
                and set(ids) == {item['event_id'] for item in existing['inputs']}
            )
            if same_identity and refresh_config_version:
                if str(existing.get('config_version') or '') != str(config_version):
                    conn.execute(
                        'UPDATE decision_batches SET config_version=?, updated_at=? WHERE decision_id=?',
                        (str(config_version), float(now), decision_id),
                    )
                    existing = get_decision(conn, decision_id)
                return existing
            if (existing['scope_id'], existing['session_id'], existing['config_version']) != (scope_id, session_id, str(config_version)) or set(ids) != {item['event_id'] for item in existing['inputs']}:
                raise ValueError('decision id reused with a different snapshot')
            return existing
        if existing and reclaimed and (existing['scope_id'], existing['session_id']) != (scope_id, session_id):
            raise ValueError('decision id reused with a different snapshot')
        sources = get_source_events_by_ids(conn, ids, scope_id=scope_id)
        if set(sources) != set(ids) or any(item['origin_session_id'] != session_id for item in sources.values()):
            raise ValueError('decision input missing or outside scope/session')
        # 这些事件可能已经挂在别的批次名下：上一轮被打断（REPLY_INTERRUPTED）时它的
        # 消息会被放回待回队列，可 decision_inputs 里的归属还留着。直接 INSERT 会撞
        # PRIMARY KEY，报成一句看不懂的 "UNIQUE constraint failed"（真机 m29：用户发
        # 图+文字，第一条被打断，第二条就再也回不了了）。
        adopted: list[str] = []
        for event_id in ids:
            owner = event_processing_status(conn, event_id, scope_id=scope_id, session_id=session_id)
            if owner is None or owner['decision_id'] == decision_id:
                continue
            if str(owner.get('status') or '') in _PROCESSED_STATUSES and not silent_decision_reclaimable(
                owner.get('status'), owner.get('updated_at'), now
            ):
                # sent / cancelled 是真终态；decided_silent 只有过了接管窗口（它当时没接话，
                # 不是这件事已经办完）才允许把这条消息改判给新批次。
                raise ValueError(
                    f'event already answered by another batch ({owner["decision_id"]})'
                )
            # 旧批次没走完（被打断 / 失败）：这条消息改由这一批回答
            conn.execute(
                'DELETE FROM decision_inputs WHERE scope_id=? AND session_id=? AND event_id=?',
                (scope_id, session_id, event_id),
            )
            adopted.append(str(owner['decision_id']))
        if not reclaimed:
            conn.execute('INSERT INTO decision_batches(decision_id,scope_id,session_id,config_version,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                         (decision_id, scope_id, session_id, str(config_version), float(now), float(now)))
        for event_id in ids:
            conn.execute('INSERT INTO decision_inputs(scope_id,session_id,event_id,event_seq,decision_id) VALUES(?,?,?,?,?)',
                         (scope_id, session_id, event_id, sources[event_id]['seq'], decision_id))
        for previous in dict.fromkeys(adopted):
            # 它已经没有输入了：记成 failed（"这一批没走完"）；**不记 cancelled**——
            # cancelled 是终态、不许再动，而同样这几条消息再来一次时会算出同一个
            # decision_id（由"会话 + 事件集合"唯一决定），那时要能把归属还回来。
            remaining = conn.execute(
                'SELECT COUNT(*) FROM decision_inputs WHERE decision_id=?', (previous,)
            ).fetchone()[0]
            if remaining:
                continue
            try:
                set_decision_status(
                    conn, previous, 'failed', now=now,
                    error=f'superseded_by:{decision_id}',
                )
            except Exception:  # noqa: BLE001 - 已经被收口过的批次不用再动
                pass
        return get_decision(conn, decision_id)


def extend_decision_inputs(conn: sqlite3.Connection, decision_id: str, *,
                           event_ids: Iterable[str], now: float) -> bool:
    """Append inputs only before output freeze; never steal another batch's inputs."""
    ids = _exact_ids(event_ids)
    with _storage_transaction(conn):
        decision = get_decision(conn, decision_id)
        if not decision or decision['status'] != 'pending' or decision['outbox_sealed']:
            return False
        if conn.execute('SELECT 1 FROM outbox_segments WHERE decision_id=? LIMIT 1', (decision_id,)).fetchone():
            return False
        sources = get_source_events_by_ids(conn, ids, scope_id=decision['scope_id'])
        if set(sources) != set(ids) or any(row['origin_session_id'] != decision['session_id'] for row in sources.values()):
            return False
        for event_id in ids:
            owner = event_processing_status(conn, event_id, scope_id=decision['scope_id'], session_id=decision['session_id'])
            if owner and owner['decision_id'] != decision_id:
                return False
        for event_id in ids:
            conn.execute('INSERT OR IGNORE INTO decision_inputs(scope_id,session_id,event_id,event_seq,decision_id) VALUES(?,?,?,?,?)',
                         (decision['scope_id'], decision['session_id'], event_id, sources[event_id]['seq'], decision_id))
        conn.execute('UPDATE decision_batches SET updated_at=? WHERE decision_id=?', (float(now), decision_id))
        return True


def finalize_segment_exposure(conn: sqlite3.Connection, segment_id: str, *,
                              communicative_act: str | None = None, now: float = 0.0) -> list[dict[str, Any]]:
    """Recoverable atomic exposure from confirmed immutable segment mappings.

    Mapping/content semantic verification is the caller's obligation before
    prepare. No caller-supplied scope, target or sources may replace this freeze.
    """
    import hashlib
    if communicative_act is not None and communicative_act not in COMMUNICATIVE_ACTS:
        raise ValueError('invalid exposure communicative act')
    with _storage_transaction(conn):
        segment = _outbox_row(conn, segment_id)
        if not segment or segment['status'] not in ('accepted', 'delivered'):
            raise ValueError('exposure requires a confirmed segment receipt')
        if communicative_act is not None and communicative_act != segment['communicative_act']:
            raise ValueError('exposure usage differs from frozen segment')
        communicative_act = segment['communicative_act']
        if communicative_act not in COMMUNICATIVE_ACTS:
            raise ValueError('invalid frozen segment usage')
        decision = get_decision(conn, segment['decision_id'])
        marker = conn.execute('SELECT communicative_act FROM segment_exposure_finalizations WHERE segment_id=?', (segment_id,)).fetchone()
        if marker and marker[0] != communicative_act:
            raise ValueError('finalized exposure usage cannot be changed')
        result = []
        content_hash = hashlib.sha256(segment['text'].encode()).hexdigest()
        proxy = _TransactionConnection(conn)
        for mapping in segment['topic_mappings']:
            # Preserve both topic-indexed legacy consumers and source-level dedup.
            for source_id in _exact_ids([mapping['topic_id'], *mapping['source_ids']]):
                identity = json.dumps([segment_id, mapping['topic_id'], source_id], separators=(',', ':'))
                share_id = 'segment:' + hashlib.sha256(identity.encode()).hexdigest()
                share = Share(share_id=share_id, scope_id=decision['scope_id'], source_id=source_id,
                              information_revision=mapping['information_revision'],
                              session_id=segment['target_session_id'], communicative_act=communicative_act,
                              operation_id=segment['decision_id'], content_hash=content_hash,
                              text=segment['text'], status=segment['status'],
                              platform_message_ids=tuple(segment['platform_message_ids']),
                              created_at=float(now), sent_at=segment['updated_at'])
                _db_override('record_share', record_share)(proxy, share)
                if segment['status'] == 'delivered':
                    conn.execute("UPDATE shares SET status='delivered' WHERE share_id=?", (share_id,))
                row = get_share(conn, share_id)
                if row is None:
                    raise RuntimeError('segment exposure persistence failed')
                result.append(row)
        conn.execute('INSERT OR IGNORE INTO segment_exposure_finalizations VALUES(?,?,?)',
                     (segment_id, communicative_act, float(now)))
        return result


def cancel_decision_for_regeneration(conn: sqlite3.Connection, decision_id: str, *, now: float) -> bool:
    """Release only interrupted generation, never external side effects.

    Callers MUST persist a nonempty side_effects entry BEFORE invoking any action.
    Empty durable evidence cannot prove absence of unrecorded external effects.
    """
    with _storage_transaction(conn):
        row = get_decision(conn, decision_id)
        if not row:
            return False
        if row['status'] not in ('pending', 'failed') or row['outbox_sealed']:
            return False
        try:
            effects = json.loads(row['side_effects_json'])
        except (TypeError, ValueError):
            return False
        if not isinstance(effects, dict) or effects:
            return False
        if conn.execute('SELECT 1 FROM outbox_segments WHERE decision_id=? LIMIT 1', (decision_id,)).fetchone():
            return False
        conn.execute("UPDATE decision_batches SET status='cancelled',updated_at=?,error='cancelled_for_regeneration',released_inputs_json=? WHERE decision_id=?",
                     (float(now), json.dumps(row['inputs']), decision_id))
        conn.execute('DELETE FROM decision_inputs WHERE decision_id=?', (decision_id,))
        # Deliberately no processed cursor advancement: released events remain
        # holes until another batch actually finishes processing them.
        return True


def get_processed_cursor(conn: sqlite3.Connection, *, scope_id: str, session_id: str) -> int:
    row = conn.execute('SELECT event_seq FROM processed_cursors WHERE scope_id=? AND session_id=?',
                       (scope_id, session_id)).fetchone()
    return int(row[0]) if row else 0


def _advance_processed_cursor(conn: sqlite3.Connection, scope_id: str, session_id: str) -> int:
    previous = get_processed_cursor(conn, scope_id=scope_id, session_id=session_id)
    # Find the earliest unresolved actual input, not MAX(completed_seq). Inputs
    # not assigned a decision are holes too; unrelated sessions do not block.
    marks = ','.join('?' for _ in _PROCESSED_STATUSES)
    hole = conn.execute('SELECT s.rowid FROM source_events s LEFT JOIN decision_inputs i '
                        'ON i.event_id=s.event_id AND i.scope_id=? AND i.session_id=? '
                        'LEFT JOIN decision_batches d ON d.decision_id=i.decision_id '
                        "WHERE s.scope_id=? AND s.origin_session_id=? AND s.rowid>? AND s.event_kind IN ('message','chat') "
                        'AND (d.status IS NULL OR d.status NOT IN (' + marks + ')) ORDER BY s.rowid LIMIT 1',
                        (scope_id, session_id, scope_id, session_id, previous, *_PROCESSED_STATUSES)).fetchone()
    sql = "SELECT MAX(rowid) FROM source_events WHERE scope_id=? AND origin_session_id=? AND rowid>? AND event_kind IN ('message','chat')"
    args: list[Any] = [scope_id, session_id, previous]
    if hole:
        sql += ' AND rowid<?'
        args.append(hole[0])
    row = conn.execute(sql, args).fetchone()
    current = max(previous, int(row[0] or previous))
    conn.execute('INSERT INTO processed_cursors VALUES(?,?,?) ON CONFLICT(scope_id,session_id) '
                 'DO UPDATE SET event_seq=MAX(event_seq,excluded.event_seq)', (scope_id, session_id, current))
    return current


def event_processing_status(conn: sqlite3.Connection, event_id: str, *, scope_id: str,
                            session_id: str) -> dict[str, Any] | None:
    row = conn.execute('SELECT i.*,d.status,d.updated_at FROM decision_inputs i JOIN decision_batches d '
                       'ON d.decision_id=i.decision_id WHERE i.event_id=? AND i.scope_id=? AND i.session_id=?',
                       (event_id, scope_id, session_id)).fetchone()
    return dict(row) if row else None


def set_decision_status(conn: sqlite3.Connection, decision_id: str, status: str, *, now: float = 0.0,
                        error: str = '', side_effects: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if status not in _DECISION_STATUSES:
        raise ValueError('invalid decision status')
    with _storage_transaction(conn):
        row = get_decision(conn, decision_id)
        if not row:
            raise ValueError('unknown decision')
        if row['status'] in _PROCESSED_STATUSES and row['status'] != status:
            # 窄例外：沉默终态被更新的一批接管时才允许收口成 failed（error 必须自报
            # superseded_by:）。其余终态（sent / cancelled）永不再动。
            superseded_silent = (
                row['status'] == 'decided_silent'
                and status == 'failed'
                and str(error or '').startswith('superseded_by:')
            )
            if not superseded_silent:
                raise ValueError('terminal decision cannot be reopened')
        segments = [item[0] for item in conn.execute('SELECT status FROM outbox_segments WHERE decision_id=?', (decision_id,))]
        if status == 'decided_silent' and segments:
            raise ValueError('silent decision cannot contain outbox segments')
        if status == 'sent' and row['status'] != 'sent' and not row['outbox_sealed']:
            raise ValueError('sent decision requires a sealed producer')
        if status == 'sent' and (not segments or any(item not in ('accepted','delivered','cancelled') for item in segments)):
            raise ValueError('sent decision requires confirmed segment receipts')
        if status == 'cancelled' and any(item in ('unknown','accepted','delivered') for item in segments):
            raise ValueError('cannot cancel ambiguous or successful sends')
        effects = dict(row['side_effects'])
        if side_effects:
            # Successful side effects cannot be undone by a later failed send.
            for key, value in side_effects.items():
                if effects.get(key) != 'succeeded':
                    effects[key] = value
        conn.execute('UPDATE decision_batches SET status=?,updated_at=?,error=?,side_effects_json=? WHERE decision_id=?',
                     (status, float(now), error, json.dumps(effects), decision_id))
        _advance_processed_cursor(conn, row['scope_id'], row['session_id'])
        return get_decision(conn, decision_id)


def _outbox_row(conn: sqlite3.Connection, segment_id: str) -> dict[str, Any] | None:
    row = conn.execute('SELECT * FROM outbox_segments WHERE segment_id=?', (segment_id,)).fetchone()
    if row is None:
        return None
    result = dict(row)
    result['platform_message_ids'] = _json_text_list(result['platform_message_ids_json'])
    result['topic_mappings'] = []
    for mapping in conn.execute('SELECT * FROM outbox_topic_mappings WHERE segment_id=? ORDER BY topic_id', (segment_id,)):
        item = dict(mapping)
        item['source_ids'] = _json_text_list(item['source_ids_json'])
        result['topic_mappings'].append(item)
    return result


def prepare_outbox_segment(conn: sqlite3.Connection, segment_id: str, *, decision_id: str,
                           target_session_id: str, text: str = '',
                           topic_mappings: Iterable[Mapping[str, Any]] = (), now: float = 0.0,
                           communicative_act: str = 'reference') -> dict[str, Any]:
    if communicative_act not in COMMUNICATIVE_ACTS:
        raise ValueError('invalid segment communicative act')
    if not segment_id or not target_session_id:
        raise ValueError('segment identity required')
    mappings = []
    for item in topic_mappings:
        mappings.append({'topic_id': str(item['topic_id']),
                         'information_revision': int(item['information_revision']),
                         'policy_revision': int(item.get('policy_revision', 1)),
                         'source_ids': sorted(_exact_ids(item.get('source_ids', ())))})
    if len({item['topic_id'] for item in mappings}) != len(mappings):
        raise ValueError('duplicate topic mapping')
    with _storage_transaction(conn):
        decision = get_decision(conn, decision_id)
        if decision is None:
            raise ValueError('missing outbox decision')
        if not _check_plan_child(conn, decision_id):
            raise ValueError('plan execution cancelled')
        existing = _outbox_row(conn, segment_id)
        if existing:
            expected = sorted(mappings, key=lambda item: item['topic_id'])
            actual = [{key: item[key] for key in ('topic_id','information_revision','policy_revision','source_ids')}
                      for item in existing['topic_mappings']]
            if (existing['decision_id'], existing['target_session_id'], existing['text'], existing['communicative_act'], actual) != (decision_id, target_session_id, text, communicative_act, expected):
                raise ValueError('segment id reused with different content or mapping')
            return existing
        if decision['outbox_sealed'] or decision['status'] in _PROCESSED_STATUSES:
            raise ValueError('sealed or terminal producer cannot add segments')
        conn.execute('INSERT INTO outbox_segments(segment_id,decision_id,target_session_id,text,created_at,updated_at,communicative_act) VALUES(?,?,?,?,?,?,?)',
                     (segment_id, decision_id, target_session_id, text, float(now), float(now), communicative_act))
        for item in mappings:
            conn.execute('INSERT INTO outbox_topic_mappings VALUES(?,?,?,?,?)',
                         (segment_id, item['topic_id'], item['information_revision'], item['policy_revision'], json.dumps(item['source_ids'])))
        return _outbox_row(conn, segment_id)


def reject_generated_segment(conn: sqlite3.Connection, segment_id: str, *, now: float = 0.0) -> bool:
    """CAS for authorization rejection, NOT a platform failure receipt.

    Never downgrades an attempted/ambiguous send. The durable audit marker also
    prevents a concurrent sender from treating this rejection as retryable.
    """
    with _storage_transaction(conn):
        cursor = conn.execute("UPDATE outbox_segments SET status='failed',error='authorization_rejected_before_send',updated_at=? "
                              "WHERE segment_id=? AND status='generated' AND attempt_count=0",
                              (float(now), segment_id))
        if cursor.rowcount != 1:
            return False
        row = _outbox_row(conn, segment_id)
        _recompute_outbox_decision(conn, row['decision_id'], now=now, error='authorization_rejected_before_send')
        return True


def begin_segment_send(conn: sqlite3.Connection, segment_id: str, *, now: float = 0.0) -> bool:
    # Persist ambiguity BEFORE the external side effect. A crash between this
    # commit and the platform call sacrifices liveness, never duplicates a send.
    with _storage_transaction(conn):
        segment = _outbox_row(conn, segment_id)
        if segment is None or not _check_plan_child(conn, segment['decision_id']):
            return False
        cursor = conn.execute("UPDATE outbox_segments SET status='unknown',attempt_count=attempt_count+1,updated_at=? "
                              "WHERE segment_id=? AND status IN ('generated','failed') AND error!='authorization_rejected_before_send' AND decision_id IN "
                              "(SELECT decision_id FROM decision_batches WHERE status NOT IN ('sent','cancelled','decided_silent'))",
                              (float(now), segment_id))
        return cursor.rowcount == 1


def record_segment_receipt(conn: sqlite3.Connection, segment_id: str, *, status: str,
                           receipt_id: str = '', platform_message_ids: Iterable[str] = (),
                           now: float = 0.0, error: str = '') -> dict[str, Any]:
    if status not in _RECEIPT_STATUSES or status == 'generated':
        raise ValueError('invalid receipt status')
    with _storage_transaction(conn):
        row = _outbox_row(conn, segment_id)
        if row is None:
            raise ValueError('unknown segment')
        if error == 'yielded_to_input' and status == 'cancelled':
            if row['status'] != 'generated' or row['attempt_count'] != 0:
                return row  # An attempted send cannot be withdrawn as an unsent draft.
        if row['status'] in ('accepted', 'delivered') and status not in ('accepted', 'delivered'):
            raise ValueError('successful receipt cannot be downgraded')
        if row['status'] == 'delivered' and status == 'accepted':
            status = 'delivered'
        conn.execute('UPDATE outbox_segments SET status=?,receipt_id=?,platform_message_ids_json=?,updated_at=?,error=? WHERE segment_id=?',
                     (status, receipt_id or row['receipt_id'], json.dumps(_exact_ids(platform_message_ids) or row['platform_message_ids']), float(now), error, segment_id))
        _recompute_outbox_decision(conn, row['decision_id'], now=now, error=error)
        return _outbox_row(conn, segment_id)


def _recompute_outbox_decision(conn: sqlite3.Connection, decision_id: str, *, now: float, error: str = '') -> None:
    decision = get_decision(conn, decision_id)
    if decision['status'] in _PROCESSED_STATUSES:
        return  # Historical completed decisions must never be downgraded.
    statuses = [item[0] for item in conn.execute('SELECT status FROM outbox_segments WHERE decision_id=?', (decision_id,))]
    if not statuses:
        return  # Pure silence uses explicit decided_silent, not invented sends.
    if decision['outbox_sealed'] and all(item in ('accepted','delivered','cancelled') for item in statuses):
        status = 'sent' if any(item in ('accepted','delivered') for item in statuses) else 'cancelled'
    elif any(item in ('accepted','delivered') for item in statuses):
        status = 'partially_sent'
    elif any(item == 'failed' for item in statuses):
        status = 'failed'
    else:
        status = 'ready_to_send'
    set_decision_status(conn, decision_id, status, now=now, error=error)


def seal_outbox(conn: sqlite3.Connection, decision_id: str, *, now: float) -> bool:
    """Persist producer completion; in-flight unknown sends remain unresolved."""
    with _storage_transaction(conn):
        decision = get_decision(conn, decision_id)
        if not decision:
            return False
        if decision['outbox_sealed']:
            return True
        if decision['status'] in _PROCESSED_STATUSES:
            return False
        conn.execute('UPDATE decision_batches SET outbox_sealed=1,updated_at=? WHERE decision_id=?',
                     (float(now), decision_id))
        _recompute_outbox_decision(conn, decision_id, now=now)
        return True


def list_outbox_segments(conn: sqlite3.Connection, *, decision_id: str = '', status: str = '',
                         limit: int = 100, cursor: str = '') -> list[dict[str, Any]]:
    """Stable keyset queue scan; next_cursor on each row binds the query filters.

    Continue with the last row's next_cursor until an empty page. A status change
    behind the cursor becomes visible on the next sweep, not this dynamic scan.
    """
    import base64
    import math
    binding = [decision_id, status, 1]
    where, args = [], []
    for key, value in (('decision_id', decision_id), ('status', status)):
        if value:
            where.append(key + '=?')
            args.append(value)
    if cursor:
        try:
            payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
            at, segment = float(payload['at']), payload['id']
            if payload['binding'] != binding or not math.isfinite(at) or not isinstance(segment, str) or not segment:
                raise ValueError('outbox cursor binding mismatch')
        except (KeyError, TypeError, ValueError, UnicodeError) as exc:
            raise ValueError('invalid or mismatched outbox cursor') from exc
        where.append('(created_at > ? OR (created_at = ? AND segment_id > ?))')
        args.extend((at, at, segment))
    sql = 'SELECT segment_id FROM outbox_segments' + (' WHERE ' + ' AND '.join(where) if where else '')
    sql += ' ORDER BY created_at,segment_id LIMIT ?'
    rows = conn.execute(sql, (*args, max(1, min(int(limit), 1000)))).fetchall()
    result = []
    for row in rows:
        item = _outbox_row(conn, row[0])
        item['next_cursor'] = base64.urlsafe_b64encode(json.dumps(
            {'binding': binding, 'at': item['created_at'], 'id': item['segment_id']},
            ensure_ascii=False, separators=(',', ':')).encode()).decode()
        result.append(item)
    return result


def acquire_share_claim(conn: sqlite3.Connection, *, scope_id: str, source_ids: Iterable[str],
                        revision: int, session_id: str, owner_operation_id: str, now: float,
                        ttl: float = 60.0, usage: str = 'introduce') -> bool:
    """All sources claimed atomically. introduce/progress share one usage family.

    Unknown in-flight sends block re-introduction even after lease expiration.
    Answer/reference keys are request-specific and do not collide with proactive.
    """
    import math
    stamp, lease = float(now), float(ttl)
    sources = _exact_ids(source_ids)
    if not sources or not scope_id or not session_id or not owner_operation_id or not math.isfinite(stamp) or not math.isfinite(lease) or lease <= 0:
        raise ValueError('invalid claim identity/time')
    family = 'proactive' if usage in PROACTIVE_ACTS else 'request:' + owner_operation_id
    proactive_sql = ','.join("'" + act + "'" for act in sorted(PROACTIVE_ACTS))
    with _storage_transaction(conn):
        if family == 'proactive':
            for source in sources:
                blocked = conn.execute("SELECT 1 FROM outbox_topic_mappings m JOIN outbox_segments o ON o.segment_id=m.segment_id "
                                       "JOIN decision_batches d ON d.decision_id=o.decision_id "
                                       "JOIN json_each(m.source_ids_json) j WHERE d.scope_id=? AND o.target_session_id=? "
                                       "AND m.information_revision=? AND j.value=? AND o.status IN ('unknown','accepted','delivered') "
                                       f"AND o.communicative_act IN ({proactive_sql}) LIMIT 1",
                                       (scope_id, session_id, int(revision), source)).fetchone()
                if blocked:
                    return False
                exposed = conn.execute("SELECT 1 FROM shares WHERE scope_id=? AND (source_id=? OR source_id IN "
                                       "(SELECT topic_id FROM topics WHERE scope_id=? AND EXISTS "
                                       "(SELECT 1 FROM json_each(CASE WHEN json_valid(source_event_ids_json) "
                                       "THEN source_event_ids_json ELSE '[]' END) WHERE value=?))) AND information_revision=? "
                                       f"AND session_id=? AND communicative_act IN ({proactive_sql}) "
                                       "AND status IN ('accepted','delivered') LIMIT 1",
                                       (scope_id, source, scope_id, source, int(revision), session_id)).fetchone()
                if exposed:
                    return False
        for source in sources:
            row = conn.execute('SELECT * FROM topic_claims WHERE scope_id=? AND source_id=? AND revision=? AND session_id=? AND usage_family=?',
                               (scope_id, source, int(revision), session_id, family)).fetchone()
            if row and row['status'] == 'active' and row['lease_until'] > stamp:
                if row['owner_operation_id'] != owner_operation_id:
                    return False
        for source in sources:
            conn.execute('INSERT INTO topic_claims VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(scope_id,source_id,revision,session_id,usage_family) '
                         'DO UPDATE SET owner_operation_id=excluded.owner_operation_id,lease_until=excluded.lease_until,status=excluded.status',
                         (scope_id, source, int(revision), session_id, family, owner_operation_id, stamp + lease, 'active'))
        return True


def release_share_claim(conn: sqlite3.Connection, *, scope_id: str, session_id: str,
                        owner_operation_id: str, status: str = 'released') -> int:
    if status not in ('released', 'done', 'expired'):
        raise ValueError('invalid released claim status')
    with _storage_transaction(conn):
        cursor = conn.execute('UPDATE topic_claims SET status=? WHERE scope_id=? AND session_id=? '
                              'AND owner_operation_id=? AND status=?',
                              (status, scope_id, session_id, owner_operation_id, 'active'))
        return cursor.rowcount


def processed_event_ids(conn: sqlite3.Connection, event_ids: Iterable[str], *, scope_id: str,
                        session_id: str) -> list[str]:
    ids = _exact_ids(event_ids)
    found = set()
    for chunk in _id_chunks(ids):
        rows = conn.execute('SELECT i.event_id FROM decision_inputs i JOIN decision_batches d '
                            'ON d.decision_id=i.decision_id WHERE i.scope_id=? AND i.session_id=? '
                            "AND d.status IN ('decided_silent','sent','cancelled') AND i.event_id IN (" +
                            ','.join('?' for _ in chunk) + ')', (scope_id, session_id, *chunk))
        found.update(row[0] for row in rows)
    return [event_id for event_id in ids if event_id in found]


finish_decision = set_decision_status


TOPIC_VECTOR_COLUMNS = (
    "topic_id",
    "information_revision",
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


TOPIC_VECTOR_KEY_COLUMNS = (
    "topic_id",
    "information_revision",
    "provider_id",
    "space_fingerprint",
    "recipe_version",
)


TOPIC_VECTOR_DEFAULT_STATUS = "ready"


_TOPIC_VECTORS_DDL = f"""
CREATE TABLE IF NOT EXISTS topic_vectors (
    topic_id TEXT NOT NULL,
    information_revision INTEGER NOT NULL,
    provider_id TEXT NOT NULL,
    space_fingerprint TEXT NOT NULL,
    recipe_version TEXT NOT NULL,
    dim INTEGER NOT NULL,
    text_hash TEXT NOT NULL,
    vector BLOB NOT NULL,
    status TEXT NOT NULL DEFAULT '{TOPIC_VECTOR_DEFAULT_STATUS}',
    -- 预留列：B0 不写、不查、不参与隔离判断（默认空串 = 没指定角色）
    persona_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (topic_id, information_revision, provider_id, space_fingerprint, recipe_version)
);
-- 供 B1 按"某个向量空间 + 状态"成片取候选：provider_id + space_fingerprint 就是
-- 一个可比较的空间，status 把 ready 与将来的 stale / failed 分开（B0 只建索引）。
CREATE INDEX IF NOT EXISTS idx_topic_vectors_space
    ON topic_vectors (provider_id, space_fingerprint, status);
"""


def _migrate_topic_vectors(conn: sqlite3.Connection) -> None:
    """建 ``topic_vectors`` 表与 ``idx_topic_vectors_space`` 索引（可重复调用）。

    空库、没有这张表的旧库、已经迁移过的库都能跑，既有数据一行不动；失败整体回滚
    （旧库保持可用）后把异常抛出去，不静默降级。**B0 只建表，不往里写任何数据。**
    """

    _run_ddl(conn, _TOPIC_VECTORS_DDL)


def _topic_vector_text(value: Any) -> str:
    """身份列的文本归一：``None`` 当空串，两端空白去掉（写入与查询用同一套）。"""

    return str(value or "").strip()


def _topic_vector_filters(
    *,
    provider_id: Any = None,
    space_fingerprint: Any = None,
    status: Any = None,
) -> tuple[list[str], list[Any]]:
    """``count_topic_vectors`` / ``list_topic_vectors`` 共用的 WHERE 片段。

    不给（``None``）或给空串 = 这一维不过滤；给了就精确相等。
    """

    where: list[str] = []
    args: list[Any] = []
    for column, value in (
        ("provider_id", provider_id),
        ("space_fingerprint", space_fingerprint),
        ("status", status),
    ):
        wanted = _topic_vector_text(value)
        if wanted:
            where.append(column + " = ?")
            args.append(wanted)
    return where, args


def upsert_topic_vector(
    conn: sqlite3.Connection,
    *,
    topic_id: str,
    information_revision: int,
    provider_id: str,
    recipe_version: str,
    space_fingerprint: str,
    dim: int,
    text_hash: str,
    vector: Iterable[float],
    status: str = TOPIC_VECTOR_DEFAULT_STATUS,
    now: float = 0.0,
) -> bool:
    """写一条谈资向量：同一主键（**含 ``space_fingerprint``**）存在则更新 ``vector`` /
    ``dim`` / ``text_hash`` / ``status`` / ``updated_at``，``created_at`` 保留首次的值。

    **B0 没有任何生产调用点**（B1 调 embedding 之后才写），这里只把接口立起来。参数全是
    关键字参数（``*`` 后面的），所以书写顺序不影响调用，签名里的顺序只是读起来顺。

    **True = 这次真的写进去了**（首插或覆盖）；False = 认不出，一行不动，也不抛
    异常（和邻近的 :func:`record_topic` 一个规矩，"认不出就不落库"）。认不出的情形：
    ``topic_id`` / ``provider_id`` / ``recipe_version`` / ``space_fingerprint`` 去空白
    后为空（空身份说明不了这向量属于哪个空间，而空 ``space_fingerprint`` 还会把两个
    不同空间的行混进同一个索引桶，检索时会拿出不可比的向量）；``vector`` 是空的；
    ``vector`` 里有非实数值；``dim`` 给了正数但与 ``len(vector)`` 不一致。

    ``dim`` 传 0（或负数 / 不给）表示"按 ``vector`` 的长度来"。``now`` 由调用方传
    （库里不自己取时钟，和邻近写函数一致）：首次写进 ``created_at``，每次写都进
    ``updated_at``。

    ``persona_id`` 是**预留列**，B0 一律写空串——这个函数根本没有 ``persona_id``
    参数，也不参与主键与任何隔离判断。

    ``space_fingerprint`` 是**主键的一部分**（不是"顺带更新的普通列"）：换了模型 / 维度
    / 归一化方式就是换空间，新向量落进**新的一行**，旧行原样留着（留还是删是 B1 的事，
    见 :func:`delete_topic_vectors`）。这样库里不可能出现"指纹说空间 A、``vector`` 却是
    空间 B"的行。``dim`` / ``text_hash`` 反过来**在覆盖列里**：它们描述这一行当前装的
    内容，同一个空间里重算一次向量，这两个值就该跟着走（例如换了维度实现但指纹相同属于
    调用方 bug，这里以"最后一次写入"为准）。
    """

    target = _topic_vector_text(topic_id)
    provider = _topic_vector_text(provider_id)
    recipe = _topic_vector_text(recipe_version)
    fingerprint = _topic_vector_text(space_fingerprint)
    if not target or not provider or not recipe or not fingerprint:
        return False
    if isinstance(vector, (bytes, bytearray, memoryview)):
        # 只收 float 序列：收 bytes 会让"2 个 float"和"8 个字节"分不清。
        return False
    try:
        data = [float(value) for value in vector]
    except (TypeError, ValueError, OverflowError):
        return False
    if not data:
        return False
    declared = _int_or(dim, 0)
    if declared <= 0:
        declared = len(data)
    elif declared != len(data):
        return False
    stamp = _float_or(now, 0.0)
    conn.execute(
        "INSERT INTO topic_vectors (topic_id, information_revision, provider_id,"
        " space_fingerprint, recipe_version, dim, text_hash, vector, status, persona_id,"
        " created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (topic_id, information_revision, provider_id, space_fingerprint,"
        " recipe_version)"
        " DO UPDATE SET vector = excluded.vector, dim = excluded.dim,"
        " text_hash = excluded.text_hash, status = excluded.status,"
        " updated_at = excluded.updated_at",
        (
            target,
            _int_or(information_revision, 0),
            provider,
            fingerprint,
            recipe,
            declared,
            _topic_vector_text(text_hash),
            pack_vector(data),
            _topic_vector_text(status) or TOPIC_VECTOR_DEFAULT_STATUS,
            "",  # persona_id：预留列，B0 一律空串
            stamp,
            stamp,
        ),
    )
    conn.commit()
    return True


def get_topic_vector(
    conn: sqlite3.Connection,
    topic_id: str,
    information_revision: int,
    provider_id: str,
    space_fingerprint: str,
    recipe_version: str,
) -> dict[str, Any] | None:
    """按主键取一条谈资向量；没有就是 ``None``。

    **B0 没有任何生产调用点**（B1 检索时才读）。返回的是整行 dict，``vector`` 保持
    库里的**原始 BLOB**——B1 要拿它直接喂 ``numpy.frombuffer(blob, dtype='<f4')``；
    想要 ``list[float]`` 就再过一手 :func:`unpack_vector`。``persona_id`` 是预留列，
    这里只是原样带出来，**不参与任何过滤或隔离判断**。

    位置参数顺序 = 主键列顺序（``TOPIC_VECTOR_KEY_COLUMNS``）：
    ``topic_id, information_revision, provider_id, space_fingerprint, recipe_version``。
    照主键排是为了让"读一行"和"写一行"用的是同一套身份顺序，肉眼比对调用点与 DDL 时
    不用在脑内换序；**注意 ``space_fingerprint`` 在 ``recipe_version`` 前面**，按
    "topic / revision / provider / recipe / fingerprint"的旧顺序传参会把配方名当成
    指纹（B0 没有生产调用点，不存在需要兼容的旧调用）。
    """

    row = conn.execute(
        "SELECT * FROM topic_vectors WHERE topic_id = ? AND information_revision = ?"
        " AND provider_id = ? AND space_fingerprint = ? AND recipe_version = ?",
        (
            _topic_vector_text(topic_id),
            _int_or(information_revision, 0),
            _topic_vector_text(provider_id),
            _topic_vector_text(space_fingerprint),
            _topic_vector_text(recipe_version),
        ),
    ).fetchone()
    return None if row is None else dict(row)


def delete_topic_vectors(conn: sqlite3.Connection, topic_id: str) -> int:
    """删掉**这条谈资的全部向量**（不分版本 / 服务商 / 配方），返回删掉的条数。

    **B0 没有任何生产调用点**：留给 B1 在谈资被删 / 被撤回时连坐清理（一条谈资没了，
    它的向量留着只会变成查不到的垃圾）。``topic_id`` 为空时返回 0，什么都不删——
    空条件不做全表删除。``persona_id`` 是预留列，不参与这里的匹配。
    """

    target = _topic_vector_text(topic_id)
    if not target:
        return 0
    cursor = conn.execute("DELETE FROM topic_vectors WHERE topic_id = ?", (target,))
    conn.commit()
    return int(cursor.rowcount or 0)


def count_topic_vectors(
    conn: sqlite3.Connection,
    *,
    provider_id: Any = None,
    space_fingerprint: Any = None,
    status: Any = None,
) -> int:
    """数向量行数；三个维度可任意组合，空表返回 0。

    **B0 没有任何生产调用点**（B1 用来看某个空间攒了多少条）。三个维度不给
    （``None``）或给空串都表示"不过滤"，给了就精确相等；``persona_id`` 是预留列，
    **不能也不会**作为这里的筛选条件。
    """

    where, args = _topic_vector_filters(
        provider_id=provider_id,
        space_fingerprint=space_fingerprint,
        status=status,
    )
    sql = "SELECT COUNT(*) FROM topic_vectors"
    if where:
        sql += " WHERE " + " AND ".join(where)
    return int(conn.execute(sql, tuple(args)).fetchone()[0] or 0)


def list_topic_vectors(
    conn: sqlite3.Connection,
    *,
    status: Any = None,
    provider_id: Any = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """按主键顺序分页列向量行（每行 ``vector`` 是原始 BLOB）；**B0 只给接口，B1 才用**。

    **B0 没有任何生产调用点**：B1 拿它扫某个空间的行、喂相似度计算。``status`` /
    ``provider_id`` 不给（``None``）或给空串都表示不过滤；``limit`` 上限 1000
    （给 0 / 负数按 100 算），``offset`` 负数按 0 算。排序键就是主键五列（含
    ``space_fingerprint``），同一 `(topic, revision, provider, recipe)` 下的不同空间
    行也有确定次序，翻页稳定。``persona_id`` 是预留列，只原样带出，不参与过滤。
    """

    where, args = _topic_vector_filters(status=status, provider_id=provider_id)
    rows_wanted = _int_or(limit, 0)
    if rows_wanted <= 0:
        rows_wanted = 100
    rows_wanted = min(rows_wanted, 1000)
    skip = max(_int_or(offset, 0), 0)
    sql = "SELECT * FROM topic_vectors"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += (
        " ORDER BY topic_id, information_revision, provider_id, space_fingerprint,"
        " recipe_version LIMIT ? OFFSET ?"
    )
    rows = conn.execute(sql, (*args, rows_wanted, skip)).fetchall()
    return [dict(row) for row in rows]


TOPIC_INDEX_QUEUE_COLUMNS = (
    "id",
    "topic_id",
    "information_revision",
    "scope_id",
    "text",
    "text_hash",
    "status",
    "attempts",
    "next_attempt_at",
    "created_at",
    "updated_at",
)


TOPIC_INDEX_QUEUE_UNIQUE_COLUMNS = ("topic_id", "information_revision", "text_hash")


TOPIC_INDEX_QUEUE_STATUSES = ("pending", "done", "failed", "stale")


TOPIC_INDEX_QUEUE_DEFAULT_STATUS = "pending"


TOPIC_INDEX_QUEUE_MAX_BACKOFF = 60.0


_TOPIC_INDEX_QUEUE_DDL = f"""
CREATE TABLE IF NOT EXISTS topic_index_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id TEXT NOT NULL,
    information_revision INTEGER NOT NULL,
    -- 入队时谈资所属的会话组：清空索引 / 重扫要能按组过滤（'' = 没有归属的旧行）
    scope_id TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '{TOPIC_INDEX_QUEUE_DEFAULT_STATUS}',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    UNIQUE (topic_id, information_revision, text_hash)
);
-- 取 due 行就是按 (status, next_attempt_at, id) 升序扫的，这条索引照那个查询建
CREATE INDEX IF NOT EXISTS idx_topic_index_queue_due
    ON topic_index_queue (status, next_attempt_at, id);
-- 按会话组清空 / 计数
CREATE INDEX IF NOT EXISTS idx_topic_index_queue_scope
    ON topic_index_queue (scope_id, status);
"""


def _migrate_topic_index_queue(conn: sqlite3.Connection) -> None:
    """建 ``topic_index_queue`` 表与两条索引（可重复调用）。

    空库、没有这张表的旧库、已经迁移过的库都能跑，既有数据一行不动；失败整体回滚
    （旧库保持可用）后把异常抛出去，不静默降级。**只建表，不往里写任何数据。**
    """

    _run_ddl(conn, _TOPIC_INDEX_QUEUE_DDL)


def _topic_index_text(value: Any) -> str:
    """索引队列身份列的文本归一：``None`` 当空串，两端空白去掉（写入与查询同一套）。"""

    return str(value or "").strip()


def _topic_index_scope_filter(scope_id: Any) -> str:
    """会话组过滤值：``None`` / 空串 = **不按会话组过滤**，非空 = 精确相等。

    与邻近的 :func:`get_source_events_by_ids` / :func:`shares_for_sources` 同一规矩
    （那里也是 ``if scope_id: ... AND scope_id = ?``）。注意 ``topics`` 的读接口
    （:func:`list_topics_page` / :func:`get_topic_snapshot`）把空串当**名字就是空串的
    那个组**处理，两种规矩不一样——本分区里的"空串"一律是"不过滤"。
    """

    return _topic_index_text(scope_id)


def _topic_index_row(row: Any) -> dict[str, Any] | None:
    """``topic_index_queue`` 一行 → dict（列名与 DDL 一致，数值列强转回数）。"""

    if row is None:
        return None
    item = dict(row)
    item["id"] = _int_or(item.get("id"), 0)
    item["topic_id"] = str(item.get("topic_id") or "")
    item["information_revision"] = _int_or(item.get("information_revision"), 0)
    item["scope_id"] = str(item.get("scope_id") or "")
    item["text"] = str(item.get("text") or "")
    item["text_hash"] = str(item.get("text_hash") or "")
    item["status"] = str(item.get("status") or "")
    item["attempts"] = _int_or(item.get("attempts"), 0)
    item["next_attempt_at"] = _float_or(item.get("next_attempt_at"), 0.0)
    item["created_at"] = _float_or(item.get("created_at"), 0.0)
    item["updated_at"] = _float_or(item.get("updated_at"), 0.0)
    return item


def enqueue_topic_index(
    conn: sqlite3.Connection,
    *,
    topic_id: str,
    information_revision: int,
    text: str,
    text_hash: str,
    scope_id: str = "",
    now: float = 0.0,
) -> bool:
    """入队一行谈资索引作业：**True = 这次真的入队（新插一行，或把死行拉起来）**。

    幂等键是唯一键三列 ``(topic_id, information_revision, text_hash)``：同一份索引文本
    重复入队**不产生第二行**。冲突时按**旧行的 ``status``** 分两种处置：

    * ``failed`` / ``stale`` = **死行，可复活**：同一份索引文本再入队一次就把这行拉回
      ``pending``，并把 ``attempts`` 归零、``next_attempt_at`` 重设成 ``now``（= 立即可取）、
      ``scope_id`` 刷成这次的入参。这两行原本已经没有任何自动路径能再认领
      （:func:`claim_topic_index_due` 只捞 ``pending``），于是"供应商短暂故障烧光重试次数"
      或者"换 provider 之前标过 stale"会让这条谈资**永远没有向量**；复活是它们的唯一出路，
      ``core/embedding_index.TopicIndexQueue.rescan()`` 只要还看得见"这条谈资缺向量"就能救回来。
    * ``pending`` / ``done`` = **一行不动**（幂等语义）：不重置 ``attempts`` / ``status`` /
      ``next_attempt_at``，重复入队不会把已经算完的行重新拉起来，也不会把退避中的行提前。

    换空间（换 provider / 模型 / 维度）不是靠这条语句：索引文本与空间无关、队列键里也没有
    空间，旧空间的 ``done`` 行会继续挡住新空间的重入队。换空间由
    ``core/embedding_index.TopicIndexQueue.rescan()`` **先 clear（清队列 + 删当前空间向量）、
    再用旧指纹删旧空间向量、最后按新空间重建**（见那里的 docstring）。

    认不出（返回 False，一行不动、不抛）的情形：``topic_id`` / ``text_hash`` 去空白后为
    空（没有身份就说不清这行属于谁），``text`` 为空（空文本算出来的是零向量，没有意义）。

    ``scope_id`` 只用于按会话组清空 / 计数，**不参与幂等键**；``now`` 由调用方传
    （库里不自己取时钟，和邻近写函数一致）：新行的 ``created_at`` / ``updated_at`` /
    ``next_attempt_at`` 都是它，也就是"入队即可取"。
    """

    target = _topic_index_text(topic_id)
    digest = _topic_index_text(text_hash)
    body = str(text or "")
    if not target or not digest or not body:
        return False
    stamp = _float_or(now, 0.0)
    # 冲突分支只复活 failed / stale（死行），pending / done 一行不动：
    #   * 复活 = 拉回 pending、attempts 归零、next_attempt_at 设成 now（入队即可取）、
    #     刷新 scope_id / updated_at；text / text_hash / information_revision 是冲突键
    #     本身，created_at 保留（排查"这行是什么时候第一次入的队"要看它）。
    #   * WHERE 不成立时 SQLite 不改这一行，rowcount = 0 → 返回值仍是 False（幂等）。
    cursor = conn.execute(
        "INSERT INTO topic_index_queue (topic_id, information_revision, scope_id, text,"
        " text_hash, status, attempts, next_attempt_at, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)"
        " ON CONFLICT (topic_id, information_revision, text_hash) DO UPDATE SET"
        " status = excluded.status,"
        " attempts = 0,"
        " next_attempt_at = excluded.next_attempt_at,"
        " updated_at = excluded.updated_at,"
        " scope_id = excluded.scope_id"
        " WHERE topic_index_queue.status IN ('failed', 'stale')",
        (
            target,
            _int_or(information_revision, 0),
            str(scope_id or ""),
            body,
            digest,
            TOPIC_INDEX_QUEUE_DEFAULT_STATUS,
            stamp,
            stamp,
            stamp,
        ),
    )
    conn.commit()
    return bool(cursor.rowcount)


def claim_topic_index_due(
    conn: sqlite3.Connection, *, now: float = 0.0, limit: int = 16
) -> list[dict[str, Any]]:
    """挑出当前 due 的队列行（``status='pending'`` 且 ``next_attempt_at <= now``）。

    按 ``id`` 升序（先入先算），最多 ``limit`` 行（<=0 按 16 算，上限 1000）。

    **"claim" 是只读挑选，不改任何一行**：这里不把行标成"处理中"，所以进程中途死掉
    只会退化成"下一轮再捞一次"，不会留下永远卡在中间状态的行；同一时刻只有一个索引
    循环在跑（``TopicIndexQueue.run_batch`` 是单飞的），不需要行级锁。也正因为不改行，
    它不持有写事务、不长时间占锁。
    """

    wanted = _int_or(limit, 0)
    if wanted <= 0:
        wanted = 16
    wanted = min(wanted, 1000)
    rows = conn.execute(
        "SELECT * FROM topic_index_queue WHERE status = ? AND next_attempt_at <= ?"
        " ORDER BY id LIMIT ?",
        (TOPIC_INDEX_QUEUE_DEFAULT_STATUS, _float_or(now, 0.0), wanted),
    ).fetchall()
    return [_topic_index_row(row) for row in rows]


def mark_topic_index(
    conn: sqlite3.Connection,
    row_id: int,
    *,
    status: str,
    now: float = 0.0,
    attempts: int | None = None,
    next_attempt_at: float | None = None,
) -> bool:
    """改一行队列作业的状态：``done`` / ``failed`` / ``stale`` / ``pending``。

    ``done`` = 向量已落库；``failed`` = 重试次数用尽，不再自动重试；``stale`` = 迟到
    结果（作者谈资的 ``information_revision`` 已经变了），**不写向量**；``pending`` =
    这次失败但还有重试机会（配合 ``attempts + 1`` 与退避后的 ``next_attempt_at``）。

    ``attempts`` / ``next_attempt_at`` 给 ``None`` 就**保持原值**（例如标 ``done`` 时
    不该把重试计数清零，那是排查线索）；``now`` 进 ``updated_at``。

    **True = 真的改了一行**；状态不在白名单、``row_id`` 认不出、行不存在都是 False
    （不抛异常，和邻近写函数一个规矩）。
    """

    wanted = _topic_index_text(status)
    if wanted not in TOPIC_INDEX_QUEUE_STATUSES:
        return False
    ident = _int_or(row_id, 0)
    if ident <= 0:
        return False
    sql = "UPDATE topic_index_queue SET status = ?, updated_at = ?"
    args: list[Any] = [wanted, _float_or(now, 0.0)]
    if attempts is not None:
        sql += ", attempts = ?"
        args.append(max(_int_or(attempts, 0), 0))
    if next_attempt_at is not None:
        sql += ", next_attempt_at = ?"
        args.append(_float_or(next_attempt_at, 0.0))
    sql += " WHERE id = ?"
    args.append(ident)
    cursor = conn.execute(sql, tuple(args))
    conn.commit()
    return bool(cursor.rowcount)


def count_pending_topic_index(conn: sqlite3.Connection, *, scope_id: Any = None) -> int:
    """数还有多少行没算完（``status='pending'``）；空表返回 0。

    ``scope_id`` 不给（``None``）或给空串 = **所有会话组**，给了就只数那一组
    （见 :func:`_topic_index_scope_filter`）。
    """

    sql = "SELECT COUNT(*) FROM topic_index_queue WHERE status = ?"
    args: list[Any] = [TOPIC_INDEX_QUEUE_DEFAULT_STATUS]
    scope = _topic_index_scope_filter(scope_id)
    if scope:
        sql += " AND scope_id = ?"
        args.append(scope)
    return int(conn.execute(sql, tuple(args)).fetchone()[0] or 0)


def clear_topic_index(conn: sqlite3.Connection, *, scope_id: Any = None) -> int:
    """清掉队列行（**所有状态**，不只是 pending），返回删掉的条数。

    ``scope_id`` 不给（``None``）或给空串 = 清所有会话组；给了就只清那一组。
    这里**不动 ``topic_vectors``**——清向量是向量表的事，见
    :func:`delete_topic_vectors_for_scope`（``TopicIndexQueue.clear`` 两个都调）。
    """

    scope = _topic_index_scope_filter(scope_id)
    if scope:
        cursor = conn.execute("DELETE FROM topic_index_queue WHERE scope_id = ?", (scope,))
    else:
        cursor = conn.execute("DELETE FROM topic_index_queue")
    conn.commit()
    return int(cursor.rowcount or 0)


def _topic_facts(details_json: Any) -> list[str]:
    """``topics.details_json`` → 关键事实列表（坏 JSON / 没有 facts 都降级成 ``[]``）。

    ``Topic.to_row()`` 把 ``details`` 与 ``corrections`` 包成一个对象再序列化，关键事实
    在 ``details['facts']``（见 ``core/experience.py`` 的 ``merged.setdefault('facts', ...)``）。
    **所以先读嵌套层，再退回扁平层**：只有嵌套形状才有生产写入方，扁平层是给手写/旧数据
    的兼容兜底——以前这里直接读 ``payload['facts']``，于是生产数据里 facts 永远是 ``[]``，
    索引文本只剩 summary。
    这里只负责把它读出来，**不做任何排序或改写**（索引文本的配方在
    ``core/embedding_index.index_text``，库层不掺和）。
    """

    if isinstance(details_json, (bytes, bytearray, memoryview)):
        details_json = bytes(details_json).decode("utf-8", "replace")
    if not isinstance(details_json, str) or not details_json:
        return []
    try:
        payload = json.loads(details_json)
    except (TypeError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    nested = payload.get("details")
    facts = nested.get("facts") if isinstance(nested, dict) else None
    if facts is None:
        # 兼容扁平形状（手写数据/旧行）：只有嵌套层才是生产写入的形状。
        facts = payload.get("facts")
    if isinstance(facts, str):
        return [facts] if facts.strip() else []
    if not isinstance(facts, (list, tuple)):
        return []
    return [str(fact) for fact in facts if str(fact or "").strip()]


def _topic_available_where(
    *, scope_id: Any = "", now: float = 0.0, status: str = TOPIC_AVAILABLE, alias: str = ""
) -> tuple[list[str], list[Any]]:
    """``list_topic_ids_for_scope`` / ``topics_missing_vectors`` 共用的 WHERE 片段。

    ``alias`` 是表的别名（``topics_missing_vectors`` 里是 ``t``），给了就加前缀，免得
    子查询里的列名和外表撞车。``now <= 0`` = **不看有效期**（管理 / 重建索引的口径，
    与 ``list_topics_page`` 的 inventory 模式一致）；``now > 0`` = 只算还没过期的
    （``pinned`` 的永不过期）。``scope_id`` 空 = 所有会话组。
    """

    prefix = (str(alias) + ".") if alias else ""
    where = [prefix + "status = ?"]
    args: list[Any] = [_topic_index_text(status) or TOPIC_AVAILABLE]
    stamp = _float_or(now, 0.0)
    if stamp > 0:
        where.append(
            "(" + prefix + "pinned != 0 OR " + prefix + "expires_at IS NULL"
            " OR " + prefix + "expires_at > ?)"
        )
        args.append(stamp)
    scope = _topic_index_scope_filter(scope_id)
    if scope:
        where.append(prefix + "scope_id = ?")
        args.append(scope)
    return where, args


def _topic_index_source_row(row: Any) -> dict[str, Any]:
    """``topics`` 一行 → 入队作业的原料（``topic_id`` / 版本 / 组 / 摘要 / 关键事实）。"""

    item = _topic_row(row) or {}
    return {
        "topic_id": str(item.get("topic_id") or ""),
        "information_revision": _int_or(item.get("information_revision"), 1),
        "scope_id": str(item.get("scope_id") or ""),
        "summary": str(item.get("summary") or ""),
        "facts": _topic_facts(item.get("details_json")),
    }


def list_topic_ids_for_scope(
    conn: sqlite3.Connection,
    *,
    scope_id: Any = "",
    now: float = 0.0,
    status: str = TOPIC_AVAILABLE,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """分页列"当前有效"的谈资（每项 = 入队要的原料，见 :func:`_topic_index_source_row`）。

    过滤顺序就是 B1 铁律第 4 条要的"**先过滤后召回**"：``scope_id``（空 = 所有组）→
    ``status``（默认只算 ``available``）→ ``now``（``> 0`` 时只算没过期的，见
    :func:`_topic_available_where`）。排序键与 ``list_topics_page`` 同序
    （``updated_at DESC, topic_id DESC``），翻页稳定；``limit`` 上限 1000，``offset``
    负数按 0 算。
    """

    where, args = _topic_available_where(scope_id=scope_id, now=now, status=status)
    rows_wanted = _int_or(limit, 0)
    if rows_wanted <= 0:
        rows_wanted = 200
    rows_wanted = min(rows_wanted, 1000)
    skip = max(_int_or(offset, 0), 0)
    rows = conn.execute(
        "SELECT * FROM topics WHERE " + " AND ".join(where)
        + " ORDER BY updated_at DESC, topic_id DESC LIMIT ? OFFSET ?",
        (*args, rows_wanted, skip),
    ).fetchall()
    return [_topic_index_source_row(row) for row in rows]


def list_topic_vectors_for_topics(
    conn: sqlite3.Connection,
    topic_ids: Iterable[str],
    *,
    provider_id: str,
    space_fingerprint: str,
    recipe_version: str,
    status: Any = TOPIC_VECTOR_DEFAULT_STATUS,
) -> list[dict[str, Any]]:
    """按 ``topic_ids`` 取某个**向量空间**里的向量行（``vector`` 保持原始 BLOB）。

    三个身份列（``provider_id`` / ``space_fingerprint`` / ``recipe_version``）都必须给，
    缺一个就返回 ``[]``——不给自己猜空间（猜错就会拿到不可比的向量）；``status`` 默认
    只要 ``ready``，给空串则不过滤。``topic_ids`` 超过 400 个会自动分块查（sqlite 的
    变量上限），返回顺序按分块顺序，**不重排**（要排序是调用方的事）。
    """

    provider = _topic_vector_text(provider_id)
    fingerprint = _topic_vector_text(space_fingerprint)
    recipe = _topic_vector_text(recipe_version)
    if not provider or not fingerprint or not recipe:
        return []
    wanted = _topic_vector_text(status)
    found: list[dict[str, Any]] = []
    for ids in _id_chunks(topic_ids):
        sql = (
            "SELECT * FROM topic_vectors WHERE provider_id = ? AND space_fingerprint = ?"
            " AND recipe_version = ?"
        )
        args: list[Any] = [provider, fingerprint, recipe]
        if wanted:
            sql += " AND status = ?"
            args.append(wanted)
        sql += " AND topic_id IN (" + ",".join("?" for _ in ids) + ")"
        args.extend(ids)
        found.extend(dict(row) for row in conn.execute(sql, tuple(args)))
    return found


def delete_topic_vectors_for_scope(
    conn: sqlite3.Connection,
    *,
    provider_id: str,
    space_fingerprint: str,
    recipe_version: Any = None,
    scope_id: Any = None,
) -> int:
    """清掉某个**会话组 + 某个向量空间**的向量行，返回删掉的条数（"清空索引"用）。

    ``scope_id`` 不给（``None``）或空串 = 不过滤（连**已经查不到谈资的孤儿向量行**一起
    清，这才是"把这个空间清干净"）；给了就只清该组谈资的向量
    （``topic_id IN (SELECT topic_id FROM topics WHERE scope_id = ?)``）。

    ``recipe_version`` 不给（``None``）或空串 = 清这个空间下**所有配方**的行（换配方
    重建时不留旧行）；给了就只清那一个配方。``provider_id`` / ``space_fingerprint``
    缺一个就返回 0、什么都不删——空空间条件不做全表删除。

    **只删向量，不动队列**（队列是 :func:`clear_topic_index` 的事）。
    """

    provider = _topic_vector_text(provider_id)
    fingerprint = _topic_vector_text(space_fingerprint)
    if not provider or not fingerprint:
        return 0
    where = ["provider_id = ?", "space_fingerprint = ?"]
    args: list[Any] = [provider, fingerprint]
    recipe = _topic_vector_text(recipe_version)
    if recipe:
        where.append("recipe_version = ?")
        args.append(recipe)
    scope = _topic_index_scope_filter(scope_id)
    if scope:
        where.append("topic_id IN (SELECT topic_id FROM topics WHERE scope_id = ?)")
        args.append(scope)
    cursor = conn.execute("DELETE FROM topic_vectors WHERE " + " AND ".join(where), tuple(args))
    conn.commit()
    return int(cursor.rowcount or 0)


def topics_missing_vectors(
    conn: sqlite3.Connection,
    *,
    provider_id: str,
    space_fingerprint: str,
    recipe_version: str,
    scope_id: Any = "",
    now: float = 0.0,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """列"当前有效、但在这个向量空间里还没有 ``ready`` 向量"的谈资（``rescan`` 用）。

    "没有向量"是拿 ``topics`` 左连接 ``topic_vectors`` 的**反连接**判的，条件是四列
    同时相等：``topic_id`` + ``information_revision`` + ``provider_id`` +
    ``space_fingerprint`` + ``recipe_version``，且 ``status='ready'``。所以：

    * 换了 provider / 模型 / 维度（= 换了 ``space_fingerprint``）之后**全部谈资都算缺**，
      一次 ``rescan`` 就能重建，不需要删旧行（旧空间的行还在原位，互不污染）；
    * 谈资的 ``information_revision`` 变了之后**同一空间也算缺**，会重新入队。

    参数口径与 :func:`list_topic_ids_for_scope` 一致（``scope_id`` 空 = 所有组，
    ``now <= 0`` = 不看有效期），返回项也是同一形状（可直接喂
    ``TopicIndexQueue.enqueue``）。``provider_id`` / ``space_fingerprint`` /
    ``recipe_version`` 缺一个就返回 ``[]``。
    """

    provider = _topic_vector_text(provider_id)
    fingerprint = _topic_vector_text(space_fingerprint)
    recipe = _topic_vector_text(recipe_version)
    if not provider or not fingerprint or not recipe:
        return []
    where, args = _topic_available_where(scope_id=scope_id, now=now, alias="t")
    rows_wanted = _int_or(limit, 0)
    if rows_wanted <= 0:
        rows_wanted = 200
    rows_wanted = min(rows_wanted, 1000)
    sql = (
        "SELECT * FROM topics t WHERE " + " AND ".join(where)
        + " AND NOT EXISTS (SELECT 1 FROM topic_vectors v WHERE v.topic_id = t.topic_id"
        " AND v.information_revision = t.information_revision AND v.provider_id = ?"
        " AND v.space_fingerprint = ? AND v.recipe_version = ? AND v.status = ?)"
        " ORDER BY t.updated_at DESC, t.topic_id DESC LIMIT ?"
    )
    args.extend([provider, fingerprint, recipe, TOPIC_VECTOR_DEFAULT_STATUS, rows_wanted])
    rows = conn.execute(sql, tuple(args)).fetchall()
    return [_topic_index_source_row(row) for row in rows]


def drop_superseded_topic_index(
    conn: sqlite3.Connection,
    *,
    topic_id: str,
    information_revision: int,
    text_hash: str,
    provider_id: str = "",
    space_fingerprint: str = "",
    recipe_version: str = "",
) -> dict[str, int]:
    """删掉**同一条谈资**已经用不上的索引行，返回 ``{'queue': n, 'vectors': m}``。

    "索引文本改了要重算"（``TopicIndexQueue.refresh``）专用，**只认这一个 ``topic_id``**，
    别的谈资一行不碰：

    * ``topic_index_queue``：删掉**除目标幂等键之外**的全部行——别的
      ``information_revision``（改版后留下的旧作业）与**同一个 revision 下别的
      ``text_hash``**（改了 summary / details 但 ``information_revision`` 没变，于是旧行
      还是 ``done``／``pending``，:func:`enqueue_topic_index` 的幂等分支一行不动，这条谈资
      的向量就永远停在旧文本上）。目标那一行留着不动，交给 :func:`enqueue_topic_index` 走
      它自己的冲突分支（``pending`` / ``done`` 一行不动、死行复活），这里的删除**不越权**。
    * ``topic_vectors``：删同一个向量空间（``provider_id`` / ``space_fingerprint`` /
      ``recipe_version`` 三列同时相等）里 ``information_revision`` **与目标不等**的行。
      同一个 revision 的行**不删**——向量主键里没有 ``text_hash``，重算时
      :func:`upsert_topic_vector` 原地覆盖就是对的（先删反而会留下"没有向量"的窗口）。
      空间身份三列缺一个就**整段跳过**、一个向量行都不删（空空间条件不做删除，与
      :func:`delete_topic_vectors_for_scope` 同一规矩）。

    认不出（返回两个 0，一行不动、不抛）：``topic_id`` / ``text_hash`` 去空白后为空。
    队列的删除**不需要**空间三列：队列行与向量空间本来就无关（见
    :data:`TOPIC_INDEX_QUEUE_UNIQUE_COLUMNS` 上面的注释）。返回的两个计数是"删掉的条数"，
    调用方只用来观测。
    """

    target = _topic_index_text(topic_id)
    digest = _topic_index_text(text_hash)
    counts = {"queue": 0, "vectors": 0}
    if not target or not digest:
        return counts
    revision = _int_or(information_revision, 0)
    cursor = conn.execute(
        "DELETE FROM topic_index_queue WHERE topic_id = ?"
        " AND (information_revision <> ? OR text_hash <> ?)",
        (target, revision, digest),
    )
    counts["queue"] = int(cursor.rowcount or 0)
    provider = _topic_vector_text(provider_id)
    fingerprint = _topic_vector_text(space_fingerprint)
    recipe = _topic_vector_text(recipe_version)
    if provider and fingerprint and recipe:
        cursor = conn.execute(
            "DELETE FROM topic_vectors WHERE topic_id = ? AND provider_id = ?"
            " AND space_fingerprint = ? AND recipe_version = ? AND information_revision <> ?",
            (target, provider, fingerprint, recipe, revision),
        )
        counts["vectors"] = int(cursor.rowcount or 0)
    conn.commit()
    return counts


_DAILY_EXPERIENCES_DDL = """
CREATE TABLE IF NOT EXISTS daily_experiences (
    experience_id TEXT PRIMARY KEY,
    experience_day TEXT NOT NULL DEFAULT '',
    activity_kind TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'planned',
    started_at REAL NOT NULL DEFAULT 0,
    ended_at REAL NOT NULL DEFAULT 0,
    location_id TEXT NOT NULL DEFAULT '',
    location_name TEXT NOT NULL DEFAULT '',
    persona_id TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    short_text TEXT NOT NULL DEFAULT '',
    self_view TEXT NOT NULL DEFAULT '',
    result_summary TEXT NOT NULL DEFAULT '',
    source_event_ids TEXT NOT NULL DEFAULT '[]',
    related_task_id TEXT NOT NULL DEFAULT '',
    related_action_id TEXT NOT NULL DEFAULT '',
    related_tool_call_ids TEXT NOT NULL DEFAULT '[]',
    parent_id TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    send_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_daily_experiences_day
    ON daily_experiences (experience_day, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_daily_experiences_session
    ON daily_experiences (session_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_daily_experiences_status
    ON daily_experiences (status, updated_at DESC);
"""


def _migrate_daily_experiences(conn: sqlite3.Connection) -> None:
    """建每日经历账表与索引（可重复调用，只建表不写数据）。"""

    _run_ddl(conn, _DAILY_EXPERIENCES_DDL)


def _experience_row(row: Any) -> dict[str, Any]:
    """库表行 → 经历字典（JSON 列翻成 list/dict，坏值当空）。"""

    item = dict(row)
    for key in ("source_event_ids", "related_tool_call_ids"):
        raw = item.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = []
            item[key] = list(parsed) if isinstance(parsed, list) else []
        elif not isinstance(raw, list):
            item[key] = []
    send = item.get("send_json")
    if isinstance(send, str) and send.strip():
        try:
            parsed = json.loads(send)
        except json.JSONDecodeError:
            parsed = {}
        item["send"] = dict(parsed) if isinstance(parsed, dict) else {}
    elif not isinstance(send, dict):
        item["send"] = {}
    item.pop("send_json", None)
    return item


def save_experience(conn: sqlite3.Connection, experience: Mapping[str, Any]) -> dict[str, Any] | None:
    """存一条经历（按 ``experience_id`` upsert；没有 id 就当垃圾不写）。

    ⚠️ **终态不许被改口**：库里已经是终态（``succeeded``/``failed``/``cancelled``）时，
    这次写入只更新文本与 ``send``，状态与 ``ended_at`` 保持库里那份——纯逻辑已经保证
    幂等，这里再挡一道（并发收尾、重放老调用方都不会把"失败"洗成"成功"）。
    """

    key = _meme_text(experience.get("experience_id"))
    if not key:
        return None
    existing = get_experience(conn, key)
    terminal = {"succeeded", "failed", "cancelled"}
    status = _meme_text(experience.get("status")) or "planned"
    ended = _now_or(experience.get("ended_at"))
    if existing is not None and _meme_text(existing.get("status")) in terminal:
        status = _meme_text(existing.get("status"))
        ended = _now_or(existing.get("ended_at"))
    payload = {
        "experience_id": key,
        "experience_day": _meme_text(experience.get("experience_day")),
        "activity_kind": _meme_text(experience.get("activity_kind")),
        "status": status,
        "started_at": _now_or(experience.get("started_at")),
        "ended_at": ended,
        "location_id": _meme_text(experience.get("location_id")),
        "location_name": _meme_text(experience.get("location_name")),
        "persona_id": _meme_text(experience.get("persona_id")),
        "session_id": _meme_text(experience.get("session_id")),
        "short_text": _meme_text(experience.get("short_text")),
        "self_view": _meme_text(experience.get("self_view")),
        "result_summary": _meme_text(experience.get("result_summary")),
        "source_event_ids": json.dumps(
            [str(item) for item in (experience.get("source_event_ids") or []) if str(item)],
            ensure_ascii=False,
        ),
        "related_task_id": _meme_text(experience.get("related_task_id")),
        "related_action_id": _meme_text(experience.get("related_action_id")),
        "related_tool_call_ids": json.dumps(
            [str(item) for item in (experience.get("related_tool_call_ids") or []) if str(item)],
            ensure_ascii=False,
        ),
        "parent_id": _meme_text(experience.get("parent_id")),
        "revision": max(1, _meme_int(experience.get("revision"), 1)),
        "send_json": json.dumps(dict(experience.get("send") or {}), ensure_ascii=False),
        "created_at": _now_or(experience.get("created_at")),
        "updated_at": _now_or(experience.get("updated_at")),
    }
    conn.execute(
        "INSERT INTO daily_experiences (experience_id, experience_day, activity_kind, status,"
        " started_at, ended_at, location_id, location_name, persona_id, session_id, short_text,"
        " self_view, result_summary, source_event_ids, related_task_id, related_action_id,"
        " related_tool_call_ids, parent_id, revision, send_json, created_at, updated_at)"
        " VALUES (:experience_id, :experience_day, :activity_kind, :status, :started_at,"
        " :ended_at, :location_id, :location_name, :persona_id, :session_id, :short_text,"
        " :self_view, :result_summary, :source_event_ids, :related_task_id, :related_action_id,"
        " :related_tool_call_ids, :parent_id, :revision, :send_json, :created_at, :updated_at)"
        " ON CONFLICT(experience_id) DO UPDATE SET"
        " experience_day = excluded.experience_day, activity_kind = excluded.activity_kind,"
        " status = excluded.status, started_at = excluded.started_at, ended_at = excluded.ended_at,"
        " location_id = excluded.location_id, location_name = excluded.location_name,"
        " persona_id = excluded.persona_id, session_id = excluded.session_id,"
        " short_text = excluded.short_text, self_view = excluded.self_view,"
        " result_summary = excluded.result_summary,"
        " source_event_ids = excluded.source_event_ids,"
        " related_task_id = excluded.related_task_id,"
        " related_action_id = excluded.related_action_id,"
        " related_tool_call_ids = excluded.related_tool_call_ids,"
        " parent_id = excluded.parent_id, revision = excluded.revision,"
        " send_json = excluded.send_json, updated_at = excluded.updated_at",
        payload,
    )
    conn.commit()
    return get_experience(conn, key)


def get_experience(conn: sqlite3.Connection, experience_id: Any) -> dict[str, Any] | None:
    """按编号取一条经历（没有就是 ``None``）。"""

    key = _meme_text(experience_id)
    if not key:
        return None
    row = conn.execute(
        "SELECT * FROM daily_experiences WHERE experience_id = ?", (key,)
    ).fetchone()
    return _experience_row(row) if row is not None else None


def list_experiences(
    conn: sqlite3.Connection,
    *,
    day: Any = "",
    session_id: Any = "",
    persona_id: Any = "",
    status: Any = "",
    limit: Any = 50,
) -> list[dict[str, Any]]:
    """按世界日 / 会话 / 人格 / 状态取经历（时间倒序）。

    ``day`` 给空串 = 不限日（"今天到现在"由调用方给 ``world_day_key`` 算出来的那一天）。
    """

    sql = "SELECT * FROM daily_experiences WHERE 1 = 1"
    params: list[Any] = []
    for column, value in (
        ("experience_day", day),
        ("session_id", session_id),
        ("persona_id", persona_id),
        ("status", status),
    ):
        text = _meme_text(value)
        if text:
            sql += f" AND {column} = ?"
            params.append(text)
    sql += " ORDER BY started_at DESC, rowid DESC LIMIT ?"
    params.append(max(1, min(500, _meme_int(limit, 50))))
    return [_experience_row(row) for row in conn.execute(sql, tuple(params)).fetchall()]


def count_experiences(conn: sqlite3.Connection, *, day: Any = "", session_id: Any = "") -> int:
    """数一数经历（可只数某一天 / 某个会话）。"""

    sql = "SELECT COUNT(*) FROM daily_experiences WHERE 1 = 1"
    params: list[Any] = []
    for column, value in (("experience_day", day), ("session_id", session_id)):
        text = _meme_text(value)
        if text:
            sql += f" AND {column} = ?"
            params.append(text)
    row = conn.execute(sql, tuple(params)).fetchone()
    return int(row[0] or 0) if row else 0


def prune_experiences(conn: sqlite3.Connection, *, before_day: Any, keep_days_note: str = "") -> int:
    """删掉 ``before_day`` 之前的经历（按世界日字符串比大小，``YYYY-MM-DD`` 可直接比）。

    ``before_day`` 为空就不删（调用方给的是"保留 N 天"算出来的那一天）。
    """

    floor = _meme_text(before_day)
    if not floor:
        return 0
    removed = int(
        conn.execute(
            "DELETE FROM daily_experiences WHERE experience_day <> '' AND experience_day < ?",
            (floor,),
        ).rowcount
        or 0
    )
    conn.commit()
    return removed


_SOURCE_VISIBILITY_REPAIR_MARKER = "source_visibility_empty_declaration_repair"


_SOURCE_VISIBILITY_REPAIR_VERSION = 1


def _empty_declaration_clause() -> dict[str, Any]:
    """``{}`` 被"当声明"之后，最终留在 composite 里的那条子条款（deny_all 那份）。"""

    from ..topic_policy import normalize_policy

    return normalize_policy(normalize_policy({}))


def _is_empty_declaration_clause(clause: Any, fingerprint: Mapping[str, Any]) -> bool:
    """这一条子条款是不是"空声明"变的（逐字段相等；policy_revision 只是记账）。"""

    from ..topic_policy import normalize_policy

    try:
        normalized = normalize_policy(clause)
    except (TypeError, ValueError):
        return False
    left = {key: value for key, value in normalized.items() if key != "policy_revision"}
    right = {key: value for key, value in fingerprint.items() if key != "policy_revision"}
    return left == right


def plan_source_visibility_repair(
    conn: sqlite3.Connection,
) -> tuple[list[tuple[str, dict[str, Any], str, str]], list[tuple[str, str]]]:
    """只读规划：哪些行能证明"deny_all 来自空声明"、哪些放弃及原因。

    返回 ``(repairs, skipped)``：``repairs`` 里每项是
    ``(event_id, 重算后的 visibility, scope_id, origin_session_id)``；``skipped``
    里每项是 ``(event_id, 原因)``。**不改任何数据**（测量脚本也用它）。
    """

    from ..topic_policy import merge_policies, normalize_policy

    fingerprint = _empty_declaration_clause()
    repairs: list[tuple[str, dict[str, Any], str, str]] = []
    skipped: list[tuple[str, str]] = []
    rows = conn.execute(
        "SELECT event_id, scope_id, origin_session_id, visibility_json FROM source_events"
        " ORDER BY event_id"
    ).fetchall()
    for row in rows:
        event_id = str(row[0])
        row_scope = str(row[1] or "")
        row_origin = str(row[2] or "")
        data = _json_dict(row[3])
        clauses = data.get("source_policies")
        if not isinstance(clauses, (list, tuple)) or not clauses:
            continue  # 普通行：没有 composite，谈不上这个 bug
        if not all(isinstance(clause, Mapping) for clause in clauses):
            skipped.append((event_id, "unreadable composite"))
            continue
        artifacts = [c for c in clauses if _is_empty_declaration_clause(c, fingerprint)]
        if not artifacts:
            continue  # 没有"空声明条款"：不是这个 bug 的受害者
        if str(data.get("scope_id") or "") or str(data.get("origin_session_id") or ""):
            skipped.append((event_id, "aggregate keeps its own identity"))
            continue
        if row_scope or row_origin:
            skipped.append((event_id, "row keeps its own identity"))
            continue
        trusted: list[dict[str, Any]] = []
        reason = ""
        for clause in clauses:
            if _is_empty_declaration_clause(clause, fingerprint):
                continue
            policy = normalize_policy(clause)
            if policy.get("deny_all") is True:
                reason = "another deny_all clause"
                break
            if policy.get("source_policies"):
                reason = "nested composite clause"
                break
            if policy.get("authority") != "trusted_rule":
                reason = "untrusted clause"
                break
            if not policy.get("scope_id") or not policy.get("origin_session_id"):
                reason = "clause without exact identity"
                break
            trusted.append(policy)
        if reason:
            skipped.append((event_id, reason))
            continue
        if not trusted:
            skipped.append((event_id, "nothing left after the empty declaration"))
            continue
        scopes = {policy["scope_id"] for policy in trusted}
        origins = {policy["origin_session_id"] for policy in trusted}
        if len(scopes) != 1 or len(origins) != 1:
            skipped.append((event_id, "ambiguous clause identity"))
            continue
        rebuilt = (
            normalize_visibility(trusted[0])
            if len(trusted) == 1
            else normalize_visibility(merge_policies(*trusted))
        )
        if rebuilt.get("deny_all") is True:
            skipped.append((event_id, "rebuild still deny_all"))
            continue
        if rebuilt.get("scope_id") != trusted[0]["scope_id"] or (
            rebuilt.get("origin_session_id") != trusted[0]["origin_session_id"]
        ):
            skipped.append((event_id, "rebuild identity drifted"))
            continue
        survivors = rebuilt.get("source_policies") or []
        if any(_is_empty_declaration_clause(c, fingerprint) for c in survivors):
            skipped.append((event_id, "empty declaration survived rebuild"))
            continue
        if rebuilt.get("sensitivity") == "normal":
            from ..topic_policy import PolicyTarget, _check

            if not _check(
                rebuilt,
                PolicyTarget(
                    scope_id=rebuilt["scope_id"],
                    session_id=rebuilt["origin_session_id"],
                ),
                "introduce",
                False,
            ):
                skipped.append((event_id, "rebuild still denies"))
                continue
        repairs.append(
            (event_id, rebuilt, rebuilt["scope_id"], rebuilt["origin_session_id"])
        )
    return repairs, skipped


def repair_source_visibility_empty_declarations(
    conn: sqlite3.Connection,
) -> dict[str, Any]:
    """执行修复：只改 :func:`plan_source_visibility_repair` 证明过的行。

    返回统计 ``{"repaired", "skipped", "reasons", "scope_backfilled"}``。修过的行：
    ``visibility_json`` 换成重算的声明、空的行身份补成真实 scope/origin、
    ``policy_revision`` +1（这是真的改了一次）。其余行一个字节都不动。
    """

    repairs, skipped = plan_source_visibility_repair(conn)
    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(source_events)").fetchall()
    }
    bump = "policy_revision = policy_revision + 1, " if "policy_revision" in columns else ""
    backfilled = 0
    with _storage_transaction(conn):
        for event_id, policy, scope, origin in repairs:
            payload = json.dumps(policy, ensure_ascii=False, sort_keys=True)
            cursor = conn.execute(
                "UPDATE source_events SET "
                + bump
                + " visibility_json = ?,"
                " scope_id = CASE WHEN scope_id = '' THEN ? ELSE scope_id END,"
                " origin_session_id = CASE WHEN origin_session_id = '' THEN ?"
                " ELSE origin_session_id END WHERE event_id = ?",
                (payload, scope, origin, event_id),
            )
            backfilled += int(cursor.rowcount or 0)
    reasons: dict[str, int] = {}
    for _event_id, reason in skipped:
        reasons[reason] = reasons.get(reason, 0) + 1
    return {
        "repaired": len(repairs),
        "skipped": len(skipped),
        "reasons": reasons,
        "scope_backfilled": backfilled,
    }


def _migrate_source_visibility_empty_declaration_repair(
    conn: sqlite3.Connection,
) -> None:
    """一次性数据修复：把被"空声明"锁成 deny_all 的来源重算（幂等，做过即跳过）。"""

    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='source_events'"
    ).fetchone():
        return
    ensure_schema_meta(conn)
    if conn.execute(
        "SELECT 1 FROM schema_meta WHERE key = ?", (_SOURCE_VISIBILITY_REPAIR_MARKER,)
    ).fetchone():
        return  # 一次性：标记在就不重跑
    try:
        stats = repair_source_visibility_empty_declarations(conn)
        value = json.dumps(
            {
                "version": _SOURCE_VISIBILITY_REPAIR_VERSION,
                "at": time.time(),
                **stats,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        conn.execute(
            "INSERT INTO schema_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_SOURCE_VISIBILITY_REPAIR_MARKER, value),
        )
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


class TopicRepository(RepoComponent):
    """Domain repository for topic_repo."""

    ORPHAN_DECISION_GRACE = 3600.0

    def count_decision_batches(self) -> int:
        rows = self._query("SELECT COUNT(*) AS n FROM decision_batches")
        return int(rows[0]["n"]) if rows else 0

    def trim_decision_batches(self, *, before: float) -> int:
        """删掉 ``created_at < before`` 的决策批次，返回删掉的行数（0 = 没啥可删）。

        为什么盯着它：本机 state.db 里 ``decision_batches`` 占 40.7 MB（整库约 40%），
        119,318 行里 119,158 行是 ``pending``、其中 119,154 行既没有出站分段也没有
        决策输入——就是"建了批次再没下文"的孤儿。一天清一次、只留 14 天，幂等。

        连带清 ``decision_inputs``（纯记账行，指向被删的批次，留着就是永远取不到的
        死行，只会把库撑大）；**不动** ``outbox_segments``——那里是"她本来要说的话"，
        悄悄删掉就等于她又"不理人"了，正是这次要修的那类症状。

        ``created_at`` 上没有索引，所以这是全表扫：只在维护时一天跑一次，
        不在消息路径上（119k 行本机实测约几十毫秒）。
        """

        cutoff = float(before)
        self._execute(
            "DELETE FROM decision_inputs WHERE decision_id IN ("
            " SELECT decision_id FROM decision_batches WHERE created_at < ?)",
            (cutoff,),
        )
        cursor = self._execute(
            "DELETE FROM decision_batches WHERE created_at < ?", (cutoff,)
        )
        return int(cursor.rowcount or 0)

    def reap_orphan_decisions(self, *, now: float = 0.0, limit: int = 5000) -> int:
        """删掉"建了批次再没下文"的孤儿决策批次，返回删掉的行数。

        判定四条必须**同时**满足，全部在 SQL 里精确表达，不在 Python 里二次过滤：

        1. 状态非终态：不在 ``decided_silent`` / ``sent`` / ``cancelled`` 里
           （终态集合就是 ``_PROCESSED_STATUSES``）；
        2. ``created_at < now - 3600``：1 小时宽限，避免删掉正在进行的批次；
        3. 该批次**没有** ``outbox_segments`` 行——那里是她要说的话，一条都不能连坐；
        4. 该批次**没有** ``decision_inputs`` 行——输入账指向已删批次就是永远取不到的死行。

        ``limit`` 是**每批**删除的行数，不是总量：删完一批提交一次（``_execute``
        自带 commit），再删下一批，直到删空。这样 12 万行的积压不会变成一次长事务
        把库锁死。``now`` 不传（``0``）就用墙上时间；不是数字时返回 0，什么都不删。

        ``created_at`` 上的 ``idx_decision_batches_created(created_at, status)``
        由 ``_migrate_topics_storage`` 建；没有它这就是全表扫（只在维护里跑，能接受，
        但有了它 12 万行也只扫候选那一段）。
        """

        try:
            stamp = float(now)
        except (TypeError, ValueError):
            return 0
        if not math.isfinite(stamp):
            return 0
        if stamp <= 0:
            stamp = time.time()
        try:
            batch = int(limit)
        except (TypeError, ValueError, OverflowError):
            return 0
        if batch <= 0:
            return 0
        cutoff = stamp - self.ORPHAN_DECISION_GRACE
        # 终态用集合拼参数，不把状态名抄第二遍：抄错了就会删到终态行。
        terminal = tuple(sorted(_PROCESSED_STATUSES))
        marks = ",".join("?" for _ in terminal)
        sql = (
            "DELETE FROM decision_batches WHERE decision_id IN ("
            " SELECT b.decision_id FROM decision_batches b"
            f" WHERE b.status NOT IN ({marks})"
            " AND b.created_at < ?"
            " AND NOT EXISTS (SELECT 1 FROM outbox_segments s"
            "  WHERE s.decision_id = b.decision_id)"
            " AND NOT EXISTS (SELECT 1 FROM decision_inputs i"
            "  WHERE i.decision_id = b.decision_id)"
            " ORDER BY b.created_at LIMIT ?)"
        )
        total = 0
        while True:
            cursor = self._execute(sql, (*terminal, cutoff, batch))
            removed = int(cursor.rowcount or 0)
            total += removed
            if removed < batch:
                return total

    def record_source_event(self, event: Any) -> bool:
        """见模块级 :func:`record_source_event`：True = 这次真的插进去了。"""

        with self._lock:
            self._ensure_open()
            return record_source_event(self._conn, event)

    def get_source_event(self, event_id: str) -> dict[str, Any] | None:
        """见模块级 :func:`get_source_event`。"""

        with self._lock:
            self._ensure_open()
            return get_source_event(self._conn, event_id)

    def set_source_event_visibility(self, event: Any, visibility: Any) -> bool:
        """Merge and persist authority atomically across database connections."""
        with self.transaction() as conn:
            return set_source_event_visibility(conn, event, visibility)

    def source_event_visibility(self, event_id: str) -> dict[str, Any]:
        """见模块级 :func:`source_event_visibility`（``{}`` = 查不到许可）。"""

        with self._lock:
            self._ensure_open()
            return source_event_visibility(self._conn, event_id)

    def source_events_visibility(self, event_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """见模块级 :func:`source_events_visibility`（按候选 ID 批量精确查）。"""

        with self._lock:
            self._ensure_open()
            return source_events_visibility(self._conn, event_ids)

    def retract_source_event(self, event_id: str, *, now: float = 0.0) -> list[str]:
        """见模块级 :func:`retract_source_event`（来源撤回 + 派生谈资连坐）。"""

        with self._lock:
            self._ensure_open()
            return retract_source_event(self._conn, event_id, now=now)

    def list_source_events(
        self, *, scope_id: str = "", since: float = 0.0, limit: int = 100
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_source_events`。"""

        with self._lock:
            self._ensure_open()
            return list_source_events(
                self._conn, scope_id=scope_id, since=since, limit=limit
            )

    def list_source_events_window(
        self,
        *,
        after_seq: int = 0,
        to_seq: int = 0,
        limit: int = 200,
        scope_id: str = "",
        session_ids: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_source_events_window`（阶段F1 的登记序号窗口）。"""

        with self._lock:
            self._ensure_open()
            return list_source_events_window(
                self._conn,
                after_seq=after_seq,
                to_seq=to_seq,
                limit=limit,
                scope_id=scope_id,
                session_ids=session_ids,
            )

    def latest_source_event_seq(self) -> int:
        """见模块级 :func:`latest_source_event_seq`。"""

        with self._lock:
            self._ensure_open()
            return latest_source_event_seq(self._conn)

    def count_source_events(self, *, scope_id: str = "") -> int:
        """见模块级 :func:`count_source_events`。"""

        with self._lock:
            self._ensure_open()
            return count_source_events(self._conn, scope_id=scope_id)

    def record_operations(
        self,
        keys: Iterable[str],
        *,
        kind: str = "",
        session_id: str = "",
        now: float = 0.0,
    ) -> set[str]:
        """见模块级 :func:`record_operations`（阶段F3 的幂等账）。"""

        with self._lock:
            self._ensure_open()
            return record_operations(
                self._conn, keys, kind=kind, session_id=session_id, now=now
            )

    def has_operation(self, key: str) -> bool:
        """这个幂等键是不是已经被用过了（**只读**，不抢占）。"""

        with self._lock:
            self._ensure_open()
            return has_operation(self._conn, key)

    def list_applied_operations(
        self, *, session_id: str = "", limit: int = 200
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_applied_operations`。"""

        with self._lock:
            self._ensure_open()
            return list_applied_operations(self._conn, session_id=session_id, limit=limit)

    def attach_operation(self, event_id: str, operation_id: str) -> bool:
        """见模块级 :func:`attach_operation`：False = 该 operation_id 已被别的占用。"""

        with self._lock:
            self._ensure_open()
            return attach_operation(self._conn, event_id, operation_id)

    def find_event_by_operation(self, operation_id: str) -> dict[str, Any] | None:
        """见模块级 :func:`find_event_by_operation`。"""

        with self._lock:
            self._ensure_open()
            return find_event_by_operation(self._conn, operation_id)

    def record_share(self, share: Any) -> bool:
        """见模块级 :func:`record_share`：True = 这次真的插进去了（重复提交返回 False）。"""

        with self._lock:
            self._ensure_open()
            return record_share(self._conn, share)

    def get_share(self, share_id: str) -> dict[str, Any] | None:
        """见模块级 :func:`get_share`。"""

        with self._lock:
            self._ensure_open()
            return get_share(self._conn, share_id)

    def list_shares(
        self,
        *,
        scope_id: str = "",
        source_id: str = "",
        session_id: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_shares`。"""

        with self._lock:
            self._ensure_open()
            return list_shares(
                self._conn,
                scope_id=scope_id,
                source_id=source_id,
                session_id=session_id,
                limit=limit,
            )

    def count_shares(
        self, *, scope_id: str = "", source_id: str = "", session_id: str = ""
    ) -> int:
        """见模块级 :func:`count_shares`。"""

        with self._lock:
            self._ensure_open()
            return count_shares(
                self._conn,
                scope_id=scope_id,
                source_id=source_id,
                session_id=session_id,
            )

    def shares_for_source(
        self, source_id: str, *, revision: int | None = None
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`shares_for_source`（同一份信息的 revision 是否已介绍过）。"""

        with self._lock:
            self._ensure_open()
            return shares_for_source(self._conn, source_id, revision=revision)

    def mark_share_sent(
        self,
        share_id: str,
        *,
        status: str = "",
        platform_message_ids: Any = (),
        sent_at: float | None = None,
    ) -> bool:
        """见模块级 :func:`mark_share_sent`：True = 真的改到了行。"""

        with self._lock:
            self._ensure_open()
            return mark_share_sent(
                self._conn,
                share_id,
                status=status,
                platform_message_ids=platform_message_ids,
                sent_at=sent_at,
            )

    def record_topic(self, topic: Any) -> bool:
        """见模块级 :func:`record_topic`：True = 这次真的插进去了。"""

        with self._lock:
            self._ensure_open()
            return record_topic(self._conn, topic)

    def get_topic(self, topic_id: str) -> dict[str, Any] | None:
        """见模块级 :func:`get_topic`。"""

        with self._lock:
            self._ensure_open()
            return get_topic(self._conn, topic_id)

    def list_topics(
        self,
        *,
        session_id: str = "",
        scope_id: str = "",
        status: str = "",
        cursor: str = "",
        now: float = 0.0,
        limit: int = 100,
        source_kind: str = "",
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_topics`（默认不返回软删除的谈资，支持游标下推）。"""

        with self._lock:
            self._ensure_open()
            return list_topics(
                self._conn,
                session_id=session_id,
                scope_id=scope_id,
                status=status,
                cursor=cursor,
                now=now,
                limit=limit,
                source_kind=source_kind,
            )

    def list_visible_topics(
        self,
        *,
        session_id: str = "",
        scope_id: str = "",
        status: str = "",
        now: float = 0.0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_visible_topics`（过期的都不返回，给候选池用）。"""

        with self._lock:
            self._ensure_open()
            return list_visible_topics(
                self._conn,
                session_id=session_id,
                scope_id=scope_id,
                status=status,
                now=now,
                limit=limit,
            )

    def count_topics(
        self, *, session_id: str = "", scope_id: str = "", status: str = "",
        source_kind: str = "", now: float = 0.0
    ) -> int:
        """见模块级 :func:`count_topics`。"""

        with self._lock:
            self._ensure_open()
            return count_topics(
                self._conn, session_id=session_id, scope_id=scope_id, status=status,
                source_kind=source_kind, now=now
            )

    def update_topic(self, topic: Any, *, expected_version: int | None = None) -> bool:
        """见模块级 :func:`update_topic`：False = 版本冲突或行不存在，库里的行没动。"""

        with self._lock:
            self._ensure_open()
            return update_topic(self._conn, topic, expected_version=expected_version)

    def expire_topics_due(self, *, now: float) -> int:
        """见模块级 :func:`expire_topics_due`：返回这次转 expired 的条数。"""

        with self._lock:
            self._ensure_open()
            return expire_topics_due(self._conn, now=now)

    def delete_topic(self, topic_id: str, *, soft: bool = True) -> bool:
        """见模块级 :func:`delete_topic`：软删除默认查不到，``soft=False`` 才真删。"""

        with self._lock:
            self._ensure_open()
            return delete_topic(self._conn, topic_id, soft=soft)

    def record_claim(self, claim: Any) -> bool:
        """见模块级 :func:`record_claim`：False = 这个 key 已经有活跃 claim（抢锁失败）。"""

        with self._lock:
            self._ensure_open()
            return record_claim(self._conn, claim)

    def get_claim(self, claim_id: str) -> dict[str, Any] | None:
        """见模块级 :func:`get_claim`。"""

        with self._lock:
            self._ensure_open()
            return get_claim(self._conn, claim_id)

    def list_claims(
        self,
        *,
        source_id: str = "",
        session_id: str = "",
        status: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_claims`。"""

        with self._lock:
            self._ensure_open()
            return list_claims(
                self._conn,
                source_id=source_id,
                session_id=session_id,
                status=status,
                limit=limit,
            )

    def update_claim(self, claim: Any) -> bool:
        """见模块级 :func:`update_claim`：False = 行不存在或改完会撞上活跃唯一索引。"""

        with self._lock:
            self._ensure_open()
            return update_claim(self._conn, claim)

    def expire_claims(self, *, now: float, ttl: float | None = None) -> int:
        """见模块级 :func:`expire_claims`（``now`` 必传，库里不自己取时钟）。"""

        with self._lock:
            self._ensure_open()
            return expire_claims(self._conn, now=now, ttl=ttl)

    def upsert_topic_vector(self, **kwargs: Any) -> bool:
        """见模块级 :func:`upsert_topic_vector`：True = 这次真的写进去了。"""

        with self._lock:
            self._ensure_open()
            return upsert_topic_vector(self._conn, **kwargs)

    def get_topic_vector(
        self,
        topic_id: str,
        information_revision: int,
        provider_id: str,
        space_fingerprint: str,
        recipe_version: str,
    ) -> dict[str, Any] | None:
        """见模块级 :func:`get_topic_vector`（``vector`` 是原始 BLOB）。

        参数顺序与模块级函数、``TOPIC_VECTOR_KEY_COLUMNS`` 一致：
        ``space_fingerprint`` 在 ``recipe_version`` **前面**。
        """

        with self._lock:
            self._ensure_open()
            return get_topic_vector(
                self._conn,
                topic_id,
                information_revision,
                provider_id,
                space_fingerprint,
                recipe_version,
            )

    def delete_topic_vectors(self, topic_id: str) -> int:
        """见模块级 :func:`delete_topic_vectors`：返回删掉的条数。"""

        with self._lock:
            self._ensure_open()
            return delete_topic_vectors(self._conn, topic_id)

    def count_topic_vectors(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_topic_vectors`（空表 = 0）。"""

        with self._lock:
            self._ensure_open()
            return count_topic_vectors(self._conn, **kwargs)

    def list_topic_vectors(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_topic_vectors`（B0 只给接口，B1 才用）。"""

        with self._lock:
            self._ensure_open()
            return list_topic_vectors(self._conn, **kwargs)

    def enqueue_topic_index(self, **kwargs: Any) -> bool:
        """见模块级 :func:`enqueue_topic_index`：True = 这次真的新入队一行。"""

        with self._lock:
            self._ensure_open()
            return enqueue_topic_index(self._conn, **kwargs)

    def claim_topic_index_due(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`claim_topic_index_due`（只挑选，不改状态、不锁行）。"""

        with self._lock:
            self._ensure_open()
            return claim_topic_index_due(self._conn, **kwargs)

    def mark_topic_index(self, row_id: int, **kwargs: Any) -> bool:
        """见模块级 :func:`mark_topic_index`（done / failed / stale / pending）。"""

        with self._lock:
            self._ensure_open()
            return mark_topic_index(self._conn, row_id, **kwargs)

    def count_pending_topic_index(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_pending_topic_index`（空表 = 0）。"""

        with self._lock:
            self._ensure_open()
            return count_pending_topic_index(self._conn, **kwargs)

    def clear_topic_index(self, **kwargs: Any) -> int:
        """见模块级 :func:`clear_topic_index`：返回清掉的队列行数。"""

        with self._lock:
            self._ensure_open()
            return clear_topic_index(self._conn, **kwargs)

    def list_topic_ids_for_scope(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_topic_ids_for_scope`（分页列"当前有效"的谈资）。"""

        with self._lock:
            self._ensure_open()
            return list_topic_ids_for_scope(self._conn, **kwargs)

    def list_topic_vectors_for_topics(
        self, topic_ids: Iterable[str], **kwargs: Any
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_topic_vectors_for_topics`（``vector`` 是原始 BLOB）。"""

        with self._lock:
            self._ensure_open()
            return list_topic_vectors_for_topics(self._conn, topic_ids, **kwargs)

    def delete_topic_vectors_for_scope(self, **kwargs: Any) -> int:
        """见模块级 :func:`delete_topic_vectors_for_scope`：返回删掉的向量行数。"""

        with self._lock:
            self._ensure_open()
            return delete_topic_vectors_for_scope(self._conn, **kwargs)

    def topics_missing_vectors(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`topics_missing_vectors`（``rescan`` 用）。"""

        with self._lock:
            self._ensure_open()
            return topics_missing_vectors(self._conn, **kwargs)

    def drop_superseded_topic_index(self, **kwargs: Any) -> dict[str, int]:
        """见模块级 :func:`drop_superseded_topic_index`（``refresh`` 用，返回两个计数）。"""

        with self._lock:
            self._ensure_open()
            return drop_superseded_topic_index(self._conn, **kwargs)

    def save_experience(self, experience: Mapping[str, Any]) -> dict[str, Any] | None:
        """见模块级 :func:`save_experience`（同一编号只更新不新增）。"""

        with self._lock:
            self._ensure_open()
            return save_experience(self._conn, experience)

    def get_experience(self, experience_id: Any) -> dict[str, Any] | None:
        """见模块级 :func:`get_experience`。"""

        with self._lock:
            self._ensure_open()
            return get_experience(self._conn, experience_id)

    def list_experiences(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_experiences`（时间倒序、有界）。"""

        with self._lock:
            self._ensure_open()
            return list_experiences(self._conn, **kwargs)

    def count_experiences(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_experiences`。"""

        with self._lock:
            self._ensure_open()
            return count_experiences(self._conn, **kwargs)

    def prune_experiences(self, **kwargs: Any) -> int:
        """见模块级 :func:`prune_experiences`（按世界日删旧的）。"""

        with self._lock:
            self._ensure_open()
            return prune_experiences(self._conn, **kwargs)

    def query_topics_metadata(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            self._ensure_open()
            return query_topics_metadata(self._conn, **kwargs)

    def resolve_topic_page_now(self, **kwargs: Any) -> float:
        return resolve_topic_page_now(**kwargs)

    def list_topics_page(self, **kwargs: Any) -> dict[str, Any]:
        return self._storage_call('list_topics_page', **kwargs)

    def get_source_events_by_ids(self, event_ids: Iterable[str], **kwargs: Any) -> dict[str, Any]:
        return self._storage_call('get_source_events_by_ids', event_ids, **kwargs)

    def shares_for_sources(self, source_ids: Iterable[str], **kwargs: Any) -> list[dict[str, Any]]:
        return self._storage_call('shares_for_sources', source_ids, **kwargs)

    def get_topic_snapshot(self, topic_ids: Iterable[str], **kwargs: Any) -> dict[str, Any]:
        return self._storage_call('get_topic_snapshot', topic_ids, **kwargs)

    def begin_decision(self, decision_id: str, **kwargs: Any) -> dict[str, Any]:
        return self._storage_call('begin_decision', decision_id, **kwargs)

    def cancel_plan_execution(self, execution_id: str, *, association: dict[str, Any], now: float) -> dict[str, Any]:
        return self._storage_call('cancel_plan_execution', execution_id, association=association, now=now)

    def cancel_decision_for_regeneration(self, decision_id: str, *, now: float) -> bool:
        return self._storage_call('cancel_decision_for_regeneration', decision_id, now=now)

    def seal_outbox(self, decision_id: str, *, now: float) -> bool:
        return self._storage_call('seal_outbox', decision_id, now=now)

    def extend_decision_inputs(self, decision_id: str, *, event_ids: Iterable[str], now: float) -> bool:
        return self._storage_call('extend_decision_inputs', decision_id, event_ids=event_ids, now=now)

    def finalize_segment_exposure(self, segment_id: str, **kwargs: Any) -> list[dict[str, Any]]:
        return self._storage_call('finalize_segment_exposure', segment_id, **kwargs)

    def get_decision(self, decision_id: str) -> dict[str, Any] | None:
        return self._storage_call('get_decision', decision_id)

    def set_decision_status(self, decision_id: str, status: str, **kwargs: Any) -> dict[str, Any]:
        return self._storage_call('set_decision_status', decision_id, status, **kwargs)

    def get_processed_cursor(self, **kwargs: Any) -> int:
        return self._storage_call('get_processed_cursor', **kwargs)

    def event_processing_status(self, event_id: str, **kwargs: Any) -> dict[str, Any] | None:
        return self._storage_call('event_processing_status', event_id, **kwargs)

    def prepare_outbox_segment(self, segment_id: str, **kwargs: Any) -> dict[str, Any]:
        return self._storage_call('prepare_outbox_segment', segment_id, **kwargs)

    def reject_generated_segment(self, segment_id: str, *, now: float = 0.0) -> bool:
        return self._storage_call('reject_generated_segment', segment_id, now=now)

    def begin_segment_send(self, segment_id: str, **kwargs: Any) -> bool:
        return self._storage_call('begin_segment_send', segment_id, **kwargs)

    def record_segment_receipt(self, segment_id: str, **kwargs: Any) -> dict[str, Any]:
        return self._storage_call('record_segment_receipt', segment_id, **kwargs)

    def list_outbox_segments(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self._storage_call('list_outbox_segments', **kwargs)

    def acquire_share_claim(self, **kwargs: Any) -> bool:
        return self._storage_call('acquire_share_claim', **kwargs)

    def release_share_claim(self, **kwargs: Any) -> int:
        return self._storage_call('release_share_claim', **kwargs)

    def processed_event_ids(self, event_ids: Iterable[str], **kwargs: Any) -> list[str]:
        return self._storage_call('processed_event_ids', event_ids, **kwargs)

    def finish_decision(self, decision_id: str, status: str, **kwargs: Any) -> dict[str, Any]:
        return self.set_decision_status(decision_id, status, **kwargs)
