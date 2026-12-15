"""即时动作的表达与效果、模板、续接及需求反馈。"""

from __future__ import annotations

from typing import Any
from .. import json_actions
from ..json_actions import (
    PlannedAction,
    extract_json_object,
    parse_action_payload,
    speakable_messages,
)
from ..memory import INNER
from ..models import ActionDef, NodeDef, action_intimacy, pronoun_for as pronounce_for
from ..planner import create_plan
from ..state import STATE_DROWSY, WorldState
from ._base import TickOutcome, _guess_duration_seconds, _to_int_or_default
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


async def finish_instant(
    self: ActionAgentSubsystem, state: WorldState, node: NodeDef | None, outcome: TickOutcome,
    definition: ActionDef, action: PlannedAction,
) -> None:
    messages = await self._instant_output(
        state, node, definition, action, session_id=outcome.home()
    )
    if definition.id == "say" and messages:
        # 方案 B（用户 m07419）：她可以在 say 里写 ``quote`` 指定引用哪一条。
        # 用户 m09933 定的口径：**只认编号**（这一批方括号里的那个数字），
        # 不抄内容、不默认引用、不猜；``quote`` 不是动作 schema 里的参数，
        # reply 解析时只留在 ``action.raw`` 里，所以两处都要看。
        raw_action = action.raw if isinstance(action.raw, dict) else {}
        wanted = str(
            action.params.get("quote") or raw_action.get("quote") or ""
        ).strip()
        if wanted:
            found = self._quote_message_for(
                state,
                wanted,
                outcome.home(),
                quote_index=getattr(outcome, "quote_index", None),
                decision_id=str(getattr(outcome, "decision_id", "") or ""),
            )
            # 引用也要能看见（用户 m14293）：她写的是几号、对没对上、
            # 对上的那条原话是什么。对不上时日志里同样留痕，不用翻 note。
            snippet = ""
            if found:
                for row in reversed(list(state.recent_chat or [])):
                    if str(row.get("message_id") or "") == found:
                        snippet = " ".join(str(row.get("text") or "").split())[:40]
                        break
            outcome.quote_log = {
                "wanted": wanted[:40],
                "message_id": found,
                "ok": bool(found),
                "snippet": snippet,
            }
            if found:
                outcome.quote_message_id = found
            else:
                if wanted.strip().strip("[]").isdigit():
                    note = f"想引用「{wanted[:20]}」，但这一批里没有这个编号，这条不引用"
                else:
                    note = (
                        f"想引用「{wanted[:20]}」，但现在只能按编号引用"
                        "（聊天记录前面的 [数字]），这条不引用"
                    )
                outcome.notes.append(note)
    speaker = self._speech_target(state, action, outcome)
    # v3.1.0：支持 say 动作传 "at": ["用户ID"]（与 messages 并排）
    if definition.id == "say" and (not action.send_to or speaker == outcome.home()):
        raw_action = action.raw if isinstance(action.raw, dict) else {}
        raw_at = (
            list(getattr(action, "at", []) or [])
            or json_actions._parse_at_targets(
                action.params.get("at") or raw_action.get("at")
            )
        )
        if raw_at:
            resolved_at = self._resolve_say_at_targets(state, raw_at)
            outcome.at_log = {"raw": list(raw_at), "resolved": list(resolved_at)}
            for uid in resolved_at:
                if uid not in outcome.at_targets:
                    outcome.at_targets.append(uid)
    dropped = speaker is None and bool(messages)
    if dropped:
        # 她想去的地方不在名单里（例如「私聊某个没在组里的人」）：
        # 这句不发出去，也不改发到当前会话——免得私下的话当众说出口。
        await self._log_event(
            state,
            "skip",
            {
                "action": definition.id,
                "note": (
                    f"她想去「{action.send_to}」说这句，但那儿不在她能说话的地方里，"
                    "这句没说出口"
                ),
            },
            outcome=outcome,
            # 落点解析失败（speaker 是 None）：记她这一轮本来要在哪儿说话
            target=speaker or outcome.home(),
        )
        outcome.notes.append(
            f"落点「{action.send_to}」不在她能说话的地方里，这句话已丢弃"
        )
    if definition.id == "say" and not messages and not dropped:
        # 模型排了"说一句"却没带话，补生成也没出内容：这件事必须留下痕迹，
        # 否则日志里只看得到「她什么都没说」，看不出是没话可说还是生成失败。
        await self._log_event(
            state,
            "skip",
            {
                "action": definition.id,
                "note": "「说话」这一步没生成出内容（模型没给话，或补生成空手而归）",
            },
            outcome=outcome,
        )
        outcome.notes.append("「说话」这一步没生成出内容，这句没说出来")
    if definition.id == "share":
        if messages and not dropped:
            for text in messages:
                outcome.add_speech(text, speaker, generation_context=getattr(action, '_generation_topic_context', None),
                    delivery_decision_id=getattr(action, '_delivery_decision_id', ''),
                    execution_id=getattr(action, '_generation_execution_id', ''))
            self._count_share(state)
    elif self._action_speaks(definition):
        if not dropped:
            for text in messages:
                outcome.add_speech(text, speaker, generation_context=getattr(action, '_generation_topic_context', None),
                    delivery_decision_id=getattr(action, '_delivery_decision_id', ''),
                    execution_id=getattr(action, '_generation_execution_id', ''))
    elif definition.id == "think" and action.content:
        state.add_thought(action.content)
        self.memory.remember(
            session_id=state.session_id,
            persona_id="",
            node_id=state.node_id,
            content=action.content,
            memory_type=INNER,
            emotion=state.mood,
            weight=0.35,
            affect=state.affect,
            valence=state.valence,
        )
    self.dynamics.apply_effects(
        state, definition.on_complete.effects, world=self.world, now=self._now()
    )
    # 她主动贴过来这一下：低落时也算一次安抚（不占当天聊天额度）
    await self._maybe_soothe_from_action(state, definition, outcome=outcome)
    # 瞬时动作也走这条完成路径（`_finish_action` 是持续 / 工具动作那条），
    # 所以"亲近一下满足欲求"两边都要接上
    await self._satisfy_desire_from_action(state, definition, outcome)
    state.add_event("action", {"type": definition.id, "visible": definition.visible})
    await self._log_event(
        state,
        "action",
        {
            "type": definition.id,
            "visible": bool(definition.visible),
            "messages": list(messages),
            "content": action.content,
            "target": action.target,
            "params": dict(action.params or {}),
        },
        outcome=outcome,
        # 这一步真说给了谁：speaker 是解析出来的落点（丢了就是 None，退回本轮落点）
        target=speaker or "",
        origin_session=str(getattr(outcome, "speech_home", "") or ""),
    )


