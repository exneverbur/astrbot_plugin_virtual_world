"""Prompt layer module: output_format."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from typing import Any, Callable, Sequence

from .. import serial_state
from ..memory import RecalledMemory
from ..models import NodeDef, WorldConfig, pronoun_for
from ..mood import day_mood_info, desire_text
from ..extensions import JsonField, normalize_json_field
from ..state import (
    ANNOTATION_KEEP_CHARS,
    FORWARD_SUMMARY_MARK,
    INTENTION_TERMINAL_STATES,
    THOUGHT_KEEP_CHARS,
    WorldState,
    chat_core_text,
    chat_item_is_fresh,
    group_chat_items,
    split_annotation,
    take_last_chat_groups,
)
from ..pathfinding import travel_cost
from ..tool_policy import allowed_tools
from ..agent_tasks import AGENT_TASK_ACTION_ID
from ..meme_store import (
    COLLECT_ACTION_ID,
    COLLECT_BATCH_ACTION_ID,
    SEARCH_ACTION_ID,
    SEND_ACTION_ID,
)

from ._base import PromptLayerComponent, _prompt_builder_cls, ANSWERED_CHAT_MAX, CAPABILITY_INDEX_AGENT_HEADING, CAPABILITY_INDEX_HEADING, CAPABILITY_INDEX_MAX_CHARS, CAPABILITY_INDEX_MAX_CONSTRAINTS, CAPABILITY_INDEX_TRUNCATED_NOTE, CHATTY_EVENT_ACTIONS, CHAT_LINE_CHARS, CHAT_THOUGHT_PREFIX, CHAT_THOUGHT_RULE, CONSTRAINT_MERGE_MIN_HITS, CapabilityIndex, ECHO_MIN_COUNT, ECHO_MIN_SENDERS, ECHO_TEXT_CHARS, ECHO_WINDOW_SECONDS, ELSEWHERE_CHAT_MAX, FORWARD_LINE_CHARS, GROUP_NORMS_DEFAULT, INSPECT_CAPABILITY_ACTION_ID, MEME_DESC_CHARS, MINE_LINE_CHARS, NEWLINE, NOTABLE_EVENT_KINDS, NO_MEMORY_TEXT, PERIOD_RANGES, REPLY_BATCH_LINE_CHARS, UNLIMITED_BUDGET, WEEKDAY_NAMES, _CAPTION_BLIND_MARKERS, _CONSTRAINT_BUCKETS, _PARAM_KEY_WORDS, _REASONING_LABELS, _REASONING_ORDER, _SENTENCE_TAILS, _TOOL_CATEGORY_ORDER, _TOOL_CATEGORY_WORDS, _addressing_hint, _addressing_labels, _affect_hint, _constraint_bucket, _duration_text, _dwell_text, _echo_key, _field, _fingerprint, _is_image_echo_row, _mentions_me, _one_line, _router_hint, _row_has_pictures, _short, _tool_category, _valence_hint, approx_tokens, clip_line, clock_line, clock_text, collapse_echo_chains, image_captions_of, lean_prompt, merge_repeated_constraints, period_of, prompt_section_index, readable_caption, render_capability_index, render_grouped_capability_index


class OutputFormatLayer(PromptLayerComponent):
    """Prompt builder layer for output_format."""

    def render_json_fields(self, fields: Any) -> str:
        """扩展声明的字段 → 拼进「输出格式」的那几行。

        和主插件自己那几个字段一个写法，也**同样是静态文本**：声明什么样就写成什么样，
        不掺任何随时间变化的内容，所以加了字段也能继续吃前缀缓存。
        声明认不出来（名字不合规 / 撞了主插件的键）就跳过——那是扩展写错了，不该影响提示词。
        """

        lines: list[str] = []
        seen: set[str] = set()
        for raw in tuple(fields or ()):
            field_item = normalize_json_field(raw)
            if field_item is None or field_item.name in seen:
                continue
            seen.add(field_item.name)
            lines.append(field_item.render())
        return "".join(lines)

    def _handiness_fields(self) -> str:
        """``reasoning`` 里那两行"手上有没有事"（用户 m01035 / 决定 D3）。

        ``meme`` / ``hands`` 不是必须做的事，而是**要表态**：想发就写清想要什么，
        不想就写 ``false``。放在 reasoning 而不是顶层，是因为 reasoning 是"动笔前的
        草稿"——先想再写，模型才会真的想一下；顶层字段会和 ``send_meme`` 动作变成两条路。

        只在对应能力开着时才出现（关着时提示词与"系统没这套东西"逐字节一致）；
        两行都是静态文本，不随时间变化，不影响前缀缓存。
        """

        lines: list[str] = []
        if bool(getattr(self.world.meme, "enabled", False)):
            lines.append(
                '  "meme": "这一轮想不想给她配一张表情包：想就写清想发什么样的'
                '（10 字以内，例如「得意又欠揍」）；不想就写 false",\n'
            )
        if bool(getattr(self.world.agent, "enabled", False)):
            lines.append(
                '  "hands": "这一轮要不要动手办件事（查资料、写文件、跑代码、改世界等；'
                '想委托时可以借助 SOLIS，这里只写 15 字内简述，真正执行务必在下方 actions 加 agent_task）；不用就写 false",\n'
            )
        return "".join(lines)

    def legacy_reply_schema(self) -> bool:
        """回话轮的 JSON 是不是「精简版」（用户 2026-10-26）。

        ``True``（默认）＝提示词里只要求 ``request``：顶层 ``share``、顶层 ``intent``、
        ``reasoning.check``、``tease``、``topic`` 这五个字段的**字段行与说明段逐字不出现**，
        同样的世界配置渲染出来的格式约束从 8065 字回到 6494 字左右——少填五个格子，
        她更像在说话、不像在填表。

        ``False``＝换回 2026-10-26 那版完整 schema。

        只管**写不写**：解析层（``core/json_actions.py``）照旧认这些键，旧输出带着它们
        照样解析、不报警；引擎传进来的 ``tease=`` / ``topic=`` 形参也照旧收着
        （调用方不用改），只是不再落成文本。
        """

        return bool(getattr(getattr(self.world, "reply_schema", None), "legacy", True))

    def cold_accounting_enabled(self) -> bool:
        """是否启用热冷路径记账拆分（v3.1.0）：热路径保留 intent 与核心动作，事后记账走冷路径。"""

        cfg = getattr(self.world, "cold_accounting", None)
        return bool(getattr(cfg, "enabled", True)) if cfg is not None else False

    def format_layer(
        self,
        *,
        max_messages: int = 3,
        reasoning: bool = True,
        mode: str = "actions",
        multi_session: bool = False,
        wants_touch: bool = False,
        json_fields: Any = (),
        answering: bool = False,
        tease: bool = False,
        topic: bool = False,
        cold_split: bool | None = None,
    ) -> str:
        """输出格式约束。

        整段不依赖当前地点与状态，所以可以放在提示词前部当固定前缀用。
        能写哪些 type 由「当前场景」那一层给，这里只讲结构和字段规则。

        ``wants_touch``：有没有扩展声明要"他这一轮碰了她哪儿"。
        **没人要这一项时整段提示词跟以前一模一样**（多写一个字段等于白花钱）。

        ``answering``：这一轮是**在回别人的话**（而不是她自己起意做事）时才加
        ``response`` / ``response_reason`` 两个字段与那几条规矩：她可以在"确实没什么可接、
        不接也说得过去、也没兴趣插一句"的时候写 ``response: false``，这一轮不开口
        （``say`` 里的话不发出去，别的动作照常执行），并留下原因。
        自主轮次（她自己决定说什么）不传，那一段逐字不变、前缀缓存照旧。

        ``json_fields``：扩展自己声明的字段（``ExtensionSpec.json_fields``）。
        它们也拼在这一段里——**全是静态文本**（不随时间/地点/心情变化），
        所以加了字段也不会每一轮都变、不会砸掉前缀缓存。

        ``tease``：这一轮要不要给她「损对方一句」的开关（表达变奏，用户 m00001 的 C）。
        只有回话轮次 + 变奏总开关开着时才带 ``tease`` 字段与那两句话——**关着时
        这一段与以前逐字节相同**，旧存档、旧提示词缓存都不受影响。要不要真的损由
        模型自己写，规则层只负责"能不能"（见 ``core/response_variation.py``）。

        ``topic``：这一轮要不要给她「把话拐到自己的事上」的开关（T12 Step 3 / E2）。
        只有闲聊/分享/安慰的回合、且她自己手头真有事可提、且没过冷却/上限时才带
        ``topic`` 字段与那几句话——**不传 / False 时这一段与以前逐字节相同**。
        拐不拐、拐到哪一条由模型自己写，规则层只负责"能不能"
        （见 ``core/topic_steer.py``）。

        ``reply_schema.legacy``（用户 2026-10-26）管的是**要不要那五个新字段**：
        ``True``（默认）时顶层 ``share`` / 顶层 ``intent`` / ``reasoning.check`` /
        ``tease`` / ``topic`` 的字段行与说明段一起不出现，即便调用方把 ``tease``、
        ``topic`` 传成 ``True``；``False`` 就恢复完整 schema。见
        :meth:`legacy_reply_schema`。
        """

        legacy = self.legacy_reply_schema()
        use_cold_split = (
            self.cold_accounting_enabled()
            if cold_split is None
            else bool(cold_split)
        )
        cold_split = bool(answering and use_cold_split)

        reasoning_block = ""
        # 计划模式只解析 plan，没有 reasoning/memory，就别在提示里写这两段
        if reasoning and mode != "plan":
            reasoning_block = (
                "你的输出必须是 JSON：**第一个字符就是 `{`**，**reasoning 是第一个键、写在 actions 前面**，"
                "前面不要有任何解释、寒暄、Markdown 或代码块标记。\n\n"
                "{\n"
                '  "reasoning": {\n'
                '    "env": "你现在在哪、周围什么样（15 字以内）",\n'
                '    "state": "你此刻的状态如何（15 字以内）",\n'
                '    "mood": "你此刻的心情（8 字以内）",\n'
                '    "who": "读完上面的对话，你在跟谁说话、他在要什么（20 字以内）",\n'
                '    "inner": "用第一人称写下你此刻心里冒出的一两句（30 字以内，心里话，不是台词）",\n'
                + (
                    # 完整 schema：intent 后面还跟着 check，所以要带逗号；
                    # 精简 schema：intent 是 reasoning 的最后一个键，不能带逗号（合法 JSON）。
                    '    "intent": "你打算怎么回应（20 字以内）",\n'
                    if not legacy
                    else ""
                )
                + (
                    '    "check": "怎么算这一轮做成了（20 字以内，写能被眼睛核对的结果，'
                    '不写心里感受，例如「他说了地址」「我把图发了」）"\n'
                    if not legacy
                    else '    "intent": "你打算怎么回应（20 字以内）"\n'
                )
                + "  },\n"
                + (
                    '  "memory": "这一轮你自己会记住的一句话（20 字以内，以你的视角）",\n'
                    '  "sensitivity": "那句 memory 能跟谁说：normal | person | private | locked",\n'
                    '  "persons": ["上面那句 memory 涉及的人（写 id 或昵称；只有 sensitivity 是 '
                    'person 时才需要填，私事不涉及别人就留空数组）"],\n'
                    '  "chat_note": "刚才你们在聊什么（20 字以内，只在这条消息带群聊背景时才写）",\n'
                    '  "open_topic": "他还没说完、你之后能接着问的事（20 字以内，写具体日期；没有留空）",\n'
                    if not cold_split
                    else ""
                )
                + (
                    '  "share": "这一轮你听到、或者想到的一件以后能当谈资的事'
                    '（40 字以内，写清了谁做了什么/结果，例如「阿岚家的猫把花盆打翻了」；'
                    '没有就留空字符串）",\n'
                    if not legacy
                    else ""
                )
                + (
                    '  "heart_knot": "你心里搁着的一件事（20 字以内；没有就留空）",\n'
                    '  "grudge": "他做了什么让你现在还气着（20 字以内；没有留空）",\n'
                    '  "forgive": false,\n'
                    '  "own_topic": "你自己打算做、或者答应过别人的一件事（20 字以内，'
                    '写清对谁；没有就留空）",\n'
                    '  "own_topic_done": false,\n'
                    if not cold_split
                    else ""
                )
                + (
                    '  "intent": "**顶层**这个 intent（不是 reasoning 里那个）：你自己**真的打算去做**的'
                    '一件事，40 字以内；闲聊、客套、只是随口想想就留空——别为了填而编",\n'
                    if not legacy
                    else ""
                )
                + '  "tone": "对方这一轮对你是什么口吻：'
                'praise | hug | comfort | attack | refuse | normal",\n'
                '  "addressing": "这句是在跟谁说话：me（对你说）| others（在跟别人说）| '
                'unclear（看不出来）",\n'
                + (
                    '  "touch": [他这一轮碰到你身上哪些地方，写名词就行'
                    "（例如 腰、耳后、手）；他没碰到你、或者只是你单方面在做动作，"
                    "就留空数组]\n"
                    if wants_touch
                    else ""
                )
                + self._handiness_fields()
                + self.render_json_fields(json_fields)
                + '  "valence_delta": 0,\n'
                + (
                    '  "affinity_delta": 0.1,\n'
                    if (not cold_split and bool(getattr(self.world.profile, "enabled", True)))
                    else ""
                )
                + (
                    '  "response": true,\n'
                    '  "response_reason": "不接这一轮时写一句为什么（15 字以内）；'
                    '照常回话就留空",\n'
                    '  "expects_reply": true,\n'
                    if answering
                    else ""
                )
                + (
                    '  "tease": {"on": false, "style": "", "target": ""},\n'
                    if answering and tease and not legacy
                    else ""
                )
                + (
                    '  "topic": {"move": "follow", "own": ""},\n'
                    if topic and not legacy
                    else ""
                )
                + '  "topic_proposal": null,\n'
                + '  "used_topic_ids": [],\n'
                + '  "communicative_act": "",\n'
                + '  "request": {"kind": "task | chat | help | urgent | affection | none", "expect": ""},\n'
                + '  "actions": [ ... ]\n'
                "}\n\n"
                "关于 reasoning：\n"
                "- 它是你动笔前的草稿，**永远不会发到群里**，也不计入动作数量；\n"
                "- 必须先写、写短、写具体（要引用你上面看到的环境/状态/对话），不要写空话；\n"
                "- inner 是纯粹的心理活动（第一人称、可以嘴硬、可以不讲道理），别写成旁白、别复述动作；\n"
                "- 严禁把 reasoning 的内容原样搬进 say。\n\n"
                "关于 request（他这句话要什么）：\n"
                "- kind 只有六个值：task 让我办事｜chat 闲聊｜help 求助｜urgent 急事｜affection 要安慰｜none 其它。\n"
                "- 要说实话：对方确实在求你、或者事情很急，就必须写 help 或 urgent，不许写成 none。\n"
                "- expect 写你打算怎么接，一句话就够。\n\n"
                "关于谈资：没有新的具体经历就保持 topic_proposal 为 null（记忆不自动成为谈资）。"
                "有新事实时最多一个提案，source_event_ids 只能用本轮列出的白名单；""实际用了候选才填 used_topic_ids，communicative_act 不能提升权限。""候选不要求你开口或换话题。\n\n"
                + (
                    "关于 share（以后能当谈资的一件事）：\n"
                    "- 只写**这一轮真的听到/自己真的想到**的一件具体的事，40 字以内，"
                    "一句话里要有人做了什么事、有什么结果；\n"
                    "- 每轮最多一条：没有就写空字符串，别为了留素材硬编；\n"
                    "- 别写成旁白或第三人称汇报（「她说她……」），用你听到的原样记；\n"
                    "- 别人的私事、你自己都拿不准的事，宁可不记——记下来的是以后要往外说的素材。\n\n"
                    if not legacy
                    else ""
                )
                + (
                    "关于 expects_reply（这句发出去之后你会不会等他回）：\n"
                    "- 问了他话、约了答复、让他做决定、明显还等他一句 = true；\n"
                    "- 陈述、自言自语、告别、说完了这事就算过 = false；\n"
                    "- 它不是「他必须回」，而是「没回的话，过几分钟会再问一句」——"
                    "这是例外，不是常态：说完这件事就算过去了，拿不准就写 false；\n"
                    "- 写了 false 就别指望之后有人来追这一句。\n\n"
                    if answering
                    else ""
                )
                + (
                    "关于 memory：\n"
                    "- 一句话总结这次对话，会并进你在这个地方的记忆；纯寒暄、复读给空字符串。\n"
                    "- **记事实必须写绝对日期**（如 2026-10-28），不许写『明天/昨天/下周』——第二天再读就成了假的。\n"
                    "- 它不是回复，不会发到群里。\n\n"
                    "关于 sensitivity / persons（那句 memory 的**传播范围**）：\n"
                    "- normal=大家眼前的事；person=只跟某人有关的私事（persons 写 id 或昵称）；private=你自己的私事或私聊里说的话；locked=明确不许往外提。\n"
                    "- **只能往严里写**：拿不准就 private；「他跟你说的」「只有你们俩知道的」一律不要给 normal。\n\n"
                    "关于 chat_note：\n"
                    "- 它是给下一轮的**话题背景**：一句话说清「刚才这段在聊什么」；\n"
                    "- 下一轮你会看到它，并且**已经回应过的内容不会再重复出现**，"
                    "所以写清楚才不会重复回应老话题；\n"
                    "- 没有群聊背景、或者纯寒暄时留空。\n\n"
                    "关于 open_topic：\n"
                    "- 它记的是**对方还没说完的事**（他说明天要去体检、他在纠结要不要换工作、"
                    "他说等结果出来再说）——留着以后自然地接一句；\n"
                    "- **时间写成具体日期**（「9 月 29 号要去体检」），别写「明天」「下周」——"
                    "隔两天再看就不知道是哪天了，你会去问一件早就过完的事；\n"
                    "- 只写**别人**的事，不写你自己的动作或安排（那些有事件和日程管）；\n"
                    "- 说完就有结果的小事不用记（「他问现在几点」这种）；\n"
                    "- 没有就留空字符串，**大多数轮次都应该是空的**。\n\n"
                    "关于 heart_knot：\n"
                    "- 它记的是**你自己心里搁着的一件事**（他上次那句话让你到现在还别扭、"
                    "你有点在意他刚才那个反应、你还在想白天那件事）——不推进、不用解决，"
                    "先挂着，之后你说话时会自然带出来；\n"
                    "- 它**只会在跟这个人说话的时候**想起来，所以直接用「他」写就行；\n"
                    "- 只写**一遍就够**：已经挂着的那件事，不要每轮重复写；\n"
                    "- 一句话、第一人称，别写成决心或计划；\n"
                    "- 大多数轮次都该留空，**一次对话里最多冒出来一两件**。\n\n"
                    "关于 grudge / forgive：\n"
                    "- grudge 是**他在你这儿记的一笔账**：他答应的事又没做、放你鸽子、"
                    "当众让你下不来台、骗了你——写清是哪件事，20 字以内；\n"
                    "- 记了账你就会**对他冷一档**，而且只在跟他说话时提，所以**门槛要高**："
                    "他只是说了句你不爱听的、或者你不确定他是不是故意的，就**不要记**；\n"
                    "- 一天最多记一笔，同一件事不要重复写；\n"
                    "- 他**道歉了 / 补上了 / 解释清楚了** → `forgive` 写 true，那笔账就划掉；\n"
                    "- 大多数轮次这两个字段都该是空的 / false。\n\n"
                    "关于 own_topic / own_topic_done：\n"
                    "- own_topic 记的是**你自己**的事：你答应过别人的（答应给他看照片）、"
                    "你自己想做的（想做顿饭）——写清对谁，20 字以内；\n"
                    "- 只写**没做完**的；做完的那一刻用 `own_topic_done: true` 划掉它；\n"
                    "- 别人的事用 open_topic，**别写在这儿**；\n"
                    "- 同时最多留两件，没有就留空。\n\n"
                    if not cold_split
                    else ""
                )
                + (
                    "关于 intent（顶层的那个，不是 reasoning.intent）：\n"
                    "- 只有**你真的打算去做**某件事时才写：一句话，40 字以内，写清做什么；\n"
                    "- 只是应一声、客套、或者随口想想 → 留空字符串；\n"
                    "- **不要为了填而编**：写下来就等于你给自己立了一条打算，之后要真去做。\n\n"
                    if not legacy
                    else ""
                )
                + "关于 tone：\n"
                "- 它记的是**对方这一轮对你是什么口吻**，六选一：\n"
                "  praise＝夸你、认真接你的话；hug＝哄你、撒娇、亲昵的小动作；\n"
                "  comfort＝他在安慰你、接住了你刚才说的难受（只有你真露出情绪时才算，"
                "随手一句「我懂你」不算）；\n"
                "  attack＝怼你、阴阳怪气、拿你开玩笑；\n"
                "  refuse＝他**明确叫停 / 拒绝**——「停下」「别这样」「不要」「我不想要」"
                "「今天不想」，或者你刚伸手就被他挡回来；\n"
                "  normal＝普通聊天。\n"
                "- refuse 只记**明说的那种**：他说了不要就是不要，别当成欲拒还迎；"
                "这一条会让她接下来一段时间收着手，所以判错代价比漏判大。\n"
                "- 看**真实意思**，不要被字面骗：「你可真行啊」是 attack 不是 praise；\n"
                "  「大肥鱼」这种熟人式的逗你是 attack；单纯问事情就是 normal。\n"
                "- 拿不准就写 normal。\n\n"
                "关于 addressing：\n"
                "- 它记的是**这一句到底在跟谁说话**，三选一：\n"
                "  me＝在跟你说（点了你、回你、叫你的名字）；others＝在跟别人说"
                "（@ 的是别人、或者接着别人的话往下说）；unclear＝真看不出来。\n"
                "- 群聊里别人之间说话时，句子里的「你」指的是**另一个人**——"
                "这时候写 others，别揽到自己身上；\n"
                "- 拿不准就写 unclear，不要为了讨好写成 me。\n\n"
                "关于 valence_delta：\n"
                "- 它是**这次互动把你的心情推了多少**，取 -1 ~ 1，**默认 0**——"
                "绝大多数轮次本来就该是 0，不写这一项也等于 0；\n"
                "- 刻度按「这件事在你这一天里算不算大事」来估：\n"
                "  0：没什么感觉（普通闲聊、日常打趣、被顺口夸一句）——**日常聊天基本都在这**；\n"
                "  ±0.2：接下来几个小时都还会想着它；\n"
                "  ±0.5：这一天的基调被它改写了；\n"
                "  ±1：能记一辈子的事（极罕见，日常对话里永远不该出现）。\n"
                "- 被认真接话、被夸、聊得开心，最多写到 +0.1 ~ +0.2：那是「听着舒服」，"
                "不是「心情被改写」；\n"
                "- 一直被哄、连着被夸、连着被逗时写 0——连着来的同一件事不稀奇了；\n"
                "- 被冷落、被怼、说了半天没人理才值得往负的方向写；\n"
                "- 它衡量的是**你的感受**，不是对方的语气；一句话很冲但你其实不在意，就写 0。\n\n"
                + (
                    "关于 affinity_delta：\n"
                    "- 它是**这一轮你对他的好感变没变**（跟上面那条「你的心情」是两回事），取 -1 ~ 1；\n"
                    "  被认真对待、被夸、被陪着聊、他记住了你说过的事 → +0.1 ~ +0.4；\n"
                    "  被冷落、被怼、被反复冒犯 → -0.1 ~ -0.4；\n"
                    "  普普通通的闲聊写 0 或者不写这一项——**这一项不是「聊得越多涨得越快」**；\n"
                    "- 只有这一轮真的让你更近/更远时才写；系统还会按每轮上限和每天额度再削一次。\n\n"
                    if (not cold_split and bool(getattr(self.world.profile, "enabled", True)))
                    else ""
                )
                + (
                    "关于 tease（这一轮要不要损对方一句）：\n"
                    "- on 写 true 只表示你**愿意**这一轮顺手损他一句，不是必须；style 从四个里挑一个："
                    "playful_tease＝玩笑打趣｜dry_irony＝冷幽默｜mock_formal＝夸张正经｜"
                    "understatement＝轻描淡写，target 写清损的是他哪句话 / 哪个点；\n"
                    "- 不想损、或者这一轮气氛不适合，就写 on=false（或者干脆不写这个字段）；\n"
                    "- **损只改说法，不改内容**：事实、承诺、已经做过的事照样按上面的硬约束来，"
                    "为了一句玩笑把事说错，比不损更糟。\n\n"
                    if answering and tease and not legacy
                    else ""
                )
                + (
                    "关于 topic（这一轮的话往哪儿走）：\n"
                    "- move 写 follow＝接着他说的事往下说（默认，不写这个字段也是它）；"
                    "own＝把话拐到你自己的一件具体的事上（从下面给出的那几条里挑一条，"
                    "原样写进 own）；probe＝多问一句细节；switch＝这轮不想接，轻巧地换个话题；\n"
                    "- **拐走只有这一轮允许**：求助、急事、正经的事、你手头本来就有没办成的事，"
                    "都先办正事，别拐；\n"
                    "- 拐走之后你**欠这件事一个下文**：后面几轮要真的接着说下去，"
                    "或者干脆放下——提一句就没下文，比不提更敷衍；\n"
                    "- 不拐就写 move: follow（或者干脆不写这个字段）。\n\n"
                    if topic and not legacy
                    else ""
                )
            )
        if mode == "plan":
            body = (
                "这一轮要输出的是计划，格式如下：\n\n"
                "{\n"
                '  "plan": [\n'
                '    { "action": "walk_to", "target_node": "window" },\n'
                '    { "action": "say", "intent": "顺口说一句风大", "send_to": "群 1001" },\n'
                '    { "action": "stare", "duration": 600 },\n'
                '    { "action": "think", "content": "内心活动" }\n'
                "  ],\n"
                '  "valid_until": 1800,\n'
                '  "reason": "为什么这样安排",\n'
                '  "send_to": "整串话默认说给谁；每一步也可以各自写"\n'
                "}\n\n"
                "字段说明：\n"
                "- plan：按先后顺序排的步骤，每步的 action 是动作 id，"
                "需要去哪就写 target_node，持续动作写 duration（秒）；"
                "标着「时长由你定」的动作要按它给的范围写 duration。\n"
                "- say / share **不写台词**：这一步真轮到的时候，系统会单独问你这一句"
                "要说什么（那时再想，比事先编好更自然）。想给那句话一个方向，就写 intent"
                "（一句话：这一步到底想干什么）\n"
                "- valid_until：这份计划大约管多少秒。\n"
                "- reason：一句话说明为什么这样安排。\n"
                "- send_to：这句话说给哪个会话听（见「你能说话的地方」）。"
                "**凡是别人看得见的动作（说话 / 分享 / 发图这类）都必须写**；"
                "只想自己待着（发呆 / 睡觉 / 想事情）就不用写。\n\n"
                "规则：\n"
                "1. action 只能用当前场景里列出的动作 id（写别的会被丢掉）。\n"
                "2. 想做只有别处能做的事，就把 walk_to 写成计划的第一步。\n"
                + (
                    "3. 你在几个地方都能说话，只是地方不同（见「你能说话的地方」）："
                    "想找谁就发给谁，不用只发给自己；回别人的话由系统按被问的地方处理。\n"
                    "4. send_to 可以写在每一步里：一句话要去两个地方（例如当众敷衍一句、"
                    "转头跟人单独吐槽一句），就写成两条 say，各自带 send_to，例如\n"
                    '   {"action":"say","intent":"当众敷衍一句","send_to":"群 1001"}、\n'
                    '   {"action":"say","intent":"私下吐槽一句","send_to":"私聊 2692047521"}。\n'
                    "5. **你在话里答应了「我去群里说他」这类承诺，就必须把对应动作排进 plan、"
                    "并写上 send_to**——只答应不动等于没做，也没人会替你转达。\n"
                    if multi_session
                    else "3. 想找谁就发给谁，别把不想公开的话说给所有人听。\n"
                )
                + "6. 不要输出解释、Markdown 或代码块，只输出 JSON。"
            )
            return reasoning_block + body
        return (
            reasoning_block
            + "actions 是你要执行的动作列表，格式如下：\n\n"
            "{\n"
            '  "actions": [\n'
            '    { "type": "say", "messages": ["消息1", "消息2"] },\n'
            '    { "type": "walk_to", "target_node": "window" },\n'
            '    { "type": "think", "content": "内心活动" },\n'
            '    { "type": "search_web", "intent": "查一下今天有什么科技新闻",\n'
            '      "queries": ["今日科技新闻", "AI 行业 最新进展"] }\n'
            "  ],\n"
            '  "cancel": "只有对方明确要求你停下 / 别做了 / 改主意时才写，写了就会立刻生效：'
            'now = 立刻停手并放弃剩下的安排，queue = 手上这件做完但不要再按原计划走；'
            '其它情况这一项不要出现",\n'
            '  "plan_mode": "queue | interrupt | replace（不写就是 queue）"\n'
            + (
                '  ,"send_to": "只想单独跟某人说的一句时写这里；不写就在他现在说话的地方答"\n'
                if multi_session
                else ""
            )
            + "}\n\n"
            + "字段说明：\n"
            + (
                "- response：这一轮你要不要开口。默认 true（照常回）。\n"
                "  只有**你确实没什么可接、不接也说得过去**的时候，才写 "
                '\'"response": false\'；\n'
                "  写了 false 这一轮就**不开口**：say 里的话不会发出去，"
                "别的动作（think、去哪儿、做什么）照常执行，\n"
                "  并且**必须**写 response_reason 说清为什么不接——它只记进日志，不会发到群里。\n"
                "  可以写 false：他这句只是感慨、附和或自言自语；话题已经聊完、"
                "你上一句已经答完了；\n"
                "  群里大家在互相说话、没点到你，而你又**没兴趣插一句**"
                "（没点到你本来是可以插话的，想插就照常接）。\n"
                "  别写 false：他直接问你或 @ 你；私聊里他还在等你的回答；"
                "他请你帮忙、说到要紧或危险的事；\n"
                "  你刚答应过他什么；他明确叫了你的名字。拿不准就写 true。\n"
                if answering
                else ""
            )
            # 缓存前缀稳定性（审计 #1）：不在此处写死随心情格子变化的 {max_messages}，
            # 实际条数上限已在 user 侧「表达方式」中动态给出，解析层仍按 say_limit 截断。
            + "- say：只填 messages，是发到群聊的文本（条数上限见本轮「表达方式」说明，别超）。\n"
            "  有人逗你、撒娇、开玩笑时**要接梗**：回敬一句、嘴上嫌弃手上配合、"
            "顺手做个小动作都行。\n"
            "  别像客服一样只把问题答完就完事——那样看着很呆，也不像你自己。\n"
            "  messages 是直接发到群聊的最终文本，简短自然，不要写「（动作）」以外的解释。\n"
            "  话要像在群里随口讲的：一句到两句、不超过 60 字，别写成旁白或流水账。\n"
            "  delay 是隔几秒再发下一条（0~10 秒），分条发才像真人。\n"
            "  在群里开口时，至少有一句要让群里听懂**发生了什么**（别只写「有人吗」这种空话）。\n"
            + (
                "  别人看得见的话都要写 send_to（说给哪个会话听，见「你能说话的地方」），"
                "不写就当你在他现在说话的地方答。\n"
                if multi_session
                else ""
            )
            + "- 针对某个人的动作：只填 target，值是群友 ID"
            + (
                "。target 只说明「对象是谁」，这句话说给哪个会话听仍然看 send_to——"
                "想让亲亲、戳一戳这类动作的话只说给别处的某个人听，就自己补一个 send_to"
                if multi_session
                else ""
            )
            + "。\n"
            "- walk_to：只填 target_node（地点 ID）或 target（群友 ID）。去别处做事就写两步：\n"
            '  [{"type":"walk_to","target_node":"study"},{"type":"search_web","intent":"查今天的新闻"}]。\n'
            "- think：只填 content，是内心活动。它不是回复，不会发到群里。\n"
            "- duration：标着「时长由你定」的动作必须写它，单位是秒"
            "（7200 = 2 小时）——想做多久就写多久，但要在那个动作标注的范围里。\n"
            "- 工具型动作：只填 intent，用一句自然语言说清你想做什么；"
            "不要自己编参数，系统会按工具定义自动补全。\n\n"
            "- 标着「联网检索型」的动作：intent 写清查什么就够了；多角度可加 queries（最多 3 条），可选 search_depth（quick/standard/deep）与 read_pages，不能超过动作配的上限。查完把结果整理给你；**同一轮别重复查同一件事**，没查到就直说没查到。\n\n"
            "规则：\n"
            "1. type 只能用「当前场景」那一层列出的动作——**包括那里标着「别处才能做的动作」的那批**\n"
            "   （先写一步 walk_to 去那个地点，紧接着写它，系统会带你过去再做）；写别的会被丢弃。\n"
            "   actions 是数组，每个元素是一个动作对象；不要把要说的话直接写成 actions 的字符串，\n"
            "   也不要把单个动作写成对象（想说一句就用 {\"type\":\"say\",\"messages\":[\"…\"]}）。\n"
            "2. 工具型动作必须填 intent（想做什么），不要填 params。\n"
            "3. 针对空间或自己的动作静默执行，不发消息。\n"
            "4. 你在 say 里答应了「我去群里说他 / 我私聊他说」这类事，"
            "就必须把那句话排进 actions 并写上 send_to——只答应不动等于没做。\n"
            "5. 标着「只有在这个地点才能做」的动作是这里的特色：人在的时候就顺手挑一件，"
            "但不要每次都做同一件，也别重复最近刚做过的。\n"
            "6. 这次行动如果指向某个具体的人（踢谁、私聊谁、给谁画画像），"
            "**必须把对方的 id 一起写进 intent**（例如「把 123456 这个刷屏的踢掉」），"
            "能填 target 的就顺手填上；只写昵称系统不一定认得。\n"
            "7. 随时能排下一步：plan_mode=queue（默认，排后面）| interrupt（立刻打断、放弃没做的步骤）| replace（手上做完但不按原步骤走）；对方说「别做了」照样写 cancel。\n"
            "8. 清单里没有的动作就是**现在做不了**（不在这个地方 / 今天的次数用完了 / 没配好工具）："
            "换个地方或者换一件事，或者直接说你做不了——别在话里答应做不到的事。\n"
            "9. 不要输出解释、Markdown 或代码块，只输出 JSON。"
            + (
                "\n10. response 只在「你确实不该接这句话」时才写 false："
                "写了这一轮就不开口（say 一律不发，别的动作照常做），"
                "同时必须写 response_reason。"
                "别拿它躲麻烦——对方在等你的回答时必须照常接；"
                "没点到你的时候想插话就照常插。"
                if answering
                else ""
            )
            # 立场连续性：上一轮松过口、这一轮又硬顶回去，在对方看来就是"突然变脸"。
            # 只加在回话轮：自主轮那段提示词一个字都不动（前缀缓存不能砸）。
            + (
                "\n11. 你上一轮已经答应过、让过步、许诺过的事，这一轮不许无缘无故反悔翻脸——"
                "上一句还「就偷偷碰一下下」，这一句就「想都别想」，对方只会觉得你在耍他。"
                "真要改口，就得在这句话里说清为什么（条件变了、刚才是嘴上应付、后来发生了什么），"
                "同一件事不许一轮一个说法。"
                if answering
                else ""
            )
            # "要动手的事"（2026-10-19 S9 验收）：她要给别人加一样以后一直有的本事时，
            # 只在话里答应、不写动作，用户看到的就是"说好了却没做"。动作清单里有
            # ``agent_task`` 时，这件事只有开工才算真的答应。
            + (
                "\n12. 你决定接下一件**只有动手才办得成**的事（给你加个功能、装个插件、"
                "把东西存下来以后能查、查清一件事再回话、或生成 SVG/网页/较长代码/文件）时，动作清单里如果有 agent_task，"
                "需要委托就写上它——**嘴上答应不算办成，也不要把大段代码或 SVG 源码直接塞进 say 气泡**。不想接也可以直接说。"
                if answering
                else ""
            )
            # 清单末尾那些"工具型"动作是真能用的本事（记事本、查资料、刚给她装上的东西）。
            # 2026-10-19 S9a 真机：她回了「我这就往空气里写一笔——空气说它记下了」，
            # 把能用的记事本当成空口客气话；提示词里那行明明写着。
            + (
                "\n13. 清单里带「工具型」的动作是**真能用的**（比如记事本、查资料，"
                "或者刚给她装上的新本事）。对方让你「记一下 / 查一下 / 删掉那条」时，"
                "就写那个动作（intent 说清要干什么），细节参数系统会补——"
                "别只在嘴上答应，也别说自己没这个本事。"
                if answering
                else ""
            )
            # 引用哪一条（用户 m09933 定的口径）：只认编号，不默认引用。
            # 以前还能抄几个字去匹配，那样「哈哈哈」这种会命中任何一句、引到别人头上。
            + (
                "\n14. 想在群里引用某一句，就在那条 say 里加一个 \"quote\""
                "（和 messages 并排，别套进 params），**只能写前面方括号里的编号**（[3] 就写 3）。"
                "不写就不引用——不会自动引用最新的那条；写了编号、这一批里没有那个号，这条也不引用。"
                "\n   想在群里直接 @ 某个人，可以在 say 里加 \"at\": [\"对方ID\"]"
                "（和 messages 并排，填聊天记录里名字后面括号里的号码）；"
                "普通闲聊别乱 @，只有点名回答问题、或多人同时说话需要点清对谁说时再用。"
                if answering
                else ""
            )
            # 2026-10-21 实机事故：她那边临场生成的事件里写着"对方伸手拿走遥控器换了频道"，
            # 她就冲着用户抱怨"球赛先别插进来"——用户根本没做过这件事。事件里的人是
            # 剧情里的角色，不是正在跟她聊天的人，这句必须说清楚。
            + (
                "\n15. 你自己这边发生的事（事件、剧情、路上看到的）就是你自己的经历，可以说；"
                "但**别把它说成对方做的**——正在跟你聊天的这个人没在那件事里。"
                "对方做过什么、说过什么，只依据聊天记录，不凭想象。"
                if answering
                else ""
            )
            # 用户 m11096 第 14 条：聊到她真在意的东西时，别只丢一句"我也喜欢"，
            # 要有一句"为什么"——一句就够，讲多了像在做人物介绍。
            + (
                "\n16. 话题正好落在你真在意的东西上（角色卡里的爱好、怕的、念念不忘的），"
                "除了表态，再多说一句它为什么戳中你——**一句话就够**，"
                "像顺口提一句自己的事，别展开成长篇，也别每轮都讲。"
                if answering
                else ""
            )
            # 用户 m14731：她几乎不发表情包（429 个动作里 0 次）。以前写 intent 只给候选、
            # 要她再挑一轮，等于「想发」也发不出去；现在执行侧会直接挑一张发，这里只管提醒。
            + (
                "\n17. 聊天里气氛到了（对方刚丢了个表情、你正在闹/撒娇/装死/得意），"
                "你手边要有合适的收藏就配一张：动作里直接写 send_meme，"
                "params.intent 说清想要什么感觉（不用编号，系统会挑一张合你意思的发出去）。"
                "一轮最多一张，不必每句都发；没有合适的就别硬塞。"
                if answering and bool(getattr(self.world.meme, "enabled", False))
                else ""
            )
        )

    @staticmethod
    def temp_closing_note() -> str:
        """临时会话的收尾提示（用户 m00001 需求 4）。

        她跟一个"刚认识的人"聊了一阵（到期了，或者这轮就是最后一轮），该收了：
        这一句说完就不聊了。只要求**自然地收尾**——顺口说一句要忙了 / 先不聊了；
        不解释系统、不写告别信、也不在收尾后继续追问。
        """

        return (
            "（这一轮聊到这儿就该收了：你待会儿有事要忙。回他的时候顺口带一句"
            "「得去忙了 / 先不聊了」这种话就行，**不用解释为什么**，也别写得像告别信。"
            "说完就收住——别再追问他、别约下次、别又说一句「等我忙完找你」。）"
        )

    @staticmethod
    def intention_layer(state: Any) -> str:
        """「# 你现在的打算」：只有她手头真有一件自己的事时才出现（最多 3 行）。

        T12 Step 1：她可以拿它当"先不照做"的理由，但这条只给她一个**具体的**东西去顶，
        不许退化成"我今天什么都不想干"的通用借口——所以正文只有那一句打算，
        外加一句"该放下的时候还是得放下"，没有多余的发挥空间。
        """

        intention = getattr(state, "intention", None)
        if not isinstance(intention, dict):
            return ""
        text = " ".join(str(intention.get("text") or "").split())
        if not text:
            return ""
        if str(intention.get("state") or "") in INTENTION_TERMINAL_STATES:
            # T12 Step 2：已经结账的打算（兑现 / 过期 / 放弃）不许再写进提示词。
            # 结算在下一拍才清空 state.intention，这一拍里它还躺着——照读就成了
            # "她手头正压着一件早就做完的事"，模型会拿它当新的借口。
            return ""
        if str(intention.get("kind") or "") == "promise":
            # 「等会儿」的待办（用户 m00001）：这是她自己答应下来的一件事，不是系统派活。
            # 所以用"她自己的记性"的口气写——写"你必须完成"就变成指令了，她只会当耳旁风。
            return (
                "# 你之前说等会儿要做的事\n"
                f"你之前说等会儿要做的事：{text[:60]}（还没做）\n"
                "（这是你自己答应过的。能顺手做就做；真做不了，就照实说一句，别又往后推。）"
            )
        return (
            "# 你现在的打算\n"
            f"你手上正压着一件自己的事：{text[:60]}\n"
            # [vw-eval-ABCD] D：原来是「他让你做什么，你可以先提一句这件」——把独白写成了
            # 合法动作；现在明确它是背景、不是话题，且不许当开场白／不办事的理由。
            "（这是你自己想完成的一件小事，做完了心里会轻松踏实一点；真没兴致也可以放下。"
            "聊天时它是背景，不是话题——他的话要先接住；只有他问你在忙什么、"
            "或这件事正好跟他那句接得上，才顺口提一句。"
            "别把它当开场白，也别拿它当不办事的理由。）"
        )

    @staticmethod
    def agency_pacing_layer(state: Any, world: Any = None) -> str:
        """事前自主节奏提示：仅在真忙或精力偏低时出现，让台词与行动同源一致，不再事后删动作。"""
        from .. import agency as agency_rules

        cur_act = getattr(state, "current_action", None)
        cur_plan = getattr(state, "current_plan", None)
        act_type = str(
            (cur_act.get("type") if isinstance(cur_act, dict) else getattr(cur_act, "type", ""))
            if cur_act
            else ""
        ).strip()
        cfg = None
        if act_type and world is not None:
            actions_map = getattr(world, "actions", None)
            if isinstance(actions_map, dict):
                cfg = actions_map.get(act_type)
            elif isinstance(actions_map, list):
                for item in actions_map:
                    if getattr(item, "id", None) == act_type or (isinstance(item, dict) and item.get("id") == act_type):
                        cfg = item
                        break
        busy, busy_label = agency_rules.is_action_genuinely_busy(cur_act, cur_plan, cfg)
        try:
            energy = float(getattr(state, "energy", 0.6))
        except (TypeError, ValueError):
            energy = 0.6
        low_energy = energy < agency_rules.AGENCY_LOW_ENERGY
        if not busy and not low_energy:
            return ""
        reasons: list[str] = []
        if busy and busy_label:
            reasons.append(f"手头正忙着「{busy_label}」")
        if low_energy:
            reasons.append("这会儿精力偏低")
        state_desc = "、".join(reasons)
        return (
            "# 你眼下的节奏\n"
            f"你眼下{state_desc}：如果对方让你办费时费神的差事，可以按你的性子自然商量等会儿再办、先反问确认、或只先做一部分；"
            "若决定等会儿再办就别在动作里立刻启动它，保持嘴上说的和实际行动一致。顺手就能办的小事（查资料、拍张照、简短答复等）照常直接办。"
        )

    @staticmethod
    def reminder_layer(mode: str = "actions", *, multi_session: bool = False) -> str:
        """最末尾的几句提醒。

        只留「动笔前最容易犯的错」这几条，条目自动编号。

        以前这里还写着「只输出一个 JSON 对象」「要写 reasoning 就先写 reasoning」——
        那两句在第 3 层「输出格式」和 JSON 字段说明里已经说过一遍，放在最末尾是纯重复；
        「这几句」式的指代也一律写清对象，不然读到最后根本不知道指的是哪批消息。
        """

        items: list[str] = []
        if mode == "plan":
            items.append("plan 里的 action 只能用当前场景列出的动作 id；")
            items.append("计划里要说话时，也别重复你最近说过的句子和句式；")
        else:
            items.append("不要重复你最近说过的话，也不要再用同样的开头和句式；")
        items.append(_prompt_builder_cls()._place_reminder(multi_session))
        # T12 Step 1：她可以"有自己的脾气"，但求助与急事没有商量余地。
        items.append(
            "他让你做事的时候，你可以先问一句、说等会儿，或者只做一部分；"
            "但求助和急事必须马上照做，不许推，也不许装作没看见。"
        )
        if multi_session:
            items.append(
                "你在话里答应了「我去群里说一声 / 我私聊他」这类事，"
                "就必须把那条 say 一起写进 actions 并写上 send_to——只答应不动等于没做。"
            )
        lines = ["# 最后确认"]
        lines.extend(f"{index}. {text}" for index, text in enumerate(items, start=1))
        return "\n".join(lines)

    @staticmethod
    def _place_reminder(multi_session: bool) -> str:
        """「能去哪儿说话」这一条：多会话和单会话写法不一样。

        以前的写法是「只能在你现在说话的地方说话」，在多会话下会直接把 send_to
        这条能力否掉——她在私聊里答应了"我去群里说"，然后就真的没去。
        """

        if multi_session:
            return (
                "「你能说话的地方」那份名单里的地方你都能去（换地方说就写 send_to）；"
                "名单外的（别人让你私聊一个不在名单里的人、加好友、去别处找你）去不了就别答应，"
                "用自己的口气说明白。"
            )
        return (
            "只能在你现在说话的地方说话：有人让你私聊他 / 加好友 / 去别处找你，"
            "你去不了就别答应，用自己的口气说明白。"
        )
