"""世界动作和后台任务的引擎适配层。"""

from __future__ import annotations

import time
from typing import Any
from .. import dashboard_views, world_snapshot
from .. import tool_catalog
from .. import serial_state
from .. import agent_tools as agent_policy
from ..decider import reply_willingness
from ..models import ECHO_EVENT_TYPES
from ..timeline import render_event
from ..state import WorldState
from ._base import (
    EngineComponent,
    AGENT_READY_NOTE,
    DEBUG_ECHO_DEBOUNCE_SECONDS,
    DEBUG_ONLY_ECHO_TYPES,
    EXTENSION_LAYER_HEADING,
    PROMPT_SNAPSHOT_KEEP,
    TickOutcome,
    _DEBUG_ECHO_TYPES,
    _echo_payload,
)
from . import (
    meme_actions,
    meme_delivery,
    search_flow,
    agent_access,
    agent_assignment,
    agent_jobs,
    agent_approval,
    agent_handlers,
    agent_review,
    action_plans,
    action_batch,
    action_tools,
    action_commands,
    action_schedule,
    action_memory,
    action_capabilities,
    tool_execution,
    action_start,
    action_output,
    action_model,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


class ActionAgentSubsystem(EngineComponent):
    """动作与任务的兼容入口。直接绑定领域函数，保留子类覆盖和宿主原有调用签名。"""

    _meme_action_ids = meme_actions._meme_action_ids
    _meme_prompt_action_ids = meme_actions._meme_prompt_action_ids
    _meme_store_or_none = meme_actions._meme_store_or_none
    _run_collect_meme = meme_actions._run_collect_meme
    _meme_presets = meme_actions._meme_presets
    _meme_semantic_channel = meme_actions._meme_semantic_channel
    _run_find_meme = meme_actions._run_find_meme
    _meme_index_step = meme_actions._meme_index_step
    _meme_daily_maintenance = meme_actions._meme_daily_maintenance
    _meme_day_start = meme_actions._meme_day_start
    _maybe_continue_meme = meme_actions._maybe_continue_meme
    _candidate_preview_sheet = meme_actions._candidate_preview_sheet
    _meme_search_followup = meme_actions._meme_search_followup
    _meme_send_followup = meme_actions._meme_send_followup

    _auto_pick_meme = meme_delivery._auto_pick_meme
    _resolve_meme_id = meme_delivery._resolve_meme_id
    _run_send_meme = meme_delivery._run_send_meme
    _meme_deliver = meme_delivery._meme_deliver
    _meme_record_usage = meme_delivery._meme_record_usage

    search_option = search_flow.search_option
    _explicit_queries = search_flow._explicit_queries
    _search_intent = search_flow._search_intent
    _search_topic = search_flow._search_topic
    _search_intent_for = search_flow._search_intent_for
    _ask_search_topic = search_flow._ask_search_topic
    _query_param_name = search_flow._query_param_name
    _query_from_params = staticmethod(search_flow._query_from_params)
    _url_param_name = search_flow._url_param_name
    _reader_tools = search_flow._reader_tools
    _guess_search_depth = staticmethod(search_flow._guess_search_depth)
    _search_budget = classmethod(search_flow._search_budget)
    _search_needs_more = staticmethod(search_flow._search_needs_more)
    _drop_junk_evidence = search_flow._drop_junk_evidence
    _evidence_published_days = search_flow._evidence_published_days
    _date_age_days = search_flow._date_age_days
    _evidence_age_days = search_flow._evidence_age_days
    _apply_freshness = search_flow._apply_freshness
    _search_sufficient = staticmethod(search_flow._search_sufficient)
    _search_once = search_flow._search_once
    _next_search_tool = staticmethod(search_flow._next_search_tool)
    _search_batch = search_flow._search_batch
    _search_continue = search_flow._search_continue
    _search_gap_queries = search_flow._search_gap_queries
    _read_passage = search_flow._read_passage
    _run_search_flow = search_flow._run_search_flow
    _search_retry_queries = search_flow._search_retry_queries
    _digest_evidence = search_flow._digest_evidence
    _search_answer_and_gaps = search_flow._search_answer_and_gaps
    _store_search_evidence = search_flow._store_search_evidence
    _search_evidence_text = staticmethod(search_flow._search_evidence_text)

    agent_config = agent_access.agent_config
    agent_action_enabled = agent_access.agent_action_enabled
    agent_switches = agent_access.agent_switches
    _agent_research_enabled = agent_access._agent_research_enabled
    agent_tool_overrides = agent_access.agent_tool_overrides
    agent_external_tools_enabled = agent_access.agent_external_tools_enabled
    _raw_tool_descriptions = agent_access._raw_tool_descriptions
    agent_allowed_tools = agent_access.agent_allowed_tools
    _declared_tools = agent_access._declared_tools
    _agent_action_ids = agent_access._agent_action_ids
    _agent_prompt_action_ids = agent_access._agent_prompt_action_ids
    _agent_collab_action_ids = agent_access._agent_collab_action_ids
    agent_capability_summary = agent_access.agent_capability_summary
    agent_task_busy = agent_access.agent_task_busy
    agent_task_id = agent_access.agent_task_id
    agent_task_control = agent_access.agent_task_control
    request_agent_task_control = agent_access.request_agent_task_control
    agent_artifact_base = agent_access.agent_artifact_base
    _agent_number = agent_access._agent_number
    legacy_tool_report = agent_access.legacy_tool_report
    agent_tool_catalog = agent_access.agent_tool_catalog
    _agent_tool_lines = agent_access._agent_tool_lines

    _agent_task_quota = agent_assignment._agent_task_quota
    _agent_new_task_id = agent_assignment._agent_new_task_id
    _brief_deliver_for = agent_assignment._brief_deliver_for
    _brief_constraints = agent_assignment._brief_constraints
    _brief_experiences = agent_assignment._brief_experiences
    _parent_task_context = agent_assignment._parent_task_context
    _read_artifact_preview = agent_assignment._read_artifact_preview
    _run_agent_task = agent_assignment._run_agent_task

    _interrupt_agent_task = agent_jobs._interrupt_agent_task
    recover_agent_tasks = agent_jobs.recover_agent_tasks
    agent_daily_maintenance = agent_jobs.agent_daily_maintenance
    _task_tools = agent_jobs._task_tools
    _launch_background_agent = agent_jobs._launch_background_agent
    _queue_background_terminal_report = agent_jobs._queue_background_terminal_report
    stop_background_agent_jobs = agent_jobs.stop_background_agent_jobs
    _notify_agent_extension = agent_jobs._notify_agent_extension
    _drain_waiting_vw_tasks = agent_jobs._drain_waiting_vw_tasks
    resume_agent_task = agent_jobs.resume_agent_task

    _agent_wait_ttl = agent_approval._agent_wait_ttl
    _owner_approval_scopes = agent_approval._owner_approval_scopes
    consume_question_reply = agent_approval.consume_question_reply
    agent_facts = agent_approval.agent_facts
    ask_user_settings = agent_approval.ask_user_settings
    _ask_user_question = agent_approval._ask_user_question
    handle_agent_question = agent_approval.handle_agent_question
    _decide_agent_extension = agent_approval._decide_agent_extension
    owner_pending_tasks = agent_approval.owner_pending_tasks
    owner_decide = agent_approval.owner_decide

    _plugin_tool_result = agent_handlers._plugin_tool_result
    _agent_plugin_draft = agent_handlers._agent_plugin_draft
    _agent_plugin_install = agent_handlers._agent_plugin_install
    _agent_history_lookup = agent_handlers._agent_history_lookup
    _history_lookup_text = agent_handlers._history_lookup_text
    _agent_experience_lookup = agent_handlers._agent_experience_lookup
    _agent_world_inspect = agent_handlers._agent_world_inspect
    _agent_world_edit = agent_handlers._agent_world_edit
    _agent_plugin_read = agent_handlers._agent_plugin_read
    _agent_official_skill_manage = agent_handlers._agent_official_skill_manage
    _moment_text = agent_handlers._moment_text
    _agent_envelope_from_call = agent_handlers._agent_envelope_from_call
    _agent_synthetic_envelope = agent_handlers._agent_synthetic_envelope
    _agent_write_artifact = agent_handlers._agent_write_artifact
    _agent_send_artifact = agent_handlers._agent_send_artifact
    _agent_save_task = agent_handlers._agent_save_task

    _agent_receipt = agent_review._agent_receipt
    _build_agent_review_package = agent_review._build_agent_review_package
    _run_send_artifact = agent_review._run_send_artifact
    _run_save_note = agent_review._run_save_note
    _run_save_skill = agent_review._run_save_skill
    _run_reflect_skills = agent_review._run_reflect_skills
    _agent_tell_result = agent_review._agent_tell_result
    _finish_agent_review = agent_review._finish_agent_review

    _available_action_ids = action_plans._available_action_ids
    _usable_action_ids = action_plans._usable_action_ids
    _action_usable_now = action_plans._action_usable_now
    _nearest_node_with_action = action_plans._nearest_node_with_action
    _parseable_action_ids = action_plans._parseable_action_ids
    _plan_has_pending_step = staticmethod(action_plans._plan_has_pending_step)
    _step_to_action = action_plans._step_to_action
    _speech_target = action_plans._speech_target
    _plan_target = action_plans._plan_target
    _freeze_plan_target = action_plans._freeze_plan_target
    talking_session = action_plans.talking_session
    _plan_home_for = action_plans._plan_home_for
    _said_so_far = action_plans._said_so_far
    _speech_places = action_plans._speech_places
    _plan_may_speak = action_plans._plan_may_speak
    _plan_home_offer = action_plans._plan_home_offer
    _step_payload = action_plans._step_payload
    _plan_remaining_steps = staticmethod(action_plans._plan_remaining_steps)
    _running_plan_index = action_plans._running_plan_index
    _plan_queue_anchor = action_plans._plan_queue_anchor
    _queue_steps = action_plans._queue_steps
    _dedupe_queued_steps = action_plans._dedupe_queued_steps

    _execute_actions = action_batch._execute_actions
    _run_action_batch = action_batch._run_action_batch
    _is_slow_action = staticmethod(action_batch._is_slow_action)
    _says_before_agent_task = staticmethod(action_batch._says_before_agent_task)
    _quote_message_for = action_batch._quote_message_for
    _flush_say = action_batch._flush_say
    _travel_then_continue = action_batch._travel_then_continue
    _node_name = action_batch._node_name
    _check_preconditions = action_batch._check_preconditions

    _tool_exists = action_tools._tool_exists
    _tool_breaker = action_tools._tool_breaker
    tool_unavailable_reason = action_tools.tool_unavailable_reason
    tool_breaker_state = action_tools.tool_breaker_state
    reset_tool_breakers = action_tools.reset_tool_breakers
    note_tool_result = action_tools.note_tool_result
    _tool_infra_key = action_tools._tool_infra_key
    tool_infrastructure_blocked = action_tools.tool_infrastructure_blocked
    note_tool_infrastructure = action_tools.note_tool_infrastructure
    clear_tool_infrastructure = action_tools.clear_tool_infrastructure
    _log_tool_unavailable = action_tools._log_tool_unavailable
    _tool_hint = action_tools._tool_hint
    resolve_tool = action_tools.resolve_tool
    resolve_tool_prefix = action_tools.resolve_tool_prefix
    global_search_tools = action_tools.global_search_tools
    resolve_tools = action_tools.resolve_tools
    fill_tool_params = action_tools.fill_tool_params
    _tool_param_allowed = action_tools._tool_param_allowed
    _count_tool_param = staticmethod(action_tools._count_tool_param)
    _act_get = staticmethod(action_tools._act_get)
    _act_set = staticmethod(action_tools._act_set)
    _prepare_tool_action = action_tools._prepare_tool_action
    _action_base_params = action_tools._action_base_params

    _run_command_action = action_commands._run_command_action
    _compose_command = action_commands._compose_command
    _fit_command = staticmethod(action_commands._fit_command)
    _compose_state_text = action_commands._compose_state_text

    schedule_text = action_schedule.schedule_text
    _record_schedule_edit = action_schedule._record_schedule_edit
    schedule_add = action_schedule.schedule_add
    _schedule_add_inner = action_schedule._schedule_add_inner
    _drop_schedule = action_schedule._drop_schedule
    _prune_once_schedules = action_schedule._prune_once_schedules
    schedule_remove = action_schedule.schedule_remove
    _schedule_remove_inner = action_schedule._schedule_remove_inner
    _run_schedule_action = action_schedule._run_schedule_action
    _param_lines = staticmethod(action_schedule._param_lines)
    _when_payload = action_schedule._when_payload
    _parse_when_text = action_schedule._parse_when_text
    _schedule_from_action = action_schedule._schedule_from_action
    _parse_schedule_intent = action_schedule._parse_schedule_intent

    _run_recall = action_memory._run_recall
    _run_lookup_history = action_memory._run_lookup_history
    _run_remember = action_memory._run_remember
    _echo_into = staticmethod(action_memory._echo_into)
    _parse_recall_query = action_memory._parse_recall_query
    _match_node = action_memory._match_node
    _match_zone = action_memory._match_zone
    _match_node_in_text = action_memory._match_node_in_text
    _match_zone_in_text = action_memory._match_zone_in_text
    _capture_knowledge = action_memory._capture_knowledge
    _knowledge_note = action_memory._knowledge_note

    _switch_is_on = action_capabilities._switch_is_on
    _inspect_capability_enabled = action_capabilities._inspect_capability_enabled
    _inspect_action_ids = action_capabilities._inspect_action_ids
    _inspect_prompt_action_ids = action_capabilities._inspect_prompt_action_ids
    action_registry_view = action_capabilities.action_registry_view
    _capability_views = action_capabilities._capability_views
    _host_tool_status = action_capabilities._host_tool_status
    _capability_dependency_text = action_capabilities._capability_dependency_text
    _capability_index_rows = action_capabilities._capability_index_rows
    _capability_conflict_lines = staticmethod(action_capabilities._capability_conflict_lines)
    _capability_line = staticmethod(action_capabilities._capability_line)
    _capability_agent_block = action_capabilities._capability_agent_block
    capability_index_render = action_capabilities.capability_index_render
    action_purposes_map = action_capabilities.action_purposes_map
    _purpose_of_id = action_capabilities._purpose_of_id
    capability_index_debug = action_capabilities.capability_index_debug
    _live_definition = action_capabilities._live_definition
    inspect_capability = action_capabilities.inspect_capability
    _capability_availability_text = action_capabilities._capability_availability_text
    _capability_params_text = staticmethod(action_capabilities._capability_params_text)
    _run_inspect_capability = action_capabilities._run_inspect_capability

    _run_tool_calls = tool_execution._run_tool_calls
    _call_one_tool = tool_execution._call_one_tool
    _log_tool_outcome = tool_execution._log_tool_outcome
    _run_tools_smart = tool_execution._run_tools_smart
    _pick_tool_for_action = tool_execution._pick_tool_for_action
    _call_tool = tool_execution._call_tool

    _pause_worthy = action_start._pause_worthy
    _resume_paused_action = action_start._resume_paused_action
    _start_action = action_start._start_action

    _satisfy_curiosity = action_output._satisfy_curiosity
    desire_intimacy = action_output.desire_intimacy
    _satisfy_desire_from_action = action_output._satisfy_desire_from_action
    _action_speaks = action_output._action_speaks
    _instant_output = action_output._instant_output
    _share_instruction = action_output._share_instruction
    _single_action_instruction = action_output._single_action_instruction
    _spoken_target = action_output._spoken_target
    _target_name = staticmethod(action_output._target_name)
    _target_display = staticmethod(action_output._target_display)
    _run_poke = action_output._run_poke
    render_template = action_output.render_template
    _run_chain = action_output._run_chain
    _chat_rows_for = action_output._chat_rows_for
    _generate_text_actions = action_output._generate_text_actions
    _duration_ticks = action_output._duration_ticks

    _ask_helper = action_model._ask_helper
    _ask_judge = action_model._ask_judge
    _bounded_text = action_model._bounded_text
    _ask_event = action_model._ask_event
    _ask_consolidate = action_model._ask_consolidate
    _ask_llm = action_model._ask_llm
    _reply_included_blocks = action_model._reply_included_blocks
    _reply_excluded_blocks = action_model._reply_excluded_blocks
    _trace_call = action_model._trace_call
    _persona_text = action_model._persona_text

    @staticmethod
    def _terminal_report_view(report: dict) -> dict:
        # Platform diagnostics can include account IDs, internal paths and message bodies.
        reasons = {
            'no_persona_message': '未取得有效的人格回复，未发送',
            'no_messenger': '未连接消息通道', 'target_disabled': '目标会话不可用',
            'empty': '没有可发送的文字', 'new_message': '新消息已打断本轮汇报',
            'webchat': '测试会话禁止主动投递', 'cooldown': '发言冷却中',
            'task_or_target_changed': '任务或目标会话已变化', 'outbox_changed': '原消息无法核实',
            'outbox_confirmed': '已从发件箱核实', 'check_receipt': '投递证据不完整',
            'outbox_not_claimed': '消息未能独占认领', 'generation_not_authorized': '内容授权已变化',
            'missing_review': '执行结束后未找到验收记录，请人工核对',
            'interrupted_check_required': '投递流程中断', 'silent_or_wrong_session': '静默或原会话不可用',
        }
        view = {k: report.get(k) for k in ('report_status', 'retries', 'retry_at', 'fallback', 'silent',
                                         'updated_at', 'manual_result', 'checked_at', 'review_status', 'attachment_status')}
        view['reason'] = reasons.get(str(report.get('reason')), '')
        return view

    def agent_section(self, *, session_id: str = "") -> dict[str, Any]:
        """同步组装 Agent 观测段，各段独立降级，不调用模型、不写库。"""
        section = dashboard_views.empty_agent_section()
        try:
            world = getattr(self, "world", None)
            agent_cfg = dashboard_views.pick(world, "agent", None)
            retrieval = dashboard_views.pick(getattr(world, "topics", None), "retrieval", None)
            dashboard_views.apply_budgets(section, agent_cfg, retrieval)
            available = sorted(str(name) for name in self.available_tools())
            sources = {
                str(name): str(source)
                for name, source in (self.tool_sources() or {}).items()
            }
            allowed_map = self.agent_allowed_tools()
            overrides = self.agent_tool_overrides()
            external_enabled = self.agent_external_tools_enabled()
            forge_switches = {
                "plugin_forge_enabled": self.plugin_forge_enabled(),
                "plugin_forge_auto_install": self.plugin_forge_auto_install(),
                "plugin_forge_risk_accepted": bool(dashboard_views.pick(agent_cfg, "plugin_forge_risk_accepted", False)),
                "world_edit_enabled": bool(dashboard_views.pick(agent_cfg, "world_edit_enabled", True) is not False),
            }
            catalog = agent_policy.build_tool_catalog(
                self._raw_tool_descriptions(),
                sources=sources,
                switches=self.agent_switches(),
                forge_switches=forge_switches,
                declared=self._declared_tools(),
                overrides=overrides,
                external_enabled=external_enabled,
            )
            section["tools"] = dashboard_views.tool_view(
                available=available, sources=sources, allowed_map=allowed_map,
                global_allowed=getattr(world, "global_allowed_tools", None) or [],
                legacy=self.legacy_tool_report(), catalog=catalog, external_enabled=external_enabled,
            )
            section["isolation"] = {
                "memory_scope_mode": str(
                    getattr(world, "memory_scope_mode", "") or ""
                ),
                "empty_persona_scope": "group",
            }
        except Exception as exc:  # 观测段读配置失败也不该把调试命令带崩
            section["error"] = f"agent 段读取世界配置失败：{exc}"

        try:
            raw_db = getattr(getattr(self, "db", None), "raw", None)
            if raw_db is not None:
                section.update(dashboard_views.ledger_view(
                    raw_db,
                    session_ids=tuple(self.group_sessions(session_id)) if session_id else None,
                    active=self.agent_executors.active,
                    terminal_report=self._terminal_report_view,
                ))
        except Exception as exc:
            note = f"任务账本读不出来：{exc}"
            section["tasks"] = {"supported": True, "note": note, "items": []}
            section["artifacts"] = {"supported": True, "note": note, "items": []}

        section["tasks"]["executors"] = self.agent_executors.describe()
        status = getattr(self, "agent_status", None)
        if callable(status):
            try:
                injected = status()
            except Exception as exc:
                section["error"] = f"agent 状态回调失败：{exc}"
            else:
                if isinstance(injected, dict):
                    section.update(injected)
                else:
                    section["error"] = "agent 状态回调没有返回 dict，已忽略"

        # P0-3：这一轮的工具说明书（几个已知 / 几个未知 / 未知都是谁）
        try:
            catalog = self.agent_tool_catalog()
            section["tool_catalog"] = tool_catalog.summarize(catalog)
        except Exception as exc:
            section["tool_catalog"] = {"error": f"读工具说明书失败：{exc}"}

        try:
            section["ready"] = dashboard_views.readiness(
                section, getattr(getattr(self, "world", None), "agent", None), getattr(self, "tools", None)
            )
        except Exception as exc:
            section["ready"] = {
                "ok": False,
                "checks": [],
                "blockers": ["unknown"],
                "note": AGENT_READY_NOTE,
                "error": f"开工条件算不出来：{exc}",
            }

        section["delivery"] = dict(getattr(self, "_last_delivery", {}) or {})
        section["learning"] = dict(getattr(self, "_learning_cache", None) or {})
        try:
            section["plugin_forge"] = self.plugin_forge_section()
        except Exception as exc:
            section["plugin_forge"] = {"enabled": False, "drafts": 0, "note": f"读不出来：{exc}"}

        try:
            section["provider"] = dashboard_views.provider_view(
                section.get("provider"), getattr(self, "call_trace", None), getattr(self, "agent_provider_source", "")
            )
        except Exception as exc:  # 观测段自己出错，不该把整页带崩
            section["provider_error"] = f"读 Agent 模型使用情况失败：{exc}"

        return section

    async def snapshot(self, session_id: str) -> dict[str, Any]:
        state = await self.load_state(session_id, cold_start=False)
        node = self.node(state.node_id)
        zone = self.world.zone_map().get(self.world.zone_of(state.node_id))
        return {
            "session_id": session_id,
            "world_time": state.world_time,
            "tick_seconds": self.tick_seconds,
            "node_id": state.node_id,
            "node_name": node.name if node else "",
            "state": state.state,
            # 扩展想显示的状态（例如"兴奋中"）：只给编辑器看，不进群名片
            "extension_status": self.extensions.status_text(state, session_id),
            # P0-5：每个动作的用途（编辑器卡片用它打小牌；与提示词分组同一份分类器）
            "action_purposes": self.action_purposes_map(),
            "mood": state.mood,
            "day_mood": world_snapshot.day_mood_view(state, self.world.state_dynamics),
            "values": self.dynamics.values(state),
            **world_snapshot.sleep_view(
                state, self.world, delay_minutes=self.sleep_delay_minutes(state), hour=self.local_now().hour
            ),
            # 情绪两轴的派生结果：心情词、正在气头上的标记、这一轮的表达格
            "storm": bool(state.storm),
            "style": {
                "cell": state.last_style_cell,
                "say_limit": int(state.last_say_limit or 0),
            },
            "interject": dict(state.interject_stats or {}),
            "tool_breakers": self.tool_breaker_state(),
            "current_action": state.current_action,
            "current_plan": state.current_plan,
            "last_reasoning": state.last_reasoning,
            "thoughts": state.thoughts[-5:],
            # 别的插件的状态（今日穿搭、背包…）：编辑器里能看到、能手清
            "external_state": dict(getattr(state, "external_state", None) or {}),
            "unanswered_count": state.unanswered_count,
            "cooldown_until": state.cooldown_until,
            # 决策意愿，以及它换算出来的「问大模型」概率（编辑器里显示，方便调参）
            "willingness": round(reply_willingness(state), 4),
            "llm_sample_rate": round(self.decider.llm_sample_rate(state), 4),
            "recent_events": state.recent_events[-10:],
            **world_snapshot.event_view(state, self.world),
            # 群聊上下文：留档条数 + 摘要（编辑器里能看到、也能一键清空）
            **self._chat_counts(state, session_id),
            # 分会话的摘要：编辑器按会话列出来（老存档只有一份全局的）
            "chat_summary": self.chat_summary_for(state, session_id),
            "chat_summaries": [
                {
                    "session": str(key),
                    "label": "这里" if str(key) == str(session_id) else self.session_label(str(key), state),
                    "text": text,
                }
                for key, text in self.chat_summary_map(state).items()
            ],
            "chat_note": self.chat_note_for(state, session_id),
            "chat_notes": {
                str(key): str(dict(value or {}).get("text") or "")
                for key, value in dict(state.chat_notes or {}).items()
                if isinstance(value, dict)
            },
            "nickname": state.bot_current_nickname or state.bot_base_nickname,
            "zone_id": zone.id if zone is not None else "",
            "zone_name": zone.name if zone is not None else "",
            "clock_text": self._clock_text(),
            "world_elapsed_seconds": int(state.world_time * self.tick_seconds),
            "world_elapsed_text": self._duration_text(state.world_time * self.tick_seconds),
            "next_schedule": self._next_schedule(session_id),
            # 「今日记」：她今天做过的事（用户 m22628），控制台单独一块展示
            "today_journal": await self.today_journal(state, limit=20),
            # 「她问完在等回话吗」：编辑器「追问」卡直接读这一段
            "follow_up": await self.followup_section(session_id),
            "budget": self._budget(state),
            **world_snapshot.conversation_view(state, self.world.state_dynamics),
            # T12 Step 2：「她自己的打算」——当前意图（来源/强度/到什么时候）+ 最近
            # 十次选择（照做/协商/先问/只做一半/放下）+ 本周让位几次。编辑器卡片和
            # `/vw status` 都读这一份（同一份快照，不新增接口）。
            "agency": self.agency_section(state),
            **world_snapshot.pending_topics_view(state),
            "channel": self._channel_status(session_id),
            # 名片是否被锁住（编辑器里用一个按钮切换，所以要能读到当前状态）
            "nickname_locked": bool(state.bot_nickname_locked),
            "nickname_base": state.bot_base_nickname,
            # 她自己的 QQ（头像用）：先看这条会话记下的，再看群资料里取到的
            "self_id": str(
                getattr(state, "bot_qq", "")
                or self.group_roles(session_id).get("self_id")
                or ""
            ),
            # 按最近说话时间排好、只带前几个：状态页一行放得下，也不会越攒越长
            "user_presence": state.recent_active_users(8),
            "user_presence_total": len(state.user_presence),
            # 「她想找谁」：想念值 / 冷却中的冷却时间 / 今天的主动额度
            "miss": self.miss_overview(state),
            # 「想被碰一碰」：欲求值、触发线、今天还能推几次（和想念并排显示）
            "desire": self.desire_panel(state),
            # 从当前位置能直达哪里、各需要多少 tick（给编辑器和调试看）
            "travel": [
                {
                    "node_id": target,
                    "name": (
                        self.node(target).name if self.node(target) is not None else target
                    ),
                    "ticks": ticks,
                }
                for target, ticks in sorted(
                    self.world.adjacent().get(state.node_id, []),
                    key=lambda item: item[1],
                )
            ],
            # Agent 能力（B0/WP8）：只读观测段，五开关全 false 时也必须能正常序列化
            "agent": self.agent_section(session_id=session_id),
        }

    async def preview_last_reply_request(self, session_id: str) -> str:
        return dashboard_views.last_request_preview(self._prompt_snapshots, session_id)

    def _remember_prompt_snapshot(
        self,
        *,
        session_id: str,
        system_prompt: str,
        user_prompt: str,
        contexts: Any,
        batch: list[dict[str, Any]],
        chat_rows: list[dict[str, Any]],
    ) -> None:
        """留一份"这一轮真正发出去的完整请求"（内存里只留最近几条）。"""

        try:
            entries = self.reply_batch_entries(batch, chat_rows=chat_rows)
            self._prompt_snapshots.insert(
                0,
                {
                    "session_id": str(session_id),
                    "at": self._now(),
                    "system_prompt": str(system_prompt or ""),
                    "user_prompt": str(user_prompt or ""),
                    "contexts": list(contexts or []),
                    "batch_keys": [str(item.get("event_key") or "") for item in entries],
                    "batch_texts": [str(item.get("text") or "") for item in entries],
                },
            )
            del self._prompt_snapshots[PROMPT_SNAPSHOT_KEEP:]
        except Exception as exc:  # 调试快照绝不能影响回复本身
            self._log("debug", f"请求快照没留住：{exc}")

    async def overview(self) -> list[dict[str, Any]]:
        """所有启用会话的简要状态：编辑器地图页一次看全"谁在哪"。"""

        result: list[dict[str, Any]] = []
        for session_id in self.enabled_session_ids():
            try:
                state = await self.load_state(session_id, cold_start=False)
            except Exception:
                continue
            node = self.node(state.node_id)
            result.append(
                {
                    "session_id": session_id,
                    "node_id": state.node_id,
                    "node_name": node.name if node is not None else state.node_id,
                    "state": state.state,
                    "mood": state.mood,
                    "world_time": state.world_time,
                }
            )
        return result

    async def preview_autonomous_prompt(self, session_id: str, persona_id: str = "") -> str:
        """预览接管模式会发给 LLM 的 system prompt（只读）。"""

        state = await self.load_state(session_id, cold_start=False)
        node = self.node(state.node_id)
        _cell, say_limit, style_text = self.style_for(state, session_id)
        text = self.prompts.build_autonomous_system_prompt(
            persona_text=await self._persona_text(session_id),
            state=state,
            node=node,
            available_tools=self.available_tools(),
            memories=self.memory.recall(
                session_id=session_id,
                persona_id=persona_id,
                node_id=state.node_id,
                limit=self.world.limits.max_think_memory,
            ),
            engagement_hint=self.engagement.hint(state),
            max_messages=say_limit,
            # 预览和实跑必须同源：窗口也用 session_id 这个目标会话取
            recent_chat=self.chat_window(state, session_id),
            reasoning=True,
            style_block=style_text,
            # 预览要和实跑一致：自主提示词里也要有"你能说话的地方"
            session_directory=self.session_directory(state),
            current_session=session_id,
            session_labels=self.session_labels(state),
            # 配额用完的动作，实跑时不会出现在提示词里，预览也不该出现
            hidden_actions=self.exhausted_actions(state),
            # 预览要和实跑**同源**（复核方案 §10.11 / DBG01）：表情包与 Agent 这两段
            # 以前预览里根本没传，"预览看着没有"并不代表实跑也没有。空集 = 总开关关着
            # 或这一轮一个都没放出来，与实跑逐字节一致。
            meme_actions=self._meme_prompt_action_ids(self.exhausted_actions(state)),
            agent_actions=self._agent_prompt_action_ids(self.exhausted_actions(state)),
            profile_text=self.profile_block(state),
            # 声音样例也要一致：预览里看不到，用户就没法确认挑中的那几句到底进没进
            samples=self.voice_sample_lines(state, session_id, preview=True),
            # 预览要跟实跑一致：扩展声明的输出字段原样带上
            json_fields=self.extensions.json_fields(),
            # 预览要跟实跑一致：实跑会带上「好奇心」那一段，这里也要带
            extra_notes=[
                note for note in [self.extra_reminders(state, autonomy=True)] if note
            ],
            **await self.runtime_notes(
                session_id,
                situation=self._skill_situation(state),
                path="preview",
            ),
        )
        # 预览要和实跑一致：实跑会带上扩展的注入层（engine 里的自主计划那条路），
        # 以前这里漏了，调试页看"自主提示词"就像没装扩展一样
        layer = self._extension_prompt(state, session_id)
        return f"{text}\n\n{EXTENSION_LAYER_HEADING}\n{layer}" if layer else text

    async def preview_voice_samples(self, session_id: str) -> list[dict[str, Any]]:
        """调试页用：**这一轮会抽到哪几条声音样例**。

        提示词两万字，样例排在第 2 段，不点出来基本找不着——顺手连"为什么是这几条"
        （各自的场景标签）一起给。
        """

        try:
            state = await self.load_state(session_id, cold_start=False)
        except Exception:
            return []
        picked = self.voice_sample_lines(state, session_id, preview=True)
        labels = {
            key: str(label).split("：")[0] for key, label in self.prompts.VOICE_SCENES
        }
        return [
            {
                "text": str(item.get("text") or ""),
                "scene": str(item.get("scene") or ""),
                "scene_label": labels.get(str(item.get("scene") or ""), "") or "不限",
                "move": str(item.get("move") or ""),
            }
            for item in picked
        ]

    async def preview_state_slots(self, session_id: str) -> list[dict[str, Any]]:
        """调试页用：她当前的状态槽，以及每一条会不会写进提示词。

        过期的那几条**不会**进提示词，调试页要能说清这件事，
        不然只会看到"状态槽里明明有，提示词里却没有"。
        """

        state = await self.load_state(session_id, cold_start=False)
        now = self._now()
        slots: list[dict[str, Any]] = []
        for slot, info in dict(getattr(state, "external_state", None) or {}).items():
            if not isinstance(info, dict):
                continue
            try:
                expires = float(info.get("expires_at") or 0.0)
            except (TypeError, ValueError):
                expires = 0.0
            raw = str(info.get("text") or "")
            if serial_state.is_serial_json(raw):
                # 连载槽存的是 JSON（VW-T19）：面板是给人看的，按"看到第几集"说，
                # 别把 {"kind":"serial",...} 原样摊在这儿被当成数据错误。
                block = serial_state.render(serial_state.load(raw))
                if block:
                    raw = " ".join(block.split("\n"))
            slots.append(
                {
                    "slot": str(slot),
                    "label": str(info.get("label") or slot),
                    "text": raw,
                    "at": float(info.get("at") or 0.0),
                    "expired": bool(expires and now > expires),
                }
            )
        return slots

    async def _event_marker(self, state: WorldState) -> int:
        """本轮的起点事件 id。

        第一次用到（插件刚启动 / 刚重载）时要从库里取当前最大 id——不能默认 0，
        否则「把新事件发到群里」会把历史上最后 50 条日志当成新事件重放一遍，
        变成每个 tick 往群里刷一串老消息。
        """

        known = self._event_ids.get(state.session_id)
        if known is not None:
            return int(known)
        latest = 0
        try:
            rows = await self.db.call(
                "query_events", session_id=state.session_id, limit=1
            )
            if rows:
                latest = int(rows[0].get("id") or 0)
        except Exception:
            latest = 0
        self._event_ids[state.session_id] = latest
        return latest

    def echo_types(self) -> set[str]:
        """「调试输出」勾选的事件类型（只认认识的 key，空集合 = 关闭）。"""

        return set(self.echo_modes())

    def echo_modes(self) -> dict[str, str]:
        """每个类型各自的显示方式：``full`` / ``compact``（``off`` 的不列出来）。"""

        # 扩展注册的类型也算数：「调试输出」勾了它，就照它的方式发到群里
        known = set(ECHO_EVENT_TYPES) | self.extensions.debug_event_types()
        modes: dict[str, str] = {}
        for name, mode in dict(getattr(self.world, "echo_modes", {}) or {}).items():
            key = str(name).strip()
            value = str(mode or "").strip().lower()
            if key in known and value in ("full", "compact"):
                modes[key] = value
        if modes:
            return modes
        # 兼容：还没迁移过的老配置
        legacy = {
            str(name).strip()
            for name in (self.world.echo_types or [])
            if str(name).strip() in known
        }
        fallback = "compact" if self.echo_compact() else "full"
        return {name: fallback for name in legacy}

    def _ext_echo_icon(self, event_type: str) -> str:
        """扩展注册的类型在调试输出里用什么图标。"""

        key = str(event_type or "")
        for item in self.extensions.debug_events():
            if str(item.get("type") or "") == key:
                return str(item.get("icon") or "•")
        return "•"

    def echo_compact_for(self, event_type: str) -> bool:
        """这一类调试输出是不是精简模式。"""

        return str((self.echo_modes() or {}).get(str(event_type or ""), "full")) == "compact"

    def echo_compact(self) -> bool:
        """精简模式：调试输出只发事件本身，不带参数与结果。"""

        return bool(getattr(self.world, "echo_compact", False))

    def _queue_echo(self, session_id: str, lines: list[str]) -> None:
        """回复路径之外的调试回显先存着，等下一次发送时一起带出去。

        （被叫醒、睡觉门禁这类事件发生在"还没决定要不要回复"之前，
        没法挂在某一轮回复的 outcome 上。）
        """

        if not lines:
            return
        self._pending_echo.setdefault(session_id, []).extend(
            line for line in lines if line
        )

    def take_pending_echo(self, session_id: str) -> list[str]:
        """取走并清空攒下的回显（发送方负责带到群里）。"""

        return self._pending_echo.pop(session_id, [])

    async def _send_debug_live(self, session_id: str, message: str) -> bool:
        """把一条调试行立刻发到群里（发送失败冷却、分段逻辑都在 messenger 里）。"""

        text = str(message or "").strip()
        if self.debug_sink is None or not text:
            return False
        try:
            return bool(await self.debug_sink(session_id, text))
        except Exception as exc:
            self._log("debug", f"调试回显发送失败：{exc}")
            return False

    def _echo_debounced(
        self, session_id: str, event_type: str, payload: dict[str, Any]
    ) -> bool:
        """同一工具的连续调用要不要吞掉：一串并行查询只留第一条。"""

        if event_type not in _DEBUG_ECHO_TYPES:
            return False
        tool = str(payload.get("tool") or payload.get("command") or "")
        if not tool:
            return False
        key = (session_id, event_type, tool)
        now = time.monotonic()
        last = self._echo_debounce.get(key, 0.0)
        self._echo_debounce[key] = now
        if len(self._echo_debounce) > 200:
            self._echo_debounce.clear()
            self._echo_debounce[key] = now
        return bool(last and (now - last) < DEBUG_ECHO_DEBOUNCE_SECONDS)

    async def _echo_events_since(
        self, state: WorldState, outcome: TickOutcome | None, marker: int
    ) -> None:
        """把这一轮新产生的事件渲染成消息（只处理「调试输出」里勾选了的类型）。"""

        if outcome is None:
            return
        enabled = self.echo_types()
        if not enabled:
            return
        try:
            events = await self.db.call(
                "query_events", session_id=state.session_id, limit=50
            )
        except Exception:
            return
        fresh = [item for item in events if int(item.get("id") or 0) > marker]
        # 处理过就把游标推到最后一条：不然这一批会在下一个 tick 再发一遍
        # （tick 没有新事件时游标不会自己前进，这就是"同一句话一直刷"的来源）。
        self._event_ids[state.session_id] = max(
            [marker] + [int(item.get("id") or 0) for item in events]
        )
        # query_events 是新到旧；一次 tick 里最多回显最新的这么多条，
        # 再按时间正序发出去（连锁动作多的时候不要把群刷了）
        modes = self.echo_modes()
        if not modes:
            return
        # 有些事件在发生的当下就已经插好位置了（见 ``_log_event`` 的 ``outcome`` 参数），
        # 这里再发一遍就会重复——跳过它们，剩下的才补在这一轮末尾。
        already = set(getattr(outcome, "echoed_event_ids", ()) or ())
        already |= set(self._echoed_ids.get(state.session_id, ()) or ())
        for item in reversed(fresh[:12]):
            if int(item.get("id") or 0) in already:
                continue
            kind = str(item.get("event_type") or "")
            detail = item.get("detail")
            if not isinstance(detail, dict):
                detail = {}
            if not _echo_payload(kind, detail, enabled):
                continue
            mode = modes.get(kind)
            if not mode:
                continue
            if kind in DEBUG_ONLY_ECHO_TYPES and mode == "compact":
                continue
            try:
                line = render_event(
                    item,
                    self.world,
                    compact=mode == "compact",
                    ext_render=self.extensions.debug_event_text,
                )
            except Exception:
                continue
            if line:
                icon = ECHO_EVENT_TYPES.get(kind) or self._ext_echo_icon(kind)
                outcome.add_debug(f"{icon} {line}".strip())

    def _log(self, level: str, message: str) -> None:
        if self.logger is None:
            return
        if level == "debug" and not self.debug:
            return
        method = getattr(self.logger, level, None)
        if callable(method):
            method(f"[virtual_world] {message}")

    def _log_throttled(self, level: str, key: str, message: str, *, window: float = 300.0) -> None:
        """同一个 ``key`` 每 ``window`` 秒最多记一次（清单 §2.3 要求的限频日志）。

        每轮都会失败的路径（比如许可读不出来）不该把日志刷满：**留一条**
        就够定位了，而"每一轮都看得见"反而让人分不清是哪天开始的。
        """

        now = self._now()
        last = self._log_once_at.get(str(key), 0.0)
        if now - last < float(window):
            return
        self._log_once_at[str(key)] = now
        self._log(level, message)
