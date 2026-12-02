"""检索：分词 → FTS5 MATCH → bm25 排序 → 带上下文的片段。

几个刻意的取舍：

1. **先 AND 后 OR。** 查询「跨境电商 保税」时，先用 AND 要求两个词都出现；
   如果一篇都没有，再退化成 OR，按匹配词数排序。宁可少给，不给一堆噪声。
2. **标题加权。** bm25 的第一个权重给 title_seg（10 倍）。
   标题命中「资金池」的文档，通常比正文里顺带提一句的更相关。
3. **片段在 Python 里做。** FTS5 的 snippet() 返回的是分词后的串
   （词与词之间带空格），直接展示会很奇怪；用原文 body 定位再截窗，
   读起来才是正常中文。
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from typing import TextIO

from .tokenize import query_tokens

#: 标题权重。bm25 的值越小越相关
TITLE_WEIGHT = 10.0
BODY_WEIGHT = 1.0

#: 超过这个词数就不再做「任一匹配」放宽
MAX_OR_TOKENS = 3

MODE_AND = "AND"
MODE_OR = "OR"
MODE_EMPTY = "EMPTY"


@dataclass(frozen=True)
class SearchHit:
    doc_key: str
    title: str
    doc_no: str | None
    issue_date: str | None
    source_key: str
    md_path: str | None
    snippet: str
    score: float
    effect_status: str | None = None


@dataclass(frozen=True)
class SearchResult:
    query: str
    tokens: list[str]
    mode: str
    hits: list[SearchHit]
    total: int = 0  # 命中总数（可能大于 len(hits)，因为 limit 截断了）

    @property
    def count(self) -> int:
        return len(self.hits)


def search(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int = 10,
    source: str | None = None,
) -> SearchResult:
    """执行一次检索。"""
    tokens = query_tokens(query)
    if not tokens:
        return SearchResult(query=query, tokens=[], mode=MODE_EMPTY, hits=[])

    hits, total = _run(conn, tokens, MODE_AND, limit, source)
    mode = MODE_AND
    # 词一多，「任一匹配」就等于把全库捞出来。只在 2~3 个词时放宽，
    # 这是「多给一点」和「给一堆噪声」之间的分界线。
    if not hits and 2 <= len(tokens) <= MAX_OR_TOKENS:
        hits, total = _run(conn, tokens, MODE_OR, limit, source)
        mode = MODE_OR

    return SearchResult(
        query=query, tokens=tokens, mode=mode, hits=hits, total=total
    )


def _run(
    conn: sqlite3.Connection,
    tokens: list[str],
    mode: str,
    limit: int,
    source: str | None,
) -> tuple[list[SearchHit], int]:
    match = f" {mode} ".join(_quote(token) for token in tokens)
    sql = """
        SELECT d.doc_key, d.title, d.doc_no, d.issue_date, d.source_key,
               d.md_path, d.body, d.effect_status,
               bm25(document_fts, ?, ?) AS score
        FROM document_fts
        JOIN document AS d ON d.doc_key = document_fts.doc_key
        WHERE document_fts MATCH ?
    """
    params: list[object] = [TITLE_WEIGHT, BODY_WEIGHT, match]

    if source:
        sql += " AND d.source_key = ?"
        params.append(source)

    sql += " ORDER BY score LIMIT ?"
    params.append(limit)

    count_sql = (
        "SELECT COUNT(*) AS n FROM document_fts "
        "JOIN document AS d ON d.doc_key = document_fts.doc_key "
        "WHERE document_fts MATCH ?"
    )
    count_params: list[object] = [match]
    if source:
        count_sql += " AND d.source_key = ?"
        count_params.append(source)
    total = int(conn.execute(count_sql, count_params).fetchone()["n"])

    hits: list[SearchHit] = []
    for row in conn.execute(sql, params):
        hits.append(
            SearchHit(
                doc_key=row["doc_key"],
                title=row["title"],
                doc_no=row["doc_no"],
                issue_date=row["issue_date"],
                source_key=row["source_key"],
                md_path=row["md_path"],
                snippet=make_snippet(row["body"] or "", tokens),
                score=abs(float(row["score"])),
                effect_status=row["effect_status"],
            )
        )
    return hits, total


def _quote(token: str) -> str:
    """FTS5 字符串字面量：用双引号包起来，内部双引号翻倍。"""
    return '"' + token.replace('"', '""') + '"'


# ── 片段 ─────────────────────────────────────────────────────


def make_snippet(
    body: str,
    tokens: list[str],
    *,
    width: int = 90,
    open_mark: str = "«",
    close_mark: str = "»",
) -> str:
    """截取命中词周围的上下文，并把命中词标出来。"""
    if not body:
        return ""
    text = re.sub(r"\s+", " ", body)

    start, end = _best_window(text, tokens, width)
    if start is None:
        return text[:width] + ("…" if len(text) > width else "")

    window = text[start:end]

    pattern = re.compile(
        "|".join(re.escape(t) for t in sorted(tokens, key=len, reverse=True))
    )
    window = pattern.sub(lambda m: f"{open_mark}{m.group(0)}{close_mark}", window)

    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{window}{suffix}"


def _best_window(
    text: str, tokens: list[str], width: int, *, max_positions: int = 300
) -> tuple[int | None, int]:
    """挑一个「覆盖命中词最多」的窗口。

    为什么不直接用第一个命中：搜「资金池」时第一个「资金」可能来自
    「资金归集使用」，和查询意思无关；把「资金…池」都框进来的窗口
    才是有用的上下文。
    """
    positions: list[int] = []
    for token in tokens:
        start = 0
        while len(positions) < max_positions:
            found = text.find(token, start)
            if found == -1:
                break
            positions.append(found)
            start = found + len(token)
    if not positions:
        return None, 0

    best_start, best_score = 0, -1
    for position in positions:
        start = max(0, position - width // 3)
        end = min(len(text), start + width)
        if end - start < width:  # 命中靠近结尾时，往前补足窗口
            start = max(0, end - width)
        window = text[start:end]
        score = sum(1 for token in tokens if token in window)
        if score > best_score:
            best_start, best_score = start, score
            best_end = end
    return best_start, best_end


# ── 输出 ─────────────────────────────────────────────────────


def format_result(result: SearchResult, out: TextIO, *, show_score: bool = False) -> None:
    """把检索结果打成给人看的文本。"""
    if result.mode == MODE_EMPTY:
        print("查询里没有可检索的词（全是标点或停用词）。", file=out)
        return

    if not result.hits:
        print(
            f"没有命中。检索词：{' '.join(result.tokens)}", file=out
        )
        return

    mode_label = "全部匹配" if result.mode == MODE_AND else "放宽为任一匹配"
    shown = (
        f"共 {result.total} 篇，显示 {result.count} 篇"
        if result.total > result.count
        else f"命中 {result.total} 篇"
    )
    print(f"{shown}（{mode_label}：{' '.join(result.tokens)}）", file=out)
    print(file=out)

    for index, hit in enumerate(result.hits, start=1):
        meta = " · ".join(
            part
            for part in (
                hit.issue_date,
                hit.doc_no,
                hit.source_key,
                hit.effect_status,
            )
            if part
        )
        suffix = f"  [score {hit.score:.2f}]" if show_score else ""
        print(f"{index:>2}. {hit.title}{suffix}", file=out)
        print(f"    {meta}", file=out)
        if hit.snippet:
            print(f"    {hit.snippet}", file=out)
        if hit.md_path:
            print(f"    {hit.md_path}", file=out)
        print(file=out)


def to_json(result: SearchResult) -> str:
    return json.dumps(
        {
            "query": result.query,
            "tokens": result.tokens,
            "mode": result.mode,
            "count": result.count,
            "total": result.total,
            "hits": [
                {
                    "doc_key": hit.doc_key,
                    "title": hit.title,
                    "doc_no": hit.doc_no,
                    "issue_date": hit.issue_date,
                    "source_key": hit.source_key,
                    "md_path": hit.md_path,
                    "snippet": hit.snippet,
                    "score": round(hit.score, 4),
                    "effect_status": hit.effect_status,
                }
                for hit in result.hits
            ],
        },
        ensure_ascii=False,
        indent=2,
    )
