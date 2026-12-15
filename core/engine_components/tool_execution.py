"""工具调用、智能选用、回执与知识采集入口。"""

from __future__ import annotations

from typing import Any
from .. import knowledge_card
from ..json_actions import PlannedAction, extract_json_object
from ..models import ActionDef
from ..ports import ToolCallResult
from ..state import WorldState
from ._base import TickOutcome, _clip_log, _looks_like_argument_error, render_param_text
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


async def _run_tool_calls(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    *,
    outcome: TickOutcome | None = None,
) -> None:
    """按配置顺序调用动作挂着的工具，把结果汇总进 ``action``。"""

    names = self.resolve_tools(definition, state.node_id)
    if str(getattr(definition, "tool_flow", "simple")) == "search":
        # 联网检索形态走自己的流水线（多查询 / 证据 / 读正文 / 补查）
        await self._run_search_flow(
            state, definition, action, names, outcome=outcome
        )
        return
    mode = str(getattr(definition, "tool_mode", "sequence") or "sequence")
    stored = dict(action.get("tool_params") or {})
    texts: list[str] = []
    failed: list[str] = []
    images: list[str] = []
    last_params: dict[str, Any] = {}
    used: list[str] = []
    if mode == "smart" and len(names) > 1:
        await self._run_tools_smart(
            state,
            definition,
            action,
            names,
            outcome=outcome,
            texts=texts,
            failed=failed,
            images=images,
            used=used,
        )
    else:
        for index, name in enumerate(names):
            entry = await self._call_one_tool(
                state,
                definition,
                action,
                name,
                params=dict(stored.get(name) or action.get("params") or {}),
                previous_results="\n\n".join(texts) if index > 0 else "",
                outcome=outcome,
            )
            if self._cancel_aborted(outcome):
                # 取消：这一批工具别再往下调了，失败的也不算"缺参数"
                return
            if entry is None:
                failed.append(f"{name}：缺少参数")
                continue
            call, sent = entry
            used.append(call.tool or name)
            if not last_params:
                last_params = sent
            if call.ok and call.text:
                texts.append(str(call.text))
            elif not call.ok:
                failed.append(f"{call.tool or name}：{call.error or '没有返回结果'}")
            images.extend(getattr(call, "image_urls", None) or [])
            # 结果里带回来的图要发出去（生图这类动作的意义就在这里）：
            # 落点跟着这一步的正文走，别一律塞回这一拍的会话
            attachments = list(getattr(call, "attachments", None) or [])
            landing = self._image_home(outcome, action)
            media_ids = (
                await self.cache_own_media(
                    attachments,
                    pin_ref=self.media_pin_ref(state.session_id),
                    session_id=state.session_id,
                )
                if attachments
                else []
            )
            self._attach_images(
                outcome, attachments, session_id=landing, media_ids=media_ids
            )
            if attachments:
                self._note_own_image(
                    state,
                    str(action.get("intent") or action.get("content") or definition.name),
                    landing,
                    media_ids=media_ids,
                )
            audios = list(getattr(call, "audios", None) or [])
            if audios:
                note = await self._send_tool_audio(
                    state,
                    audios,
                    session_id=landing,
                    what=str(definition.name or ""),
                    outcome=outcome,
                )
                if note:
                    texts.append(note)
            await self._log_tool_outcome(
                state, definition, name, call, outcome=outcome
            )
            if mode == "fallback" and call.ok and (call.text or images):
                # 依次尝试：这一个跑通了就不再碰后面的
                break

    action["tool_names"] = list(names)
    action["tool_name"] = names[-1] if names else ""
    action["tool_used"] = used
    # 只有图片也算拿到结果：不然"生成一张图"这类工具会被当成失败
    action["tool_ok"] = bool(texts or images)
    action["tool_error"] = "；".join(failed)
    if images:
        action["tool_images"] = images
    if texts:
        action["tool_result"] = "\n\n".join(texts)
    elif last_params:
        action.setdefault("params", last_params)


