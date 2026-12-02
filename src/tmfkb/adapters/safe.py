"""外汇管理局政策法规栏目适配器（https://www.safe.gov.cn/safe/zcfg/）。

页面结构（2026-11 实测）：

列表页
    div.list_conr > ul > li
        dt > a[href][title]     标题 / 详情页链接
        dd                      发布日期

详情页
    div.condition > ul > li > dt + dd
        dt 是标签（「文　　　号：」这类，含全角空格），dd 是值
    div.detail_tit              标题
    div.detail_content#content 正文（Word 导出的富文本，段落是 <p>）

翻页
    /safe/zcfg/index.html  →  index_2.html  →  index_3.html …（没有 index_1.html）
"""

from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..extract.rules import find_doc_no, normalize_doc_no, split_doc_no
from ..extract.structure import blocks_to_text, document_blocks
from ..extract.text import clean_label, clean_text, collapse
from ..net import Fetcher
from .base import Adapter, Attachment, ListItem, ParsedDoc

# 附件后缀白名单。政府网站的附件基本就这几种。
ATTACHMENT_EXTS = ("pdf", "doc", "docx", "xls", "xlsx", "wps", "et", "zip", "rar", "7z")

_EXT_RE = re.compile(r"\.(" + "|".join(ATTACHMENT_EXTS) + r")$", re.I)
_DATE_RE = re.compile(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})")

# 元数据标签 → 字段名。页面上标签带全角空格，clean_label 之后就是这个样子。
_LABELS = {
    "索引号": "index_no",
    "分类": "category",
    "来源": "orgs",
    "发布日期": "issue_date",
    "名称": "name",
    "文号": "doc_no",
}

_ORG_SPLIT = re.compile(r"[、，,;；]+|\s{2,}")


class SafeHtmlAdapter(Adapter):
    key = "safe_html"

    # ── 列表页 ────────────────────────────────────────────
    def list_page_url(self, page: int) -> str:
        if page <= 1:
            return self.source.list_url or self.source.entry_url
        # 第 2 页起是 index_2.html、index_3.html……注意没有 index_1.html
        return (self.source.list_url or self.source.entry_url).replace(
            "index.html", f"index_{page}.html"
        )

    def iter_items(self, *, pages: int, limit: int | None = None) -> Iterator[ListItem]:
        emitted = 0
        for page in range(1, pages + 1):
            text = self.get_list_page(self.list_page_url(page), page=page)
            if text is None:  # 第 N 页 404：翻到底了
                return
            items = parse_list(text, page=page)
            if not items:
                return
            self.pages_read = page
            for item in items:
                yield item
                emitted += 1
                if limit is not None and emitted >= limit:
                    return

    # ── 详情页 ────────────────────────────────────────────
    def parse_detail(
        self, html: str, *, url: str, item: ListItem | None = None
    ) -> ParsedDoc:
        return parse_detail(html, url=url)

    def body_blocks(self, html: str):
        soup = BeautifulSoup(html, "lxml")
        node = soup.select_one("div.detail_content") or soup.select_one("#content")
        return document_blocks(node)


# ── 纯函数，方便单测 ─────────────────────────────────────────


def parse_list(html: str, *, page: int = 1) -> list[ListItem]:
    """解析列表页。"""
    soup = BeautifulSoup(html, "lxml")
    items: list[ListItem] = []

    for li in soup.select("div.list_conr ul li"):
        link = li.find("a", href=True)
        if link is None:
            continue
        href = link["href"].strip()
        if not href or href.startswith("#") or href.startswith("javascript"):
            continue
        title = collapse(link.get("title") or link.get_text(" ", strip=True))
        date_node = li.find("dd")
        date_text = collapse(date_node.get_text(" ", strip=True)) if date_node else ""
        items.append(
            ListItem(
                url=urljoin("https://www.safe.gov.cn/", href),
                title=title,
                issue_date=normalize_date(date_text),
                page=page,
            )
        )
    return items


