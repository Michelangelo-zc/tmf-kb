"""离线分析：把记录从「页面抽到的字段」升级成「结构化知识」。

这一步可反复重跑：规则改了、关系漏了，`tmfkb analyze` 重算即可，
不用重新抓任何页面。所以它放在 crawl 之后、render 之前，单独一步。

做四件事：

1. 规则抽取    关键词、摘要、文种、生效日期、依据、废止/修改
2. 关系        依据 → implements，引用 → references，废止 → repeals
3. 条款引用    显式「《X》第 N 条」，攒出对齐锚点
4. 质量分      字段完整度、正则命中率、列表一致性、正文长度
               低于 0.7 进复核队列 —— 机器不确定的，交给人

质量分公式来自开发文档 §8.4：
    0.4 × 字段完整度 + 0.3 × 正则命中率 + 0.2 × 列表页一致性 + 0.1 × 正文长度
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, TextIO

from .adapters import build_adapter
from .config import AppConfig
from .errors import TmfkbError
from .extract.fields import ExtractedFields, extract_fields
from .extract.structure import blocks_to_text
from .extract.text import collapse
from .relations import (
    build_index,
    build_relations,
    build_same_doc_edges,
    extract_clause_refs,
    normalize_name,
)
from .store import RecordStore, atomic_write_text, utc_now_iso

#: 低于这个分数进复核队列
QUALITY_THRESHOLD = 0.7

#: 正文短于这个字数认为「大概率是附件页」，标记复核
SHORT_BODY_CHARS = 300


@dataclass(frozen=True)
class Quality:
    score: float
    completeness: float
    regex_hit: float
    list_consistency: float
    length_score: float
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": round(self.score, 3),
            "parts": {
                "completeness": round(self.completeness, 3),
                "regex_hit": round(self.regex_hit, 3),
                "list_consistency": round(self.list_consistency, 3),
                "length_score": round(self.length_score, 3),
            },
            "reasons": list(self.reasons),
        }


@dataclass
class AnalyzeStats:
    records: int = 0
    analyzed: int = 0
    failed: int = 0
    relations: int = 0
    clause_refs: int = 0
    reviews: int = 0
    average_score: float = 0.0
    elapsed_s: float = 0.0
    failures: list[tuple[str, str]] = field(default_factory=list)


def analyze_all(
    config: AppConfig,
    *,
    sources: list[str] | None = None,
    out: TextIO | None = None,
) -> AnalyzeStats:
    """对指定数据源（默认全部）做规则抽取与关系构建。"""
    stream = out or sys.stdout
    started = time.monotonic()

    keys = sources or _available_sources(config)
    if not keys:
        raise TmfkbError("还没有任何记录。先跑：tmfkb crawl --source <key>")

    stores = {key: RecordStore(config.paths.records_dir / f"{key}.jsonl") for key in keys}
    all_records: dict[str, dict] = {}
    for store in stores.values():
        all_records.update(store.load())

    if not all_records:
        raise TmfkbError("记录文件都是空的，先抓取再分析。")

    # 关系解析需要全库视角：先建「标题 → doc_key」索引
    index = build_index(all_records.values())
    same_doc_edges = build_same_doc_edges(all_records.values())

    stats = AnalyzeStats(records=len(all_records))
    reviews: list[dict[str, Any]] = []
    scores: list[float] = []

    for key in keys:
        source = config.source(key)
        adapter = build_adapter(source)
        records = stores[key].load()
        print(f"{source.name}（{source.adapter}）· 记录 {len(records)} 条", file=stream)

        for doc_key in sorted(records):
            record = records[doc_key]
            try:
                body = _body_text(config, adapter, record)
                fields = extract_fields(
                    body,
                    title=record.get("title") or "",
                    doc_no=record.get("doc_no"),
                )
                relations, unresolved = build_relations(
                    doc_key=doc_key,
                    title=record.get("title") or "",
                    citations=fields.citations,
                    basis=fields.basis,
                    changes=fields.changes,
                    index=index,
                )
                relations.extend(same_doc_edges.get(doc_key, []))
                relations.sort(key=lambda item: (item["type"], item["to_key"]))
                clause_refs = extract_clause_refs(body)
                quality = evaluate_quality(record, fields, len(body))
            except Exception as exc:  # noqa: BLE001 —— 单篇失败不中断整批
                stats.failed += 1
                stats.failures.append((doc_key, f"{type(exc).__name__}: {exc}"))
                print(f"  [{doc_key}] 失败：{exc}", file=stream)
                continue

            record.update(
                {
                    # 正文按「当前解析器」重算：抓取时的 body_chars 是旧规则的产物，
                    # 解析器修好之后不刷新，统计里会一直显示「正文 0 字」。
                    "body_chars": len(body),
                    "doc_type": fields.doc_type,
                    "keywords": fields.keywords,
                    "summary": fields.summary,
                    "effective_date": fields.effective_date,
                    "basis": [b.__dict__ for b in fields.basis],
                    "citations": fields.citations,
                    "changes": [c.__dict__ for c in fields.changes],
                    "relations": relations,
                    "unresolved_refs": unresolved,
                    "clause_refs": clause_refs,
                    "quality": quality.to_dict(),
                    "review": quality.score < QUALITY_THRESHOLD,
                    "analyzed_at": utc_now_iso(),
                }
            )

            stats.analyzed += 1
            stats.relations += len(relations)
            stats.clause_refs += len(clause_refs)
            scores.append(quality.score)

            if quality.score < QUALITY_THRESHOLD:
                reviews.append(_review_row(record, quality))

        stores[key].upsert(records.values())
        stats.reviews = len(reviews)

    # 队列按「全部源」重建：只分析一个源时不能把别的源的行冲掉
    _write_reviews(config, collect_reviews(config))

    stats.average_score = sum(scores) / len(scores) if scores else 0.0
    stats.elapsed_s = time.monotonic() - started

    print(file=stream)
    print(
        f"完成：分析 {stats.analyzed} · 关系 {stats.relations} · "
        f"条款引用 {stats.clause_refs} · 复核 {stats.reviews} · "
        f"平均分 {stats.average_score:.2f} · 用时 {stats.elapsed_s:.1f}s",
        file=stream,
    )
    print(
        f"复核队列：{_relative(config.paths.reviews_dir / 'queue.jsonl', config.paths.root)}",
        file=stream,
    )
    for doc_key, reason in stats.failures:
        print(f"  失败明细：{doc_key} — {reason}", file=stream)

    return stats


# ── 质量分 ───────────────────────────────────────────────────


def evaluate_quality(
    record: dict[str, Any], fields: ExtractedFields, body_chars: int
) -> Quality:
    """四项加权，缺什么就扣什么，并把扣分原因写下来。"""
    present = [
        bool(record.get("title")),
        bool(record.get("doc_no_norm")),
        bool(record.get("issue_date")),
        bool(record.get("orgs")),
        body_chars > 0,
    ]
    completeness = sum(present) / len(present)

    regex_checks = [
        bool(record.get("doc_no_norm")),
        bool(fields.effective_date),
        bool(fields.basis),
        bool(fields.citations),
    ]
    regex_hit = sum(regex_checks) / len(regex_checks)

    list_consistency = _title_consistency(
        record.get("list_title"), record.get("title")
    )
    length_score = min(1.0, body_chars / 2000)

    score = (
        0.4 * completeness
        + 0.3 * regex_hit
        + 0.2 * list_consistency
        + 0.1 * length_score
    )

    reasons: list[str] = []
    for label, value in (
        ("标题", record.get("title")),
        ("文号", record.get("doc_no_norm")),
        ("发文日期", record.get("issue_date")),
        ("发文单位", record.get("orgs")),
    ):
        if not value:
            reasons.append(f"缺少{label}")
    if body_chars == 0:
        reasons.append("正文为空")
    elif body_chars < SHORT_BODY_CHARS:
        reasons.append(f"正文过短（{body_chars} 字，可能是附件页）")
    if list_consistency < 0.7:
        reasons.append("列表标题与详情标题不一致")

    return Quality(
        score=score,
        completeness=completeness,
        regex_hit=regex_hit,
        list_consistency=list_consistency,
        length_score=length_score,
        reasons=tuple(reasons),
    )


def _title_consistency(list_title: str | None, title: str | None) -> float:
    """列表页标题与详情页标题的一致性。两者都来自同一站点，正常应完全相同。"""
    if not list_title or not title:
        return 0.5  # 缺一边，不奖不罚
    left = normalize_name(list_title)
    right = normalize_name(title)
    if left == right:
        return 1.0
    if left in right or right in left:
        return 0.7
    return 0.0


# ── 辅助 ─────────────────────────────────────────────────────


def _body_text(config: AppConfig, adapter, record: dict[str, Any]) -> str:
    raw_path = _resolve(config, record.get("raw_path"))
    if raw_path is None or not raw_path.is_file():
        raise TmfkbError("原始页面缺失，无法分析")
    raw = raw_path.read_text(encoding="utf-8")
    return blocks_to_text(adapter.body_blocks(raw))


def _review_row(record: dict[str, Any], quality: Quality) -> dict[str, Any]:
    return {
        "doc_key": record.get("doc_key"),
        "source": record.get("source"),
        "title": record.get("title"),
        "doc_no": record.get("doc_no"),
        "issue_date": record.get("issue_date"),
        "score": round(quality.score, 3),
        "reasons": list(quality.reasons),
    }


def collect_reviews(config: AppConfig) -> list[dict[str, Any]]:
    """从所有源的记录里汇总复核行（按分数升序，最差的排最前）。

    不能只写本次分析的那些 —— `analyze --source safe` 会把 fgk 的 447 行
    整个冲掉，等于每跑一个源就丢一批待办。
    """
    rows: list[dict[str, Any]] = []
    for path in sorted(config.paths.records_dir.glob("*.jsonl")):
        if path.stat().st_size == 0:
            continue
        for record in RecordStore(path).load().values():
            if not record.get("review"):
                continue
            quality = record.get("quality") or {}
            rows.append(
                {
                    "doc_key": record.get("doc_key"),
                    "source": record.get("source"),
                    "title": record.get("title"),
                    "doc_no": record.get("doc_no"),
                    "issue_date": record.get("issue_date"),
                    "score": round(float(quality.get("score") or 0.0), 3),
                    "reasons": list(quality.get("reasons") or []),
                }
            )
    return rows


def _write_reviews(config: AppConfig, rows: list[dict[str, Any]]) -> None:
    path = config.paths.reviews_dir / "queue.jsonl"
    lines = [
        json.dumps(row, ensure_ascii=False, sort_keys=True)
        for row in sorted(rows, key=lambda item: item["score"])
    ]
    atomic_write_text(path, "\n".join(lines) + ("\n" if lines else ""))


def _available_sources(config: AppConfig) -> list[str]:
    return [
        path.stem
        for path in sorted(config.paths.records_dir.glob("*.jsonl"))
        if path.stat().st_size > 0
    ]


def _resolve(config: AppConfig, value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else config.paths.root / path


def _relative(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)
