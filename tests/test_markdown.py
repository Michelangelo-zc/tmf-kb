"""Markdown 渲染测试。

关注三件事：
  · front matter 是合法 YAML，字段能直接读
  · 正文结构（段落 / 表格 / 附件）转成了正确的 Markdown
  · 文件名可读、不超长、不会撞车
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
import yaml

from tmfkb.config import load_app_config
from tmfkb.errors import TmfkbError
from tmfkb.extract.structure import Block, KIND_PARAGRAPH, KIND_TABLE
from tmfkb.render.markdown import (
    build_filename,
    render_markdown,
    render_source,
)
from tmfkb.store import RecordStore

FIXTURES = Path(__file__).parent / "fixtures" / "safe"


def make_record(**overrides) -> dict:
    record = {
        "doc_key": "safe/27781",
        "doc_id": "27781",
        "source": "safe",
        "url": "https://www.safe.gov.cn/safe/2026/0814/27781.html",
        "title": "中国人民银行 国家外汇管理局关于跨境资金集中运营的通知",
        "list_title": "同上",
        "doc_no": "银发〔2026〕163号",
        "doc_no_norm": "银发(2026)163号",
        "issue_date": "2026-08-14",
        "orgs": ["中国人民银行", "国家外汇管理局"],
        "category": "通知 资本项目管理",
        "index_no": "000014453-2026-00596",
        "body_chars": 8240,
        "attachments": [
            {
                "name": "办理确认书",
                "url": "https://www.safe.gov.cn/safe/file/x.wps",
                "ext": "wps",
            }
        ],
        "raw_path": "data/raw/safe/2026/0814/27781.html",
        "content_sha256": "a" * 64,
        "fetched_at": "2026-11-21T12:35:50+08:00",
        "warnings": [],
    }
    record.update(overrides)
    return record


def split_front_matter(text: str) -> tuple[dict, str]:
    assert text.startswith("---\n")
    end = text.index("\n---\n", 4)
    meta = yaml.safe_load(text[4:end])
    return meta, text[end + 5 :]


# ── front matter ────────────────────────────────────────────


def test_front_matter_is_valid_yaml():
    text = render_markdown(make_record(), [])
    meta, _ = split_front_matter(text)
    assert meta["doc_key"] == "safe/27781"
    assert meta["doc_no"] == "银发〔2026〕163号"
    assert meta["doc_no_norm"] == "银发(2026)163号"
    assert meta["issue_date"] == "2026-08-14"
    assert meta["year"] == "2026"
    assert meta["issuing_orgs"] == ["中国人民银行", "国家外汇管理局"]
    assert meta["source_host"] == "www.safe.gov.cn"
    assert meta["md_schema"] == 1


def test_front_matter_keeps_attachments():
    meta, _ = split_front_matter(render_markdown(make_record(), []))
    assert meta["attachments"][0]["name"] == "办理确认书"
    assert meta["attachments"][0]["ext"] == "wps"


def test_missing_fields_become_null_not_crash():
    record = make_record(doc_no=None, doc_no_norm=None, issue_date=None)
    meta, _ = split_front_matter(render_markdown(record, []))
    assert meta["doc_no"] is None
    assert meta["year"] is None


# ── 正文 ────────────────────────────────────────────────────


def test_title_is_h1():
    _, body = split_front_matter(render_markdown(make_record(), []))
    assert body.lstrip().startswith("# 中国人民银行 国家外汇管理局关于跨境资金集中运营的通知")


def test_paragraphs_are_rendered():
    blocks = [Block(kind=KIND_PARAGRAPH, text="第一段内容。")]
    _, body = split_front_matter(render_markdown(make_record(), blocks))
    assert "第一段内容。" in body


def test_table_is_rendered_as_markdown_table():
    blocks = [
        Block(
            kind=KIND_TABLE,
            rows=(("序号", "名称"), ("1", "结汇管理办法")),
        )
    ]
    _, body = split_front_matter(render_markdown(make_record(), blocks))
    assert "| 序号 | 名称 |" in body
    assert "| --- | --- |" in body
    assert "| 1 | 结汇管理办法 |" in body


def test_table_cells_escape_pipes():
    blocks = [Block(kind=KIND_TABLE, rows=(("a|b", "c"),))]
    _, body = split_front_matter(render_markdown(make_record(), blocks))
    assert "a\\|b" in body


def test_attachments_section():
    _, body = split_front_matter(render_markdown(make_record(), []))
    assert "## 附件" in body
    assert "[办理确认书](https://www.safe.gov.cn/safe/file/x.wps)" in body


def test_warnings_section_appears_only_when_needed():
    _, without = split_front_matter(render_markdown(make_record(), []))
    assert "## 抽取说明" not in without

    _, with_warn = split_front_matter(
        render_markdown(make_record(warnings=["未找到文号"]), [])
    )
    assert "## 抽取说明" in with_warn
    assert "- 未找到文号" in with_warn


def test_duplicate_title_block_is_dropped():
    """正文第一块常常就是标题，重复一次没有意义。"""
    blocks = [
        Block(kind=KIND_PARAGRAPH, text="中国人民银行 国家外汇管理局关于跨境资金集中运营的通知"),
    ]
    _, body = split_front_matter(render_markdown(make_record(), blocks))
    assert body.count("关于跨境资金集中运营的通知") == 1


# ── 文件名 ──────────────────────────────────────────────────


def test_filename_has_date_docno_title():
    name = build_filename(make_record())
    assert name == (
        "2026-08-14_银发(2026)163号_中国人民银行国家外汇管理局关于跨境资金集中运营的通知.md"
    )


def test_filename_compresses_multi_agency_docno():
    """多部委联合公告的文号有四十多字，文件名里要压成「公告(2026)第9号」。"""
    record = make_record(
        doc_no_norm=(
            "中国人民银行工业和信息化部市场监管总局金融监管总局中国证监会"
            "国家知识产权局国家网信办国家外汇局公告(2026)第9号"
        ),
        title="关于某某事项的公告",
    )
    name = build_filename(record)
    assert "公告(2026)第9号" in name
    assert len(name) < 80


def test_filename_strips_illegal_characters():
    record = make_record(title='关于/某某:事项*的"通知"')
    name = build_filename(record)
    for char in '/:*?"<>|':
        assert char not in name


def test_filename_without_docno_or_date():
    record = make_record(doc_no=None, doc_no_norm=None, issue_date=None)
    name = build_filename(record)
    assert name.startswith("日期不明_无文号_")


def test_filename_is_byte_truncated():
    record = make_record(title="很长的标题" * 100)
    name = build_filename(record)
    assert len(name.encode("utf-8")) <= 190
    assert name.endswith(".md")


def test_truncated_filenames_stay_distinct():
    """长标题截断后必须还能区分，否则两份文件会互相覆盖。"""
    long_title = "中华人民共和国农业农村部 中华人民共和国财政部 中华人民共和国海关总署 国家税务总局 国家林业和草原局关于某某事项的公告"
    first = make_record(
        doc_key="fgk/c5252167", doc_id="c5252167",
        title=long_title, doc_no="某公告第1048号", doc_no_norm="某公告第1048号",
    )
    second = make_record(
        doc_key="sh_was/t481487", doc_id="t481487",
        title=long_title, doc_no="某公告第1048号", doc_no_norm="某公告第1048号",
    )
    assert build_filename(first) != build_filename(second)


# ── 端到端 ──────────────────────────────────────────────────


def seed_project(make_project) -> tuple:
    root = make_project()
    config = load_app_config(root=root)

    raw = config.paths.raw_dir / "safe" / "2026" / "0814" / "27781.html"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text((FIXTURES / "detail_27781.html").read_text(encoding="utf-8"), encoding="utf-8")

    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    store.upsert([make_record()])
    return config, root


def test_render_source_writes_markdown_and_catalog(make_project):
    config, root = seed_project(make_project)

    stats = render_source(config, "safe", out=io.StringIO())

    assert stats.rendered == 1
    assert stats.failed == 0

    md_files = list((config.paths.md_dir / "2026").glob("*.md"))
    assert len(md_files) == 1
    text = md_files[0].read_text(encoding="utf-8")
    meta, body = split_front_matter(text)
    assert meta["doc_key"] == "safe/27781"
    assert "中国人民银行上海总部" in body  # 真实页面正文

    catalog = config.paths.md_dir / "_catalog" / "documents.csv"
    rows = catalog.read_text(encoding="utf-8-sig").splitlines()
    assert rows[0].startswith("doc_key,issue_date,year")
    assert len(rows) == 2
    assert "safe/27781" in rows[1]


def test_render_is_idempotent(make_project):
    config, _ = seed_project(make_project)
    render_source(config, "safe", out=io.StringIO())

    md = next((config.paths.md_dir / "2026").glob("*.md"))
    before = md.read_bytes()
    catalog = config.paths.md_dir / "_catalog" / "documents.csv"
    before_catalog = catalog.read_bytes()

    render_source(config, "safe", out=io.StringIO())

    assert md.read_bytes() == before
    assert catalog.read_bytes() == before_catalog


def test_render_skips_record_without_raw(make_project):
    root = make_project()
    config = load_app_config(root=root)
    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    store.upsert([make_record()])  # 没有对应的原始页面

    stats = render_source(config, "safe", out=io.StringIO())

    assert stats.rendered == 0
    assert stats.skipped == 1
    assert not list((config.paths.md_dir).glob("2026/*.md"))


def test_render_without_records_explains_what_to_do(make_project):
    root = make_project()
    config = load_app_config(root=root)

    with pytest.raises(TmfkbError, match="tmfkb crawl"):
        render_source(config, "safe", out=io.StringIO())


def test_render_limit(make_project):
    config, _ = seed_project(make_project)
    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    store.upsert([make_record(doc_key="safe/2", doc_id="2")])

    stats = render_source(config, "safe", limit=1, out=io.StringIO())
    assert stats.rendered == 1


def test_render_writes_md_path_back_to_records(make_project):
    """检索结果要能指向「去哪看原文」，所以路径得写回 JSONL。"""
    from tmfkb.store import RecordStore

    config, _ = seed_project(make_project)
    render_source(config, "safe", out=io.StringIO())

    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    record = store.load()["safe/27781"]
    assert record["md_path"].endswith(".md")
    assert record["md_path"].startswith("data/md/")


def test_cross_source_same_filename_does_not_overwrite(make_project):
    """两个源同名同日同文号 → 文件名撞车，不能互相覆盖。

    真实事故：总局和上海各挂同一份「公告(2026)第25号」，年份、日期、文号、
    标题全都一样，后渲染的把先渲染的覆盖了。verify 一口气报了 80 处不一致。
    """
    import json

    from tmfkb.config import load_app_config
    from tmfkb.render.markdown import render_source

    root = make_project()
    config = load_app_config(root=root)
    shared = {
        "issue_date": "2026-08-27",
        "doc_no": "财政部 税务总局公告2026年第25号",
        "doc_no_norm": "财政部税务总局公告2026年第25号",
        "title": "关于明确非应税交易等增值税有关事项的公告",
        "body_chars": 100,
    }
    (config.paths.records_dir).mkdir(parents=True, exist_ok=True)
    for key, doc_id in (("fgk", "c5252024"), ("safe", "27935")):
        record = {
            "doc_key": f"{key}/{doc_id}",
            "doc_id": doc_id,
            "source": key,
            "url": f"https://example.invalid/{doc_id}",
            "raw_path": f"data/raw/{key}/x.html",
            **shared,
        }
        (config.paths.records_dir / f"{key}.jsonl").write_text(
            json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        raw_dir = root / "data" / "raw" / key
        raw_dir.mkdir(parents=True, exist_ok=True)
        if key == "fgk":
            # 总局的「原始页」是 JSON（列表即全文）
            (raw_dir / "x.html").write_text(
                json.dumps({"content": "正文内容"}, ensure_ascii=False), encoding="utf-8"
            )
        else:
            (raw_dir / "x.html").write_text(
                "<html><body><p>正文内容</p></body></html>", encoding="utf-8"
            )

    for key in ("fgk", "safe"):
        render_source(config, key)

    files = sorted((root / "data" / "md" / "2026").glob("*.md"))
    assert len(files) == 2, [f.name for f in files]
    keys = set()
    for path in files:
        text = path.read_text(encoding="utf-8")
        keys.add(text.split("doc_key: ")[1].split("\n")[0].strip())
    assert keys == {"fgk/c5252024", "safe/27935"}
