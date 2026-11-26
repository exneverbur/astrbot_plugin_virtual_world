"""Repository module: meme_repo."""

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
from ._base import _int_or, _meme_float, _meme_int, _meme_text, _now_or, _run_ddl, pack_vector
from .topic_repo import _id_chunks, _topic_vector_text

MEME_ID_PREFIX = "meme_"


MEME_ID_DIGITS = 6


MEME_EXPOSURE_STATES = ("pending", "claimed", "delivered", "failed")


MEME_EXPOSURE_PENDING = "pending"


MEME_EXPOSURE_CLAIMED = "claimed"


MEME_EXPOSURE_DELIVERED = "delivered"


MEME_EXPOSURE_FAILED = "failed"


MEME_ENTRY_STATUS_ENABLED = "enabled"


MEME_ENTRY_STATUS_DISABLED = "disabled"


MEME_ENTRY_STATUS_DELETED = "deleted"


MEME_USAGE_ATTEMPTED = "attempted"


MEME_USAGE_SENT = "sent"


MEME_USAGE_RECEIPT = "receipt"


MEME_USAGE_ACCEPTED = "accepted"


MEME_USAGE_REJECTED = "rejected"


MEME_USAGE_FAILED = "failed"


MEME_PIN_REF_PREFIX = "meme:"


MEME_SCOPE_ANY = "*"


_MEME_ASSETS_DDL = """
CREATE TABLE IF NOT EXISTS meme_assets (
    media_id TEXT PRIMARY KEY,
    mime TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT NOT NULL DEFAULT '',
    -- 图片尺寸与帧数（M1 只记下来，抽帧/缩放是后面的事）
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    frame_count INTEGER NOT NULL DEFAULT 0,
    is_animated INTEGER NOT NULL DEFAULT 0,
    -- 逗号分隔的标签：M1 只留列，不给编辑入口
    tags TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_meme_assets_created
    ON meme_assets (created_at DESC);
"""


_MEME_ENTRIES_DDL = """
CREATE TABLE IF NOT EXISTS meme_entries (
    entry_id TEXT PRIMARY KEY,
    -- 内容身份：与 meme_assets / 资产库同一个 media_id（sha256）。
    -- 同一条收藏换底层文件要**显式改这一列**，那张图于是换了身份。
    media_id TEXT NOT NULL DEFAULT '',
    -- 世界作用域（默认 '' = 整个世界共用一本收藏）+ 角色（预留，M1 不按它过滤）
    scope_id TEXT NOT NULL DEFAULT '',
    persona_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    -- 语义四件套：什么时候用、什么时候别用、她自己的批注
    meaning TEXT NOT NULL DEFAULT '',
    use_when TEXT NOT NULL DEFAULT '',
    avoid_when TEXT NOT NULL DEFAULT '',
    personal_note TEXT NOT NULL DEFAULT '',
    -- 软偏好：越大越优先（0 = 不偏不倚）
    preference REAL NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'enabled',
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    deleted_at REAL NOT NULL DEFAULT 0
);
-- 同一本收藏里名字不能撞（名字留空的不算）
CREATE UNIQUE INDEX IF NOT EXISTS idx_meme_entries_scope_name
    ON meme_entries (scope_id, name) WHERE name != '';
-- 一个 media_id 只允许一条没删的收藏：这就是"同字节 → 同一个 media_id、不重复建条目"
CREATE UNIQUE INDEX IF NOT EXISTS idx_meme_entries_media
    ON meme_entries (media_id) WHERE status != 'deleted' AND media_id != '';
CREATE INDEX IF NOT EXISTS idx_meme_entries_scope_status
    ON meme_entries (scope_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_meme_entries_media_id
    ON meme_entries (media_id);
"""


_MEME_SOURCES_DDL = """
CREATE TABLE IF NOT EXISTS meme_sources (
    source_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    message_id TEXT NOT NULL DEFAULT '',
    sender_id TEXT NOT NULL DEFAULT '',
    -- 人发过它的**真实来源**（会话 id / 群号 / 导入来源），与"使用范围"分开存
    origin TEXT NOT NULL DEFAULT '',
    origin_kind TEXT NOT NULL DEFAULT '',
    -- 使用范围：'*' = 不限；否则逗号分隔的 kind / kind:id。
    -- **同资源多来源取交集**（见 core.meme_settings.meme_scope_intersection）：
    -- 多一个来源不能放宽限制。
    allowed_scopes TEXT NOT NULL DEFAULT '*',
    occurred_at REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_meme_sources_entry ON meme_sources (entry_id);
CREATE INDEX IF NOT EXISTS idx_meme_sources_session ON meme_sources (session_id, occurred_at);
"""


_MEME_VARIANTS_DDL = """
CREATE TABLE IF NOT EXISTS meme_variants (
    variant_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_a TEXT NOT NULL,
    entry_b TEXT NOT NULL,
    -- suspected（形近，可能只是换字） / confirmed（人工确认是同一个梗）
    relation TEXT NOT NULL DEFAULT 'suspected',
    similarity REAL NOT NULL DEFAULT 0,
    -- 差异说明：换字近似图**保留差异**，合并是有意的、可解释的
    diff_note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    UNIQUE (entry_a, entry_b)
);
CREATE INDEX IF NOT EXISTS idx_meme_variants_a ON meme_variants (entry_a);
CREATE INDEX IF NOT EXISTS idx_meme_variants_b ON meme_variants (entry_b);
"""


_MEME_USAGE_DDL = """
CREATE TABLE IF NOT EXISTS meme_usage (
    usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    message_id TEXT NOT NULL DEFAULT '',
    phase_id TEXT NOT NULL DEFAULT '',
    -- attempted（想发/试过） / sent（发出去了） / receipt（平台回执）
    -- / accepted（真正被接受） / rejected / failed
    kind TEXT NOT NULL DEFAULT 'attempted',
    outcome TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_meme_usage_entry ON meme_usage (entry_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_meme_usage_session ON meme_usage (session_id, created_at DESC);
"""


_MEME_EXPOSURES_DDL = """
CREATE TABLE IF NOT EXISTS image_exposures (
    occurrence_id TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    media_id TEXT,
    phase_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    claimed_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (occurrence_id, phase_id)
);
CREATE INDEX IF NOT EXISTS idx_image_exposures_state
    ON image_exposures (state, updated_at);
CREATE INDEX IF NOT EXISTS idx_image_exposures_media
    ON image_exposures (media_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_image_exposures_session
    ON image_exposures (session_id, updated_at);
"""


_MEME_COLLECT_DDL = """
CREATE TABLE IF NOT EXISTS meme_collect_candidates (
    candidate_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    media_id TEXT NOT NULL,
    caption TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'chat',
    status TEXT NOT NULL DEFAULT 'pending',
    seen_at REAL NOT NULL DEFAULT 0,
    reviewed_at REAL NOT NULL DEFAULT 0,
    sheet_id TEXT NOT NULL DEFAULT '',
    ref_index INTEGER NOT NULL DEFAULT 0,
    entry_id TEXT NOT NULL DEFAULT ''
);
-- 老库上可能建过"media_id 全量唯一"的索引：先拆掉，再建只约束 pending 的部分索引
DROP INDEX IF EXISTS idx_meme_collect_media;
CREATE UNIQUE INDEX IF NOT EXISTS idx_meme_collect_media
    ON meme_collect_candidates (media_id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_meme_collect_session
    ON meme_collect_candidates (session_id, status, seen_at);
CREATE INDEX IF NOT EXISTS idx_meme_collect_sheet
    ON meme_collect_candidates (sheet_id, ref_index);

CREATE TABLE IF NOT EXISTS meme_collect_reviews (
    review_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    sheets INTEGER NOT NULL DEFAULT 0,
    offered INTEGER NOT NULL DEFAULT 0,
    picked INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'done',
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_meme_collect_reviews_session
    ON meme_collect_reviews (session_id, created_at);
"""


_MEMES_DDL = (
    _MEME_ASSETS_DDL
    + _MEME_ENTRIES_DDL
    + _MEME_SOURCES_DDL
    + _MEME_VARIANTS_DDL
    + _MEME_USAGE_DDL
    + _MEME_EXPOSURES_DDL
)


_MEME_VECTORS_DDL = """
CREATE TABLE IF NOT EXISTS meme_vectors (
    entry_id TEXT NOT NULL,
    information_revision INTEGER NOT NULL DEFAULT 1,
    provider_id TEXT NOT NULL,
    space_fingerprint TEXT NOT NULL,
    recipe_version TEXT NOT NULL,
    dim INTEGER NOT NULL DEFAULT 0,
    text_hash TEXT NOT NULL DEFAULT '',
    vector BLOB NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready',
    persona_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (entry_id, information_revision, provider_id, space_fingerprint, recipe_version)
);
CREATE INDEX IF NOT EXISTS idx_meme_vectors_space
    ON meme_vectors (provider_id, space_fingerprint, status);
"""


def _migrate_meme_vectors(conn: sqlite3.Connection) -> None:
    """建表情包向量表与索引（可重复调用，只建表不写数据）。"""

    _run_ddl(conn, _MEME_VECTORS_DDL)


def _migrate_memes(conn: sqlite3.Connection) -> None:
    """建表情包那六张表与各自的索引（可重复调用）。

    空库、没有这些表的旧库、已经迁移过的库都能跑，既有数据一行不动；失败整体回滚
    （旧库保持可用）后把异常抛出去，不静默降级。**只建表，不往里写任何数据。**
    """

    _run_ddl(conn, _MEMES_DDL)


def _migrate_meme_collect(conn: sqlite3.Connection) -> None:
    """建候选池与评审记录两张表（可重复调用，只建表不写数据）。"""

    _run_ddl(conn, _MEME_COLLECT_DDL)


def _meme_vector_blob(vector: Any) -> bytes | None:
    """向量落库前的字节化：``bytes`` 原样、浮点序列用 :func:`pack_vector`，其余 ``None``。

    两种输入都要认（与 ``MemeStore.load_vectors`` 的读侧口径对称）：引擎那边可能
    已经拿到打包好的字节，也可能手里就是浮点序列。
    """

    if isinstance(vector, (bytes, bytearray, memoryview)):
        return bytes(vector) or None
    try:
        return pack_vector(vector) or None
    except (TypeError, ValueError):
        return None


def list_meme_vectors_for_entries(
    conn: sqlite3.Connection,
    entry_ids: Iterable[str],
    *,
    provider_id: str,
    space_fingerprint: str,
    recipe_version: str = "",
    status: Any = "ready",
) -> list[dict[str, Any]]:
    """按收藏编号取某个**向量空间**里的向量行（``vector`` 保持原始 BLOB）。

    ``provider_id`` 与 ``space_fingerprint`` 必须给；``recipe_version`` 给空串时
    **不过滤配方**（调用方明确要"这个空间里所有配方"时才这么用）。``entry_ids``
    超过 400 个自动分块（sqlite 变量上限），**不重排**（排序是调用方的事）。
    """

    provider = _topic_vector_text(provider_id)
    fingerprint = _topic_vector_text(space_fingerprint)
    if not provider or not fingerprint:
        return []
    recipe = _topic_vector_text(recipe_version)
    wanted = _topic_vector_text(status)
    found: list[dict[str, Any]] = []
    for ids in _id_chunks(entry_ids):
        sql = (
            "SELECT * FROM meme_vectors WHERE provider_id = ? AND space_fingerprint = ?"
        )
        args: list[Any] = [provider, fingerprint]
        if recipe:
            sql += " AND recipe_version = ?"
            args.append(recipe)
        if wanted:
            sql += " AND status = ?"
            args.append(wanted)
        sql += " AND entry_id IN (" + ",".join("?" for _ in ids) + ")"
        args.extend(ids)
        found.extend(dict(row) for row in conn.execute(sql, tuple(args)))
    return found


