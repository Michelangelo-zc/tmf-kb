"""把附件解析结果渲染成 Markdown，挂到知识库的「附件」目录。

附件不是附属品：客户问「这份申报表怎么填」「哪些文件被批量废止」，
答案往往只在附件里。所以附件和正文一样有 front matter、有稳定路径、
能被 Agent 直接读取：

    knowledge-base/附件/国家税务总局/c5194714-01-全文废止和部分条款废止的税收规范性文件目录.md

父文档的「## 附件」一节链到这些文件，附件文件再链回父文档，两边都不迷路。
"""

from __future__ import annotations

import csv
import posixpath
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, TextIO

import yaml

from ..config import AppConfig
from ..render.markdown import (
    MAX_NAME_BYTES,
    MD_SCHEMA,
    SITE_DIRS,
    _cell,
    _render_table,
    _shorten,
    _truncate_bytes,
)
from ..store import atomic_write_text
from .fetch import AttachmentStore, load_extracted

#: 附件目录名（相对 knowledge-base/）
ATTACHMENT_DIR = "附件"

#: 渲染上限。车型目录这类附件能有几百万字、几千行，全渲染会把知识库撑爆；
#: 提取结果仍完整保存在 sidecar 里，这里只限制交付的 Markdown。
MAX_RENDER_CHARS = 200_000
MAX_RENDER_ROWS = 2000

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")


def attachment_rel_path(
    record: Mapping[str, Any], *, index: int, name: str
) -> str:
    """附件的 Markdown 路径（相对 knowledge-base/）。"""
    source_key = record.get("source") or ""
    site = SITE_DIRS.get(source_key, source_key or "其他来源")
    doc_id = record.get("doc_id") or (record.get("doc_key") or "").split("/")[-1]
    stem = f"{doc_id}-{index:02d}-{_slug(name)}"
    if len(stem.encode("utf-8")) > MAX_NAME_BYTES:
        stem = _truncate_bytes(stem, MAX_NAME_BYTES)
    return f"{ATTACHMENT_DIR}/{site}/{stem}.md"


def _slug(name: str, limit: int = 80) -> str:
    stem = Path(name).stem if Path(name).suffix else name
    stem = _ILLEGAL.sub("", stem)
    stem = _WHITESPACE.sub("", stem).strip("._")
    return (stem or "附件")[:limit]


def render_attachments(
    config: AppConfig,
    records: Mapping[str, dict[str, Any]],
    *,
    paths: Mapping[str, str] | None = None,
    sources: list[str] | None = None,
    out: TextIO | None = None,
) -> int:
    """渲染全部有本地原件的附件。返回写入的文件数。"""
    stream = out or sys.stdout
    store = AttachmentStore(config.paths.attachments_dir)
    paths = paths or {
        key: record.get("md_path") or "" for key, record in records.items()
    }
    wanted: set[str] = set()
    written = 0

    for doc_key in sorted(records):
        record = records[doc_key]
        # 清理名单要覆盖全部源：只渲染 fgk 时不能把 safe 的附件删掉
        for index, item in enumerate(record.get("attachments") or [], start=1):
            if item.get("local_path") or item.get("extract"):
                wanted.add(
                    attachment_rel_path(record, index=index, name=item.get("name") or "")
                )
            wanted.update(item.get("csv_paths") or [])
        if sources and record.get("source") not in sources:
            continue
        entries = record.get("repeal_entries") or []
        for index, item in enumerate(record.get("attachments") or [], start=1):
            if not item.get("local_path") and not item.get("extract"):
                continue
            rel_path = attachment_rel_path(record, index=index, name=item.get("name") or "")
            target = config.paths.kb_dir / rel_path
            extracted = load_extracted(store, item, root=config.paths.root)
            if (item.get("ext") or "").lower() in ("xls", "xlsx") and extracted is not None:
                item["csv_paths"] = write_csv_files(config.paths.kb_dir, rel_path, extracted)
                wanted.update(item["csv_paths"])
            text = render_attachment_md(
                record,
                item,
                index=index,
                rel_path=rel_path,
                parent_rel_path=paths.get(doc_key) or "",
                entries=[e for e in entries if e.get("attachment_index") == index],
                extracted=extracted,
                paths=paths,
            )
            if target.is_file() and target.read_text(encoding="utf-8") == text:
                continue
            atomic_write_text(target, text)
            written += 1

    removed = _remove_stale(config, wanted)
    if written or removed:
        print(
            f"附件：写入 {written} 篇 · 清理 {removed} 篇",
            file=stream,
        )
    return written


