"""Web 编辑器路由统一注册表（含未来 Extension v2 子路由网关预留入口）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..main import VirtualWorldPlugin

PLUGIN_NAME = "astrbot_plugin_virtual_world"


def _register_web_apis(self) -> None:
    register = self.context.register_web_api
    p = PLUGIN_NAME
    register(f"/{p}/auth/status", self.api_auth_status, ["GET"], "编辑器鉴权状态")
    register(f"/{p}/auth/login", self.api_auth_login, ["POST"], "编辑器登录")
    register(f"/{p}/auth/logout", self.api_auth_logout, ["POST"], "退出登录")
    register(f"/{p}/auth/password", self.api_auth_password, ["POST"], "修改访问密码")
    register(f"/{p}/config", self.api_get_config, ["GET"], "读取全部配置")
    register(f"/{p}/config/world", self.api_put_world, ["POST"], "保存世界配置")
    register(f"/{p}/ui-backgrounds", self.api_ui_backgrounds, ["GET"], "设置看板背景图库列表")
    register(f"/{p}/ui-backgrounds/file", self.api_ui_background_file, ["GET"], "读取自定义背景图")
    register(f"/{p}/ui-backgrounds/upload", self.api_ui_background_upload, ["POST"], "上传自定义背景图")
    register(f"/{p}/ui-backgrounds/delete", self.api_ui_background_delete, ["POST"], "删除自定义背景图")
    # T17：内容迁移先出清单，用户勾过才写盘（apply 里 save_world + reload_config）
    register(
        f"/{p}/migrations", self.api_get_migrations, ["GET"], "列出可升级的旧配置"
    )
    register(
        f"/{p}/migrations/apply",
        self.api_apply_migrations,
        ["POST"],
        "应用勾中的旧配置升级",
    )
    register(
        f"/{p}/migrations/skip",
        self.api_skip_migrations,
        ["POST"],
        "这些项别再问",
    )
    register(
        f"/{p}/config/reset",
        self.api_reset_config,
        ["POST"],
        "把选中的几块配置恢复成这一版的默认值",
    )
    # A5：动作简述（派生信息）的三个运维入口——看缺什么、批量重整理、预览会动哪些
    register(
        f"/{p}/actions/discovery", self.api_action_discovery_status, ["GET"],
        "动作简述整理状态",
    )
    register(
        f"/{p}/actions/discovery/rebuild", self.api_action_discovery_rebuild, ["POST"],
        "批量重整理动作简述",
    )
    register(
        f"/{p}/actions/discovery/preview", self.api_action_discovery_preview, ["POST"],
        "预览要整理哪些动作",
    )
    register(
        f"/{p}/actions/discovery/tidy", self.api_action_discovery_tidy, ["POST"],
        "现在扫一次并排进整理队列",
    )
    register(f"/{p}/config/schedules", self.api_put_schedules, ["POST"], "保存日程")
    register(f"/{p}/schedule/repeat/preview", self.api_schedule_repeat_preview, ["POST"], "把日程频率翻译成 cron 与下一次触发时间")
    register(f"/{p}/config/sessions", self.api_put_sessions, ["POST"], "保存会话白名单")
    # 临时会话（用户 m00001 需求 12）：列表 + 归档/恢复
    register(
        f"/{p}/temp_sessions",
        self.api_temp_sessions,
        ["GET"],
        "临时会话列表（活跃 / 已结束 / 已归档）",
    )
    register(
        f"/{p}/temp_sessions/archive",
        self.api_temp_session_archive,
        ["POST"],
        "归档 / 恢复一条临时会话",
    )
    register(
        f"/{p}/temp_sessions/release",
        self.api_temp_session_release,
        ["POST"],
        "解除接管（消息回到宿主默认路由）",
    )
    register(f"/{p}/tools", self.api_tools, ["GET"], "可用工具列表")
    register(f"/{p}/generate/actions", self.api_generate_actions, ["POST"], "按区域生成动作")
    register(f"/{p}/generate/nodes", self.api_generate_nodes, ["POST"], "按区域生成地点")
    register(f"/{p}/reload", self.api_reload, ["POST"], "热加载配置")
    register(f"/{p}/restore-default", self.api_restore, ["POST"], "恢复默认配置")
    register(f"/{p}/state", self.api_state, ["GET"], "实时状态")
    register(f"/{p}/states", self.api_states, ["GET"], "所有会话的简要状态")
    register(f"/{p}/state/action", self.api_state_action, ["POST"], "手动触发动作")
    register(f"/{p}/logs", self.api_logs, ["GET"], "事件日志")
    register(f"/{p}/logs/export", self.api_logs_export, ["GET"], "导出事件日志")
    register(f"/{p}/export", self.api_export, ["GET"], "一键导出：现状/对话/计划/记忆")
    register(f"/{p}/memories", self.api_memories, ["GET"], "记忆列表")
    register(f"/{p}/memories/create", self.api_memory_create, ["POST"], "新增记忆")
    register(f"/{p}/memories/update", self.api_memory_update, ["POST"], "修改记忆")
    register(f"/{p}/memories/delete", self.api_memory_delete, ["POST"], "删除记忆")
    register(f"/{p}/memories/delete-batch", self.api_memory_delete_batch, ["POST"], "批量删除记忆")
    register(f"/{p}/memories/clear", self.api_memory_clear, ["POST"], "清空记忆")
    register(f"/{p}/memories/tidy", self.api_memory_tidy, ["POST"], "整理重复记忆")
    register(f"/{p}/summaries/save", self.api_summary_save, ["POST"], "改会话摘要")
    register(f"/{p}/logs/delete-batch", self.api_logs_delete_batch, ["POST"], "批量删除日志")
    register(f"/{p}/logs/clear", self.api_logs_clear, ["POST"], "清空日志")
    register(f"/{p}/memories/stats", self.api_memory_stats, ["GET"], "记忆统计")
    register(f"/{p}/memories/export", self.api_memory_export, ["GET"], "导出记忆")
    register(f"/{p}/memories/import", self.api_memory_import, ["POST"], "导入记忆")
    register(f"/{p}/memories/recall-traces", self.api_memory_recall_traces, ["GET"], "记忆召回追踪")
    register(f"/{p}/memories/recall-traces/clear", self.api_memory_recall_traces_clear, ["POST"], "清空召回追踪")
    register(f"/{p}/prompt", self.api_prompt, ["GET"], "预览提示词")
    register(f"/{p}/growth/assets", self.api_growth_assets, ["GET"], "成长资产与所有权")
    register(f"/{p}/skills", self.api_skills, ["GET"], "Skill 清单（内置 + 提炼的）")
    register(f"/{p}/learning", self.api_learning, ["GET"], "她学到了什么（学习状态）")
    register(f"/{p}/learning/change", self.api_learning_change, ["POST"], "按版本管理本组方法")
    register(
        f"/{p}/skills/status",
        self.api_skill_status,
        ["POST"],
        "发布 / 撤销一个 skill",
    )
    register(
        f"/{p}/skills/create",
        self.api_skill_create,
        ["POST"],
        "手动新增一条流程",
    )
    register(
        f"/{p}/skills/delete",
        self.api_skill_delete,
        ["POST"],
        "删掉一条自己加的流程",
    )
    register(
        f"/{p}/skills/files",
        self.api_skill_files,
        ["GET"],
        "内置流程的文件（可直接改）",
    )
    register(
        f"/{p}/skills/files/save",
        self.api_skill_file_save,
        ["POST"],
        "保存一份内置流程",
    )
    register(
        f"/{p}/skills/files/reset",
        self.api_skill_file_reset,
        ["POST"],
        "把内置流程还原成默认",
    )
    register(f"/{p}/skills/folder", self.api_skill_folder, ["POST"], "打开内置流程文件夹")
    register(
        f"/{p}/knowledge/tidy",
        self.api_knowledge_tidy,
        ["POST"],
        "现在把今天学到的整理一遍",
    )
    # 知识卡（她查过的事）在编辑器里"看得见"：以前只有 tidy，卡片永远不可见。
    register(f"/{p}/knowledge/cards", self.api_knowledge_cards, ["GET"], "知识卡列表（可搜索 / 分页）")
    register(
        f"/{p}/knowledge/cards/delete",
        self.api_knowledge_card_delete,
        ["POST"],
        "删掉若干张知识卡",
    )
    register(f"/{p}/plugin-drafts", self.api_plugin_drafts, ["GET"], "她写的插件草稿")
    register(
        f"/{p}/plugin-drafts/detail",
        self.api_plugin_draft_detail,
        ["GET", "POST"],
        "看一份草稿的全文",
    )
    register(
        f"/{p}/plugin-drafts/install",
        self.api_plugin_draft_install,
        ["POST"],
        "把一份草稿装进 AstrBot（人来按）",
    )
    register(
        f"/{p}/plugin-drafts/delete",
        self.api_plugin_draft_delete,
        ["POST"],
        "删掉一份草稿",
    )
    register(f"/{p}/world/change/preview", self.api_world_change_preview, ["POST"], "预览世界扩建")
    register(f"/{p}/world/change/apply", self.api_world_change_apply, ["POST"], "应用世界扩建")
    register(f"/{p}/growth/backup", self.api_growth_backup, ["POST"], "备份数据库与成长资产")
    register(f"/{p}/growth/verify", self.api_growth_verify, ["GET"], "恢复演练：校验快照")
    # 注意：配置改动历史占用了 /history（还有 /history/item 等子路径），
    # 数值历史必须另起一条路径，否则两条会互相顶掉。
    register(f"/{p}/state/history", self.api_state_history, ["GET"], "数值历史")
    register(f"/{p}/defaults", self.api_defaults, ["GET"], "内置默认文案")
    register(f"/{p}/backup", self.api_backup, ["POST"], "备份配置")
    register(f"/{p}/presets", self.api_presets, ["GET"], "预设列表")
    register(f"/{p}/presets/save", self.api_preset_save, ["POST"], "把当前配置存成预设")
    register(f"/{p}/presets/new-default", self.api_preset_new_default, ["POST"], "用内置默认世界新建预设")
    register(f"/{p}/presets/apply", self.api_preset_apply, ["POST"], "应用预设")
    register(f"/{p}/presets/delete", self.api_preset_delete, ["POST"], "删除预设")
    register(f"/{p}/presets/rename", self.api_preset_rename, ["POST"], "重命名预设")
    register(f"/{p}/presets/json", self.api_preset_json, ["GET", "POST"], "读写预设 JSON")
    register(f"/{p}/history", self.api_history, ["GET"], "配置改动历史")
    register(f"/{p}/history/item", self.api_history_item, ["GET"], "看一条历史")
    register(f"/{p}/history/restore", self.api_history_restore, ["POST"], "恢复到这个版本")
    register(f"/{p}/history/delete", self.api_history_delete, ["POST"], "删除一条历史")
    register(f"/{p}/history/clear", self.api_history_clear, ["POST"], "清空历史")
    register(f"/{p}/events", self.api_events, ["GET"], "事件线索与能力值")
    register(f"/{p}/persona-brief", self.api_persona_brief, ["GET", "POST"], "简易人设")
    register(f"/{p}/voice-samples", self.api_voice_samples, ["GET"], "声音样例")
    register(
        f"/{p}/voice-samples/generate",
        self.api_voice_samples_generate,
        ["POST"],
        "生成声音样例候选",
    )
    register(
        f"/{p}/voice-samples/from-chat",
        self.api_voice_samples_from_chat,
        ["POST"],
        "从近期聊天里挑样例候选",
    )
    register(
        f"/{p}/voice-samples/save",
        self.api_voice_samples_save,
        ["POST"],
        "保存挑中的声音样例",
    )
    register(f"/{p}/persona/review", self.api_persona_review, ["POST"], "体检人设")
    register(
        f"/{p}/persona/apply", self.api_persona_apply, ["POST"], "应用挑中的改动"
    )
    register(
        f"/{p}/eval-script", self.api_eval_script, ["POST"], "生成测评剧本"
    )
    register(f"/{p}/eval-run", self.api_eval_run, ["POST"], "跑测评（并发）")
    register(f"/{p}/persona-source", self.api_persona_source, ["GET"], "读 AstrBot 当前给这个会话的人设")
    register(f"/{p}/profile/people", self.api_profile_people, ["GET"], "通讯录：认识的人")
    register(f"/{p}/avatars", self.api_avatars, ["POST"], "QQ 头像（通讯录用）")
    register(f"/{p}/profile/person", self.api_profile_person, ["GET", "POST"], "通讯录：一个人的画像")
    register(f"/{p}/profile/fact", self.api_profile_fact, ["POST"], "通讯录：改事实")
    register(f"/{p}/profile/bond", self.api_profile_bond, ["POST"], "通讯录：改关系")
    register(f"/{p}/profile/affinity", self.api_profile_affinity, ["POST"], "通讯录：改好感度")
    register(
        f"/{p}/profile/grudge",
        self.api_profile_grudge,
        ["POST"],
        "通讯录：她记着的一笔账",
    )
    register(f"/{p}/profile/forget", self.api_profile_forget, ["POST"], "通讯录：忘掉一个人")
    register(
        f"/{p}/profile/forget-all",
        self.api_profile_forget_all,
        ["POST"],
        "通讯录：清空（忘掉全部）",
    )
    register(f"/{p}/profile/consolidate", self.api_profile_consolidate, ["POST"], "立刻整理一次（记忆 + 画像）")
    register(f"/{p}/extensions", self.api_extensions, ["GET", "POST"], "扩展包：设置与数据")
    register(
        f"/{p}/ext/<ext_id>",
        self.api_ext_gateway,
        ["GET", "POST", "PUT", "DELETE"],
        "扩展包：v2 鉴权网关根入口",
    )
    register(
        f"/{p}/ext/<ext_id>/<path:subpath>",
        self.api_ext_gateway,
        ["GET", "POST", "PUT", "DELETE"],
        "扩展包：v2 鉴权子路由网关",
    )
    register(f"/{p}/topics", self.api_topics, ["GET"], "谈资列表")
    register(f"/{p}/topics/item", self.api_topic_detail, ["GET"], "一条谈资")
    register(f"/{p}/topics/create", self.api_topic_create, ["POST"], "手工加一条谈资")
    register(f"/{p}/topics/update", self.api_topic_update, ["POST"], "改一条谈资")
    register(f"/{p}/topics/delete", self.api_topic_delete, ["POST"], "删一条谈资（软删）")
    register(f"/{p}/topics/shares", self.api_topic_shares, ["GET"], "这条谈资说过没有")
    register(f"/{p}/topics/recall", self.api_topic_recall, ["GET"], "最近几次谈资召回")
    register(f"/{p}/experience", self.api_experience, ["GET"], "一条来源事件的原始记录")
    register(f"/{p}/media", self.api_media, ["GET"], "本机图片资产库存")
    register(f"/{p}/media/gc", self.api_media_gc, ["POST"], "清理图片资产（可先预览）")
    # 存储自检（用户 2026-10-24）：后端一直有 storage_health，但页面上看不到磁盘。
    register(f"/{p}/storage", self.api_storage, ["GET"], "存储自检：磁盘 / 库文件 / 快照 / 回收")
    register(
        f"/{p}/storage/maintenance",
        self.api_storage_maintenance,
        ["POST"],
        "立刻跑一次存储维护（不吃每日节流）",
    )
    # M1 包：表情包收藏的管理页（读多写少；写总开关不在这里，走 /config/world）
    register(f"/{p}/meme/list", self.api_meme_list, ["GET"], "表情包收藏列表")
    register(f"/{p}/meme/detail", self.api_meme_detail, ["GET"], "一条表情包收藏的详情")
    register(f"/{p}/meme/preview", self.api_meme_preview, ["GET"], "表情包缩略图（首帧）")
    register(f"/{p}/meme/edit", self.api_meme_edit, ["POST"], "改一条收藏的语义与备注")
    register(f"/{p}/meme/describe", self.api_meme_describe, ["POST"], "给没写描述的收藏批量补一句")
    register(f"/{p}/meme/toggle", self.api_meme_toggle, ["POST"], "禁用 / 启用一条收藏")
    register(f"/{p}/meme/delete", self.api_meme_delete, ["POST"], "删收藏记录（可只删记录）")
    register(f"/{p}/meme/cleanup", self.api_meme_cleanup, ["POST"], "清理过期展示记录与孤儿资产")
    register(f"/{p}/meme/backfill", self.api_meme_backfill, ["POST"], "补齐图片的宽高与帧数（默认预览）")
    register(f"/{p}/meme/upload", self.api_meme_upload, ["POST"], "用户主动上传一张表情包")
    register(f"/{p}/meme/import", self.api_meme_import, ["POST"], "把一个目录里的图片整批收进收藏")
    register(f"/{p}/meme/export", self.api_meme_export, ["GET"], "把选中的表情包导出成压缩包")
    register(f"/{p}/meme/export/download", self.api_meme_export_download, ["GET"], "流式下载已导出的表情包压缩包")
    register(f"/{p}/meme/import-pack", self.api_meme_import_pack, ["POST"], "把导出的压缩包导回来")
    register(f"/{p}/meme/import-pack/upload", self.api_meme_import_pack_upload, ["POST"], "二进制流式上传压缩包并导入表情包")
    register(f"/{p}/meme/export/packs", self.api_meme_export_packs, ["GET"], "列出 data/exports 里现成的压缩包")
    register(f"/{p}/meme/import-pack/file", self.api_meme_import_pack_file, ["POST"], "从 data/exports 里直接导一个压缩包")
    # Agent 页：她调用过哪些工具的只读账（只认 tool_receipt），不写库、不新增表
    register(f"/{p}/agent/runs", self.api_agent_runs, ["GET"], "她调用过哪些工具")
    register(f"/{p}/agent/reports/check", self.api_agent_report_check, ["POST"], "记录文字汇报的人工核查结果")
    register(f"/{p}/agent/tasks/stop", self.api_agent_task_stop, ["POST"], "叫停指定后台任务")
    register(f"/{p}/agent/executors", self.api_agent_executors, ["GET"], "查看执行器连接设置")
    register(f"/{p}/agent/executors/test", self.api_agent_executors_test, ["POST"], "检测本地 CLI 能否启动")
    register(f"/{p}/agent/executors/save", self.api_agent_executors_save, ["POST"], "保存执行器连接设置")
    register(f"/{p}/agent/tasks/detail", self.api_agent_task_detail, ["GET"], "查看单个任务的执行轨迹")
    register(f"/{p}/agent/tasks/text/purge", self.api_agent_task_text_purge, ["POST"], "删除执行正文")
    # B0/WP4：embedding 只读状态（只有 GET，没有任何写操作，也不回密钥）
    register(f"/{p}/embedding/providers", self.api_embedding_providers, ["GET"], "可选的向量模型")
    register(
        f"/{p}/embedding/provider",
        self.api_embedding_select,
        ["POST"],
        "选一个向量模型（写插件配置并立即重新装配）",
    )
    register(f"/{p}/embedding/status", self.api_embedding_status, ["GET"], "语义检索与索引状态")
    # B1/WP4：两个写操作——清索引、重建索引。前者只清索引队列 + 该 scope 的向量行，
    # 后者把"缺向量"的老谈资重新入队；两个都绝不动谈资本体与来源事件。
    register(
        f"/{p}/embedding/index/clear",
        self.api_embedding_index_clear,
        ["POST"],
        "清空语义索引（不动谈资本体）",
    )
    register(
        f"/{p}/embedding/index/rescan",
        self.api_embedding_index_rescan,
        ["POST"],
        "重建语义索引（把缺向量的老谈资渐进入队）",
    )
    register(
        f"/{p}/embedding/memory/rebuild",
        self.api_embedding_memory_rebuild,
        ["POST"],
        "重建记忆向量缓存（清掉旧空间的向量，并起一次预热）",
    )
    register(
        f"/{p}/embedding/memory/warm",
        self.api_embedding_memory_warm,
        ["GET"],
        "记忆向量预热进度",
    )
