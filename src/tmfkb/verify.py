"""交付物一致性核对：`tmfkb verify`。

开发文档的验收指标里有两条硬要求：「Markdown front matter 可解析率 100%」
和「front matter 与 DB 一致性 100%（自动比对）」。这两条不能靠人抽查
五千个文件，必须能一条命令反复跑，否则每次改渲染逻辑都不知道有没有改坏。

核对的是四方，任何一方对不上都说明链路里有一步没跑或者跑错了：

  记录（data/records/*.jsonl）   ← 抓取的产物，事实来源
    ↓ md_path
  Markdown（data/md/**.md）       ← front matter 必须能解析、关键字段必须一致
    ↓ doc_key
  索引库（data/tmfkb.sqlite3）    ← doc_key 集合一致、indexed_sha 对得上
    ↓ doc_key
  目录 CSV（data/md/_catalog/）   ← 每条记录都有一行

只读，不改任何文件。退出码：0 = 一致；1 = 有不一致；2 = 参数或配置错误。
"""

from __future__ import annotations

import csv
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import yaml

from .config import AppConfig
from .errors import TmfkbError
from .store import RecordStore

#: 每类问题最多打印几条，避免一个系统性错误刷屏
MAX_SHOWN = 8

#: 孤儿文件最多记多少条（几千个孤儿时不要让报告变成几千行）
MAX_ORPHANS = 20

#: front matter 里必须存在的键
REQUIRED_KEYS = ("md_schema", "doc_key", "title", "source_key", "content_sha256")


@dataclass
class Diag:
    """一个源的核对结果。"""

    source_key: str
    records: int = 0
    md_ok: int = 0
    md_missing: int = 0
    md_broken: int = 0
    mismatched: int = 0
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
    """None 和空串在交付物里是等价的，比较时统一按空串。"""
    return "" if value is None else str(value).strip()


def _short(value: Any, limit: int = 40) -> str:
    text = _text(value)
    return text if len(text) <= limit else text[:limit] + "…"


def collect_md_files(config: AppConfig) -> dict[str, Path]:
    """data/md 下所有 Markdown，键是相对项目根的路径（与记录里的 md_path 同格式）。"""
    root = config.paths.root
    found: dict[str, Path] = {}
    if not config.paths.md_dir.is_dir():
        return found
    for path in config.paths.md_dir.rglob("*.md"):
        found[path.relative_to(root).as_posix()] = path
    return found


def verify_source(
    config: AppConfig,
    source_key: str,
    *,
    records: dict[str, dict],
    known_md_paths: set[str],
    md_files: dict[str, Path],
) -> Diag:
    """核对单个源。`records` 只含本源，`known_md_paths` 含全部源。"""
    diag = Diag(source_key=source_key, records=len(records))

    for doc_key in sorted(records):
        record = records[doc_key]
        rel_path = record.get("md_path")
        if not rel_path:
            diag.md_missing += 1
            diag.note(f"{doc_key}：记录里没有 md_path（还没跑 render）")
            continue

        path = config.paths.root / rel_path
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

        problems = compare(record, meta)
        if problems:
            diag.mismatched += 1
            diag.note(f"{doc_key}：" + "、".join(problems))
        else:
            diag.md_ok += 1

    # 孤儿：记录里没有、磁盘上还在。检索用不到，但会误导人工查证
    orphans = sorted(set(md_files) - known_md_paths)
    diag.orphans = len(orphans)
    for rel_path in orphans[:MAX_ORPHANS]:
        diag.note(f"孤儿 Markdown：{rel_path}（记录里没有这篇）")
    if len(orphans) > MAX_ORPHANS:
        diag.note(f"孤儿 Markdown 还有 {len(orphans) - MAX_ORPHANS} 个未列出")

    verify_db(config, source_key, records, diag)
    return diag


def compare(record: dict, meta: dict) -> list[str]:
    """front matter 与记录逐字段比对，返回不一致的字段说明。"""
    problems: list[str] = []

    missing = [key for key in REQUIRED_KEYS if key not in meta]
    if missing:
        problems.append("front matter 缺字段 " + "/".join(missing))

    pairs = (
        ("doc_key", record.get("doc_key"), meta.get("doc_key")),
        ("title", record.get("title"), meta.get("title")),
        ("doc_no", record.get("doc_no"), meta.get("doc_no")),
        ("issue_date", record.get("issue_date"), meta.get("issue_date")),
        ("content_sha256", record.get("content_sha256"), meta.get("content_sha256")),
    )
    for name, want, got in pairs:
        if _text(want) != _text(got):
            problems.append(f"{name} 不一致（记录 {_short(want)} / 文件 {_short(got)}）")
    return problems


