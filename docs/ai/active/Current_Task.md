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

治理、隔离工作树与 continuation 初始化

---

## 所属大任务

Continuation work-selection modes 与内部 dogfood

---

## 子任务 ID

T001

---

## 所属 Workstream

WS023

---

## 当前执行线

T001.1 - G0 固定身份、隔离运行态与调度 bootstrap

---

## 本次任务目标

1. 完成固定身份和实验运行态初始化，并证明全局 ACF 与发布态未变化。
2. 产出并验证输出物：WS023 规划、固定 worktree/branch、隔离 ACF_HOME、continuation task 与 Scheduled Task bootstrap。

---

## 任务背景

该任务来自 `active/Task_Plan.md` 中的子任务 T001，所属大任务为“Continuation work-selection modes 与内部 dogfood”。依赖记录：无明确依赖。

---

## 输入材料

当前任务应列出必要 active 文件和相关 reference 规划依据；不要只写 `active/Context.md`。

- `active/Task_Plan.md`。
- `active/Context.md`。
- [reference/Continuation_Work_Selection_Dogfood_Plan.md](../reference/Continuation_Work_Selection_Dogfood_Plan.md)：定义两种 work-selection 模式、内部 dogfood、自举、门禁和发布边界。

---

## 输出要求

- WS023 规划、固定 worktree/branch、隔离 ACF_HOME、continuation task 与 Scheduled Task bootstrap。

---

## 成功标准

1. 输出物已完成：WS023 规划、固定 worktree/branch、隔离 ACF_HOME、continuation task 与 Scheduled Task bootstrap。
2. 子任务 T001 的完成证据已写回任务板。
3. `acf plan status` 能显示任务板可继续推进。

---

## 失败信号

1. 依赖任务未完成或证据不足。
2. 输出物无法通过检查或人工复核验证。
3. 执行中发现用户当前需求与任务板记录冲突。

---

## 约束条件

1. 固定使用 `D:\PROJECT\Tools\ai-context-framework_worktrees\ws023-continuation-work-selection-dogfood` 和其规范分支；不得创建替代 worktree。
2. 所有实验 ACF 命令使用项目内 `uv run acf`，并固定隔离的实验 `ACF_HOME`。
3. `authority_cursor_locked` 只约束目标线；当前 cursor 内允许自主诊断、直接依赖修复、必要测试、有限重构和实现顺序调整。
4. 跨 cursor 必须先持久化 evidence-backed authority refresh；现有规则允许的计划调整不强制人工，扩大 mission、凭据、发布或不可逆动作必须等待用户。
5. 保持 `active/Task_Plan.md`、`active/Current_Task.md`、WS023 detail 和 continuation state 同步且低噪声。
6. dogfood 成熟前，全局 `acf v0.0.3.101` 保持稳定。

---

## 不允许做的事

- 不修改版本号，不创建或推送正式 release tag，不发布 PyPI，不运行 `scripts/update_acf.ps1`，不覆盖全局安装。
- 不在 FCC、codex-dispatch 或其他项目中试用未发布版本。
- 不直接编辑 continuation `control.json` / `state.json` 来伪造新模式。
- 不把 Scheduled Task wrapper 写成动态状态备忘录，也不复制 generic continuation 状态机。
- 不把 ACF 扩展为业务 workflow engine，不自动从 Markdown 猜测 Gate 或裁决业务事实。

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
