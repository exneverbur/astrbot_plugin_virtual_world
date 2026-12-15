"""后台执行：工具授权、执行提示、进度记录与交付物校验。"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping
from .. import agent_artifacts as agent_files
from .. import agent_tasks as agent_ledger
from ..agent_executors import Execution, ExecutionRequest
from ..agent_local_cli import LOCAL_EXECUTORS, text_bundle, TEXT_OUTPUTS
from .. import agent_tools as agent_policy
from ..defaults import DEFAULT_AGENT_MAX_STEPS
from ..models import ToolStatus
from ..state import WorldState
from ._base import TickOutcome
from collections.abc import Awaitable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..engine import VirtualWorldEngine


@dataclass(frozen=True)
class _Prompts:
    system: str
    runner: str
    text_name: str
    outputs: list[str]
    requested_name: str


def _task_history(task: Mapping[str, Any]) -> list[str]:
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
    return history


async def _execution_prompts(
    self: VirtualWorldEngine, state: WorldState, task: Mapping[str, Any], *, task_id: str,
    task_dir: Path | None, brief: agent_ledger.TaskBrief | None, goal_text: str, local_executor: bool,
    allowed: Mapping[str, str], executor_id: str, permission: str, history: list[str],
) -> _Prompts:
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
        from .. import agent_learning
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
    return _Prompts(system_prompt, runner_prompt, text_name, outputs, requested_name)


def _tool_handlers(
    self: VirtualWorldEngine, state: WorldState, task_id: str, task_dir: Path | None, allowed: Mapping[str, str],
) -> tuple[dict[str, Any], Callable[..., Awaitable[tuple[bool, str]]]]:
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
    return internal_handlers, _wrap_artifact_write


async def _finish_execution(
    self: VirtualWorldEngine, state: WorldState, task: dict[str, Any], run_res: Any, *,
    executor_id: str, task_id: str, task_dir: Path | None, allowed: Mapping[str, str],
    brief: agent_ledger.TaskBrief | None, stamp: float, prompts: _Prompts,
    write_artifact: Callable[..., Awaitable[tuple[bool, str]]],
) -> dict[str, Any]:
    """先核对官方回执及交付物，再登记完成、失败或等待续时。"""
    local_executor = executor_id in LOCAL_EXECUTORS
    text_name, outputs, requested_name = prompts.text_name, prompts.outputs, prompts.requested_name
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
                    ok, detail = await write_artifact(
                        agent_policy.ARTIFACT_WRITE_TOOL, {'name': name, 'content': content})
                    if not ok:
                        raise ValueError(detail)
                note = 'Codex 已提交正文，SOLIS 已保存并登记：' + '、'.join(outputs)
            elif task_dir and (allowed.get(agent_policy.ARTIFACT_WRITE_TOOL) == agent_policy.TIER_ARTIFACT
                             if local_executor else agent_policy.TIER_ARTIFACT in allowed.values()):
                for name in await asyncio.to_thread(agent_files.discover_documents, task_dir, outputs):
                    ok, detail = await write_artifact(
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


async def run_task(
    self: VirtualWorldEngine,
    state: WorldState,
    outcome: TickOutcome,
    *,
    task: dict[str, Any],
    goal: str,
    allowed: Mapping[str, str],
    started: float,
) -> dict[str, Any]:
    """校验授权并运行一次派单或续跑。所有回调共享本次任务版本及步骤锁。"""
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
    history = _task_history(task)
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
            from ..agent_artifacts import prepare_workspace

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
    prompts = await _execution_prompts(
        self, state, task, task_id=task_id, task_dir=task_dir, brief=brief, goal_text=goal_text,
        local_executor=local_executor, allowed=allowed, executor_id=executor_id, permission=permission, history=history,
    )
    internal_handlers, write_artifact = _tool_handlers(self, state, task_id, task_dir, allowed)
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
        await record_text("prompt", 0, prompts.system + "\n\n" + prompts.runner)
    if local_executor and (not self.agent_action_enabled() or not self.agent_executors.authorized(task, self.owner_user_id())
                           or self.agent_executors.permission(role, cp) != permission
                           or self.agent_executors.resolve(executor_id) is not executor):
        return await self._agent_save_task(agent_ledger.finish_task(task, status=agent_ledger.TASK_FAILED,
            note='启动前授权发生变更，未运行。', error='dispatch_not_authorized', now=self._now()))
    run_res = await execution.start_task(ExecutionRequest(
        session_id=str(state.session_id or ""), task_id=task_id,
        goal=goal_text, prompt=prompts.runner, system_prompt=prompts.system,
        allowed_tools=dict(allowed or {}), internal_handlers=internal_handlers,
        max_steps=max_steps, call_timeout=call_timeout, total_seconds=total_seconds,
        on_step=record_step, on_progress=record_progress, cancel_requested=cancel_requested,
        workspace=task_dir, on_text=record_text if record_enabled_at_start else None,
        text_artifact_name=prompts.text_name, permission=permission,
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
    return await _finish_execution(
        self, state, task, run_res, executor_id=executor_id, task_id=task_id, task_dir=task_dir,
        allowed=allowed, brief=brief, stamp=stamp, prompts=prompts, write_artifact=write_artifact,
    )
