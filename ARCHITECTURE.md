# ckb 架构设计文档

> 全面架构审查 · GitHub 同类项目对标 · 优化方案与创新点设计
>
> - 日期：2026-11-28（本地，GMT+8）
> - 对象：`code-knowledge-base/`（Personal Code Knowledge Base，下称 ckb）
> - 性质：**设计文档，本轮未修改任何源码**。所有改动建议需按 `AGENTS.md` 工作流（task_context → 修改 → check/测试/重建索引）分阶段实施。
> - 验证环境：项目 `.venv`（Python 3.14.7，Windows），已安装 `languages` 与 `mcp` 可选依赖。

---

## 1. 审查范围与验证结论

### 1.1 审查方法

1. 逐行通读 `ckb/` 全部 20 个源码文件（3207 行）与 `tests/` 6 个测试文件（约 1566 行）。
2. 核对 `README.md`、`AGENTS.md`、三轮代码评审记录（`CODE_REVIEW.md` / `ROUND2` / `ROUND3`）与 `.ckb/knowledge/` 全部 10 张知识卡。
3. 实际执行全量测试与项目自检；只读探针查询索引数据库规模与存储参数。
4. 调研 GitHub 上 7 个同类/相关项目的公开架构资料，形成对标与优化依据（见第 3 节参考链接）。

### 1.2 实测验证结果（2026-11-28）

| 项目 | 结果 |
| --- | --- |
| `python -m unittest discover -s tests` | **Ran 79 tests, OK**（52.6 s，含 MCP stdio 端到端异步测试） |
| `python -m ckb check` | Knowledge cards and configuration are valid |
| 索引现状（只读探针） | 41 个源文件 / 101 条文本条目 / 283 个 Python 符号 / 255 条导入记录 / 0 个外语符号 |
| 索引库物理状态 | `index.sqlite3` 约 25 MB；page_size 4096 × 6113 页；**freelist 1839 页（约 7.5 MB 空闲未回收）**；journal_mode = `delete` |
| 工程基建 | **无 `.git` 版本控制、无 CI 配置**（`.github/` 不存在） |

### 1.3 总体结论

**架构质量良好，分层清晰、边界保守、测试纪律强，无阻断性缺陷。** 三轮评审（2026-11-27）发现的 R1–R7、N1–N3 均已修复并有回归测试，仅 R7（写事务持锁范围）作为文档化权衡保留。当前主要短板不在正确性，而在：

1. **工程基建缺失**（无版本控制、无 CI）——最高优先级风险；
2. **规模化能力**（检索候选无界、图查询全表加载、写锁覆盖解析）——百文件级无感，万文件级会成为瓶颈；
3. **能力天花板**（纯词法检索、固定行切块、文件级影响分析、规则不可执行）——恰是 GitHub 同类项目已验证、且与 ckb 架构兼容的优化方向；
4. **知识治理闭环未完成的最后一段**（卡片有生命周期但无时效追踪、规则有内容但无强制力）——这是 ckb 相对同类项目最有机会形成差异化创新的位置。

---

## 2. 现状架构审计

### 2.1 项目定位与设计原则

ckb 是**本地、离线、单进程**的 AI 编码知识内核：把编码规范、架构决策、模式、事故经验（Markdown 知识卡）与现有代码统一索引，按任务产出**带文件行号引用、受字符预算约束**的小上下文包，供 CLI 与 MCP 客户端共用。

从源码与知识卡中提炼出的五条既有设计原则（后续优化必须遵守）：

1. **源码与卡片是唯一事实**；SQLite 只是可重建的派生索引，禁止手工编辑、不进版本控制。
2. **证据锚定**：每条检索结果、每个符号、每条依赖边都带真实 `path:line`；截断摘录只引用实际展示的行。
3. **保守语义**：静态分析不捏造边。不确定关系显式标注（`possible_*` / `ambiguous_*` / `external_or_unindexed` 等），不假装运行时调用图。
4. **预算强制**：上下文包整体受 budget 约束，规则、检索结果、影响预览各有配额上限。
5. **低依赖、无服务**：基础功能零第三方依赖；多语言解析与 MCP 为可选 extra；不引入代理、远程嵌入、图数据库、后台进程（见 `local-knowledge-architecture` 决策卡）。

### 2.2 分层架构与模块清单

```text
        CLI (cli.py)                 MCP (mcp_server.py)        Codex 桥接 (mcp_bridge.py, 可选)
             \                            |                          /
              +---------------------- ckb.core ---------------------+      稳定门面 API
                                          |
                 +------------------------+-------------------------+
                 |                        |                         |
           indexer.py               retrieval.py              graph.py / impact.py
           （增量刷新）            （排序/预算打包）          （符号/依赖查询/反向遍历）
                 |                        |                         |
        +--------+--------+               |                  language_graph.py
        |                 |               |                  （外语保守解析）
   sources.py        structure.py         |                         |
   （发现/切块）     （Python AST）        |                  lang_ecmascript / lang_java / lang_vue
        |                 |               |                  （Tree-sitter 提取，可选）
   project.py        language_structure.py|
   （配置/卡片）     （解析器注册/指纹）    |
        +----------------+----------------+
                         |
                    storage.py  —— IndexStore：事务、快照、schema 迁移、候选查询
                         |
                  .ckb/index.sqlite3（派生索引）
                         |
        config.json + 项目源码 + .ckb/knowledge/*.md（可信原始资产）
```

| 模块 | 行数 | 职责 | 审计评价 |
| --- | --- | --- | --- |
| `model.py` | 46 | Entry 值对象、kind/status 枚举、scope 归一化与匹配 | 干净；scope 是相关性边界而非权限 |
| `project.py` | 198 | 配置校验、卡片 front matter 解析、add_card、validate | 校验严格；`open("x")` 并发幂等已处理 |
| `sources.py` | 120 | git ls-files / os.walk 发现、符号链接与 UTF-8 过滤、行切块 | 安全边界完整；切块策略固定（见 A6） |
| `structure.py` | 168 | Python AST 词法符号/导入提取、PEP 263 编码处理 | 不执行源码；嵌套/异步定义覆盖 |
| `language_structure.py` | 124 | Tree-sitter 解析器注册、版本指纹、降级策略 | 缺解析器→文本可检索+显式告警，设计好 |
| `lang_ecmascript.py` | 190 | JS/TS 定义与 ES 导入/重导出提取 | 显式栈遍历避免递归限制；type-only 区分 |
| `lang_java.py` | 152 | Java 类型/成员/导入提取 | 包通配符不伪造目标；深递归由上层兜底 |
| `lang_vue.py` | 336 | Vue SFC 块边界校验、插值掩码、模板组件候选 | 字节保真掩码 O(n log n)，三轮评审打磨充分 |
| `storage.py` | 532 | SQLite/FTS5 schema、事务/快照、bootstrap 重试、迁移门控 | 全参数化 SQL；候选流无界（见 A3） |
| `indexer.py` | 119 | 增量刷新、策略指纹、坏卡隔离、告警汇总 | 事务覆盖发现+解析（R7，见 A2） |
| `retrieval.py` | 186 | 词项生成、打分、top-k、预算内精确摘录 | 短词丢弃不一致（见 A5） |
| `graph.py` | 227 | 符号/依赖查询、Python 模块解析、DependencyView | 每次查询全表加载（见 A4） |
| `language_graph.py` | 100 | JS/TS/Vue 路径与 Java 类型保守匹配 | 不实现别名/exports，边界诚实 |
| `impact.py` | 243 | 有界反向 BFS、证据链、置信度分级、上下文预览 | 确定性排序；全图内存重建（见 A4） |
| `core.py` | 83 | 稳定门面；task_context 统一刷新+检索+预览 | CLI/MCP 唯一公共入口，分层守得住 |
| `cli.py` | 181 | 10 个子命令、JSON 输出、统一异常出口 | 无业务逻辑渗入 |
| `mcp_server.py` | 80 | 6 个工具 + 1 个 prompt，ToolAnnotations 标注 | 预算校验 500–16000；draft 写回需显式开启 |
| `mcp_bridge.py` | 116 | Codex 本地能力发现 + 上游 stdio 转发（白名单） | 可选适配器，不污染内核 |
| `__init__.py` / `__main__.py` | 6 | 包入口 | — |

