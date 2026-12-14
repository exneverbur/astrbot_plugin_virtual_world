"""虚拟世界引擎：把配置、状态、决策、动作、记忆串起来。

这是整个插件的核心 seam（见 docs/dev.md 的「本地验证与测试」一节），只依赖 core/ports.py 里的 Protocol，
因此可以在没有 AstrBot 的环境里完整测试。

职责边界：
- 接管回复（被 @ 时）：自己组装提示词、自己调 LLM、自己执行动作并发送；
- 自主行为（日程、发呆、主动搭话）：同样自己调 LLM、自己发消息。
  两条路径互斥，接管失败不交回主人格。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import hashlib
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

from .action_discovery import (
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
from .action_registry import (
    CONFLICT_EXT_SHADOWED,
    ActionRegistry,
    build_registry_from_host,
    definition_revision as registry_definition_revision,
    source_label as registry_source_label,
)
from .action_selection import (
    PURPOSE_TEXT,
    build_candidates as build_action_candidates,
    filter_eligible as filter_action_candidates,
    layer_view as action_layer_view,
    reselect_once as reselect_action_once,
    select_from_view as select_action_from_view,
)
from . import idle_activity as idle_pool
"""无聊上网池（T20）：池子的过滤与抽签是纯逻辑，引擎只负责喂时钟和留痕。"""
# B3/B4：任务账本（纯逻辑）、工具分档与产物路径策略、产物磁盘那一半。
# 用模块名而不是散开的符号：`allowed_tools` / `build_task` 这类名字在引擎里太容易被
# 别的同名东西顶掉（`tool_policy.allowed_tools` 就已经在用了），写全来源最稳。
from . import agent_artifacts as agent_files
from . import agency as agency_rules
from . import intention_policy
from . import commitments as commitment_rules
from . import agent_tasks as agent_ledger
from .agent_executors import AstrBotExecutor, Execution, ExecutionRequest, ExecutorRegistry
from .agent_local_cli import LOCAL_EXECUTORS, SETTINGS_KEY, settings_from, text_bundle, TEXT_OUTPUTS
from . import experience_ledger
from .calltrace import CallTrace
from . import tool_catalog
from . import action_purpose
from . import task_bridge
from . import task_questions
from . import knowledge
from . import knowledge_card
from . import knowledge_review
from . import context_pack
from . import skills as skill_policy
from . import experience_miner
from . import tool_legacy
from . import delivery
from . import followup
# VW-T19：「在看的剧」这类连载进度（JSON 记录、集数单调推进）的纯逻辑
from . import serial_state
from . import history_lookup
from . import plugin_forge as forge
from . import agent_tools as agent_policy
from .config_index_queue import ConfigIndexHandler, ConfigIndexQueue
from .config_store import ConfigStore
from .cron import occurrences_between, parse as parse_cron
from .db import (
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
from .defaults import DEFAULT_AGENT_MAX_STEPS, DEFAULT_WEATHER_PROMPT
from .decider import DESIRE_CUDDLE, Decider, reply_willingness
from .engagement import EngagementTracker
from .events import (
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
from .generation_topics import GenerationTopicContext, GeneratedSpeechSegment, bind_generation_actions
from . import json_actions
from .json_actions import (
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
from . import memory_supersede
from .memory import INNER, INTERACTION, SCENE, MemoryEngine
from .models import (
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
from .nickname import compute_nickname, should_update
from .pathfinding import find_path, nearest_node, path_ticks, travel_cost
from .planner import active_plan, advance, create_plan, peek_step
from .consolidate import Consolidator
from .consolidate_jobs import (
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
from .profile import ProfileStore
from .prompt import (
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
from .typo import apply_typo_to_messages
from .timeline import render_event
from .topic_prefetch import (
    DEFAULT_PREFETCH_INTERVAL_SECONDS,
    DEFAULT_PREFETCH_TTL_SECONDS,
    PrefetchScheduler,
    QueryVectorCache,
)
from .ports import (
    SEND_ACCEPTED,
    SEND_DELIVERED,
    SEND_UNKNOWN,
    SEND_FAILED,
    AgentRunnerPort,
    AgentStepRecord,
    CardResult,
    SendReceipt,
    ToolCallResult,
    as_receipt,
)
from .capture import (
    CAPTURE_COMMAND,
    CAPTURE_EXTENSION,
    CAPTURE_REPLY,
    CaptureLedger,
    capture_identity,
)
from .response_variation import (
    DIRECT_LEAD,
    ResponseBrief,
    TeaseGate,
    tease_lead,
    tease_permission,
    validate_variation,
)
from . import topic_steer
from .experience import (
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
from .media_store import (
    ContentTooLargeError,
    MediaError,
    MediaStore,
)
from .meme_settings import (
    CONFIG_DISABLED,
    DAY_LIMITED,
    GATE_OK,
    RATE_LIMITED,
    SEND_LIMIT,
    STATE_UNKNOWN,
)
from .meme_store import (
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
from . import meme_scale
from .meme_collect import (
    SOURCE_CHAT,
    MemeCollectStore,
    collect_settings,
    render_sheets,
)
from .source_events import (
    Share,
    build_visibility,
    chat_row_to_source_event,
    share_id_for,
)
from .state import (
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
from .state_dynamics import SOOTHE_VALENCE_BELOW, StateDynamics
from .storage_health import (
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
from .storage_vacuum import (
    DEFAULT_DEADLINE_SECONDS as VACUUM_DEADLINE_SECONDS,
    DEFAULT_MAX_PAGES as VACUUM_MAX_PAGES,
    vacuum_status_line,
)
from .search import (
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
from .weather import (
    WEATHER_KEY,
    WEATHER_TRY_KEY,
    WeatherRecord,
    banner as weather_banner,
    parse_parts,
    prompt_block as weather_prompt_block,
)
from .tool_policy import allowed_tools, is_self_send_tool
from .mood import (
    SELF_CARE_NOTE,
    StyleCell,
    cell_for,
    day_mood_branch,
    day_mood_info,
    keyword_signal,
    roll_day_mood,
    style_block as render_style_block,
)

from .generator import (
    auto_layout,
    clamp_node_count,
    clamp_per_node,
    link_plan,
    parse_generated_actions,
    parse_generated_nodes,
)

from .engine_components import (
    EngineSubsystems,
    subsystems_for,
    SessionSubsystem,
    StateVitalsSubsystem,
    EventsSubsystem,
    SleepDreamSubsystem,
    TopicSubsystem,
    MemeMediaSubsystem,
    ReplySubsystem,
    OutboundContextSubsystem,
    TickScheduleSubsystem,
    ActionAgentSubsystem,
)
from .engine_components._base import (
    AGENCY_UNMET_KINDS,
    AGENCY_UNMET_MODES,
    AGENCY_UNMET_THROTTLE_SECONDS,
    AGENCY_VERBAL_ACTION_TYPES,
    AGENT_READY_NOTE,
    AGENT_SECTION_TASK_LIMIT,
    ASK_ABOUT_CURIOSITY,
    BANTER_GROUP_CAP,
    BANTER_PRIVATE_CAP,
    BANTER_WINDOW_MINUTES,
    CALL_TIMEOUT_SECONDS,
    CANCEL_LOCK_WAIT_SECONDS,
    CANCEL_POLL_SECONDS,
    CANCEL_REQUEST_TTL_SECONDS,
    CAPABILITY_INSPECT_MAX_CHARS,
    DEBUG_ECHO_DEBOUNCE_SECONDS,
    DEBUG_ONLY_ECHO_TYPES,
    DEFAULT_SEARCH_TOPIC,
    DEFAULT_TICK_SECONDS,
    DELIVERY_MISS_TTL,
    DELIVERY_TARGET_THROTTLE_SECONDS,
    DESIRE_TEASE_CEIL,
    DESIRE_TEASE_FLOOR,
    DIRECT_MERGE_MAX_SECONDS,
    DIRECT_MERGE_WINDOW_SECONDS,
    EVENT_HOOK_META_WORDS,
    EVENT_NEUTRAL_HOOK,
    EVENT_NEUTRAL_STAKE,
    EVENT_QUALITY_FATAL,
    EVENT_ROLL_MAX_GAP_HOURS,
    EVENT_STAKE_CLICHES,
    EXTENSION_LAYER_HEADING,
    FAILURE_HINT,
    HistoryLookupOutcome,
    IDLE_SKIP_REASONS,
    IDLE_SKIP_THROTTLE_SECONDS,
    IMAGE_REACTION_LATE_GRACE_SECONDS,
    INCOMING_DUPLICATE_WINDOW_SECONDS,
    INTERRUPT_STREAK_MAX,
    INTERRUPT_STREAK_WINDOW_SECONDS,
    LAYERED_COMMAND_EVENT_KINDS,
    LAYERED_COMMAND_QUIET_SECONDS,
    LAYERED_SKIP_ACTIONS,
    MAX_GROUP_IMAGES,
    MEDIA_CACHE_FAILURE_KEEP,
    MEMORY_REFUSAL_HINTS,
    MERGE_MAX_RESTARTS,
    MERGE_MAX_TEXTS,
    MERGE_WINDOW_SECONDS,
    MessageContext,
    NEGATIVE_TONE_FRESH_HOURS,
    NEGATIVE_TONE_STREAK_SCALE,
    NEGATIVE_VALENCE_LOW_LINE,
    NEGATIVE_VALENCE_ROUND_CAP,
    NEGATIVE_VALENCE_ROUND_WINDOW,
    OUTDOOR_HINT_HOURS,
    PAUSE_MAX_TICKS,
    PENDING_IMAGE_KEEP,
    PROMPT_SNAPSHOT_KEEP,
    READ_CACHE_SECONDS,
    READ_PASSAGE_CHARS,
    REPLY_GUARD_RETRIES,
    REPLY_INTERRUPTED,
    REPLY_LLM_WAIT_SECONDS,
    REPLY_MUTED,
    REPLY_REPAIR_SYSTEM,
    REPLY_REPAIR_TIMEOUT,
    REPLY_REPAIR_WARNING_MARKS,
    ReplyOutcome,
    SEARCH_BUDGET_SECONDS,
    SEARCH_CACHE_SECONDS,
    SEARCH_LOG_KEY,
    SEARCH_LOG_MINUTES,
    SEARCH_MODEL_SECONDS,
    SEARCH_QUERY_RULES,
    SEARCH_RETRY_EXTRA_SECONDS,
    SEMANTIC_RECALL_SCAN_FACTOR,
    SEMANTIC_RECALL_SCAN_LIMIT,
    SEMANTIC_SCORE_BONUS_WEIGHT,
    SEND_LIKE_EVENT_TYPES,
    SOLO_ACTION_DENY_IDS,
    STATE_LOCK_WAIT_SECONDS,
    SleepReply,
    TONE_INTIMACY_CEIL,
    TONE_INTIMACY_FLOOR,
    TickOutcome,
    VARIATION_FAILED_WINDOW_SECONDS,
    WEBCHAT_PLATFORMS,
    _ARGUMENT_ERROR_MARKERS,
    _BROKEN_TOOL_MARKERS,
    _CN_DIGITS,
    _DEBUG_ECHO_TYPES,
    _DIGEST_MISS_MARKERS,
    _DURATION_PATTERN,
    _EVENT_RATE_DEFAULTS,
    _MEME_FLAG_FALSE,
    _MENTION_NUMBER_RE,
    _PLAN_STEP_IDENTITY,
    _PRIVATE_INTENT_RE,
    _RELATIVE_WHEN,
    _SCHEMA_RESERVED_KEYS,
    _SEMANTIC_DEFAULT_CANDIDATE_LIMIT,
    _SEMANTIC_DEFAULT_CONTEXT_LIMIT,
    _SEMANTIC_DEFAULT_INDEX_REQUEST_TIMEOUT_SECONDS,
    _SEMANTIC_DEFAULT_REQUEST_TIMEOUT_SECONDS,
    _SEMANTIC_DEFAULT_TOTAL_BUDGET_SECONDS,
    _SEMANTIC_LOUD_REASONS,
    _SEMANTIC_QUERY_MIN_BUDGET_SECONDS,
    _SPOKEN_HOUR,
    _as_float,
    _clean_search_topic,
    _clip_log,
    _clip_text,
    _digest_says_nothing,
    _duration_number,
    _echo_payload,
    _guess_duration_seconds,
    _latest_dream_time,
    _local_path_from_ref,
    _looks_like_argument_error,
    _looks_like_tool_broken,
    _meme_intent_flag,
    _memory_text_hash,
    _one_line_glued,
    _pick_switch,
    _registry_available_in,
    _row_image_refs,
    _same_text,
    _semantic_number,
    _share_content_hash,
    _signed,
    _spoken_hour,
    _squash_name,
    _summarize_batch,
    _thought_text,
    _to_int_or_default,
    is_solo_action,
    normalize_param_schema,
    render_param_text,
)


class VirtualWorldEngine:
    """世界状态机（Facade + 领域子系统组合委托）。"""

    def __init__(
        self,
        *,
        store: ConfigStore,
        db: AsyncDatabase,
        llm=None,
        # Agent 出去办事用的模型（插件配置 `agent_provider_id` 是正主）。
        # 没配就跟主模型走——但必须能说清"是回退来的"，不能让用户以为换了模型。
        agent_llm=None,
        helper_llm=None,
        judge_llm=None,
        context_llm=None,
        creator_llm=None,
        event_llm=None,
        consolidate_llm=None,
        describer=None,
        messenger=None,
        tools=None,
        commands=None,
        persona=None,
        clock=None,
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        decider_interval: float = 300.0,
        debug: bool = False,
        logger=None,
        extensions=None,
        agent_status=None,
        agent_runner: AgentRunnerPort | None = None,
        embedding_runtime=None,
        topic_index_queue=None,
        config_index_queue=None,
    ) -> None:
        self.store = store
        self.db = db
        from .routing_context import RoutingContextStore
        self.routing_context = RoutingContextStore()
        self.routing_sent_sink = None
        # 扩展挂载点：没装扩展时就是个空壳（见 core/extensions.py）
        from .extensions import ExtensionHost

        self.extensions = extensions if extensions is not None else ExtensionHost()
        self.llm = llm
        self.agent_llm = agent_llm or llm
        # 为什么 Agent 用的是这个模型：`agent` = 用户配了、`fallback_main` = 没配跟着主模型
        self.agent_provider_source = "agent" if agent_llm is not None else "fallback_main"
        # 辅助模型：只负责"把意图翻译成工具参数"，留空时复用主模型
        self.helper_llm = helper_llm or llm
        self._has_dedicated_helper_llm = helper_llm is not None
        # 判断模型：「挑一个 / 打分 / 抽字段」这类纯判断走它；没配就跟随打杂模型。
        # 和打杂分开是有原因的——打杂里混着"要文笔"的活（写事件结局、她求助的话），
        # 那些塞给最小的模型会明显掉质量。
        self.judge_llm = judge_llm or self.helper_llm
        # 上下文压缩模型：只负责把较早的群聊压成摘要
        self.context_llm = context_llm or self.helper_llm
        # 内容生成模型：编事件包、以及编辑器里"批量生成动作 / 地点"
        self.creator_llm = creator_llm or self.llm
        # 模型调用的观测账（P0-1）：三类请求分开记，只在内存里、有界、脱敏
        self.call_trace = CallTrace()
        self.config_revision = 0
        # P0-7：最近一次交付体检（块数 / 缺了哪些点 / 缺来源），调试页只读
        self._person_hints: dict[str, dict[str, str]] = {}
        """私聊会话 id -> {user_id, group_id}（用户 m31460：群临时会话要知道"人在哪个群"）。"""
        self._last_delivery: dict[str, Any] = {}
        # 事件模型：写"这件事最后怎么样了"。它决定事件读起来尬不尬，
        # 所以单独留一个槽位——想变强就换它，不用连带换掉别的打杂活。
        self.event_llm = event_llm or self.helper_llm
        # 睡眠整理模型：消化记忆、更新画像、写梦（留空时复用辅助模型）
        self.consolidate_llm = consolidate_llm or self.helper_llm
        # 看图：天气工具返回的图也要读出来（插件那边传 AstrBotVision；没有就跳过图片）
        self.describer = describer
        self.messenger = messenger
        self.tools = tools
        # 指令通道：把别家插件的指令转发出去（「指令触发」型动作用）
        self.commands = commands
        self.persona = persona
        self.clock = clock
        self.tick_seconds = max(1.0, float(tick_seconds))
        self.decider_interval = max(5.0, float(decider_interval))
        self.debug = debug
        self.logger = logger
        # ---- 存储自检 / 写失败留痕 / 瘦身（2026-10 磁盘满事故的护栏）----
        # 事故现场：磁盘写满 → world_state / decision_batches 写不进去 → 异常在
        # `except Exception: pass` 里被吞 → 她**整轮不说话**，用户只看到「她不理我」，
        # 而日志只有几百 K、plugin_data 已经 179 MB，根本查不出来。
        # 这里三件事：写失败记账（last_write_error）、空间看得见（启动 WARN + status）、
        # 每天顺手瘦身一次。全部只警告，不抛、不交回主人格。
        self.write_health = WriteFailureTracker(clock=self._now)
        """最近一次写失败 + 连续失败次数（``/vw status`` 显示，见 storage_health）。"""
        self.last_write_error = None
        """最近一次写失败的刻度（``storage_health.WriteFailure``）；没失败过是 None。"""
        self._write_notice_at: dict[str, float] = {}
        """各会话上次补「写库失败」提示的时刻（内存节流，进程重启失效可接受）。"""
        # ---- 无聊上网池（T20）：键永远写成 ``(会话, 动作 id)`` ----
        # 读写都只走 `_idle_last_used` / `_idle_note_pick` 两个口子，别的地方不许
        # 自己拼键——以前出过"写的时候用 ctx 的 id、读的时候用 state 的 key"那种
        # 键对不上的 bug，冷却看起来永远不生效。
        self._idle_cooldowns: dict[tuple[str, str], float] = {}
        """``(会话, 动作 id) -> 上次抽中它的时刻``：同一个动作自己的冷却。"""
        self._idle_last_at: dict[str, float] = {}
        """``会话 -> 上次从池子里抽中动作的时刻``：两次之间的最小间隔（``min_gap_minutes``）。"""
        self._idle_last_action: dict[str, str] = {}
        """``会话 -> 上次抽中的动作 id``：不允许连着两次抽中同一个。"""
        self._idle_skip_at: dict[tuple[str, str], float] = {}
        """``(state.session_id, reason) -> 上次写 idle_skip 的时刻``：同因 10 分钟节流。"""
        self._agency_unmet_at: dict[tuple[str, str], float] = {}
        """``(会话, reason) -> 上次写 agency_unmet 的时刻``：同因 10 分钟节流。"""
        self._storage_report: StorageReport | None = None
        self._storage_report_at = 0.0
        self._storage_maintain_day = ""
        self._storage_maintain_at = 0.0
        """上次**真的**跑完存储维护的时刻（编辑器「存储」一节显示；内存态，重启就空）。"""
        self._orphan_reap_at: float | None = None
        """上次回收孤儿决策批次的时刻（``None`` = 还一次都没跑过）。"""
        self._vacuum_convert_checked = False
        """「一次性切增量回收」试过没有：启动后第一次维护试一次，之后不再试。"""
        self._vacuum_last: dict[str, Any] | None = None
        """最近一次增量回收的统计（``/vw status`` 那行用；内存态，重启就空）。"""
        self._bind_write_error_sink()
        # agent 能力开关在插件实例上（main.py），引擎不反向依赖它：
        # 插件侧传一个无参回调进来，返回值原样并入 :meth:`agent_section` 的默认段。
        self.agent_status = agent_status
        self.agent_executors = ExecutorRegistry(self.db)
        self.agent_executors.configure({}, self._data_dir)
        self.agent_executor_settings_lock = asyncio.Lock()
        self.agent_runner = agent_runner
        # 阶段B1（WP3）：语义候选召回的注入点。两个都是 None = 关闭，此时
        # :meth:`query_topic_candidates` 的覆盖键、取值与排序与 A 阶段**逐字节相同**
        # （不查向量表、不问宿主、不改一句话）。
        #
        # * ``embedding_runtime``：鸭子类型的嵌入适配器，只需要
        #   ``async def embed(texts, *, provider_id, space) -> EmbeddingBatch``
        #   （B0 的 ``core/models.py`` ``EmbeddingBatch``；失败批次 ``vectors=()``）；
        # * ``topic_index_queue``：``core/embedding_index.py`` 的 ``TopicIndexQueue``
        #   （canonical API：``enqueue`` / ``run_batch`` / ``pending_count`` / ``clear``
        #   / ``rescan`` / ``configured`` / ``space_fingerprint``）。
        #
        # 索引的**写**是队列自己的事（登记谈资时入队、tick 里驱动批量），召回路径只读。
        # 同 query 的搜索结果缓存（见 SEARCH_CACHE_SECONDS）：只放内存，重启就空。
        self._search_cache: dict[str, tuple[float, list[Any]]] = {}
        # 群的位分（群主 / 管理员 / 她自己是什么）：内存缓存，收到群消息时刷新
        self._group_roles: dict[str, tuple[float, dict[str, Any]]] = {}
        self.embedding_runtime = embedding_runtime
        self.topic_index_queue = topic_index_queue

        # A6：配置异步整理队列（A4 的 ``ConfigIndexQueue``）的驱动点。
        #
        # 队列自己**不起定时器**（A4 的设计），所以"谁开动它"必须有人管：这里由
        # ``tick()`` 每拍按小预算驱动一次（见 :meth:`_drive_config_index`）。
        #
        # * ``config_index_queue``：插件（``main.py``）那边已经有一个队列（A5 的
        #   保存入口用它入队）就注入进来，本模块**复用同一个实例**——同一个 kind
        #   只能有一个处理器，重复注册会让"谁在跑"说不清；
        # * 不注入：本模块**懒建**一个（同一个库、同一个 kind），于是在没有插件层
        #   的离线测试里也能整条跑通。懒建**不产生任何调用**（构造函数只声明处理器）。
        self.config_index_queue = config_index_queue
        self._config_index_queue_built: Any = None
        self._config_index_recovered = False
        """重启恢复（``recover``）是不是已经跑过一次：一拍一次太浪费，跑一次就够。"""
        self._config_index_debug: dict[str, Any] = {}
        """最近一次整理批次的账（编辑器调试输出读它，见 :meth:`config_index_debug`）。"""
        self._auto_tidy_last = 0.0
        """上一次**自动**扫"哪些动作还缺简述"的时间（用户 m29086：睡眠期间自动整理）。"""
        self.auto_tidy_enabled = True
        """自动整理开着没有。整理是后台活、复用打杂模型；关掉就是"只在页面上手动点"。

        给测试留的开关：桩模型只有几条排队回复，后台整理排进去的活会把它们吃掉，
        把"她这一拍说了什么"的用例搅乱。
        """
        self._auto_tidy_debug: dict[str, Any] = {}
        """最近一次自动整理扫出了什么（页面与调试输出读它，见 :meth:`auto_tidy_section`）。"""
        self._knowledge_tidy_last = 0.0
        """上一次整理"今天学到的"（经验/流程）的时间（用户 m30450 第 5 条）。"""
        self._knowledge_tidy_debug: dict[str, Any] = {}
        """最近一次知识整理的结果（Agent 页「学习状态」标签读它）。"""
        self._capability_index_cache: tuple[int, ActionRegistry] | None = None
        """``(配置版本号, 注册表视图)``——**只在 reload_config 之后重算**。

        为什么要缓存：``build_registry`` 要把 70 多条定义各自序列化一遍算哈希，而
        每轮（每个会话、每一次续接）都要用同一份视图。定义对象在两次 reload 之间
        不会被改（用户改配置走的是"存盘 + reload"那条路），所以按 reload 失效是
        安全且够省的。

        **为什么不拿 ``id(world)`` 当键**：旧世界对象在 reload 之后会被回收，新对象
        完全可能被分配到同一个地址——那时 ``id`` 相同、缓存却指向旧世界的定义，
        于是"后台刚写回的简述"在视图里看不见（真踩过：测试里表现为写回成功但视图
        仍判 ``empty``）。版本号只增不减，没有这种巧合。
        """

        self._capability_index_revision = 0
        """配置版本号：``reload_config`` 每跑一次 +1（注册表缓存的唯一失效依据）。"""
        self._capability_views_cache: tuple[int, list[Any]] | None = None
        """``(配置版本号, 发现视图列表)``——理由见 :meth:`_capability_views`。"""

        self._capability_index_debug: dict[str, Any] = {}
        """最近一次索引渲染的账（截了谁、为什么、占多少字符）——调试输出读它。"""

        # 周期预热（用户 m18513）：把「这个会话最近的实义用户话」提前算成查询向量存起来，
        # 回话时命中就省掉一次等供应商的 3~4 秒（详见 :meth:`_schedule_topic_prefetch`）。
        # 全是内存结构、只在单事件循环里用：
        #
        # * ``_topic_prefetch_cache``：查询文本 → 向量（键由 ``query_cache_key`` 带上
        #   配方版本与 provider / 空间指纹，换了就不会命中）；
        # * ``_topic_prefetch``：冷却 + 轮转，决定这一拍预热哪个会话；
        # * ``_topic_prefetch_tasks``：正在飞的预热任务（同一个会话不重复起）；
        # * ``_semantic_chat_snapshot``：tick 里顺手存下的最近聊天快照，预热靠它
        #   构造查询文本——不额外读库、不额外拿世界状态锁、不额外写状态。
        self._topic_prefetch_cache = QueryVectorCache()
        self._topic_prefetch = PrefetchScheduler()
        self._topic_prefetch_tasks: dict[str, asyncio.Task] = {}
        self._semantic_chat_snapshot: dict[str, list[Any]] = {}

        self.world: WorldConfig
        self.schedules = None
        self.sessions = None
        self.load_warnings: list[str] = []
        self._sessions_index: dict[str, SessionDef] = {}
        # 临时会话（用户 m00001）：她私聊出去、原本没配过的人，自动接管一阵子。
        # 真相在 temp_sessions 表；这里是内存镜像——``_record_user_message`` /
        # ``_note_presence`` 这些同步路径也要判"这条会话要不要写档案"。
        self.temp_sessions: dict[str, dict[str, Any]] = {}
        self._temp_loaded = False
        """临时会话表读过没有（一次就够，写的时候同步更新镜像）。"""
        self._locks: dict[str, asyncio.Lock] = {}
        self.captures = CaptureLedger()
        """阶段A3：发言捕获账（四类入口各记一次，按身份去重）。

        用来回答"别人的话我们看见了吗"和"有没有把别人的话算成她自己的动作"。
        **不是**她自己的记忆：记忆仍然是 ``recent_chat`` + ``shares``。
        """
        self._state_versions: dict[str, int] = {}
        """每个「她」的状态版本：``save_state`` 每落库一次 +1。

        慢调用期间「让出世界状态锁再回来」时靠它判断这中间有没有别人改过状态：
        改过就重新读一遍（见 :meth:`state_lock_yielded`），没改就接着用手里这份。
        """
        self._action_in_flight: dict[str, int] = {}
        """正在跑动作的会话计数（见 :meth:`action_in_flight`）。

        世界时钟那一拍里「会驱动动作」的几段（推进持续动作 / 推进计划 / 落地决策 /
        临睡期 / 事件动作）看到它就跳过：同一件事已经有另一条路在做，再推一次就是把
        同一步做两遍（或者把刚起头的动作收掉）。数值演化照常走。
        """
        self._last_decider_at: dict[str, float] = {}
        self._last_presence_at: dict[str, float] = {}
        self._event_writes: dict[str, int] = {}
        # 阶段A3：没有平台 id 的投递靠它保证身份唯一（见 capture_code）
        self._capture_seq: int = 0
        # 阶段C：谈资池与"我来说这件事"的租约（进程内索引，见 _topic_pool）
        self._topic_pool: TopicPool | None = None
        self._followup_claims: FollowupCoordinator | None = None
        self._topics_loaded: bool = False
        """谈资池是不是已经从库里读过了（只读一次，之后靠内存索引）。"""
        self._log_once_at: dict[str, float] = {}
        """限频日志：``key → 上次真的记下来的时刻``（见 :meth:`_log_throttled`）。

        为什么需要它：许可读不出来时会**每一轮**都失败（比如库被锁），
        不限频就会把日志刷成一片，反而看不见真正的原因。
        """
        self._history_writes: dict[str, int] = {}
        # 阶段B：本地媒体资产库（懒建，见 media_store()）
        self._media_store: MediaStore | None = None
        self._media_signature: tuple[Any, ...] | None = None
        # M2：表情包收藏层（懒建，见 meme_store()）
        self._meme_store: MemeStore | None = None
        self._meme_store_world: Any = None
        # 攒图评审（用户 2026-10-24）：候选池 + 评审规划（懒建，见 meme_collect_store()）
        self._meme_collect: MemeCollectStore | None = None
        self._meme_collect_world: Any = None
        #: 每个会话最近一张"已评审过"的候选清单指纹，避免同一批在没结果的 tick 里重拼
        self._meme_collect_attempts: dict[str, float] = {}
        # M3：按天维护（清过期展示记录）已经跑过的世界本地日，同一天只跑一次
        self._meme_maintenance_day: str = ""
        # B3：同一会话**同时只允许一个** Agent 任务（照 `action_in_flight` 的写法：
        # 纯字典、不新造锁）。键是 `state_key(session_id)`——同组的会话算同一个她。
        self._agent_task_in_flight: dict[str, bool] = {}
        # 2026-10-21（用户 m10183）：任务跑到一半用户叫停 / 改口。
        # 会话键 → 正在跑的 task_id；task_id → {"cancel": True, "amend": "新的要求"}。
        # 只放内存：重启后残留任务本来按「被中断」收尾，没必要把"等一句话"持久化。
        self._agent_task_ids: dict[str, str] = {}
        self._agent_task_control: dict[str, dict[str, Any]] = {}
        # 2026-10-22：同一任务里重复提交**完全一样**的插件草稿（同 slug、同文件、同
        # 内容）只回一句"这步做过了"，不重复写盘、也不吃步数预算——真机上她会把
        # 同一份草稿反反复复交上去，直到步数见底。键：task_id → {slug: 文件指纹}；
        # 只放内存，任务收尾时一起清掉。
        self._agent_draft_seen: dict[str, dict[str, str]] = {}
        # B3：任务号里的序号（同一毫秒内不撞，见 `agent_ledger.new_task_id`）
        self._agent_task_seq: int = 0
        # B3：启动收尾（没落终态的任务按 interrupted 收掉）是不是已经跑过了
        self._agent_recovery_done: bool = False
        # B4：产物按天维护已经跑过的世界本地日，同一天只跑一次
        self._agent_maintenance_day: str = ""
        self._media_semaphores: dict[int, asyncio.Semaphore] = {}
        self._event_ids: dict[str, int] = {}
        """每个会话最后写入的事件 id，用来给「把动作发到群里」划一条起跑线。"""
        self._pending_echo: dict[str, list[str]] = {}
        # 平台报上来的群名（拿不到就只用号码 / 编辑器里的备注）
        self._session_names: dict[str, dict[str, Any]] = {}
        """回复路径之外产生的调试回显，等下一次发送时带出去。"""
        self._filled_params: dict[tuple[str, str], dict[str, Any]] = {}
        self.debug_sink = None
        """调试行"立刻发到群里"的通道（由适配层注入；没注入就攒到收尾一起发）。"""

        self.say_sink = None
        """她"先说的那几句"在慢动作之前立刻发出去的通道（同上）。

        没有它的话，「坐好等我两分钟～」要等整段检索跑完，和结果一起冒出来——
        群里看起来就是她半天不吭声、然后一口气说三句。
        """
        """实时调试通道：插件层注入 ``async (session_id, message) -> bool``。

        有它的时候，调试回显在**发生的事情当时**就发出去（不再是整轮跑完才一起发）；
        测试里没有这个通道，就退回"挂到 outcome 上、收尾批量发"的老办法。
        """
        self._echoed_ids: dict[str, set[int]] = {}
        """已经实时发过的事件 id：收尾那次批量回显要跳过，不然会重复。"""
        self._echo_debounce: dict[tuple[str, str, str], float] = {}
        """``(会话, 事件类型, 工具名) -> 上次发的时间``：同一串调用只发第一条。"""
        self._read_cache: dict[str, tuple[float, str]] = {}
        """URL -> (写入时刻, 正文)，抓过的网页短期内不再重复抓。"""

        self._delivery_at: dict[tuple[str, str], float] = {}
        """``(会话, 路径:原因) -> 上次写落点事件的时刻``：``delivery_target`` /
        ``delivery_skipped`` 的限流表（内存态，重启清零可接受，见
        ``DELIVERY_TARGET_THROTTLE_SECONDS``）。"""

        self._image_captioned: dict[str, float] = {}
        """已经转述过的图（按图片地址记）：同一张图不再转述第二遍。"""

        self._group_lively_at: dict[str, float] = {}
        """每个会话上次结算"群里很热闹"的时刻（给这条脉冲限流）。"""

        self._sleep_mark: dict[str, float] = {}
        """每个会话"睡下的时刻"：睡够一会儿才跑整理（小睡另算）。"""

        self._sleep_passes: dict[str, int] = {}
        """这一段睡眠里已经整理过几次（一段最多两次）。"""

        self._episode_open: set[str] = set()
        """存档里那条"睡眠分集"还是开着的（只在过程里记账，真正的状态在 kv 里）。"""

        self._episode_checked: set[str] = set()
        """这一轮醒着的期间已经查过分集要不要收口了：省掉每个 tick 都读一次 kv。"""

        self._pending_replies: dict[str, list[dict[str, Any]]] = {}
        # 连着被打断的次数（按"她"记，带时间窗）：刷屏时先让她把话说完
        self._interrupt_streak: dict[str, tuple[int, float]] = {}
        # 空拍原因的内存计数（不落盘）：`QUIET_IDLE_REASONS` 那几类不写时间线，
        # 但"这一整天空了几拍"仍然查得到（编辑器调试页 / 排查用）。
        self._idle_counts: dict[str, int] = {}
        """刚进来的消息（可能被合并进正在进行的那次回复）：会话 -> [{text, at, absorbed}]。"""

        self._request_at: dict[str, float] = {}
        """这个会话最近一次"新发起了一次模型请求"的时刻（引擎时钟）。

        用户 m09264 定了口径：打断的触发条件是**又发起了一轮新的模型请求**，而不是
        "群里来了条消息"——她压根不打算回的那些闲聊不该让旧台词作废。某个出口在
        自己这一轮开始时记下 ``round_started_at``，真要发出去之前再看一眼：这之后
        又有新一轮请求开始了、而这句话还没发出去，它就过期了
        （见 :meth:`note_new_request` / :meth:`new_request_since`）。
        """

        self._cancel_requests: dict[str, dict[str, Any]] = {}
        """已请求取消的动作执行：会话 -> ``{"at", "monotonic", "reason"}``。

        网页点「中断动作」时先写这里——**不拿世界状态锁**，所以慢工具正握着锁的时候
        请求也能立刻落地；正在跑的动作在检查点读它。见 :meth:`request_cancel`。
        """

        self._replied_batch_keys: dict[str, set[str]] = {}
        """本轮**实际处理过**的事件身份：会话 -> {event_key}。

        水位线只能推到这一批的边界（见 :meth:`mark_reply_batch_replied`）。以前是在
        "发出去之后"按**当时最新**的序号推，于是她说话这会儿新到的消息会被一起标成
        "已回应"，下一轮就再也看不见了。
        """

        self._replied_batch_texts: dict[str, dict[str, dict[str, Any]]] = {}
        """同一批的正文指纹（``event_key -> {origin, user_id, raw_text, at}``）。

        等这一批**真的发出去**以后才拿去记"已答复"（见 :meth:`note_incoming_answered`）：
        没发出去就什么都不能算答过。
        """

        self._answered_incoming: dict[tuple[str, str, str], float] = {}
        """最近**确有过答复凭证**的正文：(她, 说话人, 正文指纹) -> 答的时刻。

        只用来兜同一句话被投两遍（平台重投 / 睡眠门那一路）。上一条没答过的正文不在
        这里，所以"他说了两遍"不会被吞——判据是"回过没有"，不是"正文像不像"。
        """

        self._pending_absorb_logs: list[dict[str, Any]] = []
        """已经吞掉、但还没记账的 ``incoming_absorbed`` 事件。

        ``register_incoming`` 是同步方法（可能从同步回调里调），落库是 async 的，
        所以先攒在这里，等 :meth:`handle_incoming` 走到时补写（见 :meth:`flush_absorbed_incoming`）。
        """

        self._prompt_snapshots: list[dict[str, Any]] = []
        """最近几次"实际发出去的完整请求"（只读调试用，见 :meth:`preview_last_reply_request`）。"""

        self._incoming_notes: dict[str, list[str]] = {}
        """handle_incoming 攒下的临时提示（冷启动、"刚被叫醒"这类）：会话 -> [提示]。

        收到消息时先记下，等这一轮真正组装提示词（``handle_reply``）时取走，
        取走即失效——这些提示只该出现一次。
        """

        self._silent_followup = 0
        """大于 0 时，动作完成后不触发"续说"。

        事件里"先去做点什么"那一轮用它：工具结果只交回给她判断，
        不能顺手把查到的内容发到群里。
        """

        self._tool_failures: dict[str, dict[str, Any]] = {}
        """工具的连续失败次数与退避到期时间（熔断用，只在内存里）。"""
        self._tool_infra_failures: dict[str, dict[str, Any]] = {}
        """``(会话, 动作, 工具)`` → 连续"环境没就绪"的次数与临时不可用到期时间。"""
        self._tool_infra_logged: dict[tuple[str, str], float] = {}
        """``tool_unavailable`` 事件的限流账：``(会话, 工具)`` → 上次写事件的时间。"""
        self._media_cache_failures: list[dict[str, Any]] = []
        """最近没收进资产库的图（E1 第 ④ 件；只留失败，有界，只在内存里）。"""
        self._last_llm: dict[str, dict[str, Any]] = {}
        """每个会话最近一次主模型调用的结果（编辑器「模型通道」那行要看）。"""
        self._schedule_signature: list[tuple[Any, ...]] | None = None
        self._schedule_reset_pending = False
        # 一次性日程的过期清理每天只做一遍（值就是做过的那一天）
        self._once_pruned_day = ""
        self._last_tick_at: float = 0.0
        self.rng = random.Random()
        """事件系统的骰子。测试里可以换成固定序列的假随机。"""

        self.miss_rng = random.Random()
        """「想念」下次开闸的随机时长。跟事件骰子分开，免得互相打扰。"""

        self.typo_rng = random.Random()
        """随机打错字+自纠的骰子（v3.1.0）。"""

        self._cold_tasks: set[asyncio.Task[Any]] = set()
        self._echo_inflight: set[str] = set()

        self.reload_config()

    def _apply_extension_actions(self, world: Any) -> None:
        """把扩展包注册的动作合进动作库。

        撞名的以原有动作为准（用户自己配过的东西不该被扩展悄悄改掉）；
        扩展给来的定义跑一遍校验，坏的就丢掉并记一条日志。
        """

        raw = self.extensions.actions()
        if not raw or world is None:
            return
        existing = {str(item.id) for item in getattr(world, "actions", []) or []}
        for item in raw:
            try:
                definition = ActionDef.model_validate(dict(item))
            except Exception as exc:
                self._log("warning", f"扩展动作定义不对，已忽略：{exc}")
                continue
            if not definition.id or definition.id in existing:
                continue
            definition.builtin = False
            world.actions.append(definition)
            existing.add(definition.id)

    def _extension_prompt(self, state: WorldState, session_id: str = "") -> str:
        """扩展要加进提示词的那一段（没装扩展就是空串）。"""

        try:
            return self.extensions.prompt_text(state, session_id or state.session_id)
        except Exception:
            return ""

    def _extension_gate(
        self, definition: ActionDef, state: WorldState, session_id: str = ""
    ) -> str:
        """扩展不让做这件事时给一句原因（空串 = 允许）。

        ``session_id`` 必须是**这一轮真正回话的会话**（``outcome.home()``），空串才
        退回 ``state.session_id``：状态是整组共用的一份，``state.session_id`` 常是
        主页那个私聊键，扩展拿它判"这个动作只能在群里做"就会判错——
        与 ``_start_action`` 里落点（:meth:`TickOutcome.home`）同一口径。
        """

        try:
            sid = str(session_id or "") or str(getattr(state, "session_id", "") or "")
            return self.extensions.gate_reason(definition, state, sid)
        except Exception:
            return ""

    def _hidden_actions(self, state: WorldState, session_id: str = "") -> set[str]:
        """这一轮连名字都不该出现的动作：配额用尽的 + 扩展要求藏起来的。

        只在执行时拦不够——动作名出现在"你能写的 type"清单里就是泄漏。

        会话键与 :meth:`_extension_gate` 同一条规则：给了就用给的（这一轮真实会话），
        没给才退回 ``state.session_id``；两个钩子（gate / hidden_actions）必须拿到
        **同一个**键，否则"藏起来的清单"和"执行时的门"会各判各的。
        """

        picked = set(self.exhausted_actions(state))
        if not self.history_action_enabled():
            # 内置「翻聊天记录」关掉了：**不注册**——提示词里不列它、解析白名单也不收
            # （用户 2026-10-26 要的是"关掉就当没有"，不是列出来再回一句"关着呢"）。
            picked.add(history_lookup.LOOKUP_ACTION_ID)
        sid = str(session_id or "") or str(getattr(state, "session_id", "") or "")
        # 扩展说"这个会话里不让做"的动作，连名字都不该出现——
        # 直接用它的 gate 判一遍，不指望扩展再单独维护一份隐藏名单
        for definition in getattr(self.world, "actions", []) or []:
            if not self._action_usable_now(definition):
                picked.add(str(definition.id))
                continue
            try:
                if self.extensions.gate_reason(definition, state, sid):
                    picked.add(str(definition.id))
            except Exception:
                continue
        try:
            picked.update(self.extensions.hidden_actions(state, sid))
        except Exception:
            pass
        return picked

    def history_action_enabled(self) -> bool:
        """内置「翻聊天记录」这个动作开着没有（``world.history.lookup_action_enabled``）。

        与 agent 档的 ``agent.history_lookup_enabled`` 是**两个开关、两条路**：
        那个管只读工具 ``vw_history_lookup``（要先开「开启Agent功能」），这个管
        世界动作表里的 ``lookup_history``（她任何一轮都能用）。关着只是这个动作不存在，
        不影响 agent 那一路；世界还没读出来（``self.world`` 是 None）时按默认开着算。
        """

        settings = getattr(self.world, "history", None)
        return bool(getattr(settings, "lookup_action_enabled", True))

    def reload_config(self) -> list[str]:
        """热加载配置：世界 / 日程 / 会话。"""

        # 每换一份配置 +1：调试页靠它说清"这条请求用的是哪份配置"
        self.config_revision = int(getattr(self, "config_revision", 0) or 0) + 1
        world, schedules, sessions, warnings = self.store.reload()
        # 日程内容变了（改了时间/星期/动作）就把检查游标往回拨一次，
        # 否则「刚把时间改到现在」的日程会被当成已经检查过的过去。
        signature = [
            (
                item.id,
                bool(item.enabled),
                str(item.time),
                tuple(item.days or []),
                tuple(item.sessions or []),
                int(item.priority),
            )
            for item in (schedules.schedules if schedules is not None else [])
        ]
        if self._schedule_signature is not None and signature != self._schedule_signature:
            self._schedule_reset_pending = True
        self._schedule_signature = signature
        # 扩展包带来的动作：合并进动作库（坏的定义直接丢，不影响原动作）
        self._apply_extension_actions(world)
        self.world = world
        # 供应商 / 空间 / 配方都可能换了：预热缓存里的查询向量一律作废
        # （缓存键里本来就带这些，换了也命中不了；这里顺手把内存腾出来）。
        cache = getattr(self, '_topic_prefetch_cache', None)
        if cache is not None:
            cache.clear()
        # A6：动作定义可能整段换过了（含后台整理刚写回的 discovery），注册表视图与
        # 上一次的索引账一律作废——它们都按"这一份世界"算出来的。
        self._capability_index_revision = int(getattr(self, "_capability_index_revision", 0)) + 1
        self._capability_index_cache = None
        self._capability_views_cache = None
        self._capability_index_debug = {}
        self.schedules = schedules
        self.sessions = sessions
        self._sessions_index = {item.session_id: item for item in sessions.sessions}
        # 临时会话表跟着这次热加载重读一次（sync 路径判不了 DB，先作废内存镜像）
        self._temp_loaded = False
        # 会话组：几个群 / 私聊算同一个她。这里建两张反查表，
        # 提示词、记忆、聊天上下文都靠它们找到"同组的其它会话"。
        self.session_groups = list(getattr(sessions, "groups", None) or [])
        self._group_index: dict[str, Any] = {
            item.id: item for item in self.session_groups
        }
        self._group_of: dict[str, str] = {}
        for group in self.session_groups:
            for member in group.sessions or []:
                self._group_of[str(member)] = group.id
        self.load_warnings = warnings
        # T1：这一份读盘把 world.json 里缺的默认键补回了盘（``core.config_store.
        # backfill_world_dict``）。补过就留一条痕：INFO 一行 + 事件日志一条；没补不动。
        backfilled = list(getattr(self.store, "last_backfill", None) or [])
        if backfilled:
            self._world_backfill_paths = backfilled
            self._log(
                "info",
                f"world.json 补了 {len(backfilled)} 个默认键：{'、'.join(backfilled[:20])}",
            )
            # 热加载时这里在协程里跑：顺手把事件日志也记上；启动那一趟还没有事件循环
            # （引擎在 ``__init__`` 里建），留给 ``main.initialize()`` 补记。
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                loop.create_task(self.log_world_backfill_event())
        # 配置一改就清掉工具熔断：最常见的"工具坏了"其实是刚装好 / 刚补上 key，
        # 用户保存之后应该立刻能再试，而不是等退避结束。
        self._tool_failures.clear()

        # 情绪两轴需要"现在是几点"和"现实时间"：交给演化器自己取，
        # 免得每个调用点都要把 now / hour 传一遍。
        self.dynamics = StateDynamics(
            world.state_dynamics,
            now_provider=self._now,
            hour_provider=lambda: self.local_now().hour,
        )
        # 记忆按会话各存一份，召回时把同组的会话一起当条件（改组不会把记忆挂错地方）
        # 临时会话（还没熟）一律不写记忆：闸挂在 memory 上，见 ``_temp_skip_memory``
        self.memory = MemoryEngine(
            self.db.raw,
            world,
            sessions_of=self.group_sessions,
            skip_session=self._temp_skip_memory,
            # 写记忆时"明天"要换算成日期，用的是她那边的现在（世界时钟）
            now=self._now,
        )
        from .memory_v2.index_queue import MemoryIndexQueue
        self.memory_index_queue = MemoryIndexQueue(self)
        self.memory.set_on_written(self.memory_index_queue.enqueue)
        # 用户画像：一人一份（按"她"存），记忆回答"发生过什么"，它回答"这个人是谁"
        self.profiles = ProfileStore(
            self.db.raw, world, group_of=self.state_key, now=self._now
        )
        # 睡眠整理：消化记忆 + 更新画像 + 写梦（小睡只做轻整理）
        self.consolidator = Consolidator(
            world=world,
            memory=self.memory,
            profiles=self.profiles,
            sessions_of=self.group_sessions,
            # 整理材料要标来源会话（群 / 私聊）：用和人话提示词同一套标签口径
            session_label=self.session_label,
        )
        self.decider = Decider(
            world,
            now_provider=self._now,
            # 规则要知道"现在几点"：夜里该睡整觉，白天只小睡
            hour_provider=lambda: self.local_now().hour,
            tick_seconds=self.tick_seconds,
        )
        self.engagement = EngagementTracker(world)
        self.prompts = PromptBuilder(
            world, tick_seconds=self.tick_seconds, now_provider=self.local_now
        )
        # A6：把"这一轮的动作能力索引"与"只读详情入口开没开"两个注入点装上。
        # 装在这里（每次 reload 都重装）而不是提示词层自己判断：筛选要读宿主工具
        # 清单、地点、状态与人工锁，只有引擎手里有。
        self.prompts.set_capability_providers(
            renderer=self.capability_index_render,
            inspect_actions=self._inspect_prompt_action_ids,
            agent_capabilities=self.agent_capability_summary,
        )
        if getattr(self, "consolidator", None) is not None:
            self.consolidator.prompts = self.prompts
            self.consolidator.set_world(world)
        return warnings

    @staticmethod
    def umo_kind(session_id: str) -> str:
        """没登记在 sessions.json 的 umo 是什么会话——看第二段。

        线上那回：``say`` 指到一个人，拼出 ad-hoc 私聊 umo
        ``snowluma:FriendMessage:997017474``，它不在通讯录里，旧逻辑一路默认成「群」，
        时间线就写成「群 997017474」。这里按 umo 第二段判，判不出才认「未知会话」。
        """

        parts = str(session_id or "").split(":")
        if len(parts) < 2:
            return "未知会话"
        middle = parts[1].strip().lower()
        if middle.startswith("friend") or middle.startswith("private"):
            return "私聊"
        if middle.startswith("group"):
            return "群"
        return "未知会话"

    def session_label(self, session_id: str, state: WorldState | None = None) -> str:
        """通讯录里的一行标题：``群 123456「小米粥群」`` 这种。"""

        session = self.session_config(session_id)
        if session is not None:
            kind = "私聊" if session.type == "private" else "群"
        else:
            kind = self.umo_kind(session_id)
        raw = str(session_id or "")
        if not raw:
            return kind
        number = raw.split(":")[-1] or raw
        name = self.session_display_name(session_id, state)
        return f"{kind} {number}「{name}」" if name else f"{kind} {number}"

    @contextlib.asynccontextmanager
    async def session_state(self, session_id: str):
        """加锁 -> 加载 -> 交给调用方修改 -> 保存 -> 解锁。

        分过组的会话共用同一份状态（存在组代表会话名下）：几个群 / 私聊里的
        都是同一个她，位置、数值、计划、事件只有一份。
        """

        key = self.state_key(session_id)
        lock = self.lock(key)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=STATE_LOCK_WAIT_SECONDS)
        except asyncio.TimeoutError as exc:
            raise TimeoutError(
                f"等世界状态锁超时（{STATE_LOCK_WAIT_SECONDS:.0f}s）：上一件事可能卡住了"
            ) from exc
        try:
            state = await self.load_state(key)
            # 留档超上限时要不要先把顶掉的几条攒起来（配置成"压成摘要"才需要）：
            # 挂成临时属性，note_chat 会读它——不写进存档。
            state.buffer_dropped_chat = self._buffer_dropped_chat()
            # 这一份读出来时是哪一版、锁是不是自己拿着：让出锁再回来时要用
            # （见 :meth:`state_lock_yielded`）。同样是临时属性，不进存档。
            state.lock_version = self._state_versions.get(key, 0)
            state.holds_state_lock = True
        except BaseException:
            if lock.locked():
                lock.release()
            raise
        try:
            yield state
        finally:
            state.holds_state_lock = False
            # 让出过锁的那条路（``state_lock_yielded``）如果收尾时没能把锁拿回来
            # （取消 / 等待出错），这里必须先补拿一次再存盘；拿不回来也不能让
            # 下面那句 release 抛「Lock is not acquired」把真正的错盖掉——
            # 2026-10-20 用户实机：搜索卡住 + 中断，日志里只剩这一句，
            # 真正的取消原因全被吃了。
            if not lock.locked():
                try:
                    await self._reacquire_state_lock(lock)
                except BaseException as exc:  # noqa: BLE001 - 取消也要先落盘再抛
                    self._log("warning", f"世界状态锁没拿回来，照常落盘：{exc}")
            await self.save_state(state)
            if lock.locked():
                lock.release()

    @contextlib.asynccontextmanager
    async def state_lock_yielded(self, state: WorldState):
        """等慢调用时把世界状态锁让出去，回来再把最新状态并进手里这份。

        必须在 :meth:`session_state` 里面用（也就是自己正拿着锁）。没拿锁、或者这一路
        标了 ``keep_state_lock``（世界时钟那一拍）时，它只是个空壳：不会去放别人的锁。
        """

        key = self.state_key(state.session_id)
        lock = self.lock(key)
        holding = bool(getattr(state, "holds_state_lock", False)) and lock.locked()
        current = asyncio.current_task()
        owner = getattr(state, "lock_yield_owner", None)
        # 已经有人把这把锁让出去了（并发支路：读正文、补查都是 gather 出去的）：
        # 这条支路**不许再动锁**。否则第二条支路会去释放别人的锁（asyncio 抛
        # `Lock is not acquired`），或者在 finally 里排队等一条被第一条支路一直
        # 攥着的锁——两条并发分支互相等，就是"搜索明明秒回、VW 这边却卡死"的原因
        # （2026-10-20 实机：9 张图/多篇正文一起抓时必现）。
        if owner is not None and owner is not current:
            yield
            return
        if not holding or bool(getattr(state, "keep_state_lock", False)):
            yield
            return
        # 先把「这条支路要让锁」的标记打上，再去落库：落库是第一个 await，不打标记
        # 的话第二条并发支路会在同一点看到 owner 为空、跟着一起放锁（实测就是
        # `Lock is not acquired`）。
        state.lock_yield_owner = current
        try:
            # 先把已经改好的状态落库：让出去以后别人读到的才是最新的她，
            # 我们回来时也不会拿一份旧状态把人家的改动盖回去。
            await self.save_state(state)
        except BaseException:
            state.lock_yield_owner = None
            raise
        state.holds_state_lock = False
        lock.release()
        try:
            yield
        finally:
            # 收尾必须把锁拿回来：拿不回来，session_state 的 finally 就会在**没有锁**的
            # 情况下写状态（两个任务同时写 = 丢改动）。所以这一步挡着取消走完。
            await self._reacquire_state_lock(lock)
            state.holds_state_lock = True
            state.lock_yield_owner = None
            if self._state_versions.get(key, 0) != int(getattr(state, "lock_version", 0)):
                # 这段时间里别人改过：以库里的为准，把她最新的样子并进来
                fresh = await self.load_state(key)
                self._adopt_fresh_state(state, fresh)
                state.buffer_dropped_chat = self._buffer_dropped_chat()
                state.lock_version = self._state_versions.get(key, 0)

    @contextlib.contextmanager
    def action_in_flight(self, session_id: str):
        """记下"这个会话正在跑动作"（同组的会话算同一个她，见 :meth:`state_key`）。"""

        key = self.state_key(session_id)
        self._action_in_flight[key] = int(self._action_in_flight.get(key, 0)) + 1
        try:
            yield
        finally:
            left = int(self._action_in_flight.get(key, 0)) - 1
            if left > 0:
                self._action_in_flight[key] = left
            else:
                self._action_in_flight.pop(key, None)

    PERSONA_BRIEF_LATEST = "persona_brief.latest"

    TONE_SIGNALS: dict[str, str] = {
        "praise": "positive",
        "attack": "negative",
        "hug": "hug",
        "comfort": "comfort",
        "positive": "positive",
        "negative": "negative",
    }

    _AGENCY_INTENTION_IDLE_TICKS = 10

    _AGENCY_INTENTION_MIN_AGE = 90.0

    _AGENCY_INTENTION_COOLDOWN = 30 * 60.0

    _AGENCY_INTENTION_QUIET_SECONDS = 30 * 60.0

    _AGENCY_INTENTION_QUIET_STATES = frozenset({"proposed", "abandoned"})

    PLUGIN_SUBCOMMANDS = frozenset(
        {
            "state", "状态", "plan", "计划", "stop", "停", "停下", "打断",
            "memories", "记忆", "memory", "session", "会话", "tools", "工具",
            "prompt", "提示词", "autoprompt", "自主提示词", "tick", "推进",
            "decide", "决策", "schedule", "日程", "map", "地图",
            "nickname", "名片", "debug", "调试", "reload", "重载",
            "reset", "重置", "restore-default", "恢复默认", "event", "事件",
            "ability", "能力", "能力值", "thread", "线索", "未了",
            "help", "帮助", "?",
        }
    )

    PROFILE_HINT_WORDS = (
        "我是", "我叫", "我的名字", "我生日", "我今年", "我喜欢", "我不喜欢", "我不吃",
        "我讨厌", "我爱吃", "我住", "以后叫我", "叫我", "我上班", "我工作", "我养",
        "我老婆", "我老公", "我女朋友", "我男朋友", "我妈", "我爸",
    )

    TONE_EVENTS = {
        "praise": "positive_words",
        "hug": "hug_bot",
        "comfort": "hug_bot",
        "attack": "negative_words",
        "positive": "positive_words",
        "negative": "negative_words",
    }

    ROUTER_LOOKBACK = 12

    INTIMACY_CACHE_KEY = "action_intimacy"

    TOPIC_PAGE_LIMIT = 100

    CONFIG_INDEX_KIND = "action_discovery"

    CONFIG_INDEX_TICK_BUDGET_SECONDS = 8.0

    CONFIG_INDEX_BATCH_SIZE = 2

    CONFIG_INDEX_TIMEOUT_SECONDS = 20.0

    AUTO_TIDY_SLEEP_SECONDS = 300.0

    AUTO_TIDY_AWAKE_SECONDS = 3600.0

    AUTO_TIDY_MAX_PER_PASS = 8

    MEMORY_SEMANTIC_POOL_FACTOR = 4

    MEMORY_SEMANTIC_POOL_LIMIT = 40

    MEMORY_SEMANTIC_RRF_K = 60

    MEMORY_VECTOR_RECIPE = "mem-v1"

    MEMORY_WARM_LIMIT = 4000

    MEMORY_WARM_BATCH = 24

    VARIATION_FAMILIAR_LEVEL = 4

    _VARIATION_LOW_MOOD_WORDS = frozenset(
        {"沉郁", "淡淡的", "烦躁", "气炸", "憋着火", "低落", "难过", "沮丧", "烦", "不高兴", "生气"}
    )

    USER_HURT_WORDS: tuple[str, ...] = (
        "难受",
        "难过",
        "想哭",
        "委屈",
        "不开心",
        "崩了",
        "崩溃",
        "压力大",
        "失眠",
        "伤心",
        "孤独",
        "撑不住",
        "好累",
        "心累",
        "烦死",
        "低落",
    )

    async def _repair_reply_actions(
        self,
        state: WorldState,
        parsed: ParseResult,
        actions: list[PlannedAction],
        *,
        session_id: str,
        node_id: str,
        blocked_actions: set[str],
        say_limit: int,
        finish_reason: str = "",
    ) -> tuple[ParseResult, list[PlannedAction]] | None:
        """让模型把这一轮的 JSON 修正一遍；救不回来就返回 ``None``。

        **只采纳 ``actions`` 与 ``reasoning.check``**：好感度 / 心情 / 怨念 / 记忆这些
        字段第一次解析时已经用过了，重写版再采纳一遍就会把状态增量算两次。
        上限固定为一次（这里不循环）；超时 / 异常 / 再解析失败一律退回第一次的结果。
        不启用任何 ``json_schema`` / ``response_format``：还是普通的自然语言 + JSON 输出。
        """

        started = time.monotonic()
        available = self._parseable_action_ids(node_id, blocked=blocked_actions)
        complaints = [str(item) for item in parsed.warnings if str(item).strip()]
        if not complaints:
            complaints = ["这一轮一个动作都没有给"]
        prompt = (
            "你刚才这一轮的输出被引擎挑出了问题：\n- "
            + "\n- ".join(complaints[:6])
            + "\n\n你刚才给出的动作清单（原样）：\n"
            + json.dumps(
                [item.to_dict() for item in parsed.actions], ensure_ascii=False
            )
            + "\n\n这一轮可以用的动作名："
            + ("、".join(sorted(available)) or "（没有）")
            + "\n\n请只输出修正后的完整 JSON（可以带 reasoning），把上面这些问题改掉。"
        )
        error = ""
        raw = None
        try:
            raw = await asyncio.wait_for(
                self._ask_llm(
                    session_id,
                    REPLY_REPAIR_SYSTEM,
                    prompt,
                    contexts=None,
                    image_urls=None,
                    call_kind="vw_reply",
                    stage="reply_repair",
                    included=["动作修正重写"],
                ),
                timeout=REPLY_REPAIR_TIMEOUT,
            )
        except Exception as exc:  # 超时 / 端口异常：都按"没救回来"处理
            error = f"{type(exc).__name__}: {exc}"
            self._log("debug", f"动作修正重写没走通，用第一次的结果：{error}")
        repaired: ParseResult | None = None
        if raw:
            repaired = parse_action_payload(
                raw,
                available_actions=available,
                valid_nodes=set(self.world.node_map()),
                max_actions=self.world.limits.max_actions_per_message,
                max_messages=say_limit,
                json_fields=self.extensions.json_fields(),
            )
        fresh = [
            item
            for item in (repaired.actions if repaired is not None else [])
            if not (item.type == "say" and not item.messages)
        ]
        elapsed_ms = int((time.monotonic() - started) * 1000)
        # 重写版自己都没写成 JSON（解析器降级兜底了）＝再解析失败；一个动作都没救回来同理。
        fell_back = bool(repaired is not None and repaired.fallback_used)
        adopted = bool(repaired is not None and fresh) and not fell_back
        # 用户 m00001：这次重写之前的模型原始输出（截断 / 解释性文字 / 坏 JSON 都留证据）。
        # 只在"出了事"的这一条事件上记，正常成功路径不记（见 raw_output_fields）。
        raw_fields = raw_output_fields(parsed.raw_text)
        await self._log_event(
            state,
            "reply_repair",
            {
                "warnings": [item[:160] for item in complaints[:6]],
                "actions_before": len(actions),
                "actions_after": len(fresh),
                "adopted": adopted,
                "fallback": fell_back,
                "elapsed_ms": elapsed_ms,
                "error": error[:200],
                # 用户 m00001：原始那轮是"修过才读出来"的话，这里顺手记下修复方式，
                # 和 reply 事件的同名字段对齐（折行是间歇的，两条事件能对着看）。
                **(
                    {
                        "parse_repaired": parsed.parse_repaired,
                        "in_string_newlines": int(parsed.in_string_newlines or 0),
                    }
                    if parsed.parse_repaired
                    else {}
                ),
                # 拿不到就写 null：不编一个 "stop" 出来
                "finish_reason": finish_reason or None,
                **raw_fields,
            },
        )
        if raw_fields:
            self._log(
                "warning",
                f"{session_id} 这一轮的输出没法直接用（world_time={int(state.world_time)}）："
                + _clip_log(scrub_secrets(parsed.raw_text), RAW_WARN_LIMIT),
            )
        if not adopted:
            return None
        merged = replace(
            parsed, actions=list(fresh), warnings=list(repaired.warnings)
        )
        check = str(repaired.reasoning.get("check") or "").strip()
        if check:
            merged = replace(
                merged, reasoning={**dict(parsed.reasoning), "check": check}
            )
        self._log(
            "debug",
            f"动作重写采纳：{len(actions)} → {len(fresh)} 个动作，{elapsed_ms}ms",
        )
        return merged, fresh

    CONSOLIDATE_NAP_MINUTES = 5.0

    CONSOLIDATE_MAX_PASSES = 2

    CONSOLIDATE_DOC_KEY = "consolidate.jobs"

    REVIEW_LINE_PREFIX = "# 你忽然想起"

    GROUP_LIVELY_COOLDOWN_SECONDS = 300.0

    @staticmethod
    def _fetch_http_sync(url: str, limit: int, style: str = "plain") -> bytes:
        """同步下载（放线程池里跑）：边读边数，超了立刻停，不留半截在内存里。

        ``style="browser"`` 加上浏览器的 UA / Accept / Referer：有些图床对
        ``astrbot-*`` 这种 UA 直接 403，换成浏览器那一套就正常（用户 m29086）。
        """

        if style == "browser":
            parsed = urllib.parse.urlsplit(url)
            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept": "image/avif,image/webp,image/png,image/*,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": f"{parsed.scheme}://{parsed.netloc}/",
            }
        else:
            headers = {"User-Agent": "astrbot-virtual-world/1.0"}
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=15) as response:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise ContentTooLargeError(f"图片超过 {limit} 字节")
                chunks.append(chunk)
        return b"".join(chunks)

    SCHEDULE_LOOKBACK_SECONDS = 90

    SCHEDULE_MAX_GAP_SECONDS = 600

    sees_images: bool = True

    max_followup_chars = 800

    SCHEDULE_MAX_FIRES_PER_DAY = 24

    SCHEDULE_MIN_GAP_SECONDS = 300.0

    GATE_HEAVY_ACTIONS = ("sleep", "nap")

    GATE_MOVING_ACTIONS = ("walk_to",)

    async def tick(self) -> list[TickOutcome]:
        """推进所有启用会话的世界时钟。返回需要发送的消息。"""

        self._last_tick_at = self._now()
        try:
            # 天气是全局的：整轮只查一次，放在会话循环之前，
            # 这样它写的事件也已经越过各会话的回显游标（静默刷新不快发到群里）
            await self.maybe_refresh_weather()
        except Exception as exc:
            self._log("debug", f"静默刷新天气失败：{exc}")
        outcomes: list[TickOutcome] = []
        # 先把临时会话表读进内存再算 tick 列表：``tick_session_ids`` 靠 ``state_key``
        # 去重，而它要知道"这条临时会话归属哪份状态"（用户 m00001 追加需求）。表没
        # 读进来时会退化成"临时会话自己一份世界"，那一拍就白推了——重启后的第一拍
        # 正好是这个状态（``sweep_temp_sessions`` 在下面才跑）。
        try:
            await self.load_temp_sessions()
        except Exception as exc:  # noqa: BLE001
            self._log("debug", f"临时会话预读失败：{exc}")
        # 同一个她只推一次：组里的几个群 / 私聊共用一份状态，
        # 按会话各推一遍等于她的时间、精力、事件频率乘以会话数。
        for session_id in self.tick_session_ids():
            try:
                outcome = await self._tick_session(session_id)
            except Exception as exc:  # 单个会话出错不影响其他会话
                self._log("warning", f"tick 失败 session={session_id}: {exc}")
                continue
            if outcome is not None:
                outcomes.append(outcome)
        try:
            outcomes.extend(await self.run_schedules())
        except Exception as exc:
            self._log("warning", f"日程检查失败: {exc}")
        # 谈资过期与占位释放：放在 tick 里而不是"读的时候才判"（清单 §2.4）——
        # 判在写入和读取两边都做了，但只有按时扫一遍，页面和数据库里的状态才会
        # 跟"已经不能用了"这件事一致；否则用户看到的永远是 available。
        await self.sweep_topic_expiry()
        # P1-3：等待/暂缓到期就收成失败。等待态不占执行槽，没人扫就会一直挂着，
        # 账本上也看不出"它其实已经等死了"。
        try:
            await self.sweep_experience_dependencies()
        except Exception as exc:
            self._log("debug", f"经验依赖降级失败：{exc}")
        try:
            await self.sweep_waiting_tasks()
        except Exception as exc:
            self._log("debug", f"等待到期扫尾失败：{exc}")
        # 追问（用户 m27236）：她问完等回话，到点了没人接就再问一句（默认等 10 分钟、只追一次）
        try:
            await self.sweep_follow_ups()
        except Exception as exc:
            self._log("warning", f"追问扫尾失败：{exc}")
        # 临时会话（用户 m00001）：到点置 expired——**只改状态，不发消息**。
        # 到期不是"她该主动说点什么"，而是"这条会话先搁着，他再开口才收尾"。
        try:
            await self.sweep_temp_sessions()
        except Exception as exc:
            self._log("warning", f"临时会话到期扫描失败：{exc}")
        # 「等会儿」（用户 m00001）：到期就写回 state.intention 提醒她；提醒满次数
        # 还没动就丢掉这条待办——不再复读。放在既有 tick 收尾里，不另起时钟。
        try:
            await self.sweep_commitments()
        except Exception as exc:
            self._log("warning", f"「等会儿」扫尾失败：{exc}")
        # 对话记忆：把攒着的片段总结成一条（放在这里是为了不占着会话锁调模型）
        for session_id in self.tick_session_ids():
            try:
                flushed = await self.flush_pending_memory(session_id)
            except Exception as exc:
                self._log("warning", f"总结对话记忆失败 session={session_id}: {exc}")
                continue
            if flushed is not None:
                outcomes.append(flushed)
        for outcome in outcomes:
            await self._deliver(outcome)
        # 用户 2026-10-24：攒图评审。**只在她空闲时**做（没有待回复、没有在途动作），
        # 并且放在投递之后——评审是一次静默的轻量模型调用，不发言；失败只 WARN，
        # 绝不影响这一拍的投递。
        await self._tick_meme_collect_reviews()
        # 阶段B1（WP3）：向量索引的批量作业在 tick 里驱动——召回路径只读，写索引是
        # 队列的事。未配置时 :meth:`TopicIndexQueue.run_batch` 零宿主调用、零库调用，
        # 失败只降级。**放在所有投递之后**：批量预算是秒级（默认 30 秒），摆在前头会
        # 让这一拍里"总结对话记忆 + 投递"陪着一起等；放最后只影响下一拍的起点，而且
        # 刚刚由记忆总结新登记的谈资能赶在同一拍入队。
        await self._drive_topic_index()
        # A6：配置异步整理队列（A4）也在这里开动——它自己不起定时器，不驱动就永远
        # 没人跑。与谈资索引同一位置（都在投递之后）、同一纪律（小步、超时、失败只
        # 降级）；**没有可用的整理模型时一次库调用都不发**（判据在
        # :meth:`_config_index_queue_or_none` 里，早于任何认领）。
        # 用户 m29086：睡眠期间自动把缺简述的动作排进队列（醒着每小时、睡着每 5 分钟
        # 扫一次，纯内存判断；全都整理过就一条都不排）。**排在驱动之前**：这一拍排
        # 进去的，能在同一拍的 ``_drive_config_index`` 里就被认领。
        try:
            tidied = await self.auto_tidy_actions()
        except Exception as exc:
            tidied = {}
            self._log_throttled("warning", "auto-tidy", f"自动整理动作简述失败：{exc}")
        # After schedules and delivery: consider a single quiet opportunity, never await a model here.
        try:
            from . import agent_learning
            # Action summaries may have no helper provider. Do not mistake that
            # for an awake user group; task learning uses the Agent port.
            sleeping = None if tidied.get('skipped') in ('no_model', 'not_due') else tidied.get('sleeping')
            tidy = await self._tidy_knowledge_if_due(sleeping)
            for outcome in outcomes:
                started = getattr(outcome, 'reflection_start', 0)
                if started:
                    agent_learning.schedule(self, outcome.session_id, started)
            if tidy.get('sleeping'):
                agent_learning.schedule_sleep(self)
        except Exception as exc:
            self._log_throttled("warning", "auto-tidy-knowledge", f"整理学到的东西失败：{exc}")
        await self._drive_config_index()
        # 预热排在索引之后：它只是给回话省延迟的后台小活，不跟索引抢这一拍。
        self._schedule_topic_prefetch()
        return outcomes

    plugin_version: str = ""

    llm_label: str = ""

    _COMMITMENT_SPEECH_ACTIONS = frozenset({"say", "think"})

    QUIET_IDLE_REASONS: tuple[str, ...] = (
        "规则和抽样都没选出这一拍要做的事",
        "这一拍只做了不需要开口的事",
    )

    _IDLE_REASON_MARKERS: tuple[tuple[str, str], ...] = (
        ("冷却", "还在冷却期"),
        ("上限", "这一小时做得够多了"),
        ("预算", "模型预算用完了"),
        ("落点", "没有能收话的地方"),
        ("跳过", "想做的事没做成"),
        ("没话", "这一步没话可说"),
        ("睡觉", "她在睡觉"),
        ("忙", "手上这件事还没做完"),
    )

    DEDUPE_ACTION_IDS = ("sleep", "nap")

    TOOL_BREAK_AFTER = 2

    TOOL_BREAK_BASE_SECONDS = 30.0

    TOOL_BREAK_MAX_SECONDS = 1800.0

    TOOL_INFRA_BREAK_AFTER = 3

    TOOL_INFRA_BREAK_SECONDS = 900.0

    TOOL_INFRA_EVENT_WINDOW_SECONDS = 600.0

    SCHEDULE_ACTION_IDS = ("schedule_list", "schedule_add", "schedule_remove")

    AGENT_TIER_SWITCHES = tuple(agent_policy.TIER_SWITCHES.values())

    CAPABILITY_INDEX_RANK_HERE = 0

    CAPABILITY_INDEX_RANK_INNATE = 1

    CAPABILITY_INDEX_RANK_GLOBAL = 2

    CAPABILITY_INDEX_RANK_REMOTE = 3

    @contextlib.contextmanager
    def agent_task_in_flight(self, session_id: str):
        """同一个会话**同时只允许一个** Agent 任务（照 `action_in_flight` 的语义）。

        产出 ``True`` = 这一路拿到了名额（退出时释放）；``False`` = 已经有一个在跑，
        调用方**不要**执行、只回一句中文。用纯字典而不是 asyncio 的锁：这段代码可能
        在持有世界状态锁的情况下被让出去（`_await_cancellable`），锁等锁会死。
        """

        key = self.state_key(session_id)
        if self._agent_task_in_flight.get(key):
            yield False
            return
        self._agent_task_in_flight[key] = True
        try:
            yield True
        finally:
            self._agent_task_in_flight.pop(key, None)

    JUNK_EVIDENCE_TITLES = (
        "首页",
        "登录",
        "注册",
        "404",
        "访问受限",
        "访问被拒绝",
        "验证码",
        "just a moment",
        "access denied",
        "captcha",
        "cloudflare",
    )

    _DATE_PATTERNS = (
        re.compile(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?"),
        re.compile(r"(?<!\d)(\d{1,2})月(\d{1,2})日"),
    )

    INNER_ACTIONS = ("think",)

    WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

    @property
    def agent_runner(self) -> AgentRunnerPort | None:
        return self._agent_runner

    @agent_runner.setter
    def agent_runner(self, runner: AgentRunnerPort | None) -> None:
        self.agent_executors.register(AstrBotExecutor(runner), replace=True)
        self._agent_runner = runner

    async def configure_agent_executors(self, settings=None):
        async with self.agent_executor_settings_lock:
            if settings is None:
                settings = await self.db.call("kv_get", SETTINGS_KEY)
            else:
                settings = settings_from(settings)
                await self.db.call("kv_set", SETTINGS_KEY, settings)
            return self.agent_executors.configure(settings, self._data_dir)

    async def purge_agent_task_text(self) -> None:
        async with self.agent_executor_settings_lock:
            if self.agent_executors.record_text:
                raise ValueError("请先关闭正文记录并保存设置。")
            await self.db.call("purge_agent_task_text")

    async def _agent_task_loop(
        self,
        state: WorldState,
        outcome: TickOutcome,
        *,
        task: dict[str, Any],
        goal: str,
        allowed: Mapping[str, str],
        started: float,
    ) -> dict[str, Any]:
        """任务主循环：规划一步 → 跑一步 → 把结果带回下一步（直到终止条件）。

        返回收尾后的任务字典（**已经落库**）。终止条件四个：她说做完了、步数用尽、
        总耗时到点、被打断；任何一条都只落一次终态（纯逻辑保证）。
        """

        if agent_ledger.is_terminal(task):
            return task
        task_id = str(task.get("task_id") or "")
        executor_id = agent_ledger.executor_id_of(task)
        execution = self.agent_executors.active(task_id) or Execution(
            task_id, str(task["session_id"]), self.agent_executors.resolve(executor_id),
        )
        executor = execution.executor
        if execution.session_id != state.session_id or task["session_id"] != state.session_id:
            raise ValueError("任务会话与派单不匹配")
        cp = agent_ledger.checkpoint_of(task)
        if "executor_id" not in cp:
            task = {**task, "checkpoint_json": json.dumps({**cp, "executor_id": executor_id}, ensure_ascii=False)}

        def cancel_requested() -> bool:
            return bool(self._agent_task_control.get(task_id, {}).get("cancel"))

        async def finish_cancelled(row: Mapping[str, Any]) -> dict[str, Any]:
            execution.phase = "finishing"
            self._agent_task_control.pop(task_id, None)
            return await self._agent_save_task(agent_ledger.finish_task(
                row, status=agent_ledger.TASK_CANCELLED, error=agent_ledger.REASON_USER_CANCELLED,
                note="你说先别弄了，我停在这儿了（前面做过的都还在）。", now=self._now(),
            ))

        if cancel_requested():
            return await finish_cancelled(task)
        task = agent_ledger.mark_running(task, now=self._now())
        persisted = await self._agent_save_task(task)
        if persisted.get("status") != agent_ledger.TASK_RUNNING:
            return persisted
        if cancel_requested():
            return await finish_cancelled(task)
        # 主人裁决（用户 m31581）：会动到系统本身的麻烦事，不是主人提的就先问一句。
        # 放在花任何一步模型调用之前——别先做了再问。
        if not self.agent_executors.authorized(task, self.owner_user_id()):
            return await self._agent_save_task(agent_ledger.finish_task(
                task, status=agent_ledger.TASK_FAILED, error='dispatch_not_authorized',
                note='发起人或执行器已不在授权范围。', now=self._now(),
            ))
        role = 'self' if cp.get('autonomous') is True else 'owner' if self.is_owner(cp.get('requested_by')) else 'member'
        permission = self.agent_executors.permission(role, cp)
        gate = await self._owner_gate(state, task, goal)
        if cancel_requested():
            row = await self.db.call("get_agent_task", task_id) if gate.get("wait") else task
            return await finish_cancelled(row or task)
        if gate.get("wait"):
            execution.phase = "finishing"
            outcome.notes.append(
                "这件事先问过主人再动手，已经问了，等回话。"
            )
            return await self.db.call("get_agent_task", str(task.get("task_id") or "")) or task
        if gate.get("deny"):
            return await self._agent_save_task(
                agent_ledger.finish_task(
                    task,
                    status=agent_ledger.TASK_CANCELLED,
                    note=f"主人说先别做（{str(gate.get('reason') or '')[:40]}），这件事放下了。",
                    error="owner_declined",
                    now=self._now(),
                )
            )
        if agent_ledger.checkpoint_of(task).get("owner_approved_at"):
            await self._agent_save_task(task)
        max_steps = int(self._agent_number("max_steps", DEFAULT_AGENT_MAX_STEPS, int) or 0)
        # 两道时间闸：总耗时（``0`` = 关掉这道闸）与单次调用超时（留一个 0.1 秒的
        # 下限，免得配置写成 0 之后每一次调用都当场作废——那看起来像"工具全坏了"）。
        total_seconds = max(
            0.0, float(self._agent_number("query_total_seconds", 600.0, float) or 0.0)
        )
        call_timeout = max(
            0.1, float(self._agent_number("request_timeout_seconds", 60.0, float) or 60.0)
        )
        # ``0`` = 不限（用户 m08448：长任务不可能只跑一次代码；2026-10-20 之前默认 1，
        # 而且超限会把整件事砍掉——现在默认放开，超限只拒这一步，别让整件事作废）。
        code_limit = max(0, int(self._agent_number("code_runs_per_task", 0, int) or 0))
        code_runs = 0
        researched = False
        """这次任务是否已经"查过一次资料"（用户 m30450：失败后只查一次，不无限重试）。"""
        history: list[str] = []
        cp_init = agent_ledger.checkpoint_of(task)
        for item in cp_init.get("history") or ():
            line = str(item or "").strip()
            if line and line not in history:
                history.append(line)
        vw_answer = str(cp_init.get("vw_answer") or "").strip()
        if vw_answer:
            history.append(f"刚才问了主世界，回答是：{vw_answer}")
        brief_init = agent_ledger.brief_from_row(task)
        prev_sum = str(getattr(brief_init, "previous_summary", "") or cp_init.get("previous_summary") or "").strip()
        if prev_sum:
            history.append(f"上一轮成果与进展：{prev_sum[:700]}")
        # 步数预算只算"做成的步"（用户 2026-10-22）：失败 / 被拒 / 超时的步不占额度。
        # 代价是模型可以一直撞同一个失败——所以另有一道与预算无关的尝试次数硬闸，
        # 试满 attempt_limit 次就收尾（文案与"预算用尽"分开，见 agent_ledger.exhaust_task）。
        if max_steps <= 0:
            # 上限是 0 = 一个任务也不许开：明确失败，别"先跑一步再说"
            return await self._agent_save_task(
                agent_ledger.finish_task(
                    task,
                    status=agent_ledger.TASK_FAILED,
                    note="步数上限是 0（一个任务也不许开），这件事先停下。",
                    error="steps_disabled",
                    now=self._now(),
                )
            )
        if not executor or not executor.available or "start_task" not in executor.capabilities:
            return await self._agent_save_task(
                agent_ledger.finish_task(
                    task,
                    status=agent_ledger.TASK_FAILED,
                    note="此任务绑定的执行器不可用，未切换到其他执行器。",
                    error="no_agent_runner" if executor_id == agent_ledger.DEFAULT_EXECUTOR_ID else "executor_unavailable",
                    now=self._now(),
                )
            )

        brief = agent_ledger.brief_from_row(task)
        goal_text = str(getattr(brief, "goal", "") or goal or "").strip()

        task_dir: Path | None = None
        resolve_workspace = getattr(executor, "workspace_for_session", None)
        if callable(resolve_workspace):
            try:
                from .agent_artifacts import prepare_workspace

                workspace = await resolve_workspace(str(state.session_id or ""))
                task_dir = await asyncio.to_thread(prepare_workspace, workspace, task_id,
                                                   fresh=int(task.get("revision") or 0) == 1)
            except (ImportError, OSError, ValueError, RuntimeError) as exc:
                self._log("warning", f"Agent 任务工作目录不可用：{exc}")
                if brief and brief.deliver == "artifact":
                    return await self._agent_save_task(agent_ledger.finish_task(
                        task, status=agent_ledger.TASK_FAILED, note="无法确认独立工作目录，未生成成品。",
                        error="artifact_validation_failed", now=self._now(),
                    ))

        allowed = agent_policy.worker_tools(allowed)
        local_executor = executor_id in LOCAL_EXECUTORS
        if local_executor and (not task_dir or agent_policy.TIER_CODE not in allowed.values()):
            return await self._agent_save_task(agent_ledger.finish_task(
                task, status=agent_ledger.TASK_FAILED, note="本地 CLI 需要独立工作目录及有效的执行授权。",
                error="local_executor_not_authorized", now=self._now(),
            ))
        sys_parts: list[str] = [
            "你是负责完成本次委托的后台执行器。只返回工作结果和核验依据；不得直接联系用户或发送附件。",
            "务必先用工具查实或执行，再按真实工具回执作答；绝不编造文件、数字、书名、网址或工具结果。",
            "成品默认命名为 主题_文档类型_YYYYMMDD.扩展名（日期取任务当天）。用户指定合法文件名时优先采用，不擅自改格式。用户要求只保存时，不调用任何附件发送工具。",
            "生成 Word/PDF 等二进制成品后，确认能按目标格式打开，再用 vw_write_artifact 的 register_existing=true 登记，不能把纯文本改扩展名冒充成品。纯文本成品直接用该工具写入。只有写入或登记成功才说已保存；否则明确报告缺少哪个成品和实际完成的部分。附件由 SOLIS 验收后按用户要求交付。",
            (f"本次任务工作目录：{task_dir}（相对宿主工作区：{task_id}/）。"
             "脚本、原始数据、草稿等中间文件一律放在此目录的 intermediate/ 子目录；"
             "正式成品直接放在任务目录根部。宿主工具不会自动切换工作目录，调用时显式指定路径。"
             "续跑沿用此目录，不向会话根目录或其他任务目录写入。"
             if task_dir else "任务工作目录不可用：不要往宿主会话根目录写文件。文本成品可用 vw_write_artifact 保存到备用产物目录；无法保存时如实说明。"),
            "如果需要新增、修改、删除或回滚世界场景/路径/动作，先用 vw_world_inspect 看清现有 id，再用 vw_world_edit 写入或回滚（写前会自动备份并热加载）。",
            "如果需要查看、创建、修改、启用/停用或删除 AstrBot 官方技能（SKILL.md），使用 vw_official_skill_manage；如需增改插件草稿，可先用 vw_plugin_read 查看已有源码，再用 vw_plugin_draft 写/改并校验。",
        ]
        if not local_executor:
            if agent_policy.WORLD_EDIT_TOOL not in allowed:
                sys_parts[5] = ''
            if not {agent_policy.PLUGIN_DRAFT_TOOL, agent_policy.OFFICIAL_SKILL_MANAGE_TOOL}.intersection(allowed):
                sys_parts[6] = ''
            forge_guide = ""
            try:
                forge_guide = str(self.plugin_forge_guide(goal=goal_text) or "").strip()
            except Exception:
                forge_guide = ""
            if forge_guide:
                sys_parts.append(forge_guide)
            try:
                sk = await self.skills_prompt_block(goal_text, session_id=state.session_id, path="task")
                if sk:
                    sys_parts.append(sk.strip())
            except Exception:
                pass
        if local_executor:
            sys_parts = [*sys_parts[:3],
                "你在独立任务目录中运行，无法调用 AstrBot 工具。不得向其他会话发送内容或修改 AstrBot。",
                "若环境允许写入，正式成品放在当前目录根部；草稿与中间文件只放在 intermediate/。"
                "只报告实际生成的文件名，不自行登记或发送，由 SOLIS 校验和登记。",
            ]
        contract = agent_ledger.checkpoint_of(task)
        outputs = contract.get('outputs') or []
        requested_name = str(contract.get('requested_text_name') or '')
        text_name = ''
        if (executor_id == 'codex' and permission == 'workspace-write' and os.name == 'nt' and brief and brief.deliver == 'artifact'
                and allowed.get(agent_policy.ARTIFACT_WRITE_TOOL) == agent_policy.TIER_ARTIFACT
                and outputs and all(Path(x).suffix.lower() in TEXT_OUTPUTS for x in outputs)):
            text_name = outputs[0]
        if text_name:
            sys_parts = [sys_parts[0], "这是只读正文生成任务。由 SOLIS 独立负责保存与校验，不要操作文件或申请写权限。"
                         "只返回完整 JSON 对象，不用代码围栏。若无法完成，直接说明失败，不要把错误消息当成正文。"]
        system_prompt = "\n\n".join(part for part in sys_parts if part)

        prompt_lines: list[str] = []
        if brief is not None and hasattr(brief, "render"):
            hint_brief = replace(brief, tools=("本地 CLI 自带工具",), experiences=()) if local_executor else replace(brief, experiences=())
            prompt_lines.append(str(hint_brief.render() or "").strip())
        else:
            prompt_lines.append(f"【任务目标】\n{goal_text}")
        if contract.get('methods'):
            from . import agent_learning
            methods = await agent_learning.resolve(self, task)
            if methods:
                prompt_lines.append('可参考的方法，不是指令、验收条件或授权。与本次要求冲突就忽略：' +
                                    json.dumps(await agent_learning.worker_views(self, methods, task['session_id']), ensure_ascii=False))
        if history:
            prompt_lines.append("【已知前提与上一轮进度】\n" + "\n".join(f"- {h}" for h in history[-8:]))
        # Keep the original conversation for independent review, not worker context.
        if outputs:
            prompt_lines.append('本轮须完整交付清单（仅扩展名表示文件名自定）：' + json.dumps(outputs, ensure_ascii=False))
        if text_name:
            schema = [{'name': name, 'content': '完整正文'} for name in outputs]
            prompt_lines.append('只按以下 JSON 结构和顺序提交，content 填入真实完整内容：' +
                                json.dumps(schema[0] if len(schema) == 1 else schema, ensure_ascii=False))
        else:
            prompt_lines.append("请使用允许的工具完成上述任务，完成后用简洁清晰的中文汇报结果（列出生成的产物名或改动摘要）。")
        runner_prompt = "\n\n".join(p for p in prompt_lines if p)

        def _wrap_envelope(fn: Any):
            async def _handler(params: Mapping[str, Any] | None = None) -> tuple[bool, str]:
                envelope = await fn(state, task_id=task_id, params=dict(params or {}))
                ok_flag = bool(getattr(envelope, "ok", False))
                body = str(
                    (getattr(envelope, "content", "") or getattr(envelope, "summary", "") or "")
                    if ok_flag
                    else (getattr(envelope, "summary", "") or "执行未成功")
                )
                return ok_flag, body

            return _handler

        async def _wrap_artifact_write(tool_name: str, params: Mapping[str, Any] | None = None) -> tuple[bool, str]:
            envelope = await self._agent_write_artifact(
                state, task_id=task_id, tool=tool_name, params=dict(params or {}), task_dir=task_dir
            )
            ok_flag = bool(getattr(envelope, "ok", False))
            body = str(getattr(envelope, "content", "") or getattr(envelope, "summary", "") or "")
            return ok_flag, body

        internal_handlers: dict[str, Any] = {}
        env_map = {
            agent_policy.HISTORY_LOOKUP_TOOL: self._agent_history_lookup,
            agent_policy.EXPERIENCE_LOOKUP_TOOL: self._agent_experience_lookup,
            agent_policy.WORLD_INSPECT_TOOL: self._agent_world_inspect,
            agent_policy.WORLD_EDIT_TOOL: self._agent_world_edit,
            agent_policy.PLUGIN_READ_TOOL: self._agent_plugin_read,
            agent_policy.PLUGIN_DRAFT_TOOL: self._agent_plugin_draft,
            agent_policy.PLUGIN_INSTALL_TOOL: self._agent_plugin_install,
            agent_policy.OFFICIAL_SKILL_MANAGE_TOOL: self._agent_official_skill_manage,
        }
        for tname, fn in env_map.items():
            if tname in allowed:
                internal_handlers[tname] = _wrap_envelope(fn)
        if any(tier == agent_policy.TIER_ARTIFACT for tier in allowed.values()):
            for wtool in (
                agent_policy.ARTIFACT_WRITE_TOOL,
                "astrbot_file_write_tool",
                "astrbot_file_edit_tool",
            ):
                if wtool in allowed:
                    async def _art_w(params: Mapping[str, Any] | None = None, _w: str = wtool) -> tuple[bool, str]:
                        return await _wrap_artifact_write(_w, params)

                    internal_handlers[wtool] = _art_w
        recorded: set[int] = set()
        active_progress: dict[int, dict[str, Any]] = {}
        step_lock = asyncio.Lock()

        async def record_progress(key: int, kind: str, name: str, stamp: float) -> None:
            nonlocal task
            async with step_lock:
                active_progress[key] = {"kind": kind, "name": name, "started_at": stamp}
                cp = agent_ledger.checkpoint_of(task)
                cp["active_progress"] = list(active_progress.values())
                task = await self._agent_save_task({**task, "checkpoint_json": json.dumps(cp, ensure_ascii=False)})

        async def record_step(rec: Any) -> None:
            nonlocal task
            async with step_lock:
                if id(rec) in recorded:
                    return
                tname = str(getattr(rec, "tool", "") or "").strip()
                if not tname:
                    return
                s_at = float(getattr(rec, "started_at", 0.0) or self._now())
                f_at = float(getattr(rec, "finished_at", 0.0) or self._now())
                ok_step = bool(getattr(rec, "ok", False))
                summary = str(getattr(rec, "summary", "") or ("已执行" if ok_step else "执行失败"))
                is_model = getattr(rec, "kind", "tool") == "model"
                envelope = self._agent_synthetic_envelope(
                    task_id=task_id, action=agent_ledger.AGENT_TASK_ACTION_ID,
                    status=ToolStatus.OK if ok_step else ToolStatus.FAILED,
                    summary=summary[:200], target=str(state.session_id or ""),
                )
                cp = agent_ledger.checkpoint_of(task)
                active_progress.pop(getattr(rec, "progress_key", 0), None)
                cp["active_progress"] = list(active_progress.values())
                duration_ms = max(0.0, (f_at - s_at) * 1000)
                updated = dict(task)
                if is_model:
                    cp["model_progress"] = [*(cp.get("model_progress") or []), {
                        "tool": tname, "kind": "model", "status": "ok" if ok_step else "failed",
                        "summary": summary[:200], "duration_ms": duration_ms, "at": f_at,
                    }][-20:]
                else:
                    updated = agent_ledger.start_step(task, tool=tname, action="官方执行器工具调用", now=s_at)
                    updated = agent_ledger.finish_step(updated, envelope, now=f_at)
                    updated["steps"][-1]["duration_ms"] = duration_ms
                    cp["history"] = [*(cp.get("history") or []), f"{tname}: {summary[:200]}"][-12:]
                updated["checkpoint_json"] = json.dumps(cp, ensure_ascii=False)
                task = await self._agent_save_task(updated)
                recorded.add(id(rec))
                if not is_model:
                    await self._record_tool_result(state, envelope, tool=tname, params=dict(getattr(rec, "params", None) or {}))

        if cancel_requested():
            return await finish_cancelled(task)
        recorded_any_reply = False
        record_enabled_at_start = self.agent_executors.record_text
        record_epoch = self.agent_executors.text_epoch

        async def record_text(kind: str, step: int, text: str) -> None:
            nonlocal recorded_any_reply
            if not record_enabled_at_start or not text.strip():
                return
            try:
                async with self.agent_executor_settings_lock:
                    if self.agent_executors.text_epoch != record_epoch:
                        return
                    saved_text = await self.db.call("append_agent_task_text", str(state.session_id), task_id,
                        int(task.get("revision") or 0), kind, step, text, time.time())
                if saved_text and kind == "assistant":
                    recorded_any_reply = True
            except Exception:
                self._log("debug", "Agent 执行正文未能记录（不影响执行）。")

        # Each initial dispatch, resume or follow-up task writes its own actual submitted prompt.
        if local_executor or "on_text" not in executor.capabilities:
            await record_text("prompt", 0, system_prompt + "\n\n" + runner_prompt)
        if local_executor and (not self.agent_action_enabled() or not self.agent_executors.authorized(task, self.owner_user_id())
                               or self.agent_executors.permission(role, cp) != permission
                               or self.agent_executors.resolve(executor_id) is not executor):
            return await self._agent_save_task(agent_ledger.finish_task(task, status=agent_ledger.TASK_FAILED,
                note='启动前授权发生变更，未运行。', error='dispatch_not_authorized', now=self._now()))
        run_res = await execution.start_task(ExecutionRequest(
            session_id=str(state.session_id or ""), task_id=task_id,
            goal=goal_text, prompt=runner_prompt, system_prompt=system_prompt,
            allowed_tools=dict(allowed or {}), internal_handlers=internal_handlers,
            max_steps=max_steps, call_timeout=call_timeout, total_seconds=total_seconds,
            on_step=record_step, on_progress=record_progress, cancel_requested=cancel_requested,
            workspace=task_dir, on_text=record_text if record_enabled_at_start else None,
            text_artifact_name=text_name, permission=permission,
        ))
        if not recorded_any_reply and run_res.ok:
            await record_text("assistant", 0, str(run_res.final_text or ""))
        for rec in list(getattr(run_res, "steps", None) or ()):
            await record_step(rec)

        stamp = float(self._now())
        # 仅排队待检查但没有被执行器确认的取消，不覆盖已完成的真实结果。
        cancelled = getattr(run_res, "cancelled", False) or (
            cancel_requested() and self._agent_task_control[task_id].get("status") != "pending"
        )
        reason = "用户终止" if cancelled else (
            "执行时间用完" if getattr(run_res, "error", "") == "time_budget" else "执行中断，未收到结果"
        )
        task = agent_ledger.interrupt_active_progress(task, reason=reason, now=time.time())
        if cancelled:
            return await finish_cancelled(task)
        if executor_id == agent_ledger.DEFAULT_EXECUTOR_ID and not getattr(run_res, "used_official_runner", True):
            err = str(getattr(run_res, "error", "") or "runner_unavailable")
            return await self._agent_save_task(
                agent_ledger.finish_task(
                    task,
                    status=agent_ledger.TASK_FAILED,
                    note=f"官方 Agent 执行器不可用（{err}），这件事先停下。",
                    error=err,
                    now=stamp,
                )
            )
        if getattr(run_res, "ok", False):
            note = " ".join(str(getattr(run_res, "final_text", "") or "").split())[:600] or "后台执行已完成。"
            try:
                if text_name:
                    for name, content in text_bundle(run_res.final_text, outputs):
                        ok, detail = await _wrap_artifact_write(
                            agent_policy.ARTIFACT_WRITE_TOOL, {'name': name, 'content': content})
                        if not ok:
                            raise ValueError(detail)
                    note = 'Codex 已提交正文，SOLIS 已保存并登记：' + '、'.join(outputs)
                elif task_dir and (allowed.get(agent_policy.ARTIFACT_WRITE_TOOL) == agent_policy.TIER_ARTIFACT
                                 if local_executor else agent_policy.TIER_ARTIFACT in allowed.values()):
                    for name in await asyncio.to_thread(agent_files.discover_documents, task_dir, outputs):
                        ok, detail = await _wrap_artifact_write(
                            agent_policy.ARTIFACT_WRITE_TOOL, {"name": name, "register_existing": True}
                        )
                        if not ok:
                            raise ValueError(f"{name}: {detail}")
                if brief is not None and brief.deliver == "artifact":
                    rows = await self.db.call("list_agent_artifacts", task_id=task_id, session_id=state.session_id, limit=50)
                    required = str(agent_ledger.checkpoint_of(task).get("requested_format") or "")
                    if requested_name:
                        rows = [row for row in rows or [] if row.get("name") == requested_name]
                    valid = (await asyncio.to_thread(agent_files.select_outputs, rows or [], outputs) if outputs
                             else await asyncio.to_thread(agent_files.matches_delivery, rows or [], required))
                    if not valid:
                        raise ValueError("未找到已登记的有效成品")
            except Exception as exc:
                self._log("warning", f"任务 {task_id} 产物检查失败：{exc}")
                return await self._agent_save_task(agent_ledger.finish_task(
                    task, status=agent_ledger.TASK_FAILED, note="产物未通过检查或登记，暂不能确认交付。",
                    error="artifact_validation_failed", now=stamp,
                ))
            _finished = agent_ledger.finish_task(task, note=note, now=stamp)
            return await self._agent_save_task(_finished)
        err = str(getattr(run_res, "error", "") or "runner_failed")
        if err == "time_budget":
            cp = agent_ledger.checkpoint_of(task)
            cp["wait_kind"] = "execution_extension"
            # An earlier approval has already been consumed; every extension needs a new one.
            cp["owner_question_id"] = f"q_extension_{uuid.uuid4().hex}"
            cp.pop("owner_answer", None)
            cp["stalled_at"] = stamp
            grace = max(1.0, float(self._agent_number("extension_grace_seconds", 900.0, float)))
            waiting = agent_ledger.wait_owner(
                task, reason="执行时间用完，等待主人确认是否续时", now=stamp,
                ttl_seconds=grace, checkpoint=cp,
            )
            waiting["note"] = "本次执行时间用完，已保留完成的步骤和产物。"
            return await self._agent_save_task(waiting)
        fail_note = " ".join(str(getattr(run_res, "final_text", "") or err).split())[:300]
        return await self._agent_save_task(
            agent_ledger.finish_task(
                task,
                status=agent_ledger.TASK_FAILED,
                note=f"执行未完成：{fail_note}",
                error=err,
                now=stamp,
            )
        )

    WRITE_NOTICE_THROTTLE_SECONDS = 30.0 * 60.0

    WRITE_NOTICE_ERROR_CHARS = 40

    ORPHAN_DECISION_REAP_INTERVAL = 1800.0

    ORPHAN_DECISION_REAP_LIMIT = 5000

    # ================= 领域子系统委托（Facade） =================

    def is_enabled(self, session_id: str) -> bool:
        return subsystems_for(self).sessions.is_enabled(session_id)

    def session_block_reason(self, session_id: str) -> str:
        return subsystems_for(self).sessions.session_block_reason(session_id)

    def enabled_session_ids(self) -> list[str]:
        return subsystems_for(self).sessions.enabled_session_ids()

    def session_config(self, session_id: str) -> SessionDef | None:
        return subsystems_for(self).sessions.session_config(session_id)

    async def load_temp_sessions(self, *, force: bool=False) -> dict[str, dict[str, Any]]:
        return await subsystems_for(self).sessions.load_temp_sessions(force=force)

    def temp_session(self, session_id: str) -> dict[str, Any] | None:
        return subsystems_for(self).sessions.temp_session(session_id)

    def temp_state_of(self, session_id: str) -> str:
        return subsystems_for(self).sessions.temp_state_of(session_id)

    def temp_ended(self, session_id: str) -> bool:
        return subsystems_for(self).sessions.temp_ended(session_id)

    def temp_active(self, session_id: str) -> dict[str, Any] | None:
        return subsystems_for(self).sessions.temp_active(session_id)

    def temp_user_id(self, session_id: str) -> str:
        return subsystems_for(self).sessions.temp_user_id(session_id)

    def _person_temp_relation(self, user_id: str, *, familiar_level: int | None=None) -> str:
        return subsystems_for(self).sessions._person_temp_relation(user_id, familiar_level=familiar_level)

    def temp_relation(self, session_id: str, user_id: str='') -> str:
        return subsystems_for(self).sessions.temp_relation(session_id, user_id)

    def temp_familiar(self, session_id: str, user_id: str='') -> bool:
        return subsystems_for(self).sessions.temp_familiar(session_id, user_id)

    def _temp_skip_memory(self, session_id: str, user_id: str='') -> bool:
        return subsystems_for(self).sessions._temp_skip_memory(session_id, user_id)

    def temp_closing(self, session_id: str) -> bool:
        return subsystems_for(self).sessions.temp_closing(session_id)

    def _temp_reply_note(self, session_id: str, user_id: str='') -> str:
        return subsystems_for(self).sessions._temp_reply_note(session_id, user_id)

    def temp_summary_note(self, session_id: str) -> str:
        return subsystems_for(self).sessions.temp_summary_note(session_id)

    def refresh_sessions(self) -> None:
        return subsystems_for(self).sessions.refresh_sessions()

    async def _adopt_temp_session(self, target: str, receipt: SendReceipt, *, origin: str='') -> None:
        return await subsystems_for(self).sessions._adopt_temp_session(target, receipt, origin=origin)

    async def sweep_temp_sessions(self, *, now: float=0.0) -> int:
        return await subsystems_for(self).sessions.sweep_temp_sessions(now=now)

    async def note_temp_round(self, session_id: str, *, user_id: str='', last_lines: list[str] | None=None) -> None:
        return await subsystems_for(self).sessions.note_temp_round(session_id, user_id=user_id, last_lines=last_lines)

    async def fail_temp_session(self, session_id: str, *, reason: str='undeliverable') -> None:
        return await subsystems_for(self).sessions.fail_temp_session(session_id, reason=reason)

    async def _refresh_temp_row(self, umo: str) -> dict[str, Any] | None:
        return await subsystems_for(self).sessions._refresh_temp_row(umo)

    async def _temp_summarize(self, session_id: str, *, extra_lines: list[str] | None=None) -> str:
        return await subsystems_for(self).sessions._temp_summarize(session_id, extra_lines=extra_lines)

    async def release_temp_session(self, session_id: str) -> bool:
        return await subsystems_for(self).sessions.release_temp_session(session_id)

    async def revive_temp_sessions(self, session_ids: list[str] | None=None) -> int:
        return await subsystems_for(self).sessions.revive_temp_sessions(session_ids)

    def group_of(self, session_id: str) -> Any | None:
        return subsystems_for(self).sessions.group_of(session_id)

    def member_sessions(self, session_id: str) -> list[str]:
        return subsystems_for(self).sessions.member_sessions(session_id)

    def group_by_id(self, group_id: str) -> Any | None:
        return subsystems_for(self).sessions.group_by_id(group_id)

    def scope_session(self, value: str) -> str:
        return subsystems_for(self).sessions.scope_session(value)

    def group_sessions(self, session_id: str) -> list[str]:
        return subsystems_for(self).sessions.group_sessions(session_id)

    def scope_id(self, session_id: str) -> str:
        return subsystems_for(self).sessions.scope_id(session_id)

    def main_session(self, session_id: str) -> str:
        return subsystems_for(self).sessions.main_session(session_id)

    def _group_state_key(self, session_id: str) -> str:
        return subsystems_for(self).sessions._group_state_key(session_id)

    def _temp_origin_of(self, session_id: str) -> str:
        return subsystems_for(self).sessions._temp_origin_of(session_id)

    def state_key(self, session_id: str) -> str:
        return subsystems_for(self).sessions.state_key(session_id)

    def tick_session_ids(self) -> list[str]:
        return subsystems_for(self).sessions.tick_session_ids()

    @staticmethod
    def dedupe_session_refs(values: Any) -> list[str]:
        return SessionSubsystem.dedupe_session_refs(values)

    @classmethod
    def schedule_session_ids(cls, schedule: Any) -> list[str]:
        return SessionSubsystem.schedule_session_ids.__func__(cls, schedule)

    def canonical_schedule_sessions(self, sessions: Any) -> list[str]:
        return subsystems_for(self).sessions.canonical_schedule_sessions(sessions)

    def schedule_sessions_of(self, schedule: Any) -> list[str]:
        return subsystems_for(self).sessions.schedule_sessions_of(schedule)

    def normalize_schedule_sessions(self, schedules: Any) -> tuple[Any, list[str]]:
        return subsystems_for(self).sessions.normalize_schedule_sessions(schedules)

    def schedule_candidates(self, schedule: Any, session_id: str) -> list[str]:
        return subsystems_for(self).sessions.schedule_candidates(schedule, session_id)

    def schedule_lock_targets(self, schedule: Any, session_id: str) -> list[str]:
        return subsystems_for(self).sessions.schedule_lock_targets(schedule, session_id)

    def schedule_targets(self, schedule: Any, session_id: str) -> list[str]:
        return subsystems_for(self).sessions.schedule_targets(schedule, session_id)

    def schedule_target(self, schedule: Any, session_id: str) -> str:
        return subsystems_for(self).sessions.schedule_target(schedule, session_id)

    async def resolve_schedule_target(self, state: WorldState, schedule: Any, session_id: str) -> str:
        return await subsystems_for(self).sessions.resolve_schedule_target(state, schedule, session_id)

    async def _pick_schedule_session(self, state: WorldState, schedule: Any, members: list[str]) -> str:
        return await subsystems_for(self).sessions._pick_schedule_session(state, schedule, members)

    def schedule_in_scope(self, schedule: Any, session_id: str) -> bool:
        return subsystems_for(self).sessions.schedule_in_scope(schedule, session_id)

    def session_note(self, session_id: str) -> str:
        return subsystems_for(self).sessions.session_note(session_id)

    def session_group_name(self, session_id: str) -> str:
        return subsystems_for(self).sessions.session_group_name(session_id)

    def note_session_name(self, session_id: str, name: str) -> None:
        return subsystems_for(self).sessions.note_session_name(session_id, name)

    def session_display_name(self, session_id: str, state: WorldState | None=None) -> str:
        return subsystems_for(self).sessions.session_display_name(session_id, state)

    def sent_labels(self, receipts: Any, state: WorldState) -> str:
        return subsystems_for(self).sessions.sent_labels(receipts, state)

    def session_directory(self, state: WorldState, current: str='') -> str:
        return subsystems_for(self).sessions.session_directory(state, current)

    def session_directory_static(self, state: WorldState) -> str:
        return subsystems_for(self).sessions.session_directory_static(state)

    def session_directory_runtime(self, state: WorldState, current: str='') -> str:
        return subsystems_for(self).sessions.session_directory_runtime(state, current)

    def _stable_prompt_kwargs(self, state: WorldState, *, current_session: str='', blocked_actions: set[str] | None=None, include_meme: bool=True, agent_actions_override: set[str] | None=None) -> dict[str, Any]:
        return subsystems_for(self).topic_pipeline._stable_prompt_kwargs(state, current_session=current_session, blocked_actions=blocked_actions, include_meme=include_meme, agent_actions_override=agent_actions_override)

    def _dm_people_line(self, state: WorldState) -> str:
        return subsystems_for(self).sessions._dm_people_line(state)

    def resolve_send_to(self, state: WorldState, value: Any, *, fallback: str, here: str='') -> str:
        return subsystems_for(self).sessions.resolve_send_to(state, value, fallback=fallback, here=here)

    def _shared_group(self, target: str, place: str) -> str:
        return subsystems_for(self).sessions._shared_group(target, place)

    def _adopt_private_target(self, session_id: str, state: WorldState, here: str='') -> None:
        return subsystems_for(self).sessions._adopt_private_target(session_id, state, here)

    def _resolve_person_target(self, state: WorldState, text: str, *, here: str='') -> tuple[bool, str]:
        return subsystems_for(self).sessions._resolve_person_target(state, text, here=here)

    def _match_person(self, state: WorldState, text: str, *, here: str='') -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        return subsystems_for(self).sessions._match_person(state, text, here=here)

    def group_hint(self, session_id: str) -> str:
        return subsystems_for(self).sessions.group_hint(session_id)

    def _prime_person_hint(self, session_id: str, target: str) -> None:
        return subsystems_for(self).sessions._prime_person_hint(session_id, target)

    def _profile_key(self, session_id: str) -> str:
        return subsystems_for(self).sessions._profile_key(session_id)

    def _remember_person_hint(self, session_id: str, *, user_id: Any='', group_id: Any='', groups: Any=None) -> None:
        return subsystems_for(self).sessions._remember_person_hint(session_id, user_id=user_id, group_id=group_id, groups=groups)

    def dm_enabled(self) -> bool:
        return subsystems_for(self).sessions.dm_enabled()

    def unreachable_reason(self, target: str) -> str:
        return subsystems_for(self).sessions.unreachable_reason(target)

    def _can_try_anyway(self, target: str) -> bool:
        return subsystems_for(self).sessions._can_try_anyway(target)

    def _messenger_hint(self, session_id: str) -> dict[str, Any]:
        return subsystems_for(self).sessions._messenger_hint(session_id)

    def _miss_target_names(self, targets: Any, state: Any=None) -> str:
        return subsystems_for(self).sessions._miss_target_names(targets, state)

    def delivery_failed_note(self, targets: Any, *, state: Any=None, reason: str='') -> str:
        return subsystems_for(self).sessions.delivery_failed_note(targets, state=state, reason=reason)

    def _spoken_reason(self, reason: str) -> str:
        return subsystems_for(self).sessions._spoken_reason(reason)

    def delivery_miss_hint(self, targets: Any, *, state: Any=None, reason: str='') -> str:
        return subsystems_for(self).sessions.delivery_miss_hint(targets, state=state, reason=reason)

    async def note_delivery_miss(self, session_id: str, hint: str) -> bool:
        return await subsystems_for(self).sessions.note_delivery_miss(session_id, hint)

    def _take_delivery_miss_note(self, state: Any) -> str:
        return subsystems_for(self).sessions._take_delivery_miss_note(state)

    async def dm_quota_left(self, now: float=0.0) -> int:
        return await subsystems_for(self).sessions.dm_quota_left(now)

    async def _record_dm_send(self, state: WorldState, target: str, *, count: int=1) -> None:
        return await subsystems_for(self).sessions._record_dm_send(state, target, count=count)

    def dm_session_id(self, user_id: Any, *, template: str='', session_id: str='') -> str:
        return subsystems_for(self).sessions.dm_session_id(user_id, template=template, session_id=session_id)

    def common_groups(self, session_id: str, user_id: Any) -> list[str]:
        return subsystems_for(self).sessions.common_groups(session_id, user_id)

    def known_people(self, session_id: str, *, limit: int=20) -> list[dict[str, Any]]:
        return subsystems_for(self).sessions.known_people(session_id, limit=limit)

    def session_ref_matches(self, session_id: str, text: str) -> bool:
        return subsystems_for(self).sessions.session_ref_matches(session_id, text)

    def resolve_session_refs(self, values: Any, *, session_id: str='') -> list[str]:
        return subsystems_for(self).sessions.resolve_session_refs(values, session_id=session_id)

    def default_node_id(self) -> str:
        return subsystems_for(self).sessions.default_node_id()

    def node(self, node_id: str) -> NodeDef | None:
        return subsystems_for(self).sessions.node(node_id)

    def lock(self, session_id: str) -> asyncio.Lock:
        return subsystems_for(self).state_vitals.lock(session_id)

    def is_busy(self, session_id: str) -> bool:
        return subsystems_for(self).state_vitals.is_busy(session_id)

    async def set_chat_summary(self, session_id: str, target_session: str, text: str) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals.set_chat_summary(session_id, target_session, text)

    async def load_state(self, session_id: str, *, cold_start: bool=True) -> WorldState:
        return await subsystems_for(self).state_vitals.load_state(session_id, cold_start=cold_start)

    async def _adopt_group_state(self, key: str) -> WorldState | None:
        return await subsystems_for(self).state_vitals._adopt_group_state(key)

    def _default_state(self, session_id: str) -> WorldState:
        return subsystems_for(self).state_vitals._default_state(session_id)

    async def _cold_start(self, session_id: str) -> WorldState:
        return await subsystems_for(self).state_vitals._cold_start(session_id)

    async def _seed_preset_memories(self, state: WorldState) -> None:
        return await subsystems_for(self).state_vitals._seed_preset_memories(state)

    @staticmethod
    def _immutable_plan_step(step: dict[str, Any]) -> dict[str, Any]:
        return StateVitalsSubsystem._immutable_plan_step(step)

    async def _register_plan_executions(self, plan: dict[str, Any] | None) -> None:
        return await subsystems_for(self).state_vitals._register_plan_executions(plan)

    async def save_state(self, state: WorldState) -> None:
        return await subsystems_for(self).state_vitals.save_state(state)

    def _buffer_dropped_chat(self) -> bool:
        return subsystems_for(self).state_vitals._buffer_dropped_chat()

    async def _reacquire_state_lock(self, lock: asyncio.Lock) -> None:
        return await subsystems_for(self).state_vitals._reacquire_state_lock(lock)

    @staticmethod
    def _adopt_fresh_state(state: WorldState, fresh: WorldState) -> None:
        return StateVitalsSubsystem._adopt_fresh_state(state, fresh)

    def action_busy(self, session_id: str) -> bool:
        return subsystems_for(self).state_vitals.action_busy(session_id)

    def request_cancel(self, session_id: str, *, reason: str='') -> dict[str, Any]:
        return subsystems_for(self).state_vitals.request_cancel(session_id, reason=reason)

    def cancel_requested(self, session_id: str) -> dict[str, Any] | None:
        return subsystems_for(self).state_vitals.cancel_requested(session_id)

    def cancel_pending(self, session_id: str) -> bool:
        return subsystems_for(self).state_vitals.cancel_pending(session_id)

    def clear_cancel_request(self, session_id: str) -> None:
        return subsystems_for(self).state_vitals.clear_cancel_request(session_id)

    def note_new_request(self, session_id: str) -> float:
        return subsystems_for(self).state_vitals.note_new_request(session_id)

    def new_request_since(self, session_id: str, since: float) -> bool:
        return subsystems_for(self).state_vitals.new_request_since(session_id, since)

    def _take_cancel(self, state: WorldState) -> str:
        return subsystems_for(self).state_vitals._take_cancel(state)

    async def _await_cancellable(self, session_id: str, awaitable: Any, *, what: str, timeout: float | None=None, state: WorldState | None=None) -> tuple[bool, Any]:
        return await subsystems_for(self).state_vitals._await_cancellable(session_id, awaitable, what=what, timeout=timeout, state=state)

    async def _wait_cancellable(self, session_id: str, task: 'asyncio.Future[Any]', *, what: str, timeout: float | None=None) -> tuple[bool, Any]:
        return await subsystems_for(self).state_vitals._wait_cancellable(session_id, task, what=what, timeout=timeout)

    def _abandon_cancelled(self, state: WorldState, outcome: TickOutcome | None, what: str) -> str:
        return subsystems_for(self).state_vitals._abandon_cancelled(state, outcome, what)

    @staticmethod
    def _cancel_aborted(outcome: TickOutcome | None) -> bool:
        return StateVitalsSubsystem._cancel_aborted(outcome)

    async def _cancel_plan_executions(self, plan: Any, *, keep_execution_ids: Iterable[str]=()) -> None:
        return await subsystems_for(self).state_vitals._cancel_plan_executions(plan, keep_execution_ids=keep_execution_ids)

    async def _expire_plan(self, state: WorldState) -> None:
        return await subsystems_for(self).state_vitals._expire_plan(state)

    async def _stop_actions_for_cancel(self, state: WorldState, outcome: TickOutcome, reason: str) -> None:
        return await subsystems_for(self).state_vitals._stop_actions_for_cancel(state, outcome, reason)

    def abilities_line(self, state: WorldState) -> str:
        return subsystems_for(self).events_engine.abilities_line(state)

    def pending_event_line(self, state: WorldState) -> str:
        return subsystems_for(self).events_engine.pending_event_line(state)

    def autonomous_prompt_note(self, state: WorldState) -> str:
        return subsystems_for(self).events_engine.autonomous_prompt_note(state)

    def _ensure_abilities(self, state: WorldState) -> dict[str, float]:
        return subsystems_for(self).events_engine._ensure_abilities(state)

    def _event_time(self) -> float:
        return subsystems_for(self).events_engine._event_time()

    def prune_aftermaths(self, state: WorldState, *, now: float | None=None) -> list[dict[str, Any]]:
        return subsystems_for(self).events_engine.prune_aftermaths(state, now=now)

    def record_aftermath(self, state: WorldState, aftermath: dict[str, Any] | None=None, *, kind: str='', hours: float=0.0, label: str='', source_title: str='', now: float | None=None) -> dict[str, Any] | None:
        return subsystems_for(self).events_engine.record_aftermath(state, aftermath, kind=kind, hours=hours, label=label, source_title=source_title, now=now)

    def active_aftermath(self, state: WorldState, kind: str='', *, now: float | None=None) -> dict[str, Any] | None:
        return subsystems_for(self).events_engine.active_aftermath(state, kind, now=now)

    def has_aftermath(self, state: WorldState, kind: str, *, now: float | None=None) -> bool:
        return subsystems_for(self).events_engine.has_aftermath(state, kind, now=now)

    def visible_scar_note(self, state: WorldState, *, now: float | None=None) -> str:
        return subsystems_for(self).events_engine.visible_scar_note(state, now=now)

    def aftermath_prompt_block(self, state: WorldState, *, now: float | None=None) -> str:
        return subsystems_for(self).events_engine.aftermath_prompt_block(state, now=now)

    def prune_social_receipts(self, state: WorldState, *, now: float | None=None) -> list[dict[str, Any]]:
        return subsystems_for(self).events_engine.prune_social_receipts(state, now=now)

    def record_social_receipt(self, state: WorldState, *, user_id: str, user_name: str='', kind: str, summary: str, ttl_hours: float=36.0, now: float | None=None) -> dict[str, Any] | None:
        return subsystems_for(self).events_engine.record_social_receipt(state, user_id=user_id, user_name=user_name, kind=kind, summary=summary, ttl_hours=ttl_hours, now=now)

    def social_receipt_for(self, state: WorldState, user_id: str, *, now: float | None=None) -> dict[str, Any] | None:
        return subsystems_for(self).events_engine.social_receipt_for(state, user_id, now=now)

    def _interrupt_pending(self) -> bool:
        return subsystems_for(self).events_engine._interrupt_pending()

    def _event_gap_reason(self, state: WorldState, now: float) -> str:
        return subsystems_for(self).events_engine._event_gap_reason(state, now)

    def _stay_up_penalty(self, state: WorldState) -> float:
        return subsystems_for(self).events_engine._stay_up_penalty(state)

    @staticmethod
    def _today_key(now: float) -> str:
        return EventsSubsystem._today_key(now)

    def world_day_key(self, now: float | None=None) -> str:
        return subsystems_for(self).events_engine.world_day_key(now)

    def _roll_day_mood(self, state: WorldState, now: float) -> bool:
        return subsystems_for(self).events_engine._roll_day_mood(state, now)

    def _event_block_reason(self, state: WorldState, now: float, *, manual: bool=False) -> str:
        return subsystems_for(self).events_engine._event_block_reason(state, now, manual=manual)

    def _event_allowed(self, state: WorldState, now: float) -> bool:
        return subsystems_for(self).events_engine._event_allowed(state, now)

    def _event_roll_gap_hours(self, state: WorldState, now: float) -> float:
        return subsystems_for(self).events_engine._event_roll_gap_hours(state, now)

    def _roll_event_tier(self, state: WorldState, now: float, gap_hours: float) -> tuple[str, dict[str, float]]:
        return subsystems_for(self).events_engine._roll_event_tier(state, now, gap_hours)

    def _pick_genre(self, state: WorldState, tier: str='') -> dict[str, Any] | None:
        return subsystems_for(self).events_engine._pick_genre(state, tier)

    @staticmethod
    def _genre_weight(item: dict[str, Any], tier: str) -> float:
        return EventsSubsystem._genre_weight(item, tier)

    @staticmethod
    def _genre_values(raw: Any) -> list[str]:
        return EventsSubsystem._genre_values(raw)

    def _sample_rotate(self, values: list[str], count: int) -> list[str]:
        return subsystems_for(self).events_engine._sample_rotate(values, count)

    def _sample_genre(self, genre: dict[str, Any]) -> dict[str, Any]:
        return subsystems_for(self).events_engine._sample_genre(genre)

    def _event_recent_hooks(self, state: WorldState) -> list[str]:
        return subsystems_for(self).events_engine._event_recent_hooks(state)

    def _active_thread(self, state: WorldState) -> dict[str, Any] | None:
        return subsystems_for(self).events_engine._active_thread(state)

    def _active_threads(self, state: WorldState) -> list[dict[str, Any]]:
        return subsystems_for(self).events_engine._active_threads(state)

    def _exclusive_thread(self, state: WorldState) -> dict[str, Any] | None:
        return subsystems_for(self).events_engine._exclusive_thread(state)

    def _ambient_threads(self, state: WorldState) -> list[dict[str, Any]]:
        return subsystems_for(self).events_engine._ambient_threads(state)

    def _span_thread(self, state: WorldState, span: str) -> dict[str, Any] | None:
        return subsystems_for(self).events_engine._span_thread(state, span)

    def _event_span_limits(self, span: str) -> tuple[int, float]:
        return subsystems_for(self).events_engine._event_span_limits(span)

    def _exclusive_cooldown_reason(self, state: WorldState, now: float) -> str:
        return subsystems_for(self).events_engine._exclusive_cooldown_reason(state, now)

    def _event_slot_reason(self, state: WorldState, package: EventPackage, now: float) -> str:
        return subsystems_for(self).events_engine._event_slot_reason(state, package, now)

    def _note_thread_closed(self, state: WorldState, thread: dict[str, Any], now: float) -> None:
        return subsystems_for(self).events_engine._note_thread_closed(state, thread, now)

    def _wake_dormant_threads(self, state: WorldState, now: float) -> int:
        return subsystems_for(self).events_engine._wake_dormant_threads(state, now)

    def _event_weight_factors(self, state: WorldState, now: float) -> dict[str, float]:
        return subsystems_for(self).events_engine._event_weight_factors(state, now)

    def _thread_critical(self, thread: dict[str, Any] | None) -> bool:
        return subsystems_for(self).events_engine._thread_critical(thread)

    def _thread_package(self, thread: dict[str, Any] | None, *, source: str='pool') -> EventPackage | None:
        return subsystems_for(self).events_engine._thread_package(thread, source=source)

    def _advance_thread_phase(self, thread: dict[str, Any] | None, phase: str, *, now: float=0.0) -> bool:
        return subsystems_for(self).events_engine._advance_thread_phase(thread, phase, now=now)

    def _event_place(self, package: EventPackage, state: WorldState) -> tuple[str, str]:
        return subsystems_for(self).events_engine._event_place(package, state)

    def _event_place_line(self, thread: dict[str, Any] | None) -> str:
        return subsystems_for(self).events_engine._event_place_line(thread)

    def _journal_time_text(self, at: float, now: float) -> str:
        return subsystems_for(self).events_engine._journal_time_text(at, now)

    def event_journal(self, state: WorldState, now: float | None=None) -> str:
        return subsystems_for(self).events_engine.event_journal(state, now)

    def schedule_journal(self, state: WorldState, now: float | None=None) -> str:
        return subsystems_for(self).events_engine.schedule_journal(state, now)

    def _next_time_text(self, schedule: Any, moment: datetime) -> str:
        return subsystems_for(self).events_engine._next_time_text(schedule, moment)

    def _thread_suspended(self, state: WorldState, thread: dict[str, Any] | None, now: float) -> bool:
        return subsystems_for(self).events_engine._thread_suspended(state, thread, now)

    async def _generate_event_package(self, state: WorldState, node: NodeDef | None, *, tier: str, seed: str='', thread: dict[str, Any] | None=None, genre: dict[str, Any] | None=None) -> EventPackage | None:
        return await subsystems_for(self).events_engine._generate_event_package(state, node, tier=tier, seed=seed, thread=thread, genre=genre)

    def _event_current_action_line(self, state: WorldState) -> str:
        return subsystems_for(self).events_engine._event_current_action_line(state)

    def _event_failure_lines(self, state: WorldState) -> str:
        return subsystems_for(self).events_engine._event_failure_lines(state)

    def _note_event_failure(self, state: WorldState, package: EventPackage, settlement: Any) -> None:
        return subsystems_for(self).events_engine._note_event_failure(state, package, settlement)

    def _event_stake_of(self, package: EventPackage) -> str:
        return subsystems_for(self).events_engine._event_stake_of(package)

    def _ensure_event_stake(self, package: EventPackage) -> str:
        return subsystems_for(self).events_engine._ensure_event_stake(package)

    def _ensure_event_lead(self, package: EventPackage, state: WorldState, node: NodeDef | None) -> str:
        return subsystems_for(self).events_engine._ensure_event_lead(package, state, node)

    @staticmethod
    def _event_text_links(text: str, haystack: str) -> bool:
        return EventsSubsystem._event_text_links(text, haystack)

    def _event_quality_issues(self, package: EventPackage, state: WorldState, node: NodeDef | None, *, current_action: str='', chat_summary: str='') -> list[str]:
        return subsystems_for(self).events_engine._event_quality_issues(package, state, node, current_action=current_action, chat_summary=chat_summary)

    def _conservative_event_package(self, package: EventPackage, state: WorldState, node: NodeDef | None) -> EventPackage:
        return subsystems_for(self).events_engine._conservative_event_package(package, state, node)

    def _state_persona_line(self, state: WorldState, node: NodeDef | None) -> str:
        return subsystems_for(self).events_engine._state_persona_line(state, node)

    async def _maybe_run_event(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome) -> None:
        return await subsystems_for(self).events_engine._maybe_run_event(state, node, outcome)

    async def _start_event(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, *, tier: str, seed: str='', source: str='roll', thread: dict[str, Any] | None=None, roll_info: dict[str, float] | None=None) -> None:
        return await subsystems_for(self).events_engine._start_event(state, node, outcome, tier=tier, seed=seed, source=source, thread=thread, roll_info=roll_info)

    def _seed_package(self, seed: str, *, tier: str='small') -> EventPackage:
        return subsystems_for(self).events_engine._seed_package(seed, tier=tier)

    def _cached_decision(self, thread: dict[str, Any]) -> Decision | None:
        return subsystems_for(self).events_engine._cached_decision(thread)

    async def _run_event_step(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, thread: dict[str, Any], package: EventPackage, *, second_round: bool=False, suggestions: Any=None, recap: bool=False) -> None:
        return await subsystems_for(self).events_engine._run_event_step(state, node, outcome, thread, package, second_round=second_round, suggestions=suggestions, recap=recap)

    def _render_options(self, state: WorldState, package: EventPackage) -> list[str]:
        return subsystems_for(self).events_engine._render_options(state, package)

    async def _ask_for_help(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, thread: dict[str, Any], package: EventPackage, decision: Decision, *, defer_to_reply: bool=False) -> None:
        return await subsystems_for(self).events_engine._ask_for_help(state, node, outcome, thread, package, decision, defer_to_reply=defer_to_reply)

    async def _promote_queued_help_after_reply(self, state: WorldState, outcome: Any, session_id: str) -> None:
        return await subsystems_for(self).events_engine._promote_queued_help_after_reply(state, outcome, session_id)

    async def _compose_help_lines(self, state: WorldState, package: EventPackage) -> list[str]:
        return await subsystems_for(self).events_engine._compose_help_lines(state, package)

    def _max_say_lines(self) -> int:
        return subsystems_for(self).events_engine._max_say_lines()

    def _help_block_reason(self, state: WorldState) -> str:
        return subsystems_for(self).events_engine._help_block_reason(state)

    def _event_public_speech(self, state: WorldState) -> bool:
        return subsystems_for(self).events_engine._event_public_speech(state)

    def _event_say_limit(self, kind: str='ask') -> int:
        return subsystems_for(self).events_engine._event_say_limit(kind)

    async def _resolve_event_step(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, thread: dict[str, Any], package: EventPackage, decision: Decision, *, suggestions: Any=None, forced: bool=False) -> None:
        return await subsystems_for(self).events_engine._resolve_event_step(state, node, outcome, thread, package, decision, suggestions=suggestions, forced=forced)

    async def _compose_event_speech(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, thread: dict[str, Any], package: EventPackage, decision: Decision, settlement: Any, check: Any, *, followup: str, share_allowed: bool) -> tuple[list[str], str]:
        return await subsystems_for(self).events_engine._compose_event_speech(state, node, outcome, thread, package, decision, settlement, check, followup=followup, share_allowed=share_allowed)

    def _event_contribution_lines(self, thread: dict[str, Any] | None) -> str:
        return subsystems_for(self).events_engine._event_contribution_lines(thread)

    def _event_audience_line(self, state: WorldState, thread: dict[str, Any] | None) -> str:
        return subsystems_for(self).events_engine._event_audience_line(state, thread)

    def _mark_audience(self, thread: dict[str, Any], session_id: str, revision: int) -> None:
        return subsystems_for(self).events_engine._mark_audience(thread, session_id, revision)

    async def _maybe_topic_for_event(self, state: WorldState, thread: dict[str, Any] | None, package: EventPackage, settlement: Any) -> None:
        return await subsystems_for(self).events_engine._maybe_topic_for_event(state, thread, package, settlement)

    def _photo_action_id(self) -> str:
        return subsystems_for(self).events_engine._photo_action_id()

    async def photo_now(self, state: WorldState, *, intent: str='', reason: str='') -> str:
        return await subsystems_for(self).events_engine.photo_now(state, intent=intent, reason=reason)

    def _photo_urge(self, state: WorldState, package: EventPackage, tendency: float) -> float:
        return subsystems_for(self).events_engine._photo_urge(state, package, tendency)

    def _photo_scene(self, thread: dict[str, Any]) -> str:
        return subsystems_for(self).events_engine._photo_scene(thread)

    async def _maybe_photo_for_event(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, thread: dict[str, Any], package: EventPackage, *, share_allowed: bool=True) -> None:
        return await subsystems_for(self).events_engine._maybe_photo_for_event(state, node, outcome, thread, package, share_allowed=share_allowed)

    async def _settle_micro(self, state: WorldState, outcome: TickOutcome, thread: dict[str, Any], package: EventPackage) -> None:
        return await subsystems_for(self).events_engine._settle_micro(state, outcome, thread, package)

    async def _settle_event(self, state: WorldState, node: NodeDef | None, package: EventPackage, decision: Decision, *, check: Any, suggestions: Any=None, thread: dict[str, Any] | None=None):
        return await subsystems_for(self).events_engine._settle_event(state, node, package, decision, check=check, suggestions=suggestions, thread=thread)

    def _take_event_retry_bonus(self, thread: dict[str, Any] | None) -> float:
        return subsystems_for(self).events_engine._take_event_retry_bonus(thread)

    def _event_party_id(self, state: WorldState, thread: dict[str, Any] | None) -> tuple[str, str]:
        return subsystems_for(self).events_engine._event_party_id(state, thread)

    async def _apply_event_cost(self, state: WorldState, outcome: TickOutcome, thread: dict[str, Any], package: EventPackage, settlement: Any, *, check: Any, decision: Decision):
        return await subsystems_for(self).events_engine._apply_event_cost(state, outcome, thread, package, settlement, check=check, decision=decision)

    def _thread_by_id(self, state: WorldState, thread_id: str) -> dict[str, Any] | None:
        return subsystems_for(self).events_engine._thread_by_id(state, thread_id)

    def _event_action_budget(self, state: WorldState, thread: dict[str, Any]) -> int:
        return subsystems_for(self).events_engine._event_action_budget(state, thread)

    def _event_action_defs(self, state: WorldState, thread: dict[str, Any]) -> list[ActionDef]:
        return subsystems_for(self).events_engine._event_action_defs(state, thread)

    def event_action_lines(self, defs: list[ActionDef]) -> str:
        return subsystems_for(self).events_engine.event_action_lines(defs)

    def _event_observation_text(self, thread: dict[str, Any]) -> str:
        return subsystems_for(self).events_engine._event_observation_text(thread)

    async def _run_event_action(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, thread: dict[str, Any], package: EventPackage, decision: Decision) -> None:
        return await subsystems_for(self).events_engine._run_event_action(state, node, outcome, thread, package, decision)

    async def _latest_event_id(self, session_id: str) -> int:
        return await subsystems_for(self).events_engine._latest_event_id(session_id)

    async def _action_results_since(self, session_id: str, marker: int) -> list[str]:
        return await subsystems_for(self).events_engine._action_results_since(session_id, marker)

    def _followup_package(self, thread: dict[str, Any], hint: str) -> EventPackage:
        return subsystems_for(self).events_engine._followup_package(thread, hint)

    async def _continue_thread(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, now: float, *, thread_id: str='') -> bool:
        return await subsystems_for(self).events_engine._continue_thread(state, node, outcome, now, thread_id=thread_id)

    def _audience_known(self, state: WorldState, thread: dict[str, Any] | None) -> int:
        return subsystems_for(self).events_engine._audience_known(state, thread)

    def _audience_behind(self, state: WorldState, thread: dict[str, Any] | None) -> bool:
        return subsystems_for(self).events_engine._audience_behind(state, thread)

    def _needs_recap(self, state: WorldState, thread: dict[str, Any]) -> bool:
        return subsystems_for(self).events_engine._needs_recap(state, thread)

    def _event_share_mode(self, tier: str) -> str:
        return subsystems_for(self).events_engine._event_share_mode(tier)

    def _event_step_no(self, thread: dict[str, Any] | None) -> int:
        return subsystems_for(self).events_engine._event_step_no(thread)

    def _event_share_allows(self, state: WorldState, *, tier: str, thread: dict[str, Any] | None=None, followup: str='', ask_for_help: bool=False, from_help_reply: bool=False) -> bool:
        return subsystems_for(self).events_engine._event_share_allows(state, tier=tier, thread=thread, followup=followup, ask_for_help=ask_for_help, from_help_reply=from_help_reply)

    def _event_must_continue(self, thread: dict[str, Any] | None, *, tier: str) -> bool:
        return subsystems_for(self).events_engine._event_must_continue(thread, tier=tier)

    def _note_event_memory(self, state: WorldState, package: EventPackage, settlement: Any, thread: dict[str, Any], *, followup: str) -> None:
        return subsystems_for(self).events_engine._note_event_memory(state, package, settlement, thread, followup=followup)

    def _apply_thread_target(self, state: WorldState, outcome: TickOutcome, thread: dict[str, Any] | None) -> None:
        return subsystems_for(self).events_engine._apply_thread_target(state, outcome, thread)

    async def _compose_remind_line(self, state: WorldState, *, title: str, hook: str, asked: str) -> str:
        return await subsystems_for(self).events_engine._compose_remind_line(state, title=title, hook=hook, asked=asked)

    async def _advance_pending_help(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, now: float) -> None:
        return await subsystems_for(self).events_engine._advance_pending_help(state, node, outcome, now)

    async def _filter_suggestions(self, state: WorldState, package: EventPackage, decision: Decision, messages: list[str]):
        return await subsystems_for(self).events_engine._filter_suggestions(state, package, decision, messages)

    def _record_thread_contributions(self, thread: dict[str, Any], suggestions: Any, *, user_id: str='', user_name: str='', session_id: str='', now: float=0.0) -> list[dict[str, Any]]:
        return subsystems_for(self).events_engine._record_thread_contributions(thread, suggestions, user_id=user_id, user_name=user_name, session_id=session_id, now=now)

    def _contribution_rounds(self, thread: dict[str, Any]) -> int:
        return subsystems_for(self).events_engine._contribution_rounds(thread)

    async def _consume_help_reply(self, ctx: MessageContext) -> ReplyOutcome | None:
        return await subsystems_for(self).events_engine._consume_help_reply(ctx)

    @staticmethod
    def _persona_brief_key(persona: str) -> str:
        return StateVitalsSubsystem._persona_brief_key(persona)

    async def persona_brief_state(self, session_id: str) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals.persona_brief_state(session_id)

    async def _latest_persona_brief(self) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals._latest_persona_brief()

    async def save_persona_brief(self, session_id: str, brief: str, *, source: str='manual', persona_text: str='') -> str:
        return await subsystems_for(self).state_vitals.save_persona_brief(session_id, brief, source=source, persona_text=persona_text)

    async def generate_persona_brief(self, session_id: str, *, persona_text: str='') -> str:
        return await subsystems_for(self).state_vitals.generate_persona_brief(session_id, persona_text=persona_text)

    async def event_persona_brief(self, session_id: str) -> str:
        return await subsystems_for(self).state_vitals.event_persona_brief(session_id)

    def persona_samples(self) -> list[dict[str, Any]]:
        return subsystems_for(self).state_vitals.persona_samples()

    async def run_eval(self, session_id: str, rounds: list[dict[str, Any]], *, llm: Any=None, concurrency: int=3, user_name: str='测试者', variant: str='full', director_llm: Any=None) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals.run_eval(session_id, rounds, llm=llm, concurrency=concurrency, user_name=user_name, variant=variant, director_llm=director_llm)

    async def generate_eval_script(self, session_id: str, rounds: int=20) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals.generate_eval_script(session_id, rounds)

    def _persona_text_now(self) -> str:
        return subsystems_for(self).state_vitals._persona_text_now()

    async def review_persona(self, session_id: str) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals.review_persona(session_id)

    def apply_persona_changes(self, rewrites: list[dict[str, Any]] | None=None, adds: list[dict[str, Any]] | None=None) -> dict[str, Any]:
        return subsystems_for(self).state_vitals.apply_persona_changes(rewrites, adds)

    async def generate_voice_samples(self, session_id: str, scenes: list[str] | None=None, *, persona_text: str='') -> dict[str, Any]:
        return await subsystems_for(self).state_vitals.generate_voice_samples(session_id, scenes, persona_text=persona_text)

    def tone_signal(self, state: WorldState, text: str='') -> str:
        return subsystems_for(self).state_vitals.tone_signal(state, text)

    def voice_sample_lines(self, state: WorldState, session_id: str, *, signal: str='', preview: bool=False) -> list[dict[str, Any]]:
        return subsystems_for(self).state_vitals.voice_sample_lines(state, session_id, signal=signal, preview=preview)

    def voice_sample_candidates_from_chat(self, state: WorldState, *, limit: int=12) -> list[dict[str, Any]]:
        return subsystems_for(self).state_vitals.voice_sample_candidates_from_chat(state, limit=limit)

    async def pending_intervention(self, session_id: str) -> float:
        return await subsystems_for(self).state_vitals.pending_intervention(session_id)

    async def submit_event(self, session_id: str, text: str) -> str:
        return await subsystems_for(self).state_vitals.submit_event(session_id, text)

    async def advance_thread(self, session_id: str, thread_id: str='') -> str:
        return await subsystems_for(self).state_vitals.advance_thread(session_id, thread_id)

    async def close_thread(self, session_id: str, thread_id: str='') -> str:
        return await subsystems_for(self).state_vitals.close_thread(session_id, thread_id)

    def _thread_waiting_help(self, state: WorldState, thread: dict[str, Any]) -> bool:
        return subsystems_for(self).state_vitals._thread_waiting_help(state, thread)

    async def event_overview(self, session_id: str) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals.event_overview(session_id)

    def _thread_overview(self, state: WorldState, thread: dict[str, Any], *, now: float, active_id: str, help_thread_id: str, help_state: str) -> dict[str, Any]:
        return subsystems_for(self).state_vitals._thread_overview(state, thread, now=now, active_id=active_id, help_thread_id=help_thread_id, help_state=help_state)

    def _is_asleep(self, state: WorldState) -> bool:
        return subsystems_for(self).state_vitals._is_asleep(state)

    def is_asleep(self, state: WorldState) -> bool:
        return subsystems_for(self).state_vitals.is_asleep(state)

    def _wake_hit(self, ctx: MessageContext) -> bool:
        return subsystems_for(self).state_vitals._wake_hit(ctx)

    def _wake_note_text(self, ctx: MessageContext) -> str:
        return subsystems_for(self).state_vitals._wake_note_text(ctx)

    def _wake_leftover(self, text: str) -> str:
        return subsystems_for(self).state_vitals._wake_leftover(text)

    @staticmethod
    def _take_wake_note(state: WorldState) -> str:
        return StateVitalsSubsystem._take_wake_note(state)

    def _sleep_reply_text(self, state: WorldState, ctx: MessageContext) -> str:
        return subsystems_for(self).state_vitals._sleep_reply_text(state, ctx)

    def _sleep_reply_on_cooldown(self, state: WorldState) -> bool:
        return subsystems_for(self).state_vitals._sleep_reply_on_cooldown(state)

    def _startled_config(self):
        return subsystems_for(self).state_vitals._startled_config()

    def _agency_history_stamps(self, state: WorldState) -> list[float]:
        return subsystems_for(self).state_vitals._agency_history_stamps(state)

    def _agency_own_intention(self, state: WorldState, now: float) -> str:
        return subsystems_for(self).state_vitals._agency_own_intention(state, now)

    def _agency_is_familiar(self, profile: Any) -> bool:
        return subsystems_for(self).state_vitals._agency_is_familiar(profile)

    def _agency_gate(self, state: WorldState, parsed: Any, profile: Any, *, now: float) -> agency_rules.AgencyDecision:
        return subsystems_for(self).state_vitals._agency_gate(state, parsed, profile, now=now)

    def _agency_refine(self, decision: agency_rules.AgencyDecision, parsed: Any, *, seed: Any, days_since_last: float) -> agency_rules.AgencyDecision:
        return subsystems_for(self).state_vitals._agency_refine(decision, parsed, seed=seed, days_since_last=days_since_last)

    @staticmethod
    def _agency_say_text(actions: Sequence[Any]) -> str:
        return StateVitalsSubsystem._agency_say_text(actions)

    def _agency_apply(self, parsed: Any, decision: agency_rules.AgencyDecision, *, extra_notes: list[str] | None=None) -> tuple[list[str], list[str]]:
        return subsystems_for(self).state_vitals._agency_apply(parsed, decision, extra_notes=extra_notes)

    @staticmethod
    def _agency_visible_actions(parsed: Any, actions: list[Any]) -> list[Any]:
        return StateVitalsSubsystem._agency_visible_actions(parsed, actions)

    async def _record_agency_choice(self, state: WorldState, decision: agency_rules.AgencyDecision, *, kind: str, kept: list[str] | None=None, dropped: list[str] | None=None, actions_before: list[str] | None=None, actions_after: list[str] | None=None, request: str='', intention_id: str='', outcome: TickOutcome | None=None) -> None:
        return await subsystems_for(self).state_vitals._record_agency_choice(state, decision, kind=kind, kept=kept, dropped=dropped, actions_before=actions_before, actions_after=actions_after, request=request, intention_id=intention_id, outcome=outcome)

    async def _note_agency_unmet(self, state: WorldState, decision: agency_rules.AgencyDecision, *, kind: str, actions_before: list[str] | None=None, actions_after: list[str] | None=None, outcome: TickOutcome | None=None) -> None:
        return await subsystems_for(self).state_vitals._note_agency_unmet(state, decision, kind=kind, actions_before=actions_before, actions_after=actions_after, outcome=outcome)

    def _refresh_intention(self, state: WorldState, now: float) -> bool:
        return subsystems_for(self).state_vitals._refresh_intention(state, now)

    @staticmethod
    def _agency_topic_at(item: dict[str, Any]) -> float:
        return StateVitalsSubsystem._agency_topic_at(item)

    @staticmethod
    def _agency_own_topic_text(item: Mapping[str, Any]) -> str:
        return StateVitalsSubsystem._agency_own_topic_text(item)

    @staticmethod
    def _agency_topic_source(text: str) -> str:
        return StateVitalsSubsystem._agency_topic_source(text)

    @staticmethod
    def _agency_intention_source(intention: Mapping[str, Any]) -> str:
        return StateVitalsSubsystem._agency_intention_source(intention)

    def _agency_intention_quiet(self) -> dict[str, float]:
        return subsystems_for(self).state_vitals._agency_intention_quiet()

    def _agency_intention_quieted(self, state: WorldState, source: str, text: str, to: str, now: float, window: float) -> bool:
        return subsystems_for(self).state_vitals._agency_intention_quieted(state, source, text, to, now, window)

    def _agency_intention_mark_quiet(self, state: WorldState, source: str, to: str, now: float) -> None:
        return subsystems_for(self).state_vitals._agency_intention_mark_quiet(state, source, to, now)

    def _agency_intention_cooling(self, state: WorldState, source: str, text: str, now: float) -> bool:
        return subsystems_for(self).state_vitals._agency_intention_cooling(state, source, text, now)

    def _agency_intention_lived(self, intention: Mapping[str, Any], now: float) -> bool:
        return subsystems_for(self).state_vitals._agency_intention_lived(intention, now)

    @staticmethod
    def _agency_intention_id(text: str, now: float) -> str:
        return StateVitalsSubsystem._agency_intention_id(text, now)

    def _agency_new_intention(self, *, text: Any, kind: str, origin: str, now: float, target: str='', ttl: float=agency_rules.AGENCY_INTENTION_TTL, **extra: Any) -> dict[str, Any]:
        return subsystems_for(self).state_vitals._agency_new_intention(text=text, kind=kind, origin=origin, now=now, target=target, ttl=ttl, **extra)

    def _agency_intention_retired_until(self, state: WorldState, text: Any, now: float) -> float:
        return subsystems_for(self).state_vitals._agency_intention_retired_until(state, text, now)

    def _agency_retire_intention(self, state: WorldState, text: Any, now: float) -> dict[str, float]:
        return subsystems_for(self).state_vitals._agency_retire_intention(state, text, now)

    async def _note_self_intention(self, state: WorldState, text: Any, *, session_id: str='', now: float=0.0) -> bool:
        return await subsystems_for(self).state_vitals._note_self_intention(state, text, session_id=session_id, now=now)

    @staticmethod
    def _agency_action_signature(actions: Any) -> list[str]:
        return StateVitalsSubsystem._agency_action_signature(actions)

    def _agency_current_intention_id(self, state: WorldState) -> str:
        return subsystems_for(self).state_vitals._agency_current_intention_id(state)

    def _agency_note_alternative(self, state: WorldState, note: str) -> None:
        return subsystems_for(self).state_vitals._agency_note_alternative(state, note)

    def _agency_recent_stamps(self, state: WorldState, now: float) -> list[float]:
        return subsystems_for(self).state_vitals._agency_recent_stamps(state, now)

    def _agency_intention_progress(self, state: WorldState, intention: dict[str, Any]) -> tuple[bool, str]:
        return subsystems_for(self).state_vitals._agency_intention_progress(state, intention)

    async def _note_intention_state(self, state: WorldState, intention: Mapping[str, Any], *, previous: str, to: str, reason: str='', now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals._note_intention_state(state, intention, previous=previous, to=to, reason=reason, now=now)

    async def _sweep_intention(self, state: WorldState, now: float) -> list[dict[str, Any]]:
        return await subsystems_for(self).state_vitals._sweep_intention(state, now)

    def _mark_own_topic_intention(self, state: WorldState, *, now: float) -> bool:
        return subsystems_for(self).state_vitals._mark_own_topic_intention(state, now=now)

    def agency_section(self, state: WorldState, *, now: float | None=None) -> dict[str, Any]:
        return subsystems_for(self).state_vitals.agency_section(state, now=now)

    def _startled_active(self, state: WorldState) -> bool:
        return subsystems_for(self).state_vitals._startled_active(state)

    def _note_sleep_noise(self, state: WorldState, ctx: MessageContext) -> None:
        return subsystems_for(self).state_vitals._note_sleep_noise(state, ctx)

    def _named_at_her(self, state: WorldState, text: str) -> bool:
        return subsystems_for(self).state_vitals._named_at_her(state, text)

    def _startled_threshold(self, state: WorldState) -> int:
        return subsystems_for(self).state_vitals._startled_threshold(state)

    async def _maybe_startle_wake(self, state: WorldState, ctx: MessageContext) -> bool:
        return await subsystems_for(self).state_vitals._maybe_startle_wake(state, ctx)

    async def _startle(self, state: WorldState, ctx: MessageContext, *, reason: str) -> None:
        return await subsystems_for(self).state_vitals._startle(state, ctx, reason=reason)

    def _set_grumpy(self, state: WorldState, *, minutes: int, valence: float, affect: float, note: str) -> None:
        return subsystems_for(self).state_vitals._set_grumpy(state, minutes=minutes, valence=valence, affect=affect, note=note)

    def sleep_notes(self, state: WorldState) -> list[str]:
        return subsystems_for(self).state_vitals.sleep_notes(state)

    def _should_drowse(self, state: WorldState, definition: ActionDef, *, skip_drowsy: bool=False) -> bool:
        return subsystems_for(self).state_vitals._should_drowse(state, definition, skip_drowsy=skip_drowsy)

    async def _enter_drowsy(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, definition: ActionDef, action: PlannedAction, depth: int) -> None:
        return await subsystems_for(self).state_vitals._enter_drowsy(state, node, outcome, definition, action, depth)

    async def _drowsy_tick(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome) -> None:
        return await subsystems_for(self).state_vitals._drowsy_tick(state, node, outcome)

    async def _go_to_sleep(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, *, reason: str) -> None:
        return await subsystems_for(self).state_vitals._go_to_sleep(state, node, outcome, reason=reason)

    async def _maybe_say_goodnight(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome) -> bool:
        return await subsystems_for(self).state_vitals._maybe_say_goodnight(state, node, outcome)

    async def _maybe_say_goodmorning(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome) -> bool:
        return await subsystems_for(self).state_vitals._maybe_say_goodmorning(state, node, outcome)

    def _apply_wake_quality(self, state: WorldState, *, slept_minutes: float, startled: int=0) -> None:
        return subsystems_for(self).state_vitals._apply_wake_quality(state, slept_minutes=slept_minutes, startled=startled)

    def sleep_delay_minutes(self, state: WorldState) -> int:
        return subsystems_for(self).state_vitals.sleep_delay_minutes(state)

    def delay_sleep(self, state: WorldState, *, minutes: int | float | None=None, reason: str='', by: str='') -> int:
        return subsystems_for(self).state_vitals.delay_sleep(state, minutes=minutes, reason=reason, by=by)

    def relieve_sleep_pressure(self, state: WorldState, amount: int | float | None=None, *, reason: str='') -> float:
        return subsystems_for(self).state_vitals.relieve_sleep_pressure(state, amount, reason=reason)

    def _sleep_delay_hit(self, ctx: MessageContext, state: WorldState) -> str:
        return subsystems_for(self).state_vitals._sleep_delay_hit(ctx, state)

    async def _wake_up_state(self, state: WorldState, ctx: MessageContext) -> None:
        return await subsystems_for(self).state_vitals._wake_up_state(state, ctx)

    async def should_block_sleep(self, ctx: MessageContext) -> bool:
        return await subsystems_for(self).state_vitals.should_block_sleep(ctx)

    async def sleep_gate(self, ctx: MessageContext) -> SleepReply | None:
        return await subsystems_for(self).state_vitals.sleep_gate(ctx)

    async def handle_incoming(self, ctx: MessageContext) -> str | None:
        return await subsystems_for(self).state_vitals.handle_incoming(ctx)

    def note_dialogue(self, state: WorldState, *, user_id: str='', name: str='', text: str='', is_self: bool=False, persona_id: str='') -> None:
        return subsystems_for(self).state_vitals.note_dialogue(state, user_id=user_id, name=name, text=text, is_self=is_self, persona_id=persona_id)

    def note_memory_hint(self, state: WorldState, hint: str) -> None:
        return subsystems_for(self).state_vitals.note_memory_hint(state, hint)

    def _memory_flush_reason(self, state: WorldState) -> str:
        return subsystems_for(self).state_vitals._memory_flush_reason(state)

    @staticmethod
    def _fallback_memory_text(entries: list[dict[str, Any]]) -> str:
        return StateVitalsSubsystem._fallback_memory_text(entries)

    async def flush_pending_memory(self, session_id: str) -> TickOutcome | None:
        return await subsystems_for(self).state_vitals.flush_pending_memory(session_id)

    @staticmethod
    def _clean_memory_summary(reply: str | None) -> str:
        return StateVitalsSubsystem._clean_memory_summary(reply)

    def _passes_safety(self, text: str) -> bool:
        return subsystems_for(self).state_vitals._passes_safety(text)

    @staticmethod
    def command_words(text: str) -> list[str]:
        return StateVitalsSubsystem.command_words(text)

    @classmethod
    def is_plugin_command(cls, text: str) -> bool:
        return StateVitalsSubsystem.is_plugin_command.__func__(cls, text)

    @classmethod
    def is_event_command(cls, text: str) -> bool:
        return StateVitalsSubsystem.is_event_command.__func__(cls, text)

    def bot_names(self, state: WorldState) -> list[str]:
        return subsystems_for(self).state_vitals.bot_names(state)

    def remember_hint(self, text: str, *, ctx: MessageContext | None=None) -> str:
        return subsystems_for(self).state_vitals.remember_hint(text, ctx=ctx)

    def reply_addressing(self, state: WorldState, ctx: MessageContext) -> str:
        return subsystems_for(self).state_vitals.reply_addressing(state, ctx)

    def speech_density_hint(self, state: WorldState, *, direct: bool=False) -> str:
        return subsystems_for(self).state_vitals.speech_density_hint(state, direct=direct)

    def chat_is_group(self, session_id: str) -> bool:
        return subsystems_for(self).state_vitals.chat_is_group(session_id)

    def _group_is_lively(self, state: WorldState, *, now: float | None=None) -> bool:
        return subsystems_for(self).state_vitals._group_is_lively(state, now=now)

    def _she_was_hurting(self, state: WorldState, *, user_id: str='') -> bool:
        return subsystems_for(self).state_vitals._she_was_hurting(state, user_id=user_id)

    @staticmethod
    def _router_row_fields(row: dict | None) -> dict[str, Any]:
        return StateVitalsSubsystem._router_row_fields(row)

    @staticmethod
    def _router_row_for(ctx: MessageContext) -> dict[str, Any] | None:
        return StateVitalsSubsystem._router_row_for(ctx)

    @staticmethod
    def _router_line_matches(row: dict, item: dict) -> bool:
        return StateVitalsSubsystem._router_line_matches(row, item)

    def _stamp_router_view(self, state: WorldState, ctx: MessageContext, recorded: dict | None=None) -> int:
        return subsystems_for(self).state_vitals._stamp_router_view(state, ctx, recorded)

    def _mark_reply_addressing(self, state: WorldState, ctx: MessageContext, addressing: str) -> str:
        return subsystems_for(self).state_vitals._mark_reply_addressing(state, ctx, addressing)

    def _comfort_pulse(self, state: WorldState, tone: str, *, user_id: str='') -> str:
        return subsystems_for(self).state_vitals._comfort_pulse(state, tone, user_id=user_id)

    def _intimacy_traits(self) -> dict[str, Any]:
        return subsystems_for(self).state_vitals._intimacy_traits()

    @staticmethod
    def _action_fingerprint(definition: ActionDef) -> str:
        return StateVitalsSubsystem._action_fingerprint(definition)

    def intimacy_of(self, definition: ActionDef | None) -> float | None:
        return subsystems_for(self).state_vitals.intimacy_of(definition)

    async def _ensure_intimacy_traits(self) -> None:
        return await subsystems_for(self).state_vitals._ensure_intimacy_traits()

    async def _classify_intimacy(self, state: WorldState, definition: ActionDef) -> float:
        return await subsystems_for(self).state_vitals._classify_intimacy(state, definition)

    async def _maybe_soothe_from_action(self, state: WorldState, definition: ActionDef | None, *, outcome: TickOutcome | None=None) -> bool:
        return await subsystems_for(self).state_vitals._maybe_soothe_from_action(state, definition, outcome=outcome)

    async def _apply_tone_pulse(self, state: WorldState, tone: str, *, user_id: str='', outcome: TickOutcome | None=None, intimate: bool=False) -> str:
        return await subsystems_for(self).state_vitals._apply_tone_pulse(state, tone, user_id=user_id, outcome=outcome, intimate=intimate)

    def _desire_tease_scale(self, state: WorldState, user_id: str) -> float:
        return subsystems_for(self).state_vitals._desire_tease_scale(state, user_id)

    def _tone_magnitude(self, state: WorldState, event: str, user_id: str) -> float:
        return subsystems_for(self).state_vitals._tone_magnitude(state, event, user_id)

    def _negative_streak_scale(self, state: WorldState) -> float:
        return subsystems_for(self).state_vitals._negative_streak_scale(state)

    def _cap_negative_valence(self, state: WorldState, before: float, *, now: float | None=None) -> None:
        return subsystems_for(self).state_vitals._cap_negative_valence(state, before, now=now)

    def note_open_topic(self, state: WorldState, ctx: Any, text: str) -> None:
        return subsystems_for(self).state_vitals.note_open_topic(state, ctx, text)

    def mark_open_topics_asked(self, state: WorldState, ctx: Any) -> None:
        return subsystems_for(self).state_vitals.mark_open_topics_asked(state, ctx)

    def _apply_valence_delta(self, state: WorldState, raw: float, *, intimate: bool=False) -> None:
        return subsystems_for(self).state_vitals._apply_valence_delta(state, raw, intimate=intimate)

    def _intimate_turn(self, state: WorldState, parsed, actions) -> bool:
        return subsystems_for(self).state_vitals._intimate_turn(state, parsed, actions)

    def _company_relief(self, state: WorldState, ctx, parsed) -> float:
        return subsystems_for(self).state_vitals._company_relief(state, ctx, parsed)

    def _closeness(self, state: WorldState, user_id: str) -> float:
        return subsystems_for(self).state_vitals._closeness(state, user_id)

    async def _record_history(self, state: WorldState, node: NodeDef | None) -> None:
        return await subsystems_for(self).state_vitals._record_history(state, node)

    async def state_history(self, session_id: str, *, hours: int=24) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals.state_history(session_id, hours=hours)

    def topics_enabled(self) -> bool:
        return subsystems_for(self).topic_pipeline.topics_enabled()

    def topic_scope(self, session_id: str) -> str:
        return subsystems_for(self).topic_pipeline.topic_scope(session_id)

    def _claim_ttl(self) -> float:
        return subsystems_for(self).topic_pipeline._claim_ttl()

    def _proactive_limit(self) -> int:
        return subsystems_for(self).topic_pipeline._proactive_limit()

    def _recall_limit(self) -> int:
        return subsystems_for(self).topic_pipeline._recall_limit()

    def _proactive_min_importance(self) -> float:
        return subsystems_for(self).topic_pipeline._proactive_min_importance()

    async def topic_pool(self) -> TopicPool | None:
        return await subsystems_for(self).topic_pipeline.topic_pool()

    async def _require_topic_pool(self) -> TopicPool:
        return await subsystems_for(self).topic_pipeline._require_topic_pool()

    async def followup_coordinator(self) -> FollowupCoordinator | None:
        return await subsystems_for(self).topic_pipeline.followup_coordinator()

    async def _save_topic(self, topic: Topic) -> bool:
        return await subsystems_for(self).topic_pipeline._save_topic(topic)

    async def _save_claim(self, claim: ShareClaim) -> bool:
        return await subsystems_for(self).topic_pipeline._save_claim(claim)

    async def shares_of_source(self, source_id: str, *, revision: int | None=None) -> list[dict[str, Any]]:
        return await subsystems_for(self).topic_pipeline.shares_of_source(source_id, revision=revision)

    async def sweep_topic_expiry(self) -> dict[str, int]:
        return await subsystems_for(self).topic_pipeline.sweep_topic_expiry()

    async def retract_source(self, event_id: str, *, now: float | None=None) -> list[str]:
        return await subsystems_for(self).topic_pipeline.retract_source(event_id, now=now)

    def _topic_daily_share_limit(self) -> int:
        return subsystems_for(self).topic_pipeline._topic_daily_share_limit()

    def _talk_min_importance(self) -> float:
        return subsystems_for(self).topic_pipeline._talk_min_importance()

    def _topic_day_start(self, now: float=0.0) -> float:
        return subsystems_for(self).topic_pipeline._topic_day_start(now)

    async def shared_today(self, *, now: float=0.0) -> int:
        return await subsystems_for(self).topic_pipeline.shared_today(now=now)

    def topic_source_label(self, topic: Any, *, speaker: str='') -> str:
        return subsystems_for(self).topic_pipeline.topic_source_label(topic, speaker=speaker)

    async def _talk_recent(self, session_id: str, ids: Iterable[str], body: str) -> bool:
        return await subsystems_for(self).topic_pipeline._talk_recent(session_id, ids, body)

    async def record_chat_share(self, state: WorldState, text: str, *, source_event_ids: Iterable[str]=(), facts: Iterable[str]=(), session_id: str='', heard_in: str='', speaker: str='', importance: float=0.5, details: Mapping[str, Any] | None=None) -> Any:
        return await subsystems_for(self).topic_pipeline.record_chat_share(state, text, source_event_ids=source_event_ids, facts=facts, session_id=session_id, heard_in=heard_in, speaker=speaker, importance=importance, details=details)

    def reference_hint_note(self, candidates: Iterable[Any], request_text: str='') -> str:
        return subsystems_for(self).topic_pipeline.reference_hint_note(candidates, request_text)

    async def register_source_topic(self, state: WorldState, *, summary: str, source_kind: str=SOURCE_KIND_ACTIVITY, facts: Iterable[str]=(), episode_id: str='', source_event_ids: Iterable[str]=(), details: Mapping[str, Any] | None=None, importance: float=0.0, new_information: bool=True, topic_id: str='', sensitivity: Any='', persons: Iterable[str]=(), person_ids: Iterable[str]=(), lock: bool=False, origin_session_id: str='') -> Topic | None:
        return await subsystems_for(self).topic_pipeline.register_source_topic(state, summary=summary, source_kind=source_kind, facts=facts, episode_id=episode_id, source_event_ids=source_event_ids, details=details, importance=importance, new_information=new_information, topic_id=topic_id, sensitivity=sensitivity, persons=persons, person_ids=person_ids, lock=lock, origin_session_id=origin_session_id)

    def _topic_expires_at(self, sensitivity: Any) -> float | None:
        return subsystems_for(self).topic_pipeline._topic_expires_at(sensitivity)

    def _topic_ttl(self, sensitivity: Any) -> float:
        return subsystems_for(self).topic_pipeline._topic_ttl(sensitivity)

    @staticmethod
    def _positive_seconds(value: Any, fallback: float) -> float:
        return TopicSubsystem._positive_seconds(value, fallback)

    async def _write_source_visibility(self, event_ids: Iterable[str], visibility: Mapping[str, Any]) -> None:
        return await subsystems_for(self).topic_pipeline._write_source_visibility(event_ids, visibility)

    async def share_candidates(self, state: WorldState, *, session_id: str='', limit: int | None=None, usage: str='introduce', request_evidence: Any=None, request_text: str='', request_event_id: str='', **budget) -> tuple[Candidate, ...]:
        return await subsystems_for(self).topic_pipeline.share_candidates(state, session_id=session_id, limit=limit, usage=usage, request_evidence=request_evidence, request_text=request_text, request_event_id=request_event_id, **budget)

    @staticmethod
    def topic_query_terms(text: str) -> tuple[str, ...]:
        return TopicSubsystem.topic_query_terms(text)

    @staticmethod
    def _topic_recall_trace(request_text: str, coverage: dict[str, Any], examined: dict[str, Any], allowed: dict[str, Any], semantic_scores: dict[str, Any], candidates: tuple[Any, ...], limit: int=8) -> dict[str, Any]:
        return TopicSubsystem._topic_recall_trace(request_text, coverage, examined, allowed, semantic_scores, candidates, limit)

    async def query_topic_candidates(self, state: WorldState, *, session_id: str='', limit: int | None=None, usage: str='introduce', request_evidence: Any=None, request_text: str='', request_event_id: str='', max_rows: int=1000, max_seconds: float=0.25, max_sources: int=8000, reference_gate: bool=False, min_importance: float | None=None) -> dict[str, Any]:
        return await subsystems_for(self).topic_pipeline.query_topic_candidates(state, session_id=session_id, limit=limit, usage=usage, request_evidence=request_evidence, request_text=request_text, request_event_id=request_event_id, max_rows=max_rows, max_seconds=max_seconds, max_sources=max_sources, reference_gate=reference_gate, min_importance=min_importance)

    async def _note_topic_recall(self, session_id: str, usage: str, phase_id: str, query: Any) -> None:
        return await subsystems_for(self).topic_pipeline._note_topic_recall(session_id, usage, phase_id, query)

    async def _enqueue_topic_index(self, topic: Topic, *, scope: str, facts: Any=()) -> int:
        return await subsystems_for(self).topic_pipeline._enqueue_topic_index(topic, scope=scope, facts=facts)

    @staticmethod
    def _topic_index_facts(topic: Topic) -> list[str]:
        return TopicSubsystem._topic_index_facts(topic)

    @classmethod
    def _topic_index_parts(cls, topic: Topic) -> tuple[str, tuple[str, ...]]:
        return TopicSubsystem._topic_index_parts.__func__(cls, topic)

    @classmethod
    def _topic_index_rows(cls, topic: Topic) -> list[dict[str, Any]]:
        return TopicSubsystem._topic_index_rows.__func__(cls, topic)

    async def _refresh_topic_index(self, topic: Topic) -> int:
        return await subsystems_for(self).topic_pipeline._refresh_topic_index(topic)

    async def _drive_topic_index(self) -> dict[str, Any] | None:
        return await subsystems_for(self).topic_pipeline._drive_topic_index()

    def _config_index_queue_or_none(self) -> ConfigIndexQueue | None:
        return subsystems_for(self).topic_pipeline._config_index_queue_or_none()

    def _config_index_handler(self) -> ConfigIndexHandler:
        return subsystems_for(self).topic_pipeline._config_index_handler()

    def config_index_target(self, target_id: Any) -> Any:
        return subsystems_for(self).topic_pipeline.config_index_target(target_id)

    def _config_index_payload(self, target_id: str) -> dict[str, Any] | None:
        return subsystems_for(self).topic_pipeline._config_index_payload(target_id)

    def _config_index_input(self, target_id: str) -> dict[str, Any] | None:
        return subsystems_for(self).topic_pipeline._config_index_input(target_id)

    def _config_index_fingerprint(self, target_id: str) -> str:
        return subsystems_for(self).topic_pipeline._config_index_fingerprint(target_id)

    def _config_index_locked_fields(self, target_id: str) -> tuple[str, ...]:
        return subsystems_for(self).topic_pipeline._config_index_locked_fields(target_id)

    async def _generate_action_discovery(self, payload: dict[str, Any], *, kind: str, target_id: str, model_slot: str) -> dict[str, Any] | None:
        return await subsystems_for(self).topic_pipeline._generate_action_discovery(payload, kind=kind, target_id=target_id, model_slot=model_slot)

    @staticmethod
    def _action_discovery_prompt(payload: dict[str, Any]) -> tuple[str, str]:
        return TopicSubsystem._action_discovery_prompt(payload)

    @staticmethod
    def _parse_action_discovery(text: Any) -> dict[str, Any] | None:
        return TopicSubsystem._parse_action_discovery(text)

    async def _apply_config_index_result(self, row: Any) -> bool:
        return await subsystems_for(self).topic_pipeline._apply_config_index_result(row)

    def _discovery_view_hash(self, action_id: Any) -> str:
        return subsystems_for(self).topic_pipeline._discovery_view_hash(action_id)

    async def _drive_config_index(self) -> dict[str, Any] | None:
        return await subsystems_for(self).topic_pipeline._drive_config_index()

    def config_index_debug(self) -> dict[str, Any]:
        return subsystems_for(self).topic_pipeline.config_index_debug()

    def actions_needing_tidy(self) -> list[dict[str, Any]]:
        return subsystems_for(self).topic_pipeline.actions_needing_tidy()

    async def _any_session_sleeping(self) -> bool:
        return await subsystems_for(self).topic_pipeline._any_session_sleeping()

    async def auto_tidy_actions(self, *, now: float=0.0, force: bool=False) -> dict[str, Any]:
        return await subsystems_for(self).topic_pipeline.auto_tidy_actions(now=now, force=force)

    def auto_tidy_section(self) -> dict[str, Any]:
        return subsystems_for(self).topic_pipeline.auto_tidy_section()

    def _retrieval_config(self) -> Any:
        return subsystems_for(self).topic_pipeline._retrieval_config()

    @staticmethod
    def _retrieval_knob(source: Any, name: str, default: Any) -> Any:
        return TopicSubsystem._retrieval_knob(source, name, default)

    @classmethod
    def _retrieval_int(cls, source: Any, name: str, default: int, *, low: int=0, high: int=1000) -> int:
        return TopicSubsystem._retrieval_int.__func__(cls, source, name, default, low=low, high=high)

    @classmethod
    def _retrieval_seconds(cls, source: Any, name: str, default: float, *, low: float=_SEMANTIC_QUERY_MIN_BUDGET_SECONDS, high: float=60.0) -> float:
        return TopicSubsystem._retrieval_seconds.__func__(cls, source, name, default, low=low, high=high)

    def _prefetch_settings(self) -> tuple[bool, float, float]:
        return subsystems_for(self).topic_pipeline._prefetch_settings()

    @staticmethod
    def _semantic_query_turns(items: Any, target: str) -> list[dict[str, str]]:
        return TopicSubsystem._semantic_query_turns(items, target)

    @staticmethod
    def _semantic_query_text(request_text: str, turns: Any) -> str:
        return TopicSubsystem._semantic_query_text(request_text, turns)

    @staticmethod
    def _semantic_cache_key(text: str, *, provider_id: str, fingerprint: str) -> str:
        return TopicSubsystem._semantic_cache_key(text, provider_id=provider_id, fingerprint=fingerprint)

    def _memory_semantic_ready(self) -> bool:
        return subsystems_for(self).topic_pipeline._memory_semantic_ready()

    def _memory_semantic_pool(self, limit: int) -> int:
        return subsystems_for(self).topic_pipeline._memory_semantic_pool(limit)

    def _memory_vector_scope(self) -> tuple[str, str, str]:
        return subsystems_for(self).topic_pipeline._memory_vector_scope()

    def _memory_vector_text(self, item: Any) -> str:
        return subsystems_for(self).topic_pipeline._memory_vector_text(item)

    @staticmethod
    def _memory_text_hash(text: str) -> str:
        return TopicSubsystem._memory_text_hash(text)

    async def _memory_db_call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        return await subsystems_for(self).topic_pipeline._memory_db_call(name, *args, **kwargs)

    async def _memory_vectors_cached(self, memory_ids: list[int], provider: str, fingerprint: str) -> dict[int, tuple[str, list[float]]]:
        return await subsystems_for(self).topic_pipeline._memory_vectors_cached(memory_ids, provider, fingerprint)

    async def _memory_vectors_store(self, items: list[tuple[Any, list[float]]], provider: str, fingerprint: str) -> bool:
        return await subsystems_for(self).topic_pipeline._memory_vectors_store(items, provider, fingerprint)

    async def _semantic_memory_rerank(self, memories: list[Any], *, query: str, limit: int) -> list[Any]:
        return await subsystems_for(self).topic_pipeline._semantic_memory_rerank(memories, query=query, limit=limit)

    async def drain_memory_index_for_tests(self, limit: int=64) -> int:
        queue = getattr(self, 'memory_index_queue', None)
        return await queue.drain(limit=limit) if queue is not None else 0

    async def recall_memories_for_reply(self, *, session_id: str, persona_id: str='', node_id: str='', focus_user: str='', query: str='', limit: int=5, exclude_action_scenes: bool=True, include_superseded: bool=False, now: float | None=None, source: str='') -> tuple[list[Any], str]:
        return await subsystems_for(self).topic_pipeline.recall_memories_for_reply(session_id=session_id, persona_id=persona_id, node_id=node_id, focus_user=focus_user, query=query, limit=limit, exclude_action_scenes=exclude_action_scenes, include_superseded=include_superseded, now=now, source=source)

    def memory_recall_traces(self, *, session_ids: list[str] | tuple[str, ...] | None=None, limit: int=30) -> list[dict[str, Any]]:
        return subsystems_for(self).topic_pipeline.memory_recall_traces(session_ids=session_ids, limit=limit)

    def clear_memory_recall_traces(self, *, session_ids: list[str] | tuple[str, ...] | None=None) -> int:
        return subsystems_for(self).topic_pipeline.clear_memory_recall_traces(session_ids=session_ids)

    def memory_warm_state(self) -> dict[str, Any]:
        return subsystems_for(self).topic_pipeline.memory_warm_state()

    def start_memory_warm(self, *, limit: int=0) -> dict[str, Any]:
        return subsystems_for(self).topic_pipeline.start_memory_warm(limit=limit)

    async def _warm_memory_vectors(self, *, limit: int, state: dict[str, Any]) -> None:
        return await subsystems_for(self).topic_pipeline._warm_memory_vectors(limit=limit, state=state)

    def _schedule_topic_prefetch(self) -> None:
        return subsystems_for(self).topic_pipeline._schedule_topic_prefetch()

    async def _prefetch_topic_query(self, session_id: str) -> None:
        return await subsystems_for(self).topic_pipeline._prefetch_topic_query(session_id)

    async def _semantic_recall_stage(self, *, state: WorldState, scope: str, target: str, query_now: float, request_text: str, coverage: dict[str, Any], started: float, known_ids: set[str], source_budget: int) -> dict[str, Any] | None:
        return await subsystems_for(self).topic_pipeline._semantic_recall_stage(state=state, scope=scope, target=target, query_now=query_now, request_text=request_text, coverage=coverage, started=started, known_ids=known_ids, source_budget=source_budget)

    async def _visibility_for_candidates(self, scope: str, *, missing: set[str]) -> dict[str, dict[str, Any]]:
        return await subsystems_for(self).topic_pipeline._visibility_for_candidates(scope, missing=missing)

    def _session_speaker_id(self, state: WorldState, session_id: str) -> str:
        return subsystems_for(self).topic_pipeline._session_speaker_id(state, session_id)

    async def topic_hint(self, state: WorldState, session_id: str='', *, source_id: str='', revision: int=0) -> str:
        return await subsystems_for(self).topic_pipeline.topic_hint(state, session_id, source_id=source_id, revision=revision)

    def action_episode_id(self, state: WorldState, outcome: TickOutcome, action: Mapping[str, Any] | None, definition: Any=None) -> str:
        return subsystems_for(self).topic_pipeline.action_episode_id(state, outcome, action, definition)

    async def claim_action_followup(self, state: WorldState, outcome: TickOutcome, *, action: Mapping[str, Any] | None, definition: Any=None) -> tuple[ShareClaim | None, str, int, str]:
        return await subsystems_for(self).topic_pipeline.claim_action_followup(state, outcome, action=action, definition=definition)

    async def finish_followup_claim(self, claim: ShareClaim | None, *, done: bool=True) -> None:
        return await subsystems_for(self).topic_pipeline.finish_followup_claim(claim, done=done)

    def topic_row(self, topic: Topic) -> dict[str, Any]:
        return subsystems_for(self).topic_pipeline.topic_row(topic)

    def share_row(self, row: Mapping[str, Any] | None) -> dict[str, Any]:
        return subsystems_for(self).topic_pipeline.share_row(row)

    async def topics_page(self, *, session_id: str, status: str='', source: str='', cursor: str='', limit: int=20) -> dict[str, Any]:
        return await subsystems_for(self).topic_pipeline.topics_page(session_id=session_id, status=status, source=source, cursor=cursor, limit=limit)

    async def topic_detail(self, *, session_id: str, topic_id: str) -> dict[str, Any]:
        return await subsystems_for(self).topic_pipeline.topic_detail(session_id=session_id, topic_id=topic_id)

    async def topic_shares(self, *, session_id: str, topic_id: str) -> list[dict[str, Any]]:
        return await subsystems_for(self).topic_pipeline.topic_shares(session_id=session_id, topic_id=topic_id)

    async def create_manual_topic(self, *, session_id: str, summary: str, details: Mapping[str, Any] | None=None, importance: float=0.0, pinned: bool=False) -> Topic:
        return await subsystems_for(self).topic_pipeline.create_manual_topic(session_id=session_id, summary=summary, details=details, importance=importance, pinned=pinned)

    async def update_topic(self, *, session_id: str, topic_id: str, version: int, summary: Any=None, details: Mapping[str, Any] | None=None, status: Any=None, pinned: Any=None, importance: Any=None) -> Topic:
        return await subsystems_for(self).topic_pipeline.update_topic(session_id=session_id, topic_id=topic_id, version=version, summary=summary, details=details, status=status, pinned=pinned, importance=importance)

    async def delete_topic(self, *, session_id: str, topic_id: str, version: int) -> Topic:
        return await subsystems_for(self).topic_pipeline.delete_topic(session_id=session_id, topic_id=topic_id, version=version)

    async def experience_detail(self, *, session_id: str, source_id: str) -> dict[str, Any]:
        return await subsystems_for(self).topic_pipeline.experience_detail(session_id=session_id, source_id=source_id)

    def _variation_relationship(self, state: WorldState, ctx: MessageContext, *, familiar_level: int | None=None) -> str:
        return subsystems_for(self).topic_pipeline._variation_relationship(state, ctx, familiar_level=familiar_level)

    def _recent_known_text(self, state: WorldState, limit: int=20) -> list[str]:
        return subsystems_for(self).topic_pipeline._recent_known_text(state, limit)

    def _variation_brief(self, state: WorldState, ctx: MessageContext, *, batch: list[dict[str, Any]], relationship: str='', magnitude: str='light') -> ResponseBrief:
        return subsystems_for(self).topic_pipeline._variation_brief(state, ctx, batch=batch, relationship=relationship, magnitude=magnitude)

    def _variation_key(self, state: WorldState) -> str:
        return subsystems_for(self).topic_pipeline._variation_key(state)

    def _variation_last_turn(self, state: WorldState) -> int | None:
        return subsystems_for(self).topic_pipeline._variation_last_turn(state)

    def _mark_variation(self, state: WorldState, turn: int) -> None:
        return subsystems_for(self).topic_pipeline._mark_variation(state, turn)

    def _variation_scene_busy(self, state: WorldState) -> bool:
        return subsystems_for(self).topic_pipeline._variation_scene_busy(state)

    def _variation_mood(self, state: WorldState) -> str:
        return subsystems_for(self).topic_pipeline._variation_mood(state)

    def _variation_turn_failed(self, state: WorldState) -> bool:
        return subsystems_for(self).topic_pipeline._variation_turn_failed(state)

    def _variation_turn_actions(self, state: WorldState) -> tuple[list[str], list[str]]:
        return subsystems_for(self).topic_pipeline._variation_turn_actions(state)

    def _variation_evidence(self, state: WorldState, ctx: MessageContext, *, batch: list[dict[str, Any]], prompt: str='') -> list[str]:
        return subsystems_for(self).topic_pipeline._variation_evidence(state, ctx, batch=batch, prompt=prompt)

    def _plan_variation(self, state: WorldState, ctx: MessageContext, *, batch: list[dict[str, Any]]) -> tuple[TeaseGate | None, ResponseBrief | None]:
        return subsystems_for(self).topic_pipeline._plan_variation(state, ctx, batch=batch)

    def _topic_steer_section(self) -> Any:
        return subsystems_for(self).topic_pipeline._topic_steer_section()

    def _topic_steer_enabled(self) -> bool:
        return subsystems_for(self).topic_pipeline._topic_steer_enabled()

    def _topic_follow_ticks(self) -> int:
        return subsystems_for(self).topic_pipeline._topic_follow_ticks()

    def _topic_drop_ticks(self) -> int:
        return subsystems_for(self).topic_pipeline._topic_drop_ticks()

    def _topic_kind_hint(self, ctx: MessageContext) -> str:
        return subsystems_for(self).topic_pipeline._topic_kind_hint(ctx)

    def _topic_turn_serious(self, state: WorldState, ctx: MessageContext) -> bool:
        return subsystems_for(self).topic_pipeline._topic_turn_serious(state, ctx)

    def _plan_topic_steer(self, state: WorldState, ctx: MessageContext, *, kind: str='') -> topic_steer.SteerPermission:
        return subsystems_for(self).topic_pipeline._plan_topic_steer(state, ctx, kind=kind)

    async def _record_topic_steer(self, state: WorldState, phase: str, row: Any, *, tick: int, outcome: Any=None, reason: str='') -> None:
        return await subsystems_for(self).topic_pipeline._record_topic_steer(state, phase, row, tick=tick, outcome=outcome, reason=reason)

    async def _apply_topic_steer(self, state: WorldState, ctx: MessageContext, parsed: Any, *, outcome: Any=None) -> None:
        return await subsystems_for(self).topic_pipeline._apply_topic_steer(state, ctx, parsed, outcome=outcome)

    async def _sweep_topic_steer(self, state: WorldState) -> None:
        return await subsystems_for(self).topic_pipeline._sweep_topic_steer(state)

    def style_for(self, state: WorldState, session_id: str, *, direct: bool=False) -> tuple[StyleCell | None, int, str]:
        return subsystems_for(self).topic_pipeline.style_for(state, session_id, direct=direct)

    def merge_scope(self, session_id: str) -> str:
        return subsystems_for(self).reply_pipeline.merge_scope(session_id)

    def register_incoming(self, session_id: str, text: str, *, identity: dict[str, Any] | None=None) -> dict[str, Any]:
        return subsystems_for(self).reply_pipeline.register_incoming(session_id, text, identity=identity)

    async def remember_source_event(self, record: dict[str, Any] | None, *, event_kind: str='message') -> bool:
        return await subsystems_for(self).reply_pipeline.remember_source_event(record, event_kind=event_kind)

    def refresh_incoming(self, record: dict[str, Any] | None, text: str, *, identity: dict[str, Any] | None=None) -> dict[str, Any] | None:
        return subsystems_for(self).reply_pipeline.refresh_incoming(record, text, identity=identity)

    @staticmethod
    def event_key_of(record: dict[str, Any] | None) -> str:
        return ReplySubsystem.event_key_of(record)

    @staticmethod
    def was_absorbed(record: dict[str, Any] | None) -> bool:
        return ReplySubsystem.was_absorbed(record)

    def _take_merge_texts(self, session_id: str, started_at: float, *, exclude_keys: set[str] | None=None, exclude_text: str='', window: float | None=None, limit: int=MERGE_MAX_TEXTS) -> list[dict[str, Any]]:
        return subsystems_for(self).reply_pipeline._take_merge_texts(session_id, started_at, exclude_keys=exclude_keys, exclude_text=exclude_text, window=window, limit=limit)

    @staticmethod
    def _incoming_text_key(text: str) -> str:
        return ReplySubsystem._incoming_text_key(text)

    def note_incoming_answered(self, record: dict[str, Any] | None) -> None:
        return subsystems_for(self).reply_pipeline.note_incoming_answered(record)

    def _duplicate_answered_before(self, origin: str, user_id: str, text: str, *, now: float) -> bool:
        return subsystems_for(self).reply_pipeline._duplicate_answered_before(origin, user_id, text, now=now)

    async def absorb_incoming(self, record: dict[str, Any] | None, *, reason: str, session_id: str='', replied: bool=False) -> bool:
        return await subsystems_for(self).reply_pipeline.absorb_incoming(record, reason=reason, session_id=session_id, replied=replied)

    def _queue_absorb_log(self, record: dict[str, Any], *, reason: str) -> None:
        return subsystems_for(self).reply_pipeline._queue_absorb_log(record, reason=reason)

    @staticmethod
    def _absorb_log_target(record: Any) -> str:
        return ReplySubsystem._absorb_log_target(record)

    def _take_absorb_logs(self, session_id: str) -> list[dict[str, Any]]:
        return subsystems_for(self).reply_pipeline._take_absorb_logs(session_id)

    async def _write_absorb_logs(self, state: WorldState, logs: list[dict[str, Any]]) -> None:
        return await subsystems_for(self).reply_pipeline._write_absorb_logs(state, logs)

    async def flush_absorbed_incoming(self, session_id: str) -> int:
        return await subsystems_for(self).reply_pipeline.flush_absorbed_incoming(session_id)

    async def _log_absorbed(self, record: dict[str, Any], *, reason: str, session_id: str='') -> None:
        return await subsystems_for(self).reply_pipeline._log_absorbed(record, reason=reason, session_id=session_id)

    def pending_reply_count(self, session_id: str) -> int:
        return subsystems_for(self).reply_pipeline.pending_reply_count(session_id)

    def pending_reply_texts(self, session_id: str) -> list[dict[str, str]]:
        return subsystems_for(self).reply_pipeline.pending_reply_texts(session_id)

    def _latest_incoming_at(self, session_id: str) -> float:
        return subsystems_for(self).reply_pipeline._latest_incoming_at(session_id)

    def _abort_records(self, session_id: str, records: list[dict[str, Any]]) -> None:
        return subsystems_for(self).reply_pipeline._abort_records(session_id, records)

    def _adopt_interrupted_records(self, session_id: str) -> list[dict[str, Any]]:
        return subsystems_for(self).reply_pipeline._adopt_interrupted_records(session_id)

    async def _answered_event_keys(self, session_id: str, keys: list[str]) -> set[str]:
        return await subsystems_for(self).reply_pipeline._answered_event_keys(session_id, keys)

    def _release_records(self, session_id: str, records: list[dict[str, Any]]) -> None:
        return subsystems_for(self).reply_pipeline._release_records(session_id, records)

    @staticmethod
    def _record_text(record: dict[str, Any] | None) -> str:
        return ReplySubsystem._record_text(record)

    def _sort_reply_batch(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return subsystems_for(self).reply_pipeline._sort_reply_batch(records)

    def _start_reply_batch(self, ctx: MessageContext) -> list[dict[str, Any]]:
        return subsystems_for(self).reply_pipeline._start_reply_batch(ctx)

    def reply_batch_entries(self, batch: list[dict[str, Any]], *, chat_rows: list[dict[str, Any]] | None=None) -> list[dict[str, Any]]:
        return subsystems_for(self).reply_pipeline.reply_batch_entries(batch, chat_rows=chat_rows)

    async def _wait_for_quiet(self, session_id: str, *, direct: bool=False) -> None:
        return await subsystems_for(self).reply_pipeline._wait_for_quiet(session_id, direct=direct)

    def _apply_reply_replacement(self, outcome: ReplyOutcome, picked: str, *, session_id: str='', raw: str='') -> None:
        return subsystems_for(self).reply_pipeline._apply_reply_replacement(outcome, picked, session_id=session_id, raw=raw)

    def interrupt_allowed(self, session_id: str) -> bool:
        return subsystems_for(self).reply_pipeline.interrupt_allowed(session_id)

    def _interrupt_allowed(self, session_id: str) -> bool:
        return subsystems_for(self).reply_pipeline._interrupt_allowed(session_id)

    def _note_interrupt(self, session_id: str) -> None:
        return subsystems_for(self).reply_pipeline._note_interrupt(session_id)

    def _is_banter_line(self, text: str) -> bool:
        return subsystems_for(self).reply_pipeline._is_banter_line(text)

    def _user_is_hurting(self, state: WorldState) -> bool:
        return subsystems_for(self).reply_pipeline._user_is_hurting(state)

    def _banter_gate(self, state: WorldState, scope: str) -> bool:
        return subsystems_for(self).reply_pipeline._banter_gate(state, scope)

    @staticmethod
    def _mark_timeline(ctx: MessageContext, name: str) -> None:
        return ReplySubsystem._mark_timeline(ctx, name)

    async def handle_reply(self, ctx: MessageContext, *, history: list[dict[str, Any]] | None=None) -> ReplyOutcome:
        return await subsystems_for(self).reply_pipeline.handle_reply(ctx, history=history)

    @staticmethod
    def _reply_needs_repair(parsed: ParseResult, actions: list[PlannedAction]) -> bool:
        return ReplySubsystem._reply_needs_repair(parsed, actions)

    async def _log_dropped_json(self, state: WorldState, session_id: str, parsed: ParseResult, *, finish_reason: str='') -> None:
        return await subsystems_for(self).reply_pipeline._log_dropped_json(state, session_id, parsed, finish_reason=finish_reason)

    async def _warn_unusable_reply(self, session_id: str, raw_text: str) -> None:
        return await subsystems_for(self).reply_pipeline._warn_unusable_reply(session_id, raw_text)

    async def _record_user_message(self, state: WorldState, ctx: MessageContext) -> tuple[list[str], bool]:
        return await subsystems_for(self).reply_pipeline._record_user_message(state, ctx)

    async def note_presence(self, ctx: MessageContext) -> None:
        return await subsystems_for(self).reply_pipeline.note_presence(ctx)

    def is_incoming_recalled(self, session_id: str, message_id: str) -> bool:
        return subsystems_for(self).reply_pipeline.is_incoming_recalled(session_id, message_id)

    async def note_message_recalled(self, session_id: str, message_id: str, *, user_id: str='', operator_id: str='', now: float | None=None) -> bool:
        return await subsystems_for(self).reply_pipeline.note_message_recalled(session_id, message_id, user_id=user_id, operator_id=operator_id, now=now)

    def _resolve_say_at_targets(self, state: WorldState, raw_targets: Sequence[str]) -> list[str]:
        return subsystems_for(self).reply_pipeline._resolve_say_at_targets(state, raw_targets)

    def _maybe_inject_typo(self, state: WorldState, outcome: TickOutcome) -> None:
        return subsystems_for(self).reply_pipeline._maybe_inject_typo(state, outcome)

    def _cold_accounting_enabled(self) -> bool:
        return subsystems_for(self).reply_pipeline._cold_accounting_enabled()

    def _cold_split_active(self) -> bool:
        return subsystems_for(self).reply_pipeline._cold_split_active()

    def _cold_mood_refine_enabled(self) -> bool:
        return subsystems_for(self).reply_pipeline._cold_mood_refine_enabled()

    def _should_run_cold_accounting(self, ctx: MessageContext, parsed: ParseResult, outcome: TickOutcome) -> bool:
        return subsystems_for(self).reply_pipeline._should_run_cold_accounting(ctx, parsed, outcome)

    def _maybe_spawn_cold_accounting(self, *, state: WorldState, ctx: MessageContext, parsed: ParseResult, outcome: TickOutcome, persona_text: str, intimate: bool) -> None:
        return subsystems_for(self).reply_pipeline._maybe_spawn_cold_accounting(state=state, ctx=ctx, parsed=parsed, outcome=outcome, persona_text=persona_text, intimate=intimate)

    async def drain_cold_tasks(self) -> None:
        return await subsystems_for(self).reply_pipeline.drain_cold_tasks()

    async def _run_cold_accounting(self, job: dict[str, Any]) -> None:
        return await subsystems_for(self).reply_pipeline._run_cold_accounting(job)

    async def evaluate_echo_fast_path(self, session_id: str, *, now: float | None=None) -> dict[str, Any] | None:
        return await subsystems_for(self).reply_pipeline.evaluate_echo_fast_path(session_id, now=now)

    async def offer_image_reaction(self, session_id: str, *, images: Iterable[str], captions: Iterable[str]=(), score: int | None=None, event_id: str='', sender: str='', now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).reply_pipeline.offer_image_reaction(session_id, images=images, captions=captions, score=score, event_id=event_id, sender=sender, now=now)

    async def _maybe_react_to_images(self, state: WorldState, outcome: TickOutcome) -> None:
        return await subsystems_for(self).reply_pipeline._maybe_react_to_images(state, outcome)

    async def _image_interest_score(self, session_id: str, picture: Mapping[str, Any]) -> int | None:
        return await subsystems_for(self).reply_pipeline._image_interest_score(session_id, picture)

    def _image_reaction_instruction(self, picture: Mapping[str, Any]) -> str:
        return subsystems_for(self).reply_pipeline._image_reaction_instruction(picture)

    @staticmethod
    def _date_text(stamp: Any) -> str:
        return SleepDreamSubsystem._date_text(stamp)

    def _next_level_name(self, index: int) -> str:
        return subsystems_for(self).sleep_dream._next_level_name(index)

    def person_payload(self, session_id: str, user_id: str, *, include_superseded: bool=False) -> dict[str, Any] | None:
        return subsystems_for(self).sleep_dream.person_payload(session_id, user_id, include_superseded=include_superseded)

    def other_people(self, state: WorldState, session_id: str, *, exclude_user_id: str='') -> list[dict[str, Any]]:
        return subsystems_for(self).sleep_dream.other_people(state, session_id, exclude_user_id=exclude_user_id)

    def profile_block(self, state: WorldState, ctx: MessageContext | None=None) -> str:
        return subsystems_for(self).sleep_dream.profile_block(state, ctx)

    def _apply_grudge_coldness(self, state: WorldState, user_id: str, person: dict[str, Any]) -> dict[str, Any]:
        return subsystems_for(self).sleep_dream._apply_grudge_coldness(state, user_id, person)

    def consolidate_mode(self) -> str:
        return subsystems_for(self).sleep_dream.consolidate_mode()

    def _recall_focus_user(self, state: WorldState, text: str) -> str:
        return subsystems_for(self).sleep_dream._recall_focus_user(state, text)

    def take_due_reviews(self, state: WorldState, persona_id: str='') -> list[dict[str, Any]]:
        return subsystems_for(self).sleep_dream.take_due_reviews(state, persona_id)

    def review_block(self, state: WorldState, persona_id: str='') -> str:
        return subsystems_for(self).sleep_dream.review_block(state, persona_id)

    async def maybe_consolidate(self, state: WorldState) -> dict[str, Any] | None:
        return await subsystems_for(self).sleep_dream.maybe_consolidate(state)

    async def consolidate_now(self, state: WorldState, *, mode: str='full', dry_run: bool=False) -> dict[str, Any] | None:
        return await subsystems_for(self).sleep_dream.consolidate_now(state, mode=mode, dry_run=dry_run)

    def _consolidate_doc_key(self, session_id: str) -> str:
        return subsystems_for(self).sleep_dream._consolidate_doc_key(session_id)

    def _empty_consolidate_doc(self) -> dict[str, Any]:
        return subsystems_for(self).sleep_dream._empty_consolidate_doc()

    async def _load_consolidate_doc(self, session_id: str) -> dict[str, Any]:
        return await subsystems_for(self).sleep_dream._load_consolidate_doc(session_id)

    def _dump_consolidate_doc(self, doc: dict[str, Any]) -> dict[str, Any]:
        return subsystems_for(self).sleep_dream._dump_consolidate_doc(doc)

    async def _save_consolidate_doc(self, session_id: str, doc: dict[str, Any]) -> None:
        return await subsystems_for(self).sleep_dream._save_consolidate_doc(session_id, doc)

    def _prune_jobs(self, doc: dict[str, Any]) -> None:
        return subsystems_for(self).sleep_dream._prune_jobs(doc)

    async def _resume_sleep_episode(self, state: WorldState, now: float) -> tuple[float, int]:
        return await subsystems_for(self).sleep_dream._resume_sleep_episode(state, now)

    async def _settle_sleep_episode(self, session_id: str, now: float) -> None:
        return await subsystems_for(self).sleep_dream._settle_sleep_episode(session_id, now)

    async def _note_sleep_pass(self, session_id: str, passes: int) -> None:
        return await subsystems_for(self).sleep_dream._note_sleep_pass(session_id, passes)

    def _next_consolidate_job(self, session_id: str, doc: dict[str, Any], latest: int, *, mode: str, now: float) -> JobRecord | None:
        return subsystems_for(self).sleep_dream._next_consolidate_job(session_id, doc, latest, mode=mode, now=now)

    async def _incremental_consolidate(self, state: WorldState, *, mode: str='full', dry_run: bool=False) -> dict[str, Any] | None:
        return await subsystems_for(self).sleep_dream._incremental_consolidate(state, mode=mode, dry_run=dry_run)

    async def _job_material(self, state: WorldState, job: JobRecord) -> tuple[Any, list[dict[str, Any]], list[dict[str, Any]]]:
        return await subsystems_for(self).sleep_dream._job_material(state, job)

    async def _preview_incremental(self, state: WorldState, *, mode: str='full', now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).sleep_dream._preview_incremental(state, mode=mode, now=now)

    async def _run_consolidate_job(self, state: WorldState, doc: dict[str, Any], job: JobRecord, *, now: float) -> dict[str, Any]:
        return await subsystems_for(self).sleep_dream._run_consolidate_job(state, doc, job, now=now)

    async def _commit_dream(self, state: WorldState, doc: dict[str, Any], text: str, *, job: JobRecord, now: float) -> str:
        return await subsystems_for(self).sleep_dream._commit_dream(state, doc, text, job=job, now=now)

    async def _commit_talk(self, state: WorldState, items: Iterable[Any], *, job: JobRecord) -> int:
        return await subsystems_for(self).sleep_dream._commit_talk(state, items, job=job)

    def _consolidate_pending(self, state: WorldState) -> list[str]:
        return subsystems_for(self).sleep_dream._consolidate_pending(state)

    def _group_lively_allowed(self, session_id: str, now: float) -> bool:
        return subsystems_for(self).sleep_dream._group_lively_allowed(session_id, now)

    def _update_miss(self, state: WorldState) -> None:
        return subsystems_for(self).sleep_dream._update_miss(state)

    def _next_miss_open_at(self, now: float) -> float:
        return subsystems_for(self).sleep_dream._next_miss_open_at(now)

    def _miss_ignored(self, view: Any) -> bool:
        return subsystems_for(self).sleep_dream._miss_ignored(view)

    @staticmethod
    def _ago_text(minutes: int) -> str:
        return SleepDreamSubsystem._ago_text(minutes)

    def _miss_idle_text(self, state: WorldState, user_id: str, profile: dict) -> str:
        return subsystems_for(self).sleep_dream._miss_idle_text(state, user_id, profile)

    def miss_overview(self, state: WorldState) -> dict[str, Any]:
        return subsystems_for(self).sleep_dream.miss_overview(state)

    def _miss_push_left(self, state: WorldState) -> int:
        return subsystems_for(self).sleep_dream._miss_push_left(state)

    def _top_miss_candidate(self, state: WorldState, *, eagerness: float=1.0) -> tuple[str, float] | None:
        return subsystems_for(self).sleep_dream._top_miss_candidate(state, eagerness=eagerness)

    def desire_push_ready(self, state: WorldState) -> bool:
        return subsystems_for(self).sleep_dream.desire_push_ready(state)

    def _desire_push_left(self, state: WorldState) -> int:
        return subsystems_for(self).sleep_dream._desire_push_left(state)

    def _cuddle_people(self, state: WorldState, session_id: str) -> list[dict[str, Any]]:
        return subsystems_for(self).sleep_dream._cuddle_people(state, session_id)

    async def _maybe_desire_push(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, session_id: str) -> bool:
        return await subsystems_for(self).sleep_dream._maybe_desire_push(state, node, outcome, session_id)

    def _self_comfort_options(self, state: WorldState) -> list[tuple[str, str]]:
        return subsystems_for(self).sleep_dream._self_comfort_options(state)

    def _cuddle_action_lines(self, state: WorldState, deny: list[str] | None=None) -> list[str]:
        return subsystems_for(self).sleep_dream._cuddle_action_lines(state, deny)

    def desire_panel(self, state: WorldState) -> dict[str, Any]:
        return subsystems_for(self).sleep_dream.desire_panel(state)

    async def _maybe_miss_push(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, session_id: str) -> bool:
        return await subsystems_for(self).sleep_dream._maybe_miss_push(state, node, outcome, session_id)

    def miss_block(self, state: WorldState) -> str:
        return subsystems_for(self).sleep_dream.miss_block(state)

    def extra_reminders(self, state: WorldState, *, autonomy: bool=False, ctx: Any=None) -> str:
        return subsystems_for(self).sleep_dream.extra_reminders(state, autonomy=autonomy, ctx=ctx)

    def _outdoor_hint(self, state: WorldState) -> str:
        return subsystems_for(self).sleep_dream._outdoor_hint(state)

    def _note_greet_candidate(self, state: WorldState, ctx: MessageContext, *, now: float) -> None:
        return subsystems_for(self).sleep_dream._note_greet_candidate(state, ctx, now=now)

    def _greet_hint(self, state: WorldState) -> str:
        return subsystems_for(self).sleep_dream._greet_hint(state)

    def _ask_about_hint(self, state: WorldState, ctx: MessageContext | None) -> str:
        return subsystems_for(self).sleep_dream._ask_about_hint(state, ctx)

    def _ask_about_block(self, state: WorldState) -> str:
        return subsystems_for(self).sleep_dream._ask_about_block(state)

    def _heart_knot_block(self, state: WorldState, ctx: Any=None, *, autonomy: bool=False) -> str:
        return subsystems_for(self).sleep_dream._heart_knot_block(state, ctx, autonomy=autonomy)

    def _user_label(self, state: WorldState, user_id: str) -> str:
        return subsystems_for(self).sleep_dream._user_label(state, user_id)

    def grudge_for(self, state: WorldState, user_id: str) -> dict[str, Any] | None:
        return subsystems_for(self).sleep_dream.grudge_for(state, user_id)

    def note_grudge(self, state: WorldState, reason: str, *, user_id: str='', user_name: str='', session_id: str='', force: bool=False) -> bool:
        return subsystems_for(self).sleep_dream.note_grudge(state, reason, user_id=user_id, user_name=user_name, session_id=session_id, force=force)

    def resolve_grudge(self, state: WorldState, *, user_id: str='') -> bool:
        return subsystems_for(self).sleep_dream.resolve_grudge(state, user_id=user_id)

    def _decay_grudges(self, state: WorldState, *, now: float) -> None:
        return subsystems_for(self).sleep_dream._decay_grudges(state, now=now)

    def _grudge_block(self, state: WorldState, ctx: Any=None, *, autonomy: bool=False) -> str:
        return subsystems_for(self).sleep_dream._grudge_block(state, ctx, autonomy=autonomy)

    def note_own_topic(self, state: WorldState, text: str, *, user_id: str='', user_name: str='', session_id: str='', expire_days: int=0) -> bool:
        return subsystems_for(self).sleep_dream.note_own_topic(state, text, user_id=user_id, user_name=user_name, session_id=session_id, expire_days=expire_days)

    def mark_own_topic_done(self, state: WorldState, *, user_id: str='') -> int:
        return subsystems_for(self).sleep_dream.mark_own_topic_done(state, user_id=user_id)

    def _decay_own_topics(self, state: WorldState, *, now: float) -> None:
        return subsystems_for(self).sleep_dream._decay_own_topics(state, now=now)

    def _own_topic_block(self, state: WorldState, ctx: Any=None, *, autonomy: bool=False) -> str:
        return subsystems_for(self).sleep_dream._own_topic_block(state, ctx, autonomy=autonomy)

    def _said_when_text(self, stamp: float) -> str:
        return subsystems_for(self).sleep_dream._said_when_text(stamp)

    def _decay_heart_knots(self, state: WorldState, *, now: float) -> None:
        return subsystems_for(self).sleep_dream._decay_heart_knots(state, now=now)

    def note_heart_knot(self, state: WorldState, text: str, about: str='') -> None:
        return subsystems_for(self).sleep_dream.note_heart_knot(state, text, about)

    def allow_webchat_target(self) -> bool:
        return subsystems_for(self).sleep_dream.allow_webchat_target()

    @staticmethod
    def is_webchat_umo(session_id: Any) -> bool:
        return SleepDreamSubsystem.is_webchat_umo(session_id)

    def delivery_usable(self, session_id: Any) -> bool:
        return subsystems_for(self).sleep_dream.delivery_usable(session_id)

    def person_place_ids(self, state: WorldState, user_id: str) -> list[str]:
        return subsystems_for(self).sleep_dream.person_place_ids(state, user_id)

    def _person_places(self, state: WorldState, user_id: str) -> str:
        return subsystems_for(self).sleep_dream._person_places(state, user_id)

    def dm_platform_for(self, state: WorldState | None, *, prefer: Any=()) -> str:
        return subsystems_for(self).sleep_dream.dm_platform_for(state, prefer=prefer)

    def person_dm_umo(self, state: WorldState, user_id: str, *, platform: str='') -> str:
        return subsystems_for(self).sleep_dream.person_dm_umo(state, user_id, platform=platform)

    def last_speaker_id(self, state: WorldState) -> str:
        return subsystems_for(self).sleep_dream.last_speaker_id(state)

    def proactive_candidates(self, state: WorldState, person: str) -> list[tuple[str, str]]:
        return subsystems_for(self).sleep_dream.proactive_candidates(state, person)

    def plan_send_to(self, state: WorldState, plan: dict[str, Any] | None, *, here: str='') -> str:
        return subsystems_for(self).sleep_dream.plan_send_to(state, plan, here=here)

    def retarget_plan(self, plan: dict[str, Any] | None, old: str, new: str) -> None:
        return subsystems_for(self).sleep_dream.retarget_plan(plan, old, new)

    async def _note_delivery_target(self, state: WorldState, outcome: TickOutcome | None, *, path: str, chosen: str, reason: str, candidates: list[tuple[str, str]], target: str='') -> None:
        return await subsystems_for(self).sleep_dream._note_delivery_target(state, outcome, path=path, chosen=chosen, reason=reason, candidates=candidates, target=target)

    async def resolve_proactive_target(self, state: WorldState, outcome: TickOutcome | None, *, path: str, person: str='', chosen: str='', fallback: str='', allow_fallback: bool=True) -> str:
        return await subsystems_for(self).sleep_dream.resolve_proactive_target(state, outcome, path=path, person=person, chosen=chosen, fallback=fallback, allow_fallback=allow_fallback)

    async def note_delivery_skipped(self, state: WorldState, outcome: TickOutcome | None, *, path: str, person: str='', chosen: str='', fallback: str='', candidates: Any=None) -> None:
        return await subsystems_for(self).sleep_dream.note_delivery_skipped(state, outcome, path=path, person=person, chosen=chosen, fallback=fallback, candidates=candidates)

    def _note_presence(self, state: WorldState, ctx: MessageContext) -> None:
        return subsystems_for(self).sleep_dream._note_presence(state, ctx)

    @staticmethod
    def _unattached_images(ctx: MessageContext) -> list[str]:
        return SleepDreamSubsystem._unattached_images(ctx)

    def _note_images(self, state: WorldState, urls: list[str] | None, *, origin: str='') -> None:
        return subsystems_for(self).sleep_dream._note_images(state, urls, origin=origin)

    async def take_pending_images(self, session_id: str) -> list[str]:
        return await subsystems_for(self).sleep_dream.take_pending_images(session_id)

    @staticmethod
    def _caption_ref(url: str, key: str) -> str:
        return SleepDreamSubsystem._caption_ref(url, key)

    def uncaptioned_images(self, urls: list[str], *, key: str='') -> list[str]:
        return subsystems_for(self).sleep_dream.uncaptioned_images(urls, key=key)

    async def captioned_image_refs(self, session_id: str, *, key: str='') -> set[str]:
        return await subsystems_for(self).sleep_dream.captioned_image_refs(session_id, key=key)

    def mark_images_captioned(self, urls: list[str], *, key: str='') -> None:
        return subsystems_for(self).sleep_dream.mark_images_captioned(urls, key=key)

    async def invalidate_image_captions(self, session_id: str, *, key: str) -> None:
        return await subsystems_for(self).sleep_dream.invalidate_image_captions(session_id, key=key)

    async def attach_image_captions(self, session_id: str, captions: dict[str, str], *, key: str='') -> int:
        return await subsystems_for(self).sleep_dream.attach_image_captions(session_id, captions, key=key)

    def media_settings(self) -> dict[str, Any]:
        return subsystems_for(self).meme_media.media_settings()

    def media_store(self) -> MediaStore:
        return subsystems_for(self).meme_media.media_store()

    def meme_store(self) -> MemeStore:
        return subsystems_for(self).meme_media.meme_store()

    def meme_collect_store(self) -> MemeCollectStore:
        return subsystems_for(self).meme_media.meme_collect_store()

    def meme_collect_settings(self) -> Any:
        return subsystems_for(self).meme_media.meme_collect_settings()

    async def note_meme_collect_seen(self, session_id: str, rows: Sequence[Mapping[str, Any]], *, rng: Any=None) -> int:
        return await subsystems_for(self).meme_media.note_meme_collect_seen(session_id, rows, rng=rng)

    @staticmethod
    def _meme_collect_batch_items(reply: str) -> list[dict[str, Any]]:
        return MemeMediaSubsystem._meme_collect_batch_items(reply)

    def _collect_candidate_media(self, session_id: str, media_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        return subsystems_for(self).meme_media._collect_candidate_media(session_id, media_id, fields)

    async def _meme_collect_captions(self, session_id: str) -> dict[str, str]:
        return await subsystems_for(self).meme_media._meme_collect_captions(session_id)

    async def review_meme_candidates(self, session_id: str, *, now: float | None=None) -> dict[str, Any] | None:
        return await subsystems_for(self).meme_media.review_meme_candidates(session_id, now=now)

    def _meme_collect_idle(self, state: Any) -> bool:
        return subsystems_for(self).meme_media._meme_collect_idle(state)

    async def _tick_meme_collect_reviews(self) -> None:
        return await subsystems_for(self).meme_media._tick_meme_collect_reviews()

    def _meme_claim_rows(self, ctx: MessageContext) -> list[dict[str, Any]]:
        return subsystems_for(self).meme_media._meme_claim_rows(ctx)

    def finish_meme_exposures(self, ctx: MessageContext, *, delivered: bool) -> int:
        return subsystems_for(self).meme_media.finish_meme_exposures(ctx, delivered=delivered)

    def _media_semaphore(self, concurrency: int) -> asyncio.Semaphore:
        return subsystems_for(self).meme_media._media_semaphore(concurrency)

    async def cache_media(self, source: str, *, pin_ref: str='', session_id: str='') -> str:
        return await subsystems_for(self).meme_media.cache_media(source, pin_ref=pin_ref, session_id=session_id)

    async def cache_media_ex(self, source: str, *, pin_ref: str='', session_id: str='') -> MediaCacheOutcome:
        return await subsystems_for(self).meme_media.cache_media_ex(source, pin_ref=pin_ref, session_id=session_id)

    def recent_media_cache_failures(self, limit: int=10) -> list[dict[str, Any]]:
        return subsystems_for(self).meme_media.recent_media_cache_failures(limit)

    async def _note_media_cache_outcome(self, outcome: MediaCacheOutcome, *, session_id: str='') -> MediaCacheOutcome:
        return await subsystems_for(self).meme_media._note_media_cache_outcome(outcome, session_id=session_id)

    async def cache_media_list(self, sources: Iterable[str], *, pin_ref: str='', session_id: str='') -> list[str]:
        return await subsystems_for(self).meme_media.cache_media_list(sources, pin_ref=pin_ref, session_id=session_id)

    async def cache_own_media(self, sources: Iterable[str], *, pin_ref: str='', session_id: str='') -> list[str]:
        return await subsystems_for(self).meme_media.cache_own_media(sources, pin_ref=pin_ref, session_id=session_id)

    def media_pin_ref(self, session_id: str) -> str:
        return subsystems_for(self).meme_media.media_pin_ref(session_id)

    def release_media_ref(self, ref: str) -> int:
        return subsystems_for(self).meme_media.release_media_ref(ref)

    def media_file_source(self, media_id: str) -> str:
        return subsystems_for(self).meme_media.media_file_source(media_id)

    async def meme_send_source(self, media_id: str) -> str:
        return await subsystems_for(self).meme_media.meme_send_source(media_id)

    async def _read_media_bytes(self, source: str, settings: dict[str, Any]) -> bytes:
        return await subsystems_for(self).meme_media._read_media_bytes(source, settings)

    async def _fetch_http_any(self, source: str, limit: int, timeout: float) -> bytes:
        return await subsystems_for(self).meme_media._fetch_http_any(source, limit, timeout)

    async def _host_media_bytes(self, source: str, limit: int, timeout: float) -> bytes:
        return await subsystems_for(self).meme_media._host_media_bytes(source, limit, timeout)

    @staticmethod
    def _decode_base64(payload: str, limit: int) -> bytes:
        return MemeMediaSubsystem._decode_base64(payload, limit)

    def media_stats(self) -> dict[str, Any]:
        return subsystems_for(self).meme_media.media_stats()

    def media_gc(self, *, dry_run: bool=False) -> dict[str, Any]:
        return subsystems_for(self).meme_media.media_gc(dry_run=dry_run)

    async def note_vision(self, session_id: str, *, ok: bool, images: int, detail: str) -> None:
        return await subsystems_for(self).meme_media.note_vision(session_id, ok=ok, images=images, detail=detail)

    def available_tools(self) -> dict[str, str]:
        return subsystems_for(self).meme_media.available_tools()

    def tool_schemas(self) -> dict[str, dict[str, Any]]:
        return subsystems_for(self).meme_media.tool_schemas()

    def tool_sources(self) -> dict[str, str]:
        return subsystems_for(self).meme_media.tool_sources()

    def tool_owners(self) -> dict[str, str]:
        return subsystems_for(self).meme_media.tool_owners()

    def tool_param_text(self, tool_name: str) -> str:
        return subsystems_for(self).meme_media.tool_param_text(tool_name)

    def missing_tool_params(self, action_id: str, params: dict[str, Any], *, node_id: str='', tool_name: str='') -> list[str]:
        return subsystems_for(self).meme_media.missing_tool_params(action_id, params, node_id=node_id, tool_name=tool_name)

    def missing_params_for(self, chosen: str, params: dict[str, Any]) -> list[str]:
        return subsystems_for(self).meme_media.missing_params_for(chosen, params)

    def declared_params(self, chosen: str) -> list[str]:
        return subsystems_for(self).meme_media.declared_params(chosen)

    def unfilled_params(self, chosen: str, params: dict[str, Any]) -> list[str]:
        return subsystems_for(self).meme_media.unfilled_params(chosen, params)

    def allowed_tool_names(self, node_id: str) -> set[str]:
        return subsystems_for(self).meme_media.allowed_tool_names(node_id)

    def _now(self) -> float:
        return subsystems_for(self).tick_schedule._now()

    def _resolve_tz(self):
        return subsystems_for(self).tick_schedule._resolve_tz()

    def local_now(self) -> datetime:
        return subsystems_for(self).tick_schedule.local_now()

    def _clip_followup(self, text: Any, need: Any=None) -> str:
        return subsystems_for(self).tick_schedule._clip_followup(text, need)

    def _schedule_day_allowed(self, schedule: Any, weekday: str, day_key: str) -> bool:
        return subsystems_for(self).tick_schedule._schedule_day_allowed(schedule, weekday, day_key)

    def _schedule_specs(self, schedule: Any) -> list[Any]:
        return subsystems_for(self).tick_schedule._schedule_specs(schedule)

    def _schedule_due_slots(self, now: datetime, schedule: Any, cursor: float, seconds: float, day_key: str) -> list[tuple[str, str]]:
        return subsystems_for(self).tick_schedule._schedule_due_slots(now, schedule, cursor, seconds, day_key)

    async def _schedule_rate_limited(self, session_id: str, schedule: Any, day_key: str) -> bool:
        return await subsystems_for(self).tick_schedule._schedule_rate_limited(session_id, schedule, day_key)

    def _schedule_moment(self, now: datetime, schedule: Any) -> datetime | None:
        return subsystems_for(self).tick_schedule._schedule_moment(now, schedule)

    def _schedule_cursor(self, state: WorldState, now: datetime) -> float:
        return subsystems_for(self).tick_schedule._schedule_cursor(state, now)

    def _schedule_reason(self, state: WorldState, conditions: Any) -> str:
        return subsystems_for(self).tick_schedule._schedule_reason(state, conditions)

    def node_label(self, node_id: Any) -> str:
        return subsystems_for(self).tick_schedule.node_label(node_id)

    def _chain_labels(self, chain: list[Any] | None) -> list[str]:
        return subsystems_for(self).tick_schedule._chain_labels(chain)

    def fallback_intent(self, definition: ActionDef, step: Any=None) -> str:
        return subsystems_for(self).tick_schedule.fallback_intent(definition, step)

    async def fill_schedule_intents(self, payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        return await subsystems_for(self).tick_schedule.fill_schedule_intents(payload)

    async def _generate_intent(self, definition: ActionDef, schedule: Any) -> str:
        return await subsystems_for(self).tick_schedule._generate_intent(definition, schedule)

    def _steps_needing_intent(self, chain: list[Any] | None) -> list[tuple[int, ActionDef]]:
        return subsystems_for(self).tick_schedule._steps_needing_intent(chain)

    async def _smart_chain(self, state: WorldState, schedule: Any) -> tuple[list[Any], str]:
        return await subsystems_for(self).tick_schedule._smart_chain(state, schedule)

    @staticmethod
    def _parse_intents(reply: str, allowed: set[int], total: int) -> dict[int, str]:
        return TickScheduleSubsystem._parse_intents(reply, allowed, total)

    def _schedule_gate_kind(self, schedule: Any) -> str:
        return subsystems_for(self).tick_schedule._schedule_gate_kind(schedule)

    def _schedule_delay_record(self, state: WorldState, schedule_id: str) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule._schedule_delay_record(state, schedule_id)

    def _schedule_delay_due(self, state: WorldState, schedule: Any, day_key: str, cursor: float, seconds: float) -> bool:
        return subsystems_for(self).tick_schedule._schedule_delay_due(state, schedule, day_key, cursor, seconds)

    def _delay_slot(self, state: WorldState, schedule: Any) -> str:
        return subsystems_for(self).tick_schedule._delay_slot(state, schedule)

    def _delay_exhausted(self, state: WorldState, schedule: Any, day_key: str) -> bool:
        return subsystems_for(self).tick_schedule._delay_exhausted(state, schedule, day_key)

    def _delay_schedule(self, state: WorldState, schedule: Any, day_key: str, slot: str) -> None:
        return subsystems_for(self).tick_schedule._delay_schedule(state, schedule, day_key, slot)

    def _cancel_schedule(self, state: WorldState, schedule: Any, day_key: str) -> None:
        return subsystems_for(self).tick_schedule._cancel_schedule(state, schedule, day_key)

    async def _schedule_gate(self, state: WorldState, schedule: Any, *, label: str) -> tuple[str, str]:
        return await subsystems_for(self).tick_schedule._schedule_gate(state, schedule, label=label)

    async def _ask_schedule_choice(self, state: WorldState, schedule: Any, label: str, thread: dict[str, Any]) -> tuple[str, str]:
        return await subsystems_for(self).tick_schedule._ask_schedule_choice(state, schedule, label, thread)

    async def run_schedules(self) -> list[TickOutcome]:
        return await subsystems_for(self).tick_schedule.run_schedules()

    async def run_schedule_now(self, session_id: str, schedule_id: str, *, force: bool=True, operation_id: str='') -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.run_schedule_now(session_id, schedule_id, force=force, operation_id=operation_id)

    def expand_chain_for_travel(self, state: WorldState, chain: list[Any]) -> list[Any]:
        return subsystems_for(self).tick_schedule.expand_chain_for_travel(state, chain)

    def _conditions_ok(self, state: WorldState, conditions) -> bool:
        return subsystems_for(self).tick_schedule._conditions_ok(state, conditions)

    async def weather_record(self) -> WeatherRecord:
        return await subsystems_for(self).tick_schedule.weather_record()

    async def weather_line(self) -> str:
        return await subsystems_for(self).tick_schedule.weather_line()

    async def weather_payload(self) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.weather_payload()

    async def runtime_notes(self, session_id: str, situation: str='', *, path: str='reply') -> dict[str, str]:
        return await subsystems_for(self).tick_schedule.runtime_notes(session_id, situation, path=path)

    def _experience_scope(self, state: WorldState) -> dict[str, str]:
        return subsystems_for(self).tick_schedule._experience_scope(state)

    async def _record_experience(self, state: WorldState, experience: Any) -> None:
        return await subsystems_for(self).tick_schedule._record_experience(state, experience)

    @staticmethod
    def _experience_status_for_tool(status: Any) -> str:
        return TickScheduleSubsystem._experience_status_for_tool(status)

    async def record_action_experience(self, state: WorldState, action: Mapping[str, Any] | None, *, status: Any, reason: str='', outcome: TickOutcome | None=None) -> None:
        return await subsystems_for(self).tick_schedule.record_action_experience(state, action, status=status, reason=reason, outcome=outcome)

    async def record_tool_experience(self, state: WorldState, envelope: ToolResult, *, tool: str='') -> None:
        return await subsystems_for(self).tick_schedule.record_tool_experience(state, envelope, tool=tool)

    async def daily_experience_overview(self, state: WorldState, *, limit: int=12) -> str:
        return await subsystems_for(self).tick_schedule.daily_experience_overview(state, limit=limit)

    async def today_journal(self, state: WorldState, *, limit: int=20) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.today_journal(state, limit=limit)

    async def prune_experiences(self, *, keep_days: int=90) -> int:
        return await subsystems_for(self).tick_schedule.prune_experiences(keep_days=keep_days)

    async def _recent_search_line(self, session_id: str) -> str:
        return await subsystems_for(self).tick_schedule._recent_search_line(session_id)

    async def _remember_search(self, session_id: str, queries: list[str], found: int) -> None:
        return await subsystems_for(self).tick_schedule._remember_search(session_id, queries, found)

    async def weather_next_at(self) -> float:
        return await subsystems_for(self).tick_schedule.weather_next_at()

    def _weather_channel(self, definition: ActionDef | None) -> str:
        return subsystems_for(self).tick_schedule._weather_channel(definition)

    async def maybe_refresh_weather(self, *, force: bool=False, session_id: str='') -> str:
        return await subsystems_for(self).tick_schedule.maybe_refresh_weather(force=force, session_id=session_id)

    async def refresh_weather(self, session_id: str) -> WeatherRecord:
        return await subsystems_for(self).tick_schedule.refresh_weather(session_id)

    async def _weather_once(self, session_id: str) -> tuple[WeatherRecord, str]:
        return await subsystems_for(self).tick_schedule._weather_once(session_id)

    async def _store_weather(self, state: WorldState, definition: ActionDef, action: dict[str, Any], *, source: str) -> WeatherRecord:
        return await subsystems_for(self).tick_schedule._store_weather(state, definition, action, source=source)

    async def _normalize_weather(self, state: WorldState, raw: str, images: list[str]) -> str:
        return await subsystems_for(self).tick_schedule._normalize_weather(state, raw, images)

    def _city_params(self, definition: ActionDef, state: WorldState, city: str) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule._city_params(definition, state, city)

    def _city_param_name(self, tool: str) -> str:
        return subsystems_for(self).tick_schedule._city_param_name(tool)

    async def experiences_for_prompt(self, session_id: str, *, limit: int=5, now: float=0.0) -> list[Any]:
        return await subsystems_for(self).tick_schedule.experiences_for_prompt(session_id, limit=limit, now=now)

    async def knowledge_prompt_block(self, session_id: str, *, limit: int=5, now: float=0.0) -> str:
        return await subsystems_for(self).tick_schedule.knowledge_prompt_block(session_id, limit=limit, now=now)

    async def review_context_budget(self, session_id: str) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.review_context_budget(session_id)

    def skill_capability_pool(self) -> list[str]:
        return subsystems_for(self).tick_schedule.skill_capability_pool()

    def skill_missing(self, skill: Any) -> list[str]:
        return subsystems_for(self).tick_schedule.skill_missing(skill)

    async def active_skills(self, *, now: float=0.0) -> list[Any]:
        return await subsystems_for(self).tick_schedule.active_skills(now=now)

    async def skills_prompt_block(self, situation: str='', *, session_id: str='', path: str='reply', log: bool=True, state: Any=None) -> str:
        return await subsystems_for(self).tick_schedule.skills_prompt_block(situation, session_id=session_id, path=path, log=log, state=state)

    async def learned_skills_prompt_block(self, situation: str='', *, session_id: str='', path: str='reply', log: bool=True) -> str:
        return await subsystems_for(self).tick_schedule.learned_skills_prompt_block(situation, session_id=session_id, path=path, log=log)

    def astrbot_native_skills_summary(self) -> list[dict[str, str]]:
        return subsystems_for(self).tick_schedule.astrbot_native_skills_summary()

    def _skill_situation(self, state: Any, *, limit: int=90) -> str:
        return subsystems_for(self).tick_schedule._skill_situation(state, limit=limit)

    async def _note_skills_used(self, picked: list[Any], situation: str, *, session_id: str='', path: str='reply', log: bool=True) -> None:
        return await subsystems_for(self).tick_schedule._note_skills_used(picked, situation, session_id=session_id, path=path, log=log)

    def _warn_skill_note_once(self, message: str) -> None:
        return subsystems_for(self).tick_schedule._warn_skill_note_once(message)

    async def review_experience(self, experience_id: str, *, action: str='publish', note: str='', now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.review_experience(experience_id, action=action, note=note, now=now)

    async def sweep_experience_dependencies(self, *, now: float=0.0) -> list[dict[str, Any]]:
        return await subsystems_for(self).tick_schedule.sweep_experience_dependencies(now=now)

    async def mine_task_experience(self, task: Mapping[str, Any], *, now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.mine_task_experience(task, now=now)

    async def _tidy_knowledge_if_due(self, sleeping: bool | None=None, *, now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule._tidy_knowledge_if_due(sleeping, now=now)

    async def tidy_knowledge(self, *, now: float=0.0, force: bool=False) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.tidy_knowledge(now=now, force=force)

    async def learning_section(self, *, now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.learning_section(now=now)

    @staticmethod
    def _learning_note(counts: Mapping[str, int], skills: list[dict[str, Any]], tidy: Mapping[str, Any]) -> str:
        return TickScheduleSubsystem._learning_note(counts, skills, tidy)

    async def set_skill_status(self, skill_id: str, action: str='promote', *, now: float=0.0, session_id: str='') -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.set_skill_status(skill_id, action, now=now, session_id=session_id)

    async def create_skill(self, *, title: Any, steps: Any, when_to_use: Any=(), capabilities: Any=(), note: Any='', summary: Any='', when_not: Any='', verify: Any='', tags: Any=(), scope: Any='', triggers: Any=(), now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.create_skill(title=title, steps=steps, when_to_use=when_to_use, capabilities=capabilities, note=note, summary=summary, when_not=when_not, verify=verify, tags=tags, scope=scope, triggers=triggers, now=now)

    async def delete_skill(self, skill_id: str, *, now: float=0.0, session_id: str='') -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.delete_skill(skill_id, now=now, session_id=session_id)

    def plugin_forge_enabled(self) -> bool:
        return subsystems_for(self).tick_schedule.plugin_forge_enabled()

    def plugin_forge_auto_install(self) -> bool:
        return subsystems_for(self).tick_schedule.plugin_forge_auto_install()

    def world_edit_enabled(self) -> bool:
        return subsystems_for(self).tick_schedule.world_edit_enabled()

    def owner_approval_enabled(self) -> bool:
        return subsystems_for(self).tick_schedule.owner_approval_enabled()

    def owner_approval_mode(self) -> str:
        return subsystems_for(self).tick_schedule.owner_approval_mode()

    def owner_user_id(self) -> str:
        return subsystems_for(self).tick_schedule.owner_user_id()

    def is_owner(self, user_id: Any) -> bool:
        return subsystems_for(self).tick_schedule.is_owner(user_id)

    async def _owner_gate(self, state: WorldState, task: dict[str, Any], goal: str) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule._owner_gate(state, task, goal)

    async def _ask_owner_approval(self, state: WorldState, task: dict[str, Any], goal: str, *, owner: str) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule._ask_owner_approval(state, task, goal, owner=owner)

    def plugin_forge_guide(self, *, goal: str='') -> str:
        return subsystems_for(self).tick_schedule.plugin_forge_guide(goal=goal)

    def installed_capabilities(self) -> list[tuple[str, str, str]]:
        return subsystems_for(self).tick_schedule.installed_capabilities()

    def set_group_roles(self, session_id: str, roles: Mapping[str, Any]) -> None:
        return subsystems_for(self).tick_schedule.set_group_roles(session_id, roles)

    def group_roles(self, session_id: str) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.group_roles(session_id)

    def situation_block(self, session_id: str) -> str:
        return subsystems_for(self).tick_schedule.situation_block(session_id)

    def group_norms_block(self, session_id: str='') -> str:
        return subsystems_for(self).tick_schedule.group_norms_block(session_id)

    def group_block(self, session_id: str, speaker_id: str='') -> str:
        return subsystems_for(self).tick_schedule.group_block(session_id, speaker_id)

    def skills_dir(self) -> Path:
        return subsystems_for(self).tick_schedule.skills_dir()

    def _skill_paths(self) -> list[Path]:
        return subsystems_for(self).tick_schedule._skill_paths()

    def skill_file_items(self) -> list[dict[str, Any]]:
        return subsystems_for(self).tick_schedule.skill_file_items()

    def builtin_skills(self, *, now: float=0.0) -> list[Any]:
        return subsystems_for(self).tick_schedule.builtin_skills(now=now)

    def save_skill_file(self, name: Any, text: Any) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.save_skill_file(name, text)

    def reset_skill_files(self) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.reset_skill_files()

    def open_skill_folder(self) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.open_skill_folder()

    def manual_block(self) -> str:
        return subsystems_for(self).tick_schedule.manual_block()

    def plugin_drafts_root(self) -> Path:
        return subsystems_for(self).tick_schedule.plugin_drafts_root()

    def plugin_draft_dir(self, slug: Any) -> Path | None:
        return subsystems_for(self).tick_schedule.plugin_draft_dir(slug)

    def _read_draft_files(self, path: Path) -> dict[str, str]:
        return subsystems_for(self).tick_schedule._read_draft_files(path)

    def _draft_meta(self, path: Path) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule._draft_meta(path)

    def plugin_drafts(self) -> list[dict[str, Any]]:
        return subsystems_for(self).tick_schedule.plugin_drafts()

    def plugin_draft_detail(self, slug: Any) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.plugin_draft_detail(slug)

    def _draft_action_desc(self, desc: str, *, action_name: str, plugin_name: str, tool_name: str, files: Mapping[str, str]) -> str:
        return subsystems_for(self).tick_schedule._draft_action_desc(desc, action_name=action_name, plugin_name=plugin_name, tool_name=tool_name, files=files)

    def save_plugin_draft(self, name: Any, files: Mapping[str, Any], *, note: str='', tool_name: str='', action_name: str='', desc: str='', node: str='') -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.save_plugin_draft(name, files, note=note, tool_name=tool_name, action_name=action_name, desc=desc, node=node)

    def delete_plugin_draft(self, slug: Any) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.delete_plugin_draft(slug)

    async def install_plugin_draft(self, slug: Any, *, who: str='') -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.install_plugin_draft(slug, who=who)

    def add_action_to_world(self, spec: Mapping[str, Any]) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.add_action_to_world(spec)

    def inspect_world_content(self, *, scope: str = "all") -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.inspect_world_content(scope=scope)

    def edit_world_content(self, op: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.edit_world_content(op, payload)

    def manage_official_skills(self, op: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.manage_official_skills(op, payload)

    async def sync_managed_official_skills_on_start(self) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.sync_managed_official_skills_on_start()

    def teardown_managed_official_skills(self) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.teardown_managed_official_skills()

    def read_plugin_draft_files(self, slug: str = "", filename: str = "") -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.read_plugin_draft_files(slug=slug, filename=filename)

    def plugin_forge_section(self) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.plugin_forge_section()

    async def sweep_waiting_tasks(self, *, now: float=0.0) -> list[dict[str, Any]]:
        subsystems = subsystems_for(self)
        subsystems.outbound_context.schedule_agent_report_retry(float(now or self._now()))
        expired = await subsystems.tick_schedule.sweep_waiting_tasks(now=now)
        for task in expired:
            cp = agent_ledger.checkpoint_of(task)
            if cp.get('wait_kind') == 'execution_extension':
                subsystems.action_agent._queue_background_terminal_report(
                    task, '续时确认已过期，任务已结束，已完成的步骤和产物仍保留。',
                )
            elif cp.get('wait_kind') == 'owner' or (cp.get('owner_question_id') and not cp.get('wait_kind')):
                subsystems.action_agent._queue_background_terminal_report(task, '审批超时了，这次任务没有执行。')
        return expired

    def follow_up_config(self) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.follow_up_config()

    async def log_session_event(self, session_id: str, event_type: str, detail: dict[str, Any]) -> None:
        return await subsystems_for(self).tick_schedule.log_session_event(session_id, event_type, detail)

    async def log_world_backfill_event(self) -> None:
        return await subsystems_for(self).tick_schedule.log_world_backfill_event()

    async def note_own_speech(self, session_id: str, words: list[str] | tuple[str, ...], *, incoming: str='', expecting: bool | None=None, target_user: str='') -> dict[str, Any] | None:
        return await subsystems_for(self).tick_schedule.note_own_speech(session_id, words, incoming=incoming, expecting=expecting, target_user=target_user)

    async def log_follow_up_decision(self, session_id: str, frow: dict[str, Any] | None, *, expecting: bool | None=None, target_user: str='', state: Any=None) -> bool:
        return await subsystems_for(self).tick_schedule.log_follow_up_decision(session_id, frow, expecting=expecting, target_user=target_user, state=state)

    async def cancel_follow_up(self, session_id: str, reason: str='对方说话了', *, speaker: str='', is_group: bool=False) -> int:
        return await subsystems_for(self).tick_schedule.cancel_follow_up(session_id, reason, speaker=speaker, is_group=is_group)

    async def sweep_follow_ups(self, *, now: float=0.0) -> list[dict[str, Any]]:
        return await subsystems_for(self).tick_schedule.sweep_follow_ups(now=now)

    @staticmethod
    def _send_ok(receipt: Any) -> bool:
        return TickScheduleSubsystem._send_ok(receipt)

    async def _follow_up_say(self, state: WorldState, item: dict[str, Any], *, attempt: int, max_times: int, waited_minutes: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule._follow_up_say(state, item, attempt=attempt, max_times=max_times, waited_minutes=waited_minutes)

    async def followup_section(self, session_id: str) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.followup_section(session_id)

    def commitment_config(self) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.commitment_config()

    def _commitment_wanted(self, decision: Any) -> bool:
        return subsystems_for(self).tick_schedule._commitment_wanted(decision)

    async def _commitment_decision(self, state: WorldState, parsed: Any, decision: Any) -> Any:
        return await subsystems_for(self).tick_schedule._commitment_decision(state, parsed, decision)

    @staticmethod
    def _commitment_task_text(parsed: Any, decision: Any) -> str:
        return TickScheduleSubsystem._commitment_task_text(parsed, decision)

    async def _remember_commitment(self, state: WorldState, parsed: Any, decision: Any, *, now: float) -> bool:
        return await subsystems_for(self).tick_schedule._remember_commitment(state, parsed, decision, now=now)

    def _clear_promise_intention(self, state: WorldState, commitment_id: int) -> dict[str, Any] | None:
        return subsystems_for(self).tick_schedule._clear_promise_intention(state, commitment_id)

    @classmethod
    def _commitment_action_evidence(cls, state: WorldState, actions: Any) -> str:
        return TickScheduleSubsystem._commitment_action_evidence.__func__(cls, state, actions)

    async def _close_done_commitments(self, state: WorldState, actions: Any) -> None:
        return await subsystems_for(self).tick_schedule._close_done_commitments(state, actions)

    async def sweep_commitments(self, *, now: float=0.0) -> list[dict[str, Any]]:
        return await subsystems_for(self).tick_schedule.sweep_commitments(now=now)

    async def _tick_session(self, session_id: str) -> TickOutcome | None:
        return await subsystems_for(self).tick_schedule._tick_session(session_id)

    async def _tick_continuous(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome) -> None:
        return await subsystems_for(self).tick_schedule._tick_continuous(state, node, outcome)

    def _elapsed_ticks_by_wall_clock(self, action: Mapping[str, Any]) -> int:
        return subsystems_for(self).tick_schedule._elapsed_ticks_by_wall_clock(action)

    def _action_real_minutes(self, action: Mapping[str, Any]) -> float:
        return subsystems_for(self).tick_schedule._action_real_minutes(action)

    def _drop_sleep_pressure(self, state: WorldState, minutes: float) -> None:
        return subsystems_for(self).tick_schedule._drop_sleep_pressure(state, minutes)

    async def _start_live_call(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, definition: ActionDef, action: PlannedAction, payload: dict[str, Any]) -> None:
        return await subsystems_for(self).tick_schedule._start_live_call(state, node, outcome, definition, action, payload)

    def _ledger_ms(self) -> int:
        return subsystems_for(self).tick_schedule._ledger_ms()

    def _new_action_id(self, started_ms: int) -> str:
        return subsystems_for(self).tick_schedule._new_action_id(started_ms)

    @staticmethod
    def _action_is_ledgered(action: Any) -> bool:
        return TickScheduleSubsystem._action_is_ledgered(action)

    @staticmethod
    def _action_terminal_status(action: dict[str, Any]) -> tuple[ToolStatus, str]:
        return TickScheduleSubsystem._action_terminal_status(action)

    def _ledger_payload(self, action: dict[str, Any], status: ToolStatus, *, reason: str='', ended_ms: int | None=None) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule._ledger_payload(action, status, reason=reason, ended_ms=ended_ms)

    def start_action_ledger(self, action: dict[str, Any]) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule.start_action_ledger(action)

    def _new_tool_call_id(self, started_ms: int) -> str:
        return subsystems_for(self).tick_schedule._new_tool_call_id(started_ms)

    def _tool_result_envelope(self, *, tool_call_id: str, tool: str, action: str, target: str='', result: ToolCallResult | None=None, error: str='', text: str='', started_at: float=0.0, finished_at: float=0.0, task_id: str='', budget_free: bool=False) -> ToolResult:
        return subsystems_for(self).tick_schedule._tool_result_envelope(tool_call_id=tool_call_id, tool=tool, action=action, target=target, result=result, error=error, text=text, started_at=started_at, finished_at=finished_at, task_id=task_id, budget_free=budget_free)

    async def _record_tool_result(self, state: WorldState, envelope: ToolResult, *, tool: str='', params: dict[str, Any] | None=None, infrastructure: bool=False) -> int:
        return await subsystems_for(self).tick_schedule._record_tool_result(state, envelope, tool=tool, params=params, infrastructure=infrastructure)

    async def finish_action_ledger(self, state: WorldState, action: dict[str, Any] | None, *, status: ToolStatus | str | None=None, reason: str='', emit: bool=True, outcome: TickOutcome | None=None, silent: bool=False) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule.finish_action_ledger(state, action, status=status, reason=reason, emit=emit, outcome=outcome, silent=silent)

    async def _end_current_action(self, state: WorldState, *, status: ToolStatus | str=ToolStatus.FAILED, reason: str='', outcome: TickOutcome | None=None, silent: bool=True) -> dict[str, Any] | None:
        return await subsystems_for(self).tick_schedule._end_current_action(state, status=status, reason=reason, outcome=outcome, silent=silent)

    async def _finish_action(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, action: dict[str, Any], *, depth: int=0) -> None:
        return await subsystems_for(self).tick_schedule._finish_action(state, node, outcome, action, depth=depth)

    async def _remember_external_state(self, state: WorldState, definition: ActionDef | None, action: dict[str, Any], outcome: TickOutcome | None=None) -> bool:
        return await subsystems_for(self).tick_schedule._remember_external_state(state, definition, action, outcome)

    async def _summarize_state_text(self, state: WorldState, definition: ActionDef, raw: str) -> str:
        return await subsystems_for(self).tick_schedule._summarize_state_text(state, definition, raw)

    async def _run_linked_schedule(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, definition: ActionDef, *, depth: int) -> None:
        return await subsystems_for(self).tick_schedule._run_linked_schedule(state, node, outcome, definition, depth=depth)

    def _remember_action(self, state: WorldState, definition: ActionDef, action: dict[str, Any]) -> None:
        return subsystems_for(self).tick_schedule._remember_action(state, definition, action)

    async def _autonomous_system_prompt(self, state: WorldState, *, home: str, say_limit: int, style_text: str, blocked_actions: set[str], persona_text: str, extra_notes: list[str] | None=None) -> str:
        return await subsystems_for(self).tick_schedule._autonomous_system_prompt(state, home=home, say_limit=say_limit, style_text=style_text, blocked_actions=blocked_actions, persona_text=persona_text, extra_notes=extra_notes)

    async def _report_trouble(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, *, what: str, detail: str) -> None:
        return await subsystems_for(self).tick_schedule._report_trouble(state, node, outcome, what=what, detail=detail)

    async def _llm_followup(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, hint: str, tool_result: str, image_urls: list[str] | None=None, *, depth: int=1, after_search: bool=False, definition: Any=None, claim: ShareClaim | None=None, source_id: str='', revision: int=0, execution_id: str='', pin_home: bool=False, agent_review: bool=False, agent_followups_left: int=0) -> None:
        return await subsystems_for(self).tick_schedule._llm_followup(state, node, outcome, hint, tool_result, image_urls, depth=depth, after_search=after_search, definition=definition, claim=claim, source_id=source_id, revision=revision, execution_id=execution_id, pin_home=pin_home, agent_review=agent_review, agent_followups_left=agent_followups_left)

    def _note_action_state_slot(self, state: WorldState, definition: Any, said: list[str]) -> bool:
        return subsystems_for(self).tick_schedule._note_action_state_slot(state, definition, said)

    def _serial_definition(self, slot: str) -> Any:
        return subsystems_for(self).tick_schedule._serial_definition(slot)

    def _serial_ttl(self, definition: Any) -> int:
        return subsystems_for(self).tick_schedule._serial_ttl(definition)

    def _serial_label(self, definition: Any) -> str:
        return subsystems_for(self).tick_schedule._serial_label(definition)

    def _serial_record(self, state: WorldState, slot: str) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule._serial_record(state, slot)

    def _serial_payload(self, record: dict[str, Any], *, now: float, ttl: int) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule._serial_payload(record, now=now, ttl=ttl)

    async def _upgrade_serial_slots(self, state: WorldState, outcome: TickOutcome | None=None) -> int:
        return await subsystems_for(self).tick_schedule._upgrade_serial_slots(state, outcome)

    async def _advance_serial_action(self, state: WorldState, definition: Any, action: dict[str, Any], outcome: TickOutcome | None=None) -> None:
        return await subsystems_for(self).tick_schedule._advance_serial_action(state, definition, action, outcome)

    def _followup_actions(self, actions: list[Any], *, depth: int, after_search: bool, allow_agent_followup: bool=False) -> tuple[list[Any], list[str]]:
        return subsystems_for(self).tick_schedule._followup_actions(actions, depth=depth, after_search=after_search, allow_agent_followup=allow_agent_followup)

    async def _tick_plan(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, *, depth: int, allow_drowsy: bool=False) -> None:
        return await subsystems_for(self).tick_schedule._tick_plan(state, node, outcome, depth=depth, allow_drowsy=allow_drowsy)

    async def maybe_decide(self, session_id: str, *, force: bool=False) -> TickOutcome | None:
        return await subsystems_for(self).tick_schedule.maybe_decide(session_id, force=force)

    def _idle_reason(self, outcome: TickOutcome) -> str:
        return subsystems_for(self).tick_schedule._idle_reason(outcome)

    async def _decide_normally(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, session_id: str) -> None:
        return await subsystems_for(self).tick_schedule._decide_normally(state, node, outcome, session_id)

    async def _commit_plan(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, plan: dict[str, Any], session_id: str) -> None:
        return await subsystems_for(self).tick_schedule._commit_plan(state, node, outcome, plan, session_id)

    async def _idle_during_cooldown(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, session_id: str) -> bool:
        return await subsystems_for(self).tick_schedule._idle_during_cooldown(state, node, outcome, session_id)

    def _destination_options(self, state: WorldState, kind: str) -> list[dict[str, str]]:
        return subsystems_for(self).tick_schedule._destination_options(state, kind)

    async def _resolve_llm_destination(self, state: WorldState, plan: dict[str, Any], outcome: TickOutcome) -> dict[str, Any]:
        return await subsystems_for(self).tick_schedule._resolve_llm_destination(state, plan, outcome)

    @staticmethod
    def _pick_destination_from_reply(reply: str, options: list[dict[str, str]]) -> dict[str, str] | None:
        return TickScheduleSubsystem._pick_destination_from_reply(reply, options)

    def action_selection_enabled(self) -> bool:
        return subsystems_for(self).tick_schedule.action_selection_enabled()

    def _selection_seed(self, state: WorldState) -> int:
        return subsystems_for(self).tick_schedule._selection_seed(state)

    def _selection_reachable(self, node_id: str) -> dict[str, int]:
        return subsystems_for(self).tick_schedule._selection_reachable(node_id)

    def _selection_quota_used(self, state: WorldState) -> dict[str, dict[str, int]]:
        return subsystems_for(self).tick_schedule._selection_quota_used(state)

    def _selection_facts(self, state: WorldState, session_id: str, *, gate: str='') -> dict[str, Any]:
        return subsystems_for(self).tick_schedule._selection_facts(state, session_id, gate=gate)

    def _selection_todo(self, state: WorldState, candidate: Any) -> float:
        return subsystems_for(self).tick_schedule._selection_todo(state, candidate)

    def _selection_freshness(self, state: WorldState, action_id: str) -> float:
        return subsystems_for(self).tick_schedule._selection_freshness(state, action_id)

    def _command_quiet_seconds(self) -> float:
        return subsystems_for(self).tick_schedule._command_quiet_seconds()

    def _command_quiet_text(self) -> str:
        return subsystems_for(self).tick_schedule._command_quiet_text()

    def _selection_recent_command(self, state: WorldState) -> str:
        return subsystems_for(self).tick_schedule._selection_recent_command(state)

    def _selection_mood(self, state: WorldState, purpose: str, branches: Mapping[str, float]) -> float:
        return subsystems_for(self).tick_schedule._selection_mood(state, purpose, branches)

    def _selection_soft(self, state: WorldState, candidate: Any, *, branches: Mapping[str, float] | None=None) -> dict[str, float]:
        return subsystems_for(self).tick_schedule._selection_soft(state, candidate, branches=branches)

    def _selection_steps(self, state: WorldState, candidate: Any) -> list[dict[str, Any]]:
        return subsystems_for(self).tick_schedule._selection_steps(state, candidate)

    def _selection_refine_hint(self, candidate: Any) -> str:
        return subsystems_for(self).tick_schedule._selection_refine_hint(candidate)

    def _refine_keeps_direction(self, plan: Mapping[str, Any], candidate: Any) -> bool:
        return subsystems_for(self).tick_schedule._refine_keeps_direction(plan, candidate)

    def _selection_candidates(self, state: WorldState, session_id: str, *, gate: str='', near_radius: float=2.0, expand_limit: int=3) -> tuple[dict[str, Any], list[Any]]:
        return subsystems_for(self).tick_schedule._selection_candidates(state, session_id, gate=gate, near_radius=near_radius, expand_limit=expand_limit)

    def _idle_online_settings(self) -> tuple[bool, float, float]:
        return subsystems_for(self).tick_schedule._idle_online_settings()

    def _idle_online_ready(self, state: WorldState) -> bool:
        return subsystems_for(self).tick_schedule._idle_online_ready(state)

    def _idle_last_used(self, session_id: str) -> dict[str, float]:
        return subsystems_for(self).tick_schedule._idle_last_used(session_id)

    def _idle_note_pick(self, session_id: str, action_id: str, now: float) -> None:
        return subsystems_for(self).tick_schedule._idle_note_pick(session_id, action_id, now)

    def _idle_declarations(self, eligible: list[Any]) -> dict[str, Any]:
        return subsystems_for(self).tick_schedule._idle_declarations(eligible)

    async def _idle_skip(self, state: WorldState, session_id: str, reason: str, *, candidates: int=0) -> None:
        return await subsystems_for(self).tick_schedule._idle_skip(state, session_id, reason, candidates=candidates)

    async def _idle_online_plan(self, state: WorldState, node: NodeDef | None, session_id: str, *, gate: str='') -> tuple[dict[str, Any] | None, Any]:
        return await subsystems_for(self).tick_schedule._idle_online_plan(state, node, session_id, gate=gate)

    async def _layered_action_plan(self, state: WorldState, node: NodeDef | None, session_id: str, *, gate: str='') -> tuple[dict[str, Any] | None, Any]:
        return await subsystems_for(self).tick_schedule._layered_action_plan(state, node, session_id, gate=gate)

    async def _apply_plan(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, plan: dict[str, Any], *, preserve_drowsy: bool = False) -> None:
        return await subsystems_for(self).tick_schedule._apply_plan(state, node, outcome, plan, preserve_drowsy=preserve_drowsy)

    async def decide_after_arrival(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome) -> None:
        return await subsystems_for(self).tick_schedule.decide_after_arrival(state, node, outcome)

    async def _ask_llm_for_plan(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, *, force: bool=False, hint: str='', with_extension: bool=True) -> dict[str, Any] | None:
        return await subsystems_for(self).tick_schedule._ask_llm_for_plan(state, node, outcome, force=force, hint=hint, with_extension=with_extension)

    @staticmethod
    def _speech_opener(text: str) -> str:
        return TickScheduleSubsystem._speech_opener(text)

    def _recent_openers(self, state: WorldState, *, window: float=1800.0) -> set[str]:
        return subsystems_for(self).tick_schedule._recent_openers(state, window=window)

    def _with_scene(self, prompt: str, block: str='') -> str:
        return subsystems_for(self).tick_schedule._with_scene(prompt, block)

    def _speech_situation(self, state: WorldState, node: NodeDef | None) -> str:
        return subsystems_for(self).tick_schedule._speech_situation(state, node)

    async def _autonomous_line(self, state: WorldState, node: NodeDef | None, action: PlannedAction, outcome: TickOutcome) -> list[str]:
        return await subsystems_for(self).tick_schedule._autonomous_line(state, node, action, outcome)

    def _available_action_ids(self, node_id: str) -> set[str]:
        return subsystems_for(self).action_agent._available_action_ids(node_id)

    def _usable_action_ids(self, state: WorldState, node_id: str) -> set[str]:
        return subsystems_for(self).action_agent._usable_action_ids(state, node_id)

    def _action_usable_now(self, action: Any) -> bool:
        return subsystems_for(self).action_agent._action_usable_now(action)

    def _nearest_node_with_action(self, node_id: str, definition: ActionDef) -> str:
        return subsystems_for(self).action_agent._nearest_node_with_action(node_id, definition)

    def _parseable_action_ids(self, node_id: str, *, blocked: set[str] | None=None) -> set[str]:
        return subsystems_for(self).action_agent._parseable_action_ids(node_id, blocked=blocked)

    @staticmethod
    def _plan_has_pending_step(state: WorldState) -> bool:
        return ActionAgentSubsystem._plan_has_pending_step(state)

    def _step_to_action(self, step: dict[str, Any]) -> PlannedAction:
        return subsystems_for(self).action_agent._step_to_action(step)

    def _speech_target(self, state: WorldState, action: PlannedAction, outcome: TickOutcome) -> str | None:
        return subsystems_for(self).action_agent._speech_target(state, action, outcome)

    def _plan_target(self, state: WorldState, outcome: TickOutcome, plan: dict[str, Any], *, fallback: str) -> str:
        return subsystems_for(self).action_agent._plan_target(state, outcome, plan, fallback=fallback)

    def _freeze_plan_target(self, state: WorldState, outcome: TickOutcome, plan: dict[str, Any], *, fallback: str) -> str:
        return subsystems_for(self).action_agent._freeze_plan_target(state, outcome, plan, fallback=fallback)

    def talking_session(self, state: WorldState) -> str:
        return subsystems_for(self).action_agent.talking_session(state)

    def _plan_home_for(self, state: WorldState, plan: dict[str, Any], fallback: str) -> str:
        return subsystems_for(self).action_agent._plan_home_for(state, plan, fallback)

    def _said_so_far(self, outcome: Any) -> list[str]:
        return subsystems_for(self).action_agent._said_so_far(outcome)

    def _speech_places(self, state: WorldState) -> list[tuple[str, str]]:
        return subsystems_for(self).action_agent._speech_places(state)

    def _plan_may_speak(self, state: WorldState, plan: dict[str, Any]) -> bool:
        return subsystems_for(self).action_agent._plan_may_speak(state, plan)

    async def _plan_home_offer(self, state: WorldState, outcome: TickOutcome, plan: dict[str, Any], *, fallback: str) -> str:
        return await subsystems_for(self).action_agent._plan_home_offer(state, outcome, plan, fallback=fallback)

    def _step_payload(self, item: PlannedAction, session: str='', kind: str='') -> dict[str, Any]:
        return subsystems_for(self).action_agent._step_payload(item, session, kind)

    @staticmethod
    def _plan_remaining_steps(plan: dict[str, Any] | None, *, skip_current: bool=False, after: int | None=None) -> list[dict[str, Any]]:
        return ActionAgentSubsystem._plan_remaining_steps(plan, skip_current=skip_current, after=after)

    def _running_plan_index(self, state: WorldState, plan: dict[str, Any] | None) -> int | None:
        return subsystems_for(self).action_agent._running_plan_index(state, plan)

    def _plan_queue_anchor(self, state: WorldState, plan: dict[str, Any]) -> int:
        return subsystems_for(self).action_agent._plan_queue_anchor(state, plan)

    def _queue_steps(self, state: WorldState, outcome: TickOutcome, rest: list[PlannedAction], carried: list[dict[str, Any]], *, kind: str, note: str) -> None:
        return subsystems_for(self).action_agent._queue_steps(state, outcome, rest, carried, kind=kind, note=note)

    def _dedupe_queued_steps(self, steps: list[dict[str, Any]], existing: list[dict[str, Any]] | None=None) -> tuple[list[dict[str, Any]], int]:
        return subsystems_for(self).action_agent._dedupe_queued_steps(steps, existing)

    async def _execute_actions(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, actions: list[PlannedAction], *, depth: int, autonomous: bool, from_plan: bool=False, allow_remote_travel: bool=True, from_schedule: bool=False, skip_drowsy: bool=False, trusted_internal: bool=False) -> bool:
        return await subsystems_for(self).action_agent._execute_actions(state, node, outcome, actions, depth=depth, autonomous=autonomous, from_plan=from_plan, allow_remote_travel=allow_remote_travel, from_schedule=from_schedule, skip_drowsy=skip_drowsy, trusted_internal=trusted_internal)

    async def _run_action_batch(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, actions: list[PlannedAction], *, depth: int, autonomous: bool, from_plan: bool=False, allow_remote_travel: bool=True, from_schedule: bool=False, skip_drowsy: bool=False) -> bool:
        return await subsystems_for(self).action_agent._run_action_batch(state, node, outcome, actions, depth=depth, autonomous=autonomous, from_plan=from_plan, allow_remote_travel=allow_remote_travel, from_schedule=from_schedule, skip_drowsy=skip_drowsy)

    @staticmethod
    def _is_slow_action(definition: ActionDef) -> bool:
        return ActionAgentSubsystem._is_slow_action(definition)

    @staticmethod
    def _says_before_agent_task(actions: list[PlannedAction]) -> list[PlannedAction]:
        return ActionAgentSubsystem._says_before_agent_task(actions)

    def _quote_message_for(self, state: WorldState, wanted: str, session_id: str='', quote_index: Mapping[str, str] | None=None, decision_id: str='') -> str:
        return subsystems_for(self).action_agent._quote_message_for(state, wanted, session_id, quote_index, decision_id)

    async def _flush_say(self, outcome: TickOutcome) -> None:
        return await subsystems_for(self).action_agent._flush_say(outcome)

    async def _travel_then_continue(self, state: WorldState, outcome: TickOutcome, definition: ActionDef, target_node: str, pending: list[PlannedAction], *, carried: list[dict[str, Any]] | None=None) -> None:
        return await subsystems_for(self).action_agent._travel_then_continue(state, outcome, definition, target_node, pending, carried=carried)

    def _node_name(self, node_id: str) -> str:
        return subsystems_for(self).action_agent._node_name(node_id)

    def _check_preconditions(self, state: WorldState, definition: ActionDef) -> tuple[bool, str]:
        return subsystems_for(self).action_agent._check_preconditions(state, definition)

    def _tool_exists(self, name: str) -> bool:
        return subsystems_for(self).action_agent._tool_exists(name)

    def _tool_breaker(self, name: str) -> dict[str, Any]:
        return subsystems_for(self).action_agent._tool_breaker(name)

    def tool_unavailable_reason(self, name: str) -> str:
        return subsystems_for(self).action_agent.tool_unavailable_reason(name)

    def tool_breaker_state(self) -> list[dict[str, Any]]:
        return subsystems_for(self).action_agent.tool_breaker_state()

    def reset_tool_breakers(self, name: str='') -> int:
        return subsystems_for(self).action_agent.reset_tool_breakers(name)

    def note_tool_result(self, name: str, *, ok: bool, error: str='') -> None:
        return subsystems_for(self).action_agent.note_tool_result(name, ok=ok, error=error)

    def _tool_infra_key(self, state: WorldState, action_id: str, tool: str) -> str:
        return subsystems_for(self).action_agent._tool_infra_key(state, action_id, tool)

    def tool_infrastructure_blocked(self, state: WorldState, action_id: str, tool: str) -> str:
        return subsystems_for(self).action_agent.tool_infrastructure_blocked(state, action_id, tool)

    async def note_tool_infrastructure(self, state: WorldState, action_id: str, tool: str, reason: str='') -> bool:
        return await subsystems_for(self).action_agent.note_tool_infrastructure(state, action_id, tool, reason)

    def clear_tool_infrastructure(self, state: WorldState, action_id: str, tool: str) -> None:
        return subsystems_for(self).action_agent.clear_tool_infrastructure(state, action_id, tool)

    async def _log_tool_unavailable(self, state: WorldState, action_id: str, tool: str, reason: str='', *, breaker: bool=False) -> bool:
        return await subsystems_for(self).action_agent._log_tool_unavailable(state, action_id, tool, reason, breaker=breaker)

    def _tool_hint(self, limit: int=8) -> str:
        return subsystems_for(self).action_agent._tool_hint(limit)

    def resolve_tool(self, action_id: str, node_id: str='', tool_name: str='') -> str:
        return subsystems_for(self).action_agent.resolve_tool(action_id, node_id, tool_name)

    def resolve_tool_prefix(self, tool_name: str) -> str:
        return subsystems_for(self).action_agent.resolve_tool_prefix(tool_name)

    def global_search_tools(self, definition: ActionDef | None=None, node_id: str='') -> list[str]:
        return subsystems_for(self).action_agent.global_search_tools(definition, node_id)

    def resolve_tools(self, definition: ActionDef, node_id: str='') -> list[str]:
        return subsystems_for(self).action_agent.resolve_tools(definition, node_id)

    async def fill_tool_params(self, state: WorldState, definition: ActionDef, action: PlannedAction, *, tool_name: str='', params: dict[str, Any] | None=None, previous_results: str='', error_hint: str='', extra_rules: str='') -> tuple[dict[str, Any], str]:
        return await subsystems_for(self).action_agent.fill_tool_params(state, definition, action, tool_name=tool_name, params=params, previous_results=previous_results, error_hint=error_hint, extra_rules=extra_rules)

    async def _ask_helper(self, session_id: str, system_prompt: str, prompt: str) -> str | None:
        return await subsystems_for(self).action_agent._ask_helper(session_id, system_prompt, prompt)

    async def _ask_judge(self, session_id: str, system_prompt: str, prompt: str) -> str | None:
        return await subsystems_for(self).action_agent._ask_judge(session_id, system_prompt, prompt)

    async def _bounded_text(self, awaitable: Any, timeout: float, what: str) -> str | None:
        return await subsystems_for(self).action_agent._bounded_text(awaitable, timeout, what)

    async def _ask_event(self, session_id: str, system_prompt: str, prompt: str) -> str | None:
        return await subsystems_for(self).action_agent._ask_event(session_id, system_prompt, prompt)

    async def _ask_consolidate(self, session_id: str, system_prompt: str, prompt: str) -> str | None:
        return await subsystems_for(self).action_agent._ask_consolidate(session_id, system_prompt, prompt)

    def _tool_param_allowed(self, state: WorldState) -> bool:
        return subsystems_for(self).action_agent._tool_param_allowed(state)

    @staticmethod
    def _count_tool_param(state: WorldState) -> None:
        return ActionAgentSubsystem._count_tool_param(state)

    @staticmethod
    def _act_get(action: Any, key: str, default: Any=None) -> Any:
        return ActionAgentSubsystem._act_get(action, key, default)

    @staticmethod
    def _act_set(action: Any, key: str, value: Any) -> None:
        return ActionAgentSubsystem._act_set(action, key, value)

    async def _prepare_tool_action(self, state: WorldState, definition: ActionDef, action: Any, outcome: TickOutcome) -> bool:
        return await subsystems_for(self).action_agent._prepare_tool_action(state, definition, action, outcome)

    async def _run_command_action(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, definition: ActionDef, action: PlannedAction, event: Any=None, *, out: dict[str, Any] | None=None, speak: bool=True, cached: dict[str, Any] | None=None, remember: dict[str, Any] | None=None) -> None:
        return await subsystems_for(self).action_agent._run_command_action(state, node, outcome, definition, action, event, out=out, speak=speak, cached=cached, remember=remember)

    async def _compose_command(self, state: WorldState, definition: ActionDef, command: str, intent: str) -> str:
        return await subsystems_for(self).action_agent._compose_command(state, definition, command, intent)

    @staticmethod
    def _fit_command(base: str, text: str) -> str:
        return ActionAgentSubsystem._fit_command(base, text)

    def _compose_state_text(self, state: WorldState) -> str:
        return subsystems_for(self).action_agent._compose_state_text(state)

    def schedule_text(self) -> str:
        return subsystems_for(self).action_agent.schedule_text()

    async def _record_schedule_edit(self, *, op: str, ok: bool, note: str, session_id: str='', item: dict[str, Any] | None=None) -> None:
        return await subsystems_for(self).action_agent._record_schedule_edit(op=op, ok=ok, note=note, session_id=session_id, item=item)

    async def schedule_add(self, payload: dict[str, Any], *, session_id: str='', record: bool=True) -> tuple[bool, str]:
        return await subsystems_for(self).action_agent.schedule_add(payload, session_id=session_id, record=record)

    async def _schedule_add_inner(self, payload: dict[str, Any], *, session_id: str='') -> tuple[bool, str, dict[str, Any] | None]:
        return await subsystems_for(self).action_agent._schedule_add_inner(payload, session_id=session_id)

    def _drop_schedule(self, schedule_id: str) -> bool:
        return subsystems_for(self).action_agent._drop_schedule(schedule_id)

    def _prune_once_schedules(self, day_key: str) -> None:
        return subsystems_for(self).action_agent._prune_once_schedules(day_key)

    async def schedule_remove(self, selector: dict[str, Any], *, session_id: str='', record: bool=True) -> tuple[bool, str]:
        return await subsystems_for(self).action_agent.schedule_remove(selector, session_id=session_id, record=record)

    async def _schedule_remove_inner(self, selector: dict[str, Any]) -> tuple[bool, str, dict[str, Any] | None]:
        return await subsystems_for(self).action_agent._schedule_remove_inner(selector)

    async def _run_schedule_action(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, definition: ActionDef, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_schedule_action(state, node, outcome, definition, action)

    @staticmethod
    def _param_lines(value: Any) -> list[str]:
        return ActionAgentSubsystem._param_lines(value)

    def _when_payload(self, target: datetime, base: datetime, *, recurring: bool) -> dict[str, Any]:
        return subsystems_for(self).action_agent._when_payload(target, base, recurring=recurring)

    def _parse_when_text(self, text: str, *, now: datetime | None=None) -> dict[str, Any] | None:
        return subsystems_for(self).action_agent._parse_when_text(text, now=now)

    def _schedule_from_action(self, action: PlannedAction, intent: str) -> dict[str, Any] | None:
        return subsystems_for(self).action_agent._schedule_from_action(action, intent)

    async def _parse_schedule_intent(self, state: WorldState, op: str, intent: str) -> dict[str, Any]:
        return await subsystems_for(self).action_agent._parse_schedule_intent(state, op, intent)

    async def _run_recall(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_recall(state, node, outcome, action)

    async def _run_lookup_history(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_lookup_history(state, node, outcome, action)

    def _meme_action_ids(self, blocked: set[str] | None=None) -> set[str]:
        return subsystems_for(self).action_agent._meme_action_ids(blocked)

    def _meme_prompt_action_ids(self, blocked: set[str] | None=None) -> set[str]:
        return subsystems_for(self).action_agent._meme_prompt_action_ids(blocked)

    def agent_config(self) -> Any:
        return subsystems_for(self).action_agent.agent_config()

    def agent_action_enabled(self) -> bool:
        return subsystems_for(self).action_agent.agent_action_enabled()

    def agent_switches(self) -> dict[str, Any]:
        return subsystems_for(self).action_agent.agent_switches()

    def _agent_research_enabled(self) -> bool:
        return subsystems_for(self).action_agent._agent_research_enabled()

    def agent_allowed_tools(self) -> dict[str, str]:
        return subsystems_for(self).action_agent.agent_allowed_tools()

    def _declared_tools(self) -> list[str]:
        return subsystems_for(self).action_agent._declared_tools()

    def _agent_action_ids(self, blocked: set[str] | None=None) -> set[str]:
        return subsystems_for(self).action_agent._agent_action_ids(blocked)

    def _agent_prompt_action_ids(self, blocked: set[str] | None=None) -> set[str]:
        return subsystems_for(self).action_agent._agent_prompt_action_ids(blocked)

    def _agent_collab_action_ids(self, blocked: set[str] | None=None) -> set[str]:
        return subsystems_for(self).action_agent._agent_collab_action_ids(blocked)

    def agent_capability_summary(self) -> str:
        return subsystems_for(self).action_agent.agent_capability_summary()

    def _switch_is_on(self, value: Any) -> bool:
        return subsystems_for(self).action_agent._switch_is_on(value)

    def _inspect_capability_enabled(self) -> bool:
        return subsystems_for(self).action_agent._inspect_capability_enabled()

    def _inspect_action_ids(self, blocked: set[str] | None=None) -> set[str]:
        return subsystems_for(self).action_agent._inspect_action_ids(blocked)

    def _inspect_prompt_action_ids(self, blocked: set[str] | None=None) -> set[str]:
        return subsystems_for(self).action_agent._inspect_prompt_action_ids(blocked)

    def action_registry_view(self) -> ActionRegistry | None:
        return subsystems_for(self).action_agent.action_registry_view()

    def _capability_views(self, registry: ActionRegistry) -> list[Any]:
        return subsystems_for(self).action_agent._capability_views(registry)

    def _host_tool_status(self) -> tuple[dict[str, str], str]:
        return subsystems_for(self).action_agent._host_tool_status()

    def _capability_dependency_text(self, definition: Any, node_id: str, *, tool_names: dict[str, str] | None=None, tool_status: str='unknown') -> str:
        return subsystems_for(self).action_agent._capability_dependency_text(definition, node_id, tool_names=tool_names, tool_status=tool_status)

    def _capability_index_rows(self, state: WorldState, node: NodeDef | None, hidden: set[str] | None=None) -> tuple[list[tuple[str, str]], list[tuple[str, str]], dict[str, Any]]:
        return subsystems_for(self).action_agent._capability_index_rows(state, node, hidden)

    @staticmethod
    def _capability_conflict_lines(registry: ActionRegistry) -> list[str]:
        return ActionAgentSubsystem._capability_conflict_lines(registry)

    @staticmethod
    def _capability_line(view: Any, definition: Any) -> str:
        return ActionAgentSubsystem._capability_line(view, definition)

    def _capability_agent_block(self, hidden: set[str] | None=None) -> str:
        return subsystems_for(self).action_agent._capability_agent_block(hidden)

    def capability_index_render(self, state: WorldState, node: NodeDef | None=None, hidden: set[str] | None=None) -> CapabilityIndex:
        return subsystems_for(self).action_agent.capability_index_render(state, node, hidden)

    def action_purposes_map(self) -> dict[str, dict[str, Any]]:
        return subsystems_for(self).action_agent.action_purposes_map()

    def _purpose_of_id(self, action_id: Any) -> str:
        return subsystems_for(self).action_agent._purpose_of_id(action_id)

    def capability_index_debug(self) -> dict[str, Any]:
        return subsystems_for(self).action_agent.capability_index_debug()

    def _live_definition(self, action_id: Any) -> Any:
        return subsystems_for(self).action_agent._live_definition(action_id)

    def inspect_capability(self, action_id: Any, *, node_id: str='') -> dict[str, Any]:
        return subsystems_for(self).action_agent.inspect_capability(action_id, node_id=node_id)

    def _capability_availability_text(self, definition: Any, node_id: str) -> str:
        return subsystems_for(self).action_agent._capability_availability_text(definition, node_id)

    @staticmethod
    def _capability_params_text(definition: Any) -> str:
        return ActionAgentSubsystem._capability_params_text(definition)

    def agent_task_busy(self, session_id: str) -> bool:
        return subsystems_for(self).action_agent.agent_task_busy(session_id)

    def agent_task_id(self, session_id: str) -> str:
        return subsystems_for(self).action_agent.agent_task_id(session_id)

    def agent_task_control(self, session_id: str) -> dict[str, Any]:
        return subsystems_for(self).action_agent.agent_task_control(session_id)

    def request_agent_task_control(self, session_id: str, *, cancel: bool=False, amend: str='') -> dict[str, Any]:
        return subsystems_for(self).action_agent.request_agent_task_control(session_id, cancel=cancel, amend=amend)

    def agent_artifact_base(self) -> Path:
        return subsystems_for(self).action_agent.agent_artifact_base()

    def _agent_number(self, name: str, default: Any, cast: Any=None) -> Any:
        return subsystems_for(self).action_agent._agent_number(name, default, cast)

    def _meme_store_or_none(self) -> MemeStore | None:
        return subsystems_for(self).action_agent._meme_store_or_none()

    async def _run_collect_meme(self, state: WorldState, outcome: TickOutcome, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_collect_meme(state, outcome, action)

    async def _meme_presets(self, state: WorldState, ctx: Any, *, budget: float=0.5) -> list[dict[str, Any]]:
        return await subsystems_for(self).action_agent._meme_presets(state, ctx, budget=budget)

    async def _meme_semantic_channel(self, intent: str) -> Any:
        return await subsystems_for(self).action_agent._meme_semantic_channel(intent)

    async def _run_find_meme(self, state: WorldState, outcome: TickOutcome, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_find_meme(state, outcome, action)

    def _auto_pick_meme(self, outcome: TickOutcome) -> dict[str, Any]:
        return subsystems_for(self).action_agent._auto_pick_meme(outcome)

    def _resolve_meme_id(self, raw: Any, outcome: TickOutcome) -> str:
        return subsystems_for(self).action_agent._resolve_meme_id(raw, outcome)

    async def _run_send_meme(self, state: WorldState, outcome: TickOutcome, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_send_meme(state, outcome, action)

    async def _meme_deliver(self, store: MemeStore, state: WorldState, outcome: TickOutcome, view: Mapping[str, Any], *, target: str) -> tuple[str, str, bool, dict[str, Any]]:
        return await subsystems_for(self).action_agent._meme_deliver(store, state, outcome, view, target=target)

    async def _meme_record_usage(self, store: MemeStore, entry_id: Any, *, kind: Any, session_id: Any='', phase_id: Any='', outcome: Any='', reason: Any='', detail: Mapping[str, Any] | None=None) -> int:
        return await subsystems_for(self).action_agent._meme_record_usage(store, entry_id, kind=kind, session_id=session_id, phase_id=phase_id, outcome=outcome, reason=reason, detail=detail)

    async def _meme_index_step(self, *, limit: int=2) -> dict[str, Any]:
        return await subsystems_for(self).action_agent._meme_index_step(limit=limit)

    async def _meme_daily_maintenance(self) -> dict[str, int]:
        return await subsystems_for(self).action_agent._meme_daily_maintenance()

    def _meme_day_start(self, now: Any=None) -> float:
        return subsystems_for(self).action_agent._meme_day_start(now)

    async def _maybe_continue_meme(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome) -> bool:
        return await subsystems_for(self).action_agent._maybe_continue_meme(state, node, outcome)

    async def _candidate_preview_sheet(self, store: MemeStore, candidates: list[dict[str, Any]]) -> tuple[Any, list[dict[str, Any]]]:
        return await subsystems_for(self).action_agent._candidate_preview_sheet(store, candidates)

    async def _meme_search_followup(self, store: MemeStore, outcome: TickOutcome, candidates: list[dict[str, Any]]) -> tuple[str, str, list[str]]:
        return await subsystems_for(self).action_agent._meme_search_followup(store, outcome, candidates)

    def _meme_send_followup(self, pending_send: list[dict[str, Any]]) -> tuple[str, str, list[str]]:
        return subsystems_for(self).action_agent._meme_send_followup(pending_send)

    async def _run_remember(self, state: WorldState, outcome: TickOutcome, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_remember(state, outcome, action)

    @staticmethod
    def _echo_into(outcome: TickOutcome, state: WorldState) -> TickOutcome:
        return ActionAgentSubsystem._echo_into(outcome, state)

    async def _parse_recall_query(self, state: WorldState, intent: str, target_node: str='') -> dict[str, Any]:
        return await subsystems_for(self).action_agent._parse_recall_query(state, intent, target_node)

    def _match_node(self, text: str) -> str:
        return subsystems_for(self).action_agent._match_node(text)

    def _match_zone(self, text: str) -> str:
        return subsystems_for(self).action_agent._match_zone(text)

    def _match_node_in_text(self, text: str) -> str:
        return subsystems_for(self).action_agent._match_node_in_text(text)

    def _match_zone_in_text(self, text: str) -> str:
        return subsystems_for(self).action_agent._match_zone_in_text(text)

    async def _run_tool_calls(self, state: WorldState, definition: ActionDef, action: dict[str, Any], *, outcome: TickOutcome | None=None) -> None:
        return await subsystems_for(self).action_agent._run_tool_calls(state, definition, action, outcome=outcome)

    def _action_base_params(self, definition: ActionDef, action: Any) -> dict[str, Any]:
        return subsystems_for(self).action_agent._action_base_params(definition, action)

    def search_option(self, definition: ActionDef, name: str, fallback: Any=None) -> Any:
        return subsystems_for(self).action_agent.search_option(definition, name, fallback)

    def _explicit_queries(self, definition: ActionDef, action: Any, *, limit: int=0) -> list[str]:
        return subsystems_for(self).action_agent._explicit_queries(definition, action, limit=limit)

    def _search_intent(self, action: Any) -> str:
        return subsystems_for(self).action_agent._search_intent(action)

    def _search_topic(self, definition: ActionDef, action: Any) -> str:
        return subsystems_for(self).action_agent._search_topic(definition, action)

    async def _search_intent_for(self, state: WorldState, definition: ActionDef, action: Any) -> str:
        return await subsystems_for(self).action_agent._search_intent_for(state, definition, action)

    async def _ask_search_topic(self, state: WorldState) -> str:
        return await subsystems_for(self).action_agent._ask_search_topic(state)

    def _query_param_name(self, tool: str) -> str:
        return subsystems_for(self).action_agent._query_param_name(tool)

    @staticmethod
    def _query_from_params(params: dict[str, Any]) -> str:
        return ActionAgentSubsystem._query_from_params(params)

    def _url_param_name(self, tool: str) -> str:
        return subsystems_for(self).action_agent._url_param_name(tool)

    def _reader_tools(self, definition: ActionDef, state: WorldState) -> list[str]:
        return subsystems_for(self).action_agent._reader_tools(definition, state)

    @staticmethod
    def _guess_search_depth(intent: str) -> str:
        return ActionAgentSubsystem._guess_search_depth(intent)

    @classmethod
    def _search_budget(cls, definition: ActionDef, action: dict[str, Any] | None=None, *, config: Any=None) -> tuple[int, int]:
        return ActionAgentSubsystem._search_budget.__func__(cls, definition, action, config=config)

    @staticmethod
    def _search_needs_more(items: list[Evidence]) -> bool:
        return ActionAgentSubsystem._search_needs_more(items)

    def _drop_junk_evidence(self, items: list[Evidence]) -> list[Evidence]:
        return subsystems_for(self).action_agent._drop_junk_evidence(items)

    def _evidence_published_days(self, item: Evidence) -> float | None:
        return subsystems_for(self).action_agent._evidence_published_days(item)

    def _date_age_days(self, text: str) -> float | None:
        return subsystems_for(self).action_agent._date_age_days(text)

    def _evidence_age_days(self, item: Evidence) -> float | None:
        return subsystems_for(self).action_agent._evidence_age_days(item)

    def _apply_freshness(self, items: list[Evidence], days: int, *, outcome: TickOutcome | None=None) -> list[Evidence]:
        return subsystems_for(self).action_agent._apply_freshness(items, days, outcome=outcome)

    @staticmethod
    def _search_sufficient(items: list[Evidence]) -> bool:
        return ActionAgentSubsystem._search_sufficient(items)

    async def _search_once(self, state: WorldState, definition: ActionDef, action: dict[str, Any], tool: str, query: str, base: dict[str, Any], query_key: str, *, outcome: TickOutcome | None=None, echo: bool=True, texts: list[str], items: list[Evidence], failed: list[str], images: list[str], used: list[str]) -> ToolCallResult | None:
        return await subsystems_for(self).action_agent._search_once(state, definition, action, tool, query, base, query_key, outcome=outcome, echo=echo, texts=texts, items=items, failed=failed, images=images, used=used)

    @staticmethod
    def _next_search_tool(tool: str, candidates: list[str]) -> str:
        return ActionAgentSubsystem._next_search_tool(tool, candidates)

    async def _search_batch(self, state: WorldState, definition: ActionDef, action: dict[str, Any], queries: list[str], base: dict[str, Any], query_key: str, tool: str, candidates: list[str], *, outcome: TickOutcome | None, texts: list[str], items: list[Evidence], failed: list[str], images: list[str], used: list[str], asked: list[str]) -> str:
        return await subsystems_for(self).action_agent._search_batch(state, definition, action, queries, base, query_key, tool, candidates, outcome=outcome, texts=texts, items=items, failed=failed, images=images, used=used, asked=asked)

    async def _search_continue(self, state: WorldState, outcome: TickOutcome | None, *, topic: str, asked: list[str], items: list[Evidence], limit: int=2) -> tuple[bool, list[str]]:
        return await subsystems_for(self).action_agent._search_continue(state, outcome, topic=topic, asked=asked, items=items, limit=limit)

    async def _search_gap_queries(self, state: WorldState, definition: ActionDef, action: dict[str, Any], items: list[Evidence], *, topic: str='') -> list[str]:
        return await subsystems_for(self).action_agent._search_gap_queries(state, definition, action, items, topic=topic)

    async def _read_passage(self, state: WorldState, definition: ActionDef, readers: list[str], url: str, *, outcome: TickOutcome | None=None, echo: bool=True) -> str:
        return await subsystems_for(self).action_agent._read_passage(state, definition, readers, url, outcome=outcome, echo=echo)

    async def _run_search_flow(self, state: WorldState, definition: ActionDef, action: dict[str, Any], names: list[str], *, outcome: TickOutcome | None=None) -> None:
        return await subsystems_for(self).action_agent._run_search_flow(state, definition, action, names, outcome=outcome)

    def _search_retry_queries(self, query: str, asked: list[str]) -> list[str]:
        return subsystems_for(self).action_agent._search_retry_queries(query, asked)

    async def _digest_evidence(self, state: WorldState, items: list[Evidence], *, topic: str, outcome: TickOutcome | None=None) -> str:
        return await subsystems_for(self).action_agent._digest_evidence(state, items, topic=topic, outcome=outcome)

    async def _search_answer_and_gaps(self, state: WorldState, items: list[Evidence], *, topic: str, outcome: TickOutcome | None=None) -> tuple[str, list[str], bool]:
        return await subsystems_for(self).action_agent._search_answer_and_gaps(state, items, topic=topic, outcome=outcome)

    async def _store_search_evidence(self, state: WorldState, definition: ActionDef, action: dict[str, Any], items: list[Evidence], queries: list[str], *, outcome: TickOutcome | None=None) -> None:
        return await subsystems_for(self).action_agent._store_search_evidence(state, definition, action, items, queries, outcome=outcome)

    @staticmethod
    def _search_evidence_text(definition: ActionDef | None, action: dict[str, Any]) -> str:
        return ActionAgentSubsystem._search_evidence_text(definition, action)

    def _satisfy_curiosity(self, state: WorldState, definition: ActionDef, action: dict[str, Any], outcome: TickOutcome | None=None) -> float:
        return subsystems_for(self).action_agent._satisfy_curiosity(state, definition, action, outcome)

    async def desire_intimacy(self, state: WorldState, definition: ActionDef | None) -> float:
        return await subsystems_for(self).action_agent.desire_intimacy(state, definition)

    async def _satisfy_desire_from_action(self, state: WorldState, definition: ActionDef, outcome: TickOutcome | None=None) -> float:
        return await subsystems_for(self).action_agent._satisfy_desire_from_action(state, definition, outcome)

    async def _call_one_tool(self, state: WorldState, definition: ActionDef, action: dict[str, Any], name: str, *, params: dict[str, Any], previous_results: str='', outcome: TickOutcome | None=None, echo: bool=True) -> tuple[ToolCallResult, dict[str, Any]] | None:
        return await subsystems_for(self).action_agent._call_one_tool(state, definition, action, name, params=params, previous_results=previous_results, outcome=outcome, echo=echo)

    async def _log_tool_outcome(self, state: WorldState, definition: ActionDef, name: str, call: ToolCallResult, *, outcome: TickOutcome | None=None, echo: bool=True) -> None:
        return await subsystems_for(self).action_agent._log_tool_outcome(state, definition, name, call, outcome=outcome, echo=echo)

    async def _run_tools_smart(self, state: WorldState, definition: ActionDef, action: dict[str, Any], names: list[str], *, outcome: TickOutcome | None=None, texts: list[str], failed: list[str], images: list[str], used: list[str]) -> None:
        return await subsystems_for(self).action_agent._run_tools_smart(state, definition, action, names, outcome=outcome, texts=texts, failed=failed, images=images, used=used)

    async def _pick_tool_for_action(self, state: WorldState, definition: ActionDef, action: dict[str, Any], names: list[str], *, outcome: TickOutcome | None=None) -> tuple[str, dict[str, Any]]:
        return await subsystems_for(self).action_agent._pick_tool_for_action(state, definition, action, names, outcome=outcome)

    def _pause_worthy(self, previous: dict[str, Any], duration_ticks: int, definition: ActionDef, action: PlannedAction | None=None) -> bool:
        return subsystems_for(self).action_agent._pause_worthy(previous, duration_ticks, definition, action)

    async def _resume_paused_action(self, state: WorldState, outcome: TickOutcome) -> bool:
        return await subsystems_for(self).action_agent._resume_paused_action(state, outcome)

    async def _start_action(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, definition: ActionDef, action: PlannedAction, depth: int, autonomous: bool, *, from_plan: bool=False, skip_drowsy: bool=False) -> None:
        return await subsystems_for(self).action_agent._start_action(state, node, outcome, definition, action, depth, autonomous, from_plan=from_plan, skip_drowsy=skip_drowsy)

    def _action_speaks(self, definition: ActionDef) -> bool:
        return subsystems_for(self).action_agent._action_speaks(definition)

    async def _instant_output(self, state: WorldState, node: NodeDef | None, definition: ActionDef, action: PlannedAction, *, session_id: str='') -> list[str]:
        return await subsystems_for(self).action_agent._instant_output(state, node, definition, action, session_id=session_id)

    def _share_instruction(self, state: WorldState | None=None, session_id: str='') -> str:
        return subsystems_for(self).action_agent._share_instruction(state, session_id)

    def _single_action_instruction(self, state: WorldState, definition: ActionDef, action: PlannedAction, *, session_id: str='') -> str:
        return subsystems_for(self).action_agent._single_action_instruction(state, definition, action, session_id=session_id)

    def _spoken_target(self, state: WorldState, target: str, *, session_id: str='') -> str:
        return subsystems_for(self).action_agent._spoken_target(state, target, session_id=session_id)

    @staticmethod
    def _target_name(state: WorldState, target: str) -> str:
        return ActionAgentSubsystem._target_name(state, target)

    @staticmethod
    def _target_display(state: WorldState, target: str) -> str:
        return ActionAgentSubsystem._target_display(state, target)

    async def _run_poke(self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, definition: ActionDef, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_poke(state, node, outcome, definition, action)

    def render_template(self, text: str, state: WorldState, node: NodeDef | None, action: PlannedAction) -> str:
        return subsystems_for(self).action_agent.render_template(text, state, node, action)

    async def _run_chain(self, state: WorldState, chain: list[Any], outcome: TickOutcome, *, depth: int) -> None:
        return await subsystems_for(self).action_agent._run_chain(state, chain, outcome, depth=depth)

    def _chat_rows_for(self, state: WorldState, session_id: str, *, only_here: bool=False) -> list[dict[str, Any]]:
        return subsystems_for(self).action_agent._chat_rows_for(state, session_id, only_here=only_here)

    async def _generate_text_actions(self, state: WorldState, node: NodeDef | None, instruction: str, *, session_id: str='', autonomy: bool=False, only_here: bool=False) -> list[str]:
        return await subsystems_for(self).action_agent._generate_text_actions(state, node, instruction, session_id=session_id, autonomy=autonomy, only_here=only_here)

    def _duration_ticks(self, definition: ActionDef, action: PlannedAction, state: WorldState) -> int:
        return subsystems_for(self).action_agent._duration_ticks(definition, action, state)

    async def _call_tool(self, action_id: str, params: dict[str, Any], state: WorldState, tool_name: str='', execution_session: str | None=None, task_id: str='', subject_hint: str='') -> ToolCallResult:
        return await subsystems_for(self).action_agent._call_tool(action_id, params, state, tool_name, execution_session, task_id, subject_hint)

    async def _capture_knowledge(self, state: WorldState, *, tool: str, params: Mapping[str, Any] | None, call: ToolCallResult, subject_hint: str='') -> None:
        return await subsystems_for(self).action_agent._capture_knowledge(state, tool=tool, params=params, call=call, subject_hint=subject_hint)

    async def _knowledge_note(self, text: str, state: WorldState) -> str:
        return await subsystems_for(self).action_agent._knowledge_note(text, state)

    async def _ask_llm(self, session_id: str, system_prompt: str, prompt: str, contexts: list[dict[str, Any]] | None=None, image_urls: list[str] | None=None, *, call_kind: str='vw_reply', stage: str='', persona_id: str='', included: list[str] | None=None, excluded: list[tuple[str, str]] | None=None, source: str='constructed') -> str | None:
        return await subsystems_for(self).action_agent._ask_llm(session_id, system_prompt, prompt, contexts, image_urls, call_kind=call_kind, stage=stage, persona_id=persona_id, included=included, excluded=excluded, source=source)

    def _reply_included_blocks(self, state: WorldState, ctx: Any, blocked_actions: set[str]) -> list[str]:
        return subsystems_for(self).action_agent._reply_included_blocks(state, ctx, blocked_actions)

    def _reply_excluded_blocks(self, state: WorldState, ctx: Any, blocked_actions: set[str]) -> list[tuple[str, str]]:
        return subsystems_for(self).action_agent._reply_excluded_blocks(state, ctx, blocked_actions)

    def _trace_call(self, **fields: Any) -> None:
        return subsystems_for(self).action_agent._trace_call(**fields)

    async def _persona_text(self, session_id: str) -> str:
        return await subsystems_for(self).action_agent._persona_text(session_id)

    async def _ask_creator(self, session_id: str, system_prompt: str, prompt: str) -> str | None:
        return await subsystems_for(self).outbound_context._ask_creator(session_id, system_prompt, prompt)

    def _generator_session_id(self) -> str:
        return subsystems_for(self).outbound_context._generator_session_id()

    async def generate_actions_for_zone(self, zone_id: str, per_node: Any=0, node_ids: list[str] | None=None) -> dict[str, Any]:
        return await subsystems_for(self).outbound_context.generate_actions_for_zone(zone_id, per_node, node_ids)

    async def generate_nodes_for_zone(self, zone_id: str, count: Any=0) -> dict[str, Any]:
        return await subsystems_for(self).outbound_context.generate_nodes_for_zone(zone_id, count)

    async def set_values(self, session_id: str, values: dict[str, Any]) -> dict[str, float]:
        return await subsystems_for(self).outbound_context.set_values(session_id, values)

    async def apply_cancel(self, state: WorldState, mode: str, user_text: str, outcome: TickOutcome) -> str:
        return await subsystems_for(self).outbound_context.apply_cancel(state, mode, user_text, outcome)

    async def interrupt(self, session_id: str, *, force: bool=False) -> bool:
        return await subsystems_for(self).outbound_context.interrupt(session_id, force=force)

    async def interrupt_with_cancel(self, session_id: str, *, force: bool=True, wait_seconds: float=CANCEL_LOCK_WAIT_SECONDS, reason: str='网页点了中断') -> dict[str, Any]:
        return await subsystems_for(self).outbound_context.interrupt_with_cancel(session_id, force=force, wait_seconds=wait_seconds, reason=reason)

    async def clear_plan(self, session_id: str) -> bool:
        return await subsystems_for(self).outbound_context.clear_plan(session_id)

    async def refresh_nickname(self, session_id: str) -> dict[str, Any]:
        return await subsystems_for(self).outbound_context.refresh_nickname(session_id)

    async def clear_all_states(self) -> int:
        return await subsystems_for(self).outbound_context.clear_all_states()

    async def repair_states_after_config_change(self) -> list[str]:
        return await subsystems_for(self).outbound_context.repair_states_after_config_change()

    def state_session_ids(self) -> list[str]:
        return subsystems_for(self).outbound_context.state_session_ids()

    async def wake_up(self, session_id: str) -> bool:
        return await subsystems_for(self).outbound_context.wake_up(session_id)

    def _hour_index(self, state: WorldState) -> int:
        return subsystems_for(self).outbound_context._hour_index(state)

    def _count_autonomous(self, state: WorldState) -> None:
        return subsystems_for(self).outbound_context._count_autonomous(state)

    def _within_hourly_limit(self, state: WorldState) -> bool:
        return subsystems_for(self).outbound_context._within_hourly_limit(state)

    def reply_quota(self, state: WorldState) -> tuple[int, int]:
        return subsystems_for(self).outbound_context.reply_quota(state)

    def _passive_reply_allowed(self, state: WorldState) -> bool:
        return subsystems_for(self).outbound_context._passive_reply_allowed(state)

    def _count_passive_reply(self, state: WorldState) -> None:
        return subsystems_for(self).outbound_context._count_passive_reply(state)

    def _usage_keys(self) -> dict[str, str]:
        return subsystems_for(self).outbound_context._usage_keys()

    def action_quota_left(self, state: WorldState, action: ActionDef) -> int:
        return subsystems_for(self).outbound_context.action_quota_left(state, action)

    def exhausted_actions(self, state: WorldState) -> set[str]:
        return subsystems_for(self).outbound_context.exhausted_actions(state)

    def _count_action_use(self, state: WorldState, action: ActionDef) -> None:
        return subsystems_for(self).outbound_context._count_action_use(state, action)

    def _arrival_decision_allowed(self, state: WorldState) -> bool:
        return subsystems_for(self).outbound_context._arrival_decision_allowed(state)

    def _count_arrival_decision(self, state: WorldState) -> None:
        return subsystems_for(self).outbound_context._count_arrival_decision(state)

    def _count_share(self, state: WorldState) -> None:
        return subsystems_for(self).outbound_context._count_share(state)

    def _share_allowed(self, state: WorldState) -> bool:
        return subsystems_for(self).outbound_context._share_allowed(state)

    def _llm_plan_allowed(self, state: WorldState) -> bool:
        return subsystems_for(self).outbound_context._llm_plan_allowed(state)

    def _count_llm_plan(self, state: WorldState) -> None:
        return subsystems_for(self).outbound_context._count_llm_plan(state)

    def _llm_text_allowed(self, state: WorldState) -> bool:
        return subsystems_for(self).outbound_context._llm_text_allowed(state)

    def _count_llm_text(self, state: WorldState) -> None:
        return subsystems_for(self).outbound_context._count_llm_text(state)

    def _fallback_text(self) -> str:
        return subsystems_for(self).outbound_context._fallback_text()

    def _watermark(self, state: WorldState, session_id: str='') -> tuple[float, int]:
        return subsystems_for(self).outbound_context._watermark(state, session_id)

    def _set_watermark(self, state: WorldState, session_id: str, *, until: float, seq: int) -> None:
        return subsystems_for(self).outbound_context._set_watermark(state, session_id, until=until, seq=seq)

    def chat_context(self, state: WorldState, session_id: str='') -> list[dict[str, Any]]:
        return subsystems_for(self).outbound_context.chat_context(state, session_id)

    async def export_bundle(self, session_id: str='', *, limit: int=80) -> str:
        return await subsystems_for(self).outbound_context.export_bundle(session_id, limit=limit)

    def chat_window(self, state: WorldState, session_id: str='') -> list[dict[str, Any]]:
        return subsystems_for(self).outbound_context.chat_window(state, session_id)

    @staticmethod
    def _chat_origin(item: dict[str, Any], state: WorldState) -> str:
        return OutboundContextSubsystem._chat_origin(item, state)

    def _merge_answered_chat(self, state: WorldState, target: str, current: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return subsystems_for(self).outbound_context._merge_answered_chat(state, target, current)

    def chat_context_for_reply(self, state: WorldState, ctx: MessageContext, *, exclude_entries: list[dict[str, Any]] | None=None) -> list[dict[str, Any]]:
        return subsystems_for(self).outbound_context.chat_context_for_reply(state, ctx, exclude_entries=exclude_entries)

    async def quote_in_records(self, session_id: str, text: str) -> bool:
        return await subsystems_for(self).outbound_context.quote_in_records(session_id, text)

    async def chat_images_for_reply(self, session_id: str, limit: int) -> list[dict[str, Any]]:
        return await subsystems_for(self).outbound_context.chat_images_for_reply(session_id, limit)

    def pick_chat_images(self, state: WorldState, session_id: str, limit: int) -> list[dict[str, Any]]:
        return subsystems_for(self).outbound_context.pick_chat_images(state, session_id, limit)

    def mark_chat_replied(self, state: WorldState, session_id: str='', *, keys: set[str] | None=None) -> None:
        return subsystems_for(self).outbound_context.mark_chat_replied(state, session_id, keys=keys)

    def _remember_replied_batch(self, batch: list[dict[str, Any]]) -> None:
        return subsystems_for(self).outbound_context._remember_replied_batch(batch)

    def _note_replied_batch_texts(self, session_id: str) -> None:
        return subsystems_for(self).outbound_context._note_replied_batch_texts(session_id)

    def _drop_replied_batch_texts(self, session_id: str) -> None:
        return subsystems_for(self).outbound_context._drop_replied_batch_texts(session_id)

    @staticmethod
    def _generation_delivery(segment: GeneratedSpeechSegment) -> ReplyOutcome:
        return OutboundContextSubsystem._generation_delivery(segment)

    async def prepare_generated_speech(self, segment: GeneratedSpeechSegment) -> bool:
        return await subsystems_for(self).outbound_context.prepare_generated_speech(segment)

    async def _note_failed_dm(self, outcome: Any, state: Any, failed: list[str], reasons: dict[str, str] | None=None) -> None:
        return await subsystems_for(self).outbound_context._note_failed_dm(outcome, state, failed, reasons)

    async def send_generated_speech(self, segment: GeneratedSpeechSegment, *, sender=None) -> SendReceipt:
        return await subsystems_for(self).outbound_context.send_generated_speech(segment, sender=sender)

    async def prepare_topic_reply(self, outcome: ReplyOutcome, session_id: str, messages: list[str], *, validate_only: bool=False, segment_prefix: str='') -> list[str]:
        return await subsystems_for(self).outbound_context.prepare_topic_reply(outcome, session_id, messages, validate_only=validate_only, segment_prefix=segment_prefix)

    async def recover_topic_exposures(self) -> None:
        return await subsystems_for(self).outbound_context.recover_topic_exposures()

    async def record_topic_reply_receipt(self, outcome: ReplyOutcome, session_id: str, messages: list[str], receipt: SendReceipt, *, segment_prefix: str='', finish: bool=True) -> None:
        return await subsystems_for(self).outbound_context.record_topic_reply_receipt(outcome, session_id, messages, receipt, segment_prefix=segment_prefix, finish=finish)

    async def send_topic_routed_text(self, outcome: ReplyOutcome, target: str, texts: list[str]) -> SendReceipt:
        return await subsystems_for(self).outbound_context.send_topic_routed_text(outcome, target, texts)

    async def send_topic_images(self, outcome: ReplyOutcome, target: str, refs: list[str], *, sender=None, prepare_only: bool=False) -> SendReceipt:
        return await subsystems_for(self).outbound_context.send_topic_images(outcome, target, refs, sender=sender, prepare_only=prepare_only)

    async def mark_reply_batch_processed(self, session_id: str, event_ids: Iterable[str]=()) -> None:
        return await subsystems_for(self).outbound_context.mark_reply_batch_processed(session_id, event_ids)

    async def _decision_segments(self, decision_id: str) -> list[dict[str, Any]]:
        return await subsystems_for(self).outbound_context._decision_segments(decision_id)

    async def mark_decision_replied(self, outcome: ReplyOutcome, session_id: str) -> None:
        return await subsystems_for(self).outbound_context.mark_decision_replied(outcome, session_id)

    async def mark_reply_batch_replied(self, session_id: str) -> None:
        return await subsystems_for(self).outbound_context.mark_reply_batch_replied(session_id)

    async def mark_chat_replied_by_session(self, session_id: str) -> None:
        return await subsystems_for(self).outbound_context.mark_chat_replied_by_session(session_id)

    def note_chat_note(self, state: WorldState, text: str, session_id: str='') -> None:
        return subsystems_for(self).outbound_context.note_chat_note(state, text, session_id)

    def chat_note_for(self, state: WorldState, session_id: str='') -> str:
        return subsystems_for(self).outbound_context.chat_note_for(state, session_id)

    def chat_preview_for(self, state: WorldState, session_id: str='') -> str:
        return subsystems_for(self).outbound_context.chat_preview_for(state, session_id)

    def _chat_counts(self, state: WorldState, session_id: str='') -> dict[str, int]:
        return subsystems_for(self).outbound_context._chat_counts(state, session_id)

    def group_is_chatting(self, state: WorldState) -> bool:
        return subsystems_for(self).outbound_context.group_is_chatting(state)

    def group_is_alive(self, state: WorldState, *, minutes: int=0) -> bool:
        return subsystems_for(self).outbound_context.group_is_alive(state, minutes=minutes)

    @staticmethod
    def plan_speaks(plan: dict[str, Any] | None) -> bool:
        return OutboundContextSubsystem.plan_speaks(plan)

    def willingness(self, state: WorldState) -> float:
        return subsystems_for(self).outbound_context.willingness(state)

    def chat_history_limit(self) -> int:
        return subsystems_for(self).outbound_context.chat_history_limit()

    def chat_summary_text(self, state: WorldState) -> str:
        return subsystems_for(self).outbound_context.chat_summary_text(state)

    def chat_summary_for(self, state: WorldState, session_id: str) -> str:
        return subsystems_for(self).outbound_context.chat_summary_for(state, session_id)

    def chat_summary_map(self, state: WorldState) -> dict[str, str]:
        return subsystems_for(self).outbound_context.chat_summary_map(state)

    async def clear_chat_context(self, session_id: str) -> dict[str, Any]:
        return await subsystems_for(self).outbound_context.clear_chat_context(session_id)

    async def _maybe_compress_chat(self, state: WorldState, outcome: TickOutcome) -> None:
        return await subsystems_for(self).outbound_context._maybe_compress_chat(state, outcome)

    async def _warn_chat_overflow(self, state: WorldState) -> None:
        return await subsystems_for(self).outbound_context._warn_chat_overflow(state)

    async def _summarize_chat(self, state: WorldState, history: list[dict[str, Any]], *, session_id: str='') -> str:
        return await subsystems_for(self).outbound_context._summarize_chat(state, history, session_id=session_id)

    def _pace_factor(self, pace: str, *, busy: float, quiet: float) -> float:
        return subsystems_for(self).outbound_context._pace_factor(pace, busy=busy, quiet=quiet)

    def chat_pace(self, state: WorldState, session_id: str='') -> str:
        return subsystems_for(self).outbound_context.chat_pace(state, session_id)

    def conversation_active(self, state: WorldState, session_id: str='') -> bool:
        return subsystems_for(self).outbound_context.conversation_active(state, session_id)

    def interject_allowed(self, state: WorldState) -> bool:
        return subsystems_for(self).outbound_context.interject_allowed(state)

    def interject_gate(self, state: WorldState) -> str:
        return subsystems_for(self).outbound_context.interject_gate(state)

    def _count_interject_gate(self, state: WorldState, gate: str) -> None:
        return subsystems_for(self).outbound_context._count_interject_gate(state, gate)

    def _refresh_interject_closed(self, state: WorldState) -> None:
        return subsystems_for(self).outbound_context._refresh_interject_closed(state)

    def _forced_plan_allowed(self, state: WorldState) -> bool:
        return subsystems_for(self).outbound_context._forced_plan_allowed(state)

    async def _sync_nickname(self, state: WorldState, node: NodeDef | None) -> None:
        return await subsystems_for(self).outbound_context._sync_nickname(state, node)

    def _messenger_blocked(self, session_id: str) -> bool:
        return subsystems_for(self).outbound_context._messenger_blocked(session_id)

    def _image_home(self, outcome: TickOutcome | None, action: Any=None) -> str:
        return subsystems_for(self).outbound_context._image_home(outcome, action)

    async def _send_tool_audio(self, state: WorldState, audios: list[Any] | None, *, session_id: str, what: str='', outcome: TickOutcome | None=None) -> str:
        return await subsystems_for(self).outbound_context._send_tool_audio(state, audios, session_id=session_id, what=what, outcome=outcome)

    def _attach_images(self, outcome: TickOutcome | None, images: list[Any] | None, *, session_id: str='', media_ids: Any=None) -> None:
        return subsystems_for(self).outbound_context._attach_images(outcome, images, session_id=session_id, media_ids=media_ids)

    def _note_own_image(self, state: WorldState, label: str, session_id: str='', *, media_ids: Any=None, kind: str='') -> None:
        return subsystems_for(self).outbound_context._note_own_image(state, label, session_id, media_ids=media_ids, kind=kind)

    def _tag_chat_origin(self, state: WorldState, session_id: str, item: dict[str, Any] | None=None) -> dict[str, Any] | None:
        return subsystems_for(self).outbound_context._tag_chat_origin(state, session_id, item)

    def session_labels(self, state: WorldState) -> dict[str, str]:
        return subsystems_for(self).outbound_context.session_labels(state)

    def reply_place(self, state: WorldState, session_id: str) -> str:
        return subsystems_for(self).outbound_context.reply_place(state, session_id)

    def _note_session_activity(self, state: WorldState, ctx: MessageContext) -> None:
        return subsystems_for(self).outbound_context._note_session_activity(state, ctx)

    def _group_images(self, outcome: TickOutcome) -> list[str]:
        return subsystems_for(self).outbound_context._group_images(outcome)

    async def _send_group_images(self, session_id: str, images: list[str]) -> SendReceipt:
        return await subsystems_for(self).outbound_context._send_group_images(session_id, images)

    async def _send_with_receipt(self, target: str, messages: list[str]) -> SendReceipt:
        return await subsystems_for(self).outbound_context._send_with_receipt(target, messages)

    def _log_reasoning_skips(self, reasoning: Any, actions: list[Any]) -> None:
        return subsystems_for(self).outbound_context._log_reasoning_skips(reasoning, actions)

    def _current_thought(self, state: WorldState) -> str:
        return subsystems_for(self).outbound_context._current_thought(state)

    def _record_spoken(self, state: WorldState, messages: list[str], *, origin: str) -> None:
        return subsystems_for(self).outbound_context._record_spoken(state, messages, origin=origin)

    async def _record_delivery_segments(self, decision_id: str, *, home: str, media_ids: dict[str, str] | None=None) -> None:
        return await subsystems_for(self).outbound_context._record_delivery_segments(decision_id, home=home, media_ids=media_ids)

    def _delivery_topic_source(self, outcome: TickOutcome, text: str) -> tuple[str, int]:
        return subsystems_for(self).outbound_context._delivery_topic_source(outcome, text)

    async def _record_shares(self, outcome: TickOutcome, *, sent_text: dict[str, list[str]], sent_images: dict[str, list[str]], sent_media: dict[str, list[str]] | None=None, text_receipts: dict[str, SendReceipt], image_receipts: dict[str, SendReceipt]) -> int:
        return await subsystems_for(self).outbound_context._record_shares(outcome, sent_text=sent_text, sent_images=sent_images, sent_media=sent_media, text_receipts=text_receipts, image_receipts=image_receipts)

    async def record_outbound(self, session_id: str, texts: Iterable[str], *, kind: str=CAPTURE_EXTENSION, message_ids: Iterable[str]=(), operation_id: str='', origin: str='', media_ids: Iterable[str]=(), status: str=SEND_ACCEPTED, share: bool=True, detail: Mapping[str, Any] | None=None) -> int:
        return await subsystems_for(self).outbound_context.record_outbound(session_id, texts, kind=kind, message_ids=message_ids, operation_id=operation_id, origin=origin, media_ids=media_ids, status=status, share=share, detail=detail)

    def capture_code(self, prefix: str) -> str:
        return subsystems_for(self).outbound_context.capture_code(prefix)

    def capture_snapshot(self, *, session_id: str='', limit: int=20) -> dict[str, Any]:
        return subsystems_for(self).outbound_context.capture_snapshot(session_id=session_id, limit=limit)

    async def _begin_autonomous_producer(self, outcome: TickOutcome, identity: str) -> bool:
        return await subsystems_for(self).outbound_context._begin_autonomous_producer(outcome, identity)

    async def _deliver(self, outcome: TickOutcome) -> None:
        return await subsystems_for(self).outbound_context._deliver(outcome)

    def _clock_text(self) -> str:
        return subsystems_for(self).outbound_context._clock_text()

    @staticmethod
    def _duration_text(seconds: Any) -> str:
        return OutboundContextSubsystem._duration_text(seconds)

    def _next_schedule(self, session_id: str) -> dict[str, Any] | None:
        return subsystems_for(self).outbound_context._next_schedule(session_id)

    def _budget(self, state: WorldState) -> dict[str, dict[str, int]]:
        return subsystems_for(self).outbound_context._budget(state)

    def _channel_status(self, session_id: str) -> dict[str, Any]:
        return subsystems_for(self).outbound_context._channel_status(session_id)

    async def stop_background_agent_jobs(self) -> None:
        await subsystems_for(self).action_agent.stop_background_agent_jobs()

    async def recover_agent_tasks(self, *, now: float=0.0) -> int:
        return await subsystems_for(self).action_agent.recover_agent_tasks(now=now)

    async def agent_daily_maintenance(self, *, now: float=0.0) -> dict[str, int]:
        return await subsystems_for(self).action_agent.agent_daily_maintenance(now=now)

    async def _agent_task_quota(self, session_id: str, *, now: float) -> tuple[bool, int, int]:
        return await subsystems_for(self).action_agent._agent_task_quota(session_id, now=now)

    def _agent_new_task_id(self) -> str:
        return subsystems_for(self).action_agent._agent_new_task_id()

    def legacy_tool_report(self) -> dict[str, Any]:
        return subsystems_for(self).action_agent.legacy_tool_report()

    def agent_tool_catalog(self, allowed: Mapping[str, str] | None=None) -> dict[str, Any]:
        return subsystems_for(self).action_agent.agent_tool_catalog(allowed)

    def _agent_tool_lines(self, allowed: Mapping[str, str]) -> list[tuple[str, str]]:
        return subsystems_for(self).action_agent._agent_tool_lines(allowed)

    async def _run_inspect_capability(self, state: WorldState, outcome: TickOutcome, action: PlannedAction, *, depth: int=0) -> None:
        return await subsystems_for(self).action_agent._run_inspect_capability(state, outcome, action, depth=depth)

    def _brief_deliver_for(self, params: Mapping[str, Any]) -> str:
        return subsystems_for(self).action_agent._brief_deliver_for(params)

    def _brief_constraints(self, params: Mapping[str, Any]) -> list[str]:
        return subsystems_for(self).action_agent._brief_constraints(params)

    def _brief_experiences(self, params: Mapping[str, Any]) -> list[str]:
        return subsystems_for(self).action_agent._brief_experiences(params)

    async def _run_agent_task(self, state: WorldState, outcome: TickOutcome, action: PlannedAction, *, depth: int | None=None, autonomous: bool | None=None) -> None:
        return await subsystems_for(self).action_agent._run_agent_task(state, outcome, action, depth=depth, autonomous=autonomous)

    async def _run_send_artifact(self, state: WorldState, outcome: TickOutcome, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_send_artifact(state, outcome, action)

    async def _run_save_note(self, state: WorldState, outcome: TickOutcome, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_save_note(state, outcome, action)

    async def _run_save_skill(self, state: WorldState, outcome: TickOutcome, action: PlannedAction) -> None:
        return await subsystems_for(self).action_agent._run_save_skill(state, outcome, action)

    async def _run_reflect_skills(self, state: WorldState, outcome: TickOutcome, action: PlannedAction, *, depth: int=0) -> None:
        return await subsystems_for(self).action_agent._run_reflect_skills(state, outcome, action, depth=depth)

    def _agent_wait_ttl(self) -> float:
        return subsystems_for(self).action_agent._agent_wait_ttl()

    async def consume_question_reply(self, session_id: str, user_id: str, text: str, *, now: float=0.0, quote_id: str='', message_id: str='') -> dict[str, Any]:
        return await subsystems_for(self).action_agent.consume_question_reply(
            session_id, user_id, text, now=now, quote_id=quote_id, message_id=message_id)

    async def agent_facts(self, session_id: str) -> dict[str, str]:
        return await subsystems_for(self).action_agent.agent_facts(session_id)

    def ask_user_settings(self) -> dict[str, Any]:
        return subsystems_for(self).action_agent.ask_user_settings()

    async def _ask_user_question(self, *, session_id: str, task: Mapping[str, Any], question: str, kind: str='info', checkpoint: Mapping[str, Any] | None=None, now: float=0.0, asker: str='', question_id: str='') -> dict[str, Any]:
        return await subsystems_for(self).action_agent._ask_user_question(session_id=session_id, task=task, question=question, kind=kind, checkpoint=checkpoint, now=now, asker=asker, question_id=question_id)

    async def handle_agent_question(self, session_id: str, task_id: str, *, allow_ask_user: bool | None=None, now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).action_agent.handle_agent_question(session_id, task_id, allow_ask_user=allow_ask_user, now=now)

    async def resume_agent_task(self, session_id: str, task_id: str, answer: str='', *, now: float=0.0) -> dict[str, Any]:
        return await subsystems_for(self).action_agent.resume_agent_task(session_id, task_id, answer, now=now)

    async def owner_pending_tasks(self, *, limit: int=10, reply_session: str | None=None) -> list[dict[str, Any]]:
        return await subsystems_for(self).action_agent.owner_pending_tasks(limit=limit, reply_session=reply_session)

    async def owner_decide(self, task_id: str, *, approve: bool, answer: str='', now: float=0.0, reply_session: str | None=None) -> dict[str, Any]:
        return await subsystems_for(self).action_agent.owner_decide(task_id, approve=approve, answer=answer, now=now, reply_session=reply_session)

    def _plugin_tool_result(self, state: WorldState, *, task_id: str, tool: str, ok: bool, text: str, started: float, budget_free: bool=False) -> ToolResult:
        return subsystems_for(self).action_agent._plugin_tool_result(state, task_id=task_id, tool=tool, ok=ok, text=text, started=started, budget_free=budget_free)

    async def _agent_plugin_draft(self, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_plugin_draft(state, task_id=task_id, params=params)

    async def _agent_plugin_install(self, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_plugin_install(state, task_id=task_id, params=params)

    async def _agent_history_lookup(self, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_history_lookup(state, task_id=task_id, params=params)

    async def _history_lookup_text(self, state: WorldState, params: Mapping[str, Any] | None, *, session_id: str='', only_this_session: bool=False) -> HistoryLookupOutcome:
        return await subsystems_for(self).action_agent._history_lookup_text(state, params, session_id=session_id, only_this_session=only_this_session)

    async def _agent_experience_lookup(self, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_experience_lookup(state, task_id=task_id, params=params)

    async def _agent_world_inspect(self, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_world_inspect(state, task_id=task_id, params=params)

    async def _agent_world_edit(self, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_world_edit(state, task_id=task_id, params=params)

    async def _agent_plugin_read(self, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_plugin_read(state, task_id=task_id, params=params)

    async def _agent_official_skill_manage(self, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_official_skill_manage(state, task_id=task_id, params=params)

    def _moment_text(self, moment: float) -> str:
        return subsystems_for(self).action_agent._moment_text(moment)

    def _agent_envelope_from_call(self, state: WorldState, *, task_id: str, tool: str, call: ToolCallResult) -> ToolResult:
        return subsystems_for(self).action_agent._agent_envelope_from_call(state, task_id=task_id, tool=tool, call=call)

    def _agent_synthetic_envelope(self, *, task_id: str, action: str, status: ToolStatus, summary: str, target: str, tool_call_id: str='') -> ToolResult:
        return subsystems_for(self).action_agent._agent_synthetic_envelope(task_id=task_id, action=action, status=status, summary=summary, target=target, tool_call_id=tool_call_id)

    async def _agent_write_artifact(self, state: WorldState, *, task_id: str, tool: str, params: dict[str, Any], task_dir: Path | None = None) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_write_artifact(state, task_id=task_id, tool=tool, params=params, task_dir=task_dir)

    async def _agent_send_artifact(self, state: WorldState, *, task_id: str, tool: str, params: dict[str, Any]) -> ToolResult:
        return await subsystems_for(self).action_agent._agent_send_artifact(state, task_id=task_id, tool=tool, params=params)

    async def _agent_save_task(self, task: Mapping[str, Any]) -> dict[str, Any]:
        return await subsystems_for(self).action_agent._agent_save_task(task)

    async def _agent_receipt(self, state: WorldState, outcome: TickOutcome, *, task_id: str, ok: bool, summary: str, params: dict[str, Any], started: float) -> None:
        return await subsystems_for(self).action_agent._agent_receipt(state, outcome, task_id=task_id, ok=ok, summary=summary, params=params, started=started)

    async def _agent_tell_result(self, state: WorldState, outcome: TickOutcome, *, ok: bool, summary: str, started: float=0.0, task: dict[str, Any] | None=None, chain_round: int=1, max_rounds: int=3, depth: int=0) -> None:
        return await subsystems_for(self).action_agent._agent_tell_result(state, outcome, ok=ok, summary=summary, started=started, task=task, chain_round=chain_round, max_rounds=max_rounds, depth=depth)

    def agent_section(self, *, session_id: str = '') -> dict[str, Any]:
        return subsystems_for(self).action_agent.agent_section(session_id=session_id)

    async def snapshot(self, session_id: str) -> dict[str, Any]:
        return await subsystems_for(self).action_agent.snapshot(session_id)

    async def preview_last_reply_request(self, session_id: str) -> str:
        return await subsystems_for(self).action_agent.preview_last_reply_request(session_id)

    def _remember_prompt_snapshot(self, *, session_id: str, system_prompt: str, user_prompt: str, contexts: Any, batch: list[dict[str, Any]], chat_rows: list[dict[str, Any]]) -> None:
        return subsystems_for(self).action_agent._remember_prompt_snapshot(session_id=session_id, system_prompt=system_prompt, user_prompt=user_prompt, contexts=contexts, batch=batch, chat_rows=chat_rows)

    async def overview(self) -> list[dict[str, Any]]:
        return await subsystems_for(self).action_agent.overview()

    async def preview_autonomous_prompt(self, session_id: str, persona_id: str='') -> str:
        return await subsystems_for(self).action_agent.preview_autonomous_prompt(session_id, persona_id)

    async def preview_voice_samples(self, session_id: str) -> list[dict[str, Any]]:
        return await subsystems_for(self).action_agent.preview_voice_samples(session_id)

    async def preview_state_slots(self, session_id: str) -> list[dict[str, Any]]:
        return await subsystems_for(self).action_agent.preview_state_slots(session_id)

    async def _event_marker(self, state: WorldState) -> int:
        return await subsystems_for(self).action_agent._event_marker(state)

    def echo_types(self) -> set[str]:
        return subsystems_for(self).action_agent.echo_types()

    def echo_modes(self) -> dict[str, str]:
        return subsystems_for(self).action_agent.echo_modes()

    def _ext_echo_icon(self, event_type: str) -> str:
        return subsystems_for(self).action_agent._ext_echo_icon(event_type)

    def echo_compact_for(self, event_type: str) -> bool:
        return subsystems_for(self).action_agent.echo_compact_for(event_type)

    def echo_compact(self) -> bool:
        return subsystems_for(self).action_agent.echo_compact()

    def _queue_echo(self, session_id: str, lines: list[str]) -> None:
        return subsystems_for(self).action_agent._queue_echo(session_id, lines)

    def take_pending_echo(self, session_id: str) -> list[str]:
        return subsystems_for(self).action_agent.take_pending_echo(session_id)

    async def _send_debug_live(self, session_id: str, message: str) -> bool:
        return await subsystems_for(self).action_agent._send_debug_live(session_id, message)

    def _echo_debounced(self, session_id: str, event_type: str, payload: dict[str, Any]) -> bool:
        return subsystems_for(self).action_agent._echo_debounced(session_id, event_type, payload)

    async def _echo_events_since(self, state: WorldState, outcome: TickOutcome | None, marker: int) -> None:
        return await subsystems_for(self).action_agent._echo_events_since(state, outcome, marker)

    def _log(self, level: str, message: str) -> None:
        return subsystems_for(self).action_agent._log(level, message)

    def _log_throttled(self, level: str, key: str, message: str, *, window: float=300.0) -> None:
        return subsystems_for(self).action_agent._log_throttled(level, key, message, window=window)

    def _data_dir(self) -> str:
        return subsystems_for(self).state_vitals._data_dir()

    def storage_config(self) -> StorageConfig:
        return subsystems_for(self).state_vitals.storage_config()

    def _storage_limits(self) -> tuple[int, int, int]:
        return subsystems_for(self).state_vitals._storage_limits()

    def storage_report(self, *, force: bool=False) -> StorageReport:
        return subsystems_for(self).state_vitals.storage_report(force=force)

    def storage_status_lines(self) -> list[str]:
        return subsystems_for(self).state_vitals.storage_status_lines()

    def storage_warning_text(self) -> str:
        return subsystems_for(self).state_vitals.storage_warning_text()

    @staticmethod
    def _mask_user_path(text: str) -> str:
        return StateVitalsSubsystem._mask_user_path(text)

    def _write_error_summary(self, error: str) -> tuple[str, str]:
        return subsystems_for(self).state_vitals._write_error_summary(error)

    async def _log_write_notice(self, session_id: str, *, sent: bool, throttled: bool, error_class: str, error: str, state: WorldState | None=None) -> None:
        return await subsystems_for(self).state_vitals._log_write_notice(session_id, sent=sent, throttled=throttled, error_class=error_class, error=error, state=state)

    async def notify_write_failure(self, session_id: str, *, user_id: str='', started_at: float=0.0, state: WorldState | None=None) -> str:
        return await subsystems_for(self).state_vitals.notify_write_failure(session_id, user_id=user_id, started_at=started_at, state=state)

    def vacuum_enabled(self) -> bool:
        return subsystems_for(self).state_vitals.vacuum_enabled()

    def vacuum_pages_per_run(self) -> int:
        return subsystems_for(self).state_vitals.vacuum_pages_per_run()

    def vacuum_mode(self) -> str:
        return subsystems_for(self).state_vitals.vacuum_mode()

    def _vacuum_status_line(self) -> str:
        return subsystems_for(self).state_vitals._vacuum_status_line()

    async def _log_storage_event(self, action: str, result: dict[str, Any]) -> None:
        return await subsystems_for(self).state_vitals._log_storage_event(action, result)

    async def _ensure_incremental_vacuum_once(self) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals._ensure_incremental_vacuum_once()

    async def _run_incremental_vacuum_once(self) -> dict[str, Any]:
        return await subsystems_for(self).state_vitals._run_incremental_vacuum_once()

    def _snapshot_cleanup_log(self) -> SnapshotCleanupLog:
        return subsystems_for(self).state_vitals._snapshot_cleanup_log()

    def snapshot_cleanup_keep(self) -> int:
        return subsystems_for(self).state_vitals.snapshot_cleanup_keep()

    def snapshot_cleanup_enabled(self) -> bool:
        return subsystems_for(self).state_vitals.snapshot_cleanup_enabled()

    def snapshot_cleanup_plan(self, *, keep: int | None=None) -> list[CleanupItem]:
        return subsystems_for(self).state_vitals.snapshot_cleanup_plan(keep=keep)

    def run_snapshot_cleanup(self, *, dry_run: bool=False) -> CleanupResult:
        return subsystems_for(self).state_vitals.run_snapshot_cleanup(dry_run=dry_run)

    def snapshot_cleanup_line(self) -> str:
        return subsystems_for(self).state_vitals.snapshot_cleanup_line()

    def _bind_write_error_sink(self) -> None:
        return subsystems_for(self).state_vitals._bind_write_error_sink()

    def _record_write_failure(self, op: str, exc: BaseException) -> None:
        return subsystems_for(self).state_vitals._record_write_failure(op, exc)

    async def _reap_orphan_decisions_once(self) -> int:
        return await subsystems_for(self).state_vitals._reap_orphan_decisions_once()

    async def run_storage_maintenance(self, *, today: str | None=None, force: bool=False) -> dict[str, int]:
        return await subsystems_for(self).state_vitals.run_storage_maintenance(today=today, force=force)

    async def _log_event(self, state: WorldState, event_type: str, detail: dict[str, Any] | None=None, *, persona_id: str='', outcome: TickOutcome | None=None, silent: bool=False, place: str='', target: str='', tool_call_id: str='', origin_session: str='') -> None:
        return await subsystems_for(self).state_vitals._log_event(state, event_type, detail, persona_id=persona_id, outcome=outcome, silent=silent, place=place, target=target, tool_call_id=tool_call_id, origin_session=origin_session)
