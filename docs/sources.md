# 数据源配置与新增站点指南

> 读者：第一次接手 `tmf-kb` 的人。
> 事实基准：本文按当前代码写成，主要依据 `config/sources.yaml`、`config/app.yaml`、
> `src/tmfkb/config.py`、`src/tmfkb/paths.py`、`src/tmfkb/adapters/`、`src/tmfkb/crawl.py`。
> 如果某天注释和代码打架，**以代码为准**，并顺手把注释改对。

---

## 1. 为什么站点配置只放在一个文件里

全项目**唯一**应该写站点地址、栏目参数、启停开关的地方是：

```
config/sources.yaml
```

`src/tmfkb/config.py` 负责把它读成只读的 `AppConfig` / `SourceConfig` 对象；
`crawl`、`analyze`、`render` 这些流程只拿 `SourceConfig`，不回头读 YAML。
这样做换来三件事：

1. **审计只有一处。** 想知道我们抓了哪些站、用什么地址、带什么参数，打开一个文件就够，
   不用在代码里全局搜 URL。
2. **错配置在联网前就炸。** `tmfkb doctor` 会先做完整校验；字段拼错、http 明文、
   跨域名、限速调低，都在这里被拦下，不会等到抓了三千篇才报错。
3. **停用一个源不用改代码。** `enabled: false` 即可；抓取、更新都会跳过它。

### 1.1 “只改配置、不改代码”的边界

这句话只对**站点地址和抓取参数**成立，对**页面结构**不成立。边界如下：

| 你想做的事 | 改哪里 | 是否要改代码 |
| --- | --- | --- |
| 换域名、换栏目、改接口参数 | `config/sources.yaml` | 否 |
| 临时停用一个源 | `sources.yaml` 的 `enabled: false` | 否 |
| 改显示名称、补实测备注 | `sources.yaml` 的 `name` / `notes` | 否 |
| 补法规简称 | `config/aliases.yaml` | 否 |
| 站点改版：翻页规则、列表选择器、JSON 字段、详情页结构变了 | `src/tmfkb/adapters/<站点>.py` | **是** |
| 新增一个站点 | `sources.yaml` + 新 Adapter 子类 + 注册表 + 校验表 | **是** |
| 改知识库里的中文目录名（如「国家税务总局」） | `src/tmfkb/render/markdown.py` 的 `SITE_DIRS` | **是**（不写则退化为用 source key 当目录名） |
| 新站点有官方「效力层级」字段，要参与映射 | `src/tmfkb/extract/levels.py` | **是**（不写则走通用标题/文号推定） |
| 详情页 URL 形态特殊，文档 id 取不对 | `src/tmfkb/store.py` 的 `doc_id_from_url` | 视情况 |

> **一个现存的不一致，别被注释骗了。**
> `sources.yaml` 头部写着「代码里不出现任何 URL」，但适配器里为了拼相对链接仍有两处
> 站点根常量：
>
> - `src/tmfkb/adapters/fgk.py` 的 `_https()`：`urljoin("https://fgk.chinatax.gov.cn/", url)`
> - `src/tmfkb/adapters/safe.py` 的 `parse_list()`：`urljoin("https://www.safe.gov.cn/", href)`
>
> 换域名时除了改 YAML，还要把这两处一起改（或者把它们改成从 `self.source.base_url`
> 取，这才是彻底的做法）。

### 1.2 Adapter 接口契约：每个方法负责什么

所有适配器继承 `src/tmfkb/adapters/base.py` 的 `Adapter`。类属性：

| 类属性 | 默认 | 作用 |
| --- | --- | --- |
| `key` | `""` | 必须与 `sources.yaml` 的 `adapter` 一致，也是注册表的键 |
| `raw_suffix` | `".html"` | 列表阶段原始文件后缀；JSON 接口写 `".json"` |
| `detail_suffix` | `".detail.html"` | 详情页另存一份时的后缀 |
| `pages_read` | 实例属性 | `iter_items` 实际读到的页数，`crawl` 统计用 |

方法分三类：**必须实现**（抽象方法）、**默认够用**、**只有需要详情页才覆盖**。

