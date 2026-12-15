"""回忆与聊天记录查询、主动记忆及知识采集。"""

from __future__ import annotations

from typing import Any, Mapping
from .. import knowledge_card
from ..json_actions import PlannedAction, extract_json_object
from .. import memory_supersede
from ..models import NodeDef
from ..ports import ToolCallResult
from ..state import WorldState
from ._base import TickOutcome, _clip_log
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


async def _run_recall(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    outcome: TickOutcome,
    action: PlannedAction,
) -> None:
    """主动回想：把「想回忆什么」翻成检索条件，翻记忆，再带着结果问她一次。"""

    intent = (action.intent or action.content or "").strip()
    if not intent and action.target_node:
        intent = f"回忆一下{self._node_name(action.target_node)}里的事"
    if not intent:
        outcome.notes.append("回想没有说要回忆什么，已跳过")
        await self._log_event(
            state, "recall_start", {"intent": "", "note": "没有说要回忆什么"}
        )
        return

    query = await self._parse_recall_query(state, intent, action.target_node)
    await self._log_event(
        state,
        "recall_start",
        {"intent": intent, "query": query},
        outcome=self._echo_into(outcome, state),
    )

    limit = max(1, min(5, int(query.get("limit") or 3)))
    nodes_filter = list(query.get("nodes") or [])
    type_filter = str(query.get("type") or "")
    keyword = str(query.get("keyword") or "")
    wants_hist = memory_supersede.wants_history(f"{intent} {keyword}")
    memories = self.memory.recall(
        session_id=state.session_id,
        persona_id="",
        nodes=nodes_filter,
        keyword=keyword,
        memory_type=type_filter,
        mode=(self.world.memory_scope_mode if self.world else None),
        limit=limit,
        include_superseded=wants_hist,
        now=self._now(),
    )
    # 「回想一下关于主人的事」：她点名了某个人时，优先给跟这个人有关的记忆
    focus = self._recall_focus_user(state, f"{intent} {keyword}")
    if not nodes_filter and not type_filter and self._memory_semantic_ready():
        sem_query = " ".join(part for part in (intent, keyword) if str(part).strip())
        if sem_query:
            try:
                assoc_memories, _ = await self.recall_memories_for_reply(
                    session_id=state.session_id,
                    persona_id="",
                    node_id=state.node_id,
                    focus_user=focus,
                    query=sem_query,
                    limit=limit,
                    exclude_action_scenes=True,
                    include_superseded=wants_hist,
                    now=self._now(),
                    source="reminisce",
                )
                if assoc_memories:
                    seen_ids = {int(getattr(item, "id", 0) or 0) for item in assoc_memories}
                    merged = list(assoc_memories)
                    for item in memories:
                        mid = int(getattr(item, "id", 0) or 0)
                        if mid and mid not in seen_ids:
                            seen_ids.add(mid)
                            merged.append(item)
                    memories = merged[:limit]
            except Exception:
                pass
    if focus:
        related = [
            item
            for item in memories
            if focus in [str(entry) for entry in (item.participants or [])]
            or focus in [str(entry) for entry in (item.related_users or [])]
        ]
        if related:
            memories = related
    if memories:
        from ..memory_v2.timeline_render import render_memory_timeline

        memories, _ = render_memory_timeline(memories, now=self._now())
    try:
        stamp_now = self.local_now()
    except Exception:
        stamp_now = None
    detail = "\n".join(
        item.render(stamp=self.prompts._memory_stamp(item.created_at, stamp_now))
        for item in memories
    )
    where = "、".join(query.get("node_names") or []) or "任何地方"
    await self._log_event(
        state,
        "recall_done",
        {
            "count": len(memories),
            "keyword": keyword,
            "where": where,
            "detail": detail or "什么都没想起来",
        },
        outcome=self._echo_into(outcome, state),
    )

    hint = (
        "把你想起来的这些用第一人称说一句（可以带一点当时的情绪），别逐条念、别编新的细节。"
        if detail
        else "这次什么都没想起来——照实说一句「想不起来」就好，不要编。也可以只输出 think 或空动作列表。"
    )
    if detail and bool(getattr(self.world.profile, "enabled", True)):
        # 翻旧账时如果发现"关于他的事 / 你们的关系已经变了"，允许她当场用 remember 更新
        hint += (
            "如果翻出来的旧事里，关于某个人的信息或者你们的关系**已经和现在不一样了**"
            "（称呼变了、喜好变了、约定作废了、亲疏变了），可以顺手写一个 remember "
            "把新的情况改掉（记得带上他的原话）；没有变化就不用写。"
        )
    await self._llm_followup(
        state, node, outcome, hint, detail or "（翻了一遍记忆，什么都没想起来）",
        execution_id=getattr(action, '_generation_execution_id', ''),
    )