async def _call_one_tool(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    name: str,
    *,
    params: dict[str, Any],
    previous_results: str = "",
    outcome: TickOutcome | None = None,
    echo: bool = True,
) -> tuple[ToolCallResult, dict[str, Any]] | None:
    """准备参数 → 调工具 → 参数报错时再补一次。

    返回 ``(调用结果, 实际参数)``；连必填参数都补不出来时返回 ``None``（跳过这个工具）。
    ``previous_results`` 用于一个动作挂多个工具的场景：把前一个工具的结果给补参模型，
    它才能填出网址、编号这类只有前面才知道的参数。
    """

    intent = str(action.get("intent") or action.get("content") or "")
    if previous_results:
        merged, note = await self.fill_tool_params(
            state,
            definition,
            PlannedAction(type=definition.id, intent=intent),
            tool_name=name,
            params=params,
            previous_results=previous_results,
        )
        if merged:
            params = {**params, **merged}
        missing = self.missing_params_for(name, params)
        if missing:
            await self._log_event(
                state,
                "skip",
                {
                    "action": definition.id,
                    "note": f"工具「{name}」缺少必填参数 {missing}，这次只调了前面的工具"
                    + (f"（{note}）" if note else ""),
                },
                outcome=outcome,
                silent=not echo,
            )
            return None
    got, call = await self._await_cancellable(
        state.session_id,
        self._call_tool(
            definition.id, params, state, tool_name=name,
            execution_session=self._image_home(outcome, action) if outcome else state.session_id,
            subject_hint=intent,
        ),
        what=f"工具 {name}",
        state=state,
    )
    if not got:
        self._abandon_cancelled(state, outcome, f"工具 {name}")
        return None
    if not call.ok and _looks_like_argument_error(call.error):
        # 工具作者把参数写成"可选"、实现里却必须要：拿报错再补一次，只重试一次
        retried, note = await self.fill_tool_params(
            state,
            definition,
            PlannedAction(type=definition.id, intent=intent),
            tool_name=name,
            params=params,
            error_hint=str(call.error or ""),
        )
        if retried:
            retry_params = {**params, **retried}
            await self._log_event(
                state,
                "tool_call",
                {
                    "action": definition.id,
                    "tool": name,
                    "params": dict(retry_params),
                    "note": "按报错补了一次参数" + (f"：{note}" if note else ""),
                },
                outcome=outcome,
                silent=not echo,
            )
            got, again = await self._await_cancellable(
                state.session_id,
                self._call_tool(
                    definition.id, retry_params, state, tool_name=name,
                    execution_session=self._image_home(outcome, action) if outcome else state.session_id,
                    subject_hint=intent,
                ),
                what=f"工具 {name}（补参数重试）",
                state=state,
            )
            if not got:
                self._abandon_cancelled(state, outcome, f"工具 {name}")
                return None
            retry_detail: dict[str, Any] = {
                "action": definition.id,
                "tool": again.tool or name,
                "ok": bool(again.ok),
                "result": _clip_log(again.text),
                "error": again.error,
                # E1：对上权威回执（tool_receipt）用的串联键，纯新增
                "tool_call_id": str(again.tool_call_id or ""),
            }
            if bool(getattr(again, "infrastructure", False)):
                retry_detail["infrastructure"] = True
            await self._log_event(
                state,
                "tool_result",
                retry_detail,
                outcome=outcome,
                silent=not echo,
                tool_call_id=str(again.tool_call_id or ""),
            )
            if again.ok or again.text:
                call = again
                params = retry_params
    await self._log_event(
        state,
        "tool_call",
        {
            "action": definition.id,
            "tool": name,
            "params": dict(params),
            "tool_call_id": str(call.tool_call_id or ""),
        },
        outcome=outcome,
        silent=not echo,
        tool_call_id=str(call.tool_call_id or ""),
    )
    return call, dict(call.params or params)


