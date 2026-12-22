"""世界动作的模型调用、人格与调用记录。"""

from __future__ import annotations

import asyncio
from typing import Any
from ..state import WorldState
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


async def _ask_helper(
    self: ActionAgentSubsystem, session_id: str, system_prompt: str, prompt: str
) -> str | None:
    if self.helper_llm is None:
        return None
    try:
        reply = await self.helper_llm.generate(
            session_id=session_id,
            system_prompt=system_prompt,
            prompt=prompt,
            temperature=0.0,
        )
    except Exception as exc:
        self._log("debug", f"参数补全调用失败：{exc}")
        return None
    return reply.text if getattr(reply, "ok", False) else None


async def _ask_judge(
    self: ActionAgentSubsystem, session_id: str, system_prompt: str, prompt: str
) -> str | None:
    """纯判断通道（挑一个 / 打分 / 抽字段）：走判断模型，没配就跟随打杂模型。

    判断模型不可用或报错时**自动退回打杂模型**——轻决策不该把主流程拖挂。
    """

    if self.judge_llm is not None and self.judge_llm is not self.helper_llm:
        try:
            reply = await self.judge_llm.generate(
                session_id=session_id,
                system_prompt=system_prompt,
                prompt=prompt,
                temperature=0.0,
            )
            if getattr(reply, "ok", False) and str(getattr(reply, "text", "") or "").strip():
                return reply.text
            self._log("debug", "判断模型没给出内容，这一轮退回打杂模型")
        except Exception as exc:
            self._log("debug", f"判断模型调用失败（{exc}），退回打杂模型")
    return await self._ask_helper(session_id, system_prompt, prompt)


async def _bounded_text(
    self: ActionAgentSubsystem, awaitable: Any, timeout: float, what: str
) -> str | None:
    """等一次模型调用，超时就放弃这一次（返回 None）。"""

    try:
        return await asyncio.wait_for(awaitable, timeout=float(timeout))
    except asyncio.TimeoutError:
        self._log("warning", f"[virtual_world] {what} 超时（{float(timeout):.0f}s），这一段先跳过")
        return None
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        self._log("warning", f"[virtual_world] {what} 出错（{exc}），这一段先跳过")
        return None


async def _ask_event(
    self: ActionAgentSubsystem, session_id: str, system_prompt: str, prompt: str
) -> str | None:
    """事件结算的模型通道（独立配置，留空跟随打杂模型）。

    它写的是"这件事最后怎么样了"——一次调用定稿，还带着情绪与能力值的变化。
    这一段最吃"会不会写人话"，所以单独留了槽位。
    """

    if self.event_llm is not None and self.event_llm is not self.helper_llm:
        try:
            reply = await self.event_llm.generate(
                session_id=session_id,
                system_prompt=system_prompt,
                prompt=prompt,
                temperature=0.4,
            )
            if getattr(reply, "ok", False) and str(getattr(reply, "text", "") or "").strip():
                return reply.text
            self._log("debug", "事件模型没给出内容，这一轮退回打杂模型")
        except Exception as exc:
            self._log("debug", f"事件模型调用失败（{exc}），退回打杂模型")
    return await self._ask_helper(session_id, system_prompt, prompt)


async def _ask_consolidate(
    self: ActionAgentSubsystem, session_id: str, system_prompt: str, prompt: str
) -> str | None:
    """睡眠整理的模型通道（独立配置，留空回落到辅助模型）。"""

    channel = self.consolidate_llm
    if channel is None:
        return None
    try:
        reply = await channel.generate(
            session_id=session_id,
            system_prompt=system_prompt,
            prompt=prompt,
            temperature=0.4,
        )
    except Exception as exc:
        self._log("debug", f"睡眠整理调用失败：{exc}")
        return None
    return reply.text if getattr(reply, "ok", False) else None


