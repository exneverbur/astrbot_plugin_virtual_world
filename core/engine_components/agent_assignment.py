"""Agent 委托接收、简报构建与任务派发。"""

from __future__ import annotations

from .. import agent_queue

import asyncio
import json
from pathlib import Path
from typing import Any, Callable, Mapping
from .. import agent_artifacts as agent_files
from .. import agent_tasks as agent_ledger
from ..agent_local_cli import LOCAL_EXECUTORS
from ..agent_dispatch import claim_commission, goal_key, is_chat_origin, mark_origin, origin_request
from .. import task_bridge
from .. import agent_supervision as supervision
from .. import agent_tools as agent_policy
from ..defaults import DEFAULT_AGENT_TASKS_PER_HOUR
from ..json_actions import PlannedAction
from ..state import WorldState
from ._base import TickOutcome
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


_Report = Callable[..., Awaitable[None]]


async def _resume_request(
    self: ActionAgentSubsystem, outcome: TickOutcome, action: PlannedAction, *,
    session_id: str, params: dict[str, Any], parent_task_id: str, report: _Report,
) -> None:
    actor = str(getattr(outcome, 'requester_user', '') or '')
    if actor and not self.agent_executors.permits('owner' if self.is_owner(actor) else 'member', actor, session_id):
        return
    resume_id = str(params.get("resume_task_id") or "").strip()
    if not resume_id or parent_task_id:
        await report(False, "恢复任务须指定原任务号，不能同时指定来源任务。", speak=True)
        return
    original = await self.db.call('get_agent_task', resume_id)
    if actor and not self.is_owner(actor) and agent_ledger.checkpoint_of(original).get('requested_by') != actor:
        return
    resumed = await self.resume_agent_task(session_id, resume_id, ready_only=True)
    if not resumed.get("ok"):
        await report(False, str(resumed.get("reason") or "这条任务未恢复。"), speak=True, tid=resume_id)
        return
    task = resumed["task"]
    setattr(action, "_commitment_created", {"goal": task["goal"], "task_id": resume_id})


async def _can_dispatch(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome, *,
    session_id: str, source_id: str, requester: str, goal: str, eff_autonomous: bool,
    chain_round: int, started: float, report: _Report,
) -> bool:
    """拦截宿主重放并按世界日核算主动额度；这里只检查，不预扣。"""
    if source_id or (eff_autonomous and not getattr(outcome, "agent_review_active", False)):
        try:
            recent = await self.db.call("list_agent_tasks", session_id=session_id, limit=200)
        except Exception:
            await report(False, "暂时无法核对已有任务，本轮未派单。", speak=not eff_autonomous)
            return False
        key = goal_key(goal)
        for prior in recent or []:
            if prior.get("session_id") != session_id:
                continue
            checkpoint = agent_ledger.checkpoint_of(prior)
            replay = bool(source_id and checkpoint.get("dispatch_source_id") == source_id
                          and str(checkpoint.get("requested_by") or "") == requester)
            # Without a new user request, don't open a new root even after failure.
            # Explicit resumption above is the only way to continue a resumable task.
            unsolicited = eff_autonomous and goal_key(str(prior.get("goal") or "")) == key
            if replay or unsolicited:
                await report(False, "已有相同目标的任务，未重复派单。", speak=False,
                             tid=str(prior.get("task_id") or ""))
                return False
    if eff_autonomous and chain_round == 1:
        daily_limit = max(0, int(self._agent_number("proactive_tasks_per_day", 3, int) or 0))
        day_key = self.world_day_key(started)
        if str(getattr(state, "proactive_agent_day", "") or "") != day_key:
            state.proactive_agent_day = day_key
            state.proactive_agent_count = 0
        if daily_limit <= 0 or int(getattr(state, "proactive_agent_count", 0) or 0) >= daily_limit:
            await report(
                False,
                f"今天自己主动开的任务已经到上限了（{int(getattr(state, 'proactive_agent_count', 0) or 0)}/{daily_limit} 次），明天再折腾吧。",
            )
            return False
    return True


