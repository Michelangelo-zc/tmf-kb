"""把记录与原始页面导入 SQLite 索引。

流程：读 JSONL 记录 → 重新解析原始页面拿正文 → 存 document 表
→ 切词存 document_fts → 记下内容指纹。

为什么要「内容指纹」：重复跑 index 时，正文没变的文档直接跳过，
既不重写 FTS 索引，也不刷新时间戳。20 篇看不出差别，
两万篇时这就是「每次全量重建 3 分钟」和「增量几秒钟」的区别。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from .adapters import build_adapter
from .config import AppConfig
from .db import connect, ensure_schema, init_schema, set_meta
from .errors import TmfkbError
from .extract.structure import blocks_to_text
from .store import RecordStore, utc_now_iso
from .tokenize import segment_joined

#: 每写这么多条提交一次，避免一次超大事务把库锁太久
COMMIT_EVERY = 200


@dataclass
class IndexStats:
    source_key: str
    records: int = 0
    indexed: int = 0
    unchanged: int = 0
    skipped: int = 0
    failed: int = 0
    total_docs: int = 0
    elapsed_s: float = 0.0
    db_path: Path | None = None
    failures: list[tuple[str, str]] = field(default_factory=list)


def available_sources(config: AppConfig) -> list[str]:
    """哪些数据源的记录文件存在（按名字排序，保证输出稳定）。"""
    found = [
        path.stem
        for path in sorted(config.paths.records_dir.glob("*.jsonl"))
        if path.stat().st_size > 0
    ]
    return found


def index_all(
    config: AppConfig,
    *,
    sources: list[str] | None = None,
    rebuild: bool = False,
    out: TextIO | None = None,
) -> list[IndexStats]:
    """把多个数据源索引进同一个库。

    rebuild=True 会删表重建，这时**必须重新索引全部数据源**——
    表都删了，只补一个源会让其余源从库里消失。
    """
    stream = out or sys.stdout
    keys = list(sources) if sources else available_sources(config)
    if not keys:
        raise TmfkbError(
            "还没有任何记录。先跑：tmfkb crawl --source <key>"
        )

    conn = connect(config.paths.db_path)
    try:
        if rebuild:
            init_schema(conn, rebuild=True)
        else:
            ensure_schema(conn)

        stats = [
            _index_one(conn, config, key, rebuild=rebuild, out=stream, first=(i == 0))
            for i, key in enumerate(keys)
        ]

        set_meta(conn, "last_indexed_at", utc_now_iso())
        conn.commit()
    finally:
        conn.close()

    total = sum(item.indexed for item in stats)
    print(file=stream)
    print(
        f"合计：入库 {total} · 失败 {sum(item.failed for item in stats)} · "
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
    """单个数据源。rebuild 时会顺带重建其它源，否则它们会从库里消失。"""
    stats = index_all(
        config,
        sources=None if rebuild else [source_key],
        rebuild=rebuild,
        out=out,
    )
    return stats[-1]


def _index_one(
    conn: sqlite3.Connection,
    config: AppConfig,
    source_key: str,
    *,
    rebuild: bool,
    out: TextIO,
    first: bool,
) -> IndexStats:
    stream = out

    source = config.source(source_key)
    record_store = RecordStore(config.paths.records_dir / f"{source_key}.jsonl")
    records = record_store.load()
    if not records:
        raise TmfkbError(
            f"{source_key} 还没有记录。先跑：tmfkb crawl --source {source_key}"
        )

    adapter = build_adapter(source)  # 只解析，不联网
    stats = IndexStats(
        source_key=source_key, records=len(records), db_path=config.paths.db_path
    )
    started = time.monotonic()
    existing = {
        row["doc_key"]: row["indexed_sha"]
        for row in conn.execute("SELECT doc_key, indexed_sha FROM document")
    }

    print(
        f"{source.name}（{source.adapter}）· 记录 {len(records)} 条"
        f"{' · 重建' if rebuild else ''}",
        file=stream,
    )

    since_commit = 0
    for index, doc_key in enumerate(sorted(records), start=1):
        record = records[doc_key]
        raw_path = _resolve(config, record.get("raw_path"))
        if raw_path is None or not raw_path.is_file():
            stats.skipped += 1
            _progress(stream, index, len(records), f"{doc_key} 跳过（缺原始页面）")
            continue

        fingerprint = record.get("content_sha256") or ""
        if not rebuild and existing.get(doc_key) == fingerprint:
            # 正文没变，但 MD 可能刚生成过，路径要同步
            _sync_md_path(conn, doc_key, record.get("md_path"))
            stats.unchanged += 1
            _progress(stream, index, len(records), f"{doc_key} 未变化")
            continue

        try:
            html = raw_path.read_text(encoding="utf-8")
            body = blocks_to_text(adapter.body_blocks(html))
            _write_document(conn, record, body, config)
        except Exception as exc:  # noqa: BLE001 —— 单篇失败不该中断整批
            stats.failed += 1
            stats.failures.append((doc_key, f"{type(exc).__name__}: {exc}"))
            _progress(stream, index, len(records), f"{doc_key} 失败：{exc}")
            continue

        stats.indexed += 1
        since_commit += 1
        if since_commit >= COMMIT_EVERY:
            conn.commit()
            since_commit = 0
        _progress(stream, index, len(records), f"{doc_key} 已索引")

    conn.commit()
    set_meta(conn, "last_source", source_key)
    stats.total_docs = conn.execute("SELECT COUNT(*) FROM document").fetchone()[0]
    stats.elapsed_s = time.monotonic() - started

    print(file=stream)
    print(
        f"完成：入库 {stats.indexed} · 未变 {stats.unchanged} · "
        f"跳过 {stats.skipped} · 失败 {stats.failed} · "
        f"用时 {stats.elapsed_s:.1f}s",
        file=stream,
    )
    print(
        f"库中现有 {stats.total_docs} 篇 → "
        f"{_relative(stats.db_path, config.paths.root)}",
        file=stream,
    )
    for doc_key, reason in stats.failures:
        print(f"  失败明细：{doc_key} — {reason}", file=stream)

    return stats


def _sync_md_path(conn: sqlite3.Connection, doc_key: str, md_path: str | None) -> None:
    if not md_path:
        return
    conn.execute(
        "UPDATE document SET md_path = ? WHERE doc_key = ? AND md_path IS NOT ?",
        (md_path, doc_key, md_path),
    )


# ── 写入 ─────────────────────────────────────────────────────


def _write_document(
    conn: sqlite3.Connection, record: dict, body: str, config: AppConfig
) -> None:
    doc_key = record["doc_key"]
    title = record.get("title") or ""
    issue_date = record.get("issue_date")

    conn.execute(
        """
        INSERT INTO document (
            doc_key, doc_id, source_key, url, title, doc_no, doc_no_norm,
            issue_date, year, category, index_no, effect_status, doc_type,
            effective_date, keywords, summary, quality, review, orgs, body,
            body_chars, content_sha256, fetched_at, md_path, raw_path, warnings,
            indexed_at, indexed_sha
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(doc_key) DO UPDATE SET
            title = excluded.title,
            doc_no = excluded.doc_no,
            doc_no_norm = excluded.doc_no_norm,
            issue_date = excluded.issue_date,
            year = excluded.year,
            category = excluded.category,
            index_no = excluded.index_no,
            effect_status = excluded.effect_status,
            doc_type = excluded.doc_type,
            effective_date = excluded.effective_date,
            keywords = excluded.keywords,
            summary = excluded.summary,
            quality = excluded.quality,
            review = excluded.review,
            orgs = excluded.orgs,
            body = excluded.body,
            body_chars = excluded.body_chars,
            content_sha256 = excluded.content_sha256,
            fetched_at = excluded.fetched_at,
            md_path = excluded.md_path,
            raw_path = excluded.raw_path,
            warnings = excluded.warnings,
            indexed_at = excluded.indexed_at,
            indexed_sha = excluded.indexed_sha
        """,
        (
            doc_key,
            record.get("doc_id", ""),
            record.get("source", ""),
            record.get("url", ""),
            title,
            record.get("doc_no"),
            record.get("doc_no_norm"),
            issue_date,
            (issue_date or "")[:4] or None,
            record.get("category"),
            record.get("index_no"),
            record.get("status"),
            record.get("doc_type"),
            record.get("effective_date"),
            json.dumps(record.get("keywords") or [], ensure_ascii=False),
            record.get("summary") or "",
            (record.get("quality") or {}).get("score"),
            1 if record.get("review") else 0,
            json.dumps(record.get("orgs") or [], ensure_ascii=False),
            body,
            len(body),
            record.get("content_sha256"),
            record.get("fetched_at"),
            record.get("md_path"),
            record.get("raw_path"),
            json.dumps(record.get("warnings") or [], ensure_ascii=False),
            utc_now_iso(),
            record.get("content_sha256") or "",
        ),
    )

    # 附件整体替换：先删后插，避免旧附件残留
    conn.execute("DELETE FROM attachment WHERE doc_key = ?", (doc_key,))
    for item in record.get("attachments") or []:
        conn.execute(
            "INSERT INTO attachment(doc_key, name, url, ext) VALUES (?,?,?,?)",
            (doc_key, item.get("name"), item.get("url"), item.get("ext")),
        )

    # 关系与条款引用：整体替换，避免规则改动后旧边残留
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

    conn.execute("DELETE FROM clause_ref WHERE doc_key = ?", (doc_key,))
    for ref in record.get("clause_refs") or []:
        conn.execute(
            "INSERT INTO clause_ref(doc_key, law, article_no, evidence) "
            "VALUES (?,?,?,?)",
            (
                doc_key,
                ref.get("law"),
                ref.get("article_no"),
                ref.get("evidence"),
            ),
        )

    # 全文索引：分词后写入
    conn.execute("DELETE FROM document_fts WHERE doc_key = ?", (doc_key,))
    conn.execute(
        "INSERT INTO document_fts(doc_key, title_seg, body_seg) VALUES (?,?,?)",
        (doc_key, segment_joined(title), segment_joined(body)),
    )


# ── 小工具 ───────────────────────────────────────────────────


def _progress(stream: TextIO, index: int, total: int, message: str) -> None:
    """条目少时逐条打印，条目多时每 100 条打一次，避免刷屏。"""
    if total <= 50 or index % 100 == 0 or index == total:
        print(f"[{index:>4}/{total}] {message}", file=stream)


def _resolve(config: AppConfig, value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else config.paths.root / path


def _relative(path: Path | None, root: Path) -> str:
    if path is None:
        return "-"
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)
