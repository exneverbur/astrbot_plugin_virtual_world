"""Prompt layer module: identity_scene."""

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
from ..agent_tasks import (
    AGENT_TASK_ACTION_ID,
    REFLECT_SKILLS_ACTION_ID,
    SAVE_NOTE_ACTION_ID,
    SAVE_SKILL_ACTION_ID,
    SEND_ARTIFACT_ACTION_ID,
)
from ..meme_store import (
    COLLECT_ACTION_ID,
    COLLECT_BATCH_ACTION_ID,
    SEARCH_ACTION_ID,
    SEND_ACTION_ID,
)

from ._base import PromptLayerComponent, _prompt_builder_cls, ANSWERED_CHAT_MAX, CAPABILITY_INDEX_AGENT_HEADING, CAPABILITY_INDEX_HEADING, CAPABILITY_INDEX_MAX_CHARS, CAPABILITY_INDEX_MAX_CONSTRAINTS, CAPABILITY_INDEX_TRUNCATED_NOTE, CHATTY_EVENT_ACTIONS, CHAT_LINE_CHARS, CHAT_THOUGHT_PREFIX, CHAT_THOUGHT_RULE, CONSTRAINT_MERGE_MIN_HITS, CapabilityIndex, ECHO_MIN_COUNT, ECHO_MIN_SENDERS, ECHO_TEXT_CHARS, ECHO_WINDOW_SECONDS, ELSEWHERE_CHAT_MAX, FORWARD_LINE_CHARS, GROUP_NORMS_DEFAULT, INSPECT_CAPABILITY_ACTION_ID, MEME_DESC_CHARS, MINE_LINE_CHARS, NEWLINE, NOTABLE_EVENT_KINDS, NO_MEMORY_TEXT, PERIOD_RANGES, REPLY_BATCH_LINE_CHARS, UNLIMITED_BUDGET, WEEKDAY_NAMES, _CAPTION_BLIND_MARKERS, _CONSTRAINT_BUCKETS, _PARAM_KEY_WORDS, _REASONING_LABELS, _REASONING_ORDER, _SENTENCE_TAILS, _TOOL_CATEGORY_ORDER, _TOOL_CATEGORY_WORDS, _addressing_hint, _addressing_labels, _affect_hint, _constraint_bucket, _duration_text, _dwell_text, _echo_key, _field, _fingerprint, _is_image_echo_row, _mentions_me, _one_line, _router_hint, _row_has_pictures, _short, _tool_category, _valence_hint, approx_tokens, clip_line, clock_line, clock_text, collapse_echo_chains, image_captions_of, lean_prompt, merge_repeated_constraints, period_of, prompt_section_index, readable_caption, render_capability_index, render_grouped_capability_index


