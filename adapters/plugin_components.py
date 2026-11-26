"""VirtualWorldPlugin 内部支撑子管线聚合门面。"""

from __future__ import annotations

from typing import Any

from .companion_interop import CompanionInterop
from .image_pipeline import PluginImagePipeline
from .debug_reports import PluginDebugReports
from .runtime_wiring import PluginRuntimeWiring


class PluginComponents:
    """插件内部支撑管线集合（跨插件联动、收图管线、诊断报告、运行时装配）。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.interop = CompanionInterop(plugin)
        self.images = PluginImagePipeline(plugin)
        self.reports = PluginDebugReports(plugin)
        self.wiring = PluginRuntimeWiring(plugin)


def components_for(plugin: Any) -> PluginComponents:
    """取（或懒建）挂在插件实例上的 PluginComponents，兼容 object.__new__ 测试桩。"""

    d = getattr(plugin, '__dict__', None)
    if isinstance(d, dict):
        existing = d.get('_plugin_components')
        if existing is not None:
            return existing
        created = PluginComponents(plugin)
        d['_plugin_components'] = created
        return created
    return PluginComponents(plugin)
