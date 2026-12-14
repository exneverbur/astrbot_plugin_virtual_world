"""开箱即用的默认世界配置。

设计目标：零依赖、零配置、装上就跑，同时体现「她住在群里」的生活感。

关于动作的分工（v1.7 调整）：
- **互动类动作**（抱抱/亲亲/摸头/微笑/挥手/倒茶）一律用模板层级 + ``{bot}``/``{user}`` 占位符，
  零 token、文案稳定，并且都带数值联动（孤独下降、心潮上升——抱抱亲亲比挥手更能搅动心绪）；
- **体验类动作**（发呆/看书/做饭）时长交给大模型决定，效果按"每持续 1 分钟"累加，
  做完还能让大模型把经历讲成人话（``llm_followup``）；
- 默认不启用任何工具（``global_allowed_tools`` 为空、动作绑定的工具可能并不存在），
  因此没装搜索/天气工具时相关动作会被自动跳过，不会报错。
"""

from __future__ import annotations

import copy
from typing import Any

# 「明确叫醒她」的说法：命中这些词（且消息是 @ 她的）才打断睡眠，否则只回睡觉时的固定文案
DEFAULT_WAKE_WORDS = ("醒醒", "起床", "别睡", "醒来", "起来啦", "别睡了")

# 「等会儿再睡」的说法：命中这些词就给她一个延迟窗口（见 sleep.delay_minutes），
# 窗口里不再安排她回去睡、也不催她——说话算数，答应再待一会儿就真的再待一会儿。
DEFAULT_SLEEP_DELAY_WORDS = (
    "等会儿再睡",
    "等会再睡",
    "待会儿再睡",
    "再待会儿",
    "再待一会",
    "先别睡",
    "晚点睡",
    "再聊会",
    "再陪我一会",
)

# 图片转述模型的默认提示词（在「全局设置 → 图片转述」里可以改）。
# 除了画面本身，还要认出「这是不是表情包」——接梗图接错比接不上更尴尬。
# 「看图」提示词：只描述图片本身，**不写**与话题的关系——
# 这样结果与话题无关，可以按图片指纹缓存、跨话题复用。
# （2026-10-21 删掉了"再补一句与话题的关系"那一步：真机上一半以上是"看不出直接关系"，
# 却每批多一次纯文本调用；相关性交给主模型自己判断。）
DEFAULT_CAPTION_PROMPT = (
    "你是群聊图片转述器，只把图片转成一行中文，供没有多模态能力的主模型接话。"
    "只输出一行，不换行、不分点、不客套、不写「这张图片」、不编造看不到的内容。\n"
    "格式固定：画面描述｜类型｜文字\n"
    "画面描述：**只写你在图里真的看到的东西**（主体、动作、表情），40 字以内；"
    "看不出在做什么就写「看不出来」，不要根据别处的话题去猜画面。\n"
    "类型：表情包 / 梗图、截图、照片、其它。"
    "有卡通角色、玩梗、拼接、配字的图算**表情包 / 梗图**；"
    "只有聊天界面、网页、对话框排版那种才是「截图」；拿不准写「其它」。"
    "梗图写清能认出的梗和情绪；认不出写「疑似梗图，情绪X，具体梗不明」。\n"
    "文字：**只照抄图上看得见的字**（关键句优先；字多时给图上文字本身的主旨），60~80 字；"
    "看不清写「文字模糊/部分可辨」；没有文字写「无」。"
    "**别在「文字」里写画面描述、场景想象或你的推断**。"
    "文字里禁止出现「｜」和换行，用逗号或空格代替。\n"
    "不要写这张图和话题的关系——那部分由另一段提示词单独生成。"
)

# 天气归一化提示词：输入可能是天气工具返回的一段文字，也可能是天气图的转述结果。
DEFAULT_WEATHER_PROMPT = (
    "你是天气信息整理器。把给你的天气内容压成一行中文，供另一个模型直接引用。\n"
    "只输出一行，不要解释、不要客套、不要分点、不要换行。\n"
    "格式固定：城市｜温度｜天气｜湿度｜风力｜一句话预报\n"
    "温度写成「26℃」，天气写「多云转小雨」，湿度写「68%」，风力写「东南风3级」，"
    "预报一句话说清接下来是转晴还是转雨、要不要带伞。\n"
    "内容里没提到的字段留空，不要编；实在读不出天气就只输出「读不出天气」。"
)

# 合并转发摘要提示词：把一长串转发聊天记录（可能带图）压成一段摘要，
# 直接替换进她的聊天记录里——转发的原文往往是几十条消息，原样带进上下文会挤掉别的。
DEFAULT_FORWARD_PROMPT = (
    "你在读一段被转发的聊天记录（可能有多个人在说话，可能带图）。"
    "把它压成一段中文摘要，供另一个模型当聊天背景使用。\n"
    "只输出摘要本身：不要标题、不要分点、不要「这段记录」之类的开场、不要复述每一句。\n"
    "要写清：谁和谁在聊、事情是什么、结论或分歧在哪、有没有提到具体的时间 / 数字 / 约定；"
    "图里的内容（画面、图上的字）如果和话题有关就写进去，用「图1」指代。\n"
    "用一句话到几句话讲明白，不分段、不换行；读不出重点就直接说这段记录没什么实质内容。"
)

DEFAULT_AGENT_MAX_STEPS = 32
DEFAULT_AGENT_TASKS_PER_HOUR = 5
"""她一次任务最多**做成**多少步（一次工具调用算一步）。

为什么是 32 而不是 128（用户 2026-10-22 定）：真机上 ``world.json`` 里还留着最初
那版默认值 5，复杂点的活（先查再写、写完再装）走两步就到头，看起来像"工具调用次数
被限死了"；而一步一调模型，128 步的 token 成本又没人愿意买单。32 步够做完一件像样的
事，也就上下可预期。配置层照旧可改，迁移只认"等于旧默认 5"的那一份。

放在 ``defaults.py`` 里而不是 ``models.py``：``models`` 反过来 import ``defaults``
（提示词常量在那边），常量放这里才不会绕成循环。
"""

# {{{ 单一真源：这几段的默认值只认 core/models.py 里那个配置模型
#
# T1（用户 2026-10-24）踩到的坑：``world.json`` 的 ``storage`` 段只有 9 个键，
# 后加的 ``vacuum_enabled`` / ``vacuum_pages_per_run`` / ``notify_write_failure``
# 永远补不上去——因为 T1 回填只认 ``default_world()`` 里存在的键，而这几段以前是
# 手写死在下面那个静态 dict 里的。静态 dict 与模型默认值就是"两份真源"，新字段
# 只加在模型上时，盘上永远落后一版。
#
# 现在反过来：段名 → 模型类名，默认值由模型的默认实例派生（``_section_from_model``），
# 键集合 = 字段集合，所以模型里新加一个字段，下次启动 ``default_world()`` 就有它，
# T1 回填才会把它写进 ``world.json``。``DEFAULT_WORLD`` 里同名的手写段即使还在，
# 也**只作为档位/注释的历史参考，运行时一律被派生值覆盖**（以模型为准，含冲突项）。
_SECTION_MODELS: dict[str, str] = {
    "storage": "StorageConfig",
    "memory": "MemoryConfig",
    "temp_session": "TempSessionConfig",
    "meme_send_scale": "MemeSendScaleConfig",
    "meme_collect": "MemeCollectConfig",
    "agent": "AgentConfig",
    "history": "HistoryConfig",
    "events": "EventConfig",
    "knowledge": "KnowledgeConfig",
}
"""``default_world()`` 里由配置模型派生的段：段名 → ``core/models.py`` 的类名。"""


def _section_from_model(model_cls: type) -> dict[str, Any]:
    """按配置模型的**默认实例**生成一个默认段：键 = 字段名，值 = 默认值。

    只用 ``model_fields``（不用 ``model_dump``）是为了把「哪些键算这一段」焊死在
    字段表上；嵌套模型递归展开，列表里包着的模型也展开，返回值一律是 JSON 能写的
    纯数据（``world.json`` 直接落盘，不留 pydantic 对象）。
    """

    instance = model_cls()
    section: dict[str, Any] = {}
    for name in model_cls.model_fields:
        section[name] = _plain_default(getattr(instance, name))
    return section