async def _ask_llm(
    self: ActionAgentSubsystem,
    session_id: str,
    system_prompt: str,
    prompt: str,
    contexts: list[dict[str, Any]] | None = None,
    image_urls: list[str] | None = None,
    *,
    call_kind: str = "vw_reply",
    stage: str = "",
    persona_id: str = "",
    included: list[str] | None = None,
    excluded: list[tuple[str, str]] | None = None,
    source: str = "constructed",
    bubble_stream: Any = None,
) -> str | None:
    """所有 VW 侧模型调用的**唯一出口**（P0-1 的观测点）。

    每次调用都在这里记一条：谁问的（``call_kind``）、问的什么会话、哪个阶段、
    用哪个 Provider/model、哪些能力块进去了、哪些没进去以及**为什么**。
    记一条不影响回复本身：``CallTrace.record`` 里任何异常都吞掉，绝不因为"调试"把回复搞挂。
    """

    internal = (call_kind == 'vw_supervision' and stage in ('learn', 'assessment', 'reminisce')) or (
        call_kind == 'agent_plan' and stage == 'reflection')

    def note(ok: bool, error: str = "", finish_reason: str = "") -> None:
        if internal:
            return
        self._last_llm[session_id] = {
            "at": self._now(),
            "ok": bool(ok),
            "error": str(error)[:200],
            # 用户 m00001：输出没法解析时，"是不是被 max_tokens 截断了"（length）
            # 和"模型自己收尾了"（stop）是两种完全不同的病。
            "finish_reason": str(finish_reason)[:40],
        }

    # Agent 规划走 agent_llm；任务合同/控制/验收等结构化判断（无图、非对外口吻 notice）优先走辅助模型 helper_llm，
    # 未配置时自动回退主模型 self.llm，既提速又节省主模型开销。
    if call_kind == "agent_plan" and self.agent_llm is not None:
        port = self.agent_llm
    elif (
        call_kind == "vw_supervision"
        and stage != "notice"
        and not image_urls
        and getattr(self, "helper_llm", None) is not None
    ):
        port = self.helper_llm
    else:
        port = self.llm
    if port is None:
        note(False, "没有可用的模型")
        self._trace_call(
            kind=call_kind, stage=stage, session_id=session_id, persona_id=persona_id,
            system_prompt=system_prompt, user_prompt=prompt, contexts=contexts,
            image_urls=image_urls, included=included, excluded=excluded,
            source=source, ok=False, error="没有可用的模型",
        )
        return None
    try:
        generate = port.generate
        if internal and callable(getattr(type(port), 'generate_background', None)):
            generate = port.generate_background
        reply = await generate(
            **({"bubble_stream": bubble_stream} if bubble_stream is not None else {}),
            session_id=session_id,
            system_prompt=system_prompt,
            prompt=prompt,
            contexts=list(contexts) if contexts else None,
            image_urls=list(image_urls) if image_urls else None,
        )
    except Exception as exc:
        if internal:
            self._log('warning', f'后台判断未完成：{type(exc).__name__}')
            return None
        self._log("warning", f"LLM 调用失败: {exc}")
        note(False, f"{type(exc).__name__}: {exc}")
        self._trace_call(
            kind=call_kind, stage=stage, session_id=session_id, persona_id=persona_id,
            system_prompt=system_prompt, user_prompt=prompt, contexts=contexts,
            image_urls=image_urls, included=included, excluded=excluded, source=source,
            ok=False, error=f"{type(exc).__name__}: {exc}",
        )
        return None
    if reply is None or not getattr(reply, "ok", True):
        error = getattr(reply, "error", "") or "模型没有返回内容"
        note(False, error)
        self._trace_call(
            kind=call_kind, stage=stage, session_id=session_id, persona_id=persona_id,
            system_prompt=system_prompt, user_prompt=prompt, contexts=contexts,
            image_urls=image_urls, included=included, excluded=excluded, source=source,
            ok=False, error=error,
        )
        return None
    note(True, finish_reason=str(getattr(reply, "finish_reason", "") or ""))
    body = getattr(reply, "text", "") or ""
    self._trace_call(
        kind=call_kind, stage=stage, session_id=session_id, persona_id=persona_id,
        system_prompt=system_prompt, user_prompt=prompt, contexts=contexts,
        image_urls=image_urls, included=included, excluded=excluded, source=source,
        ok=True, reply_chars=len(body),
    )
    return body


