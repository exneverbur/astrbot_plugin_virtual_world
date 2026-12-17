"""工作中心和调试页的只读视图。只接收各段所需的数据，宿主和引擎调用留在入口。"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from . import agent_tasks as agent_ledger
from .defaults import (
    DEFAULT_AGENT_MAX_STEPS,
    DEFAULT_AGENT_TOTAL_SECONDS,
    DEFAULT_AGENT_TOOL_TIMEOUT,
    DEFAULT_INDEX_BATCH_SECONDS,
)

AGENT_SECTION_TASK_LIMIT = 10


AGENT_READY_NOTE = (
    "不用在 AstrBot 里另开 Agent 或工具开关：这里放行的工具由插件直接调用，"
    "只要求模型能按步骤回答。"
)


def empty_agent_section() -> dict[str, Any]:
    """每次都创建独立的容器，未注入配置或分段读取失败时也能展示。"""
    return {
        "enabled": False,
        "switches": {
            "agent_enabled": False,
            "agent_history_lookup_enabled": False,
            "agent_artifact_generation_enabled": False,
            "agent_file_send_enabled": False,
            "agent_code_execution_enabled": False,
        },
        "provider": {
            "configured": "",
            "resolved": "",
            "source": "none",
            "reason": "插件配置未接入",
        },
        "budgets": {
            "query_total_seconds": DEFAULT_AGENT_TOTAL_SECONDS,
            "request_timeout_seconds": DEFAULT_AGENT_TOOL_TIMEOUT,
            "index_batch_seconds": DEFAULT_INDEX_BATCH_SECONDS,
        },
        "max_steps": DEFAULT_AGENT_MAX_STEPS,
        "tools": {
            "allowed_count": 0,
            "allowed": [],
            "available": [],
            "sources": {},
        },
        # B3：任务账本与产物台账都是引擎自己就能读的真数据（空表就是空 items）
        "tasks": {"supported": True, "note": "", "items": []},
        "tool_results": [],
        "artifacts": {"supported": True, "note": "", "items": []},
        "trace_id": {"last": "", "steps": 0},
        # 开工条件：默认"还没接进来"就是一条都没满足，页面照旧有东西可显示
        "ready": {"ok": False, "checks": [], "blockers": [], "note": AGENT_READY_NOTE},
        "isolation": {"memory_scope_mode": "", "empty_persona_scope": "group"},
        "index": {
            "embedding_configured": False,
            "space_fingerprint": "",
            "indexed": 0,
            "pending": 0,
            "last_error": "",
        },
    }


def pick(source: Any, name: str, default: Any) -> Any:
    """从 dict / 对象里取一个字段；取不到、或取值本身出错，都退回默认值。"""

    if source is None:
        return default
    try:
        if isinstance(source, dict):
            return source.get(name, default)
        return getattr(source, name, default)
    except Exception:
        return default


def as_number(value: Any, default: Any, cast: Any) -> Any:
    """把配置值转成数字；类型不对（例如用户手改成文字）就用默认值。"""

    try:
        return cast(value)
    except (TypeError, ValueError):
        return default


def apply_budgets(section: dict[str, Any], agent_cfg: Any, retrieval: Any) -> None:
    """先取执行器预算，仅缺字段时才回退旧检索配置。"""
    def budget(name: str, legacy: str, default: Any, cast: Any) -> Any:
        """一个额度：agent 有值就用它，缺了回退 retrieval，都没有用默认。"""

        value = pick(agent_cfg, name, None)
        if value is None:
            value = pick(retrieval, legacy, None)
        if value is None:
            return default
        return as_number(value, default, cast)

    section["budgets"] = {
        "max_parallel_tasks": max(1, min(8, budget("max_parallel_tasks", "max_parallel_tasks", 3, int))),
        "query_total_seconds": budget(
            "query_total_seconds", "query_total_budget_seconds", DEFAULT_AGENT_TOTAL_SECONDS, float
        ),
        "request_timeout_seconds": budget(
            "request_timeout_seconds", "request_timeout_seconds", DEFAULT_AGENT_TOOL_TIMEOUT, float
        ),
        # 索引那两个还是检索那边的（B3 不改索引语义，只借来显示）
        "index_request_timeout_seconds": as_number(
            pick(retrieval, "index_request_timeout_seconds", 20.0), 20.0, float
        ),
        "index_batch_seconds": as_number(
            pick(retrieval, "index_batch_seconds", DEFAULT_INDEX_BATCH_SECONDS), DEFAULT_INDEX_BATCH_SECONDS, int
        ),
    }
    section["max_steps"] = budget(
        "max_steps", "max_steps", DEFAULT_AGENT_MAX_STEPS, int
    )


def tool_view(
    *, available: list[str], sources: dict[str, str], allowed_map: dict[str, str],
    global_allowed: Iterable[str], legacy: Any, catalog: Any, external_enabled: bool,
) -> dict[str, Any]:
    """当前授权与旧全局名单分别展示，不向页面暴露工具参数。"""
    allowed = sorted(str(name) for name in allowed_map)
    legacy_set = {str(name).strip() for name in global_allowed if str(name).strip()}
    return {
        "allowed_count": len(allowed),
        "allowed": allowed,
        "tiers": {str(name): str(tier) for name, tier in allowed_map.items()},
        "available": available,
        "sources": sources,
        "global_allowed": [name for name in available if name in legacy_set],
        # P0-6：旧「通用工具名单」的对账（谁还靠它撑着 / 谁已有动作认领）
        "legacy": legacy,
        "catalog": catalog,
        "external_tools_enabled": external_enabled,
    }


def ledger_view(
    raw_db: Any, *, session_ids: tuple[str, ...] | None,
    active: Callable[[str], Any], terminal_report: Callable[[dict], dict],
) -> dict[str, Any]:
    """SQL 查询先按会话组过滤再限量，空会话组不可退化为全量查询。"""
    scope = {"session_ids": session_ids} if session_ids is not None else {}
    tasks = raw_db.list_agent_tasks(limit=AGENT_SECTION_TASK_LIMIT, work_center=True, **scope)
    items = []
    for row in tasks or []:
        item = agent_ledger.task_view(row)
        execution = active(item["id"])
        if item['status'] == 'queued':
            item['can_cancel'] = True
        if execution and not item["done"]:
            item["can_cancel"] = execution.can_cancel
            item["can_instruct"] = execution.can_instruct
        if agent_ledger.is_terminal(row):
            report = raw_db.kv_get(f"agent-terminal-report:{row['task_id']}")
            if isinstance(report, dict) and report.get('report_status'):
                item['report'] = terminal_report(report)
        items.append(item)
    artifacts = raw_db.list_agent_artifacts(limit=AGENT_SECTION_TASK_LIMIT, **scope)
    return {
        "tasks": {"supported": True, "note": "", "items": items},
        "artifacts": {
            "supported": True, "note": "",
            "items": [agent_ledger.artifact_view(row) for row in artifacts or []],
        },
    }


def readiness(section: dict[str, Any], world_agent: Any, port: Any) -> dict[str, Any]:
    """根据配置、工具和宿主上下文汇总开工条件；与原接口一样补齐 switches。"""
    provider_block = section.get("provider")
    provider_block = (
        provider_block if isinstance(provider_block, dict) else {}
    )
    switches = section.get("switches")
    switches = switches if isinstance(switches, dict) else {}
    # 回调没接进来（或刚炸过）时，直接读世界配置里的那五格补齐：
    # 插件侧本来就是从这份配置灌进去的，读它不会给出更乐观的答案。
    for key, attr in (
        ("agent_enabled", "enabled"),
        ("agent_history_lookup_enabled", "history_lookup_enabled"),
        ("agent_artifact_generation_enabled", "artifact_generation_enabled"),
        ("agent_file_send_enabled", "file_send_enabled"),
        ("agent_code_execution_enabled", "code_execution_enabled"),
    ):
        if not switches.get(key):
            switches[key] = bool(getattr(world_agent, attr, False))
    # 主开关不算"放行了一类工具"，不然它一亮这条就绿了
    opened = [
        str(name)
        for name, value in switches.items()
        if value and name != "agent_enabled"
    ]
    # 插件工坊也是一类工具（`vw_plugin_draft` / `vw_plugin_install`），不吃四档
    # 那四个开关。2026-10-19 真机验收踩到：只开"允许她写插件"时这里一直说
    # 「四个子开关全关着」，于是她压根不认为自己能开工。
    forge_on = bool(getattr(world_agent, "plugin_forge_enabled", False))
    if forge_on and switches.get("plugin_forge_enabled") is not True:
        switches["plugin_forge_enabled"] = True
    if forge_on and not any(item.startswith("plugin_forge") for item in opened):
        opened.append("写插件")
    checks: list[dict[str, Any]] = []

    def ready_check(
        code: str, title: str, ok: bool, detail: str, fix: str = ""
    ) -> None:
        """记一条前提：`ok` 为假时把"怎么改"一起写进去。"""

        checks.append(
            {
                "code": code,
                "title": title,
                "ok": bool(ok),
                "detail": detail,
                "fix": "" if ok else fix,
            }
        )

    enabled = bool(section.get("enabled")) or bool(
        switches.get("agent_enabled")
    )
    ready_check(
        "enabled",
        "Agent 总开关",
        enabled,
        "插件配置里已开启" if enabled else "插件配置里是关的",
        "插件配置 → 开启Agent功能",
    )
    ready_check(
        "switches",
        "至少放行一类工具",
        bool(opened),
        ("已开：" + "、".join(opened)) if opened else "四个子开关全关着",
        "全局设置 → Agent：查聊天历史 / 生成文件 / 发送文件 / 执行代码，"
        "或者「允许她写插件」，开一样",
    )
    resolved = str(
        provider_block.get("resolved") or provider_block.get("used") or ""
    ).strip()
    ready_check(
        "provider",
        "办事用的模型",
        bool(resolved),
        resolved or "还没解析出模型",
        "插件配置里选「Agent 执行用的模型」；留空就跟主模型",
    )
    has_context: Any = None
    probe = getattr(port, "has_context", None)
    if callable(probe):
        try:
            has_context = bool(probe())
        except Exception:
            has_context = None
    if has_context is None:
        ready_check(
            "context",
            "手上有条消息当上下文",
            True,
            "这个外壳不报告上下文，跳过这一条",
        )
    else:
        ready_check(
            "context",
            "手上有条消息当上下文",
            has_context,
            "有：工具会借用最近这条消息" if has_context else "刚启动，还没收到过消息",
            "等群里有人说一句再让她办：工具要借一条真实消息当上下文",
        )
    catalog_block = section.get("tool_catalog")
    catalog_block = (
        catalog_block if isinstance(catalog_block, dict) else {}
    )
    total = int(catalog_block.get("total") or 0)
    known = int(catalog_block.get("known") or 0)
    if total > 0:
        # 一条都没放行时不摆这一行：否则"放行 0 个"被标成满足，看着像假的
        ready_check(
            "tools",
            "放行的工具宿主里有",
            known > 0,
            f"放行 {total} 个，宿主里找到 {known} 个",
            "放行的工具一个都没注册：装对应插件，或换一个能用的动作",
        )
    failed = [row["code"] for row in checks if not row["ok"]]
    return {
        "ok": not failed,
        "checks": checks,
        "blockers": failed,
        "note": AGENT_READY_NOTE,
    }


def provider_view(configured: Any, trace: Any, source: str) -> dict[str, Any]:
    """区分配置值与最近一次实际使用的模型。"""
    provider = dict(configured) if isinstance(configured, dict) else {}
    rows = trace.rows(kind="agent_plan", limit=1) if trace is not None else []
    if rows:
        row = rows[0]
        provider["used"] = {
            "provider": str(row.get("provider") or ""),
            "model": str(row.get("model") or ""),
            "source": str(row.get("provider_source") or ""),
            "at": float(row.get("at") or 0.0),
        }
    provider["source"] = provider.get("source") or "none"
    if source == "fallback_main":
        provider["fallback_reason"] = "插件配置里没选 Agent 模型，跟着主模型走"
    return provider


def last_request_preview(snapshots: Iterable[dict[str, Any]], session_id: str) -> str:
    """只返回本会话最近一次真实请求的调试预览，不重建提示词。"""
    snapshot = next(
        (
            item
            for item in snapshots
            if str(item.get("session_id") or "") == str(session_id)
        ),
        None,
    )
    if snapshot is None:
        return (
            f"会话 {session_id} 还没有接管回复的记录：\n"
            "先让她回一次话，这里就会显示**上一次实际发出去的完整请求**\n"
            "（system prompt / 宿主历史 / 最后一条用户消息，以及本轮 batch 的事件身份）。"
        )
    contexts = list(snapshot.get("contexts") or [])
    parts = [
        "# ===== 这一轮实际发出去的请求（最近一次）=====\n"
        f"会话：{snapshot.get('session_id') or ''}\n"
        f"时间戳：{snapshot.get('at') or 0}\n"
        f"字符数：system {len(str(snapshot.get('system_prompt') or ''))} / "
        f"宿主历史 {sum(len(str(item)) for item in contexts)}（{len(contexts)} 条）/ "
        f"用户消息 {len(str(snapshot.get('user_prompt') or ''))}\n"
    ]
    keys = [str(item) for item in (snapshot.get("batch_keys") or [])]
    texts = [str(item) for item in (snapshot.get("batch_texts") or [])]
    parts.append("本轮新增对话（含未触发回复的消息，按到达顺序）：")
    for index, key in enumerate(keys):
        text = texts[index] if index < len(texts) else ""
        parts.append(f"· {key or '（无身份）'}：{text}")
    parts.append(f"\n# ===== 1. system prompt =====\n{snapshot.get('system_prompt') or ''}")
    parts.append(
        "# ===== 2. 宿主历史（AstrBot contexts）=====\n"
        + ("\n".join(str(item) for item in contexts) if contexts else "（这一轮没有带宿主历史）")
    )
    parts.append(f"# ===== 3. 最后一条用户消息 =====\n{snapshot.get('user_prompt') or ''}")
    return "\n".join(parts)