def render_attachment_md(
    record: Mapping[str, Any],
    item: Mapping[str, Any],
    *,
    index: int,
    rel_path: str,
    parent_rel_path: str,
    entries: Iterable[Mapping[str, Any]] = (),
    extracted=None,
    paths: Mapping[str, str] | None = None,
) -> str:
    """一份附件的 Markdown。纯函数，便于测试。"""
    entries = list(entries)
    name = item.get("name") or f"附件{index}"
    ext = item.get("ext") or ""
    summary = item.get("extract") or {}

    meta: dict[str, Any] = {
        "md_schema": MD_SCHEMA,
        "id": f"{record.get('doc_key')}#att-{index}",
        "parent_id": record.get("doc_key"),
        "parent_title": record.get("title"),
        "attachment_name": name,
        "source_url": item.get("url"),
        "ext": ext,
        "fetched_at": item.get("fetched_at"),
        "sha256": item.get("sha256"),
        "bytes": item.get("bytes"),
        "extract_method": summary.get("method") or "none",
        "extracted": bool(summary.get("extracted")),
        "pages": summary.get("pages") or 0,
        "chars": summary.get("chars") or 0,
        "tables": summary.get("tables") or 0,
        "rows": summary.get("rows") or 0,
        "catalog_entries": summary.get("catalog_entries") or len(entries),
        "catalog_resolved": summary.get("catalog_resolved") or 0,
        "csv_paths": list(item.get("csv_paths") or []),
        "warnings": list(summary.get("warnings") or []),
        "md_path": rel_path,
    }

    lines = ["---", yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=200).rstrip("\n"), "---", ""]
    lines.append(f"# 附件：{name}")
    lines.append("")

    note = summary.get("note") or ""
    if not summary.get("extracted"):
        lines.append(
            f"> 该附件未提取到可读内容（{ext or '未知格式'}）。"
            "原件已保存并可下载；如需引用其中内容，请人工查阅。"
        )
    else:
        lines.append(
            "> 本文由 tmfkb 从附件自动提取，未经人工编辑；"
            "表格与文字以原件为准。"
        )
    lines.append("")

    links = [f"[原件下载]({item.get('url')})"]
    if parent_rel_path:
        links.append(f"[父文档《{_shorten(record.get('title') or '', 40)}》]({_parent_link(rel_path, parent_rel_path)})")
    lines.append(" · ".join(links))
    lines.append("")

    if note:
        lines.append(f"> {note}")
        lines.append("")

    if extracted is not None and extracted.tables:
        for table_index, table in enumerate(extracted.tables, start=1):
            title = table.name or f"表格 {table_index}"
            rows = table.rows[:MAX_RENDER_ROWS]
            lines.append(f"## {title}（{table.height} 行）")
            lines.append("")
            lines.extend(_render_table(rows))
            if table.height > MAX_RENDER_ROWS:
                lines.append(
                    f"> 表格超过 {MAX_RENDER_ROWS} 行，此处只渲染前 {MAX_RENDER_ROWS} 行；"
                    "完整数据见原件。"
                )
            lines.append("")
        if _has_extra_text(extracted):
            # 指引类文档：表格只是其中一部分，文字正文不能丢
            lines.append("## 正文（文字部分）")
            lines.append("")
            text = extracted.text
            truncated = len(text) > MAX_RENDER_CHARS
            lines.extend(_render_text(text[:MAX_RENDER_CHARS] if truncated else text))
            if truncated:
                lines.append(
                    f"> 正文超过 {MAX_RENDER_CHARS} 字，此处只渲染前 {MAX_RENDER_CHARS} 字；"
                    "完整内容见原件。"
                )
                lines.append("")
    elif extracted is not None and extracted.text.strip():
        lines.append("## 正文")
        lines.append("")
        text = extracted.text
        truncated = len(text) > MAX_RENDER_CHARS
        if truncated:
            text = text[:MAX_RENDER_CHARS]
        lines.extend(_render_text(text))
        if truncated:
            lines.append(
                f"> 正文超过 {MAX_RENDER_CHARS} 字，此处只渲染前 {MAX_RENDER_CHARS} 字；"
                "完整内容见原件。"
            )
            lines.append("")

    if item.get("csv_paths"):
        lines.append("## CSV 数据")
        lines.append("")
        for path in item.get("csv_paths") or []:
            label = posixpath.basename(path)
            link = _relative_link(rel_path, path)
            lines.append(f"- [{label}]({link})")
        lines.append("")

    if entries:
        lines.extend(_render_entries(entries, rel_path=rel_path, paths=paths or {}))

    warnings = list(dict.fromkeys(summary.get("warnings") or []))
    if warnings:
        lines.append("## 抽取说明")
        lines.append("")
        for warning in warnings:
            lines.append(f"- {warning}")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(f"> 附件原件由 tmfkb 缓存 · 抓取时间 {item.get('fetched_at') or ''}")
    lines.append("")
    return "\n".join(lines)


