"""离线分析：把记录从「页面抽到的字段」升级成「结构化知识」。

这一步可反复重跑：规则改了、引用漏了，`tmfkb analyze` 重算即可，
不用重新抓任何页面。所以它放在 crawl 之后、render 之前，单独一步。

做五件事：

1. 字段抽取    文种、生效日期、依据、废止/修改、摘要
2. 条文切分    编/章/节 + 第 N 条，给每条一个稳定锚点
3. 关系构建    依据 → implements，引用 → references，废止/修改 → repeals/amends
4. 条文引用    「《X》第 N 条」→ 解析成 doc_key + 条号，双向索引的唯一来源
5. 状态推导    官方状态优先，没有就用库里的废止/修改文件推，并写清依据

质量分沿用开发文档 §8.4 的公式：
    0.4 × 字段完整度 + 0.3 × 正则命中率 + 0.2 × 列表页一致性 + 0.1 × 正文长度
低于 0.7 进复核队列 —— 机器不确定的，交给人。

顺序有依赖：条文数要先算出来，解析「第 99 条」时才能校验它有没有越界；
所以引用解析放在第二轮，而解析索引在两轮之间重建一次。
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from .adapters import build_adapter
from .attachments.catalog import build_lookup, match_entries, parse_catalog
from .attachments.fetch import AttachmentStore, load_extracted
from .config import AppConfig
from .errors import TmfkbError
from .extract.articles import KIND_ARTICLE, ArticleDoc, segment
from .extract.fields import ExtractedFields, extract_fields
from .extract.levels import level_of
from .extract.refs import (
    detect_local_aliases,
    extract_refs,
    prepare_name_set,
    resolve_refs,
)
from .extract.structure import blocks_to_text
from .extract.text import collapse
from .extract.taxonomy import tax_types as derive_tax_types
from .relations import (
    AMENDS,
    SAME_DOC,
    build_index,
    build_relations,
    build_same_doc_edges,
    normalize_name,
)
from .status import (
    BASIS_OFFICIAL,
    IncomingRef,
    derive as derive_status,
)
from .store import RecordStore, atomic_write_text, utc_now_iso

#: 低于这个分数进复核队列
QUALITY_THRESHOLD = 0.7

#: 正文短于这个字数认为「大概率是附件页」，标记复核
SHORT_BODY_CHARS = 300

#: 句末标点。正文以这些结尾才算「说完了一句话」
_SENTENCE_END = "。！？；.”」』）)】]"


@dataclass(frozen=True)
class Quality:
    """质量分：元数据够不够、正文够不够、列表与详情标题一致不一致。

    v1 的公式里「生效日期/依据/引用」占 30%，但大量通知本来就没有这些，
    结果 85% 的文件被塞进复核队列，等于没有队列。v2 改成只惩罚真正
    说明抽取出问题的信号：正文空、标题缺失、元数据大面积缺失。
    """

    score: float
    metadata: float
    body: float
    consistency: float
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": round(self.score, 3),
            "parts": {
                "metadata": round(self.metadata, 3),
                "body": round(self.body, 3),
                "consistency": round(self.consistency, 3),
            },
            "reasons": list(self.reasons),
        }


@dataclass
class AnalyzeStats:
    records: int = 0
    analyzed: int = 0
    failed: int = 0
    relations: int = 0
    repeal_entries: int = 0
    repeal_resolved: int = 0
    clause_refs: int = 0
    clause_refs_resolved: int = 0
    articles: int = 0
    docs_with_articles: int = 0
    reviews: int = 0
    average_score: float = 0.0
    status_counts: dict[str, int] = field(default_factory=dict)
    elapsed_s: float = 0.0
    failures: list[tuple[str, str]] = field(default_factory=list)


def analyze_all(
    config: AppConfig,
    *,
    sources: list[str] | None = None,
    out: TextIO | None = None,
) -> AnalyzeStats:
    """对指定数据源（默认全部）做规则抽取、关系与条文索引。"""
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

    stats = AnalyzeStats(records=len(all_records))
    scores: list[float] = []
    today = utc_now_iso()[:10]

    # ── 第一轮：字段、条文、文档级关系 ──────────────────────
    index = build_index(all_records.values(), aliases=config.aliases.map)
    known_names = prepare_name_set(_known_names(index, config), config.aliases.ignore)
    same_doc_edges = build_same_doc_edges(all_records.values())
    # 附件里的废止清单：先按文号/标题建两张查询表，后面逐条回连
    attachments = AttachmentStore(config.paths.attachments_dir)
    by_doc_no, by_title, doc_no_of = build_lookup(all_records.values())
    pending_refs: dict[str, list[dict[str, Any]]] = {}

    for key in keys:
        source = config.source(key)
        adapter = build_adapter(source)
        records = stores[key].load()
        print(f"{source.name}（{source.adapter}）· 记录 {len(records)} 条", file=stream)

        for position, doc_key in enumerate(sorted(records), start=1):
            if position % 200 == 0:
                print(f"  … {position}/{len(records)}", file=stream, flush=True)
            record = records[doc_key]
            try:
                blocks = _body_blocks(config, adapter, record)
                text = blocks_to_text(blocks)
                fields = extract_fields(
                    text,
                    title=record.get("title") or "",
                    doc_no=record.get("doc_no"),
                )
                artdoc = segment(blocks)
                candidates = _collect_refs(artdoc, config, known_names, text)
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
                level, level_basis = level_of(
                    source_key=key,
                    label=record.get("category"),
                    title=record.get("title") or "",
                    doc_no=record.get("doc_no"),
                    doc_type=fields.doc_type,
                )
                quality = evaluate_quality(record, fields, len(text))
                repeal_entries, repeal_catalogs = _repeal_entries(
                    attachments,
                    record,
                    root=config.paths.root,
                    by_doc_no=by_doc_no,
                    by_title=by_title,
                    doc_no_of=doc_no_of,
                    titles=index.titles,
                )
            except Exception as exc:  # noqa: BLE001 —— 单篇失败不中断整批
                stats.failed += 1
                stats.failures.append((doc_key, f"{type(exc).__name__}: {exc}"))
                print(f"  [{doc_key}] 失败：{exc}", file=stream)
                continue

            record.update(
                {
                    "body_chars": len(text),
                    "doc_type": fields.doc_type,
                    "summary": fields.summary,
                    # 页面元数据明确写了生效日期就用它；没有才用正文正则抽的。
                    # 正文里常出现「自2000年7月1日起施行」这种历史沿革句，
                    # 拿它覆盖元数据会把一部 2024 年修正的法写成 2000 年生效。
                    "effective_date": record.get("effective_date")
                    or fields.effective_date,
                    "level": level,
                    "level_basis": level_basis,
                    "tax_types": derive_tax_types(record.get("title") or "", text),
                    "basis": [basis.__dict__ for basis in fields.basis],
                    "citations": fields.citations,
                    "changes": [change.__dict__ for change in fields.changes],
                    "relations": relations,
                    "unresolved_refs": unresolved,
                    "article_count": artdoc.article_count if artdoc.has_structure else 0,
                    "repeal_entries": repeal_entries,
                    "repeal_catalogs": repeal_catalogs,
                    "quality": quality.to_dict(),
                    "review": quality.score < QUALITY_THRESHOLD,
                    "analyzed_at": utc_now_iso(),
                }
            )
            pending_refs[doc_key] = candidates

            stats.analyzed += 1
            stats.relations += len(relations)
            stats.repeal_entries += len(repeal_entries)
            stats.repeal_resolved += sum(1 for entry in repeal_entries if entry.get("target_key"))
            stats.articles += artdoc.article_count
            if artdoc.has_structure:
                stats.docs_with_articles += 1

        stores[key].upsert(records.values())
        all_records.update(records)

    # ── 中间：解析索引要把条文数带上，才能校验条号越界 ──────
    index = build_index(all_records.values(), aliases=config.aliases.map)
    incoming = _build_incoming(all_records)

    # ── 第二轮：条文引用解析 + 状态推导 ────────────────────
    for key in keys:
        records = stores[key].load()
        for doc_key in sorted(records):
            record = records[doc_key]
            candidates = pending_refs.get(doc_key)
            if candidates is None:
                continue

            refs = resolve_refs(
                candidates,
                from_key=doc_key,
                from_article=None,
                index=index,
                ignore=config.aliases.ignore,
            )
            record["clause_refs"] = refs

            status = derive_status(
                official=record.get("status_official"),
                effective_date=record.get("effective_date"),
                incoming=incoming.get(doc_key, []),
                today=today,
                title=record.get("title"),
                issue_date=record.get("issue_date"),
                notes=record.get("notes"),
                official_basis=record.get("status_official_basis")
                or BASIS_OFFICIAL,
            )
            # 状态没变就沿用上一次的基准日：否则每周跑一次 update，
            # 5,000 多个文件的 front matter 全都会因为日期变化而进 diff，
            # 真正的变更反而被淹掉。status_as_of 表示「这个状态最后一次被确认」。
            unchanged = all(
                record.get(key) == status.get(key)
                for key in ("status", "status_basis", "expire_date", "repealed_by", "amended_by")
            )
            if unchanged and record.get("status_as_of"):
                status["status_as_of"] = record["status_as_of"]
            record.update(status)

            stats.clause_refs += len(refs)
            stats.clause_refs_resolved += sum(1 for ref in refs if ref.get("resolved"))
            stats.status_counts[status["status"]] = (
                stats.status_counts.get(status["status"], 0) + 1
            )
            score = (record.get("quality") or {}).get("score")
            if score is not None:
                scores.append(float(score))

        stores[key].upsert(records.values())
        all_records.update(records)

    review_rows = collect_reviews(config)
    stats.reviews = len(review_rows)
    _write_reviews(config, review_rows)
    _write_unresolved(config, all_records)

    stats.average_score = sum(scores) / len(scores) if scores else 0.0
    stats.elapsed_s = time.monotonic() - started

    print(file=stream)
    print(
        f"完成：分析 {stats.analyzed} · 关系 {stats.relations} · "
        f"条文 {stats.articles}（{stats.docs_with_articles} 篇）· "
        f"条文引用 {stats.clause_refs}（已解析 {stats.clause_refs_resolved}）· "
        f"废止清单 {stats.repeal_entries}（回连 {stats.repeal_resolved}）· "
        f"用时 {stats.elapsed_s:.1f}s",
        file=stream,
    )
    print(
        f"状态：{_status_line(stats.status_counts)}",
        file=stream,
    )
    print(
        f"平均质量分 {stats.average_score:.2f} · 复核 {stats.reviews} 篇 · "
        f"队列 {_relative(config.paths.reviews_dir / 'queue.jsonl', config.paths.root)}",
        file=stream,
    )
    for doc_key, reason in stats.failures[:20]:
        print(f"  失败明细：{doc_key} — {reason}", file=stream)
    return stats


def _known_names(index, config: AppConfig) -> set[str]:
    """已知法规名表：全称、去「中华人民共和国」的简称、配置里的简称。

    公文里的裸引用（「增值税法第二十条」）就靠它做后缀命中；
    表里没有的名字一律不认，宁可漏也不许错连。
    """
    names: set[str] = set()
    for title in index.titles.values():
        name = collapse(title or "")
        if not name:
            continue
        names.add(name)
        bare = name.removeprefix("中华人民共和国")
        if bare != name:
            names.add(bare)
    names.update(collapse(short) for short in config.aliases.map)
    return names


def _collect_refs(
    artdoc: ArticleDoc,
    config: AppConfig,
    names: set[str],
    full_text: str,
) -> list[dict[str, Any]]:
    """按条文抽引用；不切分结构的文档按整篇抽。"""
    out: list[dict[str, Any]] = []
    local = detect_local_aliases(collapse(full_text))
    if not artdoc.has_structure:
        text = collapse("\n".join(section.text for section in artdoc.sections))
        for candidate in extract_refs(
            text, ignore=config.aliases.ignore, names=names, local_aliases=local
        ):
            out.append(
                {
                    "law": candidate.law,
                    "article": candidate.article,
                    "kind": candidate.kind,
                    "quote": candidate.quote,
                    "from_article": None,
                }
            )
        return out

    for section in artdoc.sections:
        text = collapse(section.text)
        if not text:
            continue
        from_article = section.number if section.kind == KIND_ARTICLE else None
        for candidate in extract_refs(
            text, ignore=config.aliases.ignore, names=names, local_aliases=local
        ):
            out.append(
                {
                    "law": candidate.law,
                    "article": candidate.article,
                    "kind": candidate.kind,
                    "quote": candidate.quote,
                    "from_article": from_article,
                }
            )
    return out


def _build_incoming(all_records: dict[str, dict]) -> dict[str, list[IncomingRef]]:
    """反向关系：谁废止/修改了我。状态推导与变更沿革都靠它。

    两种来源都要算：
      · 正文里写明的「废止《X》」（relations）
      · 公告附件《废止目录》里的逐行清单（repeal_entries）
    后者是批量废止的主渠道，只解析正文会漏掉成百上千份文件。
    """
    out: dict[str, list[IncomingRef]] = {}
    for record in all_records.values():
        from_key = record.get("doc_key") or ""
        date = record.get("effective_date") or record.get("issue_date")
        title = record.get("title") or ""
        for relation in record.get("relations") or []:
            if relation.get("type") not in ("repeals", "amends"):
                continue
            target = relation.get("to_key")
            if not target:
                continue
            out.setdefault(target, []).append(
                IncomingRef(
                    from_key=from_key,
                    from_title=title,
                    kind=relation["type"],
                    date=date,
                    evidence=relation.get("evidence") or "",
                )
            )
        for entry in record.get("repeal_entries") or []:
            target = entry.get("target_key")
            if not target:
                continue
            kind = "repeals" if entry.get("kind") == "full" else "repeals_partial"
            scope_text = entry.get("scope") or ("全文" if entry.get("kind") == "full" else "部分条款")
            evidence = (
                f"《{title}》附件《{entry.get('attachment_name') or ''}》"
                f"第{entry.get('row')}行：{scope_text}"
            )
            out.setdefault(target, []).append(
                IncomingRef(
                    from_key=from_key,
                    from_title=title,
                    kind=kind,
                    date=date,
                    evidence=evidence[:200],
                )
            )
    return out


def _repeal_entries(
    store: AttachmentStore,
    record: dict[str, Any],
    *,
    root: Path,
    by_doc_no: dict[str, str],
    by_title: dict[str, str],
    doc_no_of: dict[str, str],
    titles: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把附件里的废止清单解析成条目，并回连到库内文档（只读 sidecar，不联网）。"""
    entries: list[dict[str, Any]] = []
    catalogs: list[dict[str, Any]] = []
    # 先按名字粗筛：2,780 个附件里只有几百个可能是废止清单。
    # 只认「废止/失效」，不把「车型目录」「商品清单」也拉进来——它们的 sidecar
    # 动辄几十兆，全读一遍会让 analyze 卡住几十分钟。
    hint = re.compile(r"废止|失效")
    for index, item in enumerate(record.get("attachments") or [], start=1):
        if not hint.search(f"{item.get('name') or ''} {record.get('title') or ''}"):
            continue
        # 产品目录（车型、商品清单）的 sidecar 能到几十兆；真正的废止清单
        # 通常不到 1 MB。先看体积，避免 analyze 被大 JSON 拖死。
        local = item.get("local_path")
        if local:
            sidecar = root / local if not Path(local).is_absolute() else Path(local)
            sidecar = sidecar.with_name(sidecar.name + ".json")
            try:
                if sidecar.stat().st_size > 12 * 1024 * 1024:
                    continue
            except OSError:
                continue
        extracted = load_extracted(store, item, root=root)
        if extracted is None:
            continue
        parsed = parse_catalog(
            extracted,
            name=item.get("name") or "",
            parent_title=record.get("title") or "",
        )
        if parsed is None:
            continue
        matched = match_entries(
            parsed.entries,
            from_key=record.get("doc_key") or "",
            by_doc_no=by_doc_no,
            by_title=by_title,
            doc_no_of=doc_no_of,
        )
        resolved = sum(1 for entry in matched if entry.target_key)
        detail = item.setdefault("extract", {})
        detail["catalog_entries"] = len(matched)
        detail["catalog_resolved"] = resolved
        catalogs.append(
            {
                "attachment_index": index,
                "attachment_name": item.get("name"),
                "method": parsed.method,
                "total": len(matched),
                "resolved": resolved,
                "note": parsed.note,
            }
        )
        for entry in matched:
            entries.append(
                {
                    "attachment_index": index,
                    "attachment_name": item.get("name"),
                    "row": entry.entry.row,
                    "title": entry.entry.title,
                    "doc_no": entry.entry.doc_no,
                    "scope": entry.entry.scope,
                    "kind": entry.entry.kind,
                    "articles": list(entry.entry.articles),
                    "date": entry.entry.date,
                    "target_key": entry.target_key,
                    "target_title": titles.get(entry.target_key or "", ""),
                    "match": entry.by,
                    "confidence": entry.confidence,
                }
            )
    return entries, catalogs


