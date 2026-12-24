# 实现对照与进度

对照 [设计文档](design.zh.md) 逐章说明当前代码做到了哪里、和设计有哪些偏差、哪些还没做。
状态：✅ 已实现并有测试　◐ 已实现但未在真实环境验证　○ 未实现

## 总览

| 设计章节 | 状态 | 代码位置 |
| --- | --- | --- |
| 五层数据模型（L0–L3 + human_decision） | ✅ | `backend/rhizome/db/models.py`，迁移 `migrations/versions/0001_*` |
| RXF 格式、JSON Schema 校验、错误报告 | ✅ | `rhizome/rxf/`，`rxf-spec/` |
| 收件箱监听（done/ error/） | ✅ | `rhizome/inbox.py` |
| T0 OpenAlex、引用边 | ◐ | `external/openalex.py`，`pipeline/materialize.py:link_citations`（测试离线运行，未连真实 API） |
| T1 RXF 解析成实体和边 | ✅ | `pipeline/materialize.py` |
| T2 附 PDF 重新导出深度版 | ✅ | 同名 PDF 自动附上，存入 L0，档位记为 T2 |
| 外部 ID 校验（正则 + NCBI / BioStudies / GitHub） | ◐ | `external/ids.py`，`external/verify.py`（API 调用未在 CI 中联网验证） |
| 实体规范化（别名 → 向量 top-5 → reranker → 阈值） | ✅ | `pipeline/canonicalize.py` |
| 论断 NLI（双向蕴含合并 / 单向支持 / 矛盾进队列） | ◐ | 逻辑已实现；mDeBERTa 未在本仓库 CI 中下载运行 |
| 候选主题 → 正式主题（≥3 篇或确认） | ✅ | `materialize.py:promote_topics` |
| 上下位 `is_a` 候选（一律审核） | ✅ | `materialize.py:_topic_relation_candidates` |
| 重算（L1 → L2/L3，最后应用人工决定） | ✅ | `pipeline/rebuild.py` |
| 回溯重标注（top-k → rerank → 小模型 / 队列） | ✅ | `pipeline/retro.py` |
| 合并 / 拆分 / 确认 / 拒绝及撤销 | ✅ | `pipeline/decisions.py`；撤销后自动排一次重算 |
| 混合检索 + 筛选 + 前 50 重排 | ✅ | `services/search.py` |
| 主题全景 / 主题页 / 局部图 / 论文卡片 / 资产卡片 / 审核队列 | ✅ | `services/views.py`，`frontend/src/pages/` |
| REST API（文档列出的全部端点） | ✅ | `api/app.py` |
| MCP（rhz_ingest / recall / search / get / related / queue / decide，另加 rhz_digest） | ✅ | `mcp_server.py` |
| CLI（search / get / data / recall --from-file / sync …） | ✅ | `cli.py` |
| 远程只读快照、`rhz sync`、ControlMaster 复用 | ◐ | `services/snapshot.py`；dry-run 有测试，真实 scp 未测 |
| 主动召回（相关度 × 遗忘度，摄入时自动召回） | ✅ | `services/recall.py` |
| 每周综合候选、争议清单、反馈调阈值 | ✅ | `services/synthesis.py` |
| 社区划分（graspologic Leiden） | ◐ | `services/communities.py`；未安装 graspologic 时用确定性的标签传播兜底 |
| FSRS 复习（用户 Idea 优先、每日上限、深度版才进复习） | ✅ | `services/cards.py` |
| 词表导出 rhizome-vocab.yaml | ✅ | `services/vocab.py` |
| 中英双语（前端 react-i18next，后端 gettext/Babel，CI 检查 key 对齐） | ✅ | `frontend/src/locales/`，`rhizome/i18n/`，`scripts/check_i18n.py` |
| 设置（全部环境相关项） | ✅ | `config.py`，`<数据目录>/settings.json` |
| 推理后端接口（队列 / 本地小模型 / Anthropic API / 插件） | ◐ | `inference/`；Qwen3.5-2B 通过 llama-cpp-python 接入，未在 CI 运行；`anthropic` 后端用结构化输出回答三类判定（测试用假客户端，未对真实 API 联网验证） |
| 夜间批任务、任务表 + 后台 worker | ✅ | `jobs.py` |
| 迁移前自动备份、`rhz backup`、诊断包（不含论文内容） | ✅ | `db/session.py`，`cli.py diag` |
| 检索回归集 / `rhz bench`（G2 门槛） | ✅ | `services/bench.py`，`tests/fixtures/bench-synthetic.yaml` |
| Windows 桌面应用（Tauri 外壳 + PyInstaller 目录版后台 + NSIS 安装包，按用户安装、无需管理员） | ✅ | `desktop/`、`.github/workflows/release.yml`；CI 在干净的 Windows 上全程使用**中文 + 空格路径**：安装到 `C:\软件 工具\Rhizome 程序`，资料库在 `C:\研究 资料\Rhizome 资料库`，收件箱里中文文件名的论文自动摄入，一键写入 Claude Desktop 配置并用该命令跑通 MCP，杀掉外壳后后台自动退出，卸载后资料库保留 |
| CI：Windows + Linux 测试、许可证检查、gitleaks、SPDX | ◐ | `.github/workflows/ci.yml`（第一次推送后才会真正运行） |
| PostgreSQL 后端 | ◐ | 模型和迁移可移植；未在 Postgres 上跑测试；PG 下关键词检索退化为子串匹配 |
| API key 存入系统凭据管理器 | ✅ | `secrets.py`：环境变量优先，其次 keyring（Windows 凭据管理器 / macOS 钥匙串 / Secret Service）；`rhz settings secret anthropic_api_key`、设置页、`POST /settings/secret`；settings.json 和接口响应里永远不出现密钥 |
| 每月主题变化摘要 | ✅ | `GET /topic/{id}/changes` 提供统计（新论文带 tldr、新资产带边类型、矛盾数）；MCP 工具 `rhz_topic_changes(topic, days)` 把它交给 Claude 写文字总结 |
| Tauri 自动更新 | ○ | 未启用：需要签名密钥和发布地址，首次公开发布前再接 |
| 代码签名 | ○ | 安装包未签名，首次运行 SmartScreen 会提示"未知发布者" |

## 与设计的偏差（均为有意为之）

1. **向量存储**：向量以 float32 BLOB 存在 `embedding` 表，查询用进程内 numpy 暴力检索，按数据库签名自动失效。
   10⁵ 个 1024 维向量约 400 MB，单次查询毫秒级。接口集中在 `pipeline/graph.py:knn`，以后换 sqlite-vec / pgvector 不影响上层。
   原因：sqlite 扩展加载在部分 Python 发行版里被禁用，先保证零依赖可装。
2. **持久身份用 `entity.key`**（如 `dataset:GSE12345`、`topic:grn inference`），不用自增 id。
   人工决定、复习卡、访问记录都引用 key，这样重算之后它们仍然对得上。人工合并通过 key 重定向立即生效。
3. **`of_modality` 也允许 Work → Modality**：RXF 的 `paper.modalities` 在论文层给出，需要落边才能按模态筛选论文。
4. **user_insights 落成 `proposes` 边，并带 `origin: user`**：13 类边里没有更合适的；节点本身标 `origin: user`、权重 2。
5. **没有 NLI 时的论断矛盾**：用“文字几乎相同但否定词奇偶不同”的启发式，把这类论断对送进矛盾审核，而不是合并审核
   （否则 lexical reranker 会建议把“先于”和“并不先于”合并）。
6. **内置轻量模型**：默认的 `hashing` 向量和 `lexical` 重排不依赖任何下载，确定性、可在远程快照上直接用；
   效果明显弱于可选模型（见"真实模型与论断比较"一节）。内置模型的阈值（0.9 / 0.6 等）没有校准；可选模型的论断阈值用
   SciFact 论断对标定，其余仍需在 G3 标注集上核对。
7. **回溯标注的边**：本地小模型高置信度的结果写成一条 `retro_tag` 类型的 L1 抽取记录，重算时重放；
   人工在队列里接受的写成 `human_decision`。重算分两段：先重放论文级抽取并应用人工决定（用户新建的主题此时才存在），再重放回溯标注。
8. **RXF v1 在骨架上加了几个可选字段**（`claims[].stance`、`datasets[].role` 等），见 `rxf-spec/README.md`。

## 第一轮代码审查后的修正（2026-10-03）

独立审查发现 12 处正确性问题，均已修复并加了回归测试（修复前这些测试全部失败）：

| 问题 | 修正 |
| --- | --- |
| 论文节点在 tldr 写入前就被索引，摘要内容搜不到 | `materialize_rxf` 结束时重新索引论文；已存在的锚定资产更新属性后也重新索引 |
| 导出文档的 `work_key` 在解析前计算，预印本/正式版合并后卡片看不到新导出 | 物化后把 L0/L1 行改到真正的节点 key；人工合并两篇论文时同样迁移 |
| 应用失败的人工决定仍被持久化；合并到不存在的目标会污染重定向表 | 先应用再入库，失败抛 `DecisionError`（API 返回 422）；合并要求同类型、来源存在、不成环 |
| 重算把全部 `created_at` 重置为当前时间，摘要和遗忘度失真 | 重放时用抽取记录（或决定）的时间戳创建实体和边 |
| 进程崩溃后 `running` 任务永远卡住，夜间批任务不再调度 | worker 启动时重新排队；6 小时以上的 running 不再阻塞调度 |
| 进程内向量索引对原地替换的向量不感知；跨进程重算后索引错位 | 索引随写入增量更新；签名加入 `kv.embedding_version` |
| 收件箱一个文件抛异常会杀死监听线程；文件先移动后提交 | 每个文件独立事务，提交成功后才移动；异常写入 error/ 报告 |
| `POST /ingest` 在事件循环上同步跑网络和模型 | 放到线程池 |
| 拒绝过的边再 `add_edge` 无效 | 显式置为 confirmed |
| 审核队列里过期的合并项（一方已被合并走） | 跟随重定向；两边已是同一实体则标记 obsolete |
| 前端把无时区的 UTC 时间当本地时间 | 前端按 UTC 解析 |
| `rhz ingest` 不带 `--move` 时忽略同名 PDF | 两种客户端都支持附 PDF |

