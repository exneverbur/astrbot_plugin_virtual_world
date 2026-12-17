"""B3：**谁能被调、文件能写到哪** —— 纯策略，不碰 IO、不碰模型。

方案见 `.vwtest/b3-executor-plan.md` §2。这一层只回答三个问题：

1. 这个工具属于哪一档（只读 / 生成文件 / 发文件 / 执行代码）？**认不出来的一律不许**；
2. 当前这几个子开关下，宿主里那批工具**实际允许**的是哪几个？
3. 她自己生成的产物文件**允许落在哪**（路径规范化 + 越界拒绝）？

引擎只负责把 `world.agent` 的开关、`available_tools()` 的清单、以及产物根目录喂进来；
判断本身在这里，所以可以脱离引擎单测。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

TIER_READ = "read"
TIER_ARTIFACT = "artifact"
TIER_SEND = "send"
TIER_CODE = "code"

TIERS = (TIER_READ, TIER_ARTIFACT, TIER_SEND, TIER_CODE)

ACTION_TIER = "action"
"""**动作点名要的工具**（用户 m31581 问的「只有我配置到 vw 的动作里的工具吗」）。

不进 ``TIERS``：那四档是"这个工具能干什么"的风险分级，这一类是"主人在世界配置里
亲手写的动作要用它"。按动作放行，但**分级优先**：名字认得出是执行代码 / 写文件 /
发文件，照旧吃那个子开关，一条动作不能当后门。
"""

TIER_LABELS = {
    TIER_READ: "只读",
    TIER_ARTIFACT: "生成文件",
    TIER_SEND: "发送文件",
    TIER_CODE: "执行代码",
}

# 档位 → 管它的那个子开关（`world.agent` 的字段名）
TIER_SWITCHES = {
    TIER_READ: "history_lookup_enabled",
    TIER_ARTIFACT: "artifact_generation_enabled",
    TIER_SEND: "file_send_enabled",
    TIER_CODE: "code_execution_enabled",
}

# 精确名优先（这几个名字前缀互不包含，写全最稳）
CODE_TOOL_NAMES = frozenset(
    {
        "astrbot_execute_python",
        "astrbot_execute_shell",
        "astrbot_execute_ipython",
        "astrbot_shell_session",
        "astrbot_execute_browser",
        "astrbot_execute_browser_batch",
        "astrbot_run_browser_skill",
    }
)

ARTIFACT_TOOL_NAMES = frozenset(
    {
        "astrbot_file_write_tool",
        "astrbot_file_edit_tool",
    }
)

SEND_TOOL_NAMES = frozenset(
    {
        "astrbot_upload_file",
        "astrbot_download_file",
        "send_message_to_user",
    }
)

# 只读类：只要宿主注册了就允许（前缀匹配，版本升级加了新工具也自动覆盖）
READ_TOOL_PREFIXES = (
    "web_search",
    "tavily",
    "firecrawl",
    "astr_kb_search",
    "astrbot_file_read_tool",
    "astrbot_grep_tool",
    "astrbot_get_execution_history",
    # 宿主那三个 skill 只读工具（list/get/evaluate）已经不在宿主清单里了，
    # 放行名单再留着就是自相矛盾：她会被允许调一件根本不存在的工具。
)

RESEARCH_TOOL_PREFIXES = (
    "web_search",
    "tavily",
    "firecrawl",
    "astr_kb_search",
)
"""能"查资料"的那几个（用户 m30450 第 7 条：办不成时先查再办）。

它们本来就在只读档里，这里单列一份，是为了让执行器在**某一步失败之后**知道
"还有一招没试"——用这几样去找做法，而不是照着同一个错参数再来一遍。
"""


def is_research_tool(name: Any) -> bool:
    """这个工具是不是"查资料"用的（网页搜索 / 抓网页 / 知识库检索）。

    名字对不上前缀也要认（``deepseek_web_search``、``bocha_web_search`` 这类
    带别的插件前缀的写法），所以 ``web_search`` 用**包含**判断。
    """

    key = str(name or "").strip().lower()
    if not key:
        return False
    if "web_search" in key or "web_fetch" in key:
        return True
    return key.startswith(RESEARCH_TOOL_PREFIXES)


HISTORY_LOOKUP_TOOL = "vw_history_lookup"
"""**插件自己提供的**只读工具（B2 的聊天记录查询）：宿主里没有它，不走前缀匹配。

它在引擎里由插件自己执行（和"生成文件 / 发送文件"两档一样不走 `_call_tool`），
所以 :func:`allowed_tools` 只管宿主工具清单，而 :func:`internal_tools` 单独按
``history_lookup_enabled`` 开关把它加进来。名字带 ``vw_`` 前缀，在工具清单里一眼
看得出"这是虚拟世界自己给的"，也不会与宿主或别的插件撞名。
"""

EXPERIENCE_LOOKUP_TOOL = "vw_experience_lookup"
"""**插件自己提供的**只读工具（E3 的"翻自己的经历账"）。

