# 头字段字典（md_schema 2）

每篇 Markdown 开头是一段 YAML front matter。这份文档逐字段说明：
它是什么、从哪来、什么时候为空、怎么用。

约定：
- `md_schema` 是字段结构版本。**字段增删改必须递增它**，方便以后迁移。
- 空值统一写 `null`（列表写 `[]`），不写空字符串。
- 时间一律 ISO 8601（`2026-12-02` 或 `2026-12-02T10:00:00+08:00`）。
- `id` 形如 `fgk/c5237365`：前半是来源 key，后半是站点文档号。

## 1. 身份与来源

| 字段 | 类型 | 来源 | 说明 |
| --- | --- | --- | --- |
| `md_schema` | int | 程序 | 当前为 `2` |
| `id` | str | 抓取 | 全局唯一，等于记录里的 `doc_key` |
| `title` | str | 页面 | 官方标题；列表标题与详情标题不一致时进复核 |
| `source` | str | 配置 | 中文站点名：国家税务总局 / 国家外汇管理局 |
| `source_key` | str | 配置 | `fgk` / `safe` |
| `source_url` | str | 页面 | 原始页面地址（https），任何字段都能回官网核对 |
| `fetched_at` | str | 抓取 | 该条记录第一次被抓到的时间；内容没变不会刷新 |
| `content_sha256` | str | 抓取 | 列表阶段原始内容指纹，用于判断「这条有没有变」 |
| `md_path` | str | 渲染 | 相对 `knowledge-base/` 的路径 |

## 2. 效力状态（合规判断的核心，务必连着看）

| 字段 | 类型 | 取值 / 来源 |
| --- | --- | --- |
| `status` | str | `现行有效` / `已修改` / `部分失效` / `尚未生效` / `已废止` / `未知` |
| `status_basis` | str | `官方标注` / `官方标注（标题）` / `第三方标注` / `依据废止文件推定` / `未发现废止文件推定` |
| `status_as_of` | str | 状态基准日（YYYY-MM-DD），表示「截至这天是这个状态」 |
| `effective_date` | str? | 生效日期，从正文「自 X 年 X 月 X 日起施行」抽取 |
| `expire_date` | str? | 失效日期：官方标注，或废止文件的生效日 |
| `repealed_by` | str? | 废止它的文件 `id` |
| `amended_by` | list[str] | 修改它的文件 `id` 列表 |
| `changes` | list[dict] | 变更沿革，见下 |

推导顺序（`src/tmfkb/status.py`）：

1. 详情页有官方状态 → 直接用，`status_basis: 官方标注`（总局详情页有「全文有效/全文废止」）。
1.5 标题前带「（已废止）」「（已失效）」标记 → `已废止`，`status_basis: 官方标注（标题）`。
2. 库里另一篇文件废止了它 → `已废止`，`status_basis: 依据废止文件推定`，`expire_date` 取废止文件的生效日。
3. `effective_date` 晚于今天 → `尚未生效`。
4. 其余 → `现行有效`，`status_basis: 未发现废止文件推定`，`status_as_of` = 当天。

`已修改` 表示官方标注「正文被后续文件改过」，此时正文**不是**最新版本，
需要结合 `amended_by` 与 `changes` 找到修改文件。

**为什么一定要看 `status_basis`**：只有第 1 种是官方结论。第 2、4 种是程序根据
「知识库里有没有废止/修改它的文件」推出来的，属于「我们没发现反证」，不等于官方认定。
外汇局页面根本不提供状态字段，全部是推定。
会计文库（`myq`）是第三方整理站，它自己标的「现行有效」只能算 `第三方标注`。

`changes` 每项：

```yaml
changes:
  - date: 2023-01-01          # 依据文件的生效日或成文日，可能为空
    event: 废止                # 废止 / 修改
    by: fgk/c5246528          # 依据文件的 id
    by_title: 国家税务总局关于公布…的公告
    evidence: 全文废止。参见：《…公告》（…2023年第8号）
```

## 3. 效力层级与分类

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `level` | str | 法律 / 行政法规 / 国务院文件 / 部门规章 / 规范性文件 / 工作通知 / 会计资料 / 其他 |
| `level_basis` | str | `官方标注`（总局 label）/ `规则推定`（外汇局） |
| `doc_type` | str? | 文种：法律、条例、令、公告、通知、批复、函、办法…… |
| `category` | str?（内部字段） | 站点自己的分类，不进 front matter |
| `tax_types` | list[str] | 业务领域标签，最多 3 个：增值税、企业所得税、跨境资金…… |
| `region` | str | 适用范围，当前统一 `全国` |

总局的 8 个 `label` 映射到 7 个层级：

| 总局 label | 层级 |
| --- | --- |
| 法律 | 法律 |
| 行政法规 | 行政法规 |
| 国务院文件 | 国务院文件 |
| 税务部门规章 | 部门规章 |
| 税务规范性文件 / 财税文件 | 规范性文件 |
| 工作通知 | 工作通知 |
| 其他文件 | 其他 |

