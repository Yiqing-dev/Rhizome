# 知识层升级：实施状态

对应开发规格 R01–R12。每完成一个阶段更新一次。没有实际执行的验证写明“未执行”，不写成通过。

## 基线（S0）

| 项 | 值 |
| --- | --- |
| 起点 | `43995b2`，版本 0.1.22（规格写作时的基线是 0.1.20 的 `957afd7`，以现有代码为准） |
| 环境 | Linux 容器，Python 3.11 / 3.13，SQLite，离线；模型为内置 `hashing-v1` + `lexical-v1`，`recall_min` 0.25 |
| 工作树 | 干净；仓库没有 `AGENTS.md` / `CLAUDE.md`；Alembic 头为 0005 |
| 原测试 | 388 通过，2 跳过 |
| 原 8 题 | Hit@1 = 8/8，Hit@5 = 8/8，MRR = 1.0 |
| `pseudotime`、`time-resolved sampling` | 两次召回都为空（已复现缺失） |
| `拟时序能证明真实的先后顺序吗？` | 空 |

## 阶段一（S1）：R07，R08 的报告部分

**结果**：论断的限定条件、证据位置、问题与检验方式、复习卡、报告正文都能搜到，命中时给出原文片段、论文和位置。原样例没有改动。

| 查询 | 升级前 | 升级后 |
| --- | --- | --- |
| 原 8 题 | 8/8 首位 | 8/8 首位，MRR 1.0 |
| `pseudotime` | 无 | 第 1 位：正确论文、Fig. 3B、限定条件、逻辑跳跃标记（相关度 0.596） |
| `time-resolved sampling` | 无 | 第 1 位（相关度 0.651） |
| 中文问句，v1 原样例 | 无 | 仍无。内置轻量模型不翻译；双语触发问题在 R06 里解决 |

| 需求 | 主要文件 | 测试 |
| --- | --- | --- |
| R07 | `pipeline/evidence_index.py`、`services/evidence_search.py`、`services/{search,recall,views}.py`、`pipeline/{materialize,ingest,rebuild,decisions,graph}.py`、迁移 0006 | `test_evidence_index`（I1、I3、I4）、`test_claim_statements`（I2）、`test_upgrade` |
| R08（报告） | `pipeline/chunking.py`、`services/{documents,document_search}.py`、`rawstore.py`、`inference/reader.py`、`jobs.py`、`services/snapshot.py` | `test_document_search`、`test_hpc`（快照不带全文） |
| 接口 | `api/app.py`、`client.py`、`cli.py`、`mcp_server.py` | `test_document_search::test_http_cli_and_mcp_agree` |
| 界面 | `Search.tsx`、`SourceExcerpt.tsx`、`Documents.tsx`、`Evidence.tsx`、`IndexSettings.tsx`、`Recall.tsx` | 类型检查 + 构建；浏览器截图人工查看（中/英、深/浅色、手机宽度） |

顺带修正：撤回论文再撤销后，原先它的复习卡会一直停用；现在随论文一起恢复（用户自己停用的不动）。

**与规格不同之处**

- 索引任务在主队列里分段运行，每段约 20 秒，由后续任务接着做。没有另开写线程：SQLite 只允许一个写入者，另开线程只会互相等待。
- 分块长度按字符估算（实测英文约 3.8、中文约 1.35 字符每 token），界面和代码都不称其为精确 token 数。
- `POST /jobs` 不再接受 `read_paper`、`ingest_batch`、`index_documents`、`download_model`，它们只能从各自带校验的入口创建。
- 段落与证据采用同一条显示规则：含查询词，或相关度达到 `recall_min`，否则不列出。

**待办**：PDF、CSV、TSV 的正文解析在 S4；此前添加这些文件会保存原件并标明“暂不支持读取”。

## 阶段二（S2）：R04、R05、R06

**结果**：没有主题或用途的观察可以保存、查找和追溯；数据集、方法、思路、论断保留每篇论文各自的语境与来源；中英文问题能直接找到对应条目。RXF v1 的模型、Schema 和默认入口都没有变化。

| 需求 | 主要文件 | 测试 |
| --- | --- | --- |
| R04 | `rxf/{v2,schema,loader,repair,guide}.py`、`rxf-spec/`、`db/models.py`、`pipeline/{materialize,graph,decisions,retro}.py`、`services/{search,recall,views,synthesis,export}.py` | `test_rxf_v2`（V1–V3，34 项） |
| R05 | `pipeline/{materialize,evidence_index}.py`、`services/evidence_search.py`、`components/Statements.tsx` | `test_asset_context`（4 项） |
| R06 | `pipeline/evidence_index.py`、`services/evidence_search.py`、`pipeline/decisions.py`（`set_questions`）、`SourceExcerpt.tsx` | `test_retrieve_when`（9 项） |
| R02 的复习卡规则（提前） | `pipeline/{materialize,decisions}.py`（`make_cards`）、`services/imports.py` | `test_rxf_v2` 中的两项 |
| 界面 | 首页、主题页、全景图、检索、条目页、导入结果、设置 | 类型检查 + 构建；17 张浏览器截图人工查看（中/英、深/浅色、1100–1440 与手机宽度） |

