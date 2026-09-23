本文件记录当前大任务计划和轻量子任务板。

- 当前阶段事实请查看：`active/Context.md`
- 当前正在执行的小任务请查看：`active/Current_Task.md`
- 本文件只维护当前大任务拆分、子任务状态和下一步，不记录长过程、命令输出或详细推理

---

## 大任务状态

Active

---

## 大任务名称

Continuation work-selection modes 与内部 dogfood

---

## 大任务目标

1. 实现默认兼容的 mission_wide 与可选 authority_cursor_locked。
2. 锁定当前 authority 目标线而不限制 Agent 在游标内的诊断、实现、测试和变通能力。
3. 只在 ACF 独立工作树和隔离 ACF_HOME 中持续 dogfood，成熟前不发布、不更新全局安装。

---

## 成功标准

1. 旧 task 默认 mission_wide 且现有行为零回归。
2. locked 模式的 CLI、JSON policy、Prompt 和 authority refresh 语义一致且不过度僵化。
3. WS023 经多轮 Scheduled Task dogfood 覆盖正常推进、失败诊断、直接依赖、authority refresh 和真实阻塞 handoff。
4. 完整门禁全绿并形成 release_ready_for_user_decision 或 dogfood_not_mature 的真实裁决。

---

## 规划依据

列出当前大任务必须对齐的 reference 设计、路线或差距文档；只放路径和一句话用途，不复制详细规划。

- [reference/Continuation_Work_Selection_Dogfood_Plan.md](../reference/Continuation_Work_Selection_Dogfood_Plan.md)：定义两种 work-selection 模式、内部 dogfood、自举、门禁和发布边界。

---

## 当前焦点

T002

---

## 子任务

| ID | 状态 | 子任务 | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|
| T001 | Done | 治理、隔离工作树与 continuation 初始化 | 无。 | WS023 规划、固定 worktree/branch、隔离 ACF_HOME、continuation task 与 Scheduled Task bootstrap。 | G0 complete: WS023 governance plan, isolated worktree, fixed branch, experimental ACF_HOME, healthy continuation task and stable Scheduled Task bootstrap contract are in place; global v0.0.3.101 and release state unchanged. | 无。 |
| T002 | Active | 实现 work-selection 配置与机器合同 | T001 | mission_wide 兼容路径、authority_cursor_locked 配置、CLI/JSON policy/rendered prompt 与定点测试。 | 无。 | 实现可选 control 配置并保持旧 task 默认 mission_wide。 |
| T003 | Pending | 产品级回归、兼容与文档同步 | T002 | CLI surface、默认兼容、active lease/invalid mode/authority refresh 回归和同步文档。 | 无。 | 完成相关测试、模板与维护文档，达到 self-dogfood 激活门槛。 |
| T004 | Pending | 切换 WS023 自身到 authority_cursor_locked | T003 | 同一 continuation task 的 configure 回执、locked prompt 证据和首次真实 activation。 | 无。 | 仅在实现和定点门禁通过后，用项目内新 CLI 激活 locked 模式。 |
| T005 | Pending | 多轮 Scheduled Task dogfood 与稳定化 | T004 | 覆盖正常推进、失败诊断、直接依赖、authority refresh、阻塞 handoff 的真实证据和修复。 | 无。 | 持续消费本地 authority 和 generated prompt，修复 dogfood 暴露的问题。 |
| T006 | Pending | 独立验收与发布就绪裁决 | T005 | 全量门禁、双模式对照、dogfood 结论和 release_ready_for_user_decision 或 dogfood_not_mature。 | 无。 | 只形成发布就绪判断；未经用户批准不 bump、不 tag、不发布、不更新全局安装。 |

---

## 任务阶段

| ID | 状态 | 父任务 | 名称 | 归属 Workstream | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|---|---|
| T001.1 | Done | T001 | G0 固定身份、隔离运行态与调度 bootstrap | WS023 | 无。 | 可验证 worktree、ACF_HOME、continuation task 和静态 Scheduled Task wrapper。 | WS023 fixed worktree/branch verified clean; detailed dogfood plan committed at c9ebd59; isolated ACF_HOME continuation initialized and doctor reports can_claim=true with no blockers. | Proceed to T002.1 stable work-selection configuration and backward-compatible CLI implementation. |
| T002.1 | Active | T002 | G1 稳定配置、兼容读取与 CLI | WS023 | T001 | control 配置、init/configure/list/doctor 兼容链和错误合同。 | 无。 | Implement backward-compatible work_selection_mode storage, validation, init/configure exposure, and inventory/doctor reporting; do not alter mission-wide behavior. |
| T002.2 | Pending | T002 | G1 execution policy、authority cursor 与 Prompt | WS023 | T002.1 | 两种机器 policy、authority_cursor 摘要和不过度僵化的 rendered prompt。 | 无。 | 实现 cursor 内自由与跨 cursor authority refresh 的一致语义。 |
| T003.1 | Pending | T003 | G2 回归矩阵、CLI 快照与文档同步 | WS023 | T002 | 默认兼容、locked 语义、安全拒绝、模板和文档门禁。 | 无。 | 达到仅在 ACF 内部激活 self-dogfood 的门槛。 |
| T004.1 | Pending | T004 | G3 项目内 configure 与首次 locked activation | WS023 | T003 | 真实 mode 切换回执、locked prompt 和首次 checkpoint/handoff。 | 无。 | 禁止直接编辑 control.json 或在 wrapper 中模拟 locked。 |
| T005.1 | Pending | T005 | G4 多轮真实 scheduler dogfood | WS023 | T004 | 五类真实行为证据、问题修复和低噪声 dogfood 记录。 | 无。 | 让 Scheduled Task 持续消费本地 authority，不在 wrapper 固化动态状态。 |
| T006.1 | Pending | T006 | G5/G6 全量验收与发布就绪裁决 | WS023 | T005 | 全量门禁、双模式对照和不代替用户发布决策的终态报告。 | 无。 | 证据不足则继续 dogfood；证据充分则等待用户批准发布。 |

---

## 使用规则

1. 本文件保持轻量，只放任务板和必要摘要。
2. 子任务完成证据优先引用 worklog、测试结果或输出文件路径。
3. 当前大任务依赖 reference 规划时，必须在 `## 规划依据` 列出路径和一句话用途。
4. 已失效的大任务计划应归档到 `archive/plans/`。
5. 不要把历史过程、完整日志或详细推理写入本文件。
