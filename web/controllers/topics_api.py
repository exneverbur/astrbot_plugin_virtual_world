"""谈资（阶段C）CRUD、分享记录、最近召回与来源事件接口控制器。"""

from __future__ import annotations

from typing import Any
from ...core.experience import ExperienceError
from ...core.experience import TopicNotFound
from ...core.experience import TopicVersionConflict
from ...protocol import _positive_float
from ...protocol import _positive_int
from astrbot.api.web import error_response
from astrbot.api.web import json_response
from astrbot.api.web import request

from .base import BaseController, _main_override


class TopicsController(BaseController):
    def _topic_error(self, exc: Exception) -> Any:
        """把谈资层的异常翻成 HTTP：冲突 409、找不到 404、其它 400。"""

        if isinstance(exc, TopicVersionConflict):
            return error_response(str(exc), status_code=409)
        if isinstance(exc, TopicNotFound):
            return error_response(str(exc), status_code=404)
        if isinstance(exc, ExperienceError):
            return error_response(str(exc), status_code=400)
        return error_response(f"谈资操作失败：{exc}")

    async def api_topics(self):
        query = request.query
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(query.get("session", ""))
        limit = _positive_int(query.get("limit"), 20)
        try:
            payload = await self.engine.topics_page(
                session_id=session_id,
                status=str(query.get("status", "") or ""),
                source=str(query.get("source", "") or ""),
                cursor=str(query.get("cursor", "") or ""),
                limit=limit,
            )
        except ExperienceError as exc:
            return self._topic_error(exc)
        payload["session"] = session_id
        return json_response(payload)

    async def api_topic_recall(self):
        """最近几次谈资召回的轨迹（只读）：编辑器「最近召回」拿它给管理员看。

        读不到、功能关着、还没记录都不算错，一律 ``ok=False`` + HTTP 200，绝不 500。
        """

        query = request.query
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(query.get("session", ""))
        limit = max(1, min(20, _positive_int(query.get("limit"), 5)))
        try:
            if not self.engine.topics_enabled():
                return json_response({"ok": False, "reason": "谈资功能没开", "session": session_id})
            if not session_id:
                return json_response({"ok": False, "reason": "要指定是哪个会话", "session": session_id})
            stored = await self.db.call("kv_get", f"topic-recall:{session_id}")
            records = stored.get("records") if isinstance(stored, dict) else None
            rows = [row for row in records if isinstance(row, dict)][:limit] if isinstance(records, list) else []
            if not rows:
                return json_response({"ok": False, "reason": "还没有召回记录", "session": session_id})
            return json_response({"ok": True, "session": session_id, "records": rows, "count": len(rows)})
        except Exception as exc:
            return json_response({"ok": False, "reason": f"读不到召回记录：{exc}", "session": session_id})

    async def api_topic_detail(self):
        query = request.query
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(query.get("session", ""))
        topic_id = str(query.get("topic", "") or "")
        if not topic_id:
            return error_response("要指定是哪一条谈资", status_code=400)
        try:
            payload = await self.engine.topic_detail(
                session_id=session_id, topic_id=topic_id
            )
        except (ExperienceError, TopicNotFound, TopicVersionConflict) as exc:
            return self._topic_error(exc)
        payload["session"] = session_id
        return json_response(payload)

    async def api_topic_create(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session", ""))
        summary = str(payload.get("summary", "") or "").strip()
        if not summary:
            return error_response("写点什么再存", status_code=400)
        details = payload.get("details") if isinstance(payload.get("details"), dict) else {}
        try:
            topic = await self.engine.create_manual_topic(
                session_id=session_id,
                summary=summary,
                details=details,
                importance=_positive_float(payload.get("importance"), 0.0),
                pinned=bool(payload.get("pinned")),
            )
        except (ExperienceError, TopicNotFound, TopicVersionConflict) as exc:
            return self._topic_error(exc)
        return json_response({"ok": True, "topic": self.engine.topic_row(topic)})

    async def api_topic_update(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session", ""))
        topic_id = str(payload.get("topic", "") or "")
        if not topic_id:
            return error_response("要指定是哪一条谈资", status_code=400)
        version = _positive_int(payload.get("version"), 0)
        if version <= 0:
            # 计划 §7 C6：改/删必须带 version，否则"覆盖别人刚改过的版本"没法防
            return error_response("要带上这条谈资的版本号（version）", status_code=400)
        fields: dict[str, Any] = {}
        if "summary" in payload:
            fields["summary"] = str(payload.get("summary", "") or "")
        if isinstance(payload.get("details"), dict):
            fields["details"] = dict(payload["details"])
        if "status" in payload:
            fields["status"] = str(payload.get("status", "") or "")
        if "pinned" in payload:
            fields["pinned"] = bool(payload.get("pinned"))
        if "importance" in payload:
            fields["importance"] = _positive_float(payload.get("importance"), 0.0)
        try:
            topic = await self.engine.update_topic(
                session_id=session_id,
                topic_id=topic_id,
                version=version,
                **fields,
            )
        except (ExperienceError, TopicNotFound, TopicVersionConflict) as exc:
            return self._topic_error(exc)
        return json_response({"ok": True, "topic": self.engine.topic_row(topic)})

    async def api_topic_delete(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session", ""))
        topic_id = str(payload.get("topic", "") or "")
        if not topic_id:
            return error_response("要指定是哪一条谈资", status_code=400)
        version = _positive_int(payload.get("version"), 0)
        if version <= 0:
            return error_response("要带上这条谈资的版本号（version）", status_code=400)
        try:
            topic = await self.engine.delete_topic(
                session_id=session_id,
                topic_id=topic_id,
                version=version,
            )
        except (ExperienceError, TopicNotFound, TopicVersionConflict) as exc:
            return self._topic_error(exc)
        return json_response({"ok": True, "topic": self.engine.topic_row(topic)})

    async def api_topic_shares(self):
        query = request.query
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(query.get("session", ""))
        topic_id = str(query.get("topic", "") or "")
        if not topic_id:
            return error_response("要指定是哪一条谈资", status_code=400)
        try:
            shares = await self.engine.topic_shares(
                session_id=session_id, topic_id=topic_id
            )
        except (ExperienceError, TopicNotFound, TopicVersionConflict) as exc:
            return self._topic_error(exc)
        return json_response({"shares": shares})

    async def api_experience(self):
        query = request.query
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(query.get("session", ""))
        source_id = str(query.get("id", "") or "")
        if not source_id:
            return error_response("要指定是哪一条来源", status_code=400)
        try:
            payload = await self.engine.experience_detail(
                session_id=session_id, source_id=source_id
            )
        except (ExperienceError, TopicNotFound, TopicVersionConflict) as exc:
            return self._topic_error(exc)
        payload["session"] = session_id
        return json_response(payload)