def parse_detail(html: str, *, url: str) -> ParsedDoc:
    """解析详情页。"""
    soup = BeautifulSoup(html, "lxml")
    warnings: list[str] = []

    meta = _parse_condition(soup)

    title = collapse(_text(soup.select_one("div.detail_tit")))
    if not title:
        title = meta.get("name", "")
    if not title:
        title = _title_from_head(soup)
        warnings.append("标题取自 <title>，页面无 detail_tit")

    doc_no = meta.get("doc_no") or ""
    if not doc_no:
        # 元数据为空时，很多公告其实是把文号写在标题里的
        doc_no = find_doc_no(title) or ""
        if doc_no:
            warnings.append("文号取自标题，元数据为空")
    if not doc_no:
        body_head = _body_head(soup)
        doc_no = find_doc_no(body_head) or ""
        if doc_no:
            warnings.append("文号取自正文，元数据为空")
    if not doc_no:
        warnings.append("未找到文号")

    issue_date = normalize_date(meta.get("issue_date", ""))
    if not issue_date:
        warnings.append("未找到发布日期")

    body_node = soup.select_one("div.detail_content") or soup.select_one("#content")
    blocks = document_blocks(body_node)
    body_text = blocks_to_text(blocks)
    if not body_text:
        warnings.append("正文为空")

    attachments = _attachments(body_node, url)
    orgs = _split_orgs(meta.get("orgs", ""))

    doc_no_norm = normalize_doc_no(doc_no)
    # 自检：文号认不出结构时留个记号，第 3 步质检会用到
    if doc_no and doc_no_norm and split_doc_no(doc_no) is None:
        warnings.append(f"文号结构未识别：{doc_no}")

    return ParsedDoc(
        title=title,
        doc_no=doc_no or None,
        doc_no_norm=doc_no_norm,
        issue_date=issue_date,
        orgs=orgs,
        category=collapse(meta.get("category")) or None,
        index_no=collapse(meta.get("index_no")) or None,
        body_text=body_text,
        attachments=attachments,
        warnings=tuple(warnings),
    )


def _parse_condition(soup: BeautifulSoup) -> dict[str, str]:
    """把 div.condition 里的 dt/dd 读成字典。"""
    meta: dict[str, str] = {}
    for li in soup.select("div.condition li"):
        dt = li.find("dt")
        dd = li.find("dd")
        if dt is None or dd is None:
            continue
        label = clean_label(dt.get_text(" ", strip=True))
        value = collapse(dd.get_text(" ", strip=False))
        target = _LABELS.get(label)
        if target:
            meta[target] = value
    return meta


def _attachments(body_node, page_url: str) -> tuple[Attachment, ...]:
    """正文里的附件链接。"""
    if body_node is None:
        return ()
    found: list[Attachment] = []
    seen: set[str] = set()
    for link in body_node.find_all("a", href=True):
        href = link["href"].strip()
        if not href or href.startswith(("javascript:", "#")):
            continue
        absolute = urljoin(page_url, href)
        path = urlparse(absolute).path
        match = _EXT_RE.search(path)
        if not match:
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        name = collapse(link.get_text(" ", strip=True)) or path.rsplit("/", 1)[-1]
        found.append(Attachment(name=name, url=absolute, ext=match.group(1).lower()))
    return tuple(found)


def _split_orgs(value: str) -> tuple[str, ...]:
    """发文单位可能是「中国人民银行 国家外汇管理局」也可能是顿号分隔。"""
    text = collapse(value)
    if not text:
        return ()
    parts = [p.strip() for p in _ORG_SPLIT.split(text) if p.strip()]
    return tuple(parts) if parts else (text,)


def _body_head(soup: BeautifulSoup) -> str:
    """正文开头一段纯文本，用于兜底找文号。"""
    body = soup.select_one("div.detail_content") or soup.select_one("#content")
    if body is None:
        return ""
    return clean_text(body.get_text(" ", strip=True))[:400]


def _title_from_head(soup: BeautifulSoup) -> str:
    node = soup.find("title")
    if node is None:
        return ""
    text = collapse(node.get_text())
    return text.split("_")[0].strip()


def _text(node) -> str:
    return node.get_text(" ", strip=True) if node is not None else ""


def normalize_date(raw: str | None) -> str | None:
    """把 2026年9月29日 / 2026/9/29 / 2026-09-29 统一成 2026-09-29。"""
    if not raw:
        return None
    match = _DATE_RE.search(raw)
    if not match:
        return None
    year, month, day = match.groups()
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
