"""Agent 配置迁移、Embedding 向量运行时装配、动作简述发现队列与插件工坊安装器。"""

from __future__ import annotations

from typing import Any
from ..core import action_discovery as action_discovery_policy
from ..core import plugin_forge as _forge_module
from ..core.config_index_queue import ConfigIndexHandler
from ..core.config_index_queue import ConfigIndexQueue
from ..core.embedding_index import TopicIndexQueue
from ..core.models import EmbeddingSpace
from ..core.ports import AstrBotEmbedding
from ..protocol import _cfg_bool
from ..protocol import _parse_action_discovery_reply
from ..protocol import _validated_action
from pathlib import Path
import json
import shutil
import time

from .component_base import PluginComponent


class PluginRuntimeWiring(PluginComponent):
    def _legacy_agent_seed(self) -> dict[str, Any]:
        """从插件配置里挑出「用户确实改过」的 agent 旧开关值。

        开关的 False＝没开，不算改过。模型的槽位不在这一趟里（见
        :meth:`_configured_agent_provider_id`：插件配置才是它的正主）。

        Returns:
            dict[str, Any]: 世界配置键 → 旧值；一个都没改过时是空字典。
        """
        config = getattr(self, "config", None)
        seed: dict[str, Any] = {}
        if config is None:
            return seed
        for name, legacy in self.AGENT_SWITCH_WORLD_KEYS:
            if _cfg_bool(config.get(legacy), False):
                seed[name] = True
        return seed

    def _clear_legacy_agent_config(self, *, reason: str) -> None:
        """把插件配置里那**五个** agent 旧开关重置回默认值并落盘。

        迁移把旧值读走之后它们就没用了，留着反而有害：用户哪天把世界配置的 agent
        段改回全默认，这些旧键又会被当成「刚改过」重新种子进来。世界配置里已经有
        设置时也要清，否则同样的洞照样存在。

        ``agent_provider_id`` **不在这一趟里**：它现在是"agent 用哪个模型"的正主
        （面板上可见），清了等于把用户选的模型删掉。

        这五个键在 ``_conf_schema.json`` 里标了 ``invisible``：宿主不会因为 schema
        里没有它们而在插件 init 之前就把旧值剪掉（那样迁移根本读不到），面板上也
        不显示。

        Args:
            reason: 写进日志的原因，说明这次为什么清。

        Returns:
            None
        """
        config = getattr(self, "config", None)
        if config is None:
            return
        try:
            for _name, legacy in self.AGENT_SWITCH_WORLD_KEYS:
                config[legacy] = False
            save = getattr(config, "save_config", None)
            if callable(save):
                save()
        except Exception as exc:
            self.logger.warning(
                f"[virtual_world] 清掉插件配置里的 agent 旧键失败（{reason}）：{exc}"
            )
            return
        self.logger.info(
            "[virtual_world] 已把插件配置里的 agent 旧键重置回默认（"
            + reason
            + "）：这六个键已经搬进世界配置，面板上也不再显示。"
        )

    def _migrate_agent_config_into_world(self) -> None:
        """把老插件配置里的 agent **开关**值一次性搬进世界配置（幂等）。

        只有「世界配置的 agent 段还是出厂默认」**且**「插件配置里确实有非默认值」
        才写盘；写的是盘上那份原始世界配置，只有 agent 段按种子改写，其余段不做任何
        语义改动（和编辑器保存一样会走一次 ``parse_world`` 规范化，它给出的提醒都写
        进日志）。世界配置里已有任何非默认值就直接返回，绝不回写覆盖用户的改动；插件
        配置里没有非默认值时也不写盘。

        **模型槽位（``provider_id``）不参与这趟迁移**：它属于插件配置，世界配置里
        那个老值只是回退（见 :meth:`_configured_agent_provider_id`），既搬不走也清不掉。

        两条路径都会把插件配置里的五个旧开关重置回默认并落盘（见
        :meth:`_clear_legacy_agent_config`）：旧值留着，等世界配置被改回全默认之后
        会被重新种子回来。

        Returns:
            None
        """
        try:
            agent = self.engine.world.agent
        except Exception:
            return
        # 世界配置里已经有非默认值 → 世界一个字节都不写（幂等，同时保护用户的改动）
        world_has_values = False
        for name, _legacy in self.AGENT_SWITCH_WORLD_KEYS:
            if bool(getattr(agent, name, False)):
                world_has_values = True
                break
        seed = self._legacy_agent_seed()
        if world_has_values:
            if seed:
                self._clear_legacy_agent_config(
                    reason="世界配置里已经有 agent 设置，旧键留着以后会被重新种子"
                )
            return
        if not seed:
            return
        try:
            raw = self.store.raw_world()
        except Exception as exc:
            self.logger.warning(f"[virtual_world] agent 配置迁移读取世界配置失败：{exc}")
            return
        if not isinstance(raw, dict):
            return
        section = raw.get("agent")
        merged = dict(section) if isinstance(section, dict) else {}
        merged.update(seed)
        raw["agent"] = merged
        try:
            warnings = self.store.save_world(
                raw, reason="agent 配置从插件配置搬进世界配置"
            )
        except Exception as exc:
            self.logger.warning(f"[virtual_world] agent 配置迁移写入世界配置失败：{exc}")
            return
        for warning in warnings:
            self.logger.warning(f"[virtual_world] 配置提醒：{warning}")
        self.logger.info(
            "[virtual_world] 已把插件配置里的 agent 设置搬进世界配置："
            + "、".join(sorted(seed))
            + "（以后在「世界编辑器 → 设置 → Agent（自主能力）」里改）"
        )
        # 引擎手上的 world 还是迁移前那份，热加载一次让内存与盘上一致。
        try:
            self.engine.reload_config()
        except Exception as exc:
            self.logger.warning(f"[virtual_world] agent 配置迁移后热加载失败：{exc}")
        self._clear_legacy_agent_config(reason="agent 设置已经搬进世界配置")

    def _world_agent_config(self) -> Any:
        """世界配置里的 agent 段（读不到就返回 ``None``）。

        五个能力开关住在这里（世界编辑器里改）；**模型的槽位不住这里**——它是插件配置
        的 ``agent_provider_id``，这里那个 ``provider_id`` 只是老值的静默回退。

        Returns:
            ``AgentConfig`` 实例或 ``None``（引擎还没装好时）。
        """

        try:
            return self.engine.world.agent
        except Exception:
            return None

    def _configured_agent_provider_id(self) -> str:
        """agent 用哪个模型：**插件配置是正主**，世界配置里的老值是静默回退。

        用户裁定（m20632 第 1 条）：模型选择属于「插件配置」，不该搬到全局/世界配置里。
        回退保留是为了不丢掉用户这一轮在编辑器里选过的值——只读，绝不回写。

        Returns:
            配置里的 provider id；两处都空就是空串（后续级联回退接手）。
        """

        engine = getattr(self, "engine", None)
        registry = getattr(engine, "agent_executors", None)
        reg_pid = str(getattr(registry, "astrbot_provider_id", "") or "").strip()
        if reg_pid:
            return reg_pid
        config = getattr(self, "config", None)
        if config is not None:
            value = str(config.get("agent_provider_id") or "").strip()
            if value:
                return value
        agent = self._world_agent_config()
        return str(getattr(agent, "provider_id", "") or "").strip()

    def _provider_slots(self) -> dict[str, str]:
        """各个模型槽位现在指向哪个 Provider（只给 id，不含 key）。

        向导里要能一眼看出"哪个槽位还没配"——除 agent 之外这些槽位都还在 AstrBot
        的插件配置里，编辑器本身改不了，所以只做展示 + 告诉用户去哪配。
        """

        def show(value: str) -> str:
            return str(value or "").strip()

        return {
            "llm": show(self.llm_provider_id) or "（跟会话默认）",
            "helper": show(self.helper_provider_id) or "（跟看图模型）",
            "judge": show(self.judge_provider_id) or "（跟打杂模型）",
            "vision": show(self.vision_provider_id) or "（不转述图片）",
            "creator": show(self.creator_provider_id) or "（跟插件用模型）",
            "event": show(self.event_provider_id) or "（跟打杂模型）",
            "consolidate": show(self.consolidate_provider_id) or "（跟打杂模型）",
            # agent 模型：插件配置里的 agent_provider_id 是正主（世界配置里那个老值
            # 只是静默回退），留空时的级联回退（agent → 主模型 → 会话）由 WP4 做
            "agent": show(self._configured_agent_provider_id()) or "（跟插件用模型）",
            "embedding": show(self.embedding_provider_id) or "（关闭语义检索）",
        }

    def agent_settings(self) -> dict[str, Any]:
        """agent 相关配置的只读快照（WP8 调试输出、B3 消费用）。

        **字段存在 ≠ 能力开启**：这里只把用户配了什么原样读回来，真正的
        工具注册与任务创建在 B3——本包不实现执行器，也不拿这些值做任何决策。
        ``agent_provider_id`` 返回**插件配置**里的原文（留空时回退到世界配置里的老值，
        两处都空就是空串），空串到会话模型的级联回退留给 WP4，不在这里解析。

        键名沿用 agent 的**调试快照输出契约**（``agent_provider_id`` / 五个
        ``agent_*`` 开关）：它们以前就是这名字，改了会打断调试页与快照测试。
        值的来源是「模型在插件配置、五个开关在世界配置」，键名不变。

        Returns:
            恰好七个键的只读字典：``agent_provider_id``、``embedding_provider_id``
            与五个 ``agent_*`` 开关。
        """

        agent = self._world_agent_config()
        settings: dict[str, Any] = {
            # 模型的槽位在插件配置里；世界配置里那个老值是静默回退
            "agent_provider_id": self._configured_agent_provider_id(),
            # embedding 仍住在插件配置里
            "embedding_provider_id": str(self.embedding_provider_id),
        }
        for name, legacy in self.AGENT_SWITCH_WORLD_KEYS:
            settings[legacy] = bool(getattr(agent, name, False))
        return settings

    async def resolve_agent_provider_id(
        self, session_id: str | None = None
    ) -> dict[str, str]:
        """agent 模型的级联回退（只读）：agent → 插件用主模型 → 当前会话模型。

        三级都问不到就落到 ``none`` 并给出中文原因。这里只回答「该用哪个 id」，
        实例在不在由 :meth:`get_provider_instance` 回答——B0 不做执行器。

        Args:
            session_id: 会话号；第三级回退要用它问宿主当前用的是哪个模型。

        Returns:
            ``{"id", "source", "reason"}``；``source`` 取
            ``agent`` / ``llm`` / ``session`` / ``none``，解析不到时 ``id`` 是空串。
        """

        def text(value: Any) -> str:
            return str(value or "").strip()

        # agent 模型槽位住在插件配置里（``agent_provider_id``）；世界配置里那个老值
        # 只是静默回退，让这一轮在编辑器里选过模型的用户不掉配置
        configured = text(self._configured_agent_provider_id())
        if configured:
            return {"id": configured, "source": "agent", "reason": ""}
        fallback = text(getattr(self, "llm_provider_id", ""))
        if fallback:
            return {"id": fallback, "source": "llm", "reason": ""}
        session = text(session_id)
        if not session:
            return {
                "id": "",
                "source": "none",
                "reason": (
                    "agent 模型没配，插件用主模型也没配，又不知道是哪个会话，"
                    "问不到会话默认模型"
                ),
            }
        context = getattr(self, "context", None)
        getter = getattr(context, "get_current_chat_provider_id", None)
        if not callable(getter):
            return {
                "id": "",
                "source": "none",
                "reason": "宿主不支持 get_current_chat_provider_id，取不到当前会话模型",
            }
        try:
            current = text(await getter(session))
        except Exception as exc:
            return {"id": "", "source": "none", "reason": f"取当前会话模型失败：{exc}"}
        if not current:
            return {"id": "", "source": "none", "reason": "当前会话没有可用的模型"}
        return {"id": current, "source": "session", "reason": ""}

    def resolve_embedding_provider_id(self) -> dict[str, str]:
        """embedding 供应商解析（只读、单级）：没配就是 ``none``。

        语义检索的门槛是显式配置：这里的 ``none`` 是明确原因说明，不是「猜一个」——
        空串也绝不拿插件用主模型去顶。

        Returns:
            ``{"id", "source", "reason"}``；``source`` 取 ``embedding`` 或 ``none``。
        """

        configured = str(getattr(self, "embedding_provider_id", "") or "").strip()
        if not configured:
            return {
                "id": "",
                "source": "none",
                "reason": (
                    "未配置 embedding 供应商（配置项 embedding_provider_id 是空的），"
                    "语义检索关闭"
                ),
            }
        return {"id": configured, "source": "embedding", "reason": ""}

    def get_provider_instance(self, provider_id: str) -> Any | None:
        """按 id 取宿主 Provider 实例（只读）：取不到一律 ``None``，**不抛异常**。

        当心别 await 错对象：``Context.get_provider_by_id``（``star/context.py:440``）
        是**同步**方法，宿主的 ``ProviderManager.get_provider_by_id`` 才是 async。
        """

        wanted = str(provider_id or "").strip()
        if not wanted:
            return None
        context = getattr(self, "context", None)
        getter = getattr(context, "get_provider_by_id", None)
        if not callable(getter):
            return None
        try:
            return getter(wanted)
        except Exception:
            return None

    @staticmethod
    def _embedding_public_info(provider: Any) -> dict[str, str]:
        """embedding 供应商的公开信息：**只抽 id 与显示名**，绝不碰 key / base。"""

        config = getattr(provider, "provider_config", None)
        config = config if isinstance(config, dict) else {}
        provider_id = str(config.get("id") or "").strip()
        if not provider_id:
            try:
                provider_id = str(provider.meta().id or "").strip()
            except Exception:
                provider_id = ""
        if not provider_id:
            return {}
        label = str(config.get("name") or config.get("display_name") or "").strip()
        return {"id": provider_id, "label": label or provider_id}

    @staticmethod
    def _embedding_model_name(provider: Any) -> str:
        """宿主供应商的模型名（只读）：常见三个位置，取不到回空串。"""

        for attr in ("model_name", "model"):
            value = str(getattr(provider, attr, "") or "").strip()
            if value:
                return value
        config = getattr(provider, "provider_config", None)
        config = config if isinstance(config, dict) else {}
        return str(config.get("embedding_model") or "").strip()

    def _note_embedding_problem(self, message: str, *, level: str = "warning") -> None:
        """记一条中文日志：装配失败只降级，**绝不让插件启动失败**。

        ``level="info"`` 用于"宿主还没登记供应商"这种启动期时序问题：插件加载比
        供应商登记早，第一轮必然拿不到实例，之后 ``/state`` 会自己重试（见
        :meth:`_embedding_runtime_view`）。这种情况打 WARN 只会让人以为配置坏了。
        """

        logger = getattr(self, "logger", None)
        if logger is None:
            return
        emit = getattr(logger, "info" if level == "info" else "warning", None)
        if not callable(emit):
            return
        try:
            emit(f"[virtual_world] {message}")
        except Exception:
            pass

    def _assemble_embedding_runtime(self) -> tuple[Any, Any]:
        """装配 ``(embedding_runtime, topic_index_queue)``；失败一律 ``(None, None)``。

        装配规则（B1/WP4 §10.8）：

        1. 供应商解析拿不到（``none``）→ 两个注入参数都传 ``None``，
           B1 保持关闭，行为与今天**逐字节相同**；
        2. 拿到了 → ``AstrBotEmbedding(provider, provider_id=<宿主供应商 id>)``；
        3. ``get_dim()`` 拿不到正整数维度 → 回退两个 ``None``（**不许猜维度**：
           猜错会让之后所有相似度都算错）；
        4. ``EmbeddingSpace(provider_id=<宿主 id>, model=<宿主模型名，取不到就用 id>,
           dim=dim)`` → ``TopicIndexQueue(self.db, provider_id=<宿主 id>, space=space)``
           → 两个都返回去注入引擎构造。

        全过程只读：不写库、不发向量化请求、不改配置；任何异常都降级成
        ``(None, None)`` 并记一条中文日志。
        """

        self._embedding_assembly_problem = ""
        self._embedding_adapter = None
        self._embedding_space = None
        self._embedding_model = ""
        self._embedding_dim = 0
        self._embedding_dim_source = ""
        try:
            resolved = self.resolve_embedding_provider_id()
            provider_id = resolved["id"]
            if not provider_id:
                return None, None
            provider = self.get_provider_instance(provider_id)
            adapter = AstrBotEmbedding(provider, provider_id=provider_id)
            if provider is None:
                self._embedding_assembly_problem = (
                    f"配置了 embedding 供应商 {provider_id}，但宿主里取不到它的实例"
                    "（可能已被改名或删除；插件加载早于供应商登记时也会这样，稍后会自动重试），"
                    "语义检索保持关闭"
                )
                # 启动期时序：插件比宿主供应商登记早，这一轮必然拿不到实例
                self._note_embedding_problem(self._embedding_assembly_problem, level="info")
                return None, None
            try:
                dim = int(adapter.get_dim())
            except Exception as exc:
                self._embedding_assembly_problem = (
                    f"问不到 embedding 供应商 {provider_id} 的向量维度（{exc}），"
                    "语义检索保持关闭（不猜维度）"
                )
                self._note_embedding_problem(self._embedding_assembly_problem)
                return None, None
            model = self._embedding_model_name(provider) or provider_id
            space = EmbeddingSpace(provider_id, model, dim)
            queue = TopicIndexQueue(self.db, provider_id=provider_id, space=space)
            self._embedding_adapter = adapter
            self._embedding_space = space
            self._embedding_model = model
            self._embedding_dim = dim
            # 维度是问 get_dim() 来的，还是读供应商配置来的（用户 m26700：宿主不一定实现 get_dim）
            self._embedding_dim_source = str(getattr(adapter, "dim_source", "") or "")
            # 装好就往引擎里推一份：tick 里的批量索引（``_drive_topic_index``）读的是
            # 引擎自己那两个字段，光在这里返回是不够的（见 :meth:`_install_embedding_runtime`）
            self._install_embedding_runtime(adapter, queue)
            return adapter, queue
        except Exception as exc:
            self._embedding_assembly_problem = (
                f"装配语义检索运行时失败（语义检索保持关闭）：{exc}"
            )
            self._note_embedding_problem(self._embedding_assembly_problem)
            return None, None

    def _install_embedding_runtime(self, runtime: Any, queue: Any) -> None:
        """把装配好的运行时装到引擎上（**这一步才是真点亮**）。

        为什么需要它：宿主登记供应商比插件 ``__init__`` 晚。``main.py`` 装配那次
        常常拿到 ``(None, None)``，而引擎构造只收一次这两个参数——不补安装的话，
        ``/embedding/status`` 会（靠 :meth:`_embedding_runtime_view` 当场重试）报
        ``configured=True``，可 tick 里的批量索引一直拿着 ``None`` 空转，
        队列永远停在 pending（真机自检就是这么翻车的）。

        只在引擎已经存在时写；初始化阶段还没造引擎，就等构造注入那一步带走。
        任何异常都吞掉：装不上不该让插件起不来。
        """

        engine = getattr(self, "engine", None)
        if engine is None:
            return
        try:
            engine.embedding_runtime = runtime
            engine.topic_index_queue = queue
        except Exception as exc:
            self._note_embedding_problem(f"把语义检索运行时装到引擎上失败：{exc}")

    def _retry_embedding_assembly(self) -> None:
        """宿主供应商晚挂上时补一次装配（tick 循环每拍问一次，30 秒最多试一次）。

        装配是只读且便宜的（一次 dict 查找 + 问一次维度），但宿主没挂上时
        ``_note_embedding_problem`` 会记日志——所以节流，别把日志刷满。
        装成功就缓存 + 推给引擎，之后这里直接返回。
        """

        if getattr(self, "_embedding_runtime", None) is not None:
            return
        if not self.resolve_embedding_provider_id()["id"]:
            return
        now = time.time()
        if now - float(getattr(self, "_embedding_assembly_retry_at", 0.0) or 0.0) < 30.0:
            return
        self._embedding_assembly_retry_at = now
        runtime, queue = self._assemble_embedding_runtime()
        if runtime is None or queue is None:
            return
        self._embedding_runtime = runtime
        self._topic_index_queue = queue

    def _embedding_runtime_view(self) -> dict[str, Any]:
        """状态 / 清理端点看到的当前装配结果（只读）。

        缓存里没有成功结果时**当场重试一次**：插件 ``__init__`` 时宿主可能还没把
        provider 挂上。失败不缓存，所以重试只可能把成功结果补上；重试成功就顺手
        缓存并推给引擎（:meth:`_install_embedding_runtime`）；未配置时这里
        只看配置，**不做任何实例查找**。
        """

        resolved = self.resolve_embedding_provider_id()
        runtime = getattr(self, "_embedding_runtime", None)
        queue = getattr(self, "_topic_index_queue", None)
        if resolved["id"] and runtime is None:
            runtime, queue = self._assemble_embedding_runtime()
            if runtime is not None and queue is not None:
                # 重试成功就缓存（装配内部已推给引擎）：下一个端点调用不再问一次宿主
                self._embedding_runtime = runtime
                self._topic_index_queue = queue
        return {
            "resolved": resolved,
            "runtime": runtime,
            "queue": queue,
            "problem": str(getattr(self, "_embedding_assembly_problem", "") or ""),
            "space": getattr(self, "_embedding_space", None),
            "model": str(getattr(self, "_embedding_model", "") or ""),
            "dim": int(getattr(self, "_embedding_dim", 0) or 0),
        }

    def _embedding_provider_choices(self) -> list[dict[str, str]]:
        """宿主里登记的全部 embedding 供应商（只抽 id 与显示名）。"""

        context = getattr(self, "context", None)
        getter = getattr(context, "get_all_embedding_providers", None)
        found: list[Any] = []
        if callable(getter):
            try:
                raw = getter()
            except Exception:
                raw = None
            if isinstance(raw, dict):
                found = list(raw.values())
            elif isinstance(raw, (list, tuple)):
                found = list(raw)
        choices: list[dict[str, str]] = []
        seen: set[str] = set()
        for provider in found:
            info = self._embedding_public_info(provider)
            if info and info["id"] not in seen:
                seen.add(info["id"])
                choices.append(info)
        return choices

    def _action_discovery_queue(self) -> ConfigIndexQueue:
        """插件自己的配置整理队列（懒建、只有 A5 用；队列内部不起定时器）。

        `db` 给的是 ``AsyncDatabase``（`ConfigIndexQueue` 两种协议都认）。处理器只有
        一个：`action_discovery`，模型槽位走既有的 `consolidate`（**不新增配置项**）。
        """

        queue = getattr(self, "_config_index_queue", None)
        if queue is None:
            queue = ConfigIndexQueue(
                self.db,
                handlers=[self._action_discovery_handler()],
                owner="actions",
            )
            self._config_index_queue = queue
        return queue

    def _action_definition(self, action_id: str) -> dict[str, Any] | None:
        """从**当前配置**里取一条动作的原始定义（找不到 / 停用了回 ``None``）。

        三处都找：用户配置的 `actions`、内置默认、扩展带来的动作。找不到就是
        "这条动作没了"——队列会把在跑的作业作废（`build_input` 返回 None 的语义）。

        **这里返回的是原始 dict**（队列的指纹要用它，因为认领时重读的也是原始 dict，
        两边形状必须一致）；判断"要不要重排"另走 :meth:`_action_view_definition`。
        """

        key = str(action_id or "").strip()
        if not key:
            return None
        try:
            raw = self.store.raw_world()
        except Exception:
            raw = {}
        for item in list((raw or {}).get("actions") or ()):
            if isinstance(item, dict) and str(item.get("id") or "") == key:
                return item if bool(item.get("enabled", True)) else None
        try:
            for item in list(self.extension_host.actions() or ()):
                if isinstance(item, dict) and str(item.get("id") or "") == key:
                    return item
        except Exception:
            pass
        return None

    def _action_view_definition(self, action_id: str) -> Any:
        """同一动作的**校验后定义**（`ActionDef`），给"要不要重排"这一类判断用。

        为什么不能拿原始 dict 判：A3 的 `discovery_input_hash` / `needs_refresh` 只收
        "载荷里出现过的字段"，而校验后的定义会补上默认值（`tool_names=[]` 之类）——
        同一份动作两种形状算出来的指纹**必然不同**，于是刚整理好的动作下次保存又被判
        "需要重排"、`/actions/discovery` 也一直把它列成"缺简述"。判断与视图统一用
        引擎里那份（`world.action_map()`），写回与队列指纹仍用原始 dict。
        """

        key = str(action_id or "").strip()
        if not key:
            return None
        try:
            return self.engine.world.action_map().get(key)
        except Exception:
            return None

    def _action_discovery_handler(self) -> ConfigIndexHandler:
        """`action_discovery` 处理器：入队判据、指纹、锁、生成全在这一处声明。"""

        async def generate(payload, *, kind, target_id, model_slot):
            """调打杂 / 整理模型，产出 A3 允许写的那几个字段（坏输出回 None → 计一次失败）。"""

            definition = self._action_definition(target_id)
            if not definition:
                return None
            prompt = self._action_discovery_prompt(definition, payload)
            reply = await self.engine._ask_consolidate("", prompt[0], prompt[1])
            if not reply:
                return None
            parsed = _parse_action_discovery_reply(reply)
            if not parsed:
                return None
            return {key: value for key, value in parsed.items()
                    if key in action_discovery_policy.ALLOWED_WRITE_FIELDS}

        return ConfigIndexHandler(
            kind=self.ACTION_DISCOVERY_KIND,
            input_fields=tuple(action_discovery_policy.DISCOVERY_INPUT_FIELDS),
            allowed_fields=tuple(action_discovery_policy.ALLOWED_WRITE_FIELDS),
            generator_version=action_discovery_policy.DISCOVERY_GENERATOR_VERSION,
            model_slot="consolidate",
            build_input=self._action_definition,
            generate=generate,
            current_fingerprint=self._action_discovery_fingerprint,
            locked_fields=self._action_discovery_locked_fields,
        )

    def _action_discovery_fingerprint(self, action_id: str) -> str:
        """这条动作现在的权威指纹（排队期间又改过 → 队列把迟到结果丢掉）。

        用**校验后的定义**算：A3 存进 `discovery.input_hash` 的就是这个口径，两边一致
        才比得出来（拿原始 dict 算会永远对不上，见 :meth:`_action_view_definition`）。
        """

        definition = self._action_view_definition(action_id)
        if not definition or not bool(getattr(definition, "enabled", True)):
            # 停用的动作等于"没了"：在跑的作业会被作废，没有"现在的指纹"可言
            return ""
        try:
            return str(action_discovery_policy.discovery_input_hash(definition) or "")
        except Exception:
            return ""

    def _action_discovery_locked_fields(self, action_id: str) -> tuple[str, ...]:
        """人工锁住的字段（交给队列**早点扣掉**，不必等落配置才发现写不进去）。"""

        definition = self._action_view_definition(action_id)
        if not definition:
            return ()
        try:
            return tuple(
                field
                for field in action_discovery_policy.LOCKABLE_FIELDS
                if action_discovery_policy.is_locked(definition, field)
            )
        except Exception:
            return ()

    @staticmethod
    def _action_discovery_prompt(
        definition: dict[str, Any], payload: dict[str, Any]
    ) -> tuple[str, str]:
        """给整理模型的两段话（纯字符串，不含密钥；坏输入也不抛）。

        索引文本要说清"她要能一眼判断这条动作现在能不能用"，所以**代码先算出硬约束**
        （`system_constraints`：停用 / 地点 / 工具 / 指令 / 时长 / 状态槽…），模型只负责
        把它写成人话——不让模型去猜约束，是 A3 §"无法安全简述"口径的地基。
        """

        from ..core.action_discovery import system_constraints

        constraints = []
        try:
            constraints = list(system_constraints(definition) or ())
        except Exception:
            constraints = []
        system = (
            "你在给一个虚拟世界角色的动作清单写简述。只输出一个 JSON 对象，不要解释。\n"
            "字段：summary（一句话，≤40 字，说明这个动作是做什么的）、"
            "when_to_use（什么时候用得上，一句话）、"
            "key_constraints（字符串数组，最多 3 条，必须是给定的硬约束里的人话说法）、"
            "tags（字符串数组，最多 4 个短词）、"
            "detail_policy（只能是 auto / always / on_demand 三选一）。\n"
            "禁止编造硬约束里没有的限制；不许把约束写反；拿不准就少写。"
        )
        lines = [f"动作 id：{definition.get('id') or ''}", f"名字：{definition.get('name') or ''}"]
        desc = " ".join(str(definition.get("description") or "").split())
        if desc:
            lines.append(f"完整说明：{desc[:600]}")
        if constraints:
            lines.append("硬约束（只能照这些写，不能加别的）：" + "；".join(constraints[:8]))
        inputs = {
            key: payload.get(key)
            for key in ("category", "llm_level", "scope", "target_type", "duration")
            if payload.get(key) not in (None, "", [], {})
        }
        if inputs:
            lines.append("其它字段：" + json.dumps(inputs, ensure_ascii=False))
        return system, "\n".join(lines)

    async def _sync_action_discovery(
        self, before: dict[str, Any], after: dict[str, Any]
    ) -> dict[str, int]:
        """保存世界配置之后：把"派生信息该重算"的动作排队、把没了/停用的立即作废。

        ``before`` / ``after`` 是**保存前后**的原始世界配置（`store.raw_world()` 那种 dict）。
        返回 ``{'queued': n, 'invalidated': m, 'skipped': k}``——调用方把它当人话报回去。

        两段式：**先纯比较算出"要做什么"**（只改图标 / 排序的那种保存连队列都不建、
        一次库调用都不发），再执行。**任何失败都只记日志**：保存本身绝不该因为整理队列
        失败而失败（用户点了保存就必须保存成功）。
        """

        outcome = {"queued": 0, "invalidated": 0, "skipped": 0}

        def index(world: dict[str, Any]) -> dict[str, dict[str, Any]]:
            found: dict[str, dict[str, Any]] = {}
            for item in list((world or {}).get("actions") or ()):
                if isinstance(item, dict) and str(item.get("id") or ""):
                    found[str(item["id"])] = item
            return found

        was, now = index(before), index(after)
        to_queue: list[str] = []
        to_drop: list[str] = []
        for action_id, item in now.items():
            if not bool(item.get("enabled", True)):
                # 停用 = 立刻失效（不是等过期）；从未排过队的自然什么都不用做
                if was.get(action_id) is not None:
                    to_drop.append(action_id)
                outcome["skipped"] += 1
                continue
            previous = was.get(action_id)
            # 只比较影响派生信息的字段（A3 的 25 个权威字段）：指纹没变就不入队。
            # **两份原始 dict 都先校成定义再比**：A3 的指纹只收"载荷里出现过的字段"，
            # 同一个动作拿原始 dict 和拿校验后的定义算出来的指纹必然不同（校验会补默认值），
            # 混着用会让刚整理好的动作下次保存又被判"要重排"（A6 的接线报告里踩过）。
            previous_def = _validated_action(previous) if previous is not None else None
            current_def = _validated_action(item)
            try:
                changed = (
                    previous is None
                    or previous_def is None
                    or current_def is None
                    or action_discovery_policy.discovery_input_hash(previous_def)
                    != action_discovery_policy.discovery_input_hash(current_def)
                )
            except Exception:
                changed = True
            if not changed:
                outcome["skipped"] += 1
                continue
            try:
                needs = action_discovery_policy.needs_refresh(
                    current_def if current_def is not None else item,
                    generator_version=action_discovery_policy.DISCOVERY_GENERATOR_VERSION,
                )
            except Exception:
                needs = True
            if not needs:
                outcome["skipped"] += 1
                continue
            to_queue.append(action_id)
        for action_id in was:
            if action_id not in now:
                to_drop.append(action_id)
        if not to_queue and not to_drop:
            return outcome

        try:
            queue = self._action_discovery_queue()
        except Exception as exc:
            self.logger.warning(f"动作整理队列建不出来（保存照常）：{exc}")
            return outcome
        for action_id in to_drop:
            try:
                outcome["invalidated"] += int(
                    await queue.invalidate(
                        kind=self.ACTION_DISCOVERY_KIND, target_id=action_id
                    )
                    or 0
                )
            except Exception as exc:
                self.logger.warning(f"作废动作整理作业失败（{action_id}）：{exc}")
        for action_id in to_queue:
            item = now.get(action_id) or {}
            try:
                # 唯一键 (kind, target_id, input_hash) 天然去重：批量保存/重复保存不会排两次
                queued = await queue.enqueue(
                    self.ACTION_DISCOVERY_KIND,
                    action_id,
                    payload=item,
                    source_revision=str(item.get("source_revision") or ""),
                )
            except Exception as exc:
                self.logger.warning(f"动作整理入队失败（{action_id}）：{exc}")
                continue
            outcome["queued"] += 1 if queued else 0
        return outcome

    def _action_sources(self) -> dict[str, str]:
        """每个动作**是谁给的**：world（自己配的）/ builtin（内置回退）/ extension（扩展包）。

        为什么不问运行时那一份：运行时视图里三种来源已经混在一起了，只看它永远解释不了
        "为什么总数对不上"（复核方案 §10.10 / CNT01）。这里以**原始配置 + 扩展清单**为底，
        再补上"只在运行时存在、配置里没有"的特殊动作。
        """

        sources: dict[str, str] = {}
        try:
            raw = self.store.raw_world() or {}
        except Exception:
            raw = {}
        for item in list(raw.get("actions") or ()):
            if isinstance(item, dict) and item.get("id"):
                sources[str(item["id"])] = "builtin" if item.get("builtin") else "world"
        try:
            for item in self.engine.extensions.actions():
                action_id = str(item.get("id") or "")
                if action_id:
                    # 撞名的以配置为准：扩展不该悄悄盖掉用户自己那份
                    sources.setdefault(action_id, "extension")
        except Exception:
            pass
        try:
            for action_id in (self.engine.world.action_map() or {}):
                sources.setdefault(str(action_id), "runtime")
        except Exception:
            pass
        return sources

    async def _action_discovery_report(self) -> dict[str, Any]:
        """缺失补齐清单 + **来源/状态对账**（只读，坏输入也不抛）。

        ``total`` 与 ``ready + missing`` 一定对得上；而"按来源拆分"的计数是**另一根轴**，
        两者不该相加——报告里写清这一点，才不会又出现"报告说 73、界面说 70"这种对不上的账。
        """

        report: dict[str, Any] = {
            "ok": True,
            "kind": self.ACTION_DISCOVERY_KIND,
            "generator_version": action_discovery_policy.DISCOVERY_GENERATOR_VERSION,
            "total": 0,
            "ready": 0,
            "missing": [],
            "locked": 0,
            "queue": {},
            "note": "",
            # —— P0-2 新增：来源/状态对账 ——
            # 来源轴只数**启用的**（total == sum(sources) 才对得上）；全部另给 sources_all。
            "sources": {"world": 0, "builtin": 0, "extension": 0, "runtime": 0},
            "sources_all": {"world": 0, "builtin": 0, "extension": 0, "runtime": 0},
            "total_all": 0,
            "enabled": 0,
            "disabled": 0,
            "missing_or_stale": 0,
            "unsupported_or_readonly": 0,
            "source_of": {},
            "overlaps": (
                "来源计数与 ready/missing 是两根轴：同一个动作既算在某个来源里，也算在 ready 或 missing 里，"
                "所以两边不相加。"
            ),
        }
        sources = self._action_sources()
        # 一律走**校验后的定义**（`world.action_map()`）：指纹与 needs_refresh 的口径
        # 与 A3 落盘时一致，否则刚整理好的动作会被永远列成"缺简述"。
        views: dict[str, Any] = {}
        try:
            views = dict(self.engine.world.action_map() or {})
        except Exception:
            views = {}
        # 全部（含停用）先按来源摊开：raw 里停用的动作可能根本不在 action_map 里
        for action_id, source in sources.items():
            if source in report["sources_all"]:
                report["sources_all"][source] += 1
        report["total_all"] = len(sources)
        for action_id, view in views.items():
            source = sources.get(str(action_id), "runtime")
            report["source_of"][str(action_id)] = source
            if not bool(getattr(view, "enabled", True)):
                continue
            report["enabled"] += 1
            report["total"] += 1
            if source in report["sources"]:
                report["sources"][source] += 1
            discovery = action_discovery_policy.discovery_of(view)
            if bool(getattr(discovery, "locked", False)):
                report["locked"] += 1
            try:
                needs = action_discovery_policy.needs_refresh(
                    view, generator_version=action_discovery_policy.DISCOVERY_GENERATOR_VERSION
                )
            except Exception:
                needs = True
            if not needs:
                report["ready"] += 1
                continue
            # 扩展提供的动作**写不回扩展源**：它是只读的，只能用派生存储（这里照实标出来）
            readonly = source == "extension"
            if readonly:
                report["unsupported_or_readonly"] += 1
            summary, needs_expand = action_discovery_policy.fallback_summary(view)
            report["missing"].append(
                {
                    "id": str(action_id),
                    "name": str(getattr(view, "name", "") or ""),
                    "status": str(getattr(discovery, "status", "") or "missing"),
                    "reason": (
                        "扩展提供的动作，源文件不可写（用派生存储）"
                        if readonly
                        else str(getattr(discovery, "status", "") or "missing")
                    ),
                    "source": source,
                    "readonly": readonly,
                    "fallback_summary": summary,
                    "needs_expand": bool(needs_expand),
                    "input_hash": self._action_discovery_fingerprint(str(action_id)),
                }
            )
        report["missing_or_stale"] = len(report["missing"])
        # 停用 = 全部 - 启用（扩展与运行时也含在内）：这样"配置里 76、报告 73"能解释了
        report["disabled"] = max(0, int(report["total_all"]) - int(report["enabled"]))
        try:
            queue = self._action_discovery_queue()
            report["queue"] = {
                "pending": int(await queue.pending_count(kind=self.ACTION_DISCOVERY_KIND) or 0),
                "last_error": str(getattr(queue, "last_error", "") or ""),
                "dropped_fields": list(getattr(queue, "dropped_fields", ()) or ()),
            }
        except Exception as exc:
            report["queue"] = {"pending": 0, "last_error": f"队列读不出来：{exc}"}
        # 自动整理的状态（用户 m29086）：页面要能说清"它自己什么时候会整理"，
        # 而不是只留一个要人点的按钮。
        try:
            report["auto_tidy"] = self.engine.auto_tidy_section()
        except Exception as exc:
            report["auto_tidy"] = {"enabled": False, "note": f"读不出来：{exc}"}
        if report["missing"]:
            report["note"] = (
                f"{len(report['missing'])} 个动作还没有可用的简述"
                "（聊天里她照样能做这些动作，只是清单里写得长一点）"
            )
        elif not report["total"]:
            report["note"] = "还没有任何动作"
        else:
            report["note"] = "所有动作都有简述了"
        return report

    @staticmethod
    def _plugin_host_dir() -> str:
        """宿主的插件目录（页面显示"装到哪去了"）。"""

        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_plugin_path

            return str(get_astrbot_plugin_path())
        except Exception:
            return ""

    async def _install_forged_plugin(
        self, path: Path, spec: dict[str, Any], dir_name: str
    ) -> dict[str, Any]:
        """插件工坊的安装端口：拷目录 → 让宿主加载 → 把动作写进世界配置。

        用户 m31581 的 L2 落点。三条安全口径：

        * 目标目录**必须是空位**，或者里面有一份 ``forge.json``（上一次她自己装的）——
          绝不去覆盖宿主里同名的别人的插件；
        * 只拷允许的后缀（:mod:`core.plugin_forge` 的白名单），不搬 ``data/`` 之类；
        * 加载失败就把刚拷进去的目录删掉，世界配置一个字都不改 —— 宁可"没装成"，
          也不留半个装不上的插件让宿主每次启动都报错。
        """

        if not dir_name or not str(dir_name).startswith("astrbot_plugin_"):
            return {"ok": False, "reason": f"插件目录名不合法：{dir_name}"}
        root = Path(self._plugin_host_dir() or "")
        if not str(root):
            return {"ok": False, "reason": "找不到宿主的插件目录（老版本 AstrBot？）"}
        target = root / dir_name
        if target.exists():
            if not (target / "forge.json").is_file():
                return {
                    "ok": False,
                    "reason": f"宿主里已经有 {dir_name} 了，而且不是她装的：不覆盖别人的插件",
                }
            shutil.rmtree(target, ignore_errors=True)
        copied: list[str] = []
        try:
            for item in sorted(path.rglob("*")):
                if not item.is_file():
                    continue
                rel = item.relative_to(path).as_posix()
                if rel == "plugin.json":
                    continue
                if _forge_module.safe_relpath(rel) is None:
                    continue
                dest = target / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(item.read_bytes())
                copied.append(rel)
            meta = {
                "made_by": "astrbot_plugin_virtual_world",
                "slug": path.name,
                "action_id": str(spec.get("id") or ""),
                "installed_at": time.time(),
            }
            (target / "forge.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            shutil.rmtree(target, ignore_errors=True)
            return {"ok": False, "reason": f"拷文件失败：{exc}"}

        manager = getattr(self.context, "_star_manager", None)
        if manager is None:
            shutil.rmtree(target, ignore_errors=True)
            return {"ok": False, "reason": "宿主没给出插件管理器，装不了（老版本 AstrBot）"}
        try:
            success, error = await manager.load(
                specified_dir_name=dir_name, ignore_version_check=True
            )
        except Exception as exc:
            shutil.rmtree(target, ignore_errors=True)
            return {"ok": False, "reason": f"加载插件时出错：{exc}"}
        if not success:
            shutil.rmtree(target, ignore_errors=True)
            return {
                "ok": False,
                "reason": f"宿主加载失败，已经退回（没留下半个插件）：{error or '未知错误'}",
            }

        if spec.get("id") and any(str(t or "").strip() for t in (spec.get("tool_names") or ())):
            added = self.engine.add_action_to_world(spec)
            if not added.get("ok"):
                return {
                    "ok": False,
                    "reason": f"插件装上了，但动作没挂上：{added.get('reason')}（插件目录 {dir_name} 还留着）",
                }
            return {
                "ok": True,
                "dir": dir_name,
                "action_id": added.get("action_id"),
                "action": dict(spec),
                "updated": bool(added.get("updated")),
                "files": copied,
                "warnings": list(added.get("warnings") or []),
            }
        return {
            "ok": True,
            "dir": dir_name,
            "kind": "solis_extension",
            "files": copied,
            "warnings": [],
        }
