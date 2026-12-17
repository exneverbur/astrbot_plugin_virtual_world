"""主回复的可选本窗纯发言协议。普通动作 JSON 始终整轮处理。"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict

from ..json_actions import REASONING_KEYS, REQUEST_KINDS, parse_action_payload
from . import reply_effects
from ._base import ReplyOutcome
from .reply_completion import finish_turn

INSTRUCTION = (
    '\n【可选的即时发言格式】本窗纯聊天优先逐行输出 JSON。此时外层只有 decision，内部仍以 reasoning 开头，先完整判断。'
    '首行仅一个键 decision，其值是原回复对象（第一个键仍为 reasoning，保留其余字段，'
    '仅将 actions 换为整数 bubbles 表示要说几句，1～%d）。response 必须为 true，'
    'request.kind 仅 chat 或 none，明确填写 expects_reply。之后每行仅 {"bubble":"一句完整的话"}，'
    '换行即发送，不再追加决定。任务、工具、承诺、跨窗、引用、静默、变奏、撤销或拿不准时用原整轮 JSON。'
)

_START = re.compile(r'^\s*\{\s*"(?:decision|bubble)"')
_FIELDS = frozenset('''reasoning response response_reason expects_reply request bubbles
memory sensitivity persons chat_note open_topic heart_knot grudge forgive own_topic own_topic_done
intent share tone addressing touch valence_delta affinity_delta topic topic_proposal used_topic_ids
communicative_act meme hands tease'''.split())


def _valid_decision(data, limit):
    if not isinstance(data, dict) or next(iter(data), '') != 'reasoning' or data.keys() - _FIELDS:
        return False
    reasoning = data['reasoning']
    request = data.get('request')
    count = data.get('bubbles')
    return (isinstance(reasoning, dict) and not reasoning.keys() - set(REASONING_KEYS)
            and all(isinstance(reasoning.get(k), str) and reasoning[k].strip()
                    for k in ('env', 'state', 'mood', 'who', 'inner', 'intent'))
            and data.get('response') is True and isinstance(data.get('expects_reply'), bool)
            and isinstance(request, dict) and request.get('kind') in REQUEST_KINDS
            and not request.keys() - {'kind', 'expect'}
            and type(count) is int and 1 <= count <= limit
            and not data.get('hands') and not data.get('meme')
            and (not data.get('tease') or (isinstance(data['tease'], dict) and data['tease'].get('on') is False)))


class BubbleReader:
    """Incremental NDJSON parser for bubble-mode vs. regular JSON actions."""

    MAX_LINE = 4096
    MAX_TEXT = 1000

    def __init__(self, limit: int, *, whole: bool = False) -> None:
        self.limit = limit
        self.whole = whole
        self.claimed = False
        self.decision = None
        self.invalid = False
        self.plain = False
        self._buf = ""
        self._seen: set[str] = set()

    @staticmethod
    def _no_dup_hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        obj: dict[str, object] = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError("duplicate key")
            obj[k] = v
        return obj

    def _decode(self, s: str) -> str | None:
        # 空串表示已校验的首帧，绝不作为台词发送。
        try:
            obj = json.loads(s, object_pairs_hook=self._no_dup_hook)
        except (ValueError, RecursionError):
            return None
        if isinstance(obj, dict) and list(obj) == ['decision']:
            data = obj['decision']
            if not _valid_decision(data, self.limit) or (self.decision and self.decision != data):
                return None
            # 合法请求不一定适合边生成边说。非闲聊只在收齐后解码，保留原意走整轮主体性判断。
            if not self.whole and data['request']['kind'] not in ('chat', 'none'):
                return None
            self.decision = data
            return ''
        val = self._bubble_text(obj)
        if not self.decision or not val:
            return None
        if val not in self._seen and len(self._seen) >= self.decision['bubbles']:
            return None
        return val

    @classmethod
    def _bubble_text(cls, obj):
        if not isinstance(obj, dict) or list(obj) != ['bubble']:
            return None
        val = obj['bubble']
        if not isinstance(val, str) or not (0 < len(val) <= cls.MAX_TEXT):
            return None
        if any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in val):
            return None
        return val.strip() or None

    def feed(self, piece: str, *, final: bool = False) -> list[str]:
        if self.plain or self.invalid:
            return []
        self._buf += piece
        out = []
        while self._buf:
            line, sep, tail = self._buf.partition('\n')
            oversized = len(line) > self.MAX_LINE
            if not sep and not final and not oversized:
                break
            self._buf = tail
            if not line.strip() and not oversized:
                continue
            if not self.claimed:
                if not _START.match(line):
                    self.plain = True
                    break
                self.claimed = True
            text = None if oversized else self._decode(line)
            if text is None:
                self.invalid = True
                break
            # 某些中转每个块都从头累计。已确认的帧不再获得新的投递身份。
            if text and text not in self._seen:
                self._seen.add(text)
                out.append(text)
        if final and self.decision and len(self._seen) != self.decision['bubbles']:
            self.invalid = True
        if self.plain or self.invalid:
            self._buf = ''
        return out

    def payload(self, texts, *, partial=False):
        fields = dict(self.decision)
        fields.pop('bubbles')
        if partial:
            # 未说完时不替她记下未交付的承诺、话题和等回复意图。
            fields = {k: fields[k] for k in ('reasoning', 'response', 'request', 'tone', 'addressing')
                      if k in fields}
        fields['actions'] = [{'type': 'say', 'messages': list(texts)}]
        return json.dumps(fields, ensure_ascii=False)


def _header(raw: str):
    first, _, tail = raw.lstrip().partition('\n')
    if len(first) > BubbleReader.MAX_LINE:
        return None, ''
    try:
        obj = json.loads(first, object_pairs_hook=BubbleReader._no_dup_hook)
    except (ValueError, RecursionError):
        return None, ''
    if not isinstance(obj, dict) or list(obj) != ['decision'] or not isinstance(obj['decision'], dict):
        return None, ''
    return obj['decision'], tail


def retry_bad_header(raw: str, limit: int) -> bool:
    """仅在开口前、首帧缺项且后文确为纯气泡时允许重新判断；绝不执行坏稿。"""
    data, tail = _header(raw)
    if data is None or _valid_decision(data, limit):
        return False
    if (data.get('response', True) is not True or data.get('actions') or data.get('cancel')
            or data.get('send_to') or data.get('plan') or data.get('hands') or data.get('meme')):
        return False
    request = data.get('request', {})
    if not isinstance(request, dict) or request.get('kind', 'chat') not in REQUEST_KINDS:
        return False
    frames = [line for line in tail.split('\n') if line.strip()]
    if not 1 <= len(frames) <= limit:
        return False
    try:
        return all(len(line) <= BubbleReader.MAX_LINE and BubbleReader._bubble_text(
            json.loads(line, object_pairs_hook=BubbleReader._no_dup_hook)) for line in frames)
    except (ValueError, RecursionError):
        return False


def whole_reply(raw: str, limit: int, *, enabled: bool) -> str | None:
    """只有最终块或请求回退时，完整帧走原审批链；混合载荷不交给动作修复器。"""
    if not _START.match(raw):
        return raw
    # 已收齐且尚未尝试发送：键序不影响语义，按原字段重排再走完全相同的校验。
    data, tail = _header(raw)
    if data and 'reasoning' in data and next(iter(data)) != 'reasoning':
        ordered = {'reasoning': data['reasoning'], **data}
        raw = json.dumps({'decision': ordered}, ensure_ascii=False) + '\n' + tail
    reader = BubbleReader(limit, whole=True)
    texts = reader.feed(raw, final=True)
    if not enabled or not texts or reader.invalid:
        return None
    return reader.payload(texts)


def allow_bubbles(engine, turn, *, node_id, blocked, limit, rows):
    """判定一次，实际请求与调试页的提示词快照共用同一份格式约定。"""
    ctx = turn.ctx
    return bool(ctx.bubble_sender and ctx.receipt_driven and turn.decision_id and limit > 0
                and getattr(engine.llm, 'streaming', False)
                and not engine._pending_echo.get(ctx.session_id) and not ctx.image_urls and not ctx.meme_images
                and not any(row.get('images') or row.get('media_ids') or row.get('reply_to') for row in rows)
                and not engine.extensions.json_fields()
                and engine._interrupt_pending() and engine._interrupt_allowed(ctx.session_id)
                and 'say' in engine._parseable_action_ids(node_id, blocked=blocked))


class BubbleStream:
    """只属于一次 vw_reply 请求；一旦尝试投递，禁止重生、修复或执行尾部动作。"""

    def __init__(self, engine, turn, prompt):
        self.engine, self.turn, self.prompt = engine, turn, prompt
        self.reader = BubbleReader(prompt.say_limit)
        self.outcome = None
        self.status = ''
        self.prefix = ''
        self.attempted = False
        self.deferred = False
        self.agency = None

    @property
    def claimed(self):
        return self.reader.claimed

    @property
    def stopped(self):
        return bool(self.status)

    def _parse(self, texts, *, partial=False):
        return parse_action_payload(self.reader.payload(texts, partial=partial),
                                    available_actions={'say'}, max_actions=1,
                                    max_messages=self.prompt.say_limit)

    async def feed(self, piece, *, final=False):
        if self.stopped or self.reader.plain:
            return
        frames = self.reader.feed(piece, final=final)
        if self.reader.plain:
            return
        self.prefix += piece
        if self.reader.invalid and not self.attempted:
            # 保留认领状态（阻止适配器重试），但不要截断后续块。收齐后再做整轮校验。
            self.deferred = True
            return
        for text in frames:
            if self.deferred:
                break
            parsed = self._parse([text])
            if (parsed.silent or parsed.warnings or parsed.fallback_used or len(parsed.actions) != 1
                    or parsed.actions[0].type != 'say' or parsed.actions[0].messages != [text]
                    or parsed.cancel or parsed.plan_mode or not parsed.reasoning):
                if self.attempted:
                    self.status = 'interrupted'
                else:
                    self.deferred = True
                break
            if self.engine.cancel_pending(self.turn.ctx.session_id):
                self.status = 'yielded'
                break
            if self.outcome is None:
                async with self.engine.session_state(self.turn.ctx.session_id) as state:
                    self.agency = reply_effects.agency_preview(self.engine, self.turn.ctx, state, parsed)
                if self.agency.mode != 'comply':
                    self.deferred = True  # 未开口，收齐后交给原来的整轮校验与执行。
                    break
                phase = self.prompt.generation_context
                await self.engine.db.call('kv_set', f'generation-phase:{phase.phase_id}', asdict(phase))
                self.outcome = reply_effects.new_outcome(self.engine, self.turn, self.prompt)
            # 取消模型等待时，已经开始的发送必须先取得回执。不能留下脱离本轮的发送任务。
            task = asyncio.create_task(self._send(text))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                self.status = 'yielded'
                await task
                raise
            if self.stopped:
                break
        if self.reader.invalid and not self.stopped:
            self.status = 'interrupted'

    async def _send(self, text):
        ctx, out = self.turn.ctx, self.outcome
        out.add_speech(text, generation_context=self.prompt.generation_context)
        binding = out.pending_speech_bindings[ctx.session_id].pop()
        out.messages.pop()  # 未确认的一句永远不能变成待补发的普通正文
        try:
            receipt = await ctx.bubble_sender(binding)
        except Exception as exc:
            self.engine._log('warning', f'分段发送结果不明：{type(exc).__name__}')
            self.attempted = True
            self.status = 'failed'
            return
        self.attempted |= receipt is not None
        if receipt is None:
            self.status = 'yielded'
        elif not receipt or receipt.partial:
            self.status = 'failed'
        else:
            out.live_messages.append(text)
            try:
                async with self.engine.session_state(ctx.session_id) as state:
                    reply_effects.remember_speech(self.engine, state, ctx.session_id, [text], self.reader.decision['reasoning'], [])
            except Exception as exc:
                self.engine._log('warning', f'已发送分段的上下文写入失败：{type(exc).__name__}')
                self.status = 'interrupted'

    async def finish(self, raw, cancelled):
        # 有的 Provider 只给最终块，有的最后再给一次全文。只消费没见过的后缀。
        if self.claimed and raw is not None and not cancelled and not self.stopped:
            if raw.startswith(self.prefix):
                await self.feed(raw[len(self.prefix):], final=True)
            elif raw.strip() == self.prefix.strip():
                await self.feed('', final=True)
            else:
                self.status = 'interrupted'
        if not self.claimed:
            return None
        engine, turn, out = self.engine, self.turn, self.outcome
        session = turn.ctx.session_id
        if not self.attempted and (cancelled or self.status == 'yielded'):
            # 还没开始投递就被抢断，交还原有批次，不要封一个空发件箱。
            self.status = 'yielded'
            return None
        if not self.attempted and self.deferred and raw is not None and not self.status:
            return None
        if cancelled:
            engine.clear_cancel_request(session)
            self.status = self.status or 'yielded'
        elif raw is None:
            self.status = self.status or 'interrupted'
        if not out or not out.live_messages:
            await engine.db.call('finish_decision', turn.decision_id, 'failed', now=engine._now())
            if out:
                await engine.db.call('seal_outbox', turn.decision_id, now=engine._now())
            return ReplyOutcome(ok=False, decision_id=turn.decision_id, input_event_ids=turn.input_event_ids,
                                error='分段回答没有已确认的发言', stream_status=self.status)
        from .reply_generation import ReplyPlan
        parsed = self._parse(out.live_messages, partial=bool(self.status))
        parsed.raw_text = raw or self.prefix
        if self.status:
            parsed.warnings.append('分段回答提前结束：' + self.status)
        finish_reason = str((engine._last_llm.get(session) or {}).get('finish_reason') or '')
        plan = ReplyPlan(parsed, parsed.actions, finish_reason, False, '')
        engine._mark_timeline(turn.ctx, 'plan_ready')
        async with engine.session_state(session) as state:
            await reply_effects.apply_plan(
                engine, turn, state, plan, out, started=turn.wait_started,
                persona_text=self.prompt.persona_text, variation_record=self.prompt.variation_record,
                confirmed_decision=self.agency,
            )
        engine._mark_timeline(turn.ctx, 'state_saved')
        result = await finish_turn(engine, turn, state, self.prompt, plan, out)
        result.stream_status = self.status or 'complete'
        return result
