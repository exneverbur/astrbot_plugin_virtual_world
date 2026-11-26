"""Domain repository components for ``core.db.Database``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .agent_knowledge_repo import AgentKnowledgeRepository
from .event_log_repo import EventLogRepository
from .meme_repo import MemeRepository
from .memory_repo import MemoryRepository
from .migrations import run_all_migrations
from .profile_repo import ProfileRepository
from .state_kv_repo import StateKvRepository
from .topic_repo import TopicRepository

if TYPE_CHECKING:
    from ..db import Database


class DatabaseRepositories:
    """Composition root holding domain repositories bound to a ``Database`` instance."""

    def __init__(self, db: Database) -> None:
        self.state_kv = StateKvRepository(db)
        self.memory = MemoryRepository(db)
        self.profile = ProfileRepository(db)
        self.event_log = EventLogRepository(db)
        self.topic = TopicRepository(db)
        self.meme = MemeRepository(db)
        self.agent_knowledge = AgentKnowledgeRepository(db)


__all__ = [
    "AgentKnowledgeRepository",
    "DatabaseRepositories",
    "EventLogRepository",
    "MemeRepository",
    "MemoryRepository",
    "ProfileRepository",
    "StateKvRepository",
    "TopicRepository",
    "run_all_migrations",
]
