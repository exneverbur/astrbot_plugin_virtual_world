"""Bounded Windows Codex fallback for a short illustrated report and a flat worksheet.

Only data crosses the boundary: no scripts, host filenames, markup or arbitrary
formulas. Native files still take precedence and use the normal approval path.
"""
from __future__ import annotations

import json
import math
import re
from io import BytesIO
from pathlib import Path

from . import agent_artifacts as files, attachment_store as store


GUIDE = '''Windows 文档兼容接口：若本地写入工具不可用，不重试命令。普通单页图文 PDF 或单表 Excel 可由宿主排版，改为仅返回严格 JSON，不写解释或代码围栏：
{"solis_documents":[{"name":"简报.pdf","title":"标题","images":[1,2],"sections":[["小标题","段落正文"]]},{"name":"表格.xlsx","title":"标题","columns":["项目","金额","备注"],"rows":[["项目名称",100,"说明"]],"sum_column":2}]}
按本轮交付清单原文件名、原顺序和数量填写，只返回需要的文档。PDF 一页，标题≤24字，1至6节（小标题≤28字，正文每节≤130字，总计建议≤450字），images 是需嵌入的本轮图片序号（按附件路径中的图片顺序从1开始，0到2张），不填路径。Excel 2至8列，每行等宽，金额用数字，sum_column 指要自动求和的纯数字列（从1开始，不求和填0），不要自己添加合计行；总预算等说明可放表格标题或备注。只交完整实际内容，无法满足需求时说明限制，绝不虚报已写入。'''


def supports(outputs):
    formats = [Path(n).suffix.lower() or n for n in outputs]
    return 0 < len(formats) <= 2 and len(set(formats)) == len(formats) and set(formats) <= {'.pdf', '.xlsx'}


def _check(ok):
    if not ok:
        raise ValueError('文档数据与交付清单或排版限制不符')


def _text(value, size, *, empty=False):
    _check(isinstance(value, str) and len(value) <= size and (empty or value.strip())
           and not any(ord(c) < 32 and c != '\n' for c in value))
    return ' '.join(value.split())


def _pdf(doc, images, read):
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    _check(set(doc) == {'name', 'title', 'sections', 'images'})
    sections, ids = doc['sections'], doc['images']
    _check(isinstance(sections, list) and 1 <= len(sections) <= 6)
    _check(isinstance(ids, list) and len(ids) <= 2 and all(type(i) is int and 1 <= i <= len(images) for i in ids)
           and len(set(ids)) == len(ids))
    stream = BytesIO()
    font = 'STSong-Light'
    pdfmetrics.registerFont(UnicodeCIDFont(font))
    c = canvas.Canvas(stream, pagesize=(595, 842))
    title = _text(doc['title'], 24)
    c.setTitle(title)
    c.setFillColorRGB(.06, .21, .26)
    c.rect(0, 744, 595, 98, fill=1, stroke=0)
    c.setFillColorRGB(1, 1, 1)
    c.setFont(font, 20)
    c.drawString(40, 784, title)
    y = 718
    for j, i in enumerate(ids):
        blob = read(images[i-1])
        with Image.open(BytesIO(blob)) as im:
            _check(im.width * im.height <= 12_000_000 and im.format in ('PNG', 'JPEG', 'WEBP', 'GIF'))
            im.load()
            c.drawImage(ImageReader(im.convert('RGB')), 40 + j * 264, y - 148,
                        251 if len(ids) == 2 else 515, 148, preserveAspectRatio=True)
    if ids:
        y -= 170
    for i, pair in enumerate(sections, 1):
        _check(isinstance(pair, list) and len(pair) == 2)
        heading, body = _text(pair[0], 28), _text(pair[1], 130)
        c.setFillColorRGB(.02, .37, .36)
        c.setFont(font, 14)
        c.drawString(40, y-12, f'{i:02d}    {heading}')
        y -= 34
        c.setFillColorRGB(.12, .21, .28)
        c.setFont(font, 11)
        line = ''
        # Keep times, prices and short Latin words intact across Chinese line breaks.
        for token in re.findall(r"[0-9]+(?:[,:.][0-9]+)*|[A-Za-z]+|.", body):
            if c.stringWidth(token, font, 11) > 510:
                raise ValueError('文档中存在过长的连续单词或数字')
            if c.stringWidth(line + token, font, 11) > 510 and token not in '。，、；：！？）】':
                c.drawString(40, y, line)
                y -= 17
                line = ''
            line += token if line else token.lstrip()
        _check(y >= 36)
        c.drawString(40, y, line)
        y -= 32
    c.save()
    return stream.getvalue()


