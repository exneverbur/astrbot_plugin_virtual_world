"""A fixed audience and one line of speech: no world planning or tool catalogue."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SpeechContext:
    persona: str
    scene: str
    doing: str
    limit: int


async def for_speech(engine, state, current, node=None):
    persona = (await engine._persona_text(current) or '').strip()
    if not persona:
        return None
    _, limit, style = engine.style_for(state, current)
    now = engine.local_now()
    rows = engine._chat_rows_for(state, current, only_here=True)
    chat, _ = engine.prompts.render_chat_rows(
        [row for row in rows if not row.get('internal')][-18:], 480, now=now, current_session=current)
    node = node or engine.world.node_map().get(str(state.node_id or ''))
    where = getattr(node, 'name', '') or state.node_id
    doing = engine._event_current_action_line(state) or (
        f"你正在【{where}】。{str(getattr(node, 'prompt', '') or '')[:160]}")
    parts = [f"{now:%Y-%m-%d %H:%M} · {where} · {state.mood} · 精力 {float(state.energy or 0):.0%}",
             '本轮只说给这里：' + engine.session_label(current, state), style,
             engine.prompts.samples_layer(engine.voice_sample_lines(state, current), pronoun='你'),
             '# 窗口近况（只作对话背景）\n' + '\n'.join(chat) if chat else '']
    return SpeechContext(persona, '\n\n'.join(x for x in parts if x), doing, limit)
