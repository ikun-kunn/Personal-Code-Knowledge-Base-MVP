# ckb 代码审查与修复记录

> 项目已迁移至 `code-knowledge-base/`；文中相对路径均相对于该目录。PeerGrade 项目位于同级的 `peergrade-project/`。

- **审查对象**：工作区 `ckb/` Python 包（数据层、检索层、CLI/MCP、语言结构与图谱分析），并核对 `tests/` 与 `README.md`。
- **审查时间**：2026-11-27 16:10–16:25（GMT+8）。
- **验证环境**：项目 `.venv`（Python 3.14），已安装 `languages` 与 `mcp` 可选依赖；`pytest` 未安装，使用 `unittest` 运行测试。
- **审查方式**：逐文件静态审查、最小输入复现、全量测试、项目自检与重新索引。
- **重要说明**：审查期间工作区源码被外部进程持续修改（16:12–16:19）。本次修复基于 16:20 后的文件状态；所有结论均已复核。

## 一、结论摘要

| 编号 | 严重度 | 优先级 | 问题 | 状态 |
| --- | --- | --- | --- | --- |
| R1 | 阻断 | P0 | `.vue` 文件的语言值被数据库 CHECK 约束拒绝，导致整次索引回滚 | 已修复（审查期间外部修改） |
| R2 | 严重 | P1 | 首次索引并发建库竞态：`attempt to write a readonly database` | 已修复 |
| R3 | 严重 | P2 | 非 UTF-8 文件名触发 `UnicodeEncodeError`，整次索引回滚 | 已修复（二次复查补齐知识卡入口） |
| R4 | 中等 | P2 | 深层嵌套 Java 类型触发未捕获的 `RecursionError` | 已修复 |
| R5 | 低 | P3 | Vue 插值掩码对畸形输入最坏 O(n²) | 已修复（二次复查补齐无闭合分隔符场景） |
| R6 | 低 | P3 | `graph_counts()` 对未知语言直接字典下标，可能抛 `KeyError` | 已修复 |
| R7 | 低 | P3 | 写事务覆盖文件发现与解析，持锁时间过长 | 保留为一致性权衡，未改动 |

最终全量测试：**79 项通过，0 失败**；`python -m ckb check` 通过；`python -m ckb index` 正常完成，无警告。

## 二、问题明细与修复

### R1 Vue 语言值与数据库约束冲突（P0，已修复）

- **位置**：原 `ckb/storage.py:65` 的 `CHECK (language IN ('javascript','typescript','java'))`；产生冲突的代码为 `ckb/language_structure.py:23`、`ckb/lang_vue.py` 中的 `ForeignModule(..., "vue", ...)`。
- **原因**：`.vue` 文件走成功、缺失解析器和语法错误三条路径时都会产生 `language="vue"` 的记录，而 Python 侧校验允许 `vue`、数据库侧枚举不允许，写入时必然抛 `sqlite3.IntegrityError`。
- **证据**：以单个 `App.vue` 的最小工程调用 `core.index()`，复现 `CHECK constraint failed`；修复前全量测试有 7 项因此失败。
- **当前状态**：审查期间外部修改已放宽约束并加入 `foreign_schema_version` 迁移；本次复核确认 `tests/test_vue.py` 全部通过。未再改动相关代码。

### R2 首次索引并发建库竞态（P1，已修复）

- **位置**：`ckb/storage.py:124-148`（`IndexStore.__enter__` 与新增的 `_bootstrap`），入口 `ckb/indexer.py:42`。
- **原因**：`init` 原先只创建配置和知识卡，不创建 `index.sqlite3`。首次访问时多个线程/进程各自执行 `BEGIN IMMEDIATE` + 建表；SQLite 在这种情况下可能返回 `SQLITE_READONLY` 而非可等待的 `SQLITE_BUSY`，连接超时参数无效。
- **证据**：`test_concurrent_initial_refreshes_share_one_consistent_index` 修复前稳定在 `storage.py:148` 抛 `sqlite3.OperationalError: attempt to write a readonly database`。
- **修复**：
  1. `ckb/core.py:32` 的 `init()` 在 `project.init()` 后立即打开一次 `IndexStore`，预建数据库与完整 schema。
  2. `ckb/storage.py:124` 的 `__enter__` 将 bootstrap 拆为独立方法，并对 `locked` / `readonly` 类 `OperationalError` 做 8 次有界退避重试；每次重试重新建立连接并重新读取 schema 状态。
- **验证**：并发测试通过；完整套件无失败。

### R3 非 UTF-8 文件名导致整次索引回滚（P2，已修复）

