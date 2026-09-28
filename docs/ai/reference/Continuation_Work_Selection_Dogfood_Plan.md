# Continuation Work-Selection Modes：实现与内部 Dogfood 计划

本文件是 WS023 的规划依据，定义 continuation 工作选择模式、内部 dogfood 边界、阶段门禁和发布条件。当前事实与执行状态仍以 `active/Task_Plan.md`、`active/Current_Task.md`、`archive/workstreams/WS023.md` 和本地 continuation state 为准。

---

## 1. 目标

在不改变 ACF 产品定位、不削弱 Agent 自主解决问题能力的前提下，为 continuation 增加两种显式工作选择模式：

1. `mission_wide`
   - 保持当前默认行为；
   - Agent 可以在整个 mission 内寻找安全、有价值的替代工作；
   - 老任务未配置模式时继续使用该模式，行为不得静默变化。
2. `authority_cursor_locked`
   - 当前 authority 选定的目标线构成执行游标；
   - Agent 在游标内部保留完整的分析、诊断、实现、测试、有限重构和实施顺序调整能力；
   - Agent 不得在未持久化 authority 变化的情况下静默切换到其他 Gate、组件或旁路任务；
   - 证据表明游标需要改变时，先刷新 authority，再继续执行。

该能力先只在 ACF 仓库内部 dogfood。只有稳定性、兼容性和真实使用效果得到充分证明，并取得用户明确批准后，才允许版本收敛、正式 tag、PyPI 发布和全局安装。

---

## 2. 产品边界

### 2.1 锁定的是目标线，不是解法

`authority_cursor_locked` 约束“当前要解决什么”，不约束 Agent “具体怎样解决”。在当前游标内，Agent 可以自行：

- 阅读直接相关代码、文档、测试和历史证据；
- 定位最早真实失败点和根因；
- 检查并修复直接依赖；
- 改变实现路线或当前游标内的执行顺序；
- 编写必要的探针、测试和验证；
- 进行与当前目标存在直接因果关系的有限重构；
- 修正、拆分、撤销或删除失败实现；
- checkpoint、commit 后继续当前游标内的后续工作。

Agent 不得仅因为其他工作“也有价值”，就自行转向：

- 另一 Gate 或另一组件；
- 与当前游标无直接依赖关系的广泛扫描；
- 独立的文档美化、通用重构、dogfood 或发布准备；
- 未来阶段的提前实现；
- 为避免困难而制造的替代 busywork。

### 2.2 authority refresh 不是强制人工审批

跨游标变化必须持久化为新的 authority，但不等于所有变化都必须等待人工：

- 若现有项目规则已授权 Agent 在既定 mission 内调整计划，Agent 可以基于证据更新 Stage、next action、constraints 或 Task Plan，然后继续；
- 若变化涉及扩大 mission、用户专属取舍、新权限、凭据、发布或不可逆外部动作，则必须等待用户 authority；
- pending user directive 始终高于旧的持久化 next action。

### 2.3 ACF 不做业务事实裁决

ACF 只负责：

- 保存和验证显式模式；
- 机械生成一致的 execution policy 与 Prompt；
- 暴露当前游标来源；
- 约束未记录的跨游标切换；
- 保持 owner、lease、workspace、effect、fencing、checkpoint 和 handoff 安全边界。

ACF 不自动从 Markdown 猜测业务 Gate，不自动判断哪个实现更正确，也不替 Agent 或用户决定新的项目目标。

---

## 3. 首版 authority cursor

首版优先复用现有 continuation 状态，不新增复杂业务状态机。游标由以下已存在的 authority 共同构成：

```text
objective
+ stage
+ next_action
+ constraints
+ plan_refs
+ pending / active user directives
```

`prompt --json` 应生成一个机器可读摘要，例如：

```json
{
  "authority_cursor": {
    "objective": "...",
    "stage": "...",
    "next_action": "...",
    "constraints": ["..."],
    "plan_refs": ["..."],
    "authority_refresh_required": false
  }
}
```

