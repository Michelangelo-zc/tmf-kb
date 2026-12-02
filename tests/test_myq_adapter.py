"""MaoDocs 会计文库适配器：sitemap 列表、元数据框、正文容器。"""

from __future__ import annotations

from tmfkb.adapters.myq import (
    MyqSitemapAdapter,
    parse_blocks,
    parse_detail,
    parse_sitemap,
)

SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://docs.maoyanqing.com/</loc></url>
  <url><loc>https://docs.maoyanqing.com/accounting/</loc></url>
  <url><loc>https://docs.maoyanqing.com/accounting/ent/</loc></url>
  <url><loc>https://docs.maoyanqing.com/accounting/ent/am/</loc></url>
  <url><loc>https://docs.maoyanqing.com/accounting/ent/cas/00.html</loc></url>
  <url><loc>https://docs.maoyanqing.com/accounting/gov/01.html</loc></url>
  <url><loc>https://docs.maoyanqing.com/auditing/ent/00.html</loc></url>
</urlset>
"""

PAGE = """<!doctype html>
<html lang="zh-CN"><head>
  <title>企业会计准则——基本准则（2014年修正） | MaoDocs</title>
  <script type="application/ld+json">
  {"@context":"https://schema.org","@type":"Article",
   "headline":"企业会计准则——基本准则（2014年修正） | MaoDocs",
   "datePublished":"2014-07-23T00:00:00.000Z"}
  </script>
</head>
<body>
<main id="main-content" class="vp-page">
  <div class="vp-page-title"><h1>企业会计准则——基本准则（2014年修正）</h1></div>
  <div class="" vp-content>
    <div id="markdown-content">
      <div class="hint-container tip">
        <p class="hint-container-title">发文信息</p>
        <ul>
          <li>发文机关：财政部</li>
          <li>发布日期：2014-07-23</li>
          <li>生效日期：2014-07-23</li>
          <li>时效性：现行有效</li>
          <li>文号：财政部令第76号</li>
          <li>原文链接：<a href="http://example.gov.cn/x.htm">财政部</a></li>
        </ul>
      </div>
      <h2 id="第一章-总则"><a class="header-anchor" href="#第一章-总则"><span>第一章 总则</span></a></h2>
      <p>第一条 为了规范企业会计确认、计量和报告行为，制定本准则。</p>
      <p>第二条 本准则适用于在中华人民共和国境内设立的企业。</p>
    </div>
  </div>
</main>
</body></html>
"""


def test_parse_sitemap_keeps_order():
    urls = parse_sitemap(SITEMAP)
    assert urls[0] == "https://docs.maoyanqing.com/"
    assert "https://docs.maoyanqing.com/accounting/ent/cas/00.html" in urls


def test_iter_items_filters_section_and_hubs(make_project):
    from tmfkb.config import load_app_config

    root = make_project(
        sources="""\
version: 1
sources:
  - key: myq
    name: MaoDocs 会计文库
    adapter: myq_sitemap
    base_url: https://docs.maoyanqing.com
    list_url: https://docs.maoyanqing.com/sitemap.xml
    params:
      section: /accounting/
"""
    )
    config = load_app_config(root=root)
    adapter = MyqSitemapAdapter(config.source("myq"))
    adapter.get_list_text = lambda url, fetch=None: SITEMAP  # type: ignore[assignment]

    urls = [item.url for item in adapter.iter_items(pages=1)]
    assert urls == [
        "https://docs.maoyanqing.com/accounting/ent/cas/00.html",
        "https://docs.maoyanqing.com/accounting/gov/01.html",
    ]
    # 目录页（以 / 结尾）和别的栏目都不要
    assert all(url.endswith(".html") for url in urls)


def test_iter_items_respects_limit(make_project):
    from tmfkb.config import load_app_config

    root = make_project(
        sources="""\
version: 1
sources:
  - key: myq
    name: MaoDocs 会计文库
    adapter: myq_sitemap
    base_url: https://docs.maoyanqing.com
    list_url: https://docs.maoyanqing.com/sitemap.xml
    params:
      section: /accounting/
"""
    )
    config = load_app_config(root=root)
    adapter = MyqSitemapAdapter(config.source("myq"))
    adapter.get_list_text = lambda url, fetch=None: SITEMAP  # type: ignore[assignment]
    assert len(list(adapter.iter_items(pages=1, limit=1))) == 1


def test_stable_id_is_unique_across_sections():
    adapter = MyqSitemapAdapter.__new__(MyqSitemapAdapter)
    a = adapter.stable_id("https://docs.maoyanqing.com/accounting/ent/cas/00.html")
    b = adapter.stable_id("https://docs.maoyanqing.com/accounting/gov/00.html")
    assert a == "ent-cas-00"
    assert b == "gov-00"
    assert a != b


def test_parse_detail_reads_metadata_box():
    doc = parse_detail(PAGE)
    assert doc.title == "企业会计准则——基本准则（2014年修正）"
    assert doc.doc_no == "财政部令第76号"
    assert doc.issue_date == "2014-07-23"
    assert doc.effective_date == "2014-07-23"
    assert doc.status == "现行有效"
    assert doc.status_basis == "第三方标注"
    assert doc.orgs == ("财政部",)
    assert doc.body_chars > 0


def test_metadata_box_is_not_part_of_body():
    blocks = parse_blocks(PAGE)
    text = "\n".join(block.text for block in blocks)
    assert "发文机关" not in text
    assert "财政部令第76号" not in text
    assert "第一章 总则" in text
    assert "第一条" in text


def test_missing_metadata_falls_back_to_jsonld(make_project):
    html = PAGE.replace("发布日期：2014-07-23", "").replace(
        "发文机关：财政部", ""
    )
    doc = parse_detail(html)
    assert doc.issue_date == "2014-07-23"  # 来自 JSON-LD datePublished
    assert "未找到发文机关" in doc.warnings


def test_hub_page_has_no_body():
    html = PAGE.replace(
        '<h2 id="第一章-总则"><a class="header-anchor" href="#第一章-总则"><span>第一章 总则</span></a></h2>',
        "",
    ).replace("<p>第一条 为了规范企业会计确认、计量和报告行为，制定本准则。</p>", "").replace(
        "<p>第二条 本准则适用于在中华人民共和国境内设立的企业。</p>", ""
    )
    assert parse_blocks(html) == []


def test_article_segmentation_works_on_page():
    from tmfkb.extract.articles import segment

    blocks = parse_blocks(PAGE)
    doc = segment(blocks)
    assert doc.has_structure
    assert doc.article_count == 2
    assert doc.sections[0].kind == "chapter"
