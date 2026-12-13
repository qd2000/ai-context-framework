# AI 上下文入口

本目录为项目 AI 上下文根目录（路径均相对本目录）。采用渐进式披露：默认只读当前有效上下文和核心规则，其余资料按需读取。

## 默认读取顺序

1. 运行 `acf status docs/ai --json`（不可用时按序读取 `active/Context.md` → `rules/Always_Active.md` → `active/Task_Plan.md` → `active/Current_Task.md`）。
2. 仅当任务或 ACF 明确选中某 Workstream 时，运行 `acf workstream context WSxxx` 读取其专属 context packet；未选中时停留在全局上下文与 `active/Workstreams.md` 摘要。
3. `active/Feedback_Inbox.md` 仅在存在 Open 条目或整理人工反馈时读取。

用户在当前消息中给出明确任务时，以用户消息为准。

## 按需读取指引

| 场景 | 读取文件 |
|---|---|
| 长期背景 / 架构 / 技术环境 | `reference/Project_Brief.md`、`reference/Architecture.md`、`reference/Tech_Context.md` |
| 决策 / 知识 / 外部来源 / 近期进展 | `reference/Decisions_Index.md`、`reference/Knowledge_Index.md`、`reference/Sources_Index.md`、`worklog/Worklog_Index.md` |
| 并行 Workstream | `active/Workstreams.md` → 选中的 `active/workstreams/WSxxx-*.md` |
| 人工笔记 / 专项规则 | `human/Human_Index.md`、`rules/Rules_Index.md` |
| 完整手册与 CLI 参数 | `acf help context`、`acf --help`、`acf manual export` |

默认不读取 `archive/`、完整 `worklog/`、原始日志或全部 `reference/`。

## 事实源优先级与维护

- 优先级：用户当前消息 > `active/Current_Task.md` > `active/Task_Plan.md` > `active/Context.md` > `active/Feedback_Inbox.md` > `decisions/` > `reference/Knowledge_Index.md` > `worklog/` > `archive/`。
- 维护优先使用 `acf` CLI（`acf status` / `acf check --strict` / `acf workstream ...`，详见 `acf --help`）；写入前定位唯一权威位置，能更新旧表述时不追加重复事实。
- 仅在阶段、目标或决策发生实质变化时回写全局 `active/` 文件，不把过程流水账堆进常驻上下文。
