---
name: "solis-extension-dev"
description: "开发、校验并挂载 SOLIS 虚拟世界 v2 扩展插件（WorldExtension、solis_ext 总线、@action/@on_event/@web_route、TurnContext/ActionContext 锁安全规范与 HostSDK）的权威开发标准。"
---

# SOLIS 虚拟世界 v2 扩展插件开发标准

当你需要为 SOLIS 开发深度融入虚拟世界的扩展能力（而不只是单个普通工具或静态场景）时，必须严格遵守以下 **v2 扩展契约（`WorldExtension` + `solis_ext` 总线）**。

## 1. 先选对方案，不滥用重方案

- **只增删改世界地点 / 路径 / 静态动作**：直接用 `vw_world_inspect` + `vw_world_edit`，不要写扩展插件。
- **只需要给对话增加一个外部查询/计算工具**：用标准 `@filter.llm_tool` 普通插件即可（可由 `vw_plugin_draft` 自动生成骨架）。
- **需要接入世界心跳、动态提示词、结构化 JSON 输出字段、自定义行为与门禁、WebUI 扩展设置页/面板、事件订阅或生理状态拦截**：编写 **SOLIS v2 扩展插件**（独立 AstrBot 插件，通过 `solis_ext` 总线自动挂载到主插件）。

## 2. AstrBot 插件壳与目录规范

- 目录名必须匹配 `^astrbot_plugin_[a-z0-9_]{1,60}$`（小写字母/数字/下划线）。
- 根目录必带 `main.py` 与 `metadata.yaml`（推荐同时附带 `_conf_schema.json` 与 `README.md`）。
- `metadata.yaml` 中 `astrbot_version: '>=4.0.0'` **绝对不要带 `v` 前缀**；`version` 为字符串如 `v1.0.0`。
- `main.py` 中定义 `Star` 子类：`class XxxPlugin(Star):`，`__init__(self, context: Context, config: AstrBotConfig)`。AstrBot 4.28+ 会自动发现 `Star` 子类，**无需 `@register`**；**禁止在 `__init__` 中启动后台协程任务**（长连接/后台任务放在 `initialize()` 建立，在 `terminate()` 清理）。

## 3. `solis_ext` 总线跨插件握手与热重载生命周期

SOLIS v2 通过进程全局模块 `sys.modules["solis_ext"]` 解耦加载顺序，并自动应对主插件热重载：

```python
import sys
from astrbot.api import AstrBotConfig
from astrbot.api.star import Context, Star

def _acquire_bus():
    bus = sys.modules.get("solis_ext")
    if bus is None:
        from astrbot_plugin_virtual_world.extensions import get_solis_ext_bus
        bus = get_solis_ext_bus()
    return bus
```

- 在插件 `initialize()`（或 `__init__` 末尾同步调用）获取总线并注册实例：`self._bus.register(self.ext)`。
- 在插件 `terminate()` 必须注销：`self._bus.unregister(self.ext.ext_id)`，同时取消自身开启的所有异步后台任务。
- **不要**用 `vw_plugin_draft` 时强行虚构 `tool_name`：SOLIS v2 扩展只要代码里包含 `WorldExtension` 与 `solis_ext`/`get_solis_ext_bus`，允许留空 `tool_name`，直接通过 `@action` /钩子融入世界。

## 4. 完整最小可运行 `WorldExtension` 模板

```python
import sys
from astrbot.api import AstrBotConfig
from astrbot.api.star import Context, Star

def _acquire_bus():
    bus = sys.modules.get("solis_ext")
    if bus is None:
        from astrbot_plugin_virtual_world.extensions import get_solis_ext_bus
        bus = get_solis_ext_bus()
    return bus

bus = _acquire_bus()

class MyDemoExtension(bus.WorldExtension):
    ext_id = "my_demo_ext"          # 全局唯一扩展 id
    title = "我的小扩展"
    version = "1.0.0"
    description = "展示标准 v2 生命周期、动作、事件与 Web 路由"

    # 自动渲染到世界编辑器「扩展」标签页
    settings_schema = (
        bus.SettingField(
            key="enabled",
            label="启用扩展逻辑",
            kind="bool",
            default=True,
            hint="关闭后本扩展动作与提示词停用",
        ),
    )

    # 要求主对话模型随 JSON 一并输出的结构化字段（最多 6 个）
    output_fields = (
        bus.OutputField(
            name="demo_mood",
            kind="str",
            prompt="当前微心情短语",
            empty="false",
            max_chars=24,
        ),
    )

    def on_attach(self, sdk) -> None:
        super().on_attach(sdk)

    def on_detach(self) -> None:
        super().on_detach()

    def prompt_block(self, ctx) -> str:
        if not ctx.settings.get("enabled", True):
            return ""
        count = int(ctx.bucket.get("ticks", 0))
        return f"【扩展状态】当前计数：{count}"

    def on_tick(self, ctx, world, now: float) -> str | None:
        ctx.bucket["ticks"] = int(ctx.bucket.get("ticks", 0)) + 1
        return None

    @bus.action(
        id="ext_demo_ping",
        name="记录一次心情",
        description="记一笔当前的状态与微调情绪",
        cost_minutes=5,
        extra={"idle_activity": {"weight": 1.5, "cooldown_minutes": 30}},
    )
    def do_demo_ping(self, ctx) -> str:
        ctx.adjust(valence=0.05)
        ctx.remember("记了一笔小扩展心情", kind="inner", weight=0.35)
        ctx.log_event("demo_ping", {"note": "ok"})
        return "完成记录"

    @do_demo_ping.gate
    def _gate_ping(self, ctx) -> str:
        return "" if ctx.settings.get("enabled", True) else "扩展已关闭"

    @bus.on_event("action.completed")
    async def handle_action_done(self, event, sdk) -> None:
        pass

    @bus.web_route("/status", methods=("GET",))
    async def api_status(self, req, sdk) -> dict:
        return {"ok": True, "ext_id": self.ext_id}

class MyDemoExtPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.ext = MyDemoExtension()

    async def initialize(self) -> None:
        _acquire_bus().register(self.ext)

    async def terminate(self) -> None:
        _acquire_bus().unregister(self.ext.ext_id)
```