def upsert_meme_vector(
    conn: sqlite3.Connection,
    *,
    entry_id: Any,
    information_revision: Any = 1,
    provider_id: Any,
    space_fingerprint: Any,
    recipe_version: Any,
    vector: Any,
    dim: Any = 0,
    text_hash: Any = "",
    status: Any = "ready",
    persona_id: Any = "",
    now: Any = 0.0,
) -> bool:
    """写一条表情包向量（同键覆盖），返回是否写入。

    认不出（返回 ``False``、一行不动、不抛）：编号/服务商/空间指纹/配方有一个为空，
    或者 ``vector`` 是空的——没有身份或没有向量的行写进去只会变成垃圾。
    """

    entry = _topic_vector_text(entry_id)
    provider = _topic_vector_text(provider_id)
    fingerprint = _topic_vector_text(space_fingerprint)
    recipe = _topic_vector_text(recipe_version)
    if not entry or not provider or not fingerprint or not recipe:
        return False
    payload = _meme_vector_blob(vector)
    if payload is None:
        return False
    stamp = _now_or(now, 0.0)
    conn.execute(
        "INSERT INTO meme_vectors (entry_id, information_revision, provider_id,"
        " space_fingerprint, recipe_version, dim, text_hash, vector, status, persona_id,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (entry_id, information_revision, provider_id, space_fingerprint,"
        " recipe_version) DO UPDATE SET dim = excluded.dim, text_hash = excluded.text_hash,"
        " vector = excluded.vector, status = excluded.status,"
        " persona_id = excluded.persona_id, updated_at = excluded.updated_at",
        (
            entry,
            _meme_int(_int_or(information_revision, 1), 1),
            provider,
            fingerprint,
            recipe,
            _meme_int(dim, 0),
            _topic_vector_text(text_hash),
            payload,
            _topic_vector_text(status) or "ready",
            _topic_vector_text(persona_id),
            stamp,
            stamp,
        ),
    )
    conn.commit()
    return True


def delete_meme_vectors_for_entries(
    conn: sqlite3.Connection,
    entry_ids: Iterable[str],
    *,
    provider_id: Any = "",
    space_fingerprint: Any = "",
    recipe_version: Any = "",
) -> int:
    """删掉这些收藏的向量行，返回删了几条。

    空间三列给得越全删得越窄；一个都不给 = 这个收藏在**所有**空间里的向量都删
    （"这条收藏没了"时才该这么用）。``entry_ids`` 为空返回 0。
    """

    ids = [text for text in (_topic_vector_text(item) for item in entry_ids) if text]
    if not ids:
        return 0
    removed = 0
    for chunk in _id_chunks(ids):
        sql = "DELETE FROM meme_vectors WHERE entry_id IN (" + ",".join("?" for _ in chunk) + ")"
        args: list[Any] = list(chunk)
        for column, value in (
            ("provider_id", provider_id),
            ("space_fingerprint", space_fingerprint),
            ("recipe_version", recipe_version),
        ):
            text = _topic_vector_text(value)
            if text:
                sql += f" AND {column} = ?"
                args.append(text)
        removed += int(conn.execute(sql, tuple(args)).rowcount or 0)
    conn.commit()
    return removed


def count_meme_vectors(
    conn: sqlite3.Connection,
    *,
    provider_id: Any = "",
    space_fingerprint: Any = "",
    status: Any = "",
) -> int:
    """数一数表情包向量行（三个条件都可选：不给就全库数）。"""

    sql = "SELECT COUNT(*) FROM meme_vectors WHERE 1 = 1"
    args: list[Any] = []
    for column, value in (
        ("provider_id", provider_id),
        ("space_fingerprint", space_fingerprint),
        ("status", status),
    ):
        text = _topic_vector_text(value)
        if text:
            sql += f" AND {column} = ?"
            args.append(text)
    row = conn.execute(sql, tuple(args)).fetchone()
    return int(row[0] or 0) if row else 0


def meme_entries_missing_vectors(
    conn: sqlite3.Connection,
    *,
    provider_id: Any,
    space_fingerprint: Any,
    recipe_version: Any,
    limit: Any = 200,
    now: Any = 0.0,
) -> list[dict[str, Any]]:
    """哪些**可用**收藏在这个空间里还没有 ready 向量（后台补索引用）。

    只挑 ``status='enabled'`` 的收藏：停用/软删的不该占索引额度。返回行带
    ``entry_id`` / ``information_revision`` / ``media_id``，按最近更新排。
    """

    provider = _topic_vector_text(provider_id)
    fingerprint = _topic_vector_text(space_fingerprint)
    recipe = _topic_vector_text(recipe_version)
    if not provider or not fingerprint or not recipe:
        return []
    wanted = max(1, min(2000, _meme_int(limit, 200)))
    rows = conn.execute(
        # ⚠️ 收藏表里那一列叫 ``revision``（内容/语义改了几次），不是谈资那边的
        # ``information_revision``；向量行沿用 ``information_revision`` 这个名字，
        # 所以这里显式对齐两侧。
        "SELECT e.entry_id, e.revision AS information_revision, e.media_id, e.updated_at"
        " FROM meme_entries e"
        " WHERE e.status = 'enabled' AND NOT EXISTS ("
        "   SELECT 1 FROM meme_vectors v WHERE v.entry_id = e.entry_id"
        "   AND v.information_revision = e.revision"
        "   AND v.provider_id = ? AND v.space_fingerprint = ? AND v.recipe_version = ?"
        "   AND v.status = 'ready')"
        " ORDER BY e.updated_at DESC LIMIT ?",
        (provider, fingerprint, recipe, wanted),
    ).fetchall()
    return [dict(row) for row in rows]


def update_meme_variant_relation(
    conn: sqlite3.Connection,
    entry_a: Any,
    entry_b: Any,
    *,
    relation: Any,
    similarity: Any = None,
    diff_note: Any = None,
    now: Any = 0.0,
) -> dict[str, Any] | None:
    """改一条**已存在**的变体关系（例如把 ``suspected`` 升级成 ``confirmed``）。

    为什么需要它：``add_meme_variant`` 对已存在的行**只回不改**（那是它的幂等语义），
    所以"人工确认"这条路以前升不了级。这里只改 ``relation`` / ``similarity`` /
    ``diff_note`` / ``updated_at``，**不动** 两条 ``entry`` 与关系的主键；认不出来
    （关系行不存在 / 编号为空）回 ``None``。
    """

    first = _meme_text(entry_a)
    second = _meme_text(entry_b)
    wanted = _meme_text(relation)
    if not first or not second or not wanted:
        return None
    pair = (first, second) if first <= second else (second, first)
    existing = conn.execute(
        "SELECT * FROM meme_variants WHERE entry_a = ? AND entry_b = ?", pair
    ).fetchone()
    if existing is None:
        return None
    fields: dict[str, Any] = {"relation": wanted, "updated_at": _now_or(now, 0.0)}
    if similarity is not None:
        fields["similarity"] = _now_or(similarity, 0.0)
    if diff_note is not None:
        fields["diff_note"] = _meme_text(diff_note)
    assignments = ", ".join(f"{key} = ?" for key in fields)
    conn.execute(
        f"UPDATE meme_variants SET {assignments} WHERE entry_a = ? AND entry_b = ?",
        (*fields.values(), *pair),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM meme_variants WHERE entry_a = ? AND entry_b = ?", pair
    ).fetchone()
    return dict(row) if row is not None else None


def format_meme_id(number: int) -> str:
    """把序号格式化成收藏 ID（``42 -> 'meme_000042'``）。"""

    try:
        value = int(number)
    except (TypeError, ValueError):
        value = 0
    return f"{MEME_ID_PREFIX}{max(0, value):0{MEME_ID_DIGITS}d}"


def _meme_id_sequence(entry_id: Any) -> int:
    """从收藏 ID 里取回序号（认不出的返回 0）。"""

    text = _meme_text(entry_id)
    if not text.startswith(MEME_ID_PREFIX):
        return 0
    return _meme_int(text[len(MEME_ID_PREFIX):], 0)


def _meme_entry_row(conn: sqlite3.Connection, entry_id: str) -> dict[str, Any] | None:
    """按 ID 取一行收藏（没有返回 ``None``）。**不做任何权限或状态过滤。**"""

    target = _meme_text(entry_id)
    if not target:
        return None
    row = conn.execute(
        "SELECT * FROM meme_entries WHERE entry_id = ?", (target,)
    ).fetchone()
    return dict(row) if row is not None else None


def insert_meme_asset(
    conn: sqlite3.Connection,
    *,
    media_id: Any,
    mime: Any = "",
    size_bytes: Any = 0,
    content_hash: Any = "",
    width: Any = 0,
    height: Any = 0,
    frame_count: Any = 0,
    is_animated: Any = False,
    tags: Any = "",
    now: Any = 0.0,
) -> dict[str, Any] | None:
    """登记一份资产（按内容身份 ``media_id`` 去重）。

    已存在时**只补空字段**、不动 ``created_at``：哈希与大小是内容的属性，不该因为
    又见了一次就变；``mime`` / 尺寸 / 帧数第一次没测出来、第二次测出来了就补上。
    返回该资产的行；``media_id`` 为空或不是合法内容身份时返回 ``None``（一行不写）。
    """

    key = _meme_text(media_id)
    if not key:
        return None
    stamp = _now_or(now)
    digest = _meme_text(content_hash) or key
    conn.execute(
        "INSERT OR IGNORE INTO meme_assets"
        " (media_id, mime, size_bytes, content_hash, width, height, frame_count,"
        "  is_animated, tags, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            key,
            _meme_text(mime),
            _meme_int(size_bytes, 0),
            digest,
            _meme_int(width, 0),
            _meme_int(height, 0),
            _meme_int(frame_count, 0),
            1 if is_animated else 0,
            _meme_text(tags),
            stamp,
            stamp,
        ),
    )
    conn.execute(
        "UPDATE meme_assets SET"
        " mime = CASE WHEN mime = '' THEN ? ELSE mime END,"
        " size_bytes = CASE WHEN size_bytes = 0 THEN ? ELSE size_bytes END,"
        " width = CASE WHEN width = 0 THEN ? ELSE width END,"
        " height = CASE WHEN height = 0 THEN ? ELSE height END,"
        " frame_count = CASE WHEN frame_count = 0 THEN ? ELSE frame_count END,"
        " is_animated = CASE WHEN ? = 1 THEN 1 ELSE is_animated END,"
        " tags = CASE WHEN tags = '' THEN ? ELSE tags END,"
        " updated_at = ?"
        " WHERE media_id = ?",
        (
            _meme_text(mime),
            _meme_int(size_bytes, 0),
            _meme_int(width, 0),
            _meme_int(height, 0),
            _meme_int(frame_count, 0),
            1 if is_animated else 0,
            _meme_text(tags),
            stamp,
            key,
        ),
    )
    conn.commit()
    return get_meme_asset(conn, key)


