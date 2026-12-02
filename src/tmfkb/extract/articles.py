"""条文切分：把一篇正文切成 编/章/节 + 条。

知识库能不能「条文级互相索引」，全看这一步切得准不准：

    第一章 总则
    第一条 为了…制定本办法。
    第二条 本办法所称「跨境资金池」，是指…

切完之后：
  · 每条有自己的锚点（#art-1），别人可以精确链到这一条；
  · 引用解析按条记录「本文第 N 条 → 他文第 M 条」，双向索引才可能对称；
  · 渲染时章标题、条标题都成为 Markdown 标题，Agent 也好切块。

只做纯规则，不猜：一篇里切不出 2 条以上，就当它没有条文结构，
保持文档级引用（大量「通知」「公告」本来就没有条）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .structure import KIND_HEADING, Block, blocks_to_text
from .text import collapse

#: 至少切出这么多条，才认为这篇有条文结构。
#: 一条也算：有些「决定」「规定」全文只有一条，切出来照样能被链。
MIN_ARTICLES = 1

#: 第X条（排除「第五条第（一）项」这种句中片段）
ARTICLE = re.compile(r"^第\s*([一二三四五六七八九十百千零〇两\d]{1,8})\s*条(?![款项第])")

#: 第X编 / 第X章 / 第X节
CHAPTER = re.compile(r"^第\s*([一二三四五六七八九十百千零〇两\d]{1,8})\s*([编章节])")

KIND_PREAMBLE = "preamble"
KIND_CHAPTER = "chapter"
KIND_ARTICLE = "article"

_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_UNITS = {"十": 10, "百": 100, "千": 1000}


@dataclass(frozen=True)
class Section:
    """正文的一段：前言 / 一章 / 一条。"""

    kind: str
    label: str
    anchor: str
    number: int | None
    blocks: tuple[Block, ...] = ()

    @property
    def text(self) -> str:
        return blocks_to_text(list(self.blocks))


@dataclass(frozen=True)
class ArticleDoc:
    sections: tuple[Section, ...] = ()

    @property
    def articles(self) -> list[Section]:
        return [section for section in self.sections if section.kind == KIND_ARTICLE]

    @property
    def article_count(self) -> int:
        return len(self.articles)

    @property
    def has_structure(self) -> bool:
        return self.article_count >= MIN_ARTICLES

    def by_number(self) -> dict[int, Section]:
        return {
            section.number: section
            for section in self.articles
            if section.number is not None
        }


def chinese_to_int(raw: str) -> int | None:
    """「一百二十三」「十二」「120」→ int。认不出返回 None。

    只处理到千位。法条序号不会超过这个范围，再复杂的写法（「一百零几」）
    也在覆盖范围内。
    """
    text = (raw or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)

    total = 0
    current = 0
    for char in text:
        if char in _DIGITS:
            current = _DIGITS[char]
        elif char in _UNITS:
            unit = _UNITS[char]
            total += (current or 1) * unit
            current = 0
        else:
            return None
    return total + current


def segment(blocks: list[Block]) -> ArticleDoc:
    """把正文块切成 Section 序列。"""
    sections: list[Section] = []
    buffer: list[Block] = []
    kind = KIND_PREAMBLE
    label = ""
    number: int | None = None
    used_anchors: dict[str, int] = {}

    def anchor(prefix: str, value: int | None) -> str:
        base = f"{prefix}-{value}" if value is not None else prefix
        count = used_anchors.get(base, 0) + 1
        used_anchors[base] = count
        return base if count == 1 else f"{base}-{count}"

    def flush() -> None:
        nonlocal buffer
        if not buffer:
            return
        if kind == KIND_ARTICLE:
            prefix, value = "art", number
        elif kind == KIND_CHAPTER:
            prefix, value = "ch", number
        else:
            prefix, value = "pre", None
        sections.append(
            Section(
                kind=kind,
                label=label,
                anchor=anchor(prefix, value),
                number=number if kind != KIND_PREAMBLE else None,
                blocks=tuple(buffer),
            )
        )
        buffer = []

    for block in blocks:
        text = collapse(block.text)
        heading_like = block.kind == KIND_HEADING
        chapter_match = CHAPTER.match(text)
        article_match = ARTICLE.match(text)

        # 章标题：整段就是「第一章 总则」这种
        if chapter_match and (heading_like or len(text) <= 40):
            flush()
            chapter_no = chinese_to_int(chapter_match.group(1))
            sections.append(
                Section(
                    kind=KIND_CHAPTER,
                    label=text,
                    anchor=anchor("ch", chapter_no),
                    number=chapter_no,
                    blocks=(),
                )
            )
            kind, label, number, buffer = KIND_PREAMBLE, "", None, []
            continue

        if article_match:
            flush()
            kind = KIND_ARTICLE
            number = chinese_to_int(article_match.group(1))
            cut = text.find("条") + 1
            label = text[:cut]
            rest = text[cut:].lstrip(" 　\t")
            buffer = [Block(kind=block.kind, text=rest, level=block.level)] if rest else []
            continue

        buffer.append(block)

    flush()

    if not any(section.kind == KIND_ARTICLE for section in sections):
        # 一条都没切出来：整篇算前言，调用方按 has_structure=False 处理
        all_blocks = [block for section in sections for block in section.blocks]
        return ArticleDoc(
            sections=(
                Section(
                    kind=KIND_PREAMBLE,
                    label="",
                    anchor="pre",
                    number=None,
                    blocks=tuple(all_blocks),
                ),
            )
        )

    return ArticleDoc(sections=tuple(sections))
