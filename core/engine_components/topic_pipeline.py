"""Engine subsystem: topic_pipeline."""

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


class TopicSubsystem(EngineComponent):
    """Domain subsystem for topic_pipeline."""

    def topics_enabled(self) -> bool:
        """``topics.enabled``（默认开着；老配置由 models 的迁移补上）。认不出的配置一律当关。"""

        return bool(getattr(getattr(self.world, "topics", None), "enabled", False))

    def topic_scope(self, session_id: str) -> str:
        """一条谈资属于哪个范围：分过组就是整个组（组里的群/私聊共用一批素材）。"""

        return self.scope_id(session_id)

    def _claim_ttl(self) -> float:
        """续说租约多长（秒）；配置认不出就回默认，不猜。"""

        try:
            raw = getattr(getattr(self.world, "topics", None), "claim_ttl_seconds", 120.0)
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return 120.0

    def _proactive_limit(self) -> int:
        """一轮最多主动提几件谈资（默认 1；0 = 一件都不主动提，问到才说）。

        硬上限由 experience 那边夹住；这里只保证 0 不被夹成 1——配置写 0
        就是"这一轮不主动开口"（``core/state.py`` 那个"0 被当成不限"的坑不重演）。
        """

        from ..topic_settings import topic_effective_config
        return topic_effective_config(self.world).proactive_limit

    def _recall_limit(self) -> int:
        """一轮最多想起几件谈资当素材（默认 3；0 = 这一轮完全不翻自己的经历）。"""

        from ..topic_settings import topic_effective_config
        return topic_effective_config(self.world).recall_limit

    def _proactive_min_importance(self) -> float:
        """多要紧的谈资才值得主动提（默认 0.5；0 = 不按重要度过滤）。"""

        from ..topic_settings import topic_effective_config
        return topic_effective_config(self.world).proactive_min_importance

    async def topic_pool(self) -> TopicPool | None:
        """谈资池：进程内索引，第一次用时把库里的行读回来。关着返回 ``None``。"""

        if not self.topics_enabled():
            return None
        if self._topic_pool is None:
            self._topic_pool = TopicPool(self._now)
        if not self._topics_loaded:
            self._topics_loaded = True
            rows: list[dict[str, Any]] = []
            try:
                rows = list(await self.db.call("list_topics", limit=1000) or [])
            except Exception as exc:  # pragma: no cover - 读库失败不该挡住回复
                self._log("debug", f"谈资读库失败，先当空池：{exc}")
            self._topic_pool.load_snapshot(rows)
        return self._topic_pool

    async def _require_topic_pool(self) -> TopicPool:
        """页面/接口用：关着要给一句明确的错，而不是悄悄返回空列表。"""

        pool = await self.topic_pool()
        if pool is None:
            raise ExperienceError("谈资功能没开（world.json 里的 topics.enabled）")
        return pool

    async def followup_coordinator(self) -> FollowupCoordinator | None:
        """续说租约：同一个 ``(source_id, revision, session_id)`` 至多一个活跃 claim。"""

        if not self.topics_enabled():
            return None
        if self._followup_claims is None:
            self._followup_claims = FollowupCoordinator(
                self._now, default_ttl=self._claim_ttl()
            )
            rows: list[dict[str, Any]] = []
            try:
                rows = list(await self.db.call("list_claims", limit=1000) or [])
            except Exception as exc:  # pragma: no cover
                self._log("debug", f"续说租约读库失败，先当空的：{exc}")
            self._followup_claims.restore(rows)
        return self._followup_claims

    async def _save_topic(self, topic: Topic) -> bool:
        """把一条谈资写回库：先插（新条）再按新版本覆盖。

        库里那一行版本更高（别的进程改过）时返回 ``False``——调用方自己决定
        要不要报冲突（页面要 409，聊天链路只需要一条 debug 日志）。
        """

        try:
            await self.db.call("record_topic", topic)
            return bool(await self.db.call("update_topic", topic))
        except Exception as exc:  # pragma: no cover
            self._log("debug", f"谈资写库失败：{exc}")
            return False

    async def _save_claim(self, claim: ShareClaim) -> bool:
        """把一次 claim 写回库（新建或更新状态）。租约是软锁，写不进去也不影响本轮。"""

        try:
            await self.db.call("record_claim", claim)
            return bool(await self.db.call("update_claim", claim))
        except Exception as exc:  # pragma: no cover
            self._log("debug", f"续说租约写库失败：{exc}")
            return False

    async def shares_of_source(
        self, source_id: str, *, revision: int | None = None
    ) -> list[dict[str, Any]]:
        """这个来源已经发出过哪些 share（"这一版说过没有"只认它，不看正文 hash）。"""

        key = str(source_id or "").strip()
        if not key:
            return []
        try:
            return list(await self.db.call("shares_for_source", key, revision=revision) or [])
        except Exception as exc:  # pragma: no cover
            self._log("debug", f"读分享登记失败：{exc}")
            return []

    async def sweep_topic_expiry(self) -> dict[str, int]:
        """按时把到期谈资转 ``expired``、把过租约的续说占位释放（清单 §2.4）。

        挂在 tick 上（每拍一次），不是"想提的时候才判"：判定两边都做了，但只有按时
        扫一遍，库里的状态才跟"已经不能用了"这件事一致，页面也才不会一直显示 available。

        返回 ``{"topics": n, "claims": m}`` 只为日志和测试好断言；出错不抛，谈资的
        过期失败不该把整轮 tick 带崩。

        ``TopicPool.expire_due`` 只在内存快照上判（快照是老库前 1000 条），所以真正的
        权威判定在 :func:`db.expire_topics_due`；内存池跟着同步一份，避免"库里已经
        expired、这一轮还拿去提"。
        """

        counts = {"topics": 0, "claims": 0}
        if not self.topics_enabled():
            return counts
        now = self._now()
        try:
            counts["topics"] = int(await self.db.call("expire_topics_due", now=now) or 0)
        except Exception as exc:  # pragma: no cover
            self._log("debug", f"谈资过期扫描失败：{exc}")
        if counts["topics"]:
            pool = await self.topic_pool()
            if pool is not None:
                # 内存池里那些也标一下，省得"库里 expired、内存里还 available"
                pool.expire_due(now=now)
        try:
            counts["claims"] = int(
                await self.db.call("expire_claims", now=now, ttl=self._claim_ttl()) or 0
            )
        except Exception as exc:  # pragma: no cover
            self._log("debug", f"续说占位过期扫描失败：{exc}")
        if counts["topics"] or counts["claims"]:
            self._log(
                "debug",
                f"谈资到期 {counts['topics']} 条、占位释放 {counts['claims']} 个",
            )
        return counts

    async def retract_source(self, event_id: str, *, now: float | None = None) -> list[str]:
        """撤回一条来源，连坐作废由它派生的谈资（清单 §2.4）。

        返回被连坐软删的 ``topic_id``。来源撤回之后**源事件行和原始消息都还在**——
        soft delete 只是"以后别再用它"（计划 §4），所以这里只标不删。内存池里的那几条
        也同步标掉，否则这一轮还可能拿它去提。
        """

        target = str(event_id or "").strip()
        if not target or not self.topics_enabled():
            return []
        try:
            removed = list(
                await self.db.call("retract_source_event", target, now=self._now() if now is None else now)
                or []
            )
        except Exception as exc:  # pragma: no cover
            self._log("warning", f"来源撤回失败 event={target}: {exc}")
            return []
        if removed:
            pool = await self.topic_pool()
            if pool is not None:
                for topic_id in removed:
                    # 池子是快照，可能根本没有这条（用户没打开过页面时它就是空的），
                    # 那也没什么要同步的——库里的软删才是权威
                    if pool.get(topic_id) is None:
                        continue
                    pool.delete(topic_id, soft=True)
        return removed

    def _topic_daily_share_limit(self) -> int:
        """一天最多主动外发几条谈资（``topics.topic_daily_share_limit``，默认 2；<=0 不限）。"""

        config = getattr(self.world, "topics", None)
        try:
            value = int(getattr(config, "topic_daily_share_limit", 2))
        except (TypeError, ValueError):
            value = 2
        return max(0, value)

    def _talk_min_importance(self) -> float:
        """谈资的质量底线（T8-2 的 0.35）：低于它的事不值得当谈资讲。"""

        from ..topic_policy import TALK_MIN_IMPORTANCE

        return float(TALK_MIN_IMPORTANCE)

    def _topic_day_start(self, now: float = 0.0) -> float:
        """引擎时钟那一刻的"今天零点"（本地时区，和日志里的日期同一口径）。"""

        moment = time.localtime(float(now or self._now()))
        return time.mktime((moment.tm_year, moment.tm_mon, moment.tm_mday, 0, 0, 0, 0, 0, -1))

    async def shared_today(self, *, now: float = 0.0) -> int:
        """今天（本地零点起）已经**主动**外发过几条谈资。

        只数 :data:`core.experience.PROACTIVE_ACTS`（introduce / progress / outcome）：
        "问到才说"的 answer / reference 不是外发。读失败返回 0——宁可多给她一次
        机会，也不要因为一次读库失败让她整天开不了口。
        """

        from ..experience import PROACTIVE_ACTS

        try:
            rows = list(await self.db.call("list_shares", limit=200) or [])
        except Exception as exc:  # pragma: no cover - 读不出来只影响本轮的克制程度
            self._log("debug", f"读今日外发记录失败：{exc}")
            return 0
        start = self._topic_day_start(now)
        count = 0
        for row in rows:
            if str(row.get("communicative_act") or "") not in PROACTIVE_ACTS:
                continue
            try:
                created = float(row.get("created_at") or 0.0)
            except (TypeError, ValueError):
                continue
            if created >= start:
                count += 1
        return count

    def topic_source_label(self, topic: Any, *, speaker: str = "") -> str:
        """注入提示词时必须带的来源标记（群里听来的 / 私聊 / 事件 / 她自己做的）。"""

        from ..topic_policy import talk_source_label

        details = getattr(topic, "details", None)
        data: Mapping[str, Any] = details if isinstance(details, Mapping) else {}
        who = str(data.get("speaker") or speaker or "")
        return talk_source_label(
            getattr(topic, "source_kind", ""),
            heard_in=str(data.get("heard_in") or ""),
            speaker=who,
        )

    async def _talk_recent(self, session_id: str, ids: Iterable[str], body: str) -> bool:
        """这件事最近是不是已经当过谈资了（T8-3 的去重口径）。

        - **同一 source 只说一次**：这条来源已经挂在某条谈资上 → ``True``；
        - **同一 topic 冷却 7 天**：内容相同（去空白标点后同一串）的谈资 7 天内
          不重复建 → ``True``。
        读不到就当"没有"：宁可让她多说一次，也不要因为一次读库失败让她记不住事。
        """

        from ..topic_policy import TALK_COOLDOWN_SECONDS, talk_cooldown_active, talk_text_key

        wanted = {str(one) for one in ids if str(one or "").strip()}
        if not wanted:
            return False
        key = talk_text_key(body)
        now = self._now()
        try:
            page = await self.db.call(
                "list_topics_page", scope_id=self.topic_scope(session_id), limit=100, now=now)
        except Exception as exc:  # pragma: no cover - 读不出来不挡登记
            self._log("debug", f"读最近的谈资失败：{exc}")
            return False
        for row in list((page or {}).get("items") or ()):
            if not isinstance(row, Mapping):
                continue
            try:
                existing = {str(one) for one in json.loads(
                    str(row.get("source_event_ids_json") or "[]"))}
            except (TypeError, ValueError):
                existing = set()
            if existing & wanted:
                self._log("debug", f"这条来源已经有谈资了，不再重复登记：{body}")
                return True
            if key and talk_text_key(row.get("summary")) == key and talk_cooldown_active(
                    row.get("created_at"), now, seconds=TALK_COOLDOWN_SECONDS):
                self._log("debug", f"这件事 7 天内已经当过谈资了：{body}")
                return True
        return False

    async def record_chat_share(
        self,
        state: WorldState,
        text: str,
        *,
        source_event_ids: Iterable[str] = (),
        facts: Iterable[str] = (),
        session_id: str = "",
        heard_in: str = "",
        speaker: str = "",
        importance: float = 0.5,
        details: Mapping[str, Any] | None = None,
    ) -> Any:
        """把"这一轮听到/想到的一件事"过质量闸后写成谈资（``source=chat``）。

        口径（用户 2026-10-23）：

        - 私聊、群聊都算 ``chat``；``origin`` 就是当前会话；
        - 质量闸：必须说得出具体动作或结果、不是第三人称叙述、有可讲的来源
          （``source_event_ids`` 非空）、重要度不低于
          :data:`core.topic_policy.TALK_MIN_IMPORTANCE`；
        - **同一 source 只说一次**：这条来源已经有过 share 就不登记；
        - 摘要不当 fact：``facts`` 用原话（调用方传），不传时
          :meth:`register_source_topic` 会退回 summary，这是已知取舍（见报告）。

        返回登记出来的 :class:`core.experience.Topic`，没过闸 / 重复 / 写库失败返回
        ``None``（调用方不必区分：谈资登记失败不该影响回话）。
        """

        if not self.topics_enabled():
            return None
        from ..topic_policy import TALK_MIN_IMPORTANCE, TALK_TEXT_LIMIT, talk_text_reason

        body = " ".join(str(text or "").split())[:TALK_TEXT_LIMIT]
        reason = talk_text_reason(body)
        if reason:
            self._log("debug", f"谈资没过质量闸（{reason}）：{body}")
            return None
        ids = tuple(dict.fromkeys(
            str(one) for one in source_event_ids if str(one or "").strip()
        ))
        if not ids:
            self._log("debug", f"谈资没有可讲的来源，不登记：{body}")
            return None
        if float(importance or 0.0) < TALK_MIN_IMPORTANCE:
            self._log("debug", f"谈资重要度不够（{importance}），不登记：{body}")
            return None
        for one in ids:
            if await self.shares_of_source(one):
                # 同一 source 只说一次：说过的来源不再做成新谈资
                self._log("debug", f"这条来源已经说过了，不再登记谈资：{one}")
                return None
        origin = str(session_id or getattr(state, "session_id", "") or "")
        if await self._talk_recent(origin, ids, body):
            return None
        merged: dict[str, Any] = dict(details or {})
        if heard_in:
            merged.setdefault("heard_in", str(heard_in))
        if speaker:
            merged.setdefault("speaker", str(speaker))
        merged.setdefault("origin", "chat_share")
        raw_facts = tuple(" ".join(str(one).split()) for one in facts if str(one or "").strip())
        try:
            return await self.register_source_topic(
                state,
                summary=body,
                source_kind=SOURCE_KIND_CHAT,
                facts=raw_facts,
                source_event_ids=ids,
                importance=max(TALK_MIN_IMPORTANCE, float(importance or 0.5)),
                details=merged,
                origin_session_id=origin,
            )
        except Exception as exc:  # pragma: no cover - 谈资写不进去不影响回话
            self._log("warning", f"谈资登记失败：{exc}")
            return None

    def reference_hint_note(self, candidates: Iterable[Any], request_text: str = "") -> str:
        """reference 的注入文案：先接住对方那句话里的具体词，再讲自己想起的事。

        没有钩子词就**明确禁止**"我想起 / 让我想起"这种句式——否则她一张嘴就是
        "这让我想起…"，把旧事硬贴到完全无关的话上（T8-3 口径）。
        """

        from ..topic_policy import reference_hooks

        rows: list[dict[str, Any]] = []
        for candidate in candidates or ():
            topic = getattr(candidate, "topic", candidate)
            summary = " ".join(str(getattr(topic, "summary", "") or "").split())
            if not summary:
                continue
            rows.append({
                "topic_id": str(getattr(topic, "topic_id", "") or ""),
                "summary": summary,
                "unreal": str(getattr(topic, "source_kind", "")) == SOURCE_KIND_DREAM,
                "来源": self.topic_source_label(topic),
            })
        if not rows:
            return ""
        note = "可选谈资背景（无关就不提，不要求发言）：" + json.dumps(
            rows, ensure_ascii=False)[:2000]
        hooks = reference_hooks(request_text)
        if hooks:
            note += (
                "\n要用上面那件事：先用对方这句话里的一个词接住"
                f"（{'/'.join(hooks)}），再接你自己想起的事；"
                "接不上就别提，别硬把旧事贴到这句话上。"
            )
        else:
            note += (
                "\n对方这句话里没有能借的具体词：这一轮**别**用「我想起」「让我想起」"
                "这种句式，也别硬讲旧事。"
            )
        return note

    async def register_source_topic(
        self,
        state: WorldState,
        *,
        summary: str,
        source_kind: str = SOURCE_KIND_ACTIVITY,
        facts: Iterable[str] = (),
        episode_id: str = "",
        source_event_ids: Iterable[str] = (),
        details: Mapping[str, Any] | None = None,
        importance: float = 0.0,
        new_information: bool = True,
        topic_id: str = "",
        sensitivity: Any = "",
        persons: Iterable[str] = (),
        person_ids: Iterable[str] = (),
        lock: bool = False,
        origin_session_id: str = "",
    ) -> Topic | None:
        """把一段经历登记成候选谈资；``None`` = 谈资关着，或者信号说这不算素材。

        「值不值得当谈资」由 :func:`should_make_topic` 按**结构化信号**判，不认关键词
        （计划 §7 C1）。动作续说那条传 ``topic_id=source_id``，让续说和谈资共用同一个
        去重 key（§7 C3「谈资同 key 不能抢」）。

        ``sensitivity`` / ``person_ids`` / ``lock`` 是**许可声明**（清单 §2.2）：
        来源素材在哪个范围里能提，从登记这一刻就写死在来源事件上——之后任何一次
        "要不要提"都读它，而不是靠当时在场的人是谁去猜。模型的建议值在这里过
        :func:`build_visibility`，只会被收紧（认出更宽的值一律丢），不存在
        "模型说公开就公开"。

        ``persons`` 只是模型点名的"这条在说谁"，**不参与授权**：当事人只认说话的人
        （``person_ids``）。把不在场的人并进当事人会让 policy 要求"所有当事人都在场"，
        这条素材反而在哪儿都提不出来；模型给的名字留在 ``details["model_subjects"]`` 里备查。
        """

        pool = await self.topic_pool()
        if pool is None:
            return None
        clean = " ".join(str(summary or "").split())
        if not clean:
            return None
        scope = self.topic_scope(state.session_id)
        # 来源会话：调用方没给就用这次登记所在的会话（来源就是在这里发生的那件事）
        origin = str(origin_session_id or state.session_id or "")
        # 人物档的当事人**只认说话的人**（person_ids）：这条素材是"谁在场说的"，
        # 就只关谁的事。模型点名的人（persons）不作许可依据——把不在场的人并进去，
        # policy 会要求"所有当事人都在场"，这条反而在哪儿都提不出来；名字只留档。
        everyone = tuple(
            dict.fromkeys(
                str(item).strip() for item in person_ids or () if str(item).strip()
            )
        )
        suggested = tuple(
            dict.fromkeys(
                str(item).strip() for item in persons or () if str(item).strip()
            )
        )
        visibility = build_visibility(
            scope_id=scope,
            origin_session_id=origin,
            sensitivity=sensitivity or "",
            persons=everyone,
            hard=bool(lock),
        )

        if topic_id:
            # 这件事已经有谈资了（同一个 episode）：拿回来就好，别拿新对象盖旧版本
            existing = pool.get(str(topic_id), scope_id=scope)
            if existing is not None:
                return existing
        clean_facts = tuple(str(item).strip() for item in facts if str(item).strip())
        # 有摘要没事实（手动登记的常见写法）时，摘要本身就是这条素材的内容——
        # 否则 should_make_topic 会把它当成"没有内容"退回。
        signal = SourceSignal(
            source_kind=str(source_kind or SOURCE_KIND_CHAT),
            new_information=bool(new_information),
            facts=clean_facts or (clean,),
            importance=float(importance or 0.0),
        )
        verdict = should_make_topic(signal)
        if not verdict:
            self._log("debug", f"这条不当谈资：{verdict.reason}")
            return None
        merged = dict(details or {})
        stored_facts = clean_facts or (clean,)
        merged.setdefault("facts", list(stored_facts))
        if suggested:
            # 模型说"这条在说谁"：留档备查，不参与许可（见方法 docstring）
            merged.setdefault("model_subjects", list(suggested))
        # 自产素材（梦、动作）身上没有来源事件可写 visibility_json，所以声明要跟
        # 谈资一起存进 details——读取端在"没有来源可查"时就回落到这里（见
        # share_candidates 的 visibility_for）。两条路二选一，不能两条都空。
        merged.setdefault("visibility", dict(visibility))
        events = tuple(
            str(item).strip() for item in source_event_ids or () if str(item).strip()
        )
        if not events:
            from ..source_events import SourceEvent, REALITY_FICTION, REALITY_GENERATED
            from ..topic_policy import build_policy
            source_id = f"material:{topic_id or uuid.uuid4().hex}"
            policy = build_policy(scope_id=scope, origin_session_id=origin,
                sensitivity=str(sensitivity or "private"), subject_ids=everyone, hard_private=bool(lock))
            merged["visibility"] = policy
            source = SourceEvent(event_id=source_id, scope_id=scope, origin_session_id=origin,
                event_kind=signal.source_kind, occurred_at=self._now(), payload={"text": clean, "facts": list(stored_facts)},
                reality_kind=REALITY_FICTION if signal.source_kind == SOURCE_KIND_DREAM else REALITY_GENERATED,
                visibility=policy)
            try:
                await self.db.call("record_source_event", source)
            except Exception as exc:
                self._log("warning", f"自产素材来源登记失败：{exc}")
                return None
            events = (source_id,)
        try:
            topic = pool.create(
                scope_id=scope,
                summary=_clip_text(clean, 200),
                source_kind=signal.source_kind,
                episode_id=str(episode_id or ""),
                source_event_ids=events,
                details=merged,
                importance=float(importance or 0.0),
                topic_id=str(topic_id or ""),
                # 有效期在**登记这一刻**就按当时那一档算好（清单 §2.4）：
                # 之后"能不能说"只看 expires_at，不再回头问配置。
                expires_at=self._now() + (7 if signal.source_kind == SOURCE_KIND_DREAM else 180 if signal.source_kind in {SOURCE_KIND_ACTIVITY, SOURCE_KIND_MANUAL} else 30) * 86400,
            )
        except ExperienceError as exc:
            self._log("debug", f"谈资建不出来：{exc}")
            return None
        await self._save_topic(topic)
        # 许可声明是**素材自带的属性**，不是"提的那一刻再问你"：它决定这条素材
        # 能在哪个范围里被说，所以要和素材一起落库（清单 §2.2）。
        if not all(event.startswith("material:") for event in events):
            await self._write_source_visibility(events, visibility)
        # 阶段B1（WP3）：登记成功就**幂等**入队一条索引作业。真正的向量化交给
        # tick 里的批量（:meth:`_drive_topic_index`）；未注入队列 / 未配置时
        # :meth:`TopicIndexQueue.enqueue` 自己安静跳过，不产生宿主调用。
        await self._enqueue_topic_index(topic, scope=scope, facts=stored_facts)
        return topic

    def _topic_expires_at(self, sensitivity: Any) -> float | None:
        """按敏感度档位算这条谈资的有效期（``None`` = 永不过期）。"""

        ttl = self._topic_ttl(sensitivity)
        if ttl <= 0:
            return None
        return self._now() + ttl

    def _topic_ttl(self, sensitivity: Any) -> float:
        """这一档谈资能存多久（秒）；``0`` = 永不过期（清单 §2.4 + §9 的口径）。

        越私密的事留得越久：``normal`` 30 天（日常闲聊，过期就该忘）、
        ``person`` 14 天（关于某个人的事，关系会变，留短一点）、``private`` 90 天
        （用户自己的私事，她自己不介意存着就别急着清）。**锁定档恒为 0**：
        用户明确说了"别外传"，那就由她自己决定什么时候删，代码不替她忘。
        """

        topics = getattr(self.world, "topics", None)
        key = str(sensitivity or "") or VISIBILITY_NORMAL
        if key == VISIBILITY_LOCKED:
            return 0.0
        if key == VISIBILITY_PERSON:
            return self._positive_seconds(getattr(topics, "person_ttl_seconds", 14 * 86400), 14 * 86400)
        if key == VISIBILITY_PRIVATE:
            return self._positive_seconds(getattr(topics, "private_ttl_seconds", 90 * 86400), 90 * 86400)
        return self._positive_seconds(getattr(topics, "normal_ttl_seconds", 30 * 86400), 30 * 86400)

    @staticmethod
    def _positive_seconds(value: Any, fallback: float) -> float:
        """配置里的秒数：读不出来 / 非正数就用兜底值（0 在这里等于"没配"）。"""

        try:
            number = float(value)
        except (TypeError, ValueError):
            return float(fallback)
        return number if number > 0 else float(fallback)

    async def _write_source_visibility(
        self, event_ids: Iterable[str], visibility: Mapping[str, Any]
    ) -> None:
        """把许可声明写进每一条来源事件（清单 §2.2；失败只记日志，不影响登记）。"""

        for event_id in event_ids or ():
            try:
                await self.db.call(
                    "set_source_event_visibility", {"event_id": str(event_id)}, visibility
                )
            except Exception as exc:
                self._log(
                    "debug",
                    f"来源许可写不进去（这条来源按最保守处理）event={event_id}: {exc}",
                )

    async def share_candidates(self, state: WorldState, *, session_id: str = '', limit: int | None = None,
        usage: str = 'introduce', request_evidence: Any = None, request_text: str = '',
        request_event_id: str = '', **budget) -> tuple[Candidate, ...]:
        """Compatibility wrapper; callers needing coverage use query_topic_candidates."""
        return (await self.query_topic_candidates(state, session_id=session_id, limit=limit, usage=usage,
            request_evidence=request_evidence, request_text=request_text, request_event_id=request_event_id,
            **budget))['candidates']

    @staticmethod
    def topic_query_terms(text: str) -> tuple[str, ...]:
        """Bounded literal fragments of the actual user turn; no inferred synonyms."""
        tokens = re.findall(r'[\u4e00-\u9fff]+|[A-Za-z0-9_%!\\\\]+', str(text or '')[:512])
        terms = []
        for token in tokens:
            parts = [token] if len(token) <= 16 else [token[index:index + 8] for index in range(0, min(len(token), 32), 8)]
            if re.search(r'[\u4e00-\u9fff]', token) and len(token) > 4:
                parts.extend(token[index:index + 2] for index in range(0, min(len(token) - 1, 12), 2))
            for part in parts:
                if 2 <= len(part) <= 32 and part not in terms and sum(map(len, terms)) + len(part) <= 128:
                    terms.append(part)
                if len(terms) == 8:
                    return tuple(terms)
        return tuple(terms)

    @staticmethod
    def _topic_recall_trace(request_text: str, coverage: dict[str, Any], examined: dict[str, Any],
                            allowed: dict[str, Any], semantic_scores: dict[str, Any],
                            candidates: tuple[Any, ...], limit: int = 8) -> dict[str, Any]:
        """这一次召回的观测轨迹：编辑器「最近召回」拿它给管理员看，不碰 IO、不改 coverage。

        隐私红线：只有过了 authorize 的谈资才写 ``summary``；被挡下的只留编号和原因，
        它们本来就是私聊/跨群的素材，编辑器里也不该看到内容。注入的排在前面。
        """

        def cosine(topic_id: str) -> float:
            value = semantic_scores.get(topic_id)
            return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0

        injected = [item.topic.topic_id for item in candidates]
        injected_ids = set(injected)
        ranked = sorted(set(allowed) | set(examined) | set(semantic_scores) | injected_ids,
            key=lambda topic_id: (-cosine(topic_id), topic_id))
        thought = coverage.get('semantic')
        rows: list[dict[str, Any]] = []
        for topic_id in [*injected, *(item for item in ranked if item not in injected_ids)]:
            authorized = topic_id in allowed
            topic = allowed.get(topic_id) or examined.get(topic_id)
            if topic_id in injected_ids:
                reason = 'injected'
            elif authorized:
                reason = 'authorized_but_over_limit'
            else:
                reason = 'blocked_by_policy'
            rows.append({'topic_id': topic_id,
                'summary': (str(topic.summary or '')[:80] if authorized and topic is not None else ''),
                'injected': topic_id in injected_ids, 'authorized': authorized,
                'lexical': topic_id in examined,
                'semantic': (cosine(topic_id) if topic_id in semantic_scores else None),
                'reason': reason})
            if len(rows) >= max(1, int(limit)):
                break
        return {'query_text': str(request_text or '')[:200],
            'ranking': str(coverage.get('ranking') or ''), 'status': str(coverage.get('status') or ''),
            'reason': str(coverage.get('reason') or ''),
            'semantic': (dict(thought) if isinstance(thought, Mapping) else {}),
            'counts': {'scanned_topics': int(coverage.get('scanned_topics') or 0),
                'authorized_topics': int(coverage.get('authorized_topics') or 0),
                'injected': len(injected)},
            'candidates': rows}

    async def query_topic_candidates(
        self, state: WorldState, *, session_id: str = "", limit: int | None = None,
        usage: str = "introduce", request_evidence: Any = None,
        request_text: str = "", request_event_id: str = "",
        max_rows: int = 1000, max_seconds: float = 0.25, max_sources: int = 8000,
        reference_gate: bool = False, min_importance: float | None = None,
    ) -> dict[str, Any]:
        """这一轮能拿出来的谈资候选（纯查询，不写库、不发消息）。

        ``reference_gate``（T8-3）：给 ``usage='reference'`` 加**硬前置**——没有语义
        分数、或者最高相似度低于 :data:`core.topic_policy.REFERENCE_MIN_SIMILARITY`、
        或者重要度低于 :data:`core.topic_policy.REFERENCE_MIN_IMPORTANCE` 时这一轮
        一条 reference 都不给。**禁止降级**成按时间/权重硬塞：宁可这一轮不提旧事，
        也不让她把八竿子打不着的事硬贴到对方这句话上。默认关，老调用点行为不变。

        ``min_importance``：主动分支的门槛覆盖（``None`` = 走配置）。``topic_hint``
        的"顺口提一句"用它把门槛放软（那不是"外发"，只是给个由头）。
        """
        from ..topic_policy import PolicyTarget, authorize, reference_ok, talk_source_ok
        from ..topic_question_evidence import question_evidence
        from ..experience import CandidateScore, ShareDecision
        import math
        if (isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows <= 0
                or isinstance(max_sources, bool) or not isinstance(max_sources, int) or max_sources <= 0
                or isinstance(max_seconds, bool) or not math.isfinite(float(max_seconds)) or max_seconds <= 0):
            raise ValueError('candidate budgets must be positive and finite')
        query_now, started = self._now(), time.monotonic()
        coverage = {'status': 'disabled', 'reason': 'disabled', 'scanned_topics': 0,
            'scanned_pages': 0, 'scanned_sources': 0, 'authorized_topics': 0, 'query_now': query_now,
            'next_cursor': '', 'ranking': 'neutral', 'consistency': 'dynamic_keyset'}
        # 轨迹要用的容器得赶在 result 之前就位：谈资关掉、白名单这些早返回也要能算出
        # recall_trace，闭包里引用还没赋值的名字会直接 NameError。
        allowed, sources, exposures, examined = {}, {}, {}, {}
        semantic_scores: dict[str, float] = {}
        def result(candidates=()):
            rows = tuple(candidates)
            detached = copy.deepcopy(coverage)
            detached['authorization'] = {'status': coverage['status'], 'reason': coverage['reason'],
                'scanned_topics': coverage['scanned_topics'], 'scanned_sources': coverage['scanned_sources'],
                'authorized_topics': coverage['authorized_topics']}
            return {'candidates': rows, 'coverage': detached,
                'recall_trace': self._topic_recall_trace(request_text, detached, examined, allowed,
                    semantic_scores, rows)}
        if not self.topics_enabled():
            return result()
        target = str(session_id or state.session_id)
        scope, cursor = self.topic_scope(target), ''
        size = max(0, int(limit if limit is not None else self._proactive_limit()))
        coverage.update(status='complete', reason='exhausted')
        terms = self.topic_query_terms(request_text)
        if re.search(r'你.{0,8}(?:梦|做梦)|(?:讲讲|说说|告诉我).{0,8}梦', request_text):
            # Generic dream evidence requires complete neutral source coverage;
            # a lexical shortlist cannot establish the globally latest dream.
            terms = ()
        metadata = None
        metadata_index = 0
        try:
            if terms and (request_text or usage in {'answer', 'reference'}):
                metadata = await self.db.call('query_topics_metadata', scope_id=scope, query_terms=terms,
                    now=query_now, limit=200, max_metadata_rows=20000, timeout_seconds=min(max_seconds, 0.25))
                coverage.update(ranking='lexical_substring', metadata=dict(metadata['coverage']),
                    query_terms=list(terms), consistency='metadata_snapshot_authority_rechecked')
                if metadata['coverage']['status'] != 'complete':
                    coverage.update(status='partial', reason=metadata['coverage']['reason'])
            while True:
                remaining = max(0, int(max_rows)) - coverage['scanned_topics']
                if not remaining or (coverage['scanned_pages'] and time.monotonic() - started >= max_seconds):
                    coverage.update(status='partial', reason='row_budget' if not remaining else 'time_budget', next_cursor=cursor)
                    break
                if metadata is not None:
                    ranked = metadata['items'][metadata_index:metadata_index + min(50, remaining)]
                    if not ranked:
                        break
                    snapshot = await self.db.call('get_topic_snapshot', [row['topic_id'] for row in ranked],
                        scope_id=scope, now=query_now)
                    topics = []
                    for row in ranked:
                        current = snapshot['topics'].get(row['topic_id'])
                        if current and current.get('version') == row['version'] and current.get('information_revision') == row['information_revision']:
                            topics.append(Topic.from_row(current))
                        else:
                            coverage.update(status='partial', reason='metadata_version_drift')
                    metadata_index += len(ranked)
                    page = {'has_more': metadata_index < len(metadata['items']), 'next_cursor': ''}
                else:
                    page = await self.db.call('list_topics_page', scope_id=scope, status='available',
                        now=query_now, limit=min(100, remaining), cursor=cursor)
                    topics = [Topic.from_row(row) for row in page['items']]
                source_ids = list(dict.fromkeys(source for topic in topics for source in topic.source_event_ids))
                if len(set(sources).union(source_ids)) > max_sources:
                    coverage.update(status='partial', reason='source_budget', next_cursor=cursor)
                    break
                page_sources = await self.db.call('get_source_events_by_ids', source_ids, scope_id=scope)
                page_shares = await self.db.call('shares_for_sources',
                    list(dict.fromkeys([*source_ids, *[topic.topic_id for topic in topics]])),
                    scope_id=scope, session_id=target)
                sources.update(page_sources)
                coverage['scanned_sources'] = len(sources)
                for row in page_shares:
                    exposures[str(row['share_id'])] = row
                for topic in topics:
                    examined[topic.topic_id] = topic
                coverage['scanned_topics'] += len(topics)
                coverage['scanned_pages'] += 1
                coverage['authorized_topics'] = len(allowed)
                cursor = str(page['next_cursor'] or '')
                if not page['has_more']:
                    break
                if metadata is None and (not cursor or not topics):
                    raise ValueError('candidate pagination failed to advance')
            # 阶段B1（WP3）：向量语义召回。只做"候选扩充 + 重排"两件事，
            # 授权照旧逐条复核；整段被 query_total_budget_seconds 夹住，
            # 任何失败都安静回到上面那套 A 的结果。
            baseline_ids = set(examined)
            semantic = await self._semantic_recall_stage(
                state=state, scope=scope, target=target, query_now=query_now,
                request_text=request_text, coverage=coverage, started=started,
                known_ids=baseline_ids, source_budget=max(0, int(max_sources) - len(sources)))
            recalled_sources: dict[str, Any] = {}
            recalled_shares: dict[str, Any] = {}
            recalled_topics: dict[str, Any] = {}
            recalled_view = sources
            semantic_scores: dict[str, float] = {}
            context_limit = min(2, size)
            if semantic is not None:
                semantic_scores = semantic['scores']
                recalled_sources = semantic['sources']
                recalled_shares = semantic['shares']
                recalled_topics = semantic['topics']
                context_limit = max(0, min(int(semantic['context_topic_limit']), size))
                if recalled_sources and semantic['topics']:
                    # 召回谈资的证据只喂给它自己：A 的授权看到的世界一个字都没变。
                    recalled_view = {**sources, **recalled_sources}
                    recalled_dream = _latest_dream_time(recalled_view, target)
                    added = 0
                    for topic_id, topic in semantic['topics'].items():
                        evidence = question_evidence(
                            topic, recalled_view, session_id=target, event_id=request_event_id,
                            text=request_text, now=query_now,
                            latest_dream_time=recalled_dream) if request_text else request_evidence
                        if authorize(topic, recalled_view,
                                     PolicyTarget(scope_id=scope, session_id=target),
                                     usage, evidence, now=query_now):
                            allowed[topic_id] = topic
                            added += 1
                    coverage['semantic']['added'] = added
                if semantic_scores:
                    # 真的用向量分数排过序了才改 ranking；否则 ranking 保持 A 的取值。
                    coverage['ranking'] = 'semantic_vector'
                    coverage['authorized_topics'] = len(allowed)
            latest_dream_time = max((float(row.get('occurred_at') or 0) for row in sources.values()
                if row.get('origin_session_id') == target and row.get('event_kind') == 'dream'
                and row.get('reality_kind') == 'fiction'), default=0.0) if coverage['status'] == 'complete' and metadata is None else 0.0
            for topic in examined.values():
                evidence = question_evidence(topic, sources, session_id=target, event_id=request_event_id,
                    text=request_text, now=query_now, latest_dream_time=latest_dream_time) if request_text else request_evidence
                if authorize(topic, sources, PolicyTarget(scope_id=scope, session_id=target), usage, evidence, now=query_now):
                    allowed[topic.topic_id] = topic
            coverage['authorized_topics'] = len(allowed)
            if usage in {'answer', 'reference'}:
                if reference_gate and usage == 'reference':
                    # T8-3 硬前置：没有语义分 = 不知道这件事跟对方这句话有没有关系，
                    # 这一轮就不许提旧事，更不许按时间/权重硬塞一条进来。
                    if not semantic_scores:
                        coverage['reference'] = {'status': 'blocked', 'reason': 'no_semantic'}
                        return result()
                    gated = [
                        topic for topic in allowed.values()
                        # T8-2 来源白名单：梦和手动条目不是"她经历过的谈资"。
                        # 只有真的被明确问到（``reference_gate`` 不来的 answer 路径）才另说。
                        if talk_source_ok(topic.source_kind)
                        and reference_ok(topic.importance, semantic_scores.get(topic.topic_id, 0.0))
                    ]
                    if not gated:
                        coverage['reference'] = {'status': 'blocked', 'reason': 'below_threshold'}
                        return result()
                    gated.sort(key=lambda topic: (
                        -semantic_scores.get(topic.topic_id, 0.0),
                        -_semantic_number(topic.importance), -_semantic_number(topic.updated_at),
                        topic.topic_id))
                    # 每轮最多 1 条 reference：旧事是接话的钩子，不是清单。
                    return result(Candidate(topic, ShareDecision(True, usage, topic.information_revision,
                        topic.topic_id, '权威许可应答'),
                        CandidateScore(total=semantic_scores.get(topic.topic_id, 0.0)))
                        for topic in gated[:1])
                if not semantic_scores:
                    # 语义没参与排序：与 A 逐字节相同（同样的切片、同样的顺序）。
                    return result(Candidate(topic, ShareDecision(True, usage, topic.information_revision,
                        topic.topic_id, '权威许可应答'), CandidateScore()) for topic in list(allowed.values())[:min(2, size)])
                # 重排口径（§10.6）：语义分降序 → 词法命中的在前 → 重要度/更新时间 → topic_id。
                # 末位带 topic_id 是为了同分稳定（两轮之间不会换位置）。
                reordered = sorted(allowed.values(), key=lambda topic: (
                    -semantic_scores.get(topic.topic_id, 0.0),
                    0 if topic.topic_id in baseline_ids else 1,
                    -_semantic_number(topic.importance), -_semantic_number(topic.updated_at),
                    topic.topic_id))
                return result(Candidate(topic, ShareDecision(True, usage, topic.information_revision,
                    topic.topic_id, '权威许可应答'), CandidateScore()) for topic in reordered[:context_limit])
            # T8-2 每日外发上限：今天主动说过的条数到顶了，这一轮一件都不给她。
            # 只数主动用途（introduce/progress/outcome）；问到才说的不算"外发"。
            daily_limit = self._topic_daily_share_limit()
            if daily_limit > 0 and await self.shared_today(now=query_now) >= daily_limit:
                self._log("debug", f"谈资今日外发已到上限（{daily_limit} 条），这一轮不提")
                return result()
            pool = TopicPool(lambda: query_now)
            # T8-2 来源白名单：主动提只说 event / chat / activity（梦、手动条目不算谈资）。
            pool.load_snapshot([topic.to_row() for topic in allowed.values()
                if talk_source_ok(topic.source_kind)])
            # 召回谈资的 share 行并进"说过没有"的账本；没有召回时就是原来那个 dict
            # （`is exposures`），行为与 A 完全相同。
            pool_exposures = {**exposures, **recalled_shares} if recalled_shares else exposures
            def topic_shares(topic_id):
                topic = allowed[topic_id]
                identities, rows = set(), []
                ids = {*topic.source_event_ids, topic.topic_id}
                for row in pool_exposures.values():
                    from ..experience import PROACTIVE_ACTS
                    if row.get('source_id') not in ids or row.get('communicative_act') not in PROACTIVE_ACTS:
                        continue
                    key = (row.get('operation_id') or row['share_id'], row.get('session_id'),
                        row.get('information_revision'), row.get('communicative_act'))
                    if key not in identities:
                        identities.add(key)
                        rows.append(row)
                return rows
            # 主动路径的语义加分走"默认关闭"的加法钩子：没有语义分时
            # `score_bonus_for=None` / 权重 0，:meth:`TopicPool.select_proactive`
            # 走今天那条分支，排序与 A 逐字节相同。
            semantic_bonus = (
                (lambda topic: semantic_scores.get(topic.topic_id, 0.0)) if semantic_scores else None)
            return result(pool.select_proactive(session_id=target, scope_id=scope, now=query_now,
                limit=size, shares_for=topic_shares,
                authorization_for=lambda topic: authorize(topic,
                    recalled_view if topic.topic_id in recalled_topics else sources,
                    PolicyTarget(scope_id=scope, session_id=target), usage, request_evidence, now=query_now),
                person_id=self._session_speaker_id(state, target),
                min_importance=(self._proactive_min_importance() if min_importance is None
                                else max(0.0, float(min_importance))),
                score_bonus_for=semantic_bonus,
                score_bonus_weight=SEMANTIC_SCORE_BONUS_WEIGHT if semantic_scores else 0.0))
        except Exception as exc:
            coverage.update(status='unavailable', reason='db_error', next_cursor='')
            self._log_throttled('warning', 'topics:authoritative', f'谈资权威查询失败，停止本轮候选：{exc}')
            return result()

    async def _note_topic_recall(self, session_id: str, usage: str, phase_id: str,
                                 query: Any) -> None:
        """把这一次召回的轨迹落到 kv，编辑器「最近召回」读它（每会话最多留 5 条）。

        纯观测：读不出、写不进、形状不对都只记一条限频日志，**绝不影响**这一轮的回复；
        ``session_id`` 空的时候连一次 IO 都不发。
        """

        target = str(session_id or '')
        if not target:
            return
        try:
            trace = query.get('recall_trace') if isinstance(query, Mapping) else None
            if not isinstance(trace, Mapping):
                return
            key = f'topic-recall:{target}'
            stored = await self.db.call('kv_get', key)
            records = stored.get('records') if isinstance(stored, Mapping) else None
            if not isinstance(records, list):
                records = []
            # 只留字典：老记录里的坏值不该被原样带回去（界面照着 records 画）
            records = [item for item in records if isinstance(item, Mapping)]
            now = self._now()
            record = {'at': now, 'usage': str(usage or ''), 'phase_id': str(phase_id or ''), **trace}
            await self.db.call('kv_set', key, {'session_id': target, 'updated_at': now,
                'records': [record, *records][:5]})
        except Exception as exc:
            self._log_throttled('warning', 'topics:recall-trace', f'谈资召回轨迹写不进去：{exc}')

    async def _enqueue_topic_index(self, topic: Topic, *, scope: str, facts: Any = ()) -> int:
        """把一条谈资幂等登记进索引队列，返回新入队条数。

        写入是 :class:`TopicIndexQueue` 的事，引擎只负责"登记的时候说一声"：
        没注入队列就是 0；出任何问题都只记限频日志，**绝不影响谈资登记本身**。
        """

        queue = self.topic_index_queue
        if queue is None:
            return 0
        try:
            rows = [{
                'topic_id': str(topic.topic_id),
                'information_revision': int(topic.information_revision or 1),
                'summary': str(topic.summary or ''),
                'facts': [str(item) for item in (facts or ())],
                'scope_id': str(scope or topic.scope_id or ''),
            }]
            return int(await queue.enqueue(rows) or 0)
        except Exception as exc:
            self._log_throttled('warning', 'topics:index', f'谈资索引入队失败：{exc}')
            return 0

    @staticmethod
    def _topic_index_facts(topic: Topic) -> list[str]:
        """从谈资细节里取关键事实（``details['facts']``；没有 / 形状不对就是空表）。

        索引文本（``core.embedding_index.index_text``）只吃"摘要 + 事实"，事实就存在
        ``details`` 里（素材登记那条路写在 ``merged['facts']``）。**只读不改写**：这里
        不做排序、不补摘要，配方是索引模块的事。
        """

        details = getattr(topic, 'details', None)
        if not isinstance(details, Mapping):
            return []
        raw = details.get('facts')
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, (list, tuple)):
            return []
        return [str(item) for item in raw if str(item or '').strip()]

    @classmethod
    def _topic_index_parts(cls, topic: Topic) -> tuple[str, tuple[str, ...]]:
        """这条谈资当前的索引文本原料 ``(summary, facts)``。

        "索引文本改没改"就是拿它比出来的：``information_revision`` 不动（``update_topic``
        的既定语义）时，它是判断要不要重算向量的**唯一**依据。
        """

        return str(getattr(topic, 'summary', '') or ''), tuple(cls._topic_index_facts(topic))

    @classmethod
    def _topic_index_rows(cls, topic: Topic) -> list[dict[str, Any]]:
        """一条谈资 → 索引作业原料（形状与 ``TopicIndexQueue.enqueue`` / ``refresh`` 对齐）。"""

        summary, facts = cls._topic_index_parts(topic)
        return [{
            'topic_id': str(topic.topic_id),
            'information_revision': int(topic.information_revision or 1),
            'summary': summary,
            'facts': list(facts),
            'scope_id': str(topic.scope_id or ''),
        }]

    async def _refresh_topic_index(self, topic: Topic) -> int:
        """让一条"索引文本已经改了"的谈资重算向量（``update_topic`` 的收尾）。

        与 :meth:`_enqueue_topic_index` 的区别只有队列那一侧走 ``refresh``：先把旧文本的
        队列行与过期版本的向量行清掉，再按新文本重新登记。**为什么非要有这一条**见
        ``core.embedding_index.TopicIndexQueue.refresh`` 的 docstring：改 summary 不动
        ``information_revision``，光靠 ``enqueue`` 的幂等分支永远拉不起旧行。

        没注入队列 / 未配置就是 0（判断在队列那边，这里一次宿主调用都不发）；出任何问题只
        记限频日志，**绝不影响谈资编辑本身**。
        """

        queue = self.topic_index_queue
        if queue is None:
            return 0
        try:
            return int(await queue.refresh(self._topic_index_rows(topic)) or 0)
        except Exception as exc:
            self._log_throttled('warning', 'topics:index', f'谈资索引重算失败：{exc}')
            return 0

    async def _drive_topic_index(self) -> dict[str, Any] | None:
        """驱动一批索引作业（由 :meth:`tick` 调用）；未配置 = 什么都不做。"""

        queue, runtime = self.topic_index_queue, self.embedding_runtime
        if queue is None or runtime is None:
            return None
        try:
            if not getattr(queue, 'configured', False):
                return None
        except Exception:
            return None
        retrieval = self._retrieval_config()
        batch_size = self._retrieval_int(retrieval, 'index_batch_size', 16, low=1, high=200)
        budget_seconds = self._retrieval_seconds(retrieval, 'index_batch_seconds', 30.0,
                                                 low=0.5, high=600.0)
        # 后台批量的单次超时**不能**沿用召回路径那个（0.8 秒）：云端一次调用 3.5~4.3 秒，
        # 沿用会让每一批都 provider_timeout，队列里的谈资永远出不来向量（真机踩过）
        timeout_seconds = self._retrieval_seconds(
            retrieval, 'index_request_timeout_seconds',
            _SEMANTIC_DEFAULT_INDEX_REQUEST_TIMEOUT_SECONDS, low=1.0, high=600.0)
        try:
            return await queue.run_batch(runtime, batch_size=batch_size,
                                         timeout_seconds=timeout_seconds,
                                         budget_seconds=budget_seconds)
        except Exception as exc:
            self._log_throttled('warning', 'topics:index', f'谈资索引批量失败：{exc}')
            return None

    def _config_index_queue_or_none(self) -> ConfigIndexQueue | None:
        """拿到整理队列（注入的优先，否则懒建一个）；**没有可用模型就回 ``None``**。

        返回 ``None`` 的三条判据（都在**任何库调用之前**）：

        1. 没有可用的整理模型（``consolidate_llm is None``）——这是"队列未配置"；
        2. 队列里没有 ``action_discovery`` 的处理器，或者它的两件回调没接上
           （``ready()`` 为假）；
        3. 懒建本身失败（库对象形状不对之类）。

        注入优先的理由：插件（``main.py``，A5）那边已经有一个同 kind 的队列，同一个
        库上跑两个处理器会让"谁在跑这一批"说不清。本模块只在**没有注入**时自己建一个
        （离线测试与"插件忘了接线"两种情形都能跑）。
        """

        try:
            if self.consolidate_llm is None:
                return None
        except Exception:
            return None
        queue = self.config_index_queue
        if queue is None:
            queue = self._config_index_queue_built
            if queue is None:
                try:
                    queue = ConfigIndexQueue(
                        self.db,
                        handlers=[self._config_index_handler()],
                        owner="engine",
                        batch_size=self.CONFIG_INDEX_BATCH_SIZE,
                        timeout_seconds=self.CONFIG_INDEX_TIMEOUT_SECONDS,
                        budget_seconds=self.CONFIG_INDEX_TICK_BUDGET_SECONDS,
                    )
                except Exception as exc:
                    self._log_throttled(
                        "debug", "config-index:build", f"整理队列建不出来：{exc}"
                    )
                    return None
                self._config_index_queue_built = queue
        try:
            handler = getattr(queue, "handlers", {}).get(self.CONFIG_INDEX_KIND)
            if handler is None:
                queue.register(self._config_index_handler())
                handler = getattr(queue, "handlers", {}).get(self.CONFIG_INDEX_KIND)
            if handler is None or not handler.ready():
                return None
        except Exception:
            return None
        return queue

    def _config_index_handler(self) -> ConfigIndexHandler:
        """``action_discovery`` 处理器：指纹、输入、生成、人工锁全在这处**声明**。

        ``model_slot`` 固定 ``"consolidate"``：A 流的口径是**不新增供应商配置项**
        （设计 §11.4），整理用的是既有的打杂 / 睡眠整理模型。
        """

        return ConfigIndexHandler(
            kind=self.CONFIG_INDEX_KIND,
            input_fields=tuple(DISCOVERY_INPUT_FIELDS),
            allowed_fields=tuple(DISCOVERY_ALLOWED_FIELDS),
            generator_version=str(DISCOVERY_GENERATOR_VERSION),
            model_slot="consolidate",
            build_input=self._config_index_input,
            generate=self._generate_action_discovery,
            parse_result=self._parse_action_discovery,
            current_fingerprint=self._config_index_fingerprint,
            locked_fields=self._config_index_locked_fields,
        )

    def config_index_target(self, target_id: Any) -> Any:
        """把队列行的 ``target_id`` 还原成**当前世界**里的动作定义（认不出回 ``None``）。

        队列行的目标是**裸动作 id**（A5 保存入口就是这么写的），也允许是 A2 的完整
        身份文本（``core::say`` / ``ext:某扩展::hug``）——本模块自己入队时用后者，
        插件那边用前者，两种都要认。
        """

        key = str(target_id or "").strip()
        if not key:
            return None
        if "::" in key:
            _, _, key = key.rpartition("::")
        if not key:
            return None
        try:
            definition = self.world.action_map().get(key)
        except Exception:
            return None
        if definition is None or not bool(getattr(definition, "enabled", True)):
            return None
        return definition

    def _config_index_payload(self, target_id: str) -> dict[str, Any] | None:
        """这条动作的**原始配置 dict**（入队与处理两侧必须同源，否则每一条都会过期）。

        为什么非要原始 dict、不能拿 ``ActionDef.model_dump()``：输入指纹只收**在载荷里
        出现过的**白名单字段（``action_discovery.pick_input_fields`` 的口径）。原始配置
        里没写 ``tool_names`` 的动作，dump 出来会多一个 ``tool_names: []`` —— 同一份配置
        两边的指纹就**必然不同**，于是每一行作业在"重算指纹"那一步被判 ``stale``，
        后台整理永远出不来结果（离线联调时真踩到了）。入队侧（A5 的保存入口）用的是
        原始 dict，所以这里也必须用原始 dict。

        顺序：world.json 里的那条 → 扩展宿主注册的那条（扩展动作不进 world.json）
        → 兜底用校验后的 dump（形状可能对不上，宁可让它过期也不误写）。

        目标已经不在 / 停用了回 ``None``（队列据此把作业作废，**不调模型**）。
        """

        definition = self.config_index_target(target_id)
        if definition is None:
            return None
        key = str(target_id or "").strip()
        if "::" in key:
            _, _, key = key.rpartition("::")
        try:
            for item in list((self.store.raw_world() or {}).get("actions") or ()):
                if isinstance(item, dict) and str(item.get("id") or "") == key:
                    return dict(item)
        except Exception:
            pass
        try:
            host = getattr(self, "extensions", None)
            for item in list((host.actions() if host is not None else []) or ()):
                if isinstance(item, dict) and str(item.get("id") or "") == key:
                    return dict(item)
        except Exception:
            pass
        try:
            dumped = definition.model_dump(mode="json")
        except Exception:
            return None
        return dumped if isinstance(dumped, dict) else None

    def _config_index_input(self, target_id: str) -> dict[str, Any] | None:
        """:meth:`_config_index_payload` 的队列入口（语义一致，名字对齐 ``build_input``）。"""

        return self._config_index_payload(target_id)

    def _config_index_fingerprint(self, target_id: str) -> str:
        """这条动作现在的权威输入指纹（排队期间又改过 → 队列把迟到结果丢掉）。

        **必须用与 :meth:`_config_index_payload` 同一份载荷算**：拿校验后的
        ``ActionDef`` 去算会多出几个默认字段，于是与队列行里那个指纹永远对不上，
        每一行都会被判过期（同一个坑的第二处，见前一个方法的 docstring）。
        """

        payload = self._config_index_payload(target_id)
        if not payload:
            return ""
        try:
            return str(discovery_input_hash(payload) or "")
        except Exception:
            return ""

    def _config_index_locked_fields(self, target_id: str) -> tuple[str, ...]:
        """人工锁住的字段（交给队列**早点扣掉**，不必等落配置才发现写不进去）。"""

        definition = self.config_index_target(target_id)
        if definition is None:
            return ()
        picked: list[str] = []
        for field in DISCOVERY_LOCKABLE_FIELDS:
            try:
                if discovery_field_locked(definition, field):
                    picked.append(str(field))
            except Exception:
                continue
        return tuple(picked)

    async def _generate_action_discovery(
        self, payload: dict[str, Any], *, kind: str, target_id: str, model_slot: str
    ) -> dict[str, Any] | None:
        """调整理模型写简述（**不新增供应商**：复用 ``consolidate_llm`` 那个槽位）。

        坏输出（空回复、不是 JSON、字段全越权）一律回 ``None`` → 队列按"一次失败"记账
        并退避重试；**绝不抛**（队列自己也有兜底，这里再兜一层是为了让失败原因更具体）。
        """

        channel = self.consolidate_llm
        if channel is None:
            return None
        try:
            system, prompt = self._action_discovery_prompt(payload)
        except Exception:
            return None
        try:
            reply = await channel.generate(
                session_id="",
                system_prompt=system,
                prompt=prompt,
                temperature=0.4,
            )
        except Exception as exc:
            self._log("debug", f"动作说明整理调用失败：{exc}")
            return None
        text = str(getattr(reply, "text", "") or "")
        if not getattr(reply, "ok", False) or not text.strip():
            return None
        return self._parse_action_discovery(text)

    @staticmethod
    def _action_discovery_prompt(payload: dict[str, Any]) -> tuple[str, str]:
        """给整理模型的两段话（纯字符串；只含白名单字段，**绝不含密钥**）。

        代码先把**硬约束**（地点 / 工具 / 指令 / 时长 / 状态槽…）算出来交给它，模型
        只负责写成人话——不许它自己发明限制，也不许它改写权威条件（设计 §4/§6）。
        """

        body = payload if isinstance(payload, dict) else {}
        constraints: list[str] = []
        try:
            constraints = list(discovery_system_constraints(body) or ())
        except Exception:
            constraints = []
        system = (
            "你在给一个虚拟世界角色的动作清单写简述。只输出一个 JSON 对象，不要解释。\n"
            "字段：summary（一句话，不超过 40 字，说明这个动作是做什么的）、"
            "when_to_use（什么时候用得上，一句话）、"
            "key_constraints（字符串数组，最多 3 条，只能把给定的硬约束写成人话）、"
            "tags（字符串数组，最多 4 个短词）、"
            "detail_policy（只能是 auto / always / on_demand 三选一）。\n"
            "禁止编造硬约束里没有的限制；不许把限制写反；拿不准就少写。"
        )
        lines = [
            f"动作 id：{body.get('id') or ''}",
            f"名字：{body.get('name') or ''}",
        ]
        desc = " ".join(str(body.get("description") or "").split())
        if desc:
            lines.append(f"完整说明：{desc[:600]}")
        if constraints:
            lines.append("硬约束（只能照这些写，不能加别的）：" + "；".join(constraints[:8]))
        others = {
            key: body.get(key)
            for key in ("category", "llm_level", "scope", "target_type", "duration")
            if body.get(key) not in (None, "", [], {})
        }
        if others:
            lines.append("其它字段：" + json.dumps(others, ensure_ascii=False))
        return system, "\n".join(lines)

    @staticmethod
    def _parse_action_discovery(text: Any) -> dict[str, Any] | None:
        """模型原话（或已经解析好的 dict）→ 派生字段 dict（只留允许回写的键）。

        为什么两种输入都要认：``ConfigIndexQueue`` 在 ``generate`` 返回之后**无条件**
        再调一次 ``parse_result``（那是给"模型原话"留的钩子）。于是 ``generate`` 已经
        返回 dict 时，这里再把它 ``str()`` 一遍就会去解析一段 Python repr（单引号），
        解析失败 → 结果被当成空的 → 队列记一次 ``empty_result``（联调时真踩到）。
        所以 dict 直接过滤键，字符串才走 JSON 解析。

        越权字段（``description`` / ``template`` / 任何管理元数据）在这里就被丢掉，
        再由队列的 :func:`filter_allowed_fields` 把第二道关；**空结果回 ``None``**
        （那是"这次没写出来"，该算一次失败，而不是静默落一条空结果）。
        """

        if isinstance(text, Mapping):
            picked = {
                str(key): value
                for key, value in text.items()
                if str(key) in DISCOVERY_ALLOWED_FIELDS
            }
            return picked or None
        raw = str(text or "").strip()
        if not raw:
            return None
        try:
            parsed = extract_json_object(raw)
        except Exception:
            parsed = None
        if not isinstance(parsed, dict):
            return None
        picked = {
            str(key): value
            for key, value in parsed.items()
            if str(key) in DISCOVERY_ALLOWED_FIELDS
        }
        return picked or None

    async def _apply_config_index_result(self, row: Any) -> bool:
        """把一条 ``ready`` 的整理结果落进世界配置（``apply_ready`` 的回调）。

        三条硬要求：

        1. **只走 A3 的写入口**（``apply_derived``）：它按白名单回写、**人工锁住的字段
           一个字都不动**，冲突在 :class:`DiscoveryWriteResult` 里如实回报；
        2. **写盘走既有的原子写**（``ConfigStore.save_world``），不自己拼 JSON；派生
           信息不是用户数据，所以**不留历史快照**（``snapshot=False``）——否则后台每
           整理几条就吃掉一个历史位；
        3. **回写目标必须还在**：行还在、动作被删了就当"没什么可落的"（回 ``True``
           让它翻成 done，免得同一行每拍重试到永远）。

        任何异常都只记日志并回 ``False``（这一行留到下一拍再试），**绝不抛**给 tick。
        """

        if not isinstance(row, Mapping):
            return False
        if str(row.get("kind") or "") != self.CONFIG_INDEX_KIND:
            return False
        target_id = str(row.get("target_id") or "")
        try:
            payload = json.loads(str(row.get("result_json") or "{}"))
        except Exception:
            payload = {}
        if not isinstance(payload, dict) or not payload:
            return True
        try:
            raw = self.store.raw_world()
        except Exception as exc:
            self._log("debug", f"动作说明回写：世界配置读不出来（{exc}）")
            return False
        items = raw.get("actions")
        if not isinstance(items, list):
            return True
        wanted = target_id
        if "::" in wanted:
            _, _, wanted = wanted.rpartition("::")
        target = None
        for item in items:
            if isinstance(item, dict) and str(item.get("id") or "") == wanted:
                target = item
                break
        if target is None:
            # 动作已经被删掉了：没什么可落的，别让这一行永远卡在 ready（每拍重试）
            self._log(
                "debug", f"动作说明回写：动作「{wanted}」已经不在了，这一条跳过"
            )
            return True
        # **副作用之前先核对这条结果还配不配用**（`apply_ready` 是先调再用库确认的，
        # 所以"排队 → 认领 → 落配置"中间用户改了动作时，必须在这里挡住）：
        # 用与队列行**同源**的原始 dict 指纹比，对不上就是这个结果已经过期——
        # 丢掉它、让新的那条作业去写；绝不能让旧简述顶上新定义（还会被盖上"当前"的戳）。
        job_hash = str(row.get("input_hash") or "")
        try:
            current_hash = self._config_index_fingerprint(wanted)
        except Exception:
            current_hash = ""
        if job_hash and current_hash and job_hash != current_hash:
            self._log(
                "debug",
                f"动作说明回写：动作「{wanted}」在排队期间改过（{job_hash[:8]} → "
                f"{current_hash[:8]}），这条结果丢弃",
            )
            return True
        try:
            written = apply_action_discovery(
                target,
                payload,
                # ⚠️ 这里刻意**不直接用**队列行里的指纹：队列那一侧的指纹是拿**原始配置
                # dict** 算的（入队侧与处理侧必须同源，见 `_config_index_payload`），
                # 而 ``discovery.input_hash`` 是 A3 的"出处"字段——`build_view` /
                # `needs_refresh` 读它时手里是**校验后的 ActionDef**，算出来是另一个值。
                # 两个形状对不上，写进去的简述会被视图判成"已过期"，索引里永远只显示
                # "简述需要展开"（离线联调实测踩到）。所以落盘这一侧按 A3 的口径算。
                input_hash=self._discovery_view_hash(wanted)
                or str(row.get("input_hash") or ""),
                source_revision=str(row.get("source_revision") or ""),
                generator_version=str(DISCOVERY_GENERATOR_VERSION),
                now=self._now(),
            )
        except Exception as exc:
            self._log("debug", f"动作说明合并失败（{wanted}）：{exc}")
            return False
        for line in written.conflicts:
            self._log("debug", f"动作说明整理冲突（{wanted}）：{line}")
        if not written.applied or not written.written:
            # 字段全被人工锁住 / 值洗不出来：没有变化就不写盘（别制造无意义的写）
            if payload and not written.written:
                self._log(
                    "debug",
                    f"动作说明没有可写的字段（{wanted}）："
                    f"人工锁 {list(written.skipped_locked)}，被拒 {list(written.rejected)}",
                )
            return False
        try:
            self.store.save_world(raw, snapshot=False, reason="后台整理动作说明")
        except Exception as exc:
            self._log("debug", f"动作说明落盘失败（{wanted}）：{exc}")
            return False
        self._log(
            "debug",
            f"动作说明已更新（{wanted}）：{len(written.written)} 个字段 "
            f"({'、'.join(written.written)})",
        )
        return True

    def _discovery_view_hash(self, action_id: Any) -> str:
        """A3 读那一侧会算出来的输入指纹（拿**校验后的定义**算；认不出回空串）。

        为什么要单独一个方法：同一个动作有两种载荷形状——**原始配置 dict**（world.json
        里那一份，队列指纹用它）与**校验后的 ``ActionDef``**（A3 的视图用 ``model_dump``
        那一份）。``pick_input_fields`` 只收"载荷里出现过的字段"，于是两个形状算出来的
        指纹**必然不同**。落盘给人看的 ``discovery.input_hash`` 必须按后者算，否则
        视图每次都判它过期。
        """

        key = str(action_id or "").strip()
        if "::" in key:
            _, _, key = key.rpartition("::")
        if not key:
            return ""
        try:
            definition = self.world.action_map().get(key)
        except Exception:
            return ""
        if definition is None:
            return ""
        try:
            return str(discovery_input_hash(definition) or "")
        except Exception:
            return ""

    async def _drive_config_index(self) -> dict[str, Any] | None:
        """驱动一批配置整理作业（由 :meth:`tick` 调用）；未配置 = 一次库调用都不发。

        流程：**重启恢复一次**（``recover``）→ 认领并生成一批 → 把 ``ready`` 的结果
        落进配置 → 有变化就重新加载配置（这样同一拍之后的提示词立刻用上新说明）。

        每一步都只降级：失败写 :attr:`_config_index_debug` 与限频日志，**不影响这一拍**。
        """

        queue = self._config_index_queue_or_none()
        if queue is None:
            return None
        outcome: dict[str, Any] = {"kind": self.CONFIG_INDEX_KIND}
        if not self._config_index_recovered:
            self._config_index_recovered = True
            try:
                outcome["recovered"] = int(
                    await asyncio.wait_for(
                        queue.recover(force=True, kind=self.CONFIG_INDEX_KIND),
                        timeout=self.CONFIG_INDEX_TICK_BUDGET_SECONDS,
                    )
                    or 0
                )
            except Exception as exc:
                outcome["recovered"] = 0
                self._log_throttled("debug", "config-index:recover", f"整理队列恢复失败：{exc}")
        try:
            batch = await asyncio.wait_for(
                queue.run_batch(kind=self.CONFIG_INDEX_KIND),
                timeout=self.CONFIG_INDEX_TICK_BUDGET_SECONDS,
            )
        except Exception as exc:
            self._log_throttled("warning", "config-index:batch", f"整理批量失败：{exc}")
            self._config_index_debug = {"error": f"整理批量失败：{exc}"}
            return outcome
        outcome["batch"] = batch
        applied: dict[str, Any] = {"applied": 0, "skipped": 0, "failed": 0, "errors": []}
        try:
            applied = await asyncio.wait_for(
                queue.apply_ready(self._apply_config_index_result, kind=self.CONFIG_INDEX_KIND),
                timeout=self.CONFIG_INDEX_TICK_BUDGET_SECONDS,
            )
        except Exception as exc:
            self._log_throttled("warning", "config-index:apply", f"整理结果落配置失败：{exc}")
        outcome["applied"] = applied
        if int(applied.get("applied") or 0) > 0:
            # 派生信息刚落进世界配置：重新加载一次，让这一拍之后的提示词用上新说明
            try:
                self.reload_config()
            except Exception as exc:
                self._log_throttled("warning", "config-index:reload", f"整理后热加载失败：{exc}")
        self._config_index_debug = {
            "kind": self.CONFIG_INDEX_KIND,
            "configured": True,
            "recovered": int(outcome.get("recovered") or 0),
            "batch": {
                key: batch.get(key)
                for key in (
                    "scanned",
                    "leased",
                    "ready",
                    "stale",
                    "cancelled",
                    "failed",
                    "permanent_failures",
                    "skipped",
                    "lease_lost",
                    "stopped",
                    "last_error",
                )
            }
            if isinstance(batch, Mapping)
            else {},
            "applied": dict(applied) if isinstance(applied, Mapping) else {},
            "pending": 0,
            "dropped_fields": list(getattr(queue, "dropped_fields", ()) or ()),
            "last_error": str(getattr(queue, "last_error", "") or ""),
            "error": "",
        }
        return outcome

    def config_index_debug(self) -> dict[str, Any]:
        """最近一次整理批次的账（**只读副本**；调试输出 / 页面直接用，绝不抛）。"""

        try:
            return json.loads(json.dumps(self._config_index_debug or {}, ensure_ascii=False))
        except Exception:
            return {}

    def actions_needing_tidy(self) -> list[dict[str, Any]]:
        """哪些**启用的**动作还缺简述（或简述过期了）。纯读，坏输入回空表。

        判据只有一处：``action_discovery.needs_refresh``——和页面上"待整理"那个数字、
        保存时的入队判据完全相同。**自己另写一套判断**是这类功能最容易出的错：
        页面说"全整理好了"，后台又觉得有没整理的，来回排。
        """

        picked: list[dict[str, Any]] = []
        try:
            views = dict(self.world.action_map() or {})
        except Exception:
            return picked
        for action_id, view in views.items():
            if not bool(getattr(view, "enabled", True)):
                continue
            try:
                needs = discovery_needs_refresh(
                    view, generator_version=DISCOVERY_GENERATOR_VERSION
                )
            except Exception:
                needs = True
            if not needs:
                continue
            try:
                discovery = str(getattr(discovery_derived(view), "status", "") or "")
            except Exception:
                discovery = ""
            picked.append(
                {
                    "id": str(action_id),
                    "name": str(getattr(view, "name", "") or ""),
                    "status": discovery or "missing",
                }
            )
        return picked

    async def _any_session_sleeping(self) -> bool:
        """她这会儿是不是睡着（任一被推进的会话睡着就算）。"""

        for session_id in self.tick_session_ids():
            try:
                async with self.session_state(session_id) as state:
                    if bool(getattr(state, "is_sleeping", False)):
                        return True
            except Exception:
                continue
        return False

    async def auto_tidy_actions(self, *, now: float = 0.0, force: bool = False) -> dict[str, Any]:
        """睡着时自动把缺简述的动作排进整理队列；全都整理过就一次模型都不用调。

        为什么放在引擎里、由 ``tick`` 驱动：整理队列只有被驱动才会跑
        （见 :meth:`_drive_config_index`），而"该整理了"这件事不能指望用户去点按钮。
        睡眠那档每 5 分钟看一次、醒着每小时看一次——扫描本身是纯内存判断，一分钱不花；
        真排进队列的只有还缺简述的那几条。

        ``force=True``：立刻扫一次（页面"立即整理一次"、调试命令用）。
        """

        stamp = float(now or self._now())
        outcome: dict[str, Any] = {
            "ok": True,
            "at": stamp,
            "sleeping": False,
            "checked": 0,
            "missing": 0,
            "queued": 0,
            "skipped": "",
            "note": "",
        }
        if not bool(getattr(self, "auto_tidy_enabled", True)):
            outcome["skipped"] = "off"
            outcome["note"] = "自动整理被关掉了（只在页面上手动整理）"
            self._auto_tidy_debug = dict(outcome)
            return outcome
        queue = self._config_index_queue_or_none()
        if queue is None:
            outcome["skipped"] = "no_model"
            outcome["note"] = "没有可用的整理模型（没配打杂/睡眠整理模型），自动整理不开工"
            self._auto_tidy_debug = dict(outcome)
            return outcome
        gap = self.AUTO_TIDY_SLEEP_SECONDS
        if not force and self._auto_tidy_last and stamp - self._auto_tidy_last < gap:
            outcome["skipped"] = "not_due"
            return outcome
        sleeping = await self._any_session_sleeping()
        outcome["sleeping"] = sleeping
        gap = self.AUTO_TIDY_SLEEP_SECONDS if sleeping else self.AUTO_TIDY_AWAKE_SECONDS
        if not force and self._auto_tidy_last and stamp - self._auto_tidy_last < gap:
            outcome["skipped"] = "not_due"
            return outcome
        # 扩展提供的动作写不回源文件（只读）：不排，别白花一次模型钱
        readonly_ids: set[str] = set()
        try:
            host = getattr(self, "extensions", None)
            for item in list((host.actions() if host is not None else []) or ()):
                if isinstance(item, dict) and item.get("id"):
                    readonly_ids.add(str(item["id"]))
        except Exception:
            readonly_ids = set()
        try:
            raw_ids = {
                str(item.get("id"))
                for item in list((self.store.raw_world() or {}).get("actions") or ())
                if isinstance(item, dict) and item.get("id")
            }
        except Exception:
            raw_ids = set()
        needing = self.actions_needing_tidy()
        blocked = [item for item in needing if item["id"] in (readonly_ids - raw_ids)]
        wanted = [item for item in needing if item["id"] not in (readonly_ids - raw_ids)]
        self._auto_tidy_last = stamp
        outcome["checked"] = len(needing)
        outcome["missing"] = len(wanted)
        outcome["readonly"] = len(blocked)
        if not wanted:
            if blocked:
                # 扩展提供的动作写不回源文件（整理结果落在派生信息里、重启就没了），
                # 排进队列只会白花一次模型钱，所以自动整理不碰它们——但要说清，
                # 别让人以为"还有 25 个没整理好、它怎么不管"。
                outcome["note"] = (
                    f"剩下的 {len(blocked)} 个都是扩展提供的动作（源文件写不回去），"
                    "自动整理不会碰它们"
                )
            else:
                outcome["note"] = "所有动作都有简述了，这一轮什么都不用做"
            self._auto_tidy_debug = dict(outcome)
            return outcome
        for item in wanted[: self.AUTO_TIDY_MAX_PER_PASS]:
            payload = self._config_index_payload(item["id"])
            if not payload:
                continue
            try:
                queued = await queue.enqueue(
                    self.CONFIG_INDEX_KIND,
                    item["id"],
                    payload=payload,
                    source_revision=str(payload.get("source_revision") or ""),
                )
            except Exception as exc:
                self._log_throttled("debug", "auto-tidy:enqueue", f"自动整理入队失败：{exc}")
                continue
            if queued:
                outcome["queued"] = int(outcome["queued"]) + 1
        if outcome["queued"]:
            outcome["note"] = (
                f"排了 {outcome['queued']} 个动作进整理队列"
                f"（还剩 {max(0, int(outcome['missing']) - int(outcome['queued']))} 个下次再排）"
            )
            self._log("debug", f"自动整理动作简述：{outcome['note']}")
        else:
            outcome["note"] = f"有 {outcome['missing']} 个动作缺简述，但都已经在队列里了"
        self._auto_tidy_debug = dict(outcome)
        return outcome

    def auto_tidy_section(self) -> dict[str, Any]:
        """自动整理的当前状态（页面读它：什么时候扫的、扫出几条、下次什么时候）。"""

        debug = dict(self._auto_tidy_debug or {})
        at = float(debug.get("at") or 0.0)
        sleeping = bool(debug.get("sleeping"))
        gap = self.AUTO_TIDY_SLEEP_SECONDS if sleeping else self.AUTO_TIDY_AWAKE_SECONDS
        return {
            "enabled": bool(getattr(self, "auto_tidy_enabled", True))
            and self._config_index_queue_or_none() is not None,
            "sleep_seconds": self.AUTO_TIDY_SLEEP_SECONDS,
            "awake_seconds": self.AUTO_TIDY_AWAKE_SECONDS,
            "last_at": at,
            "last_age": max(0.0, self._now() - at) if at else -1.0,
            "next_in": max(0.0, at + gap - self._now()) if at else 0.0,
            "sleeping": sleeping,
            "checked": int(debug.get("checked") or 0),
            "missing": int(debug.get("missing") or 0),
            "readonly": int(debug.get("readonly") or 0),
            "queued": int(debug.get("queued") or 0),
            "skipped": str(debug.get("skipped") or ""),
            "note": str(debug.get("note") or ""),
        }

    def _retrieval_config(self) -> Any:
        """``world.topics.retrieval``（配置对象或原始 dict）；没有就是 ``None``。"""

        return getattr(getattr(self.world, 'topics', None), 'retrieval', None)

    @staticmethod
    def _retrieval_knob(source: Any, name: str, default: Any) -> Any:
        """从配置对象/dict 里取一个旋钮；取不到就是 ``default``。"""

        if source is None:
            return default
        value = getattr(source, name, None)
        if value is None and isinstance(source, Mapping):
            value = source.get(name)
        return default if value is None else value

    @classmethod
    def _retrieval_int(cls, source: Any, name: str, default: int, *, low: int = 0,
                       high: int = 1000) -> int:
        """取一个整数旋钮并夹到 ``[low, high]``；坏值回默认（配置写错不该炸）。"""

        value = cls._retrieval_knob(source, name, default)
        if isinstance(value, bool):
            return default
        try:
            number = int(value)
        except (TypeError, ValueError):
            return default
        return max(low, min(high, number))

    @classmethod
    def _retrieval_seconds(cls, source: Any, name: str, default: float, *,
                           low: float = _SEMANTIC_QUERY_MIN_BUDGET_SECONDS,
                           high: float = 60.0) -> float:
        """取一个秒数旋钮：非正数/NaN/Inf 回默认，其余夹到 ``[low, high]``。"""

        import math
        value = cls._retrieval_knob(source, name, default)
        if isinstance(value, bool):
            return default
        try:
            number = float(value)
        except (TypeError, ValueError):
            return default
        if not math.isfinite(number) or number <= 0:
            return default
        return max(low, min(high, number))

    def _prefetch_settings(self) -> tuple[bool, float, float]:
        """``(开关, 两次预热最小间隔秒, 查询向量有效期秒)``；坏值一律回默认。"""

        retrieval = self._retrieval_config()
        enabled = bool(self._retrieval_knob(retrieval, 'prefetch_enabled', True))
        interval = self._retrieval_seconds(
            retrieval, 'prefetch_interval_seconds', DEFAULT_PREFETCH_INTERVAL_SECONDS,
            low=5.0, high=3600.0)
        ttl = self._retrieval_seconds(
            retrieval, 'prefetch_ttl_seconds', DEFAULT_PREFETCH_TTL_SECONDS,
            low=5.0, high=86400.0)
        return enabled, interval, ttl

    @staticmethod
    def _semantic_query_turns(items: Any, target: str) -> list[dict[str, str]]:
        """最近 8 条里属于这个会话、有文本的轮次（由旧到新）。

        与 :meth:`_semantic_recall_stage` **共用同一份规则**：预热算出来的文本必须和
        回话时算出来的逐字相同，否则缓存键对不上、永远不命中。她的轮次保留 role
        （`topic_query_text` 只认用户轮次）。
        """

        turns: list[dict[str, str]] = []
        for item in list(items or ())[-8:]:
            if not isinstance(item, Mapping):
                continue
            origin = str(item.get('origin') or '')
            if origin and target and origin != target:
                continue
            body = str(item.get('text') or '')
            if not body.strip():
                continue
            turns.append({'role': 'assistant' if item.get('is_self') else 'user', 'text': body})
        return turns

    @staticmethod
    def _semantic_query_text(request_text: str, turns: Any) -> str:
        """这一轮用于向量化的查询文本；坏值一律当没有（安静回退 A）。"""

        from ..topic_query import topic_query_text
        try:
            return str(topic_query_text(current_user_text=request_text,
                                        recent_turns=turns) or '').strip()
        except Exception:
            return ''

    @staticmethod
    def _semantic_cache_key(text: str, *, provider_id: str, fingerprint: str) -> str:
        """查询文本 → 缓存键（含配方版本与 provider / 空间指纹）；坏值回空串。"""

        from ..topic_query import query_cache_key
        try:
            return str(query_cache_key(text, provider_id=provider_id,
                                       space_fingerprint=fingerprint) or '')
        except Exception:
            return ''

    def _memory_semantic_ready(self) -> bool:
        """嵌入通道可用吗：没注入 runtime 或队列未配置 → 不可用（一次宿主调用都不发）。"""

        runtime, queue = self.embedding_runtime, self.topic_index_queue
        if runtime is None or queue is None:
            return False
        try:
            return bool(getattr(queue, "configured", False))
        except Exception:
            return False

    def _memory_semantic_pool(self, limit: int) -> int:
        """要取多少条候选：语义通道关着时就是 ``limit``（不多取一条）。"""

        try:
            wanted = max(1, int(limit))
        except (TypeError, ValueError):
            wanted = 5
        if not self._memory_semantic_ready():
            return wanted
        return min(self.MEMORY_SEMANTIC_POOL_LIMIT, wanted * self.MEMORY_SEMANTIC_POOL_FACTOR)

    def _memory_vector_scope(self) -> tuple[str, str, str]:
        """当前向量空间的三元组 ``(provider_id, space_fingerprint, recipe)``。

        任何一个空着就说明"这个空间没法被指认"：缓存一律不用（免得拿别的模型的向量
        去算相似度），但仍然可以现算现比——现算的向量和查询向量是同一次请求出来的，
        天然同空间。
        """

        runtime, queue = self.embedding_runtime, self.topic_index_queue
        provider = str(
            getattr(queue, "provider_id", "") or getattr(runtime, "provider_id", "") or ""
        )
        space = getattr(queue, "space", None)
        fingerprint = str(getattr(space, "fingerprint", "") or "")
        return provider, fingerprint, str(getattr(self, "MEMORY_VECTOR_RECIPE", "mem-v1"))

    def _memory_vector_text(self, item: Any) -> str:
        """一条记忆送去向量化的文本：要点 + 80 字以内的原话（换个说法也认得出的关键）。"""

        content = str(getattr(item, "content", "") or "").strip()
        context = str(getattr(item, "context", "") or "").strip()[:80]
        return f"{content}｜{context}" if context else content

    @staticmethod
    def _memory_text_hash(text: str) -> str:
        """向量化文本的短指纹：文本一改，缓存自然失效，不用手动失效。"""

        return _memory_text_hash(text)

    async def _memory_db_call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """调数据库方法：``AsyncDatabase`` 走 ``await .call(name, …)``，同步库直接调。

        宿主给的 ``self.db`` 是 ``AsyncDatabase``——它**没有**把 ``query_memories`` /
        ``list_memory_vectors_for`` 一个个代理成属性，直接 ``db.xxx()`` 会 AttributeError
        （表现为「预热：读记忆失败：'AsyncDatabase' object has no attribute 'query_memories'」）。
        这里一次收口：有 ``call`` 就走 ``call``；没有（同步 ``Database``、测试里的假库）
        就按普通方法调，返回 awaitable 时也 await 掉。
        """

        db = getattr(self, "db", None)
        if db is None:
            return None
        caller = getattr(db, "call", None)
        if callable(caller):
            return await caller(name, *args, **kwargs)
        func = getattr(db, name, None)
        if not callable(func):
            return None
        result = func(*args, **kwargs)
        if inspect.isawaitable(result):
            return await result
        return result

    async def _memory_vectors_cached(
        self, memory_ids: list[int], provider: str, fingerprint: str
    ) -> dict[int, tuple[str, list[float]]]:
        """从 memory_vectors 读缓存：只取"当前空间 + 当前配方"的行 → ``{id: (指纹, 向量)}``。

        任何异常（没接 db、表还没建、坏的 BLOB）都当作"没有缓存"，绝不让召回失败。
        """

        db = getattr(self, "db", None)
        if db is None or not provider or not fingerprint or not memory_ids:
            return {}
        try:
            from ..db import unpack_vector

            rows = await self._memory_db_call(
                "list_memory_vectors_for",
                memory_ids,
                provider_id=provider,
                space_fingerprint=fingerprint,
                recipe_version=str(getattr(self, "MEMORY_VECTOR_RECIPE", "mem-v1")),
            )
            out: dict[int, tuple[str, list[float]]] = {}
            for row in rows or []:
                if str(row.get("status") or "") not in ("", "ready"):
                    continue
                try:
                    out[int(row["memory_id"])] = (
                        str(row.get("text_hash") or ""),
                        unpack_vector(row["vector"]),
                    )
                except Exception:
                    continue
            return out
        except Exception as exc:
            self._log_throttled("debug", "memory:vectors", f"读记忆向量缓存失败（忽略）：{exc}")
            return {}

    async def _memory_vectors_store(
        self,
        items: list[tuple[Any, list[float]]],
        provider: str,
        fingerprint: str,
    ) -> bool:
        """把刚算出来的向量写回 memory_vectors：True = 这批全部落下。

        召回侧不看返回值（缓存写不进去只影响下次，不该影响这一轮）；
        预热侧要看——否则"表不存在/写失败"会静默变成"预热成功"。
        """

        db = getattr(self, "db", None)
        if db is None or not provider or not fingerprint or not items:
            return False
        try:
            for item, vector in items:
                await self._memory_db_call(
                    "upsert_memory_vector",
                    memory_id=int(getattr(item, "id", 0) or 0),
                    memory_revision=int(getattr(item, "revision", 0) or 0),
                    provider_id=provider,
                    recipe_version=self._memory_vector_scope()[2] if hasattr(self, "_memory_vector_scope") else "mem-v1",
                    space_fingerprint=fingerprint,
                    dim=len(vector),
                    text_hash=_memory_text_hash(self._memory_vector_text(item)),
                    vector=vector,
                )
        except Exception as exc:
            self._log_throttled("debug", "memory:vectors", f"写记忆向量缓存失败（忽略）：{exc}")
            return False
        return True

    async def _semantic_memory_rerank(
        self,
        memories: list[Any],
        *,
        query: str,
        limit: int,
    ) -> list[Any]:
        """两路召回融合（RRF）：地点/字面/时间那一路 + 全库语义那一路。

        ``memories`` 进来时已经是 recall 排好序的候选（硬过滤在前：会话组、人格、地点、
        超期由 ``recall`` 自己决定，这里只做"这 N 条谁先谁后"）。本方法不改候选集合，
        只重排；任何异常都退回原顺序的前 ``limit`` 条。
        """

        rows = [item for item in memories or [] if str(getattr(item, "content", "") or "").strip()]
        fallback = rows[:limit]
        text = str(query or "").strip()
        if not text or len(rows) < 2 or limit <= 0:
            return fallback
        if not self._memory_semantic_ready():
            # 铁律：未配置时一次宿主调用都不发（哪怕调用方漏了 _memory_semantic_pool 的检查）
            return fallback
        try:
            from ..embedding_index import rank_by_cosine

            runtime, queue = self.embedding_runtime, self.topic_index_queue
            provider = str(
                getattr(queue, "provider_id", "") or getattr(runtime, "provider_id", "") or ""
            )
            space_obj = getattr(queue, "space", None)
            fingerprint = str(getattr(space_obj, "fingerprint", "") or "")
            space = getattr(queue, "space", None)
            if space is None:
                return fallback

            # 通道 A：原来的排序就是名次（候选已按 score 降序进 recall）。
            lexical_rank: dict[int, int] = {}
            for index, item in enumerate(rows):
                lexical_rank[int(getattr(item, "id", 0) or 0)] = index

            # 通道 B：向量。先查缓存，只把"没有缓存 / 文本变了"的那些送去嵌入。
            cached_rows = await self._memory_vectors_cached(
                [int(getattr(item, "id", 0) or 0) for item in rows],
                provider,
                fingerprint,
            )
            # 文本改过（指纹对不上）就当没有缓存：拿旧文本的向量比新文本是错的
            cached = {
                int(getattr(item, "id", 0) or 0): (cached_rows[int(getattr(item, "id", 0) or 0)][1])
                for item in rows
                if int(getattr(item, "id", 0) or 0) in cached_rows
                and cached_rows[int(getattr(item, "id", 0) or 0)][0]
                == _memory_text_hash(self._memory_vector_text(item))
            }
            texts = [text]
            pending: list[Any] = []
            for item in rows:
                if int(getattr(item, "id", 0) or 0) in cached:
                    continue
                pending.append(item)
                texts.append(self._memory_vector_text(item))
            timeout = self._retrieval_seconds(
                self._retrieval_config(),
                "request_timeout_seconds",
                _SEMANTIC_DEFAULT_REQUEST_TIMEOUT_SECONDS,
            )
            batch = await asyncio.wait_for(
                runtime.embed(texts, provider_id=provider, space=space), timeout
            )
            if not getattr(batch, "ok", False):
                return fallback
            vectors = list(getattr(batch, "vectors", ()) or ())
            if len(vectors) != len(texts):
                return fallback
            query_vector = list(vectors[0])
            fresh: list[tuple[Any, list[float]]] = []
            semantic_vectors: list[tuple[int, list[float]]] = []
            for item in rows:
                key = int(getattr(item, "id", 0) or 0)
                hit = cached.get(key)
                if hit:
                    semantic_vectors.append((key, list(hit)))
            for item, vector in zip(pending, vectors[1:]):
                semantic_vectors.append((int(getattr(item, "id", 0) or 0), list(vector)))
                fresh.append((item, list(vector)))
            if len(semantic_vectors) < 2:
                return fallback
            ranked = rank_by_cosine(
                query_vector,
                [{"topic_id": str(key), "vector": vector} for key, vector in semantic_vectors],
                limit=len(semantic_vectors),
            )
            if not ranked:
                return fallback
            semantic_rank = {int(key): index for index, (key, _score) in enumerate(ranked)}
            semantic_score = {int(key): float(score) for key, score in ranked}
            await self._memory_vectors_store(fresh, provider, fingerprint)

            k = int(getattr(self, "MEMORY_SEMANTIC_RRF_K", 60))

            def fused(item: Any) -> tuple[float, float]:
                key = int(getattr(item, "id", 0) or 0)
                total = 1.0 / (k + lexical_rank.get(key, len(rows)))
                if key in semantic_rank:
                    total += 1.0 / (k + semantic_rank[key])
                return (total, semantic_score.get(key, 0.0))

            ordered = sorted(
                rows,
                key=lambda item: (
                    -fused(item)[0],
                    -fused(item)[1],
                    int(getattr(item, "id", 0) or 0),
                ),
            )
            return ordered[:limit]
        except Exception as exc:
            self._log_throttled(
                "debug", "memory:semantic", f"记忆语义通道跳过（沿用原顺序）：{exc}"
            )
            return fallback

    def memory_warm_state(self) -> dict[str, Any]:
        """预热进度（没有这个任务时只有 ``running: False``）。"""

        state = getattr(self, "_memory_warm_state", None)
        if not isinstance(state, dict):
            return {"running": False}
        return dict(state)

    def start_memory_warm(self, *, limit: int = 0) -> dict[str, Any]:
        """起后台预热；已经在跑就只回报状态（幂等，重复点不会叠任务）。"""

        task = getattr(self, "_memory_warm_task", None)
        if task is not None and not task.done():
            return {
                "started": False,
                "running": True,
                "reason": "上一次预热还没跑完",
                "state": self.memory_warm_state(),
            }
        if not self._memory_semantic_ready():
            return {
                "started": False,
                "running": False,
                "reason": "未配置 embedding 供应商，记忆不走向量通道，不需要预热",
                "state": self.memory_warm_state(),
            }
        state: dict[str, Any] = {
            "running": True,
            "done": 0,
            "total": 0,
            "warmed": 0,
            "skipped": 0,
            "failed": 0,
            "reason": "",
            "started_at": time.time(),
            "finished_at": 0.0,
        }
        self._memory_warm_state = state
        task = asyncio.create_task(self._warm_memory_vectors(limit=limit, state=state))
        self._memory_warm_task = task
        return {"started": True, "running": True, "state": dict(state)}

    async def _warm_memory_vectors(self, *, limit: int, state: dict[str, Any]) -> None:
        """预热主体：分页读记忆 → 跳过已有缓存的 → 批量嵌入 → 落库。

        单批失败不推倒重来：记一次 ``failed`` 再试下一批；连续三批都失败就收工（多半是
        供应商挂了，继续试只是白花钱）。任何情况下都把 ``running`` 置回 False，免得
        界面一直转圈。
        """

        def finish(reason: str) -> None:
            state["running"] = False
            state["reason"] = reason
            state["finished_at"] = time.time()

        provider, fingerprint, recipe = self._memory_vector_scope()
        runtime = getattr(self, "embedding_runtime", None)
        space = getattr(getattr(self, "topic_index_queue", None), "space", None)
        if runtime is None or space is None or not provider or not fingerprint:
            finish("向量空间还没准备好（缺供应商或空间指纹），这次不预热")
            return
        db = getattr(self, "db", None)
        rows: list[Any] = []
        if db is not None:
            try:
                # 迁移只在开库时跑过；插件热更新不会重开库 → 新表可能还不存在。
                # ``ensure_memory_vectors`` 就是"补一次建表"（幂等）。
                await self._memory_db_call("ensure_memory_vectors")
            except Exception as exc:
                finish(f"记忆向量表还没建好：{exc}（重启插件后会自动建）")
                return
            try:
                from types import SimpleNamespace

                row_limit = int(limit or 0) or int(self.MEMORY_WARM_LIMIT)
                fetched = await self._memory_db_call(
                    "query_memories", limit=max(1, row_limit)
                )
                for raw in fetched or []:
                    if not isinstance(raw, dict):
                        continue
                    rows.append(
                        SimpleNamespace(
                            id=int(raw.get("id") or 0),
                            content=str(raw.get("content") or ""),
                            context=str(raw.get("context") or ""),
                        )
                    )
            except Exception as exc:
                finish(f"读记忆失败：{exc}")
                return
        items = [item for item in rows if self._memory_vector_text(item).strip()]
        state["total"] = len(items)
        if not items:
            finish("没有需要预热的记忆")
            return

        ids = [int(getattr(item, "id", 0) or 0) for item in items]
        cached_rows = await self._memory_vectors_cached(ids, provider, fingerprint)
        pending = [
            item
            for item in items
            if not (
                int(getattr(item, "id", 0) or 0) in cached_rows
                and cached_rows[int(getattr(item, "id", 0) or 0)][0]
                == _memory_text_hash(self._memory_vector_text(item))
            )
        ]
        state["skipped"] = len(items) - len(pending)
        state["done"] = state["skipped"]
        timeout = self._retrieval_seconds(
            self._retrieval_config(),
            "request_timeout_seconds",
            _SEMANTIC_DEFAULT_REQUEST_TIMEOUT_SECONDS,
        )
        size = max(1, int(self.MEMORY_WARM_BATCH))
        failures = 0
        for start in range(0, len(pending), size):
            chunk = pending[start : start + size]
            texts = [self._memory_vector_text(item) for item in chunk]
            try:
                batch = await asyncio.wait_for(
                    runtime.embed(texts, provider_id=provider, space=space), timeout
                )
                vectors = list(getattr(batch, "vectors", ()) or ())
                if not getattr(batch, "ok", False) or len(vectors) != len(chunk):
                    raise ValueError(str(getattr(batch, "error", "") or "向量条数对不上"))
                stored = await self._memory_vectors_store(
                    list(zip(chunk, [list(v) for v in vectors])), provider, fingerprint
                )
                if not stored:
                    raise ValueError("向量没写进缓存（memory_vectors 可能没建好）")
                state["warmed"] += len(chunk)
                failures = 0
            except Exception as exc:
                failures += 1
                state["failed"] += len(chunk)
                state["reason"] = f"这一批失败了：{exc}"
                if failures >= 3:
                    finish(f"连续三批失败，先停下：{exc}")
                    return
            state["done"] = state["skipped"] + state["warmed"] + state["failed"]
            await asyncio.sleep(0)
        finish(
            ""
            if not state["failed"]
            else f"有 {state['failed']} 条没算出来：{state['reason'] or '改天再点一次即可'}"
        )

    def _schedule_topic_prefetch(self) -> None:
        """这一拍要不要起一次后台预热：纯调度，不起就什么都不做。"""

        try:
            enabled, interval, ttl = self._prefetch_settings()
            if not enabled:
                return
            runtime, queue = self.embedding_runtime, self.topic_index_queue
            if runtime is None or queue is None:
                return
            if not bool(getattr(queue, 'configured', False)):
                return
            self._topic_prefetch_cache.ttl_seconds = ttl
            self._topic_prefetch.interval_seconds = interval
            now = time.monotonic()
            for session_id in self._topic_prefetch.pick(self.enabled_session_ids(), now=now):
                if session_id in self._topic_prefetch_tasks:
                    # 上一次还在飞（云端慢的时候可能跨过一拍）：这一拍不重复起。
                    continue
                # 先记账再起任务：失败也算试过，免得每拍都去撞同一个坏供应商。
                self._topic_prefetch.mark(session_id, now=now)
                task = asyncio.create_task(self._prefetch_topic_query(session_id))
                self._topic_prefetch_tasks[session_id] = task
                task.add_done_callback(
                    lambda _done, sid=session_id: self._topic_prefetch_tasks.pop(sid, None))
        except Exception as exc:
            self._log('debug', f'安排后台预热谈资查询向量失败：{exc}')

    async def _prefetch_topic_query(self, session_id: str) -> None:
        """后台把「这个会话最近的实义用户话」算成查询向量，存进内存缓存。

        用 tick 里顺手存下的聊天快照（:attr:`_semantic_chat_snapshot`），所以不读库、
        不拿世界状态锁、不写状态。失败一律安静（下一次预热或回话现算都会补上）。
        """

        try:
            runtime, queue = self.embedding_runtime, self.topic_index_queue
            if runtime is None or queue is None:
                return
            if not bool(getattr(queue, 'configured', False)):
                return
            items = self._semantic_chat_snapshot.get(self.state_key(session_id)) or []
            turns = self._semantic_query_turns(items, session_id)
            text = self._semantic_query_text('', turns)
            if not text:
                return
            provider_id = str(getattr(queue, 'provider_id', '')
                              or getattr(runtime, 'provider_id', '') or '')
            space = getattr(queue, 'space', None)
            fingerprint = str(getattr(queue, 'space_fingerprint', '') or '')
            key = self._semantic_cache_key(text, provider_id=provider_id,
                                           fingerprint=fingerprint)
            if not key:
                return
            now = time.monotonic()
            dim = int(getattr(space, 'dim', 0) or 0)
            if self._topic_prefetch_cache.has(key, now=now, dim=dim):
                # 已经有了（比如上一拍刚算过、或回话时现算过）：不再问宿主。
                return
            timeout = self._retrieval_seconds(
                self._retrieval_config(), 'request_timeout_seconds',
                _SEMANTIC_DEFAULT_REQUEST_TIMEOUT_SECONDS)
            batch = await asyncio.wait_for(
                runtime.embed([text], provider_id=provider_id, space=space), timeout)
            if not getattr(batch, 'ok', False):
                return
            vectors = tuple(getattr(batch, 'vectors', ()) or ())
            if not vectors:
                return
            self._topic_prefetch_cache.put(key, vectors[0], now=time.monotonic())
        except Exception as exc:
            self._log('debug', f'后台预热查询向量失败：{exc}')

    async def _semantic_recall_stage(
        self, *, state: WorldState, scope: str, target: str, query_now: float,
        request_text: str, coverage: dict[str, Any], started: float,
        known_ids: set[str], source_budget: int,
    ) -> dict[str, Any] | None:
        """阶段B1（WP3）：跑一遍向量语义召回——**只扩充候选、只重排，不授权**。

        两条铁律（改这段之前先读一遍）：

        * **embedding 只排序、不授权**——向量分数永远替代不了
          :func:`core.topic_policy.authorize`：召回回来的谈资仍然逐条过授权，
          未授权的一条都不会进结果（``private`` / 跨会话组的素材因此照样拿不到）；
        * **未配置 = 与 A 逐字节相同**——没注入 ``embedding_runtime`` /
          ``topic_index_queue``，或队列 ``configured`` 为假时立刻返回 ``None``：
          不查向量表、不问宿主、**一个覆盖键都不多加**（覆盖 dict 与 A 逐键相等）。

        回退链（每一步都安静回到 A 的结果，最外层还有一次兜底）：

        1. 没注入 / 没配置 → 直接 ``None``（覆盖键与 A 逐字节相同）；
        2. 查询文本为空（只有寒暄/短句、没有可复用实体）→ **不发请求、不查库、不加
           覆盖键**（这次召回根本不适用，不是"语义路径失败"），与 A 逐字节相同；
        3. 预算 ``query_total_budget_seconds`` 耗尽 / 单次请求
           ``request_timeout_seconds`` 超时 → ``provider_timeout``；
        4. provider 抛错 → ``provider_error``；空批次 / 没有可用向量 → ``no_vectors``；
           查询向量维度不符 → ``dim_mismatch``；适配器报自己不可用 → ``provider_disabled``；
        5. 没预料到的异常 → 兜底 ``provider_error``（中文原因进覆盖与限频日志，
           traceback 绝不进用户可见文本）。

        返回 ``None``（语义没参与）或一个结果 dict（``scores`` / ``topics`` /
        ``sources`` / ``shares`` / ``context_topic_limit``）。全程只读：不写库、
        不改谈资状态、不发消息——索引写入是 :class:`TopicIndexQueue` 的事。
        """

        runtime, queue = self.embedding_runtime, self.topic_index_queue
        if runtime is None or queue is None:
            return None
        try:
            configured = bool(getattr(queue, 'configured', False))
        except Exception:
            configured = False
        if not configured:
            return None
        clock_start = time.monotonic()
        notes: dict[str, Any] = {
            'status': 'skipped', 'reason': '', 'provider_id': '', 'space_fingerprint': '',
            'shortlist': 0, 'scored': 0, 'recalled': 0, 'added': 0, 'elapsed_seconds': 0.0,
            'stopped': '', 'candidate_limit': 0,
            'context_topic_limit': _SEMANTIC_DEFAULT_CONTEXT_LIMIT,
        }

        def conclude(value: Any, *, status: str, reason: str, **extra: Any) -> Any:
            """收尾：更新只读记录，并把 provider 类原因写进 ``coverage['reason']``。"""

            notes.update(status=status, reason=reason, **extra)
            notes['elapsed_seconds'] = round(max(0.0, time.monotonic() - clock_start), 4)
            coverage['semantic'] = notes
            if reason in _SEMANTIC_LOUD_REASONS:
                coverage['reason'] = reason
            return value

        try:
            provider_id = str(getattr(queue, 'provider_id', '')
                              or getattr(runtime, 'provider_id', '') or '')
            space = getattr(queue, 'space', None)
            fingerprint = str(getattr(queue, 'space_fingerprint', '') or '')
            notes.update(provider_id=provider_id, space_fingerprint=fingerprint)
            if getattr(runtime, 'available', True) is False:
                # 队列说"配好了"，适配器却说"我用不了"：如实记原因，安静回 A。
                return conclude(None, status='skipped', reason='provider_disabled')

            retrieval = self._retrieval_config()
            candidate_limit = self._retrieval_int(
                retrieval, 'candidate_limit', _SEMANTIC_DEFAULT_CANDIDATE_LIMIT, low=1, high=200)
            context_limit = self._retrieval_int(
                retrieval, 'context_topic_limit', _SEMANTIC_DEFAULT_CONTEXT_LIMIT, low=0, high=50)
            total_budget = self._retrieval_seconds(
                retrieval, 'query_total_budget_seconds', _SEMANTIC_DEFAULT_TOTAL_BUDGET_SECONDS)
            request_timeout = self._retrieval_seconds(
                retrieval, 'request_timeout_seconds', _SEMANTIC_DEFAULT_REQUEST_TIMEOUT_SECONDS)
            notes.update(candidate_limit=candidate_limit, context_topic_limit=context_limit,
                         total_budget_seconds=round(total_budget, 4),
                         request_timeout_seconds=round(request_timeout, 4))

            def budget_left() -> float:
                """这条语义路径还能用多少秒（从本轮查询开始算，不是从召回开始算）。"""

                return (started + total_budget) - time.monotonic()

            def call_timeout() -> float:
                return max(_SEMANTIC_QUERY_MIN_BUDGET_SECONDS,
                           min(request_timeout, budget_left()))

            # 查询文本：当前用户话优先；没有就从本会话最近几轮用户话里找（她的轮次不用）。
            # 规则与后台预热共用（:meth:`_semantic_query_turns` / :meth:`_semantic_query_text`），
            # 否则预热算出来的缓存键与这里算出来的对不上，永远不命中。
            turns = self._semantic_query_turns(getattr(state, 'recent_chat', None), target)
            text = self._semantic_query_text(request_text, turns)
            if not text:
                # 只有寒暄/短句：**不发请求、不查库、不加任何覆盖键**，与 A 逐字节相同。
                # （"没有可复用的查询文本"= 这次召回根本不适用，不是"语义路径失败"，
                # 所以不写 ``semantic`` 子字典，也不记 reason。）
                return None
            if budget_left() <= 0:
                return conclude(None, status='skipped', reason='provider_timeout', stopped='budget')

            # ① 过滤（会话组 + 状态 + 有效期）在 SQL 里做；这里只拿 id 与当前版本号。
            scan_limit = max(100, min(SEMANTIC_RECALL_SCAN_LIMIT,
                                      candidate_limit * SEMANTIC_RECALL_SCAN_FACTOR))
            try:
                rows = await asyncio.wait_for(
                    self.db.call('list_topic_ids_for_scope', scope_id=scope, now=query_now,
                                 status=TOPIC_AVAILABLE, limit=scan_limit), call_timeout())
            except asyncio.TimeoutError:
                return conclude(None, status='skipped', reason='provider_timeout', stopped='shortlist')
            except Exception as exc:
                return conclude(None, status='skipped', reason='provider_error', detail=str(exc)[:200])
            revisions: dict[str, int] = {}
            for row in rows or ():
                topic_id = str(row.get('topic_id') or '')
                if topic_id:
                    revisions[topic_id] = int(row.get('information_revision') or 1)
            notes['shortlist'] = len(revisions)
            if not revisions or not provider_id or not fingerprint:
                return conclude(None, status='skipped', reason='no_vectors')

            # ② 取向量（同一个 provider + space 指纹 + 配方版本才算数；空间换了就自动不参与）。
            from ..embedding_index import INDEX_RECIPE_VERSION, rank_by_cosine
            try:
                vector_rows = await asyncio.wait_for(
                    self.db.call('list_topic_vectors_for_topics', list(revisions),
                                 provider_id=provider_id, space_fingerprint=fingerprint,
                                 recipe_version=INDEX_RECIPE_VERSION), call_timeout())
            except asyncio.TimeoutError:
                return conclude(None, status='skipped', reason='provider_timeout', stopped='vectors')
            except Exception as exc:
                return conclude(None, status='skipped', reason='provider_error', detail=str(exc)[:200])
            usable = [row for row in vector_rows or ()
                      if int(row.get('information_revision') or 0)
                      == revisions.get(str(row.get('topic_id') or ''))]
            if not usable:
                return conclude(None, status='skipped', reason='no_vectors')
            if budget_left() <= 0:
                return conclude(None, status='skipped', reason='provider_timeout', stopped='budget')

            # ③ 查询向量：先看后台预热有没有存过同一段文本（同一个 provider + 空间算出来
            # 的就是同一个向量），命中就省掉整条路径上唯一等外部服务的那一步；没有才去
            # 问宿主，一次调用被 request_timeout_seconds 与总预算双重夹住。
            dim_now = int(getattr(space, 'dim', 0) or 0)
            cache_key = self._semantic_cache_key(text, provider_id=provider_id,
                                                 fingerprint=fingerprint)
            prefetched = (self._topic_prefetch_cache.get(cache_key, now=time.monotonic(),
                                                         dim=dim_now)
                          if cache_key else None)
            if prefetched is not None:
                notes['query_source'] = 'prefetch'
                vectors, batch_ok, error_text = (prefetched,), True, ''
            else:
                notes['query_source'] = 'provider'
                try:
                    batch = await asyncio.wait_for(
                        runtime.embed([text], provider_id=provider_id, space=space), call_timeout())
                except asyncio.TimeoutError:
                    return conclude(None, status='skipped', reason='provider_timeout', stopped='request')
                except Exception as exc:
                    return conclude(None, status='skipped', reason='provider_error', detail=str(exc)[:200])
                vectors = tuple(getattr(batch, 'vectors', ()) or ())
                error_text = str(getattr(batch, 'error', '') or '')
                batch_ok = bool(getattr(batch, 'ok', False))
            if not batch_ok and error_text:
                lowered = error_text.lower()
                reason = ('provider_timeout' if ('timeout' in lowered or '超时' in error_text)
                          else 'provider_error')
                return conclude(None, status='skipped', reason=reason, detail=error_text[:200])
            if not vectors:
                return conclude(None, status='skipped', reason='no_vectors', detail=error_text[:200])
            query_vector = vectors[0]
            dim = int(getattr(space, 'dim', 0) or 0)
            if dim and len(query_vector) != dim:
                return conclude(None, status='skipped', reason='dim_mismatch',
                                detail=f'查询向量 {len(query_vector)} 维 != 空间 {dim} 维')
            # ④ 余弦排序：坏向量（NaN/全零/维度不符）由 rank_by_cosine 自己跳过。
            ranked = rank_by_cosine(query_vector, usable, limit=candidate_limit)
            scores = {str(topic_id): float(score) for topic_id, score in ranked}
            notes['scored'] = len(scores)
            if not scores:
                return conclude(None, status='skipped', reason='no_vectors')
            if prefetched is None and cache_key:
                # 现算的这一条留着：主动跟话 / 计划路径要的往往就是它。
                # 只留"真排得出东西"的向量：零向量/坏向量必须放**在**上面那道门之后，
                # 否则会把 `no_vectors` 这种废向量存进缓存，下一轮命中后直接顶掉供应商错误
                # 的分类（test_211 就是这么炸的）。
                self._topic_prefetch_cache.put(cache_key, query_vector, now=time.monotonic())

            # ⑤ 复核：召回回来的每一条都从权威快照重读（版本变了就不要），
            #    并且只把**不在 A 候选集里**的新面孔加进来。
            fresh = [topic_id for topic_id in scores if topic_id not in known_ids]
            if not fresh:
                return conclude({'scores': scores, 'topics': {}, 'sources': {}, 'shares': {},
                                 'context_topic_limit': context_limit},
                                status='used', reason='reordered')
            if budget_left() <= 0:
                return conclude(None, status='skipped', reason='provider_timeout', stopped='budget')
            try:
                snapshot = await asyncio.wait_for(
                    self.db.call('get_topic_snapshot', fresh, scope_id=scope, now=query_now),
                    call_timeout())
            except asyncio.TimeoutError:
                return conclude(None, status='skipped', reason='provider_timeout', stopped='snapshot')
            except Exception as exc:
                return conclude(None, status='skipped', reason='provider_error', detail=str(exc)[:200])
            snapshot_topics = snapshot.get('topics') or {}
            snapshot_sources = snapshot.get('sources') or {}
            snapshot_shares = {str(row.get('share_id')): row
                               for row in (snapshot.get('shares') or ())}
            kept: dict[str, Topic] = {}
            added_sources: dict[str, Any] = {}
            budget_sources = max(0, int(source_budget))
            for topic_id in fresh:
                row = snapshot_topics.get(topic_id)
                if row is None:
                    continue    # 不在这个会话组 / 已失效 / 非 available：SQL 已经替我们挡了
                if int(row.get('information_revision') or 1) != revisions.get(topic_id):
                    continue    # 向量是旧的（索引还没追上）：不拿旧向量当证据
                topic = Topic.from_row(row)
                needed = [sid for sid in topic.source_event_ids if sid not in added_sources]
                if len(added_sources) + len(needed) > budget_sources:
                    continue    # 来源预算先留给 A 的候选，这条召回不要了
                for sid in needed:
                    if sid in snapshot_sources:
                        added_sources[sid] = snapshot_sources[sid]
                kept[topic_id] = topic
            wanted = set(kept) | set(added_sources)
            added_shares = {share_id: row for share_id, row in snapshot_shares.items()
                            if str(row.get('source_id') or '') in wanted}
            notes['recalled'] = len(kept)
            return conclude({'scores': scores, 'topics': kept, 'sources': added_sources,
                             'shares': added_shares, 'context_topic_limit': context_limit},
                            status='used', reason='recalled' if kept else 'reordered')
        except Exception as exc:
            self._log_throttled('warning', 'topics:semantic',
                                f'谈资语义召回失败，本轮退回词法结果：{exc}')
            return conclude(None, status='skipped', reason='provider_error', detail=str(exc)[:200])

    async def _visibility_for_candidates(
        self, scope: str, *, missing: set[str]
    ) -> dict[str, dict[str, Any]]:
        """候选谈资用到的来源许可，一次批量问库（清单 §2.3 / §2.5 的查询下推）。

        查不到的 id 会加进 ``missing``（调用方 fail-closed）。整批查询失败时**返回空
        且把候选全部标成 missing**——"读不出来"必须等价于"不推荐"，不是"当公开"。
        """

        try:
            rows = await self.db.call(
                "list_visible_topics", scope_id=scope, now=self._now(), limit=500
            )
        except Exception as exc:  # pragma: no cover
            self._log_throttled(
                "warning", "topics:list", f"谈资候选读不出来，这轮不主动提：{exc}"
            )
            return {}
        wanted: list[str] = []
        for row in rows or []:
            topic = Topic.from_row(row) if not isinstance(row, Topic) else row
            for event_id in topic.source_event_ids or ():
                key = str(event_id or "").strip()
                if key and key not in missing:
                    wanted.append(key)
        if not wanted:
            return {}
        try:
            return dict(await self.db.call("source_events_visibility", wanted) or {})
        except Exception as exc:  # pragma: no cover
            self._log_throttled(
                "warning",
                "topics:visibility",
                f"来源许可读不出来，这些谈资这轮不主动提（不按公开兜底）：{exc}",
            )
            missing.update(wanted)
            return {}

    def _session_speaker_id(self, state: WorldState, session_id: str) -> str:
        """这个会话**最近说话的那个人**是谁（``person`` 档的当事判定要用）。

        取证顺序（每一步都是权威来源，**认不出就返回空串**）：

        1. 当前这条消息的 ``user_id``——路径上带得到 ``ctx`` 就先用它（她正在回的
           这一轮里，"当事人"就是刚说话的人）。**注意**：``WorldState`` 和 engine
           目前都不长期持有当轮的 ``ctx``，所以这一步在生产里通常是空的，真正生效
           的是第 2 步；留在这里是为了将来真把 ctx 传下来时不必改这里；
        2. ``state.recent_chat`` 里属于这个会话（``origin`` 相同）的最后一条**真人**
           发言的 ``user_id``——留档本来就是"谁在哪个会话说"的权威记录，这也是
           当前唯一稳定的来源；
        3. 私聊会话 ``…:PrivateMessage:<uid>`` 的 uid——私聊的当事人就是那个人，
           哪怕这一轮他还没开口。

        都拿不到就返回空串：空串在 :func:`visible_in_session` 里意思是"认不出当事
        人"，人物档会被拒掉（fail-closed）。**宁可不提，也不能默认"谁都能说"**——
        这里放宽一次，就是把某人私下讲的事讲给别的人听。
        """

        ctx = getattr(state, "context", None) or getattr(self, "_current_ctx", None)
        user_id = str(getattr(ctx, "user_id", "") or "")
        if user_id:
            return user_id
        target = str(session_id or "")
        for item in reversed(list(getattr(state, "recent_chat", None) or [])):
            if not isinstance(item, Mapping):
                continue
            if item.get("is_self"):
                continue
            if str(item.get("origin") or "") != target:
                continue
            speaker = str(item.get("user_id") or "")
            if speaker:
                return speaker
        parts = target.split(":")
        if len(parts) >= 3 and parts[-2].lower() == "privatemessage":
            return parts[-1]
        return ""

    async def topic_hint(
        self, state: WorldState, session_id: str = "", *, source_id: str = "", revision: int = 0
    ) -> str:
        """C2：这一轮可以顺口提一句的谈资（没有就空串）。

        只给"**可以**提"，不要求她提；她没说就不算说过——曝光只认 share 行
        （计划 §7 C2「可用≠必发」）。

        给了 ``source_id``（续说那一轮：抢到租约的那条来源）就**只用这一条**——
        提示词里说的和她这一轮会被记账的来源必须是同一件，否则"说过没有"的账
        会记到另一个来源上，同一件事下次还会被提一遍。

        主动提几条由两个开关定：``proactive_limit = 0`` 一件都不主动提（续说那条路
        照旧）；``recall_limit`` 是一轮最多想起几件（0 = 这一轮完全不翻自己的经历，
        连"可以顺口提一句"都不给）。两个数是**分工**不是取小：「最多想起几件」决定
        翻出多少**素材**（默认 3 件），「最多主动提几件」决定真往外说**几件**（默认 1 件）——
        翻三件只挑最合适的一件提，候选够多又不会像念清单。
        "最多发几条、发过的别再发"仍归
        :meth:`share_candidates` → ``select_proactive`` 管，这里不重复实现。
        """

        session = session_id or state.session_id
        if source_id:
            pool = await self.topic_pool()
            if pool is None:
                return ""
            topic = pool.get(source_id, scope_id=self.topic_scope(session))
            summary = " ".join(str(getattr(topic, "summary", "") or "").split())
            if not summary:
                return ""
            label = self.topic_source_label(topic)
            return (
                f"这件事你可以顺口接着提一句{label}（不提也行）：{summary}"
                "。用你自己的话说，别念成汇报，也别把它说成刚刚才发生。"
            )
        # 「问到才说」：配置写 0 就是一件都不主动提（0 不再被夹成 1）
        proactive = self._proactive_limit()
        if proactive <= 0:
            return ""
        recall = self._recall_limit()
        if recall <= 0:
            return ""
        # 今天主动说满额了就不再给新由头；续说（上面 source_id 那条）不受影响，
        # 那是同一件事接着讲，不是又开一件。
        daily_limit = self._topic_daily_share_limit()
        if daily_limit > 0 and await self.shared_today(now=self._now()) >= daily_limit:
            return ""
        # 这里要的是"顺口提一句"的由头，不是"外发"：门槛取"配置的主动提门槛"与
        # 谈资质量底线（0.35）里低的那个——用户写 0（什么都敢提）就照用户的意思，
        # 否则也只放宽到"值得当谈资"的底线，不会把没分量的事塞进来。
        candidates = await self.share_candidates(
            state, session_id=session, limit=recall,
            min_importance=min(self._proactive_min_importance(), self._talk_min_importance()))
        if not candidates:
            return ""
        lines: list[str] = []
        for candidate in candidates[:proactive]:
            summary = " ".join(str(candidate.topic.summary or "").split())
            if not summary:
                continue
            label = self.topic_source_label(candidate.topic)
            lines.append(
                f"你手边有件可以顺口提一句的事{label}（不提也行；别提没发生的）：{summary}"
                "。要提就用你自己的话，别当成刚看到的新鲜事，也别念成汇报。"
            )
        return "\n".join(lines)

    def action_episode_id(
        self,
        state: WorldState,
        outcome: TickOutcome,
        action: Mapping[str, Any] | None,
        definition: Any = None,
    ) -> str:
        """一次「动作做完了」这件事的身份。

        只用**已经在状态里的确定性事实**（会话 + 动作 id + 这次动作的开始时刻 + 计划
        标记），所以同一次完成的几段续说共用一个 id，重启读回状态也还是它。随机 id
        会让去重形同虚设（计划 §7 C3）。
        """

        data = action if isinstance(action, Mapping) else {}
        kind = str(
            getattr(definition, "id", "") or data.get("type") or ""
        ).strip()
        stamp = data.get("started_at")
        if stamp is None:
            stamp = getattr(state, "world_time", 0)
        try:
            stamp_text = str(int(float(stamp or 0)))
        except (TypeError, ValueError):
            stamp_text = "0"
        parts = [str(outcome.home()), kind or "action", stamp_text]
        if data.get("plan_created_at") is not None:
            try:
                parts.append(
                    f"plan{int(float(data.get('plan_created_at') or 0))}"
                    f".{int(float(data.get('plan_index') or 0))}"
                )
            except (TypeError, ValueError):
                pass
        return "episode:" + ":".join(parts)

    async def claim_action_followup(
        self,
        state: WorldState,
        outcome: TickOutcome,
        *,
        action: Mapping[str, Any] | None,
        definition: Any = None,
    ) -> tuple[ShareClaim | None, str, int, str]:
        """C3：动作续说之前先占住「这一版我来说」这把锁。

        返回 ``(claim, source_id, revision, skip_note)``：

        - 谈资关着 → ``(None, "", 0, "")``：不设闸门，照旧续说（功能没开就不改行为）；
        - 被挡回 → ``(None, source_id, revision, 理由)``：这一轮不续说，理由进 notes；
        - 拿到 → ``(claim, source_id, revision, "")``：说完了要 ``finish_followup_claim``。
        """

        if not self.topics_enabled():
            return None, "", 0, ""
        pool = await self.topic_pool()
        coordinator = await self.followup_coordinator()
        if pool is None or coordinator is None:
            return None, "", 0, ""
        session = outcome.home()
        scope = self.topic_scope(session)
        source_id = self.action_episode_id(state, outcome, action, definition)
        label = str(
            getattr(definition, "name", "")
            or getattr(definition, "id", "")
            or (action or {}).get("type")
            or "动作"
        )
        verdict = should_push_followup(
            ActionSignal(
                completed=True,
                followup_enabled=True,
                event_kind=str(getattr(definition, "category", "") or "action"),
            )
        )
        if not verdict:
            return None, source_id, 0, f"这一轮不续说：{verdict.reason}"
        stamp = self._now()
        # T8-2 来源闸：action 里"她亲手做了具体事"才算谈资素材；
        # 「刚做完用手机查一下」这类工具动作不算经历，不登记成谈资。
        # 注意：这里只拒绝"进谈资池"，**不改续说本身**——续说是 T8 之前就有的行为，
        # 返回"没设闸门"那一档（与谈资关着时同款），她该说还是照旧说。
        from ..topic_policy import talk_activity_ok

        if not talk_activity_ok(f"刚做完「{label}」"):
            return None, "", 0, ""
        existing = pool.get(source_id, scope_id=scope)
        if existing is None:
            # 走统一的登记入口而不是直接 pool.create：许可声明与有效期只有这一处会算，
            # 少一个"自己拼 dict"的地方就少一个漏声明的机会（清单 §2.2 第 3 条）。
            existing = await self.register_source_topic(
                state,
                summary=f"刚做完「{label}」",
                source_kind=SOURCE_KIND_ACTIVITY,
                episode_id=source_id,
                details={
                    "action": str(getattr(definition, "id", "") or ""),
                    "session": session,
                },
                topic_id=source_id,
                # 动作是她自己做的公开经过：普通档 = 本会话组里都能提（组之间的墙由
                # scope 挡）；来源会话记成动作发生的那个会话，方便日后追溯。
                sensitivity=VISIBILITY_NORMAL,
                origin_session_id=session,
            )
            if existing is None:
                return None, source_id, 0, ""
        revision = int(existing.information_revision or 1)
        shares = await self.shares_of_source(source_id)
        decision = decide_share(
            existing,
            session_id=session,
            shares=shares,
            requested_act=ACT_OUTCOME,
            now=stamp,
        )
        if not decision:
            return None, source_id, revision, f"这件事不重复续说：{decision.reason}"
        result = coordinator.request(
            source_id=source_id,
            revision=revision,
            session_id=session,
            intent_class=ACT_OUTCOME,
            owner_operation_id=f"followup:{source_id}:{revision}:{session}",
            now=stamp,
        )
        if not result:
            return None, source_id, revision, f"这件事已经有人在说了：{result.reason}"
        claim = result.claim or result.existing
        if claim is not None:
            await self._save_claim(claim)
        return claim, source_id, revision, ""

    async def finish_followup_claim(
        self, claim: ShareClaim | None, *, done: bool = True
    ) -> None:
        """续说收尾：真说了就标 done（这一版不再重复），没说就释放（以后还能说）。"""

        if claim is None:
            return
        coordinator = await self.followup_coordinator()
        if coordinator is None:
            return
        try:
            updated = (
                coordinator.complete(claim.claim_id)
                if done
                else coordinator.release(claim.claim_id, now=self._now())
            )
        except Exception as exc:  # pragma: no cover
            self._log("debug", f"续说租约收尾失败：{exc}")
            return
        if updated is not None:
            await self._save_claim(updated)

    def topic_row(self, topic: Topic) -> dict[str, Any]:
        """一条谈资给页面的形状（列表/详情/新建/修改返回的都是它）。"""

        from ..topic_policy import normalize_policy
        policy = normalize_policy(topic.details.get("visibility", {}), scope_id=topic.scope_id)
        policy_state = "invalid" if policy.get("deny_all") else "legacy_unknown" if policy.get("authority") == "legacy_unknown" else "trusted"
        return {
            "policy_state": policy_state,
            "policy_status": policy_state,
            "authority": str(policy.get("authority") or "legacy_unknown"),
            "invalid_reason": "许可声明损坏或范围冲突" if policy_state == "invalid" else "历史来源许可未确认" if policy_state == "legacy_unknown" else "",
            "archived_at": topic.updated_at if topic.status == "archived" else None,
            "topic_id": str(topic.topic_id),
            "scope_id": str(topic.scope_id),
            "episode_id": str(topic.episode_id),
            "source_event_ids": list(topic.source_event_ids or ()),
            "information_revision": int(topic.information_revision or 1),
            "summary": str(topic.summary),
            "details": dict(topic.details or {}),
            "source_kind": str(topic.source_kind),
            "status": str(topic.status),
            "pinned": bool(topic.pinned),
            "expires_at": topic.expires_at,
            "importance": float(topic.importance or 0.0),
            "user_edited": bool(topic.user_edited),
            "version": int(topic.version or 1),
            "created_at": float(topic.created_at or 0.0),
            "updated_at": float(topic.updated_at or 0.0),
        }

    def share_row(self, row: Mapping[str, Any] | None) -> dict[str, Any]:
        """一条分享登记给页面的形状（两个 id 列表统一成 list，认不出给空表）。"""

        item = dict(row or {})

        def listed(key: str) -> list[str]:
            value = item.get(key)
            if value is None:
                value = item.get(f"{key}_json")
            if value is None:
                return []
            if isinstance(value, (bytes, bytearray)):
                value = bytes(value).decode("utf-8", "replace")
            if isinstance(value, str):
                text = value.strip()
                if not text:
                    return []
                try:
                    import json as _json

                    value = _json.loads(text)
                except (TypeError, ValueError):
                    value = [text]
            if isinstance(value, (str, bytes, bytearray)):
                value = [value]
            try:
                return [str(part) for part in value if str(part).strip()]
            except TypeError:
                return [str(value)]

        return {
            "share_id": str(item.get("share_id") or ""),
            "scope_id": str(item.get("scope_id") or ""),
            "source_id": str(item.get("source_id") or ""),
            "information_revision": int(item.get("information_revision") or 0),
            "session_id": str(item.get("session_id") or ""),
            "communicative_act": str(item.get("communicative_act") or ""),
            "operation_id": str(item.get("operation_id") or ""),
            "content_hash": str(item.get("content_hash") or ""),
            "text": str(item.get("text") or ""),
            "media_ids": listed("media_ids"),
            "platform_message_ids": listed("platform_message_ids"),
            "status": str(item.get("status") or ""),
            "created_at": float(item.get("created_at") or 0.0),
            "sent_at": item.get("sent_at"),
        }

    async def topics_page(
        self,
        *,
        session_id: str,
        status: str = "",
        source: str = "",
        cursor: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """谈资列表：游标分页、硬上限 100、默认隐藏软删除的（计划 §7 C6）。

        ``source`` 既可以是来源类型（chat/activity/…），也可以是一条来源 id
        （按 episode/source 过滤）——前端两种用法都给了。

        分页**直接查库**（清单 §2.5 / 计划 §4）：以前的写法是把内存池里的谈资全排一遍
        再切片，池子又只装了"前 1000 条"，于是第 51 页之后永远是空的。现在游标下推到
        SQL（``updated_at, topic_id`` 双键倒序 + ``LIMIT``），翻到第几页都查得对；
        内存池只当"最近用过的那几条"的缓存，不再被当成全量索引。
        """

        if not self.topics_enabled():
            return {"enabled": False, "items": [], "total": 0, "next_cursor": ""}
        raw_source = str(source or "").strip()
        kind = raw_source if raw_source in SOURCE_KINDS else ""
        try:
            size = max(1, min(int(limit or 20), self.TOPIC_PAGE_LIMIT))
        except (TypeError, ValueError):
            size = 20
        scope = self.topic_scope(session_id)
        # 多查一条：它只用来判断"还有没有下一页"，不发给前端
        try:
            query_now = await self.db.call(
                "resolve_topic_page_now", scope_id=scope, status=str(status or ""),
                source_kind=kind, cursor=str(cursor or ""), now=self._now(),
            )
            page = await self.db.call(
                "list_topics_page", scope_id=scope, status=str(status or ""),
                source_kind=kind, now=query_now, cursor=str(cursor or ""), limit=size,
            )
            rows = page["items"]
        except Exception as exc:  # pragma: no cover
            self._log_throttled("warning", "topics:page", f"谈资列表读不出来：{exc}")
            return {"enabled": True, "degraded": True, "error": str(exc), "items": [], "total": 0, "next_cursor": ""}
        rows = [dict(row or {}) for row in rows or []]
        has_more = page["has_more"]
        topics = [Topic.from_row(row) for row in rows]
        if raw_source and not kind:
            # 按来源 id 过滤是**这次查询内**的事，与分页语义无关（前端给的是"看这一条的谈资"）
            topics = [
                item
                for item in topics
                if item.episode_id == raw_source or item.topic_id == raw_source
            ]
        try:
            total = int(
                await self.db.call(
                    "count_topics",
                    scope_id=scope,
                    status=str(status or ""), source_kind=kind, now=query_now,
                )
                or 0
            )
        except Exception as exc:  # pragma: no cover
            self._log_throttled("debug", "topics:count", f"谈资总数读不出来：{exc}")
            total = len(topics)
        return {
            "enabled": True,
            "items": [self.topic_row(item) for item in topics],
            "total": total,
            "next_cursor": page["next_cursor"],
        }

    async def topic_detail(self, *, session_id: str, topic_id: str) -> dict[str, Any]:
        """一条谈资 + 它的分享登记 +「已经跟谁说过哪一版」（越范围按不存在处理）。"""

        pool = await self._require_topic_pool()
        topic = pool.require(str(topic_id or ""), scope_id=self.topic_scope(session_id))
        shares = await self.shares_of_source(topic.topic_id)
        ledger = ExposureLedger(shares)
        introduced = {
            name: list(ledger.introduced_revisions(name))
            for name in ledger.exposed_sessions()
        }
        return {
            "topic": self.topic_row(topic),
            "shares": [self.share_row(item) for item in shares],
            "introduced": introduced,
        }

    async def topic_shares(
        self, *, session_id: str, topic_id: str
    ) -> list[dict[str, Any]]:
        """这条谈资发出去过哪些 share（页面「已发给谁」用）。"""

        pool = await self._require_topic_pool()
        topic = pool.require(str(topic_id or ""), scope_id=self.topic_scope(session_id))
        shares = await self.shares_of_source(topic.topic_id)
        return [self.share_row(item) for item in shares]

    async def create_manual_topic(
        self,
        *,
        session_id: str,
        summary: str,
        details: Mapping[str, Any] | None = None,
        importance: float = 0.0,
        pinned: bool = False,
    ) -> Topic:
        """手工加一条谈资（计划 §7 C6：允许手动创建，标成 user_edited）。"""

        pool = await self._require_topic_pool()
        topic = pool.manual(
            scope_id=self.topic_scope(session_id),
            summary=str(summary or ""),
            details=dict(details or {}),
            importance=float(importance or 0.0),
            pinned=bool(pinned),
        )
        if not await self._save_topic(topic):
            raise TopicVersionConflict(
                topic.topic_id, expected=0, current=int(topic.version or 1)
            )
        # 阶段B1（WP3）补：手工谈资也要进索引队列，不然它**永远没有向量**、语义召回看不见它
        # （改动前只有素材登记那条路会入队，见 :meth:`_enqueue_topic_index`）。scope 用这条
        # 谈资自己的会话组，facts 取 details 里的事实；未注入队列 / 未配置时那边静默跳过，
        # **零宿主调用**。
        await self._enqueue_topic_index(
            topic, scope=topic.scope_id, facts=self._topic_index_facts(topic)
        )
        return topic

    async def update_topic(
        self,
        *,
        session_id: str,
        topic_id: str,
        version: int,
        summary: Any = None,
        details: Mapping[str, Any] | None = None,
        status: Any = None,
        pinned: Any = None,
        importance: Any = None,
    ) -> Topic:
        """改一条谈资的**表达**（摘要/细节/状态/固定/重要度）。

        只涨 ``version``，绝不动 ``information_revision``：改事实要走纠错入口
        （计划 §7 C6）。版本对不上抛 :class:`TopicVersionConflict`（页面 409）。

        阶段B1（WP3）补：真有改动落到"索引文本"（``summary`` 或 ``details``）上时，收尾
        调 :meth:`_refresh_topic_index` 让这条谈资**重算向量**。比的就是改前改后的
        ``(summary, facts)`` 两份原料——``information_revision`` 不动的前提下，这是判断
        "旧向量过时没有"的唯一依据；只改状态 / 固定 / 重要度不触发（索引文本没变）。
        """

        pool = await self._require_topic_pool()
        scope = self.topic_scope(session_id)
        # 改之前先记下索引原料：pool.edit 是 replace 语义（返回新对象），改完就取不到旧值了。
        # 取不到（id 不在这个会话组）时交给 edit 自己抛 TopicNotFound，这里不抢。
        before = pool.get(str(topic_id or ''), scope_id=scope)
        topic = pool.edit(
            str(topic_id or ""),
            scope_id=scope,
            expected_version=version,
            summary=summary,
            details=details,
            status=status,
            pinned=pinned,
            importance=importance,
        )
        if not await self._save_topic(topic):
            raise TopicVersionConflict(
                topic.topic_id, expected=int(version or 0), current=int(topic.version or 1)
            )
        if before is not None and self._topic_index_parts(before) != self._topic_index_parts(topic):
            await self._refresh_topic_index(topic)
        return topic

    async def delete_topic(
        self, *, session_id: str, topic_id: str, version: int
    ) -> Topic:
        """删除（默认软删除）：只阻止以后再用，不删源聊天/事件/已发出的消息。"""

        pool = await self._require_topic_pool()
        topic = pool.delete(
            str(topic_id or ""),
            scope_id=self.topic_scope(session_id),
            expected_version=version,
            soft=True,
        )
        if topic is None:
            raise TopicNotFound(str(topic_id or ""))
        if not await self._save_topic(topic):
            raise TopicVersionConflict(
                topic.topic_id, expected=int(version or 0), current=int(topic.version or 1)
            )
        return topic

    async def experience_detail(
        self, *, session_id: str, source_id: str
    ) -> dict[str, Any]:
        """一条来源事件 + 它的分享登记（越范围按不存在处理）。"""

        key = str(source_id or "").strip()
        if not key:
            raise TopicNotFound("缺少来源 id")
        row = await self.db.call("get_source_event", key)
        if not row:
            raise TopicNotFound(f"没有这条来源：{key}")
        item = dict(row)
        scope = self.topic_scope(session_id)
        row_scope = str(item.get("scope_id") or "")
        if row_scope and scope and row_scope != scope:
            raise TopicNotFound(f"这条来源不在 {scope} 范围里")
        shares = await self.shares_of_source(key)
        return {
            "experience": item,
            "shares": [self.share_row(entry) for entry in shares],
        }

    def _variation_relationship(
        self,
        state: WorldState,
        ctx: MessageContext,
        *,
        familiar_level: int | None = None,
    ) -> str:
        """这一轮对她的关系阶段：``stranger`` / ``acquaintance`` / ``familiar``。

        **只用代码里已有的结构事实**（关系表 + 亲密度档位 + 见过几次），不看话题、
        不做关键词匹配。认不出来一律按"普通熟人"处理：变奏可以发生，但力度只到轻，
        也不会用打趣那一类策略（见 ``response_variation._strategy_pool``）。
        """

        if not ctx.user_id:
            return "acquaintance"
        profile = self.profiles.profile(state.session_id, ctx.user_id)
        if not profile:
            # 还没给他建过档：这一轮之前从没见过，按陌生人处理（不给玩笑空间）
            return "stranger"
        names: list[str] = []
        negative = False
        familiar = False
        for row in self.profiles.bonds(state.session_id, ctx.user_id):
            if str(row.get("status") or "") != "current":
                continue
            name = str(row.get("type") or "")
            if not name:
                continue
            names.append(name)
            bond = self.world.profile.bond_by_name(name)
            if bond is None:
                continue
            if bool(getattr(bond, "negative", False)):
                negative = True
            if int(getattr(bond, "floor", 0) or 0) >= 3:
                familiar = True
        if negative:
            # 讨厌的人 / 敌人：关系本身是负面的，不给她打趣的余地
            return "stranger"
        level = self.world.profile.level_index(float(profile.get("affinity") or 0.0))
        # 临时会话那条线可以自己配"从哪一档算熟人"（用户 m00001 需求 6）；
        # 不传就用表达变奏的默认线，两条路的默认行为完全一致。
        threshold = (
            self.VARIATION_FAMILIAR_LEVEL
            if familiar_level is None
            else int(familiar_level)
        )
        if familiar or level >= threshold:
            return "familiar"
        if level <= 1:
            return "stranger"
        if int(profile.get("message_count") or 0) <= 1 and not names:
            return "stranger"
        return "acquaintance"

    def _recent_known_text(self, state: WorldState, limit: int = 20) -> list[str]:
        """最近聊过的那几句原文：变奏的"已知背景"，不能编出这里没有的数字 / 时间。"""

        return [
            text
            for text in (
                str(item.get("text") or "")
                for item in list(state.recent_chat)[-max(1, limit):]
            )
            if text
        ]

    def _variation_brief(
        self,
        state: WorldState,
        ctx: MessageContext,
        *,
        batch: list[dict[str, Any]],
        relationship: str = "",
        magnitude: str = "light",
    ) -> ResponseBrief:
        """这一轮的 ``ResponseBrief``：只用结构化事实填，不猜话题。

        ``user_need`` 只有两种取值：主模型上一轮判的口吻是负面的 → ``conflict``，
        否则 ``chat``（= "代码没有判定出脆弱 / 求助类需求"）。这不是"猜出来的需求"，
        而是把**已知信息不足**写成默认值——真正的门禁仍然在 ``tease_permission`` 那一侧。
        """

        signal = self.tone_signal(state, ctx.text)
        texts = [self._record_text(record) for record in batch]
        need = "conflict" if signal == "negative" else "chat"
        goal = (
            "answer"
            if self.reply_addressing(state, ctx) in {"direct", "soft"}
            else "continue"
        )
        risk = {"negative": "high", "hug": "low", "positive": "low"}.get(
            signal, "medium"
        )
        stance = "cautious" if signal == "negative" else ""
        if not stance and relationship == "stranger":
            stance = "stranger"
        return ResponseBrief(
            audience=(
                "私聊"
                if ctx.is_private
                else ("群聊" if self.chat_is_group(ctx.session_id) else "会话")
            ),
            user_need=need,
            fact_sources=tuple(text for text in texts if text),
            communicative_goal=goal,
            relationship_stance=stance,
            allowed_magnitude=magnitude,
            context_risk=risk,
            actions=(),
            known_text="\n".join([*texts, *self._recent_known_text(state)]),
            extra={"tone": signal, "relationship": relationship},
        )

    def _variation_key(self, state: WorldState) -> str:
        """冷却记录用的键：**只有一个来源**——``state.session_id``。

        上一版写入用 ``ctx.session_id``、读取用 ``state.session_id``：分组会话里两者
        不同（``state`` 是组代表），于是 ``min_gap`` 永远算不出来，等于没有冷却。
        """

        return str(getattr(state, "session_id", "") or "")

    def _variation_last_turn(self, state: WorldState) -> int | None:
        """上次真的用了变奏的那一轮（``state.chat_seq``）；没记过就是 ``None``。"""

        turns = getattr(state, "variation_turns", None)
        if not isinstance(turns, dict):
            return None
        try:
            value = int(turns.get(self._variation_key(state)) or 0)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def _mark_variation(self, state: WorldState, turn: int) -> None:
        """记下"这一轮用了变奏"。跟着 state 走 → 重启、重载之后冷却还在。"""

        turns = getattr(state, "variation_turns", None)
        if not isinstance(turns, dict):
            turns = {}
        key = self._variation_key(state)
        if key:
            turns[key] = int(turn)
            state.variation_turns = turns

    def _variation_scene_busy(self, state: WorldState) -> bool:
        """场景闸：她这会儿是不是**正在干正事**（跑着持续动作 / 有计划 / 正在执行）。

        上一版把 ``scene_open`` 接成了"用户口吻是 hug/positive"，那是心情不是场景，
        所以审计里写的三道闸等于 0/3。这里换成真正可查的状态：
        ``current_action`` / ``current_plan`` / 正在跑的动作都算"手上有事"。
        """

        if getattr(state, "current_action", None) or getattr(state, "current_plan", None):
            return True
        try:
            return bool(self.action_busy(state.session_id))
        except Exception:  # noqa: BLE001 - 场景闸读不出来时按"不忙"处理，别把整轮回复拖垮
            return False

    def _variation_mood(self, state: WorldState) -> str:
        """心情闸：**她自己**心里是不是正好很低（低到不适合逗人）。

        为什么读她自己的 ``valence`` / ``mood`` 而不是用户语气：用户语气已经由
        ``_variation_brief`` 折成 ``context_risk="high"``（冲突轮直接全禁），
        再拿它当"心情"就是同一件事算两遍，而且会让这道闸永远轮不到——
        审计里"心情没接线"就是这么来的。这里只负责收掉 ``playful_tease``
        （见 ``tease_permission`` 的 mood 闸），不否决整轮。

        阈值 0.45 与 ``core.mood.BAND_CUTS`` 对齐：valence 落在「很差 / 偏差」两档
        才算心情低；默认 0.5 是「一般」，不算。
        """

        raw = getattr(state, "valence", 0.5)
        try:
            valence = 0.5 if raw is None else float(raw)
        except (TypeError, ValueError):
            valence = 0.5
        mood = str(getattr(state, "mood", "") or "").strip()
        if valence < 0.45 or mood in self._VARIATION_LOW_MOOD_WORDS:
            return "negative"
        return ""

    def _variation_turn_failed(self, state: WorldState) -> bool:
        """失败回合闸：从她上一次开口之后，有没有没做成的工具 / 动作。

        只在 ``recent_events`` 这条**她自己的流水账**里往回找，遇到 ``bot_spoke``
        （她上一次开口）就停：再往前的是上一轮，不该影响这一轮要不要损人。

        2026-10-26 加时间窗：``bot_spoke`` 只在**主动开口**时写入，被动回复不写。
        所以她只要失败一次、之后没主动开口，扫描就会一路往回到流水账开头，
        把很久以前的一次失败一直当成「这一轮失败了」——变奏闸被永久粘住，
        每轮都注入「不用反讽也不用玩笑」（线上实测 12/12 命中）。
        现在只在 ``VARIATION_FAILED_WINDOW_SECONDS`` 内认账。
        """

        tick_seconds = float(getattr(self, "tick_seconds", 5.0) or 5.0)
        window_ticks = max(
            1,
            int(round(VARIATION_FAILED_WINDOW_SECONDS / max(1.0, tick_seconds))),
        )
        now = int(getattr(state, "world_time", 0) or 0)
        for item in reversed(list(getattr(state, "recent_events", None) or [])):
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "")
            if kind == "bot_spoke":
                break
            if now - int(item.get("world_time") or 0) > window_ticks:
                break
            detail = item.get("detail")
            if not isinstance(detail, dict):
                continue
            if detail.get("infrastructure"):
                # 环境没就绪、工具根本没被调用（刚启动还没收到消息 / 工具没注册）：
                # 这不是"这一轮失败了"。以前它会把变奏闸锁死、只准她说干巴巴的话，
                # 线上那 71 次全是这一支——跳过，别记成她的挫败。
                continue
            if kind == "tool_result" and detail.get("ok") is False:
                return True
            status = str(detail.get("status") or "").strip().lower()
            if detail.get("ok") is False or status in {"failed", "error", "cancelled"}:
                return True
        return False

    def _variation_turn_actions(self, state: WorldState) -> tuple[list[str], list[str]]:
        """这一轮**真的做成了 / 没做成**的动作（假完成态校验的账本）。

        只认她自己的流水账 ``recent_events``，从后往前、遇到 ``bot_spoke``（上一次开口）
        就停：算的是"这一轮"，不是"历史上做过就算"。做成的进第一个列表，没做成的进
        第二个——假完成态校验会把"没做成"的那些从证据里剔掉（说了没做的事不算做过）。
        """

        done: list[str] = []
        failed: list[str] = []
        for item in reversed(list(getattr(state, "recent_events", None) or [])):
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "")
            if kind == "bot_spoke":
                break
            detail = item.get("detail")
            if not isinstance(detail, dict):
                continue
            ok = detail.get("ok")
            if kind == "tool_result":
                name = str(detail.get("action") or detail.get("tool") or "")
                (done if ok else failed).append(name)
            elif kind in {"action", "move", "chain", "resume"}:
                name = str(
                    detail.get("type") or detail.get("to") or detail.get("schedule") or ""
                )
                (failed if ok is False else done).append(name)
        return done, failed

    def _variation_evidence(
        self, state: WorldState, ctx: MessageContext, *, batch: list[dict[str, Any]], prompt: str = ""
    ) -> list[str]:
        """这一轮"看得见"的东西：她可以引用这里的数字 / 时间 / 已完成的事。

        包含：用户原话（``ctx.text`` + 这一批消息原文）、这一轮的答复提示词、
        她自己的事件流水账（工具结果、动作记录）。**保真校验只认这个**——
        上一版只看 ``brief.known_text``，于是"查到的年份"被当成编造拦下，
        而"记好了""已经发过了"这种假完成态反倒放过去。
        """

        texts: list[str] = [str(getattr(ctx, "text", "") or ""), str(prompt or "")]
        texts.extend(self._record_text(record) for record in batch)
        for item in list(getattr(state, "recent_events", None) or [])[-20:]:
            if isinstance(item, dict):
                texts.append(json.dumps(item.get("detail") or {}, ensure_ascii=False))
        return [text for text in texts if text]

    def _plan_variation(
        self, state: WorldState, ctx: MessageContext, *, batch: list[dict[str, Any]]
    ) -> tuple[TeaseGate | None, ResponseBrief | None]:
        """这一轮**能不能**损一句：``(许可, brief)``；配置关着就是 ``(None, None)``。

        跟上一版的分工正好反过来：这里不再掷骰子挑策略，也不再自己拼指令——只回答
        "这一轮允不允许损、允许哪几种风格"。要不要损、损哪一句，由模型在自己的
        JSON 里用 ``tease`` 写（用户 m00001 的 C）。冷却和频率仍然在这里当护栏。
        """

        section = getattr(self.world, "variation", None)
        if section is None or not bool(getattr(section, "enabled", False)):
            return None, None
        relationship = self._variation_relationship(state, ctx)
        magnitude = str(getattr(section, "magnitude", "") or "light")
        brief = self._variation_brief(
            state,
            ctx,
            batch=batch,
            relationship=relationship,
            magnitude=magnitude,
        )
        signal = self.tone_signal(state, ctx.text)
        feedback: tuple[dict[str, str], ...] = ()
        if signal == "negative":
            # actor 必须写清是对方：她自己的反话不许回来当"用户负面反馈"
            feedback = ({"actor": "user", "verdict": "negative"},)
        gate = tease_permission(
            brief,
            recent_feedback=feedback,
            relationship=relationship,
            last_variation_turn=self._variation_last_turn(state),
            turn_index=int(getattr(state, "chat_seq", 0) or 0),
            rate=float(getattr(section, "rate", 0.15) or 0.0),
            min_gap=int(getattr(section, "min_gap_turns", 3) or 0),
            # ``scene_open`` 是**旧有的收放**语义（对方这一轮是亲昵 / 正面的，才放开
            # playful_tease、mock_formal 这两种更"敢"的风格）。B4 说的"场景闸"是另一件事
            # ——她手头正忙着要紧事就不打趣——由 ``busy`` 单独表达，两者别混成一个参数。
            scene_open=signal in {"hug", "positive"},
            busy=self._variation_scene_busy(state),
            mood=self._variation_mood(state),
            failed=self._variation_turn_failed(state),
        )
        return gate, brief

    def _topic_steer_section(self) -> Any:
        """``world.topic_steer``（旧的 ``world.json`` 没有这一段时是 ``None``）。"""

        return getattr(self.world, "topic_steer", None)

    def _topic_steer_enabled(self) -> bool:
        section = self._topic_steer_section()
        return bool(section is not None and getattr(section, "enabled", False))

    def _topic_follow_ticks(self) -> int:
        section = self._topic_steer_section()
        return max(1, int(getattr(section, "follow_ticks", topic_steer.STEER_FOLLOW_TICKS) or 1))

    def _topic_drop_ticks(self) -> int:
        section = self._topic_steer_section()
        return max(1, int(getattr(section, "drop_ticks", topic_steer.STEER_DROP_TICKS) or 1))

    def _topic_kind_hint(self, ctx: MessageContext) -> str:
        """提示词阶段的回合类型**预估**：只往"不许拐"的方向收紧。

        真正的权威判定是模型在回复 JSON 里写的 ``request.kind``（见
        :meth:`_apply_topic_steer`）：那边 ``help`` / ``urgent`` 一律忽略 ``own``。
        这里猜错只会让她**少一个可选字段**，既不会让她少做事，也不会吞掉发言。

        为什么不在这里读模型：拼提示词的时候这一轮的 JSON 还没生成，引擎手上
        没有任何"这一轮是求助还是闲聊"的语义信号（``ctx.router`` 只标"这句是不是
        冲她说的"）。所以只认最硬的几个字面信号，其余一律按 ``chat``。
        """

        text = " ".join(str(getattr(ctx, "text", "") or "").split())
        if not text:
            return "chat"
        for mark in ("救命", "急事", "很急", "马上要", "立刻要", "来不及", "赶紧"):
            if mark in text:
                return "urgent"
        for mark in ("帮我", "帮忙", "替我做", "麻烦你", "给我做", "帮我查", "帮我写"):
            if mark in text:
                return "help"
        return "chat"

    def _topic_turn_serious(self, state: WorldState, ctx: MessageContext) -> bool:
        """这一轮该不该收着（正经 / 他正难受 / 刚叫停）：收着就不许拐走。"""

        try:
            if self._user_is_hurting(state):
                return True
            return bool(
                self._banter_gate(
                    state,
                    "private" if bool(getattr(ctx, "is_private", False)) else "group",
                )
            )
        except Exception:  # noqa: BLE001 —— 判不出来就当不正经，别把回复卡掉
            return False

    def _plan_topic_steer(
        self, state: WorldState, ctx: MessageContext, *, kind: str = ""
    ) -> topic_steer.SteerPermission:
        """规则层的唯一输出：``allowed`` + 被哪一道闸挡住 + 候选（不调模型）。"""

        section = self._topic_steer_section()
        if section is None:
            return topic_steer.SteerPermission(False, "disabled", (), "话题层没配置")
        try:
            return topic_steer.steer_permission(
                state,
                kind=str(kind or self._topic_kind_hint(ctx)),
                serious=self._topic_turn_serious(state, ctx),
                turn_failed=self._variation_turn_failed(state),
                now=self._now(),
                enabled=bool(getattr(section, "enabled", False)),
                cooldown_turns=int(
                    getattr(section, "cooldown_turns", topic_steer.STEER_COOLDOWN_TURNS) or 0
                ),
                daily_cap=int(
                    getattr(section, "daily_cap", topic_steer.STEER_DAILY_CAP) or 0
                ),
            )
        except Exception as exc:  # noqa: BLE001 —— 闸门宁可少开，也不能把回复卡掉
            self._log("debug", f"话题层的许可没算出来，这一轮不拐：{exc}")
            return topic_steer.SteerPermission(False, "error", (), "许可算不出来")

    async def _record_topic_steer(
        self,
        state: WorldState,
        phase: str,
        row: Any,
        *,
        tick: int,
        outcome: Any = None,
        reason: str = "",
    ) -> None:
        """``topic_steer`` 的四种落点共用一次日志：created / reminded / followed / dropped。"""

        data = dict(row or {})
        await self._log_event(
            state,
            "topic_steer",
            {
                "phase": str(phase or ""),
                "own": str(data.get("own") or ""),
                "text": str(data.get("text") or "")[:120],
                "tick": int(tick or 0),
                "session": str(data.get("session") or state.session_id or ""),
                "move": str(data.get("move") or "own"),
                "reason": str(reason or ""),
            },
            outcome=outcome,
        )

    async def _apply_topic_steer(
        self,
        state: WorldState,
        ctx: MessageContext,
        parsed: Any,
        *,
        outcome: Any = None,
    ) -> None:
        """事后把话题层的决定落地（**不改这一轮的动作**：只记账 + 写待兑现）。

        顺序：先看她有没有**接着说**挂着的那件事（转 ``followed``），再看这一轮
        要不要拐一条新的（``own`` 必须在候选里、且这一轮仍被允许）。
        任何一条不成立都只是"按接话处理"，绝不删她说的字。
        """

        if not self._topic_steer_enabled():
            return
        move, own = topic_steer.normalize_move(getattr(parsed, "topic", None))
        say_text = " ".join(
            str(text)
            for item in list(getattr(parsed, "actions", None) or [])
            if str(getattr(item, "type", "") or "") == "say"
            for text in list(getattr(item, "messages", None) or [])
        )
        gate = self._plan_topic_steer(
            state, ctx, kind=str(getattr(parsed, "request_kind", "") or "")
        )
        allowed = set(gate.cand_texts())
        tick = int(getattr(state, "world_time", 0) or 0)
        row = topic_steer.pending(state)
        # 1) 她这一轮真的接着说下去了（自己又用了 own，或者正文提到了那件事）
        if topic_steer.is_pending(row):
            target = str(row.get("own") or "")
            hit = (
                move == "own"
                and bool(own)
                and (own == target or topic_steer.mentions(target, own))
            ) or topic_steer.mentions(say_text, target)
            if hit:
                row = topic_steer.mark_followed(row, tick=tick, reason="mentioned")
                topic_steer.write_pending(state, row)
                await self._record_topic_steer(
                    state, "followed", row, tick=tick, outcome=outcome, reason="她自己接着说下去了"
                )
                self._log("debug", "话题层：挂着的「%s」她自己接上了" % target)
                row = {}
        if move != "own":
            return
        # 2) 这一轮要拐一条新的：许可 + 候选必须都站得住
        if not gate.allowed:
            self._log(
                "debug",
                "话题层：这一轮不许拐（%s），topic.own 按 follow 处理"
                % (gate.blocked_by or "未知"),
            )
            return
        if own not in allowed:
            self._log("debug", "话题层：topic.own 不在候选里（%r），按 follow 处理" % own)
            return
        if topic_steer.is_pending(row) and str(row.get("own") or "") == own:
            # 同一件事已经挂在账上了：不重复开，也不重复占冷却
            return
        if row and str(row.get("own") or "") != own:
            # 她又拐到另一件事上了：上一件就当放弃（否则永远挂着，也永远不算"明确放弃"）
            old = topic_steer.mark_dropped(row, tick=tick)
            topic_steer.write_pending(state, old)
            await self._record_topic_steer(
                state, "dropped", old, tick=tick, outcome=outcome, reason="她又拐到别的事上了"
            )
        fresh = topic_steer.open_pending(
            state,
            own=own,
            text=say_text,
            tick=tick,
            session=str(ctx.session_id or ""),
            follow_ticks=self._topic_follow_ticks(),
        )
        topic_steer.write_pending(state, fresh)
        topic_steer.note_move(
            state,
            now=self._now(),
            turn=int(getattr(state, "chat_seq", 0) or 0),
            own=own,
            session=self._variation_key(state),
        )
        await self._record_topic_steer(state, "created", fresh, tick=tick, outcome=outcome)

    async def _sweep_topic_steer(self, state: WorldState) -> None:
        """tick 里跑：把"拐走之后有没有下文"结算掉（提醒一次 → 再没提就明确放弃）。"""

        if not self._topic_steer_enabled():
            return
        row = topic_steer.pending(state)
        if not row:
            return
        tick = int(getattr(state, "world_time", 0) or 0)
        verdict = topic_steer.tick_verdict(
            row, tick=tick, drop_ticks=self._topic_drop_ticks()
        )
        if verdict == "remind":
            fresh = topic_steer.mark_reminded(row, tick=tick)
            topic_steer.write_pending(state, fresh)
            await self._record_topic_steer(
                state, "reminded", fresh, tick=tick, reason="到点还没接着说，下一轮提醒一次"
            )
            self._log(
                "debug", "话题层：拐到「%s」之后还没接着说，下一轮提醒一次" % fresh.get("own")
            )
            return
        if verdict == "drop":
            fresh = topic_steer.mark_dropped(row, tick=tick)
            topic_steer.write_pending(state, fresh)
            await self._record_topic_steer(
                state, "dropped", fresh, tick=tick, reason="提醒过又过了一个窗口，没再提起"
            )
            self._log("debug", "话题层：拐到「%s」之后一直没下文，标成放弃" % fresh.get("own"))

    def style_for(
        self, state: WorldState, session_id: str, *, direct: bool = False
    ) -> tuple[StyleCell | None, int, str]:
        """这一轮的表达方式：（格子、生效句数上限、进提示词的文字）。

        句数上限取**更严格者**：配置上限、格子上限、群聊硬顶（2 条），
        再加上"最近话太密"时的收紧——两条指令同时出现时不能互相抵消。

        ``direct``：这一轮是**有人正在跟她说话**（@ / 私聊 / 顺着话题对她说）。
        话太密时只提醒"短一点"，不再把她按到"能不说话就不说"——那样看着很呆。
        """

        configured = int(self.world.limits.max_messages_per_say or 3)
        if not bool(getattr(self.world, "style_injection", True)):
            state.last_style_cell = ""
            state.last_say_limit = max(1, configured)
            return None, state.last_say_limit, ""
        cell = cell_for(state.affect, state.valence)
        group = self.chat_is_group(session_id)
        limit = min(configured, cell.say_limit, 2 if group else 3)
        if self.speech_density_hint(state, direct=direct) and not direct:
            limit = min(limit, 1)
        limit = max(1, limit)
        state.last_style_cell = cell.key
        state.last_say_limit = limit
        # 长期低落时补一句"想自己待会儿"：安全阀是行为倾向，不是给她安排动作
        note = ""
        if float(state.valence) < 0.35:
            note = SELF_CARE_NOTE
        return cell, limit, render_style_block(
            cell, say_limit=limit, group=group, note=note
        )
