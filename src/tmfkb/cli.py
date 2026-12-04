"""命令行入口。

每个子命令对应一个 `cmd_xxx(args) -> int`，返回退出码；
argparse 只负责解析，不掺业务逻辑。
"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .analyze import analyze_all
from .attachments import fetch_attachments
from .catalog import build_catalog
from .crawl import crawl_details, crawl_source
from .doctor import run_doctor
from .errors import TmfkbError
from .index import index_all, index_source
from .logging_setup import setup_logging
from .render.markdown import render_all
from .stats import run_stats
from .update import run_update
from .verify import run_verify

_DESCRIPTION = """\
TMF 政策法规知识库：抓取 → 条文切分 → 双向索引 → 结构化 Markdown + SQLite 账本
"""

_EPILOG = """\
示例：
  tmfkb doctor                       检查环境、配置与依赖（不发网络请求）
  tmfkb doctor --network             额外探测两个数据源是否可达
  tmfkb crawl --source safe --limit 5 抓外汇局首页 5 条
  tmfkb crawl --source fgk --details 只补总局详情页（正文 + 官方效力状态）
  tmfkb attachments --set p0         下载附件正文（废止/失效/目录/清单类）
  tmfkb analyze                      条文切分、引用解析、状态推导（离线）
  tmfkb render                       重新生成 knowledge-base/ 下的 Markdown
  tmfkb index --rebuild              重建 SQLite 账本
  tmfkb update                       每周增量更新（抓取→分析→渲染→索引）
  tmfkb update --dry-run             预演：只报告会变什么，不写文件
  tmfkb verify                       核对记录 / Markdown / 账本 / 索引是否一致
  tmfkb stats                        语料体检：规模、状态分布、引用解析率
