"""多模态收图、历史轮次附件挑选、后台图片转述与表情包候选入池管线。"""

from __future__ import annotations

from typing import Any
from ..core.engine import PENDING_IMAGE_KEEP
from ..core.meme_settings import meme_settings
from ..core.meme_store import PHASE_REPLY
from ..core.meme_store import allocate_image_budget
from ..core.meme_store import budget_coverage_text
from ..core.meme_store import occurrence_id_for
from ..core.prompt import clip_line
from ..core.prompt import readable_caption
from ..protocol import IMAGE_ATTACH_ROUNDS
from ..protocol import IMAGE_FRESH_MAX
from ..protocol import IMG_CAPTION_FAILURE_TTL_SECONDS
from ..protocol import IMG_CAPTION_GRACE_SECONDS
from ..protocol import IMG_CAPTION_WAIT_SECONDS
from ..protocol import _FACE_COMPONENT_NAMES
from ..protocol import _attachment_note
from ..protocol import _component_named_any
from ..protocol import _forward_digest
from ..protocol import _forward_fingerprint
from ..protocol import _host_fetchable_ref
from ..protocol import _image_components
from ..protocol import _image_components_debug
from ..protocol import _image_sources
from ..protocol import _incoming_identity
from ..protocol import _is_forwarded
from ..protocol import _keep_image_file
from ..protocol import _local_file_problem
from ..protocol import _mention_note
from ..protocol import _provider_supports_images
from ..protocol import _quoted_parts
from ..protocol import _quoted_text
from ..protocol import _readable_local_file
from ..protocol import _reply_round_starts
from ..protocol import _round_recent_images
from ..protocol import _sticker_hint
from ..protocol import _sticker_marks
from ..protocol import _sticker_note
from ..protocol import _with_forward_summary
from .vision import _images_head
from .vision import _meme_status_text
from .vision import _scope_kind_for_session
from .vision import _validated_caption
import asyncio

from .component_base import PluginComponent


def _number_snapshots(
    refs: list[str], delivered: dict[str, str], sources: list[str], *, claimed: bool,
) -> tuple[list[str], dict[str, str]]:
    """临时地址和留档地址若快照一致则共用编号，当轮按上传顺序编号。"""
    urls = [url for url in refs if url in delivered]
    if claimed:
        # 表情包曝光按出现位置认领，不能在认领后重排编号。
        return [delivered[url] for url in urls], {url: f"图{i}" for i, url in enumerate(urls, 1)}
    fresh = [delivered[url] for url in sources if url in delivered]
    fresh_set = set(fresh)
    ordered = dict.fromkeys(delivered[url] for url in urls if delivered[url] not in fresh_set)
    ordered.update(dict.fromkeys(fresh))
    labels = {ref: f"图{i}" for i, ref in enumerate(ordered, 1)}
    return list(ordered), {url: labels[delivered[url]] for url in urls}


