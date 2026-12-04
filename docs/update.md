# 每周更新操作手册

> 读者：第一次接手 `tmf-kb` 的人。
> 事实基准：`src/tmfkb/update.py`、`src/tmfkb/crawl.py`、`src/tmfkb/state.py`、
> `src/tmfkb/status.py`、`src/tmfkb/cli.py`。命令与参数以 `./bin/tmfkb --help` 为准。
> 如果某天注释和代码打架，**以代码为准**。

---

## 0. 一句话版本

每周找一个人、找一个网络稳定的时段，在项目根目录跑：

```bash
./bin/tmfkb update
```

一条命令完成：列表扫描 → 新文件抓详情 → 近 180 天详情刷新 → 规则重算 →
状态推导 → 重写有变化的 Markdown → 重建索引 → 写更新日记。
正常一周 **30~40 分钟**；季度做一次全量，约 **3 小时**。

---

## 1. 每周固定动作

```bash
cd /path/to/tmf-kb

# 1) 先确认工作区干净：这样本周的 diff 才是本周的
git status --short

# 2) 环境与配置自检（秒级，不发网络请求）
./bin/tmfkb doctor

# 3) 预演：先看会变什么（详见第 3 节）
./bin/tmfkb update --dry-run

# 4) 正式更新
./bin/tmfkb update

# 5) 四方一致性核对（记录 / Markdown / SQLite / 索引）
./bin/tmfkb verify

# 6) 提交
git add -A && git commit -m "每周更新 $(date +%F)"
```

只想更新一个源时加 `--source`：

```bash
./bin/tmfkb update --source fgk
```

`--source` 只影响抓取、分析和渲染；`catalog` / `index` 仍然按全库重建。

### 1.1 预期耗时

| 阶段 | 量级 | 耗时 | 说明 |
| --- | --- | --- | --- |
| 列表扫描 `fgk` | 493 页 × 2 秒 | ≈ 16~17 分钟 | 0.5 QPS，每页固定 10 条 |
| 列表扫描 `safe` | 28 页 × 2 秒 | ≈ 1 分钟 | 第 29 页 404 即到底 |
| 新增文件抓详情 | 每周几十篇 × 2 秒 | 几分钟 | `fgk` 必须抓详情；`safe` 抓详情就是它的列表流程 |
| 近 180 天详情刷新 | 几百篇 × 2 秒 | ≈ 10~20 分钟 | 只刷新已有 `detail_path` 的记录 |
| 附件（全量） | 新增附件 × 2 秒 + 提取 | 首次 1~2 小时，之后 1~2 分钟 | 已缓存的只读 sidecar，不重下 |
| analyze / render / catalog / index | 5487 篇（当前） | 几分钟 | 纯本地，不联网 |
| **合计** | | **30~40 分钟**（首次含附件则 1~1.5 小时） | `update.py` 文件头写的就是这个量级 |

季度全量（真正重抓所有详情页）约 **3 小时**，见第 5.4 节。

> 列表扫描每周都会真实重取：`run_update()` 给 `crawl_source()` 传
> `refresh_lists=True`，所以这 20 分钟是实打实的请求时间。详情页才按
> `detail_path` / `refresh` 决定是否重抓，见第 8 节。

---

## 2. 更新前先看什么

1. **`git status --short` 应该是空的。** 有未提交改动时先弄清楚是什么；
   否则本周的 diff 会和上周的遗留混在一起。
2. **`./bin/tmfkb doctor` 应该 0 FAIL。** 重点关注：
   - `[FAIL] config`：YAML 写错了，按错误里的 `文件: 字段` 改；
   - `[FAIL] paths`：数据目录不可写；
   - `[FAIL] records`：`data/records/*.jsonl` 有坏行，先修再抓。
3. **网络与代理。** `app.yaml` 的 `proxy` 留空时，`requests` 会读
   `HTTPS_PROXY` / `HTTP_PROXY`。不确定出网是否正常时：
   ```bash
   ./bin/tmfkb doctor --network
   ```
   三个源都应该是 `OK`；`WARN` 可以先看提示再决定要不要跑。

---

## 3. `--dry-run` 的输出怎么看

`./bin/tmfkb update --dry-run` 会先照常扫描列表、抓新文件的详情，然后在
**写 Markdown / 索引之前**停下，打印一段预演结果。全量预演约 20 分钟，
且只有「新增/内容变化」的文件会逐条打印，其余已知文件静默跳过——现在每 100 条
会打一行「已扫描 N 条」心跳，长时间没有输出时先看心跳：