def verify_db(config: AppConfig, source_key: str, records: dict[str, dict], diag: Diag) -> None:
    if not config.paths.db_path.is_file():
        diag.note("索引库还不存在（先跑 index --rebuild）")
        return

    from .db import connect, ensure_schema

    conn = connect(config.paths.db_path)
    try:
        ensure_schema(conn)
        rows = {
            row["doc_key"]: row
            for row in conn.execute(
                "SELECT doc_key, indexed_sha FROM document WHERE source_key = ?",
                (source_key,),
            )
        }
    finally:
        conn.close()

    stale = 0
    for doc_key, record in records.items():
        row = rows.get(doc_key)
        if row is None:
            diag.db_missing += 1
            continue
        if (row["indexed_sha"] or "") != (record.get("content_sha256") or ""):
            stale += 1
            continue
        diag.db_ok += 1

    extra = [key for key in rows if key not in records]
    diag.db_stale = stale + len(extra)

    if diag.db_missing:
        diag.note(f"库中缺 {diag.db_missing} 篇（重跑 index --source {source_key}）")
    if stale:
        diag.note(f"库中 {stale} 篇内容是旧的（记录变了但索引没重建）")
    if extra:
        diag.note(f"库中多 {len(extra)} 篇（记录里已经没有，例如 {extra[0]}）")


def verify_catalog(config: AppConfig, all_records: dict[str, dict]) -> tuple[bool, list[str]]:
    """目录 CSV 必须覆盖全部记录，且没有多余行。"""
    path = config.paths.md_dir / "_catalog" / "documents.csv"
    if not path.is_file():
        return False, [f"目录文件不存在：{path}（先跑 render）"]

    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))

    keys = {row.get("doc_key", "") for row in rows}
    problems: list[str] = []
    missing = sorted(set(all_records) - keys)
    extra = sorted(keys - set(all_records))
    if missing:
        problems.append(f"目录缺 {len(missing)} 条，例如 {missing[0]}")
    if extra:
        problems.append(f"目录多 {len(extra)} 条，例如 {extra[0]}")
    if len(rows) != len(all_records):
        problems.append(f"目录 {len(rows)} 行、记录 {len(all_records)} 条，数量不对")
    return not problems, problems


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

    # 全库记录读一遍：孤儿判定和目录核对都要用「全部源」，不能只看本次核对的范围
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

    sources = [source] if source is not None else [s.key for s in config.enabled_sources()]
    scope = every if source is None else {
        key: value for key, value in every.items() if key.startswith(f"{source}/")
    }
    known_md_paths = {
        record["md_path"] for record in every.values() if record.get("md_path")
    }
    md_files = collect_md_files(config)

    print("交付物核对", file=stream)
    print(file=stream)
    print(f"{'源':<8}{'记录':>7}{'Markdown':>10}{'DB':>8}   问题", file=stream)

    problems: list[tuple[str, str]] = []
    for key in sources:
        records = {
            doc_key: value
            for doc_key, value in scope.items()
            if doc_key.startswith(f"{key}/")
        }
        diag = verify_source(
            config,
            key,
            records=records,
            known_md_paths=known_md_paths,
            md_files=md_files,
        )
        print(
            f"{key:<8}{diag.records:>7}{diag.md_ok:>10}{diag.db_ok:>8}   "
            f"{'有' if diag.failed else '无'}",
            file=stream,
        )
        problems.extend((key, message) for message in diag.problems)

    if source is None:
        ok, catalog_problems = verify_catalog(config, every)
        if not ok:
            problems.extend(("catalog", message) for message in catalog_problems)

    print(file=stream)
    if not problems:
        print(f"结论：{len(sources)} 个源、{len(scope)} 篇，四方一致。", file=stream)
        return 0

    print(f"结论：发现 {len(problems)} 处不一致", file=stream)
    for label, message in problems[:MAX_SHOWN]:
        print(f"  [{label}] {message}", file=stream)
    if len(problems) > MAX_SHOWN:
        print(f"  … 其余 {len(problems) - MAX_SHOWN} 处未列出", file=stream)
    return 1
