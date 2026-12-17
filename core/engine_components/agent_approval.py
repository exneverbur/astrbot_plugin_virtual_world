"""面向委托方的任务澄清、审批与续时决策。"""

from __future__ import annotations

from .. import agent_queue

import asyncio
import contextlib
import json
from typing import Any, Mapping
from .. import agent_tasks as agent_ledger
from ..agent_local_cli import LOCAL_EXECUTORS
from ..ports import SEND_ACCEPTED, SEND_DELIVERED, as_receipt
from .. import task_bridge
from .. import task_questions, agent_supervision as supervision
from .. import agent_tools as agent_policy
from ._base import TickOutcome
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .action_agent import ActionAgentSubsystem


def _agent_wait_ttl(self: ActionAgentSubsystem) -> float:
    """等待/暂缓最多挂多久（秒）。0 = 不设上限（靠取消或恢复收场）。"""

    try:
        return max(0.0, float(self._agent_number("wait_ttl_seconds", 900.0, float) or 0.0))
    except Exception:
        return 900.0


def _owner_approval_scopes(self: ActionAgentSubsystem, session_id: str) -> list[str]:
    """Owner identity is checked by the caller; this checks the channel boundary."""
    if not session_id or not self.is_enabled(session_id):
        return []
    if self.chat_is_group(session_id) or self.umo_kind(session_id) != "私聊":
        return [session_id]
    platform = session_id.partition(":")[0]
    return [session_id, *(sid for sid in self.member_sessions(session_id)
                          if sid.partition(":")[0] == platform and self.is_enabled(sid))]