**分层纪律实测成立**：domain/index/retrieval 层不 import CLI/MCP、无 print；core 是唯一门面；与 `style` 卡约定一致。

### 2.3 核心数据流

**（a）增量刷新 `index(root)`**

1. `config_for` 预校验 → 打开 IndexStore（bootstrap：schema 检查/迁移，locked/readonly 有界重试，5 s 总期限）。
2. `BEGIN IMMEDIATE` 写事务内：文件发现（git 优先，walk 兜底）→ 计算策略指纹（policy v7 + config + src 布局 + Python 版本 + 解析器签名）。
3. 指纹不一致 → 全量重建；一致 → 逐文件 SHA-256 比对，仅处理变更。
4. 每文件：文本切块入 `entries`/`entries_fts`；Python AST 或 Tree-sitter 结构入对应图表；坏卡隔离并删除陈旧条目（绝不提供过期指令）。
5. 清理已删除源文件的派生行；汇总持久性语法错误与解析器缺失告警；提交（数据库错误整体回滚，含指纹）。

**（b）任务上下文 `task_context(root, query, scope, budget)`**

1. 校验 query/budget → 刷新索引（同上）。
2. 告警区：≤ budget/5；影响预览：scope 为受支持语言的具体文件且剩余 ≥1200 字符时，附带 2 跳、≤5 文件、≤900 字符且 ≤剩余 20% 的预览。
3. `context()`：先取 scope 匹配的 active 规则（≤ min(3, limit/2) 条，占预算约 45%），再取检索命中（规则不重复进入），逐条在剩余预算内生成**精确行号摘录**（命中行优先、双向扩展、长行围绕命中裁剪）。

**（c）影响分析 `analyze_impact(path, symbol, max_depth)`**

1. 快照内构建 DependencyView（全部模块+符号+导入）→ 解析每条导入为带置信度的边 → 建反向邻接表。
2. 双图 BFS：仅 `indexed_module` 的精确图 + 含候选的全图；每文件保留一条确定性最短非循环链（精确链优先于更短的候选链）。
3. 输出逐跳证据（`path:line`）、`indexed_chain`/`possible_chain` 分级、`depth_limited`/`result_limited` 边界标记与覆盖统计。

### 2.4 存储设计

- 文本组：`files(path, sha256)`、`entries`（10 列）、`entries_fts`（FTS5 trigram，title/summary/path/content）、`index_metadata`。
- Python 图组：`python_modules` / `python_symbols` / `python_imports`（外键级联）。
- 外语图组：`foreign_modules` / `foreign_symbols` / `foreign_imports`（language 为非 python 非空字符串，v2 迁移放宽）。
- 迁移：`schema_version=1` + `foreign_schema_version=2` 双门控；缺表只重建对应派生组并失效指纹，**保留用户文本数据**；锁后重查避免重复迁移。
- 并发：写用 `BEGIN IMMEDIATE`，读用 `BEGIN` 快照 + `PRAGMA query_only`；禁止嵌套事务；运行时 busy_timeout 30 s。
- 已知状态：journal_mode=delete（非 WAL）；25 MB 库中约 7.5 MB 为 freelist，从未 VACUUM/optimize。

### 2.5 接口面

- **CLI（10）**：`init / index / check / search / context / symbols / dependencies / impact / add / mcp`。
- **MCP 工具（6）**：`task_context`（刷新+检索）、`find_examples`、`find_symbols`、`find_dependencies`、`analyze_impact`、`capture_draft`（需 `--allow-drafts`，强制提供来源/验证证据，产出 draft 由人工晋升）。
- **MCP prompt（1）**：`development_workflow`。
- **桥接工具（4，可选）**：`list_local_capabilities` / `read_local_definition` / `list_upstream_tools` / `call_upstream_tool`（启动白名单 + 上游工具启用/禁用名单）。

### 2.6 质量与安全亮点（保持项）

- SQL 全参数化、FTS 词项双引号转义，无注入面；路径穿越/符号链接防护覆盖所有入口；从不执行被索引源码。
- 增量刷新事务化 + 合成故障回滚测试；schema 迁移版本门控保留用户数据。
- 不确定性显式传播（候选/歧义标签），图遍历确定性排序；预算边界严格执行且有测试。
- 三轮评审的每个修复都配回归测试，性能回归用规模断言而非宽松时限——**这是本项目最突出的工程资产**。

### 2.7 问题与风险清单（优化输入）

| 编号 | 优先级 | 类别 | 问题 | 证据 |
| --- | --- | --- | --- | --- |
| A1 | **P0** | 工程基建 | 项目无 git 版本控制、无 CI；改动不可回滚、无 diff 审计，评审纪律依赖人工 | `.git`、`.github/` 均不存在（实测） |
| A2 | P1 | 性能/并发 | 写事务覆盖发现+读取+解析全过程，大仓库长时间持写锁；delete 日志模式下读写互斥 | `indexer.py:42-117`；R7 文档化权衡；journal_mode=delete（实测） |
| A3 | P1 | 检索规模 | FTS 候选流无上限，scope 过滤在 Python 侧逐条执行；常用 trigram 的 OR 查询在大库上可能命中海量候选 | `storage.py:506-532`、`retrieval.py:47-63` |
| A4 | P2 | 查询规模 | 符号/依赖/影响查询每次全表加载并内存建图；task_context 每次调用开 3 次连接并全量刷新 | `graph.py:77-84,163-172,216-227`、`impact.py:161-167`、`core.py:63-83` |
| A5 | P2 | 召回一致性 | 混合查询中 <3 字符词被静默丢弃（“AI 代码审查”只剩“代码审查”），单独短词却走 literal 兜底 | `retrieval.py:14-22`；三轮评审遗留观察 |
| A6 | P2 | 检索质量 | 固定 80 行/10 重叠切块把函数/类拦腰截断；chunk 标题只有 `path:line`，无符号身份 | `project.py:13-20`、`sources.py:99-112` |
| A7 | P2 | 能力缺口 | 纯词法检索，无同义/跨语言语义召回（“登录重试”搜不到 `login retry` 注释以外的语义相近实现） | `retrieval.py` 全模块；README 已列为可选未来层 |
| A8 | P2 | 能力缺口 | 影响分析止于文件级导入图；`--symbol` 仅按最后一跳导入名重排序，无符号使用/调用边 | `impact.py:55-73`；README 明示边界 |
| A9 | P2 | 知识治理 | 卡片无时效追踪（引用的代码改了卡片不会变陈旧）、无同 scope 冲突检测、无使用统计 | `project.py` front matter 仅 kind/status/title/summary/scope |
| A10 | P3 | 存储卫生 | 25 MB 库承载 101 条目，freelist 约 7.5 MB 未回收；无 `optimize`/`incremental_vacuum` | 只读探针（1.2 节） |
| A11 | P3 | 体验/可移植 | `--include-drafts` 实际含 deprecated；macOS 大小写不敏感卷可能误报 symlink；超大文件被静默跳过无告警；exclude 仅支持目录名不支持 glob；并发测试为线程级非跨进程 | `cli.py:30`、`indexer.py:55`、`sources.py:32-38`、ROUND2/3 遗留观察 |
| A12 | P2 | 闭环缺口 | active 规则卡只是“给 AI 看的文本”，`check` 只校验卡片格式，不检查代码是否遵守规则 | `project.py:171-198`；README 明示 AST 规则引擎是后续方向 |

---

## 3. GitHub 同类项目对标