| 方法 | 是否必须 | 职责 | 谁调用 |
| --- | --- | --- | --- |
| `iter_items(*, pages, limit=None)` | **必须**（abstract） | 按页产出 `ListItem`，每页更新 `self.pages_read`；翻到末页/空页就 `return` | `crawl_source()` |
| `load_document(item)` | 默认够用 | 取一条条目的原始文本。默认 `GET item.url`；列表接口已经给全文时覆盖它（fgk 用 `payload`） | `crawl_source()`（无缓存时） |
| `parse_detail(raw, *, url, item=None)` | **必须**（abstract） | 把列表阶段的原始文本解析成 `ParsedDoc`。**纯函数，不碰网络** | `crawl_source()` |
| `body_blocks(raw)` | **必须**（abstract） | 把列表阶段的原始文本拆成 `Block` 列表；详情页缺失时的退路 | `analyze` / `render` |
| `wants_detail()` | 默认 `False` | 是否必须额外抓一次详情页。fgk 为 `True`，safe 为 `False` | `crawl_source()`、`_fetch_detail()`、`crawl_details()` |
| `load_detail(item)` | 默认够用 | 抓详情页原始 HTML，默认 `GET item.url` | `_fetch_detail()` |
| `parse_detail_page(raw, *, item=None)` | 仅 `wants_detail=True` 时 | 详情页 HTML → `DetailPage(body_blocks, status, notes, warnings)` | `_fetch_detail()` |
| `detail_blocks(raw)` | 默认够用 | 详情页 HTML → `Block` 列表；默认复用 `body_blocks(raw)` | `analyze` / `render` |

三个数据类的真实字段（`base.py`）：

- `ListItem`：`url`、`title`、`issue_date`、`page`、`payload`（列表接口的原始记录，
  供 `load_document()` 直接用）。
- `ParsedDoc`：`title`、`doc_no`、`doc_no_norm`、`issue_date`、`orgs`、`category`、
  `index_no`、`body_text`、`attachments`、`warnings`、`status`。
- `DetailPage`：`body_blocks`、`status`（官方效力状态，没有就 `None`）、`notes`
  （官方注释）、`warnings`。

两条容易踩的契约：

1. **`parse_detail()` 和 `body_blocks()` 必须是纯函数**：只吃字符串、不读文件、
   不发请求。这样测试才能直接喂夹具，`crawl --offline` 也才能离线重跑。
2. **`parse_detail_page()` 只在 `wants_detail()` 为真时被调用**；如果
   `wants_detail()` 返回 `False`，`crawl --details` 会直接报错
   「不需要详情页（wants_detail=False）」，不要给这样的源加 `--details`。

---

## 2. `sources.yaml` 逐字段说明

文件结构只有两层：

```yaml
version: 1

sources:
  - key: fgk
    ...
  - key: safe
    ...
```

### 2.1 顶层字段

| 字段 | 必填 | 类型 | 规则 |
| --- | --- | --- | --- |
| `version` | 否 | 整数 | 默认 `1`；当前只支持 `1`，写别的直接报错 |
| `sources` | **是** | 列表 | 不能为空；至少要有一个源，且不能全是 `enabled: false` |

### 2.2 单个源的字段

字段白名单定义在 `src/tmfkb/config.py` 的 `SOURCE_ALLOWED_KEYS`：

```python
SOURCE_ALLOWED_KEYS = {
    "key", "name", "adapter", "enabled", "base_url",
    "probe_url", "list_url", "api_url", "params", "notes",
}
```

出现白名单以外的字段（比如把 `base_url` 拼成 `baseurl`）会在 `doctor` 阶段报
「出现未知字段」。

