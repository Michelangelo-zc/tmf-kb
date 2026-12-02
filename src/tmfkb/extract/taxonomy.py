"""税种 / 业务领域标签。

只做「关键词命中」，不上模型、不做分词。规则写死在这张表里，
改完重跑 `tmfkb analyze` 即可，不用重新抓。

一份文件可能同时涉及多个税种（比如「增值税与企业所得税政策衔接」），
所以是列表不是单值，按表中顺序取前 3 个。
"""

from __future__ import annotations

import re
from typing import Iterable

#: (标签, 命中规则)。顺序 = 优先级，越靠前越具体。
RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("会计", re.compile(r"会计准则|会计制度|会计处理|会计核算|会计政策|会计估计")),
    ("增值税", re.compile(r"增值税|营改增|进项税|销项税")),
    ("消费税", re.compile(r"消费税")),
    ("企业所得税", re.compile(r"企业所得税")),
    ("个人所得税", re.compile(r"个人所得税|个税")),
    ("印花税", re.compile(r"印花税")),
    ("土地增值税", re.compile(r"土地增值税")),
    ("房产税", re.compile(r"房产税")),
    ("契税", re.compile(r"契税")),
    ("城镇土地使用税", re.compile(r"城镇土地使用税")),
    ("耕地占用税", re.compile(r"耕地占用税")),
    ("车船税", re.compile(r"车船税")),
    ("资源税", re.compile(r"资源税")),
    ("环境保护税", re.compile(r"环境保护税|环保税|排污费")),
    ("城市维护建设税", re.compile(r"城市维护建设税|城建税")),
    ("关税", re.compile(r"关税|进口环节|出口退税|保税")),
    ("税收征管", re.compile(r"税收征管|征收管理|纳税申报|税务登记|税款征收")),
    ("发票管理", re.compile(r"发票")),
    ("国际税收", re.compile(r"税收协定|避免双重征税|转让定价|非居民|常设机构")),
    ("税收优惠", re.compile(r"税收优惠|减免税|免税|优惠政策")),
    ("非税收入", re.compile(r"非税收入|政府性基金|社会保险费|社保费")),
    # ── 外汇管理 ──
    ("跨境资金", re.compile(r"跨境资金|跨境人民币|资金池|境外放款|外债")),
    ("资本项目", re.compile(r"资本项目|外商直接投资|境外投资|证券投资|QDII|QFII")),
    ("经常项目", re.compile(r"经常项目|货物贸易|服务贸易|转口贸易|结售汇")),
    ("国际收支", re.compile(r"国际收支|申报|统计数据")),
    ("反洗钱", re.compile(r"反洗钱|可疑交易|受益所有人")),
    ("外汇检查", re.compile(r"外汇检查|外汇违规|外汇行政处罚|非法买卖外汇")),
)

#: 兜底标签：一条规则都没命中时用
FALLBACK = "综合"

#: 生成「按税种」索引页时的固定顺序：税种在前，外汇主题在后
GROUP_ORDER = tuple(label for label, _ in RULES) + (FALLBACK,)

MAX_TAGS = 3


def tax_types(title: str, body: str = "", *, limit: int = MAX_TAGS) -> list[str]:
    """按标题优先、正文补充的顺序打标签。"""
    title = title or ""
    body = body or ""
    found: list[str] = []
    for label, pattern in RULES:
        if pattern.search(title):
            found.append(label)
    for label, pattern in RULES:
        if label in found:
            continue
        if pattern.search(body):
            found.append(label)
    if not found:
        return []
    return found[:limit]


def group_of(tags: Iterable[str]) -> str:
    """索引页分组用：取第一个标签，没有标签归「综合」。"""
    for tag in tags:
        return tag
    return FALLBACK
