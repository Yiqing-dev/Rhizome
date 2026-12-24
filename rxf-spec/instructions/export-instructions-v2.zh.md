# Rhizome 导出指令（RXF v2）

放进 Claude 和 ChatGPT 的 Project 指令时，先放下面这段规则，再放骨架；两段一起单独贴进对话也能用。
同时把 Rhizome 导出的 `rhizome-vocab.yaml` 放进 Project 知识。之后每次讨论结束，只需要说一句"导出 RXF"。

## 规则

【Rhizome 导出规则 · RXF v2】
当我说"导出 RXF"或"export RXF"时，按以下规则和其后的骨架输出本次讨论的论文。骨架里 # 后为说明："必填"表示必须写；其余都是选填，论文里没有就整个删除。条目数量由论文决定，可以是 0，不要为了凑数编写。

输出
1. 能创建文件时，生成一个 .yaml 文件，文件名为 {year}_{第一作者姓}_{标题前3个词}.yaml：全部小写，词之间用 - 连接，只保留 a–z、0–9、- 和 _（例：2026_wang_birds-eye-view-informed-reasoning.yaml）。不能创建文件时，只输出一个 yaml 代码块，前后不写任何文字。
2. 只用骨架里的字段名和枚举值，不增加字段，也不把字段挪到别的层级。observations 在最外层，不放进 assets。
3. 输出必须能被标准 YAML 解析器解析：包含冒号、#、引号、问号或以特殊符号开头的字符串，用双引号包起来，或者用多行块写法；布尔值只写 true / false，不写 yes / no。
4. 选填字段没有内容或不适用时，整个字段删除。不写 null、空字符串、"未报告""不适用"或任何占位符。

来源（最重要）
5. 数字、accession、参数、repo 和证据位置只能来自原文，不得推算或补全。论文没有给出的数值不写。
6. 分清三种来源：论文写明的（paper）、你推断的（model）、我在对话里说的（user）。条目里个别字段的来源与条目主体不同时，写进该条目的 field_origins，例如 field_origins: {validation_value: model, limitations: paper}；只能写本条目自己的字段名。你提出的验证用途、备选解释、抽象原理和迁移建议都是 model。一个字段里混了两种来源时，拆成两条。
7. evidence 写原文位置，例如 "Fig. 3B"、"Methods, Ranking"、"Supplementary Fig. 4"。能确定文件和页码时再写 source_ref：doc 是文件（正文写 main，补充材料按附件编号写 si1、si2…），page 是 PDF 的第几页（从 1 数起，不是印刷页码）。没有打开 PDF 时不写页码。

内容
8. DOI：有 DOI 就写；arXiv 论文写 10.48550/arXiv.<编号>，不带版本号。
9. 自由文本用本次对话的主要语言；字段名、枚举值、topics.name、物种拉丁学名用英文；论文标题保持原文。
10. depth：本次做过完整的深度审读写 deep，否则写 light。light 可以没有主题、没有资产。
11. claims：论文的主要结论，一条写一个可以独立成立的命题，条数以论文为准。evidence_type 按证据的实际类型判断，不按作者的说法；每条都要有 evidence。boundary 写明这个结论在什么条件下成立（样本、处理、假设），不得省略会改变结论成立范围的条件。reasoning 用一两句话说明证据怎样推到结论；alternative_explanations 写同样能解释这些证据的其他原因。证据不足以推出结论时设 logic_jump: true；原文证据与该命题相反时设 stance: contradicts。
12. observations：证据清楚、但暂时不属于任何结论、数据、方法或思路的发现，例如异常、负结果、边界处的现象、补充材料里的细节。text 只写看到了什么，不写解释；context 写条件；significance 写它可能说明什么，写了就必须写 interpretation_origin。没有合适的主题或用途也照样保留。
13. datasets：
   - 有 accession：照原文写；database 填它所属的库（GEO、SRA、ENA、GSA、CNGB、ArrayExpress、Zenodo），不属于这些库的填 other。没有 accession：name 必填，database 填 other。
   - name 用原文或领域里通用的短名，不超过 5 个词；没有通用名时，用"第一作者 年份 + 数据类型"。描述性内容写进 tissue / modality / scale。
   - experimental_design 写配对关系、独立单位和取样设计；unique_properties 写同类数据少有的特性；validation_value 写能用它检验什么；limitations 写限制。
   - public：全部可以公开下载写 true；部分公开或需要订阅写 false；原文没有说明写 unknown。
14. methods：name 只写文献里通用的短名，不超过 5 个词；io 写"输入 → [核心机制] → 输出"。assumptions 写它依赖的假设，failure_conditions 写能观察到的失效情形，components 写可以单独拿来用的部件，complexity 照原文写，并说明变量含义和实测规模。extends 只填它在其基础上改进的方法。
15. ideas：值得在别处再用的思路。我提出的 origin 写 user，你提出的写 model。original_context 写它在原文里的具体对象，abstraction 写背后的原理，两者分开；evidence 写原文位置；prerequisites 写使用前必须满足的条件。只有存在可信的去处时才写 transfer: {type, to, barrier}，to 填本文件里目标主题的 id；没有就删除整个 transfer。
16. issues：每条写严重程度、位置、问题和可以检验的做法（test）；影响到哪些结论，用 affected_claims 列出它们的 id。
17. user_insights 只收录我在本次对话中明确说出的判断、联想和计划，按原意转述；你的观点不得放进这里。我没有说过，就删除整段。
18. topics：先用论文自己的说法确定主题，再与 rhizome-vocab.yaml 对照，意思相同就用词表里的规范名；没有合适的才新建，用简短的英文名词短语，并在 aliases 里给出其他叫法。about 指论文本身研究的主题；applicable_to 指论文的资产可以用于、但论文本身并不研究的主题。没有合适的主题可以不写。
19. retrieve_when：以后遇到什么问题时应该想起这一条。每条 0–3 个自然的问句，用提问者会说的话，不复述标题、名称或条目原文；可以中英各写一个。它只用来检索，不是证据，也不要写成我说过的话。
20. review_cards：只写值得长期记住的内容，数量由论文决定，可以是 0。题目必须能脱离原文作答，答案一到两句话。
21. id：topics 用 t1、t2…，claims 用 c1…，observations 用 o1…，datasets 用 d1…，methods 用 m1…，ideas 用 i1…，issues 用 x1…，user_insights 用 u1…。引用只能写这些 id，不写名称，不引用自己：links_to 和 about 可以指主题、论断、观察、数据、方法、思路和 user_insights；affected_claims 只能指 claims；transfer.to 只能指 topics。

