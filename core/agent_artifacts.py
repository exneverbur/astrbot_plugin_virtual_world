"""B4：产物的**磁盘**那一半 —— 写、列、删，全部限制在任务自己的目录里。

方案见 `.vwtest/b3-executor-plan.md` §3。路径策略（允许写到哪）在
:mod:`core.agent_tools`；这里只负责真的落盘、算大小、按台账清理。

为什么不进媒体资产库（`core/media_store.py`）：那是**图片**域（有内容身份、去重、GC、
手动 pin），这里是她生成的**文档**（每条都该独立留着、按任务组织、过期就删）。
两套东西混在一起，资产库那套"同内容只留一份"的语义反而会把两份内容相同的报告
合成一份——那是错的。
"""

from __future__ import annotations

import hashlib
import mimetypes
import re
from io import BytesIO
from xml.etree import ElementTree
import os
from pathlib import Path
from typing import Any, Mapping
from zipfile import ZipFile

from .agent_tools import artifact_root, safe_artifact_path


INTERMEDIATE_DIR = "intermediate"


def prepare_workspace(root: Path, task_id: str, *, fresh: bool = False) -> Path:
    """Create a direct task directory without following pre-existing redirects."""
    if not task_id or not all(c.isascii() and (c.isalnum() or c in "_-") for c in task_id):
        raise ValueError("无效的任务编号")
    root = root.resolve()
    task_dir = root / task_id
    intermediate = task_dir / INTERMEDIATE_DIR
    if task_dir.resolve() != task_dir or intermediate.resolve() != intermediate:
        raise ValueError("任务工作目录不能是重定向路径")
    if fresh:
        task_dir.mkdir(parents=True, exist_ok=False)
    intermediate.mkdir(parents=True, exist_ok=True)
    return task_dir


def registered_path(row: Mapping[str, Any]) -> Path | None:
    """Only consume the exact task-root path recorded by the writer."""
    path = Path(str(row.get("path") or ""))
    if not path.is_absolute() or path.parent.name != row.get("task_id") or path.name != row.get("name"):
        return None
    try:
        return path if path.resolve() == path and path.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


_IMAGE_TYPES = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP", ".gif": "GIF"}
_OFFICE_PARTS = {".docx": ("word/document.xml", "document"), ".xlsx": ("xl/workbook.xml", "workbook"),
                 ".pptx": ("ppt/presentation.xml", "presentation")}


def sample_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    n = limit // 3
    mid = (len(text) - n) // 2
    return '…[抽样省略]…'.join((text[:n], text[mid:mid+n], text[-n:]))


def _office_preview(blob: bytes, suffix: str) -> str:
    main, expected = _OFFICE_PARTS[suffix]
    with ZipFile(BytesIO(blob)) as archive:
        members = archive.infolist()
        names = set(archive.namelist())
        if len(members) > 4096 or len(members) != len(names) or sum(m.file_size for m in members) > 64 << 20:
            raise ValueError("压缩包结构或展开大小异常")
        if not {main, "[Content_Types].xml", "_rels/.rels"}.issubset(names):
            raise ValueError("Office 缺少必需部件")
        snippets = []
        styles = set()
        margins = []
        tables = 0
        pages = 0
        for member in members:
            name = member.filename
            data = archive.read(member)  # CRC, including embedded media
            if not name.endswith((".xml", ".rels")):
                continue
            if b"<!DOCTYPE" in data.upper():
                raise ValueError("不支持文档类型声明")
            part = ElementTree.fromstring(data)
            tag = part.tag.split("}")[-1]
            if name == main and (tag != expected or not part.tag.startswith("{")):
                raise ValueError("文档主部件类型不符")
            if name == "[Content_Types].xml" and not any(e.get("PartName") == "/" + main for e in part):
                raise ValueError("缺少文档主部件类型声明")
            if name == "_rels/.rels" and not any(e.get("Target", "").lstrip("/") == main for e in part):
                raise ValueError("主部件引用不符")
            if ((suffix == ".docx" and name == main and part.find("{*}body") is not None)
                    or (suffix == ".xlsx" and name.startswith("xl/worksheets/") and tag == "worksheet")
                    or (suffix == ".pptx" and name.startswith("ppt/slides/") and tag == "sld")):
                pages += 1
            if name == main and suffix == '.docx':
                styles.update(s.get('{%s}val' % s.tag[1:].split('}')[0], '') for s in part.findall('.//{*}pStyle'))
                tables = len(part.findall('.//{*}tbl'))
            if suffix == '.docx' and tag in ('hdr', 'ftr') and len(margins) < 12:
                label = '页眉' if tag == 'hdr' else '页脚'
                text = ''.join(e.text or '' for e in part.findall('.//{*}t'))
                fields = [e.text or '' for e in part.findall('.//{*}instrText')]
                fields.extend(value for e in part.findall('.//{*}fldSimple') for key, value in e.attrib.items()
                              if key.split('}')[-1] == 'instr')
                margins.append(f'{label}部件={text[:160]}，域={" ".join(fields)[:120]}')
            if name == main and suffix == '.xlsx':
                snippets.extend(x.get('name', '') for x in part.findall('.//{*}sheet'))
            if tag in ("sld", "document", "worksheet", "sst"):
                for e in part.iter():
                    if len(snippets) >= 4000:
                        break
                    if e.tag.split("}")[-1] in ("t", "v", "f") and e.text:
                        snippets.append(e.text[:2000])
        if not pages:
            raise ValueError("缺少正文、工作表或幻灯片")
        structure = (f'表格数={tables}；段落样式={sorted(styles)[:30]}' if suffix == '.docx' else f'页/表数={pages}')
        return '；'.join([structure, *margins]) + '；' + sample_text(' '.join(snippets), 18000)


