"""/vw 子命令处理与 Agent / 账本 / 向量索引诊断报告生成器。"""

from __future__ import annotations

from typing import Any
from ..core import knowledge
from ..core.nickname import compute_nickname
from ..core.prompt import prompt_section_index
from ..protocol import _event_persona_id
from pathlib import Path
import json
import time

from .component_base import PluginComponent

SPACE_FINGERPRINT_UNBUILT = "未装配（还没有向量空间）"


class PluginDebugReports(PluginComponent):
    async def _cmd_event(self, event: AstrMessageEvent, rest: list[str]) -> str:
        """`/vw event [要发生的事]`：用户直接给她安排一件事。"""

        if not self._can_deliver_event(event):
            return "只有管理员可以投递事件（可以在全局设置里改成所有人）。"
        session_id = event.unified_msg_origin
        sub = (rest[0] if rest else "").lower()
        if sub in ("list", "列表"):
            overview = await self.engine.event_overview(session_id)
            lines = ["最近的事件线索："]
            rows = [item for item in (overview.get("threads") or []) if item.get("steps")]
            if not rows:
                lines.append("· 还没有发生过什么")
            for item in rows:
                mark = "进行中" if str(item.get("status")) == "open" else "已结束"
                lines.append(f"· [{mark}] {item.get('title') or '一件事'}")
                for step in list(item.get("steps") or [])[:4]:
                    lines.append(f"   - {step}")
            return "\n".join(lines)
        if sub in ("help", "用法", "?"):
            return (
                "/vw event <一句话>\n"
                "　给她安排一件「会发生的事」，她会自己决定怎么处理。\n"
                "　例子：/vw event 出门忘了带伞\n"
                "　/vw event list  看最近的事件线索"
            )
        text = " ".join(rest)
        # 先问一句扩展：有没有谁认领这条（例如「/vw event h」交给扩展起它自己的一段流程）
        handled = await self.extension_host.command_event(session_id, text)
        if handled is not None:
            return handled
        note = await self.engine.submit_event(session_id, text)
        # 成功（note 为空）时不回话：她马上就会在群里说这件事
        return note

    def _can_deliver_event(self, event: AstrMessageEvent) -> bool:
        """谁能用 `/vw event` 投递事件（默认只有管理员）。"""

        if self._can_admin(event):
            return True
        return str(getattr(self.engine.world.events, "event_actor", "admin") or "admin") == "all"

    async def _cmd_ability(self, event: AstrMessageEvent) -> str:
        overview = await self.engine.event_overview(event.unified_msg_origin)
        rows = overview.get("abilities") or {}
        if not rows:
            return "能力值没有启用。"
        detail = "、".join(
            f"{item.get('label')}{item.get('hint')}" for item in rows.values()
        )
        spent = overview.get("ability_spent_today") or {}
        if spent:
            detail += "\n今天已经变化：" + "、".join(
                f"{key} {value:+.3f}" for key, value in spent.items()
            )
        return f"她现在的本事：{detail}"

    async def _cmd_thread(self, event: AstrMessageEvent) -> str:
        overview = await self.engine.event_overview(event.unified_msg_origin)
        pending = overview.get("pending_help") or {}
        lines: list[str] = []
        if str(pending.get("state") or "") == "active":
            lines.append(f"她正在等群友拿主意：{pending.get('title') or '一件事'}")
        elif str(pending.get("state") or "") == "idle":
            lines.append(f"这件事还没解决，她没再提：{pending.get('title') or '一件事'}")
        rows = [item for item in (overview.get("threads") or []) if str(item.get("status")) == "open"]
        if not rows and not lines:
            return "她手头没有没完的事。"
        for item in rows:
            lines.append(f"· {item.get('title') or '一件事'}")
            for step in list(item.get("steps") or [])[:5]:
                lines.append(f"   - {step}")
            if item.get("pending_followup"):
                lines.append(f"   → 还有下一步：{item.get('pending_followup')}")
        return "\n".join(lines)

    async def _handle_nickname_command(self, event: AstrMessageEvent, rest: list[str]) -> str:
        sub = rest[0].lower() if rest else ""
        session_id = event.unified_msg_origin
        if not self.engine.is_enabled(session_id):
            return "这个会话还没有启用虚拟世界。"
        if not self._can_admin(event):
            return "只有管理员可以控制群名片。"
        text = " ".join(rest[1:]).strip()
        async with self.engine.session_state(session_id) as state:
            if sub in ("", "status", "状态"):
                node = self.engine.node(state.node_id)
                desired = compute_nickname(
                    self.engine.world, state, node, base=state.bot_base_nickname
                )
                lines = [
                    f"原名（base）：{state.bot_base_nickname or '（空，还没抓到）'}",
                    f"当前名片：{state.bot_current_nickname or '（未知）'}",
                    f"按当前状态应该显示：{desired or '（算不出来）'}",
                    f"状态：{state.state}　地点：{state.node_id}　改名冷却：{int(self.engine.world.nickname_sync.cooldown_seconds)} 秒",
                    f"锁定：{'是' if state.bot_nickname_locked else '否'}　"
                    f"按地点/状态改名片：{'开' if self.engine.world.nickname_sync.enabled else '关'}",
                ]
                if not desired:
                    lines.append(
                        "⚠ 算不出名片：去「全局设置 → Bot 名称」填一个名字，"
                        "或者在群名片同步里给当前状态/地点配一条文案。"
                    )
                return "\n".join(lines)
            if sub in ("lock", "锁定"):
                state.bot_nickname_locked = True
                return "已锁定群名片，不再自动修改。"
            if sub in ("unlock", "解锁"):
                state.bot_nickname_locked = False
                return "已解锁群名片，会随状态自动变化。"
            if sub in ("set", "设置"):
                if not text:
                    return "用法：/vw nickname set <文本>"
                state.bot_current_nickname = text
                state.bot_base_nickname = text
                state.bot_nickname_locked = True
                changed, failed, reason = await self._apply_card_to_group(session_id, text)
                if not changed:
                    return f"已记录为「{text}」并锁定，但改名片失败：{reason}"
                note = f"已把 {changed} 个群的群名片设为「{text}」并锁定。"
                if failed:
                    note += f"（{failed} 个没改成：{reason}）"
                return note
            if sub in ("reset", "重置"):
                state.bot_nickname_locked = False
                state.bot_current_nickname = state.bot_base_nickname
                if state.bot_base_nickname:
                    changed, failed, reason = await self._apply_card_to_group(
                        session_id, state.bot_base_nickname
                    )
                    if not changed:
                        return f"已解锁，但恢复原名失败：{reason}"
                    if failed:
                        return f"已解锁并改回原名（{changed} 个群，{failed} 个没改成：{reason}）"
                return "已恢复原名并解锁。"
        return "用法：/vw nickname status|lock|unlock|set <文本>|reset"

    async def _handle_debug_command(self, event: AstrMessageEvent, rest: list[str]) -> str:
        if not self._can_admin(event):
            return "只有管理员可以使用调试命令。"
        sub = rest[0].lower() if rest else "state"
        session_id = rest[1] if len(rest) > 1 else event.unified_msg_origin
        if sub in ("on", "开"):
            self.debug = True
            self.engine.debug = True
            return "调试模式已开启（接管详情与动作校验会写入日志）。"
        if sub in ("off", "关"):
            self.debug = False
            self.engine.debug = False
            return "调试模式已关闭。"
        if sub in ("state", "状态"):
            snapshot = await self.engine.snapshot(session_id)
            return json.dumps(snapshot, ensure_ascii=False, indent=2)
        if sub in ("plan", "计划"):
            state = await self.engine.load_state(session_id, cold_start=False)
            from ..core import planner as planner_module

            return planner_module.describe(state)
        if sub in ("stop", "停", "停下", "打断"):
            # 不依赖大模型的兜底：立刻停手 + 放弃剩下的安排
            stopped = await self.engine.interrupt(session_id, force=True)
            cleared = await self.engine.clear_plan(session_id)
            parts = []
            parts.append("停掉了手头的动作" if stopped else "她本来就没在做事")
            if cleared:
                parts.append("放弃了还没做的安排")
            return "，".join(parts) + "。"
        if sub in ("memories", "记忆"):
            # 默认只看**当前人格**那个桶（WP6 的 fail-closed 口径）。排查跨桶问题时
            # 在参数里显式写 all / 全部 / * 才看整张表——每行都印出人格桶，
            # 因为"无主"和"某个人格"是两回事，混着看最容易看错。
            everything = any(
                str(item).strip().lower() in ("all", "全部", "*") for item in rest[1:]
            )
            rows = self.engine.memory.db.query_memories(
                session_id=session_id,
                persona_id=None if everything else _event_persona_id(event),
                limit=20,
            )
            if not rows:
                return "（没有记忆）"
            return "\n".join(
                f"[{row['id']}] p={row.get('persona_id') or '无主'} "
                f"{row['scope']}/{row['node_id']} "
                f"w={row['weight']:.2f} {row['content']}"
                for row in rows
            )
        if sub in ("session", "会话"):
            ids = self.engine.enabled_session_ids()
            return "启用中的会话：\n" + "\n".join(f"· {item}" for item in ids)
        if sub in ("tools", "工具"):
            available = self.engine.available_tools()
            state = await self.engine.load_state(session_id, cold_start=False)
            allowed = self.engine.allowed_tool_names(state.node_id)
            return (
                f"当前位置 {state.node_id} 能用：{sorted(allowed)}"
                f"（= 通用工具 + 这里的动作绑定的工具）\n"
                f"AstrBot 已注册工具：{sorted(available)}"
            )
        if sub in ("prompt", "提示词"):
            return await self._prompt_report(session_id, "takeover")
        if sub in ("autoprompt", "自主提示词"):
            return await self._prompt_report(session_id, "autonomous")
        if sub in ("tick", "推进"):
            outcomes = await self.engine.tick()
            return "\n".join(
                f"{item.session_id}: {'; '.join(item.notes)} {item.messages}"
                for item in outcomes
            ) or "（无输出）"
        if sub in ("decide", "决策"):
            outcome = await self.engine.maybe_decide(session_id)
            if outcome is None:
                return "决策器跳过（未到间隔 / 正在忙）。"
            return f"{'; '.join(outcome.notes)} {outcome.messages}"
        if sub in ("agent", "能力", "智能体"):
            # B0/WP8b：agent 能力的只读观测（不发消息、不写库、不创建任务）
            return await self._agent_debug_report(session_id)
        if sub in ("knowledge", "经验", "知识"):
            # P3-1：经验账（只读；按当前会话的作用域列）
            try:
                rows = await self.db.call(
                    "list_capability_experiences", scope=session_id, limit=20
                )
            except Exception as exc:
                return f"经验账读不出来：{exc}"
            if not rows:
                return "这个会话里还没有攒下经验（做成一件事之后才会有候选）。"
            lines = [f"经验：{len(rows)} 条"]
            for row in rows:
                item = knowledge.from_row(row)
                if item is None:
                    continue
                label = knowledge.STATUS_LABELS.get(item.status, item.status)
                lines.append(
                    f"- {label}｜{item.situation}：{item.method}"
                    + (f"（注意：{item.limitations}）" if item.limitations else "")
                    + f"｜证据 {len(item.evidence)} 条｜v{item.revision}"
                )
            return chr(10).join(lines)
        if sub in ("assets", "资产"):
            report = self._growth_store().ownership()
            lines = [
                f"成长资产：{report.get('total', 0)} 条",
                "按来源：" + (", ".join(f"{k} {v}" for k, v in (report.get("by_source") or {}).items()) or "（空）"),
                report.get("note", ""),
            ]
            for row in (report.get("rows") or [])[:12]:
                lines.append(
                    f"- {row.get('asset_id')}｜v{row.get('version')}｜{row.get('source_label')}"
                    f"{'｜可被升级覆盖' if row.get('overwritable') else '｜本地所有'}"
                )
            return chr(10).join(lines)
        if sub in ("ledger", "经历", "经历账"):
            # E2/E3：今天到现在她都经历过什么（只读，账在 `daily_experiences`）
            return await self._debug_ledger_report(session_id)
        if sub in ("index", "索引", "整理"):
            # A4/A5/A6 + M4：动作说明整理队列、每轮能力索引的账、表情包向量
            return await self._debug_index_report()
        return (
            "用法：/vw debug on|off|state|plan|stop|memories|session|tools|prompt|autoprompt|tick"
            "|decide|agent|ledger|index"
            "（memories 默认只看当前人格那个桶，加 all 看整张表；"
            "agent 会列出最近调用了哪些工具；ledger 是今日经历账；index 是动作说明整理与能力索引）"
        )

    async def _debug_recent_runs(self, session_id: str, limit: int = 5) -> list[dict[str, Any]]:
        """最近几次工具调用（**只读**，倒序）；读不出来回空列表、绝不抛。

        数据来自 `event_log` 的 `tool_receipt`（每次调用都有一条，带 `detail.tool`），
        经 `core.timeline.build_agent_runs` 归一成"名字 / 状态 / 时间 / 摘要"。
        参数与正文不往调试输出里放：那里可能夹着地址或用户内容。
        """

        try:
            from ..core.timeline import build_agent_runs

            rows = await self.db.call(
                "list_agent_runs",
                session_id=session_id or None,
                limit=max(1, min(50, int(limit))),
            )
            return build_agent_runs(rows)
        except Exception:
            return []

    async def _debug_ledger_report(self, session_id: str) -> str:
        """`/vw debug ledger`：今日经历账 + 概览文本（只读）。"""

        engine = getattr(self, "engine", None)
        if engine is None:
            return "引擎还没起来，读不到经历账。"
        try:
            state = await engine.load_state(session_id, cold_start=False)
        except Exception as exc:
            return f"读不到这个会话的状态（{exc}）。"
        lines = ["【今天的经历账】"]
        try:
            rows = await self.db.call(
                "list_experiences",
                day=engine.world_day_key(),
                session_id=session_id,
                limit=20,
            )
        except Exception as exc:
            return f"经历账读不出来（{exc}）。"
        if not rows:
            lines.append("  今天还没有记录（动作有终态、工具拿到回执时才会写进来）。")
        else:
            lines.append(f"  今天记了 {len(rows)} 条（最近的在前）：")
            for row in rows:
                stamp = ""
                started = float(row.get("started_at") or 0.0)
                if started:
                    stamp = time.strftime("%H:%M", time.localtime(started))
                status = str(row.get("status") or "")
                label = {
                    "planned": "计划中",
                    "started": "进行中",
                    "succeeded": "已完成",
                    "failed": "没做成",
                    "cancelled": "取消了",
                    "paused": "暂停",
                    "unknown": "结果不确定",
                }.get(status, status or "未知")
                text = str(row.get("short_text") or row.get("activity_kind") or "一件事")
                note = str(row.get("result_summary") or "").strip()
                tail = f"（{note[:40]}）" if note else ""
                lines.append(f"    · {stamp} {text}：{label}{tail}")
        try:
            overview = await engine.daily_experience_overview(state)
        except Exception as exc:
            overview = ""
            lines.append(f"  概览算不出来（{exc}）")
        if overview:
            lines.append("")
            lines.append("【进提示词的那一段】")
            lines.extend(f"  {line}" for line in overview.splitlines())
        else:
            lines.append("  概览：还没到能成段的时候（没有经历 / 读不出来）")
        return "\n".join(lines)

    async def _debug_index_report(self) -> str:
        """`/vw debug index`：动作说明整理队列 + 每轮能力索引的账 + 表情包向量（只读）。"""

        lines = ["【动作说明整理（A4/A5/A6）】"]
        try:
            report = await self._action_discovery_report()
        except Exception as exc:
            report = {}
            lines.append(f"  读不出来（{exc}）")
        if report:
            queue = report.get("queue") or {}
            lines.append(f"  动作总数：{report.get('total')}｜已有简述：{report.get('ready')}")
            lines.append(f"  还缺简述：{len(report.get('missing') or [])}｜人工锁定：{report.get('locked')}")
            lines.append(
                f"  队列：压着 {queue.get('pending', 0)} 条"
                + (f"｜上次错误：{queue.get('last_error')}" if queue.get("last_error") else "")
            )
            dropped = queue.get("dropped_fields") or []
            if dropped:
                lines.append(f"  被丢掉的字段（像密钥的，不进指纹）：{'、'.join(str(x) for x in dropped)}")
        try:
            engine = getattr(self, "engine", None)
            batch = engine.config_index_debug() if engine is not None else {}
        except Exception:
            batch = {}
        if batch:
            lines.append(
                "  最近一批："
                + "，".join(
                    f"{key}={batch.get(key)}"
                    for key in ("scanned", "applied", "skipped", "failed", "stopped", "last_error")
                    if batch.get(key) not in (None, "", 0)
                )
            )
        lines.append("")
        lines.append("【每轮能力索引的账】")
        try:
            info = engine.capability_index_debug() if engine is not None else {}
        except Exception as exc:
            info = {}
            lines.append(f"  读不出来（{exc}）")
        if info:
            lines.append(
                f"  最近渲染：地点 {info.get('node_id') or '未知'}｜总数 {info.get('total')}"
                f"｜进了 {info.get('kept')}｜砍掉 {len(info.get('dropped') or [])}"
                f"｜{info.get('chars')} 字符（约 {info.get('approx_tokens')} token，上限 {info.get('max_chars')}）"
            )
            if info.get("agent_block"):
                lines.append("  含 Agent 独立区块：是")
            if info.get("truncated"):
                lines.append("  这一段被预算截断过（被砍的每一条都有原因，见下）")
            for item in (info.get("dropped") or [])[:8]:
                pair = item if isinstance(item, (list, tuple)) else (item, "")
                lines.append(f"    · 没进 {pair[0]}：{pair[1] or '没写原因'}")
            if info.get("error"):
                lines.append(f"  渲染错误：{info.get('error')}")
        else:
            lines.append("  还没有渲染过（她这一轮还没走到决策）")
        lines.append("")
        lines.append("【表情包向量（M4）】")
        try:
            store = engine.meme_store() if engine is not None else None
        except Exception:
            store = None
        if store is None:
            lines.append("  表情包收藏层没起来")
        else:
            settings = getattr(store, "settings", None)
            lines.append(
                f"  总开关：{'开' if getattr(settings, 'enabled', False) else '关'}"
                f"｜检索档：{getattr(settings, 'resolved_retrieval_mode', '') or '未知'}"
            )
            try:
                count = await self.db.call("count_meme_vectors", status="ready")
                lines.append(f"  已就绪向量：{count} 条")
            except Exception as exc:
                lines.append(f"  向量条数读不出来（{exc}）")
        return "\n".join(lines)

    def _agent_status_for_engine(self) -> dict[str, Any]:
        """注入引擎 ``agent_status`` 的同步回调：只读、永不抛异常。

        引擎那边（``core/engine.py`` 的 ``agent_section``）对这一段是**浅合并**——
        同名键整个替换，所以 ``switches`` 必须一次给全，不能只报变了的那几个。

        这里只做同步就能定的两级回退（agent 配置 → 插件用主模型）：会话默认模型要
        await 宿主接口，只有 ``/vw debug agent`` 那条 async 路径问得动，所以
        ``source=session`` 只会在那条路径上出现。这里给的 provider 段只是同步视图，
        真正的解析以 :meth:`resolve_agent_provider_id` 为准。

        ``index`` 段里的向量空间指纹只读**内存里已有的值**（B1 收尾）：先看
        :meth:`_assemble_embedding_runtime` 的装配缓存（``self._embedding_space``），
        再退一步看引擎手上那个索引队列（``engine.topic_index_queue``）——装配成功时
        两处都写，但真机点亮的教训是"状态说好了"与"引擎真的在跑"是两条路，能让
        读观测的人看见引擎实际在用的那个空间才对得上账。两处都没有时**明确报未装配**
        （``SPACE_FINGERPRINT_UNBUILT``），不再用空串装作有值。这个回调是同步的：
        不重装配、不 await 队列、不发嵌入请求。
        """

        settings: dict[str, Any] = {}
        try:
            raw = self.agent_settings()
            if isinstance(raw, dict):
                settings = raw
        except Exception:
            settings = {}

        def text(value: Any) -> str:
            try:
                return str(value or "").strip()
            except Exception:
                return ""

        def flag(name: str) -> bool:
            try:
                return bool(settings.get(name))
            except Exception:
                return False

        configured = text(settings.get("agent_provider_id"))
        fallback = text(getattr(self, "llm_provider_id", ""))
        if configured:
            provider = {
                "configured": configured,
                "resolved": configured,
                "source": "agent",
                "reason": "",
            }
        elif fallback:
            provider = {
                "configured": "",
                "resolved": fallback,
                "source": "llm",
                "reason": "",
            }
        else:
            provider = {
                "configured": "",
                "resolved": "",
                "source": "none",
                "reason": "agent 模型没配，插件用主模型也没配；会话默认模型要按会话来问",
            }

        embedding_id = ""
        try:
            resolver = getattr(self, "resolve_embedding_provider_id", None)
            if callable(resolver):
                resolved = resolver()
                if isinstance(resolved, dict):
                    embedding_id = text(resolved.get("id"))
        except Exception:
            embedding_id = ""

        # 向量空间指纹：先看装配缓存，装配缓存空着时退一步看**引擎真正在用的**索引队列
        # （同一个装配结果，但引擎字段与插件字段是两处写入，会分岔）。两处都没有就报
        # "未装配"这个明确字面量——空串在这个字段上是装作有值：读的人分不清"还没装配"
        # 与"指纹就是一个空字符串"。这个回调是同步的，所以只读内存里的字段：
        # 不现场重装配、不 await 索引队列、不发嵌入请求。
        def space_fingerprint_of(holder: Any) -> str:
            # ``EmbeddingSpace`` 叫 fingerprint，``TopicIndexQueue`` 叫 space_fingerprint
            for name in ("fingerprint", "space_fingerprint"):
                try:
                    value = text(getattr(holder, name, ""))
                except Exception:
                    value = ""
                if value:
                    return value
            return ""

        space_fingerprint = ""
        for holder in (
            getattr(self, "_embedding_space", None),
            getattr(getattr(self, "engine", None), "topic_index_queue", None),
        ):
            space_fingerprint = space_fingerprint_of(holder)
            if space_fingerprint:
                break
        if not space_fingerprint:
            space_fingerprint = SPACE_FINGERPRINT_UNBUILT

        return {
            "enabled": flag("agent_enabled"),
            "switches": {name: flag(name) for name, _label in self.AGENT_SWITCH_LABELS},
            # 配置原文（可能是空串）：字段存在 ≠ 能力开启
            "agent_provider_id": configured,
            "embedding_provider_id": text(settings.get("embedding_provider_id")),
            "provider": provider,
            "index": {
                "embedding_configured": bool(embedding_id),
                "space_fingerprint": space_fingerprint,
                "indexed": 0,
                "pending": 0,
                "last_error": text(getattr(self, "embedding_last_error", "")),
                # 维度与它的来路：0 表示还没装配好；来源 "" 表示没问成
                "dim": int(getattr(self, "_embedding_dim", 0) or 0),
                "dim_source": text(getattr(self, "_embedding_dim_source", "")),
                # 没开的原因（装配失败时的原文），前端「语义索引」卡可展开看
                "problem": text(getattr(self, "_embedding_assembly_problem", "")),
            },
        }

    async def _agent_debug_report(self, session_id: str | None = None) -> str:
        """``/vw debug agent``：把 agent 能力的观测段渲染成中文文本。

        只读：不发消息、不写库、不创建任务、不碰大模型。会话那一级回退要 await
        宿主接口，所以完整解析链在这里问，再交给 :meth:`_render_agent_report` 渲染。
        """

        chain: dict[str, str] = {"id": "", "source": "none", "reason": ""}
        try:
            resolver = getattr(self, "resolve_agent_provider_id", None)
            if callable(resolver):
                resolved = await resolver(session_id)
                if isinstance(resolved, dict):
                    chain = {
                        "id": str(resolved.get("id") or "").strip(),
                        "source": str(resolved.get("source") or "none").strip()
                        or "none",
                        "reason": str(resolved.get("reason") or ""),
                    }
            else:
                chain = {
                    "id": "",
                    "source": "none",
                    "reason": "插件里没有 resolve_agent_provider_id，问不到解析链",
                }
        except Exception as exc:
            chain = {"id": "", "source": "none", "reason": f"解析 agent 模型失败：{exc}"}

        embedding: dict[str, str] = {"id": "", "source": "none", "reason": ""}
        try:
            resolver = getattr(self, "resolve_embedding_provider_id", None)
            if callable(resolver):
                resolved = resolver()
                if isinstance(resolved, dict):
                    embedding = {
                        "id": str(resolved.get("id") or "").strip(),
                        "source": str(resolved.get("source") or "none").strip()
                        or "none",
                        "reason": str(resolved.get("reason") or ""),
                    }
        except Exception as exc:
            embedding = {
                "id": "",
                "source": "none",
                "reason": f"解析 embedding 模型失败：{exc}",
            }

        section: Any = None
        reader = None
        try:
            engine = getattr(self, "engine", None)
            reader = getattr(engine, "agent_section", None)
        except Exception:
            reader = None
        if callable(reader):
            try:
                section = reader()
            except Exception as exc:
                section = {"error": f"读 agent 观测段失败：{exc}"}
        else:
            # 引擎没有 agent_section（旧引擎 / 手搓的假引擎）：不崩，按缺省渲染
            section = None

        try:
            taken = await self._debug_recent_runs(session_id) if session_id else []
        except Exception:
            taken = []
        try:
            return self._render_agent_report(section, chain, embedding, taken)
        except Exception as exc:  # 渲染兜底：调试命令绝不因观测段挂掉
            return f"agent 能力状态读不出来（{exc}）。"

    def _render_agent_report(
        self,
        section: Any,
        chain: dict[str, str] | None = None,
        embedding: dict[str, str] | None = None,
        runs: list[dict[str, Any]] | None = None,
    ) -> str:
        """把观测段渲染成人能读的中文：缺数据写「无」，只印白名单字段。

        只印下面明确列出来的键——观测段将来要是混进了供应商配置对象，也不会顺着
        调试输出漏出去（不印 api_key / token / secret / password / base_url）。
        """

        def value(item: Any) -> dict[str, Any]:
            return item if isinstance(item, dict) else {}

        def on(flag_value: Any) -> str:
            try:
                return "已启用" if bool(flag_value) else "未启用"
            except Exception:
                return "未启用"

        def shown(item: Any, default: str = "无") -> str:
            if item is None:
                return default
            if isinstance(item, bool):
                return "是" if item else "否"
            if isinstance(item, str):
                return item.strip() or default
            if isinstance(item, (list, tuple, set, dict)):
                return f"{len(item)} 条" if item else default
            try:
                return str(item)
            except Exception:
                return default

        def names(item: Any, default: str = "无") -> str:
            """名字列表：只认字符串元素（工具名之类），别的一概不印。"""

            if isinstance(item, (list, tuple, set)):
                picked = [
                    entry.strip()
                    for entry in item
                    if isinstance(entry, str) and entry.strip()
                ]
                return "、".join(picked) if picked else default
            if isinstance(item, str) and item.strip():
                return item.strip()
            return default

        def rows(item: Any) -> int:
            return len(item) if isinstance(item, (list, tuple, set, dict)) else 0

        def ledger(item: Any) -> int:
            """账本条目数：dict 段看 items，直接给 list 的就看长度。"""

            if isinstance(item, dict):
                return rows(item.get("items"))
            return rows(item)

        try:
            block = value(section)
            chain = value(chain)
            embedding = value(embedding)
            lines = ["🤖 Agent 能力（B0 只读观测：字段存在 ≠ 能力开启）", ""]

            error = block.get("error")
            if isinstance(error, str) and error.strip():
                lines.append(f"⚠️ 观测段异常：{error.strip()}（其余字段按缺省显示）")
                lines.append("")

            lines.append(f"【开启Agent功能 enabled】{on(block.get('enabled'))}")

            switches = value(block.get("switches"))
            lines.append("【子开关 switches】")
            if switches:
                for name, label in self.AGENT_SWITCH_LABELS:
                    lines.append(f"  {label} {name}：{on(switches.get(name))}")
            else:
                lines.append("  无（观测段没给这一段）")

            lines.append("【供应商 provider】")
            lines.append(
                f"  配置原文 agent_provider_id：{shown(block.get('agent_provider_id'))}"
            )
            lines.append(
                f"  配置原文 embedding_provider_id：{shown(block.get('embedding_provider_id'))}"
            )
            source = str(chain.get("source") or "none").strip() or "none"
            source_label = {
                "agent": "来自 agent 模型配置",
                "llm": "来自插件用主模型",
                "session": "来自当前会话默认模型",
            }.get(source, "没解析到可用模型")
            lines.append(
                f"  解析链 agent → 主模型 → 会话模型：{shown(chain.get('id'))}"
                f"（source={source}，{source_label}）"
            )
            reason = str(chain.get("reason") or "").strip()
            if reason:
                lines.append(f"  解析说明：{reason}")
            elif source == "none":
                lines.append("  解析说明：没解析到可用的模型 id")
            else:
                lines.append("  解析说明：无")

            engine_view = value(block.get("provider"))
            if engine_view:
                lines.append(
                    f"  引擎同步视图：{shown(engine_view.get('resolved'))}"
                    f"（source={shown(engine_view.get('source'), 'none')}）"
                )
                view_reason = str(engine_view.get("reason") or "").strip()
                if view_reason:
                    lines.append(f"  引擎同步视图说明：{view_reason}")

            budgets = value(block.get("budgets"))
            lines.append("【预算 budgets】")
            if budgets:
                lines.append(
                    f"  整件事最多跑多久 query_total_seconds："
                    f"{shown(budgets.get('query_total_seconds'))} 秒"
                )
                lines.append(
                    f"  一次调用最多等多久 request_timeout_seconds："
                    f"{shown(budgets.get('request_timeout_seconds'))} 秒"
                )
                lines.append(
                    f"  后台批处理 index_batch_seconds："
                    f"{shown(budgets.get('index_batch_seconds'))} 秒"
                )
            else:
                lines.append("  无（观测段没给这一段）")

            lines.append(f"【步数上限 max_steps】{shown(block.get('max_steps'))}")

            tools = value(block.get("tools"))
            lines.append("【工具 tools】")
            if tools:
                lines.append(
                    f"  允许 allowed（{rows(tools.get('allowed'))} 个）："
                    f"{names(tools.get('allowed'))}"
                )
                lines.append(
                    f"  可用 available（{rows(tools.get('available'))} 个）："
                    f"{names(tools.get('available'))}"
                )
                lines.append(
                    f"  来源 sources：{rows(tools.get('sources'))} 条（只给数量，不给参数）"
                )
            else:
                lines.append("  无（观测段没给这一段）")

            tasks = value(block.get("tasks"))
            lines.append("【任务 tasks】")
            if tasks:
                lines.append(f"  支持 supported：{shown(tasks.get('supported'))}")
                lines.append(f"  说明 note：{shown(tasks.get('note'))}")
                lines.append(f"  账本 items：{ledger(tasks)} 条")
            else:
                lines.append("  无（观测段没给这一段）")

            results = value(block.get("tool_results"))
            lines.append("【工具结果 tool_results】")
            if results:
                lines.append(f"  已记录：{ledger(results)} 条")
            elif block.get("tool_results") is not None:
                lines.append("  已记录：0 条")
            else:
                lines.append("  无（观测段没给这一段）")
            # 她调了什么工具：只印 名字 / 状态 / 时间 / 一句话摘要（**不印参数与正文**，
            # 那些可能带地址或用户内容）。这是"能不能检测到她调了哪个工具"的正解：
            # 每次调用在 `event_log` 里都有一条 `tool_receipt`，这里读最近的几条。
            if runs:
                lines.append("  最近调用（名字 / 状态 / 什么时候）：")
                for item in runs:
                    name = str(item.get("name") or "（没记名字）")
                    status = str(item.get("status_label") or item.get("status") or "未知")
                    when = float(item.get("at") or 0.0)
                    stamp = (
                        time.strftime("%m-%d %H:%M:%S", time.localtime(when)) if when else "时间未知"
                    )
                    tail = ""
                    summary = str(item.get("summary") or "").strip().replace("\n", " ")
                    if summary:
                        tail = f"｜{summary[:40]}"
                    task = str(item.get("task_id") or "")
                    if task:
                        tail += f"｜任务 {task}"
                    lines.append(f"    · {name}：{status}｜{stamp}{tail}")
            elif runs is not None:
                lines.append("  最近调用：还没有记录")

            artifacts = value(block.get("artifacts"))
            lines.append("【产物 artifacts】")
            if artifacts:
                lines.append(f"  支持 supported：{shown(artifacts.get('supported'))}")
                lines.append(f"  说明 note：{shown(artifacts.get('note'))}")
                lines.append(f"  账本 items：{ledger(artifacts)} 条")
            else:
                lines.append("  无（观测段没给这一段）")

            trace = value(block.get("trace_id"))
            lines.append("【追踪 trace_id】")
            if trace:
                lines.append(f"  最近一条 last：{shown(trace.get('last'))}")
                lines.append(f"  步数 steps：{shown(trace.get('steps'))}")
            else:
                lines.append("  无（观测段没给这一段）")

            isolation = value(block.get("isolation"))
            lines.append("【隔离 isolation】")
            if isolation:
                lines.append(
                    f"  记忆范围 memory_scope_mode："
                    f"{shown(isolation.get('memory_scope_mode'))}"
                )
                lines.append(
                    f"  空人设范围 empty_persona_scope："
                    f"{shown(isolation.get('empty_persona_scope'))}"
                )
            else:
                lines.append("  无（观测段没给这一段）")

            index = value(block.get("index"))
            lines.append("【索引 index】")
            if index:
                lines.append(
                    f"  embedding 是否配置 embedding_configured："
                    f"{shown(index.get('embedding_configured'))}"
                )
                lines.append(
                    f"  向量空间指纹 space_fingerprint："
                    f"{shown(index.get('space_fingerprint'))}"
                )
                lines.append(f"  已索引 indexed：{shown(index.get('indexed'))} 条")
                lines.append(f"  待索引 pending：{shown(index.get('pending'))} 条")
                lines.append(f"  最近错误 last_error：{shown(index.get('last_error'))}")
            else:
                lines.append("  无（观测段没给这一段）")
            lines.append(
                f"  embedding 解析：{shown(embedding.get('id'))}"
                f"（source={shown(embedding.get('source'), 'none')}）"
            )
            embed_reason = str(embedding.get("reason") or "").strip()
            if embed_reason:
                lines.append(f"  embedding 说明：{embed_reason}")

            lines.append("")
            lines.append("（只读：不发消息、不写库、不创建任务；真正的执行器在 B3）")
            return "\n".join(lines)
        except Exception as exc:  # 渲染兜底：调试命令绝不因观测段挂掉
            return f"agent 能力观测段渲染失败（{exc}）。"

    async def _prompt_report(self, session_id: str, mode: str) -> str:
        """把提示词写成文件，并回一份「分段索引」。

        提示词三四千字，直接丢进聊天窗口会被平台截掉尾巴（正好是群聊上下文那几段）。
        这里只发索引 + 文件路径，原文让用户去编辑器或文件里看。
        """

        if mode == "autonomous":
            text = await self.engine.preview_autonomous_prompt(session_id)
            name = "prompt_autonomous.txt"
            label = "自主提示词"
        else:
            text = await self.engine.preview_last_reply_request(session_id)
            name = "prompt_takeover.txt"
            label = "接管请求（上一轮实际发出去的原文）"
        path = Path(self.store.data_dir) / name
        try:
            path.write_text(text, encoding="utf-8")
            written = str(path)
        except Exception as exc:
            written = f"（写文件失败：{exc}）"
        lines = [f"{label}：{len(text)} 字符，共 {len(prompt_section_index(text))} 段"]
        for item in prompt_section_index(text):
            lines.append(f"· {item['title']}：{item['chars']} 字符")
        lines.append(f"完整内容已写入：{written}")
        lines.append("（编辑器「调试 → 预览接管请求 / 预览自主提示词」里能看全文）")
        return "\n".join(lines)

    async def _handle_session_command(self, event: AstrMessageEvent, rest: list[str]) -> str:
        if not self._can_admin(event):
            return "只有管理员可以管理会话白名单。"
        sub = rest[0].lower() if rest else "list"
        if sub in ("list", "列表"):
            sessions = self.engine.sessions.sessions if self.engine.sessions else []
            if not sessions:
                return "白名单为空。"
            lines = [
                f"{'✅' if item.enabled else '⛔'} {item.session_id} ({item.type})"
                + (f" - {item.note}" if item.note else "")
                for item in sessions
            ]
            groups = list(getattr(self.engine.sessions, "groups", None) or [])
            if groups:
                lines.append("")
                lines.append("会话组（同一个她，共享状态 / 记忆 / 上下文）：")
                lines.extend(
                    f"🔗 {group.name or group.id}："
                    + "、".join(group.sessions or [])
                    + (f"（代表：{group.main_session}）" if group.main_session else "")
                    for group in groups
                )
            return "会话白名单：\n" + "\n".join(lines)
        if sub in ("add", "添加"):
            target = rest[1] if len(rest) > 1 else event.unified_msg_origin
            session_type = "private" if event.is_private_chat() and target == event.unified_msg_origin else (
                "group" if ":GroupMessage:" in target else "private"
            )
            added = self.store.add_session(target, session_type=session_type)
            self.engine.reload_config()
            return f"{'已添加' if added else '已在白名单中'}：{target}"
        if sub in ("remove", "移除", "delete"):
            if len(rest) < 2:
                return "用法：/vw session remove <会话 ID>"
            removed = self.store.remove_session(rest[1])
            self.engine.reload_config()
            return "已移除。" if removed else "没找到这个会话。"
        if sub in ("enable", "启用", "disable", "禁用"):
            if len(rest) < 2:
                return "用法：/vw session enable|disable <会话 ID>"
            enabled = sub in ("enable", "启用")
            target = rest[1]
            ok = self.store.set_session_enabled(target, enabled)
            self.engine.reload_config()
            if ok and enabled:
                # 审查 H2：临时会话被 ended / expired 掐住时，光启用白名单会出现
                # "启用着但消息被吞"。这里顺手把它复位成 active，她接着上次说。
                await self._revive_temp_sessions([target])
            return ("已更新。" if ok else "没找到这个会话。")
        return "用法：/vw session list|add [ID]|remove <ID>|enable|disable <ID>"
