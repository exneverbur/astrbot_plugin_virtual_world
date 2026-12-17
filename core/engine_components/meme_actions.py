"""表情包动作：收藏、候选查找、续接与索引维护。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Mapping
from ..json_actions import PlannedAction
from ..models import NodeDef, ToolResult, ToolStatus
from ..meme_settings import GATE_OK
from ..meme_store import (
    CANDIDATE_REF_PREFIX,
    COLLECT_ACTION_ID,
    DAY_SECONDS,
    MEME_ACTION_IDS,
    SEARCH_ACTION_ID,
    SEARCH_BUDGET_EXHAUSTED,
    SEND_ACTION_ID,
    MemeStore,
    asset_facts,
    format_image_ref,
    label_candidates,
    parse_image_ref,
    search_receipt,
)
from .. import meme_scale
from ..state import WorldState
from ._base import (
    TickOutcome,
    _SEMANTIC_DEFAULT_REQUEST_TIMEOUT_SECONDS,
    _SEMANTIC_QUERY_MIN_BUDGET_SECONDS,
    _meme_intent_flag,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def _meme_action_ids(self: ActionAgentSubsystem, blocked: set[str] | None = None) -> set[str]:
    """``collect_meme`` / ``find_meme`` / ``send_meme`` 不在世界动作表里
    （老配置里永远不会有它们），所以由引擎按**总开关**自己收口——开着才认这三个
    动作，关着一律当不存在（方案 §2.1：关掉时提示词与解析都要与"系统不存在"
    逐字节一致）。

    这里只管"总开关 + 这一轮要挡掉的"，**不**看用量配额：配额用尽的动作也要能
    解析进来，好让 :meth:`_run_send_meme` / :meth:`_run_find_meme` 回一句
    "这一轮/这一小时到上限了"——静默丢掉动作等于骗她（§6 的分态回执）。
    提示词里列不列，是 :meth:`_meme_prompt_action_ids` 的事。
    """

    wanted = {item for item in MEME_ACTION_IDS if item not in (blocked or set())}
    if not wanted:
        return set()
    try:
        if not self.meme_store().settings.enabled:
            return set()
    except Exception as exc:
        self._log("debug", f"表情包配置读取失败，按关闭处理：{exc}")
        return set()
    # 用户 2026-10-24：收图有独立总开关（world.meme_collect.enabled）。关掉时
    # **即时收藏这一条路也一起消失**（提示词里连 collect_meme 的动作行都不出现），
    # 但已收藏的 meme 照常可发可搜——所以只摘 COLLECT，不动另外三个。
    if COLLECT_ACTION_ID in wanted:
        try:
            collect_off = not self.meme_collect_settings().active
        except Exception:  # pragma: no cover - 坏配置按关闭处理
            collect_off = True
        if collect_off:
            wanted.discard(COLLECT_ACTION_ID)
    return wanted


def _meme_prompt_action_ids(self: ActionAgentSubsystem, blocked: set[str] | None = None) -> set[str]:
    """提示词里广告哪几个表情包动作（= 解析白名单再按配额收一层）。

    配额填 0 的动作不该出现在清单里——列出来又必然拒绝，等于每次都在教她写一个
    没用的动作：``max_search_rounds_per_reply = 0`` 就不广告 ``find_meme``，
    ``max_send_per_reply = 0`` / ``meme_image_max = 0`` 就不广告 ``send_meme``。
    """

    ids = self._meme_action_ids(blocked)
    if not ids:
        return set()
    try:
        settings = self.meme_store().settings
    except Exception:
        return set()
    if int(settings.max_search_rounds_per_reply) <= 0:
        ids.discard(SEARCH_ACTION_ID)
    if settings.send_limit_per_reply <= 0:
        ids.discard(SEND_ACTION_ID)
    return ids


def _meme_store_or_none(self: ActionAgentSubsystem) -> MemeStore | None:
    """拿收藏层（拿不到就 None 并记一条日志）：动作路径处的统一入口。"""

    try:
        return self.meme_store()
    except Exception as exc:
        self._log("debug", f"表情包收藏层取不到：{exc}")
        return None


async def _run_collect_meme(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome, action: PlannedAction
) -> None:
    """内置动作「收藏这张图」（M2，方案 §6）。

    ``image_ref`` 只能照抄这一轮清单里的「图N」（``outcome.meme_images``，
    由 ``main._reply_images`` 给）：**没进模型请求的图没有编号**，对不上就
    明确失败，不猜不编。语义（名称 / 表达什么 / 何时用 / 何时别用 / 私人笔记）
    由她在同一次调用里写，参数走 ``params``。

    一次调用只收一张，一轮可以多次调用；回执按**分态**给（已收过 / 被停用 /
    记录删了但文件在 / 文件缺失 / 范围不可用 / 图号对不上），并落一条
    ``tool_receipt``。**不强制续接**：只收藏就是一次调用（方案 §7）。
    """

    params = dict(action.params or {})
    raw_ref = str(
        params.get("image_ref") or params.get("ref") or action.target or ""
    ).strip()
    # "收完就发"的待处理意图（M3，方案 §7）：只有她明说要发，才允许这一轮续接一次。
    # 宽容一点判：模型经常把这句话写成一段说明（"想拿这张回敬"），那是"要"，
    # 只有明确写了否/空才算不要。
    want_send = _meme_intent_flag(
        params.get("send_after", params.get("then_send", params.get("send")))
    )
    label = format_image_ref(parse_image_ref(raw_ref))
    listing = {
        str(item.get("label") or ""): dict(item)
        for item in list(outcome.meme_images or ())
        if str(item.get("label") or "")
    }
    entry_id = ""
    media_id = ""
    ok = False
    if not label:
        receipt = (
            f"收不了：图号没看懂（写的是「{raw_ref}」）。只能照抄清单里的"
            "「图N」，比如 图1。"
        )
    elif label not in listing:
        receipt = (
            f"收不了：这一轮清单里没有「{label}」。"
            "只有带编号、而且真的附给你看过的图才能收。"
        )
    else:
        item = listing[label]
        media_id = str(item.get("media_id") or "")
        if not media_id:
            # 2026-10-20：图没进资产库时**就地补收一次**再判断。以前直接回
            # "没拿到内容身份"，可她手里明明有那个地址——收一张图的代价远小于
            # 让她白跑一次（而且用户看到的是一句莫名其妙的拒绝）。
            url = str(item.get("url") or "").strip()
            if url:
                try:
                    media_id = await self.cache_media(
                        url, session_id=str(getattr(outcome, "session_id", "") or "")
                    )
                except Exception as exc:  # 收不上就算了，下面照旧给失败回执
                    self._log("debug", f"收藏时就地补收失败（{url[:60]}）：{exc}")
                    media_id = ""
        if not media_id:
            receipt = (
                f"收不了「{label}」：这张图没拿到内容身份"
                "（地址试过也取不回来），不能收藏。"
            )
        else:
            try:
                store = self.meme_store()
            except Exception as exc:
                store = None
                receipt = f"收不了「{label}」：收藏功能暂时用不了（{exc}）"
            if store is not None:
                if not store.settings.enabled:
                    receipt = f"收不了「{label}」：表情包功能现在关着。"
                else:
                    try:
                        result = await asyncio.to_thread(
                            store.collect_image,
                            media_id=media_id,
                            # 收下的表情一律通用（用户 m20：去掉会话限制），
                            # 范围维度不再参与判定，scope_id 只留个"通用"的记号
                            scope_id="*",
                            name=" ".join(str(params.get("name") or "").split()),
                            meaning=" ".join(
                                str(params.get("meaning") or "").split()
                            ),
                            use_when=" ".join(
                                str(params.get("use_when") or "").split()
                            ),
                            avoid_when=" ".join(
                                str(params.get("avoid_when") or "").split()
                            ),
                            personal_note=" ".join(
                                str(params.get("personal_note") or "").split()
                            ),
                            source={
                                "session_id": str(state.session_id or ""),
                                "message_id": "",
                                "sender_id": "",
                                "origin": str(item.get("url") or ""),
                                "origin_kind": "image",
                                "occurred_at": self._now(),
                            },
                            # 资产库实情（类型/大小/动图）：不给的话卡片上那几格是空的
                            asset=asset_facts(self.media_store(), media_id),
                            now=self._now(),
                        )
                    except Exception as exc:
                        result = {}
                        self._log("debug", f"收藏失败：{exc}")
                    receipt = str(
                        (result or {}).get("receipt")
                        or f"收不了「{label}」：收藏写入失败（已记进日志）。"
                    )
                    ok = bool((result or {}).get("ok"))
                    entry_id = str((result or {}).get("entry_id") or "")
                    if ok:
                        outcome.meme_collected.append(
                            {
                                "label": label,
                                "entry_id": entry_id,
                                "media_id": media_id,
                                "created": bool((result or {}).get("created")),
                                "name": str((result or {}).get("entry", {}).get("name") or ""),
                                # 有"想发"的意图才续接（§7）；只为存档的静默收藏不续接
                                "send_after": bool(want_send),
                            }
                        )
    outcome.notes.append(receipt)
    await self._record_tool_result(
        state,
        ToolResult(
            tool_call_id=f"meme-{int(self._now() * 1000)}-{entry_id or 'x'}",
            task_id="",
            action=COLLECT_ACTION_ID,
            status=ToolStatus.OK if ok else ToolStatus.FAILED,
            started_at=self._now(),
            finished_at=self._now(),
            target=str(state.session_id or ""),
            summary=receipt,
            content=receipt,
            truncated=False,
        ),
        tool=COLLECT_ACTION_ID,
        params=params,
    )


async def _meme_presets(
    self: ActionAgentSubsystem, state: WorldState, ctx: Any, *, budget: float = 0.5
) -> list[dict[str, Any]]:
    """每轮预选几条表情包，**只给文字清单**（用户 m21077 定的混合方案）。

    为什么是"给清单"而不是给图：图每轮都要重新计视觉 token，而清单只有几十字；
    她想要就 ``send_meme(meme_id="候选N")``，不用先 find_meme——那条路照旧带缩略图，
    是"准的那一次"。

    两路来源合起来（也是用户 m21077 的要求）：最近几条消息 + 她这一句 = 关键词打分；
    同一句话算一个向量 = 语义补 2 条。**名额 3 关键词 + 2 语义**，去重后按顺序编号。

    全程只读、**永不抛**：超时/报错都当"这一轮没有预选"，不拖慢回复。
    """

    store = self._meme_store_or_none()
    if store is None:
        return []
    settings = getattr(store, "settings", None)
    if settings is None or not bool(getattr(settings, "enabled", True)):
        return []
    if not bool(getattr(settings, "prefetch_enabled", True)):
        return []
    wanted = int(getattr(settings, "prefetch_candidate_count", 5) or 5)
    if wanted <= 0:
        return []
    texts: list[str] = []
    for item in list(getattr(state, "recent_chat", None) or ())[-12:]:
        if not isinstance(item, dict):
            continue
        if self._chat_origin(item, state) != str(ctx.session_id or ""):
            continue
        text = " ".join(str(item.get("text") or "").split())
        if text:
            texts.append(text)
    incoming = " ".join(str(getattr(ctx, "text", "") or "").split())
    if incoming:
        texts.append(incoming)
    query = " ".join(texts[-5:]).strip()
    if len(query) < 2:
        return []

    async def _run() -> dict[str, Any]:
        channel = await self._meme_semantic_channel(query)
        return store.search(
            query,
            limit=max(wanted * 2, 6),
            semantic=channel,
            now=self._now(),
        )

    try:
        result = await asyncio.wait_for(_run(), max(0.2, float(budget)))
    except asyncio.TimeoutError:
        self._log("debug", "表情包预选超时，这一轮不带清单")
        return []
    except Exception as exc:  # noqa: BLE001 - 预选失败不该影响回复
        self._log("debug", f"表情包预选跳过：{exc}")
        return []
    rows = [dict(item) for item in list((result or {}).get("candidates") or ()) if isinstance(item, dict)]
    if not rows:
        return []
    # 名额：关键词（score>0）3 条，语义-only 2 条。语义不够时用关键词补满。
    keyword = [row for row in rows if float(row.get("score") or 0.0) > 0.0]
    semantic = [row for row in rows if float(row.get("score") or 0.0) <= 0.0]
    picked = keyword[:3] + semantic[:2]
    if len(picked) < min(wanted, len(rows)):
        for row in rows:
            if len(picked) >= min(wanted, len(rows)):
                break
            if row not in picked:
                picked.append(row)
    out: list[dict[str, Any]] = []
    for index, row in enumerate(picked[: max(1, wanted)], start=1):
        item = dict(row)
        item["label"] = f"{CANDIDATE_REF_PREFIX}{index}"
        out.append(item)
    return out


async def _meme_semantic_channel(self: ActionAgentSubsystem, intent: str) -> Any:
    """M4：给表情包检索拼一份语义通道（**查询向量由这里算好交进去**）。

    为什么引擎来算：`MemeStore` 按方案 §12.1 第 3 条**不认识 embedding 供应商**，
    只吃"查询向量 + 候选向量"。这里复用谈资那条语义路径的同一套设施
    （`embedding_runtime` + `topic_index_queue` 的 provider / space / 指纹），
    所以两边指的是**同一个向量空间**——`meme_vectors` 独立成表，但空间口径一致。

    四档结果，全部**只读、不抛**：

    * 没注入运行时 / 没配 / 没空间 / 检索词为空 → ``None``（store 按"没通道"降级）；
    * 算向量超时 → 带 ``provider_timeout`` 原因的通道（coverage 里说清为什么没参与）；
    * 服务商报错 → ``provider_error``；返回空批次 → ``no_vectors``；
    * 算出来 → 正常通道（``recipe_version`` 用谈资那套配方版本，两边同一份索引文本口径）。
    """

    runtime, queue = self.embedding_runtime, self.topic_index_queue
    if runtime is None or queue is None:
        return None
    try:
        from .. import meme_store as meme_module
        from ..embedding_index import INDEX_RECIPE_VERSION

        provider_id = str(
            getattr(queue, "provider_id", "") or getattr(runtime, "provider_id", "") or ""
        )
        space = getattr(queue, "space", None)
        fingerprint = str(getattr(queue, "space_fingerprint", "") or "")
        configured = bool(getattr(queue, "configured", False))
    except Exception:
        return None
    text = " ".join(str(intent or "").split())
    if not configured or not provider_id or not fingerprint or space is None or not text:
        return None
    timeout = self._retrieval_seconds(
        self._retrieval_config(), "request_timeout_seconds",
        _SEMANTIC_DEFAULT_REQUEST_TIMEOUT_SECONDS,
    )
    try:
        batch = await asyncio.wait_for(
            runtime.embed([text], provider_id=provider_id, space=space),
            max(_SEMANTIC_QUERY_MIN_BUDGET_SECONDS, timeout),
        )
    except asyncio.TimeoutError:
        return meme_module.semantic_channel(
            space, provider_id=provider_id, query_text=text, reason="provider_timeout"
        )
    except Exception as exc:
        self._log("debug", f"表情包语义通道算向量失败：{exc}")
        return meme_module.semantic_channel(
            space, provider_id=provider_id, query_text=text, reason="provider_error"
        )
    vectors = tuple(getattr(batch, "vectors", ()) or ())
    if not bool(getattr(batch, "ok", False)) or not vectors:
        # 失败也要分清"超时"和"别的原因"（与谈资那条语义路径同一口径）：
        # 超时是可以重试的、别的是真出错了，两者在页面上给的话不一样。
        error_text = str(getattr(batch, "error", "") or "")
        lowered = error_text.lower()
        reason = (
            "provider_timeout"
            if ("timeout" in lowered or "超时" in error_text)
            else ("provider_error" if not bool(getattr(batch, "ok", False)) else "no_vectors")
        )
        return meme_module.semantic_channel(
            space, provider_id=provider_id, query_text=text, reason=reason
        )
    return meme_module.semantic_channel(
        space,
        provider_id=provider_id,
        query_text=text,
        query_vector=vectors[0],
        recipe_version=INDEX_RECIPE_VERSION,
    )


async def _run_find_meme(
    self: ActionAgentSubsystem, state: WorldState, outcome: TickOutcome, action: PlannedAction
) -> None:
    """内置动作「找张表情包」（M3 关键词 + M4 语义，方案 §5/§6 ``find_meme``）：**只找不发**。

    三件事，顺序不能换：

    1. **检索轮数闸门在前**：这一轮已经搜满 ``max_search_rounds_per_reply`` 次
       就直接回"轮数用完了"（``search_budget_exhausted``），一次查询都不发；
    2. 真去找（``MemeStore.search``：按 ``retrieval_mode`` 走关键词 / 关键词+语义软排 /
       纯向量，语义通道由 :meth:`_meme_semantic_channel` 拼），候选存进
       ``outcome.meme_candidates`` 并落一条 ``tool_receipt``——**没命中 / 用不了 /
       轮数用完分开说**（§6）；
    3. **候选不在这里发给她**：交给 :meth:`_maybe_continue_meme` 在
       ``_execute_actions`` 之后统一续接一次（§7："find_meme 找图 = 2 次调用"），
       候选预览图也归那次请求的第③级预算管（§4）。
    """

    params = dict(action.params or {})
    intent = " ".join(
        str(
            params.get("intent")
            or params.get("query")
            or params.get("content")
            or action.content
            or action.intent
            or ""
        ).split()
    )
    store = self._meme_store_or_none()
    ok = False
    result: dict[str, Any] = {"reason": "", "candidates": [], "coverage": {}}
    if store is None:
        receipt = "找不了：收藏功能暂时用不了（已记进日志）。"
    elif not store.settings.enabled:
        receipt = "表情包功能现在关着。"
    else:
        settings = store.settings
        gate = settings.gate_search_rounds(int(outcome.meme_search_rounds) + 1)
        if gate != GATE_OK:
            result = {
                "reason": SEARCH_BUDGET_EXHAUSTED,
                "note": "这一轮的检索轮数用完了",
                "candidates": [],
                "coverage": {"limit": settings.max_search_rounds_per_reply},
            }
            receipt = search_receipt(result)
        elif not intent:
            result = {"reason": "no_match", "note": "没给检索词", "candidates": [], "coverage": {}}
            receipt = "找不了：你没说要找什么样的（params.intent 得写清楚意思）。"
        else:
            try:
                # M4：把语义通道交进去（算向量是引擎的事，store 只做打分）。
                # 通道拼不出来就交 None —— store 会如实降级成关键词并在 coverage
                # 里写明 semantic_reason（"没通道"不是"检索失败"）。
                semantic = await self._meme_semantic_channel(intent)
                result = await asyncio.to_thread(
                    store.search, intent, semantic=semantic, now=self._now()
                )
            except Exception as exc:
                self._log("debug", f"表情包检索失败：{exc}")
                result = {
                    "reason": "unavailable",
                    "note": f"检索出错（{type(exc).__name__}）",
                    "candidates": [],
                    "coverage": {},
                }
            receipt = search_receipt(result)
            ok = bool(result.get("ok"))
            # 这一轮用过几次检索：续接闸门吃它（只有真发出去的那次才算用过）
            outcome.meme_search_rounds = int(outcome.meme_search_rounds) + 1
            outcome.meme_coverage = dict(result.get("coverage") or {})
            outcome.meme_candidates = [
                dict(item) for item in list(result.get("candidates") or ())
            ]
            self._log(
                "debug",
                f"表情包检索：{intent[:40]!r} → {len(outcome.meme_candidates)} 条候选"
                f"（{result.get('reason') or ''}）",
            )
    outcome.notes.append(receipt)
    await self._record_tool_result(
        state,
        ToolResult(
            tool_call_id=f"meme-search-{int(round(self._now() * 1000))}",
            task_id="",
            action=SEARCH_ACTION_ID,
            status=ToolStatus.OK if ok else ToolStatus.FAILED,
            started_at=self._now(),
            finished_at=self._now(),
            target=str(state.session_id or ""),
            summary=receipt,
            content=receipt,
            truncated=False,
        ),
        tool=SEARCH_ACTION_ID,
        params=params,
    )


async def _meme_index_step(self: ActionAgentSubsystem, *, limit: int = 2) -> dict[str, Any]:
    """M4：给**还没有向量**的收藏补上向量（后台补索引，按拍小步走）。

    为什么要有这一步：M4 的语义档（`keyword_semantic` / `embedding`）读的是
    `meme_vectors`；表建好了但没人写，语义档就永远如实降级成关键词——"功能在、
    用不上"。而算向量要花外部请求，所以：

    * **每拍最多补 ``limit`` 条**（默认 2），补完就什么都不做（一次计数查询而已）；
    * 没配嵌入服务商 / 表情包总开关关着 / 检索档是纯关键词 → **整段跳过**（连
      计数查询都不发）；
    * 索引文本用谈资那套配方（`index_text` + `INDEX_RECIPE_VERSION`）——两边同一个
      向量空间、同一个配方版本，`load_vectors` 才认；
    * 失败（超时、服务商报错、图片读不出来）只记 debug 并**如实跳过**，绝不写
      垃圾向量、也绝不把它写成 ready。
    """

    from ..embedding_index import INDEX_RECIPE_VERSION, index_text

    runtime, queue = self.embedding_runtime, self.topic_index_queue
    if runtime is None or queue is None:
        return {"skipped": "no_runtime"}
    try:
        if not bool(getattr(queue, "configured", False)):
            return {"skipped": "not_configured"}
        provider_id = str(
            getattr(queue, "provider_id", "") or getattr(runtime, "provider_id", "") or ""
        )
        space = getattr(queue, "space", None)
        fingerprint = str(getattr(queue, "space_fingerprint", "") or "")
    except Exception:
        return {"skipped": "no_space"}
    if not provider_id or not space or not fingerprint:
        return {"skipped": "no_space"}
    store = self._meme_store_or_none()
    if store is None or not store.settings.enabled:
        return {"skipped": "disabled"}
    if str(getattr(store.settings, "resolved_retrieval_mode", "") or "") == "keyword":
        return {"skipped": "keyword_only"}

    try:
        missing = await self.db.call(
            "meme_entries_missing_vectors",
            provider_id=provider_id,
            space_fingerprint=fingerprint,
            recipe_version=INDEX_RECIPE_VERSION,
            limit=max(1, min(50, int(limit) * 4)),
        )
    except Exception as exc:
        self._log("debug", f"查还缺向量的收藏失败（不影响这一拍）：{exc}")
        return {"skipped": "query_failed"}
    if not missing:
        return {"missing": 0}

    # 一条一条攒索引文本：读不出文本的（没名字也没语义四件套）**不补**——
    # 空文本算出来是零向量，写进去只会污染检索。
    prepared: list[tuple[str, int, str, str]] = []
    for row in missing[: max(1, min(50, int(limit)))]:
        entry_id = str(row.get("entry_id") or "")
        if not entry_id:
            continue
        try:
            entry = await self.db.call("get_meme_entry", entry_id)
        except Exception:
            entry = None
        if not isinstance(entry, Mapping):
            continue
        summary = " ".join(
            str(entry.get("name") or "").split()
        )
        facts = [
            " ".join(str(entry.get(key) or "").split())
            for key in ("meaning", "use_when", "avoid_when", "personal_note")
        ]
        text, digest = index_text(summary, facts)
        if not text:
            continue
        prepared.append((entry_id, int(entry.get("revision") or 1), text, digest))
    if not prepared:
        return {"missing": len(missing), "indexed": 0}

    timeout = self._retrieval_seconds(
        self._retrieval_config(), "index_request_timeout_seconds", 20.0
    )
    try:
        batch = await asyncio.wait_for(
            runtime.embed(
                [item[2] for item in prepared], provider_id=provider_id, space=space
            ),
            max(_SEMANTIC_QUERY_MIN_BUDGET_SECONDS, timeout),
        )
    except asyncio.TimeoutError:
        self._log("debug", "表情包补索引超时（下一拍再来）")
        return {"missing": len(missing), "indexed": 0, "error": "provider_timeout"}
    except Exception as exc:
        self._log("debug", f"表情包补索引算向量失败：{exc}")
        return {"missing": len(missing), "indexed": 0, "error": "provider_error"}
    vectors = tuple(getattr(batch, "vectors", ()) or ())
    if not bool(getattr(batch, "ok", False)) or len(vectors) != len(prepared):
        self._log(
            "debug",
            f"表情包补索引：服务商没给齐向量（要 {len(prepared)} 条，拿到 {len(vectors)} 条）",
        )
        return {"missing": len(missing), "indexed": 0, "error": "no_vectors"}

    written = 0
    for (entry_id, revision, _text, digest), vector in zip(prepared, vectors):
        try:
            ok = await self.db.call(
                "upsert_meme_vector",
                entry_id=entry_id,
                information_revision=revision,
                provider_id=provider_id,
                space_fingerprint=fingerprint,
                recipe_version=INDEX_RECIPE_VERSION,
                vector=list(vector),
                dim=len(tuple(vector)),
                text_hash=digest,
                status="ready",
                now=self._now(),
            )
        except Exception as exc:
            self._log("debug", f"表情包向量写不进去（{entry_id}）：{exc}")
            continue
        if ok:
            written += 1
    if written:
        self._log("debug", f"表情包补索引：这下写了 {written} 条向量")
    return {"missing": len(missing), "indexed": written}


async def _meme_daily_maintenance(self: ActionAgentSubsystem) -> dict[str, int]:
    """表情包的按天维护（M3）：清过期的展示记录与陈旧的用法记录。

    调用点只有一个——世界时钟翻到**新的一天**那一拍（见 ``_tick_session`` 里
    ``_roll_day_mood`` 那个分支）：挂日结、不新开线程、不新起任务（方案 §3.3）。

    两处刻意的保守：

    * **总开关关着就不碰数据**：方案 §2.1 要的是"关掉时与系统不存在一致"，
      半夜偷偷删一批行不算"不存在"；要清可以走管理页的整理（那是用户点的手）。
    * 同一天只走一次（内存里的日键），底层清理本身也是幂等的，重复调用只会
      白读一次库。任何失败都只记日志：维护不该拖垮世界那一拍。
    """

    day = str(self.world_day_key() or "")
    if day and str(self._meme_maintenance_day or "") == day:
        return {}
    # E2：经历账也按同一个日结清一次（它面向"角色连续的自我记忆"，留太长会把表撑大；
    # 默认 90 天）。**自己带一个日闸门**：表情包总开关关着时上面那条会提前返回，
    # 共享 `_meme_maintenance_day` 会让这个 DELETE 每拍跑一次。
    if not day or str(getattr(self, "_experience_prune_day", "") or "") != day:
        try:
            await self.prune_experiences()
            self._experience_prune_day = day
        except Exception as exc:
            self._log("debug", f"清理旧经历失败（不影响这一拍）：{exc}")
    store = self._meme_store_or_none()
    if store is None or not store.settings.enabled:
        return {}
    try:
        removed = await asyncio.to_thread(store.maintenance, now=self._now())
    except Exception as exc:
        self._log("debug", f"表情包按天维护失败（不影响这一拍）：{exc}")
        return {}
    self._meme_maintenance_day = day
    if int(removed.get("exposures") or 0) or int(removed.get("usage") or 0):
        self._log(
            "debug",
            f"表情包按天维护：清展示记录 {int(removed.get('exposures') or 0)} 条、"
            f"用法记录 {int(removed.get('usage') or 0)} 条",
        )
    return {key: int(value or 0) for key, value in removed.items()}


def _meme_day_start(self: ActionAgentSubsystem, now: Any = None) -> float:
    """世界本地日的零点（epoch 秒）：按天配额从这里开始数。

    与 ``world_day_key`` 同一口径（吃注入时钟的 ``now_struct``、坏时区退回本机
    时区）。算不出来就退回"最近 24 小时"——那总比把配额算成无限大安全。
    """

    moment = float(now if now is not None else self._now())
    try:
        struct = None
        if self.clock is not None and hasattr(self.clock, "now_struct"):
            candidate = self.clock.now_struct()
            if isinstance(candidate, datetime):
                struct = candidate
        tz = getattr(struct, "tzinfo", None) or self._resolve_tz()
        start = (
            datetime.fromtimestamp(moment, tz)
            if tz is not None
            else datetime.fromtimestamp(moment)
        )
        return float(start.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    except Exception as exc:
        self._log("debug", f"世界本地日零点算不出来，按最近 24 小时算：{exc}")
        return moment - DAY_SECONDS


async def _maybe_continue_meme(
    self: ActionAgentSubsystem, state: WorldState, node: NodeDef | None, outcome: TickOutcome
) -> bool:
    """M3 的同轮续接（方案 §7）：**一轮最多一次**，不递归、不连发。

    只有两种"还有待处理意图"的情形才续接：

    * ``find_meme`` 真查到了候选 → 把候选（带编号 + 第③级预算内的预览图）交给她，
      让她决定发哪张（§7："find_meme 找图 = 通常 2 次调用"）；
    * ``collect_meme`` 收下了**而且她写了要发** → 把新编号告诉她（§7："收藏后马上
      用新编号发 = 通常 2 次调用"）。静默收藏**不续接**（收完就结束）。

    没命中 / 用不了 / 轮数用完 / 预算耗尽都**不续接**：如实记账，这一次调用就结束
    （§7 那张表里它们就是 1 次调用）。
    """

    if int(outcome.meme_continuations) >= 1:
        return False
    store = self._meme_store_or_none()
    if store is None or not store.settings.enabled:
        return False
    # Preselected labels also populate meme_candidates for direct send_meme. They were
    # already offered to the main model; they are not a request for another turn.
    candidates = [dict(item) for item in outcome.meme_candidates or ()
                  if isinstance(item, Mapping)] if outcome.meme_search_rounds else []
    pending_send = [
        dict(item)
        for item in list(outcome.meme_collected or ())
        if isinstance(item, Mapping) and item.get("send_after")
    ]
    if not candidates and not pending_send:
        return False
    if candidates:
        hint, tool_result, image_urls = await self._meme_search_followup(
            store, outcome, candidates
        )
    else:
        hint, tool_result, image_urls = self._meme_send_followup(pending_send)
    outcome.meme_continuations = int(outcome.meme_continuations) + 1
    self._log(
        "debug",
        f"表情包续接（第 {outcome.meme_continuations} 次，最多一次）："
        + ("候选交给它挑" if candidates else "刚收下的编号交给它发"),
    )
    await self._llm_followup(
        state,
        node,
        outcome,
        hint,
        tool_result,
        image_urls=image_urls,
        after_search=bool(candidates),
        depth=1,
    )
    return True


async def _candidate_preview_sheet(
    self: ActionAgentSubsystem, store: MemeStore, candidates: list[dict[str, Any]]
) -> tuple[Any, list[dict[str, Any]]]:
    """把候选缩成**一张拼图**（返回 ``(SheetResult, 真正用上的候选)``）。

    用户 2026-10-23（问题4）定的做法：先按 ``CANDIDATE_CELL_SIDE``（长边 320）缩图，
    拼成一张网格图，请求里只带这一张；缩图走 ``meme_scale`` 的独立缓存目录
    ``meme_candidates``（和发送用的 ``meme_sent`` 各管各的）。

    预算按**缩图后**字节算：拼图超 ``max_candidate_preview_bytes`` 就减一张重拼，
    减到 1 张还超就退回纯文字清单（``composed=False``）。
    """

    settings = store.settings
    try:
        previews = await asyncio.to_thread(
            store.candidate_preview_items,
            candidates,
            media_source=self.media_file_source,
        )
    except Exception as exc:
        self._log("debug", f"候选预览取不到（只给文字候选）：{exc}")
        return meme_scale.SheetResult("", reason=f"preview_error:{type(exc).__name__}"), []
    usable = [
        dict(item)
        for item in previews
        if isinstance(item, Mapping) and str(item.get("url") or "")
    ]
    names = {
        str(item.get("entry_id") or ""): str(item.get("name") or "")
        for item in candidates
        if isinstance(item, Mapping) and str(item.get("entry_id") or "")
    }
    count_cap = min(
        max(0, int(settings.max_candidate_images_per_prompt or 0)),
        max(0, int(settings.max_prompt_images or 0)),
    )
    if count_cap <= 0:
        # 配置成 0 = 候选一律不给预览图（只给文字清单），和 allocate_image_budget 一致
        return meme_scale.SheetResult("", reason="disabled"), []
    count_cap = min(count_cap, meme_scale.CANDIDATE_SHEET_MAX, len(usable) or 1)
    max_bytes = max(0, int(settings.max_candidate_preview_bytes or 0))
    data_dir = getattr(self.store, "data_dir", "") or "."
    picked = usable[:count_cap]
    sheet = meme_scale.SheetResult("", reason="no_source")
    while picked:
        try:
            sheet = await meme_scale.composed_sheet_source(
                [str(item.get("url") or "") for item in picked],
                media_ids=[str(item.get("media_id") or "") for item in picked],
                names=[
                    names.get(str(item.get("entry_id") or ""), "")
                    for item in picked
                ],
                cell_side=meme_scale.CANDIDATE_CELL_SIDE,
                cache_dir=meme_scale.candidate_cache_dir(data_dir),
            )
        except Exception as exc:  # pragma: no cover - compose 自己不会抛
            sheet = meme_scale.SheetResult(
                "", reason=f"sheet_error:{type(exc).__name__}"
            )
        if not sheet.composed:
            break
        if max_bytes <= 0 or int(sheet.output_bytes or 0) <= max_bytes:
            break
        # 超字节上限：少拼一张再试（预算按缩图后的字节算）
        if len(picked) <= 1:
            self._log(
                "debug",
                f"候选拼图 {int(sheet.output_bytes or 0)} 字节超上限 {max_bytes}，"
                "退回纯文字清单",
            )
            return meme_scale.SheetResult("", reason="too_large"), []
        picked = picked[:-1]
    if not sheet.composed:
        if sheet.reason not in ("no_source", "pillow_missing"):
            self._log("debug", f"候选拼图没成（{sheet.reason}），只给文字清单")
        return sheet, []
    return sheet, picked


async def _meme_search_followup(
    self: ActionAgentSubsystem, store: MemeStore, outcome: TickOutcome, candidates: list[dict[str, Any]]
) -> tuple[str, str, list[str]]:
    """候选 → **一张缩图拼图** + 文字清单（用户 2026-10-23，问题4）。

    原来是把候选的**原图路径**直接塞进 ``_llm_followup(image_urls=…)``：主模型
    第一轮就收到 N 张 1MB 级的原图（预算只按字节砍，砍不动的干脆不给）：既费钱
    又慢，而且这些图是**她自己的图库**、不是对方发来的，混在「图N」里会让模型
    以为"用户发过这张"。

    现在：先缩图（长边 320）再拼成一张网格图，请求里只带这一张；文字清单用
    「候选N」编号，与拼图徽标一一对应。真正发送时仍走原图
    （``_meme_deliver`` → ``meme_send_source``），画质不受影响。
    """

    settings = store.settings
    sheet, picked = await self._candidate_preview_sheet(store, candidates)
    attached = [str(item.get("entry_id") or "") for item in picked]
    labelled = label_candidates(candidates, attached=attached)
    outcome.meme_candidates = [dict(item) for item in labelled]
    coverage = dict(outcome.meme_coverage or {})
    tool_result = self.prompts.meme_candidates_block(
        labelled,
        coverage=coverage,
        preview_note=(
            "这次附的是一张拼图：格子左上角标了「候选N」，和下面清单的编号对应。"
            if sheet.composed
            else "这次没能附预览图，下面只有文字清单。"
        ),
    )
    hint = (
        "你刚才在自己的表情包收藏里找图，候选在下面（编号是系统给的）。"
        "要发就写一个 send_meme 动作，params.meme_id 照抄编号；"
        "也可以先回一句话——没有合适的就别硬发，直接说没找到也行。"
    )
    image_urls = [str(sheet.path)] if sheet.composed and sheet.path else []
    return hint, tool_result, image_urls


def _meme_send_followup(
    self: ActionAgentSubsystem, pending_send: list[dict[str, Any]]
) -> tuple[str, str, list[str]]:
    """刚收下的收藏 → 续接这一轮要说的话（把新编号给她）。"""

    lines = [
        f"- {str(item.get('entry_id') or '')}"
        f"「{str(item.get('name') or '没写名字')}」"
        for item in pending_send
        if str(item.get("entry_id") or "")
    ]
    tool_result = (
        "【刚收下的表情包】（编号是系统给的，照抄）\n"
        + "\n".join(lines)
        + "\n要现在就用，就写一个 send_meme 动作，params.meme_id 照抄上面的编号。"
    )
    hint = (
        "你刚把图收进自己的表情包库了，编号在下面。"
        "你要用它的话现在就发（send_meme）；不急着发就别硬发，说句话也行。"
    )
    return hint, tool_result, []
