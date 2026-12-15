"""世界编辑：受控读写、动作定义、配置校验与热重载。由 TickScheduleSubsystem 共享引擎状态。"""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Mapping

from ..models import REQUIRED_BUILTIN_ACTIONS


class WorldEditorMixin:
    """世界编辑：受控读写、动作定义、配置校验与热重载。"""

    def world_edit_enabled(self) -> bool:
        """是否允许通过受控工具 vw_world_edit 增改世界场景与自定义动作。"""

        if not self.agent_action_enabled():
            return False
        return bool(getattr(getattr(self.world, "agent", None), "world_edit_enabled", True))

    def add_action_to_world(self, spec: Mapping[str, Any]) -> dict[str, Any]:
        """把一条动作写进世界配置并热加载（同 id 的更新，不同 id 的追加）。"""

        item = dict(spec or {})
        action_id = str(item.get("id") or "").strip()
        if not action_id:
            return {"ok": False, "reason": "动作没有 id"}
        # 世界配置在 store 上（引擎本身没有 raw_world 这个方法，2026-10-19 真机自检逮到过）
        raw = self.store.raw_world()
        actions = raw.get("actions")
        if not isinstance(actions, list):
            actions = []
        merged = False
        for index, existing in enumerate(list(actions)):
            if isinstance(existing, dict) and str(existing.get("id") or "") == action_id:
                actions[index] = {**existing, **item}
                merged = True
                break
        if not merged:
            actions.append(item)
        raw["actions"] = actions
        try:
            warnings = self.store.save_world(raw, reason="装上她写的插件")
        except Exception as exc:
            return {"ok": False, "reason": f"写世界配置失败：{exc}"}
        self.reload_config()
        return {
            "ok": True,
            "action_id": action_id,
            "updated": merged,
            "warnings": list(warnings or []),
        }

    def inspect_world_content(self, *, scope: str = "all") -> dict[str, Any]:
        """只读查看当前世界配置里的区域、场景节点、连通路线与动作。"""

        raw = self.store.raw_world() if getattr(self, "store", None) is not None else {}
        want = str(scope or "all").strip().lower()
        zones = [
            {
                "id": str(z.get("id") or ""),
                "name": str(z.get("name") or ""),
                "is_home": bool(z.get("is_home", False)),
                "note": str(z.get("note") or "")[:80],
            }
            for z in (raw.get("zones") or ())
            if isinstance(z, Mapping) and str(z.get("id") or "")
        ]
        nodes = [
            {
                "id": str(n.get("id") or ""),
                "name": str(n.get("name") or ""),
                "zone_id": str(n.get("zone_id") or ""),
                "prompt": str(n.get("prompt") or "")[:80],
            }
            for n in (raw.get("nodes") or ())
            if isinstance(n, Mapping) and str(n.get("id") or "")
        ]
        edges = [
            {
                "from": str(e.get("from") or ""),
                "to": str(e.get("to") or ""),
                "ticks": int(e.get("ticks") or 1),
                "bidirectional": bool(e.get("bidirectional", True)),
            }
            for e in (raw.get("edges") or ())
            if isinstance(e, Mapping)
        ]
        actions = [
            {
                "id": str(a.get("id") or ""),
                "name": str(a.get("name") or ""),
                "scope": str(a.get("scope") or "global"),
                "enabled": bool(a.get("enabled", True)),
                "allowed_nodes": list(a.get("allowed_nodes") or ()),
                "description": str(a.get("description") or "")[:60],
            }
            for a in (raw.get("actions") or ())
            if isinstance(a, Mapping) and str(a.get("id") or "")
        ]
        if want == "zones":
            return {"ok": True, "zones": zones}
        if want == "nodes":
            return {"ok": True, "zones": zones, "nodes": nodes, "edges": edges}
        if want == "actions":
            return {"ok": True, "actions": actions}
        return {"ok": True, "zones": zones, "nodes": nodes, "edges": edges, "actions": actions}

    def edit_world_content(self, op: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """受控编辑世界配置：自动备份 -> Pydantic 校验 -> 热重载。"""

        if not self.world_edit_enabled():
            return {"ok": False, "reason": "世界编辑开关（world_edit_enabled）未打开。"}
        operation = str(op or "").strip().lower()
        allowed_ops = {
            "add_zone",
            "update_zone",
            "add_node",
            "update_node",
            "delete_node",
            "add_edge",
            "remove_edge",
            "add_action",
            "update_action",
            "delete_action",
            "rollback_last_edit",
        }
        if operation not in allowed_ops:
            return {"ok": False, "reason": f"不支持的操作类型：{operation or '（空）'}"}
        data = dict(payload or {})
        raw = copy.deepcopy(self.store.raw_world())
        zones = [dict(x) for x in (raw.get("zones") or ()) if isinstance(x, Mapping)]
        nodes = [dict(x) for x in (raw.get("nodes") or ()) if isinstance(x, Mapping)]
        edges = [dict(x) for x in (raw.get("edges") or ()) if isinstance(x, Mapping)]
        actions = [dict(x) for x in (raw.get("actions") or ()) if isinstance(x, Mapping)]
        id_re = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
        summary = ""

        if operation in ("add_zone", "update_zone"):
            zid = str(data.get("id") or "").strip()
            if not id_re.match(zid):
                return {"ok": False, "reason": "区域 id 需为 1~64 位英文/数字/下划线/连字符。"}
            idx = next((i for i, z in enumerate(zones) if str(z.get("id") or "") == zid), None)
            if operation == "add_zone":
                if idx is not None:
                    return {"ok": False, "reason": f"区域 {zid} 已存在，请改用 update_zone 或换一个 id。"}
                zname = str(data.get("name") or "").strip() or zid
                zones.append(
                    {
                        "id": zid,
                        "name": zname,
                        "note": str(data.get("note") or "").strip(),
                        "icon": str(data.get("icon") or "").strip(),
                        "color": str(data.get("color") or "#7FB2E5").strip(),
                        "x": float(data.get("x") or 0.0),
                        "y": float(data.get("y") or 0.0),
                    }
                )
                summary = f"已新增区域 {zname}（{zid}）"
            else:
                if idx is None:
                    return {"ok": False, "reason": f"找不到区域 {zid}。"}
                for k in ("name", "note", "icon", "color"):
                    if k in data and str(data.get(k) or "").strip():
                        zones[idx][k] = str(data[k]).strip()
                summary = f"已更新区域 {zones[idx].get('name') or zid}（{zid}）"
            raw["zones"] = zones
        elif operation in ("add_node", "update_node"):
            nid = str(data.get("id") or "").strip()
            if not id_re.match(nid):
                return {"ok": False, "reason": "场景 id 需为 1~64 位英文/数字/下划线/连字符。"}
            node_ids = {str(n.get("id") or "") for n in nodes}
            idx = next((i for i, n in enumerate(nodes) if str(n.get("id") or "") == nid), None)
            if operation == "add_node":
                if idx is not None:
                    return {"ok": False, "reason": f"场景 {nid} 已存在，请改用 update_node 或换一个 id。"}
                nname = str(data.get("name") or "").strip()
                if not nname:
                    return {"ok": False, "reason": "新增场景缺少中文显示名 name。"}
                zone_ids = {str(z.get("id") or "") for z in zones}
                zid = str(data.get("zone_id") or "").strip()
                if zid and zid not in zone_ids:
                    return {"ok": False, "reason": f"指定的区域 {zid} 不存在。"}
                if not zid:
                    home_zone = next((z for z in zones if z.get("is_home")), None)
                    zid = str((home_zone or (zones[0] if zones else {})).get("id") or "")
                nodes.append(
                    {
                        "id": nid,
                        "name": nname,
                        "zone_id": zid,
                        "prompt": str(data.get("prompt") or "").strip(),
                        "nickname_text": str(data.get("nickname_text") or "").strip(),
                        "icon": str(data.get("icon") or "").strip(),
                        "color": str(data.get("color") or "#8B7DD8").strip(),
                        "x": float(data.get("x") or (120.0 + len(nodes) * 60.0)),
                        "y": float(data.get("y") or 120.0),
                    }
                )
                node_ids.add(nid)
                connect_to = data.get("connect_to") or []
                if isinstance(connect_to, str):
                    connect_to = [x.strip() for x in connect_to.split(",") if x.strip()]
                added_links: list[str] = []
                for dest in connect_to:
                    dest_id = str(dest or "").strip()
                    if not dest_id or dest_id == nid or dest_id not in node_ids:
                        continue
                    exists_link = any(
                        (
                            (e.get("from") == nid and e.get("to") == dest_id)
                            or (e.get("from") == dest_id and e.get("to") == nid)
                        )
                        for e in edges
                    )
                    if not exists_link:
                        edges.append(
                            {
                                "id": f"e_{nid}_{dest_id}",
                                "from": nid,
                                "to": dest_id,
                                "ticks": max(1, int(data.get("ticks") or 1)),
                                "bidirectional": True,
                            }
                        )
                        added_links.append(dest_id)
                summary = f"已新增场景「{nname}」（{nid}）" + (
                    f"，并连通至：{'、'.join(added_links)}" if added_links else ""
                )
            else:
                if idx is None:
                    return {"ok": False, "reason": f"找不到场景 {nid}。"}
                for k in ("name", "zone_id", "prompt", "nickname_text", "icon", "color"):
                    if k in data and str(data.get(k) or "").strip():
                        nodes[idx][k] = str(data[k]).strip()
                summary = f"已更新场景「{nodes[idx].get('name') or nid}」（{nid}）"
            raw["nodes"] = nodes
            raw["edges"] = edges
        elif operation == "add_edge":
            src = str(data.get("from_node") or data.get("from") or "").strip()
            dst = str(data.get("to_node") or data.get("to") or "").strip()
            node_ids = {str(n.get("id") or "") for n in nodes}
            if not src or not dst or src == dst:
                return {"ok": False, "reason": "add_edge 需要两个不同的场景 id（from_node 与 to_node）。"}
            if src not in node_ids or dst not in node_ids:
                return {"ok": False, "reason": f"路线端点不存在（from={src}, to={dst}）。"}
            edges.append(
                {
                    "id": str(data.get("id") or f"e_{src}_{dst}").strip(),
                    "from": src,
                    "to": dst,
                    "ticks": max(1, int(data.get("ticks") or 1)),
                    "bidirectional": bool(data.get("bidirectional", True)),
                }
            )
            raw["edges"] = edges
            summary = f"已添加路线 {src} ↔ {dst}"
        elif operation == "delete_node":
            nid = str(data.get("id") or "").strip()
            if not id_re.match(nid):
                return {"ok": False, "reason": "删除场景需要合法的场景 id。"}
            victim = next((n for n in nodes if str(n.get("id") or "") == nid), None)
            if victim is None:
                return {"ok": False, "reason": f"找不到场景 {nid}。"}
            if len(nodes) <= 1:
                return {"ok": False, "reason": "至少要保留一个场景，不能全部删光。"}
            zone_id = str(victim.get("zone_id") or "").strip()
            is_home = any(str(z.get("id") or "") == zone_id and bool(z.get("is_home")) for z in zones)
            if is_home and sum(1 for n in nodes if str(n.get("zone_id") or "") == zone_id) <= 1:
                return {"ok": False, "reason": f"「{victim.get('name') or nid}」是回家区域最后一个场景，不能删除。"}
            nodes = [n for n in nodes if str(n.get("id") or "") != nid]
            edges = [e for e in edges if str(e.get("from") or "") != nid and str(e.get("to") or "") != nid]
            raw["nodes"] = nodes
            raw["edges"] = edges
            summary = f"已删除场景「{victim.get('name') or nid}」（{nid}）及相连路线"
        elif operation == "remove_edge":
            src = str(data.get("from_node") or data.get("from") or "").strip()
            dst = str(data.get("to_node") or data.get("to") or "").strip()
            if not src or not dst:
                return {"ok": False, "reason": "remove_edge 需要提供 from_node 与 to_node。"}
            kept_edges = [
                e
                for e in edges
                if not (
                    (str(e.get("from") or "") == src and str(e.get("to") or "") == dst)
                    or (str(e.get("from") or "") == dst and str(e.get("to") or "") == src)
                )
            ]
            if len(kept_edges) == len(edges):
                return {"ok": False, "reason": f"没有找到 {src} 与 {dst} 之间的路线。"}
            raw["edges"] = kept_edges
            summary = f"已移除路线 {src} ↔ {dst}"
        elif operation == "delete_action":
            aid = str(data.get("id") or "").strip()
            if not id_re.match(aid):
                return {"ok": False, "reason": "删除动作需要合法的动作 id。"}
            if aid in REQUIRED_BUILTIN_ACTIONS:
                return {"ok": False, "reason": f"内置核心动作「{aid}」受保护，不允许删除。"}
            victim = next((a for a in actions if str(a.get("id") or "") == aid), None)
            if victim is None:
                return {"ok": False, "reason": f"找不到动作 {aid}。"}
            raw["actions"] = [a for a in actions if str(a.get("id") or "") != aid]
            summary = f"已删除自定义动作「{victim.get('name') or aid}」（{aid}）"
        elif operation == "rollback_last_edit":
            bdir = self.store.backups_dir
            candidates = sorted(
                bdir.glob("agent-world-edit-*.json") if bdir.is_dir() else (),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if not candidates:
                return {"ok": False, "reason": "还没有可回滚的世界编辑自动备份。"}
            latest = candidates[0]
            try:
                snap_data = json.loads(latest.read_text(encoding="utf-8"))
                restored_world = snap_data.get("world") if isinstance(snap_data, Mapping) else None
                if not isinstance(restored_world, Mapping):
                    return {"ok": False, "reason": f"备份文件 {latest.name} 缺少有效的 world 字段。"}
            except Exception as exc:
                return {"ok": False, "reason": f"读取备份 {latest.name} 失败：{exc}"}
            try:
                guard_backup = str(self.store.backup_current(tag="before-rollback"))
            except Exception as exc:
                return {"ok": False, "reason": f"回滚前保护性备份失败：{exc}"}
            try:
                warnings = self.store.save_world(dict(restored_world), snapshot=True, reason=f"agent:rollback:{latest.name}")
            except Exception as exc:
                return {"ok": False, "reason": f"回滚配置校验未通过：{exc}", "backup": guard_backup}
            self.reload_config()
            return {
                "ok": True,
                "op": operation,
                "summary": f"已从自动备份 {latest.name} 回滚世界配置并热加载",
                "restored_from": str(latest),
                "backup": guard_backup,
                "warnings": list(warnings or ()),
            }
        else:  # add_action / update_action
            aid = str(data.get("id") or "").strip()
            if not id_re.match(aid):
                return {"ok": False, "reason": "动作 id 需为 1~64 位英文/数字/下划线/连字符。"}
            if aid in REQUIRED_BUILTIN_ACTIONS:
                return {"ok": False, "reason": f"内置核心动作「{aid}」受保护，不允许通过世界编辑覆盖或修改。"}
            idx = next((i for i, a in enumerate(actions) if str(a.get("id") or "") == aid), None)
            allowed_nodes = data.get("nodes") or data.get("allowed_nodes") or []
            if isinstance(allowed_nodes, str):
                allowed_nodes = [x.strip() for x in allowed_nodes.split(",") if x.strip()]
            scope_val = str(data.get("scope") or ("node" if allowed_nodes else "global")).strip().lower()
            if scope_val not in ("global", "node"):
                scope_val = "global"
            cat = str(data.get("category") or "instant").strip().lower()
            if cat not in ("instant", "continuous"):
                cat = "instant"
            if operation == "add_action":
                if idx is not None:
                    return {"ok": False, "reason": f"动作 {aid} 已存在，请改用 update_action 或换一个 id。"}
                aname = str(data.get("name") or "").strip()
                if not aname:
                    return {"ok": False, "reason": "新增动作缺少中文名 name。"}
                actions.append(
                    {
                        "id": aid,
                        "name": aname,
                        "category": cat,
                        "llm_level": "template",
                        "scope": scope_val,
                        "allowed_nodes": [str(x) for x in allowed_nodes if str(x).strip()],
                        "description": str(data.get("description") or "").strip(),
                        "template": str(data.get("template") or f"（{{bot}}正在{aname}）").strip(),
                        "duration": max(0, int(data.get("duration_ticks") or data.get("duration") or (1 if cat == "continuous" else 0))),
                        "enabled": True,
                    }
                )
                summary = f"已新增动作「{aname}」（{aid}）"
            else:
                if idx is None:
                    return {"ok": False, "reason": f"找不到动作 {aid}。"}
                for k in ("name", "description", "template"):
                    if k in data and str(data.get(k) or "").strip():
                        actions[idx][k] = str(data[k]).strip()
                if "scope" in data and scope_val in ("global", "node"):
                    actions[idx]["scope"] = scope_val
                if "nodes" in data or "allowed_nodes" in data:
                    actions[idx]["allowed_nodes"] = [str(x) for x in allowed_nodes if str(x).strip()]
                summary = f"已更新动作「{actions[idx].get('name') or aid}」（{aid}）"
            raw["actions"] = actions

        backup_path = ""
        try:
            backup_path = str(self.store.backup_current(tag="agent-world-edit"))
        except Exception as exc:
            return {"ok": False, "reason": f"写前自动备份失败，已中止改动：{exc}"}
        try:
            warnings = self.store.save_world(raw, snapshot=True, reason=f"agent:{operation}")
        except Exception as exc:
            return {"ok": False, "reason": f"世界配置校验未通过，未改动磁盘：{exc}", "backup": backup_path}
        self.reload_config()
        return {
            "ok": True,
            "op": operation,
            "summary": summary,
            "backup": backup_path,
            "warnings": list(warnings or ()),
        }
