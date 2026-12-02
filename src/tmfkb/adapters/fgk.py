"""国家税务总局政策法规库适配器（fgk_json）。

和外汇局完全不同：这不是网页，是一个 JSON 检索接口。

    GET https://fgk.chinatax.gov.cn/search5/search/s
        ?siteCode=bm29000002&column=政策法规&orderBy=5&indexCode=1&pageNum=1

返回体里 `searchResultAll.searchTotal[]` 每条记录**已经带了全文和附件**：

    title       标题（偶尔带 <span> 高亮）
    url         详情页（http，入库前改 https）
    cwrq        成文日期
    govDoc      文号（docNum）、文种（docType）、年份
    pubName     发文单位，逗号分隔
    content     正文纯文本，段落之间用全角空格缩进分隔
    appendix    附件数组（名称、类型、URL）

所以这个源分两级抓：

    列表 JSON（一次 10 条）→ 元数据账本：标题、文号、日期、label、附件
    详情页 HTML（一篇一次）→ 正文、官方效力状态、官方注释

代价是 4928 次详情请求（0.5 QPS 约 2.7 小时），一次性付清；
之后每周只抓新增的几十篇。为什么必须付：列表里的 content 会被截断
（实测 81 篇恰好停在 500 字，法律类占 54 篇），而且列表不提供状态。

已知限制（2026-12 实测）：每页固定 10 条，pageSize 参数无效；
pageNum 最大 493，之后返回空，4975 条里约 47 条翻不到。
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator
from urllib.parse import urlencode, urljoin

from bs4 import BeautifulSoup

from ..errors import TmfkbError
from ..extract.rules import find_doc_no, normalize_doc_no, split_doc_no
from ..extract.structure import (
    KIND_PARAGRAPH,
    Block,
    blocks_to_text,
    document_blocks,
)
from ..extract.text import clean_text, collapse
from .base import Adapter, Attachment, DetailPage, ListItem, ParsedDoc

# 正文用「两个以上全角空格」分段
_PARAGRAPH_SPLIT = re.compile(r"[\u3000]{2,}")
_TAG = re.compile(r"<[^>]+>")


class FgkJsonAdapter(Adapter):
    key = "fgk_json"
    raw_suffix = ".json"

    # ── 列表（其实是检索接口）────────────────────────────
    def search_url(self, page: int) -> str:
        params = dict(self.source.params)
        params["pageNum"] = str(page)
        query = urlencode(params)
        return f"{self.source.api_url}?{query}"

    def iter_items(self, *, pages: int, limit: int | None = None) -> Iterator[ListItem]:
        emitted = 0
        for page in range(1, pages + 1):
            text = self.get_list_page(self.search_url(page), page=page)
            if text is None:  # 第 N 页 404：翻到底了
                return
            data = json.loads(text)
            raw_items = (data.get("searchResultAll") or {}).get("searchTotal") or []
            if not raw_items:
                return  # 翻到空页说明到底了
            self.pages_read = page
            for raw in raw_items:
                item = to_item(raw, page)
                if item is None:
                    continue
                yield item
                emitted += 1
                if limit is not None and emitted >= limit:
                    return

    # ── 详情（已在列表里）────────────────────────────────
    def load_document(self, item: ListItem) -> str:
        if item.payload is None:
            raise TmfkbError(f"fgk 条目缺少原始 JSON：{item.url}")
        return json.dumps(item.payload, ensure_ascii=False)

    def parse_detail(
        self, raw: str, *, url: str, item: ListItem | None = None
    ) -> ParsedDoc:
        return parse_item(json.loads(raw), fallback_url=url)

    def body_blocks(self, raw: str) -> list[Block]:
        return blocks_from_item(json.loads(raw))

    # ── 详情页：正文 + 官方状态 + 官方注释 ────────────────
    def wants_detail(self) -> bool:
        return True

    def detail_blocks(self, raw: str) -> list[Block]:
        return detail_blocks(raw)

    def parse_detail_page(
        self, raw: str, *, item: ListItem | None = None
    ) -> DetailPage:
        return parse_detail_page(raw)


# ── 纯函数 ───────────────────────────────────────────────────


def to_item(raw: dict[str, Any], page: int) -> ListItem | None:
    """把接口返回的一条记录变成 ListItem。"""
    url = _https(raw.get("snapshotUrl") or raw.get("url") or "")
    if not url:
        return None
    return ListItem(
        url=url,
        title=clean_title(raw.get("title")),
        issue_date=issue_date_of(raw),
        page=page,
        payload=raw,
    )


def parse_item(raw: dict[str, Any], *, fallback_url: str = "") -> ParsedDoc:
    warnings: list[str] = []

    title = clean_title(raw.get("title"))
    if not title:
        warnings.append("未找到标题")

    gov = raw.get("govDoc") or {}
    doc_no = collapse(gov.get("docNum")) or None
    if not doc_no:
        doc_no = find_doc_no(raw.get("content")) if raw.get("content") else None
        if doc_no:
            warnings.append("文号取自正文，元数据为空")
        else:
            warnings.append("未找到文号")

    doc_no_norm = normalize_doc_no(doc_no)
    if doc_no and doc_no_norm and split_doc_no(doc_no) is None:
        warnings.append(f"文号结构未识别：{doc_no}")

    issue_date = issue_date_of(raw)
    if not issue_date:
        warnings.append("未找到成文日期")

    orgs = tuple(
        part.strip()
        for part in re.split(r"[,，;；、]", raw.get("pubName") or "")
        if part.strip()
    )

    paragraphs = content_paragraphs(raw.get("content") or "")
    if not paragraphs:
        warnings.append("正文为空")

    attachments = _attachments(raw.get("appendix") or [])

    return ParsedDoc(
        title=title,
        doc_no=doc_no,
        doc_no_norm=doc_no_norm,
        issue_date=issue_date,
        orgs=orgs,
        category=collapse(raw.get("label") or raw.get("xxgk_effectLevel")) or None,
        index_no=None,
        body_text="\n".join(paragraphs),
        attachments=attachments,
        warnings=tuple(warnings),
        status=None,  # 总局接口不直接给效力状态
    )


def blocks_from_item(raw: dict[str, Any]) -> list[Block]:
    content = raw.get("content") or ""
    if not content:
        return []
    if "<" in content:
        # 极少数条目带 HTML 片段，交给通用解析
        node = BeautifulSoup(content, "lxml").find()
        return document_blocks(node.parent if node and node.parent else None)
    return [
        Block(kind=KIND_PARAGRAPH, text=text)
        for text in content_paragraphs(content)
        if text
    ]


def content_paragraphs(content: str) -> list[str]:
    """正文纯文本 → 段落。

    总局的 content 是一整串文本，段落靠「两个全角空格」开头来区分，
    没有换行符。按单换行切会得到 1 段，按 　　 切才是对的。
    """
    if not content:
        return []
    text = content.replace("\r\n", "\n")
    parts = _PARAGRAPH_SPLIT.split(text)
    return [clean_text(part) for part in parts if clean_text(part)]


def clean_title(value: Any) -> str:
    """标题里偶尔有 <span class="highlight"> 之类的高亮标签，去掉。"""
    text = collapse(str(value or ""))
    if "<" in text:
        text = _TAG.sub("", text)
        text = collapse(text)
    return text


def issue_date_of(raw: dict[str, Any]) -> str | None:
    for key in ("cwrq", "pubDate"):
        value = raw.get(key)
        if value and len(str(value)) >= 10:
            return str(value)[:10]
    return None


def _attachments(items: list[dict[str, Any]]) -> tuple[Attachment, ...]:
    result: list[Attachment] = []
    seen: set[str] = set()
    for entry in items:
        url = _https(entry.get("appendixUrl") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        name = collapse(entry.get("appendixName")) or url.rsplit("/", 1)[-1]
        ext = (entry.get("appendixType") or "").lower() or _ext_of(url)
        result.append(Attachment(name=name, url=url, ext=ext))
    return tuple(result)


def _ext_of(url: str) -> str:
    tail = url.rsplit(".", 1)
    return tail[-1].lower() if len(tail) == 2 and len(tail[-1]) <= 5 else ""


def _https(url: str) -> str:
    """接口给的地址是 http，统一改成 https。"""
    url = url.strip()
    if url.startswith("http://"):
        return "https://" + url[len("http://") :]
    return urljoin("https://fgk.chinatax.gov.cn/", url) if url.startswith("/") else url


# ── 详情页 ───────────────────────────────────────────────────


def parse_detail_page(html: str) -> DetailPage:
    """解析总局详情页：完整正文 + 官方效力状态 + 官方注释。

    实测结构（2026-12）：

        p.arc_date > span.xg        效力状态：全文有效 / 全文废止 / 部分失效
        p.arc_date > span.date      成文日期：2024-12-25
        div.arc_cont                正文（Word 导出的富文本，一段一个 <p>）
        div.zs > div.zscont         注释：「全文废止。参见：《…公告》（…）」
    """
    soup = BeautifulSoup(html, "lxml")
    warnings: list[str] = []

    body_node = soup.select_one("div.arc_cont")
    if body_node is None:
        body_node = soup.select_one("div.article") or soup.select_one("#zoom")
        if body_node is not None:
            warnings.append("未找到 div.arc_cont，正文取自 div.article 兜底")

    blocks = document_blocks(body_node)
    if not blocks:
        warnings.append("详情页未解析出正文")

    status = None
    status_node = soup.select_one("p.arc_date span.xg")
    if status_node is not None:
        status = collapse(status_node.get_text()) or None
    if not status:
        # 兜底：只在页头区域找状态词（少数老页面没有 span.xg）。
        # 不能扫整页 —— 正文里常出现「《旧办法》全文废止」这种句子，
        # 整页扫描会把一篇现行有效的文件误标成已废止。
        header = soup.select_one("p.arc_date") or soup.select_one("div.arc")
        if header is not None:
            header_text = collapse(header.get_text(" "))
            for word in ("全文废止", "部分失效", "尚未生效", "全文有效"):
                if word in header_text:
                    status = word
                    break

    notes = ""
    note_node = soup.select_one("div.zs div.zscont") or soup.select_one("div.zs")
    if note_node is not None:
        notes = collapse(note_node.get_text(" ", strip=True))
        notes = notes.removeprefix("注释").strip()

    return DetailPage(
        body_blocks=blocks,
        status=status,
        notes=notes,
        warnings=tuple(warnings),
    )


def detail_blocks(html: str) -> list[Block]:
    return parse_detail_page(html).body_blocks
