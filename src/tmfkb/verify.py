"""交付物一致性核对：`tmfkb verify`。

四方一致是交付的底线，不能靠人抽查五千个文件：

  记录（data/records/*.jsonl）   ← 抓取的产物，事实来源
    ↓ md_path
  Markdown（knowledge-base/）     ← front matter 可解析、关键字段与记录一致
    ↓ doc_key + 引用边
  SQLite 账本（data/tmfkb.sqlite3）← doc_key 集合一致、指纹一致
    ↓
  索引（knowledge-base/索引/）     ← CSV 覆盖全部记录

v2 还多查两件事，这是「条文级双向索引」能成立的前提：

  · 每条已解析的条文引用，目标文件里必须有对应的「被引用」行（严格对称）
  · 每个被链到的 #art-N 锚点必须真的存在

只读，不改任何文件。退出码：0 = 一致；1 = 有不一致；2 = 参数或配置错误。
"""

from __future__ import annotations

import csv
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import yaml

from .config import AppConfig
from .errors import TmfkbError
from .store import RecordStore

MAX_SHOWN = 12
MAX_ORPHANS = 20

#: front matter 里必须存在的键
REQUIRED_KEYS = (
    "md_schema",
    "id",
    "title",
    "source_key",
    "source_url",
    "status",
    "status_basis",
    "status_as_of",
    "level",
    "issue_date",
    "md_path",
    "content_sha256",
    "cites",
    "cited_by",
)

_ANCHOR = re.compile(r'<a id="([^"]+)"></a>')


@dataclass
class Diag:
    source_key: str
    records: int = 0
    md_ok: int = 0
    md_missing: int = 0
    md_broken: int = 0
    mismatched: int = 0
    anchors_bad: int = 0
    links_missing: int = 0
    orphans: int = 0
    db_ok: int = 0
    db_missing: int = 0
    db_stale: int = 0
    problems: list[str] = field(default_factory=list)

    def note(self, message: str) -> None:
        self.problems.append(message)

    @property
    def failed(self) -> bool:
        return bool(self.problems)


def read_front_matter(path: Path) -> dict[str, Any]:
    """读 Markdown 的 YAML front matter，读不出来就抛 ValueError（带原因）。"""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise ValueError("开头不是 ---，front matter 缺失")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("front matter 没有结束标记 ---")
    try:
        meta = yaml.safe_load(text[4:end])
    except yaml.YAMLError as exc:
        first = str(exc).splitlines()[0] if str(exc) else "未知错误"
        raise ValueError(f"YAML 解析失败：{first}") from exc
    if not isinstance(meta, dict):
        raise ValueError("front matter 不是键值映射")
    return meta


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _short(value: Any, limit: int = 40) -> str:
    text = _text(value)
    return text if len(text) <= limit else text[:limit] + "…"


def compare(record: dict, meta: dict) -> list[str]:
    """front matter 与记录逐字段比对，返回不一致的字段说明。"""
    problems: list[str] = []
    missing = [key for key in REQUIRED_KEYS if key not in meta]
    if missing:
        problems.append("front matter 缺字段 " + "/".join(missing))

    pairs = (
        ("id", record.get("doc_key"), meta.get("id")),
        ("title", record.get("title"), meta.get("title")),
        ("doc_no", record.get("doc_no"), meta.get("doc_no")),
        ("issue_date", record.get("issue_date"), meta.get("issue_date")),
        ("status", record.get("status"), meta.get("status")),
        ("level", record.get("level"), meta.get("level")),
        ("md_path", record.get("md_path"), meta.get("md_path")),
        ("content_sha256", record.get("content_sha256"), meta.get("content_sha256")),
    )
    for name, want, got in pairs:
        if _text(want) != _text(got):
            problems.append(f"{name} 不一致（记录 {_short(want)} / 文件 {_short(got)}）")
    return problems


def collect_md_files(config: AppConfig) -> dict[str, Path]:
    """knowledge-base 下所有 Markdown，键是相对 **kb_dir** 的路径。

    记录里的 md_path 也统一按 kb_dir 相对路径存（例如
    `国家税务总局/法律/2024-12-25_中华人民共和国增值税法.md`），
    这样整个知识库搬到别处，front matter 里的路径依然有效。
    """
    kb = config.paths.kb_dir
    found: dict[str, Path] = {}
    if not kb.is_dir():
        return found
    for path in kb.rglob("*.md"):
        found[path.relative_to(kb).as_posix()] = path
    return found