async def _run_lookup_history(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    outcome: TickOutcome,
    action: PlannedAction,
) -> None:
    """内置动作「翻聊天记录」：翻本会话的留档，翻到就带着片段再问她一次。

    用户 2026-10-26：「我 agent 功能都开着的，但她只要不调 agent 就查不到吧？
    能不能做成内置动作」。所以这条**完全不碰 agent**：没有任务、没有工具注册，
    就是一次有界的只读查询，然后照 :meth:`_run_recall` 的办法把结果写成
    "续说的上下文"——她说的是自己的话，不是 2400 字原文。

    三种收场都让她开口（不然群里就是"她要做点什么，然后什么都没发生"）：

    * 翻到了 → 把片段给她，让她按自己的话接；
    * 翻空了 / 被拒（没由头、窗口不合法）→ 把**明确原因**给她，让她照实说
      "翻了没有"或者"你想让我按什么找"；
    * 真出错（参数是垃圾、查库失败）→ 记一条 WARN，同样只影响这一步，
      本轮后面的动作照做（这里的异常一律就地吃掉，绝不往上抛）。
    """

    if not self.history_action_enabled():
        # 正常轮次走不到这里（``_hidden_actions`` 已经把它从解析白名单里摘掉了）；
        # 日程 / 手工排的动作能绕过解析，所以门再判一次。
        self._log("debug", "翻聊天记录这个动作关掉了，这一步跳过")
        outcome.notes.append("翻聊天记录这个动作关掉了，这一步跳过")
        return

    params = dict(getattr(action, "params", None) or {})
    # 她把"想找什么"写在 intent / content 里也算由头：动作表里 params 是可选的，
    # 一味要求她填 params.keyword，实际表现就是"她说了想翻什么、结果被拒"。
    intent = " ".join(str(action.intent or action.content or "").split())
    if intent and not any(
        str(params.get(key) or "").strip()
        for key in ("keyword", "query", "关键词", "days", "window_days", "since", "until")
    ):
        params["keyword"] = intent[:60]
    # 翻的永远是"她正在说话的那个会话"（动作在哪起的就回哪儿），不是全局
    session_id = str(outcome.home() or "") or str(getattr(state, "session_id", "") or "")
    try:
        lookup = await self._history_lookup_text(
            state, params, session_id=session_id, only_this_session=True
        )
    except Exception as exc:  # 兜底：这一支坏了也不能影响本轮别的动作
        self._log("warning", f"翻聊天记录失败：{exc}")
        outcome.notes.append("想翻聊天记录，但没翻成")
        return
    if lookup.failed:
        self._log("warning", f"翻聊天记录失败：{lookup.reason}")
        outcome.notes.append(f"翻聊天记录没成：{lookup.reason}")
    elif lookup.query_error:
        # 查库那一步炸了：她已经"翻了"，但什么都没读到——别让她说成"那段时间没人说话"
        outcome.notes.append("翻聊天记录时读不到留档")
    detail = lookup.text or (lookup.reason or "（这次没翻成）")
    if lookup.ok and lookup.result.get("items"):
        hint = (
            "把翻到的这几句用自己的话接上（可以带当时的语气）。"
            "只说你看到的那部分，别逐条念、别补细节、别编成没发生的事；"
            "翻到的如果他还没说全，就问一句。"
        )
    elif lookup.ok:
        hint = (
            "翻过了，没翻到。照实说一句没找到（可以说清了是按什么找的），"
            "别编，也别改口说记得。想换个方式再翻就再写一次这个动作。"
        )
    else:
        hint = (
            "这次没翻成（原因见下面）。照实跟他说没翻到，"
            "或者问他按什么找（给个关键词、或者说个大概时间段都行）。别编。"
        )
    try:
        await self._llm_followup(
            state, node, outcome, hint, detail,
            execution_id=getattr(action, "_generation_execution_id", ""),
        )
    except Exception as exc:  # 续说失败只是少一句话，本轮别的动作照做
        self._log("warning", f"翻聊天记录后没能接话：{exc}")
        outcome.notes.append("翻完聊天记录，但没能接上话")