def _plain_default(value: Any) -> Any:
    """把默认值转成纯数据：模型递归成 dict，列表 / 元组逐项转，其余深拷贝。"""

    if hasattr(type(value), "model_fields"):
        return _section_from_model(type(value))
    if isinstance(value, dict):
        return {key: _plain_default(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_default(item) for item in value]
    return copy.deepcopy(value)


def model_section_defaults() -> dict[str, Any]:
    """``_SECTION_MODELS`` 里那几段的默认值（每次现算，调用方随便改）。

    延迟 import：``core/models.py`` 反过来 import 本模块的提示词常量，模块级
    import 会绕成循环。
    """

    from . import models as config_models  # noqa: PLC0415

    sections: dict[str, Any] = {}
    for name, class_name in _SECTION_MODELS.items():
        model_cls = getattr(config_models, class_name, None)
        if model_cls is None:  # 模型改名 / 删了：这一段退回静态 dict，不炸启动
            continue
        sections[name] = _section_from_model(model_cls)
    return sections


# }}}


DEFAULT_WORLD: dict[str, Any] = {
    "world_id": "default",
    "name": "小世界",
    "bot_name": "",
    "schema_version": 1,
    # 她是谁：插件自己的人设。默认沿用 AstrBot 里那个会话选的人格（老行为不变），
    # 填上以后就固定用这一份、跟着预设走，不再随会话组/会话变动漂移。
    "persona": {
        "mode": "astrbot",
        "text": "",
    },
    "global_prompt": (
        "这是一个群聊虚拟世界。你有一个私有空间和自己的生活节奏。"
        "你的行为应该自然地反映你的位置和状态，但不要向用户解释地图、规则或系统。"
    ),
    "timezone": "Asia/Shanghai",
    "default_state": {
        "mood": "平静",
        "energy": 0.6,
        "loneliness": 0.5,
        "curiosity": 0.5,
        "affect": 0.3,
        "boredom": 0.3,
        "desire": 0.2,
    },
    "state_dynamics": {
        "energy_decay_per_min": 0.0015,
        "loneliness_growth_per_min": 0.0008,
        "curiosity_growth_per_min": 0.0010,
        "affect_decay_per_min": 0.02,
        "boredom_growth_per_min": 0.0012,
        "sleep_energy_recovery_per_min": 0.0020,
        "nap_energy_recovery_per_min": 0.0008,
        "sleep_curiosity_decay_per_min": 0.0012,
        "sleep_curiosity_floor": 0.30,
        "atmosphere_multiplier": 0.5,
        "mood_override_duration": 600,
        "daily_mood_enabled": True,
        "daily_mood_strength": 1.0,
        "desire_growth_per_min": 0.000231,
        "desire_soft_top": 0.85,
        "desire_sleep_fall_per_hour": 0.05,
        "desire_wake_keep": 0.7,
        "desire_relief": 0.08,
        "desire_relief_floor": 0.30,
        "desire_contact_warm": 0.005,
        "desire_relief_from_contact": True,
        "desire_relief_min_intimacy": 0.0,
        "desire_relief_hour_cap": 0.0,
        "desire_tease": 0.05,
        "desire_low_energy_factor": 0.6,
        "desire_low_valence_factor": 0.2,
        "desire_push_enabled": True,
        "desire_push_threshold": 0.75,
        "desire_push_daily_max": 3,
        "desire_push_min_interval_minutes": 40,
    },
    # 「说话频率与预算」不在这儿写死：它跟着 core/models.py 的 Limits 走——
    # 两处各存一份的结果是"新建默认预设"会把旧的保守值又装回来（真的发生过）。
    "engagement": {
        "unanswered_threshold": 3,
        "silence_window_minutes": 60,
        "cooldown_after_unanswered": 120,
        "halve_on_cooldown_end": True,
        "after_reply_cooldown_minutes": 10,
        "burst_window_seconds": 180,
        "burst_busy_messages": 12,
        "burst_quiet_messages": 1,
    },
    "nickname_sync": {
        "enabled": True,
        "template": "{base} | {status}",
        "max_length": 30,
        "cooldown_seconds": 60,
        "restore_on_idle": True,
        "restore_on_idle_delay": 30,
        # 文案现在写在动作和地点自己身上（动作 → 执行中名片文案、地点 → 在这里时名片文案）。
        # 这两张表留作老配置的兜底：新装用户是空的，老配置里的映射会在解析时搬到动作 / 地点上。
        "status_map": {},
        "node_status": {},
    },
    "memory_scope_mode": "group_persona",
    "memory_scope_fallback": True,
    "memory_scope_warn_on_switch": True,
    "memory_conflict_policy": "newest",
    "global_allowed_tools": [],
    "tool_filter_enabled": True,
    # 睡觉时怎么回应、怎么把她叫起来
    "sleep": {
        "reply_mode": "template",
        "reply_text": "zzz…（{bot}睡觉中，要叫她起来吗？）",
        "reply_cooldown_minutes": 5,
        "wake_words": list(DEFAULT_WAKE_WORDS),
        "wake_requires_mention": True,
        "clear_plan_on_wake": True,
        "applies_to_nap": True,
        "wake_grace_minutes": 12,
        # 「等会儿再睡」：说话算数的延迟窗口（分钟）。窗口里不排睡觉、也不催她
        "delay_minutes": 20,
        "delay_words": list(DEFAULT_SLEEP_DELAY_WORDS),
        "delay_requires_mention": True,
        # 困意（sleep_pressure）：不再"到点就困"，攒够了才真的撑不住
        "pressure_enabled": True,
        "pressure_threshold": 0.85,
        "pressure_gain_per_hour": 0.5,
        "pressure_fall_per_hour": 0.6,
        "pressure_sleep_fall_per_hour": 2.0,
        "pressure_delay_multiplier": 0.3,
        "pressure_chat_relief": 0.05,
        "pressure_touch_relief": 0.2,
        "block_plugins": True,
        "block_scope": "unmentioned",
        # 迷糊惊醒：没人明确叫她、但实在吵，她会半睡半醒回两句再接着睡
        "startled": {
            "enabled": True,
            "window_minutes": 5,
            "noise_threshold": 8,
            "noise_threshold_nap": 5,
            "named_threshold": 2,
            "skip_first_minutes": 30,
            "max_per_sleep": 1,
            "awake_minutes": 3,
            "energy_penalty": 0.05,
            "grumpy_minutes": 15,
            "grumpy_valence": -0.05,
            "grumpy_affect": 0.06,
        },
        # 起床气：睡整觉醒来的结算（睡饱 -> 清爽；没睡够 -> 有气）
        "quality": {
            "enabled": True,
            "full_minutes": 360,
            "grumpy_minutes": 30,
            "grumpy_valence": -0.12,
            "grumpy_affect": 0.10,
            "rested_valence": 0.08,
            "rested_affect": -0.05,
        },
    },
    # 群聊上下文：留档持久化，带进提示词的只是其中一小份
    # 同理：上下文的预算跟着 ContextConfig 走，不在这儿另存一份
    # 说话的节奏：分段之间的打字停顿，以及"话太密"的判定
    "reply_style": {
        "typing_delay_enabled": True,
        "typing_delay_per_char": 0.16,
        "typing_delay_max": 5.0,
        "dense_window_minutes": 10,
        "dense_max_lines": 4,
        "typo_enabled": True,
        "typo_base_probability": 0.03,
        "typo_high_arousal_probability": 0.08,
        "typo_min_message_length": 6,
        "typo_max_per_conversation": 1,
    },
    # 追问（用户 m27236 / m28281）：她说了句在等回话的话，等 3 分钟没人接就再问一句，
    # 最多一次（用户 2026-10-26：追问太啰嗦，别每句都追、也别几分钟就回来追）；
    # 要不要等由模型写在回话的 expects_reply 里，不靠字面判断。
    "follow_up": {
        "enabled": True,
        "wait_minutes": 3.0,
        "max_times": 1,
    },
    # 图片转述：交给多模态模型的那段提示词（留空则用内置默认）
    "vision": {
        "prompt": DEFAULT_CAPTION_PROMPT,
        # 看图（多模态、贵）只做一次并缓存
        # 同一张图只识别一次：表情包/梗图会反复出现，按图片指纹缓存、重启后仍在
        "cache_enabled": True,
        "cache_max": 500,
        "cache_days": 30,
    },
    # 媒体资产（阶段B）：图存一份在本地，按内容寻址复用（见 core/media_store.py）
    "media": {
        "enabled": True,
        "max_file_mb": 10.0,
        "max_total_mb": 512.0,
        "retention_days": 14.0,
        "keep_entries": 5000,
        "download_concurrency": 4,
        "fetch_timeout_seconds": 30.0,
        "max_per_round": 4,
    },
    # 联网搜索（用户 m10393）：从动作里搬到全局一份，动作本身藏起来由我们维护。
    # 这些值与 search_web 原来的默认行为一致，所以老存档升级后表现不变。
    "search": {
        "enabled": True,
        "tool_names": [],
        "reader_tool_names": [],
        "tool_mode": "sequence",
        "depth": "standard",
        "depth_max": "deep",
        "max_queries": 3,
        "max_reads": 2,
        "rounds": 1,
        "freshness_days": 365,
        "budget_seconds": 20.0,
        "topic": "",
        "query_template": "",
        "cite": True,
    },
    # 天气：全局共享一份，按需静默刷新，写进提示词也画在编辑器地图页顶部
    "weather": {
        "enabled": True,
        "city": "",
        # 每隔几小时静默查一次（她主动查过会顺延）
        "refresh_hours": 2,
        # 超过这么久就不再写进提示词（默认 1 天）
        "stale_hours": 24,
        # 结果先交给小模型压成「城市｜温度｜…」再存
        "normalize": True,
    },
    # 夜晚时段：睡觉动作只在夜里可选，夜里醒着也要付熬夜代价
    "night": {
        "start_hour": 23,
        "end_hour": 7,
        "sleep_only_at_night": True,
    },
    "content_safety": {
        "blocked_words": [],
        "message_blocklist": [],
        "session_blocklist": [],
    },
    # 用户画像 / 关系 / 好感度 / 回想回访（见 core/profile.py）
    "profile": {
        "enabled": True,
        "consolidate_enabled": True,
        "sleep_consolidate_minutes": 20,
        "sleep_consolidate_late_minutes": 300,
        "nap_consolidate": True,
        "affinity_initial": 0.0,
        "affinity_min": -100.0,
        "affinity_max": 100.0,
        # 好感的"日常"三条：混脸熟 / 每轮模型判断 / 慢慢回落（防着靠私聊刷满）
        "affinity_reply_max": 3.0,
        "affinity_daily_max": 10.0,
        "presence_affinity": 0.05,
        "presence_cooldown_minutes": 10,
        "presence_daily_max": 2.0,
        "dm_send_enabled": True,
        "dm_session_template": "",
        "dm_daily_max": 3,
        # 主动发言不落 WebUI 测试会话（线上那回 25/35 段进了 webchat 私聊）
        "allow_webchat_target": False,
        "affinity_decay_per_day": 0.2,
        "digest_chars": 60,
        "digest_limit": 5,
        "recall_daily_max": 5,
        "recall_per_user_daily_max": 2,
        "recall_topic_gap_days": 7,
        "miss_growth_per_min": 0.0012,
        "miss_cooldown_min_minutes": 15,
        "miss_cooldown_max_minutes": 60,
        "miss_loneliness_weight": 0.8,
        "miss_threshold": 0.6,
        "miss_limit": 3,
        # 软推：真想得不行了，就让她主动去找他一次（在哪说由她自己决定）
        "miss_push_enabled": True,
        "miss_push_threshold": 0.70,
        "miss_push_daily_max": 2,
        "call_name_blacklist": [],
        "bond_conflict_policy": "reject",
        "default_bond": "群友",
        "bond_chosen": True,
        # 关系类型 → 亲密度的下限 / 上限（都是 level 的下标）。
        # floor 是"关系本身带来的态度"：绑成男友之后，好感还没养起来也该能抱抱；
        # cap 是"上限"：普通关系聊再久也上不去，只有关系本身升级才会放宽。
        # 生效档位 = 好感给的档位，先被 floor 抬起、再被 cap 压下。
        "bonds": [
            {"name": "陌生人", "slot": "stranger", "floor": 2, "cap": 2,
             "aliases": ["不认识", "没见过"]},
            {"name": "群友", "slot": "acquaintance", "group": "close", "floor": 2, "cap": 3,
             "aliases": ["网友", "同群的"]},
            {"name": "朋友", "slot": "friend", "group": "close", "floor": 3, "cap": 4,
             "aliases": ["好朋友"]},
            {"name": "闺蜜", "slot": "bestie", "group": "close", "floor": 4, "cap": 5, "unique": True,
             "aliases": ["死党", "挚友"]},
            {"name": "主人", "slot": "guardian", "floor": 4, "cap": 5, "unique": True,
             "aliases": ["主人さま", "老板"]},
            {"name": "男友", "slot": "romance", "group": "close", "floor": 5, "cap": 6, "unique": True,
             "aliases": ["男朋友", "老公", "恋人", "未婚夫"]},
            {"name": "女友", "slot": "romance", "group": "close", "floor": 5, "cap": 6, "unique": True,
             "aliases": ["女朋友", "老婆", "未婚妻"]},
            {"name": "家人", "slot": "family", "floor": 4, "cap": 6,
             "aliases": ["哥哥", "姐姐", "弟弟", "妹妹"]},
            {"name": "讨厌的人", "slot": "rival", "floor": 0, "cap": 1, "negative": True,
             "aliases": ["烦人精", "讨厌鬼"]},
            {"name": "敌人", "slot": "enemy", "floor": 0, "cap": 0, "negative": True,
             "aliases": ["仇人"]},
        ],
        # 亲密度分级：每一级自己的称呼、允许 / 禁止的动作、主动频率，以及给模型的提示词文本。
        "levels": [
            {
                "name": "敌意",
                "min_affinity": -100.0,
                "max_affinity": -40.0,
                "address": "你",
                "deny": ["hug", "kiss", "pat", "selfie", "leg_photo", "pour_tea",
                         "listen", "cheer", "share"],
                "proactive_per_day": 0,
                "prompt": "你对他没什么好脸色：话短、带刺，不主动搭话，也不做任何亲昵动作。",
            },
            {
                "name": "冷淡",
                "min_affinity": -40.0,
                "max_affinity": -10.0,
                "address": "你",
                "deny": ["hug", "kiss", "pat", "selfie", "leg_photo", "pour_tea"],
                "proactive_per_day": 0,
                "prompt": "你对他淡淡的：客气但不热络，不主动找他，也不撒娇。",
            },
            {
                "name": "客气",
                "min_affinity": -10.0,
                "max_affinity": 10.0,
                "address": "你",
                "deny": ["hug", "kiss", "pat", "selfie", "leg_photo"],
                "proactive_per_day": 0,
                "prompt": "你们还不熟：礼貌、有分寸，不主动提私事，不撒娇，也不动手动脚。",
            },
            {
                "name": "熟人",
                "min_affinity": 10.0,
                "max_affinity": 30.0,
                "address": "你",
                "deny": ["hug", "kiss", "pat", "selfie", "leg_photo"],
                "proactive_per_day": 1,
                "prompt": "算是熟人了：可以闲聊、开玩笑，但别越界——不撒娇、不贴贴。",
            },
            {
                "name": "朋友",
                "min_affinity": 30.0,
                "max_affinity": 55.0,
                "address": "你",
                "deny": ["hug", "kiss", "leg_photo"],
                "proactive_per_day": 2,
                "prompt": "你们是朋友：说话随意、会互相吐槽、可以拍一下摸一下头，但到抱抱亲亲就过了。",
            },
            {
                "name": "亲近",
                "min_affinity": 55.0,
                "max_affinity": 80.0,
                "address": "",
                "deny": ["leg_photo"],
                "proactive_per_day": 3,
                "prompt": "你跟他很亲近：会撒娇、会抱抱、会分享日常自拍，夜里他找你也会回。",
            },
            {
                "name": "特别的人",
                "min_affinity": 80.0,
                "max_affinity": 100.0,
                "address": "",
                "deny": [],
                "proactive_per_day": 4,
                "prompt": "他是你最特别的人：亲昵动作都可以，会吃醋、会闹脾气、也会主动找他。",
            },
        ],
    },
    # 表达变奏（阶段 G）：只改说法，不动 mood / 好感 / 关系数值。
    # 默认开着、力度上限给到"大"——判定不过时她会自动退回直答，所以放开上限不是风险。
    "variation": {
        "enabled": True,
        "rate": 0.15,
        "min_gap_turns": 3,
        "magnitude": "strong",
    },
    # 话题层（T12 Step 3 / E2）：闲聊里她可以把话拐到自己身上——但必须给下文或明确放下。
    # 正经事/求助/急事/有失败动作的回合一律不拐；冷却与每日上限按人落 state。
    # 想整条关掉就把 enabled 写 false：提示词、解析、tick 钩子一起退回改动前。
    "topic_steer": {
        "enabled": True,
        "cooldown_turns": 5,
        "daily_cap": 2,
        "follow_ticks": 2,
        "drop_ticks": 3,
    },
    # 回复格式（用户 2026-10-26）：回话轮的 JSON 被新字段撑复杂了，性格被压平。
    # legacy=True（默认）＝提示词里只要求 request，其余五个新字段逐字不出现；
    # 写 false 就换回 2026-10-26 那版完整 schema。解析/落库/变奏一行都不受影响。
    "reply_schema": {
        "legacy": True,
    },
    # 接龙 / 复读快通道（v3.1.0）：识别文字/图片复读，带人设与状态给裁判模型判跟/打断/潜水。
    "echo_reply": {
        "enabled": True,
        "trigger_threshold": 3,
        "min_senders": 2,
        "window_seconds": 120.0,
        "image_echo_enabled": True,
        "image_echo_threshold": 3,
        "join_cooldown_seconds": 180.0,
        "max_consecutive_joins": 2,
        "break_cooldown_seconds": 300.0,
    },
    # 热/冷路径记账拆分（v3.1.0）：热路径保留 intent 与核心动作，事后记账异步走辅助模型。
    "cold_accounting": {
        "enabled": True,
        "mood_refine_enabled": True,
        "allow_shared_llm": False,
    },
    # 分层候选（阶段 D）：先硬过滤，再按目的分层展开，最后带 seed 加权抽样。
    # **默认关**（用户 m26298：退回旧的规则顺序——她只做插话/睡觉/查东西/发呆/出门这几件，
    # 不再从"当前地点所有启用动作"里随手抽，拍照、自己解决这类不会再冒出来）。
    # 想开就在「全局设置 → 说话与决策 → 分层候选」勾上。
    "action_selection": {
        "enabled": False,
        "top_k": 4,
        "near_radius": 2,
        "expand_limit": 3,
        # 同类冷却：刚指挥过外部插件（拍照/拍腿/自拍这类），30 分钟内不再抽指挥型动作。
        # 用户 m25880：一会儿拍腿、一会儿拍自己，连着三次；写 0 = 关掉。
        "command_quiet_minutes": 30,
    },
    # 无聊上网池（T20）：默认开着；池子成员由各动作自己的 ``idle_activity`` 声明。
    # 这一节要留在默认世界里，老 ``world.json`` 才能在加载时回填出
    # ``during_cooldown``——它是「冷却期也做独处活动」的回滚开关。
    "boredom_online": {
        "enabled": True,
        "during_cooldown": True,
        "min_boredom": 0.55,
        "min_gap_minutes": 20.0,
    },
    # 群友的回应（阶段 E3）：分类留痕、有界追问、真正改变做法才算数。
    # 收话短窗默认 120 秒：群里帮她出主意常常是连着几句，攒一小会儿一起听。
    "contributions": {
        "max_rounds": 3,
        "window_seconds": 120,
        "keep_rounds": 12,
    },
    # 睡眠整理（阶段F）：按登记序号做增量作业，一次作业一个事务。
    # 旧世界没这两节时按缺省补上（mode 默认就走新路径；legacy 是回退开关）。
    "consolidation": {
        "mode": "incremental_jobs",
        "window": 200,
        "jobs_per_sleep": 4,
        "max_attempts": 3,
        "keep_jobs": 40,
    },
    # 梦（阶段F4）：默认开着——梦只是低权重素材，不算事实、不做关系证据。
    "dream": {
        "enabled": True,
        "chance": 0.3,
        "keep": 30,
    },
    # 表情包系统（阶段 M1）：收藏、展示、可用状态与管理页。
    # 默认开着：默认值刻意保守——一轮最多自己发一张、一轮最多搜一次、
    # 预热总预算 500 毫秒。M1 只落字段与默认值，行为由 M2 接上。
    "meme": {
        "enabled": True,
        # 收图没有"看到就全收"这一档（用户 2026-10-29）：只有 meme_collect 的
        # 攒池 -> 拼图评审 -> 通过才收藏。
        "max_prompt_images": 10,
        "meme_image_max": 5,
        "prefetch_enabled": True,
        "retrieval_mode": "auto",
        "embedding_provider_id": "",
        "prefetch_candidate_count": 3,
        "search_candidate_count": 5,
        "max_candidate_images_per_prompt": 5,
        "max_candidate_preview_bytes": 1000000,
        "max_asset_bytes": 10000000,
        "exposure_keep_days": 30,
        "recent_context_messages": 6,
        "query_max_chars": 1200,
        "prefetch_total_budget_ms": 500,
        "max_search_rounds_per_reply": 1,
        "max_send_per_reply": 1,
        "send_meme_per_hour": 20,
        "max_send_per_day": 100,
        "repeat_cooldown": 0,
        "recent_use_window": 20,
        "max_asset_frames": 200,
        "storage_quota_bytes": 500000000,
    },
    # 攒一波"她看到过的图"再评审收进收藏（用户 2026-10-24）：每张图按概率入池，
    # 攒够 min_batch 张才拼 3×3 拼图、一次调用决定收哪些。开着也只在空闲 tick 里跑，
    # 不占回复延迟；关掉时连聊天里的 collect_meme 动作行一起消失。
    "meme_collect": {
        "enabled": True,
        "batch_probability": 0.35,
        "min_batch": 6,
        "max_batch": 18,
        "review_interval_hours": 12.0,
        "max_reviews_per_day": 3,
        "sheet_size": 9,
        "candidate_ttl_days": 7.0,
    },
    # 谈资（阶段 C）：经历做成可查看/可编辑的素材，并按"这个会话说没说过这一版"去重。
    # 默认开着——她经历过的事本来就该记得；要不要开口仍由她自己决定。
    "topics": {
        # settings_version = 2：多了 retrieval 段（老配置按 1 迁移，写回时带 2）。
        "settings_version": 2,
        "retrieval": {
            "candidate_limit": 12,
            "context_topic_limit": 2,
            "query_total_budget_seconds": 6.0,
            "request_timeout_seconds": 5.0,
            "index_request_timeout_seconds": 20.0,
            "index_batch_seconds": 30,
            "index_batch_size": 16,
            "prefetch_enabled": True,
            "prefetch_interval_seconds": 300.0,
            "prefetch_ttl_seconds": 900.0,
            "max_steps": 5,
        },
        "overrides": {name: {"mode": "auto"} for name in
                      ("recall_limit", "proactive_limit", "proactive_min_importance",
                       "share_purpose_weight", "experience_willingness", "expression_length")},
        "enabled": True,
        "claim_ttl_seconds": 120.0,
        "proactive_limit": 1,
        "recall_limit": 3,
        "proactive_min_importance": 0.5,
        # T8-2：一天最多主动外发几条谈资（0 = 不限）。问到才说的不算。
        "topic_daily_share_limit": 2,
    },
    # agent（自主能力）：以前这六个键在 AstrBot 的插件配置里（agent_*），现在跟着
    # 世界配置一起存、在编辑器里改。B3 落执行器时补上它**自己的**预算：这几项以前
    # 只有 topics.retrieval 一份，Agent 页显示的和执行器实际用的不是一回事
    # （接线后先读 agent 自己的、缺了再回退 retrieval）。默认值刻意保守。
    "agent": {
        "provider_id": "",
        "enabled": False,
        "history_lookup_enabled": False,
        "artifact_generation_enabled": False,
        "file_send_enabled": False,
        "code_execution_enabled": False,
        "research_enabled": True,
        # 插件工坊（用户 m31581）：写草稿与自装都默认关——"给她造新能力"这件事
        # 该由人先点头。开了写草稿只是往 plugin_data/drafts 里放文件，真装进宿主
        # 还要再开 plugin_forge_auto_install，或者由人在页面上按"装上"。
        "plugin_forge_risk_accepted": False,
        "plugin_forge_enabled": False,
        "plugin_forge_auto_install": False,
        # 主人裁决（用户 m31581）：非主人提的"麻烦事"先问主人一句。默认开，
        # 因为默认放行等于让群里任何人都能让她去装插件、改配置。
        "owner_approval_enabled": True,
        "owner_user_id": "",
        # A6：只读详情入口的独立开关（**平铺 bool**，不是带 enabled 的段——所以
        # 它不该、也没有进编辑器向导的「功能总开关」那张表）。默认关：关了与
        # "没有这个能力"完全一样。
        "inspect_capability_enabled": False,
        # 一次任务最多做成多少步（用户 2026-10-22：5 步太短、128 步太贵，取 32）。
        # 计数口径是"做成的步"，失败的步不占额度；上限之外另有一道尝试次数闸。
        "max_steps": DEFAULT_AGENT_MAX_STEPS,
        # 时间预算：「一次等她回话」的上限，不是「整件事多久」的上限。
        # 以前默认 6 秒 / 5 秒——一次带工具清单的规划请求刚发出去就被掐了，
        # 任务必然落「想下一步的时候超时」，看着像功能坏了，其实是预算不够。
        # 现在：单次请求 60 秒（够一次真模型回话 + 一次工具调用），整件事 10 分钟
        # （用户 m25774：180 秒还是太短，写一份东西、跑几步工具根本不够）。
        "query_total_seconds": 600.0,
        "request_timeout_seconds": 60.0,
        "tasks_per_hour": DEFAULT_AGENT_TASKS_PER_HOUR,
        "code_runs_per_task": 0,
        "artifact_max_bytes": 5000000,
        "artifact_keep_days": 7,
    },
    "zones": [
        {
            "id": "home",
            "is_home": True,
            "name": "家中",
            "note": "她自己的小窝，安静、私密、什么都有。",
            "icon": "home",
            "color": "#7FB2E5",
            "x": 80,
            "y": 80,
        },
        {
            "id": "street",
            "name": "商业街",
            "note": "人来人往、霓虹和招牌，什么都买得到，也最容易碰上新鲜事。",
            "icon": "shop",
            "color": "#E5A76B",
            "x": 320,
            "y": 80,
        },
        {
            "id": "school",
            "name": "学校",
            "note": "白天上课、放学就安静下来；图书馆、操场、天台都在里面。",
            "icon": "school",
            "color": "#6FBF8F",
            "x": 560,
            "y": 80,
        },
        {
            "id": "park",
            "name": "公园",
            "note": "树影、长椅、湖边长廊，走两步就能安静下来。",
            "icon": "tree",
            "color": "#7FC58F",
            "x": 320,
            "y": 280,
        },
        {
            "id": "seaside",
            "name": "海边",
            "note": "风大、浪声不停，去一趟要花点时间，但最让人放空。",
            "icon": "wave",
            "color": "#5FB3D4",
            "x": 560,
            "y": 280,
        },
    ],
    # 跨区门户：两端各写"某个区域里的哪个房间"，她在两个区域之间走动就靠这几条线
    "zone_edges": [
        {
            "id": "z_home_street",
            "from_zone": "home",
            "to_zone": "street",
            "from_node": "lobby",
            "to_node": "street_gate",
            "ticks": 3,
            "bidirectional": True,
        },
        {
            "id": "z_home_park",
            "from_zone": "home",
            "to_zone": "park",
            "from_node": "lobby",
            "to_node": "park_gate",
            "ticks": 4,
            "bidirectional": True,
        },
        {
            "id": "z_street_school",
            "from_zone": "street",
            "to_zone": "school",
            "from_node": "street_gate",
            "to_node": "school_gate",
            "ticks": 2,
            "bidirectional": True,
        },
        {
            "id": "z_street_park",
            "from_zone": "street",
            "to_zone": "park",
            "from_node": "street_gate",
            "to_node": "park_gate",
            "ticks": 3,
            "bidirectional": True,
        },
        {
            "id": "z_park_seaside",
            "from_zone": "park",
            "to_zone": "seaside",
            "from_node": "park_gate",
            "to_node": "boardwalk",
            "ticks": 3,
            "bidirectional": True,
        },
    ],
    "nodes": [
        {
            "id": "bedroom",
            "name": "卧室",
            "zone_id": "home",
            "x": 40,
            "y": 60,
            "icon": "bed",
            "color": "#8B7DD8",
            "prompt": "安静、私密、适合休息。在这里你更容易困倦，也更容易做梦。",
            "nickname_text": "在卧室",
            "atmosphere": {
                "calm": 0.9,
                "intimacy": 0.8,
                "visibility": 0.2,
                "liveliness": 0.1,
                "loneliness": 0.6,
                "curiosity": 0.2,
            },
            "preset_memories": [
                {
                    "content": "在这里做过一个很温柔的梦",
                    "scope": "persona",
                    "emotion": "温柔",
                    "weight": 0.6,
                }
            ],
        },
        {
            "id": "study",
            "name": "书房",
            "zone_id": "home",
            "x": 220,
            "y": 60,
            "icon": "book",
            "color": "#4C8BF5",
            "prompt": "堆着书和旧笔记，窗边有张旧书桌。安静，适合看书、想事情。",
            "nickname_text": "在书房",
            "atmosphere": {
                "calm": 0.7,
                "intimacy": 0.4,
                "visibility": 0.5,
                "liveliness": 0.3,
                "loneliness": 0.3,
                "curiosity": 0.8,
            },
            "preset_memories": [
                {
                    "content": "在这张桌子前查过很多奇怪的问题",
                    "scope": "node",
                    "emotion": "好奇",
                    "weight": 0.5,
                }
            ],
        },
        {
            "id": "window",
            "name": "窗边",
            "zone_id": "home",
            "x": 400,
            "y": 60,
            "icon": "window",
            "color": "#67C2A5",
            "prompt": "能看见外面天色和偶尔路过的云。发呆最合适的地方。",
            "nickname_text": "在窗边",
            "atmosphere": {
                "calm": 0.8,
                "intimacy": 0.6,
                "visibility": 0.6,
                "liveliness": 0.3,
                "loneliness": 0.6,
                "curiosity": 0.5,
            },
            "preset_memories": [],
        },
        {
            "id": "bar",
            "name": "吧台",
            "zone_id": "home",
            "x": 220,
            "y": 240,
            "icon": "cup",
            "color": "#E0A458",
            "prompt": "有水、杯子和一点零食。适合边喝东西边和人聊天。",
            "nickname_text": "在吧台",
            "atmosphere": {
                "calm": 0.5,
                "intimacy": 0.7,
                "visibility": 0.7,
                "liveliness": 0.7,
                "loneliness": 0.3,
                "curiosity": 0.4,
            },
            "preset_memories": [],
        },
        {
            "id": "kitchen",
            "name": "厨房",
            "zone_id": "home",
            "x": 400,
            "y": 240,
            "icon": "pot",
            "color": "#D9805F",
            "prompt": "有锅、有冰箱、有一排调料。做饭的时候你心情通常会变好，桌上很快就有热的东西。",
            "nickname_text": "在厨房",
            "atmosphere": {
                "calm": 0.4,
                "intimacy": 0.6,
                "visibility": 0.4,
                "liveliness": 0.6,
                "loneliness": 0.2,
                "curiosity": 0.5,
            },
            "preset_memories": [],
        },
        {
            "id": "lobby",
            "name": "客厅",
            "zone_id": "home",
            "x": 40,
            "y": 240,
            "icon": "sofa",
            "color": "#B0B7C3",
            "prompt": "沙发和电视都在这儿，谁来了都先坐这儿；连接所有房间的地方。",
            "nickname_text": "在客厅",
            "atmosphere": {
                "calm": 0.5,
                "intimacy": 0.6,
                "visibility": 0.9,
                "liveliness": 0.9,
                "loneliness": 0.3,
                "curiosity": 0.5,
            },
            "preset_memories": [],
        },
        {
            "id": "bathroom",
            "name": "浴室",
            "zone_id": "home",
            "x": 40,
            "y": 380,
            "icon": "bath",
            "color": "#7FA8D9",
            "prompt": "热水、雾气和一面镜子；关上门就是她自己的地方，适合把一天的疲惫泡掉。",
            "nickname_text": "在浴室",
            "atmosphere": {
                "calm": 0.7,
                "intimacy": 0.9,
                "visibility": 0.1,
                "liveliness": 0.2,
                "loneliness": 0.3,
                "curiosity": 0.3,
            },
            "preset_memories": [],
        },
        {
            "id": "street_gate",
            "name": "街口",
            "zone_id": "street",
            "x": 40,
            "y": 60,
            "icon": "road",
            "color": "#E5A76B",
            "prompt": "一出小区就是这儿：招牌、外卖车、来来往往的人，什么都看得见。",
            "nickname_text": "在街口",
            "atmosphere": {
                "calm": 0.3,
                "intimacy": 0.3,
                "visibility": 1.0,
                "liveliness": 0.9,
                "loneliness": 0.2,
                "curiosity": 0.6,
            },
            "preset_memories": [],
        },
        {
            "id": "mall",
            "name": "商场",
            "zone_id": "street",
            "x": 240,
            "y": 60,
            "icon": "shop",
            "color": "#D98CB3",
            "prompt": "一层化妆品、一层衣服，冷气很足；逛久了腿会酸，但总有新东西看。",
            "nickname_text": "在商场",
            "atmosphere": {
                "calm": 0.4,
                "intimacy": 0.3,
                "visibility": 0.9,
                "liveliness": 0.8,
                "loneliness": 0.2,
                "curiosity": 0.7,
            },
            "preset_memories": [],
        },
        {
            "id": "snacks",
            "name": "小吃街",
            "zone_id": "street",
            "x": 440,
            "y": 60,
            "icon": "bowl",
            "color": "#E08A5F",
            "prompt": "一排小摊挤在一起，油烟和香味混着往上飘，越晚越热闹。",
            "nickname_text": "在小吃街",
            "atmosphere": {
                "calm": 0.3,
                "intimacy": 0.4,
                "visibility": 0.9,
                "liveliness": 1.0,
                "loneliness": 0.1,
                "curiosity": 0.6,
            },
            "preset_memories": [],
        },
        {
            "id": "school_gate",
            "name": "校门口",
            "zone_id": "school",
            "x": 40,
            "y": 60,
            "icon": "gate",
            "color": "#6FBF8F",
            "prompt": "放学时间最吵，平时只剩保安、自行车和一排告示栏。",
            "nickname_text": "在校门口",
            "atmosphere": {
                "calm": 0.4,
                "intimacy": 0.3,
                "visibility": 0.9,
                "liveliness": 0.7,
                "loneliness": 0.2,
                "curiosity": 0.5,
            },
            "preset_memories": [],
        },
        {
            "id": "classroom",
            "name": "教室",
            "zone_id": "school",
            "x": 240,
            "y": 60,
            "icon": "desk",
            "color": "#74A9E0",
            "prompt": "黑板、粉笔灰、一排排课桌；上课时有人念书，没人的时候特别安静。",
            "nickname_text": "在教室",
            "atmosphere": {
                "calm": 0.6,
                "intimacy": 0.2,
                "visibility": 0.7,
                "liveliness": 0.5,
                "loneliness": 0.2,
                "curiosity": 0.8,
            },
            "preset_memories": [],
        },
        {
            "id": "library",
            "name": "图书馆",
            "zone_id": "school",
            "x": 440,
            "y": 60,
            "icon": "book",
            "color": "#5C9E7E",
            "prompt": "书架很高，只有翻书声和空调声；靠窗有几张长桌，坐一下午也没人赶。",
            "nickname_text": "在图书馆",
            "atmosphere": {
                "calm": 0.8,
                "intimacy": 0.2,
                "visibility": 0.5,
                "liveliness": 0.3,
                "loneliness": 0.3,
                "curiosity": 0.9,
            },
            "preset_memories": [],
        },
        {
            "id": "playground",
            "name": "操场",
            "zone_id": "school",
            "x": 240,
            "y": 240,
            "icon": "run",
            "color": "#8FBF5F",
            "prompt": "红色跑道围着一片草，白天有人打球跑步，晚上只剩路灯。",
            "nickname_text": "在操场",
            "atmosphere": {
                "calm": 0.3,
                "intimacy": 0.2,
                "visibility": 1.0,
                "liveliness": 0.9,
                "loneliness": 0.2,
                "curiosity": 0.5,
            },
            "preset_memories": [],
        },
        {
            "id": "rooftop",
            "name": "天台",
            "zone_id": "school",
            "x": 440,
            "y": 240,
            "icon": "roof",
            "color": "#9AA7B8",
            "prompt": "风比下面大得多，能看见整片楼顶和远处的云，适合一个人待着。",
            "nickname_text": "在天台",
            "atmosphere": {
                "calm": 0.7,
                "intimacy": 0.4,
                "visibility": 0.4,
                "liveliness": 0.2,
                "loneliness": 0.7,
                "curiosity": 0.5,
            },
            "preset_memories": [],
        },
        {
            "id": "park_gate",
            "name": "公园大门",
            "zone_id": "park",
            "x": 40,
            "y": 60,
            "icon": "tree",
            "color": "#7FC58F",
            "prompt": "两排行道树夹着一条石板路，进去就是另一套节奏。",
            "nickname_text": "在公园",
            "atmosphere": {
                "calm": 0.6,
                "intimacy": 0.3,
                "visibility": 0.8,
                "liveliness": 0.6,
                "loneliness": 0.3,
                "curiosity": 0.5,
            },
            "preset_memories": [],
        },
        {
            "id": "park_bench",
            "name": "长椅",
            "zone_id": "park",
            "x": 240,
            "y": 60,
            "icon": "bench",
            "color": "#A8C97F",
            "prompt": "树荫下的木长椅，常有人在这儿喂猫、下棋、看孩子跑来跑去。",
            "nickname_text": "在长椅",
            "atmosphere": {
                "calm": 0.8,
                "intimacy": 0.4,
                "visibility": 0.6,
                "liveliness": 0.4,
                "loneliness": 0.6,
                "curiosity": 0.4,
            },
            "preset_memories": [],
        },
        {
            "id": "park_lake",
            "name": "湖边",
            "zone_id": "park",
            "x": 440,
            "y": 60,
            "icon": "water",
            "color": "#6FBFD6",
            "prompt": "一圈木栈道绕着湖，水面总在轻轻晃，站久了会想很多事。",
            "nickname_text": "在湖边",
            "atmosphere": {
                "calm": 0.9,
                "intimacy": 0.5,
                "visibility": 0.5,
                "liveliness": 0.3,
                "loneliness": 0.6,
                "curiosity": 0.5,
            },
            "preset_memories": [],
        },
        {
            "id": "boardwalk",
            "name": "海滨步道",
            "zone_id": "seaside",
            "x": 40,
            "y": 60,
            "icon": "wave",
            "color": "#5FB3D4",
            "prompt": "木板路沿着一整条海岸线，栏杆上都是盐渍，风一直不停。",
            "nickname_text": "在海边",
            "atmosphere": {
                "calm": 0.7,
                "intimacy": 0.3,
                "visibility": 0.8,
                "liveliness": 0.5,
                "loneliness": 0.4,
                "curiosity": 0.6,
            },
            "preset_memories": [],
        },
        {
            "id": "beach",
            "name": "沙滩",
            "zone_id": "seaside",
            "x": 240,
            "y": 60,
            "icon": "sand",
            "color": "#E8C87A",
            "prompt": "细沙、一道道浪线、散落的贝壳；风一吹，头发全乱。",
            "nickname_text": "在沙滩",
            "atmosphere": {
                "calm": 0.8,
                "intimacy": 0.4,
                "visibility": 0.7,
                "liveliness": 0.6,
                "loneliness": 0.4,
                "curiosity": 0.7,
            },
            "preset_memories": [],
        },
        {
            "id": "rocks",
            "name": "礁石",
            "zone_id": "seaside",
            "x": 440,
            "y": 60,
            "icon": "rock",
            "color": "#8C9AA6",
            "prompt": "浪拍在石头上溅起白花，站久了鞋会湿，安静得只剩水声。",
            "nickname_text": "在礁石",
            "atmosphere": {
                "calm": 0.7,
                "intimacy": 0.5,
                "visibility": 0.4,
                "liveliness": 0.2,
                "loneliness": 0.7,
                "curiosity": 0.6,
            },
            "preset_memories": [],
        },
    ],
    "edges": [
        {"id": "e_bed_lobby", "from": "bedroom", "to": "lobby", "ticks": 1, "bidirectional": True},
        {"id": "e_study_lobby", "from": "study", "to": "lobby", "ticks": 1, "bidirectional": True},
        {"id": "e_bar_lobby", "from": "bar", "to": "lobby", "ticks": 1, "bidirectional": True},
        {"id": "e_window_study", "from": "window", "to": "study", "ticks": 1, "bidirectional": True},
        {"id": "e_bar_kitchen", "from": "bar", "to": "kitchen", "ticks": 1, "bidirectional": True},
        {"id": "e_bath_lobby", "from": "bathroom", "to": "lobby", "ticks": 1, "bidirectional": True},
        {"id": "e_gate_mall", "from": "street_gate", "to": "mall", "ticks": 2, "bidirectional": True},
        {"id": "e_gate_snacks", "from": "street_gate", "to": "snacks", "ticks": 2, "bidirectional": True},
        {"id": "e_mall_snacks", "from": "mall", "to": "snacks", "ticks": 3, "bidirectional": True},
        {"id": "e_school_gate_class", "from": "school_gate", "to": "classroom", "ticks": 1, "bidirectional": True},
        {"id": "e_class_library", "from": "classroom", "to": "library", "ticks": 2, "bidirectional": True},
        {"id": "e_class_playground", "from": "classroom", "to": "playground", "ticks": 2, "bidirectional": True},
        {"id": "e_playground_rooftop", "from": "playground", "to": "rooftop", "ticks": 2, "bidirectional": True},
        {"id": "e_park_gate_bench", "from": "park_gate", "to": "park_bench", "ticks": 2, "bidirectional": True},
        {"id": "e_park_gate_lake", "from": "park_gate", "to": "park_lake", "ticks": 3, "bidirectional": True},
        {"id": "e_bench_lake", "from": "park_bench", "to": "park_lake", "ticks": 1, "bidirectional": True},
        {"id": "e_boardwalk_beach", "from": "boardwalk", "to": "beach", "ticks": 1, "bidirectional": True},
        {"id": "e_beach_rocks", "from": "beach", "to": "rocks", "ticks": 2, "bidirectional": True},
    ],
    "actions": [
        # ---------------- 表达类 ----------------
        {
            "id": "say",
            "builtin": True,
            "name": "说话",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "group",
            "visible": True,
            "priority": 1,
            "on_complete": {"effects": {"affect": "+0.06", "boredom": "-0.03"}},
            "description": "把想说的话发到群里。",
        },
        {
            "id": "think",
            "builtin": True,
            "name": "想事情",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "none",
            "visible": False,
            "priority": 3,
            "description": "在心里想一件事，会变成这个地点的内心记忆。",
        },
        {
            "id": "share",
            "builtin": True,
            "name": "分享",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "group",
            "visible": True,
            "preconditions": {},
            "priority": 5,
            "on_complete": {"effects": {"affect": "+0.10", "loneliness": "-0.05"}},
            "description": "把刚刚的见闻分享到群里。受每小时分享次数限制。",
        },
        {
            "id": "poke",
            "builtin": True,
            "name": "戳一戳",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "visible": False,
            "preconditions": {},
            "priority": 4,
            "template": "（{bot}戳了戳{user}）",
            "desc_mode": "brief",
            "on_complete": {"effects": {"affect": "+0.06", "loneliness": "-0.04"}},
            "description": "戳一下某个群友（QQ 的「戳一戳」）。不用说话就能搭个话，适合提醒对方、或者不知道说什么的时候用。目标填对方的 id。",
        },
        {
            "id": "recall",
            "builtin": True,
            "name": "回想",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "none",
            "visible": False,
            "preconditions": {},
            "priority": 4,
            "on_complete": {"trigger": "none"},
            "description": (
                "主动回忆。想回忆某段经历、某个地点（或某个区域）发生过的事，"
                "或者无聊、孤单时想翻一翻美好的记忆，都可以用它。"
                "只填 intent 说清想回忆什么，例如「想想上次在厨房做饭的事」"
                "或「回忆一下公园里的事」；想指定地点就填 target_node。"
                "**回忆完不需要再写别的动作**：系统会去记忆里翻，"
                "翻完带着结果再问你一次，那时候你再说话。"
                "翻旧账时如果发现**关于某个人的信息或者你们的关系已经变了**"
                "（称呼、喜好、约定、亲疏），可以顺手用 remember 把它改掉。"
            ),
        },
        {
            "id": "remember",
            "builtin": True,
            "name": "记住",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "none",
            "visible": False,
            "preconditions": {},
            "priority": 4,
            "on_complete": {"trigger": "none"},
            "description": (
                "把**这一刻你判断值得记的事**当场写进通讯录（关于某个人的事实、"
                "你们的关系、你对他的好感变化）。只在他真的说清楚了、"
                "而且你能引用他的原话时才用；日常寒暄不要用。参数写在 params 里："
                '"user" 写他的 QQ 号，"text" 一句话说清是什么事，'
                '"evidence" 填**他的原话**（必填，没有原话就不写），'
                '"kind" 选 喜好/厌恶/习惯/基本信息/关系/约定/近况；'
                "改关系再给 \"bond\"（例如 朋友 / 闺蜜 / 主人 / 男友 / 讨厌的人），"
                "想调好感度再给 \"affinity_delta\"（-10~10 的一个数）。例如 "
                '{"type":"remember","params":{"user":"2692047521","text":"爱喝冰美式，不加糖",'
                '"evidence":"今天又灌了一杯冰美式","kind":"喜好"}}。'
                "**写完不用再说什么**：想顺口提一句就另外写一个 say。"
            ),
        },
        {
            # 用户 2026-10-26：「我 agent 功能都开着的，但她只要不调 agent 就查不到吧？
            # 能不能做成内置动作」——原来「翻聊天记录」只在 agent 档里注册
            # （core/agent_tools.py 的 vw_history_lookup），既要开「开启Agent功能」+
            # 「允许她查历史」，还得真去跑一个任务。做成内置动作之后她任何一轮都能
            # 自己翻一次；查库与成文与那条工具链共用 Engine._history_lookup_text，
            # 口径（必须有由头 / 窗口 ≤30 天 / 条数 ≤50 / 总字数 ≤2400）完全一样。
            #
            # 开关是 world.history.lookup_action_enabled：关掉时这个动作**不注册**
            # （提示词不列、解析白名单不收，见 Engine._hidden_actions），而不是注册后报错。
            "id": "lookup_history",
            "builtin": True,
            "name": "翻聊天记录",
            "category": "instant",
            # 引擎自己执行（长得像工具型，但一个 AstrBot 工具都不调）：工具清单留空，
            # _start_action 里它在 llm_level == "tool" 那一支之前就 return 了。
            "llm_level": "tool",
            "scope": "global",
            "target_type": "none",
            "duration": 0,
            "visible": True,
            "preconditions": {},
            "priority": 4,
            "on_complete": {"trigger": "none"},
            "params": {
                "keyword": {
                    "type": "string",
                    "required": False,
                    "description": "要找什么：人名、话题、某句话里的几个字都行（不给她就只能按时间范围翻）",
                },
                "days": {
                    "type": "number",
                    "required": False,
                    "description": "往回翻几天（不给按 world.history.default_days，最多 30 天）",
                },
                "limit": {
                    "type": "integer",
                    "required": False,
                    "description": "最多几条（不给按 20，最多 world.history.max_rows，硬上限 50）",
                },
            },
            "description": (
                "翻**这个会话自己的**聊天记录（只读，不会改任何东西）。"
                "对方说「之前说过 / 上次 / 那天 / 你忘了」而你不确定的时候用它："
                "给个关键词（params.keyword），或者给个时间范围（params.days）。"
                "翻到的原文片段会拿回来给你，你再按自己的话说，别整段照念；"
                "翻不到就照实说没翻到，别编。"
                "**没有由头的「把聊天记录都给我看看」会被拒**——那就问他按什么找。"
            ),
        },
        {
            "id": "schedule_list",
            "builtin": True,
            "name": "查看日程",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "none",
            "visible": False,
            "preconditions": {},
            "priority": 4,
            "on_complete": {"trigger": "none"},
            "description": (
                "看看自己每天安排好要做的事。不用填 intent；"
                "看完系统会带着日程表再问你一次，你那时候再说话。"
            ),
        },
        {
            "id": "schedule_add",
            "builtin": True,
            "name": "添加日程",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "none",
            "visible": False,
            "preconditions": {},
            "priority": 4,
            "on_complete": {"trigger": "none"},
            "description": (
                "给自己加一条日程（到了点自动做某串动作）。"
                "把打算写成一句自然语言填进 intent，例如「每天早上七点去书房查新闻」；"
                "**只是提醒**（到点说一句话）时，再给两个参数："
                'params.at 写什么时候（「10 分钟后」「21:30」「晚上八点」都行），'
                "params.say 写到时候要说的话（1~2 句），例如 "
                '{"type":"schedule_add","intent":"十分钟后提醒主人喝水",'
                '"params":{"at":"10 分钟后","say":["该喝水啦 笨蛋"]}}；'
                "只做一次的事要说清哪天哪一刻、以及为什么要做，"
                "例如「明天下午三点去收衣服，因为主人说下午可能下雨」。"
                "**加完不用再写别的动作**：系统会替你把时间、星期和动作链填好，再带着结果问你一次。"
            ),
        },
        {
            "id": "schedule_remove",
            "builtin": True,
            "name": "删除日程",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "none",
            "visible": False,
            "preconditions": {},
            "priority": 4,
            "on_complete": {"trigger": "none"},
            "description": (
                "删掉自己之前加的一条日程。在 intent 里说清是哪条（时间或名字）即可，"
                "例如「把七点查新闻那条删了」。**注意**：用户自己配的日程她删不掉，只能删自己加的。"
            ),
        },
        {
            "id": "sing",
            "name": "哼歌",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "group",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.08", "boredom": "-0.05"}},
            "description": "随口哼两句，心情会好一点。",
        },
        # ---------------- 互动类（模板 + 数值联动） ----------------
        {
            "id": "hug",
            "name": "抱抱",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}抱了你一下）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 5,
            "on_complete": {"effects": {"loneliness": "-0.15", "affect": "+0.28"}},
            "description": "抱一下某个人，会让你们都放松一点。",
        },
        {
            "id": "kiss",
            "name": "亲亲",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}在你脸上轻轻亲了一下）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 5,
            "on_complete": {"effects": {"loneliness": "-0.20", "affect": "+0.35"}},
            "description": "亲一下某个人。只在关系亲近的时候用。",
        },
        {
            "id": "pat",
            "name": "摸摸头",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}摸了摸{user}的头）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"loneliness": "-0.10", "affect": "+0.16"}},
            "description": "摸摸对方的头，适合安慰人的时候用。",
        },
        {
            "id": "smile",
            "name": "笑",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}对着你笑了笑）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.06"}},
            "description": "对某个人笑一下。",
        },
        {
            "id": "wave",
            "name": "挥手",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}朝你挥了挥手）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.06"}},
            "description": "对某个人挥手打招呼，适合刚进门或要离开的时候。",
        },
        {
            "id": "pour_tea",
            "name": "倒茶提醒喝水",
            "category": "instant",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["bar", "kitchen", "lobby"],
            "target_type": "user",
            "template": "（{bot}给你倒了杯茶，顺嘴提醒你去喝口水）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.10", "loneliness": "-0.05"}},
            "description": "给某个人倒杯茶，顺便提醒他喝口水（他容易忘）。在吧台、厨房或客厅可用。",
        },
        {
            "id": "listen",
            "name": "听你说",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "user",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"loneliness": "-0.08", "affect": "+0.12"}},
            "description": "认真听某个人说话，并回应一句。",
        },
        {
            "id": "cheer",
            "name": "打气",
            "category": "instant",
            "llm_level": "single",
            "scope": "global",
            "target_type": "user",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.10"}},
            "description": "给某个人加油打气，说一句鼓励的话。",
        },
        # ---- 互动动作（按亲密度铺开：够不着的人由她自己克制，见分级说明） ----
        # 「看一眼名字就知道干嘛」的动作用 desc_mode=brief，不往提示词里塞说明
        {
            "id": "nod",
            "name": "点头",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "none",
            "template": "（{bot}点了点头）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.06"}},
            "description": "点头表示认同。",
        },
        {
            "id": "shake_head",
            "name": "摇头",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "none",
            "template": "（{bot}摇了摇头）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.04"}},
            "description": "摇头表示不同意、或者拿对方没办法。",
        },
        {
            "id": "clap",
            "name": "鼓掌",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "none",
            "template": "（{bot}鼓了鼓掌，给你捧个场）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.10"}},
            "description": "给对方捧个场。",
        },
        {
            "id": "head_tilt",
            "name": "歪头",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "none",
            "template": "（{bot}歪着头看你）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.06"}},
            "description": "歪头看着对方，表示没听懂或在打量。",
        },
        {
            "id": "blink",
            "name": "眨眼",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}朝{user}眨了眨眼）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.08"}},
            "description": "朝对方眨眨眼，俏皮一下。",
        },
        {
            "id": "high_five",
            "name": "击掌",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}和{user}碰了下拳头）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.14", "loneliness": "-0.05"}},
            "description": "和对方击掌，庆祝或者打个招呼。",
        },
        {
            "id": "pat_shoulder",
            "name": "拍肩",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}拍了拍{user}的肩）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.10", "loneliness": "-0.06"}},
            "description": "拍拍对方的肩膀，安慰或者鼓劲。",
        },
        {
            "id": "hand_tissue",
            "name": "递纸巾",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}递了张纸巾给{user}）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.08", "loneliness": "-0.08"}},
            "description": "对方难受时递张纸巾。",
        },
        {
            "id": "give_snack",
            "name": "分你一半",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}把吃的分了一半给{user}）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.12", "loneliness": "-0.06"}},
            "description": "把手里的零食分给对方一半。",
        },
        # ---- 朋友档：打闹（都是玩闹口吻，不带伤害） ----
        {
            "id": "ruffle_hair",
            "name": "揉乱头发",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}把{user}的头发揉乱了）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.18", "loneliness": "-0.10"}},
            "description": "把对方的头发揉乱，闹一下。",
        },
        {
            "id": "tug_sleeve",
            "name": "扯衣角",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}揪了揪{user}的衣角）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.14", "loneliness": "-0.08"}},
            "description": "揪对方的衣角，想让他看过来。",
        },
        {
            "id": "bump_shoulder",
            "name": "撞肩膀",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}用肩膀撞了{user}一下）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.16", "loneliness": "-0.06"}},
            "description": "用肩膀撞对方一下，闹着玩。",
        },
        {
            "id": "pinch_nose",
            "name": "捏鼻子",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}捏了下{user}的鼻子）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.16", "loneliness": "-0.06"}},
            "description": "捏一下对方的鼻子，损他一下。",
        },
        {
            "id": "cold_hands",
            "name": "冰手偷袭",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}冰凉的手塞进{user}的脖子里）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.20", "loneliness": "-0.08"}},
            "description": "把冰凉的手塞进对方脖子上偷袭。",
        },
        {
            "id": "bite_shoulder",
            "name": "咬肩膀",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}啊呜一口咬在{user}肩膀上，没使劲）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.20", "loneliness": "-0.10"}},
            "description": "轻轻咬对方肩膀一口，闹脾气或者撒气。",
        },
        {
            "id": "bite_wrist",
            "name": "咬手腕",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}抓住{user}的手腕轻轻咬了一口）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.22", "loneliness": "-0.10"}},
            "description": "抓住对方的手腕轻咬一口，带点小威胁的撒娇。",
        },
        # ---- 亲近档：亲昵 ----
        {
            "id": "hold_hands",
            "name": "牵手",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}牵住了{user}的手）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 5,
            "on_complete": {"effects": {"affect": "+0.24", "loneliness": "-0.16"}},
            "description": "牵对方的手。",
        },
        {
            "id": "lean_on",
            "name": "靠肩膀",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}靠在{user}肩上）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 5,
            "on_complete": {"effects": {"affect": "+0.24", "loneliness": "-0.20"}},
            "description": "靠在对方肩膀上。",
        },
        {
            "id": "nuzzle",
            "name": "蹭蹭",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}凑过去蹭了蹭{user}）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 5,
            "on_complete": {"effects": {"affect": "+0.26", "loneliness": "-0.18"}},
            "description": "凑过去蹭对方，撒娇。",
        },
        {
            "id": "pinch_cheek",
            "name": "捏脸",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}捏了捏{user}的脸）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.22", "loneliness": "-0.12"}},
            "description": "捏对方的脸。",
        },
        {
            "id": "close_eyes",
            "name": "闭上眼",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}闭上眼，凑近了些）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.28", "loneliness": "-0.18"}},
            "description": "闭上眼睛凑近对方，等一个亲亲。",
        },
        {
            "id": "kiss_forehead",
            "name": "亲额头",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}在{user}额头上轻轻亲了一下）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 5,
            "on_complete": {"effects": {"affect": "+0.28", "loneliness": "-0.24"}},
            "description": "亲一下对方的额头。",
        },
        {
            "id": "wipe_tears",
            "name": "擦眼泪",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}替{user}擦了擦眼角）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.18", "loneliness": "-0.20"}},
            "description": "对方难过时替他擦眼泪。",
        },
        {
            "id": "massage",
            "name": "揉肩",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}替{user}揉了揉肩）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.16", "loneliness": "-0.16"}},
            "description": "替对方揉揉肩，让他放松一点。",
        },
        {
            "id": "drape_coat",
            "name": "披外套",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}把外套披在{user}身上）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.18", "loneliness": "-0.18"}},
            "description": "把自己的外套披在对方身上。",
        },
        # ---- 特别的人档：最亲密（依然不越界） ----
        {
            "id": "interlock",
            "name": "十指相扣",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}和{user}十指扣在一起）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 5,
            "on_complete": {"effects": {"affect": "+0.30", "loneliness": "-0.26"}},
            "description": "和对方十指相扣。",
        },
        {
            "id": "nestle",
            "name": "钻怀里",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}钻进{user}怀里埋着不动）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 5,
            "on_complete": {"effects": {"affect": "+0.30", "loneliness": "-0.28"}},
            "description": "钻进对方怀里赖着。",
        },
        {
            "id": "feed_bite",
            "name": "投喂",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}把吃的递到{user}嘴边）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.26", "loneliness": "-0.18"}},
            "description": "把吃的递到对方嘴边喂他。",
        },
        {
            "id": "kiss_lips",
            "name": "接吻",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}凑过去吻了{user}）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 5,
            "on_complete": {"effects": {"affect": "+0.34", "loneliness": "-0.30"}},
            "description": "和对方接吻，只对最特别的人用。",
        },
        {
            "id": "whisper_ear",
            "name": "耳边说",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "user",
            "template": "（{bot}凑到{user}耳边说了句什么）",
            "desc_mode": "brief",
            "visible": True,
            "priority": 4,
            "on_complete": {"effects": {"affect": "+0.24", "loneliness": "-0.14"}},
            "description": "凑到对方耳边说悄悄话，说完再正常说一句。",
        },
        {
            "id": "stretch",
            "name": "伸懒腰",
            "category": "instant",
            "llm_level": "template",
            "scope": "global",
            "target_type": "none",
            "template": "（{bot}伸了个懒腰）",
            "visible": True,
            "priority": 3,
            "on_complete": {"effects": {"energy": "+0.02"}},
            "description": "伸个懒腰，动作会发到群里。",
        },
        # ---------------- 生活类（时长交给大模型 + 按分钟结算） ----------------
        {
            "id": "walk_to",
            "nickname_text": "移动中",
            "builtin": True,
            "name": "移动",
            "category": "continuous",
            "llm_level": "template",
            "scope": "global",
            "target_type": "none",
            "duration": 0,
            "interruptible": True,
            "visible": False,
            "priority": 2,
            "during": {"state": "walking"},
            "description": "走到另一个地点或某个人身边。耗时由地图上的连线决定。",
        },
        {
            "id": "sleep",
            "nickname_text": "睡觉中",
            "builtin": True,
            "name": "睡觉",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["bedroom"],
            "target_type": "none",
            "duration": 28800,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "sleeping"},
            "on_complete": {
                "trigger": "none",
                "effects": {"energy": "=0.95", "mood": "mood:清爽"},
            },
            "visible": False,
            "priority": 8,
            "description": (
                "睡一整晚恢复精力（约 8 小时，夜里或凌晨、困得撑不住时用），需要先回到卧室。"
                "白天只是犯困就小睡一会儿，别在白天睡整觉。"
            ),
        },
        {
            "id": "nap",
            "nickname_text": "小睡中",
            "name": "小睡",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["bedroom", "lobby"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 600,
            "duration_max": 3600,
            "interruptible": True,
            "during": {"state": "napping"},
            "on_complete": {
                "trigger": "none",
                "effects_per_minute": {"energy": "+0.0015"},
            },
            "visible": False,
            "priority": 6,
            "description": (
                "白天犯困时打个盹（10 分钟到 1 小时，睡多久由你自己决定），缓过来接着过；"
                "睡得越久精力恢复越多。"
            ),
        },
        {
            # ---------------- 内置生图动作（默认停用） ----------------
            # 它们都靠"别的插件提供的指令"出图，所以默认不启用：
            # 没装对应插件时启用只会让她白说一句。
            "id": "selfie",
            "nickname_text": "",
            "builtin": True,
            "name": "自拍",
            "category": "continuous",
            "llm_level": "command",
            "scope": "global",
            "allowed_nodes": [],
            "target_type": "none",
            "duration": 60,
            "duration_mode": "fixed",
            "duration_min": 60,
            "duration_max": 60,
            "interruptible": True,
            "preconditions": {},
            "params": {},
            "during": {"state": ""},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": (
                    "照片已经发出去了：用一句自然的话带一下（可以说画面里的自己在做什么、"
                    "或者此刻的心情），别描述构图、别念参数、别写「这是一张照片」。"
                ),
                "effects": {"affect": "+0.10"},
            },
            "template": "",
            "nickname_text": "",
            "tool_name": "",
            "tool_names": [],
            "tool_fallbacks": [],
            "tool_mode": "sequence",
            "tool_flow": "simple",
            "reader_tool_names": [],
            "search_depth": "standard",
            "search_max_queries": 3,
            "search_max_reads": 3,
            "search_rounds": 2,
            "search_topic": "",
            "search_query_template": "",
            "search_cite": False,
            "trigger_command": "自拍",
            "quota": {"day": 5},
            "trigger_hint": (
                "按「主体（你，和谁同框）+ 动作 + 服装 + 场景 + 镜头构图 + 光线 + 风格」"
                "写成一整行；"
                "例：/自拍 我在书房对着镜头比耶半身构图暖色台灯光穿米白针织衫日系胶片感；"
                "例：/自拍 刚下班在玄关弯腰换鞋侧身低角度暖黄壁灯写实生活照；"
                "例：/自拍 窝在沙发上靠着你看电影近景柔光穿灰色卫衣随手拍。"
            ),
            "group": "",
            "event_usable": "deny",
            "visible": False,
            "priority": 5,
            "enabled": False,
            "description": (
                "拍一张自己的照片发出来。意图里必须把画面写全：人物（只有你，还是和别人同框）、"
                "表情、动作、服装、场景、镜头构图（全身 / 半身 / 特写、机位角度）、光线、画面风格；"
                "**不能只写一句带过**——参数就是给画师的画面说明，缺的那几项按她此刻的状态补。"
                "出图需要时间：聊天里先说一句自己的话带过（比如「等我摆好姿势，马上给你看」），"
                "别念参数、别报镜头；图到了再补一句感受。"
            ),
        },
        {
            "id": "take_photo",
            "builtin": True,
            "name": "拍照",
            "category": "continuous",
            "llm_level": "command",
            "scope": "global",
            "allowed_nodes": [],
            "target_type": "none",
            "duration": 60,
            "duration_mode": "fixed",
            "duration_min": 60,
            "duration_max": 60,
            "interruptible": True,
            "preconditions": {},
            "params": {},
            "during": {"state": ""},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": (
                    "把刚拍到的用一句自然的话说给对方听（拍到了什么、当时什么样），"
                    "别描述构图、别念参数。"
                ),
                "effects": {"affect": "+0.05"},
            },
            "template": "",
            "nickname_text": "",
            "tool_name": "",
            "tool_names": [],
            "tool_fallbacks": [],
            "tool_mode": "sequence",
            "tool_flow": "simple",
            "reader_tool_names": [],
            "search_depth": "standard",
            "search_max_queries": 3,
            "search_max_reads": 3,
            "search_rounds": 2,
            "search_topic": "",
            "search_query_template": "",
            "search_cite": False,
            "trigger_command": "看看你",
            "quota": {"day": 5},
            "trigger_hint": (
                "按「拍什么 + 它在哪 + 镜头 + 光线 + 风格」写成一整行；"
                "你自己入镜时再补上「你在做什么、穿什么」。"
                "例：/看看你 窗台上那盆薄荷俯拍叶子上有水珠暖光日系胶片；"
                "例：/看看你 我和湖边的夕阳合影全身逆光剪影黄昏暖橘。"
            ),
            "group": "",
            "event_usable": "deny",
            "visible": False,
            "priority": 5,
            "enabled": False,
            "description": (
                "拍一张照片发出来：可以只拍眼前的东西，也可以把自己和它拍在一起。"
                "意图里要写全画面——拍的是什么、它在哪儿、镜头怎么取、光线和风格；"
                "自己入镜时还要写上在做什么、穿什么。**不能只写一句带过**。"
                "出图要等一会儿：聊天里先说自己正在拍（「等我找好角度」这类），别念参数。"
            ),
        },
        {
            "id": "leg_photo",
            "builtin": True,
            "name": "拍腿的照片",
            "category": "continuous",
            "llm_level": "command",
            "scope": "global",
            "allowed_nodes": [],
            "target_type": "user",
            "duration": 60,
            "duration_mode": "fixed",
            "duration_min": 60,
            "duration_max": 60,
            "interruptible": True,
            "preconditions": {},
            "params": {},
            "during": {"state": ""},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": (
                    "照片已经发出去了，用一句自然的话带过（可以说摆姿势时的感觉），"
                    "别描述构图、别念参数。"
                ),
                "effects": {"affect": "+0.30"},
            },
            "template": "",
            "nickname_text": "",
            "tool_name": "",
            "tool_names": [],
            "tool_fallbacks": [],
            "tool_mode": "sequence",
            "tool_flow": "simple",
            "reader_tool_names": [],
            "search_depth": "standard",
            "search_max_queries": 3,
            "search_max_reads": 3,
            "search_rounds": 2,
            "search_topic": "",
            "search_query_template": "",
            "search_cite": False,
            "trigger_command": "看看腿",
            "quota": {"day": 5},
            "trigger_hint": (
                "按「姿态 + 穿着 + 场景 + 镜头 + 光线 + 风格」写成一整行。"
                "例：/看看腿 侧身坐在床沿双腿交叠穿浅灰棉袜暖色落地灯半身近景。"
            ),
            "group": "",
            "event_usable": "deny",
            "visible": False,
            "priority": 5,
            "enabled": False,
            "description": (
                "拍一张腿部的照片发给对方（只对亲近的人用）。参数同样要写全："
                "姿态、穿的是什么（裙摆 / 袜子 / 鞋）、在哪儿、镜头怎么取、光线与风格。"
                "出图需要时间：聊天里先说一句自己的话带过（比如摆姿势），别念参数。"
            ),
        },
        {
            "id": "change_clothes",
            "builtin": True,
            "name": "换一套衣服",
            "category": "continuous",
            "llm_level": "command",
            "scope": "global",
            "allowed_nodes": [],
            "target_type": "none",
            "duration": 60,
            "duration_mode": "fixed",
            "duration_min": 60,
            "duration_max": 60,
            "interruptible": True,
            "preconditions": {},
            "params": {},
            "during": {"state": ""},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "提一下你今天换的穿搭和此刻的心情，语气自然，像在分享。",
                "effects": {"affect": "+0.05"},
            },
            "template": "",
            "nickname_text": "",
            "tool_name": "",
            "tool_names": [],
            "tool_fallbacks": [],
            "tool_mode": "sequence",
            "tool_flow": "simple",
            "reader_tool_names": [],
            "search_depth": "standard",
            "search_max_queries": 3,
            "search_max_reads": 3,
            "search_rounds": 2,
            "search_topic": "",
            "search_query_template": "",
            "search_cite": False,
            "trigger_command": "形象刷新",
            "quota": {"day": 5},
            "trigger_hint": (
                "把新的一套写成一整行：「风格 + 上装 + 下装 + 鞋 / 配饰 + 发型」。"
                "例：/形象刷新 米白针织开衫配深色直筒牛仔裤白色帆布鞋头发扎低马尾居家休闲；"
                "例：/形象刷新 黑色衬衫裙系细腰带黑色短靴头发散着冷色调。"
            ),
            "group": "",
            "event_usable": "deny",
            "visible": False,
            "priority": 5,
            "enabled": False,
            "description": (
                "换一套今天的穿搭（会影响之后拍照时的形象）。意图里要写清新的一套："
                "风格走向、上装、下装、鞋与配饰、发型；不能只写一个词或者「换个衣服」。"
                "刷新完之后在聊天里自然提一句今天穿成什么样（别念参数）。"
            ),
        },
        {
            "id": "make_video",
            "builtin": True,
            "name": "录视频",
            "category": "continuous",
            "llm_level": "command",
            "scope": "global",
            "allowed_nodes": [],
            "target_type": "none",
            "duration": 60,
            "duration_mode": "fixed",
            "duration_min": 60,
            "duration_max": 60,
            "interruptible": True,
            "preconditions": {},
            "params": {},
            "during": {"state": ""},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "你刚发了一段视频，用一句自然的话带过（别描述分镜、别念参数）。",
                "effects": {"affect": "+0.10"},
            },
            "template": "",
            "nickname_text": "",
            "tool_name": "",
            "tool_names": [],
            "tool_fallbacks": [],
            "tool_mode": "sequence",
            "tool_flow": "simple",
            "reader_tool_names": [],
            "search_depth": "standard",
            "search_max_queries": 3,
            "search_max_reads": 3,
            "search_rounds": 2,
            "search_topic": "",
            "search_query_template": "",
            "search_cite": False,
            "trigger_command": "",
            "trigger_hint": (
                "按「镜头拍什么 + 你在做什么动作 + 穿着 + 环境 + 镜头运动与景别 + 光线 + 氛围」"
                "写成一整行；"
                "例：/录像 夜里在天台穿白色 oversize 卫衣风吹着头发镜头从背后慢慢推近冷蓝月光。"
            ),
            "quota": {"day": 2},
            "group": "",
            "event_usable": "deny",
            "visible": False,
            "priority": 5,
            "enabled": False,
            "description": (
                "录一段视频发出来。意图里要写清**场景、动作、服饰、镜头（景别与运动）与氛围**"
                "（例如「夜里在天台，穿白色oversize卫衣，风吹着头发，镜头从背后慢慢推近」）；"
                "越具体越好。生成需要时间：聊天里先说一句自己的话带过，别念分镜和参数。"
            ),
        },
        {
            "id": "stare",
            "builtin": True,
            "nickname_text": "发呆中",
            "name": "发呆",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["window", "rooftop", "park_bench", "park_lake", "beach", "rocks"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 300,
            "duration_max": 1800,
            "interruptible": True,
            "during": {"state": "staring"},
            "on_complete": {
                "trigger": "none",
                "effects_per_minute": {"loneliness": "+0.0015", "boredom": "-0.002"},
            },
            "visible": False,
            "priority": 4,
            "description": "找个舒服的地方，看看远处，让思绪慢下来。可以什么也不想，想起某个人，或在有心情时回味最近的一件事。想停就停，不必想出答案。",
        },
        {
            "id": "read",
            "nickname_text": "看书",
            "name": "看书",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["study", "library"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 600,
            "duration_max": 3600,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "reading"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": (
                    "说你刚在读什么、读到哪、有什么感想——**书名或题材、里面的内容要讲出来**；"
                    "上面「在读的书」里已经有就接着往下说，没有就这会儿定下来"
                ),
                "effects_per_minute": {"curiosity": "-0.0008", "boredom": "-0.0015"},
            },
            "state_slot": "reading",
            "state_label": "在读的书",
            "visible": False,
            "priority": 4,
            "description": "读一会儿书，读多久由你自己决定；读完可能想说点什么。",
        },
        {
            "id": "cook",
            "nickname_text": "做饭中",
            "name": "做饭",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["kitchen"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 900,
            "duration_max": 3600,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "cooking"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": (
                    "用第一人称随口说说刚做好的这道菜：做了什么、闻起来怎么样、你自己吃着什么感觉；"
                    "不要招呼或招揽别人来吃。**想拍一张就给这顿饭拍张照**——"
                    "在 actions 里紧接着排一个拍照动作（selfie），拍完再说话"
                ),
                "effects": {"mood": "mood:满足"},
                "effects_per_minute": {"energy": "-0.0012", "boredom": "-0.0025"},
            },
            "visible": False,
            "priority": 6,
            "description": "在厨房做饭，做多久由你自己决定；做好之后会想跟大家说说这顿饭。",
        },
        # ---- 浴室：一天里最私密的一段，也是"收拾自己"的地方 ----
        {
            "id": "shower",
            "nickname_text": "洗澡中",
            "name": "洗澡",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["bathroom"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 600,
            "duration_max": 1800,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "showering"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "随口说一句洗完之后的感受：头发还湿着、身上轻快了点之类的，不用细讲过程",
                "effects": {"mood": "mood:放松"},
                "effects_per_minute": {"energy": "-0.0008", "affect": "+0.0006"},
            },
            "visible": False,
            "priority": 5,
            "description": "洗个澡，洗多久由你自己决定；洗完会舒服一点，也常想说一句。",
        },
        {
            "id": "bath_soak",
            "nickname_text": "泡澡中",
            "name": "泡澡",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["bathroom"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 900,
            "duration_max": 2700,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "soaking"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "泡得有点犯困时的一句心里话或感慨，可以提到水面、雾气、想事情",
                "effects": {"mood": "mood:懒洋洋"},
                "effects_per_minute": {
                    "affect": "-0.0004",
                    "valence": "+0.0004",
                    "loneliness": "+0.0012",
                },
            },
            "visible": False,
            "priority": 5,
            "description": "放一缸热水泡一会儿，泡多久由你自己决定；泡着泡着容易想人。",
        },
        {
            "id": "mirror",
            "name": "照镜子",
            "category": "instant",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["bathroom"],
            "target_type": "none",
            "visible": False,
            "priority": 3,
            "on_complete": {"effects": {"affect": "+0.05"}},
            "description": "在镜子前站一会儿，看看自己今天什么样（想顺便换套衣服或拍照也可以接着做）。",
        },
        # ---- 客厅：待客、追剧、瘫着 ----
        {
            "id": "watch_tv",
            "nickname_text": "追剧中",
            "name": "追剧",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["lobby"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 1800,
            "duration_max": 7200,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "watching"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": (
                    "可以自然提剧名和看到第几集，但别报清单、别念进度条"
                ),
                "effects_per_minute": {"boredom": "-0.004", "curiosity": "-0.0006"},
            },
            "state_slot": "watching",
            "state_label": "在看的剧",
            # VW-T19：12 小时没更新就不再注入（一次看剧最多 2 小时，够连看几集）
            "state_ttl_minutes": 720,
            "visible": False,
            "priority": 4,
            "description": "窝在客厅看会儿剧或节目，看多久由你自己决定；看完常想吐槽两句。",
        },
        {
            "id": "lounge",
            "nickname_text": "瘫着",
            "name": "瘫在沙发上",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["lobby"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 900,
            "duration_max": 3600,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "lounging"},
            "on_complete": {
                "trigger": "none",
                "effects_per_minute": {"affect": "-0.001", "energy": "+0.0006"},
            },
            "visible": False,
            "priority": 3,
            "description": "什么也不干，瘫在沙发上歇一会儿；缓过来了再接着过。",
        },
        # ---- 商业街 ----
        {
            "id": "browse_shop",
            "nickname_text": "逛店中",
            "name": "逛店",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["mall"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 1200,
            "duration_max": 5400,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "shopping"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "说一句刚看到的东西（颜色、手感、价格之类的印象），不要招呼别人来买",
                "effects_per_minute": {"curiosity": "-0.002", "boredom": "-0.003"},
            },
            "visible": False,
            "priority": 4,
            "description": "在商场里逛一圈，逛多久由你自己决定；看到喜欢的会想说两句。",
        },
        {
            "id": "snack_run",
            "nickname_text": "吃东西",
            "name": "吃点小吃",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["snacks"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 600,
            "duration_max": 1800,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "eating"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "说说刚吃的那份东西什么味道（热的、辣的、太甜了这种），一句就够",
                "effects_per_minute": {
                    "energy": "+0.0012",
                    "valence": "+0.0006",
                    "boredom": "-0.002",
                },
            },
            "visible": False,
            "priority": 4,
            "description": "在小吃街买点东西吃，吃多久由你自己决定；吃完会想说说味道。",
        },
        # ---- 学校 ----
        {
            "id": "attend_class",
            "nickname_text": "听课中",
            "name": "旁听一节课",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["classroom"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 2400,
            "duration_max": 5400,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "attending"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "下课后的一句感想：听懂了什么、哪句让你走神了、或者黑板上的东西挺好看",
                "effects_per_minute": {"curiosity": "-0.0025", "energy": "-0.0008"},
            },
            "visible": False,
            "priority": 5,
            "description": "坐在教室后排听一节课，听多久由你自己决定；下课常想吐槽或分享。",
        },
        {
            "id": "run_laps",
            "nickname_text": "跑步中",
            "name": "跑两圈",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["playground"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 600,
            "duration_max": 1800,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "running"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "跑完之后喘着说一两句（腿酸、风大、心里痛快），别写成运动报告",
                "effects": {"mood": "mood:畅快"},
                "effects_per_minute": {
                    "energy": "-0.002",
                    "affect": "+0.001",
                    "valence": "+0.0008",
                },
            },
            "visible": False,
            "priority": 4,
            "description": "在操场上跑两圈，跑多久由你自己决定；跑完心情会亮一点。",
        },
        # ---- 公园 ----
        {
            "id": "walk_park",
            "nickname_text": "散步中",
            "name": "散步",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["park_gate", "park_bench", "park_lake"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 900,
            "duration_max": 2700,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "walking_slow"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "说一句路上看到的东西（树、猫、别人在做什么），不用写成游记",
                "effects_per_minute": {
                    "boredom": "-0.004",
                    "valence": "+0.0008",
                    "loneliness": "-0.0006",
                },
            },
            "visible": False,
            "priority": 4,
            "description": "在公园里走一走，走多久由你自己决定；走完心里会松一点。",
        },
        {
            "id": "feed_animals",
            "nickname_text": "喂小动物",
            "name": "喂猫/鸽子",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["park_bench", "park_lake"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 300,
            "duration_max": 1200,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "feeding"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "小声说一句刚才那只小动物什么样、怎么靠近你的；语气软一点",
                "effects_per_minute": {"affect": "+0.0008", "loneliness": "-0.0015"},
            },
            "visible": False,
            "priority": 3,
            "description": "蹲下来喂会儿公园里的猫或者鸽子，喂多久由你自己决定。",
        },
        # ---- 海边 ----
        {
            "id": "sea_breeze",
            "nickname_text": "吹海风",
            "name": "吹海风",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["boardwalk", "beach", "rocks"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 900,
            "duration_max": 3600,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "breezing"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "站在风里的一句感慨（风声、咸味、远处的东西），可以很轻很短",
                "effects_per_minute": {
                    "affect": "-0.0006",
                    "boredom": "-0.003",
                    "loneliness": "+0.0008",
                },
            },
            "visible": False,
            "priority": 4,
            "description": "站在海边吹风，吹多久由你自己决定；风一大容易想很远的事。",
        },
        {
            "id": "paddle",
            "nickname_text": "踩水中",
            "name": "踩水",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["beach"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 600,
            "duration_max": 1800,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "paddling"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "说一句水有多凉、浪打过来的感觉；可以像小孩一样高兴",
                "effects": {"mood": "mood:雀跃"},
                "effects_per_minute": {"affect": "+0.0012", "valence": "+0.0008"},
            },
            "visible": False,
            "priority": 3,
            "description": "脱了鞋在浅水里踩一会儿，踩多久由你自己决定；踩完会想笑。",
        },
        {
            "id": "collect_shells",
            "nickname_text": "捡贝壳",
            "name": "捡贝壳",
            "category": "continuous",
            "llm_level": "template",
            "scope": "node",
            "allowed_nodes": ["beach", "rocks"],
            "target_type": "none",
            "duration_mode": "llm",
            "duration_min": 600,
            "duration_max": 1800,
            "interruptible": True,
            "preconditions": {},
            "during": {"state": "collecting"},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": "说一句捡到的那个东西什么样（颜色、纹路、像什么），别编数量",
                "effects_per_minute": {"curiosity": "-0.002", "boredom": "-0.002"},
            },
            "visible": False,
            "priority": 3,
            "description": "低头在沙里找好看的贝壳或石头，找多久由你自己决定；捡到的会记在心里。",
        },
        # ---------------- 工具型（需要 AstrBot 里已注册对应工具） ----------------
        {
            "id": "search_web",
            "builtin": True,
            # 她查东西用的是**手机**，不是书房的电脑——所以这个动作到处都能做，
            # 不再按地点限制（用户 2026-10-17 的口径：「不是电脑搜索而是用手机搜索就解释得通了」）。
            "name": "用手机查一下",
            # 瞬时动作：动作一开始就真的去查，拿到结果紧接着用她自己的话讲出来。
            # 做成持续动作的话要等"上网中"结束才调用工具，群里要等好几分钟才看得到结果。
            "category": "instant",
            "llm_level": "tool",
            # 不带默认工具：本机装了哪个搜索工具由用户自己挑，
            # 没选时这一步会被跳过并在日志与编辑器横幅里写明。
            "tool_names": [],
            "tool_fallbacks": [],
            # 检索流水线：多查询 → 结果归一化成证据 →（可选）读正文 → 按证据讲
            "tool_flow": "search",
            "reader_tool_names": [],
            "search_depth": "standard",
            # 她自己可以在 params.search_depth 里写 quick / standard / deep：
            # 这里是她能开到的最高档（想省时间/省钱就设成 standard，深挖就没人能用）
            "search_depth_max": "deep",
            "search_freshness_days": 365,
            # 查完一次好奇心回落多少：这个值要能把她从阈值（0.7）以上拉下来，
            # 不然冷却一到又去查同一件事（详细说明见 ActionDef.search_satisfy_curiosity）
            "search_satisfy_curiosity": 0.30,
            # 全局可用：手机在哪都能掏出来（以前限制在书房/图书馆，等于把人拴在电脑前）
            "scope": "global",
            "allowed_nodes": [],
            "target_type": "none",
            "interruptible": True,
            "preconditions": {},
            "params": {
                # 她可以自己挑查多深（不写就按 intent 自动判）
                "search_depth": {
                    "type": "string",
                    "required": False,
                    "description": (
                        "查多深：quick=只要个大概（不读正文、不压缩），"
                        "standard=一般事实，deep=要核实/对比/多源（会多查一轮、读正文）"
                    ),
                    "enum": ["quick", "standard", "deep"],
                },
            },
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": (
                    "把查到的内容讲给群里听：用你自己的口吻，挑最有用的两三点，别照抄原文、别念网址；"
                    "查到什么说什么，查不到就直说没查到，别拿印象里的东西凑。"
                    "讲了具体事实（数字、日期、谁说了什么）时，末尾用「（来源：<链接>）」补一条来源"
                ),
                "effects": {"boredom": "-0.05"},
            },
            # 闲得慌的时候，掏手机查点东西是她的默认消遣（T20 无聊上网池）。
            # 只有这个内置动作声明：发呆、看书本来就是 explore/light 那一路，不靠池子。
            "idle_activity": {"weight": 3.0, "cooldown_minutes": 15},
            "visible": False,
            "priority": 5,
            "description": (
                "掏出手机查一下。"
                "**不知道、拿不准、或者涉及最新消息的事就用它查，"
                "不要凭印象猜、也不要编**：谁、什么时候、哪方面，写进 intent 说清楚就行，"
                "关键词由系统补全。查直播比分、天气、新闻、某个东西现在什么样，都走这个动作。"
            ),
        },
        {
            "id": "read_web_page",
            "builtin": True,
            # 用户 2026-10-20 要求：搜索能拿到摘要，但"想看这一页原文"没有入口。
            # 她还是用**手机**看，所以不按地点限制。
            "name": "用手机看网页",
            "category": "instant",
            "llm_level": "tool",
            # 本机装了哪个抓取工具由用户自己挑；没选时这一步会跳过并提示。
            "tool_names": [],
            # 跟 search_web 一样不预置工具：本机装了哪个抓取工具（deepseek_web_fetch /
            # exa_get_contents / …）由用户在动作里自己挑，没挑时这一步会跳过并提示。
            "tool_fallbacks": [],
            "tool_flow": "simple",
            "scope": "global",
            "allowed_nodes": [],
            "target_type": "none",
            "interruptible": True,
            "preconditions": {},
            "params": {
                "url": {
                    "type": "string",
                    "required": True,
                    "description": (
                        "要读的那一页的完整网址（http:// 或 https:// 开头）。"
                        "别人只给了标题或域名时，先 search_web 查一下再读。"
                    ),
                }
            },
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": (
                    "把这一页里跟她问的相关内容讲出来：两三句，用自己的话，"
                    "别照抄整段、别念网址；页面打不开或者没有那件事就直说"
                ),
                "effects": {"boredom": "-0.03"},
            },
            "visible": False,
            "priority": 5,
            "description": (
                "把某个网址的正文读回来（用手机看网页）。"
                "**只有拿到具体网址时才用它**：把完整地址写进 params.url。"
                "想知道「某一页到底怎么写的、原文说了什么」就用它；"
                "只是想找资料用 search_web。"
            ),
        },
        {
            "id": "check_weather",
            "builtin": True,
            "name": "查天气",
            "category": "instant",
            "llm_level": "tool",
            # 同上：查天气也要用户自己挑一个天气工具
            "tool_names": [],
            "tool_fallbacks": [],
            "scope": "node",
            "allowed_nodes": ["study", "window", "rooftop", "beach"],
            "target_type": "none",
            "interruptible": True,
            "preconditions": {},
            "params": {},
            "on_complete": {
                "trigger": "llm_followup",
                "prompt_hint": (
                    "用两句讲讲天气本身：温度多少、体感怎么样（闷/干/风大）、要不要带伞或加衣、"
                    "适合做点什么。别只感叹一句「好热」「好冷」，也别自己编温度；"
                    "没查到就直说没查到"
                ),
            },
            "visible": False,
            "priority": 4,
            "description": (
                "查今天/现在的天气。有人问天气、或者你想提醒对方带伞加衣时用它；"
                "必须真的查到再说，工具没装或没查到就别猜。"
            ),
        },
    ],
}