与 `vw_history_lookup` 同一档、同一个子开关（`history_lookup_enabled` = "允许她查记录"）：
两件事都是"翻过去的记录"，分成两个开关只会让人多关一个。区别在数据源：
前者翻聊天留档，后者翻每日经历账（她今天做过什么、成没成、为什么没成）。
"""

PLUGIN_DRAFT_TOOL = "vw_plugin_draft"
"""**插件自己提供的**工具（用户 m31581）：把一份 AstrBot 插件草稿写进 ``drafts/``。

只写草稿、不碰宿主，所以默认跟着 ``plugin_forge_enabled`` 一起开——真正危险的是
下面那个"装进 data/plugins 并加载"的 :data:`PLUGIN_INSTALL_TOOL`。
"""

PLUGIN_INSTALL_TOOL = "vw_plugin_install"
"""**插件自己提供的**工具：把草稿真装进宿主、加载，并挂成她能用的动作。

两个开关同时开着她才看得见这个工具：``plugin_forge_enabled``（允许她写插件）与
``plugin_forge_auto_install``（允许她**自己装**）。后者默认关，关着时她只能写草稿、
由人在页面上按下"装上"——这一层是用户 m31581 说的"要在主人的许可下"。
"""

PLUGIN_READ_TOOL = "vw_plugin_read"
"""读取她自己插件工坊写过的草稿清单与源码文件（只读），便于增改已有插件。"""

WORLD_INSPECT_TOOL = "vw_world_inspect"
"""只读查看 Solis 世界当前已有的区域、场景节点、连通路线与动作清单。"""

WORLD_EDIT_TOOL = "vw_world_edit"
"""受控增改删与回滚 Solis 世界配置（场景节点、路线连接、区域、自定义动作），每次改前自动备份并热重载。"""

ARTIFACT_WRITE_TOOL = "vw_write_artifact"
"""把要发给用户的最终文档/指南写入当前任务专属产物目录并登记台账（与沙盒工作区文件工具分开，互不冲突）。"""

ARTIFACT_SEND_TOOL = "vw_send_artifact"
"""将当前任务已生成并登记台账的产物文件发送给用户或当前会话。"""


def worker_tools(allowed: Mapping[str, str]) -> dict[str, str]:
    """Only SOLIS may deliver; filter both explicit names and host tier aliases."""
    return {name: tier for name, tier in allowed.items()
            if tier != TIER_SEND and name not in SEND_TOOL_NAMES and name != ARTIFACT_SEND_TOOL}


OFFICIAL_SKILL_MANAGE_TOOL = "vw_official_skill_manage"
"""直接查看、新增、修改、启停或删除 AstrBot 官方 SkillManager（SKILL.md）里的技能文档。"""

INTERNAL_TOOLS: dict[str, str] = {
    HISTORY_LOOKUP_TOOL: TIER_READ,
    EXPERIENCE_LOOKUP_TOOL: TIER_READ,
    WORLD_INSPECT_TOOL: TIER_READ,
    WORLD_EDIT_TOOL: TIER_ARTIFACT,
    ARTIFACT_WRITE_TOOL: TIER_ARTIFACT,
    ARTIFACT_SEND_TOOL: TIER_SEND,
    OFFICIAL_SKILL_MANAGE_TOOL: TIER_ARTIFACT,
    PLUGIN_READ_TOOL: TIER_READ,
    PLUGIN_DRAFT_TOOL: TIER_ARTIFACT,
    PLUGIN_INSTALL_TOOL: TIER_ARTIFACT,
}
"""插件自带工具 → 档位（档位决定它吃哪个子开关）。"""

INTERNAL_REQUIRED_SWITCHES: dict[str, tuple[str, ...]] = {
    PLUGIN_READ_TOOL: ("plugin_forge_enabled",),
    PLUGIN_DRAFT_TOOL: ("plugin_forge_enabled",),
    PLUGIN_INSTALL_TOOL: ("plugin_forge_enabled", "plugin_forge_auto_install"),
    WORLD_EDIT_TOOL: ("world_edit_enabled", "artifact_generation_enabled"),
    OFFICIAL_SKILL_MANAGE_TOOL: ("world_edit_enabled", "artifact_generation_enabled"),
}
"""少数工具要**同时**满足几个开关（按档位只够用一个）。