| 字段 | 必填 | 类型 | 默认 | 含义与校验 |
| --- | --- | --- | --- | --- |
| `key` | **是** | 字符串 | — | 源标识，也是 `data/records/<key>.jsonl`、`data/state/<key>.json` 的文件名。必须匹配 `^[a-z][a-z0-9_]{1,15}$`：小写字母开头，2~16 位，只允许小写字母/数字/下划线。重复 key 也会报错。 |
| `name` | **是** | 字符串 | — | 给人看的站名，出现在日志、`doctor` 列表、Markdown front matter 的 `source` 字段。不能为空。 |
| `adapter` | **是** | 字符串 | — | 抓取器名字，必须在白名单 `KNOWN_ADAPTERS` 里，当前只有 `fgk_json`、`safe_html`。 |
| `enabled` | 否 | 布尔 | `true` | 是否参与抓取/更新。建议统一写 `true` / `false`（PyYAML 会把 `yes/no/on/off` 也解析成布尔值，但可读性差；写成带引号的 `"yes"` 则会变成字符串并报错）。 |
| `base_url` | **是** | 字符串 | — | 站点根，用来校验同源、拼 `Referer`。必须是 **https** 且带主机名。 |
| `probe_url` | 否 | 字符串 | `base_url` | `tmfkb doctor --network` 探活用的地址。必须是 https。 |
| `list_url` | 否 | 字符串 | — | 给人看的栏目页（HTML 列表）。必须是 https；`safe_html` 必填。 |
| `api_url` | 否 | 字符串 | — | 机器实际调用的接口（JSON）。必须是 https；`fgk_json` 必填。 |
| `params` | 否 | 映射 | `{}` | 接口参数。只允许**扁平**的字符串/数字/布尔值，嵌套结构会报错；值会被统一转成字符串。 |
| `notes` | 否 | 字符串 | `""` | 自由文本，给下一个人看的实测记录。程序不解析，但请把「为什么这么配」写在这里。 |

两个派生概念：

- `entry_url`：`list_url or api_url or probe_url`，`doctor` 打印数据源时显示的就是它。
- 适配器需要的「入口」由 `ADAPTER_REQUIRED_FIELDS` 决定：
  `fgk_json` 必须有 `api_url`，`safe_html` 必须有 `list_url`。

### 2.3 `params` 的额外必填项

由 `ADAPTER_REQUIRED_PARAMS` 决定：

| adapter | 必填的 params |
| --- | --- |
| `fgk_json` | `siteCode`、`column`、`orderBy`、`indexCode` |
| `safe_html` | 无 |

`fgk_json` 的 `pageNum` 不要写进 `params`：适配器会按页自己加
（`FgkJsonAdapter.search_url()` 里 `params["pageNum"] = str(page)`）。

### 2.4 会被 `tmfkb doctor` 直接拦下的错误

`doctor` 会先调 `load_app_config()`；任何 `ConfigError` 都会显示成
`[FAIL] config`，并在「错误详情」里给出 `文件: 字段路径: 原因`，退出码 **2**。

| 错误 | 报错大致长什么样 |
| --- | --- |
| 字段拼错/多写字段 | `config/sources.yaml: sources[1]: 出现未知字段 adaper（允许的字段：…）` |
| key 不合法 | `config/sources.yaml: sources[1].key: key='FGK' 不合法：需小写字母开头，2~16 位…` |
| key 重复 | `config/sources.yaml: sources[2].key 与 sources[0] 重复：'fgk'` |
| adapter 不在白名单 | `config/sources.yaml: sources[1].adapter: adapter='foo' 不在白名单内，可选：fgk_json、safe_html、myq_sitemap` |
| 缺必填字段 | `config/sources.yaml: sources[1].name: 缺少必填项` |
| `enabled` 写成带引号的字符串 | `…enabled: 应为 true/false，实际是字符串（'yes'）…` |
| URL 是 http | `…base_url: 必须是 https 地址，当前是 'http://…'…` |
| URL 没有主机名 | `…base_url: 缺少主机名：'https:///…'` |
| 入口与 `base_url` 不同域 | `…list_url 的主机名 example.com 与 base_url 的 www.example.com 不一致；同一数据源应落在同一站点下` |
| 缺 adapter 要求的入口 | `…adapter=fgk_json 必须提供 api_url（该抓取器需要的入口：api_url）` |
| 缺 adapter 要求的参数 | `…adapter=fgk_json 需要 params.siteCode、params.column、params.orderBy、params.indexCode，当前缺少 column` |
| params 嵌套 | `…params.q: 只能是字符串或数字，实际是映射（…）…` |
| 所有源都停用 | `config/sources.yaml: 所有数据源都是 enabled: false，没有可抓取的目标` |

另外 `config/app.yaml` 也在同一次加载里校验，常见的失败点：

- `http.user_agent` 必须包含 `tmfkb/` 前缀（防止有人把 UA 改成浏览器）；
- `min_interval_seconds` 不得小于 **2.0**（0.5 QPS 的硬下限）；
- `timeout_connect` 1~120、`timeout_read` 1~300、`max_retries` 0~10、
  `backoff_base` 1.01~10、`max_page_bytes` 64 KiB~64 MiB；
