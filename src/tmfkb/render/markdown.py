"""把记录渲染成交付的 Markdown 知识库。

一份文档一个文件，放在 knowledge-base/ 下：

    knowledge-base/国家税务总局/法律/2024-12-25_中华人民共和国增值税法.md

这个产物要同时满足三种消费者：

  · 人 —— 打开就能读，条文是标题，引用的法条是可点的链接
  · git —— 内容改一个字，diff 里就只多一行，便于审阅和追溯
  · Agent —— YAML front matter 可解析；条文有稳定锚点 #art-12，
             可以精确切块、可以沿着「引用/被引用」走关系图

条文级双向索引的链接就写在这里：本文第 3 条引用《增值税法》第 22 条，
两边文件各自都有一行指向对方的 #art-N，谁也不会漏。
"""

from __future__ import annotations

import posixpath
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import yaml

from .. import __version__
from ..adapters import build_adapter
from ..config import AppConfig
from ..errors import TmfkbError
from ..extract.articles import (
    KIND_ARTICLE,
    KIND_CHAPTER,
    ArticleDoc,
    int_to_chinese,
    segment,
)
from ..extract.levels import LEVEL_OTHER, LEVEL_ORDER
from ..extract.structure import KIND_HEADING, KIND_LIST_ITEM, KIND_TABLE, Block
from ..status import BASIS_OFFICIAL, STATUS_VALID
from ..store import RecordStore, atomic_write_text

#: front matter 结构版本。字段改名时靠它做迁移。
MD_SCHEMA = 2

#: 文件名最大字节数（不含 .md）。macOS/Linux 单个文件名上限 255 字节。
MAX_NAME_BYTES = 180

#: 站点目录名。以后加源在这里补一行（或让 adapter 自带 site_dir）。
SITE_DIRS = {
    "fgk": "国家税务总局",
    "safe": "国家外汇管理局",
    "myq": "会计文库",
}

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")
_ANCHOR = re.compile(r"^<a id=\"([^\"]+)\"></a>$")

RELATION_LABELS = {
    "implements": "落实依据",
    "references": "引用",
    "repeals": "废止",
    "amends": "修改",
    "same_doc": "同文异源",
}


@dataclass
class RenderStats:
    records: int = 0
    rendered: int = 0
    unchanged: int = 0
    removed: int = 0
    skipped: int = 0
    failed: int = 0
    cited_links: int = 0
    elapsed_s: float = 0.0
    failures: list[tuple[str, str]] = field(default_factory=list)


