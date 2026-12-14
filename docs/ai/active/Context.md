本文件记录项目当前阶段的有效上下文。

- 长期目标请查看：[reference/Project_Brief.md](../reference/Project_Brief.md)
- 当前具体任务请查看：[active/Current_Task.md](Current_Task.md)
- 本文件只维护当前阶段目标和当前有效事实

---

## 审阅标记

- Last reviewed: 2026-12-14
- Review scope: 核对主线计划、WS028 入口和已发布的上下文治理能力。未重新验收 Phase B 运行态。Phase A 与 Gate B0 已闭合，当前唯一活动开发线为 T003 / WS028 Phase B；易变的 HEAD、owner、generation、WIP 哈希与 next_action 由 ACF continuation 和 WS028 context packet 维护，不在本文件复制。

---

## 当前阶段

T003 / WS028 正在推进 Phase B Durable Finalize Infrastructure，尚未进入 Phase C。一个权威 Supervisor 负责调度，验收与授权边界见下文及 [WS028](workstreams/WS028.md)。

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
3. T003 / WS028 为当前唯一活动开发线；其固定 worktree、当前 branch/HEAD、owner/generation、staged/unstaged manifest 与 next_action 以 ACF continuation 和 `active/workstreams/WS028.md` 为准。
4. 当前 Phase B 已完成多轮 package/guard/publication 与 runtime Git workspace observation 基础实现和回归；下一条产品线聚焦 exact-byte content witnesses 与 immutable prepared workspace evidence，随后继续正式 operation/lookup/recovery 能力。
5. WS028 注册 worktree 的分层 WIP 以其 context packet 和 continuation 为准；自动化必须保留 staged/unstaged 边界，不能把相同文件继续叠加为无界 WIP，也不能用历史测试结果冒充新 source manifest 的验收。
6. Scheduled Writer 的 Phase C、正式发布、PyPI、tag、push 与全局 ACF 更新仍在当前授权范围之外。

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
9. Scheduled Writer 正常 wake 使用快速恢复路径；只有 HEAD、manifest、owner/lease、directive revision 或 checkpoint 发生真实不一致时才进入完整恢复。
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
6. Phase B 尚需闭合 exact-byte workspace evidence、formal operation package/guard/receipt、direct lookup/index repair、recover/abort/resolve 与 durability/storage/legacy 反例矩阵；完成 Phase B Gate 前不进入 Phase C。

---

## 上次更新

- 日期：2026-12-14 09:46
- 复核默认读取链和维护规则，保留 T003 / WS028 事实与门禁。历史发布证据按需查阅更新日志和 Git 记录。
