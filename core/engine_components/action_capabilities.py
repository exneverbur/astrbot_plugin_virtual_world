"""动作注册表视图、能力索引和只读查询。"""

from __future__ import annotations

import json
from typing import Any
from ..action_discovery import (
    build_view as build_discovery_view,
    build_views as build_discovery_views,
    discovery_input_hash,
    is_locked as discovery_field_locked,
)
from ..action_registry import (
    CONFLICT_EXT_SHADOWED,
    ActionRegistry,
    build_registry_from_host,
    definition_revision as registry_definition_revision,
    source_label as registry_source_label,
)
from .. import agent_tasks as agent_ledger
from .. import agent_capabilities
from .. import action_purpose
from ..json_actions import PlannedAction
from ..models import NodeDef
from ..prompt import (
    CAPABILITY_INDEX_MAX_CHARS,
    CAPABILITY_INDEX_MAX_CONSTRAINTS,
    INSPECT_CAPABILITY_ACTION_ID,
    CapabilityIndex,
    render_capability_index,
    render_grouped_capability_index,
)
from ..state import WorldState
from ._base import (
    _engine_override,
    CAPABILITY_INSPECT_MAX_CHARS,
    TickOutcome,
    _pick_switch,
    _registry_available_in,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def _switch_is_on(self: ActionAgentSubsystem, value: Any) -> bool:
    """世界配置里的开关：**只有 ``True`` 才算开**（与 B3 的 ``is True`` 同一套口径）。

    实现就是 :func:`_pick_switch`（模块级函数，方便单测与别的模块共用口径）。
    """

    return _pick_switch(value)


def _inspect_capability_enabled(self: ActionAgentSubsystem) -> bool:
    """只读详情入口的独立开关（默认 ``False``；读不到也是关）。"""

    try:
        agent = self.agent_config()
        return self._switch_is_on(getattr(agent, "inspect_capability_enabled", False))
    except Exception:
        return False


def _inspect_action_ids(self: ActionAgentSubsystem, blocked: set[str] | None = None) -> set[str]:
    """解析白名单里那一个 ``inspect_capability``（开关关着 = 空集）。

    与 ``agent_task`` 同一口径：**不看配额**——额度用尽也要能解析进来，好让她
    拿到一句中文回绝，而不是动作凭空消失。
    """

    if INSPECT_CAPABILITY_ACTION_ID in (blocked or set()):
        return set()
    return {INSPECT_CAPABILITY_ACTION_ID} if self._inspect_capability_enabled() else set()


def _inspect_prompt_action_ids(self: ActionAgentSubsystem, blocked: set[str] | None = None) -> set[str]:
    """提示词里广告不广告它（这里与解析白名单同一条判据，不额外收口）。

    为什么不再按"有没有动作可查"收一层：动作库空不空由配置决定，而"她能不能
    查"是**开关**决定的事——多一层条件会让"开着却什么都不出现"变得难解释。
    """

    return self._inspect_action_ids(blocked)


def action_registry_view(self: ActionAgentSubsystem) -> ActionRegistry | None:
    """当前世界的动作注册表视图（A2）；认不出回 ``None``（调用方按"没有索引"处理）。

    缓存策略见 :attr:`_capability_index_cache`：定义对象在两次 ``reload_config``
    之间不会变，所以按 reload 失效一次就够，不必每轮重算 70 多条哈希。
    """

    world = getattr(self, "world", None)
    if world is None:
        return None
    cached = self._capability_index_cache
    if cached is not None and cached[0] == self._capability_index_revision:
        return cached[1]
    try:
        extensions = getattr(self, "extensions", None)
        registry = build_registry_from_host(world, extensions)
    except Exception as exc:
        self._log_throttled("debug", "capability:registry", f"动作注册表建不出来：{exc}")
        return None
    self._capability_index_cache = (self._capability_index_revision, registry)
    return registry


def _capability_views(self: ActionAgentSubsystem, registry: ActionRegistry) -> list[Any]:
    """这一份世界的发现视图（A3 的 ``build_views`` 结果），**按配置版本缓存**。

    视图只由定义决定，与"她在哪个地点 / 这一轮挡掉谁"无关；而定义在两次
    ``reload_config`` 之间不会变（用户改配置与后台写回都走"存盘 + reload"）。
    所以按版本缓存是安全的，而且省掉每轮对几十条动作重算输入指纹的那一笔开销
    （离线测量里那是渲染耗时的主要来源）。
    """

    cached = self._capability_views_cache
    if cached is not None and cached[0] == self._capability_index_revision:
        return cached[1]
    views = build_discovery_views(registry)
    self._capability_views_cache = (self._capability_index_revision, views)
    return views


def _host_tool_status(self: ActionAgentSubsystem) -> tuple[dict[str, str], str]:
    """宿主工具清单 + **状态**：``(名字 -> 描述, "ok" | "unknown")``。

    为什么单独问一次而不用 :meth:`available_tools`：那个方法把异常吞成空表，
    "宿主里一个工具都没有"与"根本拿不到清单"在它那里长得一模一样。而索引里这两句
    话必须分开说（外部状态未知时**不许**显示成"依赖就绪"，设计 §11.3 A6 第 4 条）。
    """

    if self.tools is None:
        return ({}, "unknown")
    try:
        infos = list(self.tools.list_tools())
    except Exception:
        return ({}, "unknown")
    names: dict[str, str] = {}
    for info in infos:
        try:
            names[str(getattr(info, "name", "") or "")] = str(
                getattr(info, "description", "") or ""
            )
        except Exception:
            continue
    names.pop("", None)
    return (names, "ok")


def _capability_dependency_text(
    self: ActionAgentSubsystem,
    definition: Any,
    node_id: str,
    *,
    tool_names: dict[str, str] | None = None,
    tool_status: str = "unknown",
) -> str:
    """这条动作的**外部依赖状态**（一句中文；确认可用时回空串）。

    三档只报"不确定 / 不可用"两种，确认可用时闭嘴（省字符）：

    * 工具型：宿主清单拿不到 → 「依赖状态未知」；清单里没有 → 「依赖不可用」；
      被熔断中 → 「依赖暂时不可用」。**绝不因为"我们查不到"就写成可用**；
    * 指令型：没有指令通道 → 「依赖不可用」；有通道也**没法证明**宿主注册了这条
      指令（`CommandPort` 只有 `trigger`）→ 如实写「能不能用要到触发时才知道」；
    * 其它：空串（世界内的动作不依赖外部状态）。
    """

    try:
        level = str(getattr(definition, "llm_level", "") or "")
    except Exception:
        return ""
    if level == "tool":
        declared: list[str] = []
        getter = getattr(definition, "tool_candidates", None)
        if callable(getter):
            try:
                declared = [str(item).strip() for item in getter() if str(item).strip()]
            except Exception:
                declared = []
        if not declared:
            declared = [
                str(item).strip()
                for item in (getattr(definition, "tool_names", None) or [])
                if str(item).strip()
            ]
        if not declared:
            declared = [
                str(item).strip()
                for item in (getattr(definition, "tool_fallbacks", None) or [])
                if str(item).strip()
            ]
        if not declared:
            return "（依赖不可用：工具型动作没有绑定任何工具，执行会失败）"
        wanted = "、".join(declared[:3])
        if tool_status != "ok":
            # **状态未知绝不写成可用**：这一档最容易出的错就是"查不到 → 当就绪"
            return f"（依赖状态未知：拿不到宿主工具清单，{wanted} 到底能不能用没人知道）"
        broken = [
            item
            for item in declared
            if item in (tool_names or {})
            and str(self.tool_unavailable_reason(item) or "").strip()
        ]
        if broken:
            # 熔断要先判：``resolve_tools`` 会把正在退避的工具直接滤掉，先看它就会
            # 把"暂时不可用"说成"宿主里没有"，两句话对用户是两件事
            return f"（依赖暂时不可用：{'、'.join(broken)} 刚失败过，正在退避）"
        if any(item in (tool_names or {}) for item in declared):
            # 名字在宿主清单里、也没被熔断：**这就是"可用"**。不再去问
            # ``resolve_tools``（它内部会为每条动作再拉一次宿主工具清单）——
            # 渲染索引在一拍里要对几十条动作判依赖，重复问宿主纯属浪费。
            return ""
        try:
            resolved = list(self.resolve_tools(definition, node_id))
        except Exception:
            resolved = []
        if not resolved:
            return f"（依赖不可用：宿主里现在没有能用的「{wanted}」）"
        return ""
    if level == "command":
        if self.commands is None:
            return "（依赖不可用：宿主里没有可用的指令通道）"
        command = str(getattr(definition, "trigger_command", "") or "").strip()
        if not command:
            return "（依赖不可用：指令型动作没有配置指令名）"
        return f"（依赖是否可用要到触发「{command}」时才知道，事前无法核对）"
    return ""


def _capability_index_rows(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    hidden: set[str] | None = None,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]], dict[str, Any]]:
    """筛出这一轮的动作索引条目：``(排好序的条目, 被排除的条目, 记账)``。

    ``条目`` = ``(动作 id, 一行文本)``，优先级从高到低。排除项**一定带原因**
    （``"disabled"`` / ``"not_here"`` / ``"time"`` / ``"hidden"`` / ``"no_registry"``），
    绝不静默消失。
    """

    registry = self.action_registry_view()
    meta: dict[str, Any] = {
        "total": 0,
        "kept": 0,
        "conflicts": [],
        "notes": [],
    }
    if registry is None:
        return ([], [], meta)
    try:
        views = self._capability_views(registry)
    except Exception as exc:  # pragma: no cover - 视图层是纯计算，兜底只为不炸这一轮
        self._log_throttled("debug", "capability:views", f"发现视图建不出来：{exc}")
        return ([], [], meta)
    node_id = str(getattr(node, "id", "") or getattr(state, "node_id", "") or "")
    blocked = {str(item) for item in (hidden or set())}
    remote_allowed = bool(getattr(self.world, "remote_action_travel", True))
    tools, tool_status = self._host_tool_status()
    ranked: list[tuple[tuple[int, int, str], str, str]] = []
    excluded: list[tuple[str, str]] = []
    for view in views:
        meta["total"] += 1
        action_id = str(view.action_id or "")
        entry = registry.effective_entry(action_id)
        definition = getattr(entry, "definition", None)
        if definition is None:
            excluded.append((action_id, "no_definition"))
            continue
        live = self._live_definition(action_id)
        if (
            live is not None
            and live is not definition
            and getattr(live, "discovery", None)
            != getattr(definition, "discovery", None)
        ):
            # ⚠️ A2 的注册表在"用户那份与内置默认只差派生字段"时交回的是**默认对象**
            # （它按去掉 `discovery` 的载荷判等，那是版本口径的正确做法），而
            # `discovery` 只写在用户那份上——直接用它，后台刚写回的简述在视图里
            # 就是空的（离线联调实测：写回成功、索引里仍显示"简述需要展开"）。
            # 所以这里**换回当前世界里的活对象**再建视图；身份与冲突仍按 A2 的。
            # 只在"两边的派生信息真的不一样"时才重建：绝大多数动作没有派生信息，
            # 每次都为它们重算一遍指纹纯属白花钱（离线测量里量到过这一笔）。
            definition = live
            view = build_discovery_view(
                live, identity=entry.identity, action_id=action_id
            )
        if action_id in blocked:
            excluded.append((action_id, "hidden"))
            continue
        if not bool(getattr(definition, "enabled", True)):
            excluded.append((action_id, "disabled"))
            continue
        if not self._action_usable_now(definition):
            excluded.append((action_id, "time"))
            continue
        here = _registry_available_in(entry, node_id)
        if here and str(getattr(definition, "scope", "global")) == "node":
            rank = self.CAPABILITY_INDEX_RANK_HERE
        elif here and bool(getattr(definition, "builtin", False)):
            rank = self.CAPABILITY_INDEX_RANK_INNATE
        elif here:
            rank = self.CAPABILITY_INDEX_RANK_GLOBAL
        elif remote_allowed and self._nearest_node_with_action(node_id, definition):
            rank = self.CAPABILITY_INDEX_RANK_REMOTE
        else:
            excluded.append((action_id, "not_here"))
            continue
        try:
            priority = int(getattr(definition, "priority", 5) or 0)
        except (TypeError, ValueError):
            priority = 0
        line = self._capability_line(view, definition)
        suffix = self._capability_dependency_text(
            definition, node_id, tool_names=tools, tool_status=tool_status
        )
        if not here and rank == self.CAPABILITY_INDEX_RANK_REMOTE:
            suffix = "（得先走过去）" + suffix
        if suffix:
            line = f"{line}{suffix}"
        ranked.append(((rank, -priority, action_id), action_id, line))
    ranked.sort(key=lambda item: item[0])
    meta["conflicts"] = self._capability_conflict_lines(registry)
    return ([(item[1], item[2]) for item in ranked], excluded, meta)