只有真实 dogfood 证明上述字段不足时，后续才评估增加 `cursor_id`、`exit_criteria`、`direct_dependencies` 或 `out_of_scope` 等结构。第一版不得为了形式完整而过度扩张 schema。

---

## 4. 稳定配置与 CLI

`work_selection_mode` 是 continuation task 的稳定配置，保存于 task `control.json`，不是 directive inbox 或单轮临时状态。

建议接口：

```text
acf continuation init ...
  --work-selection-mode mission_wide|authority_cursor_locked

acf continuation configure ...
  --work-selection-mode mission_wide|authority_cursor_locked
```

要求：

1. 老 task 缺少该字段时默认 `mission_wide`；
2. `mission_wide` 的现有 JSON 和 Prompt 行为保持兼容；
3. 无效值 fail-closed，不从自然语言自动猜测；
4. active lease 存在时不得修改模式；
5. `list`、`doctor`、`prompt --json`、execution policy 和 rendered prompt 一致暴露；
6. configure 成功后，下一次 prompt 立即反映新模式；
7. 优先采用可选兼容字段；若必须升级 schema，则提供正式 migration 和旧状态回归。

---

## 5. 机器合同

### 5.1 `mission_wide`

保持当前长期自治语义，包括：

```text
agent_selects_work_scope = true
mission_open_requires_active_alternative_search = true
blocked_lane_should_switch_to_safe_alternative = true
next_action_is_work_quota = false
```

### 5.2 `authority_cursor_locked`

至少机械表达：

```json
{
  "work_selection_mode": "authority_cursor_locked",
  "next_action_is_scope_cursor": true,
  "next_action_is_work_quota": false,
  "agent_selects_implementation_order_within_cursor": true,
  "agent_selects_cross_cursor_scope": false,
  "continue_while_safe_useful": true,
  "safe_useful_scope": "current_cursor_and_direct_dependencies",
  "alternative_search_scope": "current_cursor_and_direct_dependencies",
  "supporting_work_requires_causal_link": true,
  "cross_cursor_switch_requires_authority_refresh": true,
  "no_executable_action_behavior": "checkpoint_refresh_or_handoff"
}
```

locked 模式不得继续输出没有作用域限定的 mission-wide alternative-search 指令，但必须明确保留当前游标内的自由诊断和变通能力。

---

## 6. Prompt 行为

### 6.1 `mission_wide`

保持现有 Prompt：当前路线受阻时，在整个 mission 内主动寻找其他安全、有价值的工作。

### 6.2 `authority_cursor_locked`

Prompt 必须明确：

```text
当前 authority-selected objective、stage、next_action、constraints 和 plan refs
共同构成执行游标。

你可以在该游标及其直接依赖内自主诊断、改变实现顺序、修复根因、
增加必要测试、执行有限重构并完成验证。

不要仅因为相邻工作有价值，就静默切换到其他 Gate、component、
广泛扫描、独立文档、dogfood 或发布准备。

如果证据表明游标需要改变，先持久化 blocker、证据和新的 authority，
再按刷新后的游标继续。

如果当前游标及直接依赖内确实没有可执行动作，checkpoint 并 graceful handoff；
不要制造替代 busywork。
```

完成一次 test、checkpoint、commit 或 next action 都不是自动停止条件。

---

## 7. 不修改的能力

本任务不得重写或削弱：

- owner / lease / heartbeat；
- duplicate wake / challenge / wait；
- reconcile / recover；
- workspace provenance 与 ownerless dirty WIP takeover；
- directive lifecycle；
- effect journal / uncertain effect non-replay；
- fencing；
- checkpoint / release / graceful handoff；
- Git、write scope、外部副作用和 anti-masking 门禁。

不得引入第三方运行依赖，不得硬编码 WS023、FCC、PetroSim 或其他具体项目业务。

---

## 8. 内部 Dogfood 隔离

### 8.1 固定身份

