# TMF 政策法规知识库

把国家税务总局、国家外汇管理局两个官方网站发布的法规文件，以及 MaoDocs 会计文库的
会计法规，抓下来、切成条文、建立条文级双向索引，整理成一套可以直接作为
**TMF Copilot Agent 知识库**的 Markdown 文件。

- 交付物：`knowledge-base/`（随仓库提交，clone 下来就能用）
- 数据源：目前三个（税务总局、外汇局两个官网 + 会计文库一个第三方站），站点配置集中在 `config/sources.yaml`
- 更新：每周手动跑一条命令（约 30~40 分钟）
- 技术栈：Python 3.9+、requests、BeautifulSoup、PyYAML、SQLite（**不做 RAG、不做分词**）

## 一、交付物长什么样

```
knowledge-base/
├─ README.md                     # 给 Agent 的知识库说明
├─ 国家税务总局/
│  ├─ 法律/  行政法规/  国务院文件/  部门规章/
│  └─ 规范性文件/  工作通知/  其他/
├─ 国家外汇管理局/
│  ├─ 行政法规/  部门规章/  规范性文件/  其他/
├─ 会计文库/
│  └─ 会计资料/          # 第三方整理的会计法规（会计准则、制度、解释）
└─ 索引/
   ├─ 全部文件.csv  · 全部文件.md
   ├─ 按税种.md    · 按状态.md
   ├─ 条文引用.csv · 条文引用.md
   └─ 更新记录.md
```

一篇文件一个 `.md`，文件名是 `发布日期_标题.md`，正文保留段落与表格，法规类文件切成
`## 第N章` / `#### 第N条`，每条带 `<a id="art-N"></a>` 锚点。头字段见
[`docs/fields.md`](docs/fields.md)，精简版见 [`knowledge-base/README.md`](knowledge-base/README.md)。

## 二、环境与安装

要求 Python ≥ 3.9（推荐 3.11）。不需要数据库服务，SQLite 是标准库自带的。

```bash
git clone <你的仓库地址> tmf-kb
cd tmf-kb

python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt   # 或 pip install -e .

./bin/tmfkb doctor          # 环境自检，不发网络请求
./bin/tmfkb doctor --network  # 额外探测各数据源是否可达
```

> 附件里的老式 `.doc` 需要外部转换器：macOS 自带 `textutil`，Windows/Linux 建议装
> LibreOffice（`soffice` 在 PATH 里即可）。没有转换器时附件照样会下载，只是标成
> 「未提取」，不会用乱码冒充正文。

clone 下来就能直接读 `knowledge-base/`（它是交付物，进 git）。
`stats` / `verify` / `update` 需要 `data/`（原始页面、记录、SQLite 账本，不进 git）：
要么按下面「首次全量抓取」跑一遍，要么把旧机器的 `data/` 目录整个拷过来。

### Windows

`bin/tmfkb` 是 bash 脚本，Windows 上要用 `bin\tmfkb.cmd`（功能一样，只是换了解释器）。
**双击 `bin/tmfkb` 只会弹出"选择用什么应用打开"**——它不是 App。

```bat
:: PowerShell 或 cmd 里执行（不要把仓库放在路径很深的目录，Windows 有 260 字符路径限制）
cd C:\tmf-kb
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
bin\tmfkb.cmd doctor
bin\tmfkb.cmd update
```

注意几点：

- 装 Python 时勾上 **Add python.exe to PATH**（3.9+，推荐 3.11）。
- PowerShell 默认禁止运行 `activate.ps1`，所以上面直接用 `.venv\Scripts\python`，不需要激活。
- `.command` 文件是 macOS 专用的，Windows 上不要双击。
- 想最贴近 macOS 的体验，可以在 **WSL2（Ubuntu）** 里 clone 并照 macOS 的步骤走，
  命令与本文完全一致；代价是 WSL 里访问 Windows 盘（`/mnt/c`）较慢，
  建议把仓库放在 WSL 自己的家目录。
- Windows 的换行/编码已处理：记录里的路径统一存 POSIX 分隔符，
  控制台用 UTF-8（`bin\tmfkb.cmd` 会 `chcp 65001`）。
