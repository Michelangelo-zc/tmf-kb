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
    assert {"document", "attachment", "document_fts", "meta"} <= names
    assert schema_version(conn) == SCHEMA_VERSION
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
