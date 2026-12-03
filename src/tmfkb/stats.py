"""语料体检：一行看全库规模、状态分布、条文与引用解析率。

全量抓完以后，「有多少篇、多少缺文号、多少条文、引用解析率多少、
正文还没抓全的有几篇」这些问题会反复被问。与其每次手写 SQL，
不如固化成一个命令。
"""

from __future__ import annotations

import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from .config import AppConfig
from .db import connect, ensure_schema
from .errors import TmfkbError


@dataclass
class Stats:
    documents: int = 0
    attachments: int = 0
    attachments_extracted: int = 0
    attachments_md: int = 0
    attachments_bytes: int = 0
    repeal_entries: int = 0
    repeal_resolved: int = 0
    relations: int = 0
    clause_refs: int = 0
    clause_resolved: int = 0
    articles: int = 0
    docs_with_articles: int = 0
    reviews: int = 0
    details: int = 0
    missing_details: int = 0
    average_quality: float = 0.0
    by_source: dict[str, int] = field(default_factory=dict)
    by_level: dict[str, int] = field(default_factory=dict)
    by_status: dict[str, int] = field(default_factory=dict)
    by_basis: dict[str, int] = field(default_factory=dict)
    by_type: dict[str, int] = field(default_factory=dict)
    by_relation: dict[str, int] = field(default_factory=dict)
    with_doc_no: int = 0
    with_effective_date: int = 0
    with_expire_date: int = 0
    kb_files: int = 0
    kb_bytes: int = 0
    years: dict[str, int] = field(default_factory=dict)
    top_unresolved: list[tuple[str, int]] = field(default_factory=list)


def collect(config: AppConfig) -> Stats:
    if not config.paths.db_path.is_file():
        raise TmfkbError(f"账本还不存在（{config.paths.db_path}）。先跑：tmfkb index")

    conn = connect(config.paths.db_path)
    try:
        ensure_schema(conn)
        stats = Stats()
        stats.documents = _scalar(conn, "SELECT COUNT(*) FROM document")
        stats.attachments = _scalar(conn, "SELECT COUNT(*) FROM attachment")
        stats.attachments_extracted = _scalar(
            conn, "SELECT COUNT(*) FROM attachment WHERE extracted = 1"
        )
        stats.attachments_md = _scalar(
            conn, "SELECT COUNT(*) FROM attachment WHERE md_path IS NOT NULL"
        )
        stats.attachments_bytes = _scalar(
            conn, "SELECT COALESCE(SUM(bytes),0) FROM attachment"
        )
        stats.repeal_entries = _scalar(conn, "SELECT COUNT(*) FROM repeal_entry")
        stats.repeal_resolved = _scalar(
            conn, "SELECT COUNT(*) FROM repeal_entry WHERE target_key IS NOT NULL"
        )
        stats.relations = _scalar(conn, "SELECT COUNT(*) FROM relation")
        stats.clause_refs = _scalar(conn, "SELECT COUNT(*) FROM clause_ref")
        stats.clause_resolved = _scalar(conn, "SELECT COUNT(*) FROM clause_ref WHERE resolved = 1")
        stats.articles = _scalar(conn, "SELECT COALESCE(SUM(article_count),0) FROM document")
        stats.docs_with_articles = _scalar(
            conn, "SELECT COUNT(*) FROM document WHERE article_count > 0"
        )
        stats.reviews = _scalar(conn, "SELECT COUNT(*) FROM document WHERE review = 1")
        stats.details = _scalar(
            conn, "SELECT COUNT(*) FROM document WHERE detail_path IS NOT NULL"
        )
        stats.missing_details = _scalar(
            conn, "SELECT COUNT(*) FROM document WHERE detail_path IS NULL"
        )
        stats.with_doc_no = _scalar(
            conn, "SELECT COUNT(*) FROM document WHERE doc_no_norm IS NOT NULL"
        )
        stats.with_effective_date = _scalar(
            conn, "SELECT COUNT(*) FROM document WHERE effective_date IS NOT NULL"
        )
        stats.with_expire_date = _scalar(
            conn, "SELECT COUNT(*) FROM document WHERE expire_date IS NOT NULL"
        )

        average = conn.execute("SELECT AVG(quality) FROM document").fetchone()[0]
        stats.average_quality = round(float(average or 0), 3)

        stats.by_source = _group(conn, "SELECT source_key, COUNT(*) FROM document GROUP BY 1")
        stats.by_level = _group(
            conn, "SELECT COALESCE(level,'未知'), COUNT(*) FROM document GROUP BY 1"
        )
        stats.by_status = _group(
            conn, "SELECT COALESCE(status,'未知'), COUNT(*) FROM document GROUP BY 1"
        )
        stats.by_basis = _group(
            conn, "SELECT COALESCE(status_basis,'未知'), COUNT(*) FROM document GROUP BY 1"
        )
        stats.by_type = _group(
            conn, "SELECT COALESCE(doc_type,'未知'), COUNT(*) FROM document GROUP BY 1"
        )
        stats.by_relation = _group(conn, "SELECT type, COUNT(*) FROM relation GROUP BY 1")
        stats.years = _group(
            conn, "SELECT COALESCE(year,'未知'), COUNT(*) FROM document GROUP BY 1"
        )
        stats.top_unresolved = [
            (str(row[0]), int(row[1]))
            for row in conn.execute(
                "SELECT to_title_raw, COUNT(*) c FROM clause_ref "
                "WHERE resolved = 0 AND to_title_raw != '' "
                "GROUP BY 1 ORDER BY c DESC LIMIT 10"
            )
        ]
    finally:
        conn.close()

    stats.kb_files, stats.kb_bytes = _kb_size(config.paths.kb_dir)
    return stats


