"""世界/日程/会话配置、旧配置升级、动作简述整理、预设与改动历史控制器。"""

from __future__ import annotations

from typing import Any
from pathlib import Path
import base64
import io
import os
import re
import time
import uuid
from ...core import action_discovery as action_discovery_policy
from ...core import migrations as migration_policy
from ...core import world_change
from ...core.config_store import HISTORY_KEEP
from ...core.defaults import DEFAULT_CAPTION_PROMPT
from ...core.defaults import DEFAULT_FORWARD_PROMPT
from ...core.defaults import DEFAULT_WORLD
from ...core.models import DEFAULT_INTIMACY
from ...core.models import FIELD_LABELS
from ...core.models import WorldConfig
from ...core.models import normalize_edge_keys
from ...core.models import normalize_legacy_keys
from ...core.models import repeat_preview
from ...protocol import _action_discovery_reason
from astrbot.api.web import error_response
from astrbot.api.web import json_response
from astrbot.api.web import request
from pydantic import ValidationError
import json

from .base import BaseController, _main_override


class WorldConfigController(BaseController):
    def _raw_world_for_migrations(self) -> dict:
        """盘上那份 world（读不到就按空对象算：迁移只是清单，不阻断任何请求）。"""

        try:
            return self.store.raw_world()
        except Exception:
            return {}

    def _raw_schedules_for_migrations(self) -> dict:
        """盘上那份日程。日程在 ``schedules.json``，不在 ``world.json`` 里，得单独读。"""

        try:
            return self.store.raw_schedules()
        except Exception:
            return {}

    def _pending_migrations(self) -> list:
        raw = self._raw_world_for_migrations()
        skipped = migration_policy.load_skipped(self.store.data_dir)
        return migration_policy.detect_all(raw, skipped, self._raw_schedules_for_migrations())

    def _migrations_status_line(self) -> list[str]:
        """``/vw status`` 那一行：还有几项旧配置等着确认。"""

        try:
            count = len(self._pending_migrations())
        except Exception:
            return []
        if not count:
            return []
        return [f"有 {count} 项旧配置可以升级（在编辑器里确认）"]

    async def api_get_migrations(self):
        guard = self._guard()
        if guard is not None:
            return guard
        raw = self._raw_world_for_migrations()
        skipped = migration_policy.load_skipped(self.store.data_dir)
        items = migration_policy.detect_all(raw, skipped, self._raw_schedules_for_migrations())
        return json_response(
            {
                "items": [item.to_dict() for item in items],
                "skipped": sorted(skipped),
                "world_rev": migration_policy.world_rev(raw),
            }
        )

    async def api_apply_migrations(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        ids = payload.get("ids")
        if not isinstance(ids, list):
            return error_response("ids 必须是数组")
        raw = self._raw_world_for_migrations()
        raw_schedules = self._raw_schedules_for_migrations()
        new_raw, new_schedules, applied, failed = migration_policy.apply_batch(
            raw, raw_schedules, ids
        )
        if new_raw != raw:
            try:
                self.store.save_world(new_raw)
            except ValidationError as exc:
                return self._save_error("世界配置", exc)
        if new_schedules != raw_schedules:
            try:
                self.store.save_schedules(new_schedules)
            except ValidationError as exc:
                return self._save_error("日程", exc)
        if applied:
            self.engine.reload_config()
        return json_response(
            {
                "ok": not failed,
                "applied": applied,
                "failed": failed,
                "world_rev": migration_policy.world_rev(new_raw),
            }
        )

    async def api_skip_migrations(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        ids = payload.get("ids")
        if not isinstance(ids, list):
            return error_response("ids 必须是数组")
        raw = self._raw_world_for_migrations()
        skipped, failed = migration_policy.skip_ids(
            raw,
            self.store.data_dir,
            ids,
            world_rev_value=migration_policy.world_rev(raw),
            raw_schedules=self._raw_schedules_for_migrations(),
        )
        return json_response({"ok": not failed, "skipped": skipped, "failed": failed})

    async def api_get_config(self):
        guard = self._guard()
        if guard is not None:
            return guard
        # 老版本写下的配置文件里可能缺新增的键（例如心潮回落速度），
        # 直接返回原始 JSON 会让编辑器把它们显示成 0，一保存就把 0 写回磁盘。
        # 这里用校验后的配置补齐已知键，同时保留用户自己加的未知键。
        # 必须 by_alias：连线端点在模型里叫 from_（from 是 Python 关键字），
        # 但文件里和前端读的都是 from——按字段名 dump 会让地图连线整个消失。
        world = normalize_legacy_keys(
            normalize_edge_keys(
                {
                    **self.store.raw_world(),
                    **self.engine.world.model_dump(mode="json", by_alias=True),
                }
            )
        )
        schedules = self.store.raw_schedules()
        if self.engine.schedules is not None:
            schedules = {
                **schedules,
                **self.engine.schedules.model_dump(mode="json", by_alias=True),
            }
        sessions = self.store.raw_sessions()
        if self.engine.sessions is not None:
            sessions = {
                **sessions,
                **self.engine.sessions.model_dump(mode="json", by_alias=True),
            }
        # 动作的「亲密程度」留空 = 按内置对照表算。编辑器里要能看见**实际会用多少**，
        # 不然用户填了空白，永远不知道这一步到底会不会满足欲求。
        for action in world.get("actions") or []:
            if not isinstance(action, dict):
                continue
            explicit = action.get("intimacy")
            if explicit in (None, ""):
                action["intimacy_effective"] = round(
                    float(DEFAULT_INTIMACY.get(str(action.get("id") or ""), 0.0)), 3
                )
            else:
                try:
                    action["intimacy_effective"] = round(
                        max(0.0, min(1.0, float(explicit))), 3
                    )
                except (TypeError, ValueError):
                    action["intimacy_effective"] = 0.0
        return json_response(
            {
                "world": world,
                "schedules": schedules,
                "sessions": sessions,
                "warnings": self.engine.load_warnings,
                # 模型槽位当前用的是哪个（向导里做"模型配了吗"的检查用；只有 id，没有 key）
                "providers": self._provider_slots(),
                # 图片转述缓存的使用情况（编辑器里显示"省了多少次识别"）
                "vision_cache": await self._vision_cache_stats(),
                # 本机图片资产库的现状（阶段B4：编辑器里显示占用与"清理会删掉什么"）
                "media": self.engine.media_stats(),
                # 当前天气：地图页顶部横幅直接用它
                "weather": await self.engine.weather_payload(),
                # 动作库里"哪些动作是扩展带来的"：编辑器按它把动作库分成两半
                "extension_actions": self.extension_host.action_groups(),
            }
        )

    async def api_action_discovery_status(self):
        """`GET /actions/discovery`：谁还缺派生信息、队列里压了多少。"""

        guard = self._guard()
        if guard is not None:
            return guard
        return json_response(await self._action_discovery_report())

    async def api_action_discovery_rebuild(self):
        """`POST /actions/discovery/rebuild`：批量重整理（可只给 `ids`）。

        ``mode``：
        - ``fill``（默认）：**补缺**——已经有同样作业在队列里就算重复跳过，不重复花模型钱；
        - ``force``：**强制重算**——已经整理好（ready 且指纹对得上）的也重排一遍。

        返回逐类计数（P0-2 / CNT01），别再用一个 ``queued`` 把"停用跳过 / 只读 / 重复"混在一起：
        用户看见的就是「本次新增排队 N / 重复跳过 M / 停用 K / 扩展只读 R」。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        wanted = payload.get("ids")
        ids = [str(item) for item in wanted] if isinstance(wanted, list) else []
        mode = "force" if str(payload.get("mode") or "").lower() == "force" else "fill"
        queue = self._action_discovery_queue()
        queued = 0
        skipped = 0
        disabled = 0
        readonly = 0
        not_found = 0
        sources = self._action_sources()
        try:
            raw = self.store.raw_world()
        except Exception:
            raw = {}
        candidates = [item for item in list((raw or {}).get("actions") or ()) if isinstance(item, dict)]
        seen: set[str] = set()
        for item in candidates:
            action_id = str(item.get("id") or "")
            if not action_id:
                continue
            if ids and action_id not in ids:
                continue
            seen.add(action_id)
            if not bool(item.get("enabled", True)):
                disabled += 1
                continue
            if await queue.enqueue(
                self.ACTION_DISCOVERY_KIND,
                action_id,
                payload=item,
                source_revision=str(item.get("source_revision") or ""),
                force=mode == "force",
            ):
                queued += 1
            else:
                skipped += 1
        # 只想重排某几个，但那几个只在扩展里 / 运行时才有：说清楚，不装作"已完成"
        for action_id in ids:
            if action_id in seen:
                continue
            source = sources.get(action_id, "")
            if source == "extension":
                readonly += 1
            elif not source:
                not_found += 1
        bits = [f"本次新增排队 {queued} 个"]
        if skipped:
            bits.append(f"重复跳过 {skipped} 个")
        if disabled:
            bits.append(f"停用跳过 {disabled} 个")
        if readonly:
            bits.append(f"扩展只读 {readonly} 个（源文件不可写）")
        if not_found:
            bits.append(f"没有这个动作 {not_found} 个")
        return json_response(
            {
                "ok": True,
                "mode": mode,
                "queued": queued,
                "skipped": skipped,
                "disabled": disabled,
                "readonly": readonly,
                "not_found": not_found,
                "note": "，".join(bits) if (queued or skipped or disabled or readonly) else "没有需要重排的动作",
            }
        )

    async def api_action_discovery_tidy(self):
        """`POST /actions/discovery/tidy`：**现在扫一次**（用户 m29086 的「立即整理一次」）。

        平时它自己会扫（睡着每 5 分钟、醒着每小时），这个接口只是让人不用等：
        扫完把结果交回去——扫了几条、缺几条、排了几条进队列。**全都有简述时
        一条都不排、也不调模型**，所以点它不会白花钱。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        try:
            outcome = await self.engine.auto_tidy_actions(force=True)
        except Exception as exc:
            return json_response({"ok": False, "error": f"扫不动：{exc}"}, status_code=500)
        return json_response({"ok": True, **outcome, "auto_tidy": self.engine.auto_tidy_section()})

    async def api_action_discovery_preview(self):
        """`POST /actions/discovery/preview`：**预览差异**（不改任何东西）。

        预览的是"代码现在能自己算出来什么"：每个待整理动作给出**回退简述**（不花钱的那份）
        与当前已存的简述、以及它为什么会过期（指纹对不上 / 整理器版本变了 / 上次失败）。
        真正的模型产出要在重整理之后才看得到——这一步只是让用户先知道"会动哪些"。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        report = await self._action_discovery_report()
        rows: list[dict[str, Any]] = []
        for item in report.get("missing") or []:
            action_id = str(item.get("id") or "")
            definition = self._action_definition(action_id) or {}
            discovery = action_discovery_policy.discovery_of(definition)
            rows.append(
                {
                    "id": action_id,
                    "name": item.get("name") or "",
                    "before_summary": str(getattr(discovery, "summary", "") or ""),
                    "before_when": str(getattr(discovery, "when_to_use", "") or ""),
                    "after_summary": item.get("fallback_summary") or "",
                    "reason": _action_discovery_reason(definition),
                    "needs_expand": bool(item.get("needs_expand")),
                }
            )
        return json_response(
            {
                "ok": True,
                "count": len(rows),
                "rows": rows,
                "note": (
                    "这些动作整理后会换一段更短的简述；现在列的是代码能算出来的那份，"
                    "真正的模型产出在重整理之后生效"
                    if rows
                    else "没有需要整理的动作"
                ),
            }
        )

    async def api_reset_config(self):
        """把勾中的那几块配置恢复成默认值，没勾的原样保留。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        wanted = payload.get("sections")
        if not isinstance(wanted, list) or not wanted:
            return error_response("sections 要给出要恢复的那几块")
        picked = [str(item).strip() for item in wanted if str(item).strip()]
        unknown = [item for item in picked if item not in self.RESET_SECTIONS]
        if unknown:
            return error_response(f"认不出这几块：{'、'.join(unknown)}")
        try:
            raw = dict(self.store.raw_world() or {})
        except Exception:
            raw = {}
        # DEFAULT_WORLD 里只有一部分键（limits/context/memory 这些走模型默认值），
        # 所以先拿 DEFAULT_WORLD，缺的键再从 WorldConfig 的默认值补。
        model_defaults = WorldConfig().model_dump(mode="json", by_alias=True)
        fresh = json.loads(json.dumps(DEFAULT_WORLD))
        for key, value in model_defaults.items():
            fresh.setdefault(key, value)
        touched: dict[str, list[str]] = {}
        for name in picked:
            keys = self.RESET_SECTIONS[name]
            for key in keys:
                if key in fresh:
                    raw[key] = fresh[key]
                    touched.setdefault(name, []).append(key)
        try:
            warnings = self.store.save_world(raw)
        except ValidationError as exc:
            return self._save_error("世界配置", exc)
        self.engine.reload_config()
        return json_response(
            {
                "ok": True,
                "applied": picked,
                "keys": touched,
                "warnings": warnings,
                "note": "只重置了勾中的几块；人设、记忆、谈资没勾的都没动。",
            }
        )

    async def api_put_world(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        world = payload.get("world")
        if not isinstance(world, dict):
            return error_response("world 必须是对象")
        world = self._without_extension_actions(world)
        try:
            before = self.store.raw_world()
        except Exception:
            before = {}
        try:
            warnings = self.store.save_world(world)
        except ValidationError as exc:
            return self._save_error("世界配置", exc)
        self.engine.reload_config()
        # A5：保存之后顺手把"派生信息该重算"的动作排进整理队列（只比较 25 个权威字段，
        # 只改图标/排序不入队）。失败只记日志——保存本身已经成功了。
        try:
            counts = await self._sync_action_discovery(before, world)
        except Exception as exc:
            self.logger.warning(f"动作整理入队失败（保存已完成）：{exc}")
            counts = {}
        if counts.get("queued"):
            warnings = list(warnings or []) + [
                f"有 {int(counts['queued'])} 个动作的说明要重新整理（后台慢慢做，不影响她用）"
            ]
        return json_response({"ok": True, "warnings": warnings, "discovery": counts})

    def _without_extension_actions(self, world: dict[str, Any]) -> dict[str, Any]:
        """存世界配置前把扩展带来的动作摘掉。

        这些动作是扩展在加载时提供的，不属于用户的配置：留着的话，
        扩展一旦停用 / 卸载，它们就会变成一堆没人认领、也删不干净的动作。
        """

        owned = self.extension_host.owned_actions()
        actions = world.get("actions")
        if not owned or not isinstance(actions, list):
            return world
        kept = [
            item
            for item in actions
            if not (isinstance(item, dict) and str(item.get("id") or "") in owned)
        ]
        if len(kept) == len(actions):
            return world
        return {**world, "actions": kept}

    async def api_schedule_repeat_preview(self):
        """编辑器改频率时先问一句：这套配置到底会翻译成什么时候触发。

        前端只能猜「每天 08:30」这一层；「工作日」「每 90 分钟」「跨午夜」各有边界，
        所以 cron 表达式与「下一次」都由后端用同一套模型算（见 ``models.repeat_preview``）。
        参数不对返回 ``ok: false`` + 中文原因，不抛 500。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            return error_response("频率必须是对象")
        try:
            result = repeat_preview(payload)
        except Exception as exc:  # 模型或 cron 里没想到的错，也不能 500
            return error_response(f"频率预览失败：{exc}")
        # ok 与否都走 200：这不是请求失败，是「你写的这个频率对不对」的答案
        return json_response(result)

    async def api_put_schedules(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        schedules = payload.get("schedules")
        if not isinstance(schedules, dict):
            return error_response("schedules 必须是对象")
        # 工具 / 指令型步骤缺「想干什么」时，让内容生成模型补一句写进配置：
        # 运行时就不用再猜，也不会因为缺意图被跳过。
        schedules, filled = await self.engine.fill_schedule_intents(schedules)
        # 落点归一化：旧存档里「会话组 + 具体会话」混着存的，保存前统一成一种，
        # 并把"我替你按什么存了"作为人话提示交回编辑器（不静默丢用户的选择）。
        schedules, landing_warnings = self.engine.normalize_schedule_sessions(schedules)
        try:
            warnings = self.store.save_schedules(schedules)
        except ValidationError as exc:
            return self._save_error("日程", exc)
        self.engine.reload_config()
        return json_response(
            {
                "ok": True,
                "warnings": [*landing_warnings, *warnings],
                "filled": filled,
                "schedules": schedules,
            }
        )

    async def api_put_sessions(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        sessions = payload.get("sessions")
        if not isinstance(sessions, dict):
            return error_response("sessions 必须是对象")
        before = set(self.engine.enabled_session_ids())
        try:
            warnings = self.store.save_sessions(sessions)
        except ValidationError as exc:
            return self._save_error("会话列表", exc)
        self.engine.reload_config()
        # 这次新启用的会话：如果临时会话被 ended / expired 掐着，跟着复位成 active
        # （审查 H2：不能留下"启用着但消息被吞"的状态）
        newly_enabled = [
            umo for umo in self.engine.enabled_session_ids() if umo not in before
        ]
        if newly_enabled:
            await self._revive_temp_sessions(newly_enabled)
        return json_response({"ok": True, "warnings": warnings})

    @staticmethod
    def _save_error(label: str, exc: Exception):
        """保存没过校验：给一句人话 + 具体是哪一项，别把英文校验串直接丢给用户。"""

        problems: list[str] = []
        try:
            for item in exc.errors():  # type: ignore[attr-defined]
                where = " / ".join(str(part) for part in (item.get("loc") or []))
                message = str(item.get("msg") or "").strip()
                problems.append(f"{where}：{message}" if where else message)
        except Exception:
            problems = []
        detail = "；".join(part for part in problems if part)[:500]
        return error_response(
            f"{label}没通过校验，这次没有保存（改动还在编辑器里，改完再存一次）。"
            + (f"\n{detail}" if detail else f"\n{exc}")
        )

    async def api_generate_actions(self):
        """批量生成动作草稿（只返回草稿，用户在编辑器里勾选后才保存）。

        传 ``node`` 就是"只给这个地点生成"，否则按 ``zone`` 里的每个地点生成。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        zone_id = str(payload.get("zone", "") or "").strip()
        node_id = str(payload.get("node", "") or "").strip()
        if not zone_id and node_id:
            zone_id = self.engine.world.zone_of(node_id)
        if not zone_id:
            return error_response("缺少 zone 参数")
        result = await self.engine.generate_actions_for_zone(
            zone_id,
            payload.get("per_node"),
            node_ids=[node_id] if node_id else None,
        )
        return json_response(result)

    async def api_generate_nodes(self):
        """按区域批量生成地点草稿（含自动摆位与自动连线）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        zone_id = str(payload.get("zone", "") or "").strip()
        if not zone_id:
            return error_response("缺少 zone 参数")
        result = await self.engine.generate_nodes_for_zone(
            zone_id, payload.get("count")
        )
        return json_response(result)

    async def api_tools(self):
        guard = self._guard()
        if guard is not None:
            return guard
        tools = self.engine.available_tools()
        schemas = self.engine.tool_schemas()
        sources = self.engine.tool_sources()
        plugins = self.engine.tool_owners()
        return json_response(
            {
                "tools": [
                    {
                        "name": name,
                        "description": desc,
                        "parameters": schemas.get(name, {}),
                        "param_text": self.engine.tool_param_text(name),
                        "source": sources.get(name, "plugin"),
                        "plugin": plugins.get(name, ""),
                    }
                    for name, desc in tools.items()
                ],
                "global_allowed": self.engine.world.global_allowed_tools,
            }
        )

    async def api_reload(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        warnings = self.engine.reload_config()
        return json_response({"ok": True, "warnings": warnings})

    async def api_restore(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        scope = str(payload.get("scope", "all"))
        restored = self.store.restore_default(scope)
        self.engine.reload_config()
        return json_response({"ok": True, "restored": restored})

    async def api_world_change_preview(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        change = world_change.from_payload(payload)
        return json_response(world_change.preview(change, self.store.raw_world()))

    async def api_world_change_apply(self):
        """应用世界扩建：校验 → 纯函数算出新世界 → 落盘 + reload（幂等）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        change = world_change.from_payload(payload)
        before = self.store.raw_world()
        after, report = world_change.apply(change, before)
        if not report.ok:
            # 校验没过有两种可能：**第一次来**（内容真有问题）或**同一条变更又提交了一次**
            # （第一次已经应用过，世界里有那个 id 了）。后者要回 already_applied，
            # 不能报成"id 撞了"——页面/调用方重试时不该看到一个吓人的错误。
            applied_before = False
            try:
                applied_before = bool(
                    await self.db.call("has_operation", change.operation_id)
                )
            except Exception:
                applied_before = False
            if applied_before:
                return json_response(
                    {
                        "ok": True,
                        "operation_id": change.operation_id,
                        "already_applied": True,
                        "report": report.as_dict(),
                    }
                )
            return json_response({"ok": False, "report": report.as_dict()})
        # 幂等：先抢 operation key（INSERT OR IGNORE），抢不到 = 已经应用过
        claimed = set()
        try:
            claimed = set(
                await self.db.call(
                    "record_operations",
                    [change.operation_id],
                    kind="world_change",
                    now=self.engine._now(),
                )
                or ()
            )
        except Exception:
            claimed = {change.operation_id}  # 记不上也照做：幂等只是省事，不是安全边界
        if not claimed:
            return json_response(
                {
                    "ok": True,
                    "operation_id": change.operation_id,
                    "already_applied": True,
                    "report": report.as_dict(),
                }
            )
        self.store.save_world(after)
        self.engine.reload_config()
        return json_response(
            {
                "ok": True,
                "operation_id": change.operation_id,
                "already_applied": False,
                "report": report.as_dict(),
                "nodes": len(after.get("nodes") or ()),
            }
        )

    async def api_defaults(self):
        """内置默认文案：内置动作的说明/名片文案，以及两段图片转述提示词。

        编辑器里的「恢复默认」图标都从这里取值——默认文案只有 core/defaults.py 一份。
        """

        guard = self._guard()
        if guard is not None:
            return guard
        actions: dict[str, dict[str, str]] = {}
        for item in DEFAULT_WORLD.get("actions") or []:
            action_id = str(item.get("id") or "")
            if not action_id:
                continue
            actions[action_id] = {
                "name": str(item.get("name") or ""),
                "description": str(item.get("description") or ""),
                "nickname_text": str(item.get("nickname_text") or ""),
            }
        return json_response(
            {
                "actions": actions,
                # 配置字段的中文说明：滑块明细和旧默认值提醒都用它，
                # 免得同一份字段名要在前端再抄一遍。
                "field_labels": dict(FIELD_LABELS),
                "captions": {
                    "look": DEFAULT_CAPTION_PROMPT,
                    "forward": DEFAULT_FORWARD_PROMPT,
                },
                # 扩展注册的事件类型：日志页的「类型」筛选和图标用它
                "debug_events": self.engine.extensions.debug_events(),
            }
        )

    async def api_presets(self):
        guard = self._guard()
        if guard is not None:
            return guard
        return json_response(
            {
                "presets": self.store.list_presets(),
                "active": self.store.active_preset(),
            }
        )

    async def api_preset_save(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        preset_id = str(payload.get("id") or "").strip()
        if not preset_id:
            return error_response("预设 id 不能为空")
        try:
            path, warnings = self.store.save_preset(
                preset_id,
                name=str(payload.get("name") or "").strip(),
                note=str(payload.get("note") or "").strip(),
            )
        except Exception as exc:
            return error_response(f"保存预设失败：{exc}")
        return json_response({"ok": True, "id": path.stem, "warnings": warnings})

    async def api_preset_new_default(self):
        """用内置的默认世界新建一份预设（不动当前配置）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        preset_id = str(payload.get("id") or "").strip() or "default_world"
        try:
            clean, warnings = self.store.new_default_preset(
                preset_id,
                name=str(payload.get("name") or "").strip(),
                note=str(payload.get("note") or "").strip(),
            )
        except Exception as exc:
            return error_response(str(exc))
        return json_response({"ok": True, "id": clean, "warnings": warnings})

    async def api_preset_apply(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        preset_id = str(payload.get("id") or "").strip()
        if not preset_id:
            return error_response("缺少预设 id")
        blocks = payload.get("blocks")
        if blocks is not None and not isinstance(blocks, list):
            return error_response("blocks 必须是数组")
        # 默认**不清状态**：切预设本来只想换世界，上下文留着更符合直觉
        clear_state = bool(payload.get("clear_state", False))
        try:
            result = self.store.apply_preset(preset_id, blocks=blocks)
        except Exception as exc:
            return error_response(f"应用预设失败：{exc}")
        warnings = list(result.get("warnings") or [])
        warnings.extend(self.engine.reload_config())
        repairs: list[str] = []
        if clear_state:
            cleared = await self.engine.clear_all_states()
        else:
            cleared = 0
            # 不清状态就得把状态修一遍：地图/动作换过之后，旧的地点与计划可能已经不存在
            repairs = await self.engine.repair_states_after_config_change()
        return json_response(
            {
                "ok": True,
                "id": preset_id,
                "blocks": list(result.get("blocks") or []),
                "cleared_sessions": cleared,
                "repairs": repairs,
                "warnings": warnings,
            }
        )

    async def api_preset_delete(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        preset_id = str(payload.get("id") or "").strip()
        if not self.store.delete_preset(preset_id):
            return error_response("找不到这个预设")
        return json_response({"ok": True})

    async def api_preset_rename(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        preset_id = str(payload.get("id") or "").strip()
        data = self.store.read_preset(preset_id)
        if not data:
            return error_response("找不到这个预设")
        data["name"] = str(payload.get("name") or "").strip() or preset_id
        if payload.get("note") is not None:
            data["note"] = str(payload.get("note") or "")
        warnings = self.store.write_preset(preset_id, data)
        return json_response({"ok": True, "warnings": warnings})

    async def api_preset_json(self):
        """GET：读出预设原文；POST：整段写回（导入 / 直接编辑都走这里）。"""

        if request.method == "POST":
            payload = await request.json(default={}) or {}
            guard = self._guard(payload)
            if guard is not None:
                return guard
            preset_id = str(payload.get("id") or "").strip()
            if not preset_id:
                return error_response("缺少预设 id")
            raw = payload.get("payload")
            if isinstance(raw, dict):
                data = raw
            else:
                text = str(payload.get("json") or "").strip()
                try:
                    data = json.loads(text) if text else {}
                except json.JSONDecodeError as exc:
                    return error_response(f"JSON 格式不对：{exc}")
            try:
                warnings = self.store.write_preset(preset_id, data)
            except Exception as exc:
                return error_response(f"写入预设失败：{exc}")
            return json_response({"ok": True, "id": preset_id, "warnings": warnings})
        guard = self._guard()
        if guard is not None:
            return guard
        preset_id = request.query.get("id", "") or ""
        data = self.store.read_preset(preset_id)
        if not data:
            return error_response("找不到这个预设")
        return json_response({"preset": data})

    async def api_backup(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        path = self.store.backup(str(payload.get("tag", "") or ""))
        return json_response({"ok": True, "file": path.name})

    async def api_history(self):
        """改动历史列表（新的在前）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        return json_response(
            {
                "items": self.store.list_history(),
                "keep": HISTORY_KEEP,
            }
        )

    async def api_history_item(self):
        """一条历史：快照内容 + 当前配置 + 逐块差异（前端据此画左右对比）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        snapshot_id = request.query.get("id", "") or ""
        if not snapshot_id:
            return error_response("缺少 id")
        try:
            return json_response(self.store.read_history(snapshot_id))
        except Exception as exc:
            return error_response(str(exc))

    async def api_history_restore(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        snapshot_id = str(payload.get("id") or "").strip()
        if not snapshot_id:
            return error_response("缺少 id")
        blocks = payload.get("blocks")
        picked = (
            [str(item) for item in blocks] if isinstance(blocks, list) else None
        )
        try:
            result = self.store.restore_history(snapshot_id, blocks=picked)
        except Exception as exc:
            return error_response(f"恢复失败：{exc}")
        self.engine.reload_config()
        return json_response({"ok": True, **result})

    async def api_history_delete(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        snapshot_id = str(payload.get("id") or "").strip()
        if not snapshot_id:
            return error_response("缺少 id")
        return json_response({"ok": self.store.delete_history(snapshot_id)})

    async def api_history_clear(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        return json_response({"ok": True, "removed": self.store.clear_history()})

    # ---------------- 全局设置看板自定义背景图库 ----------------

    _UI_BG_NAME_RE = re.compile(
        r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}\.(png|jpg|jpeg|webp|gif)$",
        re.IGNORECASE,
    )
    _UI_BG_MAX_BYTES = 12 * 1024 * 1024

    def _ui_bg_dir(self) -> Path:
        root = Path(self.store.data_dir) / "ui_backgrounds"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _safe_ui_bg_name(self, name: Any) -> str:
        raw = str(name or "").strip()
        if raw.startswith("custom:"):
            raw = raw[7:].strip()
        if not raw or ".." in raw or "/" in raw or "\\" in raw:
            return ""
        if not self._UI_BG_NAME_RE.match(raw):
            return ""
        return raw

    @staticmethod
    def _ui_bg_mime(ext: str) -> str:
        return {
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "webp": "image/webp",
            "gif": "image/gif",
        }.get(ext.lower().lstrip("."), "image/png")

    def _ui_bg_index_path(self) -> Path:
        return self._ui_bg_dir() / "index.json"

    def _read_ui_bg_index(self) -> dict[str, str]:
        path = self._ui_bg_index_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text("utf-8"))
        except Exception:
            return {}
        names = data.get("names") if isinstance(data, dict) else {}
        if not isinstance(names, dict):
            return {}
        return {str(k): str(v) for k, v in names.items() if k and v}

    def _write_ui_bg_index(self, names: dict[str, str]) -> None:
        path = self._ui_bg_index_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"names": names}, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, path)

    def _make_ui_bg_thumb(self, raw: bytes, ext: str) -> str:
        mime = self._ui_bg_mime(ext)
        if ext.lower() == "gif":
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        try:
            from PIL import Image, ImageOps  # type: ignore

            with Image.open(io.BytesIO(raw)) as img:
                img = ImageOps.exif_transpose(img)
                if img.width > 420:
                    ratio = 420.0 / float(img.width)
                    new_h = max(1, int(img.height * ratio))
                    img = img.resize((420, new_h), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                if img.mode in ("RGBA", "LA", "P") and ext.lower() in ("png", "webp"):
                    fmt = "WEBP" if ext.lower() == "webp" else "PNG"
                    out_mime = self._ui_bg_mime(fmt)
                    img.save(buf, format=fmt)
                else:
                    if img.mode != "RGB":
                        img = img.convert("RGB")
                    out_mime = "image/jpeg"
                    img.save(buf, format="JPEG", quality=84, optimize=True)
                return f"data:{out_mime};base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"
        except Exception:
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

    def _decode_ui_bg_upload(self, data_str: str) -> tuple[bytes, str]:
        text = str(data_str or "").strip()
        if not text:
            raise ValueError("请选择需要上传的图片文件")
        declared_ext = ""
        if text.startswith("data:"):
            header, sep, body = text.partition(",")
            if not sep or ";base64" not in header.lower():
                raise ValueError("仅支持 Base64 编码的图片数据")
            mime_part = header[5:].split(";", 1)[0].strip().lower()
            declared_ext = {
                "image/png": "png",
                "image/jpeg": "jpg",
                "image/jpg": "jpg",
                "image/webp": "webp",
                "image/gif": "gif",
            }.get(mime_part, "")
            if not declared_ext:
                raise ValueError("仅支持 PNG / JPG / WebP / GIF 格式图片")
            text = body
        try:
            raw = base64.b64decode(text, validate=True)
        except Exception as exc:
            raise ValueError("图片数据解码失败") from exc
        if not raw:
            raise ValueError("图片内容为空")
        if len(raw) > self._UI_BG_MAX_BYTES:
            raise ValueError("单张背景图片不能超过 12 MB")

        # 优先借助 Pillow 校验图文件头并做大图缩放与 EXIF 正向化
        try:
            from PIL import Image, ImageOps  # type: ignore

            with Image.open(io.BytesIO(raw)) as probe:
                fmt = str(probe.format or "").upper()
                probe.verify()
            ext = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp", "GIF": "gif"}.get(fmt, "")
            if not ext:
                raise ValueError("仅支持 PNG / JPG / WebP / GIF 格式图片")
            if ext == "gif":
                return raw, "gif"
            with Image.open(io.BytesIO(raw)) as img:
                transposed = ImageOps.exif_transpose(img)
                resized = transposed.width > 1920
                if resized:
                    ratio = 1920.0 / float(transposed.width)
                    new_h = max(1, int(transposed.height * ratio))
                    transposed = transposed.resize((1920, new_h), Image.Resampling.LANCZOS)
                if resized or len(raw) > 2 * 1024 * 1024:
                    buf = io.BytesIO()
                    if ext == "png":
                        transposed.save(buf, format="PNG", optimize=True)
                    elif ext == "webp":
                        transposed.save(buf, format="WEBP", quality=88)
                    else:
                        if transposed.mode != "RGB":
                            transposed = transposed.convert("RGB")
                        transposed.save(buf, format="JPEG", quality=88, optimize=True)
                    return buf.getvalue(), ext
            return raw, ext
        except ImportError:
            if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                return raw, "png"
            if raw.startswith(b"\xff\xd8\xff"):
                return raw, "jpg"
            if raw.startswith((b"GIF87a", b"GIF89a")):
                return raw, "gif"
            if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
                return raw, "webp"
            if declared_ext:
                raise ValueError("无法识别该图片文件格式")
            raise ValueError("仅支持 PNG / JPG / WebP / GIF 格式图片")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("图片文件解析失败，请更换有效图片") from exc

    async def api_ui_backgrounds(self):
        guard = self._guard()
        if guard is not None:
            return guard
        bg_dir = self._ui_bg_dir()
        names_map = self._read_ui_bg_index()
        rows: list[tuple[float, dict[str, Any]]] = []
        for entry in bg_dir.iterdir():
            if not entry.is_file():
                continue
            fname = self._safe_ui_bg_name(entry.name)
            if not fname:
                continue
            try:
                stat = entry.stat()
                raw = entry.read_bytes()
            except Exception:
                continue
            ext = fname.rsplit(".", 1)[-1].lower()
            rows.append(
                (
                    stat.st_mtime,
                    {
                        "id": f"custom:{fname}",
                        "filename": fname,
                        "name": names_map.get(fname) or fname.rsplit(".", 1)[0],
                        "size_bytes": len(raw),
                        "mtime": int(stat.st_mtime),
                        "thumb_url": self._make_ui_bg_thumb(raw, ext),
                    },
                )
            )
        rows.sort(key=lambda pair: pair[0], reverse=True)
        return json_response({"ok": True, "items": [item for _, item in rows]})

    async def api_ui_background_file(self):
        guard = self._guard()
        if guard is not None:
            return guard
        fname = self._safe_ui_bg_name(request.query.get("name", ""))
        if not fname:
            return error_response("背景图片文件名不合法", status_code=400)
        bg_dir = self._ui_bg_dir().resolve()
        target = (bg_dir / fname).resolve()
        if target.parent != bg_dir or not target.is_file():
            return json_response({"ok": False, "reason": "背景图片不存在"}, status=404)
        ext = fname.rsplit(".", 1)[-1].lower()
        mime = self._ui_bg_mime(ext)
        raw = target.read_bytes()
        return json_response(
            {
                "ok": True,
                "id": f"custom:{fname}",
                "filename": fname,
                "mime": mime,
                "size_bytes": len(raw),
                "data_url": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}",
            }
        )

    async def api_ui_background_upload(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            return error_response("请求体格式不正确", status_code=400)
        try:
            raw, ext = self._decode_ui_bg_upload(str(payload.get("data") or ""))
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        bg_dir = self._ui_bg_dir().resolve()
        fname = f"bg_{int(time.time())}_{uuid.uuid4().hex[:8]}.{ext}"
        target = (bg_dir / fname).resolve()
        tmp = (bg_dir / f"{fname}.tmp").resolve()
        tmp.write_bytes(raw)
        os.replace(tmp, target)

        raw_name = " ".join(str(payload.get("name") or "").split())
        display = (raw_name.rsplit(".", 1)[0] if "." in raw_name else raw_name)[:40] or "自定义背景"
        names_map = self._read_ui_bg_index()
        names_map[fname] = display
        self._write_ui_bg_index(names_map)

        mime = self._ui_bg_mime(ext)
        data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        return json_response(
            {
                "ok": True,
                "item": {
                    "id": f"custom:{fname}",
                    "filename": fname,
                    "name": display,
                    "size_bytes": len(raw),
                    "mtime": int(time.time()),
                    "thumb_url": self._make_ui_bg_thumb(raw, ext),
                    "data_url": data_url,
                },
            }
        )

    async def api_ui_background_delete(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            return error_response("请求体格式不正确", status_code=400)
        fname = self._safe_ui_bg_name(payload.get("name") or "")
        if not fname:
            return error_response("背景图片文件名不合法", status_code=400)
        bg_dir = self._ui_bg_dir().resolve()
        target = (bg_dir / fname).resolve()
        if target.parent != bg_dir:
            return error_response("背景图片路径不合法", status_code=400)
        existed = target.is_file()
        if existed:
            target.unlink()
        names_map = self._read_ui_bg_index()
        if fname in names_map:
            names_map.pop(fname, None)
            self._write_ui_bg_index(names_map)
        return json_response({"ok": True, "removed": existed})