async def _log_tool_outcome(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    name: str,
    call: ToolCallResult,
    *,
    outcome: TickOutcome | None = None,
    echo: bool = True,
) -> None:
    """工具返回（或失败）写进日志，失败还会记一笔挫败感。

    例外：``call.infrastructure`` 为真的结果（工具一次都没被调用——刚启动还没
    收到过消息 / 工具没注册 / 没有可调用的 handler）**不算她的失败**：不记
    ``tool_failed``、不扣心情，只记一条 ``tool_unavailable``（限流），错误文案
    原样留在 detail 里给模型看。
    """

    infra = bool(getattr(call, "infrastructure", False))
    tool_name = str(call.tool or name)
    if not call.ok:
        if infra:
            await self._log_tool_unavailable(
                state, definition.id, tool_name, str(call.error or "")
            )
        else:
            # 工具没跑成 = 挫败感：这条线上一眼看不见，但确实影响她的心情
            self.dynamics.apply_event(state, "tool_failed", now=self._now())
    recent: dict[str, Any] = {
        "action": definition.id,
        "tool": tool_name,
        "ok": bool(call.ok),
    }
    if infra:
        # recent_events 里也要能看出"这不是她的失败"（变奏闸、调试都读这里）
        recent["infrastructure"] = True
    state.add_event("tool_result", recent)
    detail: dict[str, Any] = {
        "action": definition.id,
        "tool": tool_name,
        "ok": bool(call.ok),
        "result": _clip_log(call.text),
        "error": call.error,
        # E1：对上权威回执（tool_receipt）用的串联键，纯新增
        "tool_call_id": str(call.tool_call_id or ""),
    }
    if infra:
        detail["infrastructure"] = True
    await self._log_event(
        state,
        "tool_result",
        detail,
        outcome=outcome,
        silent=not echo,
        tool_call_id=str(call.tool_call_id or ""),
    )


async def _run_tools_smart(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    names: list[str],
    *,
    outcome: TickOutcome | None = None,
    texts: list[str],
    failed: list[str],
    images: list[str],
    used: list[str],
) -> None:
    """智能选择：让辅助模型按意图挑一个工具，失败先补参、再换下一个。

    每次重问都会把"刚失败的那个"从候选里摘掉，这样它不会反复选中同一个坏工具。
    """

    remaining = list(names)
    while remaining:
        picked, params = await self._pick_tool_for_action(
            state, definition, action, remaining, outcome=outcome
        )
        if picked not in remaining:
            picked, params = remaining[0], {}
        entry = await self._call_one_tool(
            state,
            definition,
            action,
            picked,
            params=dict(params or {}),
            outcome=outcome,
        )
        if self._cancel_aborted(outcome):
            return
        if entry is None:
            failed.append(f"{picked}：缺少参数")
            remaining = [item for item in remaining if item != picked]
            continue
        call, sent = entry
        used.append(call.tool or picked)
        if call.ok and call.text:
            texts.append(str(call.text))
        elif not call.ok:
            failed.append(f"{call.tool or picked}：{call.error or '没有返回结果'}")
        images.extend(getattr(call, "image_urls", None) or [])
        attachments = list(getattr(call, "attachments", None) or [])
        landing = self._image_home(outcome, action)
        media_ids = (
            await self.cache_own_media(
                attachments,
                pin_ref=self.media_pin_ref(state.session_id),
                session_id=state.session_id,
            )
            if attachments
            else []
        )
        self._attach_images(
            outcome, attachments, session_id=landing, media_ids=media_ids
        )
        if attachments:
            self._note_own_image(
                state,
                str(action.get("intent") or action.get("content") or definition.name),
                landing,
                media_ids=media_ids,
            )
        audios = list(getattr(call, "audios", None) or [])
        if audios:
            note = await self._send_tool_audio(
                state,
                audios,
                session_id=landing,
                what=str(definition.name or ""),
                outcome=outcome,
            )
            if note:
                texts.append(note)
        await self._log_tool_outcome(
            state, definition, picked, call, outcome=outcome
        )
        if call.ok and (call.text or images):
            return
        if len(remaining) <= 1:
            return
        # 工具本身不可用才换：参数问题的重试已经在 _call_one_tool 里做过了
        remaining = [item for item in remaining if item != picked]