```text
Project: D:\PROJECT\Tools\ai-context-framework
Workstream: WS023
Worktree: D:\PROJECT\Tools\ai-context-framework_worktrees\ws023-continuation-work-selection-dogfood
Branch: codex/ws023-continuation-work-selection-dogfood
Task ID: WS023
Experimental ACF_HOME:
  D:\PROJECT\Tools\ai-context-framework_worktrees\ws023-continuation-work-selection-dogfood\.omx\acf-home-ws023
```

工作树和分支若由 `acf worktree create` 返回不同的规范值，以实际回执为准并同步本文件；不得另外创建 DevSpace 临时 worktree、detached checkout 或重复分支。

### 8.2 工具边界

- 项目内执行一律使用 `uv run acf ...`；
- 每轮启动先设置固定实验 `ACF_HOME`；
- 全局 `acf v0.0.3.101` 作为稳定兜底，不参与实验 task 的写入；
- 不在 FCC、codex-dispatch 或其他项目中试用未发布版本；
- 不使用 editable 全局安装指向开发工作树。

### 8.3 发布禁令

Scheduled Task 与 WS023 Agent 均不得自行：

- 修改版本号；
- 创建或推送正式 release tag；
- 发布 PyPI；
- 执行 `scripts/update_acf.ps1`；
- 覆盖全局安装；
- 宣称 feature 已成熟可发布。

发布必须是 dogfood 完成后的独立决策，并取得用户明确批准。

---

## 9. 自举顺序

为避免“尚未实现新模式，却要求新模式驱动自身”的循环，采用两阶段自举：

1. **Bootstrap 阶段**
   - 使用项目当前代码和默认 `mission_wide` 初始化 WS023 continuation；
   - Scheduled Task 始终通过项目内 `uv run acf` 恢复 authority；
   - 不在 wrapper 中伪造 locked 语义。
2. **Dogfood 激活阶段**
   - 完成稳定配置、JSON policy、Prompt 和定点测试；
   - strict check 与相关回归通过；
   - 使用项目内新 CLI 对同一个 WS023 task 执行：

     ```text
     continuation configure --work-selection-mode authority_cursor_locked
     ```

   - 后续 Scheduled Task activation 全部消费新生成的 locked policy；
   - 激活失败时保持原模式，不手工篡改 control.json。

---

## 10. 实施阶段

### G0：治理与运行态初始化

输出：

- 本规划文件；
- WS023 Workstream、Task Plan、Current Task；
- 独立 branch/worktree；
- 隔离 `ACF_HOME`；
- continuation task 和可复用 Scheduled Task bootstrap。

完成条件：工作树身份可验证，项目内 continuation doctor/prompt 可用，全局安装和 PyPI 不变。

### G1：合同与兼容实现

输出：

- `work_selection_mode` 持久化与验证；
- init/configure/list/doctor/prompt 一致输出；
- 两套 execution policy 与 rendered prompt；
- 旧 task 默认兼容和无效值 fail-closed。

完成条件：定点测试证明默认模式零漂移、locked 模式机器合同无矛盾。

### G2：产品级测试与文档同步

输出：

- CLI、Prompt、active lease 拒绝、authority refresh、invalid mode 等回归；
- CLI surface snapshot；
- README、Automation、Continuation Control Design、两份 System Manual；
- template / strict / relevant unit tests 全绿。

完成条件：允许进入真实 self-dogfood，但仍不得发布。

### G3：切换 WS023 自身到 locked 模式

输出：

- 同一 continuation task 的配置切换回执；
- prompt JSON 明确显示 locked policy；
- 首次 locked activation 的 owner、checkpoint 和 handoff 证据。

完成条件：没有手工修改 state/control，没有 wrapper 假装 locked。

### G4：多轮真实 Dogfood

至少覆盖：

1. 正常按 cursor 连续推进；
2. 当前动作失败后在 cursor 内诊断并改换解法；
3. 处理直接依赖和必要 supporting work；
4. 基于证据刷新 authority 后切换 cursor；
5. 当前 cursor 确无动作时 checkpoint / handoff；
6. 重复 scheduler wake、active owner 和恢复流程不回归。

