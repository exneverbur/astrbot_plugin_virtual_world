"""Agent 使用权限、能力目录与任务额度。"""

from __future__ import annotations

from .. import agent_queue

from pathlib import Path
from typing import Any, Mapping
from .. import agent_tasks as agent_ledger
from ..agent_local_cli import LOCAL_EXECUTORS
from .. import agent_capabilities
from .. import tool_catalog
from .. import tool_legacy
from .. import plugin_forge as forge
from .. import agent_tools as agent_policy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def agent_config(self: ActionAgentSubsystem) -> Any:
    """`world.agent`（读不到就 `None`：旧引擎 / 坏配置都不该抛）。"""

    try:
        return getattr(self.world, "agent", None)
    except Exception:
        return None


def agent_action_enabled(self: ActionAgentSubsystem) -> bool:
    """总开关（**只读世界配置**，注入回调那一份不参与判定）。

    为什么不用插件注入的 `agent_status`：那是给页面看的同步视图（还带着模型槽位
    与向量空间），判定要的是"这个世界配置里到底开没开"，一份就够。
    """

    try:
        return bool(getattr(self.agent_config(), "enabled", False))
    except Exception:
        return False


def agent_switches(self: ActionAgentSubsystem) -> dict[str, Any]:
    """四个子开关的原值（`core/agent_tools.allowed_tools` 只认 ``is True``）。"""

    agent = self.agent_config()
    return {
        name: getattr(agent, name, False) if agent is not None else False
        for name in self.AGENT_TIER_SWITCHES
    }


def _agent_research_enabled(self: ActionAgentSubsystem) -> bool:
    """办事卡住时允许她先上网查一次资料再办（用户 m30450 第 7 条，默认开）。"""

    agent = getattr(self.world, "agent", None)
    return bool(getattr(agent, "research_enabled", True))


def agent_tool_overrides(self: ActionAgentSubsystem) -> dict[str, bool]:
    """按单个工具名读取显式开关覆盖表（`world.agent.tool_overrides`）。"""

    agent = self.agent_config()
    raw = getattr(agent, "tool_overrides", None) if agent is not None else None
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(key).strip(): raw_val
        for key, raw_val in raw.items()
        if str(key or "").strip() and isinstance(raw_val, bool)
    }


def agent_external_tools_enabled(self: ActionAgentSubsystem) -> bool:
    """外部插件 / MCP / 联网与知识库工具总开关（默认开启）。"""

    agent = self.agent_config()
    if agent is None:
        return True
    return getattr(agent, "external_tools_enabled", True) is not False


def _raw_tool_descriptions(self: ActionAgentSubsystem) -> dict[str, str]:
    """提取宿主工具原始简介（不含参数明细，供前端卡片展示）。"""

    tools_port = getattr(self, "tools", None)
    if tools_port is not None and hasattr(tools_port, "list_tools"):
        try:
            return {
                str(info.name).strip(): str(getattr(info, "description", "") or "").strip()
                for info in (tools_port.list_tools() or ())
                if str(getattr(info, "name", "") or "").strip()
            }
        except Exception:
            pass
    try:
        return {
            str(name).strip(): str(desc or "").strip()
            for name, desc in (self.available_tools() or {}).items()
            if str(name or "").strip()
        }
    except Exception:
        return {}


