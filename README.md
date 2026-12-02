# TMF 政策法规知识库（tmfkb）

把税务、外汇的政策法规抓下来，做成**结构化 Markdown + SQLite 索引**，全程纯规则、不调用任何付费模型。

开发文档：[../docs/tmf-kb-dev-spec.md](../docs/tmf-kb-dev-spec.md)（v0.2 纯规则版）

---

## 现在能做什么

```bash
./bin/tmfkb doctor                          # 环境自检（离线）
./bin/tmfkb doctor --network                # 顺带探测三个数据源
./bin/tmfkb crawl --source safe --pages 1    # 抓外汇局第 1 页（20 条）
./bin/tmfkb crawl --source safe --limit 5    # 只抓 5 条
./bin/tmfkb crawl --source safe --offline    # 不联网，用本地快照重新解析
./bin/tmfkb render --source safe             # 渲染成 data/md/ 下的 Markdown
./bin/tmfkb crawl --source fgk --pages 1     # 总局政策法规库（JSON 接口）
./bin/tmfkb crawl --source sh_was --pages 1  # 上海税局（POST XML + 详情页）
./bin/tmfkb index                            # 索引所有已抓的数据源
./bin/tmfkb search 资金池                     # 跨源中文检索
./bin/tmfkb analyze                          # 规则抽取 + 关系 + 质量分
./bin/tmfkb update                           # 一条命令跑完增量更新全流程
./bin/tmfkb verify                           # 核对记录 / Markdown / 索引库 / 目录
```

`crawl` 把页面原样存进 `data/raw/`、解析结果写进 `data/records/safe.jsonl`；
`render` 再把记录变成人可以直接读的 Markdown，并生成总目录 CSV。

---

## 进度

| 步骤 | 内容 | 状态 |
| --- | --- | --- |
| 第 1 步 | 项目骨架、配置与校验、`doctor` 六类自检 | 完成，8 项全过 |
| 第 2 步 | 外汇局适配器：列表 → 详情 → 落盘 → 解析 → JSONL | 完成，实抓 20 条零失败，118 测试 |
| 第 3 步 | Markdown 交付物：front matter + 正文转 MD + 目录索引 | 完成，20 篇，143 测试 |
| 第 4 步 | SQLite 索引 + FTS5 中文检索 | 完成，20 篇入库，192 测试 |
| 第 5 步 | 总局 `fgk` 适配器（JSON 接口，不抓详情页） | 完成 |
| 第 6 步 | 上海 `sh_was` 适配器（POST XML + 详情页） | 完成，三源合计 45 篇 |
| 第 7–9 步 | 规则抽取 / 关系 / 增量更新 / 一致性核对 | 完成，335 测试 |
| 全量 | 三源全量抓取与交付 | **完成：11,155 篇 · 18,361 关系 · 四方一致** |

第 1 步为什么不直接抓数据、第 2 步为什么不直接上 SQLite：先让链路每一段都可见、可验证，再叠功能。现在这条链路是「一个真实页面 → 一条结构化记录」，改坏了一眼能看出来。

---

## 快速开始

需要 Python ≥ 3.9，推荐 3.11 / 3.12。

```bash
unzip tmf-kb-step1.zip && cd tmf-kb
python3 -m venv .venv
.venv/bin/pip install PyYAML requests beautifulsoup4 lxml
./bin/tmfkb doctor
```

`bin/tmfkb` 会把 `src/` 挂到 `PYTHONPATH` 再执行，不需要 `pip install -e .`，也不会改动你的 Python 环境。

---

## 实跑输出

