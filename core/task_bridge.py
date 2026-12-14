"""追问状态和预算；语义判断统一由 agent_supervision 调用人格模型。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

DECISION_ANSWER = "answer"
DECISION_DEFER = "defer"
DECISION_CANCEL = "cancel"
DECISION_ASK_USER = "ask_user"
"""P2 才会真的做：把问题发给用户。P1-4 里它只会被降级成 ``defer``。"""

DECISION_LABELS = {
    DECISION_ANSWER: "自己答",
    DECISION_DEFER: "先搁着",
    DECISION_CANCEL: "不做了",
    DECISION_ASK_USER: "问她/他",
}

@dataclass(frozen=True)
class Decision:
    """VW 对一次追问的处理结果。"""

    action: str = DECISION_DEFER
    answer: str = ""
    reason: str = ""
    fact: str = ""
    """命中的事实名（``answer`` 时有值）。"""
    resolved_from: str = ""
    """``fact`` = 从事实里答的；``checkpoint`` = 之前答过；空 = 没答。"""

    @property
    def label(self) -> str:
        return DECISION_LABELS.get(self.action, self.action)

    @property
    def needs_user(self) -> bool:
        return self.action in (DECISION_ASK_USER, DECISION_DEFER)

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "label": self.label,
            "answer": self.answer,
            "reason": self.reason,
            "fact": self.fact,
            "resolved_from": self.resolved_from,
        }


def _text(value: Any) -> str:
    return str(value or "").strip()


def remember_answer(checkpoint: Mapping[str, Any] | None, question: str, answer: str) -> dict[str, Any]:
    """把"问过什么、答了什么"记进检查点（最多留 8 条，别无限长）。"""

    payload = dict(checkpoint or {})
    pairs = payload.get("vw_answers")
    pairs = dict(pairs) if isinstance(pairs, Mapping) else {}
    pairs[_text(question)] = _text(answer)
    while len(pairs) > 8:
        pairs.pop(next(iter(pairs)))
    payload["vw_answers"] = pairs
    return payload


#: "要不要真的问一句"的判定原因码（账本/回执都认它）
ASK_OK = "ok"
ASK_DISABLED = "ask_disabled"
ASK_TOO_MANY = "too_many_asks"
ASK_NO_TARGET = "no_target"


@dataclass(frozen=True)
class AskVerdict:
    """要不要真的去问用户（P2-1）。"""

    allowed: bool = False
    reason: str = ASK_DISABLED
    asked_so_far: int = 0
    limit: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": bool(self.allowed),
            "reason": self.reason,
            "asked_so_far": int(self.asked_so_far),
            "limit": int(self.limit),
        }


def should_ask(
    *,
    enabled: bool,
    asked_so_far: int,
    max_per_task: int,
    target_session: str = "",
) -> AskVerdict:
    """要不要真的问一句。

    **不看的**：说话预算、说话频率限制 —— 追问不是闲聊，为了省一句额度把任务卡死是
    更坏的失败（用户 2026-10-17 的口径）。**只看的**：开关、这个任务已经问了几次、
    有没有可发的落点。
    """

    stated = max(0, int(asked_so_far or 0))
    limit = max(0, int(max_per_task or 0))
    if not enabled:
        return AskVerdict(False, ASK_DISABLED, stated, limit)
    if limit <= 0 or stated >= limit:
        return AskVerdict(False, ASK_TOO_MANY, stated, limit)
    if not _text(target_session):
        return AskVerdict(False, ASK_NO_TARGET, stated, limit)
    return AskVerdict(True, ASK_OK, stated, limit)


@dataclass(frozen=True)
class FactBook:
    """VW 手上"这一轮能确定的事实"（引擎每轮现取，别缓存成全局）。"""

    rows: dict[str, str] = field(default_factory=dict)

    def with_fact(self, name: str, value: Any) -> "FactBook":
        rows = dict(self.rows)
        if _text(name) and _text(value):
            rows[_text(name)] = _text(value)
        return FactBook(rows)

    def as_dict(self) -> dict[str, str]:
        return dict(self.rows)
