本文件记录当前大任务计划和轻量子任务板。

- 当前阶段事实请查看：`active/Context.md`
- 当前正在执行的小任务请查看：`active/Current_Task.md`
- 本文件只维护当前大任务拆分、子任务状态和下一步，不记录长过程、命令输出或详细推理

---

## 大任务状态

Active

---

## 大任务名称

Scheduled Writer 控制面可靠性增强

---

## 大任务目标

1. 分阶段完成 release exception-atomic、durable finalize 和 finalize-handoff

---

## 成功标准

1. Phase A、Gate B0、Phase B/C、Gate C 和至少五轮连续 dogfood 通过，最终发布门禁后方可发行

---

## 规划依据

列出当前大任务必须对齐的 reference 设计、路线或差距文档；只放路径和一句话用途，不复制详细规划。

- [reference/update-plan/ACF_Scheduled_Writer_Reliability_Final_Plan.md](../reference/update-plan/ACF_Scheduled_Writer_Reliability_Final_Plan.md)：Implementation baseline for Phase A and Gate B0。

---

## 当前焦点

T001

---

## 子任务

| ID | 状态 | 子任务 | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|
| T001 | Active | Phase A release exception-atomic hardening | 无。 | Release write-set source map, atomic plan/executor, and fault-injection tests | WS025 product candidate 30a6031 durable full gate PASS; source fb29a59 remains ReadyToMerge and clean under `acf worktree verify`. Fresh merge-plan against primary 92899a2 remains `conflict_resolution_required` only on the known Workstreams.md governance conflict. The six product/test blobs at fb29a59 are byte-identical to 30a6031, so lifecycle-only commits did not invalidate the full-suite candidate. Exact-source merge authorization fingerprint 82278490... remains `approval_required` at ledger rev65 after three supported approval attempts in this wake were blocked before execution; final resolver stayed unchanged. Two fresh-context read-only Gate B0 reviews returned NEEDS_FIX: the public JSON/exit/wrapper contract still needs a checked-in machine-validatable schema, closed cross-field invariants, a complete error→exit mapping, and wrapper rules that parse structured JSON even on nonzero exits and never treat `released_to_reconciling` as normal handoff; the counterexample contract still needs cross-feature invariants for scope uniqueness/concurrent candidates, abort-vs-recover response loss, stale resolution/effect authority, classify-all-targets-before-write, hidden-writing helper freeze, index-repair/GC replay, historical-operation vs current-guard separation, and already-running legacy writers during migration. | On the next wake, fresh-check Primary/WS025 HEAD, merge fingerprint/ledger and agents/claims, then retry only the supported exact-source merge approval. Once authorized, continue the same ACF-managed integration contract, preserve Primary authority metadata, validate the six-file product/test delta against 30a6031, resume the merge operation, then close WS025/WS026. After Phase A closeout, create Gate B0 and freeze the accumulated reviewed contracts, including the public JSON/exit/wrapper schema rules and cross-feature counterexample matrix before Phase B. Do not rerun the Phase A full suite unless product content changes. |

---

## 任务阶段

| ID | 状态 | 父任务 | 名称 | 归属 Workstream | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|---|---|
| 暂无 |  |  |  |  |  |  |  |  |

---

## 使用规则

1. 本文件保持轻量，只放任务板和必要摘要。
2. 子任务完成证据优先引用 worklog、测试结果或输出文件路径。
3. 当前大任务依赖 reference 规划时，必须在 `## 规划依据` 列出路径和一句话用途。
4. 已失效的大任务计划应归档到 `archive/plans/`。
5. 不要把历史过程、完整日志或详细推理写入本文件。