def _xlsx(doc):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    _check(set(doc) == {'name', 'title', 'columns', 'rows', 'sum_column'})
    cols, rows, total = doc['columns'], doc['rows'], doc['sum_column']
    _check(isinstance(cols, list) and 2 <= len(cols) <= 8 and isinstance(rows, list) and 1 <= len(rows) <= 500)
    _check(type(total) is int and 0 <= total <= len(cols))
    book = Workbook()
    sheet = book.active
    sheet.title = '明细'
    sheet.freeze_panes = 'A3'
    sheet.sheet_view.showGridLines = False
    sheet.merge_cells(start_row=1, end_row=1, start_column=1, end_column=len(cols))
    sheet.row_dimensions[1].height = 36
    for j in range(1, len(cols)+1):
        sheet.column_dimensions[get_column_letter(j)].width = 22 if j != len(cols) else 42
    for i, row in enumerate([[_text(doc['title'], 60)], cols, *rows], 1):
        _check(isinstance(row, list) and (i == 1 or len(row) == len(cols)))
        for j, value in enumerate(row, 1):
            cell = sheet.cell(i, j)
            if i > 2 and type(value) in (int, float):
                _check(abs(value) <= 1e14 and math.isfinite(value))
                cell.value = value
                cell.number_format = '#,##0.00' if j == total or type(value) is float else '#,##0'
            else:
                _check(i <= 2 or j != total)
                cell.value = _text(value, 180, empty=i > 2)
                cell.data_type = 's'  # never interpret supplied text as a formula
            cell.font = Font(name='Microsoft YaHei', size=14 if i == 1 else 11, bold=i <= 2,
                             color='FFFFFF' if i <= 2 else '133443')
            cell.fill = PatternFill('solid', fgColor=('103644' if i == 1 else '116C69') if i <= 2
                                    else ('F0F6F5' if i % 2 else 'FFFFFF'))
            cell.alignment = Alignment(vertical='center', wrap_text=True)
        if i != 1:
            sheet.row_dimensions[i].height = 30 if i == 2 else 42
    if total:
        last = len(rows)+2
        letter = get_column_letter(total)
        sheet.cell(last+1, 2 if total == 1 else 1, '合计')
        sheet.cell(last+1, total, f'=SUM({letter}3:{letter}{last})').number_format = '#,##0.00'
        for cell in sheet[last+1]:
            cell.font = Font(bold=True, color='116C69')
            cell.fill = PatternFill('solid', fgColor='D7EFEC')
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def render(reply, outputs, base, session, inputs, directory, task_id, limit):
    _check(supports(outputs) and len(reply) <= 64000)
    bundle = json.loads(reply)
    _check(isinstance(bundle, dict) and set(bundle) == {'solis_documents'})
    docs = bundle['solis_documents']
    _check(isinstance(docs, list) and len(docs) == len(outputs))
    images = [item for item in inputs if item.get('kind') == 'image']
    prepared = []
    for doc, expected in zip(docs, outputs, strict=True):
        _check(isinstance(doc, dict))
        name = doc.get('name')
        _check(isinstance(name, str) and files.requested(name, [expected]))
        target = files.safe_artifact_path(base, task_id, name, task_dir=directory)
        _check(target and target.name == name and target.resolve() == target and not target.exists())
        blob = (_pdf(doc, images, lambda item: store.read(base, session, item))
                if target.suffix.lower() == '.pdf' else _xlsx(doc))
        _check(0 < len(blob) <= limit)
        files._inspect(blob, target.suffix.lower())
        prepared.append((name, blob))
    for name, blob in prepared:
        result = files.write_artifact(base, task_id, name, blob, task_dir=directory, max_bytes=limit)
        _check(result['ok'])
    return [name for name, _ in prepared]