> 以下资料均来自各项目公开 README/文档/技术博客（链接见本节末尾），调研时间 2026-11-28。

### 3.1 对标项目要点

**（1）Serena（oraios/serena）— LSP 驱动的符号级编码工具集**

- 架构：MCP 服务器 + 各语言 Language Server 后端；工具在**符号级**操作（`find_symbol`、`find_referencing_symbols`、`rename_symbol`、`insert_after_symbol`、诊断等 25+），另有 memory 读写与项目 onboarding。
- 强项：真正的引用查找与重构（跨文件 rename 一次原子调用）；符号级编辑比文本手术可靠。
- 代价：每种语言要装对应 language server 运行时；分析质量依赖 LSP 可用性；无知识治理、无预算化上下文包。
- **对 ckb 的启示**：符号级“引用边”是 ckb 影响分析（A8）最直接的升级方向；但 ckb 应保持静态离线为默认，LSP 只做可选增强。

**（2）Aider repo-map — tree-sitter + 个性化 PageRank 的仓库地图**

- 架构：tree-sitter 提取定义/引用标签 → 文件为节点、符号引用为边建图 → **个性化 PageRank**（聊天中文件权重 100/n、提及标识符边权 ×10、聊天文件边权 ×50）→ 二分搜索把最高分符号签名塞进 token 预算（默认 1k）。
- 强项：无需查询就能呈现“架构脊柱”；上下文相关性由图结构传播而非仅文本相似度；预算利用率高。
- 代价：无知识资产治理；引用是词法级（同名标识符合并）；不输出逐跳证据链。
- **对 ckb 的启示**：ckb 已有更精确的导入图与符号表，却只用于 impact 查询，**没有反哺上下文打包**（A6/A7 之外的打包质量缺口）。把“以 scope 文件+影响集为种子”的图排序引入 context，是低成本高收益的优化。

**（3）claude-context（zilliztech/claude-context）— 混合语义检索 MCP（11.8k+ stars）**

- 架构：TypeScript MCP 服务器；**BM25 + 稠密向量混合检索**；**AST 感知切块**（带兜底）；**Merkle 树增量索引**（只重嵌变更文件）；后端 Milvus/Zilliz Cloud，嵌入可插拔（OpenAI/Voyage/Gemini/Ollama）。
- 强项：自然语言意图召回；官方评测宣称相对 grep 检索节省约 40% token。
- 代价：默认路径依赖云向量库 + 付费嵌入 API（隐私/离线不成立）；无知识治理、无影响分析、无行号级证据预算包。
- **对 ckb 的启示**：AST 切块（治 A6）与混合检索（治 A7）已被大规模验证；ckb 可用 **sqlite-vec + 本地嵌入**把同样能力做成离线可选层，避开其云依赖。

**（4）Potpie（potpie-ai/potpie）— 从 Neo4j 智能体平台演进为 CLI-first 上下文引擎**

- 架构（2026-07 起）：本地 daemon + 属性图（文件/函数/类/导入/调用 + 提交历史 + 决策 + 团队知识）；CLI 命令 `potpie resolve`（任务前取上下文）、`search`、`record --type --summary`（写入持久项目经验）、`graph`、`ui`；集成 GitHub/Linear/Jira/Confluence；向 Claude Code/Codex/Cursor 安装 skills。
- 强项：与 ckb 定位最接近的“上下文引擎 + 经验写回”产品；图谱含调用/数据流边；企业级多源集成。
- 代价：daemon + 图存储 + 多集成，部署重；`record` 直接写入，**无 draft→人工晋升的治理门槛**；面向团队/企业，个人本地场景偏重。
- **对 ckb 的启示**：验证了“任务前 resolve + 任务后 record”闭环的产品价值——ckb 的 `task_context` + `capture_draft` 已具备同构闭环且治理更严格；差距在图的边类型（调用/引用）与多源资产。

**（5）ast-grep（ast-grep/ast-grep）— 结构化搜索/规则/改写（15k+ stars）**

- 架构：Rust + tree-sitter；模式即代码（`$VAR` 元变量）；YAML 规则（pattern/kind/relational 组合）；CLI/LSP/Python 绑定/MCP 多种接入；28 语言。
- 强项：把“团队规范”写成**可执行 lint 规则**；结构匹配不受格式/注释干扰。
- 代价：规则与知识管理分离——规则库没有 scope/status/证据/生命周期治理。
- **对 ckb 的启示**：ckb README 自己指出“AST 规则引擎是合理后续”。把 ast-grep 模式作为规则卡的可选字段，**让知识卡长出强制力**，是 ckb 独有的组合机会（治理 + 执行合一）。

**（6）TencentDB Agent Memory（TencentCloud）— 服务化团队记忆平台（ckb 的既有参考）**

- 架构：Memory Core（L0–L3 分层记忆蒸馏）+ Memory Hub/Panel（资产目录与治理：identity/scope/trust/lifecycle/governance/usage）+ Knowledge 服务（LLM-Wiki + CodeGraph，符号/调用/影响）+ Proxy（按 team/agent/task 做召回、权限过滤、token 预算、审计）；四类资产 Chat Memory / LLM-Wiki / CodeGraph / Skill。
- 强项：资产治理与分层提炼最完整；“结论可下钻到原始证据”与 ckb 证据锚定同源。
- 代价：多服务部署（:8125/:8420）、向量库/文件存储依赖、LLM 后台蒸馏；个人单机场景不可用。
- **对 ckb 的启示**：ckb 已借鉴其边界划分；下一步可借鉴**资产目录的 lifecycle/usage 维度**（时效、引用计数），用本地方式实现（治 A9），而非引入服务。

**（7）sqlite-vec / SQLite vec1 — 本地向量层选型**

- sqlite-vec：纯 C 零依赖 SQLite 扩展；v0.1.9 GA 为**精确暴力 KNN**（几十万向量内可预测、零索引损坏），IVF/DiskANN 仅在 v0.1.10-alpha 实验；已被 Mozilla vendoring。
- SQLite 官方 vec1：单文件 C 扩展，IVFADC+OPQ 真 ANN，2026-07 发布 v0.7，尚未正式 release。
- **结论**：ckb 的混合检索可选层应选 sqlite-vec GA（精确 KNN 对 ≤10 万条目足够），把“无近似索引”当作与 ckb 保守哲学一致的特性；vec1 成熟后再评估。

### 3.2 能力对比总表

| 维度 | **ckb（现状）** | Serena | Aider repo-map | claude-context | Potpie | ast-grep | TencentDB AM |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 形态/外部依赖 | 单进程 CLI+MCP，零服务 | MCP+各语言 LSP 运行时 | 内嵌于编码 agent | MCP+云向量库+嵌入 API | daemon+图存储+集成 | CLI/库，无服务 | 多服务+向量库+LLM |
| 完全离线可用 | ✅ | ⚠️ 取决于 LSP | ✅ | ❌（默认路径） | ⚠️ 可自托管但重 | ✅ | ❌ |
| 检索方式 | FTS5 trigram+加权 | LSP 符号查询 | 图排序（无查询检索） | BM25+向量混合 | 图+语义 | AST 结构匹配 | 关键词+向量+分层路由 |
| 切块策略 | 固定行（80/10） | 符号级 | 符号签名 | **AST 感知** | 图节点 | AST 节点 | 分层蒸馏 |
| 结构/依赖图 | 5 语言静态导入图 | LSP 全语义 | 词法引用图 | 无 | 调用/数据流图 | 无 | CodeGraph |
| 影响分析 | **有界反向链+逐跳证据+置信分级** | 引用查找（单符号） | 无 | 无 | 有（图推理） | 无 | 有 |
| 知识资产治理 | **kind/status/scope+draft 人工晋升** | memory 文件（弱） | 无 | 无 | record（无治理门槛） | 无 | **最完整（服务化）** |
| 上下文预算 | **字符级强制+精确行号摘录** | 无打包 | token 二分拟合 | 检索条数 | resolve 编排 | 无 | Proxy token 预算 |
| 规则可执行 | ❌（A12） | 诊断（LSP） | 无 | 无 | 无 | **✅ YAML 规则** | Skill（SOP） |
| 知识时效追踪 | ❌（A9） | 无 | 无 | 无 | 提交历史关联 | 无 | lifecycle 目录 |
| 不确定性标注 | **✅ 显式分级** | LSP 精确 | 词法合并（隐式） | 相似度分数 | 图推理（隐式） | 精确匹配 | 分层置信 |