- `app.yaml` 顶层只允许 `paths`、`http` 两段。

`doctor` 的其它检查（依赖、SQLite、目录可写、records 能否解析、knowledge-base 是否存在）
不在这张表里；它们失败时 `doctor` 也会给 `FAIL`，退出码 **1**（配置加载失败才是 2）。
加 `--network` 时，401/403/429 和疑似 WAF 只记 `WARN`，不会让 `doctor` 失败。

---

## 3. 三个现有源的实测要点

以下数字来自 `sources.yaml` 的 `notes` 和适配器文件头，是 2026 年真机实测，
不是从文档里抄的推测值。

### 3.1 国家税务总局（`fgk` / `fgk_json`）

- 入口是 JSON 检索接口，不是网页：
  `GET https://fgk.chinatax.gov.cn/search5/search/s`
  参数见 `sources.yaml` 的 `params`。
- 必须 **https + Referer**，否则返回 302。适配器统一用
  `source.base_url + "/"` 作 Referer（见 `Adapter._get()`）。
- **每页固定 10 条**，`pageSize` 参数无效。
- **最多 493 页**：第 493 页只剩 8 条，第 494 页起返回空 JSON。
  可检索 4975 条，但按分页只能翻到约 4928 条，**约 47 条是已知缺口**。
- 列表记录里有标题、文号、成文日期、发文单位、`label`（效力层级）、附件，
  但**正文会被截断**：实测 81 篇恰好停在 500 字（法律 54 篇、行政法规 16 篇等），
  《增值税法》正文只到一半；列表也**不提供**「现行有效/已废止」。
- 详情页 `/zcfgk/cXXXXXX/{id}/content.html` 才有：
  - 完整正文：`div.arc_cont`
  - 官方效力状态：`p.arc_date > span.xg`（如「全文有效」「全文废止」「部分失效」）
  - 官方注释：`div.zs > div.zscont`（如「全文废止。参见：《…公告》（…）」
- 所以这个源分两级抓：**列表 = 账本，详情 = 正文 + 官方状态**。
  适配器的 `wants_detail()` 返回 `True`；`load_document()` 直接用列表里的 JSON
  `payload`，不额外请求；`load_detail()` 才去抓详情页。
- 接口给的 `url` 是 http，`to_item()` 会统一改写成 https。
- 成本：约 4928 篇详情 × 2 秒/篇 ≈ **2.7 小时**（一次性付清，之后每周只抓新增）。

### 3.2 国家外汇管理局（`safe` / `safe_html`）

- 静态 HTML，无 JS、无接口。
- 列表页：`https://www.safe.gov.cn/safe/zcfg/index.html`
  - 第 1 页就叫 `index.html`；
  - 第 2 页起是 `index_2.html`、`index_3.html`……**没有 `index_1.html`**；
  - 共 **28 页**。
- 详情页：`/safe/{年}/{月日}/{id}.html`，例如 `/safe/2026/0929/27935.html`。
- 详情页元数据块 `div.condition` 提供：索引号、分类、来源、发布日期、名称、文号。
- **没有效力状态字段。** 状态只能由本库里的废止/修改文件推定
  （见 `src/tmfkb/status.py`）。
- 正文在 `div.detail_content#content`；附件链接**就在正文里**，
  适配器按后缀白名单
  `pdf/doc/docx/xls/xlsx/wps/et/zip/rar/7z` 识别。
- `wants_detail()` 保持默认 `False`：列表只给标题和日期，`load_document()` 默认
  抓详情页 HTML，`parse_detail()` 直接从这份 HTML 里取正文和元数据。
- 文号的三级兜底：`div.condition` → 标题 → 正文开头；都找不到就留 `warnings`，
  不硬编一个。

### 3.3 总局与外汇局对照

| | `fgk` | `safe` |
| --- | --- | --- |
| 列表形态 | JSON 检索接口 | 静态 HTML |
| 页数/规模 | 493 页可达，每页 10 条 | 28 页 |
| 列表是否给正文 | 给，但会截断（500 字） | 不给 |
| 正文来源 | 详情页 `div.arc_cont` | 详情页 `div.detail_content` |
| 官方效力状态 | 有（`span.xg`） | **无** |
| 是否额外抓详情 | 是（`wants_detail=True`） | 否（详情页就是 `load_document`） |
| 文档 id | 详情页 URL 里的 `cXXXXXX` 段 | URL 末段数字 |
| 已知坑 | 493 页上限、正文截断、http 需改 https | 没有 `index_1.html`；末页 404 |

