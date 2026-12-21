"""工具选择、可用性、熔断和参数准备。"""

from __future__ import annotations

from typing import Any
from ..json_actions import PlannedAction, extract_json_object
from ..models import ActionDef, GLOBAL_SEARCH_TOOL
from ..state import WorldState
from ..tool_policy import is_self_send_tool
from ._base import TickOutcome, _clip_text, _looks_like_tool_broken, render_param_text
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def _tool_exists(self: ActionAgentSubsystem, name: str) -> bool:
    return name in self.available_tools()


def _tool_breaker(self: ActionAgentSubsystem, name: str) -> dict[str, Any]:
    return self._tool_failures.setdefault(
        str(name or ""), {"count": 0, "until": 0.0, "reason": ""}
    )


def tool_unavailable_reason(self: ActionAgentSubsystem, name: str) -> str:
    """这个工具现在是不是被熔断了；返回剩余秒数的说明，空串表示可用。"""

    record = self._tool_failures.get(str(name or ""))
    if not record:
        return ""
    until = float(record.get("until") or 0.0)
    if until <= 0:
        return ""
    left = until - self._now()
    if left <= 0:
        # 退避到期：放一次试探（half-open），成功就会清零
        record["until"] = 0.0
        return ""
    return f"刚失败过，{int(left)} 秒后再试（{_clip_text(record.get('reason'), 60)}）"


def tool_breaker_state(self: ActionAgentSubsystem) -> list[dict[str, Any]]:
    """当前被熔断的工具（编辑器里显示 + 手动解除用）。"""

    now = self._now()
    items: list[dict[str, Any]] = []
    for name, record in self._tool_failures.items():
        until = float(record.get("until") or 0.0)
        if until <= now:
            continue
        items.append(
            {
                "tool": name,
                "seconds_left": int(until - now),
                "fails": int(record.get("count") or 0),
                "reason": _clip_text(record.get("reason"), 80),
            }
        )
    return sorted(items, key=lambda item: item["seconds_left"], reverse=True)


def reset_tool_breakers(self: ActionAgentSubsystem, name: str = "") -> int:
    """解除熔断：给名字就清这一个，留空清全部（配置一改就全清）。"""

    if name:
        record = self._tool_failures.pop(str(name), None)
        return 1 if record else 0
    count = len(self._tool_failures)
    self._tool_failures.clear()
    return count


def note_tool_result(self: ActionAgentSubsystem, name: str, *, ok: bool, error: str = "") -> None:
    """记一次工具调用的结果，决定要不要熔断。"""

    key = str(name or "")
    if not key:
        return
    if ok:
        # 成功即清零：这也是"暂不可用"最主要的自动解除方式
        self._tool_failures.pop(key, None)
        return
    if not _looks_like_tool_broken(error):
        return
    record = self._tool_breaker(key)
    record["count"] = int(record.get("count") or 0) + 1
    record["reason"] = str(error or "")
    if record["count"] >= self.TOOL_BREAK_AFTER:
        backoff = self.TOOL_BREAK_BASE_SECONDS * (2 ** (record["count"] - self.TOOL_BREAK_AFTER))
        record["until"] = self._now() + min(self.TOOL_BREAK_MAX_SECONDS, backoff)


def _tool_infra_key(self: ActionAgentSubsystem, state: WorldState, action_id: str, tool: str) -> str:
    session = str(getattr(state, "session_id", "") or "")
    return "\x1f".join((session, str(action_id or ""), str(tool or "")))


def tool_infrastructure_blocked(self: ActionAgentSubsystem, state: WorldState, action_id: str, tool: str) -> str:
    """这条链路是不是因为环境反复没就绪被暂时放下了；返回说明，空串表示可以试。"""

    record = self._tool_infra_failures.get(self._tool_infra_key(state, action_id, tool))
    if not record:
        return ""
    until = float(record.get("until") or 0.0)
    if until <= 0:
        return ""
    left = until - self._now()
    if left <= 0:
        # 到期：放一次试探，成功或真失败都会清掉这笔账
        record["until"] = 0.0
        record["count"] = 0
        return ""
    return (
        f"这条路连续 {int(record.get('count') or 0)} 次因为环境没就绪没跑起来"
        f"（{_clip_text(record.get('reason'), 60)}），{int(left)} 秒后再试，"
        "现在先做别的"
    )