```
═══ 更新 2 个数据源（预演）

── 列表扫描 fgk ─────────────────────────────
...
── 列表扫描 safe ─────────────────────────────
...

预演结果：
  新增 3 · 内容变化 1 · 状态变化 0 · 下架 0
  [新增] fgk/c5252024
  [新增] safe/27935
  [内容变化] fgk/c100013
```

四个数字的含义（对应 `update.py` 的 `_diff()` / `_print_plan()`）：

| 标签 | 判定 | 说明 |
| --- | --- | --- |
| **新增** | `doc_key` 在更新前不存在 | 第一次见到的文件 |
| **内容变化** | `content_sha256` 变了 | 列表 JSON / 详情页 / 元数据有变化；会触发重解析、重渲染 |
| **状态变化** | 记录里的 `status` 字段变了 | 例如官方从「全文有效」改成「全文废止」，或新废止文件生效 |
| **下架** | 更新前有、更新后记录集合里没有 | 记录被移除；连续 3 次列表看不到的 `gone` 判定不在这里（见 3.1） |

每个类别最多打印 **10 条**（`keys[:10]`）；完整的变更清单在正式更新后写入
`knowledge-base/索引/更新记录.md`，最多列 200 条/类。

想快速验证流程，可以只扫前几页：

```bash
./bin/tmfkb update --dry-run --pages 3
```

### 3.1 预演的三个边界（当前代码）

- **预演仍会抓取。** 新版帮助写得很清楚：「预演：不写 Markdown/索引，但仍会抓取并
  更新本地缓存与状态」。具体跳过的是 `_flag_missing()`、`analyze_all()`、
  `render_all()`、`build_catalog()`、`index_all()` 和更新日记；但前面的
  `crawl_source()` 没有 dry-run 开关，会照常重取列表页、抓新页，**可能写入
  `data/raw/` 和 `data/records/`，并且一定会更新 `data/state/`**（水位线、
  `last_crawl_at`）。想完全不动数据，只能在预演前自己备份 `data/`，或者接受这一点。
- **预演不判「连续 3 次没出现」。** 这一步（`_flag_missing()`）在
  `if not dry_run:` 分支里，预演不会执行。所以预演里的「下架」只反映记录集合的差集，
  不代表本周真的会有文件被标 `gone`。
- **「状态变化」的统计口径偏早。** `_diff()` 比较的是记录里的 `status` 字段，
  而 `status` 要到后面的 `analyze_all()` 才重算。因此预演里的「状态变化」通常为 0；
  真实的状态变化请以更新后的 `knowledge-base/索引/按状态.md` 和
  `索引/更新记录.md` 为准。

---

## 4. 完整流程图（文字版）

```
┌─ 1. 列表扫描 ──────────────────────────────────────────────┐
│ crawl_source(pages=MAX_PAGES=1000, refresh_lists=True)     │
│   fgk：493 页 JSON；safe：28 页 HTML（每周重取列表）        │
│   每页受 0.5 QPS 限速；末页 404 / 空页视为到底              │
│   full 时 refresh=True、skip_known=False                    │
│   新文件（或 full 时全部）：抓详情页                        │
│   非 full 且内容未变：skip_known 直接跳过详情               │
└───────────────────────────┬────────────────────────────────┘
                            ↓
┌─ 2. 详情刷新（日常与全量二选一）────────────────────────────┐
│ 日常：crawl_details(doc_keys=recent, refresh=True)         │
│   只挑 issue_date >= 今天-180 天、且已有 detail_path 的记录 │
│ 全量（--full）：crawl_details(refresh=True)                │
│   对所有 wants_detail() 为真的源刷新全部详情                │
└───────────────────────────┬────────────────────────────────┘
                            ↓
┌─ 3. 消失判定（dry-run 不执行）──────────────────────────────┐
│ _flag_missing()                                           │
│   今天列表里没出现的记录：state.docs[].missing += 1         │
│   连续 3 次（MISSING_THRESHOLD=3）→ gone=true + 事件        │
└───────────────────────────┬────────────────────────────────┘
                            ↓
┌─ 4. 差异快照 ──────────────────────────────────────────────┐
│ _diff(before, after) → 新增 / 内容变化 / 状态变化 / 下架    │
└───────────────────────────┬────────────────────────────────┘
                            ↓
┌─ 4.5 附件（全量）──────────────────────────────────────────┐
│ fetch_attachments(mode="all")                              │
│   只给新附件发请求；已缓存的直接读 sidecar                  │
│   PDF/Word/Excel → data/attachments/ + 解析结果/CSV         │
└───────────────────────────┬────────────────────────────────┘
                            ↓
┌─ 5. 规则重算 ──────────────────────────────────────────────┐
│ analyze_all()：字段抽取、条文切分、关系、条文引用、状态推导 │
│   附件里的废止清单 → repeal_entries → 目标文件状态          │
│   产出 status / status_basis / status_as_of / clause_refs  │
│   产出 quality / review / article_count                     │
└───────────────────────────┬────────────────────────────────┘
                            ↓
┌─ 6. 渲染 Markdown ─────────────────────────────────────────┐
│ render_all()：knowledge-base/<站点>/<层级>/*.md             │
│   文本完全相同的文件不重写；旧文件会被清理                  │
└───────────────────────────┬────────────────────────────────┘
                            ↓
┌─ 7. 重建索引 ──────────────────────────────────────────────┐
│ build_catalog() → knowledge-base/索引/                     │
│  全部文件.csv/md、按税种.md、按状态.md、条文引用.csv/md      │
│ index_all() → data/tmfkb.sqlite3                           │
└───────────────────────────┬────────────────────────────────┘
                            ↓
┌─ 8. 更新日记 ──────────────────────────────────────────────┐
│ SQLite：run 表 + change_log 表（账本存在时）                │
│ Markdown：knowledge-base/索引/更新记录.md（最新在最上面）    │
└────────────────────────────────────────────────────────────┘
```