def _satisfy_curiosity(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: dict[str, Any],
    outcome: TickOutcome | None = None,
) -> float:
    """检索型动作真查到东西之后，好奇心按配置回落一次，返回降了多少。

    为什么要在动作之外再扣一刀：动作自己配的 ``curiosity: -0.06`` 只够抵消一小时的
    自然增长，而她的好奇心是按分钟涨的——指望那一口把好奇心压到阈值以下是做不到的，
    结果就是冷却（45 分钟）一到又去查同一件事，看起来像"疯狂上网"。
    """

    if definition is None:
        return 0.0
    if str(getattr(definition, "tool_flow", "simple")) != "search":
        return 0.0
    amount = float(getattr(definition, "search_satisfy_curiosity", 0.30) or 0.0)
    if amount <= 0:
        return 0.0
    # 什么都没查到（没配检索工具 / 工具全报错）：这一次不算"满足"
    found = str(
        action.get("tool_evidence_text") or action.get("tool_result") or ""
    ).strip()
    if not found:
        return 0.0
    before = float(state.curiosity)
    state.curiosity = max(0.0, min(1.0, before - amount))
    dropped = before - state.curiosity
    if dropped <= 0:
        return 0.0
    if outcome is not None:
        outcome.notes.append(f"查完东西了：好奇心 -{dropped:.2f}")
    return dropped


