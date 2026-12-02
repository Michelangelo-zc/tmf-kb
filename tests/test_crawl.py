"""端到端编排测试：用真实页面夹具跑完整流程，但不发网络请求。

验证的是这条链路：
  列表页 → 详情页 → data/raw 落盘 → 解析 → data/records 合并

以及两个关键性质：
  · 第二次跑不联网、不改文件（幂等）
  · 单条失败不影响整批
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tmfkb.config import load_app_config
from tmfkb.crawl import crawl_source
from tmfkb.net import FetchError

FIXTURES = Path(__file__).parent / "fixtures" / "safe"

LIST_URL = "https://www.safe.gov.cn/safe/zcfg/index.html"
URL_A = "https://www.safe.gov.cn/safe/2026/0929/27935.html"
URL_B = "https://www.safe.gov.cn/safe/2026/0814/27781.html"


class FakeFetcher:
    """替身：只认预登记过的 URL，其余视为抓取失败。"""

    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = mapping
        self.calls: list[str] = []

    def get(self, url: str, *, referer: str | None = None):
        self.calls.append(url)
        if url not in self.mapping:
            raise FetchError(f"HTTP 404：{url}", status=404)
        return SimpleNamespace(text=self.mapping[url], status=200)


@pytest.fixture
def project(make_project, monkeypatch):
    """一个最小项目 + 假网络。"""
    root = make_project()
    config = load_app_config(root=root)

    mapping = {
        LIST_URL: (FIXTURES / "list_p1.html").read_text(encoding="utf-8"),
        URL_A: (FIXTURES / "detail_27935.html").read_text(encoding="utf-8"),
        URL_B: (FIXTURES / "detail_27781.html").read_text(encoding="utf-8"),
    }
    fake = FakeFetcher(mapping)
    monkeypatch.setattr("tmfkb.crawl.Fetcher", lambda http: fake)
    return config, fake


def read_records(config) -> list[dict]:
    path = config.paths.records_dir / "safe.jsonl"
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_crawl_writes_raw_and_records(project):
    config, fake = project
    stats = crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    assert stats.items == 2
    assert stats.fetched == 2
    assert stats.failed == 0
    assert stats.added == 2

    # 原始页面落盘，且路径按「年/月日/id」组织
    raw_a = config.paths.raw_dir / "safe" / "2026" / "0929" / "27935.html"
    raw_b = config.paths.raw_dir / "safe" / "2026" / "0814" / "27781.html"
    assert raw_a.is_file() and raw_b.is_file()
    # 列表页单独存
    assert (config.paths.raw_dir / "safe" / "lists" / "index.html").is_file()

    records = read_records(config)
    assert len(records) == 2
    assert {r["doc_key"] for r in records} == {"safe/27935", "safe/27781"}

    record_b = next(r for r in records if r["doc_key"] == "safe/27781")
    assert record_b["doc_no"] == "银发〔2026〕163号"
    assert record_b["doc_no_norm"] == "银发(2026)163号"
    assert record_b["issue_date"] == "2026-08-14"
    assert len(record_b["attachments"]) == 2
    assert record_b["raw_path"].endswith("2026/0814/27781.html")


def test_crawl_is_idempotent(project):
    config, fake = project
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())
    before = (config.paths.records_dir / "safe.jsonl").read_text(encoding="utf-8")

    stats = crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())
    after = (config.paths.records_dir / "safe.jsonl").read_text(encoding="utf-8")

    assert (stats.added, stats.updated) == (0, 0)
    assert before == after


def test_offline_rerun_makes_no_requests(project):
    config, fake = project
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    fake.calls.clear()
    stats = crawl_source(
        config, "safe", pages=1, limit=2, offline=True, out=io.StringIO()
    )

    assert fake.calls == []  # 一个请求都没发
    assert stats.from_cache == 2
    assert stats.fetched == 0
    assert stats.added == 0


def test_offline_without_cache_fails_loudly(project):
    config, _ = project
    with pytest.raises(Exception, match="离线模式缺少列表页缓存"):
        crawl_source(config, "safe", pages=1, limit=2, offline=True, out=io.StringIO())


def test_single_failure_does_not_stop_batch(project):
    config, fake = project
    # 让第一条详情页 404
    fake.mapping.pop(URL_A)

    stats = crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    assert stats.items == 2
    assert stats.failed == 1
    assert len(stats.failures) == 1
    assert stats.added == 1  # 另一条照常入库


def test_refresh_redownloads(project):
    config, fake = project
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    fake.calls.clear()
    stats = crawl_source(
        config, "safe", pages=1, limit=2, refresh=True, out=io.StringIO()
    )

    assert stats.fetched == 2
    assert URL_A in fake.calls and URL_B in fake.calls


def test_unknown_source_key_raises(project):
    config, _ = project
    with pytest.raises(Exception, match="没有名为"):
        crawl_source(config, "nope", pages=1, out=io.StringIO())


def test_recrawl_preserves_render_derived_fields(project):
    """render 写回的 md_path 不能被下一次 crawl 抹掉。"""
    from tmfkb.store import RecordStore

    config, fake = project
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    records = store.load()
    records["safe/27781"]["md_path"] = "data/md/2026/x.md"
    store.upsert(list(records.values()))

    stats = crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    assert stats.updated == 0
    assert store.load()["safe/27781"]["md_path"] == "data/md/2026/x.md"


def test_recrawl_updates_when_content_changes(project):
    """页面内容变了，派生字段就不该继续沿用。"""
    from tmfkb.store import RecordStore

    config, fake = project
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    records = store.load()
    records["safe/27781"]["md_path"] = "data/md/2026/旧.md"
    store.upsert(list(records.values()))

    fake.mapping[URL_B] = fake.mapping[URL_B].replace("跨国公司", "跨境公司")
    stats = crawl_source(config, "safe", pages=1, limit=2, refresh=True, out=io.StringIO())

    assert stats.updated >= 1


# ── 第 9 步：增量、变更事件、失效判定 ────────────────────────


def test_incremental_skips_items_before_watermark(project):
    """水位线之前的条目不再处理，只补新内容。"""
    config, fake = project
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    stats = crawl_source(
        config, "safe", pages=1, limit=2, incremental=True, out=io.StringIO()
    )

    # 列表里第一条（2026-09-29）与水位线同日 → 处理；
    # 第二条（2026-08-14）更旧 → 增量跳过
    assert stats.skipped_old == 1
    assert stats.fetched == 0


def test_watermark_is_saved(project):
    from tmfkb.state import StateStore

    config, _ = project
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    state = StateStore(config.paths.state_dir, "safe").load()
    assert state.watermark == "2026-09-29"
    assert state.last_crawl_at


def test_content_change_emits_event(project):
    from tmfkb.state import StateStore

    config, fake = project
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    fake.mapping[URL_B] = fake.mapping[URL_B].replace("跨国公司", "跨境企业")
    stats = crawl_source(
        config, "safe", pages=1, limit=2, refresh=True, out=io.StringIO()
    )

    assert stats.changed >= 1
    events = StateStore(config.paths.state_dir, "safe").load_events()
    assert any(event["type"] == "updated" for event in events)


def test_same_content_emits_no_event(project):
    from tmfkb.state import StateStore

    config, _ = project
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())

    events = StateStore(config.paths.state_dir, "safe").load_events()
    assert events == []


def test_repeated_failures_mark_gone(project):
    """连续 3 次抓不到才判失效，一次 404 不误伤。"""
    from tmfkb.state import MISSING_THRESHOLD, StateStore

    config, fake = project
    fake.mapping.pop(URL_A)

    for _ in range(MISSING_THRESHOLD):
        crawl_source(config, "safe", pages=1, limit=1, out=io.StringIO())

    state = StateStore(config.paths.state_dir, "safe").load()
    doc_key = "safe/27935"
    assert state.is_gone(doc_key)

    events = StateStore(config.paths.state_dir, "safe").load_events()
    assert any(event["type"] == "gone" and event["doc_key"] == doc_key for event in events)


# ── 翻到末页 ──────────────────────────────────────────────────
#
# 三个站对「超出末页」的反应不一样：总局空 JSON、上海空 XML、外汇局 404。
# 传一个偏大的 --pages 在运维里是常态（站点会加页，人懒得改），
# 所以「末页 404」必须是正常收尾，不能把整轮抓取判死。


def test_missing_last_page_ends_crawl_gracefully(project):
    """请求 5 页、实际只有 1 页：抓完第 1 页就收工，不报错。"""
    config, fake = project
    out = io.StringIO()

    stats = crawl_source(config, "safe", pages=5, out=out)

    assert stats.items == 20  # 第 1 页全部条目
    assert stats.pages_read == 1  # 第 2 页 404 → 停
    assert stats.added == 2  # 夹具里只有 2 份详情页，其余 18 条按单条失败处理
    assert stats.failed == 18
    assert any(url.endswith("index_2.html") for url in fake.calls)
    assert "列表 1/5 页" in out.getvalue()


def test_missing_first_page_still_fails(project):
    """第 1 页 404 是地址写错了，必须报错，不能当成「翻到底了」。"""
    config, fake = project
    fake.mapping.pop(LIST_URL)

    with pytest.raises(FetchError, match="404"):
        crawl_source(config, "safe", pages=2, limit=2, out=io.StringIO())
