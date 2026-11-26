"""简易人设、声音样例、人设体检与并发测评剧本控制器。"""

from __future__ import annotations

from typing import Any
from ...adapters import AstrBotLLM
from astrbot.api.web import error_response
from astrbot.api.web import json_response
from astrbot.api.web import request

from .base import BaseController, _main_override


class PersonaController(BaseController):
    async def api_persona_source(self):
        """编辑器「从 AstrBot 导入」用：把 AstrBot 给这个会话的人设读出来。

        插件默认就是用它（``world.persona.mode = astrbot``）；这里只是给个入口，
        让用户能把手上那份人格一键抄进配置里，从此跟着预设走。
        """

        guard = self._guard()
        if guard is not None:
            return guard
        session_id = self._scope(request.query.get("session", ""))
        persona = getattr(self, "persona_port", None)
        if persona is None or not hasattr(persona, "astrbot_persona_text"):
            return error_response("人设通道还没就绪")
        text = await persona.astrbot_persona_text(session_id)
        return json_response(
            {
                "session": session_id,
                "text": text,
                "chars": len(text),
                "mode": str(getattr(self.engine.world.persona, "mode", "astrbot")),
            }
        )

    async def api_persona_brief(self):
        """简易人设：按人格缓存。POST 时 ``generate=true`` 表示用模型从主人设生成。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = str(
            payload.get("session") or request.query.get("session", "") or ""
        )
        if not session_id:
            return error_response("缺少 session 参数")
        if request.method == "POST" or str(request.query.get("_method", "")).upper() == "POST":
            if payload.get("generate"):
                # 编辑器刚改过、还没保存的角色卡优先：向导里写完人设就点生成时，
                # 读配置只会拿到旧那份。
                brief = await self.engine.generate_persona_brief(
                    session_id, persona_text=str(payload.get("persona") or "")
                )
                if not brief:
                    return error_response(
                        "生成失败：先确认「生成器模型」可用，而且这个会话能读到人设"
                    )
            else:
                await self.engine.save_persona_brief(
                    session_id, str(payload.get("brief") or "")
                )
            state = await self.engine.persona_brief_state(session_id)
            return json_response({"ok": True, "persona_brief": state})
        return json_response({"persona_brief": await self.engine.persona_brief_state(session_id)})

    def _voice_sample_payload(self) -> dict[str, Any]:
        persona = self.engine.world.persona
        return {
            "samples": self.engine.persona_samples(),
            "candidates": [
                dict(item)
                for item in list(getattr(persona, "sample_candidates", None) or [])
                if isinstance(item, dict) and str(item.get("text") or "").strip()
            ],
            "scenes": [
                {"id": key, "label": label}
                for key, label in self.engine.prompts.VOICE_SCENES
            ],
            "per_turn": int(getattr(persona, "samples_per_turn", 3) or 3),
            "max": int(getattr(persona, "samples_max", 12) or 12),
            "candidates_max": int(getattr(persona, "candidates_max", 80) or 80),
        }

    async def api_voice_samples(self):
        """看样例库 + 可用的场景清单。"""

        guard = self._guard()
        if guard is not None:
            return guard
        return json_response(self._voice_sample_payload())

    async def api_voice_samples_generate(self):
        """让内容生成模型按场景出候选（草稿，不落库）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session"))
        if not session_id:
            return error_response("缺少 session（要拿它的角色卡去生成）")
        scenes = payload.get("scenes")
        picked = [str(item) for item in scenes] if isinstance(scenes, list) else None
        result = await self.engine.generate_voice_samples(
            session_id, picked, persona_text=str(payload.get("persona") or "")
        )
        if not result.get("ok"):
            return error_response(str(result.get("reason") or "生成失败"))
        return json_response({**result, **{"scenes_meta": self._voice_sample_payload()["scenes"]}})

    async def api_voice_samples_from_chat(self):
        """从近期聊天留档里挑她说过、而且被接住了的话，当样例候选（不落库）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session"))
        if not session_id:
            return error_response("缺少 session")
        try:
            limit = max(1, min(40, int(payload.get("limit") or 12)))
        except (TypeError, ValueError):
            limit = 12
        async with self.engine.session_state(session_id) as state:
            found = self.engine.voice_sample_candidates_from_chat(state, limit=limit)
        return json_response(
            {"ok": True, "candidates": found, "note": "" if found else "这段时间没挑出合适的"}
        )

    async def api_voice_samples_save(self):
        """把挑中的样例写进世界配置（落库前先留一份历史）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        raw_samples = payload.get("samples")
        if not isinstance(raw_samples, list):
            return error_response("samples 必须是数组")
        persona = self.engine.world.persona
        limit = max(1, int(getattr(persona, "samples_max", 12) or 12))
        candidates_limit = max(1, int(getattr(persona, "candidates_max", 80) or 80))
        cleaned: list[dict[str, Any]] = []
        for index, item in enumerate(raw_samples):
            if not isinstance(item, dict):
                continue
            text = " ".join(str(item.get("text") or "").split())
            if not text:
                continue
            cleaned.append(
                {
                    "id": str(item.get("id") or f"s{index + 1}"),
                    "scene": str(item.get("scene") or ""),
                    "label": str(item.get("label") or ""),
                    "move": " ".join(str(item.get("move") or "").split())[:20],
                    "text": text[:120],
                    "source": str(item.get("source") or "model"),
                }
            )
        if len(cleaned) > limit:
            return error_response(f"最多留 {limit} 条，先删掉几条再存")
        # 候选池：可选一起存。攒着不动，只有「采用」才会挪进上面的样例库
        raw_candidates = payload.get("candidates")
        candidates: list[dict[str, Any]] | None = None
        if isinstance(raw_candidates, list):
            candidates = []
            for index, item in enumerate(raw_candidates):
                if not isinstance(item, dict):
                    continue
                text = " ".join(str(item.get("text") or "").split())
                if not text:
                    continue
                candidates.append(
                    {
                        "id": str(item.get("id") or f"c{index + 1}"),
                        "scene": str(item.get("scene") or ""),
                        "label": str(item.get("label") or ""),
                        "move": " ".join(str(item.get("move") or "").split())[:20],
                        "text": text[:120],
                        "context": " ".join(str(item.get("context") or "").split())[:60],
                        "source": str(item.get("source") or "model"),
                    }
                )
            candidates = candidates[-candidates_limit:]
        world = self.store.raw_world()
        persona_raw = dict(world.get("persona") or {})
        persona_raw["samples"] = cleaned
        if candidates is not None:
            persona_raw["sample_candidates"] = candidates
        if payload.get("per_turn") is not None:
            try:
                persona_raw["samples_per_turn"] = max(1, min(6, int(payload["per_turn"])))
            except (TypeError, ValueError):
                pass
        world["persona"] = persona_raw
        warnings = self.store.save_world(world, reason="改动声音样例")
        self.engine.reload_config()
        return json_response({"ok": True, "warnings": warnings, **self._voice_sample_payload()})

    async def api_eval_run(self):
        """把剧本并发跑一遍：带着完整提示词，收集她的真实回复（不写任何状态）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session"))
        if not session_id:
            return error_response("缺少 session")
        rounds = payload.get("rounds")
        if not isinstance(rounds, list) or not rounds:
            return error_response("缺少 rounds（要按剧本跑的问题）")
        if len(rounds) > 30:
            return error_response("一次最多跑 30 轮")
        try:
            concurrency = int(payload.get("concurrency") or 3)
        except (TypeError, ValueError):
            concurrency = 3
        provider_id = str(payload.get("provider_id") or "").strip()
        llm = AstrBotLLM(self, provider_id or self.llm_provider_id, sampling=self.sampling_params())
        director_id = str(payload.get("director_provider_id") or "").strip()
        result = await self.engine.run_eval(
            session_id,
            [dict(item) for item in rounds if isinstance(item, dict)],
            llm=llm,
            concurrency=concurrency,
            variant=str(payload.get("variant") or "full"),
            director_llm=AstrBotLLM(
                self,
                director_id or self.judge_provider_id,
                sampling=self.sampling_params(),
            ),
        )
        if not result.get("ok"):
            return error_response(str(result.get("reason") or "跑失败"))
        return json_response(result)

    async def api_eval_script(self):
        """生成测评剧本：同一个剧本拿去跑不同模型，比"谁更像她"。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session"))
        if not session_id:
            return error_response("缺少 session")
        try:
            rounds = int(payload.get("rounds") or 20)
        except (TypeError, ValueError):
            rounds = 20
        result = await self.engine.generate_eval_script(session_id, rounds)
        if not result.get("ok"):
            return error_response(str(result.get("reason") or "生成失败"))
        return json_response(result)

    async def api_persona_review(self):
        """体检人设：返回问题清单 + 可逐条采纳的改动（**不落库**）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        session_id = self._scope(payload.get("session"))
        if not session_id:
            return error_response("缺少 session")
        result = await self.engine.review_persona(session_id)
        if not result.get("ok"):
            return error_response(str(result.get("reason") or "体检失败"))
        return json_response(result)

    async def api_persona_apply(self):
        """把挑中的改动写进角色卡（写前自动留一份历史）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        rewrites = payload.get("rewrite") if isinstance(payload.get("rewrite"), list) else []
        adds = payload.get("add") if isinstance(payload.get("add"), list) else []
        result = self.engine.apply_persona_changes(rewrites, adds)
        if not result.get("ok"):
            return error_response(str(result.get("reason") or "应用失败"))
        return json_response(result)