### 3.4 MaoDocs 会计文库（`myq` / `myq_sitemap`）

- **性质不同**：前两个是政府官网，这个是第三方整理的会计法规文库
  （VuePress 2 静态站）。所以状态一律标 `第三方标注`，层级标 `会计资料`，
  不能冒充官方结论、也不能算部门规章。
- **列表就是 sitemap**：`https://docs.maoyanqing.com/sitemap.xml`。
  全站 1242 条，用 `params.section: /accounting/` 过滤，只收该栏目。
- **栏目页要跳过**：`/accounting/ent/am/` 这种以 `/` 结尾的是自动生成的目录，
  正文不到 100 字；适配器只收 `.html` 结尾的正文页（507 个）。
- **页面自带元数据框**：`#markdown-content` 开头的 `.hint-container` 里写着
  发文机关 / 发布日期 / 生效日期 / 时效性 / 文号 / 原文链接，适配器把它拆进
  front matter，并把提示框从正文里删掉，避免重复。
- **doc id 用路径生成**：不同栏目下都有 `00.html`、`01.html`，
  按文件名取 id 会撞车，所以 `myq/ent-cas-00`、`myq/gov-00` 这样拼路径。
- `wants_detail()` 为 `False`：列表只有 URL，元数据和正文都在同一张详情页里。
- robots.txt 是 `Disallow:`（不禁止），但仍然按 0.5 QPS 抓。

---

## 4. 新增一个站点的完整步骤

下面以「示例总局」`example` 为例。按顺序做，任何一步漏了都会在后面的环节暴露。

### 第 0 步：先判断属于哪种抓取模式

- **模式 A（像 safe）**：列表页只有标题/日期/链接，正文和元数据都在详情页。
  实现 `iter_items` + `parse_detail` + `body_blocks`，`wants_detail()` 用默认的 `False`。
- **模式 B（像 fgk）**：列表接口已经给元数据（甚至截断的正文），但完整正文、
  官方状态在详情页。实现 `iter_items` + `load_document` + `parse_detail` +
  `body_blocks`，并覆盖 `wants_detail()`、`load_detail()`、`parse_detail_page()`、
  `detail_blocks()`。

判断标准很简单：**列表阶段拿到的文本，够不够当正文用？** 不够就必须走模式 B。

### 第 1 步：在 `config/sources.yaml` 加一段

```yaml
  - key: example
    name: 示例总局
    adapter: example_html
    enabled: true
    base_url: https://www.example.gov.cn
    probe_url: https://www.example.gov.cn/
    list_url: https://www.example.gov.cn/zcfg/index.html
    params: {}
    notes: >
      【2026-12 实测】静态 HTML，列表 12 页，详情页正文在 div.article。
      翻页 index.html / index_2.html …；末页之后的 404 视为到底。
```

注意：

- `key` 会成为文件名的一部分，定下来就别改；
- `adapter` 先随便写会报「不在白名单」——这正是第 4 步要补的；
- `notes` 请写实测日期和真实结构，不要写「大概」「应该是」。

### 第 2 步：写 Adapter 子类

文件放在 `src/tmfkb/adapters/example.py`。下面是一个**模式 A** 的最小骨架，
方法签名与 `src/tmfkb/adapters/base.py` 一致：

