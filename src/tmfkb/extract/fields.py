"""规则抽取：从正文里读出「结构化字段」。

第 2 步只做了文号，这一层补齐开发文档 §8 的规则库：

  关键词      jieba TF-IDF，取前 10 个
  摘要        抽取式：跳过发文对象，取前两句有实际内容的
  文种        公告 / 令 / 通知 / 函 / 办法 / 条例 / 规定 / 细则 / 意见
  生效日期    「自 2026 年 12 月 1 日起施行」
  制定依据    「根据《X》…制定本办法」→ 下一步建 implements 关系
  废止        「…予以废止」→ 建 repeals 关系
  修改        「将《X》第 N 条…修改为」→ 建 amends 关系

全部是正则 + 词表，没有模型，离线可重跑。跑不准的宁可空着，
也不要猜一个看起来合理的值 —— 空值能进复核队列，错值会污染结论。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .text import clean_text, collapse

# ── 正则库（对应开发文档 §8.2）──────────────────────────────

# 生效日期：自 2026 年 12 月 1 日起施行
RE_EFFECTIVE_DATE = re.compile(
    r"自\s*(?P<year>\d{4})\s*年\s*(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*日"
    r"\s*起\s*(?:施行|实施|执行)"
)

# 制定依据：根据《中华人民共和国增值税法》…制定本公告
RE_BASIS = re.compile(
    r"根据\s*《(?P<title>[^》]{2,80})》"
    r"(?P<middle>[^。]{0,120}?)(?:制定|发布|公布|印发)本?"
    r"(?P<kind>条例|办法|细则|规定|公告|通知|决定|意见)"
)

# 「根据《A》《B》和《C》有关规定」这种并列依据
RE_BASIS_LIST = re.compile(r"根据(?P<list>(?:《[^》]{2,80}》[、，和及与]?)+)")

# 废止句：整句取出来做证据
RE_REPEAL_SENTENCE = re.compile(r"[^。；]*(?:予以)?(?:废止|失效|停止执行)[^。；]*")

# 修改：将《X》第 N 条…修改为 / 改为
RE_AMEND = re.compile(
    r"将\s*《?(?P<title>[^，。；《》]{2,60})》?\s*第\s*"
    r"(?P<no>[一二三四五六七八九十百零〇\d]+)\s*条"
    r"(?P<rest>[^。]{0,40}?)(?:修改为|改为|修订为)"
)

# 正文里出现的书名号引用
RE_CITE = re.compile(r"《(?P<title>[^》]{2,80})》")

_SENTENCE_SPLIT = re.compile(r"(?<=[。！？；])")
_SPACE = re.compile(r"\s+")

# 文种：先看文号，再看标题
_DOC_TYPE_BY_DOCNO = (
    ("公告", "公告"),
    ("令", "令"),
    ("函", "函"),
    ("通报", "通报"),
)
_DOC_TYPE_BY_TITLE = (
    ("实施细则", "实施细则"),
    ("办法", "办法"),
    ("条例", "条例"),
    ("规定", "规定"),
    ("公告", "公告"),
    ("通知", "通知"),
    ("意见", "意见"),
    ("决定", "决定"),
    ("批复", "批复"),
    ("指引", "指引"),
)

# 摘要要跳过的「开头称呼」：讲到冒号为止的那一小段，属于发文对象。
# 单独成行的情况（「各省、自治区…：」）和跟正文挤在同一段的情况都要处理：
# 总局接口的正文用一个全角空格分段，「各省…：　　为贯彻落实…」是一整段。
_ADDRESSEE_RE = re.compile(r"^([^。！？\n]{2,120}?)[：:]")

# 但这些词一出现，说明是正文开头而不是称呼。
# 例：「现就有关事项公告如下：」也以冒号结尾，却是正文第一句，不能跳。
_BODY_HINTS = ("根据", "现将", "现就", "如下", "为了", "为", "特此", "按照")

# 「一、总则：」这种编号小标题不是发文对象，剥掉会把标题吃了
_NUMBERED_RE = re.compile(r"^[一二三四五六七八九十]+、")


@dataclass(frozen=True)
class BasisRef:
    """一条制定依据。"""

    title: str
    kind: str | None
    evidence: str


@dataclass(frozen=True)
class ChangeRef:
    """废止或修改。"""

    action: str  # "repeal" | "amend"
    title: str | None
    article_no: int | None
    evidence: str


@dataclass
class ExtractedFields:
    keywords: list[str] = field(default_factory=list)
    summary: str = ""
    doc_type: str | None = None
    effective_date: str | None = None
    basis: list[BasisRef] = field(default_factory=list)
    changes: list[ChangeRef] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    effective_date_raw: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "keywords": self.keywords,
            "summary": self.summary,
            "doc_type": self.doc_type,
            "effective_date": self.effective_date,
            "basis": [
                {"title": b.title, "kind": b.kind, "evidence": b.evidence}
                for b in self.basis
            ],
            "changes": [
                {
                    "action": c.action,
                    "title": c.title,
                    "article_no": c.article_no,
                    "evidence": c.evidence,
                }
                for c in self.changes
            ],
            "citations": self.citations,
        }


def extract_fields(
    body: str,
    *,
    title: str = "",
    doc_no: str | None = None,
    max_keywords: int = 10,
) -> ExtractedFields:
    """把正文抽成结构化字段。纯函数。"""
    text = clean_text(body)
    flat = collapse(text)

    return ExtractedFields(
        keywords=extract_keywords(flat, limit=max_keywords),
        summary=extract_summary(text),
        doc_type=detect_doc_type(doc_no, title),
        effective_date=extract_effective_date(flat),
        basis=extract_basis(flat),
        changes=extract_changes(flat),
        citations=extract_citations(flat),
    )


# ── 关键词 ───────────────────────────────────────────────────


def extract_keywords(text: str, *, limit: int = 10) -> list[str]:
    """jieba TF-IDF。词表自带 IDF，不需要训练语料。"""
    if not text:
        return []
    import jieba.analyse

    words = jieba.analyse.extract_tags(text, topK=limit * 2, withWeight=False)
    result: list[str] = []
    for word in words:
        word = word.strip()
        if len(word) < 2 or word.isdigit():
            continue
        if word not in result:
            result.append(word)
        if len(result) >= limit:
            break
    return result


# ── 摘要 ─────────────────────────────────────────────────────


def _strip_addressee(paragraph: str) -> str:
    """去掉段首的发文对象，返回剩下的正文（可能为空）。"""
    match = _ADDRESSEE_RE.match(paragraph)
    if match is None:
        return paragraph
    prefix = match.group(1)
    if any(hint in prefix for hint in _BODY_HINTS):
        return paragraph  # 「现就有关事项公告如下：」是正文，不是称呼
    if _NUMBERED_RE.match(prefix):
        return paragraph  # 「一、总则：」是小标题
    return paragraph[match.end():].strip(" \u3000\t")


def extract_summary(text: str, *, max_chars: int = 180) -> str:
    """抽取式摘要：跳过发文对象，取前一两句有信息量的话。

    为什么跳第一段：政策文件的正文第一段几乎都是
    「各省、自治区、直辖市人民政府，国务院各部委：」这种发文对象，
    对理解内容毫无帮助。
    """
    if not text:
        return ""

    paragraphs = [line for line in text.split("\n") if line.strip()]
    content: list[str] = []
    for paragraph in paragraphs:
        stripped = _strip_addressee(paragraph.strip())
        if not stripped:
            continue
        content.append(stripped)

    if not content:
        content = paragraphs

    summary = ""
    for sentence in _SENTENCE_SPLIT.split(" ".join(content)):
        sentence = sentence.strip()
        if len(sentence) < 12:
            continue
        summary += sentence
        if len(summary) >= max_chars * 0.6:
            break

    if len(summary) > max_chars:
        summary = summary[:max_chars].rstrip() + "…"
    return summary


# ── 文种 ─────────────────────────────────────────────────────


def detect_doc_type(doc_no: str | None, title: str) -> str | None:
    """文号比标题可靠：文号里有「公告」就是公告，标题里可能只是顺带提到。"""
    if doc_no:
        for marker, name in _DOC_TYPE_BY_DOCNO:
            if marker in doc_no:
                return name

    title = title or ""
    # 标题优先看结尾：「关于某某公告的通知」文种是通知，不是公告
    for marker, name in _DOC_TYPE_BY_TITLE:
        if title.endswith(marker):
            return name
    for marker, name in _DOC_TYPE_BY_TITLE:
        if marker in title:
            return name
    return None


# ── 生效日期 ─────────────────────────────────────────────────


def extract_effective_date(text: str) -> str | None:
    match = RE_EFFECTIVE_DATE.search(text)
    if not match:
        return None
    year = int(match.group("year"))
    month = int(match.group("month"))
    day = int(match.group("day"))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


# ── 制定依据 ─────────────────────────────────────────────────


def extract_basis(text: str) -> list[BasisRef]:
    """找「根据《X》…制定本 Y」，也处理《A》《B》并列引用。"""
    found: list[BasisRef] = []
    seen: set[str] = set()

    for match in RE_BASIS.finditer(text):
        title = collapse(match.group("title"))
        if title and title not in seen:
            seen.add(title)
            found.append(
                BasisRef(
                    title=title,
                    kind=match.group("kind"),
                    evidence=_sentence_around(text, match.start(), match.end()),
                )
            )

    # 并列依据：「根据《A》《B》《C》有关规定」
    for match in RE_BASIS_LIST.finditer(text):
        for title in RE_CITE.findall(match.group("list")):
            title = collapse(title)
            if title and title not in seen:
                seen.add(title)
                found.append(
                    BasisRef(
                        title=title,
                        kind=None,
                        evidence=_sentence_around(text, match.start(), match.end()),
                    )
                )

    return found[:6]


# ── 废止 / 修改 ──────────────────────────────────────────────


def extract_changes(text: str) -> list[ChangeRef]:
    changes: list[ChangeRef] = []
    seen: set[str] = set()

    for match in RE_AMEND.finditer(text):
        title = collapse(match.group("title"))
        key = f"amend:{title}:{match.group('no')}"
        if key in seen:
            continue
        seen.add(key)
        changes.append(
            ChangeRef(
                action="amend",
                title=title or None,
                article_no=_article_number(match.group("no")),
                evidence=_sentence_around(text, match.start(), match.end()),
            )
        )

    for match in RE_REPEAL_SENTENCE.finditer(text):
        sentence = collapse(match.group(0))
        if len(sentence) < 6 or sentence in seen:
            continue
        seen.add(sentence)
        cite = RE_CITE.search(text[max(0, match.start() - 120) : match.end()])
        changes.append(
            ChangeRef(
                action="repeal",
                title=collapse(cite.group("title")) if cite else None,
                article_no=None,
                evidence=sentence,
            )
        )

    return changes[:20]


# ── 引用 ─────────────────────────────────────────────────────


def extract_citations(text: str) -> list[str]:
    """正文里所有《…》，去重保序。"""
    found: list[str] = []
    for title in RE_CITE.findall(text):
        title = collapse(title)
        if title and title not in found:
            found.append(title)
    return found


# ── 工具 ─────────────────────────────────────────────────────


_ARTICLE_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9,
}


def _article_number(raw: str) -> int | None:
    return chinese_to_int(raw)


def chinese_to_int(raw: str) -> int | None:
    """把「二十二」「一百零三」转成整数；纯数字直接转。"""
    raw = (raw or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)

    total = 0
    section = 0
    number = 0
    for char in raw:
        if char in _ARTICLE_DIGITS:
            number = _ARTICLE_DIGITS[char]
        elif char == "十":
            section += (number or 1) * 10
            number = 0
        elif char == "百":
            section += (number or 1) * 100
            number = 0
        else:
            return None
    total += section + number
    return total or None


def _sentence_around(text: str, start: int, end: int, *, window: int = 60) -> str:
    """取命中位置所在的句子，作为关系证据。"""
    left = max(0, start - window)
    right = min(len(text), end + window)
    fragment = text[left:right]
    sentences = _SENTENCE_SPLIT.split(fragment)
    for sentence in sentences:
        if sentence.strip() and (
            _SPACE.sub("", sentence) in _SPACE.sub("", text[start:end])
            or len(sentence) > 20
        ):
            return collapse(sentence)[:200]
    return collapse(fragment)[:200]
