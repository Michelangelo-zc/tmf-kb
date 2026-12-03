"""把记录投影进 SQLite 账本。

这张表不是检索索引（本期不做分词、不做 RAG），它解决三个问题：

1. **下次更新跳过什么** —— 每行带 content_sha256、detail_sha256、
   last_seen_at、missing_count，增量判断只看它。
2. **跨文件查询** —— 关系边、条文引用边、状态分布，SQL 比翻 JSONL 快。
3. **审计** —— change_log 记下每次新增/更新/消失/状态变化。

库是**派生数据**：删掉重跑 `tmfkb index --rebuild` 就能从 records 与
Markdown 恢复，所以它不进 git。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from .config import AppConfig
from .db import connect, ensure_schema, init_schema, set_meta
from .errors import TmfkbError
from .store import RecordStore, utc_now_iso

COMMIT_EVERY = 200


@dataclass
class IndexStats:
    source_key: str = ""
    records: int = 0
    indexed: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    total_docs: int = 0
    elapsed_s: float = 0.0
    db_path: Path | None = None
    failures: list[tuple[str, str]] = field(default_factory=list)


def index_all(
    config: AppConfig,
    *,
    sources: list[str] | None = None,
    rebuild: bool = False,
    out: TextIO | None = None,
) -> list[IndexStats]:
    stream = out or sys.stdout
    keys = sources or _available_sources(config)
    if not keys:
        raise TmfkbError("还没有任何记录。先跑：tmfkb crawl --source <key>")

    conn = connect(config.paths.db_path)
    try:
        if rebuild:
            init_schema(conn, rebuild=True)
        else:
            ensure_schema(conn)
        stats = [
            _index_one(conn, config, key, rebuild=rebuild, out=stream)
            for key in keys
        ]
        set_meta(conn, "last_indexed_at", utc_now_iso())
        conn.commit()
    finally:
        conn.close()

    total = sum(item.indexed for item in stats)
    print(file=stream)
    print(
        f"合计：入库 {total} · 清理失效 {sum(item.removed for item in stats)} · "
        f"失败 {sum(item.failed for item in stats)} · "
        f"库中 {stats[-1].total_docs if stats else 0} 篇",
        file=stream,
    )
    return stats


def index_source(
    config: AppConfig,
    source_key: str,
    *,
    rebuild: bool = False,
    out: TextIO | None = None,
) -> IndexStats:
    if rebuild:
        # 表都删了，只补一个源会让其他源从库里消失，所以全量重建，
        # 但返回值仍然要报告调用方关心的那个源。
        results = index_all(config, rebuild=True, out=out)
        for item in results:
            if item.source_key == source_key:
                return item
        return results[-1]
    return index_all(config, sources=[source_key], out=out)[-1]


def _index_one(
    conn: sqlite3.Connection,
    config: AppConfig,
    source_key: str,
    *,
    rebuild: bool,
    out: TextIO,
) -> IndexStats:
    stream = out
    path = config.paths.records_dir / f"{source_key}.jsonl"
    records = RecordStore(path).load() if path.is_file() else {}
    if not records:
        raise TmfkbError(f"{source_key} 还没有记录。先跑：tmfkb crawl --source {source_key}")

    stats = IndexStats(
        source_key=source_key, records=len(records), db_path=config.paths.db_path
    )
    started = time.monotonic()
    source_name = config.source(source_key).name
    print(f"{source_name}（{source_key}）· 记录 {len(records)} 条", file=stream)

    existing = {
        row["doc_key"]: row["content_sha256"]
        for row in conn.execute(
            "SELECT doc_key, content_sha256 FROM document WHERE source_key = ?",
            (source_key,),
        )
    }

    since_commit = 0
    for index, doc_key in enumerate(sorted(records), start=1):
        record = records[doc_key]
        if not rebuild and existing.get(doc_key) == record.get("content_sha256"):
            conn.execute(
                "UPDATE document SET md_path = ?, last_seen_at = ? WHERE doc_key = ?",
                (record.get("md_path"), utc_now_iso(), doc_key),
            )
            stats.unchanged += 1
            continue
        try:
            _write_document(conn, record)
        except Exception as exc:  # noqa: BLE001 —— 单篇失败不该中断整批
            stats.failed += 1
            stats.failures.append((doc_key, f"{type(exc).__name__}: {exc}"))
            continue
        stats.indexed += 1
        since_commit += 1
        if since_commit >= COMMIT_EVERY:
            conn.commit()
            since_commit = 0

    stale = set(existing) - set(records)
    for doc_key in stale:
        conn.execute("DELETE FROM document WHERE doc_key = ?", (doc_key,))
        conn.execute("DELETE FROM attachment WHERE doc_key = ?", (doc_key,))
        conn.execute("DELETE FROM relation WHERE from_key = ?", (doc_key,))
        # 指向它的边也要清掉，否则库里会留下悬空引用
        conn.execute("DELETE FROM relation WHERE to_key = ?", (doc_key,))
        conn.execute("DELETE FROM clause_ref WHERE from_key = ?", (doc_key,))
        conn.execute("DELETE FROM clause_ref WHERE to_key = ?", (doc_key,))
        conn.execute("DELETE FROM repeal_entry WHERE from_key = ?", (doc_key,))
        conn.execute("DELETE FROM repeal_entry WHERE target_key = ?", (doc_key,))
        stats.removed += 1

    conn.commit()
    set_meta(conn, "last_source", source_key)
    stats.total_docs = conn.execute("SELECT COUNT(*) FROM document").fetchone()[0]
    stats.elapsed_s = time.monotonic() - started

    print(
        f"完成：入库 {stats.indexed} · 未变 {stats.unchanged} · "
        f"清理 {stats.removed} · 失败 {stats.failed} · 用时 {stats.elapsed_s:.1f}s",
        file=stream,
    )
    return stats


def _write_document(conn: sqlite3.Connection, record: dict[str, Any]) -> None:
    doc_key = record["doc_key"]
    issue_date = record.get("issue_date")
    now = utc_now_iso()

    conn.execute(
        """
        INSERT INTO document (
            doc_key, doc_id, source_key, url, title, list_title, doc_no,
            doc_no_norm, issue_date, year, level, level_basis, category,
            index_no, doc_type, status, status_basis, status_as_of,
            effective_date, expire_date, repealed_by, amended_by, changes,
            tax_types, keywords, summary, article_count, orgs, body_chars,
            content_sha256, detail_sha256, raw_path, detail_path, md_path,
            fetched_at, detail_fetched_at, warnings, quality, review, gone,
            missing_count, first_seen_at, last_seen_at, last_changed_at,
            indexed_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(doc_key) DO UPDATE SET
            title = excluded.title,
            list_title = excluded.list_title,
            doc_no = excluded.doc_no,
            doc_no_norm = excluded.doc_no_norm,
            issue_date = excluded.issue_date,
            year = excluded.year,
            level = excluded.level,
            level_basis = excluded.level_basis,
            category = excluded.category,
            doc_type = excluded.doc_type,
            status = excluded.status,
            status_basis = excluded.status_basis,
            status_as_of = excluded.status_as_of,
            effective_date = excluded.effective_date,
            expire_date = excluded.expire_date,
            repealed_by = excluded.repealed_by,
            amended_by = excluded.amended_by,
            changes = excluded.changes,
            tax_types = excluded.tax_types,
            keywords = excluded.keywords,
            summary = excluded.summary,
            article_count = excluded.article_count,
            orgs = excluded.orgs,
            body_chars = excluded.body_chars,
            content_sha256 = excluded.content_sha256,
            detail_sha256 = excluded.detail_sha256,
            detail_path = excluded.detail_path,
            md_path = excluded.md_path,
            detail_fetched_at = excluded.detail_fetched_at,
            warnings = excluded.warnings,
            quality = excluded.quality,
            review = excluded.review,
            gone = excluded.gone,
            missing_count = excluded.missing_count,
            last_seen_at = excluded.last_seen_at,
            last_changed_at = excluded.last_changed_at,
            indexed_at = excluded.indexed_at
        """,
        (
            doc_key,
            record.get("doc_id", ""),
            record.get("source", ""),
            record.get("url", ""),
            record.get("title") or "",
            record.get("list_title"),
            record.get("doc_no"),
            record.get("doc_no_norm"),
            issue_date,
            (issue_date or "")[:4] or None,
            record.get("level"),
            record.get("level_basis"),
            record.get("category"),
            record.get("index_no"),
            record.get("doc_type"),
            record.get("status"),
            record.get("status_basis"),
            record.get("status_as_of"),
            record.get("effective_date"),
            record.get("expire_date"),
            record.get("repealed_by"),
            _json(record.get("amended_by")),
            _json(record.get("changes")),
            _json(record.get("tax_types")),
            _json(record.get("keywords")),
            record.get("summary") or "",
            record.get("article_count") or 0,
            _json(record.get("orgs")),
            record.get("body_chars") or 0,
            record.get("content_sha256"),
            record.get("detail_sha256"),
            record.get("raw_path"),
            record.get("detail_path"),
            record.get("md_path"),
            record.get("fetched_at"),
            record.get("detail_fetched_at"),
            _json(record.get("warnings")),
            (record.get("quality") or {}).get("score"),
            1 if record.get("review") else 0,
            1 if record.get("gone") else 0,
            0,
            now,
            now,
            record.get("analyzed_at") or now,
            now,
        ),
    )

    conn.execute("DELETE FROM attachment WHERE doc_key = ?", (doc_key,))
    for item in record.get("attachments") or []:
        detail = item.get("extract") or {}
        conn.execute(
            "INSERT INTO attachment("
            "doc_key, name, url, ext, local_path, md_path, sha256, bytes, "
            "extracted, method, chars, pages, tables, rows, fetched_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                doc_key,
                item.get("name"),
                item.get("url"),
                item.get("ext"),
                item.get("local_path"),
                item.get("md_path"),
                item.get("sha256"),
                item.get("bytes"),
                1 if detail.get("extracted") else 0,
                detail.get("method"),
                detail.get("chars") or 0,
                detail.get("pages") or 0,
                detail.get("tables") or 0,
                detail.get("rows") or 0,
                item.get("fetched_at"),
            ),
        )

    conn.execute("DELETE FROM repeal_entry WHERE from_key = ?", (doc_key,))
    for entry in record.get("repeal_entries") or []:
        conn.execute(
            "INSERT INTO repeal_entry("
            "from_key, attachment_index, attachment_name, row_no, title, doc_no, "
            "scope, kind, articles, target_key, match_method, confidence) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                doc_key,
                entry.get("attachment_index"),
                entry.get("attachment_name"),
                entry.get("row"),
                entry.get("title"),
                entry.get("doc_no"),
                entry.get("scope"),
                entry.get("kind"),
                _json(entry.get("articles")),
                entry.get("target_key"),
                entry.get("match"),
                entry.get("confidence"),
            ),
        )

    conn.execute("DELETE FROM relation WHERE from_key = ?", (doc_key,))
    for rel in record.get("relations") or []:
        conn.execute(
            "INSERT OR IGNORE INTO relation"
            "(from_key, to_key, type, evidence, confidence, method) "
            "VALUES (?,?,?,?,?,?)",
            (
                doc_key,
                rel.get("to_key"),
                rel.get("type"),
                rel.get("evidence"),
                rel.get("confidence"),
                rel.get("method"),
            ),
        )

    conn.execute("DELETE FROM clause_ref WHERE from_key = ?", (doc_key,))
    for ref in record.get("clause_refs") or []:
        conn.execute(
            "INSERT INTO clause_ref"
            "(from_key, from_article, to_title_raw, to_key, to_article, kind, quote, resolved) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                doc_key,
                ref.get("from_article"),
                ref.get("to_title_raw") or "",
                ref.get("to_key"),
                ref.get("to_article"),
                ref.get("kind"),
                ref.get("quote"),
                1 if ref.get("resolved") else 0,
            ),
        )


def _json(value: Any) -> str:
    return json.dumps(value or [], ensure_ascii=False)


def _available_sources(config: AppConfig) -> list[str]:
    """只认 sources.yaml 里定义过的源（忽略手工拷贝留下的 `xxx 2.jsonl`）。"""
    known = {source.key for source in config.sources}
    return [
        path.stem
        for path in sorted(config.paths.records_dir.glob("*.jsonl"))
        if path.stat().st_size > 0 and path.stem in known
    ]
