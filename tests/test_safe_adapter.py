"""外汇局适配器的解析测试。

夹具是 2026-11 从线上抓下来的真实页面（tests/fixtures/safe/），
不是手搓的 HTML —— 真实页面才有 `<div class="condition" >` 这种
attribute 前后带空格的写法，手搓的往往太干净，测不出问题。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tmfkb.adapters.safe import (
    normalize_date,
    parse_detail,
    parse_list,
)

FIXTURES = Path(__file__).parent / "fixtures" / "safe"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ── 列表页 ───────────────────────────────────────────────────


def test_parse_list_returns_all_items():
    items = parse_list(load("list_p1.html"))
    assert len(items) == 20  # 该页固定 20 条


def test_parse_list_first_item_fields():
    first = parse_list(load("list_p1.html"))[0]
    assert first.url == "https://www.safe.gov.cn/safe/2026/0929/27935.html"
    assert first.title == "外汇领域行刑反向衔接工作指引"
    assert first.issue_date == "2026-09-29"
    assert first.page == 1


def test_parse_list_urls_are_absolute():
    for item in parse_list(load("list_p1.html")):
        assert item.url.startswith("https://www.safe.gov.cn/safe/")


def test_parse_list_every_item_has_title_and_date():
    for item in parse_list(load("list_p1.html")):
        assert item.title
        assert item.issue_date is not None, item.url


def test_parse_list_empty_page():
    assert parse_list("<html><body>没有内容</body></html>") == []


# ── 详情页 ───────────────────────────────────────────────────


def test_parse_detail_extracts_all_fields():
    doc = parse_detail(
        load("detail_27781.html"),
        url="https://www.safe.gov.cn/safe/2026/0814/27781.html",
    )
    assert doc.title == (
        "中国人民银行 国家外汇管理局关于跨国公司本外币跨境资金集中运营业务有关事宜的通知"
    )
    assert doc.doc_no == "银发〔2026〕163号"
    assert doc.doc_no_norm == "银发(2026)163号"
    assert doc.issue_date == "2026-08-14"
    assert doc.index_no == "000014453-2026-00596"
    assert doc.orgs == ("中国人民银行",)
    assert doc.body_chars > 5000
    assert doc.warnings == ()


def test_parse_detail_category_keeps_multi_value():
    """分类字段用空格分隔多个值，不能被压成一个词。"""
    doc = parse_detail(
        load("detail_27781.html"),
        url="https://www.safe.gov.cn/safe/2026/0814/27781.html",
    )
    assert doc.category == "通知 资本项目管理 各类社会公众"


def test_parse_detail_attachments():
    doc = parse_detail(
        load("detail_27781.html"),
        url="https://www.safe.gov.cn/safe/2026/0814/27781.html",
    )
    assert len(doc.attachments) == 2
    assert all(a.ext == "wps" for a in doc.attachments)
    assert all(a.url.startswith("https://www.safe.gov.cn/safe/file/") for a in doc.attachments)
    assert doc.attachments[0].name.startswith("跨国公司本外币")


def test_parse_detail_document_without_doc_no():
    """这份《指引》确实没有文号，不能瞎编一个，要留下警告。"""
    doc = parse_detail(
        load("detail_27935.html"),
        url="https://www.safe.gov.cn/safe/2026/0929/27935.html",
    )
    assert doc.doc_no is None
    assert doc.doc_no_norm is None
    assert "未找到文号" in doc.warnings


def test_parse_detail_body_is_paragraphs():
    doc = parse_detail(
        load("detail_27935.html"),
        url="https://www.safe.gov.cn/safe/2026/0929/27935.html",
    )
    lines = doc.body_text.splitlines()
    assert len(lines) > 10
    assert all(line.strip() == line for line in lines)  # 没有行首尾空白
    assert "外汇" in doc.body_text


def test_parse_detail_minimal_html_does_not_crash():
    doc = parse_detail("<html><body><p>空白页</p></body></html>", url="https://x/y.html")
    assert doc.title == ""
    assert doc.body_text == ""
    assert "未找到文号" in doc.warnings
    assert "未找到发布日期" in doc.warnings


# ── 日期归一化 ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-09-29", "2026-09-29"),
        ("2026/9/29", "2026-09-29"),
        ("2026年9月29日", "2026-09-29"),
        ("  2026-09-29  ", "2026-09-29"),
        ("", None),
        ("没有日期", None),
    ],
)
def test_normalize_date(raw, expected):
    assert normalize_date(raw) == expected