对应到代码：

| 步骤 | 函数 | 主要产出 |
| --- | --- | --- |
| 1 | `crawl.crawl_source()` | `data/raw/<源>/...`、`data/records/<源>.jsonl`、`data/state/<源>.json` |
| 2 | `crawl.crawl_details()` | 记录的 `detail_path`、`detail_sha256`、`status_official`、`notes` |
| 3 | `update._flag_missing()` | `state.docs[].missing` / `gone`、`state/events.jsonl` 的 `gone` 事件 |
| 4 | `update._diff()` | 内存里的 `UpdateStats`（不落盘） |
| 4.5 | `attachments.fetch_attachments()` | `data/attachments/`、记录的 `attachments[].extract` |
| 5 | `analyze.analyze_all()` | `status*`、`clause_refs`、`relations`、`quality`、`review` |
| 6 | `render.render_all()` | `knowledge-base/<站点>/<层级>/*.md` |
| 7 | `catalog.build_catalog()`、`index.index_all()` | `knowledge-base/索引/`、`data/tmfkb.sqlite3` |
| 8 | `update._append_change_log()`、`_append_change_md()` | `run` / `change_log` 表、`索引/更新记录.md` |

---

## 5. 效力状态是怎么来的

状态推导在 `src/tmfkb/status.py` 的 `derive()` 里，优先级从高到低：

1. **页面自带官方状态**（`status_official`，只有 fgk 详情页有）
   → 归一成状态枚举之一，`status_basis = 官方标注`。
2. **标题前带「（已废止）」「（已失效）」标记**（外汇局常见）
   → `status = 已废止`，`status_basis = 官方标注（标题）`。
3. **库里有另一篇文件废止它**（关系图里的 `repeals` 边，含公告附件的废止目录）
   → `status = 已废止`，`status_basis = 依据废止文件推定`；
   `expire_date` 取废止文件的日期。只有形如「《X》同时废止」「废止《X》」的
   明确句子才建边；「除《X》……以外」「以前的规定停止执行」不建边。
4. **生效日期在今天之后**（`effective_date > today`）
   → `status = 尚未生效`，`status_basis = 官方标注`。
5. **其余**
   → `status = 现行有效`，`status_basis = 未发现废止文件推定`。

官方状态词会被 `normalize_official()` 归一：

| 页面写法 | 归一结果 |
| --- | --- |
| 「全文有效」「有效」 | 现行有效 |
| 「全文废止」「失效」「废止」 | 已废止 |
| 「部分失效」「部分废止」 | 部分失效 |
| 「已修改」「修改」 | 已修改（正文被后续文件改过，不是最新版本） |
| 「尚未生效」「未生效」 | 尚未生效 |
| 认不出的写法 | `None`，退回第 2~4 条推定 |

`expire_date` 的规则（2026-12 修正）：

- **只有 `status=已废止` 才写**。现行有效、已修改、部分失效一律为空；
  带着失效日期的「现行有效」是自相矛盾的。
- 官方写「全文废止」但没给日期时**留空**，不能拿 `effective_date` 兜底
  （那会把「1988 年生效」写成「1988 年失效」）。