```
$ ./bin/tmfkb crawl --source safe --pages 1
国家外汇管理局 · 政策法规（safe_html）· 增量 · 最多 1 页 · 水位线 2026-09-29
[  1] 外汇领域行刑反向衔接工作指引 · 2026-09-29 · 无文号 · 2378 字 · cache
[  2] 中国人民银行 国家外汇管理局关于跨国公司… · 2026-08-14 · 文号 银发〔2026〕163号 · 8240 字 · 2 附件 · HTTP
[  3] 现行有效外汇管理主要法规目录（截至2026年… · 2026-08-05 · 无文号 · 38 字 · 1 附件 · HTTP
...
[ 20] 国家外汇管理局关于印发《银行外汇业务尽职… · 2024-12-27 · 文号 汇发〔2024〕33号 · 306 字 · 1 附件 · HTTP

完成：列表 1/1 页 · 条目 20 · 抓取 17 · 缓存 3 · 增量跳过 0 · 变更 0 · 跳过 0 · 失败 0 · 用时 41.2s
记录：新增 17 · 更新 0 · 合计 20 → data/records/safe.jsonl
```

`列表 28/40 页` 是常态：`--pages` 是上限不是指令，翻到底就停（见设计决定 ⑦）。

再跑一次 `--offline`：0 个请求、0.1 秒、新增 0 更新 0 —— 同样的输入必须得到逐字节相同的输出。

---

## 目录结构

```
tmf-kb/
├── bin/tmfkb                   免安装启动器
├── config/
│   ├── app.yaml                路径、UA、超时、限速、重试、代理
│   └── sources.yaml            三个数据源（含实测参数与结论）
├── src/tmfkb/
│   ├── cli.py                  子命令分发
│   ├── config.py               YAML 加载 + 严格校验
│   ├── paths.py                项目根与目录约定
│   ├── net.py                  限速、重试、编码识别、体积上限
│   ├── store.py                原始页面落盘 + JSONL 合并
│   ├── db.py                   SQLite 结构、连接、版本检查
│   ├── index.py                记录 → document / FTS5
│   ├── search.py               检索、bm25 排序、片段
│   ├── tokenize.py             jieba 中文分词
│   ├── analyze.py              规则抽取编排 + 质量分 + 复核队列
│   ├── relations.py            文档关系解析（含 same_doc）
│   ├── state.py                水位线、变更事件、失效计数
│   ├── doctor.py               环境自检
│   ├── verify.py               交付物四方一致性核对
│   ├── stats.py                语料体检
│   ├── crawl.py                编排：列表 → 详情 → 解析 → 落盘
│   ├── adapters/
│   │   ├── base.py             ListItem / ParsedDoc / Adapter
│   │   ├── safe.py             外汇局（静态 HTML）
│   │   ├── fgk.py              总局（JSON 接口，列表即全文）
│   │   ├── sh_was.py           上海（POST XML + 详情页）
│   │   └── __init__.py         适配器注册表
│   ├── extract/
│   │   ├── text.py             文本清洗
│   │   ├── structure.py        HTML → 块（标题/段落/列表/表格）
│   │   └── rules.py            文号识别与归一化
│   └── render/
│       └── markdown.py         记录 → Markdown 交付物
├── tests/                      335 条用例
│   └── fixtures/safe/          真实页面快照
└── data/                       运行期生成，已 gitignore
    ├── raw/safe/2026/0814/27781.html    原始页面，一字不改
    ├── raw/safe/lists/index.html        列表页快照
    ├── records/safe.jsonl               结构化记录
    └── md/2026/*.md                     Markdown 交付物
       └── _catalog/documents.csv        总目录索引
```

---

## 数据长什么样

### 原始页面

```
data/raw/safe/2026/0814/27781.html
data/raw/safe/lists/index.html          # 列表页也存，--offline 才能真的不联网
```

原样保存，不美化不改写。解析规则改坏时可以直接回滚重跑，不用再请求对方站点。

### Markdown 交付物（`data/md/{年}/{日期}_{文号}_{标题}.md`）

