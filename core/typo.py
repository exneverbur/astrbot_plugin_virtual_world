"""随机打错字 + 紧接着直接发正字自纠（v3.1.0）。

例如原句：「你在骂我试试！」→ 发出「你再骂我试试！」，紧接着补发「在」。
纠错风格纯口语直补（不加星号或解释），且两条消息都会写进聊天历史。
"""

from __future__ import annotations

import random
import re
from typing import Iterable

# 常见拼音同音 / 手机输入法高频误触字映射（字 -> 候选错字元组）
# 选词原则：一眼能看懂原本想打哪个字，且发单字纠偏时自然不违和。
CONFUSABLE_CHARS: dict[str, tuple[str, ...]] = {
    "在": ("再",),
    "再": ("在",),
    "的": ("地", "得"),
    "地": ("的", "得"),
    "得": ("的", "地"),
    "他": ("她", "它"),
    "她": ("他",),
    "它": ("他",),
    "做": ("作",),
    "作": ("做",),
    "像": ("象",),
    "象": ("像",),
    "那": ("哪",),
    "哪": ("那",),
    "买": ("卖",),
    "卖": ("买",),
    "带": ("戴",),
    "戴": ("带",),
    "以": ("已",),
    "已": ("以",),
    "因": ("应",),
    "应": ("因",),
    "进": ("近",),
    "近": ("进",),
    "真": ("正",),
    "快": ("块",),
    "块": ("快",),
    "回": ("会",),
    "会": ("回",),
    "话": ("画",),
    "事": ("是",),
    "是": ("事",),
    "气": ("起",),
    "起": ("气",),
    "想": ("响",),
    "看": ("砍",),
    "没": ("每",),
    "就": ("酒",),
    "明": ("名",),
    "名": ("明",),
    "完": ("玩",),
    "玩": ("完",),
    "坐": ("座", "做"),
    "座": ("坐",),
    "常": ("长",),
    "长": ("常",),
    "新": ("心",),
    "心": ("新",),
    "知": ("只",),
    "只": ("知",),
    "记": ("计",),
    "问": ("闻",),
    "听": ("停",),
    "跟": ("根",),
    "别": ("憋",),
    "对": ("队",),
    "发": ("法",),
    "觉": ("决",),
    "还": ("孩",),
}

_SKIP_PATTERNS = (
    re.compile(r"https?://", re.IGNORECASE),
    re.compile(r"```"),
    re.compile(r"^\s*[（(].*[）)]\s*$"),
    re.compile(r"[\{\}]"),
)


def _is_eligible_text(text: str, *, min_length: int) -> bool:
    clean = str(text or "").strip()
    if len(clean) < max(1, int(min_length)):
        return False
    for pattern in _SKIP_PATTERNS:
        if pattern.search(clean):
            return False
    return True


def _protected_indices(text: str) -> set[int]:
    """保护括号内容、@ 名字、引号专名等，避免把系统注记或专有名词改坏。"""

    protected: set[int] = set()
    for pattern in (
        re.compile(r"（[^）]*）"),
        re.compile(r"\([^\)]*\)"),
        re.compile(r"［[^］]*］"),
        re.compile(r"\[[^\]]*\]"),
        re.compile(r"「[^」]*」"),
        re.compile(r"@\S+"),
    ):
        for match in pattern.finditer(text):
            protected.update(range(match.start(), match.end()))
    return protected


def inject_typo(
    text: str,
    *,
    min_length: int = 6,
    rng: random.Random | None = None,
) -> tuple[str, str] | None:
    """尝试对一句文本注入单个错字，返回 ``(错字版文本, 纠正单字)``；不适合则返回 ``None``。"""

    clean = str(text or "").strip()
    if not _is_eligible_text(clean, min_length=min_length):
        return None
    protected = _protected_indices(clean)
    candidates: list[tuple[int, str, str]] = []
    for index, ch in enumerate(clean):
        if index in protected:
            continue
        choices = CONFUSABLE_CHARS.get(ch)
        if choices:
            for alt in choices:
                if alt != ch:
                    candidates.append((index, ch, alt))
    if not candidates:
        return None
    picker = rng if rng is not None else random
    index, original, replacement = picker.choice(candidates)
    typo_text = clean[:index] + replacement + clean[index + 1 :]
    return typo_text, original


def apply_typo_to_messages(
    messages: Iterable[str],
    *,
    enabled: bool = True,
    probability: float = 0.03,
    min_length: int = 6,
    max_per_conversation: int = 1,
    rng: random.Random | None = None,
) -> tuple[list[str], list[tuple[int, str, str]]]:
    """按概率在消息列表里注入错字与紧随其后的正字纠偏。

    返回 ``(新消息列表, [(原消息下标, 原句, 正字), ...])``。
    """

    items = [str(m).strip() for m in messages if str(m).strip()]
    if not enabled or not items or int(max_per_conversation or 0) <= 0:
        return items, []
    prob = max(0.0, min(1.0, float(probability or 0.0)))
    if prob <= 0.0:
        return items, []
    picker = rng if rng is not None else random
    if picker.random() >= prob:
        return items, []

    eligible_indices = [
        idx
        for idx, line in enumerate(items)
        if _is_eligible_text(line, min_length=min_length)
        and any(ch in CONFUSABLE_CHARS for ch in line)
    ]
    if not eligible_indices:
        return items, []

    # 优先选较长的一句（更有打错的自然感），并按 max_per_conversation 上限处理
    chosen = picker.choice(eligible_indices)
    injected = inject_typo(items[chosen], min_length=min_length, rng=picker)
    if injected is None:
        return items, []
    typo_text, fix_char = injected
    out = list(items)
    out[chosen] = typo_text
    out.insert(chosen + 1, fix_char)
    return out, [(chosen, items[chosen], fix_char)]