## 5. `WorldExtension` 契约细则与可选钩子

- **`SettingField.kind` 允许值**：`string`、`text`、`textarea`、`number`、`slider`、`bool`、`select`、`multiselect`、`session_select`、`node_multiselect`、`model_slot`。
- **`OutputField` 规范**：`name` 必须匹配 `^[a-z][a-z0-9_]{0,23}$`，且禁止占用 `RESERVED_JSON_KEYS`（`reasoning`、`memory`、`chat_note`、`open_topic`、`heart_knot`、`grudge`、`forgive`、`own_topic`、`own_topic_done`、`tone`、`addressing`、`valence_delta`、`affinity_delta`、`actions`、`cancel`、`plan_mode`、`response`、`response_reason`、`expects_reply`、`topic_proposal`、`used_topic_ids`、`communicative_act`）。注意 `touch` 未保留，扩展可直接声明。`kind` 支持 `list` / `str` / `text` / `num` / `bool`。
- **可用装饰器与事件主题**：
  - `@action(id, name, *, description="", cost_minutes=5, locations=(), intimacy=0.0, extra=None)`，可链式附加 `@<method>.gate` 返回空串放行、非空串拒绝说明；`extra={"idle_activity": {"weight": 2.0, "cooldown_minutes": 30}}` 可接入无聊自动抽选池。
  - `@on_event(topic)`：支持 `tool.completed`、`action.started`、`action.completed`、`reply.sent`、`sleep.changed`、`tick.completed`、`*`。
  - `@web_route(path, methods=("GET",))`：自动挂载到 `/{plugin}/ext/<ext_id>/<path>`。
- **生命周期与回合钩子**：`on_attach(sdk)`、`on_detach()`、`prompt_block(ctx)`、`status_badge(ctx)`、`panel_data(state, sdk)`、`can_use_action(ctx)`、`gate_global_action(ctx)`、`on_any_action(ctx)`、`hidden_actions(ctx)`、`on_tick(ctx, world, now)`、`on_output_fields(ctx, values)`、`guard_reply(ctx, raw)`、`transform_reply(ctx, raw)`、`intercept_vital(kind, value, ctx, action=None, meta="")`（`kind="tone_scale"` 或 `"desire_relief"`）、`on_command_event(ctx, text)`（接管 `/vw event <text>`）。

## 6. 锁安全与工程红线（必守）

1. **禁止在持锁钩子内重入修改状态**：在 `prompt_block`、`on_tick`、`@action`、`gate`、`on_output_fields` 等接收 `TurnContext` / `ActionContext` 的同步或回合钩子里，**严禁**调用 `await ctx.sdk.update_state(...)`（会与外层会话锁死锁）！
   - 一律通过 **暂存接口** 修改当前会话状态：
     - `ctx.bucket`：写入持久化的 `state.ext_data[ext_id]` 字典；
     - `ctx.adjust(energy=..., loneliness=..., curiosity=..., affect=..., valence=..., boredom=...)`：自动夹紧到 `[0, 1]`；
     - `ctx.remember(text, kind="scene|relation|event|inner|interaction", weight=0.4)`；
     - `ctx.log_event(kind, detail)`；
     - `ctx.queue_say(text)` / `ctx.queue_image(source)` / `ctx.queue_card(title, desc, url)`；
     - `ctx.delay_sleep(minutes)` / `ctx.relieve_sleep_pressure(amount)`。
   - `await sdk.update_state(session_id, mutate)` **仅允许**在独立后台任务或 `@web_route` 路由中调用。
2. **存储与日志隔离**：
   - KV 持久化必须用 `await sdk.kv_get(key, default)` / `await sdk.kv_set(key, value)` / `await sdk.kv_delete(key)`（自动按 `ext:<ext_id>:<key>` 命名空间隔离）。
   - 增量读取事件日志用 `await sdk.query_events(after_id=last_id, limit=100)`，严禁直接读写主插件 SQLite 连接。
3. **模型与外部请求**：
   - 调 LLM 用 `await sdk.generate(session_id, system_prompt=..., prompt=..., slot="helper")`，可选 `slot`：`helper`、`creator`、`llm`、`event`、`judge`、`consolidate`。
   - 任何外部 HTTP 请求必须使用异步客户端并带超时，严禁阻塞事件循环或打印 token/密钥。

## 7. Agent 落地流程

1. 先调用 `vw_plugin_read` 查看已有草稿，避免重复实现；
2. 调用 `vw_plugin_draft` 写入完整文件（Solis v2 扩展可不传 `tool_name`），确保通过语法与规范校验；
3. 若 `vw_plugin_install` 可用则安装生效（安装后由用户或宿主确认触发加载）；未开启自装权限时，清晰告知主人在 WebUI Agent 页「插件草稿」里一键安装。