# ── 质量分 ───────────────────────────────────────────────────


def evaluate_quality(
    record: dict[str, Any], fields: ExtractedFields, body_chars: int
) -> Quality:
    """0.45 × 元数据完整 + 0.35 × 正文质量 + 0.20 × 标题一致性。"""
    level = record.get("level") or ""
    # 会计文库是第三方问答/解读，本来就没有文号，正文也常只有几十字；
    # 拿公文标准去卡它，只会制造一百多条假复核。
    is_qa = record.get("source") == "myq"
    # 法律、行政法规、国务院文件、会计资料本来就没有文号，不该扣分
    doc_no_expected = level not in ("法律", "行政法规", "国务院文件", "会计资料")
    meta_checks = [
        bool(record.get("title")),
        bool(record.get("issue_date")),
        bool(record.get("orgs")),
    ]
    if doc_no_expected:
        meta_checks.append(bool(record.get("doc_no_norm")))
    metadata = sum(meta_checks) / len(meta_checks)

    if body_chars <= 0:
        body = 0.0
    elif is_qa:
        body = 1.0
    else:
        body = min(1.0, body_chars / 500)

    consistency = (
        1.0 if is_qa else _title_consistency(record.get("list_title"), record.get("title"))
    )
    score = 0.45 * metadata + 0.35 * body + 0.20 * consistency

    reasons: list[str] = []
    for label, value in (
        ("标题", record.get("title")),
        ("发文日期", record.get("issue_date")),
        ("发文单位", record.get("orgs")),
    ):
        if not value:
            reasons.append(f"缺少{label}")
    if doc_no_expected and not record.get("doc_no_norm"):
        reasons.append("缺少文号")
    if body_chars == 0:
        reasons.append("正文为空")
    elif not is_qa and body_chars < SHORT_BODY_CHARS:
        reasons.append(f"正文过短（{body_chars} 字，可能是附件页）")
    if consistency < 0.7:
        reasons.append("列表标题与详情标题不一致")

    return Quality(
        score=score,
        metadata=metadata,
        body=body,
        consistency=consistency,
        reasons=tuple(reasons),
    )