def run_verify(
    config: AppConfig,
    *,
    source: str | None = None,
    out: TextIO | None = None,
) -> int:
    stream = out or sys.stdout
    known_keys = {s.key for s in config.sources}
    if source is not None and source not in known_keys:
        print(f"错误：没有这个数据源：{source}", file=sys.stderr)
        return 2

    every: dict[str, dict] = {}
    for src in config.enabled_sources():
        path = config.paths.records_dir / f"{src.key}.jsonl"
        if not path.is_file():
            continue
        try:
            every.update(RecordStore(path).load())
        except TmfkbError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1

    if not every:
        print("错误：还没有任何记录，先抓取。", file=sys.stderr)
        return 1

    md_files = collect_md_files(config)
    metas: dict[str, dict[str, Any]] = {}
    anchors: dict[str, set[str]] = {}

    print("交付物核对", file=stream)
    print(file=stream)
    print(f"{'源':<8}{'记录':>7}{'Markdown':>10}{'账本':>8}   问题", file=stream)

    problems: list[tuple[str, str]] = []
    diags: list[Diag] = []
    for src in config.enabled_sources():
        key = src.key
        records = {k: v for k, v in every.items() if k.startswith(f"{key}/")}
        if not records:
            continue
        diag = Diag(source_key=key, records=len(records))

        for doc_key, record in sorted(records.items()):
            rel_path = record.get("md_path")
            if not rel_path:
                diag.md_missing += 1
                diag.note(f"{doc_key}：记录里没有 md_path（还没跑 render）")
                continue
            path = config.paths.kb_dir / rel_path
            if not path.is_file():
                diag.md_missing += 1
                diag.note(f"{doc_key}：Markdown 不存在 {rel_path}")
                continue
            try:
                meta = read_front_matter(path)
            except (OSError, ValueError) as exc:
                diag.md_broken += 1
                diag.note(f"{doc_key}：front matter 读不出来（{exc}）")
                continue

            metas[doc_key] = meta
            text = path.read_text(encoding="utf-8")
            anchors[doc_key] = set(_ANCHOR.findall(text))

            found = compare(record, meta)
            expected = record.get("article_count") or 0
            actual = len([a for a in anchors[doc_key] if a.startswith("art-")])
            if expected and actual < expected:
                diag.anchors_bad += 1
                found.append(f"条文锚点少 {expected - actual} 个（正文切分与渲染不一致）")
            if found:
                diag.mismatched += 1
                diag.note(f"{doc_key}：" + "、".join(found))
            else:
                diag.md_ok += 1

        diag.orphans = _check_orphans(config, every, md_files, diag)
        _check_links(records, metas, anchors, diag)
        _check_attachment_files(config, records, diag)
        _check_repeal_targets(every, diag)
        _verify_db(config, key, records, diag)
        diags.append(diag)

        print(
            f"{key:<8}{diag.records:>7}{diag.md_ok:>10}{diag.db_ok:>8}   "
            f"{'有' if diag.failed else '无'}",
            file=stream,
        )
        problems.extend((key, message) for message in diag.problems)

    if source is None:
        problems.extend(("索引", message) for message in _verify_catalog(config, every))

    print(file=stream)
    scope = len(every) if source is None else sum(d.records for d in diags)
    if not problems:
        print(f"结论：{len(diags)} 个源、{scope} 篇，四方一致；条文双向链接无断链。", file=stream)
        return 0

    print(f"结论：发现 {len(problems)} 处不一致", file=stream)
    for label, message in problems[:MAX_SHOWN]:
        print(f"  [{label}] {message}", file=stream)
    if len(problems) > MAX_SHOWN:
        print(f"  … 其余 {len(problems) - MAX_SHOWN} 处未列出", file=stream)
    return 1


def _check_orphans(
    config: AppConfig,
    all_records: dict[str, dict],
    md_files: dict[str, Path],
    diag: Diag,
) -> int:
    """孤儿判定必须用**全部**记录：只看一个源，会把别的源的文件全当成孤儿。"""
    known = {
        record["md_path"] for record in all_records.values() if record.get("md_path")
    }
    candidates = {
        rel: path
        for rel, path in md_files.items()
        if not rel.startswith(("索引/", "附件/")) and path.name != "README.md"
    }
    orphans = sorted(set(candidates) - known)
    for rel_path in orphans[:MAX_ORPHANS]:
        diag.note(f"孤儿 Markdown：{rel_path}（记录里没有这篇）")
    if len(orphans) > MAX_ORPHANS:
        diag.note(f"孤儿 Markdown 还有 {len(orphans) - MAX_ORPHANS} 个未列出")
    return len(orphans)


