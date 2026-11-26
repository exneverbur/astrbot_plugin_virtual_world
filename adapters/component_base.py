"""VirtualWorldPlugin 内部组件透明委托基类。"""

from __future__ import annotations

from typing import Any


class PluginComponent:
    """插件内部子管线基类：方法内聚在独立组件，状态与覆写透明共享宿主 plugin 实例。"""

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
