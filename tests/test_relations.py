"""关系构建测试。

重点验证「宁可缺边不可错边」：
  · 目标不在库里 → 不建边，记入未解析
  · 标题包含匹配必须唯一且够长
  · 文号相同 → same_doc，且方向指向正文最全的那条
"""

from __future__ import annotations

import pytest

from tmfkb.extract.fields import BasisRef, ChangeRef
from tmfkb.relations import (
    AMENDS,
    IMPLEMENTS,
    REFERENCES,
    REPEALS,
    SAME_DOC,
    build_index,
    build_relations,
    build_same_doc_edges,
    extract_clause_refs,
    normalize_name,
)


def record(key: str, title: str, doc_no_norm: str | None = None, body_chars: int = 1000):
    return {
        "doc_key": key,
        "title": title,
        "doc_no_norm": doc_no_norm,
        "body_chars": body_chars,
    }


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


def test_resolve_contains_unique():
    """引用常省掉「关于发布…的通知」这类前后缀。"""
    index = build_index(RECORDS)
    key, how = index.resolve("国家外汇管理局关于印发《银行外汇业务尽职免责规定（试行）》的通知")
    assert key == "safe/2"
    assert how == "exact"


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
        changes=[ChangeRef(action="repeal", title="银行外汇业务尽职免责规定（试行）", article_no=None, evidence="予以废止")]
    )
    assert relations[0]["type"] == REPEALS


def test_amend_creates_edge():
    relations, _ = build(
        changes=[ChangeRef(action="amend", title="银行外汇业务尽职免责规定（试行）", article_no=3, evidence="修改为")]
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
        record("sh/2", "某公告", "财税(2026)9号", body_chars=900),
    ]
    edges = build_same_doc_edges(records)
    assert edges["fgk/1"][0]["type"] == SAME_DOC
    assert edges["fgk/1"][0]["to_key"] == "sh/2"
    assert "sh/2" not in edges  # 主记录自己不需要指出去


def test_same_doc_ignores_unique_docs():
    assert build_same_doc_edges([record("fgk/1", "A", "甲(2026)1号")]) == {}


def test_same_doc_ignores_missing_doc_no():
    records = [record("fgk/1", "A"), record("fgk/2", "B")]
    assert build_same_doc_edges(records) == {}


# ── 条款引用 ────────────────────────────────────────────────


def test_clause_refs_extracted():
    text = "根据《中华人民共和国增值税法》第二十二条的规定，纳税人不得抵扣。"
    refs = extract_clause_refs(text)
    assert refs[0]["law"] == "中华人民共和国增值税法"
    assert refs[0]["article_no"] == 22


def test_clause_refs_skip_self_reference():
    refs = extract_clause_refs("本条例第五条规定的情形除外。")
    assert refs == []


def test_clause_refs_dedupe():
    text = "《增值税法》第十二条、第十二条"
    refs = extract_clause_refs(text)
    assert len(refs) == 1
