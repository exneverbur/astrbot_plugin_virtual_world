"""Shared SQLite helpers, base schema, and RepoComponent proxy."""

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


VW_SKILLS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS vw_skills (
    skill_id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    when_to_use TEXT NOT NULL DEFAULT '[]',
    when_not TEXT NOT NULL DEFAULT '',
    steps TEXT NOT NULL DEFAULT '[]',
    capabilities TEXT NOT NULL DEFAULT '[]',
    verify TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    scope TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'agent',
    version INTEGER NOT NULL DEFAULT 1,
    hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'candidate',
    use_count INTEGER NOT NULL DEFAULT 0,
    last_used_at REAL NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    schema_version INTEGER NOT NULL DEFAULT 2
);
CREATE INDEX IF NOT EXISTS idx_vw_skills_status
    ON vw_skills (status, updated_at DESC);
"""


SCHEMA = """
CREATE TABLE IF NOT EXISTS world_state (
    session_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS node_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL DEFAULT '',
    persona_id TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'group_persona',
    node_id TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'scene',
    related_users TEXT NOT NULL DEFAULT '[]',
    emotion TEXT NOT NULL DEFAULT '',
    weight REAL NOT NULL DEFAULT 0.5,
    created_at REAL NOT NULL,
    last_recalled REAL NOT NULL DEFAULT 0,
    recall_count INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'runtime'
);
CREATE INDEX IF NOT EXISTS idx_session_persona_node
    ON node_memory (session_id, persona_id, node_id);
CREATE INDEX IF NOT EXISTS idx_session_node ON node_memory (session_id, node_id);
CREATE INDEX IF NOT EXISTS idx_persona_node ON node_memory (persona_id, node_id);

CREATE TABLE IF NOT EXISTS user_relation (
    session_id TEXT NOT NULL,
    persona_id TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL,
    memories TEXT NOT NULL DEFAULT '[]',
    affinity REAL NOT NULL DEFAULT 0.5,
    updated_at REAL NOT NULL,
    PRIMARY KEY (session_id, persona_id, user_id)
);

