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
| T001 | Active | Phase A release exception-atomic hardening | 无。 | Release write-set source map, atomic plan/executor, and fault-injection tests | Phase A 已经由 operation ws025-phase-a-merge-20261003 合入 master（06f44ac）；定向 unittest 的持久化回执 op_0b286005ece9414c9a47c556d3b890d2 为 exit 0，六个 product/test 文件与合并候选一致。根据用户本次解阻指令，经正规 exact-state approval 后 WS025 已标记 Done；strict 检查 errors=[]，原 WS025/WS026 写域冲突已解除。WS025 当前 Done 状态的 archive approval 已记录为 caa-4d4113140bc44a1bac79（ledger rev69）；仅剩终态文档未归档的保留警告。 | 从 Primary fresh 核验 WS025 的 archive/close resolver 与对应 fingerprint，消费已有匹配 approval 完成 WS025 source 清理及归档；不得继续重试已经完成的 merge/done。WS026 的 fixture blob 已包含于 master，核验并走 curated closeout，不重复合并；更新计划后进入 Gate B0 合同冻结及独立验收。当前没有需要重跑 Phase A full suite 的产品变更。 |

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
