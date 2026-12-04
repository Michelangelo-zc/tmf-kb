"""废止清单解析：认表头、拆范围、只认完全一致的文号/标题。"""

from __future__ import annotations

from tmfkb.attachments.catalog import (
    FULL,
    PARTIAL,
    articles_in,
    classify_scope,
    match_entries,
    parse_catalog,
)
from tmfkb.attachments.extract import Extracted, Table

PARENT = "国家税务总局关于公布全文失效废止和部分条款失效废止的税收规范性文件目录的公告"


def _table_catalog(rows: list[list[str]], name: str = "全文失效废止的税收规范性文件目录.xls"):
    table = Table(rows=tuple(tuple(row) for row in rows), name="Sheet1")
    extracted = Extracted(kind="table", method="xls", tables=(table,), text="")
    return parse_catalog(extracted, name=name, parent_title=PARENT)


def _text_catalog(text: str, name: str = "废止文件及条款清单.pdf"):
    extracted = Extracted(kind="text", method="pdf", text=text)
    return parse_catalog(extracted, name=name, parent_title=PARENT)


def test_classify_scope_variants():
    assert classify_scope("全文废止") == (FULL, ())
    assert classify_scope("失效") == (FULL, ())
    assert classify_scope("现行有效") == (None, ())
    assert classify_scope("修改") == (None, ())
    assert classify_scope("第二条") == (PARTIAL, (2,))
    assert classify_scope("第十一条至第十五条") == (PARTIAL, (11, 12, 13, 14, 15))
    assert classify_scope("附件5、附件6") == (PARTIAL, ())
    assert classify_scope("") == (FULL, ())


def test_articles_in_mixed_text():
    assert articles_in("废止第二条、第五条") == (2, 5)
    assert articles_in("第一条至第三条") == (1, 2, 3)


def test_table_catalog_with_doc_no():
    parsed = _table_catalog(
        [
            ["附件1", "", "", ""],
            ["全文失效废止的税收规范性文件目录", "", "", ""],
            ["序号", "标题", "发文日期", "文号"],
            ["1", "国家税务总局关于调整税收征管范围的通知", "1996.03.01", "国税发〔1996〕37号"],
            ["2", "国家税务总局关于某事项的通知", "1998.11.10", "国税发〔1998〕195号"],
        ]
    )
    assert parsed is not None
    assert parsed.method == "table:1"
    assert [entry.doc_no for entry in parsed.entries] == [
        "国税发〔1996〕37号",
        "国税发〔1998〕195号",
    ]
    assert all(entry.kind == FULL for entry in parsed.entries)
    assert parsed.entries[0].date == "1996-03-01"


def test_partial_scope_from_column():
    parsed = _table_catalog(
        [
            ["序号", "标题", "文号", "失效废止条款"],
            ["1", "某通知", "国税发〔2003〕47号", "第一条"],
            ["2", "另一通知", "国税函〔2006〕160号", "第三条至第五条"],
        ],
        name="部分条款失效废止的税收规范性文件目录.xls",
    )
    assert parsed is not None
    assert parsed.entries[0].kind == PARTIAL
    assert parsed.entries[0].articles == (1,)
    assert parsed.entries[1].articles == (3, 4, 5)


def test_current_valid_catalog_is_ignored():
    parsed = _table_catalog(
        [["序号", "标题", "文号"], ["1", "某有效文件", "国税发〔2020〕1号"]],
        name="现行有效的税收规范性文件目录.xls",
    )
    assert parsed is None


def test_text_list_with_chinese_numbers():
    parsed = _text_catalog(
        "附件1\n国家外汇管理局予以废止的11件外汇管理规范性文件目录\n"
        "一、关于提高境内居民因私兑换标准的通知（〔97〕汇管函字第222号）。\n"
        "二、关于下发《国际收支统计申报核查处罚规程》的通知（汇发〔1999〕28号）。\n"
        "三、国家外汇管理局关于外资参股基金管理公司有关外汇管理问题的通知（汇发〔2003〕44号）。"
    )
    assert parsed is not None
    assert parsed.method == "text"
    assert len(parsed.entries) == 3
    assert parsed.entries[0].doc_no == "〔97〕汇管函字第222号"
    assert parsed.entries[2].title.startswith("国家外汇管理局关于外资参股")


def test_match_by_doc_no_normalizes_brackets():
    entries = _table_catalog(
        [["序号", "标题", "文号"], ["1", "某通知", "汇发〔2018〕17号"]]
    ).entries
    matched = match_entries(
        entries,
        from_key="safe/1",
        by_doc_no={"汇发201817号": "safe/2"},
        by_title={},
    )
    assert matched[0].target_key == "safe/2"
    assert matched[0].by == "doc_no"
    assert matched[0].confidence > 0.9


def test_match_by_title_and_skip_self():
    entries = _table_catalog(
        [["序号", "标题", "文号"], ["1", "关于某事项的通知", ""]]
    ).entries
    assert entries[0].doc_no == ""
    matched = match_entries(
        entries,
        from_key="fgk/self",
        by_doc_no={},
        by_title={"关于某事项的通知": "fgk/target"},
    )
    assert matched[0].target_key == "fgk/target"
    assert matched[0].by == "title"

    self_match = match_entries(
        entries, from_key="fgk/target", by_doc_no={}, by_title={"关于某事项的通知": "fgk/target"}
    )
    assert self_match[0].target_key is None