- **位置**：`ckb/sources.py:18` 新增 `_utf8_encodable()`；过滤点在 `source_files()` 的候选循环中。原故障链为 `sources.py:50` → `indexer.py:86` → `storage.py` 的 SQL 参数绑定。
- **原因**：`git ls-files -z` 的输出用 `surrogateescape` 解码，路径可能含代理码点；SQLite TEXT 参数必须是合法 UTF-8，绑定时抛 `UnicodeEncodeError`。该异常发生在写入阶段，不在 `indexer.py` 的文件读取/解码 `try` 块内，事务整体回滚。
- **证据**：创建名为 `weird_\udcff.py` 的文件后调用 `core.index()`，修复前复现 `UnicodeEncodeError: 'utf-8' codec can't encode character '\udcff'`。
- **修复**：在 `source_files()` 中过滤无法编码为 UTF-8 的相对路径；这些文件不进入索引，其余文件正常刷新。
- **验证**：新增 `test_non_utf8_filename_does_not_abort_index`，确认正常文件仍被索引且无告警。

### R4 深层嵌套 Java 类型触发未捕获递归异常（P2，已修复）

- **位置**：`ckb/lang_java.py:108-119`（`_collect_type` 递归）与 `ckb/language_structure.py:118`（新增捕获）。
- **原因**：`_collect_type` 对成员类型递归无深度上限，且 `extract_java` 原本在 `analyze_foreign` 的异常处理范围之外；约 1200 层嵌套类会抛 `RecursionError` 并穿透 `index()` 与 CLI 的异常捕获。
- **证据**：构造 1200 层嵌套类源码调用 `analyze_foreign()`，修复前直接抛 `RecursionError`。
- **修复**：在 `analyze_foreign()` 中为所有语法提取路径（Java、JS/TS、Vue）统一捕获 `RecursionError`，返回带 `parse_error` 的空结构。文本检索仍可用，符号索引按"解析失败"处理，不生成猜测结果。
- **验证**：新增 `test_deeply_nested_java_is_reported_as_parse_error`，确认返回解析错误且 `core.index()` 正常完成。

### R5 Vue 插值掩码最坏 O(n²)（P3，已修复）

- **位置**：`ckb/lang_vue.py:71-106`。
- **原因**：未闭合的 `{{` 不推进扫描位置，导致每个字节都重新向后查找 `}}`；未终止的标签也会被 `_tag_end` 反复扫描同一后缀。
- **修复**：未找到配对分隔符时 `i += 2` 后继续；`_tag_end` 未找到 `>` 时返回 `None`，调用方直接将扫描位置移到文件末尾。
- **验证**：新增 `test_unterminated_delimiters_scan_linearly`，对 10000 个连续未闭合 `{{` 与未终止标签检查长度保持和耗时上限。

### R6 `graph_counts()` 未知语言键错误（P3，已修复）

- **位置**：`ckb/storage.py:437` 附近。
- **原因**：`languages[row["language"]]` 直接下标；当前 schema 已放宽为非 python 非空字符串，遗留或手工修改的行会触发 `KeyError` 并冒泡到 `core.index()`。
- **修复**：引入 `bucket_for()` 用 `setdefault` 为未知语言创建默认计数；汇总时纳入所有非 python 语言。
- **验证**：新增 `test_graph_counts_tolerates_unknown_language_rows`，直接插入 `cobol` 语言行后确认统计正常。

### R7 写事务持锁范围（P3，保留）

- **位置**：`ckb/indexer.py:43`。
- **说明**：写事务覆盖文件发现、读取与解析，大仓库会长时间持有写锁。这是为保证并发刷新不会发布过期发现列表而做的有意权衡，属于性能取舍而非正确性缺陷。本次未改动，以避免引入快照不一致风险。若后续需要优化，可采用"事务外预解析 + 事务内复核发现列表与摘要 + 变化时有限重试"的两阶段方案，并补充并发回归测试。

## 三、本次修改文件

| 文件 | 改动 |
| --- | --- |
| `ckb/core.py` | `init()` 预建索引库；导入 `IndexStore` 并别名 `project_init` |
| `ckb/storage.py` | bootstrap 拆分为 `_bootstrap()` 并有界重试；`graph_counts()` 容错未知语言 |
| `ckb/sources.py` | 增加 `_utf8_encodable()` 并过滤代理码点路径 |
| `ckb/language_structure.py` | 统一捕获语法提取阶段的 `RecursionError` |
| `ckb/lang_vue.py` | 插值与标签扫描线性化，`_tag_end` 返回 `None` 表示未终止 |
| `tests/test_core.py` | 新增非 UTF-8 文件名、未知语言统计两项回归测试 |
| `tests/test_multilang.py` | 新增深层嵌套 Java 回归测试 |
| `tests/test_vue.py` | 新增畸形分隔符扫描回归测试 |
| `CODE_REVIEW.md` | 本文档 |

## 四、验证记录

1. `./.venv/Scripts/python.exe -m unittest discover -s tests` → **Ran 79 tests, OK**。
2. `./.venv/Scripts/python.exe -m ckb check` → `Knowledge cards and configuration are valid.`
3. `./.venv/Scripts/python.exe -m ckb index` → `scanned: 105, changed: 8, removed: 0, entries: 314, warnings: []`，各语言图统计正常。
4. 各缺陷的最小复现输入均已转化为自动化回归测试，修复前失败、修复后通过。

## 五、未采纳的初判

