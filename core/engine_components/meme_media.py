"""Engine subsystem: meme_media."""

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
from .. import agent_tasks as agent_ledger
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
from ..typo import apply_typo_to_messages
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


class MemeMediaSubsystem(EngineComponent):
    """Domain subsystem for meme_media."""

    def media_settings(self) -> dict[str, Any]:
        """当前生效的媒体资产预算（``world.media``；缺字段、坏值一律退回默认）。"""

        media = getattr(self.world, "media", None)

        def _number(name: str, default: float, floor: float = 0.0) -> float:
            try:
                value = float(getattr(media, name, default))
            except (TypeError, ValueError):
                value = default
            return max(floor, value)

        return {
            "enabled": bool(getattr(media, "enabled", True)),
            "max_file_bytes": int(_number("max_file_mb", 10.0) * 1024 * 1024),
            "max_total_bytes": int(_number("max_total_mb", 512.0) * 1024 * 1024),
            "retention_seconds": _number("retention_days", 14.0) * 86400.0,
            "max_entries": int(_number("keep_entries", 5000.0, 1.0)),
            "download_concurrency": int(_number("download_concurrency", 2.0, 1.0)),
            "fetch_timeout": _number("fetch_timeout_seconds", 20.0, 1.0),
            "max_per_round": int(_number("max_per_round", 4.0, 0.0)),
        }

    def media_store(self) -> MediaStore:
        """本地资产库（懒建）。

        配置改了（容量/保留期/条数）就换一个实例重建索引——预算必须跟着配置走，
        不然改完设置要重启才生效。数据目录取 ``ConfigStore.data_dir``。
        """

        settings = self.media_settings()
        signature = tuple(sorted(settings.items()))
        if self._media_store is None or self._media_signature != signature:
            root = Path(str(getattr(self.store, "data_dir", "") or "."))
            self._media_store = MediaStore(
                root,
                max_file_bytes=settings["max_file_bytes"],
                max_total_bytes=settings["max_total_bytes"],
                retention_seconds=settings["retention_seconds"],
                max_entries=settings["max_entries"],
                clock=self._now,
            )
            self._media_signature = signature
        return self._media_store

    def meme_store(self) -> MemeStore:
        """表情包收藏层（M2，懒建；世界配置换了就换一份快照）。

        与 ``main.VirtualWorldPlugin._meme_store`` 同一口径：交出去的是**同步库**
        ``self.db.raw``（``MemeStore`` 的接口是同步的），调用方在事件循环里要自己
        用 ``asyncio.to_thread`` 挪出去。配置读取全部走 ``MemeStore.settings``
        （唯一读取点 ``meme_settings()``），关掉时行为与"系统不存在"一致。
        """

        store = self._meme_store
        if store is None or self._meme_store_world is not self.world:
            store = MemeStore(
                self.db.raw,
                world=self.world,
                media_store=self.media_store(),
                # 时间也走引擎这一个口：过期认领（CLAIM_STALE_SECONDS）与配额窗口
                # 都要和世界时钟同一个口径，测试注入假时钟时才验得准（M3）。
                clock=self._now,
            )
            self._meme_store = store
            self._meme_store_world = self.world
        return store

    def meme_collect_store(self) -> MemeCollectStore:
        """攒图评审的候选池（懒建；世界配置换了就换一份快照）。

        与 ``meme_store()`` 同一个口径：交出去的是同步库 ``self.db.raw``，调用方在
        事件循环里要用 ``asyncio.to_thread`` 挪出去。拼图缓存目录跟 ``meme_scale``
        的候选拼图共用（``<data_dir>/meme_candidates``），换世界就重建。
        """

        store = self._meme_collect
        if store is None or self._meme_collect_world is not self.world:
            data_dir = ""
            try:
                data_dir = str(getattr(self.store, "data_dir", "") or "")
            except Exception:  # pragma: no cover - 存储层没建好
                data_dir = ""
            store = MemeCollectStore(
                self.db.raw,
                world=self.world,
                clock=self._now,
                cache_dir=(
                    meme_scale.candidate_cache_dir(data_dir) if data_dir else None
                ),
            )
            self._meme_collect = store
            self._meme_collect_world = self.world
        return store

    def meme_collect_settings(self) -> Any:
        """``world.meme_collect`` 的只读快照；坏配置按默认值走，**不抛**。"""

        store = self._meme_collect
        if store is not None and self._meme_collect_world is self.world:
            try:
                return store.settings
            except Exception:  # pragma: no cover - 坏配置
                pass
        try:
            return collect_settings(self.world)
        except Exception:  # pragma: no cover - 坏配置
            return collect_settings(None)

    async def note_meme_collect_seen(
        self,
        session_id: str,
        rows: Sequence[Mapping[str, Any]],
        *,
        rng: Any = None,
    ) -> int:
        """把这一轮她看到过的图按概率放进候选池（fail-soft，绝不阻塞回复）。

        ``rows`` 每项 ``{"media_id", "caption", "source"}``；已收藏的由存储层挡掉。
        任何异常只记 WARN，返回 0——入池失败不该让一条回复发不出去。
        """

        settings = self.meme_collect_settings()
        if not getattr(settings, "active", False):
            return 0
        cleaned: list[dict[str, Any]] = []
        for row in rows or ():
            if not isinstance(row, Mapping):
                continue
            media_id = str(row.get("media_id") or "").strip()
            if not media_id:
                continue
            cleaned.append(
                {
                    "media_id": media_id,
                    "caption": str(row.get("caption") or ""),
                    "source": str(row.get("source") or ""),
                }
            )
        if not cleaned:
            return 0
        try:
            return await asyncio.to_thread(
                self.meme_collect_store().note_seen,
                cleaned,
                session_id=session_id,
                rng=rng,
                now=self._now(),
            )
        except Exception as exc:
            self._log("warning", f"候选池入池失败（不影响回复）：{exc}")
            return 0

    @staticmethod
    def _meme_collect_batch_items(reply: str) -> list[dict[str, Any]]:
        """从评审回话里取 ``collect_meme_batch`` 的 items；解析失败按「都不收」。"""

        try:
            parsed = parse_action_payload(
                str(reply or ""),
                available_actions={COLLECT_BATCH_ACTION_ID},
                max_actions=1,
                max_messages=1,
            )
        except Exception:  # pragma: no cover - 解析器自身兜底
            return []
        for action in getattr(parsed, "actions", None) or ():
            if getattr(action, "type", "") != COLLECT_BATCH_ACTION_ID:
                continue
            params = getattr(action, "params", None)
            raw = params.get("items") if isinstance(params, Mapping) else None
            if isinstance(raw, list):
                return [dict(item) for item in raw if isinstance(item, Mapping)]
            return []
        return []

    def _collect_candidate_media(
        self, session_id: str, media_id: str, fields: Mapping[str, Any]
    ) -> dict[str, Any]:
        """批量路径的收图回调：与即时 ``collect_meme`` 写同一张表、靠唯一索引去重。"""

        stamp = float(self._now())
        return self.meme_store().collect_image(
            media_id=media_id,
            scope_id="*",
            name=str(fields.get("name") or ""),
            meaning=str(fields.get("meaning") or ""),
            use_when=str(fields.get("use_when") or ""),
            avoid_when=str(fields.get("avoid_when") or ""),
            personal_note="",
            source={
                "session_id": session_id,
                "message_id": "",
                "sender_id": "",
                "origin": str(fields.get("source") or SOURCE_CHAT),
                "origin_kind": "",
                "occurred_at": stamp,
            },
            asset=asset_facts(self.media_store(), media_id),
            now=stamp,
        )

    async def _meme_collect_captions(self, session_id: str) -> dict[str, str]:
        """``media_id -> 画面描述``：评审前给入池时还没转述出来的候选补描述。

        入池发生在 ``on_any_message``（消息刚到，转述还是后台异步），那时只能存空
        描述；评审可能隔十几小时，聊天留档里早就有转述了。只读 ``captions`` 字段，
        取不到就返回空表——评审照常跑，只是清单里那行写"没看清"。

        **只读状态**：``chat_images_for_reply`` 会 ``session_state`` 写回，在 tick 里
        用会把刚生成的计划挤掉（实测 ``test_engine`` 主动找人 2 次变 1 次），所以这里
        自己 ``load_state(cold_start=False)`` + ``pick_chat_images``。
        """

        try:
            state = await self.load_state(session_id, cold_start=False)
            items = self.pick_chat_images(state, session_id, 60)
        except Exception:  # pragma: no cover - 留档读不到不影响评审
            return {}
        captions: dict[str, str] = {}
        for item in items or ():
            if not isinstance(item, Mapping):
                continue
            media_id = str(item.get("media_id") or "").strip()
            if not media_id or media_id in captions:
                continue
            values = item.get("captions")
            if not isinstance(values, Mapping):
                continue
            for value in values.values():
                text = str(value or "").strip()
                if text:
                    captions[media_id] = text
                    break
        return captions

    async def review_meme_candidates(
        self, session_id: str, *, now: float | None = None
    ) -> dict[str, Any] | None:
        """空闲时的一次攒图评审（静默：不投递消息、不占回复链路）。

        流程：``prepare`` 判断该不该评 → 拼图（失败降级成纯文字清单）→ 一次轻量
        ``_ask_llm`` → 把选中的收进库、其余置 ``passed``。任何异常都只 WARN 并退回
        编号，本轮回复不受影响。返回 ``None`` 表示"这次不需要评审"。
        """

        settings = self.meme_collect_settings()
        if not getattr(settings, "active", False):
            return None
        stamp = float(now if now is not None else self._now())
        store = self.meme_collect_store()
        # 只有真的攒够一批时才去留档里捡画面描述（省一次读）；捡不到就空着评审
        captions: dict[str, str] | None = None
        pending = await asyncio.to_thread(store.pending_count, session_id)
        if pending >= max(1, int(getattr(settings, "min_batch", 1) or 1)):
            captions = await self._meme_collect_captions(session_id)
        try:
            plan = await asyncio.to_thread(
                store.prepare, session_id, now=stamp, captions=captions
            )
        except Exception as exc:
            self._log("warning", f"候选池规划失败（跳过）：{exc}")
            return None
        # 不管这一拍有没有评成，都记一次尝试：tick 每拍都会走到这里，不节流的话
        # 过期清理（``prepare`` 里的 ``expire``）等于每拍写一次库。
        self._meme_collect_attempts[session_id] = stamp
        batch = [dict(item) for item in (plan.get("batch") or ()) if isinstance(item, Mapping)]
        if not plan.get("due") or not batch:
            return None
        try:
            sheets = await render_sheets(
                batch,
                media_file=self.media_file_source,
                cache_dir=store.cache_dir(),
            )
            inventory = await asyncio.to_thread(store.inventory, now=stamp)
            block = store.candidate_block(batch, inventory=inventory, now=stamp)
            persona = ""
            try:
                persona = str(self._persona_text(session_id) or "")
            except Exception:  # pragma: no cover - 人设读不到
                persona = ""
            system_prompt, prompt = self.prompts.build_meme_collect_review_prompt(
                candidate_block=block,
                persona_text=persona,
                image_count=len(batch),
                max_items=len(batch),
            )
            reply = await self._ask_llm(
                session_id,
                system_prompt,
                prompt,
                image_urls=sheets or None,
                call_kind="vw_meme_collect",
                stage="collect",
                source="constructed",
            )
            items = self._meme_collect_batch_items(reply or "")
            applied = await asyncio.to_thread(
                store.apply_selection,
                batch,
                items,
                collect=lambda media_id, fields: self._collect_candidate_media(
                    session_id, media_id, fields
                ),
                now=stamp,
            )
            self._log(
                "info",
                f"攒图评审：评 {len(batch)} 张、收 {len(applied.get('collected') or ())} 张"
                f" session={session_id}",
            )
            return {
                "ok": True,
                "session_id": session_id,
                "reviewed": len(batch),
                "sheets": len(sheets),
                "applied": applied,
                "block": block,
            }
        except Exception as exc:
            self._log("warning", f"候选评审失败（这一批跳过）：{exc}")
            try:
                await asyncio.to_thread(store.release, batch)
            except Exception:  # pragma: no cover - 退回编号失败也不该炸
                pass
            return None

    def _meme_collect_idle(self, state: Any) -> bool:
        """她这会儿是不是真的闲着：没在途动作、也没有还没回的对话。"""

        session_id = str(getattr(state, "session_id", "") or "")
        if not session_id:
            return False
        try:
            if self.action_busy(session_id):
                return False
        except Exception:  # pragma: no cover - 引擎没这个状态
            return False
        replied_until = float(getattr(state, "chat_replied_until", 0.0) or 0.0)
        replied_seq = int(getattr(state, "chat_replied_seq", 0) or 0)
        for item in reversed(list(getattr(state, "recent_chat", None) or ())[-16:]):
            if not isinstance(item, Mapping):
                continue
            if item.get("is_self") or item.get("internal"):
                continue
            return not chat_item_is_fresh(
                item, replied_until=replied_until, replied_seq=replied_seq
            )
        return True

    async def _tick_meme_collect_reviews(self) -> None:
        """tick 里的评审调度：逐个会话、只挑空闲的，10 分钟内不重复尝试同一会话。

        **只读状态**（``load_state``，不拿写锁、不保存）：tick 里给别的流程让路 ——
        用 ``session_state`` 写回会把刚生成的计划挤掉（实测 ``test_engine`` 的
        主动找人 2 次变 1 次）。
        """

        settings = self.meme_collect_settings()
        if not getattr(settings, "active", False):
            return
        stamp = float(self._now())
        for session_id in self.tick_session_ids():
            try:
                last = float(self._meme_collect_attempts.get(session_id, 0.0) or 0.0)
                if last > 0 and stamp - last < 600.0:
                    continue
                state = await self.load_state(self.state_key(session_id))
                if not self._meme_collect_idle(state):
                    continue
                await self.review_meme_candidates(session_id, now=stamp)
            except Exception as exc:  # pragma: no cover - 调度兜底
                self._log("warning", f"攒图评审调度失败 session={session_id}: {exc}")

    def _meme_claim_rows(self, ctx: MessageContext) -> list[dict[str, Any]]:
        """这一轮真的进了请求、并且认领成功的那些图（展示记账的收尾对象）。"""

        rows: list[dict[str, Any]] = []
        for item in list(getattr(ctx, "meme_images", None) or ()):
            if not isinstance(item, Mapping):
                continue
            if not item.get("claim_ok"):
                continue
            occurrence = str(item.get("occurrence_id") or "")
            if not occurrence:
                continue
            rows.append(
                {
                    "ok": True,
                    "occurrence_id": occurrence,
                    "phase_id": str(item.get("phase_id") or PHASE_REPLY),
                    "media_id": str(item.get("media_id") or ""),
                    "url": str(item.get("url") or ""),
                }
            )
        return rows

    def finish_meme_exposures(self, ctx: MessageContext, *, delivered: bool) -> int:
        """展示记账收尾：请求成功才算 ``delivered``，失败/超时记 ``failed``（方案 §3.3）。

        ``failed`` **不算展示**、下一轮同一 occurrence 还能重试；只有 ``delivered``
        把这一次出现封死。记账是旁路：出错只记日志，绝不拖垮回复本身。
        """

        rows = self._meme_claim_rows(ctx)
        if not rows:
            return 0
        try:
            return int(
                self.meme_store().finish_exposures(
                    rows,
                    state=(
                        MEME_EXPOSURE_DELIVERED if delivered else MEME_EXPOSURE_FAILED
                    ),
                    now=self._now(),
                )
            )
        except Exception as exc:  # pragma: no cover - 记账失败不该影响回复
            self._log("debug", f"展示记账收尾失败：{exc}")
            return 0

    def _media_semaphore(self, concurrency: int) -> asyncio.Semaphore:
        """按配置的并发数取一个信号量（同一进程内复用）。"""

        size = max(1, int(concurrency))
        holder = self._media_semaphores.get(size)
        if holder is None:
            holder = asyncio.Semaphore(size)
            self._media_semaphores[size] = holder
        return holder

    async def cache_media(
        self, source: str, *, pin_ref: str = "", session_id: str = ""
    ) -> str:
        """把一个图片地址收进本地资产库，返回 ``media_id``；失败返回空串。

        失败**不影响调用方**：原来的地址照旧能用（这一轮照样看得见图），
        只是下次还得再取一遍。所以这里所有异常都吞掉、只写一条 debug 日志。
        ``pin_ref`` 非空时把这份资产钉住（这一轮还要用它出图/回看，别被清理清掉）。

        E1 第 ④ 件起：这个方法只是 ``cache_media_ex`` 的薄壳，**签名与返回语义
        一个字没变**（老调用方逐字节等同），想读真实成败的调用方走 ``cache_media_ex``。

        B1 收尾补一个可选 ``session_id``（默认空 ⇒ 老调用方逐字节不变）：非空时
        **失败**会在事件账里落一条 ``media_cache``。为什么必须带上：缺会话的失败行
        归不了档，事后答不出"这张图是哪个会话没缓存上"；而且事件账是按会话裁剪的
        （``Database.prune_session_events`` 要 ``session_id``），没有会话的行既不参与
        会话级裁剪、也永远没人清理。
        """

        return (
            await self.cache_media_ex(source, pin_ref=pin_ref, session_id=session_id)
        ).media_id

    async def cache_media_ex(
        self, source: str, *, pin_ref: str = "", session_id: str = ""
    ) -> MediaCacheOutcome:
        """``cache_media`` 的"说真话"版本：返回 ``MediaCacheOutcome``，能读出真实成败。

        操作顺序、异常边界与 ``cache_media`` 完全一致（``media_settings()`` 与
        ``_read_media_bytes`` 仍在 try 之外，异常照样往外抛），只是每一条失败路径
        都带上一个稳定的 ``reason`` 码。

        ``session_id`` 非空时，**失败**会额外在事件账里落一条 ``media_cache``
        （``event_log``）：经历账需要"生成了文件但没确认写入成功"这条证据。
        成功路径**不落库**——每轮每张图都写一条会把事件表刷爆，而成功与否
        调用方本来就能从返回值看出来。默认空串 ⇒ 老调用方一行都不会多写。
        """

        settings = self.media_settings()
        raw = str(source or "").strip()
        if not raw:
            return await self._note_media_cache_outcome(
                MediaCacheOutcome(
                    source=raw,
                    reason="empty_source",
                    detail="这个图片地址是空的，没什么好收的",
                ),
                session_id=session_id,
            )
        if not settings["enabled"]:
            return await self._note_media_cache_outcome(
                MediaCacheOutcome(
                    source=raw,
                    reason="disabled",
                    detail="本地资产库没开，这张图留在原地",
                ),
                session_id=session_id,
            )
        # 同一个地址收过就不必再下一遍（表情包来回转、群里刷屏都是同一串地址）。
        # 2026-10-20 加：这条捷径在 `media.max_per_round` 之外，命中不算额度。
        # 查不到/清单坏了都当"没命中"——收图这条路上任何异常都不该往外抛。
        try:
            hit = self.media_store().by_source(raw)
        except Exception as exc:  # noqa: BLE001
            self._log("debug", f"查已收过的图失败（{raw[:60]}）：{exc}")
            hit = None
        if hit is not None:
            if pin_ref:
                self.media_store().pin(hit.media_id, pin_ref)
            return MediaCacheOutcome(
                source=raw,
                media_id=hit.media_id,
                ok=True,
                reason="cached",
                detail="",
            )
        data = await self._read_media_bytes(raw, settings)
        if not data:
            return await self._note_media_cache_outcome(
                MediaCacheOutcome(
                    source=raw,
                    reason="download_failed",
                    detail="图没取回来（地址失效或取图失败），没收进资产库",
                ),
                session_id=session_id,
            )
        try:
            asset = self.media_store().put(data, source=raw)
            if pin_ref:
                self.media_store().pin(asset.media_id, pin_ref)
        except MediaError as exc:
            self._log("debug", f"媒体资产没入库（{raw[:60]}）：{exc}")
            return await self._note_media_cache_outcome(
                MediaCacheOutcome(
                    source=raw,
                    reason="store_failed",
                    detail=f"资产库没收下这张图：{exc}",
                ),
                session_id=session_id,
            )
        except Exception as exc:  # 磁盘满、权限、清单损坏都不会中断这一轮
            self._log("debug", f"媒体资产入库出错（{raw[:60]}）：{exc}")
            return await self._note_media_cache_outcome(
                MediaCacheOutcome(
                    source=raw,
                    reason="store_failed",
                    detail=f"资产库入库出错：{exc}",
                ),
                session_id=session_id,
            )
        return MediaCacheOutcome(
            source=raw, media_id=asset.media_id, ok=True, reason="ok", detail=""
        )

    def recent_media_cache_failures(self, limit: int = 10) -> list[dict[str, Any]]:
        """最近几次没收进资产库的图（新的在后）——只读通道，失败不是没发生过。

        ``cache_media`` 的返回空串把"失败"和"没这张图"抹平了，这里留一份有界的
        流水（只留失败；成功的调用量太大，留它没意义）。**只在内存里**，
        重启即清，不进数据库、不进 KV。
        """

        size = max(0, int(limit or 0))
        items = list(getattr(self, "_media_cache_failures", []) or [])
        if size <= 0:
            return []
        return items[-size:]

    async def _note_media_cache_outcome(
        self, outcome: MediaCacheOutcome, *, session_id: str = ""
    ) -> MediaCacheOutcome:
        """一次收图的结果落地：失败的进内存流水；有会话时再进事件账。

        成功原样返回、什么都不记（理由见 ``cache_media_ex``）。这里**绝不抛异常**：
        收图失败本来就不该影响调用方，记这一笔更不该。
        """

        if outcome.ok:
            return outcome
        try:
            entry = dict(outcome.to_dict())
            entry["at"] = self._ledger_ms()
            bucket = getattr(self, "_media_cache_failures", None)
            if bucket is None:
                bucket = []
                self._media_cache_failures = bucket
            bucket.append(entry)
            overflow = len(bucket) - MEDIA_CACHE_FAILURE_KEEP
            if overflow > 0:
                del bucket[:overflow]
        except Exception as exc:
            try:
                self._log("debug", f"记收图失败流水出错：{exc}")
            except Exception:
                pass
        if str(session_id or ""):
            try:
                await self.db.call(
                    "add_event",
                    session_id=str(session_id),
                    persona_id="",
                    world_time=0,
                    event_type="media_cache",
                    detail={
                        "ok": False,
                        "reason": outcome.reason,
                        "detail": outcome.detail,
                        "source": _clip_text(outcome.source, 200),
                        "pin_ref": "",
                    },
                )
            except Exception as exc:
                try:
                    self._log("debug", f"收图失败没记进事件账：{exc}")
                except Exception:
                    pass
        return outcome

    async def cache_media_list(
        self, sources: Iterable[str], *, pin_ref: str = "", session_id: str = ""
    ) -> list[str]:
        """这一轮的图批量入库：按输入顺序返回 id，没收进来的那一格是空串。

        受 ``media.max_per_round`` 限制：别人一次刷二十张图不该把这一轮拖住，
        超出的那些只留地址。每张自己带超时，一张卡住不影响其它张。

        E1 第 ④ 件起多个可选参数 ``session_id``（默认空 ⇒ 老调用方逐字节不变）：
        非空时被限流挡下、超时的那些也会各自在事件账里落一条 ``media_cache``。
        """

        items = [str(item or "").strip() for item in (sources or [])]
        if not items:
            return []
        settings = self.media_settings()
        if not settings["enabled"]:
            return ["" for _ in items]
        limit = int(settings["max_per_round"])
        if limit <= 0:
            return ["" for _ in items]
        semaphore = self._media_semaphore(int(settings["download_concurrency"]))
        timeout = float(settings["fetch_timeout"]) * 2.0

        async def one(index: int) -> str:
            if index >= limit:
                # 超额的图里，如果**已经收过**（同一串地址）就直接复用：
                # 老图、缓存命中都不该占这一轮的额度。2026-10-20 加。
                try:
                    hit = self.media_store().by_source(items[index])
                except Exception:  # noqa: BLE001
                    hit = None
                if hit is not None:
                    return hit.media_id
                await self._note_media_cache_outcome(
                    MediaCacheOutcome(
                        source=items[index],
                        reason="over_round_limit",
                        detail=f"这一轮最多收 {limit} 张，这张超了只留地址",
                    ),
                    session_id=session_id,
                )
                return ""
            async with semaphore:
                try:
                    outcome = await asyncio.wait_for(
                        self.cache_media_ex(
                            items[index], pin_ref=pin_ref, session_id=session_id
                        ),
                        timeout=timeout,
                    )
                except Exception as exc:
                    await self._note_media_cache_outcome(
                        MediaCacheOutcome(
                            source=items[index],
                            reason="timed_out",
                            detail=f"这张图取超时了（{timeout:.0f} 秒）没等它：{exc}",
                        ),
                        session_id=session_id,
                    )
                    return ""
                return str(getattr(outcome, "media_id", "") or "")

        results = await asyncio.gather(
            *(one(index) for index in range(len(items))), return_exceptions=True
        )
        return [item if isinstance(item, str) else "" for item in results]

    async def cache_own_media(
        self, sources: Iterable[str], *, pin_ref: str = "", session_id: str = ""
    ) -> list[str]:
        """她**发出去**的图也留一份（阶段 B1 的"发图处登记"）。

        只处理本地文件 / base64：发图这一步不该为了留档再去网上抓一次
        （工具和指令给回来的图本来就已经落在本地或就在正文里）。返回与输入对齐，
        没留的那格是空串。``pin_ref`` 非空时把这些资产钉住——**还没送出去的图
        不能被清理清掉**（阶段 B4），这一轮结束时用 ``release_media_ref`` 一起放掉。

        ``session_id`` 是 E1 第 ④ 件加的可选参数（默认空 ⇒ 老调用方逐字节不变），
        往下传给 ``cache_media_list``，好让没收进来的图在事件账里有据可查。
        """

        items = [str(item or "").strip() for item in (sources or [])]
        if not items:
            return []
        local = [
            item
            for item in items
            if item and not item.lower().startswith(("http://", "https://"))
        ]
        if not local:
            return ["" for _ in items]
        saved = await self.cache_media_list(
            dict.fromkeys(local), pin_ref=pin_ref, session_id=session_id
        )
        mapping = dict(zip(dict.fromkeys(local), saved))
        return [mapping.get(item, "") for item in items]

    def media_pin_ref(self, session_id: str) -> str:
        """一轮动作/一次投递的引用名（阶段 B4：活跃任务与待发送的图先钉住）。"""

        return f"pending:{str(session_id or '')}"

    def release_media_ref(self, ref: str) -> int:
        """这一批结束了，把这一批留下的钉子拔掉（幂等）。"""

        if not str(ref or "") or not self.media_settings()["enabled"]:
            return 0
        try:
            return self.media_store().unpin_ref(ref)
        except Exception as exc:
            self._log("debug", f"解除图片钉住失败：{exc}")
            return 0

    def media_file_source(self, media_id: str) -> str:
        """本机资产库里的图 → 可以直接交给多模态模型的地址（本地文件路径）。

        地址失效、只有媒体 id 时用它把图找回来（阶段 B3）。取不到就返回空串，
        调用方宁可"没这张图"，也不要编一张出来。
        """

        key = str(media_id or "").strip()
        if not key or not self.media_settings()["enabled"]:
            return ""
        try:
            path = self.media_store().get(key)
        except Exception as exc:
            self._log("debug", f"取本地图片失败：{exc}")
            return ""
        if path is None:
            return ""
        try:
            return str(path.resolve())
        except OSError:
            return str(path)

    async def meme_send_source(self, media_id: str) -> str:
        """**要发出去的那一张**的最终路径：表情包按配置缩到长边 320、再按开关转成 GIF。

        只在真正调用发送端口之前用（``_meme_deliver`` 一处）；管理页缩略图、LLM 候选
        预览、导出、转述仍然走 :meth:`media_file_source`——它们要的是"能看清/能读"，
        不是"发到群里别太大"。

        契约：**关着 / 不用缩 / 缩失败**时返回 :meth:`media_file_source` 的**原值**，
        与改动前逐字节一致；取不到文件时仍返回空串（调用方原本的失败分支不变）。
        缩图出问题时只留一条 ``logger.debug``，不影响这条消息发出去。
        """

        original = self.media_file_source(media_id)
        if not original:
            return ""
        cache_dir = meme_scale.scale_cache_dir(
            # 与 ``media_store()`` 同一根：原图在 ``<root>/media``，派生物在
            # ``<root>/meme_sent``，同一个数据目录下才不会被当成"别处的文件"。
            getattr(self.store, "data_dir", "") or "."
        )
        try:
            settings = meme_scale.scale_settings(self.world)
        except Exception as exc:  # 配置读坏了就当没配：发原图
            self._log("debug", f"表情包发送设置读取失败（按原图发）：{type(exc).__name__}: {exc}")
            return original
        base = original
        if settings.active:
            try:
                result = await meme_scale.scaled_source(
                    original,
                    media_id=str(media_id or ""),
                    settings=settings,
                    cache_dir=cache_dir,
                )
            except Exception as exc:  # 缩图是锦上添花，任何意外都回原图
                self._log("debug", f"表情包缩图失败（按原图发）：{type(exc).__name__}: {exc}")
                result = None
            if result is not None:
                if result.scaled and result.path:
                    base = result.path
                elif result.reason in meme_scale.PROBLEM_REASONS:
                    self._log(
                        "debug",
                        f"表情包缩图跳过（{meme_scale.reason_text(result.reason)}），按原图发：{original}",
                    )
        if not settings.gif:
            return base
        # 发出去那一份转成 GIF（用户 2026-10-29）：QQ 里表情包按 GIF 显示更舒服。
        # 本身是动图的不转（掉帧），转失败一律回上一步的图——发送链路不许因此少发。
        try:
            gif = await meme_scale.gif_source(
                base,
                media_id=str(media_id or ""),
                settings=settings,
                cache_dir=cache_dir,
            )
        except Exception as exc:
            self._log("debug", f"表情包转 GIF 失败（按原图发）：{type(exc).__name__}: {exc}")
            return base
        if gif.scaled and gif.path:
            return gif.path
        if gif.reason in meme_scale.PROBLEM_REASONS:
            self._log(
                "debug",
                f"表情包转 GIF 跳过（{meme_scale.reason_text(gif.reason)}），按原图发：{base}",
            )
        return base

    async def _read_media_bytes(self, source: str, settings: dict[str, Any]) -> bytes:
        """把一个图片地址读成字节（带尺寸上限与请求期限）。读不到就给空字节。"""

        limit = int(settings["max_file_bytes"])
        if limit <= 0:
            return b""
        if source.startswith("base64://"):
            return self._decode_base64(source[len("base64://") :], limit)
        if source.startswith("data:"):
            head, _, payload = source.partition(",")
            if ";base64" in head:
                return self._decode_base64(payload, limit)
            try:
                data = urllib.parse.unquote_to_bytes(payload)
            except Exception:
                return b""
            return data if 0 < len(data) <= limit else b""
        if source.startswith(("http://", "https://")):
            return await self._fetch_http_any(
                source, limit, float(settings["fetch_timeout"])
            )
        path = _local_path_from_ref(source)
        try:
            target = Path(path)
            if not target.is_file() or target.stat().st_size > limit:
                return b""
            data = target.read_bytes()
        except Exception:
            return b""
        return data if 0 < len(data) <= limit else b""

    async def _fetch_http_any(
        self, source: str, limit: int, timeout: float
    ) -> bytes:
        """下载一张网图：一次不通就换一种取法（用户 m29086：多试几种方法）。

        常见失败都是「同一条链接换个客户端就通了」：协议端给来的地址带时效签名，
        某些 CDN 对陌生 User-Agent 直接 403，有的只认浏览器 UA + Referer，还有的
        要走宿主自己配的代理。所以这里依次试：普通 UA → 浏览器 UA → 宿主的取图器
        （``MediaResolver``，它认 http / file / base64，也走宿主网络设置）。
        总时间不超过 ``timeout``，任何一步拿到图就返回。
        """

        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(6.0, float(timeout))
        failures: list[str] = []
        for style in ("plain", "browser"):
            left = deadline - loop.time()
            if left <= 1.0:
                break
            try:
                return await asyncio.wait_for(
                    loop.run_in_executor(
                        None, self._fetch_http_sync, source, limit, style
                    ),
                    timeout=left,
                )
            except Exception as exc:
                failures.append(f"{style}: {exc}")
        left = deadline - loop.time()
        if left > 1.0:
            blob = await self._host_media_bytes(source, limit, left)
            if blob:
                return blob
            failures.append("host: 没拿到可用图片")
        self._log(
            "debug",
            f"取图失败（{source[:60]}）：{'；'.join(failures) or '没时间再试'}",
        )
        return b""

    async def _host_media_bytes(
        self, source: str, limit: int, timeout: float
    ) -> bytes:
        """请宿主自己的取图器下载（它走宿主的网络设置，也认 http/file/base64）。

        这是「多试几种办法」的最后一种：有些环境里插件直连不通、宿主却通
        （代理、证书、IPv6 路由都在宿主那边配）。拿不到或超了就返回空字节。
        """

        try:
            from astrbot.core.utils.media_utils import MediaResolver
        except Exception:
            return b""
        try:
            data = await asyncio.wait_for(
                MediaResolver(source, media_type="image").to_bytes(),
                timeout=max(1.0, float(timeout)),
            )
        except Exception:
            return b""
        blob = bytes(data or b"")
        return blob if 0 < len(blob) <= limit else b""

    @staticmethod
    def _decode_base64(payload: str, limit: int) -> bytes:
        try:
            data = base64.b64decode(str(payload or ""), validate=False)
        except Exception:
            return b""
        return data if 0 < len(data) <= limit else b""

    def media_stats(self) -> dict[str, Any]:
        """资产库现状（页面「媒体」一节、自检用）。"""

        settings = self.media_settings()
        try:
            stats = self.media_store().stats()
        except Exception as exc:
            return {"enabled": settings["enabled"], "error": str(exc)}
        return {"enabled": settings["enabled"], **stats, "limits": settings}

    def media_gc(self, *, dry_run: bool = False) -> dict[str, Any]:
        """按保留策略清理资产（阶段B4）：返回清掉了什么、为什么留。

        ``dry_run=True`` 只看不动（页面上先告诉她"这一下会删掉几件、多少 MB"）——
        清理菜单显示影响、由人确认之后再真删。
        """

        settings = self.media_settings()
        if not settings["enabled"]:
            return {"enabled": False, "removed_count": 0, "removed_ids": []}
        store = self.media_store()
        try:
            report = store.gc_plan() if dry_run else store.gc()
        except Exception as exc:
            return {"enabled": True, "error": str(exc), "removed_count": 0}
        return {"enabled": True, "dry_run": bool(dry_run), **report.to_dict()}

    async def note_vision(
        self, session_id: str, *, ok: bool, images: int, detail: str
    ) -> None:
        """记一条图片相关的事件：转述成功（写了什么）、失败（为什么）、或者直接交给主模型。"""

        if not self.is_enabled(session_id):
            return
        try:
            async with self.session_state(session_id) as state:
                echo = TickOutcome(session_id=session_id)
                await self._log_event(
                    state,
                    "vision",
                    {"ok": bool(ok), "images": int(images or 0), "detail": _clip_text(detail, 200)},
                    outcome=echo,
                    origin_session=session_id,
                )
                self._queue_echo(session_id, echo.debug_messages)
        except Exception as exc:  # 记日志失败不该影响回复
            self._log("debug", f"图片事件写入失败: {exc}")

    def available_tools(self) -> dict[str, str]:
        """工具名 -> 描述（描述里会带上工具自带的参数说明，供提示词直接使用）。"""

        if self.tools is None:
            return {}
        try:
            result: dict[str, str] = {}
            for info in self.tools.list_tools():
                description = (info.description or "").strip()
                param_text = render_param_text(info.parameters or {})
                if param_text and param_text != "（这个工具不需要参数）":
                    description = f"{description}｜参数：{param_text}" if description else f"参数：{param_text}"
                result[info.name] = description
            return result
        except Exception:
            return {}

    def tool_schemas(self) -> dict[str, dict[str, Any]]:
        """工具名 -> 工具自带的参数 schema（来自 AstrBot 工具定义，不需要用户手写）。"""

        if self.tools is None:
            return {}
        try:
            return {
                info.name: dict(info.parameters or {}) for info in self.tools.list_tools()
            }
        except Exception:
            return {}

    def tool_sources(self) -> dict[str, str]:
        """工具名 -> 来源（``official`` = AstrBot 内置，``plugin`` = 插件 / MCP）。"""

        if self.tools is None:
            return {}
        try:
            return {
                info.name: (info.source or "plugin")
                for info in self.tools.list_tools()
            }
        except Exception:
            return {}

    def tool_owners(self) -> dict[str, str]:
        """工具名 -> 提供它的插件名（拿不到就空串，编辑器按空串归到「插件 · 其它」）。"""

        if self.tools is None:
            return {}
        try:
            return {
                info.name: str(getattr(info, "plugin", "") or "")
                for info in self.tools.list_tools()
            }
        except Exception:
            return {}

    def tool_param_text(self, tool_name: str) -> str:
        """把某个工具的参数渲染成一行中文说明，用于提示词与 Web 编辑器。"""

        schema = self.tool_schemas().get(tool_name) or {}
        return render_param_text(schema)

    def missing_tool_params(
        self,
        action_id: str,
        params: dict[str, Any],
        *,
        node_id: str = "",
        tool_name: str = "",
    ) -> list[str]:
        """检查工具必填参数是否缺失（参数定义来自工具自身 schema）。"""

        chosen = self.resolve_tool(action_id, node_id, tool_name)
        if not chosen:
            return []
        return self.missing_params_for(chosen, params)

    def missing_params_for(self, chosen: str, params: dict[str, Any]) -> list[str]:
        """某个已确定的工具还缺哪些必填参数。"""

        schema = normalize_param_schema(self.tool_schemas().get(chosen) or {})
        required = [str(name) for name in (schema.get("required") or [])]
        given = {str(key) for key, value in (params or {}).items() if value not in ("", None)}
        return [name for name in required if name not in given]

    def declared_params(self, chosen: str) -> list[str]:
        """工具自己声明了哪些参数（不分必填可选）。"""

        schema = normalize_param_schema(self.tool_schemas().get(chosen) or {})
        return [str(name) for name in (schema.get("properties") or {})]

    def unfilled_params(self, chosen: str, params: dict[str, Any]) -> list[str]:
        """声明了但这次还没给的参数。

        工具作者经常把参数写成"可选"，实现里却必须要（例如天气工具的 city），
        所以只要工具声明了参数、而这次一个都没给全，就值得让辅助模型试一次。
        """

        given = {str(key) for key, value in (params or {}).items() if value not in ("", None)}
        return [name for name in self.declared_params(chosen) if name not in given]

    def allowed_tool_names(self, node_id: str) -> set[str]:
        return allowed_tools(self.world, self.node(node_id))
