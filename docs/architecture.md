# 架构与读代码路线

这份文档回答两个问题：数据是怎么流的；接手的人按什么顺序读代码最省力。

## 一、数据流

```
官方页面                      data/raw/                  data/records/          knowledge-base/
─────────                    ─────────                  ────────────           ───────────────
列表 JSON/HTML  ──抓取──▶  {来源}/{年}/{月日}/…    ──解析──▶  {来源}.jsonl   ──渲染──▶  {站点}/{层级}/*.md
详情页 HTML    ──抓取──▶  {id}.detail.html                          │                        │
                                                                   │ 分析（条文/引用/状态）  │
                                                                   ▼                        ▼
                                                          SQLite 账本 data/tmfkb.sqlite3   索引/六件套
```

一条记录的旅程：

1. **crawl**：列表页给出条目的 URL 与标题；`load_document()` 存下列表阶段的原始文本
   （总局是 JSON，外汇局是 HTML）；如果适配器 `wants_detail()`，再抓一次详情页存
   `{id}.detail.html`。记录合并进 `data/records/<source>.jsonl`。
2. **analyze**（离线，可反复重跑）：从详情页（没有就用列表页）取正文块 →
   切条文 → 抽字段（文种/生效日/依据/废止）→ 建文档级关系 → 解析条文引用 →
   推导效力状态 → 算质量分。
3. **render**：把记录渲染成 Markdown。只重写内容变了的文件。
4. **catalog / index**：catalog 生成 `索引/` 下的导航文件；
   index 把记录投影进 SQLite（不是检索库，是账本 + 关系图）。

## 二、模块地图（按职责，不按字母）

| 模块 | 职责 | 谁调用它 |
| --- | --- | --- |
| `paths.py` | 项目根、各目录在哪 | 所有模块 |
| `attachments/` | 附件下载、提取、废止清单解析、附件 Markdown | `analyze` / `render` / `update` |
| `config.py` | 读 `app.yaml` / `sources.yaml` / `aliases.yaml` 并校验 | `cli`、`doctor` |
| `net.py` | 限速、重试、编码、单页体积上限 | 适配器 |
| `store.py` | 原始页面落盘、JSONL 记录合并 | crawl、analyze、render |
| `state.py` | 水位线、缺失计数、变更事件 | crawl、update |
| `adapters/base.py` | 适配器接口（列表/详情/解析） | 适配器子类 |
| `adapters/fgk.py` | 总局：列表 JSON + 详情页 | crawl |
| `adapters/safe.py` | 外汇局：静态列表 + 详情页 | crawl |
| `extract/structure.py` | HTML → 块（标题/段落/列表/表格） | 适配器、analyze、render |
| `extract/text.py` | 文本清洗（全角空格、空白折叠） | 上面两层 |
| `extract/fields.py` | 文种、生效日、依据、废止、摘要 | analyze |
| `extract/articles.py` | 块 → 编/章/节/条 | analyze、render |
| `extract/refs.py` | 抽「《X》第 N 条」并解析到文档 | analyze |
| `extract/levels.py` | 效力层级映射 | analyze |
| `extract/taxonomy.py` | 业务领域标签 | analyze |
| `relations.py` | 文档级关系 + 名称解析索引 | analyze、refs |
| `status.py` | 效力状态与失效日期 | analyze |
| `analyze.py` | 上面这些串成一步 | cli、update |
| `render/markdown.py` | 记录 + 正文块 → Markdown | cli、update |
| `catalog.py` | 生成 `索引/` 六件套 | cli、update |
| `crawl.py` | 抓取编排（列表 + 详情） | cli、update |
| `update.py` | 每周增量全流程 | cli |
| `index.py` | 记录 → SQLite | cli、update |
| `verify.py` | 四方一致 + 双向链接核对 | cli |
| `stats.py` / `doctor.py` | 体检 / 环境自检 | cli |

## 三、读代码顺序

按「从外到内、从数据到呈现」走，每一站都能单独跑：

1. `bin/tmfkb` → `cli.py`：先看有哪些命令，参数怎么落到函数。
2. `paths.py` + `config.py`：知道目录和配置从哪来。
3. `net.py`：限速是怎么保证的（为什么不能调低）。
4. `adapters/base.py` → `adapters/fgk.py`：一个源要提供什么；总局为什么分两级抓。
5. `extract/structure.py` → `extract/articles.py`：HTML 怎么变成「条」。
6. `extract/refs.py` + `relations.py`：条文引用怎么抽、名字怎么解析。
7. `status.py`：状态怎么推、为什么必须留 `status_basis` / `status_as_of`。
8. `analyze.py`：把上面串起来（注意它是两轮，第一轮算条文数、第二轮才解析引用）。
9. `render/markdown.py`：头字段、锚点、双向链接怎么生成。
10. `catalog.py` → `index.py` → `verify.py`：交付物、账本、一致性。

## 四、几个刻意的设计决定

**为什么总局要抓两次（列表 + 详情）**
列表 JSON 的 `content` 会被站点截断（实测 81 篇停在 500 字，法律类 54 篇），
且不提供效力状态。详情页才有完整正文、`div.zs` 注释与「全文有效/全文废止」。
一次性多 4,928 次请求（约 2.3 小时），换来的是正文完整、状态有官方依据。

**为什么锚点用 ASCII**
`#第十二条` 这类中文锚点要做百分号编码，不同 Markdown 渲染器行为不一致。
统一用 `<a id="art-12"></a>`，链接永远是 `#art-12`，GitHub、编辑器、脚本都认。

**为什么状态必须有 status_basis / status_as_of**
只有总局详情页会直接写「全文有效」。其余都是我们根据库里的废止文件推的。
不写清依据和基准日，半年后别人会把它当官方结论用——这是合规场景里最危险的错误。

**为什么 md_path 相对 knowledge-base**
整个知识库可以单独拷走（它本来就要作为 Agent 的知识库），
front matter 里的路径不绑死在某台机器的目录结构上。

**为什么 SQLite 里不存正文、不做 FTS**
本期明确不做 RAG / 分词。正文在 Markdown 里一份就够；v1 把正文塞进库并建 FTS5，
库涨到 155 MB。现在 5,487 篇的账本不到 20 MB，只承担三件事：
增量判断（指纹）、关系查询、审计流水。

**为什么条文引用宁可缺边不可错边**
解析不到目标就记「未解析」，不按标题相似度硬连。错一条边，Agent 就会引用错法条。
`索引/条文引用.md` 会列出未解析引用 Top 30，补 `config/aliases.yaml` 后重跑
`tmfkb analyze` 即可，不用重新抓。

## 五、扩展点

- **加数据源**：`config/sources.yaml` + 一个 Adapter 子类 + 注册与白名单，见 `docs/sources.md`。
- **加字段**：`analyze.py` 写入记录 → `render/markdown.py` 的 `_front_matter` 输出 →
  `index.py`/`db.py` 增加列 → `verify.py` 的 `REQUIRED_KEYS` 与 `compare` 加入校验。
  改完记得把 `MD_SCHEMA` 加 1。
- **改切条规则**：只动 `extract/articles.py`，重跑 `tmfkb analyze && tmfkb render`。
- **补简称**：只动 `config/aliases.yaml`，重跑 `tmfkb analyze`。
