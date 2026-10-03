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

T002

---

## 子任务

| ID | 状态 | 子任务 | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|
| T001 | Done | Phase A release exception-atomic hardening | 无。 | Release write-set source map, atomic plan/executor, and fault-injection tests | Phase A merged as 06f44ac; WS025 archived and source worktree closed; WS026 equivalent fixture preserved in master, curated-handoff retired with branch preserved, marked Done and archived. | Completed; proceed to T002 Gate B0 contract freeze. |
| T002 | Active | Gate B0 finalize transaction contract freeze | T001 Done | ADR, JSON Schema catalog, protocol state machine, migration/legacy/durability contracts, deterministic Test Contract, and independent Gate B0 review | WS027 latest committed HEAD 81999cdd50acdde7cf02e3492b9a8bbafd0460c0. Fresh whole-Gate read-only Reviewer agt_4bc7da6a / exec_33c83815cb7a4013a060516a83c81fd1 returned GATE_B0_NEEDS_FIX with four P1 contract blockers: control-v2 configuration preservation/mapping, complete handoff checkpoint payload, abort-vs-abandon publication/recovery contract, and legacy continuation init --force fencing. Prior schema-instance, closure, migration, public regression evidence remains useful but does not override these semantic gaps. | Reuse WS027 only. A live existing WS027 Writer claim is currently active; do not start a conflicting Writer. When it releases, fresh-verify HEAD/WIP, integrate the four P1 fixes into the same WS027 authority scope with deterministic counterexamples/regressions, rerun schema/closure/migration/public checks and explicit files guard, then obtain a new fresh_context read_only whole-Gate review on the exact final commit. Do not start Phase B/C before GATE_B0_PASS. |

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
