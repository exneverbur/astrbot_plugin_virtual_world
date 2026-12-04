"""从**已经做成的事**里提炼候选经验（P3-2）。

这一层刻意**不调模型**。原因有三：

1. 提炼的原料是结构化的：任务的 goal、每一步用的工具、每一步成没成、最后那句 note、
   以及工具回执的 id。把这种东西交给模型"总结一下"，只会引入编造的风险，
   而它本来就够清楚（方案 §4.2：后台候选提炼，不在聊天主路径额外调整理模型）；
2. 主路径已经够重了：多一次模型调用就是多一份延迟与费用，而经验的价值是"下次省事"，
   不值得让这一轮陪着等；
3. 纯函数才能被穷举测试：什么该提炼、什么绝不提炼，全都能写成用例。

提炼规则（宁缺毋滥）：

* 只认 ``succeeded`` 的任务；
* 必须**至少有一次成功的工具调用**（没有工具证据的"我记住了"不算能力）；
* ``situation`` 用任务的 goal（压成一句）、``method`` 用成功的工具序列（去重保序）；
* ``limitations`` 只写**真实发生过的挫折**（失败的步骤 / 超时 / 被拒），一条一句；
* 证据 = 那些工具回执的 id（E1 的 ``tool_call_id``）；
* 依赖指纹 = 用到的工具名集合（工具换了，经验就该失效）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from . import agent_tools
from . import knowledge
from . import skills as skill_policy

#: 一次提炼里最多认几个工具（再多也只是一句"用了这些"）
MAX_TOOLS = 6

#: 方法那一句最长多少字（超过就截断，别把一整段塞进提示词）
MAX_METHOD_CHARS = 80


def _text(value: Any) -> str:
    return str(value or "").strip()


def step_succeeded(step: Mapping[str, Any]) -> bool:
    """这一步成没成：``status == "ok"``（执行器写的）或 ``ok`` 为真（老/测试数据）。

    两种都认是有原因的：执行器落库用的是 ``status``（复用 ``ToolResult.status``），
    而很早的测试夹具里写的是布尔值。判错一边都会把"做成了"读成"没做成"。
    """

    status = _text((step or {}).get("status")).lower()
    if status:
        return status == "ok"
    return bool((step or {}).get("ok"))


def _steps(task: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = (task or {}).get("steps")
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw)
        except Exception:
            raw = []
    return [dict(item) for item in (raw or ()) if isinstance(item, Mapping)]


@dataclass(frozen=True)
class Candidate:
    """一条提炼结果（还没入库）。``reason`` 非空 = 没有提炼，并说明为什么。"""

    situation: str = ""
    method: str = ""
    limitations: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    dependency: str = ""
    reason: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.situation and self.method and self.evidence)

    def as_knowledge(self, *, scope: str = "", persona_id: str = "", now: float = 0.0):
        """转成一条**候选**经验（还没发布，等 P3-3 校验）。"""

        if not self.ok:
            return knowledge.Experience()
        return knowledge.build(
            situation=self.situation,
            method=self.method,
            limitations="；".join(self.limitations),
            evidence=self.evidence,
            dependency=self.dependency,
            scope=scope,
            persona_id=persona_id,
            source="agent",
            confidence=0.4,
            now=now,
            # 经验默认半年后失效：工具生态会变，旧经验不该永久有效
            ttl_seconds=180 * 24 * 3600,
        )


def mine(
    task: Mapping[str, Any],
    *,
    receipts: Iterable[Mapping[str, Any]] = (),
) -> Candidate:
    """从一条**已经结束**的任务提炼候选（纯函数、不写库、不调模型）。"""

    row = dict(task or {})
    status = _text(row.get("status"))
    if status != "succeeded":
        return Candidate(reason=f"这条任务不是做成的（{status or '没状态'}），不提炼")
    steps = _steps(row)
    if not steps:
        return Candidate(reason="没有分步记录，说不清是怎么做成的")
    ok_steps = [step for step in steps if step_succeeded(step)]
    tools: list[str] = []
    evidence: list[str] = []
    by_call = {
        _text(item.get("tool_call_id")): dict(item)
        for item in (receipts or ())
        if _text(item.get("tool_call_id"))
    }
    for step in ok_steps:
        tool = _text(step.get("tool"))
        if tool and tool not in tools:
            tools.append(tool)
        call_id = _text(step.get("tool_call_id"))
        if call_id:
            evidence.append(call_id)
    if not tools:
        return Candidate(reason="没有一次成功的工具调用，算不上「做这类事的方法」")
    # 证据也允许来自回执（有些路径只留回执、没写进 steps）
    if not evidence:
        evidence = [key for key in by_call if key][:MAX_TOOLS]
    if not evidence:
        return Candidate(reason="没有可追溯的证据（回执 id 都没有），不提炼")
    goal = " ".join(_text(row.get("goal")).split())
    if not goal:
        return Candidate(reason="任务没写清要办什么，提炼出来的方法没意义")
    situation = goal if len(goal) <= 40 else goal[:39] + "…"
    method = "、".join(f"用 {name}" for name in tools[:MAX_TOOLS])
    if len(method) > MAX_METHOD_CHARS:
        method = method[: MAX_METHOD_CHARS - 1] + "…"
    limitations: list[str] = []
    for step in steps:
        if step_succeeded(step):
            continue
        tool = _text(step.get("tool")) or "某一步"
        reason = _text(step.get("error")) or _text(step.get("note"))
        limitations.append(f"{tool} 那步没成" + (f"（{reason}）" if reason else ""))
    return Candidate(
        situation=situation,
        method=method,
        limitations=tuple(limitations[:3]),
        evidence=tuple(evidence[:MAX_TOOLS]),
        dependency=knowledge.dependency_hash(*tools[:MAX_TOOLS]),
    )


def should_store(
    candidate: Candidate,
    *,
    existing: Mapping[str, Any] | None = None,
) -> tuple[bool, str]:
    """要不要入库（去重 + 门槛）。返回 ``(要不要, 为什么)``。"""

    if not candidate.ok:
        return False, candidate.reason or "没有可提炼的内容"
    item = knowledge.from_row(existing) if existing else None
    if item is None:
        return True, "新候选"
    if item.status == knowledge.STATUS_REVOKED:
        # 撤销过的做法不许被"又做成一次"悄悄复活——那是人的判断，不是系统的
        return False, "这条经验被撤销过，不再自动入库"
    return True, "已有同一条，只追加证据"


def _merge_verified_note(old_note: str, goal: str) -> str:
    """把实操验证过的新案例按去重上限 5 条并入 skill.note。"""

    sample = " ".join(_text(goal).split())
    if len(sample) > 36:
        sample = sample[:35] + "…"
    cases: list[str] = []
    prefix = "已验证案例："
    raw = _text(old_note)
    if raw.startswith(prefix):
        raw = raw[len(prefix):]
    for part in raw.split("、"):
        p = part.strip()
        if p and p not in cases and p != sample:
            cases.append(p)
    if sample:
        cases.append(sample)
    kept = cases[-5:]
    return prefix + "、".join(kept) if kept else ""


def _classify_generalized_skill(
    used_tools: list[str],
) -> tuple[str, str, tuple[str, ...], str, list[dict[str, str]], str]:
    """根据本次实操验证成功的工具档位组合，抽象出通用的「同类能力」模板。"""

    read_tools = [t for t in used_tools if agent_tools.tool_tier(t) == agent_tools.TIER_READ or agent_tools.is_research_tool(t)]
    kb_tools = [t for t in used_tools if str(t).startswith("astr_kb_")]
    art_tools = [t for t in used_tools if agent_tools.tool_tier(t) == agent_tools.TIER_ARTIFACT and t not in (agent_tools.PLUGIN_DRAFT_TOOL, agent_tools.PLUGIN_INSTALL_TOOL)]
    send_tools = [t for t in used_tools if agent_tools.tool_tier(t) == agent_tools.TIER_SEND]
    code_tools = [t for t in used_tools if agent_tools.tool_tier(t) == agent_tools.TIER_CODE]
    history_tools = [t for t in used_tools if t in (agent_tools.HISTORY_LOOKUP_TOOL, agent_tools.EXPERIENCE_LOOKUP_TOOL)]
    forge_tools = [t for t in used_tools if t in (agent_tools.PLUGIN_DRAFT_TOOL, agent_tools.PLUGIN_INSTALL_TOOL)]
    world_tools = [t for t in used_tools if t == agent_tools.WORLD_EDIT_TOOL]

    if world_tools:
        return (
            "世界场景与配置扩展",
            "已实操跑通往虚拟世界增改场景地点、连通路线或自定义动作的完整流程：加新地方、新动作或微调世界设定这一类事我都能安全完成。",
            ("加个场景", "加个地方", "新场景", "加个动作", "改世界", "扩展世界", "新地区", "新区域"),
            "只是闲聊逛逛、不打算改动世界地图或动作清单时不用编辑配置。",
            [
                {"text": "先看清当前已有区域、场景和动作，不重复创建", "action": agent_tools.WORLD_INSPECT_TOOL},
                {"text": "用结构化工具添加或更新节点、连线与动作并热加载", "action": agent_tools.WORLD_EDIT_TOOL},
                {"text": "新场景建好后亲自走过去看一眼或试一次新动作验收", "action": "walk_to"},
            ],
            "自动备份已生成、Pydantic 校验与热加载成功，且新场景连通可达。",
        )
    if forge_tools:
        return (
            "插件草稿开发与能力扩展",
            "已实操跑通插件草稿开发与校验流程：在主人同意前提下，为自己扩展新工具或长期功能这一类开发任务我都能配合完成。",
            ("插件", "新功能", "扩展能力", "工具开发", "做个插件"),
            "一次性查询或写文档的小活不用写插件。",
            [
                {"text": "先向主人请示确认需求与范围", "action": ""},
                {"text": "用插件工坊工具写草稿并校验", "action": forge_tools[0]},
                {"text": "核对回执并在允许后试用验收", "action": forge_tools[-1]},
            ],
            "草稿校验通过、能力描述清晰且未越权安装。",
        )
    if kb_tools:
        return (
            "知识库查阅与要点提炼",
            "已实操跑通从 AstrBot 知识库检索并提炼要点：凡是查库里已有书籍、文档、资料并总结心得这一类事我都能做。",
            ("知识库", "查资料", "看书", "笔记", "总结", "书里", "文档", "提炼"),
            "库里空无一物或闲聊寒暄时别硬编内容。",
            [
                {"text": "按关键词检索知识库真实片段", "action": kb_tools[0]},
                {"text": "对照检索原文提炼要点，不编造书名", "action": art_tools[0] if art_tools else ""},
                {"text": "用 save_note 记牢或按需分享给对方", "action": send_tools[0] if send_tools else ""},
            ],
            "所有要点均能对照知识库原文，不臆造未出现的书名或事实。",
        )
    if (read_tools and art_tools) or (art_tools and send_tools) or art_tools:
        r_act = read_tools[0] if read_tools else ""
        w_act = art_tools[0]
        s_act = send_tools[0] if send_tools else "send_artifact"
        steps: list[dict[str, str]] = []
        if r_act:
            steps.append({"text": "先检索并核实核心资料与关键参数", "action": r_act})
        else:
            steps.append({"text": "先梳理需求结构与核心要点", "action": ""})
        steps.append({"text": "整理成结构清晰、可直接使用的文档写入产物目录", "action": w_act})
        steps.append({"text": "自检质量无误后交付对方或存下重点", "action": s_act})
        return (
            "资料调研与文档整理交付",
            "已实操跑通「查资料→整理结构化文档→审阅/发文件」这类任务：不止限于上次的具体主题，攻略、调研报告、对比表、学习笔记、清单指南这一类需求我都能办。",
            ("整理", "指南", "攻略", "报告", "调研", "对比", "总结", "写一份", "文档", "清单", "笔记", "资料"),
            "随口闲聊或一句话就能答完的小问题，不必写文件兴师动众。",
            steps,
            "文档完整无 TODO、要点准确清晰，产物文件真实可发。",
        )
    if code_tools:
        return (
            "脚本计算与数据分析",
            "已实操跑通在受限环境运行代码/脚本解决问题：数据统计、格式转换、批量计算、图表生成这一类任务我都能办。",
            ("计算", "统计", "分析", "脚本", "代码", "表格", "数据", "转换", "画图"),
            "不需要写代码的简单常识提问不必起沙盒。",
            [
                {"text": "拆解计算目标与输入输出格式", "action": ""},
                {"text": "在受限环境运行代码并读取真实输出", "action": code_tools[0]},
                {"text": "核对结果或生成对应产物交付", "action": art_tools[0] if art_tools else ""},
            ],
            "只报代码真实跑出来的数值或文件，不脑补结果。",
        )
    if history_tools:
        return (
            "群聊与经历复盘整理",
            "已实操跑通翻查聊天留档与每日经历记录：回顾之前聊过什么、整理群聊纪要或核对过往事项这一类任务我都能做。",
            ("聊天记录", "之前说过", "上次聊", "复盘", "纪要", "回顾", "经历", "翻记录"),
            "当前对话里一眼就看得到最近几句时不用另翻库。",
            [
                {"text": "按关键词或时间窗查询真实留档", "action": history_tools[0]},
                {"text": "按时间线或主题汇总关键原话与事实", "action": ""},
            ],
            "只引用查到的真实记录，翻不到的范围如实说明。",
        )
    if read_tools:
        return (
            "联网检索与事实核实",
            "已实操跑通联网查证并汇总结论：查最新动态、核对参数/价格/方法、搜集参考资料这一类信息查询我都能办。",
            ("查一下", "搜一下", "最新", "怎么样", "对比", "攻略", "教程", "核实", "查资料"),
            "纯情绪陪伴、寒暄聊天时不用去搜索打断气氛。",
            [
                {"text": "提炼明确检索关键词去查一手信息", "action": read_tools[0]},
                {"text": "交叉核对关键数字与来源并用自己口吻汇报", "action": ""},
            ],
            "结论与关键数字均来自真实搜索结果，查不到如实直说。",
        )
    first = used_tools[0]
    return (
        "多步骤工具协同办事",
        "已实操跑通组合调用工具完成具体任务：类似需要分步查询、处理或交付的实操需求我都能接。",
        ("帮我做", "处理一下", "整理", "生成", "办一下", "查并整理"),
        "一句话能直接回复的小事不必开任务。",
        [
            {"text": "拆分需求并挑出最合适的工具顺序执行", "action": first},
            {"text": "核对真实工具回执再汇报或交付", "action": used_tools[-1]},
        ],
        "所有关键结论均对应真实工具回执。",
    )


def generalize_skill(
    task: Mapping[str, Any],
    *,
    receipts: Iterable[Mapping[str, Any]] = (),
    existing: Mapping[str, Any] | None = None,
    now: float = 0.0,
) -> skill_policy.Skill:
    """从一条做成的 Agent 任务提炼「同类泛化能力」Skill（不写库、不调模型）。

    与 :func:`mine` 的关系：``mine`` 记录「那一次具体怎么做」，``generalize_skill``
    抽象出「这一类事以后我都会做」，让她在陌生话题与新任务里也能认出自己能干什么。
    """

    candidate = mine(task, receipts=receipts)
    if not candidate.ok:
        return skill_policy.Skill()
    steps = _steps(task)
    used_tools: list[str] = []
    for step in steps:
        if not step_succeeded(step):
            continue
        tname = _text(step.get("tool"))
        if tname and tname not in used_tools:
            used_tools.append(tname)
    if not used_tools:
        return skill_policy.Skill()

    title, summary, triggers, when_not, step_defs, verify = _classify_generalized_skill(used_tools)
    old_skill = skill_policy.from_row(existing) if existing else None
    merged_caps = list(used_tools)
    if old_skill is not None:
        for c in old_skill.capabilities:
            if c and c not in merged_caps:
                merged_caps.append(c)
    merged_note = _merge_verified_note(old_skill.note if old_skill else "", candidate.situation)
    stamp = float(now or 0.0)
    built = skill_policy.build(
        title=title,
        when_to_use=triggers,
        steps=step_defs,
        capabilities=merged_caps,
        summary=summary,
        when_not=when_not,
        verify=verify,
        tags=("泛化能力", "实操沉淀"),
        scope="general",
        source=skill_policy.SOURCE_AGENT,
        status=skill_policy.STATUS_ACTIVE,
        note=merged_note,
        version=(int(old_skill.version) + 1) if old_skill else 1,
        use_count=int(old_skill.use_count) if old_skill else 0,
        last_used_at=float(old_skill.last_used_at) if old_skill else 0.0,
        now=stamp,
    )
    if old_skill is not None and built.skill_id and float(old_skill.created_at or 0.0) > 0:
        return skill_policy.Skill(
            **{
                **built.__dict__,
                "created_at": float(old_skill.created_at),
                "updated_at": stamp or float(old_skill.updated_at or 0.0),
            }
        )
    return built