async def desire_intimacy(self: ActionAgentSubsystem, state: WorldState, definition: ActionDef | None) -> float:
    """这个动作算多"亲密的肢体接触"（0~1），用来满足欲求。

    三层，从确定到不确定：

    1. 动作自己在编辑器里写了「亲密程度」→ 直接用；
    2. 内置对照表（`DEFAULT_INTIMACY`）里有的 → 用表里的值，不花任何调用；
    3. **用户自己新加的动作**：交给便宜模型判一次（跟"能不能走安抚通道"共用
       同一份判断与缓存，动作改过名字 / 说明才会重判）。
    """

    if definition is None:
        return 0.0
    explicit = getattr(definition, "intimacy", None)
    if explicit is not None:
        try:
            return max(0.0, min(1.0, float(explicit)))
        except (TypeError, ValueError):
            return 0.0
    known = action_intimacy(definition)
    if known > 0:
        return known
    if str(getattr(definition, "target_type", "none") or "none") == "none":
        return 0.0
    await self._ensure_intimacy_traits()
    score = self.intimacy_of(definition)
    if score is None:
        score = await self._classify_intimacy(state, definition)
    try:
        return max(0.0, min(1.0, float(score or 0.0)))
    except (TypeError, ValueError):
        return 0.0


async def _satisfy_desire_from_action(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    outcome: TickOutcome | None = None,
) -> float:
    """亲近一下：抱一抱、摸摸头这种**真的碰到**的动作会满足欲求。

    跟好奇心那条不一样——它不需要"查到东西"才算数：她是真把这一下做到人身上了，
    做完就是做完了。欲求是**跟人有关**的驱力（见 WorldState.desire），
    所以只有对着人的动作才动它，冲着空气做的动作（发呆、看书）没有影响。

    返回降了多少（0 = 这一步不算亲密接触）。
    """

    if definition is None:
        return 0.0
    intimacy = await self.desire_intimacy(state, definition)
    if intimacy <= 0:
        return 0.0
    # 扩展可以按"这一次是什么样的接触"给比例：0 = 一点都不解渴（只升温）
    scale = self.extensions.contact_relief_scale(
        definition, state, state.session_id
    )
    dropped = self.dynamics.satisfy_desire(
        state, intimacy, scale=scale, now=self._now()
    )
    if dropped <= 0:
        return 0.0
    if outcome is not None:
        outcome.notes.append(f"亲近了一下：欲求 -{dropped:.2f}")
    return dropped


def _action_speaks(self: ActionAgentSubsystem, definition: ActionDef) -> bool:
    """这个动作产出的文本要不要发到群里。

    「动作会发到群里」这个开关藏得比较深，新建动作时默认还是关的，于是出现过
    两次同款事故：单轮动作让大模型写的话、模板动作写好的文案，都只进了日志，
    群里什么都看不到。所以判定改成看"这个动作有没有话要说"：

    - 内心活动类（想事情）永远不发，它的产出只进内心活动与记忆；
    - 模板写了文案 → 这句话本来就是给群里看的，发；
    - 单轮动作 → 它的定义就是"让大模型说一句"，发；
    - 目标写着「群 / 某个群友」的 → 也是明确想说话，发；
    - 剩下的（没有文案、纯空间动作）保持静默。
    """

    if definition.visible:
        return True
    if definition.id in self.INNER_ACTIONS:
        return False
    if definition.llm_level == "template":
        return bool(str(definition.template or "").strip())
    if definition.llm_level == "single":
        return True
    return definition.target_type in ("group", "user")


