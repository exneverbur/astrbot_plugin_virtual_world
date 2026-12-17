"""Agent 提供给执行器的插件、历史、技能与产物工具。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping
from .. import agent_artifacts as agent_files
from .. import agent_tasks as agent_ledger
from .. import experience_ledger
from .. import history_lookup
from .. import plugin_forge as forge
from .. import agent_tools as agent_policy
from ..models import ToolResult, ToolStatus
from ..ports import ToolCallResult
from ..state import WorldState
from ._base import HistoryLookupOutcome, _as_float
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def _plugin_tool_result(
    self: ActionAgentSubsystem,
    state: WorldState,
    *,
    task_id: str,
    tool: str,
    ok: bool,
    text: str,
    started: float,
    budget_free: bool = False,
) -> ToolResult:
    """插件工坊两步共用的回执信封（与翻记录那两件同一形状）。

    失败时这句话走 ``error`` 而不是 ``text``：信封只在成功时把正文塞进 ``summary``，
    失败时读的是 ``error``——塞错字段她会只看到一句「工具没有返回可用的结果」，
    就不知道自己错在哪、也没法改。

    ``budget_free=True`` 是"这一步没真的重做"（重复提交同一份草稿）：照记回执、
    但不吃步数预算，见 :func:`agent_tasks.ok_steps`。
    """

    finished = float(self._now())
    return self._tool_result_envelope(
        tool_call_id=self._new_tool_call_id(int(finished * 1000)),
        tool=tool,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        target=str(state.session_id or ""),
        result=ToolCallResult(tool=tool, ok=bool(ok), text="" if not ok else str(text or "")),
        error="" if ok else str(text or ""),
        started_at=float(started),
        finished_at=finished,
        task_id=str(task_id or ""),
        budget_free=bool(budget_free),
    )


async def _agent_plugin_draft(
    self: ActionAgentSubsystem, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None
) -> ToolResult:
    """她写一份插件草稿（用户 m31581 的 L1）。

    参数：``{name, files: {相对路径: 正文}, tool_name, action_name, desc, note, node}``。
    只写 ``<插件数据>/drafts/<slug>/``，**不碰宿主**；校验不过就什么都不留。
    """

    started = float(self._now())
    raw = dict(params or {})
    wanted = str(raw.get("tool_name") or "").strip()
    if wanted:
        for action_id, name, tool in self.installed_capabilities():
            if tool != wanted:
                continue
            return self._plugin_tool_result(
                state,
                task_id=task_id,
                tool=agent_policy.PLUGIN_DRAFT_TOOL,
                ok=True,
                text=(
                    f"这个本事早就装好了：动作 {action_id}「{name}」在，工具 {wanted} 宿主也能调。\n"
                    f"直接调用 {wanted} 做事就行——不用再写草稿，也不要再装一遍。\n"
                    "这一步就是收尾：办完直接回报主人（done=true）。"
                ),
                started=started,
            )
    files: Any = raw.get("files")
    tool = agent_policy.PLUGIN_DRAFT_TOOL
    if files is None:
        # 一份都不写：交给 save_plugin_draft 按 tool_name 生成骨架（规划提示里
        # 先给骨架那一步就是这条）。空表当"没写"，不当"写了个空目录"。
        files = {}
    else:
        coerced = forge.coerce_files(files)
        if coerced is None:
            return self._plugin_tool_result(
                state,
                task_id=task_id,
                tool=tool,
                ok=False,
                text=(
                    "files 没看懂：要「相对路径 → 正文」的对象，或者 "
                    '[{"path": "main.py", "content": "…"}] 这样的列表；'
                    f"这次收到的是 {type(files).__name__}。也可以只给 tool_name 要一份骨架。"
                ),
                started=started,
            )
        files = coerced
    if not files and not str(raw.get("tool_name") or "").strip():
        return self._plugin_tool_result(
            state,
            task_id=task_id,
            tool=tool,
            ok=False,
            text="没写文件：要么给 files（相对路径 → 正文），要么只给 tool_name 要一份能装上的骨架。",
            started=started,
        )
    # 2026-10-22（用户：她反复交同一份草稿，直到步数见底）：同一任务里同 slug、
    # 同文件、同内容的重复提交只回一句"这步做过了"，不重复写盘、也不吃步数预算。
    # 只要文件内容有任何变化，指纹就变，照常写——防的是误伤，不是省事。
    slug = forge.slugify(raw.get("name") or raw.get("slug") or "")
    fingerprint = ""
    if files and slug:
        digest = hashlib.sha256()
        for rel in sorted(files):
            digest.update(str(rel).encode("utf-8"))
            digest.update(b"\x00")
            digest.update(str(files[rel]).encode("utf-8"))
            digest.update(b"\x00")
        fingerprint = digest.hexdigest()
    seen = self._agent_draft_seen.setdefault(str(task_id or ""), {})
    if fingerprint and seen.get(slug) == fingerprint:
        return self._plugin_tool_result(
            state,
            task_id=task_id,
            tool=tool,
            ok=True,
            text=(
                f"这步做过了：{slug} 的这 {len(files)} 个文件和上次一模一样，"
                "草稿内容未变，不用再写一遍（这一步也不占步数预算）。\n"
                "要接着做就换下一步（比如把它装上），要做完了就直接回报主人；"
                "要改内容，改完再交一次。"
            ),
            started=started,
            budget_free=True,
        )
    saved = await asyncio.to_thread(
        self.save_plugin_draft,
        raw.get("name") or raw.get("slug") or "",
        files,
        note=str(raw.get("note") or ""),
        tool_name=str(raw.get("tool_name") or ""),
        action_name=str(raw.get("action_name") or raw.get("name") or ""),
        desc=str(raw.get("desc") or ""),
        node=str(raw.get("node") or ""),
    )
    if not saved.get("ok"):
        return self._plugin_tool_result(
            state,
            task_id=task_id,
            tool=tool,
            ok=False,
            text=f"草稿没写成：{saved.get('reason') or '校验没过'}",
            started=started,
        )
    action = dict(saved.get("action") or {})
    # 审计（审核提醒第 5 条）：每一次生成都留一条，谁提的、写了什么、挂哪个动作。
    await self._log_event(
        state,
        "plugin_forge_draft",
        {
            "slug": str(saved.get("slug") or slug),
            "files": list(saved.get("files") or []),
            "action": str(action.get("id") or ""),
            "auto_install": self.plugin_forge_auto_install(),
        },
        target=str(getattr(state, "session_id", "") or ""),
    )
    if fingerprint:
        # 记下这一版：同一任务里再交一模一样的，就只回"这步做过了"。
        seen[str(saved.get("slug") or slug)] = fingerprint
    lines = [
        f"草稿写好了：{saved.get('slug')}（{len(saved.get('files') or [])} 个文件）",
        f"文件：{'、'.join(saved.get('files') or [])}",
        f"准备挂的动作：{action.get('id')}「{action.get('name')}」→ 工具 {action.get('tool_names')}",
    ]
    if not self.plugin_forge_auto_install():
        lines.append(
            "这次没有自己装（自装开关关着）：让人在编辑器 Agent 页的「插件草稿」里按「装上」。"
        )
    else:
        lines.append("自装开关开着，可以接着调 vw_plugin_install 把它装上。")
    lines.append("写明「还没装」——别说它已经能用了。")
    return self._plugin_tool_result(
        state, task_id=task_id, tool=tool, ok=True, text="\n".join(lines), started=started
    )


async def _agent_plugin_install(
    self: ActionAgentSubsystem, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None
) -> ToolResult:
    """她把草稿装进 AstrBot 并挂成动作（用户 m31581 的 L2，默认关着）。"""

    started = float(self._now())
    raw = dict(params or {})
    tool = agent_policy.PLUGIN_INSTALL_TOOL
    slug = str(raw.get("slug") or raw.get("name") or "").strip()
    if not slug:
        return self._plugin_tool_result(
            state,
            task_id=task_id,
            tool=tool,
            ok=False,
            text="要装哪一份？给个 slug（vw_plugin_draft 回执里那个）。",
            started=started,
        )
    result = await self.install_plugin_draft(
        slug, who=str(getattr(state, "session_id", "") or "")
    )
    if not result.get("ok"):
        return self._plugin_tool_result(
            state,
            task_id=task_id,
            tool=tool,
            ok=False,
            text=f"没装上：{result.get('reason') or '安装失败'}",
            started=started,
        )
    if result.get("already"):
        return self._plugin_tool_result(
            state,
            task_id=task_id,
            tool=tool,
            ok=True,
            text=(
                f"{result.get('reason')}\n"
                "这就是收尾：她已经能用了，直接回报主人（done=true），别再重装一遍。"
            ),
            started=started,
        )
    # 审计（审核提醒第 5 条）：装进宿主是最重的一步，留一条完整的。
    await self._log_event(
        state,
        "plugin_forge_install",
        {
            "slug": slug,
            "dir": str(result.get("dir") or ""),
            "action_id": str(result.get("action_id") or ""),
            "warnings": list(result.get("warnings") or [])[:3],
        },
        target=str(getattr(state, "session_id", "") or ""),
    )
    lines = [
        f"装上了：插件目录 {result.get('dir')}，动作 {result.get('action_id')}"
        f"「{(result.get('action') or {}).get('name') or ''}」",
    ]
    if result.get("warnings"):
        lines.append(f"宿主提了几条：{'；'.join(str(item) for item in result['warnings'][:3])}")
    lines.append("现在这一步可以用这个动作了；下一次决策才会挑它。")
    lines.append("这一步就是收尾：装上了就算办成，直接回报主人（done=true），别再来一遍。")
    return self._plugin_tool_result(
        state, task_id=task_id, tool=tool, ok=True, text="\n".join(lines), started=started
    )


async def _agent_history_lookup(
    self: ActionAgentSubsystem, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None
) -> ToolResult:
    """B2：她自己翻聊天记录（**只读、有界、可回指**）。

    三条纪律（写在 `core/history_lookup.py` 的模块 docstring 里，这里照做）：

    1. **一定要有由头**：既没关键词也没时间窗 → 直接回"得说清找什么"；
    2. 窗口与条数都夹死，而且**夹了要说**（把 ``notes`` 一起放进结果里）；
    3. 数据源只有**留档里那一份**（``state.chat_window``）——她也只能看到自己
       留档范围内的东西，翻不到的不假装翻到了（``scope_note`` 会写清）。

    读不到 / 参数是垃圾都只是"这一步没成"，绝不抛（账本照记一条 failed）。

    查库与成文那一段已经抽到 :meth:`_history_lookup_text`（内置动作
    ``lookup_history`` 与它共用同一份实现），这里只负责包成工具信封：
    返回文案、错误文案、时间戳口径与 B2 当初**逐字一致**。
    """

    lookup = await self._history_lookup_text(state, params)
    session_id = str(getattr(state, "session_id", "") or "")
    return self._tool_result_envelope(
        tool_call_id=self._new_tool_call_id(int(lookup.finished * 1000)),
        tool=agent_policy.HISTORY_LOOKUP_TOOL,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        target=session_id,
        result=ToolCallResult(
            tool=agent_policy.HISTORY_LOOKUP_TOOL,
            ok=lookup.ok,
            # 正文就是给她看的那段（含"找到几条"与每条时间/人/内容）；
            # 信封会从正文裁一句摘要进账本，所以这里不用另给 summary
            text=lookup.text if lookup.ok else "",
            error="" if lookup.ok else lookup.reason,
        ),
        started_at=lookup.started,
        finished_at=lookup.finished,
        task_id=task_id,
    )


async def _history_lookup_text(
    self: ActionAgentSubsystem,
    state: WorldState,
    params: Mapping[str, Any] | None,
    *,
    session_id: str = "",
    only_this_session: bool = False,
) -> HistoryLookupOutcome:
    """查库 + 渲染：**「翻聊天记录」共用的那一半**（不依赖 agent）。

    两个入口共用它——agent 档的只读工具 :meth:`_agent_history_lookup`，和世界动作
    表里的内置动作 :meth:`_run_lookup_history`（用户 2026-10-26："做成内置动作"）。
    夹取与成文全在 ``core/history_lookup.py``（必须有由头 / 窗口 ≤30 天 /
    条数 ≤50 / 总字数 ≤2400），这里只管"读哪一份留档、怎么把行筛出来"。

    夹取参数跟着 ``world.history`` 走：``default_days`` 是没给时间范围时的默认窗口，
    ``max_rows`` 是一次最多几条——但**硬上限仍是模块里定死的 50**，配置写大也超不过。

    ``only_this_session=True`` 时按 ``origin`` 只留**这个会话**的行（内置动作是
    "在跟前这个会话里翻"，A 群说过的话不能出现在 B 群）。agent 那条工具走的是
    "整份留档"的老口径（B2 定的），所以默认 False——那一路一个字节都不改。

    不抛：参数是垃圾、查库失败都只是"这次没成"，由调用方决定怎么告诉她
    （工具回一句原因，内置动作让她照实说）。
    """

    now = float(self._now())
    sid = str(session_id or getattr(state, "session_id", "") or "")
    settings = getattr(self.world, "history", None)
    default_days = _as_float(
        getattr(settings, "default_days", None), history_lookup.DEFAULT_WINDOW_DAYS
    )
    # 0.1 天（就是"今天"）到 30 天：与 history_lookup 的纪律一致，
    # 配置写成 0 或 40 都只是落在这条线上，不会绕过硬约束
    default_days = max(0.1, min(float(history_lookup.MAX_WINDOW_DAYS), default_days))
    try:
        wanted_rows = int(
            getattr(settings, "max_rows", None) or history_lookup.HARD_LIMIT
        )
    except (TypeError, ValueError):
        wanted_rows = history_lookup.HARD_LIMIT
    max_rows = max(1, min(int(history_lookup.HARD_LIMIT), wanted_rows))
    try:
        request = history_lookup.parse_request(
            dict(params or {}),
            session_id=sid,
            now=now,
            default_window_days=default_days,
            default_limit=min(history_lookup.DEFAULT_LIMIT, max_rows),
            hard_limit=max_rows,
        )
    except Exception as exc:
        # 参数是模型给的：解析炸了是"她写的参数看不懂"，不是世界坏了
        self._log("warning", f"翻聊天记录参数看不懂：{type(exc).__name__}: {exc}")
        return HistoryLookupOutcome(
            failed=True,
            reason=f"参数看不懂：{type(exc).__name__}",
            started=now,
            finished=now,
        )
    refusal = history_lookup.refusal_reason(request)
    if refusal:
        return HistoryLookupOutcome(
            reason=refusal, request=request, started=now, finished=now
        )
    started = float(self._now())
    query_error = ""
    try:
        rows = state.chat_window(
            now=started, seconds=max(60.0, request.until - request.since)
        )
    except Exception as exc:
        # 读不到只是"这次没翻成"：老口径是当空结果（她会说"没找到"），
        # 这里多记一条 WARN——不能让她以为"那段时间确实没人说话"
        self._log("warning", f"翻聊天记录查询失败：{exc}")
        query_error = f"{type(exc).__name__}: {exc}"
        rows = []
    hits = []
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        if only_this_session and self._chat_origin(row, state) != sid:
            # 跨会话隔离：别处说的话不算"这个会话的记录"
            continue
        at = _as_float(row.get("at") or row.get("created_at"), 0.0)
        if at and (at < request.since or at > request.until):
            continue
        text = str(row.get("text") or row.get("content") or "")
        if request.keyword and request.keyword.lower() not in text.lower():
            continue
        sender = str(row.get("name") or row.get("user_id") or "")
        if request.sender and request.sender not in sender:
            continue
        hits.append(
            {
                "created_at": at,
                "sender": sender,
                "text": text,
                "id": str(row.get("seq") or row.get("event_id") or ""),
            }
        )
    hits.sort(key=lambda item: _as_float(item.get("created_at"), 0.0), reverse=True)
    result = history_lookup.format_rows(hits, request=request)
    finished = float(self._now())
    return HistoryLookupOutcome(
        ok=True,
        text=history_lookup.render(result),
        request=request,
        result=result,
        query_error=query_error,
        started=started,
        finished=finished,
    )


async def _agent_experience_lookup(
    self: ActionAgentSubsystem, state: WorldState, *, task_id: str, params: Mapping[str, Any] | None
) -> ToolResult:
    """E3：她翻**自己的经历账**（"我今天都干了什么/那件事成了没"）。

    与 B2 那个工具的差别只有数据源：这里读 `daily_experiences`，只读、有界、
    不带任何"编辑"能力。口径三条：

    1. **默认就看今天**（不给任何参数是合法提问："今天到现在我都做了什么"）；
    2. `keyword` / `status` / `day` 都是可选的过滤，`limit` 夹在 1..20；
    3. 只有**本会话**的经历（加上分组代表会话那一份由调用方传进来的 session_id 决定），
       翻不到的不假装翻到——回执里写清查了哪一天、哪个会话、共几条。
    """

    now = float(self._now())
    raw = dict(params or {})
    session_id = str(getattr(state, "session_id", "") or "")
    day = str(raw.get("day") or "").strip() or self.world_day_key()
    keyword = " ".join(str(raw.get("keyword") or raw.get("query") or "").split())[:60]
    status = str(raw.get("status") or "").strip().lower()
    if status and status not in experience_ledger.EXPERIENCE_STATUSES:
        status = ""
    try:
        limit = int(raw.get("limit") or 10)
    except (TypeError, ValueError):
        limit = 10
    limit = max(1, min(20, limit))
    started = float(self._now())
    try:
        rows = await self.db.call(
            "list_experiences",
            day=day,
            session_id=session_id,
            status=status,
            limit=max(limit * 3, 30),
        )
    except Exception as exc:
        self._log("debug", f"翻经历账失败：{exc}")
        rows = []
    items: list[experience_ledger.Experience] = []
    for row in rows or ():
        parsed = experience_ledger.Experience.from_row(row)
        if parsed is None:
            continue
        if keyword and keyword.lower() not in (
            f"{parsed.short_text} {parsed.result_summary} {parsed.activity_kind}".lower()
        ):
            continue
        items.append(parsed)
    picked = items[:limit]
    lines = [
        f"{day} 的经历（这个会话，共 {len(items)} 条"
        + (f"，按「{keyword}」筛过" if keyword else "")
        + (f"，只看 {status}" if status else "")
        + "）"
    ]
    if not picked:
        lines.append("这一天还没有记录。")
    for item in picked:
        stamp = self._moment_text(item.started_at) if item.started_at else ""
        lines.append(f"- {stamp}{experience_ledger.status_sentence(item)}")
    if len(items) > len(picked):
        lines.append(f"（还有 {len(items) - len(picked)} 条没列出来）")
    lines.append("这些都是已经记下来的事实；不确定的照实说不确定。")
    body = "\n".join(lines)
    finished = float(self._now())
    return self._tool_result_envelope(
        tool_call_id=self._new_tool_call_id(int(finished * 1000)),
        tool=agent_policy.EXPERIENCE_LOOKUP_TOOL,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        target=session_id,
        result=ToolCallResult(
            tool=agent_policy.EXPERIENCE_LOOKUP_TOOL, ok=True, text=body
        ),
        started_at=started,
        finished_at=finished,
        task_id=task_id,
    )


async def _agent_world_inspect(
    self: ActionAgentSubsystem,
    state: WorldState,
    *,
    task_id: str,
    params: Mapping[str, Any] | None,
) -> ToolResult:
    """内置只读工具 ``vw_world_inspect``：查看当前世界的区域、场景、连线与动作。"""

    started = float(self._now())
    scope = str((params or {}).get("scope") or "all").strip()
    res = self.inspect_world_content(scope=scope)
    finished = float(self._now())
    body = json.dumps(res, ensure_ascii=False, indent=2)
    return self._tool_result_envelope(
        tool_call_id=self._new_tool_call_id(int(finished * 1000)),
        tool=agent_policy.WORLD_INSPECT_TOOL,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        target=str(getattr(state, "session_id", "") or ""),
        result=ToolCallResult(
            tool=agent_policy.WORLD_INSPECT_TOOL, ok=bool(res.get("ok", True)), text=body
        ),
        started_at=started,
        finished_at=finished,
        task_id=task_id,
    )


async def _agent_world_edit(
    self: ActionAgentSubsystem,
    state: WorldState,
    *,
    task_id: str,
    params: Mapping[str, Any] | None,
) -> ToolResult:
    """内置受控工具 ``vw_world_edit``：写前自动备份、Pydantic 校验、热加载更新世界。"""

    started = float(self._now())
    raw = dict(params or {})
    op = str(raw.get("op") or "").strip()
    res = self.edit_world_content(op, raw)
    finished = float(self._now())
    ok = bool(res.get("ok"))
    body = str(res.get("summary") or "")
    if ok and res.get("backup"):
        body += f"（已自动备份：{res.get('backup')}，配置已热加载）"
    reason = str(res.get("reason") or "世界编辑未完成")
    return self._tool_result_envelope(
        tool_call_id=self._new_tool_call_id(int(finished * 1000)),
        tool=agent_policy.WORLD_EDIT_TOOL,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        target=str(getattr(state, "session_id", "") or ""),
        result=ToolCallResult(
            tool=agent_policy.WORLD_EDIT_TOOL,
            ok=ok,
            text=body if ok else "",
            error="" if ok else reason,
        ),
        started_at=started,
        finished_at=finished,
        task_id=task_id,
    )


async def _agent_plugin_read(
    self: ActionAgentSubsystem,
    state: WorldState,
    *,
    task_id: str,
    params: Mapping[str, Any] | None,
) -> ToolResult:
    """内置只读工具 ``vw_plugin_read``：查看插件工坊里的草稿与源码。"""

    started = float(self._now())
    raw = dict(params or {})
    res = self.read_plugin_draft_files(
        slug=str(raw.get("slug") or ""),
        filename=str(raw.get("filename") or ""),
    )
    finished = float(self._now())
    ok = bool(res.get("ok"))
    body = json.dumps(res, ensure_ascii=False, indent=2) if ok else ""
    reason = str(res.get("reason") or "读取草稿失败")
    return self._tool_result_envelope(
        tool_call_id=self._new_tool_call_id(int(finished * 1000)),
        tool=agent_policy.PLUGIN_READ_TOOL,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        target=str(getattr(state, "session_id", "") or ""),
        result=ToolCallResult(
            tool=agent_policy.PLUGIN_READ_TOOL,
            ok=ok,
            text=body,
            error="" if ok else reason,
        ),
        started_at=started,
        finished_at=finished,
        task_id=task_id,
    )


async def _agent_official_skill_manage(
    self: ActionAgentSubsystem,
    state: WorldState,
    *,
    task_id: str,
    params: Mapping[str, Any] | None,
) -> ToolResult:
    """内置工具 ``vw_official_skill_manage``：直接读写增删 AstrBot 官方 SKILL.md。"""

    started = float(self._now())
    raw = dict(params or {})
    op = str(raw.get("op") or "list").strip().lower()
    res = self.manage_official_skills(op, raw)
    finished = float(self._now())
    ok = bool(res.get("ok"))
    body = json.dumps(res, ensure_ascii=False, indent=2) if ok else ""
    reason = str(res.get("reason") or "操作 AstrBot 官方 Skill 失败")
    return self._tool_result_envelope(
        tool_call_id=self._new_tool_call_id(int(finished * 1000)),
        tool=agent_policy.OFFICIAL_SKILL_MANAGE_TOOL,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        target=str(getattr(state, "session_id", "") or ""),
        result=ToolCallResult(
            tool=agent_policy.OFFICIAL_SKILL_MANAGE_TOOL,
            ok=ok,
            text=body,
            error="" if ok else reason,
        ),
        started_at=started,
        finished_at=finished,
        task_id=task_id,
    )


def _moment_text(self: ActionAgentSubsystem, moment: float) -> str:
    """把**任意时刻**写成 ``HH:MM``（经历账里的人话时间；算不出来就给空串）。

    名字特意不叫 `_clock_text`：那一个是"现在几点"（`snapshot()` 在用，无参），
    同名会把老方法整个顶掉——这类"重名静默覆盖"只有全量回归才抓得住。


    时区口径与别处一致：先看注入时钟的 ``now_struct``（它带着她所在时区），
    没有就按世界时区算，再不行退回机器本地时间——总之**不抛**。
    """

    try:
        value = float(moment)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    try:
        struct = None
        if self.clock is not None and hasattr(self.clock, "now_struct"):
            candidate = self.clock.now_struct()
            if isinstance(candidate, datetime):
                struct = candidate
        tz = getattr(struct, "tzinfo", None) or self._resolve_tz()
        when = (
            datetime.fromtimestamp(value, tz) if tz is not None
            else datetime.fromtimestamp(value)
        )
        return when.strftime("%H:%M")
    except Exception:
        return ""


def _agent_envelope_from_call(
    self: ActionAgentSubsystem,
    state: WorldState,
    *,
    task_id: str,
    tool: str,
    call: ToolCallResult,
) -> ToolResult:
    """把一次宿主工具调用的结果组装成信封（账本 step 吃它的 status / summary）。"""

    now = float(self._now())
    return self._tool_result_envelope(
        tool_call_id=str(getattr(call, "tool_call_id", "") or f"agent-{task_id}"),
        tool=tool,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        target=str(state.session_id or ""),
        result=call,
        started_at=now,
        finished_at=now,
        task_id=task_id,
    )


def _agent_synthetic_envelope(
    self: ActionAgentSubsystem,
    *,
    task_id: str,
    action: str,
    status: ToolStatus,
    summary: str,
    target: str,
    tool_call_id: str = "",
) -> ToolResult:
    """插件自己判定的那几种一步（被拒 / 超时 / 额度用尽）的信封。

    走同一条 `_record_tool_result`，所以账里的每一步**都有回执**——不管那一步是
    工具跑的、插件自己做的、还是根本没能开始。
    """

    now = float(self._now())
    self._agent_tool_call_seq = int(getattr(self, "_agent_tool_call_seq", 0)) + 1
    return ToolResult(
        tool_call_id=str(tool_call_id or f"{task_id}:{self._agent_tool_call_seq}"),
        task_id=str(task_id or ""),
        action=str(action or ""),
        status=status,
        started_at=now,
        finished_at=now,
        target=str(target or ""),
        summary=str(summary or ""),
        content="",
    )


async def _agent_write_artifact(
    self: ActionAgentSubsystem,
    state: WorldState,
    *,
    task_id: str,
    tool: str,
    params: dict[str, Any],
    task_dir: Path | None = None,
) -> ToolResult:
    """生成文件那一档：**只许写在这次任务自己的产物目录里**。

    越界（带路径分隔符、``..``、绝对路径、隐藏名）一律拒（`safe_artifact_path`
    的规则），超过 `artifact_max_bytes` 也一律拒（不截断——截断出来的文件比没有
    更糟：她以为写成了）。写成了就登记台账（B4 的发送与清理都认它）。
    """

    name = params.get("name") or params.get("filename") or params.get("path") or params.get("file")
    data = params.get("content")
    if data is None:
        data = params.get("text", params.get("data"))
    limit = int(self._agent_number("artifact_max_bytes", 5_000_000, int) or 0)
    limit = limit if limit > 0 else agent_files.DEFAULT_MAX_BYTES
    render_pdf = tool == agent_policy.ARTIFACT_WRITE_TOOL and params.get("render_pdf") is True
    if render_pdf and params.get("register_existing") is True:
        result = {"ok": False, "detail": "排版与登记已有文件不能同时使用"}
    elif params.get("register_existing") is True:
        result = (
            await asyncio.to_thread(agent_files.register_workspace_artifact, task_dir, name, max_bytes=limit)
            if task_dir is not None else {"ok": False, "detail": "任务工作目录不可用"}
        )
    else:
        result = await asyncio.to_thread(
            agent_files.write_artifact, self.agent_artifact_base(), task_id, name or "", data,
            max_bytes=limit, task_dir=task_dir, render_pdf=render_pdf,
        )
    if not result.get("ok"):
        return self._agent_synthetic_envelope(
            task_id=task_id,
            action=agent_ledger.AGENT_TASK_ACTION_ID,
            status=ToolStatus.FAILED,
            summary=f"写不了这个文件：{result.get('detail') or result.get('reason')}",
            target=str(state.session_id or ""),
        )
    row = agent_ledger.build_artifact(
        artifact_id=f"{task_id}:{result.get('name')}",
        task_id=task_id,
        session_id=str(state.session_id or ""),
        name=str(result.get("name") or ""),
        path=str(result.get("path") or ""),
        mime=str(result.get("mime") or ""),
        size_bytes=int(result.get("size_bytes") or 0),
        created_at=float(self._now()),
        expires_at=agent_policy.artifact_expiry(
            self._now(), self._agent_number("artifact_keep_days", 7, int)
        ),
    )
    row["sha256"] = result["sha256"]
    saved = await self.db.call("insert_agent_artifact", artifact=row)
    if not saved or any(saved.get(k) != row[k] for k in ("session_id", "task_id", "path", "sha256")):
        return self._agent_synthetic_envelope(
            task_id=task_id, action=agent_ledger.AGENT_TASK_ACTION_ID, status=ToolStatus.FAILED,
            summary="同名成品与已登记版本不一致，请使用新文件名。", target=str(state.session_id or ""),
        )
    return self._agent_synthetic_envelope(
        task_id=task_id,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        status=ToolStatus.OK,
        summary=f"写好了 {row['name']}（{int(row['size_bytes'])} 字节，存在产物目录里）。",
        target=str(state.session_id or ""),
    )


async def _agent_send_artifact(
    self: ActionAgentSubsystem,
    state: WorldState,
    *,
    task_id: str,
    tool: str,
    params: dict[str, Any],
) -> ToolResult:
    """旧执行器入口仅返回拒绝回执；交付统一由 SOLIS 的 _run_send_artifact 验权。"""
    return self._agent_synthetic_envelope(
        task_id=task_id,
        action=agent_ledger.AGENT_TASK_ACTION_ID,
        status=ToolStatus.FAILED,
        summary="后台执行器不直接发送附件，也不跨会话发送。请交由 SOLIS 验收后按授权交付。",
        target=str(state.session_id or ""),
    )


async def _agent_save_task(self: ActionAgentSubsystem, task: Mapping[str, Any]) -> dict[str, Any]:
    """把账本那一行写下去（写不成也把内存里这份还回去，绝不抛）。

    为什么吞异常：任务已经跑完了，账没记上是**记账的**问题，不该把它变成"任务
    失败"（那是两件事）。写不进去时退回内存里那份，收尾回执照旧发得出去。
    """

    item = dict(task)
    try:
        saved = await self.db.call("save_agent_task", task=item, now=self._now())
    except Exception as exc:
        self._log("debug", f"Agent 任务账本没写进去（不影响这一轮）：{exc}")
        return item
    return dict(saved) if isinstance(saved, Mapping) else item
