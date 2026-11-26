"""Idempotent SQLite schema migrations orchestrator."""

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

from ._base import _MIGRATE_SCHEDULE_FIRE
from .agent_knowledge_repo import _ensure_agent_task_columns, _migrate_agent_tasks, _migrate_config_index_queue, _migrate_knowledge_cards, _migrate_vw_skills
from .event_log_repo import _migrate_event_log_origin_session, _migrate_event_log_tool_call_id
from .meme_repo import _migrate_meme_collect, _migrate_meme_vectors, _migrate_memes
from .memory_repo import _migrate_memory_retention, _migrate_memory_supersede, _migrate_memory_vectors
from .profile_repo import _migrate_deferred_commitments, _migrate_follow_ups, _migrate_temp_sessions
from .topic_repo import _migrate_applied_operations, _migrate_daily_experiences, _migrate_shares, _migrate_source_event_soft_delete, _migrate_source_events, _migrate_source_visibility_empty_declaration_repair, _migrate_topic_index_queue, _migrate_topic_vectors, _migrate_topics, _migrate_topics_storage


def run_all_migrations(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(schedule_fire)")}
    if columns and "slot" not in columns:
        conn.executescript(_MIGRATE_SCHEDULE_FIRE)
        conn.commit()
    # 记忆分层：raw（原始片段）→ gist（要点）；外加"当时原话"、参与者、回访时间
    memory_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(node_memory)")
    }
    for name, ddl in (
        ("tier", "ALTER TABLE node_memory ADD COLUMN tier TEXT NOT NULL DEFAULT 'raw'"),
        ("context", "ALTER TABLE node_memory ADD COLUMN context TEXT NOT NULL DEFAULT ''"),
        (
            "participants",
            "ALTER TABLE node_memory ADD COLUMN participants TEXT NOT NULL DEFAULT '[]'",
        ),
        (
            "keywords",
            "ALTER TABLE node_memory ADD COLUMN keywords TEXT NOT NULL DEFAULT '[]'",
        ),
        (
            "next_review_at",
            "ALTER TABLE node_memory ADD COLUMN next_review_at REAL NOT NULL DEFAULT 0",
        ),
        (
            "pinned",
            "ALTER TABLE node_memory ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0",
        ),
        (
            "folded_at",
            "ALTER TABLE node_memory ADD COLUMN folded_at REAL NOT NULL DEFAULT 0",
        ),
    ):
        if memory_columns and name not in memory_columns:
            conn.execute(ddl)
    conn.commit()
    # 阶段A1 追加：source_events / schema_meta（见文件末尾同名分区，幂等可重复跑）
    _migrate_source_events(conn)
    # 阶段A2 追加：shares（分享登记，见文件末尾同名分区，幂等可重复跑）
    _migrate_shares(conn)
    # 阶段C 追加：topics / share_claims（谈资与续说租约，见文件末尾同名分区，幂等可重复跑）
    _migrate_topics(conn)
    # 阶段C 追加：source_events 的软删列（来源撤回连坐要用，见同名分区）
    _migrate_source_event_soft_delete(conn)
    # 阶段F3 追加：applied_operations（增量提交的幂等账，幂等可重复跑）
    _migrate_applied_operations(conn)
    _migrate_topics_storage(conn)
    # P1：agent_tasks 的等待态与任务包字段（缺列就补，幂等）
    _ensure_agent_task_columns(conn)
    # 2026-10 重写：vw_skills 整表换成 v2（旧内容归档到 backups/ 后连表清掉）
    _migrate_vw_skills(conn)
    # 阶段B0 追加：topic_vectors（谈资向量表，只建表/建索引/给读写函数，
    # B0 不接检索、不索引任何数据；见文件末尾同名分区，幂等可重复跑）
    _migrate_topic_vectors(conn)
    # 阶段B1 追加：topic_index_queue（谈资索引队列，只建表/建索引/给读写函数，
    # 不索引任何数据；见文件末尾同名分区，幂等可重复跑）
    _migrate_topic_index_queue(conn)
    # 记忆向量缓存表（记忆语义召回用；跟 topic_vectors 同构，见文件末尾）
    _migrate_memory_vectors(conn)
    # E1 追加：event_log.tool_call_id（工具调用回执的串联列，幂等可重复跑）
    _migrate_event_log_tool_call_id(conn)
    # 追加：event_log.origin_session（真实来源会话 umo，幂等可重复跑）
    _migrate_event_log_origin_session(conn)
    # 阶段M1 追加：meme_assets / meme_entries / meme_sources / meme_variants /
    # meme_usage / image_exposures（表情包收藏与展示记录，只建表/建索引/给读写
    # 函数，不接回复路径；见文件末尾同名分区，幂等可重复跑）
    _migrate_memes(conn)
    # 阶段M4 追加：meme_vectors（表情包向量，独立成表；只建表/建索引/给读写函数）
    _migrate_meme_vectors(conn)
    # 攒图评审收藏（用户 2026-10-24）：meme_collect_candidates / meme_collect_reviews
    # （候选池与评审频率记账；只建表/建索引/给读写函数，判断在 core/meme_collect.py）
    _migrate_meme_collect(conn)
    # 阶段E2 追加：daily_experiences（每日经历账；只建表/建索引/给读写函数）
    _migrate_daily_experiences(conn)
    # 阶段B3 追加：agent_tasks / agent_artifacts（任务账本与产物台账，只建表/建索引/
    # 给读写函数，不接执行路径；见文件末尾同名分区，幂等可重复跑）
    _migrate_agent_tasks(conn)
    # 阶段A4 追加：config_index_queue（配置异步整理队列：租约 / 过期结果丢弃 /
    # 删除即失效 / 重启可恢复；见文件末尾同名分区，幂等可重复跑）
    _migrate_config_index_queue(conn)
    # 追问（用户 m27236）：她说完等回话、隔几分钟没接就再问一句；只建表/建索引/
    # 给读写函数，判断与发送在引擎里（幂等可重复跑）
    _migrate_follow_ups(conn)
    # 临时会话（用户 m00001）：她私聊出去的陌生人先接管一阵子；只建表/建索引/
    # 给读写函数，超时与收尾判断在引擎里（幂等可重复跑）
    _migrate_temp_sessions(conn)
    # 「等会儿」的待办（用户 m00001）：协商里那句 deferred_at 要落成一条能兑现的
    # 待办；只建表/建索引/给读写函数，到点提醒与关闭判断在引擎里（幂等可重复跑）
    _migrate_deferred_commitments(conn)
    # 记忆修复（P2）：node_memory 的 occurrence 计数列 + "按会话取最近/按权重淘汰"
    # 两条索引。只加列与索引、不改既有数据（幂等可重复跑）
    _migrate_memory_retention(conn)
    # 同主题覆盖（用户实机翻车：旧说法没作废，"明天要去体检"和"体检完了"并存）：
    # node_memory / user_fact 的 status / superseded_by / superseded_at 三列与
    # (status) 索引。幂等 + fail-soft，判定规则在 core/memory_supersede.py
    _migrate_memory_supersede(conn)
    # 知识卡（用户：「查完就过去了，聊天记录刷掉她就不记得」）：她查过的梗 / 词 /
    # 事记成一张卡，下次能拿出来用。只建表/建索引/给读写函数，写与召回在引擎里
    # （幂等可重复跑）
    _migrate_knowledge_cards(conn)
    # T8 第一步：修"空声明被当成 deny_all"锁死的历史来源（一次性、幂等；
    # 判据与放弃条件见文件末尾同名分区）
    _migrate_source_visibility_empty_declaration_repair(conn)
