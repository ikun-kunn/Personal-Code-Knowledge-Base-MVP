# ckb 代码审查报告 · 第三轮（修复复核）

- 日期：2026-11-27（本地）
- 范围：16:52–16:57 修改的 9 个文件（`sources.py`、`indexer.py`、`language_structure.py`、`lang_vue.py`、`project.py`、`storage.py` + `test_core.py`、`test_multilang.py`、`test_vue.py`），并对照第二轮报告与两份报告中的修复回填记录逐项核验
- 基线：第二轮 `CODE_REVIEW_ROUND2.md`（N1/N2 + P3 观察）；第一轮 `CODE_REVIEW.md` 第七节记录了本轮被复核的 8 项修复
- 约束：本轮仅审查，未修改任何源码、测试或知识卡

## 1. 总体结论

**8 项修复全部属实且实现正确，每项都配有回归测试；76/76 测试通过。** 第二轮的两个 P2（N1/N2）已用探针确认消除。发现一个新的同族残留 **N3（P3）**：Vue 掩码在“`}}` 存在但被 `</template>` 阻挡”的输入下仍是二次方（已复现，触发条件比 N1 更苛刻）。无 P2 及以上问题，**审查通过**。

## 2. 验证结果（实际执行）

| 项目 | 结果 |
|---|---|
| `python -m unittest discover -s tests -v` | **76/76 通过**（20.3s，Python 3.14.7） |
| `ckb check` | valid，无错误 |
| `ckb index` | scanned 107 / changed 0 / entries 319，warnings 为空 |
| 探针 A/B/C/D | 见下文逐项证据 |

## 3. 修复逐项复核

| 修复 | 状态 | 证据 |
|---|---|---|
| N1 Vue 掩码 `closing_exhausted` 标志（`lang_vue.py:75,83-91`） | ✅ 有效 | 探针 A：20/80/200KB 耗时 **0.0017 / 0.0064 / 0.0167s**（修复前 0.033 / 0.463 / 2.889s），10 倍规模 ≈ 10 倍耗时，线性成立；回归测试改为 10 倍规模断言（`test_vue.py:268-282`） |
| N2 卡片文件名 UTF-8 过滤 + warning（`sources.py:81-93`） | ✅ 有效 | 探针 B：代理码点卡片 → index 正常完成并告警（转义显示 `bad_\udcff.md`），正常文件入索引；`validate` 同步报错，check/index 结论一致 |
| P3 并发 init 体验（`project.py:41-63`） | ✅ 有效 | `open("x")` 的 `FileExistsError` 被捕获、保留先到者文件；新增 `test_concurrent_init_is_idempotent` |
| 建库重试总期限（`storage.py:33-37,145-170`） | ✅ 有效 | 探针 C：空库被 `BEGIN EXCLUSIVE` 持锁时 **5.28s** 内失败（原最坏约 240s）；成功后恢复 30s 常规 busy_timeout；仅对 locked/readonly 重试，超期限即抛出 |
| 通用 `schema_version` 元数据（`storage.py:27,120-124,178-233`） | ✅ 正确 | 与 `foreign_schema_version` 双重门控；版本缺失/变化时删除 build_fingerprint 强制重建；锁后重查 `_schema_current` 避免重复迁移；文本/Python 数据保留逻辑未被破坏 |
| `parse_card` 缩进分隔符（`project.py:102,105`） | ✅ 正确 | 首尾分隔符均按 strip 比较；新增缩进分隔符测试；正文中的 thematic break 不受影响 |
| RecursionError 分阶段标签（`language_structure.py:107,118-123`） | ✅ 正确 | 解析阶段 `parse failed`、提取阶段 `extractor recursion limit`；深嵌套 Java 与合成提取器故障两个测试分别断言 |
| 未终止 Vue 标签 `reliable=False`（`lang_vue.py:111-117`） | ✅ 正确 | 与未闭合插值口径一致，畸形 HTML 不再产生“可靠模板证据”；新增专项测试 |

附加核验（探针 D）：卡片**内容**非 UTF-8 时走严格解码路径——给出含文件名的明确告警、删除陈旧卡片条目、不影响正常文件（`indexer.py:67-80`）。行为符合“绝不提供陈旧指令”的设计意图。

## 4. 新发现

### N3【P3 · 低】Vue 掩码残留二次方：`}}` 存在但每个 opener 都被 `</template>` 阻挡

位置：`ckb/lang_vue.py:89-105`

`closing_exhausted` 只覆盖“整个后缀再无 `}}`”的情形。若文件中存在 `}}`，但它位于某个 `</template>` 之后，则每个 `{{` 都会：`find` 扫到同一个远端 `}}`（O(n)）+ `_TEMPLATE_END.search` 扫同一区间（O(n)），然后走 else 分支 `i += 2`。n/2 个 opener 总量仍为 O(n²)。

实测（`b"<template>" + b"{{"*n + b"</template>" + b"}}"`）：

| 输入规模 | 耗时 |
|---|---|
| 20 KB（n=10000） | 0.058 s |
| 80 KB（n=40000） | 0.814 s（规模 ×4 → 耗时 ×14） |
| 200 KB（n=100000） | 4.971 s（规模 ×10 → 耗时 ×86） |

