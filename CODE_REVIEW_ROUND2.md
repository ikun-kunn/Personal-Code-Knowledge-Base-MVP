# ckb 代码审查报告 · 第二轮（复核）

- 日期：2026-11-27（本地）
- 范围：`ckb/` 包全部 20 个源码文件 + `tests/` 6 个测试文件，逐行通读
- 基线：第一轮 `CODE_REVIEW.md`（R1–R7）；本轮为复核 + 新问题排查
- 依据：`.ckb/knowledge/` 6 张 active 规则卡（style、本地知识架构、Python 静态导入图、多语言结构、Vue SFC 结构、静态影响分析）
- 约束：本轮仅审查，未修改任何源码、测试或知识卡

## 1. 总体结论

**整体质量良好，无 Critical 问题。** 第一轮修复复核结果：R1/R2/R4/R6 完全在位且有测试覆盖；**R3 与 R5 各残留一处同类缺口**（均已最小复现，见 N1/N2）；R7 为文档化权衡，予以保留。建议优先修复两个 P2 残留，均为小改动。

## 2. 验证结果（实际执行）

| 项目 | 结果 |
|---|---|
| `python -m unittest discover -s tests -v` | **71/71 通过**（50.3s，Python 3.14.7，UTF-8 mode） |
| `ckb check` | valid，无错误 |
| `ckb index` | scanned 106 / changed 0 / entries 316，warnings 为空 |

## 3. 第一轮修复复核

| 编号 | 状态 | 说明 |
|---|---|---|
| R1 外部 schema 迁移 | ✅ 在位 | v2 迁移保留文本/Python 数据，有测试覆盖 |
| R2 并发初始化 | ✅ 在位 | `storage._bootstrap` 有界退避重试 ×8 + `core.init` 预建库 |
| R3 非 UTF-8 文件名 | ⚠️ 部分 | 源文件循环已过滤（`sources.py:66`）；**知识卡循环漏过滤 → N2** |
| R4 深递归防护 | ✅ 在位 | `language_structure` 统一捕获 RecursionError |
| R5 Vue 掩码 O(n²) | ⚠️ 部分 | 字节级重扫已消除；**无 `}}` 时按分隔符仍为二次方 → N1** |
| R6 graph_counts 缺桶 | ✅ 在位 | `bucket_for` 使用 setdefault |
| R7 写事务锁范围 | ➖ 保留 | 文档化权衡，不算缺陷；注意 N1 会放大持锁时长 |

## 4. 新发现

### N1【P2 · 中等】Vue 插值掩码：无闭合分隔符时仍为 O(n²)（R5 残留）

位置：`ckb/lang_vue.py:82, 90-96`（`_mask_interpolations`）

文件中不存在 `}}` 时，每个 `{{` 都触发 `source.find(b"}}", i+2)` 重扫整个剩余后缀。第 93-94 行注释声称避免了 O(n²)，但只避免了“逐字节重扫”：n/2 个 opening 分隔符各扫 O(n) 后缀，总量仍是二次方。

实测（无闭合分隔符的纯 `{{` 序列，均在 `max_file_bytes=262144` 限制内）：

| 输入规模 | 耗时 |
|---|---|
| 20 KB（n=10000） | 0.033 s |
| 80 KB（n=40000） | 0.463 s（规模 ×4 → 耗时 ×14） |
| 200 KB（n=100000） | 2.889 s（规模 ×10 → 耗时 ×88） |

按 256KB 上限外推约 5 s/文件；叠加 R7（写事务覆盖发现+解析），一批此类畸形 `.vue` 会把全局写锁拉长到分钟级，阻塞所有 CLI/MCP 读写。

现有回归测试 `tests/test_vue.py:262-269` 只断言 20KB < 2.0s（实测 0.033s，余量约 60 倍），无法捕捉二次增长。

修复建议：`find` 一旦返回 -1，后续更短的后缀不可能再含 `}}`，设标志跳过所有后续查找（标签/注释扫描照常继续）：

```python
closing_exhausted = False
...
if source.startswith(b"{{", i):
    if closing_exhausted:
        reliable = False
        i += 2
        continue
    end = source.find(b"}}", i + 2)
    if end >= 0 and _TEMPLATE_END.search(source, i + 2, end) is None:
        ...  # 原掩码分支
    else:
        closing_exhausted = True
        reliable = False
        i += 2
```

同时建议把回归测试改为规模断言（如 time(80KB) < 6 × time(20KB)）或收紧上限（如 200KB < 0.5s），防止再次回归。

### N2【P2 · 中等】知识卡路径缺 UTF-8 可编码过滤 → 整次刷新回滚（R3 残留）

位置：`ckb/sources.py:76-79`；对照源文件循环的过滤 `sources.py:66-67`

