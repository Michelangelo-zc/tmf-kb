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
    assert stats.relations == 0
    assert stats.clause_refs == 0
    assert stats.clause_resolved == 0
    assert stats.by_source == {"safe": 2}
    # 还没跑 analyze：层级/状态都落到「未知」桶
    assert stats.by_level == {"未知": 2}
    assert stats.by_status == {"未知": 2}
    assert stats.average_quality == 0  # 还没跑 analyze
    assert stats.reviews == 0
    # safe 记录没有独立详情页，正文直接来自列表详情页
    assert stats.details == 0
    assert stats.missing_details == 2
    # 还没 render，交付目录里没有 md
    assert stats.kb_files == 0
    assert stats.kb_bytes == 0


def test_collect_kb_size_after_render(crawled_project):
    """stats 的知识库统计读 knowledge-base/ 下的 md 文件。"""
    from tmfkb.render.markdown import render_all

    config = crawled_project
    index_source(config, "safe", out=io.StringIO())
    render_all(config, sources=["safe"], out=io.StringIO())

    stats = collect(config)
    assert stats.kb_files == 2
    assert stats.kb_bytes > 0


def test_collect_clause_resolution(crawled_project):
    """引用解析率 = resolved 的条文引用 / 全部条文引用。"""
    from tmfkb.store import RecordStore

    config = crawled_project
    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    records = store.load()
    records["safe/27781"]["clause_refs"] = [
        {
            "from_article": 3,
            "to_title_raw": "中华人民共和国外汇管理条例",
            "to_key": "safe/27935",
            "to_article": 5,
            "kind": "引用",
            "resolved": True,
        },
        {
            "from_article": 7,
            "to_title_raw": "某未登记办法",
            "to_key": None,
            "to_article": None,
            "kind": "依据",
            "resolved": False,
        },
    ]
    store.upsert(list(records.values()))
    index_source(config, "safe", out=io.StringIO())

    stats = collect(config)
    assert stats.clause_refs == 2
    assert stats.clause_resolved == 1
    assert stats.top_unresolved == [("某未登记办法", 1)]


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
    assert "按效力层级" in text
    assert "按效力状态" in text
    assert "字段覆盖" in text
    assert "引用解析率 0.0%" in text  # 还没有条文引用
    assert "知识库 0 个 md" in text
