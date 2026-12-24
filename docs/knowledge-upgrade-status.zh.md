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

## 阶段四（S4）：R08 原文与补充材料

**结果**：论文 PDF、报告和多个补充材料（PDF、Markdown、TXT、CSV、TSV）都能检索，命中写明文件、章节、图表编号、页码或表格行号。解析只在本机进行，不发送任何内容；扫描页标为“没有文字”，不会自动送去识别。

| 需求 | 主要文件 | 测试 |
| --- | --- | --- |
| R08 解析 | `pipeline/{pdf,chunking}.py` | `test_document_chunks`（页码、标题、图注、跨页表格、宽表格、行号、分块长度与重叠） |
| R08 归属、中断与恢复 | `services/{documents,document_search,search,evidence_search}.py` | `test_document_links`（F1–F3）、`test_document_search`、`test_backups` |
| 随导入一起存入附件 | `services/imports.py`、`pipeline/ingest.py`、`cli.py`、`api/app.py` | `test_imports` |
| 打包 | `desktop/{rhz.spec,constraints.txt}`、`.github/workflows/release.yml`、`scripts/gen_third_party_notices.py` | 见下 |
| 界面 | `Documents.tsx`、`SourceExcerpt.tsx`、`ImportOverlay.tsx` | 构建 + 浏览器导入 8 个文件并查看中/英、深/浅色与手机宽度截图 |

| 检查 | 结果 |
| --- | --- |
| 20 篇开放获取的真实论文，对照出版社 XML | 19 篇可比（另 1 篇的 PDF 与 XML 语言不同）：正文覆盖率 0.90–1.00，章节标题 254/293（87%），图表编号 125/128；每篇解析 0.05–0.4 秒。论文文件不进仓库 |
| 后端全部测试 | 594 通过，2 跳过 |
| ruff、i18n、SPDX、版本一致性、前端构建 | 通过 |
| 原 8 题 | Hit@1 = 8/8，MRR 1.0；`pseudotime`、`time-resolved sampling` 仍为第 1 位 |
| 冻结版程序（Linux，PyInstaller），中文加空格路径 | 通过：离线导入 PDF 和 CSV，正文、图注、跨页表格、补充表格都能检索；快照只提示“原文留在原电脑上” |
| 冻结版程序（Windows） | **未执行**：检查已写进发布流程，要等下次发布时在 Windows 上运行 |
| 许可证检查 | 通过；PDFium 及其内含库的许可证文本随程序安装 |

**文件名规则**（放进收件箱、拖入首页、`rhz ingest` 相同）：`lin.yaml` 旁边的 `lin.pdf` 是论文，`lin.md` 是报告，`lin.si1.pdf`、`lin.tableS2.csv` 是补充材料，`lin.open.md` 是独立阅读。只认这种写法；`lin_S1.pdf` 之类不猜，导入结果里会列为“跳过”。

**测试中发现并修好的问题**

- 宽表格的表头在每一段重复，搜一个列名会让同一文件刷屏。现在只在表头命中的段落合并成一条，摘录对准查询词。
- 摘录窗口向前补上下文时，可能把命中的词挤出末尾，已修正。
- 读到会让程序崩溃的文件时，重启后会反复崩溃。现在同一文件最多试两次，之后标明原因并跳过。

**与规格不同之处**

- PDF 解析用 `pypdfium2`（BSD-3/Apache-2.0），没有用 `pypdf`：同一篇 14 页论文 0.06 秒对 0.46 秒，而且能给出位置、字号和字重，标题、分栏和表格都靠这些判断。
- 每个文件最多索引 4000 段；超出时在论文页写明“只检索前 N 段”。
- `.xlsx`、`.docx` 等格式保存原件并标明不支持读取。

## 阶段五（S5）：R09、R10、R11

**结果**：可以把不同主题里思路、问题或原理相同的条目归成概念；可以找出论文之间的互补、冲突和“可用来检验”等关系；可以带着一个问题，只把选中的原文段落交给模型重读。三者都先提问，确认后才写入，之后可以撤销。

| 需求 | 主要文件 | 测试 |
| --- | --- | --- |
| R09 概念 | `services/{concepts,discovery_state}.py`、`pipeline/{graph,decisions}.py`、迁移 `0008_discovery_state` | `test_concepts`（K1–K4） |
| R10 关系 | `services/relations.py`、`pipeline/relation_rules.py`、`data/relation-review-v1.md`、`services/{synthesis,review}.py`、`jobs.py` | `test_relation_discovery`（L1–L3） |
| R11 预览 | `services/rediscover.py`，命令 `rhz rediscover` | `test_rediscover`（T1、T4） |
| R11 重读 | `inference/{reread,reading_runs}.py`、`data/reread-v1.md`，命令 `rhz reread` | `test_reread`（T2–T4） |
| 四个入口结果一致 | `client.py`、`cli.py`、`mcp_server.py`、`api/app.py` | `test_client_parity` |
| 界面 | `ConceptPanel.tsx`、`DiscoveryReview.tsx`、`DigestRelations.tsx`、`RereadPlan.tsx`，以及审核、每周综合、决策记录、条目、检索、主题页 | 构建 + 浏览器逐条操作，见下 |

| 检查 | 结果 |
| --- | --- |
| 后端全部测试 | 738 通过，2 跳过 |
| ruff、i18n、SPDX、版本一致性、前端类型检查与构建 | 通过 |
| 原 8 题 | Hit@1 = 8/8，MRR 1.0；`pseudotime`、`time-resolved sampling` 仍能召回 |
| 浏览器操作（本机替身接口，未连真实模型） | 请模型看一条关系 → 采纳 → 条目页查看依据；拒绝 → 撤销；归成概念；查找段落 → 勾选 → 同意 → 重读 → 采纳一条发现。无页面错误、无失败请求 |
| 中/英、深/浅色、390 像素宽 | 已逐页查看，修好了按钮挤压和文字竖排 |
| 真实模型重读、关系判断、概念命名 | **未执行**：没有使用真实密钥。只验证了流程、边界和记录，效果待评估 |

**什么时候会发送内容**

- 查找概念、查找关系、重读前的预览都只在本机进行；配置了密钥也一样。
- 只有三个动作会发送：“请 Claude 看这一条”“请 Claude 起名”“开始阅读”。每次都写明发送什么；重读还要勾选同意，并设请求次数上限。
- 夜间任务只查找，不请求模型重读，也不请求判断新关系。

**测试中发现并修好的问题**

- “适用范围可能更广”只能看出两条说法相近，看不出哪条更广，原来会对同一对条目正反各问一次。现在只问一次，表单里可以调换方向。
- 十个条目原理相同会产生几十个两两“可替代”的问题。现在同属一个概念（或同在一个待审概念里）的条目不再逐对提问，其余每个条目每次最多问一对。
- 一篇论文既支持又反对同一论断时，来源列表重复显示同一篇论文。

**与规格不同之处**

- 关系查找的覆盖和每次提问的数量分开：超过每次上限的结果保留在库里，以后再问，不会丢。
- 升级前已有的内容不会自动开始查找，需要点一次“重新查看整个资料库”。
- 重读发现若是补充条件或相反结果，存为同一论断的又一处陈述，不改原来的说法。
- 预览里的“库中有相近内容”只表示相似，不能证明已经提取完整，界面也这样写。
- 关系的相似度门槛只在 12 对手写例子上测过；用 bge-m3 时的合适门槛还没有测量。
