"""条文引用的抽取与解析：宁可缺边，不可错边。"""

from __future__ import annotations

from tmfkb.extract.refs import (
    KIND_BASIS,
    KIND_CITE,
    KIND_DEFINE,
    RefCandidate,
    clean_law,
    detect_local_aliases,
    extract_refs,
    resolve_refs,
)
from tmfkb.relations import build_index


def _index(*records, aliases=None):
    return build_index(list(records), aliases=aliases or {})


def doc(key, title, articles=0, doc_no=None):
    return {
        "doc_key": key,
        "title": title,
        "doc_no_norm": doc_no,
        "article_count": articles,
    }


def test_extract_simple_citation():
    refs = extract_refs("根据《中华人民共和国增值税法》第二十二条的规定，不得抵扣。")
    assert len(refs) == 1
    assert refs[0].law == "中华人民共和国增值税法"
    assert refs[0].article == 22
    assert refs[0].kind == KIND_BASIS


def test_extract_definition_quote():
    text = "《中华人民共和国税收征收管理法》第三十二条所称“滞纳金”，是指按日加收的款项。"
    refs = extract_refs(text)
    assert refs[0].kind == KIND_DEFINE
    assert "滞纳金" in refs[0].quote


def test_extract_plain_citation_kind():
    refs = extract_refs("纳税人的登记管理，适用《增值税一般纳税人登记管理办法》第九条。")
    assert refs[0].kind == KIND_CITE


def test_extract_dedupes_same_law_and_article():
    refs = extract_refs("《增值税法》第十二条与《增值税法》第十二条内容一致。")
    assert len(refs) == 1


def test_extract_ignores_generic_names():
    refs = extract_refs("按照本办法第三条规定执行。", ignore=["本办法"])
    assert refs == []


def test_clean_law_strips_book_marks_and_trailing_de():
    assert clean_law("《中华人民共和国合同法》") == "中华人民共和国合同法"
    assert clean_law(" 增值税法 的") == "增值税法"


def test_resolve_exact_and_prefix():
    index = _index(
        doc("fgk/a", "中华人民共和国税收征收管理法", 94),
        doc("fgk/b", "中华人民共和国企业所得税法", 60),
    )
    assert index.resolve("中华人民共和国税收征收管理法")[1] == "exact"
    assert index.resolve("税收征收管理法") == ("fgk/a", "prefix")
    assert index.resolve("企业所得税法") == ("fgk/b", "prefix")


def test_resolve_alias_table():
    index = _index(
        doc("fgk/a", "中华人民共和国税收征收管理法", 94),
        aliases={"征管法": "中华人民共和国税收征收管理法"},
    )
    target, how = index.resolve("征管法")
    assert (target, how) == ("fgk/a", "alias")


def test_resolve_refs_builds_edge_and_record():
    index = _index(
        doc("fgk/a", "中华人民共和国增值税法", 38),
        aliases={"增值税法": "中华人民共和国增值税法"},
    )
    out = resolve_refs(
        [RefCandidate(law="增值税法", article=22, kind=KIND_CITE, quote="……")],
        from_key="fgk/b",
        from_article=3,
        index=index,
    )
    assert out[0]["resolved"] is True
    assert out[0]["to_key"] == "fgk/a"
    assert out[0]["to_article"] == 22
    assert out[0]["from_article"] == 3


def test_resolve_refs_rejects_out_of_range_article():
    index = _index(
        doc("fgk/a", "中华人民共和国增值税法", 38),
        aliases={"增值税法": "中华人民共和国增值税法"},
    )
    out = resolve_refs(
        [RefCandidate(law="增值税法", article=99, kind=KIND_CITE, quote="……")],
        from_key="fgk/b",
        from_article=None,
        index=index,
    )
    assert out[0]["resolved"] is False
    assert "条号越界" in out[0]["reason"]


def test_resolve_refs_skips_self_reference():
    index = _index(doc("fgk/a", "中华人民共和国增值税法", 38))
    out = resolve_refs(
        [RefCandidate(law="中华人民共和国增值税法", article=2, kind=KIND_CITE, quote="……")],
        from_key="fgk/a",
        from_article=1,
        index=index,
    )
    assert out == []


def test_resolve_refs_keeps_unresolved_for_later():
    index = _index(doc("fgk/a", "中华人民共和国增值税法", 38))
    out = resolve_refs(
        [RefCandidate(law="民法典", article=5, kind=KIND_CITE, quote="……")],
        from_key="fgk/b",
        from_article=None,
        index=index,
    )
    assert out[0]["resolved"] is False
    assert out[0]["to_title_raw"] == "民法典"


def test_extract_bare_reference_with_known_name():
    """公文里大量出现「增值税法第三条」，不带书名号。"""
    refs = extract_refs(
        "增值税法第三条所称货物，包括有形动产、电力、热力、气体等。",
        names={"中华人民共和国增值税法", "增值税法"},
    )
    assert len(refs) == 1
    assert refs[0].law == "增值税法"
    assert refs[0].article == 3
    assert refs[0].kind == KIND_DEFINE


def test_extract_bare_reference_needs_known_name():
    """名字表里没有的，一律不认 —— 宁可漏，不可错连。"""
    refs = extract_refs("某部没登记的法律第三条规定了……", names={"中华人民共和国增值税法"})
    assert refs == []


def test_local_alias_expands_short_name():
    text = (
        "《中华人民共和国增值税法》（以下简称增值税法）自2026年1月1日起施行。"
        "增值税法第二十条规定了核定销售额的情形。"
    )
    local = detect_local_aliases(text)
    assert local == {"增值税法": "中华人民共和国增值税法"}

    refs = extract_refs(
        text, names={"中华人民共和国增值税法", "增值税法"}, local_aliases=local
    )
    assert refs[0].law == "中华人民共和国增值税法"
    assert refs[0].article == 20


def test_bare_self_reference_is_ignored():
    refs = extract_refs(
        "本条例第三条规定的情形，依照本条例第五条处理。",
        names={"中华人民共和国增值税法实施条例", "本条例"},
        ignore=["本条例"],
    )
    assert refs == []