def render_all(
    config: AppConfig,
    *,
    sources: list[str] | None = None,
    only_changed: bool = False,
    out: TextIO | None = None,
) -> RenderStats:
    """渲染全部（或指定源的）文档到 knowledge-base/。"""
    stream = out or sys.stdout
    started = time.monotonic()

    records = _load_records(config, sources)
    if not records:
        raise TmfkbError("还没有任何记录。先跑：tmfkb crawl --source <key>")

    adapters = {
        source.key: build_adapter(source) for source in config.sources
    }

    stats = RenderStats(records=len(records))
    paths = _assign_paths(config, records)

    # 附件先算好路径写回记录：父文档的「附件」一节要直接链到本地文件，
    # 不能等附件渲染完再补，否则第一次跑出来的链接全是空的。
    from ..attachments.render import attachment_rel_path

    for record in records.values():
        for index, item in enumerate(record.get("attachments") or [], start=1):
            if item.get("local_path") or item.get("extract"):
                item["md_path"] = attachment_rel_path(
                    record, index=index, name=item.get("name") or ""
                )

    # 反向索引：谁引用了我。渲染每篇时都要查
    cited_by: dict[str, list[dict[str, Any]]] = {}
    for doc_key, record in records.items():
        for ref in record.get("clause_refs") or []:
            target = ref.get("to_key")
            if not target or target not in records:
                continue
            cited_by.setdefault(target, []).append(
                {
                    "from": doc_key,
                    "from_title": record.get("title") or "",
                    "from_article": ref.get("from_article"),
                    "article": ref.get("to_article"),
                    "kind": ref.get("kind"),
                    "quote": ref.get("quote") or "",
                }
            )

    print(f"渲染 {len(records)} 篇 → {_relative(config.paths.kb_dir, config.paths.root)}", file=stream)

    for index, doc_key in enumerate(sorted(records), start=1):
        record = records[doc_key]
        rel_path = paths[doc_key]
        target = config.paths.kb_dir / rel_path
        try:
            blocks = _body_blocks(config, adapters, record)
            text = render_markdown(
                record,
                blocks,
                rel_path=rel_path,
                paths=paths,
                cites=_outgoing(record),
                cited_by=cited_by.get(doc_key, []),
            )
        except Exception as exc:  # noqa: BLE001 —— 单篇失败不该中断整批
            stats.failed += 1
            stats.failures.append((doc_key, f"{type(exc).__name__}: {exc}"))
            print(f"[{index:>4}] 失败：{doc_key} — {exc}", file=stream)
            continue

        if target.is_file() and target.read_text(encoding="utf-8") == text:
            stats.unchanged += 1
            record["md_path"] = rel_path
            continue

        atomic_write_text(target, text)
        stats.rendered += 1
        stats.cited_links += len(_outgoing(record)) + len(cited_by.get(doc_key, []))
        record["md_path"] = rel_path
        print(f"[{index:>4}] {rel_path}", file=stream)

    from ..attachments.render import render_attachments

    render_attachments(config, records, paths=paths, sources=sources, out=stream)

    _sync_md_paths(config, records)
    stats.removed = _remove_stale(config, set(paths.values()))
    stats.elapsed_s = time.monotonic() - started

    print(file=stream)
    print(
        f"完成：写入 {stats.rendered} · 未变 {stats.unchanged} · "
        f"清理旧文件 {stats.removed} · 失败 {stats.failed} · "
        f"条文链接 {stats.cited_links} 条 · 用时 {stats.elapsed_s:.1f}s",
        file=stream,
    )
    for doc_key, reason in stats.failures[:20]:
        print(f"  失败明细：{doc_key} — {reason}", file=stream)
    return stats


# ── 路径 ─────────────────────────────────────────────────────


def relative_md_path(record: dict[str, Any], *, suffix: str = "") -> str:
    source_key = record.get("source") or ""
    site = SITE_DIRS.get(source_key, source_key or "其他来源")
    level = record.get("level") or LEVEL_OTHER
    if level not in LEVEL_ORDER:
        level = LEVEL_OTHER
    return f"{site}/{level}/{build_filename(record, suffix=suffix)}"


def _assign_paths(
    config: AppConfig, records: dict[str, dict[str, Any]]
) -> dict[str, str]:
    """给每篇算出唯一路径。重名时后摄到的补 doc_id（按 doc_key 排序，结果稳定）。"""
    assigned: dict[str, str] = {}
    used: set[str] = set()
    for doc_key in sorted(records):
        record = records[doc_key]
        candidate = relative_md_path(record)
        if candidate in used:
            doc_id = record.get("doc_id") or doc_key.split("/")[-1]
            candidate = relative_md_path(record, suffix=f"_{doc_id}")
        used.add(candidate)
        assigned[doc_key] = candidate
    return assigned


def build_filename(record: dict[str, Any], *, suffix: str = "") -> str:
    """{发布日期}_{标题}.md。文件名只求可读、唯一、跨平台安全。"""
    date = record.get("issue_date") or "无日期"
    title = record.get("title") or "无标题"
    stem = f"{date}_{title}{suffix}"
    stem = _ILLEGAL.sub("", stem)
    stem = _WHITESPACE.sub("", stem).strip("._")

    if len(stem.encode("utf-8")) > MAX_NAME_BYTES:
        doc_id = (record.get("doc_id") or "").strip()
        tail = f"_{doc_id}" if doc_id and not stem.endswith(doc_id) else ""
        budget = MAX_NAME_BYTES - len(tail.encode("utf-8"))
        stem = _truncate_bytes(stem, budget) + tail

    return stem + ".md"


