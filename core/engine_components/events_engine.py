"""Engine subsystem: events_engine."""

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
    AFTERMATH_KINDS,
    AFTERMATH_LOCK_KINDS,
    AFTERMATH_LOCK_PHOTO,
    AFTERMATH_MAX_HOURS,
    AFTERMATH_VISIBLE_SCAR,
    CONTRIBUTION_LABELS,
    normalize_aftermath,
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
from ..memory_v2.trust_engine import (
    annotate_suggestions_with_trust,
    build_event_trust_block,
    current_step_contributions,
    settle_event_trust,
    trust_roll_modifier,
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


class EventsSubsystem(EngineComponent):
    """Domain subsystem for events_engine."""

    def abilities_line(self, state: WorldState) -> str:
        """能力值那一行（人话，不是数字）。按需注入：关掉能力值就整段不出现。"""

        config = self.world.abilities
        if not bool(getattr(config, "enabled", True)):
            return ""
        values = normalize_abilities(state.abilities or config.initial)
        hints = [ability_hint(values[name]) for name in ABILITIES]
        # 四项同档是常态（初始值就一样）：逐条写「体力还算顺手、智力还算顺手、…」
        # 是同一句话说四遍，收成一句；真的分档了才逐项写。
        if len(set(hints)) == 1:
            body = "、".join(ABILITY_LABELS[name] for name in ABILITIES) + "都" + hints[0]
        else:
            body = "、".join(
                f"{ABILITY_LABELS[name]}{hint}" for name, hint in zip(ABILITIES, hints)
            )
        return (
            "# 你干这些事的手感\n"
            + body
            + "（这是你平时的手感，用来判断一件事对你难不难；不用说出来）"
        )

    def pending_event_line(self, state: WorldState) -> str:
        """心里挂着的事：等待协助、或者手头还有没完的线索。"""

        info = state.pending_help or {}
        stage = str(info.get("state") or "")
        title = str(info.get("title") or "那件事")
        if stage == "queued":
            hook = " ".join(str(info.get("hook") or "").split())
            lead = " ".join(str(info.get("lead") or "").split())
            detail = f"（{lead} → {hook}）" if (lead and hook) else (f"（{hook}）" if hook else "")
            if bool(info.get("urgent")):
                return (
                    "# 你手边刚出了件急事\n"
                    f"{title}{detail}：这事刚砸到手上，你正想跟群里说一声或找人拿主意。"
                    "先顺手把眼前这句接住（也可以直接顺着喊这件急事），自然把这件事顺带说出来。"
                )
            return (
                "# 你心里挂着的事\n"
                f"{title}{detail}：你想找群里拿个主意，但眼下大家正聊在兴头上。"
                "先认真把眼前的话题接住；如果顺嘴能带到，就自然顺带着提一句问问大家，别生硬打断。"
            )
        if stage == "active":
            return (
                "# 你心里挂着的事\n"
                f"你刚开口找人拿主意（{title}），还在等人回话。你可以照常做别的事、"
                "照常接别人聊的话题；对方可能一直不回，等不到就自己拿主意。"
            )
        if stage == "idle":
            return (
                "# 你心里挂着的事\n"
                f"{title} 这件事还没解决，但你已经不催了。有人提起就接一句，"
                "没人提就先放着，别反复提。"
            )
        open_ones = [item for item in open_threads(state.event_threads) if item.get("pending_followup")]
        if open_ones:
            lines = [f"- {item.get('title') or '一件事'}：{item.get('pending_followup')}" for item in open_ones[:2]]
            return "# 手头没完的事\n" + "\n".join(lines)
        return ""

    def autonomous_prompt_note(self, state: WorldState) -> str:
        """自主开口时那句"刚才的情况"：被冷落了就别追着说。

        以前这句话只出现在系统提示词里，位置靠后、又和一堆规则混在一起，
        模型经常当没看见。现在把它挪到用户提示词里，紧跟"现在该你说话了"。
        """

        hint = self.engagement.hint(state)
        if not hint:
            return ""
        return (
            "# 刚才的情况\n"
            f"{hint}\n"
            "（没人接的时候，下一轮**大概率就别追着说了**——除非这件事真的需要有人回应。"
            "真想继续说，就说你自己身上发生的事，别对着空气追问。）"
        )

    def _ensure_abilities(self, state: WorldState) -> dict[str, float]:
        """能力值兜底：新会话按配置初始化，老存档缺项按默认补齐。"""

        if not state.abilities:
            config = self.world.abilities
            state.abilities = {
                name: float(getattr(config, name, 0.6) or 0.6) for name in ABILITIES
            }
        state.abilities = normalize_abilities(state.abilities)
        return state.abilities

    def _event_time(self) -> float:
        return self._now()

    def prune_aftermaths(self, state: WorldState, *, now: float | None = None) -> list[dict[str, Any]]:
        """清理已经过期的事件后遗症，返回仍有效的列表。"""

        stamp = float(now if now is not None else self._event_time())
        raw = list(getattr(state, "active_aftermaths", []) or [])
        kept: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "").strip().lower()
            if kind not in AFTERMATH_KINDS:
                continue
            exp = float(item.get("expires_at") or 0.0)
            if exp > 0.0 and stamp >= exp:
                continue
            kept.append(item)
        if len(kept) != len(raw):
            state.active_aftermaths = kept
        return kept

    def record_aftermath(
        self,
        state: WorldState,
        aftermath: dict[str, Any] | None = None,
        *,
        kind: str = "",
        hours: float = 0.0,
        label: str = "",
        source_title: str = "",
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """写入一条事件后遗症：最多保留 1 个能力/手滑锁 + 1 个战损/余波标签（同类新替旧）。"""

        stamp = float(now if now is not None else self._event_time())
        kept = list(self.prune_aftermaths(state, now=stamp))
        payload = aftermath if isinstance(aftermath, dict) else {"kind": kind, "hours": hours, "label": label}
        norm = normalize_aftermath(payload)
        if not norm:
            return None
        k = norm["kind"]
        ttl_hours = float(norm["hours"])
        expires_at = stamp + ttl_hours * 3600.0
        entry = {
            "kind": k,
            "label": norm["label"],
            "hours": ttl_hours,
            "source_title": str(source_title or "")[:30],
            "created_at": stamp,
            "expires_at": expires_at,
        }
        is_lock = k in AFTERMATH_LOCK_KINDS
        filtered: list[dict[str, Any]] = []
        for existing in kept:
            ek = str(existing.get("kind") or "")
            if is_lock and ek in AFTERMATH_LOCK_KINDS:
                continue
            if (not is_lock) and ek == AFTERMATH_VISIBLE_SCAR:
                continue
            filtered.append(existing)
        filtered.append(entry)
        state.active_aftermaths = filtered[-6:]
        return entry

    def active_aftermath(
        self, state: WorldState, kind: str = "", *, now: float | None = None
    ) -> dict[str, Any] | None:
        """返回某类仍生效的事件后遗症；不存在或已过期返回 ``None``。"""

        target = str(kind or "").strip().lower()
        for item in self.prune_aftermaths(state, now=now):
            if not target or str(item.get("kind") or "") == target:
                return item
        return None

    def has_aftermath(self, state: WorldState, kind: str, *, now: float | None = None) -> bool:
        return self.active_aftermath(state, kind, now=now) is not None

    def visible_scar_note(self, state: WorldState, *, now: float | None = None) -> str:
        item = self.active_aftermath(state, AFTERMATH_VISIBLE_SCAR, now=now)
        return str((item or {}).get("label") or "").strip()

    def aftermath_prompt_block(self, state: WorldState, *, now: float | None = None) -> str:
        """中段「你此刻手边与身体状况」提示块（仅在有生效后遗症时出现）。"""

        items = self.prune_aftermaths(state, now=now)
        if not items:
            return ""
        desc_map = {
            "lock_search": "这会儿没法上网查东西",
            "lock_photo": "这会儿不方便拍照发图",
            "lock_move": "这会儿暂时走不开、得留在原地",
            "shaky_typing": "手边正忙着或手抖，打字偏短、容易按错",
            "visible_scar": "身上/手边带着显眼痕迹",
        }
        lines = []
        for item in items[:2]:
            k = str(item.get("kind") or "")
            label = str(item.get("label") or "").strip()
            hint = desc_map.get(k, "眼下还有点小状况")
            lines.append(f"- {hint}：{label}" if label else f"- {hint}")
        return (
            "# 你此刻手边与身体状况\n"
            + "\n".join(lines)
            + "\n- 只在别人问到、用到这项能力、或顺嘴能带上时自然提一句；"
            "平时闲聊别每句话都硬扯上来复读。"
        )

    def prune_social_receipts(self, state: WorldState, *, now: float | None = None) -> list[dict[str, Any]]:
        """清理过期的群友短期战绩账本。"""

        stamp = float(now if now is not None else self._event_time())
        raw = list(getattr(state, "social_receipts", []) or [])
        kept: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            exp = float(item.get("expires_at") or 0.0)
            if exp > 0.0 and stamp >= exp:
                continue
            if not str(item.get("summary") or "").strip():
                continue
            kept.append(item)
        if len(kept) != len(raw):
            state.social_receipts = kept
        return kept

    def record_social_receipt(
        self,
        state: WorldState,
        *,
        user_id: str,
        user_name: str = "",
        kind: str,
        summary: str,
        ttl_hours: float = 36.0,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """登记一条 24~48h 群友战绩账本（``grudge`` / ``rescue`` / ``group_ignore``），每人仅留最新一条。"""

        uid = str(user_id or "").strip()
        text = " ".join(str(summary or "").split())[:80]
        if not uid or not text:
            return None
        stamp = float(now if now is not None else self._event_time())
        ttl = max(1.0, min(72.0, float(ttl_hours or 36.0)))
        entry = {
            "user_id": uid,
            "user_name": str(user_name or uid)[:24],
            "kind": str(kind or "grudge").strip().lower(),
            "summary": text,
            "created_at": stamp,
            "expires_at": stamp + ttl * 3600.0,
        }
        kept = [
            item
            for item in self.prune_social_receipts(state, now=stamp)
            if str(item.get("user_id") or "") != uid
        ]
        kept.append(entry)
        state.social_receipts = kept[-12:]
        return entry

    def social_receipt_for(
        self, state: WorldState, user_id: str, *, now: float | None = None
    ) -> dict[str, Any] | None:
        uid = str(user_id or "").strip()
        if not uid:
            return None
        for item in reversed(self.prune_social_receipts(state, now=now)):
            if str(item.get("user_id") or "") == uid:
                return item
        return None

    def _interrupt_pending(self) -> bool:
        """她还在生成回复时又来了一条：是**丢弃这次生成**（默认）还是并成一次回。

        开关在「说话节奏」里（``interrupt_pending``）：打开 = 新消息打断旧的，
        被丢弃的那次不算"回过话"，所以水位线不动、新那一轮仍然看得到完整上下文。
        """

        style = getattr(self.world, "reply_style", None)
        return bool(getattr(style, "interrupt_pending", True))

    def _event_gap_reason(self, state: WorldState, now: float) -> str:
        """两件事之间的最小间隔（``min_gap_minutes``）：没到点就先别出事。"""

        minutes = max(0, int(getattr(self.world.events, "min_gap_minutes", 30) or 0))
        if minutes <= 0:
            return ""
        last = float(state.last_event_started_at or 0.0)
        if last <= 0:
            return ""
        left = minutes * 60 - (float(now) - last)
        if left <= 0:
            return ""
        return f"距上一件事还不到 {minutes} 分钟"

    def _stay_up_penalty(self, state: WorldState) -> float:
        """熬夜代价的倍数：**夜里醒着**、或**为事件推迟了睡觉**，取较大值不叠加。

        睡整觉、小睡都算休息，不算熬夜；夜里时段和倍数分别在
        「作息与夜晚」和「事件」里配。
        """

        penalty = float(getattr(self.world.events, "stay_up_penalty", 1.0) or 1.0)
        if penalty <= 1.0:
            return 1.0
        awake = str(state.state or "") not in (STATE_SLEEPING, STATE_NAPPING)
        if awake and self.world.is_night_time(self.local_now().hour):
            return penalty
        if state.stay_up_until and state.world_time <= int(state.stay_up_until):
            return penalty
        return 1.0

    @staticmethod
    def _today_key(now: float) -> str:
        try:
            return datetime.fromtimestamp(float(now)).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return ""

    def world_day_key(self, now: float | None = None) -> str:
        """**世界本地日**的键（``YYYY-MM-DD``）：E 流「每日经历账」的分日依据。

        与 ``_today_key``（忽略时区、且**只**看世界时钟）不同：这里按
        ``world.timezone`` 把时刻落到她所在的那个时区再取日期，
        所以 UTC+8 的 00:30 与 UTC+8 的 23:30 是两个世界日，
        而同一瞬间在 ``America/New_York`` 可能还停在前一天。
        DST 由 ``zoneinfo`` 负责（春令/冬令切换日不自己算）。

        ``now`` 是可以注入的 epoch **秒**（测试用假时钟时才传）；
        不传按 ``local_now()`` → ``_resolve_tz()`` → 系统本地时区 的顺序推，
        与 ``local_now`` 完全同一口径，注入时钟下结果确定。

        任何一步算不出来（时区名非法、时间戳越界、时钟返回怪东西）都退回
        ``_today_key`` 的既有行为，**不抛异常**——日键算不出来不该拖垮一整轮。
        """

        fallback = float(now) if now is not None else self._now()
        try:
            if now is None and self.clock is not None and hasattr(self.clock, "now_struct"):
                struct = self.clock.now_struct()
                if isinstance(struct, datetime):
                    # 时钟直接给了带时区的时刻：就是它的日期，别再拿时间戳解释一遍
                    return struct.strftime("%Y-%m-%d")
            tz = self._resolve_tz()
            if tz is not None:
                return datetime.fromtimestamp(fallback, tz).strftime("%Y-%m-%d")
        except Exception as exc:  # 时区坏了不该让一轮都起不来
            # 日志本身也可能因为"引擎还没装配完"而失败：记账的兜底不能反过来炸主流程
            try:
                self._log("debug", f"世界本地日算不出来，退回不带时区的日键：{exc}")
            except Exception:
                pass
        return self._today_key(fallback)

    def _roll_day_mood(self, state: WorldState, now: float) -> bool:
        """每天掷一次"今天的基调"，同一天只掷一次。

        掷的是**曲线快慢**，不是性格：今天懒散就精力掉得慢、坐得住，
        今天黏人就更容易觉得孤单。她不会主动解释这件事，但状态页和提示词里
        都写着，免得"为什么她今天怪怪的"只能靠猜。

        返回 True 表示这一次刚好掷出了新的一天（用来记一条日志）。

        **分日口径与经历账统一**（E1 清债）：这里原来用 `_today_key(now)`（忽略时区、
        只看世界时钟），而经历账、表情包配额、按天维护都用 `world_day_key()`
        （按 `world.timezone` 落到她所在的那个时区）。两个口径并存时会出现"外面已经
        是新的一天、她的今日基调还是昨天那条"，所以统一到 `world_day_key`。
        """

        if not bool(getattr(self.world.state_dynamics, "daily_mood_enabled", True)):
            state.day_mood = ""
            state.day_mood_day = ""
            return False
        day = self.world_day_key(now)
        if not day:
            return False
        if str(state.day_mood_day or "") == day and str(state.day_mood or ""):
            return False
        state.day_mood = roll_day_mood(self.rng)
        state.day_mood_day = day
        return True

    def _event_block_reason(
        self, state: WorldState, now: float, *, manual: bool = False
    ) -> str:
        """现在能不能出事？能就返回空串，不能就返回一句**具体**的原因。

        ``manual=True`` 是用户直接投递（指令 / 编辑器按钮）：这种情况不受「在同一个地方
        待够几分钟」的限制——那是给自动掷骰用的门槛，人都点名要一件事了就别拿它挡。
        """

        config = self.world.events
        if not bool(getattr(config, "enabled", True)):
            return "事件系统在全局设置里关着"
        if self._is_asleep(state) and not bool(getattr(config, "in_sleep", False)):
            return "她正在睡觉（想要梦里的剧情可以打开「睡觉时也出事」）"
        if state.state == STATE_WALKING:
            return "她正在走路"
        current = state.current_action or {}
        if current:
            if str(current.get("type") or "") == "walk_to":
                return "她正在走路"
            if not bool(getattr(config, "while_busy", True)):
                label = str(current.get("desc") or "").strip()
                definition = self.world.action_map().get(str(current.get("type") or ""))
                name = label or (definition.name if definition is not None else "") or str(
                    current.get("type") or "手上的事"
                )
                return f"她正在「{name}」"
        if manual:
            return ""
        # 自动掷骰：得在这个地方待够一段时间，才算"在这儿生活"
        dwell = max(0, int(getattr(config, "dwell_minutes", 5) or 0)) * 60.0
        since = float(state.node_since or 0.0)
        if since <= 0:
            state.node_since = float(now)
            return "她刚到这个世界，先让她缓一会儿"
        waited = float(now) - since
        if waited < dwell:
            left = max(1, int(round((dwell - waited) / 60.0)))
            return f"她刚到这里还不到 {max(1, int(getattr(config, 'dwell_minutes', 5) or 0))} 分钟（还差约 {left} 分钟）"
        return ""

    def _event_allowed(self, state: WorldState, now: float) -> bool:
        """现在这一刻允许自动发生事件吗。"""

        return not self._event_block_reason(state, now)

    def _event_roll_gap_hours(self, state: WorldState, now: float) -> float:
        """距上次掷骰过了多久（小时），并把时钟推到现在。

        关键是**每个 tick 都推进**：以前只在"能掷骰"的时候推，睡觉 / 忙一件长动作
        期间会攒下好几个小时的"欠账"，醒来那一 tick 的概率被顶到接近 100%，
        看起来就像"刚醒就必出事"。现在过去的就让它过去。
        """

        last = float(state.event_last_roll_at or 0.0)
        state.event_last_roll_at = float(now)
        if last <= 0:
            return 0.0
        gap = max(0.0, (float(now) - last) / 3600.0)
        return min(gap, EVENT_ROLL_MAX_GAP_HOURS)

    def _roll_event_tier(
        self, state: WorldState, now: float, gap_hours: float
    ) -> tuple[str, dict[str, float]]:
        """掷骰：这一刻要不要出事、出哪一档。

        用"每小时期望次数"折算成这一段时间的概率（泊松近似），不是固定间隔——
        固定间隔会带上整点感，一眼就看出是定时器。
        """

        config = self.world.events
        dt_hours = max(0.0, float(gap_hours))
        info = {"gap_hours": round(dt_hours, 4), "chance": 0.0, "roll": 0.0}
        if dt_hours <= 0:
            return "", info
        factors = self._event_weight_factors(state, now)
        dampen = float(factors.pop("dampen", 1.0) or 1.0)
        base_rates = {
            "micro": max(
                0.0, float(getattr(config, "micro_per_hour", _EVENT_RATE_DEFAULTS["micro_per_hour"]) or 0.0)
            ),
            "small": max(
                0.0, float(getattr(config, "small_per_hour", _EVENT_RATE_DEFAULTS["small_per_hour"]) or 0.0)
            ),
            "big": max(
                0.0, float(getattr(config, "big_per_hour", _EVENT_RATE_DEFAULTS["big_per_hour"]) or 0.0)
            ),
        }
        micro_gap = max(0, int(getattr(config, "min_gap_minutes", 30) or 0))
        micro_map = getattr(self, "_last_micro_event_at", None)
        last_micro = (
            float(micro_map.get(self.state_key(state.session_id), 0.0) or 0.0)
            if isinstance(micro_map, dict)
            else 0.0
        )
        if micro_gap > 0 and last_micro > 0 and (float(now) - last_micro) < micro_gap * 60:
            base_rates["micro"] = 0.0
        rates = {
            tier: event_weight(tier_rate=rate, **factors) * dampen
            for tier, rate in base_rates.items()
        }
        total = sum(rates.values())
        if total <= 0:
            return "", info
        chance = min(1.0, total * dt_hours)
        roll = self.rng.random()
        info = {"gap_hours": round(dt_hours, 4), "chance": round(chance, 4), "roll": round(roll, 4)}
        if roll >= chance:
            return "", info
        point = self.rng.random() * total
        chosen = ""
        for tier in ("micro", "small", "big"):
            if rates[tier] <= 0:
                continue
            chosen = tier
            point -= rates[tier]
            if point <= 0:
                return tier, info
        return chosen, info

    def _pick_genre(
        self, state: WorldState, tier: str = ""
    ) -> dict[str, Any] | None:
        """按权重抽一个事件题材（最近用过的排除，用过的还要过冷却期）。

        权重必须由代码掷：模型每次调用都是独立采样，告诉它"按 50/20/30 分配"它也不会遵守，
        只会挑自己偏好的那类写——结果就是永远只有"温馨小事"。

        T15 起支持按档位分权（``weights: {"micro": 45, "small": 15, "big": 0}``）：
        没写 ``weights`` 的旧题材仍用单一 ``weight``，所以老存档照常跑；写了的话，
        当前档位权重为 0 就不再抽中它——"日常小事"不会占掉 50 小时才轮到一次的 big。
        """

        config = self.world.events
        entries = [
            item
            for item in list(getattr(config, "genres", []) or [])
            if isinstance(item, dict) and str(item.get("name") or "").strip()
        ]
        weighted: list[tuple[dict[str, Any], float]] = []
        for item in entries:
            weight = self._genre_weight(item, tier)
            if weight > 0:
                weighted.append((item, weight))
        if not weighted:
            return None
        recent_keep = max(0, int(getattr(config, "genre_recency", 4) or 0))
        recent = {str(name) for name in list(state.event_recent_genres or [])[-recent_keep:]} if recent_keep else set()
        # 题材冷却：权重 40% 的「日常小事」光靠"排除最近 N 条"压不住，
        # 隔一件就又回来了。冷却期内直接不给权重，剩下的按原比例分。
        cooldown = max(0.0, float(getattr(config, "genre_cooldown_minutes", 0) or 0)) * 60.0
        now = self._now()
        used_at = dict(getattr(state, "event_genre_at", None) or {})

        def blocked(item: dict[str, Any]) -> bool:
            name = str(item.get("name") or "")
            if name in recent:
                return True
            if cooldown <= 0:
                return False
            stamp = float(used_at.get(name) or 0.0)
            return stamp > 0 and (now - stamp) < cooldown

        pool = [item for item in weighted if not blocked(item[0])] or weighted
        total = sum(weight for _item, weight in pool)
        point = self.rng.random() * total
        for item, weight in pool:
            point -= weight
            if point <= 0:
                return item
        return pool[-1][0]

    @staticmethod
    def _genre_weight(item: dict[str, Any], tier: str) -> float:
        """某个题材在当前档位下的权重（没写分档权重就用旧的那个单一 weight）。"""

        weights = item.get("weights")
        if isinstance(weights, dict) and str(tier or "").strip():
            try:
                return max(0.0, float(weights.get(str(tier).strip().lower()) or 0.0))
            except (TypeError, ValueError):
                return 0.0
        try:
            return max(0.0, float(item.get("weight") or 0.0))
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _genre_values(raw: Any) -> list[str]:
        """把题材里的素材字段拆成条目（``a|b|c`` 或真正的列表都认）。"""

        if isinstance(raw, str):
            parts = re.split(r"[|｜、;；\n]+", raw)
        elif isinstance(raw, (list, tuple)):
            parts = [str(item) for item in raw]
        else:
            parts = []
        return [str(item).strip() for item in parts if str(item).strip()]

    def _sample_rotate(self, values: list[str], count: int) -> list[str]:
        """从素材里轮换取几条（不用 rng：测试里的 FakeRandom 会被多抽的那两次打乱）。"""

        total = len(values)
        if total <= count:
            return list(values)
        start = int(self._event_time() // 600) % total
        return [values[(start + index) % total] for index in range(max(1, count))]

    def _sample_genre(self, genre: dict[str, Any]) -> dict[str, Any]:
        """抽几条素材给模型看：整串给会写成同一件事，一条不给又只能靠它瞎编。"""

        view = dict(genre)
        examples = self._genre_values(genre.get("examples"))
        if examples:
            view["examples"] = self._sample_rotate(examples, 3)
        for key, count in (("places", 2), ("cast", 2), ("stakes", 3)):
            values = self._genre_values(genre.get(key))
            if values:
                view[key] = self._sample_rotate(values, count)
        return view

    def _event_recent_hooks(self, state: WorldState) -> list[str]:
        """最近几件已经发生过的事的 hook：比标题更像"重复指纹"。"""

        hooks: list[str] = []
        for thread in list(state.event_threads or [])[-5:]:
            if not isinstance(thread, dict):
                continue
            root = thread.get("root")
            hook = str((root or {}).get("hook") or "").strip() if isinstance(root, dict) else ""
            if hook:
                hooks.append(hook[:60])
        return hooks[-5:]

    def _active_thread(self, state: WorldState) -> dict[str, Any] | None:
        """正在进行中的那件事（同一时间只允许一件）。

        优先返回"她正在等群友拿主意"的那条；否则返回最近开的那条未完结线索。
        """

        info = state.pending_help or {}
        if str(info.get("state") or "") in ("queued", "active", "idle"):
            found = self._thread_by_id(state, str(info.get("thread_id") or ""))
            if found is not None:
                return found
        opened = open_threads(state.event_threads)
        if not opened:
            return None
        return max(opened, key=lambda item: float(item.get("opened_at") or 0.0))

    def _active_threads(self, state: WorldState) -> list[dict[str, Any]]:
        """还没结束的线索（``open`` + ``dormant``），按开场时间从早到晚。"""

        items = live_threads(state.event_threads)
        return sorted(items, key=lambda item: float(item.get("opened_at") or 0.0))

    def _exclusive_thread(self, state: WorldState) -> dict[str, Any] | None:
        """正在占住全局事件槽的那条独占事件（没有就 None）。"""

        for item in self._active_threads(state):
            if thread_exclusive(item) and thread_status(item) == "open":
                return item
        return None

    def _ambient_threads(self, state: WorldState) -> list[dict[str, Any]]:
        """可以并存的那些小事（``ambient``，不含 dormant）。"""

        return [
            item
            for item in self._active_threads(state)
            if not thread_exclusive(item) and thread_status(item) == "open"
        ]

    def _span_thread(self, state: WorldState, span: str) -> dict[str, Any] | None:
        for item in self._active_threads(state):
            if thread_span(item) == span:
                return item
        return None

    def _event_span_limits(self, span: str) -> tuple[int, float]:
        """这一档的（步数上限, 存活上限分钟）：配置项优先，缺键回落 ``core/events.py`` 的表。"""

        config = self.world.events
        if span == SPAN_HOURS:
            steps = int(getattr(config, "hours_max_steps", 12) or 12)
            minutes = float(getattr(config, "hours_max_hours", 72.0) or 72.0) * 60.0
        elif span == SPAN_DAYS:
            steps = int(getattr(config, "days_max_steps", 40) or 40)
            # 两种写法都认：``days_max_hours`` 填了正数就按小时算，否则按 ``days_max_days``
            hours = float(getattr(config, "days_max_hours", 0.0) or 0.0)
            if hours > 0:
                minutes = hours * 60.0
            else:
                minutes = float(getattr(config, "days_max_days", 30.0) or 30.0) * 24.0 * 60.0
        else:
            steps = int(getattr(config, "max_steps", 6) or 6)
            minutes = float(getattr(config, "scene_max_minutes", 120.0) or 120.0)
        return max(1, steps), max(0.0, minutes)

    def _exclusive_cooldown_reason(self, state: WorldState, now: float) -> str:
        """独占收尾后的冷却：别让一件刚完就顶上另一件。"""

        minutes = float(getattr(self.world.events, "exclusive_cooldown_minutes", 30.0) or 0.0)
        if minutes <= 0:
            return ""
        last = float(getattr(state, "last_exclusive_closed_at", 0.0) or 0.0)
        # 老存档 / 别的收尾路径没记这个字段：从已结束的独占线索里补算一遍
        for item in list(state.event_threads or []):
            if not isinstance(item, dict):
                continue
            if thread_status(item) != "closed" or not thread_exclusive(item):
                continue
            last = max(last, float(item.get("closed_at") or 0.0))
        if last <= 0:
            return ""
        left = minutes * 60.0 - (float(now) - last)
        if left <= 0:
            return ""
        return f"上一件独占的事刚收尾，还差约 {max(1, int(round(left / 60.0)))} 分钟冷却"

    def _event_slot_reason(
        self, state: WorldState, package: EventPackage, now: float
    ) -> str:
        """这件事现在能不能开场：独占 / ambient 各算各的名额，文案也要分得开。"""

        config = self.world.events
        span = package.span if package.span in EVENT_SPANS else SPAN_SCENE
        if package.exclusive:
            busy = self._exclusive_thread(state)
            if busy is not None:
                return f"已经有一件独占的事在进行（{str(busy.get('title') or '那件事')}）"
            # 独占＝占满全局槽：手上还有别的（哪怕是小事）就先别插进来
            live = self._active_threads(state)
            if live:
                title = str(live[0].get("title") or "那件事")
                return f"她手上还有别的事在走（{title}），独占的事插不进来"
            cooldown = self._exclusive_cooldown_reason(state, now)
            if cooldown:
                return cooldown
            return ""
        ambient = self._ambient_threads(state)
        limit = max(0, int(getattr(config, "ambient_max", 2) or 0))
        if limit and len(ambient) >= limit:
            return f"已经有 {len(ambient)} 件小事在同时进行（最多 {limit} 件）"
        # 跨天的线索一天只走一条：两条 days 叠在一起，时间线会乱
        if span == SPAN_DAYS and self._span_thread(state, SPAN_DAYS) is not None:
            return "已经有一条跨天的事在走，不能再开一条"
        return ""

    def _note_thread_closed(
        self, state: WorldState, thread: dict[str, Any], now: float
    ) -> None:
        """统一收尾：清掉挂起与下次推进时间，独占还要留一段冷却。"""

        if not isinstance(thread, dict):
            return
        was_exclusive = thread_exclusive(thread)
        thread["status"] = "closed"
        thread["closed_at"] = float(now)
        thread["pending_followup"] = ""
        thread["next_step_at"] = 0.0
        if was_exclusive:
            state.last_exclusive_closed_at = float(now)

    def _wake_dormant_threads(self, state: WorldState, now: float) -> int:
        """把睡够了的跨天线索叫醒（``days`` 档不因为超时就硬删）。"""

        hours = float(getattr(self.world.events, "days_wake_hours", 12.0) or 0.0)
        gap = max(0.0, hours) * 3600.0
        woken = 0
        for thread in self._active_threads(state):
            if thread_status(thread) != THREAD_DORMANT:
                continue
            steps_limit, _minutes_limit = self._event_span_limits(thread_span(thread))
            if steps_limit and len(list(thread.get("steps") or [])) >= steps_limit:
                self._note_thread_closed(state, thread, now)
                continue
            slept = float(now) - float(
                thread.get("dormant_at") or thread.get("updated_at") or 0.0
            )
            if slept < gap:
                continue
            if not str(thread.get("pending_followup") or "").strip():
                continue
            thread["status"] = "open"
            thread["dormant_at"] = 0.0
            thread["next_step_at"] = float(now)
            thread["updated_at"] = float(now)
            woken += 1
            self._log("debug", f"跨天线索醒过来了：{thread.get('title') or thread.get('id')}")
        return woken

    def _event_weight_factors(self, state: WorldState, now: float) -> dict[str, float]:
        """掷骰前的系数：地点（含户外结构加权） × 动作（含所有持续动作） × 独占冲突。"""

        node = self.world.node_map().get(str(getattr(state, "node_id", "") or ""))
        action = state.current_action or {}
        action_id = str(action.get("type") or "")
        action_def = self.world.action_map().get(action_id) if action_id else None
        is_outdoor = not self.world.is_home_zone(str(getattr(state, "node_id", "") or ""))
        exclusive_active = self._exclusive_thread(state) is not None
        return {
            "place": place_factor(
                getattr(node, "name", ""),
                getattr(node, "id", ""),
                is_outdoor=is_outdoor,
            ),
            "action": action_factor(
                str(action.get("desc") or ""),
                action_id,
                category=str(getattr(action_def, "category", "") or ""),
                action_id=action_id,
            ),
            # 已有未结事件时不应反过来暴增「开新事件」的频率（旧线索推进走 _continue_thread）
            "unresolved": 1.0,
            "conflict": conflict_factor(exclusive_active=exclusive_active),
            "dampen": ambient_dampen_factor(exclusive_active=exclusive_active),
        }

    def _thread_critical(self, thread: dict[str, Any] | None) -> bool:
        """这条事件是不是"危险 / 紧急"（日程要让路）。"""

        root = (thread or {}).get("root") or {}
        return bool(root.get("critical"))

    def _thread_package(
        self, thread: dict[str, Any] | None, *, source: str = "pool"
    ) -> EventPackage | None:
        """这条线索**此刻正在演的那一幕**的包。

        阶段 E1：``root`` 是开局的前提（不可变），``current_step`` 才是现在这一幕。
        帮助、超时、第二幕都必须看 ``current_step``；老数据没有它就回落到 ``root``。
        """

        return event_from_payload(current_step_payload(thread), source=source)

    def _advance_thread_phase(
        self, thread: dict[str, Any] | None, phase: str, *, now: float = 0.0
    ) -> bool:
        """把线索推进到某个阶段；同相重复调用是幂等的。

        模型只能提议，能不能往前走由这里说了算（阶段 E2）。万一旧数据停在某个
        对不上的阶段，只要方向是往后的就更正过去——状态机不该把一件卡死。
        """

        if not isinstance(thread, dict):
            return False
        target = str(phase or "").strip()
        if target not in EVENT_PHASES:
            return False
        if str(thread.get("phase") or "") == target:
            return True
        if advance_phase(thread, target, now=now):
            return True
        current = thread_phase(thread)
        try:
            forward = EVENT_PHASES.index(target) > EVENT_PHASES.index(current)
        except ValueError:
            forward = False
        if not forward:
            self._log("debug", f"事件阶段不能从 {current} 走到 {target}，这一步按原样留着")
            return False
        thread["phase"] = target
        if target == PHASE_CLOSED:
            thread["status"] = "closed"
            thread["pending_followup"] = ""
            thread["next_step_at"] = 0.0
            if now:
                thread["closed_at"] = float(now)
        self._log("debug", f"事件阶段 {current} → {target}（旧数据更正值）")
        return True

    def _event_place(self, package: EventPackage, state: WorldState) -> tuple[str, str]:
        """这件事发生在哪：``(记忆用的地点键, 人话名字)``。

        世界里的节点事件（锅盖卡死→厨房）用节点 id；地图外的事（逛街、坐车）用
        ``outside:场景名``——**不能拿她的物理位置顶替**，否则"在窗边"会把逛街的事记进窗边，
        以后按地点根本搜不到。
        """

        node_map = self.world.node_map()
        raw = str(package.place or "").strip()
        if raw and raw in node_map:
            node = node_map[raw]
            return raw, str(package.place_name or node.name or raw)
        # 生成器给的是人话地名时，先把「外面·商业街」这种拆出来找节点
        for key, node in node_map.items():
            name = str(node.name or "")
            if raw and (raw == name or raw == key):
                return key, name or key
            if package.place_name and package.place_name == name:
                return key, name or key
        external = str(package.place_name or raw or package.scene or "").strip()
        if external:
            return f"outside:{external}", external
        # 都没有就退回她此刻所在的地方（老事件 / 池子里的条目）
        node = node_map.get(state.node_id)
        return state.node_id, str(node.name if node is not None else state.node_id)

    def _event_place_line(self, thread: dict[str, Any] | None) -> str:
        """这件事发生在哪（给提示词里那一行用）。"""

        item = thread or {}
        root = item.get("root") or {}
        for source in (root, item):
            name = str(source.get("place_name") or "").strip()
            if name:
                return name
            place = str(source.get("place") or "").strip()
            if place:
                return place.split(":", 1)[-1]
        return ""

    def _journal_time_text(self, at: float, now: float) -> str:
        """她自己的账里的时间标注：今天/昨天/前天 + HH:MM，更早写日期。"""

        try:
            moment = datetime.fromtimestamp(float(at))
            today = datetime.fromtimestamp(float(now))
        except (OverflowError, OSError, ValueError):
            return ""
        days = (today.date() - moment.date()).days
        clock = moment.strftime("%H:%M")
        if days <= 0:
            return f"今天 {clock}"
        if days == 1:
            return f"昨天 {clock}"
        if days == 2:
            return f"前天 {clock}"
        return f"{moment.strftime('%m-%d')} {clock}"

    def event_journal(self, state: WorldState, now: float | None = None) -> str:
        """她自己的账（三段），直接进提示词。

        - **我正在经历**：当前那一件事的详细处境；
        - **最近发生在我身上的事**：窗口内的全部事件，按时间从早到晚、每条一行带时间；
        - **有件事我心里还挂着**：挂起中的那件事，一行轻提示。

        末尾再补一段「你排好的日程」：每条写清是什么、上次什么时候跑的、
        下次大概什么时候（一次性日程没有"下次"）。
        """

        moment = float(now if now is not None else self._now())
        config = self.world.events
        if not bool(getattr(config, "enabled", True)):
            return ""
        window = max(0.0, float(getattr(config, "recent_window_hours", 24.0) or 0.0)) * 3600.0
        limit = max(0, int(getattr(config, "recent_max_lines", 8) or 0))
        threads = [item for item in list(state.event_threads or []) if isinstance(item, dict)]
        active = self._active_thread(state)
        suspended = active is not None and self._thread_suspended(state, active, moment)
        detailed = active if (active is not None and not suspended) else None
        detailed_id = str((detailed or {}).get("id") or "")

        recent: list[dict[str, Any]] = []
        for item in threads:
            if str(item.get("id") or "") == detailed_id:
                continue
            stamp = float(item.get("closed_at") or item.get("updated_at") or item.get("opened_at") or 0.0)
            if window and moment - stamp > window:
                continue
            recent.append(item)
        recent.sort(key=lambda item: float(item.get("updated_at") or item.get("opened_at") or 0.0))
        # 条数超了：先顶掉微事件（最旧的），再顶最旧的
        if limit and len(recent) > limit:
            drop = len(recent) - limit
            light = [item for item in recent if str(item.get("tier") or "") == TIER_MICRO]
            dropped: list[str] = []
            for item in light:
                if len(dropped) >= drop:
                    break
                dropped.append(str(item.get("id") or ""))
            for item in recent:
                if len(dropped) >= drop:
                    break
                key = str(item.get("id") or "")
                if key not in dropped:
                    dropped.append(key)
            recent = [item for item in recent if str(item.get("id") or "") not in dropped]

        blocks: list[str] = []
        if detailed is not None:
            head = f"# 我正在经历（{self._journal_time_text(float(detailed.get('opened_at') or moment), moment)}"
            place = self._event_place_line(detailed)
            if place:
                head += f" · {place}"
            head += "）"
            lines = [f"{detailed.get('title') or '一件事'}：{str(current_step_payload(detailed).get('hook') or '')}"]
            for step in thread_step_lines(detailed)[-3:]:
                lines.append(f"- {step}")
            pend = str(detailed.get("pending_followup") or "").strip()
            if pend:
                lines.append(f"- 还没完：{pend}")
            blocks.append(head + "\n" + "\n".join(lines))
        if recent:
            rows = []
            for item in recent:
                stamp = float(item.get("updated_at") or item.get("opened_at") or 0.0)
                when = self._journal_time_text(stamp, moment)
                place = self._event_place_line(item)
                title = str(item.get("title") or "").strip()
                text = str(item.get("line") or "").strip()
                if title and text and title not in text:
                    text = f"{title}：{text}"
                elif not text:
                    text = title or "一件事"
                rows.append(f"- {when}　{'（' + place + '）' if place else ''}{text}")
            blocks.append(
                "# 最近发生在我身上的事（按时间从早到晚，都是**你自己经历**的）\n"
                + "\n".join(rows)
                + "\n（提到时间时说人话：今天 / 昨天 / 前几天，别报数字）"
            )
        open_ones = [
            item
            for item in threads
            if str(item.get("status") or "open") == "open"
            and str(item.get("id") or "") != detailed_id
            and bool(getattr(config, "open_thread_hint", True))
            and (not window or moment - float(item.get("updated_at") or item.get("opened_at") or 0.0) <= window)
        ]
        if open_ones:
            rows = []
            for item in open_ones[:3]:
                place = self._event_place_line(item)
                head = str(item.get("title") or "一件事")
                if place:
                    head += f"（{place}）"
                note = str(item.get("pending_followup") or "").strip() or "还没弄清楚"
                rows.append(f"- {head}：{note}")
            blocks.append("# 有件事我心里还挂着（不用现在提，别反复念叨）\n" + "\n".join(rows))

        plan = self.schedule_journal(state, moment)
        if plan:
            blocks.append(plan)
        return "\n\n".join(blocks)

    def schedule_journal(self, state: WorldState, now: float | None = None) -> str:
        """「你排好的日程」：是什么、上次什么时候跑的、下次什么时候（一次性没有“下次”）。"""

        items = [
            item
            for item in list(getattr(self.schedules, "schedules", None) or [])
            if bool(getattr(item, "enabled", True))
        ]
        if not items:
            return ""
        moment = datetime.fromtimestamp(float(now if now is not None else self._now()))
        last_map = dict(getattr(state, "schedule_last_fired", None) or {})
        rows: list[str] = []
        for item in items:
            bits: list[str] = []
            note = str(getattr(item, "note", "") or "").strip()
            when = str(getattr(item, "time", "") or "").strip()
            once = bool(getattr(item, "once", False))
            days = [str(day) for day in (getattr(item, "days", None) or [])]
            if once:
                date = str(getattr(item, "date", "") or "").strip()
                label = date or "下一次到点就跑"
                bits.append("只做这一次（" + label + " " + when + "）")
            else:
                day_text = "每天" if (not days or len(days) >= 7) else "、".join(days)
                bits.append(f"{day_text} {when}")
            if note:
                bits.append(f"做什么：{note}")
            last = float(last_map.get(str(getattr(item, "id", "") or "")) or 0.0)
            bits.append("上次：" + (self._ago_text(max(0.0, float(self._now()) - last)) if last > 0 else "还没跑过"))
            if not once:
                nxt = self._next_time_text(item, moment)
                if nxt:
                    bits.append("下次：" + nxt)
            rows.append("- " + "；".join(bits))
        return "# 你排好的日程\n" + "\n".join(rows[:8])

    def _next_time_text(self, schedule: Any, moment: datetime) -> str:
        """这条日程下一次什么时候：今天/明天/N 天后 + 时间。"""

        try:
            hour, minute = (int(part) for part in str(schedule.time).split(":")[:2])
        except (TypeError, ValueError):
            return ""
        days = [str(day) for day in (schedule.days or [])]
        for offset in range(0, 8):
            when = (moment + timedelta(days=offset)).replace(
                hour=hour, minute=minute, second=0, microsecond=0
            )
            if when <= moment:
                continue
            if days and self.WEEKDAY_KEYS[when.weekday()] not in days:
                continue
            label = "今天" if offset == 0 else ("明天" if offset == 1 else f"{offset} 天后")
            return f"{label} {hour:02d}:{minute:02d}"
        return ""

    def _thread_suspended(
        self, state: WorldState, thread: dict[str, Any] | None, now: float
    ) -> bool:
        """这件事是不是"挂起"了：不在等群友回应、下一步还要等很久。

        挂起的那件不占「我正在经历」那一段——中间那几小时她在做饭看书，不该被它绑着。
        """

        if not isinstance(thread, dict):
            return False
        info = state.pending_help or {}
        if str(info.get("state") or "") in ("queued", "active", "idle"):
            return False  # 正在等群友回话（或排队顺带提），算"正在经历"
        when = float(thread.get("next_step_at") or 0.0)
        if when <= 0:
            return False
        minutes = max(0, int(getattr(self.world.events, "suspend_after_minutes", 30) or 0))
        if minutes <= 0:
            return False
        return (when - float(now)) > minutes * 60.0

    async def _event_time_weather(self) -> tuple[str, str]:
        """取事件生成所需的当前时段与天气文字（容错测试桩）。"""

        time_str = ""
        try:
            ts = float(self._event_time())
            tz = self._resolve_tz() if hasattr(self.world, "timezone") else None
            dt = (
                datetime.fromtimestamp(ts, tz=tz)
                if tz is not None
                else datetime.fromtimestamp(ts)
            )
            time_str = f"现在是：{clock_text(dt)}"
        except Exception:  # noqa: BLE001 - 桩对象缺 clock/timezone 时不阻断生成
            time_str = ""

        weather_str = ""
        try:
            if (
                hasattr(self, "weather_line")
                and getattr(self.world, "weather", None) is not None
            ):
                weather_str = str(await self.weather_line() or "").strip()
        except Exception:  # noqa: BLE001 - 天气接口不可用时不阻断事件生成
            weather_str = ""
        return time_str, weather_str

    @staticmethod
    def _event_retry_feedback(
        issues: list[str],
        candidate: EventPackage | None,
        node: NodeDef | None,
    ) -> str:
        """把质检失败原因翻译成具体修改指令，喂给重生成这一轮。"""

        if candidate is None:
            return "- 上一稿未输出合法的单个 JSON 对象；这次请严格按模板只输出一个 JSON 对象，不要解释或 Markdown。"
        here = str(getattr(node, "name", "") or "").strip() or "当前地点"
        where = str(candidate.place_name or candidate.place or "").strip() or "别处"
        mapping = {
            "hook_too_short": "- hook 太短或太空洞，请写清具体的动作、物件或冲突画面（至少 8 字以上）。",
            "hook_meta": "- title 或 hook 中出现了「选项/判定/概率/事件/系统/提示/骰子」等机制词，请改成纯生活化的故事描写。",
            "place_mismatch": f"- 事件内容提到了与地点「{where}」不符的其他地名，请改回发生在「{here}」并保持 place_name 与内容一致。",
            "no_link": f"- 上一稿把 place_name 设成了别处（{where}），但内容与当前动作或最近聊天无关；请优先改成在「{here}」就地发生，并把 place_name 写成「{here}」。",
            "no_lead": "- 补全 lead：用一句话说明这件事是怎么来的，且不要与 hook 重复。",
            "lead_repeats_hook": "- lead 不能复述 hook：lead 写前因（本来在做什么），hook 写这一刻发生了什么。",
        }
        lines = [mapping[code] for code in issues if code in mapping]
        return "\n".join(lines)

    async def _generate_event_package(
        self,
        state: WorldState,
        node: NodeDef | None,
        *,
        tier: str,
        seed: str = "",
        thread: dict[str, Any] | None = None,
        genre: dict[str, Any] | None = None,
        recap: bool = False,
    ) -> EventPackage | None:
        """让打杂 / 生成器模型现编一件（提示词是裁剪过的，不带世界规则与动作表）。

        T15-S1：编的时候带上「她此刻在做什么」和最近几条对话摘要，并要求模型给出
        ``stake``；出包后过一道质量闸，不过就带修正提示重生成一次（**只一次**），
        再不过就用最保守的中性描述——不静默丢掉这一轮。重生成次数记进 ``event_log``。
        """

        config = self.world.events
        llm = self.creator_llm or self.helper_llm
        if llm is None:
            return None
        current_action = self._event_current_action_line(state)
        try:
            chat_summary = str(self.chat_summary_for(state, state.session_id) or "").strip()
        except Exception:  # noqa: BLE001 - 摘要坏了不该挡住事件生成
            chat_summary = ""
        time_line, weather_line = await self._event_time_weather()
        pronoun = pronounce_for(getattr(self.world, "gender", "female"))
        persona_brief = await self.event_persona_brief(state.session_id)
        scene_line = self.prompts.scene_compact(node)
        state_line = self._state_persona_line(state, node)
        digest = thread_digest(thread) if thread else ""
        if digest and recap:
            digest = (
                f"{digest}\n"
                "注意：她现在已经不在刚才发生这件事的地方了，这一步要按"
                "「想起来 / 复盘 / 顺手再处理」来写，别假设她人还在原处。"
            )
        recent_titles = list(state.event_recent_titles or [])
        red_lines = list(getattr(config, "red_lines", []) or [])
        sampled_genre = self._sample_genre(genre) if genre else None
        genre_scale = str(getattr(config, "genre_scale", "") or "")
        recent_hooks = self._event_recent_hooks(state)
        recent_memories = [
            str(getattr(item, "content", "") or "")
            for item in self.memory.recall(
                session_id=state.session_id,
                persona_id="",
                node_id=state.node_id,
                limit=4,
            )
        ]

        attempts = 0
        package: EventPackage | None = None
        issues: list[str] = []
        regenerated = False
        retry_feedback = ""
        while attempts < 2:
            attempts += 1
            system, prompt = self.prompts.build_event_package_prompt(
                persona_brief=persona_brief,
                scene_line=scene_line,
                state_line=state_line,
                thread_digest=digest,
                recent_titles=recent_titles,
                red_lines=red_lines,
                seed=seed,
                tier=tier,
                genre=sampled_genre,
                genre_scale=genre_scale,
                recent_hooks=recent_hooks,
                recent_memories=recent_memories,
                chat_summary=chat_summary,
                current_action=current_action,
                time_line=time_line,
                weather_line=weather_line,
                retry_feedback=retry_feedback,
                pronoun=pronoun,
            )
            try:
                reply = await self._ask_creator(state.session_id, system, prompt)
            except Exception as exc:
                self._log("debug", f"生成事件失败：{exc}")
                reply = ""
            candidate = parse_event_package(reply or "", source="user" if seed else "llm")
            if candidate is None:
                # 解析不出东西：可能是模型抽风，带提示留一次重试机会
                retry_feedback = self._event_retry_feedback([], None, node)
                continue
            candidate.tier = tier
            package = candidate
            issues = self._event_quality_issues(
                candidate,
                state,
                node,
                current_action=current_action,
                chat_summary=chat_summary,
            )
            if not [item for item in issues if item in EVENT_QUALITY_FATAL]:
                break
            if attempts == 1:
                regenerated = True
                retry_feedback = self._event_retry_feedback(issues, candidate, node)
                continue
            # 第二次还不过闸：不丢这一轮，留一件最保守、但至少中性的事
            package = self._conservative_event_package(candidate, state, node)
            package.tier = tier
        if package is None:
            return None
        self._ensure_event_stake(package)
        self._ensure_event_lead(package, state, node)
        if regenerated or [item for item in issues if item in EVENT_QUALITY_FATAL]:
            await self._log_event(
                state,
                "event_generation",
                {
                    "tier": tier,
                    "attempts": attempts,
                    "regenerated": bool(regenerated),
                    "quality": list(issues),
                    "title": str(package.title or "")[:40],
                },
            )
        return package

    def _event_current_action_line(self, state: WorldState) -> str:
        """她此刻手上正在做的事（生成事件时要求"接得上这里"）。"""

        current = dict(getattr(state, "current_action", None) or {})
        desc = str(current.get("desc") or current.get("type") or "").strip()
        target = str(current.get("target") or "").strip()
        if desc and target:
            return f"{desc}（对象：{target}）"
        return desc

    def _event_failure_lines(self, state: WorldState) -> str:
        """她最近没成的事（一行一条，最多 3 条）：抉择提示词里用来压住"失败无所谓"。"""

        rows = [
            " ".join(str(item).split())
            for item in list(getattr(state, "event_fail_notes", None) or [])
            if str(item).strip()
        ]
        return "\n".join(f"- {row}" for row in rows[-3:])

    def _note_event_failure(
        self, state: WorldState, package: EventPackage, settlement: Any
    ) -> None:
        """把一件没成的事记进 ``event_fail_notes``（只给提示词用，最多 5 条）。"""

        outcome = " ".join(str(getattr(settlement, "outcome", "") or "").split())[:60]
        title = " ".join(str(getattr(package, "title", "") or "").split()) or "这件事"
        state.event_fail_notes = [
            *list(getattr(state, "event_fail_notes", None) or []),
            f"{title}：{outcome or '没成'}",
        ][-5:]

    def _event_stake_of(self, package: EventPackage) -> str:
        """这件事的赌注：优先用模型写的 ``stake``，没有再退回 ``followup.fail``。

        旧事件包 / 测试包里没有 ``stake``：``followup.fail`` 本来就是"没成会怎样"，
        天然等价于"输了会失去什么"，不必为此多调一次模型。
        """

        stake = " ".join(str(getattr(package, "stake", "") or "").split())[:30]
        if stake:
            return stake
        derived = " ".join(str((package.followup or {}).get("fail") or "").split())[:30]
        return derived

    def _ensure_event_stake(self, package: EventPackage) -> str:
        """保证包上有一个非空、非套话的 stake（写回 ``package.stake``）。"""

        stake = self._event_stake_of(package)
        if not stake or any(word in stake for word in EVENT_STAKE_CLICHES):
            stake = EVENT_NEUTRAL_STAKE
        package.stake = stake
        return stake

    def _ensure_event_lead(
        self,
        package: EventPackage,
        state: WorldState,
        node: NodeDef | None,
    ) -> str:
        """保证包上有一条能单独读懂的来路（写回 ``package.lead``；用户 2026-10-28）。

        以前事件只有 ``hook``（"这一刻发生了什么"），讲出去就是半句话：听众不知道
        她本来在干什么、这东西是从哪儿冒出来的。这里按可信程度依次退：
        模型写的 ``lead`` → 它的 ``scene``（本来就是"她此刻在哪、在做什么"）→
        「她在某地待着、手边的事还没完」。**退到最后一档也总比半句话强**，
        所以这条不进重生成闸，只补值。
        """

        hook = " ".join(str(package.hook or "").split())
        lead = " ".join(str(package.lead or "").split())
        if lead and lead != hook:
            package.lead = lead
            return lead
        scene = " ".join(str(package.scene or "").split())
        if scene and scene != hook:
            package.lead = scene
            return scene
        _key, place_name = self._event_place(package, state)
        where = str(place_name or getattr(node, "name", "") or "").strip() or "手边"
        p = pronounce_for(getattr(self.world, "gender", "female"))
        package.lead = f"{p}本来在{where}待着，手边的事还没做完"
        return package.lead

    @staticmethod
    def _event_text_links(text: str, haystack: str) -> bool:
        """``text`` 和 ``haystack`` 之间有没有可指认的关联（整段命中或二字重叠）。"""

        source = "".join(str(text or "").split())
        target = "".join(str(haystack or "").split())
        if not source or not target:
            return False
        if source[:12] in target:
            return True
        grams = {source[index : index + 2] for index in range(max(0, len(source) - 1))}
        return any(gram in target for gram in grams)

    def _event_quality_issues(
        self,
        package: EventPackage,
        state: WorldState,
        node: NodeDef | None,
        *,
        current_action: str = "",
        chat_summary: str = "",
    ) -> list[str]:
        """质量闸：这一件事够不够具体、有画面、跟地点和手头的事接得上。

        返回问题代号；只有 ``EVENT_QUALITY_FATAL`` 里的才值得重生成，
        其余（``no_stake`` 之类）补一个中性值就行。
        """

        issues: list[str] = []
        hook = " ".join(str(package.hook or "").split())
        title = " ".join(str(package.title or "").split())
        lead = " ".join(str(package.lead or "").split())
        if len(hook) < 6:
            issues.append("hook_too_short")
        # 来路（用户 2026-10-28）：只有 hook 的事件讲出去就是半句话。微事件只进
        # 记忆、不进聊天，允许省略；小事件/大事件必须能一句话说清它是怎么来的。
        if str(getattr(package, "tier", "") or "") != "micro" and len(lead) < 8:
            issues.append("no_lead")
        if lead and hook and lead == hook:
            issues.append("lead_repeats_hook")
        if any(word in hook or word in title for word in EVENT_HOOK_META_WORDS):
            issues.append("hook_meta")
        _key, place_name = self._event_place(package, state)
        if not str(place_name or "").strip():
            issues.append("no_place")
        else:
            # 地点自洽：hook 里点了**另一个**地点名，说的却不是这里 → 对不上
            for item in list(getattr(self.world, "nodes", None) or []):
                name = str(getattr(item, "name", "") or "").strip()
                if name and name in hook and name not in str(place_name):
                    issues.append("place_mismatch")
                    break
        stake = self._event_stake_of(package)
        if not stake:
            issues.append("no_stake")
        elif any(word in stake for word in EVENT_STAKE_CLICHES):
            issues.append("stake_cliche")
        haystack = " ".join([hook, str(package.scene or ""), str(package.memory or ""), title])
        # 地点关联：没写地点（默认就在她现在这儿）或写的就是她现在这儿 → 天然自洽。
        # 只有"事情发生在别处"时才要求它跟当前动作 / 最近聊的事有一处指认。
        near = str(getattr(node, "name", "") or state.node_id or "").strip()
        declared = " ".join(str(package.place_name or package.place or "").split())
        place_linked = (not declared) or (bool(near) and (declared in near or near in declared))
        if not place_linked and (str(current_action).strip() or str(chat_summary).strip()):
            linked = bool(place_name) and str(place_name) in haystack
            if not linked and declared:
                # 「她正在去商业街」也算跟这件发生在商业街的事接得上
                linked = declared in "".join(str(current_action).split())
            if not linked:
                linked = any(
                    self._event_text_links(source, haystack)
                    for source in (current_action, str(chat_summary)[-300:])
                    if str(source).strip()
                )
            if not linked:
                issues.append("no_link")
        return issues

    def _conservative_event_package(
        self, package: EventPackage, state: WorldState, node: NodeDef | None
    ) -> EventPackage:
        """两次都不过闸时留下的那一件：地点 + 一个不指向任何因果的小动静。"""

        _key, place_name = self._event_place(package, state)
        where = str(place_name or getattr(node, "name", "") or "").strip() or "手边"
        p = pronounce_for(getattr(self.world, "gender", "female"))
        package.hook = (
            EVENT_NEUTRAL_HOOK.format(where=where)
            if p == "她"
            else f"{where}这边有点小动静，{p}停下来看了看"
        )
        if not str(package.title or "").strip():
            package.title = f"{where}的一点小动静"
        return package

    def _state_persona_line(self, state: WorldState, node: NodeDef | None) -> str:
        """给她/打杂模型看的一行状态（人话）。"""

        bits = [
            f"地点：{node.name if node else state.node_id or '未知'}",
            f"心情：{state.mood}",
            f"精力 {'不错' if state.energy > 0.6 else ('一般' if state.energy > 0.3 else '很低')}",
        ]
        current = state.current_action or {}
        if current:
            desc = str(current.get("desc") or current.get("type") or "")
            if desc:
                bits.append(f"正在做：{desc}")
        if state.storm:
            bits.append("有点上头")
        return "；".join(bits)

    async def _maybe_run_event(
        self, state: WorldState, node: NodeDef | None, outcome: TickOutcome
    ) -> None:
        """tick 里的那一步：先推进等待中的求助，再看要不要出事。"""

        config = self.world.events
        if not bool(getattr(config, "enabled", True)):
            return
        now = self._event_time()
        self._ensure_abilities(state)
        # 掷骰时钟每 tick 都推进：过去的就让它过去，不攒"欠账"
        gap = self._event_roll_gap_hours(state, now)
        await self._advance_pending_help(state, node, outcome, now)

        # 有线索等着续：接着演下一步
        if await self._continue_thread(state, node, outcome, now):
            return

        # 挂起的跨天线索睡够了就重新接上（它本来就在，不算新事件）
        self._wake_dormant_threads(state, now)

        # 名额全满了就先别掷骰：独占在走、小事也占满，掷出来也开不了场
        ambient_limit = max(0, int(getattr(config, "ambient_max", 2) or 0))
        if (
            self._exclusive_thread(state) is not None
            and ambient_limit
            and len(self._ambient_threads(state)) >= ambient_limit
        ):
            self._log("debug", "这次不安排事件：独占和保底的小事都还在走")
            return

        blocked = self._event_block_reason(state, now)
        if blocked:
            self._log("debug", f"这次不安排事件：{blocked}")
            return
        # 两件事之间硬性隔开：刚完结又来一件，群里看着就像在刷
        gap_blocked = self._event_gap_reason(state, now)
        if gap_blocked:
            self._log("debug", f"这次不安排事件：{gap_blocked}")
            return
        tier, roll_info = self._roll_event_tier(state, now, gap)
        if not tier:
            self._last_roll_info = roll_info
            return
        await self._start_event(
            state, node, outcome, tier=tier, source="roll", roll_info=roll_info
        )

    async def _start_event(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        *,
        tier: str,
        seed: str = "",
        source: str = "roll",
        thread: dict[str, Any] | None = None,
        roll_info: dict[str, float] | None = None,
    ) -> None:
        """开一件新事（或者给已有线索接上一步）。"""

        config = self.world.events
        package: EventPackage | None = None
        now = self._event_time()
        retry = bool(getattr(config, "retry_on_fail", True))
        genre: dict[str, Any] | None = None
        if seed:
            # 用户投递的事件：照着他给的种子现编一件
            package = await self._generate_event_package(
                state, node, tier=tier, seed=seed, thread=thread, genre=None
            )
            if package is None and retry:
                # 失败允许一次重试：模型偶尔只是这一把没写对（T15-S2）
                self._log("debug", "事件包没生成出来，重试一次")
                package = await self._generate_event_package(
                    state, node, tier=tier, seed=seed, thread=thread, genre=None
                )
            if package is None:
                package = self._seed_package(seed, tier=tier)
        else:
            # 题材由代码按权重掷（模型只会挑自己偏好的那类写），每一件都临场生成
            genre = self._pick_genre(state, tier)
            package = await self._generate_event_package(
                state, node, tier=tier, thread=thread, genre=genre
            )
            if package is None and retry:
                self._log("debug", "事件包没生成出来，重试一次")
                package = await self._generate_event_package(
                    state, node, tier=tier, thread=thread, genre=genre
                )
        if package is None:
            # 重试也没成（没配模型 / 模型没给出可用的包）：这一轮就当没出事
            self._log("debug", "事件生成没拿到可用的包，这次跳过")
            await self._log_event(
                state,
                "event_skip",
                {"tier": tier, "note": "生成模型没给出可用的事件包"},
                outcome=outcome,
            )
            return

        if thread is None:
            # 名额在**生成之后**判：独占 / 可并存是事件包自己声明的（T15-S2）
            blocked = self._event_slot_reason(state, package, now)
            if blocked:
                self._log("debug", f"这件事开不了场：{blocked}")
                await self._log_event(
                    state,
                    "event_blocked",
                    {
                        "title": package.title,
                        "tier": tier,
                        "span": package.span,
                        "exclusivity": package.exclusivity,
                        "note": blocked,
                    },
                    outcome=outcome,
                )
                return

        if thread is None:
            place_key, place_name = self._event_place(package, state)
            package.place = place_key
            package.place_name = place_name
            thread = new_thread(package, now=self._event_time(), scope=SCOPE_SESSION)
            state.event_threads = [*list(state.event_threads or []), thread][-6:]
            # 微事件走独立静默冷却，不再占用 small/big 的 min_gap_minutes 间隔
            if package.tier == TIER_MICRO:
                micro_map = getattr(self, "_last_micro_event_at", None)
                if not isinstance(micro_map, dict):
                    micro_map = {}
                    self._last_micro_event_at = micro_map
                micro_map[self.state_key(state.session_id)] = self._event_time()
            else:
                state.last_event_started_at = self._event_time()
            # 刚生成出来的包先算"验证过"：能不能做、要不要人帮忙由代码判（阶段 E2）
            self._advance_thread_phase(thread, PHASE_VALIDATED, now=self._event_time())
        else:
            # 续线：只换"现在正在演的那一幕"，**初始前提 root 不动**（计划 §9 E1）。
            # 以前这里直接覆盖 root，于是"她当初遇到的是什么"被后来的一幕顶掉了。
            now = self._event_time()
            set_current_step(thread, package, now=now)
            self._advance_thread_phase(thread, PHASE_DISCUSSING, now=now)

        if package.title:
            state.event_recent_titles = [
                *list(state.event_recent_titles or []),
                package.title,
            ][-10:]
        genre_name = str((genre or {}).get("name") or "").strip()
        if genre_name:
            thread["genre"] = genre_name
            state.event_recent_genres = [
                *list(state.event_recent_genres or []),
                genre_name,
            ][-8:]
            # 题材冷却的账：同一个题材用完之后要过一会儿才允许再抽中
            state.event_genre_at = {
                **dict(getattr(state, "event_genre_at", None) or {}),
                genre_name: self._event_time(),
            }

        await self._log_event(
            state,
            "event",
            {
                "title": package.title,
                "hook": package.hook,
                "node": state.node_id,
                "tier": package.tier,
                "kind": package.kind,
                "span": package.span,
                "exclusivity": package.exclusivity,
                "imagined": package.mode == MODE_IMAGINED,
                "need_help": package.needs_help,
                "source": package.source or source,
                "thread": thread.get("id"),
                "genre": genre_name or str(thread.get("genre") or ""),
                "critical": bool(package.critical),
                # 掷骰明细：时间差、当时的概率、掷出的值（排查"为什么突然连出两件"用）
                "roll": dict(roll_info or {}),
            },
            outcome=outcome,
        )

        if package.tier == TIER_MICRO or not package.options:
            await self._settle_micro(state, outcome, thread, package)
            return
        await self._run_event_step(state, node, outcome, thread, package)

    def _seed_package(self, seed: str, *, tier: str = "small") -> EventPackage:
        """用户投递的种子没有模型可用时的兜底：给三个通用选项。"""

        text = " ".join(str(seed or "").split())
        return event_from_payload(
            {
                "title": text[:16],
                "scene": "",
                "hook": text,
                "tier": tier,
                "kind": KIND_SOLO,
                "options": [
                    {"desc": "硬着头皮上", "abilities": ["composure"]},
                    {"desc": "换个更稳的办法", "abilities": ["wits"]},
                    {"desc": "先放一放", "no_check": True},
                ],
            },
            source="user",
        ) or EventPackage(title=text[:16], hook=text, tier=tier)

    def _cached_decision(self, thread: dict[str, Any]) -> Decision | None:
        """把线索里存的那次抉择还原出来（超时自己收尾时要用）。"""

        raw = thread.get("decision") if isinstance(thread, dict) else None
        if not isinstance(raw, dict):
            return None
        return Decision(
            pick=int(raw.get("pick") or -1),
            desc=str(raw.get("desc") or ""),
            abilities=[str(name) for name in list(raw.get("abilities") or [])],
            difficulty_delta=float(raw.get("difficulty_delta") or 0.0),
            no_check=bool(raw.get("no_check")),
            reason=str(raw.get("reason") or ""),
            say=dict(raw.get("say") or {}),
            send_to=str(raw.get("send_to") or ""),
        )

    async def _run_event_step(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        thread: dict[str, Any],
        package: EventPackage,
        *,
        second_round: bool = False,
        suggestions: Any = None,
        recap: bool = False,
    ) -> None:
        """一步事件：她抉择 →（求助 or 判定）→ 结算。"""

        options = self._render_options(state, package)
        # 这一幕开始了：她正在琢磨这件事（阶段 E2 的状态机由代码推进）
        self._advance_thread_phase(thread, PHASE_DISCUSSING, now=self._event_time())
        scene_note = ""
        if recap:
            place = str(thread.get("place_name") or "")
            scene_note = (
                f"这件事发生在{('「' + place + '」') if place else '别处'}，"
                "你现在人在别的地方、只是又想起了它——不要说成自己此刻就在那里，"
                "也别描述现在的环境是那个地方。"
            )
        if self._audience_behind(state, thread):
            # 阶段 E4：这个会话的人还没听过（或只听过前面几幕）——先交代一句再往下演，
            # 别把"他们一直都知道"当成前提。
            note = (
                f"这个会话的人只知道这件事到第 {self._audience_known(state, thread)} 幕"
                f"（现在是第 {thread_revision(thread)} 幕）：开口前先用一两句把前面发生过的"
                "事交代清楚。"
            )
            scene_note = f"{scene_note}\n{note}" if scene_note else note
        action_defs = self._event_action_defs(state, thread)
        action_lines = self.event_action_lines(action_defs)
        # 「先去做点什么」那一轮的预算：她可以连着查几次，查完就得拿主意
        rounds_left = self._event_action_budget(state, thread)
        decision = default_decision(package)
        step_contribs = current_step_contributions(thread, step=self._event_step_no(thread))
        trust_block = build_event_trust_block(self.profiles, state.session_id)
        sugg_text = (
            annotate_suggestions_with_trust(
                self.profiles, state.session_id, step_contribs, suggestions.prompt_block()
            )
            if suggestions is not None
            else ""
        )
        while True:
            allow_act = bool(action_lines) and rounds_left > 0 and not second_round
            system, prompt = self.prompts.build_event_decision_prompt(
                persona_text=await self._persona_text(state.session_id),
                title=package.title,
                hook=package.hook,
                options=options,
                state_line=self._state_persona_line(state, node),
                ability_line=self.abilities_line(state),
                suggestions=sugg_text,
                second_round=second_round,
                scene_note=scene_note,
                action_lines=action_lines if allow_act else "",
                observations=self._event_observation_text(thread),
                act_rounds_left=rounds_left,
                session_directory=self.session_directory(state),
                stake=self._event_stake_of(package),
                tier=str(getattr(package, "tier", "") or ""),
                failures=self._event_failure_lines(state),
                trust_block=trust_block,
            )
            reply = await self._ask_llm(state.session_id, system, prompt)
            outcome.llm_calls += 1
            parsed = parse_decision(
                reply or "",
                package,
                allowed_actions={item.id for item in action_defs} if allow_act else set(),
            )
            decision = parsed or default_decision(package)
            if decision.phase != PHASE_ACT or not decision.actions or not allow_act:
                break
            await self._run_event_action(state, node, outcome, thread, package, decision)
            rounds_left -= 1
        # 这件事她想说给谁听：她自己挑，挑不出来就留在原来的落点上
        raw_target = str(decision.send_to or "").strip()
        if raw_target:
            picked = self.resolve_send_to(
                state, raw_target, fallback="", here=str(outcome.home() or "")
            )
            if picked:
                outcome.session_id = picked
            else:
                outcome.notes.append(
                    f"她本来想跟「{raw_target}」说这件事，但那儿不在她能说话的地方里"
                )
        thread["decision"] = {
            "pick": decision.pick,
            "desc": decision.desc,
            "abilities": list(decision.abilities),
            # 难度偏移要一起存：超时/重放时用缓存抉择重算判定，丢了它概率就变了
            "difficulty_delta": float(decision.difficulty_delta),
            "no_check": bool(decision.no_check),
            "reason": decision.reason,
            "say": dict(decision.say),
            "send_to": decision.send_to,
        }
        await self._log_event(
            state,
            "event_choice",
            {
                "title": package.title,
                "desc": decision.desc,
                "abilities": "、".join(
                    ABILITY_LABELS.get(name, name) for name in decision.abilities
                ),
                "reason": decision.reason,
            },
            outcome=outcome,
        )
        # 她拿定主意了：方案这一刻算"定了"（阶段 E2），后面迟到的话只能用来讨论
        self._advance_thread_phase(thread, PHASE_COMMITTED, now=self._event_time())

        want_help = (
            bool(getattr(self.world.events, "intervene_enabled", True))
            and not second_round
            and package.tier != TIER_MICRO
            and (bool(decision.ask_help) or bool(package.needs_help))
        )
        defer_to_reply = False
        if want_help:
            blocked = self._help_block_reason(state)
            if blocked:
                # 群里没人接话、或者她正在睡：这句话发出去只会显得莫名其妙，
                # 直接让她自己拿主意（结果照样进记忆和日志）。
                await self._log_event(
                    state,
                    "help",
                    {"title": package.title, "stage": "alone", "note": blocked},
                    outcome=outcome,
                )
                outcome.notes.append(f"没开口求助：{blocked}")
                # 那几句是"求助的话"，不问了就别再拿去当结果说
                # （`Decision.lines` 在没写 success/fail 时会退回 plan）
                decision.say.pop("plan", None)
                want_help = False
            elif self.conversation_active(state):
                is_big_or_critical = (
                    bool(getattr(package, "critical", False))
                    or str(package.tier or "").strip().lower() == TIER_BIG
                )
                if is_big_or_critical:
                    # 大事件或突发急事：正热聊时不独立开一轮插播，先压进下一句被动回复顺带带出
                    defer_to_reply = True
                else:
                    # 方案 B：小事非急事在热聊中不打断聊天，静默自己拿主意
                    await self._log_event(
                        state,
                        "help",
                        {
                            "title": package.title,
                            "stage": "deferred_chat",
                            "note": "正热聊中，非急事自己拿主意不打断",
                        },
                        outcome=outcome,
                    )
                    outcome.notes.append("正热聊中，非急事不打断聊天，她自己拿主意")
                    decision.say.pop("plan", None)
                    want_help = False
        if want_help:
            await self._ask_for_help(
                state,
                node,
                outcome,
                thread,
                package,
                decision,
                defer_to_reply=defer_to_reply,
            )
            return
        await self._resolve_event_step(
            state, node, outcome, thread, package, decision, suggestions=suggestions
        )

    def _render_options(self, state: WorldState, package: EventPackage) -> list[str]:
        """把选项渲染成"带她的主观判断"的人话。不给概率数字。

        T15：每个选项带上它自己的 ``risk``（这个做法没成会失去什么）。没有 risk 的
        旧包不硬造，免得所有选项都挂着同一句空话。
        """

        lines: list[str] = []
        for index, option in enumerate(package.options[:4]):
            abilities = [name for name in option.abilities if name in ABILITIES]
            ability_value = 0.6
            if abilities:
                values = normalize_abilities(state.abilities)
                ability_value = sum(values.get(name, 0.6) for name in abilities) / len(abilities)
            difficulty = max(0.05, min(0.95, float(package.difficulty) + float(option.difficulty)))
            head = f"{index + 1}. {option.desc}"
            risk = str(getattr(option, "risk", "") or "").strip()
            if option.no_check:
                tail = f"，放弃的代价：{risk}" if risk else ""
                lines.append(f"{head}（稳，但这件事就算了{tail}）")
                continue
            probability = check_probability(ability_value, difficulty)
            hint = subjective_hint(
                probability,
                affect=state.affect,
                energy=state.energy,
                composure=normalize_abilities(state.abilities).get("composure", 0.6),
            )
            names = "、".join(ABILITY_LABELS.get(name, name) for name in abilities)
            head_line = f"{head}（{hint}，靠{names or '心性'}）" if abilities else f"{head}（{hint}）"
            if risk:
                head_line = f"{head_line}——没成会失去：{risk}"
            lines.append(head_line)
        if not lines:
            lines = ["1. 硬着头皮上（差不多）", "2. 先放一放（稳）"]
        return lines

    async def _ask_for_help(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        thread: dict[str, Any],
        package: EventPackage,
        decision: Decision,
        *,
        defer_to_reply: bool = False,
    ) -> None:
        """她开口求助：热聊中的急事压进下一句回复；否则发出去并进入活跃等待。"""

        now = self._event_time()
        config = self.world.events
        asked_revision = thread_revision(thread)
        if defer_to_reply:
            queue_cap = max(
                30.0,
                float(getattr(config, "help_queue_max_seconds", 120.0) or 120.0),
            )
            state.pending_help = {
                "thread_id": thread.get("id"),
                "title": package.title,
                "hook": _clip_text(package.hook, 100),
                "lead": _clip_text(package.lead, 80),
                "urgent": bool(getattr(package, "critical", False)),
                "state": "queued",
                "queued_at": float(now),
                "queue_until": float(now) + queue_cap,
                "asked_at": 0.0,
                "active_until": 0.0,
                "idle_until": 0.0,
                "reminder_sent": False,
                "suggestions": [],
                "asked_session": str(state.session_id or ""),
                "asked_revision": asked_revision,
                "asked": "",
            }
            thread["asked_session"] = str(state.session_id or "")
            await self._log_event(
                state,
                "help",
                {
                    "title": package.title,
                    "stage": "queue",
                    "urgent": bool(getattr(package, "critical", False)),
                    "wait_seconds": int(queue_cap),
                    "note": "正热聊中，先压到下一句顺带回复里",
                },
                outcome=outcome,
            )
            outcome.notes.append(f"正热聊中：把求助压到下一句回复顺带提（{package.title}）")
            return
        lines: list[str] = []
        if not self.conversation_active(state):
            # Bug 6d：非热聊才沿用抉择阶段的 plan 台词；正聊着时必须走带 recent_chat 的提示词，
            # 否则会无视刚聊到一半的话题直接生硬插入
            lines = [
                str(item.get("text") or "")
                for item in decision.lines("plan")
                if str(item.get("text") or "").strip()
            ]
        if not lines:
            lines = await self._compose_help_lines(state, package)
        lines = lines[: self._event_say_limit("ask")]
        state.pending_help = {
            "thread_id": thread.get("id"),
            "title": package.title,
            "state": "active",
            "asked_at": float(now),
            "active_until": float(now) + max(30.0, float(getattr(config, "active_seconds", 180.0))),
            "idle_until": 0.0,
            "reminder_sent": False,
            "suggestions": [],
            # 阶段 E4：求助真的发给谁了、那时她知道到第几版——
            # 回执（平台 message id）落在这条 share 记录上，跨群也不会把别人的回应
            # 误算成"接住了这次求助"。
            "asked_session": str(state.session_id or ""),
            "asked_revision": asked_revision,
            # 她当时是怎么问的：等没人接、要写那句自我圆场时得知道上文
            "asked": " / ".join(lines)[:120],
        }
        thread["asked_session"] = str(state.session_id or "")
        thread["asked_revision"] = asked_revision
        self._mark_audience(thread, state.session_id, asked_revision)
        outcome.messages.extend(lines)
        outcome.speech_kind = "event"
        await self._log_event(
            state,
            "help",
            {
                "title": package.title,
                "stage": "ask",
                "text": " / ".join(lines),
                "wait_seconds": int(getattr(config, "active_seconds", 180.0)),
            },
            outcome=outcome,
        )
        state.add_event("event_help", {"title": package.title})
        # 她已经把这件事说给群里了：进入"大家一起商量"的阶段（阶段 E2）
        self._advance_thread_phase(thread, PHASE_DISCUSSING, now=now)
        if not thread.get("deadline"):
            # 等回音也要有期限：到点她自己拿主意（§9 E3 的"超时角色自主选择"）
            set_thread_deadline(
                thread,
                float(now) + max(30.0, float(getattr(config, "active_seconds", 180.0))),
            )

    async def _promote_queued_help_after_reply(
        self, state: WorldState, outcome: Any, session_id: str
    ) -> None:
        """热聊并入回复后，把排队的求助转成正常活跃等待（阶段 E2/E4）。"""

        info = dict(state.pending_help or {})
        if str(info.get("state") or "") != "queued":
            return
        now = self._event_time()
        config = self.world.events
        asked_session = str(session_id or info.get("asked_session") or state.session_id or "")
        thread = self._thread_by_id(state, str(info.get("thread_id") or ""))
        said_text = " / ".join(
            str(item) for item in (outcome.said_messages() or []) if str(item).strip()
        )
        asked_revision = int(info.get("asked_revision") or 0)
        if thread is not None:
            asked_revision = max(asked_revision, thread_revision(thread))
            thread["asked_session"] = asked_session
            thread["asked_revision"] = asked_revision
            self._mark_audience(thread, asked_session, asked_revision)
            self._advance_thread_phase(thread, PHASE_DISCUSSING, now=now)
            if not thread.get("deadline"):
                set_thread_deadline(
                    thread,
                    float(now) + max(30.0, float(getattr(config, "active_seconds", 180.0))),
                )
        active_seconds = max(30.0, float(getattr(config, "active_seconds", 180.0)))
        info.update(
            {
                "state": "active",
                "asked_at": float(now),
                "active_until": float(now) + active_seconds,
                "idle_until": 0.0,
                "reminder_sent": False,
                "asked_session": asked_session,
                "asked_revision": asked_revision,
                "asked": said_text[:120],
            }
        )
        state.pending_help = info
        if asked_session and asked_session == str(getattr(outcome, "session_id", "") or ""):
            outcome.source_id = str(info.get("thread_id") or "")
            outcome.information_revision = asked_revision
        await self._log_event(
            state,
            "help",
            {
                "title": info.get("title") or "",
                "stage": "ask_merged",
                "text": said_text[:200],
                "wait_seconds": int(active_seconds),
            },
            outcome=None,
            target=asked_session or state.session_id,
        )
        state.add_event("event_help", {"title": info.get("title") or ""})

    async def _compose_help_lines(
        self, state: WorldState, package: EventPackage
    ) -> list[str]:
        """求助那两句让她自己说；模型不可用时才用一句兜底。

        以前是代码拼死的一句「有人吗」：不管遇上什么都一样，群里看着像机器人。
        """

        helper = self.helper_llm or self.llm
        hook = _clip_text(package.hook, 60).rstrip("。")
        fallback = [f"{hook}……这可怎么办" if hook else "遇到点事……"]
        if helper is None:
            return fallback
        try:
            system, prompt = self.prompts.build_help_ask_prompt(
                persona_text=await self._persona_text(state.session_id),
                title=package.title,
                hook=package.hook,
                lead=package.lead,
                # 2026-11-02（用户）：求助可以打断正在进行的聊天，但她得先看见
                # 你们正在聊什么，才能自己把话拐过去——不然就是"突然插播"。
                recent_chat=(
                    self.chat_window(state) if self.conversation_active(state) else None
                ),
                trust_block=build_event_trust_block(self.profiles, state.session_id),
                urgent=bool(getattr(package, "critical", False)),
            )
        except Exception:
            return fallback
        reply = await self._ask_helper(state.session_id, system, prompt)
        if not reply:
            return fallback
        lines: list[str] = []
        payload = extract_json_object(reply)
        if isinstance(payload, dict):
            raw = payload.get("lines")
            if isinstance(raw, str):
                raw = [raw]
            lines = [
                " ".join(str(item).split())
                for item in list(raw or [])
                if str(item).strip()
            ]
            # 返回了 JSON 但没有 lines：不要把她自己的乱 JSON 当话发出去
            return [item[:60] for item in lines if item][:2] or fallback
        lines = [" ".join(item.split()) for item in str(reply).splitlines() if item.strip()]
        lines = [item[:60] for item in lines if item][:2]
        return lines or fallback

    def _max_say_lines(self) -> int:
        """事件里她一次最多说几句。

        求助那种"有人吗 / 我这是… / 怎么办啊"要分几条发，所以给得比平时宽松；
        但绝对硬顶拦着，不会刷屏。
        """

        return self._event_say_limit("ask")

    def _help_block_reason(self, state: WorldState) -> str:
        """现在不适合开口求助的原因（空串 = 可以喊）。

        群里没人接话时喊「有人吗」只有一种结果：她在那儿干等，群友看到一句
        没头没尾的话——比她自己把事情办了还奇怪。
        """

        if self._is_asleep(state):
            return "她在睡觉"
        if not self.group_is_alive(state):
            return "群里最近没人说话"
        return ""

    def _event_public_speech(self, state: WorldState) -> bool:
        """事件里的话要不要发到群里。睡着（打盹也算）时只记状态和记忆。"""

        return not self._is_asleep(state)

    def _event_say_limit(self, kind: str = "ask") -> int:
        """这一回她最多说几句（``kind``：``ask`` 求助 / ``result`` 结果 / ``beat`` 心跳）。"""

        config = self.world.events
        try:
            base = int(getattr(config, "max_say_lines", 4) or 4)
        except (TypeError, ValueError):
            base = 4
        try:
            hard = int(getattr(config, "max_say_lines_hard", 6) or 6)
        except (TypeError, ValueError):
            hard = 6
        limit = max(1, min(base, hard))
        if kind == "result":
            # T15-S1：一回合只说一条——事件说完结果就收，不连着发第二句。
            limit = 1
        elif kind == "beat":
            limit = 1
        return limit

    async def _resolve_event_step(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        thread: dict[str, Any],
        package: EventPackage,
        decision: Decision,
        *,
        suggestions: Any = None,
        forced: bool = False,
    ) -> None:
        """判定 + 结算 + 她的话。"""

        now = self._event_time()
        config = self.world.events
        values = normalize_abilities(state.abilities)
        ability = (decision.abilities or ["wits"])[0]
        ability_value = values.get(ability, 0.6)
        # T16：上一次没成留下的**一次性**降难补偿，这里用掉、用完清零。
        retry_bonus = self._take_event_retry_bonus(thread)
        difficulty = max(
            0.05,
            min(
                0.95,
                float(package.difficulty)
                + float(decision.difficulty_delta)
                - float(retry_bonus),
            ),
        )
        if decision.no_check:
            # 她选了「先不做」：不掷骰，也不长能力值
            from ..events import CheckResult

            modifiers: list[tuple[str, float]] = []
            check = CheckResult(
                ability=ability,
                ability_value=ability_value,
                difficulty=difficulty,
                tier=TIER_SKIP,
            )
        else:
            modifiers = situational_modifiers(
                energy=state.energy,
                affect=state.affect,
                alignment=int(getattr(suggestions, "alignment", 0) or 0)
                if bool(getattr(config, "suggest_tools", True))
                else 0,
                failed_before=any(
                    str(step.get("tier") or "") == "fail"
                    for step in list(thread.get("steps") or [])
                ),
            )
            step_contribs = current_step_contributions(thread, step=self._event_step_no(thread))
            trust_mod = trust_roll_modifier(self.profiles, state.session_id, step_contribs)
            if trust_mod is not None:
                modifiers.append(trust_mod)
            check = _engine_override('roll_check', roll_check)(
                ability=ability,
                ability_value=ability_value,
                difficulty=difficulty,
                modifiers=modifiers,
                roll=self.rng.random,
            )
        await self._log_event(
            state,
            "event_check",
            {
                "title": package.title,
                "ability": ABILITY_LABELS.get(ability, ability),
                "ability_value": round(ability_value, 3),
                "difficulty": round(difficulty, 3),
                "probability": check.probability,
                "roll": check.roll,
                "tier": check.label,
                "skip": bool(decision.no_check),
                "retry_bonus": round(float(retry_bonus), 3),
                "modifiers": [
                    {"label": label, "factor": factor} for label, factor in modifiers
                ],
            },
            outcome=outcome,
        )

        settlement = await self._settle_event(
            state,
            node,
            package,
            decision,
            check=check,
            suggestions=suggestions,
            thread=thread,
        )
        delta, spent = _engine_override('clamp_ability_delta', clamp_ability_delta)(
            settlement.ability_delta,
            spent_today=state.ability_spent_today,
            day=state.ability_day,
            today=self.world_day_key(now),
        )
        if check.tier == TIER_SKIP:
            # 她选了「先不做」：没上手就没有长进（计划 §9 E1：skip/no_check 不涨技能）。
            # 结算模型有时仍会给一点 ability_delta，这里直接丢掉，免得"放弃"也能练级。
            delta = {}
            spent = state.ability_spent_today
        if delta:
            state.abilities = apply_ability_delta(state.abilities, delta)
        state.ability_day = self.world_day_key(now)
        state.ability_spent_today = spent
        if settlement.state_delta:
            self.dynamics.apply_pulse(
                state,
                settlement.state_delta,
                now=now,
                cause=f"刚才那件事（{package.title}）",
            )
        if package.effects:
            # T16：事件包自己写好的状态脉冲，**small / big 也吃**（以前只有微事件吃得到，
            # 于是大事件写成 effects: {energy: -0.2} 也毫无作用）。单字段幅度夹到护栏内。
            effects = clamp_event_effects(package.effects, energy=float(state.energy))
            if effects:
                self.dynamics.apply_pulse(
                    state,
                    effects,
                    now=now,
                    cause=f"刚才那件事（{package.title}）",
                )
        # 判定档位本身也带一点情绪：成功偏正面、失败偏负面（可关）
        if bool(getattr(config, "result_emotion", True)):
            pulse = tier_emotion(check.tier)
            if pulse:
                self.dynamics.apply_pulse(
                    state,
                    pulse,
                    now=now,
                    cause=f"刚才那件事（{package.title}）",
                )
                state.mood = self.dynamics.derive_mood(state)
        # T16：没成要有代价。放在这里（而不是日志之后）是为了让 cost 写进
        # ``settlement.outcome`` 的那半句，顺着下面的日经历、记忆、步子和她的话一路带下去。
        await self._apply_event_cost(
            state,
            outcome,
            thread,
            package,
            settlement,
            check=check,
            decision=decision,
        )
        # Module 3：若结算返回了物理/境遇后遗症，挂载到短期现实状态槽
        if getattr(settlement, "aftermath", None):
            recorded_am = self.record_aftermath(
                state,
                settlement.aftermath,
                source_title=package.title,
                now=now,
            )
            if recorded_am is not None:
                await self._log_event(
                    state,
                    "event_aftermath",
                    {
                        "title": package.title,
                        "kind": recorded_am.get("kind"),
                        "label": recorded_am.get("label"),
                        "hours": recorded_am.get("hours"),
                    },
                    outcome=outcome,
                )
        # Module 4：求助建议真的帮上忙 / 把她带翻车时，给当事人挂 24~48h 显性战绩账本
        if suggestions is not None and int(getattr(suggestions, "alignment", 0) or 0) > 0:
            contrib_rows = [
                row
                for row in list((thread or {}).get("contributions") or [])
                if isinstance(row, dict) and str(row.get("user") or "").strip()
            ]
            if contrib_rows:
                cur_step = self._event_step_no(thread)
                step_rows = [row for row in contrib_rows if int(row.get("step") or 0) in (0, cur_step)]
                picked = (step_rows or contrib_rows)[-1]
                party_uid = str(picked.get("user") or "").strip()
                party_name = str(picked.get("who_name") or party_uid).strip()
            else:
                party_uid, party_name = self._event_party_id(state, thread)
            if party_uid:
                tier_val = str(getattr(check, "tier", "") or "")
                if tier_val in ("fail", "narrow"):
                    self.record_social_receipt(
                        state,
                        user_id=party_uid,
                        user_name=party_name or party_uid,
                        kind="grudge",
                        summary=f"上次「{package.title}」听他的主意没弄成（{settlement.outcome[:28]}）",
                        ttl_hours=36.0,
                        now=now,
                    )
                elif tier_val in ("great", "success"):
                    self.record_social_receipt(
                        state,
                        user_id=party_uid,
                        user_name=party_name or party_uid,
                        kind="rescue",
                        summary=f"上次「{package.title}」亏他出主意顶过去了",
                        ttl_hours=36.0,
                        now=now,
                    )
        if settlement.outcome:
            keep = max(1, int(getattr(config, "event_digest_lines", 12) or 12))
            state.event_digest = [
                *list(state.event_digest or []),
                f"{package.title}：{settlement.outcome}",
            ][-keep:]
        if not check.ok:
            # T15：没成的事单独记一行，下一回合抉择时喂给模型——她得记得自己栽过，
            # 不然"失败"在提示词里永远只是概率，不是代价。
            self._note_event_failure(state, package, settlement)
        if settlement.memory or settlement.outcome:
            # 记忆记在**事件发生的地点**，不是她此刻的位置：
            # 否则"在窗边"会把逛街被跟的事记进窗边，以后按地点根本搜不到。
            place_key, place_name = self._event_place(package, state)
            content = str(settlement.memory or settlement.outcome)[:120]
            if place_name and place_name not in content:
                content = f"在{place_name}：{content}"[:120]
            self.memory.remember(
                session_id=state.session_id,
                persona_id="",
                node_id=place_key,
                content=content,
                memory_type=SCENE,
                emotion=state.mood,
                weight=0.4,
                affect=state.affect,
                valence=state.valence,
            )

        followup = str(settlement.followup or "").strip()
        span = thread_span(thread)
        steps_limit, minutes_limit = self._event_span_limits(span)
        # T15-S2：上限按跨度取（scene 6 步 / 120 分钟，hours 12 步 / 72 小时，
        # days 40 步 / 30 天）。days 档只是"最后的"天花板，收尾仍由剧情判。
        exhausted = thread_exhausted(
            thread,
            now=now,
            max_steps=steps_limit,
            max_minutes=minutes_limit,
            span=span,
        )
        if exhausted:
            # 所有跨度（含 days 走到 40 步 / 30 天天花板）到顶后强制收尾，防止休眠-唤醒无限占坑
            followup = ""
        elif not followup and self._event_must_continue(thread, tier=package.tier):
            # 大事件不许一步收尾：模型忘了留伏笔时由代码补一步，
            # 否则"有人找我麻烦"下一句就变成"我自己解决了"，看着特别潦草。
            followup = (
                # T15-S1：这里以前补的是"…还没完，下一步得接着处理"——一句系统播报，
                # 会原样进提示词的「# 还没完」和她自己的记录。改成中性的"还有下文"。
                f"{package.title}还有下文"
            )
        # 这一幕能不能说出口：**必须在 append_step 之前算**——
        # 那之后步数就变成"下一幕"了，开会话的判定会整体错开一幕。
        share_allowed = self._event_share_allows(
            state,
            tier=package.tier,
            thread=thread,
            followup=followup,
            from_help_reply=suggestions is not None,
        )
        share_step = self._event_step_no(thread)
        # 下一幕隔多久：模型可以在结算里自己定（``next_gap``，分钟），
        # 配置里的 step_gap_seconds 既是最小值也是它的兜底；跨度大的档另有节奏
        # 与下限（hours 30–90 分钟、days 约一天一次，见 core/events.py 的
        # ``span_gap_seconds``），免得"跨天的事"一小时内推完八步。
        base_gap = max(0.0, float(getattr(config, "step_gap_seconds", 60.0) or 60.0))
        if str(package.tier or "").strip().lower() == TIER_BIG:
            # 大事件要演两幕以上，间隔太密会看着像刷屏
            base_gap = max(
                base_gap,
                max(0.0, float(getattr(config, "big_step_gap_minutes", 0.0) or 0.0)) * 60.0,
            )
        asked_gap = float(getattr(settlement, "next_gap_minutes", 0.0) or 0.0) * 60.0
        next_gap = span_gap_seconds(
            span, base_gap=base_gap, asked_gap=asked_gap, rng=self.rng
        )
        if span == SPAN_HOURS:
            # 单步间隔的上限也可配（``hours_max_step_gap_minutes``，默认 90 分钟）
            cap = float(getattr(config, "hours_max_step_gap_minutes", 90.0) or 0.0) * 60.0
            if cap > 0:
                # 但不管怎么配，两步之间也不许挤进 30 分钟以内（防刷）
                next_gap = max(30.0 * 60.0, min(next_gap, cap))
        append_step(
            thread,
            outcome={
                "status": "open" if followup else "closed",
                "followup": followup,
                "next_step_gap": next_gap,
            },
            now=now,
            step={
                "desc": decision.desc,
                # 阶段 E2/E3：这一幕最后定下来的做法（证据可查：受过的建议 + 结果）
                "committed_approach": decision.desc,
                "ability": ABILITY_LABELS.get(ability, ability),
                "tier": check.tier,
                "tier_label": check.label,
                "result": settlement.outcome,
                "ability_delta": dict(delta),
                "suggestions": int(getattr(suggestions, "alignment", 0) or 0),
            },
        )
        if not followup:
            # 收尾走统一记账：清挂起 / 下次推进，独占再留一段冷却（T15-S2）
            self._note_thread_closed(state, thread, now)
        # 她自己的账：每一幕的结果并进这一条（不是每幕一条，免得读起来像流水账）
        line = str(settlement.memory or settlement.outcome or "").strip()
        if line:
            old = str(thread.get("line") or "").strip()
            thread["line"] = (f"{old}；{line}" if old else line)[:220]
        # 事实提交（阶段 E2）：这一幕的结果从这一刻起不可改写
        self._advance_thread_phase(thread, PHASE_OUTCOME_COMMITTED, now=now)
        trust_changes = settle_event_trust(
            self.profiles,
            session_id=state.session_id,
            thread=thread,
            package=package,
            check=check,
            now=now,
        )
        if trust_changes:
            await self._log_event(
                state,
                "event_trust",
                {"title": package.title, "tier": check.label, "changes": trust_changes},
                outcome=outcome,
            )
        self._advance_thread_phase(
            thread,
            PHASE_FOLLOWUP_READY if followup else PHASE_CLOSED,
            now=now,
        )

        # 结果已经进线索了，现在才让她说话（阶段 E1：发言跟着已提交的事实走，
        # 不再是"预先写两版台词、按结果挑一版"）。Bug 6b：明确不对外说的幕跳过主模型调用。
        if share_allowed:
            said, speech_intent = await self._compose_event_speech(
                state,
                node,
                outcome,
                thread,
                package,
                decision,
                settlement,
                check,
                followup=followup,
                share_allowed=True,
            )
        else:
            said, speech_intent = [], SPEECH_INTENT_QUIET
        # 先沉淀进记忆，再决定这一句能不能说出口：静默的幕也该留下"她经历过"的痕迹
        # （T15-S1：只进记忆，不进 recent_chat）
        self._note_event_memory(state, package, settlement, thread, followup=followup)
        if not share_allowed:
            # 睡着（或这一档本来就是静默推演）时事件照演，但不在群里出声——
            # 群友只会看到"她说自己在睡觉，却在群里讲话"。
            outcome.notes.append(f"这一幕按策略没有发到群里（{package.title}）")
            await self._log_event(
                state,
                "event_mute",
                {
                    "title": package.title,
                    "tier": package.tier,
                    "share": self._event_share_mode(package.tier),
                    "step": share_step,
                    "text": "",
                },
                outcome=outcome,
            )
            said = []
        if said:
            # 阶段 E4：真正说出口的那一版，才是听众知道的那一版。source_id /
            # information_revision 挂到 outcome 上，_deliver 登记 share 时会带上；
            # 平台回执（outbound_message_id）与"哪个会话的人知道到第几版"
            # 都能从这条记录追回来。
            outcome.source_id = str(thread.get("id") or "")
            outcome.information_revision = thread_revision(thread)
            self._mark_audience(thread, state.session_id, thread_revision(thread))
            outcome.messages.extend(said)
            outcome.speech_kind = "event"
        await self._log_event(
            state,
            "event_result",
            {
                "title": package.title,
                "outcome": settlement.outcome,
                "tier": check.label,
                "ability_delta": {
                    ABILITY_LABELS.get(name, name): round(value, 3)
                    for name, value in delta.items()
                },
                "followup": followup,
                "closed": not followup,
                "speech_intent": speech_intent,
                "speech": " / ".join(said)[:200],
                "suggestions": getattr(suggestions, "digest", lambda: "")()
                if suggestions is not None
                else "",
            },
            outcome=outcome,
        )
        await self._maybe_photo_for_event(
            state, node, outcome, thread, package, share_allowed=share_allowed
        )
        await self._maybe_topic_for_event(state, thread, package, settlement)

    async def _compose_event_speech(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        thread: dict[str, Any],
        package: EventPackage,
        decision: Decision,
        settlement: Any,
        check: Any,
        *,
        followup: str,
        share_allowed: bool,
    ) -> tuple[list[str], str]:
        """这一幕已经发生之后，她说哪一句（阶段 E1/E5）。

        事实先提交进线索，这里只让模型**照着已发生的事**说话：不许改结果、
        不许把"打算做"说成"已经做了"。模型不可用（或没写出可用的台词）时退回
        她抉择时写的那一句；再没有就不说。
        """

        limit = self._event_say_limit("result")
        planned = [
            str(item.get("text") or "").strip()
            for item in decision.lines("plan")
            if str(item.get("text") or "").strip()
        ][:limit]
        if self.llm is None:
            return planned, SPEECH_INTENT_OUTCOME
        system, prompt = self.prompts.build_event_speech_prompt(
            persona_text=await self._persona_text(state.session_id),
            title=str(package.title or thread.get("title") or ""),
            lead=str(package.lead or (thread.get("root") or {}).get("lead") or ""),
            initial=str((thread.get("root") or {}).get("hook") or ""),
            current=str(current_step_payload(thread).get("hook") or ""),
            desc=str(decision.desc or ""),
            tier_label=str(getattr(check, "label", "") or ""),
            outcome=str(getattr(settlement, "outcome", "") or ""),
            followup=followup,
            audience=self._event_audience_line(state, thread),
            contributions=self._event_contribution_lines(thread),
            last_line=str(thread.get("line") or ""),
            revision=thread_revision(thread),
            shared=bool(share_allowed),
        )
        # 用户 m08857：这一幕的台词是在这之前开始准备的。要是这中间有人说了新话
        # （对方接了她的求助、群里有人开口），这句"事件发言 / 看图说话"就过期了——
        # 事实已经提交，话不必再说；等下一幕按新的现场重新说。
        started_at = self._now()
        reply = await self._ask_llm(state.session_id, system, prompt)
        outcome.llm_calls += 1
        if self.new_request_since(state.session_id, started_at):
            outcome.notes.append("有人刚说了新的话：这一幕的台词作废")
            self._log("debug", "准备事件台词这会儿有人说了新话：这一幕不说了")
            return [], SPEECH_INTENT_QUIET
        intent, lines = parse_event_speech(reply or "")
        said = [
            str(item.get("text") or "").strip()
            for item in lines
            if str(item.get("text") or "").strip()
        ][:limit]
        # T15-S1：模型爱把"我做了 A，然后 B"拆成两三条发出来。这里硬砍成一条
        # （留第一条），提示词里也写死了——一回合只说一条，只写一个细节。
        said = said[:1]
        if not said:
            # 模型选了 quiet，或者已经返回内容却没解析出可用台词：不要把"掷骰前打算做什么"
            # （planned）当成事后发言说出（仅在空回复 / 无模型测试桩时兜底）
            if intent == SPEECH_INTENT_QUIET or str(reply or "").strip():
                return [], intent
            return planned, intent
        return said, intent

    def _event_contribution_lines(self, thread: dict[str, Any] | None) -> str:
        """群友对这件事说过的话（阶段 E3 会往里写；没有就空着）。"""

        rows = list((thread or {}).get("contributions") or [])
        lines = []
        for item in rows[-4:]:
            if not isinstance(item, dict):
                continue
            who = str(item.get("who_name") or item.get("user") or "有人").strip()
            point = " ".join(str(item.get("text") or item.get("point") or "").split())[:60]
            if point:
                lines.append(f"- {who}：{point}")
        return "\n".join(lines)

    def _event_audience_line(self, state: WorldState, thread: dict[str, Any] | None) -> str:
        """这件事各个会话的人知道多少了（阶段 E4，用自然表述不露内部编号）。"""

        known = (thread or {}).get("audience")
        labels = self.session_labels(state)
        total = max(1, thread_revision(thread))
        parts: list[str] = []
        if isinstance(known, dict):
            for session_id, revision in list(known.items())[:4]:
                try:
                    value = int(revision or 0)
                except (TypeError, ValueError):
                    value = 0
                if value <= 0:
                    continue
                sid = str(session_id or "")
                if sid == str(state.session_id or ""):
                    where = "这边群里"
                else:
                    where = str(
                        labels.get(sid) or self.session_label(sid, state) or "那边的聊天"
                    ).strip()
                progress = "刚听你说到最新进展" if value >= total else "只听过前面一点"
                parts.append(f"{where}的人{progress}")
        info = state.pending_help or {}
        if str(info.get("state") or "") in ("queued", "active", "idle"):
            parts.append("群里的人只知道你开口问的那件事")
        return "；".join(parts)

    def _mark_audience(self, thread: dict[str, Any], session_id: str, revision: int) -> None:
        """记下"哪个会话的人知道到第几版"（阶段 E4）。

        只往大写：晚到的会话看到的是新一版，先前那个会话知道的程度不会因此回退。
        没有回执的会话（没发出去、平台没回执）不该被写进来——调用方只在**真发出去**
        之后才调它。
        """

        session = str(session_id or "").strip()
        if not session:
            return
        audience = thread.get("audience")
        if not isinstance(audience, dict):
            audience = {}
            thread["audience"] = audience
        try:
            value = int(revision or 0)
        except (TypeError, ValueError):
            value = 0
        try:
            current = int(audience.get(session) or 0)
        except (TypeError, ValueError):
            current = 0
        audience[session] = max(current, value)

    async def _maybe_topic_for_event(
        self,
        state: WorldState,
        thread: dict[str, Any] | None,
        package: EventPackage,
        settlement: Any,
    ) -> None:
        """普通事件的收尾留着当谈资（计划 §9 E2：偏安静，但要留下 topic）。

        大事件本身就演给所有人看，不需要再转述一遍；micro / small 的结果登记成
        候选谈资，她日后聊天时才能自然提起"我前两天把盒盖拧死了"。谈资开关关着
        （默认）时 ``register_source_topic`` 自己返回 None，什么都不做。
        """

        tier = str(package.tier or "").strip().lower()
        if tier == TIER_BIG:
            return
        line = " ".join(
            str(
                getattr(settlement, "memory", "")
                or getattr(settlement, "outcome", "")
                or (thread or {}).get("line")
                or ""
            ).split()
        )
        if not line:
            return
        episode = str((thread or {}).get("id") or "")
        # 事件是**世界自己演出来的公开经过**，没有"涉及谁"的声明：按普通档记，
        # 只在本会话组里流通。这里显式传值（而不是靠默认值）是为了让"四类素材
        # 各自怎么定档"在一处看得全（清单 §2.2 第 3 条）。
        await self.register_source_topic(
            state,
            summary=f"{package.title}：{line}",
            source_kind=SOURCE_KIND_EVENT,
            facts=(line,),
            episode_id=episode,
            source_event_ids=(episode,) if episode else (),
            details={"title": package.title, "tier": tier, "kind": package.kind},
            # 重要度是"多要紧才值得她主动提"（topics.proactive_min_importance 的门槛）：
            # 大事给得高、小事给得低，别反着来。
            # micro（最小档）必须 < small（次小档）；big 在上面已经 return，落不到这里。
            importance=0.4 if tier == TIER_MICRO else 0.7,
            # 同一件事只留一条谈资（阶段 C3：同 key 不抢）
            topic_id=episode,
            sensitivity=VISIBILITY_NORMAL,
            origin_session_id=str(state.session_id or ""),
        )

    def _photo_action_id(self) -> str:
        """事件出图用哪个动作：优先按配置顺序挑内置/扩展拍照动作，内置停用或被扩展接管时自动兼容扩展拍照动作。"""

        action_map = self.world.action_map()
        ext_mgr = getattr(self, "extensions", None)
        owned_by_ext = (
            set(ext_mgr.owned_actions())
            if ext_mgr is not None and hasattr(ext_mgr, "owned_actions")
            else set()
        )
        hidden_ids: set[str] = set()
        if ext_mgr is not None and hasattr(ext_mgr, "hidden_actions"):
            try:
                hidden_ids = set(ext_mgr.hidden_actions(None) or ())
            except Exception:
                hidden_ids = set()

        def _usable(act_id: str) -> str:
            action = action_map.get(str(act_id).strip())
            if action is None or not action.enabled or action.id in hidden_ids:
                return ""
            if (
                action.id not in owned_by_ext
                and str(getattr(action, "llm_level", "")) == "command"
                and not str(getattr(action, "trigger_command", "") or "").strip()
            ):
                return ""
            return action.id

        for name in list(getattr(self.world.events, "photo_actions", []) or []):
            picked = _usable(name)
            if picked:
                return picked
        for ext_photo_id in ("wardrobe_take_photo", "wardrobe_selfie", "wardrobe_leg_photo"):
            picked = _usable(ext_photo_id)
            if picked:
                return picked
        return ""

    async def photo_now(
        self,
        state: WorldState,
        *,
        intent: str = "",
        reason: str = "",
    ) -> str:
        """现在让她拍一张：走「事件出图」那条路（按配置挑一个**已启用**的内置拍照动作）。

        给扩展用的公开接口（H 那一套的「本场发送照片的概率」掷中就调它）。这里
        **不看**出图指令在不在：指令型动作自己会把指令交给 AstrBot 去执行，没装
        对应插件时它会记一条"没有可用的指令通道"——这条路照样算走通，等装了出图
        插件就真能出图。返回用了哪个动作 id；``""`` = 没有可用的拍照动作。
        """

        action_id = self._photo_action_id()
        if not action_id:
            return ""
        if self.has_aftermath(state, AFTERMATH_LOCK_PHOTO):
            am = self.active_aftermath(state, AFTERMATH_LOCK_PHOTO) or {}
            await self._log_event(
                state,
                "photo_skip",
                {"note": f"这会儿不方便拍：{am.get('label') or '手边不方便'}"},
            )
            return ""
        text = str(intent or "").strip() or "拍一张现在的样子，画面里带上此刻的环境。"
        scar = self.visible_scar_note(state)
        if scar and scar not in text:
            text = f"{text}（画面顺带能看出来：{scar}）"
        planned = PlannedAction(type=action_id, intent=text, content=text)
        outcome = TickOutcome(state.session_id)
        node = self.node(state.node_id) or self.node(self.default_node_id())
        await self._execute_actions(
            state, node, outcome, [planned], depth=0, autonomous=True
        )
        await self._log_event(
            state,
            "photo",
            {
                "action": action_id,
                "why": str(reason or "有人让她拍的").strip(),
                "notes": [str(item) for item in list(outcome.notes)[:4]],
            },
        )
        return action_id

    def _photo_urge(self, state: WorldState, package: EventPackage, tendency: float) -> float:
        """这次事件里"想不想拍一张"：中间倾向由几个因素加权，0 与 1 是两端承诺。

        `photo_tendency` 的两端是硬承诺，中间是"看情况"：

        - `0`：这套机制不出图（调用方已经提前返回，这里再兜一层）；
        - `≥1`：合理且能力可用就该拍，**不因为心情差、没力气被压下去**；
        - 中间：基础倾向 × 心情（效价）× 心潮（affect）× 精力（energy）× 这件事的分量
          （`package.difficulty` 当"值不值得记"）。四个系数在各自的默认值上都等于 1，
          所以**默认状态下的中间值还是原来那个数**，只是心情好 / 还精神 / 事情大时更容易拍、
          蔫着 / 累着 / 事小时更不容易拍。
        """

        base = float(tendency or 0.0)
        if base <= 0.0:
            return 0.0
        if base >= 1.0:
            return 1.0

        def unit(value: Any, default: float) -> float:
            try:
                number = float(value)
            except (TypeError, ValueError):
                number = float(default)
            return min(1.0, max(0.0, number))

        factors = (
            1.0 + 0.6 * (unit(getattr(state, "valence", 0.5), 0.5) - 0.5),
            1.0 + 0.3 * (unit(getattr(state, "affect", 0.3), 0.3) - 0.3),
            1.0 + 0.4 * (unit(getattr(state, "energy", 0.6), 0.6) - 0.6),
            1.0 + 0.2 * (unit(getattr(package, "difficulty", 0.5), 0.5) - 0.5),
        )
        urge = base
        for factor in factors:
            urge *= factor
        return min(1.0, max(0.0, urge))

    def _photo_scene(self, thread: dict[str, Any]) -> str:
        """这一幕的身份：阶段 + 已经走了几步 + 改版号。换一幕就换一个值。"""

        steps = [
            item for item in list(thread.get("steps") or []) if isinstance(item, dict)
        ]
        return f"{thread.get('phase') or ''}:{len(steps)}:{thread_revision(thread)}"

    async def _maybe_photo_for_event(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        thread: dict[str, Any],
        package: EventPackage,
        *,
        share_allowed: bool = True,
    ) -> None:
        """事件每一幕推进 / 完结时，按概率让她拍一张（图会带上这件事的内容）。

        出图动作自己会说话（``on_complete=llm_followup``），所以这里只负责
        把"现在发生了什么"写进意图，让图跟剧情对得上。

        拍不拍是**每一幕各掷一次**：剧情往前走一格就重新掷；同一幕最多一张，
        整件事的总张数由 ``events.photo_max_per_event`` 兜着（0 = 不限）。
        """

        if not share_allowed or not self._event_public_speech(state):
            # Bug 2：睡着或热聊不准出声的幕，不能转头偷偷发张照片出去
            return
        if str(getattr(package, "mode", "") or "").strip().lower() == MODE_IMAGINED:
            # 想象 / 剧情 / 游戏里的事没有现实画面可拍
            return
        if self.has_aftermath(state, AFTERMATH_LOCK_PHOTO):
            return
        config = self.world.events
        # 新名字是 photo_tendency（每一幕各掷一次）。旧世界里写 photo_chance 的
        # 照样按它来——**看配置里到底写了哪个**，而不是"谁有值就用谁"（两者都有默认值）。
        written = set(getattr(config, "model_fields_set", ()) or ())
        if "photo_tendency" in written:
            raw_chance = getattr(config, "photo_tendency", 0.0)
        elif "photo_chance" in written:
            raw_chance = getattr(config, "photo_chance", 0.0)
        else:
            raw_chance = getattr(config, "photo_tendency", 0.0)
        try:
            chance = float(raw_chance or 0.0)
        except (TypeError, ValueError):
            chance = 0.0
        if chance <= 0:
            return
        try:
            cap = int(float(getattr(config, "photo_max_per_event", 0) or 0))
        except (TypeError, ValueError):
            cap = 0
        taken = int(thread.get("photo_count") or 0)
        if cap > 0 and taken >= cap:
            # 防刷图：这件事拍够张数就不再掷了（0 = 不限）
            return
        scene = self._photo_scene(thread)
        if str(thread.get("photo_step") or "") == scene:
            # 同一幕只掷一次；剧情往前走了才换一幕，换幕才会重新赌一把
            return
        thread["photo_step"] = scene
        urge = self._photo_urge(state, package, chance)
        thread["photo_roll"] = bool(self.rng.random() < urge)
        if not thread.get("photo_roll"):
            return
        action_id = self._photo_action_id()
        if not action_id:
            return
        steps = [item for item in list(thread.get("steps") or []) if isinstance(item, dict)]
        last = steps[-1] if steps else {}
        bits = [
            f"你刚经历的事：{package.title}",
            f"发生了什么：{package.hook}",
        ]
        if last.get("result"):
            bits.append(f"结果：{last.get('result')}")
        scar = self.visible_scar_note(state)
        if scar:
            bits.append(f"此刻身上/手边能看出的痕迹：{scar}")
        bits.append("拍一张和这件事对得上的照片，意图里写清画面内容与此刻的环境。")
        intent = "；".join(str(item) for item in bits if str(item).strip())
        planned = PlannedAction(type=action_id, intent=intent, content=intent)
        await self._execute_actions(
            state, node, outcome, [planned], depth=0, autonomous=True
        )
        thread["photo_taken"] = True
        thread["photo_count"] = taken + 1
        await self._log_event(
            state,
            "event_action",
            {
                "title": package.title,
                "action": action_id,
                "intent": intent,
                "note": f"这一幕推进时顺手拍了张照（这件事第 {taken + 1} 张）",
            },
            outcome=outcome,
        )

    async def _settle_micro(
        self,
        state: WorldState,
        outcome: TickOutcome,
        thread: dict[str, Any],
        package: EventPackage,
    ) -> None:
        """微事件：生成时就带好了结果与效果，这里只落账，**不再调模型**。"""

        now = self._event_time()
        delta, spent = _engine_override('clamp_ability_delta', clamp_ability_delta)(
            package.abilities,
            spent_today=state.ability_spent_today,
            day=state.ability_day,
            today=self.world_day_key(now),
        )
        if delta:
            state.abilities = apply_ability_delta(state.abilities, delta)
        state.ability_day = self.world_day_key(now)
        state.ability_spent_today = spent
        if package.effects:
            self.dynamics.apply_pulse(
                state,
                package.effects,
                now=now,
                cause=f"刚才那件小事（{package.title}）",
            )
        result = package.outcome or package.hook
        if result:
            # 微事件群里不主动说，但会进"这段时间发生的事"，动作完成续说时顺口带一句
            keep = max(1, int(getattr(self.world.events, "event_digest_lines", 12) or 12))
            state.event_digest = [
                *list(state.event_digest or []),
                f"{package.title}：{result}",
            ][-keep:]
        if package.memory or result:
            place_key, place_name = self._event_place(package, state)
            content = str(package.memory or result)[:120]
            if place_name and place_name not in content:
                content = f"在{place_name}：{content}"[:120]
            self.memory.remember(
                session_id=state.session_id,
                persona_id="",
                node_id=place_key,
                content=content,
                memory_type=SCENE,
                emotion=state.mood,
                weight=0.25,
                affect=state.affect,
                valence=state.valence,
            )
        append_step(
            thread,
            outcome={"status": "closed"},
            now=now,
            step={
                # T15-S1：微事件没有选择，但 desc 别写成"（没有选择）"这种系统说明，
                # 它会进她自己的经历。写成一句中性的事实。
                "desc": "事情自己发生的，她只是碰上了",
                "result": result,
                "ability_delta": dict(delta),
            },
        )
        thread["status"] = "closed"
        thread["closed_at"] = float(now)
        if thread_exclusive(thread):
            state.last_exclusive_closed_at = float(now)
        line = str(package.memory or result or "").strip()
        if line:
            old = str(thread.get("line") or "").strip()
            thread["line"] = (f"{old}；{line}" if old else line)[:220]
        # 阶段 E2：微事件一步到底——生成时就带着结果，没有中间幕可言
        self._advance_thread_phase(thread, PHASE_OUTCOME_COMMITTED, now=now)
        self._advance_thread_phase(thread, PHASE_CLOSED, now=now)
        await self._log_event(
            state,
            "event_result",
            {
                "title": package.title,
                "outcome": result,
                "closed": True,
                "ability_delta": {
                    ABILITY_LABELS.get(name, name): round(value, 3)
                    for name, value in delta.items()
                },
            },
            outcome=outcome,
        )
        await self._maybe_topic_for_event(state, thread, package, package)

    async def _settle_event(
        self,
        state: WorldState,
        node: NodeDef | None,
        package: EventPackage,
        decision: Decision,
        *,
        check: Any,
        suggestions: Any = None,
        thread: dict[str, Any] | None = None,
    ):
        """让事件模型写结果；它给不出东西就用事件包里的伏笔兜底。"""

        config = self.world.events
        system, prompt = self.prompts.build_event_settle_prompt(
            title=package.title,
            hook=package.hook,
            desc=decision.desc,
            tier_label=check.label,
            state_line=self._state_persona_line(state, node),
            suggestions_digest=getattr(suggestions, "digest", lambda: "")()
            if suggestions is not None
            else "",
            next_step_hint=str((thread or {}).get("pending_followup") or ""),
            fail_menu=list(getattr(config, "fail_result_menu", []) or []),
            must_continue=self._event_must_continue(thread, tier=package.tier),
            pronoun=pronounce_for(getattr(self.world, "gender", "female")),
        )
        raw = None
        if bool(getattr(config, "enabled", True)):
            raw = await self._ask_event(state.session_id, system, prompt)
            self._count_tool_param(state)
        settlement = parse_settlement(raw or "") if raw else None
        if settlement is None:
            # T15-S1：结算丢了也绝不说"…这件事就这样过去了"（系统播报腔）。
            # 退回到事情本身的描述：hook 是她这回合实际遇上的画面，天然中性。
            fallback = (
                package.followup.get("success" if check.ok else "fail")
                or package.followup.get("success")
                or package.hook
                or package.title
            )
            from ..events import Settlement

            settlement = Settlement(outcome=str(fallback)[:200])
        if not settlement.outcome:
            # 同上：不补"…这件事讲完了"，用她这回合遇上的事兜底。
            settlement.outcome = str(package.hook or package.title or "").strip()[:200]
        # T16：失败**不再白涨经验**。以前这里固定补 +0.02，于是"没成"也是纯收益，
        # 输一把只有好处，她永远学不会怕。现在只有真学会了新办法（``new_method``）
        # 才给 +0.01，其余一律不涨；成功路径完全不受影响。
        if not check.ok and not settlement.ability_delta:
            if bool(getattr(settlement, "new_method", False)):
                settlement.ability_delta = {
                    str(decision.abilities[0] if decision.abilities else "composure"): EVENT_FAIL_METHOD_GAIN
                }
        return settlement

    def _take_event_retry_bonus(self, thread: dict[str, Any] | None) -> float:
        """取走这条线索上**一次性**的降难补偿（T16）：取走就清零，绝不重复用。"""

        if not isinstance(thread, dict):
            return 0.0
        try:
            bonus = float(thread.get("retry_bonus") or 0.0)
        except (TypeError, ValueError):
            bonus = 0.0
        if bonus <= 0:
            return 0.0
        thread["retry_bonus"] = 0.0
        return min(0.5, bonus)

    def _event_party_id(
        self, state: WorldState, thread: dict[str, Any] | None
    ) -> tuple[str, str]:
        """这件事牵着的**当事人**：线索上记的优先，其次退回最近跟她说话的那个人。"""

        row: dict[str, Any] = thread if isinstance(thread, dict) else {}
        for key in ("user_id", "party", "target_id"):
            uid = str(row.get(key) or "").strip()
            if uid:
                return uid, str(row.get("user_name") or row.get("party_name") or "").strip()
        for item in reversed(list(getattr(state, "recent_chat", None) or [])):
            if not isinstance(item, dict) or item.get("internal"):
                continue
            uid = str(item.get("user_id") or "").strip()
            if uid:
                return uid, str(item.get("name") or "").strip()
        return "", ""

    async def _apply_event_cost(
        self,
        state: WorldState,
        outcome: TickOutcome,
        thread: dict[str, Any],
        package: EventPackage,
        settlement: Any,
        *,
        check: Any,
        decision: Decision,
    ):
        """T16：一次没成（含勉强成功）**真的**扣点东西，而且她得说得出来。

        以前失败只等于"没长经验"：大事件输了不掉精力、不掉人情，她自然不怕。
        代价按 ``stake_kind`` 从精力 / 人情 / 东西 / 机会里扣一份小的；三条硬护栏
        （精力下限 / 单日上限 / 连续第 3 次失败只说话）在
        :func:`core.events.plan_event_cost` 里算好，这一层只负责落账、写日志。

        返回 :class:`core.events.EventCost`（成功时返回 ``None``）。
        """

        cost_tier = event_cost_tier(
            str(getattr(check, "tier", "") or ""),
            str(getattr(package, "tier", "") or ""),
        )
        if not cost_tier:
            # 成了（或者她主动放弃）：连续失败清零；补偿不白给第二次。
            if isinstance(thread, dict):
                thread["fail_streak"] = 0
            return None
        now = self._event_time()
        today = self.world_day_key(now)
        same_day = str(getattr(state, "event_cost_day", "") or "") == today
        spent_today = (
            float(getattr(state, "event_cost_today", 0.0) or 0.0) if same_day else 0.0
        )
        streak = int((thread or {}).get("fail_streak") or 0) + 1
        user_id, user_name = self._event_party_id(state, thread)
        cost = plan_event_cost(
            stake_kind=str(getattr(package, "stake_kind", "") or ""),
            cost_tier=cost_tier,
            energy=float(state.energy or 0.0),
            budget_left=EVENT_COST_DAY_LIMIT - spent_today,
            fail_streak=streak,
            stake=self._event_stake_of(package),
            who=user_name or ("那个人" if user_id else ""),
        )
        if cost.energy:
            self.dynamics.apply_pulse(
                state,
                {"energy": float(cost.energy)},
                now=now,
                cause=f"刚才那件事（{package.title}）",
            )
        if cost.relation and user_id:
            self.profiles.adjust_affinity(
                state.session_id,
                user_id,
                float(cost.relation),
                reason=f"事件没成：{package.title}"[:40],
                source="event_cost",
                now=now,
            )
        if cost.own_topic:
            self.note_own_topic(
                state,
                cost.own_topic,
                user_id=user_id,
                user_name=user_name,
                session_id=state.session_id,
                expire_days=EVENT_TOPIC_DAYS,
            )
        if cost.delta:
            state.event_cost_day = today
            state.event_cost_today = round(spent_today + float(cost.delta), 4)
        if isinstance(thread, dict):
            thread["fail_streak"] = streak
            if cost.retry_bonus:
                # 只给一次：下一步真的用到时由 ``_take_event_retry_bonus`` 清零。
                thread["retry_bonus"] = float(cost.retry_bonus)
        if cost.note:
            head = str(getattr(settlement, "outcome", "") or "").strip()
            settlement.outcome = (f"{head}；{cost.note}" if head else cost.note)[:200]
        detail: dict[str, Any] = {
            "title": package.title,
            "outcome": cost.note or str(getattr(settlement, "outcome", "") or "")[:60],
            "tier": str(getattr(check, "label", "") or ""),
            "cost": True,
            **cost.as_detail(),
            "spent_today": round(float(state.event_cost_today or 0.0), 4),
            "fail_streak": streak,
        }
        await self._log_event(state, "event_result", detail, outcome=outcome)
        return cost

    def _thread_by_id(self, state: WorldState, thread_id: str) -> dict[str, Any] | None:
        wanted = str(thread_id or "")
        if not wanted:
            return None
        for item in list(state.event_threads or []):
            if isinstance(item, dict) and str(item.get("id") or "") == wanted:
                return item
        return None

    def _event_action_budget(self, state: WorldState, thread: dict[str, Any]) -> int:
        """这条线索还剩几次「先做点什么」的额度。"""

        total = max(0, int(getattr(self.world.events, "event_action_calls", 2) or 0))
        used = max(0, int(thread.get("action_calls") or 0))
        return max(0, total - used)

    def _event_action_defs(
        self, state: WorldState, thread: dict[str, Any]
    ) -> list[ActionDef]:
        """事件里允许她调用的动作。

        默认口径：工具型 / 指令型（能借外部能力做事），排除「往群里发东西」那类；
        每个动作还能用 ``event_usable`` 覆盖（强制允许 / 禁止）。
        """

        if self._event_action_budget(state, thread) <= 0:
            return []
        node_id = state.node_id
        known_tools = set(self.available_tools())
        picked: list[ActionDef] = []
        for action in self.world.actions:
            if not action.enabled:
                continue
            rule = str(getattr(action, "event_usable", "auto") or "auto")
            if rule == "deny":
                continue
            if rule != "allow":
                if action.llm_level not in ("tool", "command"):
                    continue
                if str(getattr(action, "target_type", "none")) == "group":
                    continue
            # 只列真的跑得起来的：工具动作得挂了已注册的工具，指令动作得有指令名
            if action.llm_level == "tool" and not (
                set(action.tool_list()) & known_tools
            ):
                continue
            if action.llm_level == "command" and not str(
                getattr(action, "trigger_command", "") or ""
            ).strip():
                continue
            if not self._action_usable_now(action):
                continue
            if not action.available_in(node_id) and not self._nearest_node_with_action(
                node_id, action
            ):
                continue
            picked.append(action)
        picked.sort(key=lambda item: (int(item.priority or 5), item.id))
        return picked[:12]

    def event_action_lines(self, defs: list[ActionDef]) -> str:
        """动作清单进事件提示词的样子：只有 id 和一句说明，不带参数定义。"""

        lines: list[str] = []
        for action in defs:
            note = " ".join(str(action.description or action.name or "").split())
            lines.append(f"- {action.id}：{_clip_text(note, 60) or '（没有说明）'}")
        return "\n".join(lines)

    def _event_observation_text(self, thread: dict[str, Any]) -> str:
        """已经查到的结果，交给下一轮判断。"""

        items = [str(item).strip() for item in list(thread.get("observations") or [])]
        items = [item for item in items if item]
        return "\n".join(f"- {_clip_text(item, 200)}" for item in items[-6:])

    async def _run_event_action(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        thread: dict[str, Any],
        package: EventPackage,
        decision: Decision,
    ) -> None:
        """执行她在事件里挑的动作，把结果写进「已经查到的」里。

        这一轮严格不说话：动作结果只用来帮她判断这件事怎么办，
        要说的话留到拿主意那一轮（提示词里也是这么约定的）。
        """

        item = dict(decision.actions[0])
        action_id = str(item.get("type") or "")
        definition = self.world.action_map().get(action_id)
        if definition is None or not definition.enabled:
            thread["observations"] = [
                *list(thread.get("observations") or []),
                f"想用「{action_id}」，但这个动作现在用不了",
            ][-6:]
            return
        planned = PlannedAction(
            type=definition.id,
            intent=str(item.get("intent") or ""),
            content=str(item.get("intent") or ""),
            params=dict(item.get("params") or {}),
        )
        marker = await self._latest_event_id(state.session_id)
        self._silent_followup += 1
        try:
            await self._execute_actions(
                state, node, outcome, [planned], depth=0, autonomous=True
            )
        finally:
            self._silent_followup -= 1
        thread["action_calls"] = int(thread.get("action_calls") or 0) + 1
        results = await self._action_results_since(state.session_id, marker)
        if not results:
            results = ["（这个动作跑完了，但没有拿到能用的内容）"]
        observations = [f"{definition.name or definition.id}：{text}" for text in results]
        thread["observations"] = [
            *list(thread.get("observations") or []),
            *observations,
        ][-6:]
        await self._log_event(
            state,
            "event_action",
            {
                "title": package.title,
                "action": definition.id,
                "intent": str(item.get("intent") or ""),
                "result": _clip_log("；".join(results)),
            },
            outcome=outcome,
        )

    async def _latest_event_id(self, session_id: str) -> int:
        """当前最大事件 id（当作"这次动作之前"的记号）。"""

        try:
            rows = await self.db.call("query_events", session_id=session_id, limit=1)
        except Exception:
            return 0
        return int((list(rows or [{}]) or [{}])[0].get("id") or 0)

    async def _action_results_since(self, session_id: str, marker: int) -> list[str]:
        """这次动作产生的结果文本（工具型和指令型都从日志里取）。"""

        try:
            rows = await self.db.call("query_events", session_id=session_id, limit=40)
        except Exception:
            return []
        texts: list[str] = []
        for row in reversed(list(rows or [])):
            if int(row.get("id") or 0) <= int(marker):
                continue
            kind = str(row.get("event_type") or "")
            detail = row.get("detail") or {}
            if kind in ("tool_result", "command_result"):
                body = str(detail.get("result") or "").strip()
                if not bool(detail.get("ok", True)):
                    body = f"没做成（{detail.get('error') or '没有返回内容'}）"
                if body:
                    texts.append(body)
            elif kind == "skip":
                note = str(detail.get("note") or "").strip()
                if note:
                    texts.append(f"这一步没做成：{note}")
        return [_clip_text(text, 400) for text in texts[-4:]]

    def _followup_package(self, thread: dict[str, Any], hint: str) -> EventPackage:
        """没有模型时，把上一句伏笔直接当成下一步事件。"""

        text = " ".join(str(hint or "").split())
        title = str(thread.get("title") or "")
        return event_from_payload(
            {
                "title": title or text[:16],
                "hook": text,
                "tier": "small",
                "difficulty": 0.5,
                "options": [
                    {"desc": "接着处理", "abilities": ["composure"]},
                    {"desc": "换个办法", "abilities": ["wits"]},
                    {"desc": "先放着", "no_check": True},
                ],
            },
            source="pool",
        ) or EventPackage(title=title or text[:16], hook=text, tier="small")

    async def _continue_thread(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        now: float,
        *,
        thread_id: str = "",
    ) -> bool:
        """有线索的下一步到点了：接着演（续线时把整条线索喂回去）。

        ``thread_id`` 只给编辑器上的「立即推进一幕」用：那一次只推这一条，
        不能顺手把别的到点线索也演了。
        """

        config = self.world.events
        for thread in live_threads(state.event_threads):
            if thread_id and str(thread.get("id") or "") != thread_id:
                continue
            # dormant 的等 _wake_dormant_threads 叫醒，这里不推进
            if thread_status(thread) != "open":
                continue
            followup = str(thread.get("pending_followup") or "").strip()
            when = float(thread.get("next_step_at") or 0.0)
            if not followup or when <= 0 or float(now) < when:
                continue
            if self._is_asleep(state) and not bool(getattr(config, "in_sleep", False)):
                continue
            # 挂太久了就不再续演：scene 直接收尾；跨天（days）的只挂起不硬删，
            # 等下一次被叫醒（T15-S2：收尾由剧情判，不由超时判）。
            span = thread_span(thread)
            resume_hours = max(0.0, float(getattr(config, "thread_resume_max_hours", 24.0) or 0.0))
            if span == SPAN_HOURS:
                resume_hours = max(
                    resume_hours, float(getattr(config, "hours_max_hours", 72.0) or 72.0)
                )
            elif span == SPAN_DAYS:
                resume_hours = max(
                    resume_hours,
                    float(getattr(config, "days_max_days", 30.0) or 30.0) * 24.0,
                )
            idle = float(now) - float(thread.get("updated_at") or thread.get("opened_at") or now)
            if resume_hours and idle > resume_hours * 3600.0:
                if span == SPAN_DAYS:
                    thread["status"] = THREAD_DORMANT
                    thread["dormant_at"] = float(now)
                    thread["next_step_at"] = 0.0
                    thread["updated_at"] = float(now)
                    await self._log_event(
                        state,
                        "event_dormant",
                        {"title": thread.get("title"), "stage": "dormant"},
                        outcome=outcome,
                    )
                    continue
                self._note_thread_closed(state, thread, now)
                self.memory.remember(
                    session_id=state.session_id,
                    persona_id="",
                    node_id=str(thread.get("place") or state.node_id),
                    content=f"（{thread.get('title') or '一件事'}）那件事后来没再提",
                    memory_type=SCENE,
                    emotion=state.mood,
                    weight=0.25,
                    affect=state.affect,
                    valence=state.valence,
                )
                await self._log_event(
                    state,
                    "event_idle",
                    {"title": thread.get("title"), "stage": "expired"},
                    outcome=outcome,
                )
                continue
            base = self._thread_package(thread)
            tier = str((base.tier if base else "") or "small")
            is_urgent = bool(getattr(base, "critical", False)) or tier == TIER_BIG
            if self.conversation_active(state) and not is_urgent:
                # Bug 4：非大事件 / 非紧急线索在热聊时不抢着续演，延后到聊天空档再推
                wait_seconds = max(
                    300.0,
                    float(getattr(config, "step_gap_seconds", 60.0) or 60.0),
                )
                thread["next_step_at"] = float(now) + wait_seconds
                continue
            recap_needed = self._needs_recap(state, thread)
            package = await self._generate_event_package(
                state, node, tier=tier, thread=thread, recap=recap_needed
            )
            if package is None:
                package = self._followup_package(thread, followup)
            # 这一步是"接着上一步演"，来源标成线索续演（日志里一眼能区分）
            package.source = "follow"
            thread["pending_followup"] = ""
            thread["next_step_at"] = 0.0
            await self._log_event(
                state,
                "event",
                {
                    "title": package.title,
                    "hook": package.hook,
                    "node": state.node_id,
                    "tier": package.tier,
                    "kind": package.kind,
                    "imagined": package.mode == MODE_IMAGINED,
                    "need_help": package.needs_help,
                    "source": package.source or "follow",
                    "thread": thread.get("id"),
                    "step": len(list(thread.get("steps") or [])) + 1,
                },
                outcome=outcome,
            )
            if package.tier == TIER_MICRO or not package.options:
                await self._settle_micro(state, outcome, thread, package)
            else:
                # 分集续演：她这会儿人可能在别处，这一幕按"想起来/复盘"来演，
                # 不硬把场景搬回去（也没法搬——外部场景不在世界地图上）
                await self._run_event_step(
                    state,
                    node,
                    outcome,
                    thread,
                    package,
                    recap=self._needs_recap(state, thread),
                )
            return True
        return False

    def _audience_known(self, state: WorldState, thread: dict[str, Any] | None) -> int:
        """这个会话的人知道这件事到第几版（阶段 E4）。"""

        audience = (thread or {}).get("audience")
        if not isinstance(audience, dict):
            return 0
        try:
            return int(audience.get(str(state.session_id or "")) or 0)
        except (TypeError, ValueError):
            return 0

    def _audience_behind(self, state: WorldState, thread: dict[str, Any] | None) -> bool:
        """这个会话的人落后于线索当前版本吗——落后就得先 recap 再往下演。"""

        return self._audience_known(state, thread) < thread_revision(thread)

    def _needs_recap(self, state: WorldState, thread: dict[str, Any]) -> bool:
        """这一幕要不要写成"想起来"：她此刻不在事件发生的那个地方。"""

        place = str(thread.get("place") or "")
        if not place:
            return False
        if place.startswith("outside:"):
            return True
        return place != state.node_id

    def _event_share_mode(self, tier: str) -> str:
        """这一档事件要不要出声（``silent`` / ``nodes`` / ``always``）。"""

        config = self.world.events
        name = str(tier or "small").strip().lower()
        if name not in ("micro", "small", "big"):
            name = "small"
        value = str(getattr(config, f"share_{name}", "") or "").strip().lower()
        return value if value in ("silent", "nodes", "always") else "nodes"

    def _event_step_no(self, thread: dict[str, Any] | None) -> int:
        """这是这条线索的第几幕（从 1 开始；还没记进去的那一幕算下一幕）。"""

        try:
            done = len([item for item in list((thread or {}).get("steps") or []) if item])
        except TypeError:
            done = 0
        return done + 1

    def _event_share_allows(
        self,
        state: WorldState,
        *,
        tier: str,
        thread: dict[str, Any] | None = None,
        followup: str = "",
        ask_for_help: bool = False,
        from_help_reply: bool = False,
    ) -> bool:
        """这一幕她能不能把话说到群里。

        分档的用意：事件是"她身上发生的事"，不是"要演给群友看的节目"。
        大部分幕只在记忆和状态里过一遍，只有起头、收尾这种真正的节点才说出来——
        这样既不会一个人没头没尾地尬演，日后聊天时又有材料可以当谈资。

        2026-11-02（用户）：正在一来一回地聊着时，这一幕**不出声**——话只进记忆和
        谈资，等日后再提；聊天中间突然播报"我这边刚发生了一件事"最出戏。
        求助（``ask_for_help``）和接住求助回话后的结算（``from_help_reply``）不走这条：
        她是真要人帮忙或收个尾，读者需要这句交代。
        """

        if not self._event_public_speech(state):
            return False
        if ask_for_help or from_help_reply:
            # 求助与接完求助建议后的当轮结算不受热聊静默策略拦截
            return True
        if self.conversation_active(state):
            return False
        mode = self._event_share_mode(tier)
        if mode == "always":
            return True
        if mode == "silent":
            return False
        # nodes：只在第一幕和收尾那一幕说
        step = self._event_step_no(thread)
        if step <= 1:
            return True
        return not str(followup or "").strip()

    def _event_must_continue(self, thread: dict[str, Any] | None, *, tier: str) -> bool:
        """这一幕之后必须还有下一幕吗（大事件不许一步收尾）。"""

        if str(tier or "").strip().lower() != TIER_BIG:
            return False
        floor = max(1, int(getattr(self.world.events, "big_min_steps", 1) or 1))
        return self._event_step_no(thread) < floor

    def _note_event_memory(
        self,
        state: WorldState,
        package: EventPackage,
        settlement: Any,
        thread: dict[str, Any],
        *,
        followup: str,
    ) -> None:
        """把整条线索的结果沉淀进**记忆**——不再写进聊天记录。

        T15-S1：以前这里往 ``recent_chat`` 追加一条
        ``〔她自己身上 #标题·地点〕…`` 的 ``internal`` 行，等于把旁白塞进她的对话流：
        她下一轮会把它当成"对话里的一行"，还会看见井号标题和第三人称，非常出戏。
        现在只写成一条 SCENE 记忆（节点记在事件发生的地点），日后靠
        ``memory.recall`` 想起来；聊天记录里不留旁白。

        只在收尾那一幕写一条，写整条线索的累积摘要；单幕事件的结果在
        ``_resolve_event_step`` 里已经按步记过一条，这里不重复。
        """

        if not bool(getattr(self.world.events, "event_into_chat_log", True)):
            # 沿用原来那个开关：关掉 = 连这条"她经历过"的留档也不写
            return
        if str(followup or "").strip():
            # 还没完：等收尾那一幕再写，免得记忆里全是半截话
            return
        line = str(thread.get("line") or "").strip() or str(
            getattr(settlement, "outcome", "") or ""
        ).strip()
        if not line:
            return
        this_step = str(
            getattr(settlement, "memory", "") or getattr(settlement, "outcome", "") or ""
        ).strip()
        if this_step and line == this_step:
            # 单幕：这一步的结果已经作为 SCENE 记忆写过了，别写两条一样的
            return
        place_key, place_name = self._event_place(package, state)
        content = line[:120]
        if place_name and place_name not in content:
            content = f"在{place_name}：{content}"[:120]
        self.memory.remember(
            session_id=state.session_id,
            persona_id="",
            node_id=place_key,
            content=content,
            memory_type=SCENE,
            emotion=state.mood,
            weight=0.4,
            affect=state.affect,
            valence=state.valence,
        )

    def _apply_thread_target(
        self, state: WorldState, outcome: TickOutcome, thread: dict[str, Any] | None
    ) -> None:
        """把"这件事她想说给谁听"落到这一轮的落点上。

        第一幕在 :meth:`_run_event_step` 里已经落过一次；**后面几幕是新的 tick**，
        默认落点是那个 tick 所在的会话——如果她当初选了别的会话（会话组里的另一个），
        这里得再对一次，否则"我在私聊里跟他说这件事"会跑到群里去。
        """

        info = dict((thread or {}).get("decision") or {})
        raw = str(info.get("send_to") or "").strip()
        if not raw:
            return
        picked = self.resolve_send_to(
            state, raw, fallback="", here=str(outcome.home() or "")
        )
        if picked:
            outcome.session_id = picked

    async def _compose_remind_line(
        self,
        state: WorldState,
        *,
        title: str,
        hook: str,
        asked: str,
    ) -> str:
        """求助没人接时她那句自我圆场——让她自己按人设写，写不出来就不说。"""

        channel = self.helper_llm
        if channel is None:
            return ""
        try:
            system, prompt = self.prompts.build_help_remind_prompt(
                persona_text=await self._persona_text(state.session_id),
                title=title,
                hook=hook,
                asked=asked,
            )
        except Exception:
            return ""
        try:
            reply = await channel.generate(
                session_id=state.session_id,
                system_prompt=system,
                prompt=prompt,
                temperature=0.4,
            )
        except Exception as exc:
            self._log("debug", f"生成求助圆场那句失败：{exc}")
            return ""
        self._count_tool_param(state)
        text = getattr(reply, "text", "") if getattr(reply, "ok", False) else ""
        payload = extract_json_object(str(text or ""))
        line = ""
        if isinstance(payload, dict):
            line = " ".join(str(payload.get("line") or "").split())
        elif str(text or "").strip():
            line = " ".join(str(text).split())
        # 只要一句：模型偶尔会顺手写两行，后面的丢掉
        line = line.splitlines()[0].strip() if line else ""
        if line.startswith("{"):
            return ""
        return line[:40]

    async def _advance_pending_help(
        self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, now: float
    ) -> None:
        """等待中的求助：排队等待顺带回复 / 活跃 →（轻提醒）轻等待 →（超时）自己收尾。"""

        info = dict(state.pending_help or {})
        stage = str(info.get("state") or "")
        if stage not in ("queued", "active", "idle"):
            return
        config = self.world.events
        thread = self._thread_by_id(state, str(info.get("thread_id") or ""))
        if stage == "queued":
            if float(now) < float(info.get("queue_until") or 0.0):
                return
            # 超过等待下一句回复的窗口仍无人接茬：退回独立开口求助（若此时不适合开口则自己处理）
            state.pending_help = {}
            if thread is None:
                return
            package = self._thread_package(thread)
            decision = self._cached_decision(thread) or (
                default_decision(package) if package is not None else None
            )
            if package is None or decision is None:
                return
            self._apply_thread_target(state, outcome, thread)
            blocked = self._help_block_reason(state)
            if blocked:
                await self._log_event(
                    state,
                    "help",
                    {"title": package.title, "stage": "alone", "note": blocked},
                    outcome=outcome,
                )
                decision.say.pop("plan", None)
                await self._resolve_event_step(
                    state, node, outcome, thread, package, decision
                )
                return
            await self._ask_for_help(
                state, node, outcome, thread, package, decision, defer_to_reply=False
            )
            return
        if stage == "active":
            window_until = float(info.get("window_until") or 0.0)
            if window_until:
                if float(now) < window_until:
                    return
                # 短窗到点了（阶段 E3）：把这段时间攒下的话一起听，重新拿一次主意
                info = dict(info)
                info.pop("window_until", None)
                state.pending_help = info
                gathered = suggestions_from_contributions(thread.get("contributions") if thread else None)
                if thread is not None and gathered is not None:
                    package = self._thread_package(thread)
                    decision = self._cached_decision(thread) or (
                        default_decision(package) if package is not None else None
                    )
                    if package is not None and decision is not None:
                        state.pending_help = {}
                        self._apply_thread_target(state, outcome, thread)
                        await self._log_event(
                            state,
                            "help",
                            {
                                "title": package.title,
                                "stage": "window_close",
                                "kept": len(gathered.related),
                                "digest": contribution_digest(thread.get("contributions")),
                                "note": "收话的时间到了，她把这几句一起听进去",
                            },
                            outcome=outcome,
                        )
                        await self._run_event_step(
                            state,
                            node,
                            outcome,
                            thread,
                            package,
                            second_round=True,
                            suggestions=gathered,
                        )
                        return
            if float(now) < float(info.get("active_until") or 0.0):
                return
            info["state"] = "idle"
            info["reminder_sent"] = True
            info["idle_until"] = float(info.get("asked_at") or now) + max(
                1.0, float(getattr(config, "idle_minutes", 60.0) or 60.0)
            ) * 60.0
            state.pending_help = info
            root = current_step_payload(thread)
            text = ""
            # 这句话该说给哪个会话：她当初挑了别的会话就跟着她
            self._apply_thread_target(state, outcome, thread)
            if bool(getattr(config, "remind_when_ignored", True)) and not self.conversation_active(
                state
            ):
                text = await self._compose_remind_line(
                    state,
                    title=str(info.get("title") or root.get("title") or "那件事"),
                    hook=str(root.get("hook") or ""),
                    asked=str(info.get("asked") or ""),
                )
            if text and self._event_public_speech(state):
                outcome.messages.append(text)
                outcome.speech_kind = "event"
            elif text:
                outcome.notes.append("她在睡觉，这句提醒没有发到群里")
            elif self.conversation_active(state):
                outcome.notes.append("大家正聊着天，不插那句「没人理我自己来」")
            else:
                outcome.notes.append("没人接话，她自己圆场的那句没写出来（这一轮不说）")
            await self._log_event(
                state,
                "help",
                {
                    "title": info.get("title"),
                    "stage": "remind",
                    "text": text,
                    "note": "" if text else "没写出圆场的话，保持安静",
                },
                outcome=outcome,
            )
            return
        if float(now) < float(info.get("idle_until") or 0.0):
            return
        state.pending_help = {}
        if thread is None:
            return
        package = self._thread_package(thread)
        decision = self._cached_decision(thread)
        if package is None:
            thread["status"] = "closed"
            return
        if decision is None:
            decision = default_decision(package)
        # 收尾这一句也要回到她当初选的那个会话，别落在 tick 所在的组代表会话上
        self._apply_thread_target(state, outcome, thread)
        await self._log_event(
            state,
            "help",
            {
                "title": package.title,
                "stage": "timeout",
                "note": "等不到人，她按自己的判断收尾",
            },
            outcome=outcome,
        )
        await self._log_event(
            state,
            "event_idle",
            {"title": package.title, "stage": "abandon"},
            outcome=outcome,
        )
        await self._resolve_event_step(
            state, node, outcome, thread, package, decision, suggestions=None
        )
        steps = list(thread.get("steps") or [])
        last_step = steps[-1] if steps and isinstance(steps[-1], dict) else {}
        if str(last_step.get("tier") or "") in ("fail", "narrow"):
            self.record_social_receipt(
                state,
                user_id="__group__",
                user_name="全群",
                kind="group_ignore",
                summary=f"刚才「{package.title}」在群里喊人没人搭理，最后差点没弄好",
                ttl_hours=24.0,
                now=now,
            )

    async def _filter_suggestions(
        self,
        state: WorldState,
        package: EventPackage,
        decision: Decision,
        messages: list[str],
    ):
        """群友的回应分拣：只丢无关的，起哄照留。"""

        config = self.world.events
        if not bool(getattr(config, "suggest_tools", True)):
            return None
        system, prompt = self.prompts.build_suggestion_filter_prompt(
            title=package.title,
            hook=package.hook,
            her_plan=decision.desc or "",
            messages=messages,
            red_lines=list(getattr(config, "red_lines", []) or []),
            pronoun=pronounce_for(getattr(self.world, "gender", "female")),
        )
        raw = await self._ask_judge(state.session_id, system, prompt)
        self._count_tool_param(state)
        return parse_suggestions(raw or "")

    def _record_thread_contributions(
        self,
        thread: dict[str, Any],
        suggestions: Any,
        *,
        user_id: str = "",
        user_name: str = "",
        session_id: str = "",
        now: float = 0.0,
    ) -> list[dict[str, Any]]:
        """把群友这一轮的话记进线索（阶段 E3）：带上来源，才好判定与追溯。"""

        rows = list(thread.get("contributions") or [])
        keep = max(1, int(getattr(self.world.contributions, "keep_rounds", 12) or 12))
        step = self._event_step_no(thread)
        revision = thread_revision(thread)
        added: list[dict[str, Any]] = []
        for item in list(getattr(suggestions, "related", []) or []):
            if not isinstance(item, dict):
                continue
            row = contribution_row(
                item,
                event_id=str(thread.get("id") or ""),
                user_id=user_id,
                user_name=str(item.get("from") or user_name or ""),
                session_id=session_id,
                step=step,
                revision=revision,
                now=now,
            )
            if not row.get("point"):
                continue
            rows.append(row)
            added.append(row)
        thread["contributions"] = rows[-keep:]
        return added

    def _contribution_rounds(self, thread: dict[str, Any]) -> int:
        return max(0, int(thread.get("help_rounds") or 0))

    async def _consume_help_reply(self, ctx: MessageContext) -> ReplyOutcome | None:
        """她正在等协助时，群友的回应先给事件线看一眼：能消化就消化，否则照常回复。"""

        if self.llm is None:
            return None
        async with self.session_state(ctx.session_id) as state:
            info = state.pending_help or {}
            if str(info.get("state") or "") not in ("active", "idle"):
                return None
            thread = self._thread_by_id(state, str(info.get("thread_id") or ""))
            package = self._thread_package(thread)
            if thread is None or package is None:
                state.pending_help = {}
                return None
            decision = self._cached_decision(thread) or default_decision(package)
            messages = [f"{ctx.user_name or '有人'}：{ctx.text}"]
            suggestions = await self._filter_suggestions(state, package, decision, messages)
            if suggestions is None or not suggestions.related:
                return None
            added = self._record_thread_contributions(
                thread,
                suggestions,
                user_id=ctx.user_id,
                user_name=ctx.user_name,
                session_id=ctx.session_id,
                now=self._event_time(),
            )
            window = max(0.0, float(getattr(self.world.contributions, "window_seconds", 0.0) or 0.0))
            if window > 0 and not info.get("window_until") and not suggestions.useful:
                # 短窗收集（阶段 E3）：头一句只是打气/起哄，先攒一会儿再一起处理，
                # 这一轮照常走普通回复——她要先把话接住。
                info = dict(info)
                info["window_until"] = float(self._event_time()) + window
                state.pending_help = info
                await self._log_event(
                    state,
                    "help",
                    {
                        "title": package.title,
                        "stage": "window",
                        "text": _clip_log(" / ".join(messages)),
                        "seconds": window,
                        "note": "先攒一小会儿，把这段时间的话一起听",
                    },
                    outcome=None,
                    # 这一轮回复发生在谁那儿就记谁（没有 outcome 可推，落点只能是它）
                    target=ctx.session_id,
                )
                return None
            rounds = self._contribution_rounds(thread)
            limit = max(0, int(getattr(self.world.contributions, "max_rounds", 3) or 3))
            # 有人对这件事说了话：事件线把这一轮吃掉，她不再走普通回复
            state.pending_help = {}
            node = self.node(state.node_id) or self.node(self.default_node_id())
            outcome = TickOutcome(session_id=ctx.session_id)
            outcome.place = ctx.session_id
            await self._log_event(
                state,
                "help",
                {
                    "title": package.title,
                    "stage": "reply",
                    # 原文 + 保留条数：只写"摘要"时，全被丢掉就会剩一条空记录
                    "text": _clip_log(" / ".join(messages)),
                    "kept": len(list(getattr(suggestions, "related", []) or [])),
                    "dropped": len(list(getattr(suggestions, "irrelevant", []) or [])),
                    "digest": suggestions.digest(),
                },
                outcome=outcome,
            )
            await self._log_event(
                state,
                "help",
                {
                    "title": package.title,
                    "stage": "contribution",
                    "kinds": [str(item.get("kind") or "") for item in added],
                    "who": str(ctx.user_name or ctx.user_id or ""),
                    "step": self._event_step_no(thread) - 1,
                    "revision": thread_revision(thread),
                    "digest": contribution_digest(added),
                    "useful": len(suggestions.useful),
                    "round": rounds + 1,
                },
                outcome=outcome,
            )
            if rounds >= limit:
                # 已经为群友的话改过太多次主意了：不再追问，按她自己的判断往下走
                await self._log_event(
                    state,
                    "help",
                    {
                        "title": package.title,
                        "stage": "rounds_exhausted",
                        "rounds": rounds,
                        "limit": limit,
                        "note": "问过太多次了，这一轮她不再改主意",
                    },
                    outcome=outcome,
                )
                await self._resolve_event_step(
                    state, node, outcome, thread, package, decision, suggestions=None
                )
                return ReplyOutcome(
                    ok=True,
                    messages=list(outcome.messages),
                    debug_messages=list(outcome.debug_messages),
                    debug_positions=list(outcome.debug_positions),
                )
            thread["help_rounds"] = rounds + 1
            await self._log_event(
                state,
                "help",
                {
                    "title": package.title,
                    "stage": "resolve",
                    "note": "她把建议听进去了，重新拿主意",
                },
                outcome=outcome,
            )
            await self._run_event_step(
                state,
                node,
                outcome,
                thread,
                package,
                second_round=True,
                suggestions=suggestions,
            )
            return ReplyOutcome(
                ok=True,
                messages=list(outcome.messages),
                debug_messages=list(outcome.debug_messages),
                debug_positions=list(outcome.debug_positions),
            )