- 早于成文日期的失效日期直接丢弃；宁可没有，也不能有错。
- 官方状态优先于正文关系：官方说有效，就不因为一条正文废止边改状态或写日期。

### 5.1 `status_basis` 与 `status_as_of`

- **`status_basis`**：这个结论是怎么来的。只有四种取值：
  - `官方标注`：详情页上明确写了（fgk 的「全文有效/全文废止/已修改」）；
  - `官方标注（标题）`：站点在标题前加了「（已废止）」这类标记；
  - `依据废止文件推定`：库里有文件废止了它；
  - `未发现废止文件推定`：没有官方状态、也没有找到废止文件，按「现行有效」处理。
- **`status_as_of`**：状态基准日，语义是「这个状态**最后一次被确认**的日期」，
  不是「本次 analyze 的日期」。`analyze` 会比较
  `status`、`status_basis`、`expire_date`、`repealed_by`、`amended_by`：
  全都没变就沿用上一次的 `status_as_of`；有任何一项变化才写成当天。
  它回答的是「这个结论截至哪天」。半年后有人拿它做合规判断，必须能看到这个日期。

**为什么不能把推定说成官方结论？** 合规场景里最危险的一句话是「现行有效」。
官网写的是官方结论；我们自己推出来的必须标清楚是推的，并且带基准日。
这也是 `status_basis` 存在的唯一理由。

### 5.2 官方标注与推定的两个例子

- **官方标注（fgk）**：详情页 `p.arc_date > span.xg` 写着「全文废止」，
  则 `status_official = 全文废止` → `status = 已废止`、`status_basis = 官方标注`。
- **推定（safe）**：外汇局详情页**没有**状态字段。某篇新公告正文写「……废止
  《某某办法》」，`analyze` 建出 `repeals` 边，被废止的那篇就得到
  `status = 已废止`、`status_basis = 依据废止文件推定`，
  `repealed_by` 指向新公告的 `doc_key`。

`changes`、`repealed_by`、`amended_by`、`expire_date` 都是同一次推导的产物：
`changes` 记录「哪天、被谁、因为什么」废止/修改；`repealed_by` 是第一个废止它的文件；
`amended_by` 是所有修改过它的文件。

### 5.2.1 附件废止目录

「关于公布废止目录的公告」正文通常只有一句话，真正的清单在附件里。
`attachments` 阶段把附件下载、解析成 `repeal_entries`，`analyze` 再把它转成
指向目标文件的 `IncomingRef`：

- `kind=repeals`（全文）→ 目标 `已废止`，失效日期取公告生效日；
- `kind=repeals_partial`（部分条款）→ 目标 `部分失效`，**不写失效日期**；
- 目标若已有官方状态，仍以官方为准（官方 > 推定）。

`status_basis` 仍然是 `依据废止文件推定`，但 `changes[].evidence` 会写明
「《公告》附件《目录》第 N 行」，能一直追溯到附件原文。详见
[`attachments.md`](attachments.md)。

### 5.3 为什么 `analyze` 每次都全量重算，却还需要季度全量

`analyze` 确实每次都对**全库**重算规则、关系和状态（`analyze_all()` 默认处理所有源），
所以「新文件废止旧文件」这种关系，即使旧文件半年没动，也会在下一周被算出来。

真正需要季度全量的是另一件事：**旧文件自己的详情页可能被站点改了**。
日常更新只刷新近 180 天发布的文件；半年前的文件详情页不会重抓，
如果官网悄悄改了它的正文或效力状态，我们看不到。季度全量的目的，
是把这些老文件重新抓一遍，确认「页面本身没变」，而不是重算规则。

### 5.4 季度全量：`update --full`

`tmfkb update --full` 现在会真正重抓详情页：

- `run_update(full=True)` 把 `refresh=full` 传给 `crawl_source()`，同时把
  `skip_known` 设为 `False`：列表条目全部重新解析，详情页也不再吃旧缓存；
- `fgk`：`load_document()` 本身不联网（只是把列表 JSON 重新序列化），
  额外请求集中在详情页，共 4,928 篇；
- `safe`：原始页面本身就是详情页，`refresh=True` 会重抓 28 页列表和 559 篇详情；
- 列表扫描后，对 `wants_detail()` 为真的源（目前是 `fgk`）再调用
  `crawl_details(refresh=True)`，把所有详情页完整刷新一遍。

耗时预算：

| 源 | 量 | 耗时 |
| --- | --- | --- |
| `fgk` | 4,928 篇详情 | 约 2.3 小时 |
| `safe` | 559 篇详情（含 28 页列表） | 约 20 分钟 |
| **合计** | | **约 3 小时** |

