"""抽取层：把 HTML 里的东西变成字段。

第 2 步先用到的只有 text（文本清洗）和 rules（文号归一化）。
开发文档 §8 的规则库（引用、依据、废止、生效日期……）在第 3 步加进来。
"""

from .rules import normalize_doc_no, split_doc_no
from .text import clean_label, clean_text, collapse, paragraphs

__all__ = [
    "clean_label",
    "clean_text",
    "collapse",
    "normalize_doc_no",
    "paragraphs",
    "split_doc_no",
]
