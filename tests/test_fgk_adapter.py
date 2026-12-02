"""总局政策法规库适配器测试。

夹具是从接口真抓的一段响应（tests/fixtures/fgk/list_p1.json，2 条）。
这个源的特点：列表接口已经带全文与附件，不需要详情页。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tmfkb.adapters.fgk import (
    blocks_from_item,
    clean_title,
    content_paragraphs,
    parse_item,
    to_item,
)

FIXTURES = Path(__file__).parent / "fixtures" / "fgk"


def load_items() -> list[dict]:
    data = json.loads((FIXTURES / "list_p1.json").read_text(encoding="utf-8"))
    return data["searchResultAll"]["searchTotal"]


# ── 条目 ────────────────────────────────────────────────────


def test_to_item_upgrades_to_https():
    """接口返回的是 http，入库前必须改 https。"""
    item = to_item(load_items()[0], page=1)
    assert item is not None
    assert item.url.startswith("https://fgk.chinatax.gov.cn/")


def test_to_item_keeps_payload_for_later():
    """payload 带着全文，后面 load_document 直接用它，不必再抓详情页。"""
    raw = load_items()[0]
    item = to_item(raw, page=1)
    assert item.payload is raw


def test_to_item_fields():
    item = to_item(load_items()[0], page=1)
    assert item.title == "财政部 税务总局关于明确非应税交易等增值税有关事项的公告"
    assert item.issue_date == "2026-08-27"


# ── 解析 ────────────────────────────────────────────────────


def test_parse_item_core_fields():
    raw = load_items()[0]
    doc = parse_item(raw, fallback_url="")

    assert doc.title.startswith("财政部 税务总局")
    assert doc.doc_no == "财政部 税务总局公告2026年第25号"
    assert doc.doc_no_norm == "财政部税务总局公告2026年第25号"
    assert doc.issue_date == "2026-08-27"
    assert doc.orgs == ("财政部", "国家税务总局")
    assert doc.category == "财税文件"
    assert doc.body_chars > 1000
    assert len(doc.attachments) == 1
    assert doc.attachments[0].ext == "pdf"
    assert doc.status is None  # 总局接口不提供效力状态


def test_parse_item_attachment_url_is_https():
    doc = parse_item(load_items()[0], fallback_url="")
    assert doc.attachments[0].url.startswith("https://fgk.chinatax.gov.cn/")


def test_parse_item_body_has_multiple_paragraphs():
    doc = parse_item(load_items()[0], fallback_url="")
    assert len(doc.body_text.splitlines()) > 10
    assert "增值税法" in doc.body_text


def test_parse_item_year_less_doc_no():
    """「……公告第1048号」这种不写年份的文号，也要认得。"""
    doc = parse_item(load_items()[1], fallback_url="")
    assert doc.doc_no.endswith("公告第1048号")
    assert doc.doc_no_norm.endswith("公告第1048号")
    assert not any("文号结构未识别" in w for w in doc.warnings)


def test_parse_item_missing_content_warns():
    doc = parse_item({"title": "空文档"}, fallback_url="")
    assert "正文为空" in doc.warnings
    assert "未找到文号" in doc.warnings


# ── 正文 ────────────────────────────────────────────────────


def test_content_paragraphs_split_on_fullwidth_indent():
    content = "\u3000\u3000第一段。\u3000\u3000第二段。 \u3000\u3000第三段。"
    assert content_paragraphs(content) == ["第一段。", "第二段。", "第三段。"]


def test_content_paragraphs_empty():
    assert content_paragraphs("") == []


def test_content_paragraphs_keeps_inner_single_space():
    content = "\u3000\u3000含 单个 空格 的段落"
    assert content_paragraphs(content) == ["含 单个 空格 的段落"]


def test_blocks_from_item_returns_paragraph_blocks():
    from tmfkb.extract.structure import KIND_PARAGRAPH

    blocks = blocks_from_item(load_items()[0])
    assert blocks
    assert all(block.kind == KIND_PARAGRAPH for block in blocks)


def test_clean_title_strips_highlight_tags():
    assert clean_title('<span class="red">增值税</span>法公告') == "增值税法公告"