def _capability_conflict_lines(registry: ActionRegistry) -> list[str]:
    """注册表里**该被看见**的冲突（中文行）；引擎自己造成的那种除外。

    为什么要过滤：``_apply_extension_actions`` 会把扩展动作**注入** ``world.actions``
    （撞名时"已存在的赢"），于是同一条定义在 A2 的视图里既是 ``world::x`` 又是
    ``ext:某扩展::x``，A2 会如实报一条"扩展被用户配置挡住"。两者内容**逐字节相同**
    时那不是真冲突（运行时本来就只有一条）；内容不同（用户自己手建了同名动作）
    才照报——那才是设计 §3 说的"歧义必须提示"。
    """

    lines: list[str] = []
    for conflict in registry.conflicts:
        if conflict.kind == CONFLICT_EXT_SHADOWED:
            winner = registry.get(*conflict.winner)
            losers = [registry.get(*item) for item in conflict.losers]
            if winner is not None and losers and all(
                item is not None
                and registry_definition_revision(item.definition)
                == registry_definition_revision(winner.definition)
                for item in losers
            ):
                continue
        lines.append(conflict.line())
    return lines


def _capability_line(view: Any, definition: Any) -> str:
    """索引里的一行：**尊重作者写的 ``desc_mode: "brief"``**。

    为什么不能直接照 A3 的行：``desc_mode == "brief"`` 是作者明确表态"看一眼名字
    就懂、别花字数写说明"（抱抱 / 亲亲 / 点头这些）。A3 的回退视图对这类动作会
    直接把原说明整段拿来用，于是索引里又冒出四十多行本该省掉的描写——不光是占
    字数：那些动作的说明里写着"只对最特别的人用"这类话，而提示词另有一处按关系
    档位管着"这一档还不能做"的口径，两处一打架就成了"系统明明没放开，提示词里
    自己把话说了"（`tests/test_engine.py` 的关系档位用例就是这么红的）。
    所以 brief 的动作只留 id + 名字 + **代码算出来的限制**，一个字的描写都不带。
    """

    if str(getattr(definition, "desc_mode", "full")) != "brief":
        return view.index_line(max_constraints=CAPABILITY_INDEX_MAX_CONSTRAINTS)
    action_id = str(getattr(view, "action_id", "") or "")
    name = str(getattr(view, "name", "") or "") or action_id
    line = f"- {action_id}｜{name}"
    limits = [str(item) for item in (getattr(view, "key_constraints", None) or ())]
    if CAPABILITY_INDEX_MAX_CONSTRAINTS > 0 and len(limits) > CAPABILITY_INDEX_MAX_CONSTRAINTS:
        extra = len(limits) - CAPABILITY_INDEX_MAX_CONSTRAINTS
        limits = limits[:CAPABILITY_INDEX_MAX_CONSTRAINTS] + [f"另有 {extra} 条"]
    if limits:
        line += " 限制：" + "；".join(limits)
    if not bool(getattr(view, "enabled", True)):
        line += "（已停用）"
    return line