**ckb 的生态位**：在“完全离线、零服务、证据锚定、治理严格”这一象限内没有直接对手；短板集中在检索质量（切块/语义）、图的能力（引用边/打包反哺）与闭环最后一段（规则执行/时效）。下述优化全部在保持生态位的前提下补齐短板。

### 3.3 参考链接

- Serena：<https://github.com/oraios/serena>、<https://oraios.github.io/serena/01-about/000_intro.html>、<https://oraios.github.io/serena/01-about/035_tools.html>
- Aider repo-map：<https://aider.chat/docs/repomap.html>、<https://aider.chat/2023/10/22/repomap.html>、<https://deepwiki.com/Aider-AI/aider/4.1-repository-mapping>
- claude-context：<https://github.com/zilliztech/claude-context>、<https://zilliz.com/blog/why-im-against-claude-codes-grep-only-retrieval-it-just-burns-too-many-tokens>、<https://rywalker.com/research/claude-context>
- Potpie：<https://potpie.ai/>、<https://pypi.org/project/potpie/>、<https://potpie.ai/blog/open-source-custom-ai-agents>
- ast-grep：<https://github.com/ast-grep/ast-grep>、<https://www.hivebook.wiki/wiki/ast-grep-tree-sitter-based-structural-code-search-and-rewrite>
- TencentDB Agent Memory：<https://github.com/TencentCloud/TencentDB-Agent-Memory>、<https://cloud.tencent.com/document/product/1813/132100>、<https://cloud.tencent.cn/developer/news/4352562>
- sqlite-vec：<https://github.com/asg017/sqlite-vec>、<https://dreaming.press/posts/lancedb-vs-sqlite-vec-vs-duckdb.html>；SQLite vec1：<https://sqlite.org/vec1>

---

## 4. 目标架构与优化方案

> 原则：每项优化都标注对标来源、治理约束（不破坏 2.1 节五原则）、验收标准。优先级 P0 > P1 > P2 > P3；**默认路径保持零第三方依赖、完全离线**，重能力一律做成可选 extra。

### 4.1 目标架构图（增量部分用 ★ 标注）

```text
        CLI                       MCP                        桥接(可选)
          \                        |                          /
           +-------------------- ckb.core --------------------+
                                     |
      +--------------+---------------+----------------+------------------+
      |              |               |                |                  |
  indexer.py    retrieval.py     graph.py         impact.py        ★ repomap.py
  ★两阶段刷新   ★混合融合(RRF)   ★SQL 下推查询    ★符号引用边      ★个性化 PageRank
      |              |               |                |                  |
  sources.py    ★语义层(可选)   language_graph   ★symbol_references  复用导入图+符号表
  ★AST 切块     sqlite-vec+本地嵌入                （词法使用证据）
      |              |
  project.py    storage.py ★WAL + 候选窗口 + optimize/vacuum
  ★anchors/pattern 字段
      |
  ★ lint.py(可选 extra: ast-grep-py) —— 规则卡 → 可执行检查
  ★ doctor.py —— 时效/冲突/覆盖体检
```

### 4.2 优化项明细

#### O1（P0）工程基建：版本控制 + CI

- **动机**：A1。三轮评审的修复纪律目前完全靠人工流程维持，无回滚能力。
- **设计**：
  1. `git init` + `.gitignore`（`.venv/`、`.ckb/index.sqlite3*`、`.mcp-test/`、`__pycache__/`、`*.egg-info/`、`tests/.tmp/`）；知识卡与源码入库，派生索引不入库（与既有决策一致）。
  2. GitHub Actions：矩阵 Python 3.10 / 3.12 / 3.14 × 依赖组合（base / `.[languages,mcp]`）跑 `unittest`；`ruff` + `mypy --strict ckb/` 门禁；新增**跨进程**并发 init/refresh 测试（subprocess 起两个 `ckb index`）纳入必跑。
- **验收**：CI 全绿；任意改动可 diff/回滚；跨进程并发测试稳定通过。
- **风险**：无（纯增量）。

#### O2（P1）两阶段刷新 + WAL（治 A2，R7 的正式解法）

- **对标**：claude-context 的 Merkle 增量思想（变更检测与写入分离）；R7 评审建议的两阶段方案。
- **设计**：
  1. **阶段一（锁外）**：发现文件、读字节、算 SHA-256、切块、AST/Tree-sitter 解析，产出 `(rel, digest, records, structure)` 列表。纯计算，不持数据库锁。
  2. **阶段二（锁内）**：`BEGIN IMMEDIATE` → 复核指纹与每个候选文件的当前 digest（重读 mtime/size 或重算 hash）→ 仅写入仍有效的变更 → 提交。发现列表过期（他人已刷新）时有限重试（≤3 次），超限返回“请重试”而非发布过期状态。
  3. bootstrap 时 `PRAGMA journal_mode=WAL`、`synchronous=NORMAL`：读写不再互斥，MCP 查询在刷新期间可读旧快照。
- **验收**：并发回归测试（线程+跨进程）全过；模拟“解析中途文件被改”测试确认不写入过期结构；大仓库（≥5000 文件合成基准）写锁持有时间下降一个数量级。
- **风险**：两阶段间文件变化需复核兜底；WAL 在只读目录/网络盘不可用 → 保留 delete 模式回退开关（config）。

#### O3（P1）检索规模化与存储卫生（治 A3/A10）

- **对标**：claude-context 的候选控制；SQLite 官方 FTS5 维护建议。
- **设计**：
  1. `candidates()` 增加**有界候选窗口**：FTS 按 rank 排序取前 N（默认 5000，config 可调）再进 Python 精排；`active_rules()` 路径不变（规则必须全量评估，治理语义不受窗口影响）。文档明示窗口语义。
  2. 每次刷新结束执行 `INSERT INTO entries_fts(entries_fts) VALUES('optimize')`；`PRAGMA incremental_vacuum` 回收 freelist；`ckb index --vacuum` 提供一次性全量整理。
  3. `find_symbols` 的 name/kind/language/path 过滤下推 SQL（`WHERE` + 现有索引），`find_dependencies --direction incoming` 用 `python_imports/foreign_imports` 的模块名索引预筛后再精解。
- **验收**：10 万条目合成库上 search P95 < 200 ms；索引文件体积与有效数据量成正比（当前 25 MB → 预期 < 2 MB）；既有检索测试不回退。
- **风险**：候选窗口改变“全量评估”语义 → 仅作用于普通检索，规则治理路径豁免；需在 style 卡中记录该边界。

#### O4（P1）AST 感知切块（治 A6）

- **对标**：claude-context 的 AST chunking（已验证显著改善检索单元质量）。
- **设计**：
  1. 复用**已有**结构提取结果（Python AST / Tree-sitter 符号的 start/end 行）作为切块边界：顶层符号整块收录，超长符号按行二次切分但保留符号身份。
  2. chunk 的 title 从 `path:line` 升级为 `path:line (qualified_name)`，Entry 增加可选 `symbol` 字段（schema 加列，additive 迁移，policy 版本 +1）。
  3. 无结构（解析失败/不支持语言）时回退现行固定行切块——降级路径与现有哲学一致。
- **验收**：合成库上“函数名查询命中完整函数块”的比例显著上升；跨块截断的符号占比下降（基准脚本量化）；旧库自动迁移且文本检索不中断。
- **风险**：切块粒度变化影响既有预算测试的断言 → 同步更新测试与 policy 指纹。

