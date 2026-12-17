"""多模态识图、图片转述、转发摘要与表情包三栏描述适配器。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import time
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core.defaults import DEFAULT_CAPTION_PROMPT, DEFAULT_FORWARD_PROMPT
from ..core.json_actions import loads_json_repaired
from ..core.meme_settings import meme_settings
from ..protocol import (
    MAX_FORWARD_IMAGES,
    _clean_forward_summary,
    _is_usable_image_ref,
    _local_file_problem,
    _looks_like_image_file,
    _readable_local_file,
)

if TYPE_CHECKING:
    from ..main import VirtualWorldPlugin


CAPTION_SYSTEM_PROMPT = DEFAULT_CAPTION_PROMPT
"""看图提示词的内置默认值；「全局设置 → 图片转述」里可以改成自己的一套。"""

# 多图合并成一次调用时，要模型按「图1：…」逐行输出；解析不出来就退回逐张。
_MULTI_IMAGE_RULE = (
    "\n\n这次一次给你 {count} 张图：每张图各一行，"
    "以「图1：」「图2：」这样开头，顺序和图片顺序一致，不要合并成一行。"
)


def _split_multi_caption(text: str, count: int) -> list[str]:
    """把「图1：… 图2：…」拆成逐图结果；对不上就返回空列表（调用方退回逐张）。"""

    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if len(lines) < count:
        return []
    if len(lines) != count:
        return []
    picked: list[str] = []
    for index, line in enumerate(lines, start=1):
        prefixes = (f"图{index}：", f"图{index}:", f"{index}：", f"{index}.", f"{index})", f"{index}）")
        prefix = next((prefix for prefix in prefixes if line.startswith(prefix)), None)
        if prefix is None:
            return []
        line = line[len(prefix) :].strip()
        picked.append(line)
    return picked if all(picked) else []

# 老版本转述里拼过「与话题的关系：…」这半句（2026-10-21 已删掉这个功能）：
# 读老数据时把它剔掉，只留画面/类型/文字。
_CAPTION_RELATION_MARKERS = ("与话题的关系", "和话题的关系", "与当前话题", "关系：")


def _caption_prefix(caption: str) -> str:
    """从一整条转述里切出"与话题无关"的那半句。切不出来就整条返回。"""

    text = " ".join(str(caption or "").split())
    if not text:
        return ""
    cut = len(text)
    for marker in _CAPTION_RELATION_MARKERS:
        index = text.find(marker)
        if index > 0:
            cut = min(cut, index)
    prefix = text[:cut].strip(" ｜|，,。;；")
    return prefix or text


def _images_head(count: int) -> str:
    """这条消息带了几张图（收图那一步写进留档的中性说法）。

    交付决策在准备回复时才做（`_reply_images`），所以这里**不写编号、也不承诺**
    "会一起发给你"——那一步会再给一句带编号的说明。
    """

    total = max(0, int(count or 0))
    if total <= 0:
        return ""
    return f"这条消息带了 {total} 张图片"


def _scope_kind_for_session(session_id: str) -> str:
    """会话 → 收藏范围口径（``meme_sources.allowed_scopes`` 里那套 kind）。

    历史上平台字段就是 ``GroupMessage`` / ``FriendMessage``（见 ``consolidate.py``），
    插件里判群聊一直是 ``":GroupMessage:" in session_id``（``main.py`` 与
    ``engine.py`` 的既有写法），这里沿用同一口径。
    """

    return "group" if ":GroupMessage:" in str(session_id or "") else "private"


def _meme_status_text(status: dict[str, Any] | None) -> str:
    """一张图的收藏状态 → 提示词里那句括号标注（方案 §5）。

    **编号只能由代码给**：这里用的是 ``MemeStore.image_status`` 查出来的
    ``entry_id``，模型不许自己编（"已收藏，编号 meme_000028"）。四种情况分别说清：

    * 没收藏过 → ``未收藏``；
    * 收藏过、现在可用 → ``已收藏，编号 meme_000028，名称：猫猫探头``；
    * 收藏过、现在不可用（停用 / 记录删了 / 文件缺失 / 范围不可用）→ 如实说"用不了"，
      不能糊成"已收藏"（那样她会照着用一条停掉的收藏）；
    * 空状态 → ``未收藏``。
    """

    data = dict(status or {})
    if not data.get("collected"):
        return "未收藏"
    entry_id = str(data.get("entry_id") or "").strip()
    name = str(data.get("name") or "").strip()
    if data.get("usable"):
        text = "已收藏"
        if entry_id:
            text += f"，编号 {entry_id}"
        if name:
            text += f"，名称：{name}"
        return text
    label = str(data.get("label") or "").strip() or "现在用不了"
    head = f"收藏过（编号 {entry_id}）" if entry_id else "收藏过"
    return f"{head}，但现在不可用：{label}"


def _strip_image_index(text: str) -> str:
    """剥掉模型自己加的「图1：」「图 1：」「1.」这类编号前缀。"""

    body = str(text or "").strip()
    for _ in range(2):
        match = re.match(
            r"^(?:图\s*[0-9一二三四五六七八九十]+|[0-9]+|[一二三四五六七八九十]+)\s*[：:.、)）]\s*",
            body,
        )
        if not match:
            break
        body = body[match.end() :].strip()
    return body


def _image_fingerprint(source: str) -> str:
    """一张图的稳定指纹：同一个文件换链接也能认出来。

    - ``base64://`` 直接对内容算 sha1（协议端把图转成 base64 时最可靠）；
    - http(s) 去掉 query（临时签名/token 每次都变）、只留路径；
    - 其它（本地文件、协议端给的 md5 名）原样取用。
    """

    raw = str(source or "").strip()
    if not raw:
        return ""
    digest = ""
    if raw.startswith("base64://"):
        payload = raw[len("base64://") :]
        digest = hashlib.sha1(payload.encode("utf-8", "ignore")).hexdigest()
    elif raw.startswith("data:"):
        digest = hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()
    elif raw.startswith(("http://", "https://")):
        parsed = urllib.parse.urlsplit(raw)
        digest = hashlib.sha1(
            f"{parsed.netloc}{parsed.path}".encode("utf-8", "ignore")
        ).hexdigest()
    else:
        digest = hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()
    return f"img:{digest}"


_CAPTION_SCHEMA_VERSION = "verified-caption-v2"
_CAPTION_OUTPUT_RULE = (
    '\n返回 JSON 对象：{"status":"ok|unreadable|no_image","description":"画面描述"}。'
    '只有实际看到了画面才用 ok；没有图片用 no_image；无法读取用 unreadable。'
)
# M2：表情包总开关开着时才追加这一段，让**同一次**看图调用顺带判定"值不值得补附"
# （方案 §3.1 的 ``replenish``）。关着时提示词与从前**逐字节一致**——多出来的字段
# 不会自己冒出来，也就没有"系统不存在"之外的痕迹。
_REPLENISH_OUTPUT_RULE = (
    '再补一个字段 "replenish"（true 或 false）：这张图里有没有**以后还能再用一次**的'
    '表达或反应（表情、梗、值得学着用的说法）。'
    '注意问的不是"它算不算表情包"，而是"以后还用得上用不上"；'
    '私人照片、聊天截图、证件票据这类默认 false。'
)


def _validated_caption(value: str) -> str:
    """兼容旧文本输出，但拒绝缺图报告；图中文字本身不会触发拒绝。"""
    text = str(value or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    if text.startswith("{"):
        # 视觉模型的 JSON 也会被上游折行：同一套修复（裸换行 / 被劈开的键名）
        result, _repaired, _newlines = loads_json_repaired(text)
        if not isinstance(result, dict) or result.get("status") != "ok":
            return ""
        if not isinstance(result.get("description"), str):
            return ""
        text = result["description"].strip()
    body = _strip_image_index(_caption_prefix(text))
    # 只识别开头的缺图自述，避免误伤“截图上写着‘未收到图片’”等画面事实。
    if re.match(
        r"^(?:(?:抱歉|对不起)[，,：:\s]*)?(?:(?:我|模型|系统|目前|当前|这里|这次|您|你)[，,：:\s]*)*"
        r"(?:未收到(?:任何)?(?:图片|图像)|(?:并)?没有(?:收到|看到|提供|上传)(?:任何)?(?:图片|图像)|"
        r"未提供(?:任何)?(?:图片|图像)|(?:图片|图像)(?:未显示|无法显示|未上传|未提供|未收到|不可见)|"
        r"无法(?:查看|读取|识别|看到)(?:这张|该|任何)?(?:图片|图像)|"
        r"(?:I\s+)?(?:cannot|can't|did not|didn't)\s+(?:see|receive|view|access)\s+(?:the\s+|an?\s+|any\s+)?image|"
        r"no\s+image\s+(?:was\s+)?(?:provided|received|attached))",
        body, re.IGNORECASE,
    ):
        return ""
    return " ".join(text.split())[:200] if body else ""


def _caption_replenish(value: str) -> bool:
    """转述输出里「值得补附」的候选标记（方案 §3.1，字段名 ``replenish``）。

    只认 JSON 那一层：非 JSON 的老输出、缓存里翻出来的旧描述、字段缺失或不是布尔
    一律 False。**这不是"再问一次模型"**——它跟画面描述来自同一次看图的返回，
    所以没有额外调用；判错的代价也只是少补一张、或补一张不该补的图。
    """

    text = str(value or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    if not text.startswith("{"):
        return False
    result, _repaired, _newlines = loads_json_repaired(text)  # 视觉模型同样会被折行
    if not isinstance(result, dict) or result.get("status") != "ok":
        return False
    return result.get("replenish") is True


class AstrBotVision:
    """把图片转成一段文字，让不带视觉能力的模型也能"看到"。"""

    def __init__(self, plugin: "VirtualWorldPlugin", provider_id: str = "") -> None:
        self.plugin = plugin
        self.provider_id = provider_id
        self._negative: dict[str, float] = {}
        """失败过的指纹 → 时间：短时内不再重试，但**不**写进持久缓存。"""

        self._inflight: dict[str, asyncio.Future] = {}
        """同一张图正在识别时，其它消息先等它——不然一张图会被认好几遍。"""

        self.hits = 0
        """本次运行命中了多少次缓存（省下的转述调用）。"""

        self.last_error: str = ""
        """最近一次转述失败的原因（写进日志，方便排查"模型看不见图片"）。"""

        self._op_seq = 0
        """图片转述的序号（§4.1 分层观测）：用来拼 ``cap<毫秒>-<序号>`` 这条 op id。"""

        self._replenish: dict[str, bool] = {}
        """看过的图 → 这次转述顺带判定的「值得补附」标记（M2，方案 §3.1）。

        按**传给看图那一步的地址**记（这一层看到的就是它），所以调用方拿自己那份
        地址列表就能对上；缓存命中的旧描述没有这个字段，查不到就是 False。
        """

    @property
    def enabled(self) -> bool:
        return bool(self.provider_id.strip())

    def _meme_enabled(self) -> bool:
        """表情包总开关（M2）：关着时转述配方与从前**逐字节一致**。"""

        try:
            return bool(meme_settings(self.plugin.engine.world).enabled)
        except Exception:
            return False

    def _output_rule(self) -> str:
        """转述的输出规则：总开关开着才要求 ``replenish`` 字段（方案 §3.1）。

        这一段挂在**用户提示**上、不进 :meth:`recipe_key`，所以加它不会让已经
        写进缓存的画面描述失效（``_CAPTION_SCHEMA_VERSION`` 一个字都不动）。
        """

        if self._meme_enabled():
            return _CAPTION_OUTPUT_RULE + _REPLENISH_OUTPUT_RULE
        return _CAPTION_OUTPUT_RULE

    def _system_prompt(self) -> str:
        """当前生效的**看图**提示词：**一律内置默认**。

        用户裁定（m20632 第 3 条）：编辑器里不再提供这三个提示词的编辑框，运行时就
        只用内置默认——配置字段保留但**不读**，这样用户升级版本后表情包识别不会因为
        手上留着旧提示词而失效。
        """

        return CAPTION_SYSTEM_PROMPT

    def _new_op(self) -> str:
        """一次图片转述的 operation id：把同一张图在各阶段的日志串起来（§4.1）。

        排查"她到底看见没看见这张图"要能按一个 id 把**五个阶段**连起来看，而不是
        在几百行日志里靠时间猜。形状 ``cap<毫秒尾数>-<序号>``，肉眼可排序。
        """

        self._op_seq = (self._op_seq + 1) % 100000
        return f"cap{int(time.time() * 1000) % 100000000}-{self._op_seq:05d}"

    def _stage(self, op: str, stage: str, **fields: Any) -> None:
        """结构化阶段日志（debug 级）。

        只出**状态与计数**：参考图数、有效资产数、图片块数、缓存命中、状态词。
        **绝不出**密钥、带鉴权的完整 URL、base64 正文——这些一旦进日志就等于泄露
        （§4.1 的硬要求）。

        ``op`` 留空时用 :attr:`_current_op`：*_describe_batch* / *_prepare_sources*
        这两个内部方法的**签名不许动**——测试会用 ``vision._describe_batch = 假函数``
        这种两个位置参数的形式替换它们，多一个关键字参数就会让假函数收不到调用
        （真机上表现为"这一轮卡死"，2026-10-16 自己踩过一次）。
        """

        key = op or getattr(self, "_current_op", "")
        if not key:
            return
        detail = " ".join(
            f"{name}={value}" for name, value in fields.items() if value not in ("", None)
        )
        self.plugin.logger.debug(
            f"[virtual_world] 图片转述 {key} {stage}{' ' + detail if detail else ''}"
        )

    async def describe(
        self,
        image_sources: list[str],
        *,
        question: str = "",
        quoted: str = "",
        context_lines: list[str] | None = None,
        session_id: str = "",
        flags: list[bool] | None = None,
        scene_hint: str = "",
    ) -> list[str]:
        """把图片逐个转述成文字。失败或未配置时返回空串（调用方自己降级）。

        只做**看图**（多模态，多张图合并成一次，按图片指纹缓存），输出
        `画面描述｜类型｜文字`。「这张图跟正在聊的事有什么关系」不再单独算
        （2026-10-21 删掉：真机上 56% 的结果是「看不出直接关系」，却每批多一次
        2~5 秒的纯文本调用；交给主模型自己判断更准）。

        ``session_id``（B1 收尾）只往下传、不参与看图结果：收图失败要在事件账里
        归到会话上（细节见 :meth:`_media_ids` / ``AstrBotVision._prepare_sources``）。

        ``flags``（M2）：给了就按入参顺序填「值得补附」的候选标记（方案 §3.1）——
        与画面描述同一次调用产出，不额外多花一次模型调用。

        ``scene_hint``（2026-10-29）：**唯一允许塞给看图模型的额外信息**——只放
        「这几张里哪些是平台标记的表情包」这种**来自平台的事实**，不放聊天内容
        （放话题会让弱模型照着话题脑补画面）。
        """

        # question/quoted/context_lines 仍然收下（调用方接口不变），但不再参与看图：
        # 把"最近群里在聊什么"塞给看图模型，弱一点的模型会照着话题脑补画面。
        _ = (question, quoted, context_lines)
        # §4.1 分层观测：这一条 op id 贯穿"发现引用 → 有效资产 → 组装图片块 → 请求接受
        # → 获得有效描述"五段，排查时按它 grep 一次就能定位断在哪一段。
        op = self._new_op()
        self._current_op = op
        self._stage(
            op,
            "发现引用",
            refs=len(image_sources),
            provider=str(self.provider_id or "(会话默认)"),
            enabled=bool(self.enabled),
        )
        # **看图那一步不带话题上下文**：把"最近群里在聊什么"塞给它，弱一点的模型
        # 会照着话题脑补画面（实测：一张"口蘑"表情包被描述成"群聊截图、两个人在
        # 争论蘑菇是不是植物"）。
        looks = await self._look_many(
            image_sources,
            str(scene_hint or ""),
            session_id=session_id,
            flags=flags,
            op=op,
        )
        described = len([item for item in looks if item])
        if described:
            self._stage(op, "获得有效描述", 描述=described, 参考图=len(looks))
        else:
            self._stage(
                op,
                "没有可用描述",
                参考图=len(looks),
                原因=str(self.last_error or "模型没给出可用画面描述")[:80],
            )
        return [" ".join(str(look or "").split()) for look in looks]

    async def _look_many(
        self,
        image_sources: list[str],
        scene: str,
        *,
        key_extra: str = "",
        session_id: str = "",
        flags: list[bool] | None = None,
        op: str = "",
    ) -> list[str]:
        """看图：命中的走缓存，未命中的合并成一次调用（失败退回逐张）。

        ``key_extra`` 非空 = 这次看图是**工具专用提问**：结果单独存一格缓存，
        不覆盖通用画面描述（见 :meth:`_look_key`）。

        ``session_id``（B1 收尾）只递给 :meth:`_prepare_sources`——合并调用是跨会话
        共用的（缓存键只认图片内容），但"这张图没缓存上"要记得住是哪个会话。

        ``flags``（M2）：给了就按**入参顺序**填「值得补附」的候选标记（方案 §3.1）。
        缓存命中的旧描述没有这个字段，算 False——除非真的再花钱看一遍，否则无从得知。
        """

        self._current_op = op or getattr(self, "_current_op", "")
        # 用户 2026-10-23（问题3）：**每次尝试都要重置** last_error。以前它只在
        # __init__ 里清一次，失败原因会一直粘着——下一轮明明看成了，报出来的还是
        # 上一轮那句"图片未能取得有效本地资产"，排查时无从判断。
        self.last_error = ""
        image_sources = await self._prepare_sources(image_sources, session_id=session_id)
        results: list[str] = ["" for _ in image_sources]
        if flags is not None:
            flags[:] = [False for _ in image_sources]
        pending: list[int] = []
        cached_hits = 0
        for index, source in enumerate(image_sources):
            if not source:
                continue
            cached = await self._cached_look(source, key_extra)
            if cached:
                results[index] = cached
                cached_hits += 1
                continue
            failed_at = float(self._negative.get(self._look_key(source, key_extra)) or 0.0)
            if failed_at and time.time() - failed_at < 60:
                continue
            pending.append(index)
        self._stage(
            op,
            "缓存与待看",
            图片块=len([item for item in image_sources if item]),
            缓存命中=cached_hits,
            待看=len(pending),
        )
        cap = 0
        try:
            cap = int(
                getattr(self.engine.world.media, "caption_max_per_round", 0) or 0
            )
        except Exception:  # noqa: BLE001
            cap = 0
        if cap > 0 and len(pending) > cap:
            # 一轮十张全转述既慢又贵：只把最近这几张看清楚，其余的留编号给下一轮。
            self._stage(op, "超出本轮转述上限", 待看=len(pending), 上限=cap)
            pending = pending[:cap]
        if not pending:
            return results
        if not self.enabled:
            self._stage(op, "未启用看图模型", 待看=len(pending))
            return results
        if len(pending) == 1:
            index = pending[0]
            results[index] = await self._describe_cached(
                image_sources[index], scene, key_extra
            )
            if flags is not None:
                flags[index] = bool(self._replenish.get(image_sources[index]))
            self._stage(op, "单图请求完成", 成功=bool(results[index]))
            return results
        # 多张一起看：一次多模态调用。也走同一份 inflight 注册——
        # 两轮同时要看同样几张图时只调一次模型，后来者等前一轮把描述写进缓存
        for _attempt in range(2):
            batch_key = "batch|" + "|".join(
                self._look_key(image_sources[index], key_extra) for index in pending
            )
            running = self._inflight.get(batch_key)
            if running is None:
                break
            try:
                await asyncio.shield(running)
            except Exception:
                pass
            for index in list(pending):
                cached = await self._cached_look(image_sources[index], key_extra)
                if cached:
                    results[index] = cached
                    pending.remove(index)
            if not pending:
                return results
        sources = [image_sources[index] for index in pending]
        loop = asyncio.get_running_loop()
        ready: asyncio.Future = loop.create_future()
        self._inflight[batch_key] = ready
        try:
            self._stage(op, "组装图片块", 图片块=len(sources), 一次调用="是")
            merged = await self._describe_batch(sources, scene)
            fell_back = 0
            for slot, index in enumerate(pending):
                caption = _validated_caption(merged[slot]) if slot < len(merged) else ""
                if not caption:
                    # 合并解析失败：这张退回逐张调用，稳妥优先
                    fell_back += 1
                    caption = await self._describe_cached(
                        image_sources[index], scene, key_extra
                    )
                else:
                    await self._store_look(image_sources[index], caption, key_extra)
                results[index] = caption
                if flags is not None:
                    flags[index] = bool(self._replenish.get(image_sources[index]))
            self._stage(
                op,
                "多图请求完成",
                成功=len([item for index, item in enumerate(results) if item and index in pending]),
                退回逐张=fell_back,
            )
        finally:
            # 无论如何都要唤醒等同一批的人，不能留一个永远不完成的 Future
            self._inflight.pop(batch_key, None)
            if not ready.done():
                ready.set_result("")
        return results

    async def _prepare_sources(
        self, sources: list[str], *, session_id: str = ""
    ) -> list[str]:
        """复用现有有界下载及资产校验；原引用留在调用方用于回挂。

        ``session_id``（B1 收尾）交给 ``cache_media_list``：这一批里没缓存上的图要在
        事件账里记下**是哪个会话**收图失败——不给会话的失败行归不了档。
        """
        engine = self.plugin.engine
        # 用户 2026-10-23（问题3）：每次尝试都从干净状态开始，上一轮那句
        # "图片没读成：…"不能糊到这一轮的结果上。
        self.last_error = ""
        refs = len([item for item in sources if item])
        if not callable(getattr(engine, "cache_media_list", None)):
            # 走不到资产库也要说一声：不然"有效地资产"这一段在日志里凭空消失，
            # 排查时会误以为图根本没进来
            self._stage("", "有效本地资产", 参考图=refs, 说明="宿主没有资产库，直接用原引用")
            return list(sources)  # 兼容精简宿主/测试桩
        if not engine.media_settings()["enabled"]:
            self._stage("", "有效本地资产", 参考图=refs, 说明="资产库关着，直接用原引用")
            return list(sources)
        resolved = ["" for _ in sources]
        # 用户 2026-10-23（问题3）：每一张没读成的图都要说清**是哪张、为什么**
        # （文件不存在 / 超过 10MB / 不是图片 / download_failed）。以前所有原因都被
        # 收成一句"图片未能取得有效本地资产"，主因（临时文件被清理、超上限）在日志里
        # 完全看不出来。
        problems: dict[int, str] = {}
        store = engine.media_store()
        manifest = store.manifest()
        # 清单加载顺序不代表使用顺序；同来源多份内容优先最近使用且文件有效的资产。
        from ..core.media_store import source_key
        wanted = {source_key(source): source for source in sources}
        by_source: dict[str, str] = {}
        for media_id, asset in sorted(
            manifest.items(),
            key=lambda item: (float(item[1].get("last_used_at") or 0), float(item[1].get("created_at") or 0)),
            reverse=True,
        ):
            relevant = [wanted[key] for source in asset.get("sources", [])
                        if (key := source_key(source)) in wanted and wanted[key] not in by_source]
            if relevant and engine.media_file_source(media_id):
                for source in relevant:
                    by_source[source] = media_id
        for index, source in enumerate(sources):
            media_id = by_source.get(source, "")
            local = engine.media_file_source(media_id) if media_id else ""
            if local:
                resolved[index] = local
        # 新一轮先有界刷新来源；同地址换内容取得新的内容身份，过期来源退回已有资产。
        refresh = [index for index, source in enumerate(sources) if source]
        ids = await engine.cache_media_list(
            [sources[index] for index in refresh], session_id=session_id
        )
        settings = engine.media_settings()
        limit = int(settings.get("max_file_bytes") or 0)
        for index, media_id in zip(refresh, ids):
            if media_id:
                resolved[index] = engine.media_file_source(media_id)
            elif not sources[index].lower().startswith(("http://", "https://")):
                # 收不进资产库，但**本地文件还在**时别直接丢掉：协议端给的临时图
                # （``data/temp/media_image_….png``）经常在收图失败后仍然读得到，
                # 而这里一丢，识图就必然回「图片未能取得有效本地资产」（用户 m28627）。
                # 读字节与格式判定交给下面的快照那一段，读不到自然还是空。
                readable = _readable_local_file(sources[index], limit)
                resolved[index] = sources[index] if readable else ""
                if not readable:
                    problems[index] = _local_file_problem(sources[index], limit)
        # 拍成稳定字节快照，避免资产 GC/文件替换发生在组装输入与宿主读图之间。
        from ..core.media_store import is_image_mime, sniff_mime
        for index, local in enumerate(resolved):
            if not local:
                problems.setdefault(index, "download_failed（没下载到本地有效文件）")
                continue
            try:
                payload = Path(local).read_bytes()
            except OSError:
                resolved[index] = ""
                problems[index] = "file_missing（文件读不出来，可能已被清理）"
                continue
            if not payload:
                resolved[index] = ""
                problems[index] = "empty_file（0 字节）"
                continue
            if limit > 0 and len(payload) > limit:
                resolved[index] = ""
                problems[index] = f"too_large（{len(payload)} 字节 > 上限 {limit} 字节）"
                continue
            if not is_image_mime(sniff_mime(payload)):
                resolved[index] = ""
                problems[index] = "not_image（文件头不是图片）"
                continue
            resolved[index] = "base64://" + base64.b64encode(payload).decode("ascii")
        detail = "；".join(
            f"图{index + 1} {reason}" for index, reason in sorted(problems.items())
        )
        if detail:
            # 用户 2026-10-23（问题3）：可诊断的字符串——哪张图、什么原因；同时写事件账
            self.last_error = f"图片没读成：{detail}"
            await self._note_media_problems(session_id, problems, detail)
        # 「下载成功 / 有效资产」这一段：只报计数，**不报地址**（地址可能带鉴权串）
        self._stage(
            "",
            "有效本地资产",
            参考图=refs,
            可用=len([item for item in resolved if item]),
            没读成=len(problems),
            原因=detail,
        )
        return resolved

    async def _note_media_problems(
        self, session_id: str, problems: dict[int, str], detail: str
    ) -> None:
        """把「哪张图没读成、为什么」写进事件账（用户 2026-10-23，问题3）。"""

        engine = getattr(self.plugin, "engine", None)
        target = str(session_id or "").strip()
        if engine is None or not target:
            return
        try:
            await engine.note_vision(
                target,
                ok=False,
                images=len(problems),
                detail=f"图片没读成：{detail}",
            )
        except Exception as exc:  # noqa: BLE001 - 记账失败不影响这一轮看图
            self.plugin.logger.debug(f"[virtual_world] 图片失败明细写事件账失败：{exc}")

    async def describe_to_text(
        self, image_sources: list[str], prompt: str = "", *, session_id: str = ""
    ) -> str:
        """给引擎用的看图入口（天气工具返回的图要读出来）：带缓存、多图合并成一次调用。

        ``session_id``（B1 收尾，可选、位置参数不变）：只往下传给收图那一步，
        让"这张工具返回的图没缓存上"能归到发起这次工具的会话上。
        """

        sources = [str(item) for item in (image_sources or []) if str(item).strip()]
        if not sources or not self.enabled:
            return ""
        question = str(prompt or "").strip()
        # 工具提问单独一格缓存：它的"与这个问题的关系"不是通用画面描述
        key_extra = hashlib.sha1(question.encode("utf-8", "ignore")).hexdigest()[:12] if question else ""
        looks = await self._look_many(
            sources, question, key_extra=key_extra, session_id=session_id
        )
        return "\n".join(text for text in looks if text).strip()

    async def summarize_forward(self, digest: str, images: list[str], *, fingerprint: str) -> str:
        """把一段合并转发压成摘要（含里面的图）：带缓存，失败返回空串。

        调用方拿到空串时保持原来的做法（只在聊天记录里落一句"这是转发"）。
        """

        body = " ".join(str(digest or "").split())
        if not body or not self.enabled:
            return ""
        cached = await self._cached_forward(fingerprint)
        if cached:
            return cached
        refs = [
            str(item).strip()
            for item in list(images or [])[:MAX_FORWARD_IMAGES]
            if str(item).strip()
        ]
        try:
            response = await self.plugin.context.llm_generate(
                chat_provider_id=self.provider_id,
                system_prompt=self._forward_prompt(),
                prompt=f"这段转发的内容：\n{body}",
                image_urls=refs or None,
            )
        except Exception as exc:
            self.plugin.logger.debug(f"[virtual_world] 转发摘要失败：{exc}")
            self.last_error = f"{type(exc).__name__}: {exc}"
            return ""
        text = str(getattr(response, "completion_text", "") or "").strip()
        if not text:
            self.last_error = "摘要模型没有返回文字"
            return ""
        summary = _clean_forward_summary(text, self._forward_max_chars())
        if not summary:
            return ""
        await self._store_forward(fingerprint, summary)
        return summary

    def _forward_prompt(self) -> str:
        """当前生效的转发摘要提示词：**一律内置默认**（同 :meth:`_system_prompt`）。"""

        return DEFAULT_FORWARD_PROMPT

    def _forward_max_chars(self) -> int:
        try:
            limit = int(self.plugin.engine.world.vision.forward_max_chars or 0)
        except Exception:
            limit = 0
        return max(80, limit or 300)

    async def _cached_forward(self, fingerprint: str) -> str:
        cache = self._cache_config()
        if not fingerprint or not bool(cache.get("enabled")):
            return ""
        entry = await self._cache_get_forward(fingerprint, float(cache.get("max_age") or 0))
        if entry is None:
            return ""
        self.hits += 1
        try:
            await self.plugin.db.call("touch_forward_summary", fingerprint=fingerprint)
        except Exception:
            pass
        return str(entry.get("summary") or "")

    async def _store_forward(self, fingerprint: str, summary: str) -> None:
        if not fingerprint or not summary:
            return
        cache = self._cache_config()
        try:
            await self.plugin.db.call(
                "put_forward_summary",
                fingerprint=fingerprint,
                summary=summary,
                model=self.provider_id,
            )
            await self.plugin.db.call(
                "trim_forward_cache",
                keep=int(cache.get("max") or 500),
                max_age_seconds=float(cache.get("max_age") or 0),
            )
        except Exception as exc:
            self.plugin.logger.debug(f"[virtual_world] 写转发缓存失败：{exc}")

    async def _cache_get_forward(
        self, fingerprint: str, max_age: float
    ) -> dict[str, Any] | None:
        try:
            return await self.plugin.db.call(
                "get_forward_summary", fingerprint=fingerprint, max_age_seconds=max_age
            )
        except Exception:
            return None

    def recipe_key(self) -> str:
        """当前这套"看图配方"的版本号：模型 + 系统提示词。

        引擎那边的"这张已经转述过"是**按引用/版本**记的（阶段B2）：配方换了，
        旧描述就该重做一遍，而不是因为"同一个地址见过"就永远不再看。
        """

        prompt = self._system_prompt()
        return hashlib.sha1(
            f"{_CAPTION_SCHEMA_VERSION}|{self.provider_id}|{self._model_identity()}|{prompt}".encode("utf-8", "ignore")
        ).hexdigest()[:12]

    def _model_identity(self) -> str:
        try:
            provider = self.plugin.context.get_provider_by_id(self.provider_id)
            return str(provider.get_model() or "")
        except Exception:
            return ""

    def _look_key(self, source: str, key_extra: str = "") -> str:
        """看图缓存的 key：图片指纹 + 模型 + 提示词版本（+ 工具提问的作用域）。

        图片是内容，"模型 + 提示词"是生产这段描述的配方：换了看图模型、改了提示词，
        旧描述就不该接着用（资产本身留着，见 core/media_store.py 里的 ``caption_key``）。
        ``key_extra`` 给**工具专用提问**用：它写的"和这个问题的关系"不是通用画面描述，
        不能覆盖通用那一格（这正是以前"天气工具问过之后，聊天里那张图只剩天气答话"
        的原因）。
        """

        fingerprint = _image_fingerprint(source)
        try:
            if not source.startswith(("base64://", "data:", "http://", "https://")):
                path = Path(source)
                if path.is_file():
                    fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
        except (OSError, ValueError):
            pass
        if not fingerprint:
            return ""
        return f"{fingerprint}|v:{self.recipe_key()}" + (
            f"|q:{key_extra}" if key_extra else ""
        )

    async def _cached_look(self, source: str, key_extra: str = "") -> str:
        """命中缓存就返回"看图结果"（不含关系）。"""

        fingerprint = self._look_key(source, key_extra)
        cache = self._cache_config()
        if not fingerprint or not bool(cache.get("enabled")):
            return ""
        entry = await self._cache_get(fingerprint, float(cache.get("max_age") or 0))
        if entry is None:
            return ""
        caption = str(entry.get("caption") or "")
        prefix = str(entry.get("prefix") or "")
        if "与话题的关系" in caption:
            caption = prefix or _caption_prefix(caption)
        caption = _validated_caption(caption)
        if not caption:
            return ""
        self.hits += 1
        await self._cache_touch(fingerprint)
        return caption

    async def _store_look(self, source: str, caption: str, key_extra: str = "") -> None:
        caption = _validated_caption(caption)
        fingerprint = self._look_key(source, key_extra)
        cache = self._cache_config()
        if not fingerprint or not bool(cache.get("enabled")) or not caption:
            return
        await self._cache_put(fingerprint, caption=caption, prefix=caption)

    async def _describe_batch(self, sources: list[str], scene: str) -> list[str]:
        """一次看多张图：要求逐行输出，解析不出来返回空列表。"""

        if len(sources) < 2:
            return []
        prompt = (scene + "\n\n" if scene else "") + _MULTI_IMAGE_RULE.format(
            count=len(sources)
        ).strip() + self._output_rule() + "每行编号后放该图的 JSON 对象。"
        try:
            response = await self.plugin.context.llm_generate(
                chat_provider_id=self.provider_id,
                system_prompt=self._system_prompt(),
                prompt=prompt,
                image_urls=list(sources),
            )
        except Exception as exc:
            self.plugin.logger.debug(f"[virtual_world] 多图转述失败：{exc}")
            self._stage("", "请求失败", 图片块=len(sources), 原因=f"{type(exc).__name__}")
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []
        text = str(getattr(response, "completion_text", "") or "").strip()
        self._stage("", "请求接受", 图片块=len(sources), 回复字数=len(text))
        if not text:
            self.last_error = "转述模型没有返回文字（可能不支持图片输入）"
            return []
        parts = _split_multi_caption(text, len(sources))
        validated = [_validated_caption(part) for part in parts]
        # 一次多图调用里每张图的「值得补附」标记：按位置对回各自的地址
        for slot, part in enumerate(parts):
            if slot < len(sources):
                self._replenish[sources[slot]] = _caption_replenish(part)
        if parts and not all(validated):
            self.last_error = "转述模型报告缺图或无法读取图片"
        return validated

    async def _describe_cached(self, source: str, scene: str, key_extra: str = "") -> str:
        """看单张图（缓存由调用方先查过）：带并发去重、失败不落盘。"""

        if not source:
            return ""
        fingerprint = self._look_key(source, key_extra)
        if not self.enabled:
            return ""
        # 同一张图正在识别：等它，别再调一次模型
        pending = self._inflight.get(fingerprint) if fingerprint else None
        if pending is not None:
            try:
                return str(await asyncio.shield(pending))
            except Exception:
                return ""
        failed_at = float(self._negative.get(fingerprint) or 0.0)
        if failed_at and time.time() - failed_at < 60:
            return ""
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        if fingerprint:
            self._inflight[fingerprint] = future
        caption = ""
        try:
            caption = _validated_caption(await self._describe_one(source, scene))
        except asyncio.CancelledError:
            # 等这张图的人不能一直被挂着：谁在看的那一轮被取消，等待者也一起结束
            if not future.done():
                future.cancel()
            raise
        except Exception as exc:
            # 转述本身炸了也要给等待者一个着落，不能留一个永远不完成的 Future
            self.last_error = f"{type(exc).__name__}: {exc}"
            caption = ""
        finally:
            if fingerprint:
                self._inflight.pop(fingerprint, None)
        try:
            if not caption:
                # 失败不写持久缓存：偶发超时不该被永久记成"看不出"
                if fingerprint:
                    self._negative[fingerprint] = time.time()
                return ""
            await self._store_look(source, caption, key_extra)
            return caption
        finally:
            if not future.done():
                future.set_result(caption)

    def _cache_config(self) -> dict[str, Any]:
        try:
            vision = self.plugin.engine.world.vision
            days = max(0, int(getattr(vision, "cache_days", 30) or 0))
            return {
                "enabled": bool(getattr(vision, "cache_enabled", True)),
                "max": max(1, int(getattr(vision, "cache_max", 500) or 500)),
                "max_age": days * 86400 if days else 0,
            }
        except Exception:
            return {"enabled": True, "max": 500, "max_age": 30 * 86400}

    async def _cache_get(self, fingerprint: str, max_age: float) -> dict[str, Any] | None:
        try:
            return await self.plugin.db.call(
                "get_image_caption", fingerprint=fingerprint, max_age_seconds=max_age
            )
        except Exception:
            return None

    async def _cache_touch(self, fingerprint: str) -> None:
        try:
            await self.plugin.db.call("touch_image_caption", fingerprint=fingerprint)
        except Exception:
            pass

    async def _cache_put(self, fingerprint: str, *, caption: str, prefix: str) -> None:
        cache = self._cache_config()
        try:
            await self.plugin.db.call(
                "put_image_caption",
                fingerprint=fingerprint,
                caption=caption,
                prefix=prefix,
                model=self.provider_id,
            )
            await self.plugin.db.call(
                "trim_image_cache",
                keep=int(cache.get("max") or 500),
                max_age_seconds=float(cache.get("max_age") or 0),
            )
        except Exception as exc:
            self.plugin.logger.debug(f"[virtual_world] 写图片缓存失败：{exc}")

    @staticmethod
    def _scene_text(
        *,
        question: str = "",
        quoted: str = "",
        context_lines: list[str] | None = None,
    ) -> str:
        parts: list[str] = []
        if question:
            parts.append(f"这条消息里说的话：{question}")
        if quoted:
            parts.append(f"引用的消息：{quoted}")
        lines = [str(item).strip() for item in (context_lines or []) if str(item).strip()]
        if lines:
            parts.append("最近群里在聊：\n" + "\n".join(lines[-6:]))
        return "\n".join(parts)

    async def _describe_one(self, source: str, scene: str) -> str:
        try:
            response = await self.plugin.context.llm_generate(
                chat_provider_id=self.provider_id,
                system_prompt=self._system_prompt(),
                prompt=(scene + "\n\n" if scene else "") + "请描述这张图片。" + self._output_rule(),
                image_urls=[source],
            )
        except Exception as exc:
            self.plugin.logger.debug(f"[virtual_world] 图片转述失败：{exc}")
            self.last_error = f"{type(exc).__name__}: {exc}"
            return ""
        text = str(getattr(response, "completion_text", "") or "").strip()
        if not text:
            self.last_error = "转述模型没有返回文字（可能不支持图片输入）"
        # 「值得补附」的候选标记要趁 JSON 还在的时候取（校验那一步只留画面描述）
        self._replenish[source] = _caption_replenish(text)
        caption = _validated_caption(text)
        if text and not caption:
            self.last_error = "转述模型报告缺图或无法读取图片"
        return caption

    async def describe_meme_fields(self, source: str) -> dict[str, str]:
        """表情包收藏专用的"三栏"看图：是什么 / 什么时候用 / 什么时候不用。

        不走 :meth:`_describe_cached`：那条管道会把结果压成**单行 200 字**的画面描述
        （:func:`_validated_caption`），三栏到那儿就被揉成一团了；而且它的提示词是
        给聊天转述用的，只看画面、不问用途（用户 m18616：补描述只写了含义，
        「什么时候用」「什么时候不用」全是空的）。

        失败或没认出来就回空字典，调用方按"没补成"处理。
        """

        if not source:
            return {}
        text = ""
        try:
            response = await self.plugin.context.llm_generate(
                chat_provider_id=self.provider_id,
                # 必须换掉聊天转述的那份 system（用户 m18938）：它把输出格式钉成
                # 「画面描述｜类型｜文字」，而「类型」就是「表情包 / 梗图」，
                # 于是模型照 system 走，三栏 JSON 根本没有机会出现。
                system_prompt=MEME_DESCRIBE_SYSTEM,
                prompt=MEME_DESCRIBE_SCENE + _MEME_DESCRIBE_RULE,
                image_urls=[source],
            )
        except Exception as exc:  # noqa: BLE001
            self.plugin.logger.debug(f"[virtual_world] 表情包看图失败：{exc}")
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {}
        text = str(getattr(response, "completion_text", "") or "").strip()
        if not text:
            self.last_error = "转述模型没有返回文字（可能不支持图片输入）"
            return {}
        fields = _meme_describe_fields(text)
        if not fields:
            self.last_error = "转述模型报告缺图或无法读取图片"
        return fields


MEME_DESCRIBE_SCENE = (
    "这张图是表情包收藏里的一张，主人以后要靠「含义 / 什么时候用 / 什么时候不用」"
    "这三栏检索和挑图。看图，按下面三件事写，**别写用法以外的客套**：\n"
    "- 含义：画面里有什么（谁、什么动作、什么表情），图上的字照抄；"
    "别写「表情包」「梗图」这种对每张图都成立的标签。\n"
    "- 什么时候用：什么样的时刻会想发这一张（回应什么、表达什么情绪）。\n"
    "- 什么时候不用：什么场合 / 什么事情发它不合适。\n"
    "写具体、短，别复述文件名，别编图上看不到的东西。"
)
_MEME_DESCRIBE_RULE = (
    '\n返回 JSON 对象：{"status":"ok|unreadable|no_image",'
    '"meaning":"含义，40 字内",'
    '"use_when":"什么时候用，25 字内",'
    '"avoid_when":"什么时候不用，25 字内"}。'
    "只有实际看到了画面才用 ok；没有图片用 no_image；无法读取用 unreadable。"
)


MEME_DESCRIBE_SYSTEM = (
    "你是表情包收藏的看图助手。只做一件事：看清这张图，给出三栏短文字，"
    "让主人以后能按这三栏把它找出来。\n"
    "只输出一个 JSON 对象，不要输出任何别的字，不要分栏排版，"
    "不要写「画面描述｜类型｜文字」这种转述格式。\n"
    "不要写「表情包」「梗图」「截图」「照片」这类对整张图下分类的词——"
    "这里每一条都是表情包，标了等于没标。\n"
    "别编图上看不到的东西；看不清就写看不清。"
)


def _meme_meaning_from_line(text: str) -> str:
    """把「画面｜类型｜文字」这种转述行收拾成一句人话。

    用户 m18938 报"还是会有表情包梗图这种标识"：旧的转述提示词要求
    ``画面描述｜类型｜文字``，模型照做，整行被当 `meaning` 存下来。这里按竖线切开，
    把"类型"那一段（表情包/梗图/截图/照片/其它/无）和"文字："前缀的段扔掉，
    剩下的拼回一句。
    """

    flat = " ".join(str(text or "").split())
    if not flat:
        return ""
    parts = [part.strip() for part in re.split(r"[|｜]", flat) if part.strip()]
    kept: list[str] = []
    for part in parts:
        bare = part.strip(" ：:，,。")
        if _MEME_TYPE_TAGS.match(bare):
            continue
        if re.match(r"^(文字|类型|画面描述)\s*[：:]", part):
            body = re.sub(r"^(文字|类型|画面描述)\s*[：:]\s*", "", part).strip()
            if body and not _MEME_TYPE_TAGS.match(body.strip(" ：:，,。")):
                kept.append(body)
            continue
        kept.append(part)
    line = "，".join(kept) if kept else flat
    return line[:120]


_MEME_TYPE_TAGS = re.compile(
    r"^(表情包|梗图|表情包\s*/\s*梗图|截图|照片|其它|其他|无|疑似梗图.*)$"
)

# 补描述时往回翻的速度（用户 m19069：以前只读最近 200 条，超过 200 张的老收藏补不到）。
# 一页 200 条、最多翻 10 页（2000 条）；凑够这一批要的量就提前停。
MEME_DESCRIBE_SCAN_PAGE = 200
MEME_DESCRIBE_SCAN_CAP = 2000

# 「全部导出」回溯上限：再多也只是内存里攒一堆图片字节，没有意义。
MEME_EXPORT_SCAN_CAP = 5000


def _meme_describe_fields(value: Any) -> dict[str, str]:
    """把一次"三栏看图"的返回拆成 ``{"meaning","use_when","avoid_when"}``。

    认 JSON；模型退化成一整句话时，用 :func:`_meme_meaning_from_line` 收拾成一句
    ``meaning``（宁可少写两栏，也别把描述丢掉——旧口径的缓存里就是这种纯文本）。
    ``status`` 不是 ok 一律算失败。
    """

    text = str(value or "").strip()
    if not text:
        return {}
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    payload: Any = None
    if text.startswith("{"):
        payload, _repaired, _newlines = loads_json_repaired(text)
    if not isinstance(payload, dict):
        flat = _meme_meaning_from_line(text)
        return {"meaning": flat} if flat else {}
    if str(payload.get("status") or "ok").strip().lower() != "ok":
        return {}
    fields: dict[str, str] = {}
    for key, limit in (("meaning", 120), ("use_when", 60), ("avoid_when", 60)):
        raw = payload.get(key)
        cleaned = " ".join(str(raw or "").split())
        if cleaned:
            fields[key] = cleaned[:limit]
    if fields.get("meaning"):
        fields["meaning"] = _meme_meaning_from_line(fields["meaning"]) or fields["meaning"]
    return fields


def _meme_meaning_missing(value: Any) -> bool:
    """这一条是不是"还没有一句人话描述"。

    只认 ``meaning``。占位文案也算空——历史上有过把文件名 / 「（还没有描述）」写进
    ``meaning`` 的版本，那些条目在页面上看起来"有描述"，实际检索不到，也永远进不了
    补描述的名单（用户 m18371 就卡在这里）。
    """

    text = " ".join(str(value or "").split())
    if not text:
        return True
    if text in _MEME_MEANING_PLACEHOLDERS:
        return True
    # 「…｜表情包｜梗图｜收到」这种转述行也算没写好（用户 m18938）：类型标签是零信息，
    # 拿它当"含义"看着有字，检索和挑图都用不上。
    if re.search(r"[|｜]", text):
        return True
    return bool(_MEME_TYPE_TAGS.match(text.strip(" ：:，,。")))


_MEME_MEANING_PLACEHOLDERS = {
    "（还没有描述）",
    "(还没有描述)",
    "还没有描述",
    "暂无",
    "无",
    "—",
    "-",
}


def _meme_usage_missing(view: Any) -> bool:
    """这一条还缺"含义"或"什么时候用/不用"。

    老版本只写了 ``meaning``（图上有什么），另外两栏一直是空的——按旧口径它们算
    "写好了"，于是永远进不了补描述的名单（用户 m18616 截图里那条就是这样）。
    现在三栏**任一为空都算缺**（用户 m18938：“有的写了什么时候用什么时候不用 有的就没有”），
    这样只写了一半的老条目也会被补齐；代价是模型确实想不出某栏时，那一条会一直留在
    名单里——补描述是手动点的，不会自己跑。
    """

    if _meme_meaning_missing((view or {}).get("meaning")):
        return True
    for key in ("use_when", "avoid_when"):
        if not " ".join(str((view or {}).get(key) or "").split()):
            return True
    return False


def _meme_describe_targets(
    views: Any, *, ids: Any = (), force: bool = False
) -> list[dict[str, str]]:
    """挑出"还没有一句人话描述"的收藏（给了 ``ids`` 就只看这几条）。

    只认 ``meaning``：上传接口只写文件名，``use_when``/``avoid_when`` 也是空的，
    但检索与索引文本都以 ``meaning`` 为主（见 ``core/meme_store.py`` 的
    ``_match_row`` 与 ``core/engine.py`` 的索引配方），补这一格收益最大。
    已经软删的跳过。

    ``force=True`` 时不看有没有描述——选中某几张想"重写"就走这条。
    """

    wanted = {str(item).strip() for item in (ids or ()) if str(item or "").strip()}
    picks: list[dict[str, str]] = []
    for view in views or ():
        if not isinstance(view, dict):
            continue
        entry_id = str(view.get("entry_id") or "").strip()
        if not entry_id:
            continue
        if wanted and entry_id not in wanted:
            continue
        if str(view.get("status") or "") == "deleted":
            continue
        if not force and not _meme_usage_missing(view):
            continue
        picks.append(
            {
                "id": entry_id,
                "name": str(view.get("name") or ""),
                "media_id": str(view.get("media_id") or ""),
            }
        )
    return picks


async def _caption_result_images(
    plugin: "VirtualWorldPlugin",
    images: list[str],
    *,
    scene: str = "",
    session_id: str = "",
) -> tuple[list[str], list[str]]:
    """工具 / 指令返回的图片：配了转述模型就先转述，没配就原样带回去。

    返回 ``(转述后的描述, 还需要交给多模态模型的图片)``——转述成功就不必再传图片，
    失败或没配转述模型时把地址原样交上去，由 ``llm_generate`` 那条路处理。

    ``session_id``（B1 收尾）：调用方（指令 / 工具执行器）手里就有会话，传给
    ``describe`` 让收图失败能归到发起这次工具调用的会话上。
    """

    if not images:
        return [], []
    limit = 3
    try:
        limit = max(1, int(plugin.engine.world.context.image_max))
    except Exception:
        pass
    picked = images[:limit]
    vision = getattr(plugin, "vision", None)
    if vision is None or not vision.enabled:
        return [], picked
    try:
        captions = await vision.describe(picked, question=scene, session_id=session_id)
    except Exception as exc:
        plugin.logger.debug(f"[virtual_world] 返回内容里的图片转述失败：{exc}")
        captions = []
    described = [
        f"图片{index + 1}：{caption}"
        for index, caption in enumerate(captions or [])
        if caption
    ]
    if not described:
        return [], picked
    return described, []