def _inspect(blob: bytes, suffix: str) -> str:
    """Structural readability and a bounded sample, not a semantic acceptance decision."""
    if not blob:
        raise ValueError("空文件")
    if suffix == ".pdf":
        from pypdf import PdfReader
        if not (blob.startswith(b"%PDF-") and blob.rstrip().endswith(b"%%EOF")):
            raise ValueError("PDF 头尾无效")
        reader = PdfReader(BytesIO(blob), strict=True)
        if reader.is_encrypted or not reader.pages:
            raise ValueError("PDF 加密或缺页")
        sample = []
        for index, page in enumerate(reader.pages):
            if page.mediabox.width <= 0 or page.mediabox.height <= 0:
                raise ValueError("页面尺寸无效")
            content = page.get_contents()
            if content is not None:
                content.get_data()
            if index < 16 or index == len(reader.pages) - 1:
                sample.append(f'第{index+1}页：' + sample_text(page.extract_text() or '', 1500))
        return f"共 {len(reader.pages)} 页；" + (" ".join(sample).strip() or "未提取到正文，需核对页面内容")
    if suffix in _OFFICE_PARTS:
        return _office_preview(blob, suffix)
    if suffix in _IMAGE_TYPES:
        from PIL import Image
        with Image.open(BytesIO(blob)) as image:
            if image.format != _IMAGE_TYPES[suffix] or image.width * image.height > 32_000_000:
                raise ValueError("图片格式或尺寸无效")
            image.verify()
        with Image.open(BytesIO(blob)) as image:
            image.load()
            return f"{image.format}，{image.width} × {image.height}，仅验证了图片可读性"
    if suffix in ('.txt', '.csv', '.md', '.py', '.js', '.ts', '.html', '.css', '.json'):
        text = blob.decode("utf-8-sig")
        if suffix == '.py':
            import ast
            ast.parse(text)
        elif suffix == '.json':
            import json
            json.loads(text)
        if not text.strip() or "\x00" in text:
            raise ValueError("文本为空或含二进制内容")
    return ""


def verified_path(row: Mapping[str, Any]) -> Path | None:
    """Check the original bytes before consuming a file. Legacy rows have no digest."""
    path = registered_path(row)
    if path is None:
        return None
    try:
        stat = path.stat()
        size = int(row.get("size_bytes") or 0)
        if stat.st_nlink != 1 or not stat.st_size or (size and size != stat.st_size):
            return None
        if row.get("sha256"):
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != row["sha256"]:
                    return None
        elif not register_workspace_artifact(path.parent, path.name, max_bytes=DEFAULT_MAX_BYTES)["ok"]:
            return None
        return path
    except (OSError, ValueError, TypeError):
        return None


def expired_path(base: Path, row: Mapping[str, Any]) -> Path | None:
    if row.get("sha256"):
        return verified_path(row)
    # Old ledgers may have estimated sizes. Only clean the exact plugin-owned legacy path;
    # never use this relaxed check to read, send, or remove external workspace files.
    path = registered_path(row)
    expected = safe_artifact_path(base, row.get("task_id"), row.get("name"))
    return path if path and path == expected and path.stat().st_nlink == 1 else None