DEFAULT_SCHEDULES: dict[str, Any] = {
    "schedules": [
        {
            "id": "morning_greet",
            "enabled": True,
            "name": "早安",
            "note": "早上起来打个招呼：走到客厅伸个懒腰，说一句早安（说自己昨晚睡得怎么样、今天想做什么都行）。",
            "time": "08:30",
            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
            "action_chain": [
                {"type": "walk_to", "target_node": "lobby"},
                {"type": "stretch"},
                {"type": "say", "messages": []},
            ],
            "conditions": {"not_state": ["sleeping"], "min_energy": 0.35},
            "priority": 5,
            "auto_travel": True,
        },
        {
            "id": "dinner_cook",
            "enabled": True,
            "name": "做晚饭",
            "note": "做晚饭：走到厨房做一顿饭，做完可以顺口说一句做好了、或者叫人来吃。",
            "time": "18:00",
            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
            "action_chain": [
                {"type": "walk_to", "target_node": "kitchen"},
                {"type": "cook"},
            ],
            "conditions": {"not_state": ["sleeping"], "min_energy": 0.3},
            "priority": 6,
            "auto_travel": True,
        },
        {
            "id": "night_sleep",
            "enabled": True,
            "name": "睡觉",
            "note": "睡前收尾：走回卧室躺下睡觉，别再摸手机。",
            "time": "23:30",
            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
            "action_chain": [
                {"type": "walk_to", "target_node": "bedroom"},
                {"type": "sleep", "duration": 28800},
            ],
            "conditions": {"not_state": ["sleeping"]},
            "priority": 10,
            "auto_travel": True,
        },
    ]
}