def agent_allowed_tools(self: ActionAgentSubsystem) -> dict[str, str]:
    """当前**允许她调用**的工具（名字 → 档位）；总开关关着一律空表。

    上界是宿主里真的注册了的那批（`available_tools()`），分档与子开关判断全在
    `core/agent_tools.py`（纯策略，可单测）：认不出档位的一律不许；也支持
    ``tool_overrides`` 单工具显式放行或屏蔽。

    外加**插件自己提供的**那几个（如 ``vw_history_lookup``）：
    宿主里没有它们，所以单独按同一套开关口径加进来——两边都不许绕过总闸。
    """

    master = self.agent_action_enabled()
    switches = self.agent_switches()
    overrides = self.agent_tool_overrides()
    external_enabled = self.agent_external_tools_enabled()
    allowed = agent_policy.allowed_tools(
        self.available_tools(),
        switches=switches,
        master=master,
        declared=self._declared_tools(),
        overrides=overrides,
        external_enabled=external_enabled,
    )
    # 工坊那两个开关不在四档里（四档只管宿主工具的风险等级），但
    # `internal_tools` 要按它们放行 `vw_plugin_draft` / `vw_plugin_install`；
    # 2026-10-19 真机验收逮到过：漏了这两键，她明明"被允许写插件"却拿不到工具。
    agent = self.agent_config()
    forge = {
        "plugin_forge_enabled": self.plugin_forge_enabled(),
        "plugin_forge_auto_install": self.plugin_forge_auto_install(),
        "plugin_forge_risk_accepted": bool(
            getattr(agent, "plugin_forge_risk_accepted", False) if agent is not None else False
        ),
        "world_edit_enabled": self.world_edit_enabled(),
    }
    allowed.update(
        agent_policy.internal_tools(
            switches={**switches, **forge},
            master=master,
            overrides=overrides,
        )
    )
    return allowed


def _declared_tools(self: ActionAgentSubsystem) -> list[str]:
    """世界配置里那些动作点名要的工具（用户 m31581：「只有我配置到 vw 的动作里的工具吗」）。

    只收**开着的**动作：关掉一条动作就等于收回它带进来的工具。工具型动作当然算，
    插件工坊写进来的 ``ext_*`` 也算同一条路——装完就是一条普通动作，没有特权。
    """

    names: list[str] = []
    for action in getattr(self.world, "actions", None) or []:
        if not getattr(action, "enabled", True):
            continue
        for name in list(getattr(action, "tool_names", None) or []):
            key = str(name or "").strip()
            if key and key not in names:
                names.append(key)
    return names


def _agent_action_ids(self: ActionAgentSubsystem, blocked: set[str] | None = None) -> set[str]:
    """解析白名单里那一个 ``agent_task``（总开关关着 = 空集）。

    与表情包同一口径：**不看配额**。额度用尽的动作也要能解析进来，好让执行器回
    一句"这一小时开得太多了"——静默丢掉动作等于骗她。
    """

    if agent_ledger.AGENT_TASK_ACTION_ID in (blocked or set()):
        return set()
    return {agent_ledger.AGENT_TASK_ACTION_ID} if self.agent_action_enabled() else set()


def _agent_prompt_action_ids(self: ActionAgentSubsystem, blocked: set[str] | None = None) -> set[str]:
    """提示词里广告不广告 ``agent_task``（= 解析白名单再按"有没有工具"收一层）。

    一个工具都没放出来时不广告：列出来也只会教她写一个必然被拒的动作。解析那一
    层照旧认它，于是她真写了会拿到一句中文回绝，而不是动作凭空消失。
    """

    ids = self._agent_action_ids(blocked)
    if not ids:
        return set()
    try:
        if not self.agent_allowed_tools() and not any(self.agent_executors.available(k) for k in LOCAL_EXECUTORS):
            return set()
    except Exception as exc:
        self._log("debug", f"Agent 工具清单读不出来，按没有工具处理：{exc}")
        return set()
    return ids


def _agent_collab_action_ids(self: ActionAgentSubsystem, blocked: set[str] | None = None) -> set[str]:
    """与 Agent 协作配套的动作（审阅发文件 / 存笔记 / 技能自省），关总开关即空集。"""

    if not self.agent_action_enabled():
        return set()
    skip = blocked or set()
    ids: set[str] = {
        agent_ledger.REFLECT_SKILLS_ACTION_ID,
        agent_ledger.SAVE_NOTE_ACTION_ID,
    }
    if bool(self.agent_switches().get("file_send_enabled", False)):
        ids.add(agent_ledger.SEND_ARTIFACT_ACTION_ID)
    return {item for item in ids if item not in skip}


