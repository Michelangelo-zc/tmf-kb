"""上海税务局适配器测试。

两份夹具：WAS 接口返回的 XML（15 条）、一篇真实详情页 HTML。
详情页有两个容易漏的地方：状态在 article_head，附件藏在脚本字符串里。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tmfkb.adapters.sh_was import normalize_date, parse_detail, parse_was_xml

FIXTURES = Path(__file__).parent / "fixtures" / "sh_was"
BASE = "https://shanghai.chinatax.gov.cn"


def load_xml() -> str:
    return (FIXTURES / "list_p1.xml").read_text(encoding="utf-8")


def load_detail() -> str:
    return (FIXTURES / "detail_t481996.html").read_text(encoding="utf-8")


# ── 列表 XML ────────────────────────────────────────────────


def test_parse_xml_returns_all_records():
    items = parse_was_xml(load_xml(), base=BASE)
    assert len(items) == 15


def test_parse_xml_first_item():
    item = parse_was_xml(load_xml(), base=BASE)[0]
    assert item.title == "关于进一步优化铁路旅客运输领域全面数字化电子发票有关事项的公告"
    assert item.issue_date == "2026-11-11"
    assert item.url == BASE + "/zcfw/zcfgk/swzsgl/202611/t481996.html"


def test_parse_xml_keeps_list_metadata():
    item = parse_was_xml(load_xml(), base=BASE)[0]
    assert item.payload["wh"].startswith("国家税务总局 中国国家铁路集团")
    assert item.payload["fwdw"]
    assert item.payload["printtime"] == "2026-11-04"


def test_parse_xml_invalid():
    from tmfkb.errors import TmfkbError

    with pytest.raises(TmfkbError, match="XML"):
        parse_was_xml("不是 xml", base=BASE)


# ── 详情页 ──────────────────────────────────────────────────


def detail():
    item = parse_was_xml(load_xml(), base=BASE)[0]
    return parse_detail(load_detail(), url=item.url, item=item)


def test_detail_title_from_h1():
    assert detail().title == "关于进一步优化铁路旅客运输领域全面数字化电子发票有关事项的公告"


def test_detail_doc_no_from_head():
    assert detail().doc_no == "国家税务总局 中国国家铁路集团有限公司公告2026年第22号"


def test_detail_issue_date_prefers_page_over_list():
    """页面上的发文日期（11-04）比列表的 DOCRELTIME（11-11）更准。"""
    assert detail().issue_date == "2026-11-04"


def test_detail_orgs_split_on_single_space():
    """上海用单个空格分隔多个发文单位，不能当成一个长名字。"""
    assert detail().orgs == ("国家税务总局", "中国国家铁路集团有限公司")


def test_detail_status():
    """状态藏在 div.article_head > p 里：『状态：尚未生效』。"""
    assert detail().status == "尚未生效"


def test_detail_body():
    doc = detail()
    assert doc.body_chars > 500
    assert "电子发票" in doc.body_text
    assert len(doc.body_text.splitlines()) > 5


def test_detail_attachment_from_script():
    """附件是 JS 拼出来的：var fileName='<a href="./P0….doc">名称</a>'。"""
    doc = detail()
    assert len(doc.attachments) == 1
    attachment = doc.attachments[0]
    assert attachment.ext == "doc"
    assert attachment.name == "电子发票(铁路电子客票)样式"
    assert attachment.url.startswith(BASE + "/zcfw/zcfgk/")


def test_detail_without_item_falls_back_gracefully():
    """不传列表条目时，仍能从页面本身解析出主要字段。"""
    doc = parse_detail(load_detail(), url=BASE + "/x.html", item=None)
    assert doc.title
    assert doc.doc_no
    assert doc.status == "尚未生效"


def test_detail_minimal_html_does_not_crash():
    doc = parse_detail("<html><body></body></html>", url=BASE + "/x.html", item=None)
    assert doc.title == ""
    assert "未找到文号" in doc.warnings


# ── 日期 ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-11-04", "2026-11-04"),
        ("2026年11月4日", "2026-11-04"),
        ("2026/11/4", "2026-11-04"),
        ("", None),
        ("无日期", None),
    ],
)
def test_normalize_date(raw, expected):
    assert normalize_date(raw) == expected


# ── 分页终止：别把「偶发空页」当成到底 ──────────────────────


def _xml(page_items: int, pages: int = 378, records: int = 5668) -> str:
    recs = "".join(
        f"<REC><TITLE><![CDATA[第{i}条]]></TITLE>"
        f"<URL>/zcfw/zcfgk/zzs/202001/t{i}.html</URL>"
        f"<DOCRELTIME>2020-01-01</DOCRELTIME></REC>"
        for i in range(page_items)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><RECS>'
        f"<PAGECOUNT><![CDATA[{pages}]]></PAGECOUNT>"
        f"<RECORDCOUNT><![CDATA[{records}]]></RECORDCOUNT>"
        f"{recs}</RECS>"
    )


def test_parse_was_meta_reads_page_count():
    from tmfkb.adapters.sh_was import parse_was_meta

    meta = parse_was_meta(_xml(15))
    assert meta == {"records": 5668, "pages": 378}


def test_iter_items_skips_transient_empty_page():
    """第 2 页偶发返回 0 条，但站点说还有 3 页 → 必须继续，不能停。

    真实事故：上海抓到第 353 页时站点返回了一次空 XML，适配器当成「到底」，
    静默丢了后面 373 条（真实总数 5668，只抓到 5295）。
    """
    from tmfkb.adapters.sh_was import ShWasAdapter
    from tmfkb.config import SourceConfig

    source = SourceConfig(
        key="sh_was",
        name="上海",
        adapter="sh_was",
        enabled=True,
        base_url=BASE,
        probe_url=BASE,
        list_url=BASE + "/zcfw/zcfgk/zzs/",
        api_url=BASE + "/was5/web/search",
        params={"channelid": "123952"},
        notes="",
    )
    adapter = ShWasAdapter(source)

    calls: list[int] = []
    seen_second_page = 0

    def fake_fetch(page: int) -> str:
        nonlocal seen_second_page
        calls.append(page)
        if page == 2:
            seen_second_page += 1
            # 第一次返回空（模拟站点偶发），重试时正常返回
            return _xml(0, pages=3) if seen_second_page == 1 else _xml(15, pages=3)
        return _xml(15, pages=3)

    adapter._fetch_page = fake_fetch  # type: ignore[assignment]

    items = list(adapter.iter_items(pages=10))

    assert len(items) == 45            # 三页都拿到了，第 2 页靠重试补回
    assert calls.count(2) == 2         # 空页被重试过一次
    assert adapter.empty_pages == []   # 重试成功，不算空页