async def _run_remember(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome, action: PlannedAction
) -> None:
    """内置动作「记住」：把这一刻值得记的事当场写进通讯录。

    走的是和睡眠整理**同一套写入**（``ProfileStore``）与同一套校验：

    - 没带"他的原话"（evidence）一律不记——最容易编的就是这一类；
    - 只认她**真的认识的人**（会话里有档案的），免得顺着昵称编出一个号；
    - 事实同类去重、正反冲突自动替换；关系冲突按配置策略处理
      （默认记成"他自称"，唯一槽位全组一份）；同类关系只留一条。
    """

    store = getattr(self, "profiles", None)
    params = dict(action.params or {})
    user_id = str(
        params.get("user") or params.get("user_id") or action.target or ""
    ).strip()
    text = " ".join(str(params.get("text") or "").split())
    evidence = " ".join(str(params.get("evidence") or "").split())
    kind = str(params.get("kind") or "近况").strip()
    bond = str(params.get("bond") or "").strip()
    delta = params.get("affinity_delta")
    notes: list[str] = []
    if store is None or not bool(getattr(self.world.profile, "enabled", True)):
        outcome.notes.append("通讯录功能没开，这一条不记")
        return
    if not user_id:
        outcome.notes.append("「记住」没写清是记谁的，已跳过")
        await self._log_event(
            state,
            "skip",
            {"action": "remember", "note": "没有指定是记谁的"},
            outcome=outcome,
        )
        return
    known = {str(row.get("user_id") or "") for row in store.list_people(state.session_id, limit=500)}
    if user_id not in known:
        # 只认她真的见过的人：编出来的号码不进通讯录
        outcome.notes.append(f"「记住」里那个人（{user_id}）她还没见过，已跳过")
        await self._log_event(
            state,
            "skip",
            {"action": "remember", "note": f"材料里没这个人：{user_id}"},
            outcome=outcome,
        )
        return
    if not text and not bond and delta in (None, ""):
        outcome.notes.append("「记住」没说清要记什么，已跳过")
        return
    if (text or bond) and not evidence:
        outcome.notes.append("没带上他的原话，这一条不记（免得编）")
        await self._log_event(
            state,
            "skip",
            {"action": "remember", "note": "没带原话，事实 / 关系不记"},
            outcome=outcome,
        )
        return
    written: list[str] = []
    if text:
        result = store.note_fact(
            state.session_id,
            user_id,
            text=text,
            kind=kind,
            evidence=evidence,
            context="她当场记住的",
            confidence=0.9,
            source_session=state.session_id,
        )
        if result.get("ok"):
            written.append(f"记住了「{text}」（{kind}）")
        else:
            notes.append(str(result.get("reason") or "事实没记下"))
    if bond:
        result = store.note_bond(
            state.session_id,
            user_id,
            type=bond,
            evidence=evidence,
            confidence=0.9,
            asserted_by="她的判断",
        )
        if result.get("ok"):
            action_name = str(result.get("action") or "")
            if action_name == "claim":
                written.append(f"「{bond}」这条先记成他自称")
            else:
                written.append(f"关系改成「{bond}」")
        else:
            notes.append(str(result.get("reason") or "关系没记下"))
    if delta not in (None, ""):
        try:
            amount = float(delta)
        except (TypeError, ValueError):
            amount = 0.0
        if amount:
            result = store.adjust_affinity(
                state.session_id,
                user_id,
                amount,
                reason="她自己记住的",
                source="remember",
            )
            if result.get("ok"):
                value = result.get("value")
                tail = f"，现在 {round(float(value))}" if value is not None else ""
                written.append(f"好感 {amount:+.0f}{tail}")
    await self._log_event(
        state,
        "remember",
        {
            "user": user_id,
            "written": written,
            "skipped": notes,
            "evidence": _clip_log(evidence),
        },
        outcome=outcome,
    )
    summary = "；".join([*written, *notes]) or "没什么可记的"
    outcome.notes.append(f"「记住」：{summary}")
    self._log("debug", f"[virtual_world] 记住：{user_id} -> {summary}")