def agent_capability_summary(self: ActionAgentSubsystem) -> str:
    """动态汇总她此刻真正可用的 Agent 能力清单（仅按开关与宿主工具决定）。"""

    if not self.agent_action_enabled():
        return ""
    summary = agent_capabilities.Capabilities.capture(
        self.agent_allowed_tools(), self.agent_executors
    ).summary()
    reg = getattr(self, "agent_executors", None)
    default_id = str(getattr(reg, "default_id", "") or "").strip()
    if default_id:
        exec_labels = {"astrbot": "AstrBot", "codex": "Codex", "dsh": "DSH", "agy": "Antigravity"}
        label = exec_labels.get(default_id, default_id)
        summary = f"{summary}；当前默认执行器：{label}" if summary else f"当前默认执行器：{label}"
    return summary


def agent_task_busy(self: ActionAgentSubsystem, session_id: str) -> bool:
    """这个会话有没有 Agent 任务正在跑（页面与调试输出用）。"""

    key = self.state_key(session_id)
    return key in agent_queue.slots(self).values() or bool(self._agent_task_in_flight.get(key))


def agent_task_id(self: ActionAgentSubsystem, session_id: str) -> str:
    """正在跑的任务号（没有就空串）。"""

    key = self.state_key(session_id)
    ids = agent_queue.active_ids(self, session_id)
    if ids:
        return ids[0] if len(ids) == 1 else ""
    task_id = str(self._agent_task_ids.get(key) or "")
    execution = self.agent_executors.active(task_id)
    # 分组只共享世界和忙碌位，不共享任务控制权。
    return task_id if session_id == (execution.session_id if execution else key) else ""


def agent_task_control(self: ActionAgentSubsystem, session_id: str) -> dict[str, Any]:
    """这个会话手上那个任务收到的"叫停/改口"（页面与调试输出用）。"""

    task_id = self.agent_task_id(session_id)
    return dict(self._agent_task_control.get(task_id) or {}) if task_id else {}


def request_agent_task_control(
    self: ActionAgentSubsystem, session_id: str, *, cancel: bool = False, amend: str = "", task_id: str = ""
) -> dict[str, Any]:
    """让正在跑的任务知道：别再按原样做了。

    **只记下来、不在这里打断**：真正停下来是任务循环下一步开头自己做的——
    在别处强行取消 await 会把"任务收尾 / 回执 / 落库"一起掐掉，账上就留一条
    永远 running 的行（2026-10-21 定下来的做法）。
    """

    if task_id and task_id not in agent_queue.active_ids(self, session_id):
        return {"ok": False, "reason": "任务未在当前窗口运行"}
    task_id = task_id or self.agent_task_id(session_id)
    if not task_id:
        return {"ok": False, "reason": "现在没有正在做的事"}
    text = " ".join(str(amend or "").split())
    if not cancel and not text:
        return {"ok": False, "reason": "没说要停下来还是改什么"}
    item = self._agent_task_control.get(task_id, {})
    if item.get("cancel"):
        if not cancel:
            return {"ok": False, "reason": "这件事正在停止，不能再追加要求。"}
        return {"ok": True, "task_id": task_id, "control": dict(item), "status": item.get("status", "queued")}
    execution = self.agent_executors.active(task_id)
    if execution and execution.superseded_by:
        return {"ok": False, "reason": "原任务已由新方案替换。"}
    if execution is None:
        status = "queued" if cancel else "inactive"
    else:
        status = execution.control("cancel_task" if cancel else "send_instruction", text)
    if status not in {"accepted", "queued", "pending"}:
        reason = "这件事还没开始或已经在收尾。" if status == "inactive" else (
            "执行器未接受停止请求，任务可能还在继续。" if cancel else "执行器没有接收这次修改，任务要求未变。"
        )
        return {"ok": False, "task_id": task_id, "status": status, "reason": reason}
    item["status"] = status
    if cancel:
        if execution and execution.replacement:
            execution.replacement.close(self.agent_executors)
        item["cancel"] = True
        wakeup = getattr(self, "_background_agent_dispatch_wakeups", {}).get(task_id)
        if wakeup is not None:
            wakeup.set()
    if text and (not cancel or execution is None):
        item["amend"] = text
    self._agent_task_control[task_id] = item
    return {"ok": True, "task_id": task_id, "control": dict(item), "status": status}


def agent_artifact_base(self: ActionAgentSubsystem) -> Path:
    """产物根目录的**基座**：`data/artifacts/<task_id>/` 里的那个 `data`。

    与资产库同一口径（`media_store()` 也用 `store.data_dir`），不另开一个目录。
    """

    return Path(str(getattr(self.store, "data_dir", "") or "."))


