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

from tmfkb.adapters.fgk import FgkJsonAdapter
from tmfkb.config import load_app_config
from tmfkb.crawl import crawl_details, crawl_source
from tmfkb.net import FetchError

FIXTURES = Path(__file__).parent / "fixtures" / "safe"
FGK_FIXTURES = Path(__file__).parent / "fixtures" / "fgk"

LIST_URL = "https://www.safe.gov.cn/safe/zcfg/index.html"
URL_A = "https://www.safe.gov.cn/safe/2026/0929/27935.html"
URL_B = "https://www.safe.gov.cn/safe/2026/0814/27781.html"

# 总局详情页：列表 JSON 里的 url 是 http，to_item 会改写成 https
FGK_DETAIL_A = "https://fgk.chinatax.gov.cn/zcfgk/c102416/c5252024/content.html"
FGK_DETAIL_B = "https://fgk.chinatax.gov.cn/zcfgk/c100013/c5252167/content.html"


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


def fgk_list_text(count: int = 2) -> str:
    """把真实列表夹具裁成 count 条，包成接口响应。"""
    data = json.loads((FGK_FIXTURES / "list_p1.json").read_text(encoding="utf-8"))
    items = data["searchResultAll"]["searchTotal"][:count]
    return json.dumps({"searchResultAll": {"searchTotal": items}}, ensure_ascii=False)


def fgk_detail_html(*, status: str = "全文有效", note: str = "") -> str:
    """最小详情页：结构照抄总局真实页面，只保留解析用到的三块。"""
    return f"""\
<!DOCTYPE html>
<html><body>
  <div class="article">
    <p class="arc_date">
      <span class="xg">{status}</span>
      <span class="date">成文日期：2026-08-27</span>
    </p>
    <div class="zs"><p class="tl" style="display: none;">注释</p>
      <div class="zscont">{note}</div>
    </div>
    <div class="arc_cont">
      <p>第一条 为了明确非应税交易等增值税有关事项，制定本公告。</p>
      <p>第二条 本公告自2026年1月1日起施行。</p>
    </div>
  </div>
</body></html>
"""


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


@pytest.fixture
def fgk_project(make_project, monkeypatch):
    """一个总局项目 + 假网络：列表 JSON 与两篇详情页都预登记。"""
    root = make_project()
    config = load_app_config(root=root)
    search_url = FgkJsonAdapter(config.source("fgk")).search_url(1)

    fake = FakeFetcher(
        {
            search_url: fgk_list_text(2),
            FGK_DETAIL_A: fgk_detail_html(),
            FGK_DETAIL_B: fgk_detail_html(
                status="全文废止",
                note="根据《国家税务总局关于修改部分税收规范性文件的公告》，"
                "自2026年1月1日起全文废止。",
            ),
        }
    )
    monkeypatch.setattr("tmfkb.crawl.Fetcher", lambda http: fake)
    return config, fake, search_url


def read_records(config, source_key: str = "safe") -> list[dict]:
    path = config.paths.records_dir / f"{source_key}.jsonl"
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
# 两个站对「超出末页」的反应不一样：总局空 JSON、外汇局 404。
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


# ── 详情页补抓（crawl --details）─────────────────────────────
#
# 总局的正文与官方效力状态只在详情页，4928 篇要跑 2.7 小时，
# 所以必须能断点续抓：已有 detail_path 的跳过，--refresh 才重抓。
# 下面全部用假 Fetcher，不发真实请求。


def test_details_fills_only_missing_detail(fgk_project):
    from tmfkb.store import RecordStore

    config, fake, _ = fgk_project
    crawl_source(config, "fgk", pages=1, limit=2, out=io.StringIO())

    store = RecordStore(config.paths.records_dir / "fgk.jsonl")
    records = store.load()
    assert {record["doc_key"] for record in records.values()} == {
        "fgk/c5252024",
        "fgk/c5252167",
    }
    assert all(record.get("detail_path") for record in records.values())

    # 抹掉第一篇的详情，并删掉原始详情页，模拟上次补抓中断
    target = records["fgk/c5252024"]
    detail_file = config.paths.root / target["detail_path"]
    assert detail_file.is_file()
    for field in (
        "detail_path",
        "detail_sha256",
        "detail_fetched_at",
        "status_official",
        "notes",
    ):
        target.pop(field, None)
    store.upsert([target])
    detail_file.unlink()
    kept_path = store.load()["fgk/c5252167"]["detail_path"]

    fake.calls.clear()
    stats = crawl_details(config, "fgk", out=io.StringIO())

    assert stats.detail_fetched == 1
    assert stats.detail_failed == 0
    assert fake.calls == [FGK_DETAIL_A]  # 只补缺详情的那一篇

    records = store.load()
    assert records["fgk/c5252024"]["detail_path"].endswith("c5252024.detail.html")
    assert records["fgk/c5252024"]["status_official"] == "全文有效"
    assert records["fgk/c5252167"]["detail_path"] == kept_path


def test_details_skips_records_that_already_have_detail(fgk_project):
    config, fake, _ = fgk_project
    crawl_source(config, "fgk", pages=1, limit=2, out=io.StringIO())
    before = read_records(config, "fgk")
    assert all(record["detail_path"] for record in before)

    fake.calls.clear()
    stats = crawl_details(config, "fgk", out=io.StringIO())

    assert stats.detail_fetched == 0
    assert stats.detail_cached == 0
    assert stats.added == 0
    assert fake.calls == []  # 一篇都不重抓
    assert read_records(config, "fgk") == before