第 6 类按真实运行栈验收，不要求为了让内层 ACF owner 发生竞争而人为制造生命周期：

- 如果重复 Scheduled Task wake 在 DevSpace checkout / writer 层已经识别 live owner，并以回执证明没有启动第二个 writer、没有修改 checkout，这属于真实的端到端 duplicate wake / active owner 证据；
- ACF 内层 challenge / reconcile / recover 仍需独立证据，不能用外层互斥替代；已有真实 generation 的 challenge、deadline、reconcile 和 recovery 可计入本类验收；
- 只有外层 live-owner 证据或内层 recovery 证据确实缺失时，才安排受控 overlap。主 owner 必须执行当前 cursor 内真实、有价值的工作；第二 activation 只能使用正式 coordination / challenge / wait / recover 命令，不得用纯 sleep、直接编辑运行态 JSON 或测试后门制造状态；
- 不为等待低概率自然重叠而无限空转。真实证据充分后直接进入 G5；证据不足或当前运行栈无法验证时，明确裁决 `dogfood_not_mature`。

每轮只记录有区分度的结果，不为每次轮询制造日志。

### G5：稳定化与独立验收

输出：

- 全量单测、strict、template、minimal smoke、upgrade matrix；
- mission-wide / locked 对照矩阵；
- dogfood 发现的问题及修复；
- 对是否过严、可绕过、语义歧义和上下文膨胀的评估。

完成条件：没有开放的 P0/P1 缺陷，旧行为零回归，locked 模式没有妨碍必要的 Agent 自主性。

### G6：发布就绪裁决

只形成以下二选一结论：

- `release_ready_for_user_decision`：证据充分，等待用户批准版本与发布；
- `dogfood_not_mature`：继续在 WS023 内修正，不发布。

Scheduled Task 不执行正式发布。

---

## 11. 验收矩阵

至少验证：

1. 未配置 mode 的旧 task 默认 `mission_wide`；
2. mission-wide JSON 与 Prompt 现有行为保持兼容；
3. init/configure 模式可持久化，新 activation 不丢失；
4. list/doctor/prompt/execution policy/rendered prompt 一致；
5. active lease 时 configure 安全拒绝；
6. invalid mode fail-closed；
7. locked prompt 不含无条件跨 mission alternative search；
8. locked prompt 明确允许 cursor 内诊断、直接依赖、测试和有限重构；
9. next action 仍不是 work quota；
10. checkpoint、commit、test、单个 Gate 完成不自动结束 session；
11. authority refresh 后可以进入新的 cursor；
12. pending user directive 可以覆盖旧 cursor；
13. 无 current-cursor 合法动作时能 checkpoint/handoff，不制造 busywork；
14. owner/effect/recover/workspace/takeover/checkpoint/release 测试不回归；
15. 命令树、模板、打包和升级兼容无漂移。

---

## 12. 失败信号与回退

出现以下任一情况，停止推进到下一 Gate并留在 WS023 内修复：

- Agent 将 locked 理解为只能机械执行一条 next action；
- Agent 不敢做当前 cursor 所需的诊断、测试或直接依赖修复；
- Agent 通过随意改写 Stage/next action 绕过约束；
- mission-wide 老任务行为发生静默变化；
- control/schema 兼容需要人工修复旧 task；
- Prompt 与 JSON policy 相互矛盾；
- 切换模式需要直接编辑控制文件；
- 实验状态污染全局 ACF_HOME 或其他项目；
- Scheduled Task 自动 bump、tag、发布或全局安装。

回退时保留全局 v0.0.3.101，不删除 dogfood 证据；必要时把 WS023 continuation 配置恢复为 `mission_wide`，但必须通过正式 configure 命令并记录原因。

---

## 13. Scheduled Task Bootstrap 合同

Scheduled Task 提示词只承担稳定启动职责：