外汇局没有层级字段，按顺序推：题名含「条例」→行政法规；文号含「令」→部门规章；
文种是办法/规定/实施细则→部门规章；题名以「法」结尾→法律；其余→规范性文件。

## 4. 文本与结构

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `doc_no` | str? | 文号原文，如 `国家税务总局公告2026年第8号` |
| `doc_no_norm` | str? | 归一化文号（全角转半角、统一括号），用于跨源判重 |
| `issuing_orgs` | list[str] | 发布机关，联合发文有多个 |
| `issue_date` | str? | 成文日期 |
| `summary` | str? | 抽取式摘要：正文前几句（去掉了主送机关） |
| `article_count` | int | 切出的条文数；0 表示这篇没有「第 N 条」结构 |
| `body_chars` | int | 正文字数 |
| `attachments` | list[dict] | 附件：`{name, url, ext, md_path, csv_paths, extracted, method, catalog_entries}` |
| `warnings` | list[str] | 抽取提示，如「未找到文号」「正文过短」 |
| `quality` | float | 质量分 0~1（元数据 45% + 正文 35% + 标题一致性 20%） |
| `review` | bool | 质量分低于 0.7 时为 true，进人工复核队列 |

## 5. 条文级双向索引

`cites`（本文引用别人）与 `cited_by`（别人引用本文）严格对称：
A 的 `cites` 里有一条指向 B 第 22 条，B 的 `cited_by` 里就一定有对应的 A 那条。

```yaml
cites:
  - to: fgk/c5192946                  # 目标文件 id
    to_title: 中华人民共和国税收征收管理法
    article: 22                       # 目标条文序号
    from_article: 3                   # 本文第 3 条引用的；null = 全文引用
    kind: 引用                        # 引用 / 释义 / 依据
    quote: 《税收征收管理法》第二十二条……
cited_by:
  - from: fgk/c5246349
    from_title: 中华人民共和国增值税法实施条例
    from_article: 3
    article: 22
    kind: 释义
    quote: 本条例第三条所称……
```

- `kind=释义`：原文出现「所称」「是指」，通常是「某法某条的专业名词解释」。
- `kind=依据`：原文在引用前有「根据/依据/依照/按照」。
- `kind=引用`：其余引用。
- 解析不到目标文件的引用**不建边**，只进 `data/reviews/unresolved_refs.jsonl`
  和 `索引/条文引用.md` 的「未解析引用 Top 30」，等补 `config/aliases.yaml`。

正文里对应的是 `<a id="art-N"></a>` 锚点；链接形如
`[《X》第二十二条](../法律/xxx.md#art-22)`。

## 5.1 附件与废止清单

`attachments[].md_path` 指向 `knowledge-base/附件/` 下提取后的 Markdown；
`attachments[].csv_paths` 是 xls/xlsx 导出的 CSV（同样相对 `knowledge-base/`）；
`extracted=false` 表示没提取到可读内容（扫描件、压缩包、缺转换器），
正文里会明确写「需人工查阅」。

`repeal_entries` 只出现在**发布废止目录的公告**上，每条是一条清单记录：

```yaml
- attachment_index: 1
  attachment_name: 全文失效废止的税收规范性文件目录.xls
  row: 4
  title: 国家税务总局关于调整税收征管范围的通知
  doc_no: 国税发〔1996〕37号
  scope: 全文废止
  kind: full                 # full / partial
  articles: []               # 部分废止时是被废止的条号
  target_key: fgk/c5195088   # 回连到的库内文件；null = 未回连
  target_title: ...
  match: doc_no              # doc_no / title / none
  confidence: 0.98
```

被废止的文件会在自己的 `changes` 里多一条 `event: 废止 / 部分废止`，
`evidence` 写明「《公告》附件《目录》第 N 行」，可一直追溯到附件原文。
`status_basis` 仍是「依据废止文件推定」——附件清单不改变推定性质，
只是把证据链补完整。

## 5.2 索引里的相对路径

`knowledge-base/索引/*.csv` 里的路径统一给两种：

| 列 | 含义 |
| --- | --- |
| `md_path` | 相对 **knowledge-base/** 的路径，如 `国家税务总局/规范性文件/a.md` |
| `md_link` | 相对 **索引目录** 的路径，如 `../国家税务总局/规范性文件/a.md` |

Agent 打开 `索引/全部文件.csv` 时，按 CSV 所在目录解析 `md_link` 就能直接找到文件；
`md_path` 留给需要以知识库根为基准的脚本。附件索引另有 `csv_links`，废止清单/条文引用
另有 `from_md_link`、`target_md_link`。

## 6. 结构版本与扩展

新增字段的完整步骤：

1. `analyze.py` 里把值写进记录；
2. `render/markdown.py` 的 `_front_matter()` 输出；
3. `index.py` + `db.py` 增加对应列；
4. `verify.py` 的 `REQUIRED_KEYS` / `compare()` 增加校验；
5. `MD_SCHEMA` 加 1，并在本文档加一行。

只加字段、不改语义时，旧文件仍可读；改了字段含义（比如 `status` 的取值集合）
就必须加版本号并写迁移说明。
