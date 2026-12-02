"""适配器基类：把「某个站点怎么抓」和「抓下来怎么存」隔开。

一个适配器做四件事：

  iter_items()          从列表页/列表接口吐出条目（网址、标题、日期）
  load_document()       列表阶段能拿到的原始文本（可能只有元数据）
  parse_detail()        把列表文本解析成元数据（标题、文号、日期、附件）
  parse_detail_page()   详情页 HTML → 正文块 + 官方效力状态 + 官方注释

为什么分两级：总局的检索接口一次就给出元数据，但**正文会被截断**
（实测 81 篇停在 500 字），而且不提供「现行有效/已废止」；这些只有
详情页才有。外汇局正好相反，列表页只有标题和日期，正文本来就得抓详情。
所以「要不要再抓一次详情页」由 wants_detail() 决定，而不是写死在流程里。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterator

from ..config import SourceConfig
from ..errors import TmfkbError
from ..extract.structure import Block
from ..net import FetchError, Fetcher
from ..store import RawStore


@dataclass(frozen=True)
class ListItem:
    """列表页上的一条。"""

    url: str
    title: str
    issue_date: str | None
    page: int = 1
    #: 列表接口已经把整条记录返回时挂在这里，供 load_document 直接用
    payload: dict[str, Any] | None = None


@dataclass(frozen=True)
class Attachment:
    """正文里挂的附件。"""

    name: str
    url: str
    ext: str


@dataclass(frozen=True)
class DetailPage:
    """详情页解析结果：正文 + 官方给出的效力信息。"""

    body_blocks: list[Block]
    status: str | None = None
    #: 状态的来源。第三方站点给的效力状态不能冒充「官方标注」
    status_basis: str | None = None
    #: 官方注释。总局用来写「全文废止。参见：《…公告》（…2023年第8号）」
    notes: str = ""
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParsedDoc:
    """详情页解析出来的字段。

    有意只放「从页面上能读到的东西」，不加 raw_path、fetched_at 这类
    运行期信息——那些属于 crawl 层，混进来会让解析函数难以单独测试。
    """

    title: str
    doc_no: str | None
    doc_no_norm: str | None
    issue_date: str | None
    orgs: tuple[str, ...]
    category: str | None
    index_no: str | None
    body_text: str
    attachments: tuple[Attachment, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)
    #: 效力状态：全文有效 / 尚未生效 / 全文失效。不同站点给法不同，没有就 None
    status: str | None = None
    #: 生效日期（页面元数据里直接给出的，比正文正则更可信）
    effective_date: str | None = None
    #: 状态来源：官方页面 = 官方标注；第三方整理站 = 第三方标注
    status_basis: str | None = None

    @property
    def body_chars(self) -> int:
        return len(self.body_text)


class Adapter(ABC):
    """站点适配器。"""

    #: 与 sources.yaml 里的 adapter 字段对应
    key: str = ""

    #: 原始文件的扩展名（存 HTML 还是 JSON）
    raw_suffix: str = ".html"

    #: 详情页另存一份时的扩展名
    detail_suffix: str = ".detail.html"

    def __init__(
        self,
        source: SourceConfig,
        fetcher: Fetcher | None = None,
        *,
        store: RawStore | None = None,
        offline: bool = False,
        refresh: bool = False,
    ) -> None:
        self.source = source
        self.fetcher = fetcher
        self.store = store
        self.offline = offline
        self.refresh = refresh
        #: iter_items 实际读到的页数（可能小于请求页数：翻到末页就停了）
        self.pages_read = 0
        #: 只强制重取列表页、不动详情页缓存（每周更新用）
        self.refresh_lists = False

    def stable_id(self, url: str) -> str:
        """URL → 稳定的文档 id。默认按路径最后一段取，站点 id 会撞车时覆盖它。"""
        from ..store import doc_id_from_url

        return doc_id_from_url(url)

    # ── 列表 ───────────────────────────────────────────────
    @abstractmethod
    def iter_items(self, *, pages: int, limit: int | None = None) -> Iterator[ListItem]:
        """按顺序吐出列表条目，最多 pages 页 / limit 条。"""

    def get_list_text(self, url: str, *, fetch=None) -> str:
        """取列表页文本：本地有缓存就用缓存，否则联网（离线模式则报错）。

        列表页也缓存，`--offline` 才是真的「一个包都不发」。
        `fetch` 用于 POST 型接口（缓存键和请求体对不上时由适配器提供）。
        """
        if self.store is not None and not self.refresh and not self.refresh_lists:
            cached = self.store.load_list(self.source.key, url)
            if cached is not None:
                return cached

        if self.offline:
            raise TmfkbError(
                f"离线模式缺少列表页缓存：{url}。先不带 --offline 跑一次。"
            )

        text = fetch() if fetch is not None else self._get(url)
        if self.store is not None:
            self.store.save_list(self.source.key, url, text)
        return text

    def get_list_page(self, url: str, *, page: int = 1, fetch=None) -> str | None:
        """取一页列表；翻过末页时返回 None，而不是抛错。

        三个站对「超出末页」的反应不一样：总局返回空 JSON、上海返回空 XML，
        这两种都被 `if not items: return` 兜住了；外管局直接 404。以前传一个
        偏大的 --pages（比如实际 28 页却传 40）就会在抓完所有内容之后被
        第 29 页的 404 打断，前 39 条还躺在待落盘队列里 —— 整轮白跑。

        第 1 页 404 仍然照常报错：那不是「翻到底了」，是地址写错了。
        """
        try:
            return self.get_list_text(url, fetch=fetch)
        except FetchError as exc:
            if exc.status == 404 and page > 1:
                return None
            raise

    def _get(self, url: str) -> str:
        if self.fetcher is None:
            raise TmfkbError(f"适配器 {self.key} 需要网络抓取，但未提供 Fetcher")
        return self.fetcher.get(url, referer=self.source.base_url + "/").text

    # ── 详情 ───────────────────────────────────────────────
    def load_document(self, item: ListItem) -> str:
        """取一条条目的原始文本。默认抓详情页 HTML。"""
        return self._get(item.url)

    @abstractmethod
    def parse_detail(
        self, raw: str, *, url: str, item: ListItem | None = None
    ) -> ParsedDoc:
        """解析原始文本。纯函数，不碰网络。"""

    @abstractmethod
    def body_blocks(self, raw: str) -> list[Block]:
        """把列表阶段存的原始文本拆成块（详情页缺失时的退路）。"""

    # ── 详情页（可选）──────────────────────────────────────
    def wants_detail(self) -> bool:
        """是否必须额外抓一次详情页。默认不需要。"""
        return False

    def load_detail(self, item: ListItem) -> str:
        """抓详情页原始 HTML。"""
        return self._get(item.url)

    def parse_detail_page(
        self, raw: str, *, item: ListItem | None = None
    ) -> DetailPage:
        """解析详情页。只有 wants_detail() 为真的适配器需要实现。"""
        raise TmfkbError(f"适配器 {self.key} 不支持详情页解析")

    def detail_blocks(self, raw: str) -> list[Block]:
        """详情页原始文本 → 块。默认与列表文本同一套解析。"""
        return self.body_blocks(raw)
