"""扩展包配置面板接口与未来 Extension v2 子路由网关控制器。"""

from __future__ import annotations

from typing import Any
from astrbot.api.web import json_response
from astrbot.api.web import request

from .base import BaseController, _main_override


class ExtensionsController(BaseController):
    async def api_extensions(self):
        """扩展包：读设置与数据 / 保存设置。

        插件自己不认识任何扩展；这里只是把挂上来的扩展的字段定义和值原样交给设置页。
        """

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
                # 口径和别的接口一样：失败也是 HTTP 200，错误放在 body 里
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
