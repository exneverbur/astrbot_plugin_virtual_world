"""Engine subsystem: sessions."""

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


class SessionSubsystem(EngineComponent):
    """Domain subsystem for sessions."""

    def is_enabled(self, session_id: str) -> bool:
        if not session_id:
            return False
        session = self._sessions_index.get(session_id)
        if session is None or not session.enabled:
            return False
        blocked = set(self.world.content_safety.session_blocklist or [])
        return session_id not in blocked

    def session_block_reason(self, session_id: str) -> str:
        """这个会话为什么没启用（给日志/页面用的一句人话）。"""

        if not session_id:
            return "没有会话 id"
        session = self._sessions_index.get(session_id)
        if session is None:
            return "会话列表里没有这个会话（可能还没添加，或者平台前缀不一样）"
        if not session.enabled:
            return "这个会话在「会话」页里没勾上"
        blocked = set(self.world.content_safety.session_blocklist or [])
        if session_id in blocked:
            return "在内容安全的会话黑名单里"
        return "已启用"

    def enabled_session_ids(self) -> list[str]:
        return [item.session_id for item in self.sessions.sessions if self.is_enabled(item.session_id)]

    def session_config(self, session_id: str) -> SessionDef | None:
        return self._sessions_index.get(session_id)

    async def load_temp_sessions(self, *, force: bool = False) -> dict[str, dict[str, Any]]:
        """把临时会话表读进内存（读一次就够，``force`` 时重读）。

        顺手自愈一列（用户 m00001 追加需求）：早先接管时把 ``origin`` 写成了**这条
        临时会话自己的 umo**（``origin=umo``），那是"自己指自己"，``state_key`` 无从
        映射。读到这种行就当"来源未知"：把它改写成空串并写回一次（只动 origin，
        不碰 state / 轮数 / 摘要）。读一次做一次，不改表结构、不新建表。
        """

        if self._temp_loaded and not force:
            return self.temp_sessions
        rows: list[dict[str, Any]] = []
        try:
            rows = list(await self.db.call("list_temp_sessions", limit=1000) or [])
        except Exception as exc:  # noqa: BLE001 - 读不出来就当没有，不能拖垮 tick
            self._log("warning", f"临时会话没读出来：{exc}")
        table: dict[str, dict[str, Any]] = {}
        healed = 0
        for row in rows:
            try:
                item = dict(row)
            except Exception:  # noqa: BLE001
                continue
            umo = str(item.get("umo") or "")
            if not umo:
                continue
            if str(item.get("origin") or "") == umo:
                # 历史数据：自己指自己 → 来源未知。内存里先当空串，落库再补一次；
                # 写不进去也不影响这一轮（内存已经是对的，下次重启再试）。
                item["origin"] = ""
                try:
                    await self.db.call("set_temp_session_origin", umo=umo, origin="")
                    healed += 1
                except Exception as exc:  # noqa: BLE001
                    self._log("debug", f"临时会话来源自愈失败（{umo}）：{exc}")
            table[umo] = item
        self.temp_sessions = table
        self._temp_loaded = True
        if healed:
            self._log("info", f"临时会话：{healed} 条历史记录的来源指向自己，已按“未知来源”改写")
        return table

    def temp_session(self, session_id: str) -> dict[str, Any] | None:
        """这条会话是不是临时会话（不是就 None）。"""

        return self.temp_sessions.get(str(session_id or "")) or None

    def temp_state_of(self, session_id: str) -> str:
        row = self.temp_session(session_id)
        return str(row.get("state") or "") if row else ""

    def temp_ended(self, session_id: str) -> bool:
        """``ended`` 之后由她吞掉：不回复、不注入、不写档、不交宿主（需求 5）。"""

        return self.temp_state_of(session_id) == "ended"

    def temp_active(self, session_id: str) -> dict[str, Any] | None:
        """还接管着的临时会话行（``active`` / ``expired``），否则 ``None``。

        ``ended`` 与 ``released`` 都不算：前者在吞消息，后者是用户点了「解除
        接管」——那一行只剩历史记录，记忆闸、收尾提示、轮数都该当普通会话走
        （审查 H2：解除接管后不能还被临时会话的规则绑着）。
        """

        row = self.temp_session(session_id)
        if not row:
            return None
        return row if str(row.get("state") or "") in {"active", "expired"} else None

    def temp_user_id(self, session_id: str) -> str:
        """从 umo 尾巴上认人（``aiocqhttp:FriendMessage:2692047521`` → ``2692047521``）。

        临时会话的 umo 就是"她私聊出去的那个地址"，尾巴是平台用户号；认不出来
        （webchat 那种 ``webchat!xxx``）就返回空，交给调用方用别的手段。
        """

        tail = str(session_id or "").rsplit(":", 1)[-1]
        return tail if tail.isdigit() else ""

    def _person_temp_relation(
        self, user_id: str, *, familiar_level: int | None = None
    ) -> str:
        """按**人**判关系阶段（审查 H1）：查他**在别的会话里**已经有的档案与羁绊。

        为什么不能拿临时会话自己的 session_id 去查：``_temp_skip_memory`` 不给
        临时会话新建任何档案，所以 ``self.profiles.profile(umo, uid)`` 恒为 None
        → 永远 stranger → ``familiar_keep`` 是死开关。这里改成跨会话**只读**：
        ``profile_rows_for_user`` 拿到他在所有会话的档案，再按每条的 group 查
        ``user_bond``（``ProfileStore.cards_across_groups`` 已有同样先例）。
        不新建、不更新任何一行；查不到（或 umo 认不出用户号）返回空串，交给
        调用方回落 ``relation_at_end``。
        """

        uid = str(user_id or "").strip()
        if not uid:
            return ""
        db = getattr(self.profiles, "db", None)
        if db is None:
            return ""
        threshold = int(
            self.VARIATION_FAMILIAR_LEVEL
            if familiar_level is None
            else familiar_level
        )
        best = ""
        try:
            rows = list(db.profile_rows_for_user(user_id=uid, limit=50) or [])
        except Exception:  # noqa: BLE001 - 查不出来就当没档案，回落上次记的关系
            return ""
        for row in rows:
            try:
                profile = dict(row)
            except Exception:  # noqa: BLE001
                continue
            key = str(profile.get("group_id") or "")
            names: list[str] = []
            negative = False
            familiar = False
            if key:
                try:
                    bonds = list(
                        db.list_user_bonds(
                            group_id=key, user_id=uid, statuses=["current"], limit=50
                        )
                        or []
                    )
                except Exception:  # noqa: BLE001
                    bonds = []
                for bond_row in bonds:
                    try:
                        bond_data = dict(bond_row)
                    except Exception:  # noqa: BLE001
                        continue
                    name = str(bond_data.get("type") or "")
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
                # 敌对关系不算熟人；跳过这一条，别让它把别的会话里的"朋友"盖掉
                continue
            level = int(
                self.world.profile.level_index(float(profile.get("affinity") or 0.0))
            )
            if familiar or level >= threshold:
                return "familiar"
            if level >= 2 or int(profile.get("message_count") or 0) > 1 or names:
                best = "acquaintance"
        return best

    def temp_relation(self, session_id: str, user_id: str = "") -> str:
        """跟这个人的关系阶段（``stranger`` / ``acquaintance`` / ``familiar``）。

        先按**人**跨会话查（H1），查不到（webchat 那种 umo 尾巴不是数字、认不出
        用户号）才退回这条临时会话上次记下的 ``relation_at_end``。
        """

        row = self.temp_session(session_id)
        if not row:
            return ""
        cfg = getattr(self.world, "temp_session", None)
        level = int(
            getattr(cfg, "familiar_level", self.VARIATION_FAMILIAR_LEVEL)
            or self.VARIATION_FAMILIAR_LEVEL
        )
        # 到期扫描这种"手上只有 umo"的路径也得能认出熟人，否则熟人会被 TTL 掐掉
        uid = str(user_id or "") or self.temp_user_id(session_id)
        relation = self._person_temp_relation(uid, familiar_level=level) if uid else ""
        if relation:
            return relation
        return str(row.get("relation_at_end") or "")

    def temp_familiar(self, session_id: str, user_id: str = "") -> bool:
        """熟人及以上：不参与到期、长期保留、上下文持续注入（需求 6）。"""

        row = self.temp_session(session_id)
        if not row:
            return False
        cfg = getattr(self.world, "temp_session", None)
        if cfg is not None and not bool(getattr(cfg, "familiar_keep", True)):
            return False
        return self.temp_relation(session_id, user_id) == "familiar"

    def _temp_skip_memory(self, session_id: str, user_id: str = "") -> bool:
        """临时会话且还没到 familiar → 不写记忆、不动档案（需求 7）。

        挂给 ``MemoryEngine`` 当总闸（``skip_session=``），也在这里被两条画像路径
        复用。**已存在的关系不删**：这里只决定"要不要新增/更新"。判"是不是临时
        会话"用 ``temp_active``：``released`` 之后他回到宿主默认路由，记忆也该
        照常写，不能被一条只剩记录的行继续关着（审查 H2）。
        """

        if self.temp_active(session_id) is None:
            return False
        return not self.temp_familiar(session_id, user_id)

    def temp_closing(self, session_id: str) -> bool:
        """这一轮是不是"该收尾了"（需求 4）：已经到期，或者这轮说完就到上限。"""

        row = self.temp_active(session_id)
        if not row:
            return False
        state_name = str(row.get("state") or "")
        if state_name == "expired":
            return True
        cfg = getattr(self.world, "temp_session", None)
        max_rounds = max(1, int(getattr(cfg, "max_rounds", 20) or 20))
        return int(row.get("rounds") or 0) + 1 >= max_rounds

    def _temp_reply_note(self, session_id: str, user_id: str = "") -> str:
        """这一轮要不要给提示词加临时的两句（需求 4 / 9）。

        - 该收尾了（``expired``，或这一轮就是最后一轮）→ 收尾提示；
        - 刚（重新）接管上的第一轮 → 把上次的摘要注回去。
        其余情况什么都不加：正常聊天里塞"你俩上次聊到…"很出戏。
        """

        row = self.temp_active(session_id)
        if not row:
            return ""
        parts: list[str] = []
        if self.temp_closing(session_id):
            parts.append(self.prompts.temp_closing_note())
        elif int(row.get("rounds") or 0) <= 0:
            parts.append(self.temp_summary_note(session_id))
        return "\n".join(item for item in parts if item)

    def temp_summary_note(self, session_id: str) -> str:
        """重新找到他时注回提示词的那一句（需求 9）：上次聊到哪儿了。"""

        row = self.temp_session(session_id)
        if not row:
            return ""
        summary = str(row.get("summary") or "").strip()
        if not summary:
            return ""
        return (
            "（上次你跟他聊过一阵，后来收住了。当时聊到："
            f"{summary}。别从头问一遍，接着那儿往下说。）"
        )

    def refresh_sessions(self) -> None:
        """只重建会话索引（临时会话刚绑定时用）。

        为什么不直接 ``reload_config()``：那条路会把世界 / 日程 / 记忆 / 提示词
        全部重造一遍，而这里只是"白名单多了一行"。所以只重读 sessions.json，
        并按 ``reload_config`` 里那五行逐字重建三张反查表。
        """

        try:
            sessions = self.store.load_sessions()
        except Exception as exc:  # noqa: BLE001 - 读失败就保持旧索引，下一条消息照常
            self._log("warning", f"会话列表没重读出来：{exc}")
            return
        self.sessions = sessions
        self._sessions_index = {item.session_id: item for item in sessions.sessions}
        self.session_groups = list(getattr(sessions, "groups", None) or [])
        self._group_index: dict[str, Any] = {item.id: item for item in self.session_groups}
        self._group_of: dict[str, str] = {}
        for group in self.session_groups:
            for member in group.sessions or []:
                self._group_of[str(member)] = group.id

    async def _adopt_temp_session(
        self, target: str, receipt: SendReceipt, *, origin: str = ""
    ) -> None:
        """刚给一个"还没配过"的地方发成功 → 登记并接管这条会话（需求 1）。

        调用点就在 ``_deliver`` 里 ``_record_dm_send`` 旁边：那里已经按
        "目标未启用 + 回执被平台收下"筛过一遍了，这里不再重复判断**要不要**接管。

        ``origin``：发起这次投递的**原会话 umo**（``outcome.session_id``）。临时
        会话要共用它的状态与画像（用户 m00001 追加需求）——不然私聊里会"长出另一个
        她"：独立时钟、独立孤独，新档案 affinity=0 趴在客气档，想念永远攒不起来，
        主动额度也永远是 0。空串（不知道来源）和"指回自己"一律按未知处理。
        """

        umo = str(target or "").strip()
        if not umo:
            return
        # 来源会话：空串 = 不知道；等于自己 = 等于不知道（自己指自己映射不出任何东西）
        source_session = str(origin or "").strip()
        if source_session == umo:
            source_session = ""
        # 只接管私聊（审查 H3）：群会话永远不登记——"她在一个没启用的群里说了
        # 一句话"不该把整个群吞掉，更不该把那个群的档案/记忆闸关掉。判定口径
        # 与 main.py 的 ``_scope_kind_for_session`` 一致：群消息 umo 带 ":GroupMessage:"。
        if ":GroupMessage:" in umo:
            self._log("debug", f"临时会话：{umo} 是群会话，不接管")
            return
        cfg = getattr(self.world, "temp_session", None)
        if cfg is None or not bool(getattr(cfg, "enabled", True)):
            return
        # 用户自己关掉的会话（白名单里 enabled=False、也不是临时行）：不自动接管。
        # ``add_session`` 也不会把它重新打开（审查 P2：不覆盖用户意图）。
        existing = self.session_config(umo)
        if (
            existing is not None
            and not bool(existing.enabled)
            and not bool(existing.temporary)
        ):
            self._log("debug", f"临时会话：{umo} 被用户手工停用了，不接管")
            return
        # 来源：走没走"群临时会话"那条发送路（main.py 的 _send_temp_session）
        source = "group_temp" if bool(getattr(receipt, "via_temp", False)) else "private"
        if source == "group_temp" and not bool(getattr(cfg, "group_temp", True)):
            return
        await self.load_temp_sessions()
        row = self.temp_session(umo)
        now = self._now()
        ttl = max(0, int(getattr(cfg, "ttl_minutes", 30) or 0))
        expires_at = (int(now) + ttl * 60) if ttl > 0 else 0
        relation = str((row or {}).get("relation_at_end") or "")
        try:
            fresh = await self.db.call(
                "upsert_temp_session",
                umo=umo,
                # origin = 发起这条临时会话的原会话 umo：状态与画像都归到它名下
                # （``state_key`` 会顺着这一列回去），空串表示"不知道来源"
                origin=source_session,
                source=source,
                state="active",
                created_at=now,
                expires_at=expires_at,
                rounds=0,
                relation=relation,
            )
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"临时会话没登记上（{umo}）：{exc}")
            return
        if fresh:
            self.temp_sessions[umo] = dict(fresh)
        # 白名单补一行（``temporary`` 标记，编辑器里能看出来）：宿主那边它就是个
        # 普通私聊会话，她回话仍走同一条管线。
        try:
            self.store.add_session(
                umo,
                session_type="private",
                note="临时会话" if not row else "临时会话·再次找到他",
                temporary=True,
                temp_origin=source_session,
                temp_source=source,
                snapshot=False,
            )
        except Exception as exc:  # noqa: BLE001 - 写不进去也别影响这条消息的投递
            self._log("warning", f"临时会话没加进会话列表（{umo}）：{exc}")
        self.refresh_sessions()
        self._log("info", f"临时会话：接管 {umo}（{source}，{ttl} 分钟 / 需求 2）")

    async def sweep_temp_sessions(self, *, now: float = 0.0) -> int:
        """到点的临时会话置 ``expired``（需求 3）。

        **只改状态，不发消息**：到期不是"她该说点什么"，而是"这条会话先搁着"。
        熟人及以上不参与到期（需求 6），把期限往后推一轮。
        """

        cfg = getattr(self.world, "temp_session", None)
        if cfg is None or not bool(getattr(cfg, "enabled", True)):
            return 0
        await self.load_temp_sessions()
        stamp = float(now or self._now())
        try:
            rows = list(await self.db.call("list_due_temp_sessions", now=stamp, limit=50) or [])
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"临时会话到期扫描失败：{exc}")
            return 0
        ttl = max(0, int(getattr(cfg, "ttl_minutes", 30) or 0))
        changed = 0
        for row in rows:
            try:
                item = dict(row)
            except Exception:  # noqa: BLE001
                continue
            umo = str(item.get("umo") or "")
            if not umo:
                continue
            if self.temp_familiar(umo):
                if ttl > 0:
                    try:
                        await self.db.call(
                            "extend_temp_session", umo=umo, expires_at=int(stamp) + ttl * 60
                        )
                        if umo in self.temp_sessions:
                            self.temp_sessions[umo]["expires_at"] = int(stamp) + ttl * 60
                    except Exception:  # noqa: BLE001
                        pass
                continue
            relation = str(item.get("relation_at_end") or "")
            try:
                fresh = await self.db.call(
                    "finish_temp_session",
                    umo=umo,
                    state="expired",
                    ended_at=stamp,
                    end_reason="ttl",
                    relation=relation,
                )
            except Exception as exc:  # noqa: BLE001
                self._log("warning", f"临时会话置 expired 失败（{umo}）：{exc}")
                continue
            if fresh:
                self.temp_sessions[umo] = dict(fresh)
                changed += 1
            else:
                # 没改到行：她这一轮刚好说完最后一句（并发把状态推到 ended）或者
                # 用户刚解除接管。以 DB 为准刷新镜像，别把手里这份 active 旧行写
                # 回去——那会造出"内存 active / DB ended"的假活口（审查 P2）。
                await self._refresh_temp_row(umo)
        return changed

    async def note_temp_round(
        self,
        session_id: str,
        *,
        user_id: str = "",
        last_lines: list[str] | None = None,
    ) -> None:
        """她这一轮回复**真的发出去了**：记一轮，该收尾就收尾（需求 2 / 4 / 8）。

        轮数按"会话轮"算：一条消息 + 一句回复 = 1 轮，她分几段也只算 1 轮——
        所以这个函数一次调用只加 1，调用点在"回复已投递成功"之后。

        ``last_lines`` 是刚发出去的那几句（main.py 传 ``live_lines + pending_lines``）：
        它们通常还没进 ``recent_chat``，收尾摘要要把最后一句算进去，否则她记住的
        永远是"说到一半"（审查 P2）。

        计数走 ``rounds = rounds + 1`` 的原子自增（审查 H3）：``_reply_turn`` 等锁
        超时后两条回复可以并发进来，读-改-写会丢轮；"到没到上限"也只认 DB 返回
        的那一行。内存镜像一律从 DB 的行更新。
        """

        umo = str(session_id or "")
        if not umo:
            return
        await self.load_temp_sessions()
        row = self.temp_active(umo)
        if not row:
            return
        state_name = str(row.get("state") or "")
        cfg = getattr(self.world, "temp_session", None)
        max_rounds = max(1, int(getattr(cfg, "max_rounds", 20) or 20))
        relation = self.temp_relation(umo, user_id) or str(row.get("relation_at_end") or "")
        if state_name == "expired":
            # 到期后再开口这一轮就是收尾轮：不再计数（自增只动 active），直接收尾
            rounds = int(row.get("rounds") or 0) + 1
            closing = True
        else:
            try:
                fresh = await self.db.call(
                    "bump_temp_session_rounds", umo=umo, relation=relation
                )
            except Exception as exc:  # noqa: BLE001
                self._log("warning", f"临时会话轮数没记上（{umo}）：{exc}")
                return
            if not fresh:
                # 没改到行：并发的收尾 / 解除接管先到了。以 DB 为准刷新后就别再动它
                await self._refresh_temp_row(umo)
                return
            self.temp_sessions[umo] = dict(fresh)
            rounds = int(fresh.get("rounds") or 0)
            closing = rounds >= max_rounds
        if not closing:
            return
        # 收尾：刚刚那一句就是最后一句，发完立刻 ended（需求 4）
        summary = await self._temp_summarize(umo, extra_lines=last_lines)
        reason = "closing" if state_name == "expired" else "max_rounds"
        try:
            fresh = await self.db.call(
                "finish_temp_session",
                umo=umo,
                state="ended",
                ended_at=self._now(),
                end_reason=reason,
                summary=summary or None,
                relation=relation,
            )
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"临时会话收尾没写进去（{umo}）：{exc}")
            return
        if fresh:
            self.temp_sessions[umo] = dict(fresh)
        else:
            await self._refresh_temp_row(umo)
        self._log("info", f"临时会话：{umo} 收尾了（{reason}，{rounds} 轮）")

    async def fail_temp_session(self, session_id: str, *, reason: str = "undeliverable") -> None:
        """这条临时会话发不出去 → 直接结束，**不加冷却**（需求 10）。

        发不出去说明这条路根本走不通，留着"等 3 分钟再试"没意义；而且冷却会
        让她反复重试、把同一句失败刷进日志。
        """

        umo = str(session_id or "")
        if not umo:
            return
        await self.load_temp_sessions()
        row = self.temp_active(umo)
        if not row:
            return
        summary = await self._temp_summarize(umo)
        try:
            fresh = await self.db.call(
                "finish_temp_session",
                umo=umo,
                state="ended",
                ended_at=self._now(),
                end_reason=reason,
                summary=summary or None,
                relation=str(row.get("relation_at_end") or ""),
            )
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"临时会话结束没写进去（{umo}）：{exc}")
            return
        if fresh:
            self.temp_sessions[umo] = dict(fresh)
        else:
            await self._refresh_temp_row(umo)
        self._log("info", f"临时会话：{umo} 结束（{reason}）")

    async def _refresh_temp_row(self, umo: str) -> dict[str, Any] | None:
        """内存镜像以 DB 为准重读一行（``finish`` 返回 None 时用）。"""

        try:
            current = await self.db.call("get_temp_session", umo=umo)
        except Exception:  # noqa: BLE001 - 读不到就保留旧镜像，别抛给调用方
            return None
        if not current:
            return None
        item = dict(current)
        self.temp_sessions[umo] = item
        return item

    async def _temp_summarize(
        self, session_id: str, *, extra_lines: list[str] | None = None
    ) -> str:
        """给这条临时会话压一次摘要（需求 8：复用现成的压缩管线）。

        取的是**这条会话自己的**聊天留档（他的消息 + 她的回复都在里面），并补上
        ``extra_lines``——刚发出去、还没来得及进留档的最后几句。收尾那一轮要是
        漏了她最后一句，摘要就永远停在"说到一半"（审查 P2）。

        摘要还要写回 ``state.chat_summaries[umo]``：``_summarize_chat`` 靠
        ``chat_summary_for`` 取"更早的摘要"往下续，不回写的话第二次收尾时
        ``previous`` 是空的，上一段经历会被整段覆盖。
        """

        umo = str(session_id or "")
        if not umo or self.context_llm is None:
            return ""
        now = self._now()
        summary = ""
        try:
            async with self.session_state(umo) as state:
                # 状态是共享的（``state_key`` 把临时会话指回发起它的那一份），
                # ``recent_chat`` 里混着别的会话说过的话：摘要只该收这条会话自己的。
                # 认不出来源（老数据没有 ``origin``）才退回整窗——宁可混一点，
                # 也别把这条临时会话的摘要做成空的。
                rows = [
                    dict(item)
                    for item in list(state.recent_chat)
                    if isinstance(item, dict)
                ]
                mine = [
                    item for item in rows if self._chat_origin(item, state) == umo
                ]
                history = mine[-40:] if mine else rows[-40:]
                for line in extra_lines or []:
                    text = str(line or "").strip()
                    if text:
                        history.append({"text": text, "is_self": True, "name": ""})
                if not history:
                    return ""
                summary = await self._summarize_chat(state, history, session_id=umo)
                if summary:
                    summaries: dict[str, dict[str, Any]] = {
                        str(key): dict(info)
                        for key, info in dict(getattr(state, "chat_summaries", None) or {}).items()
                        if isinstance(info, dict)
                    }
                    summaries[umo] = {"text": summary, "at": now}
                    state.chat_summaries = summaries
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"临时会话摘要没生成（{umo}）：{exc}")
            return ""
        return summary

    async def release_temp_session(self, session_id: str) -> bool:
        """解除接管（审查 H2）：状态置 ``released``，白名单那一行关掉、摘掉临时标记。

        这是 ``ended`` 的唯一人工出口：``ended`` 之后她的两个宿主钩子会吞掉这个
        umo 的所有消息，而自动化里唯一能把它推回 ``active`` 的路径只有"她再次
        成功私聊出去"。用户在这里点一下，消息就回到宿主默认路由（其它插件 /
        默认 LLM 照常回），摘要记录留着给编辑器看。
        """

        umo = str(session_id or "").strip()
        if not umo:
            return False
        await self.load_temp_sessions()
        row = self.temp_session(umo)
        if not row:
            return False
        fresh: dict[str, Any] | None = None
        if str(row.get("state") or "") in {"active", "expired", "ended", "released"}:
            try:
                fresh = await self.db.call(
                    "finish_temp_session",
                    umo=umo,
                    state="released",
                    ended_at=self._now(),
                    end_reason="released",
                    relation=str(row.get("relation_at_end") or ""),
                )
            except Exception as exc:  # noqa: BLE001
                self._log("warning", f"临时会话解除接管没写进去（{umo}）：{exc}")
                return False
        # 白名单：关掉 + 摘掉"临时会话"标记；行本身留着（编辑器里还能看到记录）
        try:
            self.store.release_temp_session(umo)
        except Exception as exc:  # noqa: BLE001 - 会话列表没写进去也要把状态落库
            self._log("warning", f"临时会话解除接管没改会话列表（{umo}）：{exc}")
        if fresh:
            self.temp_sessions[umo] = dict(fresh)
        else:
            await self._refresh_temp_row(umo)
        self.refresh_sessions()
        self._log("info", f"临时会话：解除接管 {umo}（消息回到宿主默认路由）")
        return True

    async def revive_temp_sessions(self, session_ids: list[str] | None = None) -> int:
        """用户重新启用会话后，把 ``ended`` / ``expired`` 的临时会话复位成 ``active``。

        审查 H2 的第二个出口：编辑器 / ``/vw session enable`` 只改 sessions.json 的
        ``enabled``，不碰 ``temp_sessions``——不跟着复位就会"启用着但消息被吞"
        （ended）或"启用着却一直要收尾"（expired）。复位保留 ``summary``：他又
        回来了，第一轮该接着上次说（需求 9）。``released`` 不复位：那是用户明确
        解除接管的终态，要她回来得她再私聊出去一次。
        """

        await self.load_temp_sessions()
        cfg = getattr(self.world, "temp_session", None)
        ttl = max(0, int(getattr(cfg, "ttl_minutes", 30) or 0))
        ids = [
            str(item)
            for item in (
                session_ids if session_ids is not None else self.enabled_session_ids()
            )
            if str(item)
        ]
        changed = 0
        for umo in ids:
            row = self.temp_session(umo)
            if not row:
                continue
            if str(row.get("state") or "") not in {"ended", "expired"}:
                continue
            now = self._now()
            try:
                fresh = await self.db.call(
                    "upsert_temp_session",
                    umo=umo,
                    # 空串 = 不知道来源，原样保留（别折回 umo 自己：那是"自己指自己"）
                    origin=str(row.get("origin") or ""),
                    source=str(row.get("source") or "private"),
                    state="active",
                    created_at=now,
                    expires_at=(int(now) + ttl * 60) if ttl > 0 else 0,
                    rounds=0,
                    relation=str(row.get("relation_at_end") or ""),
                )
            except Exception as exc:  # noqa: BLE001
                self._log("warning", f"临时会话复位失败（{umo}）：{exc}")
                continue
            if fresh:
                self.temp_sessions[umo] = dict(fresh)
                changed += 1
        if changed:
            self.refresh_sessions()
        return changed

    def group_of(self, session_id: str) -> Any | None:
        """这个会话属于哪个组（没分组返回 None）。"""

        group_id = self._group_of.get(str(session_id or ""))
        return self._group_index.get(group_id) if group_id else None

    def member_sessions(self, session_id: str) -> list[str]:
        """同组的其它会话（不含自己）。"""

        group = self.group_of(session_id)
        if group is None:
            return []
        return [str(item) for item in (group.sessions or []) if str(item) != str(session_id)]

    def group_by_id(self, group_id: str) -> Any | None:
        """按组 id 找组（编辑器选的可能就是组）。"""

        return self._group_index.get(str(group_id or ""))

    def scope_session(self, value: str) -> str:
        """编辑器里的选择换成"真正要操作的会话"。

        选的可能是会话、也可能是会话组；是组就落到它的代表会话上
        （她的状态、日志、日程都挂在那儿）。
        """

        text = str(value or "").strip()
        if not text:
            return ""
        if text in self._group_index:
            group = self._group_index[text]
            members = [str(item) for item in (group.sessions or [])]
            if not members:
                return text
            main = str(group.main_session or members[0])
            if self.is_enabled(main):
                return main
            for member in members:
                if self.is_enabled(member):
                    return member
            return main
        return text

    def group_sessions(self, session_id: str) -> list[str]:
        """同组的全部会话（含自己；没分组就只有自己）。"""

        group = self.group_of(session_id)
        if group is None:
            return [str(session_id)]
        members = [str(item) for item in (group.sessions or [])]
        return members or [str(session_id)]

    def scope_id(self, session_id: str) -> str:
        """共享作用域的 id：分过组就是组 id，记忆和聊天上下文都按它存。"""

        group = self.group_of(session_id)
        return str(group.id) if group is not None else str(session_id)

    def main_session(self, session_id: str) -> str:
        """她这一组的"主会话"；没分组就是它自己。"""

        group = self.group_of(session_id)
        if group is None:
            return str(session_id)
        return str(group.main_session or session_id)

    def _group_state_key(self, session_id: str) -> str:
        """分组口径的状态键（``state_key`` 的老逻辑，不含临时会话的映射）。"""

        group = self.group_of(session_id)
        if group is None:
            return str(session_id)
        main = str(group.main_session or session_id)
        if self.is_enabled(main):
            return main
        for member in group.sessions or []:
            if self.is_enabled(str(member)):
                return str(member)
        return main

    def _temp_origin_of(self, session_id: str) -> str:
        """这条临时会话是在哪份状态里发起的（空串 = 不知道 / 就是它自己）。"""

        text = str(session_id or "")
        if not text:
            return ""
        row = self.temp_session(text)
        if not row:
            return ""
        origin = str(row.get("origin") or "")
        # 空串 = 不知道来源；等于自己 = 历史数据（早先写的 origin=umo），当作不知道
        if not origin or origin == text:
            return ""
        return origin

    def state_key(self, session_id: str) -> str:
        """她的状态存在哪个会话名下。

        分过组就是同一个她：位置、数值、计划、事件都存一份，几个群 / 私聊共用。
        主会话要是被停用了，就退到组里第一个可用的成员，免得她"住在"一个不响应的会话里。

        临时会话（用户 m00001 追加需求）共用**发起它的那份**状态：接管时记下的
        ``origin`` 就是那会儿的会话 umo。不这么映射的话，私聊里会"长出另一个她"——
        独立时钟、独立孤独；新档案 affinity=0 落在默认羁绊（客气档）上，低于
        ``miss_min_level``，想念永远攒不起来，主动额度也永远是 0。
        """

        text = str(session_id or "")
        first = self._group_state_key(text)
        # 顺着 ``origin`` 往回走到"不是临时会话"的那一份为止。
        #
        # 为什么是"走到底"而不是只跟一层：``session_state`` 会把这个键**再**交给
        # ``load_state``，那边又调一次 ``state_key``。只跟一层的话，A→B→C 会算出
        # "锁挂在 B、状态却落在 C"——两把锁护着一行，并发写会互相盖掉
        # （2026-10-26 审查）。走到底之后 ``state_key`` 是幂等的：
        # ``state_key(state_key(x)) == state_key(x)``。
        #
        # 用 visited 兜圈而不是递归：A→B、B→A 这种互指走到重复的键就停，各自退回
        # 自己的键（谁都不帮谁）。这是锁 / tick / 画像的热路径，真成环就是死循环，
        # 连日志都打不出来——所以宁可不跟，也不冒险。
        seen = {first}
        cursor = first
        while True:
            origin = self._temp_origin_of(cursor)
            if not origin:
                return cursor
            nxt = self._group_state_key(origin)
            if nxt in seen:
                return first
            seen.add(nxt)
            cursor = nxt

    def tick_session_ids(self) -> list[str]:
        """真正要推进时钟的会话：同一个她只推一次（一个组一份）。"""

        picked: list[str] = []
        seen: set[str] = set()
        for session_id in self.enabled_session_ids():
            key = self.state_key(session_id)
            if key in seen:
                continue
            seen.add(key)
            picked.append(key)
        return picked

    @staticmethod
    def dedupe_session_refs(values: Any) -> list[str]:
        """一串落点说法去掉空值与重复（顺序保持）。"""

        picked: list[str] = []
        for item in list(values or []):
            text = str(item or "").strip()
            if text and text not in picked:
                picked.append(text)
        return picked

    @classmethod
    def schedule_session_ids(cls, schedule: Any) -> list[str]:
        """日程的 ``sessions`` 摊平成一串会话 / 会话组 id（去重、去掉空值）。

        既认日程对象（``ScheduleDef``），也认配置里那条还没解析成对象的 dict
        ——保存前的归一化拿到的就是 dict。
        """

        if isinstance(schedule, dict):
            raw = schedule.get("sessions")
        else:
            raw = getattr(schedule, "sessions", None)
        return cls.dedupe_session_refs(raw or [])

    def canonical_schedule_sessions(self, sessions: Any) -> list[str]:
        """日程落点归一化：**组 id 与具体会话不共存**（跟前端选择器同一条规则）。

        前端（``pages/world_editor/app.js`` 的日程落点选择器）把两者做成了互斥：
        勾了组就只存组 id，否则只存具体会话。可旧存档 / 手工改过的配置文件里
        两种 id 会同时躺着，运行时读到的就是一份自相矛盾的落点。统一在这里收口：
        只要含组 id，就只保留组 id（组 = 让大模型在组内挑一处，具体会话作废）。

        要认得出"哪个 id 是会话组"，所以这里是实例方法（``group_by_id``）。
        """

        picked = self.dedupe_session_refs(sessions)
        groups = [item for item in picked if self.group_by_id(item) is not None]
        return groups or picked

    def schedule_sessions_of(self, schedule: Any) -> list[str]:
        """这条日程实际生效的落点：过一遍归一化。"""

        return self.canonical_schedule_sessions(self.schedule_session_ids(schedule))

    def normalize_schedule_sessions(self, schedules: Any) -> tuple[Any, list[str]]:
        """保存前把旧存档里的混合落点洗成一种，并给出人话提示。

        返回 ``(洗好的数据, 提示)``——提示会并进接口的 ``warnings`` 交回给编辑器。
        一条都不需要洗时原样返回（连 dict 都不重建），不制造无谓的 diff。
        """

        items = (schedules or {}).get("schedules") if isinstance(schedules, dict) else None
        if not isinstance(items, list):
            return schedules, []
        warnings: list[str] = []
        cleaned: list[Any] = []
        changed = False
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                cleaned.append(item)
                continue
            raw_picked = self.schedule_session_ids(item)
            kept = self.canonical_schedule_sessions(raw_picked)
            if kept == raw_picked:
                cleaned.append(item)
                continue
            changed = True
            schedule_id = str(item.get("id") or "第 %d 条" % (index + 1))
            try:
                labels = "、".join(
                    str(self.group_by_id(ref).name or ref)
                    if self.group_by_id(ref) is not None
                    else ref
                    for ref in kept[:4]
                )
            except Exception:
                labels = "、".join(kept[:4])
            warnings.append(
                f"日程 {schedule_id} 同时勾了会话组和具体会话，已按会话组保存（{labels}）"
            )
            cleaned.append({**item, "sessions": kept})
        if not changed:
            return schedules, []
        return {**schedules, "schedules": cleaned}, warnings

    def schedule_candidates(self, schedule: Any, session_id: str) -> list[str]:
        """这条日程能落在哪几个**具体会话**上（已过滤掉失效 / 停用 / 不在组里的）。

        勾了会话组：返回 []——组是「让她自己在组内挑一处」（见
        ``resolve_schedule_target``），不是一次发一片，所以没有"候选广播目标"一说。
        没配组 / 没勾：空 list 交给调用方回落到执行会话。
        """

        picked = self.schedule_sessions_of(schedule)
        group = self.group_of(session_id)
        if not picked or group is None:
            return []
        if str(group.id) in picked:
            return []
        members = {str(item) for item in (group.sessions or [])}
        return [item for item in picked if item in members and self.is_enabled(item)]

    def schedule_lock_targets(self, schedule: Any, session_id: str) -> list[str]:
        """日程这一轮的允许落点集合（写进 ``TickOutcome.locked_targets``）。

        - 勾了具体会话：锁 = 那几个启用中的具体会话（一个都没启用 = 不锁）；
        - 勾了会话组：锁 = 组里全部启用中的成员（她挑哪一处都在集合里）；
        - 什么都没勾：不锁（保持"每个会话各自跑"的老行为）。
        """

        picked = self.schedule_sessions_of(schedule)
        group = self.group_of(session_id)
        if not picked or group is None:
            return []
        members = [str(item) for item in (group.sessions or [])]
        if str(group.id) in picked:
            locked = [item for item in members if self.is_enabled(item)]
            return locked or [str(session_id)]
        candidates = self.schedule_candidates(schedule, session_id)
        return candidates

    def schedule_targets(self, schedule: Any, session_id: str) -> list[str]:
        """这条日程这一轮要发到的**全部具体落点**（主目标 + 广播目标）。

        勾了会话组：返回空——组 = 由她在组内挑一处，不是一次发一片。
        勾了具体会话：返回所有启用中的那几处；一个可用的都没有就回落到执行会话。
        """

        picked = self.schedule_sessions_of(schedule)
        group = self.group_of(session_id)
        if not picked or group is None:
            return [str(session_id)]
        if str(group.id) in picked:
            return []
        return self.schedule_candidates(schedule, session_id)

    def schedule_target(self, schedule: Any, session_id: str) -> str:
        """这条日程的**主落点**落在哪个会话里说。

        勾了具体会话：只在**启用中的**具体会话里挑（当前会话优先，其次列表第一个）；
        没有可用的具体会话就回落到执行会话——以前这里不查 ``is_enabled``，会挑到一个
        已经从白名单里删掉的会话，那句话就发进了一个不存在的群。
        勾了会话组 / 什么都没勾：按当前会话（组内的具体挑法见 ``resolve_schedule_target``）。
        """

        picked = self.schedule_sessions_of(schedule)
        if not picked:
            return str(session_id)
        group = self.group_of(session_id)
        if group is None:
            return str(session_id)
        if str(group.id) in picked:
            return str(session_id)
        candidates = self.schedule_candidates(schedule, session_id)
        if not candidates:
            return ""
        if str(session_id) in candidates:
            return str(session_id)
        return candidates[0]

    async def resolve_schedule_target(
        self, state: WorldState, schedule: Any, session_id: str
    ) -> str:
        """日程的落点：勾了会话组就**让大模型挑**组里的哪个会话。

        以前"勾组"等于落在组代表身上，用户看着就是"我说了落在组里，她却总是
        发到那一个群"。现在勾组 = 把这句话交给组里的某一个会话，由她自己挑
        （挑不动 / 没配模型时才回落到代表会话）。
        勾了具体会话的照旧，不问模型。
        """

        picked = self.schedule_sessions_of(schedule)
        group = self.group_of(session_id)
        if not picked or group is None:
            return self.schedule_target(schedule, session_id)
        group_picked = str(group.id) in picked
        pinned = self.schedule_candidates(schedule, session_id)
        if not group_picked or pinned:
            return self.schedule_target(schedule, session_id)
        members = [
            str(item)
            for item in (group.sessions or [])
            if self.is_enabled(str(item))
        ]
        if len(members) <= 1:
            return self.schedule_target(schedule, session_id)
        chosen = await self._pick_schedule_session(state, schedule, members)
        return chosen or self.schedule_target(schedule, session_id)

    async def _pick_schedule_session(
        self, state: WorldState, schedule: Any, members: list[str]
    ) -> str:
        """这句话说给组里的哪一处：**由她自己（主模型）看着上下文决定**。

        不走打杂模型：落点是她"开口说给谁听"的一部分，得带着人设和最近的
        聊天上下文判断——谁刚跟她说过话、哪一处正热闹。挑不出来返回空串
        （调用方回落到组代表）。
        """

        if self.llm is None:
            return ""
        labels = self.session_labels(state)
        window = self.chat_window(state)
        lines: list[str] = []
        for index, item in enumerate(members):
            label = labels.get(item) or self.session_label(item, state) or item
            recent = ""
            for row in reversed(window):
                origin = str(row.get("origin") or state.session_id)
                if origin != item:
                    continue
                text = " ".join(str(row.get("text") or "").split())
                if not text:
                    continue
                who = str(row.get("name") or row.get("user_id") or "")
                recent = f"{who}：「{_clip_text(text, 40)}」" if who else f"「{_clip_text(text, 40)}」"
                break
            lines.append(
                f"{index + 1}. {label}"
                + (f" —— 最近在这儿说：{recent}" if recent else " ——（最近没人在这儿说话）")
            )
        steps = "、".join(
            self.prompts.action_label(step.type)
            for step in (getattr(schedule, "action_chain", None) or [])
            if getattr(step, "type", "")
        )
        persona = await self._persona_text(state.session_id)
        system = (
            (persona + "\n\n" if persona else "")
            + "你正要按日程开口说一句话，得先决定这句话说给哪一处听。"
            "只输出一个数字（上面列表里的编号），不要解释、不要标点。"
        )
        prompt = (
            f"# 现在\n"
            f"你在「{self._node_name(state.node_id)}」，现在 {self.local_now().strftime('%H:%M')}。\n\n"
            f"# 日程到点了\n"
            f"要做的事：{steps or '（没写具体动作）'}\n"
            f"当初为什么排：{str(getattr(schedule, 'note', '') or '') or '（没写）'}\n\n"
            f"# 你能说话的地方\n" + "\n".join(lines) + "\n\n"
            "按你自己的判断挑一处：谁正等着你、哪一处更该听到这句话。只回编号。"
        )
        # 走主模型（带人设、带上下文），不是打杂模型
        reply = await self._ask_llm(state.session_id, system, prompt)
        if reply is None:
            return ""
        text = " ".join(str(reply).split())
        digits = "".join(char for char in text if char.isdigit())
        if not digits:
            return ""
        index = int(digits[:2]) - 1
        if 0 <= index < len(members):
            return members[index]
        return ""

    def schedule_in_scope(self, schedule: Any, session_id: str) -> bool:
        """这条日程属不属于"这个她"。

        勾了会话组就按组算；勾了具体会话就按组里的成员算；什么都没勾 = 每个她都要跑。
        """

        picked = self.schedule_sessions_of(schedule)
        if not picked:
            return True
        group = self.group_of(session_id)
        if group is None:
            return str(session_id) in picked
        if str(group.id) in picked:
            return True
        return bool({str(member) for member in (group.sessions or [])}.intersection(picked))

    def session_note(self, session_id: str) -> str:
        """这个会话的备注：有备注就用备注，不看群名。"""

        session = self.session_config(session_id)
        return " ".join(str(getattr(session, "note", "") or "").split())

    def session_group_name(self, session_id: str) -> str:
        """平台给的群名（拿不到就是空串）。"""

        info = (getattr(self, "_session_names", None) or {}).get(str(session_id)) or {}
        return " ".join(str(info.get("name") or "").split())

    def note_session_name(self, session_id: str, name: str) -> None:
        """把平台给的群名记下来（只在拿到时调）。"""

        text = " ".join(str(name or "").split())[:40]
        if not text:
            return
        self._session_names = getattr(self, "_session_names", {}) or {}
        self._session_names[str(session_id)] = {"name": text}

    def session_display_name(
        self, session_id: str, state: WorldState | None = None
    ) -> str:
        """她在提示词里看到的会话名：备注 > 群名 > 最近说话的人 > 只有号码。

        私聊通常没有群名，就用"最近在这儿跟她说话的那个人"当名字——
        这样通讯录里写的是「私聊 2692047521「主人」」而不是一串数字。
        """

        note = self.session_note(session_id)
        if note:
            return note
        group_name = self.session_group_name(session_id)
        if group_name:
            return group_name
        if state is not None:
            info = (getattr(state, "session_activity", None) or {}).get(
                str(session_id)
            ) or {}
            who = " ".join(str(info.get("user_name") or "").split())
            if who:
                return who[:12]
        return ""

    def sent_labels(self, receipts: Any, state: WorldState) -> str:
        """平台**实际**收下的那几个落点（会话标签，多个用「、」连）。

        只看真投出去的回执（``if not receipt`` 的那些是失败/没接收）：日志里
        "她以为发到哪" 用 ``session``，"平台实际发到哪" 用这个，两者不一致时
        渲染出来才会多一句「实际发到 …」。回执没带 target 的直接跳过。
        """

        labels: list[str] = []
        for receipt in list(receipts or []):
            if not receipt:
                continue
            target = str(getattr(receipt, "target", "") or "")
            if not target:
                continue
            label = self.session_label(target, state)
            if label and label not in labels:
                labels.append(label)
        return "、".join(labels)

    def session_directory(self, state: WorldState, current: str = "") -> str:
        """她能说话的地方：每条带号码、名字、最近有没有人跟她说话。

        ``current``：**这一轮真正在跟她说话的那个会话**。她的状态住在组的主页
        会话里（本机 = 私聊），但群里来的回合要照抄 ``state.session_id`` 的话，
        提示词就会写着「你现在在【私聊 …】里说话」，她于是当着群里的人说
        「群里聊得那么热闹，私聊这儿一声不吭」（真机 bug，2026-10）。
        所以位置那句按 ``current`` 写；两者不同时再补一句真的——位置、心情和
        记忆确实只有主页会话那一份。``current`` 留空 = 老行为（按
        ``state.session_id``）。
        """

        here = str(current or state.session_id or "")
        home = str(state.session_id or "")
        group = self.group_of(state.session_id)
        if group is None:
            # 只有一个地方就没什么可挑的：不往提示词里加这段
            return ""
        members = [str(item) for item in (group.sessions or [])] if group else [
            str(state.session_id)
        ]
        if not members:
            members = [str(state.session_id)]
        now = self._now()
        activity = dict(getattr(state, "session_activity", None) or {})
        lines: list[str] = []
        for session_id in members:
            if not self.is_enabled(session_id):
                continue
            info = activity.get(session_id) or {}
            at = float(info.get("at") or 0.0)
            who = " ".join(str(info.get("user_name") or "").split())[:12]
            if at <= 0:
                when = "还没有人跟你说过话"
            else:
                minutes = max(0, int((now - at) // 60))
                when = (
                    f"{who or '有人'}最近跟你说话是 "
                    + ("刚刚" if minutes < 1 else f"{minutes} 分钟前" if minutes < 60 else f"{minutes // 60} 小时前")
                )
            lines.append(f"- {self.session_label(session_id, state)}：{when}")
        if not lines:
            return ""
        # 用户 m30450 第 2 条：私聊**没配过的人**也可以（拼一个会话 id 直接发），
        # 所以名单不再是"全部地方"。这里要如实说清能力边界：认识的人能私聊，
        # 不认识的人私聊了也发不出去（那种情况会在原会话说一句）。
        people = self._dm_people_line(state)
        here_label = self.session_label(here, state)
        home_label = self.session_label(home, state)
        where = f"你现在在【{here_label}】里说话。\n"
        if here != home:
            # 两个标签不同才说这一句：一样的时候再说一遍只是啰嗦。
            where += f"（你的位置、心情和记忆都记在【{home_label}】里。）\n"
        # 多会话时补一句"这一条是从哪儿来的"：只有这一条确实不是从主页会话来的
        # 才写（免得私聊里说完"你现在在私聊"又重复一遍）。判断用会话 id，
        # 标签只负责显示。只加一行，
        # 「你在别处同时听到的」那 12 行（chat_elsewhere_lines）不动。
        came_from = self.reply_place(state, here)
        if came_from and here != home:
            where += f"（这一条是从【{came_from}】过来的）\n"
        return (
            "# 你能说话的地方\n"
            + where
            + "\n".join(lines)
            + people
            + "\n这些都是你，只是说话的地方不同。除了回别人的话（在哪儿被问就在哪儿答），"
            "你想主动说什么就说给谁；下面的时间只是给你参考，怎么挑由你自己决定。"
            "**位置、心情、日程、记忆、你和每个人的关系只有一份**，换个地方说话不会变成另一个你。"
            "同一件事可以一次给两处各写一句（比如群里应付一句、私聊里再吐槽一句）——"
            "把两条 say 分别写上 send_to 就行。\n"
            "**私聊一个不在上面名单里的人也是可以的**：通讯录里有过往来的人，"
            "在 say 的 send_to 里写他的名字或号码，系统会替你拼出跟他的私聊。"
            "发不出去（没加好友、平台不让陌生人私聊）的时候，**那句话根本到不了他那儿**："
            "系统只会悄悄告诉你一声「刚才那话没送到」，说不说、怎么说由你自己决定，"
            "不会替你补一句——所以答应别人私聊之前，"
            "先确认那人真在通讯录里；不在就别答应，用你自己的口气说明白。"
        )

    def _dm_people_line(self, state: WorldState) -> str:
        """"能私聊的人"那一行（用户 m30450：别让她以为名单就是全部）。"""

        if not self.dm_enabled():
            return ""
        try:
            people = self.known_people(state.session_id, limit=12)
        except Exception:
            return ""
        if not people:
            return ""
        names = "、".join(f"{row['name']}（{row['user_id']}）" for row in people)
        return f"\n通讯录里有过往来、可以直接私聊的人：{names}"

    def session_directory_static(self, state: WorldState) -> str:
        """系统前缀用的「你能说话的地方」静态部分（无当前会话与 N 分钟前动态时间）。"""

        group = self.group_of(state.session_id)
        if group is None:
            return ""
        members = [str(item) for item in (group.sessions or [])] if group else [
            str(state.session_id)
        ]
        if not members:
            members = [str(state.session_id)]
        lines: list[str] = []
        for session_id in members:
            if not self.is_enabled(session_id):
                continue
            lines.append(f"- {self.session_label(session_id, state)}")
        if not lines:
            return ""
        return (
            "# 你能说话的地方\n"
            + "\n".join(lines)
            + "\n这些都是你，只是说话的地方不同。除了回别人的话（在哪儿被问就在哪儿答），"
            "你想主动说什么就说给谁；各会话近期活动与通讯录见下方现场「当前会话与联络情况」，怎么挑由你自己决定。"
            "**位置、心情、日程、记忆、你和每个人的关系只有一份**，换个地方说话不会变成另一个你。"
            "同一件事可以一次给两处各写一句（比如群里应付一句、私聊里再吐槽一句）——"
            "把两条 say 分别写上 send_to 就行。\n"
            "**私聊一个不在上面名单里的人也是可以的**：通讯录里有过往来的人，"
            "在 say 的 send_to 里写他的名字或号码，系统会替你拼出跟他的私聊。"
            "发不出去（没加好友、平台不让陌生人私聊）的时候，**那句话根本到不了他那儿**："
            "系统只会悄悄告诉你一声「刚才那话没送到」，说不说、怎么说由你自己决定，"
            "不会替你补一句——所以答应别人私聊之前，"
            "先确认那人真在通讯录里；不在就别答应，用你自己的口气说明白。"
        )

    def session_directory_runtime(self, state: WorldState, current: str = "") -> str:
        """user 现场块用的会话动态部分：当前说话位置、各会话 N 分钟前活跃与通讯录。"""

        here = str(current or state.session_id or "")
        home = str(state.session_id or "")
        group = self.group_of(state.session_id)
        if group is None:
            return ""
        members = [str(item) for item in (group.sessions or [])] if group else [
            str(state.session_id)
        ]
        if not members:
            members = [str(state.session_id)]
        now = self._now()
        activity = dict(getattr(state, "session_activity", None) or {})
        lines: list[str] = []
        for session_id in members:
            if not self.is_enabled(session_id):
                continue
            info = activity.get(session_id) or {}
            at = float(info.get("at") or 0.0)
            who = " ".join(str(info.get("user_name") or "").split())[:12]
            if at <= 0:
                when = "还没有人跟你说过话"
            else:
                minutes = max(0, int((now - at) // 60))
                when = (
                    f"{who or '有人'}最近跟你说话是 "
                    + ("刚刚" if minutes < 1 else f"{minutes} 分钟前" if minutes < 60 else f"{minutes // 60} 小时前")
                )
            lines.append(f"- {self.session_label(session_id, state)}：{when}")
        if not lines:
            return ""
        people = self._dm_people_line(state)
        here_label = self.session_label(here, state)
        home_label = self.session_label(home, state)
        where = f"你现在在【{here_label}】里说话。\n"
        if here != home:
            where += f"（你的位置、心情和记忆都记在【{home_label}】里。）\n"
        came_from = self.reply_place(state, here)
        if came_from and here != home:
            where += f"（这一条是从【{came_from}】过来的）\n"
        return "# 当前会话与联络情况\n" + where + "\n".join(lines) + people

    def resolve_send_to(
        self, state: WorldState, value: Any, *, fallback: str, here: str = ""
    ) -> str:
        """把她写的落点（会话 id / 群号 / 昵称 / 备注 / 通讯录里的人）对上真正的会话。

        用户 m30450 第 2 条：**没私聊过的好友也算落点**。以前这里只在会话组
        已配好的成员里找，于是"去私聊一个新朋友"永远解析不出来——提示词里那句
        "名单就是你能说话的全部地方"就是这么来的。现在多找两类：

        * 通讯录里有往来的人 → 拼出（或复用）跟他的私聊会话 id；
        * 直接写成 ``xxx:FriendMessage:12345`` 的完整会话 id。

        拼出来的私聊**可能没配过**（``is_enabled`` 假），所以发送那一步会走
        ad-hoc 分支，失败时记成她下一轮的一次性旁白（:meth:`_note_failed_dm`）。

        ``here``：**这一轮她实际在说话的那个会话**（``outcome.home()``）。留空时
        退回 ``state.session_id``。这个区分是真机 bug（2026-10-28）：她的状态住在
        组的主页会话（本机是私聊）里，群里的回合 ``state.session_id`` 仍然是私聊，
        于是下面第 ③ 步「只有当下的对话发生在群里，才按群成员认落点」直接判成
        "现在在私聊"，把 ``群 236074560「…」`` 这种她自己抄的落点全判成不存在——
        一条想说给群的话被丢掉，日志写"那儿不在她能说话的地方里"，而那个群其实
        就在她的会话组里。
        """

        text = " ".join(str(value or "").split()).strip()
        if not text:
            return fallback
        if text.lower() in ("owner", "master") or text in ("主人", "私聊主人", "给主人", "找主人"):
            owner_fn = getattr(self, "owner_user_id", None)
            owner_uid = str(owner_fn() or "").strip() if callable(owner_fn) else ""
            if owner_uid:
                dm = self.dm_session_id(owner_uid, session_id=here or state.session_id)
                if dm:
                    return dm
        # ① 完整会话 id（"Nickname:FriendMessage:123"）：最明确的说法，先认它
        if ":" in text and "message:" in text.lower():
            candidate = text.split()[0]
            if self.session_ref_matches(candidate, text):
                self._adopt_private_target(candidate, state, here)
                return candidate
        # ①.5 她可能只抄了会话号那一截（"webchat!astrbot!vwgroup"），没带类型段：
        # 先在已启用的会话里按"会话 id 的任一写法"认一遍，认到唯一一个就它。
        # 不先认这一下，这种写法会掉进下面"按人名找"分支——真机上一次
        # "去群里说晚安"因此对上了姓"astrbot"的通讯录条目（2026-10-22，用户 m14293）。
        #
        # 纯号码先说"人"（用户 m00001 需求 D）：号码和某个群号撞上时，先把这句话
        # 当成"跟这个人私聊"，群只是兜底——不然一句私聊会被同号群截走。
        numeric = text.isdigit()
        if numeric:
            handled, person_target = self._resolve_person_target(state, text, here=here)
            if handled:
                return person_target or fallback
        if "!" in text or ":" in text:
            id_hits = [
                str(session_id)
                for session_id in self.enabled_session_ids()
                if self.session_ref_matches(str(session_id), text)
            ]
            if len(set(id_hits)) == 1:
                return id_hits[0]
        # ② 通讯录里的人：**排在群前面**。"私聊一下 yuki" 里出现的是人；
        #    以前先匹群成员，号码刚好撞上某个群时就会把话发到群里（2026-10-20 实机）。
        if not numeric:
            handled, person_target = self._resolve_person_target(state, text, here=here)
            if handled:
                return person_target or fallback
        # ②.5 明说了"私聊/单独/悄悄"却没认到人：**不许**再往下走群成员兜底。
        # 用户 m10819 实机：`send_to: "私聊 2692047521"` 认不出人 → ③ 拿
        # 当前群当 fallback，一句私话直接发进群里。宁可这句不说（返回空，
        # 调用方 `_speech_target` 会记一条"落点没对上"），也不能发错人。
        if _PRIVATE_INTENT_RE.search(str(value or "")):
            # 还是先把「私聊 <号码>」这种**已配好的私聊会话**认出来：号码对上的是
            # 会话而不是人时，上面那两步都不认（通讯录里没这个人），可这句话本身
            # 是完全能实现的。只在私聊里找，绝不接受群。
            private_hits = [
                str(session_id)
                for session_id in self.enabled_session_ids()
                if not self.chat_is_group(str(session_id))
                and self.session_ref_matches(str(session_id), text)
            ]
            if len(set(private_hits)) == 1:
                self._adopt_private_target(private_hits[0], state, here)
                return private_hits[0]
            self._log(
                "warning",
                f"[virtual_world] 落点「{text}」说了要私聊，但没认出是谁，这句没说",
            )
            return ""
        # ③ 会话组成员（群 / 已配好的私聊）：名字、备注、群名。
        #    只有"人就在群里"才走（用户 m00001 需求 C）：私聊里没有"当着大家说"这回事，
        #    拿群成员兜底只会把一句私下的话发进群。未登记的落点也先按 umo 判一下类型，
        #    别把 ad-hoc 私聊当成群（chat_is_group 对没配置的会话默认 True）。
        # 只要**这一轮的会话**或者**她的状态所在的会话**里有一个是群，就按群成员
        # 认落点：状态住在组的主页（可能是私聊），而这一轮常在另一个群/私聊里说话，
        # 两边都要看——只看状态会把"私聊里答应去群里说一句"判掉（2026-10-28 回归）。
        places = [
            str(item) for item in (here, state.session_id) if str(item or "").strip()
        ]
        # 她当面说「去群里说」时，那个群不一定是这一轮所在的群：可能整个组里只有
        # 私聊在说话，群只是同组的另一个成员（2026-10-29 实机：私聊里让她去
        # 「236074560」喊人，日志写"那儿不在她能说话的地方里"，可那个群明明在她的
        # 会话组里）。所以"能说话的地方"要按**会话组**算，而不是只看这一轮的会话。
        group_places: list[str] = []
        for place in places:
            if self.chat_is_group(place) and self.umo_kind(place) != "私聊":
                group_places.append(place)
        # 同组的其它群只按**这一轮说话的会话**算：没传 ``here`` 时保持老规矩
        # （不许凭一个号码把私聊里的话发进群），避免落点被组里的群悄悄截走。
        for sibling in self.member_sessions(here) if here else []:
            if (
                self.chat_is_group(sibling)
                and self.umo_kind(sibling) != "私聊"
                and sibling not in group_places
            ):
                group_places.append(sibling)
        if not group_places:
            return fallback
        for group_place in group_places:
            group = self.group_of(group_place)
            members = (
                [str(item) for item in (group.sessions or [])]
                if group
                else [group_place]
            )
            for session_id in members:
                if not self.is_enabled(session_id):
                    continue
                if self.session_ref_matches(session_id, text):
                    return str(session_id)
        return fallback

    def _shared_group(self, target: str, place: str) -> str:
        """``target`` 这个私聊 umo 与 ``place`` 这个会话的**共同群**群号（没有就空）。

        平台必须一致：把 A 平台的群号塞给 B 平台的私聊 umo，发出去的不是错人就是
        被风控丢掉，比"发不出去"更难查。
        """

        target_platform = str(target or "").split(":", 1)[0].strip().lower()
        place_platform = str(place or "").split(":", 1)[0].strip().lower()
        if not target_platform or target_platform != place_platform:
            return ""
        return str(self.group_hint(place) or "")

    def _adopt_private_target(self, session_id: str, state: WorldState, here: str = "") -> None:
        """她直接写了一个私聊 umo 时，补上"人在哪个群"（群临时会话要用）。

        模型/她自己常常直接写全 ``mika:FriendMessage:997017474``：这条 umo 不在
        会话表里、也不经过"认人"那一步，于是 ``_person_hints`` 里没有群号 →
        ``unreachable_reason`` 判成"没加好友、也没有共同群"，可这一轮她明明就在
        那个共同群里说话（2026-10-28 实机）。这里把这一轮的群号记上。
        """

        target = str(session_id or "").strip()
        if not target or self.umo_kind(target) != "私聊":
            return
        hint = self._person_hints.get(target) or {}
        if str(hint.get("group_id") or "").strip():
            return
        place = str(here or "") or str(getattr(state, "session_id", "") or "")
        group_id = self._shared_group(target, place)
        uid = str(target).split(":")[-1]
        groups = self.common_groups(place, uid) if place else []
        if not group_id and not groups:
            return
        self._remember_person_hint(
            target, user_id=uid, group_id=group_id, groups=groups
        )

    def _resolve_person_target(
        self, state: WorldState, text: str, *, here: str = ""
    ) -> tuple[bool, str]:
        """②：通讯录里认到人 → ``(True, 私聊 umo)``；认不到 → ``(False, "")``。

        并列认不清时返回 ``(True, "")``——"别赌"，留在原地（调用方用 fallback），
        别再往下走群成员匹配，否则一句私聊会落进群里。
        """

        place = str(here or "") or str(getattr(state, "session_id", "") or "")
        match, ties = self._match_person(state, text, here=place)
        if match is None or not self.dm_enabled():
            return False, ""
        if ties:
            self._log(
                "warning",
                f"[virtual_world] 落点「{text}」对上了不止一个人（"
                + "、".join(sorted({str(item.get("name") or item.get("user_id")) for item in ties}))
                + "），这次不发",
            )
            return True, ""
        group_id = str(match.get("group_id") or "").strip()
        if group_id and str(match["session_id"]).split(":", 1)[0] != str(place).split(":", 1)[0]:
            group_id = ""
            # 通讯录是按"状态所在会话"算群号的：状态住在组主页（本机是私聊）时那行
            # 的 group_id 恒为空 → 群临时会话这条路永远走不到（2026-10-28 实机：
            # 她在群里说要私聊某个人，被判成"没加好友也没有共同群"）。这一轮在哪
            # 儿说话，就以那儿的群号为共同群。
            group_id = self._shared_group(str(match["session_id"]), place)
        self._remember_person_hint(
            str(match["session_id"]),
            user_id=str(match.get("user_id") or ""),
            group_id=group_id,
        )
        return True, str(match["session_id"])

    def _match_person(
        self, state: WorldState, text: str, *, here: str = ""
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """在通讯录里找这句话说的是谁（名字/备注/号码，容忍空格与符号）。

        返回 ``(命中的人, 并列命中的人)``：并列非空表示"不止一个人对得上"，
        调用方应该放弃（宁可留在原会话，也别把私聊发给另一个人）。
        """

        lowered = " ".join(str(text or "").split()).lower()
        squashed = _squash_name(lowered)
        if not lowered:
            return None, []
        best: dict[str, Any] | None = None
        best_score = 0
        ties: list[dict[str, Any]] = []
        for person in self.known_people(here or state.session_id):
            uid = str(person.get("user_id") or "")
            # 名字有好几个：现在的、改过的（``aliases``）、号码本身（2026-10-22）
            names = [str(person.get("name") or "")]
            names.extend(str(item or "") for item in (person.get("aliases") or ()))
            score = 0
            if lowered == uid:
                score = 100
            elif uid and _MENTION_NUMBER_RE.search(lowered) and uid in _MENTION_NUMBER_RE.findall(lowered):
                # 号码和"私聊/单独"这类词混在一句里（用户 m10819 实机：
                # `send_to: "私聊 2692047521"` 认不出人，就掉到群成员兜底，
                # 一句私话发进了群）。号码单独成词、且就是这个人，按人认。
                score = 95
            else:
                for name in names:
                    plain = name.lower().strip()
                    folded = _squash_name(name)
                    if not plain:
                        continue
                    if lowered == plain:
                        score = max(score, 90)
                    elif len(plain) >= 2 and plain in lowered:
                        score = max(score, 80)
                    elif len(squashed) >= 2 and squashed == folded:
                        score = max(score, 75)
                    elif (
                        len(squashed) >= 3
                        and len(folded) >= 3
                        and (squashed in folded or folded in squashed)
                    ):
                        score = max(score, 60)
            if not score:
                continue
            if score > best_score:
                best, best_score, ties = person, score, []
            elif score == best_score and best is not None:
                if str(best.get("user_id")) != uid:
                    ties.append(person)
        if best is None:
            return None, []
        return best, ties

    def group_hint(self, session_id: str) -> str:
        """这个会话所属的群号（拿不到就空串）。

        画像按"组代表会话"存，所以先看**画像的 key**；但群会话映射到代表会话
        （通常是一个私聊）以后 key 里就没有群号了（2026-10-22 修：在群里让她去私聊
        一个没加好友的人，群号一直是空的，临时会话那条路永远走不到）。因此先认
        ``session_id`` 自己的 ``platform:GroupMessage:12345``，认不出再看 key。
        别的平台（webchat 之类）宁可返回空：宁可退回普通私聊，也不要拿错数字去发
        临时会话。
        """

        def parts_of(candidate: str) -> tuple[str, str]:
            pieces = str(candidate or "").split(":")
            platform = pieces[0].strip().lower() if pieces else ""
            group = pieces[-1].strip() if len(pieces) >= 3 else ""
            if not group.isdigit() or "group" not in pieces[1].lower():
                group = ""
            return platform, group

        key = self._profile_key(session_id)
        profile_platform, profile_group = parts_of(key)
        session_platform, session_group = parts_of(session_id)
        if key and profile_platform and session_platform and profile_platform != session_platform:
            # 画像是在别的平台（webchat）的群里建的：拿这个平台的群号去发临时会话
            # 会发给错的人，宁可退回普通私聊（2026-10-22）
            return ""
        if profile_group and (not session_platform or profile_platform == session_platform):
            return profile_group
        return session_group

    def _prime_person_hint(self, session_id: str, target: str) -> None:
        """发出去之前，把"这个私聊是谁、在哪些共同群"补给 messenger。

        2026-10-29 实机：`mika:FriendMessage:997017474` 走到发送端时 messenger 手里
        一没 QQ 号二没群号，于是 `_temp_session_call()` 直接返回 None，"从共同群发
        临时会话"这条路根本没被尝试，最后只剩一次普通私聊、被平台静默丢掉。
        群的证据其实在人物档案里（那个号在群里说过话），所以这里用 `common_groups`
        补齐；补不到就保持原样，不影响普通私聊。
        """

        text = str(target or "")
        if "FriendMessage" not in text:
            return
        uid = text.rsplit(":", 1)[-1].strip()
        if not uid.isdigit():
            return
        groups: list[str] = []
        try:
            groups = [str(item) for item in (self.common_groups(session_id, uid) or []) if item]
        except Exception as exc:  # noqa: BLE001 - 查不到就按没有共同群处理
            self._log("debug", f"共同群没查到：{exc}")
            return
        if not groups:
            return
        known = list((self._person_hints.get(text) or {}).get("groups") or [])
        merged = list(dict.fromkeys([*known, *groups]))
        self._remember_person_hint(text, user_id=uid, groups=merged)

    def _profile_key(self, session_id: str) -> str:
        """画像存在哪个 key 下（拿不到就当原样）。"""

        try:
            return str(self.profiles.group_key(session_id) or "")
        except Exception:
            return ""

    def _remember_person_hint(
        self,
        session_id: str,
        *,
        user_id: Any = "",
        group_id: Any = "",
        groups: Any = None,
    ) -> None:
        """记住"这个私聊会话是哪个人、在哪个群见过他"（发给 messenger 用）。"""

        target = str(session_id or "").strip()
        uid = str(user_id or "").strip()
        if not target or not uid:
            return
        gid = str(group_id or "").strip()
        candidates: list[str] = []
        for item in list(groups or ()):
            text = str(item or "").strip()
            if text and text not in candidates:
                candidates.append(text)
        if gid and gid not in candidates:
            candidates.insert(0, gid)
        hint = {"user_id": uid}
        if gid:
            hint["group_id"] = gid
        if candidates:
            hint["groups"] = candidates
        self._person_hints[target] = hint
        note = getattr(self.messenger, "note_person_hint", None)
        if callable(note):
            try:
                note(target, user_id=uid, group_id=gid, groups=candidates)
            except Exception as exc:
                self._log("debug", f"私聊落点提示没记上：{exc}")

    def dm_enabled(self) -> bool:
        """能不能主动私聊"没配过的地方"（用户 m30450：默认能，配错了会在原会话说一声）。"""

        config = getattr(self.world, "profile", None)
        return bool(getattr(config, "dm_send_enabled", True))

    def unreachable_reason(self, target: str) -> str:
        """这个落点是不是"根本发不出去"——没加好友、也没有共同群。

        线上那回：``say`` 的 send_to 指到一个人，拼出 ad-hoc 私聊 umo
        ``snowluma:FriendMessage:997017474``，它没登记在 sessions.json，也没有共同群，
        QQ 那边静默丢掉，时间线却照常写成"发过了"。这里提前判掉，把原因交给上层写进补话。
        有 group_id 的不算——群临时会话还发得出去。
        """

        session_id = str(target or "")
        if not session_id or self.session_config(session_id) is not None:
            return ""
        if self.umo_kind(session_id) != "私聊":
            return ""
        for hint in (self._person_hints.get(session_id) or {}, self._messenger_hint(session_id)):
            if str(hint.get("group_id") or "").strip():
                return ""
            if list(hint.get("groups") or ()):
                return ""
        # 2026-10-29 实机定因：她私聊 `yuki` 那次的提示里根本没有 groups——因为
        # 这条 umo 是在私聊里解析出来的，而"共同群"的证据一直躺在人物档案里
        # （Yuki 天天在那个群里说话）。只看内存提示就断言"没有共同群"，等于把
        # 通讯录里明明白白的关系丢掉。这里补一问：档案里记过的群也算共同群。
        uid = session_id.split(":")[-1].strip()
        if uid:
            try:
                if self.common_groups(session_id, uid):
                    return ""
            except Exception:  # noqa: BLE001 - 查档案失败不该把这一句判死
                pass
        return "没加好友、也没有共同群，发不过去"

    def _can_try_anyway(self, target: str) -> bool:
        """判成"发不出去"之后，还值不值得真去试一次。

        用户 2026-10-29：她私聊 `yuki` 时日志写"没加好友、也没有共同群"，可那是个
        真实存在过的私聊会话。区别在于——**问不到**好友名单，不等于不是好友。
        这里只在"确实有证据发不出去"时才拦：有 user_id 提示、且平台那边连尝试
        都做不到（没有 send_text 能力）才不试。其余交给发送端拿真回执。
        """

        messenger = self.messenger
        if getattr(messenger, "send_text", None) is None:
            return False
        hint = self._messenger_hint(target) or (self._person_hints.get(target) or {})
        return bool(str(hint.get("user_id") or "").strip()) or not hint

    def _messenger_hint(self, session_id: str) -> dict[str, Any]:
        """messenger 那边记的落点提示（``{user_id, group_id?, groups?}``）。"""

        lookup = getattr(self.messenger, "person_hint", None)
        if not callable(lookup):
            return {}
        try:
            value = lookup(session_id)
        except Exception:
            return {}
        return value if isinstance(value, dict) else {}

    def _miss_target_names(self, targets: Any, state: Any = None) -> str:
        """投递失败的那几个落点怎么称呼（名字优先，没名字就说号码，实在没有才「那边」）。"""

        names: list[str] = []
        for target in list(targets or []):
            session_id = str(target or "")
            if not session_id:
                continue
            name = ""
            try:
                name = " ".join(str(self.session_display_name(session_id, state) or "").split())
            except Exception:
                name = ""
            if not name:
                # 没登记也没备注的 ad-hoc 私聊（线上那回的 ``…:FriendMessage:997017474``）：
                # 至少把号码说出来，别让时间线里只剩"那边"（用户 m00001）。
                tail = session_id.split(":")[-1].strip()
                name = tail if tail and tail != session_id else ""
            names.append(name or "那边")
        return "、".join(dict.fromkeys(names)) or "那边"

    def delivery_failed_note(
        self, targets: Any, *, state: Any = None, reason: str = ""
    ) -> str:
        """投递失败时那句「话没发出去」的老文案（只内部用，不再直接发出去）。

        口径保留"刚才想跟 X 单独说两句……没发出去"，后面接**真实原因**；
        不知道具体原因时才退回"那边现在发不出去"。

        用户 m00001 之后，这句不再当消息发——它太像系统回执。给她看的是
        :meth:`delivery_miss_hint` 那句旁白；这里只留给事件记录 / 排查时对文案。
        """

        who = self._miss_target_names(targets, state)
        why = " ".join(str(reason or "").split()) or "那边现在发不出去"
        line = f"刚才想跟{who}单独说两句，话没发出去（{why}）。"
        if len(line) > 120:
            line = line[:118] + "…"
        return line

    def _spoken_reason(self, reason: str) -> str:
        """把「没加好友、也没有共同群，发不过去」收成口语片段「没加好友，也没有共同群」。"""

        why = " ".join(str(reason or "").split())
        for tail in ("，发不过去", ",发不过去", "发不过去"):
            if why.endswith(tail):
                why = why[: -len(tail)]
        why = why.strip().strip("，,。；;、").replace("、", "，")
        # 平台的原始说法可能很长（适配器报错），旁白里留前 60 字就够
        why = why[:60]
        return why or "没加好友，也没有共同群"

    def delivery_miss_hint(
        self, targets: Any, *, state: Any = None, reason: str = ""
    ) -> str:
        """投递失败改成**给她看的处境说明**，不是让她照抄的回执（用户 m00001）。

        「刚才想跟 997017474 单独说两句，话没发出去（没加好友、也没有共同群，
        发不过去）。」——用户截图说这句太像系统自动回执。改成旁白：说清发生了什么，
        提不提、怎么说由她自己决定。下一轮回复由 :meth:`_take_delivery_miss_note`
        注入一次就清。
        """

        who = self._miss_target_names(targets, state)
        return (
            f"你刚才想单独跟 {who} 说一句，没发出去——{self._spoken_reason(reason)}。"
            "想不想提，你自己决定。"
        )

    async def note_delivery_miss(self, session_id: str, hint: str) -> bool:
        """把「刚才那句话没送到」记成她下一轮的一次性旁白（注入即清，见 ``_take_delivery_miss_note``）。"""

        text = " ".join(str(hint or "").split())
        if not str(session_id or "") or not text:
            return False
        async with self.session_state(session_id) as state:
            state.delivery_miss_note = text
            state.delivery_miss_at = self._now()
        return True

    def _take_delivery_miss_note(self, state: Any) -> str:
        """取走那条旁白：**只出现一次**，超过 ``DELIVERY_MISS_TTL`` 没用到就丢掉。"""

        note = str(getattr(state, "delivery_miss_note", "") or "").strip()
        if not note:
            return ""
        at = float(getattr(state, "delivery_miss_at", 0.0) or 0.0)
        # 取走即清：不管这次用不用，都不能留到下一轮（同一件事说两遍最像机器人）
        state.delivery_miss_note = ""
        state.delivery_miss_at = 0.0
        if at and self._now() - at > DELIVERY_MISS_TTL:
            return ""
        return note

    async def dm_quota_left(self, now: float = 0.0) -> int:
        """最近 24 小时还能主动私聊几个"没配过的地方"（用户 m30450）。

        配的是 ``world.profile.dm_daily_max``（默认 3，0 = 一次都不许）。用滚动
        24 小时而不是"今天"：世界时钟会被压缩，墙上时间的"一天"才是用户体感。
        """

        try:
            limit = int(getattr(self.world.profile, "dm_daily_max", 3) or 0)
        except Exception:
            limit = 3
        if limit <= 0:
            return 0
        stamp = float(now or self._now())
        try:
            used = await self.db.call(
                "count_events_since", event_type="dm_send", since=stamp - 86400.0
            )
        except Exception as exc:
            self._log("debug", f"私聊配额数不出来，按没发过算：{exc}")
            used = 0
        return max(0, limit - int(used or 0))

    async def _record_dm_send(self, state: WorldState, target: str, *, count: int = 1) -> None:
        """记一条"主动私聊真的发出去了"（配额的唯一凭据，见 :meth:`dm_quota_left`）。"""

        await self._log_event(
            state,
            "dm_send",
            {"target": str(target), "count": int(count or 1)},
            target=str(target),
        )

    def dm_session_id(
        self, user_id: Any, *, template: str = "", session_id: str = ""
    ) -> str:
        """按当前平台的写法拼出"跟某个人的私聊"会话 id（用户 m30450 第 2 条）。

        以前她只能对"会话组里已经配好的"地方说话——没私聊过的好友永远是黑区。
        这里用平台前缀 + 对方的 user_id 直接拼：``mika:FriendMessage:<user_id>``。
        拼出来的会话**不在配置里**（``is_enabled`` 为假），所以发送走 ad-hoc 那条
        路：成不成都试一次，失败会记成她下一轮的一次性旁白（见 :meth:`_note_failed_dm`）。

        ``template`` 可以覆盖拼法（例如某些平台是 ``PrivateMessage``）。
        **平台取"当前说话的地方"**（2026-10-22 修）：以前取第一个已配置会话的前缀，
        同时挂了 webchat 和 QQ 时，在 QQ 群里想私聊谁也会拼成 ``webchat:…``，永远发不出去。
        """

        uid = str(user_id or "").strip()
        if not uid:
            return ""
        shape = " ".join(str(template or "").split())
        if not shape:
            # 没显式传就用世界配置里的模板（页面「私聊」卡可改）
            try:
                shape = " ".join(str(self.world.profile.dm_session_template or "").split())
            except Exception:
                shape = ""
        if "{user}" in shape or "{user_id}" in shape:
            return shape.replace("{user_id}", uid).replace("{user}", uid)
        platform = str(session_id or "").split(":", 1)[0].strip()
        if not platform or platform == str(session_id or ""):
            platform = ""
            for enabled in self.enabled_session_ids() or ():
                platform = str(enabled).split(":", 1)[0]
                if platform:
                    break
        platform = platform or "aiocqhttp"
        return f"{platform}:FriendMessage:{uid}"

    def common_groups(self, session_id: str, user_id: Any) -> list[str]:
        """她跟这个人在哪些群里出现过（群会话 id，最近的在前；没有就空）。

        群临时会话只能"从某个共同群"发起；群主把临时会话关掉时这条路会失败，
        所以要备着别的群（用户 2026-10-28）。来源：画像按 (群, 用户) 存，他每在一个群
        说过话就有一行 ``cards``——那些 session 就是共同群。
        """

        uid = str(user_id or "")
        if not uid:
            return []
        platform = str(session_id or "").split(":", 1)[0].strip().lower()
        ordered: list[str] = []
        try:
            cards = self.profiles.cards_across_groups(uid) or {}
        except Exception:
            cards = {}
        # 群临时会话的 ``group_id`` 只要群号（不是会话 umo）：两处来源都要拆出数字
        for raw in [session_id, *cards]:
            text = str(raw or "")
            pieces = text.split(":")
            if len(pieces) < 3 or "group" not in pieces[1].lower():
                continue
            if platform and pieces[0].strip().lower() != platform:
                continue
            gid = pieces[-1].strip()
            if gid and gid not in ordered:
                ordered.append(gid)
        return ordered[:6]

    def known_people(self, session_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """她说得上话的人（通讯录）：``[{user_id, name, session_id}]``。

        只取"有过往来"的画像。**名字的字段名要对**（2026-10-22 用户报障）：画像里
        存的是 ``qq_name`` / ``names``（见 :meth:`ProfileStore.touch`）和这个群的
        ``cards``；以前这里读 ``card/nickname/name`` 三个不存在的键，通讯录里每个人
        都是一串号码——她看到名字想私聊，落点解析不出来，那句话就被丢掉，用户看到的
        是"她根本没去私聊"。``aliases`` 留给匹配（改过名的人也得认得出）。
        """

        rows: list[dict[str, Any]] = []
        try:
            people = self.profiles.list_people(session_id, limit=limit)
        except Exception:
            return []
        template = str(getattr(self.world.profile, "dm_session_template", "") or "")
        for row in people or ():
            item = dict(row or {})
            uid = str(item.get("user_id") or "").strip()
            if not uid:
                continue
            # 画像行是 ``{user_id, payload: {...}}``（db._profile_row），名字都在 payload 里；
            # 单元测试给的是扁平字典。两处都读，别只认一种（2026-10-22）。
            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            views = [item, payload]

            def pick(key: str) -> Any:
                for view in views:
                    value = view.get(key)
                    if value:
                        return value
                return None

            cards = pick("cards") or {}
            name = ""
            if isinstance(cards, dict):
                name = " ".join(str(cards.get(str(session_id)) or "").split())
            aliases: list[str] = []
            for raw in list(pick("names") or ())[-8:]:
                text = " ".join(str(raw or "").split())
                if text and text not in aliases:
                    aliases.append(text)
            for key in ("qq_name", "nickname", "card", "name"):
                text = " ".join(str(pick(key) or "").split())
                if text and text not in aliases:
                    aliases.append(text)
            if not name and aliases:
                name = aliases[0]
            # 先试着找"已经配好的私聊"，找不到再按平台拼
            existing = next(
                (
                    sid
                    for sid in self.enabled_session_ids()
                    if str(sid).split(":")[-1] == uid
                    and str(sid).split(":")[1:2] in (["FriendMessage"], ["PrivateMessage"])
                ),
                "",
            )
            rows.append(
                {
                    "user_id": uid,
                    "name": name[:20] or uid,
                    "aliases": aliases,
                    "session_id": existing
                    or self.dm_session_id(uid, template=template, session_id=session_id),
                    # 群临时会话要"人在哪个群"：先给当前会话的群号（最快），
                    # 再把**他出现过的其他群**按最近顺序带上——用户在群临时会话被
                    # 群主关掉时，要能换一个共同群再试。
                    "group_id": self.group_hint(session_id),
                    "groups": self.common_groups(session_id, uid),
                }
            )
        return rows

    def session_ref_matches(self, session_id: str, text: str) -> bool:
        """她写的一串字能不能指到这个会话（会话 id / 号码 / 备注 / 群名）。"""

        lowered = " ".join(str(text or "").split()).lower()
        if not lowered:
            return False
        number = str(session_id).split(":")[-1]
        names = [self.session_note(session_id), self.session_group_name(session_id)]
        # 纯号码只认**相等**（用户 m00001 需求 C）：以前用子串包含，"997017474" in
        # "1997017474" 会把一个八竿子打不着的会话认成落点——号码是身份，不是关键词。
        exact_only = lowered.isdigit()
        for candidate in [session_id, number, *names]:
            if not candidate:
                continue
            ref = str(candidate).lower()
            if ref == lowered or (not exact_only and ref in lowered):
                return True
        return False

    def resolve_session_refs(
        self, values: Any, *, session_id: str = ""
    ) -> list[str]:
        """把一组"落点"说法换成会话 id / 会话组 id（日程用）。"""

        refs = [str(session_id)] if session_id else list(self.enabled_session_ids())
        picked: list[str] = []
        for raw_value in list(values or []):
            text = " ".join(str(raw_value or "").split())
            if not text:
                continue
            if self.group_by_id(text) is not None:
                if text not in picked:
                    picked.append(text)
                continue
            for ref in refs:
                group = self.group_of(ref)
                members = (
                    [str(item) for item in (group.sessions or [])]
                    if group
                    else [str(ref)]
                )
                hit = next(
                    (item for item in members if self.session_ref_matches(item, text)),
                    "",
                )
                if hit and hit not in picked:
                    picked.append(hit)
                if hit:
                    break
        return picked

    def default_node_id(self) -> str:
        return self.world.default_node_id()

    def node(self, node_id: str) -> NodeDef | None:
        return self.world.node_map().get(node_id)