#### O5（P2）可选离线混合语义层（治 A7）

- **对标**：claude-context 混合检索；sqlite-vec GA 精确 KNN；README 既有的 sqlite-vec 预案。
- **设计**：
  1. 新 extra `[semantic]`：`sqlite-vec` + 本地嵌入（首选 fastembed/ONNX 中英双语小模型，或 Ollama 本地端点，二选一配置）。**不装则一切照旧**。
  2. 新表 `entry_vectors(entry_id, embedding)`（vec0 虚拟表）；嵌入对象为 chunk 文本与卡片 title+summary；模型标识进入构建指纹，换模型自动重建向量组。
  3. 检索融合：FTS BM25 排名与向量 KNN 排名做 **RRF（k=60）**，再进现有 `_score` 精排与预算打包；向量层只影响候选召回，**治理过滤（status/scope）仍在融合之后强制执行**。
  4. 增量：沿用 SHA-256 变更检测，仅重嵌变更文件（与 claude-context Merkle 等效，但复用现有机制）。
- **验收**：中英混查基准（如“登录重试”→ `login retry` 实现）召回率提升且可量化；断网环境全流程可用；未装 extra 时零行为变化。
- **风险**：嵌入模型体积/首次下载 → 文档明示；精确 KNN 在 >10 万条目变慢 → 届时评估 vec1，不提前引入 ANN。

#### O6（P2）影响感知的仓库地图与上下文打包（打包质量升级）

- **对标**：Aider repo-map 的个性化 PageRank + 预算拟合；ckb 自有导入图/影响集是更精确的边来源。
- **设计**：
  1. 新模块 `repomap.py`：在现有静态导入图上跑**纯 Python 幂迭代 PageRank**（不引入 networkx，保持低依赖），种子向量 = scope 文件（高权重）+ 查询命中的符号定义文件 + `analyze_impact` 的 top-k 受影响文件。
  2. 输出“签名地图”：按排名取文件的顶层符号签名行（来自符号表+源码首行），在独立预算内二分拟合。
  3. 接入：新 CLI `ckb map --scope <path> --budget N` 与 MCP 工具 `repo_map`；`task_context` 可选以 ≤15% 预算附带地图段（默认关闭，`include_map=true` 开启），与影响预览互斥取一。
- **验收**：同预算下，地图段覆盖“任务相关文件的直接依赖与受影响方”的比例可量化优于纯检索命中；预算边界测试全过。
- **风险**：图排序对动态导入不敏感 → 地图段标注“静态结构，非运行时”，与既有保守口径一致。

#### O7（P2）符号级词法引用边（治 A8 的第一步）

- **对标**：Serena `find_referencing_symbols`、Potpie 调用图；ckb 以保守静态方式逼近。
- **设计**：
  1. 新表 `symbol_references(path, line, name, target_path, qualified_name, resolution)`：仅当标识符**与显式导入绑定同名**（含别名还原）且出现在导入方文件时记录，标注 `lexical_reference`（词法使用证据，非调用证明）；同名局部定义遮蔽时不记录。
  2. `impact --symbol` 升级：最后一跳从“导入名匹配”升级为“真实使用行匹配”，证据链多一跳使用位置；未使用但导入的文件仍保留为检查候选（口径不变）。
  3. LSP 精确后端**不做**进默认路径，列为远期可选 extra（与 Serena 差异化：ckb 永远有离线兜底）。
- **验收**：合成库上 symbol 级影响命中真实使用文件、排除“仅导入未使用”的误报率可量化；遮蔽/重名场景测试覆盖。
- **风险**：词法同名误报 → 置信标签 + 遮蔽检测；存储增长 → 仅记录受支持语言的显式绑定名。

#### O8（P2）可执行规则卡：知识 → 约束闭环（治 A12，旗舰创新）

- **对标**：ast-grep YAML 规则 + CodeRabbit 的 ast-grep 审查集成；README 自述的 AST 规则引擎方向。
- **设计**：
  1. 规则卡 front matter 增加**可选**字段：`language: python|javascript|typescript|java`、`pattern: <ast-grep 模式>`（如 `print($$$)`）、`severity: warning|error`。无 pattern 的卡仍是纯知识卡，完全兼容。
  2. 新 extra `[lint]`（ast-grep-py 绑定，复用 tree-sitter 生态）；新模块 `lint.py` + CLI `ckb lint [--scope path] [--json]` + MCP 工具 `check_rules`。
  3. 执行语义：只扫描 scope 匹配的 active 规则卡；违规输出 = **卡片 path:line（规则出处）+ 代码 path:line（违规位置）+ 模式**，双证据锚定；`ckb lint` 可进 CI 门禁。
  4. 治理不变：draft 规则不执行；deprecated 不执行；lint 结果可经 `capture_draft` 沉淀为 incident 卡。
- **验收**：示例规则在合成违规上命中、在合规代码上零误报；无 extra 时 `ckb lint` 给出安装指引而非崩溃；规则卡校验（check）覆盖 pattern 编译；规则检查错误不可被当作通过，CI 实际运行 check 与 lint。
- **风险**：ast-grep-py 成熟度 → 锁定版本 + 子进程 `sg` CLI 兜底；模式表达力边界写入卡片文档。

#### O9（P2）知识时效与冲突治理（治 A9，差异化创新）

- **对标**：TencentDB AM 资产目录的 lifecycle/usage 维度（本地化实现，无服务）。
- **设计**：
  1. 卡片 front matter 增加可选 `anchors: path[:qualified_symbol], ...`；索引时记录锚点目标的内容 hash 与行号区间。
  2. 刷新时比对锚点：目标被删/符号消失/区间内容变化 → 卡片标记 `stale`（**仅告警与建议，不自动降级 status**，人工确认沿用 draft 治理哲学）；`task_context` 返回 stale 警告。
  3. 新 CLI `ckb doctor`：stale 卡片清单、同 scope 重叠的 active 规则分组（提示人工审查潜在冲突）、卡片引用统计（来自 entries 命中日志的本地计数，可选）。
- **验收**：修改被锚定代码后刷新，卡片出现在 stale 清单；删除锚点目标给出明确告警；doctor 输出可 JSON 化供 MCP 使用。
- **风险**：锚点维护成本 → 字段可选，capture_draft 时自动从 source 证据提取候选锚点。

#### O10（P3）体验与可移植性修复

1. 短词召回：混合查询中被丢弃的 <3 字符词补 literal 子串加分（不改变 trigram 主路径），消除 A5 的不一致。
2. `--include-inactive` 别名（保留 `--include-drafts` 兼容），文档明示包含 deprecated。
3. macOS 大小写不敏感卷：`indexer.py:55` 的 symlink 判定改用 `os.path.samefile` 语义或 `resolve()` 后按 `normcase` 比较，补平台条件测试。
4. 超大文件跳过时输出 warning（当前静默）；config `exclude` 支持 glob（如 `*.min.js`、`tests/.tmp`）。
5. 跨进程并发测试并入 O1 的 CI。

---

## 5. 创新点与竞争优势

> 分两类：**已具备的差异化能力**（对标后确认同类没有或更弱）与**本设计提出的新创新**（O 系列中的旗舰项）。每条给出可度量指标，便于后续做评测与对外展示。

### 5.1 已具备的差异化能力

**I1 · 治理型知识卡 + 证据锚定检索的一体化内核**

- 一句话：知识不是“堆给模型的文本”，而是有 kind/status/scope 生命周期、经人工晋升、按任务作用域生效、逐行可溯源的受治理资产。
- 对比优势：claude-context/Serena/Aider 无知识治理；Potpie `record` 直接写入无晋升门槛；TencentDB AM 治理完整但必须部署多服务。ckb 在**零服务**前提下提供同构治理。
- 度量：draft→active 晋升留痕率 100%；检索结果证据行号准确率 100%（既有测试已断言）。

