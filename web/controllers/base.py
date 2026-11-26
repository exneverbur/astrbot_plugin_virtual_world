"""Web 控制器公共基类与宿主上下文透明委托门面。"""

from __future__ import annotations

import sys
from typing import Any


def _main_override(name: str, default: Any) -> Any:
    """兼容单测在 main 模块上动态打桩符号（如 STATE_TICK_WAIT_SECONDS / build_agent_runs）。"""

    pkg = (__package__ or "").split(".")[0]
    if pkg:
        for mod_name in (f"{pkg}.main", pkg):
            mod = sys.modules.get(mod_name)
            if mod is not None and hasattr(mod, name):
                return getattr(mod, name)
    return default


class BaseController:
    """领域 Web 控制器基类。

    控制器自身只封装路由处理方法；所有运行时状态（engine / store / db / auth / 缓存）
    统一透传读写宿主 ``plugin`` 实例，确保跨控制器与单测夹具零状态分裂。
    """

    def __init__(self, plugin: Any) -> None:
        object.__setattr__(self, "plugin", plugin)

    def __getattribute__(self, name: str) -> Any:
        if name in ("plugin", "__class__", "__dict__"):
            return object.__getattribute__(self, name)
        plugin = object.__getattribute__(self, "plugin")
        pdict = getattr(plugin, "__dict__", None)
        if isinstance(pdict, dict) and name in pdict:
            return pdict[name]
        try:
            return object.__getattribute__(self, name)
        except AttributeError:
            return getattr(plugin, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "plugin":
            object.__setattr__(self, name, value)
            return
        setattr(object.__getattribute__(self, "plugin"), name, value)
