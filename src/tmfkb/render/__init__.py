"""渲染层：把结构化记录变成交付物。

目前只有 Markdown。以后如果要出 Word/PDF/HTML，也放这一层，
上层（抓取、解析、规则）不需要知道交付物是什么格式。
"""

from .markdown import build_filename, relative_md_path, render_all, render_markdown

__all__ = ["build_filename", "relative_md_path", "render_all", "render_markdown"]
