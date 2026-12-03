"""配置加载与校验。

设计要点，三条：

1. **YAML 是唯一入口。** 代码里不写死任何 URL、目录、限速值。
2. **报错要能直接定位。** 每条错误都带 `文件: 字段路径`，例如
   `config/sources.yaml: sources[1].adapter: 取值非法 …`，而不是
   “KeyError: adapter”。
3. **宁可启动失败，不可运行出错。** 字段缺失、类型不对、URL 不是 https、
   限速被调低、fork 了重复的 key，全部在加载阶段拦下。

对应开发文档 §3（数据源）与 §14（风险），第 1 步只实现这三处源的定义校验。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

import yaml

from .errors import ConfigError
from .paths import Paths, find_project_root, resolve_config_dir, resolve_project_path

# ── 适配器白名单 ──────────────────────────────────────────────
# 新增一个源，必须先在适配器里实现同名抓取器，然后才能出现在这里。
KNOWN_ADAPTERS = ("fgk_json", "safe_html", "myq_sitemap")

# 每个适配器额外必填的“源级字段”
ADAPTER_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "fgk_json": ("api_url",),
    "safe_html": ("list_url",),
    "myq_sitemap": ("list_url",),
}

# 每个适配器额外必填的 params 键
ADAPTER_REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "fgk_json": ("siteCode", "column", "orderBy", "indexCode"),
    "safe_html": (),
    "myq_sitemap": ("section",),
}

SOURCE_ALLOWED_KEYS = frozenset(
    {
        "key",
        "name",
        "adapter",
        "enabled",
        "base_url",
        "probe_url",
        "list_url",
        "api_url",
        "params",
        "notes",
    }
)

# 源标识：小写字母开头，2~16 位，只允许小写字母/数字/下划线
SOURCE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,15}$")

# 礼貌抓取的硬下限：0.5 QPS 对应 2.0 秒
MIN_INTERVAL_FLOOR = 2.0

# 简称表文件名（和 sources.yaml 同目录）
ALIAS_FILE = "aliases.yaml"

# 抽引用时明显不是法规名的词，直接丢弃。这些词后面常跟「第 N 条」，
# 只靠正则会把「按照本办法第三条规定」错连到某一部《办法》上。
DEFAULT_IGNORE = (
    "办法",
    "规定",
    "细则",
    "规则",
    "实施条例",
    "本条",
    "本法",
    "本条例",
    "本办法",
    "本规定",
    "本细则",
    "有关规定",
    "上述规定",
)

_MISSING = object()


# ── 基础设施 ─────────────────────────────────────────────────


def load_yaml(path: Path, *, display: str) -> Any:
    """读 YAML。文件不存在、读取失败、语法错误都转成 ConfigError。"""
    if not path.is_file():
        raise ConfigError(f"缺少配置文件：{display}（完整路径 {path}）")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"无法读取 {display}：{exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{display} 不是 UTF-8 编码：{exc}") from exc
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        # yaml 的报错自带行号信息，原样附在后面
        raise ConfigError(f"{display} 不是合法 YAML：\n{exc}") from exc


def _type_name(value: Any) -> str:
    return {
        bool: "布尔值",
        int: "整数",
        float: "小数",
        str: "字符串",
        list: "列表",
        dict: "映射",
        type(None): "空值",
    }.get(type(value), type(value).__name__)


class _Node:
    """一个 YAML 映射节点 + 它在文件里的位置，用于生成精确报错。

    位置由「文件名 + 点分字段路径」组成，报错长这样：
        config/sources.yaml: sources[0].params.siteCode: 缺少必填项
    这样人拿到报错能直接定位到该改哪一行。
    """

    def __init__(self, data: Any, file_label: str, path: str = "") -> None:
        if not isinstance(data, dict):
            raise ConfigError(
                f"{self._loc(file_label, path)} 必须是一个映射（key: value），"
                f"实际是{_type_name(data)}"
            )
        self.data: dict[str, Any] = data
        self.file_label = file_label
        self.path = path

    @staticmethod
    def _loc(file_label: str, path: str) -> str:
        return f"{file_label}: {path}" if path else file_label

    @property
    def loc(self) -> str:
        return self._loc(self.file_label, self.path)

    def fail(self, message: str) -> None:
        raise ConfigError(f"{self.loc}: {message}")

    def fail_field(self, key: str, message: str) -> None:
        """报某个字段的问题：文件 + 完整字段路径 + 说明。"""
        raise ConfigError(f"{self.file_label}: {self.field(key)}: {message}")

    def child(self, key: str, *, required: bool = True) -> "_Node | None":
        raw = self.raw(key, required=required)
        if raw is _MISSING:
            return None
        child_path = f"{self.path}.{key}" if self.path else key
        return _Node(raw, self.file_label, child_path)

    def field(self, key: str) -> str:
        """字段的完整点分路径，用于拼报错。"""
        return f"{self.path}.{key}" if self.path else key

    def raw(self, key: str, *, required: bool = True) -> Any:
        if key not in self.data:
            if required:
                self.fail_field(key, "缺少必填项")
            return _MISSING
        return self.data[key]

    # ── 标量 ───────────────────────────────────────────────
    def string(
        self,
        key: str,
        *,
        required: bool = True,
        default: str | None = None,
        allow_empty: bool = False,
    ) -> str | None:
        value = self.raw(key, required=required)
        if value is _MISSING:
            return default
        if not isinstance(value, str):
            self.fail_field(key, f"应为字符串，实际是{_type_name(value)}（{value!r}）")
        if not allow_empty and not value.strip():
            self.fail_field(key, f"不能为空")
        return value

    def number(
        self,
        key: str,
        *,
        required: bool = True,
        default: float | None = None,
        minimum: float | None = None,
        maximum: float | None = None,
    ) -> float | None:
        value = self.raw(key, required=required)
        if value is _MISSING:
            return default
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            self.fail_field(key, f"应为数字，实际是{_type_name(value)}（{value!r}）")
        if minimum is not None and value < minimum:
            self.fail_field(key, f"不得小于 {minimum}，当前是 {value}")
        if maximum is not None and value > maximum:
            self.fail_field(key, f"不得超过 {maximum}，当前是 {value}")
        return float(value)

    def integer(
        self,
        key: str,
        *,
        required: bool = True,
        default: int | None = None,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> int | None:
        value = self.raw(key, required=required)
        if value is _MISSING:
            return default
        if isinstance(value, bool) or not isinstance(value, int):
            self.fail_field(key, f"应为整数，实际是{_type_name(value)}（{value!r}）")
        if minimum is not None and value < minimum:
            self.fail_field(key, f"不得小于 {minimum}，当前是 {value}")
        if maximum is not None and value > maximum:
            self.fail_field(key, f"不得超过 {maximum}，当前是 {value}")
        return value

    def boolean(
        self, key: str, *, required: bool = True, default: bool | None = None
    ) -> bool | None:
        value = self.raw(key, required=required)
        if value is _MISSING:
            return default
        if not isinstance(value, bool):
            self.fail_field(
                key,
                f"应为 true/false，实际是{_type_name(value)}（{value!r}）"
                "；注意 YAML 里 yes/no/on/off 不会被当布尔值",
            )
        return value

    def mapping(self, key: str, *, required: bool = True) -> dict[str, Any] | None:
        value = self.raw(key, required=required)
        if value is _MISSING:
            return None
        if value is None:
            return {}
        if not isinstance(value, dict):
            self.fail_field(key, f"应为映射，实际是{_type_name(value)}")
        return value

    def sequence(self, key: str, *, required: bool = True) -> list[Any] | None:
        value = self.raw(key, required=required)
        if value is _MISSING:
            return None
        if not isinstance(value, list):
            self.fail_field(key, f"应为列表，实际是{_type_name(value)}")
        return value


def _check_https_url(node: _Node, field_name: str, value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme != "https":
        node.fail_field(
            field_name,
            f"必须是 https 地址，当前是 {value!r}"
            "（明文 http 会被对端 302 或 WAF 拦，见开发文档 §14）"
        )
    if not parsed.netloc:
        node.fail_field(field_name, f"缺少主机名：{value!r}")
    return value


# ── 配置对象 ─────────────────────────────────────────────────


@dataclass(frozen=True)
class HttpConfig:
    """HTTP 行为参数。第 2 步的网络层直接读这个对象，不再回头翻 YAML。"""

    user_agent: str
    timeout_connect: float
    timeout_read: float
    min_interval_seconds: float
    max_retries: int
    backoff_base: float
    max_page_bytes: int
    # 为空表示不显式设代理，交给 requests 读 HTTPS_PROXY / HTTP_PROXY 环境变量
    proxy: str | None = None


@dataclass(frozen=True)
class SourceConfig:
    """一个数据源。

    三个 URL 各有分工，别混用：
      base_url   站点根，用来校验同源
      probe_url  自检时探活的地址（默认取 base_url）
      list_url   给人看的栏目页（HTML 列表页）
      api_url    机器实际调用的接口（JSON / XML）
    """

    key: str
    name: str
    adapter: str
    enabled: bool
    base_url: str
    probe_url: str
    list_url: str | None
    api_url: str | None
    params: Mapping[str, str]
    notes: str

    @property
    def entry_url(self) -> str:
        """最该展示给用户看的那个地址。"""
        return self.list_url or self.api_url or self.probe_url


@dataclass(frozen=True)
class AttachmentConfig:
    """附件抓取与转文本的参数。

    附件是 URL 形式挂在正文里的，不下载就永远读不到内容。这一组参数
    控制「抓多大、渲染多少行、老式 .doc 用谁转」——都是运行期策略，
    不是站点地址，所以不放进 sources.yaml。
    """

    #: 单个附件体积上限。超过就跳过并记一条警告，不硬拽。
    max_bytes: int = 50 * 1024 * 1024
    #: 一个表格最多渲染多少行。车型目录能有几万行，全渲染会把 Markdown 撑爆。
    max_rows: int = 5000
    #: .doc / .wps 的转换器：auto 按平台挑（soffice → textutil）；none 表示不转
    doc_converter: str = "auto"


@dataclass(frozen=True)
class Aliases:
    """法规简称表。

    公文的写法是「《征管法》第三十二条」，正文里不会出现全称。
    没有这张表，条款引用里一大半只能挂在「未解析」里。
    """

    map: Mapping[str, str] = field(default_factory=dict)
    ignore: frozenset[str] = frozenset(DEFAULT_IGNORE)

    @classmethod
    def empty(cls) -> "Aliases":
        return cls(map={}, ignore=frozenset(DEFAULT_IGNORE))

    def expand(self, name: str) -> str | None:
        return self.map.get(name)


@dataclass(frozen=True)
class AppConfig:
    """全部配置的只读快照。"""

    paths: Paths
    http: HttpConfig
    sources: tuple[SourceConfig, ...] = field(default_factory=tuple)
    aliases: Aliases = field(default_factory=Aliases.empty)
    attachments: AttachmentConfig = field(default_factory=AttachmentConfig)

    def enabled_sources(self) -> tuple[SourceConfig, ...]:
        return tuple(s for s in self.sources if s.enabled)

    def source(self, key: str) -> SourceConfig:
        for src in self.sources:
            if src.key == key:
                return src
        known = ", ".join(s.key for s in self.sources)
        raise ConfigError(f"没有名为 {key!r} 的数据源。已定义：{known}")


# ── 各段解析 ─────────────────────────────────────────────────


DOC_CONVERTERS = ("auto", "soffice", "textutil", "none")


def _load_attachments(node: _Node | None) -> AttachmentConfig:
    """附件参数全部可省略；只填想改的那几项。"""
    if node is None:
        return AttachmentConfig()

    max_bytes = node.integer(
        "max_bytes", minimum=1024 * 1024, maximum=500 * 1024 * 1024, required=False
    )
    max_rows = node.integer("max_rows", minimum=100, maximum=200000, required=False)
    converter = node.string("doc_converter", required=False) or "auto"
    if converter not in DOC_CONVERTERS:
        node.fail_field(
            "doc_converter",
            f"取值非法：{converter!r}（允许：{', '.join(DOC_CONVERTERS)}）",
        )
    return AttachmentConfig(
        max_bytes=int(max_bytes) if max_bytes is not None else AttachmentConfig.max_bytes,
        max_rows=int(max_rows) if max_rows is not None else AttachmentConfig.max_rows,
        doc_converter=converter,
    )


def _load_aliases(path: Path, display: str) -> Aliases:
    """读简称表。文件不存在时用内置忽略词，不让整个程序起不来。"""
    if not path.is_file():
        return Aliases.empty()

    node = _Node(load_yaml(path, display=display), display)
    unknown = sorted(set(node.data) - {"version", "aliases", "ignore"})
    if unknown:
        node.fail(
            f"出现未知字段 {', '.join(unknown)}（允许：version、aliases、ignore）"
        )

    raw = node.mapping("aliases", required=False) or {}
    mapping: dict[str, str] = {}
    for short, full in raw.items():
        if not isinstance(short, str) or not short.strip():
            node.fail(f"aliases 的键必须是非空字符串，发现 {short!r}")
        if not isinstance(full, str) or not full.strip():
            node.fail(f"aliases.{short} 必须是非空字符串，发现 {full!r}")
        mapping[short.strip()] = full.strip()

    extra = node.sequence("ignore", required=False) or []
    ignore = {str(item).strip() for item in extra if str(item).strip()}
    ignore.update(DEFAULT_IGNORE)

    return Aliases(map=mapping, ignore=frozenset(ignore))


def _load_http(node: _Node) -> HttpConfig:
    user_agent = node.string("user_agent")
    assert user_agent is not None
    if "tmfkb/" not in user_agent:
        node.fail(
            "user_agent 里应保留 'tmfkb/<版本>' 前缀，方便对方站点识别我们是谁；"
            f"当前是 {user_agent!r}"
        )

    timeout_connect = node.number("timeout_connect", minimum=1, maximum=120)
    timeout_read = node.number("timeout_read", minimum=1, maximum=300)
    min_interval = node.number("min_interval_seconds", minimum=MIN_INTERVAL_FLOOR, maximum=600)
    max_retries = node.integer("max_retries", minimum=0, maximum=10)
    backoff_base = node.number("backoff_base", minimum=1.01, maximum=10)
    max_page_bytes = node.integer(
        "max_page_bytes", minimum=64 * 1024, maximum=64 * 1024 * 1024
    )

    proxy = node.string("proxy", required=False, allow_empty=True)
    if proxy:
        parsed = urlparse(proxy)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            node.fail(f"proxy 应为 http://主机:端口 形式，当前是 {proxy!r}")

    return HttpConfig(
        user_agent=user_agent,
        timeout_connect=float(timeout_connect),
        timeout_read=float(timeout_read),
        min_interval_seconds=float(min_interval),
        max_retries=int(max_retries),
        backoff_base=float(backoff_base),
        max_page_bytes=int(max_page_bytes),
        proxy=proxy or None,
    )


def _load_params(node: _Node) -> dict[str, str]:
    raw = node.mapping("params", required=False) or {}
    params: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            node.fail(f"params 的键必须是字符串，发现 {key!r}")
        if isinstance(value, str):
            params[key] = value
        elif isinstance(value, bool) or isinstance(value, (int, float)):
            # 允许 `orderBy: 5` 这种不写引号的写法，统一转成字符串。
            # 下游拼 URL 时一律按字符串处理，避免类型漂移。
            params[key] = str(value)
        else:
            node.fail(
                f"params.{key} 只能是字符串或数字，实际是{_type_name(value)}"
                "（嵌套结构请拆成扁平键，例如 params.q=xxx）"
            )
    return params


def _load_source(item: Any, index: int, file_label: str) -> SourceConfig:
    node = _Node(item, file_label, f"sources[{index}]")

    unknown = sorted(set(node.data) - SOURCE_ALLOWED_KEYS)
    if unknown:
        node.fail(
            f"出现未知字段 {', '.join(unknown)}"
            f"（允许的字段：{', '.join(sorted(SOURCE_ALLOWED_KEYS))}）"
        )

    key = node.string("key") or ""
    if not SOURCE_KEY_RE.match(key):
        node.fail(
            f"key={key!r} 不合法：需小写字母开头，2~16 位，"
            "只含小写字母、数字、下划线"
        )

    name = node.string("name") or ""
    adapter = node.string("adapter") or ""
    if adapter not in KNOWN_ADAPTERS:
        node.fail(
            f"adapter={adapter!r} 不在白名单内，可选：{', '.join(KNOWN_ADAPTERS)}"
        )

    enabled = node.boolean("enabled", required=False, default=True)
    assert enabled is not None

    base_url = _check_https_url(node, "base_url", node.string("base_url") or "")
    probe_raw = node.string("probe_url", required=False, default=base_url)
    assert probe_raw is not None
    probe_url = _check_https_url(node, "probe_url", probe_raw)

    list_url = node.string("list_url", required=False)
    if list_url is not None:
        _check_https_url(node, "list_url", list_url)

    api_url = node.string("api_url", required=False)
    if api_url is not None:
        _check_https_url(node, "api_url", api_url)

    # 按适配器要求检查“必须提供哪个入口”
    entries = {"list_url": list_url, "api_url": api_url}
    for required_field in ADAPTER_REQUIRED_FIELDS[adapter]:
        if entries.get(required_field) is None:
            node.fail(
                f"adapter={adapter} 必须提供 {required_field}"
                f"（该抓取器需要的入口："
                f"{', '.join(ADAPTER_REQUIRED_FIELDS[adapter])}）"
            )

    # 所有入口都必须和 base_url 同一个站点，防止配置里混进别的域名
    base_host = (urlparse(base_url).hostname or "").lower()
    for field_name, value in entries.items():
        if value is None:
            continue
        host = (urlparse(value).hostname or "").lower()
        if base_host and host and base_host != host:
            node.fail(
                f"{field_name} 的主机名 {host} 与 base_url 的 {base_host} 不一致；"
                "同一数据源应落在同一站点下"
            )

    params = _load_params(node)
    missing_params = [p for p in ADAPTER_REQUIRED_PARAMS[adapter] if p not in params]
    if missing_params:
        node.fail(
            f"adapter={adapter} 需要 params.{'、params.'.join(ADAPTER_REQUIRED_PARAMS[adapter])}，"
            f"当前缺少 {', '.join(missing_params)}"
        )

    notes = node.string("notes", required=False, default="", allow_empty=True) or ""

    return SourceConfig(
        key=key,
        name=name,
        adapter=adapter,
        enabled=enabled,
        base_url=base_url,
        probe_url=probe_url,
        list_url=list_url,
        api_url=api_url,
        params=params,
        notes=notes,
    )


def _load_sources(path: Path, display: str) -> tuple[SourceConfig, ...]:
    root_node = _Node(load_yaml(path, display=display), display)

    version = root_node.integer("version", required=False, default=1)
    if version != 1:
        root_node.fail(f"version={version} 不受支持，当前只支持 1")

    items = root_node.sequence("sources")
    if not items:
        root_node.fail("sources 不能为空，至少要定义一个数据源")

    sources = tuple(
        _load_source(item, index, display) for index, item in enumerate(items)
    )

    seen: dict[str, int] = {}
    for index, src in enumerate(sources):
        if src.key in seen:
            raise ConfigError(
                f"{display}: sources[{index}].key 与 sources[{seen[src.key]}] 重复：{src.key!r}"
            )
        seen[src.key] = index

    if not any(src.enabled for src in sources):
        root_node.fail("所有数据源都是 enabled: false，没有可抓取的目标")

    return sources


# ── 对外入口 ─────────────────────────────────────────────────


def load_app_config(
    *,
    root: Path | None = None,
    config_dir: str | None = None,
) -> AppConfig:
    """加载并校验全部配置。任何问题都抛 ConfigError。"""
    root_path = root or find_project_root()
    cfg_dir = resolve_config_dir(root_path, config_dir)

    def display(path: Path) -> str:
        try:
            return str(path.relative_to(root_path))
        except ValueError:
            return str(path)

    app_path = cfg_dir / "app.yaml"
    app_node = _Node(load_yaml(app_path, display=display(app_path)), display(app_path))

    unknown_top = sorted(set(app_node.data) - {"paths", "http", "attachments"})
    if unknown_top:
        app_node.fail(
            f"出现未知配置段 {', '.join(unknown_top)}（允许：paths、http、attachments）"
        )

    paths_node = app_node.child("paths")
    assert paths_node is not None
    data_dir_value = paths_node.string("data_dir") or "data"

    data_dir_env = os.environ.get("TMFKB_DATA_DIR")
    data_dir = (
        Path(data_dir_env).expanduser().resolve()
        if data_dir_env
        else resolve_project_path(root_path, data_dir_value)
    )

    # db_path 可选：不写就跟着 data_dir 走，避免“数据搬了、库还在老地方”的坑
    db_path_value = paths_node.string("db_path", required=False)
    db_path = (
        resolve_project_path(root_path, db_path_value)
        if db_path_value
        else data_dir / "tmfkb.sqlite3"
    )

    # 交付目录：要提交到 git 的知识库，默认 <root>/knowledge-base
    kb_dir_value = paths_node.string("kb_dir", required=False) or "knowledge-base"
    kb_dir = resolve_project_path(root_path, kb_dir_value)

    http_node = app_node.child("http")
    assert http_node is not None
    http_cfg = _load_http(http_node)

    attachments_node = app_node.child("attachments", required=False)
    attachments_cfg = _load_attachments(attachments_node)

    alias_path = cfg_dir / ALIAS_FILE
    aliases = _load_aliases(alias_path, display(alias_path))

    sources = _load_sources(cfg_dir / "sources.yaml", display(cfg_dir / "sources.yaml"))

    paths = Paths.build(
        root=root_path,
        config_dir=cfg_dir,
        data_dir=data_dir,
        db_path=db_path,
        kb_dir=kb_dir,
    )

    return AppConfig(
        paths=paths,
        http=http_cfg,
        sources=sources,
        aliases=aliases,
        attachments=attachments_cfg,
    )
