"""回复上下文和单次模型输入。"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..generation_topics import GenerationTopicContext
from .. import memory_supersede
from ..response_variation import DIRECT_LEAD, ResponseBrief, TeaseGate, tease_lead
from .. import topic_steer
from ..state import WorldState, chat_item_is_fresh
from .reply_stream import INSTRUCTION, allow_bubbles

if TYPE_CHECKING:
    from .reply_pipeline import ReplySubsystem
    from .reply_intake import ReplyTurn


@dataclass(slots=True)
class RetryState:
    """跨重试保留一次性提醒和表达许可；不写回引擎，避免跨会话污染。"""

    incoming_notes: list[str]
    wake_note_kept: str = ""
    delivery_miss_kept: str = ""
    variation_gate: TeaseGate | None = None
    variation_brief: ResponseBrief | None = None
    variation_record: dict[str, Any] = field(default_factory=dict)
    variation_direct_only: bool = False
    variation_banter_off: bool = False
    whole_only: bool = False


@dataclass(frozen=True, slots=True)
class ReplyPrompt:
    """单次生成所用的输入和来源；合并重问时整份替换。"""

    system_prompt: str
    user_prompt: str
    persona_text: str
    node_id: str
    say_limit: int
    blocked_actions: set[str]
    generation_context: GenerationTopicContext
    topic_snapshot: list[dict[str, Any]]
    topic_source_snapshot: dict[str, str]
    bubbles: bool = False
    context_keys: tuple[str, ...] = ()
    dialogue: str = ""
    variation_record: dict[str, Any] = field(default_factory=dict)


def _turn_notes(
    self: ReplySubsystem, turn: ReplyTurn, state: WorldState, retry: RetryState
) -> tuple[list[str] | None, topic_steer.SteerPermission | None]:
    ctx, texts, batch = turn.ctx, turn.texts, turn.batch
    # 「刚被叫醒」之类的临时提示：接管模式也要带上，否则她会以完全清醒的状态回话
    wake_note = retry.wake_note_kept or self._take_wake_note(state)
    retry.wake_note_kept = wake_note
    # 上一轮有句话没送到：当旁白告诉她一次（取走即清，一小时没用就作废）
    delivery_miss_note = (
        retry.delivery_miss_kept or self._take_delivery_miss_note(state)
    )
    retry.delivery_miss_kept = delivery_miss_note
    extra_notes = [
        note
        for note in [
            *retry.incoming_notes,
            wake_note,
            delivery_miss_note,
            *self.sleep_notes(state),
        ]
        if note
    ]
    # 同一句只留一份：wake note 与临睡期提示两边都可能提到
    extra_notes = list(dict.fromkeys(extra_notes))
    density = self.speech_density_hint(state, direct=True)
    if density:
        extra_notes.append(density)
    extra_notes = extra_notes or None
    missing = self.extra_reminders(state, ctx=ctx)
    if missing:
        extra_notes = [*(extra_notes or []), missing]
    remember_note = self.remember_hint(" ".join(texts), ctx=ctx)
    if remember_note:
        extra_notes = [*(extra_notes or []), remember_note]
    layer = self._extension_prompt(state, ctx.session_id)
    if layer:
        extra_notes = [*(extra_notes or []), layer]
    # 「你还不知道他的事」：只有知道是谁在说话时才算得出来
    ask = self._ask_about_hint(state, ctx)
    if ask:
        extra_notes = [*(extra_notes or []), ask]
    # 临时会话（用户 m00001）：该收尾了这一轮就把话引向"我该忙了"；
    # 刚（重新）接管上的第一轮，把上次的摘要注回去（需求 4 / 9）。
    temp_note = self._temp_reply_note(ctx.session_id, ctx.user_id)
    if temp_note:
        extra_notes = [*(extra_notes or []), temp_note]
    # 「这一轮能不能损一句」：结构信息 + 三道闸 + 冷却决定，不额外调模型。
    # 规则层**不再挑策略**：只给出"允许哪几种风格"，要不要损由模型写 tease；
    # 上一版被保真校验拦下的那一次退回直答重来（retry.variation_direct_only），
    # 最多重来一次——**绝不吞掉整句发言**。
    steer_gate = None
    if retry.variation_direct_only:
        # 重来这一次退回直答：话题层也不叠（否则只给字段、不给候选，提示词自相矛盾）
        if retry.variation_gate is not None:
            # 保留上一版"本来想用哪种风格、损哪一句"：事后要看得出这次为什么被放弃
            retry.variation_record = {
                **retry.variation_gate.to_dict(),
                **retry.variation_record,
                "allowed": False,
                "applied": False,
                "downgraded": "保真校验没过，这一轮退回直答",
            }
        extra_notes = [*(extra_notes or []), DIRECT_LEAD]
    else:
        retry.variation_gate, retry.variation_brief = self._plan_variation(
            state, ctx, batch=batch
        )
        if retry.variation_gate is not None:
            retry.variation_record = retry.variation_gate.to_dict()
            lead = tease_lead(  # [vw-eval-ABCD] A：按 schema 选口气
                retry.variation_gate,
                schema=not self.prompts.legacy_reply_schema(),
            )
            if lead:
                # 只有"允许"时才把可选损一句的说明塞进去；不允许就明说别损
                extra_notes = [*(extra_notes or []), lead]
            elif retry.variation_gate.blocked_by in {"mood", "scene", "failed"}:
                # 2026-10-26：这里原本会注入 DIRECT_LEAD（「不用反讽也不用玩笑」）。
                # 实测这三种 blocked_by 很容易长期成立（心情差、场景忙、工具失败），
                # 于是每轮都在提醒她别开玩笑——把她压成另一个人。现在只是"这一轮
                # 不给损一句的提示"，不再反向叮嘱；真正的语义否决（严肃/被拒/陌生人/
                # 高风险）由 tease_permission 自己挡，不需要额外说明。
                pass
    # 这轮该收住玩笑的时候直答：刚怼过、或者他正难受着（判据见 _banter_gate）
    if self._banter_gate(
        state,
        "private" if bool(getattr(ctx, "is_private", False)) else "group",
    ):
        # 两条路（保真校验退回 / 玩笑闸）可能同时命中：同一句只留一份
        if DIRECT_LEAD not in (extra_notes or []):
            extra_notes = [*(extra_notes or []), DIRECT_LEAD]
        # 已经明说别损了：这一轮的 tease 一律忽略（不然提示词自己打架）
        retry.variation_banter_off = True
    # T12 Step 3（E2）：上一轮把话拐走之后到点还没接着说 → 注入一次提醒。
    # 走的是同一条 extra_notes 通道；取走就清空，所以只说一次。
    # 配置开关关掉时连提醒也不再注入（最轻回滚 = 关一个键，不留半截行为）。
    if self._topic_steer_enabled():
        steer_pending = topic_steer.pending(state)
        steer_pending, steer_note = topic_steer.take_reminder(steer_pending)
        if steer_note:
            topic_steer.write_pending(state, steer_pending)
            extra_notes = [*(extra_notes or []), steer_note]
    # 「这一轮的话能不能拐到她自己的事上」：只在闲聊/分享的回合、她手头真有
    # 事、且没过冷却/日上限时才把候选塞进提示词；其余情况一个字都不加
    # （不许拐的回合提示词与以前逐字节相同）。重来那一次是保真校验挂的，
    # 这一轮已经退回直答了，不再叠一层话题。
    if not retry.variation_direct_only:
        steer_gate = self._plan_topic_steer(state, ctx)
        # [vw-eval-ABCD] B：精简 schema 没 topic 字段 → 不注入（不留半截行为）
        steer_lead_text = (
            ""
            if self.prompts.legacy_reply_schema()
            else topic_steer.steer_lead(steer_gate)
        )
        if steer_lead_text:
            extra_notes = [*(extra_notes or []), steer_lead_text]
    from .. import group_catalogue
    if group_catalogue.available(ctx.session_id, ctx.user_id):
        extra_notes = [*(extra_notes or []), group_catalogue.HINT]
    return extra_notes, steer_gate


async def _recall_for_reply(self: ReplySubsystem, state: WorldState, ctx):
    """Fetch independent context concurrently; join all readers before leaving the state lock."""
    async def presets():
        try:
            return await self._meme_presets(state, ctx, budget=0.8)
        except Exception as exc:
            self._log('debug', f'表情包预选跳过：{exc}')
            return []

    memory_limit = int(self.world.limits.max_think_memory or 8)
    memory = self.recall_memories_for_reply(
        session_id=state.session_id,
        persona_id=ctx.persona_id,
        node_id=state.node_id,
        focus_user=ctx.user_id,
        query=str(getattr(ctx, "text", "") or ""),
        limit=memory_limit,
        exclude_action_scenes=True,
        include_superseded=memory_supersede.wants_history(
            str(getattr(ctx, "text", "") or "")
        ),
        source="reply",
    )
    readers = [asyncio.create_task(coro) for coro in (
        memory, self._knowledge_note(ctx.text, state), self._persona_text(state.session_id), presets(),
    )]
    try:
        return await asyncio.gather(*readers)
    except BaseException:
        for task in readers:
            if not task.done():
                task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        raise


def _conversation_view(self: ReplySubsystem, turn: ReplyTurn, state: WorldState):
    """展示批次只负责阅读和引用，不加入调度队列、决策输入或任务授权。"""
    session = turn.ctx.session_id
    until, seq = self._watermark(state, session)
    background = self.chat_context_for_reply(
        state, turn.ctx, exclude_entries=self.reply_batch_entries(turn.batch)
    )
    # 同一窗口按留档顺序合流；触发消息保留适配器注解，不拿原始正文覆盖。
    positions = {key: i for i, row in enumerate(state.recent_chat) if (key := self.event_key_of(row))}
    history, current = [], list(turn.batch)
    for row in background:
        if (self._chat_origin(row, state) != session or row.get('is_self') or row.get('recalled')
                or not chat_item_is_fresh(row, replied_until=until, replied_seq=seq)):
            # 新消息已另列。历史末行即便是她自己，也不能据此推断“之后没有人接”。
            history.append(dict(row, _reply_history=True) if row.get('is_self') else row)
            continue
        current.append(dict(row, origin=session, user_name=row.get('name'), wall_at=row.get('at'),
                            trigger=False))
    current.sort(key=lambda row: positions.get(self.event_key_of(row), len(state.recent_chat)))
    return history, current


async def prepare_prompt(
    self: ReplySubsystem, turn: ReplyTurn, state: WorldState, retry: RetryState,
    history: list[dict[str, Any]] | None,
) -> ReplyPrompt:
    """由调用方持有会话锁。一次性取现场、引用编号和候选，不能挪到模型返回后。"""
    ctx = turn.ctx
    decision_id, input_event_ids = turn.decision_id, turn.input_event_ids
    node = self.node(state.node_id) or self.node(self.default_node_id())
    extra_notes, steer_gate = _turn_notes(self, turn, state, retry)
    (memories, _), knowledge_note, persona_text, meme_presets = await _recall_for_reply(self, state, ctx)
    self._mark_timeline(ctx, 'recall_ready')
    if knowledge_note:
        extra_notes = [*(extra_notes or []), knowledge_note]
    # Candidate IDs and proposal sources are explicit, bounded data.
    from ..topic_policy import RequestEvidence
    request_evidence = RequestEvidence(session_id=ctx.session_id, event_id=ctx.event_key,
        explicit_question=False, source_event_ids=tuple(input_event_ids))
    reply_query = await self.query_topic_candidates(state, session_id=ctx.session_id, limit=2,
        usage="reference", request_evidence=request_evidence,
        request_text=ctx.text, request_event_id=ctx.event_key,
        reference_gate=True)
    self._mark_timeline(ctx, 'topics_ready')
    reply_candidates = reply_query['candidates']
    topic_snapshot = [candidate.topic.to_row() for candidate in reply_candidates]
    snapshot_source_ids = list(dict.fromkeys(source for candidate in reply_candidates for source in candidate.topic.source_event_ids))
    frozen_sources = await self.db.call("get_source_events_by_ids", snapshot_source_ids, scope_id=self.topic_scope(ctx.session_id))
    topic_source_snapshot = {str(key): json.dumps(row, sort_keys=True, ensure_ascii=False) for key, row in frozen_sources.items()}
    generation_inputs = [str(row['event_id']) for row in
        (await self.db.call('get_decision', decision_id)).get('inputs', [])]
    if set(generation_inputs) != set(input_event_ids):
        raise RuntimeError('generation inputs differ from durable decision')
    generation_context = GenerationTopicContext.capture(
        phase_id=uuid.uuid4().hex, decision_id=decision_id,
        origin_session_id=ctx.session_id, generated_at=self._now(),
        topics=topic_snapshot, sources=topic_source_snapshot,
        request_event_id=ctx.event_key, request_text=ctx.text,
        input_event_ids=input_event_ids)
    await self.db.call('kv_set', 'topic-query:' + generation_context.phase_id, reply_query['coverage'])
    await self._note_topic_recall(ctx.session_id, "reference", generation_context.phase_id, reply_query)
    # 2026-10-26：这里原本还会追加两行——「谈资表达软倾向：权重 0.35…」
    # 与「本轮来源白名单：[evt_xxx, …]」。前者是给开发者看的配置数字，
    # 她读不懂；后者是程序用的键，模型无法引用，只会白占预算。
    # 来源约束由下面的 reference_hint_note 与投递侧校验负责。
    if topic_snapshot:
        # T8-3：先接住对方那句话里的具体词，再讲自己想起的事；
        # 没有钩子就不许用"我想起"句式（文案在 engine.reference_hint_note）。
        reference_note = self.reference_hint_note(reply_candidates, ctx.text)
        if reference_note:
            # 空列表已规整成 None，不能假定这里仍能直接 append。
            # 线上就是这么炸的：AttributeError: 'NoneType' object has no attribute 'append'。
            extra_notes = [*(extra_notes or []), reference_note]
    # 有人正在跟她说话：话太密时只提醒别刷屏，不把她按成哑巴
    _cell, say_limit, style_text = self.style_for(
        state, ctx.session_id, direct=True
    )
    # 配额用尽的动作：这一轮既不列进提示词，也不接受模型写它
    blocked_actions = self._hidden_actions(state, ctx.session_id)
    reply_notes = await self.runtime_notes(
        state.session_id, situation=ctx.text, path="reply"
    )
    if not bool(getattr(self.world, "skills_in_chat_enabled", False)):
        # 日常闲聊不塞内置运维流程，但允许注入实操沉淀下来的「同类泛化能力」
        try:
            reply_notes["skills_block"] = await self.learned_skills_prompt_block(
                ctx.text, session_id=state.session_id, path="reply"
            )
        except Exception:
            reply_notes["skills_block"] = ""
    self._mark_timeline(ctx, 'runtime_ready')
    background, current = _conversation_view(self, turn, state)
    system_prompt = self.prompts.build_autonomous_system_prompt(
        persona_text=persona_text,
        state=state,
        node=node,
        available_tools=self.available_tools(),
        memories=memories,
        engagement_hint=self.engagement.hint(state),
        recent_chat=background,
        other_context=ctx.other_context,
        extra_notes=extra_notes,
        max_messages=say_limit,
        reasoning=True,
        style_block=style_text,
        **self._stable_prompt_kwargs(
            state,
            current_session=ctx.session_id,
            blocked_actions=blocked_actions,
        ),
        current_session=ctx.session_id,
        session_labels=self.session_labels(state),
        chat_images=dict(ctx.image_marks or {}),
        meme_images=list(ctx.meme_images or []),
        profile_text=self.profile_block(state, ctx),
        samples=self.voice_sample_lines(
            state, ctx.session_id, signal=self.tone_signal(state, ctx.text)
        ),
        # 用户 m21391：第 5 层（时间/天气/地点/手上/心情/记忆/最近的事）挪到
        # user 消息最前面——每轮都变的东西留在 system 里，等于把最贵的部分
        # 放在最容易失效的位置，还会连带废掉别的插件注入的 system 前缀。
        runtime_in_user=True,
        # 这是**在回别人的话**：多给她一条"这一轮可以不接"的路
        # （response: false + response_reason），见 format_layer。
        answering=True,
        # 表达变奏开着才给 tease 字段（关着时第 3 层逐字节不变）
        # [vw-eval-ABCD] A3：字段与闸门同生同死（原来只看总开关 → 恒真）
        tease=bool(retry.variation_gate is not None and retry.variation_gate.allowed),
        # 话题层：这一轮允许拐走（有候选、没过冷却/上限）才给 topic 字段
        topic=bool(steer_gate is not None and steer_gate.allowed),
        cold_split=self._cold_split_active(),
        **reply_notes,
    )
    node_id = state.node_id
    bubbles = not retry.whole_only and allow_bubbles(self, turn, node_id=node_id, blocked=blocked_actions, limit=say_limit, rows=current)
    user_prompt, dialogue = _user_prompt(self, turn, state, meme_presets, current, bubbles)
    if bubbles:
        system_prompt += INSTRUCTION % say_limit
    # 留一份"实际发出去的完整请求"：调试页看的就是它（见 preview_last_reply_request）
    self._remember_prompt_snapshot(
        session_id=ctx.session_id,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        contexts=history,
        batch=current,
        chat_rows=list(state.recent_chat),
    )
    return ReplyPrompt(
        system_prompt=system_prompt, user_prompt=user_prompt, persona_text=persona_text,
        node_id=node_id, say_limit=say_limit, blocked_actions=blocked_actions,
        generation_context=generation_context, topic_snapshot=topic_snapshot,
        topic_source_snapshot=topic_source_snapshot, bubbles=bubbles,
        dialogue=dialogue,
        context_keys=tuple(key for row in current if (key := self.event_key_of(row))),
        variation_record=dict(retry.variation_record),
    )


def _user_prompt(self: ReplySubsystem, turn: ReplyTurn, state: WorldState, meme_presets: list, batch: list, bubbles: bool) -> tuple[str, str]:
    ctx, decision_id = turn.ctx, turn.decision_id
    # 在下一次 await 之前取走：这一轮真正该用的现场
    reply_scene = str(getattr(self.prompts, "last_runtime_block", "") or "")
    # 用户 m10689：引用要能"说编号"就不怕同名/重名（群里两个 yuki）。
    # 编号按这一批的渲染顺序给，同时记进 outcome.quote_index：
    # 她写 quote: 3 时，说的就是这批里第 3 条。
    reply_entries = self.reply_batch_entries(
        batch, chat_rows=list(state.recent_chat)
    )
    quote_index: dict[str, str] = {}
    for number, entry in enumerate(reply_entries, 1):
        message_id = str(entry.get("message_id") or "").strip()
        if not message_id:
            continue
        entry["quote_no"] = number
        quote_index[str(number)] = message_id
    # 按**这一轮决策**住（用户 m09933）：以前按会话键存，而分过组的会话共用
    # 同一个 state_key——私聊渲染一次、群里渲染一次都会覆盖同一张表，
    # 她写 quote: 2 就可能拿到另一个会话那一批的第 2 条（引到别人头上）。
    # 引用动作是 tick 里跑的，用 decision_id 换回来就只认自己这一批。
    quote_indexes = getattr(self, "_quote_indexes", None)
    if quote_indexes is None:
        quote_indexes = self._quote_indexes = {}
    quote_indexes[str(decision_id)] = quote_index
    while len(quote_indexes) > 32:
        quote_indexes.pop(next(iter(quote_indexes)), None)
    # 用户 m21077：每轮预选几张表情包，**只给文字清单、不带图**
    # （find_meme 那条路照旧带缩略图，是"准的那一次"）。
    preset_store = getattr(self, "_meme_presets_by_decision", None)
    if preset_store is None:
        preset_store = self._meme_presets_by_decision = {}
    preset_store[str(decision_id)] = list(meme_presets or [])
    while len(preset_store) > 32:
        preset_store.pop(next(iter(preset_store)), None)
    user_prompt = self.prompts.build_reply_user_prompt(
        bubbles=bubbles,
        entries=reply_entries,
        is_private=ctx.is_private,
        addressing=self.reply_addressing(state, ctx),
        from_session=self.reply_place(state, ctx.session_id),
        image_marks=dict(ctx.image_marks or {}),
        meme_presets=meme_presets,
        # 第 5 层原样搬过来（见上面 runtime_in_user=True）
        scene=reply_scene,
    )
    # 用同一份只读条目，不在异步记账时重读 recent_chat，也不带跨窗背景、地图或动作。
    dialogue = ''
    if self._cold_split_active() and len(reply_entries) > 1:
        lines, _ = self.prompts.render_chat_rows(
            reply_entries, 320, now=self.prompts._now(), forward_short=False,
            current_session=ctx.session_id,
        )
        trigger = next((i for i, row in enumerate(reply_entries, 1) if row.get('is_trigger')), len(reply_entries))
        dialogue = f'触发消息：第 {trigger} 条。\n' + '\n'.join(lines)
    return user_prompt, dialogue
