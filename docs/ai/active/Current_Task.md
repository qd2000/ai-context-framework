本文件记录当前正在处理的具体任务。

- 长期目标请查看：`reference/Project_Brief.md`
- 当前阶段目标请查看：`active/Context.md`
- 本文件只维护当前具体任务

如果用户在当前对话中提出了新的具体需求，并且该需求与本文件冲突，以用户当前消息为准。

---

## 当前任务状态

Active

说明：

- Active：当前任务正在进行
- Paused：当前任务暂停
- Done：当前任务已完成
- Empty：暂无需要写入文件的当前任务

---

## 任务名称

实现 work-selection 配置与机器合同

---

## 所属大任务

Continuation work-selection modes 与内部 dogfood

---

## 子任务 ID

T002

---

## 所属 Workstream

WS023

---

## 当前执行线

T002.1 - G1 稳定配置、兼容读取与 CLI

---

## 本次任务目标

1. 实现可选 control 配置并保持旧 task 默认 mission_wide。
2. 产出并验证输出物：mission_wide 兼容路径、authority_cursor_locked 配置、CLI/JSON policy/rendered prompt 与定点测试。

---

## 任务背景

该任务来自 `active/Task_Plan.md` 中的子任务 T002，所属大任务为“Continuation work-selection modes 与内部 dogfood”。依赖记录：T001

---

## 输入材料

当前任务应列出必要 active 文件和相关 reference 规划依据；不要只写 `active/Context.md`。

- `active/Task_Plan.md`。
- `active/Context.md`。
- [reference/Continuation_Work_Selection_Dogfood_Plan.md](../reference/Continuation_Work_Selection_Dogfood_Plan.md)：定义两种 work-selection 模式、内部 dogfood、自举、门禁和发布边界。
- 依赖 T001 证据：G0 complete: WS023 governance plan, isolated worktree, fixed branch, experimental ACF_HOME, healthy continuation task and stable Scheduled Task bootstrap contract are in place; global v0.0.3.101 and release state unchanged.

---

## 输出要求

- mission_wide 兼容路径、authority_cursor_locked 配置、CLI/JSON policy/rendered prompt 与定点测试。

---

## 成功标准

1. 输出物已完成：mission_wide 兼容路径、authority_cursor_locked 配置、CLI/JSON policy/rendered prompt 与定点测试。
2. 子任务 T002 的完成证据已写回任务板。
3. `acf plan status` 能显示任务板可继续推进。

---

## 失败信号

1. 依赖任务未完成或证据不足。
2. 输出物无法通过检查或人工复核验证。
3. 执行中发现用户当前需求与任务板记录冲突。

---

## 约束条件

1. 固定使用 `D:\PROJECT\Tools\ai-context-framework_worktrees\ws023-continuation-work-selection-dogfood` 和分支 `codex/ws023-continuation-work-selection-dogfood`；不得创建替代 worktree。
2. 所有实验命令使用项目内 `uv run acf`，并固定 `ACF_HOME=D:\PROJECT\Tools\ai-context-framework_worktrees\ws023-continuation-work-selection-dogfood\.omx\acf-home-ws023`。
3. `mission_wide` 必须保持默认兼容；`authority_cursor_locked` 只约束当前目标线，不限制 cursor 内的诊断、直接依赖修复、必要测试、有限重构和实现顺序调整。
4. 跨 cursor 必须先持久化 evidence-backed authority refresh；已有规则允许的 mission 内计划调整可由 Agent 自行完成，扩大 mission、凭据、发布或不可逆动作必须等待用户。
5. 首版复用 objective、stage、next_action、constraints、plan_refs 和 directives，不让 ACF 自动理解业务 Gate 或裁决事实。
6. 每项 CLI、JSON policy 和 rendered prompt 改动都必须有机器回归；保持 owner、effect、recover、workspace、fencing、checkpoint 和 release 语义不回归。
7. 当前只完成 T002.1；达到计划门槛后再进入 T002.2，不提前切换 WS023 continuation 到 locked 模式。

---

## 不允许做的事

- 不修改版本号，不创建或推送正式 release tag，不发布 PyPI，不运行 `scripts/update_acf.ps1`，不覆盖全局 `acf v0.0.3.101`。
- 不在 FCC、codex-dispatch 或其他项目中试用实验版本。
- 不直接编辑 continuation `control.json` / `state.json`，不在 Scheduled Task wrapper 中假装已经启用 locked 模式。
- 不把 `next_action` 改成做完即退出的 work quota，不把 ACF 扩展成业务 workflow engine。
- 不以大范围重构替代最小兼容实现，不新增第三方运行依赖。

---

## 需要 AI 协助判断的问题

1. 执行过程中是否发现应回写 Context、ADR、rules、Knowledge 或 archive 的内容？

---

## 完成后的回写要求

任务完成后，请整理以下内容，供人审核后写回项目系统：

1. 应写入 `active/Context.md` 的新增当前事实。
2. 应写入 `reference/Decisions_Index.md` 或 ADR 的重要决策。
3. 应写入 rules 的新增规则。
4. 应写入 `reference/Knowledge_Index.md` 或 Knowledge 条目的可复用经验。
5. 应归档到 archive 的历史内容。
