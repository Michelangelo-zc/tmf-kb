"""生成 knowledge-base/索引/ 下的导航文件。

知识库一旦上千篇，散在 7 个层级目录里就没法看了。所以另外生成一套索引：

    全部文件.csv    机读总表（Agent、Excel、脚本都用它）
    全部文件.md     按来源 → 层级分组的可点目录
    按税种.md       按业务领域找文件
    按状态.md       现行有效 / 已废止 / 尚未生效分开列
    条文引用.csv    条文级双向引用的完整明细
    条文引用.md     引用最多的文件、以及还没解析出来的引用
    附件索引.csv    每个附件的提取状态与本地路径
    废止清单.csv    从附件里解析出的逐条废止记录（含回连结果）
    废止清单.md     废止清单的覆盖情况与未回连条目

索引是**派生数据**，随时可以由 `tmfkb index` 重建，不进人工维护。
"""

from __future__ import annotations

import csv
import io
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, TextIO

from .config import AppConfig
from .extract.levels import LEVEL_ORDER, sort_key as level_sort_key
from .extract.taxonomy import GROUP_ORDER, group_of
from .render.markdown import SITE_DIRS
from .status import STATUS_ORDER
from .store import RecordStore, atomic_write_text

CLAUSE_COLUMNS = (
    "from_id",
    "from_title",
    "from_md_link",
    "from_article",
    "to_id",
    "to_title",
    "to_md_link",
    "to_article",
    "kind",
    "quote",
)

ATTACHMENT_COLUMNS = (
    "doc_id",
    "doc_title",
    "name",
    "ext",
    "url",
    "md_path",
    "md_link",
    "csv_links",
    "extracted",
    "method",
    "chars",
    "tables",
    "rows",
    "catalog_entries",
    "bytes",
    "sha256",
)

REPEAL_COLUMNS = (
    "from_id",
    "from_title",
    "from_md_link",
    "attachment",
    "row",
    "title",
    "doc_no",
    "scope",
    "kind",
    "articles",
    "target_id",
    "target_title",
    "target_md_link",
    "match",
    "confidence",
)

CATALOG_COLUMNS = (
    "id",
    "title",
    "doc_no",
    "level",
    "doc_type",
    "status",
    "status_basis",
    "issue_date",
    "effective_date",
    "expire_date",
    "tax_types",
    "source",
    "source_url",
    "md_path",
    "md_link",
    "cites",
    "cited_by",
    "article_count",
    "body_chars",
    "attachments",
    "attachments_extracted",
    "repeal_entries",
    "review",
)


@dataclass
class CatalogStats:
    documents: int = 0
    clause_refs: int = 0
    unresolved: int = 0
    attachments: int = 0
    repeal_entries: int = 0
    repeal_resolved: int = 0
    files: list[Path] = field(default_factory=list)
    elapsed_s: float = 0.0


def build_catalog(config: AppConfig, *, out: TextIO | None = None) -> CatalogStats:
    stream = out or sys.stdout
    records = _load_records(config)
    if not records:
        from .errors import TmfkbError

        raise TmfkbError("还没有任何记录，无法生成索引")

    cited_by = _reverse_refs(records)
    index_dir = config.paths.kb_index_dir
    stats = CatalogStats(documents=len(records))
    stats.attachments = sum(len(r.get("attachments") or []) for r in records.values())

    rows = [_row(record, cited_by) for _, record in sorted(records.items())]
    stats.files.append(_write_csv(index_dir / "全部文件.csv", rows))

    md = _render_all_md(rows)
    stats.files.append(_write(index_dir / "全部文件.md", md))

    stats.files.append(
        _write(index_dir / "按税种.md", _render_by_tax(rows, records))
    )
    stats.files.append(
        _write(index_dir / "按状态.md", _render_by_status(rows, records))
    )

    refs = _clause_rows(records)
    stats.clause_refs = len(refs)
    stats.unresolved = sum(
        1
        for record in records.values()
        for ref in record.get("clause_refs") or []
        if not ref.get("resolved")
    )
    stats.files.append(
        _write_csv(index_dir / "条文引用.csv", refs, fieldnames=CLAUSE_COLUMNS)
    )
    stats.files.append(
        _write(index_dir / "条文引用.md", _render_refs_md(refs, records))
    )

    attachment_rows = _attachment_rows(records)
    stats.files.append(
        _write_csv(index_dir / "附件索引.csv", attachment_rows, fieldnames=ATTACHMENT_COLUMNS)
    )
    repeal_rows = _repeal_rows(records)
    stats.repeal_entries = len(repeal_rows)
    stats.repeal_resolved = sum(1 for row in repeal_rows if row["target_id"])
    stats.files.append(
        _write_csv(index_dir / "废止清单.csv", repeal_rows, fieldnames=REPEAL_COLUMNS)
    )
    stats.files.append(
        _write(index_dir / "废止清单.md", _render_repeals_md(repeal_rows, records))
    )
    stats.files.append(_write(index_dir / "README.md", _render_index_readme()))

    print(
        f"索引：{stats.documents} 篇 · 条文引用 {stats.clause_refs} 条"
        f"（未解析 {stats.unresolved} 条）· 附件 {stats.attachments} 个"
        f" · 废止清单 {stats.repeal_entries} 条（回连 {stats.repeal_resolved}）"
        f"→ {_relative(index_dir, config.paths.root)}",
        file=stream,
    )
    for path in stats.files:
        print(f"  {path.name}", file=stream)
    return stats