async def _instant_output(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    definition: ActionDef,
    action: PlannedAction,
    *,
    session_id: str = "",
) -> list[str]:
    """瞬时动作的输出文本。"""

    if definition.id == "say":
        if action.messages:
            return list(action.messages)[: self.world.limits.max_messages_per_say]
        if action.interject:
            return await self._generate_text_actions(
                state,
                node,
                "群里正在聊上面「最近群里在聊」那些内容。"
                "如果你确实有话想接，就自然地接一句（不要逐条复述、不要总结、不要点名批评）；"
                "先看清那几句是谁在对谁说：没点名找你的话，就当他们在互相聊，"
                "别把别人话里的「你」当成你自己，也别用「主人」这类专属称呼去接；"
                "如果说不出什么，就返回空的动作列表，保持安静。",
                session_id=session_id,
            )
        return await self._generate_text_actions(
            state,
            node,
            "你现在想和群里的人说点什么。用一个符合你此刻状态和人设的短句说出来，"
            "自然、口语化、不要解释设定。",
            session_id=session_id,
            # 这一句是她自己想说的：好奇心高的时候可以顺着问一句还不知道的事
            autonomy=True,
        )
    if definition.id == "share":
        if not self._share_allowed(state):
            return []
        if action.messages:
            return list(action.messages)[: self.world.limits.max_messages_per_say]
        return await self._generate_text_actions(
            state,
            node,
            self._share_instruction(state, session_id),
            session_id=session_id,
        )
    if definition.llm_level == "template":
        text = self.render_template(definition.template, state, node, action)
        return [text] if text else []
    if action.content:
        return [action.content]
    # 「单轮」动作：这一轮没有现成台词（日程、计划里的步骤都没有），
    # 就让大模型按动作语义现写一句——不然只会发一句机械文案。
    if definition.llm_level == "single" and self.llm is not None:
        generated = await self._generate_text_actions(
            state,
            node,
            self._single_action_instruction(
                state, definition, action, session_id=session_id
            ),
            session_id=session_id,
        )
        if generated:
            return generated
    # 没配模型、发言额度用完、或者它没说出什么：退化成一句动作文案
    label = definition.name or definition.id
    target_name = self._target_name(state, action.target)
    if action.target and target_name:
        return [
            self.render_template(f"（{{bot}}{label}了 {{user}}）", state, node, action)
        ]
    return [self.render_template(f"（{{bot}}{label}）", state, node, action)]


def _share_instruction(
    self: ActionAgentSubsystem, state: WorldState | None = None, session_id: str = ""
) -> str:
    """「分享」这条提示词：要的是随手一句，不是一段叙事（用户 m00826）。

    旧版只说「用 1~2 条简短自然的消息说出来」，模型于是把一件事从头讲到尾
    （「湖边那张便签掉进板缝了 我慢慢抽出来 只有点浅褶 画还看得清」）——
    读起来像一段总结，不是群里随口发的话。她真正会发的通常是**一句半、
    带情绪、留着让人接**；所以这里把"长度/断法/别说全"写成硬要求。

    用户 m12341：她可能正好在跟人聊天时想说这件事。不拦她，而是把对面刚说的
    话给她，让她先接一句、再把话题自然拐到这件事上。
    """

    lines = [
        "你想在群里说一件刚刚发生的小事。",
        "只发一条，通常 5~20 个字，像随手打出来的：可以只有半句、可以只吐槽一句、可以不带标点。",
        "别交代前因后果，别把事情讲完，也别每条都工整整收句号——留一点让人接话的空。",
        "挑最想说的那一下说出来就行（东西掉了、看见什么、突然想到什么）。",
    ]
    chat: list[str] = []
    if state is not None:
        try:
            if self.conversation_active(state, session_id):
                chat = [
                    f"{str(row.get('user_name') or row.get('name') or '对方')}："
                    f"{str(row.get('text') or '').strip()}"
                    for row in self.chat_window(state, session_id or state.session_id)[-4:]
                    if isinstance(row, dict) and str(row.get("text") or "").strip()
                ]
        except Exception:
            chat = []
    if chat:
        lines.extend(
            [
                "",
                "# 你们刚在聊这些",
                *[f"- {item}" for item in chat],
                "",
                "你们正聊着：先接住最近那一句（别当成他没开口），再把话题自然拐到这件小事上；"
                "接不上的话就只提一句，别硬拐。",
            ]
        )
    meme = getattr(self.world, "meme", None)
    if meme is not None and bool(getattr(meme, "enabled", False)):
        lines.append(
            "要是表情包比文字更贴，就只发一张（send_meme，params.intent 写清想发什么），不用配字。"
        )
    return "\n".join(lines)


