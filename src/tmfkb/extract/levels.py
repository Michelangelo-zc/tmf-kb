"""效力层级：把站点自己的分类映射成统一枚举。

为什么要统一：总局的 `label` 有 8 个取值（法律、行政法规、国务院文件、
税务部门规章、税务规范性文件、财税文件、工作通知、其他文件），
外汇局则完全没有层级字段。知识库如果照抄站点口径，Agent 就没法
判断「这部条例和这份通知，哪个优先」。

所以落库时只留 7 个值，同时把「这个判断是官方给的还是我们推的」
记在 level_basis 里 —— 推出来的结论必须能被追溯，不能冒充官方口径。
"""

from __future__ import annotations

LEVEL_LAW = "法律"
LEVEL_REGULATION = "行政法规"
LEVEL_STATE_COUNCIL = "国务院文件"
LEVEL_DEPARTMENT_RULE = "部门规章"
LEVEL_NORMATIVE = "规范性文件"
LEVEL_WORK_NOTICE = "工作通知"
LEVEL_ACCOUNTING = "会计资料"
LEVEL_OTHER = "其他"

#: 目录顺序 = 效力从高到低。生成目录和索引页都按这个顺序排。
LEVEL_ORDER = (
    LEVEL_LAW,
    LEVEL_REGULATION,
    LEVEL_STATE_COUNCIL,
    LEVEL_DEPARTMENT_RULE,
    LEVEL_NORMATIVE,
    LEVEL_WORK_NOTICE,
    LEVEL_ACCOUNTING,
    LEVEL_OTHER,
)

OFFICIAL = "官方标注"
INFERRED = "规则推定"

#: 总局 label → 统一层级
FGK_LEVEL_MAP = {
    "法律": LEVEL_LAW,
    "行政法规": LEVEL_REGULATION,
    "国务院文件": LEVEL_STATE_COUNCIL,
    "税务部门规章": LEVEL_DEPARTMENT_RULE,
    "税务规范性文件": LEVEL_NORMATIVE,
    "财税文件": LEVEL_NORMATIVE,
    "工作通知": LEVEL_WORK_NOTICE,
    "其他文件": LEVEL_OTHER,
}

#: 以「法」结尾但不一定是法律：暂行办法、方法、做法 都要排除
LAW_TITLE_EXCEPTIONS = ("办法", "方法", "做法", "说法", "看法", "算法", "疗法")


def level_of(
    *,
    source_key: str,
    label: str | None = None,
    title: str = "",
    doc_no: str | None = None,
    doc_type: str | None = None,
) -> tuple[str, str]:
    """返回 (层级, 依据)。依据只有两种：官方标注 / 规则推定。"""
    if source_key == "myq":
        # 第三方整理的会计文库：不是法规，单独给一个层级，避免冒充部门规章
        return LEVEL_ACCOUNTING, INFERRED

    if source_key == "fgk" and label:
        mapped = FGK_LEVEL_MAP.get(label.strip())
        if mapped:
            return mapped, OFFICIAL

    # 外汇局：没有层级字段，只能按标题与文种推。
    # 判断顺序很重要：先看「条例」（行政法规），再看文号里的「令」（部门规章）。
    clean_title = (title or "").strip()
    if "条例" in clean_title:
        return LEVEL_REGULATION, INFERRED
    if doc_no and "令" in doc_no:
        return LEVEL_DEPARTMENT_RULE, INFERRED
    if (doc_type or "").strip() in ("办法", "规定", "实施细则"):
        return LEVEL_DEPARTMENT_RULE, INFERRED
    if clean_title.endswith(("法", "法典")) and not clean_title.endswith(LAW_TITLE_EXCEPTIONS):
        return LEVEL_LAW, INFERRED
    return LEVEL_NORMATIVE, INFERRED


def sort_key(level: str) -> int:
    try:
        return LEVEL_ORDER.index(level)
    except ValueError:
        return len(LEVEL_ORDER)
