# 知识提取与保留评估

`rhz bench-extraction` 回答两个问题：一种读法从论文里留下了多少有用的内容；没留下的，丢在哪一步。

它只读已经完成的输出，不重新阅读论文，也不调用付费模型。检索在一个临时资料库里进行，你自己的资料库不会被打开。原来的 `rhz bench`（一组问题，看检索能否命中）保持不变。

## 先试一下

仓库里有一套虚构的例子，不需要密钥和网络：

```bash
rhz bench-extraction backend/tests/fixtures/knowledge-bench --out ./eval --offline
```

输出目录里有四个文件：

| 文件 | 内容 |
| --- | --- |
| `summary.md` | 给人看的汇总，每个比例都带分子和分母 |
| `metrics.json` | 全部数字，算不出来的写 `null` 并给出原因 |
| `per-paper.tsv` | 逐篇、逐组明细 |
| `losses.jsonl` | 每条没有走到检索结果的标注：最后成功的一步、丢失的一步、预期出处、实际匹配、原因 |

退出码：0 通过；1 有明确设定的门槛没达到；2 材料或配置无法评分。空数据集属于 2，不会算通过。

例子里的论文和输出都是编写出来的。它只证明计算和流程正确，**不能**说明哪种提示词或模型更好。

## 五组对比

| 组 | 是什么 | 用来看 |
| --- | --- | --- |
| A | 旧的深度评审（`legacy`） | 基线 |
| B | 独立阅读（`open`） | 开放式阅读独有的发现 |
| C | 新的深度评审（`deep`） | 新提示词的效果 |
| D | B 与 C 的并集，只去掉文字和出处完全相同的，不再请求模型 | 多读一遍净增多少 |
| E | 同一份 B 和 C 经过比对核实，再导出 | 核实这一步增加或损失了什么 |

A、B、C 必须读同一份文件，使用同一模型和参数。D、E 必须由目录里的这一份 B 和 C 得到。程序用哈希检查这几点，对不上就拒绝评分，因为那样比较没有意义。

某组缺少某篇论文时，这篇不参加组间对比，汇总里会写明缺哪一组。缺少的论文不当成满分，也不当成零分。

## 真实试验：30 篇论文

推荐 10 篇熟悉的、10 篇相关但没有精读的、10 篇跨领域的。论文、输出和标注放在仓库外的私人目录。

**这个试验还没有做。** 需要你选论文、做标注，并使用自己的 API 额度。在它完成之前，`dual` 不会设为默认读法。

### 1. 先写下答案和问题

在任何一次阅读之前完成，否则标注会受输出影响。

`manifest.yaml`：

```yaml
version: 1
seed: 7                      # 决定盲评顺序和抽查位置
papers:
  - {id: p01, title: "…", part: development, closeness: familiar, materials: [materials/p01.pdf]}
  - {id: p02, title: "…", part: held_out, closeness: other_field}
# 可选。填你实际的单价（每百万 token），再去掉行首的 #；用到的单价缺了任何一项，费用就是 null
# prices: {currency: USD, input: , output: , cache_read: , cache_write: }
# 可选。只有写在这里的才算门槛
gate:
  - {group: E, metric: extraction_recall, min: 0.8}
```

`gold.jsonl`，每行一条你认为必须留下的内容：

```json
{"record":"gold","paper_id":"p01","item_id":"g1","text":"先后顺序只是推断","locator":"Fig. 3B","required_context":["pseudotime","no time-resolved sampling"]}
```

`required_context` 是缺了就会误导人的条件，写原文里会出现的词。

`queries.jsonl`，每行一个以后可能会问的问题：

```json
{"record":"query","paper_id":"p01","query_id":"q01","target_item":"g1","text":"有没有直接的时间证据？","expect_locator":"Fig. 3B","kind":"held_out","boundary":true}
```

- `kind`：`held_out` 是阅读前写好、没有给任何模型看过的问题；`constructed` 是照着条目写出来的。两类分开统计。
- 一个问题有多个目标时用 `target_items: [...]`。
- `boundary: true` 表示问的是限制条件。结果里必须看得到正确的限制和出处，只命中标题或裸结论不算。
- 留出问题如果逐字出现在某组输出里，或标注文件曾作为阅读输入，程序拒绝评分。

### 2. 阅读，并把输出放进目录

```bash
rhz read p01.pdf --mode legacy
```

```bash
rhz read p01.pdf --mode dual --force
```

`dual` 一次给出 B、C、E 三组，所以每篇论文跑 `legacy` 和 `dual` 各一次就够了。每次结束时会显示一个编号（`reading 12: …`），用它把输出复制进评估目录：

```bash
rhz bench-extraction ~/trial --add-run 12 --paper p01
```

它会写好各组的输出、输入哈希和用量。也可以手工放文件：