async def _dispatch_scope(
    self: ActionAgentSubsystem, outcome: TickOutcome, *, session_id: str, requester: str,
    parent_row: Mapping[str, Any] | None, params: dict[str, Any], eff_autonomous: bool, report: _Report,
) -> tuple[Mapping[str, str], str, str, bool] | None:
    """返工沿用原执行器，并取当前策略和原任务授权的交集。"""
    allowed = self.agent_allowed_tools()
    registry = self.agent_executors
    rework = bool(parent_row and getattr(outcome, 'agent_review_active', False))
    previous = agent_ledger.checkpoint_of(parent_row) if rework else None
    autonomous_origin = previous.get('autonomous', False) if rework else eff_autonomous
    role = 'self' if autonomous_origin else 'owner' if self.is_owner(requester) else 'member'
    if not registry.permits(role, requester, session_id):
        await report(False, '当前发起人不在允许使用任务的范围内，未执行。')
        return
    preference = params.get('executor') if isinstance(params.get('executor'), str) else ''
    executor_id = agent_ledger.executor_id_of(parent_row) if rework else registry.select(role, preference)
    permission = registry.permission(role, previous)
    if executor_id in LOCAL_EXECUTORS:
        if not self.owner_user_id() or not registry.available(executor_id):
            await report(False, '本地执行器不可用或未设置主人账号，未派单。')
            return
        if permission == 'danger-full-access' and not registry.full_permits(session_id, requester):
            await report(False, '当前平台或主人账号与完全访问授权不符，未启动本地任务。')
            return
        if not registry.legacy:
            allowed = registry.local_tools(executor_id, role, previous)
        elif agent_policy.TIER_CODE not in allowed.values():
            await report(False, '旧配置未允许本地执行，请先保存执行器权限。')
            return
    if rework:
        if not registry.authorized(parent_row, self.owner_user_id()):
            return
        allowed = agent_ledger.scoped_tools(parent_row, allowed)
    return allowed, executor_id, permission, autonomous_origin


async def _retry_candidates(self, session_id, requester):
    """只提供同一发起人在原窗口的近期失败委托，不读取旧产物、执行会话或审批答复。"""
    if not requester:
        return []
    now = self._now()
    rows = await self.db.call('list_agent_tasks', session_id=session_id, limit=32)
    candidates, seen = [], set()
    for row in rows or []:
        cp = agent_ledger.checkpoint_of(row)
        if (row.get('session_id') != session_id or cp.get('requested_by') != requester
                or cp.get('autonomous') or cp.get('plan') or not cp.get('criteria')
                or not 0 <= now - float(row.get('updated_at') or 0) <= 86400):
            continue
        key = cp.get('retry_root') or cp.get('chain_root_id') or row['task_id']
        if key in seen:
            continue
        seen.add(key)
        if (row.get('status') not in (agent_ledger.TASK_FAILED, agent_ledger.TASK_BUDGET_EXHAUSTED)
                or row.get('error') in ('owner_declined', 'extension_declined', 'owner_approval_expired',
                                        agent_ledger.REASON_WAIT_EXPIRED)):
            continue
        candidates.append(row)
        if len(candidates) == 4:
            break
    return candidates


def _retry_view(row):
    cp = agent_ledger.checkpoint_of(row)
    return dict(request=agent_files.sample_text(cp['criteria'], 2000), goal=(cp.get('commission') or row['goal'])[:400],
                files=cp.get('outputs', []), policy=cp.get('delivery_policy', 'legacy'),
                send_files=cp.get('send_files', []))


def _retry_contract(answer, row, request):
    # Only the selected row supplies the contract. No session, tools, approval or files are copied.
    cp = agent_ledger.checkpoint_of(row)
    merged = dict(answer)
    if answer.get('replace_files') is not True and cp.get('outputs'):
        merged['files'] = cp['outputs']
    if answer.get('policy', 'auto') == 'auto' and not answer.get('send_files'):
        merged['policy'] = cp.get('delivery_policy', 'auto')
        merged['send_files'] = cp.get('send_files', [])
        if merged['send_files']:
            merged['policy'] = 'only'
    merged.setdefault('as_file', cp.get('as_file', False))
    contract = supervision.delivery(merged)
    if contract is None:
        return None
    criteria = cp['criteria'] + '\n本次补充（冲突以此为准）：' + request
    if len(criteria) > 8000:
        return None
    contract.update(criteria=criteria, retry_of=row['task_id'],
                    retry_root=cp.get('retry_root') or cp.get('chain_root_id') or row['task_id'],
                    owner_check=cp.get('owner_check') is True)
    return contract


