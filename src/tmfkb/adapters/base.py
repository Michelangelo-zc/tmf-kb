"""适配器基类：把「某个站点怎么抓」和「抓下来怎么存」隔开。

一个适配器做三件事：

  iter_items()     从列表页/列表接口吐出条目（网址、标题、日期）
  load_document()  把一条条目变成「可落盘的原始文本」
  parse_detail()   把那份原始文本解析成 ParsedDoc

关键在 load_document：**默认是抓详情页 HTML，但可以覆盖**。
总局政策法规库的检索接口在列表阶段就把全文和附件一起返回了，
一条 JSON 就是一份完整档案 —— 强行再抓 5000 次详情页，
既慢 2.7 小时，又是纯纯的无用请求。

所以「原始文本」不一定是 HTML：总局源存的是 JSON，上海和外汇局存的是 HTML。
谁存的谁负责解析，parse_detail 收到的一定是自己能读懂的格式。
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

    @property
    def body_chars(self) -> int:
        return len(self.body_text)


class Adapter(ABC):
    """站点适配器。"""

    #: 与 sources.yaml 里的 adapter 字段对应
    key: str = ""

    #: 原始文件的扩展名（存 HTML 还是 JSON）
    raw_suffix: str = ".html"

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

    # ── 列表 ───────────────────────────────────────────────
    @abstractmethod
    def iter_items(self, *, pages: int, limit: int | None = None) -> Iterator[ListItem]:
        """按顺序吐出列表条目，最多 pages 页 / limit 条。"""

    def get_list_text(self, url: str, *, fetch=None) -> str:
        """取列表页文本：本地有缓存就用缓存，否则联网（离线模式则报错）。

        列表页也缓存，`--offline` 才是真的「一个包都不发」。
        `fetch` 用于 POST 型接口（缓存键和请求体对不上时由适配器提供）。
        """
        if self.store is not None and not self.refresh:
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
        """把正文拆成块，供 Markdown 渲染使用。"""
