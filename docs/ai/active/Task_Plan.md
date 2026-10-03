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
| T001 | Active | Phase A release exception-atomic hardening | 无。 | Release write-set source map, atomic plan/executor, and fault-injection tests | Fresh recovery at Primary `962b090` confirms WS025 source `fb29a59` is still `ReadyToMerge` and clean under `acf worktree verify`; merge-plan remains `conflict_resolution_required` only on the known `Workstreams.md` governance conflict. The six validated Phase A product/test paths are Git-identical between `30a6031` and `fb29a59`, so the existing durable full-gate PASS remains applicable and the full suite was not rerun. Exact-source merge authorization fingerprint `82278490...` remains `approval_required` at ledger rev65: two supported approval attempts in this wake were blocked before execution by the outer safety layer, and fresh resolver checks showed no authorization side effect. Two fresh-context read-only synthesis/freeze-readiness reviewers reconstructed prior checkpoint evidence and confirmed all 17 Gate B0 themes now have topic-level independent review coverage but every theme remains `NEEDS_FIX`; no Gate B0 item has accepted freeze closure. The durable pre-freeze consolidation is `reference/update-plan/ACF_Gate_B0_PreFreeze_Review_Synthesis.md`, including the cross-contract Effect Gate `reconciling` vs `waiting_external` inconsistency and deterministic Δ1–Δ13 counterexamples. | On the next wake, fresh-check Primary/WS025 HEAD, merge fingerprint/ledger and agents/claims, then retry only the supported exact-source merge approval. Once authorized, continue the same ACF-managed integration contract, preserve Primary authority metadata, validate the six-file product/test delta against `30a6031`, resume the merge operation, then close WS025/WS026. Only after Phase A closeout, create WS-B0 and convert the pre-freeze synthesis into formal ADR + JSON Schema + protocol/state-machine + test-contract deliverables followed by fresh-context independent review. Do not repeat broad Gate B0 discovery, do not start Phase B/C code before Gate B0 passes, and do not rerun the Phase A full suite unless product content changes. |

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