def _has_extra_text(extracted) -> bool:
    """表格之外还有没有值得渲染的文字。

    PDF 的 extract_text 会把表格内容也吐出来，直接渲染会重复；只有当文字量
    明显超过表格单元格总量时，才认为还有正文（例如「指引」的条款说明）。
    """
    if extracted.method not in ("docx", "doc", "pdf"):
        return False
    text = (extracted.text or "").strip()
    if not text:
        return False
    table_chars = sum(
        len(cell)
        for table in extracted.tables
        for row in table.rows
        for cell in row
    )
    return len(text) > max(600, int(table_chars * 0.9))


def _render_text(text: str) -> list[str]:
    """纯文本渲染：保留段落，去掉 PDF 常见的孤立页码行。"""
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        lines.append(line)
        lines.append("")
    return lines


def _render_entries(
    entries: list[Mapping[str, Any]], *, rel_path: str, paths: Mapping[str, str]
) -> list[str]:
    lines = ["## 解析出的废止清单", ""]
    lines.append(f"共 {len(entries)} 条。仅「文号完全一致」或「标题完全一致」才回连，不做相似度猜测。")
    lines.append("")
    lines.append("| 行 | 标题 | 文号 | 范围 | 关联文件 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for entry in entries:
        target = entry.get("target_key") or ""
        target_path = paths.get(target) or ""
        if target:
            label = f"《{_shorten(entry.get('target_title') or target, 40)}》"
            link = f"[{label}]({_relative_link(rel_path, target_path)})" if target_path else label
        else:
            link = "-"
        scope = entry.get("scope") or ("全文" if entry.get("kind") == "full" else "部分")
        lines.append(
            "| "
            + " | ".join(
                [
                    str(entry.get("row") or ""),
                    _cell(_shorten(entry.get("title") or "", 60)),
                    _cell(entry.get("doc_no") or ""),
                    _cell(scope),
                    link,
                ]
            )
            + " |"
        )
    lines.append("")
    return lines


def write_csv_files(kb_dir: Path, rel_md_path: str, extracted) -> list[str]:
    """把 xls/xlsx 的每张表导成 CSV（UTF-8 BOM，Excel 双击不乱码）。"""
    if extracted is None or not extracted.tables:
        return []
    base = rel_md_path[:-3] if rel_md_path.endswith(".md") else rel_md_path
    paths: list[str] = []
    multiple = len(extracted.tables) > 1
    for index, table in enumerate(extracted.tables, start=1):
        rel = f"{base}.csv" if not multiple else f"{base}-{index:02d}.csv"
        target = kb_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            for row in table.rows:
                writer.writerow([(cell or "").replace("\n", " ") for cell in row])
        paths.append(rel)
    return paths


def _parent_link(rel_path: str, parent_rel_path: str) -> str:
    return posixpath.relpath(parent_rel_path, posixpath.dirname(rel_path) or ".")


def _relative_link(from_path: str, to_path: str) -> str:
    return posixpath.relpath(to_path, posixpath.dirname(from_path) or ".")


def _remove_stale(config: AppConfig, keep: set[str]) -> int:
    root = config.paths.kb_dir / ATTACHMENT_DIR
    if not root.is_dir():
        return 0
    removed = 0
    for pattern in ("*.md", "*.csv"):
        for path in root.rglob(pattern):
            rel = path.relative_to(config.paths.kb_dir).as_posix()
            if rel not in keep:
                path.unlink()
                removed += 1
    return removed