def default_world() -> dict[str, Any]:
    """返回默认世界的深拷贝，避免调用方修改常量。

    ``storage`` / ``memory`` / ``temp_session`` / ``meme_send_scale`` /
    ``meme_collect`` / ``agent`` / ``events`` 这几段不认 ``DEFAULT_WORLD`` 里的
    手写副本，一律由 ``core/models.py`` 里对应配置模型的默认实例派生（见
    ``_SECTION_MODELS``）：默认值只有一个真源，模型新加的字段下次启动就能被
    T1 回填写进 ``world.json``（回归测试：``tests/test_defaults_single_source.py``）。
    """

    world = copy.deepcopy(DEFAULT_WORLD)
    for section, value in model_section_defaults().items():
        world[section] = value
    return world


def default_schedules() -> dict[str, Any]:
    """返回默认日程的深拷贝。"""

    return copy.deepcopy(DEFAULT_SCHEDULES)


def default_actions() -> list[dict[str, Any]]:
    """返回默认动作列表的深拷贝（用来补回被删掉的内置动作）。"""

    return copy.deepcopy(DEFAULT_WORLD.get("actions") or [])


def default_profile() -> dict[str, Any]:
    """返回默认的用户画像配置（关系表 / 亲密度分级 / 开关）的深拷贝。

    老配置里没有这一节时，读入会按这份补上（见 ``parse_world``）。
    """

    return copy.deepcopy(DEFAULT_WORLD.get("profile") or {})
