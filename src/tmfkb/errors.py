"""本项目所有“可以预期的错误”。

设计原则：配置写错、文件缺失、网络失败这类问题，一律抛这里的子类，
由 CLI 统一捕获、打印人话、给退出码；未预期的异常才让它带堆栈冒出来。
这样用户看到的是 “sources.yaml: sources[0].adapter 取值非法”，
而不是一屏 traceback。
"""

from __future__ import annotations


class TmfkbError(Exception):
    """本项目可预期错误的基类。"""


class ConfigError(TmfkbError):
    """配置文件缺失、YAML 语法错误、字段缺失或取值非法。"""
