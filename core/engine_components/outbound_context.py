"""Engine subsystem: outbound_context."""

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


class OutboundContextSubsystem(EngineComponent):
    """Domain subsystem for outbound_context."""

    async def _ask_creator(self, session_id: str, system_prompt: str, prompt: str) -> str | None:
        """内容生成模型：编事件包，以及编辑器里批量生成动作 / 地点。"""

        if self.creator_llm is None:
            return None
        try:
            reply = await self.creator_llm.generate(
                session_id=session_id,
                system_prompt=system_prompt,
                prompt=prompt,
                temperature=0.8,
            )
        except Exception as exc:
            self._log("warning", f"内容生成模型调用失败: {exc}")
            return None
        if reply is None or not getattr(reply, "ok", True):
            return None
        return getattr(reply, "text", "") or ""

    def _generator_session_id(self) -> str:
        """生成时借一个会话 id 去取人格（没有启用会话就用空字符串）。"""

        ids = self.enabled_session_ids()
        return ids[0] if ids else ""

    async def generate_actions_for_zone(
        self, zone_id: str, per_node: Any = 0, node_ids: list[str] | None = None
    ) -> dict[str, Any]:
        """按区域里的**每个地点**批量生成动作草稿（不落库，交给编辑器预览勾选）。

        只传了 ``node_ids`` 时就只为这几个地点生成（编辑器里"只给这个地点生成"）。
        """

        zone = self.world.zone_map().get(zone_id)
        if zone is None:
            return {"actions": [], "problems": ["找不到这个区域"]}
        inside = self.world.nodes_in_zone(zone_id)
        if node_ids:
            wanted = {str(item) for item in node_ids if str(item)}
            nodes = [node for node in inside if node.id in wanted]
        else:
            nodes = inside
        if not nodes:
            return {
                "actions": [],
                "problems": ["这个区域里还没有可用地点"],
            }
        count = clamp_per_node(per_node)
        session_id = self._generator_session_id()
        system_prompt, prompt = self.prompts.build_action_generator_prompt(
            persona_text=await self._persona_text(session_id),
            zone_name=zone.name or zone.id,
            zone_note=zone.note,
            nodes=[
                {"id": node.id, "name": node.name, "prompt": node.prompt or node.atmosphere.describe()}
                for node in nodes
            ],
            existing_actions=[action.name or action.id for action in self.world.actions],
            tools=sorted(self.available_tools()),
            per_node=count,
        )
        reply = await self._ask_creator(session_id, system_prompt, prompt)
        if reply is None:
            return {
                "actions": [],
                "problems": ["生成模型没有返回内容（检查插件配置里的「内容生成模型」）"],
            }
        actions, problems = parse_generated_actions(
            reply,
            node_ids=[node.id for node in nodes],
            tool_names=set(self.available_tools()),
        )
        return {"actions": actions, "problems": problems, "raw": _clip_text(reply, 1200)}

    async def generate_nodes_for_zone(
        self, zone_id: str, count: Any = 0
    ) -> dict[str, Any]:
        """给区域批量生成地点草稿：自动摆位 + 按方案 A 自动连线（同样不落库）。"""

        zone = self.world.zone_map().get(zone_id)
        if zone is None:
            return {"nodes": [], "edges": [], "problems": ["找不到这个区域"]}
        wanted = clamp_node_count(count)
        session_id = self._generator_session_id()
        inside = self.world.nodes_in_zone(zone_id)
        system_prompt, prompt = self.prompts.build_node_generator_prompt(
            persona_text=await self._persona_text(session_id),
            zone_name=zone.name or zone.id,
            zone_note=zone.note,
            existing_nodes=[node.name or node.id for node in inside],
            count=wanted,
        )
        reply = await self._ask_creator(session_id, system_prompt, prompt)
        if reply is None:
            return {
                "nodes": [],
                "edges": [],
                "problems": ["生成模型没有返回内容（检查插件配置里的「内容生成模型」）"],
            }
        nodes, problems = parse_generated_nodes(
            reply,
            existing_ids={node.id for node in self.world.nodes},
            max_nodes=wanted,
        )
        positions = auto_layout(
            [(float(node.x), float(node.y)) for node in inside], len(nodes)
        )
        for node, (x, y) in zip(nodes, positions):
            node["zone_id"] = zone_id
            node["x"], node["y"] = x, y
        # 方案 A：第一个新地点连到区域内最近的既有地点，之后依次串成链
        anchor = ""
        if inside and positions:
            anchor = min(
                inside,
                key=lambda node: (float(node.x) - positions[0][0]) ** 2
                + (float(node.y) - positions[0][1]) ** 2,
            ).id
        pairs = link_plan([node["id"] for node in nodes], anchor=anchor)
        edges = [
            {
                "id": f"e_{src}_{dst}",
                "from": src,
                "to": dst,
                "ticks": 1,
                "bidirectional": True,
            }
            for src, dst in pairs
        ]
        return {
            "nodes": nodes,
            "edges": edges,
            "problems": problems,
            "raw": _clip_text(reply, 1200),
        }

    async def set_values(
        self, session_id: str, values: dict[str, Any]
    ) -> dict[str, float]:
        """手改她的数值（编辑器「实时状态」用）：只认已知字段，自动夹到 0~1，并记一条日志。"""

        allowed = (
            "energy",
            "loneliness",
            "curiosity",
            "affect",
            "valence",
            "boredom",
            "desire",
        )
        applied: dict[str, float] = {}
        async with self.session_state(session_id) as state:
            for key, value in (values or {}).items():
                if key not in allowed:
                    continue
                try:
                    number = max(0.0, min(1.0, float(value)))
                except (TypeError, ValueError):
                    continue
                if key == "valence":
                    # 手改的是"她看到的心情"，所以落成基线 + 新偏移
                    self.dynamics.apply_effects(state, {"valence": f"={number}"})
                else:
                    setattr(state, key, number)
                applied[key] = round(number, 4)
            if applied:
                self.dynamics.refresh(state, now=self._now())
                state.mood = self.dynamics.derive_mood(state)
                await self._log_event(state, "manual", {"values": applied})
        return applied

    async def apply_cancel(
        self,
        state: WorldState,
        mode: str,
        user_text: str,
        outcome: TickOutcome,
    ) -> str:
        """按模型给出的 ``cancel`` 停掉她的手头安排。

        - ``now``：立刻停手（尊重「可打断」标记），并放弃剩下的安排；
        - ``queue``：手上这件做完，但不按原计划继续了。

        模型既然判断要终止，就照做——否则会出现"嘴上说不干了、身体还在接着干"。
        ``user_text`` 只用来记日志（谁说了什么让她停的）。返回做了什么（空串 = 什么都没做）。
        """

        if mode not in CANCEL_MODES:
            return ""

        await self._cancel_plan_executions(state.current_plan)
        action = state.current_action if isinstance(state.current_action, dict) else None
        had_plan = isinstance(state.current_plan, dict) and bool(
            state.current_plan.get("steps")
        )
        stopped = ""
        blocked = ""
        stopped_fields: dict[str, Any] = {}
        if mode == "now" and action is not None:
            if action.get("interruptible", True):
                stopped = str(action.get("type") or "")
                # 停掉了也是有终态的事：先把账算出来，并进下面那条 cancel 事件
                stopped_fields = await self.finish_action_ledger(
                    state,
                    action,
                    status=ToolStatus.FAILED,
                    reason=f"她说了停，就停下来了（{_clip_text(str(user_text or ''), 60)}）",
                    emit=False,
                    outcome=outcome,
                )
                state.current_action = None
                state.state = STATE_IDLE
            else:
                # 标了「不可打断」的动作（例如睡觉）不做一半就扔，但剩下的安排照样放弃
                blocked = str(action.get("type") or "")
        state.current_plan = None
        # 她说了停：「先暂停着、做完再回去」的那件也不再捡回来
        state.paused_action = {}

        parts = []
        if stopped:
            definition = self.world.action_map().get(stopped)
            label = (definition.name or definition.id) if definition else stopped
            parts.append(f"停掉了「{label}」")
        if blocked:
            definition = self.world.action_map().get(blocked)
            label = (definition.name or definition.id) if definition else blocked
            parts.append(f"「{label}」不可打断，做完这件就停")
        if had_plan:
            parts.append("放弃了还没做的安排")
        if not parts:
            parts.append("本来就没在忙")
        note = "、".join(parts)
        outcome.notes.append(f"要她停下：{note}")
        await self._log_event(
            state,
            "cancel",
            {
                "mode": mode,
                "stopped": stopped,
                "blocked": blocked,
                "plan": had_plan,
                "by": str(user_text or "")[:60],
                "note": note,
                **stopped_fields,
            },
            outcome=outcome,
        )
        return note

    async def interrupt(self, session_id: str, *, force: bool = False) -> bool:
        """打断当前持续动作。返回是否真的打断了。

        **打断睡觉 = 叫醒**：只把动作停掉是不够的——计划里那一步还在，下一个 tick
        又会把她放倒（看起来就是"打断了却马上又睡了，@ 她也没反应"）。
        所以这里走和「叫醒」同一套：停动作、清掉排队的计划、给一段不会再睡的保护期。
        """

        if not self.is_enabled(session_id):
            return False
        async with self.session_state(session_id) as state:
            action = state.current_action
            asleep = self._is_asleep(state)
            if asleep:
                await self._wake_up_state(
                    state, MessageContext(session_id=session_id, user_name="你", text="")
                )
                return True
            if not isinstance(action, dict):
                return False
            if not force and not action.get("interruptible", True):
                return False
            state.add_event("interrupt", {"action": action.get("type")})
            # 人点了中断：暂停着的那件也不再捡回来
            state.paused_action = {}
            # 外部打断（网页按钮 / 别的调用方）也是终态：记完再摘动作，顺序不能反
            await self._end_current_action(
                state,
                status=ToolStatus.FAILED,
                reason="被打断了" + ("（强制）" if force else ""),
            )
            return True

    async def interrupt_with_cancel(
        self,
        session_id: str,
        *,
        force: bool = True,
        wait_seconds: float = CANCEL_LOCK_WAIT_SECONDS,
        reason: str = "网页点了中断",
    ) -> dict[str, Any]:
        """网页「中断动作」按钮：**先发取消信号**，再尽量把状态清干净。

        为什么分两步：``interrupt`` 要拿世界状态锁，而慢工具 / 慢模型正握着那把锁，
        于是按钮只能卡到超时（旧实现回"她正在忙，稍等一下再打断"——那其实是**等锁超时**，
        不是打断成功）。取消请求不拿锁，所以这里先记一条：正在跑的那一轮会在检查点读到它、
        停下并自己清理；这里再试着拿锁清一次，拿不到就如实回「已请求取消」。
        """

        if not self.is_enabled(session_id):
            return {
                "ok": False,
                "interrupted": False,
                "cancelling": False,
                "note": "这个会话没启用虚拟世界",
            }
        self.request_cancel(session_id, reason=reason)
        try:
            done = await asyncio.wait_for(
                self.interrupt(session_id, force=force),
                timeout=max(0.1, float(wait_seconds)),
            )
        except asyncio.TimeoutError:
            return {
                "ok": True,
                "interrupted": False,
                "cancelling": True,
                "note": "已请求取消：她这一轮正在停（慢工具可能要过一会儿才真的停）",
            }
        if done:
            self.clear_cancel_request(session_id)
            return {
                "ok": True,
                "interrupted": True,
                "cancelling": False,
                "note": "已停止：手头的动作停下了",
            }
        if self.is_busy(session_id):
            return {
                "ok": True,
                "interrupted": False,
                "cancelling": True,
                "note": "已请求取消，正在停…（过几秒刷新状态页看停没停）",
            }
        self.clear_cancel_request(session_id)
        return {
            "ok": True,
            "interrupted": False,
            "cancelling": False,
            "note": "她本来就没在忙（暂不可取消）",
        }

    async def clear_plan(self, session_id: str) -> bool:
        """放弃还没做的安排（编辑器按钮与 /vw stop 用）。返回是否有东西被清掉。"""

        if not self.is_enabled(session_id):
            return False
        async with self.session_state(session_id) as state:
            plan = state.current_plan
            if not isinstance(plan, dict) or not plan.get("steps"):
                return False
            await self._cancel_plan_executions(plan)
            state.current_plan = None
            await self._log_event(
                state, "cancel", {"mode": "queue", "plan": True, "note": "放弃了还没做的安排"}
            )
            return True

    async def refresh_nickname(self, session_id: str) -> dict[str, Any]:
        """重新从平台读一次她现在的群名片（编辑器「重新获取」按钮用）。"""

        if not self.is_enabled(session_id):
            return {"ok": False, "card": "", "note": "这个会话没有启用虚拟世界"}
        card = ""
        try:
            card = str(await self.messenger.fetch_group_card(session_id) or "").strip()
        except Exception as exc:
            self._log("warning", f"读取群名片失败：{exc}")
        async with self.session_state(session_id) as state:
            before = state.bot_current_nickname
            if card:
                state.bot_current_nickname = card
                if not state.bot_base_nickname:
                    # 之前没记过原名，就把这次读到的当成原名
                    state.bot_base_nickname = card
                state.last_nickname_update_at = self._now()
            note = "" if card else "还没收到过这个群的消息，拿不到机器人句柄"
            await self._log_event(
                state,
                "nickname",
                {"manual": True, "to": card, "ok": bool(card), "note": note},
            )
        return {"ok": bool(card), "card": card, "before": before, "note": note}

    async def clear_all_states(self) -> int:
        """清掉所有会话的世界状态（切换预设时用）。记忆与日志不动。"""

        cleared = 0
        for session_id in list(self.state_session_ids()):
            try:
                await self.db.call("delete_state", session_id)
                cleared += 1
            except Exception as exc:
                self._log("warning", f"清状态失败 {session_id}: {exc}")
        self._event_ids.clear()
        self._last_decider_at.clear()
        return cleared

    async def repair_states_after_config_change(self) -> list[str]:
        """换过世界（地图 / 动作）之后修一遍状态，不清状态也不让她卡住。

        换了地图还不清状态时会出现两种"卡住"：人站在一个**已经不存在的房间**里，
        或者手上挂着**已经不存在的动作 / 地点**。这里就地修好并记一条日志——
        总比让她在虚空里发呆、或者每轮都去执行一个被丢弃的步骤要好。
        """

        notes: list[str] = []
        nodes = set(self.world.node_map())
        actions = set(self.world.action_map())
        default_node = self.default_node_id()
        for session_id in list(self.state_session_ids()):
            fixed: list[str] = []
            try:
                async with self.session_state(session_id) as state:
                    old_plan = state.current_plan
                    if isinstance(old_plan, dict):
                        removed = [step for step in old_plan.get('steps', []) if isinstance(step, dict)
                            and ((step.get('action') and step['action'] not in actions)
                                 or (step.get('target_node') and step['target_node'] not in nodes))]
                        await self._cancel_plan_executions({'steps': removed})
                    if state.node_id and state.node_id not in nodes:
                        fixed.append(f"地点 {state.node_id} 没了，落到 {default_node}")
                        state.node_id = default_node
                        state.node_since = self._now()
                    action = state.current_action
                    if isinstance(action, dict):
                        kind = str(action.get("type") or "")
                        node = str(action.get("target_node") or "")
                        if (kind and kind not in actions) or (node and node not in nodes):
                            fixed.append(f"丢掉手上的「{kind or '动作'}」")
                            # 配置改了、这个动作/地点没了：手上的事到此为止，也要有终态
                            await self._end_current_action(
                                state,
                                status=ToolStatus.FAILED,
                                reason=f"配置变更：{kind or '这个动作'}／{node or '这个地点'}已经没了",
                            )
                    plan = state.current_plan
                    if isinstance(plan, dict) and plan.get("steps"):
                        kept: list[dict[str, Any]] = []
                        for step in plan["steps"]:
                            if not isinstance(step, dict):
                                continue
                            kind = str(step.get("action") or "")
                            node = str(step.get("target_node") or "")
                            if (kind and kind not in actions) or (node and node not in nodes):
                                continue
                            kept.append(step)
                        if len(kept) != len(plan["steps"]):
                            fixed.append(f"排队的计划里删掉 {len(plan['steps']) - len(kept)} 步")
                            plan["steps"] = kept
                            if not kept:
                                state.current_plan = None
                    if fixed:
                        await self._log_event(
                            state, "repair", {"note": "；".join(fixed)}
                        )
            except Exception as exc:
                self._log("warning", f"修状态失败 {session_id}: {exc}")
            if fixed:
                notes.append(f"{self.scope_session(session_id)}：{'；'.join(fixed)}")
        return notes

    def state_session_ids(self) -> list[str]:
        """有世界状态的会话 id。"""

        try:
            return [
                str(item)
                for item in self.db.raw.list_state_ids()
                if str(item)
            ]
        except Exception:
            return []

    async def wake_up(self, session_id: str) -> bool:
        """手动叫醒（编辑器按钮 / `/vw 叫醒`）。

        走的是和「@ 她 + 唤醒词」完全一样的那套：停下动作、**清掉排队的计划**
        （否则计划里那一步「睡觉」下一个 tick 又把她放倒）、给一段不会再睡的保护期、
        顺手把群名片从「睡觉中」改回来。
        """

        if not self.is_enabled(session_id):
            return False
        async with self.session_state(session_id) as state:
            # 临睡期被叫醒 = "别睡了，再陪我一会儿"：把揣着的那一步睡觉丢掉
            was_sleeping = state.is_sleeping or state.state == STATE_DROWSY
            if state.state == STATE_DROWSY:
                state.drowsy_sleep_step = {}
                state.drowsy_started_world_time = 0
                state.drowsy_started_at = 0.0
                state.state = STATE_IDLE
            await self._wake_up_state(
                state, MessageContext(session_id=session_id, user_name="你", text="")
            )
            return was_sleeping

    def _hour_index(self, state: WorldState) -> int:
        return int(state.world_time * self.tick_seconds // 3600)

    def _count_autonomous(self, state: WorldState) -> None:
        hour = self._hour_index(state)
        if state.autonomous_hour_marker != hour:
            state.autonomous_hour_marker = hour
            state.autonomous_count_hour = 0
        state.autonomous_count_hour += 1

    def _within_hourly_limit(self, state: WorldState) -> bool:
        hour = self._hour_index(state)
        if state.autonomous_hour_marker != hour:
            return True
        return state.autonomous_count_hour < self.world.limits.max_autonomous_per_hour

    def reply_quota(self, state: WorldState) -> tuple[int, int]:
        """本小时被动回复的 ``(已用, 上限)``（上限 0 = 不限制）。

        分过组的会话共用同一份状态，所以这里天然就是"整组的额度"。
        """

        hour = self._hour_index(state)
        used = int(state.reply_count_hour or 0) if state.reply_hour_marker == hour else 0
        return used, max(0, int(self.world.limits.max_replies_per_hour or 0))

    def _passive_reply_allowed(self, state: WorldState) -> bool:
        """这一条被动回复还在额度内吗。"""

        used, limit = self.reply_quota(state)
        return limit <= 0 or used < limit

    def _count_passive_reply(self, state: WorldState) -> None:
        hour = self._hour_index(state)
        if state.reply_hour_marker != hour:
            state.reply_hour_marker = hour
            state.reply_count_hour = 0
        state.reply_count_hour = int(state.reply_count_hour or 0) + 1

    def _usage_keys(self) -> dict[str, str]:
        """当前这三种周期各自的键（本地时间；换天/换周/换月自动换键 = 重新计数）。"""

        now = self.local_now()
        iso = now.isocalendar()
        return {
            "day": f"d:{now.strftime('%Y-%m-%d')}",
            "week": f"w:{iso[0]}-{iso[1]:02d}",
            "month": f"m:{now.strftime('%Y-%m')}",
        }

    def action_quota_left(self, state: WorldState, action: ActionDef) -> int:
        """这个动作还剩几次可用（没有配额就返回一个很大的数）。"""

        quota = getattr(action, "quota", None)
        limits = quota.limits() if hasattr(quota, "limits") else {}
        table = dict((state.action_usage or {}).get(action.id) or {})
        keys = self._usage_keys()
        left: list[int] = []
        for period, limit in limits.items():
            if not limit or limit <= 0:
                continue
            key = keys.get(period, "")
            used = int(table.get(key, 0) or 0)
            left.append(max(0, int(limit) - used))
        return min(left) if left else 10 ** 6

    def exhausted_actions(self, state: WorldState) -> set[str]:
        """这一轮不能再用的动作 id（配额用尽）。"""

        return {
            action.id
            for action in self.world.actions
            if self.action_quota_left(state, action) <= 0
        }

    def _count_action_use(self, state: WorldState, action: ActionDef) -> None:
        """记一次动作使用（只记真正开始执行的那些）。"""

        table = dict((state.action_usage or {}).get(action.id) or {})
        for key in self._usage_keys().values():
            table[key] = int(table.get(key, 0) or 0) + 1
        # 只留最近的一小段，免得这个字典无限长
        if len(table) > 12:
            table = dict(sorted(table.items())[-12:])
        state.action_usage = {**(state.action_usage or {}), action.id: table}

    def _arrival_decision_allowed(self, state: WorldState) -> bool:
        """「走到新地方」这类决策有独立的每小时上限（不占自主行动额度）。"""

        hour = self._hour_index(state)
        if state.arrival_hour_marker != hour:
            return True
        limit = max(0, int(self.world.limits.max_arrival_decisions_per_hour))
        return state.arrival_count_hour < limit

    def _count_arrival_decision(self, state: WorldState) -> None:
        hour = self._hour_index(state)
        if state.arrival_hour_marker != hour:
            state.arrival_hour_marker = hour
            state.arrival_count_hour = 0
        state.arrival_count_hour += 1

    def _count_share(self, state: WorldState) -> None:
        hour = self._hour_index(state)
        if state.share_hour_marker != hour:
            state.share_hour_marker = hour
            state.share_count_hour = 0
        state.share_count_hour += 1

    def _share_allowed(self, state: WorldState) -> bool:
        hour = self._hour_index(state)
        if state.share_hour_marker != hour:
            return True
        return state.share_count_hour < self.world.limits.max_share_per_hour

    def _llm_plan_allowed(self, state: WorldState) -> bool:
        """是否还允许问 LLM 要计划（间隔 + 每小时次数双重限制）。"""

        limits = self.world.limits
        if self._now() - float(state.last_llm_plan_at or 0.0) < max(
            0, int(limits.llm_plan_min_interval_seconds)
        ):
            return False
        hour = self._hour_index(state)
        if state.llm_plan_hour_marker != hour:
            return True
        return state.llm_plan_count_hour < max(0, int(limits.max_llm_plan_per_hour))

    def _count_llm_plan(self, state: WorldState) -> None:
        hour = self._hour_index(state)
        if state.llm_plan_hour_marker != hour:
            state.llm_plan_hour_marker = hour
            state.llm_plan_count_hour = 0
        state.llm_plan_count_hour += 1
        state.last_llm_plan_at = self._now()

    def _llm_text_allowed(self, state: WorldState) -> bool:
        limits = self.world.limits
        hour = self._hour_index(state)
        if state.llm_text_hour_marker != hour:
            return True
        return state.llm_text_count_hour < max(0, int(limits.max_llm_text_per_hour))

    def _count_llm_text(self, state: WorldState) -> None:
        hour = self._hour_index(state)
        if state.llm_text_hour_marker != hour:
            state.llm_text_hour_marker = hour
            state.llm_text_count_hour = 0
        state.llm_text_count_hour += 1

    def _fallback_text(self) -> str:
        """她没话可说时的兜底：**什么都不说**。

        以前这里从一句写死的通用短句池里随机挑一句（"……有人在吗？"）。
        那些句子跟任何人设都不搭，说出来只会让群里看到一句不属于这个角色的话；
        保持安静反而更像一个真的人。
        """

        return ""

    def _watermark(self, state: WorldState, session_id: str = "") -> tuple[float, int]:
        """这个会话的"已回应水位线"。

        分过组时留档只有一份，但"回过话"是逐会话的：在群里答过，不该把
        私聊里还没答的留言也一起标成答过了。
        """

        target = str(session_id or state.session_id)
        if target == str(state.session_id):
            return (
                float(state.chat_replied_until or 0.0),
                int(state.chat_replied_seq or 0),
            )
        info = (getattr(state, "chat_watermarks", None) or {}).get(target) or {}
        return float(info.get("until") or 0.0), int(info.get("seq") or 0)

    def _set_watermark(
        self, state: WorldState, session_id: str, *, until: float, seq: int
    ) -> None:
        target = str(session_id or state.session_id)
        if target == str(state.session_id):
            state.chat_replied_until = float(until)
            state.chat_replied_seq = int(seq)
            return
        state.chat_watermarks = {
            **(getattr(state, "chat_watermarks", None) or {}),
            target: {"until": float(until), "seq": int(seq)},
        }

    def chat_context(
        self, state: WorldState, session_id: str = ""
    ) -> list[dict[str, Any]]:
        """进提示词的最近群聊（时间窗 + 条数双重限制）。

        注意：这里只裁剪「带进提示词」的那份视图，原始留档由 :meth:`note_presence`
        按 `context.chat_history_max` 维护，所以重启后还能恢复。
        """

        config = self.world.decider
        until, seq = self._watermark(state, session_id)
        return state.recent_chat_within(
            now=self._now(),
            seconds=max(60, int(config.chat_window_minutes) * 60),
            limit=max(1, int(self.world.context.chat_lines)),
            # 已经回应过的消息不再回放：她对那些话已经答过了，再带进去只会重复回应
            after=until,
            after_seq=seq,
            # 只算**这里**的留言：别处的话归别处，不然她会在群里答私聊的问题
            only_session=str(session_id or state.session_id),
        )

    async def export_bundle(self, session_id: str = "", *, limit: int = 80) -> str:
        """把「她的现状 / 最近对话 / 计划 / 记忆」拼成一份 Markdown（用户 m11096）。

        用户要的是"整份拿走看一眼"：不用再一页一页翻，也不用先想清楚要导哪一块。
        """

        target = str(session_id or "").strip()
        key = self.state_key(target) if target else target
        state = await self.load_state(key) if key else None
        where = ""
        if state is not None:
            node = self.node(state.node_id)
            where = (node.name or node.id) if node else state.node_id
        lines: list[str] = [f"# 导出：{target or '全部会话'}", ""]
        if state is not None:
            lines += [
                "## 现状",
                f"- 在哪：{where}",
                f"- 世界时间：{self._duration_text(int(state.world_time) * int(getattr(self, 'tick_seconds', 5) or 5))}（第 {state.world_time} 拍）",
                f"- 心情：{state.mood}（精力 {state.energy:.2f} / 无聊 {state.boredom:.2f}）",
                "",
            ]
        lines += ["## 最近对话"]
        rows = self.chat_window(state, target)[-max(1, int(limit)):] if state is not None else []
        for item in rows:
            name = "她" if item.get("is_self") else str(
                item.get("name") or item.get("user_id") or "有人"
            ).strip()
            text = " ".join(str(item.get("text") or "").split())
            if text:
                lines.append(f"- {name}：{text}")
        lines += ["", "## 计划"]
        plan = getattr(state, "current_plan", None) if state is not None else None
        if isinstance(plan, dict) and plan:
            lines.append(f"- 目标：{plan.get('goal') or plan.get('desc') or '（没写）'}")
            for index, step in enumerate(plan.get("steps") or [], 1):
                if isinstance(step, dict):
                    done = "✅" if step.get("done") else "▢"
                    lines.append(f"  {done} {index}. {step.get('desc') or step.get('type') or ''}")
        else:
            lines.append("- 现在没有在做计划。")
        lines += ["", "## 记忆"]
        memories = await self.db.call("query_memories", session_id=target or None, limit=200)
        for memory in memories or []:
            if isinstance(memory, dict):
                text = str(
                    memory.get("text") or memory.get("content") or memory.get("summary") or ""
                ).strip()
            else:
                text = str(getattr(memory, "text", "") or "").strip()
            if text:
                lines.append(f"- {text}")
        if not memories:
            lines.append("- 还没有记住的事。")
        return chr(10).join(lines) + chr(10)

    def chat_window(
        self, state: WorldState, session_id: str = ""
    ) -> list[dict[str, Any]]:
        """时间窗内的全部群聊（含她已经回应过的那批）。

        提示词需要完整的一段：水位线以前的内容会被压成一条概览、之后的原样列出，
        但两边都不该从上下文里消失（否则她下一轮就像失忆）。

        时间窗只决定「最近这一段在聊什么」，两边都不受它"整段消失"的影响：
        **她已经回过话的部分**按水位线原样补进来（聊过一个小时之后，"刚才在说什么"
        不该只剩一行概览，那会导致接不上话）；**她还没回过的话**按条数补进来——
        他中午留了一句、她隔了五小时才醒，那句话照样在。

        「最多带几行」是**按会话各自算**的：这里那一份取 `chat_lines` 行，
        别处同时听到的取 `chat_elsewhere_lines` 行。以前是在所有会话的留档上一起取
        "最近 N 行"，于是私聊聊得多的时候，群里刚说的话会被挤出去。

        ``session_id`` 就是"这一轮要说给谁听 / 她的这句话落在哪儿"：
        **凡是有明确目标的定向入口（回复、续说、定向自主发言、测评、自主提示词预览）
        都必须传目标会话**，让 `current_session` 和这里取的是同一份——
        不传就等于按代表会话（``state.session_id``）取，目标会话的话可能只落进
        "别处听到的"那一块，她也会觉得"我明明在那边说话，上下文却是这边的"。
        没有明确目标的**全组视图**入口（例如 :meth:`_ask_llm_for_plan` 那种
        "她自己决定下一步做什么"的计划轮）才故意不传：那一轮她还没决定在哪儿说，
        所以按代表会话取一份、别处的当背景，正是想要的语义。
        """

        config = self.world.decider
        context = self.world.context
        target = str(session_id or state.session_id or "")
        rows = state.chat_window(
            now=self._now(),
            seconds=max(60, int(config.chat_window_minutes) * 60),
        )
        here: list[dict[str, Any]] = []
        elsewhere: list[dict[str, Any]] = []
        for item in rows:
            if self._chat_origin(item, state) == target:
                here.append(item)
            else:
                elsewhere.append(item)
        line_limit = max(1, int(context.chat_lines))
        picked = [
            *take_last_chat_groups(here, line_limit),
            *take_last_chat_groups(elsewhere, max(0, int(context.chat_elsewhere_lines))),
        ]

        # 时间窗只管"最近这一段在聊什么"，不该决定**她还没回的话**在不在。
        # 他中午留了一句、她隔了五小时才醒过来，那窗口早就过了；照旧只按时间窗取，
        # 这句话就从提示词里整段消失，读起来就是"中间那 20 分钟没了"。
        # 所以挑完窗口内的行之后，再把本会话**还没回过**的最近 N 组按条数补进来
        # （N 就是带几行聊天记录那个上限），按 seq 去重后合并排序。
        # 已经回过话的那条路不受影响：下面 _merge_answered_chat 照旧按水位线补。
        until, seq = self._watermark(state, target)
        pending: list[dict[str, Any]] = []
        for item in state.recent_chat or []:
            if self._chat_origin(item, state) != target:
                continue
            # 静默只结束调度，不代表她已经开口；仍保留在本窗新增对话中。
            if not chat_item_is_fresh(item, replied_until=until, replied_seq=seq):
                continue
            pending.append(item)
        pending = take_last_chat_groups(pending, line_limit)

        def _seq(row: dict[str, Any]) -> int:
            return int(row.get("seq") or 0)

        seen = {_seq(item) for item in picked if _seq(item)}
        picked = [
            *(item for item in pending if not _seq(item) or _seq(item) not in seen),
            *picked,
        ]
        picked.sort(key=_seq)
        return self._merge_answered_chat(state, target, picked)

    @staticmethod
    def _chat_origin(item: dict[str, Any], state: WorldState) -> str:
        """一条留档算在哪个会话头上（老条目没有 origin：算作她的存档会话）。"""

        return str(item.get("origin") or state.session_id or "")

    def _merge_answered_chat(
        self, state: WorldState, target: str, current: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """把最近这批"已经回过话"的原样补进来（不限时间），按 seq 去重后按时间排好。"""

        until, seq = self._watermark(state, target)
        limit = max(0, int(self.world.context.chat_answered_lines))
        extra: list[dict[str, Any]] = []
        for item in reversed(list(state.recent_chat or [])):
            if str(item.get("origin") or state.session_id) != target:
                continue
            if chat_item_is_fresh(item, replied_until=until, replied_seq=seq):
                continue
            extra.append(item)
        # 按"合并后的行"限额（同一个人连着说的算一行）
        extra = take_last_chat_groups(list(reversed(extra)), limit)
        if not extra:
            return current
        seen = {int(item.get("seq") or 0) for item in current}
        # extra 已经是"从早到晚"（上面 reverse 回来过），直接按顺序补在前面
        older = [item for item in extra if int(item.get("seq") or 0) not in seen]
        return [*older, *current]

    def chat_context_for_reply(
        self,
        state: WorldState,
        ctx: MessageContext,
        *,
        exclude_entries: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """接管回复用的群聊背景：把**本轮 batch 里的事件**整个从背景里摘掉。

        本轮那几条紧接着会以聊天记录的格式单独交给模型（见 ``build_reply_user_prompt``），
        留在背景里等于同一个事件在提示词里出现两遍——模型会以为对方把话重复说了好几次。

        排除的判定依据是**事件身份**：留档条目身上带着 ``event_key``（登记时按
        ``origin + message_id`` / ``origin + 内部 id`` 算出来的），键相同就是同一个事件。

        ``exclude_entries``（本轮 batch 的结构化条目）里没有身份的条目才走**有限兜底**：
        要求「来源相同 + 用户相同 + 正文核心一致」，边界限于本轮这一批。
        它绝不会按正文删掉用户真实的重复发言——那些条目有自己的身份键，不在排除集合里。
        """

        context = self.chat_window(state, ctx.session_id)
        if not context:
            return context
        entries = [item for item in (exclude_entries or []) if isinstance(item, dict)]
        if not entries:
            # 老路径（调用方没给 batch）：只尝试摘掉最后一条对得上的
            last = context[-1]
            if last.get("is_self"):
                return context
            same_user = str(last.get("user_id") or "") == str(ctx.user_id or "unknown")
            if same_user and _same_text(
                str(last.get("text") or ""), str(ctx.text or "")
            ):
                return context[:-1]
            return context
        keys = {
            str(item.get("event_key") or "")
            for item in entries
            if str(item.get("event_key") or "")
        }
        # 兜底表：只有"没有身份"的条目才登记，键是 (来源, 用户, 正文核心)
        loose: set[tuple[str, str, str]] = set()
        for entry in entries:
            if str(entry.get("event_key") or ""):
                continue
            core = " ".join(chat_core_text(str(entry.get("text") or "")).split())
            if not core:
                continue
            loose.add(
                (
                    str(entry.get("origin") or ""),
                    str(entry.get("user_id") or ""),
                    core,
                )
            )
        kept: list[dict[str, Any]] = []
        for item in context:
            item_key = self.event_key_of(item)
            if item_key and item_key in keys:
                continue
            if not item_key and loose:
                origin = str(item.get("origin") or state.session_id or "")
                who = str(item.get("user_id") or "")
                core = " ".join(chat_core_text(str(item.get("text") or "")).split())
                if core and (origin, who, core) in loose:
                    continue
            kept.append(item)
        return kept

    async def quote_in_records(self, session_id: str, text: str) -> bool:
        """被引用的那条，聊天记录里还看得到吗。

        看得到就只给她一个开头（让她自己往上对照：省 token，也更像人）；
        看不到（很久以前的、已经掉出留档的）才需要把原文写进提示词。
        """

        probe = " ".join(str(text or "").split())[:24]
        if not probe or not self.is_enabled(session_id):
            return False
        try:
            state = await self.load_state(session_id, cold_start=False)
        except Exception:
            return False
        # 只看"这一轮真的会带进提示词"的那一份（时间窗 + 已回过的那截），
        # 原始留档里还留着、但早就没带进去的那几条，说了"照上面看"她也找不到
        for item in self.chat_window(state, session_id):
            body = " ".join(str(item.get("text") or "").split())
            if probe in body:
                return True
        return False

    async def chat_images_for_reply(
        self, session_id: str, limit: int
    ) -> list[dict[str, Any]]:
        """聊天记录里最近几张图（可以直接交给多模态主模型看的那几张）。

        返回按时间排好、带 ``label``（图1 / 图2…）——编号要和这一轮真的附上去的
        那几张一一对应，提示词里的「（见图N）」才有意义。
        """

        if int(limit or 0) <= 0 or not self.is_enabled(session_id):
            return []
        async with self.session_state(session_id) as state:
            return self.pick_chat_images(state, session_id, int(limit))

    def pick_chat_images(
        self, state: WorldState, session_id: str, limit: int
    ) -> list[dict[str, Any]]:
        """（调用方负责持锁）取这个会话聊天记录里最近的几张图。

        两轮取：**先对方发的**（她主要要看别人给她的图），**再她自己发过的**
        （有人回头说「你那张」时她得想得起来那是什么）。以前把 ``is_self``
        一刀排除，于是她自己刚发的照片在下一轮开口之前就等于不存在了（阶段 B3）。
        同一张图只算一张；地址失效但还留着媒体 id 的，从本机资产库补一个能用的地址。
        """

        limit = max(0, int(limit or 0))
        if limit <= 0:
            return []
        target = str(session_id or state.session_id)
        rows = [
            item
            for item in self.chat_window(state, target)
            if str(item.get("origin") or state.session_id) == target
        ]
        picks: list[dict[str, Any]] = []
        seen: set[str] = set()
        for mine in (False, True):
            group: list[dict[str, Any]] = []
            for item in reversed(rows):
                if bool(item.get("is_self")) != mine:
                    continue
                if str(item.get("image_kind") or "") == "meme":
                    # 收藏里的表情包不占多模态输入：她只需要知道"我发过哪个"（文字已留档）
                    continue
                # 最后会整体倒序；这里也要倒取同条消息内的图，保留原始位置。
                # 否则首轮的图 1 到下一轮会变成最后一张，和附件候选错位。
                pairs = _row_image_refs(item)
                for position in range(len(pairs), 0, -1):
                    ref, media_id = pairs[position - 1]
                    key = ref or media_id
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    source = ref
                    if not source and media_id:
                        # 地址没留下来（太长的 base64 不进留档）：用本地资产库的那一份
                        source = self.media_file_source(media_id)
                        if not source:
                            continue
                    group.append(
                        {
                            "url": source,
                            "at": float(item.get("at") or 0.0),
                            "who": "her" if mine else "user",
                            "media_id": media_id,
                            # 这一张在留档里的坐标：展示记账的 occurrence 要它
                            # （``{session}#{seq}#{index}``，见 core/state.py 的行内 seq）
                            "seq": int(item.get("seq") or 0),
                            "index": position,
                        }
                    )
                    if len(group) >= limit:
                        break
                if len(group) >= limit:
                    break
            # 每组内部按时间序（先来的在前），组与组之间是优先级：对方 > 她自己
            group.reverse()
            picks.extend(group)
        picks = picks[:limit]
        for index, pick in enumerate(picks, start=1):
            pick["label"] = f"图{index}"
        return picks

    def mark_chat_replied(
        self,
        state: WorldState,
        session_id: str = "",
        *,
        keys: set[str] | None = None,
    ) -> None:
        """她真的开口了：把这一批群聊压成概览，并把"已回应水位线"往前推。

        水位线之后的消息才是"还没回应过的"，会原样进提示词；水位线以内（也就是她刚
        回应过的这批）压成一条概览，供下一轮了解背景，不再重复回应。

        ``keys``：这一轮**实际处理过的事件身份**。给了它就只推到这些事件的边界——
        她说话这会儿新到的消息不该被一起标成"已回应"（下一轮就再也看不见了）。
        没给（老调用方）就沿用"推到本会话此刻最新那条"的老行为。
        """

        now = self._now()
        target = str(session_id or state.session_id)
        previous, previous_seq = self._watermark(state, target)
        if keys is not None:
            # 只算"这一轮真的回过"的那几条：本轮之后才到的消息留在水位线外。
            # **预览必须和它同源**：下面这几条是这一轮真的处理过的事件集合，
            # 发送期间新到的消息不算，否则下一轮的「你刚回应过的那批」里会冒出
            # 她根本没看过的新话——她会当成"我刚才回过这个"。
            answered = [
                item
                for item in state.recent_chat
                if str(item.get("origin") or state.session_id) == target
                and str(item.get("event_key") or "") in keys
            ]
            preview = _summarize_batch(answered)
            if preview:
                # 按会话存：群里回的那批不该跑到私聊里当"刚聊过的"
                state.chat_previews = {
                    **dict(state.chat_previews or {}),
                    target: {"text": preview, "at": now},
                }
            if not answered:
                return
            bound_seq = max([int(item.get("seq") or 0) for item in answered] or [0])
            bound_at = max([float(item.get("at") or 0.0) for item in answered] or [0.0])
            self._set_watermark(
                state,
                target,
                until=max(previous, bound_at),
                seq=max(previous_seq, bound_seq),
            )
            return
        # 老调用方（没给 keys）：沿用"推到本会话此刻最新那条"的老行为，
        # 预览也还是这个会话里全部没回应过的消息——它没法知道哪几条真的处理了。
        batch = [
            item
            for item in state.recent_chat
            if (
                str(item.get("origin") or state.session_id) == target
                and chat_item_is_fresh(
                    item,
                    replied_until=previous,
                    replied_seq=previous_seq,
                )
            )
        ]
        preview = _summarize_batch(batch)
        if preview:
            state.chat_previews = {
                **dict(state.chat_previews or {}),
                target: {"text": preview, "at": now},
            }
        _, seq_now = self._watermark(state, target)
        # 水位线推到"这个会话里最新那条"：跨会话的水位线不能互相顶掉
        session_seq = max(
            [
                int(item.get("seq") or 0)
                for item in state.recent_chat
                if str(item.get("origin") or state.session_id) == target
            ]
            or [int(state.chat_seq or 0)]
        )
        self._set_watermark(
            state, target, until=now, seq=max(session_seq, seq_now)
        )

    def _remember_replied_batch(self, batch: list[dict[str, Any]]) -> None:
        """记下这一轮**实际处理过**的事件身份（按会话分组），等真发出去了再提交。

        **覆盖而不是累积**：这一轮被作废（打断 / 没发出去）时，上一轮留下的旧身份
        不该在下一轮被顺手标成"已回应"——那正好会吞掉没处理过的消息。
        """

        grouped: dict[str, set[str]] = {}
        texts: dict[str, dict[str, dict[str, Any]]] = {}
        for record in batch:
            key = self.event_key_of(record)
            target = str(record.get("origin") or record.get("session") or "")
            if key and target:
                grouped.setdefault(target, set()).add(key)
                # 正文指纹只在"这一批真的发出去"之后才算数（见 mark_decision_replied）
                texts.setdefault(target, {})[key] = {
                    "origin": target,
                    "user_id": str(record.get("user_id") or ""),
                    "raw_text": str(record.get("raw_text") or record.get("text") or ""),
                }
        for target, keys in grouped.items():
            self._replied_batch_keys[target] = keys
            self._replied_batch_texts[target] = texts.get(target, {})
        # 只留最近若干个会话：这是个短命的"待提交"表，不是缓存
        if len(self._replied_batch_keys) > 32:
            for stale in list(self._replied_batch_keys)[:-32]:
                self._replied_batch_keys.pop(stale, None)
                self._replied_batch_texts.pop(stale, None)

    def _note_replied_batch_texts(self, session_id: str) -> None:
        """这一批**真的发出去了**：把其中的正文记成"已答复"。

        只在这一批确认发送之后调用——没发出去就标"答过"，下一次同一句话会被吞掉，
        那才是真的漏回。
        """

        pending = self._replied_batch_texts.pop(str(session_id or ""), None)
        if not pending:
            return
        for payload in pending.values():
            self.note_incoming_answered(payload)

    def _drop_replied_batch_texts(self, session_id: str) -> None:
        """这一批作废了（被打断 / 持久批次已存在）：正文指纹一并丢掉。"""

        self._replied_batch_texts.pop(str(session_id or ""), None)

    @staticmethod
    def _generation_delivery(segment: GeneratedSpeechSegment) -> ReplyOutcome:
        context = segment.context
        return ReplyOutcome(ok=True, decision_id=segment.delivery_decision_id or context.decision_id,
            input_event_ids=list(context.input_event_ids), topic_snapshot=context.topics(),
            topic_source_snapshot=context.sources(), topic_communicative_act=context.communicative_act,
            topic_request_event_id=context.request_event_id, topic_request_text=context.request_text)

    async def prepare_generated_speech(self, segment: GeneratedSpeechSegment) -> bool:
        """Persist this phase's identity even if its authority is subsequently revoked."""
        context = segment.context
        decision = await self.db.call('get_decision', context.decision_id)
        if (not decision or decision.get('scope_id') != self.topic_scope(context.origin_session_id)
                or decision.get('session_id') != context.origin_session_id):
            return False
        delivery_id = segment.delivery_decision_id or context.decision_id
        if self.topic_scope(segment.target_session_id) != decision.get('scope_id'):
            return False
        if segment.delivery_decision_id:
            child = await self.db.call('get_decision', delivery_id)
            expected = {'execution_id': delivery_id, 'authority_decision_id': context.decision_id, 'generation_phase_id': context.phase_id}
            if (not child or child.get('scope_id') != decision.get('scope_id')
                    or child.get('session_id') != context.origin_session_id
                    or child.get('side_effects', {}) != expected):
                return False
        existing = next((row for row in await self._decision_segments(delivery_id)
                         if row['segment_id'] == f'{segment.segment_id}:0'), None)
        if existing and existing.get('status') in {SEND_UNKNOWN, SEND_ACCEPTED, SEND_DELIVERED}:
            return False
        actual_inputs = {str(row['event_id']) for row in decision.get('inputs', [])}
        if not set(context.input_event_ids).issubset(actual_inputs):
            return False
        mappings = []
        for row in context.topics():
            topic = Topic.from_row(row)
            facts = topic.details.get('facts') or [topic.summary]
            if any(str(fact).strip() and str(fact).strip() in segment.text for fact in facts):
                mappings.append({'topic_id': topic.topic_id,
                    'information_revision': topic.information_revision,
                    'policy_revision': int(topic.details.get('visibility', {}).get('policy_revision', 1)),
                    'source_ids': list(topic.source_event_ids)})
        await self.db.call('prepare_outbox_segment', f'{segment.segment_id}:0',
            decision_id=delivery_id, target_session_id=segment.target_session_id,
            text=segment.text, topic_mappings=mappings,
            communicative_act=context.communicative_act, now=self._now())
        delivery = self._generation_delivery(segment)
        if not await self.prepare_topic_reply(delivery, segment.target_session_id,
                [segment.text], validate_only=True):
            await self.db.call('reject_generated_segment', f'{segment.segment_id}:0',
                now=self._now())
            return False
        return True

    async def _note_failed_dm(
        self,
        outcome: Any,
        state: Any,
        failed: list[str],
        reasons: dict[str, str] | None = None,
    ) -> None:
        """她想私聊的地方没发出去时，把这件事记成她下一轮的一次性旁白（用户 m00001）。

        以前这里会自动回原会话补一句「刚才想跟…单独说两句，话没发出去（…）」，
        用户截图说那是"系统回执"，不该由机器人替她说。现在只记账：写进
        ``WorldState.delivery_miss_note``，下一轮回复时当旁白注入一次、注入即清空。
        不静默——她下一轮真能看见"刚才那句话没送到"，只是提不提由她自己决定。
        """

        targets = [str(item) for item in failed if str(item) and str(item) != str(getattr(outcome, "session_id", ""))]
        if not targets:
            return
        # 原因优先用**这次投递回执里的真话**（平台说了什么），其次才是
        # unreachable_reason 的预判；两样都没有才给通用说法。
        why = ""
        for target in targets:
            why = str((reasons or {}).get(target) or "").strip()
            if why:
                break
        if not why:
            for target in targets:
                why = self.unreachable_reason(target)
                if why:
                    break
        note = self.delivery_miss_hint(targets, state=state, reason=why)
        stored = await self.note_delivery_miss(outcome.session_id, note)
        if not stored:
            outcome.notes.append(f"想私聊 {'、'.join(targets)} 但没发出去")
            return
        await self._log_event(
            state,
            "delivery_fallback",
            {
                "text": note,
                "targets": targets,
                "raw": self.delivery_failed_note(targets, state=state, reason=why),
            },
            target=outcome.session_id,
        )

    async def send_generated_speech(self, segment: GeneratedSpeechSegment, *, sender=None) -> SendReceipt:
        """Send one immutable phase segment; unknown never gets a replacement identity."""
        target = segment.target_session_id
        if not await self.prepare_generated_speech(segment):
            rows = await self._decision_segments(segment.delivery_decision_id or segment.context.decision_id)
            prior = next((row for row in rows if row['segment_id'] == f'{segment.segment_id}:0'), {})
            return SendReceipt(target=target, status=prior.get('status', SEND_FAILED),
                platform_message_ids=prior.get('platform_message_ids', []))
        segment_id = f'{segment.segment_id}:0'
        if await self.db.call('begin_segment_send', segment_id, now=self._now()):
            try:
                receipt = as_receipt(await sender() if sender is not None else
                    await self.messenger.send_text(target, [segment.text]), target=target)
            except Exception as exc:
                receipt = SendReceipt(target=target,
                    status=SEND_UNKNOWN if isinstance(exc, (TimeoutError, ConnectionError)) else SEND_FAILED)
            await self.record_topic_reply_receipt(self._generation_delivery(segment), target,
                [segment.text], receipt, segment_prefix=segment.segment_id, finish=False)
            return receipt
        rows = await self._decision_segments(segment.delivery_decision_id or segment.context.decision_id)
        prior = next((row for row in rows if row['segment_id'] == segment_id), {})
        return SendReceipt(target=target, status=prior.get('status', SEND_UNKNOWN),
            platform_message_ids=prior.get('platform_message_ids', []))

    async def prepare_topic_reply(self, outcome: ReplyOutcome, session_id: str, messages: list[str], *, validate_only: bool = False, segment_prefix: str = "") -> list[str]:
        """Freeze final text segments and recheck authority before platform calls."""
        from ..topic_policy import PolicyTarget, RequestEvidence, authorize
        decision_id = outcome.decision_id
        if not decision_id:
            return list(messages)
        topic_ids = list(dict.fromkeys(str(row.get("topic_id") or "") for row in outcome.topic_snapshot if row.get("topic_id")))
        try:
            snapshot = await self.db.call("get_topic_snapshot", topic_ids, scope_id=self.topic_scope(session_id), now=self._now())
            topics = {str(topic_id): Topic.from_row(row) for topic_id, row in snapshot["topics"].items()}
            evidence = RequestEvidence(session_id=session_id, event_id=(outcome.input_event_ids or [""])[0], explicit_question=False,
                                       source_event_ids=tuple(outcome.input_event_ids))
            decision = await self.db.call("get_decision", decision_id)
            if not decision or (decision.get("scope_id") != self.topic_scope(session_id)
                    and not (outcome.trusted_delivery and not topic_ids and not outcome.topic_source_snapshot)):
                if not validate_only:
                    await self.db.call("finish_decision", decision_id, "failed", now=self._now(), error="会话分组已变更")
                return []
            from ..topic_question_evidence import question_evidence
            latest_dream_time = max((float(row.get("occurred_at") or 0) for row in snapshot["sources"].values()
                                     if row.get("origin_session_id") == session_id and row.get("reality_kind") == "fiction" and row.get("event_kind") == "dream"), default=0.0)
            for source_id, frozen_source in outcome.topic_source_snapshot.items():
                current_source = snapshot["sources"].get(source_id)
                if current_source is None or json.dumps(current_source, sort_keys=True, ensure_ascii=False) != frozen_source:
                    if not validate_only:
                        await self.db.call("finish_decision", decision_id, "failed", now=self._now(), error="发送前来源事实或权限版本变更")
                    return []
            for topic_id in topic_ids:
                topic = topics.get(topic_id)
                if topic is not None:
                    evidence = question_evidence(topic, snapshot["sources"], session_id=session_id,
                        event_id=outcome.topic_request_event_id, text=outcome.topic_request_text,
                        now=self._now(), latest_dream_time=latest_dream_time)
                frozen = next((Topic.from_row(row) for row in outcome.topic_snapshot if str(row.get("topic_id") or "") == topic_id), None)
                changed = topic is None or frozen is None or topic.information_revision != frozen.information_revision or topic.version != frozen.version
                if changed or not authorize(topic, snapshot["sources"], PolicyTarget(scope_id=self.topic_scope(session_id), session_id=session_id), outcome.topic_communicative_act, evidence, now=self._now()):
                    if not validate_only:
                        await self.db.call("finish_decision", decision_id, "failed", now=self._now(), error="发送前谈资权限或版本失效")
                    return []
            if validate_only:
                return list(messages)
            for index, text in enumerate(messages):
                mappings = []
                for topic_id in topic_ids:
                    topic = topics[topic_id]
                    # Conservative grounded mapping: model declarations alone never count.
                    facts = topic.details.get("facts") or [topic.summary]
                    if any(str(fact).strip() and str(fact).strip() in text for fact in facts):
                        mappings.append({"topic_id": topic_id, "information_revision": topic.information_revision,
                            "policy_revision": int(topic.details.get("visibility", {}).get("policy_revision", 1)),
                            "source_ids": list(topic.source_event_ids)})
                await self.db.call("prepare_outbox_segment", f"{segment_prefix or decision_id}:{index}", decision_id=decision_id,
                                   target_session_id=session_id, text=text, topic_mappings=mappings, communicative_act=outcome.topic_communicative_act, now=self._now())
            return list(messages)
        except Exception as exc:
            self._log("warning", f"发送前持久校验失败，停止发送：{exc}")
            return []

    async def recover_topic_exposures(self) -> None:
        """Idempotently reconcile confirmed persisted sends; never resend unknowns."""
        for status in (SEND_ACCEPTED, SEND_DELIVERED):
            cursor = ""
            while True:
                rows = await self.db.call("list_outbox_segments", status=status, limit=1000, cursor=cursor)
                if not rows:
                    break
                for row in rows:
                    await self.db.call("finalize_segment_exposure", row["segment_id"],
                        now=self._now())
                cursor = rows[-1]["next_cursor"]
        try:
            await self.db.call('recover_agent_reports', self._now())
        except Exception as exc:
            self._log('warning', f'Agent 汇报恢复失败：{exc}')
        # B3：顺路把上次没落终态的 Agent 任务按 interrupted 收尾。挂在**这一条既有的
        # 启动恢复路径**上（`main.initialize()` 会调它），所以不新增启动钩子、
        # 也不改 main.py；总开关关着时它什么都不碰（见 `recover_agent_tasks`）。
        try:
            await self.recover_agent_tasks()
        except Exception as exc:  # 收尾失败不该拖垮别的恢复
            self._log("debug", f"Agent 任务启动收尾失败：{exc}")

    async def record_topic_reply_receipt(self, outcome: ReplyOutcome, session_id: str, messages: list[str], receipt: SendReceipt, *, segment_prefix: str = "", finish: bool = True) -> None:
        decision_id = outcome.decision_id
        if not decision_id:
            return
        rows = await self.db.call("list_outbox_segments", decision_id=decision_id, limit=100)
        by_index = {int(item.get("index", -1)): item for item in receipt.segment_receipts}
        if not by_index and receipt.status in {SEND_ACCEPTED, SEND_DELIVERED, SEND_FAILED} and not receipt.partial:
            by_index = {index: {"status": receipt.status, "platform_message_ids": receipt.platform_message_ids} for index in range(len(messages))}
        decision = await self.db.call("get_decision", decision_id)
        frozen_scope = str((decision or {}).get("scope_id") or "")
        statuses = []
        for index, text in enumerate(messages):
            item = by_index.get(index, {"status": SEND_UNKNOWN})
            status = str(item.get("status") or SEND_UNKNOWN)
            statuses.append(status)
            segment_id = f"{segment_prefix or decision_id}:{index}"
            await self.db.call("record_segment_receipt", segment_id, status=status,
                platform_message_ids=item.get("platform_message_ids", ()), now=self._now())
            if status not in {SEND_ACCEPTED, SEND_DELIVERED}:
                continue
            if ":image:" not in segment_id:
                from ..routing_context import RoutingMessage
                self.routing_context.record(RoutingMessage(event_id=segment_id, origin_session_id=session_id,
                    text=text, is_bot=True, occurred_at=time.time(), capture_source="cooperative_send",
                    delivery=status, send_operation_id=segment_id,
                    message_id=str(next(iter(item.get("platform_message_ids") or []), ""))))
                if self.routing_sent_sink is not None:
                    self.routing_sent_sink(session_id, text, operation_id=decision_id, segment_id=segment_id,
                        status=status, message_ids=item.get("platform_message_ids", ()))
            await self.db.call("finalize_segment_exposure", segment_id,
                now=self._now())

    async def send_topic_routed_text(self, outcome: ReplyOutcome, target: str, texts: list[str]) -> SendReceipt:
        # 发不出去就别假装发（用户 m00001 需求 B）：ad-hoc 私聊 umo、又没共同群，
        # QQ 那边会静默丢掉。提前判掉，原因随回执带回去写进补话。
        # 2026-10-29 实机：`mika:FriendMessage:997017474` 在通讯录里没有档案、
        # 也没记过共同群，于是这里直接判"发不出去"——可那条 umo 本来就是宿主
        # 转发过来的真实私聊会话，平台侧是能送的。现在把要不要发交给 messenger：
        # 它先看好坏（好友名单 / 共同群），问不到就直接试一次普通私聊，失败原因
        # 随回执回来。这一层只留一个"连尝试都不可能"的兜底。
        self._prime_person_hint(str(getattr(outcome, "session_id", "") or ""), target)
        unreachable = self.unreachable_reason(target)
        if unreachable and not self._can_try_anyway(target):
            return SendReceipt(target=target, status=SEND_FAILED, error=unreachable, segments=0)
        bindings = outcome.pending_speech_bindings.get(target)
        # 这一段是不是走"群临时会话"发出去的（用户 m00001 需求 11）：逐段汇总，
        # 因为聚合回执是新造的，不带上就会被丢掉。
        via_temp = False
        if outcome.requires_generation_bindings and bindings is None:
            raise ValueError('required routed generation bindings lost')
        if bindings is not None:
            if len(bindings) != len(texts) or any(binding is None for binding in bindings):
                raise ValueError('routed generation bindings lost')
            receipts = []
            errors: list[str] = []
            for index, binding in enumerate(bindings):
                receipt = await self.send_generated_speech(binding)
                via_temp = via_temp or bool(getattr(receipt, 'via_temp', False))
                detail = str(getattr(receipt, 'error', '') or '')
                if detail:
                    errors.append(detail)
                receipts.append({'index': index, 'status': receipt.status,
                    'platform_message_ids': receipt.platform_message_ids})
            accepted = sum(row['status'] in {SEND_ACCEPTED, SEND_DELIVERED} for row in receipts)
            return SendReceipt(target=target,
                status=SEND_ACCEPTED if accepted else SEND_UNKNOWN if any(row['status'] == SEND_UNKNOWN for row in receipts) else SEND_FAILED,
                # 原因要带回去：以前聚合回执把 error 丢了，日志里只剩一个空字符串
                error="" if accepted else "；".join(dict.fromkeys(errors)) or "平台没有接收",
                segments=len(texts), sent_segments=accepted, partial=0 < accepted < len(texts), segment_receipts=receipts,
                via_temp=via_temp)
        prefix = f"{outcome.decision_id}:route:{hashlib.sha256(target.encode()).hexdigest()[:16]}"
        frozen = await self.prepare_topic_reply(outcome, target, texts, segment_prefix=prefix)
        receipts = []
        errors: list[str] = []
        for index, text in enumerate(frozen):
            status, ids = SEND_FAILED, []
            if await self.prepare_topic_reply(outcome, target, [text], validate_only=True):
                if await self.db.call("begin_segment_send", f"{prefix}:{index}", now=self._now()):
                    try:
                        result = (await self._send_report_text(target, text) if outcome.agent_report_id
                                  else as_receipt(await self.messenger.send_text(target, [text]), target=target))
                        status, ids = result.status, result.platform_message_ids
                        detail = str(getattr(result, 'error', '') or '')
                        if detail:
                            errors.append(detail)
                        via_temp = via_temp or bool(getattr(result, 'via_temp', False))
                    except Exception as exc:
                        status = SEND_UNKNOWN if outcome.agent_report_id or isinstance(exc, (TimeoutError, ConnectionError)) else SEND_FAILED
                        errors.append(f"{type(exc).__name__}: {exc}")
                else:
                    existing = await self._decision_segments(outcome.decision_id)
                    prior = next((row for row in existing if row["segment_id"] == f"{prefix}:{index}"), None)
                    status = str((prior or {}).get("status") or SEND_UNKNOWN)
                    ids = (prior or {}).get("platform_message_ids", [])
            receipts.append({"index": index, "status": status, "platform_message_ids": ids})
        accepted = sum(item['status'] in {SEND_ACCEPTED, SEND_DELIVERED} for item in receipts)
        confirmed = [item for item in receipts if item['status'] in {SEND_ACCEPTED, SEND_DELIVERED}]
        receipt = SendReceipt(target=target, status=(SEND_DELIVERED if confirmed and all(item['status'] == SEND_DELIVERED for item in confirmed)
            else SEND_ACCEPTED if confirmed else SEND_UNKNOWN if any(item['status'] == SEND_UNKNOWN for item in receipts) else SEND_FAILED),
            # 同上：把每段真正的原因汇总进聚合回执，日志里才看得到是哪个群/哪一步坏的
            error="" if accepted == len(texts) else "；".join(dict.fromkeys(errors)) or "平台没有接收",
            platform_message_ids=[mid for item in confirmed for mid in item.get('platform_message_ids', [])],
            partial=0 < accepted < len(texts), segments=len(texts), sent_segments=accepted, segment_receipts=receipts,
            via_temp=via_temp)
        await self.record_topic_reply_receipt(outcome, target, frozen, receipt, segment_prefix=prefix, finish=False)
        return receipt

    async def send_topic_images(self, outcome: ReplyOutcome, target: str, refs: list[str], *, sender=None, prepare_only: bool = False) -> SendReceipt:
        """Freeze media identity separately; image refs alone never prove topic use."""
        if not refs:
            return SendReceipt(target=target, status=SEND_FAILED, segments=0)
        prefix = f"{outcome.decision_id}:image:{hashlib.sha256(target.encode()).hexdigest()[:16]}"
        if not await self.prepare_topic_reply(outcome, target, ["media"], validate_only=True):
            return SendReceipt(target=target, status=SEND_FAILED)
        text = json.dumps(list(refs), ensure_ascii=False)
        await self.db.call("prepare_outbox_segment", f"{prefix}:0", decision_id=outcome.decision_id,
            target_session_id=target, text=text, topic_mappings=[], now=self._now())
        if prepare_only:
            return SendReceipt(target=target, status=SEND_FAILED, segments=1)
        status, ids = SEND_UNKNOWN, []
        if await self.db.call("begin_segment_send", f"{prefix}:0", now=self._now()):
            try:
                result = await sender() if sender is not None else await self.messenger.send_images(target, list(refs))
                receipt = as_receipt(result, target=target)
                status, ids = receipt.status, receipt.platform_message_ids
            except Exception as exc:
                status = SEND_UNKNOWN if isinstance(exc, (TimeoutError, ConnectionError)) else SEND_FAILED
        else:
            existing = await self._decision_segments(outcome.decision_id)
            prior = next((row for row in existing if row["segment_id"] == f"{prefix}:0"), None)
            status = str((prior or {}).get("status") or SEND_UNKNOWN)
            ids = (prior or {}).get("platform_message_ids", [])
        receipt = SendReceipt(target=target, status=status, segments=1,
            sent_segments=int(status in {SEND_ACCEPTED, SEND_DELIVERED}),
            segment_receipts=[{"index": 0, "status": status, "platform_message_ids": ids}])
        await self.record_topic_reply_receipt(outcome, target, [text], receipt, segment_prefix=prefix, finish=False)
        return receipt

    async def mark_reply_batch_processed(self, session_id: str, event_ids: Iterable[str] = ()) -> None:
        """Silent decisions consume exact inputs without claiming a reply occurred."""
        if not self.is_enabled(session_id):
            return
        keys = set(str(key) for key in event_ids if key)
        remembered_keys = self._replied_batch_keys.pop(str(session_id), set())
        # 沉默终态：一条都没发出去过，正文指纹不能算"已答复"
        self._drop_replied_batch_texts(session_id)
        if not keys:
            keys = remembered_keys
        async with self.session_state(session_id) as state:
            prior = list(state.processed_event_ids.get(session_id, []))
            state.processed_event_ids[session_id] = list(dict.fromkeys([*prior, *sorted(keys)]))[-2000:]

    async def _decision_segments(self, decision_id: str) -> list[dict[str, Any]]:
        result = []
        cursor = ""
        while True:
            rows = await self.db.call("list_outbox_segments", decision_id=decision_id, limit=1000, cursor=cursor)
            if not rows:
                return result
            result.extend(rows)
            cursor = rows[-1]["next_cursor"]

    async def mark_decision_replied(self, outcome: ReplyOutcome, session_id: str) -> None:
        """Commit only immutable inputs belonging to this confirmed decision target."""
        if not outcome.decision_id or not self.is_enabled(session_id):
            return
        decision = await self.db.call("get_decision", outcome.decision_id)
        if not decision or decision.get("session_id") != session_id:
            return
        rows = await self._decision_segments(outcome.decision_id)
        if not any(row['target_session_id'] == session_id and row['status'] in {SEND_ACCEPTED, SEND_DELIVERED}
                   and ':image:' not in row['segment_id'] for row in rows):
            return
        keys = {str(item['event_id']) for item in decision.get('inputs', [])}
        if not keys:
            return
        # 快照包含她读过但未触发调度的旁观消息；生成期间新到的消息不在内。
        keys.update(getattr(outcome, 'context_keys', ()))
        # 确认发出去了：这一批的正文记成"已答复"（同一句话再投一遍时靠它兜）
        self._note_replied_batch_texts(session_id)
        async with self.session_state(session_id) as state:
            self.mark_chat_replied(state, session_id, keys=keys)

    async def mark_reply_batch_replied(self, session_id: str) -> None:
        """回复**真的发出去**之后，把水位线推到这一轮的边界（见 `_remember_replied_batch`）。

        没有这一轮的批次记录（例如只是"说给别处"的旁听投递）就**不推进**：
        宁可不标已回应，也不要把没处理过的消息吞掉。
        """

        if not self.is_enabled(session_id):
            return
        keys = self._replied_batch_keys.pop(str(session_id), None)
        if not keys:
            return
        self._note_replied_batch_texts(session_id)
        async with self.session_state(session_id) as state:
            self.mark_chat_replied(state, session_id, keys=keys)

    async def mark_chat_replied_by_session(self, session_id: str) -> None:
        """按会话推进"已回应水位线"（不知道具体批次时用；推到本会话此刻最新那条）。"""

        if not self.is_enabled(session_id):
            return
        # 真正回出去了：连续打断的计数从头算（用户 m09726 要的是"连着打断"才有上限，
        # 不是把一整天打断过的次数累起来）。
        self._interrupt_streak.pop(self.merge_scope(session_id), None)
        async with self.session_state(session_id) as state:
            self.mark_chat_replied(state, session_id)

    def note_chat_note(
        self, state: WorldState, text: str, session_id: str = ""
    ) -> None:
        """记下「刚才在聊什么」（模型顺手写的），下一轮当背景用。

        **按会话存**：一个会话组里群和私聊共用一份状态，写在一起的后果是
        私聊刚聊的背景跑到群里当"这里刚才在聊的事"。
        """

        note = " ".join(str(text or "").split())
        if not note:
            return
        target = str(session_id or state.session_id)
        state.chat_notes = {
            **dict(state.chat_notes or {}),
            target: {"text": _clip_text(note, 80), "at": self._now()},
        }

    def chat_note_for(self, state: WorldState, session_id: str = "") -> str:
        """这个会话「刚才在聊什么」（老存档回落全局那份；过期的不算）。"""

        limit = max(0, int(getattr(self.world.context, "chat_note_max_minutes", 30) or 0))
        return state.chat_note_text(session_id, max_minutes=limit, now=self._now())

    def chat_preview_for(self, state: WorldState, session_id: str = "") -> str:
        """这个会话「她刚回应过的那批」的概览（留档被裁掉时的兜底背景）。"""

        return state.chat_preview_text(session_id)

    def _chat_counts(self, state: WorldState, session_id: str = "") -> dict[str, int]:
        """编辑器「群聊上下文」那几个数：**只算这个会话**，而且按"合并后的行"。

        以前"已回应"是用留档总数减出来的——那个差值里混着别处会话的消息和时间窗之外
        的消息，数字看着大，其实跟她看到的对不上。
        """

        target = str(session_id or state.session_id or "")
        view = self.chat_window(state, target)
        here = [item for item in view if self._chat_origin(item, state) == target]
        until, seq = self._watermark(state, target)
        fresh: list[dict[str, Any]] = []
        answered: list[dict[str, Any]] = []
        for item in here:
            fresh_flag = not item.get('is_self') and not item.get('recalled') and chat_item_is_fresh(
                item, replied_until=until, replied_seq=seq
            )
            (fresh if fresh_flag else answered).append(item)
        return {
            "chat_history_count": sum(
                1 for item in state.recent_chat if self._chat_origin(item, state) == target
            ),
            "chat_unreplied_count": len(group_chat_items(fresh)),
            "chat_replied_count": len(group_chat_items(answered)),
        }

    def group_is_chatting(self, state: WorldState) -> bool:
        """群里最近是否真的有人在聊。

        只数**别人**还没被她回过的消息：她自己刚说的话不是"有人在聊"的证据，
        否则她会把自己的上一句当成没人接的话题，一路追着往下说。
        """

        need = max(1, int(self.world.decider.min_messages_to_interject))
        others = [
            item for item in self.chat_context(state) if not item.get("is_self")
        ]
        return len(others) >= need

    def group_is_alive(self, state: WorldState, *, minutes: int = 0) -> bool:
        """群里最近有没有人在说话（她自己的话不算）。

        和 :meth:`group_is_chatting` 的区别：那个问的是"有没有新消息等着她回"，
        这个问的是"群里现在有人吗"。开口求助看的是后者——群里空着的时候喊一声
        「有人吗」，群友视角就是一句没头没尾的怪话。
        """

        window = max(1, int(minutes or self.world.decider.chat_window_minutes or 20)) * 60
        for item in state.chat_window(now=self._now(), seconds=window):
            if item.get("is_self"):
                continue
            if str(item.get("text") or "").strip():
                return True
        return False

    @staticmethod
    def plan_speaks(plan: dict[str, Any] | None) -> bool:
        """这份计划里有没有"她主动开口"的动作。"""

        for step in (plan or {}).get("steps") or []:
            if not isinstance(step, dict):
                continue
            if step.get("interject"):
                return True
            if str(step.get("action") or "") in ("say", "share"):
                return True
        return False

    def willingness(self, state: WorldState) -> float:
        """她对「现在开口」的整体意愿（0~1）：给决策器与外部联动共用。"""

        return reply_willingness(state)

    def chat_history_limit(self) -> int:
        return max(20, int(self.world.context.chat_history_max))

    def chat_summary_text(self, state: WorldState) -> str:
        """默认取"存档会话"那一份（老存档回落到全局摘要）。"""

        return self.chat_summary_for(state, state.session_id)

    def chat_summary_for(self, state: WorldState, session_id: str) -> str:
        """某个会话"更早聊过的"那一段（分会话存；老存档只有全局那份）。

        老存档那份全局摘要的**主人是 ``state.session_id``**（和
        :meth:`chat_summary_map`、``clear_chat_context`` 的口径一致）：
        只有问的就是它才回落。别的会话没有自己的摘要时返回空串——
        把存档会话的旧摘要当成这里的，她会把在别处说过的事讲成“我们刚才在这儿聊的”。
        """

        key = str(session_id or state.session_id or "")
        entry = dict((state.chat_summaries or {}).get(key) or {})
        text = str(entry.get("text") or "").strip()
        if text:
            return text
        if key != str(state.session_id or ""):
            return ""
        return str(state.chat_summary or "").strip()

    def chat_summary_map(self, state: WorldState) -> dict[str, str]:
        """每个会话一份"更早聊过的"，按"最近更新"排序（提示词按这个顺序渲染）。"""

        rows: list[tuple[float, str, str]] = []
        for key, entry in dict(state.chat_summaries or {}).items():
            info = dict(entry or {}) if isinstance(entry, dict) else {}
            text = str(info.get("text") or "").strip()
            if not text:
                continue
            try:
                at = float(info.get("at") or 0.0)
            except (TypeError, ValueError):
                at = 0.0
            rows.append((at, str(key), text))
        if not rows and str(state.chat_summary or "").strip():
            # 老存档（升级前压过摘要）：归到存档会话名下
            rows.append(
                (
                    float(state.chat_summary_at or 0.0),
                    str(state.session_id),
                    str(state.chat_summary).strip(),
                )
            )
        rows.sort(key=lambda item: item[0])
        return {key: text for _at, key, text in rows}

    async def clear_chat_context(self, session_id: str) -> dict[str, Any]:
        """清空**这个会话**的群聊留档与摘要（调试用：想看她"第一次听到"的反应时很有用）。

        会话组里别的群 / 私聊的留档与摘要不受影响——它们本来就是分开记的。

        清的是**这个会话的上下文**：留档（``recent_chat`` / ``chat_dropped``）、
        「更早聊过的」摘要（``chat_summaries[target]`` 与老字段 ``chat_summary``）、
        「刚才在聊什么」（``chat_notes[target]``）和「她刚回应过的那批」
        （``chat_previews[target]``）。后两个也是**分会话上下文**：留着的话
        下一轮提示词里还会写着"上一轮你们在聊：…"，看起来就像清空没生效。

        ``recent_replies`` **故意不清**：它是"别重复自己的句式"的**风格记忆**，
        不是会话上下文——清掉之后她会把刚说过的口头禅、称呼原样再说一遍。
        """

        async with self.session_state(session_id) as state:
            target = str(session_id or state.session_id)
            def _from_here(item: dict[str, Any]) -> bool:
                return str(item.get("origin") or state.session_id) == target

            kept = [item for item in state.recent_chat if not _from_here(item)]
            removed = len(state.recent_chat) - len(kept)
            had_summary = bool(self.chat_summary_for(state, target))
            state.recent_chat = kept
            state.chat_dropped = [
                item for item in list(getattr(state, "chat_dropped", None) or []) if not _from_here(item)
            ]
            state.chat_summaries = {
                key: value
                for key, value in dict(state.chat_summaries or {}).items()
                if str(key) != target
            }
            # 会话上下文的小尾巴：不留的话"清空上下文"之后她还记得刚才在聊什么
            state.chat_notes = {
                key: value
                for key, value in dict(state.chat_notes or {}).items()
                if str(key) != target
            }
            state.chat_previews = {
                key: value
                for key, value in dict(state.chat_previews or {}).items()
                if str(key) != target
            }
            if target == str(state.session_id):
                # 老字段（全局摘要 / 全局备忘 / 全局预览）就是这个会话的，一起清掉
                state.chat_summary = ""
                state.chat_note = ""
                state.chat_preview = ""
            await self._log_event(
                state,
                "context",
                {
                    "note": "手动清空群聊上下文",
                    "removed": removed,
                    "session": self.session_label(target, state),
                },
            )
        return {"removed": removed, "had_summary": had_summary}

    async def _maybe_compress_chat(
        self, state: WorldState, outcome: TickOutcome
    ) -> None:
        """留档攒到阈值时，把较早的部分交给压缩模型压成一段摘要。

        **按会话分开压**：一个会话组里的群和私聊共用一份留档，一起压的话
        群里聊的和私聊聊的会混进同一段摘要（提示词里她就分不清哪句是哪儿的）。
        """

        config = self.world.context
        if str(config.chat_overflow) != "compress":
            await self._warn_chat_overflow(state)
            return
        threshold = max(10, int(config.chat_compress_threshold))
        refresh = max(60, int(config.summary_refresh_minutes)) * 60
        keep = max(1, int(config.chat_keep_after_compress))
        now = self._now()
        dropped = list(getattr(state, "chat_dropped", None) or [])
        # 按"在哪儿说的"分堆：先放"被上限顶掉、还没进过摘要"的那几条（它们更早），
        # 不带上就等于凭空消失了（聊得快的时候正是这样丢的记忆）。
        buckets: dict[str, list[dict[str, Any]]] = {}
        for item in [*dropped, *state.recent_chat]:
            key = str(item.get("origin") or state.session_id)
            buckets.setdefault(key, []).append(item)
        dropped_ids = {id(item) for item in dropped}
        summaries: dict[str, dict[str, Any]] = {
            str(key): dict(info)
            for key, info in dict(state.chat_summaries or {}).items()
            if isinstance(info, dict)
        }
        keep_ids: set[int] = set()
        compressed = 0
        for key, items in buckets.items():
            # 有"被上限顶掉、还没进过摘要"的那几条时必须压：不压就等于凭空消失
            has_dropped = any(id(item) in dropped_ids for item in items)
            if len(items) < threshold and not has_dropped:
                keep_ids.update(id(item) for item in items)
                continue
            last_at = float((summaries.get(key) or {}).get("at") or 0.0)
            if last_at <= 0.0:
                # 老存档只有一个全局的节流时间：第一次按它算
                last_at = float(state.chat_summary_at or 0.0)
            if now - last_at < refresh:
                keep_ids.update(id(item) for item in items)
                continue
            older = items[: max(0, len(items) - keep)]
            if not older:
                keep_ids.update(id(item) for item in items)
                continue
            summary = await self._summarize_chat(state, older, session_id=key)
            if not summary:
                keep_ids.update(id(item) for item in items)
                continue
            summaries[key] = {"text": summary, "at": now}
            compressed += len(older)
            keep_ids.update(id(item) for item in items[-keep:])
        if compressed <= 0:
            return
        state.chat_summaries = summaries
        state.chat_summary_at = now
        # 已经按会话存了，老字段清掉：留着会在提示词里重复出现一次
        state.chat_summary = ""
        state.recent_chat = [item for item in state.recent_chat if id(item) in keep_ids]
        state.chat_dropped = [item for item in dropped if id(item) in keep_ids]
        outcome.notes.append(f"已把较早的 {compressed} 条群聊压成摘要")
        await self._log_event(
            state,
            "context",
            {
                "note": "压缩较早群聊",
                "compressed": compressed,
                "kept": keep,
                "sessions": len(buckets),
            },
            outcome=outcome,
        )

    async def _warn_chat_overflow(self, state: WorldState) -> None:
        """留档已经顶到上限、而且是"直接丢弃"：提醒一次，免得她"忘事"却查不出原因。

        一小时最多提醒一次。
        """

        limit = self.chat_history_limit()
        # 留档是按会话各自留的：这里要看"最多的那个会话"够没够上限
        buckets: dict[str, int] = {}
        for item in state.recent_chat:
            key = self._chat_origin(item, state)
            buckets[key] = buckets.get(key, 0) + 1
        if max(buckets.values(), default=0) < limit:
            return
        now = self._now()
        if now - float(getattr(state, "chat_overflow_warned_at", 0.0) or 0.0) < 3600:
            return
        state.chat_overflow_warned_at = now
        await self._log_event(
            state,
            "context",
            {
                "note": "群聊留档已满，最早的会被直接丢弃",
                "hint": "想让她记得久一点：全局设置 → 上下文 → 留档超出上限时的处理 → 压成摘要",
                "limit": limit,
            },
        )

    async def _summarize_chat(
        self,
        state: WorldState,
        history: list[dict[str, Any]],
        *,
        session_id: str = "",
    ) -> str:
        if self.context_llm is None or not history:
            return ""
        limit = max(40, int(self.world.context.history_max_chars))
        lines = []
        for item in history:
            who = "她" if item.get("is_self") else (item.get("name") or item.get("user_id") or "")
            text = _clip_text(item.get("text"), limit)
            if text:
                lines.append(f"- {who}: {text}")
        if not lines:
            return ""
        # 只接着"这个会话"的上一份摘要往下写：群里和私聊的脉络本来就不一样
        previous = (
            self.chat_summary_for(state, session_id)
            if str(session_id or "").strip()
            else self.chat_summary_text(state)
        )
        system_prompt = (
            "你负责把群聊记录整理成一段背景摘要，供同一个角色之后回忆这段日子。\n"
            "要写清：参与的人（谁在跟谁说话）、正在聊的话题及其来龙去脉、"
            "已经约定或承诺过的事、还没回应的事，以及**具体细节**"
            "（时间、数字、物品、称呼、喜欢/讨厌的东西）——细节比概括有用得多，"
            "她后面要靠它接话。\n"
            # 这四类是"删了就会当场翻脸"的东西：她答应过的事、退让到哪一步、
            # 两个人互相怎么叫、以及还欠着没回的哪句话。摘要再短也要留住它们，
            # 否则压缩一次她就忘了自己刚松过口，下一轮要么反悔要么接不上。
            "**下面四类任何情况下都不能省**，哪怕别的内容全压缩掉："
            "①她已经答应过、承诺过、约好的事（谁跟谁、约了什么）；"
            "②她明确的让步与底线（让到哪一步、什么绝对不行）；"
            "③双方互相怎么称呼（昵称、爱称、叫法）；"
            "④还没回应、还等着她答的事。\n"
            "已经有更早的摘要时：接着它往下写，把仍然成立的事并进去，过时的不再写。"
            "不要逐条复述、不要评价、不要编造。只输出摘要本身，不超过 600 字。"
        )
        prompt = (
            (f"已有的更早摘要：\n{previous}\n\n" if previous else "")
            + "需要压缩的群聊记录：\n"
            + "\n".join(lines)
            + "\n\n请输出更新后的摘要。"
        )
        try:
            reply = await self.context_llm.generate(
                session_id=state.session_id,
                system_prompt=system_prompt,
                prompt=prompt,
                temperature=0.2,
            )
        except Exception as exc:
            self._log("debug", f"上下文压缩失败：{exc}")
            return ""
        if not getattr(reply, "ok", False):
            return ""
        return str(reply.text or "").strip()[:600]

    def _pace_factor(self, pace: str, *, busy: float, quiet: float) -> float:
        """按节奏给某个时间窗口打折/加时（用户 2026-11-14）。"""

        if pace == "busy":
            return float(busy)
        if pace == "quiet":
            return float(quiet)
        return 1.0

    def chat_pace(self, state: WorldState, session_id: str = "") -> str:
        """这会儿群里是什么节奏：``quiet`` / ``normal`` / ``busy``（用户 2026-11-14）。

        只看**这一处**最近 ``engagement.burst_window_seconds``（默认 180 秒）里
        别人说了多少条：0~1 条算安静，>=12 条算热闹，中间算正常。

        为什么要它：原来插话只有"固定冷却"一道闸，热闹的时候她还在冷却里、
        冷清的时候反倒可能开新话题——闸门跟场合脱钩。只读现成的聊天留档，
        不新增表、不改打断语义；阈值都在配置里，想关就把 `burst_busy_messages`
        调大到用不上。
        """

        config = self.world.engagement
        try:
            window = float(getattr(config, "burst_window_seconds", 180) or 180.0)
            busy = int(getattr(config, "burst_busy_messages", 12) or 12)
            quiet = int(getattr(config, "burst_quiet_messages", 1) or 0)
        except (TypeError, ValueError):
            window, busy, quiet = 180.0, 12, 1
        target = str(session_id or state.session_id or "")
        try:
            rows = state.chat_window(now=self._now(), seconds=max(30.0, window))
        except Exception:  # noqa: BLE001 - 读不出来就按正常节奏
            return "normal"
        count = 0
        for item in rows:
            if item.get("is_self") or item.get("internal"):
                continue
            if self._chat_origin(item, state) != target:
                continue
            count += 1
        if count <= quiet:
            return "quiet"
        if count >= busy:
            return "busy"
        return "normal"

    def conversation_active(self, state: WorldState, session_id: str = "") -> bool:
        """这会儿是不是还在一来一回地聊着（用户 2026-11-02）。

        为什么要这一条：事件、谈资这类"她想说点什么"的出口以前只看"没在睡觉"，
        于是聊天聊到一半、事件正好推进到第一幕或收尾幕，她会突然插一句"我这边
        刚发生了一件事"——听众还在上个话题里，这就是插播。她自己看不见时机，
        时机得由代码判断。

        判据两条，任一成立就算"还在聊"：

        - 刚有人跟她说话：``proactive_block_until`` 还没过（收到消息时由
          :meth:`EngagementTracker.note_passive_reply` 推进，窗口就是
          ``engagement.after_reply_cooldown_minutes``，默认 10 分钟）；
        - 她刚回过话：已回应水位线（``chat_replied_until`` / 别处的
          ``chat_watermarks``）离现在不超过同一个窗口——有人隔了很久才等到一句
          回答、她刚答完，这同样算"在聊"。

        窗口配成 0 等于关掉这条判据（回到旧行为）。
        """

        try:
            minutes = int(
                getattr(self.world.engagement, "after_reply_cooldown_minutes", 10) or 0
            )
        except (TypeError, ValueError):
            minutes = 10
        window = max(0.0, float(minutes) * 60.0)
        if window <= 0:
            return False
        # 用户 2026-11-14（峰谷判断）：热闹的时候"还在聊"的窗口放宽——正聊得凶，
        # 她插一句事件才是打断；安静下来反而要早一点放开，别一直当"在聊"压着。
        window *= self._pace_factor(
            self.chat_pace(state, session_id), busy=1.5, quiet=0.6
        )
        if self.engagement.proactive_blocked(state):
            return True
        until, _seq = self._watermark(state, session_id)
        replied_at = float(until or 0.0)
        return bool(replied_at) and self._now() - replied_at <= window

    def interject_allowed(self, state: WorldState) -> bool:
        """是否允许主动插话：插话冷却 + 无人回应冷却 + 每小时上限。"""

        return self.interject_gate(state) == ""

    def interject_gate(self, state: WorldState) -> str:
        """插话被哪道闸拦住（空字符串 = 放行）。

        分工：`cooldown` 是两次插话的间隔，`engage` 是无人回应保护，
        `hourly` 是每小时自主额度，`reply_cd` 是"刚回过话就别主动开口"。
        把它们分开报出来，才能知道到底是谁在限流。
        """

        if not self.world.decider.enabled:
            return "disabled"
        cooldown = float(max(0, int(self.world.decider.interject_cooldown_minutes)) * 60)
        # 用户 2026-11-14（峰谷判断）：热闹时冷却缩短，让她跟得上话题；
        # 安静时拉长，免得没人说话时她自己在那儿连着开口。连打上限不受影响。
        cooldown *= self._pace_factor(
            self.chat_pace(state), busy=0.5, quiet=1.5
        )
        if self._now() - float(state.last_interject_at or 0.0) < cooldown:
            return "cooldown"
        if not self.engagement.can_speak(state):
            return "engage"
        if not self._within_hourly_limit(state):
            return "hourly"
        if self.engagement.proactive_blocked(state):
            return "reply_cd"
        return ""

    def _count_interject_gate(self, state: WorldState, gate: str) -> None:
        """记一笔「她这轮想插话，结果如何」——按小时归零。"""

        hour = int(self._now() // 3600)
        if state.interject_hour_marker != hour:
            state.interject_hour_marker = hour
            state.interject_stats = {}
        key = gate or "allowed"
        stats = dict(state.interject_stats or {})
        stats[key] = int(stats.get(key, 0)) + 1
        state.interject_stats = stats

    def _refresh_interject_closed(self, state: WorldState) -> None:
        """长期低落时关掉「想被注意到」这条插话动机，并且至少关 15 分钟。

        动机 B（想发作）不受影响：被惹毛的人反而是想开口的。
        """

        now = self._now()
        if float(state.valence) >= 0.2:
            return
        started = float(state.low_valence_since or 0.0)
        if not started or now - started < 30 * 60:
            return
        state.interject_closed_until = max(
            float(state.interject_closed_until or 0.0), now + 15 * 60
        )

    def _forced_plan_allowed(self, state: WorldState) -> bool:
        """极端保护也要守规矩：间隔、每小时上限、无人回应冷却一个都不能少。"""

        limits = self.world.limits
        if self._now() - float(state.last_forced_plan_at or 0.0) < max(
            0, int(limits.forced_plan_min_interval_seconds)
        ):
            return False
        if not self._within_hourly_limit(state):
            return False
        if not self.engagement.can_speak(state):
            return False
        return True

    async def _sync_nickname(self, state: WorldState, node: NodeDef | None) -> None:
        config = self.world.nickname_sync
        if not config.enabled or self.messenger is None:
            return
        if state.bot_nickname_locked:
            return
        # 一个人的名片要跟着她走：组里的每个群都改一遍（私聊没有群名片，跳过）
        targets = [
            str(item)
            for item in self.group_sessions(state.session_id)
            if ":GroupMessage:" in str(item) and self.is_enabled(str(item))
        ]
        if not targets:
            return
        primary = targets[0]
        # 第一次遇到这个会话时，先把她当前的名片读回来当"原名"
        if not state.bot_base_nickname:
            try:
                fetched = await self.messenger.fetch_group_card(primary)
            except Exception as exc:
                self._log("debug", f"读取群名片失败: {exc}")
                fetched = ""
            if fetched:
                state.bot_base_nickname = fetched
                state.bot_current_nickname = state.bot_current_nickname or fetched
                await self._log_event(
                    state, "nickname", {"base": fetched, "note": "记下了她原来的群名片"}
                )
        desired = compute_nickname(self.world, state, node, base=state.bot_base_nickname)
        now = self._now()
        # 连续失败时按倍数退避（1× → 2× → 4× …，最多 1 小时一次），
        # 否则协议端一挂，这里会每隔一个冷却就重试并打一条错误日志。
        cooldown = max(10, int(config.cooldown_seconds))
        backoff = cooldown * (2 ** min(int(state.nickname_fail_count or 0), 6))
        if self._messenger_blocked(state.session_id) or state.nickname_fail_count:
            backoff = max(backoff, 300)
        if not should_update(
            state,
            desired,
            now=now,
            cooldown_seconds=min(backoff, 3600),
        ):
            return
        try:
            result = await self.messenger.set_group_card(primary, desired)
        except Exception as exc:
            result = CardResult(ok=False, reason=str(exc), card=desired)
        if result.ok:
            state.bot_current_nickname = desired
            state.last_nickname_update_at = now
            state.nickname_fail_count = 0
            await self._log_event(state, "nickname", {"to": desired, "ok": True})
            # 同一个她在别的群里的名片跟着一起改：不再各算一次冷却
            for session_id in targets[1:]:
                try:
                    await self.messenger.set_group_card(session_id, desired)
                except Exception as exc:
                    self._log("debug", f"同步群名片到 {session_id} 失败：{exc}")
            return
        outcome_reason = result.reason or "没有说明原因"
        state.last_nickname_update_at = now  # 失败也占一次冷却，避免每 tick 重试
        state.nickname_fail_count = min(int(state.nickname_fail_count or 0) + 1, 8)
        await self._log_event(
            state, "nickname", {"to": desired, "ok": False, "note": outcome_reason}
        )
        # 只在第一次失败时打日志，后面交给退避；（事件日志里每一条都还在，方便排查）
        if state.nickname_fail_count == 1:
            self._log(
                "debug",
                f"群名片没改成：{outcome_reason}（接下来会按 5 分钟起退避重试）",
            )

    def _messenger_blocked(self, session_id: str) -> bool:
        """发送方是否正处在"刚失败"的冷却里（宿主适配器不一定实现这个方法）。"""

        if self.messenger is None:
            return False
        checker = getattr(self.messenger, "blocked", None)
        if not callable(checker):
            return False
        try:
            return bool(checker(session_id))
        except Exception:
            return False

    def _image_home(self, outcome: TickOutcome | None, action: Any = None) -> str:
        """这一步生成的图该落在哪个会话。

        和同一步的正文必须是**同一个落点**：正文走 ``add_speech(text, 落点)``，
        图以前一律挂在 ``outcome.session_id`` 上，于是私聊里起的动作会把图
        发到群里（正文私聊、图片群聊）。

        优先级：计划里冻结的落点（``speech_home``）→ 这一步自己带的落点 →
        这一轮的会话（兜底）。兜底意味着"没定下落点"，多会话时很容易发错地方，
        所以补一条警告日志。
        """

        if outcome is None:
            return ""
        frozen = str(getattr(outcome, "speech_home", "") or "").strip()
        if frozen:
            return frozen
        stepped = str(self._act_get(action, "session", "") or "").strip() if action is not None else ""
        if stepped:
            return stepped
        session_id = str(getattr(outcome, "session_id", "") or "").strip()
        place = str(getattr(outcome, "place", "") or "").strip()
        if place:
            # 有人跟她说话、或者规则决策刚敲定：这一轮发生在哪儿是确定的，
            # 图落在那儿本来就对，没什么可警告的
            return session_id
        if len(self.group_sessions(session_id)) > 1:
            # 单会话时"没定落点"是正常事，不用吵；多会话才是真隐患
            # （老计划里的步骤没写 session 就会走到这儿）
            self._log(
                "warning",
                f"这一轮没定下落点，图片按当前会话发：{session_id}",
            )
            outcome.notes.append("这一轮没定下落点，图片按当前会话发")
        return session_id

    async def _send_tool_audio(
        self,
        state: WorldState,
        audios: list[Any] | None,
        *,
        session_id: str,
        what: str = "",
        outcome: TickOutcome | None = None,
    ) -> str:
        """把工具 / 指令生成的语音发出去，返回一句能进提示词的回执。

        用户 m20677：他想接生成语音的插件当动作——那种工具的产物是「一条语音」，
        不能只以 ［Record］ 这种占位文字出现在结果里，也不能悄悄丢掉。
        """

        refs = [str(item or "").strip() for item in (audios or [])]
        refs = [item for item in refs if item]
        if not refs:
            return ""
        sender = getattr(self.messenger, "send_record", None)
        if sender is None:
            await self._log_event(
                state,
                "tool_audio",
                {"action": what, "count": len(refs), "note": "这个宿主没实现发语音"},
                outcome=outcome,
            )
            return "（想用语音说，但这个环境发不了语音）"
        receipt: Any = None
        try:
            receipt = await asyncio.wait_for(sender(session_id, list(refs)), timeout=60.0)
        except Exception as exc:
            self._log("debug", f"发送语音失败：{exc}")
        status = str(getattr(receipt, "status", "") or "")
        ok = bool(getattr(receipt, "sent_segments", 0)) or status in ("accepted", "delivered")
        await self._log_event(
            state,
            "tool_audio",
            {
                "action": what,
                "count": len(refs),
                "ok": ok,
                "error": str(getattr(receipt, "error", "") or ""),
            },
            outcome=outcome,
        )
        if not ok:
            return "（语音没发出去）"
        return "（已经用语音说出来了，别再用文字重复这句）"

    def _attach_images(
        self,
        outcome: TickOutcome | None,
        images: list[Any] | None,
        *,
        session_id: str = "",
        media_ids: Any = None,
    ) -> None:
        """把工具 / 指令返回的图片挂到这一轮的结果上（去重、限量）。

        只挂在"这一轮的结果"上，不写进动作状态——生图工具给的常常是 base64，
        落进 state 里会把存档撑得很丑。

        ``session_id`` 是这些图要落在哪个会话：留空 = 这一轮的会话；
        给了别的会话（私聊里起的动作，而这一拍推的是群里）就投到那个会话去，
        ``_deliver`` 会照着分开发。图和正文分家就是这么来的，所以这里必须收落点。

        ``media_ids`` 与 ``images`` 按位置对齐（阶段 B3）：投递登记 share 时要写
        "发出去的是哪几张本机资产"，只靠会过期的地址认不出来。
        """

        if outcome is None or not images:
            return
        target = str(session_id or "").strip() or str(outcome.session_id or "")
        refs = [str(item or "").strip() for item in images]
        refs = [item for item in refs if item]
        if not refs:
            return
        ids = [str(item or "").strip() for item in (media_ids or [])]
        for index, ref in enumerate(refs):
            if index < len(ids) and ids[index]:
                outcome.image_media.setdefault(ref, ids[index])
        if target and target != str(outcome.session_id or ""):
            outcome.add_images(refs, target)
            return
        for ref in refs:
            if ref not in outcome.images:
                outcome.images.append(ref)
        if len(outcome.images) > MAX_GROUP_IMAGES:
            outcome.notes.append(
                f"这一轮生成的图片太多（{len(outcome.images)} 张），只贴前 {MAX_GROUP_IMAGES} 张"
            )
            del outcome.images[MAX_GROUP_IMAGES:]

    def _note_own_image(
        self,
        state: WorldState,
        label: str,
        session_id: str = "",
        *,
        media_ids: Any = None,
        kind: str = "",
    ) -> None:
        """她发出去的图片也要进"她自己的聊天记录"。

        不然下一轮有人引用那张图，她只会看到"对方引用了某某发的［图片］"，
        既不知道那图是自己发的、也想不起来自己刚发过照片。

        ``media_ids``：发出去那几张在本机资产库里的 id（阶段 B3）。有了它，
        过几天平台地址失效了她还翻得出来；只靠 40 字的 label 认不出画面。
        """

        note = " ".join(str(label or "").split())[:40]
        text = f"［我发了一张图片：{note}］" if note else "［我发了一张图片］"
        recorded = state.note_chat(
            user_id="__self__",
            name=state.bot_current_nickname or state.bot_base_nickname or "你",
            text=text,
            now=self._now(),
            keep=self.chat_history_limit(),
            is_self=True,
            origin=session_id or state.session_id,
            media_ids=media_ids,
        )
        if kind and recorded is not None:
            # 表情包这类"收藏里的图"下一轮不该再当多模态输入（用户 m11093：
            # 备选/发出去的表情包原图污染上下文）；留档里仍然认得出来。
            recorded["image_kind"] = str(kind)
        self._tag_chat_origin(state, session_id or state.session_id, recorded)

    def _tag_chat_origin(
        self,
        state: WorldState,
        session_id: str,
        item: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """给刚记下的那条留档标上"在哪儿说的"。

        分过组的会话共用同一份留档，别的地方说的话要标出来源——
        提示词里她才知道那句不是当前这个群里说的。

        ``item``：``state.note_chat(...)`` 的返回值（**刚记下的那一条**）。
        判定为重复而没记时它返回 ``None``，这时**一个字都不能改**——
        以前无条件改 ``recent_chat[-1]``，去重命中时被改的是上一条（很可能是
        别的会话的记录），于是当前会话凭空多出一条"在这儿说过的话"。
        没传 ``item`` 时退回"最后一条"，但会先确认它**真的就是刚记下的那条**：
        序号等于当前的 ``chat_seq``，而且**还没有来源**（已经标过的说明它早就
        记下过了，这次调用很可能只是去重命中）。对不上就不动，
        免得又回到"改错人"的老毛病上。
        """

        origin = str(session_id or state.session_id)
        target = item
        if target is not None:
            if not any(entry is target for entry in state.recent_chat):
                return None
        else:
            if not state.recent_chat:
                return None
            last = state.recent_chat[-1]
            if int(last.get("seq") or -1) != int(state.chat_seq or 0):
                return None
            if str(last.get("origin") or ""):
                # 已经有来源：不是"这次刚记下、还没标"的那条（去重命中时就是这个样子）
                return None
            target = last
        target["origin"] = origin
        target.pop("via", None)
        return target

    def session_labels(self, state: WorldState) -> dict[str, str]:
        """通讯录里每个会话怎么称呼：渲染"你在别处听到的"时用。"""

        labels: dict[str, str] = {}
        for session_id in self.group_sessions(state.session_id):
            labels[str(session_id)] = self.session_label(session_id, state)
        return labels

    def reply_place(self, state: WorldState, session_id: str) -> str:
        """这条消息来自哪个会话：多会话（同一个她有好几个地方）时才写。"""

        if len(self.group_sessions(state.session_id)) <= 1:
            return ""
        return self.session_label(session_id, state)

    def _note_session_activity(self, state: WorldState, ctx: MessageContext) -> None:
        """记下"他在哪个会话里跟她说话"。

        她挑落点、提示词标来源、通讯录里的"最近有人跟你说话是……"都读这一份。
        """

        now = self._now()
        record = dict(state.user_presence.get(ctx.user_id) or {})
        record["session"] = ctx.session_id
        state.user_presence[ctx.user_id] = record
        state.session_activity[ctx.session_id] = {
            "at": now,
            "user_id": ctx.user_id,
            "user_name": ctx.user_name or ctx.user_id,
        }
        if ctx.group_name:
            self.note_session_name(ctx.session_id, ctx.group_name)

    def _group_images(self, outcome: TickOutcome) -> list[str]:
        """这一轮真要发出去的图片（去重、限量，顺序保持生成顺序）。"""

        picked: list[str] = []
        for item in list(outcome.images or []):
            ref = str(item or "").strip()
            if ref and ref not in picked:
                picked.append(ref)
        return picked[:MAX_GROUP_IMAGES]

    async def _send_group_images(self, session_id: str, images: list[str]) -> SendReceipt:
        """把结果图发到某个会话，返回发送回执。通道没实现这个方法时安静跳过。"""

        refs = list(images or [])
        sender = getattr(self.messenger, "send_images", None)
        if not callable(sender):
            return SendReceipt(
                target=session_id,
                status=SEND_FAILED,
                attachments=len(refs),
                error="这个发送通道不支持发图片",
            )
        try:
            return as_receipt(
                await sender(session_id, refs), target=session_id, attachments=len(refs)
            )
        except Exception as exc:
            # 图片发送失败不算"她没说话"：只留一条日志，别把这一轮的其他内容也搅黄
            self._log("warning", f"发送结果图片失败：{exc}")
            return SendReceipt(
                target=session_id,
                status=SEND_FAILED,
                attachments=len(refs),
                error=f"{type(exc).__name__}: {exc}",
            )

    async def _send_with_receipt(self, target: str, messages: list[str]) -> SendReceipt:
        """发一批文本并归一化成发送回执（异常也变成 failed 回执，不往上冒）。"""

        try:
            return as_receipt(
                await self.messenger.send_text(target, messages),
                target=target,
                segments=len(messages),
            )
        except Exception as exc:
            return SendReceipt(
                target=target,
                status=SEND_FAILED,
                segments=len(messages),
                error=f"{type(exc).__name__}: {exc}",
            )

    def _log_reasoning_skips(self, reasoning: Any, actions: list[Any]) -> None:
        """她"想过但没做"的事记进日志（``meme`` / ``hands``，用户 m01035 决定 D3）。

        字段只负责让她**表态**，做不做仍由动作决定。没做也不拦——但要在日志里留一行，
        调试页才看得出"她这轮其实想配图、最后没发"，不然只会看到"这轮没发图"。
        """

        data = reasoning if isinstance(reasoning, Mapping) else {}
        kinds = {str(getattr(item, "type", "") or "") for item in list(actions or [])}
        wanted_meme = str(data.get("meme") or "").strip()
        if wanted_meme and wanted_meme.lower() not in {"false", "0", "no", "不"}:
            if not kinds & set(MEME_ACTION_IDS):
                self._log("debug", f"想过配图（{wanted_meme[:30]}），这轮没发。")
        wanted_hands = str(data.get("hands") or "").strip()
        if wanted_hands and wanted_hands.lower() not in {"false", "0", "no", "不"}:
            if agent_ledger.AGENT_TASK_ACTION_ID not in kinds:
                self._log("debug", f"想过自己动手（{wanted_hands[:30]}），这轮没用。")

    def _current_thought(self, state: WorldState) -> str:
        """这一 tick 刚记下的草稿，供自主轮补"她当时在想什么"。

        ``TickOutcome`` 不带 reasoning（见 core/events.py），但自主轮决策时
        :meth:`WorldState.note_reasoning` 已经把草稿盖在当前状态上了。
        **只认这一 tick 写下的**（``note_reasoning`` 会盖 ``_at``）：隔了一 tick
        的旧草稿挂到新说出口的话上，等于给那句话安了一个它当时并没有的念头。
        """

        data = dict(state.last_reasoning or {})
        if not data:
            return ""
        try:
            stamped = int(data.get("_at", -1))
        except (TypeError, ValueError):
            return ""
        if stamped != int(state.world_time):
            return ""
        return _thought_text(data)

    def _record_spoken(
        self, state: WorldState, messages: list[str], *, origin: str
    ) -> None:
        """把她**确认发出去**的话记进聊天上下文（``origin`` = 那句在哪个会话说的）。

        只在拿到成功回执之后调用：平台没收下的话不进她的记忆，否则她会以为
        "我已经说过了"，下一轮就不再回应（计划 §2.3 / §5 A2）。
        """

        thought = self._current_thought(state)
        for message in messages:
            recorded = state.note_chat(
                user_id="__self__",
                name=state.bot_current_nickname or state.bot_base_nickname or "你",
                text=message,
                now=self._now(),
                keep=self.chat_history_limit(),
                is_self=True,
                thought=thought,
                origin=origin,
            )
            state.note_reply(message, session_id=origin, now=self._now())
            self.note_dialogue(state, text=message, is_self=True)
            # 这句是在哪个会话里说的（留档只有一份，来源要标出来）
            self._tag_chat_origin(state, origin, recorded)

    async def _record_delivery_segments(self, decision_id: str, *, home: str, media_ids: dict[str, str] | None = None) -> None:
        for row in await self._decision_segments(decision_id):
            if row['status'] not in {SEND_ACCEPTED, SEND_DELIVERED}:
                continue
            target, segment_id = row['target_session_id'], row['segment_id']
            is_image = ':image:' in segment_id
            refs = json.loads(row['text']) if is_image else []
            refs = [str((media_ids or {}).get(ref) or ref) for ref in refs]
            text = '' if is_image else row['text']
            act = 'media' if is_image else 'reply' if target == home else 'routed'
            share = Share(share_id='delivery:' + hashlib.sha256(segment_id.encode()).hexdigest(),
                scope_id=self.scope_id(target), source_id='', information_revision=0,
                session_id=target, communicative_act=act, operation_id=segment_id,
                content_hash=_share_content_hash([text]), text=text, media_ids=tuple(refs),
                status=row['status'], platform_message_ids=tuple(row['platform_message_ids']),
                created_at=row['created_at'], sent_at=row['updated_at'])
            await self.db.call('record_share', share)
            self.captures.note(CAPTURE_REPLY, session_id=target,
                message_ids=row['platform_message_ids'], operation_id=segment_id,
                text=text, origin='engine', detail={'act': act, 'share_id': share.share_id}, aliases=())

    def _delivery_topic_source(self, outcome: TickOutcome, text: str) -> tuple[str, int]:
        """这条投递真讲的是哪一条谈资：``(source_id, information_revision)``。

        T8-3 的"真写 ``source_id``"：以前这里恒为 ``""``，于是"同一 source 只说一次"
        永远没有账可对——她可以今天在这个群、明天在那个群，把同一件事反复当新鲜事说。
        现在只在**能确定**的时候认账：这一轮只挂了一条谈资、用途是谈资用途、
        并且发出去的话里真的出现了它的摘要或事实。说不准就返回空（不猜）。
        """

        from ..experience import PROACTIVE_ACTS

        delivery = getattr(outcome, "topic_delivery", None)
        if delivery is None:
            return "", 0
        act = str(getattr(delivery, "topic_communicative_act", "") or "")
        if act not in PROACTIVE_ACTS and act not in {"answer", "reference"}:
            return "", 0
        rows = [
            row for row in (getattr(delivery, "topic_snapshot", ()) or ())
            if isinstance(row, Mapping)
        ]
        if len(rows) != 1:
            return "", 0
        row = rows[0]
        summary = " ".join(str(row.get("summary") or "").split())
        body = " ".join(str(text or "").split())
        if not summary or not body:
            return "", 0
        try:
            raw_ids = json.loads(str(row.get("source_event_ids_json") or "[]"))
        except (TypeError, ValueError):
            raw_ids = []
        ids = [str(one) for one in (raw_ids or ()) if str(one or "").strip()]
        # 一句话里没出现这条谈资的任何字样 → 这一轮说的不是它，不认账
        details = row.get("details_json")
        facts: list[str] = []
        if isinstance(details, str):
            try:
                payload = json.loads(details)
            except (TypeError, ValueError):
                payload = {}
            if isinstance(payload, Mapping):
                facts = [str(one) for one in (payload.get("details") or {}).get("facts") or ()]
        grounded = summary in body or any(fact and fact in body for fact in facts)
        if not grounded or len(ids) != 1:
            return "", 0
        try:
            revision = int(row.get("information_revision") or 0)
        except (TypeError, ValueError):
            revision = 0
        return ids[0], revision

    async def _record_shares(
        self,
        outcome: TickOutcome,
        *,
        sent_text: dict[str, list[str]],
        sent_images: dict[str, list[str]],
        sent_media: dict[str, list[str]] | None = None,
        text_receipts: dict[str, SendReceipt],
        image_receipts: dict[str, SendReceipt],
    ) -> int:
        """把**平台真收下**的落点登记成 share（计划 §4.4 / §5 A2）。

        只有 ``accepted`` / ``delivered`` 的落点才算"她把这件事说出去了"：拒收、
        异常、以及部分成功里没送出去的段落都不登记。``source_id`` /
        ``information_revision`` 用这一轮挂上的来源（阶段 C 填；缺了就是空——
        这里不猜事实，只把已知的写下去）。登记失败只是 warning，绝不影响回话。
        """

        # 一般投递不认领谈资来源；只有真讲到了那一条（见 _delivery_topic_source）
        # 才把 source/revision 写下去——"同一 source 只说一次"才有账可对。
        operation = str(getattr(outcome, "operation_id", "") or "")
        speech_kind = str(outcome.speech_kind or "")
        now = self._now()
        recorded = 0
        for target in sorted(set(sent_text) | set(sent_images)):
            receipt = text_receipts.get(target) or image_receipts.get(target)
            if receipt is None or not receipt:
                continue
            lines = [
                str(line)
                for line in (sent_text.get(target) or [])
                if str(line).strip()
            ]
            refs = [
                str(ref)
                for ref in (sent_images.get(target) or [])
                if str(ref).strip()
            ]
            # 能对上本机资产的，share 里记 media id（阶段 B3：地址会过期，id 不会）；
            # 对不上的（网络图、别处递来的地址）照旧只留地址
            media_ids = [
                str(item)
                for item in ((sent_media or {}).get(target) or [])
                if str(item).strip()
            ] or refs
            if speech_kind:
                act = speech_kind
            elif lines and target == outcome.home():
                act = "reply"
            elif lines:
                act = "routed"
            else:
                act = "media"
            content_hash = _share_content_hash(lines)
            source_id, revision = self._delivery_topic_source(outcome, "\n".join(lines))
            # 一次投递 = 一条记录。阶段 C 的"这一版介绍过没有"由调用方先查
            # shares_for_source(source_id, revision=...) 再决定说不说，不靠这里去重；
            # 所以没有 operation_id 时给一个投递期唯一的兜底 key，绝不静默丢记录。
            if not operation:
                operation = self.capture_code(f"send:{target}")
            share = Share(
                share_id=share_id_for(
                    scope_id=self.scope_id(target),
                    session_id=target,
                    source_id=source_id,
                    information_revision=revision,
                    communicative_act=act,
                    operation_id=operation,
                    content_hash=content_hash,
                ),
                scope_id=self.scope_id(target),
                source_id=source_id,
                information_revision=revision,
                session_id=target,
                communicative_act=act,
                operation_id=operation,
                content_hash=content_hash,
                text="\n".join(lines),
                media_ids=tuple(media_ids),
                status=str(receipt.status or ""),
                platform_message_ids=tuple(receipt.platform_message_ids or ()),
                created_at=now,
                sent_at=now,
            )
            if not share.share_id:  # pragma: no cover - 兜底：拿不出身份就不写
                continue
            try:
                if await self.db.call("record_share", share):
                    recorded += 1
                    # 阶段A3：她自己的这条也是"标准回复"这一类入口。别名登记正文指纹，
                    # 这样别处看见同一句话时能认出"这是我们自己发的"，不会记成未知直发。
                    self.captures.note(
                        CAPTURE_REPLY,
                        session_id=target,
                        message_ids=receipt.platform_message_ids or (),
                        operation_id=operation,
                        text="\n".join(lines),
                        origin="engine",
                        detail={"act": act, "share_id": share.share_id},
                        aliases=(),
                    )
            except Exception as error:  # pragma: no cover - 登记失败不影响回话
                self._log("warning", f"分享登记失败：{type(error).__name__}: {error}")
        return recorded

    async def record_outbound(
        self,
        session_id: str,
        texts: Iterable[str],
        *,
        kind: str = CAPTURE_EXTENSION,
        message_ids: Iterable[str] = (),
        operation_id: str = "",
        origin: str = "",
        media_ids: Iterable[str] = (),
        status: str = SEND_ACCEPTED,
        share: bool = True,
        detail: Mapping[str, Any] | None = None,
    ) -> int:
        """合作插件显式报告「我刚在这个会话里发了一条」；返回新记下的条数。

        这是阶段A3给合作插件准备的**受支持**入口（计划 §5 A3 第 3 条）：
        自己发消息的插件调它一次，我们就能把这条话算进她的世界，
        不必去 monkey-patch 平台的 send（那条路计划明令不许走）。

        - 只登记、不改状态、不再发一遍；
        - 平台消息 id 优先做身份，没有就用 ``operation_id``；
        - ``share=True`` 时顺带写一条 ``shares`` 记录：这句确实发出去了。
        """

        sid = str(session_id or "").strip()
        lines = [str(item).strip() for item in (texts or ()) if str(item or "").strip()]
        ids = [str(item).strip() for item in (message_ids or ()) if str(item or "").strip()]
        refs = [str(item).strip() for item in (media_ids or ()) if str(item or "").strip()]
        if not sid or (not lines and not refs and not ids):
            return 0
        code = str(operation_id or "").strip() or self.capture_code(f"outbound:{sid}")
        body = "\n".join(lines)
        noted = 0
        if self.captures.note(
            kind,
            session_id=sid,
            message_ids=ids,
            operation_id=code,
            text=body,
            origin=str(origin or "plugin"),
            detail=dict(detail or {}),
            aliases=(),
        ):
            noted += 1
        if share and (lines or refs):
            act = "extension" if str(kind) == CAPTURE_EXTENSION else "reply"
            content_hash = _share_content_hash(lines)
            payload = Share(
                share_id=share_id_for(
                    scope_id=self.scope_id(sid),
                    session_id=sid,
                    communicative_act=act,
                    operation_id=code,
                    content_hash=content_hash,
                ),
                scope_id=self.scope_id(sid),
                session_id=sid,
                communicative_act=act,
                operation_id=code,
                content_hash=content_hash,
                text=body,
                media_ids=tuple(refs),
                status=str(status or SEND_ACCEPTED),
                platform_message_ids=tuple(ids),
                created_at=self._now(),
                sent_at=self._now(),
            )
            if payload.share_id:
                try:
                    await self.db.call("record_share", payload)
                except Exception as error:  # pragma: no cover - 登记失败不影响回话
                    self._log("warning", f"外来发言登记失败：{type(error).__name__}: {error}")
        return noted

    def capture_code(self, prefix: str) -> str:
        """给一次没有平台 id 的投递起一个**进程内唯一**的身份（阶段A3）。

        不要只用 ``time.monotonic_ns()``：Windows 上这个时钟的分辨率足够粗，
        相邻两次登记可能拿到同一个值，于是两条本来不同的发言会被当成同一句、
        后一条被去重逻辑静默丢掉（X08 的覆盖用例就是在整套回归里这么被逮到的：
        extension 与 command 相邻两次撞了同一个身份，command 一条没记上）。
        """

        self._capture_seq += 1
        return f"{prefix}:{time.monotonic_ns()}:{self._capture_seq}"

    def capture_snapshot(self, *, session_id: str = "", limit: int = 20) -> dict[str, Any]:
        """面板/验收要的捕获覆盖表。"""

        return self.captures.snapshot(session_id=session_id, limit=limit)

    async def _begin_autonomous_producer(self, outcome: TickOutcome, identity: str) -> bool:
        frozen = {'scope_id': self.topic_scope(outcome.session_id), 'session_id': outcome.session_id,
            'config_version': hashlib.sha256(self.world.model_dump_json().encode()).hexdigest(),
            'broadcast_targets': list(outcome.broadcast_targets or []),
            'locked_targets': list(outcome.locked_targets or [])}
        claimed = await self.db.call('kv_put_if_absent', 'producer-generation:' + identity, frozen)
        if claimed['value'] != frozen:
            raise ValueError('producer request snapshot changed')
        if not claimed['created']:
            return False
        decision = await self.db.call("begin_decision", identity,
            scope_id=frozen['scope_id'], session_id=outcome.session_id,
            event_ids=[], config_version=frozen['config_version'], now=self._now())
        if decision.get("side_effects") or decision.get("outbox_sealed"):
            return False
        outcome.operation_id = identity
        outcome.topic_delivery = ReplyOutcome(ok=True, decision_id=identity, topic_communicative_act="introduce")
        outcome.live_segment_counter = 0
        await self.db.call("set_decision_status", identity, decision["status"],
            side_effects={"producer": "attempted"}, now=self._now())
        return True

    async def _send_report_text(self, target: str, text: str) -> SendReceipt:
        """Unlike legacy bool ports, an absent or inconsistent receipt cannot authorize replay."""
        try:
            send_once = getattr(self.messenger, 'send_report_text', None)
            raw = (await send_once(target, text) if callable(send_once)
                   else await self.messenger.send_text(target, [text]))
            receipt = as_receipt(raw, target=target)
            parts = receipt.segment_receipts
            if (raw is None or receipt.partial or receipt.target != target or receipt.segments != 1
                    or (parts and (len(parts) != 1 or parts[0].get('index') != 0
                                   or parts[0].get('status') != receipt.status))
                    or (receipt.status == SEND_FAILED and (receipt.platform_message_ids or receipt.sent_segments
                        or any(p.get('platform_message_ids') or p.get('platform_message_id') for p in parts)
                        or (raw is not False and not isinstance(raw, SendReceipt))))):
                return SendReceipt(target=target, status=SEND_UNKNOWN, error='缺少可靠的逐段回执')
            return receipt
        except Exception as exc:
            return SendReceipt(target=target, status=SEND_UNKNOWN, error=type(exc).__name__)

    def schedule_agent_report_retry(self, now: float) -> None:
        """One bounded background sweep; shutdown cancels it with other reports."""
        if not self.agent_action_enabled() or self.messenger is None:
            return
        active = getattr(self, '_agent_retry_job', None)
        if (active and not active.done()) or now < getattr(self, '_agent_retry_after', 0):
            return
        self._agent_retry_after = now + 30
        jobs = getattr(self, '_background_agent_reports', None)
        if jobs is None:
            jobs = self._background_agent_reports = set()

        async def sweep() -> None:
            try:
                from .. import agent_queue
                await agent_queue.pump(self)
                await self.retry_agent_report(now)
            except Exception as exc:
                self._log('warning', f'Agent 汇报重试巡检失败：{exc}')

        job = self._agent_retry_job = asyncio.create_task(sweep(), name='vw-agent-report-retry')
        jobs.add(job)
        job.add_done_callback(jobs.discard)

    async def _save_report_receipt(self, key: str, record: dict, phase: str, reason: str = '') -> None:
        now = self._now()
        record.update(report_status=phase, updated_at=now, reason=reason)
        record.pop('retry_at', None)
        if phase == 'failed' and record.get('segment_id'):
            retries = record.get('retries', 0)
            if retries < 2:
                record['retry_at'] = now + (60, 300)[retries]
            else:
                self._log('warning', f'{key} 汇报补发已达上限，需人工核对：{reason}')
        await self.db.call('kv_set', key, record)

    async def retry_agent_report(self, now: float) -> None:
        """Retry immutable outbox text, never the review, its tools or its attachments."""
        record = await self.db.call('claim_agent_report_retry', now)
        if not record:
            return
        task_id = record.pop('task_id')
        key = f'agent-terminal-report:{task_id}'
        target, decision_id = record.get('session_id'), record.get('decision_id')
        try:
            task = await self.db.call('get_agent_task', task_id)
            if (not target or not decision_id or not record.get('segment_id')
                    or not self.agent_action_enabled() or self.messenger is None
                    or not self.is_enabled(target) or not self.delivery_usable(target)
                    or not agent_ledger.is_terminal(task) or task['session_id'] != target
                    or task['status'] != record['status'] or task['status'] == agent_ledger.TASK_CANCELLED):
                return await self._save_report_receipt(key, record, 'blocked', 'task_or_target_changed')
            decision = await self.db.call('get_decision', decision_id)
            rows = await self.db.call('list_outbox_segments', decision_id=decision_id, limit=2)
            row = rows[0] if len(rows) == 1 else None
            phase_id = record.get('phase_id')
            frozen = await self.db.call('kv_get', f'generation-phase:{phase_id}') if phase_id else None
            if (not row or row['segment_id'] != record['segment_id'] or row['target_session_id'] != target
                    or not row['text'] or (row['topic_mappings'] and not phase_id) or not decision or not decision['outbox_sealed']
                    or decision['session_id'] != target or decision['scope_id'] != self.topic_scope(target)
                    or self._report_binding(task_id, row, frozen) != record.get('binding')):
                return await self._save_report_receipt(key, record, 'blocked', 'outbox_changed')
            if row['status'] in (SEND_ACCEPTED, SEND_DELIVERED):
                return await self._save_report_receipt(key, record, 'accepted', 'outbox_confirmed')
            if (row['status'] != SEND_FAILED or row['attempt_count'] != record['retries']
                    or row['platform_message_ids'] or decision['status'] != 'failed'
                    or row['error'] == 'authorization_rejected_before_send'):
                return await self._save_report_receipt(key, record, 'unknown', 'check_receipt')
            segment_id = row['segment_id']
            if phase_id:
                context = GenerationTopicContext(**frozen)
                segment = GeneratedSpeechSegment(segment_id.removesuffix(':0'), context, target, row['text'],
                    decision_id if context.decision_id != decision_id else '')
                if (context.origin_session_id != target or context.phase_id != phase_id
                        or not await self.prepare_generated_speech(segment)):
                    return await self._save_report_receipt(key, record, 'blocked', 'generation_not_authorized')
                delivery = self._generation_delivery(segment)
            else:
                delivery = ReplyOutcome(ok=True, decision_id=decision_id)
            if not await self.db.call('begin_segment_send', segment_id, now=self._now()):
                return await self._save_report_receipt(key, record, 'unknown', 'outbox_not_claimed')
            try:
                receipt = await asyncio.wait_for(self._send_report_text(target, row['text']), 60)
            except TimeoutError:
                receipt = SendReceipt(target=target, status=SEND_UNKNOWN, error='timeout')
            await self.record_topic_reply_receipt(delivery, target, [row['text']], receipt,
                segment_prefix=segment_id.removesuffix(':0'), finish=False)
            phase = 'accepted' if receipt else receipt.status
            await self._save_report_receipt(key, record, phase, receipt.error[:200] or phase)
            if phase == 'accepted':
                async with self.session_state(target) as state:
                    self._record_spoken(state, [row['text']], origin=target)
                    await self._log_event(state, 'bot_message', {'messages': [row['text']],
                        'send': receipt.to_row(), 'agent_report_retry': task_id}, target=target)
        except (Exception, asyncio.CancelledError) as exc:
            if record.get('report_status') == 'retrying':
                await self._save_report_receipt(key, record, 'unknown', type(exc).__name__)
            raise

    @staticmethod
    def _report_binding(task_id: str, row: Mapping[str, Any], frozen: dict | None) -> str:
        fields = [task_id, row['decision_id'], row['target_session_id'], row['segment_id'], row['text'], frozen]
        return hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _report_phase(expected: dict[str, int], receipts: dict[str, SendReceipt], live: bool) -> str:
        statuses = []
        for target, count in expected.items():
            receipt = receipts.get(target)
            if receipt is None or receipt.segments == 0:
                statuses.append('blocked')
                continue
            parts = {part.get('index'): part.get('status') for part in receipt.segment_receipts}
            statuses.extend(parts.get(index, SEND_UNKNOWN) for index in range(count))
        if live:
            statuses.append(SEND_ACCEPTED)
        confirmed = sum(status in (SEND_ACCEPTED, SEND_DELIVERED) for status in statuses)
        if confirmed:
            return 'accepted' if confirmed == len(statuses) else 'partial'
        if 'blocked' in statuses or not statuses:
            return 'blocked'
        return 'failed' if all(status == SEND_FAILED for status in statuses) else 'unknown'

    async def _block_agent_report(self, outcome: TickOutcome, reason: str) -> None:
        if outcome.agent_report_id and not outcome.agent_report_delegated:
            key = f'agent-terminal-report:{outcome.agent_report_id}'
            record = await self.db.call('kv_get', key) or {}
            if record.get('report_status') in ('pending_delivery', 'fallback_pending'):
                await self._save_report_receipt(key, record, 'partial' if outcome.live_messages else 'blocked', reason)

    async def _deliver(self, outcome: TickOutcome) -> None:
        if self.messenger is None:
            await self._block_agent_report(outcome, 'no_messenger')
            return
        report_id = outcome.agent_report_id if not outcome.agent_report_delegated else ''
        if report_id and not self.delivery_usable(outcome.session_id):
            await self._block_agent_report(outcome, 'target_disabled')
            return
        # 已经即时发出去的算"她说过话"（进日志、进聊天上下文、算主动发言冷却），
        # 但不再发一遍。
        # 即时发言（live_messages）是"发成功了才记进来"的（_flush_say 只收真值），
        # 可以当已确认投出；outcome.messages 里那几句还没发，必须等发送结果回来再落账
        # ——平台没收下的话不能记成"她说过"（计划 §2.3 / §5 A2）。
        spoken_live = [m for m in outcome.live_messages if m and str(m).strip()]
        spoken_now = [m for m in outcome.messages if m and str(m).strip()]
        said = [*spoken_live, *spoken_now]
        # 下面取的是"还没发出去的那部分"：即时发言已经从 messages 里取走了，
        # 所以按真实顺序合成时不会再把她刚说过的话发第二遍。
        # 说给别的会话的话（群里应付一句、私聊里再吐槽一句）：逐条投过去
        routed = {
            str(sid): [m for m in (msgs or []) if m and str(m).strip()]
            for sid, msgs in (outcome.routed or {}).items()
        }
        routed = {sid: msgs for sid, msgs in routed.items() if msgs}
        routed_images = {
            str(sid): [str(ref) for ref in (refs or []) if str(ref).strip()]
            for sid, refs in (outcome.routed_images or {}).items()
        }
        routed_images = {sid: refs for sid, refs in routed_images.items() if refs}
        pending = self.take_pending_echo(outcome.session_id)
        images = self._group_images(outcome)
        broadcast_targets = []
        for target in [outcome.session_id, *(outcome.broadcast_targets or [])]:
            target = str(target or "").strip()
            if target and target not in broadcast_targets:
                broadcast_targets.append(target)
        if (
            not said
            and not routed
            and not routed_images
            and not outcome.debug_messages
            and not pending
            and not images
        ):
            await self._block_agent_report(outcome, 'empty')
            return
        # 让她的话和调试回显按真实顺序出现：先调工具、再说话。
        # 门禁攒下的回显（被叫醒之类）发生在这轮之前，排在最前面。
        ordered = [
            m
            for m in (pending + outcome.ordered_messages())
            if m and str(m).strip()
        ]
        state = await self.load_state(outcome.session_id, cold_start=False)
        # 用户 m08857：新消息一到，**所有还没发出去的话**都作废——追问、事件发言、
        # 看图说话、主动开口、日程发言都走这里，不只被动回复那一轮。
        # 被动回复由取消请求 + 水位线回退那套负责（它还要把"被并进来的话"答掉），
        # 所以这里只管非回复的出口。
        if str(outcome.speech_kind or "") != "reply" and self.new_request_since(
            outcome.session_id, float(outcome.round_started_at or 0.0)
        ):
            await self._block_agent_report(outcome, 'new_message')
            outcome.notes.append("有人刚说了新的话，这一轮本来要说的话作废了（不补发、不记账）")
            self._log(
                "info",
                f"[virtual_world] 新消息到了，这一轮的「{outcome.speech_kind or 'speech'}」发言作废",
            )
            await self._log_event(
                state,
                "speech_dropped",
                {
                    "reason": "new_message",
                    "kind": str(outcome.speech_kind or ""),
                    "messages": len(said) + sum(len(msgs) for msgs in routed.values()),
                },
            )
            return
        # 白名单兜底：她**主动**开口时绝不把话丢进 WebUI 测试私聊（2026-10-26 线上那回：
        # 24 小时 35 段输出里 25 段进了 vwprivate，主人一条都没收到）。被动回复不受影响——
        # 那时落点是"他刚说话的地方"，本来就该是哪儿就哪儿。
        proactive_run = not outcome.incoming_text and str(outcome.speech_kind or "") != "reply"
        if proactive_run and not self.allow_webchat_target():
            dropped = [t for t in broadcast_targets if self.is_webchat_umo(t)]
            if dropped:
                broadcast_targets = [t for t in broadcast_targets if t not in dropped]
                outcome.notes.append("这批话本来要发进 WebUI 测试私聊，已经拦下了")
                self._log("warning", f"主动开口的落点是测试会话，拦下不发：{'、'.join(dropped)}")
                if not broadcast_targets and not routed and not routed_images:
                    await self._block_agent_report(outcome, 'webchat')
                    await self.note_delivery_skipped(
                        state,
                        outcome,
                        path="deliver",
                        fallback=str(outcome.session_id),
                    )
                    return
        # 事件里的发言（求助 / 事件结果）不算"她主动找人聊天"：
        # 不走无人回应保护，也不会把她的冷却期拖长。
        is_event_speech = str(outcome.speech_kind or "") == "event"
        # 排在后面的回话（当时有人跟她说话，她在忙，轮到她时才说）同样不算"主动开口"：
        # 被"主动发言冷却"吞掉的话，对方再也等不到那句回应，而计划上却记成"已经说过了"
        is_reply_speech = str(outcome.speech_kind or "") == "reply"
        # 已经即时发出去的几句挡不回来：这一轮不能再看冷却，否则群里会"说了一句就没下文"，
        # 那句即时发言也不进聊天记录（下一轮她就不知道自己刚说过）
        spoke_live = bool(outcome.live_messages)
        if (
            not is_event_speech
            and not is_reply_speech
            and not spoke_live
            and not self.engagement.can_speak(state)
        ):
            await self._block_agent_report(outcome, 'cooldown')
            outcome.notes.append("冷却期内不发送")
            return
        # 调试用的动作回显不算"她说过的话"：不进聊天上下文、不计无人回应保护
        # 记账整体挪到发送之后（见下方"先发，再记账"）：只有平台真收下的落点
        # 才算"她说过"——这是计划 §2.3 / §5 A2 的要害。
        # A producer freezes every concrete destination before delivery.
        delivery = getattr(outcome, "topic_delivery", None)
        if delivery is None:
            decision_id = str(outcome.operation_id or uuid.uuid4().hex)
            await self.db.call("begin_decision", decision_id, scope_id=self.topic_scope(outcome.session_id),
                session_id=outcome.session_id, event_ids=[], config_version=hashlib.sha256(self.world.model_dump_json().encode()).hexdigest(), now=self._now())
            delivery = ReplyOutcome(ok=True, decision_id=decision_id,
                trusted_delivery=not outcome.requires_generation_bindings)
            # No topic/source identity is inferred at delivery time. Producers must
            # freeze authorized Topic objects before exposing them to the model.
            outcome.topic_delivery = delivery
        outcome.operation_id = delivery.decision_id
        all_text = {}
        all_images = {}
        all_bindings = {}
        if outcome.requires_generation_bindings:
            home_bindings = list(outcome.pending_speech_bindings.get(outcome.session_id, []))
            if len(home_bindings) != len(outcome.messages):
                raise ValueError('autonomous generation bindings lost')
            buckets = {}
            for index, text in enumerate(outcome.debug_messages):
                slot = outcome.debug_positions[index] if index < len(outcome.debug_positions) else len(outcome.messages)
                buckets.setdefault(min(slot, len(outcome.messages)), []).append(text)
            ordered_bindings = [None] * len(pending)
            for slot in range(len(outcome.messages) + 1):
                ordered_bindings.extend([None] * len(buckets.get(slot, [])))
                if slot < len(outcome.messages):
                    ordered_bindings.append(home_bindings[slot])
            if len(ordered_bindings) != len(ordered):
                raise ValueError('autonomous ordered binding projection lost')
            for target in broadcast_targets:
                all_bindings[target] = [replace(binding, target_session_id=target,
                    segment_id=f'{binding.segment_id}:target:{hashlib.sha256(target.encode()).hexdigest()[:16]}')
                    if binding is not None else None for binding in ordered_bindings]
            for target, messages in routed.items():
                bindings = outcome.pending_speech_bindings.get(target)
                if bindings is None or len(bindings) != len(messages):
                    raise ValueError('autonomous routed bindings lost')
                all_bindings.setdefault(target, []).extend(bindings)
        for target in broadcast_targets:
            all_text.setdefault(target, []).extend(ordered)
            all_images.setdefault(target, []).extend(images)
        for target, messages in routed.items():
            all_text.setdefault(target, []).extend(messages)
        for target, refs in routed_images.items():
            all_images.setdefault(target, []).extend(refs)
        expected = {sid: len(messages) for sid, messages in all_text.items() if messages}
        # 用户 m30450：主动私聊"没配过的地方"有日限额（world.profile.dm_daily_max，
        # 默认 3）。配额用完就不发，并在原会话说一声——别让她以为说过了。
        adhoc_targets = [str(t) for t in all_text if not self.is_enabled(str(t))]
        if adhoc_targets:
            left = await self.dm_quota_left()
            for target in adhoc_targets:
                if left > 0:
                    left -= 1
                    continue
                dropped = all_text.pop(target, [])
                all_images.pop(target, None)
                outcome.notes.append(
                    f"最近 24 小时主动私聊的次数用完了，这条没发到 {target}"
                )
                self._log(
                    "info",
                    f"主动私聊配额用完（{self.world.profile.dm_daily_max} 次）：这条没发到 {target}",
                )
                await self._log_event(
                    state,
                    "delivery_skip",
                    {"target": target, "reason": "dm_daily_max", "messages": len(dropped)},
                )
        for target, messages in all_text.items():
            if target in all_bindings:
                for index, binding in enumerate(all_bindings[target]):
                    if binding is not None:
                        await self.prepare_generated_speech(binding)
                    else:
                        await self.db.call('prepare_outbox_segment',
                            f'{delivery.decision_id}:trusted:{hashlib.sha256(target.encode()).hexdigest()[:16]}:{index}',
                            decision_id=delivery.decision_id, target_session_id=target,
                            text=messages[index], topic_mappings=[], now=self._now())
                continue
            prefix = f"{delivery.decision_id}:route:{hashlib.sha256(target.encode()).hexdigest()[:16]}"
            all_text[target] = await self.prepare_topic_reply(delivery, target, messages, segment_prefix=prefix)
        for target, refs in all_images.items():
            if refs:
                await self.send_topic_images(delivery, target, list(dict.fromkeys(refs)), prepare_only=True)
        child_ids = {binding.delivery_decision_id for rows in all_bindings.values() for binding in rows
                     if binding is not None and binding.delivery_decision_id}
        for child_id in child_ids:
            await self.db.call('seal_outbox', child_id, now=self._now())
        await self.db.call("seal_outbox", delivery.decision_id, now=self._now())
        report = None
        if report_id and expected:
            key = f'agent-terminal-report:{report_id}'
            report = await self.db.call('kv_get', key) or {}
            if report.get('report_status') not in ('pending_delivery', 'fallback_pending'):
                return
            delivery.agent_report_id = report_id
            report.update(decision_id=delivery.decision_id, retries=0, updated_at=self._now())
            home = outcome.session_id
            if (report.get('session_id') == home and report.get('status') != agent_ledger.TASK_CANCELLED
                    and expected == {home: 1} and len(spoken_now) == 1 and not spoken_live
                    and not pending and not routed and not outcome.debug_messages and not any(all_images.values())
                    and self.is_enabled(home)):
                binding = all_bindings[home][0] if home in all_bindings else None
                frozen = asdict(binding.context) if binding else None
                if binding:
                    report.update(phase_id=binding.context.phase_id,
                                  decision_id=binding.delivery_decision_id or binding.context.decision_id)
                rows = await self.db.call('list_outbox_segments', decision_id=report['decision_id'], limit=2)
                trusted = (report.get('fallback') or (delivery.trusted_delivery and not delivery.topic_snapshot
                           and not delivery.topic_source_snapshot and not all_bindings))
                if (len(rows) == 1 and rows[0]['target_session_id'] == home and rows[0]['text'] == spoken_now[0]
                        and rows[0]['status'] == 'generated' and (binding or trusted)
                        and (not binding or rows[0]['segment_id'] == binding.segment_id + ':0')):
                    report.update(segment_id=rows[0]['segment_id'], binding=self._report_binding(report_id, rows[0], frozen))
            # Freeze the outbox reference before the platform side effect.
            await self.db.call('kv_set', key, report)
        # ---- 先发：每个落点分别拿回执（计划 §5 A2）----
        text_receipts: dict[str, SendReceipt] = {}
        image_receipts: dict[str, SendReceipt] = {}
        # 逐落点记下"到底发了什么"：登记 share 要按落点算（计划 §4.4）
        sent_text: dict[str, list[str]] = {}
        sent_images: dict[str, list[str]] = {}
        sent_media: dict[str, list[str]] = {}
        for target, messages in all_text.items():
            if messages:
                if target in all_bindings:
                    receipts = []
                    for index, binding in enumerate(all_bindings[target]):
                        if binding is not None:
                            if report:
                                item = await self.send_generated_speech(binding,
                                    sender=lambda: self._send_report_text(target, binding.text))
                            else:
                                item = await self.send_generated_speech(binding)
                        else:
                            segment_id = f'{delivery.decision_id}:trusted:{hashlib.sha256(target.encode()).hexdigest()[:16]}:{index}'
                            if await self.db.call('begin_segment_send', segment_id, now=self._now()):
                                try:
                                    item = (await self._send_report_text(target, messages[index]) if report else
                                            as_receipt(await self.messenger.send_text(target, [messages[index]]), target=target))
                                except Exception as exc:
                                    item = SendReceipt(target=target, status=SEND_UNKNOWN if isinstance(exc, (TimeoutError, ConnectionError)) else SEND_FAILED)
                                await self.db.call('record_segment_receipt', segment_id, status=item.status,
                                    platform_message_ids=item.platform_message_ids, now=self._now())
                            else:
                                prior = next((row for row in await self._decision_segments(delivery.decision_id)
                                              if row['segment_id'] == segment_id), {})
                                item = SendReceipt(target=target, status=prior.get('status', SEND_UNKNOWN))
                        receipts.append({'index': index, 'status': item.status, 'error': item.error})
                    accepted = sum(row['status'] in {SEND_ACCEPTED, SEND_DELIVERED} for row in receipts)
                    receipt = SendReceipt(target=target, segments=len(messages), sent_segments=accepted,
                        error='；'.join(r['error'] for r in receipts if r['error']),
                        status=SEND_ACCEPTED if accepted else SEND_UNKNOWN if any(row['status'] == SEND_UNKNOWN for row in receipts) else SEND_FAILED,
                        partial=0 < accepted < len(messages), segment_receipts=receipts)
                else:
                    receipt = await self.send_topic_routed_text(delivery, target, messages)
                text_receipts[target] = receipt
                accepted_indexes = {int(item['index']) for item in receipt.segment_receipts
                    if item.get('status') in {SEND_ACCEPTED, SEND_DELIVERED}}
                sent_text[target] = [text for index, text in enumerate(messages) if index in accepted_indexes]
        if report:
            phase = self._report_phase(expected, text_receipts, bool(spoken_live))
            reason = '；'.join(r.error for r in text_receipts.values() if r.error)[:200] or phase
            try:
                await self._save_report_receipt(key, report, phase, reason)
            except Exception as exc:
                self._log('warning', f'Agent 汇报回执记录失败 {report_id}: {exc}')
        for target, refs in all_images.items():
            refs = list(dict.fromkeys(refs))
            if refs:
                image_receipts[target] = await self.send_topic_images(delivery, target, refs)
                sent_images[target] = refs
                sent_media[target] = [str(outcome.image_media.get(ref, "")) for ref in refs]
        for receipts in (text_receipts, image_receipts):
            for target, receipt in receipts.items():
                if receipt:
                    continue
                # 返回假值 = 平台没收下这批话：必须点名是哪个落点失败了，
                # 其余落点照旧继续发（一次落点失败不该拖累别的会话）
                outcome.notes.append(
                    f"发到 {target} 失败：{receipt.error or '平台没有接收'}"
                )
                self._log("warning", f"发到 {target} 失败：{receipt.error or '平台没有接收'}")
        # 用户 m30450：她想去私聊一个"没配过的地方"、结果没发出去时，
        # 在**原会话**里说一声——不静默失败，也不假装说过了。
        #
        # 用户 m00001：这段话真的投到了、而落点本来"没启用"时，就把这条会话登记成
        # 临时会话并接管（30 分钟 / 20 轮先到即止）。绑定点只能在这里——投递成功的
        # 那一行；别的会话一律不接管，宿主默认路由不动。
        await self.load_temp_sessions()
        for target, receipt in text_receipts.items():
            key = str(target)
            enabled = self.is_enabled(key)
            temp_row = self.temp_session(key)
            if enabled and temp_row is None:
                # 本来就配过的会话：不接管、也不记"私聊配额"
                continue
            if receipt is None or receipt.status not in {SEND_ACCEPTED, SEND_DELIVERED}:
                continue
            if not enabled:
                await self._record_dm_send(state, key)
            # 首次接管，或者「再次找到他」（ended / expired 的记录复用并重新启用）
            if temp_row is None or str(temp_row.get("state") or "") != "active":
                # 发起这次投递的原会话 = 这一拍是谁在说话（用户 m00001 追加需求）：
                # 临时会话要共用它的状态与画像。认不出来就传空串，按"未知来源"处理。
                await self._adopt_temp_session(
                    key, receipt, origin=str(outcome.session_id or "")
                )
        failed_elsewhere = [
            str(target)
            for target, receipt in text_receipts.items()
            if str(target) != str(outcome.session_id)
            and (receipt is None or receipt.status not in {SEND_ACCEPTED, SEND_DELIVERED})
        ]
        # 临时会话发不出去 → 直接结束，不带冷却（需求 10）
        for target in failed_elsewhere:
            if self.temp_session(target):
                await self.fail_temp_session(target, reason="undeliverable")
        if failed_elsewhere:
            try:
                await self._note_failed_dm(
                    outcome,
                    state,
                    failed_elsewhere,
                    reasons={
                        str(target): str(
                            getattr(text_receipts.get(target), "error", "") or ""
                        )
                        for target in failed_elsewhere
                    },
                )
            except Exception as exc:
                self._log("warning", f"私聊失败的说明没发出去：{exc}")
        sent = bool(text_receipts.get(outcome.session_id))
        # ---- 再记账：只有真的投出去的才进她的日志与聊天上下文 ----
        home_words = [*spoken_live, *[text for text in sent_text.get(outcome.session_id, []) if text in spoken_now]]
        home_image_receipt = image_receipts.get(outcome.session_id)
        home_images = int(home_image_receipt.attachments or 0) if home_image_receipt else 0
        accepted_routed = {sid: sent_text.get(sid, []) for sid in routed if sent_text.get(sid)}
        async with self.session_state(outcome.session_id) as state:
            if home_words or home_images or accepted_routed:
                if not is_event_speech and not is_reply_speech:
                    self.engagement.on_bot_spoke(state)
            if home_words or home_images:
                home_detail = {
                    "messages": home_words,
                    # 生图 / 出图的动作：日志里能看出这一轮除了话还贴了几张图
                    "images": home_images,
                    "style_cell": state.last_style_cell,
                    "say_limit": int(state.last_say_limit or 0),
                    "send": (text_receipts.get(outcome.session_id) or SendReceipt()).to_row(),
                }
                # 平台实际收下的落点：和"她以为发到哪"（下面那个 target）不一样时才渲染
                home_sent = self.sent_labels(
                    [
                        text_receipts.get(outcome.session_id),
                        image_receipts.get(outcome.session_id),
                    ],
                    state,
                )
                if home_sent:
                    home_detail["sent"] = home_sent
                await self._log_event(
                    state,
                    "bot_message",
                    home_detail,
                    target=outcome.session_id,
                )
                # 自己说过的话也进聊天上下文：模型才知道"刚才那句是我说的"，
                # 并被要求换一种说法，避免每轮都用同一个句式开场。
                self._record_spoken(state, home_words, origin=outcome.session_id)
            for target, messages in accepted_routed.items():
                await self._log_event(
                    state,
                    "bot_message",
                    {
                        "messages": messages,
                        "session": self.session_label(target, state),
                        "images": len(routed_images.get(target) or []),
                        "note": "这一句说给了另一个会话",
                        "send": text_receipts[target].to_row(),
                    },
                )
                self._record_spoken(state, messages, origin=target)
        # 追问（用户 m27236）：她这句要是像在等人回话，就起算一个追问道。放在状态
        # 锁外——判"要不要等回话"可能要问一次模型，不该占着世界状态锁；也只有
        # 平台真收下了才起算的（``home_words`` 就是投递成功的那些）。
        if home_words:
            frow = await self.note_own_speech(
                outcome.session_id,
                home_words,
                incoming=outcome.incoming_text or "",
                expecting=outcome.expects_reply,
                target_user=outcome.addressed_user or "",
            )
            # 只有**真的起了追问道**才在时间线上记一条（用户 2026-10-26：她发的每句话
            # 都挂了一条「追问（等回话）」，可绝大多数压根没起算）。没起算的只留 debug。
            await self.log_follow_up_decision(
                outcome.session_id,
                frow,
                expecting=outcome.expects_reply,
                target_user=outcome.addressed_user or "",
                state=state,
            )
        # 只有平台真收下的落点才登记成 share（计划 §4.4 / §5 A2）；放在状态锁外，
        # 登记一次DB 读写不该多占一次世界状态锁。
        if spoken_live:
            home = outcome.home()
            confirmed_live = [(row['text'], row['receipt']) for row in outcome.confirmed_live_records
                if row['receipt'].status in {SEND_ACCEPTED, SEND_DELIVERED}]
            sent_text.setdefault(home, [])[:0] = [text for text, _receipt in confirmed_live]
            if confirmed_live and not text_receipts.get(home):
                text_receipts[home] = SendReceipt(target=home,
                    status=SEND_DELIVERED if all(receipt.status == SEND_DELIVERED for _, receipt in confirmed_live) else SEND_ACCEPTED,
                    platform_message_ids=[mid for _, receipt in confirmed_live for mid in receipt.platform_message_ids],
                    segments=len(confirmed_live), sent_segments=len(confirmed_live))
        # General confirmed delivery history is distinct from topic exposure.
        # Only confirmed segment text above enters sent_text; media needs its own receipt.
        confirmed_images = {target: refs for target, refs in sent_images.items()
            if image_receipts.get(target) and image_receipts[target].status in {SEND_ACCEPTED, SEND_DELIVERED}}
        for identity in {delivery.decision_id, *child_ids}:
            await self._record_delivery_segments(identity, home=outcome.home(), media_ids=outcome.image_media)
        # Legacy trusted live sinks may have no durable producer; retain only their
        # actual confirmed transport receipts, each with a product segment identity.
        for row in outcome.confirmed_live_records:
            receipt = row['receipt']
            if row['durable'] or receipt.status not in {SEND_ACCEPTED, SEND_DELIVERED}:
                continue
            legacy = TickOutcome(session_id=row['target'], operation_id=row['segment_id'])
            await self._record_shares(legacy, sent_text={row['target']: [row['text']]}, sent_images={},
                text_receipts={row['target']: receipt}, image_receipts={})
        note = getattr(self.messenger, "take_fail_note", None)
        failed_note = note(outcome.session_id) if callable(note) else ""
        if failed_note:
            # 没发出去这件事也要留痕：日志里能看到"这条她说过、但平台没收"
            async with self.session_state(outcome.session_id) as state:
                self.dynamics.apply_event(state, "send_failed", now=self._now())
                failed_detail = {
                    "messages": ordered,
                    "note": failed_note,
                    "send": [
                        receipt.to_row()
                        for receipt in [*text_receipts.values(), *image_receipts.values()]
                        if not receipt
                    ],
                }
                # 有的落点失败了、有的落点收到了：真收到的那几个也记下来
                failed_sent = self.sent_labels(
                    [*text_receipts.values(), *image_receipts.values()], state
                )
                if failed_sent:
                    failed_detail["sent"] = failed_sent
                await self._log_event(
                    state,
                    "send_failed",
                    failed_detail,
                    # 她以为发到哪儿（实际发到哪儿见上面的 sent）
                    target=outcome.session_id,
                )
        elif not sent and ordered:
            outcome.notes.append("平台没有接收这批消息")

        # 这一轮写库失败过就在她说的话之后补一条系统提示。放在投递层是故意的：
        # 不进 messages / recent_chat，她没"说过"这句，模型也改不到它。
        try:
            await self.notify_write_failure(
                outcome.session_id,
                user_id=str(outcome.requester_user or outcome.addressed_user or ""),
                started_at=float(outcome.round_started_at or 0.0),
            )
        except Exception as exc:  # noqa: BLE001 - 提示失败不许反过来弄崩投递
            self._log("WARN", f"写库失败提示没发出去（{type(exc).__name__}: {exc}）")

    def _clock_text(self) -> str:
        """现实时间 + 时段。用的是提示词同一套写法，免得两边说法不一致。"""

        try:
            return clock_text(self.local_now())
        except Exception:
            return ""

    @staticmethod
    def _duration_text(seconds: Any) -> str:
        """把秒数说成人话（世界时间对照那一行用）。"""

        try:
            total = max(0, int(round(float(seconds))))
        except (TypeError, ValueError):
            return ""
        days, rest = divmod(total, 86400)
        hours, rest = divmod(rest, 3600)
        minutes = rest // 60
        if days:
            return f"{days} 天 {hours} 小时"
        if hours:
            return f"{hours} 小时 {minutes} 分"
        return f"{minutes} 分钟"

    def _next_schedule(self, session_id: str) -> dict[str, Any] | None:
        """下一条要触发的日程：时间、还有多少分钟、里面有哪些动作。"""

        items = list(getattr(self.schedules, "schedules", None) or [])
        if not items:
            return None
        try:
            now = self.local_now()
        except Exception:
            return None
        action_map = self.world.action_map()
        best: dict[str, Any] | None = None
        for item in items:
            if not item.enabled:
                continue
            sessions = list(item.sessions or [])
            if sessions and session_id not in sessions:
                continue
            try:
                hour, minute = (int(part) for part in str(item.time).split(":")[:2])
            except (TypeError, ValueError):
                continue
            for offset in range(0, 8):
                moment = (now + timedelta(days=offset)).replace(
                    hour=hour, minute=minute, second=0, microsecond=0
                )
                if moment <= now:
                    continue
                weekday = self.WEEKDAY_KEYS[moment.weekday()]
                if item.days and weekday not in item.days:
                    continue
                minutes = max(0, int(round((moment - now).total_seconds() / 60)))
                if best is None or minutes < int(best["in_minutes"]):
                    names = []
                    for step in item.action_chain or []:
                        definition = action_map.get(step.type)
                        names.append(
                            (definition.name or definition.id) if definition else step.type
                        )
                    best = {
                        "id": item.id,
                        "time": item.time,
                        "in_minutes": minutes,
                        "weekday": WEEKDAY_NAMES[moment.weekday()],
                        "actions": " → ".join(names),
                        "auto_travel": bool(item.auto_travel),
                    }
                break
        return best

    def _budget(self, state: WorldState) -> dict[str, dict[str, int]]:
        """本小时还剩多少额度（跨小时自动归零，和运行时用的是同一套计数）。"""

        hour = self._hour_index(state)
        limits = self.world.limits

        def quota(count: Any, marker: Any, limit: Any) -> dict[str, int]:
            total = max(0, int(limit))
            used = int(count) if int(marker or 0) == hour else 0
            return {"left": max(0, total - used), "used": min(used, total), "limit": total}

        return {
            "plan": quota(
                state.llm_plan_count_hour, state.llm_plan_hour_marker, limits.max_llm_plan_per_hour
            ),
            "text": quota(
                state.llm_text_count_hour, state.llm_text_hour_marker, limits.max_llm_text_per_hour
            ),
            "tool_param": quota(
                state.tool_param_count_hour,
                state.tool_param_hour_marker,
                limits.max_tool_param_per_hour,
            ),
            "share": quota(
                state.share_count_hour, state.share_hour_marker, limits.max_share_per_hour
            ),
            "autonomous": quota(
                state.autonomous_count_hour,
                state.autonomous_hour_marker,
                limits.max_autonomous_per_hour,
            ),
        }

    def _channel_status(self, session_id: str) -> dict[str, Any]:
        """发送通道与最近一次模型调用的状态（排查"她怎么不说话了"用）。"""

        blocked_seconds = 0
        try:
            getter = getattr(self.messenger, "blocked_seconds", None)
            if callable(getter):
                blocked_seconds = int(getter(session_id) or 0)
            elif self.messenger is not None and self.messenger.blocked(session_id):
                blocked_seconds = -1
        except Exception:
            blocked_seconds = 0
        record = dict(self._last_llm.get(session_id) or {})
        if record:
            record["ago_seconds"] = max(0, int(self._now() - float(record.get("at", 0.0))))
        return {
            "send_blocked_seconds": blocked_seconds,
            "last_llm": record,
            # 空串 = 跟随 AstrBot 当前会话的供应商
            "llm_provider": str(getattr(self.llm, "provider_id", "") or ""),
            "has_llm": self.llm is not None,
        }
