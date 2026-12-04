"""附件 Markdown：front matter 能解析、表格与父文档链接都在。"""

from __future__ import annotations

import yaml

from tmfkb.attachments.extract import Extracted, Table
from tmfkb.attachments.render import attachment_rel_path, render_attachment_md


def _record():
    return {
        "doc_key": "fgk/c5194714",
        "doc_id": "c5194714",
        "source": "fgk",
        "title": "国家税务总局关于公布废止目录的公告",
        "md_path": "国家税务总局/规范性文件/2020-01-01_公告.md",
    }


def _item():
    return {
        "name": "全文废止的税收规范性文件目录.xls",
        "url": "https://example.test/a.xls",
        "ext": "xls",
        "md_path": "附件/国家税务总局/c5194714-01-全文废止的税收规范性文件目录.md",
        "fetched_at": "2026-12-03T00:00:00Z",
        "sha256": "abc",
        "bytes": 1234,
        "extract": {
            "kind": "table",
            "method": "xls",
            "extracted": True,
            "chars": 10,
            "pages": 0,
            "tables": 1,
            "rows": 1,
            "warnings": [],
            "catalog_entries": 2,
        },
    }


def test_attachment_rel_path_is_stable():
    path = attachment_rel_path(_record(), index=1, name="全文废止的税收规范性文件目录.xls")
    assert path == "附件/国家税务总局/c5194714-01-全文废止的税收规范性文件目录.md"


def test_render_attachment_md_has_front_matter_and_table():
    extracted = Extracted(
        kind="table",
        method="xls",
        tables=(
            Table(
                rows=(
                    ("序号", "标题", "文号"),
                    ("1", "某通知", "国税发〔2000〕1号"),
                ),
                name="Sheet1",
            ),
        ),
    )
    text = render_attachment_md(
        _record(),
        _item(),
        index=1,
        rel_path=_item()["md_path"],
        parent_rel_path=_record()["md_path"],
        extracted=extracted,
        paths={},
    )
    assert text.startswith("---\n")
    end = text.find("\n---\n", 4)
    meta = yaml.safe_load(text[4:end])
    assert meta["parent_id"] == "fgk/c5194714"
    assert meta["attachment_name"] == "全文废止的税收规范性文件目录.xls"
    assert meta["extracted"] is True
    assert meta["catalog_entries"] == 2
    assert "| 1 | 某通知 | 国税发〔2000〕1号 |" in text
    # 父文档链接是相对路径
    assert "../国家税务总局/规范性文件/2020-01-01_公告.md" in text


def test_render_unreadable_attachment_says_so():
    item = _item()
    item["extract"] = {
        "kind": "empty",
        "method": "pdf",
        "extracted": False,
        "warnings": ["PDF 没提取到文字，可能是扫描件；需 OCR 才能读"],
    }
    text = render_attachment_md(
        _record(),
        item,
        index=1,
        rel_path=item["md_path"],
        parent_rel_path="",
        extracted=None,
        paths={},
    )
    assert "未提取到可读内容" in text
    assert "需 OCR" in text


def test_xls_tables_are_exported_to_csv(tmp_path):
    from tmfkb.attachments.render import write_csv_files

    extracted = Extracted(
        kind="table",
        method="xls",
        tables=(
            Table(rows=(("序号", "标题"), ("1", "某通知")), name="Sheet1"),
            Table(rows=(("序号", "标题"), ("2", "另一通知")), name="Sheet2"),
        ),
    )
    paths = write_csv_files(tmp_path, "附件/国家税务总局/a.md", extracted)
    assert paths == ["附件/国家税务总局/a-01.csv", "附件/国家税务总局/a-02.csv"]
    text = (tmp_path / paths[1]).read_text(encoding="utf-8-sig")
    assert "另一通知" in text


def test_attachment_md_links_csv(tmp_path):
    item = _item()
    item["csv_paths"] = ["附件/国家税务总局/c5194714-01-全文废止的税收规范性文件目录.csv"]
    text = render_attachment_md(
        _record(),
        item,
        index=1,
        rel_path=item["md_path"],
        parent_rel_path="",
        extracted=None,
        paths={},
    )
    assert "## CSV 数据" in text
    assert "c5194714-01-全文废止的税收规范性文件目录.csv" in text