插件工坊这两件：写草稿要"允许她写插件"，真装还要"允许她自己装"。两个开关都在
``world.agent`` 上，默认都是关的。
"""

INTERNAL_TOOL_SPECS: dict[str, dict[str, Any]] = {
    HISTORY_LOOKUP_TOOL: {
        "description": "翻查当前会话或目标群的聊天留档记录（只读），用来回顾之前聊过什么。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要查的关键词、人名或话题（可留空查看最近记录）"},
                "days": {"type": "integer", "description": "往前查几天（默认 7）"},
                "limit": {"type": "integer", "description": "最多返回条数（默认 20）"},
            },
        },
    },
    EXPERIENCE_LOOKUP_TOOL: {
        "description": "翻查自己最近做过的任务、动作经历与成败记录（只读）。",
        "parameters": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "日期 YYYY-MM-DD（可留空查最近）"},
                "query": {"type": "string", "description": "关键词过滤（可选）"},
                "limit": {"type": "integer", "description": "最多返回条数（默认 15）"},
            },
        },
    },
    WORLD_INSPECT_TOOL: {
        "description": "查看 Solis 虚拟世界当前已有的区域(zones)、场景地点(nodes)、连通路线(edges)和动作(actions)清单（只读）。动世界配置前先调用它确认现有 id，别重复造。",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "description": "过滤部分：all / nodes / actions / zones（默认 all）"},
            },
        },
    },
    WORLD_EDIT_TOOL: {
        "description": (
            "受控新增、修改、删除或回滚 Solis 世界内容（区域、场景地点、连通路线、自定义动作）。"
            "每次写入前会自动备份并做 Pydantic 校验与热重载；禁止修改或删除内置核心动作。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": [
                        "add_node",
                        "update_node",
                        "delete_node",
                        "add_edge",
                        "remove_edge",
                        "add_zone",
                        "update_zone",
                        "add_action",
                        "update_action",
                        "delete_action",
                        "rollback_last_edit",
                    ],
                    "description": "要执行的世界编辑操作类型",
                },
                "id": {"type": "string", "description": "目标区域/场景/动作的唯一英文 id（下划线字母数字，如 rooftop_observatory）"},
                "name": {"type": "string", "description": "中文显示名（如「天台观星台」「看星星」）"},
                "zone_id": {"type": "string", "description": "add_node 时所属区域 id（可留空自动用现有主场区域）"},
                "prompt": {"type": "string", "description": "场景地点提示词 / 氛围描写（add_node / update_node 用）"},
                "connect_to": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "add_node 时顺手连向的已有场景 id 列表（双向连通，避免新场景走不过去）",
                },
                "from_node": {"type": "string", "description": "add_edge 起点场景 id"},
                "to_node": {"type": "string", "description": "add_edge 终点场景 id"},
                "ticks": {"type": "integer", "description": "路线耗时 tick 数（默认 1）"},
                "bidirectional": {"type": "boolean", "description": "路线是否双向连通（默认 true）"},
                "note": {"type": "string", "description": "add_zone / update_zone 时的区域说明"},
                "scope": {"type": "string", "enum": ["global", "node"], "description": "动作生效范围（add_action / update_action 用，默认 node）"},
                "nodes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "当动作 scope=node 时允许做这个动作的场景 id 列表",
                },
                "description": {"type": "string", "description": "动作说明（写清楚什么时候适合做）"},
                "template": {"type": "string", "description": "动作播报模板（可选）"},
                "category": {"type": "string", "enum": ["instant", "continuous"], "description": "动作类型 instant 或 continuous（默认 instant）"},
                "duration_ticks": {"type": "integer", "description": "持续动作时长（默认 1）"},
            },
            "required": ["op"],
        },
    },
    PLUGIN_READ_TOOL: {
        "description": "读取插件工坊 drafts/ 里已有插件草稿清单及指定源码文件（只读），方便在原有插件基础上直接修改。",
        "parameters": {
            "type": "object",
            "properties": {
                "slug": {"type": "string", "description": "草稿 slug（留空则返回全部草稿列表）"},
                "filename": {"type": "string", "description": "要读的文件相对路径，如 main.py（留空则返回该草稿内文件清单）"},
            },
        },
    },
    PLUGIN_DRAFT_TOOL: {
        "description": (
            "写一份 AstrBot 插件草稿（只写进 drafts/，不装）。"
            "先只给 tool_name 就能拿到一份能装上的骨架；之后每次只给 files 里要改的那个文件，"
            "没提到的文件保留上一版。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "草稿名（中文即可，用来生成 slug）"},
                "tool_name": {
                    "type": "string",
                    "description": "这个插件提供的工具名（小写字母/数字/下划线，形如 vw_memo_note）",
                },
                "files": {
                    "type": "object",
                    "description": (
                        "相对路径 → 文件正文；如 {\"main.py\": \"...\", \"metadata.yaml\": \"...\"}。"
                        "也接受 [{\"path\": \"main.py\", \"content\": \"...\"}] 这种列表。"
                    ),
                },
                "action_name": {
                    "type": "string",
                    "description": (
                        "装好后挂在世界里的动作名，**10 个字以内的中文**（例如「记事本」）。"
                        "她以后在提示词里就靠这个名字认出这项本事。"
                    ),
                },
                "desc": {
                    "type": "string",
                    "description": (
                        "这个动作**什么时候该用**的一句话（例如「把一件要做的事记下来，"
                        "之后能查、能删」）。这句会原样进提示词，别写成「配合某工具使用」。"
                    ),
                },
                "note": {"type": "string", "description": "给自己留的一句话（为什么做它）"},
            },
            "required": ["tool_name"],
        },
    },
    PLUGIN_INSTALL_TOOL: {
        "description": "把写好的草稿真装进 AstrBot、加载它，并挂成她能调的动作。",
        "parameters": {
            "type": "object",
            "properties": {
                "slug": {"type": "string", "description": "要装的草稿 slug（vw_plugin_draft 回执里那个）"},
            },
            "required": ["slug"],
        },
    },
    ARTIFACT_WRITE_TOOL: {
        "description": "写入文本、将正文排版成真实 PDF，或登记任务目录已有成品。不要登记中间文件。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "纯文件名，不含目录或斜杠"},
                "content": {"type": "string", "description": "写入文本或排版 PDF 时传完整正文"},
                "render_pdf": {"type": "boolean", "description": "生成 PDF 时传 true，name 以 .pdf 结尾，content 用标题、段落和列表，不用表格、图片或 HTML。与 register_existing 互斥。"},
                "register_existing": {"type": "boolean", "description": "登记已有成品时设为 true，不传 content"},
            },
            "required": ["name"],
        },
    },
    ARTIFACT_SEND_TOOL: {
        "description": "把当前任务已经登记在产物台账里的文件发送给用户或群聊（不传 filename 时默认发最近产出的那份）。",
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "要发送的产物文件名"},
                "caption": {"type": "string", "description": "随文件附带的一句说明（可选）"},
            },
        },
    },
    OFFICIAL_SKILL_MANAGE_TOOL: {
        "description": "直接查看、新增、修改、启停或删除 AstrBot 官方 SkillManager（SKILL.md）里的可复用技能，使其对 AstrBot 官方 Agent 立即可见可用（不允许覆盖只读/插件或沙盒预设 Skill）。",
        "parameters": {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["list", "read", "upsert", "set_active", "delete"],
                    "description": "操作类型：list / read / upsert / set_active / delete",
                },
                "name": {"type": "string", "description": "Skill 唯一英文/数字标识名，如 weekly_summary_guide"},
                "description": {"type": "string", "description": "一句话适用描述（AstrBot 靠这句决定何时触发该 SKILL.md，upsert 时必填）"},
                "body": {"type": "string", "description": "SKILL.md 正文步骤、规范与注意事项（upsert 时必填）"},
                "active": {"type": "boolean", "description": "是否启用该 Skill（默认 true）"},
                "active_only": {"type": "boolean", "description": "list 时是否仅列已启用的 Skill"},
            },
            "required": ["op"],
        },
    },
}
"""插件自带工具的参数说明书（宿主里没有它们，规划模型得靠这份知道怎么调）。