async def note_tool_infrastructure(
    self: ActionAgentSubsystem, state: WorldState, action_id: str, tool: str, reason: str = ""
) -> bool:
    """记一次"环境没就绪"。返回是否刚刚被暂时放下。"""

    key = self._tool_infra_key(state, action_id, tool)
    record = self._tool_infra_failures.setdefault(
        key, {"count": 0, "until": 0.0, "reason": ""}
    )
    record["count"] = int(record.get("count") or 0) + 1
    record["reason"] = str(reason or "")
    now = self._now()
    tripped = False
    if record["count"] >= self.TOOL_INFRA_BREAK_AFTER and float(record.get("until") or 0.0) <= now:
        record["until"] = now + self.TOOL_INFRA_BREAK_SECONDS
        tripped = True
    await self._log_tool_unavailable(
        state,
        action_id,
        tool,
        reason,
        breaker=bool(float(record.get("until") or 0.0) > now),
    )
    return tripped


def clear_tool_infrastructure(self: ActionAgentSubsystem, state: WorldState, action_id: str, tool: str) -> None:
    """成功或真失败都说明这条路是通的，把"环境没就绪"的连续计数清掉。"""

    self._tool_infra_failures.pop(self._tool_infra_key(state, action_id, tool), None)


async def _log_tool_unavailable(
    self: ActionAgentSubsystem,
    state: WorldState,
    action_id: str,
    tool: str,
    reason: str = "",
    *,
    breaker: bool = False,
) -> bool:
    """写一条 ``tool_unavailable`` 事件（同会话同工具 10 分钟内只写一条）。"""

    session = str(getattr(state, "session_id", "") or "")
    key = (session, str(tool or ""))
    now = self._now()
    last = float(self._tool_infra_logged.get(key, 0.0))
    if now - last < self.TOOL_INFRA_EVENT_WINDOW_SECONDS:
        return False
    self._tool_infra_logged[key] = now
    if len(self._tool_infra_logged) > 256:
        cutoff = now - self.TOOL_INFRA_EVENT_WINDOW_SECONDS
        for item, when in list(self._tool_infra_logged.items()):
            if when < cutoff:
                self._tool_infra_logged.pop(item, None)
    detail: dict[str, Any] = {
        "action": str(action_id or ""),
        "tool": str(tool or ""),
        "session": session,
        "reason": _clip_text(reason, 200),
    }
    if breaker:
        detail["breaker"] = True
        detail["seconds"] = int(self.TOOL_INFRA_BREAK_SECONDS)
    try:
        await self._log_event(state, "tool_unavailable", detail, silent=True)
    except Exception:
        return False
    return True


def _tool_hint(self: ActionAgentSubsystem, limit: int = 8) -> str:
    """给「缺少工具」的报错补上"现在到底有哪些工具"，方便用户自己改配置。"""

    names = sorted(self.available_tools())
    if not names:
        return "（AstrBot 里当前没有注册任何工具）"
    shown = "、".join(names[:limit])
    if len(names) > limit:
        shown += f" 等 {len(names)} 个"
    return f"（当前可用工具：{shown}）"


def resolve_tool(self: ActionAgentSubsystem, action_id: str, node_id: str = "", tool_name: str = "") -> str:
    """这个动作最终会用哪个工具。

    工具型动作必须显式指定工具：名字已注册、且不是「直发消息」类工具才算可用。
    """

    name = str(tool_name or "").strip()
    if not name:
        return ""
    if not self._tool_exists(name):
        return ""
    if is_self_send_tool(name):
        # 别静默跳过：被挡下来的如果是出图这类工具，图只能等别的路径补发，
        # 落点就跟正文分家了——至少留一条日志，排查时有迹可循
        self._log("debug", f"工具「{name}」是直发消息类，插件不调用它")
        return ""
    if self.tool_unavailable_reason(name):
        # 刚连续失败过：退避期内不再用它（到点会自动放行试探）
        return ""
    return name


