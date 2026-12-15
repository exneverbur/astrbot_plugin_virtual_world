"""宿主指令的组合、裁剪、执行与状态回填。"""

from __future__ import annotations

from typing import Any
from .. import serial_state
from ..json_actions import PlannedAction
from ..models import ActionDef, NodeDef
from ..capture import CAPTURE_COMMAND
from ..state import WorldState
from ._base import FAILURE_HINT, TickOutcome, _clip_log, _clip_text
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


async def _run_command_action(
    self: ActionAgentSubsystem,
    state: WorldState,
    node: NodeDef | None,
    outcome: TickOutcome,
    definition: ActionDef,
    action: PlannedAction,
    event: Any = None,
    *,
    out: dict[str, Any] | None = None,
    speak: bool = True,
    cached: dict[str, Any] | None = None,
    remember: dict[str, Any] | None = None,
) -> None:
    """指令触发：把意图拼成一条指令，交给 AstrBot 去执行，再把结果交回给她。

    有真实消息事件时直接用那条事件（图片、引用都跟着走）；
    自主触发时借用这个会话最近一条事件——所以在这种情况下没有图片。

    ``speak=False`` 只执行不说话，把结果写进 ``out``；``cached`` 反过来——
    指令早就跑过了，这里只负责把当初的结果交回给她。
    """

    command = str(definition.trigger_command or "").strip()
    if not command:
        outcome.notes.append(f"动作 {definition.id} 没有配置要触发的指令，已跳过")
        await self._log_event(
            state,
            "skip",
            {"action": definition.id, "note": "指令型动作没有配置要触发的指令"},
            outcome=outcome,
        )
        return
    intent = (action.intent or action.content or "").strip()
    if not intent:
        # 日程里的步骤没有"想干什么"这一栏：用动作自己的说明兜一句
        intent = self.fallback_intent(definition)

    if cached is None:
        got, line = await self._await_cancellable(
            state.session_id,
            self._compose_command(state, definition, command, intent),
            what="拼指令",
            state=state,
        )
        if not got:
            self._abandon_cancelled(state, outcome, "拼指令")
            return
        if self.commands is None:
            outcome.notes.append("没有可用的指令通道，已跳过")
            return
        # 落点当场定下来：指令、日志的落点、图和正文都用它——不然私聊里起的
        # 动作会把图和日志记到群里（正文私聊、图片群聊那种错位）
        landing = self._image_home(outcome, action)
        await self._log_event(
            state,
            "command_call",
            {"action": definition.id, "command": line, "intent": intent},
            outcome=self._echo_into(outcome, state),
            target=landing,
        )
        # 指令在"她现在说话的地方"触发：私聊里让她拍照，指令就带着私聊的上下文跑
        got, call = await self._await_cancellable(
            state.session_id,
            self.commands.trigger(landing, line),
            what="指令",
            state=state,
        )
        if not got:
            # 指令可能还在别的插件里真的跑着（拍照、发消息这类副作用停不了）：
            # 她的这一步作废，别让迟到的图和正文发出去
            self._abandon_cancelled(state, outcome, "指令")
            return
        images = list(getattr(call, "image_urls", None) or [])
        # 指令生成出来的图（多张也算）贴着正文一起发，别只交回给她自己看
        attachments = list(getattr(call, "attachments", None) or [])
        # 先留本机副本（还等着发，先钉住），再把地址和 media id 一起挂到这一轮
        media_ids = (
            await self.cache_own_media(
                attachments,
                pin_ref=self.media_pin_ref(state.session_id),
                session_id=state.session_id,
            )
            if attachments
            else []
        )
        self._attach_images(
            outcome, attachments, session_id=landing, media_ids=media_ids
        )
        if attachments:
            self._note_own_image(
                state,
                intent or definition.name or definition.id,
                landing,
                media_ids=media_ids,
            )
        audios = list(getattr(call, "audios", None) or [])
        if audios:
            note = await self._send_tool_audio(
                state,
                audios,
                session_id=landing,
                what=str(definition.name or definition.id or ""),
                outcome=outcome,
            )
            if note:
                outcome.notes.append(note)
        await self._log_event(
            state,
            "command_result",
            {
                "action": definition.id,
                "command": line,
                "ok": bool(call.ok),
                "result": _clip_log(call.text),
                "images": len(images),
                "error": call.error,
            },
            outcome=self._echo_into(outcome, state),
            # 图和正文都落在 landing 上，这条回执也记同一个落点
            target=landing,
        )
        outcome.notes.append(
            f"触发指令「{line}」：" + ("成功" if call.ok else f"失败（{call.error}）")
        )
        if out is not None and not call.ok:
            # 即时调用（speak=False）时没人替她说这一句：把错误放进 out，
            # 由调用方决定告不告诉她（用户 m30124）
            out["error"] = str(call.error or "指令没有成功")
        # 阶段A3「指令收集」这一类：抓的是指令**真正返回**的输出（不是 intent）。
        # 指令插件自己可能已经把结果发出去了，这里记的是我们看见的那一份。
        try:
            self.captures.note(
                CAPTURE_COMMAND,
                session_id=landing,
                operation_id=self.capture_code(f"command:{landing}:{definition.id}"),
                text=str(call.text or ""),
                origin=str(definition.id or ""),
                detail={
                    "action": definition.id,
                    "command": line,
                    "ok": bool(call.ok),
                    "images": len(images),
                    "error": str(call.error or ""),
                },
            )
        except Exception:  # pragma: no cover - 记账不影响动作
            pass
        if (
            definition.id == "check_weather"
            and call.ok
            and str(call.text or "").strip()
        ):
            # 查天气配成「指令型」时，结果同样要进全局天气记录
            await self._store_weather(
                state,
                definition,
                {"tool_result": call.text, "tool_images": images},
                source="manual",
            )
        payload = {
            "line": line,
            "ok": bool(call.ok),
            "text": str(call.text or ""),
            "images": images,
            "error": str(call.error or ""),
        }
        ok = payload["ok"]
        if remember is not None:
            # 让调用方拿到结果（状态槽、续说都要用）
            remember["tool_result"] = payload["text"]
            remember["tool_ok"] = payload["ok"]
            remember["tool_error"] = payload["error"]
            if images:
                remember["tool_images"] = list(images)
        if out is not None:
            out.update(payload)
        if not speak:
            # 只执行不说话：结果先留着，等这一步真的做完再交回给她
            return
        detail = (
            payload["text"]
            if payload["ok"]
            else f"（这条没办成：{payload['error']}）"
        )
    else:
        line = str(cached.get("line") or "")
        ok = bool(cached.get("ok"))
        images = list(cached.get("images") or [])
        detail = (
            str(cached.get("text") or "")
            if ok
            else f"（这条没办成：{cached.get('error') or ''}）"
        )
    detail = self._clip_followup(detail)
    if not detail and images:
        detail = "这条指令返回了一张图片，图片一起发给你了。"

    # 说完不说一句，看动作里的「完成后」和全局的「工具结果回话」——
    # 与工具型动作同一套规则，不然用户想让她执行完指令别吭声也关不掉。
    trigger = str(definition.on_complete.trigger or "none")
    hint = str(definition.on_complete.prompt_hint or "").strip()
    want_followup = trigger == "llm_followup"
    if (
        not want_followup
        and trigger == "none"
        and bool(self.world.tool_result_reply)
        and (detail or images)
    ):
        want_followup = True
    if not want_followup:
        outcome.notes.append(f"指令「{line}」已执行，这次不开口")
        return
    if not hint:
        hint = (
            "用你自己的话把这条指令返回的内容讲一句，别照抄格式、别编。"
            if ok
            else FAILURE_HINT
        )
    await self._llm_followup(
        state,
        node,
        outcome,
        hint,
        detail or "（没有返回内容）",
        image_urls=images,
        execution_id=getattr(action, '_generation_execution_id', ''),
    )