## Windows 打包时在真机上发现并修复的问题（2026-10-03）

这些问题在 Linux 开发环境里都不会出现，是 Windows CI 抓到的：

| 问题 | 影响 | 修正 |
| --- | --- | --- |
| 数据库路径里的 `D:` 被 Alembic 配置转义成 `D%3A`，`configparser` 又把 `%` 当插值 | 每个 Windows 用户首次启动就崩溃 | 转义 `%`；只读快照改用标准 `file:///D:/…` URI |
| `with sqlite3.connect()` 不关闭连接，Windows 不允许移动仍被打开的文件 | 快照、迁移前备份、迁移数据目录全部失败 | 显式关闭连接后再替换文件 |
| 干净安装会解析到刚发布的 mcp 2.x（`FastMCP` 改名） | MCP 服务器无法启动 | 直接依赖加大版本上限；安装包按 `desktop/constraints.txt` 锁定版本构建 |
| MCP 工具里首次懒加载 numpy 的 C 扩展时，stdin 读取线程正阻塞在管道上 → 死锁 | 在 Claude Desktop 里一调用就卡死 | 启动 stdio 之前预加载模块并打开资料库 |
| `pyproject` 引用了上级目录的 README，且 `web/` 没在 package-data 里 | 非可编辑安装失败或没有界面 | 修正打包配置；CI 检查界面是否已打包 |

### 中文路径专项（2026-10-03）

- 安装器原为"所有用户/当前用户"两可模式，NSIS 的多用户初始化会把安装目录重置为 Program Files，命令行 `/D=` 指定的目录（包括中文目录）被忽略；改为按当前用户安装后，安装目录与图形界面选择的目录走同一路径，已在 Windows 上验证中文目录。
- 用户手动编辑的 JSON（设置、资料库位置指向文件、Claude Desktop 配置、token）改为兼容 BOM 读取：旧版记事本保存的 UTF-8 文件带 BOM，原来会被静默忽略。
- 本地测试覆盖中文+空格的资料库、收件箱文件名、备份、快照、只读模式、迁移资料库和 Claude 配置路径。

## RXF 导入：一次真实失败后的修正（2026-10-04）

一份导出报了 36 行错，实际只有 5 个原因。导出端的问题（`transfer` 被摊平、`topics` 多了 `new`）已由新的导出 prompt 约束；软件这边做了以下修改：

| 项 | 修改 |
| --- | --- |
| schema 单一来源 | 删除包内的 JSON Schema 副本，校验器在运行时由 Pydantic 模型生成；`rxf-spec/schema/` 下的文件只是发布用的导出物，契约测试保证它与模型一致 |
| 新字段 | 顶层 `id`、`exported_at`、`language`；topics / claims / datasets / methods / ideas / issues / user_insights / review_cards 可带文件内 `id`。都可选，旧文件继续有效 |
| 引用校验 | 文件里只要声明了 id，`links_to` 和 `about` 就必须是本文件里的 id，指向 issue 或复习卡也会报错（它们不是图上的节点）；重复 id 报错。与 schema 错误一起报告 |
| 引用变成边 | 入库时建立“文件内 id → 库内实体”映射：用户观点 → claim / method / dataset / idea 为 `relates_to`（新增的第 14 种边），→ topic 为 `applicable_to`；`review_cards.about` 和 `transfer.to` 也按 id 解析。rebuild 后不变 |
| 报告按原因归并 | 按“路径模式 + 字段”合并，例如 `claims.*: 不允许的字段 score（10 处）`，每个原因附一句修正提示；摊平的 transfer 产生的三条错误合并为一个原因 |
| 不静默修复 | 已知漂移只在用户要求时修正：`rhz ingest --repair`，或首页“收件箱中未通过的文件”里的“修正后导入”。L0 保留原始字节，L1 的 `meta.repairs` 记录修了什么 |
| 收件箱 | 按内容识别 RXF（顶层有 `rxf_version:`），不看文件名和扩展名；`.pdf`、下载中的临时文件、隐藏文件不处理；文件名含空格和中文已测试 |
| 测试 | 正例 `rxf-spec/examples/deep-with-ids.yaml`，负例 `rxf-spec/examples/invalid/export-drift.yaml`（摊平的 transfer、`new`、指向不存在 id 的引用），可修复样例 `backend/tests/fixtures/drift-repairable.yaml`；`backend/tests/test_rxf_ids.py` |

## 第一周修复（工程审查后，2026-10-05，v0.1.3）

按 `docs/engineering-review.zh.md` 第 5 节的顺序完成：

| 编号 | 修改 |
| --- | --- |
| T14 | 设置优先级改为 显式参数 > 环境变量 > settings.json；测试清空所有 `RHIZOME_*` 和系统目录变量，不会再写进真实资料库 |
| T1 | `ci.yml` 在 `claude/**` 推送时运行；release.yml 发布前用锁定依赖跑单元测试和 ruff；ruff 固定版本 |
| D5(1)、D4 | 每日备份（启动时和每 30 分钟检查一次，超过 20 小时补做），按类型保留；备份目录可配置；重算前的备份 10 分钟内只做一次，失败只告警 |
| D1 | 重放时过期的决策跳过并在重算结果里列出，不再中止重算 |
| G7、G6 | settings.json 只保存改过的键，保留未知键，原子写入并留 .bak；坏字段跳过并报告 |
| A3、G1 | MCP 在应用重启（新端口/新 token）后自动重连；Claude 配置不再固定资料库路径，迁移时清理旧路径 |
| A7、P2 | 空上下文、无 import 脚本、notebook、作业调度指令；FTS 关键词去重、去停用词、最多 12 个 |
| M2 | 无法加载的模型给出明确报错（API 503、页面横幅、一键改回内置），收件箱文件原地保留 |
| D3 | 重算保持实体和待审项的编号；`rhz_related` 接受 key |
| X1 | `GET /rxf/instructions`、设置页“聊天 Project 设置”、MCP 工具 `rhz_rxf_guide` |
| D11 | 带 PDF 的深度导出记为 T2 |

下一批（第一个月）从迁移基础设施开始：U1 → H2 → T4，必须在任何 0002 迁移之前完成。

## 第一个月修复（2026-10-05，v0.1.4）

按 `docs/engineering-review.zh.md` 第 5 节顺序完成：

| 组 | 编号 | 修改 |
| --- | --- | --- |
| 迁移 | U1 H2 T4 U2 U3、D8 P8 | `BEGIN IMMEDIATE` 迁移引擎，迁移前备份、失败回滚；`SchemaTooNew`（退出码 3）；从备份恢复；0002 重建 FTS（rowid = 实体 id），0003 `job.owner_pid` |
| 并发 | C1 C2 O5 G5 | 任务合并、按进程认领与恢复；重算期间写入返回 503；夜间任务分段并退避 |
| 模型 | M1 M10 M11 M3 | KV `embedding_model` + `check_index_model`，`IndexStale` 返回 503；无 NLI 时不盲目合并论断 |
| 纠错 | D28 D26 D2 A15 | 决策 `retract` / `reject_entity`，导入 `replace`，决策历史与撤销，复习卡稳定身份 |
| 导入 | N1 N3 N4 N5 N7 N6 N9 D13 D21 D9 | GSA 编号、DOI/仓库规范化、物种名查询、OpenAlex 状态与 `enrich` 补全、系统证书、按主机记录网络状态 |
| 规模 | P3 P5 P9 | 卡片每类边 50 条 + 分页接口；主题页 SQL 聚合每列 150；中文 3 字窗口；重排使用别名 |
| 可见性 | O1 O2 F3 F4 L1 L2 C4 G3 G2 | 按角色分日志、请求编号；前端错误边界与提示；桌面壳监护后端（重启码 75、找不到资料库码 4）；迁移用临时目录；找不到资料库不新建；收件箱状态 |
| 安全 | S11 | 快照同步 umask 077 / chmod 600 |

## 远程 / HPC 组（2026-10-05）

| 编号 | 修改 |
| --- | --- |
| A1 | FTS 查询失败（旧 libsqlite3 没有 trigram）时记录一次并退回别名匹配，不再报错；快照与程序的数据库版本不同会提示；`rhz diag` 记录并打印 SQLite 版本 |
| A2 | 快照改为回滚日志（头字节 18/19 = 1,1），只读打开时加 `immutable=1`，不留 -wal/-shm 文件，可在只读目录和 NFS/Lustre 上使用；在线库仍按 WAL 打开 |
| A5 | `--snapshot` 下写命令（ingest、rebuild、nightly、backup、sync、settings set、watch…）退出码 2；vocab、bench、diag 直接读快照 |
| A6 | 读命令遇到没有资料库时报错（退出码 2）并提示 `--snapshot` / `RHIZOME_SNAPSHOT`，不再悄悄新建空库；`rhz sync` 成功后打印 export 行 |
| A17 | `requires-python >= 3.10`，CI 增加 3.10 任务；README 写明 pipx / uv / conda / 离线 wheelhouse 安装 |
| A18 | 快照模式沿用当前设置（语言、阈值、模型目录），并按快照的 `embedding_model` 选用嵌入模型；本机加载不了时提示 |
| G10 | `rhz sync` 只开一个 SSH 会话（快照经 stdin 流入远端 `cat >`），带超时（远程配置 `timeout`，默认 1800 秒），失败给出本地化说明；Windows 上设置了 control_path 会提示 |
| A19 | 下载提示区分单个 run（prefetch）与研究/项目（ENA filereport 列 run），GEO 系列给出 suppl FTP 路径，Zenodo 不再落到"检索" |
| A20 | 快照内写入 `kv.snapshot_meta`（生成时间、版本、schema），超过 7 天提示 |