async def _pick_tool_for_action(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    names: list[str],
    *,
    outcome: TickOutcome | None = None,
) -> tuple[str, dict[str, Any]]:
    """智能选择：一次调用同时挑工具和补参数；挑不出来返回 ("", {})。"""

    if self.helper_llm is None or not names:
        return "", {}
    if not self._tool_param_allowed(state):
        return "", {}
    intent = str(action.get("intent") or action.get("content") or "")
    if not intent:
        intent = self.fallback_intent(definition)
    schemas = self.tool_schemas()
    descriptions = self.available_tools()
    tools = [
        {
            "name": name,
            "description": descriptions.get(name, ""),
            "param_text": render_param_text(schemas.get(name) or {}),
        }
        for name in names
    ]
    system_prompt, prompt = self.prompts.build_tool_choice_prompt(
        tools=tools,
        intent=intent,
        recent_chat=self.chat_context(state),
    )
    reply = await self._ask_judge(state.session_id, system_prompt, prompt)
    self._count_tool_param(state)
    payload = extract_json_object(reply) if reply else None
    if not isinstance(payload, dict):
        return "", {}
    picked = str(payload.get("tool") or "").strip()
    if picked not in names:
        return "", {}
    params = payload.get("params")
    if not isinstance(params, dict):
        params = {}
    await self._log_event(
        state,
        "tool_call",
        {
            "action": definition.id,
            "tool": picked,
            "note": f"智能选择：从 {'、'.join(names)} 里挑了这个",
        },
        outcome=outcome,
    )
    return picked, {
        str(key): value for key, value in params.items() if not str(key).startswith("_")
    }