-- 用户画像：一人一行（按"她"存，group_id = 会话组代表会话）
CREATE TABLE IF NOT EXISTS user_profile (
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    affinity REAL NOT NULL DEFAULT 0,
    first_seen_at REAL NOT NULL DEFAULT 0,
    last_seen_at REAL NOT NULL DEFAULT 0,
    message_count INTEGER NOT NULL DEFAULT 0,
    digest TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (group_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_profile_seen ON user_profile (group_id, last_seen_at);

-- 关于他的事实（喜好 / 约定 / 习惯…），每条都留着"他说的原话"
CREATE TABLE IF NOT EXISTS user_fact (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'other',
    text TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '',
    context TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.6,
    status TEXT NOT NULL DEFAULT 'active',
    source_session TEXT NOT NULL DEFAULT '',
    pinned INTEGER NOT NULL DEFAULT 0,
    mentions TEXT NOT NULL DEFAULT '[]',
    first_at REAL NOT NULL,
    last_confirmed_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fact_user ON user_fact (group_id, user_id, status);

-- 关系（一个人可以有多条：既是主人也是男友；解除后保留成 past）
CREATE TABLE IF NOT EXISTS user_bond (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    type TEXT NOT NULL,
    slot TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'current',
    since REAL NOT NULL DEFAULT 0,
    until REAL NOT NULL DEFAULT 0,
    evidence TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.6,
    asserted_by TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bond_user ON user_bond (group_id, user_id, status);

-- 好感度变化日志（可见、可解释）
CREATE TABLE IF NOT EXISTS affinity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    at REAL NOT NULL,
    delta REAL NOT NULL DEFAULT 0,
    value_after REAL NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_affinity_user ON affinity_log (group_id, user_id, at);

-- 信赖值观测（T15-S3）：这条记录是**结算凭据**，不是展示数据。
-- 唯一约束 ``(source_kind, source_id, person_id)`` 就是幂等闸门：同一次整理重试、
-- 同一条承诺结算两遍，第二次 INSERT 直接被挡掉，绝不会二次加分。
-- B 通道（事件内即时结算）还没落地，``due_at`` / ``horizon_days`` / ``status``
-- 这些承诺类列等 B 实现时再补，本轮只落 A 通道用得到的部分。
CREATE TABLE IF NOT EXISTS trust_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL DEFAULT '',
    person_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'advice',
    delta REAL NOT NULL DEFAULT 0,
    value_after REAL NOT NULL DEFAULT 0,
    evidence TEXT NOT NULL DEFAULT '',
    source_kind TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    applied INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    UNIQUE (source_kind, source_id, person_id)
);
CREATE INDEX IF NOT EXISTS idx_trust_person
    ON trust_observations (group_id, person_id, created_at);

CREATE TABLE IF NOT EXISTS event_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL DEFAULT '',
    persona_id TEXT NOT NULL DEFAULT '',
    world_time INTEGER NOT NULL DEFAULT 0,
    event_type TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    tool_call_id TEXT NOT NULL DEFAULT '',
    origin_session TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_event_session ON event_log (session_id, created_at);
-- 注意：``idx_event_tool_call``（event_log.tool_call_id）**不能**写在这里。
-- SCHEMA 在 ``_migrate()`` **之前**执行，老库上 ``CREATE TABLE IF NOT EXISTS`` 是空操作
-- （表已存在、没有这一列），紧跟的建索引语句就会 "no such column" 把插件整个挡在启动外。
-- 新列的索引一律交给 ``_migrate_event_log_tool_call_id()``：它先 ALTER 加列再建索引，
-- 新库（列已在）与老库（补列）两条路径都覆盖。

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS state_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    world_time INTEGER NOT NULL DEFAULT 0,
    at REAL NOT NULL,
    affect REAL NOT NULL DEFAULT 0,
    valence REAL NOT NULL DEFAULT 0.5,
    energy REAL NOT NULL DEFAULT 0,
    loneliness REAL NOT NULL DEFAULT 0,
    curiosity REAL NOT NULL DEFAULT 0,
    boredom REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_state_history ON state_history (session_id, at);

CREATE TABLE IF NOT EXISTS image_cache (
    fingerprint TEXT PRIMARY KEY,
    caption TEXT NOT NULL DEFAULT '',
    prefix TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    hits INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    last_used_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS image_caption_failure (
    fingerprint TEXT PRIMARY KEY,
    reason TEXT NOT NULL DEFAULT '',
    failed_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule_fire (
    session_id TEXT NOT NULL,
    schedule_id TEXT NOT NULL,
    day_key TEXT NOT NULL,
    slot TEXT NOT NULL DEFAULT '',
    fired_at REAL NOT NULL,
    PRIMARY KEY (session_id, schedule_id, day_key, slot)
);

CREATE TABLE IF NOT EXISTS forward_cache (
    fingerprint TEXT PRIMARY KEY,
    summary TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    hits INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    last_used_at REAL NOT NULL
);
"""


_MIGRATE_SCHEDULE_FIRE = """
ALTER TABLE schedule_fire RENAME TO schedule_fire_legacy;
CREATE TABLE schedule_fire (
    session_id TEXT NOT NULL,
    schedule_id TEXT NOT NULL,
    day_key TEXT NOT NULL,
    slot TEXT NOT NULL DEFAULT '',
    fired_at REAL NOT NULL,
    PRIMARY KEY (session_id, schedule_id, day_key, slot)
);
INSERT OR IGNORE INTO schedule_fire (session_id, schedule_id, day_key, slot, fired_at)
    SELECT session_id, schedule_id, day_key, '', fired_at FROM schedule_fire_legacy;
DROP TABLE schedule_fire_legacy;
"""


def _json_list(value: Any) -> list[Any]:
    """把库里存的 JSON 数组读回来（坏了就当空列表）。"""

    try:
        data = json.loads(value or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return list(data) if isinstance(data, list) else []


class _TransactionConnection:
    """事务期间的连接代理：让 ``conn.commit()`` 变成"先攒着"（阶段F3）。

    整理结果必须**一个事务提交**（计划 §10 F3"提交前任何出错 rollback，不部分成功
    却标全成功"）。可记忆 / 画像 / 游标的写函数各自都会 ``conn.commit()``，
    所以事务期间把 ``Database._conn`` 换成这个代理：``execute`` 照旧落到真连接，
    ``commit()`` 什么都不做，等 :meth:`Database.transaction` 退出时统一提交或回滚。
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def commit(self) -> None:
        """事务里由外层统一提交。"""

    def rollback(self) -> None:
        """事务里由外层统一回滚。"""

    def close(self) -> None:
        """代理不负责关闭连接。"""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def _strict_json_object(value: Any) -> str:
    import math
    def validate(item: Any) -> None:
        if item is None or isinstance(item, (str, bool, int)):
            return
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError('non-finite KV claim payload')
            return
        if isinstance(item, list):
            for entry in item:
                validate(entry)
            return
        if isinstance(item, dict):
            for key, entry in item.items():
                if not isinstance(key, str):
                    raise ValueError('KV claim object keys must be strings')
                validate(entry)
            return
        raise ValueError('KV claim payload must contain only JSON values')
    if not isinstance(value, dict):
        raise ValueError('KV claim payload must be an object')
    try:
        validate(value)
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (RecursionError, TypeError) as exc:
        raise ValueError('invalid KV claim payload') from exc


_WRITE_SQL_WORDS = frozenset(
    {"or", "ignore", "replace", "rollback", "abort", "fail", "into", "from"}
)


def _is_read_sql(sql: str) -> bool:
    """这条 SQL 是不是纯读（读失败不算"写失败"，不该进 ``last_write_error``）。"""

    return str(sql or "").lstrip()[:6].lower() in {"select"}


def _write_op(sql: str) -> str:
    """把写 SQL 前两个词当操作名：``insert:world_state`` / ``delete:decision_batches``。

    只为了在 ``/vw status`` 里一眼看出**哪条写**失败了——磁盘满的时候，
    知道「是 world_state 写不进去」比知道「有个异常」有用得多。认不出来就退回动词。
    """

    words = [word.strip('"`[];()') for word in str(sql or "").split()]
    if not words:
        return "write"
    head = words[0].lower()
    for word in words[1:4]:
        low = word.lower()
        if not low or low in _WRITE_SQL_WORDS:
            continue
        if not (low[0].isalpha() or low[0] == "_"):
            continue
        return f"{head}:{low}"
    return head


_SCHEMA_META_DDL = """
CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _json_dict(value: Any) -> dict[str, Any]:
    """把库里存的 JSON 对象读回来（坏 JSON / 非对象一律当空 dict，不抛异常）。"""

    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, (bytes, bytearray)):
        try:
            value = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return {}
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        data = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(data) if isinstance(data, dict) else {}


def ensure_schema_meta(conn: sqlite3.Connection) -> None:
    """建 ``schema_meta(key, value)``（幂等）。"""

    conn.executescript(_SCHEMA_META_DDL)
    conn.commit()


def get_schema_version(conn: sqlite3.Connection) -> int:
    """读 ``schema_meta.schema_version``；表不存在 / 值坏了都给 0。

    读一律以 ``schema_meta`` 为准，``PRAGMA user_version`` 只是冗余镜像。
    """

    try:
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
    except sqlite3.OperationalError:
        return 0
    if row is None:
        return 0
    try:
        return int(str(row[0]).strip())
    except (TypeError, ValueError):
        return 0


def set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    """写 ``schema_meta.schema_version``（``INSERT ... ON CONFLICT``，幂等）。

    顺带把 ``PRAGMA user_version`` 写成同一个数（冗余镜像，方便别的 SQLite 工具
    看一眼）；读的时候不用它。
    """

    try:
        number = int(version)
    except (TypeError, ValueError):
        return
    conn.execute(
        "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(number),),
    )
    conn.execute(
        "INSERT INTO schema_meta (key, value) VALUES ('schema_applied_at', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(time.time()),),
    )
    conn.commit()
    try:
        conn.execute(f"PRAGMA user_version = {number}")
    except sqlite3.Error:  # pragma: no cover - 个别 SQLite 构建不给写，不影响真相
        pass


def _json_text_list(value: Any) -> list[str]:
    """JSON 数组列 → 字符串列表（坏 JSON、单串、None 都不抛）。"""

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            value = [value]
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        value = [value]
    try:
        items = list(value)
    except TypeError:
        items = [value]
    result: list[str] = []
    for item in items:
        text = item.decode("utf-8", "replace") if isinstance(item, (bytes, bytearray)) else str(item)
        text = text.strip()
        if text and text not in result:
            result.append(text)
    return result


def _run_ddl(conn: sqlite3.Connection, script: str) -> None:
    """把一个 DDL 脚本在**一个事务**里跑完（失败整体回滚后抛出，不留半张表）。

    坑：``executescript`` 会先把调用方挂着的事务隐式 COMMIT 掉，所以事务边界必须
    写在**脚本里面**（``BEGIN; ... COMMIT;``），在外面 ``conn.execute("BEGIN")``
    再调 ``executescript`` 是没用的——中间失败会留下建了一半的表。
    """

    try:
        conn.executescript(f"BEGIN;\n{script}\nCOMMIT;")
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


def _int_or(value: Any, default: int) -> int:
    """整数列容错：``int()`` 不了就用默认值（坏值不抛）。"""

    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float_or(value: Any, default: float) -> float:
    """浮点列容错：``float()`` 不了就用默认值。"""

    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _json_object_text(value: Any, default: str = "{}") -> str:
    """JSON 对象列 → 合法 JSON 文本（坏 JSON / None 降级 default，不抛）。

    ``Topic.to_row()`` 写 ``details_json`` 时是把 ``details`` 和 ``corrections``
    包成一个对象再序列化，这里只保证落库的是合法 JSON，**不改结构**。
    """

    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            json.loads(value)
        except (TypeError, ValueError):
            return default
        return value
    if value is None:
        return default
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return default


def pack_vector(values: Iterable[float]) -> bytes:
    """``list[float] -> bytes``：按小端 float32 紧凑打包（与 ``numpy '<f4'`` 同字节序）。

    一个数 4 字节、空列表打包成 ``b''``；不做 NaN / Inf 校验（那是 B1 写库前的
    事，这里只负责字节层的可往返）。值不是实数（字符串以外的东西、对象……）时抛
    :class:`ValueError`——纯函数，不静默吞掉坏输入。
    """

    try:
        data = [float(value) for value in values]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("vector values must be real numbers") from exc
    return struct.pack("<%df" % len(data), *data)


def unpack_vector(blob: bytes | bytearray | memoryview) -> list[float]:
    """``bytes -> list[float]``：把 :func:`pack_vector` 的字节解回浮点列表（可往返）。

    ``b''`` 解成 ``[]``；长度不是 4 的倍数（不是 float32 载荷）、或者给来的是
    ``str``（把文本误当 BLOB）、``int``（``bytes(8)`` 会静默造出 8 个零字节，比"报错"
    危险得多）时抛 :class:`ValueError`，不猜、不截断。解出来的数是 float32 精度
    （例如 ``0.1`` 会变成 ``0.10000000149011612``），调用方按 float32 的误差容忍比对。
    """

    if isinstance(blob, (str, int)):
        raise ValueError("vector blob must be bytes, not text or a byte count")
    try:
        raw = bytes(blob)
    except (TypeError, ValueError) as exc:
        raise ValueError("vector blob must be bytes") from exc
    if len(raw) % 4 != 0:
        raise ValueError("vector blob length must be a multiple of 4")
    if not raw:
        return []
    return list(struct.unpack("<%df" % (len(raw) // 4), raw))


def _now_or(value: Any, default: float = 0.0) -> float:
    """时间戳容错：``float()`` 不了就用默认值（坏值不抛）。"""

    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _meme_text(value: Any) -> str:
    """收藏相关文本列的归一：``None`` 当空串，两端空白去掉。"""

    return str(value or "").strip()


def _meme_int(value: Any, default: int = 0) -> int:
    """收藏相关整数列的归一：``bool`` 不当数字，坏值退回默认。"""

    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _meme_float(value: Any, default: float = 0.0) -> float:
    """收藏相关浮点列的归一：坏值退回默认。"""

    if isinstance(value, bool) or value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: object) -> int:
    """``int(value)`` 但绝不抛：""/None/"abc" 都算 0（模型编出来的 id 会走到这里）。"""

    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _table_has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """表里有没有这一列（读不到表/列都算没有；fail-soft，不抛）。"""

    try:
        return any(
            str(row["name"]) == column for row in conn.execute(f"PRAGMA table_info({table})")
        )
    except sqlite3.Error:
        return False


def _db_override(name: str, default: Any) -> Any:
    """Resolve monkeypatched symbol on ``core.db`` when tests patch ``core.db.<name>``."""
    import sys

    pkg_parent = (__package__ or "").rsplit(".", 1)[0]
    db_mod = sys.modules.get(f"{pkg_parent}.db") if pkg_parent else None
    if db_mod is None:
        db_mod = sys.modules.get("core.db")
    if db_mod is not None and name in db_mod.__dict__:
        return db_mod.__dict__[name]
    return default


class RepoComponent:
    """Base repository component delegating attribute/connection access to ``Database``."""

    def __init__(self, db: Any) -> None:
        object.__setattr__(self, "_db", db)

    def __getattribute__(self, name: str) -> Any:
        if name == "_db" or (name.startswith("__") and name.endswith("__")):
            return object.__getattribute__(self, name)
        db = object.__getattribute__(self, "_db")
        if db is not None and name in db.__dict__:
            return db.__dict__[name]
        try:
            return object.__getattribute__(self, name)
        except AttributeError:
            if db is None:
                raise
            return getattr(db, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "_db":
            object.__setattr__(self, name, value)
            return
        db = object.__getattribute__(self, "_db")
        setattr(db, name, value)
