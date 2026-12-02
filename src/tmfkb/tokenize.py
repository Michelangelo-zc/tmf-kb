"""中文分词。

SQLite 的 FTS5 只自带 unicode61 / porter / trigram 这几类分词器，
**没有中文分词**：一整串汉字会被当成一个 token，搜「资金池」永远搜不到
「跨境资金集中运营业务（以下简称资金池业务）」。

所以入库前先用 jieba 切词，把正文变成「跨国公司 本外币 跨境 资金 集中 …」
这种以空格分隔的串，FTS5 的 unicode61 就能按词建索引了。

查询时同样要切词：查询「资金池」切成「资金 池」，和索引里的切法一致，
才可能命中。
"""

from __future__ import annotations

import logging
import re

import jieba

# jieba 首次加载会往 stderr 打一段「Building prefix dict…」，污染命令输出
jieba.setLogLevel(logging.ERROR)

# 标点、空白、控制字符：切出来也没有检索价值
_ONLY_PUNCT = re.compile(r"^[\s\W_]+$", re.UNICODE)

# 查询里的功能词：它们几乎出现在每篇文档里，带着只会拉低准确率。
# 例：把「完全不存在的词」拆成 完全/不/存在/词，其中「不」「存在」
# 会把大量无关文档拉进结果。
_STOPWORDS = frozenset(
    {
        "的", "了", "和", "与", "及", "或", "在", "是", "对", "为", "等",
        "中", "上", "下", "不", "有", "无", "并", "而", "就", "都", "也",
        "很", "到", "从", "被", "把", "让", "给", "由", "于", "之", "其",
        "该", "此", "这", "那", "些", "各", "每", "个", "我们", "你们",
        "他们", "以及", "关于", "对于", "根据", "按照",
    }
)


def segment(text: str | None) -> list[str]:
    """切成词，去掉标点和空白。保留数字（年份、文号里的数字有意义）。"""
    if not text:
        return []
    tokens: list[str] = []
    for token in jieba.cut(text):
        token = token.strip()
        if not token or _ONLY_PUNCT.match(token):
            continue
        tokens.append(token)
    return tokens


def segment_joined(text: str | None) -> str:
    """切成以空格分隔的串，直接喂给 FTS5。"""
    return " ".join(segment(text))


def query_tokens(query: str | None) -> list[str]:
    """把用户输入切成检索词。

    比正文分词更严格一点：去掉只由单字停用词构成的碎片，
    否则查询「跨境电商的政策」会带上「的」，既无意义又拉低召回。
    """
    tokens = [token for token in segment(query) if token not in _STOPWORDS]
    # 去重但保持顺序
    seen: set[str] = set()
    unique: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            unique.append(token)
    return unique
