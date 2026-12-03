"""环境自检：`tmfkb doctor`。

自检的价值在于“在你写第一行业务代码之前，就把环境问题暴露干净”：
Python 版本不对、依赖没装、配置写错、目录没权限、记录文件坏了、
站点访问不了 —— 这几类问题里任何一个留到抓取阶段才炸，排查成本都会翻好几倍。

状态只有四种：
  OK    通过
  WARN  能用，但要注意（例如站点返回 403，可能是 WAF）
  FAIL  必须修，否则后面一定出错
  SKIP  本次没执行（例如没加 --network）

退出码：0 = 没有 FAIL；1 = 有 FAIL；2 = 配置本身加载不了。
"""

from __future__ import annotations

import platform
import shutil
import sqlite3
import sys
import time
from dataclasses import dataclass
from typing import TextIO
from urllib.parse import urlparse

from . import __version__
from .config import AppConfig, load_app_config
from .errors import TmfkbError
from .net import build_session, probe
from .paths import find_project_root

OK = "OK"
WARN = "WARN"
FAIL = "FAIL"
SKIP = "SKIP"


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str
    hint: str = ""


# ── 单项检查 ─────────────────────────────────────────────────


def check_runtime() -> Check:
    impl = platform.python_implementation()
    version = platform.python_version()
    system = platform.system()
    machine = platform.machine()
    detail = f"Python {version}（{impl}）· {system}/{machine}"
    if sys.version_info < (3, 9):
        return Check(
            "runtime",
            FAIL,
            detail,
            hint="本项目要求 Python ≥ 3.9，建议 3.11 或 3.12",
        )
    return Check("runtime", OK, detail)


def check_dependencies() -> Check:
    """四个运行时依赖缺一个都跑不起来，所以逐个报告版本。"""
    versions: list[str] = []
    missing: list[str] = []

    try:
        import yaml

        versions.append(f"PyYAML {yaml.__version__}")
    except ImportError:
        missing.append("PyYAML")

    try:
        import requests

        versions.append(f"requests {requests.__version__}")
    except ImportError:
        missing.append("requests")

    try:
        import bs4

        versions.append(f"bs4 {bs4.__version__}")
    except ImportError:
        missing.append("beautifulsoup4")

    try:
        import lxml

        versions.append(f"lxml {lxml.__version__}")
    except ImportError:
        missing.append("lxml")

    if missing:
        return Check(
            "deps",
            FAIL,
            f"依赖缺失：{', '.join(missing)}",
            hint="pip install -r requirements.txt（PyYAML requests beautifulsoup4 lxml）",
        )
    return Check("deps", OK, " · ".join(versions))


def check_sqlite() -> Check:
    """SQLite 版本。账本只用普通表，不需要 FTS5（本期不做分词检索）。"""
    version = sqlite3.sqlite_version
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE probe(x)")
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return Check(
            "sqlite",
            FAIL,
            f"SQLite {version} 不可用：{exc}",
            hint="换用官方发行版的 Python",
        )
    return Check("sqlite", OK, f"SQLite {version}")


def check_config(config: AppConfig) -> Check:
    enabled = len(config.enabled_sources())
    total = len(config.sources)
    alias_part = (
        f"aliases.yaml {len(config.aliases.map)} 条简称"
        if config.aliases.map
        else "未配 aliases.yaml（用内置忽略词）"
    )
    detail = (
        f"app.yaml + sources.yaml 校验通过"
        f"（{total} 个源，启用 {enabled} 个，{alias_part}）"
    )
    if config.http.proxy:
        detail += f" · 代理 {config.http.proxy}"
    return Check("config", OK, detail)


def check_paths(config: AppConfig) -> Check:
    """确保目录存在并真的可写 —— 只判断 exists() 是不够的。"""
    paths = config.paths
    try:
        created = paths.ensure()
        probe_file = paths.data_dir / ".doctor-probe"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
    except OSError as exc:
        return Check(
            "paths",
            FAIL,
            f"数据目录不可写：{paths.data_dir}（{exc}）",
            hint="检查目录权限，或改 app.yaml 的 paths.data_dir / 设 TMFKB_DATA_DIR",
        )

    detail = f"数据目录可写：{paths.data_dir} · 交付目录：{paths.kb_dir}"
    if created:
        names = "、".join(p.name for p in created)
        detail += f"（本次新建：{names}）"
    return Check("paths", OK, detail)