async def consume_question_reply(
    self: ActionAgentSubsystem, session_id: str, user_id: str, text: str, *, now: float = 0.0, quote_id: str = '',
    message_id: str = '',
) -> dict[str, Any]:
    """Ask the persona about a bounded snapshot; only ledger CAS can grant authority."""
    body, sender = str(text or '').strip(), str(user_id or '').strip()
    owner = str(self.owner_user_id() or '').strip()
    if not body or not sender or not session_id or not self.is_enabled(session_id):
        return {'ok': False, 'reason': 'no_question'}
    stamp = float(now or self._now())
    scopes = self._owner_approval_scopes(session_id) if sender == owner else [session_id]
    key = (session_id, sender)
    pending = self.agent_executors.clarifications.pop(key, None)
    candidates = []
    for scope in scopes:
        for row in await self.db.call('list_open_questions', scope=scope, limit=100) or ():
            if (row.get('status') != task_questions.QUESTION_DELIVERED or row.get('asker') != sender
                    or row.get('scope') != scope):
                continue
            if 0 < float(row.get('expires_at') or 0) <= stamp:
                await self.db.call('expire_task_question', row['question_id'], now=stamp)
                continue
            approval = row.get('kind') == 'owner'
            if (approval and owner != sender) or (not approval and scope != session_id):
                continue
            task = await self.db.call('get_agent_task', row['task_id'])
            if not task or task.get('session_id') != scope:
                continue
            if agent_ledger.is_terminal(task) or 0 < float(task.get('expires_at') or 0) <= stamp:
                await self.db.call('expire_task_question', row['question_id'], now=stamp)
                continue
            expected = agent_ledger.TASK_WAITING_OWNER if approval else agent_ledger.TASK_WAITING_USER
            if task.get('status') != expected or row.get('task_revision') != task.get('revision'):
                continue
            cp = agent_ledger.checkpoint_of(task)
            if approval and cp.get('owner_question_id') != row['question_id']:
                continue
            target = json.loads(row['payload_json']).get('delivery_session', scope)
            candidates.append({**row, 'goal': cp.get('commission') or task.get('goal'), 'here': target == session_id})
    if getattr(self.agent_executors,'downloads',{}).get(key):
        from ..download_consent import respond
        download = await respond(self,session_id,sender,body,quote_id,message_id,bool(candidates))
        if download is not None:
            return download
    if not candidates:
        return {'ok': False, 'reason': 'no_question'}
    candidates.sort(key=lambda r: r['created_at'], reverse=True)
    snapshot = tuple((r['question_id'], r['task_revision']) for r in candidates)
    recent = []
    state = await self.load_state(session_id, cold_start=False)
    for row in self._chat_rows_for(state, session_id, only_here=True)[-6:]:
        if message_id and str(row.get('message_id') or '') == message_id and row.get('user_id') == sender:
            continue
        if not row.get('internal') and 0 <= stamp - float(row.get('at') or 0) < 300:
            recent.append({'speaker': 'self' if row.get('is_self') else
                           'sender' if row.get('user_id') == sender else 'other',
                           'text': str(row.get('text') or '')[:300], 'at': row['at']})
    # The inbound hook can already have recorded this very message.
    if not message_id and recent and recent[-1]['speaker'] == 'sender' and recent[-1]['text'] == body:
        recent.pop()
    continuation = None
    if (pending and pending['snapshot'] == snapshot and not quote_id
            and 0 <= stamp - pending['at'] <= 120 and not any(m['at'] > pending['at'] for m in recent)):
        continuation = pending['exchange']
    quoted = [row for row in candidates if quote_id and row['here'] and row.get('message_id') == quote_id]
    for r in candidates:
        at = float(r.get('updated_at') or r['created_at'])
        r['direct'] = r['here'] and (len(quoted) == 1 and quoted[0] is r if quote_id else
            len(candidates) == 1 and 0 <= stamp - at <= 120 and not pending
            and not any(m['at'] > at for m in recent))
    data = [{'index': i, 'goal': r['goal'], 'kind': r['kind'], 'asked_here': r['here'], 'direct': r['direct'],
             'question': task_questions.question_text(r), 'asked_at': r['created_at']}
            for i, r in enumerate(candidates)]
    result = await supervision.ask(self, session_id, 'reply', {
        'candidates': data, 'continuation': continuation, 'utterance': body,
        'recent': await supervision.chat_context(self, session_id, sender, state=state,
                                                 message=message_id, quote=quote_id)})
    if result.get('intent') == 'chat' and not result.get('items'):
        return {'ok': False, 'reason': 'unrelated'}
    choices = supervision.decisions(result, candidates, body, continuation)
    if quote_id and (len(quoted) != 1 or any(row is not quoted[0] for row, _, _ in choices)):
        choices = []
    if not choices:
        question = supervision.short(result.get('question'), 280) if result.get('intent') == 'clarify' else ''
        reply = {'ok': False, 'action': 'clarify', 'reason': question}
        decision = result.get('pending_decision')
        if question and not quote_id and not result.get('items') and decision in ('approve', 'deny') and len(body) <= 1000:
            reply['pending'] = {'snapshot': snapshot, 'at': stamp, 'exchange': {
                'utterance': body, 'question': question, 'decision': decision}}
        return reply
    results = []
    ack = supervision.short(result.get('ack'), 280)
    direct_denials = []
    for row, decision, quote in sorted(choices, key=lambda item: item[1] != 'deny'):
        tid, qid = row['task_id'], row['question_id']
        current = await self.db.call('get_agent_task', tid)
        processed = False
        if current and current.get('revision') == row['task_revision'] and self.is_enabled(session_id):
            if decision == 'answer':
                if current.get('status') == agent_ledger.TASK_WAITING_USER:
                    processed = (await self.resume_agent_task(
                        session_id, tid, answer=quote, reply_id=qid, reply_user=sender,
                    ))['ok']
            elif self.owner_user_id() == sender:
                inline = bool(ack and decision == 'deny' and current.get('session_id') == session_id)
                processed = (await self.owner_decide(
                    tid, approve=decision == 'approve', answer=quote, question_id=qid,
                    now=max(stamp, self._now()), reply_session=session_id, inline_notice=inline,
                ))['ok']
                if processed and inline:
                    direct_denials.append(tid)
        results.append({'ok': processed, 'task_id': tid, 'question_id': qid, 'decision': decision,
                        'resumed': processed and decision != 'deny'})
    ok = all(r['ok'] for r in results)
    if not ok:
        # 部分决策未生效，合并确认不能发；逐个报告已经取消的任务。
        for tid in direct_denials:
            stopped = await self.db.call('get_agent_task', tid)
            if stopped:
                self._queue_background_terminal_report(stopped, stopped['note'])
        direct_denials.clear()
    return {**results[0], 'ok': ok, 'results': results,
            'ack': ack, 'inline_denials': direct_denials,
            'action': 'answered' if results[0]['decision'] == 'answer' else 'owner_decision'}


async def agent_facts(self: ActionAgentSubsystem, session_id: str, *, need=('node', 'weather')) -> dict[str, str]:
    """VW 这一轮**确实知道**的事实（给"自己答"用；不知道就不写）。"""

    facts: dict[str, str] = {"session": str(session_id or "")}
    if 'node' in need:
        try:
            state = await self.load_state(session_id, cold_start=False)
            node = self.node(state.node_id)
            if node is not None:
                facts['node'] = str(node.name or node.id or '')
        except Exception:
            pass
    if 'weather' not in need:
        return facts
    try:
        weather = await self.weather_payload()
    except Exception:
        weather = {}
    if isinstance(weather, Mapping) and weather:
        text_bits = [
            str(weather.get("text") or ""),
            str(weather.get("temperature") or ""),
        ]
        joined = "，".join(bit for bit in text_bits if bit)
        if joined:
            facts["weather"] = joined[:60]
    return facts


