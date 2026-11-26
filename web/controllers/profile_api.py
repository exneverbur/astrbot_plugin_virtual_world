"""通讯录人物画像、QQ 头像、事实/关系/好感/记仇与临时会话管理控制器。"""

from __future__ import annotations

from typing import Any
from ...protocol import AVATAR_MAX_BYTES
from ...protocol import AVATAR_TTL
from ...protocol import AVATAR_URL
from astrbot.api.web import error_response
from astrbot.api.web import json_response
from astrbot.api.web import request
import asyncio
import base64
import time

from .base import BaseController, _main_override


class ProfileController(BaseController):
    def _profile_scope(self, value: Any) -> str:
        return self._scope(value)

    async def _profile_person_payload(self, session_id: str, user_id: str) -> dict[str, Any]:
        """一个人的完整画像：字段 + 事实 + 关系（含历史与"他自称"）+ 好感日志。"""

        store = getattr(self.engine, "profiles", None)
        payload: dict[str, Any] = {"session": session_id, "user_id": user_id}
        if store is None:
            return payload
        payload["person"] = self.engine.person_payload(session_id, user_id)
        payload["facts"] = store.facts(session_id, user_id, statuses=["active", "candidate", "past"])
        # 垫底的"陌生人"和同类里被顶掉的旧关系都不往外露（老数据靠这一层收干净）
        bonds = store.visible_bonds(session_id, user_id)
        for item in bonds:
            item["since_text"] = self.engine._date_text(item.get("since"))
            item["until_text"] = self.engine._date_text(item.get("until"))
        payload["bonds"] = bonds
        payload["affinity_logs"] = store.affinity_logs(session_id, user_id, limit=50)
        # 「她想不想这个人」：通讯录里一眼能看到，不用去状态页翻
        state = await self.engine.load_state(session_id, cold_start=False)
        # 「她记着他一笔账」：记的账是分人的，这里只回这个人的那条
        grudge = self.engine.grudge_for(state, user_id)
        payload["grudge"] = (
            {
                **grudge,
                "at_text": self.engine._date_text(grudge.get("at")),
                "until_text": self.engine._date_text(grudge.get("until")),
                "days": max(
                    0.0,
                    (self.engine._now() - float(grudge.get("at") or 0.0)) / 86400.0,
                ),
            }
            if grudge
            else None
        )
        # 「她自己记着的事」：只列跟这个人相关的（没写对谁的就是她自己的打算）
        payload["own_topics"] = [
            dict(item)
            for item in (state.own_topics or [])
            if isinstance(item, dict)
            and str(item.get("who") or "") in ("", user_id)
        ]
        overview = self.engine.miss_overview(state)
        payload["miss"] = next(
            (item for item in overview.get("people", []) if item.get("user_id") == user_id),
            {
                "user_id": user_id,
                "value": 0.0,
                "waiting": False,
                "ready_in_minutes": 0,
                "will_reach_out": False,
            },
        )
        payload["miss_threshold"] = overview.get("threshold")
        config = self.engine.world.profile
        payload["bonds_config"] = [
            {
                "name": bond.name,
                "slot": bond.slot,
                "group": bond.group,
                "cap": bond.cap,
                "unique": bool(bond.unique),
                "negative": bool(bond.negative),
                "aliases": list(bond.aliases or []),
            }
            for bond in config.bonds
        ]
        payload["levels_config"] = [
            {
                "name": level.name,
                "min_affinity": level.min_affinity,
                "max_affinity": level.max_affinity,
                "deny": [store.action_label(item) for item in (level.deny or [])],
                "prompt": level.prompt,
            }
            for level in config.levels
        ]
        return payload

    @staticmethod
    def _qq_avatar_sync(qq: str) -> str:
        """同步取一张 QQ 头像，转成 ``data:`` URL（取不到就是空串）。

        放在线程里跑：这是纯网络 IO，别占事件循环（用户 m13421）。
        """

        import urllib.request

        request_obj = urllib.request.Request(
            AVATAR_URL.format(qq=qq),
            headers={"User-Agent": "Mozilla/5.0 (VirtualWorld avatar fetch)"},
        )
        with urllib.request.urlopen(request_obj, timeout=6) as response:
            raw = response.read(AVATAR_MAX_BYTES + 1)
            content_type = str(response.headers.get("Content-Type") or "image/jpeg")
        if not raw or len(raw) > AVATAR_MAX_BYTES:
            return ""
        if not content_type.startswith("image/"):
            content_type = "image/jpeg"
        return f"data:{content_type};base64,{base64.b64encode(raw).decode('ascii')}"

    async def _qq_avatar(self, qq: str) -> str:
        """带缓存的头像读取：号码不合法、或网络不给就直接空串，不抛。"""

        qq = str(qq or "").strip()
        if not (qq.isdigit() and 5 <= len(qq) <= 12):
            return ""
        stamp = time.time()
        cached = self._avatars.get(qq)
        if cached and stamp - cached[0] < AVATAR_TTL:
            return cached[1]
        try:
            data = await asyncio.wait_for(
                asyncio.to_thread(self._qq_avatar_sync, qq), timeout=8.0
            )
        except Exception:  # noqa: BLE001 - 头像只是装饰，失败就算了
            data = ""
        if data:
            self._avatars[qq] = (stamp, data)
            if len(self._avatars) > 200:
                for key, _ in sorted(self._avatars.items(), key=lambda item: item[1][0])[:50]:
                    self._avatars.pop(key, None)
        return data

    async def api_avatars(self):
        """一次要一批头像：通讯录渲染完再补图，别让列表等网络。"""

        guard = self._guard()
        if guard is not None:
            return guard
        body = await request.json(default={}) or {}
        raw = body.get("qqs") if isinstance(body, dict) else None
        if not isinstance(raw, list):
            return error_response("需要 qqs 列表")
        wanted: list[str] = []
        for item in raw[:24]:
            qq = str(item or "").strip()
            if qq.isdigit() and 5 <= len(qq) <= 12 and qq not in wanted:
                wanted.append(qq)
        results = await asyncio.gather(*(self._qq_avatar(qq) for qq in wanted))
        return json_response(
            {"ok": True, "avatars": {qq: url for qq, url in zip(wanted, results) if url}}
        )

    async def api_profile_people(self):
        """通讯录列表：这个人叫啥、什么关系、好感多少、最近说过话没有。"""

        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._profile_scope(request.query.get("session", ""))
        if not session_id:
            return error_response("缺少 session 参数")
        store = getattr(self.engine, "profiles", None)
        if store is None:
            return json_response({"people": [], "enabled": False})
        people: list[dict[str, Any]] = []
        for row in store.list_people(session_id, limit=200):
            user_id = str(row.get("user_id") or "")
            view = store.view(session_id, user_id)
            if view is None:
                continue
            people.append(
                {
                    "user_id": user_id,
                    "name": view.name,
                    "qq_name": view.qq_name,
                    # 在哪些群/私聊、各叫什么（用户 m14014：跨群昵称要能对上同一个人）
                    "cards": {
                        str(sid): str(card)
                        for sid, card in dict(view.cards or {}).items()
                        if str(card)
                    },
                    "affinity": view.affinity,
                    "level": view.level.name,
                    "bonds": list(view.affinities),
                    "claims": [str(item.get("type") or "") for item in view.claims],
                    "digest": row.get("digest") or "",
                    "message_count": int(row.get("message_count") or 0),
                    "last_seen_at": float(row.get("last_seen_at") or 0.0),
                    "first_seen_at": float(row.get("first_seen_at") or 0.0),
                    "days": len(
                        [
                            item
                            for item in ((row.get("payload") or {}).get("days") or [])
                            if str(item)
                        ]
                    ),
                }
            )
        return json_response(
            {
                "people": people,
                "enabled": bool(self.engine.world.profile.enabled),
                "consolidate_enabled": bool(
                    self.engine.world.profile.consolidate_enabled
                ),
                "digest_limit": int(self.engine.world.profile.digest_limit),
            }
        )

    async def api_profile_person(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._profile_scope(
            payload.get("session") or request.query.get("session", "")
        )
        user_id = str(payload.get("user_id") or request.query.get("user_id", "") or "")
        if not session_id or not user_id:
            return error_response("缺少 session 或 user_id 参数")
        store = getattr(self.engine, "profiles", None)
        if store is None:
            return error_response("画像功能还没就绪")
        method = str(getattr(request, "method", "") or "").upper()
        if method == "POST" or str(request.query.get("_method", "")).upper() == "POST":
            if "note" in payload:
                store.set_note(session_id, user_id, str(payload.get("note") or ""))
            call_me = str(payload.get("call_me") or "").strip()
            call_him = str(payload.get("call_him") or "").strip()
            if call_me or call_him:
                result = store.set_call_names(
                    session_id,
                    user_id,
                    call_me=call_me,
                    call_him=call_him,
                    explicit=True,
                )
                if result.get("rejected"):
                    reason = result["rejected"][0].get("reason") or "这个称呼不能用"
                    return error_response(reason)
            if "digest" in payload:
                store.set_digest(session_id, user_id, str(payload.get("digest") or ""))
        return json_response(await self._profile_person_payload(session_id, user_id))

    async def api_profile_fact(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._profile_scope(payload.get("session"))
        user_id = str(payload.get("user_id") or "")
        action = str(payload.get("action") or "add")
        store = getattr(self.engine, "profiles", None)
        if store is None or not session_id or not user_id:
            return error_response("缺少参数")
        db = store.db
        group_id = store.group_key(session_id)
        if action == "add":
            result = store.note_fact(
                session_id,
                user_id,
                text=str(payload.get("text") or ""),
                kind=str(payload.get("kind") or "other"),
                evidence=str(payload.get("evidence") or "主人手动加的"),
                context=str(payload.get("context") or ""),
                confidence=1.0,
                status=str(payload.get("status") or "active"),
                pinned=bool(payload.get("pinned")),
            )
            if not result.get("ok"):
                return error_response(str(result.get("reason") or "没记下来"))
        elif action == "update":
            fact_id = int(payload.get("id") or 0)
            if not fact_id:
                return error_response("缺少 id")
            db.update_user_fact(
                fact_id=fact_id,
                text=str(payload.get("text")) if "text" in payload else None,
                kind=str(payload.get("kind")) if "kind" in payload else None,
                status=str(payload.get("status")) if "status" in payload else None,
                pinned=bool(payload["pinned"]) if "pinned" in payload else None,
            )
        elif action == "delete":
            db.delete_user_fact(fact_id=int(payload.get("id") or 0))
        else:
            return error_response("不认识的操作")
        return json_response(
            {
                "ok": True,
                "facts": db.list_user_facts(group_id=group_id, user_id=user_id),
                "person": self.engine.person_payload(session_id, user_id),
            }
        )

    async def api_profile_bond(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._profile_scope(payload.get("session"))
        user_id = str(payload.get("user_id") or "")
        action = str(payload.get("action") or "note")
        store = getattr(self.engine, "profiles", None)
        if store is None or not session_id or not user_id:
            return error_response("缺少参数")
        if action == "note":
            result = store.note_bond(
                session_id,
                user_id,
                type=str(payload.get("type") or ""),
                evidence=str(payload.get("evidence") or "主人手动设的"),
                confidence=1.0,
                asserted_by=str(payload.get("asserted_by") or "她的判断"),
                policy=str(payload.get("policy") or ""),
            )
            if not result.get("ok"):
                return error_response(str(result.get("reason") or "没记下来"))
        elif action == "close":
            store.close_bond(session_id, user_id, bond_id=int(payload.get("id") or 0))
        elif action == "accept":
            result = store.accept_claim(
                session_id,
                user_id,
                bond_id=int(payload.get("id") or 0),
                policy=str(payload.get("policy") or ""),
            )
            if not result.get("ok"):
                return error_response(str(result.get("reason") or "认不下来"))
        elif action == "delete":
            store.db.delete_user_bond(bond_id=int(payload.get("id") or 0))
        else:
            return error_response("不认识的操作")
        return json_response(
            {
                "ok": True,
                "person": self.engine.person_payload(session_id, user_id),
            }
        )

    async def api_profile_affinity(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._profile_scope(payload.get("session"))
        user_id = str(payload.get("user_id") or "")
        store = getattr(self.engine, "profiles", None)
        if store is None or not session_id or not user_id:
            return error_response("缺少参数")
        if "value" in payload:
            row = store.profile(session_id, user_id)
            before = float((row or {}).get("affinity") or 0.0)
            delta = float(payload.get("value") or 0.0) - before
        else:
            delta = float(payload.get("delta") or 0.0)
        result = store.adjust_affinity(
            session_id,
            user_id,
            delta,
            reason=str(payload.get("reason") or "主人调的"),
            source="manual",
        )
        if not result.get("ok"):
            return error_response(str(result.get("reason") or "没改成"))
        return json_response(
            {
                "ok": True,
                "affinity": result.get("value"),
                "person": self.engine.person_payload(session_id, user_id),
            }
        )

    async def api_profile_grudge(self):
        """通讯录里手动管她记着的账：加一笔 / 算了 / 删掉。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._profile_scope(payload.get("session"))
        user_id = str(payload.get("user_id") or "")
        action = str(payload.get("action") or "add")
        if not session_id or not user_id:
            return error_response("缺少参数")
        async with self.engine.session_state(session_id) as state:
            if action == "add":
                reason = str(payload.get("reason") or payload.get("text") or "").strip()
                if not reason:
                    return error_response("写一句她记着的事")
                ok = self.engine.note_grudge(
                    state,
                    reason,
                    user_id=user_id,
                    session_id=session_id,
                    # 手动加的不吃"每天最多一笔"那道闸（那是拦模型的）
                    force=True,
                )
                if not ok:
                    return error_response("这笔账没能记下来（记仇关着吗？）")
            elif action == "resolve":
                self.engine.resolve_grudge(state, user_id=user_id)
            elif action == "delete":
                state.grudges = [
                    item
                    for item in (state.grudges or [])
                    if not (
                        isinstance(item, dict)
                        and str(item.get("user_id") or "") == user_id
                    )
                ]
            else:
                return error_response("不认识的操作")
        return json_response(await self._profile_person_payload(session_id, user_id))

    async def api_profile_forget(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._profile_scope(payload.get("session"))
        user_id = str(payload.get("user_id") or "")
        store = getattr(self.engine, "profiles", None)
        if store is None or not session_id or not user_id:
            return error_response("缺少参数")
        removed = store.db.delete_user_profile(
            group_id=store.group_key(session_id), user_id=user_id
        )
        return json_response({"ok": True, "removed": removed})

    async def api_profile_forget_all(self):
        """通讯录上方那个「清空」：把这个会话组里她认识的人全忘掉。

        只删这个 group_key 下的画像 / 事实 / 关系 / 好感日志；世界配置里的
        关系档位（profile.bonds）和会话白名单都不动。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._profile_scope(payload.get("session"))
        store = getattr(self.engine, "profiles", None)
        if store is None or not session_id:
            return error_response("缺少参数")
        group_id = store.group_key(session_id)
        people = store.list_people(session_id, limit=5000)
        removed = 0
        forgotten = 0
        for item in people:
            user_id = str(item.get("user_id") or "")
            if not user_id:
                continue
            removed += int(
                store.db.delete_user_profile(group_id=group_id, user_id=user_id) or 0
            )
            forgotten += 1
        # 她"今天还能主动找几个人"的额度也跟着清，免得留下没人认领的计数
        store.drop_daily_people(group_id)
        return json_response({"ok": True, "people": forgotten, "removed": removed})

    async def api_profile_consolidate(self):
        """立刻整理一次（编辑器上的"现在整理一次"）：消化这段时间的经历。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._profile_scope(payload.get("session"))
        if not session_id:
            return error_response("缺少 session 参数")
        mode = str(payload.get("mode") or "full")
        dry_run = bool(payload.get("dry_run"))
        state_key = self.engine.state_key(session_id)
        async with self.engine.session_state(state_key) as state:
            result = await self.engine.consolidate_now(
                state, mode=mode, dry_run=dry_run
            )
        if result is None:
            return error_response("整理没跑起来：先确认「睡眠整理模型」可用")
        if not result.get("ok"):
            return json_response({"ok": False, "note": result.get("note") or "没整理出东西"})
        return json_response(result)

    async def api_temp_sessions(self):
        """临时会话列表（用户 m00001 需求 12）：活跃 / 已结束 / 已归档。

        只读一张表：``state`` 决定分到哪一栏，``archived`` 决定要不要默认收起来。
        摘要与来源都在行里，编辑器不再二次查询。
        """

        try:
            rows = list(
                await self.engine.db.call("list_temp_sessions", limit=1000) or []
            )
        except Exception as exc:  # noqa: BLE001 - 打不开就回空表，别让页面报错
            self.logger.debug(f"[virtual_world] 临时会话列表没读出来：{exc}")
            rows = []
        items: list[dict[str, Any]] = []
        for row in rows:
            try:
                item = dict(row)
            except Exception:  # noqa: BLE001
                continue
            items.append(
                {
                    "umo": str(item.get("umo") or ""),
                    "origin": str(item.get("origin") or ""),
                    "source": str(item.get("source") or "private"),
                    "state": str(item.get("state") or "ended"),
                    "created_at": int(item.get("created_at") or 0),
                    "expires_at": int(item.get("expires_at") or 0),
                    "rounds": int(item.get("rounds") or 0),
                    "ended_at": int(item.get("ended_at") or 0),
                    "end_reason": str(item.get("end_reason") or ""),
                    "summary": str(item.get("summary") or ""),
                    "relation_at_end": str(item.get("relation_at_end") or ""),
                    "archived": bool(int(item.get("archived") or 0)),
                }
            )
        cfg = getattr(self.engine.world, "temp_session", None)
        return json_response(
            {
                "ok": True,
                "items": items,
                "config": {
                    "enabled": bool(getattr(cfg, "enabled", True)),
                    "ttl_minutes": int(getattr(cfg, "ttl_minutes", 30) or 0),
                    "max_rounds": int(getattr(cfg, "max_rounds", 20) or 0),
                    "familiar_keep": bool(getattr(cfg, "familiar_keep", True)),
                    "familiar_level": int(getattr(cfg, "familiar_level", 4) or 0),
                    "group_temp": bool(getattr(cfg, "group_temp", True)),
                },
            }
        )

    async def api_temp_session_archive(self):
        """归档 / 恢复一条临时会话（body: ``umo``、``archived``）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        umo = str(payload.get("umo") or "").strip()
        if not umo:
            return error_response("umo 不能为空")
        archived = bool(payload.get("archived", True))
        try:
            changed = await self.engine.db.call(
                "set_temp_session_archived", umo=umo, archived=archived
            )
        except Exception as exc:  # noqa: BLE001
            return error_response(f"归档没写进去：{exc}")
        if not changed:
            return error_response("没有这条临时会话")
        revived = 0
        if not archived:
            # 「恢复」不只是把 archived 抹掉（审查 H2-3）：ended / expired 的行还得
            # 清 state、把白名单那一行重新启用，否则恢复完照样被吞。
            row = await self.engine.db.call("get_temp_session", umo=umo) or {}
            if str(row.get("state") or "") in ("ended", "expired"):
                self.store.add_session(
                    umo,
                    session_type="private",
                    temporary=True,
                    # 来源照原样带过去：空串 = 不知道（用户 m00001 追加需求）。
                    # 别折回 umo 自己——"自己指自己"是历史写法，会被当成无效来源。
                    temp_origin=str(row.get("origin") or ""),
                    temp_source=str(row.get("source") or "private"),
                    snapshot=True,
                )
                self.engine.reload_config()
                revived = await self._revive_temp_sessions([umo])
        # 内存镜像跟着改，页面不用等下一次热加载
        row = self.engine.temp_sessions.get(umo)
        if row is not None:
            row["archived"] = 1 if archived else 0
        return json_response(
            {
                "ok": True,
                "umo": umo,
                "archived": archived,
                "state": str(
                    (await self.engine.db.call("get_temp_session", umo=umo) or {}).get(
                        "state"
                    )
                    or ""
                ),
                "revived": revived,
            }
        )

    async def api_temp_session_release(self):
        """解除接管（审查 H2 / 需求 12）：body ``umo``。

        语义：这条临时会话置 ``released``、白名单里的 ``enabled`` 关掉并摘掉临时
        标记。之后这个 umo 的消息不再被她吞，回到宿主默认路由（其它插件 / 默认
        LLM 照常接）。摘要与轮数留着给编辑器看。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        umo = str(payload.get("umo") or "").strip()
        if not umo:
            return error_response("umo 不能为空")
        try:
            ok = await self.engine.release_temp_session(umo)
        except Exception as exc:  # noqa: BLE001
            return error_response(f"解除接管没写进去：{exc}")
        if not ok:
            return error_response("没有这条临时会话")
        return json_response({"ok": True, "umo": umo, "state": "released"})
