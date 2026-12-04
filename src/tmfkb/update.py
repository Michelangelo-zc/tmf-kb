"""每周一次的增量更新：一条命令跑完全流程。

    tmfkb update            日常更新（约 30~40 分钟）
    tmfkb update --full     季度全量刷新详情页（约 3 小时）
    tmfkb update --dry-run  预演：不写 Markdown/索引，但仍会抓取

流程：

    列表扫描（发现新文件）→ 只给新文件抓详情 → 规则重算
    → 状态推导 → 重写有变化的 Markdown → 重建索引 → 记更新日记

「跳过」靠三样东西：
  1. records 里已有的 doc_key + content_sha256（列表阶段就能判断）
  2. detail_path（详情页已经抓过就不再抓）
  3. state 里的 missing 计数（连续 3 次在列表里看不到才判下架）

为什么日常只扫列表：总局 493 页 / 外汇局 28 页，20 分钟能扫完；
再给近 180 天的文件刷新详情，就能覆盖「新文件废止旧文件」这类变化。
半年以上的老文件不会自己变，靠季度 --full 兜底。
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

from .analyze import analyze_all
from .attachments import fetch_attachments
from .catalog import build_catalog
from .config import AppConfig
from .crawl import crawl_details, crawl_source
from .db import connect, ensure_schema
from .index import index_all
from .render.markdown import render_all
from .state import MISSING_THRESHOLD, StateStore
from .store import RecordStore, atomic_write_text, utc_now_iso

#: 日常更新时，多少天内发布的文件要重抓详情（覆盖「新废止旧」的常见窗口）
RECENT_DAYS = 180

#: 全量扫描时每个源最多翻多少页。fgk 实际 493 页、safe 28 页，
#: 给个上限只为防配置写错时无限翻页。
MAX_PAGES = 1000

CHANGE_FILE = "更新记录.md"


@dataclass
class UpdateStats:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    status_changed: list[str] = field(default_factory=list)
    gone: list[str] = field(default_factory=list)
    failed: int = 0
    crawled: int = 0
    details: int = 0
    attachments: int = 0
    attachment_failed: int = 0
    rendered: int = 0
    elapsed_s: float = 0.0


def run_update(
    config: AppConfig,
    *,
    sources: list[str] | None = None,
    full: bool = False,
    dry_run: bool = False,
    pages: int | None = None,
    out: TextIO | None = None,
) -> UpdateStats:
    stream = out or sys.stdout
    started = time.monotonic()

    keys = [sources] if isinstance(sources, str) else (sources or [])
    keys = keys or [source.key for source in config.enabled_sources()]
    stats = UpdateStats()

    before = _snapshot(config)
    seen: dict[str, set[str]] = {}

    print(f"═══ 更新 {len(keys)} 个数据源{'（全量）' if full else ''}{'（预演）' if dry_run else ''}", file=stream)

    for key in keys:
        print(f"\n── 列表扫描 {key} ─────────────────────────────", file=stream)
        result = crawl_source(
            config,
            key,
            pages=pages or MAX_PAGES,
            skip_known=not full,
            # 全量模式下连同详情页一起重取（fgk 的 load_document 不发请求，
            # 只是把列表 JSON 重新序列化；safe 的原始页面本身就是详情页）
            refresh=full,
            # 列表页必须重取，否则缓存会让我们看不见新文件
            refresh_lists=True,
        )
        stats.crawled += result.added + result.updated
        stats.details += result.detail_fetched
        stats.failed += result.failed
        seen[key] = _seen_today(config, key)

        if not full:
            # 全量模式的详情刷新已经由上面的 crawl_source(refresh=True) 完成
            # （对 fgk 就是重抓详情页；对 safe 是重抓原始页面），这里不再重抓，
            # 否则 fgk 会把 4,928 篇详情抓两遍。
            recent_records = _load_records(config, key)
            recent = [
                doc_key
                for doc_key in recent_keys(config, key)
                if (recent_records.get(doc_key) or {}).get("detail_path")
            ]
            if recent:
                print(
                    f"\n── 刷新近 {RECENT_DAYS} 天详情（{len(recent)} 篇）────────────",
                    file=stream,
                )
                refreshed = crawl_details(config, key, doc_keys=recent, refresh=True)
                stats.details += refreshed.detail_fetched
                stats.failed += refreshed.failed

    if not dry_run:
        _flag_missing(config, keys, seen, stats)

    after = _snapshot(config)
    _diff(before, after, stats)
    if dry_run:
        _print_plan(stream, stats)
        stats.elapsed_s = time.monotonic() - started
        return stats

    print("\n── 附件下载与解析 ─────────────────────────────", file=stream)
    attached = fetch_attachments(config, sources=keys, mode="all")
    stats.attachments = attached.extracted
    # 附件下载失败不算整轮失败：老链接失效很常见，记录与正文仍然可用
    stats.attachment_failed = attached.failed

    print("\n── 规则抽取 / 条文 / 状态 ─────────────────────", file=stream)
    analyzed = analyze_all(config, sources=keys)
    stats.failed += analyzed.failed

    print("\n── 渲染 Markdown ──────────────────────────────", file=stream)
    rendered = render_all(config, sources=keys)
    stats.rendered = rendered.rendered
    stats.failed += rendered.failed

    print("\n── 索引与目录 ─────────────────────────────────", file=stream)
    build_catalog(config)
    index_all(config)

    _append_change_log(config, stats)
    _append_change_md(config, stats)

    stats.elapsed_s = time.monotonic() - started
    print(file=stream)
    print(
        f"完成：新增 {len(stats.new)} · 内容变化 {len(stats.changed)} · "
        f"状态变化 {len(stats.status_changed)} · 下架 {len(stats.gone)} · "
        f"附件 {stats.attachments}（失败 {stats.attachment_failed}）· "
        f"失败 {stats.failed} · 用时 {stats.elapsed_s / 60:.1f} 分钟",
        file=stream,
    )
    print(f"更新日记：{config.paths.kb_index_dir / CHANGE_FILE}", file=stream)
    return stats


# ── 快照与差异 ───────────────────────────────────────────────


def _snapshot(config: AppConfig) -> dict[str, dict[str, Any]]:
    snap: dict[str, dict[str, Any]] = {}
    known = {source.key for source in config.sources}
    for path in sorted(config.paths.records_dir.glob("*.jsonl")):
        if path.stat().st_size == 0 or path.stem not in known:
            continue
        for doc_key, record in RecordStore(path).load().items():
            snap[doc_key] = {
                "sha": record.get("content_sha256"),
                "status": record.get("status"),
                "body_chars": record.get("body_chars"),
                "md_path": record.get("md_path"),
                "title": record.get("title"),
            }
    return snap


def _diff(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]], stats: UpdateStats
) -> None:
    for doc_key, now in after.items():
        old = before.get(doc_key)
        if old is None:
            stats.new.append(doc_key)
        elif old.get("sha") != now.get("sha"):
            stats.changed.append(doc_key)
        elif old.get("status") != now.get("status"):
            stats.status_changed.append(doc_key)
    for doc_key in before:
        if doc_key not in after:
            stats.gone.append(doc_key)


def _print_plan(stream: TextIO, stats: UpdateStats) -> None:
    print("\n预演结果（未写入 Markdown/索引；抓取缓存已更新）：", file=stream)
    print(
        f"  新增 {len(stats.new)} · 内容变化 {len(stats.changed)} · "
        f"状态变化 {len(stats.status_changed)} · 下架 {len(stats.gone)}",
        file=stream,
    )
    for label, keys in (
        ("新增", stats.new),
        ("内容变化", stats.changed),
        ("状态变化", stats.status_changed),
        ("下架", stats.gone),
    ):
        for doc_key in keys[:10]:
            print(f"  [{label}] {doc_key}", file=stream)


# ── 消失检测 ─────────────────────────────────────────────────


def _seen_today(config: AppConfig, source_key: str) -> set[str]:
    """本次列表扫描里出现过的 doc_key（crawl 每见到一条就写 last_seen）。"""
    state = StateStore(config.paths.state_dir, source_key).load()
    today = utc_now_iso()[:10]
    return {
        key
        for key, entry in state.docs.items()
        if (entry.get("last_seen") or "")[:10] == today
    }


def _flag_missing(
    config: AppConfig, keys: list[str], seen: dict[str, set[str]], stats: UpdateStats
) -> None:
    """连续 MISSING_THRESHOLD 次没在列表里出现 → 标记 gone（不删文件）。"""
    for key in keys:
        store = RecordStore(config.paths.records_dir / f"{key}.jsonl")
        records = store.load()
        if not records:
            continue
        state_store = StateStore(config.paths.state_dir, key)
        state = state_store.load()
        changed = False
        for doc_key, record in records.items():
            if doc_key in seen.get(key, set()):
                continue
            misses = state.mark_missing(doc_key)
            changed = True
            if misses >= MISSING_THRESHOLD and not state.is_gone(doc_key):
                state.mark_gone(doc_key)
                record["gone"] = True
                stats.gone.append(doc_key)
                state_store.record_event(
                    {"type": "gone", "doc_key": doc_key, "reason": "连续多次未出现在列表里"}
                )
        if changed:
            store.upsert(records.values())
            state_store.save(state)


# ── 更新日记 ─────────────────────────────────────────────────


def _append_change_log(config: AppConfig, stats: UpdateStats) -> None:
    if not config.paths.db_path.is_file():
        return
    conn = connect(config.paths.db_path)
    try:
        ensure_schema(conn)
        cursor = conn.execute(
            "INSERT INTO run(started_at, finished_at, source, new_count, changed, gone, failed, note) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                utc_now_iso(),
                utc_now_iso(),
                ",".join(sorted({key.split("/")[0] for key in stats.new + stats.changed + stats.gone})),
                len(stats.new),
                len(stats.changed),
                len(stats.gone),
                stats.failed,
                "update",
            ),
        )
        run_id = cursor.lastrowid
        for event, keys in (
            ("add", stats.new),
            ("update", stats.changed),
            ("status", stats.status_changed),
            ("gone", stats.gone),
        ):
            for doc_key in keys:
                conn.execute(
                    "INSERT INTO change_log(at, run_id, doc_key, event, detail) VALUES (?,?,?,?,?)",
                    (utc_now_iso(), run_id, doc_key, event, ""),
                )
        conn.commit()
    finally:
        conn.close()


def _append_change_md(config: AppConfig, stats: UpdateStats) -> None:
    path = config.paths.kb_index_dir / CHANGE_FILE
    header = [
        "# 更新记录",
        "",
        "每周手动跑一次 `./bin/tmfkb update`，这里由程序自动追加一段。",
        "最新的在最上面；每条状态变化都指回文件，可以直接 diff。",
        "",
    ]
    if path.is_file():
        text = path.read_text(encoding="utf-8")
    else:
        text = "\n".join(header) + "\n"

    stamp = utc_now_iso()[:19].replace("T", " ")
    section: list[str] = [
        f"## {stamp}",
        "",
        f"- 新增 **{len(stats.new)}** 篇 · 内容变化 **{len(stats.changed)}** 篇 · "
        f"状态变化 **{len(stats.status_changed)}** 篇 · 下架 **{len(stats.gone)}** 篇 · "
        f"失败 {stats.failed}",
        "",
    ]
    titles = _titles(config)
    for label, keys in (
        ("新增", stats.new),
        ("内容变化", stats.changed),
        ("状态变化", stats.status_changed),
        ("下架", stats.gone),
    ):
        if not keys:
            continue
        section.append(f"### {label}")
        section.append("")
        for doc_key in keys[:200]:
            title = titles.get(doc_key) or doc_key
            section.append(f"- {title}（`{doc_key}`）")
        section.append("")

    # 标题块之后、首个 "## " 之前插入新段落
    marker = "\n## "
    position = text.find(marker)
    if position == -1:
        combined = text.rstrip("\n") + "\n\n" + "\n".join(section)
    else:
        combined = text[:position] + "\n" + "\n".join(section) + text[position:]
    atomic_write_text(path, combined.rstrip("\n") + "\n")


def _load_records(config: AppConfig, source_key: str) -> dict[str, dict[str, Any]]:
    path = config.paths.records_dir / f"{source_key}.jsonl"
    return RecordStore(path).load() if path.is_file() else {}


def _titles(config: AppConfig) -> dict[str, str]:
    titles: dict[str, str] = {}
    known = {source.key for source in config.sources}
    for path in sorted(config.paths.records_dir.glob("*.jsonl")):
        if path.stat().st_size and path.stem in known:
            for doc_key, record in RecordStore(path).load().items():
                titles[doc_key] = record.get("title") or ""
    return titles


def recent_keys(config: AppConfig, source_key: str, *, days: int = RECENT_DAYS) -> list[str]:
    """近 N 天发布的文件：日常更新要重抓它们的详情页。"""
    path = config.paths.records_dir / f"{source_key}.jsonl"
    if not path.is_file():
        return []
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    return [
        doc_key
        for doc_key, record in RecordStore(path).load().items()
        if (record.get("issue_date") or "") >= cutoff
    ]