```python
"""示例总局适配器（模式 A：列表 HTML + 详情页 HTML）。"""

from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..extract.rules import find_doc_no, normalize_doc_no
from ..extract.structure import Block, blocks_to_text, document_blocks
from ..extract.text import collapse
from .base import Adapter, ListItem, ParsedDoc


class ExampleHtmlAdapter(Adapter):
    #: 必须与 sources.yaml 里的 adapter 字段一致
    key = "example_html"
    #: 列表阶段原始文件的后缀（JSON 接口就写 ".json"）
    raw_suffix = ".html"

    # ── 列表：按页吐出条目 ────────────────────────────────
    def iter_items(self, *, pages: int, limit: int | None = None) -> Iterator[ListItem]:
        emitted = 0
        for page in range(1, pages + 1):
            text = self.get_list_page(self.list_page_url(page), page=page)
            if text is None:          # 第 N 页 404：翻到底了，不是错误
                return
            items = parse_list(text, page=page)
            if not items:             # 空页也当到底
                return
            self.pages_read = page    # crawl 的统计要用
            for item in items:
                yield item
                emitted += 1
                if limit is not None and emitted >= limit:
                    return

    def list_page_url(self, page: int) -> str:
        base = self.source.list_url or self.source.entry_url
        if page <= 1:
            return base
        return base.replace("index.html", f"index_{page}.html")

    # ── 解析：纯函数，方便单测 ────────────────────────────
    def parse_detail(self, raw: str, *, url: str, item: ListItem | None = None) -> ParsedDoc:
        return parse_detail(raw, url=url)

    def body_blocks(self, raw: str) -> list[Block]:
        soup = BeautifulSoup(raw, "lxml")
        return document_blocks(soup.select_one("div.article"))


# ── 模块级纯函数 ─────────────────────────────────────────────

_DATE = re.compile(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})")


def normalize_date(text: str | None) -> str | None:
    match = _DATE.search(text or "")
    if not match:
        return None
    year, month, day = match.groups()
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"


def parse_list(html: str, *, page: int = 1) -> list[ListItem]:
    soup = BeautifulSoup(html, "lxml")
    items: list[ListItem] = []
    for li in soup.select("div.list_conr ul li"):
        link = li.find("a", href=True)
        if link is None or not link["href"].strip():
            continue
        items.append(
            ListItem(
                # 相对链接要用站点根拼绝对地址
                url=urljoin("https://www.example.gov.cn/", link["href"].strip()),
                title=collapse(link.get("title") or link.get_text(" ", strip=True)),
                issue_date=normalize_date(li.find("dd").get_text() if li.find("dd") else ""),
                page=page,
            )
        )
    return items


def parse_detail(html: str, *, url: str) -> ParsedDoc:
    soup = BeautifulSoup(html, "lxml")
    title_node = soup.select_one("div.detail_tit") or soup.select_one("h1")
    body_node = soup.select_one("div.article") or soup.select_one("div.detail_content")
    blocks = document_blocks(body_node)
    body_text = blocks_to_text(blocks)

    doc_no = find_doc_no(body_text)
    warnings: list[str] = []
    if not body_text:
        warnings.append("正文为空")

    return ParsedDoc(
        title=collapse(title_node.get_text()) if title_node else "",
        doc_no=doc_no,
        doc_no_norm=normalize_doc_no(doc_no),
        issue_date=normalize_date(soup.select_one("span.date").get_text() if soup.select_one("span.date") else ""),
        orgs=(),
        category=None,
        index_no=None,
        body_text=body_text,
        attachments=(),
        warnings=tuple(warnings),
        status=None,   # 页面上没有官方状态就填 None，交给 status.py 推定
    )
```

要点：

- `iter_items` 必须自己维护 `self.pages_read`，否则 `crawl` 的「列表 X/Y 页」不准；
- **第 1 页 404 要照常抛错**，只有 `page > 1` 的 404 才算「翻到底」。
  `get_list_page()` 已经帮你处理了这件事，直接用它，不要自己 `try/except`；
- 需要登录态、Cookie、POST 的站点，用 `self.fetcher.post()` 或覆盖
  `get_list_text()`；不要绕过站点正常的鉴权；
- 模式 B 的差异只有这几处（记得额外 `import json`，并从 `.base` 导入
  `DetailPage`）：
  ```python
  def load_document(self, item: ListItem) -> str:
      # 列表接口已经给了整条记录，别再请求一次
      return json.dumps(item.payload, ensure_ascii=False)

  def wants_detail(self) -> bool:
      return True

  def load_detail(self, item: ListItem) -> str:
      return self._get(item.url)          # 默认实现就是这样，可省略

  def parse_detail_page(self, raw: str, *, item: ListItem | None = None) -> DetailPage:
      # 返回 DetailPage(body_blocks=..., status=..., notes=..., warnings=...)
      ...

  def detail_blocks(self, raw: str) -> list[Block]:
      return self.parse_detail_page(raw).body_blocks
  ```

### 第 3 步：在 `src/tmfkb/adapters/__init__.py` 注册