def ask_user_settings(self: ActionAgentSubsystem) -> dict[str, Any]:
    """追问的开关与上限（世界配置为准；**默认开**）。"""

    agent = getattr(self.world, "agent", None)
    return {
        "enabled": bool(getattr(agent, "ask_user_enabled", True)),
        "max_per_task": max(0, int(getattr(agent, "ask_user_max_per_task", 3) or 0)),
    }


async def log_task_message(engine, session_id: str, message: str, receipt, *, reply: bool,
                           at: float = 0, message_id: str = '', inline_denials=()) -> None:
    """问答绕过普通回复管线。同窗口拒绝的简短确认就是终态回报，不再调模型说第二次。"""
    if isinstance(receipt, bool):
        receipt = as_receipt(receipt, target=session_id)
    status = getattr(receipt, 'status', 'unknown')
    sent = bool(message and status in (SEND_ACCEPTED, SEND_DELIVERED))
    stamp = at or engine._now()
    for tid in inline_denials:
        try:
            await engine.db.call('kv_put_if_absent', f'agent-terminal-report:{tid}', {
                'status': agent_ledger.TASK_CANCELLED, 'session_id': session_id,
                'report_status': 'accepted' if sent else status, 'review_status': 'notice',
                'attachment_status': 'not_sent', 'updated_at': stamp,
            })
        except Exception as exc:
            engine._log('warning', f'任务确认回执未登记：{type(exc).__name__}')
    if not sent:
        return

    async def remember():
        try:
            async with engine.session_state(session_id) as state:
                recorded = state.note_chat(
                    user_id='__self__', name=state.bot_current_nickname or state.bot_base_nickname or '你',
                    text=message, now=stamp, keep=engine.chat_history_limit(), is_self=True, origin=session_id,
                    message_id=next(iter(getattr(receipt, 'platform_message_ids', ()) or ()), ''),
                    event_id=getattr(receipt, 'operation_id', '') or '',
                )
                if recorded is not None:
                    state.note_reply(message, session_id=session_id, now=stamp)
                    engine.note_dialogue(state, text=message, is_self=True)
                    engine._tag_chat_origin(state, session_id, recorded)
                if reply and message_id:
                    keys = {m['event_key'] for m in state.recent_chat if not m.get('is_self') and m.get('event_key')
                            and m.get('message_id') == message_id and m.get('origin') == session_id}
                    if keys:
                        engine.mark_chat_replied(state, session_id, keys=keys)
        except Exception as exc:
            engine._log('warning', f'任务问答上下文未写入：{type(exc).__name__}')

    # 旧动作也可能从已加锁的 tick 内发问，不能在原调用栈重入同一把锁。
    if engine.lock(engine.state_key(session_id)).locked():
        jobs = getattr(engine, '_background_agent_reports', None)
        if jobs is None:
            jobs = engine._background_agent_reports = set()
        job = asyncio.create_task(remember(), name='vw-agent-remember')
        jobs.add(job)
        job.add_done_callback(jobs.discard)
    else:
        await remember()
    try:
        state = await engine.load_state(session_id, cold_start=False)
        await engine._log_event(state, 'reply' if reply else 'bot_message', {
            'messages': [message], 'send': {'status': status}, 'note': '任务问答',
        }, target=session_id, origin_session=session_id, silent=True)
    except Exception as exc:
        engine._log('warning', f'任务问答日志未写入：{type(exc).__name__}')


