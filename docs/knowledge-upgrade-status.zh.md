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

## 阶段六（S6）：R12、规模、端到端与交付

**结果**：`rhz bench-extraction` 可以在断网、无密钥的情况下，算出一种读法留下了多少内容，并指出每条丢失发生在哪一步。1000 篇编造论文的规模测试和 E01–E10 都已执行。测试中发现的问题已修好，见下。

| 需求 | 主要文件 | 测试 |
| --- | --- | --- |
| R12 评估器 | `services/extraction_bench.py`，命令 `rhz bench-extraction`，`tests/fixtures/knowledge-bench/`（虚构），[knowledge-benchmark.zh.md](knowledge-benchmark.zh.md) | `test_extraction_bench`（B1–B3，30 项）；原 `rhz bench` 与 8 题（B4） |
| 规模 | `tests/test_knowledge_scale.py` | 常规运行 24 篇；`RHIZOME_BENCH=1` 时 1000 篇 |
| 端到端 | `tests/test_end_to_end.py` 等，见 E01–E10 | 见下表 |
| 负例 | — | `test_api`（每个接口都要令牌）、`test_hpc`（快照拒绝全部写命令）、`test_observability`（日志、报错和诊断包不含密钥、原文与请求） |

**测试中发现并修好的问题**

- **大库里漏掉很具体的提问**（规模测试发现）。含有生僻词的那一段按词查找排第 1，但与按语义查找的名次合并后落到 50 名以外，没有进入重排，结果里看不到。17 个报告类问题只找到 10 个。现在每一路的前 3 名一定进入重排，17 个全部找到。
- **撤销合并后，已学习的复习卡留在被并入的一侧**，另一侧又从头生成一张（E06 发现）。现在两边的卡片各自回到原来的条目，进度不丢。
- 撤销合并后，卡片可能算到另一篇论文名下。现在只有论文自己写出的卡片才归它。
- **取消导入后显示“导入完成”**（E10 发现，0.1.22 也有）。点取消时接口要等后台写完手里的文件，之后用等待前读到的旧状态覆盖了“已取消”，再被判为“中断”，而“中断”的标题又写成了“导入完成”。现在先拿到写锁再读状态，“中断”也有自己的标题。文件和已导入的内容没有受过影响。
- 文件索引之后，原件被移走，论文页仍显示“打开原件”。现在写明原件已不在、文字仍可检索。
- 重读预览会列出几乎不相关的“库中已有内容”。现在只列有依据或相关度达标的。

**评估器的虚构演示**

三篇编写的论文、五组编写的输出，只用来核对算法。它**不说明**哪种读法更好。

| 路径 | 丢失的位置 | 评估器给出的结果 |
| --- | --- | --- |
| C 组没有读到 p02 的一条 | 阅读 | `not_read` |
| C 组 p01 的限制条件没有写进导出 | 导出 | `context_lost` |
| C 组 p03 的补充表是 `.xlsx` | 索引 | `unsupported`：原件已保存，但读不了 |
| A 组没有 p03 | 不参加对比 | 标为未配对，不算满分也不算零分 |

### E01–E10

| ID | 执行方式 | 结果 |
| --- | --- | --- |
| E01 旧库升级 | `test_upgrade`；另用真实的 0.1.22 代码建库，再用本版打开 | 论文、决定、复习记录都在；不在磁盘上的报告列为 `missing`；升级过程没有任何对外连接，也没有创建阅读任务。升级前自动备份；0.1.22 拒绝打开新库且不改动它，用备份恢复后可用 |
| E02 搜索限制条件里的词并打开 | 浏览器操作（本机，编写的样例）；`test_search`、`test_evidence_index` | 搜 `pseudotime`（只出现在限制条件里）：第 1、2 位是对应论断，写明论文、Fig. 3B、“相关”、限制条件原句，v1 样例还标出“逻辑跳跃”；打开条目页内容一致，刷新后不变 |
| E03 先导入 YAML，再补报告和补充材料 | `test_end_to_end`，走 HTTP 接口 | 补之前能搜到结构化内容，补之后能搜到新增内容；原文件字节不变 |
| E04 第一次阅读后杀掉进程 | `test_end_to_end`，真实子进程被强制结束后重启 | 已完成的阅读没有重发；两次阅读的请求互不包含对方内容；每条候选都有去向 |
| E05 无分类的观察 | `test_end_to_end` | 在未分类列表和检索里都能找到；没有附加迁移目标或复习卡 |
| E06 合并与撤销，重建两次 | `test_end_to_end`、`test_cards_and_attrs` | 两篇论文的条件没有互换；人工判断和已学习的卡片保持 |
| E07 概念与潜在验证 | `test_end_to_end`、`test_concepts`、`test_relation_discovery` | 主题树不变；潜在验证标为“可用来检验”，不显示为已证实；可撤销 |
| E08 预览与有限重读 | `test_reread`，S5 另在浏览器里走过 | 只发送勾选的段落；一条拒绝、一条采纳，都可追溯；旧摘要和结论未被替换 |
| E09 默认快照与只读客户端 | `test_hpc`、`test_client_parity`、`test_storage_scale` | 资产与条件可检索；报告与 PDF 正文不在快照里；写入全部被拒 |
| E10 界面 | 浏览器操作：中文 1280 与 390 像素、英文 390 像素深色；导入 60 个文件途中刷新、取消、继续、放弃；删掉一份已索引报告的原件 | 页面不超出屏宽，没有页面错误和失败请求；修好后（见上）取消显示“导入已取消”，剩余文件数正确，刷新后仍在；原件不在时写明；没有一直转圈的状态 |

