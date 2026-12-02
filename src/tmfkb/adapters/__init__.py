"""适配器注册表。

sources.yaml 里的 `adapter` 字段在这里查表。想加一个站点：
写一个新的 Adapter 子类，在 ADAPTERS 里登记，配置里就能引用。
没有登记的 adapter 会在启动时被 config.py 的白名单拦下，
所以这里不会出现「配置写了但代码没有」的情况。
"""

from __future__ import annotations

from typing import Type

from ..config import SourceConfig
from ..errors import TmfkbError
from ..net import Fetcher
from ..store import RawStore
from .base import Adapter
from .fgk import FgkJsonAdapter
from .myq import MyqSitemapAdapter
from .safe import SafeHtmlAdapter

ADAPTERS: dict[str, Type[Adapter]] = {
    FgkJsonAdapter.key: FgkJsonAdapter,
    SafeHtmlAdapter.key: SafeHtmlAdapter,
    MyqSitemapAdapter.key: MyqSitemapAdapter,
}


def build_adapter(
    source: SourceConfig,
    fetcher: Fetcher | None = None,
    *,
    store: RawStore | None = None,
    offline: bool = False,
    refresh: bool = False,
) -> Adapter:
    """按配置造出适配器实例。"""
    adapter_cls = ADAPTERS.get(source.adapter)
    if adapter_cls is None:
        ready = "、".join(sorted(ADAPTERS))
        raise TmfkbError(
            f"数据源 {source.key} 使用的 adapter={source.adapter} 尚未实现。"
            f"当前可用：{ready}"
        )
    return adapter_cls(source, fetcher, store=store, offline=offline, refresh=refresh)