def document_preview(path: Path) -> str:
    if path.suffix.lower() not in {*_OFFICE_PARTS, *_IMAGE_TYPES, ".pdf"}:
        return ""
    try:
        return _inspect(path.read_bytes(), path.suffix.lower())
    except Exception:
        return "无法读取正文，不能据此确认内容达标"


def delivery_suffix(goal: str) -> str:
    formats = {"pdf": ".pdf", "docx": ".docx", "word": ".docx", "excel": ".xlsx",
               "xlsx": ".xlsx", "ppt": ".pptx", "pptx": ".pptx", "csv": ".csv"}
    return formats.get(goal.lower().lstrip('.'), '')


def requested(name: str, outputs: list[str]) -> bool:
    return name in outputs or Path(name).suffix.lower() in outputs


def select_outputs(rows, outputs):
    """Consume one distinct file per requirement. Ambiguous extra versions fail closed."""
    remaining = {row['name']: row for row in rows if requested(row['name'], outputs)}
    selected = []
    for item in sorted(outputs, key=lambda x: x.startswith('.')):
        match = next((name for name in remaining if requested(name, [item])), None)
        if not match:
            return []
        selected.append(remaining.pop(match))
    if remaining or not all(verified_path(row) for row in selected):
        return []
    return selected


def matches_delivery(rows: list[dict[str, Any]], goal: str) -> bool:
    """An incidental notes file is not a requested PDF, slide deck or spreadsheet."""
    required = delivery_suffix(goal)
    return any((path := verified_path(row)) and (not required or path.suffix.lower() == required) for row in rows)


def register_workspace_artifact(task_dir: Path, name: Any, *, max_bytes: int) -> dict[str, Any]:
    """Inspect an existing task-root file before admitting it to the ledger."""
    target = safe_artifact_path(None, None, name, task_dir=task_dir)
    if target is None:
        return {"ok": False, "detail": "仅接受任务目录根部的纯文件名"}
    try:
        if target.resolve() != target or not target.is_file():
            return {"ok": False, "detail": "任务目录根部没有这个成品文件"}
        with target.open("rb") as stream:
            blob = stream.read(max_bytes + 1)
        if not blob or len(blob) > max_bytes:
            return {"ok": False, "detail": "成品为空或超过大小上限"}
        if target.stat().st_nlink != 1:
            raise ValueError("文件不是独立成品")
        _inspect(blob, target.suffix.lower())
    except Exception as exc:
        return {"ok": False, "detail": f"成品不可读（{type(exc).__name__}）"}
    return {"ok": True, "name": target.name, "path": str(target), "sha256": hashlib.sha256(blob).hexdigest(),
            "mime": guess_mime(target.name), "size_bytes": len(blob)}

# 单个产物的默认上限（真正生效的上限由配置给，这里只是兜底）
DEFAULT_MAX_BYTES = 5 * 1024 * 1024


def discover_documents(task_dir: Path, outputs: list[str] | None = None) -> list[str]:
    """Only final documents directly under the original task root; never recurse."""
    if task_dir.resolve() != task_dir:
        raise ValueError("任务目录发生重定向")
    names = []
    with os.scandir(task_dir) as entries:
        for entry in entries:
            if entry.name.startswith((".", "~")) or not entry.is_file(follow_symlinks=False):
                continue
            if outputs:
                if not requested(entry.name, outputs):
                    continue
            elif Path(entry.name).suffix.lower() not in {'.pdf', *_OFFICE_PARTS, *_IMAGE_TYPES, '.md', '.txt', '.csv'}:
                continue
            if len(names) >= 50:
                raise ValueError("待登记文档超过单次检查上限 50 份")
            names.append(entry.name)
    return sorted(names)


def ensure_task_dir(base: Any, task_id: Any) -> Path:
    """建好这次任务的产物目录（已经存在就直接用）。"""

    root = artifact_root(base, task_id)
    root.mkdir(parents=True, exist_ok=True)
    return root


def guess_mime(name: Any) -> str:
    """按扩展名猜类型（猜不出给 ``application/octet-stream``，别编）。"""

    kind, _encoding = mimetypes.guess_type(str(name or ""))
    return str(kind or "application/octet-stream")