def _echo_into(outcome: TickOutcome, state: WorldState) -> TickOutcome:
    """这几条事件也走调试回显（勾了对应类型就会发出来）。

    复制一份 TickOutcome 是为了"只回显、不掺进这一轮的动作输出"，
    但**发生地必须带过去**：不带的话回显会掉回她的存档会话——
    在私聊里让她拍腿照，🧩「执行指令 /看看腿」那行就跑到群里去了。
    """

    echo = TickOutcome(session_id=outcome.session_id)
    echo.place = str(getattr(outcome, "place", "") or "")
    return echo


async def _parse_recall_query(
    self: ActionAgentSubsystem, state: WorldState, intent: str, target_node: str = ""
) -> dict[str, Any]:
    """解析检索条件：优先问辅助模型，拿不到就退化成"按名字猜"。"""

    nodes = list(self.world.node_map().values())
    node_names = [item.name or item.id for item in nodes]
    zone_names = [zone.name or zone.id for zone in self.world.zones]
    query: dict[str, Any] = {}
    if self.helper_llm is not None and self._tool_param_allowed(state):
        system_prompt, prompt = self.prompts.build_recall_query_prompt(
            intent=intent,
            node_names=node_names,
            zone_names=zone_names,
            memory_types=["scene", "interaction", "relation", "inner", "event"],
        )
        reply = await self._ask_judge(state.session_id, system_prompt, prompt)
        self._count_tool_param(state)
        payload = extract_json_object(reply) if reply else None
        if isinstance(payload, dict):
            query = payload

    # 地点/区域：结构化字段优先，其次从意图里出现的名字里找
    node_id = self._match_node(str(query.get("node") or "").strip() or target_node)
    zone_id = self._match_zone(str(query.get("zone") or "").strip())
    if not node_id and not zone_id:
        node_id = self._match_node_in_text(intent)
        zone_id = self._match_zone_in_text(intent)

    wanted: list[str] = []
    if node_id:
        wanted = [node_id]  # 指定地点：只看那个地点
    elif zone_id:
        wanted = [item.id for item in self.world.nodes_in_zone(zone_id)]
    return {
        "keyword": str(query.get("keyword") or "").strip() or ("" if (node_id or zone_id) else intent),
        "nodes": wanted,
        "node_names": [self._node_name(item) for item in wanted],
        "zone": zone_id,
        "type": str(query.get("type") or "").strip(),
        "limit": query.get("limit") or 3,
    }


def _match_node(self: ActionAgentSubsystem, text: str) -> str:
    if not text:
        return ""
    key = text.strip()
    for node in self.world.node_map().values():
        if key in (node.id, node.name):
            return node.id
    return ""


