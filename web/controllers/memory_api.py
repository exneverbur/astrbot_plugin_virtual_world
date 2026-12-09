"""长期记忆 CRUD、批量整理、导入导出、会话摘要与提示词预览控制器。"""

from __future__ import annotations

from typing import Any
from ...core.prompt import prompt_section_index
from astrbot.api.web import error_response
from astrbot.api.web import json_response
from astrbot.api.web import request

from .base import BaseController, _main_override


class MemoryController(BaseController):
    async def api_memories(self):
        guard = self._guard()
        if guard is not None:
            return guard
        # 记忆按会话各存一份，但会话组要一起看（组里几个群共用同一段经历）
        session_ids = self._memory_sessions(request.query.get("session", ""))
        node_id = request.query.get("node_id", "") or None
        memory_type = request.query.get("type", "") or None
        scope = request.query.get("scope", "") or None
        keyword = request.query.get("q", "") or ""
        rows = await self.db.call(
            "query_memories",
            session_ids=session_ids or None,
            node_id=node_id,
            memory_type=memory_type,
            scope=scope,
            limit=500,
        )
        if keyword:
            rows = [row for row in rows if keyword in str(row.get("content", ""))]
        return json_response({"memories": rows})

    async def api_memory_create(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session_id"))
        content = str(payload.get("content", "") or "").strip()
        if not session_id or not content:
            return error_response("缺少 session_id 或 content")
        memory_id = self.engine.memory.remember(
            session_id=session_id,
            persona_id=str(payload.get("persona_id", "") or ""),
            node_id=str(payload.get("node_id", "") or ""),
            content=content,
            memory_type=str(payload.get("type", "scene") or "scene"),
            related_users=[str(u) for u in payload.get("related_users", []) or []],
            emotion=str(payload.get("emotion", "") or ""),
            weight=float(payload.get("weight", 0.5) or 0.5),
            scope=payload.get("scope") or None,
            source="manual",
        )
        return json_response({"ok": True, "id": memory_id})

    async def api_summary_save(self):
        """手改某一份会话摘要（用户 m11096 第 12 条；传空文本就是删掉）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session"))
        if not session_id:
            return error_response("缺少 session")
        target = str(payload.get("target") or session_id)
        result = await self.engine.set_chat_summary(
            session_id, target, str(payload.get("text") or "")
        )
        return json_response(result)

    async def api_memory_tidy(self):
        """把同一句话记了好几遍的合并掉（用户 m11096 第 16 条）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_ids = self._memory_sessions(str(payload.get("session", "") or ""))
        if not session_ids:
            return error_response("缺少 session")
        result = self.engine.memory.tidy(session_ids=session_ids)
        merged = int(result.get("merged") or 0)
        return json_response(
            {
                "ok": True,
                "checked": int(result.get("checked") or 0),
                "merged": merged,
                "message": f"整理了 {int(result.get('checked') or 0)} 条，"
                + (f"合并掉 {merged} 条重复的。" if merged else "没发现重复的。"),
            }
        )

    async def api_memory_update(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        memory_id = payload.get("id")
        if not memory_id:
            return error_response("缺少 id")
        fields = {
            key: payload[key]
            for key in ("content", "emotion", "weight", "node_id", "type", "scope")
            if key in payload
        }
        # 空作用域在召回时匹配不上任何模式，等于把这条记忆"藏起来"，
        # 所以编辑器选了「用默认作用域」时不要真的写空串。
        if not str(fields.get("scope", "") or "").strip():
            fields.pop("scope", None)
        await self.db.call("update_memory", int(memory_id), **fields)
        return json_response({"ok": True})

    async def api_memory_delete(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        memory_id = payload.get("id")
        if not memory_id:
            return error_response("缺少 id")
        removed = await self.db.call("delete_memories", memory_id=int(memory_id))
        return json_response({"ok": True, "removed": removed})

    async def api_memory_delete_batch(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        ids = payload.get("ids")
        if not isinstance(ids, list) or not ids:
            return error_response("缺少 ids")
        removed = await self.db.call("delete_memories_by_ids", [int(item) for item in ids])
        return json_response({"ok": True, "removed": removed})

    async def api_memory_clear(self):
        """清空记忆。带 session 只清这个会话，不带则清全部。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        # 记忆按会话各存一份：选了会话组就把组里每个会话的都清掉
        sessions = self._memory_sessions(payload.get("session"))
        if sessions:
            removed = 0
            for item in sessions:
                removed += int(await self.db.call("clear_memories", item) or 0)
        else:
            removed = int(await self.db.call("clear_memories", None) or 0)
        return json_response({"ok": True, "removed": removed})

    async def api_memory_stats(self):
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = request.query.get("session", "") or None
        stats = await self.db.call(
            "memory_stats",
            session_ids=self._memory_sessions(session_id) or None,
        )
        return json_response(stats)

    async def api_memory_export(self):
        guard = self._guard()
        if guard is not None:
            return guard
        data = {
            "world": self.store.raw_world(),
            "schedules": self.store.raw_schedules(),
            "sessions": self.store.raw_sessions(),
            "memories": await self.db.call("query_memories", limit=100000),
        }
        return json_response(data)

    async def api_memory_import(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        memories = payload.get("memories")
        if not isinstance(memories, list):
            return error_response("memories 必须是数组")
        imported = 0
        for item in memories:
            if not isinstance(item, dict) or not item.get("content"):
                continue
            self.engine.memory.remember(
                session_id=str(item.get("session_id", "") or ""),
                persona_id=str(item.get("persona_id", "") or ""),
                node_id=str(item.get("node_id", "") or ""),
                content=str(item.get("content")),
                memory_type=str(item.get("type", "scene") or "scene"),
                related_users=[str(u) for u in item.get("related_users", []) or []],
                emotion=str(item.get("emotion", "") or ""),
                weight=float(item.get("weight", 0.5) or 0.5),
                scope=item.get("scope") or None,
                source="import",
            )
            imported += 1
        return json_response({"ok": True, "imported": imported})

    async def api_memory_recall_traces(self):
        guard = self._guard()
        if guard is not None:
            return guard
        session_raw = request.query.get("session", "") or ""
        session_ids = self._memory_sessions(session_raw) or None
        try:
            limit = int(request.query.get("limit", 30) or 30)
        except (TypeError, ValueError):
            limit = 30
        limit = max(1, min(limit, 80))
        reader = getattr(self.engine, "memory_recall_traces", None)
        traces = reader(session_ids=session_ids, limit=limit) if callable(reader) else []
        ready_fn = getattr(self.engine, "_memory_semantic_ready", None)
        semantic_ready = bool(ready_fn()) if callable(ready_fn) else False
        return json_response(
            {
                "ok": True,
                "traces": traces,
                "semantic_ready": semantic_ready,
            }
        )

    async def api_memory_recall_traces_clear(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_raw = str(payload.get("session") or request.query.get("session", "") or "")
        session_ids = self._memory_sessions(session_raw) or None
        clear_fn = getattr(self.engine, "clear_memory_recall_traces", None)
        removed = int(clear_fn(session_ids=session_ids) or 0) if callable(clear_fn) else 0
        return json_response({"ok": True, "removed": removed})

    async def api_prompt(self):
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = request.query.get("session", "") or ""
        mode = request.query.get("mode", "takeover") or "takeover"
        if not session_id:
            return error_response("缺少 session 参数")
        session_id = self._scope(session_id)
        if mode == "autonomous":
            text = await self.engine.preview_autonomous_prompt(session_id)
        else:
            text = await self.engine.preview_last_reply_request(session_id)
        trace = getattr(self.engine, "call_trace", None)
        return json_response(
            {
                "prompt": text,
                "chars": len(text),
                # 分段索引：编辑器里直接显示，避免"某一段是不是没进去"只能靠肉眼找
                "sections": prompt_section_index(text),
                # 状态槽：调试页要能看出"槽里有东西但没进提示词"（过期了）这种情形
                "state_slots": await self.engine.preview_state_slots(session_id),
                # 这一轮抽到哪几条声音样例：提示词两万字，不点出来根本找不着
                "voice_samples": await self.engine.preview_voice_samples(session_id),
                # 收图失败流水（2026-10-20）：她"看不见图"时，调试页要能说出是哪一步掉的
                "media_cache": self.engine.recent_media_cache_failures(limit=8),
                # P0-1：最近几类**真实**请求（回复 / 自主 / Agent / 续说 / 辅助 / 生成）
                # 与"模拟预览"分开放，页面才不会把预览当成实跑
                "calls": trace.rows(limit=12) if trace is not None else [],
                "call_summary": trace.summary() if trace is not None else {},
                "config_revision": int(getattr(self.engine, "config_revision", 0) or 0),
            }
        )