async def _delivery_contract(
    self: ActionAgentSubsystem, outcome: TickOutcome, *, session_id: str, requester: str, goal: str,
    parent_row: Mapping[str, Any] | None, parent_task_id: str, params: dict[str, Any], report: _Report,
    state: WorldState, autonomous: bool,
) -> dict[str, Any] | None:
    """空契约代表没有额外交付约束，None 表示不能派单。"""
    contract = {}
    request = origin_request(session_id)
    if is_chat_origin(session_id) and not autonomous and not getattr(outcome, 'agent_review_active', False):
        from .. import agent_learning
        mark_origin(session_id, 'dispatch_start')
        methods = await agent_learning.shortlist(self, session_id, goal)
        data = {'mode': 'create', 'request': request, 'goal': goal, 'constraints': self._brief_constraints(params)}
        if not request:
            data['no_text'] = True
        for flag in ('confirm', 'needs_inputs', 'split'):
            if params.get(flag) is True:
                data[flag] = True
        registry = self.agent_executors
        role = 'owner' if self.is_owner(requester) else 'member'
        data.update(executors=[r['id'] for r in registry.describe() if r['available'] and
                               registry.select(role, r['id']) == r['id']],
                    default=registry.select(role), routing=registry.routing_prompt, local_time=agent_queue.local_time(self._now()))
        from ..agent_dispatch import origin_attachments
        origin = origin_attachments(session_id, requester)
        if not request and not origin:
            # A replayed chat batch without a bound sender/window cannot authorize a new task.
            await report(False, '未能核实当前委托来源，没有新建任务。')
            return
        try:
            candidates = [] if origin and origin.revision else await _retry_candidates(self, session_id, requester)
        except Exception as exc:
            self._log('warning', f'无法核对重试来源：{type(exc).__name__}')
            await report(False, '暂时无法核对委托来源，未执行。', speak=False)
            return
        if candidates:
            data['retries'] = [_retry_view(row) for row in candidates]
        if origin and origin.revision:
            data['previous'] = origin.revision
        data['recent'] = await supervision.chat_context(self, session_id, requester, state=state)
        if methods:
            data['methods'] = [agent_learning.view(item) for item in methods]
        from .. import agent_inputs
        answer, window = await agent_inputs.decide(self, session_id, requester, 'delivery', data)
        mark_origin(session_id, 'dispatch_ready')
        intent = answer.get('intent', 'new')
        if intent == 'clarify':
            await report(False, '委托指向或交付范围待确认，未派单。', speak=False)
            question = supervision.short(answer.get('question'), 400)
            if question:
                outcome.add_speech(question)
            return
        if intent == 'retry':
            index = answer.get('index')
            if type(index) is not int or not 0 <= index < len(candidates):
                await report(False, '无法核实重试来源，未派单。', speak=not eff_autonomous)
                return
            if (answer.get('policy', 'auto') == 'auto'
                    and await self.db.call('kv_get', agent_ledger.delivery_hold_key(candidates[index]))):
                answer = {**answer, 'policy': 'withhold', 'send_files': []}
            contract = _retry_contract(answer, candidates[index], request)
            if contract is not None:
                contract['owner_check'] |= params.get('owner_check') is True
        elif intent == 'new':
            if data.get('split') and not answer.get('plan'):
                await report(False, '分工方案不完整，未改为单独执行。')
                return
            contract = supervision.delivery(answer)
            delay = answer.get('delay_seconds', 0)
            if type(delay) is not int or not 0 <= delay <= 2592000:
                contract = None
            if contract is not None and delay:
                contract['not_before'] = self._now() + delay
            if contract is not None and answer.get('plan') != [] and 'plan' in answer:
                from ..agent_plan import validate
                if parent_task_id or not validate(answer['plan'], contract['outputs'], data['executors']):
                    await report(False, '分工、执行器或交付清单不一致，未启动本组任务。')
                    return
                contract['_plan'] = answer['plan']
        else:
            contract = None
        if contract is not None:
            try:
                contract['_input_groups'] = agent_inputs.select(window,answer,contract.get('_plan'))
                if data.get('needs_inputs') and not any(contract['_input_groups']):
                    raise ValueError('missing_required_input')
                if type(answer.get('confirm', False)) is not bool:
                    raise ValueError('invalid confirmation')
                # A quote is a reference, never an approval. The semantic decision must be
                # supported by the same sender's actual prior words, or present the plan first.
                evidence = supervision.short(answer.get('approval_quote'), 160)
                needs_consent = not request and not (evidence and any(
                    item.get('speaker') == 'sender' and not item.get('quoted') and evidence in item['text']
                    for item in data['recent']))
                if (needs_consent or data.get('confirm') or answer.get('confirm')
                        or origin and origin.revision.get('force_confirm')):
                    contract['_confirm'] = supervision.short(answer.get('question'), 280) or True
            except ValueError as exc:
                self._log('warning', f'委托资料或确认字段不一致：{exc}')
                await report(False,'委托方案未通过核对，未启动任务。',speak=False)
                question = await agent_inputs.assignment_issue(self, session_id, data['recent'])
                if question:
                    outcome.add_speech(question)
                return
            if origin and origin.revision:
                old = origin.revision
                original = old.get('request', '')
                criteria = original + '\n本轮修订：' + request
                if len(criteria) > 8000:
                    await report(False, '修订内容超出委托长度限制，请重新说明完整要求。')
                    return
                contract['criteria'] = criteria
                from ..agent_proposal import inherit_limits
                inherit_limits(contract, origin.previous_tasks)
                # Changing delivery restrictions or worker scope always needs a fresh preview.
                if (any(step.get('policy') in ('withhold', 'only') or step.get('not_before')
                        for step in old['steps']) or len(old['steps']) > 1 or contract.get('_plan')):
                    contract['_confirm'] = contract.get('_confirm') or True
            contract.setdefault('criteria', request or goal)
            if methods:
                contract['recalled'] = [agent_learning.token(item) for item in methods]
                contract['methods'] = agent_learning.selections(methods, answer)
        if contract is None:
            await report(False, '没能核实原始委托的交付范围，暂不派单。', speak=not eff_autonomous)
            return
    elif parent_row and getattr(outcome, 'agent_review_active', False):
        parent_cp = agent_ledger.checkpoint_of(parent_row)
        if (parent_task_id != outcome.agent_last_task_id or parent_row.get('session_id') != session_id
                or requester != str(parent_cp.get('requested_by') or '')):
            return
        retained = ('outputs', 'criteria', 'send_requested', 'send_files', 'delivery_policy', 'as_file',
                    'plan', 'inputs', 'input_notes', 'retry_root', 'vw_answer', 'asked_count', 'owner_check', 'recalled', 'methods')
        contract = {k: parent_cp[k] for k in retained if k in parent_cp}
        changes = getattr(outcome, 'agent_review_changes', None)
        if changes:
            contract['input_notes'] = [*contract.get('input_notes', []), *changes['notes']]
            contract['inputs'] = [*contract.get('inputs', []), *changes['items']]
        contract.setdefault('criteria', parent_row.get('goal') or '')
        # 仅内部审阅可续接执行会话。用户参数中的 parent_task_id 不能授予读取历史的权限。
        if parent_cp.get('worker_session'):
            contract['worker_session'] = parent_cp['worker_session']
            contract['worker_turn'] = parent_task_id
        contract['commission'] = parent_cp.get('commission') or parent_row.get('goal') or ''
    return contract


