"""语料体检命令测试。"""

from __future__ import annotations

import io

import pytest

from tmfkb.config import load_app_config
from tmfkb.errors import TmfkbError
from tmfkb.index import index_source
from tmfkb.stats import collect, render


def test_collect_counts(crawled_project):
    config = crawled_project
    index_source(config, "safe", out=io.StringIO())

    stats = collect(config)
    assert stats.documents == 2
    assert stats.attachments == 2
    assert stats.by_source == {"safe": 2}
    assert stats.average_quality == 0  # 还没跑 analyze
    assert stats.reviews == 0


def test_collect_without_db_explains(make_project):
    config = load_app_config(root=make_project())
    with pytest.raises(TmfkbError, match="tmfkb index"):
        collect(config)


def test_render_contains_key_sections(crawled_project):
    config = crawled_project
    index_source(config, "safe", out=io.StringIO())

    out = io.StringIO()
    render(collect(config), out)
    text = out.getvalue()

    assert "文档 2 篇" in text
    assert "按来源" in text
    assert "字段覆盖" in text