**I2 · 诚实置信度分级的静态影响链**

- 一句话：每条影响结论附带逐跳 `path:line` 证据，并显式区分 `indexed_chain` / `possible_chain`，宁可标注不确定也不捏造边。
- 对比优势：Potpie/CodeGraph 类图谱给结论不给证据分级；Aider 词法引用图隐式合并同名；Serena 精确但依赖 LSP 运行时。ckb 的“可核对性”在 AI 幻觉敏感的评审场景是稀缺属性。
- 度量：影响链每跳证据可回放率 100%；候选边标注覆盖率 100%。

**I3 · 零服务离线单文件派生索引 + 事务化增量**

- 一句话：一个 SQLite 文件承载全部派生数据，源码永远是事实，索引可整体重建；刷新原子、迁移保数据、并发有界等待。
- 对比优势：claude-context 默认云依赖；Serena 需各语言 LSP；Potpie 需 daemon+图存储。ckb 断网、无密钥、无管理员权限即可运行——隐私敏感与内网环境的唯一解形态。
- 度量：冷启动到可用 < 1 s（init+index 小库）；外部服务依赖数 = 0。

**I4 · Vue SFC 跨块结构索引与模板组件候选边**

- 一句话：不执行 Vue/Node，字节保真地索引 SFC 脚本定义与导入，并在证据可靠时给出模板组件使用候选（`possible_component_use`）。
- 对比优势：轻量级工具中罕见的 Vue 结构覆盖；Aider 的 tree-sitter 标签不含 SFC 跨块语义；Serena 需 Vue LSP 全家桶。
- 度量：SFC 脚本行号引用准确率 100%（既有测试）；畸形输入扫描线性（三轮评审规模断言）。

**I5 · 带证据门槛的 AI 写回治理（capture_draft）**

- 一句话：AI 只能写 draft 且必须附来源/验证证据，人工审核后才成为 active 规则——把“经验沉淀”纳入与人类相同的治理通道。
- 对比优势：Potpie record 无门槛；memory bank 类方案直接改文件。ckb 杜绝了“AI 自我强化错误经验”的污染路径。

### 5.2 本设计提出的新创新（旗舰项）

**I6 · 知识 → 可执行约束的闭环（O8，首创组合）— 已实现，见 §8.1**

- 一句话：同一张规则卡，既是 AI 检索到的上下文，又是 `ckb lint` 强制执行的结构规则——**规范即知识，知识即约束**，且违规输出双证据锚定（规则出处 + 违规位置）。
- 创新论证：ast-grep 有执行无治理；TencentDB/Potpie 有治理无执行；CodeRabbit 把 ast-grep 规则用于云端审查。把“受治理、带 scope/生命周期的知识卡”与“本地结构化 lint”合并在一个离线内核中，调研范围内未见先例。
- 优势：规范不再依赖 AI“自觉遵守”；CI 与 MCP 共用同一规则源；规则变更走 draft 评审，避免约束被随意篡改。
- 度量：规则卡可执行化比例；lint 误报率（目标 0，结构匹配天然抗格式噪声）；规范违规在提交前拦截率。

**I7 · 变更影响感知的上下文打包（O6+O7）**

- 一句话：上下文不按“文本相似”而按“**改这里会牵动哪里**”组织——以目标文件与影响集为种子的图排序，把直接依赖、受影响方与关键签名在预算内优先呈现。
- 创新论证：Aider 用 PageRank 但种子是对话文件、边是词法引用；claude-context 纯相似度；ckb 用**带置信分级的精确静态图 + 影响分析结果**做种子，打包结果天然服务于“修改任务”这一 AI 编码主场景。
- 优势：同预算下修改任务的关键文件覆盖率更高；影响预览从“附加提示”升级为打包的一等公民。
- 度量：固定预算下“任务相关依赖/受影响文件覆盖率”；完成同一修改任务的总 token 消耗（对标 claude-context 的 40% 节省叙事，建立 ckb 自己的评测）。

**I8 · 知识时效与冲突治理（O9，“知识债务”检测）**

- 一句话：知识卡锚定代码证据，代码变了卡片自动进入 stale 体检清单——**让知识库自己知道哪条经验过期了**。
- 创新论证：TencentDB AM 有 lifecycle 目录但靠服务与 LLM 蒸馏维护；Potpie 靠提交历史关联；本地工具中无人做“锚点 hash 级”的时效追踪。ckb 用既有 SHA-256 增量机制零成本复用实现。
- 优势：杜绝“过期规范误导 AI”这一知识库最大风险（与 ckb“绝不提供陈旧指令”的既有哲学一脉相承，从卡片格式 validity 扩展到内容 freshness）。
- 度量：stale 检出率（锚点变更→告警延迟 = 1 次刷新）；过期卡片在检索结果中的占比（目标趋近 0）。

### 5.3 创新叙事建议（对外展示/参赛口径）

1. **定位**：面向 AI 编码的“本地知识内核”——不是又一个代码搜索器，而是让 AI 遵守同一套规范、复用同一份经验、核对同一条证据的治理层。
2. **三个记忆点**：证据锚定（I1/I2）、知识即约束（I6）、影响感知打包（I7）。
3. **评测先行**：建立 `benchmarks/`（任务集 + 标准答案文件集），量化三个指标——上下文关键文件覆盖率、同任务 token 消耗、影响链命中率；用数据支撑“创新优势”，避免口径空转。该评测基建本身也是同类开源项目少见的资产。

---

## 6. 实施路线图

> 每阶段遵循 AGENTS.md：先 task_context 取上下文 → 修改 → `ckb check` + 全量测试 + 重建索引 → 把新决策/踩坑沉淀为知识卡。所有 schema 变更走 additive 迁移 + policy 指纹失效，旧库自动升级。

| 阶段 | 内容 | 预估工作量 | 验收门禁 |
| --- | --- | --- | --- |
| **M0 基建** | O1（git+CI+跨进程测试）、O10 快修项 | 0.5–1 天 | CI 全绿；短词召回一致性测试；索引体积回收验证 |
| **M1 规模化** | O2（两阶段+WAL）、O3（候选窗口+下推+卫生）、O4（AST 切块） | 2–3 天 | 并发回归（线程+进程）；5000 文件合成基准写锁时长；10 万条目检索 P95；切块质量基准 |
| **M2 闭环** | O8（可执行规则卡）、O6（仓库地图/影响感知打包） | 3–4 天 | lint 零误报示例集；地图覆盖率基准；预算边界测试 |
| **M3 增强** | O5（离线混合语义）、O7（符号引用边）、O9（时效治理）+ 评测基建 | 4–6 天 | 断网混合检索基准；symbol 影响误报率；stale 检出测试；benchmarks 首版报告 |

依赖关系：M0 → 全部；O4 是 O5 的前置（嵌入对象质量依赖切块）；O7 依赖 O4 的符号身份；O6 与 O8 可并行。**任一阶段可独立交付**，不存在必须一次性完成的大爆炸改造。

明确不做（与既有决策卡一致）：图数据库、远程嵌入默认路径、后台常驻进程、多用户权限系统、运行时调用图伪装成静态结论。

---

## 7. 附录

### 7.1 本轮验证记录

1. `./.venv/Scripts/python.exe -m unittest discover -s tests` → **Ran 79 tests in 52.553s, OK**（2026-11-28）。
2. `./.venv/Scripts/python.exe -m ckb check` → valid。
3. 只读探针：files=41, entries=101, python_symbols=283, imports=255, foreign_symbols=0；page_count=6113, page_size=4096, freelist_count=1839, journal_mode=delete。
4. 基建检查：`.git` 不存在、`.github/` 不存在、`tests/.tmp` 为空（测试均使用系统临时目录，无残留污染）。

### 7.2 与既有文档的关系