async def _clarify_rework(
    self: ActionAgentSubsystem, outcome: TickOutcome, task: dict[str, Any], *,
    session_id: str, requester: str, contract: Mapping[str, Any],
) -> None:
    settings = self.ask_user_settings()
    count = int(contract.get('asked_count') or 0)
    if not requester or not task_bridge.should_ask(
        enabled=settings['enabled'], asked_so_far=count, max_per_task=settings['max_per_task'],
        target_session=session_id,
    ).allowed or not self.delivery_usable(session_id):
        return
    question = outcome.agent_quality['message']
    stamp = self._now()
    waiting = agent_ledger.wait_vw(task, question=question, now=stamp, ttl_seconds=self._agent_wait_ttl(),
        checkpoint={**agent_ledger.checkpoint_of(task), 'asked_count': count + 1})
    waiting['status'] = agent_ledger.TASK_WAITING_USER
    waiting['note'] = '等待发起人补充验收所需的信息。'
    saved = await self.db.call('save_agent_task', task={**waiting, '_new_dispatch': True}, now=stamp)
    if not saved:
        return
    asked = await self._ask_user_question(session_id=session_id, task=saved, question=question,
                                          asker=requester, kind='info', now=stamp)
    if not asked.get('ok'):
        await self._agent_save_task(agent_ledger.finish_task(saved, status=agent_ledger.TASK_CANCELLED,
            note='未能确认追问送达，未开始返工。', error='question_not_delivered', now=self._now()))
        return
    outcome.agent_report_delegated = True


def _output_request(outputs: list[str], parent_cp: Mapping[str, Any] | None) -> tuple[str, str]:
    if parent_cp is not None:
        return parent_cp.get("requested_format", ""), parent_cp.get("requested_text_name", "")
    single = outputs[0] if len(outputs) == 1 else ''
    requested_name = single if not single.startswith('.') and Path(single).suffix.lower() in ('.txt', '.md') else ''
    requested_format = (single if single.startswith('.') else Path(single).suffix).lstrip('.') if not requested_name else ''
    return requested_format, requested_name


async def _plan_tasks(self, outcome, task, plan, *, params, report):
    """Construct independent briefs from one validated commission, not worker-provided identities."""
    sid = task['session_id']
    origin = agent_ledger.checkpoint_of(task)
    ids = [task['task_id']] + [self._agent_new_task_id() for _ in plan[1:]]
    tasks = []
    for index, step in enumerate(plan):
        executor = step['executor']
        scope = await _dispatch_scope(self, outcome, session_id=sid, requester=origin['requested_by'],
            parent_row=None, params={'executor': executor}, eff_autonomous=False, report=report)
        if not scope:
            return []
        allowed, selected, permission, _ = scope
        if not allowed or selected != executor or not self.agent_executors.available(executor):
            raise ValueError('所选执行器或工具不可用，本组任务未启动。')
        outputs = step['files']
        internal = step.get('intermediate', False)
        subset = [name for name in origin.get('send_files', []) if name in outputs]
        policy = origin['delivery_policy']
        if internal or (policy == 'only' and not subset):
            policy, subset = 'withhold', []
        fmt, name = _output_request(outputs, None)
        goal = step['goal'].strip()
        brief = agent_ledger.brief_from(goal=goal, session_id=sid, tools=sorted(allowed),
            deliver='artifact' if outputs else 'report', constraints=agent_ledger.brief_from_row(task).constraints)
        child = agent_ledger.build_task(sid, goal, now=task['created_at'], task_id=ids[index], brief=brief)
        cp = dict(origin, executor_id=executor, chain_root_id=ids[index], outputs=outputs,
            permission=permission if executor in LOCAL_EXECUTORS else 'astrbot', requested_format=fmt,
            requested_text_name=name, delivery_policy=policy, send_files=subset,
            send_requested=bool(outputs) and policy != 'withhold',
            plan=dict(id=ids[0], title=task['goal'][:180], index=index, count=len(plan),
                      after=[ids[i] for i in step.get('after', [])], predecessors=step.get('after', []),
                      intermediate=internal))
        child['checkpoint_json'] = json.dumps(cp, ensure_ascii=False)
        tasks.append(child)
    return tasks


