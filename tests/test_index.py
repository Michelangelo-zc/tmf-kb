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


def test_index_writes_documents_and_fts(crawled_project):
    config = crawled_project
    stats = run_index(config)

    assert stats.indexed == 2
    assert stats.failed == 0
    assert stats.total_docs == 2

    conn = connect(config.paths.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM document").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM document_fts").fetchone()[0] == 2
        row = conn.execute(
            "SELECT title, doc_no, year, body FROM document WHERE doc_key = 'safe/27781'"
        ).fetchone()
        assert row["doc_no"] == "银发〔2026〕163号"
        assert row["year"] == "2026"
        assert "跨境资金集中运营" in row["body"]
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


def test_index_skips_missing_raw(crawled_project):
    config = crawled_project
    raw = config.paths.raw_dir / "safe" / "2026" / "0929" / "27935.html"
    raw.unlink()

    stats = run_index(config)

    assert stats.skipped == 1
    assert stats.indexed == 1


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
    from tmfkb.render.markdown import render_source

    config = crawled_project
    render_source(config, "safe", out=io.StringIO())
    run_index(config)

    conn = connect(config.paths.db_path)
    try:
        row = conn.execute(
            "SELECT md_path FROM document WHERE doc_key = 'safe/27781'"
        ).fetchone()
    finally:
        conn.close()

    assert row["md_path"] is not None
    assert row["md_path"].endswith(".md")


def test_index_syncs_md_path_even_when_body_unchanged(crawled_project):
    """正文没变时跳过重建，但 MD 路径变了要同步过去。"""
    from tmfkb.store import RecordStore

    config = crawled_project
    run_index(config)

    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    records = store.load()
    records["safe/27781"]["md_path"] = "data/md/2026/新路径.md"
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
    assert row["md_path"] == "data/md/2026/新路径.md"