- 本文档是**设计提案**，与 `README.md`（使用与现状）、`CODE_REVIEW*.md`（缺陷修复记录）互补；实施后应同步更新 README 的 Architecture 与 GitHub reuse assessment 两节。
- 既有三轮评审的遗留观察（短词、旗标命名、macOS 大小写、跨进程测试）全部纳入 O1/O10，不再悬置。

### 7.3 术语

- **派生索引**：可由源码+卡片完整重建的 SQLite 数据，非事实来源。
- **证据链**：影响分析中从受影响文件到目标文件的逐跳导入引用（path:line）。
- **置信分级**：`indexed_module`（唯一静态匹配）vs `possible_*`（候选）vs `ambiguous_*`（歧义）等显式标签。
- **RRF**：Reciprocal Rank Fusion，多路检索排名的倒数融合。
- **stale 卡片**：锚定代码已变更、待人工复核的知识卡（已实现，见 §8）。

---

## 8. 实施状态（2026-11-28 第二轮）

用户主线「从 TencentDB 吸取创新点并修复问题」已落地为一个连贯、可测试的交付单元。

### 8.1 已完成

| 项 | 内容 | 验证 |
| --- | --- | --- |
| **O9 / I8 资产目录** | 卡片 `anchors`（lifecycle 时效，changed 持续保留至人工 `--ack`）、`pinned` 固定绑定（置顶且绕过规则上限）、`card_usage` 本地引用统计、`ckb doctor` / MCP `knowledge_health`（stale 清单 + 同 scope 规则冲突分组 + 状态/用量汇总） | tests/test_catalog.py 锚点 ok→changed→ack、missing_file/symbol、pinned 优先、usage 累加、overlap 分组 |
| **A1 基建** | `.gitignore` + `.github/workflows/ci.yml`（ubuntu/windows × py3.10/3.12/3.14 矩阵）+ git 首次提交；跨进程并发刷新测试 | test_cross_process_initial_refreshes_share_one_index |
| **A2（部分）** | SQLite WAL + synchronous=NORMAL，读写不再互斥 | test_index_uses_wal_journal_mode；探针 journal_mode=wal |
| **A3 / A10** | FTS 有界候选窗口（默认 5000，规则豁免）+ 每次变更刷新 optimize + 显式 `index --vacuum` | test_candidate_window_caps_fts_rows；探针 freelist 1839→0、体积 ~25MB→~2.6MB |
| **A5** | 短词（<3 字符）literal 词界补分，仅补排序不补召回 | test_short_query_term_boosts_ranking |
| **A11** | `--include-inactive` 别名、超大文件跳过告警、5 处 normcase 大小写修复 | test_include_inactive_alias、test_oversize_source_is_reported |
| **schema 迁移** | v1→v2 additive（card_anchors/card_usage/entries.pinned），policy 指纹 7→8 触发一次重建 | test_schema_v1_index_migrates_additively |
| **O8 / I6 可执行规则卡** | 规则卡可选 `language`/`pattern`/`severity`；新 extra `[lint]`=ast-grep-py（锁定 0.51.x）；新模块 `lint.py` + CLI `ckb lint [--scope --limit --json]` + MCP `check_rules`；双证据 findings（规则出处 + 代码位置）；只执行 active 规则；括号配平预检 + ast-grep 编译校验；无 extra 给安装指引；语言限定 python/js/ts/java（排除 vue 防原生 panic） | tests/test_lint.py 15 项：合成违规命中/合规零误报/draft+deprecated 不执行/scope 过滤/limit 截断/校验/降级/CLI 退出码；真实仓库守卫规则零违规 |

全量回归 **109/109 OK**（原 79 + 资产目录 15 + 可执行规则 15）；`ckb check` valid；真实项目重建索引 schema v2、WAL 生效、vacuum 回收。新增决策卡 `tencentdb-inspired-asset-catalog.md`、`executable-rule-cards.md`（均自带锚点）与可执行守卫规则 `no-cli-import-in-layers.md`。CI 安装扩展含 `[lint]`。

**O8 验收加固**：规则执行新增 `complete`、`passed`、`errors`、`skipped_files` 与 `total_findings`；失败或未完整执行不可作为通过。匹配结果上限只限制证据输出，按文件复用解析树，TSX 使用独立语法，预检处理转义字符串及注释。CI 现实际执行 `ckb check` 和 `ckb lint`，MCP stdio 验证违规、合规及不完整报告。新增 8 项回归测试，全量 **117/117 OK**；设计决策见 `executable-check-completeness.md`。`sg` 子进程兜底仍是后续可选增强，不改变当前无 extra 的安装指引行为。

### 8.2 明确推迟（诚实范围）

O2 两阶段刷新（锁外解析）、O4 AST 切块、O5 离线语义检索、O6 仓库地图/影响感知打包、O7 符号引用边、exclude glob 语法。这些仍在路线图上，本轮未实施；A2 仅落地 WAL，写事务覆盖发现+解析的 R7 权衡保留。A4（图查询全表加载/多次连接）、A6（固定切块）、A7（纯词法）、A8（文件级影响）随对应 O 项后续处理。A12（规则不可执行）已由 O8 解决。

### 8.3 设计取舍记录

- 候选窗口硬编码于 `storage.candidates(window=5000)`，**不加入 config 必需键**——避免 `config_for` 的 missing-key 校验拒绝旧配置；README 已明示窗口语义（原「评估每个合格候选」改为「rank 排序后取前 N」）。
- 锚点 `changed` 存旧 digest 而非新 digest，确保持久标记；`delete_file` 不清 card_anchors（交由 refresh  reconcile），保证变更卡片自身重索引时旧 digest 不丢失。
- usage 仅在 `task_context`（任务级消费）记录，不在每次 search 记录，避免噪声。

### 8.4 I9 · 可验证变更契约（Executable Change Contract）

将 I6 可执行规则、I7 静态影响证据、I8 知识时效治理组合为一次开发任务的可复核流程，而非增加另一个代码搜索入口。`contracts.py` 位于应用层，CLI/MCP 经 `core.py` 调用：

1. **规划**：观察 Git 工作区实际文件集合与字节 SHA-256（包含既有未提交改动），记录任务、预期修改 scope、active 知识与规则指纹、有限上下文和影响预览。创建基线收据前复核工作区是否稳定。
2. **验证**：按基线比较实际文件增删改，检查范围、知识卡格式、规则/配置漂移、已变更支持语言文件的结构解析、全仓可执行规则与相关 stale 锚点。静态影响链和回归测试候选为人工检查建议，不推断运行时调用。
3. **测试证据**：可选固定 `python-unittest` profile；要求测试时未显式运行、超时、空/全跳过套件等均非通过。不执行知识卡中的任意命令。
4. **验收**：输出 `passed` / `failed` / `incomplete` / `review_required` 与逐项证据，校验前后工作区指纹；基线和独立验收收据存入 Git 忽略的 `.ckb/contracts/`。所有状态不自动修改或晋升知识卡。

CLI `ckb contract begin|show|verify`；MCP 三工具由 `--allow-contracts` 显式启用。此 MVP 仅用于可信本地 Git 工作区，记录的是约定检查证据，并不证明完整的功能正确性或提供权限隔离。见决策卡 `verifiable-change-contracts.md` 与 `tests/test_contracts.py`。

### 8.5 I10 · 知识证据依赖图（Knowledge Evidence Graph）

在可执行规则和变更契约基础上，引入 `depends_on: .ckb/knowledge/other.md` 及 `tests: path[:qualified_symbol]`，把知识卡、索引代码定义、规则模式与测试声明连成可解释的图。`project.py` 解析声明行，`indexer.py` 在同一事务写入派生 `card_evidence` 表（schema v2 additive，policy 9 促使旧索引重建）；目标不设外键，使缺失证据仍可被报告。`evidence.py` 在一个索引快照内查询并从显式关系反向遍历受影响的 active 卡片，保留逐边声明出处及确定性词法符号解析；同作用域仅表示适用性。

