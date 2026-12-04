# 索引使用说明

本目录是 `tmfkb catalog` 生成的派生索引，随时可以重建，不要手工编辑。

## 文件

| 文件 | 用途 |
| --- | --- |
| `全部文件.csv` | 全部文档的机读总表 |
| `全部文件.md` | 按来源、效力层级分组的可点目录 |
| `按税种.md` / `按状态.md` | 按业务领域 / 效力状态找文件 |
| `条文引用.csv` / `条文引用.md` | 条文级双向引用明细 |
| `附件索引.csv` | 每个附件的提取状态、CSV、Markdown 路径 |
| `废止清单.csv` / `废止清单.md` | 附件里解析出的逐条废止记录 |
| `更新记录.md` | 每周更新日记 |

## 路径怎么拼

CSV 里有两套路径：

- `md_path`：相对 `knowledge-base/`，如 `国家税务总局/规范性文件/a.md`；
- `md_link`：相对**本目录**，如 `../国家税务总局/规范性文件/a.md`。

从本目录打开 CSV 时，用 `md_link` 直接拼接即可找到文件；
脚本以知识库根为基准时用 `md_path`。附件另有 `csv_links`，
废止清单/条文引用另有 `from_md_link`、`target_md_link`。

## 给 Agent 的读法

1. 先读 `全部文件.csv` 的 `title` / `doc_no` / `status` / `tax_types` 做筛选；
2. 用 `md_link` 打开目标 Markdown，front matter 里有 `id`、`source_url`、`cites`、`cited_by`；
3. 需要附件时查 `附件索引.csv`，用 `doc_id` 关联父文档；
4. 判断某文件是否被废止，查 `废止清单.csv` 的 `target_id`。