async def _compose_command(
    self: ActionAgentSubsystem,
    state: WorldState,
    definition: ActionDef,
    command: str,
    intent: str,
) -> str:
    """把意图拼成一条完整指令；补不出参数就退回指令名本身。"""

    base = command if command.startswith("/") else f"/{command}"
    if self.helper_llm is None or not self._tool_param_allowed(state):
        return base
    system_prompt, prompt = self.prompts.build_command_prompt(
        command=base,
        hint=str(definition.trigger_hint or ""),
        intent=intent,
        # 出图类指令的参数就是一段画面描述：得让她知道此刻在哪儿、穿着什么，
        # 缺的那几项才能按现状补齐（而不是留空或者瞎编）
        state_text=self._compose_state_text(state),
    )
    reply = await self._ask_judge(state.session_id, system_prompt, prompt)
    self._count_tool_param(state)
    text = " ".join(str(reply or "").split()).strip().strip("`")
    if not text:
        return base
    # 补参模型偶尔会回一坨 JSON 或一整句话：那不是指令，宁可只发指令名本身，
    # 也别往群里发一条 `/{"actions":...}` 这种莫名其妙的东西。
    if any(mark in text for mark in ('{', '}', '[', ']', '"', "'")):
        self._log(
            "debug",
            f"指令参数补全返回的内容不像指令，已退回指令名：{_clip_text(text, 80)}",
        )
        return base
    # 指令名和参数之间**必须有空格**（AstrBot 靠它切分参数），补参模型却不一定听：
    # 按动作里配的那条指令名对齐一下——少了空格补上，连指令名都没写就补在开头。
    text = self._fit_command(base, text)
    return text if text.startswith("/") else f"/{text}"


