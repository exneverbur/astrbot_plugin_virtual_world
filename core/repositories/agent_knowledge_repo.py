"""Repository module: agent_knowledge_repo."""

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
from ._base import VW_SKILLS_TABLE_SQL, _float_or, _int_or, _json_list, _meme_int, _meme_text, _now_or, _run_ddl

def _ensure_agent_task_columns(conn: sqlite3.Connection) -> None:
    """给 ``agent_tasks`` 补齐 P1 需要的列（**幂等**，失败不改表）。

    为什么不做"版本迁移"：这一版还没发布过，老版本根本没有 agent 功能，也就不存在
    需要按版本号迁移的库。唯一要照顾的是**已经有表的本机实例**——它们建表时还没有这些列。
    所以这里只做一件事：``PRAGMA table_info`` 比对，缺哪列 ``ADD COLUMN`` 哪列。
    """

    wanted = (
        ("schema_version", "INTEGER NOT NULL DEFAULT 1"),
        ("brief_json", "TEXT NOT NULL DEFAULT ''"),
        ("checkpoint_json", "TEXT NOT NULL DEFAULT ''"),
        ("revision", "INTEGER NOT NULL DEFAULT 0"),
        ("wait_reason", "TEXT NOT NULL DEFAULT ''"),
        ("active_elapsed", "REAL NOT NULL DEFAULT 0"),
        ("expires_at", "REAL NOT NULL DEFAULT 0"),
        ("parent_task_id", "TEXT NOT NULL DEFAULT ''"),
    )
    try:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(agent_tasks)")}
    except sqlite3.Error:
        # 表还没有（全新库由 CREATE TABLE 建好），这里什么都不用做
        return
    if not columns:
        return
    missing = [(name, ddl) for name, ddl in wanted if name not in columns]
    if not missing:
        return
    try:
        for name, ddl in missing:
            conn.execute(f"ALTER TABLE agent_tasks ADD COLUMN {name} {ddl}")
        conn.commit()
    except sqlite3.Error:
        # 补列失败就回滚，让依赖新列的功能按"没有这份数据"降级——不许留下半张表
        conn.rollback()


def _vw_skills_data_dir(conn: sqlite3.Connection) -> Path | None:
    """数据库文件所在目录（= 数据目录）；内存库/临时库返回 None。"""

    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        return None
    for row in rows:
        try:
            name, path = row[1], row[2]
        except (IndexError, TypeError):
            continue
        if str(name) == "main" and str(path or ""):
            return Path(str(path)).resolve().parent
    return None


