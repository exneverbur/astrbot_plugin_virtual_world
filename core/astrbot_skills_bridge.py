"""AstrBot 官方 SkillManager（SKILL.md）直连桥接与双向同步层（纯逻辑/文件 IO，fail-soft）。

生产环境直接操作宿主 ``data/skills/<name>/SKILL.md`` 与 ``data/skills.json``；
传入 ``skills_root`` 时则完全隔离在该目录内读写，确保单测与实机测试零污染。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import skills as skill_policy

SKILL_NAME_RE = re.compile(r"^[\w.-]{1,64}$")
LEARNED_PREFIX = "vw_learned_"
PLUGIN_SHIPPED_SKILLS: tuple[str, ...] = ("solis-extension-dev",)


def official_skill_slug_for(skill_id: Any) -> str:
    """为 Solis 学会的泛化 Skill 分配稳定且合法的 AstrBot 官方 Skill 目录名。"""

    raw = re.sub(r"[^\w.-]+", "_", str(skill_id or "").strip()).strip("_.")
    if not raw:
        return ""
    if raw.startswith("skill_"):
        raw = raw[6:]
    slug = (LEARNED_PREFIX + raw)[:64].strip("_.")
    return slug if SKILL_NAME_RE.match(slug) else ""


def _manager(skills_root: Any = None, *, plugins_root: Any = None):
    from astrbot.core.skills.skill_manager import SkillManager  # type: ignore

    root_str = str(skills_root) if skills_root else None
    mgr = SkillManager(skills_root=root_str)
    if skills_root:
        root_path = Path(skills_root)
        root_path.mkdir(parents=True, exist_ok=True)
        mgr.config_path = str(root_path / ".skills_config.json")
        mgr.sandbox_skills_cache_path = str(root_path / ".sandbox_skills_cache.json")
    if plugins_root:
        mgr.plugins_root = str(plugins_root)
    return mgr


def _safe_name(name: Any) -> str:
    clean = str(name or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        return ""
    if not SKILL_NAME_RE.match(clean):
        return ""
    return clean


def _find_skill(mgr: Any, name: str) -> Any:
    for item in list(mgr.list_skills(active_only=False) or ()):
        if str(getattr(item, "name", "") or "").strip() == name:
            return item
    return None


def _yaml_scalar(text: Any) -> str:
    return json.dumps(" ".join(str(text or "").split()), ensure_ascii=False)


def render_official_skill_md(name: str, description: str, body: str) -> str:
    """拼出符合 AstrBot / Codex / Claude Code 规范的 SKILL.md（含 YAML frontmatter）。"""

    clean_body = str(body or "").strip() or f"# {name}\n\n{description}\n"
    return (
        "---\n"
        f"name: {_yaml_scalar(name)}\n"
        f"description: {_yaml_scalar(description or name)}\n"
        "---\n\n"
        f"{clean_body}\n"
    )


def list_official_skills(*, skills_root: Any = None, active_only: bool = False) -> dict[str, Any]:
    """列出 AstrBot 官方 SkillManager 当前识别到的全部 Skill。"""

    try:
        mgr = _manager(skills_root)
        items = list(mgr.list_skills(active_only=active_only) or ())
    except Exception as exc:
        return {"ok": False, "reason": f"读取 AstrBot 官方 Skills 失败：{exc}", "skills": []}
    rows = []
    for item in items:
        rows.append(
            {
                "name": str(getattr(item, "name", "") or ""),
                "description": str(getattr(item, "description", "") or ""),
                "active": bool(getattr(item, "active", False)),
                "source_type": str(getattr(item, "source_type", "") or ""),
                "readonly": bool(getattr(item, "readonly", False)),
                "path": str(getattr(item, "path", "") or ""),
            }
        )
    return {"ok": True, "skills": rows, "total": len(rows)}


def read_official_skill(name: Any, *, skills_root: Any = None) -> dict[str, Any]:
    """读取指定官方 Skill 的完整 SKILL.md 正文。"""

    clean = _safe_name(name)
    if not clean:
        return {"ok": False, "reason": "Skill 名称不合法（仅允许 1~64 位字母、数字、下划线、点或连字符）。"}
    try:
        mgr = _manager(skills_root)
        hit = _find_skill(mgr, clean)
        if hit is None:
            return {"ok": False, "reason": f"找不到名为「{clean}」的官方 Skill。"}
        fpath = Path(str(getattr(hit, "path", "") or ""))
        if not fpath.is_file():
            fpath = Path(str(mgr.skills_root)) / clean / "SKILL.md"
        if not fpath.is_file():
            return {"ok": False, "reason": f"官方 Skill「{clean}」的 SKILL.md 文件不可直接读取。"}
        content = fpath.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return {"ok": False, "reason": f"读取官方 Skill 失败：{exc}"}
    return {
        "ok": True,
        "name": clean,
        "description": str(getattr(hit, "description", "") or ""),
        "active": bool(getattr(hit, "active", False)),
        "readonly": bool(getattr(hit, "readonly", False)),
        "source_type": str(getattr(hit, "source_type", "") or ""),
        "path": str(fpath),
        "content": content[:12000],
        "truncated": len(content) > 12000,
    }


def upsert_official_skill(
    name: Any,
    description: Any,
    body: Any,
    *,
    active: bool = True,
    skills_root: Any = None,
) -> dict[str, Any]:
    """创建或更新一条本地 AstrBot 官方 Skill（``<skills_root>/<name>/SKILL.md``）。"""

    clean = _safe_name(name)
    if not clean:
        return {"ok": False, "reason": "Skill 名称不合法（仅允许 1~64 位字母、数字、下划线、点或连字符）。"}
    desc_text = " ".join(str(description or "").split())[:300]
    if not desc_text:
        return {"ok": False, "reason": "缺少 Skill 一句话说明 description（AstrBot 靠它触发匹配）。"}
    try:
        mgr = _manager(skills_root)
        existing = _find_skill(mgr, clean)
        if existing is not None:
            if bool(getattr(existing, "readonly", False)) or str(
                getattr(existing, "source_type", "") or ""
            ) in {"sandbox_only", "plugin"}:
                return {"ok": False, "reason": f"「{clean}」属于只读/插件自带或沙盒预设 Skill，不允许覆盖修改。"}
        skill_dir = Path(str(mgr.skills_root)) / clean
        skill_dir.mkdir(parents=True, exist_ok=True)
        skill_md = skill_dir / "SKILL.md"
        text = render_official_skill_md(clean, desc_text, str(body or ""))
        skill_md.write_text(text, encoding="utf-8")
        mgr.set_skill_active(clean, bool(active))
    except Exception as exc:
        return {"ok": False, "reason": f"写入官方 Skill 失败：{exc}"}
    return {
        "ok": True,
        "name": clean,
        "active": bool(active),
        "path": str(skill_md),
        "summary": f"已保存官方 Skill「{clean}」（active={bool(active)}）",
    }


def set_official_skill_active(
    name: Any, *, active: bool, skills_root: Any = None
) -> dict[str, Any]:
    """启用或停用一条 AstrBot 官方 Skill。"""

    clean = _safe_name(name)
    if not clean:
        return {"ok": False, "reason": "Skill 名称不合法。"}
    try:
        mgr = _manager(skills_root)
        hit = _find_skill(mgr, clean)
        if hit is None:
            return {"ok": False, "reason": f"找不到官方 Skill「{clean}」。"}
        mgr.set_skill_active(clean, bool(active))
    except Exception as exc:
        return {"ok": False, "reason": f"切换官方 Skill 状态失败：{exc}"}
    return {
        "ok": True,
        "name": clean,
        "active": bool(active),
        "summary": f"已将官方 Skill「{clean}」设为{'启用' if active else '停用'}",
    }


def delete_official_skill(name: Any, *, skills_root: Any = None) -> dict[str, Any]:
    """删除一条本地创建的 AstrBot 官方 Skill（只读/插件/沙盒 Skill 受保护拒绝删除）。"""

    clean = _safe_name(name)
    if not clean:
        return {"ok": False, "reason": "Skill 名称不合法。"}
    try:
        mgr = _manager(skills_root)
        hit = _find_skill(mgr, clean)
        if hit is None:
            return {"ok": False, "reason": f"找不到官方 Skill「{clean}」。"}
        mgr.delete_skill(clean)
    except Exception as exc:
        return {"ok": False, "reason": f"删除官方 Skill 失败：{exc}"}
    return {"ok": True, "name": clean, "summary": f"已删除官方 Skill「{clean}」"}


def sync_vw_skill_to_official(
    skill: skill_policy.Skill | Mapping[str, Any],
    *,
    skills_root: Any = None,
) -> dict[str, Any]:
    """把 Solis 学会并激活的泛化 Skill 同步写成 AstrBot 官方 ``SKILL.md``。"""

    item = (
        skill
        if isinstance(skill, skill_policy.Skill)
        else skill_policy.from_row(skill)
    )
    if item is None or not item.skill_id:
        return {"ok": False, "reason": "无效的 Skill"}
    if item.source not in (skill_policy.SOURCE_AGENT, skill_policy.SOURCE_DERIVED):
        return {"ok": False, "reason": "内置官方流程不重复写入宿主 Skills"}
    if item.scope.startswith('learning:'):
        return {"ok": False, "reason": "仅限本组的方法不能同步到全局目录"}
    if not item.active:
        return {"ok": False, "reason": "非启用状态的 Skill 不同步"}
    slug = official_skill_slug_for(item.skill_id)
    if not slug:
        return {"ok": False, "reason": "无法生成合法的官方 Skill 名称"}
    desc = f"[Solis 习得] {item.title}：{item.summary or '已验证可复用能力'}"
    lines = [
        f"# {item.title}",
        "",
        f"> 本技能由 Solis 实操验证后自动同步（源 id：`{item.skill_id}`，版本 v{int(item.version or 1)}）。",
        "",
    ]
    if item.summary:
        lines.extend(["## 适用范围", item.summary, ""])
    if item.when_to_use:
        lines.extend(["## 触发场景", *[f"- {w}" for w in item.when_to_use], ""])
    if item.when_not:
        lines.extend(["## 何时不用", item.when_not, ""])
    if item.steps:
        lines.append("## 标准执行步骤")
        for idx, st in enumerate(item.steps, 1):
            act = f"（动作/工具：`{st.action}`）" if st.action else ""
            lines.append(f"{idx}. {st.text}{act}")
        lines.append("")
    if item.verify:
        lines.extend(["## 交付验收标准", item.verify, ""])
    if item.note:
        lines.extend(["## 已验证案例", item.note, ""])
    return upsert_official_skill(
        slug,
        desc,
        "\n".join(lines),
        active=True,
        skills_root=skills_root,
    )


def unsync_vw_skill_from_official(
    skill_id: Any, *, skills_root: Any = None
) -> dict[str, Any]:
    """当 Solis 的某条 Skill 被撤销或删除时，顺带移除其自动同步的官方 SKILL.md 副本。"""

    slug = official_skill_slug_for(skill_id)
    if not slug:
        return {"ok": False, "reason": "无效 skill_id"}
    return delete_official_skill(slug, skills_root=skills_root)


def activate_managed_official_skills(
    vw_skills: Sequence[Mapping[str, Any]],
    *,
    skills_root: Any = None,
    plugins_root: Any = None,
) -> dict[str, Any]:
    """插件启用/初始化时，自动启用随插件内置技能并全量恢复习得的 ``vw_learned_*`` 官方技能。"""

    try:
        mgr = _manager(skills_root, plugins_root=plugins_root)
        existing = list(mgr.list_skills(active_only=False) or ())
    except Exception as exc:
        return {"ok": False, "reason": f"初始化官方 Skills 失败：{exc}"}

    existing_names = {str(getattr(item, "name", "") or "").strip() for item in existing}
    enabled_plugin_skills: list[str] = []
    for name in PLUGIN_SHIPPED_SKILLS:
        if name in existing_names:
            try:
                mgr.set_skill_active(name, True)
                enabled_plugin_skills.append(name)
            except Exception:
                pass

    desired_slugs: set[str] = set()
    synced_learned: list[str] = []
    for row in vw_skills or ():
        item = (
            row
            if isinstance(row, skill_policy.Skill)
            else skill_policy.from_row(row)
        )
        if item is None or not item.active or item.scope.startswith('learning:'):
            continue
        if item.source not in (skill_policy.SOURCE_AGENT, skill_policy.SOURCE_DERIVED):
            continue
        slug = official_skill_slug_for(item.skill_id)
        if not slug:
            continue
        desired_slugs.add(slug)
        res = sync_vw_skill_to_official(item, skills_root=skills_root)
        if res.get("ok"):
            synced_learned.append(slug)

    removed_stale: list[str] = []
    for item in existing:
        name = str(getattr(item, "name", "") or "").strip()
        if not name.startswith(LEARNED_PREFIX) or name in desired_slugs:
            continue
        if bool(getattr(item, "readonly", False)) or str(
            getattr(item, "source_type", "") or ""
        ) in {"sandbox_only", "plugin"}:
            continue
        try:
            mgr.delete_skill(name)
            removed_stale.append(name)
        except Exception:
            pass

    return {
        "ok": True,
        "enabled_plugin_skills": enabled_plugin_skills,
        "synced_learned": synced_learned,
        "removed_stale": removed_stale,
    }


def deactivate_managed_official_skills(
    *, skills_root: Any = None, plugins_root: Any = None
) -> dict[str, Any]:
    """插件禁用/停止时，停用随插件内置技能并移除自动生成的 ``vw_learned_*`` 官方副本（不删用户自有 Skill）。"""

    try:
        mgr = _manager(skills_root, plugins_root=plugins_root)
        existing = list(mgr.list_skills(active_only=False) or ())
    except Exception as exc:
        return {"ok": False, "reason": f"清理官方 Skills 失败：{exc}"}

    existing_by_name = {
        str(getattr(item, "name", "") or "").strip(): item for item in existing
    }
    disabled_plugin_skills: list[str] = []
    for name in PLUGIN_SHIPPED_SKILLS:
        if name in existing_by_name:
            try:
                mgr.set_skill_active(name, False)
                disabled_plugin_skills.append(name)
            except Exception:
                pass

    removed_learned: list[str] = []
    for name, item in existing_by_name.items():
        if not name.startswith(LEARNED_PREFIX):
            continue
        if bool(getattr(item, "readonly", False)) or str(
            getattr(item, "source_type", "") or ""
        ) in {"sandbox_only", "plugin"}:
            continue
        try:
            mgr.delete_skill(name)
            removed_learned.append(name)
        except Exception:
            pass

    return {
        "ok": True,
        "disabled_plugin_skills": disabled_plugin_skills,
        "removed_learned": removed_learned,
    }