```python
from .example import ExampleHtmlAdapter

ADAPTERS: dict[str, Type[Adapter]] = {
    FgkJsonAdapter.key: FgkJsonAdapter,
    SafeHtmlAdapter.key: SafeHtmlAdapter,
    ExampleHtmlAdapter.key: ExampleHtmlAdapter,
}
```

注意白名单和注册表是**两张表**：

- 只加注册表、不加 `config.py` 白名单 → `doctor` 直接报「不在白名单」；
- 只加白名单、不加注册表 → `doctor` 能过，但 `crawl` 会报
  「adapter=… 尚未实现」。

### 第 4 步：在 `src/tmfkb/config.py` 补三张表

```python
KNOWN_ADAPTERS = ("fgk_json", "safe_html", "example_html")

ADAPTER_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "fgk_json": ("api_url",),
    "safe_html": ("list_url",),
    "example_html": ("list_url",),
}

ADAPTER_REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "fgk_json": ("siteCode", "column", "orderBy", "indexCode"),
    "safe_html": (),
    "example_html": (),
}
```

如果新站点需要额外参数（例如 `channelid`），把它们加到
`ADAPTER_REQUIRED_PARAMS`，并在 `sources.yaml` 的 `params` 里写全。

### 第 5 步：跑一遍验证链

```bash
# 1) 配置与依赖（不发网络请求；这一步应该 0 FAIL）
./bin/tmfkb doctor

# 2) 真实探活（会发 HTTP，受 0.5 QPS 限速）
./bin/tmfkb doctor --network

# 3) 只抓 1 页 5 条，确认字段、正文、附件、翻页都对
./bin/tmfkb crawl --source example --pages 1 --limit 5

# 4) 离线分析与渲染（不联网）
./bin/tmfkb analyze --source example
./bin/tmfkb render --source example

# 5) 入库并核对一致性
./bin/tmfkb index --source example
./bin/tmfkb verify --source example
```

`render` 会顺带重建 `knowledge-base/索引/`；`verify --source` 只核对指定的源，
不检查全库索引 CSV（那部分是 `verify` 不带 `--source` 时做的）。

### 第 6 步：补测试

最少两件事：

1. **解析夹具**：把一页真实列表、一篇真实详情页存到
   `tests/fixtures/example/` 下，写 `tests/test_example_adapter.py`，
   直接测模块级纯函数（`parse_list`、`parse_detail`），不要联网。
2. **配置校验**：在 `tests/test_config.py` 里补一条「新 adapter 缺必填入口/参数会报错」，
   防止以后有人把 `ADAPTER_REQUIRED_FIELDS` 改漏。

跑测试：

```bash
.venv/bin/python -m pytest -q
```

`pytest` 的 `testpaths = ["tests"]`、`pythonpath = ["src"]` 已经在 `pyproject.toml` 里配好，
不需要额外设置。

### 第 7 步（可选但常需要）：补站点相关的硬编码

- **中文目录名**：`src/tmfkb/render/markdown.py` 的 `SITE_DIRS` 加一行
  `"example": "示例总局"`；不加就用 `example` 当目录名。
- **官方效力层级**：如果新站点像 fgk 一样有 `label` 字段，在
  `src/tmfkb/extract/levels.py` 里加映射；否则会走标题/文号的通用推定，
  `level_basis` 记「规则推定」。
- **文档 id**：如果详情页 URL 形态特殊（比如 id 在 query 里），
  `doc_id_from_url()` 会退回 URL 哈希，能用但不可读；需要可读 id 就加一条正则。
- **简称表**：新站点的法规简称补进 `config/aliases.yaml`，否则条文引用会大量落在
  「未解析」里。

---

## 5. 合规约束（硬性）

这一节不是建议，是项目能持续运行的前提。

### 5.1 速率：0.5 QPS 是下限，不是目标

- `config/app.yaml` 的 `http.min_interval_seconds` 默认 **2.0 秒**，即 **0.5 QPS**；
- 代码里的硬下限 `MIN_INTERVAL_FLOOR = 2.0`，**低于 2.0 直接启动失败**，改配置也绕不过；
- 限速按**主机名**生效（`HostThrottle`），同域名串行，不做并发；
- 可以调大（2.0~600），站点敏感或已经出现 429 时就应该调大；
- 重试间隔是 `backoff_base ** 次数`（默认 2/4/8 秒），重试也计入限速。