- 附件要读 `.doc` 的话装一个 [LibreOffice](https://www.libreoffice.org/)；
  装完重开终端，`bin\tmfkb.cmd doctor` 会显示「转换器 LibreOffice」。

`bin/tmfkb` 是免安装启动器：它会自动找项目根、挂好 `PYTHONPATH`，从任何目录执行都可以。
想用系统 Python 时也可以 `TMFKB_PYTHON=/usr/bin/python3 ./bin/tmfkb doctor`。

## 三、命令一览

| 命令 | 作用 |
| --- | --- |
| `./bin/tmfkb doctor` | 环境、配置、目录、数据源自检 |
| `./bin/tmfkb crawl --source fgk --pages 5` | 抓总局列表（含详情页） |
| `./bin/tmfkb crawl --source fgk --details` | 只补详情页，断点续抓 |
| `./bin/tmfkb attachments --set p0` | 下载并解析附件（废止/失效/目录/清单类） |
| `./bin/tmfkb attachments --set all` | 全库附件（2,780 个，约 1.5 小时） |
| `./bin/tmfkb analyze` | 条文切分、引用解析、效力状态推导（离线，可反复重跑） |
| `./bin/tmfkb render` | 生成 `knowledge-base/` 下的 Markdown |
| `./bin/tmfkb catalog` | 重建 `knowledge-base/索引/` |
| `./bin/tmfkb index --rebuild` | 重建 SQLite 账本 |
| `./bin/tmfkb update` | **每周用这个**：抓取 → 分析 → 渲染 → 索引 |
| `./bin/tmfkb update --dry-run` | 预演，只报告会变什么，不写文件 |
| `./bin/tmfkb update --full` | 全量刷新详情页（季度跑一次，约 3 小时） |
| `./bin/tmfkb verify` | 核对记录 / Markdown / 账本 / 索引四方一致 |
| `./bin/tmfkb stats` | 语料体检：规模、状态分布、条文与引用解析率 |

> 不想记命令：仓库根目录有 `doctor.command`（双击做环境自检）和
> `update.command`（双击做每周更新），macOS 会用「终端」执行。
> 注意 `bin/tmfkb` 是命令行脚本，**双击它只会弹出"选择应用"**，不是这样用的。

## 四、首次全量抓取

仓库里已经带了 `knowledge-base/`（6,001 篇，73 MB）。只有两种情况需要重跑全量：

- 你 clone 时仓库里没有 `knowledge-base/`（比如仓库只放了代码）；
- 换了数据源或大幅改了抓取规则。

```bash
# 1. 抓列表（总局 493 页、外汇局 28 页，约 20 分钟）
./bin/tmfkb crawl --source fgk --pages 1000
./bin/tmfkb crawl --source safe --pages 1000

# 1.5 会计文库：一次 sitemap 就是全部列表（507 篇正文，约 17 分钟）
./bin/tmfkb crawl --source myq

# 2. 补总局详情页（4,928 篇，约 2.3 小时；中断了重跑同一条命令即可续抓）
./bin/tmfkb crawl --source fgk --details

# 2.5 附件（可选，但强烈建议）：下载 + 提取 + 解析废止清单
#     只跑 P0 约 30~60 分钟；原件缓存在 data/attachments/
./bin/tmfkb attachments --set p0

# 3. 分析 + 渲染 + 索引
./bin/tmfkb analyze
./bin/tmfkb render
./bin/tmfkb index --rebuild
./bin/tmfkb verify
```

为什么总局要单独跑一次 `--details`：它的检索接口只给元数据，正文会被截断
（实测 81 篇停在 500 字），而且不给「现行有效/已废止」；这些只在详情页里有。

## 五、每周更新

```bash
./bin/tmfkb update --dry-run   # 先看会变什么（可选）
./bin/tmfkb update             # 真跑
git add -A && git commit -m "每周更新 $(date +%F)"
git push
```

`update` 会：扫列表 → 只给新文件抓详情 → 刷新近 180 天发布文件的详情
→ 下载并解析新增附件 → 重算条文/关系/状态 → 只重写有变化的 Markdown → 重建索引
→ 在 `knowledge-base/索引/更新记录.md` 追加一段变更日记。

详细操作与故障处理见 [`docs/update.md`](docs/update.md)。

> **换设备第一次更新**：`knowledge-base/` 跟着 git 走，但 `data/`（原始页面、
> 记录、SQLite 账本）不进 git。所以新设备第一次 `update` 会把所有文件当成
> 「没抓过」，重新抓一遍详情页（约 3 小时，仅此一次）；之后恢复每周 30~40 分钟。
> 想省掉这一步，把旧设备的整个 `data/` 目录拷过来即可。

## 六、效力状态的语义（重要）

`status` 有三种来源，看状态必须连着 `status_basis` 和 `status_as_of` 一起看：

| `status_basis` | 含义 |
| --- | --- |
| `官方标注` | 页面自己写的（总局详情页有「全文有效/全文废止/已修改」） |
| `官方标注（标题）` | 站点在标题前加了「（已废止）」这类标记 |
| `依据废止文件推定` | 知识库里有一篇文件废止了它，失效日期取那篇的生效日 |
| `未发现废止文件推定` | 没有官方状态、也没找到废止文件 → 推定现行有效 |

后两种是**推定**，不是官方结论；外汇局页面完全没有状态字段，全部靠推定。
合规决策前请以官网原文为准。

## 七、加一个新数据源

1. 在 `config/sources.yaml` 加一段配置；
2. 在 `src/tmfkb/adapters/` 写一个 Adapter 子类；
3. 在 `adapters/__init__.py` 注册，并在 `config.py` 的白名单/必填表里登记；
4. 跑 `doctor` → `crawl --limit 5` → `analyze` → `render` 验证；
5. 补测试。

完整字段说明与代码骨架见 [`docs/sources.md`](docs/sources.md)。

## 八、目录结构（代码）

```
tmf-kb/
├─ bin/tmfkb                 # 启动器
├─ config/
│  ├─ app.yaml               # 路径、限速、UA
│  ├─ sources.yaml           # ★ 唯一写站点地址的地方
│  └─ aliases.yaml           # 法规简称 → 全称（条文引用解析用）
├─ src/tmfkb/
│  ├─ adapters/              # 每个站点一个抓取器
│  ├─ extract/               # HTML→块、条文切分、引用抽取、层级/税种
│  ├─ attachments/           # 附件下载、PDF/Word/Excel 提取、废止清单解析
│  ├─ render/                # Markdown 渲染
│  ├─ analyze.py             # 规则抽取 + 关系 + 条文 + 状态
│  ├─ crawl.py / update.py   # 抓取编排 / 每周增量
│  ├─ catalog.py / index.py  # 索引文件 / SQLite 账本
│  ├─ verify.py / stats.py / doctor.py
│  └─ status.py / relations.py / net.py / store.py / state.py
├─ tests/                    # 367 个测试
├─ knowledge-base/           # ★ 交付物（进 git）
├─ data/                     # 运行期数据（不进 git：原始页面、记录、SQLite）
└─ docs/                     # sources / fields / update / architecture
```

读代码顺序见 [`docs/architecture.md`](docs/architecture.md)。

## 九、数据规模与质量

每次跑完 `./bin/tmfkb stats` 都能看到实时数字。2026-12-03 全量基线：

| 指标 | 数值 |
| --- | --- |
| 文档 | **6,001** 篇（税务总局 4,935 · 外汇局 559 · 会计文库 507） |
| 条文 | **22,665** 条（628 篇有编/章/条结构），条文锚点 22,374 个 |
| 条文级引用 | **1,434** 条，解析到具体文件与条号 **1,142** 条（79.6%） |
| 双向链接 | cites 1,142 · cited_by 1,142（严格对称，`verify` 逐条核对） |
| 效力状态 | 现行有效 4,242 · 已废止 1,373 · 已修改 354 · 部分失效 30 · 尚未生效 2 |
| 状态依据 | 官方标注 2,555（含标题 324）· 第三方标注 453 · 推定 2,993 |
| 文号覆盖 | 5,693 / 6,001 = **94.9%**（无文号的多为法律、行政法规、会计问答） |
| 生效日期 | 1,901 篇；失效日期 1,122 篇 |
| 抽取质量 | 平均 0.928 分，进复核队列 273 篇（4.5%） |
| 附件 | 2,780 个；P0 已下载 743 个、提取 736 个；解析出废止清单 **2,708** 条，回连库内文件 **945** 条 |
| 体积 | Markdown 83.2 MB（含附件提取件 22.6 MB）· SQLite 账本 17.2 MB |
| 自动化测试 | **367** 个；`verify` 要求四方一致、双向链接无断链 |

> P0 = 废止/失效/目录/清单类文档。附件解析带来的直接结果：**51 篇**从「现行有效」
> 改判「已废止」、**29 篇**改判「部分失效」，且每条都带「哪份公告、哪个附件、第几行」
> 的证据链。全部附件见 `knowledge-base/索引/废止清单.csv`。

## 十、已知缺口

- 总局政策法规库分页上限 493 页，约 **47 篇**最旧的文件翻不到（站点点限制，非抓取问题）。
- 附件已支持下载、提取与废止清单解析（P0：废止/失效/目录/清单类）。其余约 2,100 个
  附件仍只登记链接，需要时跑 `./bin/tmfkb attachments --set all` 补齐。扫描件 PDF 没有
  OCR，`.rar`/`.zip` 不展开，都会在 Markdown 里明确标注「未提取」。
- 外汇局页面无效力状态，`status` 全部是推定；每季度 `update --full` 重新比对官方页面。
- **会计文库是第三方整理站**（MaoDocs），不是政府官网：状态只能标「第三方标注」，
  层级统一为「会计资料」，不能当官方结论，也不能算部门规章。
- 本知识库由规则生成，不做语义改写，也**不做检索/RAG**；检索交给 Copilot Agent 或 `grep`。
- 合规免责：自动转换不保证与官方页面逐字一致，状态为推定时不代表官方认定。