为什么需要季度全量：日常更新只刷新近 180 天发布的文件，半年前的文件详情页不会重抓；
如果官网改了老文件的正文或效力状态，只有全量才能看到。`analyze` 只能重算已有记录，
不能发现页面本身的变化，这是 `--full` 与日常更新的根本区别。

全量只跑一条命令即可：

```bash
./bin/tmfkb update --full
```

---

## 6. 常见故障处理

### 6.1 某个源 403 / 超时 / 429

先看是**列表页**还是**详情页**：

| 现象 | 代码行为 | 处理 |
| --- | --- | --- |
| 列表第 1 页 403/404 | 直接抛 `FetchError`，整轮 `update` 中止 | 先 `doctor --network`，确认地址还有效、出网正常；403 多半是 WAF/鉴权，不要硬试 |
| 列表第 N 页（N>1）404 | 视为翻到底，正常结束 | 不用处理 |
| fgk 详情页 403/404 | `_fetch_detail()` 捕获，记 `detail_failed`，记录保留 | 该篇 `detail_path` 为空，下次 `crawl --details` 会重试；不要因此删记录 |
| safe 详情页 403/404 | 详情页就是 `load_document()`；失败会 `mark_missing`，记录保留 | 连续 3 次失败会标 `gone`（第 6.2 节）；先修网络/频率，别硬跑三轮 |
| 超时 / 5xx / 429 | 按 `max_retries=3` 重试，退避 2/4/8 秒 | 持续失败就把 `min_interval_seconds` 调大（例如 3.0~5.0），**不能低于 2.0** |
| 页面超过 8 MiB | `FetchError`，不解析 | 确认是不是异常页面；必要时调大 `max_page_bytes`（上限 64 MiB） |

403 的排查顺序：

1. `./bin/tmfkb doctor --network` 看是 `FAIL`（连不上）还是 `WARN`（403/WAF）；
2. 检查 `HTTPS_PROXY` / `HTTP_PROXY` 是否指向公司代理；
3. 确认没有并发、没有把间隔调小；
4. 确认请求带 https + Referer（适配器默认带，`Adapter._get()` 用 `base_url + "/"`）；
5. 仍然 403：按 `docs/sources.md` 第 5 节的合规约束处理——停、降频、联系人，
   **不要换 IP/换 UA 绕过**。

> 不要因为一个源挂了就连续跑三次 `update`。列表里连续 3 次看不到的记录会被标成
> `gone`（`MISSING_THRESHOLD = 3`）；如果确实是站点整体不可用，先把该源
> `enabled: false`，只更新另一个源。

### 6.2 某一篇详情页 404

三个源的行为不一样，别混为一谈：

**fgk（有独立详情页）**

- 单篇 404 **不会**立刻判下架。`_fetch_detail()` 只记 `detail_failed`，
  记录和列表元数据都保留，`detail_path` 仍为空；
- 下次 `crawl --source fgk --details` 会再试；
- 这条路径**不**增加 `missing` 计数，所以详情页 404 本身不会把文件标成 `gone`。

**safe（详情页就是 `load_document()`）**

- 抓详情页失败会走 `crawl_source()` 的失败分支：`stats.failed += 1`，
  并对该 `doc_key` 执行 `state.mark_missing()`；
- 连续 **3 次**（`MISSING_THRESHOLD = 3`）失败后，`state` 里把该 `doc_key` 标成
  `gone`，并写一条 `gone` 事件到 `data/state/events.jsonl`；
  之后这条记录被重新组装时，`_flag_if_gone()` 会把 `gone = true` 写进记录；
- 这就是「连续 3 次才判下架」的来源：政府站点偶发 404/超时很常见，一次就判会误伤。

**共同的「下架」判定**

- 除了抓取失败，`_flag_missing()` 还会对「今天列表里没出现」的记录累加 `missing`，
  同样是连续 3 次才 `gone = true`；
- 记录**不会删**，Markdown 也还在（`render_all()` 仍然渲染 `gone` 的记录），
  只是 `gone` 字段为真，供后续统计/复核；
- 如果某篇明明还在列表里、详情页却持续 404，多半是站点改了 URL 形态，
  这时要改适配器的 URL 拼接规则，而不是等它「自动恢复」。

### 6.3 正文为空

症状：

- `crawl` 输出里该篇 `0 字`；
- 记录 `warnings` 里有「正文为空」（safe / fgk 列表解析）或
  「详情页未解析出正文」（fgk 详情页）；
- `quality` 分数低，`review = true`，进 `data/reviews/queue.jsonl`。