class PluginImagePipeline(PluginComponent):
    async def _annotate_message(
        self,
        event: AstrMessageEvent,
        text: str,
        *,
        sources: list[str] | None = None,
        summarize_forward: bool = False,
        image_labels: dict[str, str] | None = None,
    ) -> str:
        """给消息补上模型看不到的部分：图片里有什么、这是不是一条转发。

        ``sources``：图片地址已经取过了就传进来，省得同一个组件解析两遍
        （NapCat 这类协议端解析一次可能要真去取图）。

        ``summarize_forward``：这条转发值得读一遍时（她要处理的 @ / 私聊 / 唤醒），
        用多模态模型把转发内容（含里面的图）压成摘要替换正文；关掉或读不出来
        就退回原来那句「这是一条转发的聊天记录」。
        """

        notes: list[str] = []
        if _is_forwarded(event):
            summary = await self._forward_summary_text(event) if summarize_forward else ""
            if summary:
                text = _with_forward_summary(text, summary)
                notes.append(
                    "这是一条转发消息，上面那段是它的内容摘要，不是当前群里正在说的话"
                )
            else:
                notes.append("这是一条转发的聊天记录，不是当前群里正在说的话")
        mention = _mention_note(event)
        if mention:
            notes.append(mention)
        quoted = await self._quoted_note(event)
        if quoted:
            notes.append(quoted)
        sticker = _sticker_note(event)
        if sticker:
            notes.append(sticker)
        attachment = _attachment_note(event, text)
        if attachment:
            notes.append(attachment)
        notes.extend(
            await self._annotate_images(
                event, text, sources=sources, labels=image_labels
            )
        )
        if not notes:
            return text
        return f"{text}\n［{'；'.join(notes)}］".strip()

    async def _quoted_note(self, event: AstrMessageEvent) -> str:
        """他引用了哪一条：聊天记录里还看得到就给个开头，看不到才写原文。

        引用内容本来完全没进正文（只喂给了看图那一步），于是「如何评价」这种
        靠引用才有意义的话，她只能对着聊天记录里被掐成半句的旧消息猜。
        """

        who, text = _quoted_parts(event)
        body = " ".join(str(text or "").split())
        if not body:
            return ""
        someone = who or "有人"
        context = self.engine.world.context
        line_limit = max(40, int(getattr(context, "chat_line_chars", 500) or 500))
        found = await self.engine.quote_in_records(event.unified_msg_origin, body)
        # 记录里就有**而且那一行没被截断**时，只点出开头让她自己往上对照；
        # 那条本身已经被截断（或者干脆不在留档里）时，还是把原文写全——
        # 否则她对着"还有 N 字没显示"的那半句，根本不知道被引用的是哪一段。
        if found and len(body) <= line_limit:
            head = body[:40] + ("…" if len(body) > 40 else "")
            return (
                f"他引用的是上面聊天记录里的那条（{someone}：「{head}」）"
                "——照上面那条看，这不是他这次打的字"
            )
        limit = max(0, int(getattr(context, "quote_chars", 1000) or 0))
        if limit <= 0:
            return f"他引用了一条更早的消息（{someone}），那条已经不在聊天记录里了"
        shown = body if len(body) <= limit else clip_line(body, limit)
        where = "上面聊天记录里那条太长，只显示了开头" if found else "聊天记录里已经没有了"
        return (
            f"他引用了一条更早的消息（{someone}），{where}，"
            f"原文：「{shown}」——这是引用，不是他这次打的字"
        )

    async def _forward_summary_text(self, event: AstrMessageEvent) -> str:
        """把这条转发读成摘要：关掉、没配多模态模型、读不出来都返回空串。"""

        vision = getattr(self, "vision", None)
        if vision is None or not vision.enabled:
            return ""
        try:
            settings = self.engine.world.vision
            if not bool(getattr(settings, "forward_summary", True)):
                return ""
            digest, images, forward_ids = await _forward_digest(event)
            if not digest.strip() and not images:
                return ""
            summary = await vision.summarize_forward(
                digest,
                images,
                fingerprint=_forward_fingerprint(forward_ids, digest, images),
            )
            if summary:
                await self.engine.note_vision(
                    event.unified_msg_origin,
                    ok=True,
                    images=len(images),
                    detail=f"转发聊天记录已压成摘要（{len(summary)} 字）",
                )
            return summary
        except Exception as exc:
            self.logger.debug(f"[virtual_world] 转发摘要失败：{exc}")
            return ""

    def _inbox_sources(self, sources: list[str]) -> list[str]:
        """把临时文件地址换成插件自己目录里的副本（同步，调用处用 to_thread 也行）。

        用户 m07965：协议端的临时图在识图/转述之前就可能被清理，报 ``file_missing``。
        在收到消息的这一刻把字节留下来，后面读的就是这一份。
        """

        data_dir = str(getattr(self.store, "data_dir", "") or "")
        if not data_dir:
            return list(sources)
        try:
            limit = int(self.engine.media_settings().get("max_file_bytes") or 0)
        except Exception:  # noqa: BLE001
            limit = 0
        return [_keep_image_file(data_dir, item, limit=limit) for item in sources]

    async def _media_ids(
        self, sources: list[str], *, session_id: str = ""
    ) -> list[str]:
        """把这一轮的图收进本地资产库（阶段B1），返回与 ``sources`` 对齐的 id。

        收不进来（没开开关、地址取不到、超预算、格式不认）的那一格是空串：
        调用方照旧拿原地址用，图还是看得见的，只是留档里多一份能长期翻出来的副本。
        异常一律吞掉——这是"顺手多做的一步"，不该把回消息拖下水。

        ``session_id``（B1 收尾）原样交给 ``cache_media_list``：非空时每一张没收进来的图
        都在事件账里留一条 ``media_cache``。带上它才答得出"这张图是哪个会话没缓存上"；
        不给会话的失败行归不了档，也不参与会话级裁剪。
        """

        items = [str(item or "") for item in (sources or [])]
        if not items:
            return []
        try:
            return await self.engine.cache_media_list(items, session_id=session_id)
        except Exception as exc:
            self.logger.debug(f"[virtual_world] 收图失败：{exc}")
            return ["" for _ in items]

    async def _annotate_images(
        self,
        event: AstrMessageEvent,
        text: str,
        *,
        sources: list[str] | None = None,
        labels: dict[str, str] | None = None,
    ) -> list[str]:
        """图片这一段的处理：转了述就写描述，没配转述模型就交给多模态主模型。

        图片本来在消息里是看不见的，出了任何岔子都要留下一条日志——
        否则用户只会看到"模型好像没看到图"，却没有任何线索。

        ``labels``：**准备回复时**才有的编号（``图片地址 -> 图1``，见 `_reply_images`）。
        给了它就说明交付决策已经做完了，这里只负责把"这一条消息的图是第几号"讲清楚，
        不再自己转述一遍。
        """

        components = _image_components(event)
        resolved = (
            [str(item) for item in sources if str(item).strip()]
            if sources is not None
            else self._inbox_sources(await _image_sources(event))
        )
        if not components and not resolved:
            return []
        session_id = event.unified_msg_origin
        sources = resolved
        if labels is not None:
            mine = [str(labels[str(url)]) for url in sources if str(url) in labels]
            if not mine:
                # 这条消息的图这一轮没交给主模型看（比如被转述了）：转述那句由
                # `_reply_images` 的 notes 交回来，这里不重复说
                return []
            listed = "、".join(mine)
            # 编号说给她听，就得同时说清"这是内部编号、别照着念"——不然她会
            # 直接回"图2那张…"，而对方根本看不到编号（见 core/prompt.py 里同一句）
            guard = "（这套编号只给你自己对上用，回话里别写「图1」这种说法）"
            if len(mine) >= len(sources):
                return [
                    f"这条消息带了 {len(mine)} 张图片，就是{listed}，已经一起发给你了{guard}"
                ]
            # 「已经一起发给你」只对**这次真的交出去**的那几张说（2026-10-23 续：
            # 取不到字节的图会被移出 refs，不能再说"其余几张只有文字描述"——
            # 那几张可能连转述都没有）。其余几张如实说"这次没发出去"。
            return [
                f"这条消息带了 {len(sources)} 张图片，其中 {listed} 已经一起发给你，"
                f"其余几张这次没有发出去{guard}"
            ]
        vision = getattr(self, "vision", None)
        if not sources:
            detail = "收到图片但拿不到可用地址"
            debug = _image_components_debug(event)
            if debug:
                detail = f"{detail}（组件字段：{debug}）"
            await self.engine.note_vision(
                session_id, ok=False, images=len(components), detail=detail
            )
            # QQ 表情包（大表情）几乎都取不到图：别让她以为"什么都没收到"，
            # 后面 _sticker_note 会把它的文案写进消息里。
            if components and all(
                _component_named_any(item, _FACE_COMPONENT_NAMES)
                for item in components
            ):
                return ["对方发的是 QQ 表情 / 表情包，这张看不到内容"]
            return ["对方发了一张图片，但只看到它在这儿，内容没拿到"]

        captions: list[str] = []
        if vision is None or not vision.enabled:
            return [_images_head(len(sources))]
        # 收到的图**现在就**看看是不是已经超过「一次带几张」的上限了：
        # 超出的那几张（先来的）立刻转成文字，不等调主模型那一刻。
        notes = await self._caption_overflow(event, sources)
        return [_images_head(len(sources)), *notes]

    async def _caption_overflow(
        self, event: AstrMessageEvent, sources: list[str]
    ) -> list[str]:
        """收到的图已经超过「一次带几张」：把更早、还没转述的那几张先转成文字。

        上限之内那几张会随这次请求交给主模型看，不必转述（同一张图只看一遍）；
        超出的那几张反正不会被带上，趁**收到图的时候**就转掉——等调主模型那一刻
        再转，她已经在等回复了。返回要写进这条消息注解的那几句。
        """

        session_id = event.unified_msg_origin
        cap = max(1, int(self.engine.world.context.image_max))
        history = await self.engine.chat_images_for_reply(session_id, PENDING_IMAGE_KEEP)
        candidates = list(
            dict.fromkeys(
                [
                    *[
                        str(item.get("url") or "").strip()
                        for item in history
                        if str(item.get("url") or "").strip()
                    ],
                    *[str(item).strip() for item in sources if str(item).strip()],
                ]
            )
        )
        # 主模型看不见图（或配置里写死不附图）时，这里**不提前转述**：
        # 那时候这一条还没入档，转述挂不上去，回头还会被当成"已经看过"而跳过。
        # 留给回复那一轮统一转述，见 _reply_images（用户 m11963）。
        mode = str(
            getattr(self.engine.world.context, "chat_image_inline", "auto") or "auto"
        ).lower()
        if mode == "never":
            return []
        try:
            if not bool(await self._chat_images_inline(session_id)):
                return []
        except Exception as exc:  # noqa: BLE001 - 判断不了就按"看不见"处理
            self.logger.debug(f"[virtual_world] 判断主模型能否看图失败：{exc}")
            return []
        keep = set(candidates[-cap:])
        older = [url for url in candidates if url not in keep]
        if not older:
            return []
        return await self._caption_old_images(
            event, older, sources=sources, wait=IMG_CAPTION_GRACE_SECONDS
        )

    async def _reply_images(
        self,
        event: AstrMessageEvent,
        sources: list[str],
        *,
        media_ids: list[str] | None = None,
    ) -> tuple[list[str], dict[str, str], list[str], list[dict[str, Any]]]:
        """这一轮直接交给模型看的图、它们的编号（``图1``/``图2``…）、要转成文字的那几张，
        以及**本轮图片清单**（编号 → 内容身份 + 收藏状态，M2 给提示词与展示记账用）。

        **规则**：发送范围（这次真的会进提示词的聊天记录）里**最近的 ``image_max`` 张图**
        都交给主模型看——不管它是这一条消息带的、还是前面几条带的，按时间序编号 图1/图2/…，
        和附件顺序一一对应；比它们更旧、但仍在发送范围内的图只以文字转述出现
        （被压成概览的老图压根不在这个范围里，不用管）。

        - 主模型看不见图时：这几张全部转述成文字（一次打包），不附图；
        - **没配转述模型**时：主模型看不看得见都照样附图（否则这些图就彻底没了）；
        - 已经转述过的图这次被附上了：它的转述不再渲染出来（见
          ``engine.attach_image_captions`` 与 ``prompt._render_rows``）。

        转述只发生一次：本来就要交给主模型看的图不会再转述一遍（白花钱）。

        M2 追加（方案 §3.1 / §4 / §3.3）：

        - 转述时顺带判定「值得补附」的老图，从新到旧补进附件（每轮 ≤ ``meme_image_max``）；
        - 三级图片共用一个预算分配器（``allocate_image_budget``）：直接附图**不可被挤掉**，
          不够就按优先级砍后面的，并如实记 coverage（不假装没超）；
        - 附件按**时间序统一重排**后再编号——补附进来的老图序号在前，编号、附件顺序、
          ``image_marks`` 三者一一对应；
        - **没真正进模型的图不给编号、不记展示**；进模型的图在请求构造时 ``claimed``。
        """

        session_id = event.unified_msg_origin
        context = self.engine.world.context
        cap = max(1, int(context.image_max))
        vision = getattr(self, "vision", None)
        captioned = bool(vision is not None and vision.enabled)
        mode = str(getattr(context, "chat_image_inline", "auto") or "auto").lower()
        inline = await self._chat_images_inline(session_id)
        pending = await self.engine.take_pending_images(session_id)
        # 按时间排好（先来的在前）：被搭话的那几条消息里的图排前面，最新那张在最后
        own = list(
            dict.fromkeys(
                [str(ref).strip() for ref in [*pending, *sources] if str(ref).strip()]
            )
        )
        # 「发送范围里」的图 = 这次真的会进提示词的聊天记录里的图（被压成概览的早就不在这里了，
        # 那种不用管）。取其中**最近的 ``image_max`` 张**交给主模型看，**不管它是这一条消息带的
        # 还是前面几条带的**——编号按时间序 图1/图2/…，和附件顺序一一对应。
        window = await self.engine.chat_images_for_reply(session_id, PENDING_IMAGE_KEEP)
        all_urls = list(
            dict.fromkeys(
                [
                    *[
                        str(item.get("url") or "").strip()
                        for item in window
                        if str(item.get("url") or "").strip()
                    ],
                    *own,
                ]
            )
        )
        # 显式关掉（``never``）就一张都不附；检测不出主模型能不能看图、又没配转述模型时，
        # 照样附过去（否则这些图就彻底没人看了）
        attach = bool(inline) or (not captioned and mode != "never")
        # 用户 2026-10-23（问题1）：原图只在**原图字节还在、而且还没有转述文本**时才附。
        # 以前是"窗口里最近 cap 张无条件重发"：这一轮附过的图又被回灌进 pending，
        # 下一轮再取回来再附一遍，同一张图永远退不出去（实测一张 33 小时前、临时
        # 文件早被删掉的图还在被当成"最近 3 张"发出去）。
        caption_key = str(getattr(vision, "recipe_key", lambda: "")() or "")
        described: set[str] = set()
        if captioned:
            described = {
                str(ref)
                for item in window
                if str(item.get("captions_key") or "") == caption_key
                for ref in (item.get("captions") or {})
                if str(ref)
            }
        starts_reader = getattr(self, "_reply_round_starts", None)
        round_starts = (
            await starts_reader(session_id) if callable(starts_reader) else []
        )
        source_set = {str(ref).strip() for ref in sources if str(ref).strip()}
        # 用户 m10816 / m10817（2026-10-30 第二次改口径）：附件不再是"只附带上来那一轮"，
        # 而是**最近 IMAGE_ATTACH_ROUNDS 轮内都附原图**——她刚看完之后几轮还在聊这件事时，
        # 得能回头再看原图，而不是只剩一句转述。超过窗口才转成一次转述的文字。
        # 另一半是"一轮里新到的图全部附"：这一条消息带的 + pending 里还没入档的都算本轮，
        # 不占 ``image_max`` 的额度，一次来十几张也要一次看完、不许漏看；从下一轮起才
        # 回到"最近 3 张"的上限（``own`` 之外的图那一支）。
        fresh = [url for url in own if url]
        fresh_set = set(fresh)
        # 第一判据还是**原图字节还在不在**（用户 2026-10-23 续）：本地临时文件还读得到、
        # 或者资产库里还有副本，就照原图附。字节已经不在时，才退回老规矩：只有最近
        # IMAGE_REPLY_ROUNDS 轮内、还没转述过的图再试一次原图（让宿主自己去下载远程地址）。
        # 取不到这个能力（测试桩 / 老宿主）就按"都还在"处理，退回老规矩，不误伤。
        bytes_reader = getattr(self, "_image_bytes_available", None)
        try:
            available = bytes_reader(all_urls) if callable(bytes_reader) else set()
        except Exception as exc:  # pragma: no cover - 判字节失败不该挡回复
            self.logger.debug(f"[virtual_world] 图片字节判据失败：{exc}")
            available = set()
        recent = [
            url
            for url in _round_recent_images(window, all_urls, round_starts)
            if url not in described
        ]
        recent_set = set(recent)
        within_attach = set(
            _round_recent_images(
                window, all_urls, round_starts, IMAGE_ATTACH_ROUNDS
            )
        )
        # 老图（不是本轮新到的）：窗口内 + 字节还在（或字节不在但可以再试一次远程），
        # 最多 cap 张按时间序排；**已经有转述描述的不再附**——描述已经是事实来源。
        elders = [
            url
            for url in all_urls
            if url
            and url not in fresh_set
            and url in within_attach
            and (url in available or url in recent_set)
            and (url not in described or url in source_set)
        ]
        # 本轮新到的图全部附（超过 IMAGE_FRESH_MAX 的留给下一轮）；老图只取最近 cap 张。
        primary = (
            list(dict.fromkeys([*elders[-cap:], *fresh[:IMAGE_FRESH_MAX]]))
            if attach
            else []
        )
        primary = [url for url in all_urls if url in set(primary)]
        rest = [url for url in all_urls if url and url not in set(primary)]
        # 描述已经挂在它自己那条聊天记录上的老图，不再重新转述（2026-10-20）：
        # 只看内存里的"转述过"不够——重启、或者地址从临时文件换成资产库路径之后
        # 就又认不出来，于是同一句描述每轮重刷、一次回复被拖到 30~40 秒。
        # 落盘的 captions 是事实来源：那一行已经有描述，就说明这张已经看过了。
        if captioned and rest and described:
            rest = [url for url in rest if url not in described]
        # 第二级：更老的图先转述一次（顺带拿到「值得补附」的候选标记，不额外多花调用）
        flags: dict[str, bool] = {}
        notes: list[str] = []
        caption_state: dict[str, int] = {}
        if captioned and rest:
            notes = await self._caption_old_images(
                event,
                rest,
                sources=sources,
                flags=flags,
                outcome=caption_state,
                # 用户 2026-10-23（问题2）：「图没读出来」这句注记只在**这一轮确实
                # 带了新图**时才拼；纯文字轮次里挂一句"这几张图没读出内容"，她
                # 会以为对方又发了图，越说越像"我看不见"。
                note_failures=bool(source_set),
                # 用户 2026-10-28：带图的轮次也只等 1.5 秒（``IMG_CAPTION_GRACE_SECONDS``），
                # 没转述完就先注一句"图还在加载"，后台接着看；纯文字轮次 0，一秒不等。
                wait=IMG_CAPTION_GRACE_SECONDS if source_set else 0.0,
            )
        meme = self._meme_settings()
        meme_on = bool(meme is not None and getattr(meme, "enabled", False))
        if (
            captioned
            and not int(caption_state.get("captioned") or 0)
            and rest
            and mode != "never"
            and (not attach or not primary)
        ):
            # 转述一张都没成功，而这一轮又没有任何可附的图——`attach` 是假，**或者**
            # `attach` 是真但一张都没选上（字节已经不在）——就把最近 2 轮内、还没转述
            # 过的原图补上。2026-10-20 加：之前这里 attach 保持 False，表现就是"图在，
            # 但她只会说看不见"。2026-10-23 续：条件从 `not attach` 放宽成
            # `(not attach or not primary)`——attach 现在基本都是真，老条件等于死代码。
            rescue = [url for url in recent if url not in set(primary)]
            if rescue:
                attach = True
                primary = list(dict.fromkeys([*primary, *rescue]))[-cap:]
                rest = [url for url in all_urls if url and url not in set(primary)]
                if described:
                    rest = [url for url in rest if url not in described]
            else:
                self.logger.debug(
                    "[virtual_world] 转述一张都没成功，也没有可补的原图"
                    "（字节已经不在）：这一轮只按文字聊"
                )
        overflow: list[str] = []
        coverage: dict[str, Any] | None = None
        if meme_on and attach and rest:
            # 补附只针对**不是这条消息带的**老图：这条消息自己的图已经在第一级算过一遍，
            # 再补一遍会和注解里的「图N」互相打架（注解按它在消息里的位置编号）。
            candidates = [
                url
                for url in reversed(rest)
                if flags.get(url) and url not in source_set
            ]
            if candidates:
                # 单图字节限制要真的生效，就得带上本机文件的真实大小（取不到就是
                # "不知道"，按 0 算——不假装它很小，也不因此把它砍掉）
                facts = self._media_facts([*primary, *candidates])

                def _budget_item(url: str) -> dict[str, Any]:
                    fact = facts.get(str(url)) or {}
                    return {
                        "url": str(url),
                        "media_id": str(fact.get("media_id") or ""),
                        "size_bytes": int(fact.get("size_bytes") or 0),
                    }

                # 用户 m10817：这一轮新到的图**不占** ``image_max`` 的额度——上限只约束
                # 老图。所以预算的"主图上限"至少放到这一轮实际要附的张数，否则一轮发
                # 十几张时预算会把多出来的砍掉，正好砍成"漏看"。
                primary_cap = max(cap, min(IMAGE_FRESH_MAX + cap, len(primary)))
                budget = allocate_image_budget(
                    [_budget_item(url) for url in primary],
                    [_budget_item(url) for url in candidates],
                    (),
                    image_max=primary_cap,
                    meme_image_max=int(getattr(meme, "meme_image_max", 0) or 0),
                    max_candidate_images_per_prompt=int(
                        getattr(meme, "max_candidate_images_per_prompt", 0) or 0
                    ),
                    max_prompt_images=int(getattr(meme, "max_prompt_images", 10) or 10),
                    max_asset_bytes=int(getattr(meme, "max_asset_bytes", 0) or 0),
                    max_preview_bytes=int(
                        getattr(meme, "max_candidate_preview_bytes", 0) or 0
                    ),
                )
                primary = [
                    str(item.get("url") or "") for item in budget.get("primary") or []
                ]
                overflow = [
                    str(item.get("url") or "") for item in budget.get("overflow") or []
                ]
                coverage = dict(budget.get("coverage") or {})
        # 最终附件 = 三级入选的图**按时间序统一重排**（补附进来的老图在前）
        chosen = set(primary) | set(overflow)
        refs = [url for url in all_urls if url in chosen] if attach else []
        refs = self._order_round_images(refs, window=window, own=own)
        images: list[dict[str, Any]] = []
        if refs and meme_on:
            try:
                refs, images = await self._prepare_round_images(
                    session_id,
                    refs,
                    window=window,
                    own_media_ids=self._own_media_ids(sources, media_ids),
                    primary=set(primary),
                    flags=flags,
                    store=self._meme_store(),
                )
            except Exception as exc:
                self.logger.debug(f"[virtual_world] 本轮图片清单整理失败：{exc}")
                images = []
        # ---- 图必达（用户 2026-10-23 真机事故）----------------------------------
        # AstrBot 拿到原始地址后自己解析，解析失败只 warning 一句「图片预处理结果
        # 为空，将忽略。」，插件完全不知情，注解却照样说「已经一起发给你了」。
        # 所以交给模型之前先把字节抓在自己手里：交出去的是 ``base64://`` 快照，
        # 取不到的那几张移出附件、按张记一条 ``note_vision(ok=False)``。
        snapshotter = getattr(self, "_snapshot_for_model", None)
        if callable(snapshotter):
            try:
                handed, handed_raw, lost, lost_detail = await snapshotter(
                    refs, session_id=session_id
                )
            except Exception as exc:  # 快照失败退回原图地址：不能因此把回复搞挂
                self.logger.debug(f"[virtual_world] 图片快照流程异常，退回原图：{exc}")
                handed, handed_raw, lost, lost_detail = list(refs), list(refs), [], ""
        else:
            handed, handed_raw, lost, lost_detail = list(refs), list(refs), [], ""
        # 没取到本地字节时，**远程地址**还是把原地址交给宿主再试一次（它自己会下载，
        # 这是今天就在走的链路）；本地地址（file://、磁盘路径、无 scheme）没字节就是
        # 真的没有，直接移出附件、注解不替它担保。
        retry = [url for url in lost if _host_fetchable_ref(url)]
        if retry:
            self.logger.debug(
                f"[virtual_world] {len(retry)} 张图没取到本地字节，"
                "仍把原地址交给宿主自己再试一次"
            )
        retry_set = set(retry)
        if lost and not handed and not retry:
            # 一张都没交出去：不许再空口承诺，改成一句实话（有图 → 说图没取到）
            if source_set & set(lost):
                notes.append(f"这条消息带了图，但图没取到（{lost_detail}），先按文字聊")
            else:
                notes.append(f"这一轮没能把图发出去（{lost_detail}），先按文字聊")
            return [], {}, notes, []
        delivered = {raw: snapshot for raw, snapshot in zip(handed_raw, handed)}
        delivered.update((url, url) for url in retry_set)
        refs, marks = _number_snapshots(refs, delivered, sources, claimed=bool(images))
        if not refs:
            return [], {}, notes, []
        snapshot_bytes = sum(
            max(0, len(item) - len("base64://")) * 3 // 4
            for item in refs
            if item.startswith("base64://")
        )
        # 她自己发过的图也在里面（阶段 B3）：得说清楚那是她自己的图，
        # 别让她把"我上次发的照片"当成对方刚递给她的东西重新感慨一遍
        hers = {
            str(item.get("url") or "").strip()
            for item in window
            if str(item.get("who") or "") == "her"
        }
        incoming = {marks[url] for url in source_set if url in marks}
        own_labels = dict.fromkeys(label for url, label in marks.items() if url in hers and label not in incoming)
        if own_labels:
            labels = "、".join(own_labels)
            if labels:
                notes.append(f"［{labels} 是她自己发过的图，不是对方这次发的］")
        detail = f"把 {len(refs)} 张图交给多模态主模型"
        if retry:
            detail += f"（其中 {len(retry)} 张只是原地址，让宿主自己下）"
        if snapshot_bytes:
            detail += f"（已快照 {snapshot_bytes} 字节）"
        if marks:
            detail += f"（聊天记录里的 {len(refs)} 张已编号）"
        if coverage is not None:
            detail += "；" + budget_coverage_text(coverage)
        await self.engine.note_vision(
            session_id, ok=True, images=len(refs), detail=detail
        )
        # 候选池入池在后台跑：测试里的假插件没有这个方法，所以先取再调。
        note_collect = getattr(self, "_note_meme_collect_seen", None)
        if callable(note_collect):
            try:
                note_collect(session_id, window, images)
            except Exception as exc:  # pragma: no cover - 入池永远不该影响回复
                self.logger.debug(f"[virtual_world] 候选池入池跳过：{exc}")
        return refs, marks, notes, images

    @staticmethod
    def _meme_collect_caption(item: dict[str, Any]) -> str:
        """候选池要的画面描述：转述过的图取第一段转述，没有就空着（评审时写"没看清"）。"""

        captions = item.get("captions")
        if isinstance(captions, dict):
            for value in captions.values():
                text = str(value or "").strip()
                if text:
                    return text
        return ""

    def _note_meme_collect_seen(
        self,
        session_id: str,
        window: list[dict[str, Any]] | None = None,
        images: list[dict[str, Any]] | None = None,
        *,
        sources: list[str] | None = None,
        media_ids: list[str] | None = None,
    ) -> None:
        """把这一轮她"看到过"的图按概率投进候选池（后台协程，fail-soft）。

        「看到过」= 这张图真的进了她的上下文。两个入口都走这里：
        ``on_any_message``（每一条消息都跑，她回不回话都算——用户 2026-10-24：
        原来只挂在 ``_reply_images`` 上，她那一轮不回复的图就永远错过了）和
        ``_reply_images``（补上窗口里重新交给模型看的旧图）。候选池只负责攒，
        不收；收与不收等攒够了一批由 tick 里的评审一次性决定。入池失败只记
        debug，绝不影响这一轮的回复。
        """

        try:
            settings = self.engine.meme_collect_settings()
            if not getattr(settings, "active", False):
                return
            captions: dict[str, str] = {}
            for item in window or ():
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "").strip()
                if url and url not in captions:
                    captions[url] = self._meme_collect_caption(item)
            rows: list[dict[str, Any]] = []
            for record in images or ():
                if not isinstance(record, dict):
                    continue
                media_id = str(record.get("media_id") or "").strip()
                if not media_id:
                    continue
                url = str(record.get("url") or "").strip()
                rows.append({"media_id": media_id, "caption": captions.get(url, "")})
            if not rows:
                # 消息刚到（还没转述、也没有窗口记录）这条路径：地址与资产库 id 一一对应
                for url, media_id in zip(sources or (), media_ids or ()):
                    if not str(media_id or "").strip():
                        continue
                    rows.append(
                        {
                            "media_id": str(media_id).strip(),
                            "caption": captions.get(str(url or "").strip(), ""),
                        }
                    )
            if not rows:
                return
            task = asyncio.get_running_loop().create_task(
                self.engine.note_meme_collect_seen(session_id, rows)
            )
            self._meme_collect_tasks.add(task)
            task.add_done_callback(self._meme_collect_tasks.discard)
        except Exception as exc:  # pragma: no cover - 入池永远不该炸
            self.logger.debug(f"[virtual_world] 候选池入池跳过：{exc}")

    @staticmethod
    def _order_round_images(
        urls: list[str], *, window: list[dict[str, Any]], own: list[str]
    ) -> list[str]:
        """把这一轮的附件按**时间序**统一重排（方案 §3.1）。

        聊天记录里的图用留档行的时间排；这一条消息刚带的图（``own``）排在最后——
        它一定是最新的（先来的在前，最新那张在最后）。编号、附件顺序、``image_marks``
        都从这一份顺序出，所以三者天然一一对应。
        """

        at_of: dict[str, float] = {}
        for item in window or []:
            url = str(item.get("url") or "").strip()
            if url and url not in at_of:
                at_of[url] = float(item.get("at") or 0.0)
        own_index = {str(url): index for index, url in enumerate(own or [])}

        def sort_key(pair: tuple[int, str]) -> tuple[int, float, int]:
            index, url = pair
            if url in at_of:
                return (0, at_of[url], index)
            return (1, float(own_index.get(url, index)), index)

        return [url for _, url in sorted(enumerate(urls), key=sort_key)]

    def _meme_settings(self) -> Any:
        """表情包配置的**唯一读取点**（方案 §2.1）。

        关掉时（``world.meme.enabled=False``）这里返回的 settings 自带 ``enabled=False``，
        调用方一律据此走"系统不存在"的老路径——提示词里不出现收藏标注、不附表情包、
        不写展示记录、不发起任何检索。
        """

        try:
            return meme_settings(getattr(self.engine, "world", None))
        except Exception as exc:
            self.logger.debug(f"[virtual_world] 表情包配置读取失败：{exc}")
            return None

    @staticmethod
    def _own_media_ids(
        sources: list[str], media_ids: list[str] | None
    ) -> dict[str, str]:
        """这条消息自己的图 → 内容身份（``_media_ids`` 给的那一份，一一对应）。"""

        out: dict[str, str] = {}
        for source, media_id in zip(sources or [], list(media_ids or [])):
            key = str(source or "").strip()
            value = str(media_id or "").strip()
            if key and value and key not in out:
                out[key] = value
        return out

    def _media_facts(self, urls: list[str]) -> dict[str, dict[str, Any]]:
        """图片地址 → 本机资产的实情（``media_id`` 与字节数）。

        身份是**内容哈希，不是 URL**（方案 §1）：同一个地址换了图就是另一张。
        取不到就返回空——调用方必须按"不知道"处理，不许猜（不许编编号、也不许
        假装知道它有多大）。同地址多份时取最近用过、且本机文件还在的那一份
        （与 ``AstrBotVision._prepare_sources`` 同口径）。字节数给预算分配器用：
        超过单图上限的图**进不了请求**，那就不能给它编号、更不能记展示（方案 §4）。
        """

        from ..core.media_store import source_key
        wanted = {source_key(str(url).strip()): str(url).strip() for url in urls or [] if str(url).strip()}
        found: dict[str, dict[str, Any]] = {}
        if not wanted:
            return found
        try:
            store = self.engine.media_store()
            manifest = store.manifest()
        except Exception as exc:
            self.logger.debug(f"[virtual_world] 资产清单读取失败：{exc}")
            return found
        for media_id, asset in sorted(
            manifest.items(),
            key=lambda item: (
                float(item[1].get("last_used_at") or 0),
                float(item[1].get("created_at") or 0),
            ),
            reverse=True,
        ):
            relevant = [
                wanted[key]
                for source in asset.get("sources", []) or []
                if (key := source_key(str(source).strip())) in wanted and wanted[key] not in found
            ]
            if not relevant or not self.engine.media_file_source(media_id):
                continue
            for source in relevant:
                found[source] = {
                    "media_id": str(media_id),
                    "size_bytes": int(asset.get("size") or 0),
                }
        return found

    def _media_id_map(self, urls: list[str]) -> dict[str, str]:
        """``_media_facts`` 的薄封装：只要内容身份的那几处用它。"""

        return {
            url: str(fact.get("media_id") or "")
            for url, fact in self._media_facts(urls).items()
        }

    def _image_bytes_available(self, urls: list[str]) -> set[str]:
        """这些图片地址里，**原图字节现在还在本机**的那些（用户 2026-10-23 续）。

        判据从「她回过几轮」换成「字节还在不在」：只要本地临时文件还读得到
        （``_readable_local_file``），或者资产库里有它的副本（``_media_facts``
        命中，``media_file_source`` 会返回真实路径），就照原图附——不管过去了
        多少轮。判断本身失败一律当"不在"：宁可不附，也不要为了一张已经没了的
        图拖慢这一轮。
        """

        found: set[str] = set()
        for url in urls or []:
            text = str(url or "").strip()
            if not text:
                continue
            try:
                if _readable_local_file(text):
                    found.add(text)
            except Exception as exc:  # pragma: no cover - 路径判断不该炸
                self.logger.debug(f"[virtual_world] 图片本地文件检查失败：{exc}")
        missing = [
            str(url or "").strip()
            for url in urls or []
            if str(url or "").strip() and str(url).strip() not in found
        ]
        if missing:
            try:
                found.update(self._media_facts(missing))
            except Exception as exc:
                self.logger.debug(f"[virtual_world] 图片资产库检查失败：{exc}")
        return found

    async def _snapshot_for_model(
        self, refs: list[str], *, session_id: str
    ) -> tuple[list[str], list[str], list[str], str]:
        """把要交给模型的图先取成本地字节快照，返回
        ``(交给模型看的地址, 成功的原地址, 失败的原地址, 失败说明)``。

        为什么非要先抓自己手里：AstrBot 那边拿到原始地址后自己解析，失败只
        ``logger.warning("图片预处理结果为空，将忽略。")``，插件完全不知情，注解
        却照样说「已经一起发给你了」（2026-10-23 真机事故）。这里换成
        ``base64://`` 快照之后，成功与否都是我们自己的事实：取不到的移出附件，
        并按张记一条 ``note_vision(ok=False)``。

        fail-soft：没有快照能力（老宿主 / 测试替身）或 ``_prepare_sources`` 抛异常
        时**原样返回**，等于退回今天的行为，不因为图片处理把整轮回复搞挂。
        **base64 内容永远不进日志/事件**（只记条数、字节数）。
        """

        wanted = [str(ref or "").strip() for ref in refs or [] if str(ref or "").strip()]
        if not wanted:
            return [], [], [], ""
        vision = getattr(self, "vision", None)
        prepare = getattr(vision, "_prepare_sources", None)
        if not callable(prepare):
            return list(wanted), list(wanted), [], ""
        try:
            snapshots = list(await prepare(list(wanted), session_id=session_id) or [])
        except Exception as exc:
            self.logger.debug(f"[virtual_world] 图片快照失败，退回原图地址：{exc}")
            return list(wanted), list(wanted), [], ""
        handed: list[str] = []
        kept: list[str] = []
        lost: list[str] = []
        for index, raw in enumerate(wanted):
            snapshot = ""
            if index < len(snapshots):
                snapshot = str(snapshots[index] or "").strip()
            if snapshot:
                handed.append(snapshot)
                kept.append(raw)
            else:
                lost.append(raw)
        detail = ""
        if lost:
            reasons: list[str] = []
            for raw in lost:
                position = wanted.index(raw) + 1
                try:
                    problem = _local_file_problem(raw)
                except Exception:  # pragma: no cover - 归因失败也别挡路
                    problem = "没取到字节"
                reasons.append(f"图{position} {problem}")
            detail = "；".join(reasons)
            try:
                await self.engine.note_vision(
                    session_id,
                    ok=False,
                    images=len(lost),
                    detail=(
                        f"这批 {len(wanted)} 张里有 {len(lost)} 张没取到图字节：{detail}"
                    ),
                )
            except Exception as exc:
                self.logger.debug(f"[virtual_world] 图片失败事件写入失败：{exc}")
        return handed, kept, lost, detail

    async def _collected_references(
        self, urls: list[str], *, session_id: str
    ) -> dict[str, str]:
        """这几张图里**已经收藏过**的，各给一行"引用"（收藏编号 + 内容 hash）。

        返回 ``{图片地址: 引用行}``；收藏功能关着、取不到内容身份、或那条收藏没有
        可用语义时都不返回它——调用方回退到转述（设计 §13.1）。
        """

        settings = self._meme_settings()
        if not getattr(settings, "enabled", False):
            # 总开关关着：连资产库都不碰（与"系统不存在"逐字节一致）
            return {}
        store = self._meme_store()
        known: dict[str, str] = {}
        ids = self._media_id_map(urls)
        for url in urls:
            media_id = ids.get(str(url).strip(), "")
            if not media_id:
                continue
            try:
                caption = await asyncio.to_thread(
                    store.reference_caption,
                    media_id,
                    scope_kind=_scope_kind_for_session(session_id),
                    scope_id=session_id,
                )
            except Exception as exc:
                self.logger.debug(f"[virtual_world] 收藏查询失败：{exc}")
                continue
            if caption:
                known[str(url).strip()] = str(caption)
        return known

    async def _prepare_round_images(
        self,
        session_id: str,
        refs: list[str],
        *,
        window: list[dict[str, Any]],
        own_media_ids: dict[str, str],
        primary: set[str],
        flags: dict[str, bool],
        store: Any,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """把这一轮真正要交给模型的图整理成清单，并把展示记账认领下来（M2）。

        清单是**编号的唯一来源**（方案 §5）：``图N`` 只出现在这里，模型只能照抄；
        收藏状态一律查 ``MemeStore``，不许凭"好像见过"自己编编号。

        记账（方案 §3.3）：请求构造时 ``claimed``；``delivered`` 封死这次出现、
        ``failed`` 下一轮可重试、并发靠主键事务只让一个请求认领成功。**直接附图
        不受认领结果影响**（用户这一轮的图不能被挤掉）；补附图认领不到就不附。
        """

        seat: dict[str, dict[str, Any]] = {}
        for item in window or []:
            url = str(item.get("url") or "").strip()
            if url:
                seat.setdefault(url, item)
        scope_kind = _scope_kind_for_session(session_id)
        records: list[dict[str, Any]] = []
        for url in refs:
            row = seat.get(url) or {}
            media_id = str(row.get("media_id") or own_media_ids.get(url) or "")
            seq = int(row.get("seq") or 0)
            position = int(row.get("index") or 0)
            status: dict[str, Any] = {}
            if media_id:
                try:
                    status = await asyncio.to_thread(
                        store.image_status,
                        media_id,
                        scope_kind=scope_kind,
                        scope_id=session_id,
                    )
                except Exception as exc:
                    self.logger.debug(f"[virtual_world] 收藏状态查询失败：{exc}")
                    status = {}
            records.append(
                {
                    "label": "",
                    "url": url,
                    "media_id": media_id,
                    "seq": seq,
                    "index": position,
                    "tier": "primary" if url in primary else "overflow",
                    "replenish": bool(flags.get(url)),
                    "collected": bool(status.get("collected")),
                    "usable": bool(status.get("usable")),
                    "entry_id": str(status.get("entry_id") or ""),
                    "name": str(status.get("name") or ""),
                    "state": str(status.get("state") or ""),
                    "status_text": _meme_status_text(status),
                    "occurrence_id": (
                        occurrence_id_for(session_id, seq, position) if seq else ""
                    ),
                    "phase_id": PHASE_REPLY,
                    "claim_ok": False,
                    "claim_reason": "",
                }
            )
        claims: list[dict[str, Any]] = []
        if store is not None:
            claims = await asyncio.to_thread(
                store.claim_exposures,
                [
                    {
                        "occurrence_id": item["occurrence_id"],
                        "media_id": item["media_id"],
                        "session_id": session_id,
                        "url": item["url"],
                    }
                    for item in records
                    if item["occurrence_id"]
                ],
                phase_id=PHASE_REPLY,
            )
        by_url = {str(item.get("url") or ""): item for item in claims or []}
        kept: list[dict[str, Any]] = []
        for item in records:
            claim = by_url.get(item["url"])
            if claim is None:
                # 这条消息的行还没落库（没有留档坐标）：没有 occurrence，也就没有
                # "一次性机会"可言——照样附上，只是不记账
                kept.append(item)
                continue
            item["claim_ok"] = bool(claim.get("ok"))
            item["claim_reason"] = str(claim.get("reason") or "")
            if item["claim_ok"] or item["tier"] == "primary":
                kept.append(item)
        final = [str(item["url"]) for item in kept]
        for index, item in enumerate(kept, start=1):
            item["label"] = f"图{index}"
        return final, kept

    def _caption_refs(self, urls: list[str]) -> dict[str, str]:
        """把图片地址换成"内容身份"引用，供"这张看过了"记账用。

        同一张图会被不同的地址指向：OneBot 给的是每次都不同的临时文件，过期后
        ``pick_chat_images`` 又换成资产库路径。按地址记账等于每轮都认不出来，
        所以能查到资产就用 ``media:<内容 id>``，查不到才退回地址。
        """

        try:
            store = self.engine.media_store()
        except Exception:  # noqa: BLE001 - 资产库不可用就别拦着转述
            store = None
        out: dict[str, str] = {}
        for url in urls or []:
            text = str(url or "").strip()
            if not text:
                continue
            ref = text
            if store is not None:
                try:
                    asset = store.by_source(text)
                except Exception:  # noqa: BLE001
                    asset = None
                media_id = str(getattr(asset, "media_id", "") or "")
                if media_id:
                    ref = f"media:{media_id}"
            out[text] = ref
        return out

    async def _reply_round_starts(self, session_id: str) -> list[float]:
        """她在**这个会话**里已经回过的那几轮（起点时间，旧的在前）。

        只用来算"这张图是几轮前的"（用户 2026-10-23：超过 2 轮的图不附原图）。
        读不到就返回空表——数不出来不该反过来少给她看图。
        """

        try:
            async with self.engine.session_state(session_id) as state:
                rows = self.engine.chat_window(state, session_id)
        except Exception as exc:  # noqa: BLE001 - 数不出来按"她还没回过"算
            self.logger.debug(f"[virtual_world] 取她的回复轮次失败：{exc}")
            return []
        return _reply_round_starts([r for r in rows or () if (r.get('origin') or state.session_id) == session_id])

    async def _caption_old_images(
        self,
        event: AstrMessageEvent,
        urls: list[str],
        *,
        sources: list[str] | None = None,
        flags: dict[str, bool] | None = None,
        wait: float | None = IMG_CAPTION_WAIT_SECONDS,
        outcome: dict[str, int] | None = None,
        note_failures: bool = True,
    ) -> list[str]:
        """把这几张图打包转述一次，返回要写进这条消息注解的那几句。

        挂在哪：属于**这条消息**的图（她正看着的那几张）写进这条消息的注解；
        更早的图把描述挂回它们原来那条聊天记录上——不然描述会串到别人头上，
        下一轮她也对不上"哪张图是什么"。

        ``flags``（M2）：给了就把每张图「值不值得补附」的候选标记回填进去
        （方案 §3.1）——跟画面描述同一次调用判定，**不额外多花一次模型调用**。

        ``wait``（用户 m08448 / 2026-10-23 续）：最多等转述多久。**带图的那一轮**
        给 ``IMG_CAPTION_WAIT_SECONDS``（10 秒）——1.5 秒经常不够一次多模态调用，
        超时就算了等于把这一轮的老图扔进黑洞；**纯文字轮次**给 0（调用方传，见
        ``_reply_images``），一点都不多等。等不到也不是"当没发生"：后台继续看完
        （描述写进缓存，下一轮直接用），这一轮返回一句"还没转述完"，并记一条
        ``caption_timeout`` 事件。后台协程（:meth:`_caption_in_background`）传
        ``None``，一直等到看完。

        ``outcome``（用户 2026-10-23）：给了就回填这一轮的结果计数
        （``captioned`` / ``failed`` / ``blocked``）——调用方按"一张都没成功"决定
        要不要退回附图，不能靠"返回的注记是不是空的"（注记现在会被条件挡住）。

        ``note_failures``（用户 2026-10-23，问题2）：失败时要不要返回那句「没读出来」。
        只有**这一轮确实带了新图**时才该为真；纯文字轮次挂一句"这几张图没读出内容"，
        她会以为对方又发了图。

        **已经收藏过的图不再重转述**（设计 §13.1）：改写一行引用（收藏编号 +
        内容 hash）。这样 ``captions`` 槽里放的是收藏语义（"这是猫猫探头表情包"）
        而不是重新描述的画面——记忆压缩拿到的就是这句，是故意的。
        """

        session_id = event.unified_msg_origin
        vision = getattr(self, "vision", None)
        if vision is None or not vision.enabled:
            return []

        def _mark(captioned: int = 0, failed: int = 0, blocked: int = 0) -> None:
            if outcome is None:
                return
            outcome["captioned"] = int(outcome.get("captioned") or 0) + int(captioned)
            outcome["failed"] = int(outcome.get("failed") or 0) + int(failed)
            outcome["blocked"] = int(outcome.get("blocked") or 0) + int(blocked)

        caption_key = str(getattr(vision, "recipe_key", lambda: "")() or "")
        await self.engine.invalidate_image_captions(session_id, key=caption_key)
        # 先解析当前字节再查内容缓存，同一个 URL 也可能换图。
        targets = list(dict.fromkeys(str(url).strip() for url in urls if str(url).strip()))
        if not targets:
            return []
        # 收藏查询要排在转述之前：命中的图只写引用，不调转述模型（设计 §13.3）。
        # 收藏这一层是**旁路**：查不动就回退转述，绝不因为表情包把转述拖垮。
        try:
            collected = await self._collected_references(targets, session_id=session_id)
        except Exception as exc:
            self.logger.debug(f"[virtual_world] 收藏查询失败，这几张按未收藏转述：{exc}")
            collected = {}
        pending = [url for url in targets if url not in collected]
        # 已经转述过的那几张不再重转述（2026-10-20）：
        # 以前每一轮都把窗口里所有老图重看一遍，表现是同一句描述反复刷、
        # 一次回复被拖到 30~40 秒，而且"新图到底有没有被看"根本看不出来。
        # 记账用**内容身份**（资产库 media id）而不是地址：临时文件的地址会变、
        # 过期后还会被换成资产库路径，按地址记等于每次都是"没见过"。
        refs = self._caption_refs(targets)
        fresh = set(self.engine.uncaptioned_images(list(refs.values()), key=caption_key))
        # 留档里已经挂着描述的那些也算"看过"：进程里那份记录重启就没了，
        # 但描述还挂在聊天记录上（跨会话共享留档，重启后不该整窗重看一遍）。
        try:
            covered = set(
                await self.engine.captioned_image_refs(session_id, key=caption_key)
            )
        except Exception as exc:  # noqa: BLE001 - 读不到就只靠内存那份记账
            self.logger.debug(f"[virtual_world] 读已转述清单失败，只按内存记账：{exc}")
            covered = set()
        # 留档里记的是地址，这里要换算成同一套"内容身份"再比
        covered = {refs.get(url, url) for url in covered} | covered

        def _seen(url: str) -> bool:
            ref = refs.get(url, url)
            return ref not in fresh or ref in covered or url in covered

        skipped = [url for url in pending if _seen(url)]
        pending = [url for url in pending if not _seen(url)]
        # 用户 2026-10-23（问题2）：**转述失败**过的图（临时文件被清理 / 超过 10MB /
        # 根本不是图片）在 ``IMG_CAPTION_FAILURE_TTL_SECONDS`` 内不再重试、也不再
        # 重复注记。以前只有 60 秒的进程内负缓存，坏图每轮重看一次、每轮跟她说一遍
        # "看不见"，听上去像她一直没收到图。失败标记按**内容身份**落库，重启也认。
        if pending:
            failed_recently = await self._load_caption_failures(
                [refs.get(url, url) for url in pending]
            )
            blocked = [url for url in pending if refs.get(url, url) in failed_recently]
            if blocked:
                self.logger.debug(
                    f"[virtual_world] {len(blocked)} 张图 "
                    f"{IMG_CAPTION_FAILURE_TTL_SECONDS / 3600:.0f} 小时内转述失败过，"
                    "这次不再重试"
                )
                pending = [
                    url for url in pending if refs.get(url, url) not in failed_recently
                ]
            _mark(blocked=len(blocked))
        if skipped:
            self.logger.debug(
                f"[virtual_world] {len(skipped)} 张图已经转述过（配方 {caption_key}），跳过；"
                f"这次要看的 {len(pending)} 张"
            )
        if not pending and not collected:
            # 没有新图、也没有需要补写的收藏引用：这一轮不用看，也不必记事件
            _mark()
            return []
        captions: list[str] = []
        looked: list[bool] = []
        if pending:
            call = vision.describe(
                pending,
                question=str(event.get_message_str() or ""),
                quoted=_quoted_text(event),
                context_lines=await self._recent_chat_lines(event),
                session_id=session_id,
                flags=looked,
                scene_hint=_sticker_hint(_sticker_marks(event, len(pending))),
            )
            try:
                if wait is None:
                    captions = await call
                else:
                    # 超时**不取消**，让它继续在后台跑完（描述写进缓存，下一轮直接用）
                    task = asyncio.ensure_future(call)
                    # 记账只为"别让它被回收"；测试桩不走 __init__ 时没有这个集合
                    tasks = getattr(self, "_caption_tasks", None)
                    if tasks is not None:
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
                    captions = await asyncio.wait_for(
                        asyncio.shield(task), timeout=max(0.05, float(wait))
                    )
            except asyncio.TimeoutError:
                # 用户 2026-10-23（问题3）：超时**不再 return [] 当没发生**。
                # 后台继续看（描述写进缓存，下一轮直接用），但这一轮要留下明确
                # 痕迹：一条 ``caption_timeout`` 事件 + 一句"还没转述完"的注记。
                # 纯文字轮次（``note_failures=False``）不写事件、不注记，免得每轮刷。
                self.logger.debug(
                    f"[virtual_world] 转述还没看完（{len(pending)} 张，"
                    f"等了 {wait} 秒），后台继续；这一轮按未完成处理"
                )
                _mark()
                if not note_failures:
                    return []
                try:
                    await self.engine.note_vision(
                        session_id,
                        ok=False,
                        images=len(pending),
                        detail=(
                            f"caption_pending：这 {len(pending)} 张还在转述，"
                            "这一轮先按「还在加载」注记，不阻塞回复（后台继续看）"
                        ),
                    )
                except Exception as exc:  # pragma: no cover - 事件写不进去也别挡回复
                    self.logger.debug(f"[virtual_world] 超时事件写入失败：{exc}")
                # 用户 2026-10-28：不阻塞、也不说"没读出来"——就当她还在加载。
                # 这句是给主模型看的：这一轮先按图里大概有什么理解，别编细节。
                return [
                    f"这轮的 {len(pending)} 张图还在加载（后台正在转述）：先按图里"
                    "大概的样子接话，别编画面细节，也别反复说看不见；下一轮描述就补上了"
                ]
            except Exception as exc:
                self.logger.debug(f"[virtual_world] 图片转述异常：{exc}")
                captions = []
                looked = []
        if flags is not None:
            for url, flag in zip(pending, looked or []):
                flags[url] = bool(flag)
            # 已经收藏过的图不用再"补附"：收藏记录已经在手，收它的机会不需要再给
            for url in collected:
                flags[url] = False
        pairs = list(collected.items())
        pairs.extend(
            (url, text)
            for url, caption in zip(pending, captions or [])
            if (text := _validated_caption(caption))
        )
        failed_urls = [
            url for url in pending if url not in {target for target, _text in pairs}
        ]
        if not pairs:
            reason = str(getattr(vision, "last_error", "") or "转述没有返回内容")
            labels = self._caption_failure_labels(failed_urls or targets, sources=sources)
            # 失败要**落库记账**（带 TTL）：这几张在 6 小时内不再重试也不再重复注记
            await self._remember_caption_failures(
                [refs.get(url, url) for url in (failed_urls or targets)],
                self._caption_reason_text(reason),
            )
            await self.engine.note_vision(
                session_id,
                ok=False,
                images=len(targets),
                detail=f"{labels} 没读出来：{self._caption_reason_text(reason)}",
            )
            _mark(failed=len(failed_urls or targets))
            if not note_failures:
                # 用户 2026-10-23（问题2）：这一轮没有新图（或者这几张不是这一轮的
                # 新图），就**不往用户文本里拼**这句。以前无条件拼——纯文字消息后面
                # 也挂一句"这几张图没读出内容"，而失败又不记账，坏图每轮重试、
                # 每轮说一次，自激成"她反复说看不见"。
                return []
            return [
                f"{labels} 没读出来（{self._caption_reason_text(reason)}）；"
                "别编画面，也别反复说看不见"
            ]
        failed_urls = [
            url
            for url in pending
            if url not in {target for target, _text in pairs}
        ]
        if failed_urls:
            # 一部分成功、一部分失败：成功的清标记，失败的下次不再重试
            await self._remember_caption_failures(
                [refs.get(url, url) for url in failed_urls],
                self._caption_reason_text(
                    str(getattr(vision, "last_error", "") or "转述没有返回内容")
                ),
            )
        here = {str(item).strip() for item in (sources or [])}
        # 这条消息里的第几张：编号要跟「图1/图2」对得上，不能按"这次转述了几张"重排
        order = {
            str(url).strip(): index + 1
            for index, url in enumerate(sources or [])
            if str(url).strip()
        }
        notes: list[str] = []
        elsewhere: dict[str, str] = {}
        for url, caption in pairs:
            text = readable_caption(caption)
            if not text:
                continue
            if url in here:
                notes.append(f"图{order.get(url, len(notes) + 1)}：{text}")
            else:
                elsewhere[url] = text
        attached = await self.engine.attach_image_captions(session_id, elsewhere, key=caption_key)
        self.engine.mark_images_captioned(
            [refs.get(url, url) for url, _text in pairs], key=caption_key
        )
        # 看成了：把之前的失败标记清掉（下次换的新图不该被旧标记挡住）
        await self._forget_caption_failures([refs.get(url, url) for url, _text in pairs])
        _mark(captioned=len(pairs))
        await self.engine.note_vision(
            session_id,
            ok=True,
            images=len(pairs),
            detail=(
                f"转述了 {len(pairs)} 张（没随这次请求交给主模型的那几张）"
                + (f"，其中 {attached} 张挂回了它们原来那条消息" if attached else "")
                + "："
                + "；".join(text for _url, text in pairs)
            ),
        )
        return notes

    async def _load_caption_failures(self, fingerprints: list[str]) -> set[str]:
        """这些图（按内容身份）里，:data:`IMG_CAPTION_FAILURE_TTL_SECONDS` 内转述失败过的。

        用户 2026-10-23（问题2）：失败必须**落库**——进程内那份负缓存只有 60 秒，
        重启就没了，而"文件已被清理 / 超过 10MB / 不是图片"这几件几小时内不会变好。
        读不到库就按"没失败过"处理（不能因为记账坏了就看不到图）。
        """

        keys = [str(item) for item in fingerprints or [] if str(item)]
        if not keys:
            return set()
        db = getattr(self, "db", None)
        if db is None:  # 替身/测试里没有库：按"没失败过"处理
            return set()
        try:
            rows = await db.call(
                "recent_image_caption_failures", keys, IMG_CAPTION_FAILURE_TTL_SECONDS
            )
        except Exception as exc:  # noqa: BLE001 - 记账读不出来不该拦住转述
            self.logger.debug(f"[virtual_world] 读转述失败标记失败（按没失败处理）：{exc}")
            return set()
        return {str(item) for item in (rows or []) if str(item)}

    async def _remember_caption_failures(
        self, fingerprints: list[str], reason: str
    ) -> None:
        """记下"这几张看不成"（带 TTL）：TTL 内不再重试、也不再重复注记。"""

        keys = [str(item) for item in fingerprints or [] if str(item)]
        if not keys:
            return
        db = getattr(self, "db", None)
        if db is None:
            return
        try:
            await db.call(
                "record_image_caption_failures",
                keys,
                str(reason or ""),
                IMG_CAPTION_FAILURE_TTL_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001
            self.logger.debug(f"[virtual_world] 记转述失败标记失败：{exc}")

    async def _forget_caption_failures(self, fingerprints: list[str]) -> None:
        """这几张看成了：清掉失败标记。"""

        keys = [str(item) for item in fingerprints or [] if str(item)]
        if not keys:
            return
        db = getattr(self, "db", None)
        if db is None:
            return
        try:
            await db.call("clear_image_caption_failures", keys)
        except Exception as exc:  # noqa: BLE001
            self.logger.debug(f"[virtual_world] 清转述失败标记失败：{exc}")

    @staticmethod
    def _caption_failure_labels(urls: list[str], *, sources: list[str] | None) -> str:
        """失败的是**哪几张**（用户 2026-10-23，问题2）。

        这条消息里带来的按「图N」（和附件编号一致）；更早的图这一轮根本没进附件，
        再叫它「图N」会和真的附件编号打架，所以按「记录里的第N张」编号。
        """

        order = {
            str(url).strip(): index + 1
            for index, url in enumerate(sources or [])
            if str(url).strip()
        }
        labels: list[str] = []
        older = 0
        for url in urls or []:
            key = str(url).strip()
            if not key:
                continue
            if key in order:
                labels.append(f"图{order[key]}")
            else:
                older += 1
                labels.append(f"记录里的第 {older} 张")
        return "、".join(dict.fromkeys(labels)) or "这几张图"

    @staticmethod
    def _caption_reason_text(reason: str) -> str:
        """把 ``last_error`` 修成一句能直接读的原因（去掉重复的"图片没读成："前缀）。"""

        text = " ".join(str(reason or "").split())
        for prefix in ("图片没读成：", "图片没读成:", "看图失败：", "看图失败:"):
            if text.startswith(prefix):
                text = text[len(prefix) :].strip()
        if not text or text == "图片未能取得有效本地资产，不能判断画面":
            return "转述没有返回内容"
        return text

    async def _chat_images_inline(self, session_id: str) -> bool:
        """聊天记录里的图要不要直接发给主模型（配置 + Provider 勾选的模态）。"""

        mode = str(
            getattr(self.engine.world.context, "chat_image_inline", "auto") or "auto"
        ).lower()
        if mode == "never":
            sees = False
        elif mode == "always":
            sees = True
        else:
            sees = bool(await self._main_model_sees_images(session_id))
        # 引擎也要知道（用户 m14731）：她能不能"看见图再挑表情包"取决于这个。
        # 纯文字模型时表情包候选图附上也白附，引擎那边会改成按检索分替她挑。
        try:
            self.engine.sees_images = sees
        except Exception:  # noqa: BLE001 - 只是记账，失败不影响这一轮
            pass
        return sees

    async def _main_model_sees_images(self, session_id: str) -> bool | None:
        """主模型能不能吃图：读 AstrBot 里这个 Provider 勾选的模态。

        读不到（老版本、没有这个字段、不是 AstrBot 的 Provider）返回 ``None``——
        调用方按"不能"处理，用户可以把它改成 ``always`` 强制打开。
        """

        try:
            provider_id = (getattr(self, "llm_provider_id", "") or "").strip()
            if not provider_id:
                provider_id = await self.context.get_current_chat_provider_id(session_id)
            if not provider_id:
                return None
            provider = self.context.get_provider_by_id(provider_id)
            return _provider_supports_images(provider)
        except Exception as exc:
            self.logger.debug(f"[virtual_world] 读主模型的模态失败：{exc}")
            return None

    async def _recent_chat_lines(self, event: AstrMessageEvent) -> list[str]:
        """最近几句群聊，用来给图片转述提供话题背景。"""

        session_id = event.unified_msg_origin
        try:
            state = await self.engine.load_state(session_id, cold_start=False)
            items = self.engine.chat_context(state)
        except Exception:
            return []
        lines: list[str] = []
        for item in items:
            who = "她" if item.get("is_self") else (item.get("name") or item.get("user_id") or "")
            content = " ".join(str(item.get("text") or "").split())
            if content:
                lines.append(f"{who}: {content[:80]}")
        return lines

    def _queue_image_captions(
        self, event: AstrMessageEvent, sources: list[str]
    ) -> None:
        """收图那一刻就把转述排到后台（用户 m08448）。

        以前转述发生在**回复路径**里：9 张图要等 20~40 秒才轮到主模型，而这段时间
        她只是在等。现在改成收消息时就起一个后台协程去看，回复路径最多等
        ``IMG_CAPTION_WAIT_SECONDS``；这一轮没赶上就用原图直接交给多模态主模型，
        描述写进缓存，下一轮（以及挂回聊天记录的那份）就有了。

        只转述**这一轮用不上**的图：能直接交给多模态主模型看的那几张不花这笔钱
        （``chat_image_inline`` 为 ``never`` 时她看不见图，那就全都得转）。
        """

        sources = [str(item).strip() for item in sources if str(item).strip()]
        if not sources:
            return
        vision = getattr(self, "vision", None)
        if vision is None or not getattr(vision, "enabled", False):
            return
        wanted = list(dict.fromkeys(sources))
        task = asyncio.create_task(self._prepare_image_captions(event, wanted))
        self._caption_tasks.add(task)
        task.add_done_callback(self._caption_tasks.discard)

    async def _prepare_image_captions(
        self, event: AstrMessageEvent, sources: list[str]
    ) -> None:
        """挑出「这一轮看不到、只能靠文字描述」的图，交给后台转述。"""

        context = getattr(self.engine.world, "context", None)
        mode = str(getattr(context, "chat_image_inline", "auto") or "auto")
        try:
            cap = max(0, int(getattr(context, "image_max", 3) or 0))
        except Exception:  # noqa: BLE001 - 读不到就按 0（等于全转）
            cap = 0
        wanted: list[str] = []
        # 主模型能不能直接看图：不能看的时候，上限以内那几张也一样只能靠文字，
        # 必须一起转述（用户 m11963）。以前这里只挑「超出上限」的那张，遇到
        # 纯文字主模型就会出现「既没附原图、也没转述」的空档。
        try:
            sees_images = bool(await self._chat_images_inline(event.unified_msg_origin))
        except Exception as exc:  # noqa: BLE001 - 判断不了就按"看不见"处理，宁可多转
            self.logger.debug(f"[virtual_world] 判断主模型能否看图失败：{exc}")
            sees_images = False
        if mode == "never" or cap <= 0 or not sees_images:
            # 主模型看不见图时这里不再提前转述：转述要落在聊天记录那一行上才会
            # 进提示词，而这时候这一条还没入档（会丢）。留给回复那一轮统一转，
            # 见 _caption_overflow（用户 m11963）。
            return
        else:
            # 窗口里超过 cap 的那张（最旧的一张）就是这一轮只能给文字的那张
            try:
                picks = await self.engine.chat_images_for_reply(
                    event.unified_msg_origin, cap + 1
                )
            except Exception:  # noqa: BLE001 - 取不到窗口就不转
                picks = []
            if len(picks) > cap:
                oldest = str(picks[0].get("url") or "")
                if oldest and oldest in sources:
                    wanted = [oldest]
        if not wanted:
            return
        try:
            limit = int(
                getattr(self.engine.world.media, "caption_max_per_round", 0) or 0
            )
        except Exception:  # noqa: BLE001 - 读不到就不限
            limit = 0
        if limit > 0:
            wanted = wanted[:limit]
        if not wanted:
            return
        task = asyncio.create_task(self._caption_in_background(event, wanted))
        self._caption_tasks.add(task)
        task.add_done_callback(self._caption_tasks.discard)

    async def _caption_in_background(
        self, event: AstrMessageEvent, urls: list[str]
    ) -> None:
        """后台跑一次转述：只往缓存和聊天记录里写，不产生任何要发出去的话。"""

        try:
            await self._caption_old_images(event, urls, wait=None)
        except Exception as exc:  # noqa: BLE001 - 后台任务不许把异常抛到事件循环
            self.logger.debug(f"[virtual_world] 后台转述失败：{exc}")

    async def _deliver_image_reaction(
        self, event: AstrMessageEvent, session_id: str, sources: list[str]
    ) -> None:
        """转述这几张图，把「这张有点意思」交给引擎（有趣分由引擎那一拍评）。"""

        try:
            captions = await self.vision.describe(
                sources,
                question=str(event.get_message_str() or ""),
                quoted=_quoted_text(event),
                context_lines=await self._recent_chat_lines(event),
                session_id=session_id,
                scene_hint=_sticker_hint(_sticker_marks(event, len(sources))),
            )
            await self.engine.offer_image_reaction(
                session_id,
                images=sources,
                captions=captions,
                event_id=str(
                    _incoming_identity(event, event.get_message_str() or "").get(
                        "event_id"
                    )
                    or ""
                ),
                sender=str(event.get_sender_id() or ""),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.logger.debug(f"[virtual_world] 看图接话登记失败：{exc}")
