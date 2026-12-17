"""AstrBot 消息外发、群临时会话、名片与戳一戳适配器（MessagePort 实现）。"""

from __future__ import annotations

import asyncio
import secrets
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, File, Image, Plain, Record

from ..core.agent_artifacts import guess_mime as _guess_mime
from ..core.ports import CardResult, PokeResult, SEND_ACCEPTED, SEND_FAILED, SEND_UNKNOWN, SendReceipt
from ..protocol import _result_message_ids, _sendable_images

if TYPE_CHECKING:
    from ..main import VirtualWorldPlugin


class AstrBotMessenger:
    """MessagePort 实现。"""

    # 发送失败后，这个会话多少秒内不再尝试发送。
    # 协议端（NapCat）掉线/卡住时，一次发送可能要等 AstrBot 那边的超时才失败（默认 180 秒），
    # 期间不断重试只会把更多消息塞进协议端队列，恢复后一次性喷出来刷屏。
    SEND_FAIL_COOLDOWN_SECONDS = 180
    # 好友名单缓存多久（秒）：好友直接私聊，非好友才走群临时会话
    FRIEND_CACHE_SECONDS = 300.0
    GROUP_DISCOVERY_SECONDS = 600.0

    def __init__(self, plugin: "VirtualWorldPlugin") -> None:
        self.plugin = plugin
        self._blocked_until: dict[str, float] = {}
        self._fail_notes: dict[str, str] = {}
        # 想私聊的人 -> {user_id, group_id}（用户 m31460：群临时会话要带上群号）。
        # 由引擎在"这个人是谁"解析出来时填进来；这里只负责用。
        self._person_hints: dict[str, dict[str, Any]] = {}
        # 好友名单缓存：好友能直接私聊，非好友才需要群临时会话（用户 m05766 的顺序）
        self._friend_cache: dict[str, tuple[float, set[str]]] = {}
        # 临时会话每个群为什么没成（诊断用：失败原因要能看见，不能只剩一句空话）
        self._temp_fail_notes: dict[str, str] = {}
        # 适配器直发私聊失败的原因：和群临时会话的原因分开记，报错时才说得清
        self._direct_fail_notes: dict[str, str] = {}
        # 平台侧查到的"这个号在哪些群"（档案里没有群号时的兜底），十分钟缓存
        self._group_discovery: dict[str, tuple[float, list[str]]] = {}

    # ---------------- 群临时会话 / 群里 @ 人 ----------------

    def note_person_hint(
        self,
        session_id: str,
        *,
        user_id: Any = "",
        group_id: Any = "",
        groups: Any = None,
    ) -> None:
        """记下"这个私聊会话对应哪个 QQ、在哪个群见过他"。

        群临时会话（没加好友也能私聊）在 OneBot 里是
        ``send_private_msg(user_id=…, group_id=…)``：**群号是必需的**，没有它就只能
        走普通私聊（非好友通常发不出去）。所以引擎解析出这个人时顺手记一笔。
        """

        target = str(session_id or "").strip()
        uid = str(user_id or "").strip()
        if not target or not uid:
            return
        candidates: list[str] = []
        for item in list(groups or ()):
            text = str(item or "").strip()
            if text and text not in candidates:
                candidates.append(text)
        gid = str(group_id or "").strip()
        if gid and gid not in candidates:
            candidates.insert(0, gid)
        hint: dict[str, Any] = {"user_id": uid}
        if gid:
            hint["group_id"] = gid
        if candidates:
            hint["groups"] = candidates
        self._person_hints[target] = hint

    def person_hint(self, session_id: str) -> dict[str, Any]:
        return dict(self._person_hints.get(str(session_id or ""), {}))

    async def _friend_ids(self, session_id: str) -> set[str] | None:
        """他的好友名单（None = 问不到）。

        好友能直接私聊，非好友才需要"从共同群发起临时会话"（用户 m05766 的顺序）。
        名单五分钟缓存一次：每发一句都拉一遍好友列表太重。
        """

        platform_id = str(session_id or "").split(":", 1)[0]
        if not platform_id:
            return None
        cached = self._friend_cache.get(platform_id)
        now = time.time()
        if cached is not None and now - cached[0] < self.FRIEND_CACHE_SECONDS:
            return cached[1]
        get_inst = getattr(self.plugin.context, "get_platform_inst", None)
        if get_inst is None:
            return None
        try:
            inst = get_inst(platform_id)
        except Exception:
            return None
        call = getattr(getattr(inst, "bot", None), "call_action", None)
        if not callable(call):
            return None
        try:
            rows = await call("get_friend_list")
        except Exception as exc:  # noqa: BLE001 - 不是 QQ / 协议端不认：当作问不到
            self.plugin.logger.debug(
                f"[virtual_world] 拉好友列表失败（{platform_id}）：{type(exc).__name__}: {exc}"
            )
            return None
        ids: set[str] = set()
        for row in rows or ():
            if isinstance(row, dict):
                uid = str(row.get("user_id") or row.get("uin") or "").strip()
            else:
                uid = str(getattr(row, "user_id", "") or "").strip()
            if uid:
                ids.add(uid)
        self._friend_cache[platform_id] = (now, ids)
        return ids

    async def _looks_like_friend(self, session_id: str) -> bool:
        """这个私聊对象是不是好友（问不到就当作不是：照样试临时会话）。"""

        hint = self.person_hint(session_id)
        uid = str(hint.get("user_id") or "").strip()
        if not uid:
            return False
        friends = await self._friend_ids(session_id)
        if friends is None:
            return False
        return uid in friends

    async def _discover_common_groups(
        self, session_id: str, uid: str, *, limit: int = 30
    ) -> list[str]:
        """档案里没有共同群时，问平台：这个号在哪些群里说过话。

        临时会话必须要群号（OneBot 的 ``send_private_msg(user_id=…, group_id=…)``）。
        人物档案里没有群号时，以前就直接放弃了；现在退一步问平台：
        ``get_group_list`` 拿到号所在的群，逐个 ``get_group_member_info`` 试，
        命中即认为"共同群"。结果缓存十分钟，失败就当作没有。
        """

        uid = str(uid or "").strip()
        if not uid:
            return []
        cached = self._group_discovery.get(uid)
        now = time.time()
        if cached is not None and now - cached[0] < self.GROUP_DISCOVERY_SECONDS:
            return list(cached[1])
        platform_id = str(session_id or "").split(":", 1)[0]
        get_inst = getattr(self.plugin.context, "get_platform_inst", None)
        if get_inst is None:
            return []
        try:
            inst = get_inst(platform_id)
        except Exception:
            return []
        call = getattr(getattr(inst, "bot", None), "call_action", None)
        if not callable(call):
            return []
        try:
            rows = await call("get_group_list")
        except Exception as exc:  # noqa: BLE001 - 不是 QQ / 协议端不认
            self.plugin.logger.debug(
                f"[virtual_world] 拉群列表失败（{platform_id}）：{type(exc).__name__}: {exc}"
            )
            return []
        found: list[str] = []
        for row in list(rows or ())[:limit]:
            if isinstance(row, dict):
                gid = str(row.get("group_id") or row.get("group") or "").strip()
            else:
                gid = str(getattr(row, "group_id", "") or "").strip()
            if not gid or gid in found:
                continue
            try:
                await call(
                    "get_group_member_info",
                    group_id=int(gid) if gid.isdigit() else gid,
                    user_id=int(uid) if uid.isdigit() else uid,
                    no_cache=True,
                )
            except Exception:  # noqa: BLE001 - 不在这个群
                continue
            found.append(gid)
        self._group_discovery[uid] = (now, found)
        if found:
            self.plugin.logger.info(f"[virtual_world] 平台侧查到 {uid} 在群 {found}")
        return found

    def _umo_user_id(self, session_id: str) -> str:
        """从会话 id 末尾抄出 QQ 号（`mika:FriendMessage:997017474` → 997017474）。

        2026-10-29 实机：那个私聊 umo 在通讯录里没有档案，所以 `_person_hints`
        里一条都没有，`_temp_session_call()` 直接返回 None——"从共同群发临时会话"
        这条路连尝试的机会都没有。号码本身就在 umo 里，不该再依赖提示。
        """

        parts = str(session_id or "").split(":")
        if len(parts) < 3 or "friend" not in parts[1].lower():
            return ""
        tail = parts[-1].strip()
        return tail if tail.isdigit() else ""

    async def _temp_session_call(
        self, session_id: str
    ) -> tuple[Any, dict[str, Any]] | None:
        """拿到"能发临时会话"的那个协议端调用（拿不到就 None）。

        走宿主的平台适配器：``context.get_platform_inst(platform_id).bot``。
        适配器不一定是 aiocqhttp（webchat / 别的平台没有这个概念），所以全程
        ``getattr`` + 失败返回 None，绝不因为"不是 QQ"报错。
        """

        hint = self.person_hint(session_id)
        # 只要知道"这是谁"就够：群号可以在这里没有——`_send_temp_session` 会先问
        # 平台（`_discover_common_groups`）再试。以前要求"必须有群号"，
        # 结果档案里没群号的人一次都没尝试过临时会话（2026-10-29 实机）。
        if not hint.get("user_id"):
            uid = self._umo_user_id(session_id)
            if not uid:
                return None
            hint = {"user_id": uid}
        platform_id = str(session_id or "").split(":", 1)[0]
        get_inst = getattr(self.plugin.context, "get_platform_inst", None)
        if get_inst is None:
            return None
        try:
            inst = get_inst(platform_id)
        except Exception:
            return None
        bot = getattr(inst, "bot", None)
        call = getattr(bot, "call_action", None)
        if not callable(call):
            return None
        return call, hint

    async def _send_temp_session(
        self, session_id: str, texts: list[str]
    ) -> SendReceipt | None:
        """先试群临时会话；发不出去就返回 None，让调用方退回普通私聊。"""

        found = await self._temp_session_call(session_id)
        if found is None:
            return None
        call, hint = found
        uid = str(hint.get("user_id") or "")
        candidates: list[str] = []
        for item in list(hint.get("groups") or ()):
            text = str(item or "").strip()
            if text and text not in candidates:
                candidates.append(text)
        single = str(hint.get("group_id") or "").strip()
        if single and single not in candidates:
            candidates.insert(0, single)
        if not uid:
            return None
        if not candidates:
            # 档案里没有共同群：问平台这个号在哪些群，再挨个试（用户 m06694）
            candidates = await self._discover_common_groups(session_id, uid)
        if not candidates:
            return None

        def _num(value: str) -> Any:
            return int(value) if value.isdigit() else value

        # 群主可能把"临时会话"关了：一个群不行就换下一个共同群（用户 m05766）
        fail_notes: list[str] = []
        for gid in candidates:
            sent_ids: list[str] = []
            failed = False
            for text in texts:
                segment = [{"type": "text", "data": {"text": str(text)}}]
                try:
                    result = await call(
                        "send_private_msg",
                        user_id=_num(uid),
                        group_id=_num(gid),
                        message=segment,
                    )
                except Exception as exc:  # noqa: BLE001 - 换下一个群再试
                    note = f"{type(exc).__name__}: {exc}".strip()
                    # 不同协议端对"群临时会话"的接口名不一样：再试一次 send_msg
                    # （message_type=private + group_id），失败原因记下来给人看
                    try:
                        result = await call(
                            "send_msg",
                            message_type="private",
                            user_id=_num(uid),
                            group_id=_num(gid),
                            message=segment,
                        )
                    except Exception as exc2:  # noqa: BLE001 - 换下一个群再试
                        fail_notes.append(
                            f"群 {gid}：{note or 'send_private_msg 不通'}"
                            f"；send_msg：{type(exc2).__name__}: {exc2}"
                        )
                        self.plugin.logger.info(
                            f"[virtual_world] 群 {gid} 的临时会话不通：{note} / {exc2}"
                        )
                        failed = True
                        break
                    else:
                        self.plugin.logger.info(
                            f"[virtual_world] 群 {gid} 用 send_msg 走了临时会话（{note}）"
                        )
                message_id = ""
                if isinstance(result, dict):
                    message_id = str(result.get("message_id") or "")
                if message_id:
                    sent_ids.append(message_id)
                else:
                    fail_notes.append(f"群 {gid}：平台没有返回 message_id")
            if failed or len(sent_ids) < len(texts):
                continue
            self._temp_fail_notes.pop(session_id, None)
            self.plugin.logger.info(
                f"[virtual_world] 用群临时会话发给了 {uid}（群 {gid}）：{len(texts)} 段"
            )
            return SendReceipt(
                target=session_id,
                status=SEND_ACCEPTED,
                platform_message_ids=sent_ids,
                segments=len(texts),
                sent_segments=len(texts),
                # 这一条走的是**群临时会话**：引擎据此把临时会话的 source 记成
                # group_temp（用户 m00001 需求 11）。
                via_temp=True,
            )
        # 全都不成：把每个群的原因留给 send_text，写成"发不出去"的具体原因
        self._temp_fail_notes[session_id] = "；".join(fail_notes) or "没有可用的共同群"
        return None

    async def _revive_temp_sessions(self, session_ids: list[str] | None = None) -> int:
        """把 ended / expired 的临时会话复位成 active（审查 H2 的第二个出口）。

        用户把会话重新启用时（``/vw session enable``、编辑器保存白名单）必须跟着
        做，否则会出现"白名单启用着、她的钩子却把消息全吞了"这种自相矛盾的状态。
        """

        try:
            return await self.plugin.engine.revive_temp_sessions(session_ids)
        except Exception as exc:  # noqa: BLE001 - 复位失败不连累启用动作
            self.plugin.logger.debug(f"[virtual_world] 临时会话没复位：{exc}")
            return 0

    async def send_mention(
        self, session_id: str, user_id: Any, text: str
    ) -> SendReceipt:
        """在群里 @ 某个人说一句（不依赖好友，也不依赖私聊能不能发）。"""

        uid = str(user_id or "").strip()
        body = str(text or "").strip()
        if not uid or not body:
            return SendReceipt(target=session_id, status=SEND_FAILED, error="没写要说什么")
        if self.blocked(session_id):
            return SendReceipt(
                target=session_id, status=SEND_FAILED, error="刚失败过，这一批不再尝试"
            )
        try:
            chain = MessageChain(chain=[At(qq=int(uid) if uid.isdigit() else uid), Plain(f" {body}")])
            result = await self.plugin.context.send_message(session_id, chain)
        except Exception as exc:
            self.mark_failed(session_id, exc)
            return SendReceipt(
                target=session_id, status=SEND_FAILED, error=f"{type(exc).__name__}: {exc}"
            )
        if not result:
            # 平台返回空 = 它没接手这条消息。原因在适配器那边（不支持这个 umo、
            # 临时会话没开、群主关了临时会话…），这里至少要说清"是平台没收"，
            # 别让它看起来像插件自己放弃了。
            return SendReceipt(
                target=session_id,
                status=SEND_FAILED,
                error="平台没有接收（适配器返回空：多半是这个会话不接受私聊，或者临时会话没开）",
            )
        self.mark_sent(session_id)
        return SendReceipt(
            target=session_id,
            status=SEND_ACCEPTED,
            platform_message_ids=_result_message_ids(result),
            segments=1,
            sent_segments=1,
        )

    # ---------------- 失败冷却（不重试） ----------------

    def blocked(self, session_id: str) -> bool:
        """这个会话现在是不是处于"刚发送失败"的冷却里。"""

        return self._blocked_until.get(session_id, 0.0) > time.time()

    def blocked_seconds(self, session_id: str) -> int:
        """还要等多少秒才会重新尝试发送（没在冷却里就是 0）。"""

        remain = self._blocked_until.get(session_id, 0.0) - time.time()
        return max(0, int(remain))

    def take_fail_note(self, session_id: str) -> str:
        """取走一次「发送失败」的说明（每个冷却窗口只会有一条）。"""

        return self._fail_notes.pop(session_id, "")

    def mark_sent(self, session_id: str) -> None:
        self._blocked_until.pop(session_id, None)
        self._fail_notes.pop(session_id, None)

    def mark_failed(self, session_id: str, exc: Any) -> None:
        """记一次失败：本会话进入冷却，日志每个窗口只打一条。"""

        self._blocked_until[session_id] = time.time() + self.SEND_FAIL_COOLDOWN_SECONDS
        note = f"{type(exc).__name__}: {exc}"
        if session_id in self._fail_notes:
            return
        self._fail_notes[session_id] = note
        self.plugin.logger.warning(
            f"[virtual_world] 发送失败，{self.SEND_FAIL_COOLDOWN_SECONDS} 秒内不再尝试"
            f"（失败就失败，不重发）：{note}"
        )

    def _platform_ids(self) -> list[str]:
        """宿主注册了哪些平台实例（诊断用：umo 前缀对不上时能说清是谁）。"""

        manager = getattr(self.plugin.context, "platform_manager", None)
        insts = list(getattr(manager, "platform_insts", ()) or ())
        out: list[str] = []
        for inst in insts:
            try:
                meta = inst.meta()
            except Exception:  # noqa: BLE001 - 适配器没实现 meta
                continue
            pid = str(getattr(meta, "id", "") or "")
            if pid:
                out.append(pid)
        return out

    def _adapter_for_private(self, session_id: str) -> Any:
        """找一个能给这个号发私聊的适配器（先按 umo 前缀，再按平台类型兜底）。

        `context.send_message()` 只在 **umo 前缀与平台实例 id 完全一致** 时才投递，
        否则直接返回 False（宿主日志：``cannot find platform for session ...``）。
        实机上出现过 ``mika:FriendMessage:997017474`` 这种前缀对不上的情况——
        消息根本没离开插件，却看起来像"平台拒收"。
        """

        platform = str(session_id or "").split(":", 1)[0].strip()
        get_inst = getattr(self.plugin.context, "get_platform_inst", None)
        if get_inst is not None and platform:
            try:
                inst = get_inst(platform)
            except Exception:  # noqa: BLE001 - 找不到就当没有
                inst = None
            if inst is not None and callable(
                getattr(getattr(inst, "bot", None), "call_action", None)
            ):
                return inst
        manager = getattr(self.plugin.context, "platform_manager", None)
        for inst in list(getattr(manager, "platform_insts", ()) or ()):
            bot = getattr(inst, "bot", None)
            if not callable(getattr(bot, "call_action", None)):
                continue
            try:
                name = str(inst.meta().name or "").lower()
            except Exception:  # noqa: BLE001
                name = ""
            if name in ("aiocqhttp", "qq", "onebot", "napcat", "llonebot"):
                return inst
        return None

    async def _send_private_direct(
        self, session_id: str, texts: list[str]
    ) -> SendReceipt | None:
        """绕过 ``context.send_message`` 的 umo 前缀匹配，直接让适配器发私聊。

        什么时候用：宿主返回 False（前缀对不上）或适配器静默丢掉时。
        走的是 OneBot 的 ``send_private_msg``；不通再试 ``send_msg``。
        """

        platform = str(session_id or "").split(":", 1)[0].strip()
        get_inst = getattr(self.plugin.context, "get_platform_inst", None)
        if platform and get_inst is not None:
            try:
                matched = get_inst(platform)
            except Exception:  # noqa: BLE001 - 查不到就继续走兜底
                matched = None
            if matched is not None:
                # 前缀能对上平台实例：宿主会投递，轮不到我们绕过它。
                # （适配器自己静默丢掉的情况由"再试群临时会话"那条路兜）
                return None
        hint = self.person_hint(session_id)
        uid = str(hint.get("user_id") or "") or self._umo_user_id(session_id)
        if not uid:
            return None
        inst = self._adapter_for_private(session_id)
        if inst is None:
            return None
        call = inst.bot.call_action
        sent: list[str] = []
        errors: list[str] = []
        for text in texts:
            payload = {"user_id": int(uid) if uid.isdigit() else uid,
                       "message": [{"type": "text", "data": {"text": str(text)}}]}
            result = None
            try:
                result = await call("send_private_msg", **payload)
            except Exception as exc:  # noqa: BLE001 - 换接口再试
                errors.append(f"send_private_msg: {type(exc).__name__}: {exc}")
                try:
                    result = await call(
                        "send_msg", message_type="private", **payload
                    )
                except Exception as exc2:  # noqa: BLE001 - 两条都不通
                    errors.append(f"send_msg: {type(exc2).__name__}: {exc2}")
                    break
            message_id = ""
            if isinstance(result, dict):
                message_id = str(result.get("message_id") or "")
            if message_id:
                sent.append(message_id)
        if not sent:
            if errors:
                self.plugin.logger.info(
                    "[virtual_world] 适配器直发私聊也没成：" + "；".join(errors)
                )
                self._direct_fail_notes[session_id] = "；".join(errors)
            return None
        self.plugin.logger.info(
            f"[virtual_world] 适配器直发私聊成功：{uid}（{len(sent)} 段）"
        )
        return SendReceipt(
            target=session_id,
            status=SEND_ACCEPTED,
            platform_message_ids=sent,
            segments=len(texts),
            sent_segments=len(sent),
        )

    async def send_report_text(self, session_id: str, text: str) -> SendReceipt:
        """一次汇报只调用一次原会话。异常不证明消息未投出，不能换通道再试。"""
        if self.blocked(session_id):
            return SendReceipt(target=session_id, status=SEND_FAILED, error='消息通道冷却中')
        try:
            result = await self.plugin.context.send_message(
                session_id, MessageChain(chain=[Plain(text=text)])
            )
        except Exception as exc:
            self.mark_failed(session_id, exc)
            return SendReceipt(target=session_id, status=SEND_UNKNOWN, error=type(exc).__name__)
        if result is False:
            return SendReceipt(target=session_id, status=SEND_FAILED, error='宿主未找到目标平台')
        ids = _result_message_ids(result)
        if result is not True and not ids:
            return SendReceipt(target=session_id, status=SEND_UNKNOWN, error='缺少宿主回执')
        self.mark_sent(session_id)
        return SendReceipt(target=session_id, status=SEND_ACCEPTED, platform_message_ids=ids, sent_segments=1)

    async def send_text(self, session_id: str, messages: list[str]) -> SendReceipt:
        texts = [m for m in messages if m and str(m).strip()]
        if not texts:
            return SendReceipt(
                target=session_id, status=SEND_FAILED, segments=0, error="没有要发的内容"
            )
        if self.blocked(session_id):
            # 刚失败过：直接放弃这一批，连平台都不碰
            return SendReceipt(
                target=session_id,
                status=SEND_FAILED,
                segments=len(texts),
                error="刚失败过，这一批不再尝试",
            )
        # 落点顺序（用户 m05766）：先看这个人是谁 -> 是不是好友。
        # 好友直接普通私聊；非好友（或问不到好友名单）才试"从共同群发起临时会话"，
        # 一个群不通就换下一个共同群，全不通才退回普通私聊。
        temp = None
        if not await self._looks_like_friend(session_id):
            temp = await self._send_temp_session(session_id, texts)
        if temp is not None:
            return temp
        # 一条消息一个消息链：平台侧才会显示成多条（分段回复）。
        # 全部塞进同一个 chain 的话，多数平台会拼成一条发出去。
        # 分段是分别投递的，所以"哪几段真的出去了"要分开记：
        # 否则"第一段成功、第二段失败"会被整批记成成功（计划 §5 A2）。
        sent_ids: list[str] = []
        sent_segments = 0
        error = ""
        operation_id = secrets.token_hex(16)
        segment_receipts = [{"segment_id": f"{operation_id}:{i}", "index": i, "status": SEND_FAILED} for i in range(len(texts))]
        for index, text in enumerate(texts):
            try:
                result = await self.plugin.context.send_message(
                    session_id, MessageChain(chain=[Plain(text=str(text))])
                )
            except Exception as exc:
                # 失败就失败：不重试、不补发，后面的几条也不再试（平台已经不通了）
                self.mark_failed(session_id, exc)
                error = f"{type(exc).__name__}: {exc}"
                break
            if result:
                sent_segments += 1
                ids = _result_message_ids(result)
                sent_ids.extend(ids)
                segment_receipts[index].update(status=SEND_ACCEPTED, platform_message_ids=ids)
            elif not error:
                error = f"第 {index + 1} 段平台没有接收"
            if index == len(texts) - 1:
                break  # 最后一条不用再等
            delay = self.plugin.typing_delay_for(text)
            if delay > 0:
                # 分段之间停一下，群里看起来像她在一句句打字
                await asyncio.sleep(delay)
        if not sent_segments and ":FriendMessage:" in str(session_id):
            # umo 前缀对不上任何平台实例时，`context.send_message()` 直接返回
            # False（消息压根没出去）。这时让适配器按 QQ 号直发一次。
            direct = await self._send_private_direct(session_id, texts)
            if direct is not None:
                self.mark_sent(session_id)
                return direct
            self.plugin.logger.warning(
                "[virtual_world] 私聊发不出去：umo=%s，已注册的平台=%s"
                % (session_id, self._platform_ids())
            )
        if not sent_segments and temp is None:
            # 好友名单可能问错（协议端拿不到名单、或临时会话权限更宽）：
            # 普通私聊被平台静默丢了，就再从共同群试一次（用户 m06694 的实测：
            # QQ 侧发起群临时会话是通的）。
            retry = await self._send_temp_session(session_id, texts)
            if retry is not None:
                if retry.sent_segments:
                    self.mark_sent(session_id)
                return retry
        if sent_segments:
            self.mark_sent(session_id)
        partial = 0 < sent_segments < len(texts)
        base_error = error or "平台没有接收"
        if not sent_segments:
            direct_note = self._direct_fail_notes.pop(session_id, "")
            if direct_note:
                base_error = f"{base_error}（适配器直发：{direct_note}）"
            temp_note = self._temp_fail_notes.pop(session_id, "")
            if temp_note:
                base_error = f"{base_error}（群临时会话：{temp_note}）"
        return SendReceipt(
            target=session_id,
            status=SEND_ACCEPTED if sent_segments else SEND_FAILED,
            platform_message_ids=sent_ids,
            error="" if sent_segments and not partial else base_error,
            segments=len(texts),
            sent_segments=sent_segments,
            partial=partial,
            operation_id=operation_id,
            segment_receipts=segment_receipts,
        )

    async def send_images(self, session_id: str, images: list[str]) -> SendReceipt:
        """把工具 / 指令生成出来的图片发到会话里。

        多张图放**同一条消息**：群里显示成一组，不会被拆成刷屏的连发。
        地址可以是 http、file://、base64://，AstrBot 发送时会自己转成平台要的格式。
        """

        refs = _sendable_images(images)
        if not refs:
            return SendReceipt(
                target=session_id, status=SEND_FAILED, segments=0, error="没有可发送的图片"
            )
        if self.blocked(session_id):
            # 刚失败过：连同图片一起放弃这一批
            return SendReceipt(
                target=session_id,
                status=SEND_FAILED,
                segments=1,
                attachments=len(refs),
                error="刚失败过，这一批不再尝试",
            )
        chain = [Image(file=ref) for ref in refs]
        try:
            result = await self.plugin.context.send_message(
                session_id, MessageChain(chain=chain)
            )
        except Exception as exc:
            self.mark_failed(session_id, exc)
            return SendReceipt(
                target=session_id,
                status=SEND_UNKNOWN,
                segments=1,
                attachments=len(refs),
                error=f"{type(exc).__name__}: {exc}",
            )
        if result:
            self.mark_sent(session_id)
        return SendReceipt(
            target=session_id,
            status=SEND_ACCEPTED if result else SEND_UNKNOWN if result is None else SEND_FAILED,
            platform_message_ids=_result_message_ids(result),
            error="" if result else "平台没有接收这批图片",
            segments=1,
            sent_segments=1 if result else 0,
            attachments=len(refs),
        )

    def _voice_needs_file(self, session_id: str, ref: str) -> bool:
        # OneBot's Record serializer converts compressed local audio to WAV with ffmpeg.
        # Choose the file route before submitting anything if conversion is unavailable.
        if not ref.lower().endswith(('.mp3', '.ogg', '.flac')) or not Path(ref).is_absolute():
            return False
        platform = session_id.partition(':')[0]
        try:
            name = self.plugin.context.get_platform_inst(platform).meta().name
        except (AttributeError, KeyError):
            name = platform
        return name == 'aiocqhttp' and not shutil.which('ffmpeg')

    async def send_record(self, session_id: str, audios: list[str]) -> SendReceipt:
        """把语音发到会话里（合成语音的工具 / 指令走这条路，用户 m20677）。

        一条消息一条语音；平台不认 ``Record`` 时退成"当文件发"，至少内容还能听到。
        """

        refs = [str(item or "").strip() for item in (audios or [])]
        refs = [item for item in refs if item]
        if not refs:
            return SendReceipt(
                target=session_id, status=SEND_FAILED, segments=0, error="没有可发送的语音"
            )
        if self.blocked(session_id):
            return SendReceipt(
                target=session_id,
                status=SEND_FAILED,
                segments=1,
                attachments=len(refs),
                error="刚失败过，这一批不再尝试",
            )
        sent = 0
        ids: list[str] = []
        error = ""
        for ref in refs:
            result = False
            if not self._voice_needs_file(session_id, ref):
                chain = MessageChain(chain=[Record(file=ref)])
                try:
                    result = await self.plugin.context.send_message(session_id, chain)
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    result = None
            if result is None:
                # 可能已经投出；回执丢失时不能再以文件形式重复投递。
                return SendReceipt(target=session_id, status=SEND_UNKNOWN, attachments=len(refs),
                                   segments=len(refs), sent_segments=sent, error=error or '缺少语音回执')
            if not result:
                # 仅在尚未提交或明确未受理时退成文件。
                fallback = await self.send_file(session_id, ref)
                if fallback.status == SEND_UNKNOWN:
                    return fallback
                if getattr(fallback, "status", "") == SEND_ACCEPTED:
                    sent += 1
                else:
                    error = error or str(getattr(fallback, "error", "") or "平台没有接收这段语音")
                continue
            sent += 1
            ids.extend(_result_message_ids(result))
        if sent:
            self.mark_sent(session_id)
        return SendReceipt(
            target=session_id,
            status=SEND_ACCEPTED if sent else SEND_FAILED,
            platform_message_ids=ids,
            error="" if sent else (error or "平台没有接收这段语音"),
            segments=len(refs),
            sent_segments=sent,
            attachments=len(refs),
        )

    async def send_file(
        self, session_id: str, path: str, *, name: str = "", mime: str = ""
    ) -> SendReceipt:
        """把**一个本机文件**当附件发出去（B4 生成的产物走这条路）。

        契约见 ``core/ports.py:MessagePort.send_file``。这里做三件事：
        路径与存在性先自己查（不存在就如实回失败，绝不发空消息）、文件名/类型按需补齐、
        返回值与 :meth:`send_images` 同一套口径（accepted 不等于 delivered）。
        """

        target = str(path or "").strip()
        if not target:
            return SendReceipt(target=session_id, status=SEND_FAILED, segments=0, error="没有给文件路径")
        candidate = Path(target)
        try:
            is_file = candidate.is_file()
        except OSError:
            is_file = False
        if not is_file:
            return SendReceipt(
                target=session_id,
                status=SEND_FAILED,
                segments=1,
                error=f"文件不在了：{candidate.name}",
            )
        shown = str(name or "").strip() or candidate.name
        kind = str(mime or "").strip() or _guess_mime(shown)
        if self.blocked(session_id):
            return SendReceipt(
                target=session_id,
                status=SEND_FAILED,
                segments=1,
                attachments=1,
                error="刚失败过，这一批不再尝试",
            )
        chain = [File(name=shown, file=str(candidate), url="")]
        try:
            result = await self.plugin.context.send_message(
                session_id, MessageChain(chain=chain)
            )
        except Exception as exc:  # 平台拒绝、路径不可读、协议不支持……都从这里出来
            self.mark_failed(session_id, exc)
            return SendReceipt(
                target=session_id,
                status=SEND_UNKNOWN,
                segments=1,
                attachments=1,
                error=f"{type(exc).__name__}: {exc}",
            )
        if result:
            self.mark_sent(session_id)
        return SendReceipt(
            target=session_id,
            status=SEND_ACCEPTED if result else SEND_UNKNOWN if result is None else SEND_FAILED,
            platform_message_ids=_result_message_ids(result),
            error="" if result else "平台没有接收这个文件",
            segments=1,
            sent_segments=1 if result else 0,
            attachments=1,
        )

    async def set_group_card(self, session_id: str, card: str) -> CardResult:
        """设置群名片。只有 aiocqhttp（OneBot）这类支持 call_action 的平台才生效。"""

        if not card:
            return CardResult(ok=False, reason="算出来的名片是空的")
        if ":GroupMessage:" not in session_id:
            return CardResult(ok=False, reason="这不是群聊，没有群名片")
        event = self.plugin.last_event(session_id)
        if event is None:
            # 这个群还没来过消息时，拿别处收到过的事件取机器人句柄也行——
            # 句柄是同一个 Bot，真正决定改哪个群的还是上面的 session_id。
            event = self.plugin.last_event_any()
        if event is None:
            return CardResult(ok=False, reason="还没收到过这个群的消息，拿不到机器人句柄")
        bot = getattr(event, "bot", None)
        if bot is None or not hasattr(bot, "call_action"):
            return CardResult(ok=False, reason="当前平台不支持改群名片（需要 OneBot/aiocqhttp）")
        group_id = session_id.split(":")[-1]
        self_id = event.get_self_id()
        try:
            await bot.call_action(
                "set_group_card",
                group_id=int(group_id) if str(group_id).isdigit() else group_id,
                user_id=int(self_id) if str(self_id).isdigit() else self_id,
                card=card,
            )
            return CardResult(ok=True, card=card)
        except Exception as exc:
            # 常见原因：机器人不是群管理/群主、群号不对、协议端不支持这个接口
            # 退避由引擎负责，这里只留 debug 日志，避免协议端挂掉时每分钟刷一条
            self.plugin.logger.debug(f"[virtual_world] 设置群名片失败：{exc}")
            return CardResult(ok=False, reason=f"平台拒绝了：{exc}", card=card)

    async def fetch_group_card(self, session_id: str) -> str:
        """读她当前在群里的名片，用作"原名"的兜底。"""

        if ":GroupMessage:" not in session_id:
            return ""
        event = self.plugin.last_event(session_id)
        if event is None:
            return ""
        bot = getattr(event, "bot", None)
        if bot is None or not hasattr(bot, "call_action"):
            return ""
        group_id = session_id.split(":")[-1]
        self_id = event.get_self_id()
        try:
            info = await bot.call_action(
                "get_group_member_info",
                group_id=int(group_id) if str(group_id).isdigit() else group_id,
                user_id=int(self_id) if str(self_id).isdigit() else self_id,
                no_cache=True,
            )
        except Exception as exc:
            self.plugin.logger.debug(f"[virtual_world] 读取群名片失败：{exc}")
            return ""
        if not isinstance(info, dict):
            return ""
        return str(info.get("card") or info.get("nickname") or "").strip()

    async def poke(self, session_id: str, user_id: str) -> PokeResult:
        """戳一戳某个人。

        群聊和私聊走的是**两条不同的路**：

        - **群聊**：先发 OneBot 的 ``poke`` 消息段（群里的标准做法），不通再退到
          ``send_poke`` / ``group_poke`` 接口；
        - **私聊**：``poke`` 消息段是给群聊用的，私聊里发出去客户端会显示成一个认不出的
          占位（红叉破图），所以这里**不试消息段**，直接调 ``friend_poke``。

        每次都会把"走了哪条路"记进 ``PokeResult.route``：两条都不通就把原因带回去，
        她会退化成一句话说，而日志里要能看出究竟是为什么。
        """

        target = str(user_id or "").strip()
        if not target:
            return PokeResult(False, "没有指定要戳谁")
        if self.blocked(session_id):
            return PokeResult(False, "上一次发送失败，正在冷却")
        group_id = ""
        parts = str(session_id).split(":")
        if len(parts) >= 3 and "group" in parts[1].lower():
            group_id = parts[-1]
        errors: list[str] = []
        # 路线一：消息段。**只在群聊用**——私聊里这个段协议端不认。
        if group_id:
            try:
                from astrbot.api.message_components import Poke

                await self.plugin.context.send_message(
                    session_id, MessageChain(chain=[Poke(id=target)])
                )
                return PokeResult(True, route="poke 消息段")
            except Exception as exc:
                errors.append(f"消息段：{type(exc).__name__}: {exc}")
        # 路线二：直接调协议端接口（私聊只有这一条：friend_poke）
        event = getattr(self.plugin, "_last_events", {}).get(session_id)
        bot = getattr(event, "bot", None)
        if bot is not None:
            payload: dict[str, Any] = {
                "user_id": int(target) if target.isdigit() else target
            }
            if group_id.isdigit():
                payload["group_id"] = int(group_id)
            names = (
                ("send_poke", "group_poke")
                if group_id
                else ("friend_poke", "send_poke")
            )
            for name in names:
                try:
                    await bot.call_action(name, **payload)
                    return PokeResult(True, route=name)
                except Exception as exc:
                    errors.append(f"{name}：{type(exc).__name__}: {exc}")
        else:
            errors.append("拿不到协议端连接（这条会话还没收到过消息）")
        return PokeResult(False, "；".join(errors) or "没有可用的戳一戳通道")

    async def recall_message(self, session_id: str, message_id: str) -> bool:
        """尝试撤回机器人刚发出的一条消息（OneBot delete_msg；不支持时返回 False）。"""

        mid = str(message_id or "").strip()
        if not mid:
            return False
        event = self.plugin.last_event(session_id) or self.plugin.last_event_any()
        bot = getattr(event, "bot", None) if event is not None else None
        if bot is None or not hasattr(bot, "call_action"):
            return False
        try:
            payload_id: Any = int(mid) if mid.isdigit() else mid
            await bot.call_action("delete_msg", message_id=payload_id)
            return True
        except Exception as exc:
            self.plugin.logger.debug(f"[virtual_world] 撤回消息失败：{exc}")
            return False
