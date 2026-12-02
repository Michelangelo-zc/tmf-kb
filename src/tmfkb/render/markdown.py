"""把结构化记录渲染成 Markdown 交付物。

一份文档一个文件：

    data/md/{年}/{发布日期}_{文号}_{标题}.md

外加一份总目录：

    data/md/_catalog/documents.csv

这个产物要同时满足三种消费者：

  · 人 —— 打开就能读，不用回官网翻页面
  · git —— 内容改一个字，diff 里就只多一行，便于审阅和追溯
  · 程序 —— YAML front matter 可直接解析，不必再解析 HTML

正文来自原始页面的重新解析（不是 JSONL 里的纯文本），
所以表格、段落这些结构还在，能转成真正的 Markdown 表格。
"""

from __future__ import annotations

import csv
import io
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO
from urllib.parse import urlparse

import yaml

from .. import __version__
from ..adapters import build_adapter
from ..config import AppConfig
from ..errors import TmfkbError
from ..extract.structure import KIND_HEADING, KIND_LIST_ITEM, KIND_TABLE, Block
from ..store import RecordStore, atomic_write_text, utc_now_iso

#: front matter 结构版本。将来字段改名时，靠它做迁移。
MD_SCHEMA = 1

#: 文件名最大字节数（不含 .md）。macOS/Linux 单个文件名上限 255 字节，
#: 一个汉字占 3 字节，所以按字节算，不能按字符算。
MAX_NAME_BYTES = 180

#: 文号归一化后超过这个长度就压成「公告(2026)第9号」这种短形式
MAX_DOCNO_CHARS = 24

#: 关系类型 → 人话
RELATION_LABELS = {
    "implements": "落实依据",
    "references": "引用",
    "repeals": "废止",
    "amends": "修改",
    "same_doc": "同文异源",
}

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")


@dataclass
class RenderStats:
    source_key: str
    records: int = 0
    rendered: int = 0
    skipped: int = 0
    failed: int = 0
    orphan_md: int = 0
    elapsed_s: float = 0.0
    catalog_path: Path | None = None
    failures: list[tuple[str, str]] = field(default_factory=list)


def render_source(
    config: AppConfig,
    source_key: str,
    *,
    limit: int | None = None,
    out: TextIO | None = None,
) -> RenderStats:
    """把一个数据源的全部记录渲染成 Markdown。"""
    stream = out or sys.stdout
    started = time.monotonic()

    source = config.source(source_key)
    record_store = RecordStore(config.paths.records_dir / f"{source_key}.jsonl")
    records = record_store.load()
    if not records:
        raise TmfkbError(
            f"{source_key} 还没有任何记录。先跑：tmfkb crawl --source {source_key}"
        )

    adapter = build_adapter(source)  # 渲染不需要网络
    md_root = config.paths.md_dir
    stats = RenderStats(source_key=source_key, records=len(records))

    print(f"{source.name}（{source.adapter}）· 记录 {len(records)} 条", file=stream)

    catalog_rows: list[dict] = []
    generated: set[Path] = set()
    used_names: set[Path] = set()

    for index, doc_key in enumerate(sorted(records), start=1):
        if limit is not None and stats.rendered >= limit:
            break

        record = records[doc_key]
        raw_path = _resolve(config, record.get("raw_path"))
        if raw_path is None or not raw_path.is_file():
            stats.skipped += 1
            print(
                f"[{index:>3}] 跳过（原始页面缺失）{doc_key}",
                file=stream,
            )
            continue

        try:
            html = raw_path.read_text(encoding="utf-8")
            blocks = adapter.body_blocks(html)
            text = render_markdown(record, blocks)
        except Exception as exc:  # noqa: BLE001 —— 单篇失败不该中断整批
            stats.failed += 1
            stats.failures.append((doc_key, f"{type(exc).__name__}: {exc}"))
            print(f"[{index:>3}] 失败：{doc_key} — {exc}", file=stream)
            continue

        year = (record.get("issue_date") or "")[:4] or "unknown"
        target_dir = md_root / year
        filename = _unique_name(build_filename(record), used_names, record)
        target = target_dir / filename
        # 跨源同名：总局和上海会各挂同一份文件，年份/日期/文号/标题全都一样，
        # 于是文件名撞车，后渲染的直接覆盖先渲染的（实测撞了 80 个）。
        # 磁盘上已有同名文件且 doc_key 不是本篇 → 补 doc_id 区分。
        if target.exists():
            owner = _front_matter_doc_key(target)
            if owner and owner != record.get("doc_key"):
                filename = _unique_name(
                    _append_doc_id(filename, record), used_names, record
                )
                target = target_dir / filename
        atomic_write_text(target, text)

        used_names.add(target)
        generated.add(target)
        stats.rendered += 1

        md_path = _relative(target, config.paths.root)
        record["md_path"] = md_path  # 写回记录，检索结果才能指到 MD 文件
        catalog_rows.append(_catalog_row(record, md_path))
        print(
            f"[{index:>3}] {filename}  ({len(text.splitlines())} 行)",
            file=stream,
        )

    # 把 md_path 写回 JSONL：检索时可以直接给出「去哪看原文」。
    # RecordStore 会跳过内容未变的记录，所以重复 render 不会产生无谓改动。
    if stats.rendered:
        record_store.upsert(records.values())

    # 目录索引：从**所有**数据源的记录重建，否则渲染第二个源会把第一个源的行冲掉
    catalog_path = md_root / "_catalog" / "documents.csv"
    all_records = _load_all_records(config)
    _write_catalog(catalog_path, [_catalog_row(r, r.get("md_path") or "") for _, r in sorted(all_records.items())])

    stats.orphan_md = _count_orphans(md_root, all_records, config.paths.root)
    stats.catalog_path = catalog_path
    stats.elapsed_s = time.monotonic() - started

    print(file=stream)
    print(
        f"完成：生成 {stats.rendered} · 跳过 {stats.skipped} · 失败 {stats.failed} · "
        f"用时 {stats.elapsed_s:.1f}s",
        file=stream,
    )
    print(f"目录：{_relative(catalog_path, config.paths.root)}", file=stream)
    if stats.orphan_md:
        print(
            f"提示：md/ 下还有 {stats.orphan_md} 个本次未生成的 .md 文件"
            "（旧记录或已改名，确认后手动清理）",
            file=stream,
        )
    for doc_key, reason in stats.failures:
        print(f"  失败明细：{doc_key} — {reason}", file=stream)

    return stats


