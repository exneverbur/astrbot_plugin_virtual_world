"""Agent 后台任务调度、恢复与维护。"""

from __future__ import annotations

from .. import agent_queue

import asyncio
import contextlib
import json
from dataclasses import replace
from typing import Any, Mapping
from .. import agent_artifacts as agent_files
from .. import agent_tasks as agent_ledger
from ..agent_local_cli import LOCAL_EXECUTORS
from ..agent_dispatch import ACK_WAIT_SECONDS, agent_dispatch_gate
from ..state import WorldState
from ._base import TickOutcome
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


async def _interrupt_agent_task(self: ActionAgentSubsystem, row: Mapping[str, Any], stamp: float) -> bool:
    if row.get("status") not in (agent_ledger.TASK_QUEUED, agent_ledger.TASK_RUNNING):
        return False
    done = agent_ledger.finish_task(
        agent_ledger.interrupt_active_progress(row, reason="插件停止，未收到结果", now=stamp),
        status=agent_ledger.TASK_FAILED, note="这次任务被打断了，已保留记录，没有自动重做。",
        error=agent_ledger.REASON_INTERRUPTED, now=stamp,
    )
    done["_interrupt_status"] = row["status"]
    return bool(await self.db.call("save_agent_task", task=done, now=stamp))


async def recover_agent_tasks(self: ActionAgentSubsystem, *, now: float = 0.0) -> int:
    """把上次没落终态的任务按 ``interrupted`` 收尾（**幂等**）。

    调用点：启动恢复（`recover_topic_exposures` 那条既有的路，`main.initialize()`
    会调它）与日结维护。为什么要收：进程被杀 / 插件被重载时，账里会留下
    ``running`` 的行，页面上看着像"她还在做"，其实早就没人了。

    两处刻意保守（与 M3 的按天维护同一口径）：

    * **总开关关着就不碰数据**：方案 §2 要的是"关掉时与系统不存在一致"，
      关着还在偷偷改行不算"不存在"；
    * 每一条都走 `finish_task`（纯逻辑保证终态只落一次），重复调用不会改口。
    """

    if not self.agent_action_enabled():
        return 0
    stamp = float(now or self._now())
    closed = 0
    after = ""
    while True:
        rows = await self.db.call("unfinished_agent_tasks", limit=200, active_after=after)
        if not rows:
            break
        for row in rows:
            task_id = row["task_id"]
            if row['status'] == 'queued' and agent_ledger.checkpoint_of(row).get('scheduled'):
                continue
            if task_id in getattr(self, "_background_agent_jobs", {}) or self.agent_executors.active(task_id):
                continue
            try:
                if await self._interrupt_agent_task(row, stamp):
                    closed += 1
            except Exception as exc:
                self._log("warning", f"收尾 Agent 任务 {task_id} 失败：{exc}")
        if len(rows) < 200 or rows[-1]["task_id"] <= after:
            break
        after = rows[-1]["task_id"]
    # No active review may lose its first-write claim to crash recovery.
    if not getattr(self, "_background_agent_jobs", {}) and not getattr(self, "_background_agent_reports", set()):
        await self.db.call("recover_unclaimed_agent_reports", stamp)
    self._agent_recovery_done = True
    await agent_queue.pump(self)
    if closed:
        self._log("debug", f"Agent 启动收尾：{closed} 个没跑完的任务按 interrupted 收掉")
    return closed


