"""数据库结构与连接测试。"""

from __future__ import annotations

import sqlite3

import pytest

from tmfkb.db import (
    SCHEMA_VERSION,
    connect,
    ensure_schema,
    get_meta,
    init_schema,
    schema_version,
    set_meta,
)
from tmfkb.errors import TmfkbError


def test_connect_creates_file(tmp_path):
    db_path = tmp_path / "sub" / "kb.sqlite3"
    conn = connect(db_path)
    conn.close()
    assert db_path.is_file()


def test_init_schema_creates_tables(tmp_path):
    conn = connect(tmp_path / "kb.sqlite3")
    init_schema(conn)
    names = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
        )
    }
    # v2 的账本：文档 + 附件 + 关系 + 条文引用 + 变更流水 + 跑批摘要
    assert {
        "document",
        "attachment",
        "relation",
        "clause_ref",
        "change_log",
        "run",
        "meta",
    } <= names
    # v1 的 FTS5 检索表已随分词/检索功能一起删除
    assert "document_fts" not in names
    assert SCHEMA_VERSION == 4
    assert schema_version(conn) == SCHEMA_VERSION
    conn.close()


def test_document_schema_is_v2(tmp_path):
    """document 只存元数据；正文、FTS、旧的 body 列都不应再出现。"""
    conn = connect(tmp_path / "kb.sqlite3")
    init_schema(conn)
    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(document)")
    }

    assert "body" not in columns
    assert {
        "doc_key",
        "doc_id",
        "source_key",
        "url",
        "title",
        "level",
        "status",
        "status_basis",
        "article_count",
        "content_sha256",
        "md_path",
        "gone",
        "missing_count",
    } <= columns
    conn.close()


def test_clause_ref_schema_is_v2(tmp_path):
    """条文级引用的字段要能表达「本文第 N 条 → 他文第 M 条」及解析结果。"""
    conn = connect(tmp_path / "kb.sqlite3")
    init_schema(conn)
    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(clause_ref)")
    }

    assert {
        "from_key",
        "from_article",
        "to_title_raw",
        "to_key",
        "to_article",
        "kind",
        "quote",
        "resolved",
    } <= columns
    conn.close()


def test_init_schema_is_idempotent(tmp_path):
    conn = connect(tmp_path / "kb.sqlite3")
    init_schema(conn)
    set_meta(conn, "x", "1")
    init_schema(conn)  # 再来一次不该清数据
    assert get_meta(conn, "x") == "1"
    conn.close()


def test_rebuild_drops_data(tmp_path):
    conn = connect(tmp_path / "kb.sqlite3")
    init_schema(conn)
    set_meta(conn, "x", "1")
    init_schema(conn, rebuild=True)
    assert get_meta(conn, "x") is None
    conn.close()


def test_meta_upsert(tmp_path):
    conn = connect(tmp_path / "kb.sqlite3")
    init_schema(conn)
    set_meta(conn, "k", "v1")
    set_meta(conn, "k", "v2")
    assert get_meta(conn, "k") == "v2"
    assert get_meta(conn, "missing") is None
    conn.close()


def test_ensure_schema_creates_when_empty(tmp_path):
    conn = connect(tmp_path / "kb.sqlite3")
    ensure_schema(conn)
    assert schema_version(conn) == SCHEMA_VERSION
    conn.close()


def test_ensure_schema_rejects_version_mismatch(tmp_path):
    conn = connect(tmp_path / "kb.sqlite3")
    init_schema(conn)
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    with pytest.raises(TmfkbError, match="user_version|结构版本"):
        ensure_schema(conn)
    conn.close()


def test_foreign_keys_are_on(tmp_path):
    conn = connect(tmp_path / "kb.sqlite3")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    conn.close()


def test_wal_mode_enabled(tmp_path):
    conn = connect(tmp_path / "kb.sqlite3")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    conn.close()