def resolve_tool_prefix(self: ActionAgentSubsystem, tool_name: str) -> str:
    """按前缀找一个装了的工具：``web_search`` 能对上官方的 ``web_search_tavily``。

    只用在"只配了一个工具"的动作上：用户明确挑了哪几个工具的多工具链不做替换。
    """

    wanted = str(tool_name or "").strip().lower()
    if len(wanted) < 5:
        return ""
    for installed in sorted(self.available_tools()):
        if is_self_send_tool(installed):
            continue
        if str(installed).lower().startswith(wanted):
            return str(installed)
    return ""


def global_search_tools(self: ActionAgentSubsystem, definition: ActionDef | None = None, node_id: str = "") -> list[str]:
    """全局「联网搜索」里配的那些工具（已经解析成 AstrBot 里真实注册的名字）。

    动作上写 `@global_search` 就是引用这里：它自己不记工具名，只借全局那份配置。
    """

    names = list(
        self.search_option(definition, "tool_names", []) if definition is not None else []
    ) or []
    if definition is None:
        # 没有动作上下文时（仪表盘/日志），直接读全局配置
        config = getattr(self.world, "search", None)
        names = list(getattr(config, "tool_names", []) or [])
    result: list[str] = []
    for name in names:
        chosen = (
            self.resolve_tool(definition.id, node_id, name) if definition is not None else ""
        ) or self.resolve_tool_prefix(name)
        if chosen and chosen not in result:
            result.append(chosen)
    return result


def resolve_tools(self: ActionAgentSubsystem, definition: ActionDef, node_id: str = "") -> list[str]:
    """这个动作最终会用到的工具：配了几个就返回几个，按配置顺序。

    ``tool_names`` 一个都没装时才轮到 ``tool_fallbacks``（内置搜索 / 查天气用得上），
    那时只取备选里第一个装了的——同一个意思的工具没必要挨个调一遍。
    """

    names = definition.tool_list()
    if GLOBAL_SEARCH_TOOL in names:
        # 只声明"我要联网搜索"：具体工具名由全局配置一处决定
        return self.global_search_tools(definition, node_id)
    if not names and str(getattr(definition, "tool_flow", "") or "").strip() == "search":
        # 旧世界配置里 search_web 的 tool_names 为空时，自动回落跟随全局联网搜索工具
        global_tools = self.global_search_tools(definition, node_id)
        if global_tools:
            return global_tools
    result: list[str] = []
    for name in names:
        chosen = self.resolve_tool(definition.id, node_id, name)
        if chosen and chosen not in result:
            result.append(chosen)
    if result:
        return result
    # 只配了一个工具的动作允许按前缀找（官方搜索工具叫 web_search_tavily 这种）
    allow_prefix = len(names) <= 1
    if allow_prefix:
        for name in names:
            chosen = self.resolve_tool_prefix(name)
            if chosen:
                return [chosen]
    for name in definition.tool_fallbacks or []:
        chosen = self.resolve_tool(definition.id, node_id, name) or (
            self.resolve_tool_prefix(name) if allow_prefix else ""
        )
        if chosen and chosen not in result:
            result.append(chosen)
            break
    return result