async def agent_daily_maintenance(self: ActionAgentSubsystem, *, now: float = 0.0) -> dict[str, int]:
    """Agent 的按天维护（B4）：清过期产物 + 收尾没落终态的任务。

    调用点只有一个——世界时钟翻到**新的一天**那一拍（与 M3 的
    `_meme_daily_maintenance` 挂同一处：日结、不新开线程、不新起任务）。

    清理只删**已发送且过期**的台账行（`prune_agent_artifacts` 的默认口径），
    没发出去的东西留着——用户还没看到，偷偷删掉是最糟的一种"清理"。
    磁盘上的孤儿目录（台账里已经没有的任务目录）顺手扫一遍，但**只在这一轮
    台账完整时才扫**：单次查询有条数上限，撞上上限就说不清哪些是孤儿，
    宁可这轮不扫。
    """

    day = str(self.world_day_key() or "")
    if day and str(self._agent_maintenance_day or "") == day:
        return {}
    from ..attachment_store import prune
    with contextlib.suppress(OSError, ValueError, AttributeError):
        await asyncio.to_thread(prune, self.store.data_dir)
    if not self.agent_action_enabled():
        return {}
    stamp = float(now or self._now())
    removed: list[dict[str, Any]] = []
    try:
        keep_rows = await self.db.call("list_agent_artifacts", limit=200)
    except Exception as exc:
        self._log("debug", f"产物台账读不出来（这一拍不清）：{exc}")
        keep_rows = None
    try:
        if keep_rows is not None:
            removed = await self.db.call("prune_agent_artifacts", before=stamp)
    except Exception as exc:
        self._log("debug", f"过期产物台账没清掉（不影响这一拍）：{exc}")
        removed = []
    for row in removed or []:
        try:
            path = await asyncio.to_thread(agent_files.expired_path, self.agent_artifact_base(), row)
            if path is not None:
                agent_files.delete_artifact(path)
        except Exception as exc:
            self._log("debug", f"过期产物文件没删掉：{exc}")
    orphans: list[str] = []
    if keep_rows is not None and len(keep_rows) < 200:
        try:
            keep = {str(item.get("task_id") or "") for item in keep_rows}
            keep.discard("")
            orphans = await asyncio.to_thread(
                agent_files.prune_task_dirs, self.agent_artifact_base(), keep
            )
        except Exception as exc:
            self._log("debug", f"产物孤儿目录没清掉：{exc}")
    self._agent_maintenance_day = day
    if not self._agent_recovery_done:
        # 启动时总开关还是关着的（于是那条恢复路径没跑）：今天补一次
        await self.recover_agent_tasks(now=stamp)
    counts = {"artifacts": len(removed or []), "dirs": len(orphans or [])}
    if counts["artifacts"] or counts["dirs"]:
        self._log(
            "debug",
            f"Agent 按天维护：清过期产物 {counts['artifacts']} 份、"
            f"孤儿目录 {counts['dirs']} 个",
        )
    return counts


def _task_tools(self: ActionAgentSubsystem, task):
    kind = agent_ledger.executor_id_of(task)
    cp = agent_ledger.checkpoint_of(task)
    if kind in LOCAL_EXECUTORS and not self.agent_executors.legacy and self.agent_action_enabled():
        role = 'self' if cp.get('autonomous') is True else 'owner' if self.is_owner(cp.get('requested_by')) else 'member'
        return self.agent_executors.local_tools(kind, role, cp)
    return self.agent_allowed_tools()