def _capability_agent_block(self: ActionAgentSubsystem, hidden: set[str] | None = None) -> str:
    """Agent 那一块（``agent_task`` 一行 + 依赖实况）；总开关关着 = 空串。

    为什么把"能用几个工具"写进这一块：执行器**一个工具都放不出来时不该被广告**
    （B3 口径），而"拿不到宿主工具清单"与"一个都没配"必须分开说——前者是
    **状态未知**，不能显示成"就绪"。
    """

    ids = self._agent_prompt_action_ids(hidden)
    if not ids or agent_ledger.AGENT_TASK_ACTION_ID not in ids:
        return ""
    line = self.prompts.agent_task_line(brief=True)
    try:
        allowed = self.agent_allowed_tools()
    except Exception:
        allowed = {}
    caps = agent_capabilities.Capabilities.capture(allowed or {}, self.agent_executors)
    host = self._host_tool_status() if not caps.allowed and not caps.local else None
    return caps.index_line(line, host=host)


def capability_index_render(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None = None,
    hidden: set[str] | None = None,
) -> CapabilityIndex:
    """渲染这一轮的动作能力索引（**纯代码**：不调模型、不写库、不改状态）。

    坏输入 / 没建起注册表都退化成空索引（``text == ""``），并在
    :attr:`_capability_index_debug` 里留下一句原因——**绝不抛**：提示词少一段
    可以接受，回话被打断不行。
    """

    blocked = {str(item) for item in (hidden or set())}
    try:
        entries, excluded, meta = self._capability_index_rows(state, node, blocked)
    except Exception as exc:
        self._capability_index_debug = {
            "error": f"索引筛选失败：{exc}",
            "kept": [],
            "dropped": [],
        }
        return render_capability_index([], agent_line="", max_chars=_engine_override('CAPABILITY_INDEX_MAX_CHARS', CAPABILITY_INDEX_MAX_CHARS))
    agent_line = ""
    try:
        agent_line = self._capability_agent_block(blocked)
    except Exception as exc:
        self._log_throttled("debug", "capability:agent", f"Agent 索引块生成失败：{exc}")
    # P0-5：按用途分组渲染（同一份分类器也给编辑器用，两边看到的分组一致）
    groups: list[tuple[str, list[tuple[str, str]]]] = []
    try:
        purpose_rows: list[tuple[str, str, Any]] = []
        for action_id, line in entries:
            definition = self._live_definition(action_id)
            if definition is None:
                definition = self.world.action_map().get(action_id)
            purpose_rows.append((action_id, line, definition))
        groups = [
            (group.label, list(group.entries))
            for group in action_purpose.group_entries(purpose_rows)
        ]
    except Exception as exc:
        self._log_throttled("debug", "capability:purpose", f"用途分组失败，退回平铺：{exc}")
        groups = []
    if groups:
        result = render_grouped_capability_index(
            groups,
            agent_line=agent_line,
            max_chars=_engine_override('CAPABILITY_INDEX_MAX_CHARS', CAPABILITY_INDEX_MAX_CHARS),
        )
    else:
        result = render_capability_index(
            entries,
            agent_line=agent_line,
            max_chars=_engine_override('CAPABILITY_INDEX_MAX_CHARS', CAPABILITY_INDEX_MAX_CHARS),
        )
    dropped = [*excluded, *result.dropped]
    truncated = result.truncated
    debug: dict[str, Any] = {
        "node_id": str(getattr(node, "id", "") or getattr(state, "node_id", "") or ""),
        "total": int(meta.get("total", 0)),
        "kept": [str(item) for item in result.kept],
        "dropped": [[str(key), str(reason)] for key, reason in dropped],
        "over_budget": [str(key) for key, reason in result.dropped if reason == "over_budget"],
        "chars": int(result.chars),
        "approx_tokens": int(result.approx_tokens),
        "max_chars": int(result.max_chars),
        "truncated": bool(truncated),
        # P0-5：这一次按用途分成了哪几组、每组进了几条（与编辑器同一份分类器）
        "purposes": [
            {"label": label, "kept": len([key for key in result.kept if self._purpose_of_id(key) == label])}
            for label, _rows in groups
        ],
        "agent_block": bool(result.agent_included),
        "index_revision": str(getattr(self.action_registry_view(), "index_revision", "") or ""),
        "conflicts": list(meta.get("conflicts") or ()),
        "error": "",
    }
    self._capability_index_debug = debug
    if truncated:
        self._log_throttled(
            "debug",
            "capability:truncated",
            "动作索引超出预算，已按优先级从队尾砍掉 "
            f"{len(debug['over_budget'])} 条：{'、'.join(debug['over_budget'][:8])}"
            f"（段长 {result.chars}/{result.max_chars} 字符）",
        )
    return result


