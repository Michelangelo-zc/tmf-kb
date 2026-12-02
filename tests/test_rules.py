"""文号归一化的测试。

文号是全库去重的依据（开发文档 §5 的 doc_no_norm），
它错一位，两个源里的同一份文件就会被当成两份。
"""

from __future__ import annotations

import pytest

from tmfkb.extract.rules import find_doc_no, normalize_doc_no, split_doc_no


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("银发〔2026〕163号", "银发(2026)163号"),
        ("沪税发〔2026〕50号", "沪税发(2026)50号"),
        ("税总函〔2025〕123号", "税总函(2025)123号"),
        ("银发[2026]163号", "银发(2026)163号"),
        ("银发（2026）163号", "银发(2026)163号"),
        ("银发 〔2026〕 163 号", "银发(2026)163号"),
        ("银发〔２０２６〕１６３号", "银发(2026)163号"),  # 全角数字
        ("国家税务总局公告2026年第12号", "国家税务总局公告2026年第12号"),
        ("财政部 税务总局公告2026年第25号", "财政部税务总局公告2026年第25号"),
    ],
)
def test_normalize_doc_no(raw, expected):
    assert normalize_doc_no(raw) == expected


def test_normalize_doc_no_empty():
    assert normalize_doc_no(None) is None
    assert normalize_doc_no("") is None
    assert normalize_doc_no("   ") is None


def test_normalize_doc_no_keeps_unknown_shape():
    """认不出结构也别丢，压缩后留着给人看。"""
    assert normalize_doc_no(" 随便 写 的 号 ") == "随便写的号"


def test_normalize_doc_no_rejects_absurdly_long():
    assert normalize_doc_no("号" * 100) is None


def test_split_doc_no_bracket():
    parts = split_doc_no("银发〔2026〕163号")
    assert parts == {"form": "bracket", "org": "银发", "year": "2026", "num": "163"}


def test_split_doc_no_notice():
    parts = split_doc_no("国家税务总局公告2026年第12号")
    assert parts is not None
    assert parts["form"] == "notice"
    assert parts["year"] == "2026"
    assert parts["num"] == "12"


def test_split_doc_no_unrecognized():
    assert split_doc_no("随便写的号") is None


# ── 形态二：令 / 公告 + 〔年份〕 + 第 N 号 ────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("中国人民银行令〔2025〕第13号", "中国人民银行令(2025)第13号"),
        (
            "中国人民银行 国家外汇管理局公告〔2024〕第19号",
            "中国人民银行国家外汇管理局公告(2024)第19号",
        ),
        (
            "中国人民银行 中国证监会 国家外汇局公告〔2025〕第21号",
            "中国人民银行中国证监会国家外汇局公告(2025)第21号",
        ),
    ],
)
def test_normalize_order_form(raw, expected):
    assert normalize_doc_no(raw) == expected


def test_split_doc_no_order_form():
    parts = split_doc_no("中国人民银行令〔2025〕第13号")
    assert parts == {
        "form": "order",
        "org": "中国人民银行",
        "kind": "令",
        "year": "2025",
        "num": "13",
    }


# ── find_doc_no：从标题/正文里找文号 ────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "中国人民银行令〔2025〕第13号（银行间外汇市场管理规定）",
            "中国人民银行令〔2025〕第13号",
        ),
        ("关于某某事项的通知（银发〔2026〕163号）", "银发〔2026〕163号"),
        ("国家税务总局公告2026年第12号", "国家税务总局公告2026年第12号"),
        ("这份文件没有文号", None),
        ("", None),
        (None, None),
    ],
)
def test_find_doc_no(text, expected):
    assert find_doc_no(text) == expected


def test_find_doc_no_preserves_original_brackets():
    """返回的是原文片段，不能被转成半角括号——doc_no 是要展示给人看的。"""
    found = find_doc_no("中国人民银行令〔2025〕第13号")
    assert found is not None
    assert "〔" in found and "〕" in found
