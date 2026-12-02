"""文号规则。

文号是文档的身份：同一个文件在总局、上海、外汇局各挂一次，URL 不同、
标题措辞也可能不同，但「银发〔2026〕163号」是一致的。所以全库去重
（开发文档 §5 的 doc_no_norm）靠的就是它。

两种常见形态：
  1. 带括号：银发〔2026〕163号 / 沪税发〔2026〕50号 / 税总函〔2025〕123号
  2. 公告体：国家税务总局公告2026年第12号 / 财政部 税务总局公告2026年第25号

归一化后统一成半角括号、无空格，便于比较：
  银发〔2026〕163号 → 银发(2026)163号
"""

from __future__ import annotations

import re

from .text import clean_text, collapse

# 全角数字 / 全角括号 → 半角，先转换再匹配
_FULLWIDTH = str.maketrans(
    {
        **{chr(0xFF10 + i): str(i) for i in range(10)},  # ０-９
        "（": "(",
        "）": ")",
        "［": "[",
        "］": "]",
        "〔": "[",
        "〕": "]",
    }
)

# 形态一：机关简称 + 〔年份〕序号 + 号
# 机关简称不含空白，避免把「国家税务总局 中国国家铁路集团」整段吞进去
RE_DOCNO_BRACKET = re.compile(
    r"(?P<org>[^\s\[\]()（）〔〕]{1,20})"
    r"[\s]*[\[\]()（）〔〕][\s]*(?P<year>\d{4})[\s]*[\[\]()（）〔〕]"
    r"[\s]*(?P<num>\d{1,4})[\s]*号"
)

# 形态二：令 / 公告 + 〔年份〕 + 第 + 序号 + 号
#   中国人民银行令〔2025〕第13号
#   中国人民银行 国家外汇管理局公告〔2024〕第19号
RE_DOCNO_ORDER = re.compile(
    r"(?P<org>[^\s\[\]()（）〔〕]{1,40})"
    r"(?P<kind>令|公告)"
    r"[\s]*[\[\]()（）〔〕][\s]*(?P<year>\d{4})[\s]*[\[\]()（）〔〕]"
    r"第[\s]*(?P<num>\d{1,4})[\s]*号"
)

# 形态三：公告体，机关名 + 公告 + 年份 + 年第 + 序号 + 号
RE_DOCNO_NOTICE = re.compile(
    r"(?P<org>[^\s\[\]()（）〔〕]{1,40})"
    r"公告[\s]*(?P<year>\d{4})[\s]*年第[\s]*(?P<num>\d{1,4})[\s]*号"
)

# 形态四：公告第 N 号（不写年份，机关内部连续编号）
#   中华人民共和国农业农村部公告第1048号
RE_DOCNO_NOTICE_NOYEAR = re.compile(
    r"(?P<org>[^\s\[\]()（）〔〕]{1,40})公告[\s]*第[\s]*(?P<num>\d{1,5})[\s]*号"
)

_WS = re.compile(r"\s+")


def normalize_doc_no(raw: str | None) -> str | None:
    """把文号归一化成稳定形式；认不出来时返回压缩后的原值。"""
    if not raw:
        return None
    text = _WS.sub("", clean_text(raw).translate(_FULLWIDTH))
    if not text or len(text) > 60:
        return None

    match = RE_DOCNO_ORDER.search(text)
    if match:
        return (
            f"{match.group('org')}{match.group('kind')}"
            f"({match.group('year')})第{match.group('num')}号"
        )

    match = RE_DOCNO_NOTICE_NOYEAR.search(text)
    if match:
        return f"{match.group('org')}公告第{match.group('num')}号"

    match = RE_DOCNO_BRACKET.search(text)
    if match:
        return f"{match.group('org')}({match.group('year')}){match.group('num')}号"

    match = RE_DOCNO_NOTICE.search(text)
    if match:
        return f"{match.group('org')}公告{match.group('year')}年第{match.group('num')}号"

    # 认不出结构，至少保留一个稳定字符串，便于人工核对
    return text if "号" in text else None


def find_doc_no(text: str | None, *, head: int = 300) -> str | None:
    """从一段自由文本（标题、正文开头）里找出第一个文号。

    为什么需要它：有些页面的元数据 #wh 是空的，文号只写在标题里，
    例如「中国人民银行令〔2025〕第13号（银行间外汇市场管理规定）」。
    只看元数据会漏掉一批。
    """
    if not text:
        return None
    original = clean_text(text)[:head]
    # 去掉空白再匹配，同时记住每个字符在原文里的位置，
    # 这样返回的是原文片段（保留〔〕和空格），而不是归一化后的样子。
    compact, positions = _compact_with_positions(original)
    for pattern in (
        RE_DOCNO_ORDER,
        RE_DOCNO_NOTICE,
        RE_DOCNO_NOTICE_NOYEAR,
        RE_DOCNO_BRACKET,
    ):
        match = pattern.search(compact.translate(_FULLWIDTH))
        if match:
            start = positions[match.start()]
            end = positions[match.end() - 1] + 1
            return original[start:end]
    return None


def _compact_with_positions(text: str) -> tuple[str, list[int]]:
    """去掉所有空白，并记录每个保留下来的字符在原文中的下标。"""
    chars: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text):
        if char.isspace():
            continue
        chars.append(char)
        positions.append(index)
    return "".join(chars), positions


def split_doc_no(raw: str | None) -> dict[str, str] | None:
    """把文号拆成机关、年份、序号，供质检和统计使用。"""
    if not raw:
        return None
    text = _WS.sub("", clean_text(raw).translate(_FULLWIDTH))

    match = RE_DOCNO_ORDER.search(text)
    if match:
        return {
            "form": "order",
            "org": match.group("org"),
            "kind": match.group("kind"),
            "year": match.group("year"),
            "num": match.group("num"),
        }

    match = RE_DOCNO_NOTICE_NOYEAR.search(text)
    if match:
        return {
            "form": "notice_no_year",
            "org": match.group("org"),
            "num": match.group("num"),
        }

    match = RE_DOCNO_BRACKET.search(text)
    if match:
        return {
            "form": "bracket",
            "org": match.group("org"),
            "year": match.group("year"),
            "num": match.group("num"),
        }

    match = RE_DOCNO_NOTICE.search(text)
    if match:
        return {
            "form": "notice",
            "org": match.group("org"),
            "year": match.group("year"),
            "num": match.group("num"),
        }
    return None