处理：

1. 打开 `data/raw/<源>/...` 下的原始页面，确认页面本身有没有正文；
2. 如果原始页面有正文、解析为空：是选择器问题，改
   `src/tmfkb/adapters/<站点>.py` 里的 `body_blocks()` / `parse_detail()`；
3. 改完先离线重跑，不联网：
   ```bash
   ./bin/tmfkb crawl --source <key> --offline
   # 只有 fgk 这类 wants_detail=True 的源需要下面这条；safe 上面一条就够了
   ./bin/tmfkb crawl --source fgk --details --offline
   ```
4. 再 `./bin/tmfkb analyze --source <key>`、`./bin/tmfkb render --source <key>`；
5. 把这一篇存成 `tests/fixtures/` 下的夹具，补一条回归测试，防止下次改坏。

如果原始页面本身就是「附件下载页」或只有一张图，正文为空是合理的，不要硬凑；
在 `warnings` 里留痕、进复核队列即可。

### 6.4 引用解析率下降

先定位：

```bash
./bin/tmfkb stats
```

输出里看两处：

- `条文引用 N 条（M 篇有结构）· 引用解析率 X%`
- `未解析引用 Top 10（补 config/aliases.yaml 后重跑 analyze）`

更细的清单：

- `knowledge-base/索引/条文引用.md`：`## 未解析引用 Top 30`
- `data/reviews/unresolved_refs.jsonl`：每条未解析引用的
  `doc_key` / `law` / `article` / `reason`

常见原因是**简称没登记**：公文写「《征管法》第三十二条」，正文里永远不会出现全称。
处理：

1. 在 `config/aliases.yaml` 的 `aliases` 下补一行：
   ```yaml
   征管法: 中华人民共和国税收征收管理法
   ```
   左边是文中写法，右边是知识库里那篇文件的**正题名**；
   不写「中华人民共和国」前缀也能命中（程序会去前缀再比一次）；
2. 明显不是法规名的词（「本办法」「有关规定」）放进 `ignore`，宁可少连不可错连；
3. **只重跑 analyze，不用重抓**：
   ```bash
   ./bin/tmfkb analyze
   ./bin/tmfkb render
   ./bin/tmfkb index
   ```
   下次 `update` 也会自动重算。

如果解析率下降不是因为简称，而是因为某篇正文没抓到（见 6.3），
先解决正文，再补简称。

### 6.5 `verify` 报不一致

```bash
./bin/tmfkb verify              # 全库；同时检查索引 CSV
./bin/tmfkb verify --source fgk # 只看一个源；不检查全库索引 CSV
```

退出码：`0` 一致；`1` 有不一致（最多列 12 处）；`2` 参数/配置错误。
按报错类型定位：

| 报错 | 含义 | 修复 |
| --- | --- | --- |
| `记录里没有 md_path（还没跑 render）` | 记录在，Markdown 没生成 | `./bin/tmfkb render --source <key>` |
| `Markdown 不存在 <相对路径>` | 记录指向的文件被删了 | 重新 `render`；若是改名导致，先 `analyze` 再 `render` |
| `front matter 读不出来` | 文件被手工改坏/编码不对 | 重新 `render` 覆盖 |
| `title / status / level / content_sha256 不一致` | 记录与文件不同步 | `analyze` → `render`；必要时 `index` |
| `条文锚点少 N 个` | 正文切分与渲染不一致 | `analyze` 重算条文，再 `render` |
| `对方文件缺对应的「被引用」行` | 双向索引不对称 | `analyze` → `render` |
| `账本中缺 N 篇 / 指纹是旧的 / 多 N 篇` | SQLite 没跟上记录 | `./bin/tmfkb index --source <key>`；结构变更时 `index --rebuild` |
| `孤儿 Markdown` | 磁盘上有、记录里没有 | 重新 `render`（会清理旧文件）；确认无用后手工删 |
| `索引缺 N 条 / 多 N 条` 或 `索引文件不存在` | `knowledge-base/索引/` 过期 | `./bin/tmfkb catalog` |

一句话原则：**记录是事实来源**。先让 `data/records/` 正确（crawl/analyze），
再让 Markdown 和账本跟上（render/index），最后才是索引（catalog）。
不要反过来手工改 Markdown 去迁就 `verify`。

---

## 7. 中断了怎么续跑

### 7.1 详情页补抓：天然断点续抓

`crawl --details` 会扫描已有记录，只挑 **`detail_path` 为空** 的记录补抓：

```bash
./bin/tmfkb crawl --source fgk --details
```