async def _agent_task_quota(self: ActionAgentSubsystem, session_id: str, *, now: float) -> tuple[bool, int, int]:
    """这个会话这一小时还能不能开新任务：``(能不能开, 已经开了几个, 上限)``。

    上限来自 `world.agent.tasks_per_hour`（默认 5）；``0`` = 不许开。按**会话**数
    （同组的会话算同一个她，与 `action_in_flight` 同一口径），不按全局数——
    一个群刷任务不该把另一个群的额度吃掉。
    """

    limit = int(self._agent_number("tasks_per_hour", DEFAULT_AGENT_TASKS_PER_HOUR, int) or 0)
    if limit <= 0:
        return False, 0, 0
    try:
        key = self.state_key(session_id)
        group = self.group_of(key)
        members = {session_id, key, *(group.sessions if group else ())}
        rows = []
        for member in members:
            if member and self.state_key(member) == key:
                rows.extend(await self.db.call("list_agent_tasks", session_id=member, limit=200))
    except Exception as exc:
        self._log("debug", f"任务账本读不出来，这一小时按不许开处理：{exc}")
        return False, 0, limit
    since = float(now) - 3600.0
    used = len([row for row in (rows or []) if float(row.get("created_at") or 0.0) > since])
    reflection = await self.db.call('kv_get', 'reflection:last:' + self.scope_id(session_id)) or {}
    if float(reflection.get('at') or 0) > since:
        used += 1
    return used < limit, used, limit


def _agent_new_task_id(self: ActionAgentSubsystem) -> str:
    """任务号：``task_<毫秒>_<序号>``（与 `ToolResult.task_id` 同一个域）。"""

    self._agent_task_seq = int(getattr(self, "_agent_task_seq", 0)) + 1
    return agent_ledger.new_task_id(int(self._now() * 1000), self._agent_task_seq)


def _brief_deliver_for(self: ActionAgentSubsystem, params: Mapping[str, Any]) -> str:
    """从动作参数猜交付形态（只认明确写出来的；猜不到就回报结论）。"""

    wanted = str(params.get("deliver") or "").strip().lower()
    if wanted in agent_ledger.DELIVER_KINDS:
        return wanted
    if str(params.get("file") or params.get("artifact") or "").strip():
        return "artifact"
    if str(params.get("question") or "").strip():
        return "answer"
    return "report"


def _brief_constraints(self: ActionAgentSubsystem, params: Mapping[str, Any]) -> list[str]:
    """硬约束：只收执行器真的会看的几条（时间、地点、不许发出去）。"""

    rows: list[str] = []
    seconds = params.get("max_seconds") or params.get("timeout_seconds")
    try:
        if seconds:
            rows.append(f"最多花 {int(float(seconds))} 秒")
    except (TypeError, ValueError):
        pass
    place = str(params.get("node") or params.get("place") or "").strip()
    if place:
        rows.append(f"只能在她现在这一处（{place}）做")
    if params.get("no_send") or params.get("draft_only"):
        rows.append("只把成果准备好，不要发出去")
    return rows


def _brief_experiences(self: ActionAgentSubsystem, params: Mapping[str, Any]) -> list[str]:
    """可借鉴的经验 id（P3 才有内容；现在只认显式传入的）。"""

    raw = params.get("experiences") or params.get("experience_ids") or ()
    if isinstance(raw, str):
        raw = [item for item in raw.split(",") if item.strip()]
    return [str(item).strip() for item in raw if str(item or "").strip()][:6]


async def _parent_task_context(
    self: ActionAgentSubsystem, parent_task_id: str, *, session_id: str
) -> tuple[dict[str, Any] | None, str]:
    """只读取当前会话内可见的来源任务和产物。"""

    pid = str(parent_task_id or "").strip()
    if not pid or not session_id:
        return None, ""
    try:
        row = await self.db.call("get_agent_task", pid)
    except Exception:
        return None, ""
    if not row or str(row.get("session_id") or "") != session_id:
        return None, ""
    parent = dict(row)
    if agent_ledger.checkpoint_of(parent).get('worker_session'):
        # 真实执行器由会话本身提供上下文，避免读一遍旧稿又塞入新提示。
        return parent, ''
    parts: list[str] = []
    note = " ".join(str(parent.get("note") or "").split())
    if note:
        parts.append(f"上一轮结论：{note[:300]}")
    try:
        artifacts = await self.db.call("list_agent_artifacts", task_id=pid, session_id=session_id, limit=4) or []
    except Exception:
        artifacts = []
    for item in artifacts:
        name = str(item.get("name") or "")
        aid = str(item.get("artifact_id") or "")
        line = f"已有产物：{name}（{aid}）"
        preview = await asyncio.to_thread(self._read_artifact_preview, item, max_chars=450)
        if preview:
            line += f"\n内容摘录：\n{preview}"
        parts.append(line)
    return parent, "\n".join(parts)[:1100]


