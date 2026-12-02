"""上海市税务局政策法规适配器（sh_was）。

列表不是 HTML，是一个 WAS 检索接口（POST，返回 XML）：

    POST https://shanghai.chinatax.gov.cn/was5/web/search
    channelid=123952 & searchword= & extrasql= & page=1 & prepage=15

返回的每条 REC 已经带了标题、文号、发文单位、成文日期、详情页地址。
详情页才是正文所在，字段分布在：

    h1.js_title                       标题
    div.head_show > div               「文号：」「发文单位：」「发文日期：」
    div.article_head > p              「状态：尚未生效 / 全文有效 / 全文失效」
    div.article_body#content          正文（TRS 编辑器导出的 HTML）
    <script>var fileName='<a href=…>' 附件（是 JS 拼出来的，静态 HTML 里没有 <a>）

最后一条是坑：附件链接藏在脚本字符串里，直接找 <a> 会漏，得单独解析。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Iterator
from urllib.parse import urlencode, urljoin

from bs4 import BeautifulSoup

from ..errors import TmfkbError
from ..extract.rules import find_doc_no, normalize_doc_no, split_doc_no
from ..extract.structure import Block, document_blocks
from ..extract.text import clean_text, collapse
from .base import Adapter, Attachment, ListItem, ParsedDoc

# 附件后缀白名单（和外汇局一致）
ATTACHMENT_EXTS = ("pdf", "doc", "docx", "xls", "xlsx", "wps", "et", "zip", "rar", "7z")

_EXT_RE = re.compile(r"\.(" + "|".join(ATTACHMENT_EXTS) + r")$", re.I)

# 附件藏在 script 里：var fileName='<a href="./P0202….doc">名称</a>';
_FILE_NAME_VAR = re.compile(r"var\s+fileName\s*=\s*'(.*?)';", re.S)
_LINK_RE = re.compile(r'href="([^"]+)"[^>]*>(.*?)</a>', re.S)

_LABELS = {
    "文号": "doc_no",
    "发文单位": "orgs",
    "发文日期": "issue_date",
}


class ShWasAdapter(Adapter):
    key = "sh_was"
    raw_suffix = ".html"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.empty_pages: list[int] = []

    def _retry_empty_page(self, page: int, expected_pages: int) -> list[ListItem]:
        """重取一个「明明该有内容却返回 0 条」的页。

        绕开列表缓存（缓存里存的正是那份空响应），最多试 2 次；
        成功就顺手把新响应写回缓存，失败则交回调用方记为空页。
        """
        for _ in range(2):
            try:
                xml_text = self._fetch_page(page)
            except TmfkbError:
                continue
            items = parse_was_xml(xml_text, base=self.source.base_url, page=page)
            if items:
                if self.store is not None:
                    self.store.save_list(self.source.key, self.cache_url(page), xml_text)
                return items
        return []

    # ── 列表（POST 接口）─────────────────────────────────
    def search_payload(self, page: int) -> dict[str, str]:
        payload = {
            "searchword": "",
            "extrasql": "",
            "prepage": "15",
            # channelid 等来自 sources.yaml
            **{k: str(v) for k, v in self.source.params.items()},
            "page": str(page),
        }
        return payload

    def cache_url(self, page: int) -> str:
        """缓存键：接口地址 + 参数。不带这个，每页会覆盖同一个缓存文件。"""
        return f"{self.source.api_url}?{urlencode(self.search_payload(page))}"

    def _fetch_page(self, page: int) -> str:
        if self.fetcher is None:
            raise TmfkbError("sh_was 需要网络抓取，但未提供 Fetcher")
        fetched = self.fetcher.post(
            self.source.api_url,
            data=self.search_payload(page),
            referer=self.source.entry_url,
        )
        return fetched.text

    def iter_items(self, *, pages: int, limit: int | None = None) -> Iterator[ListItem]:
        emitted = 0
        expected_pages: int | None = None
        for page in range(1, pages + 1):
            if expected_pages is not None and page > expected_pages:
                return  # 站点在 XML 头里说了只有这么多页
            xml_text = self.get_list_page(
                self.cache_url(page), page=page, fetch=lambda p=page: self._fetch_page(p)
            )
            if xml_text is None:  # 第 N 页 404：翻到底了
                return
            meta = parse_was_meta(xml_text)
            if expected_pages is None:
                expected_pages = meta.get("pages") or None
            items = parse_was_xml(xml_text, base=self.source.base_url, page=page)
            if not items and expected_pages and page <= expected_pages:
                # 站内偶发空页：HTTP 200、RECORDCOUNT=0，但站点自己说过还有 M 页。
                # 当成「到底」会静默丢掉后面几千条（实测丢了 373 条）。
                items = self._retry_empty_page(page, expected_pages)
            if not items:
                self.empty_pages.append(page)
                continue
            self.pages_read = page
            for item in items:
                yield item
                emitted += 1
                if limit is not None and emitted >= limit:
                    return

    # ── 详情页（HTML）───────────────────────────────────
    def parse_detail(
        self, html: str, *, url: str, item: ListItem | None = None
    ) -> ParsedDoc:
        return parse_detail(html, url=url, item=item)

    def body_blocks(self, html: str) -> list[Block]:
        soup = BeautifulSoup(html, "lxml")
        return document_blocks(_body_node(soup))


# ── 纯函数 ───────────────────────────────────────────────────


_CDATA_INT = {
    "records": re.compile(r"<RECORDCOUNT><!\[CDATA\[(\d+)\]\]></RECORDCOUNT>"),
    "pages": re.compile(r"<PAGECOUNT><!\[CDATA\[(\d+)\]\]></PAGECOUNT>"),
}


def parse_was_meta(xml_text: str) -> dict[str, int]:
    """读 XML 头里的 RECORDCOUNT / PAGECOUNT。

    站点已经告诉我们「总共多少条、多少页」，就不该靠「翻到空页」来猜终点。
    """
    meta: dict[str, int] = {}
    for key, pattern in _CDATA_INT.items():
        match = pattern.search(xml_text)
        if match:
            meta[key] = int(match.group(1))
    return meta


def parse_was_xml(xml_text: str, *, base: str, page: int = 1) -> list[ListItem]:
    """解析 WAS 返回的 XML。CDATA 会被 ElementTree 当普通文本处理。"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise TmfkbError(f"WAS 返回的不是合法 XML：{exc}") from exc

    items: list[ListItem] = []
    for record in root.findall("REC"):
        title = collapse(_findtext(record, "TITLE"))
        rel_url = (_findtext(record, "URL") or "").strip()
        if not title or not rel_url:
            continue
        items.append(
            ListItem(
                url=urljoin(base, rel_url),
                title=title,
                issue_date=normalize_date(_findtext(record, "DOCRELTIME")),
                page=page,
                payload={
                    "wh": collapse(_findtext(record, "WH")),
                    "fwdw": collapse(_findtext(record, "FWDW")),
                    "docreltime": _findtext(record, "DOCRELTIME"),
                    "printtime": _findtext(record, "PRINTTIME"),
                },
            )
        )
    return items


