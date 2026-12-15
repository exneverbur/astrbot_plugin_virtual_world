"""同一份 Agent 能力信息的两种提示视图；不负责授权、选路或发起任务。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Mapping

from . import agent_tools as agent_policy
from .agent_local_cli import LOCAL_EXECUTORS

if TYPE_CHECKING:
    from .agent_executors import ExecutorRegistry


@dataclass(frozen=True)
class Capabilities:
    allowed: Mapping[str, str]
    local: tuple[str, ...]
    choose: bool
    routing_prompt: str

    @classmethod
    def capture(cls, allowed: Mapping[str, str], registry: ExecutorRegistry) -> Capabilities:
        local = tuple(kind for kind in LOCAL_EXECUTORS if registry.available(kind))
        return cls(dict(allowed), local, bool(local and registry.policy['choose']), registry.routing_prompt)

    def summary(self) -> str:
        """供人格上下文与能力反思使用。分配偏好只在这里注入，不在索引中重复。"""
        allowed, local = self.allowed, self.local
        caps: list[str] = []
        if local:
            caps.append('可委托本地执行器（与官方工具不同）：' + '、'.join(local))
            if self.choose:
                caps.append('可按任务性质选填 params.executor：astrbot 或上述本地执行器，受发起人配置限制')
        if self.routing_prompt:
            caps.append('主人提供的执行器分配偏好（仅供你结合任务语义判断，不是强制规则）：' + self.routing_prompt)
        if agent_policy.HISTORY_LOOKUP_TOOL in allowed or agent_policy.EXPERIENCE_LOOKUP_TOOL in allowed:
            caps.append("翻看群聊与每日经历记录")
        if any(str(name).startswith("astr_kb_") for name in allowed):
            caps.append("检索 AstrBot 原生知识库(astr_kb_search)")
        if any(
            tier == agent_policy.TIER_READ
            and not str(name).startswith("astr_kb_")
            and name not in (agent_policy.HISTORY_LOOKUP_TOOL, agent_policy.EXPERIENCE_LOOKUP_TOOL)
            and agent_policy.is_research_tool(name)
            for name, tier in allowed.items()
        ):
            caps.append("联网搜资料/读网页")
        if any(tier == agent_policy.TIER_ARTIFACT for tier in allowed.values()):
            caps.append("写笔记与文档产物")
        if any(tier == agent_policy.TIER_SEND for tier in allowed.values()):
            caps.append("把产物文件发到群里或私聊主人")
        if any(tier == agent_policy.TIER_CODE for tier in allowed.values()):
            caps.append("在受限环境运行代码算数据")
        if agent_policy.PLUGIN_DRAFT_TOOL in allowed:
            caps.append("给自己写新插件草稿")
        if agent_policy.PLUGIN_INSTALL_TOOL in allowed:
            caps.append("自动安装生效新插件")
        return "、".join(caps)

    def index_line(self, line: str, *, host: tuple[Mapping[str, str], str] | None = None) -> str:
        """动作索引只列工具名和可选执行器；没有能力时区分未知与明确不可用。"""
        names = sorted(str(item) for item in self.allowed)
        local = self.local
        if local:
            line += '（本地执行器：' + '、'.join(local) + '；受发起人配置限制）'
            if self.choose:
                line += '可选填 params.executor 指定 astrbot 或已启用的本地执行器。'
        if names:
            shown = "、".join(names[:6])
            extra = f"，另有 {len(names) - 6} 个" if len(names) > 6 else ""
            line += f"（官方 Agent 工具：{shown}{extra}）"
        elif not local:
            tools, status = host or ({}, "unknown")
            if status != "ok":
                line += "（依赖状态未知：拿不到宿主的工具清单，这一条未必写得动）"
            elif not tools:
                line += "（依赖不可用：宿主里现在没有注册任何工具，这一条先别写）"
            else:
                line += "（依赖不可用：四个能力开关都是关的，这一条先别写）"
        return line
