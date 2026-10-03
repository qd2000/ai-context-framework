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
| T001 | Active | Phase A release exception-atomic hardening | 无。 | Release write-set source map, atomic plan/executor, and fault-injection tests | Phase A 已由 operation ws025-phase-a-merge-20261003 合入 master（06f44ac），六个 product/test 文件保持与已验候选一致。本轮 fresh 确认 WS025=Done；archive resolver authorized=true（ledger rev69，record caa-4d4113140bc44a1bac79），archive dry-run `blocked_by=[]`，但 3 次 apply 均在执行前被外层安全层阻断且无副作用。WS026 fixture 在 master 与 branch 的 blob 均为 `1ada4dd5f1bce9b359ad6ad449c14441cd0ea9b4`；curated-handoff plan 成功，第三次 apply 真正进入 ACF 后以 `workstream_human_approval_required` 拒绝；fresh archive resolver authorized=false、fingerprint=`e17f5c902954f69fe8d1047974a7ffa2f7ab8090f9f2c9d58e11d5c6af3c6fcd`、ledger rev69。两个 fresh-context read-only Agent 已完成 Gate B0 正式产物蓝图与 17 项 + Δ1–Δ13 验收 crosswalk，均无写入。 | 下一轮先 fresh 恢复 authority/claims。WS025 仅在外层执行允许时消费既有 archive approval 完成归档；WS026 必须先取得 exact-current-authority 的 durable archive approval，再执行 curated-handoff/retire，禁止重复 merge。二者 closeout 后 strict check 通过，再将 T001 标记 Done 并创建正式 WS-B0；按 pre-authoring handoff 落地 ADR（候选 ADR-0008）、`reference/continuation-finalize/` 下 schema catalog + 11 schemas、Protocol_State_Machine、Test_Contract，并映射 17 项与 Δ1–Δ13；Gate B0 独立 review 通过前不编码 Phase B/C。 |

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