def get_meme_asset(
    conn: sqlite3.Connection, media_id: Any
) -> dict[str, Any] | None:
    """按 ``media_id`` 取一份资产的元数据（没有返回 ``None``）。"""

    key = _meme_text(media_id)
    if not key:
        return None
    row = conn.execute(
        "SELECT * FROM meme_assets WHERE media_id = ?", (key,)
    ).fetchone()
    return dict(row) if row is not None else None


def list_meme_assets(
    conn: sqlite3.Connection,
    *,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """列资产元数据（新的在前）。``limit`` 上限 5000（``<= 0`` 按 500 算）。"""

    rows_wanted = _meme_int(limit, 500)
    if rows_wanted <= 0:
        rows_wanted = 500
    rows_wanted = min(rows_wanted, 5000)
    skip = max(_meme_int(offset, 0), 0)
    rows = conn.execute(
        "SELECT * FROM meme_assets ORDER BY created_at DESC, media_id"
        " LIMIT ? OFFSET ?",
        (rows_wanted, skip),
    ).fetchall()
    return [dict(row) for row in rows]


def cleanup_meme_assets(
    conn: sqlite3.Connection, extra_keep: Iterable[str] = ()
) -> int:
    """删掉不再被任何收藏引用的资产元数据行（在**删除收藏之后**清理）。

    只认**真没被引用**的：还有条目（含被禁用的、已软删的）指向它就留着——
    软删的收藏还能恢复，它的资产就不能先没了。``extra_keep`` 是"另外还要保住的
    ``media_id``"（例如刚上传还没建条目的那份），可以留空。
    返回删掉的行数。**不动文件**：底层图片由资产库自己决定去留。
    """

    keep = [key for key in (_meme_text(item) for item in extra_keep) if key]
    sql = (
        "DELETE FROM meme_assets WHERE media_id NOT IN"
        " (SELECT DISTINCT media_id FROM meme_entries WHERE media_id <> '')"
    )
    args: tuple[Any, ...] = ()
    if keep:
        placeholders = ",".join("?" for _ in keep)
        sql += f" AND media_id NOT IN ({placeholders})"
        args = tuple(keep)
    cursor = conn.execute(sql, args)
    conn.commit()
    return int(cursor.rowcount or 0)


def _next_meme_entry_id(conn: sqlite3.Connection) -> str:
    """下一个收藏 ID（``meme_000042``）。

    取的是**已用过的最大序号 + 1**，所以软删掉的条目不会被重新分配 ID：
    ``meme_007`` 删了以后下一个是 ``meme_008``，不会有人拿到别人用过的 ID。
    """

    rows = conn.execute("SELECT entry_id FROM meme_entries").fetchall()
    used = max((_meme_id_sequence(row["entry_id"]) for row in rows), default=0)
    return format_meme_id(used + 1)


def create_meme_entry(
    conn: sqlite3.Connection,
    *,
    media_id: Any,
    name: Any = "",
    scope_id: Any = "",
    persona_id: Any = "",
    meaning: Any = "",
    use_when: Any = "",
    avoid_when: Any = "",
    personal_note: Any = "",
    preference: Any = 0.0,
    status: Any = MEME_ENTRY_STATUS_ENABLED,
    pinned: Any = False,
    entry_id: Any = "",
    now: Any = 0.0,
) -> dict[str, Any]:
    """建一条收藏，返回它的行。

    ``entry_id`` 留空时自动分配 ``meme_XXXXXX``。**同一个 ``media_id`` 已经有没删的
    收藏时直接返回那一条**（不新建、不改它）——这就是"相同字节 → 同一个 media_id、
    不重复建条目"的落点；调用方拿 ``created`` 区分是新建还是撞上了已有的。
    """

    key = _meme_text(media_id)
    existing = find_meme_entry_by_media(conn, key) if key else None
    if existing is not None:
        existing["created"] = False
        return existing
    stamp = _now_or(now)
    wanted = _meme_text(entry_id) or _next_meme_entry_id(conn)
    row_status = _meme_text(status) or MEME_ENTRY_STATUS_ENABLED
    conn.execute(
        "INSERT INTO meme_entries"
        " (entry_id, media_id, scope_id, persona_id, name, meaning, use_when,"
        "  avoid_when, personal_note, preference, revision, status, pinned,"
        "  created_at, updated_at, deleted_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, 0)",
        (
            wanted,
            key,
            _meme_text(scope_id),
            _meme_text(persona_id),
            _meme_text(name),
            _meme_text(meaning),
            _meme_text(use_when),
            _meme_text(avoid_when),
            _meme_text(personal_note),
            _meme_float(preference, 0.0),
            row_status,
            1 if pinned else 0,
            stamp,
            stamp,
        ),
    )
    conn.commit()
    row = _meme_entry_row(conn, wanted)
    assert row is not None  # 刚插进去的行必然在
    row["created"] = True
    return row


def find_meme_entry_by_media(
    conn: sqlite3.Connection, media_id: Any
) -> dict[str, Any] | None:
    """按内容身份找**没被删**的那条收藏（没有返回 ``None``）。

    一个 ``media_id`` 至多一条（``idx_meme_entries_media`` 那条部分唯一索引钉住的）。
    """

    key = _meme_text(media_id)
    if not key:
        return None
    row = conn.execute(
        "SELECT * FROM meme_entries WHERE media_id = ? AND status != ?"
        " ORDER BY created_at LIMIT 1",
        (key, MEME_ENTRY_STATUS_DELETED),
    ).fetchone()
    return dict(row) if row is not None else None


def assign_meme_id(conn: sqlite3.Connection) -> str:
    """只取号不建行（页面"新建收藏"先拿 ID 再去传图时用）。"""

    return _next_meme_entry_id(conn)


COLLECT_STATUS_PENDING = "pending"


COLLECT_STATUS_COLLECTED = "collected"


COLLECT_STATUS_PASSED = "passed"


COLLECT_STATUS_EXPIRED = "expired"


COLLECT_STATUSES = (
    COLLECT_STATUS_PENDING,
    COLLECT_STATUS_COLLECTED,
    COLLECT_STATUS_PASSED,
    COLLECT_STATUS_EXPIRED,
)


def _collect_candidate_row(
    conn: sqlite3.Connection, candidate_id: Any
) -> dict[str, Any] | None:
    """按候选编号取一行（没有返回 ``None``）。"""

    row = conn.execute(
        "SELECT * FROM meme_collect_candidates WHERE candidate_id = ?",
        (_meme_text(candidate_id),),
    ).fetchone()
    return dict(row) if row is not None else None


def add_meme_collect_candidate(
    conn: sqlite3.Connection,
    *,
    media_id: Any,
    session_id: Any = "",
    caption: Any = "",
    source: Any = "chat",
    seen_at: Any = 0.0,
) -> bool:
    """把一张"她看到过的图"放进候选池；同一 ``media_id`` 已在池里就不重复入池。

    返回 ``True`` 表示这次真入池了。``caption`` 只留前 120 字（评审时每行最多用 20 字，
    原文留着是给"以后想复核"用，不进提示词）。

    唯一性口径（用户 2026-10-24）：``pending`` / ``passed`` / ``collected`` 都挡住重复插入
    （``pending`` 另有部分唯一索引兜底）；``passed`` 想再给一次机会走
    :func:`revive_meme_collect_candidate` 原地重置，不新插一行；``expired`` 不挡。
    """

    key = _meme_text(media_id)
    if not key:
        return False
    cursor = conn.execute(
        "INSERT INTO meme_collect_candidates"
        " (candidate_id, session_id, media_id, caption, source, status, seen_at,"
        "  reviewed_at, sheet_id, ref_index, entry_id)"
        " SELECT ?, ?, ?, ?, ?, ?, ?, 0, '', 0, ''"
        " WHERE NOT EXISTS (SELECT 1 FROM meme_collect_candidates"
        "  WHERE media_id = ? AND status IN (?, ?, ?))",
        (
            "mc_" + uuid.uuid4().hex[:16],
            _meme_text(session_id),
            key,
            _meme_text(caption)[:120],
            _meme_text(source) or "chat",
            COLLECT_STATUS_PENDING,
            _now_or(seen_at),
            key,
            COLLECT_STATUS_PENDING,
            COLLECT_STATUS_COLLECTED,
            COLLECT_STATUS_PASSED,
        ),
    )
    conn.commit()
    return int(cursor.rowcount or 0) > 0


def revive_meme_collect_candidate(
    conn: sqlite3.Connection,
    *,
    media_id: Any,
    now: Any = 0.0,
    ttl_seconds: float = 0.0,
    session_id: Any = "",
    caption: Any = "",
    source: Any = "chat",
) -> bool:
    """把"评审过但没过期"的 ``passed`` 候选重新放回池子（用户 2026-10-24 补）。

    只在 ``reviewed_at`` **早于** ``now - ttl_seconds`` 时重置——没到 TTL 就维持
    passed，不反复骚扰。``collected`` / ``expired`` / ``pending`` 一律不动：前者已经
    收藏（``meme_entries`` 唯一索引兜底），后两者不需要重置。

    重置会清掉 ``sheet_id`` / ``ref_index`` / ``reviewed_at``，把 ``seen_at`` 记成
    "这一次重新看到的时间"——TTL 靠 ``seen_at`` 自然节流，所以不会"每 7 天无限重弹"
    （每张图每过一个 TTL 最多再获得一次机会）。返回 ``True`` 表示这次真的复活了。
    """

    key = _meme_text(media_id)
    if not key:
        return False
    stamp = _now_or(now)
    cutoff = float(stamp) - max(0.0, float(ttl_seconds or 0.0))
    cursor = conn.execute(
        "UPDATE meme_collect_candidates"
        " SET status = ?, seen_at = ?, reviewed_at = 0, sheet_id = '', ref_index = 0,"
        "     session_id = CASE WHEN ? != '' THEN ? ELSE session_id END,"
        "     caption = CASE WHEN ? != '' THEN ? ELSE caption END,"
        "     source = ?, entry_id = ''"
        " WHERE media_id = ? AND status = ?"
        "   AND reviewed_at > 0 AND reviewed_at <= ?",
        (
            COLLECT_STATUS_PENDING,
            stamp,
            _meme_text(session_id),
            _meme_text(session_id),
            _meme_text(caption)[:120],
            _meme_text(caption)[:120],
            _meme_text(source) or "chat",
            key,
            COLLECT_STATUS_PASSED,
            cutoff,
        ),
    )
    conn.commit()
    return int(cursor.rowcount or 0) > 0


def fill_meme_collect_captions(
    conn: sqlite3.Connection,
    *,
    captions: Mapping[str, Any],
    session_id: Any = "",
) -> int:
    """给还在池里的候选补上画面描述，返回补了几行。

    为什么要这一步：入池发生在消息**刚到时**（``on_any_message``），那时后台转述
    还没出来，候选落库的 ``caption`` 只能是空的；等到评审时（可能十几小时后）转述
    早就在聊天留档里了，用当时的描述把空白补上，清单里才不会整屏"没看清"。
    只补 ``status = 'pending' AND caption = ''`` 的行，已有描述绝不覆盖。
    """

    if not captions:
        return 0
    scope = _meme_text(session_id)
    rows = [
        (_meme_text(caption)[:120], _meme_text(media_id))
        for media_id, caption in captions.items()
        if _meme_text(media_id) and _meme_text(caption)
    ]
    if not rows:
        return 0
    if scope:
        sql = (
            "UPDATE meme_collect_candidates SET caption = ?"
            " WHERE media_id = ? AND status = ? AND caption = ''"
            "   AND session_id = ?"
        )
        payload = [(*row, COLLECT_STATUS_PENDING, scope) for row in rows]
    else:
        sql = (
            "UPDATE meme_collect_candidates SET caption = ?"
            " WHERE media_id = ? AND status = ? AND caption = ''"
        )
        payload = [(*row, COLLECT_STATUS_PENDING) for row in rows]
    filled = 0
    for params in payload:
        cursor = conn.execute(sql, params)
        filled += int(cursor.rowcount or 0)
    conn.commit()
    return filled


def list_meme_collect_candidates(
    conn: sqlite3.Connection,
    *,
    session_id: Any = "",
    status: Any = "",
    sheet_id: Any = None,
    unassigned: bool = False,
    limit: int = 0,
) -> list[dict[str, Any]]:
    """列候选（按 ``seen_at`` 从旧到新）。``unassigned=True`` 只要还没分到拼图格子的。"""

    clauses: list[str] = []
    params: list[Any] = []
    if _meme_text(session_id):
        clauses.append("session_id = ?")
        params.append(_meme_text(session_id))
    if _meme_text(status):
        clauses.append("status = ?")
        params.append(_meme_text(status))
    if sheet_id is not None:
        clauses.append("sheet_id = ?")
        params.append(_meme_text(sheet_id))
    if unassigned:
        clauses.append("ref_index = 0")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        "SELECT * FROM meme_collect_candidates"
        + where
        + " ORDER BY seen_at ASC, candidate_id ASC"
    )
    if int(limit or 0) > 0:
        sql += f" LIMIT {int(limit)}"
    return [dict(row) for row in conn.execute(sql, tuple(params)).fetchall()]


