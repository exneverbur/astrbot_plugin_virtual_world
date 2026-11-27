"""Authenticated Web Gateway for SOLIS Extension System v2 (``/{plugin}/ext/<ext_id>/*``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if "." in (__package__ or ""):
    from ..core.host_log import logger
else:
    from core.host_log import logger  # type: ignore[no-redef]

if TYPE_CHECKING:
    from .base import WorldExtension
    from .sdk import HostSDK


@dataclass(frozen=True)
class WebRequestContext:
    """Normalized HTTP request passed to ``@web_route`` handlers."""

    ext_id: str
    path: str
    method: str
    query: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)


class ExtensionWebGateway:
    """Routes ``/ext/<ext_id>/<subpath>`` requests to registered ``WorldExtension`` routes."""

    async def dispatch(
        self,
        ext: WorldExtension | None,
        sdk: HostSDK | None,
        *,
        ext_id: str,
        subpath: str = "",
        method: str = "GET",
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if ext is None or sdk is None:
            return 404, {"ok": False, "error": f"未找到扩展：{ext_id}"}

        norm_path = "/" + str(subpath or "").strip().lstrip("/")
        norm_method = str(method or "GET").upper()
        req = WebRequestContext(
            ext_id=str(ext_id),
            path=norm_path,
            method=norm_method,
            query={str(k): str(v) for k, v in dict(query or {}).items()},
            body=dict(body or {}) if isinstance(body, dict) else {},
        )

        matched_path = False
        for route_spec, handler in ext.collect_web_routes():
            if route_spec.path != norm_path:
                continue
            matched_path = True
            if norm_method not in route_spec.methods:
                continue
            try:
                try:
                    res = handler(req, sdk)
                except TypeError:
                    res = handler(req)
                if hasattr(res, "__await__"):
                    res = await res
            except Exception as exc:
                logger.warning(
                    "[vw-ext] 扩展「%s」Web 路由 %s %s 异常：%s",
                    ext_id,
                    norm_method,
                    norm_path,
                    exc,
                )
                return 200, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], int):
                return int(res[0]), dict(res[1]) if isinstance(res[1], dict) else {"ok": True, "data": res[1]}
            if isinstance(res, dict):
                payload = dict(res)
                payload.setdefault("ok", True)
                return 200, payload
            return 200, {"ok": True, "data": res}

        if matched_path:
            return 405, {"ok": False, "error": f"不支持的请求方法：{norm_method}"}

        fallback = await ext.handle_web_request(req, sdk)
        if fallback is not None:
            out = dict(fallback)
            out.setdefault("ok", True)
            return 200, out
        return 404, {"ok": False, "error": f"扩展「{ext_id}」未注册路由：{norm_path}"}