async def fill_tool_params(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: PlannedAction,
    *,
    tool_name: str = "",
    params: dict[str, Any] | None = None,
    previous_results: str = "",
    error_hint: str = "",
    extra_rules: str = "",
) -> tuple[dict[str, Any], str]:
    """把「她想干什么」翻译成工具需要的参数字典。

    返回 ``(params, note)``：note 非空表示没补全（原因），调用方据此决定跳过还是硬着头皮调。
    相同工具 + 相同意图会命中缓存，不会反复请求。

    ``previous_results`` 用于一个动作挂了多个工具的场景：把它传给补全模型，
    后面的工具就能用上前一个工具查回来的内容（例如先搜到网址、再去抓正文）。
    ``error_hint`` 是上一次调用报的错：带着它再补一次，能救回"schema 写可选、
    实现却必须要"这类工具。
    """

    base = dict(params if params is not None else (action.params or {}))
    chosen = self.resolve_tool(
        definition.id, state.node_id, tool_name or definition.tool_name
    )
    if not chosen or self.helper_llm is None:
        return {}, ""
    missing = self.missing_params_for(chosen, base)
    unfilled = self.unfilled_params(chosen, base)
    if not missing and not unfilled and not previous_results and not error_hint:
        # 已经齐了就不用问模型；但带了"上一个工具的结果"时是有意重算，必须再问一次
        return {}, ""
    intent = (action.intent or action.content or "").strip()
    if not intent:
        # 日程里的步骤没有"想干什么"这一栏：用动作自己的说明兜一句，
        # 否则这条工具动作到点就只会被跳过。
        intent = self.fallback_intent(definition)
    cache_key = (chosen, intent)
    # 带了上一个工具的结果、或者带了报错时都是"有意重算"，不吃缓存
    cached = (
        None
        if (previous_results or error_hint)
        else self._filled_params.get(cache_key)
    )
    if cached:
        return dict(cached), ""
    if not self._tool_param_allowed(state):
        return {}, "本小时的工具参数补全次数已用完"

    schema = self.tool_schemas().get(chosen) or {}
    description = self.available_tools().get(chosen, "")
    system_prompt, prompt = self.prompts.build_tool_params_prompt(
        tool_name=chosen,
        tool_description=description,
        param_text=render_param_text(schema),
        intent=intent,
        recent_chat=self.chat_window(state),
        previous_results=previous_results,
        error_hint=error_hint,
        extra_rules=extra_rules,
    )
    # 参数补全也是一次大模型调用：调用方常常正拿着世界状态锁直接 await 这里，
    # 模型慢的时候世界时钟和网页操作会一起卡住。让出锁再拿回来（没拿锁时是空壳）。
    async with self.state_lock_yielded(state):
        reply = await self._ask_judge(state.session_id, system_prompt, prompt)
    self._count_tool_param(state)
    if reply is None:
        return {}, "参数补全模型调用失败"
    payload = extract_json_object(reply)
    if not isinstance(payload, dict):
        return {}, "参数补全模型没有返回合法 JSON"
    filled = {
        str(key): value
        for key, value in payload.items()
        if not str(key).startswith("_")
    }
    if not filled:
        return {}, "参数补全模型没有给出参数"
    given = {k: v for k, v in base.items() if v not in ("", None)}
    # 平时以调用方给的参数为准；带上了上一个工具的结果时，以模型新给的为准（覆盖之前猜的）
    merged = {**given, **filled} if previous_results else {**filled, **given}
    still_missing = self.missing_params_for(chosen, merged)
    if still_missing:
        return {}, f"仍缺少参数 {still_missing}"
    if not previous_results:
        self._filled_params[cache_key] = dict(merged)
    if len(self._filled_params) > 200:
        self._filled_params.clear()
    return merged, ""