def count_meme_collect_candidates(
    conn: sqlite3.Connection, *, session_id: Any = "", status: Any = ""
) -> int:
    """数候选（``session_id`` / ``status`` 不给就不筛）。"""

    clauses: list[str] = []
    params: list[Any] = []
    if _meme_text(session_id):
        clauses.append("session_id = ?")
        params.append(_meme_text(session_id))
    if _meme_text(status):
        clauses.append("status = ?")
        params.append(_meme_text(status))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM meme_collect_candidates" + where, tuple(params)
    ).fetchone()
    return int(row["n"] if row is not None else 0)


def assign_meme_collect_refs(
    conn: sqlite3.Connection,
    *,
    candidate_ids: Iterable[Any],
    sheet_id: Any,
    start_index: int = 1,
) -> list[dict[str, Any]]:
    """给这一批评审的候选分配"候选N"与拼图 ``sheet_id``（一次事务，返回更新后的行）。

    编号**在这里定**：拼图与文本清单都读 ``ref_index``，两边永远不会错位。
    """

    keys = [_meme_text(item) for item in candidate_ids if _meme_text(item)]
    if not keys:
        return []
    sheet = _meme_text(sheet_id)
    rows: list[dict[str, Any]] = []
    try:
        for offset, key in enumerate(keys):
            index = int(start_index) + offset
            conn.execute(
                "UPDATE meme_collect_candidates SET sheet_id = ?, ref_index = ?"
                " WHERE candidate_id = ? AND status = ?",
                (sheet, index, key, COLLECT_STATUS_PENDING),
            )
            row = _collect_candidate_row(conn, key)
            if row is not None:
                rows.append(row)
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise
    rows.sort(key=lambda item: int(item.get("ref_index") or 0))
    return rows


def release_meme_collect_refs(
    conn: sqlite3.Connection, *, candidate_ids: Iterable[Any]
) -> int:
    """评审没跑完时把编号退回（下次重新编号，不留下半张拼图的格子）。"""

    keys = [_meme_text(item) for item in candidate_ids if _meme_text(item)]
    if not keys:
        return 0
    marks = ",".join("?" for _ in keys)
    cursor = conn.execute(
        "UPDATE meme_collect_candidates SET sheet_id = '', ref_index = 0"
        f" WHERE candidate_id IN ({marks}) AND status = ?",
        (*keys, COLLECT_STATUS_PENDING),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def finish_meme_collect_candidates(
    conn: sqlite3.Connection,
    *,
    candidate_ids: Iterable[Any],
    status: Any,
    entry_ids: Mapping[Any, Any] | None = None,
    now: Any = 0.0,
) -> int:
    """评审收尾：把这一批候选一次性置 ``collected`` / ``passed``（不回到 pending）。"""

    state = _meme_text(status)
    if state not in (COLLECT_STATUS_COLLECTED, COLLECT_STATUS_PASSED):
        raise ValueError(f"unknown collect status: {status!r}")
    keys = [_meme_text(item) for item in candidate_ids if _meme_text(item)]
    if not keys:
        return 0
    stamp = _now_or(now)
    written = 0
    mapping = entry_ids or {}
    try:
        for key in keys:
            entry_id = _meme_text(mapping.get(key, ""))
            conn.execute(
                "UPDATE meme_collect_candidates"
                " SET status = ?, reviewed_at = ?, entry_id = ?"
                " WHERE candidate_id = ? AND status = ?",
                (state, stamp, entry_id, key, COLLECT_STATUS_PENDING),
            )
            written += 1
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise
    return written


def expire_meme_collect_candidates(
    conn: sqlite3.Connection, *, seen_before: Any, now: Any = 0.0
) -> int:
    """清掉躺太久的候选（``seen_at < seen_before`` 的 pending 置 expired）。"""

    cursor = conn.execute(
        "UPDATE meme_collect_candidates SET status = ?, reviewed_at = ?"
        " WHERE status = ? AND seen_at > 0 AND seen_at < ?",
        (
            COLLECT_STATUS_EXPIRED,
            _now_or(now),
            COLLECT_STATUS_PENDING,
            _now_or(seen_before),
        ),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def add_meme_collect_review(
    conn: sqlite3.Connection,
    *,
    session_id: Any = "",
    sheets: int = 0,
    offered: int = 0,
    picked: int = 0,
    status: Any = "done",
    note: Any = "",
    now: Any = 0.0,
) -> dict[str, Any]:
    """记一次评审（只追加；频率上限与去重窗口都数这里的行）。"""

    review_id = "mr_" + uuid.uuid4().hex[:16]
    conn.execute(
        "INSERT INTO meme_collect_reviews"
        " (review_id, session_id, sheets, offered, picked, status, note, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            review_id,
            _meme_text(session_id),
            max(0, int(sheets or 0)),
            max(0, int(offered or 0)),
            max(0, int(picked or 0)),
            _meme_text(status) or "done",
            _meme_text(note)[:200],
            _now_or(now),
        ),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM meme_collect_reviews WHERE review_id = ?", (review_id,)
    ).fetchone()
    return dict(row) if row is not None else {"review_id": review_id}


def count_meme_collect_reviews(
    conn: sqlite3.Connection, *, session_id: Any = "", since: Any = 0.0
) -> int:
    """数评审次数（``since`` 之后）。"""

    clauses = ["created_at >= ?"]
    params: list[Any] = [_now_or(since)]
    if _meme_text(session_id):
        clauses.append("session_id = ?")
        params.append(_meme_text(session_id))
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM meme_collect_reviews WHERE "
        + " AND ".join(clauses),
        tuple(params),
    ).fetchone()
    return int(row["n"] if row is not None else 0)


def last_meme_collect_review(
    conn: sqlite3.Connection, *, session_id: Any = ""
) -> dict[str, Any] | None:
    """最近一次评审（没评审过返回 ``None``）。"""

    clauses: list[str] = []
    params: list[Any] = []
    if _meme_text(session_id):
        clauses.append("session_id = ?")
        params.append(_meme_text(session_id))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    row = conn.execute(
        "SELECT * FROM meme_collect_reviews"
        + where
        + " ORDER BY created_at DESC, review_id DESC LIMIT 1",
        tuple(params),
    ).fetchone()
    return dict(row) if row is not None else None


def meme_collect_inventory(
    conn: sqlite3.Connection, *, since: Any = 0.0
) -> dict[str, Any]:
    """库存事实（只读）：收藏总数、从未发出去过的张数、最近发得最多的那一类。

    "类"用收藏的 ``name`` 当类目（她的命名本来就是"这类图叫什么"），没有发送记录时
    ``top_name`` 为空串——调用方只把有值的那半句念出来，不编。
    """

    total_row = conn.execute(
        "SELECT COUNT(*) AS n FROM meme_entries WHERE status = ?",
        (MEME_ENTRY_STATUS_ENABLED,),
    ).fetchone()
    never_row = conn.execute(
        "SELECT COUNT(*) AS n FROM meme_entries e WHERE e.status = ?"
        " AND NOT EXISTS (SELECT 1 FROM meme_usage u WHERE u.entry_id = e.entry_id"
        " AND u.kind IN (?, ?))",
        (MEME_ENTRY_STATUS_ENABLED, MEME_USAGE_SENT, MEME_USAGE_ACCEPTED),
    ).fetchone()
    top = conn.execute(
        "SELECT e.name AS name, COUNT(*) AS n FROM meme_usage u"
        " JOIN meme_entries e ON e.entry_id = u.entry_id"
        " WHERE u.kind IN (?, ?) AND u.created_at >= ? AND e.status = ?"
        " GROUP BY e.entry_id ORDER BY n DESC, e.name ASC LIMIT 1",
        (
            MEME_USAGE_SENT,
            MEME_USAGE_ACCEPTED,
            _now_or(since),
            MEME_ENTRY_STATUS_ENABLED,
        ),
    ).fetchone()
    return {
        "total": int(total_row["n"] if total_row is not None else 0),
        "never_sent": int(never_row["n"] if never_row is not None else 0),
        "top_name": str(top["name"] or "") if top is not None else "",
        "top_count": int(top["n"] or 0) if top is not None else 0,
    }


def get_meme_entry(
    conn: sqlite3.Connection, entry_id: Any
) -> dict[str, Any] | None:
    """按 ID 取一条收藏（**含**已软删的；调用方自己看 ``status``）。"""

    return _meme_entry_row(conn, _meme_text(entry_id))


