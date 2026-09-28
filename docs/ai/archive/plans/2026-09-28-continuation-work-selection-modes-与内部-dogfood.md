本文件记录当前大任务计划和轻量子任务板。

- 当前阶段事实请查看：`active/Context.md`
- 当前正在执行的小任务请查看：`active/Current_Task.md`
- 本文件只维护当前大任务拆分、子任务状态和下一步，不记录长过程、命令输出或详细推理

---

## 大任务状态

Done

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

- [reference/Continuation_Work_Selection_Dogfood_Plan.md](../../reference/Continuation_Work_Selection_Dogfood_Plan.md)：定义两种 work-selection 模式、内部 dogfood、自举、门禁和发布边界。

---

## 当前焦点

无。

---

## 子任务

| ID | 状态 | 子任务 | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|
| T001 | Done | 治理、隔离工作树与 continuation 初始化 | 无。 | WS023 规划、固定 worktree/branch、隔离 ACF_HOME、continuation task 与 Scheduled Task bootstrap。 | G0 complete: WS023 governance plan, isolated worktree, fixed branch, experimental ACF_HOME, healthy continuation task and stable Scheduled Task bootstrap contract are in place; global v0.0.3.101 and release state unchanged. | 无。 |
| T002 | Done | 实现 work-selection 配置与机器合同 | T001 | mission_wide 兼容路径、authority_cursor_locked 配置、CLI/JSON policy/rendered prompt 与定点测试。 | T002.1 配置链与 4 项定点回归通过；T002.2 双模式 execution policy、authority_cursor、rendered prompt 与 3 项定点回归通过；合计 7 项聚焦回归及 git diff --check 通过。 | 无。 |
| T003 | Done | 产品级回归、兼容与文档同步 | T002 | CLI surface、默认兼容、active lease/invalid mode/authority refresh 回归和同步文档。 | T003/T003.1 G2 product regression, CLI surface snapshot, documentation synchronization, template/strict checks, focused continuation tests, full unittest, and py_compile all passed. WS023 remains internal dogfood in mission_wide; T004 remains Pending and no release/version state changed. | 无。 |
| T004 | Done | 切换 WS023 自身到 authority_cursor_locked | T003 | 同一 continuation task 的 configure 回执、locked prompt 证据和首次真实 activation。 | G3 locked activation verified on WS023: configure succeeded, generation 8 claim succeeded, and post-claim prompt reports authority_cursor_locked policy. | 无。 |
| T005 | Done | 多轮 Scheduled Task dogfood 与稳定化 | T004 | 覆盖正常推进、失败诊断、直接依赖、authority refresh、阻塞 handoff 的真实证据和修复。 | G4 六类已闭合：Rounds 1-3 覆盖 cursor 内推进、失败诊断、直接依赖、authority refresh 与 no-action handoff；ACF generations 1-5 的 challenge/reconcile/recover 覆盖恢复链；真实 Scheduled Task 重复 wake 多次在 DevSpace 层观察到 live owner 并安全退出，没有启动重复 writer 或修改 checkout。外层互斥在 ACF coordination 前阻止重复执行，符合真实端到端运行栈。 | 无。 |
| T006 | Done | 独立验收与发布就绪裁决 | T005 | 全量门禁、双模式对照、dogfood 结论和 release_ready_for_user_decision 或 dogfood_not_mature。 | T006 final acceptance passed: strict/template/minimal smoke/upgrade matrix/mode-matrix/full unittest/package build all have persisted exit-0 evidence; documentation consistency and CR-at-EOL-aware diff checks passed; no open P0/P1 acceptance defects; verdict release_ready_for_user_decision; no version/tag/PyPI/global-install action performed. | 无。 |

---

## 任务阶段

