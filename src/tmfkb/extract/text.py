"""文本清洗的小工具。

中文政策页面有几个固定坑：
  · 全角空格 \\u3000（排版对齐用的，例如「文　　　号：」）
  · 不换行空格 &nbsp; 解出来是 \\xa0
  · 零宽字符（从 Word 复制出来常带）
  · 段落之间一堆空行 / 行首缩进空格
这些不清理，后面做文号匹配、关键词统计、Markdown 生成都会出怪问题。
"""

from __future__ import annotations

import re

from bs4 import NavigableString, Tag

# 全角空格是「分隔符」不是「噪声」：页面用它对标签对齐，
# 但也用它分隔「通知 / 资本项目管理 / 各类社会公众」这类多值字段。
# 所以换成半角空格保留下来，其余隐形字符直接删掉。
_TRANSLATE = {
    ord("\u3000"): " ",  # 全角空格
    ord("\u00a0"): " ",  # &nbsp;
    ord("\u200b"): None,  # 零宽空格
    ord("\u200c"): None,
    ord("\u200d"): None,
    ord("\u2060"): None,
    ord("\ufeff"): None,  # BOM
    ord("\u00ad"): None,  # 软连字符
}

_MULTI_SPACE = re.compile(r"[ \t]{2,}")
_MULTI_NEWLINE = re.compile(r"\n{3,}")
_TRAILING_COLON = re.compile(r"[:：]\s*$")


def clean_text(value: str | None) -> str:
    """把一段文本收拾干净：去隐形字符、压空白、去首尾空格，保留换行。"""
    if not value:
        return ""
    text = value.translate(_TRANSLATE)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # 行内连续空格压成一个，但不动换行
    text = _MULTI_SPACE.sub(" ", text)
    lines = [line.strip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = _MULTI_NEWLINE.sub("\n\n", text)
    return text.strip()


def clean_label(value: str | None) -> str:
    """把「文　　　号：」这种标签收拾成「文号」。

    页面为了对齐，标签里塞满全角空格，还带个冒号。去掉所有空白后
    再比对，代码里就只需要认「文号」两个字。
    """
    if not value:
        return ""
    text = value.translate(_TRANSLATE)
    text = re.sub(r"\s+", "", text)
    return _TRAILING_COLON.sub("", text)


def collapse(value: str | None) -> str:
    """压成单行，用于标题这类不该有换行的字段。"""
    return re.sub(r"\s+", " ", clean_text(value)).strip()


def paragraphs(node: Tag | None) -> list[str]:
    """把正文节点拆成段落列表。

    优先取 <p>，没有 <p> 就退化成按 <br> 和块级元素切分，
    最后再退化成整个节点的文本按换行切。
    """
    if node is None:
        return []

    blocks: list[str] = []
    for paragraph in node.find_all("p"):
        text = clean_text(paragraph.get_text(" ", strip=False))
        if text:
            blocks.append(text)

    if blocks:
        return blocks

    # 没有 <p> 的页面：按换行切原文
    raw = node.get_text("\n", strip=False)
    return [line for line in (clean_text(raw).split("\n")) if line]


def table_rows(table: Tag) -> list[list[str]]:
    """把 <table> 读成二维字符串数组，供以后做结构化抽取用。"""
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [
            collapse(cell.get_text(" ", strip=True))
            for cell in tr.find_all(["td", "th"])
        ]
        if any(cells):
            rows.append(cells)
    return rows


def is_blank(node: Tag | NavigableString) -> bool:
    return not clean_text(str(node))
