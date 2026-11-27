"""扩展包配置面板接口与 SOLIS Extension v2 子路由网关控制器。"""

from __future__ import annotations

from typing import Any
from astrbot.api.web import json_response, request

from .base import BaseController


class ExtensionsController(BaseController):
    async def api_extensions(self):
        """扩展包：读设置与面板数据 / 保存设置。"""

        guard = self._guard()
        if guard is not None:
            return guard
        if request.method.upper() == "POST":
            payload = await request.json(default={}) or {}
            problems: list[str] = []
            saved = self.extension_host.save_settings(
                dict(payload.get("values") or {}), errors=problems
            )
            if problems:
                return json_response(
                    {"ok": False, "error": "；".join(problems), "saved": saved}
                )
            return json_response({"ok": True, "saved": saved})
        session_id = self._scope(request.query.get("session", ""))
        state = None
        if session_id:
            try:
                state = await self.engine.load_state(session_id, cold_start=False)
            except Exception:
                state = None
        return json_response(self.extension_host.snapshot(state))

    async def api_ext_gateway(self, ext_id: str = "", subpath: str = ""):
        """统一鉴权的扩展子路由网关：``/{PLUGIN_NAME}/ext/<ext_id>/<subpath>``。"""

        method = str(getattr(request, "method", "GET") or "GET").upper()
        body: dict[str, Any] = {}
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            raw_body = await request.json(default={})
            if isinstance(raw_body, dict):
                body = raw_body
        guard = self._guard(body if body else None)
        if guard is not None:
            return guard
        raw_q = getattr(request, "query", None)
        if raw_q is None:
            query: dict[str, Any] = {}
        elif hasattr(raw_q, "items"):
            query = dict(raw_q.items())
        else:
            query = dict(getattr(raw_q, "_data", {}) or {})
        status, payload = await self.extension_host.dispatch_web(
            ext_id,
            subpath,
            method=method,
            query=query,
            body=body,
        )
        if status == 200:
            return json_response(payload)
        try:
            return json_response(payload, status_code=status)
        except TypeError:
            return json_response(payload)
