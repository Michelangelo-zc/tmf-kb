"""效力状态与失效日期：能官方就官方，不能官方就推定，但一定留痕。

合规场景里最危险的一句话是「现行有效」。官网写的是官方结论，
我们自己推出来的必须标清楚是推的，还要写清「截至哪天」——
半年后有人拿它做判断，得知道这个结论的保质期。

四种情况，优先级从高到低：

1. 页面自带状态（总局详情页有「全文有效 / 全文废止 / 部分失效」）
   → status_basis = 官方标注
2. 库里有另一篇文件废止它（repeals 边，来自正文或公告附件的废止目录）
   → 已废止，失效日期取废止文件的生效日，status_basis = 依据废止文件推定
   只废止部分条款（repeals_partial）→ 部分失效，不写失效日期
3. 生效日期在今天之后
   → 尚未生效
4. 其余
   → 现行有效，status_basis = 未发现废止文件推定，并记 status_as_of
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

STATUS_VALID = "现行有效"
STATUS_AMENDED = "已修改"
STATUS_REPEALED = "已废止"
STATUS_PARTIAL = "部分失效"
STATUS_NOT_YET = "尚未生效"
STATUS_UNKNOWN = "未知"

STATUS_ORDER = (
    STATUS_VALID,
    STATUS_AMENDED,
    STATUS_NOT_YET,
    STATUS_PARTIAL,
    STATUS_REPEALED,
    STATUS_UNKNOWN,
)

BASIS_OFFICIAL = "官方标注"
BASIS_THIRD_PARTY = "第三方标注"
BASIS_TITLE = "官方标注（标题）"
BASIS_REPEALED = "依据废止文件推定"
BASIS_ASSUMED = "未发现废止文件推定"

EVENT_REPEAL = "废止"
EVENT_PARTIAL = "部分废止"
EVENT_AMEND = "修改"

_DATE = re.compile(r"(\d{4})\s*[-年/]\s*(\d{1,2})\s*[-月/]\s*(\d{1,2})")

#: 「日期 …（24 字以内）… 废止/失效」才算失效日期，避免把发布日期当废止日
_DATE_TO_REPEAL = re.compile(
    r"(\d{4})\s*[年./\-]\s*(\d{1,2})\s*[月./\-]\s*(\d{1,2})\s*日?"
    r"[^。；]{0,24}?(?:废止|失效|停止执行)"
)

#: 站点直接在标题前加的状态标记，例如「（已废止）外商投资企业外汇登记管理暂行办法」。
#: 只认括号里的写法 —— 「关于废止《X》的决定」是在废止别人，不是自己被废止。
_TITLE_MARKERS = ("（已废止）", "(已废止)", "（已失效）", "(已失效)", "（失效）", "(失效)")


def normalize_official(raw: str | None) -> str | None:
    """把站点写法归一成四种状态之一。认不出返回 None。"""
    text = (raw or "").strip()
    if not text:
        return None
    if "部分" in text and ("失效" in text or "废止" in text):
        return STATUS_PARTIAL
    if "失效" in text or "废止" in text:
        return STATUS_REPEALED
    if "尚未" in text or "未生效" in text:
        return STATUS_NOT_YET
    # 「已修改」表示文本被后续文件改过，正文可能不是最新版本；
    # 不能当成「现行有效」——那会让 Agent 以为手上的条文就是现行条文。
    if "修改" in text:
        return STATUS_AMENDED
    if "有效" in text:
        return STATUS_VALID
    return None


def date_from_notes(notes: str | None, *, issue_date: str | None = None) -> str | None:
    """从官方注释里取「自某日起废止」的日期。

    注释里也可能出现发布日、修订日；只认日期后面紧跟「废止/失效/停止执行」
    的那一句，并丢弃早于成文日期的候选。
    """
    text = notes or ""
    best: str | None = None
    for match in _DATE_TO_REPEAL.finditer(text):
        year, month, day = match.groups()
        value = f"{year}-{int(month):02d}-{int(day):02d}"
        if issue_date and value < issue_date:
            continue
        if best is None or value < best:
            best = value
    return best


def marker_status(title: str | None) -> str | None:
    """从标题里的「（已废止）」这类标记判断状态。"""
    text = title or ""
    for marker in _TITLE_MARKERS:
        if marker in text:
            return STATUS_REPEALED
    return None


def date_from_text(text: str | None) -> str | None:
    match = _DATE.search(text or "")
    if not match:
        return None
    year, month, day = match.groups()
    return f"{year}-{int(month):02d}-{int(day):02d}"


@dataclass(frozen=True)
class IncomingRef:
    """别人指向本文的一条关系（已带对方文件的日期）。"""

    from_key: str
    from_title: str
    kind: str  # repeals / amends
    date: str | None
    evidence: str


def derive(
    *,
    official: str | None,
    effective_date: str | None,
    incoming: Iterable[IncomingRef],
    today: str,
    title: str | None = None,
    official_basis: str = BASIS_OFFICIAL,
    issue_date: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """算出状态相关的全部字段。返回可直接写进记录的 dict。"""
    refs = list(incoming)
    repeals = [ref for ref in refs if ref.kind == "repeals"]
    partials = [ref for ref in refs if ref.kind == "repeals_partial"]
    amends = [ref for ref in refs if ref.kind == "amends"]

    changes: list[dict[str, Any]] = []
    for ref in repeals:
        changes.append(
            {
                "date": ref.date,
                "event": EVENT_REPEAL,
                "by": ref.from_key,
                "by_title": ref.from_title,
                "evidence": ref.evidence,
            }
        )
    for ref in partials:
        changes.append(
            {
                "date": ref.date,
                "event": EVENT_PARTIAL,
                "by": ref.from_key,
                "by_title": ref.from_title,
                "evidence": ref.evidence,
            }
        )
    for ref in amends:
        changes.append(
            {
                "date": ref.date,
                "event": EVENT_AMEND,
                "by": ref.from_key,
                "by_title": ref.from_title,
                "evidence": ref.evidence,
            }
        )
    changes.sort(key=lambda item: (item.get("date") or "", item.get("event") or ""))

    repealed_by = repeals[0].from_key if repeals else None
    expire_date = None
    if repeals:
        expire_date = repeals[0].date or date_from_text(repeals[0].evidence)

    normalized = normalize_official(official)
    marked = marker_status(title)
    if normalized:
        status, basis = normalized, official_basis
        if normalized == STATUS_REPEALED:
            # 官方只写「全文废止」时通常没有日期；不能拿**生效日期**当失效日期，
            # 那会把「2008 年生效」写成「2008 年失效」。有废止文件日期就用它。
            expire_date = date_from_text(official) or expire_date
    elif marked:
        status, basis = marked, BASIS_TITLE
    elif repeals:
        status, basis = STATUS_REPEALED, BASIS_REPEALED
    elif partials:
        # 只有部分条款被废止：整篇不能写「已废止」，否则会把还在用的条款一起否掉
        status, basis = STATUS_PARTIAL, BASIS_REPEALED
    elif effective_date and effective_date > today:
        status, basis = STATUS_NOT_YET, BASIS_OFFICIAL
    else:
        status, basis = STATUS_VALID, BASIS_ASSUMED

    # 官方注释里常写「自 2026 年 1 月 1 日起，全文废止」，日期就在这句话里。
    # 只从废止/失效句子里取，且不能早于成文日期。
    if status == STATUS_REPEALED and not expire_date:
        expire_date = date_from_notes(notes, issue_date=issue_date)

    # 只有「已废止」才拥有失效日期与废止文件。现行有效/已修改/部分失效
    # 带着 expire_date 是自相矛盾的，也是上一版最刺眼的数据问题。
    if status != STATUS_REPEALED:
        expire_date = None
        repealed_by = None
    # 失效日期早于成文日期，一定是抽错了（例如把正文里的历史日期当废止日）
    if expire_date and issue_date and expire_date < issue_date:
        expire_date = None

    return {
        "status": status,
        "status_basis": basis,
        "status_as_of": today,
        "expire_date": expire_date,
        "repealed_by": repealed_by,
        "partial_repealed_by": [ref.from_key for ref in partials],
        "amended_by": [ref.from_key for ref in amends],
        "changes": changes,
    }


def label_of(status: str) -> str:
    """给人看的状态名。"""
    return status or STATUS_UNKNOWN


def status_order(status: str) -> int:
    try:
        return STATUS_ORDER.index(status)
    except ValueError:
        return len(STATUS_ORDER)


def build_incoming(
    relations_by_target: Mapping[str, list[dict[str, Any]]],
    dates: Mapping[str, str | None],
) -> dict[str, list[IncomingRef]]:
    """把「别人指向我」的关系整理成 IncomingRef，dated 好给对方用。"""
    out: dict[str, list[IncomingRef]] = {}
    for target, relations in relations_by_target.items():
        for relation in relations:
            kind = relation.get("type")
            if kind not in ("repeals", "amends"):
                continue
            out.setdefault(target, []).append(
                IncomingRef(
                    from_key=relation.get("from_key") or "",
                    from_title=relation.get("from_title") or relation.get("to_title") or "",
                    kind=kind,
                    date=dates.get(relation.get("from_key") or ""),
                    evidence=relation.get("evidence") or "",
                )
            )
    return out
