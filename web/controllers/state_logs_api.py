"""实时状态、手动推进动作、时间线事件日志、导出、存储自检与媒体资产清理控制器。"""

from __future__ import annotations

from typing import Any
from ...core.timeline import build_timeline
from astrbot.api.web import error_response
from astrbot.api.web import json_response
from astrbot.api.web import request
import asyncio
import os
import time

from .base import BaseController, _main_override

STATE_ACTION_TIMEOUT = 6.0
STATE_TICK_WAIT_SECONDS = 45.0


class StateLogsController(BaseController):
    async def api_media(self):
        """资产库现状：多少件、占多少、预算多少（编辑器「媒体」一节用）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        return json_response(self.engine.media_stats())

    async def api_media_gc(self):
        """清理资产。默认先给"会删掉什么"（dry_run），带 ``confirm`` 才真删。"""

        guard = self._guard()
        if guard is not None:
            return guard
        body = await request.json(default={}) or {}
        if not isinstance(body, dict):
            body = {}
        report = self.engine.media_gc(dry_run=not bool(body.get("confirm")))
        report["ok"] = True
        return json_response(report)

    def _storage_payload(self) -> dict[str, Any]:
        """跑一次自检并压成前端能直接用的 JSON（读不到的部分给 ``null``，不抛）。"""

        engine = self.engine
        report = engine.storage_report(force=True)
        min_free, max_data, _top_files = engine._storage_limits()
        free_bytes = report.free_bytes
        data_bytes = int(report.total_bytes or 0)
        failure = getattr(engine, "last_write_error", None)

        try:
            raw = getattr(self.db, "raw", None)
            freelist = raw.freelist_snapshot() if raw is not None else {}
            freelist_pages = int(freelist.get("freelist") or 0)
        except Exception:  # noqa: BLE001 - 量不到就给 0，不能让整份报告失败
            freelist_pages = 0
        try:
            vacuum_last = dict(getattr(engine, "_vacuum_last", None) or {})
        except (TypeError, ValueError):
            vacuum_last = {}

        records = list(engine._snapshot_cleanup_log().records)
        latest = records[0] if records else None
        maintained_at = float(getattr(engine, "_storage_maintain_at", 0.0) or 0.0)
        vacuum_at = float(vacuum_last.get("at") or 0.0)

        return {
            "ok": True,
            "free_bytes": free_bytes,
            "free_mb": None if free_bytes is None else round(free_bytes / self._STORAGE_MIB, 1),
            "data_bytes": data_bytes,
            "data_mb": round(data_bytes / self._STORAGE_MIB, 1),
            "db_bytes": int(report.db_bytes or 0),
            "wal_bytes": int(report.wal_bytes or 0),
            "shm_bytes": int(report.shm_bytes or 0),
            "top_files": [
                {"name": os.path.basename(str(item.path)), "bytes": int(item.size or 0)}
                for item in report.top_files
            ],
            "last_write_error": None if failure is None else str(getattr(failure, "error", "") or ""),
            "last_write_error_at": (
                None if failure is None else float(getattr(failure, "at", 0.0) or 0.0)
            ),
            "last_maintenance_at": maintained_at or None,
            "snapshot": {
                "deleted": int(getattr(latest, "deleted", 0) or 0),
                "freed_bytes": int(getattr(latest, "freed_bytes", 0) or 0),
                "keep": int(engine.snapshot_cleanup_keep()),
                "last_at": None if latest is None else float(getattr(latest, "at", 0.0) or 0.0),
            },
            "low_space": bool(
                report.low_space(min_free_bytes=min_free, max_data_bytes=max_data)
            ),
            "over_limit": bool(max_data > 0 and data_bytes > max_data),
            "vacuum": {
                "enabled": bool(engine.vacuum_enabled()),
                "mode": engine.vacuum_mode(),
                "freelist_pages": freelist_pages,
                "last_run_at": vacuum_at or None,
            },
            "report_lines": [str(line) for line in engine.storage_status_lines()],
        }

    async def api_storage(self):
        """存储自检（只读）：磁盘可用 / 数据目录 / 库文件 / TOP N / 旧快照 / 空闲页。"""

        guard = self._guard()
        if guard is not None:
            return guard
        try:
            payload = await asyncio.to_thread(self._storage_payload)
        except Exception as exc:  # noqa: BLE001 - 自检坏了也必须 200，前端好处理
            return json_response({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return json_response(payload)

    async def api_storage_maintenance(self):
        """立刻跑一次存储维护（``force``：用户手动点的，同一天也要真跑）。"""

        body = await request.json(default={}) or {}
        if not isinstance(body, dict):
            body = {}
        guard = self._guard(body)
        if guard is not None:
            return guard
        try:
            removed = await self.engine.run_storage_maintenance(force=True)
        except Exception as exc:  # noqa: BLE001 - 维护失败是"这次没清"，不是 500
            return json_response({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        try:
            payload = await asyncio.to_thread(self._storage_payload)
        except Exception as exc:  # noqa: BLE001
            return json_response({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        payload["removed"] = {
            str(key): int(value or 0) for key, value in (removed or {}).items()
        }
        return json_response(payload)

    async def api_events(self):
        """事件系统概览：能力值、未了的事、最近的线索。"""

        guard = self._guard()
        if guard is not None:
            return guard
        session_id = str(request.query.get("session", "") or "")
        if not session_id:
            return error_response("缺少 session 参数")
        session_id = self._scope(session_id)
        overview = await self.engine.event_overview(session_id)
        return json_response(overview)

    async def api_state(self):
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(request.query.get("session", ""))
        if not session_id:
            return error_response("缺少 session 参数")
        snapshot = await self.engine.snapshot(session_id)
        if self._coverage_panel_enabled():
            # 阶段A3：面板上那四类发言捕获的计数（谁在这个会话里说过话、我们怎么知道的）。
            try:
                snapshot["capture"] = self.engine.capture_snapshot(
                    session_id=session_id
                )
            except Exception:  # pragma: no cover - 面板数据不该影响状态接口
                pass
        # 收图失败流水（2026-10-20）：她"看不见图"的时候，用户得有个地方看是哪一步
        # 掉的（地址失效 / 超了这一轮上限 / 超时 / 入库失败），别只给她一句兜底话。
        try:
            snapshot["media_cache"] = self.engine.recent_media_cache_failures(limit=10)
        except Exception:  # pragma: no cover
            pass
        # 她手上那件事（用户 m10183）：页面要能看出"正在跑"以及"收到叫停/改口没有"，
        # 否则用户说了「算了」只能靠猜。
        try:
            agent = snapshot.get("agent")
            if isinstance(agent, dict):
                agent["busy"] = self.engine.agent_task_busy(session_id)
                agent["control"] = self.engine.agent_task_control(session_id)
                agent["active_task_id"] = self.engine.agent_task_id(session_id)
                sessions = set(self.engine.group_sessions(session_id))
                for kind in ("tasks", "artifacts"):
                    section = agent.get(kind)
                    if isinstance(section, dict) and isinstance(section.get("items"), list):
                        section["items"] = [item for item in section["items"] if item.get("session") in sessions]
        except Exception:  # pragma: no cover
            pass
        return json_response(snapshot)

    def _coverage_panel_enabled(self) -> bool:
        """``capture.coverage_panel``（默认开）。认不出的配置一律当开。"""

        try:
            section = self.store.raw_world().get("capture") or {}
        except Exception:  # pragma: no cover
            return True
        if not isinstance(section, dict):
            return True
        value = section.get("coverage_panel", True)
        if isinstance(value, str):
            return value.strip().lower() not in {"0", "false", "no", "off"}
        return bool(value)

    async def api_state_action(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        action = str(payload.get("action", "") or "")
        if not action:
            return error_response("缺少 action")
        if action == "refresh_weather":
            # 天气本身不分会话，但「查天气」配成指令型时要借一条真实消息当上下文，
            # 所以前端选中的那条会话优先，没带就按白名单第一条
            note = await self.engine.maybe_refresh_weather(
                force=True, session_id=self._scope(payload.get("session"))
            )
            return json_response(
                {
                    "ok": True,
                    "note": note,
                    "weather": await self.engine.weather_payload(),
                }
            )
        session_id = self._scope(payload.get("session"))
        if not session_id:
            return error_response("缺少 session")
        if action == "wake":
            try:
                was = await asyncio.wait_for(
                    self.engine.wake_up(session_id), timeout=STATE_ACTION_TIMEOUT
                )
            except asyncio.TimeoutError:
                return json_response(
                    {"ok": False, "note": "她正在忙，稍等一下再叫醒"}
                )
            return json_response({"ok": True, "was_sleeping": was})
        if action == "interrupt":
            # 先发取消信号（**不拿世界状态锁**），再尽量清一次状态：慢工具正握着锁时，
            # 旧写法只能等到超时、回一句"她正在忙，稍等一下再打断"——那不是打断成功，
            # 用户看到的就是按钮点了没用。现在这条路会去停正在等的那一步。
            result = await self.engine.interrupt_with_cancel(session_id, force=True)
            return json_response(result)
        if action == "reset_tools":
            # 手动解除工具熔断（状态页上的「立即重试」）
            name = str(payload.get("tool") or "").strip()
            cleared = self.engine.reset_tool_breakers(name)
            return json_response({"ok": True, "cleared": cleared})
        if action == "event":
            # 编辑器上「给她来件事」：等于用户投递一个事件
            note = await self.engine.submit_event(
                session_id, str(payload.get("text") or "")
            )
            return json_response(
                {
                    "ok": True,
                    "note": note,
                    "events": await self.engine.event_overview(session_id),
                }
            )
        if action in ("advance_event", "close_event"):
            # 编辑器上「立即推进一幕」/「立刻完结」：手动改事件节奏
            if self.engine.is_busy(session_id):
                return json_response(
                    {
                        "ok": False,
                        "note": "她正在忙（动作或检索还没结束），等这一轮跑完再点；"
                        "要立刻停就点「中断动作」",
                    }
                )
            thread_id = str(payload.get("thread") or "")
            handler = (
                self.engine.advance_thread
                if action == "advance_event"
                else self.engine.close_thread
            )
            try:
                note = await asyncio.wait_for(
                    handler(session_id, thread_id), timeout=STATE_ACTION_TIMEOUT
                )
            except asyncio.TimeoutError:
                return json_response(
                    {"ok": False, "note": "这件事还在演（模型还没回），稍等一下再看"}
                )
            return json_response(
                {
                    "ok": True,
                    "note": note,
                    "events": await self.engine.event_overview(session_id),
                }
            )
        if action == "tick":
            # 连点几下不能攒成一串 tick：同一会话同一时刻只放行一次推进，
            # 后来的这几次直接忽略（前端也有同样的防护，这里是兜底）。
            # 推进是**全局**的（一次 tick 走所有会话），所以别按会话判重。
            if self._advancing:
                return json_response(
                    {"ok": False, "note": "上一次推进还在跑，这次点击已忽略"}
                )
            self._advancing.add(session_id)
            tick_task = asyncio.ensure_future(self.engine.tick())

            def _tick_done(task: asyncio.Task) -> None:
                self._advancing.discard(session_id)
                if task.cancelled():
                    return
                error = task.exception()
                if error is not None:
                    self.logger.warning(f"[virtual_world] 推进 tick 失败：{error}")

            tick_task.add_done_callback(_tick_done)
            try:
                # 她正在调模型（例如刚走到新地点要就地决定）时不会直接失败，
                # 而是等这一轮跑完再推进——这段时间本来就该发生一个 tick。
                # 用 shield：等不到就把它留在后台跑完，**不中途取消**
                # （取消会把这一轮砍在半路，日志和状态都会变得莫名其妙）。
                await asyncio.wait_for(
                    asyncio.shield(tick_task),
                    timeout=_main_override("STATE_TICK_WAIT_SECONDS", STATE_TICK_WAIT_SECONDS),
                )
            except asyncio.TimeoutError:
                return json_response(
                    {
                        "ok": False,
                        "note": "这一轮还在跑（她在调模型或检索）：后台任务还挂着，"
                        "过几秒刷新状态页就能看到结果；要立刻停就点「中断动作」",
                    }
                )
            except Exception as exc:
                return json_response({"ok": False, "note": f"推进失败：{exc}"})
            outcomes = tick_task.result()
            return json_response(
                {
                    "ok": True,
                    "outcomes": [
                        {
                            "session_id": item.session_id,
                            "messages": item.messages,
                            "notes": item.notes,
                        }
                        for item in outcomes
                    ],
                }
            )
        if action == "decide":
            if self.engine.is_busy(session_id):
                return json_response(
                    {
                        "ok": False,
                        "note": "她正在忙（动作或检索还没结束），这次决策已跳过",
                    }
                )
            # 手动触发：绕过评估间隔，但仍然尊重"正在忙 / 在睡觉"这些硬条件
            try:
                outcome = await asyncio.wait_for(
                    self.engine.maybe_decide(
                        session_id, force=bool(payload.get("force"))
                    ),
                    timeout=STATE_ACTION_TIMEOUT,
                )
            except asyncio.TimeoutError:
                return json_response(
                    {"ok": False, "note": "她正在忙（上一个动作还没结束），稍等一下再点"}
                )
            return json_response(
                {
                    "ok": True,
                    "notes": outcome.notes if outcome else [],
                    "messages": outcome.messages if outcome else [],
                }
            )
        if action == "set_values":
            applied = await self.engine.set_values(
                session_id, dict(payload.get("values") or {})
            )
            return json_response({"ok": True, "applied": applied})
        if action == "run_schedule":
            result = await self.engine.run_schedule_now(
                session_id,
                str(payload.get("schedule_id") or ""),
                force=bool(payload.get("force", True)),
                operation_id=str(payload.get('operation_id') or ''),
            )
            return json_response(result)
        if action == "set_nickname":
            text = str(payload.get("text") or "").strip()
            if not text:
                return error_response("名片不能为空")
            async with self.engine.session_state(session_id) as state:
                state.bot_current_nickname = text
                state.bot_base_nickname = text
                state.bot_nickname_locked = True
            changed, failed, reason = await self._apply_card_to_group(session_id, text)
            ok = changed > 0
            note = f"已改 {changed} 个群的群名片"
            if failed:
                note += f"，{failed} 个没改成（{reason or '没说明原因'}）"
            return json_response(
                {
                    "ok": ok,
                    "reason": "" if ok else (reason or "这个会话没有能改的群名片"),
                    "card": text,
                    "changed": changed,
                    "failed": failed,
                    "note": note,
                }
            )
        if action in ("lock_nickname", "unlock_nickname", "reset_nickname"):
            async with self.engine.session_state(session_id) as state:
                if action == "lock_nickname":
                    state.bot_nickname_locked = True
                    return json_response({"ok": True, "note": "已锁定群名片"})
                if action == "unlock_nickname":
                    state.bot_nickname_locked = False
                    state.last_nickname_update_at = 0.0
                    return json_response({"ok": True, "note": "已解锁，会随状态自动变"})
                base = state.bot_base_nickname or self.engine.world.bot_name
                if not base:
                    return error_response("还不知道她原来的名片，先在群里让她说过话")
                state.bot_nickname_locked = True
                state.bot_current_nickname = base
            changed, failed, reason = await self._apply_card_to_group(session_id, base)
            if changed:
                note = f"已改回原名（{changed} 个群）"
                if failed:
                    note += f"，{failed} 个没改成（{reason or '没说明原因'}）"
                return json_response({"ok": True, "note": note})
            return json_response(
                {"ok": False, "note": f"改回原名失败：{reason or '这个会话没有能改的群名片'}"}
            )
        if action == "refresh_nickname":
            return json_response(await self.engine.refresh_nickname(session_id))
        if action == "reset_state":
            # 清掉这个会话的全部状态（位置、数值、计划、留档）。名字里必须带 state：
            # 以前它就叫 "reset"，和编辑器的「恢复原名」按钮撞名，一点就把状态删了。
            await self.db.call("delete_state", session_id)
            return json_response({"ok": True})
        if action == "clear_context":
            result = await self.engine.clear_chat_context(session_id)
            return json_response({"ok": True, **result})
        if action == "nickname":
            snapshot = await self.engine.load_state(session_id, cold_start=False)
            changed, failed, reason = await self._apply_card_to_group(
                session_id,
                snapshot.bot_current_nickname or snapshot.bot_base_nickname,
            )
            return json_response(
                {"ok": bool(changed), "changed": changed, "failed": failed, "reason": reason}
            )
        return error_response(f"未知动作：{action}")

    async def _apply_card_to_group(self, session_id: str, card: str) -> tuple[int, int, str]:
        """把名片写到「她这一组里的所有群」。

        返回 ``(改成功几个群, 失败几个, 最后一次失败原因)``。

        - **只在当前会话组里改**：别的会话组是另一个她，一个字都不碰
          （老版本是从哪个会话点的就只改那一个群，从私聊点还会直接报"这不是群聊"）；
        - 私聊没有群名片，跳过；当前会话自己就是群、又没进组时就改它自己。
        """

        targets = [
            str(item)
            for item in self.engine.group_sessions(session_id)
            if ":GroupMessage:" in str(item) and self.engine.is_enabled(str(item))
        ]
        if not targets:
            result = await self.messenger.set_group_card(session_id, card)
            if result.ok:
                return 1, 0, ""
            return 0, 1, str(result.reason or "")
        changed = 0
        failed = 0
        reason = ""
        for target in targets:
            result = await self.messenger.set_group_card(target, card)
            if result.ok:
                changed += 1
            else:
                failed += 1
                reason = str(result.reason or reason)
        return changed, failed, reason

    async def api_states(self):
        guard = self._guard()
        if guard is not None:
            return guard
        return json_response({"sessions": await self.engine.overview()})

    async def api_logs(self):
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(request.query.get("session", ""))
        limit = min(1000, max(1, request.query.get("limit", 200, type=int) or 200))
        event_type = request.query.get("type", "") or ""
        keyword = request.query.get("q", "") or ""
        before_id = request.query.get("before", 0, type=int) or 0
        events = await self.db.call(
            "query_events",
            session_id=session_id or None,
            limit=limit,
            event_type=event_type or None,
            keyword=keyword or None,
            before_id=before_id or None,
        )
        types = await self.db.call("event_types", session_id=session_id or None)
        return json_response(
            {
                "events": build_timeline(
                    events,
                    self.engine.world,
                    ext_render=self.engine.extensions.debug_event_text,
                ),
                "types": types,
                "has_more": len(events) >= limit,
            }
        )

    async def api_export(self):
        """一键导出：把「她的现状 / 最近对话 / 计划 / 记忆」拼成一份 Markdown（用户 m11096）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(request.query.get("session", ""))
        limit = min(300, max(1, request.query.get("limit", 80, type=int) or 80))
        text = await self.engine.export_bundle(session_id, limit=limit)
        return json_response({"ok": True, "text": text})

    async def api_logs_export(self):
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(request.query.get("session", ""))
        limit = min(5000, max(1, request.query.get("limit", 2000, type=int) or 2000))
        events = await self.db.call(
            "query_events", session_id=session_id or None, limit=limit
        )
        payload = {
            "session": session_id,
            "exported_at": time.time(),
            "events": build_timeline(
                events,
                self.engine.world,
                ext_render=self.engine.extensions.debug_event_text,
            ),
        }
        return json_response(
            payload,
            headers={
                "Content-Disposition": 'attachment; filename="virtual-world-logs.json"'
            },
        )

    async def api_logs_delete_batch(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        ids = payload.get("ids")
        if not isinstance(ids, list) or not ids:
            return error_response("缺少 ids")
        removed = await self.db.call("delete_events_by_ids", [int(item) for item in ids])
        return json_response({"ok": True, "removed": removed})

    async def api_logs_clear(self):
        """清空事件日志。带 session 只清这个会话，不带则清全部。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session"))
        removed = await self.db.call("clear_events", session_id or None)
        return json_response({"ok": True, "removed": removed})

    async def api_state_history(self):
        """数值历史：给编辑器画「她最近过得怎么样」。"""

        guard = self._guard()
        if guard is not None:
            return guard
        session_id = request.query.get("session", "") or ""
        if not session_id:
            return error_response("缺少 session 参数")
        session_id = self._scope(session_id)
        try:
            hours = int(request.query.get("hours", 24) or 24)
        except (TypeError, ValueError):
            hours = 24
        return json_response(await self.engine.state_history(session_id, hours=hours))