### 一千篇规模测试

只说明吞吐、覆盖和恢复能力，**不涉及阅读质量**。论文、词语和问题都由程序生成，种子固定。

环境：4 核 Intel Xeon 2.10 GHz、15 GB 内存、Linux、Python 3.11、SQLite 3.45.1；内置 `hashing-v1` + `lexical-v1` 模型，离线，单进程。

| 项 | 结果 |
| --- | --- |
| 导入 | 1000 篇成功，2 份坏文件被拒，3 份重复被识别；另附 1000 份报告和 40 份表格 |
| 文件去向 | 980 份可检索，20 份标为不在磁盘上，40 份 `.xlsx` 保存但不读；合计 1040，全部对得上 |
| 索引 | 28,600 段，其中报告段落 19,600；来源没有丢失，3,000 条未分类的观察都在 |
| 中途终止再继续 | 从断点接着做；最多重算当时那一批（64 段以内）；没有重复条目 |
| 相同内容再索引 | 新的嵌入计算 0 次，条目不变 |
| 只改一份报告 | 只有那一篇的记录变化，重算不超过 20 段 |
| 跨论文关系查找 | 8,180 个来源全部检查过；待审问题不超过每次上限，其余保留 |
| 更换嵌入模型 | 更换后拒绝用旧向量检索，重建后只用新向量 |
| 重建两次 | 条目、来源和数量完全相同 |

| 耗时 | 秒 |
| --- | --- |
| 导入 1000 篇 | 383 |
| 首次索引（含一次中断） | 52 |
| 再次索引，无变化 | 0.1 |
| 全部重新读取，无变化 | 17 |
| 改一份报告后索引 | 0.2 |
| 关系查找，全库 | 49 |
| 重建 | 113（第二次 227，当时机器在同时跑全部测试） |
| 更换嵌入模型：重建 + 索引 | 126 + 36（部分时间同上） |

| 占用 | 值 |
| --- | --- |
| 数据库（含索引与向量） | 358 MB，其中段落向量 59 MB |
| 原始文件 | 15 MB |
| 峰值内存 | 376 MB |

| 100 个固定问题，前 5 条 | 旧路径（只看名称与定义） | 新路径（证据 + 报告） |
| --- | --- | --- |
| 限制条件里的词，英文 | 0 / 20 | 20 / 20 |
| 限制条件里的词，中文 | 0 / 18 | 18 / 18 |
| 观察 | 18 / 18 | 18 / 18 |
| 数据集名称 | 27 / 27 | 27 / 27 |
| 报告正文里的词 | 0 / 17 | 17 / 17 |
| 冷启动耗时 p50 / p95 | 93 / 156 毫秒 | 565 / 1134 毫秒 |
| 热启动耗时 p50 / p95 | 37 / 47 毫秒 | 144 / 422 毫秒 |

命中率接近满分，是因为每个问题都用到了一个编造的、全库唯一的词；它证明通路完整，不代表真实提问的命中率。新路径更慢，因为要多查两类内容；冷启动指缓存全部清空，日常使用接近热启动。

### 30 篇阅读质量试验

**未执行。** 需要你选论文、做标注，并使用自己的 API 额度。做法见 [knowledge-benchmark.zh.md](knowledge-benchmark.zh.md)。在此之前，两路阅读、新提示词、概念归纳和关系判断的实际效果都是未知的，`dual` 不作为默认。