# ── 读记录 ───────────────────────────────────────────────────


def _load_records(config: AppConfig) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    known = {source.key for source in config.sources}
    for path in sorted(config.paths.records_dir.glob("*.jsonl")):
        if path.stat().st_size and path.stem in known:
            records.update(RecordStore(path).load())
    return records


def _reverse_refs(records: dict[str, dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for record in records.values():
        for ref in record.get("clause_refs") or []:
            target = ref.get("to_key")
            if ref.get("resolved") and target:
                counts[target] = counts.get(target, 0) + 1
    return counts


def _row(record: dict[str, Any], cited_by: dict[str, int]) -> dict[str, Any]:
    return {
        "id": record.get("doc_key") or "",
        "title": record.get("title") or "",
        "doc_no": record.get("doc_no") or "",
        "level": record.get("level") or "",
        "doc_type": record.get("doc_type") or "",
        "status": record.get("status") or "",
        "status_basis": record.get("status_basis") or "",
        "issue_date": record.get("issue_date") or "",
        "effective_date": record.get("effective_date") or "",
        "expire_date": record.get("expire_date") or "",
        "tax_types": "、".join(record.get("tax_types") or []),
        "source": SITE_DIRS.get(record.get("source") or "", record.get("source") or ""),
        "source_url": record.get("url") or "",
        "md_path": record.get("md_path") or "",
        "md_link": _md_link(record),
        "cites": len([r for r in record.get("clause_refs") or [] if r.get("resolved")]),
        "cited_by": cited_by.get(record.get("doc_key") or "", 0),
        "article_count": record.get("article_count") or 0,
        "body_chars": record.get("body_chars") or 0,
        "attachments": len(record.get("attachments") or []),
        "attachments_extracted": sum(
            1
            for item in record.get("attachments") or []
            if (item.get("extract") or {}).get("extracted")
        ),
        "repeal_entries": len(
            [e for e in record.get("repeal_entries") or [] if e.get("target_key")]
        ),
        "review": "是" if record.get("review") else "",
    }


# ── 全部文件 ─────────────────────────────────────────────────


def _render_all_md(rows: list[dict[str, Any]]) -> str:
    lines = [
        "# 全部文件",
        "",
        f"共 {len(rows)} 篇。按来源、效力层级分组；标题可点，直达对应 Markdown。",
        "",
    ]
    for site in SITE_DIRS.values():
        site_rows = [row for row in rows if row["source"] == site]
        if not site_rows:
            continue
        lines.append(f"## {site}（{len(site_rows)} 篇）")
        lines.append("")
        for level in LEVEL_ORDER:
            level_rows = [row for row in site_rows if row["level"] == level]
            if not level_rows:
                continue
            lines.append(f"### {level}（{len(level_rows)} 篇）")
            lines.append("")
            lines.append("| 发布日期 | 标题 | 文号 | 状态 |")
            lines.append("| --- | --- | --- | --- |")
            for row in sorted(level_rows, key=lambda r: (r["issue_date"], r["title"])):
                lines.append(
                    f"| {row['issue_date'] or '-'} | [{_cell(row['title'])}]({_link(row)}) "
                    f"| {_cell(row['doc_no'] or '-')} | {_cell(row['status'] or '-')} |"
                )
            lines.append("")
    return "\n".join(lines)


# ── 按税种 ───────────────────────────────────────────────────


def _render_by_tax(
    rows: list[dict[str, Any]], records: dict[str, dict[str, Any]]
) -> str:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        record = records.get(row["id"]) or {}
        tags = record.get("tax_types") or []
        groups.setdefault(group_of(tags), []).append(row)

    lines = ["# 按业务领域", "", f"共 {len(rows)} 篇。一份文件可能挂多个领域，这里按主领域归类。", ""]
    ordered = [tag for tag in GROUP_ORDER if tag in groups]
    ordered += sorted(tag for tag in groups if tag not in GROUP_ORDER)
    for tag in ordered:
        items = groups[tag]
        lines.append(f"## {tag}（{len(items)} 篇）")
        lines.append("")
        for row in sorted(items, key=lambda r: (r["issue_date"], r["title"]), reverse=True):
            lines.append(
                f"- {row['issue_date'] or '-'} [{_cell(row['title'])}]({_link(row)})"
                f" · {row['level']} · {row['status'] or '-'}"
            )
        lines.append("")
    return "\n".join(lines)


# ── 按状态 ───────────────────────────────────────────────────


def _render_by_status(
    rows: list[dict[str, Any]], records: dict[str, dict[str, Any]]
) -> str:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row["status"] or "未知", []).append(row)

    lines = [
        "# 按效力状态",
        "",
        "状态为「官方标注」的以官网为准；「推定」的写法见每篇 head 里的 "
        "`status_basis` 与 `status_as_of`（截至哪天）。",
        "",
    ]
    ordered = [status for status in STATUS_ORDER if status in groups]
    ordered += sorted(status for status in groups if status not in STATUS_ORDER)
    for status in ordered:
        items = groups[status]
        lines.append(f"## {status}（{len(items)} 篇）")
        lines.append("")
        for row in sorted(items, key=lambda r: (r["issue_date"], r["title"]), reverse=True):
            lines.append(
                f"- [{_cell(row['title'])}]({_link(row)}) · {row['issue_date'] or '-'}"
                f" · {row['status_basis'] or '-'}"
            )
        lines.append("")
    return "\n".join(lines)


# ── 条文引用 ─────────────────────────────────────────────────


def _clause_rows(records: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    paths = {key: record.get("md_path") or "" for key, record in records.items()}
    for doc_key, record in sorted(records.items()):
        for ref in record.get("clause_refs") or []:
            if not ref.get("resolved"):
                continue
            rows.append(
                {
                    "from_id": doc_key,
                    "from_title": record.get("title") or "",
                    "from_md_link": _kb_link(paths.get(doc_key)),
                    "from_article": ref.get("from_article") or "",
                    "to_id": ref.get("to_key") or "",
                    "to_title": ref.get("to_title") or "",
                    "to_md_link": _kb_link(paths.get(ref.get("to_key") or "")),
                    "to_article": ref.get("to_article") or "",
                    "kind": ref.get("kind") or "",
                    "quote": ref.get("quote") or "",
                }
            )
    return rows


def _render_refs_md(
    refs: list[dict[str, Any]], records: dict[str, dict[str, Any]]
) -> str:
    by_target: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for row in refs:
        by_target[row["to_id"]] = by_target.get(row["to_id"], 0) + 1
        by_source[row["from_id"]] = by_source.get(row["from_id"], 0) + 1

    lines = [
        "# 条文引用",
        "",
        f"共 {len(refs)} 条已解析的条文级引用。完整明细见 `条文引用.csv`。",
        "",
        "每条引用在两边文件里都各写一行（A 的「引用」与 B 的「被引用」），",
        "链接直接跳到对方的 `#art-N` 锚点。",
        "",
        "## 被引用最多的文件",
        "",
        "| 文件 | 被引条数 |",
        "| --- | --- |",
    ]
    for doc_key, count in sorted(by_target.items(), key=lambda item: -item[1])[:30]:
        record = records.get(doc_key) or {}
        lines.append(f"| [{_cell(record.get('title') or doc_key)}]({_md_link(record)}) | {count} |")
    lines.append("")

    lines.extend(
        [
            "## 引用他文最多的文件",
            "",
            "| 文件 | 引用条数 |",
            "| --- | --- |",
        ]
    )
    for doc_key, count in sorted(by_source.items(), key=lambda item: -item[1])[:30]:
        record = records.get(doc_key) or {}
        lines.append(f"| [{_cell(record.get('title') or doc_key)}]({_md_link(record)}) | {count} |")
    lines.append("")

    unresolved = _unresolved_rank(records)
    lines.extend(["## 未解析引用 Top 30", "", "| 原文写法 | 次数 |", "| --- | --- |"])
    for law, count in unresolved[:30]:
        lines.append(f"| {_cell(law)} | {count} |")
    lines.append("")
    lines.append(
        "> 未解析通常是简称没登记。补 `config/aliases.yaml` 后重跑 `tmfkb analyze` 即可。"
    )
    lines.append("")
    return "\n".join(lines)


def _unresolved_rank(records: dict[str, dict[str, Any]]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for record in records.values():
        for ref in record.get("clause_refs") or []:
            if ref.get("resolved"):
                continue
            law = ref.get("to_title_raw") or ""
            if law:
                counts[law] = counts.get(law, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def _render_index_readme() -> str:
    return """# 索引使用说明

本目录是 `tmfkb catalog` 生成的派生索引，随时可以重建，不要手工编辑。

## 文件

| 文件 | 用途 |
| --- | --- |
| `全部文件.csv` | 全部文档的机读总表 |
| `全部文件.md` | 按来源、效力层级分组的可点目录 |
| `按税种.md` / `按状态.md` | 按业务领域 / 效力状态找文件 |
| `条文引用.csv` / `条文引用.md` | 条文级双向引用明细 |
| `附件索引.csv` | 每个附件的提取状态、CSV、Markdown 路径 |
| `废止清单.csv` / `废止清单.md` | 附件里解析出的逐条废止记录 |
| `更新记录.md` | 每周更新日记 |

## 路径怎么拼

CSV 里有两套路径：

- `md_path`：相对 `knowledge-base/`，如 `国家税务总局/规范性文件/a.md`；
- `md_link`：相对**本目录**，如 `../国家税务总局/规范性文件/a.md`。

从本目录打开 CSV 时，用 `md_link` 直接拼接即可找到文件；
脚本以知识库根为基准时用 `md_path`。附件另有 `csv_links`，
废止清单/条文引用另有 `from_md_link`、`target_md_link`。

## 给 Agent 的读法

1. 先读 `全部文件.csv` 的 `title` / `doc_no` / `status` / `tax_types` 做筛选；
2. 用 `md_link` 打开目标 Markdown，front matter 里有 `id`、`source_url`、`cites`、`cited_by`；
3. 需要附件时查 `附件索引.csv`，用 `doc_id` 关联父文档；
4. 判断某文件是否被废止，查 `废止清单.csv` 的 `target_id`。
"""


def _attachment_rows(records: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for doc_key, record in sorted(records.items()):
        for item in record.get("attachments") or []:
            detail = item.get("extract") or {}
            rows.append(
                {
                    "doc_id": doc_key,
                    "doc_title": record.get("title") or "",
                    "name": item.get("name") or "",
                    "ext": item.get("ext") or "",
                    "url": item.get("url") or "",
                    "md_path": item.get("md_path") or "",
                    "md_link": _kb_link(item.get("md_path")),
                    "csv_links": " ".join(_kb_link(path) for path in item.get("csv_paths") or []),
                    "extracted": "是" if detail.get("extracted") else "",
                    "method": detail.get("method") or "",
                    "chars": detail.get("chars") or 0,
                    "tables": detail.get("tables") or 0,
                    "rows": detail.get("rows") or 0,
                    "catalog_entries": detail.get("catalog_entries") or 0,
                    "bytes": item.get("bytes") or 0,
                    "sha256": item.get("sha256") or "",
                }
            )
    return rows


def _repeal_rows(records: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    paths = {key: record.get("md_path") or "" for key, record in records.items()}
    for doc_key, record in sorted(records.items()):
        for entry in record.get("repeal_entries") or []:
            rows.append(
                {
                    "from_id": doc_key,
                    "from_title": record.get("title") or "",
                    "from_md_link": _kb_link(paths.get(doc_key)),
                    "attachment": entry.get("attachment_name") or "",
                    "row": entry.get("row") or "",
                    "title": entry.get("title") or "",
                    "doc_no": entry.get("doc_no") or "",
                    "scope": entry.get("scope") or "",
                    "kind": entry.get("kind") or "",
                    "articles": "、".join(str(a) for a in entry.get("articles") or []),
                    "target_id": entry.get("target_key") or "",
                    "target_title": entry.get("target_title") or "",
                    "target_md_link": _kb_link(paths.get(entry.get("target_key") or "")),
                    "match": entry.get("match") or "",
                    "confidence": entry.get("confidence") or "",
                }
            )
    return rows


def _render_repeals_md(
    rows: list[dict[str, Any]], records: dict[str, dict[str, Any]]
) -> str:
    resolved = [row for row in rows if row["target_id"]]
    by_source: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_source.setdefault(row["from_id"].split("/")[0], []).append(row)

    lines = [
        "# 附件废止清单",
        "",
        f"从附件中解析出 **{len(rows)}** 条废止记录，回连到库内文件 **{len(resolved)}** 条。",
        "",
        "回连只认「文号完全一致」或「标题完全一致」，不做相似度猜测；"
        "未回连的多是库里没有收录的老文件。完整明细见 `废止清单.csv`。",
        "",
        "## 按来源",
        "",
        "| 来源 | 条目 | 回连 |",
        "| --- | --- | --- |",
    ]
    for source, items in sorted(by_source.items()):
        hit = sum(1 for item in items if item["target_id"])
        lines.append(f"| {source} | {len(items)} | {hit} |")
    lines.append("")

    lines.extend(
        [
            "## 清单最多的公告",
            "",
            "| 公告 | 条目 | 回连 |",
            "| --- | --- | --- |",
        ]
    )
    per_doc: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        per_doc.setdefault(row["from_id"], []).append(row)
    for doc_key, items in sorted(per_doc.items(), key=lambda kv: -len(kv[1]))[:20]:
        record = records.get(doc_key) or {}
        hit = sum(1 for item in items if item["target_id"])
        lines.append(
            f"| [{_cell(record.get('title') or doc_key)}]({_md_link(record)}) | "
            f"{len(items)} | {hit} |"
        )
    lines.append("")

    unresolved = [row for row in rows if not row["target_id"]]
    if unresolved:
        lines.extend(
            [
                "## 未回连条目（前 50 条）",
                "",
                "| 公告 | 标题 | 文号 |",
                "| --- | --- | --- |",
            ]
        )
        for row in unresolved[:50]:
            lines.append(
                f"| {_cell(_short(row['from_title']))} | {_cell(_short(row['title']))} | "
                f"{_cell(row['doc_no'] or '-')} |"
            )
        lines.append("")
    return "\n".join(lines)


def _short(text: str, limit: int = 40) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ── 写文件 ───────────────────────────────────────────────────


def _write_csv(
    path: Path,
    rows: Iterable[dict[str, Any]],
    *,
    fieldnames: tuple[str, ...] = CATALOG_COLUMNS,
) -> Path:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    # utf-8-sig：带 BOM，Excel 双击打开中文不乱码
    atomic_write_text(path, "\ufeff" + buffer.getvalue())
    return path


def _write(path: Path, text: str) -> Path:
    atomic_write_text(path, text.rstrip("\n") + "\n")
    return path


def _link(row: dict[str, Any]) -> str:
    return f"../{row['md_path']}" if row["md_path"] else ""


def _md_link(record: dict[str, Any]) -> str:
    return _kb_link(record.get("md_path"))


def _kb_link(path: str | None) -> str:
    """相对**索引目录**的链接。Agent 从 索引/xxx.csv 打开时可直接拼接。

    索引文件里如果只写 `国家税务总局/...md`，读 CSV 的程序会按 CSV 所在目录
    解析成 `索引/国家税务总局/...`，必然找不到文件。
    """
    return f"../{path}" if path else ""


def _cell(value: str) -> str:
    text = (value or "").replace("|", "\\|").replace("\n", " ").strip()
    return text or " "


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)