`.ckb/knowledge/*.md` 的 glob 循环只检查 `_local` 与 `is_file`，未调用 `_utf8_encodable`。卡片文件名含代理码点时（Windows 上可创建，如 `bad_\udcff.md`），SQLite 绑定路径参数抛 `UnicodeEncodeError`，整次索引事务回滚，**正常源文件也无法入索引**。

复现（临时项目，卡片内容完全合法）：

- `core.index()` → `UnicodeEncodeError: 'utf-8' codec can't encode character '\udcff' in position 19`
- 失败后检索正常文件：0 命中（确认整体回滚）
- `core.validate()` → `[]` —— **check 绿而 index 失败**，两条命令结论不一致

触发条件罕见（需刻意构造的畸形文件名），但故障模式与 R3 相同（整库回滚、阻断刷新），修复仅一行：

```python
if (_local(root, path) and path.is_file()
        and _utf8_encodable(path.relative_to(root).as_posix())):
    files.add(path)
```

建议对被跳过的卡片同时给出 warning（而非静默丢弃），使 check/index 行为一致且可发现。

### P3 · 次要观察（不阻断）

1. **短搜索词被静默丢弃**（`ckb/retrieval.py:14-22`）：查询同时含 ≥3 字符词与 <3 字符词时，短词被直接丢弃（如 “AI 代码审查” 只生成 “代码审查” 的 trigram）；而单独查询 “AI” 会走 literal 兜底。召回行为不一致，可考虑为被丢弃的短词补 literal 匹配，或在文档中明示该限制。
2. **`--include-drafts` 同时返回 deprecated 卡片**（`ckb/cli.py:30`）：有测试断言，属有意行为，但旗标名易误导；可考虑别名 `--include-inactive`（保留旧名兼容）。
3. **并发 `core.init` 的 UX**（`ckb/core.py:32-44`）：`open("x")` 的 TOCTOU 窗口在极端并发下裸抛 `FileExistsError`，未包装为友好错误。纯体验问题。
4. **macOS 可移植性备注**（未复现，仅静态推断）：大小写不敏感卷上 PosixPath 相等性按字面比较，git 仅改大小写的重命名可能使 `indexer.py:55` 的 `resolve() != path` 误报 “symlink” 并剔除文件。Windows 实测无此问题（WindowsPath 相等性忽略大小写，已用临时 git 仓库验证）。

## 5. 亮点

- SQL 全参数化，FTS 词项双引号转义，无注入面。
- 路径穿越/符号链接防护完整（`_local`、resolve 校验）；从不执行被索引源码。
- 增量刷新事务化，有合成故障回滚测试；schema 迁移带版本门控并保留用户数据。
- 静态分析边界保守且诚实：候选/歧义标签传播不确定性、不捏造边；图遍历确定性排序。
- 预算边界严格执行且有测试；行号引用精确。
- 71 项测试覆盖并发、迁移、回滚、预算与多语言结构，测试纪律好。
- 分层与 style 卡约定一致：core 为唯一门面，domain/index/retrieval 不 import CLI/MCP、无 print。

## 6. 后续建议（按优先级）

1. 修复 N1（跳过标志 + 规模回归测试）与 N2（卡片过滤 + warning）；修复后按 AGENTS.md 跑 `ckb check` + tests + 重建索引。
2. 沿用第一轮建议：并发初始化测试从线程升级为跨进程，更贴近真实 CLI/MCP 竞争。
3. 若落实修复，可将两类故障模式沉淀为 `.ckb/knowledge/` 知识卡（文件名可编码性须覆盖所有入口；线性扫描的终止条件）。

## 7. 结论

**通过审查，可继续使用；建议在下一次交付前修复两个 P2 残留。** 未发现 Critical 或重大功能缺陷；架构保守性与测试纪律是本项目的明显优势。

## 8. 修复回填（2026-11-27 16:50 后）

N1、N2 均已由主审查流程复核确认并修复：

- N1：`lang_vue.py` 增加 `closing_exhausted` 标志；20 KB / 80 KB / 200 KB 输入耗时由 0.032 s / 0.491 s / 3.008 s 降为 0.002 s / 0.007 s / 0.017 s，回归测试改为 10 倍规模断言。
- N2：`sources.py` 的知识卡循环补齐 UTF-8 可编码过滤并通过 `warnings` 参数上报；`project.validate()` 同步报错。修复后 `index` 不再回滚，`check` 与 `index` 结论一致。

- P3（并发 init 体验）：`project.init()` 捕获 `FileExistsError`，新增 `test_concurrent_init_is_idempotent`。

- P3（独立复查）：建库重试加 5 s 总期限并新增通用 `schema_version`；`parse_card` 接受带缩进的结束分隔符；`RecursionError` 区分源码解析与工具提取；未终止 Vue 标签同步标记 `reliable=False`。最终全量测试 76 项通过。

修复后全量测试与项目自检结果以 `CODE_REVIEW.md` 第七节为准。