"""AstrBot 主模型 / 辅助模型适配器（LLMPort 实现）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from ..core.ports import LLMReply
from ..protocol import _finish_reason_of

if TYPE_CHECKING:
    from ..main import VirtualWorldPlugin


class AstrBotLLM:
    """LLMPort 实现。"""

    def __init__(
        self,
        plugin: "VirtualWorldPlugin",
        provider_id: str = "",
        role: str = "main",
        sampling: dict[str, float] | None = None,
        streaming: bool = False,
    ) -> None:
        self.plugin = plugin
        self.provider_id = provider_id
        self.role = role
        """``main`` = 说话用的主模型（它的原始响应要留给别的插件看），其余是辅助模型。"""
        self.sampling = dict(sampling or {})
        """采样参数（温度 / top_p / 重复惩罚）。空 = 不覆盖，用 Provider 自己的设置。

        这些参数在最外层适配器上统一加：多轮聊天的复读和"每轮都一个腔调"，
        部分原因在采样参数，而插件自己的每次调用都不该各写一遍。
        """
        self._sampling_rejected = False
        """Provider 不认这些参数时，退回只传温度，别让主回复跟着挂掉。"""
        self.streaming = bool(streaming)
        """主模型是否走流式。只有说话用的主模型会打开；打杂模型始终非流式。"""

    async def _record_stream_fallback(self, session_id: str, provider_id: str, reason: str) -> None:
        if not self.streaming:
            return  # A concurrent request already changed the switch and owns the audit entry.
        self.streaming = False
        self.plugin.llm_streaming = False
        config = self.plugin.config
        config["llm_streaming"] = False
        persisted = False
        try:
            save_async = getattr(config, "save_config_async", None)
            if callable(save_async):
                persisted = await save_async() is not False
            else:
                await asyncio.to_thread(config.save_config)
                persisted = True
        except Exception as exc:
            self.plugin.logger.warning(f"流式配置写盘失败（{type(exc).__name__}）")
        note = "流式请求失败，已回退非流式；" + (
            "插件的流式开关已设为否" if persisted else "仅在运行中停用，配置未确认写盘"
        )
        self.plugin.logger.warning(f"{note}（{provider_id}：{reason}）")
        try:
            await self.plugin.db.call(
                "add_event", session_id=session_id, event_type="config",
                detail={"action": "llm_streaming_fallback", "provider": provider_id,
                        "reason": reason, "persisted": persisted, "note": note},
            )
        except Exception as exc:
            self.plugin.logger.warning(f"流式回退未能写入 Solis 日志（{type(exc).__name__}）")

    async def _generate_streaming(
        self,
        *,
        provider_id: str,
        prompt: str,
        system_prompt: str,
        contexts: list[dict] | None,
        images: list[str] | None,
        kwargs: dict[str, Any],
        bubble_stream: Any = None,
    ) -> Any:
        """用流式接口拿完整回答，失败或空回答返回 ``None``（调用方回退非流式）。

        为什么要流式：长提示词 + 长输出时，非流式要等整段生成完才回第一个字节，
        中转/网关（Cloudflare 100 秒）会把这种空转连接判超时（HTTP 524）。
        流式首字立刻回，连接不会闲着；AstrBot 的 OpenAI 实现还会带
        ``stream_options={"include_usage": True}``，末块仍能拿到 usage。

        Args:
            provider_id: AstrBot 里的 Provider id。
            prompt: 本次用户提示词。
            system_prompt: 系统提示词。
            contexts: 历史消息（AstrBot 的 dict 形态）。
            images: 图片地址列表。
            kwargs: 采样参数等透传参数。

        Returns:
            聚合后的 ``LLMResponse``；Provider 不支持流式或回答为空时返回 ``None``。
        """
        context = self.plugin.context
        provider = context.get_provider_by_id(provider_id)
        stream_fn = getattr(provider, "text_chat_stream", None)
        if provider is None or not callable(stream_fn):
            return None
        stream = stream_fn(
            prompt=prompt,
            system_prompt=system_prompt,
            contexts=list(contexts) if contexts else None,
            image_urls=list(images) if images else None,
            **kwargs,
        )
        final = None
        pieces: list[str] = []
        async for chunk in stream:
            if getattr(chunk, "is_chunk", False):
                piece = getattr(chunk, "completion_text", "") or ""
                if piece:
                    pieces.append(piece)
                    if bubble_stream is not None:
                        await bubble_stream.feed(piece)
                        if bubble_stream.stopped:
                            close = getattr(stream, 'aclose', None)
                            if close:
                                await close()
                            break
                continue
            final = chunk
        if final is not None and (getattr(final, "completion_text", "") or ""):
            return final
        if pieces:
            # 末块解析失败（部分中转不给 usage/choices）时，用拼起来的正文兜底
            from astrbot.core.provider.entities import LLMResponse

            merged = LLMResponse("assistant")
            merged.completion_text = "".join(pieces)
            return merged
        return None

    async def generate_background(self, **kwargs: Any) -> LLMReply:
        """Keep internal judgments out of the main response hook and chat stream."""
        isolated = AstrBotLLM(self.plugin, self.provider_id, role="background", sampling=self.sampling)
        return await isolated.generate(**kwargs)

    async def generate(
        self,
        *,
        session_id: str,
        system_prompt: str,
        prompt: str,
        contexts: list[dict] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        image_urls: list[str] | None = None,
        bubble_stream: Any = None,
    ) -> LLMReply:
        context = self.plugin.context
        provider_id = (self.provider_id or self.plugin.llm_provider_id or "").strip()
        if not provider_id:
            try:
                provider_id = await context.get_current_chat_provider_id(session_id)
            except Exception as exc:
                return LLMReply(ok=False, error=f"没有可用的 LLM Provider: {exc}")
        kwargs: dict[str, Any] = {}
        if temperature is not None:
            kwargs["temperature"] = temperature
        # 采样参数由适配器统一加（配置关掉时 self.sampling 是空的，等于不覆盖）
        if self.sampling and not self._sampling_rejected:
            for key in ("temperature", "top_p", "frequency_penalty", "presence_penalty"):
                if key in self.sampling and (key != "temperature" or temperature is None):
                    kwargs[key] = self.sampling[key]
        images = [str(item) for item in (image_urls or []) if str(item).strip()]
        token = self.plugin.set_self_initiated()
        try:
            response = None
            if self.streaming:
                self.plugin.logger.info(
                    f"[virtual_world] STREAM-MODE on provider={provider_id} role={self.role}"
                )
                try:
                    response = await self._generate_streaming(
                        provider_id=provider_id,
                        prompt=prompt,
                        system_prompt=system_prompt,
                        contexts=list(contexts) if contexts else None,
                        images=images or None,
                        kwargs=kwargs, bubble_stream=bubble_stream,
                    )
                except Exception as exc:
                    if bubble_stream is not None and bubble_stream.claimed:
                        return LLMReply(ok=False, error=f"分段回答中断：{type(exc).__name__}")
                    # Upstream exception bodies may contain secrets or model inputs.
                    reason = type(exc).__name__
                else:
                    reason = "没有可用的流式回答（接口不可用或返回空内容）"
                if response is None:
                    if bubble_stream is not None and bubble_stream.claimed:
                        return LLMReply(ok=False, error="分段回答未完成")
                    await self._record_stream_fallback(session_id, provider_id, reason)
            if response is None:
                response = await context.llm_generate(
                    chat_provider_id=provider_id,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    contexts=list(contexts) if contexts else None,
                    image_urls=images or None,
                    **kwargs,
                )
        except Exception as exc:
            # 上游按内容安全拒了这次生成：同一段内容再要一次还是会被拒，
            # 别再把它当成"Provider 不认采样参数"反复重试——那会把真正的原因埋掉，
            # 而且白白多打几次请求（露骨内容这条路上这条日志误导过一次排查）。
            blocked = any(
                marker in str(exc)
                for marker in ("content_filter", "PROHIBITED_CONTENT", "内容安全", "content policy")
            )
            # Provider 不认采样参数：退回只传温度，别让主回复跟着挂掉
            if self.sampling and not self._sampling_rejected and len(kwargs) > 1 and not blocked:
                self._sampling_rejected = True
                self.plugin.logger.warning(
                    f"[virtual_world] Provider 不接受采样参数（{exc}），"
                    "已退回只用温度；要调就去 Panel 的 Provider 里调"
                )
                kwargs = {key: value for key, value in kwargs.items() if key == "temperature"}
                try:
                    response = await context.llm_generate(
                        chat_provider_id=provider_id,
                        prompt=prompt,
                        system_prompt=system_prompt,
                        contexts=list(contexts) if contexts else None,
                        image_urls=images or None,
                        **kwargs,
                    )
                    if self.role == "main":
                        self.plugin.remember_llm_response(session_id, response)
                    text = getattr(response, "completion_text", "") or ""
                    return LLMReply(
                        text=text, ok=True, finish_reason=_finish_reason_of(response)
                    )
                except Exception as retry_exc:
                    return LLMReply(ok=False, error=f"LLM 调用失败: {retry_exc}")
            # Provider 不支持图片（或图片取不回来）时，退回纯文字再来一次
            if images:
                try:
                    response = await context.llm_generate(
                        chat_provider_id=provider_id,
                        prompt=prompt,
                        system_prompt=system_prompt,
                        contexts=list(contexts) if contexts else None,
                        **kwargs,
                    )
                    self.plugin.logger.warning(
                        f"[virtual_world] 带图片调用失败（{exc}），已退回纯文字"
                    )
                    if self.role == "main":
                        self.plugin.remember_llm_response(session_id, response)
                    text = getattr(response, "completion_text", "") or ""
                    return LLMReply(
                        text=text, ok=True, finish_reason=_finish_reason_of(response)
                    )
                except Exception as retry_exc:
                    return LLMReply(ok=False, error=str(retry_exc))
            if blocked:
                self.plugin.logger.warning(
                    f"[virtual_world] 上游按内容安全拒了这次生成（{str(exc)[:160]}）："
                    "换一段说法、或换一个 Provider（Panel → Provider）"
                )
                return LLMReply(ok=False, error=str(exc))
            # 历史上下文格式不被某些 Provider 接受时，退化成不带历史再试一次
            if contexts:
                try:
                    response = await context.llm_generate(
                        chat_provider_id=provider_id,
                        prompt=prompt,
                        system_prompt=system_prompt,
                        **kwargs,
                    )
                except Exception as retry_exc:
                    return LLMReply(ok=False, error=str(retry_exc))
            else:
                return LLMReply(ok=False, error=str(exc))
        finally:
            self.plugin.reset_self_initiated(token)
        if self.role == "main":
            # 主模型的原始响应留给「回复钩子」用：别的插件可能要看 usage / id 这些字段，
            # 自己拼一个假的响应它们会读不到而报错。
            self.plugin.remember_llm_response(session_id, response)
        text = getattr(response, "completion_text", "") or ""
        return LLMReply(text=text, ok=True, finish_reason=_finish_reason_of(response))
