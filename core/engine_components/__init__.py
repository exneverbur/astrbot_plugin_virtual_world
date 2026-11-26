"""Domain subsystem composition root for ``VirtualWorldEngine``."""

from __future__ import annotations

from typing import Any

from .sessions import SessionSubsystem
from .state_vitals import StateVitalsSubsystem
from .events_engine import EventsSubsystem
from .sleep_dream import SleepDreamSubsystem
from .topic_pipeline import TopicSubsystem
from .meme_media import MemeMediaSubsystem
from .reply_pipeline import ReplySubsystem
from .outbound_context import OutboundContextSubsystem
from .tick_schedule import TickScheduleSubsystem
from .action_agent import ActionAgentSubsystem


class EngineSubsystems:
    """Container of domain subsystems bound to a ``VirtualWorldEngine`` instance."""

    def __init__(self, engine: Any) -> None:
        self.sessions = SessionSubsystem(engine)
        self.state_vitals = StateVitalsSubsystem(engine)
        self.events_engine = EventsSubsystem(engine)
        self.sleep_dream = SleepDreamSubsystem(engine)
        self.topic_pipeline = TopicSubsystem(engine)
        self.meme_media = MemeMediaSubsystem(engine)
        self.reply_pipeline = ReplySubsystem(engine)
        self.outbound_context = OutboundContextSubsystem(engine)
        self.tick_schedule = TickScheduleSubsystem(engine)
        self.action_agent = ActionAgentSubsystem(engine)


def subsystems_for(engine: Any) -> EngineSubsystems:
    """Lazily resolve or attach ``EngineSubsystems`` (supports test subclasses without ``__init__``)."""
    subs = getattr(engine, "_engine_subsystems", None)
    if subs is None:
        subs = EngineSubsystems(engine)
        try:
            object.__setattr__(engine, "_engine_subsystems", subs)
        except Exception:
            setattr(engine, "_engine_subsystems", subs)
    return subs


__all__ = [
    "EngineSubsystems",
    "subsystems_for",
    "SessionSubsystem",
    "StateVitalsSubsystem",
    "EventsSubsystem",
    "SleepDreamSubsystem",
    "TopicSubsystem",
    "MemeMediaSubsystem",
    "ReplySubsystem",
    "OutboundContextSubsystem",
    "TickScheduleSubsystem",
    "ActionAgentSubsystem",
]