# ── 渲染 ─────────────────────────────────────────────────────


def render_markdown(record: dict, blocks: list[Block]) -> str:
    """把一条记录渲染成完整的 Markdown 文本。纯函数，便于测试。"""
    lines: list[str] = []
    lines.extend(_front_matter(record))

    title = (record.get("title") or "（无标题）").strip()
    lines.append(f"# {title}")
    lines.append("")

    summary = (record.get("summary") or "").strip()
    if summary:
        lines.append(f"> 摘要：{summary}")
        lines.append("")

    body_blocks = blocks
    # 正文第一块常常就是标题，重复一遍没必要（不论它是标题还是段落）
    if body_blocks and body_blocks[0].text.strip() == title:
        body_blocks = body_blocks[1:]

    lines.extend(_render_blocks(body_blocks))

    attachments = record.get("attachments") or []
    if attachments:
        lines.append("## 附件")
        lines.append("")
        for item in attachments:
            name = item.get("name") or item.get("url", "")
            ext = item.get("ext", "")
            suffix = f"（{ext}）" if ext else ""
            lines.append(f"- [{name}]({item.get('url', '')}){suffix}")
        lines.append("")

    relations = record.get("relations") or []
    if relations:
        lines.append("## 相关文件")
        lines.append("")
        for rel in relations:
            label = RELATION_LABELS.get(rel.get("type"), rel.get("type"))
            lines.append(
                f"- **{label}**：{rel.get('to_title')}"
                f"（`{rel.get('to_key')}`，置信度 {rel.get('confidence')}）"
            )
        lines.append("")

    review_reasons = (record.get("quality") or {}).get("reasons") or []
    if record.get("review") and review_reasons:
        lines.append("## 复核提示")
        lines.append("")
        lines.append(f"- 质量分 {(record.get('quality') or {}).get('score')}")
        for reason in review_reasons:
            lines.append(f"- {reason}")
        lines.append("")

    warnings = record.get("warnings") or []
    if warnings:
        lines.append("## 抽取说明")
        lines.append("")
        for warning in warnings:
            lines.append(f"- {warning}")
        lines.append("")

    url = record.get("url", "")
    lines.append("---")
    lines.append("")
    lines.append(
        f"> 本文档由 tmfkb 从官方页面自动转换，正文未经编辑。"
        f"原始页面：[{url}]({url})"
    )
    lines.append(f"> 抓取时间 {record.get('fetched_at', '')} · 生成工具 tmfkb {__version__}")
    lines.append("")

    return "\n".join(lines)