"""


def _common_options() -> argparse.ArgumentParser:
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
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志到 stderr")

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
        help="抓取列表（以及需要时的详情页）",
        description=(
            "原始页面存到 data/raw/，解析结果合并写入 data/records/<source>.jsonl。"
            "加 --details 只补详情页，用于首次 4928 篇的断点续抓。"
        ),
    )
    crawl.add_argument("--source", required=True, metavar="KEY", help="数据源 key（fgk / safe）")
    crawl.add_argument("--pages", type=int, default=1, metavar="N", help="抓多少页列表，默认 1")
    crawl.add_argument("--limit", type=int, default=None, metavar="N", help="最多抓多少条")
    crawl.add_argument("--refresh", action="store_true", help="忽略本地缓存，强制重新下载")
    crawl.add_argument("--offline", action="store_true", help="完全不联网，只用已下载页面")
    crawl.add_argument("--incremental", action="store_true", help="只抓水位线之后的更新")
    crawl.add_argument(
        "--details",
        action="store_true",
        help="只补详情页：扫描已有记录，缺 detail_path 的补抓一遍（可断点续抓）",
    )
    crawl.set_defaults(handler=_cmd_crawl)

    attachments = subparsers.add_parser(
        "attachments",
        parents=[common],
        help="下载并解析正文附件（PDF/Word/Excel → 可检索的文本）",
        description=(
            "把正文里的附件链接下载到 data/attachments/，提取文本与表格，"
            "并解析其中的废止清单。原件与解析结果都缓存，重跑不会重复下载。"
        ),
    )
    attachments.add_argument("--source", metavar="KEY", default=None, help="只处理某个数据源")
    attachments.add_argument(
        "--set",
        dest="scope",
        choices=("p0", "p1", "p2", "p3", "all"),
        default="p0",
        help=(
            "p0 废止/失效/目录/清单（默认）；p1 申报表/税率表/计算公式；"
            "p2 指引/规程/办法等全文；p3 压缩包/wps 只存原件；all 全部"
        ),
    )
    attachments.add_argument("--limit", type=int, default=None, metavar="N", help="最多处理多少篇文档")
    attachments.add_argument("--refresh", action="store_true", help="忽略缓存，重新下载并解析")
    attachments.set_defaults(handler=_cmd_attachments)

    analyze = subparsers.add_parser(
        "analyze",
        parents=[common],
        help="条文切分、引用解析、状态推导（离线，可反复重跑）",
        description="读 data/records 与原始页面，产出条文、双向引用、效力状态与质量分。",
    )
    analyze.add_argument("--source", metavar="KEY", default=None, help="只分析某个数据源")
    analyze.set_defaults(handler=_cmd_analyze)

    render = subparsers.add_parser(
        "render",
        parents=[common],
        help="渲染 Markdown 知识库",
        description="读记录，生成 knowledge-base/<站点>/<层级>/*.md。内容未变的文件不重写。",
    )
    render.add_argument("--source", metavar="KEY", default=None, help="只渲染某个数据源")
    render.set_defaults(handler=_cmd_render)

    catalog = subparsers.add_parser(
        "catalog",
        parents=[common],
        help="重建 knowledge-base/索引/ 下的导航文件",
        description="生成全部文件、按税种、按状态、条文引用等索引。",
    )
    catalog.set_defaults(handler=_cmd_catalog)

    index = subparsers.add_parser(
        "index",
        parents=[common],
        help="把记录投影进 SQLite 账本",
        description="写入 data/tmfkb.sqlite3：增量判断、关系图、审计流水都靠它。",
    )
    index.add_argument("--source", metavar="KEY", default=None, help="只索引某个数据源")
    index.add_argument("--rebuild", action="store_true", help="先删表再建（结构变更时用）")
    index.set_defaults(handler=_cmd_index)

    update = subparsers.add_parser(
        "update",
        parents=[common],
        help="增量更新全流程：抓取 → 分析 → 渲染 → 索引",
        description="每周跑一次。默认只抓新文件并刷新近 180 天的详情页。",
    )
    update.add_argument("--source", metavar="KEY", default=None, help="只更新某个数据源")
    update.add_argument(
        "--pages", type=int, default=None, metavar="N", help="只扫前 N 页列表（调试/快速预演用）"
    )
    update.add_argument("--full", action="store_true", help="全量刷新：所有详情页都重抓（约 3 小时）")
    update.add_argument(
        "--dry-run",
        action="store_true",
        help="预演：不写 Markdown/索引，但仍会抓取并更新本地缓存与状态",
    )
    update.set_defaults(handler=_cmd_update)

    verify = subparsers.add_parser(
        "verify",
        parents=[common],
        help="核对记录 / Markdown / 账本 / 索引是否一致",
        description="只读核对：front matter 字段、条文锚点、双向引用对称性、集合一致性。",
    )
    verify.add_argument("--source", metavar="KEY", default=None, help="只核对某个数据源")
    verify.set_defaults(handler=_cmd_verify)

    stats = subparsers.add_parser(
        "stats",
        parents=[common],
        help="语料体检：规模、状态分布、条文与引用解析率",
        description="从记录与账本读统计，不做任何抓取。",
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
    if args.details:
        stats = crawl_details(
            config,
            args.source,
            limit=args.limit,
            refresh=args.refresh,
            offline=args.offline,
        )
        return 1 if stats.failed else 0

    stats = crawl_source(
        config,
        args.source,
        pages=args.pages,
        limit=args.limit,
        refresh=args.refresh,
        offline=args.offline,
        incremental=args.incremental,
    )
    return 1 if stats.failed else 0


def _cmd_attachments(args: argparse.Namespace) -> int:
    from .config import load_app_config

    if args.limit is not None and args.limit < 1:
        print("错误：--limit 至少为 1", file=sys.stderr)
        return 2

    config = load_app_config(config_dir=args.config_dir)
    stats = fetch_attachments(
        config,
        sources=[args.source] if args.source else None,
        mode=args.scope,
        limit=args.limit,
        refresh=args.refresh,
    )
    return 1 if stats.failed else 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    sources = [args.source] if args.source else None
    stats = analyze_all(config, sources=sources)
    return 1 if stats.failed else 0


def _cmd_render(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    sources = [args.source] if args.source else None
    stats = render_all(config, sources=sources)
    build_catalog(config)
    return 1 if stats.failed else 0


def _cmd_catalog(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    build_catalog(config)
    return 0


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


def _cmd_update(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    stats = run_update(
        config,
        sources=[args.source] if args.source else None,
        full=args.full,
        dry_run=args.dry_run,
        pages=args.pages,
    )
    return 1 if stats.failed else 0


def _cmd_verify(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    return run_verify(config, source=args.source)


def _cmd_stats(args: argparse.Namespace) -> int:
    from .config import load_app_config

    config = load_app_config(config_dir=args.config_dir)
    return run_stats(config)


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
