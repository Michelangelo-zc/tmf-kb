"""检索测试：分词查询、bm25 排序、片段、AND/OR 策略。"""

from __future__ import annotations

import io
import json

from tmfkb.db import connect
from tmfkb.index import index_source
from tmfkb.search import (
    MODE_AND,
    MODE_EMPTY,
    MODE_OR,
    format_result,
    make_snippet,
    search,
    to_json,
)


def build(crawled_project):
    config = crawled_project
    index_source(config, "safe", out=io.StringIO())
    return config, connect(config.paths.db_path)


def test_search_finds_chinese_term(crawled_project):
    config, conn = build(crawled_project)
    try:
        result = search(conn, "跨国公司")
    finally:
        conn.close()

    assert result.mode == MODE_AND
    assert result.total >= 1
    assert any(hit.doc_key == "safe/27781" for hit in result.hits)


def test_search_returns_title_and_metadata(crawled_project):
    config, conn = build(crawled_project)
    try:
        result = search(conn, "跨国公司")
    finally:
        conn.close()

    hit = next(h for h in result.hits if h.doc_key == "safe/27781")
    assert "跨境资金集中运营" in hit.title
    assert hit.doc_no == "银发〔2026〕163号"
    assert hit.issue_date == "2026-08-14"
    assert hit.source_key == "safe"
    assert hit.md_path is None or hit.md_path.endswith(".md")


def test_search_snippet_highlights(crawled_project):
    config, conn = build(crawled_project)
    try:
        result = search(conn, "资金池")
    finally:
        conn.close()

    assert result.hits
    assert "«" in result.hits[0].snippet


def test_search_no_hit(crawled_project):
    config, conn = build(crawled_project)
    try:
        result = search(conn, "完全不存在的词xyz")
    finally:
        conn.close()

    assert result.total == 0
    assert result.hits == []


def test_search_empty_query(crawled_project):
    config, conn = build(crawled_project)
    try:
        result = search(conn, "的 了 和")
    finally:
        conn.close()

    assert result.mode == MODE_EMPTY
    assert result.hits == []


def test_search_falls_back_to_or(crawled_project):
    """两三个词里只有一个能命中时，放宽为任一匹配，避免直接返回空。"""
    config, conn = build(crawled_project)
    try:
        result = search(conn, "跨国公司 量子纠缠")
    finally:
        conn.close()

    assert result.mode == MODE_OR
    assert result.total >= 1


def test_search_does_not_relax_long_queries(crawled_project):
    """词太多时不做 OR 放宽——否则「任意一个词出现」等于把全库捞出来。"""
    config, conn = build(crawled_project)
    try:
        result = search(conn, "完全不存在的词xyz")
    finally:
        conn.close()

    assert result.total == 0
    assert result.mode == MODE_AND


def test_search_respects_limit_and_reports_total(crawled_project):
    config, conn = build(crawled_project)
    try:
        result = search(conn, "外汇", limit=1)
    finally:
        conn.close()

    assert result.count <= 1
    assert result.total >= result.count


def test_search_source_filter(crawled_project):
    config, conn = build(crawled_project)
    try:
        assert search(conn, "跨国公司", source="safe").total >= 1
        assert search(conn, "跨国公司", source="fgk").total == 0
    finally:
        conn.close()


def test_title_weight_beats_body_mention(crawled_project):
    """标题命中应排在正文顺带提及之前。"""
    config, conn = build(crawled_project)
    try:
        result = search(conn, "跨国公司")
    finally:
        conn.close()

    assert result.hits[0].doc_key == "safe/27781"  # 标题里就有「跨国公司」


# ── 片段 ────────────────────────────────────────────────────


def test_snippet_picks_window_covering_more_tokens():
    body = "前面无关内容。" * 5 + "这里提到资金池业务。" + "后面无关。" * 5
    snippet = make_snippet(body, ["资金", "池"])
    assert "«资金»«池»" in snippet


def test_snippet_adds_ellipsis_when_truncated():
    body = "前缀" * 100 + "关键词" + "后缀" * 100
    snippet = make_snippet(body, ["关键词"], width=40)
    assert snippet.startswith("…")
    assert snippet.endswith("…")


def test_snippet_without_match_returns_head():
    snippet = make_snippet("一段没有任何查询词的文字", ["不存在"])
    assert snippet


def test_snippet_empty_body():
    assert make_snippet("", ["资金"]) == ""


def test_snippet_collapses_newlines():
    snippet = make_snippet("第一行\n第二行" + "资金" + "\n第三行", ["资金"])
    assert "\n" not in snippet


# ── 输出 ────────────────────────────────────────────────────


def test_format_result_contains_title_and_metadata(crawled_project):
    config, conn = build(crawled_project)
    try:
        result = search(conn, "跨国公司")
    finally:
        conn.close()

    out = io.StringIO()
    format_result(result, out)
    text = out.getvalue()

    assert "命中" in text or "共" in text
    assert "银发〔2026〕163号" in text
    assert "safe" in text


def test_format_result_no_hit_message(crawled_project):
    config, conn = build(crawled_project)
    try:
        result = search(conn, "完全不存在的词xyz")
    finally:
        conn.close()

    out = io.StringIO()
    format_result(result, out)
    assert "没有命中" in out.getvalue()


def test_to_json_is_parseable(crawled_project):
    config, conn = build(crawled_project)
    try:
        payload = json.loads(to_json(search(conn, "跨国公司")))
    finally:
        conn.close()

    assert payload["query"] == "跨国公司"
    assert payload["total"] >= 1
    assert payload["hits"][0]["doc_key"].startswith("safe/")