def _launch_background_agent(
    self: ActionAgentSubsystem, saved: Mapping[str, Any], *, busy_key: str,
    params: Mapping[str, Any] | None = None, depth: int = 0,
) -> None:
    session_id = str(saved["session_id"])
    task_id = str(saved["task_id"])
    goal = str(saved["goal"])
    started = float(self._now())
    execution = self.agent_executors.bind(saved)
    checkpoint = agent_ledger.checkpoint_of(saved)
    chain_round = int(checkpoint.get("chain_round") or 1)
    max_rounds = 1 + max(0, int(self._agent_number("max_followup_rounds", 2, int) or 0))
    agent_queue.slots(self)[task_id] = busy_key
    briefs = getattr(self, "_active_briefs", {})
    jobs = getattr(self, "_background_agent_jobs", None)
    if jobs is None:
        jobs = self._background_agent_jobs = {}

    dispatch_gate = agent_dispatch_gate(session_id)
    wakeups = getattr(self, "_background_agent_dispatch_wakeups", None)
    if wakeups is None:
        wakeups = self._background_agent_dispatch_wakeups = {}
    cancel_wakeup = asyncio.Event()
    wakeups[task_id] = cancel_wakeup

    async def execute() -> None:
        worker_outcome = TickOutcome(session_id=session_id)
        worker_outcome.speech_home = session_id
        # 任务回报是对原委托的回复，不受当前聊天的抢话水位线或主动发言冷却影响。
        worker_outcome.speech_kind = "reply"
        worker_outcome.requester_user = str(checkpoint.get("requested_by") or "")
        worker_task = {**saved, "requested_by": worker_outcome.requester_user}
        try:
            if dispatch_gate is not None and not dispatch_gate.is_set() and not cancel_wakeup.is_set():
                waits = (asyncio.create_task(dispatch_gate.wait()), asyncio.create_task(cancel_wakeup.wait()))
                try:
                    await asyncio.wait(waits, timeout=ACK_WAIT_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for waiter in waits:
                        waiter.cancel()
                    await asyncio.gather(*waits, return_exceptions=True)
            if saved['status'] == 'queued' and checkpoint.get('scheduled'):
                if not await self.db.call('claim_agent_queued', task_id, session_id, saved['revision'], self._now()):
                    return
                worker_task['_fresh_workspace'] = not checkpoint.get('stalled_at')
            worker_state = await self.load_state(session_id, cold_start=False)
            if worker_state.session_id != session_id:
                worker_state = replace(worker_state, session_id=session_id)
            result = await self._agent_task_loop(
                worker_state, worker_outcome, task=worker_task, goal=goal,
                allowed=agent_ledger.scoped_tools(saved, self._task_tools(saved)), started=self._now(),
            )
            # Older executor results can omit the session. Bind to the original
            # dispatch, never to a target inferred from generated text.
            if not result.get('session_id'):
                result = {**result, 'session_id': session_id}
            if result.get('error') == 'superseded':
                from .. import agent_turn
                await agent_turn.trace(self, result, 'replan', '新方案已接替，旧版未发出', True)
                return
            summary = str(result.get("note") or "")
            ok = result.get("status") == agent_ledger.TASK_SUCCEEDED
            await self._agent_receipt(
                worker_state, worker_outcome, task_id=task_id, ok=ok,
                summary=summary, params=dict(params or {}), started=started,
            )
            if agent_ledger.checkpoint_of(result).get("wait_kind") == "execution_extension" and agent_ledger.is_waiting(result):
                await self._notify_agent_extension(result)
            elif not agent_ledger.is_waiting(result):
                await self._agent_tell_result(
                    worker_state, worker_outcome, ok=ok, summary=summary,
                    started=started, task=result, chain_round=chain_round,
                    max_rounds=max_rounds, depth=depth,
                )
            await self._deliver(worker_outcome)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._log("warning", f"Agent 后台任务 {task_id} 出错：{exc}")
            with contextlib.suppress(Exception):
                current = await self.db.call("get_agent_task", task_id)
                if current and current.get("status") in (agent_ledger.TASK_QUEUED, agent_ledger.TASK_RUNNING):
                    summary = f"后台执行出错（{type(exc).__name__}），已保存的步骤和产物仍保留。"
                    failed = await self._agent_save_task(agent_ledger.finish_task(
                        current, status=agent_ledger.TASK_FAILED,
                        note=summary, error=type(exc).__name__, now=self._now(),
                    ))
                    if failed.get("status") == agent_ledger.TASK_FAILED:
                        self._queue_background_terminal_report(failed, summary)
        finally:
            briefs.pop(task_id, None)
            self._agent_task_control.pop(task_id, None)
            self._agent_draft_seen.pop(task_id, None)

    job = asyncio.create_task(execute(), name=f"vw-agent:{task_id}")
    jobs[task_id] = job
    def on_done(_job: asyncio.Task) -> None:
        self.agent_executors.release(execution)
        if jobs.get(task_id) is _job:
            jobs.pop(task_id, None)
        if wakeups.get(task_id) is cancel_wakeup:
            wakeups.pop(task_id, None)
        agent_queue.release(self, task_id)

    job.add_done_callback(on_done)


def _queue_background_terminal_report(self: ActionAgentSubsystem, task: Mapping[str, Any], summary: str) -> None:
    session_id = str(task.get("session_id") or "")
    task_id = str(task.get("task_id") or "")
    if not session_id or not task_id or not agent_ledger.is_terminal(task):
        return
    jobs = getattr(self, "_background_agent_reports", None)
    if jobs is None:
        jobs = self._background_agent_reports = set()

    async def report() -> None:
        try:
            state = await self.load_state(session_id, cold_start=False)
            if state.session_id != session_id:
                state = replace(state, session_id=session_id)
            outcome = TickOutcome(session_id=session_id)
            outcome.speech_home = session_id
            outcome.speech_kind = "reply"
            outcome.requester_user = str(agent_ledger.checkpoint_of(task).get("requested_by") or "")
            await self._agent_tell_result(
                state, outcome, ok=False, summary=summary, task=task,
                chain_round=1, max_rounds=1,
            )
            await self._deliver(outcome)
        except Exception as exc:
            self._log("warning", f"Agent 任务 {task_id} 的结束回报失败：{exc}")

    job = asyncio.create_task(report(), name=f"vw-agent-report:{task_id}")
    jobs.add(job)
    job.add_done_callback(jobs.discard)


async def stop_background_agent_jobs(self: ActionAgentSubsystem) -> None:
    self._agent_queue_stopping = True
    active = dict(getattr(self, "_background_agent_jobs", {}))
    jobs = [*active.values(), *getattr(self, "_background_agent_reports", ()),
            *getattr(self, '_reflection_jobs', {}).values()]
    for job in jobs:
        job.cancel()
    if jobs:
        await asyncio.gather(*jobs, return_exceptions=True)
    # A queued coroutine can be cancelled before its first instruction.
    for task_id in active:
        try:
            row = await self.db.call("get_agent_task", task_id)
            if row and not (row['status'] == 'queued' and agent_ledger.checkpoint_of(row).get('scheduled')):
                await self._interrupt_agent_task(row, self._now())
        except Exception as exc:
            self._log("warning", f"Agent 任务 {task_id} 留待启动核对：{exc}")


async def _notify_agent_extension(self: ActionAgentSubsystem, task: Mapping[str, Any]) -> None:
    owner = self.owner_user_id()
    target = str(task.get("session_id") or "")
    question_id = str(agent_ledger.checkpoint_of(task).get("owner_question_id") or "")
    if not owner or not question_id or not target or not self.delivery_usable(target):
        self._log("warning", "续时审批缺少主人、问题或可用的任务会话，保持暂停。")
        return
    result = await self._ask_user_question(
        session_id=target, task=task, kind="owner", asker=owner, question_id=question_id,
        question=str(task.get('goal') or ''),
    )
    if not result.get("ok"):
        self._log("warning", "续时审批提问未确认送达，保持暂停。")


async def _drain_waiting_vw_tasks(
    self: ActionAgentSubsystem,
    state: WorldState,
    outcome: TickOutcome,
    *,
    depth: int = 0,
) -> int:
    """修复 ask_vw 断头路：批量动作/tick 收口时自动处理 waiting_vw / resume_ready 任务。"""

    if not self.agent_action_enabled():
        return 0
    try:
        rows = list(await self.db.call("list_agent_tasks", session_id=state.session_id, limit=5) or [])
    except Exception:
        return 0
    max_followups = max(0, int(self._agent_number("max_followup_rounds", 2, int) or 0))
    max_rounds = 1 + max_followups
    handled = 0
    for row in rows:
        tid = str(row.get("task_id") or "").strip()
        if not tid:
            continue
        current = dict(row)
        status = str(current.get("status") or "")
        if status not in (agent_ledger.TASK_WAITING_VW, agent_ledger.TASK_RESUME_READY):
            continue
        for _ in range(2):
            status = str(current.get("status") or "")
            try:
                if status == agent_ledger.TASK_WAITING_VW:
                    await self.handle_agent_question(state.session_id, tid, now=self._now())
                    fresh = await self.db.call("get_agent_task", tid)
                    if not fresh:
                        break
                    current = dict(fresh)
                    status = str(current.get("status") or "")
                if status == agent_ledger.TASK_RESUME_READY:
                    resumed = await self.resume_agent_task(state.session_id, tid, now=self._now())
                    if isinstance(resumed, dict) and isinstance(resumed.get("task"), dict):
                        current = dict(resumed["task"])
                        handled += 1
                        continue
                fresh = await self.db.call("get_agent_task", tid)
                if fresh:
                    current = dict(fresh)
            except Exception as exc:
                self._log("debug", f"自动处理 ask_vw 失败：{exc}")
            break
        if agent_ledger.is_terminal(current):
            cp = agent_ledger.checkpoint_of(current)
            c_round = max(1, int(cp.get("chain_round") or 1))
            c_note = str(current.get("note") or "") or "这件事做完了。"
            await self._agent_tell_result(
                state,
                outcome,
                ok=str(current.get("status") or "") == agent_ledger.TASK_SUCCEEDED,
                summary=c_note,
                started=float(current.get("created_at") or self._now()),
                task=current,
                chain_round=c_round,
                max_rounds=max_rounds,
                depth=depth,
            )
    return handled


async def resume_agent_task(
    self: ActionAgentSubsystem, session_id: str, task_id: str, answer: str = "", *, now: float = 0.0,
    owner_decision: bool = False, ready_only: bool = False,
    owner_decision_id: str = "", owner_id: str = "",
    reply_id: str = "", reply_user: str = "",
) -> dict[str, Any]:
    """把"等 VW 答"的任务接着跑（**CAS 一次**；重复调用什么都不做）。

    先 ``answer_waiting`` → 落库 → ``claim_waiting_task``（SQL CAS）→ 只有抢到的
    那一个才继续；然后按检查点重建 history，**已完成的步骤不重放**（它们本来就在
    steps 里，只用于拼 history）。
    """

    if not session_id or not task_id:
        return {"ok": False, "reason": "缺少会话或任务号"}
    row = await self.db.call("get_agent_task", task_id)
    if not row or str(row.get("session_id") or "") != session_id:
        return {"ok": False, "reason": "没有这个任务"}
    if agent_ledger.is_terminal(row):
        return {"ok": False, "reason": "任务已经结束了，不再复活"}
    if agent_ledger.checkpoint_of(row).get("wait_kind") == "execution_extension":
        return {"ok": False, "reason": "续时需要主人确认本次继续执行"}
    if row.get("status") == agent_ledger.TASK_WAITING_OWNER and not owner_decision:
        return {"ok": False, "reason": "这个任务需要主人批准"}
    if (row.get('status') == agent_ledger.TASK_WAITING_USER) != bool(reply_id):
        return {'ok': False, 'reason': '需要发起人对当前问题的有效答复'}
    if ready_only and row.get("status") != agent_ledger.TASK_RESUME_READY:
        return {"ok": False, "reason": "这条任务尚未满足恢复条件"}
    stamp = float(now or self._now())
    expiry = float(row.get("expires_at") or 0)
    if expiry and expiry <= stamp:
        return {"ok": False, "reason": "任务等待已过期"}
    if not self.agent_executors.authorized(row, self.owner_user_id()) or not self._task_tools(row):
        return {"ok": False, "reason": "权限已变化或无可用工具，任务尚未恢复"}
    busy_key = self.state_key(session_id)
    reserved = agent_queue.reserve(self, busy_key, task_id)
    if not reserved and not ((owner_decision or reply_id) and agent_ledger.checkpoint_of(row).get('scheduled')):
        return {"ok": False, "reason": "并行任务已达上限，请稍后再试"}
    launched = False
    try:
        task = await self.db.call("get_agent_task", task_id)
        if not task or (task.get("status"), task.get("revision")) != (row.get("status"), row.get("revision")):
            return {"ok": False, "reason": "这条任务已经被处理过了"}
        if not self.agent_executors.available(agent_ledger.executor_id_of(task)):
            return {"ok": False, "reason": "原执行器不可用，任务仍在等待。"}
        answered = agent_ledger.answer_waiting(task, answer=str(answer or ""), now=stamp)
        if owner_decision:
            cp = agent_ledger.checkpoint_of(answered)
            cp["supervision"] = {
                **dict(cp.get("supervision") or {}),
                "decision": "approved", "approver": str(owner_id or self.owner_user_id()),
                "decided_at": stamp, "approval_id": str(owner_decision_id or ""),
            }
            answered["checkpoint_json"] = json.dumps(cp, ensure_ascii=False)
        if answered.get("status") != agent_ledger.TASK_RESUME_READY:
            return {"ok": False, "reason": "这条任务现在不是在等回答"}
        if owner_decision or reply_id:
            if not self.agent_executors.authorized(task, self.owner_user_id()) or not self._task_tools(task):
                return {'ok': False, 'reason': '授权范围已变化，未消费答复'}
            if owner_decision and (not owner_id or owner_id != self.owner_user_id()
                    or owner_decision_id != agent_ledger.checkpoint_of(task).get('owner_question_id')):
                return {'ok': False, 'reason': '审批对象已变化'}
            consumed = await self.db.call(
                'consume_task_question', owner_decision_id if owner_decision else reply_id,
                answer=answer, user_id=owner_id if owner_decision else reply_user,
                now=max(stamp, self._now()), resume={**answered, '_requeue': not reserved},
            )
            if not consumed:
                return {'ok': False, 'reason': '答复或任务已变化，未恢复任务'}
            if not reserved:
                await agent_queue.pump(self)
                return {'ok': True, 'task': await self.db.call('get_agent_task', task_id), 'note': '答复已记录，等待空位。'}
        elif answered != task:
            persisted = await self.db.call("save_agent_task", task=answered, now=stamp)
            if not persisted or persisted.get("checkpoint_json") != answered.get("checkpoint_json"):
                return {"ok": False, "reason": "这条任务已经被处理过了"}
        claimed = await self.db.call(
            "claim_waiting_task", task_id, int(answered.get("revision") or 0), now=stamp,
        )
        if not claimed:
            return {"ok": False, "reason": "这条任务已经被处理过了"}
        fresh = await self.db.call("get_agent_task", task_id)
        if not fresh or fresh.get("status") != agent_ledger.TASK_RUNNING:
            return {"ok": False, "reason": "任务已不在可执行状态"}
        self._launch_background_agent(fresh, busy_key=busy_key)
        launched = True
        return {
            "ok": True, "task": fresh,
            "resumed_from_step": int(agent_ledger.checkpoint_of(fresh).get("done_steps") or 0),
            "note": "已恢复，任务在后台继续。",
        }
    finally:
        if reserved and not launched:
            agent_queue.release(self, task_id)
