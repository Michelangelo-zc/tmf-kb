"""SQLite 库结构与连接（schema v2）。

这个库不是检索库，是一本**抓取账本 + 关系图**：

  document     一行一篇：来源、URL、文号、状态、指纹、MD 路径、是否还在
  attachment   附件，一对多
  relation     文档级关系（落实依据/引用/废止/修改）
  clause_ref   条文级引用（本文第 N 条 → 他文第 M 条），双向索引的唯一来源
  change_log   每次跑出来的变更流水（新增/更新/消失/状态变化）
  run          每次跑批的摘要，用来回答「上周那轮跑了什么」

刻意**不存正文**：正文在 knowledge-base/*.md 和 data/raw/ 里，一份就够。
v1 把正文塞进 document 并建 FTS5，库涨到 155 MB；现在只留元数据，
同样 5000+ 篇不到 20 MB，也不需要 jieba 分词——本期不做检索。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .errors import TmfkbError

#: 当前 schema 版本，写在 PRAGMA user_version 里
SCHEMA_VERSION = 5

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
    list_title     TEXT,
    doc_no         TEXT,
    doc_no_norm    TEXT,
    issue_date     TEXT,
    year           TEXT,
    level          TEXT,           -- 效力层级：法律/行政法规/部门规章/规范性文件…
    level_basis    TEXT,           -- 官方标注 / 规则推定
    category       TEXT,           -- 站点自己的分类
    index_no       TEXT,
    doc_type       TEXT,           -- 文种：公告/通知/令/办法…
    status         TEXT,           -- 现行有效/已废止/部分失效/尚未生效/未知
    status_basis   TEXT,           -- 官方标注/依据废止文件推定/未发现废止文件推定
    status_as_of   TEXT,           -- 状态基准日
    effective_date TEXT,
    expire_date    TEXT,
    repealed_by    TEXT,           -- 废止它的文件 doc_key
    amended_by     TEXT,           -- JSON 数组
    changes        TEXT,           -- JSON 数组：变更沿革
    tax_types      TEXT,           -- JSON 数组
    keywords       TEXT,           -- JSON 数组
    summary        TEXT,
    article_count  INTEGER DEFAULT 0,
    orgs           TEXT,           -- JSON 数组
    body_chars     INTEGER DEFAULT 0,
    content_sha256 TEXT,
    detail_sha256  TEXT,
    raw_path       TEXT,
    detail_path    TEXT,
    md_path        TEXT,
    fetched_at     TEXT,
    detail_fetched_at TEXT,
    warnings       TEXT,           -- JSON 数组
    quality        REAL,
    review         INTEGER DEFAULT 0,
    gone           INTEGER DEFAULT 0,
    missing_count  INTEGER DEFAULT 0,
    first_seen_at  TEXT,
    last_seen_at   TEXT,
    last_changed_at TEXT,
    indexed_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_document_source ON document(source_key);
CREATE INDEX IF NOT EXISTS idx_document_year ON document(year);
CREATE INDEX IF NOT EXISTS idx_document_docno ON document(doc_no_norm);
CREATE INDEX IF NOT EXISTS idx_document_status ON document(status);

CREATE TABLE IF NOT EXISTS attachment (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_key       TEXT NOT NULL,
    name          TEXT,
    url           TEXT,
    ext           TEXT,
    local_path    TEXT,           -- data/attachments/… 原件
    md_path       TEXT,           -- knowledge-base/附件/… 提取后的 Markdown
    sha256        TEXT,
    bytes         INTEGER,
    extracted     INTEGER DEFAULT 0,
    method        TEXT,           -- pdf/docx/xlsx/xls/doc/none
    chars         INTEGER DEFAULT 0,
    pages         INTEGER DEFAULT 0,
    tables        INTEGER DEFAULT 0,
    rows          INTEGER DEFAULT 0,
    fetched_at    TEXT
);

CREATE INDEX IF NOT EXISTS idx_attachment_doc ON attachment(doc_key);

CREATE TABLE IF NOT EXISTS repeal_entry (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    from_key         TEXT NOT NULL,   -- 公告（废止清单的发布者）
    attachment_index INTEGER,
    attachment_name  TEXT,
    row_no           INTEGER,
    title            TEXT,
    doc_no           TEXT,
    scope            TEXT,
    kind             TEXT,            -- full / partial
    articles         TEXT,            -- JSON 数组：被废止的条号
    target_key       TEXT,            -- 回连到的文档，NULL = 未解析
    match_method     TEXT,            -- doc_no / title / none
    confidence       REAL
);

CREATE INDEX IF NOT EXISTS idx_repeal_from ON repeal_entry(from_key);
CREATE INDEX IF NOT EXISTS idx_repeal_target ON repeal_entry(target_key);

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
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    from_key     TEXT NOT NULL,
    from_article INTEGER,           -- 出处条文序号，NULL = 文档级引用
    to_title_raw TEXT NOT NULL,     -- 原文里写的名字，未归一化
    to_key       TEXT,              -- 解析到的目标文档，NULL = 未解析
    to_article   INTEGER,
    kind         TEXT,              -- 引用/释义/依据
    quote        TEXT,
    resolved     INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_clause_from ON clause_ref(from_key);
CREATE INDEX IF NOT EXISTS idx_clause_to ON clause_ref(to_key);

CREATE TABLE IF NOT EXISTS change_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT NOT NULL,
    run_id  INTEGER,
    doc_key TEXT,
    event   TEXT NOT NULL,          -- add/update/gone/status
    detail  TEXT
);

CREATE INDEX IF NOT EXISTS idx_change_doc ON change_log(doc_key);
CREATE INDEX IF NOT EXISTS idx_change_run ON change_log(run_id);

CREATE TABLE IF NOT EXISTS run (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    source      TEXT,
    new_count   INTEGER DEFAULT 0,
    changed     INTEGER DEFAULT 0,
    gone        INTEGER DEFAULT 0,
    failed      INTEGER DEFAULT 0,
    note        TEXT
);
"""

_DROP_ORDER = (
    # v1 遗留的 FTS5 索引（虚拟表 + 影子表），不清掉会永久占着一百多兆
    "document_fts",
    "repeal_entry",
    "attachment",
    "clause_ref",
    "relation",
    "change_log",
    "run",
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
    conn.execute("PRAGMA journal_mode = WAL")  # 边写边读，增量更新时不锁库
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
    if rebuild:
        # 旧库可能有一百多兆（v1 存了正文）。删表不会缩小文件，必须 VACUUM。
        conn.execute("VACUUM")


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