### 5.2 UA：必须能被找到人

`config/app.yaml` 的 `user_agent` 当前是：

```
tmfkb/0.1 (TMF internal compliance KB; contact: compliance-it@tmf.example.com)
```

- `config.py` 强制要求 UA 里含 `tmfkb/`，不允许伪装成浏览器；
- **接手后第一件事：把邮箱换成真实可用的地址**（或内网工单地址）。
  对方站点管理员只能靠这个找到我们；
- 不要加 `Mozilla/5.0` 之类的浏览器前缀来「混过去」。

### 5.3 不做反爬绕过

明确不做的事：

- 不伪造浏览器 UA、不模拟点击、不破解验证码/JS 挑战；
- 不轮换代理/IP 来规避封禁；
- 不伪造 Cookie、不逆向加密参数来绕过访问控制；
- 不为了「抓全」而提高并发或缩短间隔。

遇到访问控制，正确做法是：**降频、补 Referer、走公司网络/正式渠道、联系对方**，
而不是绕过。

### 5.4 遇到 WAF 怎么处理

`doctor --network` 会读响应体前 4 KiB，匹配这些标记（`src/tmfkb/net.py`）：

```
您的访问请求可能对网站造成安全威胁
安全威胁 / 访问请求可能 / Access Denied / Request Rejected
```

命中时 `doctor` 报 `WARN`（「返回体疑似 WAF 拦截页」），不会让 `doctor` 失败，
但**不要继续抓**。处理顺序：

1. 立刻停掉本轮抓取（`Ctrl-C`，退出码 130，已落盘的记录不会丢）；
2. 确认没有并发、没有把 `min_interval_seconds` 调低；
3. 确认请求带 https 和 Referer（适配器默认都带）；
4. 等一段时间再单条试（`crawl --source example --pages 1 --limit 1`）；
5. 仍然被拦：把该源 `enabled: false` 暂停，记录到风险清单，走正式渠道联系站点，
   不要换 IP/换 UA 硬试；
6. 不要把 WAF 拦截页当正文入库：正文解析会得到空字符串并留 `warnings`，
   但更稳妥的做法是根本不要在 WAF 期间跑抓取。

其它网络约束（`net.py`）：

- 连接超时 10 秒、读取超时 30 秒；
- 单页超过 `max_page_bytes`（8 MiB）直接判失败，不解析；
- 401/403/404 这类 4xx **不重试**（重试也没用）；
- 429、5xx、超时按 `max_retries` 重试，仍失败则记 `FetchError`。

---

## 6. 目录与环境变量（配置之外的另一半约定）

`src/tmfkb/paths.py` 规定：项目根是「含 `pyproject.toml` 的那一层」。
定位优先级：

1. 环境变量 `TMFKB_ROOT`；
2. 从当前工作目录往上找第一个含 `pyproject.toml` 的目录；
3. 都找不到就报错，让你明确知道在哪跑。

| 路径 | 来源 | 是否进 git |
| --- | --- | --- |
| `config/` | `--config-dir` > `TMFKB_CONFIG_DIR` > `<root>/config` | 是 |
| `data/raw/` | `paths.data_dir/raw` | 否 |
| `data/records/` | `paths.records_dir` | 否 |
| `data/state/` | `paths.state_dir` | 否 |
| `data/reviews/` | `paths.reviews_dir` | 否 |
| `data/logs/` | `paths.log_dir` | 否 |
| `data/tmfkb.sqlite3` | `db_path`，默认跟随 `data_dir` | 否 |
| `knowledge-base/` | `paths.kb_dir` | **是** |
| `knowledge-base/索引/` | `paths.kb_index_dir` | **是** |

环境变量：

- `TMFKB_ROOT`：项目根；
- `TMFKB_DATA_DIR`：数据目录，优先级高于 `app.yaml` 的 `paths.data_dir`；
- `TMFKB_CONFIG_DIR`：配置目录，优先级高于默认 `config/`；
- `TMFKB_PYTHON`：`bin/tmfkb` 启动器用哪个 Python。

`paths.ensure()` 会创建缺失的目录（幂等）；`doctor` 的 `paths` 检查还会实际写一个
探针文件，确认目录**可写**而不只是存在。