def _agent_number(self: ActionAgentSubsystem, name: str, default: Any, cast: Any = None) -> Any:
    """读一个 Agent 额度：**先读 `world.agent` 自己的，缺了再回退 retrieval**。

    为什么要有回退：这几个字段（`max_steps` / `query_total_seconds` /
    `request_timeout_seconds`）以前只有 `world.topics.retrieval` 一份，Agent 页
    显示的也是它——接线后新字段一到就优先它，老存档（没有新字段）仍按 retrieval
    走，页面上看到的与执行器真正用的从此是同一个数。
    """

    convert = cast or (lambda value: value)
    agent = self.agent_config()
    value = None
    if agent is not None:
        try:
            value = getattr(agent, name, None)
        except Exception:
            value = None
    if value is None:
        try:
            retrieval = getattr(getattr(self.world, "topics", None), "retrieval", None)
        except Exception:
            retrieval = None
        legacy = "query_total_budget_seconds" if name == "query_total_seconds" else name
        if retrieval is not None:
            try:
                value = getattr(retrieval, legacy, None)
            except Exception:
                value = None
    if value is None:
        return default
    try:
        return convert(value)
    except (TypeError, ValueError):
        return default


def legacy_tool_report(self: ActionAgentSubsystem) -> dict[str, Any]:
    """旧「通用工具名单」的对账（P0-6）：谁还在靠它撑着、谁其实已经有动作认领。

    只读、不改配置、**不自动建动作**。清单为空时它也会给一句话，页面不用自己判空。
    """

    try:
        report = tool_legacy.build_report(
            legacy_names=getattr(self.world, "global_allowed_tools", None) or (),
            actions=list(self.world.actions or ()),
            available=self.available_tools(),
            tier_of=agent_policy.tool_tier,
            switch_enabled=lambda tier: bool(
                getattr(self.world.agent, agent_policy.switch_of_tier(str(tier)) or "", False)
            ),
        )
        return report.as_dict()
    except Exception as exc:
        return {"error": f"旧工具名单对账失败：{exc}", "counts": {}, "rows": [], "note": ""}


def agent_tool_catalog(self: ActionAgentSubsystem, allowed: Mapping[str, str] | None = None) -> dict[str, Any]:
    """这一轮允许的工具 → **结构化说明书**（P0-3）。

    只建"策略放行了的那几个"，不去问那四十多个不相关的工具；宿主没注册的名字
    带 ``known=False``，提示词里会写"不可用"，模型就不会去编它的参数。
    """

    try:
        installed = list(self.tools.list_tools()) if self.tools is not None else []
    except Exception:
        installed = []
    wanted = dict(allowed if allowed is not None else self.agent_allowed_tools())
    # 插件自带的工具（`vw_plugin_draft` 这些）宿主里当然没有，这里补上说明书：
    # 只放名字不放参数，规划提示会把它们写成"不可用"，她于是跟主人说"我没有能
    # 写插件的那一块"（2026-10-19 真机验收，S9a）。
    known = {
        str(getattr(item, "name", "") or (item.get("name") if isinstance(item, Mapping) else "") or "")
        for item in installed
    }
    for name, spec in agent_policy.INTERNAL_TOOL_SPECS.items():
        if name in wanted and name not in known:
            installed.append(dict(spec, name=name))
    return tool_catalog.build_catalog(
        installed=installed,
        wanted=wanted,
        tier_labels={tier: tier for tier in agent_policy.TIERS},
    )


def _agent_tool_lines(self: ActionAgentSubsystem, allowed: Mapping[str, str]) -> list[tuple[str, str]]:
    """交给规划模型看的那串工具（名字 + **带参数的说明书**，按档位排序）。

    顺序：只读 → 生成文件 → 发送 → 执行代码。便宜的排前面不是为了省什么，而是
    让模型先看到"能查什么"——它天生爱先跑代码。
    """

    catalog = self.agent_tool_catalog(allowed)
    return tool_catalog.render_prompt_lines(catalog)
