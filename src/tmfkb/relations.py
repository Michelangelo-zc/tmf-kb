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
from typing import Any, Iterable, Mapping

from .extract.fields import BasisRef, ChangeRef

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

_STRIP = re.compile(r"[\s《》〈〉\"'“”‘’·,，.。、:：;；()（）]")


@dataclass(frozen=True)
class ResolutionIndex:
    """全库索引：靠它把「标题/文号」解析成 doc_key。"""

    by_doc_no: dict[str, str] = field(default_factory=dict)
    by_title: dict[str, str] = field(default_factory=dict)
    #: 简称（已归一化）→ 全称
    aliases: dict[str, str] = field(default_factory=dict)
    #: doc_key → 切出的条文数，用来校验「第 99 条」是不是抄错了
    article_counts: dict[str, int] = field(default_factory=dict)
    #: doc_key → 题名，回填给人看的字段
    titles: dict[str, str] = field(default_factory=dict)

    def title_of(self, doc_key: str) -> str:
        return self.titles.get(doc_key, "")

    def resolve(self, name: str | None) -> tuple[str | None, str]:
        """返回 (doc_key, 匹配方式)。匹配方式用于给不同的置信度。

        顺序有讲究，越靠前越可信：
          exact     正题名/文号完全一致
          alias     简称表命中（征管法 → 中华人民共和国税收征收管理法）
          prefix    去掉「中华人民共和国」前缀后一致
          contains  唯一包含匹配（低置信度）
        """
        if not name:
            return None, "none"
        key = normalize_name(name)
        if not key:
            return None, "none"

        exact = self.by_title.get(key) or self.by_doc_no.get(key)
        if exact:
            return exact, "exact"

        expanded = self.aliases.get(key)
        if expanded:
            target = normalize_name(expanded)
            hit = self.by_title.get(target) or self.by_doc_no.get(target)
            if hit:
                return hit, "alias"

        # 去「中华人民共和国」前缀再比一次。两个方向都要试：
        # 引用里写「税收征收管理法」，库里的题名是「中华人民共和国税收征收管理法」。
        stripped = key.removeprefix("中华人民共和国")
        for title_key, doc_key in self.by_title.items():
            if title_key.removeprefix("中华人民共和国") == stripped:
                return doc_key, "prefix"

        found = self._containment(key)
        if found:
            return found, "contains"
        return None, "none"

    def article_count(self, doc_key: str) -> int | None:
        """目标文档切出了多少条；None = 不清楚（没有切分结果）。"""
        return self.article_counts.get(doc_key)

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


def build_index(
    records: Iterable[dict[str, Any]],
    *,
    aliases: "Mapping[str, str] | None" = None,
) -> ResolutionIndex:
    """建全库解析索引。

    同名文档（同一部法在多个网站各挂一次）只保留第一条：解析只需要
    一个锚点，多选一没有意义；真要合并，另有 same_doc 边负责。
    """
    by_doc_no: dict[str, str] = {}
    by_title: dict[str, str] = {}
    titles: dict[str, str] = {}
    article_counts: dict[str, int] = {}
    for record in records:
        doc_key = record.get("doc_key")
        if not doc_key:
            continue
        titles[doc_key] = record.get("title") or ""
        if record.get("doc_no_norm"):
            by_doc_no.setdefault(normalize_name(record["doc_no_norm"]), doc_key)
        if record.get("title"):
            by_title.setdefault(normalize_name(record["title"]), doc_key)
        count = record.get("article_count")
        if isinstance(count, int):
            article_counts[doc_key] = count

    normalized_aliases: dict[str, str] = {}
    for short, full in (aliases or {}).items():
        short_key = normalize_name(short)
        if short_key:
            normalized_aliases[short_key] = full

    return ResolutionIndex(
        by_doc_no=by_doc_no,
        by_title=by_title,
        aliases=normalized_aliases,
        article_counts=article_counts,
        titles=titles,
    )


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
        methods = {
            "exact": "rule",
            "alias": "rule_alias",
            "prefix": "rule_prefix",
            "contains": "rule_title_contains",
        }
        relations.append(
            {
                "type": rel_type,
                "to_key": target_key,
                "to_title": target_title,
                "evidence": evidence[:200],
                "confidence": confidence,
                "method": methods.get(how, "rule"),
            }
        )

    # 1) 制定依据 → implements
    for ref in basis:
        add(IMPLEMENTS, index.resolve(ref.title), ref.title, ref.evidence)

    # 2) 废止 / 修改
    for change in changes:
        if not _explicit_change(change.title, change.evidence):
            continue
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


def _explicit_change(title: str, evidence: str) -> bool:
    """正文里的废止/修改句，只有「《标题》」明确出现才算数。

    合规语料里大量句子带「废止」但不是「这份文件废止那份文件」：

      · 除《企业所得税法》……以外，其他优惠政策一律废止（被废止的是别的）
      · 本办法施行后，《某通知》（文号）同时废止（列的是别人）
      · 以前执行的有关规定停止执行（没有文件名）

    以前这些句子会被抽成 repeals 边，给《企业所得税法》《海关法》挂上
    「2012 年废止」这种日期。规则收紧后，宁可少一条边，也不给大法挂错日期。
    """
    compact_title = re.sub(r"\s+", "", title or "")
    compact_evidence = re.sub(r"\s+", "", evidence or "")
    if len(compact_title) < 4:
        return False
    needle = f"《{compact_title}》"
    position = compact_evidence.find(needle)
    if position < 0:
        return False
    before = compact_evidence[max(0, position - 16) : position]
    after = compact_evidence[position + len(needle) : position + len(needle) + 24]
    if "除" in before and ("以外" in after or "除外" in after):
        return False
    if "尚未" in after and "废止" in after:
        return False
    if "拟" in before or "建议" in before:
        return False
    return True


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
