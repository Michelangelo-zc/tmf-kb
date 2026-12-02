"""索引构建测试：入库、增量跳过、重建、异常处理。"""

from __future__ import annotations

import io

import pytest

from tmfkb.config import load_app_config
from tmfkb.db import connect
from tmfkb.errors import TmfkbError
from tmfkb.index import index_source


def run_index(config, **kwargs):
    return index_source(config, "safe", out=io.StringIO(), **kwargs)


def test_index_writes_documents(crawled_project):
    config = crawled_project
    stats = run_index(config)

    assert stats.indexed == 2
    assert stats.failed == 0
    assert stats.total_docs == 2

    conn = connect(config.paths.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM document").fetchone()[0] == 2
        row = conn.execute(
            "SELECT title, doc_no, year, body_chars, md_path "
            "FROM document WHERE doc_key = 'safe/27781'"
        ).fetchone()
        assert "跨境资金集中运营" in row["title"]
        assert row["doc_no"] == "银发〔2026〕163号"
        assert row["year"] == "2026"
        # 正文不入库，但字数要留作统计
        assert row["body_chars"] > 0
        # 还没跑 render，MD 路径为空
        assert row["md_path"] is None
    finally:
        conn.close()


def test_index_stores_attachments(crawled_project):
    config = crawled_project
    run_index(config)

    conn = connect(config.paths.db_path)
    try:
        rows = conn.execute(
            "SELECT name, ext FROM attachment WHERE doc_key = 'safe/27781'"
        ).fetchall()
    finally:
        conn.close()

    assert len(rows) == 2
    assert all(r["ext"] == "wps" for r in rows)


def test_index_is_incremental(crawled_project):
    config = crawled_project
    run_index(config)

    second = run_index(config)

    assert second.indexed == 0
    assert second.unchanged == 2
    assert second.total_docs == 2


def test_index_rebuild_reprocesses(crawled_project):
    config = crawled_project
    run_index(config)

    stats = run_index(config, rebuild=True)

    assert stats.indexed == 2
    assert stats.total_docs == 2


def test_index_stores_clause_refs(crawled_project):
    """条文级引用要落到 clause_ref，未解析的也要保留原文书名。"""
    from tmfkb.store import RecordStore

    config = crawled_project
    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    records = store.load()
    records["safe/27781"]["clause_refs"] = [
        {
            "from_article": 3,
            "to_title_raw": "中华人民共和国外汇管理条例",
            "to_key": "safe/27935",
            "to_article": 5,
            "kind": "引用",
            "quote": "按照《中华人民共和国外汇管理条例》第五条规定",
            "resolved": True,
        },
        {
            "from_article": 7,
            "to_title_raw": "某未登记办法",
            "to_key": None,
            "to_article": None,
            "kind": "依据",
            "quote": None,
            "resolved": False,
        },
    ]
    store.upsert(list(records.values()))

    stats = run_index(config)
    assert stats.indexed == 2

    conn = connect(config.paths.db_path)
    try:
        rows = conn.execute(
            "SELECT from_article, to_title_raw, to_key, to_article, kind, quote, resolved "
            "FROM clause_ref WHERE from_key = 'safe/27781' ORDER BY from_article"
        ).fetchall()
    finally:
        conn.close()

    assert len(rows) == 2
    assert rows[0]["from_article"] == 3
    assert rows[0]["to_title_raw"] == "中华人民共和国外汇管理条例"
    assert rows[0]["to_key"] == "safe/27935"
    assert rows[0]["to_article"] == 5
    assert rows[0]["kind"] == "引用"
    assert "第五条规定" in rows[0]["quote"]
    assert rows[0]["resolved"] == 1

    # 解析不到目标的引用同样入库，供 stats 统计「未解析 Top N」
    assert rows[1]["to_title_raw"] == "某未登记办法"
    assert rows[1]["to_key"] is None
    assert rows[1]["resolved"] == 0


def test_index_without_records_explains(make_project):
    root = make_project()
    config = load_app_config(root=root)
    with pytest.raises(TmfkbError, match="tmfkb crawl"):
        run_index(config)


def test_index_updates_changed_document(crawled_project):
    """正文变了（指纹不同）要重新入库，不能因为 doc_key 已存在就跳过。"""
    from tmfkb.store import RecordStore

    config = crawled_project
    run_index(config)

    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    records = store.load()
    records["safe/27781"]["content_sha256"] = "changed"
    store.upsert(list(records.values()))

    stats = run_index(config)
    assert stats.indexed == 1
    assert stats.unchanged == 1


def test_index_picks_up_md_path(crawled_project):
    from tmfkb.render.markdown import render_all

    config = crawled_project
    render_all(config, sources=["safe"], out=io.StringIO())
    run_index(config)

    conn = connect(config.paths.db_path)
    try:
        row = conn.execute(
            "SELECT md_path FROM document WHERE doc_key = 'safe/27781'"
        ).fetchone()
    finally:
        conn.close()

    assert row["md_path"] is not None
    # 路径相对 knowledge-base/ 存放，并真实落在交付目录里
    assert row["md_path"].endswith(".md")
    assert row["md_path"].startswith("国家外汇管理局/")
    assert (config.paths.kb_dir / row["md_path"]).is_file()


def test_index_syncs_md_path_even_when_body_unchanged(crawled_project):
    """正文没变时跳过重建，但 MD 路径变了要同步过去。"""
    from tmfkb.store import RecordStore

    config = crawled_project
    run_index(config)

    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    records = store.load()
    records["safe/27781"]["md_path"] = "国家外汇管理局/其他/新路径.md"
    store.upsert(list(records.values()))

    stats = run_index(config)
    assert stats.unchanged == 2

    conn = connect(config.paths.db_path)
    try:
        row = conn.execute(
            "SELECT md_path FROM document WHERE doc_key = 'safe/27781'"
        ).fetchone()
    finally:
        conn.close()
    assert row["md_path"] == "国家外汇管理局/其他/新路径.md"
