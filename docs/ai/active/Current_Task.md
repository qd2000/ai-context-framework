本文件记录当前正在处理的具体任务。

- 长期目标请查看：`reference/Project_Brief.md`
- 当前阶段目标请查看：`active/Context.md`
- 本文件只维护当前具体任务

如果用户在当前对话中提出了新的具体需求，并且该需求与本文件冲突，以用户当前消息为准。

---

## 当前任务状态

Done

---

## 任务名称

独立验收与发布就绪裁决

---

## 所属大任务

Continuation work-selection modes 与内部 dogfood

---

## 子任务 ID

T006

---

## 所属 Workstream

- `WS023`

---

## 当前执行线

- `WS023`

---

## 本次任务目标

1. 对 `mission_wide` 与 `authority_cursor_locked` 执行最终独立验收，确认默认兼容、locked 工程自由和安全边界没有回归。
2. 运行完整门禁：full unittest、strict、template、minimal smoke、upgrade matrix、CLI surface、打包与双模式对照。
3. 复核 dogfood 期间暴露的文档和 authority 漂移，包括 `active/Context.md` 是否仍准确反映当前阶段；需要修改超出当前 write scope 的文件时，先正式扩展 scope。
4. 修复验收范围内发现的缺陷，并形成 `release_ready_for_user_decision` 或 `dogfood_not_mature` 二选一结论；不代替用户执行发布。

---

## 任务背景

该任务来自 `active/Task_Plan.md` 中的子任务 T006，所属大任务为“Continuation work-selection modes 与内部 dogfood”。依赖 T005 已依据真实运行证据闭合：Rounds 1-3 覆盖 locked 主路径与 no-action handoff，ACF generations 1-5 覆盖 challenge/reconcile/recover，多次真实重复 Scheduled Task wake 在 DevSpace 层观察到 live owner 后安全退出且未启动重复 writer。

---

## 输入材料

当前任务应列出必要 active 文件和相关 reference 规划依据；不要只写 `active/Context.md`。

- `active/Task_Plan.md`。
- `active/Context.md`。
- [reference/Continuation_Work_Selection_Dogfood_Plan.md](../reference/Continuation_Work_Selection_Dogfood_Plan.md)：定义两种 work-selection 模式、内部 dogfood、自举、门禁和发布边界。
- T005 dogfood 证据：generation 8-10 locked rounds、generations 1-5 recovery receipts、真实 duplicate Scheduled Task live-owner 回执。
- 当前 19 项任务内 WIP、测试与文档差异。

---

## 输出要求

- 全量门禁、双模式对照、打包与升级兼容结果。
- dogfood 缺陷及其修复，或明确说明没有开放 P0/P1 缺陷。
- `release_ready_for_user_decision` 或 `dogfood_not_mature` 的证据化裁决。
- 若结论为 release-ready，形成可审查的分支提交；仍不得 bump、tag、发布 PyPI 或更新全局安装。

---

## 成功标准

1. 完整门禁全部通过，mission-wide 旧行为零回归，locked 模式没有妨碍 cursor 内必要的诊断、依赖修复、测试和有限重构。
2. CLI、Prompt、JSON policy、模板、两份 System Manual、Automation、README、打包和升级行为一致。
3. 不存在开放的 P0/P1 缺陷；若仍有关键证据缺口，必须裁决为 `dogfood_not_mature`，不得美化为 release-ready。
4. T006 证据已写回 Task Plan、Current Task、WS023 detail 和必要 worklog；工作区文件全部在 scope 内且可审查。

---

## 失败信号

1. mission-wide 默认行为发生静默变化，或 locked Prompt / JSON policy 相互矛盾。
2. Agent 被错误限制，无法完成当前 cursor 必需的诊断、测试、直接依赖修复或有限重构。
3. full unittest、strict、template、minimal smoke、upgrade matrix、打包或双模式对照失败且未修复。
4. 实验状态污染全局 ACF_HOME、其他项目、版本、tag、PyPI 或全局安装。

---

## 约束条件

1. 遵守当前项目规则和默认读取顺序。
2. 保持 `active/Task_Plan.md` 与 `active/Current_Task.md` 状态同步。
3. 不要把一次性过程或当前事实直接写入 Knowledge。
4. 继续只使用当前 worktree、项目内 `uv run acf` 和隔离 ACF_HOME。
5. 测试、commit、checkpoint 或单个 Gate 完成都不是自动停止条件；刷新 authority 后仍有安全验收工作就继续。
6. 需要写入当前 scope 外文件时，先使用正式 Workstream scope 扩展并记录原因。

---

## 不允许做的事

- 不修改版本号，不创建或推送 release tag，不发布 PyPI，不运行 `scripts/update_acf.ps1`，不更新全局安装。
- 不直接编辑 continuation 运行态 JSON，不伪造 owner、lease、challenge、recovery 或测试结果。
- 不为了形成 release-ready 结论而降低、跳过或改写既定门禁。

---

## 完成结果

- 裁决：`release_ready_for_user_decision`。
- 已通过并持久化的最终门禁：`acf check --strict`、`acf check template`、minimal smoke、upgrade matrix、双模式/CLI 对照、full unittest、package build；补充文档一致性检查与 CR-at-EOL-aware `git diff --check` 也通过。
- generation 15 的中断 owner 已按正式 challenge → timeout → reconcile → recover 流程恢复为 generation 16；HEAD 未漂移、workspace 无冲突、7 个 tracked effects 全部 terminal completed。
- 未发现开放 P0/P1 验收缺陷；未修改版本号、tag、PyPI 或全局安装。
- 下一步仅等待用户决定是否合并该分支并另行批准正式发布动作。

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
