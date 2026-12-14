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

T003

---

## 子任务

| ID | 状态 | 子任务 | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|
| T001 | Done | Phase A release exception-atomic hardening | 无。 | Release write-set source map, atomic plan/executor, and fault-injection tests | Phase A merged as 06f44ac; WS025 archived and source worktree closed; WS026 equivalent fixture preserved in master, curated-handoff retired with branch preserved, marked Done and archived. | Completed; proceed to T002 Gate B0 contract freeze. |
| T002 | Done | Gate B0 finalize transaction contract freeze | T001 Done | ADR, JSON Schema catalog, protocol state machine, migration/legacy/durability contracts, deterministic Test Contract, and independent Gate B0 review | Gate B0 passed independent whole-Gate review; WS027 was integrated into master as 8c4bab99a1610f53f867bf2612b2f6f2e7a1bedc, marked Done, archived, and its source worktree was closed. | Completed; proceed to T003 Phase B durable finalize infrastructure. |
| T003 | Active | Phase B durable finalize infrastructure | T002 Done | Protocol v2、task_instance_id、可恢复迁移、事务包/guard/终态回执、直接查找与修复、recover/abort/resolve、workspace resolution 包及存储、兼容与持久性测试 | Gate B0 已冻结并集成，ADR-0008 和 [WS028](workstreams/WS028.md) 均 Active。分支/HEAD、owner/generation、分层清单、验证摘要与 next_action 由 WS028 continuation 和 context packet 维护 | 在注册 worktree 按授权游标快速恢复。保持 staged/unstaged 边界，源码清单不变则复用验证，已验收暂存字节冻结至提交或明确交接。重叠的 continuation 核心写入串行，Phase B 门禁通过前不得启动 Phase C。 |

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
6. 不在本文件固定易变的 HEAD、owner、generation、lease、WIP 哈希或单轮测试计数；这些信息由当前 Workstream context packet、ACF continuation 和 worklog 保存。
