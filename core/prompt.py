"""五层提示词组装（设计文档第 5 章）。

两条路都是「接管模式」（插件自己调 LLM 并约束 JSON 输出），只是用途不同：
- ``build_autonomous_*``：她说话时用（``mode="actions"``）；
- 同一套层也供决策 / 自主行为复用（``mode="plan"`` 等）。

分层顺序按「越稳定越靠前」排：

1. 人设（整段固定）
2. 世界规则（整段固定）
3. 输出格式（整段固定）
4. 当前场景（随移动变化）
5. 运行时状态（每次调用都不同）

这样前 3 层可以在整个会话生命周期里构成同一段前缀，命中 provider 的前缀缓存；
容易变的部分留在后面，不会把它们后面的内容一起打成缓存未命中。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from typing import Any, Callable, Sequence

from . import serial_state
from .memory import RecalledMemory
from .memory_v2.trust_engine import TRUST_PHRASES as _V2_TRUST_PHRASES
from .models import NodeDef, WorldConfig, pronoun_for
from .mood import day_mood_info, desire_text
from .extensions import JsonField, normalize_json_field
from .state import (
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
from .pathfinding import travel_cost
from .tool_policy import allowed_tools
from .agent_tasks import AGENT_TASK_ACTION_ID
from .meme_store import (
    COLLECT_ACTION_ID,
    COLLECT_BATCH_ACTION_ID,
    SEARCH_ACTION_ID,
    SEND_ACTION_ID,
)


from .prompt_layers import (
    PromptLayers,
    layers_for,
    IdentitySceneLayer,
    RuntimeContextLayer,
    OutputFormatLayer,
    TaskPromptsLayer,
)
from .prompt_layers._base import (
    ANSWERED_CHAT_MAX,
    CAPABILITY_INDEX_AGENT_HEADING,
    CAPABILITY_INDEX_HEADING,
    CAPABILITY_INDEX_MAX_CHARS,
    CAPABILITY_INDEX_MAX_CONSTRAINTS,
    CAPABILITY_INDEX_TRUNCATED_NOTE,
    CHATTY_EVENT_ACTIONS,
    CHAT_LINE_CHARS,
    CHAT_THOUGHT_PREFIX,
    CHAT_THOUGHT_RULE,
    CONSTRAINT_MERGE_MIN_HITS,
    CapabilityIndex,
    ECHO_MIN_COUNT,
    ECHO_MIN_SENDERS,
    ECHO_TEXT_CHARS,
    ECHO_WINDOW_SECONDS,
    ELSEWHERE_CHAT_MAX,
    FORWARD_LINE_CHARS,
    GROUP_NORMS_DEFAULT,
    INSPECT_CAPABILITY_ACTION_ID,
    MEME_DESC_CHARS,
    MINE_LINE_CHARS,
    NEWLINE,
    NOTABLE_EVENT_KINDS,
    NO_MEMORY_TEXT,
    PERIOD_RANGES,
    REPLY_BATCH_LINE_CHARS,
    UNLIMITED_BUDGET,
    WEEKDAY_NAMES,
    _CAPTION_BLIND_MARKERS,
    _CONSTRAINT_BUCKETS,
    _PARAM_KEY_WORDS,
    _REASONING_LABELS,
    _REASONING_ORDER,
    _SENTENCE_TAILS,
    _TOOL_CATEGORY_ORDER,
    _TOOL_CATEGORY_WORDS,
    _addressing_hint,
    _addressing_labels,
    _affect_hint,
    _constraint_bucket,
    _duration_text,
    _dwell_text,
    _echo_key,
    _field,
    _fingerprint,
    _is_image_echo_row,
    _mentions_me,
    _one_line,
    _router_hint,
    _row_has_pictures,
    _short,
    _tool_category,
    _valence_hint,
    approx_tokens,
    clip_line,
    clock_line,
    clock_text,
    collapse_echo_chains,
    image_captions_of,
    lean_prompt,
    merge_repeated_constraints,
    period_of,
    prompt_section_index,
    readable_caption,
    render_capability_index,
    render_grouped_capability_index,
)


class PromptBuilder:
    """把世界状态渲染成提示词（Facade + 分层组装委托）。"""

    def __init__(
        self,
        world: WorldConfig,
        tick_seconds: float = 60.0,
        now_provider: Any = None,
    ) -> None:
        self.world = world
        self.tick_seconds = max(1.0, float(tick_seconds or 60.0))
        # 取当前时间的回调（引擎传 local_now 进来）：提示词里要告诉她"现在几点、什么时候段"，
        # 否则模型分不清深夜该睡觉、白天才该小睡。
        self.now_provider = now_provider
        # 最近一次渲染出来的第 5 层（``runtime_in_user`` 打开时它不进 system，
        # 由调用方拼到 user 消息开头；用户 m21391）
        self.last_runtime_block: str = ""
        self._reach_cache: dict[str, str] = {}
        # A6：动作能力索引的两个注入点（都由引擎装；不装 = 这一层与加这个功能之前
        # **逐字节相同**，所以老的直接调用方与老测试一个字都不用改）。
        #
        # * ``capability_renderer``：``(state, node, hidden) -> CapabilityIndex | str``，
        #   引擎用它做"按地点 / 状态筛选 + 有预算的渲染"（纯代码，零模型调用）；
        # * ``inspect_actions_provider``：``() -> 可迭代的 id``，引擎按只读详情那**一个**
        #   独立开关回答"这一轮她能不能写 inspect_capability"。
        self.capability_renderer: Callable[..., Any] | None = None
        self.inspect_actions_provider: Callable[[], Any] | None = None
        self.agent_capabilities_provider: Callable[[], Any] | None = None

    def set_capability_providers(
        self,
        *,
        renderer: Callable[..., Any] | None = None,
        inspect_actions: Callable[[], Any] | None = None,
        agent_capabilities: Callable[[], Any] | None = None,
    ) -> None:
        """装（或卸掉）A6 的注入点；坏值当"没装"，绝不抛。

        为什么不把索引直接塞进提示词字符串：索引要读宿主工具清单、地点、状态与
        人工锁，这些只有引擎手里有；提示词层只该负责"怎么排版、超预算砍谁"。
        """

        self.capability_renderer = renderer if callable(renderer) else None
        self.inspect_actions_provider = inspect_actions if callable(inspect_actions) else None
        self.agent_capabilities_provider = agent_capabilities if callable(agent_capabilities) else None

    def _agent_capabilities_text(self) -> str:
        """当前实际开启的 Agent 能力摘要（按开关与宿主工具决定，静态缓存友好）。"""

        provider = getattr(self, "agent_capabilities_provider", None)
        if not callable(provider):
            return ""
        try:
            return str(provider() or "").strip()
        except Exception:
            return ""

    def _capability_index_text(
        self, state: Any, node: Any, hidden: set[str] | None = None
    ) -> str:
        """问一次引擎要这一轮的动作索引；没装 / 出任何问题一律回空串（绝不影响回话）。"""

        renderer = self.capability_renderer
        if not callable(renderer):
            return ""
        try:
            produced = renderer(state, node, hidden or set())
        except Exception:
            return ""
        text = getattr(produced, "text", produced)
        return str(text or "").strip()

    def _inspect_action_ids(self) -> set[str]:
        """这一轮她能不能写 ``inspect_capability``（问引擎的独立开关）。"""

        provider = self.inspect_actions_provider
        if not callable(provider):
            return set()
        try:
            return {str(item) for item in (provider() or ())}
        except Exception:
            return set()

    def _now(self) -> datetime | None:
        if self.now_provider is None:
            return None
        try:
            value = self.now_provider()
        except Exception:
            return None
        return value if isinstance(value, datetime) else None

    @staticmethod
    def _clock_line(now: datetime) -> str:
        """「现在是…」那一行：日期 + 星期 + 时间 + 时段。"""

        return clock_line(now)

    def _memory_stamp(self, created_at: float, now: datetime | None) -> str:
        """记忆的时间标签：日期 + 时段（今年只写月-日，往年带上年份）。

        只有日期的话，"早上跟她聊了什么"和"半夜跟她聊了什么"在记忆里长得一模一样，
        她回忆起来就会串。
        """

        if not created_at:
            return ""
        try:
            moment = datetime.fromtimestamp(created_at, tz=now.tzinfo if now else None)
        except Exception:
            return ""
        period = period_of(moment.hour)
        if now is not None and moment.year == now.year:
            return f"{moment.strftime('%m-%d')} {period}"
        return f"{moment.strftime('%Y-%m-%d')} {period}"

    def set_world(self, world: WorldConfig) -> None:
        self.world = world
        self._reach_cache.clear()

    def set_tick_seconds(self, tick_seconds: float) -> None:
        self.tick_seconds = max(1.0, float(tick_seconds or 60.0))
        self._reach_cache.clear()

    FACT_KIND_ORDER = ("基本信息", "关系", "约定", "喜好", "厌恶", "习惯", "近况", "other")

    FACT_KIND_LABELS = {
        "基本信息": "关于他",
        "关系": "他身边的人",
        "约定": "你们的约定",
        "喜好": "他喜欢",
        "厌恶": "他不喜欢",
        "习惯": "他的习惯",
        "近况": "他最近",
        "other": "其他",
    }

    TRUST_PHRASES: tuple[tuple[float, str], ...] = _V2_TRUST_PHRASES

    def build_autonomous_system_prompt(
        self,
        *,
        persona_text: str,
        state: WorldState,
        node: NodeDef | None,
        available_tools: dict[str, str],
        memories: list[RecalledMemory] | None = None,
        engagement_hint: str = "",
        extra_notes: list[str] | None = None,
        max_messages: int = 3,
        recent_chat: list[dict[str, Any]] | None = None,
        other_context: str = "",
        reasoning: bool = True,
        mode: str = "actions",
        style_block: str = "",
        weather: str = "",
        recent_search: str = "",
        abilities_line: str = "",
        aftermath_block: str = "",
        pending_event: str = "",
        event_journal: str = "",
        daily_overview: str = "",
        # P3-4 / P4-2：经验与 skill 两段（引擎算好传进来；不传就是空串）
        experiences_block: str = "",
        skills_block: str = "",
        manual_block: str = "",
        group_norms: str = "",
        group_block: str = "",
        situation_block: str = "",
        session_directory: str = "",
        session_directory_runtime: str = "",
        current_session: str = "",
        session_labels: dict[str, str] | None = None,
        chat_images: dict[str, str] | None = None,
        meme_images: list[dict[str, Any]] | None = None,
        meme_actions: Any = None,
        agent_actions: Any = None,
        profile_text: str = "",
        hidden_actions: set[str] | None = None,
        samples: list[dict[str, Any]] | None = None,
        wants_touch: bool = False,
        json_fields: Any = (),
        answering: bool = False,
        tease: bool = False,
        topic: bool = False,
        cold_split: bool | None = None,
        runtime_in_user: bool = False,
    ) -> str:
        """接管模式：完整五层，含 JSON 输出约束。

        ``runtime_in_user``（用户 m21391）：把第 5 层「运行时状态」整段挪到 user 消息
        最前面，system 只留变动很少的部分（人设、说明书、输出格式、场景与工具清单、
        动作索引、打算、声音样例）。每轮都变的时间/地点/心情/记忆不再踢掉 system 前缀，
        别的插件往 system 里注的东西也稳得住。挪走的原文记在 ``last_runtime_block``，
        由调用方原样拼到 user 消息开头。

        ``mode`` 决定第 3 层讲的是 actions 还是 plan；两种模式共用前两层，
        所以计划决策和回复决策能吃到同一段前缀缓存。

        ``chat_images``：这一轮附给主模型的聊天记录图片（``地址 -> 图N``）。

        ``wants_touch``：有扩展声明要"他这一轮碰了她哪儿"时才加那个字段；
        没人声明时这一层与以前**逐字相同**（不留任何痕迹、也不多花 token）。

        ``json_fields``：扩展自己声明的字段（``ExtensionSpec.json_fields``），
        一起写在第 3 层里；没人声明时这一层同样逐字不变。

        ``meme_actions``：表情包那三个动作里**引擎这一轮真的认**的那些（M3）。
        不传（``None``）时维持 M2 的老口径：只看 ``meme_images`` 里有没有带编号的图；
        传了空集就是"总开关关着"，这一层与"系统没有这套东西"逐字节一致（方案 §2.1）。

        ``tease``：回话轮次要不要给她「损一句」的字段（表达变奏，用户 m00001 的 C）；
        不传 / False 时这一层与以前逐字节相同。

        ``agent_actions``：B3 的 ``agent_task`` 引擎这一轮认不认。**不传就是不出现**
        （与表情包那条老口径不同：执行器只有引擎开着才有，提示词层不自己发明 type）。
        """

        layers = []
        persona = self.persona_layer(persona_text)
        if persona:
            layers.append(f"# ========== 第 1 层：你是谁 ==========\n{persona}")
        layers.append(f"# ========== 第 2 层：世界规则 ==========\n{self.world_layer()}")
        layers.append(
            "# ========== 第 3 层：输出格式 ==========\n"
            + self.format_layer(
                max_messages=max_messages,
                reasoning=reasoning,
                mode=mode,
                multi_session=bool(session_directory),
                wants_touch=wants_touch,
                json_fields=json_fields,
                answering=answering,
                tease=tease,
                topic=topic,
                cold_split=cold_split,
            )
        )
        layers.append(
            "# ========== 第 4 层：当前场景 ==========\n"
            + self.scene_layer(
                node,
                available_tools,
                hidden_actions,
                meme_images,
                meme_actions,
                agent_actions,
                # A6：动作能力索引（引擎装的渲染器算出来的一段纯文本；没装 = 空串，
                # 这一层与加这个功能之前逐字节相同）。**它不额外调模型**：筛选与渲染
                # 全在代码里，见 core/engine.py 的 `capability_index_render`。
                self._capability_index_text(state, node, hidden_actions),
            )
        )
        if session_directory:
            # 她能在哪几个地方说话（会话组才有多个）：挑落点、单独跟人说一句都用它
            layers.append("# ========== 你能说话的地方 ==========\n" + session_directory)
        runtime_text = (
            "# ========== 第 5 层：运行时状态 ==========\n"
            + self.runtime_layer(
                state,
                node=node,
                memories=memories,
                engagement_hint=engagement_hint,
                extra_notes=extra_notes,
                recent_chat=recent_chat,
                other_context=other_context,
                style_block=style_block,
                weather=weather,
                recent_search=recent_search,
                abilities_line=abilities_line,
                aftermath_block=aftermath_block,
                pending_event=pending_event,
                event_journal=event_journal,
                daily_overview=daily_overview,
                experiences_block=experiences_block,
                skills_block=skills_block,
                manual_block=manual_block,
                group_norms=group_norms,
                group_block=group_block,
                situation_block=situation_block,
                current_session=current_session,
                session_labels=session_labels,
                chat_images=chat_images,
                meme_images=meme_images,
                meme_actions=meme_actions,
                profile_text=profile_text,
                session_directory_runtime=session_directory_runtime,
            )
        )
        self.last_runtime_block = runtime_text
        if not runtime_in_user:
            layers.append(runtime_text)
        # T12 Step 1：她自己手头有打算时才出现（没打算 = 这段一个字都不出现）。
        # 放在「最后确认」之前：它半小时才变一次，不会每轮都把缓存前缀踢掉。
        intention_block = self.intention_layer(state)
        if intention_block:
            layers.append(intention_block)
        pacing_block = OutputFormatLayer.agency_pacing_layer(state, self.world)
        if pacing_block:
            layers.append(pacing_block)
        layers.append(
            self.reminder_layer(mode, multi_session=bool(session_directory))
        )
        # 声音样例放在**最后**：
        # - 它是每轮轮换的（按口吻挑不同的样例），放在前面会把后面所有内容
        #   （世界规则、动作清单、状态、聊天记录）一起踢出缓存前缀；
        # - 放最后正好吃"近因效应"——越靠近这一轮的输出，越影响她怎么说话。
        sample_text = self.samples_layer(
            samples, pronoun=pronoun_for(getattr(self.world, "gender", "female"))
        )
        if sample_text:
            layers.append(sample_text)
        return "\n\n".join(layers)

    AUTONOMOUS_MANNERS = (
        "# 说话时的分寸（自己开口时都按这个来）\n"
        "- 这几句是**你自己想说**的，不是被谁问到的：别写成在向全场吆喝、招呼、招揽；\n"
        "- 不要推销、不要讨好（例如「想吃吗」「吱一声」「要的扣 1」「我给你留了一份」）；\n"
        "- 不要和最近说过的话重复，换一种说法和句式；\n"
        "- 某个话题还留在你的记忆 / 备忘里，**不代表要再答一遍**：那只是你还记得；\n"
        "- 只有别人又说了新话、有个问题还没答完、或者真出了新事情，才接着往下说；\n"
        "- 你上一句没人接时，优先说你自己的状态或正在做的事，要不就安静；\n"
        "- 真要延续旧话题就用「刚才那个……」补新的信息，别把上次的结论再讲一遍；\n"
        "- 真没什么想说的就**保持安静**——不开口比硬找一句更像真人。\n"
    )

    VOICE_SCENES = (
        ("daily", "日常接话：他说了句今天怎么样、在干嘛、刚下班，她随口接一句"),
        ("ask", "她自己起头：想找他说话、想问一句、想讨点东西"),
        ("share", "她刚做完一件小事，回来说一句（不是汇报，是顺口一提）"),
        ("group", "群里有人说话，她插一句（旁边还有别人，不是一对一）"),
        ("quiet", "没什么可说的：只有半句、一个语气词、或者干脆不接"),
        ("tease", "被撩被夸：接不住、嘴硬、反撩回去"),
        ("praise", "她讨夸成功、或者自己做成一件小事之后的小得意"),
        ("snap", "被怼：顶一句，短、平、不带火气"),
        ("ignored", "她说了话没人接：自己收住，不追问"),
        ("boundary", "越界请求：要照片那种，按亲密度拒绝"),
        ("comfort", "他难过：不吵不闹，陪着说一句"),
        ("night", "深夜、困了、想睡：话更少更软"),
    )

    INTENT_CHOICES = (
        "闲聊",
        "夸她",
        "阴阳/挤对",
        "试探",
        "开玩笑",
        "求安慰",
        "求助",
        "越界越线",
        "邀约/叫你做事",
        "别的",
    )

    # ---------------- 分层构建器委托（Facade） ----------------

    def persona_layer(self, persona_text: str) -> str:
        return layers_for(self).identity_scene.persona_layer(persona_text)

    def world_layer(self) -> str:
        return layers_for(self).identity_scene.world_layer()

    def ability_map(self) -> str:
        return layers_for(self).identity_scene.ability_map()

    def reach_table(self, node_id: str, *, with_actions: bool=True) -> str:
        return layers_for(self).identity_scene.reach_table(node_id, with_actions=with_actions)

    def _action_names(self, node_id: str) -> str:
        return layers_for(self).identity_scene._action_names(node_id)

    def remote_action_hint(self, node_id: str, hidden: set[str] | None=None) -> str:
        return layers_for(self).identity_scene.remote_action_hint(node_id, hidden)

    def precondition_hints(self, node_id: str) -> str:
        return layers_for(self).identity_scene.precondition_hints(node_id)

    def scene_layer(self, node: NodeDef | None, available_tools: dict[str, str], hidden_actions: set[str] | None=None, meme_images: list[dict[str, Any]] | None=None, meme_actions: Any=None, agent_actions: Any=None, capability_index: str='') -> str:
        return layers_for(self).identity_scene.scene_layer(node, available_tools, hidden_actions, meme_images, meme_actions, agent_actions, capability_index)

    @staticmethod
    def _capability_index_block(capability_index: str) -> str:
        return IdentitySceneLayer._capability_index_block(capability_index)

    def _action_usable_now(self, action: Any) -> bool:
        return layers_for(self).identity_scene._action_usable_now(action)

    @staticmethod
    def _looks_like_lookup(action: Any) -> bool:
        return IdentitySceneLayer._looks_like_lookup(action)

    def search_hint(self, actions: list[Any]) -> str:
        return layers_for(self).identity_scene.search_hint(actions)

    def _param_keys(self, action: Any) -> list[str]:
        return layers_for(self).identity_scene._param_keys(action)

    def _action_line(self, action: Any, tools: dict[str, str] | None=None, *, compact: bool=False) -> str:
        return layers_for(self).identity_scene._action_line(action, tools, compact=compact)

    def _meme_action_line(self, meme_images: list[dict[str, Any]] | None, *, always_show: bool=False) -> str:
        return layers_for(self).identity_scene._meme_action_line(meme_images, always_show=always_show)

    def _meme_search_line(self) -> str:
        return layers_for(self).identity_scene._meme_search_line()

    def _meme_send_line(self) -> str:
        return layers_for(self).identity_scene._meme_send_line()

    def _agent_task_line(self) -> str:
        return layers_for(self).identity_scene._agent_task_line()

    def _plugin_forge_hint(self) -> str:
        return layers_for(self).identity_scene._plugin_forge_hint()

    def agent_task_line(self, *, brief: bool=False) -> str:
        return layers_for(self).identity_scene.agent_task_line(brief=brief)

    def _inspect_capability_line(self) -> str:
        return layers_for(self).identity_scene._inspect_capability_line()

    def meme_candidates_block(self, candidates: list[dict[str, Any]] | None, *, coverage: Any=None, preview_note: str='') -> str:
        return layers_for(self).identity_scene.meme_candidates_block(candidates, coverage=coverage, preview_note=preview_note)

    def global_tool_lines(self, available_tools: dict[str, str]) -> str:
        return layers_for(self).identity_scene.global_tool_lines(available_tools)

    def runtime_layer(self, state: WorldState, *, node: NodeDef | None, memories: list[RecalledMemory] | None=None, engagement_hint: str='', other_context: str='', extra_notes: list[str] | None=None, generic_memories: list[str] | None=None, focus_user: str='', recent_chat: list[dict[str, Any]] | None=None, style_block: str='', weather: str='', recent_search: str='', abilities_line: str='', aftermath_block: str='', pending_event: str='', event_journal: str='', daily_overview: str='', experiences_block: str='', skills_block: str='', manual_block: str='', group_norms: str='', group_block: str='', situation_block: str='', hidden_actions: set[str] | None=None, current_session: str='', session_labels: dict[str, str] | None=None, chat_images: dict[str, str] | None=None, meme_images: list[dict[str, Any]] | None=None, meme_actions: set[str] | None=None, profile_text: str='', session_directory_runtime: str='') -> str:
        return layers_for(self).runtime_context.runtime_layer(state, node=node, memories=memories, engagement_hint=engagement_hint, other_context=other_context, extra_notes=extra_notes, generic_memories=generic_memories, focus_user=focus_user, recent_chat=recent_chat, style_block=style_block, weather=weather, recent_search=recent_search, abilities_line=abilities_line, aftermath_block=aftermath_block, pending_event=pending_event, event_journal=event_journal, daily_overview=daily_overview, experiences_block=experiences_block, skills_block=skills_block, manual_block=manual_block, group_norms=group_norms, group_block=group_block, situation_block=situation_block, hidden_actions=hidden_actions, current_session=current_session, session_labels=session_labels, chat_images=chat_images, meme_images=meme_images, meme_actions=meme_actions, profile_text=profile_text, session_directory_runtime=session_directory_runtime)

    def _due_open_topics(self, state: WorldState, session_key: str, *, focus_user: str='') -> list[dict[str, Any]]:
        return layers_for(self).runtime_context._due_open_topics(state, session_key, focus_user=focus_user)

    def _dwell_minutes(self, state: WorldState) -> float:
        return layers_for(self).runtime_context._dwell_minutes(state)

    @staticmethod
    def _state_block(state: WorldState, *, dwell_minutes: float=0.0, tick_seconds: float=60.0) -> str:
        return RuntimeContextLayer._state_block(state, dwell_minutes=dwell_minutes, tick_seconds=tick_seconds)

    def action_label(self, action_id: Any) -> str:
        return layers_for(self).runtime_context.action_label(action_id)

    def node_label(self, node_id: Any) -> str:
        return layers_for(self).runtime_context.node_label(node_id)

    @staticmethod
    def _trivial_event(item: dict[str, Any]) -> bool:
        return RuntimeContextLayer._trivial_event(item)

    def _event_line(self, item: dict[str, Any]) -> str:
        return layers_for(self).runtime_context._event_line(item)

    def _in_progress_block(self, state: WorldState) -> str:
        return layers_for(self).runtime_context._in_progress_block(state)

    def external_state_block(self, state: WorldState) -> str:
        return layers_for(self).runtime_context.external_state_block(state)

    @staticmethod
    def _inner_voice(state: WorldState) -> str:
        return RuntimeContextLayer._inner_voice(state)

    def render_chat_rows(self, rows: list[dict[str, Any]], line_chars: int, *, marks: dict[str, str] | None=None, seen: set[str] | None=None, now: datetime | None=None, forward_short: bool=True, current_session: str='') -> tuple[list[str], bool]:
        return layers_for(self).runtime_context.render_chat_rows(rows, line_chars, marks=marks, seen=seen, now=now, forward_short=forward_short, current_session=current_session)

    def chat_blocks(self, recent_chat: list[dict[str, Any]] | None, summary: str='', note: str='', *, summaries: dict[str, Any] | None=None, answered_max: int=-1, elsewhere_max: int=-1, preview: str='', replied_until: float=0.0, replied_seq: int=0, recent_replies: list[Any] | None=None, mine_names: list[str] | None=None, current_session: str='', session_labels: dict[str, str] | None=None, image_marks: dict[str, str] | None=None, meme_images: list[dict[str, Any]] | None=None, meme_actions: set[str] | None=None) -> list[str]:
        return layers_for(self).runtime_context.chat_blocks(recent_chat, summary, note, summaries=summaries, answered_max=answered_max, elsewhere_max=elsewhere_max, preview=preview, replied_until=replied_until, replied_seq=replied_seq, recent_replies=recent_replies, mine_names=mine_names, current_session=current_session, session_labels=session_labels, image_marks=image_marks, meme_images=meme_images, meme_actions=meme_actions)

    def _image_captions_by_ref(self, items: list[dict[str, Any]]) -> dict[str, str]:
        return layers_for(self).runtime_context._image_captions_by_ref(items)

    def meme_images_block(self, meme_images: list[dict[str, Any]] | None, captions: dict[str, str] | None=None, *, collect_enabled: bool=True) -> str:
        return layers_for(self).runtime_context.meme_images_block(meme_images, captions, collect_enabled=collect_enabled)

    def bot_name_list(self, state: Any) -> list[str]:
        return layers_for(self).runtime_context.bot_name_list(state)

    def _chat_time(self, at: float, now: datetime | None) -> str:
        return layers_for(self).runtime_context._chat_time(at, now)

    def render_json_fields(self, fields: Any) -> str:
        return layers_for(self).output_format.render_json_fields(fields)

    def _handiness_fields(self) -> str:
        return layers_for(self).output_format._handiness_fields()

    def legacy_reply_schema(self) -> bool:
        return layers_for(self).output_format.legacy_reply_schema()

    def cold_accounting_enabled(self) -> bool:
        return layers_for(self).output_format.cold_accounting_enabled()

    def format_layer(self, *, max_messages: int=3, reasoning: bool=True, mode: str='actions', multi_session: bool=False, wants_touch: bool=False, json_fields: Any=(), answering: bool=False, tease: bool=False, topic: bool=False, cold_split: bool | None=None) -> str:
        return layers_for(self).output_format.format_layer(max_messages=max_messages, reasoning=reasoning, mode=mode, multi_session=multi_session, wants_touch=wants_touch, json_fields=json_fields, answering=answering, tease=tease, topic=topic, cold_split=cold_split)

    @staticmethod
    def temp_closing_note() -> str:
        return OutputFormatLayer.temp_closing_note()

    @staticmethod
    def intention_layer(state: Any) -> str:
        return OutputFormatLayer.intention_layer(state)

    @staticmethod
    def reminder_layer(mode: str='actions', *, multi_session: bool=False) -> str:
        return OutputFormatLayer.reminder_layer(mode, multi_session=multi_session)

    @staticmethod
    def _place_reminder(multi_session: bool) -> str:
        return OutputFormatLayer._place_reminder(multi_session)

    def profile_block(self, person: Any, others: list[dict[str, Any]] | None=None, *, limit_others: int=5, date_text: str='', trust_rows: list[dict[str, Any]] | None=None, group_ignore_receipt: dict[str, Any] | None=None) -> str:
        return layers_for(self).runtime_context.profile_block(person, others, limit_others=limit_others, date_text=date_text, trust_rows=trust_rows, group_ignore_receipt=group_ignore_receipt)

    @classmethod
    def _trust_phrase(cls, value: Any) -> str:
        return RuntimeContextLayer._trust_phrase.__func__(cls, value)

    def _talked_ago_line(self, person: Any, now: datetime | None=None) -> str:
        return layers_for(self).runtime_context._talked_ago_line(person, now)

    def _fact_lines(self, person: Any) -> list[str]:
        return layers_for(self).runtime_context._fact_lines(person)

    def scene_compact(self, node: NodeDef | None, *, hidden: set[str] | None=None) -> str:
        return layers_for(self).runtime_context.scene_compact(node, hidden=hidden)

    @staticmethod
    def reply_batch_rows(entries: list[dict[str, Any]] | None, *, user_name: str='', text: str='', fallback_at: float=0.0) -> list[dict[str, Any]]:
        return TaskPromptsLayer.reply_batch_rows(entries, user_name=user_name, text=text, fallback_at=fallback_at)

    def build_reply_user_prompt(self, *, entries: list[dict[str, Any]] | None=None, user_name: str='', text: str='', is_private: bool=False, addressing: str='direct', from_session: str='', image_marks: dict[str, str] | None=None, meme_presets: list[dict[str, Any]] | None=None, scene: str='', bubbles: bool=False) -> str:
        return layers_for(self).task_prompts.build_reply_user_prompt(entries=entries, user_name=user_name, text=text, is_private=is_private, addressing=addressing, from_session=from_session, image_marks=image_marks, meme_presets=meme_presets, scene=scene, bubbles=bubbles)

    def build_autonomous_user_prompt(self, reason: str, context: str='') -> str:
        return layers_for(self).task_prompts.build_autonomous_user_prompt(reason, context)

    def build_autonomous_speech_prompt(self, *, persona_text: str, action_label: str, intent: str='', scene: str='', state_line: str='', recent_said: list[str] | None=None, max_messages: int=3, style_block: str='', location: str='', audience: str='', recent_chat: list[str] | None=None, bridge: bool=False, chat_lines: list[str] | None=None, situation: str='', memories: list[Any] | None=None) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_autonomous_speech_prompt(persona_text=persona_text, action_label=action_label, intent=intent, scene=scene, state_line=state_line, recent_said=recent_said, max_messages=max_messages, style_block=style_block, location=location, audience=audience, recent_chat=recent_chat, bridge=bridge, chat_lines=chat_lines, situation=situation, memories=memories)

    def _event_digest_block(self, state: WorldState) -> str:
        return layers_for(self).task_prompts._event_digest_block(state)

    def _schedule_digest_block(self, state: WorldState) -> str:
        return layers_for(self).task_prompts._schedule_digest_block(state)

    def build_reply_followup_prompt(self, hint: str, tool_result: str, *, no_search: bool=False, event_digest: str='', said: list[str] | None=None) -> str:
        return layers_for(self).task_prompts.build_reply_followup_prompt(hint, tool_result, no_search=no_search, event_digest=event_digest, said=said)

    def build_wait_reply_prompt(self, *, said: str, minutes: float=0.0, attempt: int=1, total: int=1, doing: str='', matter: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_wait_reply_prompt(said=said, minutes=minutes, attempt=attempt, total=total, doing=doing, matter=matter)

    def build_plan_home_prompt(self, *, reason: str='', steps: str='', places: list[tuple[str, str]] | None=None, current: str='', last_speaker: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_plan_home_prompt(reason=reason, steps=steps, places=places, current=current, last_speaker=last_speaker)

    def build_action_generator_prompt(self, *, persona_text: str, zone_name: str, zone_note: str, nodes: list[dict[str, Any]], existing_actions: list[str], tools: list[str], per_node: int) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_action_generator_prompt(persona_text=persona_text, zone_name=zone_name, zone_note=zone_note, nodes=nodes, existing_actions=existing_actions, tools=tools, per_node=per_node)

    def build_node_generator_prompt(self, *, persona_text: str, zone_name: str, zone_note: str, existing_nodes: list[str], count: int) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_node_generator_prompt(persona_text=persona_text, zone_name=zone_name, zone_note=zone_note, existing_nodes=existing_nodes, count=count)

    def build_memory_summary_prompt(self, *, node_name: str, lines: list[str], hints: list[str] | None=None, max_chars: int=60) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_memory_summary_prompt(node_name=node_name, lines=lines, hints=hints, max_chars=max_chars)

    def build_meme_collect_review_prompt(self, *, candidate_block: str, persona_text: str='', image_count: int=0, max_items: int=18) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_meme_collect_review_prompt(candidate_block=candidate_block, persona_text=persona_text, image_count=image_count, max_items=max_items)

    def build_schedule_intent_prompt(self, *, schedule_id: str, when: str, where: str, state_hint: str, chat_note: str, persona: str='', steps: list[dict[str, Any]], schedule_note: str='', chain_labels: list[str] | None=None) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_schedule_intent_prompt(schedule_id=schedule_id, when=when, where=where, state_hint=state_hint, chat_note=chat_note, persona=persona, steps=steps, schedule_note=schedule_note, chain_labels=chain_labels)

    def build_command_prompt(self, *, command: str, hint: str, intent: str, state_text: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_command_prompt(command=command, hint=hint, intent=intent, state_text=state_text)

    def build_schedule_action_prompt(self, *, op: str, intent: str, actions: list[str], current: str, now: Any=None, sessions: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_schedule_action_prompt(op=op, intent=intent, actions=actions, current=current, now=now, sessions=sessions)

    def build_recall_query_prompt(self, *, intent: str, node_names: list[str], zone_names: list[str], memory_types: list[str]) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_recall_query_prompt(intent=intent, node_names=node_names, zone_names=zone_names, memory_types=memory_types)

    def build_tool_params_prompt(self, *, tool_name: str, tool_description: str, param_text: str, intent: str, recent_chat: list[dict[str, Any]] | None=None, previous_results: str='', error_hint: str='', extra_rules: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_tool_params_prompt(tool_name=tool_name, tool_description=tool_description, param_text=param_text, intent=intent, recent_chat=recent_chat, previous_results=previous_results, error_hint=error_hint, extra_rules=extra_rules)

    def build_tool_choice_prompt(self, *, tools: list[dict[str, str]], intent: str, recent_chat: list[dict[str, Any]] | None=None) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_tool_choice_prompt(tools=tools, intent=intent, recent_chat=recent_chat)

    def build_search_gap_prompt(self, *, topic: str, known: list[str], date_text: str='', limit: int=2) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_search_gap_prompt(topic=topic, known=known, date_text=date_text, limit=limit)

    def build_search_continue_prompt(self, *, topic: str, asked: list[str], points: list[str], date_text: str='', limit: int=2) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_search_continue_prompt(topic=topic, asked=asked, points=points, date_text=date_text, limit=limit)

    def build_search_topic_prompt(self, *, where: str, state_hint: str, chat_lines: list[str] | None=None, persona_text: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_search_topic_prompt(where=where, state_hint=state_hint, chat_lines=chat_lines, persona_text=persona_text)

    def build_search_digest_prompt(self, *, topic: str, materials: list[str], limit: int=6, date_text: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_search_digest_prompt(topic=topic, materials=materials, limit=limit, date_text=date_text)

    def build_search_answer_prompt(self, *, topic: str, materials: list[str], limit: int=6, date_text: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_search_answer_prompt(topic=topic, materials=materials, limit=limit, date_text=date_text)

    def build_consolidate_prompt(self, *, persona_text: str='', chat_lines: list[str] | None=None, memories: list[str] | None=None, profiles: list[str] | None=None, pending: list[str] | None=None, date_text: str='', mode: str='full', max_items: int=12, nodes: list[tuple[str, str]] | None=None) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_consolidate_prompt(persona_text=persona_text, chat_lines=chat_lines, memories=memories, profiles=profiles, pending=pending, date_text=date_text, mode=mode, max_items=max_items, nodes=nodes)

    def build_event_package_prompt(self, *, persona_brief: str, scene_line: str, state_line: str, thread_digest: str='', recent_titles: list[str] | None=None, red_lines: list[str] | None=None, seed: str='', tier: str='small', recent_memories: list[str] | None=None, genre: dict[str, Any] | None=None, genre_scale: str='', chat_summary: str='', current_action: str='', recent_hooks: list[str] | None=None, time_line: str='', weather_line: str='', retry_feedback: str='', pronoun: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_event_package_prompt(persona_brief=persona_brief, scene_line=scene_line, state_line=state_line, thread_digest=thread_digest, recent_titles=recent_titles, red_lines=red_lines, seed=seed, tier=tier, recent_memories=recent_memories, genre=genre, genre_scale=genre_scale, chat_summary=chat_summary, current_action=current_action, recent_hooks=recent_hooks, time_line=time_line, weather_line=weather_line, retry_feedback=retry_feedback, pronoun=pronoun)

    def build_event_decision_prompt(self, *, persona_text: str, title: str, hook: str, options: list[str], state_line: str='', ability_line: str='', suggestions: str='', second_round: bool=False, scene_note: str='', action_lines: str='', observations: str='', act_rounds_left: int=0, session_directory: str='', stake: str='', tier: str='', failures: str='', trust_block: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_event_decision_prompt(persona_text=persona_text, title=title, hook=hook, options=options, state_line=state_line, ability_line=ability_line, suggestions=suggestions, second_round=second_round, scene_note=scene_note, action_lines=action_lines, observations=observations, act_rounds_left=act_rounds_left, session_directory=session_directory, stake=stake, tier=tier, failures=failures, trust_block=trust_block)

    def build_event_settle_prompt(self, *, title: str, hook: str, desc: str, tier_label: str, state_line: str='', suggestions_digest: str='', next_step_hint: str='', fail_menu: list[str] | None=None, must_continue: bool=False, pronoun: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_event_settle_prompt(title=title, hook=hook, desc=desc, tier_label=tier_label, state_line=state_line, suggestions_digest=suggestions_digest, next_step_hint=next_step_hint, fail_menu=fail_menu, must_continue=must_continue, pronoun=pronoun)

    def build_event_speech_prompt(self, *, persona_text: str, title: str, lead: str='', initial: str='', current: str='', desc: str='', tier_label: str='', outcome: str='', followup: str='', audience: str='', contributions: str='', last_line: str='', revision: int=0, shared: bool=True) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_event_speech_prompt(persona_text=persona_text, title=title, lead=lead, initial=initial, current=current, desc=desc, tier_label=tier_label, outcome=outcome, followup=followup, audience=audience, contributions=contributions, last_line=last_line, revision=revision, shared=shared)

    def build_help_ask_prompt(self, *, persona_text: str, title: str, hook: str, lead: str='', recent_chat: list[dict[str, Any]] | None=None, trust_block: str='', urgent: bool=False) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_help_ask_prompt(persona_text=persona_text, title=title, hook=hook, lead=lead, recent_chat=recent_chat, trust_block=trust_block, urgent=urgent)

    def build_help_remind_prompt(self, *, persona_text: str, title: str, hook: str, asked: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_help_remind_prompt(persona_text=persona_text, title=title, hook=hook, asked=asked)

    def build_suggestion_filter_prompt(self, *, title: str, hook: str, her_plan: str, messages: list[str], red_lines: list[str] | None=None, pronoun: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_suggestion_filter_prompt(title=title, hook=hook, her_plan=her_plan, messages=messages, red_lines=red_lines, pronoun=pronoun)

    def build_persona_brief_prompt(self, *, persona_text: str, limit: int=250) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_persona_brief_prompt(persona_text=persona_text, limit=limit)

    def build_persona_review_prompt(self, *, persona_text: str, pronoun: str='她', length_hint: str='') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_persona_review_prompt(persona_text=persona_text, pronoun=pronoun, length_hint=length_hint)

    def build_analyst_prompt(self, *, state: WorldState, node: NodeDef | None, user_text: str='', user_name: str='', recent_chat: list[dict[str, Any]] | None=None, profile_text: str='', memories: list[Any] | None=None, other_context: str='', open_topics_text: str='', prev_analysis: str='', pronoun: str='她') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_analyst_prompt(state=state, node=node, user_text=user_text, user_name=user_name, recent_chat=recent_chat, profile_text=profile_text, memories=memories, other_context=other_context, open_topics_text=open_topics_text, prev_analysis=prev_analysis, pronoun=pronoun)

    def build_analyst_prompt_v1(self, *, state: WorldState, node: NodeDef | None, recent_chat: list[dict[str, Any]] | None=None, profile_text: str='', memories: list[Any] | None=None, other_context: str='', open_topics_text: str='', prev_analysis: str='', pronoun: str='她') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_analyst_prompt_v1(state=state, node=node, recent_chat=recent_chat, profile_text=profile_text, memories=memories, other_context=other_context, open_topics_text=open_topics_text, prev_analysis=prev_analysis, pronoun=pronoun)

    def analyst_layer(self, analysis: str, *, pronoun: str='她') -> str:
        return layers_for(self).task_prompts.analyst_layer(analysis, pronoun=pronoun)

    def build_director_prompt(self, *, persona_text: str, state: WorldState, node: NodeDef | None, recent_chat: list[dict[str, Any]] | None=None, profile_text: str='', open_topics_text: str='', style_block: str='', pronoun: str='她') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_director_prompt(persona_text=persona_text, state=state, node=node, recent_chat=recent_chat, profile_text=profile_text, open_topics_text=open_topics_text, style_block=style_block, pronoun=pronoun)

    def build_director_reply_system(self, *, persona_text: str, brief: str, samples: list[dict[str, Any]] | None=None, recent_chat: list[dict[str, Any]] | None=None, pronoun: str='她') -> str:
        return layers_for(self).task_prompts.build_director_reply_system(persona_text=persona_text, brief=brief, samples=samples, recent_chat=recent_chat, pronoun=pronoun)

    def build_eval_script_prompt(self, *, persona_text: str, pronoun: str='她', rounds: int=20) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_eval_script_prompt(persona_text=persona_text, pronoun=pronoun, rounds=rounds)

    def build_voice_sample_prompt(self, *, persona_text: str, pronoun: str='她', name: str='', scenes: list[str] | None=None) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_voice_sample_prompt(persona_text=persona_text, pronoun=pronoun, name=name, scenes=scenes)

    def samples_layer(self, samples: list[dict[str, Any]] | None, *, pronoun: str='她') -> str:
        return layers_for(self).task_prompts.samples_layer(samples, pronoun=pronoun)

    def open_topics_layer(self, topics: list[dict[str, Any]] | None, *, who_name: str='', pronoun: str='她') -> str:
        return layers_for(self).task_prompts.open_topics_layer(topics, who_name=who_name, pronoun=pronoun)

    def _said_when(self, at: Any) -> str:
        return layers_for(self).task_prompts._said_when(at)

    def build_schedule_gate_prompt(self, *, persona_text: str, schedule_text: str, event_line: str, state_line: str) -> tuple[str, str]:
        return layers_for(self).task_prompts.build_schedule_gate_prompt(persona_text=persona_text, schedule_text=schedule_text, event_line=event_line, state_line=state_line)

    def build_echo_judge_prompt(self, *, persona_brief: str, state: WorldState, chain_kind: str, chain_summary: str, chain_count: int, senders: list[str], consecutive_joins: int, join_allowed: bool, break_allowed: bool, pronoun: str='她') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_echo_judge_prompt(persona_brief=persona_brief, state=state, chain_kind=chain_kind, chain_summary=chain_summary, chain_count=chain_count, senders=senders, consecutive_joins=consecutive_joins, join_allowed=join_allowed, break_allowed=break_allowed, pronoun=pronoun)

    def build_cold_accounting_prompt(self, *, user_id: str, user_name: str, is_private: bool, user_text: str, bot_messages: list[str], dialogue: str='', now: datetime | None=None, persona_brief: str='', existing_open_topics: list[str] | None=None, existing_own_topics: list[str] | None=None, existing_grudge: str='', hot_tone: str='', hot_valence_delta: float=0.0, profile_enabled: bool=True, mood_refine_enabled: bool=True, pronoun: str='她') -> tuple[str, str]:
        return layers_for(self).task_prompts.build_cold_accounting_prompt(user_id=user_id, user_name=user_name, is_private=is_private, user_text=user_text, bot_messages=bot_messages, dialogue=dialogue, now=now, persona_brief=persona_brief, existing_open_topics=existing_open_topics, existing_own_topics=existing_own_topics, existing_grudge=existing_grudge, hot_tone=hot_tone, hot_valence_delta=hot_valence_delta, profile_enabled=profile_enabled, mood_refine_enabled=mood_refine_enabled, pronoun=pronoun)
