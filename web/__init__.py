"""Web 编辑器后端子包（鉴权、路由注册表与领域控制器）。"""

from __future__ import annotations

from .auth import EditorAuth
from .controllers import WebControllers, web_for
from .router import _register_web_apis

__all__ = [
    "EditorAuth",
    "WebControllers",
    "_register_web_apis",
    "web_for",
]