async def _ask_user_question(
    self: ActionAgentSubsystem,
    *,
    session_id: str,
    task: Mapping[str, Any],
    question: str,
    kind: str = "info",
    checkpoint: Mapping[str, Any] | None = None,
    now: float = 0.0,
    asker: str = "",
    question_id: str = "",
) -> dict[str, Any]:
    """登记 + 真的发一句问题，并把**真实回执**记下来（P2-2）。

    发不出去就是没问成：返回 ``ok=False``，由调用方退回 defer——绝不假装"已经问了"。
    """

    stamp = float(now or self._now())
    task_id = str(task.get("task_id") or "")
    question_id = str(question_id or task_questions.new_question_id(int(stamp * 1000)))
    target = session_id
    if kind == 'owner':
        if not asker or asker != self.owner_user_id() or session_id != task.get('session_id'):
            return {'ok': False, 'reason': '审批对象不匹配'}
        private = [sid for sid in self.member_sessions(session_id)
                   if not self.chat_is_group(sid) and self.umo_kind(sid) == '私聊'
                   and self.delivery_usable(sid) and session_id in self._owner_approval_scopes(sid)
                   and (sid.split(':', 2)[-1] == asker or (
                       sid.startswith('webchat:') and sid.split(':', 2)[-1].split('!')[0:2] == ['webchat', asker]))]
        cp = agent_ledger.checkpoint_of(task)
        extension = cp.get('wait_kind') == 'execution_extension'
        brief = agent_ledger.brief_from_row(task)
        tool_count = len(brief.tools) if brief and brief.tools else 0
        supervision_data = cp.get('supervision') or {}
        high_risk = supervision_data.get('high_risk_tools') or ()
        route = await supervision.ask(self, session_id, 'route', {
            'goal': (cp.get('commission') or question) if extension else question,
            'private_available': len(private) == 1, 'group': self.chat_is_group(session_id),
            'recent': await supervision.chat_context(self, session_id, asker, participants=True, limit=10),
            'extension': extension, **({} if extension else {'tool_count': tool_count, 'risks': list(high_risk)}),
        })
        if route.get('channel') not in ('origin', 'private'):
            return {'ok': False, 'reason': '未能确认审批提问的位置，保持暂停，不默认公开'}
        if route.get('channel') == 'private':
            if len(private) != 1:
                return {'ok': False, 'reason': '无法唯一确认同组主人私聊，不改投公开会话'}
            target = private[0]
        if (0 < float(task.get('expires_at') or 0) <= self._now()
                or asker != self.owner_user_id() or not self.delivery_usable(target)
                or session_id not in self._owner_approval_scopes(target)):
            return {'ok': False, 'reason': '审批会话已不可用'}
        intro = supervision.short(route.get('question'), 240)
        if not intro:
            return {'ok': False, 'reason': '未取得有效请示内容'}
        kind_id = agent_ledger.executor_id_of(task)
        if kind_id in LOCAL_EXECUTORS:
            mode = {'read-only': '只读', 'workspace-write': '标准工作区',
                    'danger-full-access': '完全访问'}.get(cp.get('permission'), '历史配置')
            scope = f'{kind_id.upper()} · {mode}（高风险）'
        elif extension:
            scope = '沿用原高风险权限' if high_risk or supervision_data.get('risk') == 'high' else ''
        else:
            high = set(high_risk)
            names = [agent_policy.TOOL_CATALOG_META.get(name, {}).get('label', name)
                     + ('（高风险）' if name in high else '') for name in (brief.tools if brief else ())]
            scope = '、'.join(names) or '无工具'
        if extension:
            # 续时不重新派单。完整授权仍保留在原任务，不能让简短提示扩大权限。
            question = intro + (f'（仅续时，{scope}）' if scope else '')
        else:
            question = f'{intro}\n【仅本次开始执行】{question}\n授权范围：{scope}'
        stamp = self._now()
    row = task_questions.build_question(
        question_id=question_id,
        task_id=task_id,
        task_revision=int(task.get("revision") or 0),
        question=question,
        session_id=session_id,
        asker=str(asker or ""),  # 由上层在处理回话时按发言人补上；主人裁决要写主人
        kind=kind or "info",
        now=stamp,
        ttl_seconds=(max(1.0, float(task["expires_at"]) - stamp)
                     if kind == "owner" and task.get("expires_at") else self._agent_wait_ttl()),
    )
    row['payload_json'] = json.dumps({**json.loads(row['payload_json']), 'delivery_session': target}, ensure_ascii=False)
    saved = await self.db.call("save_task_question", row)
    if not isinstance(saved, Mapping) or saved.get("question_id") != question_id:
        return {"ok": False, "reason": "问题账本未能持久化", "question_id": question_id}
    try:
        receipt = await self.messenger.send_text(target, [question])
    except Exception as exc:
        row["delivery_status"] = "error"
        await self.db.call("save_task_question", row)
        return {"ok": False, "reason": f"问句没发出去：{exc}", "question_id": question_id}
    row = task_questions.mark_delivered(row, receipt=receipt, now=max(stamp, self._now()))
    saved = await self.db.call("save_task_question", row)
    delivered = str(row.get("status")) == task_questions.QUESTION_DELIVERED
    if not delivered:
        return {
            "ok": False,
            "reason": f"问句没发出去（{row.get('delivery_status') or 'unknown'}）",
            "question_id": question_id,
        }
    await log_task_message(self, target, question, receipt, reply=False, at=row["updated_at"])
    return {
        "ok": True,
        "question_id": question_id,
        "delivery": str(row.get("delivery_status") or ""),
        "row": saved,
    }


