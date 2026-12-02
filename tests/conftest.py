"""pytest 公共夹具。

测试里不读项目自带的 config/，而是每个用例现造一个最小项目目录 ——
这样配置校验的边界（缺字段、写错类型、key 重复）才能被精确触发。
"""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Callable

import pytest

APP_YAML = textwrap.dedent(
    """\
    paths:
      data_dir: data

    http:
      user_agent: "tmfkb/0.1 (pytest)"
      timeout_connect: 5
      timeout_read: 15
      min_interval_seconds: 2.0
      max_retries: 2
      backoff_base: 2.0
      max_page_bytes: 1048576
    """
)

SOURCES_YAML = textwrap.dedent(
    """\
    version: 1

    sources:
      - key: fgk
        name: 国家税务总局 · 政策法规库
        adapter: fgk_json
        base_url: https://fgk.chinatax.gov.cn
        api_url: https://fgk.chinatax.gov.cn/search5/search/s
        params:
          siteCode: bm29000002
          indexCode: "1"
          orderBy: "5"
          column: 政策法规

      - key: safe
        name: 国家外汇管理局
        adapter: safe_html
        base_url: https://www.safe.gov.cn
        list_url: https://www.safe.gov.cn/safe/zcfg/index.html
    """
)


@pytest.fixture
def make_project(tmp_path: Path) -> Callable[..., Path]:
    """造一个含 pyproject.toml + config/ 的最小项目，返回项目根。"""

    def _make(
        *,
        app: str | None = APP_YAML,
        sources: str | None = SOURCES_YAML,
    ) -> Path:
        root = tmp_path / "proj"
        root.mkdir(exist_ok=True)
        (root / "pyproject.toml").write_text(
            "[project]\nname = 'probe'\nversion = '0.0.0'\n", encoding="utf-8"
        )
        config_dir = root / "config"
        config_dir.mkdir(exist_ok=True)
        if app is not None:
            (config_dir / "app.yaml").write_text(app, encoding="utf-8")
        if sources is not None:
            (config_dir / "sources.yaml").write_text(sources, encoding="utf-8")
        return root

    return _make


# ── 供 index / search / render 测试复用的「已抓取项目」 ──────────

FIXTURES = Path(__file__).parent / "fixtures" / "safe"
_SAFE_LIST = "https://www.safe.gov.cn/safe/zcfg/index.html"
_SAFE_DOCS = {
    "https://www.safe.gov.cn/safe/2026/0929/27935.html": "detail_27935.html",
    "https://www.safe.gov.cn/safe/2026/0814/27781.html": "detail_27781.html",
}


class _FakeFetcher:
    """只认预登记 URL 的替身，避免测试打真实网络。"""

    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []

    def get(self, url, *, referer=None):
        from types import SimpleNamespace

        self.calls.append(url)
        if url not in self.mapping:
            raise AssertionError(f"测试未登记该 URL：{url}")
        return SimpleNamespace(text=self.mapping[url], status=200)


@pytest.fixture
def crawled_project(make_project, monkeypatch):
    """造一个项目并跑完 crawl：2 篇详情页 + 列表页快照 + JSONL 记录。"""
    import io

    from tmfkb.config import load_app_config
    from tmfkb.crawl import crawl_source

    root = make_project()
    config = load_app_config(root=root)

    mapping = {_SAFE_LIST: (FIXTURES / "list_p1.html").read_text(encoding="utf-8")}
    for url, filename in _SAFE_DOCS.items():
        mapping[url] = (FIXTURES / filename).read_text(encoding="utf-8")

    fake = _FakeFetcher(mapping)
    monkeypatch.setattr("tmfkb.crawl.Fetcher", lambda http: fake)
    crawl_source(config, "safe", pages=1, limit=2, out=io.StringIO())
    return config