def check_records(config: AppConfig) -> Check:
    """记录文件必须能逐行解析 —— 一条坏行会让 render/index 整体失败。

    这里检查的是「文件本身能不能被读回来」，不是数据质量。真实踩过的坑：
    正文含 U+2029 时用 str.splitlines() 读会把一条记录劈成两行，
    14MB 的 fgk.jsonl 里有 3 条就足以让全量渲染直接报错。
    """
    from .store import RecordStore

    found: list[str] = []
    total = 0
    for src in config.enabled_sources():
        path = config.paths.records_dir / f"{src.key}.jsonl"
        if not path.is_file():
            continue
        try:
            records = RecordStore(path).load()
        except TmfkbError as exc:
            return Check(
                "records",
                FAIL,
                f"{src.key} 记录文件读不出来（{exc}）",
                hint=f"重跑 crawl --source {src.key} 重新生成，或手工修掉那一行",
            )
        found.append(f"{src.key} {len(records)}")
        total += len(records)

    if not found:
        return Check(
            "records",
            SKIP,
            "还没有抓取记录（先跑 crawl）",
        )
    return Check(
        "records",
        OK,
        "记录文件可解析：" + " · ".join(found) + f" · 合计 {total}",
    )


def check_kb(config: AppConfig) -> Check:
    """交付目录是否已经有内容（第一次跑时为空是正常的）。"""
    root = config.paths.kb_dir
    if not root.is_dir():
        return Check(
            "knowledge-base",
            WARN,
            f"{root} 还不存在（第一次跑 update 后生成）",
        )
    files = sum(1 for _ in root.rglob("*.md"))
    if files == 0:
        return Check("knowledge-base", WARN, "交付目录是空的（先跑 tmfkb render）")
    size = sum(path.stat().st_size for path in root.rglob("*.md"))
    return Check(
        "knowledge-base",
        OK,
        f"{files} 个 md · {size / 1024 / 1024:.1f} MB · {root}",
    )


def check_attachments(config: AppConfig) -> Check:
    """附件提取依赖与 .doc 转换器。

    附件是可选能力：缺了不会让抓取失败，但要让人知道「现在读不了附件」。
    """
    modules = (
        ("pdfplumber", "PDF 表格"),
        ("pypdf", "PDF 文本兜底"),
        ("xlrd", "老 Excel"),
        ("openpyxl", "xlsx"),
        ("docx", "docx"),
    )
    missing = []
    for module, _label in modules:
        try:
            __import__(module)
        except ImportError:
            missing.append(module)

    converter = "none"
    if config.attachments.doc_converter != "none":
        if shutil.which("soffice") or shutil.which("libreoffice"):
            converter = "LibreOffice"
        elif shutil.which("textutil"):
            converter = "textutil"

    notes = [f"转换器 {converter}"]
    cache = config.paths.attachments_dir
    if cache.is_dir():
        files = sum(1 for _ in cache.rglob("*.json"))
        notes.append(f"已缓存 {files} 个附件")
    if missing:
        return Check(
            "attachments",
            WARN,
            f"依赖缺失：{', '.join(missing)}",
            hint="pip install -r requirements.txt；缺失时对应格式的附件会标成「未提取」",
        )
    if converter == "none":
        return Check(
            "attachments",
            WARN,
            "没有 .doc 转换器（LibreOffice / textutil 都没找到）",
            hint="装 LibreOffice，或把 config/app.yaml 的 doc_converter 设为 none",
        )
    return Check("attachments", OK, " · ".join(notes))


def check_network(config: AppConfig) -> list[Check]:
    """逐个探测启用的数据源。同域名的请求之间遵守 min_interval_seconds。"""
    http = config.http
    session = build_session(http)
    last_hit: dict[str, float] = {}
    checks: list[Check] = []

    for src in config.enabled_sources():
        host = (urlparse(src.probe_url).hostname or "").lower()
        previous = last_hit.get(host)
        if previous is not None:
            wait = http.min_interval_seconds - (time.monotonic() - previous)
            if wait > 0:
                time.sleep(wait)

        result = probe(src.probe_url, session, http)
        last_hit[host] = time.monotonic()

        name = f"net:{src.key}"
        if not result.ok:
            checks.append(
                Check(
                    name,
                    FAIL,
                    f"连不上 {src.probe_url} — {result.error}",
                    hint="检查出网策略/代理；确认该域名内网可达（开发文档 §14 有记录）",
                )
            )
            continue

        status = result.status or 0
        detail = f"HTTP {status} · {result.elapsed_ms} ms"
        if result.final_url and result.final_url.rstrip("/") != src.probe_url.rstrip("/"):
            detail += f" · 跳转到 {result.final_url}"

        if result.looks_like_waf:
            checks.append(
                Check(
                    name,
                    WARN,
                    detail + " · 返回体疑似 WAF 拦截页",
                    hint="降低频率、加 Referer 后重试；不要尝试绕过，记录到 §14 风险清单",
                )
            )
        elif status in (401, 403, 429):
            checks.append(
                Check(
                    name,
                    WARN,
                    detail,
                    hint="被鉴权/限速拦截。按 0.5 QPS 重试；若持续，记录到 §14",
                )
            )
        elif status >= 400:
            checks.append(
                Check(
                    name,
                    WARN,
                    detail,
                    hint=f"服务端返回 {status}，先确认地址是否还有效",
                )
            )
        else:
            checks.append(Check(name, OK, detail))

    return checks