```markdown
---
md_schema: 1
doc_key: safe/27781
title: 中国人民银行 国家外汇管理局关于跨国公司本外币跨境资金集中运营业务有关事宜的通知
doc_no: 银发〔2026〕163号
doc_no_norm: 银发(2026)163号
issue_date: '2026-08-14'
year: '2026'
issuing_orgs:
- 中国人民银行
source_host: www.safe.gov.cn
source_url: https://www.safe.gov.cn/safe/2026/0814/27781.html
attachments: …
warnings: []
---

# 中国人民银行 国家外汇管理局关于跨国公司…

中国人民银行上海总部，各省、自治区、直辖市及计划单列市分行；…

## 附件
- [跨国公司本外币跨境资金集中运营业务办理确认书](…)（wps）

---
> 本文档由 tmfkb 从官方页面自动转换，正文未经编辑。
```

三个消费者同时满足：人能直接读、git 能 diff（改一个字只多一行）、程序能解析（YAML 可直接读）。

`data/md/_catalog/documents.csv` 是总目录：一行一篇，含文号、日期、路径、附件数、警告，可以直接丢进 Excel 做清单核对。

**文件名规则**：`{发布日期}_{归一化文号}_{标题}.md`。多部委联合公告的文号有四十多个字（「中国人民银行工业和信息化部…公告(2026)第9号」），文件名里会压成「公告(2026)第9号」，避免长到没法看；整体按 UTF-8 字节截断，不会切坏汉字。

### 检索库（`data/tmfkb.sqlite3`）

三张表：

| 表 | 内容 |
| --- | --- |
| `document` | 一行一篇：文号、日期、机构、正文原文、MD 路径、内容指纹 |
| `attachment` | 附件，一对多 |
| `document_fts` | FTS5 全文索引，存 jieba 切好的词串 |

### 结构化记录（`data/records/safe.jsonl`，一行一条）

```json
{
  "doc_key": "safe/27781",
  "doc_id": "27781",
  "source": "safe",
  "url": "https://www.safe.gov.cn/safe/2026/0814/27781.html",
  "title": "中国人民银行 国家外汇管理局关于跨国公司本外币跨境资金集中运营业务有关事宜的通知",
  "list_title": "……（列表页上的标题，用于比对）",
  "doc_no": "银发〔2026〕163号",
  "doc_no_norm": "银发(2026)163号",
  "issue_date": "2026-08-14",
  "orgs": ["中国人民银行"],
  "category": "通知 资本项目管理 各类社会公众",
  "index_no": "000014453-2026-00596",
  "body_chars": 8240,
  "attachments": [
    {"name": "跨国公司本外币跨境资金集中运营业务办理确认书", "url": "https://…wps", "ext": "wps"}
  ],
  "raw_path": "data/raw/safe/2026/0814/27781.html",
  "content_sha256": "a52d701c…",
  "fetched_at": "2026-11-21T12:35:50+08:00",
  "warnings": []
}
```

| 字段 | 说明 |
| --- | --- |
| `doc_key` | `{源}/{页面 id}`，JSONL 的合并键，重复跑不会产生重复条目 |
| `doc_no` / `doc_no_norm` | 原文照抄 / 归一化后用于跨源去重 |
| `issue_date` | 元数据优先，缺失时退回列表页日期 |
| `orgs` | 发文单位，按空格、顿号、分号拆分 |
| `attachments` | 正文里的附件链接（pdf/doc/docx/xls/xlsx/wps 等） |
| `content_sha256` | 页面指纹，用于判断内容有没有变 |
| `warnings` | 抽取过程中的可疑点，第 7 步质检的输入 |

**文号有三条兜底路径**：元数据 → 标题 → 正文开头。实测中有一批公告的元数据 `#wh` 是空的，文号只写在标题里（如「中国人民银行令〔2025〕第13号（…）」），只读元数据会漏掉。

---

## 配置

### `config/app.yaml`

