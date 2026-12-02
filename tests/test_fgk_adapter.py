"""总局政策法规库适配器测试。

列表夹具是从接口真抓的一段响应（tests/fixtures/fgk/list_p1.json，2 条），
详情页用内联的最小 HTML（结构照抄真实页面），两者都不联网。

v2 起这个源分两级抓：列表 JSON 只给元数据，正文会被截断；完整正文、
官方效力状态与注释都在详情页（p.arc_date > span.xg / div.arc_cont / div.zs）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tmfkb.adapters.fgk import (
    blocks_from_item,
    clean_title,
    content_paragraphs,
    detail_blocks,
    parse_detail_page,
    parse_item,
    to_item,
)

FIXTURES = Path(__file__).parent / "fixtures" / "fgk"


def load_items() -> list[dict]:
    data = json.loads((FIXTURES / "list_p1.json").read_text(encoding="utf-8"))
    return data["searchResultAll"]["searchTotal"]


#: 详情页最小 HTML：三块结构照抄总局真实页面，用来测解析而不联网。
DETAIL_HTML = """\
<!DOCTYPE html>
<html><body>
  <div class="article">
    <p class="arc_date">
      <span class="xg">部分失效</span>
      <span class="date">成文日期：2026-08-27</span>
    </p>
    <div class="zs"><p class="tl" style="display: none;">注释</p>
      <div class="zscont">根据《国家税务总局关于修改部分税收规范性文件的公告》，第二条自2026年1月1日起失效。</div>
    </div>
    <div class="arc_cont">
      <p>第一条 为了明确非应税交易等增值税有关事项，制定本公告。</p>
      <p>第二条 本公告自2026年1月1日起施行。</p>
    </div>
  </div>
</body></html>
"""


# ── 条目 ────────────────────────────────────────────────────


def test_to_item_upgrades_to_https():
    """接口返回的是 http，入库前必须改 https。"""
    item = to_item(load_items()[0], page=1)
    assert item is not None
    assert item.url.startswith("https://fgk.chinatax.gov.cn/")


def test_to_item_keeps_payload_for_later():
    """payload 带着列表里的元数据，load_document 直接用它，不必再抓列表；详情页另抓。"""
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


# ── 详情页 ──────────────────────────────────────────────────


def test_parse_detail_page_extracts_status_and_notes():
    page = parse_detail_page(DETAIL_HTML)
    assert page.status == "部分失效"
    assert page.notes == (
        "根据《国家税务总局关于修改部分税收规范性文件的公告》，"
        "第二条自2026年1月1日起失效。"
    )
    assert page.warnings == ()


def test_parse_detail_page_returns_body_blocks():
    page = parse_detail_page(DETAIL_HTML)
    texts = [block.text for block in page.body_blocks]
    assert len(texts) == 2
    assert texts[0].startswith("第一条")
    assert "自2026年1月1日起施行" in texts[1]


def test_detail_blocks_matches_parse_detail_page():
    assert detail_blocks(DETAIL_HTML) == parse_detail_page(DETAIL_HTML).body_blocks


def test_parse_detail_page_falls_back_to_article_container():
    """老页面没有 div.arc_cont 时取 div.article 兜底，但要留警告。"""
    html = (
        '<html><body><p class="arc_date"><span class="xg">全文有效</span></p>'
        "<div class=\"article\"><p>兜底正文</p></div></body></html>"
    )
    page = parse_detail_page(html)
    assert page.status == "全文有效"
    assert [block.text for block in page.body_blocks] == ["兜底正文"]
    assert any("div.article" in warning for warning in page.warnings)


def test_parse_detail_page_status_fallback_is_header_only():
    """兜底只看页头：正文里出现「全文废止」不能把本篇标成已废止。"""
    header_only = (
        '<html><body><p class="arc_date">全文废止</p>'
        '<div class="arc_cont"><p>正文</p></div></body></html>'
    )
    assert parse_detail_page(header_only).status == "全文废止"

    body_only = (
        '<html><body>'
        '<div class="arc_cont"><p>《旧办法》全文废止，现予公布。</p></div>'
        "</body></html>"
    )
    assert parse_detail_page(body_only).status is None


def test_parse_detail_page_empty_html_warns():
    page = parse_detail_page("<html><body>空白</body></html>")
    assert page.status is None
    assert page.body_blocks == []
    assert "详情页未解析出正文" in page.warnings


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
