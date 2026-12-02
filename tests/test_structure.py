"""正文结构化测试：HTML 片段 → 有类型的块。

区分「段落 / 标题 / 列表 / 表格」是 Markdown 能不能读的前提。
把这些测试单独放，是因为它和具体站点无关，任何适配器都走这一层。
"""

from __future__ import annotations

from bs4 import BeautifulSoup

from tmfkb.extract.structure import (
    KIND_HEADING,
    KIND_LIST_ITEM,
    KIND_PARAGRAPH,
    KIND_TABLE,
    blocks_to_text,
    document_blocks,
)


def blocks(html: str):
    return document_blocks(BeautifulSoup(html, "lxml").find("div"))


def test_paragraphs():
    result = blocks("<div><p>第一条</p><p>第二条</p></div>")
    assert [b.kind for b in result] == [KIND_PARAGRAPH, KIND_PARAGRAPH]
    assert [b.text for b in result] == ["第一条", "第二条"]


def test_headings_carry_level():
    result = blocks("<div><h2>一、总则</h2><h3>（一）范围</h3></div>")
    assert result[0].kind == KIND_HEADING and result[0].level == 2
    assert result[1].level == 3


def test_list_items():
    result = blocks("<div><ul><li>甲</li><li>乙</li></ul></div>")
    assert [b.kind for b in result] == [KIND_LIST_ITEM, KIND_LIST_ITEM]
    assert [b.text for b in result] == ["甲", "乙"]


def test_table_becomes_rows():
    html = """
    <div>
      <p>现将目录公布如下：</p>
      <table>
        <tr><th>序号</th><th>名称</th></tr>
        <tr><td>1</td><td>结汇管理办法</td></tr>
      </table>
    </div>
    """
    result = blocks(html)
    assert result[0].kind == KIND_PARAGRAPH
    assert result[1].kind == KIND_TABLE
    assert result[1].rows == (("序号", "名称"), ("1", "结汇管理办法"))


def test_order_is_document_order():
    html = "<div><p>甲</p><table><tr><td>乙</td></tr></table><p>丙</p></div>"
    kinds = [b.kind for b in blocks(html)]
    assert kinds == [KIND_PARAGRAPH, KIND_TABLE, KIND_PARAGRAPH]


def test_nested_blocks_are_not_duplicated():
    """<p> 里套 <li> 时，父级输出后子元素跳过，避免整段重复。"""
    result = blocks("<div><p>外层<ul><li>甲</li><li>乙</li></ul></p></div>")
    texts = [b.text for b in result]
    # 「甲」只出现一次：要么被父级 p 吞掉，要么作为独立 li 出现，不能两头都有
    assert sum("甲" in text for text in texts) == 1


def test_empty_nodes_are_skipped():
    result = blocks("<div><p></p><p>   </p><p>有内容</p></div>")
    assert len(result) == 1
    assert result[0].text == "有内容"


def test_none_node():
    assert document_blocks(None) == []


def test_blocks_to_text_flattens_tables():
    html = "<div><p>说明</p><table><tr><td>甲</td><td>乙</td></tr></table></div>"
    assert blocks_to_text(blocks(html)) == "说明\n甲 | 乙"


def test_blocks_to_text_skips_empty_cells():
    html = "<div><table><tr><td>甲</td><td></td></tr></table></div>"
    assert blocks_to_text(blocks(html)) == "甲"


def test_blocks_from_line_breaks_only():
    """整篇只有 <br/> 没有 <p>：老页面就是这样，不能得到空正文。

    实测上海有 516 篇（9.7%）因此正文为空 —— 正文明明有内容，库里是 0 字。
    """
    from bs4 import BeautifulSoup

    from tmfkb.extract.structure import document_blocks

    html = (
        '<div class="article_body"><div class="TRS_Editor">'
        "第一段内容<br/>第二段内容<br/><br/>第三段内容"
        "</div></div>"
    )
    node = BeautifulSoup(html, "lxml").select_one("div.article_body")
    blocks = document_blocks(node)

    assert [b.kind for b in blocks] == ["paragraph"] * 3
    assert [b.text for b in blocks] == ["第一段内容", "第二段内容", "第三段内容"]