def write_artifact(
    base: Any,
    task_id: Any,
    name: Any,
    data: Any,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    task_dir: Path | None = None,
) -> dict[str, Any]:
    """把字节写进这次任务的目录，返回台账那一行要的字段（失败给 ``ok=False``）。

    **只认 bytes/str**：``str`` 按 UTF-8 编码（她写文档时最自然的形式）。
    路径不安全、超过上限、磁盘写不动都如实回原因，绝不半途留下一个坏文件。
    """

    target = safe_artifact_path(base, task_id, name, task_dir=task_dir)
    if target is None or (task_dir is not None and target.resolve() != target):
        return {"ok": False, "reason": "bad_name", "detail": f"这个文件名不能用：{name}"}
    if isinstance(data, str) and target.suffix.lower() in (".docx", ".xlsx", ".pptx", ".pdf"):
        return {"ok": False, "reason": "bad_data", "detail": "不能用纯文本冒充文档，请生成并登记实际文件"}
    if isinstance(data, str):
        blob = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray)):
        blob = bytes(data)
    else:
        return {"ok": False, "reason": "bad_data", "detail": "只接受文本或字节"}
    limit = int(max_bytes) if int(max_bytes or 0) > 0 else DEFAULT_MAX_BYTES
    if len(blob) > limit:
        return {
            "ok": False,
            "reason": "too_large",
            "detail": f"产物太大（{len(blob)} 字节，上限 {limit}）",
        }
    try:
        _inspect(blob, target.suffix.lower())
        if target.is_symlink() or (target.exists() and target.stat().st_nlink != 1):
            raise ValueError("不能写入重定向文件")
    except Exception as exc:
        return {"ok": False, "reason": "bad_data", "detail": f"文件内容无效（{type(exc).__name__}）"}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if task_dir is None:
            target.write_bytes(blob)
        else:
            try:
                with target.open("xb") as stream:
                    stream.write(blob)
            except FileExistsError:
                if target.stat().st_size != len(blob) or target.read_bytes() != blob:
                    return {"ok": False, "reason": "name_conflict", "detail": "同名成品已存在，请换个文件名"}
    except OSError as exc:
        return {"ok": False, "reason": "write_failed", "detail": f"写文件失败：{exc}"}
    return {
        "ok": True,
        "reason": "",
        "detail": "",
        "name": target.name,
        "sha256": hashlib.sha256(blob).hexdigest(),
        "path": str(target),
        "mime": guess_mime(target.name),
        "size_bytes": len(blob),
    }


def read_artifact(base: Any, task_id: Any, name: Any) -> bytes | None:
    """读回一份产物（越界或不存在返回 ``None``）。"""

    target = safe_artifact_path(base, task_id, name)
    if target is None or not target.is_file():
        return None
    try:
        return target.read_bytes()
    except OSError:
        return None


def delete_artifact(path: Any) -> bool:
    """删一份产物文件（不存在也算成功；删不掉返回 ``False``）。"""

    text = str(path or "").strip()
    if not text:
        return False
    try:
        Path(text).unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def list_task_files(base: Any, task_id: Any) -> list[dict[str, Any]]:
    """这次任务的目录里现在有哪些文件（给页面与"孤儿文件"清理用）。"""

    root = artifact_root(base, task_id)
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for item in sorted(root.iterdir()):
        if not item.is_file():
            continue
        try:
            size = item.stat().st_size
        except OSError:
            size = 0
        found.append(
            {"name": item.name, "path": str(item), "size_bytes": size, "mime": guess_mime(item.name)}
        )
    return found


def prune_task_dirs(base: Any, keep_task_ids: Any) -> list[str]:
    """删掉**不在台账里**的任务目录（重启/清理之后留下的孤儿文件）。

    ``keep_task_ids`` 是台账里还有记录的任务号集合；返回被删掉的目录名。
    """

    root = Path(str(base)) / "artifacts"
    if not root.is_dir() or root.resolve() != root.absolute():
        return []
    keep = {str(item) for item in (keep_task_ids or [])}
    removed: list[str] = []
    for item in sorted(root.iterdir()):
        if not item.is_dir() or item.name in keep or item.resolve() != item.absolute():
            continue
        try:
            for child in sorted(item.iterdir(), reverse=True):
                try:
                    child.unlink()
                except OSError:
                    pass
            os.rmdir(item)
        except OSError:
            continue
        removed.append(item.name)
    return removed