async def handle_agent_question(
    self: ActionAgentSubsystem,
    session_id: str,
    task_id: str,
    *,
    allow_ask_user: bool | None = None,
    now: float = 0.0,
) -> dict[str, Any]:
    """VW 处理一次 ask_vw（P1-4）：自己答 / 先搁着 / 不做了 / （P2）问她。

    三条纪律：**不猜用户偏好**、**不替用户授权**、**这一层不发消息**。
    """

    if not session_id or not task_id:
        return {"ok": False, "reason": "缺少会话或任务号"}
    row = await self.db.call("get_agent_task", task_id)
    if not row:
        return {"ok": False, "reason": "没有这个任务"}
    task = dict(row)
    if agent_ledger.is_terminal(task):
        return {"ok": False, "reason": "任务已经结束了", "action": "cancel"}
    question = str(task.get("wait_reason") or "").strip()
    checkpoint = agent_ledger.checkpoint_of(task)
    if not question:
        return {"ok": False, "reason": "这条任务现在不是在等回答", "action": "cancel"}
    if task.get('session_id') != session_id or task.get('status') != agent_ledger.TASK_WAITING_VW:
        return {'ok': False, 'reason': '任务不在当前会话等待答复'}
    if not self.agent_executors.authorized(task, self.owner_user_id()):
        return {'ok': False, 'reason': '发起人或执行器已不在授权范围'}
    stamp = float(now or self._now())
    settings = self.ask_user_settings()
    if allow_ask_user is None:
        # 由**世界配置**决定能不能问（默认开）；调用方显式给值时以调用方为准
        allow_ask_user = bool(settings["enabled"])
    asked_so_far = int(checkpoint.get("asked_count") or 0)
    verdict = task_bridge.should_ask(
        enabled=bool(allow_ask_user),
        asked_so_far=asked_so_far,
        max_per_task=int(settings["max_per_task"]),
        target_session=session_id,
    )
    requester = str(checkpoint.get('requested_by') or task.get('requested_by') or '')
    data = {
        'goal': task.get('goal'), 'question': question, 'facts': {'session': session_id},
        'previous': checkpoint.get('vw_answers', {}), 'clarification': checkpoint.get('vw_answer'),
        'criteria': checkpoint.get('criteria', ''),
        'recent': await supervision.chat_context(self, session_id, requester, participants=True),
    }
    answer = await supervision.ask(self, session_id, 'question', data)
    if answer.get('decision') == 'facts':
        need = answer.get('need')
        if isinstance(need, list) and need and all(x in ('node', 'weather') for x in need):
            data['facts'] = await agent_facts(self, session_id, need=need)
            answer = await supervision.ask(self, session_id, 'question', data)
    decision = supervision.bridge_decision(answer, verdict.allowed and bool(requester))
    if not self.agent_executors.authorized(task, self.owner_user_id()):
        return {'ok': False, 'reason': '发起人或执行器已不在授权范围'}
    if decision.action == task_bridge.DECISION_ASK_USER:
        question = decision.answer
        # P2-1：能不能真的问，还要过"开关 + 每任务上限 + 有落点"这三关；
        # 过不了就退回 defer（如实说没问），绝不假装已经问了。
        checkpoint = dict(checkpoint)
        checkpoint["asked_count"] = asked_so_far + 1
        # P2-2：登记一条问题、真的发出去、把真实回执记下来；发不出去就退回 defer
        asked = await self._ask_user_question(
            session_id=session_id,
            task={**task, 'revision': int(task.get('revision') or 0) + 1},
            question=question, asker=requester, kind='info',
            checkpoint=checkpoint,
            now=stamp,
        )
        task["checkpoint_json"] = json.dumps(checkpoint, ensure_ascii=False)
        if asked.get("ok"):
            deferred_task = agent_ledger.wait_vw(
                task,
                question=question,
                now=stamp,
                ttl_seconds=self._agent_wait_ttl(),
                checkpoint=checkpoint,
            )
            deferred_task["status"] = agent_ledger.TASK_WAITING_USER
            deferred_task["note"] = f"已经问出去了：{question}"
            saved = await self._agent_save_task(deferred_task)
            return {
                "ok": True,
                "action": decision.action,
                "label": decision.label,
                "reason": decision.reason,
                "question_id": asked.get("question_id", ""),
                "delivery": asked.get("delivery", ""),
                "task": saved,
            }
        # 发不出去：退回 defer，如实说没问成（不假装已经问了）
        fallback = agent_ledger.wait_vw(
            task, question=question, now=stamp,
            ttl_seconds=self._agent_wait_ttl(), checkpoint=checkpoint,
        )
        fallback["status"] = agent_ledger.TASK_DEFERRED
        fallback["note"] = str(asked.get("reason") or "没问成")
        saved = await self._agent_save_task(fallback)
        return {
            "ok": True, "action": "defer", "label": "先搁着",
            "reason": fallback["note"], "task": saved,
        }
    if decision.action == task_bridge.DECISION_ANSWER:
        task["checkpoint_json"] = json.dumps(
            task_bridge.remember_answer(checkpoint, question, decision.answer),
            ensure_ascii=False,
        )
        answered = agent_ledger.answer_waiting(task, answer=decision.answer, now=stamp)
        saved = await self._agent_save_task(answered)
        return {
            "ok": True,
            "action": decision.action,
            "label": decision.label,
            "answer": decision.answer,
            "reason": decision.reason,
            "task": saved,
        }
    if decision.action == task_bridge.DECISION_CANCEL:
        done = agent_ledger.finish_task(
            task,
            status=agent_ledger.TASK_CANCELLED,
            note=decision.reason or "这件事不做了。",
            error="ask_cancelled",
            now=stamp,
        )
        saved = await self._agent_save_task(done)
        return {"ok": True, "action": decision.action, "label": decision.label,
                "reason": decision.reason, "task": saved}
    # defer / ask_user（P1-4 里 ask_user 也退成 defer：这一版不打扰人）
    deferred = agent_ledger.wait_vw(
        task,
        question=question,
        now=stamp,
        ttl_seconds=self._agent_wait_ttl(),
        checkpoint=checkpoint,
    )
    deferred["status"] = agent_ledger.TASK_DEFERRED
    deferred["note"] = decision.reason or "先搁着"
    saved = await self._agent_save_task(deferred)
    return {"ok": True, "action": decision.action, "label": decision.label,
            "reason": decision.reason, "task": saved}