- 精确连接、工作树、分支和实验 `ACF_HOME`；
- 强制使用项目内 `uv run acf`；
- 每轮从本地 authority、WS023 context 和 generated continuation prompt 恢复；
- 不复制 generic claim/challenge/recover/workspace/effect 状态机；
- 不固化当前 Stage、next action、blocker 或实现细节；
- 一次 activation 内持续完成安全、有价值的当前工作；
- 以 checkpoint/release/handoff 保存可恢复状态；
- 不发布、不改全局安装。

以下正文是 WS023 的稳定 Scheduled Task wrapper。以后项目推进只更新本地 authority、计划和 continuation state，不随 Stage、next action 或 blocker 变化修改该 wrapper。

```text
@DevSpace Local

持续推进 ACF 项目 WS023「Continuation work-selection modes 与内部 dogfood」。

固定身份：
- Project：D:\PROJECT\Tools\ai-context-framework
- Existing worktree：D:\PROJECT\Tools\ai-context-framework_worktrees\ws023-continuation-work-selection-dogfood
- Branch：codex/ws023-continuation-work-selection-dogfood
- Workstream / continuation task-id：WS023
- Runner ID：ws023-scheduled-writer
- Experimental ACF_HOME：D:\PROJECT\Tools\ai-context-framework_worktrees\ws023-continuation-work-selection-dogfood\.omx\acf-home-ws023

这是长期 Writer scheduler bootstrap，不是当前状态备忘录。当前 Stage、执行线、next_action、blocker、测试状态和是否已切换到 authority_cursor_locked，必须每轮从该 worktree 的项目 authority 与 continuation generated prompt 恢复，不得固化在本提示词中。

每轮要求：
1. 只打开上述 existing worktree（mode=checkout）；禁止新建、替代、临时或 detached worktree。
2. 使用 Windows PowerShell；凡调用 continuation 命令，先在同一 PowerShell 进程显式设置上述 ACF_HOME。所有 ACF 操作只用该 worktree 内的 `uv run acf`，禁止使用全局 `acf`。
3. 先读取仓库 AGENTS，再运行 `uv run acf status --workstream WS023 --json`、`uv run acf workstream context WS023`，并使用固定 runner ID 生成 `uv run acf continuation prompt --task-id WS023 --runner-id ws023-scheduled-writer --json`。
4. 以最新用户 directive、本地 Task_Plan、Current_Task、WS023 detail、规划依据和 generated prompt 为 authority；按 generated next_actions 完成 coordination、claim、recovery、checkpoint 和 handoff，不在 wrapper 中复制或改写 generic continuation 状态机。
5. 有安全、有效的当前工作时必须实际执行，不要只汇报计划或状态；test、commit、checkpoint、单个 next action 或单个 Gate 完成都不是自动停止条件。刷新 authority 后仍有可执行工作就继续。
6. 保持 Agent 的工程自由：可在当前 authority cursor 及其直接依赖内自主诊断根因、调整实现顺序、修复依赖、增加必要测试、执行有限重构或撤销失败实现。不得未经持久化 authority refresh 静默切换到其他目标线，也不得制造替代 busywork。
7. 在产品实现和计划门禁允许前，不得伪造或手工模拟 authority_cursor_locked；达到 T004 后，只能使用项目内正式 `continuation configure --work-selection-mode authority_cursor_locked` 切换同一 task，禁止直接编辑控制 JSON。
8. 严格遵守 WS023 write scope、Git 和 external-effect 安全边界；保留无关 WIP，不抢占 live owner，不重复不确定副作用。结束前按 generated contract checkpoint 并 release/handoff，留下可恢复的精确 next_action、证据、blocker 和 recovery condition。
9. 本任务只允许 ACF 仓库内部 dogfood。未经用户明确批准，禁止修改版本号、创建或推送 release tag、发布 PyPI、运行 `scripts/update_acf.ps1`、更新全局安装，或把实验版本用于其他项目。

最终仅简洁报告本轮实际增量、验证结果、当前 cursor/next_action、未闭合 blocker，以及是否仍满足内部 dogfood 边界。
```