健康检查将测试与卡片依赖纳入锚点校验，识别未启用依赖、歧义/不可用符号，沿 active 依赖传播 `dependency_stale`。直接内容漂移保留人工复核规则；派生提示按上游状态重新计算，不自动修改卡片状态。查询范围有深度、卡片数量、边和候选上限，循环安全。静态测试候选重用导入关系与有限反向遍历，始终和显式测试声明、实际测试运行结果区分。

CLI `ckb evidence PATH [--symbol --depth --limit --include-inactive --no-static --json]`，MCP `knowledge_evidence`。变更契约使用同一声明依赖闭包（不受展示限制），将关联知识与显式测试证据纳入验收报告。符号级 freshness 已在 §8.6 扩展。见 `knowledge-evidence-graph.md`、`tests/test_evidence.py`。

### 8.6 I11 · 符号级结构指纹

`Symbol` 增加 `fingerprint`/`fingerprint_kind`：Python 使用不含位置属性的 AST 字段 SHA-256，JS/TS/Java 使用实际语法声明字节及外层声明修饰符，Vue 脚本额外绑定 script 标签属性，组件导航符号保守使用文件哈希。保留各算法版本标签，不声称词法指纹代表运行时语义等价。

`storage.py` schema v3 加性升级符号与 `card_anchors` 列，index policy 10 重算派生符号数据。分开存储已核验基线及当前观测的哈希与模式。旧符号锚点的文件哈希仅在上次核验有效且原文件未变的条件下转换，旧漂移不自动消除。`review_pending` 在还原或暂时不可用时保持，直到人工 ack；ack 先产生 `pending_refresh`，再由下一次成功刷新验证。歧义或不可用不覆盖既有基线。知识关系图和变更契约共享更精确的复核状态，文件级锚点保持完整 SHA-256。见 `symbol-fingerprints.md`、`tests/test_fingerprints.py`。

### 8.7 I12 · 规则自验证与事故经验晋升

新增 `.ckb/rule-cases/*.json` 作为版本化规则正反例，`cases` 可选字段由 `project.py` 校验路径与格式，`rulecases.py` 检验完整用例语法并核对实际结构匹配次数。`lint.py` 运行已配置套件后才启用对应扫描；未配置旧规则兼容，CI 使用 `ckb rule test --require-cases` 门禁补足覆盖。Policy 11 将用例文件纳入内容指纹及知识图谱 `test_kind=rule_cases` 证据，不加入全文检索。契约将 active 用例变动作为治理漂移。

`ruleworkflow.py` 提供 active incident → draft proposal → readiness → 人工 `promote --approve`。资格检查要求直接事故来源、源码锚点、声明回归测试、完整活跃无循环依赖、证据新鲜、用例通过及草稿实际扫描零违规；声明回归测试不是执行结果。启用前再核对本地证据哈希，原子修改 status，下一次刷新更新治理状态。CLI/MCP 共用测试、提案及资格检查，MCP 不提供晋升工具。见 `rule-self-verification.md`、`tests/test_ruleworkflow.py`。

### 8.8 I13 · 上下文证据回放与检索质量评测

`retrieval.py` 将引用和正文偏移随实际渲染生成，不从 Markdown 反推引用；`contextpack.py` 在同一 SQLite 读快照内组合检索、警告与有限静态影响。`IndexStore.source_revision()` 由排序后的文件内容哈希及构建策略形成，普通任务接口保持 Markdown 返回值。变更契约额外保留正文的结构化证据，不改变旧收据读取。

`replay.py` 提供显式捕获、历史正文读取及当前文件内容核验，独立比较重检索正文和索引版本，持久化收据不进入检索语料。`benchmark.py` 通过版本化标注数据、共享读快照和相同预算，对照有/无治理编排两种策略；区分实际源码内容与仅有静态依赖引用。标注级覆盖率不是实际任务成功率。评测不修改使用频次、不执行用户代码、不强制声称治理提升。CLI/MCP 通过 `core.py` 调用；MCP 收据访问需启用 `--allow-replay`。见 `context-evidence-replay.md`、`tests/test_replay.py`、`tests/test_benchmark.py`。

### 8.9 I14 · 自适应上下文编译器

`compiler.py` 根据明示目标路径、精确词法符号、FTS 命中、适用 active 知识卡及其声明锚点、唯一解析的直接静态导入生成有限候选。精确目标与符号候选不受全局 FTS 命中窗口的挤压；排序确定、无模型调用，不使用评测标签或使用频次。辅助种子路径上限 24（明确目标独立加入），每路径最多 4 个候选片段，全文候选窗口 5000，查找词上限 64。

`retrieval.py` 按角色分配字符预算，首先保留规则及 pinned 优先次序，在容量允许时保留目标源码、交错相关知识和不同源码路径，再尝试补充未覆盖的连续行。展示偏移与真实摘要行仍由同一渲染器生成，带 `selection_reasons`、`review_required` 与 `compiler` 计划摘要；陈旧卡片保持 review 提示，不自动修正知识。`adaptive` 作为任务编排默认值，同时保留 I13 `governed`、`search_only` 基线。CLI `context --json --strategy` 提供无收据检查，MCP 保留字符串输出；历史收据重新生成报告策略变化，benchmark 比较三种实现。见 `adaptive-context-compiler.md`、`tests/test_compiler.py`。

### 8.10 I15 · 符号级证据检索与精细化重排序

`symbolretrieval.py` 在同一读快照按精确词法名称、限定名称、目标路径和有界候选集定位结构索引定义。区分明确的标识符请求、普通描述词及辅助词法建议，同名不等于唯一运行时解析；限定名称缺失不默认改查其他所有者。辅助建议最多 4 个，独立于明确匹配，基于名称组成词、声明附近内容及卡片锚点；避免生产路径任务中普通词误匹配测试方法。每个符号仅从一致且连续的索引块中恢复前 256 行，异常或缺口不伪造内容。

`symbolic` 为新默认策略，I14 `adaptive` 保留原行为。多符号同文件可分配独立候选，次要建议与不同源码路径和相关卡片竞争有界预算；继续保护 pinned 规则与不重叠行范围。覆盖度由已渲染的正文偏移和实际索引行内容比对得到，不从标题、候选名或静态关系推断。`symbol_evidence` 记录起始行命中、完整/部分行、范围覆盖、指纹与展示段排名，回放及契约携带该数据但不把未展示的候选当作来源证据。`benchmark` v2 引入精确符号标签和五项符号指标，v1 兼容；四种策略同快照比较。覆盖是索引词法范围，不表示完整语义或模型回答正确性。见 `symbol-level-evidence-retrieval.md`、`tests/test_symbolretrieval.py`。

### 8.11 I16 · 多宿主 Agent Harness Adapter

`harness.py` 独立持久化任务状态与前后写入观察（`.ckb/harness/state.sqlite3`）。一个工作树只允许一个 live run；事务先预约任务，再建立不可变 change contract。状态 `starting → active → verifying → completed/review_required`，可 `paused → active` 或显式 `cancelled`；任务开始失败单独记录。恢复不重置基线，过期验证通过 revision 检查不得标记完成。已允许但未配对的操作阻止验收，明确恢复只放弃旧配对，不伪造操作成功。

`harness_adapters.py` 负责 Codex、Claude Code、Cursor、Gemini CLI 原生事件归一化及配置片段生成；MCP opt-in 工具通过 `core.py` 支持其他本地 stdio 宿主。显式 @ckb 指令才开始任务，部分宿主无首轮注入或稳定相关 ID 时按实际能力降级。仅检查明确文件路径，不解析或执行任意 shell；宿主审批和沙箱不变。停止事件基于真实契约验收，不自动循环或执行尝试。CLI/MCP/Hook 使用同一生命周期，测试见 `tests/test_harness.py`，决策见 `agent-harness-adapter.md`。