| 字段 | 含义 | 约束 |
| --- | --- | --- |
| `paths.data_dir` | 数据根目录，相对项目根 | 必填 |
| `paths.db_path` | SQLite 位置，**不写就跟随 data_dir** | 可选 |
| `http.user_agent` | 对端看到的身份 | 必须含 `tmfkb/` 前缀 |
| `http.timeout_connect` / `timeout_read` | 连接 / 读取超时（秒） | 1–120 / 1–300 |
| `http.min_interval_seconds` | 同域名两次请求最小间隔 | **≥ 2.0**（0.5 QPS 硬下限） |
| `http.max_retries` | 重试次数（不含首次） | 0–10 |
| `http.backoff_base` | 退避基数，等待 = base^n | > 1.0 |
| `http.max_page_bytes` | 单页体积上限 | 64 KiB – 64 MiB |
| `http.proxy` | 代理。留空 = 读 `HTTPS_PROXY` 环境变量 | 可空，或 `http://host:port` |

环境变量覆盖：`TMFKB_ROOT`、`TMFKB_CONFIG_DIR`、`TMFKB_DATA_DIR`。

### `config/sources.yaml`

| adapter | 追加必填 | 用途 |
| --- | --- | --- |
| `fgk_json` | `api_url` + `params.siteCode`、`column`、`orderBy`、`indexCode` | 总局政策法规库 JSON 接口 |
| `sh_was` | `list_url` + `api_url` + `params.channelid` | 上海税局 WAS 接口（POST 返 XML） |
| `safe_html` | `list_url` | 外汇局静态 HTML 列表页 |

三个 URL 分工：`base_url` 站点根（校验同源）、`list_url` 给人看的栏目页、`api_url` 机器实际调用的接口、`probe_url` 自检探活。

### 三个源长得完全不一样

| | 外汇局 `safe` | 总局 `fgk` | 上海 `sh_was` |
| --- | --- | --- | --- |
| 列表 | 静态 HTML，28 页 | JSON 检索接口，493 页可达 | POST 表单返 XML，378 页 |
| 每页 | 20 条 | 10 条 | 15 条 |
| 正文 | 详情页 HTML | **接口直接返回全文** | 详情页 HTML |
| 附件 | 正文里的链接 | `appendix` 数组 | **藏在 `<script>` 变量里** |
| 效力状态 | 无 | 无 | 「状态：全文有效 / 尚未生效」 |
| 请求量 | 每篇 1 次 | 每页 1 次（5 倍差距） | 每篇 1 次 |

适配器的关键抽象是 `load_document()`：默认抓详情页，但**总局直接返回列表里已有的 JSON**。不这样做，5000 篇文件就得多发 5000 次请求——按 0.5 QPS 算是 2.7 小时的纯浪费。

**踩过的两个坑：**

1. **总局所有详情页都叫 `content.html`**（`…/c5252024/content.html`），一开始拿文件名当文档 id，10 条记录全挤成 1 条。现在遇到 `content/index/detail` 这类通用名会往前退一段取栏目 id。
2. **上海附件是 JS 拼的**：`var fileName='<a href="./P0….doc">名称</a>'`，静态 HTML 里根本没有 `<a>` 标签，直接找链接会漏。

### 三源实测参数速查（2026-11）

| 源 | 接口 | 关键参数 | 规模 | 备注 |
| --- | --- | --- | --- | --- |
| 总局 `fgk` | `GET /search5/search/s` | `siteCode=bm29000002`、`column=政策法规`、`orderBy=5`、`indexCode=1` | 4975 条 / 493 页可达 | 每页固定 10 条；返回体已含全文与附件 |
| 上海 `sh_was` | `POST /was5/web/search` | `channelid=123952`、`prepage=15` | 5668 条 / 378 页 | 是全库不是单栏目；税种看 URL 第 4 段 |
| 外汇局 `safe` | `GET /safe/zcfg/index.html` | 翻页 `index_N.html`（N=2…28） | 28 页 | 静态 HTML，最简单 |

---

## 检索

```bash
./bin/tmfkb index --source safe      # 建库（重复跑只处理变过的文档）
./bin/tmfkb search 资金池             # 中文检索
./bin/tmfkb search 境外贷款 --limit 3 --score
./bin/tmfkb search 跨境 电商 --json   # JSON 输出，给脚本用
```

