"""Agent 工具账、语义检索/记忆向量预热、Skill 流程、知识卡、插件草稿与成长备份控制器。"""

from __future__ import annotations

from typing import Any
from ...core import knowledge_card, agent_learning
from ...core import skills as skill_policy
from ...core.timeline import build_agent_runs
from ...protocol import _positive_int
from astrbot.api.web import error_response
from astrbot.api.web import json_response
from astrbot.api.web import request
import asyncio
import os
import re
import time

from ...core.agent_local_cli import (
    LOCAL_EXECUTORS, checked_options, dispatch_policy, local_workspace, probe_local_connection, probe_local_version,
)
from ...core.agent_cli_discovery import discover, path_hint
from ...core.agent_cli_models import model_catalog
from ...core.agent_tasks import TASK_STATUS_LABELS, task_view

from .base import BaseController, _main_override


class AgentGrowthController(BaseController):
    def _astrbot_chat_providers(self) -> list[dict[str, str]]:
        context = getattr(self, "context", None)
        if context is None:
            context = getattr(getattr(self, "plugin", None), "context", None)
        providers: list[Any] = []
        getter = getattr(context, "get_all_providers", None)
        if callable(getter):
            try:
                providers = list(getter() or [])
            except Exception:
                providers = []
        if not providers and context is not None:
            pm = getattr(context, "provider_manager", None)
            providers = list(getattr(pm, "provider_insts", None) or [])
        items: list[dict[str, str]] = []
        seen: set[str] = set()
        for p in providers:
            pid = ""
            model = ""
            try:
                meta = p.meta() if callable(getattr(p, "meta", None)) else None
                pid = str(getattr(meta, "id", "") or "").strip()
                model = str(getattr(meta, "model", "") or "").strip()
            except Exception:
                pass
            cfg = getattr(p, "provider_config", None)
            if isinstance(cfg, dict):
                if not pid:
                    pid = str(cfg.get("id") or "").strip()
                if not model:
                    model = str(cfg.get("model") or "").strip()
            if not pid:
                pid = str(getattr(p, "provider_id", "") or "").strip()
            if not model:
                model = str(getattr(p, "model_name", "") or "").strip()
            if not pid or pid in seen:
                continue
            seen.add(pid)
            label = f"{pid} ({model})" if model and model not in pid else pid
            items.append({"id": pid, "label": label})
        return items

    async def _executor_view(self):
        registry = self.engine.agent_executors
        try:
            workspace = str(local_workspace(self.engine._data_dir()))
        except (ValueError, RuntimeError, OSError):
            workspace = ''
        async def _inspect_one(kind: str):
            executor = registry.resolve(kind)
            manual = registry.models[kind].get('cli_path', '')
            path, command, env = await asyncio.to_thread(discover, kind, manual, quick=True)
            if executor is not None and executor is registry.resolve(kind):
                executor.refresh_launcher(command, env)
            catalog = await asyncio.to_thread(model_catalog, kind, refresh=False)
            return kind, {'path': path, 'hint': path_hint(kind), 'catalog': catalog}

        details = dict(await asyncio.gather(*(_inspect_one(kind) for kind in LOCAL_EXECUTORS)))
        plugin = getattr(self, "plugin", None)
        getter = getattr(plugin, "_configured_agent_provider_id", None)
        current_pid = str(registry.astrbot_provider_id or (getter() if callable(getter) else "") or "").strip()
        return {"ok": True, "default": registry.default_id, "record_text": registry.record_text,
                "astrbot_provider_id": current_pid,
                "astrbot_providers": self._astrbot_chat_providers(),
                "items": registry.describe(), "policy": registry.policy, "legacy": registry.legacy,
                "local": details, "workspace": workspace,
                "models": registry.models, "routing_prompt": registry.routing_prompt}

    async def api_agent_executors(self):
        guard = self._guard()
        return guard if guard is not None else json_response(await self._executor_view())

    async def api_agent_executors_test(self):
        body = await request.json(default={})
        payload = body if isinstance(body, dict) else {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        kind = payload.get("id")
        if kind not in LOCAL_EXECUTORS:
            return json_response({"ok": False, "reason": "未知的本地执行器"})
        if getattr(self, "_agent_probe_running", False):
            return json_response({"ok": False, "reason": "已有检测正在进行，请稍后重试。"})
        self._agent_probe_running = True
        try:
            registry = self.engine.agent_executors
            if payload.get('action') == 'discover':
                path, _, _ = await asyncio.to_thread(discover, kind, quick=False)
                version = await asyncio.to_thread(probe_local_version, kind, path) if path else {
                    'ok': False, 'reason': '未检测到 CLI。' + path_hint(kind)}
                return json_response({**version, 'path': path, 'catalog': await asyncio.to_thread(model_catalog, kind, refresh=True)})
            kwargs = {}
            if kind == 'codex':
                try:
                    kwargs['workspace'] = local_workspace(self.engine._data_dir())
                except (ValueError, RuntimeError, OSError, AttributeError):
                    pass
            if 'options' in payload:
                try:
                    options = await asyncio.to_thread(checked_options, kind, payload['options'])
                except ValueError as exc:
                    return json_response({'ok': False, 'reason': str(exc)})
                result = await probe_local_connection(kind, options=options, **kwargs)
            elif registry is None:
                result = await probe_local_connection(kind, **kwargs)
            else:
                result = await probe_local_connection(kind, registry=registry, **kwargs)
            return json_response(result)
        finally:
            self._agent_probe_running = False

    async def api_agent_executors_save(self):
        body = await request.json(default={})
        payload = body if isinstance(body, dict) else {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        enabled = payload.get("enabled")
        default = payload.get("default")
        if (not isinstance(enabled, list) or any(item not in LOCAL_EXECUTORS for item in enabled)
                or default not in ["astrbot", *enabled]):
            return json_response({"ok": False, "reason": "执行器设置无效"})
        if enabled and not self.engine.owner_user_id():
            return json_response({"ok": False, "reason": "请先在 Agent 设置中配置主人账号。"})
        raw_models = payload.get('models', self.engine.agent_executors.models)
        if not isinstance(raw_models, dict):
            return json_response({'ok': False, 'reason': '模型设置无效。'})
        models = {}
        for kind in LOCAL_EXECUTORS:
            previous = self.engine.agent_executors.models[kind]
            row = raw_models.get(kind, previous)
            if isinstance(row, dict):
                row = {'cli_path': previous.get('cli_path', ''), **row}
            try:
                models[kind] = await asyncio.to_thread(checked_options, kind, row)
            except ValueError as exc:
                return json_response({'ok': False, 'reason': f'{kind}：{exc}'})
        astrbot_pid = str(payload.get('astrbot_provider_id', self.engine.agent_executors.astrbot_provider_id) or '').strip()
        if len(astrbot_pid) > 128 or any(ord(ch) < 32 for ch in astrbot_pid):
            return json_response({'ok': False, 'reason': 'AstrBot 模型供应商标识无效。'})
        settings = dict(enabled=enabled, default=default, astrbot_provider_id=astrbot_pid, record_text=True,
                        models=models, routing_prompt=payload.get('routing_prompt', ''))
        if 'policy' in payload:
            try:
                raw = payload['policy']
                if isinstance(raw, dict) and raw.get('permission') == 'danger-full-access':
                    session = str(payload.get('confirm_session') or '')
                    owner = self.engine.owner_user_id()
                    if (not owner or payload.get('confirm_owner') != owner or ':' not in session
                            or not self.engine.is_enabled(session)):
                        raise ValueError('请选中主人所在平台的已启用会话，核对主人账号后再确认完全访问')
                    raw = {**raw, 'full_scope': {'platform': session.partition(':')[0], 'owner': owner}}
                policy = dispatch_policy({**(raw or {}), 'choose': bool(enabled)}, enabled)
            except ValueError as exc:
                return json_response({'ok': False, 'reason': str(exc)})
            if policy['permission'] == 'danger-full-access' and payload.get('confirm_full') is not True:
                return json_response({'ok': False, 'reason': '完全访问必须先确认风险'})
            if not self.engine.owner_user_id() and policy['access'] == 'owner':
                return json_response({'ok': False, 'reason': '请先配置主人账号'})
            settings['policy'] = policy
        elif not self.engine.agent_executors.legacy:
            return json_response({'ok': False, 'reason': '请刷新页面后保存，不能覆盖现有使用范围'})
        await self.engine.configure_agent_executors(settings)
        plugin = getattr(self, "plugin", None)
        if plugin is not None and hasattr(plugin, "sampling_params"):
            try:
                from ...adapters.llm import AstrBotLLM
                eff_pid = str(plugin._configured_agent_provider_id() or "").strip() if hasattr(plugin, "_configured_agent_provider_id") else astrbot_pid
                self.engine.agent_llm = AstrBotLLM(plugin, eff_pid, sampling=plugin.sampling_params()) if eff_pid else None
            except Exception:
                pass
        return json_response(await self._executor_view())

    async def api_agent_task_detail(self):
        guard = self._guard()
        if guard is not None:
            return guard
        query = request.query
        task_id = str(query.get("task_id") or "").strip()
        session = str(query.get("session") or "").strip()
        registry = self.engine.agent_executors
        visible_sessions = self._memory_sessions(query.get("scope"))
        if not session or session not in visible_sessions or not re.fullmatch(r"[\w-]{1,128}", task_id):
            return json_response({"ok": False, "reason": "任务不在当前会话范围内。"})
        before = min(2**63 - 1, _positive_int(query.get("before"), 0))
        view = await registry.get_status(session, task_id, detail=not before)
        if not view:
            return json_response({"ok": False, "reason": "任务不存在或不属于该会话。"})
        from ...core import agent_tasks, agent_inputs
        cp = agent_tasks.checkpoint_of(await self.db.call('get_agent_task',task_id))
        if query.get('file'):
            from .agent_attachments import response
            return await response(self, session, task_id, query, cp)
        rows = await self.db.call("list_agent_task_text", session, task_id, before=before, now=time.time())
        agent_inputs.annotate(rows,cp)
        history = [] if before else await self.db.call("agent_task_events", session, task_id)
        for event in history:
            if event.get("kind") == "task":
                event["status_label"] = TASK_STATUS_LABELS.get(event["status"], event["status"])
        extra = {}
        if not before:
            view['self_id'] = str(self.engine.group_roles(session).get('self_id') or '')
            report = await self.db.call('kv_get', 'agent-terminal-report:' + task_id) or {}
            quality = report.get('quality') or {}
            extra = dict(artifacts=await registry.get_artifacts(session, task_id),
                         review=report.get('review_status', ''),
                         delivery={key: report.get(key) for key in ('report_status', 'attachment_status', 'manual_result')},
                         quality={k: quality.get(k) for k in ('decision', 'issues', 'fix', 'evidence')})
            if query.get('chain') == '1':
                chain = await self.db.call('list_agent_tasks', session_id=session, chain_root=view['chain_root'], limit=200)
                extra['chain'] = [row['task_id'] for row in reversed(chain)]
                recent = await self.db.call('list_agent_tasks', session_ids=tuple(visible_sessions), limit=200)
                extra['recent'] = [{k: entry[k] for k in ('id', 'chain_root', 'session', 'initiator', 'started_at',
                                    'goal', 'status', 'executor_id', 'status_label', 'autonomous')}
                                   for entry in map(task_view, recent)]
        return json_response({**extra, "ok": True, "server_time": time.time(), "task": view, "history": history, "text": rows[:20],
                              "record_text": registry.record_text, "next": rows[19]["seq"] if len(rows) > 20 else 0})

    async def api_agent_task_text_purge(self):
        body = await request.json(default={})
        payload = body if isinstance(body, dict) else {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if payload.get("confirm") is not True:
            return json_response({"ok": False, "reason": "请确认删除执行正文。"})
        try:
            await self.engine.purge_agent_task_text()
        except ValueError as exc:
            return json_response({"ok": False, "reason": str(exc)})
        return json_response({"ok": True})

    async def api_agent_report_check(self):
        body = await request.json(default={})
        payload = body if isinstance(body, dict) else {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        ok = await self.db.call('check_agent_report', str(payload.get('task_id') or '').strip(),
                                payload.get('report_status'), payload.get('updated_at'), payload.get('result'))
        if not ok:
            return json_response({'ok': False, 'reason': '汇报状态已变化或无法核查，请刷新后重试。'})
        return json_response({'ok': True})

    async def api_agent_task_stop(self):
        body = await request.json(default={})
        payload = body if isinstance(body, dict) else {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        task_id = str(payload.get("task_id") or "").strip()
        if not task_id:
            return json_response({"ok": False, "reason": "缺少任务号"})
        task = await self.db.call("get_agent_task", task_id)
        if not task or task.get("status") not in {"queued", "running"}:
            return json_response({"ok": False, "reason": "该任务已不在执行"})
        session = task['session_id']
        if session != payload.get('session') or session not in self._memory_sessions(payload.get('scope')):
            return json_response({'ok': False, 'reason': '任务不在当前会话范围内。'})
        from ...core import agent_queue
        return json_response(await agent_queue.manage(self.engine, task, 'cancel'))

    async def api_agent_runs(self):
        """她调用过哪些工具（Agent 页的只读账）：一行一次 ``tool_receipt``。

        **只收工具调用**：世界里的动作（移动、小睡这类）是她的日常生活，归「日志 /
        事件」页，不在这一页出现（用户 m20782 的纠正）。

        参数：``session``（留空 = 全部会话）、``limit``（1~100，默认 50）、
        ``before``（游标 = 上一页最后一行的 id）、``only_failed``（真值字符串）。

        **只读且不 500**：读不到、参数是垃圾都只是 ``ok=False`` + HTTP 200，
        这一页是观测，出问题不该把编辑器变成一个错误页。
        """

        query = request.query
        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(query.get("session", ""))
        limit = max(1, min(100, _positive_int(query.get("limit"), 50)))
        before_id = _positive_int(query.get("before"), 0)
        only_failed = str(query.get("only_failed", "") or "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        try:
            rows = await self.db.call(
                "list_agent_runs",
                session_id=session_id or None,
                limit=limit,
                before_id=before_id or None,
                only_failed=only_failed,
            )
            items = _main_override("build_agent_runs", build_agent_runs)(rows)
        except Exception as exc:  # noqa: BLE001 - 统一翻成中文原因
            return json_response(
                {"ok": False, "reason": f"读不到工具调用记录：{exc}", "session": session_id}
            )
        has_more = len(items) >= limit
        return json_response(
            {
                "ok": True,
                "session": session_id,
                "only_failed": only_failed,
                "limit": limit,
                "count": len(items),
                "items": items,
                # 游标只在真可能还有下一页时给，省得前端白跑一次
                "next_cursor": (items[-1]["id"] if items else 0) if has_more else 0,
                "has_more": has_more,
            }
        )

    async def api_embedding_providers(self):
        """可选的 embedding 供应商列表：**只回 id 与显示名**。

        密钥、API base 之类的机密一律不出门——前端只需要知道有哪几家、叫什么。
        """

        guard = self._guard()
        if guard is not None:
            return guard
        context = getattr(self, "context", None)
        getter = getattr(context, "get_all_embedding_providers", None)
        found: list[Any] = []
        if callable(getter):
            try:
                raw = getter()
            except Exception:
                raw = None
            if isinstance(raw, dict):
                found = list(raw.values())
            elif isinstance(raw, (list, tuple)):
                found = list(raw)
        providers: list[dict[str, str]] = []
        seen: set[str] = set()
        for provider in found:
            info = self._embedding_public_info(provider)
            if info and info["id"] not in seen:
                seen.add(info["id"])
                providers.append(info)
        resolved = self.resolve_embedding_provider_id()
        return json_response(
            {
                "providers": providers,
                "count": len(providers),
                "current": resolved["id"],
                "configured": bool(resolved["id"]),
                "reason": "" if providers else "宿主里没有登记任何 embedding 供应商",
            }
        )

    async def api_embedding_select(self):
        """在编辑器里换 embedding 供应商：写插件配置，并立即重新装配。

        为什么需要这个端点：宿主插件配置页的「选供应商」下拉只列**聊天**供应商——
        ``AstrBot/dashboard/src/components/shared/ConfigItemRenderer.vue:4`` 把
        ``_special == "select_provider"`` 的 provider-type 写死成 ``chat_completion``
        （只有 stt / tts 有单独分支），embedding 供应商在那一页**根本选不到**
        （用户 2026-10-20 反馈）。编辑器里给一个真能选的入口，配置照样落回插件配置，
        宿主那页显示的值也跟着变。

        换完要重新装配：向量空间指纹里带着供应商 id，换了就是新空间，旧索引按
        "指纹变了"自动重攒（不清谈资本体）。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        wanted = str(payload.get("provider_id") or "").strip()
        choices = self._embedding_provider_choices()
        known = {item["id"] for item in choices}
        if wanted and wanted not in known:
            return json_response(
                {
                    "ok": False,
                    "reason": f"宿主里没有这个 embedding 供应商：{wanted}",
                    "providers": choices,
                },
                status_code=400,
            )
        config = getattr(self, "config", None)
        before = str(getattr(self, "embedding_provider_id", "") or "")
        if config is not None:
            try:
                config["embedding_provider_id"] = wanted
            except Exception as exc:  # noqa: BLE001
                return json_response(
                    {"ok": False, "reason": f"写插件配置失败：{exc}"}, status_code=500
                )
        self.embedding_provider_id = wanted
        saved = False
        save_error = ""
        save = getattr(config, "save_config", None) if config is not None else None
        if callable(save):
            try:
                save()
                saved = True
            except Exception as exc:  # noqa: BLE001
                save_error = str(exc)
        # 重新装配：清掉缓存，让 _assemble_embedding_runtime 按新 id 走一遍
        self._embedding_runtime = None
        self._topic_index_queue = None
        self._embedding_space = None
        self._embedding_dim = 0
        self._embedding_dim_source = ""
        self._embedding_model = ""
        runtime, queue = self._assemble_embedding_runtime()
        self._embedding_runtime = runtime
        self._topic_index_queue = queue
        self._install_embedding_runtime(runtime, queue)
        space = getattr(self, "_embedding_space", None)
        return json_response(
            {
                "ok": True,
                "provider_id": wanted,
                "previous": before,
                "saved": saved,
                "save_error": save_error,
                "configured": bool(wanted),
                "model": str(getattr(self, "_embedding_model", "") or ""),
                "dim": int(getattr(self, "_embedding_dim", 0) or 0),
                "space_fingerprint": str(getattr(space, "fingerprint", "") or ""),
                "reason": "" if runtime is not None else str(
                    getattr(self, "_embedding_assembly_problem", "") or ""
                ),
            }
        )

    async def api_embedding_status(self):
        """检索与索引状态（只读）：配置、向量空间指纹、条数、最近一次错误。

        键名与 B0 **一个都没改**，只是把占位的计数换成了真值：``indexed_count``
        走 ``count_topic_vectors``，``pending_count`` 走索引队列的 ``pending_count()``。
        未配置时 ``configured=False``、两个计数恒 0、不查向量表、**不做任何实例
        查找**；这个端点只读，不写任何东西、也不发消息。字段全用英文小写下划线，
        **任何秘钥类字段都不出现在响应里**。
        """

        guard = self._guard()
        if guard is not None:
            return guard
        view = self._embedding_runtime_view()
        resolved = view["resolved"]
        runtime = view["runtime"]
        queue = view["queue"]
        space = view["space"]
        payload: dict[str, Any] = {
            "configured": bool(resolved["id"]),
            "provider_id": resolved["id"],
            "provider_source": resolved["source"],
            "model": view["model"],
            "dim": view["dim"],
            "space_fingerprint": str(getattr(space, "fingerprint", "") or ""),
            "indexed_count": 0,
            "pending_count": 0,
            "pending_note": "",
            # 最近一次错误：优先队列的（索引真失败才是用户要看的），
            # 其次适配器自己的，最后回落到引擎写在插件上的那条。
            "last_error": "",
            "reason": resolved["reason"] or view["problem"],
        }
        if not resolved["id"]:
            payload["pending_note"] = "未配置 embedding 供应商，语义检索关闭，待索引条数恒为 0"
            return json_response(payload)

        payload["pending_note"] = "语义检索没装起来，待索引条数按 0 报"
        if runtime is None:
            # 配置了但装配不起来（取不到实例 / 问不到维度），原因已经写在 reason 里
            payload["last_error"] = view["problem"]
            return json_response(payload)

        if queue is not None and bool(getattr(queue, "configured", False)):
            try:
                payload["pending_count"] = int(await queue.pending_count())
                payload["pending_note"] = ""
            except Exception as exc:
                payload["pending_note"] = f"取待索引条数失败（按 0 报）：{exc}"

        last_error = ""
        if queue is not None:
            last_error = str(getattr(queue, "last_error", "") or "")
        if not last_error:
            last_error = str(getattr(runtime, "last_error", "") or "")
        if not last_error:
            last_error = str(getattr(self, "embedding_last_error", "") or "")
        payload["last_error"] = last_error

        # 已索引 = **当前这个向量空间里可用的**向量条数（按空间过滤，
        # 换了模型/维度是换空间，旧行不该算进新空间的头）
        try:
            payload["indexed_count"] = int(
                await self.db.call(
                    "count_topic_vectors",
                    provider_id=resolved["id"],
                    space_fingerprint=str(getattr(space, "fingerprint", "") or ""),
                    status="ready",
                )
            )
        except Exception as exc:
            payload["indexed_count"] = 0
            payload["reason"] = payload["reason"] or f"读向量表条数失败（按 0 报）：{exc}"
        return json_response(payload)

    async def api_embedding_index_clear(self):
        """清空语义索引（唯一的写操作）：只清索引队列 + 该 scope 的向量行。

        管理员校验沿用本文件既有的 ``_guard()``（编辑器登录＝管理员）；可选
        ``scope_id``（缺省＝全部会话组，因为 B1 **只按会话组隔离**）。
        **绝不动谈资本体与来源事件**：只调队列的 ``clear``，它内部只碰
        ``topic_index_queue`` 与 ``topic_vectors`` 两张表。
        """

        try:
            payload = await request.json(default={}) or {}
        except Exception:
            payload = {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        scope_raw = str(payload.get("scope_id") or "").strip()
        scope_id = self._scope(scope_raw) if scope_raw else ""
        view = self._embedding_runtime_view()
        resolved = view["resolved"]
        queue = view["queue"]
        reason = ""
        cleared_queue = 0
        cleared_vectors = 0
        if not resolved["id"]:
            reason = "未配置 embedding 供应商，语义检索关闭，没有索引可清"
        elif queue is None:
            reason = view["problem"] or "语义检索没装起来，没有索引可清"
        else:
            # 两张表分开数：queue 只报队列行数，向量行单独报，两个计数才分得清。
            # 队列的 clear() 返回的是「队列行 + 向量行」的和，这里不用它报数。
            fingerprint = str(getattr(view["space"], "fingerprint", "") or "")
            try:
                cleared_queue = int(
                    await self.db.call("clear_topic_index", scope_id=scope_id or None)
                )
                cleared_vectors = int(
                    await self.db.call(
                        "delete_topic_vectors_for_scope",
                        provider_id=resolved["id"],
                        space_fingerprint=fingerprint,
                        scope_id=scope_id,
                    )
                )
            except Exception as exc:
                reason = f"清索引失败：{exc}"
        return json_response(
            {
                "cleared_queue": cleared_queue,
                "cleared_vectors": cleared_vectors,
                "scope_id": scope_id,
                "reason": reason,
            }
        )

    async def api_embedding_index_rescan(self):
        """重建语义索引：把"当前有效、但当前空间里还没有向量"的谈资重新入队。

        这是 ``TopicIndexQueue.rescan`` 的**唯一触发路径**（改动前宿主侧只注册了
        providers / status / index/clear，换 provider、换模型维度、或者早于索引功能建
        的老谈资都永远补不上向量）。可选 ``scope_id`` 缺省＝全部会话组，给了就只重扫
        那一组；可选 ``limit`` 限制一次入队的条数（缺省走队列自己的 ``DEFAULT_RESCAN_LIMIT``），
        想一次扫完就传个大值。

        **渐进不阻塞**：这里只负责把作业行排上，真正的向量由队列后台 tick 算（和素材登记
        、手工谈资同一条路），所以返回的 ``added`` 是"这次排上的条数"，不是"算完的条数"。
        没配 provider / 队列没装起来时**返回 ok + 中文说明、不 500**，前端照常显示。
        """

        try:
            payload = await request.json(default={}) or {}
        except Exception:
            payload = {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        scope_raw = str(payload.get("scope_id") or "").strip()
        scope_id = self._scope(scope_raw) if scope_raw else ""
        view = self._embedding_runtime_view()
        resolved = view["resolved"]
        queue = view["queue"]
        reason = ""
        added = 0
        cleared = 0
        if not resolved["id"]:
            reason = "未配置 embedding 供应商，语义检索关闭，没有索引可重建"
        elif queue is None:
            reason = view["problem"] or "语义检索没装起来，没有索引可重建"
        else:
            limit = payload.get("limit")
            kwargs: dict[str, Any] = {"scope_id": scope_id}
            if limit is not None:
                kwargs["limit"] = limit
            try:
                outcome = await queue.rescan(**kwargs) or {}
                added = int(outcome.get("added") or 0)
                cleared = int(outcome.get("cleared") or 0)
            except Exception as exc:
                reason = f"重建索引失败：{exc}"
        return json_response(
            {
                "ok": True,
                "added": added,
                "cleared": cleared,
                "scope_id": scope_id,
                "reason": reason,
            }
        )

    async def api_embedding_memory_rebuild(self):
        """一键重建记忆向量：清掉"不属于当前向量空间"的旧行，返回清掉的条数。

        记忆的向量是**按轮现算 + 缓存**的（不排队、不落索引），所以"重建"不等于"重新
        算一遍"：

        * 换了 embedding 模型 → 空间指纹变了 → 旧空间的缓存下次召回一律不会命中，留着
          只是占地方；这个端点把它们清掉，下一轮自然按新模型算。
        * 没换模型时它几乎什么都不做（当前空间的行原样保留），所以可以随便点。

        没配 provider 时返回 ok + 中文说明、不 500；``force`` 传 true 时连当前空间的缓存
        一起清（想彻底重算时用）。
        """

        try:
            payload = await request.json(default={}) or {}
        except Exception:
            payload = {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        force = bool(payload.get("force"))
        view = self._embedding_runtime_view()
        resolved = view["resolved"]
        queue = view["queue"]
        cleared = 0
        remaining = 0
        reason = ""
        if not resolved["id"]:
            reason = "未配置 embedding 供应商，记忆不走向量通道，没有缓存要清"
        else:
            provider_id = str(resolved["id"])
            space = view.get("space")
            fingerprint = str(getattr(space, "fingerprint", "") or "")
            if not fingerprint:
                reason = "向量空间还没定下来（缺空间指纹），这次不清缓存"
            else:
                try:
                    if force:
                        cleared = int(
                            await self.db.call(
                                "delete_memory_vectors_for_space",
                                provider_id=provider_id,
                                space_fingerprint=fingerprint,
                            )
                            or 0
                        )
                    else:
                        cleared = int(
                            await self.db.call(
                                "delete_memory_vectors_not_in_space",
                                provider_id=provider_id,
                                space_fingerprint=fingerprint,
                            )
                            or 0
                        )
                    remaining = int(
                        await self.db.call(
                            "count_memory_vectors", provider_id=provider_id
                        )
                        or 0
                    )
                except Exception as exc:
                    reason = f"清记忆向量缓存失败：{exc}"
        warm: dict[str, Any] = {"started": False, "running": False, "reason": "未配置 embedding 供应商"}
        if resolved["id"] and bool(payload.get("warm", True)):
            engine = getattr(self, "engine", None)
            starter = getattr(engine, "start_memory_warm", None)
            if starter is not None:
                try:
                    warm = starter(limit=int(payload.get("limit") or 0) or 0)
                except Exception as exc:
                    warm = {"started": False, "running": False, "reason": f"预热没起来：{exc}"}
        return json_response(
            {
                "ok": True,
                "cleared": cleared,
                "remaining": remaining,
                "force": force,
                "provider_id": str(resolved["id"]),
                "reason": reason,
                "warm": warm,
            }
        )

    async def api_embedding_memory_warm(self):
        """记忆向量预热进度：按钮点完轮询这一个端点就够了（只读，不触发任何工作）。"""

        engine = getattr(self, "engine", None)
        reader = getattr(engine, "memory_warm_state", None)
        if reader is None:
            return json_response({"ok": True, "running": False, "reason": "引擎还没起来"})
        try:
            state = reader()
        except Exception as exc:
            return json_response({"ok": False, "running": False, "reason": f"读预热进度失败：{exc}"})
        return json_response({"ok": True, **dict(state or {})})

    async def _vision_cache_stats(self) -> dict[str, Any]:
        try:
            stats = await self.db.call("image_cache_stats")
        except Exception:
            stats = {"entries": 0, "hits": 0}
        vision = getattr(self, "vision", None)
        stats["session_hits"] = int(getattr(vision, "hits", 0) or 0)
        return stats

    def _growth_store(self):
        """成长资产的目录（与 state.db 同级的 ``growth/``）。"""

        from ...core.growth_assets import AssetStore

        return AssetStore(os.path.join(self.data_dir, "growth"))

    async def api_skills(self):
        """只读：内置 skill + 库里自己加的（含状态、步骤与缺哪些能力）。

        ``Skill.view_dict()`` 已经是接口形状（列表、步骤 ``{"text","action"}``），
        但 rows 这份是给 ``/skills`` 单用的；``learning`` 里那份字段一样。
        """

        guard = self._guard()
        if guard is not None:
            return guard
        pool = self.engine.skill_capability_pool()
        builtins = self.engine.builtin_skills(now=self.engine._now())
        rows = []
        for skill in builtins:
            item = skill.view_dict()
            item["missing_capabilities"] = list(
                skill_policy.missing_capabilities(skill, pool)
            )
            rows.append(item)
        builtin_ids = {row["skill_id"] for row in rows}
        try:
            stored = await self.db.call("list_vw_skills", limit=100)
        except Exception:
            stored = []
        usage_map = {
            str(r.get("skill_id") or ""): (int(r.get("use_count") or 0), float(r.get("last_used_at") or 0.0))
            for r in (stored or ())
            if str(r.get("skill_id") or "")
        }
        for item in rows:
            if item.get("skill_id") in usage_map:
                item["use_count"], item["last_used_at"] = usage_map[item["skill_id"]]
        for row in stored or []:
            skill = skill_policy.from_row(row)
            if skill is None or skill.skill_id in builtin_ids or skill.scope.startswith('learning:'):
                continue
            if skill.builtin:
                # 库里的 official 行只是迁移镜像；真相是 skills/*.md
                continue
            item = skill.view_dict()
            item["missing_capabilities"] = list(
                skill_policy.missing_capabilities(skill, pool)
            )
            rows.append(item)
        return json_response({"total": len(rows), "skills": rows})

    async def api_learning(self):
        """她学到了什么：经验计数、最近几条、skill 清单、上次整理干了什么。"""

        guard = self._guard()
        if guard is not None:
            return guard
        sid = self._scope(request.query.get('session', ''))
        data = await self.engine.learning_section()
        allowed = self.engine.is_enabled(sid)
        rows = await agent_learning.growth(self.engine, sid) if allowed else []
        counts = {key: sum(r['status'] == key for r in rows) for key in data['counts']}
        data.update(recent=rows, total=len(rows), counts=counts, session=sid,
                    note=self.engine._learning_note(counts, [], {}))
        visible = []
        for skill in data['skills']:
            if not skill.get('scope', '').startswith('learning:'):
                visible.append(skill)
            elif allowed and await agent_learning.flow_parent(self.engine, sid, skill_policy.from_row(skill)):
                visible.append(skill)
        data['skills'] = visible
        data['skill_counts'] = {k: sum(s['status'] == k for s in data['skills']) for k in data['skill_counts']}
        data['last_tidy'] = {'at': data['last_tidy'].get('at')}
        if allowed:
            data['last_analysis'] = await self.db.call('kv_get', 'reflection:last:' + self.engine.scope_id(sid))
            state = await self.engine.load_state(self.engine.state_key(sid), cold_start=False)
            data['last_reflection'] = getattr(state, 'skill_reflect_at', 0)
        return json_response(data)

    async def api_learning_change(self):
        body = await request.json(default={})
        if not isinstance(body, dict):
            return json_response({'ok': False}, status_code=400)
        guard = self._guard(body)
        if guard is not None:
            return guard
        sid = self._scope(str(body.get('session') or ''))
        key = str(body.get('experience_id') or '')
        ok = await agent_learning.manage(self.engine, sid, key, body.get('revision'), body.get('action'))
        return json_response({'ok': ok, 'reason': '' if ok else '范围、版本或证据已变化，未执行。'})

    async def api_skill_status(self):
        """页面上管理一个 skill：``{skill_id, action}``，action 为 promote / revoke。"""

        guard = self._guard()
        if guard is not None:
            return guard
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            return json_response({'ok': False}, status_code=400)
        skill_id = str(payload.get("skill_id") or "")
        action = str((payload or {}).get("action") or "promote")
        result = await self.engine.set_skill_status(skill_id, action, session_id=self._scope(payload.get('session')))
        return json_response(result, status_code=200 if result.get("ok") else 400)

    @staticmethod
    def _skill_list(value: Any) -> list[str]:
        """页面来的「一步一行」「逗号/竖线分开」都能收（用户 m5221）。"""

        if isinstance(value, (list, tuple)):
            return [str(item).strip() for item in value if str(item).strip()]
        text = str(value or "")
        return [part.strip() for part in re.split(r"[\n|；;]", text) if part.strip()]

    async def api_skill_files(self):
        """内置流程的文件列表：``[{file, title, steps, text}]``（用户 m12067）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        files = []
        for item in self.engine.skill_file_items():
            name = str(item.get("file") or "")
            body = ""
            if name:
                try:
                    body = (self.engine.skills_dir() / name).read_text(
                        encoding="utf-8", errors="replace"
                    )
                except OSError:
                    body = ""
            raw_steps = list(item.get("steps") or ())
            steps_json = [
                step.as_dict() if hasattr(step, "as_dict") else step
                for step in raw_steps
            ]
            files.append(
                {
                    "file": name,
                    "title": str(item.get("title") or ""),
                    "steps": steps_json,
                    "text": body,
                }
            )
        return json_response(
            {"ok": True, "path": str(self.engine.skills_dir()), "files": files}
        )

    async def api_skill_file_save(self):
        """保存一份内置流程：``{file, text}``——写回 ``skills/<file>.md``。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        result = self.engine.save_skill_file(payload.get("file"), payload.get("text"))
        return json_response(result, status_code=200 if result.get("ok") else 400)

    async def api_skill_file_reset(self):
        """把内置流程还原成默认（用户改坏了时的兜底）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        result = self.engine.reset_skill_files()
        return json_response(result, status_code=200 if result.get("ok") else 400)

    async def api_skill_folder(self):
        """在资源管理器里打开内置流程文件夹。"""

        guard = self._guard()
        if guard is not None:
            return guard
        result = self.engine.open_skill_folder()
        return json_response(result, status_code=200 if result.get("ok") else 400)

    async def api_skill_create(self):
        """手动新增一条流程：``{title, steps, triggers?, capabilities?, note?, summary?, when_not?, verify?, tags?, scope?}``。

        ``steps`` 一行一步；想给某一步对上动作/工具，就写成 ``文字 → 动作 id``。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        title = str(payload.get("title") or "").strip()
        steps: list[Any] = []
        for part in self._skill_list(payload.get("steps")):
            if " → " in part:
                text, _, action = part.partition(" → ")
                steps.append({"text": text.strip(), "action": action.strip()})
            else:
                steps.append(part)
        if not title or not steps:
            return json_response(
                {"ok": False, "reason": "标题和至少一步都要写"}, status_code=400
            )
        result = await self.engine.create_skill(
            title=title,
            steps=steps,
            when_to_use=self._skill_list(payload.get("when_to_use") or payload.get("triggers")),
            capabilities=self._skill_list(payload.get("capabilities")),
            note=str(payload.get("note") or ""),
            summary=str(payload.get("summary") or ""),
            when_not=str(payload.get("when_not") or ""),
            verify=str(payload.get("verify") or ""),
            tags=self._skill_list(payload.get("tags")),
            scope=str(payload.get("scope") or ""),
        )
        return json_response(result, status_code=200 if result.get("ok") else 400)

    async def api_skill_delete(self):
        """删掉一条自己加的/她提炼的流程（内置的不许删）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        result = await self.engine.delete_skill(str(payload.get('skill_id') or ''), session_id=self._scope(payload.get('session')))
        return json_response(result, status_code=200 if result.get("ok") else 400)

    async def api_knowledge_tidy(self):
        """现在把"今天学到的"整理一遍（与睡觉时那次是同一个函数，只是不等节拍）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        result = await self.engine.tidy_knowledge(force=True)
        return json_response(result)

    def _knowledge_store(self) -> Any:
        """知识卡查询要用的同步库（``AsyncDatabase.raw``）；还没初始化就给 ``None``。"""

        return getattr(getattr(self, "db", None), "raw", None)

    async def api_knowledge_cards(self):
        """知识卡列表：``?limit=&offset=&q=&session=&include_expired=``。"""

        guard = self._guard()
        if guard is not None:
            return guard
        limit = min(500, max(1, request.query.get("limit", 200, type=int) or 200))
        offset = max(0, request.query.get("offset", 0, type=int) or 0)
        keyword = str(request.query.get("q", "") or "").strip()
        include_expired = str(request.query.get("include_expired", "") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        session_id = self._scope(request.query.get("session", ""))
        store = self._knowledge_store()
        if store is None:
            return json_response({"ok": False, "error": "数据库还没初始化"})
        try:
            result = await self.db.run(
                knowledge_card.list_cards,
                store,
                q=keyword,
                session_id=session_id,
                limit=limit,
                offset=offset,
                include_expired=include_expired,
            )
        except Exception as exc:  # noqa: BLE001 - 列表读失败也 200，前端按空表提示
            return json_response({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return json_response(
            {
                "ok": True,
                "total": int(result.get("total") or 0),
                "items": list(result.get("items") or []),
            }
        )

    async def api_knowledge_card_delete(self):
        """删掉若干张知识卡：``{"ids": [1, 2, 3]}`` → ``{"ok": true, "deleted": n}``。

        幂等：不存在 / 已经删掉的 id 直接跳过（不报错、不算进 ``deleted``）。
        """

        payload = await request.json(default={}) or {}
        if not isinstance(payload, dict):
            payload = {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        ids = payload.get("ids")
        if isinstance(ids, (str, int)):
            ids = [ids]
        if not isinstance(ids, (list, tuple)):
            ids = []
        store = self._knowledge_store()
        if store is None:
            return json_response({"ok": False, "error": "数据库还没初始化"})
        try:
            deleted = await self.db.run(knowledge_card.delete_cards, store, list(ids))
        except Exception as exc:  # noqa: BLE001
            return json_response({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return json_response({"ok": True, "deleted": int(deleted or 0)})

    async def api_plugin_drafts(self):
        """她写的插件草稿清单（用户 m31581）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        drafts = await asyncio.to_thread(self.engine.plugin_drafts)
        return json_response(
            {
                "ok": True,
                "drafts": drafts,
                "forge": self.engine.plugin_forge_section(),
                "host": self._plugin_host_dir(),
            }
        )

    async def api_plugin_draft_detail(self):
        """一份草稿的全文 + 二次校验结果（页面预览用）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        slug = str(payload.get("slug") or request.query.get("slug") or "").strip()
        detail = await asyncio.to_thread(self.engine.plugin_draft_detail, slug)
        return json_response(detail)

    async def api_plugin_draft_install(self):
        """人按下「装上」：这份草稿由**人**决定装，不看自装开关。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        slug = str(payload.get("slug") or "").strip()
        if not slug:
            return json_response({"ok": False, "reason": "要装哪一份？缺少 slug"}, status_code=400)
        result = await self.engine.install_plugin_draft(slug, who="editor")
        return json_response(result, status_code=200 if result.get("ok") else 400)

    async def api_plugin_draft_delete(self):
        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        slug = str(payload.get("slug") or "").strip()
        result = await asyncio.to_thread(self.engine.delete_plugin_draft, slug)
        return json_response(result, status_code=200 if result.get("ok") else 400)

    async def api_growth_assets(self):
        """只读：资产所有权清单（谁的、版本、能不能被升级覆盖）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        try:
            return json_response(self._growth_store().ownership())
        except Exception as exc:
            return json_response({"ok": False, "error": f"读资产清单失败：{exc}"})

    async def api_growth_backup(self):
        """备份：数据库 + 成长资产打进一个快照目录（只用只读拷贝，不动源文件）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        import time as _time

        from ...core.growth_assets import backup

        stamp = _time.strftime("%Y%m%d-%H%M%S")
        dest = os.path.join(self.data_dir, "backups", f"snapshot-{stamp}")
        report = backup(
            db_path=os.path.join(self.data_dir, "state.db"),
            growth_root=os.path.join(self.data_dir, "growth"),
            dest=dest,
        )
        return json_response(report.as_dict())

    async def api_growth_verify(self):
        """恢复演练：把快照读回来核对行数与资产条数（不覆盖现有数据）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        dest = str(request.query.get("dest", "") or "").strip()
        if not dest:
            return error_response("缺少 dest 参数（快照目录）")
        from ...core.growth_assets import verify_backup

        return json_response(verify_backup(dest))