def _tool_param_allowed(self: ActionAgentSubsystem, state: WorldState) -> bool:
    hour = int(self._now() // 3600)
    if state.tool_param_hour_marker != hour:
        state.tool_param_hour_marker = hour
        state.tool_param_count_hour = 0
    return state.tool_param_count_hour < int(self.world.limits.max_tool_param_per_hour)


def _count_tool_param(state: WorldState) -> None:
    state.tool_param_count_hour = int(state.tool_param_count_hour) + 1


def _act_get(action: Any, key: str, default: Any = None) -> Any:
    """待执行动作有两种形态（PlannedAction / 运行中的 dict），统一读法。"""

    if isinstance(action, dict):
        return action.get(key, default)
    return getattr(action, key, default)


def _act_set(action: Any, key: str, value: Any) -> None:
    if isinstance(action, dict):
        action[key] = value
    else:
        setattr(action, key, value)


async def _prepare_tool_action(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: Any,
    outcome: TickOutcome,
) -> bool:
    """工具型动作动手前的准备：确认工具可用，并把每个工具的参数补齐。

    返回 ``False`` 表示这次跑不了（跳过原因已经记进日志）。补好的参数写在
    ``action.tool_params``（工具名 -> 参数字典），执行时按顺序逐个调用。
    """

    names = self.resolve_tools(definition, state.node_id)
    if not names:
        picked = "、".join(definition.tool_candidates())
        if GLOBAL_SEARCH_TOOL in definition.tool_list():
            reason = (
                "这个动作写着「用全局联网搜索」，可「设置 → 联网搜索」里还没配工具"
                "（配一个 tavily / bocha 之类的搜索工具就行）"
            )
        elif not picked:
            reason = "工具型动作必须选一个工具，这个动作还没选"
        elif is_self_send_tool(definition.tool_list()[0] if definition.tool_list() else ""):
            reason = (
                f"「{definition.tool_list()[0]}」是直发消息的工具，"
                "插件不会调用（会绕过回复管线）"
            )
        else:
            reason = f"选的工具「{picked}」在 AstrBot 里没注册{self._tool_hint()}"
        outcome.notes.append(f"工具动作 {definition.id} 找不到可用工具，已跳过")
        await self._log_event(
            state,
            "skip",
            {
                "action": definition.id,
                "note": f"工具动作「{definition.name or definition.id}」找不到可用工具：{reason}",
            },
            outcome=outcome,
        )
        return False

    # 用户在动作里配好的固定参数（例如查天气固定 city=武汉）先铺底，
    # 大模型这一轮写出来的参数覆盖在它上面。
    base = self._action_base_params(definition, action)
    if str(getattr(definition, "tool_flow", "simple")) == "search":
        # 检索型动作不在这一步补参数：查询词和参数在真正调用时按查询逐条生成
        # （见 ``_run_search_flow``），这里只把这一轮要查什么定下来。
        self._act_set(action, "queries", self._explicit_queries(definition, action))
        self._act_set(action, "tool_params", {})
        self._act_set(action, "params", dict(base))
        return True
    stored: dict[str, dict[str, Any]] = {}
    for index, name in enumerate(names):
        # 大模型写出来的参数只当第一个工具的，其余工具由辅助模型按各自定义补
        params = dict(base) if index == 0 else {}
        missing = self.missing_params_for(name, params)
        unfilled = self.unfilled_params(name, params)
        note = ""
        if missing or unfilled:
            filled, note = await self.fill_tool_params(
                state, definition, action, tool_name=name, params=params
            )
            if filled:
                params = {**params, **filled}
            missing = self.missing_params_for(name, params)
        if missing:
            outcome.notes.append(
                f"工具动作 {definition.id} 缺少必填参数 {missing}，已跳过"
                + (f"（{note}）" if note else "")
            )
            await self._log_event(
                state,
                "skip",
                {
                    "action": definition.id,
                    "note": (
                        f"工具动作「{definition.id}」缺少必填参数 {missing}"
                        + (f"：{note}" if note else "")
                    ),
                },
                outcome=outcome,
            )
            return False
        stored[name] = params

    self._act_set(action, "tool_params", stored)
    self._act_set(action, "params", dict(stored.get(names[0]) or {}))
    return True


def _action_base_params(self: ActionAgentSubsystem, definition: ActionDef, action: Any) -> dict[str, Any]:
    """动作上配的固定参数打底，这一轮模型给的参数覆盖在它上面。"""

    fixed: dict[str, Any] = {}
    for key, spec in (definition.params or {}).items():
        value = getattr(spec, "value", "")
        if isinstance(value, str) and value.strip():
            fixed[str(key)] = value.strip()
    return {**fixed, **dict(self._act_get(action, "params", {}) or {})}