def action_purposes_map(self: ActionAgentSubsystem) -> dict[str, dict[str, Any]]:
    """``{动作 id: {purpose, label, recognized, reason}}``（只读，编辑器直接用）。

    与提示词里的分组、调试账里的 ``purposes`` 是**同一个分类器**：用户在卡片上
    看到的用途，就是模型在索引里看到的那一段。
    """

    result: dict[str, dict[str, Any]] = {}
    try:
        for action_id, definition in (self.world.action_map() or {}).items():
            item = action_purpose.purpose_of(definition, action_id=str(action_id))
            result[str(action_id)] = {
                "purpose": item.key,
                "label": item.label,
                "recognized": bool(item.recognized),
                "reason": item.reason,
            }
    except Exception as exc:
        self._log_throttled("debug", "purpose:map", f"用途映射建不出来：{exc}")
    return result


def _purpose_of_id(self: ActionAgentSubsystem, action_id: Any) -> str:
    """这条动作的用途**标签**（给调试账分组用；与渲染同一份分类器）。"""

    try:
        definition = self._live_definition(action_id)
        if definition is None:
            definition = self.world.action_map().get(str(action_id))
        return action_purpose.purpose_of(definition, action_id=str(action_id)).label
    except Exception:
        return ""


def capability_index_debug(self: ActionAgentSubsystem) -> dict[str, Any]:
    """最近一次索引渲染的账（**只读副本**；调试输出 / 编辑器直接用）。

    键：``node_id`` / ``total`` / ``kept`` / ``dropped``（``[id, 原因]``）/
    ``over_budget`` / ``chars`` / ``approx_tokens`` / ``max_chars`` /
    ``truncated`` / ``agent_block`` / ``index_revision`` / ``conflicts`` /
    ``error``。**没有"少了一个动作却没说法"的第三种下场**：进来了在 ``kept``，
    没进来在 ``dropped`` 里带原因。
    """

    return json.loads(json.dumps(self._capability_index_debug or {}, ensure_ascii=False))


