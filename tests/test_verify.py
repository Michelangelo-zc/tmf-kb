"""交付物核对（`tmfkb verify`）的测试。

核对的四方：记录 → Markdown → 索引库 → 目录 CSV。
这里用真实页面夹具跑完整链路，再逐项制造不一致，确认每一种都能被抓到。
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tmfkb.config import load_app_config
from tmfkb.crawl import crawl_source
from tmfkb.index import index_source
from tmfkb.net import FetchError
from tmfkb.render.markdown import render_source
from tmfkb.store import RecordStore
from tmfkb.verify import run_verify

FIXTURES = Path(__file__).parent / "fixtures" / "safe"

LIST_URL = "https://www.safe.gov.cn/safe/zcfg/index.html"
URL_A = "https://www.safe.gov.cn/safe/2026/0929/27935.html"
URL_B = "https://www.safe.gov.cn/safe/2026/0814/27781.html"


class FakeFetcher:
    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = mapping

    def get(self, url: str, *, referer: str | None = None):
        if url not in self.mapping:
            raise FetchError(f"HTTP 404：{url}", status=404)
        return SimpleNamespace(text=self.mapping[url], status=200)


@pytest.fixture
def project(make_project, monkeypatch):
    root = make_project()
    mapping = {
        LIST_URL: (FIXTURES / "list_p1.html").read_text(encoding="utf-8"),
        URL_A: (FIXTURES / "detail_27935.html").read_text(encoding="utf-8"),
        URL_B: (FIXTURES / "detail_27781.html").read_text(encoding="utf-8"),
    }
    fake = FakeFetcher(mapping)
    monkeypatch.setattr("tmfkb.crawl.Fetcher", lambda http: fake)

    config = load_app_config(root=root)
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())
    render_source(config, "safe")
    index_source(config, "safe")
    return config, root


def verify(config, **kwargs) -> tuple[int, str]:
    out = io.StringIO()
    code = run_verify(config, out=out, **kwargs)
    return code, out.getvalue()


def md_of(config, doc_key: str) -> Path:
    record = RecordStore(config.paths.records_dir / "safe.jsonl").load()[doc_key]
    return config.paths.root / record["md_path"]


# ── 一致的情形 ───────────────────────────────────────────────


def test_verify_passes_after_full_pipeline(project):
    config, _ = project
    code, text = verify(config)

    assert code == 0
    assert "四方一致" in text
    assert "2 篇" in text


# ── 各种不一致 ───────────────────────────────────────────────


def test_verify_catches_missing_markdown(project):
    config, _ = project
    md_of(config, "safe/27935").unlink()

    code, text = verify(config)

    assert code == 1
    assert "Markdown 不存在" in text


def test_verify_catches_front_matter_mismatch(project):
    """手改过 front matter（或渲染器字段改名）必须被发现。"""
    config, _ = project
    path = md_of(config, "safe/27935")
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("title: ", "title: 被改过的标题 ", 1), encoding="utf-8"
    )

    code, text_out = verify(config)

    assert code == 1
    assert "title 不一致" in text_out


def test_verify_catches_broken_front_matter(project):
    config, _ = project
    path = md_of(config, "safe/27935")
    path.write_text("没有 front matter 的普通文本\n", encoding="utf-8")

    code, text = verify(config)

    assert code == 1
    assert "front matter 读不出来" in text


def test_verify_catches_orphan_markdown(project):
    """记录里没有、磁盘上还在的 Markdown 会误导人工查证，要报出来。"""
    config, root = project
    stray = root / "data" / "md" / "2026" / "1999-01-01_无文号_不存在的文档.md"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("---\ndoc_key: safe/999999\n---\n\n正文\n", encoding="utf-8")

    code, text = verify(config)

    assert code == 1
    assert "孤儿 Markdown" in text


def test_verify_catches_stale_index(project):
    """记录内容变了但没重建索引：检索出来的还是旧正文，必须报。"""
    config, _ = project
    path = config.paths.records_dir / "safe.jsonl"
    store = RecordStore(path)
    records = store.load()
    records["safe/27935"]["content_sha256"] = "0" * 64
    store.upsert([records["safe/27935"]])

    code, text = verify(config)

    assert code == 1
    assert "内容是旧的" in text


def test_verify_catches_missing_catalog(project):
    config, _ = project
    (config.paths.md_dir / "_catalog" / "documents.csv").unlink()

    code, text = verify(config)

    assert code == 1
    assert "目录文件不存在" in text


def test_verify_unknown_source_returns_2(project):
    config, _ = project
    code, _ = verify(config, source="nope")
    assert code == 2


def test_verify_is_read_only(project):
    """核对不能顺手改文件 —— 否则「跑一下看看」就变成有副作用了。"""
    config, root = project
    before = {
        path: path.read_bytes()
        for path in (root / "data").rglob("*")
        if path.is_file() and path.suffix in {".md", ".jsonl", ".csv"}
    }

    verify(config)

    for path, content in before.items():
        assert path.read_bytes() == content, path