def looks_truncated(body: str) -> bool:
    """正文末尾既不是句末标点、也没有附件字样 → 疑似被截断。"""
    text = (body or "").rstrip()
    if len(text) < 200:
        return False
    tail = text[-40:]
    if any(char in tail for char in _SENTENCE_END):
        return False
    if "附件" in tail or "附表" in tail:
        return False
    return True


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


def _body_blocks(config: AppConfig, adapter, record: dict[str, Any]):
    """正文块的来源：有详情页用详情页，没有就退回列表阶段存的页面。"""
    detail = _resolve(config, record.get("detail_path"))
    if detail is not None and detail.is_file():
        return adapter.detail_blocks(detail.read_text(encoding="utf-8"))
    raw = _resolve(config, record.get("raw_path"))
    if raw is None or not raw.is_file():
        raise TmfkbError("原始页面缺失，无法分析")
    return adapter.body_blocks(raw.read_text(encoding="utf-8"))


def _resolve(config: AppConfig, value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else config.paths.root / path


def _available_sources(config: AppConfig) -> list[str]:
    """只认 sources.yaml 里定义过的源。

    目录里偶尔会出现手工拷贝产生的 `myq 2.jsonl` 这类文件，
    不认识的源名直接忽略，不能让它把整条流水线带崩。
    """
    known = {source.key for source in config.sources}
    return [
        path.stem
        for path in sorted(config.paths.records_dir.glob("*.jsonl"))
        if path.stat().st_size > 0 and path.stem in known
    ]


def _review_row(record: dict[str, Any], quality: dict[str, Any]) -> dict[str, Any]:
    return {
        "doc_key": record.get("doc_key"),
        "source": record.get("source"),
        "title": record.get("title"),
        "doc_no": record.get("doc_no"),
        "issue_date": record.get("issue_date"),
        "score": quality.get("score"),
        "reasons": quality.get("reasons") or [],
    }


def collect_reviews(config: AppConfig) -> list[dict[str, Any]]:
    """从所有源的记录里汇总复核行（按分数升序，最差的排最前）。

    不能只写本次分析的那些 —— `analyze --source safe` 会把 fgk 的行
    整个冲掉，等于每跑一个源就丢一批待办。
    """
    rows: list[dict[str, Any]] = []
    known = {source.key for source in config.sources}
    for path in sorted(config.paths.records_dir.glob("*.jsonl")):
        if path.stat().st_size == 0 or path.stem not in known:
            continue  # 手工拷贝留下的「fgk 2.jsonl」不能混进复核队列
        for record in RecordStore(path).load().values():
            if not record.get("review"):
                continue
            rows.append(_review_row(record, record.get("quality") or {}))
    rows.sort(key=lambda row: (row.get("score") or 1.0, row.get("doc_key") or ""))
    return rows


def _write_reviews(config: AppConfig, rows: list[dict[str, Any]]) -> None:
    path = config.paths.reviews_dir / "queue.jsonl"
    lines = [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows]
    atomic_write_text(path, "\n".join(lines) + ("\n" if lines else ""))


def _write_unresolved(config: AppConfig, all_records: dict[str, dict]) -> None:
    """未解析的条文引用单独存一份，用来补简称表。"""
    rows: list[dict[str, Any]] = []
    for doc_key, record in all_records.items():
        for ref in record.get("clause_refs") or []:
            if ref.get("resolved"):
                continue
            rows.append(
                {
                    "doc_key": doc_key,
                    "title": record.get("title"),
                    "law": ref.get("to_title_raw"),
                    "article": ref.get("to_article"),
                    "reason": ref.get("reason"),
                }
            )
    rows.sort(key=lambda row: (row.get("law") or "", row.get("doc_key") or ""))
    lines = [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows]
    atomic_write_text(
        config.paths.reviews_dir / "unresolved_refs.jsonl",
        "\n".join(lines) + ("\n" if lines else ""),
    )


def _status_line(counts: dict[str, int]) -> str:
    if not counts:
        return "无"
    ordered = sorted(counts.items(), key=lambda item: -item[1])
    return " · ".join(f"{name} {count}" for name, count in ordered)


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)