def _live_definition(self: ActionAgentSubsystem, action_id: Any) -> Any:
    """当前世界（含扩展注入）里这条动作的**活对象**；认不出回 ``None``。

    为什么要单独取一次：A2 的注册表是"身份与版本"的视图，它按去掉 ``discovery``
    的载荷判等，于是"用户配置只跟默认差一个派生字段"时它交回的是**默认对象**。
    而 ``discovery`` 恰恰只写在用户那一份上——渲染与详情都必须用活对象，
    否则后台整理写回的简述永远看不见。
    """

    key = str(action_id or "").strip()
    if not key:
        return None
    try:
        return self.world.action_map().get(key)
    except Exception:
        return None


def inspect_capability(self: ActionAgentSubsystem, action_id: Any, *, node_id: str = "") -> dict[str, Any]:
    """**只读**：查一个动作的完整说明（A6 的按需详情）。

    这是 ``inspect_capability`` 这个动作的"正身"，也供编辑器 / 调试输出直接调用。
    它只读世界配置、注册表视图与宿主工具清单：**不执行动作、不改世界状态、不写库、
    不调模型**（调用方拿到的是一份纯数据）。

    认得出就回 ``ok=True`` + ``text``；认不出（id / 名字都对不上、注册表建不起来）
    回 ``ok=False`` + 一句中文 ``reason``。**绝不抛**。
    """

    result: dict[str, Any] = {
        "ok": False,
        "found": False,
        "query": str(action_id or ""),
        "action_id": "",
        "identity": "",
        "source": "",
        "name": "",
        "status": "",
        "needs_expand": False,
        "locked": False,
        "text": "",
        "reason": "",
    }
    key = " ".join(str(action_id or "").split())
    if not key:
        result["reason"] = "没说要查哪个动作（params.action 写动作 id，例如 say）。"
        return result
    registry = self.action_registry_view()
    if registry is None:
        result["reason"] = "此刻读不到动作表，查不了。"
        return result
    try:
        resolved = registry.resolve(key)
        if resolved.missing:
            resolved = registry.resolve_label(key)
    except Exception as exc:  # pragma: no cover - 纯计算，兜底只为不炸调用方
        result["reason"] = f"动作表读不出来：{exc}"
        return result
    if resolved.definition is None:
        result["reason"] = resolved.reason or f"动作表里没有「{key}」这个动作。"
        return result
    # 同 `_capability_index_rows`：详情必须读**活对象**（派生字段只写在它上面）
    definition = self._live_definition(resolved.action_id) or resolved.definition
    try:
        view = build_discovery_view(
            definition,
            identity=resolved.identity,
            action_id=resolved.action_id or key,
            current_hash=discovery_input_hash(definition),
        )
    except Exception as exc:
        result["reason"] = f"这条动作的说明读不出来：{exc}"
        return result
    node = str(node_id or "")
    if not node:
        node = str(getattr(getattr(self, "world", None), "default_node_id", lambda: "")() or "")
    tools, tool_status = self._host_tool_status()
    try:
        dependency = self._capability_dependency_text(
            definition, node, tool_names=tools, tool_status=tool_status
        )
    except Exception:
        dependency = ""
    text = view.detail_text()
    availability = self._capability_availability_text(definition, node)
    if availability:
        text += f"\n能不能做：{availability}"
    if dependency:
        text += f"\n依赖：{dependency.strip('（）')}"
    params = self._capability_params_text(definition)
    if params:
        text += f"\n要填什么：{params}"
    if len(text) > CAPABILITY_INSPECT_MAX_CHARS:
        text = text[:CAPABILITY_INSPECT_MAX_CHARS].rstrip() + "…（说明较长，已截断）"
    result.update(
        {
            "ok": True,
            "found": True,
            "action_id": str(view.action_id or ""),
            "identity": str(resolved.identity_label or ""),
            "source": registry_source_label((resolved.identity or ("", ""))[0]),
            "name": str(view.name or ""),
            "status": str(view.status or ""),
            "needs_expand": bool(view.needs_expand),
            "locked": bool(discovery_field_locked(definition)),
            "text": text,
            "reason": "",
        }
    )
    return result