按 256KB 上限外推约 8 s/文件，叠加 R7 写锁会阻塞其他进程。触发需要“大量未闭合 `{{` + 仅在其后（如 script 字符串中）出现 `}}`”，比 N1 更苛刻，故定 P3；掩码结果本身正确（保持原字节、`reliable=False`），纯性能问题。

修复建议（任选其一，推荐前者以彻底关闭该族问题）：

1. **预计算分隔符位置**：扫描前一次性收集所有 `}}` 位置（`find` 循环，`pos+1` 前进以保留重叠语义）与所有 `</template>` 位置（`finditer`），每个 opener 用 `bisect` 取首个 ≥ i+2 的闭合位置并判断是否被模板结束阻挡。总复杂度 O(n log n)，对任意输入不再有二次方路径。
2. **缓存阻挡区间**：else 分支因模板结束阻挡时，记录该 `</template>` 的位置 p；后续 opener 满足 i+2 ≤ p 时直接跳过 find/search（结果已知）。单阻挡区间场景线性，改动最小。

同时建议在 `MaskingRegressionTests` 中补一个本输入类的规模断言，与现有 N1 测试并列。

## 5. 遗留观察（本轮未处理，沿袭前两轮，非回归）

1. 短搜索词（<3 字符）与长词混查时被静默丢弃（`retrieval.py:14-22`）。
2. `--include-drafts` 同时返回 deprecated，旗标名易误导（`cli.py:30`）。
3. macOS 大小写不敏感卷上 `indexer.py:55` 可能误报 symlink（未复现，仅静态推断；Windows 无此问题）。
4. 并发初始化/首次刷新测试仍为线程级；建议 CI 增加跨进程用例（第一轮建议）。

## 6. 亮点

- **修复纪律好**：8 项修复每项都有对应回归测试，N1 的测试升级为规模断言而非宽松时限，能真正防止回归。
- 建库等待从最坏 ~240s 收敛到 5s 总期限，且成功后恢复 30s 运行时 busy_timeout，区分了“初始化竞争”与“运行时写等待”两种场景。
- check/index 对畸形卡片名的结论恢复一致，告警用 `unicode_escape` 安全显示，JSON 输出不再受代理码点威胁。
- 严格卡片解码 + 陈旧条目删除，保证知识库不会提供过期指令。
- 保守语义一以贯之：未终止标签降级可靠性、递归故障区分工具与源码责任，均与知识卡的设计边界一致。

## 7. 结论

**通过（Approve）。** 第二轮全部 P2 已消除，修复质量高；唯一新发现 N3 为低优先级性能残留，触发条件苛刻，可在下一次常规维护中随 N1 族一并关闭。无阻断问题。

## 8. 修复回填（2026-11-27，N3 处理）

N3 已按第 4 节建议方案 1 修复，掩码语义经差分验证保持不变：

- **实现**（`ckb/lang_vue.py:72-135`）：`_mask_interpolations` 在首个 opener 处一次性收集全部 `}}` 位置（`find` 按 `pos+1` 前进，保留重叠语义）与全部 `</template>` 匹配起点（`finditer`），每个 opener 用 `bisect_left` 取首个 ≥ i+2 的闭合位置并判断是否被模板结束阻挡；移除 `closing_exhausted` 标志。任意输入总复杂度 O(n log n)，多阻挡区间对抗输入（方案 2 无法覆盖的场景）不再二次方。`</template>` 匹配不含 `}` 字节、不可能跨越闭合分隔符，故按起点比较与原有限区间正则搜索严格等价。
- **等价性验证**：28 个边界用例 + 4000 组随机 token 组合，新旧实现 `(masked, reliable)` 逐字节一致。
- **性能**（N3 输入，修复前 → 修复后）：20KB 0.058 → 0.004s；80KB 0.814 → 0.016s；200KB 4.971 → 0.040s（约 123×）。N1 输入保持线性（0.003 / 0.013 / 0.033s）；1.3MB 多阻挡区间对抗输入 0.17s。
- **回归测试**（`tests/test_vue.py` MaskingRegressionTests 新增 3 项）：`test_blocked_closings_scan_linearly`（10 倍规模断言，修复前失败）、`test_blocking_is_per_opener_not_global`（阻挡仅作用于单个 opener，后续独立 opener 仍正常掩码）、`test_overlapping_closers_keep_first_match_semantics`（重叠闭合符语义）。
- **知识卡**：新增 `.ckb/knowledge/byte-scanners-must-stay-linear-on-malformed-delimiter-input.md`（decision，active），沉淀"字节扫描对任意畸形输入保持线性"规则与 R5→N1→N3 事故链。
- **验证**：79/79 测试通过（22.6s，Python 3.14.7）；`ckb check` valid；`ckb index` scanned 109 / changed 3 / entries 322，warnings 为空。
- 第 5 节遗留观察本轮未改动：短词召回与 `--include-drafts` 命名属有意设计或需设计决策；macOS 大小写问题未复现且 Windows 无影响；跨进程测试为 CI 基建建议。