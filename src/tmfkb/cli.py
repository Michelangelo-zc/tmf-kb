"""命令行入口。

目前只有一个子命令 doctor。结构按“将来会有一堆子命令”来搭：
每个子命令对应一个函数 `cmd_xxx(args) -> int`，返回退出码，
argparse 只负责解析，不掺业务逻辑。
"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .crawl import crawl_source
from .doctor import run_doctor
from .analyze import analyze_all
from .index import index_all, index_source
from .render.markdown import render_source
from .stats import run_stats
from .verify import run_verify
from .errors import TmfkbError
from .logging_setup import setup_logging

_DESCRIPTION = """\
TMF 政策法规知识库：抓取 → 解析 → 规则抽取 → 结构化 Markdown + SQLite 索引
"""

_EPILOG = """\
示例：
  tmfkb doctor                        检查环境、配置与依赖（不发网络请求）
  tmfkb doctor --network              额外探测三个数据源是否可达
  tmfkb crawl --source safe --limit 5 抓外汇局首页 5 条，落到 data/raw 与 data/records
  tmfkb crawl --source safe --offline 不联网，只用已下载的原始页面重新解析
  tmfkb render --source safe          把记录渲染成 data/md/ 下的 Markdown
  tmfkb index --source safe           建库并建立 FTS5 全文索引
  tmfkb search 资金池                  检索（中文分词 + bm25 排序）
  tmfkb verify                        核对 Markdown / 索引库 / 目录是否与记录一致
  tmfkb stats                         语料规模、字段覆盖、关系密度
  tmfkb analyze                       规则抽取：关键词/摘要/依据/关系/质量分
  tmfkb update                        一条命令跑完增量更新全流程
