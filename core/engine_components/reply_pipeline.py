"""Engine subsystem: reply_pipeline."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import hashlib
import inspect
import json
import os
import random
import subprocess
import re
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..action_discovery import (
    ALLOWED_WRITE_FIELDS as DISCOVERY_ALLOWED_FIELDS,
    DISCOVERY_GENERATOR_VERSION,
    DISCOVERY_INPUT_FIELDS,
    LOCKABLE_FIELDS as DISCOVERY_LOCKABLE_FIELDS,
    apply_derived as apply_action_discovery,
    build_view as build_discovery_view,
    build_views as build_discovery_views,
    discovery_input_hash,
    discovery_of as discovery_derived,
    is_locked as discovery_field_locked,
    needs_refresh as discovery_needs_refresh,
    system_constraints as discovery_system_constraints,
)
from ..action_registry import (
    CONFLICT_EXT_SHADOWED,
    ActionRegistry,
    build_registry_from_host,
    definition_revision as registry_definition_revision,
    source_label as registry_source_label,
)
from ..action_selection import (
    PURPOSE_TEXT,
    build_candidates as build_action_candidates,
    filter_eligible as filter_action_candidates,
    layer_view as action_layer_view,
    reselect_once as reselect_action_once,
    select_from_view as select_action_from_view,
)
from .. import idle_activity as idle_pool
"""无聊上网池（T20）：池子的过滤与抽签是纯逻辑，引擎只负责喂时钟和留痕。"""
# B3/B4：任务账本（纯逻辑）、工具分档与产物路径策略、产物磁盘那一半。
# 用模块名而不是散开的符号：`allowed_tools` / `build_task` 这类名字在引擎里太容易被
# 别的同名东西顶掉（`tool_policy.allowed_tools` 就已经在用了），写全来源最稳。
from .. import agent_artifacts as agent_files
from .. import agency as agency_rules
from .. import intention_policy
from .. import commitments as commitment_rules
from .. import agent_tasks as agent_ledger, agent_supervision as supervision
from .. import experience_ledger
from ..calltrace import CallTrace
from .. import tool_catalog
from .. import action_purpose
from .. import task_bridge
from .. import task_questions
from .. import knowledge
from .. import knowledge_card
from .. import knowledge_review
from .. import context_pack
from .. import skills as skill_policy
from .. import experience_miner
from .. import tool_legacy
from .. import delivery
from .. import followup
# VW-T19：「在看的剧」这类连载进度（JSON 记录、集数单调推进）的纯逻辑
from .. import serial_state
from .. import history_lookup
from .. import plugin_forge as forge
from .. import agent_tools as agent_policy
from ..config_index_queue import ConfigIndexHandler, ConfigIndexQueue
from ..config_store import ConfigStore
from ..cron import occurrences_between, parse as parse_cron
from ..db import (
    MEME_EXPOSURE_DELIVERED,
    MEME_EXPOSURE_FAILED,
    MEME_ID_PREFIX,
    MEME_USAGE_ATTEMPTED,
    MEME_USAGE_FAILED,
    MEME_USAGE_REJECTED,
    MEME_USAGE_SENT,
    AsyncDatabase,
    encode_topic_cursor,
    silent_decision_reclaimable,
)
from ..defaults import DEFAULT_AGENT_MAX_STEPS, DEFAULT_WEATHER_PROMPT
from ..decider import DESIRE_CUDDLE, Decider, reply_willingness
from ..engagement import EngagementTracker
from ..events import (
    ABILITIES,
    ABILITY_LABELS,
    CONTRIBUTION_LABELS,
    EVENT_COST_DAY_LIMIT,
    EVENT_COST_ENERGY_FLOOR,
    EVENT_FAIL_METHOD_GAIN,
    EVENT_PHASES,
    EVENT_SPANS,
    EVENT_TOPIC_DAYS,
    KIND_NEED_INTERVENE,
    KIND_SOLO,
    MODE_IMAGINED,
    PHASE_ACT,
    PHASE_CLOSED,
    PHASE_COMMITTED,
    PHASE_DISCUSSING,
    PHASE_FOLLOWUP_READY,
    PHASE_INTRODUCED,
    PHASE_OUTCOME_COMMITTED,
    PHASE_QUIET,
    PHASE_VALIDATED,
    SCOPE_SESSION,
    SPAN_DAYS,
    SPAN_HOURS,
    SPAN_SCENE,
    SPEECH_INTENT_OUTCOME,
    SPEECH_INTENT_QUIET,
    THREAD_DORMANT,
    THREAD_OPEN,
    TIER_LABELS,
    TIER_BIG,
    TIER_MICRO,
    TIER_SKIP,
    TIER_SMALL,
    Decision,
    EventPackage,
    action_factor,
    advance_phase,
    ambient_dampen_factor,
    append_step,
    ability_hint,
    apply_ability_delta,
    check_probability,
    clamp_ability_delta,
    clamp_event_effects,
    conflict_factor,
    contribution_digest,
    contribution_row,
    current_step_payload,
    default_decision,
    event_cost_tier,
    event_from_payload,
    event_weight,
    live_threads,
    new_thread,
    normalize_abilities,
    open_threads,
    parse_decision,
    parse_event_package,
    parse_event_speech,
    parse_json_object,
    parse_settlement,
    parse_suggestions,
    phase_settled,
    plan_event_cost,
    place_factor,
    roll_check,
    set_current_step,
    set_thread_deadline,
    situational_modifiers,
    span_gap_seconds,
    subjective_hint,
    suggestions_from_contributions,
    surprise,
    thread_deadline,
    thread_digest,
    thread_alive,
    thread_exclusive,
    thread_exclusivity,
    thread_phase,
    thread_revision,
    thread_span,
    thread_status,
    tier_emotion,
    thread_exhausted,
    thread_step_lines,
    unresolved_factor,
)
from ..generation_topics import GenerationTopicContext, GeneratedSpeechSegment, bind_generation_actions
from .. import json_actions
from ..json_actions import (
    CANCEL_MODES,
    MAX_SAY_LINES_HARD,
    RAW_DROPPED_LIMIT,
    RAW_WARN_LIMIT,
    ParseResult,
    PlannedAction,
    extract_json_object,
    extract_json_object_with_repair,
    glue_cjk_wraps,
    parse_action_payload,
    parse_messages,
    parse_plan_payload,
    raw_output_fields,
    scrub_secrets,
    speakable_messages,
)
from .. import memory_supersede
from ..memory import INNER, INTERACTION, SCENE, MemoryEngine
from ..models import (
    ActionDef,
    ChainStep,
    ColdStartMode,
    ECHO_EVENT_TYPES,
    EventConfig,
    MediaCacheOutcome,
    NodeDef,
    SessionDef,
    StorageConfig,
    ToolResult,
    ToolStatus,
    GLOBAL_SEARCH_TOOL,
    WorldConfig,
    action_intimacy,
    coerce_tool_status,
    pronoun_for as pronounce_for,
)
from ..nickname import compute_nickname, should_update
from ..pathfinding import find_path, nearest_node, path_ticks, travel_cost
from ..planner import active_plan, advance, create_plan, peek_step
from ..consolidate import Consolidator
from ..consolidate_jobs import (
    MODE_INCREMENTAL,
    MODE_LEGACY,
    EpisodeRecord,
    JobRecord,
    incremental_enabled,
    job_id_for,
    job_summary,
    normalize_mode,
    plan_window,
    retry_due,
    stamp_operation_keys,
    validate_proposal,
    window_aliases,
    window_chat_rows,
)
from ..profile import ProfileStore
from ..prompt import (
    CAPABILITY_INDEX_MAX_CHARS,
    ECHO_MIN_COUNT,
    ECHO_MIN_SENDERS,
    ECHO_WINDOW_SECONDS,
    GROUP_NORMS_DEFAULT,
    CAPABILITY_INDEX_MAX_CONSTRAINTS,
    INSPECT_CAPABILITY_ACTION_ID,
    REPLY_BATCH_LINE_CHARS,
    WEEKDAY_NAMES,
    CapabilityIndex,
    PromptBuilder,
    _echo_key,
    _is_image_echo_row,
    clock_text,
    lean_prompt,
    period_of,
    readable_caption,
    image_captions_of,
    render_capability_index,
    render_grouped_capability_index,
)
from ..typo import apply_liveliness_quirks, apply_typo_to_messages
from ..timeline import render_event
from ..topic_prefetch import (
    DEFAULT_PREFETCH_INTERVAL_SECONDS,
    DEFAULT_PREFETCH_TTL_SECONDS,
    PrefetchScheduler,
    QueryVectorCache,
)
from ..ports import (
    SEND_ACCEPTED,
    SEND_DELIVERED,
    SEND_UNKNOWN,
    SEND_FAILED,
    CardResult,
    SendReceipt,
    ToolCallResult,
    as_receipt,
)
from ..capture import (
    CAPTURE_COMMAND,
    CAPTURE_EXTENSION,
    CAPTURE_REPLY,
    CaptureLedger,
    capture_identity,
)
from ..response_variation import (
    DIRECT_LEAD,
    ResponseBrief,
    TeaseGate,
    tease_lead,
    tease_permission,
    validate_variation,
)
from .. import topic_steer
from ..experience import (
    ACT_OUTCOME,
    ActionSignal,
    Candidate,
    ExperienceError,
    ExposureLedger,
    FollowupCoordinator,
    ShareClaim,
    ShareDecision,
    SourceSignal,
    SOURCE_KIND_ACTIVITY,
    SOURCE_KIND_CHAT,
    SOURCE_KIND_DREAM,
    SOURCE_KIND_EVENT,
    SOURCE_KIND_MANUAL,
    SOURCE_KINDS,
    TOPIC_AVAILABLE,
    TOPIC_DELETED,
    TOPIC_DISABLED,
    Topic,
    TopicNotFound,
    TopicPool,
    TopicVersionConflict,
    VISIBILITY_LOCKED,
    VISIBILITY_NORMAL,
    VISIBILITY_PERSON,
    VISIBILITY_PRIVATE,
    decide_share,
    merge_visibility,
    should_make_topic,
    should_push_followup,
    visibility_sensitivity,
)
from ..media_store import (
    ContentTooLargeError,
    MediaError,
    MediaStore,
)
from ..meme_settings import (
    CONFIG_DISABLED,
    DAY_LIMITED,
    GATE_OK,
    RATE_LIMITED,
    SEND_LIMIT,
    STATE_UNKNOWN,
)
from ..meme_store import (
    CANDIDATE_REF_PREFIX,
    COLLECT_ACTION_ID,
    COLLECT_BATCH_ACTION_ID,
    DAY_SECONDS,
    HOUR_SECONDS,
    IMAGE_REF_PREFIX,
    MEME_ACTION_IDS,
    PHASE_REPLY,
    PHASE_SEARCH,
    SEARCH_ACTION_ID,
    SEARCH_BUDGET_EXHAUSTED,
    SEND_ACTION_ID,
    MemeStore,
    allocate_image_budget,
    asset_facts,
    format_image_ref,
    label_candidates,
    parse_image_ref,
    search_receipt,
    send_rejection_receipt,
    send_result_receipt,
)
from .. import meme_scale
from ..meme_collect import (
    SOURCE_CHAT,
    MemeCollectStore,
    collect_settings,
    render_sheets,
)
from ..source_events import (
    Share,
    build_visibility,
    chat_row_to_source_event,
    share_id_for,
)
from ..state import (
    AGENCY_CHOICES_MAX,
    AGENCY_INTENTION_LOG_MAX,
    AGENCY_MODE_LABELS,
    INTENTION_TERMINAL_STATES,
    STATE_AWAKENING,
    STATE_DROWSY,
    STATE_IDLE,
    STATE_NAPPING,
    STATE_SLEEPING,
    STATE_WALKING,
    THOUGHT_KEEP_CHARS,
    WorldState,
    chat_core_text,
    chat_event_key,
    chat_item_is_fresh,
    group_chat_items,
    intention_is_active,
    intention_origin_label,
    intention_state_label,
    intention_strength,
    intention_strength_label,
    normalize_intention,
    strip_mention_note,
    take_last_chat_groups,
)
from ..state_dynamics import SOOTHE_VALENCE_BELOW, StateDynamics
from ..storage_health import (
    DEFAULT_MAX_DATA_BYTES,
    DEFAULT_MIN_FREE_BYTES,
    KEEP_SNAPSHOTS,
    STATUS_TOP_FILES,
    CleanupResult,
    SnapshotCleanupLog,
    SnapshotCleanupRecord,
    StorageReport,
    WriteFailureTracker,
    apply_snapshot_cleanup,
    collect_report,
    human_bytes,
    plan_snapshot_cleanup,
    snapshot_cleanup_plan_summary,
    snapshot_cleanup_status_line,
    snapshot_cleanup_summary,
)
from ..storage_vacuum import (
    DEFAULT_DEADLINE_SECONDS as VACUUM_DEADLINE_SECONDS,
    DEFAULT_MAX_PAGES as VACUUM_MAX_PAGES,
    vacuum_status_line,
)
from ..search import (
    Evidence,
    clean_passage,
    evidence_text,
    failed_text,
    looks_like_homepage,
    looks_like_nav,
    merge_evidence,
    parse_search_results,
    queries_too_similar,
    render_evidence,
    sources_of,
    unwrap_payload_text,
)
from ..weather import (
    WEATHER_KEY,
    WEATHER_TRY_KEY,
    WeatherRecord,
    banner as weather_banner,
    parse_parts,
    prompt_block as weather_prompt_block,
)
from ..tool_policy import allowed_tools, is_self_send_tool
from ..mood import (
    SELF_CARE_NOTE,
    StyleCell,
    cell_for,
    day_mood_branch,
    day_mood_info,
    keyword_signal,
    roll_day_mood,
    style_block as render_style_block,
)

from ..generator import (
    auto_layout,
    clamp_node_count,
    clamp_per_node,
    link_plan,
    parse_generated_actions,
    parse_generated_nodes,
)
from ._base import EngineComponent, _engine_override, _virtual_world_engine_cls, AGENCY_UNMET_KINDS, AGENCY_UNMET_MODES, AGENCY_UNMET_THROTTLE_SECONDS, AGENCY_VERBAL_ACTION_TYPES, AGENT_READY_NOTE, AGENT_SECTION_TASK_LIMIT, ASK_ABOUT_CURIOSITY, BANTER_GROUP_CAP, BANTER_PRIVATE_CAP, BANTER_WINDOW_MINUTES, CALL_TIMEOUT_SECONDS, CANCEL_LOCK_WAIT_SECONDS, CANCEL_POLL_SECONDS, CANCEL_REQUEST_TTL_SECONDS, CAPABILITY_INSPECT_MAX_CHARS, DEBUG_ECHO_DEBOUNCE_SECONDS, DEBUG_ONLY_ECHO_TYPES, DEFAULT_SEARCH_TOPIC, DEFAULT_TICK_SECONDS, DELIVERY_MISS_TTL, DELIVERY_TARGET_THROTTLE_SECONDS, DESIRE_TEASE_CEIL, DESIRE_TEASE_FLOOR, DIRECT_MERGE_MAX_SECONDS, DIRECT_MERGE_WINDOW_SECONDS, EVENT_HOOK_META_WORDS, EVENT_NEUTRAL_HOOK, EVENT_NEUTRAL_STAKE, EVENT_QUALITY_FATAL, EVENT_ROLL_MAX_GAP_HOURS, EVENT_STAKE_CLICHES, EXTENSION_LAYER_HEADING, FAILURE_HINT, HistoryLookupOutcome, IDLE_SKIP_REASONS, IDLE_SKIP_THROTTLE_SECONDS, IMAGE_REACTION_LATE_GRACE_SECONDS, INCOMING_DUPLICATE_WINDOW_SECONDS, INTERRUPT_STREAK_MAX, INTERRUPT_STREAK_WINDOW_SECONDS, LAYERED_COMMAND_EVENT_KINDS, LAYERED_COMMAND_QUIET_SECONDS, LAYERED_SKIP_ACTIONS, MAX_GROUP_IMAGES, MEDIA_CACHE_FAILURE_KEEP, MEMORY_REFUSAL_HINTS, MERGE_MAX_RESTARTS, MERGE_MAX_TEXTS, MERGE_WINDOW_SECONDS, MessageContext, NEGATIVE_TONE_FRESH_HOURS, NEGATIVE_TONE_STREAK_SCALE, NEGATIVE_VALENCE_LOW_LINE, NEGATIVE_VALENCE_ROUND_CAP, NEGATIVE_VALENCE_ROUND_WINDOW, OUTDOOR_HINT_HOURS, PAUSE_MAX_TICKS, PENDING_IMAGE_KEEP, PROMPT_SNAPSHOT_KEEP, READ_CACHE_SECONDS, READ_PASSAGE_CHARS, REPLY_GUARD_RETRIES, REPLY_INTERRUPTED, REPLY_LLM_WAIT_SECONDS, REPLY_MUTED, REPLY_REPAIR_SYSTEM, REPLY_REPAIR_TIMEOUT, REPLY_REPAIR_WARNING_MARKS, ReplyOutcome, SEARCH_BUDGET_SECONDS, SEARCH_CACHE_SECONDS, SEARCH_LOG_KEY, SEARCH_LOG_MINUTES, SEARCH_MODEL_SECONDS, SEARCH_QUERY_RULES, SEARCH_RETRY_EXTRA_SECONDS, SEMANTIC_RECALL_SCAN_FACTOR, SEMANTIC_RECALL_SCAN_LIMIT, SEMANTIC_SCORE_BONUS_WEIGHT, SEND_LIKE_EVENT_TYPES, SOLO_ACTION_DENY_IDS, STATE_LOCK_WAIT_SECONDS, SleepReply, TONE_INTIMACY_CEIL, TONE_INTIMACY_FLOOR, TickOutcome, VARIATION_FAILED_WINDOW_SECONDS, WEBCHAT_PLATFORMS, _ARGUMENT_ERROR_MARKERS, _BROKEN_TOOL_MARKERS, _CN_DIGITS, _DEBUG_ECHO_TYPES, _DIGEST_MISS_MARKERS, _DURATION_PATTERN, _EVENT_RATE_DEFAULTS, _MEME_FLAG_FALSE, _MENTION_NUMBER_RE, _PLAN_STEP_IDENTITY, _PRIVATE_INTENT_RE, _RELATIVE_WHEN, _SCHEMA_RESERVED_KEYS, _SEMANTIC_DEFAULT_CANDIDATE_LIMIT, _SEMANTIC_DEFAULT_CONTEXT_LIMIT, _SEMANTIC_DEFAULT_INDEX_REQUEST_TIMEOUT_SECONDS, _SEMANTIC_DEFAULT_REQUEST_TIMEOUT_SECONDS, _SEMANTIC_DEFAULT_TOTAL_BUDGET_SECONDS, _SEMANTIC_LOUD_REASONS, _SEMANTIC_QUERY_MIN_BUDGET_SECONDS, _SPOKEN_HOUR, _as_float, _clean_search_topic, _clip_log, _clip_text, _digest_says_nothing, _duration_number, _echo_payload, _guess_duration_seconds, _latest_dream_time, _local_path_from_ref, _looks_like_argument_error, _looks_like_tool_broken, _meme_intent_flag, _memory_text_hash, _one_line_glued, _pick_switch, _registry_available_in, _row_image_refs, _same_text, _semantic_number, _share_content_hash, _signed, _spoken_hour, _squash_name, _summarize_batch, _thought_text, _to_int_or_default, is_solo_action, normalize_param_schema, render_param_text


class ReplySubsystem(EngineComponent):
    """Domain subsystem for reply_pipeline."""

    def merge_scope(self, session_id: str) -> str:
        """合并/打断按"她"算，不按会话算。

        同一个会话组里的群和私聊是同一个她，所以一条在群里、一条在私聊也能
        互相合并 / 互相打断；不然"连说两句"永远各回一次。
        """

        return self.state_key(session_id)

    def register_incoming(
        self,
        session_id: str,
        text: str,
        *,
        identity: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """记下"这条消息刚进来"。

        如果她正在为前一条调模型，这条可能会被**并进那一次回复**（窗口很短），
        调用方拿到这个记录后，排队轮到自己时要问一句 :meth:`was_absorbed`。

        ``identity``（可选）带这条消息的**事件身份**：``message_id`` / ``event_id``
        / ``user_id`` / ``user_name`` / ``raw_text`` / ``at_targets`` / ``reply_to``
        / ``addressing`` / ``images`` / ``wall_at``。有身份时同事件只登记一条，
        依据是身份而不是正文——正文一样的两条是用户真的说了两遍，不能被吞。
        """

        scope = self.merge_scope(session_id)
        queue = [
            item
            for item in self._pending_replies.get(scope, [])
            if not item.get("absorbed") and not item.get("picked")
        ]
        info = dict(identity or {})
        origin = str(session_id or "")
        message_id = str(info.get("message_id") or "").strip()
        event_id = str(info.get("event_id") or "").strip()
        event_key = chat_event_key(origin, message_id, event_id)
        text_value = str(text or "")
        now = time.monotonic()
        # 同一条消息被两个钩子（或同一个事件被记了两次）各记一次时只留一条：
        # 留两条的话提示词里会出现"对方把同一句话说了两遍"。
        for item in reversed(queue):
            if str(item.get("session") or "") != origin:
                continue
            item_key = self.event_key_of(item)
            if event_key:
                # 有身份：**只按身份**认同一个事件（正文一样也不当同一条）
                if item_key == event_key:
                    return item
                continue
            if item_key:
                # 队列里那条有身份、这条没有：认不出来就别猜
                continue
            # 两样都没有（老路径）：退回到"同一个人、短时间内、内容基本一样"的有限兜底
            if str(item.get("user_id") or "") and str(info.get("user_id") or ""):
                if str(item.get("user_id")) != str(info.get("user_id")):
                    break
            if " ".join(str(item.get("text") or "").split()) != " ".join(
                text_value.split()
            ):
                break
            if now - float(item.get("at") or 0.0) <= MERGE_WINDOW_SECONDS:
                return item
            break
        # 内容指纹兜底（**只在"上一条已经被答复过"时生效**）：同一句原文、同一个人、
        # 30 秒内又进来一次，而上一条确有答复凭证（睡觉门发过文案 / 那一轮 decision
        # 已 sent）——那这一条就是同一句话又投了一遍，直接吞掉，不入队。
        #
        # 硬约束：**不能**无条件按正文去重。正文一样的两条完全可能是他真的说了两遍
        # （连发两次「在吗」），那种要各回一次；判据是"上一条回过没有"，不是"像不像"。
        # 也不能据此跳过 :meth:`remember_source_event`——那个契约是"只登记、绝不跳过处理"。
        duplicate_text = self._duplicate_answered_before(
            origin,
            str(info.get("user_id") or ""),
            str(info.get("raw_text") or text_value),
            now=self._now(),
        )
        seq = int(getattr(self, "_incoming_seq", 0) or 0) + 1
        self._incoming_seq = seq
        record = {
            # ``text`` 是"给模型看的正文"（注解后），老调用方都读这个键
            "text": text_value,
            # 注解前的原文：事件身份认的是消息本身，注解改不了它
            "raw_text": str(info.get("raw_text") or text_value),
            "model_text": str(info.get("model_text") or text_value),
            # 这条是从哪个会话来的：合并只认同一个会话的连发
            # （跨会话并成一条会在群里答私聊的话），跨会话靠"按她分锁"串行就够
            "session": origin,
            "origin": origin,
            "message_id": message_id,
            "event_id": event_id,
            "user_id": str(info.get("user_id") or ""),
            "user_name": str(info.get("user_name") or ""),
            # 到达顺序：batch 按它排（``at`` 是单调钟，只用来算窗口/安静期）
            "arrival_order": seq,
            "seq": seq,
            "wall_at": float(info.get("wall_at") or self._now()),
            "at_targets": list(info.get("at_targets") or []),
            "reply_to": dict(info.get("reply_to") or {}),
            "addressing": str(info.get("addressing") or ""),
            "images": list(info.get("images") or []),
            "at": now,
            "absorbed": False,
            "picked": False,
        }
        if duplicate_text:
            # 只标记、不入队：入队就等于"还等着回"，那正是同一句话被回两遍的来路
            record["absorbed"] = True
            record["picked"] = True
            record["absorb_reason"] = "duplicate_text"
            # 这是同步方法，落库交给 async 那边（handle_incoming 会补写，见 flush_absorbed_incoming）
            self._queue_absorb_log(record, reason="duplicate_text")
            return record
        queue.append(record)
        self._pending_replies[scope] = queue[-8:]
        return record

    async def remember_source_event(
        self, record: dict[str, Any] | None, *, event_kind: str = "message"
    ) -> bool:
        """把一条进来的消息登记成 ``source_events`` 里的"输入事实"（阶段 A1）。

        只登记、**绝不据此跳过处理**：同一条消息被两个钩子记过、或被路由重投时
        事件身份一样，``record_source_event`` 是 ``INSERT OR IGNORE``，库里仍然只有
        一行（X03）；而"这一条要不要回"仍由既有的路由与合并逻辑决定——路由重投的
        那一份**正是要回的那一份**，在这里跳过会让 @ 消息永远没人应。

        返回 True 表示这次真的插进去了（第一次见到这条消息），不是"处理成功"。
        登记失败不抛：这只是一种留痕，坏了也不该影响回复。
        """

        if not isinstance(record, dict):
            return False
        try:
            from ..topic_policy import build_policy
            secured_record = dict(record)
            secured_record["visibility"] = build_policy(scope_id=self.topic_scope(str(record.get("origin") or "")),
                origin_session_id=str(record.get("origin") or ""), sensitivity="person", authority="trusted_rule")
            event = chat_row_to_source_event(
                secured_record,
                scope_id=self.topic_scope(str(record.get("origin") or "")),
                origin_session_id=str(record.get("origin") or ""),
                occurred_at=float(record.get("wall_at") or self._now()),
                event_kind=event_kind,
            )
            if event is None:
                return False
            from ..routing_context import RoutingMessage
            self.routing_context.record(RoutingMessage(event_id=self.event_key_of(record),
                origin_session_id=str(record.get("origin") or ""), text=str(record.get("model_text") or record.get("text") or ""),
                message_id=str(record.get("message_id") or ""), sender_id=str(record.get("user_id") or ""),
                sender_name=str(record.get("user_name") or ""), occurred_at=time.time(),
                sequence=int(record.get("arrival_order") or 0), reply_to=dict(record.get("reply_to") or {})))
            return bool(await self.db.call("record_source_event", event))
        except Exception as exc:
            self._log("debug", f"输入事件登记失败：{exc}")
            return False

    def refresh_incoming(
        self,
        record: dict[str, Any] | None,
        text: str,
        *,
        identity: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """把监听侧登记的那条记录补全成 LLM hook 看到的样子。

        预处理（图片说明、转发摘要、@ 注解）会改正文，所以这里更新 ``text`` /
        ``model_text`` / ``raw_text`` 和身份里**能补的**字段；``message_id`` /
        ``event_id`` / ``arrival_order`` / ``at`` **只增不改**——事件身份绝不能
        因为正文被注解过就变成另一条消息。
        """

        if not isinstance(record, dict):
            return record
        info = dict(identity or {})
        value = str(text or "")
        if value:
            record["text"] = value
            record["model_text"] = value
        raw = str(info.get("raw_text") or "")
        if raw:
            record["raw_text"] = raw
        for field_name in ("message_id", "event_id", "user_id", "user_name"):
            if not str(record.get(field_name) or "").strip() and str(
                info.get(field_name) or ""
            ).strip():
                record[field_name] = str(info[field_name]).strip()
        for field_name in ("at_targets", "reply_to", "addressing", "images"):
            incoming = info.get(field_name)
            if not record.get(field_name) and incoming:
                record[field_name] = (
                    dict(incoming) if isinstance(incoming, dict) else list(incoming)
                )
        return record

    @staticmethod
    def event_key_of(record: dict[str, Any] | None) -> str:
        """一条待回记录 / 留档条目的事件身份（两样 id 都没有时是空串）。"""

        if not isinstance(record, dict):
            return ""
        stored = str(record.get("event_key") or "").strip()
        if stored:
            return stored
        return chat_event_key(
            str(record.get("origin") or record.get("session") or ""),
            str(record.get("message_id") or ""),
            str(record.get("event_id") or ""),
        )

    @staticmethod
    def was_absorbed(record: dict[str, Any] | None) -> bool:
        """这条消息是不是已经并进别人的那次回复里了（那它自己就不用再回一遍）。"""

        return bool(record and record.get("absorbed"))

    def _take_merge_texts(
        self,
        session_id: str,
        started_at: float,
        *,
        exclude_keys: set[str] | None = None,
        exclude_text: str = "",
        window: float | None = None,
        limit: int = MERGE_MAX_TEXTS,
    ) -> list[dict[str, Any]]:
        """调用期间到达、且还在窗口内的新消息（会被并进这次请求）。

        ``exclude_keys``：事件身份键——**这一轮正在答的那条（以及已经进了 batch 的）
        按身份排除**，不再拿正文比（触发消息被注解过、正文和 ``ctx.text`` 对不上时，
        拿正文比会把它当成"调用期间新来的"，于是同一句话被答两遍）。

        返回的记录会标 ``picked=True``（同一轮里不会再被捞第二次）。**最多返回
        ``limit`` 条**：超出的留在队列里（``picked`` / ``absorbed`` 都不动），
        各自那一轮的钩子会照常把它们当触发消息处理，不会被丢掉。
        """

        scope = self.merge_scope(session_id)
        budget = max(0, int(limit))
        if budget <= 0:
            return []
        window_seconds = float(MERGE_WINDOW_SECONDS if window is None else window)
        queue = self._pending_replies.get(scope) or []
        picked: list[dict[str, Any]] = []
        keys = {str(item) for item in (exclude_keys or set()) if str(item)}
        current = " ".join(str(exclude_text or "").split())
        origin = str(session_id or "")
        for item in queue:
            if len(picked) >= budget:
                break
            if item.get("absorbed") or item.get("picked") or item.get("interrupt_ignored"):
                continue
            if str(item.get("session") or "") != origin:
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            item_key = self.event_key_of(item)
            if item_key:
                if item_key in keys:
                    # 这一轮正在答的就是它：别把它当成"调用期间新来的"（否则她会答两遍）
                    item["picked"] = True
                    continue
            elif current and " ".join(text.split()) == current:
                # 老路径（两边都没身份）才拿正文兜底
                item["picked"] = True
                continue
            if float(item.get("at") or 0.0) - float(started_at) > window_seconds:
                continue
            item["picked"] = True  # 只可能被并进一次，别被下一轮又捞出来
            picked.append(item)
        self._pending_replies[scope] = [
            item for item in queue if not item.get("absorbed")
        ]
        return picked

    @staticmethod
    def _incoming_text_key(text: str) -> str:
        """正文指纹：去掉尾部注解再压空白。

        **必须拿注解前的原文算**（``record["raw_text"]``）：``main`` 拼的注解
        （``［这条消息 @ 了你］``）只是这一次的临时说明，重投时拼不拼得上取决于
        那个钩走没走；拿注解后的正文做键，同一句话永远对不上。
        """

        lines = str(text or "").replace("\r\n", "\n").split("\n")
        while lines:
            tail = lines[-1].strip()
            # 注解永远是最后一行、整行包在［］里（见 main.py:_annotate_message）
            if len(tail) >= 2 and tail.startswith("［") and tail.endswith("］"):
                lines.pop()
                continue
            break
        return " ".join(" ".join(lines).split())

    def note_incoming_answered(self, record: dict[str, Any] | None) -> None:
        """记下"这条**确实有过答复凭证**"：同一句话再来一次就可以吞。

        凭证只有两种：睡觉门把固定文案真的发出去了，或者这一轮 decision 已经
        ``sent``。调用点都在"已经发出去之后"，所以这里不再判断一次。
        """

        if not isinstance(record, dict):
            return
        origin = str(record.get("origin") or record.get("session") or "")
        user_id = str(record.get("user_id") or "")
        key = self._incoming_text_key(
            record.get("raw_text") or record.get("text") or ""
        )
        if not origin or not key:
            return
        now = self._now()
        self._answered_incoming[(origin, user_id, key)] = now
        # 只留窗口内那几条：这是"刚刚答过"的短命标记，不是缓存
        horizon = now - INCOMING_DUPLICATE_WINDOW_SECONDS - 30.0
        for stale, at in list(self._answered_incoming.items()):
            if float(at) < horizon:
                self._answered_incoming.pop(stale, None)
        while len(self._answered_incoming) > 64:
            oldest = min(self._answered_incoming, key=lambda item: self._answered_incoming[item])
            self._answered_incoming.pop(oldest, None)

    def _duplicate_answered_before(
        self, origin: str, user_id: str, text: str, *, now: float
    ) -> bool:
        """这条正文是不是**刚被答过**（同她、同一个人、30 秒内）。

        没有凭证就返回 False——"他没说两遍"这件事只能由"回过没有"来判，
        不能由"正文像不像"来判。
        """

        key = self._incoming_text_key(text)
        if not key:
            return False
        at = self._answered_incoming.get(
            (str(origin or ""), str(user_id or ""), key)
        )
        if at is None:
            return False
        gap = float(now) - float(at)
        return 0.0 <= gap <= INCOMING_DUPLICATE_WINDOW_SECONDS

    async def absorb_incoming(
        self,
        record: dict[str, Any] | None,
        *,
        reason: str,
        session_id: str = "",
        replied: bool = False,
    ) -> bool:
        """把一条待回记录**收掉**：它已经有归宿了（睡觉门答过 / 是同一句话的重投）。

        两件事必须一起做，缺一个就会漏：
        - 标 ``absorbed`` + ``picked``，并把它从 ``_pending_replies`` 里摘掉——
          只标不摘，它会永远挂在队列里（谁也选不中，还占着末尾那 8 个位置）；
        - ``replied=True`` 时记一条"已答复"指纹，下一次同样的正文才算重复。

        动不到在场 / 记忆 / ``note_dialogue``：这条不是"没发生"，只是"已经答过了"。
        ``session_id`` 只用来开状态写日志；记录自己有 ``origin`` 就按它算。
        """

        if not isinstance(record, dict):
            return False
        scope = self.merge_scope(
            str(record.get("origin") or record.get("session") or session_id or "")
        )
        record["absorbed"] = True
        record["picked"] = True
        record["absorb_reason"] = str(reason or "")
        self._pending_replies[scope] = [
            item
            for item in self._pending_replies.get(scope, [])
            if item is not record and not item.get("absorbed")
        ]
        if replied:
            self.note_incoming_answered(record)
        self._log(
            "debug",
            f"吞掉一条待回：{reason}（{self.event_key_of(record) or record.get('seq')}）",
        )
        await self._log_absorbed(record, reason=reason, session_id=session_id)
        return True

    def is_incoming_recalled(self, session_id: str, message_id: str) -> bool:
        """查询某条刚进来的消息在合并等待期间是否已被对方撤回。"""

        mid = str(message_id or "").strip()
        if not mid:
            return False
        recalled_set = getattr(self, "_recalled_incoming_ids", None) or ()
        if f"{self.merge_scope(session_id)}|{mid}" in recalled_set or mid in recalled_set:
            return True
        scope = self.merge_scope(session_id)
        for item in self._pending_replies.get(scope, []):
            if str(item.get("message_id") or "") == mid and bool(item.get("recalled")):
                return True
        return False

    async def cancel_recalled_incoming(self, session_id: str, message_id: str) -> bool:
        """若被撤回的消息还留在连发合并队列里，标记并从待回队列摘掉，免得对着空气答。"""

        mid = str(message_id or "").strip()
        if not mid:
            return False
        scope = self.merge_scope(session_id)
        recalled_set = getattr(self, "_recalled_incoming_ids", None)
        if recalled_set is None:
            recalled_set = set()
            self._recalled_incoming_ids = recalled_set
        recalled_set.add(f"{scope}|{mid}")
        if len(recalled_set) > 256:
            recalled_set.clear()
            recalled_set.add(f"{scope}|{mid}")
        cancelled = False
        for item in list(self._pending_replies.get(scope, [])):
            if str(item.get("message_id") or "") != mid:
                continue
            item["recalled"] = True
            await self.absorb_incoming(item, reason="recalled", session_id=session_id, replied=False)
            cancelled = True
        return cancelled

    async def note_message_recalled(
        self,
        session_id: str,
        message_id: str,
        *,
        user_id: str = "",
        operator_id: str = "",
        now: float | None = None,
    ) -> bool:
        """检测到群友/好友撤回消息时静默打标（不主动发消息）。"""

        mid = str(message_id or "").strip()
        if not mid or not session_id:
            return False
        stamp = float(now if now is not None else self._now())
        await self.cancel_recalled_incoming(session_id, mid)
        roll = self.typo_rng.random() if hasattr(self, "typo_rng") else self.rng.random()
        marked = False
        async with self.session_state(session_id) as state:
            marked = state.mark_chat_recalled(
                mid,
                now=stamp,
                operator_id=operator_id or user_id,
                origin=session_id,
                roll=roll,
            )
            if marked:
                await self._log_event(
                    state,
                    "chat_recall",
                    {
                        "message_id": mid,
                        "user_id": str(user_id or ""),
                        "operator_id": str(operator_id or ""),
                    },
                    outcome=None,
                    target=session_id,
                )
        return marked

    def _queue_absorb_log(self, record: dict[str, Any], *, reason: str) -> None:
        """同步路径吞掉一条：先把日志记在内存里，等 async 那边补写。

        ``register_incoming`` 是同步方法（可能从同步回调里调），而事件日志是
        async 落库的；在这里 await 不了，所以只能攒着（见 :meth:`flush_absorbed_incoming`）。
        """

        self._pending_absorb_logs.append(
            {"record": record, "reason": str(reason or "")}
        )
        del self._pending_absorb_logs[:-16]

    @staticmethod
    def _absorb_log_target(record: Any) -> str:
        if not isinstance(record, dict):
            return ""
        return str(record.get("origin") or record.get("session") or "")

    def _take_absorb_logs(self, session_id: str) -> list[dict[str, Any]]:
        """取走这个会话攒下的待补日志（同步、不落库）。"""

        target = str(session_id or "")
        if not target:
            return []
        taken = [
            item
            for item in self._pending_absorb_logs
            if self._absorb_log_target(item.get("record")) == target
        ]
        if not taken:
            return []
        self._pending_absorb_logs = [
            item for item in self._pending_absorb_logs if item not in taken
        ]
        return taken

    async def _write_absorb_logs(
        self, state: WorldState, logs: list[dict[str, Any]]
    ) -> None:
        """把攒下的吞并记录写成 ``incoming_absorbed``（手上已经有状态时用）。"""

        for item in logs:
            record = item.get("record")
            if not isinstance(record, dict):
                continue
            try:
                await self._log_event(
                    state,
                    "incoming_absorbed",
                    {
                        "reason": str(item.get("reason") or ""),
                        "event_seq": int(record.get("seq") or 0),
                        "user": str(
                            record.get("user_name") or record.get("user_id") or ""
                        ),
                        "text": str(
                            record.get("raw_text") or record.get("text") or ""
                        )[:120],
                        "session": str(record.get("session") or ""),
                    },
                    silent=True,
                    origin_session=str(record.get("session") or ""),
                )
            except Exception as exc:  # noqa: BLE001 - 记账失败不影响"已经答过"
                self._log("warning", f"记 incoming_absorbed 失败：{exc}")

    async def flush_absorbed_incoming(self, session_id: str) -> int:
        """把 :meth:`register_incoming` 攒下的 ``incoming_absorbed`` 补写进事件日志。

        返回补写了几条（没有就 0，不碰库）。
        """

        target = str(session_id or "")
        if not target or not self._pending_absorb_logs:
            return 0
        logs = self._take_absorb_logs(target)
        if not logs:
            return 0
        try:
            async with self.session_state(target) as state:
                await self._write_absorb_logs(state, logs)
        except Exception as exc:  # noqa: BLE001 - 日志坏了不该影响收消息
            self._log("warning", f"补记 incoming_absorbed 失败：{exc}")
        return len(logs)

    async def _log_absorbed(
        self, record: dict[str, Any], *, reason: str, session_id: str = ""
    ) -> None:
        """单独写一条 ``incoming_absorbed``（async 调用点用；失败只记 debug）。"""

        target = str(
            session_id or record.get("origin") or record.get("session") or ""
        )
        if not target:
            return
        try:
            async with self.session_state(target) as state:
                await self._write_absorb_logs(
                    state, [{"record": record, "reason": reason}]
                )
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"写 incoming_absorbed 失败：{exc}")

    def pending_reply_count(self, session_id: str) -> int:
        """这个会话还有几条消息在等着被回（诊断/日志用，不参与判定）。"""

        scope = self.merge_scope(session_id)
        origin = str(session_id or "")
        return sum(
            1
            for item in (self._pending_replies.get(scope) or [])
            if isinstance(item, dict)
            and not item.get("absorbed")
            and str(item.get("session") or "") == origin
            and str(item.get("text") or "").strip()
        )

    def pending_reply_texts(self, session_id: str) -> list[dict[str, str]]:
        """这个会话"还在等回"的那几条原文（被打断之后自动补偿用）。

        和 :meth:`pending_reply_count` 同一套过滤：没被吸收、没被挑走、属于这个会话、
        有正文。返回 ``[{text, user_id, user_name}]``，按到达先后排好。
        """

        scope = self.merge_scope(session_id)
        origin = str(session_id or "")
        rows: list[dict[str, str]] = []
        for item in self._pending_replies.get(scope) or []:
            if not isinstance(item, dict):
                continue
            if item.get("absorbed") or item.get("picked"):
                continue
            if str(item.get("session") or "") != origin:
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            rows.append(
                {
                    "text": text,
                    "user_id": str(item.get("user_id") or ""),
                    "user_name": str(item.get("user_name") or ""),
                }
            )
        rows.sort(key=lambda row: float(row.get("at") or 0.0) if row.get("at") else 0.0)
        return rows

    def _latest_incoming_at(self, session_id: str) -> float:
        """这个"她"最近一条还在等着的消息是什么时候到的（安静期用）。"""

        queue = self._pending_replies.get(self.merge_scope(session_id)) or []
        stamps = [
            float(item.get("at") or 0.0)
            for item in queue
            if not item.get("absorbed")
            and not item.get("picked")
            and str(item.get("session") or "") == str(session_id or "")
        ]
        return max(stamps) if stamps else 0.0

    def _abort_records(
        self, session_id: str, records: list[dict[str, Any]]
    ) -> None:
        """这一轮被新消息打断作废：把它名下的消息还给下一次接管。

        和普通 :meth:`_release_records` 的区别只有一点：这些记录**不能再被当成
        "生成期间新来的"**去打断下一轮（``interrupt_ignored``）——它们已经在聊天记录
        里了，下一轮该把它们当上下文，而不是当触发。否则被打断的那一轮会把
        后来的每一轮都连环打断，最后谁都不说话。
        """

        self._release_records(session_id, records)
        for record in records:
            if isinstance(record, dict):
                record["interrupt_ignored"] = True

    def _adopt_interrupted_records(self, session_id: str) -> list[dict[str, Any]]:
        """把上一轮被打断时还回来的消息并进这一轮（用户 m09370）。

        它们上一轮本来就要被回答，只是那一轮作废了——所以这一轮必须把它们当
        "还没回过的话"接着读。标记 ``interrupt_ignored`` 还在（别再当触发，
        否则会连环打断），但这一次要真的进 batch。
        """

        scope = self.merge_scope(session_id)
        origin = str(session_id or "")
        adopted: list[dict[str, Any]] = []
        for item in self._pending_replies.get(scope, []):
            if not isinstance(item, dict):
                continue
            if not item.get("interrupt_ignored"):
                continue
            if item.get("absorbed") or item.get("picked"):
                continue
            if str(item.get("session") or "") != origin:
                continue
            if not str(item.get("text") or "").strip():
                continue
            item["picked"] = True
            adopted.append(item)
        return adopted

    async def _answered_event_keys(
        self, session_id: str, keys: list[str]
    ) -> set[str]:
        """这些事件里，哪些**已经被某个批次真回过了**（``sent``）。

        用户 m10822 实机：一轮跑了 127 秒、接管没生效，那一轮其实已经把话发出去了，
        可放回队列的记录还留着 → 下一轮把"已经回过的话"又拼进新 batch，
        ``begin_decision`` 直接抛 ``event already answered by another batch``，
        整批白跑。这里在拼批之前先问一次库，把已回过的挑出去。
        """

        answered: set[str] = set()
        if not keys:
            return answered
        scope = self.topic_scope(session_id)
        for key in keys:
            status_row = None
            try:
                status_row = await self.db.call(
                    "event_processing_status",
                    str(key),
                    scope_id=scope,
                    session_id=str(session_id),
                )
            except Exception:
                status_row = None
            if not isinstance(status_row, dict):
                continue
            if str(status_row.get("status") or "") != "sent":
                continue
            answered.add(str(key))
        return answered

    def _release_records(
        self, session_id: str, records: list[dict[str, Any]]
    ) -> None:
        """这一轮作废了：把并进来的那几条恢复成"还没回过"。

        被作废的那次生成等于没发生，所以它带上的消息必须还给下一次接管——
        否则那几条会既没被回过、又谁都不再管。
        """

        scope = self.merge_scope(session_id)
        queue = [
            item
            for item in self._pending_replies.get(scope, [])
            if not item.get("absorbed") and not item.get("picked")
        ]
        for record in records:
            if not isinstance(record, dict):
                continue
            record["absorbed"] = False
            record["picked"] = False
            if not any(item is record for item in queue):
                queue.append(record)
        queue.sort(key=lambda item: float(item.get("at") or 0.0))
        self._pending_replies[scope] = queue[-8:]

    @staticmethod
    def _record_text(record: dict[str, Any] | None) -> str:
        """一条待回记录"给模型看的正文"（注解后的那份）。"""

        if not isinstance(record, dict):
            return ""
        return str(record.get("model_text") or record.get("text") or "")

    def _sort_reply_batch(
        self, records: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """batch 按**真实到达顺序**排（同一事件只留一条）。

        到达顺序用 ``arrival_order``（登记时递增的内部序号）；老记录没有就退回
        ``at``（单调钟）。同一条记录被两个钩子各记一次时，这里按事件身份只留一份。
        """

        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()
        seen_ids: set[int] = set()
        for record in records:
            if not isinstance(record, dict):
                continue
            if id(record) in seen_ids:
                continue
            key = self.event_key_of(record)
            if key:
                if key in seen:
                    continue
                seen.add(key)
            seen_ids.add(id(record))
            ordered.append(record)
        ordered.sort(
            key=lambda item: (
                int(item.get("arrival_order") or 0),
                float(item.get("at") or 0.0),
            )
        )
        return ordered

    def _start_reply_batch(self, ctx: MessageContext) -> list[dict[str, Any]]:
        """这一轮的触发记录：优先拿监听侧登记的那条（带完整身份）。

        拿不到（没经过旁观钩子、或队列里已经被吸收/清掉）就按 ``ctx`` 现场合成
        一条——合成记录同样带上身份字段，只是不进待回队列。合成的那条**排在最前**
        （``arrival_order`` 取 0）：它是这一轮的起点，而"找不到"最常见的原因就是
        它被待回队列的长度上限挤掉了——挤掉它的都是比它晚到的。
        """

        scope = self.merge_scope(ctx.session_id)
        key = ctx.event_key
        record: dict[str, Any] | None = None
        if key:
            for item in self._pending_replies.get(scope, []):
                if item.get("absorbed"):
                    continue
                if self.event_key_of(item) == key:
                    record = item
                    break
        if record is None:
            record = {
                "text": str(ctx.text or ""),
                "raw_text": str(ctx.raw_text or ctx.text or ""),
                "model_text": str(ctx.text or ""),
                "session": str(ctx.session_id or ""),
                "origin": str(ctx.session_id or ""),
                "message_id": str(ctx.message_id or ""),
                "event_id": str(ctx.event_id or ""),
                "user_id": str(ctx.user_id or ""),
                "user_name": str(ctx.user_name or ""),
                # 0 = 「这一轮的第一条」：合成记录没有真实到达序号，见上面的说明
                "arrival_order": 0,
                "seq": 0,
                "wall_at": self._now(),
                "at_targets": list(ctx.at_targets or []),
                "reply_to": dict(ctx.reply_to or {}),
                "addressing": str(ctx.addressing or ""),
                "images": [*(ctx.chat_images or [])],
                "media_ids": [*(ctx.chat_media_ids or [])],
                "at": 0.0,
                # 触发消息本身是这一轮的主角：不放进待回队列，只进 batch
                "absorbed": False,
                "picked": False,
                "synthetic": True,
            }
        # 这条是触发者：渲染时它的名字/身份决定"这句是冲谁说的"那一层
        record["trigger"] = True
        # 意图路由的事前判定跟着触发者走（留档那条由 _note_presence 盖，
        # 待回队列这条在这儿盖，渲染时两边都看得到）
        record.update(self._router_row_fields(self._router_row_for(ctx)))
        return [record]

    def reply_batch_entries(
        self,
        batch: list[dict[str, Any]],
        *,
        chat_rows: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """把 batch 转成渲染用的结构化条目（``build_reply_user_prompt`` 的入参）。

        每条都带 ``name`` / ``user_id`` / ``text`` / ``at`` / ``origin`` 和
        ``at_targets`` / ``reply_to`` / ``addressing`` ——渲染器和背景共用同一套
        `「- [HH:MM] 名字(id): 正文」` 输出与分组规则。

        ``chat_rows``：本会话的留档（``state.recent_chat``）。一条消息带的图和它的
        图转述都存在**留档那一行**上（附件范围按留档算、转述也挂回它自己那条），
        所以本轮 batch 里同事件的那几条**借留档的图和转述**——同一个事件只在一处
        存这两样数据。给不出留档时（老调用方）就只用记录自带的。
        """

        stored: dict[str, dict[str, Any]] = {}
        for row in chat_rows or []:
            if not isinstance(row, dict):
                continue
            row_key = self.event_key_of(row)
            if row_key:
                stored.setdefault(row_key, row)
        entries: list[dict[str, Any]] = []
        fallback_at = self._now()
        for record in batch:
            if not isinstance(record, dict):
                continue
            at = float(record.get("wall_at") or 0.0) or fallback_at
            images = [str(ref) for ref in (record.get("images") or []) if str(ref)]
            captions = {
                str(ref): str(value)
                for ref, value in image_captions_of(record).items()
            }
            row = stored.get(self.event_key_of(record)) if stored else None
            if row is not None:
                if not images:
                    images = [str(ref) for ref in (row.get("images") or []) if str(ref)]
                if not captions:
                    captions = {
                        str(ref): str(value)
                        for ref, value in image_captions_of(row).items()
                    }
            entries.append(
                {
                    "name": str(record.get("user_name") or ""),
                    "user_id": str(record.get("user_id") or ""),
                    "text": self._record_text(record),
                    "raw_text": str(record.get("raw_text") or ""),
                    "at": at,
                    "origin": str(
                        record.get("origin") or record.get("session") or ""
                    ),
                    "at_targets": list(record.get("at_targets") or []),
                    "reply_to": dict(record.get("reply_to") or {}),
                    "addressing": str(record.get("addressing") or ""),
                    # 意图路由的事前判定（没装路由 / 那条没判定就没有这几个键）：
                    # 待回队列里那几条是**判定之前**登记的，自己没这份数据，就借留档
                    # 那一份——`_stamp_router_view` 在触发那条到达时已经把整批的判定
                    # 补盖到留档上了（没有留档时才真的没有）。
                    **(
                        self._router_row_fields(record)
                        or self._router_row_fields(row)
                    ),
                    "images": list(images),
                    "captions": dict(captions),
                    "captions_version": (row or record).get("captions_version", 0),
                    "captions_key": (row or record).get("captions_key", ""),
                    "is_trigger": bool(record.get("trigger")),
                    "event_key": self.event_key_of(record),
                    # 平台的消息 id：她写 ``quote: 3`` 时，引用动作靠它才找得到那条
                    # （用户 m09933：只认编号，所以这两列必须一起带出来）
                    "message_id": str(
                        record.get("message_id")
                        or (row or {}).get("message_id")
                        or ""
                    ).strip(),
                }
            )
        return entries

    async def _wait_for_quiet(self, session_id: str, *, direct: bool = False) -> None:
        """安静期：先等几秒看对方还有没有下文；有新消息就重新计时（有硬顶）。

        这是"像真人打字"的核心——连发两句她会听完一起回，而不是答一句、再答一句。
        只算**同一个会话**里的话：群里说一句、私聊里说一句是两件事，
        并成一条会让她在群里答私聊的问题（跨会话只靠"按她分锁"串行）。

        ``direct``（群里真的 @ 了她）：安静期换成
        :attr:`~core.models.ReplyStyle.mention_wait_seconds`
        （硬顶 :attr:`~core.models.ReplyStyle.mention_wait_max_seconds`，默认 3 / 10 秒）。
        @ 的意思是"现在答我"，压满一整个安静期只是把延迟叠在延迟上；但也不能不等——
        @ 完紧跟着补一句是常态，给他这点时间比答两遍体面，紧随其后的第二句仍会被
        :meth:`_take_merge_texts` 并进同一轮。
        """

        style = getattr(self.world, "reply_style", None)
        window = float(getattr(style, "merge_wait_seconds", 0.0) or 0.0)
        if direct:
            window = min(
                window,
                float(getattr(style, "mention_wait_seconds", DIRECT_MERGE_WINDOW_SECONDS) or 0.0),
            )
        if window <= 0:
            return
        cap = float(getattr(style, "merge_wait_max_seconds", 0.0) or 0.0)
        if direct:
            cap = min(
                cap if cap > 0 else window,
                float(getattr(style, "mention_wait_max_seconds", DIRECT_MERGE_MAX_SECONDS) or 0.0),
            )
        deadline = time.monotonic() + (cap if cap > 0 else window)
        while True:
            latest = self._latest_incoming_at(session_id)
            now = time.monotonic()
            if latest <= 0 or (now - latest) >= window or now >= deadline:
                return
            await asyncio.sleep(min(0.25, max(0.05, latest + window - now)))

    def _apply_reply_replacement(
        self, outcome: ReplyOutcome, picked: str, *, session_id: str = "", raw: str = ""
    ) -> None:
        """扩展把这一轮整段正文改写了：换掉文字，也换掉它对应的段落身份。

        ``reply_replace``（H 模式）拿到的是她**这一轮全部话拼成的一段**，回一段新文字；
        而 ``pending_speech_bindings`` 是按句记的（2 句 = 2 个生成段落）。
        以前只改 ``messages`` 不动绑定，收尾时 ``_phase_payload`` 发现
        「1 段文字 vs 2 个绑定」就抛 ``generation bindings lost``——消息生成了却发不出去
        （2026-10-21 用户 m12524 的原报障）。

        改写后的文字已经不是模型当时写的那些句子，别再拿旧身份硬套：
        - 本会话的逐句绑定丢掉、``requires_generation_bindings`` 关掉，
          改用「可信身份」这条现成路径（按 decision 重新落一条 outbox 段）；
        - 说给**别的会话**的绑定保留（那几句没被改写，主流程照旧按它们发）；
        - 原样还回来（一字未改）时什么都不动：绑定、句数都照旧，别平白降级身份。
        """

        text = str(picked)
        if raw and text.strip() == str(raw).strip():
            return
        outcome.messages = [text]
        outcome.keep_single_message = True
        home = str(session_id or "")
        if home:
            outcome.pending_speech_bindings.pop(home, None)
        outcome.requires_generation_bindings = False
        outcome.generated_speech = []

    def interrupt_allowed(self, session_id: str) -> bool:
        """对外的一层：这一轮还允许被新消息打断吗（连打次数上限）。

        插件层在发取消请求之前会先问一句——上限到了就不打断，让她把手上这轮说完，
        免得刷屏的人让她永远开不了口（用户 m09726：别一直被无限打断）。
        """

        return self._interrupt_allowed(session_id)

    def _interrupt_allowed(self, session_id: str) -> bool:
        """连着被打断太多次就先让她说完，免得刷屏的人让她永远开不了口。"""

        scope = self.merge_scope(session_id)
        count, at = self._interrupt_streak.get(scope, (0, 0.0))
        if time.monotonic() - float(at or 0.0) > INTERRUPT_STREAK_WINDOW_SECONDS:
            return True
        return count < INTERRUPT_STREAK_MAX

    def _note_interrupt(self, session_id: str) -> None:
        """记一次打断（连着打断的计数）。"""

        scope = self.merge_scope(session_id)
        count, at = self._interrupt_streak.get(scope, (0, 0.0))
        now = time.monotonic()
        if now - float(at or 0.0) > INTERRUPT_STREAK_WINDOW_SECONDS:
            count = 0
        self._interrupt_streak[scope] = (int(count) + 1, now)

    def _is_banter_line(self, text: str) -> bool:
        """（启发式）这一句像不像在怼人 / 带刺。

        只用来数"她最近说了几句带刺的"，不参与别的判断：句子里有人称指向「你」，
        并且带一个带刺标记（反问式说法、才不、少来……）。宁可漏判也别误判——把
        「你别忘了吃饭」「你到了？」这种当带刺，闸会偏早关、她显得冷。
        """

        body = " ".join(str(text or "").split())
        if not body or len(body) > 80:
            return False
        if "你" not in body:
            return False
        # 「别人」不是人称指向：先摘掉，免得把「别」当成带刺标记
        probe = body.replace("别人", "").replace("别的", "")
        return any(
            word in probe
            for word in (
                "才不",
                "少来",
                "少管",
                "凭什么",
                "想得美",
                "谁让",
                "管好",
                "倒是",
                "至于",
                "哼",
            )
        )

    def _user_is_hurting(self, state: WorldState) -> bool:
        """（启发式）对方这一轮是不是在说难受的事。

        现有状态里没有"他难过"这个枚举：``state.last_user_tone`` 只认
        praise / hug / attack / refuse / normal（见 ``core/state.py`` 的
        ``clamp``），所以这里读三样：
        - ``last_user_tone == "refuse"``：他明确叫停，这一轮不该再逗；
        - 他**最近这一句**（:data:`BANTER_WINDOW_MINUTES` 分钟内）带
          :attr:`USER_HURT_WORDS` 里的词；
        - 或者最近 **3 条**他的消息里有一条带这些词——说完难过后跟一个「嗯」，
          不能就把这当成"他没事了"。
        """

        tone = str(getattr(state, "last_user_tone", "") or "").strip().lower()
        if tone == "refuse":
            return True
        now = self._now()
        window = BANTER_WINDOW_MINUTES * 60.0
        seen = 0
        for item in reversed(list(getattr(state, "recent_chat", []) or [])):
            if not isinstance(item, dict) or item.get("is_self"):
                continue
            at = float(item.get("at") or 0.0)
            if at and now - at > window:
                break
            body = str(item.get("text") or "")
            if any(word in body for word in self.USER_HURT_WORDS):
                return True
            seen += 1
            if seen >= 3:
                break
        return False

    def _banter_gate(self, state: WorldState, scope: str) -> bool:
        """这一轮该不该收住玩笑：True = 直答、不挤对（``handle_reply`` 追加 DIRECT_LEAD）。

        只用已有状态，不建表、不加配置：
        1. 他在难受 / 明确叫停 → 收住（见 :meth:`_user_is_hurting`）；
        2. 最近 :data:`BANTER_WINDOW_MINUTES` 分钟里她自己带刺的话到上限
           （群聊 :data:`BANTER_GROUP_CAP` 条、私聊 :data:`BANTER_PRIVATE_CAP` 条）→ 收住；
        3. 例外：``negative_tone_streak >= 2``（被对方连着怼）时允许还一次嘴。

        取数出任何错都当"放行"：闸门宁可少关，也不能因为读状态失败把回复卡掉。
        """

        try:
            if self._user_is_hurting(state):
                return True
            cap = (
                BANTER_PRIVATE_CAP
                if str(scope or "") == "private"
                else BANTER_GROUP_CAP
            )
            now = self._now()
            window = BANTER_WINDOW_MINUTES * 60.0
            count = 0
            for item in list(getattr(state, "recent_chat", []) or []):
                # 只数她自己说的话：对方说的带刺是"他在怼"，不是她在挤对
                if not isinstance(item, dict) or not item.get("is_self"):
                    continue
                at = float(item.get("at") or 0.0)
                if not at or now - at > window:
                    continue
                if self._is_banter_line(str(item.get("text") or "")):
                    count += 1
            if count < cap:
                return False
            # 被连着怼的时候允许还一次嘴：这一轮先放行
            return not (int(getattr(state, "negative_tone_streak", 0) or 0) >= 2)
        except Exception:
            return False

    @staticmethod
    def _mark_timeline(ctx: MessageContext, name: str) -> None:
        """给这条消息的时间线打一个点（fail-safe：打点失败绝不能影响回复）。

        插件侧通过 ``ctx.timeline_marker`` 把"往这一条消息的 extra 里追加打点"
        传进来；纯引擎调用（自主 tick / 老测试）没有这个回调，这里就静默跳过。
        """

        marker = getattr(ctx, "timeline_marker", None)
        if marker is None:
            return
        try:
            marker(str(name))
        except Exception as exc:  # 打点只是日志，不能把回复带下去
            try:
                self._log("debug", f"时间线打点失败 {name}: {exc}")
            except Exception:
                pass

    async def handle_reply(
        self,
        ctx: MessageContext,
        *,
        history: list[dict[str, Any]] | None = None,
    ) -> ReplyOutcome:
        """接管一次回复：自己调大模型 → 解析 reasoning/actions → 执行 → 返回要发的话。

        ``ok=False`` 表示本插件没能完成这次回复（没有模型、调用失败、模型没给出任何动作），
        调用方**不该**换人来答：这一条就不回了，只在日志页留一条记录——不能让她中途换成
        主人格的腔调，宁可少回一条。

        注意：调用方应当先调用 ``handle_incoming()``（记录存在感/数值/互动记忆），
        本方法只负责"读状态 → 生成回复 → 执行动作"。

        状态记录、prompt 组装在锁内完成；大模型调用放在锁外，避免拖住世界时钟。
        """

        if not self.is_enabled(ctx.session_id):
            return ReplyOutcome(ok=False, error="会话未启用")
        # 临时会话已经收尾（``ended``）：这条消息本该在适配层就被吞掉，这里再兜一层，
        # 免得别的入口（自主行为、测试直调）又把她说的话发出去（需求 5）。
        if self.temp_ended(ctx.session_id):
            return ReplyOutcome(ok=False, error="临时会话已结束")
        if not self._passes_safety(ctx.text):
            return ReplyOutcome(ok=False, error="命中内容安全屏蔽词")

        # Only the initiator or account owner may steer this exact live task.
        tid = self.agent_task_id(ctx.session_id)
        if tid and ctx.user_id:
            task = await self.db.call('get_agent_task', tid)
            cp = agent_ledger.checkpoint_of(task)
            owner = self.is_owner(ctx.user_id)
            if (task and task.get('session_id') == ctx.session_id and
                    (owner or (ctx.user_id == cp.get('requested_by') and
                               self.agent_executors.permits('member', ctx.user_id, ctx.session_id)))):
                intent = await supervision.ask(self, ctx.session_id, 'control', {
                    'goal': task.get('goal'), 'utterance': ctx.text})
                choice = intent.get('intent')
                amendment = supervision.short(intent.get('amend'), 200)
                if choice == 'clarify':
                    question = supervision.short(intent.get('question'), 280)
                    return ReplyOutcome(ok=True, messages=[question] if question else [])
                if (choice == 'cancel' or (choice == 'amend' and amendment and amendment in ctx.text)):
                    if (self.agent_task_id(ctx.session_id) != tid or not self.is_enabled(ctx.session_id)
                            or not (self.is_owner(ctx.user_id) or (ctx.user_id == cp.get('requested_by')
                                    and self.agent_executors.permits('member', ctx.user_id, ctx.session_id)))):
                        return ReplyOutcome(ok=True, messages=[])
                    applied = self.request_agent_task_control(ctx.session_id, cancel=choice == 'cancel',
                                                              amend=amendment if choice == 'amend' else '')
                    line = await supervision.notice(self, ctx.session_id, operation=choice,
                        accepted=applied['ok'], status=applied.get('status'), reason=applied.get('reason'),
                        fact='这里只确认是否接收控制请求，不代表任务已停止或完成')
                    return ReplyOutcome(ok=True, messages=[line] if line else [])

        # 压测护栏：本小时被动回复额度用完了就接管但静默（不落回主人格）
        async with self.session_state(ctx.session_id) as state:
            allowed = self._passive_reply_allowed(state)
            if not allowed:
                used, limit = self.reply_quota(state)
                await self._log_event(
                    state,
                    "engagement",
                    {"reason": "被动回复触顶，这条静默", "used": used, "limit": limit},
                    place=ctx.session_id,
                )
        if not allowed:
            return ReplyOutcome(ok=False, error=REPLY_MUTED)

        # 她正在等群友拿主意：这条回应先给事件线看一眼。
        # 能消化（是冲着这件事说的）就由事件线走完剩下的流程；完全无关就照常回复。
        try:
            consumed = await self._consume_help_reply(ctx)
        except Exception as exc:
            self._log("warning", f"处理求助回应失败：{exc}")
            consumed = None
        if consumed is not None:
            return consumed

        # --- 第一阶段：记录消息影响 + 组装提示词（持锁，很快） ---
        #
        # 「合并重启」：她还在调模型时又来了新消息，就把几条并成一次请求重新发起。
        # 只在还没开始发送的窗口里做（最多 MERGE_MAX_RESTARTS 次），所以不会有"说了半句又改口"。
        # 先等一个「安静期」：对方连着打字就等他打完，一起回（新消息会刷新计时）
        # 真的 @ 了她（群里的 @）就不等：@ 的意思是现在答我。私聊不算——那里
        # 连着打三行是常态，合并窗口正是为它准备的。
        direct_mention = bool(ctx.is_mentioned and not ctx.is_private)
        wait_started = time.monotonic()
        await self._wait_for_quiet(ctx.session_id, direct=direct_mention)
        # 这一轮要回的就是一个**显式 batch**：触发她的那条 + 安静期里并进来的几条。
        # batch 是这一轮唯一的数据源（排序 / 去重 / 渲染 / 释放都看它），
        # 后面合并重启也只是往同一个 batch 里追加。
        batch = self._start_reply_batch(ctx)
        ctx_key = ctx.event_key
        early = self._take_merge_texts(
            ctx.session_id,
            wait_started,
            exclude_keys={ctx_key} if ctx_key else set(),
            exclude_text="" if ctx_key else ctx.text,
            window=max(MERGE_WINDOW_SECONDS, time.monotonic() - wait_started + 1.0),
            limit=max(0, MERGE_MAX_TEXTS - len(batch)),
        )
        # 上一轮被打断时还回来的那几句：它们本来就该被回答，这一轮要接着读（m09370）
        revived = self._adopt_interrupted_records(ctx.session_id)
        # 按真实到达顺序排：她要回的是"对方连着说的这几句"，顺序反了模型会读成两轮对话
        batch = self._sort_reply_batch([*batch, *early, *revived])
        for record in batch:
            record["absorbed"] = True
            record["picked"] = True
        if self.is_event_command(ctx.text):
            # 「/vw event h」这种指令是开关，不是他说的话：原样交给她，她会一本正经地
            # 回一句"你怎么又敲这指令"。换成一句世界内的话，让她按"他刚把这一场开了起来"往下接。
            command_record = next(
                (record for record in batch if record.get("trigger")), None
            )
            if command_record is not None:
                command_record["text"] = "（他把这一场开了起来）"
                command_record["model_text"] = command_record["text"]
                batch = [command_record]
        # 已经回过的消息不许再进这一批（用户 m10822：上一轮被打断但话其实发出去了，
        # 记录被还回队列，下一轮再拼进来就撞 "event already answered by another batch"）。
        answered = await self._answered_event_keys(
            ctx.session_id,
            [self.event_key_of(record) for record in batch],
        )
        if answered:
            kept = [
                record
                for record in batch
                if self.event_key_of(record) not in answered
            ]
            dropped = len(batch) - len(kept)
            self._log(
                "debug",
                f"[virtual_world] {dropped} 条消息已经被别的批次回过，这一轮不再拼进 batch",
            )
            for record in batch:
                if self.event_key_of(record) in answered:
                    record["answered_elsewhere"] = True
            batch = kept
            if not batch:
                return ReplyOutcome(
                    ok=False,
                    error="这几句已经被回过了，不再重复生成",
                )
        texts = [self._record_text(record) for record in batch]
        # 这一轮实际回了哪几条：等真的发出去了再拿去推水位线
        self._remember_replied_batch(batch)
        input_event_ids = list(dict.fromkeys(self.event_key_of(record) for record in batch if self.event_key_of(record)))
        decision_id = hashlib.sha256(json.dumps([ctx.session_id, input_event_ids], ensure_ascii=False).encode()).hexdigest() if input_event_ids else uuid.uuid4().hex
        config_version = hashlib.sha256(self.world.model_dump_json().encode()).hexdigest()
        try:
            for record in batch:
                await self.remember_source_event(record)
            existing_decision = await self.db.call("get_decision", decision_id)
            if existing_decision:
                status = str(existing_decision.get("status") or "")
                # 上一次同一个批次没走完（被打断 / 出错），库里只留了个 pending：
                # 那一轮什么都没发出去，同一个批次重跑一次是**重试**，不是重复生成。
                # 只有真发出去过（outbox 封口）或真动过外部东西（side_effects）才拦。
                # 被打断的那一轮落的是 ``cancelled`` + ``cancelled_for_regeneration``：
                # outbox 没封、没有副作用，它同样"什么都没发出去"，同一个批次
                # （被打断的话 + 新来的话）当然要能重新生成（用户 m09370）。
                cancelled_for_regeneration = (
                    status == "cancelled"
                    and str(existing_decision.get("error") or "")
                    == "cancelled_for_regeneration"
                )
                retryable = (
                    (status in ("pending", "failed") or cancelled_for_regeneration)
                    and not existing_decision.get("outbox_sealed")
                    and not existing_decision.get("side_effects")
                )
                # 沉默终态不是"这件事办完了"：同一条消息被平台重投时身份完全相同
                # （``decision_id = sha256(会话 + 事件集合)``），这里不放宽就一定早退 →
                # 用户看到的是"她没回"。过了接管窗口（``DECISION_SILENT_RECLAIM_SECONDS``）
                # 就当重做一次；窗口内仍然安静，免得一轮生成还没跑完就被重复接手。
                if (
                    not retryable
                    and status == "decided_silent"
                    and not existing_decision.get("outbox_sealed")
                    and silent_decision_reclaimable(
                        status, existing_decision.get("updated_at"), self._now()
                    )
                ):
                    retryable = True
                    self._log("debug", "同一批消息重投且沉默终态已过接管窗口，允许重做")
                if not retryable:
                    self._replied_batch_keys.pop(ctx.session_id, None)
                    self._drop_replied_batch_texts(ctx.session_id)
                    return ReplyOutcome(ok=False, decision_id=decision_id, input_event_ids=input_event_ids,
                        error=f"持久批次已存在（{existing_decision.get('status', 'unknown')}），停止重复生成和副作用，等待恢复处理")
                self._log("debug", f"同一批次上次没走完（{status or 'unknown'}），这一轮重试")
            await self.db.call("begin_decision", decision_id, scope_id=self.topic_scope(ctx.session_id), session_id=ctx.session_id,
                               event_ids=input_event_ids, config_version=config_version, now=self._now(),
                               # 同一批消息在配置变更之后重试：身份（会话 + 事件集合）没变，
                               # 变的只是配置哈希——那是合法的新快照，不该判成漂移把这一轮回掉
                               refresh_config_version=True)
        except Exception as exc:
            self._replied_batch_keys.pop(ctx.session_id, None)
            self._drop_replied_batch_texts(ctx.session_id)
            return ReplyOutcome(ok=False, error=f"无法持久登记处理批次：{exc}")
        # handle_incoming 攒下的临时提示（冷启动这类它自己算不出来的）：这一轮用完就丢
        incoming_notes = self._incoming_notes.pop(ctx.session_id, [])
        restarts = 0
        guard_strikes = 0
        wake_note_kept = ""
        # 「刚才那句话没送到」也是一次性提示：重试重来时别重复取，取到就留着（用户 m00001）
        delivery_miss_kept = ""
        raw: str | None = None
        blocked_actions: set[str] = set()
        # 阶段G：这一轮的变奏许可（一个回复轮最多施加一次；校验没过只退回直答重来一次）。
        # 名字从"决定"改成"许可"是刻意的：选不选、损哪句是模型的决定（tease 字段），
        # 这里只回答"这一轮允不允许"（三道闸 + 冷却 + 力度上限）。
        variation_gate: TeaseGate | None = None
        variation_brief: ResponseBrief | None = None
        variation_record: dict[str, Any] = {}
        variation_direct_only = False
        variation_strikes = 0
        # _banter_gate 已经明说"这一轮别损"时为 True：tease 一律按忽略处理
        variation_banter_off = False
        # T12 Step 3（E2）话题层：这一轮允不允许把话拐到她自己的事上。
        # 和变奏一个分层：规则层只回答"允不允许"+"有哪些候选"，拐不拐由模型写 topic。
        steer_gate: topic_steer.SteerPermission | None = None
        steer_record: dict[str, Any] = {}
        for attempt in range(MERGE_MAX_RESTARTS + 1 + REPLY_GUARD_RETRIES):
            async with self.session_state(ctx.session_id) as state:
                node = self.node(state.node_id) or self.node(self.default_node_id())
                # 「刚被叫醒」之类的临时提示：接管模式也要带上，否则她会以完全清醒的状态回话
                wake_note = wake_note_kept or self._take_wake_note(state)
                wake_note_kept = wake_note
                # 上一轮有句话没送到：当旁白告诉她一次（取走即清，一小时没用就作废）
                delivery_miss_note = (
                    delivery_miss_kept or self._take_delivery_miss_note(state)
                )
                delivery_miss_kept = delivery_miss_note
                extra_notes = [
                    note
                    for note in [
                        *incoming_notes,
                        wake_note,
                        delivery_miss_note,
                        *self.sleep_notes(state),
                    ]
                    if note
                ]
                # 同一句只留一份：wake note 与临睡期提示两边都可能提到
                extra_notes = list(dict.fromkeys(extra_notes))
                density = self.speech_density_hint(state, direct=True)
                if density:
                    extra_notes.append(density)
                # 「这一批要一起回应」那句话跟在消息本身后面（core/prompt.py 拼
                # user prompt 时写），别放在这儿：这些 notes 渲染在提示词最末尾，
                # 离那一批隔了几十行，"这几句"就没有指代对象了。
                extra_notes = extra_notes or None
                missing = self.extra_reminders(state, ctx=ctx)
                if missing:
                    extra_notes = [*(extra_notes or []), missing]
                remember_note = self.remember_hint(" ".join(texts), ctx=ctx)
                if remember_note:
                    extra_notes = [*(extra_notes or []), remember_note]
                layer = self._extension_prompt(state, ctx.session_id)
                if layer:
                    extra_notes = [*(extra_notes or []), layer]
                # 「你还不知道他的事」：只有知道是谁在说话时才算得出来
                ask = self._ask_about_hint(state, ctx)
                if ask:
                    extra_notes = [*(extra_notes or []), ask]
                # 临时会话（用户 m00001）：该收尾了这一轮就把话引向"我该忙了"；
                # 刚（重新）接管上的第一轮，把上次的摘要注回去（需求 4 / 9）。
                temp_note = self._temp_reply_note(ctx.session_id, ctx.user_id)
                if temp_note:
                    extra_notes = [*(extra_notes or []), temp_note]
                # 「这一轮能不能损一句」：结构信息 + 三道闸 + 冷却决定，不额外调模型。
                # 规则层**不再挑策略**：只给出"允许哪几种风格"，要不要损由模型写 tease；
                # 上一版被保真校验拦下的那一次退回直答重来（variation_direct_only），
                # 最多重来一次——**绝不吞掉整句发言**。
                if variation_direct_only:
                    # 重来这一次退回直答：话题层也不叠（否则只给字段、不给候选，提示词自相矛盾）
                    steer_gate = None
                    steer_record = {}
                    if variation_gate is not None:
                        # 保留上一版"本来想用哪种风格、损哪一句"：事后要看得出这次为什么被放弃
                        variation_record = {
                            **variation_gate.to_dict(),
                            **variation_record,
                            "allowed": False,
                            "applied": False,
                            "downgraded": "保真校验没过，这一轮退回直答",
                        }
                    extra_notes = [*(extra_notes or []), DIRECT_LEAD]
                else:
                    variation_gate, variation_brief = self._plan_variation(
                        state, ctx, batch=batch
                    )
                    if variation_gate is not None:
                        variation_record = variation_gate.to_dict()
                        lead = tease_lead(  # [vw-eval-ABCD] A：按 schema 选口气
                            variation_gate,
                            schema=not self.prompts.legacy_reply_schema(),
                        )
                        if lead:
                            # 只有"允许"时才把可选损一句的说明塞进去；不允许就明说别损
                            extra_notes = [*(extra_notes or []), lead]
                        elif variation_gate.blocked_by in {"mood", "scene", "failed"}:
                            # 2026-10-26：这里原本会注入 DIRECT_LEAD（「不用反讽也不用玩笑」）。
                            # 实测这三种 blocked_by 很容易长期成立（心情差、场景忙、工具失败），
                            # 于是每轮都在提醒她别开玩笑——把她压成另一个人。现在只是"这一轮
                            # 不给损一句的提示"，不再反向叮嘱；真正的语义否决（严肃/被拒/陌生人/
                            # 高风险）由 tease_permission 自己挡，不需要额外说明。
                            pass
                # 这轮该收住玩笑的时候直答：刚怼过、或者他正难受着（判据见 _banter_gate）
                if self._banter_gate(
                    state,
                    "private" if bool(getattr(ctx, "is_private", False)) else "group",
                ):
                    # 两条路（保真校验退回 / 玩笑闸）可能同时命中：同一句只留一份
                    if DIRECT_LEAD not in (extra_notes or []):
                        extra_notes = [*(extra_notes or []), DIRECT_LEAD]
                    # 已经明说别损了：这一轮的 tease 一律忽略（不然提示词自己打架）
                    variation_banter_off = True
                # T12 Step 3（E2）：上一轮把话拐走之后到点还没接着说 → 注入一次提醒。
                # 走的是同一条 extra_notes 通道；取走就清空，所以只说一次。
                # 配置开关关掉时连提醒也不再注入（最轻回滚 = 关一个键，不留半截行为）。
                if self._topic_steer_enabled():
                    steer_pending = topic_steer.pending(state)
                    steer_pending, steer_note = topic_steer.take_reminder(steer_pending)
                    if steer_note:
                        topic_steer.write_pending(state, steer_pending)
                        extra_notes = [*(extra_notes or []), steer_note]
                # 「这一轮的话能不能拐到她自己的事上」：只在闲聊/分享的回合、她手头真有
                # 事、且没过冷却/日上限时才把候选塞进提示词；其余情况一个字都不加
                # （不许拐的回合提示词与以前逐字节相同）。重来那一次是保真校验挂的，
                # 这一轮已经退回直答了，不再叠一层话题。
                if not variation_direct_only:
                    steer_gate = self._plan_topic_steer(state, ctx)
                    steer_record = steer_gate.to_dict()
                    # [vw-eval-ABCD] B：精简 schema 没 topic 字段 → 不注入（不留半截行为）
                    steer_lead_text = (
                        ""
                        if self.prompts.legacy_reply_schema()
                        else topic_steer.steer_lead(steer_gate)
                    )
                    if steer_lead_text:
                        extra_notes = [*(extra_notes or []), steer_lead_text]
                memory_limit = int(self.world.limits.max_think_memory or 8)
                memories, _mem_block = await self.recall_memories_for_reply(
                    session_id=state.session_id,
                    persona_id=ctx.persona_id,
                    node_id=state.node_id,
                    focus_user=ctx.user_id,
                    query=str(getattr(ctx, "text", "") or ""),
                    limit=memory_limit,
                    exclude_action_scenes=True,
                    include_superseded=memory_supersede.wants_history(
                        str(getattr(ctx, "text", "") or "")
                    ),
                    source="reply",
                )
                # 「你查过的事」（用户：「查了某个梗什么意思……聊天记录刷掉她就不记得」）：
                # 用这一句用户消息去认，命中了才附加那一段（没命中它整段不存在）。
                knowledge_note = await self._knowledge_note(ctx.text, state)
                if knowledge_note:
                    extra_notes = [*(extra_notes or []), knowledge_note]
                persona_text = await self._persona_text(state.session_id)
                # Candidate IDs and proposal sources are explicit, bounded data.
                from ..topic_policy import RequestEvidence
                request_evidence = RequestEvidence(session_id=ctx.session_id, event_id=ctx.event_key,
                    explicit_question=False, source_event_ids=tuple(input_event_ids))
                reply_query = await self.query_topic_candidates(state, session_id=ctx.session_id, limit=2,
                    usage="reference", request_evidence=request_evidence,
                    request_text=ctx.text, request_event_id=ctx.event_key,
                    reference_gate=True)
                reply_candidates = reply_query['candidates']
                topic_snapshot = [candidate.topic.to_row() for candidate in reply_candidates]
                snapshot_source_ids = list(dict.fromkeys(source for candidate in reply_candidates for source in candidate.topic.source_event_ids))
                frozen_sources = await self.db.call("get_source_events_by_ids", snapshot_source_ids, scope_id=self.topic_scope(ctx.session_id))
                topic_source_snapshot = {str(key): json.dumps(row, sort_keys=True, ensure_ascii=False) for key, row in frozen_sources.items()}
                generation_inputs = [str(row['event_id']) for row in
                    (await self.db.call('get_decision', decision_id)).get('inputs', [])]
                if set(generation_inputs) != set(input_event_ids):
                    raise RuntimeError('generation inputs differ from durable decision')
                generation_context = GenerationTopicContext.capture(
                    phase_id=uuid.uuid4().hex, decision_id=decision_id,
                    origin_session_id=ctx.session_id, generated_at=self._now(),
                    topics=topic_snapshot, sources=topic_source_snapshot,
                    request_event_id=ctx.event_key, request_text=ctx.text,
                    input_event_ids=input_event_ids)
                await self.db.call('kv_set', 'topic-query:' + generation_context.phase_id, reply_query['coverage'])
                await self._note_topic_recall(ctx.session_id, "reference", generation_context.phase_id, reply_query)
                # 2026-10-26：这里原本还会追加两行——「谈资表达软倾向：权重 0.35…」
                # 与「本轮来源白名单：[evt_xxx, …]」。前者是给开发者看的配置数字，
                # 她读不懂；后者是程序用的键，模型无法引用，只会白占预算。
                # 来源约束由下面的 reference_hint_note 与投递侧校验负责。
                if topic_snapshot:
                    # T8-3：先接住对方那句话里的具体词，再讲自己想起的事；
                    # 没有钩子就不许用"我想起"句式（文案在 engine.reference_hint_note）。
                    reference_note = self.reference_hint_note(reply_candidates, ctx.text)
                    if reference_note:
                        # 上面 18232 行把空列表规整成 None，这里不能再假定是 list——
                        # 线上就是这么炸的：AttributeError: 'NoneType' object has no attribute 'append'。
                        extra_notes = [*(extra_notes or []), reference_note]
                # 有人正在跟她说话：话太密时只提醒别刷屏，不把她按成哑巴
                _cell, say_limit, style_text = self.style_for(
                    state, ctx.session_id, direct=True
                )
                # 配额用尽的动作：这一轮既不列进提示词，也不接受模型写它
                blocked_actions = self._hidden_actions(state, ctx.session_id)
                reply_notes = await self.runtime_notes(
                    state.session_id, situation=ctx.text, path="reply"
                )
                if not bool(getattr(self.world, "skills_in_chat_enabled", False)):
                    # 日常闲聊不塞内置运维流程，但允许注入实操沉淀下来的「同类泛化能力」
                    try:
                        reply_notes["skills_block"] = await self.learned_skills_prompt_block(
                            ctx.text, session_id=state.session_id, path="reply"
                        )
                    except Exception:
                        reply_notes["skills_block"] = ""
                system_prompt = self.prompts.build_autonomous_system_prompt(
                    persona_text=persona_text,
                    state=state,
                    node=node,
                    available_tools=self.available_tools(),
                    memories=memories,
                    engagement_hint=self.engagement.hint(state),
                    recent_chat=self.chat_context_for_reply(
                        state,
                        ctx,
                        exclude_entries=self.reply_batch_entries(batch),
                    ),
                    other_context=ctx.other_context,
                    extra_notes=extra_notes,
                    max_messages=say_limit,
                    reasoning=True,
                    style_block=style_text,
                    **self._stable_prompt_kwargs(
                        state,
                        current_session=ctx.session_id,
                        blocked_actions=blocked_actions,
                    ),
                    current_session=ctx.session_id,
                    session_labels=self.session_labels(state),
                    chat_images=dict(ctx.image_marks or {}),
                    meme_images=list(ctx.meme_images or []),
                    profile_text=self.profile_block(state, ctx),
                    samples=self.voice_sample_lines(
                        state, ctx.session_id, signal=self.tone_signal(state, ctx.text)
                    ),
                    # 用户 m21391：第 5 层（时间/天气/地点/手上/心情/记忆/最近的事）挪到
                    # user 消息最前面——每轮都变的东西留在 system 里，等于把最贵的部分
                    # 放在最容易失效的位置，还会连带废掉别的插件注入的 system 前缀。
                    runtime_in_user=True,
                    # 这是**在回别人的话**：多给她一条"这一轮可以不接"的路
                    # （response: false + response_reason），见 format_layer。
                    answering=True,
                    # 表达变奏开着才给 tease 字段（关着时第 3 层逐字节不变）
                    # [vw-eval-ABCD] A3：字段与闸门同生同死（原来只看总开关 → 恒真）
                    tease=bool(variation_gate is not None and variation_gate.allowed),
                    # 话题层：这一轮允许拐走（有候选、没过冷却/上限）才给 topic 字段
                    topic=bool(steer_gate is not None and steer_gate.allowed),
                    cold_split=self._cold_split_active(),
                    **reply_notes,
                )
                # 立刻取走（后面还要 await 预选表情包等）：这一轮真正该用的现场
                reply_scene = str(getattr(self.prompts, "last_runtime_block", "") or "")
                # 用户 m10689：引用要能"说编号"就不怕同名/重名（群里两个 yuki）。
                # 编号按这一批的渲染顺序给，同时记进 outcome.quote_index：
                # 她写 quote: 3 时，说的就是这批里第 3 条。
                reply_entries = self.reply_batch_entries(
                    batch, chat_rows=list(state.recent_chat)
                )
                quote_index: dict[str, str] = {}
                for number, entry in enumerate(reply_entries, 1):
                    message_id = str(entry.get("message_id") or "").strip()
                    if not message_id:
                        continue
                    entry["quote_no"] = number
                    quote_index[str(number)] = message_id
                # 按**这一轮决策**住（用户 m09933）：以前按会话键存，而分过组的会话共用
                # 同一个 state_key——私聊渲染一次、群里渲染一次都会覆盖同一张表，
                # 她写 quote: 2 就可能拿到另一个会话那一批的第 2 条（引到别人头上）。
                # 引用动作是 tick 里跑的，用 decision_id 换回来就只认自己这一批。
                quote_indexes = getattr(self, "_quote_indexes", None)
                if quote_indexes is None:
                    quote_indexes = self._quote_indexes = {}
                quote_indexes[str(decision_id)] = quote_index
                while len(quote_indexes) > 32:
                    quote_indexes.pop(next(iter(quote_indexes)), None)
                # 用户 m21077：每轮预选几张表情包，**只给文字清单、不带图**
                # （find_meme 那条路照旧带缩略图，是"准的那一次"）。
                meme_presets = []
                try:
                    meme_presets = await self._meme_presets(state, ctx, budget=0.8)
                except Exception as exc:  # noqa: BLE001 - 预选不该影响回复
                    self._log("debug", f"表情包预选跳过：{exc}")
                    meme_presets = []
                preset_store = getattr(self, "_meme_presets_by_decision", None)
                if preset_store is None:
                    preset_store = self._meme_presets_by_decision = {}
                preset_store[str(decision_id)] = list(meme_presets or [])
                while len(preset_store) > 32:
                    preset_store.pop(next(iter(preset_store)), None)
                user_prompt = self.prompts.build_reply_user_prompt(
                    entries=reply_entries,
                    is_private=ctx.is_private,
                    addressing=self.reply_addressing(state, ctx),
                    from_session=self.reply_place(state, ctx.session_id),
                    image_marks=dict(ctx.image_marks or {}),
                    meme_presets=meme_presets,
                    # 第 5 层原样搬过来（见上面 runtime_in_user=True）
                    scene=reply_scene,
                )
                node_id = state.node_id
                # 留一份"实际发出去的完整请求"：调试页看的就是它（见 preview_last_reply_request）
                self._remember_prompt_snapshot(
                    session_id=ctx.session_id,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    contexts=history,
                    batch=batch,
                    chat_rows=list(state.recent_chat),
                )

            # --- 第二阶段：调用大模型（不持锁） ---
            # 时间线打点（用户 m30538：34.4s 那段拆不开）：``llm_start`` 落在
            # "提示词拼好、真正发请求"之前，``llm_done`` 用 finally 保证模型返回或
            # 抛错都打上。于是 reply_start→llm_start = 拼提示词与预取，
            # llm_start→llm_done = 调模型，llm_done→reply_done = 动作与写库。
            # 一次回复可能重问（continue），``_mark_timeline`` 只留第一次，量的是主回复。
            self._mark_timeline(ctx, "llm_start")
            # 用户 m09264：**这一轮新的模型请求就从这里开始**。她别的出口（追问、
            # 事件发言、看图说话、主动开口、日程发言）准备到一半、还没发出去的话，
            # 从这里起算作废——只有"又发起了请求"才算打断，单纯来条消息不算。
            self.note_new_request(ctx.session_id)
            started = time.monotonic()
            # 生成是最慢的一步：新消息进来时不能等它写完整段才作废，
            # 这里让这次调用和取消请求赛跑（被取消时立刻放弃等待）。
            try:
                raw_ok, raw = await self._await_cancellable(
                    ctx.session_id,
                    self._ask_llm(
                        ctx.session_id,
                        system_prompt,
                        user_prompt,
                        contexts=history,
                        image_urls=list(ctx.image_urls) or None,
                        call_kind="vw_reply",
                        stage="reply",
                        persona_id=str(getattr(ctx, "persona_id", "") or ""),
                        # 这一轮**真的**进去了哪几块（后面调试页按它显示 included）
                        included=self._reply_included_blocks(state, ctx, blocked_actions),
                        # 没进去的逐条给理由：关着 / 没工具 / 预算 / 没图片 / 没候选 / 权限受限
                        excluded=self._reply_excluded_blocks(state, ctx, blocked_actions),
                    ),
                    what="这一轮回复",
                    timeout=REPLY_LLM_WAIT_SECONDS,
                )
            except Exception as exc:  # noqa: BLE001 - 生成炸了按失败处理，别吞掉
                self._log("warning", f"这一轮生成没走成：{exc}")
                raw_ok, raw = True, None
            finally:
                self._mark_timeline(ctx, "llm_done")
            if not raw_ok:
                # 被新消息打断：这一轮直接作废，水位线回退（下次从同一处重读）。
                # 也记进"连打次数"里：到上限之后插件层就不再发取消请求了。
                self._note_interrupt(ctx.session_id)
                # 这一轮名下的消息算进历史（_absorb_records），别再被下一轮当成
                # "生成期间新来的"而连环打断。
                self._abort_records(ctx.session_id, list(batch))
                self.clear_cancel_request(ctx.session_id)
                try:
                    await self.db.call(
                        "cancel_decision_for_regeneration", decision_id, now=self._now()
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log("debug", f"被打断的这一轮没能回退决策：{exc}")
                return ReplyOutcome(
                    ok=False,
                    error=REPLY_INTERRUPTED,
                    debug_messages=self.take_pending_echo(ctx.session_id),
                )
            if self.cancel_pending(ctx.session_id):
                # 模型已经写完、取消请求才到：这一轮照样作废（用户要的语义），
                # 而且必须在这里就返回——再往下走，她的几句会被下游的"取消后别说话"
                # 静默吞掉，谁都不知道这一轮说了什么。
                self._abort_records(ctx.session_id, list(batch))
                self.clear_cancel_request(ctx.session_id)
                try:
                    await self.db.call(
                        "cancel_decision_for_regeneration", decision_id, now=self._now()
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log("debug", f"被打断的这一轮没能回退决策：{exc}")
                return ReplyOutcome(
                    ok=False,
                    error=REPLY_INTERRUPTED,
                    debug_messages=self.take_pending_echo(ctx.session_id),
                )
            if raw is None:
                # 请求失败：这一轮的图没提交给模型，账上记 failed（下一轮可以重试，
                # 方案 §3.3——只有 delivered 才封死这一次出现）
                self.finish_meme_exposures(ctx, delivered=False)
                return ReplyOutcome(ok=False, error="大模型调用失败")
            # 请求确实发出去了（附件已经跟着提交）：认领到的这一次出现就此封死。
            self.finish_meme_exposures(ctx, delivered=True)
            # 扩展可以判"这一轮是废的"（模型丢了一句"我不能生成这类内容"）：
            # 不解析、不执行、不发送，直接重问一次；问满次数就这一轮不出声。
            if self.extensions.reply_is_bad(state, raw):
                guard_strikes += 1
                self._log(
                    "debug",
                    f"这一轮被扩展判为拒答/废输出，重新生成（第 {guard_strikes} 次）",
                )
                if guard_strikes <= REPLY_GUARD_RETRIES:
                    continue
                return ReplyOutcome(
                    ok=False,
                    error=REPLY_MUTED,
                    warnings=["模型拒答，重试后仍失败：这一轮不出声"],
                )
            # 阶段G3 保真校验：**模型这一版自己说要损一句**（``tease.on=true``）时才做
            # 确定性结构检查——有没有为梗新增承诺、编出这一轮证据里没有的数字/时间、
            # 或者声称做成了没做成的事（假完成态）。默认**不额外调模型修复**：没过就把
            # 这一版作废、下一版退回直答重来一次（和上面同样吃这一轮的重试预算）。
            # ``tease.on=false`` / 没有这个字段 / 闸和冷却没过 → 一个字都不改。
            if variation_brief is not None and not variation_direct_only:
                trial = parse_action_payload(
                    raw,
                    available_actions=self._parseable_action_ids(
                        node_id, blocked=blocked_actions
                    ),
                    valid_nodes=set(self.world.node_map()),
                    max_actions=self.world.limits.max_actions_per_message,
                    max_messages=say_limit,
                    json_fields=self.extensions.json_fields(),
                )
                tease = dict(trial.tease or {})
                wants_tease = bool(tease.get("on"))
                gate_allows = bool(
                    variation_gate is not None and variation_gate.allowed
                ) and not variation_banter_off
                if wants_tease and not gate_allows:
                    # 闸 / 冷却没过：**忽略**模型这次的自荐（不是报错），整句照原样发出去
                    variation_record = {
                        **(
                            variation_gate.to_dict()
                            if variation_gate is not None
                            else {}
                        ),
                        "allowed": False,
                        "applied": False,
                        "ignored": (
                            "这一轮已经明说要收着（_banter_gate），tease 按忽略处理"
                            if variation_banter_off
                            else "这一轮闸或冷却没过，tease 按忽略处理"
                        ),
                    }
                elif wants_tease:
                    style = str(tease.get("style") or "").strip().lower()
                    if not style:
                        # 只写了 on、没写 style：按本轮允许的第一个风格算，别为此整轮作废
                        style = (
                            variation_gate.styles[0] if variation_gate.styles else ""
                        )
                    gate = variation_gate
                    if style and not gate.allows(style):
                        variation_record = {
                            **gate.to_dict(),
                            "allowed": False,
                            "applied": False,
                            "ignored": f"风格 {style} 不在本轮允许范围里",
                        }
                    elif not style:
                        variation_record = {
                            **gate.to_dict(),
                            "allowed": False,
                            "applied": False,
                            "ignored": "没有可用的风格，tease 按忽略处理",
                        }
                    else:
                        completed, failed = self._variation_turn_actions(state)
                        ok, reasons = validate_variation(
                            "\n".join(
                                text
                                for item in trial.actions
                                if item.type == "say"
                                for text in (item.messages or [])
                            ),
                            variation_brief,
                            strategy=style,
                            evidence=self._variation_evidence(
                                state, ctx, batch=batch, prompt=user_prompt
                            ),
                            actions=[str(item.type) for item in trial.actions],
                            completed=completed,
                            failed=failed,
                        )
                        if ok:
                            # "应用"只是记账：话是模型自己写的，规则层一个字都没改
                            variation_record = {
                                **gate.to_dict(),
                                "strategy": style,
                                "target": str(tease.get("target") or ""),
                                "allowed": True,
                                "applied": True,
                                "source": "model",
                            }
                        else:
                            self._log(
                                "debug",
                                "表达变奏没通过保真校验，这一轮退回直答："
                                + "；".join(reasons or ["内容与事实对不上"]),
                            )
                            variation_record = {
                                **gate.to_dict(),
                                "strategy": style,
                                "allowed": False,
                                "applied": False,
                                "downgraded": "保真校验没过，这一轮退回直答",
                            }
                            if variation_strikes < 1:
                                # 一次重试：退回直答重来一版（不吞发言、也不把这段硬发出去）
                                variation_strikes += 1
                                variation_direct_only = True
                                continue
            if attempt >= MERGE_MAX_RESTARTS or len(batch) >= MERGE_MAX_TEXTS:
                break
            # 轮次总预算：这一轮已经拖得太久，就别再为新到的消息重来一版。
            # 手上这一版是好的，照发；新那几条不在这一批里、水位线也不会推它们，
            # 它们会走自己那一轮（宁可她分两次答，也不让一条回复拖成几分钟）。
            budget = float(
                getattr(self.world.limits, "reply_round_budget_seconds", 0.0) or 0.0
            )
            if budget > 0 and (time.monotonic() - wait_started) >= budget:
                self._log(
                    "debug",
                    f"这一轮回复已经花了 {time.monotonic() - wait_started:.1f} 秒"
                    f"（上限 {budget:.0f} 秒），不等新消息了，先答手上这几条",
                )
                break
            merged = self._take_merge_texts(
                ctx.session_id,
                started,
                exclude_keys={
                    key for key in (self.event_key_of(item) for item in batch) if key
                },
                exclude_text="" if ctx_key else ctx.text,
                limit=max(0, MERGE_MAX_TEXTS - len(batch)),
            )
            if not merged:
                break
            if self.cancel_pending(ctx.session_id) or (
                self._interrupt_pending() and self._interrupt_allowed(ctx.session_id)
            ):
                if self.cancel_pending(ctx.session_id):
                    self._abort_records(ctx.session_id, [*batch, *merged])
                else:
                    self._release_records(ctx.session_id, [*batch, *merged])
                self._note_interrupt(ctx.session_id)
                self.clear_cancel_request(ctx.session_id)
                await self.db.call("cancel_decision_for_regeneration", decision_id, now=self._now())
                return ReplyOutcome(ok=False, error=REPLY_INTERRUPTED, debug_messages=self.take_pending_echo(ctx.session_id))
            merged_event_ids = list(dict.fromkeys(self.event_key_of(record) for record in merged if self.event_key_of(record)))
            try:
                for record in merged:
                    await self.remember_source_event(record)
                extended = await self.db.call("extend_decision_inputs", decision_id, event_ids=merged_event_ids, now=self._now())
            except Exception as exc:
                self._log("warning", f"无法原子扩展回复批次：{exc}")
                extended = False
            if not extended:
                self._release_records(ctx.session_id, merged)
                break
            restarts += 1
            batch = self._sort_reply_batch([*batch, *merged])
            for record in merged:
                record["absorbed"] = True
                record["picked"] = True
            input_event_ids = list(dict.fromkeys([*input_event_ids, *merged_event_ids]))
            texts = [self._record_text(record) for record in batch]
            self._remember_replied_batch(batch)
            self._log("debug", f"又来了一条消息，合并成一次回复重新发起（共 {len(batch)} 条）")
        if raw is None:
            return ReplyOutcome(ok=False, error="大模型调用失败")

        parsed = parse_action_payload(
            raw,
            available_actions=self._parseable_action_ids(
                node_id, blocked=blocked_actions
            ),
            valid_nodes=set(self.world.node_map()),
            max_actions=self.world.limits.max_actions_per_message,
            max_messages=say_limit,
            json_fields=self.extensions.json_fields(),
        )
        # 这一通调用的完成原因（stop / length …）：解析失败时要靠它区分"模型自己
        # 收尾了但格式坏了"和"被 max_tokens 截断了"。拿不到就是空串 → 日志写 null。
        finish_reason = str(
            (self._last_llm.get(ctx.session_id) or {}).get("finish_reason") or ""
        )
        # 空内容的 say 直接丢掉：模型没想好要说什么时不该发一条空气泡
        actions = [
            item
            for item in parsed.actions
            if not (item.type == "say" and not item.messages)
        ]
        # 动作被丢弃 / 不可用 / 目标不认识 / 干脆没给动作：同槽位再问一次，
        # 只让它把这一轮的 JSON 修正重写（硬上限一次）。超时、异常、再解析失败
        # 都退回上面这份结果——重写只许变好，不许变差。
        if self._reply_needs_repair(parsed, actions):
            repaired = await self._repair_reply_actions(
                state,
                parsed,
                actions,
                session_id=ctx.session_id,
                node_id=node_id,
                blocked_actions=blocked_actions,
                say_limit=say_limit,
                finish_reason=finish_reason,
            )
            if repaired is not None:
                parsed, actions = repaired
        if not actions and not parsed.silent:
            # 用户 m00001：这一轮"她保持安静"是最难查的一种。事件日志里必须留下
            # 模型到底给了什么（原文 + 长度 + 头 200 字），否则只剩一句转述。
            await self._warn_unusable_reply(ctx.session_id, parsed.raw_text)
            # 10-26 事故：坏 JSON 又抢救不出台词 → 整段丢掉，绝不是"发原文"。
            # 单独一条事件，线上照着 detail.raw_output 就能把原文捞回来。
            if parsed.dropped_json:
                await self._log_dropped_json(
                    state, ctx.session_id, parsed, finish_reason=finish_reason
                )
            return ReplyOutcome(
                ok=False,
                reasoning=parsed.reasoning,
                warnings=parsed.warnings,
                error="模型没有给出任何动作",
                raw_text=parsed.raw_text,
                finish_reason=finish_reason,
                parse_repaired=parsed.parse_repaired,
                in_string_newlines=int(parsed.in_string_newlines or 0),
            )
        # 模型明确写了「这一轮不开口」（response: false）：要说的话在解析时就已经丢掉了，
        # 别的动作**照常执行**（她可能还想接着想、想换个地方、想记点什么）——
        # 所以这里不 return，只是在最后把这一轮标成"她自己没接话"。
        by_model = bool(parsed.silent)
        reason = str(parsed.silent_reason or "") if by_model else ""
        if by_model:
            # 这一轮**算她回过话**：水位线要推进（不然同一批消息下一轮会被原样再喂一遍），
            # 也**不能记成"接管失败"**——那是我们这边出了问题，这是她自己的选择。
            self._log(
                "debug",
                f"{ctx.session_id}：她这一轮没接话（{reason or '模型没写原因'}）"
                + (f"，另有 {len(actions)} 个动作照常执行" if actions else ""),
            )

        bind_generation_actions(actions, generation_context)
        await self.db.call('kv_set', f'generation-phase:{generation_context.phase_id}', asdict(generation_context))
        # --- 第三阶段：执行动作（重新持锁） ---
        outcome = TickOutcome(session_id=ctx.session_id)
        # 这一轮是**针对哪条会话**发生的：回显、工具执行、附带的图都跟它走。
        # 以前这里不设，落到 `_image_home` 的兜底就成了"代表会话"——群里的问题
        # 被回答在私聊就是这么来的（用户报的真机问题，2026-10-17）。
        outcome.speech_home = ctx.session_id
        # 触发这一轮的那句话：追问要拿它当上下文（她回的是哪一句、对方问的是什么）
        outcome.incoming_text = str(ctx.text or "")
        outcome.requester_user = str(getattr(ctx, "user_id", "") or "")
        outcome.topic_delivery = ReplyOutcome(ok=True, decision_id=decision_id, input_event_ids=input_event_ids,
            topic_snapshot=topic_snapshot, topic_source_snapshot=topic_source_snapshot,
            topic_request_text=ctx.text, topic_request_event_id=ctx.event_key)
        # 编号表按决策存（用户 m09933）：执行动作时要能换回**这一轮**渲染时的那张表，
        # 否则私聊/群聊各自渲染一次就会互相覆盖，她写的编号会指到别人头上。
        outcome.decision_id = decision_id
        outcome.live_segment_counter = 0
        # 这一轮真正交出去的图（编号 + 收藏状态 + 展示记账），M2 的续接要拿它当输入
        outcome.meme_images = list(ctx.meme_images or [])
        # 用户 m21077：预选清单里的「候选N」要能被 send_meme 认出来，否则她照着清单
        # 写编号也发不出去。find_meme 真跑过时以它给的候选为准。
        try:
            presets = getattr(self, "_meme_presets_by_decision", {}).pop(
                str(decision_id), []
            )
        except Exception:
            presets = []
        if presets and not outcome.meme_candidates:
            outcome.meme_candidates = [dict(item) for item in presets]
        # 这一轮是在哪儿发生的：日志里要标出来（她的存档与日志挂在组代表会话名下）
        outcome.place = ctx.session_id
        phase3_started = time.monotonic()
        async with self.session_state(ctx.session_id) as state:
            echo_marker = await self._event_marker(state)
            node = self.node(state.node_id) or self.node(self.default_node_id())
            state.note_reasoning(parsed.reasoning, source="reply")
            self._log_reasoning_skips(parsed.reasoning, actions)
            # 这一轮她对**当前说话人**的好感变化（模型自己判断，代码再削一次上限）
            if ctx.user_id:
                applied = self.profiles.apply_reply_affinity(
                    ctx.session_id,
                    ctx.user_id,
                    parsed.affinity_delta,
                    reason=str((parsed.reasoning or {}).get("intent") or "聊了这一轮")[:60],
                    now=self._now(),
                )
                if abs(applied) > 1e-9:
                    outcome.notes.append(f"好感 {applied:+.2f}")
            # 被吵醒的迷糊窗口里只准说话：不然她一边"半睡半醒"一边出门逛街，看着很假
            if self._startled_active(state):
                allowed = {"say", "think"}
                kept = [item for item in actions if item.type in allowed]
                dropped = [item.type for item in actions if item.type not in allowed]
                if dropped:
                    parsed.warnings.append(
                        "被吵醒的这一轮只让她说话 / 想事情，已丢掉："
                        + "、".join(dict.fromkeys(dropped))
                    )
                actions = kept
                if not actions:
                    return ReplyOutcome(
                        ok=False,
                        reasoning=parsed.reasoning,
                        warnings=parsed.warnings,
                        error="被吵醒的这一轮只允许说话",
                        raw_text=parsed.raw_text,
                        finish_reason=finish_reason,
                        parse_repaired=parsed.parse_repaired,
                        in_string_newlines=int(parsed.in_string_newlines or 0),
                    )
            # T12 Step 1：她可以先问一句 / 说等会儿 / 只做一半——这是"真正的预期违背"。
            # 三条边界都由 `core/agency.py` 的纯函数管死：求助与急事永远照做、7 天最多
            # 2 次、本轮本来就有失败（warnings）就直接照做。放在 apply_cancel 之前、
            # 动作执行之前：这一轮要执行的动作集合在这里定下来，后面不再改。
            try:
                agency_kind = agency_rules.normalize_kind(
                    getattr(parsed, "request_kind", "")
                )
                # 没说要什么 / 求助 / 急事这三种情况，判定必然是照做——不必为了拿一个
                # 只会被丢掉的 profile 去读一次关系存档（这是绝大多数轮次）。
                agency_profile = None
                if (
                    agency_kind
                    and agency_kind not in agency_rules.AGENCY_HARD_KINDS
                    and ctx.user_id
                ):
                    agency_profile = self.profiles.view(ctx.session_id, ctx.user_id)
                decision = self._agency_gate(
                    state, parsed, agency_profile, now=self._now()
                )
                # 用户 m00001：说出口的「等会儿」必须先落成一条真待办，才允许她这么回。
                # 落库失败就退回 comply——宁可不摆架子，也不许说一句兑现不了的承诺。
                decision = await self._commitment_decision(state, parsed, decision)
                # T12 Step 2：拦截点手里同时有"闸门改之前"和"改之后"的动作——只有这里
                # 才拿得到**真的** diff，这也是 agency_choice 里那对列表的唯一来源。
                agency_before = self._agency_action_signature(actions)
                agency_kept: list[str] = []
                agency_dropped: list[str] = []
                if decision.mode != "comply":
                    agency_extra: list[str] = []
                    agency_kept, agency_dropped = self._agency_apply(
                        parsed, decision, extra_notes=agency_extra
                    )
                    # 只从**已经算好的**这一轮动作里剔掉被没收的那些（按对象身份比）：
                    # 前面"被吵醒"之类的闸可能已经减过一次，从 parsed 重建会把它们放回来。
                    actions = self._agency_visible_actions(parsed, actions)
                    if agency_extra:
                        outcome.notes.append(
                            f"自主选择（{decision.mode}）：{'；'.join(agency_extra)}"
                        )
                agency_after = self._agency_action_signature(actions)
                # 只有"这一句真的在让她做事"（有点任务味）或者"她这轮没照做"才留流水：
                # 普通闲聊每轮都记一条，卡片会被"照做/没请求"刷满，反而看不出她的选择。
                if agency_kind or decision.mode != "comply":
                    await self._record_agency_choice(
                        state,
                        decision,
                        kind=agency_kind,
                        kept=agency_kept,
                        dropped=agency_dropped,
                        actions_before=agency_before,
                        actions_after=agency_after,
                        request=agency_rules.clip_text(ctx.text, 40),
                        intention_id=self._agency_current_intention_id(state),
                        outcome=outcome,
                    )
            except Exception as exc:  # noqa: BLE001 —— 出岔子就当"照做"，别弄丢这一轮
                self._log("warning", f"自主选择这一步没走成，按「照做」继续：{exc}")
            # T12 Step 3（E2）话题层：这一轮她有没有把话拐到自己身上、拐的那件事接上了没有。
            # **只记账 + 写待兑现，一个动作都不动**：字段不合规最多退回"照原样发出"。
            try:
                await self._apply_topic_steer(state, ctx, parsed, outcome=outcome)
            except Exception as exc:  # noqa: BLE001 —— 记不上账也不能挡住这一轮发言
                self._log("debug", f"话题层这一步没走成，按接话处理：{exc}")
            # 对方明确要求停下时，先把她的动作/安排停掉，再执行这一轮的动作
            await self.apply_cancel(state, parsed.cancel, ctx.text, outcome)
            await self._execute_actions(
                state, node, outcome, actions, depth=0, autonomous=False
            )
            # M3：同轮续接**一轮最多一次**（方案 §7）——她刚 `find_meme` 找到候选、
            # 或者刚收下一张而且说要发，就把候选 / 新编号交回给她（第二次调用）。
            # 放在动作执行之后、发送之前：她这一轮说的话和续接说的话同一批发出去。
            await self._maybe_continue_meme(state, node, outcome)
            # 「只要还没发出去就能打断」：动作这一段可能花很久，期间来的新消息
            # 仍然可以把这一轮作废——注意这时她的话还没写进留档、更没发出去。
            if restarts < MERGE_MAX_RESTARTS:
                late = self._take_merge_texts(
                    ctx.session_id,
                    phase3_started,
                    exclude_keys={
                        key for key in (self.event_key_of(item) for item in batch) if key
                    },
                    exclude_text="" if ctx_key else ctx.text,
                    limit=max(0, MERGE_MAX_TEXTS - len(batch)),
                )
                if (
                    late
                    and (
                        self.cancel_pending(ctx.session_id)
                        or (
                            self._interrupt_pending()
                            and self._interrupt_allowed(ctx.session_id)
                        )
                    )
                ):
                    if self.cancel_pending(ctx.session_id):
                        self._abort_records(ctx.session_id, [*batch, *late])
                    else:
                        self._release_records(ctx.session_id, [*batch, *late])
                    self._log(
                        "debug",
                        f"这一轮还没发出去，被新消息打断（共 {len(late)} 条待回）",
                    )
                    self._note_interrupt(ctx.session_id)
                    self.clear_cancel_request(ctx.session_id)
                    # 用户要求「打断＝那一轮没发生过」：这一轮的决策作废，下一轮
                    # 从同样的水位线重新读、重新生成。
                    try:
                        await self.db.call(
                            "cancel_decision_for_regeneration", decision_id, now=self._now()
                        )
                    except Exception as exc:  # noqa: BLE001 - 回退失败也别卡住这一轮
                        self._log("debug", f"被打断的这一轮没能回退决策：{exc}")
                    # 被打断的不只是"这一轮"，还有她已经想好的那几句：不记下来，
                    # 用户只会看到"她说了一半就没了"（2026-10-28 实机：两条 say
                    # 已经生成，回合被新消息打断，聊天里和日志里都找不到）。
                    dropped = [
                        str(item).strip()
                        for item in (outcome.messages or ())
                        if str(item or "").strip()
                    ]
                    # 用户明确要求「打断＝那一轮等于没发生过」：新消息打断时不留
                    # delivery_miss_note（她会以为自己说过、然后去补一句），
                    # 只记事件用于排查。别的打断来源（脚本、控制台）仍保留那句话。
                    caused_by_message = "新消息" in str(
                        (self.cancel_requested(ctx.session_id) or {}).get("reason") or ""
                    )
                    if dropped:
                        try:
                            if not caused_by_message:
                                state.delivery_miss_note = (
                                    "你刚才本来想把这几句说完，被新消息打断、没发出去："
                                    + "；".join(f"「{text}」" for text in dropped[:3])
                                    + "。想接着说就接着说完，不想提就算了。"
                                )
                                state.delivery_miss_at = self._now()
                            await self._log_event(
                                state,
                                "speech_dropped",
                                {"reason": "interrupted", "texts": [t[:120] for t in dropped]},
                            )
                        except Exception as exc:  # noqa: BLE001 - 记不上不连累这一轮
                            self._log("debug", f"被打断的发言没记上：{exc}")
                    return ReplyOutcome(
                        ok=False,
                        error=REPLY_INTERRUPTED,
                        # 慢动作之前她已经说出口的那几句已经发出去了：调用方别再发，
                        # 但也别当成"什么都没发生"
                        live_messages=list(outcome.live_messages),
                        live_sent=bool(outcome.live_messages),
                        debug_messages=self.take_pending_echo(ctx.session_id),
                    )
            # 扩展声明的结构化输出字段（v2 OutputField）：主插件不解释具体语义，
            # 只按声明形状清洗后统一转交；若扩展返回追加段落，接在本轮消息末尾（进留档、不占条数上限）。
            extra_text = ""
            if parsed.extra:
                here_sid = str(getattr(ctx, "session_id", "") or "")
                try:
                    ext_res = await self.extensions.extra(
                        state, parsed.extra, session_id=here_sid
                    )
                except TypeError:
                    ext_res = await self.extensions.extra(state, parsed.extra)
                if isinstance(ext_res, tuple):
                    handled, extra_text = bool(ext_res[0]), str(ext_res[1] or "")
                else:
                    handled = bool(ext_res)
                if handled:
                    await self._log_event(
                        state,
                        "ext_fields",
                        {
                            "fields": dict(parsed.extra),
                            "by": ctx.user_name or ctx.user_id,
                        },
                        outcome=outcome,
                    )
                if not extra_text and hasattr(self.extensions, "reply_extra"):
                    extra_text = await self.extensions.reply_extra(
                        state, parsed.extra, session_id=here_sid
                    )
            if extra_text:
                outcome.messages.append(extra_text)
                await self._log_event(
                    state,
                    "ext_reply_extra",
                    {"chars": len(extra_text), "text": extra_text[:200]},
                    outcome=outcome,
                )
            # 她这次说出去的话也要进聊天上下文：下一轮提示词里才有「你最近说过的话」，
            # 模型才知道自己刚用了什么说法，才能被要求换一种。
            # 已经即时发出去的那几句也算她说过（不然她刚说"等我两分钟"就不记得了）。
            # 这一轮动笔前的草稿（reasoning）跟着记进去：下一轮渲染时挂在她的台词后面
            # （「［你当时心里想的：…］」），跨轮次的意图才接得上——见 core/prompt.py
            # 的 render_chat_rows。整轮共用一份草稿，所以每条都传同一个值。
            said_thought = _thought_text(parsed.reasoning)
            # v3.1.0 随机打错字 + 正字自纠：直接注入到待发送与待记账的发言序列中，
            # 下面 note_chat 会连错字和纠正字一起写入聊天记录，让她在后续回合知道自己刚才打错了字。
            # 错字注入移至扩展 reply_replace 之后，避免把错字带入扩展扩写正文
            at_records_for_chat = [
                {
                    "id": str(uid),
                    "name": self._user_label(state, str(uid)) or str(uid),
                    "self": False,
                }
                for uid in list(getattr(outcome, "at_targets", []) or [])
                if str(uid).strip()
            ]
            for seg_idx, message in enumerate(outcome.said_messages()):
                recorded = state.note_chat(
                    user_id="__self__",
                    name=state.bot_current_nickname or state.bot_base_nickname or "你",
                    text=message,
                    now=self._now(),
                    keep=self.chat_history_limit(),
                    is_self=True,
                    thought=said_thought,
                    at=at_records_for_chat if seg_idx == 0 and at_records_for_chat else None,
                    origin=ctx.session_id,
                )
                state.note_reply(message, session_id=ctx.session_id)
                self.note_dialogue(state, text=message, is_self=True)
                # 这句话是在哪个会话里说的：留档只有一份，来源要标出来。
                # 用 note_chat 的返回值定位那一条（重复没记时是 None → 什么都不改）
                self._tag_chat_origin(state, ctx.session_id, recorded)
            # 水位线不在这里推进：改成**确实发出去之后**由发送方通知
            # （见 main.py 里的 mark_chat_replied_by_session）。这样被丢弃的、
            # 或发送失败的回复不会把"这批消息已经回过"记下来，下一轮还会看到它们。
            self.note_chat_note(state, parsed.chat_note, ctx.session_id)
            # 这一轮算不算"亲密互动"：亲昵口吻 / 肢体接触动作走更宽的效价量程
            # （闲聊那本账一点没松，见 _intimate_turn）。
            intimate = self._intimate_turn(state, parsed, actions)
            # 模型自己标的心情变化（主路径）：只在这一轮是她真的跟人说话时接受，
            # 自主轮不写，免得她凭空给自己加心情。
            if parsed.valence_delta:
                self._apply_valence_delta(state, parsed.valence_delta, intimate=intimate)
            # 「他还有件没说完的事」：记下来，之后到点可以接一句
            self.note_open_topic(state, ctx, parsed.open_topic)
            # 「你心里搁着的事」：她自己的事，挂着，会自己淡掉
            if parsed.heart_knot:
                self.note_heart_knot(state, parsed.heart_knot, about=str(ctx.user_id or ""))
            # 「他这笔账我记着了」：冲人的，会让她对他冷一档，而且只在他面前提
            if parsed.grudge:
                self.note_grudge(
                    state,
                    parsed.grudge,
                    user_id=str(getattr(ctx, "user_id", "") or ""),
                    user_name=str(getattr(ctx, "user_name", "") or ""),
                    session_id=str(getattr(ctx, "session_id", "") or ""),
                )
            # 「他道歉了 / 补上了」：那笔账划掉
            if parsed.forgive:
                self.resolve_grudge(state, user_id=str(getattr(ctx, "user_id", "") or ""))
            # 「我自己答应过的事」：她自己的账本，跟 open_topic 正好对称
            if parsed.own_topic:
                self.note_own_topic(
                    state,
                    parsed.own_topic,
                    user_id=str(getattr(ctx, "user_id", "") or ""),
                    user_name=str(getattr(ctx, "user_name", "") or ""),
                    session_id=str(getattr(ctx, "session_id", "") or ""),
                )
            if parsed.own_topic_done:
                self.mark_own_topic_done(
                    state, user_id=str(getattr(ctx, "user_id", "") or "")
                )
            # C（T12 Step 2 修）：她自己说"我要去做某件事"才算她自己的打算。
            # 以前这一步是系统从 own_topics 里猜的；现在只有回复里真的写了 intent
            # 才立（空话/占位在解析层就被挡掉了，见 json_actions._parse_self_intent）。
            if parsed.intent:
                await self._note_self_intention(
                    state,
                    parsed.intent,
                    session_id=str(getattr(ctx, "session_id", "") or ""),
                )
            self.mark_open_topics_asked(state, ctx)
            # 对方的口吻：模型判的优先，没判才用关键词表兜底（表只认字面，会认错反话）
            # 带上"谁说的"：同样一句难听的，亲近的人说她更受伤（见 _tone_magnitude）
            await self._apply_tone_pulse(
                state,
                parsed.tone or keyword_signal(ctx.text),
                user_id=str(getattr(ctx, "user_id", "") or ""),
                outcome=outcome,
                intimate=intimate,
            )
            # 「这一轮她确实在被人陪着说话」：孤独感落一小截（有每小时上限）。
            # 群里没点到她的旁观、插件命令、以及她这轮压根没接话，都不算。
            dropped = self._company_relief(state, ctx, parsed)
            if dropped > 0:
                outcome.notes.append(f"有人陪着说话：孤独感 -{dropped:.3f}")
            # 记下来给下一轮抽声音样例用：模型判的口吻比关键词表准得多
            state.last_user_tone = str(parsed.tone or "")
            # 主模型判的"这句在跟谁说话"：它比结构化信息看得多（没有 @ 的一句
            # 「你倒是说啊」它也能判出来），所以它说是别人就信它
            self._mark_reply_addressing(state, ctx, parsed.addressing)
            await self._echo_events_since(state, outcome, echo_marker)
            # 模型顺手给的总结只当"写记忆时的提示"，不单独落成一条记忆
            self.note_memory_hint(state, parsed.memory)
            # Only a validated proposal becomes a topic; memory retains its own role.
            if parsed.topic_proposal and self.topics_enabled():
                from ..topic_proposal import validate_topic_proposal
                allowed_source_ids = [self.event_key_of(record) for record in batch if self.event_key_of(record)]
                try:
                    sources = await self.db.call("get_source_events_by_ids", allowed_source_ids, scope_id=self.topic_scope(ctx.session_id))
                    proposal_result = validate_topic_proposal(parsed.topic_proposal, allowed_source_event_ids=allowed_source_ids, sources=sources, scope_id=self.topic_scope(ctx.session_id), now=self._now())
                    proposal = proposal_result.proposal
                    if proposal:
                        data = proposal if isinstance(proposal, dict) else vars(proposal)
                        await self.register_source_topic(state, summary=data["summary"], source_kind=SOURCE_KIND_CHAT,
                            facts=tuple(str(row.get("raw_text") or row.get("model_text") or "") for row in sources.values()),
                            source_event_ids=data["source_event_ids"], importance=0.6,
                            details={"session": ctx.session_id, "share_angle": data.get("share_angle", ""), "relevant_contexts": data.get("relevant_contexts", [])},
                            sensitivity=data.get("visibility", {}).get("sensitivity", "private"),
                            # 当事人只认说话的人：这一轮是 ctx.user_id 在说
                            person_ids=(str(ctx.user_id or ""),),
                            persons=data.get("visibility", {}).get("subject_ids", ()),
                            origin_session_id=ctx.session_id)
                except Exception as exc:
                    self._log("warning", f"谈资提案来源不可验证，拒绝登记：{exc}")
            # T8-2 即时通道：这一轮听到/想到的一件事，过质量闸后做成谈资（每轮最多 1 条）。
            # 来源就是本轮这批消息；同一 source 只说一次由 record_chat_share 判。
            if parsed.share and self.topics_enabled():
                from ..topic_policy import HEARD_IN_GROUP, HEARD_IN_PRIVATE
                share_sources = [self.event_key_of(record) for record in batch if self.event_key_of(record)]
                share_facts: list[str] = []
                try:
                    if share_sources:
                        share_rows = await self.db.call("get_source_events_by_ids", share_sources, scope_id=self.topic_scope(ctx.session_id))
                        share_facts = [str(row.get("raw_text") or row.get("model_text") or "")
                                       for row in (share_rows or {}).values()]
                except Exception as exc:
                    self._log("debug", f"谈资来源读不出来，这次只按摘要记：{exc}")
                await self.record_chat_share(
                    state, parsed.share, source_event_ids=share_sources,
                    facts=tuple(share_facts), session_id=ctx.session_id,
                    heard_in=(HEARD_IN_PRIVATE if ctx.is_private else HEARD_IN_GROUP),
                    speaker=str(ctx.user_id or ""),
                )
            if variation_record.get("applied"):
                # 这一轮真的损了一句：把轮次号写进 state（键 = state.session_id），
                # 接着这几轮不再换说法（min_gap）。写进 state 才扛得住重启——
                # 上一版写在内存 dict 里，而且写用 ctx.session_id、读用 state.session_id。
                self._mark_variation(state, int(getattr(state, "chat_seq", 0) or 0))
            # v3.1.0 冷路径异步记账：热路径保留 intent 与核心回复，事后记账（记忆/好感/话题等）
            # 捕获当前 mood_version 乐观锁快照后异步丢给打杂模型处理。
            self._maybe_spawn_cold_accounting(
                state=state,
                ctx=ctx,
                parsed=parsed,
                outcome=outcome,
                persona_text=persona_text,
                intimate=intimate,
            )
            await self._log_event(
                state,
                "reply",
                {
                    "user": ctx.user_name or ctx.user_id,
                    "wake": ctx.is_wake,
                    # 已经即时发出去的那几句也要算：日志里记的是她这一轮说过的全部话
                    "messages": outcome.said_messages(),
                    "reasoning": parsed.reasoning,
                    "actions": [item.type for item in actions],
                    "plan_mode": parsed.plan_mode,
                    "cancel": parsed.cancel,
                    # 模型原话 + 解析时丢掉的东西：以后排查"她为什么没做这件事"不用再猜
                    # 原始 JSON 不再截成 500 字（用户 m5973：要"原原本本看整个 json"）。
                    # 调试页要真能照原样读，事件库也留得下；只有极端长才截到 2 万。
                    # 用户 m00001 的 M2：**保留换行**（以前走 `_clip_text` 会把裸换行压成
                    # 半角空格，日志里就看不出模型到底在哪折了行）。`raw_output_fields`
                    # 不碰换行，顺带把密钥擦掉、超限时标出总字数；空文本返回 {}。
                    "raw": raw_output_fields(parsed.raw_text, limit=20000).get("raw_output", ""),
                    "warnings": list(parsed.warnings),
                    # 用户 m00001：这一轮的 JSON 是靠**修复**才读出来的（字符串里的裸换行 /
                    # 被换开的键名）。只在真修过时才写这两个键，干净轮次的事件结构不变；
                    # ``in_string_newlines`` 就是"今天又撞上折行节点几次"的统计口径。
                    **(
                        {
                            "parse_repaired": parsed.parse_repaired,
                            "in_string_newlines": int(parsed.in_string_newlines or 0),
                        }
                        if parsed.parse_repaired
                        else {}
                    ),
                    # 用户 m00001：**有警告**的这一轮（动作被丢弃 / 不可用 / 目标不认识）
                    # 额外留一份结构化原文（长度 + 头 200 字），和 reply_repair 事件对齐；
                    # 干净的成功轮次只有上面那条 "raw"，不再多存一份。
                    **(raw_output_fields(parsed.raw_text) if parsed.warnings else {}),
                    "auto_travel": list(outcome.auto_travel),
                    # 这一轮用的是哪个表达格、实际允许几条：日志页能直接对照
                    "style_cell": state.last_style_cell,
                    "say_limit": int(state.last_say_limit or 0),
                    # 模型自己标的心情变化（正 = 变好，负 = 变差）
                    "valence_delta": round(float(parsed.valence_delta or 0.0), 3),
                    # 对方这一轮的口吻（模型判的）：信号不对时，日志里能一眼看出来
                    "tone": str(parsed.tone or ""),
                    # 这句是在跟谁说话（模型判的）：判成 "others" 时这一条会被标出来
                    "addressing": str(parsed.addressing or ""),
                    # 这一轮生成出来的图（生图 / 出图的动作）：日志里能看出贴了几张
                    "images": len(self._group_images(outcome)),
                    # 模型有没有说她这句在等人回话（用户 m14293：日志里要能看见）。
                    # ``None`` = 模型没给这个字段，后端会退回字面判断。
                    "expects_reply": parsed.expects_reply,
                    # 模型写的 send_to 最后落到哪（raw → 会话标签 → 发/不发）
                    "targets": list(outcome.target_notes),
                    # 她这一轮想引用哪句、对上了没有（用户 m14293）
                    "quote": dict(outcome.quote_log or {}),
                    "at_targets": list(outcome.at_targets or []),
                    # 这一轮的表达变奏（阶段G）：为什么换 / 没换、用了哪种说法、
                    # 力度、筛子点数、依据的事实来源。没开变奏时是空表。
                    "variation": dict(variation_record),
                },
                persona_id=ctx.persona_id,
                place=ctx.session_id,
                origin_session=ctx.session_id,
            )

        # 没有对外发言（例如她只 think / 只换了个地方）就交回主人格，
        # 保证用户不会因为"她今天不想说话"而收不到任何回应。
        # 前面的门禁（被叫醒等）攒下的回显排在最前面——它们本来就发生在这轮之前。
        pending = self.take_pending_echo(ctx.session_id)
        # 引用不再有"档位"（用户 m09933）：不默认引用触发她的那条，只有她自己
        # 写了编号才引用。所以这里没有 quote_hint 要算了。
        if outcome.said_messages() or outcome.routed or outcome.routed_images:
            # 她真的开口了（哪怕只是私下补了一句）：记进本小时的被动回复额度
            async with self.session_state(ctx.session_id) as state:
                self._count_passive_reply(state)
        # 扩展可以决定"这一轮她**到底发什么**"（H 模式：整段正文由扩展写出来）。
        # 返回 None = 照常发；返回空串 = 这一轮她的独立发言被静默（什么都不发）；
        # 返回文本 = 用这段原样替换她本来要发的内容。
        silenced = False
        if outcome.messages:
            raw_text = "\n".join(
                str(item) for item in outcome.messages if str(item).strip()
            )
            try:
                picked = await self.extensions.reply_replace(
                    state, raw_text, session_id=ctx.session_id
                )
            except Exception:
                picked = None  # 扩展出错 = 不干预：绝不能因为扩展有问题就发不出话
            if picked is not None:
                if str(picked).strip():
                    self._apply_reply_replacement(outcome, str(picked), session_id=ctx.session_id, raw=raw_text)
                else:
                    # 静默：连"只说给别的会话"的那几句也一起收掉——这一轮她什么都没发。
                    # 但"她回过话"这件事必须照常记：水位线要推进（见 ReplyOutcome.silenced），
                    # 不然世界以为这批消息没被回过，下一轮会把同一批原样再喂一遍。
                    outcome.messages = []
                    outcome.routed = {}
                    outcome.routed_images = {}
                    outcome.live_messages = []
                    silenced = True
            else:
                # 仅在未被扩展接管改写时，才对日常短回复按概率注入错字 + 正字自纠
                self._maybe_inject_typo(state, outcome)
        if by_model:
            # 她自己说了这一轮不开口：要说的话在解析时已经丢掉（别的动作上面照常跑完了），
            # 这里只把这一轮标成"回过话但不发声"。交给调用方的语义和扩展静默一样
            # （推进水位线、别再发、也别落回主人格），日志上靠 silent_by_model 区分是谁的主意。
            silenced = True
        if outcome.said_messages() and not silenced:
            async with self.session_state(ctx.session_id) as state:
                await self._promote_queued_help_after_reply(state, outcome, ctx.session_id)
        await self.db.call("finish_decision", decision_id,
            "decided_silent" if silenced and not (self._group_images(outcome) or outcome.routed_images or outcome.routed or outcome.live_messages or outcome.messages) else "ready_to_send",
            now=self._now())
        flush_fn = getattr(self.extensions, "flush_post_turn", None)
        if callable(flush_fn):
            try:
                await flush_fn(str(ctx.session_id or ""))
            except Exception:
                pass
        emit_fn = getattr(self.extensions, "emit_event", None)
        if callable(emit_fn):
            try:
                await emit_fn(
                    "reply.sent",
                    session_id=str(ctx.session_id or ""),
                    payload={
                        "messages": list(outcome.messages),
                        "silenced": bool(silenced),
                        "user_id": str(ctx.user_id or ""),
                    },
                )
            except Exception:
                pass
        allowed_topic_ids = {str(row.get("topic_id") or "") for row in topic_snapshot}
        validated_used_ids = [key for key in parsed.used_topic_ids if key in allowed_topic_ids]
        return ReplyOutcome(
            decision_id=decision_id, input_event_ids=input_event_ids,
            topic_snapshot=topic_snapshot, used_topic_ids=validated_used_ids,
            topic_source_snapshot=topic_source_snapshot,
            topic_request_text=ctx.text, topic_request_event_id=ctx.event_key,
            incoming_text=str(ctx.text or ""),
            expects_reply=parsed.expects_reply,
            addressed_user=str(ctx.user_id or ""),
            pending_speech_bindings={target: list(rows) for target, rows in outcome.pending_speech_bindings.items()},
            requires_generation_bindings=outcome.requires_generation_bindings,
            # 只要她在**任何地方**说了话，这一轮就算成立（不然只写私聊那句时
            # 会被判成"没产生对外发言"，交回主人格又多回一条）；被静默的一轮
            # 也算成立——那句话已经处理过了，只是没发出去。
            ok=bool(
                outcome.said_messages() or outcome.routed or outcome.routed_images
            )
            or silenced,
            silenced=silenced,
            silent_by_model=by_model,
            silent_reason=reason,
            # 静默时水位线按它推进：只算当前会话，别处那几句已经被收掉了
            replied_sessions=[str(ctx.session_id)] if silenced else [],
            messages=list(outcome.messages),
            # 已经即时发出去的那几句：调用方别再发一遍，但日志与额度要算上
            live_messages=list(outcome.live_messages),
            live_sent=bool(outcome.live_messages),
            images=self._group_images(outcome),
            routed={
                str(key): list(value)
                for key, value in (outcome.routed or {}).items()
                if list(value)
            },
            routed_images={
                str(key): list(value)
                for key, value in (outcome.routed_images or {}).items()
                if list(value)
            },
            # 引用不再有档位（用户 m09933）：不默认引用，只响她自己写的编号
            quote_message_id=str(getattr(outcome, "quote_message_id", "") or ""),
            at_targets=list(getattr(outcome, "at_targets", []) or []),
            recall_quirks=dict(getattr(outcome, "recall_quirks", {}) or {}),
            reasoning=parsed.reasoning,
            warnings=parsed.warnings,
            tail=parsed.tail,
            leading_text=parsed.leading_text,
            debug_messages=pending + list(outcome.debug_messages),
            debug_positions=[0] * len(pending) + list(outcome.debug_positions),
            error=(
                "" 
                if (
                    outcome.said_messages()
                    or outcome.routed
                    or outcome.routed_images
                    or by_model
                )
                else "模型没有产生对外发言"
            ),
        )

    @staticmethod
    def _reply_needs_repair(
        parsed: ParseResult, actions: list[PlannedAction]
    ) -> bool:
        """这一轮要不要让模型把动作 JSON 重写一次。

        只在"动作有硬伤"时触发：被丢弃 / 不可用 / 目标节点不存在 / 目标不认识 /
        动作写成文本，或者干脆一个动作都没给。``silent``（她自己写了不开口）不算问题；
        只有"台词条数超过建议"这类无伤警告也不算。
        """

        if parsed.silent:
            return False
        if not actions:
            return True
        return any(
            mark in str(warning)
            for warning in parsed.warnings
            for mark in REPLY_REPAIR_WARNING_MARKS
        )

    async def _log_dropped_json(
        self,
        state: WorldState,
        session_id: str,
        parsed: ParseResult,
        *,
        finish_reason: str = "",
    ) -> None:
        """坏 JSON 整段丢掉时写一条 ``reply_dropped_json``（用户 m00001，10-26 事故）。

        这一轮**一个字都没发出去**：模型给的是"像 JSON 的原文"，又抢救不出可读台词。
        原文全文进 ``raw_output``（:data:`RAW_DROPPED_LIMIT` = 2 万字，同 ``reply`` 事件的
        口径），:func:`raw_output_fields` 顺带给出 ``raw_len`` / ``raw_head``——线上再出现时
        照着这条事件就能把原文捞回来，不用再靠群里已经发出去的半句去反推。
        """

        raw_fields = raw_output_fields(parsed.raw_text, limit=RAW_DROPPED_LIMIT)
        if not raw_fields:
            return
        try:
            await self._log_event(
                state,
                "reply_dropped_json",
                {
                    "session_id": session_id,
                    "warnings": [str(item)[:160] for item in parsed.warnings[:6]],
                    "actions": 0,
                    # 拿不到就写 null：不编一个 "stop" 出来
                    "finish_reason": finish_reason or None,
                    **raw_fields,
                },
            )
        except Exception as exc:  # 观测不许盖过真正的失败
            self._log("debug", f"写 reply_dropped_json 事件失败（{session_id}）：{exc}")

    async def _warn_unusable_reply(self, session_id: str, raw_text: str) -> None:
        """模型这一轮的输出没法用：打一条**带原文**的 WARN（用户 m00001）。

        只在失败路径调用：正常成功的那一轮由 ``reply`` 事件记 ``raw``。
        日志里留 500 字，全文（2 万字以内）进事件库的 ``raw_output``。
        前缀必须带会话与 world_time——线上要能对上"哪一刻、哪个会话"。
        """

        if not raw_output_fields(raw_text):
            return
        try:
            state = await self.load_state(session_id, cold_start=False)
            world_time = int(getattr(state, "world_time", 0) or 0)
        except Exception as exc:  # 观测不许盖过真正的失败
            world_time = 0
            self._log("debug", f"读 world_time 失败（{session_id}）：{exc}")
        self._log(
            "warning",
            f"{session_id} 模型这一轮的输出没法用（world_time={world_time}）："
            + _clip_log(scrub_secrets(raw_text), RAW_WARN_LIMIT),
        )

    async def _record_user_message(
        self, state: WorldState, ctx: MessageContext
    ) -> tuple[list[str], bool]:
        """记录一条用户消息带来的全部影响，返回要给提示词的额外说明。

        接管回复和自主行为共用这一段，保证两条路径的状态演化完全一致。
        第二个返回值表示这次是不是把她叫醒了（调用方负责写一条事件日志）。
        """

        now = self._now()
        self._note_images(state, self._unattached_images(ctx), origin=ctx.session_id)
        state.touch_user(
            ctx.user_id or "unknown",
            name=ctx.user_name,
            anchor="near:bot" if ctx.is_wake else "topic_center",
            max_tracked=self.world.limits.max_active_users_tracked,
        )
        if not self.is_plugin_command(ctx.text):
            # 插件自己的指令（/vw …）不算"群里说的话"：它是管理入口，不是有人在跟她讲话。
            # 不挡的话她会把「/vw event 逛街被跟了」当成"主人讲给我听的事"。
            recorded = state.note_chat(
                user_id=ctx.user_id or "unknown",
                name=ctx.user_name,
                text=ctx.text,
                now=now,
                keep=self.chat_history_limit(),
                images=ctx.chat_images,
                media_ids=ctx.chat_media_ids,
                origin=ctx.session_id,
                message_id=ctx.message_id,
                event_id=ctx.event_id,
            )
            self._tag_chat_origin(state, ctx.session_id, recorded)
        self._note_session_activity(state, ctx)
        state.last_user_activity_at = now
        self.engagement.on_user_replied(state)
        # 名字/昵称也在这儿再刷一次（不带计数，免得和 note_presence 里那次重复）
        # 临时会话（还没熟）：不写档案，也不写"聊过"（用户 m00001 需求 7）。
        skip_profile = self._temp_skip_memory(ctx.session_id, ctx.user_id)
        if not skip_profile:
            self.profiles.touch(
                ctx.session_id, ctx.user_id, ctx.user_name, now=now, count_message=False
            )
        if ctx.is_wake or ctx.is_mentioned or ctx.is_private:
            # 他直接跟她说话了：对他的想念清零（群里别人聊得再热都不算）
            state.miss[str(ctx.user_id or "")] = 0.0
            # 而且下一次"想他"也要重新随机等一段时间，别刚聊完转头又惦记
            state.miss_ready_at[str(ctx.user_id or "")] = self._next_miss_open_at(now)
            # 「聊过」和「见过」分开记：想念只认"他直接跟她说过话"
            if not skip_profile:
                self.profiles.note_talked(ctx.session_id, ctx.user_id, now=now)
        # 这一轮确实聊过了，推进心情版本
        state.bump_mood_version()
        self.dynamics.apply_event(state, "topic_engaged", now=now)
        # 对方的口吻**由主模型判**（`tone` 字段），在回复生成之后统一落地
        # （见 ``handle_reply`` 里的 ``_apply_tone_pulse``）。
        # 这里只做「有人叫了她」这一件事：口吻不再在这里二次触发，
        # 否则同一句"亲亲"会被算两次脉冲。
        if ctx.is_wake:
            self.dynamics.apply_event(state, "mention_bot", now=now)
        # 群里热闹这条**要限流**：以前每来一条消息就结算一次，刷屏时把孤独一路扣光。
        # 现在每 5 分钟最多算一次，而且它只给一点心潮——孤独与无聊都不动
        # （无聊驱动她换地方，不能因为群里吵就一直待着）。
        if (
            ctx.is_group_lively or self._group_is_lively(state, now=now)
        ) and self._group_lively_allowed(ctx.session_id, now):
            self.dynamics.apply_event(state, "group_lively", now=now)
            if not ctx.is_wake:
                # 群里在聊、但没人在跟她说话：更闷、更想找人说两句
                self.dynamics.apply_event(state, "left_out", now=now)

        # 醒来：冷启动之后第一次有消息，从"刚醒"转成空闲
        if state.state == STATE_AWAKENING and state.world_time > 0:
            state.state = STATE_IDLE

        notes: list[str] = []
        woke = False
        # 睡眠中被明确叫醒 -> 打断睡眠
        if self._is_asleep(state) and self._wake_hit(ctx):
            await self._wake_up_state(state, ctx)
            if state.wake_note:
                notes.append(state.wake_note)
            woke = True
        # 「等会儿再睡」：说话算数——她说好了再待一会儿，就真的把这轮睡眠往后推。
        # 放在 sleep_notes 之前：这一轮给她的说明就该是"别催他"那版。
        delay_word = self._sleep_delay_hit(ctx, state)
        if delay_word:
            self.delay_sleep(
                state,
                reason=f"他说「{delay_word}」",
                by=str(ctx.user_name or ctx.user_id or ""),
            )
        if not state.is_sleeping:
            # 有人跟她说话本身就压一点困意：聊起来了就不会一下就困死过去
            self.relieve_sleep_pressure(state)
        notes.extend(self.sleep_notes(state))
        if not state.cold_start_done:
            notes.append(
                "你刚从沉睡中苏醒，还有点迷糊。说话可以简短、带点困意。"
                "这是你第一次在这个会话里醒来。"
            )
            state.cold_start_done = True
        return notes, woke

    async def note_presence(self, ctx: MessageContext) -> None:
        """轻量记录「谁在说话」，不触发任何 LLM 调用。

        群聊里大部分消息不会走到主人格，但 Bot 需要知道谁在场，因此单独提供这个入口。
        每条消息都会记一笔（存在感 + 最近聊天上下文），状态体量很小、写入在 SQLite WAL 下开销可控。
        """

        if not self.is_enabled(ctx.session_id):
            return
        if not ctx.user_id:
            return
        now = self._now()
        async with self.session_state(ctx.session_id) as state:
            self._note_presence(state, ctx)
            # 到达记录只在调试模式下写：正常运行时"谁说了什么、判断成什么"
            # 由意图路由插件那本流水负责，这边不用再留一份。
            if self.debug:
                await self._log_event(
                    state,
                    "incoming",
                    {
                        "user": ctx.user_name or ctx.user_id,
                        "user_id": ctx.user_id,
                        "text": _clip_log(ctx.text),
                        "wake": bool(ctx.is_wake),
                        "mentioned": bool(ctx.is_mentioned),
                        "soft": bool(ctx.is_soft_wake),
                        "private": bool(ctx.is_private),
                        "images": len(list(ctx.image_urls or [])),
                    },
                    origin_session=ctx.session_id,
                )

    def _resolve_say_at_targets(self, state: WorldState, raw_targets: Sequence[str]) -> list[str]:
        """把 say 动作里的 ``at`` 目标解析成真实平台 user_id（支持直接写 ID 或最近群聊昵称）。"""

        self_id = str(getattr(state, "bot_qq", "") or "").strip()
        name_to_id: dict[str, str] = {}
        known_ids: set[str] = set()
        for uid, info in (getattr(state, "user_presence", None) or {}).items():
            uid_text = str(uid or "").strip()
            if not uid_text or uid_text in ("__self__", "unknown", self_id):
                continue
            known_ids.add(uid_text)
            if isinstance(info, dict):
                uname = str(info.get("name") or "").strip()
                if uname:
                    name_to_id[uname] = uid_text
        for row in reversed(list(getattr(state, "recent_chat", None) or [])):
            if not isinstance(row, dict) or row.get("is_self") or row.get("internal"):
                continue
            uid_text = str(row.get("user_id") or "").strip()
            uname = str(row.get("name") or "").strip()
            if not uid_text or uid_text in ("__self__", "unknown", self_id):
                continue
            known_ids.add(uid_text)
            if uname and uname not in name_to_id:
                name_to_id[uname] = uid_text
        resolved: list[str] = []
        seen: set[str] = set()
        for item in raw_targets:
            token = str(item or "").strip().lstrip("@＠").strip()
            if not token or token in ("__self__", self_id):
                continue
            uid = token if token in known_ids else name_to_id.get(token, token)
            if uid in ("__self__", self_id) or uid in seen:
                continue
            seen.add(uid)
            resolved.append(uid)
            if len(resolved) >= 5:
                break
        return resolved

    def _maybe_inject_typo(self, state: WorldState, outcome: TickOutcome) -> None:
        """按配置概率为这一轮的 ``messages`` 注入活人手滑（错字 / 拼音误触 / 劈半句）及撤回或纠偏。"""

        style = getattr(self.world, "reply_style", None)
        if style is None or not bool(getattr(style, "typo_enabled", False)):
            return
        if not outcome.messages:
            return
        has_shaky_fn = getattr(self, "has_aftermath", None)
        shaky = bool(callable(has_shaky_fn) and has_shaky_fn(state, "shaky_typing"))
        affect = float(getattr(state, "affect", 0.0) or 0.0)
        if shaky:
            prob = float(getattr(style, "typo_shaky_probability", 0.14) or 0.14)
        elif affect >= 0.7:
            prob = float(getattr(style, "typo_high_arousal_probability", 0.08) or 0.0)
        else:
            prob = float(getattr(style, "typo_base_probability", 0.03) or 0.0)
        min_len = int(getattr(style, "typo_min_message_length", 6) or 6)
        max_n = int(getattr(style, "typo_max_per_conversation", 1) or 1)
        allow_recall = bool(getattr(style, "typo_recall_enabled", True)) and callable(
            getattr(self.messenger, "recall_message", None)
        )
        updated, edits = apply_liveliness_quirks(
            outcome.messages,
            enabled=True,
            probability=prob,
            min_length=min_len,
            max_per_conversation=max_n,
            typo_enabled=True,
            pinyin_enabled=bool(getattr(style, "typo_pinyin_enabled", True)),
            split_enabled=bool(getattr(style, "typo_split_enabled", True)),
            allow_recall=allow_recall,
            valence=float(getattr(state, "valence", 0.0) or 0.0),
            rng=self.typo_rng,
        )
        if not edits:
            return
        outcome.messages = updated
        inserted_indices: list[int] = []
        recall_map = dict(getattr(outcome, "recall_quirks", {}) or {})
        for ed in edits:
            if ed.resolution == "recall_resend":
                recall_map[ed.index] = {
                    "kind": ed.kind,
                    "sent_text": ed.sent_text,
                    "original": ed.original,
                    "followup_text": ed.followup_text,
                    "delay_seconds": ed.delay_seconds,
                }
            elif ed.resolution in ("followup", "split"):
                inserted_indices.append(ed.index)
        outcome.recall_quirks = recall_map
        if inserted_indices and outcome.requires_generation_bindings:
            bindings = outcome.pending_speech_bindings.get(outcome.session_id)
            if isinstance(bindings, list):
                for idx in reversed(inserted_indices):
                    if 0 <= idx <= len(bindings):
                        bindings.insert(idx + 1, None)

    def _cold_accounting_enabled(self) -> bool:
        cfg = getattr(self.world, "cold_accounting", None)
        return bool(getattr(cfg, "enabled", True)) if cfg is not None else False

    def _cold_split_active(self) -> bool:
        if not self._cold_accounting_enabled():
            return False
        if self.helper_llm is None:
            return False
        allow_shared = bool(
            getattr(getattr(self.world, "cold_accounting", None), "allow_shared_llm", False)
        )
        return bool(
            self._has_dedicated_helper_llm
            or self.helper_llm is not self.llm
            or allow_shared
        )

    def _cold_mood_refine_enabled(self) -> bool:
        cfg = getattr(self.world, "cold_accounting", None)
        return bool(getattr(cfg, "mood_refine_enabled", True)) if cfg is not None else True

    def _should_run_cold_accounting(
        self, ctx: MessageContext, parsed: ParseResult, outcome: TickOutcome
    ) -> bool:
        if not self._cold_split_active():
            return False
        if bool(getattr(parsed, "silent", False)):
            return False
        if not (outcome.said_messages() or outcome.routed):
            return False
        if self.is_plugin_command(getattr(ctx, "text", "") or ""):
            return False
        return True

    def _maybe_spawn_cold_accounting(
        self,
        *,
        state: WorldState,
        ctx: MessageContext,
        parsed: ParseResult,
        outcome: TickOutcome,
        persona_text: str,
        intimate: bool,
    ) -> None:
        if not self._should_run_cold_accounting(ctx, parsed, outcome):
            return
        uid = str(getattr(ctx, "user_id", "") or "")
        inline_filled = {
            "memory": bool(str(parsed.memory or "").strip()),
            "chat_note": bool(str(parsed.chat_note or "").strip()),
            "open_topic": bool(str(parsed.open_topic or "").strip()),
            "heart_knot": bool(str(parsed.heart_knot or "").strip()),
            "grudge": bool(str(parsed.grudge or "").strip() or parsed.forgive),
            "own_topic": bool(str(parsed.own_topic or "").strip() or parsed.own_topic_done),
            "affinity_delta": abs(float(parsed.affinity_delta or 0.0)) > 1e-9,
        }
        grudge_row = self.grudge_for(state, uid) if uid else None
        job = {
            "session_id": str(ctx.session_id),
            "user_id": uid,
            "user_name": str(getattr(ctx, "user_name", "") or ""),
            "is_private": bool(getattr(ctx, "is_private", False)),
            "user_text": str(getattr(ctx, "text", "") or ""),
            "bot_messages": list(outcome.said_messages()),
            "persona_brief": str(persona_text or "")[:300],
            "existing_open_topics": [
                str(item.get("text") or "")
                for item in (state.open_topics or [])
                if isinstance(item, dict) and str(item.get("who") or "") == uid
            ],
            "existing_own_topics": [
                str(item.get("text") or "")
                for item in (state.own_topics or [])
                if isinstance(item, dict)
            ],
            "existing_grudge": str((grudge_row or {}).get("reason") or ""),
            "hot_tone": str(parsed.tone or ""),
            "hot_valence_delta": float(parsed.valence_delta or 0.0),
            "snapshot_mood_version": int(getattr(state, "mood_version", 0) or 0),
            "intimate": bool(intimate),
            "now_ts": float(self._now()),
            "inline_filled": inline_filled,
        }
        try:
            task = asyncio.create_task(self._run_cold_accounting(job))
        except RuntimeError:
            return
        self._cold_tasks.add(task)
        task.add_done_callback(self._cold_tasks.discard)

    async def drain_cold_tasks(self) -> None:
        """等待所有在飞冷路径记账任务结束（主要用于测试与优雅停机）。"""

        pending = [t for t in list(self._cold_tasks) if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _run_cold_accounting(self, job: dict[str, Any]) -> None:
        """冷路径异步记账：调用打杂模型抽取记忆/好感/话题等，再持锁写库（情绪带乐观锁）。"""

        session_id = str(job.get("session_id") or "")
        if not session_id:
            return
        try:
            now_dt = datetime.fromtimestamp(float(job.get("now_ts") or self._now()))
        except (OSError, OverflowError, ValueError):
            now_dt = None
        pronoun = pronounce_for(getattr(self.world, "gender", "female"))
        sys_p, user_p = self.prompts.build_cold_accounting_prompt(
            user_id=str(job.get("user_id") or ""),
            user_name=str(job.get("user_name") or ""),
            is_private=bool(job.get("is_private", False)),
            user_text=str(job.get("user_text") or ""),
            bot_messages=list(job.get("bot_messages") or []),
            now=now_dt,
            persona_brief=str(job.get("persona_brief") or ""),
            existing_open_topics=list(job.get("existing_open_topics") or []),
            existing_own_topics=list(job.get("existing_own_topics") or []),
            existing_grudge=str(job.get("existing_grudge") or ""),
            hot_tone=str(job.get("hot_tone") or ""),
            hot_valence_delta=float(job.get("hot_valence_delta") or 0.0),
            profile_enabled=bool(getattr(self.world.profile, "enabled", True)),
            mood_refine_enabled=self._cold_mood_refine_enabled(),
            pronoun=pronoun,
        )
        raw = await self._ask_helper(session_id, sys_p, user_p)
        if not raw:
            return
        payload, _rep, _nl = extract_json_object_with_repair(raw)
        if not isinstance(payload, dict):
            return

        inline = dict(job.get("inline_filled") or {})
        mem = "" if inline.get("memory") else json_actions.parse_memory(payload.get("memory"))
        chat_note = (
            "" if inline.get("chat_note") else json_actions._clean_note(payload.get("chat_note"))
        )
        open_topic = (
            "" if inline.get("open_topic") else json_actions._clean_note(payload.get("open_topic"))
        )
        heart_knot = (
            "" if inline.get("heart_knot") else json_actions._clean_note(payload.get("heart_knot"))
        )
        grudge = "" if inline.get("grudge") else json_actions._clean_note(payload.get("grudge"))
        forgive = False if inline.get("grudge") else json_actions._as_bool(payload.get("forgive"))
        own_topic = (
            "" if inline.get("own_topic") else json_actions._clean_note(payload.get("own_topic"))
        )
        own_topic_done = (
            False
            if inline.get("own_topic")
            else json_actions._as_bool(payload.get("own_topic_done"))
        )
        affinity_delta = (
            0.0
            if inline.get("affinity_delta")
            else json_actions._parse_affinity_delta(payload.get("affinity_delta"))
        )
        valence_refine = max(
            -0.3,
            min(0.3, json_actions._parse_valence_delta(payload.get("valence_refine"))),
        )

        uid = str(job.get("user_id") or "")
        uname = str(job.get("user_name") or "")
        snap_ver = int(job.get("snapshot_mood_version") or 0)
        now_ts = float(job.get("now_ts") or self._now())
        mood_applied = False
        mood_stale = False

        try:
            async with self.session_state(session_id) as state:
                if mem:
                    self.note_memory_hint(state, mem)
                if chat_note:
                    self.note_chat_note(state, chat_note, session_id)
                if open_topic:
                    cold_ctx = SimpleNamespace(
                        user_id=uid, user_name=uname, session_id=session_id
                    )
                    self.note_open_topic(state, cold_ctx, open_topic)
                if heart_knot:
                    self.note_heart_knot(state, heart_knot, about=uid)
                if forgive and uid:
                    self.resolve_grudge(state, user_id=uid)
                elif grudge and uid:
                    self.note_grudge(
                        state,
                        grudge,
                        user_id=uid,
                        user_name=uname,
                        session_id=session_id,
                    )
                if own_topic_done:
                    self.mark_own_topic_done(state, user_id=uid)
                if own_topic:
                    self.note_own_topic(
                        state,
                        own_topic,
                        user_id=uid,
                        user_name=uname,
                        session_id=session_id,
                    )
                if abs(affinity_delta) > 1e-9 and uid:
                    self.profiles.apply_reply_affinity(
                        session_id,
                        uid,
                        affinity_delta,
                        reason=(mem or "冷路径结算")[:60],
                        now=now_ts,
                    )
                if self._cold_mood_refine_enabled() and abs(valence_refine) > 1e-9:
                    cur_ver = int(getattr(state, "mood_version", 0) or 0)
                    if cur_ver == snap_ver:
                        self._apply_valence_delta(
                            state, valence_refine, intimate=bool(job.get("intimate"))
                        )
                        mood_applied = True
                    else:
                        mood_stale = True
                        self._log(
                            "debug",
                            f"[cold_accounting] 丢弃过期情绪精修 snapshot={snap_ver} current={cur_ver}",
                        )
                await self._log_event(
                    state,
                    "cold_accounting",
                    {
                        "user": uname or uid,
                        "memory": mem,
                        "open_topic": open_topic,
                        "heart_knot": heart_knot,
                        "grudge": grudge,
                        "forgive": forgive,
                        "own_topic": own_topic,
                        "affinity_delta": round(affinity_delta, 3),
                        "valence_refine": round(valence_refine, 3),
                        "mood_applied": mood_applied,
                        "mood_stale": mood_stale,
                    },
                    origin_session=session_id,
                )
        except Exception as exc:  # noqa: BLE001 - 冷路径失败不影响主流程
            self._log("debug", f"[cold_accounting] 异步记账失败：{exc}")

    async def evaluate_echo_fast_path(
        self, session_id: str, *, now: float | None = None
    ) -> dict[str, Any] | None:
        """接龙/复读快通道（v3.1.0）：识别文字与图片复读，带简短人设与当前状态调裁判模型决定跟/打断/潜水。"""

        if not self.is_enabled(session_id) or self.temp_ended(session_id):
            return None
        cfg = getattr(self.world, "echo_reply", None)
        if cfg is None or not bool(getattr(cfg, "enabled", True)):
            return None
        key_lock = f"{self.state_key(session_id)}|{session_id}"
        if key_lock in self._echo_inflight:
            return None
        self._echo_inflight.add(key_lock)
        try:
            cur_now = float(now if now is not None else self._now())
            window = max(10.0, float(getattr(cfg, "window_seconds", ECHO_WINDOW_SECONDS) or ECHO_WINDOW_SECONDS))
            min_text = max(2, int(getattr(cfg, "trigger_threshold", ECHO_MIN_COUNT) or ECHO_MIN_COUNT))
            min_senders = max(1, int(getattr(cfg, "min_senders", ECHO_MIN_SENDERS) or ECHO_MIN_SENDERS))
            img_enabled = bool(getattr(cfg, "image_echo_enabled", True))
            min_img = max(2, int(getattr(cfg, "image_echo_threshold", min_text) or min_text))

            async with self.session_state(session_id) as state:
                if self._is_asleep(state) or not self._passive_reply_allowed(state):
                    return None
                rows = [
                    item
                    for item in list(state.recent_chat or [])
                    if isinstance(item, dict)
                    and str(item.get("origin") or state.session_id) == str(session_id)
                ]
                if not rows:
                    return None
                tail_item = rows[-1]
                if tail_item.get("is_self") or tail_item.get("internal"):
                    return None
                tail_seq = int(tail_item.get("seq") or 0)
                if tail_seq > 0 and tail_seq <= int(getattr(state, "last_echo_handled_seq", 0) or 0):
                    return None

                tail_text = str(tail_item.get("text") or "")
                is_img = bool(img_enabled and _is_image_echo_row(tail_item, tail_text))
                tail_key = "" if is_img else _echo_key(tail_text)
                if not is_img and not tail_key:
                    return None

                tail_at = float(tail_item.get("at") or 0.0)
                run = [tail_item]
                for item in reversed(rows[:-1]):
                    if item.get("is_self") or item.get("internal"):
                        break
                    item_at = float(item.get("at") or 0.0)
                    if tail_at and item_at and abs(tail_at - item_at) > window:
                        break
                    row_text = str(item.get("text") or "")
                    if is_img:
                        if not _is_image_echo_row(item, row_text):
                            break
                    else:
                        if _is_image_echo_row(item, row_text) or _echo_key(row_text) != tail_key:
                            break
                    run.append(item)
                run.reverse()
                senders = {
                    str(item.get("user_id") or item.get("name") or "")
                    for item in run
                    if str(item.get("user_id") or item.get("name") or "")
                }
                threshold = min_img if is_img else min_text
                if len(run) < threshold or len(senders) < min_senders:
                    return None

                join_cd = max(0.0, float(getattr(cfg, "join_cooldown_seconds", 180.0) or 0.0))
                break_cd = max(0.0, float(getattr(cfg, "break_cooldown_seconds", 300.0) or 0.0))
                max_joins = max(0, int(getattr(cfg, "max_consecutive_joins", 2) or 0))
                consecutive = int(getattr(state, "echo_consecutive_joins", 0) or 0)
                join_allowed = (
                    (cur_now - float(getattr(state, "last_echo_at", 0.0) or 0.0) >= join_cd)
                    and (consecutive < max_joins)
                )
                break_allowed = (
                    cur_now - float(getattr(state, "last_echo_break_at", 0.0) or 0.0) >= break_cd
                )
                if not join_allowed and not break_allowed:
                    return None
                if tail_seq > 0:
                    state.last_echo_handled_seq = tail_seq

                names = list(
                    dict.fromkeys(
                        str(item.get("name") or item.get("user_id") or "").strip()
                        for item in run
                        if str(item.get("name") or item.get("user_id") or "").strip()
                    )
                )
                chain_kind = "image" if is_img else "text"
                tail_images = [
                    str(ref).strip()
                    for ref in (tail_item.get("images") or [])
                    if str(ref).strip()
                ]
                if is_img:
                    caps = [
                        str(v).strip()
                        for v in image_captions_of(tail_item).values()
                        if str(v).strip()
                    ]
                    chain_summary = f"连续发图/表情包（最后一张：{caps[0] if caps else '未知画面'}）"
                else:
                    chain_summary = f"「{tail_text.strip()[:40]}」"
                state_snapshot = WorldState.from_payload(state.to_payload(), state.session_id)

            if self.judge_llm is None and self.helper_llm is None:
                return None
            persona_text = await self._persona_text(session_id)
            pronoun = pronounce_for(getattr(self.world, "gender", "female"))
            sys_p, user_p = self.prompts.build_echo_judge_prompt(
                persona_brief=persona_text,
                state=state_snapshot,
                chain_kind=chain_kind,
                chain_summary=chain_summary,
                chain_count=len(run),
                senders=names,
                consecutive_joins=consecutive,
                join_allowed=join_allowed,
                break_allowed=break_allowed,
                pronoun=pronoun,
            )
            raw = await self._ask_judge(session_id, sys_p, user_p)
            if not raw:
                return None
            payload, _rep, _nl = extract_json_object_with_repair(raw)
            if not isinstance(payload, dict):
                return None
            mode = str(payload.get("mode") or "lurk").strip().lower()
            if mode == "join" and not join_allowed:
                mode = "lurk"
            if mode == "break" and not break_allowed:
                mode = "lurk"
            if mode not in ("join", "break"):
                return None

            reply_text = " ".join(str(payload.get("text") or "").split())[:60]
            reply_images: list[str] = []
            if mode == "join":
                if chain_kind == "image" and tail_images:
                    reply_images = list(tail_images[-1:])
                elif chain_kind == "text" and not reply_text:
                    reply_text = tail_text.strip()[:60]
            if not reply_text and not reply_images:
                return None

            async with self.session_state(session_id) as state:
                if self._is_asleep(state):
                    return None
                if mode == "join":
                    state.last_echo_at = cur_now
                    state.echo_consecutive_joins = int(getattr(state, "echo_consecutive_joins", 0) or 0) + 1
                else:
                    state.last_echo_break_at = cur_now
                    state.echo_consecutive_joins = 0
                chat_line = reply_text or "（跟着发了一张图）"
                recorded = state.note_chat(
                    user_id="__self__",
                    name=state.bot_current_nickname or state.bot_base_nickname or "你",
                    text=chat_line,
                    now=cur_now,
                    keep=self.chat_history_limit(),
                    is_self=True,
                    images=reply_images or None,
                    origin=session_id,
                )
                state.note_reply(chat_line, session_id=session_id)
                self._tag_chat_origin(state, session_id, recorded)
                self._count_passive_reply(state)
                await self._log_event(
                    state,
                    "echo_reply",
                    {
                        "mode": mode,
                        "kind": chain_kind,
                        "count": len(run),
                        "text": reply_text,
                        "images": len(reply_images),
                    },
                    place=session_id,
                    origin_session=session_id,
                )
            return {
                "mode": mode,
                "kind": chain_kind,
                "count": len(run),
                "text": reply_text,
                "images": reply_images,
            }
        finally:
            self._echo_inflight.discard(key_lock)

    async def offer_image_reaction(
        self,
        session_id: str,
        *,
        images: Iterable[str],
        captions: Iterable[str] = (),
        score: int | None = None,
        event_id: str = "",
        sender: str = "",
        now: float = 0.0,
    ) -> dict[str, Any]:
        """插件侧看完图后，把"这张图有点意思"交给她这一拍去决定说不说。

        只**登记意愿**：不调模型、不发消息。同一张图只记一份（``event_id`` 相同就覆盖）。

        ``score`` 不给（``None``）就等 :meth:`_maybe_react_to_images` 用判断模型评一次；
        给了就沿用调用方的判断（0~3）。
        """

        media = self.world.media
        if not media.reaction_enabled:
            return {"ok": False, "reason": "看图接话关着"}
        pictures = [str(url or "").strip() for url in images if str(url or "").strip()]
        if not pictures:
            return {"ok": False, "reason": "没有图片"}
        limit = max(1, int(media.reaction_max_images))
        stamp = float(now or self._now())
        async with self.session_state(session_id) as state:
            gap = max(0.0, float(media.reaction_cooldown_minutes) * 60.0)
            last = float(state.image_spoke_at or 0.0)
            if gap and last and stamp - last < gap:
                return {"ok": False, "reason": "同群间隔还没到"}
            if not self._within_hourly_limit(state):
                return {"ok": False, "reason": "这一小时主动说话够多了"}
            state.image_reaction = {
                "event_id": str(event_id or ""),
                "session_id": session_id,
                "images": pictures[:limit],
                "captions": [str(item or "") for item in captions][:limit],
                "score": None if score is None else max(0, min(3, int(score))),
                "sender": str(sender or ""),
                "at": stamp,
            }
            await self._log_event(
                state,
                "image_seen",
                {"images": len(pictures), "sender": str(sender or "")},
            )
        return {"ok": True}

    async def _maybe_react_to_images(self, state: WorldState, outcome: TickOutcome) -> None:
        """这一拍要不要因为一张图主动接一句（只看登记过的那一张）。"""

        picture = dict(state.image_reaction or {})
        if not picture:
            return
        media = self.world.media
        if not media.reaction_enabled:
            state.image_reaction = {}
            return
        stamp = self._now()
        received = float(picture.get("at") or 0.0)
        window = max(1.0, float(media.reaction_window_minutes) * 60.0)
        if received and stamp - received > window:
            # 窗口刚过、她这会儿正好空下来：再给**一次**机会。过期判断在忙判据之前，
            # 宽限期内每拍都会进来，所以放行标记必须落进状态里（``late_pass``）——
            # 下一拍就算她还空着也直接丢，免得每拍都去调判断模型。
            if (
                not bool(picture.get("late_pass"))
                and stamp - received <= window + IMAGE_REACTION_LATE_GRACE_SECONDS
                and not self._is_asleep(state)
                and not (state.current_action or state.current_plan)
            ):
                picture["late_pass"] = True
                state.image_reaction = dict(picture)
            else:
                # 图已经过去太久：这会儿再冒一句"刚才那图"就很怪
                state.image_reaction = {}
                await self._log_event(
                    state,
                    "image_reaction_skip",
                    {"action": "image_reaction", "note": "看了张图，没插话"},
                    outcome=outcome,
                )
                return
        # 手头有事 / 睡着 / 被冷落冷却：留着，等下一拍（窗口过了就自己丢）
        # 2026-11-03（用户）：**刚聊过不算**——看见张图顺口接一句本来就是聊天的一部分，
        # 拦它反而奇怪。所以这里不再看 ``proactive_blocked`` / ``conversation_active``。
        if self._is_asleep(state):
            return
        if state.current_action or state.current_plan:
            return
        if state.cooldown_until and state.world_time < int(state.cooldown_until):
            return
        if not self._within_hourly_limit(state):
            state.image_reaction = {}
            await self._log_event(
                state,
                "image_reaction_skip",
                {"action": "image_reaction", "note": "这一小时主动说话够多了，这张图不说了"},
                outcome=outcome,
            )
            return
        home = str(picture.get("session_id") or state.session_id or "")
        if not home or not self.is_enabled(home):
            state.image_reaction = {}
            return
        threshold = max(0, int(media.reaction_interest))
        score = picture.get("score")
        if threshold and score is None:
            # 有趣分没给：让判断模型评一次（每张图最多一次，评价就记回状态里）
            judged = await self._image_interest_score(home, picture)
            if judged is not None:
                picture["score"] = judged
                state.image_reaction = dict(state.image_reaction or {}, score=judged)
            score = judged
        if threshold:
            if score is None:
                state.image_reaction = {}
                await self._log_event(
                    state,
                    "image_reaction_skip",
                    {"action": "image_reaction", "note": "看不出这图有没有意思，先不冒泡"},
                    outcome=outcome,
                )
                return
            if int(score) < threshold:
                state.image_reaction = {}
                await self._log_event(
                    state,
                    "image_reaction_skip",
                    {
                        "action": "image_reaction",
                        "note": f"这图不太有意思（{int(score)}/3，够 {threshold} 才说）",
                    },
                    outcome=outcome,
                )
                return
        node = self.node(state.node_id)
        messages = await self._generate_text_actions(
            state,
            node,
            self._image_reaction_instruction(picture),
            session_id=home,
            autonomy=True,
            only_here=True,
        )
        if not messages:
            state.image_reaction = {}
            await self._log_event(
                state,
                "image_reaction_skip",
                {"action": "image_reaction", "note": "她看了图，觉得没什么可说的，没吭声"},
                outcome=outcome,
            )
            return
        for text in messages:
            outcome.add_speech(text, home)
        state.image_spoke_at = stamp
        state.image_reaction = {}
        self._count_autonomous(state)
        state.add_event("image", {"score": int(score or 0)})
        await self._log_event(
            state,
            "image_reaction",
            {"score": int(score or 0), "messages": list(messages)},
            outcome=outcome,
            target=home,
        )

    async def _image_interest_score(
        self, session_id: str, picture: Mapping[str, Any]
    ) -> int | None:
        """这张图值不值得接一句（0~3）。判断不出来就返回 ``None``。

        走判断模型通道（``_ask_judge``，没配判断模型就跟随打杂模型），与别的轻判断
        同一个口径；**只回一个数字**，别让它在这一步开始聊天。
        """

        captions = [
            str(item or "").strip() for item in (picture.get("captions") or [])
        ]
        captions = [line for line in captions if line]
        if not captions:
            return None
        system_prompt = (
            "你是一个打分器：判断一张群聊图片值不值得有人接一句话。"
            "你看不到图本身、只看得到画面的文字描述，所以不要因为「可爱」「好看」加分。"
            "只回一个 0~3 的整数，不要解释、不要标点、不要别的字。"
        )
        prompt = "\n".join(
            [
                "群里有人发了张图，画面是：",
                *[f"- {line}" for line in captions[:4]],
                "",
                "打分标准（先在心里找「一开口能说什么」，再给分）：",
                "0 = 没什么可聊的：截图、文件、看不清、纯文字图、纯风景照；",
                "1 = 一眼就过去：普通自拍、普通立绘、没有可聊的点；",
                "2 = 有可以接一句的抓手：某个人或东西的状态很明显（猫压着键盘、饭糊了）；",
                "3 = 有一个「一开口就能笑、能吐槽」的抓手：图上有字有梗、动作或表情夸张、"
                "有明显反差（贵东西配便宜货、认真的表情配搞笑的事）。",
                "额外规则：",
                "- 看不出来的地方按 1 分算，不要替它想象。",
                "- 人物立绘、插画、自拍、明星图，最多 2 分，除非图上有字或有梗。",
                "- 拿不准的时候给低的那一档。",
                "",
                "只回数字。",
            ]
        )
        text = await self._ask_judge(session_id, system_prompt, prompt)
        match = re.search(r"[0-3]", str(text or ""))
        if not match:
            return None
        return int(match.group(0))

    def _image_reaction_instruction(self, picture: Mapping[str, Any]) -> str:
        """看图接话那一句的指令：这一句必须落在"这张图"上。

        用户 m20487：自主开口那套提示词没问题，但要对图片更聚焦——图里有内容就聊图，
        图里没什么可说的就不吭声。所以这里做三件事：①把画面单独列成一块，明确
        "这一句就说这个"；②点名禁止转到别的话题、也禁止把别处（私聊/别的群）刚聊的
        事搬过来；③带上是谁发的，让她那句有"对着这张图/这个人"的落点。
        """

        sender = str(picture.get("sender") or "").strip()
        captions = [str(item or "").strip() for item in (picture.get("captions") or [])]
        captions = [line for line in captions if line]
        lines = ["群里有人刚发了一张图，你瞄了一眼。"]
        lines.append("画面里的东西（你这一句就说这里面的东西）：")
        if captions:
            for line in captions[:4]:
                lines.append(f"- {line}")
        else:
            lines.append("- （没看清：只说画面里一眼能看见的东西，别替它编细节）")
        if sender:
            lines.append(f"（这张图是 {sender} 发的）")
        lines.extend(
            [
                "",
                "先在心里点出最想说的那一点——画面里的人、写的字、小物件、表情、哪里好笑——"
                "然后就着这一点随口接一句：5~20 个字，可以只有半句、可以只吐槽一句；"
                "不用解释你在说什么，也别硬凑。",
                "别转去别的话题：不要把别处（私聊、别的群）刚聊的事搬到这里说，"
                "也不要借着这张图开始打听别的事。",
                "图里没什么可说的、或者已经过时了，就返回空的动作列表，这一轮别出声。",
            ]
        )
        return "\n".join(lines)
