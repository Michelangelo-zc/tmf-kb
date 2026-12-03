"""废止清单：把附件里的「废止目录」解析成可核对的条目，并回连到知识库。

这是附件提取唯一有**状态语义**的用途，也是性价比最高的一块：

  · 总局/外汇局的公告经常把「废止哪些文件」放在附件表格里，
    正文只有一句「现将……目录予以公布」。不解析附件，这批废止
    在知识库里就完全看不见。
  · 解析出来之后，每条都能按文号或标题回连到库里的文档，
    给那份文档补上「已废止 / 部分失效」和依据。

保守原则和条文引用一致：**宁可漏，不可错**。

  · 文号完全一致 → 认（置信度 0.98）
  · 标题完全一致，且文号里的年份/序号也一致 → 认（0.90）
  · 只做到「包含」或相似 → 不认，记成未解析，留给人看

表格识别也保守：必须有「标题/文件名称」列，再加「文号」或「废止内容」
列；文件名或上下文中没有「废止/失效」字样的，一律不当废止清单。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from ..extract.articles import chinese_to_int
from ..relations import normalize_name
from .extract import Extracted, Table

#: 条目类型
FULL = "full"
PARTIAL = "partial"

#: 表头别名。key 是我们认的列，value 是站点上见过的写法（已去空格）。
_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "seq": ("序号", "编号", "序"),
    "title": (
        "标题",
        "文件标题及条款",
        "文件名称及条款",
        "标题及条款",
        "文件标题和条款",
        "文件名称和条款",
        "标题和条款",
        "文件名称",
        "文件标题",
        "名称",
        "规章名称",
        "规范性文件名称",
        "规定名称",
        "法规或文件名称",
        "法规名称",
        "文件",
    ),
    "doc_no": ("文号", "文件字号", "发文字号", "文件号", "发文号", "文号/发文号"),
    "date": ("发文日期", "发布日期", "发布时间", "印发日期", "日期"),
    "scope": (
        "失效废止内容",
        "失效废止条款",
        "失效或废止条款",
        "失效、废止条款",
        "废止或失效条款",
        "废止和失效条款",
        "废止内容",
        "失效内容",
        "废止条款",
        "废止或失效内容",
        "备注",
        "处理意见",
        "效力状态",
        "效力",
        "状态",
    ),
}

#: 表头里出现这些词，说明整张表是「现行有效」清单，不能拿来判废止
_VALID_MARKERS = ("现行有效", "继续有效", "有效文件", "有效规章", "有效目录")

_ARTICLE = re.compile(r"第\s*([一二三四五六七八九十百千零〇两\d]{1,8})\s*条")
_RANGE = re.compile(
    r"第\s*([一二三四五六七八九十百千零〇两\d]{1,8})\s*条"
    r"\s*(?:至|—|－|-|～|~|到)\s*第?\s*([一二三四五六七八九十百千零〇两\d]{1,8})\s*条"
)

_DATE = re.compile(r"(\d{4})\s*[年./\-]\s*(\d{1,2})\s*[月./\-]\s*(\d{1,2})")


@dataclass(frozen=True)
class RepealEntry:
    """废止清单里的一行。"""

    row: int
    title: str
    doc_no: str = ""
    scope: str = ""
    kind: str = FULL
    articles: tuple[int, ...] = ()
    date: str | None = None

    @property
    def label(self) -> str:
        return self.title or self.doc_no or f"第 {self.row} 行"


@dataclass(frozen=True)
class CatalogParse:
    """一份附件解析出来的清单。entries 为空但 method 有值，表示「认出来了但没解析出条目」。"""

    entries: tuple[RepealEntry, ...]
    method: str
    note: str = ""


@dataclass(frozen=True)
class MatchedEntry:
    """清单条目 + 回连结果。"""

    entry: RepealEntry
    target_key: str | None = None
    by: str = "none"  # doc_no / title / none
    confidence: float = 0.0

    @property
    def resolved(self) -> bool:
        return bool(self.target_key)


# ── 识别 ─────────────────────────────────────────────────────


def looks_like_repeal_catalog(
    *, name: str, parent_title: str, extracted: Extracted
) -> bool:
    """文件名、父文档标题、正文三者之一提到废止/失效，且不是「现行有效」清单。"""
    context = f"{name} {parent_title}"
    # 「现行有效 失效 废止规章目录」这种混合目录要保留；
    # 只有整份都是「现行有效」时才排除
    if any(marker in context for marker in _VALID_MARKERS) and not re.search(
        r"废止|失效", name
    ):
        return False
    # 「修改的目录」是修改清单，不是废止清单；除非同一文件名里还有废止/失效
    if "修改" in name and not re.search(r"废止|失效", name):
        return False

    if re.search(r"废止|失效", context):
        return True
    # 文件名/标题没提，但正文里反复出现「全文废止」「失效废止」
    return len(re.findall(r"废止|失效", extracted.text[:4000])) >= 3


def parse_catalog(
    extracted: Extracted, *, name: str, parent_title: str
) -> CatalogParse | None:
    """能认成废止清单就返回 CatalogParse，否则 None。"""
    if not looks_like_repeal_catalog(
        name=name, parent_title=parent_title, extracted=extracted
    ):
        return None

    # 「现行有效目录」这类附件即使挂在废止公告下，也不能反向判废止
    if any(marker in name for marker in _VALID_MARKERS) and not re.search(
        r"废止|失效", name
    ):
        return CatalogParse(entries=(), method="skip", note="现行有效清单，不参与废止推导")

    default_kind = PARTIAL if "部分" in name and "全文和" not in name else FULL
    # 目录名同时含「现行有效」和「废止」时（如「现行有效 失效 废止规章目录」），
    # 只能靠表内分段标题区分状态；找不到分段标题就一律不认，避免整表误判
    strict = "现行有效" in name
    best: list[RepealEntry] = []
    best_method = ""
    carry: dict[str, int] | None = None
    for index, table in enumerate(extracted.tables, start=1):
        entries, columns = _entries_from_table(
            table, default_kind=default_kind, strict=strict, columns=carry
        )
        if columns is not None:
            carry = columns  # 跨页续表：沿用上一张表的列映射
        if entries:
            best.extend(entries)
            best_method = best_method or f"table:{index}"

    if len(best) < 2 and extracted.text:
        text_entries = _entries_from_text(extracted.text, default_kind=default_kind)
        if len(text_entries) > len(best) and _text_catalog_ok(
            extracted.text, text_entries, name=name
        ):
            best = text_entries
            best_method = "text"

    if not best:
        return CatalogParse(
            entries=(),
            method="none",
            note="认成废止清单，但没有解析出条目（表头或版式不认识）",
        )
    return CatalogParse(entries=tuple(best), method=best_method)


# ── 表格 ─────────────────────────────────────────────────────


def _entries_from_table(
    table: Table,
    *,
    default_kind: str = FULL,
    strict: bool = False,
    columns: dict[str, int] | None = None,
) -> tuple[list[RepealEntry], dict[str, int] | None]:
    """解析一张表。返回 (条目, 本表用到的列映射)。

    跨页续表没有表头：`columns` 传上一张表的映射，整张表都当数据行。
    """
    if columns is None:
        header_index, columns = _find_header(table)
        if header_index is None:
            return [], None
        body = table.rows[header_index + 1 :]
    else:
        header_index = -1
        body = table.rows
    # 「一、现行有效……目录 / 二、失效或废止……目录」这类分段表：
    # 没有逐行状态列，段落标题才是状态。分不清段落时宁可不认，
    # 否则会把一整段现行有效的规章全标成废止。
    sections = {index: _section_state(row) for index, row in enumerate(body)}
    has_sections = any(value is not None for value in sections.values())
    if strict and not has_sections:
        return [], columns
    section_kind = default_kind
    state: str | None = None

    entries: list[_Builder] = []
    for position, row in enumerate(body):
        offset = header_index + position + 2
        if _is_footer(row):
            continue
        heading = sections.get(position)
        if heading is not None:
            state, section_kind = heading
            continue
        if has_sections:
            if state is None:
                continue  # 第一个段落标题之前的内容：状态不明，保守跳过
            if state != "repeal":
                continue
        title = _get(row, columns.get("title"))
        doc_no = _get(row, columns.get("doc_no"))
        scope = _get(row, columns.get("scope"))
        seq = _get(row, columns.get("seq"))
        date = _normalize_date(_get(row, columns.get("date")))

        # 「国际收支与外汇统计」这种分组标题行：有编号列但编号空、无文号无范围
        if "seq" in columns and not seq and not doc_no and not scope:
            continue
        if not title and not doc_no:
            # 续表：上一行的内容太长被换行拆出来的，并回上一条
            if scope and entries:
                entries[-1].scope += scope
                entries[-1].row = offset
            continue
        if title and _is_header_cell(title):
            continue

        # 有些表只有「文件名称」一列，文号写在名称后面（《X》（国税发〔2000〕1号））
        if not doc_no:
            found = _DOC_NO_TAIL.search(title)
            if found:
                doc_no = found.group(1).strip("（）() ")
                title = (title[: found.start()] + title[found.end() :]).strip()

        kind, articles = classify_scope(scope, default_kind=section_kind)
        if kind is None:
            continue
        if not scope:
            # 「失效的印花税优惠政策文件及条款目录」这类表：范围不在备注列，
            # 而是跟在文件名后面（「《X》第二条第（三）项」）。
            clause = _clause_fragment(title)
            if clause:
                kind, articles = PARTIAL, articles_in(clause)
                scope = clause
            elif section_kind == PARTIAL:
                # 「三、条款失效或废止……」段落：条号往往写在标题列里
                kind, articles = PARTIAL, articles_in(title)
        entries.append(
            _Builder(
                row=offset,
                title=title,
                doc_no=doc_no,
                scope=scope,
                kind=kind,
                articles=articles,
                date=date,
            )
        )

    return [builder.freeze() for builder in entries], columns


#: 分段标题：「一、现行有效的税务部门规章目录」「二、失效或废止……」
_SECTION = re.compile(r"^[一二三四五六七八九十]+\s*[、.．]\s*(.+)$")


def _section_state(row: tuple[str, ...]) -> tuple[str, str] | None:
    """返回 (段落状态, 该段默认的废止范围)：repeal / valid / amend。"""
    cells = [cell for cell in row if cell.strip()]
    if len(cells) != 1:
        return None
    match = _SECTION.match(cells[0].strip())
    if not match:
        return None
    text = match.group(1)
    if not re.search(r"目录|清单", text):
        return None
    if "现行有效" in text or "继续有效" in text:
        return "valid", FULL
    if "修改" in text and not re.search(r"废止|失效", text):
        return "amend", FULL
    if re.search(r"废止|失效", text):
        return "repeal", PARTIAL if "条款" in text else FULL
    return None


def _find_header(table: Table) -> tuple[int | None, dict[str, int]]:
    """在前 8 行里找表头。必须同时有标题列，以及文号列或范围列。"""
    for index, row in enumerate(table.rows[:8]):
        columns = _map_columns(row)
        if "title" in columns and ("doc_no" in columns or "scope" in columns):
            return index, columns
    return None, {}


def _map_columns(row: Iterable[str]) -> dict[str, int]:
    columns: dict[str, int] = {}
    for position, cell in enumerate(row):
        key = _header_key(cell)
        for name, aliases in _HEADER_ALIASES.items():
            if key in aliases and name not in columns:
                columns[name] = position
                break
    return columns


def _clause_fragment(title: str) -> str:
    """从标题列里取出「第二条第（三）项」这类条款范围。"""
    match = re.search(r"第[一二三四五六七八九十百千零〇两\d]{1,8}[条款项]", title or "")
    if not match:
        return ""
    return (title[match.start() :] or "")[:80]


def _header_key(cell: str) -> str:
    text = re.sub(r"\s+", "", cell or "")
    # 「文 号」「序 号」这种中间空格的写法，去空格后已覆盖
    return text.strip("：:")


def _is_header_cell(cell: str) -> bool:
    key = _header_key(cell)
    return any(key in aliases for aliases in _HEADER_ALIASES.values())


def _is_footer(row: tuple[str, ...]) -> bool:
    first = (row[0] if row else "").strip()
    return first.startswith(("注", "说明", "备注：", "填表", "—", "－"))


def _get(row: tuple[str, ...], position: int | None) -> str:
    if position is None or position >= len(row):
        return ""
    return (row[position] or "").strip()


# ── 纯文本清单 ───────────────────────────────────────────────


#: 标题里出现这些词，才像「一份文件」而不是正文里的一句话
_DOC_WORDS = re.compile(
    r"(通知|公告|规定|办法|细则|批复|复函|函|决定|意见|规则|制度|目录|清单|方案|指引|标准)$"
)


def _text_catalog_ok(
    text: str, entries: list[RepealEntry], *, name: str = ""
) -> bool:
    """纯文本解析的准入检查。

    正文也会出现「1.《某法》……2.《某条例》……」这种编号段落，如果不加限制，
    一份普通的公告会被解析出上百条「废止记录」，把《税收征收管理法》
    这类现行法律错标成废止。所以要求同时满足：

      · 文本开头像一份清单（「废止……目录」「……清单」），或
      · 多数条目带文号/像文件标题
    """
    if not entries:
        return False
    head = re.sub(r"\s+", "", f"{name}{text[:600]}")
    has_title = bool(
        re.search(r"(废止|失效|清理)[^。]{0,24}(目录|清单|文件|名单|法规|规章)", head)
        or re.search(r"(目录|清单)[^。]{0,12}(废止|失效)", head)
    )
    with_no = sum(1 for entry in entries if entry.doc_no)
    doc_like = sum(1 for entry in entries if _DOC_WORDS.search(entry.title or ""))
    ratio_no = with_no / len(entries)
    ratio_doc = doc_like / len(entries)
    return has_title and (ratio_no >= 0.5 or ratio_doc >= 0.8)


def _entries_from_text(text: str, *, default_kind: str = FULL) -> list[RepealEntry]:
    """纯文本清单：PDF / 老 Word 里「1. 关于……的通知（文号）」这种。

    先把所有空白压掉（PDF 会在中文词中间塞空格），再按「序号.」切段。
    序号既可能是 1. / 2、，也可能是 一、/ 二、。
    """
    flat = _flatten(text)
    starts = list(_ITEM_START.finditer(flat))
    entries: list[RepealEntry] = []
    for position, match in enumerate(starts):
        start = match.end()
        end = starts[position + 1].start() if position + 1 < len(starts) else len(flat)
        entry = _parse_segment(flat[start:end], default_kind=default_kind)
        if entry is not None:
            entries.append(
                RepealEntry(
                    row=len(entries) + 1,
                    title=entry.title,
                    doc_no=entry.doc_no,
                    scope=entry.scope,
                    kind=entry.kind,
                    articles=entry.articles,
                )
            )
    return entries


#: 清单条目起点：1. / 2、 / 一、 / 二．；排除 3.5 这种小数
_ITEM_START = re.compile(
    r"(?<![\dA-Za-z])(?:\d{1,3}|[一二三四五六七八九十]{1,3})\s*[.、．](?!\d)"
)

#: 末尾的（文号）
_DOC_NO_TAIL = re.compile(r"[（(]([^（）()]{2,50}?号)[）)]")

#: 范围/处置语
_SCOPE_WORDS = re.compile(r"(?:全文废止|全文失效|全部废止|部分废止|废止|失效|修改)")

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_HYPERLINK = re.compile(r'HYPERLINK\s+"[^"]*"(?:\s*\\?[a-zA-Z]\s*"[^"]*")*')


def _flatten(text: str) -> str:
    text = _CONTROL.sub("", text or "")
    text = _HYPERLINK.sub("", text)
    return re.sub(r"[\s\u3000]+", "", text)


def _parse_segment(segment: str, *, default_kind: str) -> RepealEntry | None:
    text = segment.strip("。；;，,、 ")
    text = _HYPERLINK.sub("", text)
    if not text:
        return None

    doc_no = ""
    matches = list(_DOC_NO_TAIL.finditer(text))
    if matches:
        found = matches[-1]
        doc_no = found.group(1).strip("（）() ")
        text = (text[: found.start()] + text[found.end() :]).strip()

    if text.startswith("《"):
        close = text.find("》", 1)
        if close > 0:
            title = text[1:close]
            scope = text[close + 1 :]
        else:
            title, scope = text[1:], ""
    else:
        # 没有书名号：从「全文废止 / 废止第…」这类处置语处切开
        match = _SCOPE_WORDS.search(text)
        if match and match.start() >= 6:
            title, scope = text[: match.start()], text[match.start() :]
        else:
            title, scope = text, ""

    title = title.strip("《》〈〉（）()。，,；; ")
    scope = scope.strip("。；;，, ")
    if len(title) < 6:
        return None

    kind, articles = classify_scope(scope, default_kind=default_kind)
    if kind is None:
        return None
    return RepealEntry(
        row=0,
        title=title,
        doc_no=doc_no,
        scope=scope[:120],
        kind=kind,
        articles=articles,
    )


# ── 范围判定 ─────────────────────────────────────────────────


def classify_scope(scope: str, *, default_kind: str = FULL) -> tuple[str | None, tuple[int, ...]]:
    """从「全文废止 / 废止第二条 / 第十一条至第十五条 / 现行有效」判断范围。

    返回 (full|partial|None, 条号)。None 表示这条不该进废止清单。
    """
    text = re.sub(r"\s+", "", scope or "")
    if not text:
        return default_kind, ()

    if any(marker in text for marker in _VALID_MARKERS):
        return None, ()
    if "修改" in text and not re.search(r"废止|失效", text):
        return None, ()

    articles = articles_in(text)
    if articles:
        return PARTIAL, articles
    if "全文" in text or "全部" in text:
        return FULL, ()
    if "部分" in text or "附件" in text or "条款" in text:
        return PARTIAL, ()
    if re.search(r"废止|失效", text):
        return FULL, ()
    return default_kind, ()


def articles_in(text: str) -> tuple[int, ...]:
    """从「第十一条至第十五条」「第二条、第五条」里取条号。"""
    found: set[int] = set()
    for match in _RANGE.finditer(text or ""):
        start = chinese_to_int(match.group(1)) or _int(match.group(1))
        end = chinese_to_int(match.group(2)) or _int(match.group(2))
        if start and end and start <= end and end - start <= 500:
            found.update(range(start, end + 1))
    for match in _ARTICLE.finditer(text or ""):
        value = chinese_to_int(match.group(1)) or _int(match.group(1))
        if value:
            found.add(value)
    return tuple(sorted(found))


def _int(text: str) -> int | None:
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def _normalize_date(text: str) -> str | None:
    if not text:
        return None
    match = _DATE.search(text)
    if not match:
        return None
    year, month, day = match.groups()
    return f"{year}-{int(month):02d}-{int(day):02d}"


@dataclass
class _Builder:
    row: int
    title: str
    doc_no: str = ""
    scope: str = ""
    kind: str = FULL
    articles: tuple[int, ...] = ()
    date: str | None = None

    def freeze(self) -> RepealEntry:
        return RepealEntry(
            row=self.row,
            title=self.title,
            doc_no=self.doc_no,
            scope=self.scope,
            kind=self.kind,
            articles=self.articles,
            date=self.date,
        )


# ── 回连知识库 ───────────────────────────────────────────────


def _doc_key(value: str) -> str:
    """文号归一：中英文括号、全书名号、空白一律抹掉。

    库里的 doc_no_norm 是 `汇发(2018)17号`，附件里是 `汇发〔2018〕17号`，
    不统一就永远对不上。
    """
    text = (value or "").replace("〔", "(").replace("〕", ")")
    text = text.replace("［", "(").replace("］", ")").replace("[", "(").replace("]", ")")
    return normalize_name(text)


def _match_titles(value: str) -> set[str]:
    """匹配用的标题候选：整段、书名号里的部分、去掉条款尾巴的部分。

    清单里常见「《X》第二条至第八条」——书名号里才是文件名，
    条款范围是废止范围，不参与匹配。
    """
    keys = set(_title_keys(value))
    inner = re.search(r"《([^》]{2,200})》", value or "")
    if inner:
        keys |= _title_keys(inner.group(1))
    head = re.split(r"第[一二三四五六七八九十百千零〇两\d]{1,8}条", value or "")[0]
    if head and head != value:
        keys |= _title_keys(head)
    return {key for key in keys if key}


def _title_keys(value: str) -> set[str]:
    """标题归一，并额外去掉开头的「（已废止）」这类站点标记。"""
    text = (value or "").replace("<", "").replace(">", "").strip()
    keys = {normalize_name(text)}
    stripped = re.sub(r"^[（(](已废止|已失效|失效)[）)]", "", text)
    if stripped != text:
        keys.add(normalize_name(stripped))
    return {key for key in keys if key}


def match_entries(
    entries: Iterable[RepealEntry],
    *,
    from_key: str,
    by_doc_no: dict[str, str],
    by_title: dict[str, str],
    doc_no_of: dict[str, str] | None = None,
) -> list[MatchedEntry]:
    """逐条回连。只认文号/标题完全一致，不做相似度猜测。

    标题兜底有个陷阱：同名文件可能隔几年又发一次（如「全国职工职业技能大赛
    奖金免征个人所得税的通知」2007、2010 各一份）。清单写了 2007 年的文号、
    库里只有 2010 年那份时，标题完全一样但**不是同一份文件**。所以给了
    `doc_no_of`（doc_key → 文号）时，标题兜底还要求两者的年份/序号一致。
    """
    out: list[MatchedEntry] = []
    seen: set[str] = set()
    for entry in entries:
        target: str | None = None
        by = "none"
        confidence = 0.0

        if entry.doc_no:
            target = by_doc_no.get(_doc_key(entry.doc_no))
            if target:
                by, confidence = "doc_no", 0.98
        if target is None and entry.title:
            for key in _match_titles(entry.title):
                candidate = by_title.get(key)
                if not candidate:
                    continue
                if (
                    entry.doc_no
                    and doc_no_of
                    and not _same_identity(entry.doc_no, doc_no_of.get(candidate, ""))
                ):
                    continue
                target = candidate
                by, confidence = "title", 0.9
                break
        if target == from_key:
            target = None
            by, confidence = "none", 0.0
        if target:
            if target in seen:  # 同一份文件被列两次，只留第一条
                continue
            seen.add(target)

        out.append(
            MatchedEntry(
                entry=entry, target_key=target, by=by, confidence=confidence
            )
        )
    return out


def match_stats(entries: Iterable[MatchedEntry]) -> dict[str, int]:
    counts = {"total": 0, "resolved": 0, "doc_no": 0, "title": 0, "none": 0}
    for item in entries:
        counts["total"] += 1
        if item.resolved:
            counts["resolved"] += 1
            counts[item.by] = counts.get(item.by, 0) + 1
        else:
            counts["none"] += 1
    return counts


def _numbers(value: str) -> list[int]:
    out: list[int] = []
    for token in re.findall(r"\d+", value or ""):
        number = int(token)
        # 两位年份：87 年 → 1987 年
        if len(token) == 2 and number >= 50:
            number += 1900
        elif len(token) == 2:
            number += 2000
        out.append(number)
    return out


def _same_identity(left: str, right: str) -> bool:
    """两份文号里的年份/序号是否一致。任一侧没有数字时放行（无法比较）。"""
    a, b = _numbers(left), _numbers(right)
    if not a or not b:
        return True
    return sorted(a) == sorted(b)


def build_lookup(
    records: Iterable[dict[str, Any]],
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """从记录建两张表：文号→doc_key、标题→doc_key。

    同名/同文号取正文最长的那条：同一份文件在多个站点各挂一次时，
    指向内容最全的锚点。
    """
    by_doc_no: dict[str, str] = {}
    by_title: dict[str, str] = {}
    doc_no_of: dict[str, str] = {}
    best: dict[str, int] = {}
    for record in records:
        key = record.get("doc_key")
        if not key:
            continue
        size = record.get("body_chars") or 0
        if record.get("doc_no_norm"):
            doc_no_of[key] = record["doc_no_norm"]
            doc_key = _doc_key(record["doc_no_norm"])
            if doc_key and (doc_key not in by_doc_no or size > best.get(doc_key, -1)):
                by_doc_no[doc_key] = key
                best[doc_key] = size
        if record.get("title"):
            for title_key in _title_keys(record["title"]):
                if title_key and (title_key not in by_title or size > best.get(title_key, -1)):
                    by_title[title_key] = key
                    best[title_key] = size
    return by_doc_no, by_title, doc_no_of