## 交付记录

状态只有两种说法：“工程已验证”指代码、测试和本机操作都通过；“真实效果待评估”指没有用真实模型和真实论文衡量过好坏。

| 需求 | 状态 | 实际改动文件与入口 | 验收命令和结果 | 未覆盖范围与原因 |
| --- | --- | --- | --- | --- |
| R01 开放阅读 | 工程已验证，真实效果待评估 | `data/open-reading-v1*.md`、`inference/{contexts,reading_runs,reader}.py`；`rhz read --mode open`，设置页“阅读提示词” | `pytest test_open_reading.py test_reading_runs.py`，通过 | 没有请求过真实 Anthropic API；聊天里的独立阅读由用户自己开新对话，程序只能标为“未核实是否独立” |
| R02 深度评审 v3 | 工程已验证，真实效果待评估 | `data/deep-review-v3*.md`、`inference/prompts.py`；`--mode deep` | `pytest test_review_v3.py`，通过 | 同上；默认仍是 v2 提示词 |
| R03 比对核实 | 工程已验证，真实效果待评估 | `inference/reconcile.py`、`pipeline/supplement.py`、`services/review.py`；`--mode dual`，审核页 | `pytest test_reconcile.py`，通过 | 程序只核对位置和引文是否存在，是否支持结论由模型和人判断 |
| R04 RXF v2 与观察 | 已验证 | `rxf/v2.py`、`rxf-spec/`；`rhz rxf schema/instructions --version 2` | `pytest test_rxf_v2.py`；发布的 Schema 与代码生成的一致 | 真实聊天能否稳定写出 v2，未测 |
| R05 资产语境 | 已验证 | `pipeline/{materialize,evidence_index}.py`、`Statements.tsx` | `pytest test_asset_context.py`，通过 | — |
| R06 触发问题 | 已验证 | `pipeline/evidence_index.py`、`decisions.set_questions` | `pytest test_retrieve_when.py`，通过 | 测试问题是编写的，不代表真实命中率 |
| R07 证据检索 | 已验证 | `pipeline/evidence_index.py`、`services/{search,evidence_search}.py`，迁移 0006；`rhz search`、`rhz recall` | `pytest test_evidence_index.py test_search.py`；原 8 题 Hit@1 = 8/8，MRR 1.0；`pseudotime`、`time-resolved sampling` 可召回 | 只用内置轻量模型测过；中文问句查 v1 英文内容仍需下载多语言模型 |
| R08 原文检索 | 已验证 | `pipeline/{pdf,chunking}.py`、`services/{documents,document_search}.py`；`rhz attach`、`rhz reindex` | `pytest test_document_*.py`；20 篇开放获取论文与出版社 XML 对照 | 扫描页只标明，不识别；`.xlsx`、`.docx` 只保存 |
| R09 概念 | 工程已验证，真实效果待评估 | `services/concepts.py`，迁移 0008；`rhz discover --kind concepts`、审核页 | `pytest test_concepts.py`，通过 | 归纳是否有用需要真实资料库 |
| R10 跨论文关系 | 工程已验证，真实效果待评估 | `services/relations.py`、`pipeline/relation_rules.py`；`rhz discover --kind relations`、每周综合 | `pytest test_relation_discovery.py`，通过 | 相似度门槛只在 12 对例子上测过；bge-m3 的门槛未测 |
| R11 按需重读 | 工程已验证，真实效果待评估 | `services/rediscover.py`、`inference/reread.py`；`rhz rediscover`、`rhz reread` | `pytest test_rediscover.py test_reread.py`，通过 | 没有请求过真实模型 |
| R12 评估 | 工程已验证；30 篇真实试验未执行 | `services/extraction_bench.py`；`rhz bench-extraction` | `pytest test_extraction_bench.py`；虚构演示退出码 0 | 试验需要用户的论文、标注和额度 |

### 检查结果

日期 2026-12-24，提交前的工作树，Linux 容器，没有密钥，除下载依赖外不联网。

