"""把正文 HTML 拆成有类型的块：标题、段落、列表项、表格。

为什么需要「块」而不是一段纯文本：Markdown 要有结构才能读、能 diff、能切条款。
把它拍平成字符串再想还原成 # / | / - 是不可能的 —— 信息已经丢了。

这一层只认块，不认 Markdown，也不认具体站点：
  站点怎么找到正文容器 → adapters/
  HTML 片段 → 块          → 这里
  块 → Markdown           → render/
"""

from __future__ import annotations

from dataclasses import dataclass

from bs4 import Tag

from .text import clean_text, collapse, table_rows

HEADING_LEVELS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4}

# 按文档顺序处理的块级标签
_BLOCK_TAGS = ("h1", "h2", "h3", "h4", "p", "li", "table")

KIND_HEADING = "heading"
KIND_PARAGRAPH = "paragraph"
KIND_LIST_ITEM = "list_item"
KIND_TABLE = "table"


@dataclass(frozen=True)
class Block:
    """正文里的一个块。"""

    kind: str
    text: str = ""
    level: int = 0  # 仅标题使用，1~4
    rows: tuple[tuple[str, ...], ...] = ()  # 仅表格使用


def document_blocks(node: Tag | None) -> list[Block]:
    """按文档顺序抽出正文块。

    父级块已输出时跳过子元素，避免「p 里套 li」这类结构重复输出整段。
    """
    if node is None:
        return []

    blocks: list[Block] = []
    emitted: set[int] = set()

    for element in node.find_all(_BLOCK_TAGS):
        if any(id(parent) in emitted for parent in element.parents):
            continue

        name = element.name

        if name == "table":
            rows = tuple(tuple(row) for row in table_rows(element))
            if not rows:
                continue
            if _is_layout_table(rows):
                # Word 导出的页面常用「一行一列的大表格」当版心，
                # 正文全在单元格的 <p> 里。把表格当容器跳过，
                # 让里面的段落按顺序出来，否则整篇会变成一个单元格。
                continue
            emitted.add(id(element))
            blocks.append(Block(kind=KIND_TABLE, rows=rows))
            continue

        if name in HEADING_LEVELS:
            text = collapse(element.get_text(" ", strip=False))
            if text:
                emitted.add(id(element))
                blocks.append(
                    Block(
                        kind=KIND_HEADING, text=text, level=HEADING_LEVELS[name]
                    )
                )
            continue

        if name == "li":
            text = collapse(element.get_text(" ", strip=False))
            if text:
                emitted.add(id(element))
                blocks.append(Block(kind=KIND_LIST_ITEM, text=text))
            continue

        text = clean_text(element.get_text(" ", strip=False))
        if text:
            emitted.add(id(element))
            blocks.append(Block(kind=KIND_PARAGRAPH, text=text))

    if not blocks:
        # 老页面（2010 年前后转过来的）常常整段文本只用 <br/> 分行、
        # 一个 <p> 都没有。只认块级标签会得到空正文 —— 实测上海有 516 篇
        # （9.7%）栽在这里，正文明明有内容，库里却是 0 字。
        blocks = _blocks_from_line_breaks(node)

    return blocks


def _is_layout_table(rows: tuple[tuple[str, ...], ...]) -> bool:
    """一行一列、且单元格里是成段的正文 → 这是排版用的表格，不是数据表。"""
    if len(rows) != 1:
        return False
    cells = [cell for cell in rows[0] if cell]
    if len(cells) != 1:
        return False
    text = cells[0]
    return len(text) >= 120 or "。" in text


def _blocks_from_line_breaks(node: Tag) -> list[Block]:
    """把「只有 <br/> 没有块级标签」的容器按行拆成段落。"""
    for br in node.find_all("br"):
        br.replace_with("\n")
    blocks: list[Block] = []
    for line in node.get_text("", strip=False).split("\n"):
        text = clean_text(line)
        if text:
            blocks.append(Block(kind=KIND_PARAGRAPH, text=text))
    return blocks


def blocks_to_text(blocks: list[Block]) -> str:
    """块的纯文本形式：段落一行一块，表格一行一行的用 | 连接。

    给「正文有多少字」「关键词统计」这类不需要版式的场景用。
    """
    lines: list[str] = []
    for block in blocks:
        if block.kind == KIND_TABLE:
            for row in block.rows:
                cells = [cell for cell in row if cell]
                if cells:
                    lines.append(" | ".join(cells))
        elif block.text:
            lines.append(block.text)
    return "\n".join(lines)
