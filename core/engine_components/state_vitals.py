"""Engine subsystem: state_vitals."""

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


class StateVitalsSubsystem(EngineComponent):
    """Domain subsystem for state_vitals."""

    def lock(self, session_id: str) -> asyncio.Lock:
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock

    def is_busy(self, session_id: str) -> bool:
        """她现在是不是正忙（有人在跑这个会话的动作/检索/模型调用）。

        只看会话锁，**不排队**：编辑器点「推进 tick」时用它做前置判断——
        忙着就直接跳过这一次，免得排队到动作结束后一口气推进好几个 tick。
        """

        # 锁挂在组代表会话上：按成员会话来问也要落到同一把锁
        lock = self._locks.get(self.state_key(session_id))
        if lock is not None and lock.locked():
            return True
        # 慢工具 / 慢模型会把锁让出去（见 state_lock_yielded）：让出去的那段时间锁是空的，
        # 可她还在这件事里——那也算忙（不然「推进 tick」会在她动作做到一半时插进来）。
        return self.action_busy(session_id)

    async def set_chat_summary(
        self, session_id: str, target_session: str, text: str
    ) -> dict[str, Any]:
        """手改一份"更早聊过的"摘要（用户 m11096 第 12 条：可查、也要可改）。

        ``text`` 为空就是删掉这一份——她之后就当这段没聊过。
        """

        state = await self.load_state(session_id, cold_start=False)
        summaries = {
            str(key): dict(info)
            for key, info in dict(state.chat_summaries or {}).items()
            if isinstance(info, dict)
        }
        key = str(target_session or session_id)
        clean = str(text or "").strip()
        if clean:
            summaries[key] = {"text": clean, "at": self._now()}
        else:
            summaries.pop(key, None)
        state.chat_summaries = summaries
        await self.save_state(state)
        self._log("info", f"摘要已改：{self.session_label(key, state)}{'（已清空）' if not clean else ''}")
        return {"ok": True, "session": key, "text": clean, "count": len(summaries)}

    async def load_state(self, session_id: str, *, cold_start: bool = True) -> WorldState:
        # 分过组的会话共用组代表会话的那一份：别的地方按成员会话来读时
        # 也要落到同一份上，不然会读到一份空壳。
        key = self.state_key(session_id)
        payload = await self.db.call("get_state", key)
        if payload is None:
            adopted = await self._adopt_group_state(key)
            if adopted is not None:
                return adopted
            return await self._cold_start(key) if cold_start else self._default_state(key)
        return WorldState.from_payload(payload, key)

    async def _adopt_group_state(self, key: str) -> WorldState | None:
        """刚把几个会话编成一组时，接过她原来那份状态。

        老数据是每个会话各存一份；合成一个她以后只认组代表那一份。
        代表名下还没有状态时，就挑组里"活得最久"的那份接着用，
        免得她一下回到刚出生、位置和数值全清零。
        """

        group = self.group_of(key)
        if group is None:
            return None
        best: WorldState | None = None
        for member in group.sessions or []:
            session_id = str(member)
            if session_id == str(key):
                continue
            try:
                payload = await self.db.call("get_state", session_id)
            except Exception:
                continue
            if payload is None:
                continue
            state = WorldState.from_payload(payload, key)
            if best is None or int(state.world_time) > int(best.world_time):
                best = state
        return best

    def _default_state(self, session_id: str) -> WorldState:
        defaults = self.world.default_state
        session = self.session_config(session_id)
        node_id = (
            session.cold_start_node
            if session and session.cold_start_node in self.world.node_map()
            else self.default_node_id()
        )
        state = WorldState(
            session_id=session_id,
            node_id=node_id,
            mood=defaults.mood,
            energy=defaults.energy,
            loneliness=defaults.loneliness,
            curiosity=defaults.curiosity,
            affect=defaults.affect,
            boredom=defaults.boredom,
            desire=defaults.desire,
            abilities=dict(self.world.abilities.initial),
            node_since=self._now(),
        )
        state.clamp()
        return state

    async def _cold_start(self, session_id: str) -> WorldState:
        """冷启动：生成初始状态与预设记忆。"""

        state = self._default_state(session_id)
        session = self.session_config(session_id)
        mode: ColdStartMode = session.cold_start_mode if session else "awakening"
        if mode == "awakening":
            state.state = STATE_AWAKENING
        elif mode == "silent":
            state.state = STATE_IDLE
        else:
            state.state = STATE_AWAKENING
        state.cold_start_done = False
        state.add_event("cold_start", {"mode": mode, "node": state.node_id})
        await self._seed_preset_memories(state)
        await self.save_state(state)
        return state

    async def _seed_preset_memories(self, state: WorldState) -> None:
        persona_id = ""
        for node in self.world.nodes:
            for preset in node.preset_memories:
                self.memory.remember(
                    session_id=state.session_id,
                    persona_id=persona_id,
                    node_id=node.id,
                    content=preset.content,
                    memory_type=SCENE,
                    emotion=preset.emotion,
                    weight=preset.weight,
                    scope=preset.scope,
                    source="preset",
                )

    @staticmethod
    def _immutable_plan_step(step: dict[str, Any]) -> dict[str, Any]:
        """计划步骤里**由模型决定**的那部分（登记与比对只看这些）。

        以前这里是 ``dict(step)``，把执行过程中我们自己写进去的记账也算进去了：
        ``status``（被拦下的那一步）、选中的 ``session`` / ``send_to``、
        ``locked_targets`` / ``broadcast_targets`` / ``plan_index``。于是**我们自己
        一动它就"对不上"**，:meth:`_register_plan_executions` 抛
        "registered plan execution payload changed"，连带把整轮的存盘掀掉——
        线上表现就是：「自拍」没发出来、被打断的喂鸽子还挂在状态里（用户 m30124）。
        """

        return {
            key: step[key]
            for key in _PLAN_STEP_IDENTITY
            if key in step
        }

    async def _register_plan_executions(self, plan: dict[str, Any] | None) -> None:
        for step in (plan or {}).get('steps', []):
            execution_id = str(step.get('generation_execution_id') or '')
            phase_id = str(step.get('generation_phase_id') or '')
            trusted = execution_id in getattr(self, '_trusted_plan_executions', set())
            if not execution_id or (not phase_id and not trusted):
                continue
            key = f'plan-execution:{execution_id}'
            existing = await self.db.call('kv_get', key)
            payload = self._immutable_plan_step(step)
            if existing is not None:
                if (existing.get('phase_id') != phase_id
                        or self._immutable_plan_step(existing.get('step', {})) != payload):
                    raise ValueError('registered plan execution payload changed')
                continue
            await self.db.call('kv_set', key, {'phase_id': phase_id, 'step': payload,
                'trusted_internal': trusted and not phase_id,
                'config_version': hashlib.sha256(self.world.model_dump_json().encode()).hexdigest()})

    async def save_state(self, state: WorldState) -> None:
        state.updated_at = time.time()
        state.clamp()
        try:
            await self._register_plan_executions(state.current_plan)
        except ValueError as exc:
            # 登记对不上，只该影响"这一步能不能续用生成身份"——那一步在消费时还会
            # 再查一次，对不上就把它挡掉。**不能**让它把整轮的存盘一起掀掉：那样
            # 她刚做的事全丢（状态回到上一版），看起来就是"做了却又没做"。
            self._log("warning", f"计划执行登记对不上，这一次照常保存：{exc}")
        try:
            await self.db.call(
                "save_state", state.session_id, state.to_payload(), state.updated_at
            )
        except Exception as exc:  # noqa: BLE001 - 写失败不许掀掉这一轮（磁盘满事故）
            # 磁盘满 / 只读时 sqlite 会在这里抛。以前没有任何保护：异常一路冒到
            # 消息钩子外面，整轮回复直接没了，用户只看到「她不理我」。
            # 现在只记账 + WARN，状态继续留在内存里给这一轮用；**不交给主人格**
            # （磁盘满不是"该让模型说话"的错误，混进回话只会让她说出莫名其妙的话）。
            self._record_write_failure("save_state:world_state", exc)
            return
        # 落库成功才算一版：让出锁再回来时靠它判断"这中间有没有别人改过"。
        self._state_versions[state.session_id] = (
            self._state_versions.get(state.session_id, 0) + 1
        )
        # 这一轮存盘成功了 = 连续失败链断掉（"连续 ≥3 次"必须是真的连续）
        self.write_health.record_success()

    def _buffer_dropped_chat(self) -> bool:
        """被上限顶掉的群聊要不要先攒着等压缩（"直接丢弃"就没必要留）。"""

        return str(getattr(self.world.context, "chat_overflow", "discard")) == "compress"

    async def _reacquire_state_lock(self, lock: asyncio.Lock) -> None:
        """把让出去的世界状态锁拿回来；自己正在被取消也要先拿回来再往外抛。"""

        waiter = asyncio.ensure_future(lock.acquire())
        cancelled: BaseException | None = None
        while not waiter.done():
            try:
                await asyncio.shield(waiter)
            except asyncio.CancelledError as exc:
                # 取消先记下：锁没回到手里之前不能让它把这一路带走
                cancelled = cancelled or exc
        if waiter.cancelled():
            raise asyncio.CancelledError()
        if waiter.exception() is not None:
            raise waiter.exception()  # type: ignore[misc]
        if cancelled is not None:
            raise cancelled

    @staticmethod
    def _adopt_fresh_state(state: WorldState, fresh: WorldState) -> None:
        """把刚读出来的最新状态并进手里这一份（**对象不换**）。

        为什么不干脆换成新的那份：外面还握着这个对象——动作队列里会拿
        ``state.current_action`` 的引用做 ``is`` 比较，判断"这一步有没有起起来"。
        换对象会让那些判断失效。所以逐字段抄，值一样的连对象都留着（列表、字典这些
        同理：内容没变就不动它，别人手里的引用还指得着）。
        """

        for name in state.__dataclass_fields__:
            if name == "session_id":
                continue
            new = getattr(fresh, name, None)
            if getattr(state, name, None) == new:
                continue
            setattr(state, name, new)

    def action_busy(self, session_id: str) -> bool:
        """有没有人正在跑这个会话的动作（世界时钟那一拍据此让路）。"""

        return int(self._action_in_flight.get(self.state_key(session_id), 0)) > 0

    def request_cancel(self, session_id: str, *, reason: str = "") -> dict[str, Any]:
        """请求取消这个会话正在跑的动作。**不拿锁**，立刻返回。"""

        request = {
            "at": time.time(),
            "monotonic": time.monotonic(),
            "reason": str(reason or "")[:60],
        }
        self._cancel_requests[self.state_key(session_id)] = request
        return request

    def cancel_requested(self, session_id: str) -> dict[str, Any] | None:
        """还没被认领的取消请求（过了保鲜期的当作没有）。"""

        request = self._cancel_requests.get(self.state_key(session_id))
        if not request:
            return None
        if time.monotonic() - float(request.get("monotonic") or 0.0) > CANCEL_REQUEST_TTL_SECONDS:
            return None
        return request

    def cancel_pending(self, session_id: str) -> bool:
        """有没有还没被认领的取消请求（检查点判断用，**不消耗**它）。"""

        return self.cancel_requested(session_id) is not None

    def clear_cancel_request(self, session_id: str) -> None:
        self._cancel_requests.pop(self.state_key(session_id), None)

    def note_new_request(self, session_id: str) -> float:
        """记下"这个会话刚发起了一次新的大模型请求"，返回该时间戳（用户 m09264）。

        触发条件**不是"来了条消息"**：群里有人闲聊、她压根不打算回，那些旧台词
        没必要因此作废——只有当她又**发起了一次新的模型请求**（真的开始生成下一轮），
        上一轮还没发出去的话才算过期。所以这里只在"开始请求模型"的地方调用
        （被动回复生成前、自主/日程/事件这一轮开始时），不在收消息的钩子里调用。

        与 :meth:`request_cancel` 分开是有意的：取消请求是**会被认领掉**的一次性
        信号（谁先读到谁消费），而"什么时候发起的请求"是一个时间事实——它必须一直
        留在表里，让**每一个**出口都能各自判一句"我准备的这句话已经过期了"，不会被
        别的出口抢先消费掉。只写内存、不拿锁、不落库：慢调用握锁的时候也要能立刻记。

        返回的时间戳就是这一轮的起点：同一轮里再判断时自己和自己相等（``>`` 不成立），
        不会把自己这一轮杀掉；只有**之后**才开始的请求会让判断成立。
        """

        key = self.state_key(session_id)
        now = self._now()
        if now > self._request_at.get(key, 0.0):
            self._request_at[key] = now
        return self._request_at[key]

    def new_request_since(self, session_id: str, since: float) -> bool:
        """``since`` 之后这个会话有没有**新发起过模型请求**（= 那一刻准备的那句话过期了没有）。

        注意：单纯收到消息**不算**——她可能压根不打算回（用户 m09264）。
        """

        start = float(since or 0.0)
        if start <= 0:
            # 不知道这一轮什么时候开始的：不敢拿"历史上发起过请求"当过期依据
            return False
        return self._request_at.get(self.state_key(session_id), 0.0) > start

    def _take_cancel(self, state: WorldState) -> str:
        """认领这个会话的取消请求，返回一句原因（没有就返回空串）。

        认领 = 从表里取走：这一轮执行退出时不会留下一条"永远有效"的取消请求，
        否则她后面正常说的话一开口就会被这条旧请求取消掉。
        """

        request = self.cancel_requested(state.session_id)
        self.clear_cancel_request(state.session_id)
        if not request:
            return ""
        return str(request.get("reason") or "有人点了中断")

    async def _await_cancellable(
        self,
        session_id: str,
        awaitable: Any,
        *,
        what: str,
        timeout: float | None = None,
        state: WorldState | None = None,
    ) -> tuple[bool, Any]:
        """等一个可能很慢的调用，但被请求取消（或超时）就立刻放弃等待。

        传了 ``state``（自己正拿着世界状态锁）时会**把锁让出去**再等：慢工具跑十几秒，
        世界时钟、别的会话、网页上的「中断」不该陪着她一起停（见 :meth:`state_lock_yielded`；
        世界时钟那一拍自己不让）。放开的这段时间里她不能被安排新动作——那是
        :meth:`action_in_flight` 的活。

        返回 ``(ok, value)``：``ok=False`` 表示**这次等待作废**——调用方不能把结果
        写回状态、也不能接着往下做，还要把 ``outcome.cancelled`` 立起来让整串动作
        停下（旧结果推进新动作是最难查的一类错）。
        """

        if timeout is None:
            # 慢调用必须有个上限：卡住的工具把整条回复管线拖住，后面所有消息都排着队
            timeout = max(10.0, float(CALL_TIMEOUT_SECONDS))
        try:
            task = asyncio.ensure_future(awaitable)
        except TypeError:
            # 测试里的假实现可能直接返回结果而不是协程：原样交回去，语义不变
            return True, awaitable
        if state is None:
            return await self._wait_cancellable(session_id, task, what=what, timeout=timeout)
        async with self.state_lock_yielded(state):
            return await self._wait_cancellable(session_id, task, what=what, timeout=timeout)

    async def _wait_cancellable(
        self,
        session_id: str,
        task: "asyncio.Future[Any]",
        *,
        what: str,
        timeout: float | None = None,
    ) -> tuple[bool, Any]:
        """:meth:`_await_cancellable` 的等待本身：轮询取消请求与超时，作废时掐掉调用。"""

        deadline = (time.monotonic() + float(timeout)) if timeout else None
        try:
            while True:
                done, _pending = await asyncio.wait({task}, timeout=CANCEL_POLL_SECONDS)
                if done:
                    return True, task.result()
                if self.cancel_pending(session_id):
                    self._log("info", f"[virtual_world] 收到取消请求：不等「{what}」了")
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    self._log("info", f"[virtual_world]「{what}」等太久，这次等待作废")
                    break
        except asyncio.CancelledError:
            # 外层自己被取消（比如进程收尾）：别把一个还在跑的调用留在后面
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
            raise
        task.cancel()
        with contextlib.suppress(BaseException):
            await task
        return False, None

    def _abandon_cancelled(
        self, state: WorldState, outcome: TickOutcome | None, what: str
    ) -> str:
        """一次等待作废之后的收尾：认领取消请求、立起"这一轮取消过"、留一句 note。

        返回那句 note（同时已经写进 ``outcome.notes``）。调用方拿到之后只管 ``return``：
        迟到的结果不写回状态、也不接着往下做。
        """

        reason = self._take_cancel(state) or "这次等待被打断"
        note = f"「{what}」没等完就停下了（{reason}）：这一步作废，迟到的结果不写回"
        if outcome is not None:
            outcome.cancelled = True
            outcome.notes.append(note)
        return note

    @staticmethod
    def _cancel_aborted(outcome: TickOutcome | None) -> bool:
        """这一轮是不是已经被取消过了（取消之后别再补查、换工具、接着说话）。"""

        return bool(outcome is not None and getattr(outcome, "cancelled", False))

    async def _cancel_plan_executions(self, plan: Any, *, keep_execution_ids: Iterable[str] = ()) -> None:
        if not isinstance(plan, dict):
            return
        keep = set(keep_execution_ids)
        for step in plan.get('steps', []):
            execution_id = str(step.get('generation_execution_id') or '')
            phase_id = str(step.get('generation_phase_id') or '')
            if not execution_id or not phase_id or execution_id in keep or step.get('status') == 'done':
                continue
            registration = await self.db.call('kv_get', f'plan-execution:{execution_id}')
            frozen = await self.db.call('kv_get', f'generation-phase:{phase_id}')
            if not isinstance(registration, dict) or not isinstance(frozen, dict):
                raise ValueError('plan cancellation authority missing')
            association = {'execution_id': execution_id, 'authority_decision_id': frozen['decision_id'],
                'generation_phase_id': phase_id, 'scope_id': self.topic_scope(frozen['origin_session_id']),
                'origin_session_id': frozen['origin_session_id'], 'config_version': registration['config_version']}
            await self.db.call('cancel_plan_execution', execution_id, association=association, now=self._now())

    async def _expire_plan(self, state: WorldState) -> None:
        plan = state.current_plan
        if isinstance(plan, dict) and plan.get('valid_until') and state.world_time > int(plan['valid_until']):
            await self._cancel_plan_executions(plan)
            state.current_plan = None

    async def _stop_actions_for_cancel(
        self, state: WorldState, outcome: TickOutcome, reason: str
    ) -> None:
        """取消**落地**：停下这一串动作，把手头那件事从状态里摘掉。

        和 :meth:`interrupt` 做同一件事（清 ``current_action``、回到 IDLE），区别是
        这里由正在跑的那一轮自己在锁内做——不用排队等谁放锁，所以网页按钮不会卡。
        """

        await self._cancel_plan_executions(state.current_plan)
        outcome.cancelled = True
        # 取消是终态之一：账里不能留一条永远没有下文的 started。
        # （``_end_current_action`` 顺手清 current_action / 回 IDLE，所以这里不用再清）
        stopped = await self._end_current_action(
            state,
            status=ToolStatus.FAILED,
            reason=f"取消：{reason}",
            outcome=outcome,
        )
        state.add_event(
            "interrupt",
            {
                "action": str((stopped or {}).get("type") or ""),
                "note": f"取消：{reason}",
            },
        )
        note = f"被打断（{reason}）：这一轮剩下的动作不做了"
        if note not in outcome.notes:
            outcome.notes.append(note)
        self._log("info", f"[virtual_world] 取消落地：{reason}")

    @staticmethod
    def _persona_brief_key(persona: str) -> str:
        """用主人设的指纹当键：人设一改，键就变了，自然"提示重新生成"。"""

        import hashlib

        body = " ".join(str(persona or "").split())
        digest = hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]
        return f"persona_brief.{digest}"

    async def persona_brief_state(self, session_id: str) -> dict[str, Any]:
        """当前人格的简易人设：内容 + 是不是生成出来的 + 主人设长度。"""

        persona = await self._persona_text(session_id)
        key = self._persona_brief_key(persona)
        payload = None
        try:
            payload = await self.db.call("kv_get", key)
        except Exception:
            payload = None
        data = payload if isinstance(payload, dict) else {}
        return {
            "brief": str(data.get("brief") or "").strip(),
            "source": str(data.get("source") or ""),
            "at": float(data.get("at") or 0.0),
            "key": key,
            "persona_chars": len(persona or ""),
            # 指纹对不上时编辑器还能拿这份兜底（并提示"建议重新生成"）
            "latest": await self._latest_persona_brief(),
        }

    async def _latest_persona_brief(self) -> dict[str, Any]:
        try:
            payload = await self.db.call("kv_get", self.PERSONA_BRIEF_LATEST)
        except Exception:
            return {}
        data = payload if isinstance(payload, dict) else {}
        brief = str(data.get("brief") or "").strip()
        if not brief:
            return {}
        return {
            "brief": brief,
            "source": str(data.get("source") or ""),
            "at": float(data.get("at") or 0.0),
            "key": str(data.get("key") or ""),
        }

    async def save_persona_brief(
        self,
        session_id: str,
        brief: str,
        *,
        source: str = "manual",
        persona_text: str = "",
    ) -> str:
        """存下这份简易人设。

        按"当时用的那份人设"的指纹存：向导里用草稿生成时也按草稿存，
        等用户把草稿保存成正式人设，指纹就对得上，不会一保存就变"建议重新生成"。
        """

        persona = str(persona_text or "").strip() or await self._persona_text(session_id)
        key = self._persona_brief_key(persona)
        text = " ".join(str(brief or "").split())[:800]
        record = {"brief": text, "source": source, "at": self._now()}
        try:
            await self.db.call("kv_set", key, record)
            if text:
                # 最近一份：换了人格 / 换了会话时编辑器还能把它捞出来
                await self.db.call(
                    "kv_set", self.PERSONA_BRIEF_LATEST, {**record, "key": key}
                )
        except Exception as exc:
            self._log("warning", f"简易人设存不进去：{exc}")
        return text

    async def generate_persona_brief(self, session_id: str, *, persona_text: str = "") -> str:
        """用生成器模型把主人设压成一段摘要。

        ``persona_text``：编辑器里刚改过、还没保存的角色卡。传了就用它——
        向导里刚写完人设就点"生成"，读配置只会拿到旧人设，生成的摘要跟眼前这份对不上。
        """

        persona = str(persona_text or "").strip() or await self._persona_text(session_id)
        if not persona.strip():
            return ""
        limit = int(getattr(self.world.events, "persona_brief_chars", 250) or 250)
        system, prompt = self.prompts.build_persona_brief_prompt(
            persona_text=persona, limit=limit
        )
        brief = await self._ask_creator(session_id, system, prompt) or ""
        brief = " ".join(brief.split())[: max(80, limit * 2)]
        if brief:
            await self.save_persona_brief(
                session_id, brief, source="generated", persona_text=persona
            )
        return brief

    async def event_persona_brief(self, session_id: str) -> str:
        """打杂模型用的那份人设：生成过的优先，否则退回主人设前 200 字。"""

        state = await self.persona_brief_state(session_id)
        brief = str(state.get("brief") or "").strip()
        if brief:
            return brief
        persona = await self._persona_text(session_id)
        return " ".join(str(persona or "").split())[:200]

    def persona_samples(self) -> list[dict[str, Any]]:
        """挑中的样例（配置里存的，跟预设走）。"""

        raw = list(getattr(self.world.persona, "samples", None) or [])
        return [dict(item) for item in raw if isinstance(item, dict) and str(item.get("text") or "").strip()]

    async def run_eval(
        self,
        session_id: str,
        rounds: list[dict[str, Any]],
        *,
        llm: Any = None,
        concurrency: int = 3,
        user_name: str = "测试者",
        variant: str = "full",
        director_llm: Any = None,
    ) -> dict[str, Any]:
        """把剧本逐轮喂给"带着完整提示词的她"，**并发**收集她的真实回复。

        和真机对话的区别只有一个：**不写任何状态**——水位线、记忆、心情、动作都不动，
        所以可以反复跑、跑给它十遍也不会污染她的世界。它测的正是"这套提示词 + 这个模型"
        在这一轮会说出什么。

        ``variant="lean"`` 时用 :func:`core.prompt.lean_prompt` 剥掉劝导语，
        用来做"提示词该不该减负"的 A/B。

        ``variant="director"`` 时先让便宜模型写一份 3~6 行人话简报，主人格只拿
        「人设 + 简报 + 最近三句 + 最小格式」——用来验证"决策层能不能顶替那一万六千字"。
        """

        model = llm or self.llm
        if model is None:
            return {"ok": False, "reason": "没有可用的模型"}
        if not rounds:
            return {"ok": False, "reason": "没有要问的问题"}
        state = await self.load_state(session_id, cold_start=False)
        node = self.node(state.node_id)
        persona = await self._persona_text(session_id)
        # 画像那一段要有人才渲染：用这个会话最近说话的人，和真机一致
        actives = state.recent_active_users(1)
        who_id = str((actives[0] or {}).get("user_id") or "") if actives else ""
        who_name = str((actives[0] or {}).get("name") or "") if actives else ""
        if who_id:
            profile_text = self.profile_block(
                state,
                SimpleNamespace(session_id=session_id, user_id=who_id, user_name=who_name),
            )
        else:
            profile_text = self.profile_block(state)
        limit = max(1, min(8, int(concurrency or 3)))
        gate = asyncio.Semaphore(limit)
        recent_chat = self.chat_window(state, session_id)

        async def one(
            index: int, item: dict[str, Any], prev_analysis: str = ""
        ) -> dict[str, Any]:
            text = " ".join(str(item.get("user_text") or "").split())
            row = {
                "index": index + 1,
                "scene": str(item.get("scene") or ""),
                "user_text": text,
                "watch": str(item.get("watch") or ""),
                "taboo": str(item.get("taboo") or ""),
                "reply": [],
                "raw": "",
                "error": "",
            }
            if not text:
                row["error"] = "这一轮没问题文本"
                return row
            async with gate:
                try:
                    _cell, say_limit, style_text = self.style_for(state, session_id)
                    system_prompt = self.prompts.build_autonomous_system_prompt(
                        persona_text=persona,
                        state=state,
                        node=node,
                        available_tools=self.available_tools(),
                        memories=self.memory.recall(
                            session_id=session_id,
                            persona_id="",
                            node_id=state.node_id,
                            limit=self.world.limits.max_think_memory,
                        ),
                        engagement_hint=self.engagement.hint(state),
                        max_messages=say_limit,
                        recent_chat=list(recent_chat),
                        reasoning=True,
                        style_block=style_text,
                        session_directory=self.session_directory(state),
                        current_session=session_id,
                        session_labels=self.session_labels(state),
                        profile_text=profile_text,
                        samples=self.voice_sample_lines(
                            state, session_id, preview=True
                        ),
                        # 测评也要跟实跑完全一致：扩展声明的输出字段原样带上
                        json_fields=self.extensions.json_fields(),
                        hidden_actions=self.exhausted_actions(state),
                        **await self.runtime_notes(
                            session_id,
                            situation=self._skill_situation(state),
                            path="eval",
                        ),
                    )
                    user_prompt = self.prompts.build_reply_user_prompt(
                        user_name=user_name,
                        text=text,
                        is_private=True,
                    )
                    if variant == "lean":
                        system_prompt = lean_prompt(system_prompt)
                    elif variant == "analyst":
                        channel = director_llm or self.judge_llm or self.helper_llm
                        analysis = ""
                        if channel is not None:
                            a_system, a_user = self.prompts.build_analyst_prompt(
                                state=state,
                                node=node,
                                user_text=text,
                                user_name=user_name,
                                recent_chat=recent_chat,
                                profile_text=profile_text,
                                memories=self.memory.recall(
                                    session_id=session_id,
                                    persona_id="",
                                    node_id=state.node_id,
                                    limit=self.world.limits.max_think_memory,
                                ),
                                other_context=str(
                                    getattr(state, "last_other_context", "") or ""
                                ),
                                open_topics_text=self.prompts.open_topics_layer(
                                    self.prompts._due_open_topics(state, session_id)
                                ),
                                prev_analysis=prev_analysis,
                                pronoun=pronounce_for(self.world.gender),
                            )
                            try:
                                a_reply = await channel.generate(
                                    session_id=session_id,
                                    system_prompt=a_system,
                                    prompt=a_user,
                                    temperature=0.2,
                                )
                                analysis = str(getattr(a_reply, "text", "") or "").strip()
                            except Exception as exc:
                                row["director_error"] = f"{type(exc).__name__}: {exc}"
                        row["analysis"] = analysis
                        extra = self.prompts.analyst_layer(
                            analysis, pronoun=pronounce_for(self.world.gender)
                        )
                        if extra:
                            # 补充而不是替换：原始信息照旧，分析贴在最后（近因位置）
                            system_prompt = f"{system_prompt}\n\n{extra}"
                    elif variant == "director":
                        brief = ""
                        channel = director_llm or self.judge_llm or self.helper_llm
                        if channel is not None:
                            d_system, d_user = self.prompts.build_director_prompt(
                                persona_text=persona,
                                state=state,
                                node=node,
                                recent_chat=recent_chat,
                                profile_text=profile_text,
                                open_topics_text=self.prompts.open_topics_layer(
                                    self.prompts._due_open_topics(state, session_id)
                                ),
                                style_block=style_text,
                                pronoun=pronounce_for(self.world.gender),
                            )
                            try:
                                d_reply = await channel.generate(
                                    session_id=session_id,
                                    system_prompt=d_system,
                                    prompt=d_user,
                                    temperature=0.2,
                                )
                                brief = str(getattr(d_reply, "text", "") or "").strip()
                            except Exception as exc:
                                row["director_error"] = f"{type(exc).__name__}: {exc}"
                        row["brief"] = brief
                        system_prompt = self.prompts.build_director_reply_system(
                            persona_text=persona,
                            brief=brief or "照常回一句。",
                            samples=self.voice_sample_lines(
                                state, session_id, preview=True
                            ),
                            recent_chat=recent_chat,
                            pronoun=pronounce_for(self.world.gender),
                        )
                    row["prompt_chars"] = len(system_prompt)
                    reply = await model.generate(
                        session_id=session_id,
                        system_prompt=system_prompt,
                        prompt=user_prompt,
                    )
                    raw = str(getattr(reply, "text", "") or "")
                    row["raw"] = raw[:2000]
                    # 动作这条线要和真机一致：用**真实白名单**解析，
                    # 这样"她写了个现在做不了的动作"才会被丢掉并记下来
                    allowed_ids = self._parseable_action_ids(state.node_id)
                    parsed = parse_action_payload(
                        raw,
                        available_actions=allowed_ids,
                        valid_nodes=set(self.world.node_map()),
                        max_actions=self.world.limits.max_actions_per_message,
                        max_messages=say_limit,
                        json_fields=self.extensions.json_fields(),
                    )
                    for action in parsed.actions:
                        if action.type == "say" and action.messages:
                            row["reply"].extend(action.messages)
                    if not row["reply"]:
                        spoken = speakable_messages(
                            extract_json_object(raw) or {}
                        )
                        if spoken:
                            row["reply"] = spoken[:say_limit]
                        elif raw.strip() and not raw.lstrip().startswith("{"):
                            row["reply"] = [raw.strip()[:200]]
                    if parsed.reasoning:
                        row["reasoning"] = parsed.reasoning
                    row["actions"] = [action.type for action in parsed.actions]
                    row["tools"] = [
                        {"action": action.type, "intent": str(action.intent or "")[:80]}
                        for action in parsed.actions
                        if str(action.intent or "").strip()
                    ]
                    row["actions_dropped"] = [
                        item
                        for item in (parsed.warnings or [])
                        if "动作" in str(item) or "action" in str(item).lower()
                    ][:4]
                    # 提示词里那一轮能用哪些动作，也记一份：方便看"她是不是没用到手边的能力"
                    row["actions_available"] = sorted(
                        str(item) for item in allowed_ids if str(item) != "say"
                    )[:20]
                except Exception as exc:  # 一轮挂了不该让整份考卷作废
                    row["error"] = f"{type(exc).__name__}: {exc}"
            return row

        if variant == "analyst":
            # 分析层要能看到"上一轮说过什么"，所以按顺序跑（其余分支是并发的）
            results = []
            last = ""
            for index, item in enumerate(rounds):
                row = await one(index, item, prev_analysis=last)
                last = str(row.get("analysis") or last)
                results.append(row)
        else:
            results = list(
                await asyncio.gather(
                    *(one(index, item) for index, item in enumerate(rounds))
                )
            )
        return {
            "ok": True,
            "count": len(results),
            "concurrency": limit,
            "results": sorted(results, key=lambda item: item["index"]),
        }

    async def generate_eval_script(self, session_id: str, rounds: int = 20) -> dict[str, Any]:
        """生成测评剧本（**不进提示词**，只给用户拿去比模型）。"""

        persona = self._persona_text_now()
        if not persona.strip():
            return {"ok": False, "reason": "还没有角色卡：先在「她」那一页填上，或从 AstrBot 导入一份"}
        system, prompt = self.prompts.build_eval_script_prompt(
            persona_text=persona,
            pronoun=pronounce_for(self.world.gender),
            rounds=rounds,
        )
        raw = await self._ask_creator(session_id, system, prompt)
        if not raw:
            return {"ok": False, "reason": "生成模型没有返回内容（检查插件配置里的「内容生成模型」）"}
        payload = extract_json_object(raw)
        if not isinstance(payload, dict):
            return {"ok": False, "reason": "模型没给出 JSON", "raw": raw[:600]}
        rows = []
        for item in payload.get("rounds") or []:
            if not isinstance(item, dict):
                continue
            text = " ".join(str(item.get("user_text") or "").split())
            if not text:
                continue
            rows.append(
                {
                    "scene": " ".join(str(item.get("scene") or "").split())[:20],
                    "user_text": text[:200],
                    "watch": " ".join(str(item.get("watch") or "").split())[:120],
                    "taboo": " ".join(str(item.get("taboo") or "").split())[:120],
                }
            )
        if not rows:
            return {"ok": False, "reason": "模型没给出可用的剧本", "raw": raw[:600]}
        return {"ok": True, "rounds": rows, "count": len(rows)}

    def _persona_text_now(self) -> str:
        """插件自己那份角色卡正文（优化人设动的是它）。"""

        return str(getattr(self.world.persona, "text", "") or "")

    async def review_persona(self, session_id: str) -> dict[str, Any]:
        """体检 + 给可逐条采纳的改动（**不落库**：人设是用户最在意的东西）。"""

        persona = self._persona_text_now()
        if not persona.strip():
            return {
                "ok": False,
                "reason": "还没有插件自己的角色卡：先在「她」那一页填上，或从 AstrBot 导入一份",
            }
        length_hint = f"改完总长控制在原文的 {int(len(persona) * 0.8)}~{int(len(persona) * 1.5)} 字之间"
        system, prompt = self.prompts.build_persona_review_prompt(
            persona_text=persona,
            pronoun=pronounce_for(self.world.gender),
            length_hint=length_hint,
        )
        raw = await self._ask_creator(session_id, system, prompt)
        if not raw:
            return {"ok": False, "reason": "生成模型没有返回内容（检查插件配置里的「内容生成模型」）"}
        payload = extract_json_object(raw)
        if not isinstance(payload, dict):
            return {"ok": False, "reason": "模型没给出 JSON", "raw": raw[:600]}

        def clean(value: Any, limit: int = 200) -> str:
            return " ".join(str(value or "").split())[:limit]

        issues = []
        for item in payload.get("issues") or []:
            if not isinstance(item, dict):
                continue
            detail = clean(item.get("detail"))
            if not detail:
                continue
            issues.append(
                {
                    "level": clean(item.get("level"), 20) or "建议改",
                    "kind": clean(item.get("kind"), 20) or "其他",
                    "detail": detail,
                    "quote": clean(item.get("quote"), 120),
                }
            )
        rewrites = []
        for item in payload.get("rewrite") or []:
            if not isinstance(item, dict):
                continue
            before = str(item.get("before") or "").strip()
            after = str(item.get("after") or "").strip()
            # 逐条替换的前提是 before 能在原文里逐字找到——找不到就不让它上桌
            if not before or not after or before not in persona:
                continue
            rewrites.append(
                {
                    "before": before,
                    "after": after,
                    "why": clean(item.get("why"), 20),
                    "found": True,
                }
            )
        adds = []
        for item in payload.get("add") or []:
            if not isinstance(item, dict):
                continue
            text = clean(item.get("text"), 300)
            if not text:
                continue
            adds.append(
                {
                    "field": clean(item.get("field"), 20) or "补充",
                    "text": text,
                    "why": clean(item.get("why"), 20),
                }
            )
        return {
            "ok": True,
            "persona_chars": len(persona),
            "length_hint": length_hint,
            "ok_points": [clean(item) for item in (payload.get("ok") or []) if clean(item)],
            "issues": issues,
            "rewrite": rewrites,
            "add": adds,
            "questions": [clean(item) for item in (payload.get("questions") or []) if clean(item)],
        }

    def apply_persona_changes(
        self, rewrites: list[dict[str, Any]] | None = None, adds: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """把**你点过**的改动写进角色卡（写前留历史；找不到原文的条目跳过并报出来）。"""

        persona = self._persona_text_now()
        if not persona.strip():
            return {"ok": False, "reason": "角色卡是空的，没什么可改"}
        applied: list[str] = []
        skipped: list[str] = []
        text = persona
        for item in rewrites or []:
            if not isinstance(item, dict):
                continue
            before = str(item.get("before") or "")
            after = str(item.get("after") or "")
            if not before or not after:
                continue
            if before not in text:
                skipped.append(f"找不到这段原文：{before[:20]}")
                continue
            text = text.replace(before, after, 1)
            applied.append(f"改写：{before[:16]} → {after[:16]}")
        appended: list[str] = []
        for item in adds or []:
            if not isinstance(item, dict):
                continue
            chunk = " ".join(str(item.get("text") or "").split())
            if not chunk:
                continue
            field = " ".join(str(item.get("field") or "").split()) or "补充"
            appended.append(f"{field}：{chunk}")
        if appended:
            text = text.rstrip() + "\n\n" + "\n".join(f"- {item}" for item in appended)
            applied.extend(f"新增：{item[:24]}" for item in appended)
        if not applied:
            return {"ok": False, "reason": "没有可应用的改动", "skipped": skipped}
        world = self.store.raw_world()
        persona_raw = dict(world.get("persona") or {})
        persona_raw["text"] = text
        world["persona"] = persona_raw
        warnings = self.store.save_world(world, reason="优化人设")
        self.reload_config()
        return {
            "ok": True,
            "applied": applied,
            "skipped": skipped,
            "warnings": warnings,
            "chars": len(text),
        }

    async def generate_voice_samples(
        self,
        session_id: str,
        scenes: list[str] | None = None,
        *,
        persona_text: str = "",
    ) -> dict[str, Any]:
        """让内容生成模型按场景出候选（**不落库**，交给编辑器挑）。

        生成物一律先进草稿：样例是要长期占提示词位置的，不能被模型自己写进去。

        ``persona_text`` 同 :meth:`generate_persona_brief`：编辑器里还没保存的角色卡优先。
        """

        persona = str(persona_text or "").strip() or await self._persona_text(session_id)
        if not persona.strip():
            return {"ok": False, "reason": "还没有人设：先去「她」那一页填角色卡或从 AstrBot 导入"}
        system, prompt = self.prompts.build_voice_sample_prompt(
            persona_text=persona,
            pronoun=pronounce_for(self.world.gender),
            name=str(getattr(self.world, "bot_name", "") or ""),
            scenes=scenes,
        )
        raw = await self._ask_creator(session_id, system, prompt)
        if not raw:
            return {"ok": False, "reason": "生成模型没有返回内容（检查插件配置里的「内容生成模型」）"}
        payload = extract_json_object(raw)
        scenes_out: list[dict[str, Any]] = []
        known = {key: label for key, label in self.prompts.VOICE_SCENES}
        requested = {str(s).strip() for s in (scenes or []) if str(s).strip() in known}
        # 同时认英文 id 与中文短名，避免模型回英文 id 时反而匹配失败
        alias_to_key: dict[str, str] = {}
        for key, label in known.items():
            alias_to_key[key.lower()] = key
            head = label.split("：")[0].split("，")[0].strip()
            if head:
                alias_to_key[head] = key
            alias_to_key[label] = key
        if isinstance(payload, dict):
            for item in payload.get("scenes") or []:
                if not isinstance(item, dict):
                    continue
                scene_raw = " ".join(str(item.get("scene") or "").split())
                scene_low = scene_raw.lower()
                if scene_low in alias_to_key:
                    key = alias_to_key[scene_low]
                else:
                    key = next(
                        (
                            value
                            for alias, value in alias_to_key.items()
                            if alias and (alias in scene_raw or scene_raw in alias)
                        ),
                        "",
                    )
                # 严格尊重用户勾选的场景列表，滤掉模型顺手多生成的未勾选场景
                if requested and key not in requested:
                    continue
                candidates = []
                for cand in item.get("candidates") or []:
                    if not isinstance(cand, dict):
                        continue
                    text = " ".join(str(cand.get("text") or "").split())
                    if not text:
                        continue
                    candidates.append(
                        {
                            "text": text[:120],
                            "move": " ".join(str(cand.get("move") or "").split())[:20],
                            "why": " ".join(str(cand.get("why") or "").split())[:20],
                        }
                    )
                if candidates:
                    label_head = known.get(key, "").split("：")[0].strip()
                    scenes_out.append(
                        {
                            "scene": key,
                            "label": label_head or scene_raw or known.get(key, ""),
                            "candidates": candidates[:4],
                        }
                    )
        if not scenes_out:
            return {"ok": False, "reason": "模型没给出可用的候选", "raw": raw[:600]}
        return {"ok": True, "scenes": scenes_out}

    def tone_signal(self, state: WorldState, text: str = "") -> str:
        """这一轮该按哪种场景抽样例。

        先用上一轮主模型判的口吻（它认得反话），没有再用关键词表兜底
        （"你可真行啊"这种反话，词表一定会认错）。
        """

        mapped = self.TONE_SIGNALS.get(str(getattr(state, "last_user_tone", "") or ""))
        if mapped:
            return mapped
        return keyword_signal(text)

    def voice_sample_lines(
        self,
        state: WorldState,
        session_id: str,
        *,
        signal: str = "",
        preview: bool = False,
    ) -> list[dict[str, Any]]:
        """这一轮抽哪几条样例进去：先按场景对，再轮换，避免连着两轮同一组。

        ``signal`` 是**这一轮该按哪种场景说话**（``hug`` / ``negative`` / ``positive``），
        由 ``tone_signal`` 算出来：主模型上一轮判的口吻最准，没有才退回关键词表。
        ``preview=True`` 时只算不记账——预览不该把轮换状态往前推。
        """

        samples = self.persona_samples()
        if not samples:
            return []
        limit = max(1, int(getattr(self.world.persona, "samples_per_turn", 3) or 3))
        prefer: tuple[str, ...] = ()
        if signal == "hug":
            prefer = ("tease",)
        elif signal == "negative":
            prefer = ("snap", "ignored")
        elif signal == "positive":
            prefer = ("comfort", "tease")
        wanted = [item for item in samples if str(item.get("scene") or "") in prefer]
        rest = [item for item in samples if item not in wanted]
        # 轮换：上一轮用过的排到后面，省得连着两轮同一组
        used = set((state.last_voice_samples or []) if isinstance(
            getattr(state, "last_voice_samples", None), list
        ) else [])
        def order(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            fresh = [item for item in items if str(item.get("id") or item.get("text") or "") not in used]
            stale = [item for item in items if str(item.get("id") or item.get("text") or "") in used]
            return [*fresh, *stale]

        picked = [*order(wanted), *order(rest)][:limit]
        if not preview:
            state.last_voice_samples = [
                str(item.get("id") or item.get("text") or "") for item in picked
            ]
        return picked

    def voice_sample_candidates_from_chat(
        self, state: WorldState, *, limit: int = 12
    ) -> list[dict[str, Any]]:
        """从近期留档里挑"她自己说过、而且被接住了"的话，当样例候选。

        只挑被接住的：没人理的那几句进了样例库，等于把她教成"没人理也要继续说"。
        每条都带上当时对方说的那一句，用户才知道这句话该不该学。
        """

        rows = [item for item in list(state.recent_chat or []) if isinstance(item, dict)]
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for index, item in enumerate(rows):
            if not item.get("is_self"):
                continue
            name = str(item.get("name") or "")
            if name.startswith("（") or item.get("internal"):
                # 插件自己写的"她身上发生的事"，不是她说的话
                continue
            text = " ".join(str(item.get("text") or "").split())
            if not text or len(text) > 60:
                continue
            if any(mark in text for mark in ("[图片]", "[表情", "［图片", "［这条消息", "（")):
                continue
            origin = str(item.get("origin") or "")
            seq = int(item.get("seq") or 0)
            # 后面得有人说话，才算"被接住了"
            answered = any(
                str(later.get("origin") or "") == origin
                and not later.get("is_self")
                and not later.get("internal")
                and int(later.get("seq") or 0) > seq
                for later in rows[index + 1 :]
            )
            if not answered:
                continue
            key = text.lower()
            if key in seen:
                continue
            seen.add(key)
            # 上一句别人说的话：当作这条样例的上下文
            context = ""
            for earlier in reversed(rows[:index]):
                if str(earlier.get("origin") or "") != origin:
                    continue
                if earlier.get("is_self") or earlier.get("internal"):
                    continue
                context = " ".join(str(earlier.get("text") or "").split())[:40]
                break
            signal = keyword_signal(context)
            scene = {"hug": "tease", "negative": "snap", "positive": "comfort"}.get(
                signal, ""
            )
            out.append(
                {
                    "id": f"chat{len(out) + 1}",
                    "scene": scene,
                    "label": "",
                    "move": "",
                    "text": text[:120],
                    "context": context,
                    "source": "chat",
                }
            )
            if len(out) >= max(1, int(limit)):
                break
        return out

    async def pending_intervention(self, session_id: str) -> float:
        """她正在等协助吗？返回结束时间戳（0 = 不在等）。

        给「意图路由」用：这段时间里它会合并放行、免冷却，把群友的回应尽快交过来。
        """

        try:
            state = await self.load_state(session_id, cold_start=False)
        except Exception:
            return 0.0
        info = state.pending_help or {}
        if str(info.get("state") or "") != "active":
            return 0.0
        try:
            until = float(info.get("active_until") or 0.0)
        except (TypeError, ValueError):
            return 0.0
        return until if until > self._now() else 0.0

    async def submit_event(self, session_id: str, text: str) -> str:
        """用户用指令投递一个事件（等于"强行掷骰命中"）。返回一句说明。"""

        config = self.world.events
        if not bool(getattr(config, "enabled", True)):
            return "事件系统在全局设置里关着"
        seed = " ".join(str(text or "").split())[:300]
        if not seed:
            return "要给她什么事？例如：/vw event 出门忘了带伞"
        if not self.is_enabled(session_id):
            return "这个会话还没启用虚拟世界"
        outcome: TickOutcome | None = None
        note = ""
        async with self.session_state(session_id) as state:
            self._ensure_abilities(state)
            now = self._event_time()
            # 忙就直说，**不排队**：排队会让人以为生效了，其实一直没发生
            blocked = self._event_block_reason(state, now, manual=True)
            # 名额分成两种：独占进行中 / 小事已经占满——文案要分得开（T15-S2）
            exclusive = self._exclusive_thread(state)
            ambient = self._ambient_threads(state)
            ambient_limit = max(0, int(getattr(config, "ambient_max", 2) or 0))
            slot_note = ""
            if exclusive is not None:
                title = str(exclusive.get("title") or "一件事")
                slot_note = f"她手上有一件独占的事没完（{title}）。等它收尾再投新的吧。"
            elif ambient:
                title = str(ambient[0].get("title") or "一件事")
                slot_note = (
                    f"她手上还有 {len(ambient)} 件小事没完（{title} 之类，最多 {ambient_limit} 件）。"
                    "等其中一件收尾再投吧。"
                )
            if blocked:
                note = f"这次没安排上：{blocked}。等她闲下来再投一次。"
            elif slot_note:
                note = slot_note
            else:
                node = self.node(state.node_id) or self.node(self.default_node_id())
                outcome = TickOutcome(session_id=session_id)
                outcome.place = session_id
                # 手动投递也算新开一轮（用户 m09264）
                outcome.round_started_at = self.note_new_request(session_id)
                state.event_recent_titles = list(state.event_recent_titles or [])
                await self._start_event(
                    state, node, outcome, tier="small", seed=seed, source="user"
                )
        if outcome is not None:
            await self._deliver(outcome)
        return note

    async def advance_thread(self, session_id: str, thread_id: str = "") -> str:
        """手动把没完的那件事往前推一幕（编辑器上的「立即推进」）。

        正常节奏是等 ``step_gap_seconds`` 到了才续演；这里就是"别等了，现在就来"。
        非要等群友拿主意的那件不推——那时候该等的是人，不是时钟。
        """

        config = self.world.events
        if not bool(getattr(config, "enabled", True)):
            return "事件系统在全局设置里关着"
        if not self.is_enabled(session_id):
            return "这个会话还没启用虚拟世界"
        outcome: TickOutcome | None = None
        note = ""
        async with self.session_state(session_id) as state:
            now = self._event_time()
            thread = self._thread_by_id(state, thread_id) if thread_id else self._active_thread(state)
            if thread is not None and thread_status(thread) == THREAD_DORMANT:
                # 手动推进等于叫醒：挂起的跨天线索先回到 open 再往下走（T15-S2）
                thread["status"] = THREAD_OPEN
                thread["dormant_at"] = 0.0
            if thread is None:
                note = "她现在没有没完的事"
            elif str(thread.get("status") or "open") != "open":
                note = "这件事已经完结了"
            elif self._thread_waiting_help(state, thread):
                note = "这件事她在等群友拿主意，先别替她往下演"
            elif not str(thread.get("pending_followup") or "").strip():
                note = "这件事没有下一步了"
            elif self._is_asleep(state) and not bool(getattr(config, "in_sleep", False)):
                note = "她在睡觉，先叫醒再推进这件事"
            else:
                title = str(thread.get("title") or "一件事")
                node = self.node(state.node_id) or self.node(self.default_node_id())
                outcome = TickOutcome(session_id=session_id)
                outcome.place = session_id
                outcome.round_started_at = self.note_new_request(session_id)
                # 把"到点时间"挪到现在：续演那条路只认时间，不改它就推不动
                thread["next_step_at"] = float(now)
                advanced = await self._continue_thread(
                    state, node, outcome, now, thread_id=str(thread.get("id") or "")
                )
                if advanced:
                    note = f"推进了一幕：{title}"
                elif str(thread.get("status") or "") == "closed":
                    note = f"这件事挂太久了，已经收尾：{title}"
                else:
                    note = f"这次没推进：{title}（她可能正忙着，或者这件事已经收尾）"
        if outcome is not None:
            await self._deliver(outcome)
        return note

    async def close_thread(self, session_id: str, thread_id: str = "") -> str:
        """手动完结一件事（编辑器上的「立刻完结」）。

        她不再往下演：线索标成已完结、等着的那条也放掉，记忆里留一句收尾。
        """

        config = self.world.events
        if not bool(getattr(config, "enabled", True)):
            return "事件系统在全局设置里关着"
        if not self.is_enabled(session_id):
            return "这个会话还没启用虚拟世界"
        async with self.session_state(session_id) as state:
            thread = self._thread_by_id(state, thread_id) if thread_id else self._active_thread(state)
            if thread is None:
                return "她现在没有正在进行的事"
            if not thread_alive(thread):
                return "这件事已经完结了"
            now = self._event_time()
            title = str(thread.get("title") or "一件事")
            self._note_thread_closed(state, thread, now)
            # 正在等群友回话的那条一起放掉：不然下一次有人说话还会被她当成"在帮忙"
            info = dict(state.pending_help or {})
            if str(info.get("thread_id") or "") == str(thread.get("id") or ""):
                state.pending_help = {}
            content = f"（{title}）这件事就到这里了"
            settled = str(thread.get("line") or "").strip()
            if settled:
                content = f"{settled}；这件事就到这里了"[:220]
            self.memory.remember(
                session_id=state.session_id,
                persona_id="",
                node_id=str(thread.get("place") or state.node_id),
                content=content,
                memory_type=SCENE,
                emotion=state.mood,
                weight=0.3,
                affect=state.affect,
                valence=state.valence,
            )
            await self._log_event(
                state,
                "event_idle",
                {"title": title, "stage": "stopped"},
            )
            return f"已完结：{title}"

    def _thread_waiting_help(self, state: WorldState, thread: dict[str, Any]) -> bool:
        """这条线索是不是正等着群友拿主意。"""

        info = state.pending_help or {}
        if str(info.get("state") or "") not in ("queued", "active", "idle"):
            return False
        return str(info.get("thread_id") or "") == str(thread.get("id") or "")

    async def event_overview(self, session_id: str) -> dict[str, Any]:
        """给编辑器与指令看的事件概览：能力值、当前这件事、以及最近的线索。

        每条线索都带上**每一幕发生了什么**（她选了什么、判定如何、结果怎样），
        编辑器的「历史事件」弹窗直接照着渲染，不用再拼日志。
        """

        state = await self.load_state(session_id, cold_start=False)
        values = normalize_abilities(state.abilities or self.world.abilities.initial)
        threads = [item for item in list(state.event_threads or []) if isinstance(item, dict)]
        opened = [item for item in threads if str(item.get("status") or "open") == "open"]
        info = state.pending_help or {}
        now = self._event_time()
        active = self._active_thread(state)
        active_id = str((active or {}).get("id") or "")
        help_thread_id = str(info.get("thread_id") or "")
        help_state = str(info.get("state") or "")
        aftermaths: list[dict[str, Any]] = []
        for raw in list(getattr(state, "active_aftermaths", None) or []):
            if not isinstance(raw, dict):
                continue
            expires_at = float(raw.get("expires_at") or 0.0)
            if expires_at > 0 and expires_at <= now:
                continue
            label = str(raw.get("label") or "").strip()
            if not label:
                continue
            aftermaths.append(
                {
                    "kind": str(raw.get("kind") or "").strip(),
                    "label": label,
                    "created_at": float(raw.get("created_at") or 0.0),
                    "expires_at": expires_at,
                }
            )
        return {
            "abilities": {
                name: {
                    "value": round(values[name], 3),
                    "label": ABILITY_LABELS[name],
                    "hint": ability_hint(values[name]),
                }
                for name in ABILITIES
            },
            "ability_day": state.ability_day,
            "ability_spent_today": dict(state.ability_spent_today or {}),
            "enabled": bool(getattr(self.world.events, "enabled", True)),
            "now": float(now),
            "world_time": int(state.world_time),
            "aftermaths": aftermaths,
            "pending_help": {
                "state": help_state,
                "title": str(info.get("title") or ""),
                "until": float(info.get("active_until") or info.get("idle_until") or 0.0),
                "thread_id": help_thread_id,
            },
            "active_id": active_id,
            "threads": [
                self._thread_overview(
                    state,
                    item,
                    now=now,
                    active_id=active_id,
                    help_thread_id=help_thread_id,
                    help_state=help_state,
                )
                for item in threads[::-1]
            ],
            "open_count": len(opened),
            "recent_titles": list(state.event_recent_titles or []),
        }

    def _thread_overview(
        self,
        state: WorldState,
        thread: dict[str, Any],
        *,
        now: float,
        active_id: str,
        help_thread_id: str,
        help_state: str,
    ) -> dict[str, Any]:
        """一条线索给编辑器看的细节（含每一幕）。"""

        root = thread.get("root") or {}
        status = str(thread.get("status") or "open")
        tier = str(thread.get("tier") or "")
        steps: list[dict[str, Any]] = []
        for index, step in enumerate(list(thread.get("steps") or []), start=1):
            if not isinstance(step, dict):
                continue
            steps.append(
                {
                    "index": index,
                    "at": float(step.get("at") or 0.0),
                    "desc": str(step.get("desc") or ""),
                    "ability": str(step.get("ability") or ""),
                    "tier": str(step.get("tier") or ""),
                    "tier_label": str(
                        step.get("tier_label")
                        or TIER_LABELS.get(str(step.get("tier") or ""), "")
                    ),
                    "result": str(step.get("result") or ""),
                    "ability_delta": {
                        ABILITY_LABELS.get(str(name), str(name)): round(float(value), 3)
                        for name, value in dict(step.get("ability_delta") or {}).items()
                    },
                    "suggestions": int(step.get("suggestions") or 0),
                }
            )
        thread_id = str(thread.get("id") or "")
        waiting_help = status == "open" and thread_id == help_thread_id and help_state in ("active", "idle")
        can_advance = (
            status == "open"
            and bool(str(thread.get("pending_followup") or "").strip())
            and not waiting_help
        )
        return {
            "id": thread_id,
            "title": str(thread.get("title") or "一件事"),
            "hook": str(root.get("hook") or ""),
            "status": status,
            "tier": tier,
            "tier_label": str(TIER_LABELS.get(tier, "")),
            # 阶段 E1/E2：初始前提（root）不动，current_step 是现在这一幕
            "revision": thread_revision(thread),
            "phase": thread_phase(thread),
            "current_title": str(current_step_payload(thread).get("title") or ""),
            "kind": str(root.get("kind") or ""),
            "critical": bool(root.get("critical")),
            "imagined": str(root.get("mode") or "") == MODE_IMAGINED,
            "place": str(thread.get("place") or ""),
            "place_name": str(thread.get("place_name") or ""),
            "genre": str(thread.get("genre") or ""),
            "opened_at": float(thread.get("opened_at") or 0.0),
            "updated_at": float(thread.get("updated_at") or 0.0),
            "closed_at": float(thread.get("closed_at") or 0.0),
            "line": str(thread.get("line") or ""),
            "pending_followup": str(thread.get("pending_followup") or ""),
            "next_step_at": float(thread.get("next_step_at") or 0.0),
            "steps": steps,
            "step_count": len(steps),
            "is_active": thread_id == active_id,
            "waiting_help": waiting_help,
            "suspended": status == "open"
            and self._thread_suspended(state, thread, now)
            and not waiting_help,
            "can_advance": can_advance,
            "can_close": status == "open",
        }

    def _is_asleep(self, state: WorldState) -> bool:
        """她现在算不算「睡着了」（小睡按配置决定要不要一起算）。"""

        if state.state == STATE_NAPPING:
            return bool(self.world.sleep.applies_to_nap)
        return state.state == STATE_SLEEPING

    def is_asleep(self, state: WorldState) -> bool:
        """对外暴露的「她睡着了吗」（联动方用，例如意图路由直接不判断）。"""

        return self._is_asleep(state)

    def _wake_hit(self, ctx: MessageContext) -> bool:
        """这条消息算不算「明确叫她起来」。"""

        words = [
            str(word).strip()
            for word in (self.world.sleep.wake_words or [])
            if str(word).strip()
        ]
        if not words:
            return False
        if self.world.sleep.wake_requires_mention and not (ctx.is_mentioned or ctx.is_private):
            return False  # 没 @ 她的闲聊不能把她弄醒
        text = ctx.text or ""
        return any(word in text for word in words)

    def _wake_note_text(self, ctx: MessageContext) -> str:
        """被叫醒时给提示词的一句话。

        重点是别让她"只顾着醒"：同一条消息里交代的事也要安排成动作。
        """

        note = (
            "你刚被叫醒，可以迷糊一点；但对方如果在同一条消息里交代了要做的事，"
            "先把那件事写成动作，再回一句话。"
        )
        if self._wake_leftover(ctx.text or ""):
            note += "对方不只是叫你起来，还交代了事情。"
        return note

    def _wake_leftover(self, text: str) -> str:
        """去掉唤醒词和标点之后，这条消息还剩什么（用来判断是不是还交代了事）。"""

        result = text or ""
        for word in self.world.sleep.wake_words or []:
            word = str(word).strip()
            if word:
                result = result.replace(word, "")
        cleaned = "".join(
            char for char in result if not char.isspace() and char not in "，。！？、,.!?~～…:：;；"
        )
        return cleaned

    @staticmethod
    def _take_wake_note(state: WorldState) -> str:
        """取走「刚被叫醒」这句提示（取走即失效，避免每轮都提）。"""

        if not state.wake_note or state.world_time > state.wake_note_until:
            state.wake_note = ""
            return ""
        note = state.wake_note
        state.wake_note = ""
        return note

    def _sleep_reply_text(self, state: WorldState, ctx: MessageContext) -> str:
        text = str(self.world.sleep.reply_text or "").strip()
        if not text:
            return ""
        return self.render_template(
            text,
            state,
            self.node(state.node_id),
            PlannedAction(type="say", target=ctx.user_id),
        ).strip()

    def _sleep_reply_on_cooldown(self, state: WorldState) -> bool:
        minutes = max(0, int(self.world.sleep.reply_cooldown_minutes))
        if minutes <= 0 or not state.sleep_reply_at:
            return False
        return (self._now() - float(state.sleep_reply_at)) < minutes * 60

    def _startled_config(self):
        return getattr(self.world.sleep, "startled", None)

    def _agency_history_stamps(self, state: WorldState) -> list[float]:
        """历史上每一次"没照做"的时间戳（照做那几次不记，记了只会把窗口撑爆）。"""

        stamps: list[float] = []
        for item in list(getattr(state, "agency_history", None) or []):
            if not isinstance(item, dict):
                continue
            if str(item.get("mode") or "comply") == "comply":
                continue
            try:
                stamps.append(float(item.get("at") or 0.0))
            except (TypeError, ValueError):
                continue
        return stamps

    def _agency_own_intention(self, state: WorldState, now: float) -> str:
        """她手头那条还没过期、还没收尾的打算（空串 = 没有打算，一切照常）。"""

        intention = normalize_intention(getattr(state, "intention", None))
        if not intention or intention["state"] in INTENTION_TERMINAL_STATES:
            return ""
        try:
            expires = float(intention.get("expires_at") or 0.0)
        except (TypeError, ValueError):
            expires = 0.0
        if expires and float(now) >= expires:
            return ""
        return str(intention.get("text") or "").strip()

    def _agency_is_familiar(self, profile: Any) -> bool:
        """熟人判据：挂上了至少一档关系，或者好感到了线（陌生人只许协商）。"""

        if profile is None:
            return False
        try:
            if int(getattr(profile, "level_index", 0) or 0) >= 1:
                return True
        except (TypeError, ValueError):
            pass
        try:
            affinity = float(getattr(profile, "affinity", 0.0) or 0.0)
        except (TypeError, ValueError):
            return False
        return affinity >= agency_rules.AGENCY_FAMILIAR_AFFINITY

    def _agency_gate(
        self,
        state: WorldState,
        parsed: Any,
        profile: Any,
        *,
        now: float,
    ) -> agency_rules.AgencyDecision:
        """这一轮她怎么执行他的请求（**只读状态**：不写库、不改动作）。

        改动作在 :meth:`_agency_apply`，写库在 :meth:`_record_agency_choice`——
        分开是为了让判定能被单测直接钉住（给它一个 state、一个 parsed 就够）。
        """

        try:
            kind = agency_rules.normalize_kind(getattr(parsed, "request_kind", ""))
            warnings = list(getattr(parsed, "warnings", None) or [])
            try:
                energy = float(getattr(state, "energy", 0.6))
            except (TypeError, ValueError):
                energy = 0.6
            busy, _ = self._is_action_genuinely_busy(state)
            stamps = self._agency_history_stamps(state)
            # 频率窗口由这里筛：纯函数只认"窗口里那几次"，它自己拿不到 now
            recent = self._agency_recent_stamps(state, now)
            days_since_last = (
                max(0.0, (float(now) - max(stamps)) / 86400.0) if stamps else 999.0
            )
            user_id = str(getattr(profile, "user_id", "") or "")
            seed = f"{state.session_id}|{int(float(now))}|{kind}|{len(stamps)}"
            decision = agency_rules.decide_agency(
                request_kind=kind,
                is_owner=self.is_owner(user_id) if user_id else False,
                is_familiar=self._agency_is_familiar(profile),
                energy=energy,
                busy=busy,
                own_intention=self._agency_own_intention(state, now),
                recent_modes=recent,
                days_since_last=days_since_last,
                rng_seed=seed,
                splittable=agency_rules.splittable_request(
                    getattr(parsed, "request_expect", "")
                ),
                had_failures=bool(warnings),
            )
            return self._agency_refine(
                decision, parsed, seed=seed, days_since_last=days_since_last
            )
        except Exception as exc:  # noqa: BLE001 —— 判定失败必须当"照做"，不能弄丢这一轮
            self._log("debug", f"自主选择判定失败，按「照做」处理：{exc}")
            return agency_rules.AgencyDecision("comply", "no_trigger")

    def _agency_refine(
        self,
        decision: agency_rules.AgencyDecision,
        parsed: Any,
        *,
        seed: Any,
        days_since_last: float,
    ) -> agency_rules.AgencyDecision:
        """把算出来的 ``ask_first`` 落回现实：没真问就照做，真有动作就只做一部分。

        只改 ``ask_first``（其它档位原样返回）：求助 / 急事 / 本轮有失败 / 频率闸都在
        :func:`core.agency.decide_agency` 里更早返回，这里根本碰不到它们。

        改档之后措辞按新档位重挑（``ask_first`` 那句是反问，套到 ``partial`` 上会变成
        一个没人回答的问句）；``comply`` 一律空 note，省得往提示词里塞一句没兑现的交代。
        任何异常都退回原决定：这一轮宁可没有脾气，也不能丢。
        """

        if decision.mode != "ask_first":
            return decision
        try:
            actions = list(getattr(parsed, "actions", None) or [])
            mode, reason = agency_rules.refine_for_actions(
                mode=decision.mode,
                action_types=[
                    str(getattr(item, "type", "") or "") for item in actions
                ],
                say_text=self._agency_say_text(actions),
            )
            if mode == decision.mode:
                return decision
            note = ""
            if mode != "comply":
                rng = random.Random(f"{agency_rules.AGENCY_SEED_PREFIX}|{seed}|{mode}")
                note = agency_rules.pick_note(
                    rng, mode, days_since_last=days_since_last
                )
            return replace(
                decision, mode=mode, reason=reason or decision.reason, note=note
            )
        except Exception as exc:  # noqa: BLE001 —— 细化失败就用原判定
            self._log("debug", f"自主选择的细化没走成，按原判定处理：{exc}")
            return decision

    @staticmethod
    def _agency_say_text(actions: Sequence[Any]) -> str:
        """这一轮她说出口的话（``say`` 的 messages / content 拼起来；取不到就空串）。"""

        lines: list[str] = []
        for item in actions:
            if str(getattr(item, "type", "") or "") != "say":
                continue
            messages = getattr(item, "messages", None) or []
            if isinstance(messages, str):
                messages = [messages]
            try:
                lines.extend(str(line) for line in messages if str(line).strip())
            except TypeError:  # 不是可迭代的：当没说
                continue
            content = str(getattr(item, "content", "") or "").strip()
            if content:
                lines.append(content)
        return " ".join(lines)

    def _lookup_action_cfg(self, action_type: str) -> Any:
        name = str(action_type or "").strip()
        if not name:
            return None
        world = getattr(self, "world", None)
        actions_map = getattr(world, "actions", None)
        if isinstance(actions_map, dict):
            return actions_map.get(name)
        if isinstance(actions_map, list):
            for item in actions_map:
                if getattr(item, "id", None) == name or (isinstance(item, dict) and item.get("id") == name):
                    return item
        return None

    def _is_action_genuinely_busy(self, state: WorldState) -> tuple[bool, str]:
        cur_act = getattr(state, "current_action", None)
        cur_plan = getattr(state, "current_plan", None)
        act_type = str(
            (cur_act.get("type") if isinstance(cur_act, dict) else getattr(cur_act, "type", ""))
            if cur_act
            else ""
        ).strip()
        cfg = self._lookup_action_cfg(act_type) if act_type else None
        return agency_rules.is_action_genuinely_busy(cur_act, cur_plan, cfg)

    def _is_agency_exempt_action(self, action_type: str) -> bool:
        """联网搜索与所有瞬时轻动作（duration_ticks<=0 或 tool_flow=='search'）不受 agency 裁剪。"""
        name = str(action_type or "").strip()
        if not name:
            return False
        if name == "search_web":
            return True
        cfg = self._lookup_action_cfg(name)
        if cfg is not None:
            flow = (cfg.get("tool_flow") if isinstance(cfg, dict) else getattr(cfg, "tool_flow", "")) or ""
            if str(flow).strip().lower() == "search":
                return True
            duration = cfg.get("duration_ticks", 0) if isinstance(cfg, dict) else getattr(cfg, "duration_ticks", 0)
            try:
                if int(duration or 0) <= 0:
                    return True
            except (TypeError, ValueError):
                pass
        return False

    def _agency_apply(
        self,
        parsed: Any,
        decision: agency_rules.AgencyDecision,
        *,
        extra_notes: list[str] | None = None,
    ) -> tuple[list[str], list[str]]:
        """按决定裁 ``parsed.actions``；返回 (留下了哪些类型, 剔掉了哪些类型)。

        ``comply`` 一个动作都不动（回归口径：照做路径与改动之前逐条相同）。
        联网搜索类动作始终豁免，不被事后裁剪。
        """

        actions = list(getattr(parsed, "actions", None) or [])
        if decision.mode == "comply" or not actions:
            return [], []
        types = [str(getattr(item, "type", "") or "") for item in actions]
        keep, drop = agency_rules.agency_keep_indexes(types, decision.mode)
        if drop:
            exempt = [idx for idx in drop if self._is_agency_exempt_action(types[idx])]
            if exempt:
                keep = sorted(set(keep) | set(exempt))
                drop = [idx for idx in drop if idx not in exempt]
        if extra_notes is not None and decision.note and drop:
            extra_notes.append(decision.note)
        if len(keep) == len(actions):
            return list(types), []
        parsed.actions = [actions[index] for index in keep]
        return [types[index] for index in keep], [types[index] for index in drop]

    @staticmethod
    def _agency_visible_actions(
        parsed: Any, actions: list[Any]
    ) -> list[Any]:
        """裁完之后这一轮真正要执行的动作：只认 ``parsed.actions`` 里还在的那些。

        按**对象身份**比，不从 ``parsed`` 重建：在它之前的闸（"被吵醒只准说话"）
        可能已经把这一轮减过一次，重建会把那些动作放回来。
        """

        still_here = {id(item) for item in (getattr(parsed, "actions", None) or [])}
        return [item for item in actions if id(item) in still_here]

    async def _record_agency_choice(
        self,
        state: WorldState,
        decision: agency_rules.AgencyDecision,
        *,
        kind: str,
        kept: list[str] | None = None,
        dropped: list[str] | None = None,
        actions_before: list[str] | None = None,
        actions_after: list[str] | None = None,
        request: str = "",
        intention_id: str = "",
        outcome: TickOutcome | None = None,
    ) -> None:
        """记一笔自主选择：状态里留最近 20 条（频率闸吃它），再加一条 ``event_log``。

        T12 Step 2 多带三样东西：

        - ``actions_before`` / ``actions_after``：拦截点（``handle_reply``）在
          :meth:`_agency_apply` **之前**与**之后**各取一份动作指纹（见
          :meth:`_agency_action_signature`）。两个都给了且**逐项相等**时，这条
          ``agency_choice`` 一个字都不写——动作没变的"选择"是假证据，宁可不记。
        - ``request``：他让她做的那句话（截 40 字），给编辑器卡片认门。
        - ``intention_id``：这一笔选择发生在哪条打算下面（没有就空串）。

        照做也进 :attr:`WorldState.agency_choices` 流水账（卡片要显示"最近十次怎么选的"），
        但**不进** ``agency_history``：那份只喂 7 天频率闸，记满照做会把窗口撑爆。

        写失败只 WARN：这一笔账不该把已经做完的那一轮回复弄丢。
        """

        now = float(self._now())
        has_diff = actions_before is not None and actions_after is not None
        before = list(actions_before or []) if has_diff else []
        after = list(actions_after or []) if has_diff else []
        changed = bool(has_diff and before != after)
        item = {
            "at": now,
            "mode": decision.mode,
            "kind": str(kind or ""),
            "reason": decision.reason,
        }
        if has_diff:
            item["changed"] = changed
            item["request"] = str(request or "")
            if decision.note:
                item["note"] = str(decision.note)
        try:
            if decision.mode != "comply":
                history = [
                    dict(row)
                    for row in (getattr(state, "agency_history", None) or [])
                    if isinstance(row, dict)
                ]
                history.append({key: item[key] for key in ("at", "mode", "kind", "reason")})
                state.agency_history = history[-agency_rules.AGENCY_HISTORY_MAX :]
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"自主选择的历史没记上：{exc}")
        try:
            choices = [
                dict(row)
                for row in (getattr(state, "agency_choices", None) or [])
                if isinstance(row, dict)
            ]
            choices.append(dict(item))
            state.agency_choices = choices[-AGENCY_CHOICES_MAX:]
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"自主选择的流水没记上：{exc}")
        if decision.mode != "comply" and decision.note:
            self._agency_note_alternative(state, decision.note)
        if has_diff and not changed:
            # 动作一模一样：这一轮其实没被改，写 agency_choice 就是假证据。
            # 但这里同时也是"她嘴上照做、手上不动"的唯一现场，补一条轻量事件
            # （不改返回值、不动 agency_history，写失败也只 debug）。
            await self._note_agency_unmet(
                state,
                decision,
                kind=item["kind"],
                actions_before=before,
                actions_after=after,
                outcome=outcome,
            )
            return
        payload: dict[str, Any] = {
            "mode": decision.mode,
            "kind": item["kind"],
            "reason": decision.reason,
            "note": decision.note,
            "kept_actions": list(kept or []),
            "dropped_actions": list(dropped or []),
        }
        if changed:
            payload.update(
                {
                    "request": str(request or ""),
                    "actions_before": before,
                    "actions_after": after,
                    "intention_id": str(intention_id or ""),
                }
            )
        try:
            await self._log_event(
                state,
                "agency_choice",
                payload,
                outcome=outcome,
                silent=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"自主选择的日志没写上：{exc}")

    async def _note_agency_unmet(
        self,
        state: WorldState,
        decision: agency_rules.AgencyDecision,
        *,
        kind: str,
        actions_before: list[str] | None = None,
        actions_after: list[str] | None = None,
        outcome: TickOutcome | None = None,
    ) -> None:
        """T12 可观测：她「嘴上照做、手上不动」时补一条 ``agency_unmet``。

        这条路径以前什么都不写：:meth:`_record_agency_choice` 在"动作前后一模一样"
        时直接 return（那是对的，动作没变的 ``agency_choice`` 是假证据），可它同时
        也是"她答应了却什么也没做"的唯一现场——``event_log`` 里查不到，只能翻
        ``state.agency_choices``。这里只补一条**观测**事件：不改
        :meth:`_record_agency_choice` 的返回值语义，也不碰 ``agency_history`` 计数。

        三个条件同时成立才写，免得刷屏：

        * 这一轮本来就该照做（``AGENCY_UNMET_MODES``）；
        * 他确实在让她做事（``kind`` ∈ ``AGENCY_UNMET_KINDS``）；
        * ``actions_after`` 里除了 say / think / wait 之外**没有任何实际动作**
          （动作指纹形如 ``"类型:描述"``，只取冒号前的类型判）。

        同一会话同一 ``reason`` 10 分钟内只写一条（键与 ``_idle_skip`` 同一个写法：
        ``(会话, reason) -> 上次写的时刻``）。任何一步出错都只 ``debug``：
        可观测绝不该挡住已经做完的那一轮回复。
        """

        try:
            mode = str(getattr(decision, "mode", "") or "")
            if mode not in AGENCY_UNMET_MODES:
                return
            if str(kind or "") not in AGENCY_UNMET_KINDS:
                return
            signed = [str(item or "") for item in (actions_after or [])]
            actual = [
                item.split(":", 1)[0].strip() for item in signed if item.strip()
            ]
            if any(item and item not in AGENCY_VERBAL_ACTION_TYPES for item in actual):
                return
            # 会话键取**这一轮真正回话的会话**（``outcome.home()``），没有 outcome 才退回
            # 状态所属：组里几个会话共用一份她，挨个记才能看出"她把哪个群晾着"。
            session = str(getattr(state, "session_id", "") or "")
            if outcome is not None:
                try:
                    session = str(outcome.home() or "") or session
                except Exception:
                    pass
            reason = str(getattr(decision, "reason", "") or "")
            now = float(self._now())
            buckets = getattr(self, "_agency_unmet_at", None)
            if not isinstance(buckets, dict):
                # 老对象 / 测试替身没有这个格子：现补一个，不抛
                buckets = {}
                self._agency_unmet_at = buckets
            key = (session, reason)
            last = buckets.get(key)
            if last is not None and now - float(last) < AGENCY_UNMET_THROTTLE_SECONDS:
                return
            buckets[key] = now
            await self._log_event(
                state,
                "agency_unmet",
                {
                    "mode": mode,
                    "kind": str(kind or ""),
                    "reason": reason,
                    "actions_before": list(actions_before or []),
                    "actions_after": list(actions_after or []),
                    "session": session,
                },
                outcome=outcome,
                silent=True,
                target=session,
            )
        except Exception as exc:  # noqa: BLE001 —— 可观测不该挡住主流程
            self._log("debug", f"写 agency_unmet 失败：{exc}")

    def _refresh_intention(self, state: WorldState, now: float) -> bool:
        """tick 收尾时把**过期的**打算清掉——不再自动给她补一条新的。

        T12 Step 2 修：这里原来会从 ``own_topics``（她自己记着的事）里挑最新的一条
        转成"她打算做的事"。可 ``own_topics`` 常常只是聊天里冒出的半句技术细节、或者
        一句客气话，于是系统替她"想"出一条她根本没打算做的计划，10 拍后判
        ``no_progress`` 放弃，冷却过了再立一条——live 上每约 30 分钟一对
        ``proposed → abandoned`` 的空转，源头就在这一步。

        现在打算只有一个来源：她自己在本轮回复里说的（顶层 ``intent`` 字段，见
        :meth:`_note_self_intention`）。``own_topics`` 照旧进提示词当背景
        （``topic_steer.candidates`` 里 ``own_topic`` 那一条），只是不再变成打算。

        返回值恒为 ``False``（没有"补上了新打算"这回事了），签名留着是因为 tick 第 8
        步的调用方与老测试都按布尔结果用。
        """

        try:
            current = dict(getattr(state, "intention", None) or {})
            if not current:
                return False
            try:
                expires = float(current.get("expires_at") or 0.0)
            except (TypeError, ValueError):
                expires = 0.0
            if not expires or float(now) < expires:
                return False
            # 过期即清：昨天的打算今天不该还挡在她和别人中间
            state.intention = {}
            return False
        except Exception as exc:  # noqa: BLE001
            self._log("debug", f"过期的打算没清掉：{exc}")
            return False

    @staticmethod
    def _agency_topic_at(item: dict[str, Any]) -> float:
        """``own_topics`` 某一项的时间（读不出来当 0，排序用）。"""

        try:
            return float(item.get("at") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _agency_own_topic_text(item: Mapping[str, Any]) -> str:
        """``own_topics`` 某一项的正文，口径和"立打算"时一致（来源键才稳定）。"""

        return agency_rules.clip_text(item.get("text"), agency_rules.AGENCY_INTENTION_CHARS)

    @staticmethod
    def _agency_topic_source(text: str) -> str:
        """``own_topic`` 的**稳定来源键**：只认正文，不认带时间戳的 ``id``。

        同一句话过一会儿又被提起，文本一样、``id`` 和时间戳却都会变；来源键必须落在
        正文上，"冷却期"才认得出这跟刚放弃的是同一件事（live 里正是同一句在循环）。
        """

        return f"own_topic:{text}"

    @staticmethod
    def _agency_intention_source(intention: Mapping[str, Any]) -> str:
        """一条打算的来源键：优先读记录里的 ``source``，老数据/旧日志按字段现推。"""

        explicit = str(intention.get("source") or "").strip()
        if explicit:
            return explicit
        origin = str(intention.get("origin") or "").strip() or "unknown"
        commitment = str(intention.get("commitment_id") or "").strip()
        if origin == "promise" and commitment:
            return f"promise:{commitment}"
        body = " ".join(str(intention.get("text") or "").split())
        return f"{origin}:{body}"

    def _agency_intention_quiet(self) -> dict[str, float]:
        """进程内"这条来源最近说过/放弃过"的时刻表（懒建，单测不跑 ``__init__`` 也能用）。"""

        table = getattr(self, "_intention_quiet_at", None)
        if not isinstance(table, dict):
            table = {}
            self._intention_quiet_at = table
        return table

    def _agency_intention_quieted(
        self,
        state: WorldState,
        source: str,
        text: str,
        to: str,
        now: float,
        window: float,
    ) -> bool:
        """``window`` 秒之内，这条来源是不是已经有过一条 ``to`` 状态。

        先查内存表（重启后失效，但够挡住同一进程内的刷屏），再回头看
        ``state.intention_log`` 里最近的流水账：老记录没有 ``source`` 字段，就按正文认。
        表里过窗的旧账顺手清掉，免得这张表跟着会话数无限长。
        """

        quiet = self._agency_intention_quiet()
        key = f"{getattr(state, 'session_id', '')}|{source}|{to}"
        horizon = float(now) - max(float(window), self._AGENCY_INTENTION_QUIET_SECONDS)
        for stale in [item for item, at in quiet.items() if float(at) < horizon]:
            quiet.pop(stale, None)
        stamp = quiet.get(key)
        if stamp is not None and 0.0 <= float(now) - float(stamp) < float(window):
            return True
        for row in reversed(list(getattr(state, "intention_log", None) or [])):
            if not isinstance(row, Mapping) or str(row.get("to") or "") != str(to):
                continue
            try:
                at = float(row.get("at") or 0.0)
            except (TypeError, ValueError):
                continue
            if not 0.0 <= float(now) - at < float(window):
                continue
            logged = str(row.get("source") or "").strip()
            if logged:
                if logged == source:
                    return True
                continue
            if (
                " ".join(str(row.get("text") or "").split())
                == " ".join(str(text or "").split())
            ):
                return True
        return False

    def _agency_intention_mark_quiet(
        self, state: WorldState, source: str, to: str, now: float
    ) -> None:
        key = f"{getattr(state, 'session_id', '')}|{source}|{to}"
        self._agency_intention_quiet()[key] = float(now)

    def _agency_intention_cooling(
        self, state: WorldState, source: str, text: str, now: float
    ) -> bool:
        """这条来源刚被放弃过吗（放弃后的 :attr:`_AGENCY_INTENTION_COOLDOWN` 秒内不许自动再立）。"""

        return self._agency_intention_quieted(
            state, source, text, "abandoned", now, self._AGENCY_INTENTION_COOLDOWN
        )

    def _agency_intention_lived(self, intention: Mapping[str, Any], now: float) -> bool:
        """这条打算"活过至少一拍"了吗：**推进过**（``rounds>=1``）**且**活了 90 秒。

        T12 Step 2 修：原来是"或"——只要 ``rounds>=1`` 就放行，而 ``rounds`` 以前
        只要她手上有**任何**动作就会 +1（见 :meth:`_agency_intention_progress`），
        于是 90 秒的下限形同虚设，一条她压根没动过的打算第 10 拍就被判 ``no_progress``。
        现在必须是"真的为这条打算推进过"（哪怕只推了一格）并且确实活了 90 秒：
        刚立下就放弃的打算会一直留着，直到她真动手或者 TTL 到期。

        ``created_at`` 缺失（手改存档 / 极老记录）时年龄不可知，就只按年龄这一条判：
        没有证据说她"刚立下"，不拦。
        """

        try:
            rounds = int(intention.get("rounds") or 0)
        except (TypeError, ValueError):
            rounds = 0
        try:
            created = float(intention.get("created_at") or 0.0)
        except (TypeError, ValueError):
            created = 0.0
        if created <= 0.0:
            return True
        return rounds >= 1 and float(now) - created >= self._AGENCY_INTENTION_MIN_AGE

    @staticmethod
    def _agency_intention_id(text: str, now: float) -> str:
        """一条打算的身份证：立下的时刻 + 内容摘要（不引随机数，重放也稳定）。"""

        digest = hashlib.sha1(str(text or "").encode("utf-8")).hexdigest()[:6]
        return f"int-{int(float(now or 0.0))}-{digest}"

    def _agency_new_intention(
        self,
        *,
        text: Any,
        kind: str,
        origin: str,
        now: float,
        target: str = "",
        ttl: float = agency_rules.AGENCY_INTENTION_TTL,
        **extra: Any,
    ) -> dict[str, Any]:
        """造一条带生命周期的打算（``state="proposed"``，计数器归零）。

        只造 dict、不写任何地方：写进 ``state.intention`` 是调用方的事（tick 里补打算、
        待办到点提醒两处都走这里，免得生命周期字段两边写岔）。
        """

        body = agency_rules.clip_text(text, agency_rules.AGENCY_INTENTION_CHARS)
        record: dict[str, Any] = {
            "text": body,
            "kind": str(kind or "plan"),
            "target": str(target or ""),
            "origin": str(origin or "unknown"),
            "state": "proposed",
            "rounds": 0,
            "idle_ticks": 0,
            "alternative": "",
            "created_at": float(now),
            "expires_at": float(now) + float(ttl),
            "fulfilled_at": 0.0,
            "id": self._agency_intention_id(body, now),
        }
        record.update({key: value for key, value in extra.items() if value is not None})
        if not str(record.get("source") or "").strip():
            # 来源键（own_topic 正文 / promise 的 commitment_id）：生命周期里"同一件事"
            # 的稳定身份，冷却和事件去重都靠它，id 里带时间戳不能拿来当键。
            record["source"] = self._agency_intention_source(record)
        return record

    def _agency_intention_retired_until(
        self, state: WorldState, text: Any, now: float
    ) -> float:
        """B：这句话还在退休期里吗——返回解禁时刻（不在退休期 / 到期了返回 ``0.0``）。

        退休表是 ``state.intention_retired``（``{text_hash: until}``）；读坏了就当
        "没退休"，绝不因为这道闸把回复链路弄断。
        """

        try:
            return intention_policy.retired_until(
                getattr(state, "intention_retired", None), text, now=float(now)
            )
        except Exception as exc:  # noqa: BLE001
            self._log("debug", f"退休期没查成：{exc}")
            return 0.0

    def _agency_retire_intention(
        self, state: WorldState, text: Any, now: float
    ) -> dict[str, float]:
        """B：把这句话写进退休表（``now + 24h``），顺手清过期、超 50 条裁最旧的。"""

        try:
            table = intention_policy.retire(
                getattr(state, "intention_retired", None), text, now=float(now)
            )
            state.intention_retired = table
            return table
        except Exception as exc:  # noqa: BLE001
            self._log("debug", f"退休期没写上：{exc}")
            return {}

    async def _note_self_intention(
        self,
        state: WorldState,
        text: Any,
        *,
        session_id: str = "",
        now: float = 0.0,
    ) -> bool:
        """C（T12 Step 2 修）：她自己说"我要去做某件事" → 立一条 ``source="self"`` 的打算。

        以前这一步是系统替她做的（从 ``own_topics`` 里猜），于是"她惦记的事"和"她打算
        做的事"混成一件。现在只认她自己说出口的那句话（reply JSON 顶层 ``intent``）：
        ``kind`` 由 :func:`intention_policy.classify_kind` 粗分（``plan`` / ``promise``），
        ``source`` 是 ``self:<正文>``，冷却与事件去重都靠它。

        三道闸都保留（B 的退休期**不**对显式来源网开一面——同一句话反复立了又放，
        不管是谁说的都算空转）：手头那条还没收尾就不覆盖、退休期内不许立、来源刚被
        放弃过（30 分钟）也不立。全程 fail-soft，任何岔子都只是"这轮没有打算"。
        """

        try:
            body = intention_policy.clean_intent(
                text, agency_rules.AGENCY_INTENTION_CHARS
            )
            if not body or intention_policy.is_empty_talk(body):
                return False
            stamp = float(now or self._now())
            current = dict(getattr(state, "intention", None) or {})
            if (
                current
                and str(current.get("state") or "") not in INTENTION_TERMINAL_STATES
            ):
                try:
                    expires = float(current.get("expires_at") or 0.0)
                except (TypeError, ValueError):
                    expires = 0.0
                if not expires or stamp < expires:
                    # 手上那条还没收尾：不覆盖，不然 rounds 永远归零、永远"刚立下"
                    return False
            if self._agency_intention_retired_until(state, body, stamp) > stamp:
                self._log("debug", f"这句话还在退休期里，先不立：{body}")
                return False
            source = f"self:{body}"
            if self._agency_intention_cooling(state, source, body, stamp):
                self._log("debug", f"这句话刚被放弃过，先不立：{body}")
                return False
            record = self._agency_new_intention(
                text=body,
                kind=intention_policy.classify_kind(body),
                origin="self",
                now=stamp,
                target="",
                source=source,
                session_id=str(session_id or ""),
            )
            if not record.get("text"):
                return False
            state.intention = record
            # 立下的那一刻记一条 ``proposed``：live 的日志就靠这一对
            # proposed → kept/abandoned 判断"她到底有没有真去做"。
            await self._note_intention_state(
                state, record, previous="", to="proposed", reason="self", now=stamp
            )
            return True
        except Exception as exc:  # noqa: BLE001 —— 新来源出岔子绝不影响这一轮回复
            self._log("debug", f"她自己说的打算没立上：{exc}")
            return False

    @staticmethod
    def _agency_action_signature(actions: Any) -> list[str]:
        """这一轮要执行的动作的**紧凑指纹**：``类型:描述``。

        给 ``agency_choice`` 的 ``actions_before`` / ``actions_after`` 用：两个列表
        逐项相等就是"这一轮其实没被改"，那种事件一条都不写（宁可少一条，也不要假证据）。
        描述取 ``desc`` → ``intent`` → ``content`` 第一个非空的，截 24 字，够认出是哪条。
        """

        signature: list[str] = []
        for item in actions or ():
            if isinstance(item, Mapping):
                kind = str(item.get("type") or "").strip()
                desc = str(
                    item.get("desc") or item.get("intent") or item.get("content") or ""
                ).strip()
            else:
                kind = str(getattr(item, "type", "") or "").strip()
                desc = str(
                    getattr(item, "desc", "")
                    or getattr(item, "intent", "")
                    or getattr(item, "content", "")
                    or ""
                ).strip()
            if not kind:
                continue
            signature.append(f"{kind}:{desc[:24]}" if desc else kind)
        return signature

    def _agency_current_intention_id(self, state: WorldState) -> str:
        """现在这条打算的 id（没有 / 已收尾就是空串）。"""

        try:
            intention = normalize_intention(getattr(state, "intention", None))
            if not intention or not intention_is_active(intention):
                return ""
            return str(intention.get("id") or "")
        except Exception as exc:  # noqa: BLE001 —— 只为拼一条日志，读不出来就当没有
            self._log("debug", f"打算的 id 没读出来：{exc}")
            return ""

    def _agency_note_alternative(self, state: WorldState, note: str) -> None:
        """她这一轮没照做、给了一句交代 → 把这句话记成这条打算的"另一条路"。

        设计稿 §6 要求"让步之后要给出替代方案"。这句话本来就在
        :class:`~core.agency.AgencyDecision` 的 ``note`` 里（"等会儿再做"这种），
        以前只随回复飘走、不落在状态里；这里把它挂到当前打算上，卡片与下一次
        判定都看得到。没有正主（没打算 / 已收尾）就什么都不做——不凭空造一条。
        """

        text = str(note or "").strip()
        if not text:
            return
        try:
            intention = normalize_intention(getattr(state, "intention", None))
            if not intention or not intention_is_active(intention):
                return
            intention["alternative"] = text
            state.intention = intention
        except Exception as exc:  # noqa: BLE001 —— 记账失败不能影响回复
            self._log("debug", f"替代方案没记上：{exc}")

    def _agency_recent_stamps(self, state: WorldState, now: float) -> list[float]:
        """7 天窗口里"没照做"的那几次（频率闸与状态面板吃同一份）。"""

        return [
            stamp
            for stamp in self._agency_history_stamps(state)
            if 0.0 <= float(now) - stamp <= agency_rules.AGENCY_WINDOW_SECONDS
        ]

    def _agency_intention_progress(
        self, state: WorldState, intention: dict[str, Any]
    ) -> tuple[bool, str]:
        """这一拍她有没有在动：返回 ``(在不在动, 为什么)``。

        只用**现成的**信号，不新增任何计时器：

        1. 手上正忙着（``current_action`` / ``current_plan``）：**一直算在动**——
           忙本身就是她在过日子；这里故意不按"同一件动作持续了几拍"来判：读一本书
           要二十拍，按拍数判会把一条正做着的打算硬生生放弃掉。
           但**只有与这条打算对得上**的那一下才算推进（``rounds+1``）：T12 Step 2 修
           之前是"换个动作就算动手了"，于是任何动作都能把 ``rounds`` 抬到 1，
           90 秒的年龄下限当场失效（见 :meth:`_agency_intention_lived`）；
        2. 那条 ``own_topic`` 又被提起（``at`` 比立下时更新）——她在惦记这件事。

        对得上的判定在纯函数 ``intention_policy.matches_intention`` 里（正文与动作
        ``type/desc``、计划步骤分词求交集），这里只负责取签名和记 ``last_sig``。

        "在动但对不上"返回 ``(True, "")``：她没闲着，所以 ``idle_ticks`` 归零、状态
        ``kept``，但这一拍不算她为这条打算做了什么。两条都不成立才算"没动"：
        ``idle_ticks`` 加一，攒够 :attr:`_AGENCY_INTENTION_IDLE_TICKS` 就按 abandoned 收尾。
        """

        text = str(intention.get("text") or "")
        kind = str(intention.get("kind") or "")
        action = getattr(state, "current_action", None)
        plan = getattr(state, "current_plan", None)
        signature = ""
        matched = False
        if isinstance(action, Mapping) and action:
            action_type = str(action.get("type") or "")
            desc = str(action.get("desc") or "")
            signature = f"A|{action_type}|{desc}"
            matched = intention_policy.matches_intention(
                text, f"{action_type} {desc}", "", kind=kind, action_type=action_type
            )
        elif plan:
            step = ""
            if isinstance(plan, Mapping):
                step = str(plan.get("current_step") or plan.get("step") or "")
            else:
                step = str(getattr(plan, "current_step", "") or "")
            signature = f"P|{step}"
            matched = intention_policy.matches_intention(text, "", step, kind=kind)
        if signature:
            if signature != str(intention.get("last_sig") or ""):
                intention["last_sig"] = signature
                return True, ("开始动手了" if matched else "")
            return True, ""
        source_at = 0.0
        try:
            source_at = float(intention.get("source_at") or 0.0)
        except (TypeError, ValueError):
            source_at = 0.0
        baseline = max(source_at, float(intention.get("created_at") or 0.0))
        text = str(intention.get("text") or "")
        for item in getattr(state, "own_topics", None) or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("text") or "") != text:
                continue
            if self._agency_topic_at(item) > baseline:
                return True, "那件事又被提起了"
        return False, ""

    async def _note_intention_state(
        self,
        state: WorldState,
        intention: Mapping[str, Any],
        *,
        previous: str,
        to: str,
        reason: str = "",
        now: float = 0.0,
    ) -> dict[str, Any]:
        """记一次意图生命周期变化：状态里留一条流水账，``event_log`` 写一条轻量事件。

        两处都 fail-soft：这个功能是"观测"，观测失败绝不能把已经做完的那一轮弄丢。
        ``proposed`` / ``abandoned`` 按来源去重（同一来源 30 分钟一条），避免"立了又放"
        把事件日志刷成一条河；流水账本身照记，``kept → fulfilled/expired`` 也照旧每次都写。
        """

        source = self._agency_intention_source(intention)
        record = {
            "at": float(now or self._now()),
            "id": str(intention.get("id") or ""),
            "text": str(intention.get("text") or ""),
            "source": source,
            "from": str(previous or ""),
            "to": str(to or ""),
            "reason": str(reason or ""),
        }
        quiet = str(to or "") in self._AGENCY_INTENTION_QUIET_STATES
        duplicated = quiet and self._agency_intention_quieted(
            state, source, record["text"], record["to"], record["at"], self._AGENCY_INTENTION_QUIET_SECONDS
        )
        if quiet and not duplicated:
            self._agency_intention_mark_quiet(state, source, record["to"], record["at"])
        try:
            log = [
                dict(row)
                for row in (getattr(state, "intention_log", None) or [])
                if isinstance(row, dict)
            ]
            log.append(record)
            state.intention_log = log[-AGENCY_INTENTION_LOG_MAX:]
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"打算的流水账没记上：{exc}")
        if duplicated:
            return record
        try:
            await self._log_event(
                state,
                "intention_state",
                {
                    "id": record["id"],
                    "text": record["text"],
                    "from": record["from"],
                    "to": record["to"],
                    "reason": record["reason"],
                    "rounds": int(intention.get("rounds") or 0),
                },
                silent=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"打算的日志没写上：{exc}")
        return record

    async def _sweep_intention(
        self, state: WorldState, now: float
    ) -> list[dict[str, Any]]:
        """tick 收尾那一下：给手上这条打算结账（到期 / 兑现 / 连拍没推进）。

        就挂在 ``_tick_session`` 第 8 步 ``_refresh_intention`` **之前**：同一把会话锁、
        同一个 ``now``，先结旧账再补新打算——不新增后台线程，也不额外读库。

        - ``expired``：``expires_at`` 到点（``own_topics`` 那套过期语义搬过来）；
        - ``fulfilled``：由现成机制先标好（待办 ``close_commitment(done)``、或者
          ``own_topic_done`` 划掉她自己的事），这里只负责记一笔再清空；
        - ``abandoned``：连续 :attr:`_AGENCY_INTENTION_IDLE_TICKS` 拍没有推进。

        返回这一拍的（至多一条）变化记录，方便调用方/单测直接断言。
        """

        transitions: list[dict[str, Any]] = []
        try:
            raw = getattr(state, "intention", None)
            current = normalize_intention(raw)
            if not current:
                if raw:
                    state.intention = {}  # 没有 text 的垃圾值：清掉，别一直躺着
                return transitions
            stamp = float(now)
            previous = str(current.get("state") or "proposed")
            action = ""
            reason = ""
            if previous in INTENTION_TERMINAL_STATES:
                action = previous
                reason = str(current.get("close_reason") or "closed")
            elif current.get("expires_at") and stamp >= float(current["expires_at"]):
                action = "expired"
                reason = "ttl"
            else:
                moving, progress = self._agency_intention_progress(state, current)
                if moving:
                    current["idle_ticks"] = 0
                    if progress:
                        current["rounds"] = int(current.get("rounds") or 0) + 1
                    action = "kept"
                    reason = progress or "still_busy"
                else:
                    current["idle_ticks"] = int(current.get("idle_ticks") or 0) + 1
                    if (
                        current["idle_ticks"] >= self._AGENCY_INTENTION_IDLE_TICKS
                        and self._agency_intention_lived(current, stamp)
                    ):
                        action = "abandoned"
                        reason = "no_progress"
                        # B（T12 Step 2 修）：连拍没推进而放弃的那句话退休 24 小时，
                        # 别让它在下一拍又被立起来（来源 30 分钟冷却拦不住"同一句话"）。
                        self._agency_retire_intention(state, current.get("text"), stamp)
            if action in INTENTION_TERMINAL_STATES:
                current["state"] = action
                if action == "fulfilled":
                    current["fulfilled_at"] = stamp
                    # 兑现了自己的小打算：给轻正反馈（带每日最多 3 次防刷分上限）与完成余韵
                    day_key = self.world_day_key(stamp)
                    recent_done = sum(
                        1
                        for item in (getattr(state, "recent_events", None) or ())
                        if isinstance(item, dict)
                        and item.get("kind") == "intention_done"
                        and str((item.get("detail") or {}).get("day") or "") == day_key
                    )
                    if recent_done < 3:
                        self.dynamics.apply_event(state, "intention_done", now=stamp)
                        state.add_event(
                            "intention_done",
                            {"day": day_key, "text": str(current.get("text") or "")[:40]},
                        )
                    done_text = " ".join(str(current.get("text") or "").split())[:30]
                    if done_text:
                        state.event_digest = [
                            *list(getattr(state, "event_digest", None) or []),
                            f"刚把「{done_text}」做完了，心里挺踏实。",
                        ][-6:]
                state.intention = {}
                record = await self._note_intention_state(
                    state, current, previous=previous, to=action, reason=reason, now=stamp
                )
                transitions.append(record)
                return transitions
            if action == "kept":
                current["state"] = "kept"
                state.intention = current
                # 只有"第一次开始推进"值得记一条：之后每换一件动作都记会把日志刷满
                if previous != "kept":
                    record = await self._note_intention_state(
                        state,
                        current,
                        previous=previous,
                        to="kept",
                        reason=reason,
                        now=stamp,
                    )
                    transitions.append(record)
                return transitions
            # 没推进、没到期：把计数存回去就完事（不写日志，不然每拍一条）
            state.intention = current
            return transitions
        except Exception as exc:  # noqa: BLE001 —— 结账出错不许影响这一拍
            self._log("warning", f"打算的结算没走成：{exc}")
            return transitions

    def _mark_own_topic_intention(self, state: WorldState, *, now: float) -> bool:
        """她把自己那件事划掉了 → 这条 ``plan`` 打算就算**被后续动作兑现**。

        只在"没有别的 ``own_topic`` 还在说同一件事"时才结账：同一条打算可能同时挂着
        两件事，划掉一件不代表另一件也做完了。这里只改状态不写日志——日志由下一拍的
        :meth:`_sweep_intention` 统一记（那一拍才在会话锁里、也才有 ``now``）。
        """

        try:
            current = normalize_intention(getattr(state, "intention", None))
            if not current or current["state"] in INTENTION_TERMINAL_STATES:
                return False
            if current["kind"] != "plan":
                return False
            text = current["text"]
            for item in getattr(state, "own_topics", None) or []:
                if isinstance(item, dict) and str(item.get("text") or "") == text:
                    return False
            current["state"] = "fulfilled"
            current["fulfilled_at"] = float(now)
            current["close_reason"] = "own_topic_done"
            state.intention = current
            return True
        except Exception as exc:  # noqa: BLE001 —— 划事那一步出岔子不能挡住回复
            self._log("debug", f"打算的兑现没记上：{exc}")
            return False

    def agency_section(self, state: WorldState, *, now: float | None = None) -> dict[str, Any]:
        """「她自己的打算」那一块：当前意图 + 最近十次选择 + 本周让位几次。

        编辑器卡片和 ``/vw status`` 读的是同一份快照（``snapshot()`` 里挂 ``agency``），
        不新增任何接口。读失败一律给空面板：面板空着总好过整页 500。
        """

        stamp = float(now if now is not None else self._now())
        try:
            intention = normalize_intention(getattr(state, "intention", None))
            panel: dict[str, Any] | None = None
            if intention and intention_is_active(intention):
                strength = intention_strength(intention, stamp)
                panel = {
                    "id": intention["id"],
                    "text": intention["text"],
                    "kind": intention["kind"],
                    "state": intention["state"],
                    "state_label": intention_state_label(intention["state"]),
                    "origin": intention["origin"],
                    "origin_label": intention_origin_label(intention["origin"]),
                    "strength": round(strength, 3),
                    "strength_label": intention_strength_label(strength),
                    "created_at": intention["created_at"],
                    "expires_at": intention["expires_at"],
                    "fulfilled_at": intention["fulfilled_at"],
                    "rounds": intention["rounds"],
                    "alternative": intention["alternative"],
                }
            recent: list[dict[str, Any]] = []
            for row in getattr(state, "agency_choices", None) or []:
                if not isinstance(row, dict):
                    continue
                mode = str(row.get("mode") or "comply")
                recent.append(
                    {
                        "kind": "choice",
                        "at": float(row.get("at") or 0.0),
                        "mode": mode,
                        "mode_label": AGENCY_MODE_LABELS.get(mode, mode),
                        "reason": str(row.get("reason") or ""),
                        "request": str(row.get("request") or ""),
                        "note": str(row.get("note") or ""),
                        "changed": bool(row.get("changed")),
                    }
                )
            for row in getattr(state, "intention_log", None) or []:
                if not isinstance(row, dict):
                    continue
                recent.append(
                    {
                        "kind": "intention",
                        "at": float(row.get("at") or 0.0),
                        "state": str(row.get("to") or ""),
                        "state_label": intention_state_label(row.get("to")),
                        "text": str(row.get("text") or ""),
                        "reason": str(row.get("reason") or ""),
                    }
                )
            recent.sort(key=lambda item: float(item.get("at") or 0.0), reverse=True)
            return {
                "intention": panel,
                "recent": recent[:10],
                "yield_week": len(self._agency_recent_stamps(state, stamp)),
                "yield_total": len(self._agency_history_stamps(state)),
            }
        except Exception as exc:  # noqa: BLE001 —— 面板读不出来不许影响 /vw status
            self._log("debug", f"打算面板没读出来：{exc}")
            return {"intention": None, "recent": [], "yield_week": 0, "yield_total": 0}

    def _startled_active(self, state: WorldState) -> bool:
        """现在是不是在"被吵醒的迷糊窗口"里（这段时间她还算睡着）。"""

        return int(state.startled_until or 0) > int(state.world_time or 0)

    def _note_sleep_noise(self, state: WorldState, ctx: MessageContext) -> None:
        """记一笔"睡着时被吵"：滑动窗口里的条数，以及有几次是冲她来的。"""

        config = self._startled_config()
        if config is None or not bool(getattr(config, "enabled", True)):
            return
        now = self._now()
        window = max(60.0, float(getattr(config, "window_minutes", 5) or 5) * 60)
        if not state.sleep_noise_at or now - float(state.sleep_noise_at) > window:
            state.sleep_noise_at = now
            state.sleep_noise_count = 0
            state.sleep_named_count = 0
        state.sleep_noise_count = int(state.sleep_noise_count or 0) + 1
        named = bool(ctx.is_mentioned or ctx.is_private)
        if not named:
            # 没 @ 她，但喊了她的名字也算冲她来的
            named = self._named_at_her(state, ctx.text or "")
        if named:
            state.sleep_named_count = int(state.sleep_named_count or 0) + 1

    def _named_at_her(self, state: WorldState, text: str) -> bool:
        """她自己的名字出现在消息里没有（用来判断这条是不是冲她来的）。"""

        body = text or ""
        names = [
            str(name)
            for name in (
                self.world.bot_name,
                state.bot_base_nickname,
            )
            if str(name or "").strip()
        ]
        return any(name in body for name in names)

    def _startled_threshold(self, state: WorldState) -> int:
        config = self._startled_config()
        if config is None:
            return 0
        if str(state.state) == STATE_NAPPING:
            return max(1, int(getattr(config, "noise_threshold_nap", 5) or 5))
        return max(1, int(getattr(config, "noise_threshold", 8) or 8))

    async def _maybe_startle_wake(
        self, state: WorldState, ctx: MessageContext
    ) -> bool:
        """吵到位了就"迷糊惊醒"一次；返回 True 表示这条消息放行让她回。"""

        config = self._startled_config()
        if config is None or not bool(getattr(config, "enabled", True)):
            return False
        if not self._is_asleep(state):
            return False
        if self._startled_active(state):
            # 已经在窗口里：只放"冲她来的"那几条过去，别的照旧挡着——
            # 刷屏的人不该因为她在半睡半醒就把每一句都塞给她
            return bool(
                ctx.is_mentioned
                or ctx.is_private
                or self._named_at_her(state, ctx.text or "")
            )
        max_times = max(0, int(getattr(config, "max_per_sleep", 1) or 0))
        if int(state.startled_count or 0) >= max_times:
            return False
        # 刚睡着那一段不惊醒：那时候最沉，也正撞上第一次记忆整理
        started = int(state.sleep_started_at or 0)
        skip_ticks = max(0, int(getattr(config, "skip_first_minutes", 30) or 0)) * 60
        if started and skip_ticks:
            elapsed = max(0, int(state.world_time or 0) - started) * int(self.tick_seconds)
            if elapsed < skip_ticks:
                return False
        named = int(state.sleep_named_count or 0)
        threshold = self._startled_threshold(state)
        if named >= max(1, int(getattr(config, "named_threshold", 2) or 2)):
            reason = f"被连着叫了 {named} 次"
        elif int(state.sleep_noise_count or 0) >= threshold:
            reason = f"群里 {int(state.sleep_noise_count)} 条消息吵得厉害"
        else:
            return False
        await self._startle(state, ctx, reason=reason)
        return True

    async def _startle(self, state: WorldState, ctx: MessageContext, *, reason: str) -> None:
        """把"被吵醒"落到状态上：**不打断睡眠**，只开一个能说话的窗口。"""

        config = self._startled_config()
        quality = getattr(self.world.sleep, "quality", None)
        awake_ticks = max(1, int(getattr(config, "awake_minutes", 3) or 3)) * 60
        state.startled_until = int(state.world_time) + max(
            1, int(round(awake_ticks / max(1.0, float(self.tick_seconds))))
        )
        state.startled_count = int(state.startled_count or 0) + 1
        state.sleep_noise_count = 0
        state.sleep_named_count = 0
        state.sleep_noise_at = 0.0
        penalty = abs(float(getattr(config, "energy_penalty", 0.05) or 0.0))
        if penalty:
            state.energy = max(0.0, float(state.energy) - penalty)
        # 起床气只留给"被吵醒"：有人专门叫她（@、私聊、喊名字）时，她是**被找的人**，
        # 半睡半醒、迷糊、慢一点就够了——正常陪聊不该被她演绎成"刚醒就冲人发脾气"。
        aimed = bool(
            ctx.is_mentioned
            or ctx.is_private
            or self._named_at_her(state, ctx.text or "")
        )
        if not aimed:
            self._set_grumpy(
                state,
                minutes=int(getattr(config, "grumpy_minutes", 15) or 0),
                valence=float(getattr(config, "grumpy_valence", -0.05) or 0.0),
                affect=float(getattr(config, "grumpy_affect", 0.06) or 0.0),
                note="你刚被吵醒，还在起床气里",
            )
        else:
            # 上一段"起床气"的注记别留到这一次：这一次是有人专门找她，
            # 留着旧注记就会把她写成"被叫醒还在生气"。
            state.grumpy_until = 0
            state.grumpy_note = ""
        if aimed:
            state.startled_note = (
                "你刚才被叫醒了，现在是半睡半醒：有人专门找你，"
                "只用「说话」回一两句，语气迷糊、慢一点、声音软一点；"
                "**不要安排任何别的动作**，回完就接着睡，别把话题铺开。"
            )
        else:
            state.startled_note = (
                "你刚才被吵醒了，现在是半睡半醒：只用「说话」回一两句，"
                "语气迷糊、可以带点起床气，偶尔打错一两个字也正常；"
                "**不要安排任何别的动作**，回完就接着睡，别把话题铺开。"
            )
        state.add_event("startled", {"by": ctx.user_id, "reason": reason})
        await self._log_event(
            state,
            "startled",
            {
                "user": ctx.user_name or ctx.user_id or "有人",
                "reason": reason,
                "aimed": aimed,
                "awake_minutes": int(getattr(config, "awake_minutes", 3) or 3),
                "energy_penalty": penalty,
            },
        )
        self._log("info", f"[virtual_world] 她在睡觉，被吵醒了一次（{reason}）")

    def _set_grumpy(
        self,
        state: WorldState,
        *,
        minutes: int,
        valence: float,
        affect: float,
        note: str,
    ) -> None:
        """挂一段起床气：调效价 / 心潮，并在提示词里说清她这会儿是什么状态。"""

        if minutes <= 0:
            return
        ticks = max(1, int(round(minutes * 60 / max(1.0, float(self.tick_seconds)))))
        state.grumpy_until = max(
            int(state.grumpy_until or 0), int(state.world_time) + ticks
        )
        state.grumpy_note = note
        self.dynamics.apply_effects(
            state,
            {"valence": _signed(valence), "affect": _signed(affect)},
            world=self.world,
            now=self._now(),
        )

    def sleep_notes(self, state: WorldState) -> list[str]:
        """睡着被吵醒 / 起床气这几句临时说明（提示词用，过期自动失效）。"""

        notes: list[str] = []
        # 「等会儿再睡」的延迟窗口：他说了再待一会儿，她也答应了——
        # 这段时间别催他、别提睡觉；已经困了的话就是"半睡档"：软、慢、迷糊，但不睡过去。
        delayed = state.sleep_delayed
        delay_left = self.sleep_delay_minutes(state) if delayed else 0
        # 只有真的在临睡期才说"困得不行"：只看那一步揣没揣着会出大问题——
        # 她要是从别的路躺下了（被动回合里她自己说要睡），揣着的那一步没人清，
        # 这句提示就会一直挂着，精力满着也会一天到晚说"我好困"。
        if str(getattr(state, "state", "")) == STATE_DROWSY and not state.is_sleeping:
            if delayed:
                # 半睡档：她困得不行，但答应了再待一会儿，所以只是软下来，不许真睡
                notes.append(
                    f"你已经困得不行了，但他刚说了「等会儿再睡」，你答应了再陪他一会儿"
                    f"（大约还有 {delay_left} 分钟）：**说话短、慢、软，断断续续的**，"
                    "可以含含糊糊地撒娇、赖着不走；**别提睡觉、别催他、也别自己睡过去**。"
                )
            else:
                # 临睡期：她已经困得不行了，只是还没躺下
                notes.append(
                    "你现在困得不行了（正要睡）：**说话短、断断续续、迷迷糊糊的**——"
                    "可以只说半句、只说一个词、或者说到一半就没下文；别安排事情、别长篇解释，"
                    "也别主动挑话题。"
                )
        elif delayed:
            notes.append(
                f"他刚说了「等会儿再睡」，你答应了再待一会儿（大约还有 {delay_left} 分钟）："
                "这段时间**别催他、别主动提睡觉**，也不用急着安排去睡的事。"
            )
        if self._startled_active(state) and state.startled_note:
            notes.append(state.startled_note)
        elif int(state.startled_until or 0) and int(state.startled_until) <= int(
            state.world_time or 0
        ):
            state.startled_note = ""
        if int(state.grumpy_until or 0) > int(state.world_time or 0):
            note = state.grumpy_note or "你现在有点起床气"
            notes.append(
                f"{note}：说话短一点、耐心少一点，别主动撒娇示好，也别急着安排大事。"
            )
        elif state.grumpy_note:
            state.grumpy_note = ""
        return notes

    def _should_drowse(self, state: WorldState, definition: ActionDef, *, skip_drowsy: bool = False) -> bool:
        """这一步是不是"夜里睡前"——要不要先进入临睡期。

        只有**睡整觉**（不是小睡）走这一套，而且一天最多一次（回笼觉就直接躺）。
        极端保护的强制补觉不拖：那是她已经透支了。
        """

        if skip_drowsy or definition.id != "sleep":
            return False
        if not bool(getattr(self.world.sleep, "drowsy", True)):
            return False
        if str((active_plan(state) or {}).get("source") or "") == "forced":
            return False
        if state.state == STATE_DROWSY or state.drowsy_sleep_step:
            return False
        return str(state.drowsy_day or "") != self.world_day_key(self._now())

    async def _enter_drowsy(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        definition: ActionDef,
        action: PlannedAction,
        depth: int,
    ) -> None:
        """进入临睡期：把"真的睡"那一步先揣着，先迷糊一会儿。

        这一段她还在（能回消息、会说晚安），等安静下来才真的躺下。
        """

        now = self._now()
        payload = (
            action.model_dump(mode="json")
            if hasattr(action, "model_dump")
            else asdict(action)
        )
        state.drowsy_sleep_step = dict(payload or {})
        state.drowsy_started_world_time = int(state.world_time or 0)
        state.drowsy_started_at = float(now)
        state.drowsy_day = self.world_day_key(now)
        state.current_action = None
        state.state = STATE_DROWSY
        state.add_event("drowsy", {"action": definition.id})
        await self._log_event(
            state,
            "drowsy",
            {
                "action": definition.id,
                "note": (
                    f"困了，先临睡一会儿（安静 {int(getattr(self.world.sleep, 'drowsy_minutes', 5) or 5)} "
                    f"分钟、最多 {int(getattr(self.world.sleep, 'drowsy_max_minutes', 30) or 30)} 分钟后去睡）"
                ),
            },
            outcome=outcome,
        )
        # 睡前这一段：要不要说声晚安，由她自己定（发给谁、发不发都行）
        await self._maybe_say_goodnight(state, node, outcome)

    async def _drowsy_tick(
        self, state: WorldState, node: NodeDef | None, outcome: TickOutcome
    ) -> None:
        """临睡期的一拍：够安静了（或者拖太久了）就真的去睡。"""

        if not state.drowsy_sleep_step:
            # 没揣着那一步（老存档 / 中途被清）：就当它结束了
            state.state = STATE_IDLE
            state.drowsy_started_world_time = 0
            state.drowsy_started_at = 0.0
            return
        if state.sleep_delayed:
            # 「等会儿再睡」的延迟窗口：就这么挂着——人已经软下来了（临睡期的语气还在），
            # 但不许真睡过去，不然外面的互动（接触、开场景）一条都进不来。
            # 窗口一过，下面那两条判断照旧：安静够了 / 拖太久了，就真的去睡。
            return
        config = self.world.sleep
        quiet_minutes = max(1, int(getattr(config, "drowsy_minutes", 5) or 5))
        max_minutes = max(quiet_minutes, int(getattr(config, "drowsy_max_minutes", 30) or 30))
        ticks = max(1, int(round(max_minutes * 60 / max(1.0, self.tick_seconds))))
        elapsed = max(0, int(state.world_time or 0) - int(state.drowsy_started_world_time or 0))
        now = self._now()
        started_at = float(state.drowsy_started_at or 0.0)
        wall_elapsed = (now - started_at) if started_at > 0 else 0.0
        # "安静了多久"从进临睡期的这一刻算起，不能被更早的那次发言提前满足
        base = max(started_at, float(state.last_user_activity_at or 0.0))
        idle_seconds = now - base
        if elapsed >= ticks or wall_elapsed >= max_minutes * 60:
            await self._go_to_sleep(state, node, outcome, reason="拖太久了，去睡吧")
            return
        if idle_seconds >= quiet_minutes * 60:
            await self._go_to_sleep(state, node, outcome, reason="安静下来了，去睡吧")

    async def _go_to_sleep(
        self, state: WorldState, node: NodeDef | None, outcome: TickOutcome, *, reason: str
    ) -> None:
        """临睡期结束：把揣着的那一步睡觉真的执行掉。"""

        step = dict(state.drowsy_sleep_step or {})
        state.drowsy_sleep_step = {}
        state.drowsy_started_world_time = 0
        state.drowsy_started_at = 0.0
        state.state = STATE_IDLE
        pending = peek_step(state)
        if isinstance(pending, dict) and str(pending.get("action") or "") == "sleep":
            # 把留在计划头上的同款睡觉步划掉，避免睡醒后又睡一遍
            advance(state)
        definition = self.world.action_map().get("sleep")
        if not step or definition is None:
            return
        outcome.notes.append(reason)
        # 存的是 PlannedAction 的字段（``type``），这里换回计划步骤的写法（``action``）
        action = self._step_to_action({**step, "action": step.get("type") or "sleep"})
        # 这一步已经在临睡期里"等过了"：直接睡（skip_drowsy）
        await self._execute_actions(
            state,
            node,
            outcome,
            [action],
            depth=0,
            autonomous=True,
            from_plan=False,
            skip_drowsy=True,
        )

    async def _execute_transient_speech_plan(
        self,
        state: WorldState,
        node: NodeDef | None,
        outcome: TickOutcome,
        plan: dict[str, Any],
        *,
        allow_drowsy: bool = False,
    ) -> None:
        """只执行临时告别/问候里的说话步骤，不顶掉原有的后续计划，也不卡死临睡期。"""

        speech_steps = [
            dict(step)
            for step in (plan.get("steps") or [])
            if isinstance(step, dict) and str(step.get("action") or "") in ("say", "share")
        ]
        if not speech_steps:
            return
        temp_plan = dict(plan)
        temp_plan["steps"] = speech_steps
        temp_plan["current_step"] = 0
        self._freeze_plan_target(
            state, outcome, temp_plan, fallback=outcome.session_id or state.session_id
        )
        previous_plan = state.current_plan
        await self._register_plan_executions(temp_plan)
        state.current_plan = temp_plan
        try:
            for _ in range(len(speech_steps)):
                if state.current_plan is not temp_plan:
                    break
                before_index = int(temp_plan.get("current_step", 0))
                if peek_step(state) is None:
                    break
                await self._tick_plan(
                    state, node, outcome, depth=0, allow_drowsy=allow_drowsy
                )
                if (
                    state.current_plan is temp_plan
                    and int(temp_plan.get("current_step", 0)) == before_index
                ):
                    break
            if state.current_plan is temp_plan:
                await self._cancel_plan_executions(temp_plan)
                state.current_plan = None
        finally:
            if state.current_plan is None and previous_plan is not None:
                state.current_plan = previous_plan

    async def _maybe_say_goodnight(
        self, state: WorldState, node: NodeDef | None, outcome: TickOutcome
    ) -> bool:
        """睡前一次机会：要不要说晚安、发给谁——**由她自己决定**，也可以不发。"""

        if not bool(getattr(self.world.sleep, "goodnight", True)) or self.llm is None:
            return False
        if str(state.goodnight_day or "") == self.world_day_key(self._now()):
            return False
        now = self.local_now()
        hint = (
            f"这会儿你困得不行，正准备睡（现在是 {now.strftime('%H:%M')}，{period_of(now.hour)}）。\n"
            "**要不要说声晚安，由你自己决定**：\n"
            "- 想发就写一条 `say`，写清 `send_to`——发给谁、发到哪个会话都看你："
            "想单独跟谁道晚安就发他的私聊，想让大家都看到就发群里，"
            "也可以分别给几个人各发一条；\n"
            "- **不想发就什么都不写**（返回空 actions）：今天没人理你、你懒得开口、"
            "或者白天刚聊过，都可以不说，不会被记成「没礼貌」；\n"
            "- 要说就说得短一点、迷迷糊糊的（「睡了啊…明天再聊」「困死了，先躺了」），"
            "别写小作文，也别挨个点名问候。\n"
            "你手边能说话的地方见上面的「你能说话的地方」。"
        )
        plan = await self._ask_llm_for_plan(state, node, outcome, force=True, hint=hint)
        speech_steps = [
            step
            for step in ((plan or {}).get("steps") or [])
            if isinstance(step, dict) and str(step.get("action") or "") in ("say", "share")
        ]
        if plan is None or not speech_steps:
            # 她决定不说了：记一笔，今天不再问
            state.goodnight_day = self.world_day_key(self._now())
            await self._log_event(state, "goodnight", {"said": False}, outcome=outcome)
            return False
        state.goodnight_day = self.world_day_key(self._now())
        await self._execute_transient_speech_plan(
            state, node, outcome, plan, allow_drowsy=True
        )
        await self._log_event(
            state,
            "goodnight",
            {"said": True, "note": str(plan.get("reason") or "")[:80]},
            outcome=outcome,
        )
        return True

    async def _maybe_say_goodmorning(
        self, state: WorldState, node: NodeDef | None, outcome: TickOutcome
    ) -> bool:
        """睡醒后一次机会：要不要说早安、发给谁——同样由她自己决定。"""

        if not bool(getattr(self.world.sleep, "goodmorning", True)) or self.llm is None:
            return False
        if str(state.goodmorning_day or "") == self.world_day_key(self._now()):
            return False
        state.goodmorning_day = self.world_day_key(self._now())
        now = self.local_now()
        hint = (
            f"你刚睡醒（现在是 {now.strftime('%H:%M')}，{period_of(now.hour)}）。\n"
            "**要不要说声早安，由你自己决定**：\n"
            "- 想发就写一条 `say` 并写清 `send_to`：单独跟谁说就发私聊，想让大家都看到就发群里；\n"
            "- **不想发就什么都不写**（返回空 actions）——刚醒还没缓过来、或者昨天没人接你的话，"
            "都可以不主动冒头；\n"
            "- 要说就短一点、带着刚醒的迷糊（「早…」「醒了，有点渴」），别写成问候模板。\n"
            "你手边能说话的地方见上面的「你能说话的地方」。"
        )
        plan = await self._ask_llm_for_plan(state, node, outcome, force=True, hint=hint)
        if plan is None or not self.plan_speaks(plan):
            await self._log_event(state, "goodmorning", {"said": False}, outcome=outcome)
            return False
        if state.current_plan is not None:
            await self._execute_transient_speech_plan(state, node, outcome, plan)
        else:
            outcome.session_id = self._freeze_plan_target(
                state, outcome, plan, fallback=state.session_id
            )
            await self._apply_plan(state, node, outcome, plan)
            await self._tick_plan(state, node, outcome, depth=0)
        await self._log_event(
            state,
            "goodmorning",
            {"said": True, "note": str(plan.get("reason") or "")[:80]},
            outcome=outcome,
        )
        return True

    def _apply_wake_quality(
        self, state: WorldState, *, slept_minutes: float, startled: int = 0
    ) -> None:
        """睡整觉结束时的结算：睡饱 -> 清爽；没睡够 / 被吵过 -> 起床气。"""

        config = getattr(self.world.sleep, "quality", None)
        if config is None or not bool(getattr(config, "enabled", True)):
            return
        full = max(1, int(getattr(config, "full_minutes", 360) or 360))
        if slept_minutes >= full and not startled:
            self.dynamics.apply_effects(
                state,
                {
                    "valence": _signed(
                        float(getattr(config, "rested_valence", 0.08) or 0.0)
                    ),
                    "affect": _signed(
                        float(getattr(config, "rested_affect", -0.05) or 0.0)
                    ),
                },
                world=self.world,
                now=self._now(),
            )
            return
        if slept_minutes >= full:
            # 睡够了但中途被吵醒：算不上起床气，清爽也打个折
            self.dynamics.apply_effects(
                state,
                {
                    "valence": _signed(
                        round(
                            float(getattr(config, "rested_valence", 0.08) or 0.0) / 3, 4
                        )
                    ),
                    "affect": _signed(
                        round(
                            abs(float(getattr(config, "rested_affect", -0.05) or 0.0)) / 2,
                            4,
                        )
                    ),
                },
                world=self.world,
                now=self._now(),
            )
            self._set_grumpy(
                state,
                minutes=int(getattr(config, "grumpy_minutes", 30) or 0),
                valence=0.0,
                affect=0.0,
                note="你睡够了，但中途被吵醒过，还有点没缓过来",
            )
            return
        self._set_grumpy(
            state,
            minutes=int(getattr(config, "grumpy_minutes", 30) or 0),
            valence=float(getattr(config, "grumpy_valence", -0.12) or 0.0),
            affect=float(getattr(config, "grumpy_affect", 0.10) or 0.0),
            note="你没睡够，这会儿有起床气",
        )

    def sleep_delay_minutes(self, state: WorldState) -> int:
        """「等会儿再睡」还剩多少分钟（不在窗口里就是 0）。"""

        if not state.sleep_delayed:
            return 0
        left = int(state.sleep_delay_until) - int(state.world_time)
        return max(0, int(left * self.tick_seconds // 60))

    def delay_sleep(
        self,
        state: WorldState,
        *,
        minutes: int | float | None = None,
        reason: str = "",
        by: str = "",
    ) -> int:
        """把「她要睡了」往后推一个窗口：返回新的 ``sleep_delay_until``（世界时间 tick）。

        - ``minutes=None`` 用配置里的 ``sleep.delay_minutes``（默认 20 分钟）；
        - 连着说要续期：取"更晚的那个"，不会把已有的窗口缩短；
        - 窗口里规则不排睡觉、日程与 LLM 排的睡觉会被跳过、提示词不催她睡，
          她照样可以是迷迷糊糊的临睡状态（``STATE_DROWSY``）——但不会真的睡过去，
          所以外面的互动（接触、开场景）照常生效；
        - ``reason`` / ``by`` 只用来显示与排查（面板、提示词里说明是谁推迟的）。
        """

        config = self.world.sleep
        try:
            wait = int(minutes) if minutes is not None else int(getattr(config, "delay_minutes", 20) or 20)
        except (TypeError, ValueError):
            wait = int(getattr(config, "delay_minutes", 20) or 20)
        if wait <= 0:
            return int(state.sleep_delay_until or 0)
        ticks = max(1, int(round(wait * 60 / max(1.0, self.tick_seconds))))
        state.sleep_delay_until = max(
            int(state.sleep_delay_until or 0), int(state.world_time) + ticks
        )
        if str(reason or ""):
            state.sleep_delay_reason = str(reason)
        if str(by or ""):
            state.sleep_delay_by = str(by)
        state.add_event(
            "sleep_delay",
            {"minutes": wait, "until": int(state.sleep_delay_until), "reason": str(reason or ""), "by": str(by or "")},
        )
        return int(state.sleep_delay_until)

    def relieve_sleep_pressure(
        self, state: WorldState, amount: int | float | None = None, *, reason: str = ""
    ) -> float:
        """把困意压下去一点（有人跟她说话、被碰一碰、亲密接触）。

        亲密场景优先：他还在跟她待着的时候，困意不该自己涨到阈值把她送进睡眠。
        返回压完之后的困意。
        """

        config = self.world.sleep
        if amount is None:
            try:
                amount = float(getattr(config, "pressure_chat_relief", 0.05) or 0.0)
            except (TypeError, ValueError):
                amount = 0.0
        try:
            delta = max(0.0, float(amount))
        except (TypeError, ValueError):
            delta = 0.0
        if not delta:
            return float(state.sleep_pressure or 0.0)
        state.sleep_pressure = max(0.0, min(1.0, float(state.sleep_pressure or 0.0) - delta))
        return float(state.sleep_pressure)

    def _sleep_delay_hit(self, ctx: MessageContext, state: WorldState) -> str:
        """这句话是不是「等会儿再睡」：命中返回那个词，否则返回 ""。"""

        if self._is_asleep(state):
            # 已经睡着了就没有"再等会儿"可言了——那是叫醒的事，走 wake_words
            return ""
        if self.is_plugin_command(ctx.text):
            return ""
        config = self.world.sleep
        if bool(getattr(config, "delay_requires_mention", True)) and not (
            ctx.is_mentioned or ctx.is_private
        ):
            return ""
        text = str(ctx.text or "")
        if not text:
            return ""
        for word in tuple(getattr(config, "delay_words", ()) or ()):
            key = str(word or "").strip()
            if key and key in text:
                return key
        return ""

    async def _wake_up_state(self, state: WorldState, ctx: MessageContext) -> None:
        """把「被叫醒」落到状态上：停下动作、可选地清掉排队计划、给一段保护期。"""

        config = self.world.sleep
        if config.clear_plan_on_wake:
            await self._cancel_plan_executions(state.current_plan)
        # 被叫醒之前手上那件事就此中止：终态 failed，别在账里挂着
        await self._end_current_action(
            state,
            status=ToolStatus.FAILED,
            reason=f"被{ctx.user_name or '人'}叫醒了，手上的事停在这里",
        )
        # 叫醒这件事**不管手上有没有动作**都要回到 IDLE（临睡期揣着的那一步没有
        # current_action，但 state 还停在 drowsy），所以这里再明确写一次
        state.state = STATE_IDLE
        state.mood_override_until = 0
        # 醒着以后不许再挂着"正要睡"：临睡期的记账、揣着的那一步一起清掉
        state.drowsy_sleep_step = {}
        state.drowsy_started_world_time = 0
        state.drowsy_started_at = 0.0
        if config.clear_plan_on_wake:
            state.current_plan = None
        grace_minutes = max(0, int(config.wake_grace_minutes))
        if grace_minutes:
            grace_ticks = max(1, int(round(grace_minutes * 60 / self.tick_seconds)))
            state.no_sleep_until = max(
                int(state.no_sleep_until), int(state.world_time) + grace_ticks
            )
        # 群名片要立刻从「睡觉中」改回来，所以顺手把冷却清零
        state.last_nickname_update_at = 0.0
        state.add_event("wake_up", {"by": ctx.user_id})
        # 「刚被叫醒」这句提示：接管这一轮会用到，写在状态里统一取
        state.wake_note = self._wake_note_text(ctx)
        state.wake_note_until = int(state.world_time) + 2

    async def should_block_sleep(self, ctx: MessageContext) -> bool:
        """睡着时要不要把这条消息整个挡下来（挡在其它插件之前）。

        默认只挡「没 @ 她」的消息：她被 @ 了、消息是 ``/指令``、或者本来就是私聊，
        都放行给后面的正常流程（@ 她会拿到固定文案，或者命中唤醒词被叫醒）。
        ``sleep.block_scope = all`` 时连「@ 了她但没说唤醒词」的消息也一起挡。
        """

        config = self.world.sleep
        if not config.block_plugins or not self.is_enabled(ctx.session_id):
            return False
        if ctx.is_private:
            return False  # 私聊等同被叫，永远放行
        if self._wake_hit(ctx):
            return False  # 明确叫醒 -> 放行
        if ctx.is_mentioned and config.block_scope != "all":
            return False  # @ 了她但没说唤醒词 -> 交给 sleep_gate 回固定文案
        async with self.session_state(ctx.session_id) as state:
            if not self._is_asleep(state):
                return False
            # 挡下来之前先记一笔：她醒来还得知道群里发生过什么
            self._note_presence(state, ctx)
            # 也是"吵"的一笔：吵到位就把这条放行，让她迷糊回一句（她还算睡着）
            self._note_sleep_noise(state, ctx)
            if await self._maybe_startle_wake(state, ctx):
                return False
            # 睡着的时候群里刷屏，不能每来一条就写一条日志——日志页会被刷爆。
            # 每 10 分钟最多记一条，并带上这段时间一共挡下了多少条。
            now = self._now()
            state.sleep_skip_count = int(state.sleep_skip_count) + 1
            if state.sleep_skip_at and now - float(state.sleep_skip_at) < 600.0:
                return True
            suppressed = int(state.sleep_skip_count)
            state.sleep_skip_count = 0
            state.sleep_skip_at = now
            await self._log_event(
                state,
                "sleep_skip",
                {
                    "user": ctx.user_name or ctx.user_id or "有人",
                    "reason": "她在睡觉，这条消息被整个挡下（其它插件也不会执行）",
                    "count": suppressed,
                },
            )
            return True

    async def sleep_gate(self, ctx: MessageContext) -> SleepReply | None:
        """她在睡觉时挡在回复路径前面的那道门。

        返回 ``None`` 表示照常回复（没在睡，或者这条消息把她叫醒了）；
        否则调用方按返回的 ``mode`` 处理，并且**不要**再交给主人格。
        """

        config = self.world.sleep
        if config.reply_mode == "normal" or not self.is_enabled(ctx.session_id):
            return None
        if not self._passes_safety(ctx.text):
            return None
        async with self.session_state(ctx.session_id) as state:
            if not self._is_asleep(state):
                return None
            if self._wake_hit(ctx):
                return None  # 正常路径会负责叫醒她
            # @ 她 / 私聊也算"吵"：连着来几次就把她吵醒一次，之后三分钟里她能真回话
            self._note_sleep_noise(state, ctx)
            if await self._maybe_startle_wake(state, ctx):
                return None
            if self._startled_active(state):
                return None  # 迷糊窗口里：让她自己回，而不是那句固定文案
            who = ctx.user_name or ctx.user_id or "有人"
            echo = TickOutcome(session_id=ctx.session_id)
            echo.place = ctx.session_id
            if not (ctx.is_mentioned or ctx.is_private):
                await self._log_event(
                    state,
                    "sleep_skip",
                    {"user": who, "reason": "她在睡觉，而且这条消息没 @ 她"},
                    outcome=echo,
                )
                self._queue_echo(ctx.session_id, echo.debug_messages)
                return SleepReply(mode="silent", reason="没在跟她说话")
            if config.reply_mode == "silent":
                await self._log_event(
                    state,
                    "sleep_skip",
                    {"user": who, "reason": "配置成睡觉时保持安静"},
                    outcome=echo,
                )
                self._queue_echo(ctx.session_id, echo.debug_messages)
                return SleepReply(mode="silent", reason="睡觉时保持安静")
            text = self._sleep_reply_text(state, ctx)
            if not text:
                return SleepReply(mode="silent", reason="固定文案是空的")
            if self._sleep_reply_on_cooldown(state):
                await self._log_event(
                    state,
                    "sleep_skip",
                    {"user": who, "reason": "刚回睡觉文案不久，先安静着"},
                    outcome=echo,
                )
                self._queue_echo(ctx.session_id, echo.debug_messages)
                return SleepReply(mode="silent", reason="固定文案还在冷却")
            state.sleep_reply_at = self._now()
            # 睡觉时回的这句也是"被搭话后的回复"，同样要压一压后面的主动搭话
            self.engagement.note_passive_reply(state, tick_seconds=self.tick_seconds)
            await self._log_event(
                state, "sleep_reply", {"user": who, "text": text}, outcome=echo
            )
            self._queue_echo(ctx.session_id, echo.debug_messages)
            return SleepReply(mode="template", messages=[text], reason="她在睡觉")

    async def handle_incoming(self, ctx: MessageContext) -> str | None:
        """处理一条用户消息：非空 = **这条归插件管**，None = 不归我管。

        - 不在白名单 / 内容安全拦截 -> 返回 None（本插件完全不干预，交给宿主；
          接管失败也不会回落成"主人格替她答"）；
        - 计数、状态、日志、"待总结"缓冲这些副作用都在这里完成；
        - 提示词不在这里拼：接管路径自己组装（见 :meth:`handle_reply`）。
        """

        if not self.is_enabled(ctx.session_id):
            return None
        if not self._passes_safety(ctx.text):
            return None

        async with self.session_state(ctx.session_id) as state:
            node = self.node(state.node_id)
            if node is None:
                state.node_id = self.default_node_id()
                node = self.node(state.node_id)

            extra_notes, woke = await self._record_user_message(state, ctx)
            if self._pending_absorb_logs:
                # ``register_incoming`` 是同步的（吞掉重投时只能先记内存），这里补记账：
                # 手上有状态就顺手写掉，省一次开锁
                pending_absorbs = self._take_absorb_logs(ctx.session_id)
                if pending_absorbs:
                    await self._write_absorb_logs(state, pending_absorbs)
            if extra_notes:
                # 「刚被叫醒 / 冷启动」这类临时提示要等真正组装提示词时才写得进去
                # （接管路径在 handle_reply 里组装）：先按会话存着，取走即失效。
                self._incoming_notes[ctx.session_id] = list(extra_notes)
            # 刚被搭话（她马上要回一句）：接下来一段时间别再因为孤独感主动开口
            self.engagement.note_passive_reply(state, tick_seconds=self.tick_seconds)
            if woke:
                echo = TickOutcome(session_id=ctx.session_id)
                echo.place = ctx.session_id
                await self._log_event(
                    state,
                    "wake_up",
                    {"by": ctx.user_name or ctx.user_id},
                    persona_id=ctx.persona_id,
                    outcome=echo,
                )
                self._queue_echo(ctx.session_id, echo.debug_messages)

            # 把这次对话放进"待总结"缓冲：一段聊完或她离开这个地点时，
            # 才让模型把它压成一条记忆（逐条存「谁说了什么」没有信息量）。
            self.note_dialogue(
                state,
                user_id=ctx.user_id,
                name=ctx.user_name or ctx.user_id,
                text=ctx.text,
                persona_id=ctx.persona_id,
            )
            await self._log_event(
                state,
                "user_message",
                {
                    "user": ctx.user_name or ctx.user_id,
                    "wake": ctx.is_wake,
                    "len": len(ctx.text or ""),
                    "text": (ctx.text or "")[:120],
                },
                persona_id=ctx.persona_id,
                place=ctx.session_id,
                origin_session=ctx.session_id,
            )
            return "takeover"

    def note_dialogue(
        self,
        state: WorldState,
        *,
        user_id: str = "",
        name: str = "",
        text: str = "",
        is_self: bool = False,
        persona_id: str = "",
    ) -> None:
        """把一条「她参与的对话」放进待总结缓冲（不立刻写记忆）。"""

        # 用户 m00001 的 M3：折行先按中文规则粘回去（`在海\n滨步道` 不该变 `在海 滨步道`），
        # 再压成一行；英文 / 数字两侧照旧一个空格。
        clean = _one_line_glued(text)
        if not clean:
            return
        if not state.pending_memory:
            state.pending_memory_node = state.node_id
        state.pending_memory.append(
            {
                "user_id": "" if is_self else str(user_id or ""),
                "name": "我" if is_self else str(name or user_id or "有人"),
                "text": _clip_text(clean, 160),
                "is_self": bool(is_self),
                "persona_id": str(persona_id or ""),
                "at": self._now(),
                "world_time": int(state.world_time),
            }
        )
        limit = 60
        if len(state.pending_memory) > limit:
            state.pending_memory = state.pending_memory[-limit:]

    def note_memory_hint(self, state: WorldState, hint: str) -> None:
        """大模型顺手写的一句话总结，作为写记忆时的提示（不会单独成为一条记忆）。"""

        text = _one_line_glued(hint)
        if not text:
            return
        state.memory_hints.append(_clip_text(text, 80))
        if len(state.memory_hints) > 5:
            state.memory_hints = state.memory_hints[-5:]

    def _memory_flush_reason(self, state: WorldState) -> str:
        """这段对话该总结了吗？返回触发原因，空字符串表示再攒攒。"""

        config = self.world.memory
        if not config.dialogue_summary or not state.pending_memory:
            return ""
        if state.memory_flush_wanted:
            return "她换地方了"
        if len(state.pending_memory) >= max(1, int(config.summary_trigger_messages)):
            return "这段对话够长了"
        idle_minutes = max(0, int(config.summary_idle_minutes))
        if idle_minutes:
            last_at = float(state.pending_memory[-1].get("at") or 0.0)
            if last_at and (self._now() - last_at) >= idle_minutes * 60:
                return "这段聊完了"
        return ""

    @staticmethod
    def _fallback_memory_text(entries: list[dict[str, Any]]) -> str:
        """模型不可用时的兜底：把这段对话压成一行，而不是什么都不记。"""

        recent = entries[:6]
        if recent and all(item.get("is_self") for item in recent):
            # 只有她自己：直接留下她自己说的话，别套「我说」那层壳
            own = [
                _clip_text(str(item.get("text") or ""), 50)
                for item in recent
                if str(item.get("text") or "").strip()
            ]
            return _clip_text("；".join(part for part in own if part), 120)
        parts: list[str] = []
        for item in recent:
            text = _clip_text(str(item.get("text") or ""), 40)
            if not text:
                continue
            who = "我" if item.get("is_self") else str(item.get("name") or "有人")
            parts.append(f"{who}说「{text}」")
        if not parts:
            return ""
        return _clip_text("；".join(parts), 120)

    async def flush_pending_memory(self, session_id: str) -> TickOutcome | None:
        """把攒着的对话片段总结成一条记忆（攒够 / 聊完 / 换地点三种触发）。"""

        config = self.world.memory
        if not config.dialogue_summary or not self.is_enabled(session_id):
            return None
        async with self.session_state(session_id) as state:
            reason = self._memory_flush_reason(state)
            if not reason:
                return None
            entries = [dict(item) for item in state.pending_memory]
            hints = list(state.memory_hints)
            node_id = state.pending_memory_node or state.node_id
            persona_id = next(
                (
                    str(item.get("persona_id") or "")
                    for item in reversed(entries)
                    if item.get("persona_id")
                ),
                "",
            )
            mood = state.mood
            affect = float(state.affect)
            valence = float(state.valence)
            state.pending_memory = []
            state.memory_hints = []
            state.pending_memory_node = ""
            state.memory_flush_wanted = False
            state.memory_flush_at = self._now()

        outcome = TickOutcome(session_id=session_id)
        outcome.notes.append(f"总结这段对话（{reason}）")
        summary = ""
        if self.llm is not None:
            where = self.node(node_id)
            system_prompt, prompt = self.prompts.build_memory_summary_prompt(
                node_name=(where.name if where else "") or "",
                lines=[
                    f"{item.get('name') or '有人'}: {item.get('text')}" for item in entries
                ],
                hints=hints,
                max_chars=max(10, int(config.summary_max_chars)),
            )
            reply = await self._ask_llm(session_id, system_prompt, prompt)
            outcome.llm_calls += 1
            summary = self._clean_memory_summary(reply)
        if not summary:
            summary = self._fallback_memory_text(entries)
        if not summary:
            return outcome

        users = [
            str(item.get("user_id"))
            for item in entries
            if item.get("user_id")
        ]
        users = list(dict.fromkeys(users))
        async with self.session_state(session_id) as state:
            echo_marker = await self._event_marker(state)
            self.memory.remember(
                session_id=session_id,
                persona_id=persona_id,
                node_id=node_id,
                content=summary,
                memory_type=INTERACTION,
                related_users=users,
                emotion=mood,
                weight=0.5,
                source="llm" if summary else "runtime",
                affect=affect,
                valence=valence,
            )
            await self._log_event(
                state,
                "memory",
                {"content": summary, "reason": reason, "where": node_id},
            )
            await self._echo_events_since(state, outcome, echo_marker)
        return outcome

    @staticmethod
    def _clean_memory_summary(reply: str | None) -> str:
        """模型有时候会带引号、前缀或者多写几行，这里只取第一句有用的。"""

        # 用户 m00001 的 M1：线上 7 条脏记忆就是这么来的——`在海\n滨步道` 被压成
        # `在海 滨步道`。折行先按中文规则粘回去，再压成一行；英文 / 数字两侧照旧一个空格。
        text = _one_line_glued(reply)
        if not text:
            return ""
        if any(hint in text for hint in MEMORY_REFUSAL_HINTS):
            # 她一个人做事的时候，模型偶尔会反过来"要人名"。
            # 这种话不是记忆，丢掉，让调用方用兜底文案重写一条。
            return ""
        for quote in ("「", "『", '"', "'"):
            if text.startswith(quote) and text.endswith(quote) and len(text) > 2:
                text = text[1:-1]
        text = text.strip("。；;，,")
        return _clip_text(text, 80)

    def _passes_safety(self, text: str) -> bool:
        blocked = self.world.content_safety.blocked_words or []
        if not blocked or not text:
            return True
        return not any(word and word in text for word in blocked)

    @staticmethod
    def command_words(text: str) -> list[str]:
        """把一条指令拆成词：``/vw event h`` 和斜杠被吃掉的 ``vw event h`` 都认。"""

        parts = [item for item in str(text or "").strip().split() if item]
        if not parts:
            return []
        parts[0] = parts[0].lstrip("/／!！").lower()
        return parts

    @classmethod
    def is_plugin_command(cls, text: str) -> bool:
        """是不是「本插件的指令」（``/vw …``）。

        这种消息是管理入口，不是有人在跟她讲话：不能进她的聊天记录，
        否则她会把「/vw event 逛街被跟了」当成"主人讲给我听的一件事"。
        """

        raw = str(text or "").strip()
        body = str(text or "").strip().lower()
        for prefix in ("/vw", "！vw", "!vw", "／vw"):
            if body.startswith(prefix):
                return True
        # AstrBot 在派发指令时会把**开头的斜杠**吃掉：她那边看到的其实是
        # 「vw event h」。光认带斜杠那几种写法挡不住，这里再按「第一个词 + 子命令」认一次，
        # 不然指令会被记成"他刚说的话"，她会一本正经地回一句"你怎么又敲这指令"。
        parts = cls.command_words(raw)
        if not parts or parts[0] not in ("vw", "世界", "virtualworld"):
            return False
        if len(parts) == 1:
            return True
        return parts[1] in cls.PLUGIN_SUBCOMMANDS

    @classmethod
    def is_event_command(cls, text: str) -> bool:
        """``/vw event …``（斜杠被吃掉也算）：这一条是"开一件事"，不是"跟她说话"。"""

        parts = cls.command_words(text)
        return bool(
            len(parts) >= 2
            and parts[0] in ("vw", "世界", "virtualworld")
            and parts[1] in ("event", "事件")
        )

    def bot_names(self, state: WorldState) -> list[str]:
        """她的各种叫法：全局设置里的 Bot 名称 + 当前 / 原始群名片。"""

        names = [
            str(self.world.bot_name or "").strip(),
            str(state.bot_current_nickname or "").strip(),
            str(state.bot_base_nickname or "").strip(),
        ]
        return [name for name in dict.fromkeys(names) if name]

    def remember_hint(self, text: str, *, ctx: MessageContext | None = None) -> str:
        """他说了关于自己的事时，提醒她顺手把这条写进通讯录。

        「记住」这个动作以前藏在七十多个动作的清单里，说明里还写着"日常寒暄不要用"，
        于是实际上几乎没人用它——档案全靠睡前整理补。这里只在真的像"个人信息"的那一轮
        加一句，平时不啰嗦。
        """

        if not bool(getattr(self.world.profile, "enabled", True)):
            return ""
        body = str(text or "")
        if not body or not any(word and word in body for word in self.PROFILE_HINT_WORDS):
            return ""
        who = str(getattr(ctx, "user_id", "") or "").strip()
        target = (
            f"`user` 填他的号码 `{who}`"
            if who
            else "`user` 填他的号码（上面聊天记录里名字后面括号里那串）"
        )
        return (
            "# 顺手记进通讯录\n"
            "他这句里有关于他自己的信息（称呼、喜好、生日、工作、关系这类以后还用得上的事）。\n"
            "回话之外，**再写一个 `remember` 动作**把它记进通讯录："
            f"{target}，`text` 一句话说清是什么，`evidence` 填**他的原话**（必填），"
            "`kind` 选 喜好 / 厌恶 / 习惯 / 基本信息 / 关系 / 约定。\n"
            "只写进 `memory` 是不够的：那是你自己的回忆，不进他的档案，"
            "下次问起你还是答不出来。\n"
            "如果这句只是玩笑、或者他并没有真的说清楚，就别写。\n"
        )

    def reply_addressing(self, state: WorldState, ctx: MessageContext) -> str:
        """这次回复是「对她说」还是「群里在聊、她去插一句」。

        只有 @ 了她、私聊、叫了她的名字，或者紧接着她自己那句话往下说，
        才算对她说；其余一律按插话处理——否则群里随便一句话都会被她当成
        "有人在指使我"，答非所问还会乱做动作。
        """

        if ctx.is_private or ctx.is_mentioned:
            return "direct"
        if ctx.is_soft_wake:
            # 没人 @ 她，但路由判定这句就是冲她说的：按"对她说"处理，
            # 只是提示词里会写清"没人点名"，别写成"有人 @ 你"。
            return "soft"
        text = str(ctx.text or "")
        for name in self.bot_names(state):
            if name and name in text:
                return "direct"
        # 上下文里最后一条通常就是刚记下的这条消息（先记后回），
        # 把它去掉，看前一条是谁说的：她刚说完话就有人接上，多半还在同一个话题里。
        context = self.chat_context(state)
        prior = list(context)
        if prior and not prior[-1].get("is_self"):
            prior = prior[:-1]
        if prior and prior[-1].get("is_self"):
            return "direct"
        return "interject"

    def speech_density_hint(self, state: WorldState, *, direct: bool = False) -> str:
        """「最近话太密」的提示：把事实摆给模型，让她这轮少说多做。

        ``direct``（有人正在跟她说话）时不劝她闭嘴——只提醒别刷屏。
        不然一群人围着逗她，她反而被自己的"话太密"提示按成一句不说，看着就很呆。
        """

        style = getattr(self.world, "reply_style", None)
        if style is None:
            return ""
        window_minutes = max(1, int(getattr(style, "dense_window_minutes", 10) or 10))
        limit = max(1, int(getattr(style, "dense_max_lines", 4) or 4))
        since = self._now() - window_minutes * 60
        mine = [
            item
            for item in state.recent_chat
            if item.get("is_self") and float(item.get("at") or 0) >= since
        ]
        if len(mine) < limit:
            return ""
        if direct:
            return (
                f"# 说话密度提醒\n"
                f"最近 {window_minutes} 分钟里你已经说了 {len(mine)} 句，偏多。"
                "这一轮**照常接话**，但每句短一点、别连着刷："
                "一句能说清就别拆成一串，该回的还是要回。\n"
            )
        return (
            f"# 说话密度提醒\n"
            f"最近 {window_minutes} 分钟里你已经说了 {len(mine)} 句，密度偏高。"
            "这一轮尽量少说话：能只做动作（发呆、走动、戳一下、想事情…）就别开口；"
            "真有必要回一句时，短一点，或者干脆安静地做自己的事。"
        )

    def chat_is_group(self, session_id: str) -> bool:
        """这个会话是不是群聊。续说那条路径拿不到 ctx，所以从会话配置取。"""

        session = self.session_config(session_id)
        return getattr(session, "type", "group") != "private"

    def _group_is_lively(self, state: WorldState, *, now: float | None = None) -> bool:
        """群里这几分钟是不是聊得很热闹（带动一下她的心潮）。"""

        stamp = self._now() if now is None else float(now)
        window = min(300.0, max(60.0, float(self.world.decider.chat_window_minutes) * 60))
        recent = [
            item
            for item in state.recent_chat
            if not item.get("is_self") and stamp - float(item.get("at") or 0.0) <= window
        ]
        need = max(3, int(self.world.decider.min_messages_to_interject) + 2)
        return len(recent) >= need

    def _she_was_hurting(self, state: WorldState, *, user_id: str = "") -> bool:
        """她这会儿是不是真的难受着——决定"被理解"算不算数。

        不设这道门的话，对方随手一句"我懂你"就能加一次心情，那条通道会变成免费回血。
        三个信号随便中一个就算：效价偏低、心里搁着一件事、或者本来就在记他的账。
        """

        if float(state.valence) < 0.45:
            return True
        if str(getattr(state, "heart_knot", "") or "").strip():
            return True
        uid = str(user_id or "")
        if uid:
            try:
                if self.grudge_for(state, uid):
                    return True
            except Exception:
                pass
        return False

    @staticmethod
    def _router_row_fields(row: dict | None) -> dict[str, Any]:
        """路由判定 → 留档字段（认不出就是空 dict）。

        认两种来源：路由给的那一行原始判定（键是 ``directed`` / ``to`` / ``reason``），
        或者**已经盖过章的留档**（键是 ``router_directed`` / ``router_to`` /
        ``router_reason``，渲染时要原样带出去）。两样都没有——比如一条普通聊天记录——
        就返回空 dict，绝不凭空写一个"不是在跟你说话"。

        只写路由自己的字段，**绝不碰** ``addressing``：那个是主模型回完之后自己标的
        （见 :meth:`_mark_reply_addressing`），事后会无条件覆盖，两边各占各的。
        """

        if not isinstance(row, dict):
            return {}
        if "directed" in row:
            directed = bool(row.get("directed"))
            to_value, reason_value = row.get("to"), row.get("reason")
        elif "router_directed" in row:
            directed = bool(row.get("router_directed"))
            to_value, reason_value = row.get("router_to"), row.get("router_reason")
        else:
            return {}
        fields: dict[str, Any] = {"router_directed": directed}
        to = " ".join(str(to_value or "").split())
        if to:
            fields["router_to"] = to[:40]
        reason = " ".join(str(reason_value or "").split())
        if reason:
            fields["router_reason"] = reason[:160]
        return fields

    @staticmethod
    def _router_row_for(ctx: MessageContext) -> dict[str, Any] | None:
        """ctx 上那份判定里属于**这条消息**的那一条（认不出就是 None）。"""

        view = ctx.router if isinstance(ctx.router, dict) else {}
        rows = view.get("batch") if isinstance(view.get("batch"), list) else []
        key = str(ctx.message_id or "").strip()
        if key:
            for row in rows:
                if (
                    isinstance(row, dict)
                    and str(row.get("message_id") or "").strip() == key
                ):
                    return row
        if len(rows) == 1 and isinstance(rows[0], dict):
            return rows[0]
        return None

    @staticmethod
    def _router_line_matches(row: dict, item: dict) -> bool:
        """老平台没有事件身份时，一条判定算不算这条留档的「谁说的 + 正文」。

        正文可能被留档那一步掐短、或带上注释尾巴，所以不比逐字：一边是另一边的
        开头也算同一条（短的那边至少 4 个字）；发言人给得出就必须对得上。
        """

        def same_line(left: Any, right: Any) -> bool:
            left = chat_core_text(str(left or ""))
            right = chat_core_text(str(right or ""))
            if not left or not right:
                return False
            if left == right:
                return True
            short, long = (left, right) if len(left) <= len(right) else (right, left)
            return len(short) >= 4 and long.startswith(short)

        if not same_line(row.get("text"), item.get("text")):
            return False
        uid = str(item.get("user_id") or "")
        sender = str(row.get("sender_id") or "")
        return not uid or not sender or sender == uid

    def _stamp_router_view(
        self, state: WorldState, ctx: MessageContext, recorded: dict | None = None
    ) -> int:
        """按事件身份把意图路由的事前判定盖到对应留档上；返回盖了几条。

        路由一次给的是**整批**判定，而它重投的只有最后一条：前面几条早在到达时就
        留过档了（本插件旁观钩子的优先级比路由高，先记）。所以这里不新建记录，
        只用 ``message_id`` 认领已有那几条补一段标注——正文根本没进这一轮请求的
        那几条，也就只有这份判定能说明它们冲谁说。

        实在拿不到事件身份（老平台）才退回「谁说的 + 正文」，而且**必须认得唯一**：
        同一句话两个人说过就不猜，宁可不标。
        """

        view = ctx.router if isinstance(ctx.router, dict) else {}
        rows = view.get("batch") if isinstance(view.get("batch"), list) else []
        if not rows:
            return 0
        index: dict[str, dict] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("message_id") or "").strip()
            if not key:
                continue
            old = index.get(key)
            # 同一条被发了两次（理论上不该有）：以真正放行的那条为准
            if old is None or (row.get("released") and not old.get("released")):
                index[key] = row
        history = [
            item
            for item in list(state.recent_chat or [])[-self.ROUTER_LOOKBACK :]
            if isinstance(item, dict)
        ]
        stamped = 0
        for item in history:
            key = str(item.get("message_id") or "").strip()
            row = index.get(key) if key else None
            if row is None:
                continue
            item.update(self._router_row_fields(row))
            stamped += 1
        if index:
            return stamped
        # 一条身份都对不上：只可能是老平台，按正文认——一条判定只认一条留档
        claimed: set[int] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            candidates = [
                item
                for item in history
                if id(item) not in claimed and self._router_line_matches(row, item)
            ]
            if len(candidates) != 1:
                continue
            candidates[0].update(self._router_row_fields(row))
            claimed.add(id(candidates[0]))
            stamped += 1
        return stamped

    def _mark_reply_addressing(
        self, state: WorldState, ctx: MessageContext, addressing: str
    ) -> str:
        """把"这句其实是在跟别人说话"记在那条消息上。

        结构化信息（@ 名单、引用对象）只能认出"明说"的情况；一句没有 @ 的
        「你倒是说啊」得靠主模型判。它说是别人就信它：下一轮渲染聊天记录时
        会带上「（这句是冲别人说的，不是在问你）」，免得她再揽一次。
        """

        kind = str(addressing or "")
        if kind not in ("me", "others"):
            return ""
        for item in reversed(list(state.recent_chat or [])[-5:]):
            if not isinstance(item, dict):
                continue
            if str(item.get("user_id")) != str(ctx.user_id or ""):
                continue
            item["addressing"] = kind
            return kind
        return ""

    def _comfort_pulse(
        self, state: WorldState, tone: str, *, user_id: str = ""
    ) -> str:
        """安慰类的口吻走"安抚通道"：不占当天的聊天额度（见 dynamics.soothed）。

        - ``hug``：他哄她、贴一贴——她正低落才算；
        - ``comfort``：他还听懂了她说的那几句——要求多一点，效果也强一点。
        """

        now = self._now()
        if str(tone or "") == "comfort":
            if not self._she_was_hurting(state, user_id=user_id):
                return ""
            if self.dynamics.soothed(state, kind="understood", now=now):
                return "understood"
            return ""
        if self.dynamics.soothed(state, kind="soothed", now=now):
            return "soothed"
        return ""

    def _intimacy_traits(self) -> dict[str, Any]:
        cache = getattr(self, "_intimacy_traits_data", None)
        if not isinstance(cache, dict):
            cache = {}
            self._intimacy_traits_data = cache
        return cache

    @staticmethod
    def _action_fingerprint(definition: ActionDef) -> str:
        """动作改过（名字或说明变了）就重新判一次，别拿旧标签糊弄。"""

        raw = f"{definition.name or ''}|{definition.description or ''}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]

    def intimacy_of(self, definition: ActionDef | None) -> float | None:
        """这个动作有多"亲密"（0~1）：决定它能不能走安抚通道。

        默认动作库靠效果就能认出来（冲着某个人、降孤独 / 抬心潮），不用问模型；
        用户自己加的动作看不出来时返回 ``None``，交给便宜模型判一次（判完记住）。
        """

        if definition is None:
            return 0.0
        if str(getattr(definition, "target_type", "") or "") != "user":
            return 0.0
        complete = getattr(definition, "on_complete", None)
        effects = dict(getattr(complete, "effects", {}) or {})
        warm = any(
            str(effects.get(key) or "").strip().startswith(sign)
            for key, sign in (("loneliness", "-"), ("affect", "+"))
        )
        if warm:
            return 1.0
        cached = self._intimacy_traits().get(str(definition.id))
        if isinstance(cached, dict) and str(cached.get("fp") or "") == self._action_fingerprint(
            definition
        ):
            return float(cached.get("score") or 0.0)
        return None

    async def _ensure_intimacy_traits(self) -> None:
        """把缓存的标签读进来（每个进程一次）。"""

        if getattr(self, "_intimacy_traits_loaded", False):
            return
        self._intimacy_traits_loaded = True
        try:
            value = await self.db.call("kv_get", self.INTIMACY_CACHE_KEY)
        except Exception:
            value = None
        if isinstance(value, dict):
            self._intimacy_traits_data = {
                str(key): dict(item)
                for key, item in value.items()
                if isinstance(item, dict)
            }

    async def _classify_intimacy(
        self, state: WorldState, definition: ActionDef
    ) -> float:
        """让便宜模型判一次"这个动作算不算亲昵接触"，判完缓存（不会每轮都问）。"""

        channel = self.helper_llm or self.llm
        if channel is None:
            return 0.0
        system = (
            "你在给一个角色插件的动作分类。判断这个动作是不是**亲昵的身体接触**"
            "（抱、亲、贴、拉手、摸头、靠肩膀这类，重点是「主动贴近某个人」）。"
            "\n只输出 JSON：{\"intimacy\": 1} 或 {\"intimacy\": 0}"
        )
        prompt = (
            f"动作 id：{definition.id}\n"
            f"动作名字：{definition.name or definition.id}\n"
            f"动作说明：{definition.description or '（没有说明）'}\n"
            f"它的目标：{getattr(definition, 'target_type', '') or '无'}"
        )
        try:
            reply = await channel.generate(
                session_id=state.session_id,
                system_prompt=system,
                prompt=prompt,
                temperature=0.0,
            )
        except Exception as exc:
            self._log("debug", f"判断动作亲密度失败：{exc}")
            return 0.0
        text = getattr(reply, "text", "") if getattr(reply, "ok", False) else ""
        payload = extract_json_object(str(text or ""))
        score = 0.0
        if isinstance(payload, dict):
            try:
                score = 1.0 if float(payload.get("intimacy") or 0) >= 0.5 else 0.0
            except (TypeError, ValueError):
                score = 0.0
        else:
            body = str(text or "").strip()
            if body.startswith("{"):
                return 0.0
            score = 1.0 if ("亲密" in body or "是" == body[:1]) else 0.0
        cache = self._intimacy_traits()
        cache[str(definition.id)] = {"fp": self._action_fingerprint(definition), "score": score}
        try:
            await self.db.call("kv_set", self.INTIMACY_CACHE_KEY, cache)
        except Exception:
            pass
        return score

    async def _maybe_soothe_from_action(
        self,
        state: WorldState,
        definition: ActionDef | None,
        *,
        outcome: TickOutcome | None = None,
    ) -> bool:
        """她主动贴过来这一下，如果她正低落，也算一次安抚（不占聊天额度）。"""

        if definition is None or float(state.valence) >= SOOTHE_VALENCE_BELOW:
            return False
        await self._ensure_intimacy_traits()
        score = self.intimacy_of(definition)
        if score is None:
            score = await self._classify_intimacy(state, definition)
        if float(score or 0.0) < 0.5:
            return False
        if not self.dynamics.soothed(state, kind="soothed", now=self._now()):
            return False
        await self._log_event(
            state,
            "soothed",
            {
                "kind": "soothed",
                "cause": f"她自己贴过来（{definition.name or definition.id}）",
                "valence": round(float(state.valence), 3),
            },
            outcome=outcome,
        )
        return True

    async def _apply_tone_pulse(
        self,
        state: WorldState,
        tone: str,
        *,
        user_id: str = "",
        outcome: TickOutcome | None = None,
        intimate: bool = False,
    ) -> str:
        """按"对方这一轮的口吻"给一次情绪脉冲（心潮 / 孤独感的来源之一）。

        主路径是主模型在 JSON 里写的 ``tone``；只有它没写时才用关键词表兜底——
        表只认字面，遇到反话就会判错（"你可真行啊"当年被当成夸奖）。

        安慰类（``hug`` / ``comfort``）还额外走一次"安抚通道"：她低潮时那一下不占
        当天的聊天额度，见 ``_comfort_pulse``。
        ``intimate=True``：这一轮是亲密互动，正向效价走更宽的那本每日额度
        （见 ``dynamics.intimacy_valence_cap``）。
        """

        key = str(tone or "").strip().lower()
        event = self.TONE_EVENTS.get(key)
        if not event:
            return ""
        magnitude = self._tone_magnitude(state, event, user_id)
        # 扩展可以给这一下打折（例如"正演着那一场戏，他说的重话是玩闹"）：
        # 没扩展表态就是 1.0，一切照旧。
        scale = self.extensions.tone_scale(state, key)
        if event == "negative_words":
            # 连着被伤递减：第一次最疼，之后麻木一点（不然每轮都疼到同一个程度）
            streak_scale = self._negative_streak_scale(state)
            scale = scale * streak_scale if scale != 1.0 else streak_scale
        if scale != 1.0:
            magnitude = round(magnitude * scale, 4)
            if outcome is not None:
                outcome.notes.append(f"这一轮的口吻脉冲按 {scale:g} 倍走")
        before_valence = float(state.valence)
        self.dynamics.apply_event(
            state,
            event,
            magnitude=magnitude,
            now=self._now(),
            intimate=bool(intimate) and event == "hug_bot",
        )
        state.bump_mood_version()
        if event == "negative_words":
            # 一句话最多让她掉这么多（含基线连带）：不然特别亲近的人一句重话
            # 就能把她打进冷脸，还挂半天。
            self._cap_negative_valence(state, before_valence)
        if key in ("hug", "comfort"):
            kind = self._comfort_pulse(state, key, user_id=user_id)
            if kind:
                await self._log_event(
                    state,
                    "soothed",
                    {
                        "kind": kind,
                        "cause": (
                            "他听懂了你那几句" if kind == "understood" else "被安抚了一会儿"
                        ),
                        "valence": round(float(state.valence), 3),
                    },
                    outcome=outcome,
                )
            # 被他撩了一下（这一轮只是嘴上/氛围上，不是真的碰到）：想被碰一碰的劲头跳一点。
            # 同一句口吻连着来不重复算，越亲近的人越撩得动她。
            if key != str(getattr(state, "last_user_tone", "") or ""):
                gained = self.dynamics.tease_desire(
                    state, scale=self._desire_tease_scale(state, user_id)
                )
                if gained > 0 and outcome is not None:
                    outcome.notes.append(f"被撩了一下：欲求 +{gained:.2f}")
        return event

    def _desire_tease_scale(self, state: WorldState, user_id: str) -> float:
        """这一下撩动她多少：按关系档位从 0.3 涨到 1.6（跟"被怼多疼"同一套档位）。"""

        uid = str(user_id or "")
        if not uid or not self.profiles.enabled():
            return 1.0
        try:
            view = self.profiles.view(state.session_id, uid)
        except Exception:
            return 1.0
        if view is None:
            return DESIRE_TEASE_FLOOR
        levels = list(getattr(self.world.profile, "levels", None) or [])
        if len(levels) <= 1:
            return 1.0
        index = max(0, min(int(getattr(view, "level_index", 0) or 0), len(levels) - 1))
        ratio = index / (len(levels) - 1)
        return round(DESIRE_TEASE_FLOOR + (DESIRE_TEASE_CEIL - DESIRE_TEASE_FLOOR) * ratio, 3)

    def _tone_magnitude(self, state: WorldState, event: str, user_id: str) -> float:
        """这一句话在她这儿有多重：**越亲近的人，伤她越深**。

        路人怼她一句几乎不往心里去（0.2 倍），特别的人说一句顶得多一些（1.15 倍）。
        只对负面口吻（``negative_words``）加权：正面那几条本来就压得很小、还带"连着被哄会麻木"，
        再按亲密度放大反而会让熟人一句夸奖把她顶满。

        "连着被伤会递减"不在这里算，见 :meth:`_negative_streak_scale`：
        这里只回答"这句话按亲密度该有多重"。
        """

        if event != "negative_words":
            return 1.0
        uid = str(user_id or "")
        if not uid or not self.profiles.enabled():
            return 1.0
        try:
            view = self.profiles.view(state.session_id, uid)
        except Exception:
            return 1.0
        if view is None:
            return TONE_INTIMACY_FLOOR
        levels = list(getattr(self.world.profile, "levels", None) or [])
        if len(levels) <= 1:
            return 1.0
        index = max(0, min(int(getattr(view, "level_index", 0) or 0), len(levels) - 1))
        # 归一化到 0~1 再上一条幂曲线：低档更平（路人几乎没感觉），高档更陡
        ratio = index / (len(levels) - 1)
        return round(
            TONE_INTIMACY_FLOOR + (TONE_INTIMACY_CEIL - TONE_INTIMACY_FLOOR) * ratio**1.6,
            3,
        )

    def _negative_streak_scale(self, state: WorldState) -> float:
        """连着被伤时这一笔打几折：第一次最疼，之后递减（隔一天重新算）。

        一直戳同一处，人不该每次都疼到同一个程度。
        """

        now = self._now()
        last = float(getattr(state, "negative_tone_at", 0.0) or 0.0)
        streak = int(getattr(state, "negative_tone_streak", 0) or 0)
        if not last or (now - last) > NEGATIVE_TONE_FRESH_HOURS * 3600.0:
            streak = 0
        state.negative_tone_streak = streak + 1
        state.negative_tone_at = now
        return NEGATIVE_TONE_STREAK_SCALE[
            min(streak, len(NEGATIVE_TONE_STREAK_SCALE) - 1)
        ]

    def _cap_negative_valence(
        self, state: WorldState, before: float, *, now: float | None = None
    ) -> None:
        """一轮里负面情绪最多把效价压低 ``NEGATIVE_VALENCE_ROUND_CAP``。

        这一笔可能来自口吻脉冲、也可能来自主模型自己写的 ``valence_delta``；两笔
        还会顺手把孤独 / 心潮推上去，从而**带低效价基线**——所以这里量的是
        "看得见的效价掉了多少"，超出的部分补回 offset，等于这一句没那么伤。
        已经低于 ``NEGATIVE_VALENCE_LOW_LINE``（正在冷脸）时一点不再往下压。
        """

        now = float(now if now is not None else self._now())
        after = float(state.valence)
        dropped = float(before) - after
        if dropped <= 0:
            return
        last = float(getattr(state, "negative_valence_at", 0.0) or 0.0)
        used = (
            float(getattr(state, "negative_valence_sum", 0.0) or 0.0)
            if last and (now - last) <= NEGATIVE_VALENCE_ROUND_WINDOW
            else 0.0
        )
        budget = 0.0 if float(before) <= NEGATIVE_VALENCE_LOW_LINE else NEGATIVE_VALENCE_ROUND_CAP
        allowed = max(0.0, budget - used)
        if dropped > allowed:
            excess = dropped - allowed
            state.valence_offset = max(
                -0.5, min(0.5, float(state.valence_offset or 0.0) + excess)
            )
            # 补回 offset 之后要把"看得见的效价"重算一遍，不然它还是掉下去的那个值
            try:
                self.dynamics.refresh(state, now=now)
            except Exception:
                pass
            dropped = allowed
        state.negative_valence_at = now
        state.negative_valence_sum = used + dropped

    def note_open_topic(self, state: WorldState, ctx: Any, text: str) -> None:
        """记下"他没说完的事"。空字符串 = 这轮没有，什么都不做。

        同一件事反复说只刷新时间；同一个人身上最多留两件——攒多了她会变成回访客服。
        """

        body = " ".join(str(text or "").split())[:80]
        if not body:
            return
        config = self.world.context
        delay = max(5, int(getattr(config, "open_topic_delay_minutes", 60) or 60)) * 60
        per_person = max(1, int(getattr(config, "open_topic_per_person", 2) or 2))
        now = self._now()
        who = str(getattr(ctx, "user_id", "") or "")
        session = str(getattr(ctx, "session_id", "") or state.session_id)
        items = [dict(item) for item in (state.open_topics or []) if isinstance(item, dict)]
        for item in items:
            existing = str(item.get("text") or "")
            if str(item.get("who") or "") != who:
                continue
            if existing == body or (existing and (existing in body or body in existing)):
                item["text"] = body
                item["at"] = now
                item["next_ask_at"] = now + delay
                item["asked"] = 0
                state.open_topics = items
                return
        items.append(
            {
                "text": body,
                "who": who,
                "who_name": str(getattr(ctx, "user_name", "") or ""),
                "session": session,
                "at": now,
                "next_ask_at": now + delay,
                "asked": 0,
            }
        )
        mine = [item for item in items if str(item.get("who") or "") == who]
        if len(mine) > per_person:
            keep_ids = {id(item) for item in mine[-per_person:]}
            items = [item for item in items if item not in mine or id(item) in keep_ids]
        state.open_topics = items[-8:]
        self._log("debug", f"记下一件没聊完的事：{body}")

    def mark_open_topics_asked(self, state: WorldState, ctx: Any) -> None:
        """这一轮跟他说过话：把到点的那几件标成"已经问过"，并按次数退避。"""

        if not state.open_topics:
            return
        config = self.world.context
        delay = max(5, int(getattr(config, "open_topic_delay_minutes", 60) or 60)) * 60
        max_asks = max(1, int(getattr(config, "open_topic_max_asks", 2) or 2))
        keep_days = max(1, int(getattr(config, "open_topic_days", 7) or 7))
        now = self._now()
        who = str(getattr(ctx, "user_id", "") or "")
        session = str(getattr(ctx, "session_id", "") or state.session_id)
        kept: list[dict[str, Any]] = []
        for item in state.open_topics:
            if not isinstance(item, dict):
                continue
            topic_session = str(item.get("session") or "")
            due = float(item.get("next_ask_at") or 0.0)
            aged = now - float(item.get("at") or 0.0) >= keep_days * 86400
            same_person = str(item.get("who") or "") == who
            same_place = not topic_session or topic_session == session
            if aged:
                continue
            if same_person and same_place and (not due or due <= now):
                asked = int(item.get("asked") or 0) + 1
                if asked >= max_asks:
                    continue
                item["asked"] = asked
                item["next_ask_at"] = now + delay * (asked + 1)
            kept.append(item)
        state.open_topics = kept

    def _apply_valence_delta(
        self, state: WorldState, raw: float, *, intimate: bool = False
    ) -> None:
        """把模型给的 -1~1 心情变化落到效价上（单轮上限 + 每天额度）。

        日常聊天是最高频的事，所以这里卡得比"她真经历了一件事"更紧：
        单轮最多 ``chat_valence_cap``（模型给 1.0 也只有这么多），
        一天的正向累计最多 ``chat_valence_daily_cap``（额度在 dynamics 那层统一扣，
        关键词兜底的正面脉冲也走同一份额度）。
        没有这两道闸，随便撩两句就能把效价顶满，那"100 = 极端"就不成立了，
        表达格子也会永远落在同一格（看起来就是死板）。

        ``intimate=True``（这一轮在亲密互动）：换用 ``intimacy_valence_cap``
        与亲密那本每日额度。日常那本账一点没松——见
        ``state_dynamics.intimacy_valence_cap`` 的说明。
        """

        try:
            value = float(raw)
        except (TypeError, ValueError):
            return
        cap_field, fallback = (
            ("intimacy_valence_cap", 0.18) if intimate else ("chat_valence_cap", 0.05)
        )
        try:
            per_turn = float(
                getattr(self.world.state_dynamics, cap_field, fallback) or 0.0
            )
        except (TypeError, ValueError):
            per_turn = fallback
        delta = max(-1.0, min(1.0, value)) * per_turn
        if not delta:
            return
        # 这一轮聊下来的感受：记成"心情来源"，她下一轮就知道自己为什么这样
        cause = "刚才这几句聊得开心" if delta > 0 else "刚才这几句聊得不舒服"
        before_valence = float(state.valence)
        self.dynamics.apply_event_delta(
            state,
            "valence",
            delta,
            now=self._now(),
            cause=cause,
            chat=True,
            intimate=intimate,
        )
        state.bump_mood_version()
        if delta < 0:
            # 和口吻脉冲共用同一份额度：一轮里负面最多压这么多
            self._cap_negative_valence(state, before_valence)

    def _intimate_turn(self, state: WorldState, parsed, actions) -> bool:
        """这一轮算不算**亲密互动**（走更宽的效价量程）。

        三种都算：模型判的亲昵口吻（``hug`` / ``comfort``）、声明了要转给扩展的
        触碰（``touch``）、以及这一轮真做了 ``DEFAULT_INTIMACY`` 里那些肢体接触动作
        （抱、亲、蹭、牵…）。只判"有没有"，数值仍由配置决定。
        """

        tone = str(getattr(parsed, "tone", "") or "").strip().lower()
        if self.TONE_EVENTS.get(tone) == "hug_bot":
            return True
        if getattr(parsed, "touch", None):
            return True
        try:
            mapping = self.world.action_map()
        except Exception:
            return False
        for item in actions or ():
            definition = mapping.get(str(getattr(item, "type", "") or ""))
            if definition is None:
                continue
            if action_intimacy(definition) > 0:
                return True
        return False

    def _company_relief(self, state: WorldState, ctx, parsed) -> float:
        """这一轮**确实是在陪她说话**：孤独感落一小截（数值逻辑在 dynamics 里）。

        条件卡得比"收到一条消息"严：得是**冲着她说的**（私聊，或群里点了她的名，
        或模型判了 ``addressing == "me"``）、她**这一轮也接上了话**（写了
        ``response: false`` 不算继续聊）、而且不是插件命令。群里没点到她的旁观
        一句都不算——那才该维持孤独感。

        回落多少由 ``dynamics.company_relief`` 按关系档位和每小时上限算。
        """

        if self.is_plugin_command(getattr(ctx, "text", "") or ""):
            return 0.0
        if bool(getattr(parsed, "silent", False)):
            return 0.0
        # "冲着她说的"两种：私聊，或群里点了她的名（跟 :meth:`reply_addressing`
        # 判 direct 的条件一致）；模型自己判了 addressing == "me" 也算。
        if not (
            bool(getattr(ctx, "is_private", False))
            or bool(getattr(ctx, "is_mentioned", False))
        ):
            addressing = str(getattr(parsed, "addressing", "") or "").strip().lower()
            if addressing != "me":
                return 0.0
        user_id = str(getattr(ctx, "user_id", "") or "")
        return self.dynamics.company_relief(
            state, intimacy=self._closeness(state, user_id), now=self._now()
        )

    def _closeness(self, state: WorldState, user_id: str) -> float:
        """这个人离她多近：0（生人 / 没开画像）~ 1（最亲近的那一档）。

        跟 :meth:`_tone_magnitude` 用同一套关系档位，只是方向相反——
        被陪着说话这件事，越亲近的人越管用。
        """

        uid = str(user_id or "")
        if not uid or not self.profiles.enabled():
            return 1.0
        try:
            view = self.profiles.view(state.session_id, uid)
        except Exception:
            return 1.0
        if view is None:
            return 0.0
        levels = list(getattr(self.world.profile, "levels", None) or [])
        if len(levels) <= 1:
            return 1.0
        index = max(0, min(int(getattr(view, "level_index", 0) or 0), len(levels) - 1))
        return round(index / (len(levels) - 1), 3)

    async def _record_history(self, state: WorldState, node: NodeDef | None) -> None:
        """每个 tick 记一帧数值快照，顺手做数量裁剪。"""

        try:
            await self.db.call(
                "add_state_history",
                session_id=state.session_id,
                world_time=state.world_time,
                at=self._now(),
                values=self.dynamics.values(state),
            )
        except Exception as exc:  # 画曲线失败不能影响世界运行
            self._log("debug", f"写数值历史失败：{exc}")
            return
        count = self._history_writes.get(state.session_id, 0) + 1
        self._history_writes[state.session_id] = count
        if count % 60 == 0:
            try:
                await self.db.call(
                    "trim_state_history",
                    session_id=state.session_id,
                    keep=max(120, int(self.world.limits.max_history_rows)),
                )
            except Exception:
                pass

    async def state_history(self, session_id: str, *, hours: int = 24) -> dict[str, Any]:
        """取最近一段数值历史，并算出「她这段时间过得怎么样」的三个指标。"""

        span = max(1, int(hours)) * 3600
        since = self._now() - span
        rows = await self.db.call(
            "query_state_history",
            session_id=session_id,
            since=since,
            limit=max(120, int(self.world.limits.max_history_rows)),
        )
        series: list[dict[str, Any]] = []
        swing = 0.0
        peak_arousal = 0.0
        low_minutes = 0.0
        previous: dict[str, Any] | None = None
        for row in rows:
            item = {
                "at": float(row.get("at") or 0.0),
                "world_time": int(row.get("world_time") or 0),
                "affect": round(_as_float(row.get("affect")), 4),
                "valence": round(_as_float(row.get("valence"), 0.5), 4),
            }
            series.append(item)
            peak_arousal = max(peak_arousal, item["affect"])
            if previous is not None:
                minutes = max(0.0, (item["at"] - previous["at"]) / 60.0)
                swing += abs(item["affect"] - previous["affect"]) + abs(
                    item["valence"] - previous["valence"]
                )
                if item["valence"] < 0.35:
                    low_minutes += minutes
            previous = item
        return {
            "session_id": session_id,
            "hours": int(hours),
            "points": series,
            # 起伏：单位时间内的平均变化量；峰值：这段时间最激动到哪
            "metrics": {
                "swing_per_hour": round(swing / max(1.0, int(hours)), 3),
                "peak_arousal": round(peak_arousal, 3),
                "low_minutes": round(low_minutes, 1),
            },
        }

    def _data_dir(self) -> str:
        """数据目录（``plugin_data/astrbot_plugin_virtual_world``）；取不到给空串。"""

        for owner in (self.store, self.db, getattr(self.db, "raw", None)):
            value = getattr(owner, "data_dir", None)
            if value:
                return str(value)
        return ""

    def storage_config(self) -> StorageConfig:
        """``world.json`` 的 ``storage`` 段；缺项一律用 :class:`StorageConfig` 默认值。

        故意不读 ``_conf_schema.json``：那个是宿主键，这些是插件自己的策略。
        """

        config = getattr(self.world, "storage", None)
        return config if isinstance(config, StorageConfig) else StorageConfig()

    def _storage_limits(self) -> tuple[int, int, int]:
        """``(min_free_bytes, max_data_bytes, top_files)``：配置里的 MB 换成字节。"""

        config = self.storage_config()
        min_free = max(0, int(getattr(config, "min_free_mb", DEFAULT_MIN_FREE_BYTES // (1024 * 1024)) or 0))
        max_data = max(0, int(getattr(config, "max_data_mb", DEFAULT_MAX_DATA_BYTES // (1024 * 1024)) or 0))
        top_files = max(1, int(getattr(config, "top_files", STATUS_TOP_FILES) or STATUS_TOP_FILES))
        return min_free * 1024 * 1024, max_data * 1024 * 1024, top_files

    def storage_report(self, *, force: bool = False) -> StorageReport:
        """量一次数据目录：磁盘可用 / 目录总大小 / state.db / -wal / 最大的几个文件。

        只读、不抛。30 秒缓存：``/vw status`` 不该为了显示一行字去遍历几百个文件
        （179 MB 那台机上目录里有 132 个文件，其中好几个几十 MB）。
        """

        now = self._now()
        if (
            not force
            and self._storage_report is not None
            and 0.0 <= now - self._storage_report_at < 30.0
        ):
            return self._storage_report
        _min_free, _max_data, top_files = self._storage_limits()
        report = collect_report(self._data_dir(), top_files=top_files)
        self._storage_report = report
        self._storage_report_at = now
        return report

    def storage_status_lines(self) -> list[str]:
        """``/vw status`` 的「存储」段：空间 + 库文件 + TOP N + 最近一次写失败 + 旧快照。

        **已启用和未启用两条路都要带上它**——出事的时候，最需要确认"到底写没写进去"
        的恰恰是"看着像没启用"的那条路径。
        """

        config = self.storage_config()
        if not bool(getattr(config, "enabled", True)):
            return []
        try:
            report = self.storage_report()
            min_free, max_data, top_files = self._storage_limits()
            return report.status_lines(
                write_health=self.write_health,
                top_files=top_files,
                min_free_bytes=min_free,
                max_data_bytes=max_data,
                # 「旧快照」那一行和上面共用同一段：用户排查磁盘时看的是同一个地方。
                snapshot_line=self.snapshot_cleanup_line(),
                # 「库空间」：空闲页 + 上次回收结果（见 core/storage_vacuum.py）。
                vacuum_line=self._vacuum_status_line(),
            )
        except Exception as exc:  # noqa: BLE001 - 自检坏了也不许把 status 弄崩
            return [f"存储：自检失败（{type(exc).__name__}: {exc}）"]

    def storage_warning_text(self) -> str:
        """启动时那一行 WARN；不需要告警时返回空串（清单只给 ``/vw status``，别刷日志）。"""

        config = self.storage_config()
        if not bool(getattr(config, "enabled", True)):
            return ""
        try:
            report = self.storage_report(force=True)
            min_free, max_data, _top = self._storage_limits()
            return report.warning_text(
                min_free_bytes=min_free, max_data_bytes=max_data
            )
        except Exception:  # noqa: BLE001 - 自检失败不许挡住启动
            return ""

    @staticmethod
    def _mask_user_path(text: str) -> str:
        """绝对路径里的用户名段换成 ``~``（``C:\\Users\\lifen`` → ``C:\\Users\\~``）。"""

        value = re.sub(r"([A-Za-z]:[\\/]+Users[\\/]+)[^\\/\s:]+", r"\1~", str(text or ""))
        return re.sub(r"(/(?:home|Users)/)[^/\s:]+", r"\1~", value)

    def _write_error_summary(self, error: str) -> tuple[str, str]:
        """``(error_class, summary)``：脱敏 + 只留异常类名和前 40 字。

        ``WriteFailure.error`` 长得像 ``OperationalError: database or disk is full``；
        类名保留（主人搜得到），正文截断（提示要短），路径里的用户名脱敏（别把
        本机账户名发到群里）。
        """

        text = str(error or "").strip()
        head, sep, rest = text.partition(": ")
        if sep and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", head or ""):
            error_class, message = head, rest
        else:
            error_class, message = "", text
        message = self._mask_user_path(message.strip())[: self.WRITE_NOTICE_ERROR_CHARS]
        summary = f"{error_class}: {message}" if error_class else message
        return error_class, summary.strip()

    async def _log_write_notice(
        self,
        session_id: str,
        *,
        sent: bool,
        throttled: bool,
        error_class: str,
        error: str,
        state: WorldState | None = None,
    ) -> None:
        """把这次「补提示」记进 ``event_log``（``event_type="storage"``）；写不进去只记日志。"""

        detail = {
            "action": "write_failure_notice",
            "sent": bool(sent),
            "throttled": bool(throttled),
            "error_class": error_class,
            "error": self._mask_user_path(str(error or ""))[:200],
        }
        try:
            if state is not None:
                await self._log_event(state, "storage", detail, target=session_id)
            else:
                await self.log_session_event(session_id, "storage", detail)
        except Exception as exc:  # noqa: BLE001 - 库正坏着，日志写不进去也不许抛
            self._log("WARN", f"写库失败提示没记进事件日志（{type(exc).__name__}: {exc}）")

    async def notify_write_failure(
        self,
        session_id: str,
        *,
        user_id: str = "",
        started_at: float = 0.0,
        state: WorldState | None = None,
    ) -> str:
        """本轮处理期间写库失败过 → 补一条系统提示；返回实际发出去的文案（没发为空串）。

        `started_at` 是本轮开始时间（``self._now()`` 的钟）：只认**这一轮**的失败，
        不认「历史上曾经失败过」。同一会话 30 分钟内只补一次（内存 kv，进程重启失效
        可接受）；这一条自己发不出去就只记日志，**不重试、不递归**。
        """

        session = str(session_id or "").strip()
        started = float(started_at or 0.0)
        if not session or started <= 0.0:
            # 拿不到本轮起点就不补：宁可少发一条，也不拿历史失败吓人。
            return ""
        try:
            failure = self.write_health.failed_since(started)
        except Exception:  # noqa: BLE001 - 追踪器坏了不该影响投递
            return ""
        if failure is None:
            return ""

        error_class, summary = self._write_error_summary(getattr(failure, "error", ""))
        error_text = str(getattr(failure, "error", "") or "")
        now = self._now()
        enabled = bool(getattr(self.storage_config(), "notify_write_failure", True))
        last = float(self._write_notice_at.get(session, 0.0) or 0.0)
        throttled = bool(last) and 0.0 <= now - last < self.WRITE_NOTICE_THROTTLE_SECONDS
        if not enabled or throttled:
            # 关了开关：只记日志不发消息；节流命中：同样留一行，方便对账。
            await self._log_write_notice(
                session,
                sent=False,
                throttled=throttled,
                error_class=error_class,
                error=error_text,
                state=state,
            )
            return ""

        if str(user_id or "").strip() and self.is_owner(user_id):
            text = (
                f"（这边存东西失败了：{summary}。"
                "主人方便的话看一下磁盘空间和文件权限，不然我这边会一直记不住。）"
            )
        else:
            text = "（这边有点卡住，刚才那句可能没记住，等会儿再说一次。）"

        # 先占坑再发：这条提示本身失败也不许重试 / 递归，30 分钟内同样不再补。
        self._write_notice_at[session] = now
        sent = False
        if self.messenger is None:
            self._log("WARN", "写库失败提示没发出去（没有 messenger）")
        else:
            try:
                receipt = await self.messenger.send_text(session, [text])
                sent = bool(receipt) and not bool(getattr(receipt, "partial", False))
            except Exception as exc:  # noqa: BLE001 - 只记日志，绝不递归再发
                self._log("WARN", f"写库失败提示没发出去（{type(exc).__name__}: {exc}）")
                sent = False
        await self._log_write_notice(
            session,
            sent=sent,
            throttled=False,
            error_class=error_class,
            error=error_text,
            state=state,
        )
        return text if sent else ""

    def vacuum_enabled(self) -> bool:
        """自动回收到底开没开：总开关 + ``vacuum_enabled`` + 每次页数 > 0。"""

        config = self.storage_config()
        if not bool(getattr(config, "enabled", True)):
            return False
        if not bool(getattr(config, "vacuum_enabled", True)):
            return False
        return self.vacuum_pages_per_run() > 0

    def vacuum_pages_per_run(self) -> int:
        """``vacuum_pages_per_run``（页）；缺项 / 脏值按默认 ``VACUUM_MAX_PAGES`` 算。"""

        config = self.storage_config()
        try:
            return max(0, int(getattr(config, "vacuum_pages_per_run", VACUUM_MAX_PAGES) or 0))
        except (TypeError, ValueError):
            return VACUUM_MAX_PAGES

    def vacuum_mode(self) -> str:
        """库文件当前的空闲页回收档位：``none`` / ``full`` / ``incremental``。

        读的是 SQLite 自己的 ``PRAGMA auto_vacuum``（0/1/2）——插件配置里没有这一项，
        它由 :meth:`_ensure_incremental_vacuum_once` 在维护时切换。量不到返回空串。
        """

        try:
            raw = getattr(self.db, "raw", None)
            rows = raw._query("PRAGMA auto_vacuum") if raw is not None else []
            value = int(rows[0][0]) if rows else -1
        except Exception:  # noqa: BLE001 - 量不到就不显示档位，不能让接口 500
            return ""
        return {0: "none", 1: "full", 2: "incremental"}.get(value, "")

    def _vacuum_status_line(self) -> str:
        """``/vw status`` 的「库空间」一行：空闲页 + 上次回收结果（读不到就不占行）。"""

        try:
            raw = getattr(self.db, "raw", None)
            snapshot = raw.freelist_snapshot() if raw is not None else {}
            return vacuum_status_line(
                freelist=int(snapshot.get("freelist") or 0),
                page_size=int(snapshot.get("page_size") or 0),
                last=self._vacuum_last,
                enabled=self.vacuum_enabled(),
            )
        except Exception:  # noqa: BLE001 - 量不到就少一行，不能让 status 崩
            return ""

    async def _log_storage_event(self, action: str, result: dict[str, Any]) -> None:
        """把回收 / 跳过 / 失败写进 ``event_log``（``event_type="storage"``）。

        用 ``session_id=""``：这是插件级维护，不属于任何会话。代价是孤儿事件清理
        （30 天）也会把它一起带走——诊断窗口够用，也不会把日志页刷满。
        写日志本身失败只记 debug，不许反过来影响维护。
        """

        try:
            await self.db.call(
                "add_event",
                session_id="",
                event_type="storage",
                detail={
                    "action": str(action),
                    "status": str(result.get("status") or ""),
                    "pages_before": int(result.get("before") or 0),
                    "pages_after": int(result.get("after") or 0),
                    "pages_freed": int(result.get("pages_freed") or 0),
                    "seconds": round(float(result.get("seconds") or 0.0), 3),
                    "backup": str(result.get("backup_path") or ""),
                    "error": str(result.get("error") or ""),
                },
            )
        except Exception as exc:  # noqa: BLE001 - 写日志失败不许影响维护
            self._log("debug", f"写存储维护事件失败：{exc}")

    async def _ensure_incremental_vacuum_once(self) -> dict[str, Any]:
        """启动后第一次维护里试一次「切到增量回收」；之后直接返回 ``already``。

        切换要做一次完整 ``VACUUM``，所以只在"启动那一次"试：失败也只 WARN，
        库保持原样——**绝不能让插件起不来**。
        """

        if self._vacuum_convert_checked:
            return {"status": "already"}
        self._vacuum_convert_checked = True
        if not self.vacuum_enabled():
            return {"status": "disabled"}
        try:
            result = await self.db.call(
                "ensure_incremental_vacuum", data_dir=self._data_dir()
            )
        except Exception as exc:  # noqa: BLE001 - 转换失败绝不许挡住启动
            self._log(
                "warning", f"切增量回收失败（保持原样）：{type(exc).__name__}: {exc}"
            )
            return {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        status = str(result.get("status") or "")
        if status == "converted":
            self._log(
                "info",
                "库已切到增量回收："
                f"{human_bytes(int(result.get('db_bytes') or 0))}"
                f"，备份 {result.get('backup_path') or '-'}"
                f"，耗时 {int(float(result.get('seconds') or 0.0) * 1000)} ms",
            )
            await self._log_storage_event("vacuum_convert", result)
        elif status == "skipped_low_space":
            self._log(
                "warning",
                "切增量回收跳过：磁盘可用空间不足库大小的 2.2 倍"
                f"（库 {human_bytes(int(result.get('db_bytes') or 0))}，"
                f"可用 {human_bytes(int(result.get('free_bytes') or 0))}）",
            )
            await self._log_storage_event("vacuum_convert", result)
        elif status == "failed":
            self._log(
                "warning",
                "切增量回收失败（保持原样，不影响使用）："
                f"{result.get('error') or '未知错误'}",
            )
            await self._log_storage_event("vacuum_convert", result)
        return result

    async def _run_incremental_vacuum_once(self) -> dict[str, Any]:
        """每日维护里搬一批空闲页；没空闲页 / 关掉 / 失败都安静返回。"""

        if not self.vacuum_enabled():
            return {}
        try:
            result = await self.db.call(
                "incremental_vacuum",
                max_pages=self.vacuum_pages_per_run(),
                deadline_seconds=VACUUM_DEADLINE_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - 回收失败不许影响 tick
            self._log_throttled(
                "warning",
                "storage-vacuum",
                f"回收空闲页失败（下次再试）：{type(exc).__name__}: {exc}",
            )
            return {}
        before = int(result.get("before") or 0)
        freed = int(result.get("pages_freed") or 0)
        if before <= 0:
            # 没有空闲页：不写事件、不刷日志（每天一条"0 页"只会淹掉真告警）。
            return result
        if result.get("error"):
            self._log_throttled(
                "warning",
                "storage-vacuum",
                f"回收空闲页失败（下次再试）：{result.get('error')}",
            )
            await self._log_storage_event("vacuum", result)
            return result
        if freed > 0:
            self._vacuum_last = {
                "pages": freed,
                "ms": int(float(result.get("seconds") or 0.0) * 1000),
                # 编辑器「存储」一节要显示"上次回收是什么时候"，所以把时刻一起记下。
                "at": self._now(),
            }
            page_size = int(result.get("page_size") or 0) or 4096
            self._storage_report = None  # 库变小了，下次 status 重新量
            self._log(
                "info",
                f"回收空闲页：{freed} 页（约 {human_bytes(freed * page_size)}），"
                f"剩余 {int(result.get('after') or 0)} 页，"
                f"耗时 {self._vacuum_last['ms']} ms",
            )
        await self._log_storage_event("vacuum", result)
        return result

    def _snapshot_cleanup_log(self) -> SnapshotCleanupLog:
        """最近两次清理的留档（懒建：不往 ``__init__`` 里再加字段，少一处冲突面）。"""

        log = getattr(self, "_snapshot_cleanup_runs", None)
        if not isinstance(log, SnapshotCleanupLog):
            log = SnapshotCleanupLog()
            self._snapshot_cleanup_runs = log
        return log

    def snapshot_cleanup_keep(self) -> int:
        """``keep_snapshots``：每类留几份（``<=0`` = 关掉自动清理）。"""

        config = self.storage_config()
        try:
            return int(getattr(config, "keep_snapshots", KEEP_SNAPSHOTS) or 0)
        except (TypeError, ValueError):
            return KEEP_SNAPSHOTS

    def snapshot_cleanup_enabled(self) -> bool:
        """自动清理到底开没开：总开关 + ``auto_clean_snapshots`` + 保留份数 > 0。"""

        config = self.storage_config()
        if not bool(getattr(config, "enabled", True)):
            return False
        if not bool(getattr(config, "auto_clean_snapshots", True)):
            return False
        return self.snapshot_cleanup_keep() > 0

    def snapshot_cleanup_plan(self, *, keep: int | None = None) -> list[CleanupItem]:
        """算一份旧快照清理计划（**只看不算删**）；符号链接之类的提醒走 WARN。"""

        keep_n = self.snapshot_cleanup_keep() if keep is None else int(keep)
        warnings: list[str] = []
        plan = plan_snapshot_cleanup(
            self._data_dir(), keep=keep_n, warnings=warnings
        )
        for message in warnings:
            self._log("warning", message)
        return plan

    def run_snapshot_cleanup(self, *, dry_run: bool = False) -> CleanupResult:
        """清一次旧快照：每类留最近 ``keep_snapshots`` 份，其余删掉（幂等）。

        - 只删白名单五类（``state.db.bak-*`` / ``state.db.broken-*`` /
          ``.vwtest-state-broken-*.db`` / ``.vwtest_repair/*.db`` /
          ``backups/snapshot-*/`` / ``world.json.bak-*``，各自独立算）；
          主库及其 ``-wal``/``-shm``、``world.json``、``presets/`` / ``media/`` 一律不碰；
        - 顺序是「先算 plan → 打一行汇总 → 再 apply」，所以日志里那行先出现；
        - ``dry_run=True`` 只出汇总不删（排查"会删哪些"用，也可直接在 REPL 里调）；
        - 单项失败只 WARN 继续：正被别的进程占着的文件删不掉是常态，
          不能让一个文件把整批清理挡住；
        - 幂等：第二次算出来没有 ``delete`` 项就立刻返回，不打日志、不重算 status。

        **谁在调**：:meth:`run_storage_maintenance`（每日一次；启动那次也走它，
        因为新引擎的 ``_storage_maintain_day`` 是空的，第一次调用必定真的跑）。
        """

        if not self.snapshot_cleanup_enabled():
            return CleanupResult(dry_run=bool(dry_run))
        keep_n = self.snapshot_cleanup_keep()
        plan = self.snapshot_cleanup_plan(keep=keep_n)
        targets = [item for item in plan if item.will_delete]
        if not targets:
            return CleanupResult(dry_run=bool(dry_run))
        if dry_run:
            result = apply_snapshot_cleanup(plan, dry_run=True)
            self._log("info", snapshot_cleanup_summary(result, keep=keep_n))
            return result
        self._log("info", snapshot_cleanup_plan_summary(plan, keep=keep_n))
        result = apply_snapshot_cleanup(plan, log=self._log)
        self._snapshot_cleanup_log().remember(result.record(at=self._now()))
        if result.freed_bytes:
            self._storage_report = None  # 目录变小了，下次 status 重新量
        return result

    def snapshot_cleanup_line(self) -> str:
        """``/vw status`` 那一行「旧快照：…」；关闭时也明说，否则用户以为它没执行。"""

        try:
            return snapshot_cleanup_status_line(
                enabled=bool(
                    getattr(self.storage_config(), "auto_clean_snapshots", True)
                ),
                keep=self.snapshot_cleanup_keep(),
                records=self._snapshot_cleanup_log().records,
            )
        except Exception as exc:  # noqa: BLE001 - 这一行坏了不许把 status 弄崩
            return f"旧快照：状态读不到（{type(exc).__name__}）"

    def _bind_write_error_sink(self) -> None:
        """把 :meth:`_record_write_failure` 挂到 Database 的写失败回调上。

        ``self.db`` 是 ``AsyncDatabase``，真正执行写的是它包着的 ``Database``（``.raw``）。
        挂不上就安静跳过：留痕是排障增强，不许影响引擎能不能用。
        """

        raw = getattr(self.db, "raw", None)
        if raw is None:
            return
        try:
            raw.write_error_sink = self._record_write_failure
        except Exception:  # noqa: BLE001 - 挂不上就算了，绝不能挡住构造
            pass

    def _record_write_failure(self, op: str, exc: BaseException) -> None:
        """记一次库写失败：留痕 + WARN；连续 3 次再 WARN 一次「可能是磁盘满/只读」。

        **只警告，不抛、不交回主人格**。以前这里是 ``except Exception: pass``，
        于是磁盘满对她和用户都是隐形的——她整轮不说话，用户以为她闹脾气。
        """

        try:
            failure = self.write_health.record(op, exc, path=self._data_dir())
            self.last_write_error = failure
        except Exception:  # noqa: BLE001 - 记账本身绝不许把写路径搞崩
            return
        self._log_throttled(
            "warning",
            f"write-failed:{op}",
            f"库写失败（{failure.op}）：{failure.error}；这一轮按内存继续，不打断回复",
            window=60.0,
        )
        if self.write_health.needs_escalation():
            self.write_health.mark_escalated()
            self._log(
                "warning",
                f"连续 {self.write_health.consecutive} 次库写失败，可能是磁盘满或数据目录只读："
                f"{self._data_dir()}（/vw status 看空间与最大文件）",
            )

    async def _reap_orphan_decisions_once(self) -> int:
        """回收一批"建了批次再没下文"的孤儿决策（T0-b），返回删掉的行数。

        为什么单独一条、而且是**每分钟**：``_tick_session`` 每拍都无条件
        ``begin_decision``（id 形如 ``tick:{scope}:{session}:{world_time+1}``），
        整条路径从不写终态；``_deliver`` 的两处早退与
        ``_recompute_outbox_decision`` 对"没有 outbox_segments 的批次直接 return"
        叠在一起，于是每天约 1.5 万行 / 5.9 MB 永久 pending。按天一次的 14 天裁剪
        要等 14 天才动它们，追不上。

        判定在 :meth:`core.db.Database.reap_orphan_decisions` 里（四谓词 + 1 小时
        宽限）；这里只负责**节流**、**兜异常**（WARN 不抛）和**打一行 INFO**。
        ``decision_batch_keep_days=0`` = 主人明确要求"别清 decision_batches"，
        这里跟着闭嘴（沿用既有旋钮，不是新开关）。
        """

        config = self.storage_config()
        if int(getattr(config, "decision_batch_keep_days", 14) or 0) <= 0:
            return 0
        now = self._now()
        last = self._orphan_reap_at
        if last is not None and 0.0 <= now - last < self.ORPHAN_DECISION_REAP_INTERVAL:
            return 0
        self._orphan_reap_at = now
        try:
            removed = int(
                await self.db.call(
                    "reap_orphan_decisions",
                    now=now,
                    limit=self.ORPHAN_DECISION_REAP_LIMIT,
                )
                or 0
            )
        except Exception as exc:  # noqa: BLE001 - 维护任务失败只 WARN，绝不抛给 tick
            self._log_throttled(
                "warning",
                "storage-reap-orphans",
                f"回收孤儿决策批次失败（下次再试）：{type(exc).__name__}: {exc}",
            )
            return 0
        if removed > 0:
            self._log(
                "debug",
                f"回收孤儿决策批次：删掉 {removed} 行（非终态、超过 1 小时、"
                f"无出站分段、无决策输入）",
            )
        return removed

    async def run_storage_maintenance(
        self, *, today: str | None = None, force: bool = False
    ) -> dict[str, int]:
        """每天一次的瘦身：``decision_batches`` 留 14 天，``state_history`` /
        ``event_log`` 留 30 天（天数都在 ``world.json`` 的 ``storage`` 段）。

        幂等：同一天只跑一次（``today`` 可由调用方给，默认本地日期）。
        返回 ``{表: 删掉的行数}``；删了才打 info，没删就一声不吭。

        ``force=True`` 跳过"同一天只跑一次"这道闸（编辑器上的「立即清理」按钮：
        用户手动点的，必须真跑一遍，不能给他一个「今天已经做过了」的空结果）。
        它只是不信任日期判断，各项内部节流（孤儿回收 60 秒）照旧生效。

        **例外是孤儿回收**（T0-b，:meth:`_reap_orphan_decisions_once`）：它自带
        60 秒节流，同一天里每次调用都会再跑一遍——``decision_batches`` 里 99.85%
        是永久 pending 的孤儿，按天的 14 天裁剪追不上每天 1.5 万行的生长速度。
        删到的行以 ``decision_orphans`` 记进同一个返回值。

        每日还会把删行腾出来的空闲页真的还给文件系统
        （:meth:`_run_incremental_vacuum_once`；分块 + 1.5 秒 deadline + 每次页数上限，
        搬不完的下一次接着搬）。回收到的页数以 ``vacuum_pages`` 记进返回值，没回收
        就不加这个键——这样"什么都没做"的第一天仍然返回 ``{}``。

        顺手把旧快照也清一次（:meth:`run_snapshot_cleanup`）：五类快照各留最近
        ``keep_snapshots`` 份，其余删掉。**只删插件自己产生的一次性残留**
        （``state.db.bak-*`` / ``state.db.broken-*`` / ``.vwtest-state-broken-*`` /
        ``.vwtest_repair/*.db`` / ``backups/snapshot-*/`` / ``world.json.bak-*``），
        主库及其 ``-wal``/``-shm``、``world.json``、``sessions.json``、``presets/`` /
        ``media/`` 一律不碰——白名单写死在 ``core/storage_health.py`` 里。

        知识卡也在这道"每天一次"的闸门里过期（``knowledge.max_age_days``）：到期只改
        ``status``，不再进提示词，行留着给编辑器看，过期张数以 ``knowledge_expired``
        记进返回值。
        """

        config = self.storage_config()
        if not bool(getattr(config, "enabled", True)):
            return {}
        day = str(today or time.strftime("%Y-%m-%d"))
        if not force and day == self._storage_maintain_day:
            # 按天的那几项今天已经做过了，但孤儿回收是**每分钟**的：它自带节流，
            # 这里必须继续调，否则一天里新长出来的孤儿要等明天才有人管。
            reaped = await self._reap_orphan_decisions_once()
            return {"decision_orphans": reaped} if reaped else {}
        self._storage_maintain_day = day
        # 「上次维护」看的是最近一次**真跑**（含强制）的时刻，编辑器那栏要的是这个。
        self._storage_maintain_at = self._now()
        # 一次性：把库从 ``auto_vacuum=0`` 切到 ``INCREMENTAL``（带备份 + 磁盘余量闸门）。
        # 只在启动后第一次维护里试，失败也只 WARN——绝不能让插件起不来。
        await self._ensure_incremental_vacuum_once()
        now = self._now()
        plan = (
            (
                "decision_batches",
                "trim_decision_batches",
                int(getattr(config, "decision_batch_keep_days", 14) or 0),
            ),
            (
                "state_history",
                "trim_state_history_before",
                int(getattr(config, "state_history_keep_days", 30) or 0),
            ),
            (
                "event_log",
                "trim_events_before",
                int(getattr(config, "event_keep_days", 30) or 0),
            ),
        )
        removed: dict[str, int] = {}
        for label, method, keep_days in plan:
            if keep_days <= 0:
                continue
            cutoff = now - keep_days * 86400.0
            try:
                count = int(await self.db.call(method, before=cutoff) or 0)
            except Exception as exc:  # noqa: BLE001 - 瘦身失败不许影响 tick
                self._record_write_failure(f"trim:{label}", exc)
                self._log_throttled(
                    "warning",
                    f"storage-trim:{label}",
                    f"清理 {label} 失败（下次 tick 再试）：{type(exc).__name__}: {exc}",
                )
                continue
            removed[label] = count
            if count > 0:
                self._log(
                    "info",
                    f"清理 {label}：删掉 {count} 行（保留最近 {keep_days} 天）",
                )
        # T0-b：按天裁剪之后再扫一遍孤儿。第一次维护两条都跑（14 天前的孤儿仍记在
        # ``decision_batches`` 名下，日志口径不变），之后每分钟只跑这条——它补的是
        # 中间那 13 天里新堆出来的部分。
        reaped = await self._reap_orphan_decisions_once()
        if reaped:
            removed["decision_orphans"] = reaped
        # 删完行再把腾出来的空闲页还给文件系统（分块、有 deadline，搬不完下次接着搬）。
        # 顺序：裁剪 / 孤儿回收之后 → 快照清理之前——同一轮删掉的页这一轮就能收走。
        vacuumed = await self._run_incremental_vacuum_once()
        if int(vacuumed.get("pages_freed") or 0) > 0:
            removed["vacuum_pages"] = int(vacuumed.get("pages_freed") or 0)
        # 旧快照也在这个"每天一次"的守卫里清：启动那次会立刻跑（新引擎的
        # ``_storage_maintain_day`` 是空的），所以磁盘涨起来不用等到第二天才见效。
        try:
            cleaned = self.run_snapshot_cleanup()
        except Exception as exc:  # noqa: BLE001 - 清理失败不许影响 tick
            self._log_throttled(
                "warning",
                "storage-snapshot-cleanup",
                f"清理旧快照失败（下次再试）：{type(exc).__name__}: {exc}",
            )
        else:
            if cleaned.deleted:
                removed["snapshots"] = cleaned.deleted
        # 知识卡也会过期（``knowledge.max_age_days``）：到期只是"不再拿出来提"，
        # 行还留着（编辑器里仍然看得到她查过什么）。跟上面那些裁剪共用同一道
        # "每天一次"的闸门，不新开时钟；过期失败只 WARN。
        knowledge_config = getattr(self.world, "knowledge", None)
        if knowledge_config is not None and bool(getattr(knowledge_config, "enabled", True)):
            try:
                expired = int(await self.db.call("expire_knowledge_cards", now=now) or 0)
            except Exception as exc:  # noqa: BLE001 - 过期处理失败不许影响 tick
                self._log_throttled(
                    "warning",
                    "knowledge-expire",
                    f"知识卡过期处理失败（明天再试）：{type(exc).__name__}: {exc}",
                )
            else:
                if expired:
                    removed["knowledge_expired"] = expired
                    self._log("info", f"知识卡过期：{expired} 张不再提起")
        if removed:
            self._storage_report = None  # 库变小了，下次 status 重新量
        return removed

    async def _log_event(
        self,
        state: WorldState,
        event_type: str,
        detail: dict[str, Any] | None = None,
        *,
        persona_id: str = "",
        outcome: TickOutcome | None = None,
        silent: bool = False,
        place: str = "",
        target: str = "",
        tool_call_id: str = "",
        origin_session: str = "",
    ) -> None:
        """写一条事件日志（编辑器的「日志」页会渲染成人话），并顺手做数量裁剪。

        传入 ``outcome`` 且开启了「把动作发到群里」时，同一行文本也会作为消息发出去。
        ``silent=True`` 表示"这条已经并进别的行里了"：不发，但要让收尾那次批量回显跳过它。

        ``target`` 是"这句话/这个动作要去的会话"：显式给了就一定记进 ``session``。
        没显式给时，按 ``place``（这件事发生在哪个会话）、``outcome.place``、
        ``outcome.session_id`` 的顺序推一个落点出来。
        ``SEND_LIKE_EVENT_TYPES`` 里的类型（reply / schedule / action / help 之类，真的会发消息的）
        即使落点就是她自己的存档会话也会记；其余类型维持旧行为，只有落在别的会话时才记。
        记下来的 ``session`` 渲染出来就是「私聊 123456「主人」」这种，
        这样一份日志里也能分清哪句是群里说的、哪句是私聊说的。

        ``tool_call_id``（E1 加，默认空）：工具调用那几条事件用来对上
        ``tool_receipt`` 回执的串联列，别的类型不传。

        ``origin_session``（默认空）：**真实来源会话**的 umo。``session_id`` 存的是
        状态键（同组会话共用主会话那一行，见 ``state_key()``），所以它分不出这条
        事件是组里哪条会话触发的；来源只写这一列与 ``detail["session"]``，
        不改 ``session_id`` 的既有语义。
        """

        payload = detail or {}
        # 落点优先级：显式 target → 显式 place → **这一轮的说话落点**（`speech_home`，
        # 由 `ctx.session_id` 或动作自带的 `session` 定）→ 这一轮的 place → 会话 id。
        # 为什么把 `speech_home` 提到前面（用户口径「回显和工具跟当前走」）：群里问她一句，
        # 回显与工具结果就该出现在群里；只有她自己发起的那一拍（tick）才回代表会话。
        where = str(
            target
            or place
            or (getattr(outcome, "speech_home", "") if outcome else "")
            or (getattr(outcome, "place", "") if outcome else "")
            or (getattr(outcome, "session_id", "") if outcome else "")
            or ""
        )
        if where and (
            where != str(state.session_id) or event_type in SEND_LIKE_EVENT_TYPES
        ):
            label = self.session_label(where, state)
            if label:
                payload = {**payload, "session": label}
        enabled = self.echo_types()
        line_added = False
        line = ""
        muted = event_type in DEBUG_ONLY_ECHO_TYPES and self.echo_compact_for(event_type)
        if (
            not silent
            and not muted
            and enabled
            and _echo_payload(event_type, payload, enabled)
        ):
            try:
                line = render_event(
                    {
                        "event_type": event_type,
                        "detail": payload,
                        "world_time": state.world_time,
                    },
                    self.world,
                    compact=self.echo_compact_for(event_type),
                    ext_render=self.extensions.debug_event_text,
                )
            except Exception:
                line = ""
        consumed = False
        live = False
        # 回显发到"这件事发生的那个会话"：她在私聊里被搭话、调了工具，
        # 那几行回显就该出现在私聊，而不是她存档所在的那个群
        echo_target = where or str(state.session_id)
        if line:
            rendered = f"{ECHO_EVENT_TYPES.get(event_type, '•')} {line}"
            if self._echo_debounced(echo_target, event_type, payload):
                # 同一工具的连续调用（一次检索并行查好几条）只发第一条
                consumed = True
            elif self.debug_sink is not None:
                live = await self._send_debug_live(echo_target, rendered)
            elif outcome is not None:
                outcome.add_debug(rendered)
                line_added = True

        try:
            new_id = await self.db.call(
                "add_event",
                session_id=state.session_id,
                persona_id=persona_id,
                world_time=state.world_time,
                event_type=event_type,
                detail=payload,
                tool_call_id=tool_call_id,
                origin_session=str(origin_session or ""),
            )
            if new_id:
                self._event_ids[state.session_id] = int(new_id)
                if outcome is not None and (line_added or silent or live or consumed):
                    # 这一行已经在发生的当下插好了位置：收尾那次批量回显要跳过它
                    outcome.echoed_event_ids.add(int(new_id))
                if live or consumed:
                    self._echoed_ids.setdefault(state.session_id, set()).add(int(new_id))
        except Exception as exc:  # 日志写失败不能影响主流程
            self._log("debug", f"写事件日志失败：{exc}")
            return
        count = self._event_writes.get(state.session_id, 0) + 1
        self._event_writes[state.session_id] = count
        if count % 100 == 0:
            try:
                await self.db.call(
                    "prune_session_events",
                    state.session_id,
                    int(self.world.limits.max_log_events),
                )
            except Exception:
                pass
