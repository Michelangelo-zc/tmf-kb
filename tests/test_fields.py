"""规则抽取测试：关键词、摘要、文种、生效日期、依据、废止/修改。"""

from __future__ import annotations

import pytest

from tmfkb.extract.fields import (
    chinese_to_int,
    detect_doc_type,
    extract_basis,
    extract_changes,
    extract_citations,
    extract_effective_date,
    extract_fields,
    extract_keywords,
    extract_summary,
)


# ── 生效日期 ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("本公告自2026年12月1日起施行。", "2026-12-01"),
        ("自 2026 年 1 月 1 日起实施", "2026-01-01"),
        ("自2025年7月1日起执行", "2025-07-01"),
        ("本公告自公布之日起施行", None),
        ("", None),
        ("自2026年13月40日起施行", None),  # 非法日期
    ],
)
def test_extract_effective_date(text, expected):
    assert extract_effective_date(text) == expected


# ── 文种 ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("doc_no", "title", "expected"),
    [
        ("财政部 税务总局公告2026年第25号", "关于增值税的公告", "公告"),
        ("中国人民银行令〔2025〕第13号", "银行间外汇市场管理规定", "令"),
        ("汇发〔2025〕47号", "关于进一步便利外汇资金结算的通知", "通知"),
        ("税总货劳函〔2026〕214号", "关于发布出口退税率文库的通知", "函"),
        # 文种看标题结尾：「关于发布《X管理办法》的公告」本身是一份公告
        (None, "关于发布《X管理办法》的公告", "公告"),
        (None, "境内单位代扣代缴自然人增值税管理办法", "办法"),
        (None, "某某实施细则", "实施细则"),
        (None, "关于促进航空保税维修高质量发展的意见", "意见"),
        (None, "没有明显文种", None),
    ],
)
def test_detect_doc_type(doc_no, title, expected):
    assert detect_doc_type(doc_no, title) == expected


def test_doc_type_prefers_doc_no_over_title():
    """标题里提到「公告」不代表文种是公告，文号更可靠。"""
    assert detect_doc_type("汇发〔2025〕47号", "关于某某公告的通知") == "通知"


# ── 依据 ────────────────────────────────────────────────────


def test_extract_basis_single():
    text = "根据《中华人民共和国增值税法》及其实施条例的有关规定，制定本公告。"
    basis = extract_basis(text)
    assert basis
    assert basis[0].title == "中华人民共和国增值税法"


def test_extract_basis_list():
    text = "根据《中华人民共和国增值税法》《中华人民共和国税收征收管理法》有关规定，现公告如下。"
    titles = [b.title for b in extract_basis(text)]
    assert "中华人民共和国增值税法" in titles
    assert "中华人民共和国税收征收管理法" in titles


def test_extract_basis_empty():
    assert extract_basis("本公告与上位法无关。") == []


# ── 废止 / 修改 ─────────────────────────────────────────────


def test_extract_repeal():
    text = "《国家外汇管理局关于某某事项的通知》（汇发〔2019〕1号）予以废止。"
    changes = extract_changes(text)
    assert any(c.action == "repeal" for c in changes)


def test_extract_amend():
    text = "将《增值税暂行条例》第十条修改为：纳税人应当……"
    changes = extract_changes(text)
    amend = next(c for c in changes if c.action == "amend")
    assert amend.title == "增值税暂行条例"
    assert amend.article_no == 10


def test_extract_changes_empty():
    assert extract_changes("本公告自发布之日起执行。") == []


# ── 引用 ────────────────────────────────────────────────────


def test_extract_citations_dedupes():
    text = "根据《甲办法》和《乙条例》，《甲办法》另有规定的除外。"
    assert extract_citations(text) == ["甲办法", "乙条例"]


# ── 摘要 ────────────────────────────────────────────────────


def test_summary_skips_greeting():
    body = "各省、自治区、直辖市人民政府：\n为进一步便利企业办理业务，现将有关事项公告如下。"
    summary = extract_summary(body)
    assert "各省" not in summary
    assert "为进一步便利企业" in summary


def test_summary_keeps_body_sentence_ending_with_colon():
    """「现就有关事项公告如下：」也以冒号结尾，但它是正文，不能当称呼跳过。"""
    body = "各省、自治区人民政府：\n根据《增值税法》，现就有关事项公告如下：\n一、……"
    summary = extract_summary(body)
    assert "各省" not in summary
    assert "根据《增值税法》" in summary


def test_summary_strips_addressee_glued_to_body():
    """总局接口的正文里，称呼和正文挤在同一段（用全角空格分隔）。

    真实例子：集成电路设计企业认定管理办法的开头就是
    「各省、自治区…财政厅（局）：　　为贯彻落实…」，整段只有结尾才有句号，
    所以按「以冒号结尾」判断称呼的老逻辑会漏掉它，摘要里留下一串厅局名。
    """
    body = (
        "各省、自治区、直辖市及计划单列市工业和信息化主管部门、发展改革委、财政厅（局）："
        "　　为贯彻落实《国务院关于印发进一步鼓励软件产业和集成电路产业发展若干政策的通知》，"
        "加强集成电路设计企业认定工作，特制定本办法。"
    )
    summary = extract_summary(body)
    assert summary.startswith("为贯彻落实")
    assert "各省" not in summary


def test_summary_keeps_numbered_heading():
    """「一、总则：」是编号小标题，剥掉就等于把标题吃掉了。"""
    body = "一、总则：本办法适用于境内企业。"
    assert extract_summary(body).startswith("一、总则")


def test_summary_truncates():
    body = "很长的内容。" * 100
    summary = extract_summary(body, max_chars=50)
    assert len(summary) <= 51


def test_summary_empty():
    assert extract_summary("") == ""


# ── 关键词 ──────────────────────────────────────────────────


def test_keywords_from_policy_text():
    text = (
        "跨国公司本外币跨境资金集中运营业务，是指跨国公司根据自身经营和管理需要，"
        "集中运营管理境内外本外币资金，开展资金归集和余缺调剂、经常项目资金集中收付。"
    )
    keywords = extract_keywords(text, limit=8)
    assert keywords
    assert any("资金" in word for word in keywords)
    assert len(keywords) <= 8


def test_keywords_empty():
    assert extract_keywords("") == []


# ── 数字 ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("五", 5),
        ("十", 10),
        ("十二", 12),
        ("二十二", 22),
        ("一百零三", 103),
        ("三十二", 32),
        ("第", None),
        ("", None),
    ],
)
def test_chinese_to_int(raw, expected):
    assert chinese_to_int(raw) == expected


# ── 总入口 ──────────────────────────────────────────────────


def test_extract_fields_returns_all():
    body = (
        "各省、自治区、直辖市人民政府：\n"
        "根据《中华人民共和国增值税法》有关规定，现将增值税有关事项公告如下。\n"
        "本公告自2026年12月1日起施行。"
    )
    fields = extract_fields(body, title="关于增值税有关事项的公告", doc_no="财政部 税务总局公告2026年第25号")
    assert fields.doc_type == "公告"
    assert fields.effective_date == "2026-12-01"
    assert fields.basis
    assert fields.summary
    assert fields.citations == ["中华人民共和国增值税法"]
    assert fields.keywords