def _single_action_instruction(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    action: PlannedAction,
    *,
    session_id: str = "",
) -> str:
    """「单轮」动作没现成台词时，给大模型的一句交代。

    ``session_id``：**这一轮实际说话的会话**。她的状态住在组的主页会话里
    （本机是私聊），拿 ``state.session_id`` 判群/私聊，群里的动作就会写成
    一对一口吻（DB 实证：群里发「递给你啦，看完不准再要了」）。
    留空 = 老行为（按 ``state.session_id``）。
    """

    label = definition.name or definition.id
    sid = session_id or str(getattr(state, "session_id", "") or "")
    who = self._spoken_target(state, action.target, session_id=sid)
    private = not self.chat_is_group(sid)
    lines = [
        f"你刚刚做了「{label}」这个动作。",
        f"这个动作是什么意思：{definition.description or label}。",
    ]
    if action.intent and action.intent.strip() not in ("", label):
        lines.append(f"你当时的想法：{action.intent.strip()}")
    if who:
        lines.append(
            f"对象是{who}——就是正在跟你说话的那个人。"
            if private
            else f"对象是 {who}。"
        )
    lines.append(
        "用你自己的口吻说一句"
        + ("发给他的话" if private else "发到群里的话")
        + "：短、自然、像随口说的，"
        "不要解释设定、不要分点、不要写成在招呼全场。"
    )
    return "\n".join(lines)


def _spoken_target(
    self: ActionAgentSubsystem, state: WorldState, target: str, *, session_id: str = ""
) -> str:
    """当着本人的面怎么称呼对方：私聊一律「你」，群里认得出名字才用名字。

    动作文案里的 `{user}` 原来直接填平台昵称，私聊里就变成
    「（她凑过去蹭了蹭astrbot）」——那是**账号名**，不是人；名字还能是伪装的
    （认人只看 id）。所以私聊里换成第二人称，群里照旧用名字、认不出就还是「你」。

    ``session_id``：这一轮实际说话的会话（不是状态所属会话）。留空 = 老行为。
    """

    sid = session_id or str(getattr(state, "session_id", "") or "")
    if not self.chat_is_group(sid):
        return "你"
    return self._target_display(state, target) or "你"


def _target_name(state: WorldState, target: str) -> str:
    if not target:
        return ""
    record = state.user_presence.get(target)
    if record and record.get("name"):
        return str(record["name"])
    return target


def _target_display(state: WorldState, target: str) -> str:
    """写进文案里的称呼：认得出名字就用名字，认不出就别把 QQ 号写进句子里。"""

    if not target:
        return ""
    record = state.user_presence.get(target)
    if record and record.get("name"):
        return str(record["name"])
    return ""


