"""Evidence for reviewed chains. Legacy mine() is a pure diagnostic, never a publisher."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from . import agent_tools
from . import knowledge

#: 一次提炼里最多认几个工具（再多也只是一句"用了这些"）
MAX_TOOLS = 6

#: 方法那一句最长多少字（超过就截断，别把一整段塞进提示词）
MAX_METHOD_CHARS = 80


def _text(value: Any) -> str:
    return str(value or "").strip()


def step_succeeded(step: Mapping[str, Any]) -> bool:
    """这一步成没成：``status == "ok"``（执行器写的）或 ``ok`` 为真（老/测试数据）。

    两种都认是有原因的：执行器落库用的是 ``status``（复用 ``ToolResult.status``），
    而很早的测试夹具里写的是布尔值。判错一边都会把"做成了"读成"没做成"。
    """

    status = _text((step or {}).get("status")).lower()
    if status:
        return status == "ok"
    return bool((step or {}).get("ok"))


def _steps(task: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = (task or {}).get("steps")
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw)
        except Exception:
            raw = []
    return [dict(item) for item in (raw or ()) if isinstance(item, Mapping)]


@dataclass(frozen=True)
class Candidate:
    """一条提炼结果（还没入库）。``reason`` 非空 = 没有提炼，并说明为什么。"""

    situation: str = ""
    method: str = ""
    limitations: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    dependency: str = ""
    reason: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.situation and self.method and self.evidence)

    def as_knowledge(self, *, scope: str = "", persona_id: str = "", now: float = 0.0):
        """转成一条**候选**经验（还没发布，等 P3-3 校验）。"""

        if not self.ok:
            return knowledge.Experience()
        return knowledge.build(
            situation=self.situation,
            method=self.method,
            limitations="；".join(self.limitations),
            evidence=self.evidence,
            dependency=self.dependency,
            scope=scope,
            persona_id=persona_id,
            source="agent",
            confidence=0.4,
            now=now,
            # 经验默认半年后失效：工具生态会变，旧经验不该永久有效
            ttl_seconds=180 * 24 * 3600,
        )


def mine(
    task: Mapping[str, Any],
    *,
    receipts: Iterable[Mapping[str, Any]] = (),
) -> Candidate:
    """从一条**已经结束**的任务提炼候选（纯函数、不写库、不调模型）。"""

    row = dict(task or {})
    status = _text(row.get("status"))
    if status != "succeeded":
        return Candidate(reason=f"这条任务不是做成的（{status or '没状态'}），不提炼")
    steps = _steps(row)
    if not steps:
        return Candidate(reason="没有分步记录，说不清是怎么做成的")
    ok_steps = [step for step in steps if step_succeeded(step)]
    tools: list[str] = []
    evidence: list[str] = []
    by_call = {
        _text(item.get("tool_call_id")): dict(item)
        for item in (receipts or ())
        if _text(item.get("tool_call_id"))
    }
    for step in ok_steps:
        tool = _text(step.get("tool"))
        if tool and tool not in tools:
            tools.append(tool)
        call_id = _text(step.get("tool_call_id"))
        if call_id:
            evidence.append(call_id)
    if not tools:
        return Candidate(reason="没有一次成功的工具调用，算不上「做这类事的方法」")
    # 证据也允许来自回执（有些路径只留回执、没写进 steps）
    if not evidence:
        evidence = [key for key in by_call if key][:MAX_TOOLS]
    if not evidence:
        return Candidate(reason="没有可追溯的证据（回执 id 都没有），不提炼")
    goal = " ".join(_text(row.get("goal")).split())
    if not goal:
        return Candidate(reason="任务没写清要办什么，提炼出来的方法没意义")
    situation = goal if len(goal) <= 40 else goal[:39] + "…"
    method = "、".join(f"用 {name}" for name in tools[:MAX_TOOLS])
    if len(method) > MAX_METHOD_CHARS:
        method = method[: MAX_METHOD_CHARS - 1] + "…"
    limitations: list[str] = []
    for step in steps:
        if step_succeeded(step):
            continue
        tool = _text(step.get("tool")) or "某一步"
        reason = _text(step.get("error")) or _text(step.get("note"))
        limitations.append(f"{tool} 那步没成" + (f"（{reason}）" if reason else ""))
    return Candidate(
        situation=situation,
        method=method,
        limitations=tuple(limitations[:3]),
        evidence=tuple(evidence[:MAX_TOOLS]),
        dependency=knowledge.dependency_hash(*tools[:MAX_TOOLS]),
    )


def should_store(
    candidate: Candidate,
    *,
    existing: Mapping[str, Any] | None = None,
) -> tuple[bool, str]:
    """要不要入库（去重 + 门槛）。返回 ``(要不要, 为什么)``。"""

    if not candidate.ok:
        return False, candidate.reason or "没有可提炼的内容"
    item = knowledge.from_row(existing) if existing else None
    if item is None:
        return True, "新候选"
    if item.status == knowledge.STATUS_REVOKED:
        # 撤销过的做法不许被"又做成一次"悄悄复活——那是人的判断，不是系统的
        return False, "这条经验被撤销过，不再自动入库"
    return True, "已有同一条，只追加证据"


def abstract_text(value, limit=180, *, material=""):
    """Structural privacy fence, not a classifier of the user's intent."""
    import re
    import unicodedata
    if not isinstance(value, str):
        return ''
    value = unicodedata.normalize('NFKC', value).strip()
    if not 3 <= len(value) <= limit or re.search(r'[\d@#:/\\`<>{}\[\]=_]|[A-Za-z.-]{16,}|\w\.\w', value):
        return ''
    if material:
        # Never retain verbatim observations / long copied fragments, even if
        # task text recording is disabled. This is not an intent heuristic.
        source = ''.join(unicodedata.normalize('NFKC', material).casefold().split())
        compact = ''.join(value.casefold().split())
        if compact in source or any(compact[i:i+10] in source for i in range(len(compact)-9)):
            return ''
    return '' if any(unicodedata.category(c).startswith('C') for c in value) else value