def _check_repeal_targets(records: dict[str, dict], diag: Diag) -> None:
    """废止清单回连到的目标必须在记录里，不能指向已下架/拼错的 id。"""
    known = set(records)
    for doc_key, record in records.items():
        for entry in record.get("repeal_entries") or []:
            target = entry.get("target_key")
            if target and target not in known:
                diag.note(
                    f"{doc_key}：废止清单指向不存在的 {target}"
                    f"（{_short(entry.get('title'))}）"
                )


def _check_attachment_files(
    config: AppConfig, records: dict[str, dict], diag: Diag
) -> None:
    """附件 Markdown 必须存在，且 front matter 的 parent_id 指回父文档。"""
    for doc_key, record in records.items():
        for item in record.get("attachments") or []:
            rel_path = item.get("md_path")
            if not rel_path:
                continue
            path = config.paths.kb_dir / rel_path
            if not path.is_file():
                diag.note(f"{doc_key}：附件 Markdown 不存在 {rel_path}")
                continue
            try:
                meta = read_front_matter(path)
            except (OSError, ValueError) as exc:
                diag.note(f"{doc_key}：附件 front matter 读不出来（{rel_path}：{exc}）")
                continue
            if _text(meta.get("parent_id")) != doc_key:
                diag.note(
                    f"{doc_key}：附件 {rel_path} 的 parent_id 是 "
                    f"{_short(meta.get('parent_id'))}"
                )
            for csv_path in meta.get("csv_paths") or []:
                if not (config.paths.kb_dir / csv_path).is_file():
                    diag.note(f"{doc_key}：附件 CSV 不存在 {csv_path}")


def _check_links(
    records: dict[str, dict],
    metas: dict[str, dict[str, Any]],
    anchors: dict[str, set[str]],
    diag: Diag,
) -> None:
    """每条已解析引用都要在对方文件里有对称的「被引用」行，且锚点存在。"""
    for doc_key, record in records.items():
        for ref in record.get("clause_refs") or []:
            if not ref.get("resolved"):
                continue
            target = ref.get("to_key")
            article = ref.get("to_article")
            if not target or target not in records:
                continue
            member = anchors.get(target)
            if member is None:
                continue
            if article and f"art-{article}" not in member:
                diag.links_missing += 1
                diag.note(
                    f"{doc_key} 引用 {target} 第{article}条，但对方文件没有 #art-{article} 锚点"
                )
                continue
            back = metas.get(target) or {}
            rows = back.get("cited_by") or []
            hit = any(
                _text(row.get("from")) == doc_key
                and (row.get("article") or 0) == (article or 0)
                for row in rows
            )
            if not hit:
                diag.links_missing += 1
                diag.note(f"{doc_key} → {target} 第{article}条：对方文件缺对应的「被引用」行")


def _verify_db(config: AppConfig, source_key: str, records: dict[str, dict], diag: Diag) -> None:
    if not config.paths.db_path.is_file():
        diag.note("账本还不存在（先跑 index --rebuild）")
        return

    from .db import connect, ensure_schema

    conn = connect(config.paths.db_path)
    try:
        ensure_schema(conn)
        rows = {
            row["doc_key"]: row["content_sha256"]
            for row in conn.execute(
                "SELECT doc_key, content_sha256 FROM document WHERE source_key = ?",
                (source_key,),
            )
        }
    finally:
        conn.close()

    stale = 0
    for doc_key, record in records.items():
        if doc_key not in rows:
            diag.db_missing += 1
            continue
        if (rows[doc_key] or "") != (record.get("content_sha256") or ""):
            stale += 1
            continue
        diag.db_ok += 1

    extra = [key for key in rows if key not in records]
    diag.db_stale = stale + len(extra)
    if diag.db_missing:
        diag.note(f"账本中缺 {diag.db_missing} 篇（重跑 index --source {source_key}）")
    if stale:
        diag.note(f"账本中 {stale} 篇指纹是旧的（记录变了但账本没重建）")
    if extra:
        diag.note(f"账本中多 {len(extra)} 篇（记录里已经没有，例如 {extra[0]}）")


def _verify_catalog(config: AppConfig, all_records: dict[str, dict]) -> list[str]:
    path = config.paths.kb_index_dir / "全部文件.csv"
    if not path.is_file():
        return [f"索引文件不存在：{path}（先跑 tmfkb catalog）"]

    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    keys = {row.get("id", "") for row in rows}
    problems: list[str] = []
    missing = sorted(set(all_records) - keys)
    extra = sorted(keys - set(all_records))
    if missing:
        problems.append(f"索引缺 {len(missing)} 条，例如 {missing[0]}")
    if extra:
        problems.append(f"索引多 {len(extra)} 条，例如 {extra[0]}")
    return problems