| 文件（在 `runs/<组>/` 下） | 内容 |
| --- | --- |
| `p01.open.md` | 独立阅读 |
| `p01.report.md` | 深度评审报告 |
| `p01.comparison.json` | 比对清单 |
| `p01.yaml` | RXF 导出 |
| `p01.<其他名字>` | 补充材料，会随导出一起进临时库 |
| `candidates.jsonl` | 其他工具的输出，一行一条 |
| `run.json` | `model`、`params`、`inputs`（每篇的文件哈希）；D 和 E 还有 `made_from` |
| `usage.json` | 每篇的 `calls`、`input`、`output`、`cache_read`、`cache_write`、`review_minutes` |

### 3. 盲评

```bash
rhz bench-extraction ~/trial --sheet --out ~/trial-sheet
```

会得到：

- `judgements.todo.jsonl`：待判定的条目，顺序打乱，看不到来自哪一组。文字和出处相同的只出现一次。
- `blind-key.json`：对照表。判定完再看。
- `spot-checks.jsonl`：每篇随机一处没有任何一组提到的原文，看各组有没有都漏掉的东西。确实没有可抽的内容时会写明。

每条填 `true`、`false` 或 `null`（判断不了）：

| 字段 | 问题 |
| --- | --- |
| `useful` | 对你有用吗 |
| `supported` | 原文支持吗 |
| `context_ok` | 必要的条件都在吗 |
| `locator_ok` | 出处对吗 |
| `new_to_user` | 你之前不知道吗 |
| `category_expected` | 属于评审提纲里预设的类别吗 |
| `transfer_useful` | 如果是给别的领域的建议，有用吗 |

`item_id` 填它对应的标注条目。没有对应标注、但几条说的是同一件事时，给它们相同的 `cluster`，这样不会重复计数。`why` 写一句理由。

填好后把 `judgements.todo.jsonl` 改名为 `judgements.jsonl`，和 `blind-key.json`、`spot-checks.jsonl` 一起放回评估目录，再评分。

## 指标

| 指标 | 算法 |
| --- | --- |
| Extraction Recall | 找回且有依据的标注条目 ÷ 全部标注条目 |
| Useful Precision | 有用且有依据的独立条目 ÷ 已判定的独立条目；未判定数单列 |
| Novel Discovery | 有用、有依据、之前不知道、又不在预设类别里的独立条目数；另给每篇中位数和每组独有数 |
| Evidence Accuracy | 出处正确且原文支持 ÷ 已核验的原文事实；模型自己的推断另外计数 |
| Context Preservation | 保留全部必要条件 ÷ 已找回且有必要条件的条目 |
| Export Retention | 导出里仍保留含义和条件 ÷ 报告或比对清单里值得留的条目 |
| Recall@5 | 每题前五条里找到的目标 ÷ 该题目标数，再对题目取平均 |
| Hit@5 | 前五条里至少有一个目标的题 ÷ 全部题 |
| Boundary Recall@5 | 前五条能看到正确限制和出处的题 ÷ 限制类问题 |
| Cross-domain Transfer | 有用且说明了适用条件的跨领域建议 ÷ 已判定的跨领域建议 |
| Cost per Useful Item | 费用 ÷ 有用且有依据的条目；另给请求数、token、核验分钟数、相对 A 的增量，以及每千输出 token 的有用条目 |

- 分母为零时是 `null`，并写明原因，不写成 0。
- D 的用量是 B 与 C 之和；E 再加上核实和导出的用量。
- 每个比例同时给汇总值和按论文平均的值（`macro`）。

## 怎么读结果

- **这不是论文全部知识的召回率。** 只能衡量你标注过的内容。没人标注的，只能从抽查里看到一点。
- `not_read` 是没读到；`context_lost` 是结论还在、条件没了，通常比整条丢失更危险。
- `index` 一步的原因是文件状态，例如 `unsupported`（保存了原件，但这种格式读不了）或 `missing`（文件不在磁盘上）。
- `search` 一步会给出排在前面的是什么。
- 检索用的是你当前配置的模型。没有下载模型时用内置的轻量模型，它只认词，不认意思，中文问句找英文内容会吃亏。`summary.md` 写明了用的是哪个。
- 30 篇论文、一个评审者，几个百分点的差别不说明什么。先看 `losses.jsonl` 里具体丢了什么。

## 规模测试是另一回事

`backend/tests/test_knowledge_scale.py` 用 1000 篇编造的论文测吞吐、覆盖和中断恢复，不涉及阅读质量：

```bash
RHIZOME_BENCH=1 python -m pytest -q -s backend/tests/test_knowledge_scale.py
```

结果见 [knowledge-upgrade-status.zh.md](knowledge-upgrade-status.zh.md)，不要和上面的质量指标放在一起比较。