| 检查 | 结果 |
| --- | --- |
| 后端全部测试 | 484 通过，2 跳过 |
| ruff、i18n、SPDX、版本一致性 | 通过 |
| 原 8 题 | Hit@1 = 8/8，MRR 1.0；`pseudotime`、`time-resolved sampling` 仍为第 1 位 |

**说明**

- 触发问题的测试用例是为测试编写的（构造正例），只能证明检索通路有效，不能代表真实问题的命中率。留出问题放到 S6 的评测里单独统计。
- 中文问句在 v1 原样例中仍然找不到（内置轻量模型不翻译）；同一条论断在 v2 里带中文触发问题时排第 1 位。

**与规格不同之处**

- “为本次导入补卡”放在导入结果和论文页，作为可撤销的人工决定，而不是上传时的选项：上传时还不知道文件里有没有卡片。
- 用户更正触发问题也是人工决定，原始 RXF 不改，重建后仍然有效。
- 由观察写成的论断沿用观察的论文与证据位置，同时用 `relates_to` 指回观察；论文原本就支持同一论断时，保留论文自己的说法。
- 新用例集中写在三个新测试文件里，没有分散加到规格列出的旧测试文件；旧文件全部照常运行。

## 阶段三（S3）：R01、R02、R03

**结果**：阅读面板和命令行可以选四种方式。`legacy` 与升级前相同，仍是默认。`dual` 先做两次互不知情的阅读，再对照原文逐条核实；每条记录只有一个去向，判定不了的进入审核队列。中断、截断、断线都不会显示成成功，继续时只发送缺少的部分。

| 需求 | 主要文件 | 测试 |
| --- | --- | --- |
| R01 | `data/open-reading-v1*.md`、`inference/{contexts,reading_runs,reader}.py`、`services/readings.py`、`pipeline/pdf.py`、迁移 0007、`jobs.py`、`cli.py`、`api/app.py` | `test_open_reading`（O1、O3，不需要 SDK）、`test_reading_runs`（O2–O4）、`test_reader`（原流程） |
| R02 | `data/deep-review-v3*.md`、`inference/{prompts,reader}.py`、`rxf/guide.py` | `test_review_v3`（D1、D2）、`test_rxf_v2`（D3） |
| R03 | `data/reconcile-v1.md`、`inference/reconcile.py`、`pipeline/{supplement,ingest,rebuild}.py`、`services/review.py` | `test_reconcile`（K1–K3） |
| 界面 | `ReadPanel.tsx`、`ReadingComparison.tsx`、`Entity.tsx`、`Review.tsx`、`Settings.tsx`、`Documents.tsx` | 类型检查 + 构建；浏览器走完选文件、归属附件、双路阅读、截断后只存一路、断线后重发、放弃、审核、撤回，并查看中/英、深/浅色和手机宽度截图 |

| 检查 | 结果 |
| --- | --- |
| 后端全部测试 | 552 通过，2 跳过 |
| ruff、i18n、SPDX、版本一致性 | 通过 |
| 原 8 题 | Hit@1 = 8/8，MRR 1.0；`pseudotime`、`time-resolved sampling` 仍为第 1 位 |
| 真实 SDK + 本机假服务 | 通过（`test_through_the_real_sdk_with_a_cut_stream`）：请求、流式回答、半途断流 |
| 真实 Anthropic API、真实论文 | **未执行**（没有使用真实密钥）。两路阅读是否真的比一路多找到有用内容，待评估，因此 `dual` 没有设为默认 |

**测试中发现并修好的问题**

- 流式回答被干净地切断时，SDK 不报错，只返回写了一半的内容。现在没有结束标记的回答一律按“结果未知”处理。
- 导出未通过校验后点“继续”，原先会重新读取同一份被拒绝的回答。现在会重新请求这一步。

**说明**

- 程序只核对位置是否存在（图表编号、页码、章节名、引文），不判断它是否支持结论。界面写明了这一点。
- 从聊天里手动添加的报告或独立阅读标为“未核实是否独立”。
- 审核后采纳的内容作为单独条目加到论文下，不改动原导出，可以撤回，重建和从 raw 恢复后仍在。
- 快照不带阅读记录、待核实项和独立阅读正文。

**与规格不同之处**

- 选择文件后不会立刻发送，先列出文件、归属、方式和预计请求数，点“开始阅读”才发送。以前拖入即发送。
- 比对清单以 JSON 存在 raw 里，由导出记录引用，不作为可检索文档：里面的内容已经在报告、独立阅读和条目中，重复索引会挤占结果。
- `rhz read` 多了 `--resume`；接口多了 `/read/{job}/retry`、`/read/{job}/dismiss`、`/read/jobs`、`/read/runs/{run}`、`/read/prompts/{name}`。
- `evidence_review` 的“否”对已入库条目的作用：只有本文提到时移除条目，其他论文也提到时只断开与本文的关联。
