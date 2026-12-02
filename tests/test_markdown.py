"""Markdown 渲染：头字段、条文锚点、双向链接。"""

from __future__ import annotations

import io

import yaml

from tmfkb.extract.structure import KIND_PARAGRAPH, Block
from tmfkb.render.markdown import (
    MD_SCHEMA,
    build_filename,
    relative_md_path,
    render_all,
    render_markdown,
)


def para(text: str) -> Block:
    return Block(kind=KIND_PARAGRAPH, text=text)


def record(**overrides):
    base = {
        "doc_key": "fgk/c1",
        "doc_id": "c1",
        "source": "fgk",
        "url": "https://fgk.chinatax.gov.cn/example.html",
        "title": "中华人民共和国增值税法",
        "doc_no": None,
        "doc_no_norm": None,
        "issue_date": "2024-12-25",
        "orgs": ["国家税务总局"],
        "level": "法律",
        "level_basis": "官方标注",
        "doc_type": "法律",
        "status": "现行有效",
        "status_basis": "官方标注",
        "status_as_of": "2026-12-02",
        "effective_date": "2026-01-01",
        "expire_date": None,
        "tax_types": ["增值税"],
        "summary": "为了健全增值税制度……",
        "article_count": 2,
        "attachments": [],
        "changes": [],
        "warnings": [],
        "quality": {"score": 0.95, "reasons": []},
        "review": False,
        "content_sha256": "abc",
        "fetched_at": "2026-12-02T10:00:00+08:00",
        "body_chars": 200,
    }
    base.update(overrides)
    return base


def front_matter(text: str) -> dict:
    assert text.startswith("---\n")
    end = text.find("\n---\n", 4)
    assert end > 0
    return yaml.safe_load(text[4:end])


def test_front_matter_schema_v2():
    meta = front_matter(
        render_markdown(
            record(), [para("第一条 甲。"), para("第二条 乙。")],
            rel_path="国家税务总局/法律/2024-12-25_中华人民共和国增值税法.md",
            paths={},
        )
    )
    assert meta["md_schema"] == MD_SCHEMA
    assert meta["id"] == "fgk/c1"
    assert meta["status"] == "现行有效"
    assert meta["status_basis"] == "官方标注"
    assert meta["status_as_of"] == "2026-12-02"
    assert meta["level"] == "法律"
    assert meta["source"] == "国家税务总局"
    assert meta["md_path"].startswith("国家税务总局/法律/")
    for key in ("cites", "cited_by", "changes", "attachments", "tax_types"):
        assert key in meta


def test_article_headings_and_anchors():
    text = render_markdown(
        record(),
        [para("第一章 总则"), para("第一条 甲。"), para("第二条 乙。")],
        rel_path="国家税务总局/法律/a.md",
        paths={},
    )
    assert '<a id="ch-1"></a>' in text
    assert "## 第一章 总则" in text
    assert '<a id="art-1"></a>' in text
    assert "#### 第一条" in text
    assert "#### 第二条" in text


def test_cite_renders_relative_link_and_section():
    cites = [
        {
            "to": "fgk/c2",
            "to_title": "中华人民共和国税收征收管理法",
            "article": 22,
            "from_article": 1,
            "kind": "引用",
            "quote": "《税收征收管理法》第二十二条……",
            "resolved": True,
        }
    ]
    paths = {
        "fgk/c1": "国家税务总局/法律/增值税法.md",
        "fgk/c2": "国家税务总局/法律/税收征收管理法.md",
    }
    text = render_markdown(
        record(),
        [para("第一条 依照《税收征收管理法》第二十二条执行。"), para("第二条 乙。")],
        rel_path=paths["fgk/c1"],
        paths=paths,
        cites=cites,
    )
    assert "](税收征收管理法.md#art-22)" in text
    assert "## 本文引用条文" in text
    assert "《中华人民共和国税收征收管理法》第二十二条" in text


def test_cited_by_renders_back_link():
    cited_by = [
        {
            "from": "fgk/c9",
            "from_title": "增值税法实施条例",
            "from_article": 3,
            "article": 22,
            "kind": "释义",
            "quote": "本条例第三条所称……",
        }
    ]
    paths = {
        "fgk/c1": "国家税务总局/法律/增值税法.md",
        "fgk/c9": "国家税务总局/行政法规/增值税法实施条例.md",
    }
    text = render_markdown(
        record(), [para("第一条 甲。"), para("第二十二条 乙。")],
        rel_path=paths["fgk/c1"], paths=paths, cited_by=cited_by,
    )
    assert "## 被其他文件引用" in text
    assert "](../行政法规/增值税法实施条例.md#art-3)" in text


def test_status_line_shows_basis_and_baseline():
    text = render_markdown(record(), [para("第一条 甲。")], rel_path="a/b.md", paths={})
    assert "**状态**：现行有效" in text
    assert "官方标注" in text
    assert "2026-12-02" in text


def test_changes_section():
    text = render_markdown(
        record(
            changes=[
                {
                    "date": "2026-01-01",
                    "event": "废止",
                    "by": "fgk/c5",
                    "by_title": "关于废止某办法的决定",
                }
            ],
            notes="全文废止。参见：《…决定》。",
        ),
        [para("第一条 甲。")],
        rel_path="a/b.md",
        paths={},
    )
    assert "## 变更沿革" in text
    assert "关于废止某办法的决定" in text
    assert "官方注释" in text


def test_filename_uses_date_and_title():
    name = build_filename(record())
    assert name == "2024-12-25_中华人民共和国增值税法.md"


def test_filename_strips_illegal_chars():
    name = build_filename(record(title='关于/转发:某"文件"的通知?', issue_date="2020-01-02"))
    assert "/" not in name and ":" not in name and '"' not in name
    assert name.startswith("2020-01-02_")


def test_filename_truncates_by_bytes_with_doc_id():
    name = build_filename(record(title="很长的标题" * 60, doc_id="c123"))
    stem = name[:-3]
    assert len(stem.encode("utf-8")) <= 180
    assert "c123" in stem


def test_relative_path_groups_by_site_and_level():
    path = relative_md_path(record())
    assert path == "国家税务总局/法律/2024-12-25_中华人民共和国增值税法.md"


def test_relative_path_falls_back_for_unknown_source():
    path = relative_md_path(record(source="mystery", level="规范性文件"))
    assert path.startswith("mystery/规范性文件/")


def test_render_all_is_idempotent(crawled_project):
    from tmfkb.analyze import analyze_all

    config = crawled_project
    analyze_all(config, sources=["safe"], out=io.StringIO())

    first = render_all(config, sources=["safe"], out=io.StringIO())
    second = render_all(config, sources=["safe"], out=io.StringIO())

    assert first.rendered == 2
    assert second.rendered == 0
    assert second.unchanged == 2
    assert (config.paths.kb_dir / "国家外汇管理局/规范性文件").is_dir()