async def _decide_agent_extension(
    self: ActionAgentSubsystem, task: Mapping[str, Any], *, approve: bool, now: float, inline_notice: bool = False
) -> dict[str, Any]:
    task_id = str(task["task_id"])
    session_id = str(task["session_id"])
    busy_key = self.state_key(session_id)
    reserved = approve and agent_queue.reserve(self, busy_key, task_id)
    if approve and not reserved and not agent_ledger.checkpoint_of(task).get('scheduled'):
        return {"ok": False, "reason": "并行任务已达上限，请稍后再试"}
    launched = False
    try:
        fresh = await self.db.call("get_agent_task", task_id)
        if not fresh or fresh.get("status") != agent_ledger.TASK_WAITING_OWNER or fresh.get("revision") != task.get("revision"):
            return {"ok": False, "reason": "这次续时询问已处理"}
        expiry = float(fresh.get("expires_at") or 0)
        cp = agent_ledger.checkpoint_of(fresh)
        approval_id = str(cp.get("owner_question_id") or "")
        if not approval_id:
            return {"ok": False, "reason": "续时审批记录缺失，按安全策略不放行"}
        if expiry and expiry <= max(now, float(self._now())):
            if approval_id:
                with contextlib.suppress(Exception):
                    await self.db.call("expire_task_question", approval_id, now=now)
            cp["supervision"] = {
                **dict(cp.get("supervision") or {}), "decision": "expired",
                "approver": self.owner_user_id(), "decided_at": now,
            }
            fresh["checkpoint_json"] = json.dumps(cp, ensure_ascii=False)
            expired = agent_ledger.finish_task(
                fresh, status=agent_ledger.TASK_CANCELLED,
                note="续时审批已过期，任务未继续执行。", error="owner_approval_expired", now=now,
            )
            saved = await self.db.call("save_agent_task", task=expired, now=now)
            if saved and saved.get("status") == agent_ledger.TASK_CANCELLED:
                self._queue_background_terminal_report(saved, expired["note"])
            return {"ok": False, "task": saved or expired, "reason": "续时确认已经过期"}
        if not approve:
            if approval_id:
                consumed = await self.db.call(
                    "consume_task_question", approval_id, answer="拒绝",
                    user_id=self.owner_user_id(), now=now,
                )
                if not consumed:
                    return {"ok": False, "reason": "续时审批已被消费或过期"}
            cp["supervision"] = {
                **dict(cp.get("supervision") or {}), "decision": "denied",
                "approver": self.owner_user_id(), "decided_at": now,
            }
            fresh["checkpoint_json"] = json.dumps(cp, ensure_ascii=False)
            updated = agent_ledger.finish_task(
                fresh, status=agent_ledger.TASK_CANCELLED,
                note="主人没有批准续时，已保留现有产物。", error="extension_declined", now=now,
            )
            saved = await self.db.call("save_agent_task", task=updated, now=now)
            if saved and saved.get("status") == agent_ledger.TASK_CANCELLED:
                if not inline_notice or cp.get('plan'):
                    self._queue_background_terminal_report(saved, updated["note"])
                return {"ok": True, "task": saved, "status": saved["status"], "note": updated["note"]}
            return {"ok": False, "reason": "这次续时询问已处理"}
        if not self.agent_action_enabled() or not self._task_tools(fresh) or not self.agent_executors.authorized(fresh, self.owner_user_id()):
            return {"ok": False, "reason": "Agent 已停用或没有可用工具"}
        if not self.agent_executors.available(agent_ledger.executor_id_of(fresh)):
            return {"ok": False, "reason": "原执行器不可用，任务仍在等待。"}
        updated = agent_ledger.answer_waiting(fresh, answer="做", now=now)
        cp = agent_ledger.checkpoint_of(updated)
        cp["supervision"] = {
            **dict(cp.get("supervision") or {}), "decision": "approved",
            "approver": self.owner_user_id(), "decided_at": now, "approval_id": approval_id,
        }
        cp.pop('wait_kind', None)
        cp.pop('owner_answer', None)
        updated['checkpoint_json'] = json.dumps(cp, ensure_ascii=False)
        consumed = await self.db.call('consume_task_question', approval_id, answer='批准',
            user_id=self.owner_user_id(), now=max(now, self._now()), resume={**updated, '_requeue': not reserved})
        if not consumed:
            return {'ok': False, 'reason': '续时审批已被消费或过期'}
        if not reserved:
            await agent_queue.pump(self)
            saved = await self.db.call('get_agent_task', task_id)
            return {'ok': True, 'task': saved, 'status': saved['status'], 'note': '已批准续时，等待空位。'}
        if not await self.db.call("claim_waiting_task", task_id, int(updated["revision"]), now=now):
            return {"ok": False, "reason": "这次续时询问已处理"}
        saved = await self.db.call("get_agent_task", task_id)
        if not saved:
            return {"ok": False, "reason": "续时任务无法读取"}
        self._launch_background_agent(saved, busy_key=busy_key)
        launched = True
        return {"ok": True, "task": saved, "status": saved["status"], "note": "已批准续时，任务在后台继续。"}
    finally:
        if reserved and not launched:
            agent_queue.release(self, task_id)