def test_no_similarity_guessing():
    entries = _table_catalog(
        [["序号", "标题", "文号"], ["1", "关于某事项的通知", "国税发〔1999〕9号"]]
    ).entries
    matched = match_entries(
        entries,
        from_key="fgk/x",
        by_doc_no={},
        by_title={"关于某事项的通知（试行）": "fgk/y"},
    )
    assert matched[0].target_key is None
    assert matched[0].by == "none"


def test_unrecognized_table_returns_note():
    parsed = _table_catalog([["随便", "什么"], ["1", "2"]])
    assert parsed is not None
    assert parsed.entries == ()
    assert parsed.note


def test_sectioned_catalog_skips_valid_rows():
    """「现行有效 / 失效废止 / 条款失效」分段目录：段落标题才是状态。"""
    parsed = _table_catalog(
        [
            ["序号", "制定机关", "名称", "发布日期", "文号"],
            ["一、现行有效的税务部门规章目录", "", "", "", ""],
            ["1", "国家税务总局", "现行规章A", "2000.01.01", "国税发〔2000〕1号"],
            ["二、失效或废止的税务部门规章目录", "", "", "", ""],
            ["1", "国家税务总局", "已废止规章B", "2001.01.01", "国税发〔2001〕2号"],
            ["三、条款失效或废止的税务部门规章目录", "", "", "", ""],
            ["1", "国家税务总局", "《部分条款废止办法》第二条", "2002.01.01", "国税发〔2002〕3号"],
        ],
        name="税务部门现行有效 失效 废止规章目录.docx",
    )
    assert parsed is not None
    assert [entry.title for entry in parsed.entries] == [
        "已废止规章B",
        "《部分条款废止办法》第二条",
    ]
    assert parsed.entries[0].kind == FULL
    assert parsed.entries[1].kind == PARTIAL
    assert parsed.entries[1].articles == (2,)


def test_strict_mode_without_sections_returns_nothing():
    parsed = _table_catalog(
        [
            ["序号", "名称", "文号"],
            ["1", "某规章", "国税发〔2000〕1号"],
        ],
        name="税务部门现行有效 失效 废止规章目录.xls",
    )
    assert parsed is not None
    assert parsed.entries == ()


def test_title_with_article_range_matches_document():
    entries = _table_catalog(
        [
            ["序号", "名称", "文号"],
            ["1", "《金银首饰消费税征收管理办法》第三条第一款、第六条", "国税发〔1994〕267号"],
        ]
    ).entries
    matched = match_entries(
        entries,
        from_key="fgk/x",
        by_doc_no={},
        by_title={"金银首饰消费税征收管理办法": "fgk/y"},
    )
    assert matched[0].target_key == "fgk/y"


def test_title_fallback_respects_year_and_sequence():
    """同名文件隔年重发：2007 年的清单条目不能连到 2010 年那份。"""
    entries = _table_catalog(
        [["序号", "标题", "文号"], ["1", "关于某奖金免税的通知", "国税函〔2007〕217号"]]
    ).entries
    matched = match_entries(
        entries,
        from_key="fgk/x",
        by_doc_no={},
        by_title={"关于某奖金免税的通知": "fgk/2010"},
        doc_no_of={"fgk/2010": "国税函〔2010〕78号"},
    )
    assert matched[0].target_key is None

    same = match_entries(
        entries,
        from_key="fgk/x",
        by_doc_no={},
        by_title={"关于某奖金免税的通知": "fgk/2007"},
        doc_no_of={"fgk/2007": "国税函〔2007〕217号"},
    )
    assert same[0].target_key == "fgk/2007"


def test_prose_document_is_not_parsed_as_catalog():
    """正文里的「1.《某法》2.《某条例》」不是废止清单。"""
    parsed = _text_catalog(
        "附件2\n国家税务总局关于简化税务行政许可事项办理程序的公告\n"
        "为推进税务行政许可标准化建设，根据《中华人民共和国行政许可法》"
        "《中华人民共和国税收征收管理法》及其实施细则等法律法规规定，"
        "税务总局决定对办理程序进行简并优化。\n"
        "1.《中华人民共和国税收征收管理法》第三条\n"
        "2.《中华人民共和国行政许可法》第五条\n"
        "3.《中华人民共和国行政处罚法》第七条\n"
    )
    assert parsed is not None
    assert parsed.entries == ()


def test_continuation_table_without_header():
    """PDF 跨页：第二张表没有表头，沿用上一张表的列。"""
    from tmfkb.attachments.catalog import _entries_from_table

    first = Table(rows=(("序号", "文件标题及条款", "文号"), ("1", "《甲办法》第二条", "国税发〔2000〕1号")))
    second = Table(rows=(("2", "《乙办法》第三条", "国税发〔2001〕2号"),))
    entries_a, columns = _entries_from_table(first)
    assert columns is not None
    entries_b, _ = _entries_from_table(second, columns=columns)
    assert [e.title for e in entries_a + entries_b] == ["《甲办法》第二条", "《乙办法》第三条"]
    assert entries_b[0].doc_no == "国税发〔2001〕2号"


def test_scope_in_title_column_is_partial():
    """「《X》第二条第（三）项」：范围写在标题列，不能当全文废止。"""
    parsed = _table_catalog(
        [
            ["序号", "文件标题及条款", "文号"],
            ["1", "《第七届世界军人运动会税收政策的通知》第二条第（三）项", "财税〔2018〕119号"],
        ]
    )
    assert parsed is not None
    assert parsed.entries[0].kind == PARTIAL
    assert parsed.entries[0].articles == (2,)


def test_kb_link_is_relative_to_index_dir():
    from tmfkb.catalog import _kb_link

    assert _kb_link("国家税务总局/规范性文件/a.md") == "../国家税务总局/规范性文件/a.md"
    assert _kb_link("") == ""
