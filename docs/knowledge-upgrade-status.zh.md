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