```
共 4 篇，显示 2 篇（全部匹配：资金 池）

 1. 中国人民银行 国家外汇管理局关于跨国公司本外币一体化资金池业务有关事宜的通知
    2025-12-26 · 银发〔2025〕251号 · safe
    …区试点经验的基础上，决定在全国范围内推广跨国公司本外币一体化«资金»«池»业务…
    data/md/2025/2025-12-26_银发(2025)251号_….md
```

**为什么不能直接上 FTS5。** FTS5 没有中文分词器，`unicode61` 会把一整串汉字当成一个 token，搜「资金池」永远搜不到「资金池业务」。所以入库前先用 jieba 切成「跨国公司 本外币 跨境 资金 …」，查询时用同一套切法——两边不一致就会「明明有却搜不到」。

**检索策略。**

| 情况 | 行为 |
| --- | --- |
| 多个词 | 先要求全部命中（AND） |
| AND 无结果，且词数 ≤ 3 | 放宽为任一命中（OR） |
| 词数 > 3 且无结果 | 不放宽，直接返回空 |
| 标题命中 | bm25 权重 10 : 1，排在正文顺带提及之前 |

为什么词多时不放宽：「完全不存在的词xyz」会被切成 4 个词，任一匹配等于把整个库捞出来，比搜不到更糟。

**片段**不是 FTS5 的 `snippet()` 直接给的（那出来是分词后带空格的串），而是拿原文 `body` 定位、挑一个「覆盖命中词最多」的窗口——搜「资金池」时能框住「资金…池」连读的那一句。

---

## 规则抽取（第 7 步）

`tmfkb analyze` 不改原始页面，只重算记录里的派生字段，所以可以反复跑：

| 字段 | 怎么来 | 例子 |
| --- | --- | --- |
| `doc_type` | 文号优先，其次标题结尾 | 「关于…的通知」→ 通知 |
| `effective_date` | `自2026年12月1日起施行` | 2026-12-01 |
| `basis` | `根据《X》…制定本公告` | 中华人民共和国增值税法 |
| `changes` | `予以废止` / `将《X》第N条修改为` | 废止 / 修改 |
| `keywords` | jieba TF-IDF 前 10 个 | 资金、企业、跨境… |
| `summary` | 跳过「各省、自治区…：」后取前两句 | 为进一步便利… |

**质量分**（开发文档 §8.4）：

```
0.4 × 字段完整度 + 0.3 × 正则命中率 + 0.2 × 列表页一致性 + 0.1 × 正文长度
```

低于 **0.7** 进复核队列 `data/reviews/queue.jsonl`，并写明原因：

```json
{"doc_key": "safe/27766", "score": 0.522,
 "reasons": ["缺少文号", "正文过短（38 字，可能是附件页）"]}
```

全量 11,155 篇平均 **0.82**，1,130 篇（10.1%）进复核队列——绝大多数是“没有文号”（法律、名录、表单）或“正文只有附件”，不是抽取失败。

---

## 关系（第 8 步）

```bash
tmfkb analyze    # 重算关系
```

| 类型 | 触发条件 | 置信度 |
| --- | --- | --- |
| `implements` | 「根据《X》…制定本Y」 | 0.95 |
| `references` | 正文引用《X》且 X 在库里 | 0.9 |
| `repeals` | 「《X》予以废止」 | 0.85 |
| `amends` | 「将《X》第N条修改为」 | 0.9 |
| `same_doc` | 文号相同（跨源重复） | 1.0 |

**原则：宁可缺边，不可错边。** 所有边必须解析到库内真实文档；解析不到就记进 `unresolved_refs`，绝不凭相似度猜。标题匹配分两档：完全相同才给 0.9，唯一包含匹配（引用常省略「关于发布…的通知」这类前后缀）打 0.85 折扣，并限制「短串 ≥ 8 字、长度比 ≥ 0.5」，防止「裁量基准」四个字乱连。

当前库里 **3 条边**：

```
sh_was/t481411  same_doc    → fgk/c5252024   （财政部 税务总局公告2026年第25号）
sh_was/t481487  same_doc    → fgk/c5252167   （农业农村部等五部门公告第1048号）
sh_was/t481485  references  → sh_was/t481488 （代扣代缴增值税申报公告 → 管理办法）
```

