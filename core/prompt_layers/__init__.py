"""Composition root for ``PromptBuilder`` layers."""

from __future__ import annotations

from typing import Any

from .identity_scene import IdentitySceneLayer
from .runtime_context import RuntimeContextLayer
from .output_format import OutputFormatLayer
from .task_prompts import TaskPromptsLayer


class PromptLayers:
    """Container of prompt layer components bound to a ``PromptBuilder``."""

    def __init__(self, builder: Any) -> None:
        self.identity_scene = IdentitySceneLayer(builder)
        self.runtime_context = RuntimeContextLayer(builder)
        self.output_format = OutputFormatLayer(builder)
        self.task_prompts = TaskPromptsLayer(builder)


def layers_for(builder: Any) -> PromptLayers:
    layers = getattr(builder, "_prompt_layers", None)
    if layers is None:
        layers = PromptLayers(builder)
        try:
            object.__setattr__(builder, "_prompt_layers", layers)
        except Exception:
            setattr(builder, "_prompt_layers", layers)
    return layers


__all__ = [
    "PromptLayers",
    "layers_for",
    "IdentitySceneLayer",
    "RuntimeContextLayer",
    "OutputFormatLayer",
    "TaskPromptsLayer",
]