| ID | 状态 | 父任务 | 名称 | 归属 Workstream | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|---|---|
| T001.1 | Done | T001 | G0 固定身份、隔离运行态与调度 bootstrap | WS023 | 无。 | 可验证 worktree、ACF_HOME、continuation task 和静态 Scheduled Task wrapper。 | WS023 fixed worktree/branch verified clean; detailed dogfood plan committed at c9ebd59; isolated ACF_HOME continuation initialized and doctor reports can_claim=true with no blockers. | Proceed to T002.1 stable work-selection configuration and backward-compatible CLI implementation. |
| T002.1 | Done | T002 | G1 稳定配置、兼容读取与 CLI | WS023 | T001 | control 配置、init/configure/list/doctor 兼容链和错误合同。 | work_selection_mode 已持久化并覆盖 init/configure/list/doctor；旧 task 默认 mission_wide，无效值 fail-closed，active lease 配置拒绝；4 项 host 定点回归与 git diff --check 通过。 | 无。 |
| T002.2 | Done | T002 | G1 execution policy、authority cursor 与 Prompt | WS023 | T002.1 | 两种机器 policy、authority_cursor 摘要和不过度僵化的 rendered prompt。 | mission_wide 保留原 work-selection 文案与跨 mission 搜索合同；locked policy 限定为 current_cursor_and_direct_dependencies 且保留 cursor 内诊断/依赖修复/测试/有限重构自由；authority refresh directive 回归通过；3 项 T002.2 聚焦回归与 git diff --check 通过。 | 无。 |
| T003.1 | Done | T003 | G2 回归矩阵、CLI 快照与文档同步 | WS023 | T002 | 默认兼容、locked 语义、安全拒绝、模板和文档门禁。 | G2 product regression closed: continuation CLI focused suite 142 tests OK; CLI surface plus automation contracts 5 tests OK; full unittest 765 tests OK with 3 expected skips; template and strict checks passed; py_compile passed; README, Automation, Continuation Control Design, both System Manuals, and CLI snapshot synchronized. WS023 remains mission_wide; no locked activation or release/version change. | Use the formal continuation configure command only when T004.1 is authorized. |
| T004.1 | Done | T004 | G3 项目内 configure 与首次 locked activation | WS023 | T003 | 真实 mode 切换回执、locked prompt 和首次 checkpoint/handoff。 | G3 locked activation verified on WS023 generation 8. | 无。 |
| T005.1 | Done | T005 | G4 多轮真实 scheduler dogfood | WS023 | T004 | 六类真实行为证据、问题修复和低噪声 dogfood 记录。 | Round 1: generation 8 consumed locked prompt; T004 -> T005 authority refresh succeeded; protected Workstreams write-intent conflict failed closed; direct dependency fix and focused Current_Task propagation test passed. Round 2: generation 9 under `authority_cursor_locked` completed 440 focused tests. Round 3: generation 10 recorded a genuine no-action checkpoint/handoff without busywork. ACF generations 1-5 exercised challenge/reconcile/recover. Independent duplicate Scheduled Task wakes repeatedly observed a live DevSpace writer claim and exited without a second writer or checkout mutation, closing the remaining end-to-end active-owner case. | 无。 |
| T006.1 | Done | T006 | G5/G6 全量验收与发布就绪裁决 | WS023 | T005 | 全量门禁、双模式对照和不代替用户发布决策的终态报告。 | strict/template/minimal smoke/upgrade matrix/mode-matrix/full unittest/package build 均有 exit-0 持久化证据；文档一致性与 CR-at-EOL-aware diff check 通过；generation 15 stale owner 经 challenge timeout、reconcile 与 generation 16 recovery 正式接管；未发现开放 P0/P1，裁决为 `release_ready_for_user_decision`。 | 等待用户决定是否合并并进入正式发布；未经用户批准不 bump、不 tag、不发布 PyPI、不更新全局安装。 |

---

## 使用规则

1. 本文件保持轻量，只放任务板和必要摘要。
2. 子任务完成证据优先引用 worklog、测试结果或输出文件路径。
3. 当前大任务依赖 reference 规划时，必须在 `## 规划依据` 列出路径和一句话用途。
4. 已失效的大任务计划应归档到 `archive/plans/`。
5. 不要把历史过程、完整日志或详细推理写入本文件。

---

<!-- ACF:ARCHIVE:RECORD:START -->
- archived_at: 2026-09-28
- item_type: Plan
- item_id: Continuation work-selection modes 与内部 dogfood
- source_path: active/Task_Plan.md
- archive_path: `archive/plans/2026-09-28-continuation-work-selection-modes-与内部-dogfood.md`
- status: Archived
- archive_reason: WS023 completed, merged and verified
<!-- ACF:ARCHIVE:RECORD:END -->