全量后关系涨到 **18,361 条**，其中 `same_doc` 2,929 条（同一份文件在多个源各挂一次，按文号识别）。但被引用的《增值税法》《税收征管法》这类上位法**还没进库**，所以 `implements` 只有 3,244 条——关系引擎是好的，缺的是被引用的法律本身，这也是下一步最该补的数据。

---

## 增量更新（第 9 步）

```bash
./bin/tmfkb update        # 抓取 → 分析 → 渲染 → 索引，一条命令
```

| 机制 | 行为 |
| --- | --- |
| 水位线 | 每个源记 `state/{source}.json` 里的最大发布日期 |
| 增量抓取 | `--incremental` 跳过早于水位线的条目，连续 30 条旧内容就提前收工 |
| 变更事件 | 内容指纹变了，往 `state/events.jsonl` 追加一条 `updated` |
| 失效判定 | 连续 3 次抓不到才标 `gone`（一次 404 可能只是抖动） |

实测：第二次 `update` 时三个源分别只处理最新 1 条，其余 19/29/30 条直接增量跳过，0 个请求、0.1 秒完成。

---

## 交付物核对（`verify`）

改过渲染器、重建过索引之后，最怕的是「文件生成了，但内容和库里对不上」——
五千篇里错三篇，肉眼永远查不出来。`verify` 把四方拉齐了比：

```bash
./bin/tmfkb verify              # 全库
./bin/tmfkb verify --source fgk  # 只看一个源
```

```
交付物核对

源            记录  Markdown      DB   问题
fgk        4928      4928    4928   无
safe        559       559     559   无

结论：2 个源、5487 篇，四方一致。
```

| 核对什么 | 不一致时说明 |
| --- | --- |
| 记录 → Markdown | 记录有 `md_path`，文件却不存在（没跑 render，或文件被删） |
| Markdown front matter | 解析不了 / 缺字段 / `title`、`doc_no`、`issue_date`、`content_sha256` 与记录不一致 |
| Markdown → 记录 | 磁盘上有、记录里没有：孤儿文件，会误导人工查证 |
| 记录 → 索引库 | `doc_key` 集合不一致，或 `indexed_sha` 与记录的指纹不一致（内容变了没重建索引） |
| 记录 → 目录 CSV | 行数不对、有缺行、有多余行 |

只读，不改任何文件；退出码 0 = 一致，1 = 有不一致（列出前 8 处）。

---

## 报错长什么样

配置写错时不会抛 traceback，而是指名道姓：

```
$ ./bin/tmfkb doctor
  [FAIL] config  配置加载失败（详见下方）

── 错误详情 ─────────────────────────────────────────
  config/sources.yaml: sources[2]: 出现未知字段 list_urll（允许的字段：adapter, api_url, base_url, ...）
```

再比如把限速调快：

```
config/app.yaml: http.min_interval_seconds 不得小于 2.0，当前是 0.2
```

抓取阶段：单条失败只记一笔，不中断整批。

```
[ 7] 失败：HTTP 404：https://www.safe.gov.cn/safe/2024/0101/12345.html
完成：条目 20 · 抓取 19 · 缓存 0 · 跳过 0 · 失败 1 · 用时 41.2s
```

---

## 测试

```bash
.venv/bin/python -m pytest -q     # 335 passed
```