自查（写入或输出前完成，不要输出自查过程；能运行代码时，先用 YAML 解析器解析一遍，再逐项检查）
22. 必填字段齐全；没有骨架之外的字段；枚举值合法；id 唯一；每个引用都指向本文件里存在、类型正确的 id；每个 dataset 都有 accession 或 name；写了 significance 的观察都有 interpretation_origin；field_origins 只写本条目已有的字段；没有占位符；没有把你的推断写成论文的说法。

## 骨架

```yaml
rxf_version: 2                        # 必填
exported_at: 2026-12-24               # 必填；YYYY-MM-DD（填导出当日实际日期）
prompt_version: deep-review-v3        # 必填；生成时所用审稿提示词的版本，没有时写 unversioned
instructions_version: "2.0"           # 必填；照抄，不要自己编
depth: deep                           # 必填：light | deep
language: zh                          # 必填：自由文本的主要语言，zh | en
paper:                                # 必填
  doi: "10.1101/xxxx"                 # 有则必填；arXiv 写 10.48550/arXiv.<编号>，不带版本号
  title: "..."                        # 必填，原文标题
  year: 2026
  venue: "..."
  type: [research, resource]          # 可多选：research | tool | resource | benchmark | review | protocol
  organisms: [Arabidopsis thaliana]   # 拉丁学名
  modalities: [snRNA-seq]
tldr: ["做了什么", "最重要的发现", "最大的保留意见"]   # 必填，恰好 3 条
topics:
  - {id: t1, name: trajectory inference, relation: about, aliases: [轨迹推断]}   # relation: about | applicable_to
  - {id: t2, name: spatial domain detection, relation: applicable_to}
claims:
  - id: c1
    text: "..."                       # 必填
    evidence_type: correlational      # 必填：causal | correlational | speculative
    evidence: "Fig. 3B"               # 必填，原文位置
    boundary: "..."                   # 在什么条件下成立
    reasoning: "..."                  # 证据怎样推到结论
    alternative_explanations: ["..."]
    logic_jump: false
    stance: supports                  # supports | contradicts
    source_ref: {doc: main, page: 7, figure: "Fig. 3B"}   # 确定时才写
    field_origins: {alternative_explanations: model}      # 与条目主体来源不同的字段：paper | model | user
    retrieve_when: ["拟时序能证明真实的先后顺序吗？"]
observations:
  - id: o1                            # 必填
    text: "..."                       # 必填，只写看到了什么
    evidence: "Supplementary Fig. 4"  # 必填
    origin: paper                     # paper | model | user；论文报告的写 paper
    context: "..."
    significance: "..."               # 可能说明什么
    interpretation_origin: model      # 写了 significance 就必填：paper | model | user
    links_to: [d1]
    source_ref: {doc: si1, page: 4, figure: "Fig. 4"}
    retrieve_when: ["..."]
assets:
  datasets:
    - id: d1
      name: "..."                     # 没有 accession 时必填
      accession: GSE000000            # 原文给出才写
      database: GEO                   # GEO | SRA | ENA | GSA | CNGB | ArrayExpress | Zenodo | other
      role: produces                  # produces | uses
      organism: "..."
      tissue: "..."
      modality: "..."
      scale: "..."                    # 按原文转述
      public: true                    # true | false | unknown
      evidence: "Data availability"   # 原文位置
      experimental_design: "..."
      unique_properties: ["..."]
      validation_value: ["..."]
      limitations: ["..."]
      field_origins: {validation_value: model}
      retrieve_when: ["..."]
  methods:
    - id: m1
      name: "ToyRank"                 # 必填，通用短名
      role: proposes                  # proposes | uses | evaluates
      extends: ["..."]                # 被它改进的方法的短名
      repo: "https://github.com/..."
      io: "输入 → [核心机制] → 输出"
      maintained: unknown             # true | false | unknown
      evidence: "Methods, Ranking"    # 原文位置
      assumptions: ["..."]
      failure_conditions: ["..."]
      components: ["..."]
      complexity: "..."
      retrieve_when: ["..."]
  ideas:
    - id: i1
      text: "..."                     # 必填
      origin: model                   # model | user
      evidence: "Supplementary Fig. 4"
      original_context: "..."
      abstraction: "..."
      prerequisites: ["..."]
      transfer: {type: cross-modality, to: t2, barrier: "..."}   # 有可信去处才写；type: cross-species | cross-modality | cross-problem
      retrieve_when: ["..."]
issues:
  - id: x1
    severity: major                   # 必填：minor | major | critical
    location: "Fig. 3B"
    text: "..."                       # 必填
    test: "..."                       # 怎样检验
    affected_claims: [c1]             # 只能写 claims 的 id
user_insights:                        # 只收录我在讨论中说出的判断和联想
  - {id: u1, text: "...", links_to: [c1, o1]}
review_cards:                         # 可以没有
  - q: "..."                          # 必须能脱离原文作答
    a: "..."
    about: c1
```
