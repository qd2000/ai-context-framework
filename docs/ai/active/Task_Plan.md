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
| T001 | Active | Phase A release exception-atomic hardening | 无。 | Release write-set source map, atomic plan/executor, and fault-injection tests | Primary fc5dc97 与 WS025 fb29a59 fresh 核验通过；六个 Phase A product/test 路径仍与 30a6031 Git-identical。closeout gate fingerprint 82278490... 仍处于 approval_required / ledger rev65，本轮三次正规记录尝试均在执行前被外层执行层阻断，fresh resolver 与 ledger SHA256 902CE1FE... 证明无状态变化。fresh-context read-only closeout audit 独立确认 ACF 在 integration operation 创建前强制该 gate，merge_allowed 不替代 gate；当前没有合规的 in-project 旁路。origin/master fresh fetch 后本地 master ahead 15 / behind 0；push 尝试同样在执行前被阻断。Gate B0 pre-freeze synthesis 状态不变。 | 下轮先 fresh 核验 Primary/WS025 HEAD、fingerprint、ledger hash 与 agents/claims；仅在执行层允许时重试正规 closeout gate 记录。gate 未通过前不得创建 integration operation。通过后立即走唯一 ACF-managed merge，保留 Primary authority metadata、验证六文件 delta、close WS025/WS026；随后创建 WS-B0 并把现有 pre-freeze synthesis 转为正式 ADR + JSON Schema + protocol/state-machine + test-contract，再独立验收。 |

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
