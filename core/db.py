"""持久层：标准库 sqlite3（运行时状态 + 记忆 + 事件 + 键值）。

为什么不用 SQLModel/aiosqlite：避免与宿主环境的 SQLAlchemy/驱动版本冲突，
也避免给用户增加安装依赖。所有写操作用 WAL + busy_timeout，读写都在线程池里执行
（见 AsyncDatabase），不阻塞事件循环。
"""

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

# 阶段A1：事件身份 / 真实性标签 / 结构版本与 core/source_events.py 保持同一个真相
from .source_events import REALITY_REAL
from .source_events import SCHEMA_VERSION as SOURCE_EVENTS_SCHEMA_VERSION
from .source_events import Share, SourceEvent, share_id_for

# 阶段A2：分享登记的送达状态沿用发送回执口径（accepted 不是 delivered）
from .ports import SEND_ACCEPTED, SEND_FAILED, SEND_UNKNOWN

# 阶段B3：任务账本的形状与状态词表以 core/agent_tasks.py 的纯逻辑为唯一真相
# （本文件只负责存得住、读得回，不重复实现状态机）
from . import agent_tasks

# 用户 m00001：她说"等会儿"时那句待办的字数上限以 core/commitments.py 为唯一真相
from .commitments import COMMITMENT_TASK_CHARS, clip_task_text