def list_meme_entries(
    conn: sqlite3.Connection,
    *,
    scope_id: Any = None,
    status: Any = None,
    media_id: Any = None,
    include_deleted: bool = False,
    limit: int = 200,
    offset: int = 0,
    order: str = "collected",
    desc: bool = True,
) -> list[dict[str, Any]]:
    """列收藏（连资产元数据一起带出，页面上一条 SQL 就够，不用 N+1）。

    ``scope_id`` / ``status`` / ``media_id`` 不给（``None``）或给空串表示不过滤。
    ``include_deleted=False``（默认）时软删的条目不出现在列表里；要看它们得显式要。
    ``limit`` 上限 1000（``<= 0`` 按 200 算）。

    ``order``（用户 m21273 要的排序）：``collected``（收藏时间，默认）/
    ``used``（已用次数）/ ``updated``（最后改动）。``desc`` 默认 True——最新收藏、
    用得最多的在最前面。排序键之外一律按 ``entry_id`` 兜底，保证翻页稳定。
    """

    where: list[str] = []
    args: list[Any] = []
    scope = _meme_text(scope_id)
    if scope:
        where.append("e.scope_id = ?")
        args.append(scope)
    state = _meme_text(status)
    if state:
        where.append("e.status = ?")
        args.append(state)
    elif not include_deleted:
        where.append("e.status != ?")
        args.append(MEME_ENTRY_STATUS_DELETED)
    media = _meme_text(media_id)
    if media:
        where.append("e.media_id = ?")
        args.append(media)
    rows_wanted = _meme_int(limit, 200)
    if rows_wanted <= 0:
        rows_wanted = 200
    rows_wanted = min(rows_wanted, 1000)
    skip = max(_meme_int(offset, 0), 0)
    # 已用次数：一次子查询数好，别在页面里 N+1（用户 m21273 要"每张显示已用次数"）。
    # 只算"真发出去"的那几种 kind，``attempted`` 是"想发"、不该算使用。
    usage_join = (
        " LEFT JOIN ("
        "SELECT entry_id, COUNT(*) AS use_count FROM meme_usage"
        " WHERE kind IN ('sent', 'accepted', 'receipt') GROUP BY entry_id"
        ") u ON u.entry_id = e.entry_id"
    )
    sql = (
        "SELECT e.*, COALESCE(u.use_count, 0) AS use_count,"
        " a.mime AS asset_mime, a.size_bytes AS asset_size_bytes,"
        " a.width AS asset_width, a.height AS asset_height,"
        " a.frame_count AS asset_frame_count, a.is_animated AS asset_is_animated,"
        " a.tags AS asset_tags, a.content_hash AS asset_content_hash,"
        " CASE WHEN a.media_id IS NULL THEN 0 ELSE 1 END AS asset_known"
        " FROM meme_entries e LEFT JOIN meme_assets a ON a.media_id = e.media_id"
    ) + usage_join
    if where:
        sql += " WHERE " + " AND ".join(where)
    direction = "DESC" if desc else "ASC"
    sort_expr = {
        "used": "COALESCE(u.use_count, 0)",
        "updated": "e.updated_at",
        "collected": "e.created_at",
    }.get(str(order or "").strip().lower(), "e.created_at")
    sql += (
        f" ORDER BY {sort_expr} {direction}, e.created_at {direction}, e.entry_id DESC"
        " LIMIT ? OFFSET ?"
    )
    rows = conn.execute(sql, (*args, rows_wanted, skip)).fetchall()
    return [dict(row) for row in rows]


def count_meme_entries(
    conn: sqlite3.Connection, *, status: Any = None, include_deleted: bool = False
) -> int:
    """数收藏条数（``status`` 不给时按 ``include_deleted`` 决定算不算软删的）。"""

    where: list[str] = []
    args: list[Any] = []
    state = _meme_text(status)
    if state:
        where.append("status = ?")
        args.append(state)
    elif not include_deleted:
        where.append("status != ?")
        args.append(MEME_ENTRY_STATUS_DELETED)
    sql = "SELECT COUNT(*) AS n FROM meme_entries"
    if where:
        sql += " WHERE " + " AND ".join(where)
    row = conn.execute(sql, tuple(args)).fetchone()
    return int(row["n"] if row is not None else 0)


MEME_ENTRY_EDITABLE_COLUMNS = (
    "name",
    "scope_id",
    "persona_id",
    "meaning",
    "use_when",
    "avoid_when",
    "personal_note",
    "preference",
    "pinned",
)


def update_meme_entry(
    conn: sqlite3.Connection,
    entry_id: Any,
    *,
    expected_revision: Any = None,
    now: Any = 0.0,
    **fields: Any,
) -> dict[str, Any]:
    """改一条收藏的语义字段。

    * ``expected_revision`` 给了且与当前 ``revision`` 不等 → 不写、返回
      ``{"ok": False, "reason": "version_conflict", ...}``（页面并发编辑口径）。
    * 真的改了东西 → ``revision + 1``、``updated_at`` 更新。
    * 一个字段都没认出来 / 值没变 → ``revision`` **不动**（不制造假版本）。

    ``status`` / ``deleted_at`` 不在这里改：禁用走 :func:`set_meme_entry_status`，
    删除走 :func:`delete_meme_entry`。
    """

    target = _meme_text(entry_id)
    row = _meme_entry_row(conn, target)
    if row is None:
        return {"ok": False, "reason": "not_found", "entry_id": target}
    wanted_revision = _meme_int(expected_revision, 0) if expected_revision else 0
    if wanted_revision and wanted_revision != _meme_int(row.get("revision"), 1):
        return {
            "ok": False,
            "reason": "version_conflict",
            "entry_id": target,
            "revision": _meme_int(row.get("revision"), 1),
        }
    assignments: list[str] = []
    args: list[Any] = []
    for name in MEME_ENTRY_EDITABLE_COLUMNS:
        if name not in fields:
            continue
        value = fields[name]
        if name == "preference":
            value = _meme_float(value, 0.0)
        elif name == "pinned":
            value = 1 if value else 0
        else:
            value = _meme_text(value)
        current = row.get(name)
        if isinstance(current, float) or isinstance(value, float):
            same = _meme_float(current, 0.0) == _meme_float(value, 0.0)
        else:
            same = current == value
        if same:
            continue
        assignments.append(f"{name} = ?")
        args.append(value)
    if not assignments:
        row.pop("created", None)
        return {"ok": True, "entry": row, "changed": False, "revision": row["revision"]}
    next_revision = _meme_int(row.get("revision"), 1) + 1
    assignments.append("revision = ?")
    args.append(next_revision)
    assignments.append("updated_at = ?")
    args.append(_now_or(now))
    conn.execute(
        f"UPDATE meme_entries SET {', '.join(assignments)} WHERE entry_id = ?",
        (*args, target),
    )
    conn.commit()
    updated = _meme_entry_row(conn, target)
    assert updated is not None
    return {"ok": True, "entry": updated, "changed": True, "revision": next_revision}


def replace_meme_entry_media(
    conn: sqlite3.Connection,
    entry_id: Any,
    media_id: Any,
    *,
    now: Any = 0.0,
) -> dict[str, Any]:
    """给一条收藏换底层图片（改 ``media_id`` + ``revision + 1``）。

    单独一个函数而不是塞进 ``update_meme_entry`` 的通用字段里：换图是"这条收藏变成
    另一张图"，必须显式走这一步，页面上也才好单独给提示。
    """

    target = _meme_text(entry_id)
    key = _meme_text(media_id)
    row = _meme_entry_row(conn, target)
    if row is None or not key:
        return {"ok": False, "reason": "not_found", "entry_id": target}
    if _meme_text(row.get("media_id")) == key:
        row.pop("created", None)
        return {"ok": True, "entry": row, "changed": False, "revision": row["revision"]}
    owner = find_meme_entry_by_media(conn, key)
    if owner is not None and _meme_text(owner.get("entry_id")) != target:
        return {
            "ok": False,
            "reason": "media_in_use",
            "entry_id": target,
            "owner": _meme_text(owner.get("entry_id")),
        }
    next_revision = _meme_int(row.get("revision"), 1) + 1
    conn.execute(
        "UPDATE meme_entries SET media_id = ?, revision = ?, updated_at = ?"
        " WHERE entry_id = ?",
        (key, next_revision, _now_or(now), target),
    )
    conn.commit()
    updated = _meme_entry_row(conn, target)
    assert updated is not None
    return {"ok": True, "entry": updated, "changed": True, "revision": next_revision}


def set_meme_entry_status(
    conn: sqlite3.Connection,
    entry_id: Any,
    status: Any,
    *,
    now: Any = 0.0,
) -> dict[str, Any] | None:
    """改收藏的启用状态（``enabled`` / ``disabled`` / ``deleted``）。

    ``revision`` **跟着 +1**：状态也是这条收藏的一个版本（页面靠它挡并发编辑）。
    ``deleted`` 顺带写 ``deleted_at``；从 ``deleted`` 回到 ``enabled`` 时清掉它。
    """

    target = _meme_text(entry_id)
    wanted = _meme_text(status)
    if wanted not in (
        MEME_ENTRY_STATUS_ENABLED,
        MEME_ENTRY_STATUS_DISABLED,
        MEME_ENTRY_STATUS_DELETED,
    ):
        return None
    row = _meme_entry_row(conn, target)
    if row is None:
        return None
    stamp = _now_or(now)
    next_revision = _meme_int(row.get("revision"), 1) + 1
    deleted_at = stamp if wanted == MEME_ENTRY_STATUS_DELETED else 0.0
    conn.execute(
        "UPDATE meme_entries SET status = ?, revision = ?, deleted_at = ?,"
        " updated_at = ? WHERE entry_id = ?",
        (wanted, next_revision, deleted_at, stamp, target),
    )
    conn.commit()
    return _meme_entry_row(conn, target)


def delete_meme_entry(
    conn: sqlite3.Connection, entry_id: Any, *, now: Any = 0.0
) -> bool:
    """软删一条收藏（``status = 'deleted'``）：记录留着、底层文件不动。"""

    return set_meme_entry_status(
        conn, entry_id, MEME_ENTRY_STATUS_DELETED, now=now
    ) is not None


def purge_meme_entry(conn: sqlite3.Connection, entry_id: Any) -> bool:
    """**硬删**一条收藏（连带来源/变体/用法记录）。

    管理页里的"彻底删掉这条记录"用它——与软删分开：软删只是不让她用，
    硬删是"我连这条收藏都不想要了"。底层图片文件仍然由资产库自己决定去留。
    """

    target = _meme_text(entry_id)
    if not target:
        return False
    conn.execute("DELETE FROM meme_sources WHERE entry_id = ?", (target,))
    conn.execute("DELETE FROM meme_usage WHERE entry_id = ?", (target,))
    conn.execute(
        "DELETE FROM meme_variants WHERE entry_a = ? OR entry_b = ?", (target, target)
    )
    cursor = conn.execute("DELETE FROM meme_entries WHERE entry_id = ?", (target,))
    conn.commit()
    return bool(cursor.rowcount)