def parse_detail(html: str, *, url: str, item: ListItem | None = None) -> ParsedDoc:
    soup = BeautifulSoup(html, "lxml")
    warnings: list[str] = []
    payload = (item.payload if item is not None else None) or {}

    title = collapse(_text(soup.select_one("h1.js_title")))
    if not title:
        title = item.title if item is not None else ""
        warnings.append("标题取自列表，页面无 h1.js_title")

    meta = _parse_head(soup)

    doc_no = meta.get("doc_no") or payload.get("wh") or ""
    if not doc_no:
        doc_no = find_doc_no(title) or ""
    if not doc_no:
        warnings.append("未找到文号")

    doc_no_norm = normalize_doc_no(doc_no)
    if doc_no and doc_no_norm and split_doc_no(doc_no) is None:
        warnings.append(f"文号结构未识别：{doc_no}")

    issue_date = normalize_date(meta.get("issue_date")) or normalize_date(
        payload.get("docreltime")
    )
    if not issue_date:
        warnings.append("未找到发文日期")

    # 上海的发文单位用单个空格分隔：「国家税务总局 中国国家铁路集团有限公司」
    orgs = tuple(
        part.strip()
        for part in re.split(r"[、，,;；\s]+", meta.get("orgs") or payload.get("fwdw") or "")
        if part.strip()
    )

    status = _parse_status(soup)

    body_node = _body_node(soup)
    blocks = document_blocks(body_node)
    body_text = "\n".join(
        block.text if block.kind != "table" else " | ".join(block.rows[0])
        for block in blocks
        if block.text or block.rows
    )
    if not body_text:
        warnings.append("正文为空")

    attachments = _attachments(soup, body_node, url)

    return ParsedDoc(
        title=title,
        doc_no=doc_no or None,
        doc_no_norm=doc_no_norm,
        issue_date=issue_date,
        orgs=orgs,
        category=None,
        index_no=None,
        body_text=body_text,
        attachments=attachments,
        warnings=tuple(warnings),
        status=status,
    )


