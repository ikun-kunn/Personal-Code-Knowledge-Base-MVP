# Personal Code Knowledge Base MVP

A local knowledge index for AI coding. It keeps conventions, architecture decisions, patterns, incidents, and existing code in one searchable place, then produces a small context pack with file and line references.

项目目标是让 AI 在不同模块和开发阶段遵守同一套编码规范，复用已有决策和踩坑经验，并按任务检索相关上下文。

## Quick start

Requires Python 3.10+ with SQLite FTS5 trigram support. Basic text retrieval and Python structure indexing work without a server, API key or additional Python packages. JavaScript, TypeScript, Java and Vue structure indexing use an optional parser extra.

```powershell
python -m ckb init
python -m ckb index
python -m ckb search "error handling" --scope src/auth/login.py
python -m ckb context "add login retry" --scope src/auth/login.py --budget 6000
python -m ckb context "add login retry" --scope src/auth/login.py --refresh
python -m ckb check
python -m ckb doctor
```

On a system where `python` is not on the path, use the full path to its executable. To install the `ckb` command, run `python -m pip install -e .`.

需要完整的多语言结构索引和 MCP 时，建议使用项目专用环境（避免修改系统 Python）。在本项目目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[languages,mcp]"
.\.venv\Scripts\python.exe -m ckb index
```

如果 `.venv` 已经存在，直接从安装步骤开始。之后 CLI 和 MCP 都使用同一环境的解释器；否则缺失的可选解析器会使相应语言退回文本检索。MCP 配置中的 `command` 可指向本项目 `.venv/Scripts/python.exe` 的绝对路径。

`init` creates `.ckb/config.json` and a **draft** style card. Edit that card with the project's real rules and set `status: active`. Draft and deprecated cards are excluded from ordinary retrieval. The repository's `AGENTS.md` instructs coding agents to retrieve context before editing.

Create a reusable card:

```powershell
python -m ckb add decision "Use explicit result types" --summary "Service errors use typed results" --scope "src/service/**" --body-file decision.md
python -m ckb index
```

Cards are Markdown with simple `key: value` front matter. Required keys are `kind` (`rule`, `decision`, `pattern`, `incident`, `note`), `status` (`active`, `draft`, `deprecated`), `title`, `summary`, and `scope` (a glob matching the task path). Edit cards directly when you need a filename or title outside the CLI's simple slug format.

Optional front matter keys add asset-catalog governance (see below): `anchors: path[:qualified_symbol], ...` binds a card to concrete code evidence for freshness tracking, and `pinned: true` (rule cards only) fixes a rule to the front of every applicable context pack.

Rule cards may also become **executable**: add `language` (`python`, `javascript`, `typescript` or `java`), a single-line ast-grep `pattern` (e.g. `print($$$ARGS)`) and an optional `severity` (`warning`/`error`). Install the lint extra to run them:

```powershell
python -m pip install -e ".[lint]"
python -m ckb lint            # exits non-zero on findings or incomplete checks; --scope GLOB --json
```

Without the extra, `ckb lint` prints install guidance and cards without patterns stay ordinary knowledge cards. See “Executable rule cards” below.

## MCP 接入

在知识库源码目录安装 MCP 扩展。随后在目标项目运行 `ckb init`（已有配置可跳过）。

```powershell
python -m pip install -e ".[mcp]"
```

将下面的配置合并到支持 `mcpServers` 格式的客户端配置里。把 Python 路径换成安装了扩展的解释器，把项目路径换成目标项目的绝对路径。保存后重新加载客户端。

```json
{
  "mcpServers": {
    "code-knowledge": {
      "command": "C:/path/to/python.exe",
      "args": ["-m", "ckb", "--root", "C:/path/to/project", "mcp"]
    }
  }
}
```

在助手里说「先用 `task_context` 为登录接口重试取上下文，目标文件是 `src/auth/login.py`」。有提示词菜单的客户端也可选择 `development_workflow`。

- `task_context` 会在检索前增量刷新索引，按目标路径取规则并返回带准确行号的上下文。异常知识卡片会作为警告返回，但不会阻断其他有效来源。CLI 的 `context --refresh` 使用相同的应用入口。
- `find_examples` 从现有索引查符号、架构决策或踩坑记录，只返回摘要和出处。需要先调用 `task_context` 或手动索引。
- `find_symbols` 与 `find_dependencies` 从同一个已刷新索引查询 Python、JavaScript、TypeScript、Java 和 Vue 的定义和显式导入引用，返回语言、源码路径和行号；前者支持限定文件/目录、符号类型和语言，后者支持正向及反向查询，并标明无法确认的关系。
- `analyze_impact` 对受支持语言的文件或词法符号做多跳反向导入分析，返回建议检查的文件、证据链、静态关系级别和截断信息。`task_context` 对已有的受支持源码文件会自动附带小型影响预览；设置 `include_impact=false` 可关闭。
- `knowledge_health` 返回知识资产体检面板：陈旧锚点、同作用域规则重叠组与本地引用计数。
- `knowledge_evidence` 刷新并查询知识证据图：代码符号、卡片依赖、可执行约束、显式测试与静态测试候选，保留实际声明行及依赖证据。
- `test_rule_cases` 运行规则的正反例；`rule_readiness` 检查草稿启用资格。`--allow-drafts` 额外启用 `propose_rule`，只写入 draft；人工启用仅提供 CLI 命令。
- `check_rules` 在安装 `[lint]` 扩展后执行 active 可执行规则卡（ast-grep 模式），返回双证据违规（规则出处 + 代码位置）、执行错误和 `passed` / `complete` 状态；未安装时返回安装指引。
- 若希望助手写回经验，在启动参数末尾加上 `--allow-drafts`。这会启用 `capture_draft`，要求提供来源或验证证据。审核草稿后手动改成 `active`，下次刷新即可检索。

每个服务实例使用启动时指定的项目目录。多个项目可用不同名称配置多个实例。

### 从另一款代码助手复用本机 Codex 能力

在 MCP 客户端配置的 `args` 末尾追加 `"--codex-home", "C:/path/to/.codex"`，其中路径指向你的 Codex 配置目录。桥接模式需要 Python 3.11+。要转发某个 MCP，再追加 `"--upstream", "服务器名称"`，可以重复指定。

1. 调用 `list_local_capabilities` 查看启动时发现的个人及项目 Skill、Agent 定义和允许转发的服务器。
2. 调用 `list_upstream_tools` 获取选定服务器的工具及参数，再用 `call_upstream_tool` 调用。检查返回中的 `isError`。转发支持 Codex 配置中的本地 stdio 服务器，每次操作建立独立会话。
3. 用 `read_local_definition` 按名称读取 Skill 的 `SKILL.md` 或 Agent 的说明与指令。Skill 引用的脚本和资料仍需客户端访问。运行 Agent 需要客户端支持相应的代理能力。

启动时读取目录和配置。上游程序在发现工具或调用时才会启动。转发名单由启动参数指定，调用遵循上游配置里的工具启用和禁用名单。

## Architecture：本地模块化知识内核

设计参考 [TencentDB Agent Memory 的按需知识检索](https://github.com/TencentCloud/TencentDB-Agent-Memory#technical-implementation) 以及 [MemoryKnowledge 的源码分层](https://github.com/TencentCloud/TencentDB-Agent-Memory/blob/feat/server_team/MemoryKnowledge/README.md)。借鉴其资产、索引、存储与接入边界，保留当前项目的单进程、离线、低依赖特点；没有复制其实现或要求部署外部服务。

```text
                 CLI                     MCP / optional bridge
                  \                       /
                   +------ ckb.core ------+       stable API
                            |      |
                    indexer.py  retrieval.py / graph.py / impact.py / doctor.py / lint.py
                       |   \        /   |
            sources.py / structure.py  storage.py
                       |                   |
                  project.py          index.sqlite3
                       |
               config.json + source + Markdown cards
