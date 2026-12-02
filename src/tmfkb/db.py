"""SQLite 库结构与连接。

第 4 步只建三张表，够撑起「索引 + 检索」：

  document        规范文档表，一行一篇，正文原文也存（用于摘要展示）
  attachment      附件，一对多
  document_fts    FTS5 全文索引，存的是 jieba 切好的词串

开发文档 §5 里还规划了 document_source / relation / clause_alignment /
change_event 等表，那些等第 8、9 步再上——现在建了也没数据填，
反而要在改设计时反复迁移。

设计选择：document 与 document_fts 是两张独立的表（不是 external content）。
理由是我们索引的文本（分词后的 body_seg）和展示的文本（原文 body）本来就不一样，
external content 反而要额外维护触发器，得不偿失。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .errors import TmfkbError

#: 当前 schema 版本，写在 PRAGMA user_version 里
SCHEMA_VERSION = 3

_DDL = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document (
    doc_key        TEXT PRIMARY KEY,
    doc_id         TEXT NOT NULL,
    source_key     TEXT NOT NULL,
    url            TEXT NOT NULL,
    title          TEXT NOT NULL,
    doc_no         TEXT,
    doc_no_norm    TEXT,
    issue_date     TEXT,
    year           TEXT,
    category       TEXT,
    index_no       TEXT,
    effect_status  TEXT,          -- 效力状态：全文有效 / 尚未生效 / 全文失效
    doc_type       TEXT,          -- 文种：公告 / 通知 / 令 / 办法 …
    effective_date TEXT,          -- 生效日期（从正文抽）
    keywords       TEXT,          -- JSON 数组，jieba TF-IDF
    summary        TEXT,          -- 抽取式摘要
    quality        REAL,          -- 质量分 0~1
    review         INTEGER DEFAULT 0,  -- 是否进复核队列
    orgs           TEXT,          -- JSON 数组
    body           TEXT NOT NULL DEFAULT '',   -- 原文（未分词）
    body_chars     INTEGER DEFAULT 0,
    content_sha256 TEXT,
    fetched_at     TEXT,
    md_path        TEXT,
    raw_path       TEXT,
    warnings       TEXT,          -- JSON 数组
    indexed_at     TEXT NOT NULL,
    indexed_sha    TEXT NOT NULL  -- 入库时的内容指纹，用来判断要不要重建索引
);

CREATE INDEX IF NOT EXISTS idx_document_source ON document(source_key);
CREATE INDEX IF NOT EXISTS idx_document_year ON document(year);
CREATE INDEX IF NOT EXISTS idx_document_docno ON document(doc_no_norm);

CREATE TABLE IF NOT EXISTS attachment (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_key TEXT NOT NULL,
    name    TEXT,
    url     TEXT,
    ext     TEXT
);

CREATE INDEX IF NOT EXISTS idx_attachment_doc ON attachment(doc_key);

CREATE TABLE IF NOT EXISTS relation (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    from_key   TEXT NOT NULL,
    to_key     TEXT NOT NULL,
    type       TEXT NOT NULL,
    evidence   TEXT,
    confidence REAL,
    method     TEXT,
    UNIQUE(from_key, to_key, type)
);

CREATE INDEX IF NOT EXISTS idx_relation_from ON relation(from_key);
CREATE INDEX IF NOT EXISTS idx_relation_to ON relation(to_key);
CREATE INDEX IF NOT EXISTS idx_relation_type ON relation(type);

CREATE TABLE IF NOT EXISTS clause_ref (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_key    TEXT NOT NULL,
    law        TEXT NOT NULL,
    article_no INTEGER,
    evidence   TEXT
);

CREATE INDEX IF NOT EXISTS idx_clause_doc ON clause_ref(doc_key);
CREATE INDEX IF NOT EXISTS idx_clause_law ON clause_ref(law);

CREATE VIRTUAL TABLE IF NOT EXISTS document_fts USING fts5(
    doc_key UNINDEXED,
    title_seg,
    body_seg,
    tokenize = 'unicode61'
);
"""

_DROP_ORDER = (
    "document_fts",
    "attachment",
    "clause_ref",
    "relation",
    "document",
    "meta",
)


def connect(db_path: Path) -> sqlite3.Connection:
    """打开（必要时创建）数据库。调用方负责 close。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        conn = sqlite3.connect(db_path)
    except sqlite3.Error as exc:
        raise TmfkbError(f"无法打开数据库 {db_path}：{exc}") from exc

    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")  # 边写边读，以后做增量更新不锁库
    return conn


def init_schema(conn: sqlite3.Connection, *, rebuild: bool = False) -> None:
    """建表。rebuild=True 时先清空（用于结构变更后重建）。"""
    if rebuild:
        for table in _DROP_ORDER:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        conn.commit()

    try:
        conn.executescript(_DDL)
    except sqlite3.Error as exc:
        raise TmfkbError(f"建表失败：{exc}") from exc

    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def ensure_schema(conn: sqlite3.Connection) -> None:
    """打开已有库时做一次版本检查，对不上就明确报错，不要带着旧结构跑。"""
    version = schema_version(conn)
    if version == 0:
        init_schema(conn)
        return
    if version != SCHEMA_VERSION:
        raise TmfkbError(
            f"数据库结构版本是 {version}，代码期望 {SCHEMA_VERSION}。"
            "执行 tmfkb index --rebuild 重建索引。"
        )
