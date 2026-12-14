本文件记录项目当前阶段的有效上下文。

- 长期目标请查看：[reference/Project_Brief.md](../reference/Project_Brief.md)
- 当前具体任务请查看：[active/Current_Task.md](Current_Task.md)
- 本文件只维护当前阶段目标和当前有效事实

---

## 审阅标记

- Last reviewed: 2026-12-14
- Review scope: 核对 WS028 退役、历史交付和未通过的验收门禁。未重新运行 Phase B 验收。

---

## 当前阶段

当前无执行任务。Scheduled Writer 原计划已归档，T003 执行安排已终止，[WS028](../archive/workstreams/WS028.md) 已取消。不得从原 Generation 218 续跑，后续开发须另行授权和立项。

## 当前有效事实

### 核心事实

1. 本仓库维护模型无关、Markdown-first 的 AI 上下文管理框架；核心产品源是 `template/`，真实 dogfooding 实例是 `docs/ai/`。
2. `acf` 是主要面向 AI 的上下文维护 CLI；它负责确定性检查、生成、结构化编辑、归档、草案和审计，不替代人的事实判断，不扩展为通用编辑器或常驻调度器，不引入向量库、数据库或私有存储。模板示例不代表项目事实，子代理不得静默修改权威文件。
3. 当前发布版本不在 Context 中复制固定数字；以仓库根 `README.md`、`ai_context_framework/version.py`、`pyproject.toml`、`uv.lock` 与正式发布元数据为版本权威，安装态用 `acf --version` 验证。
4. 本仓库使用 uv Python 环境，Python 版本约束为 `>=3.10`；运行项目 Python 或 CLI 时优先使用 `uv run python ...` 和 `uv run acf ...`。
5. `docs/ai/` 当前应保持 `uv run acf check --strict` 通过；CLI 或模板行为变更后还应运行 `uv run acf check template`、`uv run python -m unittest`，必要时运行 upgrade matrix。
6. Observer 产品能力已从 ACF 核心退役：`acf observer` 只保留无副作用 `observer_retired` 墓碑；升级不会自动删除用户级 Observer 数据，历史证据保留在 archive 与 Git 历史中。

### 已发布能力

默认读取链按路由计量，空任务保持精简，历史按需分页。离线说明见 acf help 与 acf manual export。日志按操作类型记录并轮转，续接与授权状态仍按原路径隔离。版本变化见[更新日志](../../../CHANGELOG.md)，该次发布不扩大 Scheduled Writer 授权。

### 当前进展与未完成项

1. T001 / Phase A 已完成：release exception-atomic hardening 已合入主线，相关 Workstream 已完成治理收口。
2. T002 / Gate B0 已完成：ADR-0008、Schema Catalog、Protocol State Machine、Test Contract 与 Legacy Writer Matrix 已冻结并通过独立整体验收。
3. Phase B 未通过验收，未进入 Phase C。[ADR-0008](../decisions/ADR-0008.md) 及 Gate B0 冻结合同继续有效。历史实现、测试和评审不构成主线验收证据。
4. 2026-10-14 已清理旧工作树、开发分支和续接运行目录。2026-12-14 已退役失效注册。历史快照见标签 `archive/ws028-phase-b-20261014`，实验代码未合入 master。
5. 本次只授权归档与治理提交。不得据此恢复调度、推进 Phase C、发布产品或更新全局工具。

### 按需查阅

通用索引见 [AGENTS.md](../AGENTS.md)。专项入口：[路线](../reference/Product_Roadmap.md)、[架构](../reference/ACF_Top_Level_Design.md)、[自动化](../../Automation.md)、[差距](../reference/Top_Level_Implementation_Gap.md)、[索引同步](../reference/Generated_Marker_Sync_Design.md)、[诊断](../reference/Doctor_Reconcile_Design.md)。历史归档仅按需追溯。

## 当前关键约束

1. 框架必须保持模型无关；权威上下文必须是普通 Markdown，并且可人工审阅。
2. CLI 不应引入第三方运行依赖；Python 命令应优先使用项目 uv 环境运行。
3. 自动化应优先做确定性检查和草案生成，不替代人的事实判断。
4. 涉及模板结构变更时，需要同时验证模板和 dogfooding 实例。
5. 新增或重置当前任务优先使用 `acf new task`；资料索引优先 `acf new source`；重要决策优先 `acf new adr`；当天记录优先 `acf new worklog`；回写建议优先 `acf writeback draft`。
6. 维护 `docs/ai/` 内已有 section 或 table 时优先使用 `acf edit` 的结构化写入；不为 dogfooding 临时放宽 `acf edit` 的 context-root 限制。
7. usage event log 是用户级运行态观测数据，不是权威上下文；日志写入失败不应影响原命令退出码。
8. Task_Plan 只保存当前大任务拆分、子任务状态、证据和下一步；详细过程进入 worklog，失效计划进入 archive；Knowledge 只能通过草案流程沉淀可迁移判断。
9. 以下第 9–12 项仅适用于另行授权后的执行。Scheduled Writer 正常 wake 使用快速恢复路径；只有 HEAD、manifest、owner/lease、directive revision 或 checkpoint 发生真实不一致时才进入完整恢复。
10. 同一 source manifest 的 full suite 与 fresh independent review 应复用既有有效证据；源码或相关测试输入变化后才重新运行对应门禁。
11. 已通过 full suite、exact guard 与独立审查并进入 staged 的 checkpoint 立即冻结；提交或正式 handoff 前不得继续修改同一批文件。
12. 一个 checkout 同时最多一个 Writer；额外 Writer 只能在权威批准、写集不重叠的独立 worktree 中运行。

---

## 当前开放问题

1. 根薄入口生成是否需要支持少量用户自定义仓库规则字段。
2. 是否需要 writeback-curator subagent 生成更高质量的回写分类草案。
3. 是否需要为 `docs/ai/` 外的仓库级维护文档设计安全的 project-root scoped edit 能力，还是继续保持常规补丁维护。
4. 是否需要继续新增 weekly/report 创建命令，或保持 human layer 只通过 `new human-note` 写 Inbox。
5. ACF Core 与 Operations 控制面的边界如何在不拆包的前提下落地（ADR-0006 的设计结论）。
6. 若重新立项，仍须按冻结合同验收 exact-byte workspace evidence、正式事务包与回执、direct lookup/index repair、recover/abort/resolve、真实存储与 CAS、legacy writer、迁移 CLI 和跨进程崩溃恢复。Phase B 门禁通过前不进入 Phase C。

---