- “MCP `task_context` 预算无上限”：核对 `ckb/mcp_server.py:28` 已有 `500 <= budget <= 16000` 校验，不成立。
- “CLI `--body-file` 缺失产生裸栈”：`cli.main()` 的统一异常捕获覆盖 `OSError`，不成立。
- “路径穿越/命令注入”：路径校验、符号链接检查、参数化 SQL 与参数列表启动子进程均已到位，未发现真实问题。

## 六、后续建议

1. 将并发首次索引测试纳入 CI 的必跑项，并在跨进程模式下补测一次。
2. 对 `init` 后的数据库文件权限做一次显式校验，避免在只读目录下给出含糊错误。
3. 若后续引入新的外国语言，需同步更新 `STRUCTURE_LANGUAGES`、schema 迁移版本与 `graph_counts()` 统计口径。

## 七、二次复查补充（16:50）

在 `CODE_REVIEW_ROUND2.md` 提出的复核意见中，确认两项残留缺陷并已修复：

- **N1（P2）Vue 掩码仍有二次增长**：`lang_vue.py:71-106` 对无 `}}` 的输入，每个 `{{` 都重新 `find` 剩余后缀。复现：20,000 字节 0.032 s、80,000 字节 0.491 s、200,000 字节 3.008 s。修复：新增 `closing_exhausted` 标志，首次 `find` 返回 -1 后跳过后续所有闭合分隔符查找；回归测试改为 10 倍规模断言。修复后同规模耗时分别为 0.002 s / 0.007 s / 0.017 s。
- **N2（P2）知识卡文件名漏过滤**：`sources.py` 的知识卡循环未调用 `_utf8_encodable`，畸形卡片名会使索引事务回滚，而 `ckb check` 仍为绿。修复：`source_files(root, config, warnings)` 接收告警列表，跳过不可编码卡片并记录转义后的告警；`project.validate()` 同步将该文件名列为错误。修复后 `index` 正常完成并给出告警、`validate` 返回错误、`check` 与 `index` 结论一致。

- **P3 并发初始化体验**：`project.init()` 的 `open("x")` 在并发下可能裸抛 `FileExistsError`；现捕获该异常并保留先到者写入的文件，同时新增 `test_concurrent_init_is_idempotent`。

独立复查代理另提出 5 项 P3，均已验证并修复：

1. `storage.py` 建库重试原本最坏约 240 s；现设 5 s 总期限与 5 s 单次连接等待，成功后恢复 30 s 的常规 busy timeout。空库持锁场景实测 5.06 s 内失败，不再长时间挂起。
2. `storage.py` 仅按外键图版本判断迁移；现增加通用 `schema_version` 元数据，未来 schema 变更可显式触发迁移并重建指纹。当前库写入 `schema_version=1`、`foreign_schema_version=2`。
3. `project.parse_card()` 要求结束分隔符严格等于 `---`；现按去空白后比较，带缩进的合法 Markdown 分隔符可解析。
4. `language_structure.py` 的 `RecursionError` 原本统一记为 `parse failed`；现区分源码解析与工具提取，提取阶段使用 `extractor recursion limit` 前缀，避免把工具缺陷误报为源码语法错误。
5. `lang_vue.py` 未终止标签分支未同步 `reliable=False`；现与未闭合插值保持一致，避免把未掩码内容当作可靠模板证据。

新增 3 项回归测试（缩进分隔符、提取器递归标签、未终止标签可靠性），当时测试总数增至 76 项。涉及文件：`ckb/lang_vue.py`、`ckb/sources.py`、`ckb/indexer.py`、`ckb/storage.py`、`ckb/language_structure.py`、`ckb/project.py`、`tests/test_vue.py`、`tests/test_core.py`、`tests/test_multilang.py`。

## 八、第三次复查（17:19）

- **范围**：17:14–17:17 新增的 `ckb/lang_vue.py`、`tests/test_vue.py`、知识卡 `byte-scanners-must-stay-linear-on-malformed-delimiter-input.md` 与 `CODE_REVIEW_ROUND3.md`。其余源码与测试未变化。
- **N3 复核**：第三轮报告指出的“`}}` 存在但被 `</template>` 阻挡”二次方路径，现已通过预计算所有闭合分隔符与模板结束位置、按 opener 用 `bisect_left` 查询来关闭。独立差分验证：本地重建修复前实现，与当前实现在 4000 组随机 token 组合上逐字节一致（`(masked, reliable)` 零差异）。
- **性能复核**：N3 输入 20/80/200 KB 由第三轮报告的 0.058/0.814/4.971 s 降为 0.004/0.016/0.042 s；N1 输入为 0.003/0.014/0.034 s，均呈线性。
- **验证**：全量测试 **Ran 79 tests, OK**；`ckb check` 通过；`ckb index` 扫描 109 个文件、无告警；新增知识卡通过 `validate`，规则内容与实际实现一致。
- **结论**：最新改动未引入新问题，第三轮列出的遗留观察（短搜索词、`--include-drafts` 命名、macOS 大小写、跨进程测试基建）本轮未改动，均不构成阻断缺陷。
