"""文档关系：把「引用」变成有向边。

开发文档里的关系类型，这一层实现四类：

  implements   根据《X》制定本 Y      —— 本条例落实 X
  references   《X》第 N 条 / 《X》    —— 引用 X
  repeals      《X》予以废止           —— 废止 X
  amends       将《X》第 N 条修改为      —— 修改 X

原则（开发文档 D8）：**宁可缺边，不可错边**。
所有边都必须在知识库里找到目标文档才算数，找不到就记成「未解析引用」，
留给以后补数据，绝不凭标题相似度猜一条边出来。

每条边都带 evidence（原文句子），人能一眼看出为什么连这两篇。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from .extract.fields import (
    BasisRef,
    ChangeRef,
    chinese_to_int,
)
from .extract.text import collapse

# 关系类型
SAME_DOC = "same_doc"
IMPLEMENTS = "implements"
REFERENCES = "references"
REPEALS = "repeals"
AMENDS = "amends"

# 标题包含匹配的阈值：短串至少 8 字，且长度比不低于 0.5。
# 这是为了挡住「裁量基准」这种四字简称去误连一篇长标题的文件。
CONTAIN_MIN_CHARS = 8
CONTAIN_MIN_RATIO = 0.5

# 包含匹配的置信度惩罚（比完全相等低一档，可人工筛）
CONTAIN_PENALTY = 0.85

# 置信度：显式规则给高，间接推断给低
CONFIDENCE = {
    SAME_DOC: 1.0,
    IMPLEMENTS: 0.95,
    REFERENCES: 0.9,
    REPEALS: 0.85,
    AMENDS: 0.9,
}

# 条款引用：《增值税法》第二十二条 / 本条例第五条
RE_CLAUSE_REF = re.compile(
    r"《?(?P<law>[\u4e00-\u9fa5]{2,30}?(?:法|条例|办法|规定|细则|规则))》?"
    r"\s*第\s*(?P<no>[一二三四五六七八九十百零〇\d]+)\s*条"
)

_STRIP = re.compile(r"[\s《》〈〉\"'“”‘’·,，.。、:：;；()（）]")


@dataclass(frozen=True)
class ResolutionIndex:
    """全库索引：靠它把「标题/文号」解析成 doc_key。"""

    by_doc_no: dict[str, str] = field(default_factory=dict)
    by_title: dict[str, str] = field(default_factory=dict)

    def resolve(self, name: str | None) -> tuple[str | None, str]:
        """返回 (doc_key, 匹配方式)。匹配方式用于给不同的置信度。"""
        if not name:
            return None, "none"
        key = normalize_name(name)
        if not key:
            return None, "none"

        exact = self.by_title.get(key) or self.by_doc_no.get(key)
        if exact:
            return exact, "exact"

        found = self._containment(key)
        if found:
            return found, "contains"
        return None, "none"

    def _containment(self, key: str) -> str | None:
        """唯一包含匹配：引用常是标题的简写（少个「关于发布…的公告」前缀）。

        必须同时满足：候选唯一、短串够长、长度比够高。三条缺一不可，
        否则「裁量基准」会连到任意一篇带这四个字的文件上。
        """
        candidates: list[tuple[str, str]] = []
        for title_key, doc_key in self.by_title.items():
            if key in title_key or title_key in key:
                short, long = sorted((key, title_key), key=len)
                if len(short) < CONTAIN_MIN_CHARS:
                    continue
                if len(short) / len(long) < CONTAIN_MIN_RATIO:
                    continue
                candidates.append((title_key, doc_key))
        if len(candidates) == 1:
            return candidates[0][1]
        return None


def normalize_name(name: str) -> str:
    """去掉书名号、空格、标点，用于宽松匹配标题。"""
    return _STRIP.sub("", name or "")


def build_index(records: Iterable[dict[str, Any]]) -> ResolutionIndex:
    by_doc_no: dict[str, str] = {}
    by_title: dict[str, str] = {}
    for record in records:
        doc_key = record.get("doc_key")
        if not doc_key:
            continue
        if record.get("doc_no_norm"):
            by_doc_no.setdefault(normalize_name(record["doc_no_norm"]), doc_key)
        if record.get("title"):
            by_title.setdefault(normalize_name(record["title"]), doc_key)
    return ResolutionIndex(by_doc_no=by_doc_no, by_title=by_title)


def build_relations(
    *,
    doc_key: str,
    title: str,
    citations: Iterable[str],
    basis: Iterable[BasisRef],
    changes: Iterable[ChangeRef],
    index: ResolutionIndex,
) -> tuple[list[dict[str, Any]], list[str]]:
    """返回 (关系列表, 未解析的引用标题列表)。"""
    relations: list[dict[str, Any]] = []
    unresolved: list[str] = []
    seen: set[tuple[str, str]] = set()

    def add(
        rel_type: str,
        resolved: tuple[str | None, str],
        target_title: str,
        evidence: str,
    ) -> None:
        target_key, how = resolved
        if not target_key or target_key == doc_key:
            return
        key = (rel_type, target_key)
        if key in seen:
            return
        seen.add(key)
        confidence = CONFIDENCE[rel_type]
        if how == "contains":
            confidence = round(confidence * CONTAIN_PENALTY, 3)
        relations.append(
            {
                "type": rel_type,
                "to_key": target_key,
                "to_title": target_title,
                "evidence": evidence[:200],
                "confidence": confidence,
                "method": "rule" if how == "exact" else "rule_title_contains",
            }
        )

    # 1) 制定依据 → implements
    for ref in basis:
        add(IMPLEMENTS, index.resolve(ref.title), ref.title, ref.evidence)

    # 2) 废止 / 修改
    for change in changes:
        rel_type = REPEALS if change.action == "repeal" else AMENDS
        target_title = change.title or (change.evidence[:40])
        add(rel_type, index.resolve(change.title), target_title, change.evidence)

    # 3) 其他引用 → references
    basis_titles = {normalize_name(ref.title) for ref in basis}
    for cited in citations:
        if normalize_name(cited) in basis_titles:
            continue  # 已经作为依据建过边了
        target_key, how = index.resolve(cited)
        if target_key:
            add(REFERENCES, (target_key, how), cited, f"文中引用《{cited}》")
        else:
            unresolved.append(cited)

    relations.sort(key=lambda item: (item["type"], item["to_key"]))
    return relations, unresolved


def build_same_doc_edges(records: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """同一份文件在多个源各挂一次 → same_doc 边。

    这是唯一一种「不靠正文、只靠身份」就能确定的关系：
    文号相同即同一份文件。主记录选正文最全的那条，其余指向它。
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        norm = record.get("doc_no_norm")
        if norm:
            groups.setdefault(norm, []).append(record)

    edges: dict[str, list[dict[str, Any]]] = {}
    for norm, group in groups.items():
        if len(group) < 2:
            continue
        primary = max(
            group,
            key=lambda r: (r.get("body_chars") or 0, len(r.get("title") or "")),
        )
        for record in group:
            if record.get("doc_key") == primary.get("doc_key"):
                continue
            edges.setdefault(record["doc_key"], []).append(
                {
                    "type": SAME_DOC,
                    "to_key": primary["doc_key"],
                    "to_title": primary.get("title") or "",
                    "evidence": f"文号相同：{norm}",
                    "confidence": 1.0,
                    "method": "rule_doc_no",
                }
            )
    return edges


def extract_clause_refs(text: str, *, limit: int = 50) -> list[dict[str, Any]]:
    """抽显式条款引用：《X》第 N 条。

    只记录「谁引用了哪个法的第几条」，**不做对齐**。
    真正把「公告某条」对到「税法某条」需要人工确认（开发文档 §9.3），
    这里先把锚点攒出来。
    """
    if not text:
        return []

    found: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()

    for match in RE_CLAUSE_REF.finditer(text):
        law = collapse(match.group("law"))
        article = chinese_to_int(match.group("no"))
        if not law or article is None:
            continue
        if law in ("本条例", "本办法", "本规定", "本法", "本细则"):
            continue  # 自引用，不算跨文档关系
        key = (law, article)
        if key in seen:
            continue
        seen.add(key)

        start = max(0, match.start() - 40)
        evidence = collapse(text[start : match.end() + 20])
        found.append(
            {
                "law": law,
                "article_no": article,
                "evidence": evidence[:160],
            }
        )
        if len(found) >= limit:
            break

    return found