def _kb_size(root: Path) -> tuple[int, int]:
    if not root.is_dir():
        return 0, 0
    files = 0
    total = 0
    for path in root.rglob("*.md"):
        parts = path.relative_to(root).parts
        if "索引" in parts or "附件" in parts:
            continue  # 导航文件与附件提取件另算
        files += 1
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return files, total


def render(stats: Stats, out: TextIO) -> None:
    print(
        f"文档 {stats.documents} 篇 · 附件 {stats.attachments} 个"
        f" · 关系 {stats.relations} 条 · 条文引用 {stats.clause_refs} 条",
        file=out,
    )
    resolved_ratio = (
        stats.clause_resolved / stats.clause_refs * 100 if stats.clause_refs else 0
    )
    print(
        f"条文 {stats.articles} 条（{stats.docs_with_articles} 篇有结构）"
        f" · 引用解析率 {resolved_ratio:.1f}%",
        file=out,
    )
    print(
        f"详情页 {stats.details} 篇 · 缺详情 {stats.missing_details} 篇"
        f" · 平均质量分 {stats.average_quality:.3f} · 复核 {stats.reviews} 篇",
        file=out,
    )
    if stats.attachments:
        ratio = (
            stats.attachments_extracted / stats.attachments * 100
            if stats.attachments
            else 0
        )
        print(
            f"附件 {stats.attachments} 个 · 已提取 {stats.attachments_extracted} 个"
            f"（{ratio:.1f}%）· 已渲染 {stats.attachments_md} 篇"
            f" · 原件 {stats.attachments_bytes / 1024 / 1024:.1f} MB",
            file=out,
        )
    if stats.repeal_entries:
        ratio = (
            stats.repeal_resolved / stats.repeal_entries * 100
            if stats.repeal_entries
            else 0
        )
        print(
            f"废止清单 {stats.repeal_entries} 条 · 回连到库内文件 {stats.repeal_resolved} 条"
            f"（{ratio:.1f}%）",
            file=out,
        )
    print(
        f"知识库 {stats.kb_files} 个 md · {stats.kb_bytes / 1024 / 1024:.1f} MB",
        file=out,
    )
    print(file=out)

    print("按来源：", file=out)
    for key, count in sorted(stats.by_source.items(), key=lambda kv: -kv[1]):
        print(f"  {key:<8} {count:>6}", file=out)

    if stats.by_level:
        print("\n按效力层级：", file=out)
        for key, count in sorted(stats.by_level.items(), key=lambda kv: -kv[1]):
            print(f"  {key:<12} {count:>6}", file=out)

    if stats.by_status:
        print("\n按效力状态：", file=out)
        for key, count in sorted(stats.by_status.items(), key=lambda kv: -kv[1]):
            print(f"  {key:<12} {count:>6}", file=out)

    if stats.by_basis:
        print("\n状态依据：", file=out)
        for key, count in sorted(stats.by_basis.items(), key=lambda kv: -kv[1]):
            print(f"  {key:<20} {count:>6}", file=out)

    print("\n字段覆盖：", file=out)
    for label, value in (
        ("有归一化文号", stats.with_doc_no),
        ("有生效日期", stats.with_effective_date),
        ("有失效日期", stats.with_expire_date),
    ):
        ratio = value / stats.documents * 100 if stats.documents else 0
        print(f"  {label:<8} {value:>6}  {ratio:5.1f}%", file=out)

    if stats.by_type:
        print("\n文种分布：", file=out)
        for key, count in sorted(stats.by_type.items(), key=lambda kv: -kv[1])[:8]:
            print(f"  {key:<8} {count:>6}", file=out)

    if stats.by_relation:
        print("\n关系类型：", file=out)
        for key, count in sorted(stats.by_relation.items(), key=lambda kv: -kv[1]):
            print(f"  {key:<12} {count:>6}", file=out)

    if stats.years:
        print("\n年份分布：", file=out)
        recent = sorted(stats.years.items(), key=lambda kv: kv[0], reverse=True)[:6]
        print("  " + " · ".join(f"{year}:{count}" for year, count in recent), file=out)

    if stats.top_unresolved:
        print("\n未解析引用 Top 10（补 config/aliases.yaml 后重跑 analyze）：", file=out)
        for law, count in stats.top_unresolved:
            print(f"  {law:<24} {count:>5}", file=out)


def run_stats(config: AppConfig, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    render(collect(config), stream)
    return 0


def _scalar(conn: sqlite3.Connection, sql: str) -> int:
    return int(conn.execute(sql).fetchone()[0] or 0)


def _group(conn: sqlite3.Connection, sql: str) -> dict[str, int]:
    return {str(row[0]): int(row[1]) for row in conn.execute(sql).fetchall()}
