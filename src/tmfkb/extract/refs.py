"""条文引用的抽取与解析。

要解决的是需求里那句：

    《某某实施条例》第 X 条：「《某某法》第 Y 条所说的『专业名词』是指……」

抽出来之后，知识库里就有了一条**双向**的条文级链接：
A 的第 X 条 → B 的第 Y 条（释义），同时 B 的第 Y 条被 A 第 X 条引用。
两边各写各的一行，谁也不会漏。

三个阶段：
  extract_refs()   纯正则，抓「《X》第 N 条」，带出处句子
  clean_law()      把「根据《X》」「《X》的」这类写法洗成 X
  resolve_refs()   把 X 解析成 doc_key，并校验 N 不超过目标条文数

解析不到的一律不建边（宁可缺边不可错边），但会保留在未解析清单里，
方便每周看一眼「哪些简称还没登记」。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from .articles import chinese_to_int
from .text import collapse

#: 《X》第 N 条
BOOK_REF = re.compile(
    r"《(?P<law>[^》]{2,80})》\s*第\s*(?P<no>[一二三四五六七八九十百千零〇两\d]{1,8})\s*条"
)

#: 不带书名号的写法：「增值税法第三条」「本条例第三条」。
#: 政府公文里这种写法极多（实测《增值税法实施条例》全文 40+ 处），
#: 只认书名号会把最重要的引用全漏掉。
BARE_ARTICLE = re.compile(r"第\s*(?P<no>[一二三四五六七八九十百千零〇两\d]{1,8})\s*条")

#: 《X》（以下简称 Y）—— 在同一篇里把简称登记下来，后面的「Y 第 N 条」才认得出
LOCAL_ALIAS = re.compile(
    r"《(?P<full>[^》]{2,80})》\s*[（(]\s*以下简称\s*(?P<short>[^）)]{2,20})\s*[）)]"
)

#: 本法/本条例/本办法 第 N 条 —— 指向自己，不算跨文档
SELF_REF = re.compile(
    r"(?P<law>本法|本条例|本办法|本规定|本细则|本规则)\s*"
    r"第\s*(?P<no>[一二三四五六七八九十百千零〇两\d]{1,8})\s*条"
)

_SENTENCE = re.compile(r"(?<=[。；！？])")
_QUOTE_LIMIT = 160

KIND_CITE = "引用"
KIND_DEFINE = "释义"
KIND_BASIS = "依据"

_LEAD_BASIS = re.compile(r"(根据|依据|依照|按照|遵照|参照|符合)\s*$")

#: 裸引用里允许出现在法规名前面的连接词/动词；匹配到名字后不会包含它们
_NAME_MAX = 16
_NAME_MIN = 3
_DEFINE_HINT = re.compile(r"所称|是指|系指|指的是|定义为")
_TRAIL = " 　,，。、;；:："


@dataclass(frozen=True)
class RefCandidate:
    """一处原文引用（尚未解析到文档）。"""

    law: str
    article: int
    kind: str
    quote: str


def clean_law(name: str) -> str:
    """把引用里写的名字洗成可解析的形式。"""
    text = collapse(name or "").strip(_TRAIL)
    if text.startswith("《") and text.endswith("》"):
        text = text[1:-1]
    # 「中华人民共和国 X 法」保留全称，解析器会自己试去前缀
    if len(text) > 4 and text.endswith("的"):
        text = text[:-1]
    return text.strip(_TRAIL)


def sentence_of(text: str, start: int, end: int) -> str:
    """取命中位置所在的整句，作为出处原文。"""
    left = 0
    for match in _SENTENCE.finditer(text, 0, start):
        left = match.end()
    right = len(text)
    for match in _SENTENCE.finditer(text, end):
        right = match.end()
        break
    quote = collapse(text[left:right]).strip()
    return quote[:_QUOTE_LIMIT]


def _kind_of(sentence: str, start_in_sentence: int) -> str:
    before = sentence[:start_in_sentence]
    if _LEAD_BASIS.search(before):
        return KIND_BASIS
    if _DEFINE_HINT.search(sentence):
        return KIND_DEFINE
    return KIND_CITE


def detect_local_aliases(text: str) -> dict[str, str]:
    """抽「《全称》（以下简称 简称）」，返回 简称 → 全称。"""
    pairs: dict[str, str] = {}
    for match in LOCAL_ALIAS.finditer(text or ""):
        full = collapse(match.group("full"))
        short = collapse(match.group("short"))
        if full and short and short != full:
            pairs[short] = full
    return pairs


def prepare_name_set(names: Iterable[str], ignore: Iterable[str] = ()) -> frozenset[str]:
    """把已知法规名表预处理成集合（一次构建，多次复用）。

    extract_refs 是按段落调用的，名字表几千条，每个段落重建一次会拖慢整个分析。
    """
    ignored = {collapse(word) for word in ignore}
    cleaned: set[str] = set()
    for name in names:
        value = collapse(name or "")
        if value and _NAME_MIN <= len(value) <= _NAME_MAX and value not in ignored:
            cleaned.add(value)
    return frozenset(cleaned)


def _known_name_at(
    text: str, position: int, names: frozenset[str], extra: frozenset[str] = frozenset()
) -> str | None:
    """从 position 往前看，能不能在结尾处对上一个已知法规名（取最长）。

    只做「后缀命中」，不做全文正则：几千个名字逐个 finditer 太慢，
    而引用一定是紧挨在「第 N 条」前面的。
    """
    window = text[max(0, position - _NAME_MAX) : position]
    for size in range(min(len(window), _NAME_MAX), _NAME_MIN - 1, -1):
        candidate = window[-size:]
        if candidate in names or candidate in extra:
            return candidate
    return None


def extract_refs(
    text: str,
    *,
    ignore: Iterable[str] = (),
    names: Iterable[str] | frozenset[str] = (),
    local_aliases: Mapping[str, str] | None = None,
    limit: int = 200,
) -> list[RefCandidate]:
    """抽出一篇正文里的全部跨文档条文引用（去重）。

    两种写法都认：
      《中华人民共和国增值税法》第二十条      （书名号）
      增值税法第二十条、本条例第十条          （裸引用 / 自引用）
    裸引用靠已知名字表做「后缀命中」，认不出的名字直接放弃 —— 宁可漏，不可错连。
    """
    if not text:
        return []

    ignored = {collapse(word) for word in ignore}
    alias_map = dict(local_aliases or {})
    if isinstance(names, frozenset):
        known = names
        extra = frozenset(alias_map)
    else:
        known = prepare_name_set(names, ignore)
        extra = frozenset()

    found: list[RefCandidate] = []
    seen: set[tuple[str, int, str]] = set()

    def add(law: str, article: int | None, start: int, end: int) -> None:
        if not law or article is None:
            return
        law = alias_map.get(law, law)
        law = clean_law(law)
        if not law or law in ignored:
            return
        sentence = sentence_of(text, start, end)
        kind = _kind_of(sentence, max(0, start - _sentence_start(text, start)))
        key = (law, article, kind)
        if key in seen:
            return
        seen.add(key)
        found.append(RefCandidate(law=law, article=article, kind=kind, quote=sentence))

    for match in BOOK_REF.finditer(text):
        add(
            clean_law(match.group("law")),
            chinese_to_int(match.group("no")),
            match.start(),
            match.end(),
        )
        if len(found) >= limit:
            return found

    if known:
        for match in BARE_ARTICLE.finditer(text):
            # 前面紧挨着书名号说明已经按第一种写法处理过
            if text[max(0, match.start() - 1) : match.start()] == "》":
                continue
            law = _known_name_at(text, match.start(), known, extra)
            if law is None:
                continue
            add(law, chinese_to_int(match.group("no")), match.start(), match.end())
            if len(found) >= limit:
                return found

    return found


def self_refs(text: str) -> list[tuple[int, str]]:
    """「本条例第 N 条」这类自引用，返回 (条号, 出处句子)，供一致性检查用。"""
    if not text:
        return []
    out: list[tuple[int, str]] = []
    for match in SELF_REF.finditer(text):
        article = chinese_to_int(match.group("no"))
        if article is None:
            continue
        out.append((article, sentence_of(text, match.start(), match.end())))
    return out


def _sentence_start(text: str, position: int) -> int:
    start = 0
    for match in _SENTENCE.finditer(text, 0, position):
        start = match.end()
    return start


def resolve_refs(
    candidates: Sequence[RefCandidate | dict[str, Any]],
    *,
    from_key: str,
    from_article: int | None,
    index,
    ignore: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """把候选引用解析成条文边。

    返回的每条都是一个 dict，`resolved` 标明解析成功与否：
      · 成功 → to_key/to_title/to_article 齐全，可以建边、可以渲染链接
      · 失败 → 保留 to_title_raw 与 reason，进「未解析引用」清单

    不建边的情况：指向自己、名字被忽略、目标不存在、条号超出目标条文数。
    """
    ignored = {collapse(word) for word in ignore}
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int | None, str]] = set()

    for item in candidates:
        if isinstance(item, dict):
            law = item.get("law") or ""
            article = item.get("article")
            kind = item.get("kind") or KIND_CITE
            quote = item.get("quote") or ""
            source_article = item.get("from_article", from_article)
        else:
            law, article, kind, quote = item.law, item.article, item.kind, item.quote
            source_article = from_article

        law = clean_law(law)
        if not law or law in ignored:
            continue
        if article is None:
            continue

        target, how = index.resolve(law)
        reason = ""
        if target is None:
            reason = "知识库中未找到该文件"
        elif target == from_key:
            continue  # 指向自己，不产生跨文档边
        else:
            count = index.article_count(target)
            if count == 0:
                # 目标文件没切出条文（正文只有附件、或解析失败），
                # 链到 #art-N 一定是死链，宁可标未解析
                reason = "目标文件无条文结构"
                target = None
            elif count and article > count:
                reason = f"条号越界（目标共 {count} 条）"
                target = None

        key = (target or law, article, kind)
        if key in seen:
            continue
        seen.add(key)

        out.append(
            {
                "from_key": from_key,
                "from_article": source_article,
                "to_title_raw": law,
                "to_key": target,
                "to_title": index.title_of(target) if target else "",
                "to_article": article,
                "kind": kind,
                "quote": quote,
                "resolved": target is not None,
                "reason": reason,
                "method": how,
            }
        )

    return out