def _read_artifact_preview(
    self: ActionAgentSubsystem, item: Mapping[str, Any], *, max_chars: int = 1000
) -> str:
    return agent_files.read_preview(item, max_chars=max_chars)


async def _run_agent_task(
    self: ActionAgentSubsystem,
    state: WorldState,
    outcome: TickOutcome,
    action: PlannedAction,
    *,
    depth: int | None = None,
    autonomous: bool | None = None,
) -> None:
    """内置动作「这件事你自己动手做」（B3，方案 §2 + 多轮甲方审阅协作）。"""

    eff_depth = int(getattr(outcome, "_agent_depth", 0) or 0) if depth is None else int(depth or 0)
    eff_autonomous = (
        bool(getattr(outcome, "_agent_autonomous", False))
        if autonomous is None
        else bool(autonomous)
    )
    # 世界可以共用，任务、工具工作区和交付授权只属于实际发起会话。
    session_id = str(outcome.session_id or state.session_id)
    if self.state_key(session_id) != self.state_key(state.session_id):
        raise ValueError("任务会话与世界不匹配")
    params = dict(action.params or {})
    goal = " ".join(
        str(
            params.get("goal")
            or params.get("intent")
            or action.intent
            or action.content
            or ""
        ).split()
    )
    started = float(self._now())
    task_id = self._agent_new_task_id()
    max_followups = max(0, int(self._agent_number("max_followup_rounds", 2, int) or 0))
    max_rounds = 1 + max_followups
    parent_task_id = str(params.get("parent_task_id") or "").strip()
    parent_row = None
    chain_root_id = task_id
    chain_round = 1
    if parent_task_id:
        parent_row, prev_summary = await self._parent_task_context(parent_task_id, session_id=session_id)
        if parent_row and not outcome.agent_review_active and is_chat_origin(session_id):
            source = agent_ledger.checkpoint_of(parent_row)
            if (not outcome.requester_user or source.get('requested_by') != outcome.requester_user
                    or source.get('plan', {}).get('intermediate')):
                parent_row = None
            elif parent_row['status'] != agent_ledger.TASK_SUCCEEDED:
                # A model-supplied parent ID cannot pick a retry or carry a previous attempt's context.
                parent_task_id, parent_row, prev_summary = '', None, ''
        if parent_row:
            pcp = agent_ledger.checkpoint_of(parent_row)
            chain_root_id = str(pcp.get("chain_root_id") or parent_task_id)
            chain_round = max(1, int(pcp.get("chain_round") or 1)) + 1
        elif parent_task_id:
            chain_round = 2
    elif getattr(outcome, "agent_review_active", False) and int(getattr(outcome, "agent_chain_round", 0) or 0) > 0:
        parent_task_id = str(getattr(outcome, "agent_last_task_id", "") or "").strip()
        chain_root_id = str(getattr(outcome, "agent_chain_root_id", "") or parent_task_id or task_id)
        chain_round = int(getattr(outcome, "agent_chain_round", 1) or 1) + 1
        parent_row, prev_summary = await self._parent_task_context(parent_task_id, session_id=session_id)
    else:
        prev_summary = ""

    async def report(
        ok: bool,
        summary: str,
        *,
        speak: bool = True,
        tid: str = "",
        task_row: dict[str, Any] | None = None,
    ) -> None:
        await self._agent_receipt(
            state,
            outcome,
            task_id=str(tid or task_id),
            ok=ok,
            summary=summary,
            params=params,
            started=started,
        )
        if speak:
            await self._agent_tell_result(
                state,
                outcome,
                ok=ok,
                summary=summary,
                started=started,
                task=task_row,
                chain_round=chain_round,
                max_rounds=max_rounds,
                depth=eff_depth,
            )

    if not self.agent_action_enabled():
        await report(
            False,
            "干不了：自主能力现在关着（要开就在世界编辑器的 Agent 页开）。",
        )
        return
    if "resume_task_id" in params:
        await _resume_request(
            self, outcome, action, session_id=session_id, params=params, parent_task_id=parent_task_id, report=report,
        )
        return
    if not goal:
        await report(
            False,
            "干不了：你没说清要做什么（params.goal 写一句你想做成什么）。",
        )
        return
    if parent_task_id and not parent_row:
        await report(False, "干不了：当前会话找不到指定的来源任务，未创建新任务。")
        return
    if chain_round > max_rounds:
        await report(
            False,
            f"这件事的追派协作轮次已达上限（{max_rounds}/{max_rounds} 轮），不再继续追派，请按现有成果收尾。",
        )
        return
    # A transport replay is identified by the host input, never by a model-supplied ID.
    reply = getattr(outcome, "topic_delivery", None)
    source_id = str(getattr(reply, "topic_request_event_id", "") or "") if not eff_autonomous else ""
    requester = str(getattr(outcome, "requester_user", "") or "")
    if not await _can_dispatch(
        self, state, outcome, session_id=session_id, source_id=source_id, requester=requester,
        goal=goal, eff_autonomous=eff_autonomous, chain_round=chain_round, started=started, report=report,
    ):
        return
    if not eff_autonomous and not claim_commission(session_id):
        await report(False, '本轮已受理委托，不重复派单。', speak=False)
        return
    scope = await _dispatch_scope(
        self, outcome, session_id=session_id, requester=requester, parent_row=parent_row,
        params=params, eff_autonomous=eff_autonomous, report=report,
    )
    if scope is None:
        return
    allowed, executor_id, permission, autonomous_origin = scope
    contract = await _delivery_contract(
        self, outcome, session_id=session_id, requester=requester, goal=goal, parent_row=parent_row,
        parent_task_id=parent_task_id, params=params, report=report, state=state, autonomous=autonomous_origin,
    )
    if contract is None:
        return
    prior_constraints = contract.pop('_prior_constraints', [])
    if contract.get('retry_of'):
        prior = await self.db.call('get_agent_task', contract['retry_of'])
        prior_cp = agent_ledger.checkpoint_of(prior)
        if (not prior or prior.get('session_id') != session_id or prior_cp.get('requested_by') != requester
                or agent_ledger.executor_id_of(prior) != executor_id):
            await report(False, '重试来源或执行器不一致，请重新明确委托。')
            return
        if executor_id in LOCAL_EXECUTORS:
            role = 'owner' if self.is_owner(requester) else 'member'
            permission = self.agent_executors.permission(role, prior_cp)
            if not self.agent_executors.legacy:
                allowed = self.agent_executors.local_tools(executor_id, role, prior_cp)
        allowed = agent_ledger.scoped_tools(prior, allowed)
        prior_constraints = list(getattr(agent_ledger.brief_from_row(prior), 'constraints', ()))
        original = prior_cp.get('commission') or prior['goal']
        goal = f'原委托：{original}。本轮要求（以本轮变更为准）：{goal}'
        parent_task_id, parent_row, prev_summary = '', None, ''
        chain_root_id, chain_round = task_id, 1
    confirm = contract.pop('_confirm', False)
    input_groups = contract.pop('_input_groups', [])
    plan = contract.pop('_plan', None)
    outputs = contract.get('outputs', [])
    previous = agent_ledger.checkpoint_of(parent_row) if parent_row and getattr(outcome, "agent_review_active", False) else None
    if contract.get('worker_session'):
        prev_summary = ''
    requested_format, requested_name = _output_request(outputs, previous)
    brief = agent_ledger.brief_from(
        goal=goal,
        deliver="artifact" if (outputs or requested_format or requested_name) else params.get("deliver") or self._brief_deliver_for(params),
        constraints=list(dict.fromkeys([*prior_constraints, *self._brief_constraints(params)])),
        tools=sorted(str(name) for name in (allowed or {})),
        experiences=(),  # Never trust model-provided experience identifiers.
        session_id=session_id,
        parent_task_id=parent_task_id,
        previous_summary=prev_summary,
    )
    briefs = getattr(self, "_active_briefs", None)
    if briefs is None:
        briefs = self._active_briefs = {}
    briefs[task_id] = brief
    self._active_brief = brief
    if not allowed:
        briefs.pop(task_id, None)
        await report(
            False,
            "干不了：现在一个能用的工具都没有（四个能力开关全是关的，"
            "或者宿主里没有这类工具）。",
        )
        return
    task = agent_ledger.build_task(
        session_id, goal, now=started, task_id=task_id, brief=brief
    )
    task["checkpoint_json"] = json.dumps(
        {
            "executor_id": executor_id,
            "scheduled": True,
            "autonomous": bool(autonomous_origin),
            "permission": permission if executor_id in LOCAL_EXECUTORS else 'astrbot',
            "requested_format": requested_format,
            "requested_text_name": requested_name,
            "chain_root_id": chain_root_id,
            "chain_round": chain_round,
            "parent_task_id": parent_task_id,
            "previous_summary": prev_summary,
            "requested_by": requester,
            "dispatch_source_id": source_id,
            'owner_check': params.get('owner_check') is True,
            'send_requested': False,
            **contract,
        },
        ensure_ascii=False,
    )
    task["requested_by"] = str(getattr(outcome, "requester_user", "") or "")
    if (parent_row and outcome.agent_review_active and parent_task_id == outcome.agent_report_id
            and outcome.agent_quality.get('decision') == 'clarify'):
        briefs.pop(task_id, None)
        await _clarify_rework(self, outcome, task, session_id=session_id, requester=requester, contract=contract)
        return
    try:
        tasks = [task]
        if plan:
            tasks = await _plan_tasks(self, outcome, task, plan, params=params, report=report)
            briefs.pop(task_id, None)
            if not tasks:
                return
        from ..agent_dispatch import origin_attachments
        win = origin_attachments(session_id, requester)
        if win and win.revision:
            from ..agent_proposal import verify_scope
            if verify_scope(win, tasks, input_groups):
                confirm = confirm or True
        if any(input_groups) or confirm:
            from .. import agent_inputs, download_consent
            cause = ''
            mark_origin(session_id, 'inputs_start')
            try:
                if not win:
                    raise ValueError('missing origin')
                groups = await download_consent.prepare(self, win, input_groups, tasks, confirm=confirm)
            except Exception as exc:
                cause = str(exc) if type(exc) is ValueError and str(exc) in {
                    'invalid task set', 'invalid source', 'over batch limit', 'no confirmation',
                    'source unavailable', 'not an image', 'size mismatch', 'invalid selection',
                } else type(exc).__name__
                self._log('warning', f'委托取件失败：{cause}，候选 {len(win.refs) if win else 0}，'
                          f'各步选用 {[len(g) for g in input_groups]}')
                groups = None
            mark_origin(session_id, 'inputs_ready')
            if groups is None:
                briefs.pop(task_id,None)
                await report(False, '等待核对委托或资料，未派单。', speak=False)
                if win and win.pending:
                    question = win.pending.question
                elif cause == 'no confirmation' or not any(input_groups):
                    question = await supervision.notice(self, session_id, fact='本次方案未能确认，尚未提交，不要求重发资料。')
                elif cause in ('FileNotFoundError', 'PermissionError', 'OSError'):
                    question = await supervision.notice(self, session_id, fact='本机暂时无法读写资料，任务未启动。不是对方漏发附件，不要求重新上传。')
                else:
                    question = await agent_inputs.issue(self, session_id)
                if question:
                    outcome.add_speech(question)
                return
            download_consent.attach(tasks,groups)
            self._log('debug', f'委托取件已核实：候选 {len(win.refs)}，各步交接 {[len(g) for g in groups]}')
        await agent_queue.enqueue(self, tasks, started)
    except ValueError as exc:
        briefs.pop(task_id, None)
        await report(False, str(exc))
        return
    except Exception as exc:
        briefs.pop(task_id, None)
        self._log('warning', f'Agent 任务入队失败：{exc}')
        await report(False, '这件事没能入队，尚未开始执行。', speak=not eff_autonomous)
        return
    if eff_autonomous and chain_round == 1:
        state.proactive_agent_count = int(getattr(state, 'proactive_agent_count', 0) or 0) + 1
    await agent_queue.pump(self, initial=(task_id, params, eff_depth))
    if not eff_autonomous:
        from dataclasses import replace as _replace_dc
        exec_labels = {"astrbot": "AstrBot", "codex": "Codex", "dsh": "DSH", "agy": "Antigravity"}
        exec_names = list(dict.fromkeys(
            exec_labels.get(agent_ledger.executor_id_of(t), agent_ledger.executor_id_of(t))
            for t in tasks if agent_ledger.executor_id_of(t)
        ))
        if exec_names:
            exec_text = "、".join(exec_names)
            combined = " ".join(str(m or "") for m in outcome.messages).lower()
            if not any(n.lower() in combined for n in exec_names):
                try:
                    if outcome.messages:
                        orig_last = str(outcome.messages[-1] or "").strip()
                        natural = await supervision.notice(
                            self,
                            session_id,
                            fact=(
                                f"你原本准备说：「{orig_last}」。这件事已经实际交给 {exec_text} 去处理了。"
                                f"请完全按你自己的口吻自然改写这一句，顺口提一下交给了 {exec_text}，"
                                "保持短句、口语化，不要用括号标注，不要像客服或系统通知。"
                            ),
                        )
                        if natural:
                            outcome.messages[-1] = natural
                            bindings = outcome.pending_speech_bindings.get(session_id) or []
                            if bindings and bindings[-1] is not None:
                                old_b = bindings[-1]
                                new_b = _replace_dc(old_b, text=natural)
                                bindings[-1] = new_b
                                for idx, seg in enumerate(outcome.generated_speech):
                                    if seg is old_b:
                                        outcome.generated_speech[idx] = new_b
                                        break
                    else:
                        natural = await supervision.notice(
                            self,
                            session_id,
                            fact=(
                                f"你已经接下「{goal[:80]}」并交给 {exec_text} 开始处理了。"
                                f"请完全用你自己的口吻自然跟对方说一句已经安排上了，顺口提一句交给了 {exec_text}，"
                                "不要像系统提示或客服，也不要承诺已经做完。"
                            ),
                        )
                        if natural:
                            outcome.add_speech(natural)
                except Exception:
                    pass
    if parent_task_id and parent_task_id == getattr(outcome, 'agent_report_id', ''):
        outcome.agent_report_delegated = True
    setattr(action, "_commitment_created", {"goal": goal, "task_id": task_id})