def _front_matter(record: dict) -> list[str]:
    meta = {
        "md_schema": MD_SCHEMA,
        "doc_key": record.get("doc_key"),
        "doc_id": record.get("doc_id"),
        "title": record.get("title"),
        "doc_no": record.get("doc_no"),
        "doc_no_norm": record.get("doc_no_norm"),
        "issue_date": record.get("issue_date"),
        "year": (record.get("issue_date") or "")[:4] or None,
        "issuing_orgs": record.get("orgs") or [],
        "category": record.get("category"),
        "effect_status": record.get("status"),
        "doc_type": record.get("doc_type"),
        "effective_date": record.get("effective_date"),
        "keywords": record.get("keywords") or [],
        "summary": record.get("summary") or None,
        "quality": (record.get("quality") or {}).get("score"),
        "review": bool(record.get("review")),
        "relations": [
            {
                "type": rel.get("type"),
                "to_key": rel.get("to_key"),
                "to_title": rel.get("to_title"),
                "confidence": rel.get("confidence"),
            }
            for rel in record.get("relations") or []
        ],
        "index_no": record.get("index_no"),
        "source_key": record.get("source"),
        "source_host": urlparse(record.get("url", "")).hostname,
        "source_url": record.get("url"),
        "fetched_at": record.get("fetched_at"),
        "content_sha256": record.get("content_sha256"),
        "body_chars": record.get("body_chars"),
        "attachments": [
            {"name": a.get("name"), "url": a.get("url"), "ext": a.get("ext")}
            for a in record.get("attachments") or []
        ],
        "warnings": record.get("warnings") or [],
    }
    dumped = yaml.safe_dump(
        meta, allow_unicode=True, sort_keys=False, default_flow_style=False
    )
    return ["---", dumped.rstrip("\n"), "---", ""]


def _render_blocks(blocks: list[Block]) -> list[str]:
    lines: list[str] = []
    for block in blocks:
        if block.kind == KIND_HEADING:
            level = max(2, min(block.level + 1, 6))  # 一级标题留给文档标题
            lines.append(f"{'#' * level} {block.text}")
        elif block.kind == KIND_LIST_ITEM:
            lines.append(f"- {block.text}")
        elif block.kind == KIND_TABLE:
            lines.extend(_render_table(block.rows))
        else:
            lines.append(block.text)
        lines.append("")
    return lines


def _render_table(rows: tuple[tuple[str, ...], ...]) -> list[str]:
    if not rows:
        return []
    width = max(len(row) for row in rows)
    normalized = [tuple(row) + ("",) * (width - len(row)) for row in rows]

    def line(cells: tuple[str, ...]) -> str:
        return "| " + " | ".join(_cell(c) for c in cells) + " |"

    output = [line(normalized[0]), "| " + " | ".join(["---"] * width) + " |"]
    output.extend(line(row) for row in normalized[1:])
    return output


def _cell(value: str) -> str:
    text = (value or "").replace("|", "\\|").replace("\n", " ").strip()
    return text or " "


# ── 文件名 ───────────────────────────────────────────────────


def build_filename(record: dict) -> str:
    """{日期}_{文号}_{标题}.md，去掉非法字符并按字节截断。

    文件名要能一眼看出是哪份文件，所以文号优先；但多部委联合公告的
    文号归一化后有四十多个字（「中国人民银行工业和信息化部……公告(2026)第9号」），
    直接塞进文件名会又长又认不出，这时压成「公告(2026)第9号」。
    """
    date = record.get("issue_date") or "日期不明"
    doc_no = _short_doc_no(record.get("doc_no_norm") or "无文号")
    title = record.get("title") or "无标题"
    stem = f"{date}_{doc_no}_{title}"
    stem = _ILLEGAL.sub("", stem)
    stem = _WHITESPACE.sub("", stem)

    if len(stem.encode("utf-8")) > MAX_NAME_BYTES:
        # 超长标题截断后，两条不同的文件可能撞成同一个名字
        # （实测：总局和上海各有一份「…公告第1048号」，标题前 180 字节完全相同）。
        # 截断时补上 doc_id 区分，代价是名字长一点，换来的是不丢文件。
        doc_id = (record.get("doc_id") or "").strip()
        suffix = f"_{doc_id}" if doc_id else ""
        budget = MAX_NAME_BYTES - len(suffix.encode("utf-8"))
        stem = _truncate_bytes(stem, budget) + suffix

    return stem + ".md"