# ── 渲染 ─────────────────────────────────────────────────────


def _print_header(out: TextIO, config_dir: str | None) -> None:
    print(f"tmfkb doctor  {__version__}", file=out)
    try:
        root = find_project_root()
        print(f"项目根  {root}", file=out)
    except TmfkbError:
        # 找不到根不算致命：可能用户就是想看这条错误
        print("项目根  （未找到，缺少 pyproject.toml）", file=out)
    if config_dir:
        print(f"配置目录  {config_dir}", file=out)
    print(file=out)


def _render(checks: list[Check], out: TextIO) -> None:
    width = max((len(c.name) for c in checks), default=0)
    for check in checks:
        print(f"  [{check.status:<4}] {check.name:<{width}}  {check.detail}", file=out)
        if check.hint:
            print(f"         {' ' * width}  → {check.hint}", file=out)


def _render_sources(config: AppConfig, out: TextIO) -> None:
    enabled = len(config.enabled_sources())
    print(file=out)
    print(f"数据源（{len(config.sources)} 个，启用 {enabled} 个）", file=out)
    key_width = max(len(s.key) for s in config.sources)
    adapter_width = max(len(s.adapter) for s in config.sources)
    for src in config.sources:
        mark = " " if src.enabled else "-"
        print(
            f"  {mark} {src.key:<{key_width}}  {src.adapter:<{adapter_width}}  {src.entry_url}",
            file=out,
        )
    disabled = [s.key for s in config.sources if not s.enabled]
    if disabled:
        print(f"    （- 表示停用：{', '.join(disabled)}）", file=out)


def _render_summary(checks: list[Check], out: TextIO) -> None:
    counts = {OK: 0, WARN: 0, FAIL: 0, SKIP: 0}
    for check in checks:
        counts[check.status] = counts.get(check.status, 0) + 1
    print(file=out)
    parts = [f"{counts[OK]} 项通过"]
    if counts[WARN]:
        parts.append(f"{counts[WARN]} 项警告")
    if counts[FAIL]:
        parts.append(f"{counts[FAIL]} 项失败")
    if counts[SKIP]:
        parts.append(f"{counts[SKIP]} 项跳过")
    print("结论：" + "，".join(parts), file=out)

    if counts[FAIL]:
        print("有 FAIL 项，先修好再继续后面的步骤。", file=out)
    elif counts[WARN]:
        print("可以用，但请看一眼上面的 WARN。", file=out)
    else:
        print("环境就绪。", file=out)


# ── 主流程 ───────────────────────────────────────────────────


def run_doctor(
    *,
    network: bool = False,
    config_dir: str | None = None,
    out: TextIO | None = None,
) -> int:
    stream = out or sys.stdout
    _print_header(stream, config_dir)

    checks: list[Check] = [check_runtime(), check_dependencies(), check_sqlite()]

    try:
        config = load_app_config(config_dir=config_dir)
    except TmfkbError as exc:
        checks.append(
            Check(
                "config",
                FAIL,
                "配置加载失败（详见下方）",
                hint="按错误提示改 config/app.yaml 或 config/sources.yaml",
            )
        )
        _render(checks, stream)
        print(file=stream)
        print("── 错误详情 ─────────────────────────────────────────", file=stream)
        for line in str(exc).splitlines():
            print(f"  {line}", file=stream)
        print(file=stream)
        _render_summary(checks, stream)
        return 2

    checks.append(check_config(config))
    checks.append(check_paths(config))
    checks.append(check_records(config))
    checks.append(check_kb(config))
    checks.append(check_attachments(config))

    if network:
        checks.extend(check_network(config))
    else:
        checks.append(
            Check(
                "network",
                SKIP,
                "未探测（加 --network 检查各数据源可达性）",
            )
        )

    _render(checks, stream)
    _render_sources(config, stream)
    _render_summary(checks, stream)

    return 1 if any(c.status == FAIL for c in checks) else 0