## 数据质量组（2026-10-05）

| 编号 | 修改 |
| --- | --- |
| D10 | 用户想法与模型想法不再自动合并（进待审）；接受合并后保留用户的措辞和 origin |
| D12 D20 | 论文立场为 contradicts 时不再对其蕴含的论断写 supports 边；矛盾待审项带立场、证据类型、强度和 extraction id，接受后写入边的列（立场相反时写 supports） |
| D15 | 另一份导出重报的边整体替换证据/置信度/属性，旧记录存入 `attrs.evidence_records`；同一份导出内仍取最大值 |
| D17 | 多篇论文报告的数据集/方法属性：空位填入、产出方优先、冲突记入 `attrs.reported` |
| D18 | 文件内 id（d1、t2）不再进入属性和全文；idea 的 transfer 存主题名和 key；迁移 0004 清理旧库 |
| M6 | 人工合并的任一侧尚未物化时按自己的 key 创建且不自动合并；来源已并到别处的合并作为跳过项报告 |
| D6 | 读写引擎 `synchronous=FULL`；原始文件 mkstemp + fsync + rename；截断文件会重写；`rhz diag` 检查原始文件 |
| D7 | 重算和 `rhz gc` 清理其他模型和无主文本的向量缓存（gc 并 VACUUM）；快照去掉向量缓存、他模型向量、访问记录、任务行并压缩 |
| P1 P7 | 向量索引预分配缓冲、逻辑长度、O(1) 追加、交换删除；按行数流式加载、单飞；应用和 MCP 启动时后台预热；`token_path` 移到 config |
| P10 | 合成候选按块矩阵乘，最优在前、每个源至多 2 条，只对够好的对走图检查，从上次水位线扫描 |
| P4 | `neighbors` 两跳都是子查询，不穿过 organism/modality 枢纽，SQL 分页计数，只读页内节点间的边 |
| M12 | `/entity` 支持 `touch=false`；Claude 的 `rhz_get` 不再算作"看过" |
| M13 | `POST /cards/{id}/suspend`（可整资产 `no_cards`）；界面 `s` 键与按钮，CLI s / S / k；被否决资产的卡片查询时过滤 |
| M15 | 模板想法卡以 transfer 目标或关联资产为线索；无线索的模型想法不出卡；生成卡揭晓前隐藏资产名 |
| M7 | 无本地判官时每次 retro 只排 `retro_queue_max` 条并报告剩余，重跑翻页；`POST /review/dismiss`；重定义主题使旧候选失效 |
| D19 | `ex.meta.insight_keys` 记录每条 insight 对应的实体；论文卡可就地改写（edit_text），`rhz edit KEY TEXT` |
| X6 | 从正文任意位置的围栏块（``` 或 ~~~）或 `rxf_version:` 行开始取文档；收件箱识别同样放宽 |
| X2 | 报错提示改为"移到 assets 下 / 改名为 text、q、a、venue、links_to"，缺枚举字段列出可选值，列表项类型错时列出所需键，原因 ≥4 条提示重读骨架 |
| X4 | 词表默认包含有论文的候选主题（单独 `candidate_topics` 段，标状态和论文数）；CLI `--no-candidates`，设置页勾选 |
| M4 | RXF topics 可带 `aliases`（导出指令已更新）；缩写/全称首字母匹配进待审；设置页提示内置模型只做字面匹配 |
| M5 | 阈值按嵌入模型分档（`THRESHOLD_PROFILES`），用户显式设置的值跨模型保留；0.35/0.2/0.3 字面量进 `Thresholds` |
| U4 | 重算前按存储版本预检所有导出，失败则中止不删（`--force` 跳过并列出，退出码 1）；`parse_stored` 按版本解析并 upcast |
| U5 | `NORM_VERSION` 与黄金测试锁定 norm/free_key 输出，注释写明改动所需的数据迁移 |
| D30 | OpenAlex 响应存为 L0，`<sha>.meta.json` 记录文件名、时间、PDF/OpenAlex 哈希、修复；`rhz recover --from-raw` 离线重放并保留原时间 |

## 测试组与前端组（2026-10-05）

| 编号 | 修改 |
| --- | --- |
| T2 | release.yml：同一 ref 的发布串行；生成 `SHA256SUMS.txt` 并随安装包发布；推 tag 时校验 tag 与版本一致；同一版本从另一提交再发布会失败而不是静默跳过；发布说明里的链接指向该版本的 tag |
| T3 | `Worker.step()` 从循环里抽出并同步测试（任务、每日备份、按墙钟的夜间检查）；TestClient 生命周期测试确认工作线程和收件箱线程启停；`_Handler` 在中文路径上的事件测试。顺带修了 `Worker._stop` 遮住 `Thread._stop()` 的旧 bug |
| T5 | 真实 uvicorn 端口上的 `HttpClient` 与 `LocalClient` 参数化对比（含错误用例）：404/422 统一为 `{ok: false, error}`，分页上限 `MAX_LIMIT` 两边共用，MCP `_call` 把所有失败归一化 |
| T11 | spawn 两个进程各自循环导入的并发测试；`bench` 标记（`RHIZOME_BENCH=1`）在约 2k 篇的合成库上打印检索/卡片/两跳图耗时 |
| F1 | 启动时读 `/health.language`（最多等 1.5 s）再渲染，localStorage 只作首屏猜测 |
| F2 | 桌面壳用 `location.replace` 进入应用，token 捕获用 `replaceState`：后退不再回到加载页 |
| F5 F6 | 搜索分页：浏览模式的过滤全部下推到 SQL 并返回精确总数，文本搜索返回 `has_more`；界面"加载更多"、诚实的计数文案；搜索页按去掉 offset 的查询串作 key，顶栏搜索后表单同步 |
| F9 | `decode_rxf`：UTF-8/UTF-16（带 BOM）/明显的 GB18030，其余给出"另存为 UTF-8"的本地化提示（API 422、收件箱报告、CLI 均如此）；拖放区有忙碌状态，导入中忽略再次拖放，嗅探放进 try |

## low 组（一）：后端安全与 API 卫生（2026-10-05）

| 编号 | 修改 |
| --- | --- |
| S1 | `RemoteTarget` 字段校验（不以 `-` 开头、无空白/控制字符、ssh_options 单 token 且禁止 ProxyCommand/LocalCommand）；ssh 命令里主机前加 `--`；`PATCH /settings` 拒绝修改 remotes（只能改文件或用 CLI） |
| S2 | `GET /settings` 与 `rhz diag` 的 `database_url` 隐去密码（`redact_url`） |
| S3 | 桌面模式（设 RHIZOME_API_TOKEN）下 `rhz serve` 的启动行不再打印 token |
| S5 | `server.json` 的 pid 已死则忽略标记；`/health` 带 `app: rhizome`，客户端要求它且捕获非 JSON；默认端口只在显式配置或无标记时探测 |
| S6 | 每次 `rhz serve` 生成新 token（CLI/MCP 连接时重读文件） |
| S7 | `rhz serve` 监听回环时拒绝非回环 Host（421，防 DNS rebinding）；`/health` 未认证只返回 ok/app/read_only，版本和语言需要 token |
| S8 | MCP 工具带 ToolAnnotations（读工具 readOnlyHint，decide/correct/undo destructiveHint）；`rhz_decide` 返回里附 undo 提示 |
| S9 | 非 ASCII 的 bearer 值返回 401 而不是 500 |
| A8 | 重复提交同一决策返回已有记录，不再新增审计行 |
| A9 | `rhz_ingest` 增加 `repair` 参数，可修复时返回 "repair=true 重新调用" 的提示 |
| A10 | `rhz_search` 增加 year_max/edge_type/offset，CLI `search --offset`，`/decisions` 上限 200 并返回 total |
| A11 | HTTP 客户端发现服务端版本不同会在 stderr 警告一次 |
| A12 | 决策的文本字段不能为空（去首尾空白）；`POST /topic` 把 DecisionError 映射为 422 |
| A13 | 同一导出再次带 PDF 提交时附上 PDF（`pdf_attached`），不再静默丢弃 |
| A14 | 附件必须以 `%PDF` 开头；RXF 5 MB、PDF 200 MB 上限 |
| X3 | 缺失必填字段按 jsonschema 的每条错误只报一次，计数正确 |
| U6 | 带引号的 `"1"` 或 `1.0` 的 rxf_version 自动按数字读取并记为修复；错误信息用 repr |
| N11 | OpenAlex 响应结构异常只记日志并按 transient 处理，不再中止导入 |
| M9 | 复习"一天"按本地时间、凌晨 4 点翻日；新卡按优先级和创建时间（迁移 0005 `review_card.created_at`）排序 |
| M14 | 本地模型生成的卡也保留用户想法的优先级 |
| M16 | 首页"待复习"数按每日上限计算 |
| D16 | 后来的 light 导出不覆盖 deep 导出的 tldr/作者/期刊（只补空） |
| D22 | about 指向被判定虚构而未入库的条目的复习卡不再挂到论文上 |
| D23 | evidence_type/boundary 只记在边上，不再写进论断实体 |
| D14 | 由 D15 的按导出替换边记录覆盖 |
| F15 | `/` 与 `/ui/*` 发 `Cache-Control: no-cache`，`/assets/*` immutable |

## low 组（二）：前端细节（2026-10-05）

| 编号 | 修改 |
| --- | --- |
| F7 | 换页时滚动回顶部（只改筛选不滚）；复习队列的种类、主题页的角色筛选放进 URL |
| F8 | 快捷键忽略长按重复、输入法合成和 Ctrl/Alt/Meta 组合；评分与审阅动作有进行中保护，不会重复触发 |
| F10 | 实体页、主题页按 id 作 key，切换时不再短暂显示上一个的内容 |
| F11 | `useRefreshOnFocus`：窗口回到前台或本应用写入后（`rhz:changed` 事件）自动刷新首页统计、待审数、队列 |
| F12 | 确认/否决边后重新加载卡片与局部图，行的删除线、标签、图同步；请求中禁用按钮，错误以提示显示 |
| F13 | 召回有进行中与错误状态，显示已读取字数 / 4000 上限 |
| F14 | 弱化色加深（亮/暗两套），类型徽标文字加对比，队列行和拖放区可用键盘操作 |
| D25 | 论文卡显示摘要（可折叠）、作者、DOI / 开放获取 / 原文链接、类型标签；问题条目显示位置；边上显示证据类型、逻辑跳跃、边界 |
| F16 | 实体标题下显示界面语言对应的别名（中英互补） |
| M19 | 评为"重来"的卡在学习步骤到期后回到本次复习，页面显示等待张数与时间 |

## low 组（三）：桌面与运维（2026-10-05）

| 编号 | 修改 |
| --- | --- |
| O3 | 桌面壳每次启动把 `backend-console.log` 轮转为 `.prev.log`；通过 `RHIZOME_CONSOLE_LOG` 告知后端，`rhz diag` 打包这两份；README 与 CI 的日志路径改为 `%LOCALAPPDATA%` |
| O4 | CLI 回调与 MCP 入口启用 `faulthandler`（全线程），本机崩溃在控制台日志里留下栈 |
| L3 | Windows 下父进程监视改为持有 SYNCHRONIZE 句柄并 `WaitForSingleObject`，pid 复用不再留下孤儿后端 |
| L4 | 安装器钩子：检测到 Rhizome 在运行时先弹双语 确定/取消，取消则中止安装；确认后再结束 Rhizome.exe 与 rhz.exe |
| L5 | 默认窗口 1200×800、最小 800×480、`preventOverflow`，小屏笔记本不再溢出 |
| L6 | 工作线程每天向 GitHub 查询最新 release（`check_updates` 设置，离线不查），结果存 KV；首页统计附带 `update`，界面显示可按版本关闭的横幅 |
| S4 | Windows 上新建的资料库目录（含迁移目标）用 icacls 设为仅本账户 + SYSTEM；用户目录之外的位置给出提示；不改动已有非空目录和盘符根 |
| S10 M8 | 模型从解析后的快照目录加载并命名为 `<key>@<commit7>`（不同权重的向量不混用）；`REVISIONS` / `RHIZOME_MODEL_REVISION_*` 可固定 commit；只下载 safetensors/tokenizer；离线只用本地文件，缺失时提示 `rhz models download`；网络失败提示 HTTPS_PROXY / HF_ENDPOINT；去掉 ONNX 路径与 onnxruntime 依赖 |
| S1 | tauri.conf.json 设置 CSP |
| T13 | 发布流程重新定位离线安装包并断言它比标准版大 100 MB 以上且哈希不同（此前复制的是标准版） |
| T7 | CI 增加按 `desktop/constraints.txt` 安装的 Windows 单元；constraints 固定 PyInstaller |
| T12 | `check_licenses.py` 把许可证列表视为可选项、空输入报错、忽略构建工具；发布时在受约束环境运行 pip-licenses |
| H3 | README / 设计文档：NSIS 而非 MSI、14 类边；`scripts/check_version.py` 进 CI；安装后校验 `/health.version` 与安装包版本一致 |
| H5 | `scripts/gen_third_party_notices.py` 汇总 Python / npm / Rust 依赖与字体许可，生成 `THIRD-PARTY-NOTICES.txt` 随安装包发布 |

## low 组（四）：图谱/数据细节与测试工具（2026-10-05）

| 编号 | 修改 |
| --- | --- |
| P6 | 单篇导入只读本文的 OpenAlex 引用列表和（json_each 查询）引用本文的记录；`promote_topics(only=...)` 一条 GROUP BY 只看本文的主题 |
| N8 | 已锚定且已验证的实体不再联网复查；后续验证成功会把旧的 unverified 升级；GitHub 403 记住重置时间，期间不再请求 |
| N10 | NCBI 请求带 tool/email/`ncbi_api_key`，全局锁 0.34 s 间隔，进程内缓存同一查询 |
| D24 | bio.tools id 规范化为 `biotools:<id>` 别名并作为锚点（有无仓库都查） |
| D27 | split 先解析边，没有匹配则报错不创建；把属于新实体的别名移过去；split 的两方计入 distinct，不会再被自动合并 |
| A16 | 决策里的 key 可写别名或大小写不同的 key（入库前规范化）；父主题不存在报错；未知边类型列出可选值；找不到实体给出"你是不是指" |
| D29 | 主题页可否决（reject_entity）或并入另一主题 |
| M17 | `POST /digest/ack` "标为已读"，摘要从上次已读时间起算（至少一周） |
| M18 | 相关论文排序：每个维度只取最佳语义匹配、共享实体按 1/log(2+度) 衰减且每篇只计一次、过滤被否决的边、乘以遗忘度、平局按 id |
| X5 | 下载词表时记录摘要（`mark=true`），`/stats.vocab.stale` 在词表变化后提示重新放入 Project |
| X7 | 导出指令带 `instructions_version: "2026.10"`（照抄）与 light/deep 判据；schema 接受该字段 |
| A21 | 终端输出按东亚宽度截断；`/entity/by-key`、`rhz get`、`rhz_get` 接受 DOI、登录号、仓库地址或名称（`Graph.resolve_ref`） |
| U7 | fsrs 固定 `>=6,<7`；无法读取的卡片状态按复习日志重放重建 |
| H6 | `Graph.at()` 上下文管理器取代裸赋值 `clock` |
| D31 | `rhz export -o DIR`：实体、边、决策、卡片 JSONL（按 key）+ PDF 索引 + README |
| D32 | Postgres 下备份改为写 SQLite 快照；桌面构建缺 psycopg 时给出明确提示 |
| D33 | 外置备份目录时每日把 raw/ 增量镜像到 `<backups>/raw`；`rhz check` 检查原始文件与备份；读取缺失对象记警告 |
| T15 | 基准问题 `type~name` 按别名解析（缺失即报错），每题必须命中，加入干扰题；测试和发布用同一文件 |
| T16 | `test_external.py` 用 MockTransport 覆盖 NCBI / BioStudies / Zenodo / 论坛 / OpenAlex 的各种响应，以及 OpenAlex 5xx 下的导入 |
| T6 | MCP 走内存 JSON-RPC 会话：列工具、调用、错误用例 |
| T8 | CI 增加非阻塞 mypy（pipeline/、services/），`[tool.mypy]` 配置 |
| T9 | 所有 CLI 命令的 `--help` 参数化测试；`settings set` 校验键名 |
| T10 | API 合同测试：`api.ts` 里 Stats / Hit / Card / ExportView / SystemInfo 的必填字段必须出现在响应里；Rust `js_string` 单元测试 |
| H4 | 测试检查前端的边类型、实体类型、待审种类列表和 i18n 键与后端常量一致 |
| H1 | 未做（`create_app` 拆分为模块级依赖是纯重构，收益不如风险，留待需要时再做） |

## 导出指令改版（2026-10-05）

设计文档 10-04 版定为规格后对照代码核查，改了四处：`Dataset.public` 像 `maintained` 一样接受 unknown（之前
"unknown" 会校验失败）；骨架和导出指令换成设计文档里的 17 条规则，中英两版，并补上代码已有而骨架漏掉的
`claims.stance`、`topics.aliases`、`instructions_version` 和 database 枚举里的 GSA；两份指令里的骨架进入契约测试
（`test_instruction_skeleton_is_a_valid_export`），骨架里的每个字段和枚举值都必须通过 schema；设计文档里 ONNX、MSI、
"骨架由 Pydantic 生成"几处与实现不符的说法改回实际情况。

## 界面精简（2026-10-05）

主界面只保留每天要用的：顶栏四项（首页、主题全景、复习、设置）加一个"更多"菜单（检索页、审核队列、每周综合、
决策记录；审核队列的计数挂在菜单上）。首页只剩检索框、六类资产计数、一行待办（到期卡片、待审项）和"加入论文"
投放区；主动召回折叠成一行，点开才展开。检索页只露出类型筛选，物种 / 模态 / 年份 / 角色在"更多筛选"里，带了这些
参数时自动展开。主题页的并入 / 否决收进"管理主题"，主题全景的新建表单折叠。设置页先放语言、聊天 Project 配置、
存储位置、备份、Claude Desktop 连接；迁移数据目录、离线与联系邮箱、备份目录与恢复、模型、复习上限、远程快照全部
在"高级设置"里，展开状态记在浏览器本地。功能一个没少，只是不再同时摆在眼前。

## 每月主题摘要与导出语言（2026-10-09）

`rhz_topic_changes(topic, days=30)` 按主题 key、名称或 id 取主题子树在这段时间里新增的论文（带 tldr）、
它们带来的资产（带边类型）、直接挂到主题上的资产和新矛盾数，Claude 据此写"本月新增 / 改变了什么 / 未决矛盾"。
名称只按精确匹配解析，匹配不到时返回候选名。RXF 的 `language` 字段现在落到别名表：汉字别名一律 zh，
其他文字的别名取导出声明的语言（ja、de…），中文导出里的拉丁字母名仍记为 en（导出规则要求主题和方法名用英文）；
论文节点的 attrs 也记下 `language`。

## Anthropic API 后端（2026-10-09）

设置里的生成式判定新增 `anthropic`：三类窄判定（主题关系、上下位、复习题）各发一条结构化输出请求（`output_config.format` 为封闭 JSON
Schema，effort low，开启服务端安全回退），论文文本不会为别的用途发出。默认模型 `claude-opus-5-5`，可在设置里改。密钥不进
settings.json：环境变量 `ANTHROPIC_API_KEY` 优先，其次系统凭据存储（keyring）；设置页和 `rhz settings secret` 写入。SDK 或密钥
缺失、认证失败、限流、网络错误时都退回审核队列（限流后暂停一分钟，认证失败后直到换密钥），不会让摄入或重算失败。
三类判定的提示词和 schema 抽到 `inference/prompts.py`，本地小模型和 API 后端问的是同一个问题。安装包带上 `anthropic` 和
`keyring`（`pip install ./backend[api]`）。

## 主题关系 agent（2026-10-10）

选用 Anthropic API 后，主题之间的关系（主题关系项：合并 / A 属于 B / B 属于 A / 不同；以及两边都是主题的合并项）改由一个
Claude agent 判断。它先用三个只读的本地工具查看资料库：`topic_info`（定义、别名、上下位、打了这个标签的论文和资产）、
`shared_material`（两个主题共有的论文和资产、已有的上下位边）、`search_topics`（附近的主题），然后在该项允许的动作里选一个，
附把握度和一句理由（结构化输出，每项最多 6 次请求，effort medium，开启安全回退）。结论写在审核项上，并按审核项的去重键
记在 KV 表里：重算会重新生成待审项，结论随之回到项上，不会再次计费。agent 不做决定：审核页显示"Claude 建议：…"并把建议的
按钮设为主按钮；"采纳有把握的建议"会把把握度不低于 80% 的建议逐条作为普通决策写入，可在决策记录里撤销。新摄入出现未判断的
主题项时、以及每晚任务里，会自动排一次 agent 任务；也可以在审核页点"请 Claude 判断"，或运行 `rhz agent-review [--apply-min 0.8]`。
发给 API 的只有主题名、定义、别名和论文标题 / tl;dr 第一句。

同时修了 0.1.7 的一个问题：重算会重放每份导出，物化时向推理后端要的上下位判断和复习题因此每次重算都会重新请求（用 API 时
就是重复计费）。现在这些生成式判断按（后端、模型、问题）记在 KV 表里，重算直接取用；`test_rebuild_does_not_ask_the_backend_again`
在旧代码上失败、在新代码上通过。

## 主题整理按钮（2026-10-10）

选用 Anthropic API 后，主题页多一个"请 Claude 整理"。Claude 用四个只读的库工具（主题概况、带标签条目的分页列表、附近主题、
两主题的共有材料）查看这个主题，然后提出：定义（仅当主题还没有定义）、别名、已存在主题中的上位 / 下位 / 应合并者、挂错的条目，
每条带把握度和一句理由。提议先对照资料库检查：另一个主题必须存在、你标过"不同"的组合不再提、已有的上下位边和别名不重复提、
挂错的条目必须真的带这个标签。通过检查的提议进审核队列，新种类"整理建议"：每条对应一个普通决策（`create_topic` 写定义、
`add_alias`、`add_edge is_a`、`merge`、`edge_status rejected` 去标签），采纳后可在决策记录里撤销；跳过的提议保留去重键，再次整理
不会重复出现。"采纳有把握的建议"也覆盖这类条目。主题页显示上一次整理的两句概况和建议数量。也可运行 `rhz organise <主题>`。
代理循环抽成 `inference.agent.run_agent`，主题关系 agent 和整理 agent 共用（同样的结构化输出、安全回退、查找次数上限、错误处理）。

## 导入进度（2026-10-11）

从首页拖入或选择文件，现在是一次服务端批量导入：文件先整体上传到 `<数据目录>/imports/<批次>/`，服务端按内容识别 RXF、
按同名配对 PDF，再由后台任务逐个导入；进度（第几个、当前文件、每个文件的结果）记在 KV 表里。界面上是一个全局的导入对话框：
上传进度、导入进度、当前文件；导入期间整个界面不可操作（`inert`），快捷键失效，切换页面会被拉回原页。对话框可以最小化成
右下角的小进度条，但锁定不解除。因为进度在服务端，刷新页面、窗口最小化、甚至应用重启（任务会被重新排队并跳过已完成的
文件）后都能找回；任务意外结束则显示"中断"。完成后列出每个文件的结果，可对可修复的失败"修复后导入"，点"完成"才解锁并
清掉暂存文件。同一时间只允许一个导入（`POST /import` 409）。接口：`POST /import`、`GET /import/active`、
`POST /import/{批次}/repair`、`DELETE /import/{批次}`；任务种类 `ingest_batch`。收件箱文件夹的自动导入不受影响。

## 主题树整理按钮（2026-10-11）

选用 Anthropic API 后，主题全景页多一个"请 Claude 整理主题树"。Claude 用 `list_topics`（全部主题按规模排序、每页 60 个，带状态、
标签数和上位主题）翻看整棵树，必要时再用主题概况、共有材料和搜索细看，然后提出：合并、上下位、为两个以上现有主题新建
上位主题（名称 + 一句定义）、确认值得保留的候选主题、隐藏噪声主题。每次最多 25 条，逐条对照资料库检查（主题必须存在、
标过"不同"的组合不再提、已有的边不重复、新上位主题至少两个下位），通过的进入审核队列的"整理建议"。新上位主题是一条
包含多个决策的建议（`create_topic` 加每个下位的 `add_edge is_a`），采纳后每个决策都能在决策记录里撤销。全景页显示上次整理的
概况；命令行 `rhz organise-tree`。重复点击在排队期间会合并成一次。

## 外观设置与界面打磨（2026-10-11）

设置页第一块改为"外观"：界面语言、主题（跟随系统 / 浅色 / 深色）、主色（绿、青、蓝、紫、玫红、琥珀、石墨七种）。主题和主色
存为后端设置 `theme`、`accent`（桌面应用每次启动是新的 origin，localStorage 只做首屏猜测），`/health` 对已认证的界面一并返回，
启动时和语言一起采用；`rhz settings set theme dark` 同样可用。CSS 里主色只定义一个基色 `--accent-base`，浅色和深色的按钮色、
浅底色、字色都由 `color-mix` 推导，所以换主色时按钮、选中态、页顶的淡色渐变一起变。深色由 `data-theme="dark"` 或系统偏好
（未选择时）触发，两处共用同一组深色 token。index.html 里有一段首屏脚本和内联样式：在 bundle 到达前就应用上次的主题，深色模式
启动不再白屏闪一下。

同批打磨：窗口标题跟随页面（论文 / 主题页显示名称）；在任何页面按 `/` 聚焦检索框；页面切换有 180 ms 的淡入（尊重"减少动态效果"）；
导入最小化的小进度条移到左下角，不再与右下角的提示重叠；设置页"包含候选主题"复选框与按钮同行；浏览器标签图标换成真正的 logo。

**骨架屏**：每个页面首次请求在途时，原来的一行"加载中…"换成和该页内容同形的灰色占位（`components/Skeleton.tsx`）：
首页是六个数字块，检索是五条结果卡，论文页是标题区加两栏，主题页是标题区、角色筛选和三列，审核队列是左列表右详情，
主题全景是图区加右侧列表，决策是表格，设置是三个面板（外观面板不依赖请求，始终直接显示），卡片是一张闪卡，周报是两对配对卡。
`Loading` 组件多了 `skeleton` 参数选形状，页面懒加载的 Suspense 也用同一套。占位条用 `--line` 和 `--surface` 混色，浅色、深色
和每种主色下都成立；有一条缓慢的流光，整块在前 160 ms 内透明，请求很快返回时看不到闪烁；系统"减少动态效果"时两种动画都不动。
对辅助技术只报一次 `role="status"` 的"加载中"，占位条本身 `aria-hidden`。

## 导出指令第四版（2026-10-15）

按新的 RXF 导出文档更新了中英两版导出指令（`rxf-spec/instructions/` 与 `backend/rhizome/data/` 两份一致，契约测试照旧）：
字段、枚举和 `instructions_version`（"2026.10"）都没有变，变的是对内容的要求。第 9 条 boundary 要写明生物学前提和数学归纳偏置
的失效边界；第 11 条 ideas.text 脱离具体物种与基因故事，优先提炼可移植的局部算子、正则化、采样策略或无真值验证设计，barrier
要具体；第 13 条 io 用"输入模态/张量 → [核心数学机制] → 输出表征"；第 14 条 applicable_to 可含跨学科算法原语和可迁移的生物学
新场景；第 16 条 review_cards 围绕算子原理、假设死亡边界、无真值验证设计和防坑点出题。骨架里的注释同步，`exported_at` 注明填
导出当日实际日期。设计文档里的指令副本同步更新。

解析端的一处配合：用户给的文档里 `repo` 示例被聊天界面渲染成了 markdown 链接 `[https://github.com/](https://github.com/)...`，
照抄骨架的导出会原样带着这个形式，`normalize_repo` 会认不出而丢掉仓库。`rxf/schema.py` 现在在 `paper.url` 和 `methods.repo`
上把自动链接（链接文字就是 URL 本身）还原为纯 URL，和 DOI 去前缀一样在校验时静默处理；带真实标题的链接不动。
指令文件本身写的是纯 URL。

## Anthropic API 测试连接（2026-10-27）

设置 → 高级 → 模型，选了 Anthropic API 后，密钥栏旁多了"测试连接"。后端 `inference/anthropic_api.py::check()` 先用
`models.retrieve` 查一次模型（不计 token，同时验证密钥），再按判定请求同样的方式（同样的 beta 和安全回退）发一条
"Reply with the single word OK." 的最小消息，effort 为 low、max_tokens 256。成功时报告模型显示名、往返毫秒数和用掉的输入 /
输出 token；失败时 `code` 指出第一处问题（sdk_missing、no_key、auth、permission、model_not_found、bad_request、rate_limit、
server、network），界面按 code 给出中英文解释并附原始错误，密钥从不出现在返回里。路由 `POST /settings/anthropic/test`，
只需认证不需要可写；测试成功会 `reset_backend()`，所以因为早先一次认证失败而自我停用的后端会重新启用。命令行
`rhz settings test-anthropic` 输出同一份 JSON，失败时退出码 1。测试里用假客户端覆盖成功、各类错误、无密钥、模型不存在和
端点的密钥不回显。

## Claude API 面板（2026-10-27）

Anthropic API 的开关、模型和密钥原来藏在 设置 → 高级设置 → 本地模型 → 生成式判定 下拉里，选了才出现，用户找不到。现在设置页
一级多了"Claude API"面板（Claude Desktop 面板之下、高级设置之上）：一个"不使用 / 使用 Anthropic API"分段开关直接改
`inference_backend`（queue / anthropic），开启后显示模型、密钥、保存、删除和测试连接；没装 anthropic 包时显示说明。高级设置里
的"生成式判定"下拉保留（本地小模型只能在那里选），选了 Anthropic 时给一行提示指向上面的面板。

## 用 API 读新论文（2026-10-27）

首页多了一块"让 Claude 读新论文"（`components/ReadPanel.tsx`）：拖入 PDF，每个文件一个 `read_paper` 任务
（`inference/reader.py::read_paper`）。流程固定六步，进度写在 KV `job:<id>:progress`，`/jobs/{id}` 在运行中带出
`progress.step`，面板每两秒刷新：

1. **识别**：整个 PDF 作为 document 块（base64，带 cache_control）发给 Anthropic API，用结构化输出拿到 DOI / arXiv 号 /
   标题 / 年份 / 第一作者，effort low。
2. **查重**：在本地按 DOI（`work:doi:*`、别名、external_id）、arXiv 号折算的 DOI、标题（别名和规范名归一化后比对）找已有论文。
   找到就停，结果 `duplicate` 带已有论文链接；只花了一次小请求。面板上的"仍然审读"用同一份暂存文件以 `force=True` 重排任务。
3. **审读**：同一会话继续（前缀缓存命中），审稿提示词就是你自己的 deep-review-v2（原样放在
   `backend/rhizome/data/deep-review-v2.md`，`prompts.review_prompt()` 读出），所以软件里生成的报告和聊天 Project 里的走同一套
   步骤；effort high，max_tokens 16000。该提示词规定分析用中文，界面为英文时报告仍是中文。
4. **导出**：再续一轮"导出 RXF"。system 提示里带着用户 Project 里那份导出指令（`rxf/guide.instructions`，中英随界面语言）
   和当前词表（`services/vocab.export_vocab`），所以主题优先落到已有规范名。要求 prompt_version `deep-review-v2`、
   depth deep、exported_at 当天、没有 user_insights、ideas 的 origin 全为 model。
5. **校验**：`load_rxf`；不通过就把校验报告发回去修一轮（`REPAIR_ROUNDS = 1`），仍不通过结果为 `invalid`，报告和 YAML 原样
   返回给面板。
6. **存入**：`pipeline.ingest.ingest_text`，和收件箱文件完全一样（L0 保存 YAML 和 PDF，召回照跑）。审稿报告存进 rawstore
   （kind `report`，.md），sha 记在该 Extraction 的 `meta.report_sha`，同时记 `meta.reader`（模型、prompt 版本、token 用量）。
   论文页的导出卡片里多了"Claude 的审稿报告"折叠块。

可用性由 `reader.availability()` 决定：推理后端是 anthropic、装了 anthropic 包、有密钥；`/stats` 带 `reader`，`/read/status`
单独可查；不可用时面板只显示原因和去设置的链接。路由：`POST /read`（multipart，非 PDF 跳过，暂存在 `<data>/reads/<批次>/`，
成功后删除，重复或失败保留以便重跑）、`POST /read/{job}/force`。命令行 `rhz read a.pdf b.pdf [--force]`。
所有 API 调用带 `server-side-fallback` beta 和 `fallbacks="default"`；任何 API 错误以 `ReaderError` 结束任务，错误信息不含密钥。

这是设计原则"LLM 在外，软件在内"的一处有意偏离：整篇论文离开本机。所以它两次选择加入（选 Anthropic 后端并存密钥；每次
由用户为具体文件点下），面板提示里写明整篇论文会发出并计费。测试（`test_reader.py`）用脚本化客户端覆盖完整路径、查重短路、
force、修复一轮、API 错误、截断、路由暂存与任务执行；真实 API 路径未在 CI 中联网验证。

## 首页改版：Ledger（Modernist 设计系统，2026-10-27）

首页按 Claude Design 里的"1a Ledger"稿子重做（提交 89335d9，由设计项目"Send to Claude Code Web"发起的会话完成；本节记录
它和后续修补）。一张带 2px 分隔线的"账页"，宽 1280，Archivo 字体：第一行是日期、大标题和搜索（输入即出前 6 条结果的下拉，
方向键选、回车进完整检索页）加"今日"三项（待复习卡、待审条目、近 7 天捕获的论文）；第二行六个资产计数块带 7 天增量；第三行
三栏：存入论文（RXF 拖放、收件箱、"让 Claude 读新论文"）、最近捕获（最新 5 篇，来源 / 时间 / 深度 / 资产数）、召回（Ctrl+Enter
提交，结果带相关度条和"上次看是几天前"）。

后端：`/stats` 多了 `week`（近 7 天按类型的新增数）、`week_days`、`recent`（`services/views.py::recent_works`）；`/recall` 多了
`seen_days`（`services/recall.py::days_since_seen`，`forgetting` 由它推导）。新增 token：`--accent-deep`、`--accent-press`、
`--divider`、`--sunk`、`--font-display`、`--space-1..8`；主色预设加了 `red`（#ec3013，Modernist 的强调色）并成为默认，绿色
仍可在设置里选。顶栏改成 56px 的 Modernist 栏（下划线当前页、红色队列计数、方形中英切换），品牌标识换成四格方块：顶栏、
浏览器图标和桌面应用图标（`docs/logo.png` 重新生成，`npm run icons`）一致。其他页面暂时沿用原来的圆角卡片样式，只换了顶栏和
token，迁移是下一批。

修补：首页加载态的骨架换成和六格一致的形状；删掉首页旧版遗留的六个翻译键和 `.todo` 样式；叶子 logo 组件不再使用，已移除。

## 内页迁入 Modernist 系统（2026-10-28）

首页改版后其余页面还是圆角卡片、胶囊标签、衬线标题，和顶栏、首页是两套语言。这次没有逐页重写 JSX，而是在 `styles.css` 的
token 和基础组件层做迁移：`--radius`、`--radius-sm` 归零，`--shadow-1` 取消（菜单、提示仍可浮起），`--surface` 等于底色、
`--bg-elev` 改为下沉色，`--line` / `--line-strong` 由墨色透明度推导（深色自动成立），`--font-sans` 和 `--font-serif` 都指向
Archivo（Inter 和 Source Serif 4 两个字体包已移除）。标题 800 字重、紧字距；h3、区块标签、徽章、表头统一为 11px 大写字母间距
0.08em；输入框下沉底、1px 墨线；按钮 13px 700 字重、透明底、主按钮强调色填充、选中态墨色填充（与中英切换一致）；页头下加 2px
分隔线；通知 2px 边；徽章、药丸、筛选片、面包屑、进度条、骨架条全部方角；检索页的搜索条改成和首页同款的下沉框加强调色按钮；
复习卡片改为 2px 墨线框；空状态改实线下沉底；主色色板改为方块。首页"近 7 天捕获的论文"改为跳到论文检索列表。

九个页面在浅色和深色下各截图核对。

**图谱（同日补做，没有设计稿，按同一语言推演）**：主题全景的 sigma 节点改为方块（`@sigma/node-square`），标签用 Archivo 600
直接排在方块右侧、不加光晕；悬停时方块外画一圈强调色、标签装进 2px 墨线框（`TopicGraph.tsx` 自定义 `defaultDrawNodeLabel`
/ `defaultDrawNodeHover`）；边用墨色细线，悬停邻边加粗成墨色，非邻居褪成线色。论文页的局部图（cytoscape）节点改为矩形，中心
节点加 2px 墨线边框，候选节点半透明加同色描边，标签 Archivo 600；边仍按类型着色（这是语义，不是装饰）。图例、徽章前的点、
边分组标题的点、主题列表的社区点全部改成方块。两个图在浅色、深色下用软件 WebGL 截图核对过。

## 导入：取消按钮与"导入时是否推理"开关（2026-10-28）

静态审查导入路径的结论：选了 Anthropic API 或本地小模型时，`materialize_rxf` 里的 `_make_cards` 会对每个没有导出卡片的资产
同步调一次 `judged("make_card")`（串行、每次一条请求），新主题的上下位判断 `judge_breadth` 也走同一通道；此外每篇导入前还有
串行的 OpenAlex、NCBI accession、GitHub repo、NCBI Taxonomy 校验。这两类是慢的来源。这次先给用户两个控制：

**取消**：导入对话框运行中多了"取消导入"。`services/imports.cancel()` 同时设进程内标志（`imports.CANCELLED`，同进程的 worker
线程立刻看到）和 KV 里的 `cancel` 标志（跨进程、排队中的批次也能收到）。`run_batch` 把 `inference.cache.CANCELLED` 上下文
变量设为"本批是否被取消"，所以正在进行的文件里后续的模型调用会立即停下（`judged()` 返回 None，走模板），文件本身照常完成并
提交，不会留下半截；下一个文件前检查标志（KV 用列选择绕过 identity map 读新值），停下后状态为 `cancelled`，`remaining` 为未
处理数，未处理文件留在暂存目录。对话框显示"还有 N 个文件没有处理"，提供"继续导入"（`resume()` 重新排任务，只做没结果的
文件）和"完成"（放弃并清理）。路由 `POST /import/{batch}/cancel`、`POST /import/{batch}/resume`。

**导入时是否推理**：设置 `infer_on_import`（默认开）。`inference/cache.py` 新增上下文变量 `INFER_ENABLED`；`judged()` 先查缓存，
命中照常返回，未命中且推理关闭时直接返回 None，不发请求。`ingest_text(..., infer=...)` 在整个导入期间设置它（默认取设置）；
批次在暂存时记下 `infer`，`/import` 的表单字段 `infer=0/1` 可对单次覆盖；`rhz ingest --no-infer` 同理。界面上：首页"存入论文"
里（选了模型后端时显示）和设置页 Claude API 面板里各有一个"导入时用模型出题和判断"复选框，改的是同一个设置；关闭时导入对话
框会提示这次不调用模型。审核队列的"请 Claude 判断"、整理主题、读新论文不受这个开关影响。

测试：排队中取消再继续、文件中途取消只停在当前文件之后、关闭推理后假后端零调用而缓存仍可用、表单字段覆盖设置。真实界面上
用一个每文件延时 6 秒的样例服务器走过取消和继续的完整流程。还没做的：把出题整体挪到导入后的后台任务、外部 ID 校验并发化。

## 主题全景：几百个主题也能看（2026-10-28）

用户的真实资料库有三百多个主题，原来的全景是一团灰色方块、标签互相叠压。原因有三：颜色来自夜间任务在整图上跑的标签传播，
几乎所有主题被并进同一个社区，于是整张图一种灰；力导向布局从随机位置出发、引力过大，全部挤成一团；标签逐个绘制，没有密度
控制。这次改法：

**颜色按 is_a 家族**：`views.topic_map` 不再读 KV 里的 `communities`，而是在画出来的主题之间对 `is_a` 边做并查集，成员
≥2 的连通块按大小编号作为 `community`，孤立主题 `community: null`（前端画成中性灰）。颜色于是对应"上下位关系把哪些主题
连在一起"，和图上的边一致。样例库里 325 个主题得到 23 个家族、130 个孤立主题。

**布局**：`TopicGraph.layout()` 先按大小排成斐波那契螺旋（大主题在中心、从一开始就不重叠），有 is_a 边时再跑 ForceAtlas2
（gravity 0.12、scalingRatio 60、adjustSizes、超过 150 个节点用 Barnes-Hut），最后 `graphology-layout-noverlap` 把方块推开
（margin 12）。

**标签密度**：sigma 的 `labelDensity: 0.16`、`labelGridCellSize: 140`、`labelRenderedSizeThreshold: 5`，每个网格里只有最大的
主题带标签，放大后逐级显示更多；悬停时邻居的标签强制显示、其余变淡。图右上角有 +、−、适配三个按钮。

**从列表找**：右侧列表顶上加了筛选框，输入即过滤；鼠标移到一行，图上把该主题移到视野中并高亮它和它的邻居（`focus`）。

## 审核队列："请 Claude 判断"每次的条数可调（2026-10-28）

原来每次点击固定判断 25 条（`inference/agent.py` 的 `DEFAULT_LIMIT`），界面没有地方改；命令行有 `--limit`。现在是设置
`agent_review_limit`（默认 25，1–500）：`review_with_agent(limit=None)` 读它，任务 `agent_review` 不带 `limit` 时也读它，
`rhz agent-review --limit` 不给时同样。`/review` 的 `agent` 摘要多了 `limit`，审核队列的"请 Claude 判断"旁边有一个数字框，
改了就写回设置（命令行和下次打开都用新值）；设置页 Claude API 面板里也能改。命中缓存的判断不占这个额度。

## 局部图：滚轮缩放（2026-10-28）

cytoscape 3.34 会先对鼠标滚轮做归一化（把每格折算成 3 个单位再除以 250），再乘以我们设的 `wheelSensitivity: 0.3`，结果鼠标
每格只放大约 0.8%，要滚几十下。现在 `LocalGraph` 关掉 cytoscape 的滚轮缩放（`userZoomingEnabled: false`），自己监听
容器的 `wheel`：按像素换算（行、页模式折算成像素），每事件夹在 ±120px，缩放系数 `exp(-px × 0.002)`，鼠标一格约 1.22 倍、
触控板小步平滑，以光标位置为中心；`minZoom 0.1`、`maxZoom 8`。图右上角加了和主题全景相同的 +、−、适配按钮。

## 导入提速：出题挪到后台，外部校验并发（2026-10-28）

上次静态审查找到的两个慢点，这次都处理了。

**出题挪到后台**：`materialize._make_cards` 不再在导入中同步调用模型。每个没有导出卡片的资产先查缓存
（`inference.cache.cached()`，只读不问），命中就写模型卡片；没命中先写模板卡片，并把 `[资产 key, 论文 key]` 记到 KV
`cards_pending`，排一个可合并的后台任务 `make_cards`。任务（`materialize.make_pending_cards`）逐个调 `judged("make_card")`，
答案替换同一个生成槽位里的模板卡片（`card_id` 对生成卡片按实体只留一个槽），并照常进缓存，所以 rebuild 时命中缓存、不再排队；
模型拒答的资产保留模板。每 10 个提交一次并写进度；一次最多 500 个，剩下的再排一个任务。只有 `can_ask()`
（配置了模型后端且本次导入允许推理）时才记入待办，所以关掉"导入时用模型"或取消导入都不会事后补调。新主题的上下位判断
`judge_breadth` 仍在导入中同步做（它决定要不要进审核队列，一个新主题最多几次）。

**外部校验并发**：`ingest._ingest_text` 里 OpenAlex 查询、NCBI Taxonomy 查询和 `_check_ids` 现在同时进行；`_check_ids`
先在主线程做格式检查和"库里已验证"判断（只有这一步用 session），剩下的 accession / 仓库检查用最多 6 个线程并发。NCBI 的
3 次/秒间隔由 `verify.py` 的锁保证，不受影响。`rhz ingest --move` 直接写库的路径排出的 `make_cards` 任务由下次运行的服务处理。

测试：导入不再出现 `local_llm` 卡片、待办非空；跑完任务后模板被替换、待办清空；rebuild 零调用且不再排队
（`test_rebuild_does_not_ask_the_backend_again`）；四类校验各延时 0.25 秒时导入耗时明显小于串行之和
（`test_external_lookups_run_side_by_side`）。

## 读新论文：大 PDF 走 Files API（2026-10-28）

Anthropic 单次请求上限 32 MB，PDF 内嵌时是 base64（体积乘 4/3）再加提示词，所以内嵌实际只容得下约 24 MB。`reader.py`
现在按大小分流：不超过 `INLINE_PDF_BYTES`（22 MiB）照旧内嵌；更大的先用 Files API 上传一次（`client.files.upload`，
单文件上限 500 MB），文档块的 source 改为 `{"type": "file", "file_id": ...}`，识别、审读、导出各轮都引用同一个 id，提示缓存
行为不变；`read_paper` 用 try/finally 在结束时删除上传的文件（成功、重复、校验失败、异常都删，删不掉只记日志）。上传失败
归为 ReaderError。返回值多了 `transport: inline | file`。600 页的模型读取上限仍然存在，与传输方式无关。
本地 200 MB 的 `MAX_PDF_BYTES` 检查保留。测试：大文件上传、各轮引用、结束删除；小文件不上传；中途失败也删除。

## 导入对话框：同一篇论文的第二份导出（2026-10-29）

同一篇论文（DOI、OpenAlex id 或标题加年份匹配）再导一份不同的 RXF 时，后端一直是两份都保留并在结果里列出
`existing_exports`，但批次结果只带了少数字段，对话框看不到。现在 `services/imports` 把 `existing_exports` 和 `replaced`
一起写进批次结果；对话框里这一行显示"这篇论文之前已有 N 份导出，两份都保留"，旁边"用这份替换旧的"按钮发送
`POST /decision` 的 `retract` 决策（`extraction_ids` 为旧导出，`reason: replaced`），和 `rhz ingest --replace` 走的是同一条
路：可在决策记录里撤销，随后自动排一次 rebuild。字节完全相同的文件仍显示"库里已有"，不写任何东西。

## 真实模型与论断比较（2026-12-22）

**模型改走 ONNX Runtime。** 不再依赖 torch / sentence-transformers；安装版自带运行库（onnxruntime + tokenizers，冻结后约
46 MB），模型文件在设置页选中后下载。`ml/hf.py` 的 `MODELS` 固定每个模型的仓库、commit、文件大小和 sha256，下载可续传、
校验后才启用；`HF_ENDPOINT` 可指向镜像。新增 `e5-small`（multilingual-e5-small，8 位，135 MB）。每段文字单独过模型、多线程
并行：8 位模型的结果会随批次变化（重排分数最多差 0.27），单独跑既稳定又更快。

- 设置页选模型：先下载（可停止，期间资料库照常用旧模型），完成后自动切换并重算；进度写在任务的 `progress` 里。下载在
  独立线程里跑，不挡导入。命令行：`rhz models list`、`rhz models download`。
- 重排和 NLI 的分数按两段文字的哈希存进 `vector_cache`，重算不重复计算。
- `tokenizers` 限定 `<1`：1.0 的 API 不同且尚未正式发布。

**论断比较。** 两条论断由 NLI 双向判断，取较弱的方向：双向蕴含 ≥0.95 才自动合并，双向矛盾 ≥0.9 进矛盾审核，单向蕴含
≥0.98 才记为"也支持"。其余的，重排分数够高或双向都倾向蕴含时问一次。NLI 会把互不相干的两条论断判为矛盾，所以矛盾还要求重排
分数不低于 `claim_related`（0.001，只排除毫不相关的）。在 SciFact 的 1,078 对论断上：矛盾对找出 157 / 250（旧规则 214），
误报的无关邻居 4 / 725（旧规则 168）；自动合并 5 次全对（旧规则 24 次里错 13 次）。

**审核。** 两条论断的合并项多了"互相矛盾"，默认选项改为"不同"；两侧列出论文、年份、证据、证据类型和适用范围。"互相矛盾"是
新的决策操作 `contradict {a, b}`：持其中一条的论文都记为反对另一条，之后导入的论文也一样，可撤销。

**请 Claude 判断**扩展到论断合并项和矛盾项：一次请求，内容是两条论断和各自最多 5 篇论文的标题、年份、tl;dr、证据句和适用
范围，不发全文。结论同样按 `dedupe_key` 缓存。"采纳有把握的建议"不包括合并两条论断，需要逐条确认。

测试：`test_onnx_models.py`（微型 ONNX 模型和本机假 hub）、`test_claims.py`。未做：`topic_relation_min`（0.15）和 e5-small
的两个相似度阈值只是起点；Claude 判断论断的准确率没有测过。

## 图表与图谱重做（2026-12-22）

**主题页**：原来"研究这个主题"和"可用于这个主题"的论文混在一起（"GRN inference"显示 32 篇，真正研究它的只有 8 篇）。现在页首
一行切换范围（研究它 / 可用于它 / 全部，地址栏参数 `scope`，默认前者；没有论文研究它时显示全部），下面的图和五栏都跟着变。新增三块：
每年论文数（点某一年即筛选，参数 `year`）；方法 × 数据表，数字是两者都出现的论文篇数（导出文档没有记录方法用在哪份数据上，表下
写明了这一点），点数字列出论文和各自的角色；"论文之间的分歧"，每行是两个对立论断，一个方块一篇论文，填充表示证据强度。
数据来自 `services/views.py` 的 `topic_overview`、`topic_papers`。在 3,000 篇论文、5 万条边的合成库上约 0.1 秒：按类型写进 SQL 时
SQLite 会从每个方法出发逐篇比对（4–6 秒），所以改为一次读出这些论文的边，在 Python 里计数。

**论断页**：支持和反驳左右对照（`claim_balance`），右侧按对立论断分组，每行有年份、证据位置、证据类型与强度、适用范围，可以直接确认
或拒绝；有年份的论文不少于三篇时，上方画出逐年分布。

**局部图**：两跳以内的网状图不可读（67 个节点、145 条边），改为从左到右三列：中心条目、直接相连的条目、与它共同关联最多的条目，
每列按类型分组，关系写在行内。类型可以开关（物种和模态默认隐藏），关系可以筛选。点击先在右侧预览，再决定打开页面或以它为中心。
太大时保留最相关的节点而不是最早的：直接相连的占三分之二，其余留给第二跳，按共同邻居数排序。预览用 `?touch=false`，不算"看过"。

**主题全景**：上下位主题排成一块（`components/mapLayout.ts`，没有随机数，同一个库每次画出来都一样），块与块按共同论文靠近；
连线表示共同论文。主题一律是绿色，不再借用论文、数据、方法的颜色。方块大小可以按论文、数据、方法、思路、论断切换，悬停显示各类
数量。标签不会互相遮挡，缩小时先写大的主题。接口里 `community` 改名为 `family`，新增 `shared`；被否决的主题不再出现。

两个图都改成页面自己的 HTML / SVG，颜色跟随主题切换（原来切到深色后标签仍是深色），不再需要 cytoscape、sigma、graphology：
论文页脚本从 453 KB 降到 21 KB，全景页从 184 KB 降到 14 KB。另外，"正式""强"这类标签不再是和错误一样的红色。
测试在 `tests/test_views.py`。

## 召回：按问题查找，说明理由，提示矛盾（2026-12-22）

原来把整段文字当成一个查询：和整份计划都像的资产几乎没有，装上重排模型后又被 0.35 的门槛挡掉，平均每份计划不到 1 条结果。
现在 `services/questions.py` 用规则把文字拆成最多 12 个问题（列表、句子、"然后 / then" 连接的步骤；去掉"写论文""周五前发给合作者"
这类不涉及内容的步骤；更长的计划把相邻的短步骤合在一起问），不调用模型，同样的文字结果总是一样。最多读 8,000 字。

`services/recall.py` 的 `recall_plan` 对每个问题单独搜索，重排总量控制在约 96 对，耗时和原来差不多（示例库约 2.5 秒）。先取每个
问题最好的一条，再取第二条，每个问题最多 3 条，总数默认为问题数的两倍（5–20 条）。确认过的主题也会出现。返回：

- `questions`：拆出的问题和各自的结果数，0 表示库里没有；
- 每条结果的 `matches`：回答哪个问题、共同的词（没有则只是意思相近）、是否通过别名匹配；`good` 表示分数不低于 `recall_good`（0.5）；
- 论断的 `conflicts`：你确认过的对立论断（`confirmed`）、审核队列里还没处理的（`unreviewed`，每条最多 2 个），以及直接反驳它的论文。

测量：2,000 篇 SciFact 论文，把 3 或 5 个互不相干的问题连成一段，看有多少问题的原文出现在结果里（两列的计划数不同，数字只看方向）。

| | 原来 | 现在 |
|---|---|---|
| 本地模型，3 个问题，最多 6 条 | 5 / 36 | 14 / 24 |
| 本地模型，5 个问题，最多 10 条 | 6 / 45 | 19 / 30 |
| 内置算法，3 个问题 | 9 / 36 | 13 / 36 |
| 内置算法，8 个问题，最多 16 条 | 11 / 48 | 18 / 48 |

重排模型的 `recall_min` 因此从 0.35 改为 0.05：56 个问题里找到 40 个（原来 24 个），每个问题约 2.4 条。分数在 0.5 以上的，约四分之三
正是问题对应的论文；以下的约三分之一，所以界面只给前者标"匹配度高"。自己设过 `recall_min` 的不受影响。

界面：首页的结果移到三栏下方，每个问题一行。MCP 的 `rhz_recall` 返回同样的结构（原来是列表），不再默认只给 5 条，并要求 Claude 遇到
`conflicts` 时两边都说；`rhz --json recall` 仍是列表。未做：判断计划本身的假设是否和库里的论断矛盾；"资料库问答"。
测试在 `tests/test_recall.py`。

## 知识层升级（2026-12-24，v0.1.23）

分阶段实施、验收结果和与规格的偏差见 [knowledge-upgrade-status.zh.md](knowledge-upgrade-status.zh.md)，评估方法见
[knowledge-benchmark.zh.md](knowledge-benchmark.zh.md)。这里只列代码位置。

| 能力 | 代码位置 |
| --- | --- |
| 证据与原文索引（可重建，分段运行，模型未变的向量不重算） | `pipeline/{evidence_index,chunking,pdf}.py`，表 `document_chunk`、`chunk_embedding`、`document_source`、`document_link` |
| 三路合并检索与命中片段 | `services/{search,evidence_search,document_search}.py` |
| 论文附带的文件：归属、状态、重新读取 | `services/documents.py`，`rhz attach`、`rhz reindex` |
| RXF v2 与 v1 并存 | `rxf/{v2,schema,loader,guide,repair}.py`，`rxf-spec/schema/rxf-v2.schema.json` |
| 四种阅读方式，可续跑，按步存结果 | `inference/{reading_runs,reader,contexts,reconcile}.py`，`services/readings.py`，表 `reading_run`、`reading_stage` |
| 提示词（随包发布，带版本号） | `data/open-reading-v1*.md`、`deep-review-v3*.md`、`reconcile-v1.md`、`relation-review-v1.md`、`reread-v1.md` |
| 概念、跨论文关系、扫描进度 | `services/{concepts,relations,discovery_state}.py`，`pipeline/relation_rules.py` |
| 按需重读：本机预览与发送分开 | `services/rediscover.py`，`inference/reread.py` |
| 评估与规模测试 | `services/extraction_bench.py`，`tests/test_extraction_bench.py`，`tests/test_knowledge_scale.py` |

迁移 0006（索引与文件）、0007（阅读记录）、0008（扫描进度）只加表，不改动已有内容。升级前自动备份。

同时修正：撤销一次合并后，两边的复习卡会各自回到原来的条目，学习进度不丢；以前卡片会留在被并入的一侧。

## 还需要你来做的（M0）

- 做一次 30 篇论文的阅读对比（[步骤](knowledge-benchmark.zh.md)），再决定要不要把 `dual` 设为默认。
- 导出指令已按设计文档 10-04 版定稿（见上一节）；用一段时间后若再出现校验失败，把错误报告贴回来改规则。
- 预注册 benchmark 问题和门槛：按 `rhz bench` 的格式写 `questions.yaml`，放在仓库之外（含个人数据）。
- 准备 G3 标注集（约 100 对实体、50 对论断），用来校准规范化阈值和 NLI。
- 在设置页"本地模型"里选 multilingual-e5-small（再按需选重排和 NLI），用几天后看合并和矛盾是否合理。