async def _run_poke(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    outcome: TickOutcome,
    definition: ActionDef,
    action: PlannedAction,
) -> None:
    """戳一戳：调平台接口戳对方一下；平台不支持就退化成一句动作文案。"""

    target = str(action.target or "").strip()
    if not target:
        # 没给目标：挑一个最近说过话的人，谁在就戳谁
        recent = state.recent_active_users(limit=1)
        target = str(recent[0].get("user_id") or "") if recent else ""

    ok = False
    reason = ""
    route = ""
    poker = getattr(self.messenger, "poke", None)
    if not target:
        reason = "不知道要戳谁（群里还没有人说话）"
    elif not callable(poker):
        reason = "当前发送通道不支持戳一戳"
    else:
        try:
            # 在"她现在说话的地方"戳：私聊里说话就戳私聊，别戳到群里去
            result = await poker(outcome.home(), target)
            ok = bool(getattr(result, "ok", result))
            reason = str(getattr(result, "reason", "") or "")
            route = str(getattr(result, "route", "") or "")
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"

    if ok:
        outcome.notes.append(f"戳了 {self._target_name(state, target)}")
        await self._log_event(
            state,
            "poke",
            {
                "target": target,
                "name": self._target_name(state, target),
                "ok": True,
                "route": route,
            },
            outcome=outcome,
        )
    else:
        # 戳不动也要留痕：不然只看到她"变成了固定文案"，不知道是为什么
        outcome.notes.append(f"戳不动 {target}：{reason or '未知原因'}")
        await self._log_event(
            state,
            "poke",
            {
                "target": target,
                "name": self._target_name(state, target),
                "ok": False,
                "note": reason or "没有可用的戳一戳通道",
            },
            outcome=outcome,
        )
        text = self.render_template(definition.template, state, node, action)
        if text:
            outcome.add_speech(text, self._speech_target(state, action, outcome))
    self.dynamics.apply_effects(
        state, definition.on_complete.effects, world=self.world, now=self._now()
    )
    state.add_event("action", {"type": "poke", "visible": bool(outcome.messages)})
    await self._log_event(
        state,
        "action",
        {
            "type": "poke",
            "target": target,
            "target_name": self._target_name(state, target),
            "ok": ok,
            "note": "戳了一戳" if ok else f"没戳成，改用文案：{reason}",
        },
        outcome=outcome,
        origin_session=str(getattr(outcome, "speech_home", "") or ""),
    )


def render_template(
    self: ActionAgentSubsystem,
    text: str,
    state: WorldState,
    node: NodeDef | None,
    action: PlannedAction,
) -> str:
    """渲染动作模板里的占位符：{bot} 她自己、{user} 目标群友、{node} 当前地点。"""

    if not text:
        return ""
    bot = (
        (self.world.bot_name or "").strip()
        or state.bot_base_nickname
        or pronounce_for(self.world.gender)
    )
    user = self._spoken_target(state, action.target) or "你"
    result = (
        text.replace("{bot}", bot)
        .replace("{user}", user)
        .replace("{node}", (node.name if node else "") or "")
    )
    return result


async def _run_chain(
    self: ActionAgentSubsystem,
    state: WorldState,
    chain: list[Any],
    outcome: TickOutcome,
    *,
    depth: int,
) -> None:
    """执行日程动作链：瞬时动作立即执行；持续动作启动后，剩余步骤转为计划。"""

    skipped = 0
    for index, step in enumerate(chain or []):
        action = PlannedAction(
            type=str(getattr(step, "type", "") or ""),
            messages=list(getattr(step, "messages", []) or []),
            target=str(getattr(step, "target", "") or ""),
            target_node=str(getattr(step, "target_node", "") or ""),
            content=str(getattr(step, "content", "") or ""),
            # 这一步"想干什么"必须带过去：工具型动作的参数就是照它补的，
            # 丢了它就只能拿动作说明兜底（以前日程里写的意图等于白写）
            intent=str(getattr(step, "intent", "") or ""),
            params=dict(getattr(step, "params", {}) or {}),
            duration=int(getattr(step, "duration", 0) or 0),
            queries=[
                str(item) for item in (getattr(step, "queries", []) or []) if str(item)
            ],
            search_depth=str(getattr(step, "search_depth", "") or ""),
            read_pages=_to_int_or_default(getattr(step, "read_pages", None), -1),
        )
        definition = self.world.action_map().get(action.type)
        if definition is None:
            outcome.notes.append(f"日程里的动作 {action.type} 不存在，已跳过")
            skipped += 1
            await self._log_event(
                state,
                "skip",
                {"action": action.type, "note": f"日程里的动作「{action.type}」不存在"},
                outcome=outcome,
            )
            continue
        if not definition.enabled:
            # 停用 = 当作根本没有这个动作（日程里排到的这一步也跳过）
            outcome.notes.append(f"日程动作 {action.type} 已停用，已跳过")
            skipped += 1
            await self._log_event(
                state,
                "skip",
                {
                    "action": action.type,
                    "note": f"日程的这一步「{definition.name or action.type}」已停用",
                },
                outcome=outcome,
            )
            continue
        ok, reason = self._check_preconditions(state, definition)
        if not ok:
            outcome.notes.append(
                f"日程动作 {action.type} 前置条件不满足（{reason}），已跳过"
            )
            skipped += 1
            # 日程被跳过的原因必须进事件日志，否则日志页看不出"她为什么没做这件事"。
            await self._log_event(
                state,
                "skip",
                {
                    "action": action.type,
                    "note": f"日程的这一步「{definition.name or action.type}」前置条件不满足：{reason}",
                },
                outcome=outcome,
            )
            continue
        if definition.category == "continuous":
            await self._start_action(
                state, self.node(state.node_id), outcome, definition, action, depth, True
            )
            rest = chain[index + 1 :]
            if rest and (
                state.current_action is not None or state.state == STATE_DROWSY
            ):
                # 临睡期也算"手上这件事没做完"：日程后面那几步要等她睡下再继续，
                # 不能因为还没真躺下就把它们丢掉。
                remaining = [
                    {
                        "action": str(getattr(item, "type", "") or ""),
                        "target_node": str(getattr(item, "target_node", "") or ""),
                        "target": str(getattr(item, "target", "") or ""),
                        "duration": int(getattr(item, "duration", 0) or 0),
                        "content": str(getattr(item, "content", "") or ""),
                        "intent": str(getattr(item, "intent", "") or ""),
                        "messages": list(getattr(item, "messages", []) or []),
                        "params": dict(getattr(item, "params", {}) or {}),
                    }
                    for item in rest
                ]
                state.current_plan = create_plan(
                    steps=remaining,
                    world_time=state.world_time,
                    valid_for=self.world.limits.plan_valid_duration,
                    reason="日程后续步骤",
                    source="schedule",
                )
            return
        await self._execute_actions(
            state,
            self.node(state.node_id),
            outcome,
            [action],
            depth=depth,
            autonomous=True,
            from_schedule=True,
            # 地点限制由日程的「自动先走过去」开关决定：没开就是硬条件，
            # 到了别处这一步就跳过，而不是悄悄替她走一趟。
            allow_remote_travel=False,
        )
    if chain and not skipped:
        # 整条日程顺顺利利跑完：心情上给一点正反馈
        self.dynamics.apply_event(state, "schedule_done", now=self._now())