def _reply_included_blocks(
    self: ActionAgentSubsystem, state: WorldState, ctx: Any, blocked_actions: set[str]
) -> list[str]:
    """这一轮的回话请求里**真的进去了**哪几块（给调试页看，不做业务判断）。"""

    included: list[str] = ["人设", "世界规则", "输出格式", "当前场景", "运行时状态"]
    try:
        if list(getattr(ctx, "image_urls", []) or []):
            included.append("图片附件")
        if list(getattr(ctx, "meme_images", []) or []):
            included.append("表情包素材")
        if self._meme_prompt_action_ids(blocked_actions):
            included.append("表情包动作")
        if self._agent_prompt_action_ids(blocked_actions):
            included.append("Agent 协议")
        if self.profile_block(state, ctx):  # 画像：有内容才算进去
            included.append("用户画像")
        if self.chat_window(state, ctx.session_id):
            included.append("聊天窗口")
    except Exception as exc:  # 观测不许影响调用
        included.append(f"（统计出错：{exc}）")
    return included


def _reply_excluded_blocks(
    self: ActionAgentSubsystem, state: WorldState, ctx: Any, blocked_actions: set[str]
) -> list[tuple[str, str]]:
    """没进去的块 + **中文原因**。写清"为什么没有"，而不是让页面显示一个空。"""

    excluded: list[tuple[str, str]] = []
    try:
        if not list(getattr(ctx, "image_urls", []) or []):
            excluded.append(("图片附件", "这一轮没有图片"))
        if not list(getattr(ctx, "meme_images", []) or []):
            if not self.world.meme.enabled:
                excluded.append(("表情包素材", "表情包总开关关着"))
            else:
                excluded.append(("表情包素材", "这一轮没有候选素材"))
        if not self._meme_prompt_action_ids(blocked_actions):
            excluded.append(
                ("表情包动作", "总开关关着" if not self.world.meme.enabled else "这一轮一个都没放出来")
            )
        if not self._agent_prompt_action_ids(blocked_actions):
            reason = "Agent 总开关关着" if not self.world.agent.enabled else "一个工具都没放出来"
            excluded.append(("Agent 协议", reason))
        if not self.profile_block(state, ctx):
            excluded.append(("用户画像", "还没有画像"))
        if not self.chat_window(state, ctx.session_id):
            excluded.append(("聊天窗口", "这一轮没有可带的聊天背景"))
        if bool(getattr(ctx, "image_urls", [])) and not list(getattr(ctx, "image_marks", {}) or {}):
            excluded.append(("图片转述", "有图但没有可用的转述"))
    except Exception as exc:
        excluded.append(("（统计）", f"出错：{exc}"))
    return excluded


def _trace_call(self: ActionAgentSubsystem, **fields: Any) -> None:
    """记一条调用账；**绝不影响调用本身**。"""

    trace = getattr(self, "call_trace", None)
    if trace is None:
        return
    try:
        port = self.agent_llm if (fields.get("kind") == "agent_plan" and self.agent_llm is not None) else self.llm
        if fields.get('stage') in ('learn', 'assessment', 'reminisce', 'reflection'):
            # The diagnostic trace is not a second learning transcript.
            fields.update(system_prompt='', user_prompt='', contexts=None, image_urls=None, error='')
        trace.record(
            at=float(self._now()),
            provider=str(getattr(port, "provider_id", "") or ""),
            model=str(getattr(port, "model", "") or ""),
            provider_source=(
                self.agent_provider_source if fields.get("kind") == "agent_plan" else "main"
            ),
            config_revision=int(getattr(self, "config_revision", 0) or 0),
            **fields,
        )
    except Exception as exc:  # 调试账不许反过来把正常调用搞挂
        try:
            self._log("debug", f"调用账没记上：{exc}")
        except Exception:
            pass


async def _persona_text(self: ActionAgentSubsystem, session_id: str) -> str:
    if self.persona is None:
        return ""
    try:
        return await self.persona.get_persona_text(session_id)
    except Exception:
        return ""
