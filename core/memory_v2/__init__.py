"""Memory v2 package: modular memory retrieval, timeline assembly, lifecycle & knowledge."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "MemoryIndexQueue": (".index_queue", "MemoryIndexQueue"),
    "ask_two_pass_consolidation": (".consolidate_passes", "ask_two_pass_consolidation"),
    "cluster_and_order_memories": (".timeline_render", "cluster_and_order_memories"),
    "compute_expires_at": (".fact_lifecycle", "compute_expires_at"),
    "cosine": (".timeline_render", "cosine"),
    "filter_active_facts": (".fact_lifecycle", "filter_active_facts"),
    "filter_pure_user_events": (".consolidate_passes", "filter_pure_user_events"),
    "is_fact_expired": (".fact_lifecycle", "is_fact_expired"),
    "merge_two_pass_payloads": (".consolidate_passes", "merge_two_pass_payloads"),
    "recall_knowledge_note": (".knowledge_sink", "recall_knowledge_note"),
    "recall_with_association": (".associative_recall", "recall_with_association"),
    "render_memory_timeline": (".timeline_render", "render_memory_timeline"),
    "rerank_memories": (".associative_recall", "rerank_memories"),
    "should_run_night_trust": (".consolidate_passes", "should_run_night_trust"),
    "should_skip_night_affinity": (".consolidate_passes", "should_skip_night_affinity"),
    "strip_disallowed_proposal_fields": (
        ".consolidate_passes",
        "strip_disallowed_proposal_fields",
    ),
    "TRUST_PHRASES": (".trust_engine", "TRUST_PHRASES"),
    "annotate_suggestions_with_trust": (".trust_engine", "annotate_suggestions_with_trust"),
    "build_event_trust_block": (".trust_engine", "build_event_trust_block"),
    "current_step_contributions": (".trust_engine", "current_step_contributions"),
    "format_trust_reason_tail": (".trust_engine", "format_trust_reason_tail"),
    "settle_event_trust": (".trust_engine", "settle_event_trust"),
    "trust_phrase": (".trust_engine", "trust_phrase"),
    "trust_roll_modifier": (".trust_engine", "trust_roll_modifier"),
}

__all__ = sorted(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    mod = import_module(mod_name, __name__)
    return getattr(mod, attr)
