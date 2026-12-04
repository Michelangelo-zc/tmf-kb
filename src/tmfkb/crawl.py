"""编排层：列表 → 详情页 → 解析 → 落盘。

这个模块只做流程，不含任何站点知识：
  站点怎么翻页、字段在哪   → adapters/
  限速、重试、编码         → net.py
  文件怎么写、记录怎么合并 → store.py

流程里有三个刻意的设计：

1. **有缓存就不再联网。** 原始页面已经在 data/raw/ 里，重跑只重新解析。
   改解析规则时不用再骚扰对方站点，几秒钟就能验证改动。
2. **记录按 doc_key 合并。** 重复跑不产生重复条目，内容没变也不更新
   fetched_at，所以「跑了两次」和「跑了一次」得到的文件完全一样。
3. **列表与详情分两步。** 总局的列表 JSON 只有元数据（正文会被截断），
   正文和官方状态在详情页。`crawl --details` 可以单独补详情、断点续抓，
   2.7 小时的补抓不必一次跑完。
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from .adapters import build_adapter
from .adapters.base import DetailPage, ListItem, ParsedDoc
from .config import AppConfig
from .errors import TmfkbError
from .extract.structure import blocks_to_text
from .net import Fetcher
from .state import MISSING_THRESHOLD, OLD_STREAK_LIMIT, StateStore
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
    skipped_known: int = 0
    changed: int = 0
    gone: int = 0
    failed: int = 0
    added: int = 0
    updated: int = 0
    detail_fetched: int = 0
    detail_cached: int = 0
    detail_failed: int = 0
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
    skip_known: bool = False,
    refresh_lists: bool = False,
    out: TextIO | None = None,
) -> CrawlStats:
    """抓取一个数据源的列表（以及需要时的详情页）。单页失败不中断整批。

    refresh_lists=True 只强制重取列表页；详情页仍走缓存。
    每周更新必须这样跑，否则列表页缓存会让我们看不见新文件。
    """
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
    adapter.refresh_lists = refresh_lists
    record_store = RecordStore(config.paths.records_dir / f"{source_key}.jsonl")

    stats = CrawlStats(source_key=source_key, pages=pages)
    pending: list[dict] = []
    existing = record_store.load()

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

        if incremental and watermark and item.issue_date:
            if item.issue_date < watermark:
                old_streak += 1
                stats.skipped_old += 1
                if old_streak >= OLD_STREAK_LIMIT:
                    print(f"已连续 {old_streak} 条早于水位线，提前结束", file=stream)
                    break
                continue
        old_streak = 0

        store_kwargs = {"issue_date": item.issue_date, "suffix": adapter.raw_suffix}
        cached = raw_store.load(source_key, item.url, **store_kwargs)

        # 列表带 lastmod 的源（会计文库）：只有页面真的改过才重抓，
        # 没改过的直接吃缓存，每周不用把 500 多页重下一遍。
        doc_key_hint = f"{source_key}/{adapter.stable_id(item.url)}"
        lastmod = (item.payload or {}).get("lastmod") if item.payload else None
        previous_lastmod = (existing.get(doc_key_hint) or {}).get("list_lastmod")
        force_by_lastmod = bool(lastmod and previous_lastmod and lastmod != previous_lastmod)

        if cached is not None and not refresh and not force_by_lastmod:
            raw, origin = cached, "缓存"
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
                doc_key = f"{source_key}/{adapter.stable_id(item.url)}"
                misses = state.mark_missing(doc_key)
                print(f"{prefix} 失败（{misses}/{MISSING_THRESHOLD}）：{exc}", file=stream)
                if misses >= MISSING_THRESHOLD and not state.is_gone(doc_key):
                    state.mark_gone(doc_key)
                    stats.gone += 1
                    state_store.record_event(
                        {"type": "gone", "doc_key": doc_key, "reason": str(exc)[:200]}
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
            doc_id=adapter.stable_id(item.url),
        )

        # 已抓过且内容未变：跳过详情页，省掉一次请求（增量更新的关键）
        known = existing.get(record["doc_key"])
        if skip_known and known is not None and known.get("content_sha256") == record["content_sha256"]:
            stats.skipped_known += 1
            _carry_over(record, known)
            state.mark_seen(record["doc_key"], issue_date=item.issue_date)
            if item.issue_date and (watermark is None or item.issue_date > watermark):
                watermark = item.issue_date
            if stats.items % 100 == 0:
                print(
                    f"  … 已扫描 {stats.items} 条（第 {adapter.pages_read} 页）· "
                    f"新增 {stats.added} · 已知跳过 {stats.skipped_known}",
                    file=stream,
                    flush=True,
                )
            continue

        detail_page, detail_path, detail_sha = _fetch_detail(
            adapter,
            item,
            raw_store,
            source_key,
            stats,
            offline=offline,
            refresh=refresh,
        )
        if detail_page is not None and detail_path is not None:
            record.update(
                _detail_fields(
                    detail_page, _relative(detail_path, config.paths.root), detail_sha
                )
            )
            record["warnings"] = _merge_warnings(record.get("warnings"), detail_page.warnings)

        _carry_over(record, known)
        _merge_attachments(record, known)
        _flag_if_gone(record, state)

        previous = known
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
        print(f"{prefix} {describe(doc, origin)}{_detail_suffix(record)}", file=stream)

        if len(pending) >= FLUSH_EVERY:
            added, updated = record_store.upsert(pending)
            stats.added += added
            stats.updated += updated
            pending.clear()

    added, updated = record_store.upsert(pending)
    stats.added += added
    stats.updated += updated
    stats.pages_read = adapter.pages_read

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
    _print_summary(stream, stats, record_store, config)
    return stats


def crawl_details(
    config: AppConfig,
    source_key: str,
    *,
    limit: int | None = None,
    refresh: bool = False,
    offline: bool = False,
    doc_keys: list[str] | None = None,
    out: TextIO | None = None,
) -> CrawlStats:
    """只补详情页：扫描已有记录，缺详情（或要求刷新）的补抓一遍。

    这是 4928 篇总局正文的一次性补抓入口，也是断点续抓入口：
    已抓过的记录有 detail_path，重跑会跳过，所以中断几次都能接着跑。
    """
    stream = out or sys.stdout
    source = config.source(source_key)
    started = time.monotonic()

    fetcher = Fetcher(config.http)
    raw_store = RawStore(config.paths.raw_dir)
    adapter = build_adapter(
        source, fetcher, store=raw_store, offline=offline, refresh=refresh
    )
    if not adapter.wants_detail():
        raise TmfkbError(f"数据源 {source_key} 不需要详情页（wants_detail=False）")

    record_store = RecordStore(config.paths.records_dir / f"{source_key}.jsonl")
    records = record_store.load()
    if not records:
        raise TmfkbError(f"{source_key} 还没有记录。先跑：tmfkb crawl --source {source_key}")

    stats = CrawlStats(source_key=source_key, pages=1)
    todo = [
        key
        for key, record in records.items()
        if refresh or not record.get("detail_path")
    ]
    if doc_keys is not None:
        wanted = set(doc_keys)
        todo = [key for key in todo if key in wanted]
    if limit is not None:
        todo = todo[:limit]

    print(
        f"{source.name} · 详情页补抓 · 记录 {len(records)} 条，待抓 {len(todo)} 条",
        file=stream,
    )

    pending: list[dict] = []
    for index, doc_key in enumerate(todo, start=1):
        record = records[doc_key]
        item = ListItem(
            url=record["url"],
            title=record.get("title") or "",
            issue_date=record.get("issue_date"),
            payload=None,
        )
        detail_page, detail_path, detail_sha = _fetch_detail(
            adapter,
            item,
            raw_store,
            source_key,
            stats,
            offline=offline,
            refresh=refresh,
        )
        if detail_page is None or detail_path is None:
            stats.failed += 1
            print(f"[{index:>4}/{len(todo)}] 失败 {doc_key}", file=stream)
            continue

        record.update(
            _detail_fields(
                detail_page, _relative(detail_path, config.paths.root), detail_sha
            )
        )
        record["warnings"] = _merge_warnings(record.get("warnings"), detail_page.warnings)
        pending.append(record)
        stats.added += 1
        print(
            f"[{index:>4}/{len(todo)}] {short(record.get('title'), 40)}"
            f" · {len(blocks_to_text(detail_page.body_blocks))} 字"
            f" · {detail_page.status or '无状态'}",
            file=stream,
        )

        if len(pending) >= FLUSH_EVERY:
            record_store.upsert(pending)
            pending.clear()

    record_store.upsert(pending)
    stats.elapsed_s = time.monotonic() - started

    print(file=stream)
    print(
        f"完成：详情抓取 {stats.detail_fetched} · 缓存 {stats.detail_cached} · "
        f"失败 {stats.detail_failed} · 用时 {stats.elapsed_s:.1f}s",
        file=stream,
    )
    for url, reason in stats.failures[:20]:
        print(f"  失败明细：{url} — {reason}", file=stream)
    return stats


# ── 详情页 ───────────────────────────────────────────────────


def _fetch_detail(
    adapter,
    item: ListItem,
    raw_store: RawStore,
    source_key: str,
    stats: CrawlStats,
    *,
    offline: bool,
    refresh: bool,
) -> tuple[DetailPage | None, Path | None, str | None]:
    """抓 + 解析详情页，返回 (解析结果, 相对路径, 内容指纹)。"""
    if not adapter.wants_detail():
        return None, None, None

    kwargs = {"issue_date": item.issue_date, "suffix": adapter.detail_suffix}
    cached = raw_store.load(source_key, item.url, **kwargs)
    if cached is not None and not refresh:
        raw = cached
        stats.detail_cached += 1
    elif offline:
        return None, None, None
    else:
        try:
            raw = adapter.load_detail(item)
        except TmfkbError as exc:
            stats.detail_failed += 1
            stats.failures.append((item.url, f"详情页失败 {exc}"))
            return None, None, None
        raw_store.save(source_key, item.url, raw, **kwargs)
        stats.detail_fetched += 1

    try:
        page = adapter.parse_detail_page(raw, item=item)
    except Exception as exc:  # noqa: BLE001 —— 详情页坏了不该丢掉元数据
        stats.detail_failed += 1
        stats.failures.append((item.url, f"详情页解析失败 {type(exc).__name__}: {exc}"))
        return None, None, None

    return page, raw_store.path_for(source_key, item.url, **kwargs), _sha256(raw)


def _detail_fields(
    page: DetailPage, detail_path: str | None, detail_sha: str | None
) -> dict:
    body = blocks_to_text(page.body_blocks)
    return {
        "detail_path": detail_path,
        "detail_sha256": detail_sha,
        "detail_fetched_at": utc_now_iso(),
        "status_official": page.status,
        "status_official_basis": page.status_basis,
        "notes": page.notes,
        "body_chars": len(body),
    }


def _merge_warnings(*groups) -> list[str]:
    merged: list[str] = []
    for group in groups:
        for item in group or []:
            if item and item not in merged:
                merged.append(item)
    return merged


#: 每抓这么多条就落一次盘，保证长跑可中断、可续跑。
FLUSH_EVERY = 40

#: 由后续步骤（analyze / render）产出的字段。crawl 只负责「页面里有什么」，
#: 重抓时不能把这些抹掉，否则每次 crawl 都会触发全量 render。
DERIVED_KEYS = (
    "md_path",
    "doc_type",
    "level",
    "level_basis",
    "tax_types",
    "keywords",
    "summary",
    "effective_date",
    "status",
    "status_basis",
    "status_as_of",
    "expire_date",
    "repealed_by",
    "amended_by",
    "changes",
    "basis",
    "citations",
    "relations",
    "unresolved_refs",
    "clause_refs",
    "article_count",
    "quality",
    "review",
    "analyzed_at",
    "repeal_entries",
    "repeal_catalogs",
    "attachments_checked_at",
    "gone",
)


def _merge_attachments(record: dict, previous: dict | None) -> None:
    """重抓时把附件的本地缓存信息按 URL 接回来。

    页面解析只产出 `{name, url, ext}`；本地路径、sha256、提取结果都是
    attachments 阶段补上的。如果不接回来，每周 crawl 一次就会把
    「附件已提取」这件事全部抹掉，Markdown 链接也跟着消失。
    """
    if not previous:
        return
    if previous.get("content_sha256") != record.get("content_sha256"):
        return
    old = previous.get("attachments") or []
    by_exact: dict[tuple, dict] = {}
    by_url: dict[str, dict] = {}
    for item in old:
        by_exact[(item.get("url"), item.get("name"))] = item
        by_url.setdefault(item.get("url") or "", item)
    for item in record.get("attachments") or []:
        match = by_exact.get((item.get("url"), item.get("name"))) or by_url.get(
            item.get("url") or ""
        )
        if not match:
            continue
        for key in ("local_path", "md_path", "sha256", "bytes", "fetched_at", "extract"):
            if key in match and key not in item:
                item[key] = match[key]


def _flag_if_gone(record: dict, state) -> None:
    """连续多次 404 的文件：保留记录，但打上失效标记。"""
    if state.is_gone(record["doc_key"]):
        record["gone"] = True


def _carry_over(record: dict, previous: dict | None) -> None:
    """内容没变时，保留上一次算出来的派生字段。"""
    if not previous:
        return
    if previous.get("content_sha256") != record.get("content_sha256"):
        return  # 内容变了，派生字段全部作废，交给 analyze/render 重算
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
    doc_id: str | None = None,
) -> dict:
    """把「列表条目 + 解析结果」拼成一行 JSON 记录。"""
    doc_id = doc_id or doc_id_from_url(item.url)
    return {
        "doc_key": f"{source_key}/{doc_id}",
        "doc_id": doc_id,
        "source": source_key,
        "url": item.url,
        "title": doc.title or item.title,
        "list_title": item.title,
        "doc_no": doc.doc_no,
        "doc_no_norm": doc.doc_no_norm,
        "issue_date": doc.issue_date or item.issue_date,
        "orgs": list(doc.orgs),
        "category": doc.category,
        "index_no": doc.index_no,
        "status_official": doc.status,
        "status_official_basis": doc.status_basis,
        "effective_date": doc.effective_date,
        "body_chars": doc.body_chars,
        "attachments": [
            {"name": a.name, "url": a.url, "ext": a.ext} for a in doc.attachments
        ],
        "raw_path": _relative(raw_path, root),
        "content_sha256": content_sha256,
        "fetched_at": utc_now_iso(),
        "warnings": list(doc.warnings),
        # 列表页给的「最后修改时间」（目前只有会计文库的 sitemap 有）
        "list_lastmod": (item.payload or {}).get("lastmod") if item.payload else None,
    }


# ── 输出小工具 ───────────────────────────────────────────────


def short(text: str, width: int = 36) -> str:
    """按显示宽度截断中文标题（一个汉字算两格）。"""
    text = (text or "").strip()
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


def _detail_suffix(record: dict) -> str:
    if not record.get("detail_path"):
        return ""
    status = record.get("status_official") or "无状态"
    return f" · 详情 {status}"


def _print_summary(
    stream: TextIO, stats: CrawlStats, record_store: RecordStore, config: AppConfig
) -> None:
    print(file=stream)
    print(
        f"完成：列表 {stats.pages_read}/{stats.pages} 页 · 条目 {stats.items} · "
        f"抓取 {stats.fetched} · 缓存 {stats.from_cache} · "
        f"增量跳过 {stats.skipped_old} · 已知跳过 {stats.skipped_known} · "
        f"详情 {stats.detail_fetched}/{stats.detail_cached} · "
        f"变更 {stats.changed} · 失败 {stats.failed} · 用时 {stats.elapsed_s:.1f}s",
        file=stream,
    )
    print(
        f"记录：新增 {stats.added} · 更新 {stats.updated} · "
        f"合计 {record_store.count()} → {_relative(record_store.path, config.paths.root)}",
        file=stream,
    )
    for url, reason in stats.failures[:20]:
        print(f"  失败明细：{url} — {reason}", file=stream)


def _sha256(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)
