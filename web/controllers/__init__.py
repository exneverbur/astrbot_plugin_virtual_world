"""Web 编辑器领域控制器集合。"""

from __future__ import annotations

from typing import Any

from .auth_api import AuthController
from .extensions_api import ExtensionsController
from .topics_api import TopicsController
from .meme_api import MemeController
from .profile_api import ProfileController
from .persona_api import PersonaController
from .world_api import WorldConfigController
from .state_logs_api import StateLogsController
from .memory_api import MemoryController
from .agent_growth_api import AgentGrowthController


class WebControllers:
    """按业务领域聚合的 Web 控制器门面。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.auth = AuthController(plugin)
        self.extensions = ExtensionsController(plugin)
        self.topics = TopicsController(plugin)
        self.meme = MemeController(plugin)
        self.profile = ProfileController(plugin)
        self.persona = PersonaController(plugin)
        self.world = WorldConfigController(plugin)
        self.state_logs = StateLogsController(plugin)
        self.memory = MemoryController(plugin)
        self.agent_growth = AgentGrowthController(plugin)


def web_for(plugin: Any) -> WebControllers:
    """取（或懒建）挂在插件实例上的 WebControllers，兼容裸 SimpleNamespace 测试替身。"""

    d = getattr(plugin, '__dict__', None)
    if isinstance(d, dict):
        existing = d.get('_web_controllers')
        if existing is not None:
            return existing
        created = WebControllers(plugin)
        d['_web_controllers'] = created
        return created
    return WebControllers(plugin)

__all__ = [
    "WebControllers",
    "web_for",
    "AuthController",
    "ExtensionsController",
    "TopicsController",
    "MemeController",
    "ProfileController",
    "PersonaController",
    "WorldConfigController",
    "StateLogsController",
    "MemoryController",
    "AgentGrowthController",
]