"""


def _common_options() -> argparse.ArgumentParser:
    """各子命令共用的选项。用 parent parser 挂进去，避免重复定义。"""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config-dir",
        metavar="DIR",
        default=None,
        help="配置目录，默认 <项目根>/config，也可用环境变量 TMFKB_CONFIG_DIR",
    )
    return common


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tmfkb",
        description=_DESCRIPTION,
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"tmfkb {__version__}")
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="输出调试日志到 stderr"
    )

    subparsers = parser.add_subparsers(dest="command", metavar="<命令>")
    subparsers.required = True

    common = _common_options()
    doctor = subparsers.add_parser(
        "doctor",
        parents=[common],
        help="检查环境、配置与数据源可达性",
        description="逐项检查运行环境，输出 OK / WARN / FAIL 与修复建议。",
    )
    doctor.add_argument(
        "--network",
        action="store_true",
        help="额外探测各数据源（会真的发 HTTP 请求，受 0.5 QPS 限速）",
    )
    doctor.set_defaults(handler=_cmd_doctor)

    crawl = subparsers.add_parser(
        "crawl",
        parents=[common],
        help="抓取一个数据源并解析成结构化记录",
        description=(
            "按数据源抓取列表页与详情页：原始 HTML 存到 data/raw/，"
            "解析结果合并写入 data/records/<source>.jsonl。"
        ),
    )
    crawl.add_argument(
        "--source",
        required=True,
        metavar="KEY",
        help="数据源 key，见 config/sources.yaml（例如 safe）",
    )
    crawl.add_argument(
        "--pages", type=int, default=1, metavar="N", help="抓多少页列表，默认 1"
    )
    crawl.add_argument(
        "--limit", type=int, default=None, metavar="N", help="最多抓多少条，默认不限"
    )
    crawl.add_argument(
        "--refresh",
        action="store_true",
        help="忽略本地缓存，强制重新下载（默认命中缓存就直接复用）",
    )
    crawl.add_argument(
        "--offline",
        action="store_true",
        help="完全不联网，只处理已下载的原始页面",
    )
    crawl.add_argument(
        "--incremental",
        action="store_true",
        help="只抓水位线之后的更新，遇到连续旧条目自动停止",
    )
    crawl.set_defaults(handler=_cmd_crawl)

    render = subparsers.add_parser(
        "render",
        parents=[common],
        help="把结构化记录渲染成 Markdown 交付物",
        description=(
            "读取 data/records/<source>.jsonl，重新解析原始页面，"
            "生成 data/md/<年>/*.md 与 data/md/_catalog/documents.csv。"
        ),
    )
    render.add_argument(
        "--source", required=True, metavar="KEY", help="数据源 key（例如 safe）"
    )
    render.add_argument(
        "--limit", type=int, default=None, metavar="N", help="最多渲染多少条，默认全部"
    )
    render.set_defaults(handler=_cmd_render)

    index = subparsers.add_parser(
        "index",
        parents=[common],
        help="建库并把记录导入 SQLite 全文索引",
        description=(
            "读取 data/records/<source>.jsonl 与原始页面，写入 data/tmfkb.sqlite3。"
            "正文经 jieba 分词后进 FTS5（FTS5 没有中文分词器）。"
        ),
    )
    index.add_argument(
        "--source",
        metavar="KEY",
        default=None,
        help="数据源 key；不写则索引所有已有记录的数据源",
    )
    index.add_argument(
        "--rebuild",
        action="store_true",
        help="先删表再建（结构变更或想彻底重来时用）",
    )
    index.set_defaults(handler=_cmd_index)

    analyze = subparsers.add_parser(
        "analyze",
        parents=[common],
        help="规则抽取与关系构建（离线，可反复重跑）",
        description=(
            "从原始页面重新抽取关键词、摘要、文种、生效日期、依据、"
            "废止/修改，构建文档关系并计算质量分。不改动原始页面。"
        ),
    )
    analyze.add_argument(
        "--source",
        metavar="KEY",
        default=None,
        help="只分析某个数据源；不写则分析全部",
    )
    analyze.set_defaults(handler=_cmd_analyze)

    update = subparsers.add_parser(
        "update",
        parents=[common],
        help="增量更新全流程：抓取 → 分析 → 渲染 → 索引",
        description=(
            "给日常自更新用的一个命令：增量抓取新文件，重算规则与关系，"
            "重新生成 Markdown，最后重建索引。"
        ),
    )
    update.add_argument(
        "--source", metavar="KEY", default=None, help="只更新某个数据源，默认全部"
    )
    update.add_argument(
        "--pages", type=int, default=2, metavar="N", help="每个源最多翻几页，默认 2"
    )
    update.add_argument(
        "--limit", type=int, default=None, metavar="N", help="每个源最多处理多少条"
    )
    update.set_defaults(handler=_cmd_update)

    search = subparsers.add_parser(
        "search",
        parents=[common],
        help="全文检索",
        description="中文分词查询，按 bm25 排序，标题命中权重更高。",
    )
    # nargs="+" 让 `tmfkb search 跨境 保税` 这种不带引号的写法也能用
    search.add_argument("query", metavar="关键词", nargs="+", help="检索词，多个词用空格分隔")
    search.add_argument("--limit", type=int, default=10, metavar="N", help="返回条数，默认 10")
    search.add_argument("--source", metavar="KEY", default=None, help="只搜某个数据源")
    search.add_argument("--json", action="store_true", help="输出 JSON（给脚本用）")
    search.add_argument("--score", action="store_true", help="显示相关度分数")
    search.set_defaults(handler=_cmd_search)

    verify = subparsers.add_parser(
        "verify",
        parents=[common],
        help="核对记录 / Markdown / 索引库 / 目录是否一致",
        description="只读核对：front matter 能否解析、字段是否与记录一致、库与目录是否齐全。",
    )
    verify.add_argument("--source", metavar="KEY", default=None, help="只核对某个数据源")
    verify.set_defaults(handler=_cmd_verify)

    stats = subparsers.add_parser(
        "stats",
        parents=[common],
        help="语料体检：规模、字段覆盖、质量分布、关系密度",
        description="从索引库读统计，不做任何抓取。",
    )
    stats.set_defaults(handler=_cmd_stats)

    return parser


def _cmd_doctor(args: argparse.Namespace) -> int:
    return run_doctor(network=args.network, config_dir=args.config_dir)


def _cmd_crawl(args: argparse.Namespace) -> int:
    from .config import load_app_config

    if args.pages < 1:
        print("错误：--pages 至少为 1", file=sys.stderr)
        return 2
    if args.limit is not None and args.limit < 1:
        print("错误：--limit 至少为 1", file=sys.stderr)
        return 2

    config = load_app_config(config_dir=args.config_dir)
    stats = crawl_source(
        config,
        args.source,
        pages=args.pages,
        limit=args.limit,
        refresh=args.refresh,
        offline=args.offline,
        incremental=args.incremental,
    )
    # 有条目失败时用 1 表示「跑完了但有错」，方便脚本判断
    return 1 if stats.failed else 0


def _cmd_update(args: argparse.Namespace) -> int:
    from .analyze import analyze_all
    from .config import load_app_config
    from .crawl import crawl_source
    from .index import index_all
    from .render.markdown import render_source

    config = load_app_config(config_dir=args.config_dir)
    sources = [args.source] if args.source else list(config.sources)
    keys = [src.key for src in sources if src.enabled]

    failed = 0
    for key in keys:
        print(f"\n── 抓取 {key} ─────────────────────────────────", flush=True)
        stats = crawl_source(
            config,
            key,
            pages=args.pages,
            limit=args.limit,
            incremental=True,
        )
        failed += stats.failed

    print("\n── 规则抽取与关系 ─────────────────────────────", flush=True)
    analyzed = analyze_all(config, sources=keys)
    failed += analyzed.failed

    print("\n── 渲染 Markdown ──────────────────────────────", flush=True)
    for key in keys:
        render_source(config, key)

    print("\n── 重建索引 ───────────────────────────────────", flush=True)
    results = index_all(config)
    failed += sum(item.failed for item in results)

    print(f"\n增量更新完成，失败 {failed} 项。")
    return 1 if failed else 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    sources = [args.source] if args.source else None
    stats = analyze_all(config, sources=sources)
    return 1 if stats.failed else 0


def _cmd_index(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    if args.source:
        stats = index_source(config, args.source, rebuild=args.rebuild)
        failed = stats.failed
    else:
        results = index_all(config, rebuild=args.rebuild)
        failed = sum(item.failed for item in results)
    return 1 if failed else 0


def _cmd_verify(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    return run_verify(config, source=args.source)


def _cmd_stats(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    return run_stats(config)


def _cmd_search(args: argparse.Namespace) -> int:
    from .config import load_app_config
    from .db import connect, ensure_schema
    from .search import format_result, search, to_json

    if args.limit < 1:
        print("错误：--limit 至少为 1", file=sys.stderr)
        return 2

    config = load_app_config(config_dir=args.config_dir)
    if not config.paths.db_path.is_file():
        print(
            f"错误：索引库还不存在（{config.paths.db_path}）。"
            "先跑：tmfkb index --source <key>",
            file=sys.stderr,
        )
        return 2

    conn = connect(config.paths.db_path)
    try:
        ensure_schema(conn)
        query = " ".join(args.query)
        result = search(conn, query, limit=args.limit, source=args.source)
    finally:
        conn.close()

    if args.json:
        print(to_json(result))
    else:
        format_result(result, sys.stdout, show_score=args.score)
    return 0


def _cmd_render(args: argparse.Namespace) -> int:
    from .config import load_app_config

    if args.limit is not None and args.limit < 1:
        print("错误：--limit 至少为 1", file=sys.stderr)
        return 2

    config = load_app_config(config_dir=args.config_dir)
    stats = render_source(config, args.source, limit=args.limit)
    return 1 if stats.failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(verbose=getattr(args, "verbose", False))

    handler = getattr(args, "handler", None)
    if handler is None:  # 理论上 argparse 已拦住
        parser.print_help()
        return 2

    try:
        return handler(args)
    except TmfkbError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已中断。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