2026-10-19 真机验收逮到过：只把名字放进"允许清单"、不补说明书，规划提示里它们会被
写成"宿主里不可用"——她于是停下来跟主人说"我没有能写插件的那一块"。
"""


INTERNAL_TOOL_ORDER: tuple[str, ...] = (
    HISTORY_LOOKUP_TOOL,
    EXPERIENCE_LOOKUP_TOOL,
    WORLD_INSPECT_TOOL,
    WORLD_EDIT_TOOL,
    OFFICIAL_SKILL_MANAGE_TOOL,
    ARTIFACT_WRITE_TOOL,
    ARTIFACT_SEND_TOOL,
    PLUGIN_READ_TOOL,
    PLUGIN_DRAFT_TOOL,
    PLUGIN_INSTALL_TOOL,
)

TOOL_CATALOG_META: dict[str, dict[str, str]] = {
    # ---- Solis 内置工具（10 个） ----
    HISTORY_LOOKUP_TOOL: {
        "label": "聊天记录检索",
        "desc": "翻查当前会话或群聊历史留档，回顾之前聊过的内容。",
        "group": "solis",
        "icon": "history",
        "risk": "normal",
    },
    EXPERIENCE_LOOKUP_TOOL: {
        "label": "经历账本查询",
        "desc": "翻查自己最近做过的任务、动作经历与成败记录。",
        "group": "solis",
        "icon": "book",
        "risk": "normal",
    },
    WORLD_INSPECT_TOOL: {
        "label": "查看世界结构",
        "desc": "只读查看当前世界的区域、场景地点、路线与动作清单。",
        "group": "solis",
        "icon": "map",
        "risk": "normal",
    },
    WORLD_EDIT_TOOL: {
        "label": "编辑世界内容",
        "desc": "增改删或回滚世界场景、路线与自定义动作（写前自动备份）。",
        "group": "solis",
        "icon": "edit",
        "risk": "normal",
    },
    OFFICIAL_SKILL_MANAGE_TOOL: {
        "label": "官方技能管理",
        "desc": "查看、新增、修改或启停 AstrBot 官方 SKILL.md 技能文档。",
        "group": "solis",
        "icon": "sparkles",
        "risk": "normal",
    },
    ARTIFACT_WRITE_TOOL: {
        "label": "任务产物写入",
        "desc": "将报告、攻略等成品写入当前任务产物目录并登记台账。",
        "group": "solis",
        "icon": "file_plus",
        "risk": "normal",
    },
    ARTIFACT_SEND_TOOL: {
        "label": "产物文件发送",
        "desc": "将当前任务已生成并登记台账的产物文件发送给用户或群聊。",
        "group": "solis",
        "icon": "send",
        "risk": "normal",
    },
    PLUGIN_READ_TOOL: {
        "label": "查看插件草稿",
        "desc": "读取插件工坊 drafts/ 里已有的草稿列表与源码文件。",
        "group": "solis",
        "icon": "file_code",
        "risk": "normal",
    },
    PLUGIN_DRAFT_TOOL: {
        "label": "编写插件草稿",
        "desc": "生成或修改 Solis 扩展 / AstrBot 插件草稿（仅写草稿，不装入宿主）。",
        "group": "solis",
        "icon": "wrench",
        "risk": "high",
    },
    PLUGIN_INSTALL_TOOL: {
        "label": "自动安装插件",
        "desc": "将校验通过的插件草稿直接装入 AstrBot 并热加载生效。",
        "group": "solis",
        "icon": "package",
        "risk": "high",
    },
    # ---- AstrBot 宿主基础与沙盒工具 ----
    "astrbot_execute_shell": {
        "label": "命令执行",
        "desc": "在宿主沙盒中执行 Shell 命令（bash、脚本、工具链等）。",
        "group": "host",
        "icon": "terminal",
        "risk": "high",
    },
    "astrbot_shell_session": {
        "label": "交互终端",
        "desc": "开启并操作持久化交互式终端会话。",
        "group": "host",
        "icon": "terminal",
        "risk": "high",
    },
    "astrbot_execute_python": {
        "label": "Python 执行",
        "desc": "在宿主沙盒环境中运行 Python 代码并返回输出。",
        "group": "host",
        "icon": "code",
        "risk": "high",
    },
    "astrbot_execute_ipython": {
        "label": "IPython 执行",
        "desc": "在持久化 IPython 内核中分步执行脚本与分析。",
        "group": "host",
        "icon": "code",
        "risk": "high",
    },
    "astrbot_execute_browser": {
        "label": "浏览器操作",
        "desc": "控制宿主无头浏览器访问网页、点击与提取页面状态。",
        "group": "host",
        "icon": "globe",
        "risk": "high",
    },
    "astrbot_execute_browser_batch": {
        "label": "批量浏览器操作",
        "desc": "按脚本批量执行一组网页打开、点击与提取操作。",
        "group": "host",
        "icon": "globe",
        "risk": "high",
    },
    "astrbot_run_browser_skill": {
        "label": "浏览器技能",
        "desc": "调用宿主预置的浏览器自动化技能流程。",
        "group": "host",
        "icon": "globe",
        "risk": "high",
    },
    "astrbot_file_read_tool": {
        "label": "文件读取",
        "desc": "按路径与行号读取沙盒内文件内容，用于查看日志或代码。",
        "group": "host",
        "icon": "file_text",
        "risk": "normal",
    },
    "astrbot_file_write_tool": {
        "label": "文件写入",
        "desc": "在沙盒工作区创建或覆盖文件，用于写入脚本与配置文件。",
        "group": "host",
        "icon": "file_plus",
        "risk": "high",
    },
    "astrbot_file_edit_tool": {
        "label": "文件编辑",
        "desc": "对沙盒内文件做精确文本替换（比整文件覆盖更安全）。",
        "group": "host",
        "icon": "edit",
        "risk": "high",
    },
    "astrbot_grep_tool": {
        "label": "内容检索",
        "desc": "按关键词或正则在沙盒文件中搜索匹配行与文件路径。",
        "group": "host",
        "icon": "search",
        "risk": "normal",
    },
    "astrbot_get_execution_history": {
        "label": "执行历史",
        "desc": "查看宿主工具最近的代码或命令执行记录。",
        "group": "host",
        "icon": "history",
        "risk": "normal",
    },
    "astrbot_upload_file": {
        "label": "文件上传",
        "desc": "把沙盒工作区里的文件上传并发送给当前会话。",
        "group": "host",
        "icon": "upload",
        "risk": "normal",
    },
    "astrbot_download_file": {
        "label": "文件下载",
        "desc": "将执行过程中生成的文件生成或获取可下载文件地址。",
        "group": "host",
        "icon": "download",
        "risk": "normal",
    },
    "send_message_to_user": {
        "label": "主动发消息",
        "desc": "在后台任务执行期间直接向当前会话或用户发送一条消息。",
        "group": "host",
        "icon": "send",
        "risk": "normal",
    },
}


def _normalize_overrides(overrides: Any) -> dict[str, bool]:
    """规整单工具开关覆盖表：只收非空工具名与布尔值。"""

    if not isinstance(overrides, Mapping):
        return {}
    cleaned: dict[str, bool] = {}
    for raw_key, raw_val in overrides.items():
        key = str(raw_key or "").strip()
        if key and isinstance(raw_val, bool):
            cleaned[key] = raw_val
    return cleaned


def tool_group(name: Any, source: str = "") -> str:
    """工具归类：``solis``（插件内置）、``host``（宿主沙盒基础工具）或 ``external``（外部插件/MCP/搜索）。"""

    key = str(name or "").strip()
    if not key:
        return "external"
    if key in INTERNAL_TOOLS:
        return "solis"
    meta = TOOL_CATALOG_META.get(key)
    if meta and meta.get("group"):
        return str(meta["group"])
    if (
        key in CODE_TOOL_NAMES
        or key in ARTIFACT_TOOL_NAMES
        or key in SEND_TOOL_NAMES
        or key.startswith(("astrbot_file_", "astrbot_grep_", "astrbot_get_execution_history"))
    ):
        return "host"
    _ = source
    return "external"


def _internal_tool_default_allowed(name: str, flags: Mapping[str, Any]) -> bool:
    """仅看粗粒度开关时，单个 Solis 内置工具是否应当放行。"""

    tier = INTERNAL_TOOLS.get(name)
    if not tier:
        return False
    if name == WORLD_INSPECT_TOOL:
        return flags.get("history_lookup_enabled") is True or (
            flags.get("world_edit_enabled") is True
            and flags.get("artifact_generation_enabled") is True
        )
    required = INTERNAL_REQUIRED_SWITCHES.get(name)
    if required:
        return all(flags.get(key) is True for key in required)
    switch = switch_of_tier(tier)
    return bool(switch and flags.get(switch) is True)


def internal_tools(
    *,
    switches: Mapping[str, Any] | None = None,
    master: bool = True,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """插件自带的那几个工具 → 当前允不允许（口径与 :func:`allowed_tools` 一致）。

    ``master=False``（总开关关着）一律回空表——关着就是"系统不存在"。
    ``overrides`` 支持单工具覆盖；但 ``vw_plugin_draft`` / ``vw_plugin_install`` 仍要求
    ``plugin_forge_risk_accepted=True`` 才允许打开，绝不静默绕过安全确认。
    """

    if not master:
        return {}
    flags = switches if isinstance(switches, Mapping) else {}
    ov = _normalize_overrides(overrides)
    picked: dict[str, str] = {}
    for name, tier in INTERNAL_TOOLS.items():
        if name in ov:
            if not ov[name]:
                continue
            if name in (PLUGIN_DRAFT_TOOL, PLUGIN_INSTALL_TOOL):
                # 兼容测试与调用方：若只传了 plugin_forge_enabled=True（旧调用），默认视为风险已确认；
                # 仅当显式传入 plugin_forge_risk_accepted=False 时严格拦截。
                if "plugin_forge_risk_accepted" in flags and flags.get("plugin_forge_risk_accepted") is not True:
                    continue
            picked[name] = tier
            continue
        if _internal_tool_default_allowed(name, flags):
            picked[name] = tier
    return picked



# 这几个名字属于"造东西/跑代码"，就算前缀命中只读也要让位（顺序：代码 > 产物 > 发送 > 只读）
def tool_tier(name: Any) -> str:
    """工具名 → 档位；**认不出来返回空串**（调用方按"不许"处理）。"""

    key = str(name or "").strip()
    if not key:
        return ""
    if key in CODE_TOOL_NAMES:
        return TIER_CODE
    if key in ARTIFACT_TOOL_NAMES:
        return TIER_ARTIFACT
    if key in SEND_TOOL_NAMES:
        return TIER_SEND
    if any(key.startswith(prefix) for prefix in READ_TOOL_PREFIXES):
        return TIER_READ
    return ""


def switch_of_tier(tier: Any) -> str:
    """档位 → 子开关名（认不出返回空串：调用方按"永远不许"处理）。"""

    return TIER_SWITCHES.get(str(tier or ""), "")


def allowed_tools(
    available: Any,
    *,
    switches: Mapping[str, Any] | None = None,
    master: bool = True,
    declared: Any = None,
    overrides: Mapping[str, Any] | None = None,
    external_enabled: bool = True,
) -> dict[str, str]:
    """宿主里那批工具 → **当前允许调用的**那批（``名字 → 档位``）。

    ``available`` 是引擎 ``available_tools()`` 的键（名字 -> 描述，或者就是名字序列，
    两种都给，别让调用方先转换）。``master=False``（总开关关着）一律回空表——
    关着就是"系统不存在"，不给出半个工具。

    ``declared`` 是**世界配置里那些动作点名要的工具**（用户 m31581 问的那个口子：
    「只有我配置到 vw 的动作里的工具吗」）。它们不在四档里、按动作放行；但**分级优先**：
    名字认得出是执行代码 / 写文件 / 发文件，照旧要那个子开关——一条动作不能当后门。

    ``overrides`` 支持单工具布尔覆盖；``external_enabled=False`` 会统一收起所有
    外部插件 / MCP / 搜索等 ``external`` 类工具。
    """

    if not master:
        return {}
    if isinstance(available, Mapping):
        names = [str(key).strip() for key in available if str(key or "").strip()]
    elif isinstance(available, (list, tuple, set, frozenset)):
        names = [str(item).strip() for item in available if str(item or "").strip()]
    else:
        return {}
    if isinstance(declared, Mapping):
        declared_set = {str(key).strip() for key in declared if str(key or "").strip()}
    elif isinstance(declared, (list, tuple, set, frozenset)):
        declared_set = {str(item).strip() for item in declared if str(item or "").strip()}
    else:
        declared_set = set()

    flags = switches if isinstance(switches, Mapping) else {}
    ov = _normalize_overrides(overrides)
    picked: dict[str, str] = {}
    for key in names:
        group = tool_group(key)
        if group == "external" and not external_enabled:
            continue
        tier = tool_tier(key)
        if tier:
            switch = switch_of_tier(tier)
            default_on = bool(switch and flags.get(switch) is True)
            resolved_tier = tier
        elif key in declared_set:
            default_on = True
            resolved_tier = ACTION_TIER
        else:
            default_on = False
            resolved_tier = "external" if group == "external" else TIER_READ

        if key in ov:
            enabled = ov[key]
        else:
            enabled = default_on
        if enabled:
            picked[key] = resolved_tier
    return picked


def _short_tool_desc(raw_desc: Any) -> str:
    """去掉工具描述末尾冗长的参数列表，只留第一句给人看的简介。"""

    text = str(raw_desc or "").strip()
    if not text:
        return "宿主或扩展提供的工具，详细用途见悬停说明。"
    for marker in ("\n参数：", "\r\n参数：", "（这个工具不需要参数）", "参数："):
        if marker in text:
            text = text.split(marker, 1)[0].strip()
    first_line = text.splitlines()[0].strip()
    if len(first_line) > 84:
        return first_line[:81].rstrip("，。；,; ") + "…"
    return first_line


def _external_source_label(name: str, raw_source: str, declared_set: set[str]) -> str:
    """为外部/扩展工具生成简洁中文来源标签。"""

    low = name.lower()
    if low.startswith("astr_kb_search"):
        return "知识库"
    if is_research_tool(name):
        return "联网搜索"
    if name in declared_set:
        return "动作绑定"
    src = str(raw_source or "").strip().lower()
    if src == "official":
        return "宿主内置"
    if "mcp" in src or low.startswith("mcp_"):
        return "MCP"
    return "插件"


def build_tool_catalog(
    available: Any,
    *,
    sources: Mapping[str, Any] | None = None,
    switches: Mapping[str, Any] | None = None,
    forge_switches: Mapping[str, Any] | None = None,
    declared: Any = None,
    overrides: Mapping[str, Any] | None = None,
    external_enabled: bool = True,
) -> list[dict[str, Any]]:
    """构造前端「工具卡片」使用的统一目录（按 solis / host / external 分组）。

    注意：这里的 ``default_enabled`` 与 ``enabled`` 始终按 ``master=True`` 计算，
    以便总开关暂时关闭时界面依然忠实回显每个工具已勾选的偏好状态。
    """

    flags = dict(switches or {})
    merged_internal_switches = {**flags, **(dict(forge_switches or {}))}
    ov = _normalize_overrides(overrides)
    src_map = dict(sources or {})

    if isinstance(available, Mapping):
        avail_map = {
            str(k).strip(): str(v or "") for k, v in available.items() if str(k or "").strip()
        }
    elif isinstance(available, (list, tuple, set, frozenset)):
        avail_map = {str(k).strip(): "" for k in available if str(k or "").strip()}
    else:
        avail_map = {}

    if isinstance(declared, Mapping):
        declared_set = {str(k).strip() for k in declared if str(k or "").strip()}
    elif isinstance(declared, (list, tuple, set, frozenset)):
        declared_set = {str(k).strip() for k in declared if str(k or "").strip()}
    else:
        declared_set = set()

    catalog: list[dict[str, Any]] = []

    # 1) Solis 内置工具（固定完整展示 10 个）
    for name in INTERNAL_TOOL_ORDER:
        tier = INTERNAL_TOOLS.get(name, TIER_READ)
        meta = TOOL_CATALOG_META.get(name, {})
        spec_desc = str((INTERNAL_TOOL_SPECS.get(name) or {}).get("description") or "").strip()
        default_on = _internal_tool_default_allowed(name, merged_internal_switches)
        if name in ov:
            if name in (PLUGIN_DRAFT_TOOL, PLUGIN_INSTALL_TOOL) and ov[name]:
                eff_on = merged_internal_switches.get("plugin_forge_risk_accepted") is not False
            else:
                eff_on = ov[name]
        else:
            eff_on = default_on
        catalog.append(
            {
                "name": name,
                "label": meta.get("label") or name,
                "desc": meta.get("desc") or _short_tool_desc(spec_desc),
                "full_desc": spec_desc or meta.get("desc") or "",
                "group": "solis",
                "tier": tier,
                "source": "Solis 内置",
                "icon": meta.get("icon") or "sparkles",
                "risk": meta.get("risk") or "normal",
                "default_enabled": bool(default_on),
                "enabled": bool(eff_on),
                "overridden": name in ov,
            }
        )

    # 2) 宿主工具：先算一遍默认与有效状态（不传 external_enabled=False 给卡片状态，让外部开关自己保持独立视图）
    default_host = allowed_tools(
        avail_map, switches=flags, master=True, declared=declared_set, overrides=None, external_enabled=True
    )
    eff_host = allowed_tools(
        avail_map, switches=flags, master=True, declared=declared_set, overrides=ov, external_enabled=True
    )

    host_items: list[dict[str, Any]] = []
    ext_items: list[dict[str, Any]] = []
    for name in sorted(avail_map):
        if name in INTERNAL_TOOLS:
            continue
        raw_desc = avail_map[name]
        raw_source = str(src_map.get(name) or "")
        grp = tool_group(name, raw_source)
        meta = TOOL_CATALOG_META.get(name, {})
        tier = tool_tier(name) or (ACTION_TIER if name in declared_set else "external")
        risk = meta.get("risk") or ("high" if tier in (TIER_CODE, TIER_ARTIFACT) else "normal")
        item = {
            "name": name,
            "label": meta.get("label") or name,
            "desc": meta.get("desc") or _short_tool_desc(raw_desc),
            "full_desc": str(raw_desc or "").strip() or meta.get("desc") or "",
            "group": grp,
            "tier": tier,
            "source": "宿主内置" if grp == "host" else _external_source_label(name, raw_source, declared_set),
            "icon": meta.get("icon") or ("search" if is_research_tool(name) else "plug"),
            "risk": risk,
            "default_enabled": name in default_host,
            "enabled": (name in eff_host) if (grp != "external" or external_enabled) else False,
            "raw_enabled": name in eff_host,
            "overridden": name in ov,
        }
        if grp == "host":
            host_items.append(item)
        else:
            ext_items.append(item)

    catalog.extend(host_items)
    catalog.extend(ext_items)
    return catalog


def tier_counts(allowed: Mapping[str, str] | None) -> dict[str, int]:
    """按档位计数（调试输出与页面都用它，别在别处再数一遍）。"""

    counts = {tier: 0 for tier in TIERS}
    for tier in (allowed or {}).values():
        if tier in counts:
            counts[tier] += 1
    return counts


def artifact_root(base: Any, task_id: Any) -> Path:
    """产物根目录：``<base>/artifacts/<task_id>``（``base`` 一般是插件 data 目录）。"""

    return Path(str(base)) / "artifacts" / _safe_segment(task_id)


def _safe_segment(value: Any) -> str:
    """目录名只留安全字符：字母数字、下划线、连字符、点（点不能开头）。"""

    text = str(value or "").strip()
    kept = [char for char in text if char.isalnum() or char in ("_", "-", ".")]
    safe = "".join(kept).strip(".")
    return safe[:64] or "unknown"


def safe_artifact_path(base: Any, task_id: Any, name: Any, *, task_dir: Path | None = None) -> Path | None:
    """她自己生成的产物**允许写到哪**：越界、绝对路径、空名一律 ``None``。

    规则（照媒体资产那套"路径必须落在根里"的纪律，**从严**）：
    - 只收**纯文件名**：带 ``/`` 或 ``\\`` 的一律拒绝（模型想写子目录就让它改名重试，
      不做"悄悄取最后一段"这种好事——那会让"我明明写到别处了"变成说不清）；
    - 含 ``..``、以点开头（隐藏文件）、空名的拒绝；
    - 允许中文与常见全角括号；其余字符滤掉；
    - 长度夹到 120（保留扩展名）；最终路径必须真的在 :func:`artifact_root` 里面。
    """

    raw = str(name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        return None
    leaf = raw
    if leaf in (".", "..") or leaf.startswith("."):
        return None
    cleaned = "".join(
        char for char in leaf if char.isalnum() or char in ("_", "-", ".", " ", "（", "）", "(", ")")
    ).strip()
    if not cleaned or cleaned.startswith("."):
        return None
    if len(cleaned) > 120:
        stem, _, suffix = cleaned.rpartition(".")
        cleaned = (stem[: max(1, 120 - len(suffix) - 1)] + "." + suffix) if suffix else cleaned[:120]
    root = task_dir if task_dir is not None else artifact_root(base, task_id)
    if task_dir is not None and cleaned != raw:
        return None  # 工作区成品必须留在模型报告的确切文件名下。
    target = root / cleaned
    if not within(root, target):
        return None
    return target


def within(root: Any, target: Any) -> bool:
    """``target`` 是否真的落在 ``root`` 里面（解析软链/相对段之后再比）。"""

    try:
        root_path = Path(root).resolve()
        target_path = Path(target).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    if target_path == root_path:
        return False
    return root_path in target_path.parents


def artifact_expiry(now: Any, keep_days: Any) -> float:
    """产物过期时间：``now + keep_days`` 天；天数<=0 表示不过期（回 0）。"""

    try:
        days = float(keep_days)
    except (TypeError, ValueError):
        days = 0.0
    if days <= 0:
        return 0.0
    try:
        stamp = float(now)
    except (TypeError, ValueError):
        stamp = 0.0
    return stamp + days * 86400.0