def _fit_command(base: str, text: str) -> str:
    """把补参模型的输出对齐成「指令名 + 空格 + 参数」。

    ``base`` 是动作里配的那条指令（已带 ``/``）。开头已经是指令名且后面有空格时
    （"已经写对了"）只规范空白；粘在一起就补一个空格；开头压根不是指令名时，
    说明模型只写了参数，把指令名补在最前面。
    """

    plain = str(base or "").lstrip("/").strip()
    body = str(text or "").lstrip("/").strip()
    if not plain:
        return text
    if not body:
        return f"/{plain}"
    if not body.startswith(plain):
        return f"/{plain} {body}"
    rest = body[len(plain):].lstrip()
    return f"/{plain} {rest}" if rest else f"/{plain}"


def _compose_state_text(self: ActionAgentSubsystem, state: WorldState) -> str:
    """拼指令参数时给她「此刻是什么样」：地点、手头的事、心情、状态槽。

    出图 / 出视频这类指令的参数就是一段画面描述，光有意图写不出完整画面
    （服装、环境、光线都在她当前的状态里）。这里只给事实，不替她编。
    """

    lines: list[str] = []
    node = self.node(state.node_id) or self.node(self.default_node_id())
    if node is not None:
        scene = " ".join(str(getattr(node, "prompt", "") or "").split())
        line = f"- 地点：{node.name or node.id}"
        if scene:
            line += f"——{_clip_text(scene, 90)}"
        lines.append(line)
    current = state.current_action if isinstance(state.current_action, dict) else None
    current_type = str((current or {}).get("type") or "")
    if current_type:
        lines.append(f"- 手头的事：{self.prompts.action_label(current_type)}")
    if str(state.mood or "").strip():
        lines.append(f"- 心情：{state.mood}")
    now = self._now()
    serial_blocks: list[str] = []
    for slot, info in dict(getattr(state, "external_state", None) or {}).items():
        if not isinstance(info, dict):
            continue
        try:
            expires = float(info.get("expires_at") or 0.0)
        except (TypeError, ValueError):
            expires = 0.0
        if expires and now > expires:
            continue
        raw = str(info.get("text") or "").strip()
        if serial_state.is_serial_json(raw):
            # 连载进度：指令参数里也按"看到第几集"说，别把 JSON 原样漏出去
            block = serial_state.render(serial_state.load(raw))
            if block:
                serial_blocks.append(block)
            continue
        text = " ".join(raw.split())
        if not text:
            continue
        label = str(info.get("label") or slot).strip()
        lines.append(f"- {label}：{_clip_text(text, 140)}")
    for block in serial_blocks:
        # 连载三行单独放在末尾：它是"这段剧情到哪儿了"，不该混在穿搭/随身物里
        lines.extend(block.split("\n"))
    return "\n".join(lines)
