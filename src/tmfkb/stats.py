"""语料体检：一行看全库规模、质量分布、关系密度。

全量抓完以后，「有多少篇、多少缺文号、多少进复核、关系密度多大」
这些问题会反复被问。与其每次手写 SQL，不如固化成一个命令。
"""

from __future__ import annotations

import sqlite3
import sys
from dataclasses import dataclass, field
from typing import TextIO

from .config import AppConfig
from .db import connect, ensure_schema
from .errors import TmfkbError


@dataclass
class Stats:
    documents: int = 0
    attachments: int = 0
    relations: int = 0
    clause_refs: int = 0
    reviews: int = 0
    average_quality: float = 0.0
    by_source: dict[str, int] = field(default_factory=dict)
    by_type: dict[str, int] = field(default_factory=dict)
    by_relation: dict[str, int] = field(default_factory=dict)
    with_doc_no: int = 0
    with_status: int = 0
    with_effective_date: int = 0
    years: dict[str, int] = field(default_factory=dict)


def collect(config: AppConfig) -> Stats:
    if not config.paths.db_path.is_file():
        raise TmfkbError(
            f"索引库还不存在（{config.paths.db_path}）。先跑：tmfkb index"
        )

    conn = connect(config.paths.db_path)
    try:
        ensure_schema(conn)
        stats = Stats()
        stats.documents = _scalar(conn, "SELECT COUNT(*) FROM document")
        stats.attachments = _scalar(conn, "SELECT COUNT(*) FROM attachment")
        stats.relations = _scalar(conn, "SELECT COUNT(*) FROM relation")
        stats.clause_refs = _scalar(conn, "SELECT COUNT(*) FROM clause_ref")
        stats.reviews = _scalar(conn, "SELECT COUNT(*) FROM document WHERE review = 1")
        stats.with_doc_no = _scalar(
            conn, "SELECT COUNT(*) FROM document WHERE doc_no_norm IS NOT NULL"
        )
        stats.with_status = _scalar(
            conn, "SELECT COUNT(*) FROM document WHERE effect_status IS NOT NULL"
        )
        stats.with_effective_date = _scalar(
            conn, "SELECT COUNT(*) FROM document WHERE effective_date IS NOT NULL"
        )

        average = conn.execute("SELECT AVG(quality) FROM document").fetchone()[0]
        stats.average_quality = round(float(average or 0), 3)

        stats.by_source = _group(conn, "SELECT source_key, COUNT(*) FROM document GROUP BY 1")
        stats.by_type = _group(conn, "SELECT COALESCE(doc_type,'未知'), COUNT(*) FROM document GROUP BY 1")
        stats.by_relation = _group(conn, "SELECT type, COUNT(*) FROM relation GROUP BY 1")
        stats.years = _group(conn, "SELECT COALESCE(year,'未知'), COUNT(*) FROM document GROUP BY 1")
        return stats
    finally:
        conn.close()


def render(stats: Stats, out: TextIO) -> None:
    print(f"文档 {stats.documents} 篇 · 附件 {stats.attachments} 个"
          f" · 关系 {stats.relations} 条 · 条款引用 {stats.clause_refs} 条", file=out)
    print(f"平均质量分 {stats.average_quality:.3f} · 复核队列 {stats.reviews} 篇", file=out)
    print(file=out)

    print("按来源：", file=out)
    for key, count in sorted(stats.by_source.items(), key=lambda kv: -kv[1]):
        print(f"  {key:<8} {count:>6}", file=out)

    print("\n字段覆盖：", file=out)
    for label, value in (
        ("有归一化文号", stats.with_doc_no),
        ("有效力状态", stats.with_status),
        ("有生效日期", stats.with_effective_date),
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


def run_stats(config: AppConfig, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    render(collect(config), stream)
    return 0


def _scalar(conn: sqlite3.Connection, sql: str) -> int:
    return int(conn.execute(sql).fetchone()[0] or 0)


def _group(conn: sqlite3.Connection, sql: str) -> dict[str, int]:
    return {
        str(row[0]): int(row[1])
        for row in conn.execute(sql).fetchall()
    }
