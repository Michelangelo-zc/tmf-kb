"""附件正文提取：按文件头认类型，表格与文本都要留得下来。"""

from __future__ import annotations

import io
import zipfile

import openpyxl
import pytest

from tmfkb.attachments.extract import (
    MAGIC_OLE,
    MAGIC_PDF,
    Extracted,
    extract_bytes,
    sniff,
)


def _xlsx(rows: list[list[object]]) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _docx(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    import docx

    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    if table:
        grid = document.add_table(rows=len(table), cols=len(table[0]))
        for row_index, row in enumerate(table):
            for col_index, value in enumerate(row):
                grid.cell(row_index, col_index).text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_sniff_by_magic_not_extension():
    assert sniff(b"%PDF-1.7 ...", filename="x.doc") == "pdf"
    assert sniff(MAGIC_OLE + b"\x00" * 100, filename="x.pdf") == "ole"
    assert sniff(b"PK\x03\x04" + b"word/document.xml".ljust(200, b" ")) == "docx"
    assert sniff(b"PK\x03\x04" + b"xl/workbook.xml".ljust(200, b" ")) == "xlsx"
    assert sniff("<html><body>x</body></html>".encode()) == "html"


def test_xlsx_table_and_cells():
    data = _xlsx(
        [
            ["序号", "标题", "文号"],
            [1, "国家税务总局关于某事项的通知", "国税发〔2000〕1号"],
            [None, None, None],
            [2, "另一份文件", "国税函〔2001〕2号"],
        ]
    )
    result = extract_bytes(data, filename="a.xlsx")
    assert isinstance(result, Extracted)
    assert result.method == "xlsx"
    assert len(result.tables) == 1
    rows = result.tables[0].rows
    # 空行被删掉；数字 1 不会渲染成 1.0
    assert rows[1] == ("1", "国家税务总局关于某事项的通知", "国税发〔2000〕1号")
    assert len(rows) == 3


def test_docx_paragraphs_and_table():
    data = _docx(["附件", "废止文件目录"], [["序号", "文件名称"], ["1", "某通知"]])
    result = extract_bytes(data, filename="a.docx")
    assert result.method == "docx"
    assert "废止文件目录" in result.text
    assert result.tables[0].rows[1] == ("1", "某通知")


def test_plain_text_falls_back_to_gb18030():
    result = extract_bytes(
        "国家税务总局关于公布全文失效废止的税收规范性文件目录的公告".encode("gb18030")
    )
    assert result.method == "text"
    assert "国家税务总局" in result.text


def test_empty_and_archive_are_explicit():
    assert extract_bytes(b"").kind == "empty"
    archive = extract_bytes(b"PK\x03\x04" + b"\x00" * 40, filename="a.zip")
    assert archive.kind == "empty"
    assert any("压缩包" in warning for warning in archive.warnings)


def test_table_row_cap_adds_warning():
    data = _xlsx([[str(i)] for i in range(10)])
    result = extract_bytes(data, max_rows=5)
    assert result.tables[0].height == 5
    assert any("截断" in warning for warning in result.warnings)


def test_broken_pdf_returns_warning_not_exception():
    result = extract_bytes(MAGIC_PDF + b"\nnot really a pdf", filename="a.pdf")
    assert result.kind == "empty"
    assert result.warnings