def _short_doc_no(doc_no: str) -> str:
    if len(doc_no) <= MAX_DOCNO_CHARS:
        return doc_no
    match = re.search(r"(公告|令)\(\d{4}\)第\d+号$", doc_no)
    if match:
        return match.group(0)
    return doc_no[-MAX_DOCNO_CHARS:]


def _truncate_bytes(text: str, limit: int) -> str:
    """按 UTF-8 字节数截断，不切坏汉字。"""
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    return encoded[:limit].decode("utf-8", errors="ignore")


def _front_matter_doc_key(path: Path, *, peek: int = 2048) -> str | None:
    """只读文件开头一小段，取出 front matter 里的 doc_key。"""
    try:
        head = path.read_text(encoding="utf-8")[:peek]
    except (OSError, UnicodeDecodeError):
        return None
    match = re.search(r"^doc_key:\s*(\S+)\s*$", head, re.M)
    return match.group(1) if match else None


def _append_doc_id(filename: str, record: dict) -> str:
    doc_id = record.get("doc_id") or record.get("doc_key", "").split("/")[-1]
    stem = filename[:-3] if filename.endswith(".md") else filename
    return f"{stem}_{doc_id}.md" if doc_id else filename


def _unique_name(filename: str, used: set[Path], record: dict) -> str:
    """同一批次内重名时补 doc_id 区分（不同文档可能同名同日无文号）。"""
    if filename not in {path.name for path in used}:
        return filename
    stem = filename[:-3]
    doc_id = record.get("doc_id") or record.get("doc_key", "").split("/")[-1]
    return f"{stem}_{doc_id}.md"


# ── 目录索引 ─────────────────────────────────────────────────


CATALOG_COLUMNS = (
    "doc_key",
    "issue_date",
    "year",
    "doc_no",
    "doc_no_norm",
    "title",
    "source_key",
    "md_path",
    "attachments",
    "body_chars",
    "effect_status",
    "doc_type",
    "effective_date",
    "quality",
    "warnings",
)


def _catalog_row(record: dict, md_path: str) -> dict:
    return {
        "doc_key": record.get("doc_key", ""),
        "issue_date": record.get("issue_date") or "",
        "year": (record.get("issue_date") or "")[:4],
        "doc_no": record.get("doc_no") or "",
        "doc_no_norm": record.get("doc_no_norm") or "",
        "title": record.get("title") or "",
        "source_key": record.get("source") or "",
        "md_path": md_path,
        "attachments": len(record.get("attachments") or []),
        "body_chars": record.get("body_chars") or 0,
        "effect_status": record.get("status") or "",
        "doc_type": record.get("doc_type") or "",
        "effective_date": record.get("effective_date") or "",
        "quality": (record.get("quality") or {}).get("score") or "",
        "warnings": "；".join(record.get("warnings") or []),
    }


def _write_catalog(path: Path, rows: list[dict]) -> None:
    # utf-8-sig：带 BOM，Excel 双击打开中文不乱码
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CATALOG_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    atomic_write_text(path, buffer.getvalue())


def _load_all_records(config: AppConfig) -> dict[str, dict]:
    """所有数据源的记录合并成一份（按 doc_key），用于生成全局目录。"""
    merged: dict[str, dict] = {}
    for path in sorted(config.paths.records_dir.glob("*.jsonl")):
        merged.update(RecordStore(path).load())
    return merged


def _count_orphans(
    md_root: Path, all_records: dict[str, dict], root: Path
) -> int:
    """md/ 里存在、但没有任何记录指向的文件数（多为旧版本遗留）。"""
    if not md_root.is_dir():
        return 0
    referenced = {
        (root / record["md_path"]).resolve()
        for record in all_records.values()
        if record.get("md_path")
    }
    count = 0
    for path in md_root.rglob("*.md"):
        if "_catalog" in path.parts:
            continue
        if path.resolve() not in referenced:
            count += 1
    return count


# ── 小工具 ───────────────────────────────────────────────────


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