def digest(value):
    import hashlib
    import json
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def reviewed_chain(engine, task):
    """Rebuild only a completed chain, from the ledger (never from supplied text).

    File digests identify verified previews seen by the reviewer. Report delivery is
    explicitly *not* user approval and does not change the evidence identity.
    """
    from . import agent_tasks as ledger
    denied = {'ok': False, 'reason': '没有完整且可核对的审阅证据'}
    sid, tid = task.get('session_id'), task.get('task_id')
    if not sid or not tid:
        return denied
    steps, seen = [], set()
    root = persona = scope = ''
    while tid:
        if tid in seen or len(steps) >= 10:
            return denied
        seen.add(tid)
        row = await engine.db.call('get_agent_task', tid) or {}
        report = await engine.db.call('kv_get', 'agent-terminal-report:' + tid) or {}
        cp = ledger.checkpoint_of(row)
        if (row.get('session_id') != sid or report.get('session_id') != sid
                or row.get('status') != ledger.TASK_SUCCEEDED or row.get('error')
                or report.get('status') != row.get('status') or cp.get('reflection')):
            return denied
        root = root or cp.get('chain_root_id') or tid
        persona = persona or report.get('review_persona')
        scope = scope or report.get('review_scope')
        if (not persona or not scope or scope != engine.scope_id(sid)
                or persona != report.get('review_persona') or scope != report.get('review_scope')
                or (cp.get('chain_root_id') or tid) != root):
            return denied
        quality = report.get('quality') or {}
        decision = quality.get('decision')
        if steps:
            if decision not in ('rework', 'clarify') or report.get('report_status') != 'delegated':
                return denied
        elif (decision, report.get('review_status')) not in (('accept', 'reviewed'), ('reject', 'reject')):
            return denied
        if (decision == 'accept' and (not quality.get('evidence') or quality.get('issues'))) or (
                decision != 'accept' and not quality.get('issues')):
            return denied
        observation = abstract_text(quality.get('observation'))
        proof = report.get('read_proof') or []
        if not observation or not proof or len(proof) > 10:
            return denied
        for pair in proof:
            if not isinstance(pair, list) or len(pair) != 2 or len(str(pair[1])) != 64:
                return denied
            artifact = await engine.db.call('get_agent_artifact', pair[0]) or {}
            if (artifact.get('session_id'), artifact.get('task_id'), artifact.get('sha256')) != (sid, tid, pair[1]):
                return denied
        steps.append({'id': tid, 'decision': decision, 'observation': observation,
                      'version': digest([tid, proof, quality, cp.get('criteria'), cp.get('outputs')]),
                      'report': report.get('report_status'), 'attachment': report.get('attachment_status')})
        tid = cp.get('parent_task_id')
    if steps[-1]['id'] != root:
        return denied
    steps.reverse()
    version = digest([scope, persona, root, [s['version'] for s in steps]])
    # Delivery or later user feedback must never mint another positive example.
    feedback = await engine.db.call('kv_get', 'reflection:feedback:' + version) or {}
    result = feedback.get('result')
    return {'ok': True, 'root': root, 'version': version, 'steps': steps,
            'user_feedback': result if result in ('confirmed', 'disputed') else 'unknown',
            'scope': scope, 'persona': persona, 'positive': steps[-1]['decision'] == 'accept'}