async def owner_pending_tasks(self: ActionAgentSubsystem, *, limit: int = 10, reply_session: str | None = None) -> list[dict[str, Any]]:
    """命令只展示本会话允许审批的任务。"""

    try:
        rows = await self.db.call(
            "list_agent_tasks",
            status=agent_ledger.TASK_WAITING_OWNER,
            limit=max(1, int(limit)) if reply_session is None else max(100, int(limit)),
        )
    except Exception as exc:  # noqa: BLE001
        self._log("warning", f"任务账本读不出来：{exc}")
        return []
    scopes = self._owner_approval_scopes(reply_session) if reply_session is not None else None
    return [dict(row) for row in rows or [] if scopes is None or row.get("session_id") in scopes][:max(1, int(limit))]


async def owner_decide(
    self: ActionAgentSubsystem,
    task_id: str,
    *,
    approve: bool,
    answer: str = "",
    now: float = 0.0,
    question_id: str = "",
    reply_session: str | None = None,
    inline_notice: bool = False,
) -> dict[str, Any]:
    """主人拍板（``/vw approve|deny``）：恢复任务，并把结论说回发起人那条会话。

    同组主人私聊明确回复具体任务也走同一条路（``consume_question_reply``）——
    区别只是那边由问题账本触发。这里补上两件那边没有的事：**消费掉那条问题**
    （否则它一直挂着），以及**让结论真的说出口**（工作恢复在群会话里，不说完
    就又是一片安静）。
    """

    row = await self.db.call("get_agent_task", str(task_id or ""))
    if reply_session is not None and (not row or row.get("session_id") not in self._owner_approval_scopes(reply_session)):
        return {"ok": False, "reason": "请在发起任务的会话或同组主人私聊中确认。"}
    if not row:
        return {"ok": False, "reason": "没有这个任务"}
    task = dict(row)
    if str(task.get("status") or "") != agent_ledger.TASK_WAITING_OWNER:
        return {
            "ok": False,
            "reason": f"这个任务现在是「{agent_ledger.TASK_STATUS_LABELS.get(str(task.get('status') or ''), task.get('status'))}」，不在等主人",
        }
    stamp = float(now or self._now())
    expected = agent_ledger.checkpoint_of(task).get('owner_question_id')
    if question_id and question_id != expected:
        return {'ok': False, 'reason': '审批已变化'}
    if not expected:
        return {'ok': False, 'reason': '缺少对应的审批问题'}
    live = await self.db.call('get_task_question', expected)
    if (not live or live.get('asker') != self.owner_user_id() or live.get('kind') != 'owner'
                or live.get('task_id') != task_id or live.get('scope') != task.get('session_id')
                or live.get('task_revision') != task.get('revision')
                or live.get('status') != task_questions.QUESTION_DELIVERED):
        return {'ok': False, 'reason': '审批问题已失效或未送达'}
    if agent_ledger.checkpoint_of(task).get("wait_kind") == "execution_extension":
        return await self._decide_agent_extension(task, approve=approve, now=stamp, inline_notice=inline_notice)
    if task.get("expires_at") and float(task["expires_at"]) <= max(stamp, self._now()):
        expired_question = str(agent_ledger.checkpoint_of(task).get("owner_question_id") or "")
        if expired_question:
            with contextlib.suppress(Exception):
                await self.db.call(
                    "expire_task_question", expired_question, now=stamp,
                )
        cp = agent_ledger.checkpoint_of(task)
        cp["supervision"] = {
            **dict(cp.get("supervision") or {}), "decision": "expired",
            "approver": self.owner_user_id(), "decided_at": stamp,
            "approval_id": expired_question,
        }
        task["checkpoint_json"] = json.dumps(cp, ensure_ascii=False)
        expired = agent_ledger.finish_task(
            task, status=agent_ledger.TASK_CANCELLED, error="owner_approval_expired",
            note="主人审批已过期，任务未执行。", now=stamp,
        )
        saved_expired = await self.db.call("save_agent_task", task=expired, now=stamp)
        if saved_expired and saved_expired.get("error") == "owner_approval_expired":
            self._queue_background_terminal_report(saved_expired, expired["note"])
        return {"ok": False, "task": saved_expired or expired, "reason": "主人确认已过期，任务已关闭"}
    text = str(answer or '').strip() or ('approve' if approve else 'deny')
    if approve and (not self._task_tools(task) or not self.agent_executors.authorized(task, self.owner_user_id())):
        return {'ok': False, 'reason': '工具或权限不可用，未消费审批。'}
    if approve and not self.agent_executors.available(agent_ledger.executor_id_of(task)):
        return {"ok": False, "reason": "原执行器不可用，任务仍在等待。"}
    try:
        rows = await self.db.call("list_open_questions", task_id=str(task_id), limit=10)
    except Exception as exc:
        return {"ok": False, "reason": f"审批账本不可读，未放行：{type(exc).__name__}"}
    owner_rows = [item for item in (rows or []) if str(item.get("kind") or "") == "owner"]
    target_id = str(question_id or agent_ledger.checkpoint_of(task).get("owner_question_id") or "")
    target = next((item for item in owner_rows if str(item.get("question_id") or "") == target_id), None) if target_id else (owner_rows[0] if owner_rows else None)
    if target is None:
        return {"ok": False, "reason": "审批问题缺失、已消费、过期或不属于此任务；任务未放行"}
    if not approve:
        consumed = await self.db.call(
            "consume_task_question", str(target.get("question_id") or ""),
            answer=text, user_id=self.owner_user_id(), now=stamp,
        )
        if not consumed:
            return {"ok": False, "reason": "审批已被消费或过期，任务未放行"}
        target_id = str(consumed.get("question_id") or "")
    session_id = str(task.get("session_id") or "")
    if not approve:
        # A denial is final even if the owner policy or the runner changed while waiting.
        cp = agent_ledger.checkpoint_of(task)
        cp["supervision"] = {
            **dict(cp.get("supervision") or {}), "decision": "denied",
            "approver": self.owner_user_id(), "decided_at": stamp,
            "approval_id": target_id,
        }
        task["checkpoint_json"] = json.dumps(cp, ensure_ascii=False)
        declined = agent_ledger.finish_task(task, status=agent_ledger.TASK_CANCELLED,
            error="owner_declined", note="主人没有批准，已停止这次任务。", now=stamp)
        saved = await self.db.call("save_agent_task", task=declined, now=stamp)
        if not saved or saved.get("error") != "owner_declined":
            return {"ok": False, "reason": "这次询问已处理"}
        if not inline_notice or cp.get('plan'):
            self._queue_background_terminal_report(saved, saved["note"])
        return {"ok": True, "task": saved, "status": saved["status"], "note": saved["note"]}
    result = await self.resume_agent_task(
        session_id, str(task_id), answer=text, now=stamp, owner_decision=True,
        owner_decision_id=target_id, owner_id=self.owner_user_id(),
    )
    fresh = await self.db.call("get_agent_task", str(task_id)) or task
    status = str(fresh.get("status") or "")
    note = str(fresh.get("note") or "")
    spoken = False
    if session_id and agent_ledger.is_terminal(fresh) and note:
        try:
            state = await self.load_state(session_id, cold_start=False)
            outcome = TickOutcome(session_id=session_id)
            outcome.speech_home = session_id
            await self._agent_tell_result(
                state,
                outcome,
                ok=status == agent_ledger.TASK_SUCCEEDED,
                summary=note,
                started=stamp,
            )
            await self._deliver(outcome)
            spoken = bool([m for m in outcome.messages if str(m).strip()])
        except Exception as exc:  # noqa: BLE001
            self._log("warning", f"拍板后没把结论说出来：{exc}")
    return {
        "ok": bool(result.get("ok")),
        "task": fresh,
        "status": status,
        "note": note,
        "spoken": spoken,
        "reason": str(result.get("reason") or ""),
    }
