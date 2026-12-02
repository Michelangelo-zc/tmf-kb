"""文本清洗测试。

这一层的输入是网页里抠出来的字符串：全角空格、不换行空格、零宽字符、
从 Word 复制出来的软连字符，全都要处理掉，否则后面文号匹配、关键词统计
都会出怪问题。
"""

from __future__ import annotations

from tmfkb.extract.text import clean_label, clean_text, collapse


def test_clean_text_removes_zero_width():
    assert clean_text("增\u200b值\ufeff税") == "增值税"


def test_clean_text_turns_fullwidth_space_into_separator():
    """全角空格是分隔符，不能直接删掉，否则多值字段会粘成一坨。"""
    assert clean_text("通知　　资本项目管理") == "通知 资本项目管理"


def test_clean_text_strips_each_line():
    assert clean_text("  第一段  \n\n\n  第二段  ") == "第一段\n\n第二段"


def test_clean_text_none_and_empty():
    assert clean_text(None) == ""
    assert clean_text("   ") == ""


def test_clean_label_removes_spaces_and_colon():
    assert clean_label("文　　　号：") == "文号"
    assert clean_label("索  引  号：") == "索引号"
    assert clean_label("发布日期:") == "发布日期"


def test_collapse_turns_multiline_into_one_line():
    assert collapse("第一行\n第二行") == "第一行 第二行"