def _capability_availability_text(self: ActionAgentSubsystem, definition: Any, node_id: str) -> str:
    """这条动作**此刻**能不能做（一句话；能就直接说能做）。"""

    try:
        entry = self.action_registry_view()
        action_entry = entry.effective_entry(getattr(definition, "id", "")) if entry else None
        if action_entry is not None and _registry_available_in(action_entry, node_id):
            return "现在这个地点就能做。"
    except Exception:
        pass
    target = self._nearest_node_with_action(node_id, definition)
    if target:
        node = self.node(target)
        label = (node.name or node.id) if node is not None else target
        return f"现在要先走到「{label}」才能做。"
    if str(getattr(definition, "scope", "global")) == "node":
        return "当前地点不允许，而且从这儿走不到任何能做它的地方。"
    return "现在做不了（地点或前置条件不满足）。"


def _capability_params_text(definition: Any) -> str:
    """这条动作要她填什么（只列名字与必填标记，**不列取值说明**：那属于参数补齐）。"""

    params = getattr(definition, "params", None)
    if not isinstance(params, dict) or not params:
        return ""
    parts: list[str] = []
    for name, spec in list(params.items())[:6]:
        required = bool(getattr(spec, "required", False))
        parts.append(f"{name}{'（必填）' if required else ''}")
    return "、".join(parts)


