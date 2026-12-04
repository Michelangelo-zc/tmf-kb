"""附件：下载、提取、废止清单解析与 Markdown 渲染。

对外只暴露四件事，其余都是内部实现：

    fetch_attachments   下载 + 解析（网络）
    load_extracted      读 sidecar 里的解析结果（离线）
    parse_catalog       附件内容 → 废止清单条目
    render_attachments  附件 → knowledge-base/附件/*.md
"""

from .catalog import (
    CatalogParse,
    MatchedEntry,
    RepealEntry,
    build_lookup,
    match_entries,
    match_stats,
    parse_catalog,
)
from .extract import Extracted, Table, extract_bytes, sniff
from .fetch import (
    AttachmentStore,
    FetchStats,
    fetch_attachments,
    is_p0,
    is_p1,
    is_p2,
    is_p3,
    load_extracted,
    select_documents,
)
from .render import ATTACHMENT_DIR, attachment_rel_path, render_attachment_md, render_attachments

__all__ = [
    "ATTACHMENT_DIR",
    "AttachmentStore",
    "CatalogParse",
    "Extracted",
    "FetchStats",
    "MatchedEntry",
    "RepealEntry",
    "Table",
    "attachment_rel_path",
    "build_lookup",
    "extract_bytes",
    "fetch_attachments",
    "is_p0",
    "is_p1",
    "is_p2",
    "is_p3",
    "load_extracted",
    "match_entries",
    "match_stats",
    "parse_catalog",
    "render_attachment_md",
    "render_attachments",
    "select_documents",
    "sniff",
]
