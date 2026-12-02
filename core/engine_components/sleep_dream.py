"""Engine subsystem: sleep_dream."""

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


class SleepDreamSubsystem(EngineComponent):
    """Domain subsystem for sleep_dream."""

    @staticmethod
    def _date_text(stamp: Any) -> str:
        """画像里的日期说成人话（``2026-09-17``）。"""

        try:
            value = float(stamp or 0.0)
        except (TypeError, ValueError):
            return ""
        if value <= 0:
            return ""
        return time.strftime("%Y-%m-%d", time.localtime(value))

    def _next_level_name(self, index: int) -> str:
        """比当前档位再高一档叫什么（到顶了返回空串）。"""

        levels = list(getattr(self.world.profile, "levels", None) or [])
        nxt = int(index) + 1
        if 0 <= nxt < len(levels):
            return str(getattr(levels[nxt], "name", "") or "")
        return ""

    def person_payload(
        self, session_id: str, user_id: str, *, include_superseded: bool = False
    ) -> dict[str, Any] | None:
        """把一个人的画像整理成提示词要用的 dict（关系写日期、动作写人话）。

        ``include_superseded``：她提到「以前 / 之前」时把被覆盖的旧事实也带上
        （``（旧说法）`` 前缀由 ``prompt._fact_lines`` 加）。默认只给现在还有效的。
        """

        view = self.profiles.view(
            session_id, user_id, include_superseded=include_superseded
        )
        if view is None:
            return None
        bonds: list[dict[str, Any]] = []
        for item in self.profiles.bonds(session_id, user_id, statuses=["current"]):
            bonds.append(
                {
                    "type": str(item.get("type") or ""),
                    "status": "current",
                    "since": self._date_text(item.get("since")),
                }
            )
        places: list[dict[str, str]] = []
        cards_all = dict(getattr(view, "cards", {}) or {})
        try:
            cards_all.update(self.profiles.cards_across_groups(view.user_id))
        except Exception:
            pass
        for sid, card in cards_all.items():
            text = " ".join(str(card or "").split())
            if not text:
                continue
            where = (
                self.session_note(str(sid))
                or self.session_group_name(str(sid))
                or self.session_label(str(sid))
            )
            places.append({"where": where, "card": text, "session_id": str(sid)})
        return {
            "user_id": view.user_id,
            "name": view.name,
            "qq_name": str(getattr(view, "qq_name", "") or ""),
            "places": places,
            "affinities": list(view.affinities),
            "bonds": bonds,
            "claims": [
                {
                    "type": str(item.get("type") or ""),
                    "since": self._date_text(item.get("since")),
                    "asserted_by": str(item.get("asserted_by") or ""),
                }
                for item in view.claims
            ],
            "past": [
                {
                    "type": str(item.get("type") or ""),
                    "since": self._date_text(item.get("since")),
                    "until": self._date_text(item.get("until")),
                }
                for item in view.past
            ],
            "affinity": view.affinity,
            # 信赖值（Trust v2）：仅由随机事件驱动，提示词只说靠谱度与事件理由（不带数字）；
            # 关闭 trust_enabled 时历史旧值也不再注入。
            "trust": (
                float(getattr(view, "trust", 0.0) or 0.0)
                if bool(getattr(getattr(self.world, "profile", None), "trust_enabled", True))
                else 0.0
            ),
            "trust_notes": (
                self.profiles.trust_notes(session_id, view.user_id)
                if bool(getattr(getattr(self.world, "profile", None), "trust_enabled", True))
                else []
            ),
            "level": {
                "name": view.level.name,
                "index": int(view.level_index or 0),
                "prompt": view.level.prompt,
                "deny": [
                    self.profiles.action_label(item) for item in (view.level.deny or [])
                ],
                # 再熟一点会到哪一档：提示词里用它说清"现在到哪儿为止"
                "next_name": self._next_level_name(int(view.level_index or 0)),
            },
            "negative": bool(getattr(view, "negative", False)),
            "facts": [
                {
                    "kind": str(item.get("kind") or "other"),
                    "text": str(item.get("text") or ""),
                    # 状态要透传：``prompt._fact_lines`` 靠它给旧说法加「（旧说法）」
                    # 前缀。以前这里只给 kind/text，前缀规则形同虚设。
                    "status": str(item.get("status") or "active"),
                }
                for item in view.facts
            ],
            "call_me": view.call_me,
            "call_him": view.call_him,
            "qq_name": view.qq_name,
            "cards": dict(view.cards or {}),
            "digest": view.digest,
            "note": view.note,
            "message_count": view.message_count,
            "days_known": view.days_known,
            # 时间锚点：提示词里要能说"上次跟你说话是多久前"
            #（想念那条线用的是同一对数，但那只在她主动找人时才算）
            "last_talked_at": view.last_talked_at,
            "last_seen_at": view.last_seen_at,
        }

    def other_people(
        self, state: WorldState, session_id: str, *, exclude_user_id: str = ""
    ) -> list[dict[str, Any]]:
        """聊天记录里最近说过话的其他人（去重，最多按配置给几个）。"""

        limit = max(1, int(self.world.profile.digest_limit))
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in reversed(self.chat_window(state, session_id)):
            user_id = str(item.get("user_id") or "")
            if not user_id or item.get("is_self") or user_id in seen:
                continue
            if exclude_user_id and user_id == str(exclude_user_id):
                continue
            seen.add(user_id)
            profile = self.profiles.profile(session_id, user_id)
            if profile is None:
                continue
            payload = dict(profile.get("payload") or {})
            names = [str(entry) for entry in (payload.get("names") or []) if str(entry)]
            bonds = self.profiles.bonds(session_id, user_id, statuses=["current"])
            rows.append(
                {
                    "user_id": user_id,
                    "name": names[-1] if names else str(payload.get("qq_name") or user_id),
                    "label": "、".join(str(bond.get("type") or "") for bond in bonds),
                    "digest": str(profile.get("digest") or ""),
                }
            )
            if len(rows) >= limit:
                break
        return rows

    def profile_block(self, state: WorldState, ctx: MessageContext | None = None) -> str:
        """「你在跟谁说话」那一段：当前说话人全文 + 其他人各一行。"""

        if not self.profiles.enabled():
            return ""
        session_id = str(getattr(ctx, "session_id", "") or state.session_id)
        user_id = str(getattr(ctx, "user_id", "") or "")
        # 她说「以前 / 之前」时才把被覆盖的旧事实带出来（标「（旧说法）」），
        # 平时只给现在还有效的那条——不然她分不清"现在在药店"和"以前在便利店"。
        wants_history = memory_supersede.wants_history(
            str(getattr(ctx, "text", "") or "")
        )
        person = (
            self.person_payload(session_id, user_id, include_superseded=wants_history)
            if user_id
            else None
        )
        receipt_fn = getattr(self, "social_receipt_for", None)
        per_receipt = receipt_fn(state, user_id) if (user_id and callable(receipt_fn)) else None
        is_priv = bool(getattr(ctx, "is_private", False)) or (
            ":FriendMessage:" in session_id or ":PrivateMessage:" in session_id
        )
        grp_receipt = (
            receipt_fn(state, "__group__")
            if (not is_priv and callable(receipt_fn))
            else None
        )
        if person is not None:
            person = self._apply_grudge_coldness(state, user_id, person)
        elif user_id and per_receipt is not None:
            # 即使他还没积累出完整人物档案，只要挂了个人短期记仇/救场账本也要带出来
            person = {
                "user_id": user_id,
                "name": str(getattr(ctx, "user_name", "") or user_id),
            }
        if person is not None and per_receipt is not None:
            person = {**person, "social_receipt": per_receipt}
        others = self.other_people(state, session_id, exclude_user_id=user_id)
        # 谁更值得信赖（T15-S3）：取 |trust| 最大的前 3 个，排除当前说话人
        #（他自己的那一句已经写在他的画像段里了，不重复念）。
        trust_rows = (
            self.profiles.trust_ranking(session_id, limit=3, exclude=user_id)
            if bool(getattr(getattr(self.world, "profile", None), "trust_enabled", True))
            else []
        )
        return self.prompts.profile_block(
            person,
            others,
            limit_others=int(self.world.profile.digest_limit),
            trust_rows=trust_rows,
            group_ignore_receipt=grp_receipt,
        )

    def _apply_grudge_coldness(
        self, state: WorldState, user_id: str, person: dict[str, Any]
    ) -> dict[str, Any]:
        """她记着这个人的账 → 对他的**生效档位降一档**（关系、好感都不动）。

        降档走的是同一套 levels 表，所以"这一档还不能做"会自动跟着变。
        """

        config = self.world.profile
        if not bool(getattr(config, "grudge_enabled", True)):
            return person
        if self.grudge_for(state, user_id) is None:
            return person
        drop = max(0, int(getattr(config, "grudge_level_drop", 1) or 0))
        levels = list(getattr(config, "levels", None) or [])
        if drop <= 0 or not levels:
            return person
        index = max(0, int((person.get("level") or {}).get("index") or 0) - drop)
        level = levels[index]
        cold = dict(person)
        cold["level"] = {
            "name": level.name,
            "index": index,
            "prompt": level.prompt,
            "deny": [self.profiles.action_label(item) for item in (level.deny or [])],
            "next_name": self._next_level_name(index),
            # 编辑器/调试里能看出这一档是被"气着"压下来的
            "cold": True,
        }
        return cold

    def consolidate_mode(self) -> str:
        """整理走哪条路：``incremental_jobs``（阶段F，默认）还是 ``legacy``（老整窗）。"""

        config = getattr(self.world, "consolidation", None)
        return normalize_mode(getattr(config, "mode", MODE_INCREMENTAL))

    def _recall_focus_user(self, state: WorldState, text: str) -> str:
        """这段话里点名了谁（按画像里的名字 / 昵称 / QQ 号对）。"""

        body = str(text or "")
        if not body.strip():
            return ""
        for row in self.profiles.list_people(state.session_id, limit=200):
            user_id = str(row.get("user_id") or "")
            payload = dict(row.get("payload") or {})
            names = [str(item) for item in (payload.get("names") or []) if str(item)]
            if str(payload.get("qq_name") or ""):
                names.append(str(payload.get("qq_name")))
            for name in [*names, user_id]:
                if name and len(name) >= 2 and name in body:
                    return user_id
        return ""

    def take_due_reviews(
        self, state: WorldState, persona_id: str = ""
    ) -> list[dict[str, Any]]:
        """到点该回访的记忆：按配额取几条，并把下一次回访往后排。

        配额（可配）：每天最多 ``recall_daily_max`` 次、同一个人每天最多
        ``recall_per_user_daily_max`` 次、同一件事 ``recall_topic_gap_days`` 天内不重复提。

        ``persona_id`` 原样透给记忆层做隔离：回访队列绝不能跨人格。无人值守的
        ``_tick_session`` 没有 ctx，只能传空串（"空身份命名空间"），见那里的注释。
        """

        config = self.world.profile
        if not bool(getattr(config, "enabled", True)):
            return []
        now = time.time()
        daily_max = max(0, int(getattr(config, "recall_daily_max", 5) or 0))
        per_user_max = max(0, int(getattr(config, "recall_per_user_daily_max", 2) or 0))
        gap_days = max(0, int(getattr(config, "recall_topic_gap_days", 7) or 0))
        if daily_max <= 0:
            return []
        log = [item for item in list(getattr(state, "review_visits", None) or []) if isinstance(item, dict)]
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        today_rows = [
            item for item in log if str(item.get("day") or "") == today
        ]
        if len(today_rows) >= daily_max:
            return []
        per_user: dict[str, int] = {}
        for item in today_rows:
            key = str(item.get("user_id") or "")
            per_user[key] = per_user.get(key, 0) + 1
        picked: list[dict[str, Any]] = []
        rows = self.memory.due_reviews(
            session_ids=self.group_sessions(state.session_id),
            persona_id=str(persona_id or ""),
            now=now,
            limit=8,
        )
        for row in rows:
            user_id = next(
                (
                    str(entry)
                    for entry in (row.get("participants") or row.get("related_users") or [])
                    if str(entry)
                ),
                "",
            )
            if user_id and per_user.get(user_id, 0) >= per_user_max:
                continue
            if gap_days:
                mentioned = [
                    item
                    for item in log
                    if int(item.get("memory_id") or 0) == int(row.get("id") or 0)
                ]
                if mentioned and now - float(mentioned[-1].get("at") or 0.0) < gap_days * 86400:
                    continue
            picked.append(row)
            per_user[user_id] = per_user.get(user_id, 0) + 1
            if len(picked) >= 2:
                break
        if not picked:
            return []
        for row in picked:
            step = int(row.get("recall_count") or 0)
            days = (1.0, 3.0, 7.0, 30.0)[max(0, min(step, 3))]
            self.memory.schedule_review(int(row["id"]), next_at=now + days * 86400)
            user_id = next(
                (
                    str(entry)
                    for entry in (row.get("participants") or row.get("related_users") or [])
                    if str(entry)
                ),
                "",
            )
            log.append(
                {
                    "at": now,
                    "day": today,
                    "memory_id": int(row.get("id") or 0),
                    "user_id": user_id,
                }
            )
        state.review_visits = log[-100:]
        return picked

    def review_block(self, state: WorldState, persona_id: str = "") -> str:
        """「你忽然想起」那一段：到点的回访写进提示词，给她主动找人的由头。

        ``persona_id`` 只是透传（见 :meth:`take_due_reviews`）：回访的记忆必须和
        当前人格同一个桶，否则等于把别人格的私事念给她听。
        """

        rows = self.take_due_reviews(state, persona_id)
        if not rows:
            return ""
        lines: list[str] = []
        for row in rows:
            text = " ".join(str(row.get("content") or "").split())
            if not text:
                continue
            user_id = next(
                (
                    str(entry)
                    for entry in (row.get("participants") or row.get("related_users") or [])
                    if str(entry)
                ),
                "",
            )
            name = ""
            where = ""
            if user_id:
                profile = self.profiles.profile(state.session_id, user_id)
                if profile is not None:
                    payload = dict(profile.get("payload") or {})
                    names = [str(item) for item in (payload.get("names") or []) if str(item)]
                    name = names[-1] if names else str(payload.get("qq_name") or user_id)
                where = self._person_places(state, user_id)
            body = f"- {text}"
            if name:
                body += f"（关于 {name}）"
            if where:
                body += f"；想提就对他说（{where}）"
            lines.append(body)
        if not lines:
            return ""
        return (
            self.REVIEW_LINE_PREFIX
            + "\n（这些是你自己想起来的事：想提就顺口提一句，不想说也可以只放在心里）\n"
            + "\n".join(lines)
        )

    async def maybe_consolidate(self, state: WorldState) -> dict[str, Any] | None:
        """她睡着时整理这段经历；**一段睡眠最多两次**，不满足条件就什么都不做。

        节奏（都可配）：睡下 20 分钟 → 第一次（把白天的经历消化掉）；睡满 5 小时 →
        补一次（睡前最后聊的那几句这时才进去）。醒来这一段就结束了，下次睡下重新算。
        小睡只做轻整理，一段一次。
        """

        config = self.world.profile
        if not bool(getattr(config, "enabled", True)):
            return None
        if not bool(getattr(config, "consolidate_enabled", True)):
            return None
        key = str(state.session_id)
        now = self._now()
        incremental = self.consolidate_mode() == MODE_INCREMENTAL
        awake = str(state.state) not in (STATE_SLEEPING, STATE_NAPPING)
        if awake:
            # 醒了：这一段睡眠结束，下次重新计时（增量路径下顺手把分集收口）
            self._sleep_mark.pop(key, None)
            self._sleep_passes.pop(key, None)
            if incremental:
                await self._settle_sleep_episode(key, now)
            return None
        mark = self._sleep_mark.get(key)
        if mark is None:
            started, passes = float(now), 0
            if incremental:
                # 重启过也算同一段：次数从存档里接着数，不重置（F2）
                started, passes = await self._resume_sleep_episode(state, now)
                self._episode_open.add(key)
            self._sleep_mark[key] = float(started)
            self._sleep_passes[key] = int(passes or 0)
            if incremental and float(started) >= float(now):
                # 真的刚睡下：先让她睡沉一点
                return None
            mark = float(started)
        elapsed = max(0.0, float(now) - float(mark))
        passes = int(self._sleep_passes.get(key) or 0)
        if str(state.state) == STATE_NAPPING:
            if not bool(getattr(config, "nap_consolidate", True)):
                return None
            if passes >= 1 or elapsed < self.CONSOLIDATE_NAP_MINUTES * 60:
                return None
            mode = "nap"
        else:
            first_after = max(1, int(getattr(config, "sleep_consolidate_minutes", 20) or 20))
            late_after = int(getattr(config, "sleep_consolidate_late_minutes", 300) or 0)
            if passes == 0:
                if elapsed < first_after * 60:
                    return None
            elif passes < self.CONSOLIDATE_MAX_PASSES and late_after > 0:
                # 第二次的条件：**睡到后半段**了（不是"距上次半小时又跑一次"）
                if elapsed < late_after * 60:
                    return None
            else:
                return None
            mode = "full"
        cursor = float(getattr(state, "consolidate_cursor", 0.0) or 0.0)
        if cursor and now - cursor < 60:
            # 同一瞬间被别的路径也触发过：只认一次
            return None
        result = await self.consolidate_now(state, mode=mode)
        if result is not None:
            self._sleep_passes[key] = passes + 1
            if incremental and bool(result.get("ok")):
                # 这一段的次数落盘：重启之后接着数（只有真整理成过才算一次）
                await self._note_sleep_pass(key, passes + 1)
        return result

    async def _resolve_consolidate_persona_id(
        self, state: WorldState, session_id: str
    ) -> str:
        """解析夜间整理当前生效的具名 ``persona_id``（缺省空串 = 无主桶）。"""

        pid = str(getattr(state, "persona_id", "") or "").strip()
        if pid:
            return pid
        getter = getattr(self.persona, "get_persona_id", None) if self.persona is not None else None
        if callable(getter):
            try:
                raw = getter(session_id)
                if inspect.isawaitable(raw):
                    raw = await raw
                return str(raw or "").strip()
            except Exception:
                return ""
        return ""

    async def consolidate_now(
        self, state: WorldState, *, mode: str = "full", dry_run: bool = False
    ) -> dict[str, Any] | None:
        """立刻整理一次（睡眠到点 / 编辑器手动点）。

        ``dry_run=True``：只跑一遍模型给你们看（提示词 + 模型原话 + 解析结果），不写库。
        """

        if self.consolidator is None:
            return None
        session_id = str(state.session_id)
        if self.consolidate_mode() == MODE_INCREMENTAL:
            # 阶段F：按登记序号做增量作业（一次作业 = 一个事务，见 _incremental_consolidate）
            return await self._incremental_consolidate(state, mode=mode, dry_run=dry_run)
        from ..memory_v2.consolidate_passes import should_skip_night_affinity

        records = self.chat_window(state, session_id)
        persona_id = await self._resolve_consolidate_persona_id(state, session_id)
        result = await self.consolidator.run(
            session_id=session_id,
            llm=(
                (lambda system, prompt: self._ask_consolidate(session_id, system, prompt))
                if self.consolidate_llm is not None
                else None
            ),
            mode=mode,
            chat_records=records,
            # 素材带来源标签：群和私聊共用一个世界，不标出"这是哪儿说的"，
            # 模型会把两处的对话压成同一件事（记忆还是各存各的，只是标签不同）
            session_labels=self.session_labels(state),
            current_session=session_id,
            persona_text=await self._persona_text(session_id),
            pending=self._consolidate_pending(state),
            dry_run=dry_run,
            # 她此刻在哪儿：整理写记忆时可选 node_id 的枚举把这儿排第一
            current_node=state.node_id,
            persona_id=persona_id,
            skip_affinity=should_skip_night_affinity(self.world),
        )
        if dry_run:
            return {
                "mode": mode,
                "ok": bool(result.ok),
                "note": result.note,
                "dry_run": True,
                "preview": result.preview,
                "raw": result.raw,
                "parsed": result.parsed,
            }
        # 游标用引擎时钟（和 maybe_consolidate 的记账同一个域，测试里可以推进假时钟）
        state.consolidate_cursor = self._now()
        if result.dream:
            state.last_dream = result.dream
        await self._log_event(
            state,
            "consolidate",
            {
                "mode": mode,
                "ok": bool(result.ok),
                "note": result.note or result.summary(),
                "memories": result.memories,
                "folded": result.folded,
                "facts": result.facts,
                "relations": result.relations,
                "digests": result.digests,
                "dream": result.dream,
                "skipped": result.skipped[:5],
                # 模型原话也留一份：整理结果不对时不用再复现
                "raw": result.raw[:600],
            },
        )
        return {
            "mode": mode,
            "ok": bool(result.ok),
            "note": result.note or result.summary(),
            "summary": result.summary(),
            "dream": result.dream,
            "skipped": result.skipped[:5],
            "raw": result.raw[:600],
            "counts": {
                "memories": result.memories,
                "merged": result.merged,
                "folded": result.folded,
                "facts": result.facts,
                "relations": result.relations,
                "digests": result.digests,
                "affinity": result.affinity,
            },
        }

    def _consolidate_doc_key(self, session_id: str) -> str:
        return f"{self.CONSOLIDATE_DOC_KEY}.{session_id}"

    def _empty_consolidate_doc(self) -> dict[str, Any]:
        return {"cursor": 0, "episode": None, "jobs": {}}

    async def _load_consolidate_doc(self, session_id: str) -> dict[str, Any]:
        """把这一份存档读出来；坏了也不炸——当作"还没有整理过"。"""

        doc = self._empty_consolidate_doc()
        try:
            raw = await self.db.call("kv_get", self._consolidate_doc_key(session_id))
        except Exception as exc:  # 读不出来就当空文档：整理可以慢慢再来
            self._log("debug", f"整理存档读不出来：{exc}")
            return doc
        if not isinstance(raw, dict):
            return doc
        doc["cursor"] = max(0, int(raw.get("cursor") or 0))
        episode = raw.get("episode")
        if isinstance(episode, dict):
            try:
                doc["episode"] = EpisodeRecord.from_dict(episode)
            except Exception:
                doc["episode"] = None
        jobs: dict[str, JobRecord] = {}
        for job_id, item in dict(raw.get("jobs") or {}).items():
            if not isinstance(item, dict):
                continue
            try:
                record = JobRecord.from_dict({**item, "id": str(item.get("id") or job_id)})
            except Exception:
                continue
            jobs[str(job_id)] = record
        doc["jobs"] = jobs
        return doc

    def _dump_consolidate_doc(self, doc: dict[str, Any]) -> dict[str, Any]:
        episode = doc.get("episode")
        return {
            "cursor": int(doc.get("cursor") or 0),
            "episode": episode.as_dict() if isinstance(episode, EpisodeRecord) else None,
            "jobs": {
                str(job_id): job.as_dict()
                for job_id, job in dict(doc.get("jobs") or {}).items()
                if isinstance(job, JobRecord)
            },
        }

    async def _save_consolidate_doc(self, session_id: str, doc: dict[str, Any]) -> None:
        """存档只有"作业记账"（游标 / 分集 / 作业表），写失败不影响记忆本身。"""

        try:
            await self.db.call("kv_set", self._consolidate_doc_key(session_id), self._dump_consolidate_doc(doc))
        except Exception as exc:
            self._log("debug", f"整理存档写不进去：{exc}")

    def _prune_jobs(self, doc: dict[str, Any]) -> None:
        """作业记多了就按"最久没动"淘汰**已了结**的那些（没跑完的留着给面板看）。"""

        limit = max(1, int(getattr(self.world.consolidation, "keep_jobs", 40) or 40))
        jobs = dict(doc.get("jobs") or {})
        if len(jobs) <= limit:
            return
        settled = sorted(
            (job for job in jobs.values() if isinstance(job, JobRecord) and job.settled),
            key=lambda item: (float(item.updated_at or 0.0), item.id),
        )
        for job in settled[: max(0, len(jobs) - limit)]:
            jobs.pop(job.id, None)
        doc["jobs"] = jobs

    async def _resume_sleep_episode(self, state: WorldState, now: float) -> tuple[float, int]:
        """睡下了：接着上一条分集跑（重启也算同一段），没有就开一条新的。

        返回 ``(这段睡眠的起始时刻, 已经整理过几次)``。**次数从存档里读**，
        所以进程重启不会把"一段最多两次"重新送她两次（F2）。
        """

        session_id = str(state.session_id)
        kind = "nap" if str(state.state) == STATE_NAPPING else "sleep"
        doc = await self._load_consolidate_doc(session_id)
        episode = doc.get("episode")
        if isinstance(episode, EpisodeRecord) and episode.open and str(episode.kind) == kind:
            return float(episode.started_at or now), int(episode.passes or 0)
        if isinstance(episode, EpisodeRecord) and episode.open:
            # 上一段没收口（小睡接整觉 / 崩在睡眠里）：先合上再开新的
            episode.closed_at = float(now)
        fresh = EpisodeRecord(
            id=f"episode-{int(float(now))}-{hashlib.sha1(session_id.encode('utf-8')).hexdigest()[:6]}",
            session_id=session_id,
            node_id=str(getattr(state, "node_id", "") or ""),
            kind=kind,
            started_at=float(now),
            cursor=int(doc.get("cursor") or 0),
        )
        doc["episode"] = fresh
        await self._save_consolidate_doc(session_id, doc)
        return float(now), 0

    async def _settle_sleep_episode(self, session_id: str, now: float) -> None:
        """醒了：把这一段睡眠的分集收口（每一段醒着的时间只查一次存档）。"""

        key = str(session_id)
        if key in self._episode_checked and key not in self._episode_open:
            return
        self._episode_checked.add(key)
        self._episode_open.discard(key)
        doc = await self._load_consolidate_doc(key)
        episode = doc.get("episode")
        if isinstance(episode, EpisodeRecord) and episode.open:
            episode.closed_at = float(now)
            doc["episode"] = episode
            await self._save_consolidate_doc(key, doc)

    async def _note_sleep_pass(self, session_id: str, passes: int) -> None:
        """这一段的次数落盘（进程重启后接着数）。"""

        doc = await self._load_consolidate_doc(session_id)
        episode = doc.get("episode")
        if not isinstance(episode, EpisodeRecord):
            return
        episode.passes = max(0, int(passes or 0))
        doc["episode"] = episode
        await self._save_consolidate_doc(session_id, doc)

    def _next_consolidate_job(
        self, session_id: str, doc: dict[str, Any], latest: int, *, mode: str, now: float
    ) -> JobRecord | None:
        """下一件该做的作业：先把欠账（失败退避到点的）补完，再按游标开新的。"""

        jobs: dict[str, JobRecord] = dict(doc.get("jobs") or {})
        owed = [job for job in jobs.values() if job.open and retry_due(job, now)]
        if owed:
            owed.sort(key=lambda item: (float(item.created_at or 0.0), item.id))
            return owed[0]
        cursor = max(0, int(doc.get("cursor") or 0))
        if int(latest) <= cursor:
            return None
        work = "nap" if str(mode) == "nap" else "full"
        job_id = job_id_for(session_id, from_seq=cursor, to_seq=int(latest), mode=work)
        known = jobs.get(job_id)
        if known is not None:
            if known.settled:
                # 作业做完了但游标没推上去（崩在两次写之间）：先把游标补齐
                doc["cursor"] = max(cursor, int(known.next_seq or known.to_seq or cursor))
                doc["_dirty"] = True
            return None
        episode = doc.get("episode")
        job = JobRecord(
            id=job_id,
            session_id=session_id,
            mode=work,
            episode_id=str(getattr(episode, "id", "") or ""),
            from_seq=cursor,
            to_seq=int(latest),
            next_seq=cursor,
            created_at=float(now),
            updated_at=float(now),
        )
        jobs[job_id] = job
        doc["jobs"] = jobs
        return job

    async def _incremental_consolidate(
        self, state: WorldState, *, mode: str = "full", dry_run: bool = False
    ) -> dict[str, Any] | None:
        """阶段F 的入口：一次调用做最多 ``consolidation.jobs_per_sleep`` 件作业。"""

        session_id = str(state.session_id)
        now = self._now()
        if dry_run:
            # 想看看模型会说什么：拿"游标之后还没整理的那一段"当素材试跑，不写任何东西
            return await self._preview_incremental(state, mode=mode, now=now)
        doc = await self._load_consolidate_doc(session_id)
        # 信赖值衰减（T15-S3）：只在夜间整理里跑一次，**只有负信赖**朝 0 靠拢 10%
        #（正信赖不淡——信得过就是信得过）。失败只记一句，绝不阻断整理。
        try:
            faded = self.profiles.decay_trust(session_id, now=now)
        except Exception as exc:
            faded = []
            self._log("warn", f"信赖衰减没跑成（不影响整理）：{exc}")
        latest = int(await self.db.call("latest_source_event_seq") or 0)
        budget = max(0, int(getattr(self.world.consolidation, "jobs_per_sleep", 4) or 0))
        runs: list[dict[str, Any]] = []
        while budget > 0:
            job = self._next_consolidate_job(session_id, doc, latest, mode=mode, now=now)
            if job is None:
                break
            runs.append(await self._run_consolidate_job(state, doc, job, now=self._now()))
            budget -= 1
        if doc.pop("_dirty", False) and not runs:
            await self._save_consolidate_doc(session_id, doc)
        counts: dict[str, int] = {}
        dreams: list[str] = []
        skipped: list[str] = []
        raw = ""
        for item in runs:
            for key, value in dict(item.get("counts") or {}).items():
                counts[key] = int(counts.get(key) or 0) + int(value or 0)
            if item.get("dream"):
                dreams.append(str(item["dream"]))
            skipped.extend([str(one) for one in (item.get("skipped") or [])])
            if item.get("raw"):
                raw = str(item["raw"])
        ok = bool(runs) and all(bool(item.get("ok")) for item in runs)
        if not runs:
            note = "还没有新的经历要整理"
        elif ok:
            note = "；".join(str(item.get("note") or "") for item in runs if item.get("note"))
        else:
            note = "；".join(str(item.get("note") or item.get("error") or "") for item in runs)
        return {
            "mode": mode,
            "ok": ok,
            "note": note,
            "summary": note,
            "dream": dreams[-1] if dreams else "",
            "skipped": skipped[:5],
            "raw": raw[:600],
            "counts": counts,
            "jobs": [item.get("job") or {} for item in runs],
            "cursor": int(doc.get("cursor") or 0),
        }

    async def _job_material(
        self, state: WorldState, job: JobRecord
    ) -> tuple[Any, list[dict[str, Any]], list[dict[str, Any]]]:
        """把这一段的素材冻出来：``(WindowPlan, 整理器认的行, 来源事件行)``。"""

        window = max(1, int(getattr(self.world.consolidation, "window", 200) or 200))
        sid = str(job.session_id or state.session_id)
        try:
            scope = str(self.topic_scope(sid) or "").strip()
        except Exception:
            scope = ""
        session_ids: list[str] = []
        for item in [sid, *(self.session_labels(state) or {}).keys()]:
            val = str(item or "").strip()
            if val and val not in session_ids:
                session_ids.append(val)
        rows = await self.db.call(
            "list_source_events_window",
            after_seq=int(job.from_seq),
            to_seq=int(job.to_seq),
            limit=window,
            scope_id=scope,
            session_ids=session_ids,
        )
        plan = plan_window(
            list(rows or []),
            session_id=sid,
            from_seq=int(job.from_seq),
            to_seq=int(job.to_seq),
            limit=window,
            scope_id=scope,
            allowed_sessions=session_ids,
        )
        return plan, window_chat_rows(plan.rows), list(plan.rows)

    async def _preview_incremental(
        self, state: WorldState, *, mode: str = "full", now: float = 0.0
    ) -> dict[str, Any]:
        """只试跑：拿还没整理的那一段素材问一次模型，什么都不写。"""

        session_id = str(state.session_id)
        if self.consolidate_llm is None:
            return {"mode": mode, "ok": False, "note": "没有可用的整理模型", "dry_run": True,
                    "preview": "", "raw": "", "parsed": {}}
        doc = await self._load_consolidate_doc(session_id)
        cursor = max(0, int(doc.get("cursor") or 0))
        latest = int(await self.db.call("latest_source_event_seq") or 0)
        probe = JobRecord(
            id=job_id_for(session_id, from_seq=cursor, to_seq=latest, mode="full"),
            session_id=session_id,
            mode="full",
            from_seq=cursor,
            to_seq=latest,
        )
        plan, records, _rows = await self._job_material(state, probe)
        if plan.empty:
            return {"mode": mode, "ok": False, "note": "还没有新的经历要整理", "dry_run": True,
                    "preview": "", "raw": "", "parsed": {}}
        persona_id = await self._resolve_consolidate_persona_id(state, session_id)
        system, prompt = self.consolidator.build_prompt(
            session_id=session_id,
            records=records,
            mode=mode,
            persona_text=await self._persona_text(session_id),
            pending=self._consolidate_pending(state),
            session_labels=self.session_labels(state),
            current_session=session_id,
            now=now or self._now(),
            current_node=state.node_id,
            persona_id=persona_id,
        )
        if not system:
            return {"mode": mode, "ok": False, "note": "没有可用的整理模型", "dry_run": True,
                    "preview": "", "raw": "", "parsed": {}}
        reply = await self._ask_consolidate(session_id, system, prompt)
        parsed = extract_json_object(reply or "")
        return {
            "mode": mode,
            "ok": bool(parsed),
            "note": "试跑：没有写任何东西",
            "dry_run": True,
            "preview": prompt,
            "raw": str(reply or "")[:600],
            "parsed": parsed if isinstance(parsed, dict) else {},
        }

    async def _run_consolidate_job(
        self, state: WorldState, doc: dict[str, Any], job: JobRecord, *, now: float
    ) -> dict[str, Any]:
        """一件作业：短锁领作业 + 冻结素材 → **锁外**问模型 → 校验 → 一个事务提交。

        规矩（计划 §10 F2/F3）：素材在作业里冻住（重试用同一段）；失败**不推进游标、不占
        已完成次数**；成功时"记忆 + 画像 + 事实 + 游标 + 作业"在**同一个事务**里落，
        不许部分成功却标全成功。
        """

        session_id = str(job.session_id or state.session_id)
        jobs: dict[str, JobRecord] = dict(doc.get("jobs") or {})
        jobs[job.id] = job
        doc["jobs"] = jobs
        job.claim(now)
        # 领作业先落一次盘：这一步崩了下次也是"同一段素材、重试次数 +1"
        await self._save_consolidate_doc(session_id, doc)
        plan, records, event_rows = await self._job_material(state, job)
        job.next_seq = int(plan.next_seq)
        job.event_ids = list(plan.event_ids)
        job.item_count = len(plan.rows)
        if plan.empty:
            # 空区间：没有素材要整理，但游标要往前走（不然每轮都重读同一段空区间）
            job.no_change(now, note="这一段没有新素材")
            doc["cursor"] = max(int(doc.get("cursor") or 0), int(job.next_seq))
            jobs[job.id] = job
            await self._save_consolidate_doc(session_id, doc)
            return {"mode": job.mode, "ok": True, "note": job.note, "job": job_summary(job), "counts": {}}

        if self.consolidate_llm is None:
            job.fail(now, "没有可用的整理模型")
            jobs[job.id] = job
            await self._save_consolidate_doc(session_id, doc)
            return {"mode": job.mode, "ok": False, "note": job.error, "job": job_summary(job), "counts": {}}

        from ..memory_v2.consolidate_passes import (
            ask_two_pass_consolidation,
            should_run_night_trust,
            strip_disallowed_proposal_fields,
        )

        persona_id = await self._resolve_consolidate_persona_id(state, session_id)
        known = self.consolidator.known_ids(session_id, records)
        allowed = self.consolidator.memory_ids(
            session_id, limit=max(240, len(records)), persona_id=persona_id
        )
        aliases = window_aliases(event_rows)
        persona_text = await self._persona_text(session_id)
        pending = self._consolidate_pending(state)
        session_labels = self.session_labels(state)
        two_pass = str(job.mode or "full") == "full"
        system, prompt = self.consolidator.build_prompt(
            session_id=session_id,
            records=records,
            mode=job.mode,
            persona_text=persona_text,
            pending=pending,
            session_labels=session_labels,
            current_session=session_id,
            now=now,
            current_node=state.node_id,
            persona_id=persona_id,
        )
        if not system:
            job.fail(now, "没有可用的整理模型")
            jobs[job.id] = job
            await self._save_consolidate_doc(session_id, doc)
            return {"mode": job.mode, "ok": False, "note": job.error, "job": job_summary(job), "counts": {}}

        parsed: dict[str, Any] | None = None
        reply: str | None = None
        try:
            # 慢调用放在让出世界状态锁的那一段里：别人能照常跟她说话
            async with self.state_lock_yielded(state):
                if two_pass:
                    parsed, reply = await ask_two_pass_consolidation(
                        self,
                        session_id=session_id,
                        records=records,
                        event_rows=event_rows,
                        mode=job.mode,
                        now=now,
                        persona_id=persona_id,
                        persona_text=persona_text,
                        pending=pending,
                        session_labels=session_labels,
                        current_node=state.node_id,
                    )
                else:
                    reply = await self._ask_consolidate(session_id, system, prompt)
                    parsed = extract_json_object(reply or "") if reply else None
        except Exception as exc:  # 让锁失败之类：算这一件作业的失败，不炸整轮
            reply = None
            parsed = None
            self._log("debug", f"整理作业让锁失败：{exc}")
        if not reply:
            job.fail(now, "整理模型没有回应")
            jobs[job.id] = job
            await self._save_consolidate_doc(session_id, doc)
            return {
                "mode": job.mode, "ok": False, "note": job.error, "error": job.error,
                "job": job_summary(job), "counts": {},
            }
        if not isinstance(parsed, dict):
            job.fail(now, "整理模型没有给出可用的 JSON")
            jobs[job.id] = job
            await self._save_consolidate_doc(session_id, doc)
            return {
                "mode": job.mode, "ok": False, "note": job.error, "error": job.error,
                "job": job_summary(job), "counts": {}, "raw": str(reply)[:600],
            }
        # 信赖值（T15-S3）：关闭时不主动结算，仍摘出字段防止报未知键。
        trust_raw = self.consolidator.take_trust(parsed)
        trust_skipped: list[str] = []
        trust_items: list[dict[str, Any]] = []
        if should_run_night_trust(self.world):
            try:
                trust_items = self.consolidator.validate_trust_items(
                    trust_raw,
                    session_id=session_id,
                    material=event_rows,
                    now=now,
                    known=known,
                    skipped=trust_skipped,
                )
            except Exception as exc:  # 核验本身出错：这次不计分，但整理照跑
                self._log("warn", f"信赖证据核验失败（这次不计分）：{exc}")
        validated = validate_proposal(
            parsed,
            known=known,
            allowed_memory_ids=allowed,
            material=event_rows,
            aliases=aliases,
            session_id=session_id,
            now=now,
        )
        strip_disallowed_proposal_fields(
            validated.payload, world=self.world, skipped=validated.skipped
        )
        validated.skipped.extend(trust_skipped)
        payload = stamp_operation_keys(validated.payload, job.id)
        # 梦单独一类素材（F4）：从这一次的提交里摘出来，走自己的事务与预算
        dream_text = str(payload.pop("dream", "") or "")
        # 谈资（T8-2 夜间通道）和梦一样是"单独一类"：不进记忆/事实，事务后逐条登记
        talk_items = [item for item in (payload.pop("talk", []) or []) if isinstance(item, Mapping)]
        counts: dict[str, int] = {}
        try:
            if not validated.changed:
                job.no_change(now, note="模型说没有什么要记的")
                jobs[job.id] = job
                doc["cursor"] = max(int(doc.get("cursor") or 0), int(job.next_seq))
                await self._save_consolidate_doc(session_id, doc)
            else:
                def commit(_conn: Any) -> Any:
                    outcome = self.consolidator.apply_proposal(
                        session_id,
                        payload,
                        mode=job.mode,
                        now=now,
                        known=known,
                        persona_id=persona_id,
                    )
                    try:
                        self.profiles.sweep_expired_facts(session_id, known, now=now)
                    except Exception:
                        pass
                    job.finish(
                        now,
                        counts={
                            "memories": outcome.memories,
                            "merged": outcome.merged,
                            "folded": outcome.folded,
                            "facts": outcome.facts,
                            "relations": outcome.relations,
                            "digests": outcome.digests,
                            "affinity": outcome.affinity,
                        },
                        note=outcome.summary(),
                    )
                    doc["cursor"] = max(int(doc.get("cursor") or 0), int(job.next_seq))
                    jobs[job.id] = job
                    doc["jobs"] = jobs
                    self._prune_jobs(doc)
                    # 游标与写入同一事务：崩在这里就整体回滚，下次重取这一段
                    self.db.raw.kv_set(
                        self._consolidate_doc_key(session_id), self._dump_consolidate_doc(doc)
                    )
                    return outcome

                outcome = await self.db.transaction(commit)
                counts = {
                    "memories": outcome.memories,
                    "merged": outcome.merged,
                    "folded": outcome.folded,
                    "facts": outcome.facts,
                    "relations": outcome.relations,
                    "digests": outcome.digests,
                    "affinity": outcome.affinity,
                }
        except Exception as exc:
            # 事务回滚了：作业记一次失败（退避后重取同一段素材），游标不动
            job.fail(now, f"整理提交失败：{exc}")
            jobs[job.id] = job
            doc["jobs"] = jobs
            await self._save_consolidate_doc(session_id, doc)
            self._log("debug", f"整理作业提交失败：{exc}")
            await self._log_event(
                state,
                "consolidate",
                {"mode": job.mode, "job": job.id, "ok": False, "error": job.error,
                 "attempts": job.attempts, "from_seq": job.from_seq, "to_seq": job.to_seq},
            )
            return {
                "mode": job.mode, "ok": False, "note": job.error, "error": job.error,
                "job": job_summary(job), "counts": {},
            }
        # 信赖值（T15-S3）：事务**外**落库（画像是 payload 字段，跟记忆不是一个事务）。
        # 幂等靠 ``source_kind="consolidate"`` + ``source_id="{作业}:{类别}"``：同一件作业
        # 重试、同一个人同一种判断，只会加一次分。写失败只 WARN，不影响这次整理。
        if trust_items:
            try:
                applied_trust = self.consolidator.apply_trust_items(
                    session_id,
                    trust_items,
                    now=now,
                    source_id=str(job.id),
                )
            except Exception as exc:
                applied_trust = 0
                self._log("warn", f"信赖值没写进去（不影响整理）：{exc}")
            if applied_trust:
                counts["trust"] = applied_trust
        dream = ""
        if dream_text:
            dream = await self._commit_dream(
                state, doc, dream_text, job=job, now=now, persona_id=persona_id
            )
        if talk_items:
            try:
                talked = await self._commit_talk(state, talk_items, job=job)
            except Exception as exc:  # 谈资没登记不影响这次整理已经提交的记忆
                talked = 0
                self._log("debug", f"夜间谈资没登记：{exc}")
            if talked:
                counts["talk"] = talked
        await self._log_event(
            state,
            "consolidate",
            {
                "mode": job.mode,
                "job": job.id,
                "ok": True,
                "from_seq": job.from_seq,
                "to_seq": job.to_seq,
                "items": job.item_count,
                "memories": counts.get("memories", 0),
                "facts": counts.get("facts", 0),
                "relations": counts.get("relations", 0),
                "folded": counts.get("folded", 0),
                "trust": counts.get("trust", 0),
                "skipped": validated.skipped[:5],
                "dream": dream,
                "raw": str(reply)[:600],
            },
        )
        return {
            "mode": job.mode,
            "ok": True,
            "note": job.note or "整理完了",
            "job": job_summary(job),
            "counts": counts,
            "skipped": validated.skipped[:5],
            "raw": str(reply)[:600],
            "dream": dream,
        }

    async def _commit_dream(
        self,
        state: WorldState,
        doc: dict[str, Any],
        text: str,
        *,
        job: JobRecord,
        now: float,
        persona_id: str = "",
    ) -> str:
        """梦（阶段F4）：单独一类素材、独立的作业与事务，失败不影响记忆提交。"""

        config = getattr(self.world, "dream", None)
        if not bool(getattr(config, "enabled", False)):
            return ""
        chance = max(0.0, min(1.0, float(getattr(config, "chance", 0.3) or 0.0)))
        if chance <= 0.0 or not (self.rng.random() < chance):
            return ""
        dream_job = JobRecord(
            id=job_id_for(str(job.session_id), from_seq=job.from_seq, to_seq=job.to_seq, mode="dream"),
            session_id=str(job.session_id),
            mode="dream",
            episode_id=str(job.episode_id or ""),
            from_seq=int(job.from_seq),
            to_seq=int(job.to_seq),
            next_seq=int(job.next_seq),
        )
        dream_job.claim(now)
        jobs: dict[str, JobRecord] = dict(doc.get("jobs") or {})
        jobs[dream_job.id] = dream_job
        doc["jobs"] = jobs
        try:
            def commit(_conn: Any) -> Any:
                written = self.consolidator.apply_proposal(
                    str(job.session_id),
                    {"dream": text},
                    mode="full",
                    now=now,
                    known=None,
                    persona_id=persona_id,
                )
                dream_job.finish(now, counts={"dream": 1}, note="做了个梦")
                jobs[dream_job.id] = dream_job
                doc["jobs"] = jobs
                self._prune_jobs(doc)
                self.db.raw.kv_set(
                    self._consolidate_doc_key(str(job.session_id)), self._dump_consolidate_doc(doc)
                )
                return written

            written = await self.db.transaction(commit)
        except Exception as exc:
            dream_job.fail(now, f"梦没记下：{exc}")
            jobs[dream_job.id] = dream_job
            doc["jobs"] = jobs
            await self._save_consolidate_doc(str(job.session_id), doc)
            self._log("debug", f"梦没记下：{exc}")
            return ""
        dream = str(getattr(written, "dream", "") or text)
        try:
            # 梦也可以变成谈资，但要标清"这是梦、不是真事"（F4）
            await self.register_source_topic(
                state,
                summary=f"做了个梦：{dream}",
                source_kind=SOURCE_KIND_DREAM,
                facts=(dream,),
                episode_id=str(getattr(doc.get("episode"), "id", "") or job.episode_id or ""),
                source_event_ids=(),
                details={"dream": True, "unreal": True, "job": dream_job.id},
                # 梦排在"聊天里聊出来的事"后面：默认门槛 0.5 下不会被她主动提，
                # 只有把「多要紧的事才主动提」调到很低，梦才会自己冒出来。
                importance=0.4,
                topic_id=dream_job.id,
                # 梦里可能出现任何东西——她白天听来的私事、别人的秘密，都可能在梦里
                # 重演一遍。梦不是"她真的干过的事"，讲出去既没根据又可能漏别人的话，
                # 所以直接按私密档记（清单 §2.2 对梦素材的口径），只在本会话说。
                sensitivity=VISIBILITY_PRIVATE,
                origin_session_id=str(state.session_id or ""),
            )
        except Exception as exc:  # 谈资没登记不影响梦本身
            self._log("debug", f"梦的谈资没登记：{exc}")
        return dream

    async def _commit_talk(
        self, state: WorldState, items: Iterable[Any], *, job: JobRecord
    ) -> int:
        """夜间通道（T8-2）：整理时从当天对话里抽出"以后可以聊的事"。

        每条都已经过 :func:`core.consolidate_jobs.validate_proposal`（摘要 ≤40 字、
        来源事件必须在这批素材里）。这里再过一遍质量闸（有具体动作或结果、不是第三人称
        叙述、importance ≥ 0.35），同一 source 只说一次，同一 topic 冷却 7 天。
        谈资登记失败不影响这次整理已经提交的记忆。
        """

        written = 0
        for item in items or ():
            if not isinstance(item, Mapping):
                continue
            summary = " ".join(str(item.get("summary") or "").split())
            ids = [
                str(one) for one in (item.get("source_event_ids") or ())
                if str(one or "").strip()
            ]
            quote = " ".join(str(item.get("quote") or "").split())
            if not summary or not ids:
                continue
            topic = await self.record_chat_share(
                state,
                summary,
                source_event_ids=ids,
                facts=(quote,) if quote else (),
                session_id=str(job.session_id or state.session_id),
                importance=0.5,
                details={"nightly": True, "job": job.id},
            )
            if topic is not None:
                written += 1
        return written

    def _consolidate_pending(self, state: WorldState) -> list[str]:
        """还挂着的事（未完成的线索 / 约定）：整理时要优先"重放"它们。"""

        rows: list[str] = []
        thread = self._active_thread(state)
        if thread is not None:
            rows.append(f"还没完的事：{thread.get('title') or '一件事'}")
        for item in list(getattr(state, "event_digest", None) or [])[-3:]:
            rows.append(f"最近的事：{item}")
        return rows

    def _group_lively_allowed(self, session_id: str, now: float) -> bool:
        last = float(self._group_lively_at.get(str(session_id), 0.0) or 0.0)
        if now - last < self.GROUP_LIVELY_COOLDOWN_SECONDS:
            return False
        self._group_lively_at[str(session_id)] = float(now)
        return True

    def _update_miss(self, state: WorldState) -> None:
        """「想念」每分钟长一点：只算"她没跟这个人说话"的人。

        群里再热闹也不算陪她（见 ``EVENT_EFFECTS["group_lively"]``），所以
        群里刷一天也可能攒出"有点想主人了"——这正是主动去找他的动机。

        两件事分开看：

        - **见过**（`last_seen_at`）：他在群里露过面就算，只用来判断"他在不在"；
        - **聊过**（`last_talked_at`）：他直接跟她说过话才算陪过她——想念只认这个。

        每次清零之后会随机等一段时间（``miss_cooldown_min/max_minutes``）再开始涨，
        所以"想他"不是固定节拍：有时一下午就想，有时一整天都没想起来。

        另外**越孤独涨得越快**（``miss_loneliness_weight``）：没人陪她的时候，
        她更容易想起某个具体的人；刚聊得热乎时就不太会惦记。
        """

        config = self.world.profile
        if not bool(getattr(config, "enabled", True)):
            return
        now = self._now()
        minutes = max(0.1, float(self.tick_seconds) / 60.0)
        rate = max(0.0, float(getattr(config, "miss_growth_per_min", 0.0006) or 0.0))
        if rate <= 0:
            return
        lonely = max(0.0, min(1.0, float(state.loneliness or 0.0)))
        lonely_bonus = 1.0 + max(
            0.0, float(getattr(config, "miss_loneliness_weight", 0.8) or 0.0)
        ) * lonely
        miss = dict(state.miss or {})
        ready = dict(getattr(state, "miss_ready_at", None) or {})
        for user_id in list(state.user_presence.keys()):
            uid = str(user_id or "")
            if not uid:
                continue
            view = self.profiles.view(state.session_id, uid)
            if view is None:
                continue
            # 不喜欢的人不惦记：挂过"讨厌的人 / 敌人"、或者好感是负的，直接清零不算
            if self._miss_ignored(view):
                miss.pop(uid, None)
                ready.pop(uid, None)
                continue
            # 刚聊过 / 刚去找过他：先随机等一段，再开始想
            open_at = float(ready.get(uid) or 0.0)
            if open_at <= 0:
                open_at = self._next_miss_open_at(now)
                ready[uid] = open_at
                miss[uid] = 0.0
                continue
            if now < open_at:
                miss[uid] = 0.0
                continue
            # 越亲近越想：陌生人不会让她惦记
            bond_bonus = 0.4 * max(0, len(view.affinities) - 1)
            closeness = max(0.0, min(1.0, float(view.affinity) / 100.0))
            miss[uid] = min(1.0, float(miss.get(uid) or 0.0) + rate * minutes * (
                0.5 + closeness + bond_bonus
            ) * lonely_bonus)
        state.miss = {key: value for key, value in miss.items() if value > 0}
        state.miss_ready_at = {key: value for key, value in ready.items() if key in state.user_presence}

    def _next_miss_open_at(self, now: float) -> float:
        """下一次"开始想他"是从什么时候起：在配置区间里随机取一个。"""

        config = self.world.profile
        low = max(0.0, float(getattr(config, "miss_cooldown_min_minutes", 45) or 0)) * 60
        high = max(low, float(getattr(config, "miss_cooldown_max_minutes", 240) or 0) * 60)
        if high <= 0:
            return float(now)
        return float(now) + low + (high - low) * float(self.miss_rng.random())

    def _miss_ignored(self, view: Any) -> bool:
        """这个人值不值得惦记：负面关系 / 负好感 / 还没熟到那一档，都不算。"""

        if float(getattr(view, "affinity", 0.0) or 0.0) < 0:
            return True
        for name in list(getattr(view, "affinities", None) or []):
            bond = self.world.profile.bond_by_name(str(name))
            if bond is not None and bool(getattr(bond, "negative", False)):
                return True
        # 想念是熟起来之后的事（默认「熟人」起）：刚认识的人不该出现在
        # 「你有点想他们了」里，也不该让她主动去找
        try:
            floor = int(getattr(self.world.profile, "miss_min_level", 3) or 0)
        except (TypeError, ValueError):
            floor = 3
        if floor > 0 and int(getattr(view, "level_index", 0) or 0) < floor:
            return True
        return False

    @staticmethod
    def _ago_text(minutes: int) -> str:
        """把"多少分钟以前"说成人话：3 小时 / 2 天。"""

        minutes = max(0, int(minutes))
        if minutes >= 1440:
            return f"{minutes // 1440} 天"
        if minutes >= 60:
            hours = minutes // 60
            return f"{hours} 小时"
        return f"{max(1, minutes)} 分钟"

    def _miss_idle_text(self, state: WorldState, user_id: str, profile: dict) -> str:
        """「多久没聊过」（他直接跟她说话）与「多久没见过」（露过面）分开说。

        这两件事分开之后，主人才不会被"群里天天刷屏"糊弄过去：他一直在群里
        说话，但没找过她，她想念里看到的仍然是"上次跟他说话是 X 前"。
        """

        now = self._now()
        talked = self.profiles.last_talked_at(state.session_id, user_id)
        try:
            seen = float((profile or {}).get("last_seen_at") or 0.0)
        except (TypeError, ValueError):
            seen = 0.0
        parts: list[str] = []
        if talked > 0:
            parts.append(f"上次跟他说话是 {self._ago_text((now - talked) / 60)}前")
        elif seen > 0:
            parts.append("你们还没正经聊过")
        if seen > 0 and seen > talked + 60:
            parts.append(f"他 {self._ago_text((now - seen) / 60)}前在群里露过面")
        return "，".join(parts)

    def miss_overview(self, state: WorldState) -> dict[str, Any]:
        """「她想找谁」的只读快照：给编辑器看，不用去翻代码或日志。

        包含三样东西：
        - 每个人的**想念值**（0~1，到阈值她就会主动去找）；
        - 刚聊过、还在冷却里的人（想念值暂时为 0，标出还要多久才会开始想他）——
          不然"她怎么不想我"看不出来；
        - 今天的主动找人额度用掉了几次。
        """

        now = self._now()
        config = self.world.profile
        try:
            threshold = float(getattr(config, "miss_push_threshold", 0.70) or 0.70)
        except (TypeError, ValueError):
            threshold = 0.70
        presence = {
            str(item.get("user_id") or ""): str(item.get("name") or "")
            for item in (state.user_presence or {}).values()
            if isinstance(item, dict)
        }
        ready_map = dict(getattr(state, "miss_ready_at", None) or {})
        people: list[dict[str, Any]] = []
        for uid, value in (state.miss or {}).items():
            uid = str(uid or "")
            if not uid:
                continue
            view = self.profiles.view(state.session_id, uid)
            name = (getattr(view, "name", "") or presence.get(uid) or uid) if view else (
                presence.get(uid) or uid
            )
            try:
                score = float(value or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            if score <= 0:
                continue
            people.append(
                {
                    "user_id": uid,
                    "name": name,
                    "value": round(score, 3),
                    "waiting": False,
                    "ready_in_minutes": 0,
                    "will_reach_out": score >= threshold,
                }
            )
        known = {item["user_id"] for item in people}
        for uid, open_at in ready_map.items():
            uid = str(uid or "")
            if not uid or uid in known:
                continue
            try:
                at = float(open_at or 0.0)
            except (TypeError, ValueError):
                at = 0.0
            if at <= now:
                continue
            minutes = max(1, int(round((at - now) / 60.0)))
            people.append(
                {
                    "user_id": uid,
                    "name": presence.get(uid) or uid,
                    "value": 0.0,
                    "waiting": True,
                    "ready_in_minutes": minutes,
                    "will_reach_out": False,
                }
            )
        people.sort(key=lambda item: (item["value"], -item["ready_in_minutes"]), reverse=True)
        try:
            cap = max(0, int(getattr(config, "miss_push_daily_max", 0) or 0))
        except (TypeError, ValueError):
            cap = 0
        return {
            "enabled": bool(getattr(config, "miss_push_enabled", True)),
            "threshold": round(threshold, 3),
            "push_left": self._miss_push_left(state),
            "push_cap": cap,
            "people": people[:8],
        }

    def _miss_push_left(self, state: WorldState) -> int:
        """今天还能软推几次（整个会话组一份，按世界日期算）。"""

        cap = max(0, int(getattr(self.world.profile, "miss_push_daily_max", 0) or 0))
        if cap <= 0:
            return 0
        today = time.strftime("%Y-%m-%d", time.localtime(self._now()))
        if str(state.miss_push_day or "") != today:
            state.miss_push_day = today
            state.miss_push_count = 0
        return max(0, cap - int(state.miss_push_count or 0))

    def _top_miss_candidate(
        self, state: WorldState, *, eagerness: float = 1.0
    ) -> tuple[str, float] | None:
        """现在最想找、而且今天还允许主动去找的那个人。

        ``eagerness``（1.0 = 平常）：她这会儿有多想主动找人。孤独感高、今天是"黏人"
        的日子、或者很想被碰一碰时，这个数会大一点，门槛就跟着降——
        原来那条"孤独 → 走去大厅喊一声"的规则删掉之后，就靠这里接住。
        """

        threshold = float(
            getattr(self.world.profile, "miss_push_threshold", 0.70) or 0.70
        )
        # 越想找他就越容易够线：门槛按下不设下限，但别低到"随便一点点就冲过去"
        threshold = max(0.25, threshold / max(0.2, min(4.0, float(eagerness or 1.0))))
        best: tuple[str, float] | None = None
        for user_id, value in (state.miss or {}).items():
            try:
                score = float(value)
            except (TypeError, ValueError):
                continue
            if score < threshold:
                continue
            uid = str(user_id or "")
            view = self.profiles.view(state.session_id, uid)
            if view is None or self._miss_ignored(view):
                continue
            if self.profiles.proactive_quota_left(state.session_id, uid) <= 0:
                continue
            if best is None or score > best[1]:
                best = (uid, score)
        return best

    def desire_push_ready(self, state: WorldState) -> bool:
        """现在该不该把这一轮交给大模型，让她自己想想怎么贴。"""

        config = self.world.state_dynamics
        if not bool(getattr(config, "desire_push_enabled", True)):
            return False
        if float(getattr(state, "desire", 0.0) or 0.0) <= 0.0:
            return False
        if not self._desire_push_left(state):
            return False
        gap = max(0, int(getattr(config, "desire_push_min_interval_minutes", 40) or 0))
        last = float(getattr(state, "desire_push_at", 0.0) or 0.0)
        if gap and last and self._now() - last < gap * 60:
            return False
        # 今天的基调也会拨一下：黏人的日子更容易"想要"，想独处的日子基本不会
        try:
            strength = float(getattr(config, "daily_mood_strength", 1.0))
        except (TypeError, ValueError):
            strength = 1.0
        weight = day_mood_branch(
            str(getattr(state, "day_mood", "") or ""), "cuddle", strength=strength
        )
        threshold = float(getattr(config, "desire_push_threshold", 0.75) or 0.75)
        return float(state.desire) * weight >= threshold

    def _desire_push_left(self, state: WorldState) -> int:
        """今天还能推几次（整个会话组一份，按世界日期算）。"""

        cap = max(
            0, int(getattr(self.world.state_dynamics, "desire_push_daily_max", 0) or 0)
        )
        if cap <= 0:
            return 0
        today = time.strftime("%Y-%m-%d", time.localtime(self._now()))
        if str(state.desire_push_day or "") != today:
            state.desire_push_day = today
            state.desire_push_count = 0
        return max(0, cap - int(state.desire_push_count or 0))

    def _cuddle_people(self, state: WorldState, session_id: str) -> list[dict[str, Any]]:
        """能去贴的人，**按亲密度从高到低**排。

        每人带上：现在是什么关系档、这一档明确不许的动作、今天还剩几次主动找他的额度。
        """

        rows: list[dict[str, Any]] = []
        presence = state.user_presence or {}
        for user_id in list(presence.keys()):
            uid = str(user_id or "").strip()
            if not uid:
                continue
            view = self.profiles.view(session_id, uid)
            if view is None or self._miss_ignored(view):
                continue
            level = getattr(view, "level", None)
            rows.append(
                {
                    "user_id": uid,
                    "name": str(getattr(view, "name", "") or uid),
                    "affinity": float(getattr(view, "affinity", 0.0) or 0.0),
                    "level": str(getattr(level, "name", "") or ""),
                    "deny": [str(item) for item in (getattr(level, "deny", None) or [])],
                    "quota_left": int(
                        self.profiles.proactive_quota_left(session_id, uid) or 0
                    ),
                    "places": self._person_places(state, uid),
                }
            )
        rows.sort(key=lambda item: (-item["affinity"], item["user_id"]))
        return rows

    async def _maybe_desire_push(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        session_id: str,
    ) -> bool:
        """「很想被人碰一碰」：把这一轮交给大模型，让她自己安排。

        提示词里给全三件事——**现在什么状态**、**能找谁**（按亲密度排，附关系档与
        那条档位不许的动作）、**能做哪些肢体接触**（附亲密程度），然后让她自己决定
        去哪说（``send_to``）、做什么、对谁做。什么都不想做也可以，写别的计划就行。
        """

        if self.llm is None or not self.desire_push_ready(state):
            return False
        if self.conversation_active(state):
            # 2026-11-02：正聊着时别另起一段"想要被碰一碰"——聊天途中插播最出戏。
            outcome.notes.append("正聊着，这会儿不另起一句想被碰")
            return False
        people = [
            item for item in self._cuddle_people(state, session_id) if item["quota_left"] > 0
        ]
        selfs = self._self_comfort_options(state)
        if not people and not selfs:
            # 既没人可找、也没有"自己解决"这种动作 → 这一轮没什么可摆给她的
            return False
        actions = (
            self._cuddle_action_lines(state, people[0].get("deny") or []) if people else []
        )
        who_lines = []
        for item in people[:4]:
            deny = "、".join(
                self.world.action_map().get(name, None).name or name
                if self.world.action_map().get(name, None)
                else name
                for name in (item["deny"] or [])[:6]
            )
            where = f"；他最近在：{item['places']}" if item["places"] else ""
            who_lines.append(
                f"- {item['name']}（好感 {item['affinity']:.0f}，{item['level'] or '还不熟'}；"
                f"今天还能主动找他 {item['quota_left']} 次{where}）"
                + (f"。**跟他不能做**：{deny}" if deny else "")
            )
        parts = [
            f"你这会儿**很想被人碰一碰**（欲求 {float(state.desire):.2f}）。"
            "不是非得做什么——想凑过去蹭一下、想被摸摸头、想拉他的手、想凑近了说句话、"
            "或者只想让他注意到你，都算。**想要就直接说**——说清你想被怎么碰、"
            "想让他在哪儿、想他怎么做，别只绕着「抱紧我一点」打转；"
            "**做什么、对谁做、在哪儿做都由你定。**"
        ]
        if who_lines:
            parts.append(
                "你能找的人（越靠前越亲近）：\n"
                + "\n".join(who_lines)
                + "\n\n能做的肢体接触（括号里是贴得多近，0~1）：\n"
                + ("\n".join(actions) or "（这个地点这会儿没有能做的接触动作）")
                + "\n\n在哪说也由你定：想私密、想撒娇就发他的私聊；"
                "想让别人看见你们关系好就发群里（计划里写 send_to）。"
            )
        else:
            parts.append(
                "这会儿没有能找的人（不在身边、或者今天的次数已经用完了）——"
                "那就别硬凑上去。"
            )
        if selfs:
            listed = "、".join(f"{action_id}（{label}）" for action_id, label in selfs)
            parts.append(
                "**也可以自己解决**（如果你不想让任何人知道、或者实在没人在）："
                f"{listed}。\n"
                "　自己解决不用找谁、也不会被谁看见，但**只是没那么急了**，不算被满足——"
                "做完会有点空落、反而更想他；被人抱着是完全不一样的。"
            )
        parts.append(
            "**也可以什么都不做**：如果这会儿不方便、或者你其实不太想，"
            "那就写个别的计划（看会儿书、发会儿呆都行），不用勉强。"
        )
        hint = "\n\n".join(parts) + "\n" + self.autonomous_prompt_note(state)
        # 落点先定：她要在哪个会话里被看见，这一轮的生成权限就得按那儿冻结（同 miss_push）
        who = str((people[0] or {}).get("user_id") or "") if people else ""
        target = await self.resolve_proactive_target(
            state,
            outcome,
            path="desire_push",
            person=who,
            fallback=session_id,
            allow_fallback=True,
        )
        if not target:
            outcome.notes.append("想被人碰一碰，但没找到他现在真能收到的会话")
            await self.note_delivery_skipped(
                state,
                outcome,
                path="desire_push",
                person=who,
                fallback=session_id,
            )
            return False
        outcome.session_id = target
        plan = await self._ask_llm_for_plan(
            state, node, outcome, force=True, hint=hint, with_extension=True
        )
        state.desire_push_at = self._now()
        state.desire_push_count = int(state.desire_push_count or 0) + 1
        if plan is None:
            outcome.notes.append("想被人碰一碰，但这一轮没想出要做什么")
            return False
        # 模型要发去别的会话（同一个 scope 内）就听她的
        chosen = self.plan_send_to(state, plan)
        if (
            chosen
            and chosen != target
            and self.delivery_usable(chosen)
            and self.topic_scope(chosen) == self.topic_scope(target)
        ):
            target = chosen
            outcome.session_id = chosen
        frozen = self._freeze_plan_target(state, outcome, plan, fallback=target)
        self.retarget_plan(plan, frozen, target)
        outcome.session_id = target
        await self._apply_plan(state, node, outcome, plan)
        self._count_autonomous(state)
        await self._log_event(
            state,
            "desire_push",
            {
                "desire": round(float(state.desire), 3),
                "people": [item["name"] for item in people[:4]],
                "self_options": [action_id for action_id, _label in selfs],
                "plan": plan.get("steps"),
                "reason": plan.get("reason"),
                "target": str(outcome.session_id or ""),
            },
            outcome=outcome,
            target=str(outcome.session_id or ""),
        )
        return True

    def _self_comfort_options(self, state: WorldState) -> list[tuple[str, str]]:
        """扩展提供的"不用找人也能解决"的动作：动作上打了 ``self_option`` 标记的。

        主插件不认识具体是哪个扩展：**谁注册了带这个标记的动作，就多出那个选项**。
        没装扩展 → 空列表 → 那一轮只摆「找谁」和「什么都不做」。
        """

        picked: list[tuple[str, str]] = []
        for definition in self.world.actions_in(state.node_id):
            if not bool(getattr(definition, "enabled", True)):
                continue
            label = str(getattr(definition, "self_option", "") or "").strip()
            if not label:
                continue
            picked.append((definition.id, label))
        return picked

    def _cuddle_action_lines(
        self, state: WorldState, deny: list[str] | None = None
    ) -> list[str]:
        """这个地点现在能做的"肢体接触"动作，一行一个（附亲密程度）。"""

        blocked = {str(item) for item in (deny or [])}
        rows: list[tuple[float, str]] = []
        for definition in self.world.actions_in(state.node_id):
            if not bool(getattr(definition, "enabled", True)):
                continue
            if str(getattr(definition, "target_type", "none") or "none") != "user":
                continue
            if definition.id in blocked:
                continue
            score = action_intimacy(definition)
            if score <= 0:
                continue
            rows.append((score, definition.id))
        rows.sort(key=lambda item: -item[0])
        lines: list[str] = []
        for score, action_id in rows[:10]:
            definition = self.world.action_map().get(action_id)
            name = (definition.name or action_id) if definition is not None else action_id
            lines.append(f"- {action_id}（{name}，{score:.1f}）")
        return lines

    def desire_panel(self, state: WorldState) -> dict[str, Any]:
        """编辑器「想念」那一栏旁边要显示的欲求信息（含"还要多久才轮到她主动"）。"""

        config = self.world.state_dynamics
        return {
            "value": round(float(getattr(state, "desire", 0.0) or 0.0), 3),
            "threshold": round(
                float(getattr(config, "desire_push_threshold", 0.75) or 0.75), 3
            ),
            "enabled": bool(getattr(config, "desire_push_enabled", True)),
            "push_left": self._desire_push_left(state),
            "push_cap": max(0, int(getattr(config, "desire_push_daily_max", 0) or 0)),
            "last_push_at": float(getattr(state, "desire_push_at", 0.0) or 0.0),
        }

    async def _maybe_miss_push(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        session_id: str,
    ) -> bool:
        """「想他想到不行了」：软推一次，让她自己去把他找出来。

        在哪说由她自己定：想私密、想撒娇就发私聊；想让别人看到关系好就发群里——
        提示词里把她能说话的地方都摆出来（``session_directory``），她照着挑一个写 ``send_to``。
        """

        config = self.world.profile
        if not bool(getattr(config, "enabled", True)):
            return False
        if not bool(getattr(config, "miss_push_enabled", True)):
            return False
        if self.conversation_active(state):
            # 2026-11-02：正聊着的时候别另起一句"我想你"——聊天途中插播同样出戏，
            # 等这轮聊完（窗口过去）再想他。
            outcome.notes.append("正聊着，这会儿不另起一句找他")
            return False
        if self._miss_push_left(state) <= 0:
            return False
        # 有多想主动找他：今天的基调、欲求，以及"孤独感偏高"（原来那条
        # "走去大厅喊一声"的规则删掉之后，孤独就靠这里接住）
        eagerness = self.decider.reach_out_eagerness(state)
        if float(getattr(state, "loneliness", 0.0) or 0.0) > 0.7:
            eagerness *= 1.4
        candidate = self._top_miss_candidate(state, eagerness=eagerness)
        if candidate is None or self.llm is None:
            return False
        uid, score = candidate
        profile = self.profiles.profile(state.session_id, uid)
        payload = dict((profile or {}).get("payload") or {})
        names = [str(item) for item in (payload.get("names") or []) if str(item)]
        name = names[-1] if names else str(payload.get("qq_name") or uid)
        idle = self._miss_idle_text(state, uid, profile or {})
        where = self._person_places(state, uid)
        hint = (
            f"你这会儿特别想 {name}（{idle or '刚想起来'}），想去跟他说句话。\n"
            "**在哪说由你自己决定**：想私密一点、想撒娇、想问他一句只给他听的话，"
            "就发到他的私聊；想让别人都看到你们关系好，就发到你们都在的群里。"
            "想先做点什么（走动、倒杯茶顺手提醒他喝水）再开口也可以，一起排进计划。\n"
            "注意：**换地方说 ≠ 把刚才那句话再说一遍**。"
            "如果你刚在群里说过一句、没人理，那就别把它原样搬到私聊——"
            "要么接着往下说（“刚才那个…”），要么说点别的（你正在做的事、你自己的事）。\n"
            f"他现在能在这些地方跟你说上话：{where or '（还没记录到他最近在哪儿说话）'}。\n"
            + self.autonomous_prompt_note(state)
            + "\n按你自己的节奏安排这一轮要做什么，输出计划 JSON。"
        )
        # 落点必须**在生成之前**定下来：生成权限里的 scope 是照着当时的会话冻结的，
        # 事后再改道会被 `prepare_topic_reply` 判死（线上那回 25 段才全落进 webchat 测试私聊）。
        # 顺序：她自己写的 send_to（模型还没写，这里只有人给的线索）→「这个人现在在哪个会话」。
        target = await self.resolve_proactive_target(
            state,
            outcome,
            path="miss_push",
            person=uid,
            fallback=session_id,
            allow_fallback=True,
        )
        if not target:
            # 指不出一个真能收的地方：这一句不发，别假装说过了
            outcome.notes.append(f"想找 {name}，但没找到他现在真能收到的会话")
            await self.note_delivery_skipped(
                state,
                outcome,
                path="miss_push",
                person=uid,
                fallback=session_id,
            )
            state.miss[uid] = max(0.0, score * 0.5)
            return False
        # 这一轮就在那个会话里生成、也在那儿发出去
        outcome.session_id = target
        plan = await self._ask_llm_for_plan(state, node, outcome, force=True, hint=hint)
        if plan is None:
            outcome.notes.append(f"想找 {name}，但这一轮没想出要说什么")
            # 想不出来就先把这个人的想念压一半，别每轮都来问一次
            state.miss[uid] = max(0.0, score * 0.5)
            return False
        # 模型自己写了别的地方（同一个 scope 内）就听她的
        chosen = self.plan_send_to(state, plan)
        if (
            chosen
            and chosen != target
            and self.delivery_usable(chosen)
            and self.topic_scope(chosen) == self.topic_scope(target)
        ):
            target = chosen
            outcome.session_id = chosen
        frozen = self._freeze_plan_target(state, outcome, plan, fallback=target)
        self.retarget_plan(plan, frozen, target)
        outcome.session_id = target
        await self._apply_plan(state, node, outcome, plan)
        self._count_autonomous(state)
        self.profiles.note_proactive(state.session_id, uid)
        state.miss[uid] = 0.0
        # 刚找过他：下一次"想他"重新随机等一段时间
        state.miss_ready_at[uid] = self._next_miss_open_at(self._now())
        state.miss_push_count = int(state.miss_push_count or 0) + 1
        await self._log_event(
            state,
            "miss_push",
            {
                "user": uid,
                "score": round(score, 3),
                "note": str(plan.get("reason") or "")[:80],
                # 落点也记一份：主动开口最怕"以为说过了，其实落在测试会话"（2026-10-26 那回）
                "target": str(outcome.session_id or ""),
            },
            outcome=outcome,
            target=str(outcome.session_id or ""),
        )
        self._log("debug", f"[virtual_world] 想他想到主动去找：{uid}")
        await self._tick_plan(state, node, outcome, depth=0)
        return True

    def miss_block(self, state: WorldState) -> str:
        """「有点想他」那一段：超过阈值的人才写，附带他能在哪儿说话。"""

        config = self.world.profile
        if not bool(getattr(config, "enabled", True)):
            return ""
        threshold = float(getattr(config, "miss_threshold", 0.6) or 0.6)
        limit = max(1, int(getattr(config, "miss_limit", 3) or 3))
        rows: list[tuple[float, str]] = []
        for user_id, value in (state.miss or {}).items():
            try:
                score = float(value)
            except (TypeError, ValueError):
                continue
            if score < threshold:
                continue
            rows.append((score, str(user_id)))
        rows.sort(reverse=True)
        lines: list[str] = []
        for _score, user_id in rows[:limit]:
            view = self.profiles.view(state.session_id, user_id)
            if view is None or self._miss_ignored(view):
                continue
            profile = self.profiles.profile(state.session_id, user_id)
            payload = dict((profile or {}).get("payload") or {})
            names = [str(item) for item in (payload.get("names") or []) if str(item)]
            name = (
                names[-1]
                if names
                else str(getattr(view, "name", "") or payload.get("qq_name") or user_id)
            )
            idle = self._miss_idle_text(state, user_id, profile)
            where = self._person_places(state, user_id)
            body = f"- {name}"
            if idle:
                body += f"（{idle}）"
            if where:
                body += f"：找他可以说给 {where}"
            else:
                body += "：你有点想他"
            lines.append(body)
        if not lines:
            return ""
        return (
            "# 你有点想他们了\n"
            "（不用马上做什么；真想找人就主动说一句，落点写上面那个）\n" + "\n".join(lines)
        )

    def extra_reminders(
        self, state: WorldState, *, autonomy: bool = False, ctx: Any = None
    ) -> str:
        """给提示词的几段提醒：有点想谁 + 刚想起的事（后者读过一次就不再重复提）。

        ``autonomy``：这一轮是"她自己决定要做什么"（不是回谁的话）。只有这时候才把
        「好奇心上来了，想去问问谁」带进去——回话时带这段等于把话题拐到第三个人身上。

        ``ctx``：正在跟谁说话。心事 / 记着的账 / 她自己的事都是**分人**的，
        不回话的场合（``ctx`` 为空）就按"她自己心里的事"带上名字。
        """

        parts = [self.miss_block(state)]
        parts.append(self._greet_hint(state))
        parts.append(self._outdoor_hint(state))
        parts.append(self._heart_knot_block(state, ctx, autonomy=autonomy))
        parts.append(self._grudge_block(state, ctx, autonomy=autonomy))
        parts.append(self._own_topic_block(state, ctx, autonomy=autonomy))
        if autonomy:
            parts.append(self._ask_about_block(state))
        pending = str(getattr(state, "pending_review", "") or "").strip()
        if pending:
            parts.append(pending)
            state.pending_review = ""
        return "\n\n".join(part for part in parts if part)

    def _outdoor_hint(self, state: WorldState) -> str:
        """一直窝在家里时的一句提醒：想出去走走就直接 walk_to。

        没有这一句她能在客厅连着待好几天——规则那条"出门"容易被别的动机挤掉，
        大模型看着满满一屋子能做的事，也不会主动往外走。
        """

        if not self.world.is_home_zone(state.node_id):
            return ""
        now = self._now()
        last = float(getattr(state, "last_outdoor_at", 0.0) or 0.0)
        hours = (now - last) / 3600.0 if last else 0.0
        if last and hours < OUTDOOR_HINT_HOURS:
            return ""
        said = float(getattr(state, "outdoor_hint_at", 0.0) or 0.0)
        if said and (now - said) < OUTDOOR_HINT_HOURS:
            # 说过一次就别每轮念：隔几个小时再说
            return ""
        span = f"已经 {int(hours)} 小时没出过门了" if last else "这两天一直在家里"
        state.outdoor_hint_at = now
        return (
            f"你{span}——想出去走走就直接 `walk_to` 一个外面的地点"
            "（街口 street_gate / 商场 mall / 小吃街 snacks / 公园公园大门 park_gate / "
            "湖边 park_lake / 海滨步道 boardwalk…），一次写清目标就行；"
            "在外面逛一逛、买点东西、看看新鲜的，比一直在家转圈有意思。"
        )

    def _note_greet_candidate(
        self, state: WorldState, ctx: MessageContext, *, now: float
    ) -> None:
        """有人隔了大半天又冒头 → 记一笔，让提示词里提一句"这人好久没来了"。

        只在群里算：私聊本来就是一对一，谈不上"回来打个招呼"。
        阈值、每人每天一次、全群每天几次都在「自主决策」里配。
        """

        config = self.world.decider
        gap_hours = max(0, int(getattr(config, "greet_gap_hours", 0) or 0))
        if gap_hours <= 0 or ctx.is_private:
            return
        uid = str(ctx.user_id or "")
        if not uid:
            return
        previous = float((state.user_presence.get(uid) or {}).get("last_seen") or 0.0)
        if previous <= 0:
            return  # 第一次见到他，不算"好久没来"
        gap = (float(now) - previous) / 3600.0
        if gap < gap_hours:
            return
        day = self.world_day_key(now)
        if str(state.greet_done.get(uid) or "") == day:
            return
        daily_max = max(0, int(getattr(config, "greet_daily_max", 0) or 0))
        if daily_max <= 0:
            return
        state.greet_pending[uid] = {
            "name": str(ctx.user_name or uid),
            "gap_hours": round(gap, 1),
            "at": float(now),
        }

    def _greet_hint(self, state: WorldState) -> str:
        """「这人好久没来了」那段提示词（读过一次就把这一笔销掉）。"""

        config = self.world.decider
        day = self.world_day_key(self._now())
        if str(state.greet_day or "") != day:
            state.greet_day = day
            state.greet_count = 0
        daily_max = max(0, int(getattr(config, "greet_daily_max", 0) or 0))
        if daily_max <= 0:
            state.greet_pending = {}
            return ""
        if int(state.greet_count or 0) >= daily_max:
            state.greet_pending = {}
            return ""
        picked: list[str] = []
        for uid, info in list((state.greet_pending or {}).items()):
            if len(picked) >= max(1, daily_max - int(state.greet_count or 0)):
                break
            name = str((info or {}).get("name") or uid)
            gap = float((info or {}).get("gap_hours") or 0.0)
            when = f"{gap / 24:.0f} 天" if gap >= 24 else f"{gap:.0f} 小时"
            picked.append(f"- {name}（QQ {uid}）上次露面是 {when} 前，刚回来了")
            state.greet_done[uid] = day
            state.greet_count = int(state.greet_count or 0) + 1
            state.greet_pending.pop(uid, None)
        if not picked:
            return ""
        return (
            "# 有人好久没来了\n"
            "这人好久没来了，刚在群里冒头。**可以戳一戳 ta 并打个招呼**——"
            "一句话就够，别追问人家去哪了，也别拉着一块儿聊。\n" + "\n".join(picked)
        )

    def _ask_about_hint(self, state: WorldState, ctx: MessageContext | None) -> str:
        """「你还不知道他的这些事」那段提示词。

        关系熟了之后才会出现；一次只提一件、同一件有冷却、每天有上限——
        不这么做就是查户口，不是关心。
        """

        config = self.world.profile
        if not bool(getattr(config, "ask_about_enabled", True)):
            return ""
        if ctx is None or not str(getattr(ctx, "user_id", "") or ""):
            return ""
        wanted = [str(item) for item in (getattr(config, "ask_about_fields", None) or []) if str(item)]
        if not wanted:
            return ""
        uid = str(ctx.user_id or "")
        view = self.profiles.view(state.session_id, uid)
        if view is None:
            return ""
        floor = max(0, int(getattr(config, "ask_about_min_level", 0) or 0))
        if int(getattr(view, "level_index", 0) or 0) < floor:
            return ""
        known = " ".join(str(item.get("text") or "") for item in (view.facts or []))
        now = self._now()
        day = self.world_day_key(now)
        if str(state.ask_day or "") != day:
            state.ask_day = day
            state.ask_count = 0
        room = max(0, int(getattr(config, "ask_about_daily_max", 0) or 0)) - int(
            state.ask_count or 0
        )
        if room <= 0:
            return ""
        cooldown = max(0.0, float(getattr(config, "ask_about_cooldown_days", 7) or 7)) * 86400.0
        log = dict((state.ask_log or {}).get(uid) or {})
        # 对同一个人：一天最多提一件（不然一晚上把生日年龄性别挨个问一遍，像查户口）
        person_gap = max(
            0.0, float(getattr(config, "ask_about_person_gap_hours", 24) or 24)
        ) * 3600.0
        if person_gap > 0 and now - float(log.get("_last") or 0.0) < person_gap:
            return ""
        missing = [item for item in wanted if item not in known]
        missing = [
            item for item in missing if now - float(log.get(item) or 0.0) >= cooldown
        ]
        if not missing:
            return ""
        picked = missing[0]
        log[picked] = now
        log["_last"] = now
        state.ask_log[uid] = log
        state.ask_count = int(state.ask_count or 0) + 1
        others = "、".join(missing[1:3])
        return (
            "# 你还不知道他的事\n"
            f"你到现在还不知道他的{picked}。**合适的时候自然问一句就行**（你自己找时机，"
            "别在人家正说着别的的时候硬插）。"
            + (f"另外也不知道他的{others}，以后有机会再说。" if others else "")
        )

    def _ask_about_block(self, state: WorldState) -> str:
        """「好奇心上来了，想去问问谁」那一段：只给自主决策用。

        好奇高的时候除了上网查，还可以去问人——这条补的是"搜索不是唯一出路"。
        问谁、问什么跟回话路径共用一套配额（每天几次、对同一个人隔多久、
        同一件事多久内不再问），所以好奇心不会变成查户口。

        回话路径不掺这段：别人正说着话，她突然打听第三个人的生日，那是跳戏。
        """

        config = self.world.profile
        if not bool(getattr(config, "ask_about_enabled", True)):
            return ""
        if float(state.curiosity) < ASK_ABOUT_CURIOSITY:
            return ""
        wanted = [
            str(item)
            for item in (getattr(config, "ask_about_fields", None) or [])
            if str(item)
        ]
        if not wanted:
            return ""
        now = self._now()
        day = self.world_day_key(now)
        if str(state.ask_day or "") != day:
            state.ask_day = day
            state.ask_count = 0
        room = max(0, int(getattr(config, "ask_about_daily_max", 0) or 0)) - int(
            state.ask_count or 0
        )
        if room <= 0:
            return ""
        floor = max(0, int(getattr(config, "ask_about_min_level", 0) or 0))
        cooldown = (
            max(0.0, float(getattr(config, "ask_about_cooldown_days", 7) or 7)) * 86400.0
        )
        person_gap = (
            max(0.0, float(getattr(config, "ask_about_person_gap_hours", 24) or 24))
            * 3600.0
        )
        # 先问"提示词里已经出现的人"：她刚看着这人说过话，顺口问一句最自然，
        # 而且「群里还有谁」那几行里已经有他的缩略版，不至于问到个她全无概念的人。
        order: list[str] = []
        for item in self.other_people(state, state.session_id):
            uid = str(item.get("user_id") or "")
            if uid and uid not in order:
                order.append(uid)
        for row in self.profiles.list_people(state.session_id, limit=12):
            uid = str(row.get("user_id") or "")
            if uid and uid not in order:
                order.append(uid)
        for uid in order:
            view = self.profiles.view(state.session_id, uid)
            if view is None or bool(getattr(view, "negative", False)):
                continue
            if int(getattr(view, "level_index", 0) or 0) < floor:
                continue
            log = dict((state.ask_log or {}).get(uid) or {})
            if person_gap > 0 and now - float(log.get("_last") or 0.0) < person_gap:
                continue
            known = " ".join(str(item.get("text") or "") for item in (view.facts or []))
            missing = [
                item
                for item in wanted
                if item not in known and now - float(log.get(item) or 0.0) >= cooldown
            ]
            if not missing:
                continue
            picked = missing[0]
            log[picked] = now
            log["_last"] = now
            state.ask_log[uid] = log
            state.ask_count = int(state.ask_count or 0) + 1
            name = str(getattr(view, "name", "") or uid)
            bonds = "、".join(
                str(item) for item in (getattr(view, "affinities", None) or []) if str(item)
            )
            digest = str(getattr(view, "digest", "") or "").strip()
            who = f"- 他是谁：{name}" + (f"（{bonds}）" if bonds else "")
            if digest:
                who += f"，你记得他：{digest}"
            where = self._person_places(state, uid)
            tail = (
                f"- 想问就问一句，落点写这儿：{where}"
                if where
                else "- 想问就问一句"
            )
            others = "、".join(missing[1:3])
            return (
                "# 好奇心上来了\n"
                f"你到现在还不知道{name}的{picked}，这事最近老在你脑子里转。\n"
                f"{who}\n{tail}\n"
                "**随口一问就行，别像查户口**。"
                + (
                    f"（他的{others}你也不知道，以后有机会再说。）"
                    if others
                    else ""
                )
            )
        return ""

    def _heart_knot_block(
        self, state: WorldState, ctx: Any = None, *, autonomy: bool = False
    ) -> str:
        """「心里搁着的事」那一段：挂着、不推进，影响她说话的样子。

        心事是**分了人的**（写进来时记了 ``about``）：跟谁说话就只想谁的那件，
        不然她会把 A 的事拿到 B 面前说，还容易认错人。
        自主决策那一路把名字带上（她可能要为此去找人）。
        """

        who = str(getattr(ctx, "user_id", "") or "")
        lines: list[str] = []
        for item in list(state.heart_knots or [])[:3]:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            about = str(item.get("about") or "")
            # 跟谁说话就只想谁的事；没有归属的（早期数据 / 整理时发现的）两边都带
            if who and about and about != who:
                continue
            since = float(item.get("since") or 0.0)
            days = (self._now() - since) / 86400.0 if since > 0 else 0.0
            age = f"（搁了 {days:.0f} 天了）" if days >= 1 else ""
            label = ""
            if autonomy and about and about != who:
                name = self._user_label(state, about)
                label = f"（关于 {name}）" if name else ""
            lines.append(f"- {label}{text}{age}")
        if not lines:
            return ""
        return (
            "# 你心里搁着的事\n"
            "这些不是任务、也不用去解决，只是你心里还惦记着——说话时会带出来一点："
            "要么语气淡一些，要么在合适的时机主动提一句。**别反复念叨、也别硬把话题拽过去**。\n"
            "**但他要是直接问你「怎么了 / 谁惹你了 / 还在生气吗」，就照你的口气说出来**："
            "不用一次说全，可以嘴硬、可以说一半、可以让他猜——但嘴硬一次就够，"
            "别把每句话都变成较劲；也不能装没事，"
            "也不能只用冷淡回答他。被问到了还什么都不说，那不是你的性格。\n"
            + "\n".join(lines)
        )

    def _user_label(self, state: WorldState, user_id: str) -> str:
        """这个 QQ 号在她眼里叫什么（拿不到名字就回落到号码）。"""

        uid = str(user_id or "")
        if not uid:
            return ""
        if self.profiles.enabled():
            profile = self.profiles.profile(state.session_id, uid)
            if profile is not None:
                payload = dict(profile.get("payload") or {})
                names = [str(item) for item in (payload.get("names") or []) if str(item)]
                if names:
                    return names[-1]
                if str(payload.get("qq_name") or ""):
                    return str(payload["qq_name"])
        return uid

    def grudge_for(self, state: WorldState, user_id: str) -> dict[str, Any] | None:
        """这个人身上有没有她还记着的账。"""

        uid = str(user_id or "")
        if not uid:
            return None
        for item in list(state.grudges or []):
            if isinstance(item, dict) and str(item.get("user_id") or "") == uid:
                return item
        return None

    def note_grudge(
        self,
        state: WorldState,
        reason: str,
        *,
        user_id: str = "",
        user_name: str = "",
        session_id: str = "",
        force: bool = False,
    ) -> bool:
        """记一笔账：他做了什么让她现在还气着。

        门槛（配额）是刻意卡紧的：同一个人最多一笔、一天最多记一笔新的、
        同时最多 ``grudge_max`` 笔——不然她会变成一个天天记仇的人。
        ``force``：编辑器里手动加的（不走"每天最多一笔"那道闸）。
        """

        config = self.world.profile
        if not bool(getattr(config, "grudge_enabled", True)):
            return False
        body = " ".join(str(reason or "").split())[:60]
        uid = str(user_id or "")
        if not body or not uid:
            return False
        now = self._now()
        day = self.world_day_key(now)
        if str(state.grudge_day or "") != day:
            state.grudge_day = day
            state.grudge_count = 0
        daily = max(0, int(getattr(config, "grudge_daily_max", 1) or 0))
        if not force and int(state.grudge_count or 0) >= daily:
            self._log("debug", "今天记的账够多了，这一笔不记")
            return False
        items = [dict(item) for item in (state.grudges or []) if isinstance(item, dict)]
        # 同一个人只留一笔：这件事比那件事更气人，就换掉，但不叠加
        existing = next((item for item in items if str(item.get("user_id") or "") == uid), None)
        if existing is not None and body in str(existing.get("reason") or ""):
            return False
        keep_days = max(1, int(getattr(config, "grudge_days", 7) or 7))
        record = {
            "user_id": uid,
            "who_name": str(user_name or "") or self._user_label(state, uid),
            "reason": body,
            "at": now,
            "until": now + keep_days * 86400.0,
            "session": str(session_id or "") or state.session_id,
        }
        items = [item for item in items if str(item.get("user_id") or "") != uid]
        items.append(record)
        limit = max(1, int(getattr(config, "grudge_max", 2) or 2))
        state.grudges = items[-limit:]
        state.grudge_count = int(state.grudge_count or 0) + 1
        # 当场气一下：只给一次脉冲，之后靠"冷一档 + 提示词"，不再反复扣
        self.dynamics.apply_event(state, "grudge", now=float(now))
        self._log("debug", f"记了一笔账：{body}")
        return True

    def resolve_grudge(self, state: WorldState, *, user_id: str = "") -> bool:
        """这笔账算了：他道歉 / 补上 / 解释清楚了。返回有没有真的划掉一笔。"""

        uid = str(user_id or "")
        record = self.grudge_for(state, uid)
        if record is None:
            return False
        state.grudges = [
            item
            for item in (state.grudges or [])
            if not (isinstance(item, dict) and str(item.get("user_id") or "") == uid)
        ]
        reason = str(record.get("reason") or "").strip()
        name = str(record.get("who_name") or "") or self._user_label(state, uid)
        self.memory.remember(
            session_id=state.session_id,
            persona_id="",
            node_id=state.node_id,
            content=f"（跟他算清了一笔账）{name}：{reason}"[:120],
            memory_type=INNER,
            emotion=state.mood,
            weight=0.35,
            affect=state.affect,
            valence=state.valence,
        )
        self._log("debug", f"这笔账算了：{reason}")
        return True

    def _decay_grudges(self, state: WorldState, *, now: float) -> None:
        """到期的账自己淡掉（写进记忆），不留着一个半年前的仇。"""

        config = self.world.profile
        if not bool(getattr(config, "grudge_enabled", True)):
            state.grudges = []
            return
        keep: list[dict[str, Any]] = []
        for item in list(state.grudges or []):
            if not isinstance(item, dict):
                continue
            until = float(item.get("until") or 0.0)
            if until > 0 and float(now) >= until:
                reason = str(item.get("reason") or "").strip()
                name = str(item.get("who_name") or "")
                if reason:
                    self.memory.remember(
                        session_id=state.session_id,
                        persona_id="",
                        node_id=state.node_id,
                        content=f"（气过一阵就算了）{name}：{reason}"[:120],
                        memory_type=INNER,
                        emotion=state.mood,
                        weight=0.3,
                        affect=state.affect,
                        valence=state.valence,
                    )
                continue
            keep.append(item)
        state.grudges = keep

    def _grudge_block(
        self, state: WorldState, ctx: Any = None, *, autonomy: bool = False
    ) -> str:
        """「他还欠着我一笔」那一段。

        只对当事人说：跟别人说话时一个字都不提（这是"她记着这个人的账"，
        不是"她今天心情不好"）。
        """

        config = self.world.profile
        if not bool(getattr(config, "grudge_enabled", True)):
            return ""
        who = str(getattr(ctx, "user_id", "") or "")
        lines: list[str] = []
        for item in list(state.grudges or [])[:2]:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("user_id") or "")
            if who and uid and uid != who:
                continue
            reason = str(item.get("reason") or "").strip()
            if not reason:
                continue
            days = max(0.0, (self._now() - float(item.get("at") or 0.0)) / 86400.0)
            age = f"（{days:.0f} 天前的事）" if days >= 1 else ""
            label = ""
            if autonomy and uid and uid != who:
                name = str(item.get("who_name") or "") or self._user_label(state, uid)
                label = f"{name}：" if name else ""
            lines.append(f"- {label}{reason}{age}")
        if not lines:
            return ""
        return (
            "# 你还记着他一笔账\n"
            "他有一件事到现在还没给你个说法。**你现在对他还气着**：说话可以短一点、"
            "淡一点、可以带刺——但带刺只对他一个人、一次就够，在群里不挤对、不阴阳。"
            "**别翻旧账、别每轮都提**，也别拿这件事去跟别人说。\n"
            "**不过他要是问起你为什么生气（或者主动道歉），就把这笔账说出来**："
            "可以只给个理由、可以继续嘴硬，但不能一问三不知。闷着不说、只摆脸色不算本事。\n"
            "他要是道歉了、补上了，你心里那口气就松了——可以顺台阶下，也可以再嘴硬两句。\n"
            + "\n".join(lines)
        )

    def note_own_topic(
        self,
        state: WorldState,
        text: str,
        *,
        user_id: str = "",
        user_name: str = "",
        session_id: str = "",
        expire_days: int = 0,
    ) -> bool:
        """记一件**她自己**的事：答应过别人的、自己想做的，还没做。

        ``expire_days`` > 0 时给这一条单独的保质期（0 = 用配置里的
        ``own_topic_days``）；T16 的"丢了东西 / 错过机会"按 3 天记。
        """

        config = self.world.state_dynamics
        if not bool(getattr(config, "own_topic_enabled", True)):
            return False
        body = " ".join(str(text or "").split())[:60]
        if not body:
            return False
        now = self._now()
        uid = str(user_id or "")
        days = max(0, int(expire_days or 0))
        items = [
            dict(item) for item in (state.own_topics or []) if isinstance(item, dict)
        ]
        for item in items:
            existing = str(item.get("text") or "")
            if existing == body or (existing and (existing in body or body in existing)):
                item["text"] = body
                item["at"] = now
                if days:
                    item["days"] = days
                state.own_topics = items
                return True
        row: dict[str, Any] = {
            "text": body,
            "who": uid,
            "who_name": str(user_name or ""),
            "session": str(session_id or "") or state.session_id,
            "at": now,
        }
        if days:
            row["days"] = days
        items.append(row)
        limit = max(1, int(getattr(config, "own_topic_max", 2) or 2))
        state.own_topics = items[-limit:]
        self._log("debug", f"记下一件自己的事：{body}")
        return True

    def mark_own_topic_done(self, state: WorldState, *, user_id: str = "") -> int:
        """她自己那件事做完了：划掉。返回划掉了几件。"""

        uid = str(user_id or "")
        kept: list[dict[str, Any]] = []
        removed = 0
        for item in list(state.own_topics or []):
            if not isinstance(item, dict):
                continue
            mine = str(item.get("who") or "")
            # 只划掉跟当前这个人相关的；没写对谁的就当是她自己的打算
            if not mine or not uid or mine == uid:
                removed += 1
                continue
            kept.append(item)
        state.own_topics = kept
        if removed:
            self._log("debug", f"划掉了 {removed} 件她自己的事")
            # T12 Step 2：这就是"被后续动作兑现"——她真的去把自己那件事做完了。
            # 只标状态（同步、fail-soft），日志留给下一拍 _sweep_intention 统一记。
            self._mark_own_topic_intention(state, now=self._now())
        return removed

    def _decay_own_topics(self, state: WorldState, *, now: float) -> None:
        """放太久的自己那点事：要么早做完了、要么她其实不在意，丢掉。"""

        keep_days = max(1, int(getattr(self.world.state_dynamics, "own_topic_days", 3) or 3))
        kept: list[dict[str, Any]] = []
        for item in list(state.own_topics or []):
            if not isinstance(item, dict):
                continue
            # T16：按条算保质期——丢东西 / 错过机会这类记 3 天，其余走配置。
            try:
                days = max(1, int(item.get("days") or keep_days))
            except (TypeError, ValueError):
                days = keep_days
            if float(now) - float(item.get("at") or now) < days * 86400.0:
                kept.append(item)
        state.own_topics = kept

    def _own_topic_block(
        self, state: WorldState, ctx: Any = None, *, autonomy: bool = False
    ) -> str:
        """「你自己还记着的事」那一段：她答应过、想做但还没做的。"""

        config = self.world.state_dynamics
        if not bool(getattr(config, "own_topic_enabled", True)):
            return ""
        who = str(getattr(ctx, "user_id", "") or "")
        lines: list[str] = []
        for item in list(state.own_topics or [])[:2]:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            owner = str(item.get("who") or "")
            if who and owner and owner != who:
                continue
            when = self._said_when_text(float(item.get("at") or 0.0))
            label = "（你自己记着的）"
            if autonomy and owner and owner != who:
                name = str(item.get("who_name") or "") or self._user_label(state, owner)
                label = f"（对 {name} 说的）" if name else "（对别人说的）"
            lines.append(f"- {label}{text}{when}")
        if not lines:
            return ""
        return (
            "# 你自己还记着的事\n"
            "这些是**你自己**答应过、或者想做的，还没做完。想起来了就顺手做掉——"
            "比如答应给他看照片就把照片发出去；也可以顺口提一句（「上次说要给你看的」）。\n"
            "**别当成任务清单逐条念**，也不用解释这是哪来的。\n" + "\n".join(lines)
        )

    def _said_when_text(self, stamp: float) -> str:
        """「（今天记的）/（3 天前记的）」这种尾巴。"""

        if stamp <= 0:
            return ""
        days = (self._now() - stamp) / 86400.0
        if days >= 1:
            return f"（{days:.0f} 天前记的）"
        return ""

    def _decay_heart_knots(self, state: WorldState, *, now: float) -> None:
        """心事随时间淡掉、到期放下（写进记忆）。"""

        config = self.world.state_dynamics
        if not bool(getattr(config, "heart_knot_enabled", True)):
            state.heart_knots = []
            return
        keep: list[dict[str, Any]] = []
        per_hour = max(0.0, float(getattr(config, "heart_knot_decay_per_hour", 0.0) or 0.0))
        for item in list(state.heart_knots or []):
            if not isinstance(item, dict):
                continue
            last = float(item.get("at") or item.get("since") or now)
            hours = max(0.0, (float(now) - last) / 3600.0)
            strength = float(item.get("strength") or 0.0) - per_hour * hours
            until = float(item.get("until") or 0.0)
            expired = until > 0 and float(now) >= until
            if strength <= 0.02 or expired:
                text = str(item.get("text") or "").strip()
                if text:
                    self.memory.remember(
                        session_id=state.session_id,
                        persona_id="",
                        node_id=state.node_id,
                        content=f"（心里搁过的事）{text}"[:120],
                        memory_type=INNER,
                        emotion=state.mood,
                        weight=0.3,
                        affect=state.affect,
                        valence=state.valence,
                    )
                continue
            keep.append({**item, "strength": round(strength, 4), "at": float(now)})
        state.heart_knots = keep

    def note_heart_knot(self, state: WorldState, text: str, about: str = "") -> None:
        """记下一件心事（她自己在回复里写的，或者整理时发现的）。"""

        config = self.world.state_dynamics
        if not bool(getattr(config, "heart_knot_enabled", True)):
            return
        body = " ".join(str(text or "").split())[:60]
        if not body:
            return
        now = self._now()
        max_days = max(0.0, float(getattr(config, "heart_knot_max_days", 5.0) or 5.0))
        items = [
            item
            for item in list(state.heart_knots or [])
            if str(item.get("text") or "").strip() != body
        ]
        items.append(
            {
                "text": body,
                "about": " ".join(str(about or "").split())[:20],
                "strength": 0.7,
                "since": now,
                "at": now,
                "until": now + max_days * 86400.0 if max_days > 0 else 0.0,
            }
        )
        limit = max(1, int(getattr(config, "heart_knot_max", 2) or 2))
        # 超了先扔最旧的（新的那件说明她现在更在意）
        state.heart_knots = items[-limit:]

    def allow_webchat_target(self) -> bool:
        """主动发言能不能落回 WebUI 测试会话（``webchat:*``）。默认不能。"""

        return bool(getattr(self.world.profile, "allow_webchat_target", False))

    @staticmethod
    def is_webchat_umo(session_id: Any) -> bool:
        """这个 umo 是不是 WebUI 测试会话（``webchat:...``）。"""

        platform = str(session_id or "").split(":", 1)[0].strip().lower()
        return platform in WEBCHAT_PLATFORMS

    def delivery_usable(self, session_id: Any) -> bool:
        """这个落点现在真的收得到她的主动发言吗。"""

        sid = str(session_id or "").strip()
        if not sid:
            return False
        if self.is_webchat_umo(sid) and not self.allow_webchat_target():
            return False
        if self.is_enabled(sid):
            return True
        if self.session_config(sid) is not None:
            # 登记过但没勾上：勾掉就是不想让她往那儿说
            return False
        # 没登记的 ad-hoc 私聊（``<平台>:FriendMessage:<uid>``）：沿用「能不能主动私聊
        # 没配过的地方」那个开关，并提前判掉"根本没加好友也群里对不上"的人
        if self.umo_kind(sid) != "私聊" or not self.dm_enabled():
            return False
        try:
            return not self.unreachable_reason(sid)
        except Exception:
            return False

    def person_place_ids(self, state: WorldState, user_id: str) -> list[str]:
        """这个人最近在哪个**会话**跟她说过话（按最近说话时间倒序的会话 id）。

        ``_person_places()`` 给提示词的是标签（「私聊 2692047521」），发消息要的是
        umo：线上那回她只拿到标签、发送端拿不到 id，于是退回了组主页。这里补上 id。
        """

        uid = str(user_id or "").strip()
        if not uid:
            return []
        activity = dict(getattr(state, "session_activity", None) or {})
        rows: list[tuple[float, str]] = []
        for session_id, info in activity.items():
            if str((info or {}).get("user_id") or "") != uid:
                continue
            try:
                at = float((info or {}).get("at") or 0.0)
            except (TypeError, ValueError):
                at = 0.0
            rows.append((at, str(session_id)))
        rows.sort(key=lambda item: -item[0])
        return [session_id for _at, session_id in rows if session_id]

    def _person_places(self, state: WorldState, user_id: str) -> str:
        """这个人最近在哪个会话跟她说过话（"找他发到哪儿"）。"""

        hits = [
            self.session_label(session_id, state)
            for session_id in self.person_place_ids(state, user_id)
        ]
        return "、".join(hits[:2])

    def dm_platform_for(self, state: WorldState | None, *, prefer: Any = ()) -> str:
        """拼 ``<平台>:FriendMessage:<uid>`` 用哪个平台前缀：优先她最近说话的地方，且不要 webchat。"""

        pool: list[str] = [str(item or "") for item in (prefer or ())]
        if state is not None:
            pool.append(str(getattr(state, "session_id", "") or ""))
            pool.extend(self.group_sessions(state.session_id))
            pool.extend(self.enabled_session_ids() or ())
        for candidate in pool:
            if not candidate or self.is_webchat_umo(candidate):
                continue
            platform = str(candidate).split(":", 1)[0].strip()
            if platform:
                return platform
        return ""

    def person_dm_umo(self, state: WorldState, user_id: str, *, platform: str = "") -> str:
        """这个人的私聊 umo：先找已经配好的，再按平台前缀拼一个（绝不拼成 ``webchat:``）。"""

        uid = str(user_id or "").strip()
        if not uid:
            return ""
        for session_id in list(self.enabled_session_ids() or ()):
            if str(session_id).split(":")[-1] == uid and self.umo_kind(session_id) == "私聊":
                return str(session_id)
        shape = " ".join(
            str(getattr(self.world.profile, "dm_session_template", "") or "").split()
        )
        if "{user" in shape:
            return shape.replace("{user_id}", uid).replace("{user}", uid)
        prefix = str(platform or "").strip() or self.dm_platform_for(state)
        if not prefix:
            return ""
        return f"{prefix}:FriendMessage:{uid}"

    def last_speaker_id(self, state: WorldState) -> str:
        """最后跟她说话的那个人（没有就是空串）。

        「她主动追问」没有人可指，但那一句总是接着某个人说的——认这个人，才知道
        该去哪个会话里接着说（组主页是 WebUI 测试私聊时尤其重要）。
        """

        best = ""
        best_at = -1.0
        for user_id, record in (getattr(state, "user_presence", None) or {}).items():
            if not isinstance(record, dict):
                continue
            try:
                at = float(record.get("at") or 0.0)
            except (TypeError, ValueError):
                at = 0.0
            if at >= best_at:
                best, best_at = str(user_id or "").strip(), at
        if best:
            return best
        for item in reversed(list(getattr(state, "recent_chat", None) or ())):
            if not isinstance(item, dict) or item.get("is_self") or item.get("internal"):
                continue
            uid = str(item.get("user_id") or "").strip()
            if uid and uid != "__self__":
                return uid
        return ""

    def proactive_candidates(self, state: WorldState, person: str) -> list[tuple[str, str]]:
        """这个人现在在哪儿——全部候选 ``(来路, 会话 id)``，按可信度排好去重。

        ① :meth:`person_place_ids`（他最近在哪个会话跟她说过话）
        ② 他登记过的私聊 umo（画像 / ``sessions.json`` / 按平台前缀拼的）
        ③ 他最近一次说话的那个会话（``state.recent_chat`` 的 ``origin``）

        ``person`` 为空时只认 ③（"最近有人说话的地方"）：自主开口没有人可指，
        但也不该因此落回组主页。
        """

        uid = str(person or "").strip()
        hits: list[tuple[str, str]] = []

        def add(source: str, session_id: Any) -> None:
            sid = str(session_id or "").strip()
            if sid and all(sid != item[1] for item in hits):
                hits.append((source, sid))

        for session_id in self.person_place_ids(state, uid) if uid else []:
            add("person_places", session_id)
        if uid:
            record = dict((getattr(state, "user_presence", None) or {}).get(uid) or {})
            add("presence", record.get("session"))
            platform = ""
            for _source, session_id in hits:
                if not self.is_webchat_umo(session_id):
                    platform = str(session_id).split(":", 1)[0]
                    break
            add("dm_session", self.person_dm_umo(state, uid, platform=platform))
        for item in reversed(list(getattr(state, "recent_chat", None) or ())):
            if not isinstance(item, dict):
                continue
            if item.get("is_self") or item.get("internal"):
                continue
            if uid and str(item.get("user_id") or "") != uid:
                continue
            add("recent_place", self._chat_origin(item, state))
            if not uid:
                break
        return hits

    def plan_send_to(
        self, state: WorldState, plan: dict[str, Any] | None, *, here: str = ""
    ) -> str:
        """她在计划里写的 ``send_to`` 解析出来的会话（写不出来就是空串）。

        ``here``：这一轮实际说话的会话。给人落点时要靠它的群号走群临时会话
        （详见 :meth:`_adopt_private_target`）。
        """

        raw = str((plan or {}).get("send_to") or "").strip()
        if not raw:
            return ""
        return str(self.resolve_send_to(state, raw, fallback="", here=here) or "")

    def retarget_plan(
        self, plan: dict[str, Any] | None, old: str, new: str
    ) -> None:
        """改道之后把计划里冻结的落点一起改掉（``send_to`` 与每一步的 ``session``）。

        ``_freeze_plan_target`` 会把落点写死进 ``plan["send_to"]`` 和 ``step["session"]``，
        执行时 ``_tick_plan`` 认的是 ``step["session"]``——不改它，消息照样发到旧地方。
        """

        if not plan or not old or not new or old == new:
            return
        if str(plan.get("send_to") or "") == old:
            plan["send_to"] = new
        for step in plan.get("steps") or []:
            if not isinstance(step, dict):
                continue
            if str(step.get("session") or "") == old:
                step["session"] = new
                # 记下原来的落点：`_tick_plan` 的生成权限校验认「这一句是在哪儿生成的」，
                # 改道之后 step 的 session 换了地方，得留个凭据才不会被判成
                # "计划生成身份不属于原始处理批次"（2026-10-26 线上那回就是这样）。
                step["retargeted_from"] = old
            if str(step.get("send_to") or "") == old:
                step["send_to"] = new

    async def _note_delivery_target(
        self,
        state: WorldState,
        outcome: TickOutcome | None,
        *,
        path: str,
        chosen: str,
        reason: str,
        candidates: list[tuple[str, str]],
        target: str = "",
    ) -> None:
        """落点被改道 / 被排除时写一条 ``delivery_target``（同会话 10 分钟一条，防刷屏）。"""

        key = (str(state.session_id or ""), f"{path}:{reason}")
        now = self._now()
        last = float(self._delivery_at.get(key, 0.0) or 0.0)
        if last and now - last < DELIVERY_TARGET_THROTTLE_SECONDS:
            return
        self._delivery_at[key] = now
        await self._log_event(
            state,
            "delivery_target",
            {
                "path": str(path),
                "chosen": str(chosen or ""),
                "target": str(target or ""),
                "reason": str(reason),
                "candidates": [
                    {"source": source, "session": session_id}
                    for source, session_id in list(candidates or [])[:6]
                ],
            },
            outcome=outcome,
            target=str(target or ""),
        )

    async def resolve_proactive_target(
        self,
        state: WorldState,
        outcome: TickOutcome | None,
        *,
        path: str,
        person: str = "",
        chosen: str = "",
        fallback: str = "",
        allow_fallback: bool = True,
    ) -> str:
        """她这一轮**主动**说出的话该落在哪个会话（用户 m00001，2026-10-26）。

        优先级：

        1. 她自己写的 ``send_to``（``chosen``）——只要那个地方真的收得到就照她说的；
        2. 没有人可指的路径（自主开口 / 追问）：这一轮本来要说话的地方 ``fallback``，
           可用就留着——组主页是群的时候她照旧在群里说，行为不变；
        3. :meth:`proactive_candidates` 的 ①②③，第一个真能收的；
        4. 还是指不出来、但 ``fallback`` 可用（``allow_fallback``）时用它收尾——
           ``delivery_usable`` 已经把 ``webchat:*`` 挡掉了，所以这里只可能是真会话，
           不会把话又丢回测试私聊；
        5. 都没有 → **返回空串**：调用方不发，并写 ``delivery_skipped``。

        **绝不**退回 ``state.session_id``，也**绝不**落 ``webchat:*``（除非配置打开
        ``allow_webchat_target``）——线上那 25 段就是这么丢的。

        返回空串时不再写第二条事件：``delivery_skipped`` 由调用方写（见
        :meth:`note_delivery_skipped`），那样两处口径不会分叉。
        """

        chosen_sid = str(chosen or "").strip()
        fallback_sid = str(fallback or "").strip()
        uid = str(person or "").strip()
        candidates = self.proactive_candidates(state, person)
        if chosen_sid and self.delivery_usable(chosen_sid):
            return chosen_sid
        if allow_fallback and not uid and self.delivery_usable(fallback_sid):
            return fallback_sid
        for source, session_id in candidates:
            if not self.delivery_usable(session_id):
                continue
            await self._note_delivery_target(
                state,
                outcome,
                path=path,
                chosen=chosen_sid,
                reason=source,
                candidates=candidates,
                target=session_id,
            )
            return session_id
        if allow_fallback and self.delivery_usable(fallback_sid):
            return fallback_sid
        return ""

    async def note_delivery_skipped(
        self,
        state: WorldState,
        outcome: TickOutcome | None,
        *,
        path: str,
        person: str = "",
        chosen: str = "",
        fallback: str = "",
        candidates: Any = None,
    ) -> None:
        """指不出一个真能收的地方：这一句**不发**，并在事件里留一条痕。

        不写的话，她在时间线上看起来"想过他、但什么也没说"，分不清是没想还是发不出去。
        """

        rows = (
            list(candidates)
            if candidates is not None
            else self.proactive_candidates(state, person)
        )
        key = (str(state.session_id or ""), f"{path}:skipped")
        now = self._now()
        last = float(self._delivery_at.get(key, 0.0) or 0.0)
        if last and now - last < DELIVERY_TARGET_THROTTLE_SECONDS:
            return
        self._delivery_at[key] = now
        await self._log_event(
            state,
            "delivery_skipped",
            {
                "path": str(path),
                "person": str(person or ""),
                "chosen": str(chosen or ""),
                "fallback": str(fallback or ""),
                "reason": "no_usable_target",
                "candidates": [
                    {"source": source, "session": session_id}
                    for source, session_id in list(rows or [])[:6]
                ],
            },
            outcome=outcome,
            target=str(fallback or ""),
        )

    def _note_presence(self, state: WorldState, ctx: MessageContext) -> None:
        """记下「谁在说话」（调用方负责持锁）。"""

        now = self._now()
        self._note_images(state, self._unattached_images(ctx), origin=ctx.session_id)
        # 「好久没来的人回来了」：要在 touch_user 覆盖 last_seen **之前**算
        self._note_greet_candidate(state, ctx, now=now)
        state.touch_user(
            ctx.user_id,
            name=ctx.user_name,
            anchor="near:bot" if ctx.is_wake else "topic_center",
            max_tracked=self.world.limits.max_active_users_tracked,
        )
        # 画像：每条消息都更新"他是谁"（昵称、最后出现、聊了多少、来过几天），
        # 第一次见到就按默认关系建档（默认陌生人）。
        # 临时会话例外（用户 m00001 需求 7）：关系还没到 familiar 就不写档案——
        # 陌生人的临时私聊不该在她的人才库里留下一个"认识的人"。已存在的不删。
        skip_profile = self._temp_skip_memory(ctx.session_id, ctx.user_id)
        if not skip_profile:
            self.profiles.touch(ctx.session_id, ctx.user_id, ctx.user_name, now=now)
            # 「混脸熟」：他露个面就加一点好感（不用 @ 她，也不用等她回）
            self.profiles.note_contact(ctx.session_id, ctx.user_id, now=now)
        if ctx.is_wake or ctx.is_mentioned or ctx.is_private:
            # 「聊过」单独记一份：他直接跟她说话了，才算"陪过她"——
            # 想念看的是这个时间，不是"他有没有在群里露过面"
            if not skip_profile:
                self.profiles.note_talked(ctx.session_id, ctx.user_id, now=now)
        self._note_session_activity(state, ctx)
        # 旁观这条钩子也会收到每一句话：指令（``/vw …``）在这儿同样得挡住，
        # 不然它会从这条路溜进她的聊天记录——她就会一本正经地回一句"你怎么又敲这指令"。
        if self._passes_safety(ctx.text) and not self.is_plugin_command(ctx.text):
            recorded = state.note_chat(
                user_id=ctx.user_id,
                name=ctx.user_name,
                text=ctx.text,
                now=self._now(),
                keep=self.chat_history_limit(),
                images=ctx.chat_images,
                media_ids=ctx.chat_media_ids,
                origin=ctx.session_id,
                at=ctx.at_targets,
                reply_to=ctx.reply_to,
                addressing=ctx.addressing,
                message_id=ctx.message_id,
                event_id=ctx.event_id,
            )
            self._tag_chat_origin(state, ctx.session_id, recorded)
            # 意图路由放行时交过来的事前判定：按事件身份盖到这一批对应的留档上
            self._stamp_router_view(state, ctx, recorded)
        state.last_user_activity_at = self._now()
        if ctx.is_wake:
            # 有人 @她，就算一次有效互动
            self.engagement.on_user_replied(state)

    @staticmethod
    def _unattached_images(ctx: MessageContext) -> list[str]:
        """这一轮**没附给主模型**的图才回灌 pending（用户 2026-10-23，问题1）。

        原来两处都写 ``_note_images(state, ctx.image_urls, ...)``：把"这一轮刚附过去
        的图"又记回 pending，下一轮 ``main._reply_images`` 取回来当"最近 3 张"再发
        一遍——附图永不退出，原图每轮重发。附图的那几条在 ``_reply_images`` 里已经
        从 pending 取走（``take_pending_images``），这里就不该再塞回去。

        只回灌 ``ctx.chat_images`` 里**不在** ``ctx.image_urls`` 的那些：本轮没附、
        但确实收到的图（例如这一轮更早就攒下的），才是 pending 该留的东西。
        """

        attached = {
            str(item).strip()
            for item in (getattr(ctx, "image_urls", None) or [])
            if str(item).strip()
        }
        fresh = [
            str(item).strip()
            for item in (getattr(ctx, "chat_images", None) or [])
            if str(item).strip() and str(item).strip() not in attached
        ]
        return list(dict.fromkeys(fresh))

    def _note_images(
        self, state: WorldState, urls: list[str] | None, *, origin: str = ""
    ) -> None:
        """记住自上次回复以来收到的图片。

        真正交给主模型看的张数由 ``context.image_max`` 决定（超出上限的旧图会被转成文字），
        但这里要多留几张：不留就没有"超出的那几张"可以转述，只能白白丢掉。

        ``origin`` 是这张图**来自哪个会话**。2026-10-20 补的：群和私聊可能共用同一个她
        （同一个 scope、同一份 state），不记来源就会出现「私聊那轮看到她没发过的群图」。
        """

        if not urls:
            return
        limit = max(1, int(self.world.context.image_max), PENDING_IMAGE_KEEP)
        seen = {str(item.get("url") or "") for item in state.pending_images}
        for url in urls:
            text = str(url or "").strip()
            if not text or text in seen:
                continue
            state.pending_images.append(
                {"url": text, "at": self._now(), "origin": str(origin or "")}
            )
            seen.add(text)
        if len(state.pending_images) > limit:
            state.pending_images = state.pending_images[-limit:]

    async def take_pending_images(self, session_id: str) -> list[str]:
        """取走「自上次回复以来**这个会话**收到的图片」。

        别的会话攒下的图留在原地，等它自己那一轮来取。没有 ``origin`` 的老记录
        （升级前写的）不知道属于谁，直接丢掉——宁可少看一张，也不能让她把群里的图
        当成私聊里收到的。
        """

        if not self.is_enabled(session_id):
            return []
        target = str(session_id or "")
        async with self.session_state(session_id) as state:
            urls: list[str] = []
            keep: list[dict[str, Any]] = []
            stale = 0
            for item in state.pending_images:
                ref = str(item.get("url") or "")
                origin = str(item.get("origin") or "")
                if not ref:
                    continue
                if not origin:
                    stale += 1
                    continue
                if origin == target:
                    urls.append(ref)
                else:
                    keep.append(item)
            if urls or stale or len(keep) != len(state.pending_images):
                state.pending_images = keep
            if stale:
                self._log(
                    "debug",
                    f"丢掉 {stale} 张升级前的待看图（不知道属于哪个会话）session={target}",
                )
            return urls

    @staticmethod
    def _caption_ref(url: str, key: str) -> str:
        """"这张已经转述过"的引用键：按**引用/版本**记，不是全局按 URL 一笔勾销。

        同一个地址在群里发过好几遍、或者换过看图模型/提示词之后，旧描述就不算数了；
        ``key`` 由调用方给（看图配方版本），空着时退化成只按地址。
        """

        address = str(url or "").strip()
        if not address:
            return ""
        stamp = str(key or "").strip()
        return f"{stamp}|{address}" if stamp else address

    def uncaptioned_images(self, urls: list[str], *, key: str = "") -> list[str]:
        """这几张里哪些还没转述过（同一张图、同一套配方不再转述第二遍）。"""

        return [
            str(url)
            for url in urls
            if self._caption_ref(str(url), key)
            and self._caption_ref(str(url), key) not in self._image_captioned
        ]

    async def captioned_image_refs(self, session_id: str, *, key: str = "") -> set[str]:
        """留档里已经挂着描述的那些图片引用（重启后也不会再重转述一遍）。

        ``_image_captioned`` 只在进程里记，重启就忘了；而描述其实已经落在聊天记录
        那一行上（``attach_image_captions`` 写的 ``captions``）。这里把那些引用读出来，
        调用方就能按"内容身份"跳过，免得每次重启都把整窗图再看一遍。
        """

        refs: set[str] = set()
        if not self.is_enabled(session_id):
            return refs
        async with self.session_state(session_id) as state:
            for item in state.recent_chat:
                if key and str(item.get("captions_key") or "") != key:
                    continue
                for ref in (item.get("captions") or {}):
                    text = str(ref or "").strip()
                    if text:
                        refs.add(text)
        return refs

    def mark_images_captioned(self, urls: list[str], *, key: str = "") -> None:
        """记下"这几张、这一套配方已经转述过了"。"""

        now = time.time()
        for url in urls:
            ref = self._caption_ref(str(url), key)
            if ref:
                self._image_captioned[ref] = now
        if len(self._image_captioned) > 400:
            # 只留最近的一批：早期那几张早就掉出聊天窗口了
            keep = sorted(self._image_captioned.items(), key=lambda item: item[1])[-200:]
            self._image_captioned = dict(keep)

    async def invalidate_image_captions(self, session_id: str, *, key: str) -> None:
        """Discard derived history fields from older recipes before a new look."""

        if not self.is_enabled(session_id):
            return
        async with self.session_state(session_id) as state:
            for item in state.recent_chat:
                if item.get("captions_key", "") != key or item.get("captions_version") != 2:
                    item["captions"] = {}
                    item["captions_key"] = key
                    item["captions_version"] = 2

    async def attach_image_captions(
        self, session_id: str, captions: dict[str, str], *, key: str = ""
    ) -> int:
        """把转述结果挂回"当初发了这张图的那条聊天记录"上，返回挂上了几条。

        给"没随这次请求交给主模型的旧图"用：图片本身留在留档里，
        但下一轮（以及更晚的压缩）只能读到文字，所以描述要落在它自己那一行上，
        而不是蹭在最新那条消息的注解里。

        同一个地址可能出现在**多条**记录上（同一张图被发过两次、转发里又带了一遍），
        所以这里只看、不 ``pop`` 调用方的字典：谁引用了它，谁那一行都该拿到描述。
        """

        if not captions or not self.is_enabled(session_id):
            return 0
        attached = 0
        async with self.session_state(session_id) as state:
            for item in state.recent_chat:
                refs = [str(ref) for ref in (item.get("images") or []) if str(ref)]
                hits = [ref for ref in refs if ref in captions]
                if not hits:
                    continue
                stored = image_captions_of(item) if item.get("captions_key", "") == key else {}
                for ref in hits:
                    text = readable_caption(str(captions.get(ref) or ""))
                    if text:
                        # 这条消息里第几张图：跟「图1/图2」的编号对齐
                        index = refs.index(ref) + 1
                        label = f"第{index}张：" if len(refs) > 1 else ""
                        stored[ref] = f"{label}{text}"
                        attached += 1
                # 转述**单独存一份**，不拼进正文：这一轮真把图发给主模型时，
                # 渲染会跳过它（"已经转述过"的那份就不再重复念一遍）。
                item["captions"] = stored
                item["captions_version"] = 2
                item["captions_key"] = key
        return attached