async def _run_inspect_capability(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome, action: PlannedAction, *, depth: int = 0
) -> None:
    """内置动作「看一眼某个动作到底能做什么」（A6，**只读**）。

    三条纪律：

    1. **只读**：读注册表 / 世界配置 / 宿主工具清单，产出一段文字。不执行任何动作、
       不改 ``WorldState``、**不写库**（所以这里没有 ``_record_tool_result``）。
    2. **开关关着 = 没有这个能力**：正常情况下它根本解析不进来（:meth:`_inspect_action_ids`
       是解析白名单的一部分），真到了这里也只回一句中文原因，绝不静默照做。
    3. **有界**：结果交回给她最多**一次**（``outcome.capability_continuations``），
       而"说明过长"由 :meth:`inspect_capability` 自己按句读收住（见
       ``CAPABILITY_INSPECT_MAX_CHARS``）。为什么要续接一次：动作结果交回模型的
       通道有 8 个调用点，逐个插钩子不现实；已经落地的那条是"动作跑完 → 把结果
       交回给她说一句"（``_llm_followup``，工具型动作也走它），这里复用它。
    """

    params = dict(getattr(action, "params", None) or {})
    key = " ".join(
        str(
            params.get("action")
            or params.get("id")
            or getattr(action, "target", "")
            or getattr(action, "intent", "")
            or ""
        ).split()
    )
    if not self._inspect_capability_enabled():
        note = (
            "看不了动作说明：这个能力现在是关着的"
            "（要开就在世界编辑器的「全局设置 → Agent（自主能力）」里打开）。"
        )
        outcome.notes.append(note)
        return
    found = self.inspect_capability(key, node_id=str(getattr(state, "node_id", "") or ""))
    if not found.get("ok"):
        outcome.notes.append(f"看不了「{key or '（没写 id）'}」：{found.get('reason')}")
        return
    action_id = str(found.get("action_id") or key)
    if action_id not in outcome.capability_lookups:
        outcome.capability_lookups.append(action_id)
    detail = str(found.get("text") or "")
    outcome.notes.append(detail)
    # 说明也塞进这一轮的"结果"里：万一某条路径没有续接口，她至少在结果里看得到
    try:
        self._act_set(action, "tool_result", detail)
        self._act_set(action, "tool_ok", True)
    except Exception:
        pass
    if bool(getattr(self, "_silent_followup", False)):
        return
    if int(outcome.capability_continuations) >= 1:
        return
    if self.llm is None:
        return
    if depth > int(getattr(self.world.limits, "max_action_chain_depth", 5) or 5):
        outcome.notes.append("查说明的次数到顶了，这一轮不再往下问")
        return
    outcome.capability_continuations += 1
    node = self.node(getattr(state, "node_id", "")) or self.node(self.default_node_id())
    hint = (
        f"她刚查了「{found.get('name') or action_id}」的说明（上面那段）。"
        "如果这件事现在就能做，就顺手做；做不了或者不需要，就用一句话交代清楚，"
        "别把说明原文念出来。"
    )
    try:
        await self._llm_followup(state, node, outcome, hint, detail, depth=depth + 1)
    except Exception as exc:  # 续接失败绝不能影响这一轮
        self._log("debug", f"查说明之后的续接失败：{exc}")
