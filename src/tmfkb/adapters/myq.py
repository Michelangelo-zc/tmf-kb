"""MaoDocs 会计文库适配器（myq_sitemap）。

站点：https://docs.maoyanqing.com/accounting/
性质：第三方整理的会计法规文库（VuePress 2 + Theme Hope），不是政府官网。

为什么单独写适配器：

1. **列表就是 sitemap.xml**。全站 1242 个页面，我们只要 `/accounting/` 下的
   507 个正文页（100 个栏目页是自动生成的目录，没有正文，直接跳过）。
2. **页面自带元数据块**。每篇正文开头有一个 `hint-container`：

       发文机关：财政部
       发布日期：2014-07-23
       生效日期：2014-07-23
       时效性：现行有效
       文号：财政部令第76号

   正好对应我们的头字段。但它是**第三方**整理的，所以状态标成
   `第三方标注`，不能冒充官方结论。
3. **栏目页不能收**。`/accounting/ent/am/` 这类页面只有链接列表，
   正文长度不到 100 字，抓进来只会污染知识库。

正文容器是 `#markdown-content`，第一章是 `<h2>`、每条是 `<p>`，
现有条文切分直接能用。
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..errors import TmfkbError
from ..extract.rules import find_doc_no, normalize_doc_no
from ..extract.structure import Block, blocks_to_text, document_blocks
from ..extract.text import clean_label, clean_text, collapse
from ..status import BASIS_THIRD_PARTY
from .base import Adapter, Attachment, ListItem, ParsedDoc

_URL = re.compile(r"<url>\s*<loc>\s*([^<\s]+)\s*</loc>(?:\s*<lastmod>\s*([^<\s]+)\s*</lastmod>)?", re.S)

#: 元数据标签 → 字段名。页面里用全角冒号，先 clean_label 再比。
_LABELS = {
    "发文机关": "orgs",
    "发布日期": "issue_date",
    "生效日期": "effective_date",
    "时效性": "status",
    "文号": "doc_no",
}

_DATE = re.compile(r"(\d{4})[-/年.月](\d{1,2})[-/月.](\d{1,2})")

#: 正文少于这么多字，判定为栏目页（自动生成的目录）
MIN_CONTENT_CHARS = 200


class MyqSitemapAdapter(Adapter):
    key = "myq_sitemap"

    # ── 列表：sitemap.xml ──────────────────────────────────
    def iter_items(self, *, pages: int, limit: int | None = None) -> Iterator[ListItem]:
        if self.source.list_url is None:
            raise TmfkbError("myq_sitemap 需要在 sources.yaml 里配置 list_url（sitemap 地址）")
        text = self.get_list_text(self.source.list_url)
        self.pages_read = 1

        section = self.source.params.get("section", "/accounting/")
        emitted = 0
        for url, lastmod in parse_sitemap_entries(text):
            path = urlparse(url).path
            if not path.startswith(section):
                continue
            if not path.endswith(".html"):
                continue  # 栏目页（以 / 结尾）是目录，不收
            # lastmod 用来判断「页面有没有改过」：只改过的才重新抓，
            # 否则每周 507 篇全部重下，纯属浪费对方带宽。
            yield ListItem(url=url, title="", issue_date=None, page=1, payload={"lastmod": lastmod})
            emitted += 1
            if limit is not None and emitted >= limit:
                return

    # ── 详情页 ────────────────────────────────────────────
    def parse_detail(
        self, raw: str, *, url: str, item: ListItem | None = None
    ) -> ParsedDoc:
        return parse_detail(raw, url=url)

    def body_blocks(self, raw: str) -> list[Block]:
        return parse_blocks(raw)

    def stable_id(self, url: str) -> str:
        """用路径做 id：/accounting/ent/cas/00.html → ent-cas-00。

        默认的 doc_id_from_url 只取最后一段，`00`、`01` 这种会在不同栏目
        之间撞车（企业准则 00 和 政府准则 00 是两篇）。
        """
        path = urlparse(url).path
        path = path.split("/accounting/", 1)[-1]
        path = path.removesuffix(".html").strip("/")
        slug = re.sub(r"[^A-Za-z0-9]+", "-", path).strip("-")
        return slug or urlparse(url).path.replace("/", "-").strip("-")


# ── 解析 ─────────────────────────────────────────────────────


def parse_sitemap_entries(text: str) -> list[tuple[str, str | None]]:
    """sitemap.xml → [(URL, lastmod)]，保持文件顺序。"""
    entries: list[tuple[str, str | None]] = []
    for match in _URL.finditer(text or ""):
        url = collapse(match.group(1))
        lastmod = collapse(match.group(2)) if match.group(2) else None
        entries.append((url, lastmod or None))
    return entries


def parse_sitemap(text: str) -> list[str]:
    """sitemap.xml → URL 列表（保持文件顺序）。"""
    return [url for url, _ in parse_sitemap_entries(text)]


def parse_detail(html: str, *, url: str = "") -> ParsedDoc:
    soup = BeautifulSoup(html, "lxml")
    warnings: list[str] = []

    title = _title_of(soup)
    if not title:
        warnings.append("未找到标题")

    meta = _metadata(soup)
    doc_no = collapse(meta.get("doc_no") or "") or None
    if not doc_no:
        found = find_doc_no(_content_text(soup))
        if found:
            doc_no = found
            warnings.append("文号取自正文，元数据为空")
    doc_no_norm = normalize_doc_no(doc_no) if doc_no else None

    orgs = tuple(
        part.strip()
        for part in re.split(r"[、，,;；]+|\s{2,}", meta.get("orgs") or "")
        if part.strip()
    )
    if not orgs:
        warnings.append("未找到发文机关")

    issue_date = _date(meta.get("issue_date")) or _jsonld_date(soup)
    if not issue_date:
        warnings.append("未找到发布日期")
    effective_date = _date(meta.get("effective_date"))

    status = collapse(meta.get("status") or "") or None

    blocks = parse_blocks(html)
    if not blocks:
        warnings.append("正文为空")

    return ParsedDoc(
        title=title,
        doc_no=doc_no,
        doc_no_norm=doc_no_norm,
        issue_date=issue_date,
        orgs=orgs,
        category=None,
        index_no=None,
        body_text=blocks_to_text(blocks),
        attachments=(),
        warnings=tuple(warnings),
        status=status,
        effective_date=effective_date,
        status_basis=BASIS_THIRD_PARTY,
    )


def parse_blocks(html: str) -> list[Block]:
    """正文块：`#markdown-content`，去掉开头的「发文信息」提示框。"""
    soup = BeautifulSoup(html, "lxml")
    node = soup.select_one("#markdown-content")
    if node is None:
        node = soup.select_one("main .vp-page-content") or soup.select_one("main")
    if node is None:
        return []

    for hint in node.select(".hint-container"):
        hint.decompose()
    for nav in node.select(".vp-page-nav, .vp-breadcrumb, .page-info"):
        nav.decompose()

    return document_blocks(node)


def _title_of(soup: BeautifulSoup) -> str:
    node = soup.select_one("main .vp-page-title h1") or soup.select_one("main h1")
    if node is not None:
        text = collapse(node.get_text(" "))
        if text:
            return text
    if soup.title is not None:
        return collapse(soup.title.get_text()).split(" | ")[0].strip()
    return ""


def _metadata(soup: BeautifulSoup) -> dict[str, str]:
    """把「发文信息」提示框里的 `li` 拆成字段。"""
    meta: dict[str, str] = {}
    node = soup.select_one("#markdown-content .hint-container")
    if node is None:
        return meta
    for item in node.select("li"):
        text = collapse(item.get_text(" "))
        if "：" in text:
            label, _, value = text.partition("：")
        elif ":" in text:
            label, _, value = text.partition(":")
        else:
            continue
        key = _LABELS.get(clean_label(label))
        if key:
            meta[key] = value.strip()
    return meta


def _jsonld_date(soup: BeautifulSoup) -> str | None:
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or "{}")
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            value = data.get("datePublished") or data.get("dateModified")
            if isinstance(value, str) and len(value) >= 10:
                return value[:10]
    return None


def _content_text(soup: BeautifulSoup) -> str:
    node = soup.select_one("#markdown-content")
    return collapse(node.get_text(" ")) if node is not None else ""


def _date(value: str | None) -> str | None:
    match = _DATE.search(value or "")
    if not match:
        return None
    year, month, day = match.groups()
    return f"{year}-{int(month):02d}-{int(day):02d}"
