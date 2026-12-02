"""中文分词测试。

分词质量直接决定检索质量，所以这里既测「切得对」，也测「查询和正文
用同一套切法」——两边不一致，就会出现「明明有这个词却搜不到」。
"""

from __future__ import annotations

from tmfkb.tokenize import query_tokens, segment, segment_joined


def test_segment_splits_words():
    tokens = segment("跨国公司本外币跨境资金集中运营业务")
    assert "跨国公司" in tokens
    assert "跨境" in tokens


def test_segment_drops_punctuation():
    tokens = segment("（以下简称资金池业务），是指")
    assert "（" not in tokens
    assert "，" not in tokens
    assert "资金" in tokens


def test_segment_keeps_numbers():
    assert "2026" in segment("自2026年9月29日起施行")


def test_segment_empty():
    assert segment("") == []
    assert segment(None) == []
    assert segment("，。！？") == []


def test_segment_joined_is_space_separated():
    joined = segment_joined("跨境资金")
    assert " " in joined
    assert "  " not in joined


def test_query_tokens_removes_stopwords():
    """「的」这类词进查询只会拉低召回。"""
    assert "的" not in query_tokens("跨境电商的政策")


def test_query_tokens_dedupes():
    tokens = query_tokens("资金 资金 资金池")
    assert tokens.count("资金") <= 1


def test_query_tokens_keeps_order():
    tokens = query_tokens("境外贷款")
    assert tokens[0] == "境外"


def test_query_tokens_empty():
    assert query_tokens("的 了 和") == []
    assert query_tokens("") == []


def test_query_and_body_segmentation_agree():
    """查询词必须能在正文分词结果里原样找到，否则永远搜不到。"""
    body = "跨国公司本外币跨境资金集中运营业务（以下简称资金池业务）"
    body_tokens = set(segment(body))
    for token in query_tokens("资金池"):
        assert token in body_tokens
