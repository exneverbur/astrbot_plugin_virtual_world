"""表情包收藏管理、缩略图缓存、三栏批量补描述与压缩包导入导出控制器。"""

from __future__ import annotations

from typing import Any
from ...adapters import MEME_DESCRIBE_SCAN_CAP
from ...adapters import MEME_DESCRIBE_SCAN_PAGE
from ...adapters import MEME_EXPORT_SCAN_CAP
from ...adapters import _meme_describe_targets
from ...core import meme_pack as _meme_pack
from ...core.media_store import looks_like_media_id
from ...core.meme_store import MemeStore
from ...core.meme_store import STATE_ENABLED
from ...core.meme_store import asset_facts
from ...protocol import _gif_first_frame
from ...protocol import _positive_int
from astrbot.api.web import error_response
from astrbot.api.web import file_response
from astrbot.api.web import json_response
from astrbot.api.web import request
from pathlib import Path
import asyncio
import base64
import os
import tempfile
import threading
import time
import uuid
import zipfile

from .base import BaseController, _main_override

MEME_THUMB_MAX_PX = 320
MEME_THUMB_CACHE = 128


class MemeController(BaseController):
    def _meme_store(self) -> Any:
        """收藏记录层（懒建；世界配置换了就换一份快照）。

        这里交出去的是**同步库** ``self.db.raw``：``MemeStore`` 的接口是同步的
        （它同时被 M2 的回复路径复用，不适合改成 async），而运行时 ``self.db``
        是 ``AsyncDatabase`` —— 那上面只有 ``call/run/transaction/raw``，把它
        直接交过去，``entry_views`` 这类调用在真机上一律 ``AttributeError``
        （单元测试里手工构造的是同步 ``Database``，所以看不出这个错）。
        处理器里每一次碰库都统一用 ``asyncio.to_thread`` 挪出事件循环。
        """

        store = getattr(self, "_meme_store_cache", None)
        world = getattr(self.engine, "world", None)
        if store is None or getattr(self, "_meme_store_world", None) is not world:
            store = MemeStore(
                self.db.raw, world=world, media_store=self.engine.media_store()
            )
            self._meme_store_cache = store
            self._meme_store_world = world
        return store

    def _meme_thumb_cache(self) -> Any:
        """缩略图缓存（``{(media_id, 像素): (bytes, mime)}``，LRU，按实例存一份）。"""

        cache = getattr(self, "_meme_thumbs", None)
        if cache is None:
            from collections import OrderedDict  # noqa: PLC0415

            cache = OrderedDict()
            self._meme_thumbs = cache
        return cache

    def _meme_error(self, exc: BaseException, what: str = "表情包操作失败") -> Any:
        return json_response({"ok": False, "reason": f"{what}：{exc}"})

    @staticmethod
    def _meme_size_text(value: Any) -> str:
        """字节数 → 人话（页面提示用；后端没有现成的，这里只写一份）。"""

        try:
            number = float(value)
        except (TypeError, ValueError):
            number = 0.0
        for unit in ("B", "KB", "MB", "GB"):
            if number < 1024 or unit == "GB":
                if unit == "B":
                    return f"{int(number)} B"
                return f"{number:.1f} {unit}"
            number /= 1024.0
        return f"{number:.1f} GB"

    @staticmethod
    def _meme_edit_fields(body: Any) -> tuple[dict[str, Any], Any]:
        """挑出允许编辑的字段（白名单，不认 ``__class__`` 这类花招）。"""

        from ...core.db import MEME_ENTRY_EDITABLE_COLUMNS

        allowed = set(MEME_ENTRY_EDITABLE_COLUMNS)
        fields: dict[str, Any] = {}
        for key, value in (body or {}).items():
            name = str(key)
            if name not in allowed:
                continue
            if name == "pinned":
                fields[name] = bool(value)
            elif name == "preference":
                try:
                    fields[name] = max(0.0, min(100.0, float(value)))
                except (TypeError, ValueError):
                    return {}, error_response("偏好得是数字", status_code=400)
            else:
                fields[name] = str(value if value is not None else "")
        if not fields:
            return {}, error_response("没有要修改的字段", status_code=400)
        return fields, None

    def _meme_export_dir(self) -> Path:
        """导出目录：``<插件数据目录>/exports``（没有就顺手建上）。"""

        root = Path(str(self.store.data_dir)) / _meme_pack.EXPORTS_DIR
        root.mkdir(parents=True, exist_ok=True)
        return root

    async def _meme_export_payload(self, wanted: set[str]) -> dict[str, Any]:
        """把选中的收藏打成压缩包，返回给页面的载荷（不含 Response）。

        包落在 ``<插件数据目录>/exports/`` 下（用户 m07533：与其搬几十 MB 的
        base64 过页面桥，不如让用户直接去宿主里取）。这里只回文件名、大小与路径，
        外加一句"写到哪儿了"，页面照抄给用户。
        """

        # 以前只取最近 500 条：收藏多了以后"全部导出"其实只导了最近 500 张
        # （用户 m19069 问上限）。现在一页页翻到底（最多 5000 条兜底内存）。
        views: list[dict[str, Any]] = []
        offset = 0
        while offset < MEME_EXPORT_SCAN_CAP:
            page = await asyncio.to_thread(
                self._meme_store().entry_views,
                limit=MEME_DESCRIBE_SCAN_PAGE,
                offset=offset,
                include_deleted=False,
            )
            if not page:
                break
            views.extend(page)
            if len(page) < MEME_DESCRIBE_SCAN_PAGE:
                break
            offset += MEME_DESCRIBE_SCAN_PAGE
        if wanted:
            matched = [
                item for item in views if str(item.get("entry_id") or "") in wanted
            ]
            # 选中的 id 一条都不在库里：页面上的勾选集过期了（删掉的那条还留着）。
            # 这跟"图不在本机"是两回事，得分开说，不然用户去翻资产库白找一趟。
            if not matched:
                return {"ok": False, "reason": "选中的这几条已经不在库里了"}
            views = matched
        rows: list[dict[str, Any]] = []
        for view in views:
            if str(view.get("state") or "") != STATE_ENABLED:
                continue
            media_id = str(view.get("media_id") or "")
            source = self.engine.media_file_source(media_id) if media_id else ""
            if not source or not os.path.isfile(source):
                continue
            rows.append({**dict(view), "source_path": source})
        if not rows:
            # 「一条都没收藏」和「有收藏但文件都不在盘」要分开说。原先两种情况共用
            # 一句"图都不在本机了"，真机上库里明明有图、文件也在盘时也这么提示，
            # 用户只能一头雾水（这条就是被那个提示带偏的）。
            if views:
                return {"ok": False, "reason": "表情包的文件都不在本机了"}
            return {"ok": False, "reason": "还没有收藏过表情包"}
        target, count, size = await asyncio.to_thread(
            _meme_pack.pack_files_to_disk, rows, self._meme_export_dir()
        )
        return {
            "ok": True,
            "filename": target.name,
            "count": count,
            "size": size,
            # 相对插件数据目录的路径（页面直接显示这个，用户在宿主里找得到）
            "relative": f"{_meme_pack.EXPORTS_DIR}/{target.name}",
            "path": str(target),
        }

    async def api_meme_export_download(self):
        """把导出好的压缩包直接通过响应流发给浏览器下载，无需转 Base64。"""

        guard = self._guard()
        if guard is not None:
            return guard
        name = str(request.query.get("name", "") or "").strip()
        try:
            path = _meme_pack.resolve_pack(self._meme_export_dir(), name)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        return file_response(path, filename=path.name, content_type="application/zip")

    async def api_meme_export(self):
        """把选中的收藏（没选就是全部）打成一个压缩包：图片 + 描述 json。

        用户 m14731：想选几张导出来分享给别人，别人能直接导回去。压缩包里
        ``manifest.json`` 带名字/描述/用法/校验和，图片按内容哈希命名，不会互相覆盖。
        返回 base64（而不是二进制流）：前端下载和"存到工作区再传给别人"共用一份 JSON。
        用户 m07533：包直接写到 ``<插件数据目录>/exports/`` 下，页面只回路径，
        不再把 base64 搬过桥（几十 MB 的响应会把那条桥弄断）。
        """

        guard = self._guard()
        if guard is not None:
            return guard
        wanted = {
            item.strip()
            for item in str(request.query.get("ids", "") or "").split(",")
            if item.strip()
        }
        try:
            payload = await self._meme_export_payload(wanted)
        except Exception as exc:  # noqa: BLE001
            # 以前这里直接冒泡成 500，页面只拿到一句「Internal Server Error」，
            # 用户看到的永远是"导出失败"而不知道为什么。现在把原因带回去。
            return json_response(
                {"ok": False, "reason": f"导出失败：{type(exc).__name__}: {exc}"}
            )
        return json_response(payload)

    def _meme_exports_dir(self) -> "Path":
        """``<data>/exports/``：导出的压缩包落在这里，导入也先从这儿找。"""

        return Path(self.store.data_dir) / _meme_pack.EXPORTS_DIR

    async def api_meme_export_packs(self):
        """列出 ``data/exports/`` 里现成的压缩包（用户 m07774：导入别再走页面桥）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        try:
            root = self._meme_exports_dir()
            packs = await asyncio.to_thread(_meme_pack.list_packs, root)
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "读不出导出目录")
        return json_response(
            {
                "ok": True,
                "relative": _meme_pack.EXPORTS_DIR,
                "packs": packs,
            }
        )

    async def api_meme_import_pack_file(self):
        """从 ``data/exports/`` 或指定路径直接流式读取压缩包导进来。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        name = str(payload.get("name") or "").strip()
        raw_path = str(payload.get("path") or "").strip()
        on_conflict = "skip" if str(payload.get("on_conflict") or "") == "skip" else "rename"
        if raw_path:
            path = Path(os.path.expanduser(raw_path))
            if not path.is_file():
                return json_response({"ok": False, "reason": f"找不到这个压缩包：{raw_path}"})
            if path.suffix.lower() != ".zip":
                return json_response({"ok": False, "reason": "请选择 .zip 格式的压缩包"})
        else:
            try:
                path = _meme_pack.resolve_pack(self._meme_exports_dir(), name)
            except ValueError as exc:
                return json_response({"ok": False, "reason": str(exc)})
        return await self._meme_import_zip_path(path, on_conflict)

    async def api_meme_import_pack_upload(self):
        """接收浏览器通过 bridge.upload() 发来的二进制 .zip，先落临时盘再流式逐张入库。"""

        guard = self._guard()
        if guard is not None:
            return guard
        on_conflict = (
            "skip" if str(request.query.get("on_conflict", "") or "") == "skip" else "rename"
        )
        files = await request.files()
        upload = files.get("file")
        if upload is None:
            return error_response("请选择要上传的压缩包", status_code=400)
        suffix = Path(str(upload.filename or "pack.zip")).suffix.lower()
        if suffix and suffix != ".zip":
            return json_response({"ok": False, "reason": "仅支持导入 .zip 格式的表情包压缩包"})

        tmp_fd, tmp_name = tempfile.mkstemp(prefix="vw_pack_", suffix=".zip")
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        try:
            try:
                await upload.save(tmp_path, max_bytes=128 * 1024 * 1024)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc or "")
                if "too large" in msg.lower() or "UploadTooLarge" in type(exc).__name__:
                    return json_response(
                        {
                            "ok": False,
                            "reason": "压缩包超过 128 MB 上限，请放到服务器导出目录或用目录路径导入",
                        }
                    )
                return self._meme_error(exc, "保存上传压缩包失败")
            return await self._meme_import_zip_path(tmp_path, on_conflict)
        finally:
            try:
                await upload.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _pack_error_response(exc: BaseException) -> Any:
        text = str(exc or "")
        if (
            "BadZipFile" in type(exc).__name__
            or "not a zip" in text.lower()
            or "central directory" in text.lower()
        ):
            return json_response(
                {
                    "ok": False,
                    "reason": "压缩包不完整（多半是下载或传输时被截断了）：请重新导出或重试上传",
                }
            )
        return json_response({"ok": False, "reason": f"无法读取这个压缩包：{exc}"})

    async def _meme_collect_pack_row(
        self,
        row: dict[str, Any],
        blob: bytes,
        *,
        store: Any,
        media: Any,
        now: float,
    ) -> str:
        """把压缩包里的单条记录写入资产库与收藏表，返回 created / duplicate / failed。"""

        name = " ".join(str(row.get("name") or "").split())[:40] or "导入的表情"
        try:
            encoded = base64.b64encode(blob).decode("ascii")
            media_id = await self.engine.cache_media(f"base64://{encoded}")
            if not media_id:
                return "failed"
            result = await asyncio.to_thread(
                store.collect_image,
                media_id=media_id,
                scope_id="*",
                name=name,
                meaning=str(row.get("meaning") or ""),
                use_when=str(row.get("use_when") or ""),
                avoid_when=str(row.get("avoid_when") or ""),
                personal_note=str(row.get("note") or ""),
                source={
                    "origin": "pack",
                    "origin_kind": "import",
                    "occurred_at": now,
                },
                asset=asset_facts(media, media_id),
                now=now,
            )
        except Exception:  # noqa: BLE001 - 单条损坏不影响其余条目
            return "failed"
        if result.get("created"):
            return "created"
        if result.get("ok"):
            return "duplicate"
        return "failed"

    @staticmethod
    def _build_pack_import_response(
        *,
        imported: int,
        duplicates: int,
        missing: list[str],
        failed: list[str],
        total: int,
    ) -> Any:
        parts = [f"导入 {imported} 张"]
        if duplicates:
            parts.append(f"{duplicates} 张已存在")
        if missing:
            parts.append(f"{len(missing)} 张包内缺图")
        if failed:
            parts.append(f"{len(failed)} 张未能导入")
        note = "，".join(parts)
        return json_response(
            {
                "ok": True,
                "imported": imported,
                "duplicates": duplicates,
                "missing": missing[:20],
                "failed": failed[:20],
                "total": total,
                "note": note,
                "message": note,
            }
        )

    async def _meme_import_zip_path(self, zip_path: Path, on_conflict: str = "rename"):
        """从磁盘压缩包按条目流式逐张导入，避免将整包图片解压到内存。"""

        try:
            manifest = await asyncio.to_thread(_meme_pack.read_pack_manifest, zip_path)
        except Exception as exc:  # noqa: BLE001
            return self._pack_error_response(exc)
        rows = [item for item in (manifest or {}).get("entries") or [] if isinstance(item, dict)]
        if not rows:
            return json_response({"ok": False, "reason": "这个压缩包里没有收藏记录（manifest 为空）"})

        store = self._meme_store()
        media = self.engine.media_store()
        now = time.time()
        imported = 0
        duplicates = 0
        missing: list[str] = []
        failed: list[str] = []

        def _read_member(archive_obj: zipfile.ZipFile, arcname: str) -> bytes | None:
            try:
                return archive_obj.read(arcname)
            except (KeyError, OSError, RuntimeError, zipfile.BadZipFile):
                return None

        try:
            with zipfile.ZipFile(zip_path, "r") as archive:
                for index, row in enumerate(rows):
                    arcname = str(row.get("file") or "").strip()
                    if not arcname:
                        missing.append(f"第 {index + 1} 条")
                        continue
                    blob = await asyncio.to_thread(_read_member, archive, arcname)
                    if not blob:
                        missing.append(arcname)
                        continue
                    name = " ".join(str(row.get("name") or "").split())[:40] or "导入的表情"
                    outcome = await self._meme_collect_pack_row(
                        row, blob, store=store, media=media, now=now
                    )
                    del blob
                    if outcome == "created":
                        imported += 1
                    elif outcome == "duplicate":
                        duplicates += 1
                    else:
                        failed.append(name)
        except Exception as exc:  # noqa: BLE001
            return self._pack_error_response(exc)

        return self._build_pack_import_response(
            imported=imported,
            duplicates=duplicates,
            missing=missing,
            failed=failed,
            total=len(rows),
        )

    async def _meme_import_blob(self, blob: bytes, on_conflict: str):
        """导入一个压缩包的字节（保留以兼容单测与旧调用方）。"""

        try:
            manifest, files = await asyncio.to_thread(_meme_pack.unpack, blob)
        except Exception as exc:  # noqa: BLE001
            return self._pack_error_response(exc)
        return await self._meme_import_entries(manifest, files, on_conflict)

    async def _meme_import_entries(
        self, manifest: dict, files: dict, on_conflict: str = "rename"
    ):
        """把解出来的清单一条条收进收藏（兼容单元测试与内存解包调用方）。"""

        rows = [item for item in (manifest or {}).get("entries") or [] if isinstance(item, dict)]
        if not rows:
            return json_response({"ok": False, "reason": "这个包里没有收藏记录（manifest 是空的）"})
        store = self._meme_store()
        media = self.engine.media_store()
        now = time.time()
        imported = 0
        duplicates = 0
        missing: list[str] = []
        failed: list[str] = []
        for index, row in enumerate(rows):
            path = str(row.get("file") or "").strip()
            blob = files.get(path)
            if not blob:
                missing.append(path or f"第 {index + 1} 条")
                continue
            name = " ".join(str(row.get("name") or "").split())[:40] or "导入的表情"
            outcome = await self._meme_collect_pack_row(
                row, blob, store=store, media=media, now=now
            )
            if outcome == "created":
                imported += 1
            elif outcome == "duplicate":
                duplicates += 1
            else:
                failed.append(name)
        return self._build_pack_import_response(
            imported=imported,
            duplicates=duplicates,
            missing=missing,
            failed=failed,
            total=len(rows),
        )

    async def api_meme_import_pack(self):
        """把导出的压缩包收回来（用户 m14731：要考虑同名和冲突）。

        冲突处理：同一张图（内容哈希一样）已在库里 → 跳过；名字撞了 → 改成
        「名字（2）」，除非 ``on_conflict`` 写 ``skip``。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        data = str(payload.get("data") or "").strip()
        if not data:
            return error_response("要选一个导出的压缩包", status_code=400)
        on_conflict = "skip" if str(payload.get("on_conflict") or "") == "skip" else "rename"
        try:
            blob = base64.b64decode(data.split(",")[-1])
        except Exception:  # noqa: BLE001
            return error_response("压缩包读不出来（不是有效的 base64）", status_code=400)
        return await self._meme_import_blob(blob, on_conflict)

    async def api_meme_list(self):
        """收藏列表 + 顶部统计（总开关关着也照常给，页面要能看与清理）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        query = request.query
        status = str(query.get("status", "") or "").strip()
        scope_id = str(query.get("scope", "") or "").strip()
        try:
            store = self._meme_store()
            # 一页 30 条（用户 m18846/m18961）：页面上「加载更多」翻下一页，
            # 不再一次把 200 条塞给浏览器。上限仍按 200 兜住。
            limit = min(200, _positive_int(query.get("limit"), 30))
            # 翻页的 offset 允许是 0（``_positive_int`` 会把 0 当垃圾），所以单独收。
            try:
                offset = max(0, int(str(query.get("offset") or "0").strip() or "0"))
            except (TypeError, ValueError):
                offset = 0
            # 排序（用户 m21273）：按收藏时间 / 已用次数，正序倒序都能切；默认收藏时间倒序。
            order = str(query.get("order", "") or "").strip().lower()
            if order not in ("collected", "used", "updated"):
                order = "collected"
            desc_raw = str(query.get("desc", "") or "").strip().lower()
            desc = desc_raw not in ("0", "false", "asc", "no")
            rows = await asyncio.to_thread(
                store.entry_views,
                scope_id=scope_id or None,
                status=status or None,
                include_deleted=True,
                limit=limit,
                offset=offset,
                order=order,
                desc=desc,
            )
            summary = await asyncio.to_thread(store.summary, scope_id=scope_id or None)
        except Exception as exc:  # noqa: BLE001 - 统一翻成中文原因
            return self._meme_error(exc, "读不到表情包收藏")
        try:
            total = int((summary or {}).get("count") or 0)
        except (TypeError, ValueError):
            total = 0
        payload = {
            "ok": True,
            "enabled": bool(store.settings.enabled),
            "global_reason": (
                "总开关关着，聊天里不会出现表情包动作。"
                if not store.settings.enabled
                else "总开关开着，表情包动作可用。"
            ),
            "count": len(rows),
            # 分页信息（用户 m18961）：页面按 offset+limit 一页一页往上翻
            "limit": limit,
            "offset": offset,
            "order": order,
            "desc": desc,
            "total": total or len(rows),
            "has_more": bool(total and offset + len(rows) < total),
            "entries": rows,
            "summary": summary,
            "settings": store.settings.values,
            "settings_sources": dict(store.settings.sources),
        }
        return json_response(payload)

    async def api_meme_detail(self):
        """一条收藏的完整样子（语义、来源、变体、最近用法、可用状态）。"""

        guard = self._guard()
        if guard is not None:
            return guard
        entry_id = str(request.query.get("id", "") or "").strip()
        if not entry_id:
            return json_response({"ok": False, "reason": "要给一个收藏编号"})
        try:
            store = self._meme_store()
            view = await asyncio.to_thread(store.entry_view, entry_id)
            if view is None:
                return json_response(
                    {"ok": False, "reason": f"没有这个收藏：{entry_id}", "id": entry_id}
                )
            view["ok"] = True
            view["id"] = entry_id
            # 编号用行里存的那个（``format_meme_id`` 收的是序号，不是编号字符串）。
            view["display_id"] = str(
                (view.get("entry") or {}).get("entry_id") or entry_id
            )
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "读不到这条收藏")
        return json_response(view)

    async def api_meme_preview(self):
        """缩略图：给管理页卡片直接显示用。

        用户裁定（m20「图片不要我点击查看了才能显示」）：卡片要**一进来就有图**。
        所以这里优先用 Pillow（AstrBot 自带，见 requirements.txt）把图缩到
        :data:`MEME_THUMB_MAX_PX` 以内再给 data URL —— 一张 1.7MB 的截图缩完只剩
        几十 KB，一次列二十几张也不卡。GIF 取第一帧（帧动画是 M5 的事）。

        Pillow 不在 / 图片解不开（少见格式、坏文件）时退回老口径：原图字节 +
        ``max_candidate_preview_bytes`` 上限；超限就明确说"太大不显示"，不编内容。
        """

        guard = self._guard()
        if guard is not None:
            return guard
        media_id = str(request.query.get("media", "") or "").strip()
        if not looks_like_media_id(media_id):
            return json_response({"ok": False, "reason": "图片身份不合法"})
        try:
            store = self._meme_store()
            media = self.engine.media_store()
            data = await asyncio.to_thread(media.open_bytes, media_id)
            if not data:
                return json_response(
                    {"ok": False, "reason": "底层图片文件不见了", "missing": True}
                )
            raw = len(data)
            mime = "image/png"
            asset = await asyncio.to_thread(media.asset, media_id)
            if asset is not None and getattr(asset, "mime", ""):
                mime = str(asset.mime)
            # ① 先试缩略图（同样的 media_id 只缩一次，缓存在内存里）
            thumb = await asyncio.to_thread(
                self._meme_thumb_bytes, media_id, data, int(self._meme_thumb_px())
            )
            if thumb is not None:
                thumb_data, thumb_mime = thumb
                return json_response(
                    {
                        "ok": True,
                        "media_id": media_id,
                        "mime": thumb_mime,
                        "size_bytes": raw,
                        "bytes": len(thumb_data),
                        "first_frame_only": mime == "image/gif",
                        "thumbnail": True,
                        "data_url": f"data:{thumb_mime};base64,{base64.b64encode(thumb_data).decode('ascii')}",
                    }
                )
            # ② 缩不了就按老口径：原图字节（受 preview 上限约束）
            cap = int(store.settings.max_candidate_preview_bytes or 0)
            if cap > 0 and raw > cap:
                return json_response(
                    {
                        "ok": False,
                        "reason": (
                            "这张图太大，页面里先不显示"
                            f"（{self._meme_size_text(raw)}）"
                        ),
                        "too_large": True,
                        "size_bytes": raw,
                    }
                )
            first_frame = False
            if mime == "image/gif":
                cut = _gif_first_frame(data)
                if cut is not None:
                    data = cut
                    first_frame = True
            return json_response(
                {
                    "ok": True,
                    "media_id": media_id,
                    "mime": mime,
                    "size_bytes": raw,
                    "bytes": len(data),
                    "first_frame_only": first_frame,
                    "thumbnail": False,
                    "data_url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}",
                }
            )
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "取不到这张图")

    def _meme_thumb_px(self) -> int:
        """缩略图长边像素上限（常量，不给用户配：配错了卡片就糊或白占流量）。"""

        return MEME_THUMB_MAX_PX

    def _meme_thumb_bytes(self, media_id: str, data: bytes, max_px: int) -> Any:
        """把原图缩成长边 ``max_px`` 的缩略图（内存缓存；缩不了返回 ``None``）。

        Pillow 是 AstrBot 自带依赖（本插件 requirements.txt 明说不额外装包），
        但**仍按可选处理**：import 不到、或者是 Pillow 解不开的格式，就返回 ``None``
        让调用方退回"原图字节"那条路，绝不让管理页因为一张怪图整页报错。
        """

        key = (str(media_id), int(max_px))
        cache = self._meme_thumb_cache()
        hit = cache.get(key)
        if hit is not None:
            cache.move_to_end(key)
            return hit
        try:
            from io import BytesIO  # noqa: PLC0415

            from PIL import Image  # noqa: PLC0415
        except Exception:
            return None
        try:
            with Image.open(BytesIO(data)) as image:
                image.seek(0)  # GIF 只取第一帧
                frame = image.convert("RGBA" if image.mode in ("P", "LA") else "RGB")
                frame.thumbnail((int(max_px), int(max_px)))
                buffer = BytesIO()
                if frame.mode == "RGBA":
                    frame.save(buffer, format="PNG", optimize=True)
                    out_mime = "image/png"
                else:
                    frame.save(buffer, format="JPEG", quality=82, optimize=True)
                    out_mime = "image/jpeg"
        except Exception:
            return None
        result = (buffer.getvalue(), out_mime)
        cache[key] = result
        # 缓存别无限长：管理页一次最多也就看几十张
        while len(cache) > MEME_THUMB_CACHE:
            cache.popitem(last=False)
        return result

    async def api_meme_describe(self):
        """给缺「含义 / 什么时候用 / 什么时候不用」的收藏补上（多模态模型看图写）。

        上传接口只写文件名，``meaning``/``use_when``/``avoid_when`` 都是空的；而关键词
        检索、语义索引全靠这几个字段——没描述的表情包等于占了库位却检索不到（用户
        m01267 第 1 条：不可能手工挨个填）。点一下按钮，把这几条按批交给图片转述模型，
        一次写三栏（用户 m18616：只写含义、两栏用途是空的）。

        ``confirm`` 为真才真的调模型（先给一份预览，避免一次点了八十张）。
        看图走 :meth:`AstrBotVision.describe_meme_fields`：它跟聊天转述**不是**同一条
        管道——那条会把结果压成单行 200 字，三栏到那儿就被揉成一团了。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        # 批量补描述是后台任务：页面只轮询进度/停一次（用户 m18541：一百多张不能一次只跑 12 张）。
        if payload.get("status") is True:
            return json_response(
                {"ok": True, "job": self._meme_describe_job_view(self._meme_describe_job())}
            )
        if payload.get("stop") is True:
            job = self._meme_describe_job()
            if job is not None and job.get("status") == "running":
                job["status"] = "cancelling"
            return json_response(
                {"ok": True, "job": self._meme_describe_job_view(job)}
            )
        raw_ids = payload.get("ids") or []
        ids = [str(item).strip() for item in raw_ids if str(item or "").strip()]
        try:
            limit = max(1, min(12, int(payload.get("limit") or 6)))
        except (TypeError, ValueError):
            limit = 6
        force = payload.get("force") is True
        try:
            store = self._meme_store()
            # 以前只读最近 200 条：收藏过了 200 张以后，更早的那些永远补不到
            # （用户 m19069 问"表情包是不是有上限 200"）。现在按页往回翻，
            # 凑够这一批要的量就停；真正到底了（返回不满一页）才停。
            views: list = []
            blanks: list = []
            want = max(limit * 4, 60)
            offset = 0
            while offset < MEME_DESCRIBE_SCAN_CAP:
                page_rows = await asyncio.to_thread(
                    store.entry_views, limit=MEME_DESCRIBE_SCAN_PAGE, offset=offset
                )
                if not page_rows:
                    break
                views.extend(page_rows)
                blanks = _meme_describe_targets(views, ids=ids, force=force)
                if len(blanks) >= want or len(page_rows) < MEME_DESCRIBE_SCAN_PAGE:
                    break
                offset += MEME_DESCRIBE_SCAN_PAGE
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "读不出表情包收藏")
        blanks = _meme_describe_targets(views, ids=ids, force=force)
        targets = (
            blanks if not force else _meme_describe_targets(views, ids=ids, force=True)
        )[:limit]
        if not targets:
            # 「都有描述了」要能被核对（用户 m18371：导入的纯图只有名字，两个按钮却说没东西可补）。
            # 这里把「扫了多少条、其中多少条还没写齐」回给页面，不再只回一句结论。
            # 扫描上限 MEME_DESCRIBE_SCAN_CAP 条，按创建时间倒序：扫满上限说明更早的没看。
            if force:
                reason = f"选中的 {len(ids)} 条里没有能补的（可能文件不在了）"
            elif not views:
                reason = "库里一条收藏都没读到"
            elif blanks:
                reason = f"有 {len(blanks)} 条还没写含义或用法，但都缺本地文件，补不了"
            else:
                reason = f"看了 {len(views)} 条收藏，含义和用法都是齐的"
            return json_response(
                {
                    "ok": True,
                    "total": 0,
                    "updated": 0,
                    "failed": [],
                    "scanned": len(views),
                    "blank": len(blanks),
                    "force": force,
                    "reason": reason,
                }
            )
        if not self.vision.enabled:
            return error_response(
                "先在插件配置里选「图片转述模型」，不然没法看图", status_code=400
            )
        if payload.get("all") is True:
            # 一次补完剩下的（页面上百张时走这条），并发看图、后台跑、可停。
            pool = _meme_describe_targets(
                views, ids=ids, force=payload.get("force") is True
            )
            return json_response(
                {"ok": True, "job": self._meme_describe_batch_start(payload, pool)}
            )
        if payload.get("confirm") is not True:
            return json_response(
                {
                    "ok": True,
                    "preview": True,
                    "total": len(targets),
                    "targets": targets,
                    "scanned": len(views),
                    "blank": len(blanks),
                    "force": force,
                }
            )
        updated = 0
        failed: list[dict[str, str]] = []
        for item in targets:
            entry_id = str(item.get("id") or "")
            source = self.engine.media_file_source(item.get("media_id")) if item.get("media_id") else ""
            if not source:
                failed.append({"id": entry_id, "reason": "找不到这张图的本地副本"})
                continue
            fields = await self.vision.describe_meme_fields(source)
            if not fields.get("meaning"):
                failed.append({"id": entry_id, "reason": "模型没给出可用的描述"})
                continue
            try:
                result = await self.db.call(
                    "update_meme_entry",
                    entry_id,
                    meaning=fields.get("meaning") or "",
                    use_when=fields.get("use_when") or "",
                    avoid_when=fields.get("avoid_when") or "",
                )
            except Exception as exc:  # noqa: BLE001
                failed.append({"id": entry_id, "reason": f"写不回去：{exc}"[:80]})
                continue
            if isinstance(result, dict) and result.get("ok"):
                updated += 1
            else:
                failed.append(
                    {
                        "id": entry_id,
                        "reason": str((result or {}).get("reason") or "写不回去")[:80],
                    }
                )
        return json_response(
            {
                "ok": True,
                "total": len(targets),
                "updated": updated,
                "failed": failed,
                "reason": "" if updated else "一条都没写成",
            }
        )

    def _meme_describe_job(self) -> dict[str, Any] | None:
        """当前这轮「批量补描述」任务（一次只允许一个，重复点是"接着看进度"）。"""

        return getattr(self, "_meme_describe_current", None)

    def _meme_describe_job_view(self, job: dict[str, Any] | None) -> dict[str, Any]:
        """交给页面的那份进度快照（不含 Task、只回最近几条失败原因）。"""

        if not job:
            return {}
        failed = job.get("failed") or []
        return {
            "id": str(job.get("id") or ""),
            "status": str(job.get("status") or ""),
            "total": int(job.get("total") or 0),
            "done": int(job.get("done") or 0),
            "updated": int(job.get("updated") or 0),
            "failed": len(failed),
            "failures": list(failed)[:5],
            "workers": int(job.get("workers") or 0),
            "started_at": float(job.get("started_at") or 0),
            "finished_at": float(job.get("finished_at") or 0),
            "error": str(job.get("error") or ""),
        }

    def _meme_describe_batch_start(
        self, payload: dict[str, Any], targets: list[dict[str, str]]
    ) -> dict[str, Any]:
        """把一批「没写含义」的收藏丢进后台任务，返回进度快照。

        一百多张不能靠页面点十几次「一次 12 张」（用户 m18541）：这里并发跑图，
        页面只轮询进度。一次最多 500 张，``workers`` 1~6（默 3）——转述模型是外部
        服务，并发再高只是排队，反而更容易撞限流。
        """

        running = self._meme_describe_job()
        if running is not None and str(running.get("status") or "") in {
            "running",
            "cancelling",
        }:
            return self._meme_describe_job_view(running)
        queue = list(targets or ())[:500]
        try:
            workers = int(payload.get("workers") or 3)
        except (TypeError, ValueError):
            workers = 3
        workers = max(1, min(6, workers))
        job: dict[str, Any] = {
            "id": uuid.uuid4().hex[:12],
            "status": "running",
            "total": len(queue),
            "done": 0,
            "updated": 0,
            "failed": [],
            "workers": workers,
            "started_at": time.time(),
            "finished_at": 0.0,
            "error": "",
        }
        self._meme_describe_current = job
        if not queue:
            job["status"] = "done"
            job["finished_at"] = time.time()
            return self._meme_describe_job_view(job)
        task = asyncio.create_task(self._meme_describe_batch_run(job, queue))
        job["task"] = task
        task.add_done_callback(lambda _task: job.pop("task", None))
        return self._meme_describe_job_view(job)

    async def _meme_describe_batch_run(
        self, job: dict[str, Any], targets: list[dict[str, str]]
    ) -> None:
        """并发看图写描述；每完成一张就更新进度，停止时让在飞的那几张跑完。"""

        workers = int(job.get("workers") or 3)
        sem = asyncio.Semaphore(max(1, workers))
        lock = asyncio.Lock()

        async def one(item: dict[str, str]) -> None:
            async with sem:
                if str(job.get("status") or "") != "running":
                    return
                entry_id = str(item.get("id") or "")
                media_id = str(item.get("media_id") or "")
                caption = ""
                reason = ""
                source = ""
                try:
                    source = self.engine.media_file_source(media_id) if media_id else ""
                except Exception as exc:  # noqa: BLE001
                    reason = f"找不到本地文件：{exc}"[:80]
                if not source and not reason:
                    reason = "找不到这张图的本地副本"
                fields: dict[str, str] = {}
                if source:
                    try:
                        fields = await self.vision.describe_meme_fields(source)
                    except Exception as exc:  # noqa: BLE001
                        reason = f"看图失败：{exc}"[:80]
                    if not fields.get("meaning") and not reason:
                        reason = "模型没给出可用的描述"
                if fields.get("meaning"):
                    try:
                        result = await self.db.call(
                            "update_meme_entry",
                            entry_id,
                            meaning=fields.get("meaning") or "",
                            use_when=fields.get("use_when") or "",
                            avoid_when=fields.get("avoid_when") or "",
                        )
                    except Exception as exc:  # noqa: BLE001
                        result = {"ok": False, "reason": f"写不回去：{exc}"}
                    if isinstance(result, dict) and result.get("ok"):
                        caption = fields.get("meaning") or ""
                    else:
                        reason = str((result or {}).get("reason") or "写不回去")[:80]
                async with lock:
                    job["done"] = int(job.get("done") or 0) + 1
                    if caption:
                        job["updated"] = int(job.get("updated") or 0) + 1
                    else:
                        job.setdefault("failed", []).append(
                            {
                                "id": entry_id,
                                "name": str(item.get("name") or ""),
                                "reason": reason or "没补成",
                            }
                        )

        try:
            await asyncio.gather(*(one(item) for item in targets))
            job["status"] = (
                "cancelled" if str(job.get("status") or "") == "cancelling" else "done"
            )
        except Exception as exc:  # noqa: BLE001
            job["status"] = "error"
            job["error"] = f"{exc}"[:200]
        finally:
            job["finished_at"] = time.time()

    async def api_meme_edit(self):
        """改语义与备注（乐观锁：页面带着 ``revision`` 来，撞了就报冲突）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        entry_id = str(payload.get("id", "") or "").strip()
        if not entry_id:
            return error_response("要给一个收藏编号", status_code=400)
        fields, problem = self._meme_edit_fields(payload.get("fields") or {})
        if problem is not None:
            return problem
        try:
            expected = int(payload.get("revision") or 0)
        except (TypeError, ValueError):
            expected = 0
        try:
            result = await self.db.call(
                "update_meme_entry",
                entry_id,
                expected_revision=expected or None,
                **fields,
            )
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "改不动这条收藏")
        if not result.get("ok"):
            reason = str(result.get("reason") or "")
            if reason == "not_found":
                return json_response(
                    {"ok": False, "reason": f"没有这个收藏：{entry_id}", "id": entry_id}
                )
            if reason == "version_conflict":
                return json_response(
                    {
                        "ok": False,
                        "reason": "这条收藏刚在别处改过，刷新一下再改",
                        "id": entry_id,
                        "revision": result.get("revision"),
                    }
                )
            return json_response({"ok": False, "reason": f"改不动：{reason}", "id": entry_id})
        return json_response(
            {
                "ok": True,
                "id": entry_id,
                "revision": result.get("revision"),
                "changed": bool(result.get("changed")),
                "entry": result.get("entry"),
            }
        )

    async def api_meme_toggle(self):
        """禁用 / 启用一条收藏（只动收藏记录，不碰底层文件）。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        entry_id = str(payload.get("id", "") or "").strip()
        if not entry_id:
            return error_response("要给一个收藏编号", status_code=400)
        enabled = payload.get("enabled")
        if enabled is None:
            return error_response("要说清是禁用还是启用", status_code=400)
        status = "enabled" if bool(enabled) else "disabled"
        try:
            result = await self.db.call("set_meme_entry_status", entry_id, status)
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "改不动这条收藏")
        if not result:
            return json_response(
                {"ok": False, "reason": f"没有这个收藏：{entry_id}", "id": entry_id}
            )
        return json_response(
            {
                "ok": True,
                "id": entry_id,
                "enabled": status == "enabled",
                "file_present": await asyncio.to_thread(
                    self._meme_store().file_present, (result or {}).get("media_id")
                ),
            }
        )

    def _spawn_meme_media_discard(self, media_ids: Any) -> None:
        """把"删图片文件"丢到后台线程（用户 m21273：删除不该把页面卡住）。

        用线程而不是 ``asyncio.create_task``：这个动作不碰事件循环，而且页面请求
        返回之后任务还得继续跑完（用 task 的话，某些宿主在请求结束就回收循环）。
        """

        wanted = [str(item).strip() for item in list(media_ids or ()) if str(item or "").strip()]
        if not wanted:
            return
        threads = getattr(self, "_meme_discard_threads", None)
        if threads is None:
            threads = self._meme_discard_threads = []
        thread = threading.Thread(
            target=self._meme_media_discard,
            args=(wanted,),
            name="vw-meme-discard",
            daemon=True,
        )
        threads.append(thread)
        thread.start()

    def _meme_media_discard(self, media_ids: Any) -> int:
        """后台删图：一张一张来，失败只记日志（记录已经删掉了，文件不是关键路径）。"""

        removed = 0
        try:
            store = self._meme_store()
        except Exception as exc:  # noqa: BLE001
            self.logger.debug(f"[virtual_world] 后台删图跳过：{exc}")
            return 0
        for media_id in list(media_ids or ()):
            try:
                if store.discard_media(media_id):
                    removed += 1
            except Exception as exc:  # noqa: BLE001
                self.logger.debug(f"[virtual_world] 后台删图失败 {media_id}：{exc}")
        return removed

    def flush_meme_deletions(self, timeout: float = 10.0) -> int:
        """等后台删图线程跑完（测试与脚本用；页面路径不调它）。"""

        threads = list(getattr(self, "_meme_discard_threads", ()) or ())
        for thread in threads:
            thread.join(timeout)
        self._meme_discard_threads = [item for item in threads if item.is_alive()]
        return len(threads)

    async def api_meme_delete(self):
        """**彻底删除**收藏：记录、来源、变体、用法，以及底层图片文件。

        用户 2026-10-29 的口径：删就是删，不要"删了记录但文件还在"；
        只是不想让她用就点「停用」（``meme/toggle``），那条路不删任何东西。

        ``ids`` 一批就走批量；``id`` 单条照旧（老前端与脚本不动）。
        文件只在确实没人再用时才删：同一份内容还挂在别的收藏上、或被 pin 住
        （正在发送 / 任务里在用）都留着，返回里的 ``file_removed`` 说明删没删。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        store = self._meme_store()
        entry_id = str(payload.get("id", "") or "").strip()
        raw_ids = payload.get("ids") or []
        batch: list[str] = []
        if not entry_id and isinstance(raw_ids, (list, tuple)):
            batch = [str(item).strip() for item in raw_ids if str(item or "").strip()]
            if not batch:
                return error_response("要选几条收藏再删", status_code=400)
        elif entry_id:
            batch = [entry_id]
        else:
            return error_response("要给一个收藏编号", status_code=400)
        done: list[str] = []
        missed: list[str] = []
        pending: list[str] = []
        try:
            for item_id in batch[:200]:
                # 用户 m21273：「删除好卡，你后台异步删就可以了，把删除记录结果返回就行」。
                # 记录走同步（毫秒级），图片文件丢后台删（删文件才是慢的那一步）。
                outcome = await asyncio.to_thread(store.forget, item_id)
                if outcome.get("ok"):
                    done.append(item_id)
                    media_id = str(outcome.get("media_id") or "")
                    if outcome.get("file_pending") and media_id:
                        pending.append(media_id)
                else:
                    missed.append(item_id)
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "删不掉这条收藏")
        if pending:
            self._spawn_meme_media_discard(pending)
        files = 0
        note = f"删掉 {len(done)} 条收藏"
        if pending:
            note += f"，{len(pending)} 张图在后台清理"
        if missed:
            note += f"，{len(missed)} 条没找到"
        result: dict[str, Any] = {
            "ok": bool(done),
            "ids": done,
            "missing": missed,
            "files_removed": files,
            "files_pending": len(pending),
            "note": note,
            "message": note,
        }
        if entry_id:
            result["id"] = entry_id
            result["hard"] = True
            result["file_kept"] = False
        if not done:
            result["ok"] = False
            result["reason"] = f"没有这个收藏：{entry_id or ','.join(batch[:3])}"
        return json_response(result)

    async def api_meme_backfill(self):
        """M5：把已收图的**资产事实**（宽高 / 帧数）补齐。默认只预览。

        以前只存了 mime 与字节数，宽高和帧数一直是 0（卡片上就只剩个"动图"），
        所以给一个能重复跑、只补空字段、且**默认不写**的入口：``confirm=true`` 才落盘。
        探不出来的（坏图 / 超大 / 没装 Pillow）如实计数，绝不编尺寸。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        confirm = bool(payload.get("confirm"))
        try:
            limit = int(payload.get("limit") or 200)
        except (TypeError, ValueError):
            limit = 200
        store = self._meme_store()
        try:
            result = await asyncio.to_thread(
                store.backfill_asset_facts,
                media_store=self.engine.media_store(),
                limit=max(1, min(1000, limit)),
                dry_run=not confirm,
                only_missing=True,
                now=self.engine._now(),
            )
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "补齐图片信息失败")
        if not isinstance(result, dict):
            return json_response({"ok": False, "reason": "补齐没有返回结果"})
        payload_out = dict(result)
        payload_out["dry_run"] = not confirm
        if not confirm:
            payload_out["note"] = "这是预览：确认之后再点一次才会写进去。"
        return json_response(payload_out)

    async def api_meme_cleanup(self):
        """整理：清过期的展示记录与没人引用的资产元数据。默认只预览。"""

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        store = self._meme_store()
        try:
            keep_days = int(store.settings.exposure_keep_days or 30)
            plan = {
                "exposure_keep_days": keep_days,
                "exposures": await self.db.call(
                    "count_exposures"
                ),
            }
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "算不出要清理什么")
        if not bool(payload.get("confirm")):
            return json_response({"ok": True, "dry_run": True, "plan": plan})
        try:
            removed_exposures = await self.db.call(
                "cleanup_meme_exposures", keep_days=keep_days
            )
            removed_assets = await self.db.call("cleanup_meme_assets")
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "清理失败")
        return json_response(
            {
                "ok": True,
                "dry_run": False,
                "plan": plan,
                "removed_exposures": removed_exposures,
                "removed_assets": removed_assets,
                "note": "只清了过期的展示记录与没人引用的资产元数据，图片文件一件没动。",
            }
        )

    async def api_meme_upload(self):
        """用户主动上传一张表情包（编辑器里点「上传表情包」）。

        与聊天里收图走**同一条数据路径**（``MemeStore.collect_image``）：先把字节落进
        资产库拿到 ``media_id``，再建收藏记录。所以同一张图再传一次就是"已经收过了"，
        不会多出第二条记录；上传成功后名字与含义都能在右侧详情里改。

        总开关关着也允许上传：这一页本来就"关着也能看、能改、能清理"，收进来等打开
        就能用；反过来，上传本身绝不会往聊天里发图。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        data = str(payload.get("data") or "").strip()
        if not data:
            return error_response("要选一张图片", status_code=400)
        # 文件名去掉扩展名当默认名字；真名留空就等用户在详情里填
        raw_name = " ".join(str(payload.get("name") or "").split())
        name = raw_name[:40]
        # 收下的表情一律通用（用户 m20：去掉会话限制），不再问"哪个会话能用"
        scope_id = "*"
        source = data if data.startswith("data:") else f"base64://{data}"
        try:
            limit = int(self.engine.media_settings().get("max_file_bytes") or 0)
        except Exception:
            limit = 0
        # base64 大约比原字节大 4/3：先粗筛一次，省得白解码再被资产库拒
        if limit > 0 and len(data) > limit * 2:
            return json_response(
                {
                    "ok": False,
                    "reason": f"这张图太大了（上限 {self._meme_size_text(limit)}）",
                }
            )
        try:
            media_id = await self.engine.cache_media(source)
        except Exception as exc:  # noqa: BLE001 - 统一翻成中文原因
            return self._meme_error(exc, "存不进资产库")
        if not media_id:
            return json_response({"ok": False, "reason": "存不进资产库：格式不支持或超出大小上限"})
        now = time.time()
        try:
            store = self._meme_store()
            result = await asyncio.to_thread(
                store.collect_image,
                media_id=media_id,
                name=name,
                scope_id=scope_id,
                # 来源写清楚是"人手动传的"：跟聊天里收下的图区分得开
                source={
                    "origin": "manual",
                    "origin_kind": "manual",
                    "occurred_at": now,
                },
                # 资产库实情（类型/大小/动图）与时间戳都要给：少一样，卡片上就是空的
                asset=asset_facts(self.engine.media_store(), media_id),
                now=now,
            )
        except Exception as exc:  # noqa: BLE001
            return self._meme_error(exc, "收藏写不进去")
        if not result.get("ok"):
            return json_response(
                {"ok": False, "reason": "这张图没能收进收藏，看看它还在不在资产库里"}
            )
        created = bool(result.get("created"))
        return json_response(
            {
                "ok": True,
                "created": created,
                "id": str(result.get("entry_id") or ""),
                "state": str(result.get("state") or ""),
                "entry": result.get("entry") or {},
                "note": "已经收进收藏" if created else "这张图之前就收藏过了",
            }
        )

    async def _meme_collect_path(
        self,
        path: "Path",
        *,
        store: Any,
        size_limit: int,
        now: float,
    ) -> tuple[str, str]:
        """把服务器目录里的一个文件收进收藏：``("created"|"existed"|"failed", 原因)``。

        上传、目录导入、目录导入的后台任务共用这一条，省得三处各写一遍（也就不会
        出现"批量里少写一个字段"这种偏差）。
        """

        name = path.stem.strip()[:40]
        try:
            body = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:  # noqa: BLE001
            return "failed", f"{path.name}：读不出来（{exc}）"
        if size_limit > 0 and len(body) > size_limit:
            return "failed", f"{path.name}：太大了（上限 {self._meme_size_text(size_limit)}）"
        # 用户 m21273「导入好慢」：这条路以前把字节 base64 编码一遍、再让 cache_media
        # 解码回来——多一次全量拷贝与一趟字符串驻留。本地文件直接进资产库，
        # 编码/解码这一趟就免了（校验、sha256、落盘仍在 MediaStore.put 里）。
        try:
            asset = await asyncio.to_thread(
                self.engine.media_store().put, body, source="meme_import"
            )
            media_id = str(getattr(asset, "media_id", "") or "")
        except Exception as exc:  # noqa: BLE001
            return "failed", f"{path.name}：存不进资产库（{exc}）"
        if not media_id:
            return "failed", f"{path.name}：格式不支持或超出大小上限"
        try:
            result = await asyncio.to_thread(
                store.collect_image,
                media_id=media_id,
                name=name,
                scope_id="*",
                source={
                    "origin": "manual_folder",
                    "origin_kind": "manual_folder",
                    "occurred_at": now,
                },
                asset=asset_facts(self.engine.media_store(), media_id),
                now=now,
            )
        except Exception as exc:  # noqa: BLE001
            return "failed", f"{path.name}：收藏写不进去（{exc}）"
        if result.get("ok") and result.get("created"):
            return "created", ""
        if result.get("ok"):
            return "existed", ""
        return "failed", f"{path.name}：没能收进收藏"

    def _meme_import_job(self) -> dict[str, Any] | None:
        """当前这轮「从文件夹导入」任务（一次只允许一个）。"""

        return getattr(self, "_meme_import_current", None)

    def _meme_import_job_view(self, job: dict[str, Any] | None) -> dict[str, Any]:
        """进度快照（页面轮询这个）：只回数字，不回 asyncio 任务对象。"""

        if not isinstance(job, dict):
            return {}
        return {
            "id": str(job.get("id") or ""),
            "status": str(job.get("status") or ""),
            "path": str(job.get("path") or ""),
            "total": int(job.get("total") or 0),
            "done": int(job.get("done") or 0),
            "created": int(job.get("created") or 0),
            "existed": int(job.get("existed") or 0),
            "failed": int(job.get("failed") or 0),
            "reasons": [str(item)[:120] for item in (job.get("reasons") or [])][:5],
            "started_at": float(job.get("started_at") or 0.0),
            "finished_at": float(job.get("finished_at") or 0.0),
            "error": str(job.get("error") or "")[:200],
        }

    def _meme_import_batch_start(
        self,
        *,
        files: list["Path"],
        folder: str,
        store: Any,
        size_limit: int,
    ) -> dict[str, Any]:
        """起一个后台导入任务（页面只轮询进度；用户 m18755 要进度条）。"""

        current = self._meme_import_job()
        if isinstance(current, dict) and str(current.get("status") or "") in {
            "running",
            "cancelling",
        }:
            return current
        job: dict[str, Any] = {
            "id": f"imp{int(time.time() * 1000) % 100000000}",
            "status": "running",
            "path": str(folder),
            "total": len(files),
            "done": 0,
            "created": 0,
            "existed": 0,
            "failed": 0,
            "reasons": [],
            "started_at": time.time(),
            "finished_at": 0.0,
            "error": "",
        }
        if not files:
            job["status"] = "done"
            job["finished_at"] = time.time()
            self._meme_import_current = job
            return job
        task = asyncio.create_task(
            self._meme_import_batch_run(job, files, store, size_limit)
        )
        job["task"] = task
        task.add_done_callback(lambda _t, j=job: j.pop("task", None))
        self._meme_import_current = job
        return job

    async def _meme_import_batch_run(
        self,
        job: dict[str, Any],
        files: list["Path"],
        store: Any,
        size_limit: int,
    ) -> None:
        """逐张收；每收一张跳一次进度，点停止就让当前这张做完再收。"""

        now = time.time()
        # 用户 m21273「导入好慢」：一张一张串行等于把 IO 排在一条队里。
        # 读盘/哈希/落盘都在线程里做，这里三路并发就够（再多会跟聊天抢磁盘）。
        gate = asyncio.Semaphore(3)

        async def take(path: "Path") -> None:
            if str(job.get("status") or "") != "running":
                return
            async with gate:
                if str(job.get("status") or "") != "running":
                    return
                state, reason = await self._meme_collect_path(
                    path, store=store, size_limit=size_limit, now=now
                )
            job["done"] = int(job.get("done") or 0) + 1
            if state == "created":
                job["created"] = int(job.get("created") or 0) + 1
            elif state == "existed":
                job["existed"] = int(job.get("existed") or 0) + 1
            else:
                job["failed"] = int(job.get("failed") or 0) + 1
                if reason and len(job.get("reasons") or []) < 5:
                    job.setdefault("reasons", []).append(reason)

        try:
            await asyncio.gather(*(take(path) for path in files))
            job["status"] = (
                "cancelled" if str(job.get("status") or "") == "cancelling" else "done"
            )
        except Exception as exc:  # noqa: BLE001
            job["status"] = "error"
            job["error"] = f"{exc}"[:200]
        finally:
            job["finished_at"] = time.time()

    async def api_meme_import(self):
        """把一个目录里的图片整批收进表情包收藏（用户 m08008：不想一张张导）。

        这个目录是**运行 AstrBot 那台机器上的**（不是浏览器所在的电脑），所以界面上
        写的就是"服务器上的目录"。按扩展名挑图，``recursive`` 决定要不要进子目录；
        每一张都走跟「上传表情包」同一条路（``cache_media`` → ``collect_image``），
        所以已经收过的只会记成"重复"，不会多出第二条收藏。
        """

        payload = await request.json(default={}) or {}
        guard = self._guard(payload)
        if guard is not None:
            return guard
        if not isinstance(payload, dict):
            payload = {}
        # 批量导入是后台任务：页面只轮询进度/停一次（用户 m18755：要进度条）。
        if payload.get("status") is True:
            return json_response(
                {"ok": True, "job": self._meme_import_job_view(self._meme_import_job())}
            )
        if payload.get("stop") is True:
            job = self._meme_import_job()
            if job is not None and str(job.get("status") or "") == "running":
                job["status"] = "cancelling"
            return json_response(
                {"ok": True, "job": self._meme_import_job_view(job)}
            )
        raw = " ".join(str(payload.get("path") or "").split())
        if not raw:
            return error_response("要写一个目录（服务器上存图的那个文件夹）", status_code=400)
        folder = Path(os.path.expanduser(raw))
        try:
            if not folder.is_dir():
                return error_response(f"这不是一个目录：{raw}", status_code=400)
        except OSError:
            return error_response(f"打不开这个目录：{raw}", status_code=400)
        recursive = payload.get("recursive") is not False
        try:
            # 默认一次 500 张（用户 m19069 问上限）：导入只是落盘+写库，不调模型，
            # 所以不必按 200 卡；实在更多就再点一次（每次都会跳过已有的）。
            limit = max(1, min(2000, int(payload.get("limit") or 500)))
        except (TypeError, ValueError):
            limit = 500
        suffixes = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
        try:
            walker = folder.rglob("*") if recursive else folder.glob("*")
            files = sorted(
                (item for item in walker if item.is_file() and item.suffix.lower() in suffixes),
                key=lambda item: str(item).lower(),
            )
        except OSError as exc:  # noqa: BLE001 - 统一翻成中文原因
            return error_response(f"读目录出错：{exc}", status_code=400)
        total = len(files)
        picked = files[:limit]
        store = self._meme_store()
        try:
            size_limit = int(self.engine.media_settings().get("max_file_bytes") or 0)
        except Exception:  # noqa: BLE001
            size_limit = 0
        created = 0
        existed = 0
        failed = 0
        reasons: list[str] = []
        now = time.time()
        if payload.get("all") is True:
            job = self._meme_import_batch_start(
                files=picked, folder=str(folder), store=store, size_limit=size_limit
            )
            return json_response(
                {
                    "ok": True,
                    "job": self._meme_import_job_view(job),
                    "total": total,
                    "picked": len(picked),
                }
            )
        for path in picked:
            state, reason = await self._meme_collect_path(
                path, store=store, size_limit=size_limit, now=now
            )
            if state == "created":
                created += 1
            elif state == "existed":
                existed += 1
            else:
                failed += 1
                if reason and len(reasons) < 5:
                    reasons.append(reason)
        return json_response(
            {
                "ok": True,
                "path": str(folder),
                "total": total,
                "picked": len(picked),
                "created": created,
                "existed": existed,
                "failed": failed,
                "reasons": reasons,
                "note": f"收下 {created} 张"
                + (f"、{existed} 张以前就有" if existed else "")
                + (f"、{failed} 张没成" if failed else ""),
            }
        )
