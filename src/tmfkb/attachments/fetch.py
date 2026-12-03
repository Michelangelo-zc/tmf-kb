"""附件下载与缓存：把正文里的附件链接变成本地文件 + 一份解析结果。

缓存目录（不进 git）：

    data/attachments/<source>/<doc_id>/<序号>-<文件名>.xls          原件
    data/attachments/<source>/<doc_id>/<序号>-<文件名>.xls.json     解析结果（含表格）

为什么原件要留：文本提取总有失真（扫描件、复杂表格），复核时得能打开原文；
而且官网链接会失效，下载过的快照反而是更可靠的证据。

为什么解析结果也落盘：`analyze` 与 `render` 都要读附件内容。让它们各自
重新解析一遍 PDF 是浪费；落一份 sidecar，两个阶段都读它。
sidecar 里带 sha256，原件换了就重解析。
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, TextIO

from ..config import AppConfig
from ..errors import TmfkbError
from ..net import Fetcher, FetchError
from ..store import RecordStore, atomic_write_text, utc_now_iso
from .extract import Extracted, Table, extract_bytes, read_attachment

#: sidecar 结构版本。字段改名时靠它识别旧文件。
SIDECAR_SCHEMA = 1

#: 暂不自动解析的格式。下载了也读不了，只会白占空间。
ARCHIVE_EXTS = frozenset({"rar", "zip", "7z", "gz", "tar"})

#: 文件名里不能出现的字符
_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")


@dataclass
class FetchStats:
    docs: int = 0
    attachments: int = 0
    downloaded: int = 0
    cached: int = 0
    failed: int = 0
    skipped: int = 0
    extracted: int = 0
    empty: int = 0
    rows: int = 0
    chars: int = 0
    elapsed_s: float = 0.0
    by_ext: dict[str, int] = field(default_factory=dict)
    by_method: dict[str, int] = field(default_factory=dict)
    failures: list[tuple[str, str]] = field(default_factory=list)


class AttachmentStore:
    """附件原件的本地缓存。路径规则只在这里实现一次。"""

    def __init__(self, root: Path) -> None:
        self.root = root

    def binary_path(
        self, *, source_key: str, doc_id: str, index: int, name: str, ext: str
    ) -> Path:
        stem = _slug(name or f"附件{index}")
        suffix = f".{ext}" if ext else ""
        if suffix and stem.lower().endswith(suffix.lower()):
            stem = stem[: -len(suffix)]
        return self.root / source_key / doc_id / f"{index:02d}-{stem}{suffix}"

    @staticmethod
    def sidecar_path(binary: Path) -> Path:
        # 用「全名 + .json」而不是改后缀：原件叫 a.doc、a.pdf 时不会撞车
        return binary.with_name(binary.name + ".json")

    def load_sidecar(self, binary: Path) -> dict[str, Any] | None:
        path = self.sidecar_path(binary)
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def save_sidecar(self, binary: Path, payload: dict[str, Any]) -> None:
        atomic_write_text(
            self.sidecar_path(binary), json.dumps(payload, ensure_ascii=False)
        )


def _slug(name: str, limit: int = 60) -> str:
    stem = Path(name).stem if Path(name).suffix else name
    stem = _ILLEGAL.sub("", stem)
    stem = _WHITESPACE.sub("", stem).strip("._")
    return (stem or "附件")[:limit]


# ── 选文档 ───────────────────────────────────────────────────


_P0_TITLE = re.compile(r"废止|失效|目录|清单")
_P0_ATTACHMENT = re.compile(r"废止|失效")


def is_p0(record: dict[str, Any]) -> bool:
    """P0：废止/失效/目录/清单类文档。

    判定放在标题与附件名上，不猜内容——先粗筛下载，再由 catalog 模块
    在内容层面确认是不是废止清单。
    """
    if _P0_TITLE.search(record.get("title") or ""):
        return True
    return any(
        _P0_ATTACHMENT.search(item.get("name") or "")
        for item in record.get("attachments") or []
    )


def select_documents(
    records: dict[str, dict[str, Any]], *, mode: str
) -> list[dict[str, Any]]:
    selected = [
        record
        for _, record in sorted(records.items())
        if record.get("attachments")
        and (mode == "all" or is_p0(record))
    ]
    return selected


# ── 下载 + 解析 ──────────────────────────────────────────────


def load_extracted(
    store: AttachmentStore,
    attachment: dict[str, Any],
    *,
    root: Path | None = None,
) -> Extracted | None:
    """从 sidecar 还原解析结果。供 analyze / render 使用，不碰网络。"""
    local = attachment.get("local_path")
    if not local:
        return None
    path = Path(local)
    if root is not None and not path.is_absolute():
        path = root / path
    payload = store.load_sidecar(path)
    if not payload:
        return None
    return _extracted_from_payload(payload.get("extract") or {})


def _extracted_from_payload(data: dict[str, Any]) -> Extracted:
    tables = tuple(
        Table(rows=tuple(tuple(row) for row in table.get("rows") or []), name=table.get("name") or "")
        for table in data.get("tables") or []
    )
    return Extracted(
        kind=data.get("kind") or "empty",
        method=data.get("method") or "none",
        text=data.get("text") or "",
        tables=tables,
        pages=int(data.get("pages") or 0),
        warnings=tuple(data.get("warnings") or ()),
    )


def _payload_of(
    extracted: Extracted, *, doc_key: str, index: int, item: dict[str, Any], binary: Path, size: int
) -> dict[str, Any]:
    return {
        "schema": SIDECAR_SCHEMA,
        "doc_key": doc_key,
        "index": index,
        "name": item.get("name"),
        "url": item.get("url"),
        "ext": item.get("ext"),
        "path": str(binary),
        "bytes": size,
        "fetched_at": utc_now_iso(),
        "extract": {
            "kind": extracted.kind,
            "method": extracted.method,
            "text": extracted.text,
            "tables": [{"name": table.name, "rows": [list(row) for row in table.rows]} for table in extracted.tables],
            "pages": extracted.pages,
            "warnings": list(extracted.warnings),
        },
    }


def fetch_attachments(
    config: AppConfig,
    *,
    sources: list[str] | None = None,
    mode: str = "p0",
    limit: int | None = None,
    refresh: bool = False,
    out: TextIO | None = None,
) -> FetchStats:
    """下载并解析附件。单条失败不中断整批，失败原因写进记录。"""
    stream = out or sys.stdout
    if mode not in ("p0", "all"):
        raise TmfkbError(f"未知的附件范围 {mode!r}（只支持 p0 / all）")

    started = time.monotonic()
    stats = FetchStats()
    known = {source.key for source in config.sources}
    keys = sources or [
        path.stem
        for path in sorted(config.paths.records_dir.glob("*.jsonl"))
        if path.stat().st_size and path.stem in known
    ]
    if not keys:
        raise TmfkbError("还没有任何记录。先跑：tmfkb crawl --source <key>")

    store = AttachmentStore(config.paths.attachments_dir)
    fetcher = Fetcher(config.http)
    max_bytes = config.attachments.max_bytes
    max_rows = config.attachments.max_rows

    print(
        f"附件抓取 · 范围 {mode} · 体积上限 {max_bytes / 1024 / 1024:.0f} MiB · "
        f"缓存 {store.root}",
        file=stream,
    )

    for key in keys:
        record_store = RecordStore(config.paths.records_dir / f"{key}.jsonl")
        records = record_store.load()
        docs = select_documents(records, mode=mode)
        if limit is not None:
            docs = docs[:limit]
        print(f"\n── {config.source(key).name}（{key}）· 待处理 {len(docs)} 篇", file=stream)

        pending: list[dict[str, Any]] = []
        for position, record in enumerate(docs, start=1):
            stats.docs += 1
            changed = _process_document(
                config,
                store,
                fetcher,
                record,
                stats,
                refresh=refresh,
                max_bytes=max_bytes,
                max_rows=max_rows,
                stream=stream,
            )
            if changed:
                pending.append(record)
            if len(pending) >= 10:
                record_store.upsert(pending)
                pending.clear()

        record_store.upsert(pending)
        print(file=stream)

    stats.elapsed_s = time.monotonic() - started
    _print_summary(stream, stats, store.root, config.paths.root)
    return stats


def _process_document(
    config: AppConfig,
    store: AttachmentStore,
    fetcher: Fetcher,
    record: dict[str, Any],
    stats: FetchStats,
    *,
    refresh: bool,
    max_bytes: int,
    max_rows: int,
    stream: TextIO,
) -> bool:
    """处理一篇文档的全部附件。返回记录是否被改动。"""
    doc_key = record.get("doc_key") or ""
    source_key = record.get("source") or doc_key.split("/")[0]
    doc_id = record.get("doc_id") or doc_key.split("/")[-1]
    title = record.get("title") or doc_key
    changed = False

    for index, item in enumerate(record.get("attachments") or [], start=1):
        stats.attachments += 1
        name = item.get("name") or f"附件{index}"
        ext = (item.get("ext") or "").lower()
        stats.by_ext[ext] = stats.by_ext.get(ext, 0) + 1

        binary = store.binary_path(
            source_key=source_key, doc_id=doc_id, index=index, name=name, ext=ext
        )
        prefix = f"[{index}]"

        # 压缩包装不了，也不值得下载：明确标注，不假装提取过
        if ext in ARCHIVE_EXTS:
            stats.skipped += 1
            item["extract"] = {
                "kind": "archive",
                "method": "none",
                "extracted": False,
                "note": "压缩包未展开（rar/zip 暂不支持自动解析）",
            }
            print(f"  {prefix} 跳过压缩包 {name}", file=stream)
            changed = True
            continue

        extracted: Extracted | None = None
        payload = store.load_sidecar(binary) if binary.is_file() else None
        if payload and not refresh and payload.get("schema") == SIDECAR_SCHEMA:
            extracted = _extracted_from_payload(payload.get("extract") or {})
            stats.cached += 1
        elif binary.is_file() and not refresh:
            # 有原件没 sidecar（例如换了代码版本）：只重新解析，不重下
            try:
                extracted = read_attachment(
                    binary,
                    max_rows=max_rows,
                    doc_converter=config.attachments.doc_converter,
                )
            except TmfkbError as exc:
                stats.failed += 1
                stats.failures.append((f"{doc_key}#{index}", str(exc)))
                print(f"  {prefix} 解析失败 {name}：{exc}", file=stream)
                continue
            store.save_sidecar(
                binary,
                _payload_of(
                    extracted,
                    doc_key=doc_key,
                    index=index,
                    item=item,
                    binary=binary,
                    size=binary.stat().st_size,
                ),
            )
        else:
            payload = None  # 重新下载后 fetched_at 要更新，不能沿用旧 sidecar
            try:
                fetched = fetcher.get_binary(item.get("url") or "", referer=record.get("url"), max_bytes=max_bytes)
            except FetchError as exc:
                stats.failed += 1
                stats.failures.append((f"{doc_key}#{index}", str(exc)))
                item["extract"] = {
                    "kind": "error",
                    "method": "none",
                    "extracted": False,
                    "note": f"下载失败：{exc}",
                }
                print(f"  {prefix} 下载失败 {name}：{exc}", file=stream)
                changed = True
                continue
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_bytes(fetched.raw)
            stats.downloaded += 1
            extracted = extract_bytes(
                fetched.raw,
                filename=name,
                max_rows=max_rows,
                doc_converter=config.attachments.doc_converter,
            )
            store.save_sidecar(
                binary,
                _payload_of(
                    extracted,
                    doc_key=doc_key,
                    index=index,
                    item=item,
                    binary=binary,
                    size=len(fetched.raw),
                ),
            )

        assert extracted is not None
        if extracted.extracted:
            stats.extracted += 1
            stats.rows += extracted.rows
            stats.chars += extracted.chars
        else:
            stats.empty += 1
        stats.by_method[extracted.method] = stats.by_method.get(extracted.method, 0) + 1

        item["local_path"] = _relative(binary, config.paths.root)
        item["sha256"] = _sha256(binary)
        item["bytes"] = binary.stat().st_size
        item["fetched_at"] = payload.get("fetched_at") if payload else utc_now_iso()
        item["extract"] = {
            "kind": extracted.kind,
            "method": extracted.method,
            "extracted": extracted.extracted,
            "chars": extracted.chars,
            "pages": extracted.pages,
            "tables": len(extracted.tables),
            "rows": extracted.rows,
            "warnings": list(dict.fromkeys(extracted.warnings)),
        }
        changed = True
        print(
            f"  {prefix} {name[:40]} · {extracted.summary()}"
            + ("" if extracted.extracted else " · 未提取到内容"),
            file=stream,
        )

    if changed:
        record["attachments_checked_at"] = utc_now_iso()
    return changed


# ── 输出 ─────────────────────────────────────────────────────


def _print_summary(stream: TextIO, stats: FetchStats, root: Path, project_root: Path) -> None:
    print(
        f"完成：文档 {stats.docs} · 附件 {stats.attachments} · "
        f"下载 {stats.downloaded} · 缓存 {stats.cached} · 跳过 {stats.skipped} · "
        f"失败 {stats.failed}",
        file=stream,
    )
    print(
        f"提取：有内容 {stats.extracted} · 空/不可读 {stats.empty} · "
        f"表格 {stats.rows} 行 · 文本 {stats.chars} 字 · 用时 {stats.elapsed_s / 60:.1f} 分钟",
        file=stream,
    )
    if stats.by_method:
        print(
            "方式：" + " · ".join(f"{k} {v}" for k, v in sorted(stats.by_method.items())),
            file=stream,
        )
    print(f"缓存：{_relative(root, project_root)}", file=stream)
    for key, reason in stats.failures[:20]:
        print(f"  失败明细：{key} — {reason}", file=stream)


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)