# 阶段C：谈资 / 续说租约的列名与取值口径以 core/experience.py 的 to_row()/from_row()
# 为唯一真相（本文件不另起列名，也不重复定义状态词表）
from .experience import (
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

# 流程型 skill 的形状与版本号以 core/skills.py 为唯一真相（本文件只管存得住、读得回）
from . import skills as skill_policy

from .host_log import logger  # noqa: PLC2701


from .repositories import (
    AgentKnowledgeRepository,
    DatabaseRepositories,
    EventLogRepository,
    MemeRepository,
    MemoryRepository,
    ProfileRepository,
    StateKvRepository,
    TopicRepository,
    run_all_migrations,
)
from .repositories._base import (
    SCHEMA,
    VW_SKILLS_TABLE_SQL,
    _MIGRATE_SCHEDULE_FIRE,
    _SCHEMA_META_DDL,
    _TransactionConnection,
    _WRITE_SQL_WORDS,
    _as_int,
    _float_or,
    _int_or,
    _is_read_sql,
    _json_dict,
    _json_list,
    _json_object_text,
    _json_text_list,
    _meme_float,
    _meme_int,
    _meme_text,
    _now_or,
    _run_ddl,
    _strict_json_object,
    _table_has_column,
    _write_op,
    ensure_schema_meta,
    get_schema_version,
    pack_vector,
    set_schema_version,
    unpack_vector,
)
from .repositories.agent_knowledge_repo import (
    CONFIG_INDEX_COMPLETE_LEASE_LOST,
    CONFIG_INDEX_COMPLETE_READY,
    CONFIG_INDEX_COMPLETE_SUPERSEDED,
    CONFIG_INDEX_QUEUE_COLUMNS,
    CONFIG_INDEX_QUEUE_DEFAULT_LEASE_SECONDS,
    CONFIG_INDEX_QUEUE_DEFAULT_STATUS,
    CONFIG_INDEX_QUEUE_LIVE_STATUSES,
    CONFIG_INDEX_QUEUE_MAX_BACKOFF,
    CONFIG_INDEX_QUEUE_STATUSES,
    CONFIG_INDEX_QUEUE_TERMINAL_STATUSES,
    CONFIG_INDEX_QUEUE_UNIQUE_COLUMNS,
    KNOWLEDGE_CONFIDENCE_BASE,
    KNOWLEDGE_CONFIDENCE_STEP,
    _AGENT_TASKS_DDL,
    _CONFIG_INDEX_QUEUE_DDL,
    _EXPERIENCE_COLUMNS,
    _KNOWLEDGE_CARD_COLUMNS,
    _KNOWLEDGE_CARD_DDL,
    _SKILL_COLUMNS,
    _TASK_QUESTION_COLUMNS,
    _agent_task_row,
    _archive_vw_skills,
    _config_index_row,
    _config_index_text,
    _ensure_agent_task_columns,
    _knowledge_card_row,
    _knowledge_subject_key,
    _migrate_agent_tasks,
    _migrate_config_index_queue,
    _migrate_knowledge_cards,
    _migrate_vw_skills,
    _seed_vw_skills,
    _vw_skills_data_dir,
    apply_config_index_result,
    bump_vw_skills_usage,
    claim_config_index_due,
    claim_waiting_task,
    clear_config_index,
    complete_config_index,
    consume_task_question,
    count_config_index,
    delete_vw_skill,
    enqueue_config_index,
    expire_knowledge_cards,
    fail_config_index,
    find_knowledge_cards,
    get_agent_artifact,
    get_agent_task,
    get_capability_experience,
    get_config_index_row,
    get_task_question,
    get_vw_skill,
    has_newer_config_index,
    insert_agent_artifact,
    interrupt_running_tasks,
    invalidate_config_index,
    list_agent_artifacts,
    list_agent_tasks,
    list_capability_experiences,
    list_config_index_rows,
    list_knowledge_cards,
    list_open_questions,
    list_unfinished_tasks,
    list_vw_skills,
    list_waiting_tasks,
    mark_agent_artifact_sent,
    mark_config_index,
    prune_agent_artifacts,
    recover_config_index_leases,
    release_config_index_lease,
    save_agent_task,
    save_capability_experience,
    save_task_question,
    save_vw_skill,
    touch_knowledge_card,
    unfinished_agent_tasks,
    upsert_knowledge_card,
)
from .repositories.event_log_repo import (
    _EVENT_LOG_ORIGIN_SESSION_COLUMN,
    _EVENT_LOG_TOOL_CALL_ID_COLUMN,
    _migrate_event_log_origin_session,
    _migrate_event_log_tool_call_id,
    prune_orphan_events,
)
from .repositories.meme_repo import (
    COLLECT_STATUSES,
    COLLECT_STATUS_COLLECTED,
    COLLECT_STATUS_EXPIRED,
    COLLECT_STATUS_PASSED,
    COLLECT_STATUS_PENDING,
    MEME_ENTRY_EDITABLE_COLUMNS,
    MEME_ENTRY_STATUS_DELETED,
    MEME_ENTRY_STATUS_DISABLED,
    MEME_ENTRY_STATUS_ENABLED,
    MEME_EXPOSURE_CLAIMED,
    MEME_EXPOSURE_DELIVERED,
    MEME_EXPOSURE_FAILED,
    MEME_EXPOSURE_PENDING,
    MEME_EXPOSURE_STATES,
    MEME_ID_DIGITS,
    MEME_ID_PREFIX,
    MEME_PIN_REF_PREFIX,
    MEME_SCOPE_ANY,
    MEME_USAGE_ACCEPTED,
    MEME_USAGE_ATTEMPTED,
    MEME_USAGE_FAILED,
    MEME_USAGE_RECEIPT,
    MEME_USAGE_REJECTED,
    MEME_USAGE_SENT,
    _MEMES_DDL,
    _MEME_ASSETS_DDL,
    _MEME_COLLECT_DDL,
    _MEME_ENTRIES_DDL,
    _MEME_EXPOSURES_DDL,
    _MEME_SOURCES_DDL,
    _MEME_USAGE_DDL,
    _MEME_VARIANTS_DDL,
    _MEME_VECTORS_DDL,
    _collect_candidate_row,
    _exposure_row,
    _meme_entry_row,
    _meme_id_sequence,
    _meme_vector_blob,
    _migrate_meme_collect,
    _migrate_meme_vectors,
    _migrate_memes,
    _next_meme_entry_id,
    add_meme_collect_candidate,
    add_meme_collect_review,
    add_meme_source,
    add_meme_usage,
    add_meme_variant,
    assign_meme_collect_refs,
    assign_meme_id,
    build_occurrence_id,
    claim_exposure,
    cleanup_meme_assets,
    cleanup_meme_exposures,
    cleanup_meme_usage,
    count_exposures,
    count_meme_collect_candidates,
    count_meme_collect_reviews,
    count_meme_entries,
    count_meme_usage,
    count_meme_vectors,
    create_meme_entry,
    delete_meme_entry,
    delete_meme_vectors_for_entries,
    expire_meme_collect_candidates,
    fill_meme_collect_captions,
    find_exposure,
    find_meme_entry_by_media,
    finish_meme_collect_candidates,
    format_meme_id,
    get_exposure,
    get_meme_asset,
    get_meme_entry,
    insert_meme_asset,
    last_meme_collect_review,
    list_meme_assets,
    list_meme_collect_candidates,
    list_meme_entries,
    list_meme_sources,
    list_meme_usage,
    list_meme_variants,
    list_meme_vectors_for_entries,
    mark_exposure,
    mark_exposure_delivered,
    mark_exposure_failed,
    meme_collect_inventory,
    meme_entries_missing_vectors,
    meme_scope_set,
    parse_occurrence_id,
    purge_meme_entry,
    release_exposure,
    release_meme_collect_refs,
    remove_meme_variant,
    replace_meme_entry_media,
    revive_meme_collect_candidate,
    set_meme_entry_status,
    update_meme_entry,
    update_meme_variant_relation,
    upsert_meme_vector,
)
from .repositories.memory_repo import (
    MEMORY_VECTOR_COLUMNS,
    MEMORY_VECTOR_DEFAULT_STATUS,
    MEMORY_VECTOR_KEY_COLUMNS,
    _FACT_SUPERSEDE_COLUMNS,
    _FACT_SUPERSEDE_INDEXES,
    _MEMORY_RETENTION_COLUMNS,
    _MEMORY_RETENTION_INDEXES,
    _MEMORY_SUPERSEDE_COLUMNS,
    _MEMORY_SUPERSEDE_INDEXES,
    _MEMORY_VECTORS_DDL,
    _migrate_memory_retention,
    _migrate_memory_supersede,
    _migrate_memory_vectors,
    count_memory_vectors,
    delete_memory_vectors_for_space,
    delete_memory_vectors_not_in_space,
    list_memory_vectors_for,
    upsert_memory_vector,
)
from .repositories.profile_repo import (
    _DEFERRED_COMMITMENTS_COLUMNS,
    _DEFERRED_COMMITMENTS_DDL,
    _FOLLOW_UPS_DDL,
    _TEMP_ALLOWED_FROM,
    _TEMP_SESSIONS_COLUMNS,
    _TEMP_SESSIONS_DDL,
    _fact_row,
    _migrate_deferred_commitments,
    _migrate_follow_ups,
    _migrate_temp_sessions,
    _profile_row,
    _temp_state,
    add_commitment,
    bump_follow_up,
    bump_temp_session_rounds,
    cancel_follow_ups,
    close_commitment,
    close_follow_up,
    due_commitments,
    extend_temp_session,
    finish_temp_session,
    get_open_follow_up,
    get_temp_session,
    list_commitments,
    list_due_follow_ups,
    list_due_temp_sessions,
    list_temp_sessions,
    nudge_commitment,
    open_follow_up,
    set_temp_session_archived,
    set_temp_session_origin,
    upsert_temp_session,
)
from .repositories.topic_repo import (
    DECISION_SILENT_RECLAIM_SECONDS,
    TOPICS_STORAGE_VERSION,
    TOPIC_INDEX_QUEUE_COLUMNS,
    TOPIC_INDEX_QUEUE_DEFAULT_STATUS,
    TOPIC_INDEX_QUEUE_MAX_BACKOFF,
    TOPIC_INDEX_QUEUE_STATUSES,
    TOPIC_INDEX_QUEUE_UNIQUE_COLUMNS,
    TOPIC_VECTOR_COLUMNS,
    TOPIC_VECTOR_DEFAULT_STATUS,
    TOPIC_VECTOR_KEY_COLUMNS,
    _APPLIED_OPERATIONS_DDL,
    _DAILY_EXPERIENCES_DDL,
    _DECISION_STATUSES,
    _PROCESSED_STATUSES,
    _RECEIPT_STATUSES,
    _SHARES_DDL,
    _SHARE_CLAIMS_DDL,
    _SOURCE_EVENTS_DDL,
    _SOURCE_EVENTS_SOFT_DELETE_DDL,
    _SOURCE_VISIBILITY_REPAIR_MARKER,
    _SOURCE_VISIBILITY_REPAIR_VERSION,
    _TOPICS_DDL,
    _TOPICS_STORAGE_DDL,
    _TOPIC_INDEX_QUEUE_DDL,
    _TOPIC_VECTORS_DDL,
    _advance_processed_cursor,
    _as_claim_row,
    _as_topic_row,
    _cell_of,
    _check_plan_child,
    _claim_row,
    _empty_declaration_clause,
    _exact_ids,
    _experience_row,
    _id_chunks,
    _is_empty_declaration_clause,
    _migrate_applied_operations,
    _migrate_daily_experiences,
    _migrate_shares,
    _migrate_source_event_soft_delete,
    _migrate_source_events,
    _migrate_source_visibility_empty_declaration_repair,
    _migrate_topic_index_queue,
    _migrate_topic_vectors,
    _migrate_topics,
    _migrate_topics_storage,
    _outbox_row,
    _recompute_outbox_decision,
    _registered_plan_association,
    _set_source_event_visibility,
    _share_row,
    _source_event_id_of,
    _source_event_row,
    _source_events_has_deleted_at_column,
    _source_events_has_visibility,
    _storage_transaction,
    _topic_available_where,
    _topic_cursor_clause,
    _topic_facts,
    _topic_filters,
    _topic_index_row,
    _topic_index_scope_filter,
    _topic_index_source_row,
    _topic_index_text,
    _topic_row,
    _topic_vector_filters,
    _topic_vector_text,
    acquire_share_claim,
    attach_operation,
    begin_decision,
    begin_segment_send,
    cancel_decision_for_regeneration,
    cancel_plan_execution,
    claim_topic_index_due,
    clear_topic_index,
    count_experiences,
    count_pending_topic_index,
    count_shares,
    count_source_events,
    count_topic_vectors,
    count_topics,
    delete_topic,
    delete_topic_vectors,
    delete_topic_vectors_for_scope,
    drop_superseded_topic_index,
    encode_topic_cursor,
    enqueue_topic_index,
    ensure_shares,
    ensure_topics,
    event_processing_status,
    expire_claims,
    expire_topics_due,
    extend_decision_inputs,
    finalize_segment_exposure,
    find_event_by_operation,
    finish_decision,
    get_claim,
    get_decision,
    get_experience,
    get_processed_cursor,
    get_share,
    get_source_event,
    get_source_events_by_ids,
    get_topic,
    get_topic_snapshot,
    get_topic_vector,
    has_operation,
    latest_source_event_seq,
    list_applied_operations,
    list_claims,
    list_experiences,
    list_outbox_segments,
    list_shares,
    list_source_events,
    list_source_events_window,
    list_topic_ids_for_scope,
    list_topic_vectors,
    list_topic_vectors_for_topics,
    list_topics,
    list_topics_page,
    list_visible_topics,
    mark_share_sent,
    mark_topic_index,
    plan_source_visibility_repair,
    prepare_outbox_segment,
    processed_event_ids,
    prune_experiences,
    query_topics_metadata,
    record_claim,
    record_operations,
    record_segment_receipt,
    record_share,
    record_source_event,
    record_topic,
    reject_generated_segment,
    release_share_claim,
    repair_source_visibility_empty_declarations,
    resolve_topic_page_now,
    retract_source_event,
    save_experience,
    seal_outbox,
    set_decision_status,
    set_source_event_visibility,
    shares_for_source,
    shares_for_sources,
    silent_decision_reclaimable,
    soft_delete_source_event,
    soft_delete_topics_for_source_event,
    source_event_visibility,
    source_events_visibility,
    topics_missing_vectors,
    update_claim,
    update_topic,
    upsert_topic_vector,
)


class Database:
    """同步 sqlite 封装（Facade + 领域仓储组合委托）。调用方应通过 AsyncDatabase 使用，避免阻塞事件循环。"""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self.repos = DatabaseRepositories(self)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._in_transaction = False
        self.write_error_sink: Callable[[str, BaseException], None] | None = None
        """写失败回调 ``(op, exc)``，由引擎挂上来记 ``last_write_error``（storage_health）。

        默认 ``None`` = 没人听；即便如此异常也照常往外抛——**绝不在这里吞掉**。
        2026-10 磁盘满事故就是写失败被吞、她整轮不说话，用户连一条线索都没有。
        """

        self._reported_exc: BaseException | None = None
        """最近一次已上报的异常对象：同一个异常从 ``_execute`` 冒到 ``in_transaction``
        只报一次，否则"连续 3 次写失败"会被一次回复凑满（假告警比不告警更坏）。"""
        with self._lock:
            self._conn = self._connect()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(SCHEMA)
        conn.commit()
        self._migrate(conn)
        # 记忆作废三列是不是真的在：迁移是 fail-soft 的，老库上万一 ALTER 失败，
        # 读路径就不能拼 ``status = 'active'``（那会 "no such column" 把召回打挂）。
        # 缺列时退回升级前的行为（不过滤），插件照常起来。
        self._memory_has_status = _table_has_column(conn, "node_memory", "status")
        self._fact_has_status = _table_has_column(conn, "user_fact", "status")
        return conn

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        run_all_migrations(conn)

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def _ensure_open(self) -> None:
        """连接被关掉之后自己重新连上。

        插件热重载时宿主会先调 terminate()（关库），之后才解绑事件处理器，
        这个窗口里进来的消息还会走到旧实例；与其让它一直报
        「Cannot operate on a closed database」，不如自己把连接接回来。
        """

        try:
            self._conn.execute("SELECT 1")
            return
        except sqlite3.ProgrammingError:
            pass
        except sqlite3.OperationalError:
            pass
        try:
            self._conn.close()
        except Exception:
            pass
        self._conn = self._connect()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """短事务：这一段里的写入要么全落，要么全不落（阶段F3）。

        只在**同一个线程**里包住一串同步写函数。事务期间 ``self._conn`` 换成
        :class:`_TransactionConnection`，各写函数里的 ``conn.commit()`` 不生效；
        退出时统一 ``COMMIT``，中途抛错则 ``ROLLBACK`` 并把异常继续往外抛。
        已经在事务里（同线程嵌套）就沿用外层，不重复 ``BEGIN``。
        """

        with self._lock:
            self._ensure_open()
            if self._in_transaction:
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            proxy = _TransactionConnection(self._conn)
            self._conn = proxy
            self._in_transaction = True
            try:
                yield proxy
            except BaseException:
                self._conn = proxy._conn
                self._in_transaction = False
                proxy._conn.rollback()
                raise
            else:
                self._conn = proxy._conn
                self._in_transaction = False
                try:
                    proxy._conn.commit()
                except Exception as exc:  # noqa: BLE001 - 提交失败也要留痕（磁盘满就在这里炸）
                    self._report_write_error("commit:transaction", exc)
                    raise

    def in_transaction(self, func: Callable[[sqlite3.Connection], Any]) -> Any:
        """把 ``func(conn)`` 整个放进**同一个事务**里跑（阶段F3）。

        记忆 / 画像 / 游标这些写都是同步的，直接在这个函数里连着调；中途抛异常
        就整体回滚——"要么全落，要么全不落，不许部分成功却标全成功"（计划 §10 F3）。
        """

        try:
            with self.transaction() as conn:
                return func(conn)
        except Exception as exc:  # noqa: BLE001 - 事务里的写失败也要留痕（不再静默）
            # 大部分失败已经在 _execute 里报过（同一对象会被去重）；这里是兜住
            # 直接拿 conn.execute 写的那几处。
            self._report_write_error("transaction", exc)
            raise

    @staticmethod
    def _as_float(value: Any, default: float = 0.0) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return default
        if number != number:  # NaN
            return default
        return number

    def _report_write_error(self, op: str, exc: BaseException) -> None:
        """把一次写失败报给上层（引擎记 ``last_write_error``）——**只报告，不抛**。

        2026-10 真实事故：磁盘写满 → ``world_state`` / ``decision_batches`` 写不进去
        → 异常在 ``except Exception: pass`` 里被吞 → 她整轮不说话，用户只看到
        「她不理我」，查不出是磁盘满了。现在至少留下「时间 + 哪条写 + 异常」，
        ``/vw status`` 能直接看到。

        同一个异常对象会被 ``_execute`` 和 ``in_transaction`` 各报一次，这里按对象
        身份去重（"连续失败 ≥3 次"必须是真的连续 3 次写失败）。
        """

        if exc is self._reported_exc:
            return
        self._reported_exc = exc
        sink = self.write_error_sink
        if sink is None:
            return
        try:
            sink(op, exc)
        except Exception:  # noqa: BLE001 - 记账本身绝不许把写路径搞崩
            pass

    def _execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            self._ensure_open()
            try:
                cursor = self._conn.execute(sql, tuple(params))
                self._conn.commit()
                return cursor
            except sqlite3.ProgrammingError:
                # 连接是在中途被关掉的：重连一次再试
                self._conn = self._connect()
                try:
                    cursor = self._conn.execute(sql, tuple(params))
                    self._conn.commit()
                    return cursor
                except Exception as exc:  # noqa: BLE001 - 写失败必须留痕，不能静默
                    if not _is_read_sql(sql):
                        self._report_write_error(_write_op(sql), exc)
                    raise
            except Exception as exc:  # noqa: BLE001 - 写失败必须留痕，不能静默
                if not _is_read_sql(sql):
                    self._report_write_error(_write_op(sql), exc)
                raise

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            self._ensure_open()
            try:
                return list(self._conn.execute(sql, tuple(params)))
            except sqlite3.ProgrammingError:
                self._conn = self._connect()
                return list(self._conn.execute(sql, tuple(params)))

    ORPHAN_DECISION_GRACE = 3600.0

    TOOL_RECEIPT_EVENT_TYPE = "tool_receipt"

    TOOL_RECEIPT_KEEP_DIVISOR = 10

    TOOL_RECEIPT_KEEP_MIN = 50

    def _storage_call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        with self.transaction() as conn:
            return globals()[name](conn, *args, **kwargs)

    # ---------------- 领域仓储委托（Facade） ----------------

    def get_state(self, session_id: str) -> dict[str, Any] | None:
        return self.repos.state_kv.get_state(session_id)

    def save_state(self, session_id: str, payload: dict[str, Any], updated_at: float | None=None) -> None:
        return self.repos.state_kv.save_state(session_id, payload, updated_at)

    def list_state_ids(self) -> list[str]:
        return self.repos.state_kv.list_state_ids()

    def delete_state(self, session_id: str) -> None:
        return self.repos.state_kv.delete_state(session_id)

    def add_memory(self, *, session_id: str, persona_id: str, scope: str, node_id: str, content: str, memory_type: str='scene', related_users: list[str] | None=None, emotion: str='', weight: float=0.5, source: str='runtime', created_at: float | None=None, tier: str='raw', context: str='', participants: list[str] | None=None, keywords: list[str] | None=None, next_review_at: float=0.0, pinned: bool=False) -> int:
        return self.repos.memory.add_memory(session_id=session_id, persona_id=persona_id, scope=scope, node_id=node_id, content=content, memory_type=memory_type, related_users=related_users, emotion=emotion, weight=weight, source=source, created_at=created_at, tier=tier, context=context, participants=participants, keywords=keywords, next_review_at=next_review_at, pinned=pinned)

    def query_memories(self, *, session_id: str | None=None, session_ids: list[str] | None=None, persona_id: str | None=None, node_id: str | None=None, include_empty_node: bool=False, scope: str | None=None, memory_type: str | None=None, min_weight: float | None=None, tiers: list[str] | None=None, participants: list[str] | None=None, due_review_before: float | None=None, limit: int=200, order: str='created_at DESC', include_superseded: bool=False) -> list[dict[str, Any]]:
        return self.repos.memory.query_memories(session_id=session_id, session_ids=session_ids, persona_id=persona_id, node_id=node_id, include_empty_node=include_empty_node, scope=scope, memory_type=memory_type, min_weight=min_weight, tiers=tiers, participants=participants, due_review_before=due_review_before, limit=limit, order=order, include_superseded=include_superseded)

    def get_memories_by_ids(self, memory_ids: Iterable[int]) -> list[dict[str, Any]]:
        return self.repos.memory.get_memories_by_ids(memory_ids)

    @staticmethod
    def _memory_row(row: sqlite3.Row) -> dict[str, Any]:
        return MemoryRepository._memory_row(row)

    def update_memory(self, memory_id: int, **fields: Any) -> None:
        return self.repos.memory.update_memory(memory_id, **fields)

    def supersede_memory(self, memory_id: int, *, by: object='', when: float | None=None, why: str='', via: str='rule') -> bool:
        return self.repos.memory.supersede_memory(memory_id, by=by, when=when, why=why, via=via)

    def restore_memory(self, memory_id: int, *, when: float | None=None) -> bool:
        return self.repos.memory.restore_memory(memory_id, when=when)

    def supersede_links(self) -> dict[str, str]:
        return self.repos.memory.supersede_links()

    def memory_supersede_candidates(self, *, session_ids: list[str] | None=None, persona_id: str | None=None, memory_type: str='', since: float=0.0, limit: int=20) -> list[dict[str, Any]]:
        return self.repos.memory.memory_supersede_candidates(session_ids=session_ids, persona_id=persona_id, memory_type=memory_type, since=since, limit=limit)

    def mark_recalled(self, ids: list[int], when: float | None=None) -> None:
        return self.repos.memory.mark_recalled(ids, when)

    def find_action_memory(self, *, session_id: str, persona_id: str, node_id: str, content: str, since: float, scope: str | None=None) -> dict[str, Any] | None:
        return self.repos.memory.find_action_memory(session_id=session_id, persona_id=persona_id, node_id=node_id, content=content, since=since, scope=scope)

    def touch_action_memory(self, memory_id: int, *, when: float | None=None) -> None:
        return self.repos.memory.touch_action_memory(memory_id, when=when)

    def fold_memory(self, memory_id: int, *, text: str='', when: float | None=None) -> None:
        return self.repos.memory.fold_memory(memory_id, text=text, when=when)

    def delete_memories(self, *, memory_id: int | None=None, session_id: str | None=None, persona_id: str | None=None, user_id: str | None=None, node_id: str | None=None, topic: str | None=None) -> int:
        return self.repos.memory.delete_memories(memory_id=memory_id, session_id=session_id, persona_id=persona_id, user_id=user_id, node_id=node_id, topic=topic)

    def delete_memories_by_ids(self, ids: list[int]) -> int:
        return self.repos.memory.delete_memories_by_ids(ids)

    def clear_memories(self, session_id: str | None=None) -> int:
        return self.repos.memory.clear_memories(session_id)

    def delete_events_by_ids(self, ids: list[int]) -> int:
        return self.repos.event_log.delete_events_by_ids(ids)

    def clear_events(self, session_id: str | None=None) -> int:
        return self.repos.event_log.clear_events(session_id)

    def memory_stats(self, session_id: str | None=None, session_ids: list[str] | None=None) -> dict[str, Any]:
        return self.repos.memory.memory_stats(session_id, session_ids)

    def decay_memories(self, *, session_id: str, half_life_days: float=30.0, floor: float=0.1, idle_days: float=30.0, now: float | None=None, limit: int=5000) -> int:
        return self.repos.memory.decay_memories(session_id=session_id, half_life_days=half_life_days, floor=floor, idle_days=idle_days, now=now, limit=limit)

    def upsert_relation(self, *, session_id: str, persona_id: str, user_id: str, memories: list[str] | None=None, affinity: float | None=None) -> None:
        return self.repos.profile.upsert_relation(session_id=session_id, persona_id=persona_id, user_id=user_id, memories=memories, affinity=affinity)

    def get_relation(self, *, session_id: str, persona_id: str, user_id: str) -> dict[str, Any] | None:
        return self.repos.profile.get_relation(session_id=session_id, persona_id=persona_id, user_id=user_id)

    def get_user_profile(self, *, group_id: str, user_id: str) -> dict[str, Any] | None:
        return self.repos.profile.get_user_profile(group_id=group_id, user_id=user_id)

    def profile_rows_for_user(self, *, user_id: str, limit: int=50) -> list[dict[str, Any]]:
        return self.repos.profile.profile_rows_for_user(user_id=user_id, limit=limit)

    def list_user_profiles(self, *, group_id: str, limit: int=200) -> list[dict[str, Any]]:
        return self.repos.profile.list_user_profiles(group_id=group_id, limit=limit)

    def upsert_user_profile(self, *, group_id: str, user_id: str, payload: dict[str, Any], affinity: float, first_seen_at: float, last_seen_at: float, message_count: int, digest: str) -> None:
        return self.repos.profile.upsert_user_profile(group_id=group_id, user_id=user_id, payload=payload, affinity=affinity, first_seen_at=first_seen_at, last_seen_at=last_seen_at, message_count=message_count, digest=digest)

    def delete_user_profile(self, *, group_id: str, user_id: str) -> int:
        return self.repos.profile.delete_user_profile(group_id=group_id, user_id=user_id)

    def add_user_fact(self, *, group_id: str, user_id: str, kind: str='other', text: str, evidence: str='', context: str='', confidence: float=0.6, status: str='active', source_session: str='', pinned: bool=False, mentions: list[str] | None=None, first_at: float | None=None, expires_at: float=0.0) -> int:
        return self.repos.profile.add_user_fact(group_id=group_id, user_id=user_id, kind=kind, text=text, evidence=evidence, context=context, confidence=confidence, status=status, source_session=source_session, pinned=pinned, mentions=mentions, first_at=first_at, expires_at=expires_at)

    def list_user_facts(self, *, group_id: str, user_id: str, statuses: list[str] | None=None, limit: int=200, include_superseded: bool=False) -> list[dict[str, Any]]:
        return self.repos.profile.list_user_facts(group_id=group_id, user_id=user_id, statuses=statuses, limit=limit, include_superseded=include_superseded)

    def list_group_facts(self, *, group_id: str, user_ids: list[str], limit: int=120) -> list[dict[str, Any]]:
        return self.repos.profile.list_group_facts(group_id=group_id, user_ids=user_ids, limit=limit)

    def update_user_fact(self, *, fact_id: int, text: str | None=None, kind: str | None=None, status: str | None=None, pinned: bool | None=None, confidence: float | None=None, last_confirmed_at: float | None=None, expires_at: float | None=None) -> bool:
        return self.repos.profile.update_user_fact(fact_id=fact_id, text=text, kind=kind, status=status, pinned=pinned, confidence=confidence, last_confirmed_at=last_confirmed_at, expires_at=expires_at)

    def delete_user_fact(self, *, fact_id: int) -> bool:
        return self.repos.profile.delete_user_fact(fact_id=fact_id)

    def supersede_user_fact(self, *, fact_id: int, by: object='', when: float | None=None, why: str='', via: str='rule', group_id: str='', user_id: str='') -> bool:
        return self.repos.profile.supersede_user_fact(fact_id=fact_id, by=by, when=when, why=why, via=via, group_id=group_id, user_id=user_id)

    def restore_user_fact(self, *, fact_id: int, when: float | None=None) -> bool:
        return self.repos.profile.restore_user_fact(fact_id=fact_id, when=when)

    def add_user_bond(self, *, group_id: str, user_id: str, type: str, slot: str='', status: str='current', since: float=0.0, evidence: str='', confidence: float=0.6, asserted_by: str='') -> int:
        return self.repos.profile.add_user_bond(group_id=group_id, user_id=user_id, type=type, slot=slot, status=status, since=since, evidence=evidence, confidence=confidence, asserted_by=asserted_by)

    def list_user_bonds(self, *, group_id: str, user_id: str='', statuses: list[str] | None=None, limit: int=200) -> list[dict[str, Any]]:
        return self.repos.profile.list_user_bonds(group_id=group_id, user_id=user_id, statuses=statuses, limit=limit)

    def get_user_bond(self, *, bond_id: int) -> dict[str, Any] | None:
        return self.repos.profile.get_user_bond(bond_id=bond_id)

    def close_user_bond(self, *, bond_id: int, until: float | None=None, status: str='past') -> bool:
        return self.repos.profile.close_user_bond(bond_id=bond_id, until=until, status=status)

    def delete_user_bond(self, *, bond_id: int) -> bool:
        return self.repos.profile.delete_user_bond(bond_id=bond_id)

    def add_affinity_log(self, *, group_id: str, user_id: str, delta: float, value_after: float, reason: str='', source: str='', at: float | None=None) -> int:
        return self.repos.profile.add_affinity_log(group_id=group_id, user_id=user_id, delta=delta, value_after=value_after, reason=reason, source=source, at=at)

    def list_affinity_logs(self, *, group_id: str, user_id: str, limit: int=50) -> list[dict[str, Any]]:
        return self.repos.profile.list_affinity_logs(group_id=group_id, user_id=user_id, limit=limit)

    def add_trust_observation(self, *, group_id: str, person_id: str, delta: float, kind: str='advice', value_after: float=0.0, evidence: str='', source_kind: str='', source_id: str='', reason: str='', applied: bool=True, at: float | None=None) -> bool:
        return self.repos.profile.add_trust_observation(group_id=group_id, person_id=person_id, delta=delta, kind=kind, value_after=value_after, evidence=evidence, source_kind=source_kind, source_id=source_id, reason=reason, applied=applied, at=at)

    def list_trust_observations(self, *, group_id: str, person_id: str, limit: int=20) -> list[dict[str, Any]]:
        return self.repos.profile.list_trust_observations(group_id=group_id, person_id=person_id, limit=limit)

    def add_event(self, *, session_id: str, persona_id: str='', world_time: int=0, event_type: str, detail: dict[str, Any] | None=None, tool_call_id: str='', origin_session: str='') -> int:
        return self.repos.event_log.add_event(session_id=session_id, persona_id=persona_id, world_time=world_time, event_type=event_type, detail=detail, tool_call_id=tool_call_id, origin_session=origin_session)

    def get_image_caption(self, *, fingerprint: str, max_age_seconds: float=0.0) -> dict[str, Any] | None:
        return self.repos.memory.get_image_caption(fingerprint=fingerprint, max_age_seconds=max_age_seconds)

    def put_image_caption(self, *, fingerprint: str, caption: str, prefix: str='', model: str='') -> None:
        return self.repos.memory.put_image_caption(fingerprint=fingerprint, caption=caption, prefix=prefix, model=model)

    def touch_image_caption(self, *, fingerprint: str) -> None:
        return self.repos.memory.touch_image_caption(fingerprint=fingerprint)

    def trim_image_cache(self, *, keep: int, max_age_seconds: float=0.0) -> int:
        return self.repos.memory.trim_image_cache(keep=keep, max_age_seconds=max_age_seconds)

    def image_cache_stats(self) -> dict[str, Any]:
        return self.repos.memory.image_cache_stats()

    def record_image_caption_failures(self, fingerprints: list[str], reason: str, ttl_seconds: float) -> int:
        return self.repos.memory.record_image_caption_failures(fingerprints, reason, ttl_seconds)

    def recent_image_caption_failures(self, fingerprints: list[str], ttl_seconds: float) -> list[str]:
        return self.repos.memory.recent_image_caption_failures(fingerprints, ttl_seconds)

    def clear_image_caption_failures(self, fingerprints: list[str]) -> int:
        return self.repos.memory.clear_image_caption_failures(fingerprints)

    def get_forward_summary(self, *, fingerprint: str, max_age_seconds: float=0.0) -> dict[str, Any] | None:
        return self.repos.memory.get_forward_summary(fingerprint=fingerprint, max_age_seconds=max_age_seconds)

    def put_forward_summary(self, *, fingerprint: str, summary: str, model: str='') -> None:
        return self.repos.memory.put_forward_summary(fingerprint=fingerprint, summary=summary, model=model)

    def touch_forward_summary(self, *, fingerprint: str) -> None:
        return self.repos.memory.touch_forward_summary(fingerprint=fingerprint)

    def trim_forward_cache(self, *, keep: int, max_age_seconds: float=0.0) -> int:
        return self.repos.memory.trim_forward_cache(keep=keep, max_age_seconds=max_age_seconds)

    def add_state_history(self, *, session_id: str, world_time: int=0, at: float, values: dict[str, Any] | None=None) -> None:
        return self.repos.state_kv.add_state_history(session_id=session_id, world_time=world_time, at=at, values=values)

    def query_state_history(self, *, session_id: str, since: float=0.0, limit: int=6000) -> list[dict[str, Any]]:
        return self.repos.state_kv.query_state_history(session_id=session_id, since=since, limit=limit)

    def trim_state_history(self, *, session_id: str, keep: int) -> int:
        return self.repos.state_kv.trim_state_history(session_id=session_id, keep=keep)

    def trim_state_history_before(self, *, before: float) -> int:
        return self.repos.state_kv.trim_state_history_before(before=before)

    def trim_events_before(self, *, before: float) -> int:
        return self.repos.event_log.trim_events_before(before=before)

    def count_decision_batches(self) -> int:
        return self.repos.topic.count_decision_batches()

    def trim_decision_batches(self, *, before: float) -> int:
        return self.repos.topic.trim_decision_batches(before=before)

    def reap_orphan_decisions(self, *, now: float=0.0, limit: int=5000) -> int:
        return self.repos.topic.reap_orphan_decisions(now=now, limit=limit)

    def query_events(self, *, session_id: str | None=None, limit: int=100, event_type: str | None=None, keyword: str | None=None, before_id: int | None = None, after_id: int | None = None, tool_call_id: str | None=None) -> list[dict[str, Any]]:
        return self.repos.event_log.query_events(session_id=session_id, limit=limit, event_type=event_type, keyword=keyword, before_id=before_id, after_id=after_id, tool_call_id=tool_call_id)

    def count_events_since(self, *, event_type: str, since: float, session_id: str | None=None) -> int:
        return self.repos.event_log.count_events_since(event_type=event_type, since=since, session_id=session_id)

    def list_agent_runs(self, *, session_id: str | None=None, limit: int=50, before_id: int | None=None, only_failed: bool=False) -> list[dict[str, Any]]:
        return self.repos.event_log.list_agent_runs(session_id=session_id, limit=limit, before_id=before_id, only_failed=only_failed)

    def prune_events(self, keep_per_session: int=500) -> None:
        return self.repos.event_log.prune_events(keep_per_session)

    @classmethod
    def tool_receipt_keep_for(cls, keep: int) -> int:
        return EventLogRepository.tool_receipt_keep_for(keep)

    def prune_session_events(self, session_id: str, keep: int=1500, *, receipt_keep: int | None=None) -> int:
        return self.repos.event_log.prune_session_events(session_id, keep, receipt_keep=receipt_keep)

    def prune_orphan_events(self, *, before: float, limit: int=1000) -> int:
        return self.repos.event_log.prune_orphan_events(before=before, limit=limit)

    def ensure_incremental_vacuum(self, *, data_dir: str='', disk_usage: Any=None) -> dict[str, Any]:
        return self.repos.state_kv.ensure_incremental_vacuum(data_dir=data_dir, disk_usage=disk_usage)

    def incremental_vacuum(self, *, max_pages: int | None=None, deadline_seconds: float | None=None) -> dict[str, Any]:
        return self.repos.state_kv.incremental_vacuum(max_pages=max_pages, deadline_seconds=deadline_seconds)

    def freelist_snapshot(self) -> dict[str, int]:
        return self.repos.state_kv.freelist_snapshot()

    def event_types(self, *, session_id: str | None=None) -> list[str]:
        return self.repos.event_log.event_types(session_id=session_id)

    def mark_schedule_fired(self, *, session_id: str, schedule_id: str, day_key: str, slot: str='') -> bool:
        return self.repos.state_kv.mark_schedule_fired(session_id=session_id, schedule_id=schedule_id, day_key=day_key, slot=slot)

    def schedule_fire_stats(self, *, session_id: str, schedule_id: str, day_key: str) -> dict[str, Any]:
        return self.repos.state_kv.schedule_fire_stats(session_id=session_id, schedule_id=schedule_id, day_key=day_key)

    def clear_schedule_fires(self, older_than_days: int=7) -> None:
        return self.repos.state_kv.clear_schedule_fires(older_than_days)

    def kv_get(self, key: str, default: Any=None) -> Any:
        return self.repos.state_kv.kv_get(key, default)

    def kv_set(self, key: str, value: Any) -> None:
        return self.repos.state_kv.kv_set(key, value)

    def kv_put_if_absent(self, key: str, value: dict[str, Any]) -> dict[str, Any]:
        return self.repos.state_kv.kv_put_if_absent(key, value)

    def claim_agent_report_retry(self, now: float) -> dict[str, Any] | None:
        return self.repos.state_kv.claim_agent_report_retry(now)

    def check_agent_report(self, task_id: str, phase: str, stamp: float, result: str) -> bool:
        return self.repos.state_kv.check_agent_report(task_id, phase, stamp, result)

    def recover_agent_reports(self, now: float) -> None:
        self.repos.state_kv.recover_agent_reports(now)

    def recover_unclaimed_agent_reports(self, now: float) -> None:
        self.repos.state_kv.recover_unclaimed_agent_reports(now)

    def kv_delete(self, key: str) -> None:
        return self.repos.state_kv.kv_delete(key)

    def record_source_event(self, event: Any) -> bool:
        return self.repos.topic.record_source_event(event)

    def get_source_event(self, event_id: str) -> dict[str, Any] | None:
        return self.repos.topic.get_source_event(event_id)

    def set_source_event_visibility(self, event: Any, visibility: Any) -> bool:
        return self.repos.topic.set_source_event_visibility(event, visibility)

    def source_event_visibility(self, event_id: str) -> dict[str, Any]:
        return self.repos.topic.source_event_visibility(event_id)

    def source_events_visibility(self, event_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        return self.repos.topic.source_events_visibility(event_ids)

    def retract_source_event(self, event_id: str, *, now: float=0.0) -> list[str]:
        return self.repos.topic.retract_source_event(event_id, now=now)

    def list_source_events(self, *, scope_id: str='', since: float=0.0, limit: int=100) -> list[dict[str, Any]]:
        return self.repos.topic.list_source_events(scope_id=scope_id, since=since, limit=limit)

    def list_source_events_window(
        self,
        *,
        after_seq: int = 0,
        to_seq: int = 0,
        limit: int = 200,
        scope_id: str = "",
        session_ids: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self.repos.topic.list_source_events_window(
            after_seq=after_seq,
            to_seq=to_seq,
            limit=limit,
            scope_id=scope_id,
            session_ids=session_ids,
        )

    def latest_source_event_seq(self) -> int:
        return self.repos.topic.latest_source_event_seq()

    def count_source_events(self, *, scope_id: str='') -> int:
        return self.repos.topic.count_source_events(scope_id=scope_id)

    def record_operations(self, keys: Iterable[str], *, kind: str='', session_id: str='', now: float=0.0) -> set[str]:
        return self.repos.topic.record_operations(keys, kind=kind, session_id=session_id, now=now)

    def has_operation(self, key: str) -> bool:
        return self.repos.topic.has_operation(key)

    def list_applied_operations(self, *, session_id: str='', limit: int=200) -> list[dict[str, Any]]:
        return self.repos.topic.list_applied_operations(session_id=session_id, limit=limit)

    def attach_operation(self, event_id: str, operation_id: str) -> bool:
        return self.repos.topic.attach_operation(event_id, operation_id)

    def find_event_by_operation(self, operation_id: str) -> dict[str, Any] | None:
        return self.repos.topic.find_event_by_operation(operation_id)

    def get_schema_version(self) -> int:
        return self.repos.state_kv.get_schema_version()

    def record_share(self, share: Any) -> bool:
        return self.repos.topic.record_share(share)

    def get_share(self, share_id: str) -> dict[str, Any] | None:
        return self.repos.topic.get_share(share_id)

    def list_shares(self, *, scope_id: str='', source_id: str='', session_id: str='', limit: int=100) -> list[dict[str, Any]]:
        return self.repos.topic.list_shares(scope_id=scope_id, source_id=source_id, session_id=session_id, limit=limit)

    def count_shares(self, *, scope_id: str='', source_id: str='', session_id: str='') -> int:
        return self.repos.topic.count_shares(scope_id=scope_id, source_id=source_id, session_id=session_id)

    def shares_for_source(self, source_id: str, *, revision: int | None=None) -> list[dict[str, Any]]:
        return self.repos.topic.shares_for_source(source_id, revision=revision)

    def mark_share_sent(self, share_id: str, *, status: str='', platform_message_ids: Any=(), sent_at: float | None=None) -> bool:
        return self.repos.topic.mark_share_sent(share_id, status=status, platform_message_ids=platform_message_ids, sent_at=sent_at)

    def record_topic(self, topic: Any) -> bool:
        return self.repos.topic.record_topic(topic)

    def get_topic(self, topic_id: str) -> dict[str, Any] | None:
        return self.repos.topic.get_topic(topic_id)

    def list_topics(self, *, session_id: str='', scope_id: str='', status: str='', cursor: str='', now: float=0.0, limit: int=100, source_kind: str='') -> list[dict[str, Any]]:
        return self.repos.topic.list_topics(session_id=session_id, scope_id=scope_id, status=status, cursor=cursor, now=now, limit=limit, source_kind=source_kind)

    def list_visible_topics(self, *, session_id: str='', scope_id: str='', status: str='', now: float=0.0, limit: int=100) -> list[dict[str, Any]]:
        return self.repos.topic.list_visible_topics(session_id=session_id, scope_id=scope_id, status=status, now=now, limit=limit)

    def count_topics(self, *, session_id: str='', scope_id: str='', status: str='', source_kind: str='', now: float=0.0) -> int:
        return self.repos.topic.count_topics(session_id=session_id, scope_id=scope_id, status=status, source_kind=source_kind, now=now)

    def update_topic(self, topic: Any, *, expected_version: int | None=None) -> bool:
        return self.repos.topic.update_topic(topic, expected_version=expected_version)

    def expire_topics_due(self, *, now: float) -> int:
        return self.repos.topic.expire_topics_due(now=now)

    def delete_topic(self, topic_id: str, *, soft: bool=True) -> bool:
        return self.repos.topic.delete_topic(topic_id, soft=soft)

    def record_claim(self, claim: Any) -> bool:
        return self.repos.topic.record_claim(claim)

    def get_claim(self, claim_id: str) -> dict[str, Any] | None:
        return self.repos.topic.get_claim(claim_id)

    def list_claims(self, *, source_id: str='', session_id: str='', status: str='', limit: int=100) -> list[dict[str, Any]]:
        return self.repos.topic.list_claims(source_id=source_id, session_id=session_id, status=status, limit=limit)

    def update_claim(self, claim: Any) -> bool:
        return self.repos.topic.update_claim(claim)

    def expire_claims(self, *, now: float, ttl: float | None=None) -> int:
        return self.repos.topic.expire_claims(now=now, ttl=ttl)

    def upsert_topic_vector(self, **kwargs: Any) -> bool:
        return self.repos.topic.upsert_topic_vector(**kwargs)

    def get_topic_vector(self, topic_id: str, information_revision: int, provider_id: str, space_fingerprint: str, recipe_version: str) -> dict[str, Any] | None:
        return self.repos.topic.get_topic_vector(topic_id, information_revision, provider_id, space_fingerprint, recipe_version)

    def delete_topic_vectors(self, topic_id: str) -> int:
        return self.repos.topic.delete_topic_vectors(topic_id)

    def count_topic_vectors(self, **kwargs: Any) -> int:
        return self.repos.topic.count_topic_vectors(**kwargs)

    def list_topic_vectors(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.topic.list_topic_vectors(**kwargs)

    def enqueue_topic_index(self, **kwargs: Any) -> bool:
        return self.repos.topic.enqueue_topic_index(**kwargs)

    def claim_topic_index_due(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.topic.claim_topic_index_due(**kwargs)

    def mark_topic_index(self, row_id: int, **kwargs: Any) -> bool:
        return self.repos.topic.mark_topic_index(row_id, **kwargs)

    def count_pending_topic_index(self, **kwargs: Any) -> int:
        return self.repos.topic.count_pending_topic_index(**kwargs)

    def clear_topic_index(self, **kwargs: Any) -> int:
        return self.repos.topic.clear_topic_index(**kwargs)

    def list_topic_ids_for_scope(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.topic.list_topic_ids_for_scope(**kwargs)

    def list_topic_vectors_for_topics(self, topic_ids: Iterable[str], **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.topic.list_topic_vectors_for_topics(topic_ids, **kwargs)

    def delete_topic_vectors_for_scope(self, **kwargs: Any) -> int:
        return self.repos.topic.delete_topic_vectors_for_scope(**kwargs)

    def upsert_memory_vector(self, **kwargs: Any) -> bool:
        return self.repos.memory.upsert_memory_vector(**kwargs)

    def list_memory_vectors_for(self, memory_ids: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.memory.list_memory_vectors_for(memory_ids, **kwargs)

    def ensure_memory_vectors(self) -> None:
        return self.repos.memory.ensure_memory_vectors()

    def count_memory_vectors(self, **kwargs: Any) -> int:
        return self.repos.memory.count_memory_vectors(**kwargs)

    def delete_memory_vectors_for_space(self, **kwargs: Any) -> int:
        return self.repos.memory.delete_memory_vectors_for_space(**kwargs)

    def delete_memory_vectors_not_in_space(self, **kwargs: Any) -> int:
        return self.repos.memory.delete_memory_vectors_not_in_space(**kwargs)

    def topics_missing_vectors(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.topic.topics_missing_vectors(**kwargs)

    def enqueue_config_index(self, **kwargs: Any) -> bool:
        return self.repos.agent_knowledge.enqueue_config_index(**kwargs)

    def save_vw_skill(self, row: Mapping[str, Any], *, insert_only: bool = False, parent=None) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.save_vw_skill(row, insert_only=insert_only, parent=parent)

    def get_vw_skill(self, skill_id: str) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.get_vw_skill(skill_id)

    def list_vw_skills(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_vw_skills(**kwargs)

    def delete_vw_skill(self, skill_id: str) -> bool:
        return self.repos.agent_knowledge.delete_vw_skill(skill_id)

    def bump_vw_skills_usage(self, skill_ids: Any, *, now: float = 0.0) -> int:
        return self.repos.agent_knowledge.bump_vw_skills_usage(skill_ids, now=now)

    def save_capability_experience(self, row: Mapping[str, Any], *, expected=None) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.save_capability_experience(row, expected=expected)

    def get_capability_experience(self, experience_id: str) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.get_capability_experience(experience_id)

    def list_capability_experiences(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_capability_experiences(**kwargs)

    def list_unfinished_tasks(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_unfinished_tasks(**kwargs)

    def open_follow_up(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.profile.open_follow_up(**kwargs)

    def get_open_follow_up(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.profile.get_open_follow_up(**kwargs)

    def list_due_follow_ups(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.profile.list_due_follow_ups(**kwargs)

    def bump_follow_up(self, follow_up_id: Any, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.profile.bump_follow_up(follow_up_id, **kwargs)

    def close_follow_up(self, follow_up_id: Any, **kwargs: Any) -> int:
        return self.repos.profile.close_follow_up(follow_up_id, **kwargs)

    def cancel_follow_ups(self, **kwargs: Any) -> int:
        return self.repos.profile.cancel_follow_ups(**kwargs)

    def add_commitment(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.profile.add_commitment(**kwargs)

    def due_commitments(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.profile.due_commitments(**kwargs)

    def list_commitments(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.profile.list_commitments(**kwargs)

    def nudge_commitment(self, commitment_id: Any, **kwargs: Any) -> int:
        return self.repos.profile.nudge_commitment(commitment_id, **kwargs)

    def close_commitment(self, commitment_id: Any, **kwargs: Any) -> int:
        return self.repos.profile.close_commitment(commitment_id, **kwargs)

    def upsert_temp_session(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.profile.upsert_temp_session(**kwargs)

    def get_temp_session(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.profile.get_temp_session(**kwargs)

    def list_temp_sessions(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.profile.list_temp_sessions(**kwargs)

    def list_due_temp_sessions(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.profile.list_due_temp_sessions(**kwargs)

    def bump_temp_session_rounds(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.profile.bump_temp_session_rounds(**kwargs)

    def finish_temp_session(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.profile.finish_temp_session(**kwargs)

    def extend_temp_session(self, **kwargs: Any) -> int:
        return self.repos.profile.extend_temp_session(**kwargs)

    def set_temp_session_archived(self, **kwargs: Any) -> int:
        return self.repos.profile.set_temp_session_archived(**kwargs)

    def set_temp_session_origin(self, **kwargs: Any) -> int:
        return self.repos.profile.set_temp_session_origin(**kwargs)

    def interrupt_running_tasks(self, *, now: Any=0.0) -> int:
        return self.repos.agent_knowledge.interrupt_running_tasks(now=now)

    def save_task_question(self, row: Mapping[str, Any]) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.save_task_question(row)

    def get_task_question(self, question_id: str) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.get_task_question(question_id)

    def list_open_questions(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_open_questions(**kwargs)

    def consume_task_question(self, question_id: str, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.consume_task_question(question_id, **kwargs)

    def expire_task_question(self, question_id: str, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.expire_task_question(question_id, **kwargs)

    def claim_waiting_task(self, task_id: str, revision: int, *, now: Any=0.0) -> bool:
        return self.repos.agent_knowledge.claim_waiting_task(task_id, revision, now=now)

    def list_waiting_tasks(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_waiting_tasks(**kwargs)

    def claim_config_index_due(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.claim_config_index_due(**kwargs)

    def mark_config_index(self, row_id: int, **kwargs: Any) -> bool:
        return self.repos.agent_knowledge.mark_config_index(row_id, **kwargs)

    def release_config_index_lease(self, row_id: int, **kwargs: Any) -> bool:
        return self.repos.agent_knowledge.release_config_index_lease(row_id, **kwargs)

    def complete_config_index(self, row_id: int, **kwargs: Any) -> str:
        return self.repos.agent_knowledge.complete_config_index(row_id, **kwargs)

    def fail_config_index(self, row_id: int, **kwargs: Any) -> bool:
        return self.repos.agent_knowledge.fail_config_index(row_id, **kwargs)

    def has_newer_config_index(self, row_id: int) -> bool:
        return self.repos.agent_knowledge.has_newer_config_index(row_id)

    def apply_config_index_result(self, row_id: int, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.apply_config_index_result(row_id, **kwargs)

    def invalidate_config_index(self, **kwargs: Any) -> int:
        return self.repos.agent_knowledge.invalidate_config_index(**kwargs)

    def recover_config_index_leases(self, **kwargs: Any) -> int:
        return self.repos.agent_knowledge.recover_config_index_leases(**kwargs)

    def count_config_index(self, **kwargs: Any) -> int:
        return self.repos.agent_knowledge.count_config_index(**kwargs)

    def list_config_index_rows(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_config_index_rows(**kwargs)

    def get_config_index_row(self, row_id: int) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.get_config_index_row(row_id)

    def clear_config_index(self, **kwargs: Any) -> int:
        return self.repos.agent_knowledge.clear_config_index(**kwargs)

    def drop_superseded_topic_index(self, **kwargs: Any) -> dict[str, int]:
        return self.repos.topic.drop_superseded_topic_index(**kwargs)

    def insert_meme_asset(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.meme.insert_meme_asset(**kwargs)

    def get_meme_asset(self, media_id: str) -> dict[str, Any] | None:
        return self.repos.meme.get_meme_asset(media_id)

    def list_meme_assets(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.meme.list_meme_assets(**kwargs)

    def cleanup_meme_assets(self, **kwargs: Any) -> int:
        return self.repos.meme.cleanup_meme_assets(**kwargs)

    def create_meme_entry(self, **kwargs: Any) -> dict[str, Any]:
        return self.repos.meme.create_meme_entry(**kwargs)

    def find_meme_entry_by_media(self, media_id: str) -> dict[str, Any] | None:
        return self.repos.meme.find_meme_entry_by_media(media_id)

    def assign_meme_id(self) -> str:
        return self.repos.meme.assign_meme_id()

    def get_meme_entry(self, entry_id: str) -> dict[str, Any] | None:
        return self.repos.meme.get_meme_entry(entry_id)

    def list_meme_entries(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.meme.list_meme_entries(**kwargs)

    def count_meme_entries(self, **kwargs: Any) -> int:
        return self.repos.meme.count_meme_entries(**kwargs)

    def update_meme_entry(self, entry_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.repos.meme.update_meme_entry(entry_id, **kwargs)

    def replace_meme_entry_media(self, entry_id: str, media_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.repos.meme.replace_meme_entry_media(entry_id, media_id, **kwargs)

    def set_meme_entry_status(self, entry_id: str, status: str, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.meme.set_meme_entry_status(entry_id, status, **kwargs)

    def delete_meme_entry(self, entry_id: str, **kwargs: Any) -> bool:
        return self.repos.meme.delete_meme_entry(entry_id, **kwargs)

    def purge_meme_entry(self, entry_id: str) -> bool:
        return self.repos.meme.purge_meme_entry(entry_id)

    def add_meme_source(self, **kwargs: Any) -> int:
        return self.repos.meme.add_meme_source(**kwargs)

    def list_meme_sources(self, entry_id: str) -> list[dict[str, Any]]:
        return self.repos.meme.list_meme_sources(entry_id)

    def meme_scope_set(self, entry_id: str) -> list[str]:
        return self.repos.meme.meme_scope_set(entry_id)

    def list_meme_vectors_for_entries(self, entry_ids: Iterable[str], **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.meme.list_meme_vectors_for_entries(entry_ids, **kwargs)

    def upsert_meme_vector(self, **kwargs: Any) -> bool:
        return self.repos.meme.upsert_meme_vector(**kwargs)

    def delete_meme_vectors_for_entries(self, entry_ids: Iterable[str], **kwargs: Any) -> int:
        return self.repos.meme.delete_meme_vectors_for_entries(entry_ids, **kwargs)

    def count_meme_vectors(self, **kwargs: Any) -> int:
        return self.repos.meme.count_meme_vectors(**kwargs)

    def meme_entries_missing_vectors(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.meme.meme_entries_missing_vectors(**kwargs)

    def update_meme_variant_relation(self, entry_a: Any, entry_b: Any, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.meme.update_meme_variant_relation(entry_a, entry_b, **kwargs)

    def add_meme_collect_candidate(self, **kwargs: Any) -> bool:
        return self.repos.meme.add_meme_collect_candidate(**kwargs)

    def revive_meme_collect_candidate(self, **kwargs: Any) -> bool:
        return self.repos.meme.revive_meme_collect_candidate(**kwargs)

    def fill_meme_collect_captions(self, **kwargs: Any) -> int:
        return self.repos.meme.fill_meme_collect_captions(**kwargs)

    def list_meme_collect_candidates(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.meme.list_meme_collect_candidates(**kwargs)

    def count_meme_collect_candidates(self, **kwargs: Any) -> int:
        return self.repos.meme.count_meme_collect_candidates(**kwargs)

    def assign_meme_collect_refs(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.meme.assign_meme_collect_refs(**kwargs)

    def release_meme_collect_refs(self, **kwargs: Any) -> int:
        return self.repos.meme.release_meme_collect_refs(**kwargs)

    def finish_meme_collect_candidates(self, **kwargs: Any) -> int:
        return self.repos.meme.finish_meme_collect_candidates(**kwargs)

    def expire_meme_collect_candidates(self, **kwargs: Any) -> int:
        return self.repos.meme.expire_meme_collect_candidates(**kwargs)

    def add_meme_collect_review(self, **kwargs: Any) -> dict[str, Any]:
        return self.repos.meme.add_meme_collect_review(**kwargs)

    def count_meme_collect_reviews(self, **kwargs: Any) -> int:
        return self.repos.meme.count_meme_collect_reviews(**kwargs)

    def last_meme_collect_review(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.meme.last_meme_collect_review(**kwargs)

    def meme_collect_inventory(self, **kwargs: Any) -> dict[str, Any]:
        return self.repos.meme.meme_collect_inventory(**kwargs)

    def save_experience(self, experience: Mapping[str, Any]) -> dict[str, Any] | None:
        return self.repos.topic.save_experience(experience)

    def get_experience(self, experience_id: Any) -> dict[str, Any] | None:
        return self.repos.topic.get_experience(experience_id)

    def list_experiences(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.topic.list_experiences(**kwargs)

    def count_experiences(self, **kwargs: Any) -> int:
        return self.repos.topic.count_experiences(**kwargs)

    def prune_experiences(self, **kwargs: Any) -> int:
        return self.repos.topic.prune_experiences(**kwargs)

    def add_meme_variant(self, **kwargs: Any) -> dict[str, Any]:
        return self.repos.meme.add_meme_variant(**kwargs)

    def list_meme_variants(self, entry_id: str) -> list[dict[str, Any]]:
        return self.repos.meme.list_meme_variants(entry_id)

    def remove_meme_variant(self, entry_id: str, other_id: str, **kwargs: Any) -> bool:
        return self.repos.meme.remove_meme_variant(entry_id, other_id, **kwargs)

    def add_meme_usage(self, **kwargs: Any) -> int:
        return self.repos.meme.add_meme_usage(**kwargs)

    def list_meme_usage(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.meme.list_meme_usage(**kwargs)

    def count_meme_usage(self, **kwargs: Any) -> int:
        return self.repos.meme.count_meme_usage(**kwargs)

    def claim_exposure(self, **kwargs: Any) -> dict[str, Any]:
        return self.repos.meme.claim_exposure(**kwargs)

    def mark_exposure(self, **kwargs: Any) -> bool:
        return self.repos.meme.mark_exposure(**kwargs)

    def release_exposure(self, **kwargs: Any) -> bool:
        return self.repos.meme.release_exposure(**kwargs)

    def get_exposure(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.meme.get_exposure(**kwargs)

    def find_exposure(self, occurrence_id: str) -> list[dict[str, Any]]:
        return self.repos.meme.find_exposure(occurrence_id)

    def mark_exposure_delivered(self, **kwargs: Any) -> bool:
        return self.repos.meme.mark_exposure_delivered(**kwargs)

    def mark_exposure_failed(self, **kwargs: Any) -> bool:
        return self.repos.meme.mark_exposure_failed(**kwargs)

    def count_exposures(self, **kwargs: Any) -> int:
        return self.repos.meme.count_exposures(**kwargs)

    def cleanup_meme_exposures(self, **kwargs: Any) -> int:
        return self.repos.meme.cleanup_meme_exposures(**kwargs)

    def cleanup_meme_usage(self, **kwargs: Any) -> int:
        return self.repos.meme.cleanup_meme_usage(**kwargs)

    def expire_agent_waiting_task(self, task_id: str, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.expire_agent_waiting_task(task_id, **kwargs)

    def enqueue_agent_batch(self, tasks, *, now):
        return self.repos.agent_knowledge.enqueue_agent_batch(tasks, now=now)

    def agent_queue_rows(self, **kwargs):
        return self.repos.agent_knowledge.agent_queue_rows(**kwargs)

    def claim_agent_queued(self, *args):
        return self.repos.agent_knowledge.claim_agent_queued(*args)

    def attach_agent_queue(self, *args, **kwargs):
        return self.repos.agent_knowledge.attach_agent_queue(*args, **kwargs)

    def edit_agent_queue(self, *args, **kwargs):
        return self.repos.agent_knowledge.edit_agent_queue(*args, **kwargs)

    def save_agent_task(self, task: Mapping[str, Any], *, now: Any=0.0) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.save_agent_task(task, now=now)

    def get_agent_task(self, task_id: Any) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.get_agent_task(task_id)

    def append_agent_task_text(self, *args: Any) -> bool:
        return self.repos.agent_knowledge.append_agent_task_text(*args)

    def list_agent_task_text(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_agent_task_text(*args, **kwargs)

    def load_agent_dialogue(self, *args: Any) -> str | None:
        return self.repos.agent_knowledge.load_agent_dialogue(*args)

    def save_agent_dialogue(self, *args: Any) -> bool:
        return self.repos.agent_knowledge.save_agent_dialogue(*args)

    def purge_agent_task_text(self) -> None:
        self.repos.agent_knowledge.purge_agent_task_text()

    def agent_task_events(self, session_id: str, task_id: str) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.agent_task_events(session_id, task_id)

    def list_agent_tasks(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_agent_tasks(**kwargs)

    def unfinished_agent_tasks(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.unfinished_agent_tasks(**kwargs)

    def insert_agent_artifact(self, artifact: Mapping[str, Any]) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.insert_agent_artifact(artifact)

    def get_agent_artifact(self, artifact_id: Any) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.get_agent_artifact(artifact_id)

    def list_agent_artifacts(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_agent_artifacts(**kwargs)

    def mark_agent_artifact_sent(self, artifact_id: Any, *, now: Any=0.0) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.mark_agent_artifact_sent(artifact_id, now=now)

    def prune_agent_artifacts(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.prune_agent_artifacts(**kwargs)

    def query_topics_metadata(self, **kwargs: Any) -> dict[str, Any]:
        return self.repos.topic.query_topics_metadata(**kwargs)

    def resolve_topic_page_now(self, **kwargs: Any) -> float:
        return self.repos.topic.resolve_topic_page_now(**kwargs)

    def list_topics_page(self, **kwargs: Any) -> dict[str, Any]:
        return self.repos.topic.list_topics_page(**kwargs)

    def get_source_events_by_ids(self, event_ids: Iterable[str], **kwargs: Any) -> dict[str, Any]:
        return self.repos.topic.get_source_events_by_ids(event_ids, **kwargs)

    def shares_for_sources(self, source_ids: Iterable[str], **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.topic.shares_for_sources(source_ids, **kwargs)

    def get_topic_snapshot(self, topic_ids: Iterable[str], **kwargs: Any) -> dict[str, Any]:
        return self.repos.topic.get_topic_snapshot(topic_ids, **kwargs)

    def begin_decision(self, decision_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.repos.topic.begin_decision(decision_id, **kwargs)

    def cancel_plan_execution(self, execution_id: str, *, association: dict[str, Any], now: float) -> dict[str, Any]:
        return self.repos.topic.cancel_plan_execution(execution_id, association=association, now=now)

    def cancel_decision_for_regeneration(self, decision_id: str, *, now: float) -> bool:
        return self.repos.topic.cancel_decision_for_regeneration(decision_id, now=now)

    def seal_outbox(self, decision_id: str, *, now: float) -> bool:
        return self.repos.topic.seal_outbox(decision_id, now=now)

    def extend_decision_inputs(self, decision_id: str, *, event_ids: Iterable[str], now: float) -> bool:
        return self.repos.topic.extend_decision_inputs(decision_id, event_ids=event_ids, now=now)

    def finalize_segment_exposure(self, segment_id: str, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.topic.finalize_segment_exposure(segment_id, **kwargs)

    def get_decision(self, decision_id: str) -> dict[str, Any] | None:
        return self.repos.topic.get_decision(decision_id)

    def set_decision_status(self, decision_id: str, status: str, **kwargs: Any) -> dict[str, Any]:
        return self.repos.topic.set_decision_status(decision_id, status, **kwargs)

    def get_processed_cursor(self, **kwargs: Any) -> int:
        return self.repos.topic.get_processed_cursor(**kwargs)

    def event_processing_status(self, event_id: str, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.topic.event_processing_status(event_id, **kwargs)

    def prepare_outbox_segment(self, segment_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.repos.topic.prepare_outbox_segment(segment_id, **kwargs)

    def reject_generated_segment(self, segment_id: str, *, now: float=0.0) -> bool:
        return self.repos.topic.reject_generated_segment(segment_id, now=now)

    def begin_segment_send(self, segment_id: str, **kwargs: Any) -> bool:
        return self.repos.topic.begin_segment_send(segment_id, **kwargs)

    def record_segment_receipt(self, segment_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.repos.topic.record_segment_receipt(segment_id, **kwargs)

    def list_outbox_segments(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.topic.list_outbox_segments(**kwargs)

    def acquire_share_claim(self, **kwargs: Any) -> bool:
        return self.repos.topic.acquire_share_claim(**kwargs)

    def release_share_claim(self, **kwargs: Any) -> int:
        return self.repos.topic.release_share_claim(**kwargs)

    def processed_event_ids(self, event_ids: Iterable[str], **kwargs: Any) -> list[str]:
        return self.repos.topic.processed_event_ids(event_ids, **kwargs)

    def finish_decision(self, decision_id: str, status: str, **kwargs: Any) -> dict[str, Any]:
        return self.repos.topic.finish_decision(decision_id, status, **kwargs)

    def upsert_knowledge_card(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.repos.agent_knowledge.upsert_knowledge_card(**kwargs)

    def find_knowledge_cards(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.find_knowledge_cards(**kwargs)

    def touch_knowledge_card(self, card_id: Any, *, now: Any=0.0) -> bool:
        return self.repos.agent_knowledge.touch_knowledge_card(card_id, now=now)

    def expire_knowledge_cards(self, *, now: Any=0.0) -> int:
        return self.repos.agent_knowledge.expire_knowledge_cards(now=now)

    def list_knowledge_cards(self, session_id: Any, *, include_expired: bool=False) -> list[dict[str, Any]]:
        return self.repos.agent_knowledge.list_knowledge_cards(session_id, include_expired=include_expired)


class AsyncDatabase:
    """把同步 Database 包装成异步接口，避免阻塞 AstrBot 事件循环。"""

    def __init__(self, path: str | Path) -> None:
        self._db = Database(path)
        self._write_lock = asyncio.Lock()

    @property
    def raw(self) -> Database:
        return self._db

    async def close(self) -> None:
        await asyncio.to_thread(self._db.close)

    async def call(self, func_name: str, *args: Any, **kwargs: Any) -> Any:
        func = getattr(self._db, func_name)
        return await asyncio.to_thread(func, *args, **kwargs)

    async def run(self, func, *args: Any, **kwargs: Any) -> Any:
        return await asyncio.to_thread(func, *args, **kwargs)

    async def transaction(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """在**同一个事务**里跑一个同步函数（阶段F3）。

        ``func(conn, *args, **kwargs)`` 在写线程里执行；抛异常就整体回滚并把异常
        原样抛回来（调用方按"这次作业失败了"处理，不推进游标）。
        """

        return await asyncio.to_thread(
            self._db.in_transaction, lambda conn: func(conn, *args, **kwargs)
        )