> 这一节只适用于 `wants_detail()` 为真的源（目前是 fgk）。safe 没有独立的详情阶段，
> 它的详情页就是 `load_document()` 抓的那份 HTML，不存在 `detail_path`，
> 也就不存在 `--details` 续抓；失败篇目在下次普通 `crawl` 时重试。

- 已经抓过的记录有 `detail_path`，重跑会跳过；
- 中途 `Ctrl-C`（退出码 130）不会丢已落盘的数据：原始页面每篇一存，
  记录每 40 条落一次盘（`FLUSH_EVERY = 40`）；
- 想分批抓，用 `--limit`：
  ```bash
  ./bin/tmfkb crawl --source fgk --details --limit 500
  ```
  每批跑完再跑下一批，直到输出里「待抓 0 条」；
- `--refresh` 会忽略 `detail_path`，把所有详情页重抓一遍——这是季度全量才用的，
  日常续跑不要加。

### 7.2 列表抓取：幂等

- 原始页面按 URL 缓存，`--offline` 可以完全不联网重解析；
- 记录按 `doc_key` 合并，重复跑不会产生重复条目；
- 同样的输入跑两次，`data/records/*.jsonl` 逐字节相同（`fetched_at` 不参与比较），
  `update` 里「新增/变化」不会因为重跑而虚增。

### 7.3 `update` 中断

直接重跑 `./bin/tmfkb update`：

- 日常更新里，已抓的详情页有 `detail_path`，不会重复抓；
- 列表页会重新扫描（`refresh_lists=True`），不会因为中断而漏掉新文件；
- `analyze` / `render` / `index` 都是幂等的，重跑不会产生重复条文或重复记录；
- `data/state/` 里的水位线和 `missing` 计数会保留，不要手工删。

如果中断在「列表扫描」阶段，重跑会从第 1 页重新扫；已经抓过的详情页仍然跳过，
不会把整轮工作重做一遍。

---

## 8. 当前实现需要知道的四个细节

这一节是读代码时核对出来的，不是设计文档里的说法。第一次接手请务必看完。

### 8.1 列表必须重取，详情才走缓存（`refresh_lists`）

`crawl_source()` 新增了 `refresh_lists: bool = False` 参数；它把值写到
`adapter.refresh_lists`，`Adapter.get_list_text()` 的缓存条件变成：

```python
if self.store is not None and not self.refresh and not self.refresh_lists:
    # 只有「不强制刷新」且「不强制刷新列表」时才读 data/raw/<源>/lists/
```

`run_update()` 现在固定传 `refresh_lists=True`，所以**每周 `update` 都会重新请求
列表页**（fgk 493 页、safe 28 页），上游新发布的文件一定能被发现；
详情页不受这个参数影响，仍由 `refresh` / `detail_path` 决定是否重抓。

设计意图：

- **列表是发现新文件的唯一入口**，必须每周重取，缓存它等于闭眼更新；
- **详情页体积大、变化少**，日常只刷新近 180 天，季度 `--full` 才全部重抓；
- 两个开关分开，才能做到「列表每周重取、详情按需重抓」，不会为了看新文件
  把 4,928 篇详情全部重抓一遍。

手动跑 `crawl` 时 `refresh_lists` 还是默认的 `False`，列表页仍会走缓存；
要强制重取列表，用 `update`，或者用 `crawl --refresh`（它会把详情页也一起重抓）。

### 8.2 `--full` 会重抓详情页

`run_update(full=True)` 会把 `refresh=full` 传给 `crawl_source()`，同时
`skip_known=False`；列表扫描结束后，还会对 `wants_detail()` 为真的源
（目前是 fgk）调用 `crawl_details(refresh=True)`，把所有详情页完整刷新一遍。

- `fgk`：`load_document()` 不联网（只是把列表 JSON 重新序列化），
  额外请求来自详情页，共 4,928 篇；
- `safe`：原始页面本身就是详情页，`refresh=True` 会重抓 559 篇。

耗时与适用场景见 5.4：合计约 3 小时，季度跑一次即可。

### 8.3 `--dry-run` 仍会抓取并写本地缓存/状态

新版帮助的原文是：「预演：不写 Markdown/索引，但仍会抓取并更新本地缓存与状态」。
它跳过的是 `_flag_missing()`、`analyze_all()`、`render_all()`、`build_catalog()`、
`index_all()` 和更新日记；前面的 `crawl_source()` 照样重取列表、抓新页，
**可能写入 `data/raw/` 和 `data/records/`，并且一定会更新 `data/state/`**。
不要把它当成零副作用；要完全不动数据，先备份 `data/`。