def test_skip_known_skips_detail_request_for_unchanged_doc(fgk_project):
    config, fake, search_url = fgk_project
    crawl_source(config, "fgk", pages=1, limit=1, out=io.StringIO())
    before = read_records(config, "fgk")[0]
    assert before["detail_path"] and before["status_official"] == "全文有效"

    # refresh 强制重拉列表；已知且内容未变时，详情页也不该重抓
    fake.calls.clear()
    stats = crawl_source(
        config,
        "fgk",
        pages=1,
        limit=1,
        refresh=True,
        skip_known=True,
        out=io.StringIO(),
    )

    assert stats.items == 1
    assert stats.skipped_known == 1
    assert stats.detail_fetched == 0
    assert search_url in fake.calls
    assert FGK_DETAIL_A not in fake.calls

    after = read_records(config, "fgk")[0]
    assert after["detail_path"] == before["detail_path"]
    assert after["status_official"] == "全文有效"


def test_refresh_lists_ignores_list_cache(monkeypatch, crawled_project):
    """每周更新必须能看见新文件：refresh_lists=True 时列表页要重新请求。

    只刷新列表，不动详情页缓存 —— 否则一周要重抓几百篇详情。
    """
    config = crawled_project
    from tmfkb.store import RawStore

    store = RawStore(config.paths.raw_dir)
    # 先把列表页写进缓存，模拟「上次跑过」
    store.save_list("safe", LIST_URL, "<html><body>旧缓存</body></html>")

    calls: list[str] = []

    class CountingFetcher:
        def get(self, url: str, *, referer: str | None = None):
            calls.append(url)
            from tests.conftest import FIXTURES as SAFE_FIXTURES

            text = (SAFE_FIXTURES / "list_p1.html").read_text(encoding="utf-8")
            return SimpleNamespace(text=text, status=200)

    monkeypatch.setattr("tmfkb.crawl.Fetcher", lambda http: CountingFetcher())
    crawl_source(config, "safe", pages=1, limit=1, refresh_lists=True, out=io.StringIO())
    assert LIST_URL in calls


def test_merge_attachments_keeps_local_cache():
    """重抓只产出 {name,url,ext}，本地路径与提取结果要接回来。"""
    from tmfkb.crawl import _merge_attachments

    record = {
        "content_sha256": "same",
        "attachments": [{"name": "目录.xls", "url": "https://x/1.xls", "ext": "xls"}],
    }
    previous = {
        "content_sha256": "same",
        "attachments": [
            {
                "name": "目录.xls",
                "url": "https://x/1.xls",
                "ext": "xls",
                "local_path": "data/attachments/fgk/c1/01-目录.xls",
                "extract": {"extracted": True, "method": "xls"},
            }
        ],
    }
    _merge_attachments(record, previous)
    assert record["attachments"][0]["local_path"].endswith("01-目录.xls")
    assert record["attachments"][0]["extract"]["extracted"] is True


def test_merge_attachments_skips_when_page_changed():
    from tmfkb.crawl import _merge_attachments

    record = {
        "content_sha256": "new",
        "attachments": [{"name": "目录.xls", "url": "https://x/1.xls", "ext": "xls"}],
    }
    previous = {
        "content_sha256": "old",
        "attachments": [{"url": "https://x/1.xls", "local_path": "stale"}],
    }
    _merge_attachments(record, previous)
    assert "local_path" not in record["attachments"][0]


def test_select_documents_p0():
    from tmfkb.attachments import select_documents

    records = {
        "fgk/a": {"doc_key": "fgk/a", "title": "关于公布废止目录的公告", "attachments": [{"name": "附件"}]},
        "fgk/b": {"doc_key": "fgk/b", "title": "关于某事项的通知", "attachments": [{"name": "废止清单.xls"}]},
        "fgk/c": {"doc_key": "fgk/c", "title": "关于某事项的通知", "attachments": [{"name": "申报表.pdf"}]},
        "fgk/d": {"doc_key": "fgk/d", "title": "关于某事项的公告", "attachments": []},
    }
    assert {r["doc_key"] for r in select_documents(records, mode="p0")} == {"fgk/a", "fgk/b"}
    assert {r["doc_key"] for r in select_documents(records, mode="all")} == {
        "fgk/a",
        "fgk/b",
        "fgk/c",
    }


def test_select_documents_sets():
    from tmfkb.attachments import select_documents

    records = {
        "fgk/a": {"doc_key": "fgk/a", "title": "增值税申报表", "attachments": [{"name": "表.xls", "ext": "xls"}]},
        "fgk/b": {"doc_key": "fgk/b", "title": "跨境资金操作指引", "attachments": [{"name": "指引.pdf", "ext": "pdf"}]},
        "fgk/c": {"doc_key": "fgk/c", "title": "某公告", "attachments": [{"name": "资料.rar", "ext": "rar"}]},
        "fgk/d": {"doc_key": "fgk/d", "title": "关于废止某文件的公告", "attachments": [{"name": "目录.xls", "ext": "xls"}]},
    }
    assert {r["doc_key"] for r in select_documents(records, mode="p1")} == {"fgk/a"}
    assert {r["doc_key"] for r in select_documents(records, mode="p2")} == {"fgk/b"}
    assert {r["doc_key"] for r in select_documents(records, mode="p3")} == {"fgk/c"}
    assert {r["doc_key"] for r in select_documents(records, mode="p0")} == {"fgk/d"}