def add_meme_source(
    conn: sqlite3.Connection,
    *,
    entry_id: Any,
    session_id: Any = "",
    message_id: Any = "",
    sender_id: Any = "",
    origin: Any = "",
    origin_kind: Any = "",
    allowed_scopes: Any = MEME_SCOPE_ANY,
    occurred_at: Any = 0.0,
    now: Any = 0.0,
) -> int:
    """给一条收藏登记一个来源（同一来源重复登记只留一行）。

    返回来源行的 ``source_id``；``entry_id`` 为空时返回 0（不写）。
    **多来源不会放宽限制**：每个来源各自记 ``allowed_scopes``，真正判断走
    :func:`core.meme_settings.meme_scope_intersection`（全过才算过）。
    """

    target = _meme_text(entry_id)
    if not target:
        return 0
    session = _meme_text(session_id)
    message = _meme_text(message_id)
    origin_text = _meme_text(origin)
    scopes = _meme_text(allowed_scopes) or MEME_SCOPE_ANY
    existing = conn.execute(
        "SELECT source_id FROM meme_sources WHERE entry_id = ? AND session_id = ?"
        " AND message_id = ? AND origin = ?",
        (target, session, message, origin_text),
    ).fetchone()
    if existing is not None:
        return int(existing["source_id"])
    stamp = _now_or(now)
    cursor = conn.execute(
        "INSERT INTO meme_sources"
        " (entry_id, session_id, message_id, sender_id, origin, origin_kind,"
        "  allowed_scopes, occurred_at, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            target,
            session,
            message,
            _meme_text(sender_id),
            origin_text,
            _meme_text(origin_kind),
            scopes,
            _now_or(occurred_at),
            stamp,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def list_meme_sources(
    conn: sqlite3.Connection, entry_id: Any
) -> list[dict[str, Any]]:
    """一条收藏的全部来源（多来源不能放宽限制，所以判断时要全看一遍）。"""

    target = _meme_text(entry_id)
    if not target:
        return []
    rows = conn.execute(
        "SELECT * FROM meme_sources WHERE entry_id = ? ORDER BY source_id",
        (target,),
    ).fetchall()
    return [dict(row) for row in rows]


def meme_scope_set(conn: sqlite3.Connection, entry_id: Any) -> list[str]:
    """一条收藏各来源的 ``allowed_scopes``（给 ``meme_scope_intersection`` 用）。"""

    return [_meme_text(row.get("allowed_scopes")) or MEME_SCOPE_ANY
            for row in list_meme_sources(conn, entry_id)]


def add_meme_variant(
    conn: sqlite3.Connection,
    *,
    entry_a: Any,
    entry_b: Any,
    relation: Any = "suspected",
    similarity: Any = 0.0,
    diff_note: Any = "",
    now: Any = 0.0,
) -> dict[str, Any]:
    """登记一次"这两条是变体"（疑似或确认），**保留差异说明**。

    两条 ID 相同 / 有一条为空 → 返回 ``{"ok": False, "reason": ...}``，一行不写
    （"这张图是它自己的变体"没有意义）。顺序无关：``(a, b)`` 与 ``(b, a)`` 归一行。
    """

    left = _meme_text(entry_a)
    right = _meme_text(entry_b)
    if not left or not right:
        return {"ok": False, "reason": "missing_entry"}
    if left == right:
        return {"ok": False, "reason": "same_entry"}
    first, second = sorted((left, right))
    stamp = _now_or(now)
    existing = conn.execute(
        "SELECT * FROM meme_variants WHERE entry_a = ? AND entry_b = ?",
        (first, second),
    ).fetchone()
    if existing is not None:
        row = dict(existing)
        row["created"] = False
        return {"ok": True, "variant": row, "created": False}
    conn.execute(
        "INSERT INTO meme_variants"
        " (entry_a, entry_b, relation, similarity, diff_note, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            first,
            second,
            _meme_text(relation) or "suspected",
            _meme_float(similarity, 0.0),
            _meme_text(diff_note),
            stamp,
            stamp,
        ),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM meme_variants WHERE entry_a = ? AND entry_b = ?",
        (first, second),
    ).fetchone()
    result = dict(row) if row is not None else {}
    result["created"] = True
    return {"ok": True, "variant": result, "created": True}


def list_meme_variants(
    conn: sqlite3.Connection, entry_id: Any
) -> list[dict[str, Any]]:
    """一条收藏牵扯到的全部变体关系（两个方向都算）。"""

    target = _meme_text(entry_id)
    if not target:
        return []
    rows = conn.execute(
        "SELECT * FROM meme_variants WHERE entry_a = ? OR entry_b = ?"
        " ORDER BY variant_id",
        (target, target),
    ).fetchall()
    return [dict(row) for row in rows]


def remove_meme_variant(
    conn: sqlite3.Connection,
    entry_id: Any,
    other_id: Any,
    *,
    now: Any = 0.0,
) -> bool:
    """取消一次变体关系（**只在疑似误判时用**；确认过的变体关系不该被静默丢掉）。"""

    left = _meme_text(entry_id)
    right = _meme_text(other_id)
    if not left or not right or left == right:
        return False
    first, second = sorted((left, right))
    cursor = conn.execute(
        "DELETE FROM meme_variants WHERE entry_a = ? AND entry_b = ?",
        (first, second),
    )
    conn.commit()
    return bool(cursor.rowcount)


def add_meme_usage(
    conn: sqlite3.Connection,
    *,
    entry_id: Any,
    session_id: Any = "",
    message_id: Any = "",
    phase_id: Any = "",
    kind: Any = MEME_USAGE_ATTEMPTED,
    outcome: Any = "",
    reason: Any = "",
    detail: Any = None,
    now: Any = 0.0,
) -> int:
    """记一次用法/回执（想发、发出去了、平台回执、真正被接受）。

    返回 ``usage_id``；``entry_id`` 空则返回 0。``detail`` 是任意 JSON 化的补充信息。
    """

    target = _meme_text(entry_id)
    if not target:
        return 0
    payload = detail if isinstance(detail, dict) else {}
    cursor = conn.execute(
        "INSERT INTO meme_usage"
        " (entry_id, session_id, message_id, phase_id, kind, outcome, reason,"
        "  detail_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            target,
            _meme_text(session_id),
            _meme_text(message_id),
            _meme_text(phase_id),
            _meme_text(kind) or MEME_USAGE_ATTEMPTED,
            _meme_text(outcome),
            _meme_text(reason),
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            _now_or(now),
        ),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def list_meme_usage(
    conn: sqlite3.Connection,
    *,
    entry_id: Any = None,
    session_id: Any = None,
    kind: Any = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """列用法记录（新的在前）。三个过滤项不给就不过滤，``limit`` 上限 1000。"""

    where: list[str] = []
    args: list[Any] = []
    for column, value in (
        ("entry_id", entry_id),
        ("session_id", session_id),
        ("kind", kind),
    ):
        text = _meme_text(value)
        if text:
            where.append(f"{column} = ?")
            args.append(text)
    rows_wanted = _meme_int(limit, 200)
    if rows_wanted <= 0:
        rows_wanted = 200
    rows_wanted = min(rows_wanted, 1000)
    sql = "SELECT * FROM meme_usage"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY usage_id DESC LIMIT ?"
    rows = conn.execute(sql, (*args, rows_wanted)).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        try:
            item["detail"] = json.loads(item.get("detail_json") or "{}")
        except (TypeError, ValueError):
            item["detail"] = {}
        result.append(item)
    return result


def count_meme_usage(
    conn: sqlite3.Connection,
    *,
    entry_id: Any = None,
    session_id: Any = None,
    kind: Any = None,
    since: Any = None,
) -> int:
    """数用法记录；``since`` 给时间戳时只算之后的（"这一小时发了几张"用它）。"""

    where: list[str] = []
    args: list[Any] = []
    for column, value in (
        ("entry_id", entry_id),
        ("session_id", session_id),
        ("kind", kind),
    ):
        text = _meme_text(value)
        if text:
            where.append(f"{column} = ?")
            args.append(text)
    if since is not None:
        where.append("created_at >= ?")
        args.append(_now_or(since))
    sql = "SELECT COUNT(*) AS n FROM meme_usage"
    if where:
        sql += " WHERE " + " AND ".join(where)
    row = conn.execute(sql, tuple(args)).fetchone()
    return int(row["n"] if row is not None else 0)


def build_occurrence_id(session_id: Any, seq: Any, index: Any = 0) -> str:
    """拼一次"出现"的 ID：``"{session}#{seq}#{index}"``。

    ``seq`` 是留档行序号（同一条消息里同一个 seq 就是同一"次"），``index`` 是这次
    出现里第几张图。**别人重发同一张图 = 新的 seq = 新的 occurrence**，
    收藏实体那边仍按 ``media_id`` 去重。
    """

    session = _meme_text(session_id)
    return f"{session}#{_meme_int(seq, 0)}#{_meme_int(index, 0)}"


def parse_occurrence_id(occurrence_id: Any) -> dict[str, Any]:
    """把 ``occurrence_id`` 拆回 ``session`` / ``seq`` / ``index``（认不出给空值）。"""

    text = _meme_text(occurrence_id)
    parts = text.rsplit("#", 2)
    if len(parts) != 3:
        return {"session": "", "seq": 0, "index": 0}
    session, seq, index = parts
    return {"session": session, "seq": _meme_int(seq, 0), "index": _meme_int(index, 0)}


def claim_exposure(
    conn: sqlite3.Connection,
    *,
    occurrence_id: Any,
    phase_id: Any,
    session_id: Any = "",
    media_id: Any = None,
    now: Any = 0.0,
) -> dict[str, Any]:
    """认领"这一次出现"（**并发安全**，靠 ``(occurrence_id, phase_id)`` 主键）。

    语义（§3.3）：

    * ``delivered`` 封死：已经发出去过的那一次出现**不允许**再认领。
    * ``failed`` 可重试：请求失败 / 超时 / 被预算丢弃都不算展示，下一轮还能认领。
    * 已有活跃 ``claimed``（别的端正在补附）→ 不抢，返回 ``reserved``。
    * ``media_id`` 给了就核对：出现记录上钉的是另一份内容时不认领（``media_changed``），
      防止"同一次出现已经换成别的图了"还被补上旧图。

    返回 ``{"ok": bool, "state": str, "reason": str, "row": dict|None}``。
    """

    occurrence = _meme_text(occurrence_id)
    phase = _meme_text(phase_id)
    if not occurrence or not phase:
        return {"ok": False, "state": "", "reason": "bad_key", "row": None}
    stamp = _now_or(now)
    key = _meme_text(media_id)
    for _attempt in range(2):
        row = conn.execute(
            "SELECT * FROM image_exposures WHERE occurrence_id = ? AND phase_id = ?",
            (occurrence, phase),
        ).fetchone()
        if row is None:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO image_exposures"
                " (occurrence_id, session_id, media_id, phase_id, state, claimed_at,"
                "  updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    occurrence,
                    _meme_text(session_id),
                    key if key else None,
                    phase,
                    MEME_EXPOSURE_CLAIMED,
                    stamp,
                    stamp,
                ),
            )
            conn.commit()
            if cursor.rowcount:
                return {
                    "ok": True,
                    "state": MEME_EXPOSURE_CLAIMED,
                    "reason": "claimed",
                    "row": _exposure_row(conn, occurrence, phase),
                }
            continue  # 有人抢先插进去了，下面按已有行判断
        current = _meme_text(row["state"])
        stored_media = _meme_text(row["media_id"])
        if current == MEME_EXPOSURE_DELIVERED:
            return {
                "ok": False,
                "state": current,
                "reason": "already_delivered",
                "row": dict(row),
            }
        if current == MEME_EXPOSURE_CLAIMED:
            return {
                "ok": False,
                "state": current,
                "reason": "reserved",
                "row": dict(row),
            }
        if key and stored_media and stored_media != key:
            return {
                "ok": False,
                "state": current,
                "reason": "media_changed",
                "row": dict(row),
            }
        # pending / failed → 认领（重试）
        cursor = conn.execute(
            "UPDATE image_exposures SET state = ?, claimed_at = ?, updated_at = ?,"
            " session_id = CASE WHEN ? = '' THEN session_id ELSE ? END,"
            " media_id = CASE WHEN ? IS NULL THEN media_id ELSE ? END"
            " WHERE occurrence_id = ? AND phase_id = ? AND state = ?",
            (
                MEME_EXPOSURE_CLAIMED,
                stamp,
                stamp,
                _meme_text(session_id),
                _meme_text(session_id),
                key if key else None,
                key if key else None,
                occurrence,
                phase,
                current,
            ),
        )
        conn.commit()
        if cursor.rowcount:
            return {
                "ok": True,
                "state": MEME_EXPOSURE_CLAIMED,
                "reason": "claimed",
                "row": _exposure_row(conn, occurrence, phase),
            }
        # 状态在两次读之间又变了（别的端抢先）→ 再读一次按新状态判断
    row = conn.execute(
        "SELECT * FROM image_exposures WHERE occurrence_id = ? AND phase_id = ?",
        (occurrence, phase),
    ).fetchone()
    return {
        "ok": False,
        "state": _meme_text(row["state"]) if row is not None else "",
        "reason": "raced",
        "row": dict(row) if row is not None else None,
    }


