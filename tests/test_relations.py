"""关系构建测试。

重点验证「宁可缺边不可错边」：
  · 目标不在库里 → 不建边，记入未解析
  · 标题包含匹配必须唯一且够长
  · 文号相同 → same_doc，且方向指向正文最全的那条
"""

from __future__ import annotations

import pytest

from tmfkb.extract.fields import BasisRef, ChangeRef
from tmfkb.extract.refs import KIND_CITE, RefCandidate, resolve_refs
from tmfkb.relations import (
    AMENDS,
    IMPLEMENTS,
    REFERENCES,
    REPEALS,
    SAME_DOC,
    build_index,
    build_relations,
    build_same_doc_edges,
    normalize_name,
)


def record(
    key: str,
    title: str,
    doc_no_norm: str | None = None,
    body_chars: int = 1000,
    article_count: int | None = None,
):
    result = {
        "doc_key": key,
        "title": title,
        "doc_no_norm": doc_no_norm,
        "body_chars": body_chars,
    }
    if article_count is not None:
        result["article_count"] = article_count
    return result


RECORDS = [
    record("safe/1", "银行外汇业务尽职免责规定（试行）"),
    record("safe/2", "国家外汇管理局关于印发《银行外汇业务尽职免责规定（试行）》的通知"),
    record("safe/3", "完全无关的文件"),
]


# ── 索引与匹配 ──────────────────────────────────────────────


def test_normalize_name_strips_brackets_and_spaces():
    assert normalize_name("《中华人民共和国 增值税法》") == "中华人民共和国增值税法"


def test_resolve_exact_title():
    index = build_index(RECORDS)
    key, how = index.resolve("银行外汇业务尽职免责规定（试行）")
    assert key == "safe/1"
    assert how == "exact"


def test_resolve_by_doc_no():
    index = build_index(RECORDS + [record("fgk/9", "某公告", "财税(2026)9号")])
    key, how = index.resolve("财税(2026)9号")
    assert key == "fgk/9"
    assert how == "exact"


def test_resolve_alias():
    """公文里写简称《征管法》，简称表负责展开成正题名。"""
    index = build_index(
        [record("fgk/1", "中华人民共和国税收征收管理法")],
        aliases={"征管法": "中华人民共和国税收征收管理法"},
    )
    assert index.resolve("《征管法》") == ("fgk/1", "alias")


def test_resolve_prefix_both_directions():
    """库里题名与引用写法只差「中华人民共和国」前缀时，两边都要能对上。"""
    full = build_index([record("fgk/1", "中华人民共和国税收征收管理法")])
    short = build_index([record("fgk/2", "税收征收管理法")])
    assert full.resolve("税收征收管理法") == ("fgk/1", "prefix")
    assert short.resolve("中华人民共和国税收征收管理法") == ("fgk/2", "prefix")


def test_resolve_contains_unique():
    """引用常省掉「关于印发…的通知」这类外壳，唯一包含匹配兜底。"""
    index = build_index(
        [
            record(
                "safe/2",
                "国家外汇管理局关于印发《银行外汇业务尽职免责规定（试行）》的通知",
            )
        ]
    )
    key, how = index.resolve("银行外汇业务尽职免责规定（试行）")
    assert key == "safe/2"
    assert how == "contains"


def test_article_count_is_indexed():
    index = build_index(
        [record("safe/1", "银行外汇业务尽职免责规定（试行）", article_count=12)]
    )
    assert index.article_count("safe/1") == 12
    assert index.article_count("safe/unknown") is None


def test_title_of_returns_record_title():
    index = build_index(RECORDS)
    assert index.title_of("safe/2") == (
        "国家外汇管理局关于印发《银行外汇业务尽职免责规定（试行）》的通知"
    )
    assert index.title_of("safe/unknown") == ""


def test_resolve_short_name_rejected():
    """四个字的简称不能乱连到长标题上。"""
    index = build_index(RECORDS)
    key, how = index.resolve("尽职")
    assert key is None
    assert how == "none"


def test_resolve_unknown():
    index = build_index(RECORDS)
    assert index.resolve("不存在的文件") == (None, "none")


# ── 关系 ────────────────────────────────────────────────────


def build(**kwargs):
    defaults = dict(
        doc_key="safe/9",
        title="某公告",
        citations=[],
        basis=[],
        changes=[],
        index=build_index(RECORDS),
    )
    defaults.update(kwargs)
    return build_relations(**defaults)