def _truncate_bytes(text: str, limit: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    return encoded[:limit].decode("utf-8", errors="ignore")


# ── 渲染 ─────────────────────────────────────────────────────


def render_markdown(
    record: dict[str, Any],
    blocks: list[Block],
    *,
    rel_path: str,
    paths: dict[str, str],
    cites: list[dict[str, Any]] | None = None,
    cited_by: list[dict[str, Any]] | None = None,
) -> str:
    """把一条记录渲染成完整的 Markdown 文本。纯函数，便于测试。"""
    cites = cites or []
    cited_by = cited_by or []

    lines: list[str] = []
    lines.extend(_front_matter(record, rel_path, cites, cited_by))

    title = (record.get("title") or "（无标题）").strip()
    lines.append(f"# {title}")
    lines.append("")

    summary = (record.get("summary") or "").strip()
    if summary:
        lines.append(f"> {summary}")
        lines.append("")

    lines.extend(_status_line(record))

    artdoc = segment(blocks)
    lines.extend(_render_body(artdoc, cites, cited_by, rel_path, paths))

    lines.extend(_render_cites(cites, rel_path, paths, cited=False))
    lines.extend(_render_cites(cited_by, rel_path, paths, cited=True))
    lines.extend(_render_changes(record))
    lines.extend(_render_repeals(record, rel_path, paths))
    lines.extend(_render_attachments(record, rel_path))
    lines.extend(_render_notes(record))

    url = record.get("url", "")
    lines.append("---")
    lines.append("")
    lines.append(
        f"> 本文档由 tmfkb 从官方页面自动转换，正文未经人工编辑。"
        f"原始页面：[{url}]({url})"
    )
    lines.append(
        f"> 抓取时间 {record.get('fetched_at', '')} · 生成工具 tmfkb {__version__} · "
        f"字段版本 {MD_SCHEMA}"
    )
    lines.append("")

    return "\n".join(lines)


def _status_line(record: dict[str, Any]) -> list[str]:
    status = record.get("status") or ""
    if not status:
        return []
    basis = record.get("status_basis") or ""
    as_of = record.get("status_as_of") or ""
    parts = [f"**状态**：{status}"]
    if basis:
        parts.append(f"（{basis}，截至 {as_of}）")
    if record.get("level"):
        parts.append(f" · **层级**：{record['level']}")
    if record.get("doc_no"):
        parts.append(f" · **文号**：{record['doc_no']}")
    if record.get("effective_date"):
        parts.append(f" · **生效**：{record['effective_date']}")
    if record.get("expire_date"):
        parts.append(f" · **失效**：{record['expire_date']}")
    return [" ".join(parts), ""]


def _render_body(
    artdoc: ArticleDoc,
    cites: list[dict[str, Any]],
    cited_by: list[dict[str, Any]],
    rel_path: str,
    paths: dict[str, str],
) -> list[str]:
    lines: list[str] = []

    if not artdoc.has_structure:
        blocks = [block for section in artdoc.sections for block in section.blocks]
        lines.extend(_render_blocks(blocks))
        return lines

    lines.append("## 正文")
    lines.append("")

    for section in artdoc.sections:
        if section.kind == KIND_CHAPTER:
            lines.append(f'<a id="{section.anchor}"></a>')
            lines.append(f"## {section.label}")
            lines.append("")
            continue

        if section.kind == KIND_ARTICLE:
            lines.append(f'<a id="{section.anchor}"></a>')
            lines.append(f"#### {section.label}")
            lines.append("")

        lines.extend(_render_blocks(list(section.blocks)))

        if section.kind == KIND_ARTICLE:
            refs = _article_refs(section.number, cites, cited_by, rel_path, paths)
            if refs:
                lines.append(f"> {refs}")
                lines.append("")

    return lines


def _article_refs(
    number: int | None,
    cites: list[dict[str, Any]],
    cited_by: list[dict[str, Any]],
    rel_path: str,
    paths: dict[str, str],
) -> str:
    if number is None:
        return ""
    outgoing = [ref for ref in cites if ref.get("from_article") == number]
    incoming = [ref for ref in cited_by if ref.get("article") == number]
    parts: list[str] = []
    if outgoing:
        links = "；".join(_ref_link(ref, rel_path, paths, cited=False) for ref in outgoing)
        parts.append(f"**引用**：{links}")
    if incoming:
        links = "；".join(_ref_link(ref, rel_path, paths, cited=True) for ref in incoming)
        parts.append(f"**被引用**：{links}")
    return " · ".join(parts)


def _ref_link(
    ref: dict[str, Any], rel_path: str, paths: dict[str, str], *, cited: bool
) -> str:
    if cited:
        target_key = ref.get("from")
        title = ref.get("from_title") or target_key
        article = ref.get("from_article")
    else:
        target_key = ref.get("to")
        title = ref.get("to_title") or target_key
        article = ref.get("article")

    target_path = paths.get(target_key or "")
    label = (
        f"《{title}》第{int_to_chinese(int(article))}条" if article else f"《{title}》"
    )
    if not target_path:
        return label
    href = _relative_link(rel_path, target_path) + (f"#art-{article}" if article else "")
    return f"[{label}]({href})"


def _render_cites(
    refs: list[dict[str, Any]],
    rel_path: str,
    paths: dict[str, str],
    *,
    cited: bool,
) -> list[str]:
    if not refs:
        return []
    heading = "## 被其他文件引用" if cited else "## 本文引用条文"
    lines = [heading, "", "| 出处条文 | 对方文件 | 对方条文 | 类型 | 原文 |", "| --- | --- | --- | --- | --- |"]
    for ref in refs:
        if cited:
            own_article = ref.get("article")
            other = ref.get("from_title") or ref.get("from")
            other_article = ref.get("from_article")
        else:
            own_article = ref.get("from_article")
            other = ref.get("to_title") or ref.get("to")
            other_article = ref.get("article")
        link = _ref_link(ref, rel_path, paths, cited=cited)
        lines.append(
            "| "
            + " | ".join(
                [
                    _cell(f"第{int_to_chinese(int(own_article))}条" if own_article else "全文"),
                    _cell(link),
                    _cell(f"第{int_to_chinese(int(other_article))}条" if other_article else "-"),
                    _cell(ref.get("kind") or ""),
                    _cell(_shorten(ref.get("quote") or "", 80)),
                ]
            )
            + " |"
        )
    lines.append("")
    return lines


def _render_changes(record: dict[str, Any]) -> list[str]:
    changes = record.get("changes") or []
    notes = (record.get("notes") or "").strip()
    if not changes and not notes:
        return []

    lines = ["## 变更沿革", ""]
    if changes:
        lines.append("| 日期 | 事件 | 依据文件 | 原文 |")
        lines.append("| --- | --- | --- | --- |")
        for change in changes:
            by = change.get("by") or ""
            title = change.get("by_title") or by
            lines.append(
                "| "
                + " | ".join(
                    [
                        _cell(change.get("date") or "-"),
                        _cell(change.get("event") or ""),
                        _cell(f"《{title}》" if title else "-"),
                        _cell(_shorten(change.get("evidence") or "", 80)),
                    ]
                )
                + " |"
            )
        lines.append("")
    if notes:
        lines.append(f"> 官方注释：{notes}")
        lines.append("")
    return lines


def _render_repeals(
    record: dict[str, Any], rel_path: str, paths: dict[str, str]
) -> list[str]:
    """公告附件里的废止清单：逐条列出，能回连的直接给链接。"""
    entries = record.get("repeal_entries") or []
    if not entries:
        return []
    resolved = sum(1 for entry in entries if entry.get("target_key"))
    lines = [
        "## 附件废止清单",
        "",
        f"从附件中解析出 **{len(entries)}** 条，回连到库内文件 **{resolved}** 条"
        "（只认文号或标题完全一致，不做相似度猜测）。",
        "",
        "| 行 | 标题 | 文号 | 范围 | 被废止文件 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for entry in entries:
        target = entry.get("target_key") or ""
        target_path = paths.get(target) or ""
        label = f"《{_shorten(entry.get('target_title') or target, 40)}》"
        if target_path:
            link = f"[{label}]({_relative_link(rel_path, target_path)})"
        elif target:
            link = label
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


def _render_attachments(record: dict[str, Any], rel_path: str) -> list[str]:
    attachments = record.get("attachments") or []
    if not attachments:
        return []
    lines = ["## 附件", ""]
    for item in attachments:
        name = item.get("name") or item.get("url", "")
        ext = item.get("ext", "")
        suffix = f"（{ext}）" if ext else ""
        detail = item.get("extract") or {}
        if item.get("md_path"):
            kind = detail.get("kind")
            if detail.get("extracted"):
                note = "已提取"
            elif kind in ("archive", "binary"):
                note = "原件已保存（未解析）"
            else:
                note = "未提取"
            if detail.get("catalog_entries"):
                note += f"，解析出 {detail['catalog_entries']} 条废止清单"
            if item.get("csv_paths"):
                note += f"，CSV {len(item['csv_paths'])} 份"
            link = _relative_link(rel_path, item["md_path"])
            lines.append(
                f"- [{name}]({link}){suffix} · {note} · [原件]({item.get('url', '')})"
            )
        else:
            lines.append(f"- [{name}]({item.get('url', '')}){suffix}")
    lines.append("")
    return lines


def _render_notes(record: dict[str, Any]) -> list[str]:
    warnings = list(record.get("warnings") or [])
    reasons = (record.get("quality") or {}).get("reasons") or []
    if not warnings and not (record.get("review") and reasons):
        return []
    lines = ["## 抽取说明", ""]
    for warning in warnings:
        lines.append(f"- {warning}")
    if record.get("review") and reasons:
        lines.append(f"- 质量分 {(record.get('quality') or {}).get('score')}，请人工复核")
        for reason in reasons:
            lines.append(f"- {reason}")
    lines.append("")
    return lines


def _front_matter(
    record: dict[str, Any],
    rel_path: str,
    cites: list[dict[str, Any]],
    cited_by: list[dict[str, Any]],
) -> list[str]:
    meta: dict[str, Any] = {
        "md_schema": MD_SCHEMA,
        "id": record.get("doc_key"),
        "title": record.get("title"),
        "source": _source_name(record),
        "source_key": record.get("source"),
        "source_url": record.get("url"),
        "fetched_at": record.get("fetched_at"),
        "status": record.get("status"),
        "status_basis": record.get("status_basis"),
        "status_as_of": record.get("status_as_of"),
        "level": record.get("level"),
        "level_basis": record.get("level_basis"),
        "doc_type": record.get("doc_type"),
        "doc_no": record.get("doc_no"),
        "doc_no_norm": record.get("doc_no_norm"),
        "issuing_orgs": record.get("orgs") or [],
        "issue_date": record.get("issue_date"),
        "effective_date": record.get("effective_date"),
        "expire_date": record.get("expire_date"),
        "repealed_by": record.get("repealed_by"),
        "amended_by": record.get("amended_by") or [],
        "tax_types": record.get("tax_types") or [],
        "region": "全国",
        "summary": record.get("summary") or None,
        "article_count": record.get("article_count") or 0,
        "attachments": [
            {
                "name": item.get("name"),
                "url": item.get("url"),
                "ext": item.get("ext"),
                "md_path": item.get("md_path"),
                "extracted": (item.get("extract") or {}).get("extracted"),
                "method": (item.get("extract") or {}).get("method"),
                "catalog_entries": (item.get("extract") or {}).get("catalog_entries"),
                "csv_paths": list(item.get("csv_paths") or []),
            }
            for item in record.get("attachments") or []
        ],
        "cites": [_compact_ref(ref, cited=False) for ref in cites],
        "cited_by": [_compact_ref(ref, cited=True) for ref in cited_by],
        "changes": [
            {
                "date": change.get("date"),
                "event": change.get("event"),
                "by": change.get("by"),
                "by_title": change.get("by_title"),
            }
            for change in record.get("changes") or []
        ],
        "md_path": rel_path,
        "content_sha256": record.get("content_sha256"),
        "body_chars": record.get("body_chars"),
        "quality": (record.get("quality") or {}).get("score"),
        "review": bool(record.get("review")),
        "warnings": record.get("warnings") or [],
    }
    dumped = yaml.safe_dump(
        meta, allow_unicode=True, sort_keys=False, default_flow_style=False, width=200
    )
    return ["---", dumped.rstrip("\n"), "---", ""]


def _compact_ref(ref: dict[str, Any], *, cited: bool) -> dict[str, Any]:
    if cited:
        return {
            "from": ref.get("from"),
            "from_title": ref.get("from_title"),
            "from_article": ref.get("from_article"),
            "article": ref.get("article"),
            "kind": ref.get("kind"),
            "quote": _shorten(ref.get("quote") or "", 120),
        }
    return {
        "to": ref.get("to"),
        "to_title": ref.get("to_title"),
        "article": ref.get("article"),
        "from_article": ref.get("from_article"),
        "kind": ref.get("kind"),
        "quote": _shorten(ref.get("quote") or "", 120),
    }


def _source_name(record: dict[str, Any]) -> str:
    return SITE_DIRS.get(record.get("source") or "", record.get("source") or "")


def _render_blocks(blocks: list[Block]) -> list[str]:
    lines: list[str] = []
    for block in blocks:
        if block.kind == KIND_HEADING:
            level = max(3, min(block.level + 2, 6))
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


def _shorten(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _outgoing(record: dict[str, Any]) -> list[dict[str, Any]]:
    """把记录里的 clause_refs 转成渲染用的形状。

    记录里存的是 to_key/to_article（贴数据库列名），渲染层对外用
    to/article（贴 front matter 字段名），在这里转一次，免得两处混用。
    """
    out: list[dict[str, Any]] = []
    for ref in record.get("clause_refs") or []:
        if not ref.get("resolved"):
            continue
        out.append(
            {
                "to": ref.get("to_key"),
                "to_title": ref.get("to_title"),
                "article": ref.get("to_article"),
                "from_article": ref.get("from_article"),
                "kind": ref.get("kind"),
                "quote": ref.get("quote"),
            }
        )
    return out


# ── 读记录 ───────────────────────────────────────────────────


def _load_records(
    config: AppConfig, sources: list[str] | None
) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    known = {source.key for source in config.sources}
    keys = sources or [
        path.stem
        for path in sorted(config.paths.records_dir.glob("*.jsonl"))
        if path.stem in known
    ]
    for key in keys:
        path = config.paths.records_dir / f"{key}.jsonl"
        if not path.is_file():
            continue
        records.update(RecordStore(path).load())
    return records


def _body_blocks(
    config: AppConfig, adapters: dict[str, Any], record: dict[str, Any]
) -> list[Block]:
    adapter = adapters.get(record.get("source") or "")
    if adapter is None:
        raise TmfkbError(f"未知数据源：{record.get('source')}")
    detail = _resolve(config, record.get("detail_path"))
    if detail is not None and detail.is_file():
        return adapter.detail_blocks(detail.read_text(encoding="utf-8"))
    raw = _resolve(config, record.get("raw_path"))
    if raw is None or not raw.is_file():
        raise FileNotFoundError(f"原始页面缺失：{record.get('raw_path')}")
    return adapter.body_blocks(raw.read_text(encoding="utf-8"))


def _sync_md_paths(config: AppConfig, records: dict[str, dict[str, Any]]) -> None:
    by_source: dict[str, list[dict[str, Any]]] = {}
    for record in records.values():
        by_source.setdefault(record.get("source") or "", []).append(record)
    for source_key, items in by_source.items():
        path = config.paths.records_dir / f"{source_key}.jsonl"
        if path.is_file():
            RecordStore(path).upsert(items)


def _remove_stale(config: AppConfig, keep: set[str]) -> int:
    """删掉 knowledge-base 里已不再对应任何记录的文件（改名/下架的残留）。"""
    root = config.paths.kb_dir
    if not root.is_dir():
        return 0
    removed = 0
    for path in root.rglob("*.md"):
        rel = path.relative_to(root).as_posix()
        if rel == "README.md" or rel.startswith("索引/") or rel.startswith("附件/"):
            continue
        if rel not in keep:
            path.unlink()
            removed += 1
    return removed


def _relative_link(from_path: str, to_path: str) -> str:
    return posixpath.relpath(to_path, posixpath.dirname(from_path) or ".")


def _resolve(config: AppConfig, value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else config.paths.root / path


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)