def _exposure_row(
    conn: sqlite3.Connection, occurrence_id: str, phase_id: str
) -> dict[str, Any] | None:
    """取一行展示记录（认领成功后的回执用）。"""

    row = conn.execute(
        "SELECT * FROM image_exposures WHERE occurrence_id = ? AND phase_id = ?",
        (occurrence_id, phase_id),
    ).fetchone()
    return dict(row) if row is not None else None


def mark_exposure(
    conn: sqlite3.Connection,
    *,
    occurrence_id: Any,
    phase_id: Any,
    state: Any,
    now: Any = 0.0,
) -> bool:
    """把一次认领收尾成 ``delivered`` / ``failed``（别的取值不认，返回 ``False``）。

    ``delivered`` 之后这一行就**封死**了（:func:`claim_exposure` 不再认领）；
    ``failed`` 表示"这次不算展示"，下一轮可以重试。已经 ``delivered`` 的行不会
    被 ``failed`` 覆盖回去（发出去了就是发出去了）。
    """

    wanted = _meme_text(state)
    if wanted not in (MEME_EXPOSURE_DELIVERED, MEME_EXPOSURE_FAILED):
        return False
    occurrence = _meme_text(occurrence_id)
    phase = _meme_text(phase_id)
    if not occurrence or not phase:
        return False
    cursor = conn.execute(
        "UPDATE image_exposures SET state = ?, updated_at = ?"
        " WHERE occurrence_id = ? AND phase_id = ? AND state != ?",
        (wanted, _now_or(now), occurrence, phase, MEME_EXPOSURE_DELIVERED),
    )
    conn.commit()
    return bool(cursor.rowcount)


def release_exposure(
    conn: sqlite3.Connection,
    *,
    occurrence_id: Any,
    phase_id: Any,
    now: Any = 0.0,
) -> bool:
    """把认领退回 ``pending``（进程崩了留下的租约要能放掉）。

    ``delivered`` 的行不动（已经发出去了，不能因为崩过一次就允许重发）。
    """

    occurrence = _meme_text(occurrence_id)
    phase = _meme_text(phase_id)
    if not occurrence or not phase:
        return False
    cursor = conn.execute(
        "UPDATE image_exposures SET state = ?, claimed_at = 0, updated_at = ?"
        " WHERE occurrence_id = ? AND phase_id = ? AND state = ?",
        (
            MEME_EXPOSURE_PENDING,
            _now_or(now),
            occurrence,
            phase,
            MEME_EXPOSURE_CLAIMED,
        ),
    )
    conn.commit()
    return bool(cursor.rowcount)


def get_exposure(
    conn: sqlite3.Connection, *, occurrence_id: Any, phase_id: Any
) -> dict[str, Any] | None:
    """取一行展示记录（没有返回 ``None``）。"""

    occurrence = _meme_text(occurrence_id)
    phase = _meme_text(phase_id)
    if not occurrence or not phase:
        return None
    return _exposure_row(conn, occurrence, phase)


def find_exposure(
    conn: sqlite3.Connection, occurrence_id: Any
) -> list[dict[str, Any]]:
    """一次出现在各阶段（phase）上的全部记录。"""

    occurrence = _meme_text(occurrence_id)
    if not occurrence:
        return []
    rows = conn.execute(
        "SELECT * FROM image_exposures WHERE occurrence_id = ?"
        " ORDER BY phase_id",
        (occurrence,),
    ).fetchall()
    return [dict(row) for row in rows]


def mark_exposure_delivered(
    conn: sqlite3.Connection, *, occurrence_id: Any, phase_id: Any, now: Any = 0.0
) -> bool:
    """:func:`mark_exposure` 的 ``delivered`` 简写（只有它封死这次出现）。"""

    return mark_exposure(
        conn,
        occurrence_id=occurrence_id,
        phase_id=phase_id,
        state=MEME_EXPOSURE_DELIVERED,
        now=now,
    )


def mark_exposure_failed(
    conn: sqlite3.Connection, *, occurrence_id: Any, phase_id: Any, now: Any = 0.0
) -> bool:
    """:func:`mark_exposure` 的 ``failed`` 简写（**不算展示**，下一轮可重试）。"""

    return mark_exposure(
        conn,
        occurrence_id=occurrence_id,
        phase_id=phase_id,
        state=MEME_EXPOSURE_FAILED,
        now=now,
    )


def count_exposures(
    conn: sqlite3.Connection, *, state: Any = None, session_id: Any = None
) -> int:
    """数展示记录（``state`` / ``session_id`` 不给就不过滤）。"""

    where: list[str] = []
    args: list[Any] = []
    wanted = _meme_text(state)
    if wanted:
        where.append("state = ?")
        args.append(wanted)
    session = _meme_text(session_id)
    if session:
        where.append("session_id = ?")
        args.append(session)
    sql = "SELECT COUNT(*) AS n FROM image_exposures"
    if where:
        sql += " WHERE " + " AND ".join(where)
    row = conn.execute(sql, tuple(args)).fetchone()
    return int(row["n"] if row is not None else 0)