def _archive_vw_skills(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> str:
    """把旧表内容写到 ``<数据目录>/backups/vw_skills-v1-<ts>.json``，返回路径。"""

    directory = _vw_skills_data_dir(conn)
    if directory is None:
        return ""
    target_dir = directory / "backups"
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    path = target_dir / f"vw_skills-v1-{stamp}.json"
    index = 2
    while path.exists():
        path = target_dir / f"vw_skills-v1-{stamp}-{index}.json"
        index += 1
    payload = {
        "schema_version": 1,
        "archived_at": time.time(),
        "count": len(rows),
        "skills": rows,
    }
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        return ""
    return str(path)


def _seed_vw_skills(conn: sqlite3.Connection) -> None:
    """把内置流程重灌进库（**镜像**：提示词仍以内置 ``skills/*.md`` 为准）。"""

    now = time.time()
    for skill in skill_policy.builtin_skills(now=now):
        try:
            save_vw_skill(conn, skill.as_dict())
        except sqlite3.Error:  # pragma: no cover - 灌不进去就当库里少一份镜像，提示词照旧走文件
            logger.warning("内置流程重灌失败：%s", skill.skill_id)


def _migrate_vw_skills(conn: sqlite3.Connection) -> None:
    """旧形状 → 归档 + drop + 重建 + 重灌内置（幂等；形状已对就什么都不做）。

    用户 2026-10 定的口径：旧的自凝练 skill **不迁移**，直接连表一起清掉；
    清之前把内容留一份 JSON 在 ``backups/`` 里，事后能翻出来看。
    """

    try:
        info = conn.execute("PRAGMA table_info(vw_skills)").fetchall()
    except sqlite3.Error:
        return
    columns: set[str] = set()
    for row in info:
        try:
            columns.add(str(row["name"]))
        except (IndexError, TypeError):
            columns.add(str(row[1]))
    if not columns:
        return
    if "schema_version" in columns:
        try:
            versions = {
                int(row[0] or 0) for row in conn.execute("SELECT DISTINCT schema_version FROM vw_skills")
            }
        except (sqlite3.Error, TypeError, ValueError):
            versions = set()
        # 空表（版本列在、没有行）= 已经是新形状，只把内置镜像补进去；
        # 全等于当前版本 = 什么都不用做
        if not versions:
            try:
                empty = conn.execute("SELECT 1 FROM vw_skills LIMIT 1").fetchone() is None
            except sqlite3.Error:
                empty = False
            if empty:
                _seed_vw_skills(conn)
            return
        if versions == {skill_policy.SCHEMA_VERSION}:
            return
    try:
        rows = [dict(row) for row in conn.execute("SELECT * FROM vw_skills").fetchall()]
    except sqlite3.Error:
        rows = []
    backup = _archive_vw_skills(conn, rows) if rows else ""
    try:
        conn.execute("DROP TABLE IF EXISTS vw_skills")
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        return
    _run_ddl(conn, VW_SKILLS_TABLE_SQL)
    _seed_vw_skills(conn)
    logger.info(
        "旧技能已归档并重建（%s 条旧数据 → %s）",
        len(rows),
        backup or "内存库未留档",
    )


_AGENT_TASKS_DDL = """
CREATE TABLE IF NOT EXISTS agent_tasks (
    task_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    goal TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    steps TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    finished_at REAL NOT NULL DEFAULT 0,
    -- P1-1：结构化任务包与等待态要用的列（开发期自愈会补齐老库）
    schema_version INTEGER NOT NULL DEFAULT 1,
    brief_json TEXT NOT NULL DEFAULT '',
    checkpoint_json TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    wait_reason TEXT NOT NULL DEFAULT '',
    active_elapsed REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    parent_task_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_agent_tasks_session
    ON agent_tasks (session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_tasks_status
    ON agent_tasks (status, updated_at DESC);
CREATE TABLE IF NOT EXISTS agent_artifacts (
    artifact_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    mime TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    sent_at REAL NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_agent_artifacts_task
    ON agent_artifacts (task_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_artifacts_expiry
    ON agent_artifacts (expires_at);
-- 只记变化，不复制提示词、参数、文件路径或投递正文。触发器与写入同事务，覆盖 CAS 和批量收尾。
CREATE TABLE IF NOT EXISTS agent_task_events (
    seq INTEGER PRIMARY KEY, task_id TEXT NOT NULL, session_id TEXT NOT NULL,
    kind TEXT NOT NULL, status TEXT NOT NULL, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_task_events ON agent_task_events(task_id, seq);
CREATE TRIGGER IF NOT EXISTS agent_task_created AFTER INSERT ON agent_tasks BEGIN
    INSERT INTO agent_task_events(task_id, session_id, kind, status, at)
    VALUES(NEW.task_id, NEW.session_id, 'task', NEW.status, NEW.updated_at);
END;
CREATE TRIGGER IF NOT EXISTS agent_task_transition AFTER UPDATE OF status ON agent_tasks
WHEN OLD.status <> NEW.status BEGIN
    INSERT INTO agent_task_events(task_id, session_id, kind, status, at)
    VALUES(NEW.task_id, NEW.session_id, 'task', NEW.status, NEW.updated_at);
END;
CREATE TRIGGER IF NOT EXISTS agent_artifact_registered AFTER INSERT ON agent_artifacts BEGIN
    INSERT INTO agent_task_events(task_id, session_id, kind, status, at)
    VALUES(NEW.task_id, NEW.session_id, 'artifact', 'registered', NEW.created_at);
END;
CREATE TRIGGER IF NOT EXISTS agent_artifact_sent AFTER UPDATE OF sent_at ON agent_artifacts
WHEN OLD.sent_at = 0 AND NEW.sent_at > 0 BEGIN
    INSERT INTO agent_task_events(task_id, session_id, kind, status, at)
    VALUES(NEW.task_id, NEW.session_id, 'artifact', 'sent', NEW.sent_at);
END;
-- Separate opt-in text from the status feed (never return it in /state).
-- Private worker continuation; never expose model/tool contexts via task history or /state.
CREATE TABLE IF NOT EXISTS agent_dialogues (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, requester TEXT NOT NULL, executor TEXT NOT NULL,
    task_id TEXT NOT NULL, body TEXT NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_task_text (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, session_id TEXT NOT NULL,
    revision INTEGER NOT NULL, kind TEXT NOT NULL, step INTEGER NOT NULL,
    body TEXT NOT NULL, truncated INTEGER NOT NULL, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_task_text_task ON agent_task_text(task_id, seq);
CREATE INDEX IF NOT EXISTS idx_agent_task_text_at ON agent_task_text(at);
CREATE TABLE IF NOT EXISTS task_questions (
    question_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL DEFAULT '',
    task_revision INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'info',
    payload_json TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'asked',
    scope TEXT NOT NULL DEFAULT '',
    persona_id TEXT NOT NULL DEFAULT '',
    asker TEXT NOT NULL DEFAULT '',
    delivery_status TEXT NOT NULL DEFAULT '',
    message_id TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    answer_source TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    answered_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_task_questions_open
    ON task_questions (scope, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_task_questions_task
    ON task_questions (task_id, created_at DESC);
CREATE TABLE IF NOT EXISTS capability_experiences (
    experience_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT '',
    persona_id TEXT NOT NULL DEFAULT '',
    situation TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL DEFAULT '',
    limitations TEXT NOT NULL DEFAULT '',
    evidence_refs TEXT NOT NULL DEFAULT '[]',
    dependency_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'candidate',
    revision INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'agent',
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_capability_experiences_lookup
    ON capability_experiences (scope, status, updated_at DESC);
""" + VW_SKILLS_TABLE_SQL


def _migrate_agent_tasks(conn: sqlite3.Connection) -> None:
    """建 Agent 任务/产物两张表与索引（可重复调用，**只建表不写数据**）。"""

    ddl = _AGENT_TASKS_DDL
    columns = {row[1] for row in conn.execute("PRAGMA table_info(agent_artifacts)")}
    if columns and "sha256" not in columns:
        ddl += "ALTER TABLE agent_artifacts ADD COLUMN sha256 TEXT NOT NULL DEFAULT '';"
    _run_ddl(conn, ddl)


def _agent_task_row(row: Any) -> dict[str, Any]:
    """库表行 → 任务字典（``steps`` 翻成 list，坏 JSON 当空表）。"""

    item = dict(row)
    item["steps"] = agent_tasks.steps_of(item)
    return item


def claim_waiting_task(
    conn: sqlite3.Connection, task_id: str, revision: int, *, now: Any = 0.0
) -> bool:
    """把"可以接着做"的任务原子地拉回 running；True = 这次抢到了。"""

    key = _config_index_text(task_id)
    if not key:
        return False
    stamp = _float_or(now, 0.0)
    cursor = conn.execute(
        "UPDATE agent_tasks SET status = 'running', revision = revision + 1,"
        " expires_at = 0, wait_reason = '', updated_at = ?"
        " WHERE task_id = ? AND revision = ?"
        " AND status IN ('resume_ready', 'waiting_vw') AND (expires_at = 0 OR expires_at > ?)",
        (stamp, key, int(revision), stamp),
    )
    conn.commit()
    return bool(cursor.rowcount)


def expire_agent_waiting_task(
    conn: sqlite3.Connection, task_id: str, *, status: str, revision: int, now: float,
) -> dict[str, Any] | None:
    """Expire the observed waiting revision without touching a resumed task."""
    cursor = conn.execute(
        "UPDATE agent_tasks SET status = ?, error = ?,"
        " note = CASE WHEN note = '' THEN ? ELSE note END,"
        " finished_at = ?, updated_at = ?, expires_at = 0, revision = revision + 1"
        " WHERE task_id = ? AND status = ? AND revision = ?"
        " AND status IN ('waiting_vw', 'waiting_owner', 'waiting_user', 'resume_ready', 'deferred')"
        " AND expires_at > 0 AND expires_at <= ?",
        (agent_tasks.TASK_FAILED, agent_tasks.REASON_WAIT_EXPIRED,
         "等太久了，这件事先算了。", now, now, task_id, status, revision, now),
    )
    conn.commit()
    return get_agent_task(conn, task_id) if cursor.rowcount else None


def list_waiting_tasks(
    conn: sqlite3.Connection, *, session_id: str = "", limit: int = 20,
    expires_by: float | None = None,
) -> list[dict[str, Any]]:
    """列出等待任务；过期扫描仅取已到期的行，优先处理最早到期的。"""

    sql = "SELECT * FROM agent_tasks WHERE status IN ('waiting_vw', 'waiting_owner', 'waiting_user', 'resume_ready', 'deferred')"
    args = []
    if _config_index_text(session_id):
        sql += " AND session_id = ?"
        args.append(_config_index_text(session_id))
    if expires_by is not None:
        sql += " AND expires_at > 0 AND expires_at <= ? ORDER BY expires_at ASC, task_id"
        args.append(expires_by)
    else:
        sql += " ORDER BY updated_at DESC"
    sql += " LIMIT ?"
    args.append(max(1, int(limit)))
    try:
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


_TASK_QUESTION_COLUMNS = (
    "question_id",
    "task_id",
    "task_revision",
    "kind",
    "payload_json",
    "status",
    "scope",
    "persona_id",
    "asker",
    "delivery_status",
    "message_id",
    "answer",
    "answer_source",
    "created_at",
    "expires_at",
    "answered_at",
    "updated_at",
)


def save_task_question(conn: sqlite3.Connection, row: Mapping[str, Any]) -> dict[str, Any] | None:
    """登记/更新一条问题（按 ``question_id`` upsert）。没有 id 就当垃圾不写。"""

    key = _meme_text(row.get("question_id"))
    if not key:
        return None
    values = [row.get(column) for column in _TASK_QUESTION_COLUMNS]
    values[0] = key
    placeholders = ", ".join("?" for _ in _TASK_QUESTION_COLUMNS)
    # Question lifecycle is monotonic: a late delivery receipt or stale save
    # cannot reopen an answered/expired/cancelled approval.
    updates = ", ".join(
        f"{column} = CASE "
        f"WHEN task_questions.status IN ('answered','expired','cancelled') "
        f"THEN task_questions.{column} "
        f"WHEN task_questions.status = 'delivered' AND excluded.status = 'asked' "
        f"THEN task_questions.{column} ELSE excluded.{column} END"
        for column in _TASK_QUESTION_COLUMNS
        if column != "question_id"
    )
    conn.execute(
        f"INSERT INTO task_questions ({', '.join(_TASK_QUESTION_COLUMNS)})"
        f" VALUES ({placeholders}) ON CONFLICT(question_id) DO UPDATE SET {updates}",
        values,
    )
    conn.commit()
    return get_task_question(conn, key)


def get_task_question(conn: sqlite3.Connection, question_id: str) -> dict[str, Any] | None:
    key = _meme_text(question_id)
    if not key:
        return None
    row = conn.execute(
        "SELECT * FROM task_questions WHERE question_id = ?", (key,)
    ).fetchone()
    return dict(row) if row is not None else None


def list_open_questions(
    conn: sqlite3.Connection, *, scope: str = "", task_id: str = "", limit: int = 20
) -> list[dict[str, Any]]:
    """还等着回答的问题（同一会话里最近的在前）。"""

    sql = (
        "SELECT * FROM task_questions WHERE status IN ('asked', 'delivered')"
    )
    args: list[Any] = []
    if _meme_text(scope):
        sql += " AND scope = ?"
        args.append(_meme_text(scope))
    if _meme_text(task_id):
        sql += " AND task_id = ?"
        args.append(_meme_text(task_id))
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(max(1, int(limit)))
    try:
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def consume_task_question(
    conn: sqlite3.Connection, question_id: str, *, answer: str = "", user_id: str = "", now: Any = 0.0,
    resume: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """**一次消费**：只有本人回答才把状态改成 answered（CAS 在 SQL 里）。

    别人的回答由上层记成"建议"（不想把建议也写进 answer 列）。
    返回更新后的行；抢不到（已经答过/已过期/不是本人）返回 ``None``。
    """

    key = _meme_text(question_id)
    if not key:
        return None
    row = get_task_question(conn, key)
    if row is None:
        return None
    from .. import task_questions as questions

    if questions.classify_answer(row, user_id=user_id) != questions.ANSWER_BY_OWNER:
        return None
    stamp = _float_or(now, 0.0)
    expires = _float_or(row.get("expires_at"), 0.0)
    if expires > 0 and stamp >= expires:
        conn.execute(
            "UPDATE task_questions SET status = 'expired', updated_at = ?"
            " WHERE question_id = ? AND status IN ('asked', 'delivered') AND expires_at <= ?",
            (stamp, key, stamp),
        )
        conn.commit()
        return None
    # A chat reply and the exact task revision it advances must commit together.
    # A lost race must not leave an answered question attached to a waiting task.
    with conn:
        if resume is not None:
            revision = int(row['task_revision'])
            if (row['status'] != questions.QUESTION_DELIVERED or resume.get('status') != 'resume_ready'
                    or resume.get('task_id') != row['task_id'] or resume.get('session_id') != row['scope']
                    or resume.get('revision') != revision + 1):
                return None
            waiting = 'waiting_owner' if row['kind'] == 'owner' else 'waiting_user'
            status = 'queued' if resume.get('_requeue') and agent_tasks.checkpoint_of(resume).get('scheduled') else 'resume_ready'
            changed = conn.execute(
                "UPDATE agent_tasks SET status=?, checkpoint_json=?, revision=revision+1, updated_at=?, expires_at=0, wait_reason=''"
                " WHERE task_id=? AND session_id=? AND revision=? AND status=? AND (expires_at<=0 OR expires_at>?)",
                (status, resume['checkpoint_json'], stamp, row['task_id'], row['scope'], revision, waiting, stamp),
            )
            if not changed.rowcount:
                return None
        cursor = conn.execute(
            "UPDATE task_questions SET status = 'answered', answer = ?, answer_source = 'owner',"
            " answered_at = ?, updated_at = ? WHERE question_id = ? AND status IN ('asked', 'delivered')"
            " AND asker = ? AND task_id = ? AND task_revision = ? AND scope = ? AND kind = ?"
            " AND (expires_at <= 0 OR expires_at > ?)",
            (_meme_text(answer), stamp, stamp, key, row['asker'], row['task_id'], row['task_revision'],
             row['scope'], row['kind'], stamp),
        )
        if not cursor.rowcount:
            conn.rollback()
            return None
    return get_task_question(conn, key)


def expire_task_question(conn: sqlite3.Connection, question_id: str, *, now: Any = 0.0) -> dict[str, Any] | None:
    """关闭仍待处理的问题；独立于问题自身 TTL，供所属任务到期时使用。"""

    key = _meme_text(question_id)
    if not key:
        return None
    stamp = _float_or(now, 0.0)
    cursor = conn.execute(
        "UPDATE task_questions SET status = 'expired', updated_at = ? "
        "WHERE question_id = ? AND status IN ('asked', 'delivered')",
        (stamp, key),
    )
    conn.commit()
    if not cursor.rowcount:
        return None
    return get_task_question(conn, key)


_EXPERIENCE_COLUMNS = (
    "experience_id",
    "scope",
    "persona_id",
    "situation",
    "method",
    "limitations",
    "evidence_refs",
    "dependency_hash",
    "status",
    "revision",
    "confidence",
    "source",
    "note",
    "created_at",
    "updated_at",
    "expires_at",
)


def save_capability_experience(
    conn: sqlite3.Connection, row: Mapping[str, Any], *, expected=None
) -> dict[str, Any] | None:
    """按 ``experience_id`` upsert（身份稳定：同一件事同一个做法只一行）。"""

    key = _meme_text(row.get("experience_id"))
    if not key:
        return None
    values = [row.get(column) for column in _EXPERIENCE_COLUMNS]
    values[0] = key
    placeholders = ", ".join("?" for _ in _EXPERIENCE_COLUMNS)
    updates = ", ".join(
        f"{column} = excluded.{column}"
        for column in _EXPERIENCE_COLUMNS
        if column != "experience_id"
    )
    # expected=0 means create only. Positive revisions may update but never reinsert.
    if expected is not None and expected > 0:
        columns = _EXPERIENCE_COLUMNS[1:]
        assignments = ', '.join(f'{col} = ?' for col in columns)
        erase = row.get('status') == 'revoked' and row.get('method') == '' and row.get('source') == 'reflection'
        cursor = conn.execute(
            f"UPDATE capability_experiences SET {assignments} WHERE experience_id = ? AND revision = ?"
            " AND (status != 'revoked' OR ?)", (*values[1:], key, expected, int(erase)),
        )
        if cursor.rowcount and row.get('source') == 'reflection':
            # A derived flow belongs to exactly one method revision. Retire both
            # together so a late approval cannot recreate an obsolete flow.
            conn.execute("DELETE FROM vw_skills WHERE skill_id = ? AND scope = ?",
                         (f'method_{key}_{expected}', row.get('scope')))
    else:
        change = 'NOTHING' if expected == 0 else f'UPDATE SET {updates}'
        cursor = conn.execute(
            f"INSERT INTO capability_experiences ({', '.join(_EXPERIENCE_COLUMNS)})"
            f" VALUES ({placeholders}) ON CONFLICT(experience_id) DO {change}", values,
        )
    conn.commit()
    if not cursor.rowcount:
        return None
    return get_capability_experience(conn, key)


def get_capability_experience(
    conn: sqlite3.Connection, experience_id: str
) -> dict[str, Any] | None:
    key = _meme_text(experience_id)
    if not key:
        return None
    row = conn.execute(
        "SELECT * FROM capability_experiences WHERE experience_id = ?", (key,)
    ).fetchone()
    return dict(row) if row is not None else None


def list_capability_experiences(
    conn: sqlite3.Connection,
    *,
    scope: str = "",
    persona_id: str = "",
    status: str = "",
    limit: int = 50,
) -> list[dict[str, Any]]:
    """按作用域/状态列经验（最常用的在前）。"""

    sql = "SELECT * FROM capability_experiences WHERE 1 = 1"
    args: list[Any] = []
    if _meme_text(scope):
        sql += " AND scope = ?"
        args.append(_meme_text(scope))
    if _meme_text(persona_id):
        sql += " AND persona_id = ?"
        args.append(_meme_text(persona_id))
    if _meme_text(status):
        sql += " AND status = ?"
        args.append(_meme_text(status))
    sql += " ORDER BY confidence DESC, updated_at DESC LIMIT ?"
    args.append(max(1, int(limit)))
    try:
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


_SKILL_COLUMNS = (
    "skill_id",
    "title",
    "summary",
    "when_to_use",
    "when_not",
    "steps",
    "capabilities",
    "verify",
    "tags",
    "scope",
    "source",
    "version",
    "hash",
    "status",
    "use_count",
    "last_used_at",
    "note",
    "created_at",
    "updated_at",
    "schema_version",
)


def save_vw_skill(conn: sqlite3.Connection, row: Mapping[str, Any], *, insert_only: bool = False, parent=None) -> dict[str, Any] | None:
    """按 ``skill_id`` upsert。**内置 skill 不许被覆盖**：由调用方过滤。"""

    key = _meme_text(row.get("skill_id"))
    if not key:
        return None
    values = [row.get(column) for column in _SKILL_COLUMNS]
    values[0] = key
    placeholders = ", ".join("?" for _ in _SKILL_COLUMNS)
    updates = ", ".join(
        f"{column} = excluded.{column}" for column in _SKILL_COLUMNS if column != "skill_id"
    )
    try:
        change = "NOTHING" if insert_only else f"UPDATE SET {updates}"
        source = f'VALUES ({placeholders})'
        if str(row.get('scope', '')).startswith('learning:'):
            if not parent or key != f'method_{parent[0]}_{parent[1]}':
                return None
            source = (f'SELECT {placeholders} WHERE EXISTS (SELECT 1 FROM capability_experiences '
                      "WHERE experience_id=? AND revision=? AND scope=? AND status='active' AND source='reflection')")
            values.extend([*parent, row['scope']])
            if not insert_only:
                change += " WHERE vw_skills.status!='revoked' AND vw_skills.version+1=excluded.version"
                source += ' AND EXISTS (SELECT 1 FROM vw_skills WHERE skill_id=?)'
                values.append(key)
        cursor = conn.execute(
            f"INSERT INTO vw_skills ({', '.join(_SKILL_COLUMNS)}) {source} ON CONFLICT(skill_id) DO {change}", values,
        )
        conn.commit()
        if not cursor.rowcount:
            return None
    except sqlite3.Error:
        conn.rollback()
        return None
    return get_vw_skill(conn, key)


def get_vw_skill(conn: sqlite3.Connection, skill_id: str) -> dict[str, Any] | None:
    key = _meme_text(skill_id)
    if not key:
        return None
    try:
        row = conn.execute("SELECT * FROM vw_skills WHERE skill_id = ?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row is not None else None


def list_vw_skills(
    conn: sqlite3.Connection, *, status: str = "", limit: int = 50, source: str = ""
) -> list[dict[str, Any]]:
    """按更新时间倒序列出；``source`` 可只看某一类（official 是内置镜像）。"""

    sql = "SELECT * FROM vw_skills WHERE 1 = 1"
    args: list[Any] = []
    if _meme_text(status):
        sql += " AND status = ?"
        args.append(_meme_text(status))
    if _meme_text(source):
        sql += " AND source = ?"
        args.append(_meme_text(source))
    sql += " ORDER BY updated_at DESC, use_count DESC LIMIT ?"
    args.append(max(1, int(limit)))
    try:
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def bump_vw_skills_usage(
    conn: sqlite3.Connection, skill_ids: Iterable[Any], *, now: float = 0.0
) -> int:
    """记一次"这条流程真被摆到她面前了"：``use_count + 1``、``last_used_at = now``。

    空列表/写失败都返回 0（**fail-soft**：记账不该影响回复）。
    """

    keys = [_meme_text(item) for item in (skill_ids or ())]
    keys = [key for key in keys if key]
    if not keys:
        return 0
    stamp = float(now or time.time())
    try:
        conn.executemany(
            "UPDATE vw_skills SET use_count = use_count + 1, last_used_at = ?"
            " WHERE skill_id = ?",
            [(stamp, key) for key in keys],
        )
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        return 0
    return len(keys)


def delete_vw_skill(conn: sqlite3.Connection, skill_id: str) -> bool:
    """删掉一条流程（内置的不走这里——由调用方先挡）。"""

    key = _meme_text(skill_id)
    if not key:
        return False
    try:
        cursor = conn.execute("DELETE FROM vw_skills WHERE skill_id = ?", (key,))
        conn.commit()
    except sqlite3.Error:
        return False
    return bool(cursor.rowcount)


def list_unfinished_tasks(conn: sqlite3.Connection, *, limit: int = 50) -> list[dict[str, Any]]:
    """没做完的任务（排队/执行中/等 VW/等对方/可恢复/暂缓），最近的在前。"""
    sql = (
        "SELECT * FROM agent_tasks WHERE status IN"
        " ('queued', 'running', 'waiting_vw', 'waiting_user', 'resume_ready', 'deferred')"
        " ORDER BY updated_at DESC LIMIT ?"
    )
    try:
        rows = conn.execute(sql, (max(1, int(limit)),)).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def interrupt_running_tasks(conn: sqlite3.Connection, *, now: Any = 0.0) -> int:
    """把"上一进程还在跑"的任务一次性标成失败（**不重放**）。返回改了几行。

    为什么放在一条 SQL 里：重启恢复必须**原子且幂等**——分多次改，中途崩溃会留下
    一半 failed 一半 running 的烂摊子；一条 UPDATE 就不存在这种中间态。
    """

    stamp = _float_or(now, 0.0)
    cursor = conn.execute(
        "UPDATE agent_tasks SET status = 'failed', error = 'interrupted_at_restart',"
        " finished_at = ?, updated_at = ?,"
        " note = CASE WHEN note = '' THEN '上一进程在它跑到一半时停了，这件事先算没做成。'"
        " ELSE note END"
        " WHERE status IN ('running', 'queued')",
        (stamp, stamp),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def save_agent_task(
    conn: sqlite3.Connection, task: Mapping[str, Any], *, now: Any = 0.0, commit: bool = True
) -> dict[str, Any] | None:
    """原会话与终态不可变。首次派发只允许插入；等待回答只能推进一次。"""
    task_id = _meme_text(task.get("task_id"))
    if not task_id:
        return None
    stamp = _now_or(now) or _now_or(task.get("updated_at")) or _now_or(task.get("created_at"))
    status = _meme_text(task.get("status")) or "queued"
    finished_at = _now_or(task.get("finished_at"))
    note = _meme_text(task.get("note"))
    error = _meme_text(task.get("error"))
    cursor = conn.execute(
        "INSERT INTO agent_tasks (task_id, session_id, goal, status, steps, note, error,"
        " created_at, updated_at, finished_at, schema_version, brief_json,"
        " checkpoint_json, revision, wait_reason, active_elapsed, expires_at, parent_task_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(task_id) DO UPDATE SET"
        " goal = excluded.goal, status = excluded.status, steps = excluded.steps,"
        " note = excluded.note, error = excluded.error, updated_at = excluded.updated_at,"
        " finished_at = excluded.finished_at,"
        # P1-1：任务包与等待态。空值不覆盖已有内容（老调用方不带这些键）
        " schema_version = excluded.schema_version,"
        " brief_json = CASE WHEN excluded.brief_json = '' THEN agent_tasks.brief_json"
        " ELSE excluded.brief_json END,"
        " checkpoint_json = CASE WHEN excluded.checkpoint_json = ''"
        " THEN agent_tasks.checkpoint_json ELSE excluded.checkpoint_json END,"
        " revision = MAX(agent_tasks.revision, excluded.revision),"
        " wait_reason = excluded.wait_reason,"
        " active_elapsed = MAX(agent_tasks.active_elapsed, excluded.active_elapsed),"
        " expires_at = excluded.expires_at,"
        " parent_task_id = CASE WHEN excluded.parent_task_id = ''"
        " THEN agent_tasks.parent_task_id ELSE excluded.parent_task_id END"
        " WHERE agent_tasks.session_id = excluded.session_id"
        " AND agent_tasks.status NOT IN ('succeeded','failed','cancelled')"
        " AND excluded.status <> 'queued' AND excluded.revision >= agent_tasks.revision"
        " AND (excluded.status <> 'resume_ready' OR excluded.revision > agent_tasks.revision)"
        " AND (excluded.status <> 'running' OR agent_tasks.status IN ('queued','running'))"
        " AND (agent_tasks.status <> 'resume_ready' OR excluded.status IN ('failed','cancelled'))"
        " AND (? = '' OR agent_tasks.status = ?)",
        (
            task_id,
            _meme_text(task.get("session_id")),
            _meme_text(task.get("goal")),
            status,
            agent_tasks.steps_json(task),
            note,
            error,
            _now_or(task.get("created_at")) or stamp,
            stamp,
            finished_at,
            int(agent_tasks._int(task.get("schema_version"), 1)),
            agent_tasks._text(task.get("brief_json")),
            agent_tasks._text(task.get("checkpoint_json")),
            int(agent_tasks._int(task.get("revision"), 0)),
            agent_tasks._text(task.get("wait_reason")),
            float(agent_tasks._int(task.get("active_elapsed"), 0) or 0),
            float(agent_tasks._int(task.get("expires_at"), 0) or 0),
            agent_tasks._text(task.get("parent_task_id")),
            _meme_text(task.get("_interrupt_status")), _meme_text(task.get("_interrupt_status")),
        ),
    )
    if commit:
        conn.commit()
    if not cursor.rowcount and (task.get("_new_dispatch") or task.get("_interrupt_status")):
        return None
    result = get_agent_task(conn, task_id)
    return result if result and result["session_id"] == _meme_text(task.get("session_id")) else None


def get_agent_task(conn: sqlite3.Connection, task_id: Any) -> dict[str, Any] | None:
    """按编号取一条任务（没有就是 ``None``）。"""

    key = _meme_text(task_id)
    if not key:
        return None
    row = conn.execute(
        "SELECT * FROM agent_tasks WHERE task_id = ?", (key,)
    ).fetchone()
    return _agent_task_row(row) if row is not None else None


def list_agent_tasks(
    conn: sqlite3.Connection,
    *,
    session_ids: tuple[str, ...] | None = None,
    session_id: Any = "",
    status: Any = "",
    chain_root: str = "",
    work_center: bool = False,
    limit: Any = 20,
) -> list[dict[str, Any]]:
    """按时间倒序取任务（可只取某个会话 / 某个状态）。"""

    sql = "SELECT * FROM agent_tasks WHERE 1 = 1"
    params: list[Any] = []
    if session_ids is not None:
        if not session_ids:
            return []
        sql += ' AND session_id IN (' + ','.join('?' for _ in session_ids) + ')'
        params.extend(session_ids)
    key = _meme_text(session_id)
    if key:
        sql += " AND session_id = ?"
        params.append(key)
    if chain_root:
        sql += " AND (task_id = ? OR CASE WHEN json_valid(checkpoint_json) THEN json_extract(checkpoint_json, '$.chain_root_id') END = ?)"
        params.extend([chain_root, chain_root])
    wanted = _meme_text(status)
    if wanted:
        sql += " AND status = ?"
        params.append(wanted)
    if work_center:
        # Scope before grouping. Never truncate a live plan or split it at the history boundary.
        sql = ("WITH scoped AS (SELECT rowid AS seq, *, COALESCE(CASE WHEN json_valid(checkpoint_json)"
               " THEN json_extract(checkpoint_json,'$.plan.id') END,task_id) AS batch FROM ("
               + sql.replace('SELECT *', 'SELECT rowid, *', 1) + ")), visible AS ("
               "SELECT batch FROM scoped WHERE status NOT IN ('succeeded','failed','cancelled','budget_exhausted')"
               " UNION SELECT batch FROM (SELECT batch FROM scoped ORDER BY created_at DESC, seq DESC LIMIT ?))"
               " SELECT * FROM scoped WHERE batch IN visible ORDER BY created_at DESC, seq DESC")
    else:
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    params.append(max(1, min(200, _meme_int(limit, 20))))
    return [_agent_task_row(row) for row in conn.execute(sql, params).fetchall()]


def unfinished_agent_tasks(conn: sqlite3.Connection, *, limit: Any = 50, active_after: str | None = None) -> list[dict[str, Any]]:
    """启动收尾只分页读取活跃任务，不让大量持久等待挤掉待收尾记录。"""
    if active_after is not None:
        rows = conn.execute(
            "SELECT * FROM agent_tasks WHERE status IN ('queued','running') AND task_id > ?"
            " ORDER BY task_id LIMIT ?", (active_after, max(1, min(500, _meme_int(limit, 50)))),
        )
        return [_agent_task_row(row) for row in rows]

    rows = conn.execute(
        "SELECT * FROM agent_tasks WHERE status NOT IN ('succeeded', 'failed', 'cancelled')"
        " ORDER BY created_at ASC LIMIT ?",
        (max(1, min(500, _meme_int(limit, 50))),),
    ).fetchall()
    return [_agent_task_row(row) for row in rows]


def insert_agent_artifact(
    conn: sqlite3.Connection, artifact: Mapping[str, Any]
) -> dict[str, Any] | None:
    """登记一份产物（按 ``artifact_id`` 幂等：重复登记只补空字段）。"""

    artifact_id = _meme_text(artifact.get("artifact_id"))
    if not artifact_id:
        return None
    row = dict(artifact)
    conn.execute(
        "INSERT INTO agent_artifacts (artifact_id, task_id, session_id, name, path, mime,"
        " size_bytes, created_at, expires_at, sent_at, sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(artifact_id) DO UPDATE SET"
        " name = CASE WHEN agent_artifacts.name = '' THEN excluded.name ELSE agent_artifacts.name END,"
        " path = CASE WHEN agent_artifacts.path = '' THEN excluded.path ELSE agent_artifacts.path END,"
        " mime = CASE WHEN agent_artifacts.mime = '' THEN excluded.mime ELSE agent_artifacts.mime END,"
        " size_bytes = CASE WHEN agent_artifacts.size_bytes = 0"
        " THEN excluded.size_bytes ELSE agent_artifacts.size_bytes END,"
        " expires_at = CASE WHEN agent_artifacts.expires_at = 0"
        " THEN excluded.expires_at ELSE agent_artifacts.expires_at END,"
        " sha256 = CASE WHEN agent_artifacts.sha256 = '' THEN excluded.sha256 ELSE agent_artifacts.sha256 END"
        " WHERE agent_artifacts.task_id = excluded.task_id AND agent_artifacts.session_id = excluded.session_id"
        " AND (agent_artifacts.path = '' OR agent_artifacts.path = excluded.path)",
        (
            artifact_id,
            _meme_text(row.get("task_id")),
            _meme_text(row.get("session_id")),
            _meme_text(row.get("name")),
            _meme_text(row.get("path")),
            _meme_text(row.get("mime")),
            max(0, _meme_int(row.get("size_bytes"), 0)),
            _now_or(row.get("created_at")),
            _now_or(row.get("expires_at")),
            _now_or(row.get("sent_at")),
            _meme_text(row.get("sha256")),
        ),
    )
    conn.commit()
    return get_agent_artifact(conn, artifact_id)


def get_agent_artifact(conn: sqlite3.Connection, artifact_id: Any) -> dict[str, Any] | None:
    key = _meme_text(artifact_id)
    if not key:
        return None
    row = conn.execute(
        "SELECT * FROM agent_artifacts WHERE artifact_id = ?", (key,)
    ).fetchone()
    return dict(row) if row is not None else None


def list_agent_artifacts(
    conn: sqlite3.Connection,
    *,
    task_id: Any = "",
    session_ids: tuple[str, ...] | None = None,
    session_id: Any = "",
    limit: Any = 20,
    name_or_id: str = '',
) -> list[dict[str, Any]]:
    """按时间倒序取产物（可只取某次任务 / 某个会话的）。"""

    sql = "SELECT * FROM agent_artifacts WHERE 1 = 1"
    params: list[Any] = []
    if session_ids is not None:
        if not session_ids:
            return []
        sql += ' AND session_id IN (' + ','.join('?' for _ in session_ids) + ')'
        params.extend(session_ids)
    if name_or_id:
        # Resolve ownership and ambiguity across history, not just the newest page.
        sql += " AND (name = ? OR artifact_id = ?)"
        params.extend((name_or_id, name_or_id))
    key = _meme_text(task_id)
    if key:
        sql += " AND task_id = ?"
        params.append(key)
    session = _meme_text(session_id)
    if session:
        sql += " AND session_id = ?"
        params.append(session)
    sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    params.append(max(1, min(200, _meme_int(limit, 20))))
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def mark_agent_artifact_sent(
    conn: sqlite3.Connection, artifact_id: Any, *, now: Any = 0.0
) -> dict[str, Any] | None:
    """记"这份产物真的发出去了"（时间只记第一次）。"""

    key = _meme_text(artifact_id)
    if not key:
        return None
    conn.execute(
        "UPDATE agent_artifacts SET sent_at = CASE WHEN sent_at <= 0 THEN ? ELSE sent_at END"
        " WHERE artifact_id = ?",
        (_now_or(now), key),
    )
    conn.commit()
    return get_agent_artifact(conn, key)


def prune_agent_artifacts(
    conn: sqlite3.Connection, *, before: Any, only_sent: bool = True
) -> list[dict[str, Any]]:
    """删掉过期的产物台账行，返回被删的那些（调用方拿它去删磁盘文件）。

    ``only_sent=True``（默认）只删**已经发出去**的：还没发的留着，别把用户还没看到的
    东西偷偷清掉。``before<=0`` 表示"不过期"，一条都不删。
    """

    stamp = _now_or(before)
    if stamp <= 0:
        return []
    sql = "SELECT * FROM agent_artifacts WHERE expires_at > 0 AND expires_at <= ?"
    params: list[Any] = [stamp]
    if only_sent:
        sql += " AND sent_at > 0"
    rows = [dict(row) for row in conn.execute(sql, params).fetchall()]
    if rows:
        conn.executemany(
            "DELETE FROM agent_artifacts WHERE artifact_id = ?",
            [(row.get("artifact_id"),) for row in rows],
        )
        conn.commit()
    return rows


CONFIG_INDEX_QUEUE_COLUMNS = (
    "id",
    "kind",
    "target_id",
    "scope_id",
    "input_hash",
    "source_revision",
    "status",
    "attempts",
    "next_attempt_at",
    "lease_owner",
    "lease_token",
    "lease_expires_at",
    "result_json",
    "error_code",
    "created_at",
    "updated_at",
)


CONFIG_INDEX_QUEUE_UNIQUE_COLUMNS = ("kind", "target_id", "input_hash")


CONFIG_INDEX_QUEUE_STATUSES = (
    "pending",
    "leased",
    "ready",
    "done",
    "failed",
    "stale",
    "cancelled",
)


CONFIG_INDEX_QUEUE_DEFAULT_STATUS = "pending"


CONFIG_INDEX_QUEUE_LIVE_STATUSES = ("pending", "leased", "ready")


CONFIG_INDEX_QUEUE_TERMINAL_STATUSES = ("done", "failed", "stale", "cancelled")


CONFIG_INDEX_QUEUE_MAX_BACKOFF = 60.0


CONFIG_INDEX_QUEUE_DEFAULT_LEASE_SECONDS = 120.0


CONFIG_INDEX_COMPLETE_READY = "ready"


CONFIG_INDEX_COMPLETE_SUPERSEDED = "superseded"


CONFIG_INDEX_COMPLETE_LEASE_LOST = "lease_lost"


_CONFIG_INDEX_QUEUE_DDL = f"""
CREATE TABLE IF NOT EXISTS config_index_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    -- 处理器类型（core/config_index_queue.py 的处理器表按它派发；'' 一律拒收）
    kind TEXT NOT NULL,
    -- 目标身份文本（动作索引里就是 "core::say" 这种 (命名空间, 动作 id) 身份）
    target_id TEXT NOT NULL,
    -- 配置 / 世界身份：按作用域清空与计数用（'' = 不分组）
    scope_id TEXT NOT NULL DEFAULT '',
    -- 输入指纹：**只含本处理器需要的字段**，由调用方算好传进来（绝不写密钥）
    input_hash TEXT NOT NULL,
    source_revision TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '{CONFIG_INDEX_QUEUE_DEFAULT_STATUS}',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    lease_owner TEXT NOT NULL DEFAULT '',
    lease_token TEXT NOT NULL DEFAULT '',
    lease_expires_at REAL NOT NULL DEFAULT 0,
    -- 只放"允许回写的派生字段"（JSON 对象文本），不落原始配置、不落密钥
    result_json TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    UNIQUE (kind, target_id, input_hash)
);
-- 取 due 行就是按 (kind, status, next_attempt_at, id) 升序扫的，这条索引照那个查询建
CREATE INDEX IF NOT EXISTS idx_config_index_queue_due
    ON config_index_queue (kind, status, next_attempt_at, id);
-- 同一个目标的历史行 / 有没有更新的行（过期结果丢弃要按它查）
CREATE INDEX IF NOT EXISTS idx_config_index_queue_target
    ON config_index_queue (kind, target_id, id);
-- 按作用域清空 / 计数
CREATE INDEX IF NOT EXISTS idx_config_index_queue_scope
    ON config_index_queue (scope_id, status);
"""


def _migrate_config_index_queue(conn: sqlite3.Connection) -> None:
    """建 ``config_index_queue`` 表与三条索引（可重复调用）。

    空库、没有这张表的旧库、已经迁移过的库都能跑，既有数据一行不动；失败整体回滚
    （旧库保持可用）后把异常抛出去，不静默降级。**只建表，不往里写任何数据。**
    """

    _run_ddl(conn, _CONFIG_INDEX_QUEUE_DDL)


def _config_index_text(value: Any) -> str:
    """身份列的文本归一：``None`` 当空串，两端空白去掉（写入与查询同一套）。"""

    return str(value or "").strip()


def _config_index_row(row: Any) -> dict[str, Any] | None:
    """``config_index_queue`` 一行 → dict（列名与 DDL 一致，数值列强转回数）。"""

    if row is None:
        return None
    item = dict(row)
    item["id"] = _int_or(item.get("id"), 0)
    item["kind"] = str(item.get("kind") or "")
    item["target_id"] = str(item.get("target_id") or "")
    item["scope_id"] = str(item.get("scope_id") or "")
    item["input_hash"] = str(item.get("input_hash") or "")
    item["source_revision"] = str(item.get("source_revision") or "")
    item["status"] = str(item.get("status") or "")
    item["attempts"] = _int_or(item.get("attempts"), 0)
    item["next_attempt_at"] = _float_or(item.get("next_attempt_at"), 0.0)
    item["lease_owner"] = str(item.get("lease_owner") or "")
    item["lease_token"] = str(item.get("lease_token") or "")
    item["lease_expires_at"] = _float_or(item.get("lease_expires_at"), 0.0)
    item["result_json"] = str(item.get("result_json") or "")
    item["error_code"] = str(item.get("error_code") or "")
    item["created_at"] = _float_or(item.get("created_at"), 0.0)
    item["updated_at"] = _float_or(item.get("updated_at"), 0.0)
    return item


def enqueue_config_index(
    conn: sqlite3.Connection,
    *,
    kind: str,
    target_id: str,
    input_hash: str,
    scope_id: str = "",
    source_revision: str = "",
    now: float = 0.0,
    force: bool = False,
) -> bool:
    """入队一行整理作业：**True = 这次真的入队**（新插一行，或把死行拉起来）。

    ``force=True`` 是**强制重算**（P0-2）：把 ``ready`` / ``done`` 的行也拉回 ``pending``
    重跑一遍——用户点"重建"时得真的重建，不能只是回一句"重复跳过"。只用于显式请求；
    自动入队永远走默认（幂等）。

    幂等键是唯一键三列 ``(kind, target_id, input_hash)``：同一份输入重复入队**不产生
    第二行**。冲突时按旧行的 ``status`` 分两种处置：

    * ``failed`` / ``stale`` / ``cancelled`` = **死行，可复活**：同一份输入再入队一次就
      把这行拉回 ``pending``，``attempts`` 归零、``next_attempt_at`` 设成立即可取、
      清掉租约与上次的结果与错误码（新作业不该继承旧结果）；这是"供应商短暂故障烧光
      重试次数""目标被误禁用过""迟到结果被丢弃"的唯一出路。
    * ``pending`` / ``leased`` / ``ready`` / ``done`` = **一行不动**（幂等语义）：重复入队
      不会把正在跑的作业打断、不会把已经算好等落配置的结果清掉、也不会把做过的事再做一遍。
      定义**改了**就是另一个指纹、另起一行——新行做完之前旧行的结果落不下去（见
      :func:`complete_config_index` 与 :func:`has_newer_config_index`）。

    认不出（返回 False，一行不动、不抛）的情形：``kind`` / ``target_id`` / ``input_hash``
    去空白后为空（没有身份就说不清这行属于谁、也算不出指纹）。

    ``scope_id`` / ``source_revision`` 只跟着行存，**不参与幂等键**；``now`` 由调用方传
    （库里不自己取时钟，和邻近写函数一致）：新行的三个时间列都是它，也就是"入队即可取"。
    """

    handler = _config_index_text(kind)
    target = _config_index_text(target_id)
    digest = _config_index_text(input_hash)
    if not handler or not target or not digest:
        return False
    stamp = _float_or(now, 0.0)
    cursor = conn.execute(
        "INSERT INTO config_index_queue (kind, target_id, scope_id, input_hash,"
        " source_revision, status, attempts, next_attempt_at, lease_owner, lease_token,"
        " lease_expires_at, result_json, error_code, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 0, ?, '', '', 0, '', '', ?, ?)"
        " ON CONFLICT (kind, target_id, input_hash) DO UPDATE SET"
        " status = excluded.status,"
        " attempts = 0,"
        " next_attempt_at = excluded.next_attempt_at,"
        " scope_id = excluded.scope_id,"
        " source_revision = excluded.source_revision,"
        " lease_owner = '',"
        " lease_token = '',"
        " lease_expires_at = 0,"
        " result_json = '',"
        " error_code = '',"
        " updated_at = excluded.updated_at"
        " WHERE config_index_queue.status IN ('failed', 'stale', 'cancelled')"
        + (" OR ? = 1" if force else ""),
        (
            handler,
            target,
            str(scope_id or ""),
            digest,
            str(source_revision or ""),
            CONFIG_INDEX_QUEUE_DEFAULT_STATUS,
            stamp,
            stamp,
            stamp,
            *((1,) if force else ()),
        ),
    )
    conn.commit()
    return bool(cursor.rowcount)


def claim_config_index_due(
    conn: sqlite3.Connection,
    *,
    kind: str,
    owner: str,
    token: str,
    now: float = 0.0,
    limit: int = 8,
    lease_seconds: float = CONFIG_INDEX_QUEUE_DEFAULT_LEASE_SECONDS,
) -> list[dict[str, Any]]:
    """按类型租一批 due 行（``status='pending'`` 且 ``next_attempt_at <= now``）。

    三步，顺序有意义：

    1. **回收过期租约**（同类型）：``status='leased'`` 且 ``lease_expires_at`` 已经过去的行
       拉回 ``pending``。这是"worker 中途死掉 / 进程重启"的自愈路径；``attempts`` **不再加**
       ——那是"没干成"的计数，进程死掉不该算供应商的账。
    2. **原子认领**：一条 UPDATE 把选中的行标成 ``leased``、写上 ``lease_owner`` /
       ``lease_token`` / ``lease_expires_at``，并 ``attempts + 1``。用一条语句做，是因为
       "先查再改"在两个 worker 之间会双领。
    3. **按令牌取回**：``SELECT ... WHERE lease_token = ?``——只有自己这条令牌的行才是
       这次领到的，别的 worker 领走的行不会被误读。

    返回 ``[]``（不抛）的情形：``kind`` / ``owner`` / ``token`` 有一个是空的
    （没有身份就没法安全地租，宁可什么都不做）。``limit <= 0`` 按 8 算（上限 1000）；
    ``lease_seconds <= 0`` 按 :data:`CONFIG_INDEX_QUEUE_DEFAULT_LEASE_SECONDS` 算。
    """

    handler = _config_index_text(kind)
    who = _config_index_text(owner)
    mark = _config_index_text(token)
    if not handler or not who or not mark:
        return []
    stamp = _float_or(now, 0.0)
    wanted = _int_or(limit, 0)
    if wanted <= 0:
        wanted = 8
    wanted = min(wanted, 1000)
    lease = _float_or(lease_seconds, 0.0)
    if lease <= 0.0:
        lease = CONFIG_INDEX_QUEUE_DEFAULT_LEASE_SECONDS
    # 1) 过期租约回收
    conn.execute(
        "UPDATE config_index_queue SET status = ?, lease_owner = '', lease_token = '',"
        " lease_expires_at = 0, updated_at = ?"
        " WHERE kind = ? AND status = 'leased' AND lease_expires_at > 0"
        " AND lease_expires_at <= ?",
        (CONFIG_INDEX_QUEUE_DEFAULT_STATUS, stamp, handler, stamp),
    )
    # 2) 原子认领
    conn.execute(
        "UPDATE config_index_queue SET status = 'leased', lease_owner = ?, lease_token = ?,"
        " lease_expires_at = ?, attempts = attempts + 1, updated_at = ?"
        " WHERE id IN (SELECT id FROM config_index_queue"
        "   WHERE kind = ? AND status = ? AND next_attempt_at <= ?"
        "   ORDER BY id LIMIT ?)",
        (
            who,
            mark,
            stamp + lease,
            stamp,
            handler,
            CONFIG_INDEX_QUEUE_DEFAULT_STATUS,
            stamp,
            wanted,
        ),
    )
    rows = conn.execute(
        "SELECT * FROM config_index_queue WHERE kind = ? AND status = 'leased'"
        " AND lease_token = ? ORDER BY id",
        (handler, mark),
    ).fetchall()
    conn.commit()
    return [item for item in (_config_index_row(row) for row in rows) if item is not None]


def mark_config_index(
    conn: sqlite3.Connection,
    row_id: int,
    *,
    status: str,
    now: float = 0.0,
    attempts: int | None = None,
    next_attempt_at: float | None = None,
    error_code: str | None = None,
) -> bool:
    """改一行作业的状态（**不带租约校验**的通用写入口）。

    ``done`` = 结果已经落进配置；``ready`` = 结果算好了等上层落；``pending`` = 还有重试机会；
    ``failed`` = 重试用尽；``stale`` = 迟到结果被丢弃；``cancelled`` = 目标删除 / 禁用。

    * ``attempts`` / ``next_attempt_at`` / ``error_code`` 给 ``None`` 就**保持原值**
      （标 ``done`` 时不该把重试计数或上次的错误擦掉，那是排查线索）；
    * 状态白名单外、``row_id`` 认不出、行不存在都是 ``False``（不抛异常，和邻近写函数一个规矩）；
    * 走这条路径**不清租约**——要交还租约请用 :func:`release_config_index_lease`，
      要按令牌写回请用 :func:`complete_config_index` / :func:`fail_config_index`。

    这是给"人工重试 / 恢复 / 运维脚本 / 测试"用的；正常 worker 路径请走带令牌的那两个。
    """

    wanted = _config_index_text(status)
    if wanted not in CONFIG_INDEX_QUEUE_STATUSES:
        return False
    ident = _int_or(row_id, 0)
    if ident <= 0:
        return False
    sql = "UPDATE config_index_queue SET status = ?, updated_at = ?"
    args: list[Any] = [wanted, _float_or(now, 0.0)]
    if attempts is not None:
        sql += ", attempts = ?"
        args.append(max(_int_or(attempts, 0), 0))
    if next_attempt_at is not None:
        sql += ", next_attempt_at = ?"
        args.append(_float_or(next_attempt_at, 0.0))
    if error_code is not None:
        sql += ", error_code = ?"
        args.append(str(error_code or ""))
    sql += " WHERE id = ?"
    args.append(ident)
    cursor = conn.execute(sql, tuple(args))
    conn.commit()
    return bool(cursor.rowcount)


def release_config_index_lease(
    conn: sqlite3.Connection,
    row_id: int,
    *,
    lease_token: str,
    now: float = 0.0,
    next_attempt_at: float | None = None,
    attempts: int | None = None,
    error_code: str | None = None,
) -> bool:
    """把一行**自己租着**的作业交还成 ``pending``（带令牌校验，交不了回 ``False``）。

    什么时候用：这个 kind 现在没有可用处理器、或者调用方主动放弃这一轮（预算用完）。
    跟 :func:`fail_config_index` 的区别是"这不算失败"：默认**不动** ``attempts``
    （需要抵掉认领时那次 ``+1`` 就显式传 ``attempts``），``next_attempt_at`` 不给就保持原值。

    ``lease_token`` 对不上（行已经被回收给别人）时什么都不做：交还一个不属于自己的租约
    等于把别人的活抢回来重做。
    """

    ident = _int_or(row_id, 0)
    mark = _config_index_text(lease_token)
    if ident <= 0 or not mark:
        return False
    sql = (
        "UPDATE config_index_queue SET status = ?, lease_owner = '', lease_token = '',"
        " lease_expires_at = 0, updated_at = ?"
    )
    args: list[Any] = [CONFIG_INDEX_QUEUE_DEFAULT_STATUS, _float_or(now, 0.0)]
    if next_attempt_at is not None:
        sql += ", next_attempt_at = ?"
        args.append(_float_or(next_attempt_at, 0.0))
    if attempts is not None:
        sql += ", attempts = ?"
        args.append(max(_int_or(attempts, 0), 0))
    if error_code is not None:
        sql += ", error_code = ?"
        args.append(str(error_code or ""))
    sql += " WHERE id = ? AND status = 'leased' AND lease_token = ?"
    args.extend([ident, mark])
    cursor = conn.execute(sql, tuple(args))
    conn.commit()
    return bool(cursor.rowcount)


def complete_config_index(
    conn: sqlite3.Connection,
    row_id: int,
    *,
    lease_token: str,
    result_json: str = "",
    now: float = 0.0,
) -> str:
    """把算好的结果写进 ``result_json`` 并标 ``ready``（**带令牌 + 过期结果丢弃**）。

    返回原因码（不抛）：

    * :data:`CONFIG_INDEX_COMPLETE_READY`：真的写进去了（行是 ``leased``、令牌对得上、
      而且**没有更新的活跃行**）；
    * :data:`CONFIG_INDEX_COMPLETE_SUPERSEDED`：同一个 ``(kind, target_id)`` 已经有一行
      ``id`` 更大、状态还在 ``pending`` / ``leased`` / ``ready`` 的作业——说明定义又改过
      （或者另一次整理已经算好了更新的结果）。**这份迟到结果被丢弃**，调用方应把它标
      ``stale``（本函数不动状态，让调用方决定怎么记账）；
    * :data:`CONFIG_INDEX_COMPLETE_LEASE_LOST`：行不是 ``leased``、或者令牌对不上
      （租约被回收给了别人），同样什么都不写。

    ``result_json`` 由调用方保证"只含允许回写的派生字段"（A4 的处理器在
    ``core/config_index_queue.py`` 里过滤完再传进来）；库层只当它是文本，不解析、不校验
    ——库层不认识配置模型，硬校验只会把口径复制到两处。
    """

    ident = _int_or(row_id, 0)
    mark = _config_index_text(lease_token)
    if ident <= 0 or not mark:
        return CONFIG_INDEX_COMPLETE_LEASE_LOST
    stamp = _float_or(now, 0.0)
    cursor = conn.execute(
        "UPDATE config_index_queue SET status = 'ready', result_json = ?, error_code = '',"
        " lease_owner = '', lease_token = '', lease_expires_at = 0, updated_at = ?"
        " WHERE id = ? AND status = 'leased' AND lease_token = ?"
        " AND NOT EXISTS (SELECT 1 FROM config_index_queue AS newer"
        "   WHERE newer.kind = config_index_queue.kind"
        "     AND newer.target_id = config_index_queue.target_id"
        "     AND newer.id > config_index_queue.id"
        "     AND newer.status IN ('pending', 'leased', 'ready'))",
        (str(result_json or ""), stamp, ident, mark),
    )
    conn.commit()
    if cursor.rowcount:
        return CONFIG_INDEX_COMPLETE_READY
    row = conn.execute(
        "SELECT status, lease_token FROM config_index_queue WHERE id = ?", (ident,)
    ).fetchone()
    if row is not None and str(row["status"]) == "leased" and str(row["lease_token"]) == mark:
        return CONFIG_INDEX_COMPLETE_SUPERSEDED
    return CONFIG_INDEX_COMPLETE_LEASE_LOST


def fail_config_index(
    conn: sqlite3.Connection,
    row_id: int,
    *,
    lease_token: str,
    error_code: str = "provider_error",
    attempts: int | None = None,
    next_attempt_at: float | None = None,
    terminal: bool = False,
    now: float = 0.0,
) -> bool:
    """记一次失败：``terminal=True`` 标 ``failed``，否则退回 ``pending`` 等退避后重试。

    带令牌校验（令牌对不上回 ``False``，一个字不写）。``attempts`` / ``next_attempt_at``
    不给就保持原值——认领时已经 ``+1`` 过一次，退避时间由调用方按 ``attempts`` 算好传进来
    （退避公式在 ``core/config_index_queue.py``，库层不掺和策略）。
    """

    ident = _int_or(row_id, 0)
    mark = _config_index_text(lease_token)
    if ident <= 0 or not mark:
        return False
    sql = (
        "UPDATE config_index_queue SET status = ?, error_code = ?, lease_owner = '',"
        " lease_token = '', lease_expires_at = 0, updated_at = ?"
    )
    args: list[Any] = [
        "failed" if terminal else CONFIG_INDEX_QUEUE_DEFAULT_STATUS,
        str(error_code or ""),
        _float_or(now, 0.0),
    ]
    if attempts is not None:
        sql += ", attempts = ?"
        args.append(max(_int_or(attempts, 0), 0))
    if next_attempt_at is not None:
        sql += ", next_attempt_at = ?"
        args.append(_float_or(next_attempt_at, 0.0))
    sql += " WHERE id = ? AND status = 'leased' AND lease_token = ?"
    args.extend([ident, mark])
    cursor = conn.execute(sql, tuple(args))
    conn.commit()
    return bool(cursor.rowcount)


def has_newer_config_index(conn: sqlite3.Connection, row_id: int) -> bool:
    """这一行后面还有没有更新的活跃作业（``pending`` / ``leased`` / ``ready``）。

    True = 这一行是**过期作业**：它的结果不该落进配置（定义改过，或者更新的结果已经在等）。
    ``row_id`` 认不出 / 行不存在一律回 ``False``（"没有更新的"是安全默认：不冤枉正常作业）。
    """

    ident = _int_or(row_id, 0)
    if ident <= 0:
        return False
    row = conn.execute(
        "SELECT kind, target_id FROM config_index_queue WHERE id = ?", (ident,)
    ).fetchone()
    if row is None:
        return False
    found = conn.execute(
        "SELECT 1 FROM config_index_queue WHERE kind = ? AND target_id = ? AND id > ?"
        " AND status IN ('pending', 'leased', 'ready') LIMIT 1",
        (str(row["kind"]), str(row["target_id"]), ident),
    ).fetchone()
    return found is not None


def apply_config_index_result(
    conn: sqlite3.Connection, row_id: int, *, now: float = 0.0
) -> dict[str, Any] | None:
    """把一行 ``ready`` 的结果**原子地**翻成 ``done`` 并返回这一行（拿不到回 ``None``）。

    上层（A5）拿着返回值里的 ``result_json`` 落进世界配置，然后再调一次这个函数——
    第二次会拿到 ``None``（已经不是 ``ready`` 了），于是"同一份结果落两遍"天然不可能。

    两种"不给"的情形：

    * 行不是 ``ready``（还在排队 / 已经被别人 apply 过 / 已经作废）；
    * 这一行是**过期结果**（后面有更新的活跃作业）→ 顺手把它标成 ``stale``，不返回内容。
    """

    ident = _int_or(row_id, 0)
    if ident <= 0:
        return None
    stamp = _float_or(now, 0.0)
    row = conn.execute("SELECT * FROM config_index_queue WHERE id = ?", (ident,)).fetchone()
    if row is None:
        return None
    item = _config_index_row(row)
    if item is None or item.get("status") != "ready":
        return None
    if has_newer_config_index(conn, ident):
        mark_config_index(conn, ident, status="stale", now=stamp)
        return None
    cursor = conn.execute(
        "UPDATE config_index_queue SET status = 'done', updated_at = ?"
        " WHERE id = ? AND status = 'ready'",
        (stamp, ident),
    )
    conn.commit()
    if not cursor.rowcount:
        return None
    item["status"] = "done"
    item["updated_at"] = stamp
    return item


def invalidate_config_index(
    conn: sqlite3.Connection,
    *,
    kind: str = "",
    target_id: str = "",
    target_ids: Any = (),
    now: float = 0.0,
) -> int:
    """目标**删除 / 禁用**时立即作废它的作业：活跃行标 ``cancelled``、清结果、清租约。

    为什么不是删行：``cancelled`` 是一条**可查的事实**（"这条为什么没有派生信息"），删掉就
    只剩"从来没有过"；而幂等键还在，同指纹重新入队时会走 :func:`enqueue_config_index` 的
    死行复活分支。``result_json`` 一定要清——已经算好、还没落配置的结果如果留着，
    删除动作之后它还会被 :func:`apply_config_index_result` 落下去。

    过滤条件：``kind`` 给了就限类型；``target_id`` / ``target_ids`` 至少给一个（都不给
    **直接返回 0**，防止一句空调用把整张表作废——要清全表请用 :func:`clear_config_index`）。
    返回被作废的行数。
    """

    handler = _config_index_text(kind)
    targets = [item for item in ([target_id] if _config_index_text(target_id) else [])]
    if isinstance(target_ids, str):
        targets.extend(
            item for item in [_config_index_text(target_ids)] if item
        )
    else:
        try:
            targets.extend(
                _config_index_text(item) for item in (target_ids or ()) if _config_index_text(item)
            )
        except TypeError:
            pass
    targets = list(dict.fromkeys(targets))
    if not targets:
        return 0
    placeholders = ", ".join("?" for _ in targets)
    sql = (
        "UPDATE config_index_queue SET status = 'cancelled', result_json = '',"
        " lease_owner = '', lease_token = '', lease_expires_at = 0, error_code = '',"
        " updated_at = ? WHERE target_id IN (" + placeholders + ")"
        " AND status IN ('pending', 'leased', 'ready')"
    )
    args: list[Any] = [_float_or(now, 0.0), *targets]
    if handler:
        sql += " AND kind = ?"
        args.append(handler)
    cursor = conn.execute(sql, tuple(args))
    conn.commit()
    return int(cursor.rowcount or 0)


def recover_config_index_leases(
    conn: sqlite3.Connection, *, kind: str = "", now: float = 0.0, force: bool = False
) -> int:
    """把 ``leased`` 的行收回成 ``pending``（**重启可恢复**），返回回收条数。

    * ``force=False``（默认）：只收 ``lease_expires_at`` 已经过去的行——多 worker 下
      抢别人的活是错的；
    * ``force=True``：收**所有** ``leased`` 行。单进程插件启动时用这一档：那些租约一定是
      上一个已经死掉的进程留下的，等过期只是白白晚一会儿。多 worker 场景**不要**用它。

    回收**不动** ``attempts``（进程死掉不是供应商的账）；``kind`` 给了就只收那一类。
    """

    stamp = _float_or(now, 0.0)
    sql = (
        "UPDATE config_index_queue SET status = ?, lease_owner = '', lease_token = '',"
        " lease_expires_at = 0, next_attempt_at = ?, updated_at = ?"
        " WHERE status = 'leased'"
    )
    args: list[Any] = [CONFIG_INDEX_QUEUE_DEFAULT_STATUS, stamp, stamp]
    handler = _config_index_text(kind)
    if handler:
        sql += " AND kind = ?"
        args.append(handler)
    if not force:
        sql += " AND lease_expires_at > 0 AND lease_expires_at <= ?"
        args.append(stamp)
    cursor = conn.execute(sql, tuple(args))
    conn.commit()
    return int(cursor.rowcount or 0)


def count_config_index(
    conn: sqlite3.Connection, *, kind: str = "", status: str = "pending", scope_id: Any = None
) -> int:
    """数某一类 / 某一状态还有多少行；``status`` 给空串 = 不分状态全数。

    ``scope_id`` 不给（``None``）或空串 = 所有作用域。
    """

    sql = "SELECT COUNT(*) FROM config_index_queue WHERE 1 = 1"
    args: list[Any] = []
    handler = _config_index_text(kind)
    if handler:
        sql += " AND kind = ?"
        args.append(handler)
    wanted = _config_index_text(status)
    if wanted:
        sql += " AND status = ?"
        args.append(wanted)
    scope = _config_index_text(scope_id)
    if scope:
        sql += " AND scope_id = ?"
        args.append(scope)
    return int(conn.execute(sql, tuple(args)).fetchone()[0] or 0)


def list_config_index_rows(
    conn: sqlite3.Connection,
    *,
    kind: str = "",
    target_id: str = "",
    statuses: Any = (),
    scope_id: Any = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """按条件列出行（``id`` 升序，最多 ``limit`` 条，``limit <= 0`` 按 100 算、上限 1000）。

    任何一个过滤条件认不出（不是字符串 / 不在白名单）就当**不过滤**；行数据坏不改写、
    原样归一返回。空表回 ``[]``。
    """

    sql = "SELECT * FROM config_index_queue WHERE 1 = 1"
    args: list[Any] = []
    handler = _config_index_text(kind)
    if handler:
        sql += " AND kind = ?"
        args.append(handler)
    target = _config_index_text(target_id)
    if target:
        sql += " AND target_id = ?"
        args.append(target)
    scope = _config_index_text(scope_id)
    if scope:
        sql += " AND scope_id = ?"
        args.append(scope)
    try:
        wanted = [str(item) for item in (statuses or ()) if str(item) in CONFIG_INDEX_QUEUE_STATUSES]
    except TypeError:
        wanted = []
    if wanted:
        sql += " AND status IN (" + ", ".join("?" for _ in wanted) + ")"
        args.extend(wanted)
    wanted_limit = _int_or(limit, 0)
    if wanted_limit <= 0:
        wanted_limit = 100
    wanted_limit = min(wanted_limit, 1000)
    sql += " ORDER BY id LIMIT ?"
    args.append(wanted_limit)
    rows = conn.execute(sql, tuple(args)).fetchall()
    return [item for item in (_config_index_row(row) for row in rows) if item is not None]


def get_config_index_row(conn: sqlite3.Connection, row_id: int) -> dict[str, Any] | None:
    """按 id 取一行（认不出 / 没有回 ``None``）。"""

    ident = _int_or(row_id, 0)
    if ident <= 0:
        return None
    row = conn.execute("SELECT * FROM config_index_queue WHERE id = ?", (ident,)).fetchone()
    return _config_index_row(row)


def clear_config_index(conn: sqlite3.Connection, *, kind: str = "") -> int:
    """**删行**（所有状态），返回删掉的条数；``kind`` 给了就只删那一类。

    这是"清空重来"的运维入口（A4 的 ``clear``），跟 :func:`invalidate_config_index`
    的语义不同：那个是"作废但留痕"，这个是"不要了"。
    """

    handler = _config_index_text(kind)
    if handler:
        cursor = conn.execute("DELETE FROM config_index_queue WHERE kind = ?", (handler,))
    else:
        cursor = conn.execute("DELETE FROM config_index_queue")
    conn.commit()
    return int(cursor.rowcount or 0)


_KNOWLEDGE_CARD_DDL = """
CREATE TABLE IF NOT EXISTS knowledge_card (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    subject_key TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '[]',
    source_url TEXT NOT NULL DEFAULT '',
    source_title TEXT NOT NULL DEFAULT '',
    excerpt TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    last_used_at REAL NOT NULL DEFAULT 0,
    use_count INTEGER NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_subject
    ON knowledge_card (session_id, subject_key) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_knowledge_used
    ON knowledge_card (session_id, status, last_used_at);
"""


_KNOWLEDGE_CARD_COLUMNS: dict[str, str] = {
    "session_id": "TEXT NOT NULL DEFAULT ''",
    "subject": "TEXT NOT NULL DEFAULT ''",
    "subject_key": "TEXT NOT NULL DEFAULT ''",
    "summary": "TEXT NOT NULL DEFAULT ''",
    "keywords": "TEXT NOT NULL DEFAULT '[]'",
    "source_url": "TEXT NOT NULL DEFAULT ''",
    "source_title": "TEXT NOT NULL DEFAULT ''",
    "excerpt": "TEXT NOT NULL DEFAULT ''",
    "confidence": "REAL NOT NULL DEFAULT 0.5",
    "created_at": "REAL NOT NULL DEFAULT 0",
    "updated_at": "REAL NOT NULL DEFAULT 0",
    "last_used_at": "REAL NOT NULL DEFAULT 0",
    "use_count": "INTEGER NOT NULL DEFAULT 0",
    "expires_at": "REAL NOT NULL DEFAULT 0",
    "status": "TEXT NOT NULL DEFAULT 'active'",
}


KNOWLEDGE_CONFIDENCE_STEP = 0.15


KNOWLEDGE_CONFIDENCE_BASE = 0.5


def _migrate_knowledge_cards(conn: sqlite3.Connection) -> None:
    """建知识卡表与索引（可重复调用，只建表不写数据）。

    老库（没有这张表）启动时自动建；已经建过的库再跑一次什么都不变。半新不旧的表
    （有人手工建过缺列）按 ``PRAGMA table_info`` 补齐缺的列，既有行一个字段不动。
    """

    _run_ddl(conn, _KNOWLEDGE_CARD_DDL)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_card)")}
    for name, ddl in _KNOWLEDGE_CARD_COLUMNS.items():
        if columns and name not in columns:
            conn.execute(f"ALTER TABLE knowledge_card ADD COLUMN {name} {ddl}")
    conn.commit()


def _knowledge_card_row(row: Any) -> dict[str, Any] | None:
    """一行 → dict（``keywords`` 解成列表；数值字段统一成 float / int）。"""

    if row is None:
        return None
    item = dict(row)
    item["keywords"] = [str(word) for word in _json_list(item.get("keywords"))]
    item["id"] = int(item.get("id") or 0)
    item["confidence"] = float(item.get("confidence") or 0.0)
    item["created_at"] = float(item.get("created_at") or 0.0)
    item["updated_at"] = float(item.get("updated_at") or 0.0)
    item["last_used_at"] = float(item.get("last_used_at") or 0.0)
    item["expires_at"] = float(item.get("expires_at") or 0.0)
    item["use_count"] = int(item.get("use_count") or 0)
    return item


def _knowledge_subject_key(subject: Any) -> str:
    """``subject`` 的归一键；延迟 import，免得 ``db`` 把搜索那一串拖进来。"""

    from ..knowledge_card import subject_key  # noqa: PLC0415

    return subject_key(subject)


def upsert_knowledge_card(
    conn: sqlite3.Connection,
    *,
    session_id: Any,
    subject: Any,
    summary: Any,
    keywords: Any = (),
    source_url: Any = "",
    source_title: Any = "",
    excerpt: Any = "",
    confidence: Any = 0.0,
    expires_at: Any = 0.0,
    now: Any = 0.0,
    subject_key: Any = "",
) -> dict[str, Any] | None:
    """写一张知识卡：同一个 ``subject_key`` 已有 active 行就更新，否则新增。

    返回 ``{"action": "added"|"updated", "card_id": int, "confidence": float}``；
    参数不全（没有会话 / 没有 subject / 没有摘要）返回 ``None``，什么都不写。
    """

    session = str(session_id or "").strip()
    label = str(subject or "").strip()
    text = str(summary or "").strip()
    if not session or not label or not text:
        return None
    key = str(subject_key or "").strip() or _knowledge_subject_key(label)
    if not key:
        return None
    stamp = float(now or 0.0) or time.time()
    base = float(confidence or 0.0) or KNOWLEDGE_CONFIDENCE_BASE
    words = [str(word).strip() for word in (keywords or []) if str(word).strip()]
    payload = json.dumps(words, ensure_ascii=False)
    expiry = float(expires_at or 0.0)
    row = conn.execute(
        "SELECT id, confidence, expires_at FROM knowledge_card"
        " WHERE session_id = ? AND subject_key = ? AND status = 'active'",
        (session, key),
    ).fetchone()
    if row is not None:
        card_id = int(row["id"])
        raised = min(1.0, float(row["confidence"] or base) + KNOWLEDGE_CONFIDENCE_STEP)
        # 再查到时顺手续一次期：刚被用过的知识不该在同一天过期
        keep_expiry = expiry if expiry > 0 else float(row["expires_at"] or 0.0)
        conn.execute(
            "UPDATE knowledge_card SET summary = ?, excerpt = ?, keywords = ?,"
            " source_url = ?, source_title = ?, confidence = ?, updated_at = ?,"
            " expires_at = ? WHERE id = ?",
            (
                text,
                str(excerpt or ""),
                payload,
                str(source_url or ""),
                str(source_title or ""),
                raised,
                stamp,
                keep_expiry,
                card_id,
            ),
        )
        conn.commit()
        return {"action": "updated", "card_id": card_id, "confidence": raised}
    cursor = conn.execute(
        "INSERT INTO knowledge_card (session_id, subject, subject_key, summary,"
        " keywords, source_url, source_title, excerpt, confidence, created_at,"
        " updated_at, last_used_at, use_count, expires_at, status)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, 'active')",
        (
            session,
            label,
            key,
            text,
            payload,
            str(source_url or ""),
            str(source_title or ""),
            str(excerpt or ""),
            min(1.0, base),
            stamp,
            stamp,
            expiry,
        ),
    )
    conn.commit()
    return {
        "action": "added",
        "card_id": int(cursor.lastrowid or 0),
        "confidence": min(1.0, base),
    }


def find_knowledge_cards(
    conn: sqlite3.Connection,
    *,
    session_id: Any,
    keywords: Any = (),
    limit: int = 3,
    min_overlap: int = 2,
    now: Any = 0.0,
) -> list[dict[str, Any]]:
    """按关键词召回这个会话里还活着的知识卡（命中多的、最近用过的排前面）。

    ``min_overlap`` 是"至少同时命中几个关键词"：一个也算命中太松（"什么""意思"
    这种词几乎每句都有），默认要两个。过期（``expires_at`` 早于 ``now``）的不返回，
    ``expires_at = 0`` 表示永不过期。
    """

    session = str(session_id or "").strip()
    wanted = {
        str(word).strip().lower() for word in (keywords or []) if str(word).strip()
    }
    if not session or not wanted:
        return []
    stamp = float(now or 0.0) or time.time()
    floor = max(1, int(min_overlap or 1))
    rows = conn.execute(
        "SELECT * FROM knowledge_card WHERE session_id = ? AND status = 'active'"
        " AND (expires_at <= 0 OR expires_at > ?)",
        (session, stamp),
    ).fetchall()
    scored: list[tuple[int, float, float, dict[str, Any]]] = []
    for row in rows:
        card = _knowledge_card_row(row)
        if card is None:
            continue
        overlap = len(wanted & {word.lower() for word in card["keywords"]})
        if overlap < floor:
            continue
        scored.append((overlap, card["last_used_at"], card["updated_at"], card))
    scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    top = max(1, int(limit or 3))
    result: list[dict[str, Any]] = []
    for overlap, _used, _updated, card in scored[:top]:
        item = dict(card)
        item["overlap"] = overlap
        result.append(item)
    return result


def touch_knowledge_card(
    conn: sqlite3.Connection, card_id: Any, *, now: Any = 0.0
) -> bool:
    """记一次"被用到了"：``use_count + 1``、刷新 ``last_used_at``；内容一个字不改。"""

    try:
        target = int(card_id or 0)
    except (TypeError, ValueError):
        return False
    if target <= 0:
        return False
    stamp = float(now or 0.0) or time.time()
    cursor = conn.execute(
        "UPDATE knowledge_card SET use_count = use_count + 1, last_used_at = ?"
        " WHERE id = ?",
        (stamp, target),
    )
    conn.commit()
    return bool(cursor.rowcount)


def expire_knowledge_cards(conn: sqlite3.Connection, *, now: Any = 0.0) -> int:
    """把到期的卡标成 ``expired``（不删行），返回改了几条。"""

    stamp = float(now or 0.0) or time.time()
    cursor = conn.execute(
        "UPDATE knowledge_card SET status = 'expired'"
        " WHERE status = 'active' AND expires_at > 0 AND expires_at <= ?",
        (stamp,),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def list_knowledge_cards(
    conn: sqlite3.Connection, session_id: Any, *, include_expired: bool = False
) -> list[dict[str, Any]]:
    """列这个会话的知识卡（默认只看还活着的），新的在前。"""

    session = str(session_id or "").strip()
    if not session:
        return []
    sql = "SELECT * FROM knowledge_card WHERE session_id = ?"
    params: list[Any] = [session]
    if not include_expired:
        sql += " AND status = 'active'"
    sql += " ORDER BY updated_at DESC, id DESC"
    rows = conn.execute(sql, tuple(params)).fetchall()
    cards: list[dict[str, Any]] = []
    for row in rows:
        card = _knowledge_card_row(row)
        if card is not None:
            cards.append(card)
    return cards


class AgentKnowledgeRepository(RepoComponent):
    """Domain repository for agent_knowledge_repo."""

    def enqueue_config_index(self, **kwargs: Any) -> bool:
        """见模块级 :func:`enqueue_config_index`：True = 这次真的新入队一行（或复活死行）。"""

        with self._lock:
            self._ensure_open()
            return enqueue_config_index(self._conn, **kwargs)

    def save_vw_skill(self, row: Mapping[str, Any], *, insert_only: bool = False, parent=None) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return save_vw_skill(self._conn, row, insert_only=insert_only, parent=parent)

    def get_vw_skill(self, skill_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return get_vw_skill(self._conn, skill_id)

    def list_vw_skills(self, **kwargs: Any) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            return list_vw_skills(self._conn, **kwargs)

    def delete_vw_skill(self, skill_id: str) -> bool:
        with self._lock:
            self._ensure_open()
            return delete_vw_skill(self._conn, skill_id)

    def bump_vw_skills_usage(self, skill_ids: Any, *, now: float = 0.0) -> int:
        with self._lock:
            self._ensure_open()
            return bump_vw_skills_usage(self._conn, skill_ids, now=now)

    def save_capability_experience(self, row: Mapping[str, Any], *, expected=None) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return save_capability_experience(self._conn, row, expected=expected)

    def get_capability_experience(self, experience_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return get_capability_experience(self._conn, experience_id)

    def list_capability_experiences(self, **kwargs: Any) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            return list_capability_experiences(self._conn, **kwargs)

    def list_unfinished_tasks(self, **kwargs: Any) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            return list_unfinished_tasks(self._conn, **kwargs)

    def interrupt_running_tasks(self, *, now: Any = 0.0) -> int:
        with self._lock:
            self._ensure_open()
            return interrupt_running_tasks(self._conn, now=now)

    def save_task_question(self, row: Mapping[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return save_task_question(self._conn, row)

    def get_task_question(self, question_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return get_task_question(self._conn, question_id)

    def list_open_questions(self, **kwargs: Any) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            return list_open_questions(self._conn, **kwargs)

    def consume_task_question(self, question_id: str, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return consume_task_question(self._conn, question_id, **kwargs)

    def expire_task_question(self, question_id: str, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return expire_task_question(self._conn, question_id, **kwargs)

    def claim_waiting_task(self, task_id: str, revision: int, *, now: Any = 0.0) -> bool:
        """见模块级 :func:`claim_waiting_task`（CAS：同一个 revision 只认一次）。"""

        with self._lock:
            self._ensure_open()
            return claim_waiting_task(self._conn, task_id, revision, now=now)

    def list_waiting_tasks(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_waiting_tasks`（等 VW / 可恢复 / 暂缓的那些）。"""

        with self._lock:
            self._ensure_open()
            return list_waiting_tasks(self._conn, **kwargs)

    def claim_config_index_due(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`claim_config_index_due`（回收过期租约 + 原子认领 + 按令牌取回）。"""

        with self._lock:
            self._ensure_open()
            return claim_config_index_due(self._conn, **kwargs)

    def mark_config_index(self, row_id: int, **kwargs: Any) -> bool:
        """见模块级 :func:`mark_config_index`（不带租约校验的通用状态写入口）。"""

        with self._lock:
            self._ensure_open()
            return mark_config_index(self._conn, row_id, **kwargs)

    def release_config_index_lease(self, row_id: int, **kwargs: Any) -> bool:
        """见模块级 :func:`release_config_index_lease`（带令牌交还租约）。"""

        with self._lock:
            self._ensure_open()
            return release_config_index_lease(self._conn, row_id, **kwargs)

    def complete_config_index(self, row_id: int, **kwargs: Any) -> str:
        """见模块级 :func:`complete_config_index`（``ready`` / ``superseded`` / ``lease_lost``）。"""

        with self._lock:
            self._ensure_open()
            return complete_config_index(self._conn, row_id, **kwargs)

    def fail_config_index(self, row_id: int, **kwargs: Any) -> bool:
        """见模块级 :func:`fail_config_index`（带令牌记失败 / 退避 / 终态）。"""

        with self._lock:
            self._ensure_open()
            return fail_config_index(self._conn, row_id, **kwargs)

    def has_newer_config_index(self, row_id: int) -> bool:
        """见模块级 :func:`has_newer_config_index`（True = 这一行已经是过期作业）。"""

        with self._lock:
            self._ensure_open()
            return has_newer_config_index(self._conn, row_id)

    def apply_config_index_result(self, row_id: int, **kwargs: Any) -> dict[str, Any] | None:
        """见模块级 :func:`apply_config_index_result`（``ready`` → ``done``，拿不到回 None）。"""

        with self._lock:
            self._ensure_open()
            return apply_config_index_result(self._conn, row_id, **kwargs)

    def invalidate_config_index(self, **kwargs: Any) -> int:
        """见模块级 :func:`invalidate_config_index`（删除 / 禁用即失效，返回作废行数）。"""

        with self._lock:
            self._ensure_open()
            return invalidate_config_index(self._conn, **kwargs)

    def recover_config_index_leases(self, **kwargs: Any) -> int:
        """见模块级 :func:`recover_config_index_leases`（重启可恢复，返回回收行数）。"""

        with self._lock:
            self._ensure_open()
            return recover_config_index_leases(self._conn, **kwargs)

    def count_config_index(self, **kwargs: Any) -> int:
        """见模块级 :func:`count_config_index`（按类型 / 状态 / 作用域计数）。"""

        with self._lock:
            self._ensure_open()
            return count_config_index(self._conn, **kwargs)

    def list_config_index_rows(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_config_index_rows`（按条件列行，id 升序）。"""

        with self._lock:
            self._ensure_open()
            return list_config_index_rows(self._conn, **kwargs)

    def get_config_index_row(self, row_id: int) -> dict[str, Any] | None:
        """见模块级 :func:`get_config_index_row`（认不出 / 没有回 None）。"""

        with self._lock:
            self._ensure_open()
            return get_config_index_row(self._conn, row_id)

    def clear_config_index(self, **kwargs: Any) -> int:
        """见模块级 :func:`clear_config_index`（删行，返回删掉的条数）。"""

        with self._lock:
            self._ensure_open()
            return clear_config_index(self._conn, **kwargs)

    def expire_agent_waiting_task(self, task_id: str, **kwargs: Any) -> dict[str, Any] | None:
        with self._lock:
            self._ensure_open()
            return expire_agent_waiting_task(self._conn, task_id, **kwargs)

    def enqueue_agent_batch(self, tasks, *, now):
        """Insert the whole validated plan or none. Referenced siblings must never be missing."""
        with self._lock:
            self._ensure_open()
            with self._conn:
                self._conn.execute('BEGIN IMMEDIATE')
                cp = agent_tasks.checkpoint_of(tasks[0])
                source = cp.get('dispatch_source_id')
                if source and self._conn.execute(
                    "SELECT 1 FROM agent_tasks WHERE session_id=? AND json_valid(checkpoint_json)"
                    " AND json_extract(checkpoint_json,'$.dispatch_source_id')=?"
                    " AND json_extract(checkpoint_json,'$.requested_by')=? LIMIT 1",
                    (tasks[0]['session_id'], source, cp.get('requested_by', ''))).fetchone():
                    raise ValueError('同一条委托已入队，未重复派单。')
                for task in tasks:
                    if not save_agent_task(self._conn, {**task, '_new_dispatch': True}, now=now, commit=False):
                        raise ValueError('任务编号冲突，未接收本组委托')

    def agent_queue_rows(self, *, session_id='', group_id='', pending=False):
        with self._lock:
            self._ensure_open()
            clauses = ["json_valid(checkpoint_json)", "json_extract(checkpoint_json,'$.scheduled')=1"]
            args = []
            if session_id:
                clauses.append('session_id=?')
                args.append(session_id)
            if group_id:
                clauses.append("json_extract(checkpoint_json,'$.plan.id')=?")
                args.append(group_id)
            if pending:
                clauses.append("status IN ('queued','running')")
            elif not group_id:
                clauses.append("status='queued'")
            sql = 'SELECT * FROM agent_tasks WHERE ' + ' AND '.join(clauses) + ' ORDER BY created_at, rowid'
            return [_agent_task_row(r) for r in self._conn.execute(sql, args)]

    def claim_agent_queued(self, task_id, session_id, revision, now):
        with self._lock:
            self._ensure_open()
            with self._conn:
                cursor = self._conn.execute(
                    "UPDATE agent_tasks SET status='running', updated_at=? WHERE task_id=? AND session_id=?"
                    " AND revision=? AND status='queued' AND json_extract(checkpoint_json,'$.scheduled')=1",
                    (now, task_id, session_id, revision))
                return bool(cursor.rowcount)

    def attach_agent_queue(self, task_id, session_id, revision, checkpoint):
        with self._lock:
            self._ensure_open()
            with self._conn:
                cursor = self._conn.execute(
                    "UPDATE agent_tasks SET checkpoint_json=?, revision=revision+1"
                    " WHERE task_id=? AND session_id=? AND revision=? AND status='queued'"
                    " AND json_extract(checkpoint_json,'$.scheduled')=1",
                    (checkpoint,task_id,session_id,revision))
                return bool(cursor.rowcount)

    def edit_agent_queue(self, task_id, session_id, revision, *, priority, not_before):
        with self._lock:
            self._ensure_open()
            with self._conn:
                cursor = self._conn.execute(
                    "UPDATE agent_tasks SET checkpoint_json=json_set(checkpoint_json, '$.priority', ?, '$.not_before', ?),"
                    " revision=revision+1 WHERE task_id=? AND session_id=? AND revision=? AND status='queued'"
                    " AND json_extract(checkpoint_json,'$.scheduled')=1",
                    (priority, not_before, task_id, session_id, revision))
                return bool(cursor.rowcount)

    def save_agent_task(self, task: Mapping[str, Any], *, now: Any = 0.0) -> dict[str, Any] | None:
        """见模块级 :func:`save_agent_task`（终态在库里也不许被改口）。"""

        with self._lock:
            self._ensure_open()
            return save_agent_task(self._conn, task, now=now)

    def get_agent_task(self, task_id: Any) -> dict[str, Any] | None:
        """见模块级 :func:`get_agent_task`。"""

        with self._lock:
            self._ensure_open()
            return get_agent_task(self._conn, task_id)

    def agent_task_events(self, session_id: str, task_id: str) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_open()
            rows = self._conn.execute(
                "SELECT e.seq,e.kind,e.status,e.at FROM agent_task_events e JOIN agent_tasks t"
                " ON t.task_id=e.task_id AND t.session_id=e.session_id"
                " WHERE e.task_id=? AND e.session_id=? ORDER BY e.seq DESC LIMIT 200",
                (task_id, session_id),
            ).fetchall()
            return [dict(row) for row in reversed(rows)]

    def append_agent_task_text(self, session_id: str, task_id: str, revision: int,
                               kind: str, step: int, text: str, at: float) -> bool:
        if kind not in {"prompt", "assistant"} or not text.strip():
            return False
        limit = 16000
        with self._lock:
            self._ensure_open()
            cur = self._conn.execute(
                "INSERT INTO agent_task_text(task_id,session_id,revision,kind,step,body,truncated,at)"
                " SELECT task_id,session_id,revision,?,?,?,?,? FROM agent_tasks "
                " WHERE task_id=? AND session_id=? AND revision=? AND status='running'",
                (kind, step, text[:limit], len(text) > limit, at, task_id, session_id, revision),
            )
            if cur.rowcount:
                self._conn.execute("DELETE FROM agent_task_text WHERE at < ?", (at - 7 * 86400,))
                # Bounded even when no task cleanup has run. Status and artifacts are unaffected.
                self._conn.execute(
                    "DELETE FROM agent_task_text WHERE seq IN (SELECT seq FROM agent_task_text"
                    " WHERE task_id=? ORDER BY seq DESC LIMIT -1 OFFSET 200)", (task_id,),
                )
                self._conn.execute(
                    "DELETE FROM agent_task_text WHERE seq < (SELECT seq FROM agent_task_text"
                    " ORDER BY seq DESC LIMIT 1 OFFSET 1999)"
                )
            self._conn.commit()
            return cur.rowcount == 1

    def list_agent_task_text(self, session_id: str, task_id: str, *, before: int, now: float):
        with self._lock:
            self._ensure_open()
            rows = self._conn.execute(
                "SELECT e.seq,e.revision,e.kind,e.step,e.body,e.truncated,e.at FROM agent_task_text e"
                " JOIN agent_tasks t ON t.task_id=e.task_id AND t.session_id=e.session_id"
                " WHERE e.task_id=? AND e.session_id=? AND e.at>=? AND (?=0 OR e.seq<?)"
                " ORDER BY e.seq DESC LIMIT 21", (task_id, session_id, now - 7 * 86400, before, before),
            ).fetchall()
            return [dict(row) for row in rows]

    def load_agent_dialogue(self, key, session, requester, executor, previous, now):
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                "SELECT body FROM agent_dialogues WHERE id=? AND session_id=? AND requester=?"
                " AND executor=? AND task_id=? AND updated_at>=?",
                (key, session, requester, executor, previous, now - 86400),
            ).fetchone()
            return row[0] if row else None

    def save_agent_dialogue(self, key, session, requester, executor, previous, task_id, revision, body, now):
        with self._lock:
            self._ensure_open()
            with self._conn:
                self._conn.execute("DELETE FROM agent_dialogues WHERE updated_at<?", (now - 86400,))
                cur = self._conn.execute(
                    "INSERT INTO agent_dialogues(id,session_id,requester,executor,task_id,body,updated_at)"
                    " SELECT ?,session_id,?,?,task_id,?,? FROM agent_tasks"
                    " WHERE task_id=? AND session_id=? AND revision=? AND status='running'"
                    " ON CONFLICT(id) DO UPDATE SET body=excluded.body, task_id=excluded.task_id,"
                    " updated_at=excluded.updated_at WHERE agent_dialogues.task_id=?"
                    " AND agent_dialogues.session_id=excluded.session_id AND agent_dialogues.requester=excluded.requester"
                    " AND agent_dialogues.executor=excluded.executor",
                    (key, requester, executor, body, now, task_id, session, revision, previous),
                )
                self._conn.execute("DELETE FROM agent_dialogues WHERE id IN (SELECT id FROM agent_dialogues"
                                   " ORDER BY updated_at DESC LIMIT -1 OFFSET 32)")
                return cur.rowcount == 1

    def purge_agent_task_text(self) -> None:
        with self._lock:
            self._ensure_open()
            self._conn.execute("DELETE FROM agent_task_text")
            self._conn.execute("DELETE FROM agent_dialogues")
            self._conn.commit()

    def list_agent_tasks(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_agent_tasks`（按时间倒序，可按会话 / 状态筛）。"""

        with self._lock:
            self._ensure_open()
            return list_agent_tasks(self._conn, **kwargs)

    def unfinished_agent_tasks(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`unfinished_agent_tasks`（启动收尾用）。"""

        with self._lock:
            self._ensure_open()
            return unfinished_agent_tasks(self._conn, **kwargs)

    def insert_agent_artifact(self, artifact: Mapping[str, Any]) -> dict[str, Any] | None:
        """见模块级 :func:`insert_agent_artifact`。"""

        with self._lock:
            self._ensure_open()
            return insert_agent_artifact(self._conn, artifact)

    def get_agent_artifact(self, artifact_id: Any) -> dict[str, Any] | None:
        """见模块级 :func:`get_agent_artifact`。"""

        with self._lock:
            self._ensure_open()
            return get_agent_artifact(self._conn, artifact_id)

    def list_agent_artifacts(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`list_agent_artifacts`。"""

        with self._lock:
            self._ensure_open()
            return list_agent_artifacts(self._conn, **kwargs)

    def mark_agent_artifact_sent(self, artifact_id: Any, *, now: Any = 0.0) -> dict[str, Any] | None:
        """见模块级 :func:`mark_agent_artifact_sent`（时间只记第一次）。"""

        with self._lock:
            self._ensure_open()
            return mark_agent_artifact_sent(self._conn, artifact_id, now=now)

    def prune_agent_artifacts(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`prune_agent_artifacts`（默认只删已发送且过期的）。"""

        with self._lock:
            self._ensure_open()
            return prune_agent_artifacts(self._conn, **kwargs)

    def upsert_knowledge_card(self, **kwargs: Any) -> dict[str, Any] | None:
        """见模块级 :func:`upsert_knowledge_card`（同一个 subject 只更新，不新增行）。"""

        with self._lock:
            self._ensure_open()
            return upsert_knowledge_card(self._conn, **kwargs)

    def find_knowledge_cards(self, **kwargs: Any) -> list[dict[str, Any]]:
        """见模块级 :func:`find_knowledge_cards`（按关键词命中数召回）。"""

        with self._lock:
            self._ensure_open()
            return find_knowledge_cards(self._conn, **kwargs)

    def touch_knowledge_card(self, card_id: Any, *, now: Any = 0.0) -> bool:
        """见模块级 :func:`touch_knowledge_card`（只加计数，不改内容）。"""

        with self._lock:
            self._ensure_open()
            return touch_knowledge_card(self._conn, card_id, now=now)

    def expire_knowledge_cards(self, *, now: Any = 0.0) -> int:
        """见模块级 :func:`expire_knowledge_cards`（过期只改 status，不删行）。"""

        with self._lock:
            self._ensure_open()
            return expire_knowledge_cards(self._conn, now=now)

    def list_knowledge_cards(
        self, session_id: Any, *, include_expired: bool = False
    ) -> list[dict[str, Any]]:
        """见模块级 :func:`list_knowledge_cards`（管理页 / 排查用）。"""

        with self._lock:
            self._ensure_open()
            return list_knowledge_cards(
                self._conn, session_id, include_expired=include_expired
            )
