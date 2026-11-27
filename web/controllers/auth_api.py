"""编辑器登录鉴权、密码修改与会话作用域解析控制器。"""

from __future__ import annotations

from typing import Any
from astrbot.api.web import error_response
from astrbot.api.web import json_response
from astrbot.api.web import request

from .base import BaseController, _main_override


class AuthController(BaseController):
    def _guard(self, payload: dict[str, Any] | None = None) -> Any:
        """统一鉴权：返回错误响应或 None。"""

        token = request.query.get("token", "") or ""
        if not token and isinstance(payload, dict):
            token = str(payload.get("token", "") or "")
        if not token:
            headers = getattr(request, "headers", None) or {}
            auth_hdr = str(headers.get("Authorization") or headers.get("authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                token = auth_hdr[7:].strip()
            elif headers.get("X-VW-Token"):
                token = str(headers.get("X-VW-Token") or "").strip()
        if self.auth.check(token):
            return None
        return error_response("需要先登录编辑器", status_code=401)

    def _scope(self, value: Any) -> str:
        """编辑器里选的可能是会话，也可能是会话组。

        会话组要落到它的代表会话上（她的状态、日志、日程都挂在那儿）。
        """

        text = str(value or "").strip()
        if not text:
            return ""
        engine = getattr(self, "engine", None)
        if engine is None:
            return text
        try:
            return engine.scope_session(text)
        except Exception:
            return text

    def _memory_sessions(self, value: Any) -> list[str]:
        """记忆按会话各存一份；查的时候把同组的会话一起当条件。

        编辑器里可能选的是会话组：那就展开成组里的所有会话。
        """

        engine = getattr(self, "engine", None)
        if engine is None:
            text = str(value or "").strip()
            return [text] if text else []
        try:
            return engine.group_sessions(self._scope(value))
        except Exception:
            text = str(value or "").strip()
            return [text] if text else []

    async def api_auth_status(self):
        return json_response(
            {
                "password_required": self.auth.has_password(),
                "locked_seconds": self.auth.locked(),
                "llm_provider_id": self.llm_provider_id,
                "tick_interval": self.tick_interval,
                "decider_interval": self.decider_interval,
            }
        )

    async def api_auth_login(self):
        payload = await request.json(default={}) or {}
        wait = self.auth.locked()
        if wait > 0:
            return error_response(f"失败次数过多，请 {wait} 秒后再试", status_code=429)
        if not self.auth.has_password():
            return json_response({"token": "", "password_required": False})
        if not self.auth.verify(str(payload.get("password", ""))):
            self.auth.note_failure()
            return error_response("密码不正确", status_code=401)
        return json_response({"token": self.auth.issue_token(), "password_required": True})

    async def api_auth_logout(self):
        payload = await request.json(default={}) or {}
        self.auth.revoke(str(payload.get("token", "") or ""))
        return json_response({"ok": True})

    async def api_auth_password(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        new_password = str(payload.get("new_password", "") or "")
        if self.auth.has_password() and not self.auth.verify(
            str(payload.get("old_password", ""))
        ):
            return error_response("旧密码不正确", status_code=403)
        self.auth.set_password(new_password)
        return json_response({"ok": True, "password_required": self.auth.has_password()})