def cleanup_meme_exposures(
    conn: sqlite3.Connection,
    *,
    keep_days: Any = 30,
    now: Any = 0.0,
) -> int:
    """按天数清理展示记录（与图片转述缓存的 ``cache_days`` 同口径）。

    ``keep_days <= 0`` 表示**不过期**（一行不删）——与 ``vision.cache_days = 0``
    的既有语义一致。只看 ``updated_at``：``delivered`` 的行过了保留期照样清掉，
    它挡住的是"这一次出现"，不是"这条收藏"。
    返回删掉的行数。
    """

    try:
        days = int(keep_days)
    except (TypeError, ValueError):
        days = 30
    if days <= 0:
        return 0
    cutoff = _now_or(now) - days * 86400.0
    cursor = conn.execute(
        "DELETE FROM image_exposures WHERE updated_at < ?", (cutoff,)
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def cleanup_meme_usage(
    conn: sqlite3.Connection, *, keep_days: Any = 90, now: Any = 0.0
) -> int:
    """按天数清用法记录（默认留 90 天）。``keep_days <= 0`` = 不过期。"""

    try:
        days = int(keep_days)
    except (TypeError, ValueError):
        days = 90
    if days <= 0:
        return 0
    cutoff = _now_or(now) - days * 86400.0
    cursor = conn.execute("DELETE FROM meme_usage WHERE created_at < ?", (cutoff,))
    conn.commit()
    return int(cursor.rowcount or 0)


class MemeRepository(RepoComponent):
    """Domain repository for meme_repo."""

    def insert_meme_asset(self, **kwargs: Any) -> dict[str, Any] | None:
        """见模块级 :func:`insert_meme_asset`（按内容身份去重，只补空字段）。"""

        with self._lock:
            self._ensure_open()
            return insert_meme_asset(self._conn, **kwargs)

    def get_meme_asset(self, media_id: str) -> dict[str, Any] | None:
        """见模块级 :func:`get_meme_asset`。"""

        with self._lock:
            self._ensure_open()
            return get_meme_asset(self._conn, media_id)

    def list_meme_assets(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_meme_assets`。"""

        with self._lock:
            self._ensure_open()
            return list_meme_assets(self._conn, **kwargs)

    def cleanup_meme_assets(self, **kwargs: Any) -> int:
        """见模块级 :func:`cleanup_meme_assets`：返回删掉的资产元数据行数。"""

        with self._lock:
            self._ensure_open()
            return cleanup_meme_assets(self._conn, **kwargs)

    def create_meme_entry(self, **kwargs: Any) -> dict[str, Any]:
        """见模块级 :func:`create_meme_entry`（``created`` 区分新建/撞上已有的）。"""

        with self._lock:
            self._ensure_open()
            return create_meme_entry(self._conn, **kwargs)

    def find_meme_entry_by_media(self, media_id: str) -> dict[str, Any] | None:
        """见模块级 :func:`find_meme_entry_by_media`。"""

        with self._lock:
            self._ensure_open()
            return find_meme_entry_by_media(self._conn, media_id)

    def assign_meme_id(self) -> str:
        """见模块级 :func:`assign_meme_id`（只取号不建行）。"""

        with self._lock:
            self._ensure_open()
            return assign_meme_id(self._conn)

    def get_meme_entry(self, entry_id: str) -> dict[str, Any] | None:
        """见模块级 :func:`get_meme_entry`（含已软删的行）。"""

        with self._lock:
            self._ensure_open()
            return get_meme_entry(self._conn, entry_id)

    def list_meme_entries(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_meme_entries`（连资产元数据一起带出）。"""

        with self._lock:
            self._ensure_open()
            return list_meme_entries(self._conn, **kwargs)

    def count_meme_entries(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_meme_entries`。"""

        with self._lock:
            self._ensure_open()
            return count_meme_entries(self._conn, **kwargs)

    def update_meme_entry(self, entry_id: str, **kwargs: Any) -> dict[str, Any]:
        """见模块级 :func:`update_meme_entry`（值没变则 ``revision`` 不动）。"""

        with self._lock:
            self._ensure_open()
            return update_meme_entry(self._conn, entry_id, **kwargs)

    def replace_meme_entry_media(
        self, entry_id: str, media_id: str, **kwargs: Any
    ) -> dict[str, Any]:
        """见模块级 :func:`replace_meme_entry_media`（换底层图片）。"""

        with self._lock:
            self._ensure_open()
            return replace_meme_entry_media(self._conn, entry_id, media_id, **kwargs)

    def set_meme_entry_status(
        self, entry_id: str, status: str, **kwargs: Any
    ) -> dict[str, Any] | None:
        """见模块级 :func:`set_meme_entry_status`（``revision`` 跟着 +1）。"""

        with self._lock:
            self._ensure_open()
            return set_meme_entry_status(self._conn, entry_id, status, **kwargs)

    def delete_meme_entry(self, entry_id: str, **kwargs: Any) -> bool:
        """见模块级 :func:`delete_meme_entry`（软删，记录留着）。"""

        with self._lock:
            self._ensure_open()
            return delete_meme_entry(self._conn, entry_id, **kwargs)

    def purge_meme_entry(self, entry_id: str) -> bool:
        """见模块级 :func:`purge_meme_entry`（硬删，连带来源/变体/用法）。"""

        with self._lock:
            self._ensure_open()
            return purge_meme_entry(self._conn, entry_id)

    def add_meme_source(self, **kwargs: Any) -> int:
        """见模块级 :func:`add_meme_source`：返回来源行的 ``source_id``。"""

        with self._lock:
            self._ensure_open()
            return add_meme_source(self._conn, **kwargs)

    def list_meme_sources(self, entry_id: str) -> list[dict[str, Any]]:
        """见模块级 :func:`list_meme_sources`。"""

        with self._lock:
            self._ensure_open()
            return list_meme_sources(self._conn, entry_id)

    def meme_scope_set(self, entry_id: str) -> list[str]:
        """见模块级 :func:`meme_scope_set`（各来源的 ``allowed_scopes``）。"""

        with self._lock:
            self._ensure_open()
            return meme_scope_set(self._conn, entry_id)

    def list_meme_vectors_for_entries(
        self, entry_ids: Iterable[str], **kwargs: Any
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_meme_vectors_for_entries`（``vector`` 是原始 BLOB）。"""

        with self._lock:
            self._ensure_open()
            return list_meme_vectors_for_entries(self._conn, entry_ids, **kwargs)

    def upsert_meme_vector(self, **kwargs: Any) -> bool:
        """见模块级 :func:`upsert_meme_vector`（同键覆盖）。"""

        with self._lock:
            self._ensure_open()
            return upsert_meme_vector(self._conn, **kwargs)

    def delete_meme_vectors_for_entries(self, entry_ids: Iterable[str], **kwargs: Any) -> int:
        """见模块级 :func:`delete_meme_vectors_for_entries`：返回删掉的条数。"""

        with self._lock:
            self._ensure_open()
            return delete_meme_vectors_for_entries(self._conn, entry_ids, **kwargs)

    def count_meme_vectors(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_meme_vectors`。"""

        with self._lock:
            self._ensure_open()
            return count_meme_vectors(self._conn, **kwargs)

    def meme_entries_missing_vectors(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`meme_entries_missing_vectors`（后台补索引用）。"""

        with self._lock:
            self._ensure_open()
            return meme_entries_missing_vectors(self._conn, **kwargs)

    def update_meme_variant_relation(
        self, entry_a: Any, entry_b: Any, **kwargs: Any
    ) -> dict[str, Any] | None:
        """见模块级 :func:`update_meme_variant_relation`（人工确认变体用）。"""

        with self._lock:
            self._ensure_open()
            return update_meme_variant_relation(self._conn, entry_a, entry_b, **kwargs)

    def add_meme_collect_candidate(self, **kwargs: Any) -> bool:
        """见模块级 :func:`add_meme_collect_candidate`（同一 ``media_id`` 只进一次）。"""

        with self._lock:
            self._ensure_open()
            return add_meme_collect_candidate(self._conn, **kwargs)

    def revive_meme_collect_candidate(self, **kwargs: Any) -> bool:
        """见模块级 :func:`revive_meme_collect_candidate`（过期的 passed 可再进池一次）。"""

        with self._lock:
            self._ensure_open()
            return revive_meme_collect_candidate(self._conn, **kwargs)

    def fill_meme_collect_captions(self, **kwargs: Any) -> int:
        """见模块级 :func:`fill_meme_collect_captions`（给空白描述补上画面）。"""

        with self._lock:
            self._ensure_open()
            return fill_meme_collect_captions(self._conn, **kwargs)

    def list_meme_collect_candidates(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_meme_collect_candidates`。"""

        with self._lock:
            self._ensure_open()
            return list_meme_collect_candidates(self._conn, **kwargs)

    def count_meme_collect_candidates(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_meme_collect_candidates`。"""

        with self._lock:
            self._ensure_open()
            return count_meme_collect_candidates(self._conn, **kwargs)

    def assign_meme_collect_refs(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`assign_meme_collect_refs`（一次事务分配"候选N"）。"""

        with self._lock:
            self._ensure_open()
            return assign_meme_collect_refs(self._conn, **kwargs)

    def release_meme_collect_refs(self, **kwargs: Any) -> int:
        """见模块级 :func:`release_meme_collect_refs`。"""

        with self._lock:
            self._ensure_open()
            return release_meme_collect_refs(self._conn, **kwargs)

    def finish_meme_collect_candidates(self, **kwargs: Any) -> int:
        """见模块级 :func:`finish_meme_collect_candidates`（一批一次性收尾）。"""

        with self._lock:
            self._ensure_open()
            return finish_meme_collect_candidates(self._conn, **kwargs)

    def expire_meme_collect_candidates(self, **kwargs: Any) -> int:
        """见模块级 :func:`expire_meme_collect_candidates`（TTL 清理）。"""

        with self._lock:
            self._ensure_open()
            return expire_meme_collect_candidates(self._conn, **kwargs)

    def add_meme_collect_review(self, **kwargs: Any) -> dict[str, Any]:
        """见模块级 :func:`add_meme_collect_review`（只追加的评审记账）。"""

        with self._lock:
            self._ensure_open()
            return add_meme_collect_review(self._conn, **kwargs)

    def count_meme_collect_reviews(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_meme_collect_reviews`。"""

        with self._lock:
            self._ensure_open()
            return count_meme_collect_reviews(self._conn, **kwargs)

    def last_meme_collect_review(self, **kwargs: Any) -> dict[str, Any] | None:
        """见模块级 :func:`last_meme_collect_review`。"""

        with self._lock:
            self._ensure_open()
            return last_meme_collect_review(self._conn, **kwargs)

    def meme_collect_inventory(self, **kwargs: Any) -> dict[str, Any]:
        """见模块级 :func:`meme_collect_inventory`（库存事实，只读）。"""

        with self._lock:
            self._ensure_open()
            return meme_collect_inventory(self._conn, **kwargs)

    def add_meme_variant(self, **kwargs: Any) -> dict[str, Any]:
        """见模块级 :func:`add_meme_variant`。"""

        with self._lock:
            self._ensure_open()
            return add_meme_variant(self._conn, **kwargs)

    def list_meme_variants(self, entry_id: str) -> list[dict[str, Any]]:
        """见模块级 :func:`list_meme_variants`（两个方向都算）。"""

        with self._lock:
            self._ensure_open()
            return list_meme_variants(self._conn, entry_id)

    def remove_meme_variant(self, entry_id: str, other_id: str, **kwargs: Any) -> bool:
        """见模块级 :func:`remove_meme_variant`。"""

        with self._lock:
            self._ensure_open()
            return remove_meme_variant(self._conn, entry_id, other_id, **kwargs)

    def add_meme_usage(self, **kwargs: Any) -> int:
        """见模块级 :func:`add_meme_usage`：返回 ``usage_id``。"""

        with self._lock:
            self._ensure_open()
            return add_meme_usage(self._conn, **kwargs)

    def list_meme_usage(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_meme_usage`（``detail`` 已解析成 dict）。"""

        with self._lock:
            self._ensure_open()
            return list_meme_usage(self._conn, **kwargs)

    def count_meme_usage(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_meme_usage`（``since`` 之后的才数）。"""

        with self._lock:
            self._ensure_open()
            return count_meme_usage(self._conn, **kwargs)

    def claim_exposure(self, **kwargs: Any) -> dict[str, Any]:
        """见模块级 :func:`claim_exposure`。

        走 :meth:`transaction`：认领是**读-判-写**，必须在同一个事务里，否则两个端
        可能都读到 ``pending`` 然后都认领成功（方案 §3.3 的"防并发双端补附"）。
        """

        with self._lock:
            self._ensure_open()
            return self.in_transaction(lambda conn: claim_exposure(conn, **kwargs))

    def mark_exposure(self, **kwargs: Any) -> bool:
        """见模块级 :func:`mark_exposure`（只认 ``delivered`` / ``failed``）。"""

        with self._lock:
            self._ensure_open()
            return mark_exposure(self._conn, **kwargs)

    def release_exposure(self, **kwargs: Any) -> bool:
        """见模块级 :func:`release_exposure`（``claimed`` → ``pending``）。"""

        with self._lock:
            self._ensure_open()
            return release_exposure(self._conn, **kwargs)

    def get_exposure(self, **kwargs: Any) -> dict[str, Any] | None:
        """见模块级 :func:`get_exposure`。"""

        with self._lock:
            self._ensure_open()
            return get_exposure(self._conn, **kwargs)

    def find_exposure(self, occurrence_id: str) -> list[dict[str, Any]]:
        """见模块级 :func:`find_exposure`（一次出现在各阶段上的记录）。"""

        with self._lock:
            self._ensure_open()
            return find_exposure(self._conn, occurrence_id)

    def mark_exposure_delivered(self, **kwargs: Any) -> bool:
        """见模块级 :func:`mark_exposure_delivered`（只有它封死这次出现）。"""

        with self._lock:
            self._ensure_open()
            return mark_exposure_delivered(self._conn, **kwargs)

    def mark_exposure_failed(self, **kwargs: Any) -> bool:
        """见模块级 :func:`mark_exposure_failed`（不算展示，下一轮可重试）。"""

        with self._lock:
            self._ensure_open()
            return mark_exposure_failed(self._conn, **kwargs)

    def count_exposures(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_exposures`。"""

        with self._lock:
            self._ensure_open()
            return count_exposures(self._conn, **kwargs)

    def cleanup_meme_exposures(self, **kwargs: Any) -> int:
        """见模块级 :func:`cleanup_meme_exposures`（按 ``exposure_keep_days`` 清）。"""

        with self._lock:
            self._ensure_open()
            return cleanup_meme_exposures(self._conn, **kwargs)

    def cleanup_meme_usage(self, **kwargs: Any) -> int:
        """见模块级 :func:`cleanup_meme_usage`。"""

        with self._lock:
            self._ensure_open()
            return cleanup_meme_usage(self._conn, **kwargs)