以 `./bin/tmfkb update --help` 的这句为准；如果终端里的预演标题措辞不同，
那是打印文案没跟上，行为不变。

### 8.4 `status_as_of` 只在状态变化时更新

`status_as_of` 的语义是「这个状态**最后一次被确认**的日期」，不是「本次 analyze
的日期」。`analyze` 会比较 `status`、`status_basis`、`expire_date`、`repealed_by`、
`amended_by`：全都没变就沿用上一次的值，有任何一项变化才写成当天。

这样设计的意图是：**只让真正的状态变化进 diff**。否则每周跑一次 `update`，
5,000 多个文件的 front matter 都会因为日期变化而重写，真正的变更反而被淹掉。
现在每周的 diff 应该只包含真正的新增、内容变化和状态变化。

提交前看 diff 时，重点看：

- `knowledge-base/索引/更新记录.md` 的「新增 / 内容变化 / 状态变化 / 下架」；
- 正文部分的 `git diff`；
- `git diff --stat` 里是否有异常大的单文件改动。

如果某周 diff 异常大，优先怀疑真的有内容变化（或刚跑过 `--full`），
而不是 `status_as_of` 在刷日期。

---

## 9. 更新后怎么提交 git

```bash
git add -A && git commit -m "每周更新 $(date +%F)"
```

提交前建议：

```bash
./bin/tmfkb verify                 # 必须 0，不能带病提交
git status --short                 # 看看都改了哪些
git diff --stat                    # 有没有异常大的文件
git diff knowledge-base/索引/更新记录.md   # 本周到底新增/变化/下架了什么
```

### 9.1 为什么 `data/` 不进 git

`.gitignore` 里明确有 `data/`。当前体积：

| 目录 | 大小 | 说明 |
| --- | --- | --- |
| `data/attachments/` | 1.1 GB | 2,780 个附件原件 937 MB + 解析缓存 182 MB |
| `data/raw/` | 362 MB | 原始页面，可由 crawl 重放 |
| `data/records/` | 24 MB | 抓取账本 |
| `data/tmfkb.sqlite3` | 18 MB | 派生索引，`index --rebuild` 可重建 |

原因：

- **体积**：全提交会让仓库到 1.1 GB，接近 GitHub 的软限制，clone/push 都很慢；
- **可重放**：原始页面、附件、记录、SQLite 都能由 crawl/attachments/analyze 重建；
- **会制造无意义冲突**：`state/`、`events.jsonl` 每次运行都变；
- **不适合 review**：没人能在 diff 里读几百兆二进制。

代价：换设备第一次 `update` 要重抓原始页面（约 3 小时）并重下附件（约 1–2 小时）。
把旧机器的整个 `data/` 拷过去即可跳过。

### 9.2 为什么 `knowledge-base/` 要进 git

- 它是**交付物**：TMF Copilot Agent 读的就是这一层，不是 `data/`；
- 它是**纯文本**：Markdown 的 diff 可读、可 review、可回滚；
- 它是**审计线索**：`索引/更新记录.md` 记录了每周的新增/变化/状态变化/下架，
  配合 git 历史能回答「这份文件哪周改过」；
- 它**不含敏感数据**：都是公开法规和由公开页面整理出的结构化字段。

`knowledge-base/索引/` 也是生成物，但它属于交付物的一部分（导航、CSV、更新日记），
所以一并提交；需要重建时随时 `./bin/tmfkb catalog`。

> 注意：`knowledge-base/` 下除 `README.md` 和 `索引/` 之外的 Markdown 都由 `render`
> 生成；`render` 会删除「不再对应任何记录」的文件。不要手工放文件或直接改正文，
> 否则下次渲染会被覆盖/清理。要改内容，改原始页面解析或 `analyze` 规则，
> 让生成链路产出正确结果。

---

## 10. 一周检查清单

- [ ] `git status --short` 干净（或已确认遗留改动）
- [ ] `./bin/tmfkb doctor` 无 FAIL
- [ ] （可选）`./bin/tmfkb doctor --network` 两个源都可达
- [ ] `./bin/tmfkb update --dry-run`，确认「新增/内容变化」符合预期
- [ ] `./bin/tmfkb update`，记下用时和失败数
- [ ] 看 `knowledge-base/索引/更新记录.md` 的本周段落
- [ ] `./bin/tmfkb verify` 退出码 0
- [ ] `git add -A && git commit -m "每周更新 $(date +%F)"`
- [ ] 每季度：`./bin/tmfkb update --full`（约 3 小时，见 5.4）
