"""条文切分与中文序号。"""

from __future__ import annotations

import pytest

from tmfkb.extract.articles import (
    KIND_ARTICLE,
    KIND_CHAPTER,
    KIND_PREAMBLE,
    chinese_to_int,
    segment,
)
from tmfkb.extract.structure import KIND_PARAGRAPH, Block


def para(text: str) -> Block:
    return Block(kind=KIND_PARAGRAPH, text=text)


def test_chinese_to_int_covers_common_forms():
    assert chinese_to_int("一") == 1
    assert chinese_to_int("十") == 10
    assert chinese_to_int("十二") == 12
    assert chinese_to_int("二十二") == 22
    assert chinese_to_int("一百零三") == 103
    assert chinese_to_int("120") == 120
    assert chinese_to_int("") is None
    assert chinese_to_int("甲") is None


def test_segment_chapter_and_articles():
    blocks = [
        para("第一章 总则"),
        para("第一条 为了规范管理，制定本办法。"),
        para("第二条 本办法所称资金池，是指……"),
        para("第二章 附则"),
        para("第三条 本办法自发布之日起施行。"),
    ]
    doc = segment(blocks)

    assert doc.has_structure is True
    assert doc.article_count == 3
    kinds = [section.kind for section in doc.sections if section.kind != KIND_PREAMBLE]
    assert kinds[0] == KIND_CHAPTER
    assert kinds[1] == KIND_ARTICLE

    first = doc.articles[0]
    assert first.number == 1
    assert first.label == "第一条"
    assert first.anchor == "art-1"
    # 标题里的「第一条」不应重复出现在正文块里
    assert first.blocks[0].text.startswith("为了规范管理")

    chapters = [s for s in doc.sections if s.kind == KIND_CHAPTER]
    assert chapters[0].anchor == "ch-1"
    assert doc.by_number()[3].label == "第三条"


def test_segment_without_articles_is_flat():
    doc = segment([para("各分局："), para("现就有关事项通知如下。")])
    assert doc.has_structure is False
    assert doc.article_count == 0
    assert len(doc.sections) == 1
    assert doc.sections[0].kind == KIND_PREAMBLE


def test_article_continuation_paragraphs_stay_in_article():
    doc = segment(
        [
            para("第一条 下列情形，免征增值税："),
            para("（一）销售自产农产品；"),
            para("（二）避孕药品和用具。"),
            para("第二条 本办法自发布之日起施行。"),
        ]
    )
    first = doc.articles[0]
    assert len(first.blocks) == 3
    assert "销售自产农产品" in first.text


def test_duplicate_article_numbers_get_unique_anchors():
    doc = segment(
        [
            para("第一条 甲。"),
            para("第二条 乙。"),
            para("第一条 丙。"),
        ]
    )
    anchors = [section.anchor for section in doc.articles]
    assert len(set(anchors)) == len(anchors)
    assert "art-1" in anchors and "art-1-2" in anchors


def test_inline_article_reference_is_not_a_new_article():
    """「第五条第（一）项」是句子里的片段，不能当成新的条。"""
    doc = segment(
        [
            para("第一条 甲。"),
            para("第五条第（一）项规定的货物，适用零税率。"),
            para("第二条 乙。"),
        ]
    )
    assert doc.article_count == 2


@pytest.mark.parametrize("raw", ["一", "十二", "九十九", "一百零八"])
def test_article_numbers_round_trip(raw: str):
    value = chinese_to_int(raw)
    assert value is not None and value > 0