def _match_zone(self: ActionAgentSubsystem, text: str) -> str:
    if not text:
        return ""
    key = text.strip()
    for zone in self.world.zones:
        if key in (zone.id, zone.name):
            return zone.id
    return ""


def _match_node_in_text(self: ActionAgentSubsystem, text: str) -> str:
    for node in self.world.node_map().values():
        name = node.name or node.id
        if name and name in text:
            return node.id
    return ""


def _match_zone_in_text(self: ActionAgentSubsystem, text: str) -> str:
    for zone in self.world.zones:
        name = zone.name or zone.id
        if name and name in text:
            return zone.id
    return ""


async def _capture_knowledge(
    self: ActionAgentSubsystem,
    state: WorldState,
    *,
    tool: str,
    params: Mapping[str, Any] | None,
    call: ToolCallResult,
    subject_hint: str = "",
) -> None:
    """把这次搜索的**真实结果**裁成一张知识卡（用户：「查了某个梗什么意思，查完
    就过去了，聊天记录刷掉她就不记得」）。

    三层门槛，全在"不花钱、不编造"这一边：

    1. **只认搜索类工具**（``web_search`` / ``deepseek_web_search`` / ``search_web``）
       且这次**真的拿到了非空结果**——失败、空结果、读正文、查天气一律不记；
    2. **摘要与原文同源**：``summary`` / ``excerpt`` 都是从那段结果里直接截的
       （``core/knowledge_card.py``），**没有一次模型调用**；摘要不能在这段原文里
       逐字找到就整条不写，只记一条 ``knowledge/rejected``；
    3. 写库失败只 WARN：知识卡是"顺手记的"，绝不能挡在这次工具结果前面。
    """

    config = getattr(self.world, "knowledge", None)
    if config is None or not bool(getattr(config, "enabled", True)):
        return
    if not knowledge_card.is_search_tool(tool):
        return
    if not bool(getattr(call, "ok", False)):
        return
    text = str(getattr(call, "text", "") or "")
    if not text.strip():
        return
    now = float(self._now())
    draft, reason = knowledge_card.build_card(
        text,
        subject=knowledge_card.subject_from(params, subject_hint),
        max_summary_chars=int(getattr(config, "max_summary_chars", 200) or 200),
        max_age_days=float(getattr(config, "max_age_days", 90) or 0),
        now=now,
    )
    if not draft:
        await self._log_event(
            state,
            "knowledge",
            {
                # 问句太泛（"这是啥"）而没有标题可顶：不是"造假被拒"，是"没资格建卡"
                "action": "skipped" if reason == "vague_subject" else "rejected",
                "tool": tool,
                "reason": reason,
            },
            silent=True,
        )
        return
    try:
        written = await self.db.call(
            "upsert_knowledge_card",
            session_id=str(getattr(state, "session_id", "") or ""),
            subject=draft["subject"],
            subject_key=draft["subject_key"],
            summary=draft["summary"],
            keywords=draft["keywords"],
            source_url=draft["source_url"],
            source_title=draft["source_title"],
            excerpt=draft["excerpt"],
            expires_at=draft["expires_at"],
            now=now,
        )
    except Exception as exc:  # noqa: BLE001 - 记知识不许挡住工具结果
        self._log(
            "warning",
            f"知识卡没写进去（{knowledge_card.subject_from(params, subject_hint)}）："
            f"{type(exc).__name__}: {exc}",
        )
        return
    if not written:
        return
    await self._log_event(
        state,
        "knowledge",
        {
            "action": str(written.get("action") or "added"),
            "subject": draft["subject"],
            "source_url": draft["source_url"],
            "tool": tool,
        },
        silent=True,
    )


async def _knowledge_note(self: ActionAgentSubsystem, text: str, state: WorldState) -> str:
    """这一句问到的、她以前查过的事（知识卡：关键词 + 语义同义双通道召回）。"""

    from ..memory_v2.knowledge_sink import recall_knowledge_note

    return await recall_knowledge_note(self, text, state)
