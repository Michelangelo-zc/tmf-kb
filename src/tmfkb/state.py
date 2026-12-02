"""增量更新需要的「记忆」。

抓取是一次性的，知识库是长期的。要知道「这次跑和上次比变了什么」，
就必须把上次的状态存下来：

  watermark      已抓到的最大发布日期。增量抓取时，比它旧的一律跳过
  last_crawl_at  上次抓取时间
  docs           每篇的「连续失败次数」，用来判断是不是真的失效了

另外每次发现内容变化，都往 events.jsonl 里追加一条事件。
审计时能回答「这份文件哪天改过、改的是哪一次」。

状态是本地事实，不放在 SQLite 里：库是可以随时重建的派生数据，
状态丢了就没法做增量了。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import TmfkbError
from .store import atomic_write_text, utc_now_iso

#: 连续多少次抓不到才判定失效。政府站点偶发 404/超时很常见，
#: 一次就标失效会误伤。
MISSING_THRESHOLD = 3

#: 增量模式下，连续遇到多少条「比水位线旧」就认为已经翻过新内容区
OLD_STREAK_LIMIT = 30


@dataclass
class SourceState:
    source_key: str
    watermark: str | None = None
    last_crawl_at: str | None = None
    docs: dict[str, dict[str, Any]] = field(default_factory=dict)

    # ── 文档级状态 ─────────────────────────────────────────
    def missing_count(self, doc_key: str) -> int:
        return int((self.docs.get(doc_key) or {}).get("missing", 0))

    def mark_seen(self, doc_key: str, *, issue_date: str | None = None) -> None:
        entry = self.docs.setdefault(doc_key, {})
        entry["missing"] = 0
        entry["last_seen"] = utc_now_iso()
        if issue_date:
            entry["issue_date"] = issue_date

    def mark_missing(self, doc_key: str) -> int:
        entry = self.docs.setdefault(doc_key, {})
        entry["missing"] = int(entry.get("missing", 0)) + 1
        entry["last_missing"] = utc_now_iso()
        return int(entry["missing"])

    def mark_gone(self, doc_key: str) -> None:
        self.docs.setdefault(doc_key, {})["gone"] = True

    def is_gone(self, doc_key: str) -> bool:
        return bool((self.docs.get(doc_key) or {}).get("gone"))

    # ── 序列化 ─────────────────────────────────────────────
    def to_dict(self) -> dict[str, Any]:
        return {
            "source_key": self.source_key,
            "watermark": self.watermark,
            "last_crawl_at": self.last_crawl_at,
            "docs": self.docs,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SourceState":
        return cls(
            source_key=data.get("source_key", ""),
            watermark=data.get("watermark"),
            last_crawl_at=data.get("last_crawl_at"),
            docs=dict(data.get("docs") or {}),
        )


class StateStore:
    """一个数据源一份状态文件，外加全局的变更事件日志。"""

    def __init__(self, state_dir: Path, source_key: str) -> None:
        self.dir = state_dir
        self.source_key = source_key
        self.path = state_dir / f"{source_key}.json"
        self.events_path = state_dir / "events.jsonl"

    def load(self) -> SourceState:
        if not self.path.is_file():
            return SourceState(source_key=self.source_key)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise TmfkbError(f"状态文件损坏：{self.path}（{exc}）") from exc
        state = SourceState.from_dict(data)
        state.source_key = self.source_key
        return state

    def save(self, state: SourceState) -> None:
        atomic_write_text(
            self.path,
            json.dumps(state.to_dict(), ensure_ascii=False, indent=1, sort_keys=True),
        )

    def record_event(self, event: dict[str, Any]) -> None:
        """追加一条变更事件（JSONL，只追加不改写）。"""
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = {"at": utc_now_iso(), "source": self.source_key, **event}
        with self.events_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")

    def load_events(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        if not self.events_path.is_file():
            return []
        # 同 store：按 "\n" 切，避免正文里的 U+2029/U+2028 被 splitlines() 当换行
        lines = self.events_path.read_text(encoding="utf-8").split("\n")
        events = [json.loads(line) for line in lines if line.strip()]
        if limit is not None:
            return events[-limit:]
        return events
