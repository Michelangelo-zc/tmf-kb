"""落盘：原始 HTML 和结构化记录。

分两层存，是有意为之：

  data/raw/{source}/{年}/{月日}/{id}.html   原始页面，一字不改
  data/records/{source}.jsonl               从页面里抽出来的字段

原始页面留着，才能在解析规则改坏之后「离线重跑」——不用再请求对方站点，
也能回滚。记录文件按 doc_key 合并，重复跑不会产生重复条目，
这是后面做增量更新的基础（开发文档 §10）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from .errors import TmfkbError

# 详情页 URL 的两种形态：
#   /safe/2026/0929/27935.html          → 年 / 月日 / id 全都有
#   /zcfgk/c102416/c5252024/content.html → 只有栏目 id，年月来自发布日
_RAW_PATTERNS = (
    re.compile(r"/(?P<year>\d{4})/(?P<monthday>\d{4})/(?P<doc_id>[^/]+?)(?:\.[a-zA-Z0-9]+)?$"),
    re.compile(r"/(?P<doc_id>c\d{5,})/content\.[a-zA-Z0-9]+$"),
)

# 每次抓取都会变的字段：比较「内容是否变化」时要排除，
# 否则重跑一遍会把所有记录都算成「更新」。
_VOLATILE_KEYS = frozenset({"fetched_at"})


def _date_parts(issue_date: str | None) -> tuple[str, str]:
    """把 2026-08-27 拆成 (年, 月日)；缺失时落到 0000/0000。"""
    if issue_date and len(issue_date) >= 10 and issue_date[:4].isdigit():
        year = issue_date[:4]
        monthday = issue_date[5:7] + issue_date[8:10]
        return year, monthday
    return "0000", "0000"


def atomic_write_text(path: Path, text: str) -> None:
    """先写临时文件再原子替换，避免中途失败留下半截文件。

    临时文件名带 PID：两个进程同时写同一个文件时，共用一个固定名字的
    `.tmp` 会互相覆盖，rename 出来的可能是一份被截断的内容。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def utc_now_iso() -> str:
    """统一用带时区的 ISO 时间，避免以后跨时区对不上。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# 这些文件名是「页面类型」而不是「文档 id」。总局的详情页全都叫 content.html，
# 把它们当 id，几千篇文档会全部撞成一条记录。
_GENERIC_STEMS = frozenset(
    {"content", "index", "default", "main", "article", "detail", "info", "show"}
)


def doc_id_from_url(url: str) -> str:
    """从详情页 URL 取一个稳定短 id，取不到就用 URL 哈希。

    规则：取路径最后一段做 id；如果那一段是 content/index 这类通用名，
    就往前退一段（总局的 …/c5252024/content.html → c5252024）。
    """
    path = urlparse(url).path
    segments = [segment for segment in path.split("/") if segment]
    stem = Path(segments[-1]).stem if segments else ""

    if stem.lower() in _GENERIC_STEMS and len(segments) >= 2:
        stem = segments[-2]

    # 至少 4 位，否则 /a/b.html 和 /c/b.html 会拿到同一个 id
    if stem and len(stem) >= 4 and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", stem):
        return stem
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class RawStore:
    """原始页面仓库。"""

    root: Path

    def path_for(
        self,
        source_key: str,
        url: str,
        *,
        issue_date: str | None = None,
        suffix: str = ".html",
    ) -> Path:
        path = urlparse(url).path or ""
        year = monthday = None
        doc_id = None

        for pattern in _RAW_PATTERNS:
            match = pattern.search(path)
            if not match:
                continue
            groups = match.groupdict()
            doc_id = groups["doc_id"]
            year = groups.get("year")
            monthday = groups.get("monthday")
            break

        if doc_id is None:
            # 认不出的路径按 URL 哈希分桶，至少不会互相覆盖
            doc_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]

        if not year:
            year, monthday = _date_parts(issue_date)

        return self.root / source_key / year / monthday / f"{doc_id}{suffix}"


    def path_for_list(self, source_key: str, url: str) -> Path:
        """列表页存到 raw/{source}/lists/ 下，和详情页分开，便于人工翻看。

        带查询参数的接口（总局的 ?pageNum=2、上海的 ?page=2）
        要把 query 也算进文件名，否则每页会覆盖同一个文件。
        """
        parsed = urlparse(url)
        name = Path(parsed.path).name or "index.html"
        stem = Path(name).stem or "index"
        if parsed.query:
            stem = f"{stem}_{hashlib.sha1(parsed.query.encode('utf-8')).hexdigest()[:8]}"
        return self.root / source_key / "lists" / f"{stem}.html"

    def save_list(self, source_key: str, url: str, text: str) -> Path:
        path = self.path_for_list(source_key, url)
        atomic_write_text(path, text)
        return path

    def load_list(self, source_key: str, url: str) -> str | None:
        path = self.path_for_list(source_key, url)
        return path.read_text(encoding="utf-8") if path.is_file() else None

    def save(
        self,
        source_key: str,
        url: str,
        text: str,
        *,
        issue_date: str | None = None,
        suffix: str = ".html",
    ) -> Path:
        path = self.path_for(
            source_key, url, issue_date=issue_date, suffix=suffix
        )
        atomic_write_text(path, text)
        return path

    def load(
        self,
        source_key: str,
        url: str,
        *,
        issue_date: str | None = None,
        suffix: str = ".html",
    ) -> str | None:
        path = self.path_for(
            source_key, url, issue_date=issue_date, suffix=suffix
        )
        return path.read_text(encoding="utf-8") if path.is_file() else None


def _comparable(record: dict) -> dict:
    """去掉易变字段，只比较内容。"""
    return {k: v for k, v in record.items() if k not in _VOLATILE_KEYS}


class RecordStore:
    """JSONL 记录仓库：一行一条，按 doc_key 合并。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, dict]:
        if not self.path.is_file():
            return {}
        records: dict[str, dict] = {}
        # 只能按 "\n" 切行，不能用 str.splitlines()：公文正文里常见 U+2029
        # （段落分隔符）和 U+2028，它们在 JSON 字符串里是合法字符，
        # 但 splitlines() 会把它们当换行，把一条记录劈成两半。
        for lineno, line in enumerate(
            self.path.read_text(encoding="utf-8").split("\n"), start=1
        ):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise TmfkbError(
                    f"{self.path} 第 {lineno} 行不是合法 JSON：{exc}"
                ) from exc
            key = record.get("doc_key")
            if not key:
                raise TmfkbError(f"{self.path} 第 {lineno} 行缺少 doc_key 字段")
            records[key] = record
        return records

    def upsert(self, records: Iterable[dict]) -> tuple[int, int]:
        """合并写入，返回 (新增条数, 更新条数)。

        内容没变的记录原样保留（连 fetched_at 都不动），保证同样的输入
        跑两次得到逐字节相同的文件 —— 否则没法判断「这次跑到底改了什么」。
        """
        existing = self.load()
        added = updated = 0
        for record in records:
            key = record["doc_key"]
            old = existing.get(key)
            if old is None:
                existing[key] = record
                added += 1
            elif _comparable(old) == _comparable(record):
                continue
            else:
                existing[key] = record
                updated += 1

        lines = [
            json.dumps(existing[key], ensure_ascii=False, sort_keys=True)
            for key in sorted(existing)
        ]
        atomic_write_text(self.path, "\n".join(lines) + "\n")
        return added, updated

    def count(self) -> int:
        return len(self.load())