| 文件 | 测什么 |
| --- | --- |
| `test_config.py` | 配置校验：key 重复、缺字段、http 明文、跨域、限速越界… |
| `test_paths.py` | 项目根查找、目录创建幂等 |
| `test_doctor.py` | 自检退出码 0/2、网络默认跳过 |
| `test_net.py` | 编码识别（utf-8/gb18030）、限速节流、重试、体积上限 |
| `test_text.py` | 隐形字符清洗、全角空格、表格型正文 |
| `test_rules.py` | 三种文号形态的识别与归一化 |
| `test_safe_adapter.py` | 真实页面夹具的字段抽取 |
| `test_store.py` | 路径规则、JSONL 合并幂等性 |
| `test_crawl.py` | 端到端：落盘、离线重跑零请求、单条失败不中断 |
| `test_structure.py` | HTML → 块：标题层级、列表、表格、嵌套去重 |
| `test_markdown.py` | front matter 合法 YAML、表格转 MD、附件、文件名规则、渲染幂等 |
| `test_tokenize.py` | 中文分词、停用词、查询与正文切法一致 |
| `test_db.py` | 建表、版本检查、重建、WAL |
| `test_index.py` | 入库、附件、增量跳过、指纹变化重建、md_path 同步 |
| `test_search.py` | AND/OR 策略、标题权重、片段选取、JSON 输出 |
| `test_fgk_adapter.py` | 总局 JSON 解析、全角空格分段、无年份文号 |
| `test_sh_was_adapter.py` | WAS XML 解析、状态字段、脚本里的附件 |
| `test_fields.py` | 关键词、摘要（跳过发文对象）、生效日期、依据、废止/修改 |
| `test_relations.py` | 完全匹配 / 唯一包含匹配 / 简称拒绝 / same_doc 指向 |
| `test_analyze.py` | 质量分公式、缺字段扣分、复核队列 |
| `test_state.py` | 水位线持久化、失败计数、变更事件追加 |

---

## 几个设计决定

**① 有缓存就不联网。** 原始页面与列表页都存本地，`--offline` 一个请求都不发。改解析规则时反复重跑，既不打扰对方站点，也不用等 40 秒。

**② 幂等。** 同样的输入跑两次，`data/records/*.jsonl` 逐字节相同（`fetched_at` 不参与比较）。这是后面做增量更新和变更审计的前提——否则「这次到底改了什么」永远说不清。

**③ 单条失败不中断。** 20 条里挂 1 条，另外 19 条照常入库，失败明细列在最后。整批回滚对知识库没有意义。

**④ 限速下限写死在代码里。** 2.0 秒是 0.5 QPS，可以调大不能调小。不做任何反爬绕过。

**⑤ 正文抽取要认表格。** 只取 `<p>` 会让「法规目录」这类纯表格页面的正文变成空字符串——页面明明有内容，库里却是空的，这种静默丢数据最难发现。

**⑥ 抽不出来就留警告，不瞎编。** 没有文号就记 `null` + `warnings`，不从标题里硬凑一个。第 7 步质检会把这些挑出来人工看。

**⑦ 翻到底就停，不把「末页 404」当失败。** 三个站对「超出末页」的反应不一样：总局返回空 JSON、上海返回空 XML、外管局直接 404。前两种天然被「空页即结束」兜住，第三种以前会让整轮抓取在**已经抓完所有内容之后**崩掉——前几条还在待落盘队列里，等于白跑一遍。现在 `page > 1` 的 404 视为正常收尾，第 1 页 404 仍然报错（那是地址写错了）。`--pages` 传大不致命，站点加页也不用改命令。

---

## 九步走完了，接下来做什么

M1 的功能链路已经闭合：**抓取 → 解析 → 规则抽取 → 关系 → Markdown → 索引 → 检索 → 增量更新**。

真正把它用起来，还差三件事，按优先级：

| # | 事项 | 为什么重要 |
| --- | --- | --- |
| 1 | ~~**把总量抓下来**：fgk 493 页 / 上海 378 页~~ ✅ 已完成：11,155 篇 | 全量压测暴露了 3 个“日志显示成功、数据其实少了”的 bug，都已修 |
| 2 | **补上位法**：《增值税法》《实施条例》等 | 关系现在还建不起来，就是因为被引用的法不在库里 |
| 3 | **条款级对齐**：显式引用自动、隐式候选人工 | 开发文档 §9.3 的核心价值，需要第 1 项的数据量才有意义 |

再往后是 M2 的 OCR（扫描版 PDF）、机构/税种词表、内网部署。