def _parse_head(soup: BeautifulSoup) -> dict[str, str]:
    """div.head_show 里是「标签：值」形式的三行。"""
    meta: dict[str, str] = {}
    for node in soup.select("div.head_show div"):
        text = collapse(node.get_text(" ", strip=True))
        if "：" not in text:
            continue
        label, _, value = text.partition("：")
        key = _LABELS.get(label.strip())
        if key:
            meta[key] = collapse(value)
    return meta


def _parse_status(soup: BeautifulSoup) -> str | None:
    node = soup.select_one("div.article_head p")
    if node is None:
        return None
    text = collapse(node.get_text(" ", strip=True))
    text = text.split("：", 1)[-1] if "：" in text else text
    return text or None


def _body_node(soup: BeautifulSoup):
    return (
        soup.select_one("div.article_body")
        or soup.select_one("#content")
        or soup.select_one("div.article_content")
    )


def _attachments(
    soup: BeautifulSoup, body_node, page_url: str
) -> tuple[Attachment, ...]:
    """附件有两个来源：正文里的普通链接，以及脚本里拼出来的链接。"""
    found: list[Attachment] = []
    seen: set[str] = set()

    def add(href: str, name: str) -> None:
        href = (href or "").strip()
        if not href or href.startswith(("javascript:", "#")):
            return
        absolute = urljoin(page_url, href)
        match = _EXT_RE.search(absolute.split("?")[0])
        if not match or absolute in seen:
            return
        seen.add(absolute)
        label = collapse(name) or absolute.rsplit("/", 1)[-1]
        found.append(Attachment(name=label, url=absolute, ext=match.group(1).lower()))

    # 1) 脚本变量里的附件（静态 HTML 里没有 <a>）
    for script in soup.find_all("script"):
        text = script.string or script.get_text() or ""
        for block in _FILE_NAME_VAR.findall(text):
            for href, name in _LINK_RE.findall(block):
                add(href, name)

    # 2) 正文里的普通链接
    if body_node is not None:
        for link in body_node.find_all("a", href=True):
            add(link["href"], link.get_text(" ", strip=True))

    return tuple(found)


def _findtext(record: ET.Element, tag: str) -> str:
    node = record.find(tag)
    if node is None or node.text is None:
        return ""
    return node.text.strip()


def _text(node) -> str:
    return node.get_text(" ", strip=True) if node is not None else ""


def normalize_date(raw: str | None) -> str | None:
    """把 2026年11月4日 / 2026/11/04 / 2026-11-04 统一成 2026-11-04。"""
    if not raw:
        return None
    match = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", str(raw))
    if not match:
        return None
    year, month, day = match.groups()
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