| 命令 | 结果 |
| --- | --- |
| `python -m pytest -q -rs backend/tests`，Python 3.11，依赖取当前最新版 | 780 通过，2 跳过 |
| 同上，Python 3.11，按 `desktop/constraints.txt` 固定版本 | 780 通过，2 跳过 |
| 同上，Python 3.10 | 779 通过，2 跳过；1 项计时测试未过，已修正，单独重跑通过（见下） |
| `ruff check backend` | 通过 |
| `check_i18n.py`、`check_spdx.py`、`check_version.py` | 通过；7 个文件的版本号都是 0.1.23 |
| `pip-licenses … \| check_licenses.py pip`、`license-checker … \| check_licenses.py npm` | 通过；93 个和 14 个包 |
| `npm ci`、`npm run typecheck`、`npm run build` | 通过 |
| 规格 §10.1、§10.2 的全部 `rhz` 命令，临时资料库 | 退出码都是 0 |
| 打包程序（PyInstaller，**Linux**） | 评估、v2 说明、导入、检索条件、报告、PDF 和服务启动都正常，资料目录含中文和空格 |
| `mypy backend/rhizome/pipeline backend/rhizome/services`（仅供参考） | 276 条，涉及 44 个文件；0.1.22 为 165 条、30 个文件。检查的文件从 23 个增加到 37 个。多出的多为“值可能为空”和泛型不精确；逐条看过新增的提示，并核对了可疑处的代码，没有发现实际错误 |

**计时测试**：`test_external_lookups_run_side_by_side` 原来量的是整次导入，机器忙时会超出界限。新版每次导入多约 25 毫秒（建立证据索引，80 篇实测：0.1.22 约 120–240 毫秒，本版约 140–250 毫秒），使它更容易超时。现在只量几次外部查询从开始到结束的时间，界限数值不变，对“并行”的要求没有放松。

**没有在本机验证的**

| 项 | 由哪里验证 |
| --- | --- |
| Windows 上的测试和固定版本依赖 | 推送 `e9ab4eb` 后由 `.github/workflows/ci.yml` 运行：779 通过，3 跳过；随后的 `rhz bench-extraction` 步骤失败，见下；修复后（`2903e3c`）全部通过 |
| Windows 打包程序与安装程序 | 已由 `.github/workflows/release.yml` 验证（`e9ab4eb`）：打包程序的命令、MCP，以及安装、启动和卸载都通过，随后发布 [v0.1.23](https://github.com/Yiqing-dev/Rhizome/releases/tag/v0.1.23) |
| macOS | 没有对应的 CI 任务 |
| PostgreSQL | 没有对应的 CI 任务，也没有本地实例；代码里保留了分支，未执行 |
| 真实 Anthropic API | 只用本机的模拟接口测过请求格式、拒答、中断和计数 |
| bge-m3 模型下的关系门槛与检索质量 | 需要下载 1 GB 以上的模型并用真实论文衡量 |

**推送后在 Windows 上发现的问题**：用 pip 安装的 `rhz` 把输出转到文件或管道时使用系统编码，遇到编码里没有的字符（如英文 Windows 上的“≥”和中文）会报错退出。结果文件在报错前已经写好。安装包里的程序原来就有处理，不受影响。现在两种安装方式用同一套处理（`cli._readable_output`）：转出的内容是 UTF-8；设置了 `PYTHONIOENCODING` 时照它的编码写，写不出的字符用转义表示。测试：`test_cli_mcp::test_output_that_the_code_page_cannot_show`。这个修复在 0.1.23 安装包之后提交。

### 与基线比较

| 项 | 结果 |
| --- | --- |
| 新增失败 | 无 |
| 已有失败 | 无（基线 388 通过、2 跳过） |
| 跳过 | 2 项，与基线相同：`test_hpc` 一项需要不可写目录（以 root 运行时跳过）；`test_glue` 一项是需要 `RHIZOME_BENCH=1` 的耗时测试 |
| 未验证的平台 | macOS、PostgreSQL，见上表 |

### 复跑

```bash
python -m pytest -q -rs backend/tests
```

```bash
RHIZOME_BENCH=1 python -m pytest -q -s backend/tests/test_knowledge_scale.py
```

```bash
rhz bench-extraction backend/tests/fixtures/knowledge-bench --out ./eval --offline
```

**与规格不同之处**

- 评估目录直接使用各步的原始文件（`.open.md`、`.report.md`、`.comparison.json`、`.yaml`），`candidates.jsonl` 是可选补充。D 组由程序按 B、C 计算，不接受手工提供的结果。
- 多了两个选项：`--sheet` 生成盲评表和抽查位置，`--add-run` 把一次已完成的阅读复制进评估目录。
- 每组都在临时资料库里检索，用完即删；用户的资料库不会被打开。
- 在本版之前撤销过的合并，卡片仍在原处，但不会再显示到另一篇论文名下。
