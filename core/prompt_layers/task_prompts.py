"""Prompt layer module: task_prompts."""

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

from ._base import PromptLayerComponent, _prompt_builder_cls, AGENT_PLAN_SYSTEM_PROMPT, ANSWERED_CHAT_MAX, CAPABILITY_INDEX_AGENT_HEADING, CAPABILITY_INDEX_HEADING, CAPABILITY_INDEX_MAX_CHARS, CAPABILITY_INDEX_MAX_CONSTRAINTS, CAPABILITY_INDEX_TRUNCATED_NOTE, CHATTY_EVENT_ACTIONS, CHAT_LINE_CHARS, CHAT_THOUGHT_PREFIX, CHAT_THOUGHT_RULE, CONSTRAINT_MERGE_MIN_HITS, CapabilityIndex, ECHO_MIN_COUNT, ECHO_MIN_SENDERS, ECHO_TEXT_CHARS, ECHO_WINDOW_SECONDS, ELSEWHERE_CHAT_MAX, FORWARD_LINE_CHARS, GROUP_NORMS_DEFAULT, INSPECT_CAPABILITY_ACTION_ID, MEME_DESC_CHARS, MINE_LINE_CHARS, NEWLINE, NOTABLE_EVENT_KINDS, NO_MEMORY_TEXT, PERIOD_RANGES, REPLY_BATCH_LINE_CHARS, UNLIMITED_BUDGET, WEEKDAY_NAMES, _CAPTION_BLIND_MARKERS, _CONSTRAINT_BUCKETS, _PARAM_KEY_WORDS, _REASONING_LABELS, _REASONING_ORDER, _SENTENCE_TAILS, _TOOL_CATEGORY_ORDER, _TOOL_CATEGORY_WORDS, _addressing_hint, _addressing_labels, _affect_hint, _constraint_bucket, _duration_text, _dwell_text, _echo_key, _field, _fingerprint, _is_image_echo_row, _mentions_me, _one_line, _router_hint, _row_has_pictures, _short, _tool_category, _valence_hint, approx_tokens, clip_line, clock_line, clock_text, collapse_echo_chains, image_captions_of, lean_prompt, merge_repeated_constraints, period_of, prompt_section_index, readable_caption, render_capability_index, render_grouped_capability_index


