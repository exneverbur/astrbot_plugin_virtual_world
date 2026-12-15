"""联网搜索执行：确定查询、并发抓取、复查证据并写入本轮动作。"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from .. import search as search_evidence
from ..json_actions import PlannedAction, extract_json_object
from ..models import ActionDef
from ..ports import ToolCallResult
from ..state import WorldState
from ..search import (
    Evidence,
    clean_passage,
    evidence_text,
    failed_text,
    looks_like_homepage,
    looks_like_nav,
    merge_evidence,
    parse_search_results,
    queries_too_similar,
    render_evidence,
    sources_of,
    unwrap_payload_text,
)
from ._base import (
    _engine_override,
    _virtual_world_engine_cls,
    DEFAULT_SEARCH_TOPIC,
    READ_CACHE_SECONDS,
    READ_PASSAGE_CHARS,
    SEARCH_BUDGET_SECONDS,
    SEARCH_CACHE_SECONDS,
    SEARCH_MODEL_SECONDS,
    SEARCH_QUERY_RULES,
    SEARCH_RETRY_EXTRA_SECONDS,
    TickOutcome,
    _clean_search_topic,
    _clip_log,
    _clip_text,
    _digest_says_nothing,
    _looks_like_argument_error,
    normalize_param_schema,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def _unasked(gaps: list[str], asked: list[str]) -> list[str]:
    return [
        entry for entry in gaps
        if entry not in asked and not any(queries_too_similar(entry, old) for old in asked)
    ]


async def _prepare_queries(
    self: ActionAgentSubsystem, state: WorldState, definition: ActionDef, action: dict[str, Any],
    *, tool: str, query_key: str, base: dict[str, Any], queries: list[str],
) -> tuple[dict[str, Any], list[str], str]:
    intent = ""
    if not queries:
        # 她自己没写查询词，但参数里已经带了：就用那一条
        given = (
            str(base.get(query_key) or "").strip()
            if query_key
            else self._query_from_params(base)
        )
        if given:
            queries = [given]
    if not queries:
        # 还是没写：先定"要查什么"（她写的 / 配好的 / 让她自己想），
        # 再让辅助模型把这句意图翻成查询词
        intent = await self._search_intent_for(state, definition, action)
        filled, _note = await self.fill_tool_params(
            state,
            definition,
            PlannedAction(type=definition.id, intent=intent),
            tool_name=tool,
            params=base,
            extra_rules=SEARCH_QUERY_RULES,
        )
        if filled:
            base = {**base, **filled}
        generated = str(base.get(query_key) or "").strip() if query_key else ""
        if not generated:
            generated = intent
            if query_key:
                base[query_key] = generated
        queries = [generated] if generated else []
    elif query_key:
        missing = [
            name for name in self.missing_params_for(tool, base) if name != query_key
        ]
        if missing:
            filled, _note = await self.fill_tool_params(
                state,
                definition,
                PlannedAction(type=definition.id, intent=queries[0]),
                tool_name=tool,
                params=base,
            )
            if filled:
                base = {**base, **filled}
    return base, queries, intent


async def _read_top_pages(
    self: ActionAgentSubsystem, state: WorldState, definition: ActionDef, items: list[Evidence],
    *, read_budget: int, outcome: TickOutcome | None,
) -> None:
    readers = self._reader_tools(definition, state)
    if not readers:
        return
    reads = 0
    # 只读"看着像某一篇"的链接：搜索经常先给一堆首页/栏目页，
    # 读它们只会浪费调用（回来的还是导航，反而把摘要挤掉）。
    concrete = [
        item
        for item in items
        if item.url and not item.passage and not looks_like_homepage(item.url)
    ]
    # 带摘要的优先读：摘要里已经有线索的那几篇，正文通常也真
    concrete.sort(key=lambda item: 0 if item.snippet else 1)
    # 多备一个候选：抓不到 / 抓到导航页时顶上，不至于白读一篇
    picked = concrete[: read_budget + 1]
    if not concrete and outcome is not None:
        outcome.notes.append(
            "搜到的都是首页/栏目页，没读正文，直接用搜索摘要"
        )
    # 读正文同样并发：几篇一起抓，比一篇篇等快得多
    passages = await asyncio.gather(
        *(
            self._read_passage(
                state,
                definition,
                readers,
                item.url,
                outcome=outcome,
                echo=False,
            )
            for item in picked
        ),
        return_exceptions=True,
    )
    for item, passage in zip(picked, passages):
        if reads >= read_budget:
            break
        if isinstance(passage, Exception) or not passage:
            continue
        item.passage = str(passage)
        reads += 1


def search_option(self: ActionAgentSubsystem, definition: ActionDef, name: str, fallback: Any = None) -> Any:
    """全局「联网搜索」配置优先；没配（空）时回退到动作上残留的字段。

    用户 m10393：这些字段不该长在动作里让人一个个地点去配。所以现在统一读
    ``world.search``；老存档里动作上还带着值，只有全局是空值时才用它们兜底，
    这样升级前后的行为一样。
    """

    config = getattr(self.world, "search", None)
    value = getattr(config, name, None) if config is not None else None
    if value is None or value == "" or value == []:
        return fallback
    return value


def _explicit_queries(
    self: ActionAgentSubsystem, definition: ActionDef, action: Any, *, limit: int = 0
) -> list[str]:
    """她自己写进动作里的查询词（没写就是空列表，交给调用方兜底）。"""

    cap = int(
        limit
        or self.search_option(
            definition, "max_queries", getattr(definition, "search_max_queries", 3)
        )
        or 1
    )
    cap = max(1, min(cap, 5))
    result: list[str] = []
    for item in self._act_get(action, "queries", []) or []:
        text = " ".join(str(item).split())[:120]
        if text and text not in result:
            result.append(text)
        if len(result) >= cap:
            break
    return result


def _search_intent(self: ActionAgentSubsystem, action: Any) -> str:
    """她自己写明的"想查什么"。"""

    return str(
        self._act_get(action, "intent", "")
        or self._act_get(action, "content", "")
        or ""
    ).strip()


def _search_topic(self: ActionAgentSubsystem, definition: ActionDef, action: Any) -> str:
    """她已经写明的意图 / 动作里配好的主题 / 查询模板；都没有就返回空串。

    注意别拿动作说明兜底：那写的是"这个动作怎么用"，不是"要查什么"。
    真正的兜底（让大模型自己想一句、或者中性主题）在 ``_search_intent_for`` 里。
    """

    intent = self._search_intent(action)
    if intent:
        return intent
    topic = str(
        self.search_option(definition, "topic", getattr(definition, "search_topic", ""))
        or ""
    ).strip()
    template = str(
        self.search_option(
            definition,
            "query_template",
            getattr(definition, "search_query_template", ""),
        )
        or ""
    ).strip()
    if template:
        date_text = self.local_now().strftime("%Y-%m-%d")
        text = " ".join(template.replace("{topic}", topic).replace("{date}", date_text).split())
        if text:
            return text[:120]
    if topic:
        return topic
    return ""


async def _search_intent_for(
    self: ActionAgentSubsystem, state: WorldState, definition: ActionDef, action: Any
) -> str:
    """这一轮"想查什么"：她写的 > 配置的主题/模板 > 让她自己想 > 中性兜底。"""

    given = self._search_topic(definition, action)
    if given:
        return given
    generated = await self._ask_search_topic(state)
    return generated or DEFAULT_SEARCH_TOPIC


async def _ask_search_topic(self: ActionAgentSubsystem, state: WorldState) -> str:
    """规则触发、她自己又没写意图时，问一句"你现在想查什么"。

    问出来的话题贴着她此刻的处境和群里正在聊的事，比固定主题自然；
    没模型 / 额度用完 / 回答不可用时返回空串，由调用方兜底。
    """

    if self.llm is None or not self._llm_text_allowed(state):
        return ""
    node = self.node(state.node_id)
    chat_lines = [
        f"{item.get('name') or item.get('user_id')}：{_clip_text(item.get('text'), 40)}"
        for item in self.chat_window(state)[-6:]
    ]
    system_prompt, prompt = self.prompts.build_search_topic_prompt(
        where=(node.name or node.id) if node else "",
        state_hint=(
            f"心情 {state.mood}，无聊 {state.boredom:.2f}，好奇心 {state.curiosity:.2f}"
        ),
        chat_lines=chat_lines,
        persona_text=_clip_text(await self._persona_text(state.session_id), 400),
    )
    reply = await self._bounded_text(
        self._ask_llm(state.session_id, system_prompt, prompt),
        _engine_override('SEARCH_MODEL_SECONDS', SEARCH_MODEL_SECONDS),
        "联网搜索的主题判断",
    )
    self._count_llm_text(state)
    return _clean_search_topic(reply)


def _query_param_name(self: ActionAgentSubsystem, tool: str) -> str:
    """工具里"查询词"该填哪个参数：按名字猜，认不出来就取第一个参数。"""

    schema = normalize_param_schema(self.tool_schemas().get(tool) or {})
    properties = [str(name) for name in (schema.get("properties") or {})]
    required = [str(name) for name in (schema.get("required") or [])]
    exact = {
        "q",
        "query",
        "queries",
        "keyword",
        "keywords",
        "wd",
        "text",
        "prompt",
        "words",
        "search_query",
        "search_keyword",
    }
    for pool in (required, properties):
        for name in pool:
            low = name.lower()
            if low in exact or "query" in low or "keyword" in low:
                return name
    return required[0] if required else (properties[0] if properties else "")


def _query_from_params(params: dict[str, Any]) -> str:
    """工具 schema 认不出来时，从这一轮已经带上的参数里找一个像查询词的值。

    日程 / 计划里常常直接写了 ``params: {query: ...}``，别让它白写。
    """

    values = [
        str(value).strip()
        for value in (params or {}).values()
        if isinstance(value, str) and str(value).strip()
    ]
    if len(values) == 1:
        return values[0]
    for key, value in (params or {}).items():
        low = str(key).lower()
        if any(token in low for token in ("query", "keyword", "wd")) and str(
            value
        ).strip():
            return str(value).strip()
    return ""


def _url_param_name(self: ActionAgentSubsystem, tool: str) -> str:
    """阅读工具里"网址"该填哪个参数。"""

    schema = normalize_param_schema(self.tool_schemas().get(tool) or {})
    properties = [str(name) for name in (schema.get("properties") or {})]
    required = [str(name) for name in (schema.get("required") or [])]
    for pool in (required, properties):
        for name in pool:
            low = name.lower()
            if low in ("url", "uri", "link", "href", "address", "webpage", "page"):
                return name
            if "url" in low or "link" in low:
                return name
    return required[0] if required else (properties[0] if properties else "")


def _reader_tools(self: ActionAgentSubsystem, definition: ActionDef, state: WorldState) -> list[str]:
    """这个检索动作配了哪些可用的阅读网页工具。"""

    result: list[str] = []
    names = self.search_option(
        definition, "reader_tool_names", definition.reader_tool_names or []
    ) or []
    for name in names:
        chosen = self.resolve_tool(definition.id, state.node_id, name) or (
            self.resolve_tool_prefix(name)
        )
        if chosen and chosen not in result:
            result.append(chosen)
    return result


def _guess_search_depth(intent: str) -> str:
    """不调模型地猜一个档位（用户 m9296：让她自己判断，但别为这个多花一次调用）。"""

    text = str(intent or "").strip()
    if not text:
        return ""
    deep_words = (
        "核实", "是不是真的", "真的吗", "到底", "查清楚", "对比", "哪个更",
        "证据", "多源", "确认一下", "查明", "到底是不是", "有争议", "说法不一",
    )
    if any(word in text for word in deep_words):
        return "deep"
    # 只往"深"猜，不往"浅"猜：猜浅了她会拿着一句摘要就回答，错一次比慢两秒贵。
    # 想快是她自己写 quick 的事。
    return ""


def _search_budget(
    cls,
    definition: ActionDef,
    action: dict[str, Any] | None = None,
    *,
    config: Any = None,
) -> tuple[int, int]:
    """``(最多读几篇正文, 最多补查几轮)``；``quick`` 档查一轮就收工。

    档位来源：她自己写的 ``params.search_depth`` > 规则猜（零延迟）> 全局配置
    （``world.search``；老存档里动作上的字段只在全局为空时兜底）。
    她能开到多高由 ``depth_max`` 决定（用户 m9296：不想要"深挖配额"这种
    又重又伤效果的配置，只想有一个上限）。
    """

    def pick(name: str, fallback: Any) -> Any:
        if config is None:
            return fallback
        value = getattr(config, name, None)
        if value is None or value == "" or value == []:
            return fallback
        return value

    ranks = {"quick": 0, "standard": 1, "deep": 2}
    configured = str(pick("depth", getattr(definition, "search_depth", "standard")) or "standard")
    cap = str(pick("depth_max", getattr(definition, "search_depth_max", "deep")) or "deep")
    body = dict(action or {})
    wanted = str(body.get("search_depth") or "").strip().lower()
    if wanted not in ranks:
        wanted = cls._guess_search_depth(
            str(body.get("intent") or body.get("query") or "")
        )
    depth = wanted if wanted in ranks else configured
    if ranks.get(depth, 1) > ranks.get(cap, 2):
        depth = cap if cap in ranks else "deep"
    reads = max(0, int(pick("max_reads", getattr(definition, "search_max_reads", 2)) or 0))
    rounds = max(0, int(pick("rounds", getattr(definition, "search_rounds", 1)) or 0))
    asked_reads = body.get("read_pages")
    try:
        if asked_reads is not None and int(asked_reads) >= 0:
            reads = min(reads, int(asked_reads))
    except (TypeError, ValueError):
        pass
    if depth == "quick":
        return 0, 0
    if depth == "deep":
        return max(reads, 3), max(rounds, 2)
    return reads, rounds


def _search_needs_more(items: list[Evidence]) -> bool:
    """证据是不是太薄：条数太少、或者全是短摘要没有正文。"""

    return not _virtual_world_engine_cls()._search_sufficient(items)


def _drop_junk_evidence(self: ActionAgentSubsystem, items: list[Evidence]) -> list[Evidence]:
    return search_evidence.drop_junk_evidence(items, self.JUNK_EVIDENCE_TITLES)


def _evidence_published_days(self: ActionAgentSubsystem, item: Evidence) -> float | None:
    """只看检索工具给的 ``published_at``：判断"这条是不是太旧了"只认它。

    为什么不认标题/摘要里的日期（用户 m10824）：3 个网页抓到 1 篇正文，可那页
    标题里带着剧集年份，被当成"发布日期太旧"直接丢掉——于是明明看见内容，
    她还说"只抓到标题"。正文里提到哪一年是**内容**，不是**发布时间**。
    """

    text = str(item.published_at or "").strip()
    if not text:
        return None
    return self._date_age_days(text)


def _date_age_days(self: ActionAgentSubsystem, text: str) -> float | None:
    return search_evidence.date_age_days(text, self.local_now(), self._DATE_PATTERNS)


def _evidence_age_days(self: ActionAgentSubsystem, item: Evidence) -> float | None:
    return search_evidence.evidence_age_days(item, self.local_now(), self._DATE_PATTERNS)


def _apply_freshness(
    self: ActionAgentSubsystem, items: list[Evidence], days: int, *, outcome: TickOutcome | None = None
) -> list[Evidence]:
    ranked, note = search_evidence.rank_fresh_evidence(
        items, days, published_age=self._evidence_published_days, sort_age=self._evidence_age_days
    )
    if note and outcome is not None:
        outcome.notes.append(note)
    return ranked


def _search_sufficient(items: list[Evidence]) -> bool:
    return search_evidence.search_sufficient(items)


async def _search_once(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    tool: str,
    query: str,
    base: dict[str, Any],
    query_key: str,
    *,
    outcome: TickOutcome | None = None,
    echo: bool = True,
    texts: list[str],
    items: list[Evidence],
    failed: list[str],
    images: list[str],
    used: list[str],
) -> ToolCallResult | None:
    """按一条查询词调一次搜索工具，结果直接并进证据。"""

    cache_key = f"{tool}\u0000{query}"
    cached = self._search_cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < SEARCH_CACHE_SECONDS:
        items.extend(cached[1])
        used.append(tool)
        return ToolCallResult(tool=tool, ok=True, text="")
    params = dict(base)
    if query_key:
        params[query_key] = query
    entry = await self._call_one_tool(
        state,
        definition,
        action,
        tool,
        params=params,
        outcome=outcome,
        echo=echo,
    )
    if self._cancel_aborted(outcome):
        return None
    if entry is None:
        failed.append(f"{tool}：缺少参数")
        return None
    call, _sent = entry
    used.append(call.tool or tool)
    if call.ok and call.text:
        texts.append(str(call.text))
        parsed = parse_search_results(str(call.text), source=query)
        items.extend(parsed)
        if parsed:
            self._search_cache[cache_key] = (time.monotonic(), parsed)
    elif not call.ok:
        failed.append(f"{call.tool or tool}：{call.error or '没有返回结果'}")
    images.extend(getattr(call, "image_urls", None) or [])
    await self._log_tool_outcome(
        state, definition, tool, call, outcome=outcome, echo=echo
    )
    return call


def _next_search_tool(tool: str, candidates: list[str]) -> str:
    """下一个候选搜索工具（没有就返回空串）。"""

    if tool not in candidates:
        return ""
    index = candidates.index(tool)
    return candidates[index + 1] if index + 1 < len(candidates) else ""


async def _search_batch(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    queries: list[str],
    base: dict[str, Any],
    query_key: str,
    tool: str,
    candidates: list[str],
    *,
    outcome: TickOutcome | None,
    texts: list[str],
    items: list[Evidence],
    failed: list[str],
    images: list[str],
    used: list[str],
    asked: list[str],
) -> str:
    """并发查一批查询词；整批都因为"工具本身坏了"失败时，换下一个候选重试一遍。

    并发是刻意的：串行时每条要等上一条搜完（一次 3~4 秒），既慢、回显也会散成好几行。
    """

    if not queries:
        return tool
    asked.extend(queries)
    # 检索期间的工具调用**不进群**（只写日志）：这里只留一条「正在联网搜索」
    await self._log_event(
        state,
        "search",
        {"action": definition.id, "queries": list(queries)},
        outcome=outcome,
    )
    for _ in range(len(candidates) + 1):
        results = await asyncio.gather(
            *(
                self._search_once(
                    state,
                    definition,
                    action,
                    tool,
                    query,
                    base,
                    query_key,
                    outcome=outcome,
                    echo=False,
                    texts=texts,
                    items=items,
                    failed=failed,
                    images=images,
                    used=used,
                )
                for query in queries
            ),
            return_exceptions=True,
        )
        if self._cancel_aborted(outcome):
            # 取消：不再换候选工具重试，这批就当没搜过
            return tool
        usable = 0
        broken = 0
        for entry in results:
            if isinstance(entry, Exception):
                broken += 1
                failed.append(f"{tool}：{entry}")
                continue
            if entry is None:
                broken += 1
                continue
            if entry.ok or _looks_like_argument_error(str(entry.error or "")):
                # 跑通了、或者只是参数写错（工具本身没坏）都不算"工具坏了"
                usable += 1
            else:
                broken += 1
        if usable or broken < len(queries):
            return tool
        nxt = self._next_search_tool(tool, candidates)
        if not nxt:
            return tool
        await self._log_event(
            state,
            "skip",
            {
                "action": definition.id,
                "note": f"搜索工具「{tool}」用不了，改用「{nxt}」",
            },
            outcome=outcome,
        )
        tool = nxt
    return tool


async def _search_continue(
    self: ActionAgentSubsystem,
    state: WorldState,
    outcome: TickOutcome | None,
    *,
    topic: str,
    asked: list[str],
    items: list[Evidence],
    limit: int = 2,
) -> tuple[bool, list[str]]:
    """问主模型：手上这些够了吗？不够就再给几条查询词。

    返回 ``(是否够了, 新的查询词)``。判断不出来（没模型 / 返回不可解析）就当"够了"，
    宁可这次少查一轮，也不要无限查下去。
    """

    if self.llm is None:
        return True, []
    points = []
    for item in items:
        text = "｜".join(
            part
            for part in (
                item.title,
                item.published_at,
                evidence_text(item)[:120],
            )
            if part
        )
        if looks_like_homepage(item.url):
            text += "（这条像首页/栏目页，多半没有正文）"
        points.append(text)
    system_prompt, prompt = self.prompts.build_search_continue_prompt(
        topic=topic,
        asked=asked,
        points=points,
        date_text=self.local_now().strftime("%Y-%m-%d"),
        limit=limit,
    )
    reply = await self._bounded_text(
        self._ask_llm(state.session_id, system_prompt, prompt),
        _engine_override('SEARCH_MODEL_SECONDS', SEARCH_MODEL_SECONDS),
        "联网搜索的补查判断",
    )
    if outcome is not None:
        outcome.llm_calls += 1
    payload = extract_json_object(reply) if reply else None
    if not isinstance(payload, dict):
        return True, []
    if bool(payload.get("done")):
        return True, []
    raw = payload.get("queries")
    if isinstance(raw, str):
        raw = [line for line in raw.splitlines() if line.strip()]
    if not isinstance(raw, list):
        return True, []
    result: list[str] = []
    for entry in raw:
        text = " ".join(str(entry).split())[:60]
        if not text:
            continue
        # 补查最容易给回同一件事的几种说法（更新公告 / 更新内容 / 前瞻回顾），
        # 那样等于把同一批结果再搜一遍：和问过的太像就丢掉
        if any(queries_too_similar(text, old) for old in (*asked, *result)):
            continue
        if text not in result:
            result.append(text)
        if len(result) >= max(1, int(limit)):
            break
    return (not result), result


async def _search_gap_queries(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    items: list[Evidence],
    *,
    topic: str = "",
) -> list[str]:
    """证据不够时让辅助模型补几个查询角度（最多两条）。"""

    if self.helper_llm is None or not self._tool_param_allowed(state):
        return []
    topic = topic or self._search_intent(action) or self._search_topic(definition, action)
    system_prompt, prompt = self.prompts.build_search_gap_prompt(
        topic=topic,
        known=[item.title or item.snippet for item in items],
        date_text=self.local_now().strftime("%Y-%m-%d"),
        limit=2,
    )
    reply = await self._ask_judge(state.session_id, system_prompt, prompt)
    self._count_tool_param(state)
    payload = extract_json_object(reply) if reply else None
    if not isinstance(payload, dict):
        return []
    raw = payload.get("queries")
    if isinstance(raw, str):
        raw = [line for line in raw.splitlines() if line.strip()]
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for entry in raw:
        text = " ".join(str(entry).split())[:60]
        if text and text not in result:
            result.append(text)
    return result[:2]


async def _read_passage(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    readers: list[str],
    url: str,
    *,
    outcome: TickOutcome | None = None,
    echo: bool = True,
) -> str:
    """用阅读工具抓一篇正文（带缓存），失败返回空串。"""

    key = str(url or "").split("?")[0].split("#")[0].rstrip("/").lower()
    cached = self._read_cache.get(key) if key else None
    if cached and (time.monotonic() - cached[0]) < READ_CACHE_SECONDS:
        return cached[1]
    for tool in readers:
        param = self._url_param_name(tool)
        if not param:
            continue
        params = {param: url}
        await self._log_event(
            state,
            "tool_call",
            {
                "action": definition.id,
                "tool": tool,
                "params": dict(params),
                "note": "读正文",
            },
            outcome=outcome,
            silent=not echo,
        )
        got, call = await self._await_cancellable(
            state.session_id,
            self._call_tool(
                definition.id, params, state, tool_name=tool,
                execution_session=self._image_home(outcome) if outcome else state.session_id,
            ),
            what=f"工具 {tool}",
            state=state,
        )
        if not got:
            # 取消：工具可能还在外面真的跑着，但她的这一步作废，结果不写回
            self._abandon_cancelled(state, outcome, f"工具 {tool}")
            return
        await self._log_tool_outcome(
            state, definition, tool, call, outcome=outcome, echo=echo
        )
        if call.ok and call.text:
            # 有的阅读工具返回的是 JSON 外壳（``{"url":…,"content":…}``）：
            # 先取出正文再去掉导航条，最后才截断——顺序反了就会把 JSON 截成半截
            text = _clip_text(
                clean_passage(unwrap_payload_text(str(call.text))), READ_PASSAGE_CHARS
            )
            if text:
                if failed_text(text):
                    # 工具有的会"成功返回"一句 extract_failed：那不是正文
                    continue
                if looks_like_nav(text):
                    # 抓到的是导航/栏目页：当正文用只会把材料带偏，换下一篇
                    await self._log_event(
                        state,
                        "skip",
                        {
                            "action": definition.id,
                            "note": f"这一篇抓回来的是导航页（{url[:60]}），没当正文用",
                        },
                        outcome=outcome,
                    )
                    continue
                if key:
                    self._read_cache[key] = (time.monotonic(), text)
                    if len(self._read_cache) > 200:
                        self._read_cache.clear()
                return text
    return ""


async def _run_search_flow(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    names: list[str],
    *,
    outcome: TickOutcome | None = None,
) -> None:
    """联网检索形态的动作：多条查询 → 证据 →（可选）读正文 →（可选）补查。"""

    config = getattr(self.world, "search", None)
    if config is not None and not bool(getattr(config, "enabled", True)):
        action["tool_name"] = ""
        action["tool_ok"] = False
        action["tool_error"] = "联网搜索关着（全局设置 → 高级功能 → 联网搜索）"
        return
    tool = names[0] if names else ""
    candidates = list(names)
    try:
        budget = float(
            self.search_option(definition, "budget_seconds", SEARCH_BUDGET_SECONDS)
            or SEARCH_BUDGET_SECONDS
        )
    except (TypeError, ValueError):
        budget = SEARCH_BUDGET_SECONDS
    deadline = time.monotonic() + max(5.0, budget)
    base = self._action_base_params(definition, action)
    queries = self._explicit_queries(definition, action)
    texts: list[str] = []
    failed: list[str] = []
    images: list[str] = []
    used: list[str] = []
    items: list[Evidence] = []
    asked: list[str] = []

    action["tool_names"] = list(names)
    action["tool_used"] = []
    if not tool:
        action["tool_name"] = ""
        action["tool_ok"] = False
        action["tool_error"] = "这个动作还没选好可用的搜索工具"
        return

    query_key = self._query_param_name(tool)
    base, queries, intent = await _prepare_queries(
        self, state, definition, action, tool=tool, query_key=query_key, base=base, queries=queries,
    )

    async def submit(batch: list[str]) -> None:
        # 首查和补查共享同一组结果与当前工具。切换备选工具后，后续轮次继续使用它。
        nonlocal tool
        tool = await self._search_batch(
            state, definition, action, batch, base, query_key, tool, candidates,
            outcome=outcome, texts=texts, items=items, failed=failed, images=images, used=used, asked=asked,
        )

    def ranked(rows: list[Evidence]) -> list[Evidence]:
        cleaned = self._drop_junk_evidence(merge_evidence(rows, limit=8))
        days = self.search_option(definition, "freshness_days", getattr(definition, "search_freshness_days", 0))
        return self._apply_freshness(cleaned, int(days or 0), outcome=outcome)

    await submit(queries)
    if self._cancel_aborted(outcome):
        # 取消：别再补查、别再读正文了
        return

    read_budget, rounds = self._search_budget(
        definition, action, config=getattr(self.world, "search", None)
    )
    # 标准档：搜索完直接走"一次调用同时判断 + 压缩"（见下面的 `_search_answer_and_gaps`），
    # 不再先问一遍够不够、再压一遍——那是两次模型调用，光等就 4~8 秒（用户 m9693）。
    standard = read_budget <= 0 and rounds > 0
    gaps_tried = False
    for _ in range(0 if standard else rounds):
        if time.monotonic() > deadline:
            break
        # 够不够、还要不要再来一轮：交给主模型判断
        done, gaps = await self._search_continue(
            state,
            outcome,
            topic=intent or (asked[0] if asked else ""),
            asked=asked,
            items=items,
        )
        if done or not gaps:
            break
        before = len(items)
        # 同一个意思换个说法的查询词（更新内容 / 更新公告 / 前瞻回顾）只当一条，
        # 不然补查一轮只是把同一批结果再搜一遍
        fresh = _unasked(gaps, asked)
        if not fresh:
            break
        gaps_tried = True
        await submit(fresh)
        if self._cancel_aborted(outcome):
            return
        if len(items) <= before:
            # 补了一轮什么都没新拿到：别再往下问了，直接用现有的说
            break

    if read_budget > 0:
        await _read_top_pages(self, state, definition, items, read_budget=read_budget, outcome=outcome)
    items = ranked(items)
    # quick 档不压缩：她要的是"大概"，多一次模型调用只是多两秒（用户 m9296 的口径：
    # 档位是她自己挑的，选了 quick 就别替她加一道工序）。
    digest = ""
    topic_text = intent or (asked[0] if asked else "")
    retry: list[str] = []
    if standard:
        digest, gaps, enough = await self._search_answer_and_gaps(
            state, items, topic=topic_text, outcome=outcome
        )
        if not enough:
            if gaps:
                retry = _unasked(gaps, asked)
            else:
                retry = self._search_retry_queries(topic_text, asked)
                deadline += SEARCH_RETRY_EXTRA_SECONDS
    elif read_budget > 0 or rounds > 0:
        digest = await self._digest_evidence(state, items, topic=topic_text, outcome=outcome)
        if not digest and not gaps_tried and not any(evidence_text(item) for item in items):
            retry = self._search_retry_queries(topic_text, asked)
            deadline += SEARCH_RETRY_EXTRA_SECONDS
    if retry and time.monotonic() <= deadline:
        await submit(retry)
        items = ranked(items)
        digest = await self._digest_evidence(state, items, topic=topic_text, outcome=outcome)

    action["tool_name"] = tool
    action["tool_used"] = used
    action["tool_ok"] = bool(texts or images)
    action["tool_error"] = "；".join(failed)
    action["tool_queries"] = list(asked)
    if images:
        action["tool_images"] = images
    if texts:
        action["tool_result"] = "\n\n".join(texts)
    elif base:
        action.setdefault("params", dict(base))
    if digest:
        # 交给主模型的是"要点+编号"，不是一堆原文；材料本身仍然留在日志里
        action["tool_digest"] = digest
    if items:
        await self._store_search_evidence(
            state, definition, action, items, asked, outcome=outcome
        )
    await self._remember_search(state.session_id, asked, len(items))


def _search_retry_queries(self: ActionAgentSubsystem, query: str, asked: list[str]) -> list[str]:
    """整理说"不够"却没给缺什么时，按规则换两个说法再查一轮（用户 m10905）。

    为什么需要它：整理模型经常只写 ``enough: false``、``gaps: []``——没有
    "还缺什么"，原来的代码就没有补查的依据，一轮都不补，直接拿着半截材料回答。
    这里只补最常见的两个方向：更新消息、今年的进展；已经在问过的原样跳过。
    """

    base = str(query or "").strip()
    if not base:
        return []
    year = str(self.local_now().year)
    out: list[str] = []
    for variant in (f"{base} 最新", f"{base} {year}"):
        if variant in asked or variant in out:
            continue
        out.append(variant)
    return out[:2]


async def _digest_evidence(
    self: ActionAgentSubsystem,
    state: WorldState,
    items: list[Evidence],
    *,
    topic: str,
    outcome: TickOutcome | None = None,
) -> str:
    """把证据压成"要点 + 编号"；没模型/没额度时返回空串（调用方用原始证据）。"""

    if not items or self.helper_llm is None or not self._tool_param_allowed(state):
        return ""
    # 材料 = 正文（像正文时）或搜索摘要。读到导航页 / 抓取失败时**不能把摘要一起丢**：
    # 以前只喂"精读正文"，于是"搜索明明带回了内容，压出来却说材料里没有"。
    usable = [
        (item, evidence_text(item))
        for item in items
        if evidence_text(item)
    ]
    if not usable:
        return ""
    # 材料本来就很少很短时不值得再花一次调用：直接用证据块
    if sum(len(text) for _item, text in usable) < 160:
        return ""
    materials = [
        "｜".join(
            part
            for part in (
                item.title,
                item.published_at,
                # 2026-10-20 用户反馈：电视剧"完没完结"被截在 400 字之外，摘要于是说
                # "未提及"，结论就错了。单条材料给到 1000 字。
                text[:1000],
            )
            if part
        )
        for item, text in usable[:10]
    ]
    system_prompt, prompt = self.prompts.build_search_digest_prompt(
        topic=topic,
        materials=materials,
        date_text=self.local_now().strftime("%Y-%m-%d"),
    )
    reply = await self._bounded_text(
        self._ask_helper(state.session_id, system_prompt, prompt),
        _engine_override('SEARCH_MODEL_SECONDS', SEARCH_MODEL_SECONDS),
        "联网搜索的压缩调用",
    )
    self._count_tool_param(state)
    text = str(reply or "").strip()
    # 把"喂进去的材料"和"压出来的要点"都留一份：材料全是入口页 / 压缩丢内容
    # 这两种情况只靠最终发言分不出来（用户问过"为什么搜出来却说什么都没查到"）。
    await self._log_event(
        state,
        "search_digest",
        {
            "topic": topic,
            "materials": len(materials),
            "material_chars": sum(len(item) for item in materials),
            "preview": _clip_log(" ／ ".join(item[:60] for item in materials[:3])),
            "digest": _clip_log(text),
        },
        outcome=outcome,
    )
    # 压缩说"材料里没有直接答案"时**别拿它当结论**：改用原始证据块，
    # 让主模型自己看搜索摘要（否则"搜到了却说什么都没查到"）。
    # 2026-10-20 用户反馈：电视剧完结状态被压成"材料未提及"，而这里只认
    # 「材料里没有」「没有直接答案」两句 → 错误结论直接发给了用户。
    if _digest_says_nothing(text):
        return ""
    return _clip_text(text, 2000)


async def _search_answer_and_gaps(
    self: ActionAgentSubsystem,
    state: WorldState,
    items: list[Evidence],
    *,
    topic: str,
    outcome: TickOutcome | None = None,
) -> tuple[str, list[str], bool]:
    """标准档：一次调用同时"判断够不够"和"压成要点"（用户 m9693）。

    返回 ``(digest, gaps, enough)``；模型不可用/解析失败时返回空 digest，
    调用方按原来的两段流程走（先判断再压缩），不至于卡住。
    """

    usable = [(item, evidence_text(item)) for item in items if evidence_text(item)]
    if not usable or self.helper_llm is None or not self._tool_param_allowed(state):
        return "", [], False
    if sum(len(text) for _item, text in usable) < 160:
        return "", [], False
    materials = [
        "｜".join(
            part
            for part in (item.title, item.published_at, text[:1000])
            if part
        )
        for item, text in usable[:10]
    ]
    system_prompt, prompt = self.prompts.build_search_answer_prompt(
        topic=topic,
        materials=materials,
        date_text=self.local_now().strftime("%Y-%m-%d"),
    )
    reply = await self._bounded_text(
        self._ask_judge(state.session_id, system_prompt, prompt),
        _engine_override('SEARCH_MODEL_SECONDS', SEARCH_MODEL_SECONDS),
        "联网搜索的整理调用",
    )
    self._count_tool_param(state)
    text = str(reply or "").strip()
    payload = extract_json_object(text)
    await self._log_event(
        state,
        "search_digest",
        {
            "topic": topic,
            "mode": "answer",
            "materials": len(materials),
            "material_chars": sum(len(item) for item in materials),
            "preview": _clip_log(" ／ ".join(item[:60] for item in materials[:3])),
            "digest": _clip_log(text),
        },
        outcome=outcome,
    )
    if not payload:
        return "", [], False
    digest = str(payload.get("digest") or "").strip()
    if _digest_says_nothing(digest):
        digest = ""
    gaps = [
        str(item).strip()
        for item in (payload.get("gaps") or [])
        if str(item).strip()
    ][:2]
    enough = bool(payload.get("enough"))
    if not gaps:
        enough = True
    return _clip_text(digest, 2000), gaps, enough


async def _store_search_evidence(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    items: list[Evidence],
    queries: list[str],
    *,
    outcome: TickOutcome | None = None,
) -> None:
    """证据写进 ``action``：编号块给模型看，原文完整留在日志里。"""

    action["tool_evidence"] = [
        {
            "title": item.title,
            "url": item.url,
            "snippet": item.snippet,
            "published_at": item.published_at,
            "passage": item.passage,
        }
        for item in items
    ]
    action["tool_evidence_text"] = render_evidence(items, chars=4800)
    sources = sources_of(items)
    action["tool_sources"] = sources
    await self._log_event(
        state,
        "search_sources",
        {
            "action": definition.id,
            "count": len(items),
            "sources": sources,
            "queries": list(queries or []),
        },
        outcome=outcome,
    )


def _search_evidence_text(
    definition: ActionDef | None, action: dict[str, Any]
) -> str:
    """检索型动作交给模型的证据块；其它动作返回空串。"""

    if definition is None:
        return ""
    if str(getattr(definition, "tool_flow", "simple")) != "search":
        return ""
    return str(action.get("tool_evidence_text") or "")