def test_basis_creates_implements():
    relations, _ = build(basis=[BasisRef(title="银行外汇业务尽职免责规定（试行）", kind="规定", evidence="根据…制定")])
    assert relations[0]["type"] == IMPLEMENTS
    assert relations[0]["to_key"] == "safe/1"
    assert relations[0]["confidence"] == pytest.approx(0.95)


def test_citation_creates_references():
    relations, unresolved = build(citations=["银行外汇业务尽职免责规定（试行）"])
    assert relations[0]["type"] == REFERENCES
    assert unresolved == []


def test_unresolved_citation_is_recorded_not_guessed():
    relations, unresolved = build(citations=["不存在的规定"])
    assert relations == []
    assert unresolved == ["不存在的规定"]


def test_repeal_creates_edge():
    relations, _ = build(
        changes=[
            ChangeRef(
                action="repeal",
                title="银行外汇业务尽职免责规定（试行）",
                article_no=None,
                evidence="《银行外汇业务尽职免责规定（试行）》同时废止",
            )
        ]
    )
    assert relations[0]["type"] == REPEALS


def test_amend_creates_edge():
    relations, _ = build(
        changes=[
            ChangeRef(
                action="amend",
                title="银行外汇业务尽职免责规定（试行）",
                article_no=3,
                evidence="将《银行外汇业务尽职免责规定（试行）》第三条修改为",
            )
        ]
    )
    assert relations[0]["type"] == AMENDS


def test_no_self_loop():
    relations, _ = build(doc_key="safe/1", citations=["银行外汇业务尽职免责规定（试行）"])
    assert relations == []


def test_basis_not_duplicated_as_reference():
    relations, _ = build(
        citations=["银行外汇业务尽职免责规定（试行）"],
        basis=[BasisRef(title="银行外汇业务尽职免责规定（试行）", kind="规定", evidence="根据")],
    )
    types = [rel["type"] for rel in relations]
    assert types == [IMPLEMENTS]


# ── same_doc ────────────────────────────────────────────────


def test_same_doc_points_to_richest_copy():
    records = [
        record("fgk/1", "某公告", "财税(2026)9号", body_chars=100),
        record("safe/2", "某公告", "财税(2026)9号", body_chars=900),
    ]
    edges = build_same_doc_edges(records)
    assert edges["fgk/1"][0]["type"] == SAME_DOC
    assert edges["fgk/1"][0]["to_key"] == "safe/2"
    assert "safe/2" not in edges  # 主记录自己不需要指出去


def test_same_doc_ignores_unique_docs():
    assert build_same_doc_edges([record("fgk/1", "A", "甲(2026)1号")]) == {}


def test_same_doc_ignores_missing_doc_no():
    records = [record("fgk/1", "A"), record("fgk/2", "B")]
    assert build_same_doc_edges(records) == {}


# ── 条文引用（v2 起由 extract/refs.py 负责）────────────────


def test_ref_article_beyond_indexed_count_is_rejected():
    """目标只切出 5 条，引用「第九十九条」显然是抄错了，不建边。"""
    index = build_index(
        [record("safe/1", "银行外汇业务尽职免责规定（试行）", article_count=5)]
    )
    out = resolve_refs(
        [
            RefCandidate(
                law="银行外汇业务尽职免责规定（试行）",
                article=99,
                kind=KIND_CITE,
                quote="……第九十九条……",
            )
        ],
        from_key="safe/9",
        from_article=1,
        index=index,
    )
    assert len(out) == 1
    assert out[0]["resolved"] is False
    assert out[0]["to_key"] is None
    assert "条号越界" in out[0]["reason"]


def test_repeal_exclusion_is_ignored():
    """「除《X》……以外，其他一律废止」不是在废止 X。"""
    relations, _ = build(
        changes=[
            ChangeRef(
                action="repeal",
                title="银行外汇业务尽职免责规定（试行）",
                article_no=None,
                evidence="除《银行外汇业务尽职免责规定（试行）》以外，其他文件一律废止",
            )
        ]
    )
    assert relations == []


def test_repeal_without_book_title_is_ignored():
    """句子里没有《标题》时，不凭相似度建废止边。"""
    relations, _ = build(
        changes=[
            ChangeRef(
                action="repeal",
                title="银行外汇业务尽职免责规定（试行）",
                article_no=None,
                evidence="以前执行的相关规定同时废止",
            )
        ]
    )
    assert relations == []