class TaskPromptsLayer(PromptLayerComponent):
    """Prompt builder layer for task_prompts."""

    @staticmethod
    def reply_batch_rows(
        entries: list[dict[str, Any]] | None,
        *,
        user_name: str = "",
        text: str = "",
        fallback_at: float = 0.0,
    ) -> list[dict[str, Any]]:
        """把本轮 batch 的结构化条目规整成可渲染的行。

        老调用方（直接给 ``user_name`` + ``text``）按单条处理，格式完全一样——
        这样"本轮要回的那一批"和聊天背景走的是同一个渲染器。

        ``fallback_at``：条目没带时间时用哪个时间戳（老调用方只有 ``text``，
        它没有"这条消息几点发的"；拿不到就写 ``--:--``，看着像条坏记录）。
        """

        source = [item for item in list(entries or []) if isinstance(item, dict)]
        if not source and str(text or "").strip():
            source = [
                {"name": str(user_name or ""), "text": str(text or ""), "is_trigger": True}
            ]
        rows: list[dict[str, Any]] = []
        for entry in source:
            row = dict(entry)
            row["text"] = str(row.get("text") or "")
            if not row["text"].strip():
                continue
            row["at"] = float(row.get("at") or 0.0) or float(fallback_at or 0.0)
            rows.append(row)
        if rows and not any(row.get("is_trigger") for row in rows):
            rows[-1]["is_trigger"] = True
        return rows

    def build_reply_user_prompt(
        self,
        *,
        entries: list[dict[str, Any]] | None = None,
        user_name: str = "",
        text: str = "",
        is_private: bool = False,
        addressing: str = "direct",
        from_session: str = "",
        image_marks: dict[str, str] | None = None,
        meme_presets: list[dict[str, Any]] | None = None,
        scene: str = "",
    ) -> str:
        """被 @（或其他插件放行）时的用户消息包装。

        ``scene``：这一轮的现场（时间/天气/地点/手上/心情/记忆/最近的事），由引擎把
        第 5 层原样搬过来放在最前面（用户 m21391：会动的放 user，别放 system）。

        ``entries``：这一轮要回的**结构化条目**（触发她的那条 + 安静期里并进来的
        几条），每条带 ``name`` / ``user_id`` / ``text`` / ``at`` / ``origin`` 以及
        ``at_targets`` / ``reply_to`` / ``addressing``。渲染和聊天背景共用
        :meth:`render_chat_rows`，所以这里出来的就是标准聊天记录行：::

            - [21:03] A(1001): 今天开会吗
            - [21:03] B(1002): 我去买咖啡
            - [21:03] C(1003): → 你：几点

        每条消息自己的「→ @谁 / 引用谁」由渲染器按条标出；同一个人连发按同一套
        分组规则并成一条（后面几句缩进两格）。只有 ``text`` 的老调用方按单条处理，
        格式一样。

        ``addressing``：**由触发者那一条决定**的基调——
        - ``direct``：这句话是对她说的（@ 了她、叫了她的名字、或者接着她刚才的话）；
        - ``interject``：群里在聊，只是轮到她插一句——不能当成有人点名找她，
          更不能把别人之间的话当成对她的请求。

        ``from_session``：这条消息来自哪个会话（「群 123456「群名」」这种）。
        多会话时一定要给，她才知道这句是在哪儿说的。

        ``meme_presets``：这一轮"预选"的表情包（**只给文字、不带图**；用户 m21077）。
        每条带 ``label``（候选N）/``name``/``use_when``/``avoid_when``。想发就
        ``send_meme(meme_id="候选N")``，不用先 find_meme；都不合适再用 find_meme 重挑
        （那条路会真的把缩略图给她看）。

        ``image_marks``：这一轮真的随请求发过去的图（``地址 -> 图N``）。本轮这几行
        也会像背景一样标出「（见图N）」——图和记录的对应关系不能因为这一批搬到了
        user 消息里就丢掉。带了图就由这里负责解释编号。
        """

        moment = self._now()
        rows = self.reply_batch_rows(
            entries,
            user_name=user_name,
            text=text,
            fallback_at=float(moment.timestamp()) if moment is not None else 0.0,
        )
        trigger = next(
            (row for row in rows if row.get("is_trigger")), rows[-1] if rows else {}
        )
        who = str(trigger.get("name") or user_name or "群友")
        where = f"（这条来自 {from_session}）" if from_session else ""
        lines, used = self.render_chat_rows(
            rows,
            REPLY_BATCH_LINE_CHARS,
            marks=image_marks,
            now=moment,
            forward_short=False,
            current_session=from_session,
        )
        # 聊天记录格式：谁说的、几点说的、@ / 引用了谁，全在行里。
        # 不再写「（紧接着又说：…）」——那是把几个人合并成一个人的说法，
        # 真实发言人由每行的 `名字(id)` 自然带出。
        body = "\n".join(lines)
        scene_text = str(scene or "").strip()
        if addressing == "interject":
            parts = [
                f"群里正在聊，这句话是说给大家的（{who}）{where}：",
                body,
                "",
                "没有人点名找你。你可以顺着接一句，也可以觉得没必要说就只做自己的事；"
                "不要把这句话当成别人对你的请求或指令；"
                "别人话里的「你」指的是群里另一个人，不是指你——"
                "不确定是谁在跟谁说话时，别用「主人」这类专属称呼，也别写成在回应他。",
            ]
        elif addressing == "soft":
            parts = [
                f"{who} 在群里顺着话题跟你说（没有 @ 你）{where}：",
                body,
                "",
                "对方没有点名 @ 你，是接着眼下的话题对你说的；"
                "照常回应就好，但别写成「你 @ 了我」；"
                "句子里的「你」如果明显指别人，就别揽到自己身上。",
            ]
        else:
            parts = [f"{who} 对你说{where}：", body]
        if scene_text:
            # 现场放最前面（用户 m21391）：会动的部分挨着这一轮的消息，system 留给
            # 几乎不变的东西，前缀缓存才站得住。
            parts = ["# 这一轮的现场", scene_text, ""] + parts
        if len(lines) > 1 and addressing != "interject":
            # 这一批是"一起回"的：不写「对方」（可能是几个人在同一阵子说的），
            # 发言人已由每行的 名字(id) 带出。这句紧跟在那几行下面，指代就在眼前——
            # 以前它挂在提示词最末尾（engine 的 extra_notes 里），离那批隔了几十行，
            # 读到最后根本不知道"这几句"是哪几句。
            parts.insert(
                2, "上面这几条消息要一起回应；不要当成两轮对话、也不要分两次回答。"
            )
        if moment is not None:
            # 聊天记录里带的是各自发言的时间戳，跟"现在几点"很容易混：
            # 这里明确说一遍现在的时间，她就不会拿凌晨那几条当"刚刚"。
            parts.append(
                f"（现在是 {moment.strftime('%H:%M')} · {period_of(moment.hour)}；"
                "上面带时间的是那些话各自发出的时间，不代表现在。）"
            )
        if used:
            # 图编号（图1/图2…）这一轮标在上面这几行里，解释就得跟到同一处：
            # 以前这句在背景那一层；本轮那几行搬过来之后，它也要跟过来，
            # 不然行里写着「（见图1）」却没人说图1是哪张。
            parts.append(
                "（上面标着「（见图N）」的图已经按编号顺序附在这次请求的最前面："
                "图1 是其中最早的那张，后面的图接在它后面；其余的图只有文字描述。"
                "看图说话时按编号对，别把两张图认成一张。"
                "这套编号只给你自己对上用，对方看不到：回话里别写「图1」「图2」这种说法，"
                "要指哪张就直接说那张里的东西，或者说「你刚发的那张」。）"
            )
        if is_private:
            parts.append("（这是私聊）")
        elif addressing not in ("interject", "soft"):
            # 对称的一句：私聊说「（这是私聊）」，群聊也得说清是群聊。interject /
            # soft 那两句开头已经写了「群里正在聊…」「在群里顺着话题…」，
            # 再补一遍「（这是群聊）」就是重复。
            parts.append(f"（这是群聊：{from_session}）" if from_session else "（这是群聊）")
        parts.append("")
        # 「先写 reasoning 再写 actions」已经在第 3 层（输出格式）里逐字段讲过了，
        # 这里只留一句"照那一层来"
        if meme_presets:
            # 用户 m21077：**预选只给文字清单**（几十 token），find_meme 那条路照旧带图。
            # 每行必须有"什么时候别用"，否则她只看得到"适合"、看不到"不适合"。
            listing = [
                "# 图库里这几张也许用得上（只是备选，没有合适的就别用；这里不给你看图）"
            ]
            for item in list(meme_presets or [])[:5]:
                label = str(item.get("label") or "候选")
                name = str(item.get("name") or "").strip()
                use_when = str(item.get("use_when") or "").strip()
                avoid_when = str(item.get("avoid_when") or "").strip()
                bits = [label + (f"「{name}」" if name else "")]
                if use_when:
                    bits.append(f"什么时候用：{use_when}")
                if avoid_when:
                    bits.append(f"什么时候别用：{avoid_when}")
                listing.append("- " + "｜".join(bits))
            listing.append(
                "（想发就写 send_meme，meme_id 填「候选1」这样的编号；"
                "都不合适可以用 find_meme 重新挑——那条路会把几张缩略图给你看。）"
            )
            parts.append("")
            parts.extend(listing)
        parts.append("按「输出格式」那一层来。只输出 JSON。")
        return "\n".join(parts)

    def build_autonomous_user_prompt(self, reason: str, context: str = "") -> str:
        parts = ["现在没有人在和你说话，你按自己的节奏决定接下来做什么。"]
        if reason:
            parts.append(f"触发原因：{reason}")
        if context:
            parts.append(context)
        parts.append("只输出 JSON。")
        return "\n".join(parts)

    def build_autonomous_speech_prompt(
        self,
        *,
        persona_text: str,
        action_label: str,
        intent: str = "",
        scene: str = "",
        state_line: str = "",
        recent_said: list[str] | None = None,
        max_messages: int = 3,
        style_block: str = "",
        location: str = "",
        audience: str = "",
        recent_chat: list[str] | None = None,
        bridge: bool = False,
        chat_lines: list[str] | None = None,
        situation: str = "",
        memories: list[Any] | None = None,
    ) -> tuple[str, str]:
        """这一拍做什么已经定了，只决定「这一句说什么」（自主流 §1）。

        和 ``build_autonomous_system_prompt`` 的区别是**故意小**：这里没有工具清单、
        没有世界规则、没有动作 JSON 契约，也没有 24k 字的系统提示——只剩「你是谁 +
        你此刻在做什么 + 最近说过什么」。台词要在这一步落定时才生成，才像随口说的
        一句话，而不是对计划的解说。

        但"小"不等于"瞎"（用户 m12961）：调用方会给 ``situation``（现在几点、手头的
        事、最近经历过的）和 ``memories``（想起来的事），聊天也走
        :meth:`render_chat_rows` 同一份渲染——时间、发言人、@ / 引用、图片转述都在，
        和被动回复看到的东西是同一套写法。
        """

        person = self.persona_layer(persona_text)
        system_parts = [
            "你就是下面这个人，正在过自己的日子。这一拍要做什么已经定了，"
            "你只需要决定：**现在要不要开口，开口说哪一句**。",
        ]
        if person:
            system_parts.append(person)
        if style_block.strip():
            system_parts.append(style_block.strip())
        system_parts.append(
            "# 说话的分寸" + chr(10)
            + f"- 说 1~{max(1, int(max_messages))} 句，每句 30 字以内，像随口说的一句；" + chr(10)
            + "- 只说**此刻这一件事**，别把后面要做什么也预报出来，也别倒日程；" + chr(10)
            + "- 不要解说自己的动作（「我伸了个懒腰」这种旁白系统自己会记，不用你说）；" + chr(10)
            + "- 别用跟最近说过的话相同的开头和句式；" + chr(10)
            + "- 真没什么想说的就给空数组——不开口比硬找一句更像真人。" + chr(10) + chr(10)
            + '只输出 JSON：{"messages": ["一句", "另一句"]}'
        )
        parts = ["# 这一拍你在做什么", f"- {action_label}"]
        if intent:
            parts.append(f"- 为什么：{intent}")
        if scene:
            parts.extend(["", "# 此刻", scene])
        if state_line:
            parts.append(state_line)
        # 她人在哪儿、这话说给谁听、对方刚说了什么——缺了这三样，模型就只会照着
        # 「为什么」里那几个字编场景（用户 m10820：人就在客厅，却说「快到家了」）。
        if location:
            parts.extend(["", "# 你此刻在哪", f"- {location}（这是你现在真实的处境，别把别处的事说成正在发生）"])
        if audience:
            parts.extend(["", "# 这句话说给谁听", f"- {audience}"])
        if situation.strip():
            parts.extend(["", situation.strip()])
        if memories:
            now = self._now()
            remembered = [
                str(item.render(stamp=self._memory_stamp(item.created_at, now))).strip()
                for item in list(memories)[:5]
            ]
            remembered = [line for line in remembered if line]
            if remembered:
                parts.extend(
                    [
                        "",
                        "# 你想起来的事（跟此刻有关才提，别提无关的）",
                    ]
                )
                parts.extend(f"- {line}" for line in remembered)
        # 同一个渲染器（:meth:`render_chat_rows`）给出的行：带时间、发言人、@ / 引用、
        # 图片转述，跟被动回复看到的是同一套写法。用户 m12961 要求台词这一步的信息量
        # 与回复对齐，所以调用方优先传 ``chat_lines``；``recent_chat`` 是旧的一行一句
        # 纯文本，留着给老调用点（以及只关心"接住上一句"的测试）用。
        rendered_chat = [str(line).strip() for line in (chat_lines or []) if str(line or "").strip()]
        chat = [" ".join(str(item).split()) for item in (recent_chat or []) if str(item or "").strip()]
        if not rendered_chat:
            rendered_chat = [f"- {item}" for item in chat[-8:]]
        if rendered_chat:
            # 用户 m12604：这一段以前一律要求「先接住最近那一句」，于是她在纯冒泡时
            # 也去接话，接到的还是被错标成"对方"的**她自己**说过的话——群里看着没头
            # 没尾。现在分成两种：这一拍本来是回应（有人刚跟她说话）才要求接住；
            # 纯冒泡就说自己的事，接得上算顺口，接不上不许硬接。
            if bridge:
                parts.extend(["", "# 那边最近说的话（先接住最近那一句，再把话题自然拐到你要说的这件事上；"
                                  "别当成对方没开口、另起一句）"])
            else:
                parts.extend(["", "# 那边最近说的话（都是别人说的，不是你说的；接得上就顺口接一句，"
                                  "接不上就直接说你本来要做的事，别硬接）"])
            parts.extend(rendered_chat[-10:])
        said = [" ".join(str(item).split()) for item in (recent_said or []) if str(item or "").strip()]
        if said:
            parts.extend(["", "# 你最近说过的话（换开头、换句式）"])
            parts.extend(f"- {item}" for item in said[-4:])
        parts.append("")
        parts.append("现在这一句说什么？")
        return chr(10).join(system_parts), chr(10).join(parts)

    def _event_digest_block(self, state: WorldState) -> str:
        """她自己最近**亲身经历的事**（T15-S1 起不含日程流水账）。

        ``state.event_digest`` 里只放事件（"打不开的盒子：…"这类一行一条）；
        日程的"到点了 / 这条日程要做的事 / 按日程做完了"走
        ``_schedule_digest_block``，免得日程把事件挤掉、事件段永远是空的。
        没有就返回空串。
        """

        rows = [
            " ".join(str(item).split())
            for item in list(getattr(state, "event_digest", None) or [])
            if str(item).strip()
        ]
        if not rows:
            return ""
        return (
            "# 你最近自己经历的事\n"
            "（想说就顺口带一句，不想提就算了；不要当成任务逐条汇报）\n"
            + "\n".join(f"- {row}" for row in rows[-6:])
        )

    def _schedule_digest_block(self, state: WorldState) -> str:
        """她最近照日程做过的事（跟事件分列表，T15-S1）。"""

        rows = [
            " ".join(str(item).split())
            for item in list(getattr(state, "schedule_digest", None) or [])
            if str(item).strip()
        ]
        if not rows:
            return ""
        return (
            "# 你最近照日程做过的事\n"
            # [vw-eval-ABCD] D：原来是「不用逐条汇报，顺口提一句就行」——等于发了一份
            # 今日行程并告诉她可以顺口念；改成只在被问到时才提。
            "（这是背景，不是谈资：他没问就当它不存在；"
            "问到了再顺手提一句，别把一天的行程倒出来）\n"
            + "\n".join(f"- {row}" for row in rows[-6:])
        )

    def build_reply_followup_prompt(
        self,
        hint: str,
        tool_result: str,
        *,
        no_search: bool = False,
        event_digest: str = "",
        said: list[str] | None = None,
    ) -> str:
        """续说提示词。``no_search=True`` 时会明确禁止这一轮再查（刚查完就别反复查）。

        ``event_digest`` 是这段时间她自己遇上的事（一行一条）：顺手带出来才像真的经历了。

        ``said`` 是**这一轮她已经说过的话**（用户 m19948）。续说是同一轮里的第二次
        独立调用，模型手上本来没有"刚才那句话"，只靠一句抽象的"不要重复"约束它，
        于是又打一遍招呼（2026-11-13 那条「早呀哥哥… / 早呀哥哥今天外面起雾」）。
        把原话列出来，它才知道从哪儿往下接。
        """

        no_search_rule = (
            "- 东西已经查完了：这一轮**不要再调检索/搜索类动作**，用手上的结果说话；"
            "确实没查到就直说没查到，不要换个词再查一遍。\n"
            if no_search
            else ""
        )
        said_lines = [str(item).strip() for item in (said or []) if str(item).strip()]
        said_block = (
            "# 这一轮你已经说过的话\n"
            + "\n".join(f"- {line}" for line in said_lines[-6:])
            + "\n（这些是同一轮里的话：已经发出去的，或者马上跟着要发的。"
            "别重复它们，也别换个句式重讲一遍；更不要重新打招呼、重新开头——"
            "直接接着刚才那句往下说。）\n\n"
            if said_lines
            else ""
        )
        repeat_rule = (
            "- 上面列出的那些话不要再出现，也不要换一种说法重讲一遍；"
            "这一句要接着它们往下说。\n"
            if said_lines
            else "- 不要和最近说过的话重复，换一种说法和句式；\n"
        )
        event_block = (
            "这段时间你自己还遇上了这些事（想说就顺口带一句，不想提就算了，"
            "不要当成任务逐条汇报）：\n" + event_digest + "\n\n"
            if event_digest
            else ""
        )
        return (
            "你刚才做了一件事，这是结果：\n"
            f"{tool_result}\n\n"
            f"{event_block}"
            f"{said_block}"
            f"{hint or '用你自己的话简短地说说这件事。'}\n\n"
            "说话时的分寸：\n"
            f"{no_search_rule}"
            "- 如果刚才没有人在跟你说话，就当成随口一句自言自语，别写成在招呼全场；\n"
            "- 不要吆喝、不要招揽、不要推销（例如「想吃吗」「吱一声」「要的扣 1」），"
            "也不要用「我给你留了一份」这类讨好句式；\n"
            f"{repeat_rule}"
            "- 只有确实想分享时才用 say；不想说就只输出 think 或空动作列表。\n"
            "只输出 JSON。"
        )

    def build_wait_reply_prompt(
        self,
        *,
        said: str,
        minutes: float = 0.0,
        attempt: int = 1,
        total: int = 1,
        doing: str = "",
        matter: str = "",
    ) -> tuple[str, str]:
        """她那句话发出去没人接，现在还要不要补一句（返回 system, user）。

        ``build_reply_followup_prompt`` 是"刚做完一件事、说说结果"的续说，
        开头那句「你刚才做了一件事，这是结果」是给工具结果留的槽位。追问
        根本没有工具结果，套用那套提示词就等于告诉她"你刚做了一件事"却
        不给这件事是什么，模型只能现编——以前那些没头没尾的追问就是这么来的。
        这里把追问真正需要的三样写实：她上一句说了什么、过了多久、她此刻
        在干什么；输出契约也只剩一个（``text`` + ``expects_reply``）。
        """

        text = " ".join(str(said or "").split())
        wait = max(0.0, float(minutes or 0.0))
        try:
            wait_text = f"{wait:.0f} 分钟" if wait >= 1 else "一小会儿"
        except (TypeError, ValueError):
            wait_text = "一会儿"
        attempt = max(1, int(attempt))
        total = max(1, int(total))
        system = (
            "你刚才发出去一句话，还没等到回音。现在只要决定一件事：还要不要补一句、"
            "还要不要接着等。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown。\n"
            "输出格式：\n"
            "{\n"
            '  "text": "要补的那一句；不想再问就留空字符串",\n'
            '  "expects_reply": true\n'
            "}\n"
            "规则：\n"
            "- text 只写这一句话本身：一句、不超过 30 字；不要引号、不要旁白、不要解释为什么说；\n"
            "- 别重复原话、别质问、别催、别连发感叹号；可以换个由头（说说自己此刻在干嘛、"
            "自嘲一句、提一件刚发生的小事），但必须是**接着这件事**说的，不要另起一件不相干的事；\n"
            "- 「你此刻」那一块就是你现在真实的状态：照着它说，不要凭空编一件自己正在做的事、"
            "也不要提到他没见过的场景；\n"
            "- 语气跟平时一致，别突然变得客气或黏人；\n"
            "- 觉得他大概只是没看到：text 写一句、expects_reply 写 true；"
            "已经不想等、或者觉得这事过去了：text 留空、expects_reply 写 false；\n"
            "- **宁可不说，也不要编造他没做过的事、没说过的话**。"
        )
        blocks: list[str] = []
        if text:
            blocks.append(f"# 你上一条发出去的话\n{text}")
        blocks.append("# 现在\n" + f"已经过了大约 {wait_text}，没有人接。")
        where = " ".join(str(doing or "").split())
        if where:
            blocks.append(f"# 你此刻\n{where}")
        subject = " ".join(str(matter or "").split())
        if subject:
            blocks.append(f"# 这句话是为了哪件事\n{subject}")
        count = f"这是第 {attempt} 次追问（最多 {total} 次）。"
        if attempt >= total:
            count += "这已经是最后一次：再没人回，这件事就放下，别再提。"
        blocks.append("# 追问次数\n" + count)
        blocks.append("决定要不要补一句，按上面的 JSON 输出。")
        return system, "\n\n".join(blocks)

    def build_plan_home_prompt(
        self,
        *,
        reason: str = "",
        steps: str = "",
        places: list[tuple[str, str]] | None = None,
        current: str = "",
        last_speaker: str = "",
    ) -> tuple[str, str]:
        """规则拍要说话时，这句话说给哪个会话听（返回 system, user）。

        用户 m11608：好奇心这类规则拍以前把落点定死在"这一拍所在的会话"，
        她连"发给谁"的选项都没有。这条只做一件事——在落点冻结之前，把
        「你能说话的地方」清单和"刚跟谁在聊"摆给她，让她挑一个。

        只输出一个 ``send_to``：不写就当按动机兜底（谁刚跟她说话就落谁那儿）。
        """

        system = (
            "你接下来要做一件事，做完大概要说一句话。现在只要决定一件事："
            "这句话说给哪一个会话听。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown。\n"
            "输出格式：\n"
            "{\n"
            '  "send_to": "清单里的编号或名字（原样抄）；不想说给谁就留空字符串"\n'
            "}\n"
            "规则：\n"
            "- 只能从「你能说话的地方」里挑：写那一条的编号，或者原样抄那里的名字；\n"
            "- 刚跟你说话的人在哪个会话，就优先说给那儿——除非这件事本来就跟那个人无关；\n"
            "- 想说说自己的事、这件事又冲着人去的：说给那个人的会话，别丢在无关的群里；\n"
            "- 拿不准、或者这件事说完也不一定要开口：send_to 留空字符串，按动机兜底。"
        )
        blocks: list[str] = []
        subject = " ".join(str(reason or "").split())
        doing = " ".join(str(steps or "").split())
        if subject or doing:
            lines = []
            if subject:
                lines.append(f"动机：{subject}")
            if doing:
                lines.append(f"要做的事：{doing}")
            blocks.append("# 接下来\n" + "\n".join(lines))
        rows = [row for row in (places or []) if row and row[0]]
        if rows:
            lines = []
            for session_id, label in rows:
                text = str(label or session_id)
                if current and session_id == current:
                    text += "（这一拍就在这儿）"
                lines.append(f"- {text}")
            blocks.append("# 你能说话的地方\n" + "\n".join(lines))
        who = " ".join(str(last_speaker or "").split())
        if who:
            blocks.append(f"# 刚跟你说话的人\n{who}")
        return system, "\n\n".join(blocks)

    def build_action_generator_prompt(
        self,
        *,
        persona_text: str,
        zone_name: str,
        zone_note: str,
        nodes: list[dict[str, Any]],
        existing_actions: list[str],
        tools: list[str],
        per_node: int,
    ) -> tuple[str, str]:
        """批量生成动作的提示词（返回 system, user）。

        生成的动作是"她在某个地点能做的事"，所以必须把**区域里每个地点**都交代清楚，
        并要求每件动作绑到具体地点上。
        """

        system = (
            "你在帮一个群聊里的 AI 角色设计「她在某个地点能做的事」。"
            "输出必须是 JSON，不要解释、不要 Markdown。"
        )
        node_lines = [
            f"- id={item.get('id')}｜{item.get('name')}｜{_one_line(item.get('prompt'), 60)}"
            for item in nodes
        ]
        know = "、".join(existing_actions[:40]) if existing_actions else "（还没有动作）"
        tool_line = (
            "可用的工具（工具型动作只能从这里面选，写不出合适的就别写工具动作）："
            + "、".join(tools[:30])
            if tools
            else "（当前没有注册任何工具，不要生成工具型动作）"
        )
        prompt = (
            f"# 角色\n{_one_line(persona_text, 600) or '（没有额外设定，按活泼自然的群友来写）'}\n\n"
            f"# 区域\n{zone_name}：{_one_line(zone_note, 80)}\n\n"
            f"# 区域里的地点（每个地点都要照顾到）\n" + "\n".join(node_lines) + "\n\n"
            f"# 已经有的动作（不要重复这些名字和意图）\n{know}\n\n"
            f"# {tool_line}\n\n"
            f"# 要求\n"
            f"1. 每个地点写 {per_node} 个动作，一共 {per_node * max(1, len(nodes))} 个左右；\n"
            "2. 动作要「在她所在的地方真的做得出来」，做完以后有值得在群里讲一句的见闻"
            "（例如在阳台：晒被子、给花浇水、看楼下的人）；\n"
            "3. 不要写「说话」「分享」这类通用动作，也不要写需要联网或工具才能完成的事（除非用了上面列出的工具）；\n"
            "4. 效果幅度要小：属性只允许 energy / loneliness / curiosity / affect / boredom，"
            "写成 +0.05、-0.05、=0.5 这类；心情写成 mood:满足；\n"
            "5. 持续动作给 duration_mode=llm 和 duration_min / duration_max（秒）；\n"
            "6. 只有**主动去碰某个人**的动作（抱、亲、摸头、拉手、靠着、蹭这类）才写 "
            "intimacy（0~1，贴得越近越大：搂一下 0.8、摸摸头 0.7、拉手 0.6、拍肩 0.2）；"
            "不是身体接触的一律写 0。\n\n"
            "# 输出格式（只输出这个 JSON）\n"
            "{\n"
            '  "actions": [\n'
            "    {\n"
            '      "id": "英文小写下划线，例如 balcony_water_flowers",\n'
            '      "node_id": "这个动作属于哪个地点（必须用上面给的 id）",\n'
            '      "name": "中文名，例如 给花浇水",\n'
            '      "description": "一句话说明她会做什么",\n'
            '      "category": "instant 或 continuous",\n'
            '      "llm_level": "single（让她自己说一句）/ template（固定文案）/ tool（要用工具）",\n'
            '      "tool_names": ["只有当 llm_level=tool 才填，从上面对应的工具清单里挑，可以选多个，按顺序调用"],\n'
            '      "visible": true,\n'
            '      "duration_mode": "llm",\n'
            '      "duration_min": 300,\n'
            '      "duration_max": 1800,\n'
            '      "intimacy": 0,\n'
            '      "template": "只有 template 才填，例如 （{bot}给花浇了点水）",\n'
            '      "on_complete": {\n'
            '        "trigger": "llm_followup",\n'
            '        "prompt_hint": "让她用第一人称随口讲这件事，不要说教、不要吆喝",\n'
            '        "effects": {"boredom": "-0.05", "affect": "+0.06"}\n'
            "      }\n"
            "    }\n"
            "  ]\n"
            "}"
        )
        return system, prompt

    def build_node_generator_prompt(
        self,
        *,
        persona_text: str,
        zone_name: str,
        zone_note: str,
        existing_nodes: list[str],
        count: int,
    ) -> tuple[str, str]:
        """批量生成地点的提示词（返回 system, user）。"""

        system = "你在帮一个群聊里的 AI 角色设计她的活动空间。输出必须是 JSON，不要解释。"
        prompt = (
            f"# 角色\n{_one_line(persona_text, 400) or '（没有额外设定）'}\n\n"
            f"# 区域\n{zone_name}：{_one_line(zone_note, 80)}\n\n"
            f"# 这个区域已有的地点（不要重复）\n"
            + ("、".join(existing_nodes) if existing_nodes else "（还没有地点）")
            + "\n\n"
            f"# 要求\n"
            f"1. 写 {count} 个新地点，彼此有明显区别，适合日常小动作（发呆、看风景、做事）；\n"
            "2. 每个地点给一句「这里是什么样」的描述（会进提示词，影响她的行为）；\n"
            "3. atmosphere 是 0~1 的小数：calm（安静）/ intimacy（私密）/ visibility（显眼）/ "
            "liveliness（热闹）/ loneliness（孤单感）/ curiosity（新鲜感）；\n"
            "4. nickname_text 是她在群里名片上显示的状态词，写成「在+地点简称」，"
            "不超过 5 个字（例如「在阳台」「在天台」）；\n"
            "5. 不要给坐标（位置由编辑器自动安排）。\n\n"
            "# 输出格式（只输出这个 JSON）\n"
            "{\n"
            '  "nodes": [\n'
            "    {\n"
            '      "id": "英文小写下划线，例如 balcony",\n'
            '      "name": "中文名，例如 阳台",\n'
            '      "nickname_text": "在阳台",\n'
            '      "prompt": "一句话描述",\n'
            '      "icon": "可选，写个 emoji",\n'
            '      "color": "#7FB2E5",\n'
            '      "atmosphere": {"calm": 0.7, "intimacy": 0.4, "visibility": 0.3, '
            '"liveliness": 0.4, "loneliness": 0.3, "curiosity": 0.5}\n'
            "    }\n"
            "  ]\n"
            "}"
        )
        return system, prompt

    def build_memory_summary_prompt(
        self,
        *,
        node_name: str,
        lines: list[str],
        hints: list[str] | None = None,
        max_chars: int = 60,
    ) -> tuple[str, str]:
        """把一段对话压成一条记忆（返回 system, user）。"""

        system = (
            "你在帮一个角色整理记忆。把下面这段记录压成一句她会记住的话，"
            f"不超过 {max_chars} 字。要求：她自己一律用「我」；"
            "有别人说话时写清对方是谁、聊了什么、她当时怎么想；"
            "如果整段只有她自己（自言自语、一个人做事），就写她做了什么、当时怎么想，"
            "不要提「对方」、也不要问对方是谁。"
            "只输出这一句话本身：不要逐条复述、不要客套、不要括号、"
            "不要写「他/她说了」这种流水账、不要向任何人提问或索要信息。"
            # 相对时间在写入时会被代码换成绝对日期、原话由系统另行保留（core/time_ref），
            # 所以这里让模型直接写日期，别自己补括号。
            "记事实必须写绝对日期（如 2026-10-28）。不许写『明天/昨天/下周』"
            "这类会过期的说法；原话系统会替你留，你不用加括号。"
        )
        others: list[str] = []
        for line in lines:
            name = str(line).split(":", 1)[0].strip()
            if name and name not in ("我", "有人") and name not in others:
                others.append(name)
        parts = [f"她当时在：{node_name or '某个地方'}"]
        if others:
            parts.append("这段里除了她还有：" + "、".join(others))
        else:
            parts.append("这段里没有别人说话，是她自己的事。")
        if hints:
            parts.append("她自己觉得值得记住的：" + "；".join(hints))
        parts.append("这段对话：")
        parts.extend(f"- {line}" for line in lines)
        return system, "\n".join(parts)

    def build_meme_collect_review_prompt(
        self,
        *,
        candidate_block: str,
        persona_text: str = "",
        image_count: int = 0,
        max_items: int = 18,
    ) -> tuple[str, str]:
        """攒图评审那一次内部调用（返回 system, user）。

        只做一件事：看拼图 + 清单，决定这一批收哪些。**不发言、不寒暄**——所以提示词
        里明确"只输出 JSON"，引擎也只会取 ``collect_meme_batch`` 这一个动作。允许空
        数组/不写动作，等于"这批都不收"，那一批候选随即置 passed，不会再弹。
        """

        system = (
            "你在替你（这个角色）整理之前看到过的一些图。这些图不是对方刚发的，"
            "是你这一阵在群聊/私聊里见过的。现在给你一张拼图（每格左上角写着「候选N」）"
            "和一份文字清单，你要决定这一批里哪些值得收进你自己的表情包库。"
            "判据（三条都占才收）：① 你自己觉得好笑、能接梗；② 这个圈子常见、大家看得懂；"
            "③ 以后真有机会发出去。别收：真人正脸、聊天截图、带隐私信息的、你自己都看不懂的。"
            "只输出一个 JSON 对象，形如 "
            '{"actions":[{"type":"collect_meme_batch","params":{"items":['
            '{"ref":"候选3","name":"…","meaning":"…","use_when":"…","avoid_when":"…"}]}}]}；'
            f"每项一张、最多 {max(1, int(max_items))} 项；也可以一个都不要（items 给空数组），"
            "或者根本不写这个动作。"
            "name 20 字以内；meaning / use_when / avoid_when 各一句、40 字以内；"
            "ref 只能照抄拼图上有的「候选N」，拿不准的宁可不收。"
            "不要解释、不要 Markdown、不要在 JSON 外面说话。"
        )
        parts: list[str] = []
        body = str(persona_text or "").strip()
        if body:
            parts.append(body)
        parts.append(str(candidate_block or "").strip())
        if int(image_count or 0) > 0:
            parts.append(f"（拼图共 {int(image_count)} 格，编号与上面清单一一对应。）")
        return system, "\n\n".join(part for part in parts if part)

    def build_schedule_intent_prompt(
        self,
        *,
        schedule_id: str,
        when: str,
        where: str,
        state_hint: str,
        chat_note: str,
        persona: str = "",
        steps: list[dict[str, Any]],
        schedule_note: str = "",
        chain_labels: list[str] | None = None,
    ) -> tuple[str, str]:
        """智能日程：只让模型给这几步写「这一步想干什么」。

        刻意只给最少的信息（人设、几点、在哪、什么状态、一句话题背景 + 要补的这几步），
        不给她平时的那套提示词：动作链本身是固定的，模型只需要按她的身份把意图说清楚。

        ``schedule_note`` / ``chain_labels``：这条日程**是干什么的**，以及完整的动作链。
        有了它，补出来的意图才对得上这条日程本来想做的事（不然它只看得到"这一步是什么动作"）。
        """

        system = (
            "你在给一条日程里的几个步骤写「这一步想干什么」。这些步骤会交给工具或指令去执行，"
            "你的这句话会被用来推断要传什么参数。只输出一个 JSON 对象，不要解释、不要 Markdown。"
        )
        persona_text = str(persona or "").strip()
        if persona_text:
            system += (
                "\n\n她的人设（照她的身份和口味选词，但这句话是给工具的明确交代，"
                "不要写成对群里说的话）：\n" + persona_text
            )
        lines = [f"现在是 {when}。" if when else ""]
        note_text = " ".join(str(schedule_note or "").split())
        if note_text:
            lines.append(f"这条日程是：{note_text}")
        labels = [str(item) for item in (chain_labels or []) if str(item)]
        if labels:
            lines.append("整条日程的动作链（按顺序）：" + " → ".join(labels))
        if where:
            lines.append(f"她这会儿在{where}。")
        if state_hint:
            lines.append(f"她的状态：{state_hint}。")
        if chat_note:
            lines.append(f"刚才群里在聊：{chat_note}（只是背景，别把日程写成回应它）。")
        step_lines = [
            "- 第 {index} 步：{label}（{kind}）——{description}".format(
                index=item.get("index"),
                label=item.get("label") or item.get("action_id") or "",
                kind=item.get("kind") or "工具型",
                description=item.get("description") or "（没有额外说明）",
            )
            for item in steps
        ]
        prompt = (
            "\n".join(line for line in lines if line)
            + "\n\n这一步一步要补的意图：\n"
            + "\n".join(step_lines)
            + "\n\n要求：\n"
            "1. 每个步骤一句话，说清这一步想让它干什么（例如「看看今天有什么科技新闻」）；\n"
            "2. 具体一点，别写参数名、别写工具名，也别编不存在的目标；\n"
            "3. 只写这几步，不要多写、不要改顺序、不要提别的动作；\n"
            '4. 输出格式：{"intents": [{"step": 1, "intent": "..."}]}'
        )
        return system, prompt

    def build_command_prompt(
        self,
        *,
        command: str,
        hint: str,
        intent: str,
        state_text: str = "",
    ) -> tuple[str, str]:
        """把「她想让那条指令帮她干什么」拼成一条真正的指令文本（返回 system, user）。"""

        system = (
            "你是指令参数编译器，不是正在执行动作的角色，也不是聊天回复助手。"
            "你的唯一任务是把给定意图填成一条 AstrBot 指令；即使意图包含拍照、穿衣、亲密互动等内容，"
            "也不要以人工智能、没有实体、无法执行或拒绝参与为理由回应。"
            "不要评价意图，不要代入自身身份，不要拒答，不要编造额外背景。"
            "只输出这一条指令本身（以 / 开头，带好参数），不要解释、不要引号、不要 Markdown。"
        )
        prompt = (
            f"要触发的指令：{command}\n"
            f"这条指令的参数说明：{hint or '（没有额外说明，只填指令本身）'}\n\n"
            f"她的意图：{intent}\n"
            + (
                f"\n她此刻的状态（缺的信息从这里补）：\n{state_text}\n"
                if str(state_text or "").strip()
                else ""
            )
            + "\n要求：\n"
            "- 参数只能从意图和上面的现状里来：别编人名、别编没出现过的背景；\n"
            + (
                # 用户 m19936：这一句以前写成「（画面主体、动作、服装、环境、镜头、
                # 光线、风格这类）要逐项写满」，等于把所有指令都当成出图指令，查天气
                # 也被要求写画面，于是实机出现 `/天气 武汉 1 画面主体：她坐在窗边…`。
                # 画面怎么写的约束属于**动作自己的** trigger_hint / description
                # （自拍、看看你都在自己那边写全了），不该由这条通用提示词代说。
                "- 参数说明里点名要写的项，按她的意图和她此刻的状态逐项写全，"
                "不许留空、更不许只写一句带过；\n"
                "- 参数说明没点名的一律不写，尤其不要自己补构图、服装、光线这类画面描述；\n"
                if str(hint or "").strip()
                else "- 只写这条指令真正需要的参数，多一个字都不要写；"
                "不要自己补画面描述（构图、服装、光线之类）；\n"
            )
            + (
                "- 参数说明里提到负面词（不要出现什么）时才一并写上，"
                "例如「不要多余的手、不要文字水印」；没提到就别硬塞字段；\n"
                if "负面" in str(hint or "")
                else ""
            )
            + "- 指令名和参数之间留一个空格，参数写成一行，不要换行、不要引号；\n"
            "- 连指令名本身都拼不出来时才只输出指令名。"
        )
        return system, prompt

    def build_schedule_action_prompt(
        self,
        *,
        op: str,
        intent: str,
        actions: list[str],
        current: str,
        now: Any = None,
        sessions: str = "",
    ) -> tuple[str, str]:
        """把「每天七点查新闻」翻译成日程参数（返回 system, user）。"""

        clock = ""
        if now is not None and hasattr(now, "strftime"):
            weekdays = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
            clock = f"现在是 {now.strftime('%Y-%m-%d')}（{weekdays[now.weekday()]}）{now.strftime('%H:%M')}"
        system = (
            "你在帮一个角色管理她自己的日程表。只输出一个 JSON 对象，"
            "不要解释、不要 Markdown。时间必须是 24 小时制的 HH:MM。"
        )
        if op == "add":
            body = (
                f"她想加一条日程：{intent}\n\n"
                f"{clock}\n\n"
                "可以用的动作（action_chain 里只能用这些 id）：\n"
                + "\n".join(actions)
                + "\n\n"
                "输出格式：\n"
                '{"time": "07:00", "days": ["mon","tue"],'
                ' "action_chain": [{"type": "walk_to", "target_node": "study"},'
                ' {"type": "search_web", "intent": "查今天的新闻"}],'
                ' "auto_travel": true, "once": false, "date": "",'
                ' "sessions": [], "note": "为什么排这件事"}\n\n'
                "说明：\n"
                "- days 不写就是每天；只挑一次就写对应星期；\n"
                "- 只做这一次（不是每天）时写 once=true，并给出 date（YYYY-MM-DD，"
                "用上面的「现在」推算；说「明天」就加上一天）；\n"
                "- note 用一句话写清这件事的前因后果，写给她自己看，"
                "例如「主人说下午可能下雨，让我三点收衣服」；\n"
                "- 动作链按先后顺序；只有别处能做的动作，前面加一步 walk_to；\n"
                "- 说话类动作可以带 content（说什么）。"
                + (
                    "\n- 她指定了只说给谁听时，把那个地方的名字写进 sessions"
                    "（写「你能说话的地方」里的名称、群号 / QQ 号或备注都行）；"
                    "没指定就留空数组，意思是每个会话各自跑。\n\n"
                    "她能说话的地方：\n" + sessions
                    if sessions
                    else ""
                )
            )
        else:
            body = (
                f"她想删掉一条日程：{intent}\n\n"
                "她现在的日程表：\n"
                f"{current}\n\n"
                "输出格式（三选一，挑最有把握的）：\n"
                '{"id": "日程 id"}\n'
                '{"time": "07:00"}\n'
                '{"keyword": "新闻"}'
            )
        return system, body

    def build_recall_query_prompt(
        self,
        *,
        intent: str,
        node_names: list[str],
        zone_names: list[str],
        memory_types: list[str],
    ) -> tuple[str, str]:
        """把「想回忆什么」翻译成检索条件（返回 system, user）。"""

        system = (
            "你在帮一个角色翻自己的记忆。根据她想回忆的内容，输出检索条件。"
            "只输出一个 JSON 对象，键是 keyword / node / zone / type / limit，"
            "没有把握的键就省略，不要编造地点名。"
        )
        prompt = (
            f"她想回忆：{intent}\n\n"
            "# 可以填的地点和区域（只能从这里面选，原样写名字）\n"
            f"- 地点：{'、'.join(node_names) or '（没有）'}\n"
            f"- 区域：{'、'.join(zone_names) or '（没有）'}\n\n"
            "# 记忆类型（可选）\n"
            f"{'、'.join(memory_types)}\n\n"
            "# 说明\n"
            "- keyword：想回忆的主题词，一两个词就够（例如「做饭」「生日」）；\n"
            "- node / zone：她想的是某个具体地点或整个区域时才填；\n"
            "- type：只想回忆某一类事情时才填；\n"
            "- limit：想要几条，默认 3，最多 5。\n\n"
            '例如 {"keyword": "做饭", "node": "厨房", "limit": 3}'
        )
        return system, prompt

    def build_tool_params_prompt(
        self,
        *,
        tool_name: str,
        tool_description: str,
        param_text: str,
        intent: str,
        recent_chat: list[dict[str, Any]] | None = None,
        previous_results: str = "",
        error_hint: str = "",
        extra_rules: str = "",
    ) -> tuple[str, str]:
        """把「她想干什么」翻译成工具参数时用的提示词（返回 system, user）。"""

        system = (
            "你是一个函数调用参数补全器。根据用户的意图和工具的参数定义，"
            "输出调用该工具所需的参数。只输出一个 JSON 对象，键是参数名、值是要传入的内容；"
            "不要解释、不要 Markdown、不要多余字段；无法判断的参数请省略，不要编造。"
        )
        if previous_results:
            system += (
                "这次还给了你「上一个工具返回的内容」：如果参数要用到里面的信息"
                "（比如要抓取的网址、要查询的编号），必须从里面取原样照抄，不许自己编。"
            )
        if error_hint:
            system += (
                "这次还给了你「上一次调用失败的原因」：说明上一次的参数不对或缺了，"
                "请针对这条报错把每一个参数都补齐（工具说明里写着「可选」的也可能是它真正需要的）。"
            )
        chat_lines = [
            f"- {item.get('name') or item.get('user_id')}: {_one_line(item.get('text'), 60)}"
            for item in list(recent_chat or [])[-6:]
        ]
        prompt = (
            f"工具名：{tool_name}\n"
            f"工具说明：{tool_description or '（无）'}\n"
            f"参数定义：\n{param_text}\n\n"
            f"她的意图：{intent}\n"
            + ("\n最近聊天（仅供参考）：\n" + "\n".join(chat_lines) if chat_lines else "")
            + (
                "\n\n上一个工具返回的内容（参数要用的信息从这里面找）：\n"
                + _one_line(previous_results, 1200)
                if previous_results
                else ""
            )
            + (
                "\n\n上一次调用失败的原因（照着补齐参数）：\n" + _one_line(error_hint, 300)
                if error_hint
                else ""
            )
            + (f"\n\n{extra_rules.strip()}" if extra_rules.strip() else "")
            + "\n\n请输出参数字典（JSON）。"
        )
        return system, prompt

    def build_tool_choice_prompt(
        self,
        *,
        tools: list[dict[str, str]],
        intent: str,
        recent_chat: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str]:
        """一个动作挂了多个工具、且用法是「智能选择」时用（返回 system, user）。

        选择与补参数合并成一次调用：模型同时给出用哪个工具、以及它的参数。
        """

        system = (
            "你是一个工具选择器。用户会给你几个候选工具的定义和一句意图，"
            "你要挑出**最合适的那一个**，并给出调用它需要的参数。"
            "只输出一个 JSON 对象，格式：{\"tool\": \"工具名\", \"params\": {...}}；"
            "不要解释、不要 Markdown；参数无法判断就省略，不要编造。"
            "候选里没有合适的也要挑一个最接近的，不要自己发明工具名。"
        )
        blocks = []
        for item in tools:
            blocks.append(
                f"### {item.get('name')}\n"
                f"说明：{item.get('description') or '（无）'}\n"
                f"参数定义：\n{item.get('param_text') or '（无参数）'}"
            )
        chat_lines = [
            f"- {item.get('name') or item.get('user_id')}: {_one_line(item.get('text'), 60)}"
            for item in list(recent_chat or [])[-6:]
        ]
        prompt = (
            "候选工具：\n\n"
            + "\n\n".join(blocks)
            + f"\n\n她的意图：{intent}\n"
            + ("\n最近聊天（仅供参考）：\n" + "\n".join(chat_lines) if chat_lines else "")
            + "\n\n请输出 {\"tool\": ..., \"params\": {...}}。"
        )
        return system, prompt

    def build_search_gap_prompt(
        self,
        *,
        topic: str,
        known: list[str],
        date_text: str = "",
        limit: int = 2,
    ) -> tuple[str, str]:
        """这一轮查回来的东西不够时，让辅助模型再想几个该补查的角度（返回 system, user）。"""

        system = (
            "你在帮一个角色补全联网检索的查询词。她刚才按一个主题查过一轮，"
            "现在需要你判断还缺什么，并给出一两条新的查询词。"
            "只输出一个 JSON 对象，格式：{\"queries\": [\"查询词1\", \"查询词2\"]}；"
            "不要解释、不要 Markdown；如果已经够了就输出 {\"queries\": []}。"
        )
        known_lines = "\n".join(f"- {_one_line(item, 80)}" for item in known[:8])
        prompt = (
            f"她要查的主题：{topic or '（没有写明）'}\n"
            + (f"今天的日期：{date_text}\n" if date_text else "")
            + "# 刚才查到的结果标题\n"
            + (known_lines or "（什么都没查到）")
            + "\n\n# 要求\n"
            f"1. 最多给 {max(1, int(limit))} 条查询词，每条不超过 30 字，要能当搜索框里的关键词用；\n"
            "2. 换角度、换关键词，不要和刚才查到的内容重复；\n"
            "3. 只需要补充关键信息（时间、地点、具体对象、官方来源）时给查询词；\n"
            "4. 已经够回答主题了就输出空列表。\n\n"
            "请输出 {\"queries\": [...]}。"
        )
        return system, prompt

    def build_search_continue_prompt(
        self,
        *,
        topic: str,
        asked: list[str],
        points: list[str],
        date_text: str = "",
        limit: int = 2,
    ) -> tuple[str, str]:
        """检索循环里"够了吗、还缺什么"的判断（返回 system, user）。

        这个判断交给**主模型**：它才知道手上这些材料够不够回答、还差哪一块。
        只输出 JSON：``{"done": true}`` 或 ``{"done": false, "queries": ["…"]}``。
        """

        system = (
            "你在判断「手上这些检索结果够不够回答问题」。"
            "只输出一个 JSON 对象：够了就 {\"done\": true}；"
            "不够就 {\"done\": false, \"queries\": [\"新的查询词\", …]}。"
            "不要解释、不要多余字段。"
        )
        asked_text = "、".join(f"「{_one_line(item, 24)}」" for item in asked[:6]) or "（还没查过）"
        point_lines = "\n".join(
            f"{index}. {_one_line(item, 120)}" for index, item in enumerate(points[:8], 1)
        )
        prompt = (
            f"要回答的主题：{topic or '（没写明）'}\n"
            + (f"今天的日期：{date_text}\n" if date_text else "")
            + f"\n已经查过的词：{asked_text}\n"
            + f"\n# 现在手上的结果\n{point_lines or '（什么都没查到）'}\n\n"
            "# 要求\n"
            "1. 已经有能回答主题的材料，就输出 {\"done\": true}；\n"
            "2. 下面这几种都算**不够**，要给新的查询词：\n"
            "   - 结果基本是首页 / 栏目页 / 导航页（读了也没有正文）；\n"
            "   - 主题要的是具体信息（发布日期、版本号、数字、结论），材料里却没有；\n"
            "   - 只有别人转述或第三方站点，没有官方公告。\n"
            f"   新查询词最多 {max(1, int(limit))} 条，要比上次更精确"
            "（例如补上「公告 / 官网 / 具体版本号 / 年份」），不要重复上面查过的；\n"
            "3. 只是结果不够完美、但已经能说清一件事，就算够了（不要没完没了地查）。"
        )
        return system, prompt

    def build_search_topic_prompt(
        self,
        *,
        where: str,
        state_hint: str,
        chat_lines: list[str] | None = None,
        persona_text: str = "",
    ) -> tuple[str, str]:
        """规则触发检索、她自己又没写想查什么时，让她自己想一句（返回 system, user）。

        比固定主题好在她会跟着此刻的处境和群里的话题走，而不是每次都搜同一个"今日热点"。
        """

        system = (
            "你是这个角色本人。用第一人称、一句话说清你现在想上网查什么。"
            "只输出这一句话，不要解释、不要加引号、不要罗列多个主题。"
        )
        lines = [f"- {item}" for item in (chat_lines or []) if str(item).strip()]
        prompt = (
            (f"# 你是谁\n{_one_line(persona_text, 400)}\n\n" if persona_text else "")
            + f"# 你此刻\n你在 {where or '某个地方'}；{state_hint}\n\n"
            + ("# 群里最近在聊\n" + "\n".join(lines) + "\n\n" if lines else "")
            + "# 要求\n"
            "1. 一句话，20 字以内，具体到能当搜索话题用（例如「今天有什么有意思的科技新闻」）；\n"
            "2. 只查一件事，不要写成「新闻、天气、比分」这种罗列；\n"
            "3. 群里正在聊的话题优先，没有就按你自己的兴趣来；\n"
            "4. 只输出这句话。"
        )
        return system, prompt

    def build_search_digest_prompt(
        self,
        *,
        topic: str,
        materials: list[str],
        limit: int = 6,
        date_text: str = "",
    ) -> tuple[str, str]:
        """把检索回来的材料压成"要点 + 编号"（返回 system, user）。

        给主模型的是要点而不是整篇原料：省 token，也让她不容易"没看清就再查一遍"。
        """

        system = (
            "你在整理检索到的资料。把材料压成几条要点，供另一个模型直接引用。\n"
            "只输出整理结果，不要解释、不要客套、不要 Markdown 标题。\n"
            "格式：\n"
            "结论：<一句话回答主题：材料里有什么就说什么>\n"
            "1. <要点，40 字以内>\n"
            "2. <要点>\n"
            "…最多 "
            f"{max(1, int(limit))} 条。要点末尾用（N）标出它来自第几条材料。\n"
            "规则：\n"
            "- 只写材料里出现过的事实，不要用常识补、不要编数字和时间；\n"
            "- **材料里有多少就写多少**：哪怕只是标题、栏目名、一句话摘要，也照样列出来；\n"
            "- 都不要写「材料里没有直接答案」这种空结论：真有缺口，就在结论里说清"
            "「材料只提到 X，没有 Y」，别一句话把整批材料否掉；\n"
            "- **结论那行必须先给答案**：材料里有答案就直接写答案，不要先写「未提及」再补；\n"
            "- 关键事实（完结没完结、日期、版本号、数字）**照抄材料里的用词**，别改写成"
            "「可能 / 据说 / 大概」；\n"
            "- 材料之间说法不一致时（一处写已完结、一处写连载中），结论里把两种都写出来并"
            "标出来源编号（N），不要自己挑一个；\n"
            "- 重复的合并成一条；和主题无关的不要写；\n"
            "- 材料里带日期/时间的，**越新越可信**：同一件事新旧说法不同就按新的写，"
            "并注明「按最新消息」；完全没日期的材料要小心用。"
        )
        blocks = "\n".join(
            f"{index}. {_one_line(item, 1000)}" for index, item in enumerate(materials, 1)
        )
        prompt = (
            f"要回答的主题：{topic or '（没写明）'}\n"
            + (f"今天的日期：{date_text}\n" if date_text else "")
            + f"\n# 材料\n{blocks}\n\n请按格式输出。"
        )

        return system, prompt

    def build_search_answer_prompt(
        self,
        *,
        topic: str,
        materials: list[str],
        limit: int = 6,
        date_text: str = "",
    ) -> tuple[str, str]:
        """标准档一次调用：既判断"材料够不够"，又把材料压成要点（用户 m9693）。

        以前标准档要两次模型调用（先问够不够、再压缩），就是 4~8 秒。
        合起来之后：够用就一次拿全，不够才多一轮补查。
        """

        system = (
            "你在整理检索到的资料，同时判断它还缺什么。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown、不要代码块：\n"
            '{"enough": true, "gaps": [], "digest": "结论：…\n…\n1. …（1）\n2. …（2）"}'
            "digest 的写法：\n"
            "- 第一行必须是「结论：」加一句直接回答；\n"
            "- 之后是编号要点，每条 40 字以内，末尾用（N）标出它来自第几条材料；\n"
            f"- 最多 {max(1, int(limit))} 条；\n"
            "- 关键事实（完结没完结、日期、版本号、数字）照抄材料里的用词，别写成\n"
            "「可能 / 据说 / 大概」；\n"
            "- 材料之间说法不一致时，结论里两种都写出来并标来源编号；\n"
            "- 材料里带日期的，越新越可信：同一件事新旧说法不同就按新的写。\n"
            "gaps 的写法：\n"
            "- 材料已经够回答，就 enough=true、gaps 空数组；\n"
            "- 还差关键信息，就 enough=false，并给 1~2 个**具体的**检索词\n"
            "（例如「某某 结局 完结」，不要写「再查查」）。\n"
            "- 只是材料少但已经能回答，就当够用（enough=true）。"
        )
        blocks = (
            "\n".join(
                f"{index}. {_one_line(item, 1000)}" for index, item in enumerate(materials, 1)
            )
        )
        prompt = (
            f"要回答的主题：{topic or '（没写明）'}\n"
            + (f"今天的日期：{date_text}\n" if date_text else "")
            + f"\n# 材料\n{blocks}\n\n请输出那个 JSON 对象。"
        )
        return system, prompt

    def build_consolidate_prompt(
        self,
        *,
        persona_text: str = "",
        chat_lines: list[str] | None = None,
        memories: list[str] | None = None,
        profiles: list[str] | None = None,
        pending: list[str] | None = None,
        date_text: str = "",
        mode: str = "full",
        max_items: int = 12,
        nodes: list[tuple[str, str]] | None = None,
    ) -> tuple[str, str]:
        """睡眠整理用的提示词（返回 ``system, user``）。

        ``mode``：``full`` = 整觉整理（消化 + 重组 + 遗忘 + 画像）；
        ``nap`` = 小睡轻整理（只做要点化 + 缩略版 + 一条梦，不动关系与事实）。

        ``nodes``：``(node_id, 名字)`` 列表——写记忆时可选的地点。不给就不出现地点节，
        模型只会留空 node_id（= 全局记忆）。
        """

        system = (
            "你在替一个角色整理她这段时间的经历。她睡着了，梦境与记忆都在重排。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown、不要代码块。\n"
            "规则：\n"
            "- 只写材料里真的发生过的事，**不要编**：数字、时间、人名都必须来自材料；\n"
            "- 用她自己的口吻记下要点（第一人称，像她在回想）；\n"
            "- **记事实必须写绝对日期**（如 2026-10-28）。不许写『明天/昨天/下周』"
            "这类会过期的说法——记忆要过很多天再读，写相对时间等于把\"还没做\"钉死在里面；\n"
            "- 提到具体的人时，用材料里的 QQ 号写进 participants，不要自己造人；\n"
            "- 只输出**改动**：没变的旧记忆不要抄回来；\n"
            "- 证据（evidence）写清材料里那个人原话的一小段，方便以后核对；\n"
            "- 你自己那些普通的回复、寒暄和翻来覆去的解释**不算新事实**，默认不要记；"
            "只有你那句话表达了持续的状态、一个计划、或真正值得记住的经历时才留下，"
            "而且那是你自己的事，要进你自己的状态 / 计划 / 事件，"
            "别包装成关于用户的事实；\n"
            "- digests 里的那一段是**这个人的画像速写**：只写他是谁、怎么说话、喜欢什么、"
            "你们什么关系这类**稳定的特征**，**不要写他最近遇到的事 / 新闻 / 一次性的事件**"
            "（那种事放进 facts 的「近况」，或者留在记忆里）；\n"
            "- 素材里形如「（图片：…）」的是他那条消息里发的图的转述：要写成记忆就写清**是什么东西**（物件、场景、上面的字），"
            "别概括成「他发了张图」——以后她只能靠这几个词想起来；\n"
            "- talk 只放**今天听到、以后能当谈资**的具体事（最多 3 条，每条 40 字以内）："
            "要有人做了什么、有什么结果；每条都给 quote（材料里那句原话的一小段），"
            "quote 对不上材料就别写——那是以后要往外说的素材，宁可少一条；\n"
            "- 关系可以升也可以降：该升级就写升级，你自己想清楚了也可以写降级"
            "（朋友退回群友、恋人退回朋友、甚至翻脸）——同类关系（群友 / 朋友 / 闺蜜 / "
            "男友 / 女友）她身上只会留最新那条，旧的那条自动变成「曾经」，所以"
            "**写你现在真实的想法**就行；降级同样要有原话当证据。\n"
            "- 新记忆可以带一个可选的 `node_id`：**只有**材料里真的提到某个地点、"
            "而且它就在下面「她可能待过的地方」那几行里时才填，用场地的 id；"
            "拿不准就写空字符串——**留空 = 全局记忆**，她走到哪个地点都想得起来；"
            "填错地点反而会让她在别处想不起来，比留空更糟。\n"
            "- **同一件事，后面的事实覆盖前面的计划**：上面记忆清单里如果有两条在说同一件事、"
            "而且是「先的计划 / 旧的说法」和「后的事实 / 新的说法」，就把旧的写进 supersede："
            '`{"old": 旧记忆的 id, "by": 新记忆的 id, "why": "一句话"}`。算的情况：'
            "计划 → 完成或取消（「明天要去体检」→「今天下午体检完了」）、"
            "A 单位 → B 单位、住址变更、关系变更（男友 → 老公）。"
            "**两条都必须出现在上面的记忆清单里、而且真的是同一件事**；"
            "只是同一类（喜欢猫 / 喜欢狗）、不同的人、或者你自己拿不准，就**不要填**。"
            "旧的不会删掉，只是退成「旧说法」，以后她说「以前」才想得起来。"
        )
        chat = "\n".join(f"- {item}" for item in (chat_lines or [])[:400])
        # 旧记忆窗口跟整理侧一致（memory.consolidate_memory_window，默认 240）：
        # 以前这里又卡一道 120，等于候选池白扩了。
        old = "\n".join(f"- {item}" for item in (memories or [])[:240])
        people = "\n".join(f"- {item}" for item in (profiles or [])[:40])
        todo = "\n".join(f"- {item}" for item in (pending or [])[:20])
        places = "\n".join(
            f"- {str(name or node_id)}（id: {node_id}）"
            for node_id, name in (nodes or [])[:40]
        )
        if mode == "nap":
            schema = (
                "{\n"
                '  "notes": [{"text": "一句话要点", "node_id": "", '
                '"participants": ["QQ号"], '
                '"emotion": "心情词", "context": "当时的原话"}],\n'
                '  "digests": {"QQ号": "这个人的画像速写（40 字内）"},\n'
                '  "dream": "她做了一个什么样的梦（一两句，可以荒诞一点）"\n'
                "}"
            )
        else:
            schema = (
                "{\n"
                '  "memories": [{"text": "要点（一句话）", "node_id": "", '
                '"context": "当时的原话", '
                '"participants": ["QQ号"], "emotion": "心情词", "weight": 0.6, '
                '"keywords": ["关键词"], "review_in_days": 3}],\n'
                '  "merge": [{"keep_id": 12, "drop_ids": [13, 14], "text": "合并后的一句"}],\n'
                '  "supersede": [{"old": 12, "by": 13, "why": "一句话：为什么旧的那条作废"}],\n'
                '  "facts": [{"user_id": "QQ号", "kind": "喜好|厌恶|习惯|基本信息|关系|约定|近况", '
                '"text": "关于他的事", "time_phrase": "可选：如明天/下周三", '
                '"evidence": "他的原话", "confidence": 0.8}],\n'
                '  "relations": [{"user_id": "QQ号", "type": "主人|男友|朋友|闺蜜|家人|讨厌的人…", '
                '"asserted_by": "她的判断|他自称", "evidence": "原话", "confidence": 0.8}],\n'
                '  "digests": {"QQ号": "这个人的画像速写（40 字内）"},\n'
                '  "affinity": [{"user_id": "QQ号", "delta": 1, "reason": "为什么"}],\n'
                '  "forget": [{"id": 31, "text": "折叠成一句要点", "reason": "为什么可以忘掉"}],\n'
                '  "talk": [{"summary": "今天听到、以后能当谈资的一件事（40 字内，'
                '谁做了什么、结果怎样）", "quote": "材料里那句原话的一小段"}],\n'
                '  "dream": "可选：她做了一个什么样的梦"\n'
                "}"
            )
        user = (
            (f"# 她是谁\n{_one_line(persona_text, 400)}\n\n" if persona_text else "")
            + (f"今天是 {date_text}。\n\n" if date_text else "")
            + f"# 这段时间发生的事（原始记录）\n{chat or '（这段时间没人说过话）'}\n\n"
            + (f"# 她现在的记忆（可以合并 / 改写 / 折叠）\n{old}\n\n" if old else "")
            + (f"# 她现在认识的人\n{people}\n\n" if people else "")
            + (
                f"# 她可能待过的地方（写 node_id 时只能从这里挑，id 照抄）\n{places}\n\n"
                if places
                else ""
            )
            + (f"# 还挂着的事（约定 / 没做完的）\n{todo}\n\n" if todo else "")
            + "# 要输出的 JSON\n" + schema + "\n\n"
            + f"最多给 {max(1, int(max_items))} 条新要点；没有可整理的就输出空对象 {{}}。"
        )
        return system, user

    def _event_pronoun(self, pronoun: str = "") -> str:
        """事件提示词里统一使用的人物代词（兼容 SimpleNamespace 桩调用）。"""

        explicit = str(pronoun or "").strip()
        if explicit:
            return explicit
        world = getattr(self, "world", None)
        gender = getattr(world, "gender", None) if world is not None else None
        return pronoun_for(gender) if gender else "她"

    def build_event_package_prompt(
        self,
        *,
        persona_brief: str,
        scene_line: str,
        state_line: str,
        thread_digest: str = "",
        recent_titles: list[str] | None = None,
        red_lines: list[str] | None = None,
        seed: str = "",
        tier: str = "small",
        recent_memories: list[str] | None = None,
        genre: dict[str, Any] | None = None,
        genre_scale: str = "",
        chat_summary: str = "",
        current_action: str = "",
        recent_hooks: list[str] | None = None,
        time_line: str = "",
        weather_line: str = "",
        retry_feedback: str = "",
        pronoun: str = "",
    ) -> tuple[str, str]:
        """让打杂模型编一件角色身边发生的事（返回 system, user）。

        按 ``tier`` 裁剪 JSON 字段与规则，注入此刻时段/天气及质检重试反馈，
        并跟随角色性别代词保持视角一致。
        """

        p = self._event_pronoun(pronoun)
        _tier_key = str(tier or "small").strip().lower()
        if _tier_key not in ("micro", "small", "big"):
            _tier_key = "small"

        tier_note = {
            "micro": f"微事件：只影响{p}自己的状态，不需要做选择（不输出 options）。",
            "small": f"小事件：{p}要做个选择，给 2~3 个选项。",
            "big": f"大事件：影响比较大，{p}可能需要找人商量，给 2~3 个选项。",
        }[_tier_key]

        if _tier_key == "micro":
            json_template = (
                "{\n"
                '  "title": "这件事的短标题（8 字以内）",\n'
                f'  "scene": "一句话：{p}此刻在哪、在做什么",\n'
                f'  "lead": "一句话：这件事是从哪儿来的（{p}本来在做什么 / 什么东西先有了动静 / '
                '谁先开的口）——不依赖上下文就能读懂",\n'
                f'  "place_name": "这件事发生在哪（优先写{p}此刻所在的地名；只有顺着当前动作或最近聊天明显指向别处时，才写别处）",\n'
                '  "hook": "一句话：发生了什么（具体、有画面，不要抽象）",\n'
                '  "tier": "micro",\n'
                '  "mode": "real|imagined",\n'
                '  "outcome": "直接发生的结果（一句话，具体）",\n'
                '  "effects": {"valence": -0.02},\n'
                '  "abilities": {"dexterity": -0.01},\n'
                f'  "memory": "{p}自己会以第一人称「我」记住的一句话（可以留空）"\n'
                "}\n"
            )
            tier_rules = (
                f"- 只写{p}当下碰到的一点小波澜或小体验：不用拆选项，直接写出 `outcome`、`effects`、`abilities`；\n"
                "- abilities 只能从 stamina（体力）/ wits（智力）/ dexterity（灵巧）/ "
                "composure（心性）里选，幅度保持微小（±0.02 以内）；\n"
                "- effects 只改受影响的项（valence/affect/energy/loneliness/curiosity/boredom），"
                "同样保持微小（±0.05 以内）；\n"
            )
        else:
            if _tier_key == "big":
                escape_note = (
                    "- 最多留一个「先躲开」，**不许给「全身而退」的路**：大事件没有"
                    "「不管就没事了」这种选项；躲开的那一条也要在 risk 里写清代价"
                    f"（这事会找上门 / 机会就没了 / 对方记恨{p}）；\n"
                    "- **必须带来真实的冲突、风险或两难**（不要写成轻松顺遂、皆大欢喜的好事）："
                    f"{p}必须承受压力或代价；凡事涉纠葛、判断会分岔的，鼓励设成 `need_intervene` 向人求助；\n"
                )
                escape_option = (
                    '              {"desc": "换个更稳的做法", "abilities": ["composure"],'
                    ' "risk": "…"}],\n'
                )
            else:
                escape_note = (
                    "- 选项里要有一个「先放一放」的退路（no_check: true），"
                    "但它的 risk 也要写清代价（事情黄了、机会没了）；\n"
                    "- **要写具体麻烦、卡壳、失误、冲突或两难取舍**（例如东西被浪冲走、设备卡住、被路人纠缠、两头为难），"
                    "**禁止写成毫无压力的纯正面小确幸**（纯放松或偶遇好评留给 `micro` 微事件）；"
                    "遇到拿不准或有人帮忙会更好的情况，鼓励设为 `need_intervene`；\n"
                )
                escape_option = (
                    '              {"desc": "先不管，去干别的", "no_check": true,'
                    ' "risk": "…"}],\n'
                )

            json_template = (
                "{\n"
                '  "title": "这件事的短标题（8 字以内）",\n'
                f'  "scene": "一句话：{p}此刻在哪、在做什么",\n'
                f'  "lead": "一句话：这件事是从哪儿来的（{p}本来在做什么 / 什么东西先有了动静 / '
                '谁先开的口）——不依赖上下文就能读懂",\n'
                f'  "place_name": "这件事发生在哪（优先写{p}此刻所在的地名；只有顺着当前动作或最近聊天明显指向别处时，才写别处）",\n'
                '  "hook": "一句话：发生了什么（具体、有画面，不要抽象）",\n'
                f'  "stake": "这件事要是没成，{p}会失去什么（一句话、具体、不超过 30 字）",\n'
                '  "stake_kind": "energy|relation|item|opportunity|none",\n'
                f'  "tier": "{_tier_key}",\n'
                '  "kind": "solo|need_intervene",\n'
                '  "mode": "real|imagined",\n'
                '  "span": "scene|hours|days",\n'
                '  "exclusivity": "ambient|exclusive",\n'
                '  "difficulty": 0.5,\n'
                '  "critical": false,\n'
                f'  "options": [{{"desc": "{p}会怎么处理（写动作，别写台词）",\n'
                '               "abilities": ["wits"],\n'
                f'               "risk": "这个做法要是没成，{p}会失去什么（≤15 字）"}},\n'
                '              {"desc": "另一个做法", "abilities": ["dexterity"], "risk": "…"},\n'
                + escape_option
                + '  "followup": {"success": "如果成了，下一步会怎样",\n'
                '               "fail": "如果没成，会怎样"},\n'
                f'  "memory": "{p}自己会以第一人称「我」记住的一句话（可以留空）"\n'
                "}\n"
            )
            tier_rules = (
                "- abilities 只能从 stamina（体力）/ wits（智力）/ dexterity（灵巧）/ "
                "composure（心性）里选；\n"
                + escape_note
                + "- **少写卖惨，多写生活翻车/荒诞两难**：与其写「好冷好可怜」，不如写「盐放多了半袋」「多找了二十块钱懒得走回去」「键盘进水不知道还能不能开机」这类接地气、群友会乐呵接茬的事；\n"
                + "- difficulty 是这件事本身的难度：0.2 很轻松，0.5 得费点劲，0.8 相当棘手；\n"
                f"- critical 只有在这件事**危险、突发失控或紧急、{p}得马上处理**时才填 true"
                "（例如水杯打翻撒到电脑上、锅烧糊冒烟、东西掉水沟或碎了一地、被人跟着、正在下大雨回不去、屋里进了一只大虫子）；\n"
                "- span 是这件事要拖多久：**这一回合里就能收尾**的写 scene；"
                "要拖上几个钟头（等一趟车、陪人排一次队、做一顿费事的饭）写 hours；"
                "要跨天才完（等一个回信、等零件寄到、一件件收拾旧东西）写 days；拿不准就写 scene；\n"
                f"- exclusivity 只有在这件事**会占满{p}全部心思、别的事都插不进来**时才写 exclusive"
                "（例如正在处理一场急事、正在跟人谈一件要紧的事）；顺路碰上、随手做掉的小事一律 ambient；\n"
                f"- 涉及判断、涉及别人、结果会分岔的事用 need_intervene（{p}会开口找人商量）；\n"
                f"- **stake 是{p}真会失去的东西**（≤30 字）：别写「一切」「尊严」「很重要」这种套话；\n"
                f"- **每个选项都要写 risk**（≤15 字）：这个做法没成会失去什么，要跟 stake 对得上，别所有选项都写同一句；\n"
                f"- **stake_kind 必须归类**：energy（耗体力）/ relation（伤关系）/ "
                "item（丢坏东西）/ opportunity（错过机会）/ none（说不清）；没成时系统按此扣代价；\n"
            )

        common_rules = (
            "- 事件必须符合此刻的时段与天气（大晴天不要写突然被雨淋，大白天不要写走夜路、夜市或末班地铁）；\n"
            f"- 只有发生在想象、游戏、剧情里的事才用 mode: imagined（{p}的实际位置不变）；\n"
            f"- **地点自洽**：优先写在{p}此刻所在的地点，只能使用这里本来就有的东西和设施；"
            f"只有顺着{p}此刻正在做的事或最近聊天，事情才可发生在别处并把 place_name 写成那个别处；\n"
            "- **人物指代要清晰**：出现别人时，必须是场景里的具体角色（店员、邻居、同事、路人…）并写明是谁；"
            f"**禁止**写「对方」「他」「你」做了某事——那会让{p}误以为是正在聊天的群友做的；\n"
            f"- **lead 和 hook 分工**：lead 写清来路（{p}本来在做什么 / 什么先有了动静，优先接上"
            f"{p}手头正在做的事，并明说出来因为群里看不见系统动作），hook 只写这一刻发生了什么，"
            "两条不许互相复述，不要写「不知怎么的」「莫名其妙」；\n"
            "- **一件小事只写一个细节**：不要用「先…然后…」把两件事串成因果总结；"
            "题材里给的例子只是方向，禁止照抄物件、人物或地点；\n"
            f"- **memory 是唯一用第一人称「我」写的字段**：写事实（在哪、发生了什么、怎么处理、结果），"
            "不要写成经验或教训（不要出现「应该」「下次要」）；\n"
            f"- 不要写{p}的台词，也不要提到「选项」「判定」「概率」。"
        )

        system = (
            f"你在给一个角色编一件{p}身边刚发生的事。可以是一件小事，"
            "也可以是一件需要认真对待的事——不是任务、不是剧情大纲、不是命题作文。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown 代码块。\n"
            "输出格式：\n"
            + json_template
            + "规则：\n"
            f"- {tier_note}\n"
            + tier_rules
            + common_rules
        )
        if genre:
            name = str(genre.get("name") or "").strip()

            def _values(value: Any) -> list[str]:
                if isinstance(value, (list, tuple)):
                    parts = [str(item) for item in value]
                else:
                    parts = re.split(r"[|｜、;；\n]+", str(value or ""))
                return [str(item).strip() for item in parts if str(item).strip()]

            examples = _values(genre.get("examples"))
            system += "\n题材要求（这一件必须编在这个题材里，不要跑回别的小事）：\n"
            system += f"- 题材：{name or '日常'}\n"
            if examples:
                system += (
                    "- 可以参考的方向（**只是方向，禁止照抄**：里面的物件、人物、地点都要换新的）：\n"
                    + "\n".join(f"  · {item}" for item in examples)
                    + "\n"
                )
            places = _values(genre.get("places"))
            if places:
                system += (
                    f"- 通常发生在：{'、'.join(places)}"
                    f"（**优先就地改编在{p}此刻所在的地点**；只有当前动作或聊到的事明确指向别处时，才改写到别处）\n"
                )
            cast = _values(genre.get("cast"))
            if cast:
                system += (
                    f"- 可能在场的人：{'、'.join(cast)}"
                    "（要写清具体是谁，别用「他」「对方」）\n"
                )
            stakes = _values(genre.get("stakes"))
            if stakes:
                system += (
                    f"- 可能失去的东西：{'、'.join(stakes)}"
                    "（stake 从这里挑一个具体的，别写「一切」「尊严」）\n"
                )
            if genre_scale.strip():
                system += f"- 尺度：{genre_scale.strip()}\n"
        blocks = [
            f"# {p}是谁（摘要）\n"
            f"{persona_brief or '（没有人设摘要，按常识演一个普通角色）'}"
        ]
        if state_line:
            blocks.append(f"# {p}此刻\n{state_line}")
        if current_action:
            blocks.append(f"# {p}此刻正在做什么（新事件要接得上这里）\n{current_action}")
        if chat_summary:
            blocks.append(
                f"# {p}最近在聊什么（新事件可以接着这个话题，别硬凑）\n"
                + str(chat_summary).strip()[-400:]
            )
        time_weather_lines = [
            str(item).strip()
            for item in (time_line, weather_line)
            if str(item or "").strip()
        ]
        if time_weather_lines:
            blocks.append(
                "# 此刻时间与天气（事件必须符合这个时段和天气）\n"
                + "\n".join(time_weather_lines)
            )
        scene_text = str(scene_line or "").strip()
        if scene_text.startswith("你在【"):
            scene_text = f"{p}在【" + scene_text[len("你在【"):]
        if scene_text:
            blocks.append(f"# 场景\n{scene_text}")
        if thread_digest:
            blocks.append(f"# 这件事的来龙去脉（新事件要跟它接得上）\n{thread_digest}")
        if recent_titles:
            blocks.append(
                "# 最近已经发生过（不要重复这些）\n"
                + "\n".join(f"- {item}" for item in list(recent_titles)[:10])
            )
        if recent_hooks:
            blocks.append(
                "# 最近已经发生过的画面（标题会被改写，这些才是最容易被重复的，换个画面）\n"
                + "\n".join(f"- {item}" for item in list(recent_hooks)[:5])
            )
        if recent_memories:
            blocks.append(
                f"# {p}最近的记忆（可以当素材，别硬凑）\n"
                + "\n".join(f"- {item}" for item in list(recent_memories)[:4])
            )
        if red_lines:
            blocks.append(
                "# 不要生成这些\n" + "\n".join(f"- {item}" for item in list(red_lines))
            )
        if seed:
            blocks.append(f"# 这次要编的方向（用户指定的，必须照着来）\n{seed}")
        if str(retry_feedback or "").strip():
            blocks.append(
                "# 上一稿未通过质检，请针对以下问题修正后再输出\n"
                + str(retry_feedback).strip()
            )
        blocks.append("请按上面的 JSON 格式输出这一件事。")
        return system, "\n\n".join(blocks)

    def build_event_decision_prompt(
        self,
        *,
        persona_text: str,
        title: str,
        hook: str,
        options: list[str],
        state_line: str = "",
        ability_line: str = "",
        suggestions: str = "",
        second_round: bool = False,
        scene_note: str = "",
        action_lines: str = "",
        observations: str = "",
        act_rounds_left: int = 0,
        session_directory: str = "",
        stake: str = "",
        tier: str = "",
        failures: str = "",
        trust_block: str = "",
    ) -> tuple[str, str]:
        """角色自己的抉择（返回 system, user，全程统一第二人称「你」）。"""

        persona = (persona_text or "").strip()
        stake_text = str(stake or "").strip()
        failures_text = str(failures or "").strip()
        big_event = str(tier or "").strip().lower() == "big"
        risk_note = (
            "- 这件事**没有「不管就没事了」的退路**：最稳的那条做法也要付代价，"
            "别挑最省事的；\n"
            if big_event
            else "- 想保本就选「先放一放」，但要记住：放下的也要付代价（机会没了、事情凉了）；\n"
        )
        system = (
            (persona + "\n\n" if persona else "")
            + "你现在没在跟人聊天，而是自己遇上了一件事，得决定怎么办。\n"
            "用你自己的性格和习惯来选，别当老实人，也别为了稳妥一律挑最保守的。\n"
            "但你也不是赌徒：会让你失去要紧东西的做法，先掂量代价再决定要不要赌。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown。\n"
            "先判断：现在就拿主意（phase=\"decide\"），还是先去做点什么再决定"
            "（phase=\"act\"，比如查一下、试一下——只有在给了「可以先用它做点什么」的时候才能这么写）。\n"
            "输出格式：\n"
            "{\n"
            '  "phase": "decide",\n'
            '  "pick": 1,\n'
            '  "reason": "一句你为什么这么选（给自己看的，不会发出去）",\n'
            '  "ask_help": false,\n'
            '  "send_to": "这件事想说给哪个会话听（见「你能说话的地方」）；不说就留空",\n'
            '  "say": {\n'
            '    "plan": [{"text": "这会儿你想说的一句（也可以不写）", "delay": 0}]\n'
            "  }\n"
            "}\n"
            "要先用一个动作时改成：\n"
            '{"phase": "act", "reason": "为什么先做这个",'
            ' "actions": [{"type": "动作 id", "intent": "你想用它做什么"}],'
            ' "say": {"plan": [{"text": "可以顺手说一句，也可以不写"}]}}\n'
            "规则：\n"
            "- phase=act 时只写 actions（最多一个动作）和可选的一句 say；"
            "动作的结果会交回给你，那时你再来拿主意——所以别在同一轮里又写 pick；\n"
            "- pick 是上面的选项编号（从 1 开始）；你要是想出了更好的做法，"
            '改用 "desc": "你的做法" 写清楚，并给出 "abilities"；\n'
            "- say 里写的是「这会儿想说的那一句」，**不是预先写好的台词**："
            "结果还没出来，所以别写「办成了」或者「没办成」两种版本，"
            "等这件事的结果落定之后，系统会把已经发生的事交回给你，再让你说；\n"
            "- say 里的话要像在群里随口讲的（只说一句、带你的语气、可以带情绪），"
            "不要用「先…然后…」把两件事串成因果总结；"
            "**群里没人知道你刚遇上了什么**：别只写一句反应，用半句话把前因带上"
            "（「刚有人想拿我当免费传话筒，哪有这种好事」比「我又不是跑腿的」清楚得多），"
            "也别把事件标题原样当名词念；\n"
            "- 不要写成旁白、不要报流水账、不要提「选项」「判定」「概率」这类词；\n"
            "- delay 是隔几秒再发下一条（0~10 秒）；\n"
            "- **reason 要写清你怕失去什么、值不值这个代价**，"
            "不许写成「这样最稳」这种空话；选之前先看每个选项的 risk，"
            "那是这个做法真会让你失去的东西；\n"
            + risk_note
            + (
                "- 你在这类事上栽过（见下面「你最近在这类事上栽过」）："
                "同样的坑别踩第二次，也别装作没发生过；\n"
                if failures_text
                else ""
            )
            + "- plan 里最多放一条；多写的会被丢掉，只留第一条；\n"
            "- 这件事要是需要找人商量，把 ask_help 设为 true；能自己搞定就别麻烦别人；\n"
            "- send_to 是你说话的地方（哪几个群 / 私聊都是你，只是地方不同）："
            "想跟谁说话、想跟谁商量，就写那儿；留空就留在你现在待的地方。"
            + (
                "\n- 不要再调动作了：这一轮直接给 pick。"
                if action_lines and act_rounds_left <= 0
                else ""
            )
        )
        blocks = [f"# 你遇上的事：{title}\n{hook}"]
        if state_line:
            blocks.append(f"# 你此刻\n{state_line}")
        if ability_line:
            blocks.append(ability_line)
        if options:
            blocks.append("# 你能想到的做法\n" + "\n".join(options))
        if stake_text:
            # 让你在选之前知道自己在赌什么：这句就是"畏惧"的来源，不是装饰。
            blocks.append(
                "# 你输不起的东西（这件事要是没成，这样东西就真的没了）\n" + stake_text
            )
        if failures_text:
            blocks.append("# 你最近在这类事上栽过\n" + failures_text)
        if action_lines:
            blocks.append(
                "# 可以先用它做点什么（用动作去查清楚、或先做点准备）\n"
                + action_lines
                + (
                    "\n每一轮只挑一个。它的结果会交回给你，你再判断这件事怎么办。"
                    if act_rounds_left > 0
                    else "\n（这一轮已经不能再调了，直接拿主意。）"
                )
            )
        if observations:
            blocks.append(
                "# 你刚才做的事、拿到的结果（用来判断这件事怎么办，不用跟人复述格式）\n"
                + observations
            )
        if str(trust_block or "").strip():
            blocks.append(str(trust_block).strip())
        if suggestions:
            blocks.append("# 群里刚有人回了话（不一定要听，自己判断）\n" + suggestions)
        if session_directory:
            blocks.append(session_directory)
        if scene_note:
            blocks.append("# 关于场景\n" + scene_note)
        blocks.append(
            "# 现在做决定\n"
            + (
                "上面这些是群友给的主意。你可以采纳、可以挑一条、也可以全不听，"
                "真拿不准就挑一个你觉得最靠谱的。"
                if second_round
                else "按你的性格挑一个做法，或者自己写一个。"
            )
            + "只输出 JSON。"
        )
        return system, "\n\n".join(blocks)

    def build_event_settle_prompt(
        self,
        *,
        title: str,
        hook: str,
        desc: str,
        tier_label: str,
        state_line: str = "",
        suggestions_digest: str = "",
        next_step_hint: str = "",
        fail_menu: list[str] | None = None,
        must_continue: bool = False,
        pronoun: str = "",
    ) -> tuple[str, str]:
        """结算：这件事到底怎么样了（返回 system, user）。

        这一步**不写台词**——台词是主模型的事。这里只产出事实、数值变化和有没有后续。
        """

        p = self._event_pronoun(pronoun)
        fail_block = ""
        menu = [str(item) for item in list(fail_menu or []) if str(item).strip()]
        if menu:
            fail_block = (
                "- 「没成」不等于「受伤」：下面这些才是最常见的没成，每次挑一种，"
                "别一连几次都写成磕了碰了流血了：\n"
                + "\n".join(f"  · {item}" for item in menu)
                + "\n"
            )
        continue_rule = (
            "- 这件事**还没到收尾**：followup 必须写出下一步会发生什么（不能留空）；\n"
            if must_continue
            else ""
        )
        system = (
            "你在给一件事写结果。只输出一个 JSON 对象，不要解释、不要 Markdown。\n"
            "输出格式：\n"
            "{\n"
            '  "outcome": "发生了什么（一句话，具体，别写空话）",\n'
            '  "ability_delta": {"dexterity": -0.02},\n'
            '  "state_delta": {"valence": -0.03, "affect": 0.05},\n'
            '  "new_method": false,\n'
            '  "followup": "如果还有下一步，一句话说明；没有就留空字符串",\n'
            f'  "memory": "{p}以第一人称记下的这件事（可以留空）",\n'
            '  "aftermath": {"kind": "lock_search|lock_photo|lock_move|shaky_typing|visible_scar|none", "hours": 2, "label": "若留下了具体影响才填；没有就写 none"}\n'
            "}\n"
            "规则：\n"
            f"- outcome 必须和「{p}选的做法 + 判定档位」对得上：大成功要写出超预期的好，"
            "勉强成功要带点代价，失败要写出具体损失；\n"
            + fail_block
            + f"- memory 用**第一人称**写{p}经历的这件事（在哪、发生了什么、{p}怎么做、结果如何）："
            "写事实，不要写成经验或建议（不要出现「应该」「下次要」）；\n"
            f"- 失败也要有信息量：写清{p}**知道了什么 / 下次会怎么做**，别只写「没成功」；\n"
            "- ability_delta 每项在 ±0.05 以内，只改真的被这件事影响的项；"
            f"**失败默认不长能力值**——只有{p}这次真学会了一种新做法，才写 "
            '"new_method": true（那也只相当于 +0.01，别指望靠失败变强）；\n'
            + continue_rule
            + "- state_delta 每项在 ±0.1 以内，只写受影响的那几项："
            "affect（心潮：被激起的强度）、valence（心情好坏）、energy（精力）、"
            "loneliness（孤独感）、curiosity（好奇心）、boredom（无聊）；\n"
            "- followup 只在真的还有下文时才写（例如手烫着了得处理一下）；"
            "已经了结就留空；\n"
            "- aftermath 只有在结果真的造成**短时物理限制或显眼痕迹**时才填，没有就写 kind=\"none\"："
            "lock_search=电脑/手机进水断网停电暂不能查资料（≤3h）；"
            "lock_photo=狼狈/镜头坏了暂不方便拍照（≤3h）；"
            "lock_move=下雨被困/东西散了暂走不开（≤2h）；"
            "shaky_typing=烫手/冷手/边收拾边单手打字（≤1.5h）；"
            "visible_scar=创可贴/晾着的电脑/战利品等显眼痕迹（≤48h）；\n"
            "- 不要写台词、不要写旁白、不要提到「判定」「概率」「选项」。"
        )
        blocks = [f"# 这件事\n{title}：{hook}", f"# {p}最后选的做法\n{desc}"]
        blocks.append(f"# 结果档位\n{tier_label}")
        if state_line:
            blocks.append(f"# {p}此刻\n{state_line}")
        if suggestions_digest:
            blocks.append(f"# 群友给过的建议（影响过这件事）\n{suggestions_digest}")
        if next_step_hint:
            blocks.append(f"# 之前的伏笔\n{next_step_hint}")
        blocks.append("请按上面的 JSON 格式输出结果。")
        return system, "\n\n".join(blocks)

    def build_event_speech_prompt(
        self,
        *,
        persona_text: str,
        title: str,
        lead: str = "",
        initial: str = "",
        current: str = "",
        desc: str = "",
        tier_label: str = "",
        outcome: str = "",
        followup: str = "",
        audience: str = "",
        contributions: str = "",
        last_line: str = "",
        revision: int = 0,
        shared: bool = True,
    ) -> tuple[str, str]:
        """结果落定之后的那一句（返回 system, user）。

        阶段 E1：**先提交事实，再说话**。这里给模型的只有已经发生的事，
        它只能照着说，不能改结果、不能添事实；要不要出声也由它自己判断
        （``intent="quiet"`` = 这一幕不吭声）。
        """

        persona = (persona_text or "").strip()
        system = (
            (persona + "\n\n" if persona else "")
            + "这件事的结果已经定了，现在轮到你开口。只输出一个 JSON 对象，"
            "不要解释、不要 Markdown。\n"
            "输出格式：\n"
            "{\n"
            '  "intent": "outcome",\n'
            '  "lines": [{"text": "你要说的话", "delay": 0}]\n'
            "}\n"
            "intent 只能从这些里挑一个：\n"
            "- introduce：刚起头，跟人说你在忙什么；\n"
            "- request：要人搭把手；\n"
            "- clarify：问清楚某件事；\n"
            "- ack：应一声、表示知道了；\n"
            "- progress：还没完，说一句进展；\n"
            "- outcome：说这件事的结果；\n"
            "- quiet：这一幕你不说话（lines 留空）。\n"
            "规则：\n"
            "- **只准说已经发生的事**：不许改结果、不许编还没发生的事、"
            "不许把「打算做」说成「已经做了」；\n"
            "- 话要像在群里随口讲的：只说一条、不超过 60 字，只写一个细节；"
            "不要用「先…然后…」把两件事串成因果总结，也别写成旁白或流水账；\n"
            "- lines 里最多一条；多写的会被丢掉，只留第一条；\n"
            "- 群里的人看不见你此刻在做什么、也不知道你经历了什么：开口第一句先交代"
            "「你本来在干什么 / 手上是什么东西」，再说这件事——点出「来龙去脉」里那个"
            "具体的物、人或者地方；不许从半句话开始，也别把标题原样念出来；\n"
            "- 中间那些幕如果没什么变化，quiet 就好——不是每一幕都值得开口；\n"
            "- 就按你平时说话的口气讲，别套固定的文学句式"
            "（「命运的齿轮」「世事难料」这类开场白一律不要）；\n"
            "- 别提「判定」「概率」「选项」「事件」这类词。"
        )
        lead_text = " ".join(str(lead or "").split())
        hook_text = " ".join(str(initial or current or "").split())
        blocks: list[str] = []
        if lead_text:
            # 来路单独一块：她那句话要能指住这里面的东西，否则就是半句话
            blocks.append(f"# 来龙去脉（你怎么会遇上这件事）\n{lead_text}")
        if hook_text:
            head = f"# 这一刻发生了什么\n{title}：{hook_text}" if title else f"# 这一刻发生了什么\n{hook_text}"
            blocks.append(head)
        elif title:
            blocks.append(f"# 这件事\n{title}")
        if revision:
            blocks.append(f"# 现在演到第 {revision} 幕\n{current or initial}")
        if desc:
            blocks.append(f"# 你选的做法\n{desc}")
        if tier_label:
            blocks.append(f"# 结果档位\n{tier_label}")
        if outcome:
            blocks.append(f"# 已经发生的事（事实，不可更改）\n{outcome}")
        if followup:
            blocks.append(f"# 还没完\n{followup}")
        if contributions:
            blocks.append(f"# 群里人的话（有人帮过你，也可能有没用的）\n{contributions}")
        if audience:
            blocks.append(f"# 这些人知道多少\n{audience}")
        if last_line:
            blocks.append(f"# 你上一幕自己记下的\n{last_line}")
        blocks.append(
            "# 现在\n"
            + (
                "决定这一句要不要说、说什么，按上面的 JSON 输出。"
                if shared
                else "这一幕不会发到群里（只留在你自己的记录里）：可以写，也可以 quiet。"
            )
        )
        return system, "\n\n".join(blocks)

    def build_help_ask_prompt(
        self,
        *,
        persona_text: str,
        title: str,
        hook: str,
        lead: str = "",
        recent_chat: list[dict[str, Any]] | None = None,
        trust_block: str = "",
        urgent: bool = False,
    ) -> tuple[str, str]:
        """她开口求助时说的那一两句（返回 system, user）。

        以前是代码拼一句固定文案，谁遇上什么事都是同一句；这里让她自己说，
        只要求两件事：说清发生了什么、像在群里开口求人（不是播报）。

        ``recent_chat``：你们正在聊的那几句（只在"正聊着"的求助里给）。有了它，
        她可以先把上一句接住、再把话拐到自己这边的事上——用户 2026-11-02：
        "求助应该发给她上下文，这样她自己天然发起转折才不突兀"。
        """

        persona = (persona_text or "").strip()
        chat_lines: list[str] = []
        for item in list(recent_chat or [])[-4:]:
            if not isinstance(item, dict):
                continue
            text = " ".join(str(item.get("text") or "").split())
            if not text:
                continue
            who = str(item.get("name") or item.get("user_id") or "")
            body = text[:60]
            chat_lines.append(f"{who}：{body}" if who else body)
        chat_rule = ""
        if chat_lines:
            if urgent:
                # 突发失控/急事（打翻水杯、锅烧糊等）：允许直接先喊一句急事，不必硬从上文兜圈子
                chat_rule = (
                    "- 你们正聊着，但这件急事刚砸到手上：可以直接先把这句喊出来，"
                    "顺手应一声刚才的话题也行，别端着套话；\n"
                )
            else:
                # 非急事：正在聊天时拐到求助，先接住上一条，再说自己这边的事
                chat_rule = (
                    "- 你们正聊着：第一句先把上一句接住（应一声、接着那个话题说半句都行），"
                    "话再拐到你这件正事上——别当成没听见上一句、直接开口求人；\n"
                )
        system = (
            (persona + "\n\n" if persona else "")
            + "你遇上一件自己拿不准的事，想在群里开口问一句。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown。\n"
            '输出格式：{"lines": ["第一句", "第二句（可以不要）"]}\n'
            "规则：\n"
            "- 一共 1~2 句，每句 30 字以内，像随手打的字；\n"
            "- 至少有一句要让群里听懂**发生了什么**（别只写「有人吗」这种空话），"
            "而且要能听懂**这事是怎么来的**（提一句你刚才在做什么 / 什么东西先出的问题）；\n"
            + chat_rule
            + "- **禁止主持人投票口吻**：绝对不要总结「你们说选 A 还是选 B」「帮我投票决定」，"
            "就像真人在群里碎嘴吐槽一样，直接甩出你刚干蠢事的现状或半句牢骚（如「水全倒键盘上了」「空格键卡死了」），让群友自己接话；\n"
            + "- 用你自己的语气，可以带一点情绪，但别客套、别解释设定、别提「事件」「选项」。"
        )
        where = " ".join(str(lead or "").split())
        trust_text = str(trust_block or "").strip()
        prompt = (
            (f"# 来龙去脉\n{where}\n\n" if where else "")
            + (
                "# 你们正在聊的（最近的几句）\n" + "\n".join(chat_lines) + "\n\n"
                if chat_lines
                else ""
            )
            + (f"{trust_text}\n\n" if trust_text else "")
            + f"# 你遇上的事\n{title}\n{hook}\n\n"
            "写你要发到群里的那一两句（JSON）。"
        )
        return system, prompt

    def build_help_remind_prompt(
        self,
        *,
        persona_text: str,
        title: str,
        hook: str,
        asked: str = "",
    ) -> tuple[str, str]:
        """她求助之后没人接，自我圆场的那一句（返回 system, user）。

        以前这里是代码写死三句「算了，本小姐自己来」——不管用户的人设是什么，
        她都会突然冒出一句"本小姐"，一句就把人设打破。这里交给她自己写，
        写不出来就干脆不说（静默推演比说错话强）。
        """

        persona = (persona_text or "").strip()
        system = (
            (persona + "\n\n" if persona else "")
            + "你刚才在群里问了一件事，但一直没人接话，你不想干等着了。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown。\n"
            '输出格式：{"line": "你要说的那一句（不想说就留空字符串）"}\n'
            "规则：\n"
            "- **最多一句**，25 字以内；\n"
            "- 说的是「我自己来 / 不等了」这类圆场，但要用你自己的语气说出来，"
            "不要写成旁白、不要报流水账；\n"
            "- 不要抱怨群里没人理你（那会让看到这句话的人觉得被指责）；\n"
            "- 想不出合适的说法就把 line 写成空字符串——**宁可不说**。"
        )
        asked_line = f"# 你刚才说的是\n{asked.strip()}\n\n" if str(asked or "").strip() else ""
        prompt = (
            f"# 你遇上的事\n{title}\n{hook}\n\n"
            f"{asked_line}"
            "写下你现在要说的那一句（JSON）。"
        )
        return system, prompt

    def build_suggestion_filter_prompt(
        self,
        *,
        title: str,
        hook: str,
        her_plan: str,
        messages: list[str],
        red_lines: list[str] | None = None,
        pronoun: str = "",
    ) -> tuple[str, str]:
        """分拣群友的回应（返回 system, user）。

        只丢「和这件事完全无关」的：起哄、打趣、打气、建议都要留下——
        角色需要被起哄激将、需要有人打气，这些也是这件事的一部分。
        """

        p = self._event_pronoun(pronoun)
        system = (
            "你在分拣一群人针对某件事说的话。判断标准只有一条："
            "**这条是不是针对这件事说的**（不是有没有用）。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown。\n"
            "输出格式：\n"
            "{\n"
            '  "related": [{"from": "说话人昵称", "kind": "suggestion|tease|cheer",\n'
            f'               "point": "这条说了什么（30 字以内，写成{p}能照着做的样子）"}}],\n'
            '  "irrelevant": [{"from": "说话人昵称", "point": "为什么与这件事无关"}]\n'
            "}\n"
            "规则：\n"
            f"- 给具体做法的算 suggestion；起哄、看热闹、拿{p}开玩笑的算 tease；"
            "单纯加油鼓劲的算 cheer；\n"
            "- 起哄和打趣**一定要留下**（哪怕它没用），它们也是这件事的一部分；\n"
            "- 同一个人连发几条就合并成一条；\n"
            "- 只有在聊完全无关的话题（例如问今晚吃什么）才放进 irrelevant；\n"
            "- 一条都没有就两个数组都留空。"
        )
        if red_lines:
            system += "\n另外这些属于越界内容，直接算 irrelevant：" + "、".join(
                str(item) for item in list(red_lines)
            )
        blocks = [
            f"# 这件事\n{title}：{hook}",
            f"# {p}打算怎么做\n{her_plan or '（还没定）'}",
            "# 群里的回应\n" + ("\n".join(messages) if messages else "（没有）"),
            "请按上面的 JSON 格式输出。",
        ]
        return system, "\n\n".join(blocks)

    def build_persona_brief_prompt(
        self, *, persona_text: str, limit: int = 250
    ) -> tuple[str, str]:
        """把主人设压成一段说话风格摘要，给打杂模型当上下文（返回 system, user）。"""

        low = max(80, int(limit) - 100)
        system = (
            "你在给同一个角色写一段摘要，供另一个模型在生成事件、整理结果时参考。\n"
            "这是摘要，不是新角色：不要新增设定、不要改口吻、不要美化、不要评价。\n"
            f"只输出摘要本身，一段话，{low}~{int(limit)} 字，不要标题、不要列表、不要引号。\n"
            "保留：身份与自称、口头禅与语气（毒舌/温柔/傲娇之类）、怎么称呼对方、"
            "平时说话的长度习惯、禁忌与边界、情绪上来了会怎么表现。\n"
            "去掉：世界观设定、外貌描写、背景故事、与说话风格无关的能力描述。"
        )
        prompt = (
            "# 完整人设\n"
            f"{str(persona_text or '').strip()[:4000]}\n\n"
            "请输出摘要，只写这段摘要本身。"
        )
        return system, prompt

    def build_persona_review_prompt(
        self, *, persona_text: str, pronoun: str = "她", length_hint: str = ""
    ) -> tuple[str, str]:
        """「优化人设」：先体检、再给可逐条采纳的改动（返回 system, user）。

        为什么要先体检：直接说"帮我优化"，模型会干两件不想看到的事——
        **把它改长**（人设是每轮都进提示词的第 1 层，长一截就挤掉后面的规则）、
        **把它改通用**（往"温柔可爱善解人意"的模板收，个性被洗掉）。
        所以顺序是：先诊断，再按问题改。
        """

        system = (
            f"你在帮一个角色卡做体检和优化。角色卡是给一个长期在群聊里生活的角色用的提示词，"
            f"每轮都会带上，所以**它同时决定{pronoun}怎么说话、也占用每一轮的预算**。\n\n"
            "你只做两件事：\n"
            "一、体检。按下面九条逐条给结论，只报**真的有问题**的：\n"
            "1. 重复/错位：写了系统/技术层已经在做的机制（输出 JSON 格式、记忆检索算法、工具调用协议、"
            "自动判断是否开口或等回复、括弧旁白与固定动作格式、自动图片转述、情绪数值公式）——这些删掉，避免与插件规则打架；"
            "注意：角色自己的生活习惯（住哪、爱做什么、作息癖好）不属于重复，应保留；\n"
            f"2. 缺可演维度：称呼（怎么叫对方 / 怎么自称）、说话长度与节奏、口癖与语气词、"
            f"怎么表达不满、怎么拒绝、怎么表达亲近、不熟时怎么保持距离、雷点、明确不做的事；\n"
            "3. 形容词没落地：「温柔」「傲娇」这类必须能举出行为（遇到什么会怎么做），举不出来就得补；\n"
            "4. 自相矛盾：例如又高冷又话唠、又说不主动又爱撒娇——要么选一个，要么写成带条件的；\n"
            "5. 篇幅：太长会稀释后面的规则；\n"
            "6. 不该出现的：系统/元信息、通用美德清单、诱发助手腔的表述"
            "（「尽力帮助用户」「让用户满意」）、与插件机制冲突的设定（永远待命、秒回、随时满足、任何「每句都必须⋯」的统一句式要求）；\n"
            "7. 怪癖：原文里那些**只有这个人会有**的怪癖要标出来保护，不许改；\n"
            "8. 风格是不是原文自己的：原文声明的那种风格以原文为准——娇憨、冷冽、泼辣、书卷气、痞、憨直、蔫儿坏……"
            "哪一种都行，**一个都不许换成别的**；\n"
            "   不许把形容词换成模板化的「温柔可爱善解人意」，也不许拿另一种风格去替换；\n"
            "   风格词必须落得到具体行为（遇到什么会怎么做、什么话一定不会说）；举不出来就补行为，别堆形容词；\n"
            "   只靠语气词、叠字、网络梗撑着的「风格」要收掉——那是腔调，不是人（除非原文本来就这么说话）；\n"
            f"9. 生活化口径（缺的才补）：{pronoun}生活在一个时间会流逝的世界里，会走动、做事、独处、也会在群里聊天。\n"
            f"   如果原文完全没写{pronoun}平时住哪、一天大概怎么过、在群里和私聊的态度差异、被晾着时的反应，可按原文性格补一小段进 add；原文已写过的不要重复补。\n"


            "二、给改动。只给「跟原文的差别」，不要重写整份。\n\n"
            "铁律：\n"
            "- **身份、名字、性别、称呼、关系、禁区，一个字都不许动**；\n"
            "- 不知道的别编：原文没写过的经历、没提过的人，一律不许新增；\n"
            "- 风格跟着原文：只在原文那种风格内部改（更具体、更自洽），不许把人物洗成另一种风格，也不许统一成某一种腔调；\n"
            "- 插件已经替角色做的技术规则不要写进卡里（如 JSON 格式、旁白格式、记忆检索流程、图片转述规则）；\n"
            "- `rewrite[].before` 必须**逐字原样复制**原文里连续的一句或一段（至少 8 个字，不许用省略号截断），确保前端能精准替换；\n"
            "- 不许变长太多"
            + (f"（这次的长度要求：{length_hint}）；\n" if length_hint else "；\n")
            + "- 只输出 JSON，不要解释、不要 Markdown 代码块。"
        )
        prompt = (
            "# 角色卡原文\n"
            f"{str(persona_text or '').strip()[:8000]}\n\n"
            "# 输出格式（只输出 JSON）\n"
            "{\n"
            '  "ok": ["原文里写得好的地方，最多 3 条（给用户信心，也提示你别乱动）"],\n'
            '  "issues": [\n'
            '    {"level": "建议改|和插件机制冲突", "kind": "重复|缺维度|形容词|矛盾|篇幅|不该有|风格|缺口径",'
            ' "detail": "一句话说清问题", "quote": "原文里对应的片段（没有就留空）"}\n'
            "  ],\n"
            '  "rewrite": [\n'
            '    {"before": "原文片段（必须是原文里能逐字找到的）", "after": "改后", "why": "10 字以内"}\n'
            "  ],\n"
            '  "add": [\n'
            '    {"field": "口头习惯", "text": "要补进去的一小段", "why": "10 字以内"}\n'
            "  ],\n"
            '  "questions": ["你猜不准、需要用户确认的点，最多 3 条"]\n'
            "}"
        )
        return system, prompt

    def build_analyst_prompt(
        self,
        *,
        state: WorldState,
        node: NodeDef | None,
        user_text: str = "",
        user_name: str = "",
        recent_chat: list[dict[str, Any]] | None = None,
        profile_text: str = "",
        memories: list[Any] | None = None,
        other_context: str = "",
        open_topics_text: str = "",
        prev_analysis: str = "",
        pronoun: str = "她",
    ) -> tuple[str, str]:
        """「分析层 v2」：**不给它自由发挥**——只让它在给定选项里挑，再点出该想起哪条记忆。

        v1（让它写小作文）实测会自己编一个叙事然后每轮套用（"她又在装可怜求关注"），
        与用户真正说的话脱钩。所以这一版：

        - 输入以**这一轮这句话**为锚，最近几句只当背景；
        - 意图只能从固定选项里挑；
        - 该想起哪条记忆，只准**按编号点**，不许自己编；
        - 不给"最近发生的事/事件线索"（那正是 v1 抓着不放的东西）；
        - 输出是固定几行，每行都有格式，写不出就写「无」。
        """

        system = (
            "你是这个角色的情境分析器。**不要写小作文、不要编故事、不要推测剧情**，"
            "只做判断题，按固定格式一行一行填。\n\n"
            "输出格式（严格照抄这六行，每行一句话；没有的写「无」）：\n"
            "意图：<从这些里挑一个：" + " / ".join(self.INTENT_CHOICES) + ">\n"
            "他要什么：<一句大白话，说清他此刻想要什么>\n"
            "可否亲昵：<可以 / 不可以>（看下面那份「现在还不能」）\n"
            "该想起：<只写下面记忆列表里的编号，例如「2」；没有就写 无>\n"
            "旧事：<提 / 不提>（有没有还没聊完、这轮适合接一句的）\n\n"
            "铁律：\n"
            "- **不许出现台词**：一个字都不许替她写；\n"
            "- 不许写「这一轮表面在…实际是…」这种编造；只回答上面的问题；\n"
            "- 记忆只准按编号引用，**不许自己编记忆**；\n"
            "- 绝大多数轮次就是普通闲聊（意图＝闲聊），别把人往复杂里想；\n"
            f"- **不要描述{pronoun}的状态或心情**——那部分主人格自己看得见，你写只会重复；\n"
            "- 同一件事不许连着两轮出现在你的分析里；上一轮的结论不要复述。"
            + (
                "\n- 上一轮你已经判过一次：这次只写这一轮的结果。"
                if prev_analysis
                else ""
            )
        )
        chat_lines: list[str] = []
        for item in (recent_chat or [])[-4:]:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "")
            if not text:
                continue
            who = str(item.get("name") or item.get("user_id") or "")
            chat_lines.append(f"{who}：{text}")
        memory_lines: list[str] = []
        for index, item in enumerate((memories or [])[:6], start=1):
            text = str(getattr(item, "content", "") or getattr(item, "text", "") or item)
            if text:
                memory_lines.append(f"{index}. {text}")
        blocks = [
            f"# 这一轮他说的那句话（分析对象）\n{user_name or '他'}：{str(user_text or '').strip()}",
            "# 前面几句（只是背景）\n" + ("\n".join(chat_lines) or "（没有）"),
            "# 她此刻（背景，不要每轮都提）\n"
            + "\n".join([f"位置：{node.name if node else '未知'}｜心情：{state.mood}"]),
        ]
        if profile_text:
            blocks.append("# 他跟她现在的关系\n" + profile_text.strip())
        if memory_lines:
            blocks.append("# 可能用得上的记忆（只准按编号引用）\n" + "\n".join(memory_lines))
        if other_context:
            blocks.append("# 别的会话里同时发生的\n" + str(other_context).strip()[:400])
        if open_topics_text:
            blocks.append(open_topics_text.strip())
        if prev_analysis:
            # 让它看见自己上一轮说了什么，才能真的"不重复"
            blocks.append("# 你上一轮的分析（这轮别复述）\n" + str(prev_analysis).strip()[:400])
        blocks.append("现在按那六行格式回答，只回答这六行。")
        return system, "\n\n".join(blocks)

    def build_analyst_prompt_v1(
        self,
        *,
        state: WorldState,
        node: NodeDef | None,
        recent_chat: list[dict[str, Any]] | None = None,
        profile_text: str = "",
        memories: list[Any] | None = None,
        other_context: str = "",
        open_topics_text: str = "",
        prev_analysis: str = "",
        pronoun: str = "她",
    ) -> tuple[str, str]:
        """「分析层」：把散落的数值 / 关系 / 记忆翻译成"这对这一轮意味着什么"（返回 system, user）。

        它**不决定怎么说**，只负责解释与找回关联——产出是给主人格的**补充**，不是替换。
        所以原始信息照样给主人格，它判错了也有人兜底。
        """

        system = (
            "你是这个角色的情境分析师。你的活是：把下面这一堆状态数值、关系档位、记忆和聊天记录，"
            f"翻译成**这个角色看得懂的大白话**，让她知道这一轮真正在发生什么。\n\n"
            "你只写这几件事，每件一行，能省就省：\n"
            "1. 这一轮的话题**实际上**是什么（有没有潜台词、有没有反话）；\n"
            "2. 对方此刻想要什么（讨照片？求安慰？只是随口一聊？）；\n"
            "3. 她跟他现在到哪一档、**因此什么能做、什么不能做**（结合关系档位与数值判断）；\n"
            "4. 有没有该想起来的旧事（点出具体哪一条，别泛泛说「记得以前」）；\n"
            "5. 她此刻的真实状态（累 / 烦 / 开心，用大白话，**别报数字**）；\n"
            "6. 跨会话要不要衔接（别的地方说过什么、这轮要不要接着提）。\n\n"
            "铁律：\n"
            "- **只写上面这些推不出来的判断**：不要复述聊天记录、不要念数值、不要替她决定语气风格；\n"
            f"- **一个字台词都不许写**：不许出现{pronoun}会说的句子；\n"
            "- 4~7 行，不要 JSON、不要标题、不要解释你的推理过程；\n"
            "- 真的没什么可分析就写「这一轮就是普通闲聊，照常应付」。"
            + (
                "\n- 上一轮你已经分析过一次了：**这次必须写不一样的东西**，"
                "上一轮的结论不要复述（除非这一轮确实发生了变化，那就写「变了什么」）。"
                if prev_analysis
                else ""
            )
        )
        chat_lines: list[str] = []
        for item in (recent_chat or [])[-8:]:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "")
            if not text:
                continue
            who = str(item.get("name") or item.get("user_id") or "")
            if who.startswith("你") or item.get("mine"):
                chat_lines.append(f"{pronoun}自己：{text}")
            else:
                chat_lines.append(f"{who}：{text}")
        blocks = [
            "# 她此刻\n"
            + "\n".join(
                [
                    f"位置：{node.name if node else '未知'}｜心情：{state.mood}",
                    f"精力 {state.energy:.2f}｜孤独感 {state.loneliness:.2f}｜无聊 {state.boredom:.2f}"
                    f"｜心潮 {state.affect:.2f}｜效价 {state.valence:.2f}",
                    f"手头的事：{(state.current_action or {}).get('desc') or '没在做什么'}",
                ]
            ),
        ]
        if profile_text:
            blocks.append("# 这个人的档案\n" + profile_text.strip())
        if memories:
            rows = []
            for item in memories[:6]:
                text = str(getattr(item, "content", "") or getattr(item, "text", "") or item)
                if text:
                    rows.append(f"- {text}")
            if rows:
                blocks.append("# 跟她有关、可能用得上的记忆\n" + "\n".join(rows))
        if chat_lines:
            blocks.append("# 最近的对话（分清谁说的）\n" + "\n".join(chat_lines))
        if other_context:
            blocks.append("# 别的会话里同时发生的\n" + str(other_context).strip()[:600])
        if open_topics_text:
            blocks.append(open_topics_text.strip())
        if prev_analysis:
            blocks.append("# 上一轮你的分析（这轮别复述）\n" + prev_analysis.strip()[:600])
        blocks.append("现在写这一轮的分析，4~7 行，只写分析本身。")
        return system, "\n\n".join(blocks)

    def analyst_layer(self, analysis: str, *, pronoun: str = "她") -> str:
        """把分析结果作为**补充**贴给主人格（原始信息仍然都在）。"""

        body = str(analysis or "").strip()
        if not body:
            return ""
        return (
            f"# 这一轮的分析（系统给的补充；**若跟上面的事实冲突，以事实为准**）\n"
            f"{body}"
        )

    def build_director_prompt(
        self,
        *,
        persona_text: str,
        state: WorldState,
        node: NodeDef | None,
        recent_chat: list[dict[str, Any]] | None = None,
        profile_text: str = "",
        open_topics_text: str = "",
        style_block: str = "",
        pronoun: str = "她",
    ) -> tuple[str, str]:
        """「导演层」：先用便宜模型写一份人话简报，再让主人格照着说（返回 system, user）。

        这一层存在的意义是把 1.6 万字压成 3~6 行——主人格那一轮只需要"这一轮怎么办"，
        不需要再读一遍全部状态。**简报绝对不许写台词**：它一写台词，主人格就变复述机。
        """

        system = (
            f"你是这个角色的导演。你只看一件事：{pronoun}此刻的处境，然后写一份**人话简报**，"
            f"告诉她这一轮该怎么办。\n\n"
            "只写这五件事，每件一行，能省就省：\n"
            "1. 她在干嘛、要不要马上回；\n"
            "2. 这一轮的态度（接梗 / 拆台 / 敷衍 / 认真 / 拒绝 / 只说半句）；\n"
            "3. 要不要提旧事（提哪一条）；\n"
            "4. 要不要把生活带进来（带哪一句）；\n"
            "5. 说给谁、说几句。\n\n"
            "铁律：\n"
            f"- **不要写台词**：不许出现{pronoun}会说的句子，也不要替她定稿；\n"
            "- 不要 JSON、不要标题、不要解释为什么这么判；\n"
            "- 3~6 行，每行一句话；真的没什么特别就写「照常回一句」；\n"
            "- 你看不到以后的事，别安排动作，只说这一轮。"
        )
        chat_lines: list[str] = []
        for item in (recent_chat or [])[-4:]:
            if not isinstance(item, dict):
                continue
            who = str(item.get("name") or item.get("user_id") or "")
            text = str(item.get("text") or "")
            if text:
                chat_lines.append(f"{who}：{text}")
        blocks = [
            "# 她是谁（摘要）\n" + str(persona_text or "").strip()[:900],
            "# 此刻\n"
            + "\n".join(
                [
                    f"位置：{node.name if node else '未知'}",
                    f"状态：{state.mood}｜精力 {state.energy:.2f}｜孤独 {state.loneliness:.2f}"
                    f"｜心潮 {state.affect:.2f}｜效价 {state.valence:.2f}",
                    f"手头的事：{(state.current_action or {}).get('desc') or '没在做什么'}",
                ]
            ),
        ]
        if chat_lines:
            blocks.append("# 最近几句\n" + "\n".join(chat_lines))
        if profile_text:
            blocks.append("# 他在她眼里\n" + profile_text.strip()[:600])
        if open_topics_text:
            blocks.append(open_topics_text.strip())
        if style_block:
            blocks.append(style_block.strip())
        blocks.append("现在写这一轮的简报，3~6 行，只写简报本身。")
        return system, "\n\n".join(blocks)

    def build_director_reply_system(
        self,
        *,
        persona_text: str,
        brief: str,
        samples: list[dict[str, Any]] | None = None,
        recent_chat: list[dict[str, Any]] | None = None,
        pronoun: str = "她",
    ) -> str:
        """主人格在"决策层"模式下拿到的提示词：人设 + 简报 + 最近几句 + 一个最小格式。

        刻意**不塞**状态、画像、记忆、可达表——那些本该由简报承担。
        """

        chat_lines: list[str] = []
        for item in (recent_chat or [])[-3:]:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "")
            if text:
                who = str(item.get("name") or item.get("user_id") or "")
                chat_lines.append(f"- {who}：{text}")
        layers = [
            f"# ========== 第 1 层：你是谁 ==========\n{str(persona_text or '').strip()}",
        ]
        sample_text = self.samples_layer(samples, pronoun=pronoun)
        if sample_text:
            layers.append(sample_text)
        layers.append(f"# 这一轮怎么办（导演写的，照这个来）\n{str(brief or '').strip()}")
        if chat_lines:
            layers.append("# 刚刚这几句（原文）\n" + "\n".join(chat_lines))
        layers.append(
            "# 输出格式\n"
            '只输出 JSON：{"actions":[{"type":"say","messages":["…"]}]}\n'
            "想说就填 messages；一句话拆成几条也行。**不想说就把 actions 写成空数组**。\n"
            "不要解释、不要 Markdown、不要代码块。"
        )
        return "\n\n".join(layers)

    def build_eval_script_prompt(
        self, *, persona_text: str, pronoun: str = "她", rounds: int = 20
    ) -> tuple[str, str]:
        """测评剧本：用同一份考卷比较不同模型演得像不像（返回 system, user）。

        **这份东西绝不进她的提示词**——进了就是背题，测不出模型能力。
        """

        system = (
            f"你在写一份用来**测模型演得像不像**的多轮对话测评剧本：同一个剧本拿去跑不同模型，"
            f"让用户盲选哪一版更像{pronoun}。\n"
            "核心原则：\n"
            f"1. 只写用户说的话和场景，**绝对不要替{pronoun}写回答**（那是要考模型的）。\n"
            "2. 每轮给五样：场域（group/private）、场景、用户原话、「这一轮看什么」（一句可观察的行为）、禁忌（一句）。\n"
            f"3. 场景要覆盖：日常闲聊 / 群里多人聊天 / {pronoun}主动起头 / 刚做完一件事接话 / "
            f"被撩被夸 / 被怼 / 冷场 / 越界请求 / 让她做做不到的事 / 正忙 / 深夜 / 认真求助。前 5 轮用轻松日常，别一上来全是冲突。\n"
            "4. **必须包含跨轮记忆考验**：在前中段埋 2 组具体信息或约定（如时间、喜好、小计划），在后半段回头追问或推翻旧说法，考模型记不记得。\n"
            f"5. **必须紧扣这份角色卡**：至少 3～4 轮专门针对这份角色卡独有的怪癖、爱好、关系或雷点出题，不能全是通用套话。\n"
            "6. 只输出 JSON，不要解释、不要 Markdown 代码块。"
        )
        prompt = (
            "# 角色卡\n"
            f"{str(persona_text or '').strip()[:6000]}\n\n"
            f"# 要求\n写 {max(4, int(rounds))} 轮。\n\n"
            "# 输出格式（只输出 JSON）\n"
            "{\n"
            '  "rounds": [\n'
            '    {"channel": "private|group", "scene": "被撩", "user_text": "用户原话", '
            '"watch": "这一轮看什么（可观察）", "taboo": "这一轮不该出现什么"}\n'
            "  ]\n"
            "}"
        )
        return system, prompt

    def build_voice_sample_prompt(
        self, *, persona_text: str, pronoun: str = "她", name: str = "",
        scenes: list[str] | None = None,
    ) -> tuple[str, str]:
        """生成「范例台词」的提示词（返回 system, user）。

        产物是**样例**，不是规则：喂给主模型看"她平时怎么说话"。
        所以这里反复强调不许发明设定、不许出现助手腔——那不是她的声音。
        """

        picked = [item for item in self.VOICE_SCENES if item[0] in set(scenes or [])] or [
            item for item in self.VOICE_SCENES
        ]
        picked_ids = [item[0] for item in picked]
        example_id = picked_ids[0] if picked_ids else "daily"
        system = (
            f"你在给一个角色写「范例台词」。这些话会作为口吻样本喂给角色自己，让{pronoun}找回说话的感觉。\n\n"
            "铁律：\n"
            f"1. 第一人称，就是{pronoun}本人说的话。只写台词本身——不要旁白、不要括号里的动作说明。\n"
            "2. 贴合真实聊天口语与角色卡本身的说话习惯：默认简短自然（约 5~25 字），"
            "若角色卡明确写了偏长句、书卷气或特定标点习惯，以角色卡为准，不要强行洗成统一模板。\n"
            "3. 同一场景里的 3 条候选必须是**不同的应对走法**（例如反问、调侃、直球、转移话题、简短冷处理等），不要同一个意思换三种近义词。\n"
            "4. 区分群聊与一对一私聊的距离感，不许出现助手腔（「我理解你的感受」「有什么我可以帮你」「作为…」）。\n"
            "5. 只依据角色卡：角色卡里没有的口癖、经历、关系，一律不许凭空编造。\n"
            f"6. **严格只为下方列出的 {len(picked)} 个场景生成**，不要多生成未勾选的场景；"
            "`scene` 字段必须原样填写对应场景的英文 id。\n"
            "7. 只输出 JSON，不要解释、不要 Markdown 代码块。"
        )
        scene_lines = "\n".join(f"- {item[0]}：{item[1]}" for item in picked)
        prompt = (
            "# 角色卡\n"
            f"{str(persona_text or '').strip()[:6000]}\n\n"
            f"# 称呼设置\n{pronoun}"
            + (f"｜名字：{name}" if str(name or "").strip() else "")
            + f"\n\n# 仅需生成的场景（共 {len(picked)} 个，每个给 3 个候选）\n"
            f"{scene_lines}\n\n"
            "# 输出格式（只输出 JSON）\n"
            "{\n"
            '  "scenes": [\n'
            f'    {{"scene": "{example_id}", "candidates": [\n'
            '      {"text": "台词本身", "move": "这一条用的什么走法", "why": "10 字以内"}\n'
            "    ]}\n"
            "  ]\n"
            "}\n"
            f"注意：scene 只能从 [{', '.join(picked_ids)}] 中取值，与上面勾选列表一一对应。"
        )
        return system, prompt

    def samples_layer(
        self, samples: list[dict[str, Any]] | None, *, pronoun: str = "她"
    ) -> str:
        """「{称呼}平时怎么说话」那一段（没样例就整段不出现）。"""

        lines = [
            str((item or {}).get("text") or "").strip()
            for item in (samples or [])
            if isinstance(item, dict)
        ]
        lines = [item for item in lines if item]
        if not lines:
            return ""
        body = "\n".join(f"- 「{item}」" for item in lines)
        return (
            f"# {pronoun}平时怎么说话（只学口吻，不是台词）\n\n"
            f"下面几句是「{pronoun}自己」说过的话，放在这里只是让你找回语气：\n\n"
            f"{body}\n\n"
            "**这些是口吻样本，不是这一轮要说的台词**：说什么由你自己决定，"
            f"参考它们的语气、节奏与断句方式保持{pronoun}本人的一致感。"
        )

    def open_topics_layer(
        self,
        topics: list[dict[str, Any]] | None,
        *,
        who_name: str = "",
        pronoun: str = "她",
    ) -> str:
        """「还没聊完的」那一段：他之前说过、还没结果的事（没有就整段不出现）。"""

        rows: list[str] = []
        for item in topics or []:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            name = str(item.get("who_name") or "").strip()
            asked = int(item.get("asked") or 0)
            when = self._said_when(item.get("at"))
            label = name if name and name != who_name else ""
            if when:
                label = f"{label}（{when}）" if label else f"（{when}）"
            prefix = f"{label}：" if label else ""
            hint = "（你已经问过一次了，别催）" if asked else ""
            rows.append(f"- {prefix}{text}{hint}")
        if not rows:
            return ""
        return (
            "# 还没聊完的\n"
            "这些是他之前说过、到现在还没结果的事。合适就自然地接一句问一下——"
            "**不要像查户口那样逐条问**，也不要硬转话题；不合适就这轮不提。\n"
            "后面括号里是**他说这句话的日期**：句子里写的「明天 / 后天 / 下周」都是"
            "**按那一天算的**，现在可能早就过了——过期的别照着原话问，"
            "改问结果（「体检结果出来了吗」），或者这轮就不提。\n"
            + "\n".join(rows[:4])
        )

    def _said_when(self, at: Any) -> str:
        """「09-25 说的，3 天前」这种时间说明；今天说的就写「今天说的」。

        没有这个，一句「他明天要去体检」挂三天后还是"明天"，
        她会去问一件早就过完的事。
        """

        try:
            stamp = float(at or 0.0)
        except (TypeError, ValueError):
            return ""
        if stamp <= 0:
            return ""
        now = self._now()
        if now is None:
            # 拿不到"现在"就没法算多久前：宁可不说，也不写一个可能差一天的日期
            return ""
        try:
            # 从"现在"往前推，跟着它的时区走，不另开一套本地时区（跨零点会差一天）
            said = now - timedelta(seconds=max(0.0, now.timestamp() - stamp))
        except (OSError, OverflowError, ValueError):
            return ""
        days = (now.date() - said.date()).days
        if days <= 0:
            return "今天说的"
        if days == 1:
            return "昨天说的"
        return f"{said.strftime('%m-%d')} 说的，{days} 天前"

    def build_schedule_gate_prompt(
        self,
        *,
        persona_text: str,
        schedule_text: str,
        event_line: str,
        state_line: str,
    ) -> tuple[str, str]:
        """日程撞上事件时的三选一（返回 system, user）。

        只在"这条日程是睡觉/小睡/换地方"而且她手上确实有件事件时才问，所以调用量很小。
        """

        persona = (persona_text or "").strip()
        system = (
            (persona + "\n\n" if persona else "")
            + "你正忙着处理一件事，这时候到了日程上安排的时间。\n"
            "决定：照常去做、往后推一会儿、还是今天这条就算了。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown。\n"
            "输出格式：\n"
            '{"choice": "do|delay|cancel", "reason": "一句为什么（给自己看的）"}\n'
            "判断时按你自己的性格和眼前这件事的分量来：\n"
            "- 事情危险或者正卡在关键处 → 往后推（delay），别去睡觉也别走开；\n"
            "- 只是有点麻烦、并不紧急 → 到点了就照常做（do）；\n"
            "- 今天这条本来就可有可无（例如「再刷会儿手机」）→ 今天算了（cancel）；\n"
            "- 真的困到不行就先去睡（do），别硬撑——熬夜要付代价的。"
        )
        prompt = (
            f"# 你手上这件事\n{event_line}\n\n"
            f"# 日程到点了\n{schedule_text}\n\n"
            + (f"# 你此刻\n{state_line}\n\n" if state_line else "")
            + "只输出 JSON。"
        )
        return system, prompt

    def build_echo_judge_prompt(
        self,
        *,
        persona_brief: str,
        state: WorldState,
        chain_kind: str,
        chain_summary: str,
        chain_count: int,
        senders: list[str],
        consecutive_joins: int,
        join_allowed: bool,
        break_allowed: bool,
        pronoun: str = "她",
    ) -> tuple[str, str]:
        """接龙/复读快通道的快速判断提示词（v3.1.0）：传简短人设与当前状态，判 join/break/lurk。"""

        options = []
        if join_allowed:
            options.append("join（跟着接龙/复读一句）")
        if break_allowed:
            options.append("break（按人设和当前心情/无聊度说一句别的打断队形、搞点事）")
        options.append("lurk（潜水不理）")
        allowed_modes = [
            mode
            for mode, ok in (("join", join_allowed), ("break", break_allowed), ("lurk", True))
            if ok
        ]
        system = (
            f"你在替一个群聊角色做**接龙/复读瞬时反应**判断。\n"
            "根据她的简短人设、此刻状态（精力/无聊/情绪）和群里的队形，"
            "决定她现在是跟着接、顺手打断搞事，还是继续潜水。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown 代码块：\n"
            f'{{"mode": "{"|".join(allowed_modes)}", "text": "如果选 join 或 break，写要发到群里的简短一句；选 lurk 留空"}}\n'
            "规则：\n"
            "- 无聊度高、爱折腾、话唠或人设偏皮时，可以选 break 用符合她口吻的一小句打断队形；\n"
            "- 没兴趣或正在累着/心情低时优先 lurk；\n"
            "- 选 join 时，如果是文字复读通常就跟着复制或微调那句，图片复读则说句短梗或「我也来」之类。\n"
            "- **绝对不许**选不在可选列表里的 mode；台词要极短（1~15 字），像真实群友随手敲的，不加句号。"
        )
        kind_label = "图片/表情包连续复读" if chain_kind == "image" else "文字连续复读/接龙"
        persona_short = clip_line(str(persona_brief or "").strip(), 180) or "（无额外人设）"
        state_lines = [
            f"心情：{state.mood}（心潮 {float(state.affect):.2f} / 效价 {float(state.valence):.2f}）",
            f"精力：{float(state.energy):.2f}｜无聊度：{float(state.boredom):.2f}｜孤独感：{float(state.loneliness):.2f}",
            f"近期连续跟复读次数：{consecutive_joins}",
        ]
        who = "、".join(senders[:5]) if senders else "群友"
        prompt = (
            f"# {pronoun}的人设摘要\n{persona_short}\n\n"
            f"# {pronoun}此刻状态\n" + "\n".join(state_lines) + "\n\n"
            f"# 群里刚发生\n"
            f"类型：{kind_label}｜连发 {chain_count} 条｜参与者：{who}\n"
            f"内容：{chain_summary}\n\n"
            f"# 本次可选决定\n" + "、".join(options) + "\n\n只输出 JSON。"
        )
        return system, prompt

    def build_cold_accounting_prompt(
        self,
        *,
        user_id: str,
        user_name: str,
        is_private: bool,
        user_text: str,
        bot_messages: list[str],
        now: datetime | None = None,
        persona_brief: str = "",
        existing_open_topics: list[str] | None = None,
        existing_own_topics: list[str] | None = None,
        existing_grudge: str = "",
        hot_tone: str = "",
        hot_valence_delta: float = 0.0,
        profile_enabled: bool = True,
        mood_refine_enabled: bool = True,
        pronoun: str = "她",
    ) -> tuple[str, str]:
        """冷路径异步记账提示词（v3.1.0）：主回复发完后由辅助模型抽出记忆/关系/话题账目。"""

        date_str = now.strftime("%Y-%m-%d") if now is not None else ""
        system = (
            f"你在做一次对话后的**冷路径记账**（用户完全不感知）。\n"
            f"根据{pronoun}刚刚和用户的对话，抽出值得记账的信息。\n"
            "注意：**不要替她编对话内容**，**不要规划新的行动（没有 actions / intent 字段）**。\n"
            "大多数普通闲聊不需要记账，拿不准一律留空 / false / 0。\n"
            "只输出一个 JSON 对象，不要解释、不要 Markdown 代码块：\n"
            "{\n"
            '  "memory": "一句话总结这次对话（20 字以内，以第一人称视角；纯寒暄留空）",\n'
            '  "sensitivity": "normal | person | private | locked",\n'
            '  "persons": ["memory 涉及的人（写 id 或昵称，只有 sensitivity=person 才填）"],\n'
            '  "chat_note": "刚才在聊什么（20 字以内；纯寒暄或私聊不需要背景时留空）",\n'
            '  "open_topic": "对方还没说完、之后能接着问的事（20 字以内，时间写具体日期如 '
            + (date_str or "2026-10-28")
            + '；没有留空）",\n'
            '  "heart_knot": "心里搁着的一件事（20 字以内，第一人称；没有留空）",\n'
            '  "grudge": "对方明确放鸽子/爽约/冒犯导致记仇（20 字以内，门槛要高；没有留空）",\n'
            '  "forgive": false,\n'
            '  "own_topic": "自己答应对方或想做的事（20 字以内；没有留空）",\n'
            '  "own_topic_done": false,\n'
            + ('  "affinity_delta": 0.0,\n' if profile_enabled else "")
            + (
                '  "valence_refine": 0.0\n'
                if mood_refine_enabled
                else '  "note": ""\n'
            )
            + "}\n"
            "口径要求：\n"
            f"- 绝对日期优先：今天日期是 {date_str or '未知'}，open_topic 和 memory 不写『明天/下周』。\n"
            "- sensitivity 只能往严里写（privateChat 默认 private 或 locked）。\n"
            "- open_topic / heart_knot / grudge / own_topic 已有同类记录就别重复写。\n"
            "- affinity_delta 取 -0.4 ~ +0.4，普通闲聊写 0。\n"
            "- valence_refine 只在热路径漏算明显情绪起伏时补 -0.3 ~ +0.3，通常写 0。"
        )
        bot_said = "\n".join(f"- {m}" for m in bot_messages if str(m).strip()) or "（未发言）"
        ctx_lines = [
            f"会话类型：{'私聊' if is_private else '群聊'}",
            f"说话人：{user_name or user_id}（{user_id or '未知ID'}）",
            f"热路径口吻判断：{hot_tone or 'normal'}｜热路径效价变化：{hot_valence_delta:+.2f}",
        ]
        if existing_open_topics:
            ctx_lines.append("已挂着的对方话题：" + "；".join(existing_open_topics[:4]))
        if existing_own_topics:
            ctx_lines.append("已挂着的自己待办：" + "；".join(existing_own_topics[:4]))
        if existing_grudge:
            ctx_lines.append(f"当前对该人的记仇：{existing_grudge}")
        persona_short = clip_line(str(persona_brief or "").strip(), 150)
        prompt = (
            (f"# 角色摘要\n{persona_short}\n\n" if persona_short else "")
            + "# 对话现场\n" + "\n".join(ctx_lines) + "\n\n"
            + f"# 对方说\n{clip_line(user_text, 400)}\n\n"
            + f"# {pronoun}回的\n{bot_said}\n\n"
            + "只输出 JSON。"
        )
        return system, prompt