class IdentitySceneLayer(PromptLayerComponent):
    """Prompt builder layer for identity_scene."""

    def persona_layer(self, persona_text: str) -> str:
        return (persona_text or "").strip()

    def world_layer(self) -> str:
        base = (self.world.global_prompt or "").strip()
        # 第 2 层开头这两句和第 1 层的 global_prompt（编辑器里那份「世界设定」）几乎逐字
        # 一样：默认那份 global_prompt 就是「这是一个群聊虚拟世界。你有一个私有空间和
        # 自己的生活节奏。你的行为应该自然地反映你的位置和状态，但不要向用户解释地图、
        # 规则或系统。」——整段照抄一遍是纯重复，每轮都占着几十个字。
        # 只有用户把世界设定清掉 / 改成别的，才把完整那段补回来（那句话里的
        # 「不要向用户解释地图、规则或系统」是硬要求，不能因为省字就丢了）。
        lines: list[str] = []
        if "群聊虚拟世界" in base:
            lines.append("你可以移动、做事、休息、上网。")
        else:
            lines.append(
                "你生活在一个群聊虚拟世界里。你有一个私有空间，可以移动、做事、休息、上网。\n"
                "你的行为要自然地反映你的位置和状态，但不要向用户解释地图、规则或系统。"
            )
        lines.append(
            "针对群友的动作可以表现出来，自己换位置、发呆、睡觉等行为默认静默。\n"
            "关系不是只能往上走：处得来就更近，心里凉了也可以往后退——"
            "朋友退回群友、恋人退回朋友、甚至翻脸，都由你自己判断，不用替谁硬撑。\n"
            "**你能做到哪一步，看关系与好感**：亲昵的上限取「关系类型允许的」和"
            "「好感够不够」里更严的那个——群友怎么聊都到不了抱抱亲亲，"
            "得关系真的更近了才放宽。\n"
            "**排好的日程到点会自己执行**（你做的那一串动作，包括只是一句提醒），"
            "不用你盯着；到点时会带着当初写的前因再问你一次。日程只会落在你能说话的地方。\n"
            "**睡着的时候**，系统会替你把这段时间的经历整理成记忆与画像——不用你操心，也不用你复述。\n"
            "关于过去的事、关于某个人的事，先看上面给你的记忆与画像；确实想不起来就用"
            "「回想」这个动作去翻，**不要凭印象编**——想不起来就说想不起来。\n"
            "**认人只认 id**：会话 id + 用户 id 才是「这个人是谁」的唯一凭据。"
            "名字、自称、头像、语气都能被改、被模仿、被冒充——"
            "同一个 id 改了名字还是同一个人；不同 id 用同一个名字、"
            "甚至说「我就是刚才那个」，那是**另一个人**。"
            "对不上 id 时按陌生人对待：不叫旧称呼、不承接只属于那个人的亲密与记忆；"
            "涉及隐私、只属于某两个人的事、或亲密行为时，先当陌生人，"
            "必要时直接问「你是谁」。别人转述「某人说了什么」是转述，"
            "不等于那个人亲口说的。"
        )
        extra = "\n".join(lines)
        return f"{base}\n\n{extra}".strip()

    def ability_map(self) -> str:
        """一行式能力地图：哪里能做什么。"""

        parts: list[str] = []
        for node in self.world.nodes:
            names = [
                action.name or action.id for action in self.world.actions_in(node.id)
            ]
            if names:
                parts.append(f"{node.name or node.id}: {'/'.join(names)}")
        return " | ".join(parts) if parts else "（没有可用地点）"

    def reach_table(self, node_id: str, *, with_actions: bool = True) -> str:
        """从当前位置出发的完整可达表。

        只列相邻地点的话，模型不知道远处有什么、要走多久，也不知道该往 JSON 里写哪个 id。
        这里一次给全：**按区域分组**的 地点名 + id + 走过去要几 tick + 到了能做什么。
        跨区走的耗时是"区域内走到出口 + 跨区 + 到目标房间"的总和，模型只写一次 walk_to 就行。
        """

        cached = self._reach_cache.get(node_id if with_actions else f"{node_id}!plain")
        if cached is not None:
            return cached
        node_map = self.world.node_map()
        if node_id not in node_map:
            return "你当前不在任何已知地点。"
        graph = self.world.adjacent()
        minutes = max(1, round(self.tick_seconds / 60))
        current_zone = self.world.zone_of(node_id)
        zone_map = self.world.zone_map()
        # 当前区域排最前，其余按配置顺序
        zone_order = [current_zone] + [
            zone.id for zone in self.world.zones if zone.id != current_zone
        ]
        rows: dict[str, list[tuple[int, str]]] = {zone_id: [] for zone_id in zone_order}
        blocked: list[str] = []
        for target_id, target in node_map.items():
            label = f"{target.name or target_id} {target_id}"
            zone_id = self.world.zone_of(target_id)
            if zone_id not in rows:
                rows[zone_id] = []
                zone_order.append(zone_id)
            if target_id == node_id:
                detail = "你现在在这里"
                if with_actions:
                    names = self._action_names(target_id)
                    if names:
                        detail += f"｜能做：{names}"
                rows[zone_id].append((-1, f"- {label}：{detail}"))
                continue
            cost = travel_cost(graph, node_id, target_id)
            if cost is None:
                blocked.append(label)
                continue
            detail = f"{cost} tick（约 {max(1, cost * minutes)} 分钟）"
            if with_actions:
                names = self._action_names(target_id)
                detail += f"｜能做：{names}" if names else "｜（没什么特别能做的）"
            rows[zone_id].append((cost, f"- {label}：{detail}"))

        sections: list[str] = []
        for zone_id in zone_order:
            zone_rows = rows.get(zone_id) or []
            if not zone_rows:
                continue
            zone_rows.sort(key=lambda item: item[0])
            zone = zone_map.get(zone_id)
            title = f"【{zone.name if zone else zone_id}】"
            if zone_id == current_zone:
                title += "（你现在在这里）"
            elif zone is not None and zone.note:
                title += f" {_one_line(zone.note, 30)}"
            sections.append(
                title + "\n" + "\n".join(line for _order, line in zone_rows)
            )
        text = (
            "# 你可以去的地方（tick 是走过去要花的步数，1 tick ≈ "
            f"{minutes} 分钟；想去就直接用 walk_to 写它的 id）\n"
            "（说话、想事情这类通用动作任何地方都能做，这里只列各地特有的；"
            "跨区域只要写目标地点的 id，路上的转车由系统安排）\n"
            + "\n".join(sections)
        )
        if blocked:
            text += "\n（现在过不去：" + "、".join(blocked) + "）"
        text += (
            "\n走远的地方不用分成好几步，一次 walk_to 就会沿最短路线走完，"
            "中途不会停下来。"
        )
        self._reach_cache[node_id if with_actions else f"{node_id}!plain"] = text
        return text

    def _action_names(self, node_id: str) -> str:
        """只列这个地点特有的动作：通用动作每个地方都一样，全列一遍纯属浪费。"""

        names = [
            action.name or action.id
            for action in self.world.actions_in(node_id)
            if action.id != "walk_to" and action.scope == "node"
        ]
        if not names:
            return "只有通用动作"
        return " / ".join(names)

    def remote_action_hint(self, node_id: str, hidden: set[str] | None = None) -> str:
        """「别处才能做的动作」：给出 id 和地点，她才写得出「walk_to + 那个动作」。

        上面那张「这一轮你能写的 type」只列当前位置能做的，模型据此以为别处的动作不能写，
        于是只写一步 walk_to 就完事——到了地方还得再问一次，或者在原地干等。
        """

        if not bool(getattr(self.world, "remote_action_travel", True)):
            return ""
        blocked = hidden or set()
        graph = self.world.adjacent()
        here = {item.id for item in self.world.actions_in(node_id)}
        nearest: dict[str, tuple[int, str]] = {}
        for target in self.world.nodes:
            if target.id == node_id:
                continue
            cost = travel_cost(graph, node_id, target.id)
            if cost is None:
                continue
            for action in self.world.actions_in(target.id):
                if action.id == "walk_to" or getattr(action, "scope", "global") != "node":
                    continue
                if action.id in here:
                    # 这里就能做：已经列在上面了，别混进"别处"那一行
                    continue
                if action.id in blocked or not self._action_usable_now(action):
                    continue
                known = nearest.get(action.id)
                if known is not None and known[0] <= cost:
                    continue
                nearest[action.id] = (cost, target.name or target.id)
        if not nearest:
            return ""
        rows = sorted(nearest.items(), key=lambda item: item[1][0])[:12]
        text = "、".join(f"{action_id}（{place}）" for action_id, (_cost, place) in rows)
        return (
            f"（别处才能做的动作也能写：{text}——写它们时前面先带一步 walk_to 去那个地点。）\n"
        )

    def precondition_hints(self, node_id: str) -> str:
        lines: list[str] = []
        for action in self.world.actions:
            pre = action.preconditions
            hints: list[str] = []
            if pre.not_state:
                hints.append(f"不能在 {'/'.join(pre.not_state)} 状态")
            if pre.min_energy is not None:
                hints.append(f"精力要高于 {pre.min_energy:.2f}")
            if hints:
                lines.append(f"- {action.id}：{'；'.join(hints)}")
        return "\n".join(lines)

    def scene_layer(
        self,
        node: NodeDef | None,
        available_tools: dict[str, str],
        hidden_actions: set[str] | None = None,
        meme_images: list[dict[str, Any]] | None = None,
        meme_actions: Any = None,
        agent_actions: Any = None,
        capability_index: str = "",
    ) -> str:
        """第 4 层：当前场景（她能写哪些动作、这个地方有什么）。

        ``capability_index``（A6）：引擎按她此刻的位置 / 状态筛出来、带预算的那一段
        「动作索引」。**不传（默认空串）时这一层与加 A6 之前逐字节相同**——老调用方
        （测试 / 页面预览）一个字都不用改。索引放在「动作前置条件」之前：它比那段
        约束更该被读到最后一眼。
        """

        if node is None:
            return "你当前不在任何已知地点。"
        hidden = hidden_actions or set()
        actions = [
            item
            for item in self.world.actions_in(node.id)
            if self._action_usable_now(item) and item.id not in hidden
        ]
        # 分两块：她自己的本事（内置动作，到哪儿都有、内容基本不变）
        # 与"这个地方能做的事"（按地点变）。内置那块放前面：
        # 一是它稳定，二是这些动作（回想 / 记住 / 说话 / 移动 / 日程）最该被想起来。
        innate = [
            a for a in actions if bool(getattr(a, "builtin", False))
        ]
        local = [
            a
            for a in actions
            if a.id != "walk_to" and not bool(getattr(a, "builtin", False))
        ]
        innate_lines = "\n".join(
            self._action_line(a, available_tools, compact=True)
            if str(getattr(a, "desc_mode", "full")) != "brief"
            else self._action_line(a, available_tools)
            for a in innate
        )
        param_lines = [
            f"- {a.id}：" + " / ".join(f"params.{key}" for key in keys)
            for a in innate
            for keys in [self._param_keys(a)]
            if keys
        ]
        param_hint = ""
        local_lines = "\n".join(self._action_line(a, available_tools) for a in local)
        # 能写的 type 是随地点变化的，所以放在这一层（而不是固定的「输出格式」层）
        usable = [a.id for a in [*innate, *local]]
        type_line = "、".join(usable) if usable else "say"
        # 参数块的抬头跟着"这一轮真能做"走：``inspect_capability`` 被藏起来时
        # 一个字都不能提它，否则提示词会推荐一个模型根本写不出来的动作
        # （``tests/test_prompt_sections.py`` 把这条钉死了）。
        if param_lines:
            if "inspect_capability" in usable:
                param_hint = "；键的意思按上面那句理解，拿不准就先用 inspect_capability 看完整说明"
            else:
                param_hint = "；键的意思按上面那句理解"
            param_block = (
                "# 参数怎么写（只列要填的键" + param_hint + "）\n"
                + "\n".join(param_lines)
                + "\n\n"
            )
        else:
            param_block = ""
        if "walk_to" not in usable:
            type_line += "、walk_to"
        # 收藏与收发（M2 的 collect_meme + M3 的 find_meme / send_meme）都不在世界
        # 动作表里：老安装的 world.json 里永远不会有这三条，而 core/models.py 又不许改。
        # 所以这几行由提示词自己补，**由引擎把"它认的动作"交进来**（``meme_actions``）：
        # * ``None`` = 老调用方（M2 的测试 / 页面预览）：维持"有带编号的图就补收藏行"；
        # * 显式集合 = 引擎的准话。总开关关着时它就是空集，于是这一层与"系统不存在"
        #   逐字节一致（方案 §2.1）；配额用尽（``hidden``）的动作一个字都不出现。
        allowed = None if meme_actions is None else {str(item) for item in meme_actions}
        extra_lines: list[str] = []
        added_ids: list[str] = []
        if COLLECT_ACTION_ID not in hidden and (
            allowed is None or COLLECT_ACTION_ID in allowed
        ):
            collect_line = self._meme_action_line(
                meme_images, always_show=(allowed is not None)
            )
            if collect_line:
                extra_lines.append(collect_line)
                added_ids.append(COLLECT_ACTION_ID)
        if allowed:
            for action_id, line_builder in (
                (SEARCH_ACTION_ID, self._meme_search_line),
                (SEND_ACTION_ID, self._meme_send_line),
            ):
                if action_id in allowed and action_id not in hidden:
                    extra_lines.append(line_builder())
                    added_ids.append(action_id)
        # B3 的 ``agent_task`` 同样不在世界动作表里，由引擎按**总开关**交进来
        # （``agent_actions``）。与表情包那几行有一处刻意的不同：``None`` 在这里
        # **不**表示"老调用方按老口径补行"，而是"一个字都不出现"——执行器只有
        # 引擎开着才有，提示词层不该自己发明一个能写的 type。
        allowed_agent = {str(item) for item in agent_actions or ()}
        if allowed_agent:
            if AGENT_TASK_ACTION_ID in allowed_agent and AGENT_TASK_ACTION_ID not in hidden:
                extra_lines.append(self._agent_task_line())
                added_ids.append(AGENT_TASK_ACTION_ID)
            if REFLECT_SKILLS_ACTION_ID not in hidden and (
                AGENT_TASK_ACTION_ID in allowed_agent or REFLECT_SKILLS_ACTION_ID in allowed_agent
            ):
                extra_lines.append(self._reflect_skills_line())
                added_ids.append(REFLECT_SKILLS_ACTION_ID)
            if SAVE_NOTE_ACTION_ID not in hidden and (
                AGENT_TASK_ACTION_ID in allowed_agent or SAVE_NOTE_ACTION_ID in allowed_agent
            ):
                extra_lines.append(self._save_note_line())
                added_ids.append(SAVE_NOTE_ACTION_ID)
            if SAVE_SKILL_ACTION_ID not in hidden and (
                AGENT_TASK_ACTION_ID in allowed_agent or SAVE_SKILL_ACTION_ID in allowed_agent
            ):
                extra_lines.append(self._save_skill_line())
                added_ids.append(SAVE_SKILL_ACTION_ID)
            file_send_on = bool(getattr(getattr(self.world, "agent", None), "file_send_enabled", False))
            if file_send_on and SEND_ARTIFACT_ACTION_ID not in hidden and (
                AGENT_TASK_ACTION_ID in allowed_agent or SEND_ARTIFACT_ACTION_ID in allowed_agent
            ):
                extra_lines.append(self._send_artifact_line())
                added_ids.append(SEND_ARTIFACT_ACTION_ID)
        # A6 的 ``inspect_capability``（按需只读详情）：开关由引擎回答，**默认关**，
        # 关着时这里拿到空集 → 提示词里一个字都不出现，与"没有这个能力"逐字节一致。
        inspect_ids = self._inspect_action_ids()
        if INSPECT_CAPABILITY_ACTION_ID in inspect_ids and INSPECT_CAPABILITY_ACTION_ID not in hidden:
            extra_lines.append(self._inspect_capability_line())
            added_ids.append(INSPECT_CAPABILITY_ACTION_ID)
        if extra_lines:
            block = "\n".join(extra_lines)
            innate_lines = f"{block}\n{innate_lines}".rstrip()
            type_line = "、".join([type_line, *added_ids])
        tool_lines = self.global_tool_lines(available_tools)
        zone = self.world.zone_map().get(self.world.zone_of(node.id))
        where = f"{zone.name} · {node.name or node.id}" if zone else (node.name or node.id)
        zone_note = f"\n{_one_line(zone.note, 40)}" if zone is not None and zone.note else ""
        exclusive = [
            a.name or a.id
            for a in local
            if getattr(a, "scope", "global") == "node"
        ]
        exclusive_line = (
            "这里有几件别处做不了的事："
            + "、".join(exclusive)
            + "——人都到这儿了，可以顺手挑一件做（别每次都同一件）。\n\n"
            if exclusive
            else ""
        )
        search_hint = self.search_hint(actions)
        remote_hint = self.remote_action_hint(node.id, hidden)
        # ②（自主流）：没有额外限制就不留「# 动作前置条件」这个空标题
        limits = self.precondition_hints(node.id)
        limits_block = f"# 动作前置条件\n{limits}" if limits else ""
        return (
            f"你当前在【{where}】（id：{node.id}）。\n"
            f"{node.prompt}{zone_note}\n\n"
            f"这里的氛围：{node.atmosphere.describe()}\n\n"
            f"这一轮你能写的 type 只有：{type_line}\n\n"
            "# 你自己的本事（这些一直在，跟地点无关）\n"
            f"{innate_lines or '（这一轮没有额外可用的内置动作）'}\n"
            f"{param_block}"
            "# 这个地方能做的事（按地点变）\n"
            f"{exclusive_line}"
            f"{local_lines or '（这儿没什么特别的，发呆就行）'}\n"
            "（工具型动作只要说明想做什么，具体参数由系统转交）\n\n"
            f"{tool_lines}\n\n"
            f"{search_hint}"
            "想做只有别处能做的事（比如在书房上网）：**先写一步 walk_to，紧接着把要做的那个动作也写进\n"
            "同一串 actions**，系统会带你走过去再执行；只写移动的话，到了那儿还得再问你一次。\n\n"
            f"{remote_hint}"
            f"{self._capability_index_block(capability_index)}"
            f"{limits_block}"
        )

    @staticmethod
    def _capability_index_block(capability_index: str) -> str:
        """索引段的收尾（空串就是没有这一段，一个字节都不多）。

        放在「动作前置条件」**之前**：那一节是约束（怎么做才合法），索引是选择
        （这一轮能做什么）——先给选择、再给约束，读起来顺，也更容易被她当成待办。
        """

        text = str(capability_index or "").strip()
        if not text:
            return ""
        return f"{merge_repeated_constraints(text)}\n\n"

    def _action_usable_now(self, action: Any) -> bool:
        """这个动作在当前时段能不能列进提示词。

        - 没到夜里不给「睡觉」；
        - 到了夜里且「睡觉」启用时不给「小睡」，避免模型在深夜低精力时优先选小睡。
        """

        aid = str(getattr(action, "id", ""))
        if aid not in ("sleep", "nap"):
            return True
        now = self._now()
        if now is None:
            return True  # 拿不到钟点时不在这里拦，交给引擎的解析白名单
        if aid == "sleep":
            return self.world.sleep_allowed_now(now.hour)
        return self.world.nap_allowed_now(now.hour)

    @staticmethod
    def _looks_like_lookup(action: Any) -> bool:
        """这个动作是不是"去查外面的信息"（搜索、天气这类）。"""

        if str(getattr(action, "llm_level", "")) not in ("tool", "command"):
            return False
        haystack = " ".join(
            [
                str(getattr(action, "id", "") or ""),
                str(getattr(action, "name", "") or ""),
                str(getattr(action, "description", "") or ""),
                " ".join(str(item) for item in (action.tool_list() or [])),
            ]
        ).lower()
        return any(
            keyword in haystack
            for keyword in ("search", "web", "news", "weather", "查", "搜")
        )

    def search_hint(self, actions: list[Any]) -> str:
        """场景里有"能查东西"的动作时，加一段"不确定就去查、别瞎猜"的规矩。

        没有这类动作时不写——省得她以为有个能查的工具、凭空编一个。
        """

        if not any(self._looks_like_lookup(action) for action in actions):
            return ""
        return (
            "**不知道就先查，别猜。** 涉及最新消息、实时数据（比分/股价/天气/热搜）、具体数字、"
            "你不熟悉的人或事，先用上面能查的动作查一遍再回答；不要凭印象编，也不要含糊带过。\n"
            "查的时候把「查什么」写清楚（谁、什么时候、哪方面）；查到了用你自己的话讲重点，"
            "别照抄原文、别念网址；查不到或结果不相关，就照实说没查到，别拿旧印象凑。\n"
            "一个话题要分几个角度查时，可以在动作里一次写 2~3 条 queries"
            "（例如「今天的热点新闻」和「某某事件 最新进展」），系统会逐条查完再汇总；"
            "只查一件事就写 intent，不用勉强凑多条。\n"
            "已经查过、结果里已经有的，不要重复再查。\n\n"
        )

    def _param_keys(self, action: Any) -> list[str]:
        """这个动作要填哪些 params 键——从它自己的说明里认，不另维护一张表。

        「你自己的本事」以前把整段说明抄一遍，一大半篇幅是在讲参数怎么写，而索引
        已经说过这动作是干什么的了（同一批信息写两遍）。现在说明收成一句、参数键
        单独列在该层末尾，模型照样知道怎么填，字数省下一大半。
        """

        body = str(getattr(action, "description", "") or "")
        keys: list[str] = []
        pos = 0
        while True:
            start = body.find("params.", pos)
            if start < 0:
                break
            cut = start + len("params.")
            end = cut
            while end < len(body) and (body[end].isalnum() or body[end] == "_"):
                end += 1
            key = body[cut:end]
            if key and key not in keys:
                keys.append(key)
            pos = max(end, cut)
        # 有些说明的写法是「参数写在 params 里："user" 写他的 QQ 号」——键名被引号
        # 括起来，没有 ``params.`` 前缀。认这份词表，比给每个动作手写一份参数清单
        # 更难漂移：词表漏了只会少列一个键，不会列错。
        for start in range(len(body)):
            if body[start] != '"':
                continue
            end = body.find('"', start + 1)
            if end < 0:
                break
            word = body[start + 1:end]
            if word in _PARAM_KEY_WORDS and word not in keys:
                keys.append(word)
            start = end
        return keys

    def _action_line(
        self,
        action: Any,
        tools: dict[str, str] | None = None,
        *,
        compact: bool = False,
    ) -> str:
        if str(getattr(action, "desc_mode", "full")) == "brief":
            # 看一眼名字就知道干嘛的动作（点头、抱抱、亲亲…）不写说明：
            # 几十个这样的动作各带一句描述，只会把提示词撑长，信息量为零。
            text = f"- {action.id}（{action.name or action.id}）"
        elif compact:
            # 「你自己的本事」这一块：只留“能干什么”的第一句，参数键在层末单列。
            # 整段说明抄一遍的代价是同一批信息写两遍（索引已经说过用途），
            # 而模型真正要查的是“这个动作填哪些键”——那部分由 ``_param_keys`` 抽出来。
            desc = str(getattr(action, "description", "") or "") or str(
                action.name or action.id
            )
            first = desc.split("。")[0]
            text = f"- {action.id}：{_one_line(first, 60)}"
        else:
            text = f"- {action.id}：{action.description or action.name}"
        if str(getattr(action, "tool_flow", "simple")) == "search":
            text += (
                "（联网检索型：把要查的写进 intent，也可以给 1~3 条 queries 分角度查；"
                "查多深自己定：params.search_depth 写 quick（只要大概）/ standard（一般事实）/ "
                "deep（要核实、要对比、关键结论不能错），不写就按事情大小自动挑）"
            )
        elif action.llm_level == "tool" and str(getattr(action, "id", "")) == "read_web_page":
            text += (
                "（看网页型：把完整网址写进 params.url，例如 "
                '{"url":"https://…"}；不知道网址就先 search_web）'
            )
        elif action.llm_level == "tool" and str(getattr(action, "id", "")) == "lookup_history":
            # 内置「翻聊天记录」（用户 2026-10-26）：参数由她自己填，不是系统补全，
            # 所以不能走下面那句通用的「只填 intent」。这里一句话说清
            # 什么时候用 / 怎么用 / 只读——没有由头会被拒，先把用法说在前面。
            text += (
                "（翻记录型：只读，不改任何东西。对方提到「之前说过 / 上次 / 那天」"
                "而你不确定时用它；params.keyword 写要找的关键词，或者 params.days "
                "写往回几天（最多 30 天），params.limit 最多 50 条。"
                "一个由头都不给会被拒，那就先问对方按什么找）"
            )
        elif action.llm_level == "tool":
            text += "（工具型：只填 intent，说明你想做什么；参数会自动补全"
            # 装出来的插件动作，世界配置里那句 description 常常是「给虚拟世界调用的
            # 一个工具」这种空话——她自己写的插件尤其如此，于是她认不出这行动作能办
            # 什么事（2026-10-19 真机 S9b：宁可去联网搜、也不肯用刚装上的
            # ext_deepseek）。工具的说明书就在手里，顺手接到这一行后面。
            for tool_name in list(getattr(action, "tool_names", None) or ())[:1]:
                manual = str((tools or {}).get(str(tool_name)) or "").strip()
                if manual:
                    text += f"；它做的事：{_one_line(manual, 60)}"
            text += "）"
        if action.llm_level == "command":
            text += "（指令型：只填 intent 说清想让它干什么，参数由系统按指令说明补全）"
        if str(getattr(action, "duration_mode", "fixed")) == "llm":
            # 睡多久这类事交给她自己定：把范围直接写在动作这一行，她才会填 duration
            low = max(60, int(getattr(action, "duration_min", 0) or 600))
            high = max(low, int(getattr(action, "duration_max", 0) or low))
            text += (
                f"（时长由你定：{_duration_text(low)} ~ {_duration_text(high)}，"
                "写 duration，单位是秒）"
            )
        if getattr(action, "scope", "global") == "node":
            text += "（只有在这个地点才能做）"
        return text

    def _meme_action_line(
        self,
        meme_images: list[dict[str, Any]] | None,
        *,
        always_show: bool = False,
    ) -> str:
        """``collect_meme`` 的动作行。

        旧调用（``always_show=False``，即未显式传入 ``meme_actions``）沿用「这一轮有带编号
        的图才补行」；引擎显式开放该动作（``always_show=True``）时固定出现在 L4，由正文约定
        「仅当本轮下方出现【本轮图片】时才能用」，避免L4前缀因某轮有无图片频繁失效。
        """

        has_images = any(
            str(item.get("label") or "").strip() for item in list(meme_images or ())
        )
        if not always_show and not has_images:
            return ""
        return (
            f"- {COLLECT_ACTION_ID}：把【本轮图片】里的某张图收进你自己的表情包库，"
            "以后可以拿出来用（**仅当本轮下方出现【本轮图片】时才能用**）。"
            "image_ref 照抄下面【本轮图片】里的「图N」；"
            "名称 / 表达什么 / 什么时候用 / 什么时候别用都由你写，参数写在 params 里"
            '（{"type":"collect_meme","params":{"image_ref":"图1","name":"…",'
            '"meaning":"…","use_when":"…","avoid_when":"…"}}）。'
            "写的时候说图本身：name 是一眼能认出的画面（像「樱花下的狐狸抱着抱枕」），"
            "meaning 客观写这张图在表达什么（像「张大嘴巴的尴尬感」），"
            "use_when / avoid_when 写场合。这些都进检索索引，给以后挑图用——"
            "不要用你自己的口吻，不要写「我觉得」「好可爱」这类评价。"
            "一次调用只收一张，想收几张就写几次。"
            "收完不会卡着这一轮回话：图先存进资产库，描述随后入库。"
        )

    def _meme_search_line(self) -> str:
        """``find_meme`` 的动作行（M3）：**只找不发**。

        分成两个动作的理由（方案 §6 / §7）：找要花一次调用把候选带回来，
        发才是"真的贴出去"；合成一个动作就没人能先看一眼候选再决定。
        """

        return (
            f"- {SEARCH_ACTION_ID}：在**你自己的表情包收藏**里找一张合适的，"
            "只找不发。params.intent 写清楚想表达的意思、想要的风格、要避开的含义；"
            "系统会把候选（带真实编号）交回给你，你再说发哪张、要不要说点什么。"
            '（{"type":"find_meme","params":{"intent":"想撒娇又不想太黏"}}）'
        )

    def _meme_send_line(self) -> str:
        """``send_meme`` 的动作行（M3）：按真实编号把收藏发到当前会话。

        两种写法都收（用户 m01106 方案 A）：手里有编号就照抄；**没有编号**就写
        ``params.intent`` 说清"想发一张什么感觉的"，系统先按意思找候选、再让她挑——
        不必为了发一张图先自己编一个编号。
        """

        return (
            f"- {SEND_ACTION_ID}：把你收藏里的某一张发到当前会话。"
            "params.meme_id **只能**照抄系统给你的编号（meme_0xx），"
            "或者刚刚那批候选里的「图N」；自己编的编号、手写的文件路径一律会被拒。"
            "手里没有编号也没关系：写 params.intent 说清想发什么样的"
            "（比如「想发一张得意又欠揍的」），系统会**按你的意思挑一张直接发出去**。"
            "发之前系统会复核这张还能不能用、这一轮和这一小时还有没有额度。"
            "对方拿表情跟你玩的时候，可以用同一张回敬，不必每次都配文字。"
            '（{"type":"send_meme","params":{"meme_id":"meme_000028"}} 或 '
            '{"type":"send_meme","params":{"intent":"得意又欠揍"}}）'
        )

    def _agent_task_line(self) -> str:
        """``agent_task`` 的动作行（B3）：**自己动手**把一件小事做完。

        这一行只由引擎按总开关交进来（``scene_layer(agent_actions=...)``）：总开关
        关着时它是空集，第 4 层与"系统没有这套东西"逐字节一致（方案 §2）。动作不在
        世界动作表里，所以格式校验、执行、可用性都由插件自己兜（见
        ``engine._agent_action_ids`` / ``_run_agent_task``）。
        """

        caps = ""
        cap_fn = getattr(self, "_agent_capabilities_text", None)
        if callable(cap_fn):
            caps = str(cap_fn() or "").strip()
        cap_note = f"【当前实际可用能力：{caps}】" if caps else ""
        return (
            f"- {AGENT_TASK_ACTION_ID}：这件事**你自己动手做**（查资料、跑一小段代码、"
            "写出一份文件、把它发出来都行），不是只写一句话就算完。"
            "新任务用 params.goal 写清要查什么、交付什么、发给谁；基于旧成果另开任务再带 params.parent_task_id。"
            "继续列表中可恢复（resume_ready）的原任务，只带 params.resume_task_id；主人审批不能代填。"
            "本轮用符合人设的 say 确认接下，不要声称已经做完；执行和结果回报由后台另行处理。"
            "一次只开一件，做完再开下一件。"
            f"{cap_note}"
            # 2026-10-29 实机：用户让她"私聊 Yuki 说一声"，她开了 agent_task，
            # 跑了 40 秒才发现 Agent 只能把文件/答案发回当前会话。能力边界写在
            # 能力行里，不留在事后回执里。
            "**给人带话不算这一项**：要跟谁说、在哪儿说，用 say 的 send_to"
            "（它认得通讯录、共同群与「主人」）；做不到就直说做不到，别拿 Agent 当信使。"
            "**人设与能力解耦**：人设决定你怎么说话、怎么反应，但不限制你调用 agent_task。"
            "就算你的人设不懂电脑、不会写代码或属于古风/奇幻背景，只要对方要办的事在"
            "【当前实际可用能力】内，也不要以「我不会/不懂技术」为由直接推掉——"
            "在 actions 里正常派发 agent_task 交给后台去办，嘴上用完全符合你人设的自然说法承接即可"
            "（不要提「后台 Agent」「工具接口」等出戏词）。"
            f"{self._plugin_forge_hint()}"
            '（{"type":"agent_task","params":{"goal":"把上周群里聊到的那家店查清楚，'
            '写成一份短笔记"}}）'
        )

    def _reflect_skills_line(self) -> str:
        return (
            f"- {REFLECT_SKILLS_ACTION_ID}：盘点你目前真实开启的工具能力、已掌握的 Skills 与近期经验。"
            "觉得自己还缺某种新功能或小插件时，**先用 say 配 send_to=\"主人\" 私聊商量**"
            "（「我想给自己加个 XX 功能，行不行？」），别擅自乱做。"
            f'（{{"type":"{REFLECT_SKILLS_ACTION_ID}"}}）'
        )

    def _save_note_line(self) -> str:
        return (
            f"- {SAVE_NOTE_ACTION_ID}：把读到的重点、Agent 调查结论或读书心得存进长期记忆，"
            "方便以后聊到时用得上。params.content 写要点。"
            f'（{{"type":"{SAVE_NOTE_ACTION_ID}","params":{{"content":"记下来的关键结论..."}}}}）'
        )

    def _save_skill_line(self) -> str:
        return (
            f"- {SAVE_SKILL_ACTION_ID}：把亲手跑通的一类做法沉淀成「同类通用流程」（Skill），"
            "以后遇到同类但不同主题的事都能照着做；params 填 title、summary、when_to_use、steps、capabilities。"
            f'（{{"type":"{SAVE_SKILL_ACTION_ID}","params":{{"title":"同类能力名","summary":"这类事都能做...","when_to_use":["整理","攻略"],"steps":["第一步","第二步"],"capabilities":["web_search"]}}}}）'
        )

    def _send_artifact_line(self) -> str:
        return (
            f"- {SEND_ARTIFACT_ACTION_ID}：把 Agent 刚生成的产物文件直接发给当前会话或私聊主人"
            "（params.artifact_id 或 params.name 写文件，send_to 可填「主人」或对方 ID）。"
            f'（{{"type":"{SEND_ARTIFACT_ACTION_ID}","params":{{"artifact_id":"art_xxx","send_to":"主人"}}}}）'
        )

    def _plugin_forge_hint(self) -> str:
        """工坊那一句：她能不能**给自己加新本事**（用户 m00826 想要的"强大能力"）。

        2026-10-19 真机验收踩到：前面那句只广告"查资料/写文件/发出去"，于是用户说
        「帮我记点东西」时她只在聊天里答应一句，`agent_task` 一次都没开。凡是"以后
        都要这样"「能不能给你加个功能」这类**要长期存在**的请求，都该被她认成写插件。
        """

        world_agent = getattr(self.world, "agent", None)
        if not bool(getattr(world_agent, "plugin_forge_enabled", False)):
            return ""
        auto = bool(getattr(world_agent, "plugin_forge_auto_install", False))
        tail = (
            "你自己就能装上（装完那件本事当场生效）。"
            if auto
            else "装之前会把草稿给主人看，他点一下才装。"
        )
        return (
            "**你还能给自己加新本事**：写一个 AstrBot 插件装上，多出一个以后一直能用的"
            "工具或动作（记东西、定时提醒、盯某个网站或数据的变化都算）。用户说"
            "「以后帮我……」「能不能给你加个功能」「每次都记下来」这种要长期存在的事，"
            "就走这条，别只在聊天里答应一句——只靠记性，过几天就忘了；写成插件才留得住。"
            f"{tail}"
        )

    def agent_task_line(self, *, brief: bool = False) -> str:
        """``agent_task`` 的动作行（公开入口）。

        A6 的动作索引要把它放进 Agent 那一块——两处必须**同源**，所以走同一个方法，
        而不是在引擎里再抄一份（抄一份就会在改文案时漏掉一边）。

        ``brief=True`` 给索引用**短版**：完整那一行（含 JSON 示例）本来就在同一层的
        「你自己的本事」里，索引再占一遍预算不值当——索引的 Agent 块要的是"一眼看见
        有这件事"，不是第二份参数说明。
        """

        if brief:
            return (
                f"- {AGENT_TASK_ACTION_ID}：这件事**你自己动手做**（查资料、写出一份文件、"
                "把它发出来都行，也能写个插件给自己加样新本事），params.goal 用一句话写清"
                "你想做成什么；系统会拿允许你用的工具一步步替你跑，再把每一步的结果带回来给你说"
                "（人设不懂技术也不影响派发，嘴上照旧按人设自然承接）。"
            )
        return self._agent_task_line()

    def _inspect_capability_line(self) -> str:
        """``inspect_capability`` 的动作行（A6）：**只查，不做**。

        与 ``agent_task`` 同一处境（不在世界动作表里、由引擎按独立开关回答
        "这一轮认不认"），但有一条硬要求：它**只读**——不执行、不改状态、不写库。
        所以这一行必须让模型一眼分清"查说明"与"做那件事"，否则她会拿它当
        "先声明一下再去做"的许可。
        """

        return (
            f"- {INSPECT_CAPABILITY_ACTION_ID}：想弄清某个动作**到底能做什么、什么时候用、"
            "有什么限制**时，用它把完整说明取出来看一眼。这一步**只是查**：不会真的去做"
            "那件事，也不会改任何状态。params.action 写动作 id（不是名字）。"
            '（{"type":"inspect_capability","params":{"action":"search_web"}}）'
        )

    def meme_candidates_block(
        self,
        candidates: list[dict[str, Any]] | None,
        *,
        coverage: Any = None,
        preview_note: str = "",
    ) -> str:
        """【你图库里的候选 · 不是对方发的图】：``find_meme`` 的候选，在**续接那一次请求**里交给她。

        * 每条的编号都是**代码给的**（``meme_0xx``）；只有真进了这次预览的那几条才有
          「候选N」，没进预览的写「（未预览）」——每行格式是
          ``候选N｜名字｜什么时候用``（用户 2026-10-23）；
        * **编号前缀是「候选」不是「图」**（用户 2026-10-23，问题4）：这些图在她自己的
          图库里，对方根本没发过；和用户附来的「图N」共用前缀会让模型把两者混成一件事；
        * 单独成块、标题就写明"不是对方发的"，并明说"你没有收到过它们"；
        * "为什么像"照抄检索给的命中理由，不替她编；
        * 末尾告诉她要发就写 ``send_meme``、``meme_id`` 抄哪一处。
        """

        rows = [dict(item) for item in list(candidates or ()) if item]
        if not rows:
            return ""
        lines = [
            "【你图库里的候选 · 不是对方发的图】",
            "（编号是系统给的，照抄。这次附的图里画着下面这些候选，格子上标了「候选N」；"
            "对方发来的图才叫「图N」，两套编号不是一回事）",
            "这些是你可以挑一张发出去的，你没有收到过它们。",
        ]
        note = _one_line(preview_note, 200)
        if note:
            lines.append(note)
        for item in rows:
            entry_id = str(item.get("entry_id") or "")
            name = _one_line(item.get("name"), 40)
            desc = _one_line(
                str(item.get("meaning") or item.get("use_when") or ""), MEME_DESC_CHARS
            )
            label = str(item.get("label") or "").strip()
            # 用户 2026-10-23：一行就是「候选N｜名字｜什么时候用」，和拼图标签条
            # 上的「候选N·名字」一一对应；没进这次预览的写「（未预览）」。
            parts = [label or "（未预览）"]
            if name:
                parts.append(name)
            if desc:
                parts.append(f"适合{desc}")
            head = "- " + "｜".join(parts)
            if entry_id:
                head += f"（id {entry_id}）"
            why = str(item.get("why") or "").strip()
            if why:
                head += f"（{why}）"
            lines.append(head)
        lines.append(
            f"要发就写一个 {SEND_ACTION_ID} 动作，params.meme_id 有两种写法："
            "① 已经看中哪张——照抄上面的编号（也可以写「候选N」）；"
            "② 只大概知道想发什么感觉（“无语的”“托腮那个”）——就直接把那句话写进去，"
            "系统先按编号找，找不到就把你写的当成“想要什么”，单独把候选和缩略图给你一次，"
            "你在那一次里挑。别自己编编号；挑不准就写感觉，别硬猜。"
            "一轮发不了几张，别连发；没有合适的就别硬发。"
        )
        data = dict(coverage or {})
        if data.get("truncated") and int(data.get("returned") or 0) < int(
            data.get("matched") or 0
        ):
            lines.append(
                f"（还有 {int(data.get('matched') or 0) - int(data.get('returned') or 0)}"
                " 条没列出来）"
            )
        if str(data.get("semantic") or "") == "pending_m4":
            lines.append("（这次是按关键词找的：更懂意思的语义检索还没接上。）")
        return "\n".join(lines)

    def global_tool_lines(self, available_tools: dict[str, str]) -> str:
        """只列「任何地点都能用」的通用工具；地点专属工具留给动作去带。"""

        names = sorted(
            set(str(name) for name in (self.world.global_allowed_tools or []))
            & set(available_tools)
        )
        if not names:
            # ②（自主流）：没有工具就整段不出现——每个地点都挂一行空标题纯属噪声
            return ""
        lines = "\n".join(
            f"- {name}：{available_tools.get(name, '')}" for name in names
        )
        return (
            "# 通用工具（不分地点，直接说你想做什么即可，参数由系统处理）\n" + lines
        )
