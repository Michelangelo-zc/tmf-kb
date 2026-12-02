"""编排层：列表 → 详情页 → 解析 → 落盘。

这个模块只做流程，不含任何站点知识：
  站点怎么翻页、字段在哪   → adapters/
  限速、重试、编码         → net.py
  文件怎么写、记录怎么合并 → store.py

流程里有两个刻意的设计：

1. **有缓存就不再联网。** 原始页面已经在 data/raw/ 里，重跑只重新解析。
   改解析规则时不用再骚扰对方站点，几秒钟就能验证改动。
2. **记录按 doc_key 合并。** 重复跑不产生重复条目，内容没变也不更新
   fetched_at，所以「跑了两次」和「跑了一次」得到的文件完全一样。
   这是后面做增量更新和变更审计的前提。
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from .adapters import build_adapter
from .adapters.base import ListItem, ParsedDoc
from .config import AppConfig
from .errors import TmfkbError
from .net import Fetcher
from .state import (
    MISSING_THRESHOLD,
    OLD_STREAK_LIMIT,
    StateStore,
)
from .store import RawStore, RecordStore, doc_id_from_url, utc_now_iso


@dataclass
class CrawlStats:
    source_key: str
    pages: int = 0
    pages_read: int = 0
    items: int = 0
    fetched: int = 0
    from_cache: int = 0
    skipped: int = 0
    skipped_old: int = 0
    changed: int = 0
    gone: int = 0
    failed: int = 0
    added: int = 0
    updated: int = 0
    elapsed_s: float = 0.0
    failures: list[tuple[str, str]] = field(default_factory=list)


def crawl_source(
    config: AppConfig,
    source_key: str,
    *,
    pages: int = 1,
    limit: int | None = None,
    refresh: bool = False,
    offline: bool = False,
    incremental: bool = False,
    out: TextIO | None = None,
) -> CrawlStats:
    """抓取一个数据源。任何单页失败都只记一笔，不中断整批。"""
    stream = out or sys.stdout

    source = config.source(source_key)
    if not source.enabled:
        raise TmfkbError(f"数据源 {source_key} 在 sources.yaml 里是 enabled: false")

    started = time.monotonic()
    fetcher = Fetcher(config.http)
    raw_store = RawStore(config.paths.raw_dir)
    adapter = build_adapter(
        source, fetcher, store=raw_store, offline=offline, refresh=refresh
    )
    record_store = RecordStore(config.paths.records_dir / f"{source_key}.jsonl")

    stats = CrawlStats(source_key=source_key, pages=pages)
    pending: list[dict] = []
    # 已有记录：crawl 只产出「页面里能抽到的东西」，md_path 是 render 之后
    # 才有的。重抓时要把这些派生字段带回来，否则每次 crawl 都会把
    # md_path 抹掉，进而让 render/index 全部重跑。
    existing = record_store.load()

    # 增量状态：水位线 + 每篇的连续失败次数
    state_store = StateStore(config.paths.state_dir, source_key)
    state = state_store.load()
    watermark = state.watermark
    old_streak = 0

    mode = "增量" if incremental else "全量"
    print(
        f"{source.name}（{source.adapter}）· {mode} · 最多 {pages} 页"
        + (f" · 水位线 {watermark}" if watermark else ""),
        file=stream,
    )

    for item in adapter.iter_items(pages=pages, limit=limit):
        stats.items += 1
        prefix = f"[{stats.items:>3}]"

        # 增量：比水位线还旧的内容不必再抓；连续撞到一堆旧条目就说明
        # 已经翻过「新内容区」，提前收工，避免把历史全翻一遍。
        if incremental and watermark and item.issue_date:
            if item.issue_date < watermark:
                old_streak += 1
                stats.skipped_old += 1
                if old_streak >= OLD_STREAK_LIMIT:
                    print(
                        f"已连续 {old_streak} 条早于水位线，提前结束",
                        file=stream,
                    )
                    break
                continue
        old_streak = 0
        store_kwargs = {
            "issue_date": item.issue_date,
            "suffix": adapter.raw_suffix,
        }
        cached = raw_store.load(source_key, item.url, **store_kwargs)

        if cached is not None and not refresh:
            raw, origin = cached, "cache"
            stats.from_cache += 1
        elif offline:
            stats.skipped += 1
            print(f"{prefix} 跳过（--offline 且无本地缓存） {short(item.title)}", file=stream)
            continue
        else:
            try:
                raw = adapter.load_document(item)
            except TmfkbError as exc:
                stats.failed += 1
                stats.failures.append((item.url, str(exc)))
                doc_key = f"{source_key}/{doc_id_from_url(item.url)}"
                misses = state.mark_missing(doc_key)
                print(
                    f"{prefix} 失败（{misses}/{MISSING_THRESHOLD}）：{exc}",
                    file=stream,
                )
                if misses >= MISSING_THRESHOLD and not state.is_gone(doc_key):
                    # 连续多次抓不到，判定失效，但保留记录（不删），
                    # 只是打个标记，并留一条事件备查。
                    state.mark_gone(doc_key)
                    stats.gone += 1
                    state_store.record_event(
                        {
                            "type": "gone",
                            "doc_key": doc_key,
                            "reason": str(exc)[:200],
                        }
                    )
                continue
            raw_store.save(source_key, item.url, raw, **store_kwargs)
            origin = "HTTP"
            stats.fetched += 1

        try:
            doc = adapter.parse_detail(raw, url=item.url, item=item)
        except Exception as exc:  # noqa: BLE001 —— 单页解析失败不该中断整批
            stats.failed += 1
            stats.failures.append((item.url, f"解析失败 {type(exc).__name__}: {exc}"))
            print(f"{prefix} 解析失败：{type(exc).__name__}: {exc}", file=stream)
            continue

        record = build_record(
            source_key=source_key,
            item=item,
            doc=doc,
            raw_path=raw_store.path_for(source_key, item.url, **store_kwargs),
            root=config.paths.root,
            content_sha256=_sha256(raw),
        )
        _carry_over(record, existing.get(record["doc_key"]))
        _flag_if_gone(record, state)

        previous = existing.get(record["doc_key"])
        if previous and previous.get("content_sha256") != record["content_sha256"]:
            stats.changed += 1
            state_store.record_event(
                {
                    "type": "updated",
                    "doc_key": record["doc_key"],
                    "old_sha": previous.get("content_sha256"),
                    "new_sha": record["content_sha256"],
                }
            )

        state.mark_seen(record["doc_key"], issue_date=item.issue_date)
        if item.issue_date and (watermark is None or item.issue_date > watermark):
            watermark = item.issue_date

        pending.append(record)
        print(f"{prefix} {describe(doc, origin)}", file=stream)

        # 长跑要能断：每 FLUSH_EVERY 条就落一次盘
        if len(pending) >= FLUSH_EVERY:
            added, updated = record_store.upsert(pending)
            stats.added += added
            stats.updated += updated
            pending.clear()

    added, updated = record_store.upsert(pending)
    stats.added += added
    stats.updated += updated
    stats.pages_read = adapter.pages_read
    # 有些站会在正常范围内偶发返回空页（HTTP 200、0 条）。适配器重试过仍为空时
    # 会记下来，这里集中提示 —— 静默跳过等于悄悄丢数据。
    empty_pages = getattr(adapter, "empty_pages", None)
    if empty_pages:
        print(
            f"警告：站点返回了 {len(empty_pages)} 个空页（第 "
            f"{'、'.join(str(p) for p in empty_pages[:5])}{' 等' if len(empty_pages) > 5 else ''} 页），"
            "已重试仍为空，这些页的条目可能缺失",
            file=stream,
        )

    state.watermark = watermark
    state.last_crawl_at = utc_now_iso()
    state_store.save(state)

    stats.elapsed_s = time.monotonic() - started

    print(file=stream)
    print(
        f"完成：列表 {stats.pages_read}/{stats.pages} 页 · 条目 {stats.items} · "
        f"抓取 {stats.fetched} · 缓存 {stats.from_cache} · "
        f"增量跳过 {stats.skipped_old} · 变更 {stats.changed} · "
        f"跳过 {stats.skipped} · 失败 {stats.failed} · 用时 {stats.elapsed_s:.1f}s",
        file=stream,
    )
    print(
        f"记录：新增 {stats.added} · 更新 {stats.updated} · "
        f"合计 {record_store.count()} → "
        f"{_relative(record_store.path, config.paths.root)}",
        file=stream,
    )
    for url, reason in stats.failures:
        print(f"  失败明细：{url} — {reason}", file=stream)

    return stats


#: 每抓这么多条就落一次盘，保证长跑可中断、可续跑。
FLUSH_EVERY = 40

#: 由后续步骤（render / analyze）产出的字段。crawl 只负责「页面里有什么」，
#: 重抓时不能把这些抹掉，否则每次 crawl 都会触发全量 render + index。
DERIVED_KEYS = (
    "md_path",
    "doc_type",
    "keywords",
    "summary",
    "effective_date",
    "basis",
    "citations",
    "changes",
    "relations",
    "unresolved_refs",
    "clause_refs",
    "quality",
    "review",
    "analyzed_at",
    "gone",
)


def _flag_if_gone(record: dict, state) -> None:
    """连续多次 404 的文件：保留记录，但打上失效标记。"""
    if state.is_gone(record["doc_key"]):
        record["gone"] = True
        record["status"] = record.get("status") or "已失效（连续抓取失败）"


def _carry_over(record: dict, previous: dict | None) -> None:
    """内容没变时，保留上一次算出来的派生字段。"""
    if not previous:
        return
    if previous.get("content_sha256") != record.get("content_sha256"):
        return  # 内容变了，派生字段全部作废，交给 render/analyze 重算
    for key in DERIVED_KEYS:
        if key in previous and key not in record:
            record[key] = previous[key]


# ── 记录组装 ─────────────────────────────────────────────────


def build_record(
    *,
    source_key: str,
    item: ListItem,
    doc: ParsedDoc,
    raw_path: Path,
    root: Path,
    content_sha256: str,
) -> dict:
    """把「列表条目 + 解析结果」拼成一行 JSON 记录。"""
    doc_id = doc_id_from_url(item.url)
    return {
        "doc_key": f"{source_key}/{doc_id}",
        "doc_id": doc_id,
        "source": source_key,
        "url": item.url,
        "title": doc.title or item.title,
        "list_title": item.title,
        "doc_no": doc.doc_no,
        "doc_no_norm": doc.doc_no_norm,
        # 元数据没写发布日期时，退回列表页上的日期
        "issue_date": doc.issue_date or item.issue_date,
        "orgs": list(doc.orgs),
        "category": doc.category,
        "index_no": doc.index_no,
        "status": doc.status,
        "body_chars": doc.body_chars,
        "attachments": [
            {"name": a.name, "url": a.url, "ext": a.ext} for a in doc.attachments
        ],
        "raw_path": _relative(raw_path, root),
        "content_sha256": content_sha256,
        "fetched_at": utc_now_iso(),
        "warnings": list(doc.warnings),
    }


# ── 输出小工具 ───────────────────────────────────────────────


def short(text: str, width: int = 36) -> str:
    """按显示宽度截断中文标题（一个汉字算两格）。"""
    text = text.strip()
    if not text:
        return "(无标题)"
    total = 0
    for index, char in enumerate(text):
        total += 2 if ord(char) > 0x2E80 else 1
        if total > width:
            return text[:index] + "…"
    return text


def describe(doc: ParsedDoc, origin: str) -> str:
    parts = [
        short(doc.title, 40),
        doc.issue_date or "无日期",
        f"文号 {doc.doc_no}" if doc.doc_no else "无文号",
        f"{doc.body_chars} 字",
    ]
    if doc.attachments:
        parts.append(f"{len(doc.attachments)} 附件")
    parts.append(origin)
    return " · ".join(parts)


def _sha256(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _relative(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)