```

| Module | Responsibility |
| --- | --- |
| `model.py` | `Entry` values, card status/kind, normalized scope matching |
| `project.py` | Project configuration and durable Markdown knowledge assets, strict validation |
| `sources.py` | Safe file discovery and line-linked chunks |
| `structure.py` | Shared structure records and Python AST lexical extraction |
| `language_structure.py` | Optional parser registration, grammar version/availability, syntax-error policy |
| `lang_ecmascript.py`, `lang_java.py`, `lang_vue.py` | Grammar-backed named declarations, import/re-export and Vue SFC block extraction |
| `storage.py` | Local SQLite/FTS5 and AST schema, transactions, read snapshots, candidate query |
| `indexer.py` | Incremental refresh, policy/config fingerprint and invalid-source handling |
| `retrieval.py` | Status/scope filtering, ranking, budgeted and precisely cited excerpts |
| `graph.py`, `language_graph.py` | Source-linked multilingual symbol and outgoing/incoming static import queries |
| `impact.py` | Bounded reverse traversal, evidence chains and optional context preview |
| `doctor.py` | Knowledge-asset health: stale anchors, same-scope rule overlaps, local usage counts |
| `lint.py` | Optional executable rule cards via ast-grep; dual-evidence findings, governance and graceful degradation |
| `core.py` | Stable public functions; `task_context` unifies refresh and retrieval |

项目源码和 Markdown 卡片是可信的原始资料；SQLite 是可重建的派生索引，不应手工编辑数据库或把它提交到版本控制。已有索引会在首次刷新时自动补齐元数据、重新建立条目，不会修改知识卡。任务作用域用于筛选规则与参考资产，并非多租户访问权限。

## How retrieval works

- The index scans Git tracked and untracked, nonignored files when the directory is a Git repository. Otherwise it prunes excluded and hidden directories before recursion. It skips symlinks and ordinary files over the configured size limit.
- Code and ordinary Markdown are split into overlapping, line-numbered chunks. Knowledge cards stay whole. SHA-256 makes reindexing incremental; a change in configuration or indexing policy rebuilds affected derived data even when source bytes are unchanged. Missing derived-data tables invalidate the index for reconstruction. Deleted or invalid sources lose their previous entries. `index` returns warnings for malformed cards while `check` remains strict. Unexpected database failures roll back the refresh.
- SQLite FTS5 trigram search handles English and Chinese substrings. Exact title, summary and path matches increase relevance; sub-trigram tokens (e.g. `AI`, single CJK characters) add a literal word-boundary boost so mixed queries are not silently degraded. FTS candidates are rank-ordered and capped at a bounded window (default 5000 rows) before Python-side scoring; governance rule retrieval is never windowed. Status, kind and applicable scope are evaluated before the result limit; ordinary documents are not treated as scoped cards. `search` without a task path is useful for exploring cards across scopes. `context` without a target uses only global (`**`) knowledge cards; with a target it includes matching active rules first, and `pinned` rules lead the pack.
- The index uses SQLite WAL mode so readers keep a consistent snapshot while a refresh writes. `index --vacuum` reclaims free pages after large rebuilds; FTS segments are merged automatically on each changing refresh. `search --include-inactive` (alias of `--include-drafts`) includes both draft and deprecated cards.
- `context` limits characters and entries, reserves room for search results when many rules apply, and preserves query-hit lines in excerpts. Source ranges describe only displayed lines. CLI `context` reads the last saved index; `context --refresh` and MCP `task_context` refresh sources first and include bounded warning information.

`check` validates cards and configuration. It does not lint arbitrary project code; run the project's own formatters, linters, type checks, and tests for enforcement. For code structure rules across languages, an AST rule engine is a sensible follow-up.

## Python CodeGraph：轻量符号与依赖索引

不需要执行、安装被索引的项目，也不需要图数据库或模型密钥。先运行 `index`（或 MCP `task_context`），随后可以直接查询。

```powershell
python -m ckb index
python -m ckb symbols IndexStore --kind class
python -m ckb symbols --path ckb/storage.py
python -m ckb dependencies ckb/core.py --local-only
python -m ckb dependencies ckb/storage.py --direction incoming --local-only
python -m ckb symbols find_symbols --json
```

- 符号索引记录类、函数、方法（含异步及嵌套定义）的词法全名、类型和准确源码行号。`--path` 可限定文件或目录。CLI 两项命令和 MCP 工具均读取保存的索引，结果数量可限制在 1–200 条。
- 依赖索引保存显式 `import` / `from ... import ...` 及相对导入、别名的语句位置。正向查询查看某个文件引用哪些模块；反向查询查看哪些文件引用它。每条记录引用真实语句，而不是只展示可能相关的文件名。
- `indexed_module`：匹配到唯一且未发现已索引父包冲突的本地模块路径；`possible_submodule`：`from pkg import name` 的子模块候选，也可能实际为包属性；`external_or_unindexed`：无法在本索引找到；`ambiguous_module` / `ambiguous_submodule` / `ambiguous_parent`：路径存在冲突；`incompatible_parent`：父模块不是包或物理目录不兼容；`invalid_relative`：无法从当前路径确定相对模块。后几类不会捏造目标路径；`--local-only` 仅显示有索引目标的记录（包括明确标注的候选）。
- 常规 `src/` 布局将目录下模块作为顶级候选；如果所索引的 `src/__init__.py` 存在，则把 `src` 当作实际包。此设置变化会重算模块身份。解析使用源文件字节与 Python 语法版本；解析失败时原文本仍可检索、旧符号及引用会被清理，并持续报告警告。
- `index` 结果附带 `python_modules`、`python_symbols`、`python_imports`、`python_parse_errors`，Python 结构与原文本在同一个事务中更新。旧数据库自动增加派生表，无需删除知识卡，也不需要全新部署。

上述 Python 规则是静态模块/定义索引，不等价于完整的运行时调用图或真实影响面分析。动态导入、运行时 `sys.path`、包内动态重导出、条件执行不在 Python 解析范围内。查询模块时请用 `--root` 选择实际项目根目录。

## 多语言结构索引：JavaScript / TypeScript / Java / Vue

除了内置 Python AST，使用可选 [Tree-sitter 官方绑定](https://github.com/tree-sitter/py-tree-sitter) 和对应语法解析器，不执行源代码，也不需要 Node、Java 工具链、向量服务或模型密钥。

| 语言 | 定义索引 | 静态依赖范围 |
| --- | --- | --- |
| Python | 类、函数、方法、嵌套定义 | 显式绝对/相对导入与标注的子模块候选 |
| JavaScript（JS/JSX/MJS/CJS） | 类、函数、方法、变量、具名箭头函数 | ES `import` 和有来源的 `export`；跨 JS/TS 路径匹配 |
| TypeScript（TS/TSX/MTS/CTS） | 上述定义，另有接口、类型别名、枚举、命名空间 | ES 静态导入与重导出，包括 type-only 语句（不保证运行时加载） |
| Java | 顶级/成员类、接口、枚举、record、注解、方法及构造器、字段 | 显式类型导入及 static owner；包通配符不伪造目标 |
| Vue SFC（.vue） | 文件级组件导航项与 JS/TS 脚本定义 | JS/TS/Vue 相对导入、`script src`、标注的模板组件使用候选 |

使用统一的命令（下面以目标项目在 `--root` 为例；已安装的 `.venv` 可直接从其他目录调用）：

```powershell
.\.venv\Scripts\ckb.exe --root C:/path/to/project index
.\.venv\Scripts\ckb.exe --root C:/path/to/project symbols Service --language typescript
.\.venv\Scripts\ckb.exe --root C:/path/to/project symbols --language java --kind class
.\.venv\Scripts\ckb.exe --root C:/path/to/project dependencies src/app.ts
.\.venv\Scripts\ckb.exe --root C:/path/to/project impact src/service.ts --depth 3
```

- ECMAScript 只解析明确的相对导入路径：唯一的完整文件路径为 `indexed_module`，扩展名/目录入口推断出的唯一候选为 `possible_module`，多个候选为 `ambiguous_module`。不解析包管理器、`tsconfig` 别名、CommonJS `require`、动态 `import()`、路径转译或构建器查询参数。Java 用声明的 package 与类型词法全名定位，不把同名 JS/TS 类当作 Java 目标，也不推断同包默认引用。
- `index` 的 `language_counts` 按语言给出文件、符号、导入、语法错误及解析器未安装的数量。CLI/MCP 的符号与依赖 JSON 提供 `language`；解析器版本及可用性参与增量索引指纹。
- 缺失解析器时仍保留文本索引，按语言报告降级；语法失败的文件保留文本但清除旧结构。修复语法或安装解析器后再次 `index` 可恢复，旧数据库自动增量增加结构表。
- 其他语言、运行时调用图、动态导入及编译器语义解析未实现。该功能提供证据和审查建议，而非完整编译/类型检查。

### Vue 单文件组件

依据 [Vue SFC 规范](https://vuejs.org/api/sfc-spec.html) 和 [script setup](https://vuejs.org/api/sfc-script-setup.html)，使用可选 HTML grammar 识别顶层语言块，复用 JS/TS 解析器，不执行 Vue 或 Node。正常 `<script>`、`<script setup>`、`lang="ts"`/`tsx`/`jsx` 的定义与导入返回原 `.vue` 文件的准确行号；普通 `<script src="./shared.ts">` 记录外部脚本引用。

```powershell
.\.venv\Scripts\ckb.exe --root C:/path/to/vue/project index
.\.venv\Scripts\ckb.exe --root C:/path/to/vue/project symbols --language vue --kind component
.\.venv\Scripts\ckb.exe --root C:/path/to/vue/project dependencies src/App.vue
.\.venv\Scripts\ckb.exe --root C:/path/to/vue/project impact src/components/Card.vue --depth 3
```

- `component` 是基于文件名及模板/脚本块范围的导航项，不是假定的运行时组件名。显式的 JS、TS、Vue 相对导入沿用现有路径解析规则。
- 在 HTML 模板边界可靠、模板语法树无错误时，`script setup` 中唯一的 PascalCase 相对 `.vue` 导入绑定与模板中的同名或短横线标签匹配，会额外产生 `vue_template_component` 引用，标为 `possible_component_use`，引用真实标签行。`import type` 和显式类型导入项保留为类型级静态引用，不参与模板组件匹配。不会假定未知标签或动态 `<component :is>` 的来源，也跳过 `v-pre` 子树。
- Vue 插值中常见的 `<` 比较不会破坏脚本行号：仅在 HTML 文本中遮蔽完整插值，保留字节与换行，不跨越模板闭合标签。模板内部 HTML 语法树不完整或插值边界存在歧义、但顶层边界清楚时，脚本仍能索引，不过不推断模板使用候选。脚本语法错误或块边界不可靠时仅保留文本检索。
- 不解析 Options API 的动态组件注册、Vite 别名、完整模板表达式或运行时组件关系；样式及 Pug 等预处理模板不提供组件结构推断。

## 修改影响分析（多层反向依赖）

修改文件或公共符号前，可以追踪依赖它的模块与测试文件，再沿着反向导入关系展开，获得逐跳可核对的建议检查清单。

```powershell
python -m ckb index
python -m ckb impact ckb/storage.py --depth 3
python -m ckb impact ckb/storage.py --symbol IndexStore --depth 4 --json
python -m ckb impact ckb/storage.py --indexed-only --limit 10
python -m ckb context "调整索引存储" --scope ckb/storage.py --refresh
```

- 默认深度 3，支持 1–8 跳；`--limit` 限制 1–200 个返回文件。循环依赖不会导致死循环，原始目标不计入结果；`reachable_files` 是深度范围内的去重文件数，`depth_limited` 和 `result_limited` 分别说明深度及结果边界。
- 每个结果包含从该文件指向原始目标的导入链、每一跳的路径和源码行号。`indexed_chain` 表示全链由唯一静态模块匹配构成；任何 `possible_submodule`、`possible_module` 或 `possible_component_use` 跳都会使其成为 `possible_chain`。默认保留此类候选并标记；`--indexed-only` 排除它们。
- 在指定深度内优先展示全 `indexed_module` 的链，即使另一条候选链更短。`depth` 表示所选证据链长度，`minimum_depth` 表示所选图中最短距离，两者可能不同。
- `--symbol` 必须提供目标文件中准确的词法全名，例如 `IndexStore` 或 `IndexStore.transaction`。`named_import` 或 `enclosing_name_import` 只说明证据链最后一跳显式导入对应名字或外层名字；其他模块引用仍保留为检查候选，不能据此推断任一文件实际调用了该函数或方法。
- 查询在一个已保存的 SQLite 快照内复用各语言的静态解析规则。覆盖信息包含整个索引的源码文件数、Python 文件数、语法错误数、解析器缺失文件数、未解析记录数。动态导入、隐式包初始化、运行时调用/派发及尚未支持的源文件类型仍未建模；即使没有结果，也不能证明修改没有影响。

MCP 可直接调用 `analyze_impact(path, symbol, max_depth, limit, include_candidates)`。`task_context` 以及 CLI `context --refresh` 会在存在具体已索引的支持语言目标、剩余预算至少 1200 字符时尽力附带两跳、最多五个文件的来源预览；预览占剩余预算不超过 20% 且最多 900 字符。CLI `context --no-impact --refresh` 或 MCP `include_impact=false` 可关闭。`context --limit` 仍限制普通检索条目，预览另有自己的五文件上限，不会挤掉主体规则和代码。

## 知识资产体检与时效治理（asset catalog）

借鉴 [TencentDB Agent Memory](https://github.com/TencentCloud/TencentDB-Agent-Memory) 资产目录的 lifecycle / usage / 固定绑定维度，在完全离线、零服务的前提下本地化落地。知识卡不只是静态文本，而是可追踪时效、可统计引用、可固定优先级的资产。

```powershell
python -m ckb doctor
python -m ckb doctor --json
python -m ckb doctor --ack .ckb/knowledge/auth-lesson.md
python -m ckb lint
python -m ckb lint --scope "ckb/**" --json
```

- **锚点时效（lifecycle）**：卡片 front matter 可选 `anchors: src/auth.py:authenticate, src/config.py`。每项是具体项目相对路径，可带一个词法限定符号名（不接受 glob）。唯一可定位的符号采用版本化声明指纹，文件锚点和不具备声明指纹的目标使用文件 SHA-256。文件删除、符号消失、歧义、解析不可用和已复核内容偏移分别报告；直接偏移 `changed` 会持续保留到人工复核，即使内容后来恢复也不会自动通过。告警进入 `index` / `task_context`，不自动降级卡片 status。
- **人工确认**：复核卡片后运行 `ckb doctor --ack CARD` 重置锚点基线；在下一次 `ckb index` 重新核验前保持 `pending_refresh`，不提前宣称通过。
- **固定绑定（pinned）**：`pinned: true` 仅限 `rule` 卡。固定规则在适用上下文包中**置顶且不受普通规则数量上限约束**（仍受总条目数与字符预算约束），对应 TencentDB Proxy 装配的「固定绑定层」，保证基线规范不被相关性排序挤掉。
- **引用统计（usage）**：`task_context` 每次把命中的知识卡记一次本地引用（hits + 最近使用时间），纯本地计数、不上报、不需要服务。`doctor` 据此展示哪些经验真正被复用。
- **冲突提示（governance）**：`doctor` 把共享同一 scope 的多张 active 规则分组列出，提示人工审查潜在冲突；并汇总卡片总数、各状态数、已锚定数与固定规则数。
- `doctor --json` 与 MCP 工具 `knowledge_health()` 返回同一结构化快照，供助手在依赖旧卡片前先体检。

```markdown
---
kind: rule
status: active
title: Service error wrapping
summary: Wrap service errors in typed results
scope: src/service/**
pinned: true
anchors: src/service/errors.py:wrap_error
---

Body evidence...
```

## Executable rule cards：知识即约束

普通检索工具把规则当提示文本注入，指望模型自觉遵守。ckb 让规则卡可被机器执行：同一张 Markdown 卡既给助手提供上下文，也能在 CI 里门禁（`ckb lint` 命中或执行不完整即非零退出）。知识与强制共用唯一事实源，闭合资产目录打开的环。仓库 CI 实际运行 `ckb check` 和 `ckb lint`。

- **可选字段**：`rule` 卡可加 `language`（python/javascript/typescript/java）、单行 ast-grep `pattern`（如 `print($$$ARGS)`、`from .cli import $$$N`）与 `severity`（warning/error，默认 warning）。无 pattern 的卡仍是纯知识卡。
- **双证据**：每条违规同时给出规则出处（`rule_path:rule_line`）与代码位置（`path:start_line-end_line`）及命中片段，可下钻、可追溯。
- **治理不变**：只执行 active 规则卡；draft/deprecated 不执行。`ckb check` 对带 pattern 的卡做尽力而为的括号配平预检（识别转义字符串和注释），安装扩展后还会用 ast-grep 校验模式编译；复杂语言语法以匹配器为准。
- **检查完整性**：`passed` 仅在无违规且 `complete` 为 true 时成立；卡片、匹配器、读取及相关源文件发现错误通过 `errors` / `error_count` / `skipped_files` 报告。超出 `max_file_bytes` 的匹配文件使检查不完整。`--limit` 只限制返回的 findings 数量（`finding_count`），继续检查其余文件并统计 `total_findings`，不隐藏后续错误。
- **优雅降级**：未安装 `[lint]` 时 `ckb lint` 给出安装指引而非崩溃；MCP `check_rules` 同理。
- **边界**：仅单行结构模式，语言限定四种；TypeScript 规则匹配 `.tsx` 时使用 TSX 语法，JavaScript 语法覆盖 JSX；Vue 无 ast-grep 语法，故排除。不做跨文件或语义分析，不替代完整 linter/类型检查。扫描遵循项目配置、Git 忽略规则和作用域。

```powershell
python -m ckb lint                 # 全仓库；命中或执行不完整返回退出码 1
python -m ckb lint --scope "ckb/**" --json
```

仓库自带一条可执行架构守卫 `no-cli-import-in-layers.md`（内层禁止导入 CLI），真实代码零违规。

### Rule self-verification and incident promotion：规则自验证与经验升级

可执行规则卡可增加 `cases: .ckb/rule-cases/no-cli-import-in-layers.json`，引用独立、可版本控制的正反例 JSON：

```json
{
  "version": 1,
  "cases": [
    {"name": "forbidden inner import", "source": "from .cli import main\n", "expect": 1},
    {"name": "allowed core import", "source": "from .core import init\n", "expect": 0}
  ]
}
```

`expect` 是准确匹配数，必须包含至少一个正例和一个反例；每套最多64个用例。先验证完整源码语法，再调用同一个 ast-grep matcher，绝不运行素材源码。Python 用标准 AST 验证，其他语言的语法验证需要 `[languages]`；TypeScript 默认 `typescript`，用例可指定 `variant: tsx`。报告记录规则位置、模式及 SHA-256、用例文件哈希、matcher 版本、实际匹配数量和行号，不宣称所有语法变体或行为都已覆盖。

```powershell
python -m ckb rule test --require-cases --json
python -m ckb rule test --card .ckb/knowledge/no-cli-import-in-layers.md
```

CI 使用严格模式，要求每条 active 可执行规则均配置且通过用例；普通 lint 对没有 `cases` 的旧规则兼容，但已配置的用例失败、缺失或无法验证时检查不完整、不能通过。显式指定 draft 可测试但不会启用该规则。用例 JSON 只参与内容指纹与证据图，不进入源码检索；active 用例变动纳入变更契约治理漂移检查，即使位于 Git 忽略目录。

事故到约束的人工审核流程（以下为示例路径，先准备实际 incident 和用例文件）：

```powershell
python -m ckb rule propose .ckb/knowledge/incident.md --title "No print" --summary "Use logging" --language python --pattern 'print($$$ARGS)' --cases .ckb/rule-cases/no-print.json --scope 'src/**'
python -m ckb rule readiness .ckb/knowledge/no-print.md --json
python -m ckb rule promote .ckb/knowledge/no-print.md --approve
python -m ckb index
```

- `propose` 只创建 draft，绑定明确的 active incident 与已存在的用例格式；不修改已有卡片。
- `readiness` 检查 active、无循环的知识依赖，要求直接 incident 有源码锚点和声明回归测试，相关证据已索引且未过期，规则用例通过，草稿在当前真实源码扫描无违规且执行完整。声明的回归测试仍标记未执行，不冒充测试结果。
- `promote --approve` 是显式人工批准入口：重新执行资格检查、核对已验证的证据文件哈希，再原子地将 draft 改为 active。无自动晋升、无 MCP 启用工具；本地可信工作流不是权限沙箱。修改后重新索引，由 CI 再次校验规则和用例。

## Knowledge evidence graph：知识证据依赖图

知识卡增加两个可选字段，旧卡片完全兼容。声明关系作为原始知识，索引事务化保存派生边及 front matter 的真实行号。

```markdown
---
kind: rule
status: active
title: Preserve the storage boundary
summary: Follow the documented storage architecture
scope: ckb/**
depends_on: .ckb/knowledge/local-knowledge-architecture.md
anchors: ckb/storage.py:IndexStore.refresh_card_anchors
tests: tests/test_catalog.py:AssetCatalogTests.test_anchor_tracks_target_change_and_acknowledgement
---

Why this rule exists and how it is verified.
```

```powershell
python -m ckb evidence ckb/storage.py --symbol IndexStore.refresh_card_anchors
python -m ckb evidence .ckb/knowledge/tencentdb-inspired-asset-catalog.md --depth 4 --json
```

- `depends_on`：当前卡片依赖另一张具体 `.ckb/knowledge/*.md` 卡片，按反向依赖追踪受影响卡片；不接受 glob 或自引用。多卡循环不会无限遍历，在返回范围内报告循环组。
- `tests`：明确声明某个测试文件或词法限定测试符号作为证据。它与 `anchors`、`depends_on` 一样参与文件内容指纹核验；缺失、歧义或解析不可用时提供复核信息。测试声明不是执行结果。
- 查询具体文件/符号时命中显式锚点、声明测试或知识依赖，再向上追踪依赖这些卡的卡片。符号查询包括文件级锚点，但不会把其他符号的专属锚点混入。`scope_matches` 仅表示适用性，与显式依赖分开。
- 边保留声明出处 `source_path:source_line`，符号节点返回真实定义行。`rule_check` 节点显示已声明的可执行模式；`candidate_tests` 通过两跳静态导入及文件名启发式建议测试，标记 `candidate_not_executed`；`declared_tests` 标记 `declared_not_executed`。两者均不能证明测试覆盖或通过。
- 默认只遍历 active 知识卡，可以用 `--include-inactive` 查看非活跃卡；活动卡引用缺失或非活跃依赖会报告问题。直接陈旧证据会沿活跃依赖产生 `dependency_stale` 复核提示，上游复核后重新计算。直接指纹漂移仍需要人工 `doctor --ack`。
- `--depth`（1–8）、`--limit`（1–200）、500 条图边和有限静态候选分别有明确的截断标记。`--no-static` 禁用静态测试候选；CLI 和 MCP `knowledge_evidence` 使用相同的刷新及查询流程。
- 变更契约会额外收集不受展示深度/条数限制的 active 知识依赖闭包和显式测试声明，即使依赖规则的 scope 与变更文件不同，也不会遗漏来自证据图的复核提示。

### Symbol fingerprints：符号级结构指纹

无需修改旧卡片语法。给锚点附上唯一词法名字（如 `src/service.py:Service.fetch`），即可减少同文件无关函数修改触发的复核；没有符号名字仍保留原有文件级语义。

| 指纹模式 | 覆盖范围 | 比较行为 |
| --- | --- | --- |
| `python_ast_v1` | Python 函数、方法、类 | AST 字段，包括装饰器、签名、注解、字面量和方法体；不包含行列位置及未入 AST 的注释或 type comments |
| `declaration_bytes_v1` | JavaScript、TypeScript、Java 声明 | Tree-sitter 声明的原始字节及相关声明外层（如 `export`、`const/let`、Java 字段类型/修饰符）；保留声明内格式/注释，同一声明的多个绑定可能共享包络 |
| `vue_script_bytes_v1` | Vue 内部 JS/TS 脚本符号 | 声明指纹及原始 script 开始标签，包含 `setup`、`lang` 等块属性 |
| `file_sha256` | 文件级锚点、知识依赖、Vue 组件整体导航符号 | 完整文件字节哈希，保守复核 |

- 仅在唯一成功解析的符号上比较声明指纹，不猜测重载、缺失或解析不可用的目标。符号移动到其他文件仍失去原路径锚点；依赖、父类上下文、模块全局或运行时行为可能改变但词法声明不变，需配合文件锚点、影响分析与测试检查。不是语义等价证明。
- `ckb symbols --json` / `knowledge_evidence` 的符号节点提供 `fingerprint`、`fingerprint_kind`；图边及 `doctor --json` 显示 `reviewed_basis`、`current_basis` 和 `review_pending`，便于区分旧基线和当前观测。直接漂移的复核标记在还原、目标暂时缺失或解析失败后仍保留。
- SQLite schema v3 与索引 policy 10 采用增量列迁移。旧的符号锚点只有文件哈希时，只有原先已核验状态且整个文件的哈希仍相同才自动转换为符号基线；发生漂移、已过期或算法不一致的锚点继续要求人工复核。索引不会通过迁移自动批准现有警告。

```powershell
python -m ckb evidence ckb/storage.py --symbol IndexStore.refresh_card_anchors --json
python -m ckb doctor --json
```

## Verifiable change contracts：可验证变更契约

将任务上下文、代码影响、知识治理和可执行规则合成一个本地验收闭环。先冻结实际工作区基线，再修改代码，最后对照实际变更验证。基线包括任务开始前已经存在的未提交改动，不会简单地把全部 `git diff HEAD` 归到当前任务。

```powershell
$contract = python -m ckb contract begin "调整索引事务" --scope ckb/storage.py --scope tests/test_core.py --test-profile python-unittest --json | ConvertFrom-Json
python -m ckb contract show $contract.id
# 在约定范围内完成开发和必要的复核
python -m ckb contract verify $contract.id --run-tests --json
```

- `contract begin` 保存文件内容 SHA-256 基线、作用域、适用 active 知识、相关过期锚点、有限的静态影响及测试候选、带真实出处的有限上下文包。`--scope` 可重复，支持文件、目录及 glob；`--budget` 控制上下文字符数（500–16000）。首个明确作用域用于检索正文，适用知识清单独立于正文预算。
- `contract verify` 对比真实新增、修改和删除（重命名表现为删除加新增），检测越界修改；运行知识卡校验、全项目 active 可执行规则检查、变更文件的结构解析覆盖检查及相关知识锚点体检。已启用规则卡或治理配置发生变化时，即使在声明范围内也要求人工复核。
- 验收状态：`passed` 表示所有约定检查通过或确实不适用；`failed` 表示违反范围、规则或测试等要求；`incomplete` 表示无实际变更、依赖/解析/读取缺失、要求的测试未运行或验收期间工作区不稳定等；`review_required` 表示存在需复核的规则/配置变化或陈旧知识。多种问题同时存在时仍逐项报告，只有 `passed` 返回退出码 0。
- 测试是显式可选的验收要求。默认 `--test-profile none` 会明确报告 `not_required`，**不宣称测试通过**。选择 `python-unittest` 后，需显式加 `--run-tests` 执行当前解释器的固定 `unittest discover -s tests -v` 流程；记录退出码、测试与跳过数量及输出摘要哈希，空套件或全跳过不能当作验证通过。不执行来自知识卡的任意命令；仅在可信本地项目中运行测试。
- 基线与每次独立验收 JSON 收据存入 `.ckb/contracts/`（Git 忽略），不修改源码、知识状态或 Git index。检查和索引仍是本地操作。收据摘要可发现意外编辑，但不是签名或防篡改审计证明。
- MVP 需要 Git 工作区根目录，覆盖 Git 已跟踪/未忽略的普通文件及 CKB 配置和 Markdown 知识卡；不观察被忽略的新文件、符号链接或子模块（观察到不支持的文件类型时停止验收）。最多 20000 文件，前后两次快照用于识别验收期间变动；这不是并发锁、权限沙箱或运行时正确性证明。影响预览最多 5 个目标、2 跳、每目标 12 个候选，删除目标及截断显式标注，建议测试不能冒充已执行测试。

MCP 启动时加 `--allow-contracts` 才会暴露 `begin_contract`、`show_contract` 和 `verify_contract`。CLI 与 MCP 共用同一套契约和验收实现。

## Context evidence replay · 上下文证据回放与检索评测

```powershell
$receipt = python -m ckb replay capture "调整索引事务" --scope ckb/storage.py --json | ConvertFrom-Json
python -m ckb replay show $receipt.id
python -m ckb replay verify $receipt.id --regenerate --json
python -m ckb benchmark --dataset benchmarks/tasks.json --budget 6000 --limit 8 --json
```

- `replay capture` 显式保存与普通任务上下文相同的正文、实际展示的引用行范围、正文字符偏移、截断标记、规则/检索角色、文件 SHA-256、索引版本指纹及已展示的静态影响链；默认 6000 字符、8 个内容段，支持 `--no-impact`。收据保存于 `.ckb/context-receipts/`，不参与索引或变更契约。普通 `task_context` 不自动保存任务文本。
- `replay show` 原样返回旧内容，不重新检索。`replay verify` 直接比较磁盘中的文件字节；`--regenerate` 额外用原参数刷新并比较正文和引用集合。状态包括 `unchanged`、`changed`（包括删除）、`incomplete`（证据不可用）、`no_evidence` 和 `pack_changed`（原引用文件未变但输出变化）。只有 `unchanged` 返回退出码 0。正文相同而索引版本不同也会单独报告。
- 收据包含任务和代码片段，可能敏感；仅在用户明确要求时使用。SHA-256 是内容完整性校验，不是签名、模型已消费的证明或运行时行为证明。MCP 需加 `--allow-replay` 启用 `capture_context`、`show_context`、`verify_context`。
- `benchmark` 使用版本化人工标注的任务（`id`、`query`、`scope`、`required_sources`、`required_cards`）。在同一读快照、相同输出预算及段数限制下，比较 `governed`（适用规则和静态影响）与 `search_only`（无强制规则及影响预览）。每项任务报告匹配/遗漏路径、内容召回率、引用召回率、卡片召回率、标注精确率、倒数排名及字符预算利用率。静态影响引用不计作源码内容；标注不穷尽真实相关性，字符数不等于 token 数，结果不衡量模型回答正确性。MCP `benchmark_context` 同样支持评测；不增加实际任务使用计数。CI 运行该数据集展示指标，不凭空设定提升阈值。

## Adaptive context compiler · 自适应上下文编译器

`adaptive` 是 I14 的上下文编译基线；I15 的默认策略 `symbolic` 在其基础上加入声明范围检索。旧 `governed` 与 `search_only` 策略保留，`search` 本身的排序行为不变。

```powershell
python -m ckb context "调整索引事务" --scope ckb/storage.py --refresh --json
python -m ckb context "调整索引事务" --scope ckb/storage.py --refresh --strategy governed
python -m ckb benchmark --budget 6000 --limit 8
```

- 编排先保留适用规则及 pinned 顺序，再优先选择明确的已索引目标文件，不需要目标先命中 FTS。精确词法符号定义、相关 active 知识卡锚点和唯一解析的静态导入共同补充候选。范围不适用或非 active 卡片不进入编排；源文件及声明关联均来自同一读快照。
- 按规则、目标、知识与源码的角色和可用字符预算分配片段额度；先覆盖各路径的最佳片段，再添加补充片段。同一路径后续片段只展示未覆盖的连续行。仅含 front matter 的合法知识卡仍引用这些真实元数据。预算或段数不足时不能保证覆盖全部候选；JSON 明确报告未展示的 pinned 规则，纯文本上下文也提示遗漏数量。
- `--json` 返回实际展示的引用偏移、选取理由、目标是否展示等信息，不产生历史收据。被选中的陈旧知识卡在正文中附 `Review:` 提示，状态仍由人工复核，不自动确认。选取理由说明候选来源，并不证明静态引用对应运行时调用或整个声明都已展示。
- `benchmark` 在同一索引快照、相同字符预算和段数下比较各保留策略，额外报告 `target_content_hit` 与 `duplicate_source_line_ratio`（按展示的引用行范围计算）。这些是路径/行级代理指标，不是模型回答准确率。旧收据仍可读取；重检索单独报告 `strategy_changed`。

## Symbol-level retrieval · 符号级证据检索与重排序

```powershell
python -m ckb context "IndexStore.refresh_card_anchors" --scope ckb/storage.py --refresh --json
python -m ckb context "rule_readiness promote_rule" --scope ckb/ruleworkflow.py --refresh --strategy symbolic
python -m ckb benchmark --budget 6000 --limit 8
```

- 默认 `symbolic` 保留 I14 的规则、目标路径和证据约束。支持精确词法名称及 `Owner.method`/`Owner::method`；明确同名歧义、目标路径优先与未找到，不将缺失的限定名称解析成其他类的同名方法。大小写不敏感匹配仅用于明确标识符请求并单独标识，普通描述词不会强行解释为函数名。辅助建议考虑名称组成、声明附近词法内容和知识卡锚点，区别于明确请求。
- 从同一 SQLite 快照拼接真实索引块，仅提取相应符号的连续范围；优先展示起始声明行，同文件多个明确请求可获独立片段，仍按实际行范围去重。候选提取有界（每符号前 256 行）；字符预算不足时标记截断，不能保证完整函数或类。
- `context --json` / 回放收据提供 `symbol_requests`（词法匹配、歧义）、`symbol_suggestions`（候选建议）、`symbol_evidence`（实际展示证据）。`entry_line_hit` 只表示符号入口行完整呈现，`line_coverage` 是声明范围内完整行比例，`complete` 表示该范围全覆盖。截断行或只在标题、依赖链中出现不算完整行；Python 的 `start_line` 保持 AST `lineno`，`declaration_start_line` 包含装饰器起始行（含多行装饰器）。源码切块按解析器物理行规则计算，不把 Unicode 分隔符当作额外引用行。这些结果不是运行时行为证明。
- 评测数据 v2 支持 `required_symbols: [{"path":"ckb/storage.py","qualified_name":"IndexStore.refresh_card_anchors"}]`，可选 `start_line` 区分同名重载/重复定义。缺失或歧义标签报错，v1 仍可使用。四种策略共享同一快照和预算，额外比较 `symbol_entry_recall`、`symbol_complete_recall`、`symbol_line_coverage`、`symbol_entry_mrr` 与 `labelled_line_precision`（完整展示的代码行中处于标注符号范围内的比例）。后者不意味着其他代码行一定无用，所有指标仍为离线代理指标。原有回放与契约能够读取，新收据会记录符号证据。

## Agent Harness Adapter · 多宿主任务生命周期

CKB 是可嵌入的知识、上下文和任务验收层，不是模型运行器。每个可信本地 Git 工作树允许一个未结束的托管任务，状态存放于被 Git 忽略的 `.ckb/harness/state.sqlite3`，与可重建索引分离。开始任务先建立原始变更契约，暂停、恢复不重新捕获基线；只有真实契约验收通过才标记 `completed`。取消不撤销代码编辑。

| 宿主 | 接入方式 | 自动能力与限制 |
| --- | --- | --- |
| Codex | `.codex/hooks.json` 原生 Hook | 显式提示词注入、apply_patch 范围门禁、前后事件配对、Stop 验收 |
| Claude Code | `.claude/settings.json` 的 hooks | 显式提示词注入、Write/Edit/MultiEdit 门禁与结果观察、Stop 验收 |
| Cursor | `.cursor/hooks.json` + MCP | 提示词创建任务，首次上下文由 `harness_current`/`harness_context` 获取；Write/Edit 门禁、文件变化观察及 stop 验收 |
| Gemini CLI | `.gemini/settings.json` 的 hooks | BeforeAgent 注入、write_file/replace 检查与 AfterAgent 验收；若无稳定调用 ID 就记录非配对观察 |
| OpenCode V1/V2 | 专用 MCP 配置 | 通用协作式生命周期，不声称拦截其原生工具 |
| Cline、Copilot / VS Code 及其他本地 stdio MCP 客户端 | 便携配置或 VS Code `servers` 格式 | 通用协作式生命周期；不声称内置宿主 Hook |

### 生成接入配置（先审阅，再合并）

安装 `.[mcp,languages,lint]` 后，在目标工作树中执行。以下命令只打印配置片段，不覆盖任何宿主设置；Windows 默认 PowerShell 引号，若宿主使用 Bash 则选择 `--shell posix`。应使用实际运行环境中安装了 CKB 的绝对 Python 路径。

```powershell
python -m ckb harness hook-config --host codex
python -m ckb harness hook-config --host claude
python -m ckb harness hook-config --host cursor
python -m ckb harness hook-config --host gemini
python -m ckb harness mcp-config --format standard
python -m ckb harness mcp-config --format opencode
python -m ckb harness mcp-config --format vscode
```

把对应 hooks 片段合并到现有设置，避免重复注册。Codex 需按宿主要求审阅信任 Hook；不自动修改用户设置、审批策略或沙箱。OpenCode V1 使用 `opencode-v1`；V2 使用 `opencode`。生成的标准 MCP 配置包含 `--allow-harness`，其他支持本地 stdio 的宿主也可用其兼容格式配置相同命令。

在原生 Hook 宿主的用户输入开头使用显式 JSON 指令：

```text
@ckb {"task":"调整索引事务","scopes":["ckb/storage.py","tests/test_core.py"],"test_profile":"none"}
@ckb {"action":"resume","id":"<run_id>"}
```

普通提示词不创建任务、不记录对话。Codex、Claude、Gemini 的开始/恢复指令返回带引用的上下文；Cursor 依赖 MCP `harness_current` 和 `harness_context` 完成首轮上下文准备，未准备时已识别写入会被拒绝。原生停止事件只尝试验收，不自动让 Agent 循环修复；Cursor 的结果通过 `harness_show` 或 CLI 查询。只在可信项目且用户显式声明 `"test_profile":"python-unittest","auto_tests":true` 时才在结束时自动运行该固定测试配置。

### 通用 MCP 与 CLI 工作流

没有原生 Hook 的宿主使用 `harness_start` → `harness_context` → `harness_pre_write` / `harness_post_write` → `harness_finish`，由宿主主动调用。`harness_current` / `harness_show` 查看任务及历史。MCP 默认不开放这些工具，启动时需 `--allow-harness`。

```powershell
$task = python -m ckb harness start "调整索引事务" --scope ckb/storage.py --scope tests/test_core.py | ConvertFrom-Json
$id = $task.run.id
python -m ckb harness context $id
python -m ckb harness pre-write $id --path ckb/storage.py --operation-id edit-1
# 经宿主正常审批执行变更后，报告观察事件
python -m ckb harness post-write $id --path ckb/storage.py --operation-id edit-1
python -m ckb harness finish $id
python -m ckb harness show $id
```

`pause` / `resume` 保留原契约；若前置允许事件未观察到结束，任务不能完成。仅在确认先前工具已停止时用 `resume --recover-pending`，记录放弃旧配对而不是伪造成功。退出或中断可暂停；`cancel` 取消本地状态，绝不执行 Git 回退。`finish --run-tests` 仅用于已选定的测试配置。

**边界：** 只检查已识别的文件写入工具与明确报告的路径，shell、其他工具和宿主未触发 Hook 的修改不被实时拦截；契约会检查可观察工作树的真实净变化。MCP 协作式调用不具备独立拦截能力。一个任务的上下文准备记录不证明模型读过全部内容；本地共享项目不提供多租户隔离。原始工具参数、响应和 transcript 不写入任务日志，显式任务与源码上下文由原契约保留。

实现依据：[Codex Hooks](https://developers.openai.com/codex/hooks)、[Claude Code Hooks](https://code.claude.com/docs/en/hooks)、[Cursor Hooks](https://cursor.com/docs/hooks)、[Gemini CLI Hooks](https://geminicli.com/docs/hooks/reference/)、[OpenCode MCP](https://opencode.ai/docs/mcp-servers/)、[Cline MCP](https://docs.cline.bot/mcp/mcp-overview)、[VS Code MCP](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)。本地验证使用原生协议样例及真实 MCP stdio，不代表每个宿主版本均已实际安装并通过运行测试。

## GitHub reuse assessment

| Project | Reusable part | MVP decision |
| --- | --- | --- |
| [MCP reference servers](https://github.com/modelcontextprotocol/servers) | Tool interface and filesystem/memory server examples | Use as a later integration pattern. The repository explicitly calls its servers reference implementations, so this MVP exposes a CLI first. |
| [TencentDB Agent Memory](https://github.com/TencentCloud/TencentDB-Agent-Memory) | Governed assets, knowledge engines, store/source boundaries and on-demand CodeGraph tools | Applied local module separation, asset lifecycle, multilingual structure/import queries and bounded impact paths. The asset-catalog lifecycle/usage/fixed-binding dimensions are now localized as card `anchors` + stale tracking, `pinned` rules, local usage counters and `ckb doctor` / `knowledge_health`; keep Markdown + SQLite without distributed services or background LLM extraction. |
| [Aider](https://github.com/Aider-AI/aider) | Repository map and bounded code context ideas | Keep source and line references; avoid importing its full coding-agent stack. |
| [ast-grep](https://github.com/ast-grep/ast-grep) | Structural search and lint rules | **Implemented (O8)** via the optional `ast-grep-py` binding: rule cards carry a `pattern`, `ckb lint` / MCP `check_rules` execute active rules with dual evidence (rule + code location) and gate CI. Languages limited to python/js/ts/java; single-line patterns; graceful install guidance when absent. |
| [sqlite-vec](https://github.com/asg017/sqlite-vec) | Local semantic retrieval extension | Optional future layer for synonym/intent matching; it is pre-v1 and requires an embedding model. |
| [Continue](https://github.com/continuedev/continue) | IDE/CLI agent workflows | Useful integration reference, but its README currently describes the repository as read-only. |

The implementation copies no third-party code. It addresses recurring gaps in similar tools: editable conventions with status and scope, source-linked evidence, bounded context, transactional incremental refresh, and offline operation. CLI and MCP use the same application API. Python AST and optional grammar-backed JavaScript/TypeScript/Java/Vue structure indexing plus bounded static impact traversal complement text retrieval; neither infers a runtime call graph or promotes draft knowledge. Consider additional languages or semantic recall only when actual retrieval needs justify them.

## Test

```powershell
python -m unittest discover -s tests -v
```