def _chat_rows_for(
    self: ActionAgentSubsystem, state: WorldState, session_id: str, *, only_here: bool = False
) -> list[dict[str, Any]]:
    """``chat_window`` 取回来的那一段，按需要去掉"别处"的行。

    ``only_here``：只留 ``session_id`` 自己的记录（看图接话用；见
    :meth:`_generate_text_actions` 的说明）。
    """

    rows = self.chat_window(state, session_id)
    if not only_here:
        return rows
    return [
        row for row in rows if self._chat_origin(row, state) == str(session_id or "")
    ]


async def _generate_text_actions(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    instruction: str,
    *,
    session_id: str = "",
    autonomy: bool = False,
    only_here: bool = False,
) -> list[str]:
    """用 LLM 生成要说的话（say / share 没有现成文案时）。

    ``session_id``：这句话准备说给哪个会话听。**必须带上**——提示词里
    「你能说话的地方」和"这里是哪儿"都按它算；不带的话她会以为只有脚下这一处
    能说话，跨会话的承诺（"我去群里说一声"）就落不了地。

    ``autonomy``：这句话是"她自己想说的"（不是接别人的话、也不是某个动作的台词）。
    只有这种场合才把「好奇心上来了，想去问问谁」带进来，接话和台词都别拐弯。

    ``only_here``：只看目标会话自己的记录，不把「你在别处同时听到的」带进来。
    看图接话用它（用户 m20487）：那一句必须落在**这张图**上，私聊/别的群刚聊的
    十几行是它最容易跑偏的来源。

    生成不出来时**一律返回空**（这一轮她保持安静）。以前这里会退到一句
    写死的通用短句——那句话跟谁的人设都不搭，说错话比不说伤害大得多。
    """

    if self.llm is None:
        return []
    if not self._llm_text_allowed(state):
        self._log("debug", "自主发言的 LLM 预算用完了，这一轮保持安静")
        return []
    persona_text = await self._persona_text(state.session_id)
    _cell, say_limit, style_text = self.style_for(state, state.session_id)
    current = str(session_id or state.session_id or "")
    system_prompt = self.prompts.build_autonomous_system_prompt(
        persona_text=persona_text,
        state=state,
        node=node,
        available_tools=self.available_tools(),
        engagement_hint=self.engagement.hint(state),
        max_messages=say_limit,
        # 这一轮是要说给 current（定向会话）听的：窗口也必须按它取，
        # 否则目标会话的话可能只落进"别处听到的"，本会话的上下文反而是代表会话的。
        recent_chat=self._chat_rows_for(
            state, current, only_here=only_here
        ),
        reasoning=True,
        style_block=style_text,
        profile_text=self.profile_block(state),
        extra_notes=[
            note for note in [self.extra_reminders(state, autonomy=autonomy)] if note
        ],
        **self._stable_prompt_kwargs(state, current_session=current),
        current_session=current,
        session_labels=self.session_labels(state),
        samples=self.voice_sample_lines(state, state.session_id),
        **await self.runtime_notes(
            state.session_id,
            situation=self._skill_situation(state),
            path="tick",
        ),
        # 用户 m21391：事件台词/看图说话也是每拍都在变的调用，处境搬进 user。
        runtime_in_user=True,
    )
    note = self.autonomous_prompt_note(state)
    prompt = (
        instruction
        + ("\n\n" + note if note else "")
        + "\n\n"
        + self.prompts.AUTONOMOUS_MANNERS
        + '\n只输出 JSON：{"actions":[{"type":"say","messages":["..."]}]}'
    )
    # 立刻取走（下面还有 await）：这一句要用的现场就是刚渲染出来的那一份
    scene_block = str(getattr(self.prompts, "last_runtime_block", "") or "")
    prompt = self._with_scene(prompt, scene_block)
    reply = await self._ask_llm(state.session_id, system_prompt, prompt)
    self._count_llm_text(state)
    if not reply:
        return []
    result = parse_action_payload(
        reply,
        available_actions={"say"},
        max_actions=1,
        max_messages=say_limit,
    )
    for item in result.actions:
        if item.type == "say" and item.messages:
            return item.messages
    cleaned = reply.strip()
    if not cleaned:
        return []
    if cleaned.lstrip().startswith("{"):
        # 模型又回了一段 JSON、但里面没有能说的话（例如 actions 是空的 = 她不想开口）：
        # **绝不能**把整段 JSON（连 reasoning 一起）当成台词发出去
        payload = extract_json_object(cleaned)
        spoken = speakable_messages(payload) if isinstance(payload, dict) else []
        if spoken:
            return spoken[:say_limit]
        self._log("debug", "主动发言这一轮模型给的是 JSON 且没有要说的话，按保持安静处理")
        return []
    return [cleaned]


def _duration_ticks(
    self: ActionAgentSubsystem, definition: ActionDef, action: PlannedAction, state: WorldState
) -> int:
    """把动作时长换算成 tick。

    - ``duration_mode=fixed``：用配置的固定秒数（大模型给的 duration 不生效）；
    - ``duration_mode=llm``：用大模型给的秒数，并夹在 duration_min~duration_max 之间
      （大模型没给就看她的 intent / 台词里有没有说多久，都没有才用下限——
      「小睡三小时」这种话写在 intent 里、duration 忘了填是最常见的写法）。
    """

    if definition.duration_mode == "llm":
        low = int(definition.duration_min or 60)
        high = int(definition.duration_max or max(low, int(definition.duration or low * 4)))
        if high < low:
            high = low
        seconds = int(action.duration or 0)
        if not seconds:
            for hint in (action.intent, *list(action.messages or [])):
                seconds = _guess_duration_seconds(hint)
                if seconds:
                    break
        seconds = seconds or low
        seconds = min(max(seconds, low), high)
    else:
        seconds = action.duration or definition.duration or 0
    return max(1, int(round(seconds / max(1.0, self.tick_seconds))))