async def _call_tool(
    self: ActionAgentSubsystem,
    action_id: str,
    params: dict[str, Any],
    state: WorldState,
    tool_name: str = "",
    execution_session: str | None = None,
    task_id: str = "",
    subject_hint: str = "",
) -> ToolCallResult:
    """调用工具，返回结构化结果（成功文本 / 失败原因）。

    **这里就是工具调用的权威边界**：每一次调用都在这里当场产出真正的
    :class:`ToolResult` 回执并落库（``tool_receipt`` + ``tool_call_id`` 列）。
    「没接工具通道」「没解析到工具」「抛异常」「返回空」**都算一次调用**，
    都留下带真实终态的记录——不然账里只剩"她想查天气"这一句，看不出成没成。

    ``task_id``（B3）：一次任务里的多次调用共用同一个任务号，账里能把它们串成
    一串（``ToolResult.task_id`` 这个字段就是为这一天留的）。不传就是空串——
    普通动作路径照旧。

    ``subject_hint``：这一轮**为什么**要调这个工具（动作 intent / 她自己那句问话）。
    只给知识卡当 ``subject`` 用（用户：「查了某个梗什么意思，查完就过去了」）——
    传空也不影响任何既有行为。
    """

    started_at = float(self._now())
    tool_call_id = self._new_tool_call_id(int(started_at * 1000))

    async def record(
        call: ToolCallResult,
        *,
        tool: str = "",
        note_infrastructure: bool = True,
    ) -> ToolCallResult:
        """给这次调用装订身份、写出回执，然后原样返回结果。"""

        call.tool_call_id = tool_call_id
        infra = bool(getattr(call, "infrastructure", False))
        name = str(tool or call.tool or "")
        if infra:
            # 环境没就绪：记一笔（连续三次就把这条路暂时放下），但绝不当成
            # "她的失败"——扣心情、锁变奏闸的是 ``_log_tool_outcome``，那边看标记。
            if note_infrastructure:
                await self.note_tool_infrastructure(
                    state, action_id, name, str(call.error or "")
                )
        else:
            # 成功或真失败都说明这条路是通的，连续计数清零
            self.clear_tool_infrastructure(state, action_id, name)
        envelope = self._tool_result_envelope(
            tool_call_id=tool_call_id,
            tool=name,
            action=str(action_id or ""),
            target=str(getattr(state, "session_id", "") or ""),
            result=call,
            started_at=started_at,
            finished_at=float(self._now()),
            task_id=task_id,
        )
        await self._record_tool_result(
            state,
            envelope,
            tool=name,
            params=params,
            infrastructure=infra,
        )
        # 知识卡：**真拿到结果**的搜索类工具才写一张（用户：查过的事要记得）。
        # 放在回执之后、原样返回之前：写卡失败只记一条 WARN，绝不影响这次调用。
        try:
            await self._capture_knowledge(
                state,
                tool=name,
                params=params,
                call=call,
                subject_hint=subject_hint,
            )
        except Exception as exc:  # noqa: BLE001 - 记知识不许挡住工具结果
            self._log("warning", f"知识卡没记下来：{type(exc).__name__}: {exc}")
        return call

    has_am_fn = getattr(self, "has_aftermath", None)
    get_am_fn = getattr(self, "active_aftermath", None)
    if callable(has_am_fn) and callable(get_am_fn) and has_am_fn(state, "lock_search"):
        probe = f"{action_id} {tool_name}".lower()
        if (
            action_id in ("search_web", "read_web_page")
            or knowledge_card.is_search_tool(str(tool_name or ""))
            or any(
                tok in probe
                for tok in (
                    "web_search",
                    "search_web",
                    "web_fetch",
                    "fetch_url",
                    "read_web",
                    "browse",
                    "tavily",
                    "duckduckgo",
                    "google_search",
                    "bing_search",
                    "serp",
                    "http_get",
                )
            )
        ):
            am = get_am_fn(state, "lock_search") or {}
            reason = str(am.get("label") or "眼下上不了网")
            return await record(
                ToolCallResult(
                    ok=False,
                    error=f"现在没法上网查资料（{reason}）",
                    tool=str(tool_name or action_id),
                    params=dict(params or {}),
                    infrastructure=True,
                ),
                tool=str(tool_name or action_id),
                note_infrastructure=False,
            )
    if self.tools is None:
        return await record(ToolCallResult(ok=False, error="没有可用的工具通道"))
    chosen = self.resolve_tool(action_id, state.node_id, tool_name)
    if not chosen:
        return await record(ToolCallResult(ok=False, error="没有解析到可用工具"))
    blocked = self.tool_infrastructure_blocked(state, action_id, chosen)
    if blocked:
        # 这条路刚连续因为"环境没就绪"没跑起来：先别硬撞（工具本身没毛病，
        # 只是这会儿没上下文），换条路去做别的。不再计入熔断计数。
        return await record(
            ToolCallResult(
                ok=False,
                error=blocked,
                tool=chosen,
                params=dict(params or {}),
                infrastructure=True,
            ),
            tool=chosen,
            note_infrastructure=False,
        )
    try:
        result = await self.tools.call_tool(
            chosen, dict(params or {}),
            state.session_id if execution_session is None else execution_session,
        )
    except Exception as exc:
        self._log("warning", f"工具 {chosen} 调用失败: {exc}")
        self.note_tool_result(chosen, ok=False, error=str(exc))
        return await record(
            ToolCallResult(ok=False, error=str(exc), tool=chosen), tool=chosen
        )
    if isinstance(result, ToolCallResult):
        if not result.tool:
            result.tool = chosen
        if not result.params:
            result.params = dict(params or {})
        # 成功就清掉失败计数；"工具坏了"的失败才计入熔断
        self.note_tool_result(
            chosen, ok=bool(result.ok), error=str(result.error or "")
        )
        return await record(result, tool=chosen)
    # 兼容返回纯字符串的实现
    text = str(result or "").strip()
    if not text:
        self.note_tool_result(chosen, ok=False, error="工具返回了空结果")
        return await record(
            ToolCallResult(
                ok=False,
                error="工具返回了空结果",
                tool=chosen,
                params=dict(params or {}),
            ),
            tool=chosen,
        )
    self.note_tool_result(chosen, ok=True)
    return await record(
        ToolCallResult(ok=True, text=text, tool=chosen, params=dict(params or {})),
        tool=chosen,
    )
