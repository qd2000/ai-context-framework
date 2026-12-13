# 更新日志

本文件记录 ACF 稳定版本的用户可见变化。完整实现证据、测试矩阵和 Workstream 归档仍保存在 `docs/ai/archive/workstreams/` 与 `docs/ai/worklog/`；本文件只保留发布级摘要。

## v0.0.3.105 — 2026-12-13

- 保留现有项目路径和运行状态隔离。新增日志 repo_id、跨 worktree 统计和 2 MiB 轮转，最多保留两份历史卷。
- 普通只读成功按默认策略降噪，`log enable --full` 恢复全量。统计口径为实际留存事件。
- 新增 `log gc --include-log-only-orphans`，默认预览，扩展候选必须通过路径、保留期、锁、运行状态与文件白名单检查。
- 归档和工作日志默认按日期逆序分页，支持日期、类型与任务 ID 查询。doctor / audit 提示活跃文件增长、关闭和终态残留。

### v0.0.3.104 阶段改动（随 v0.0.3.105 发布）

- 新项目使用紧凑的全局上下文、空任务、计划与反馈表。任务启动后生成详情，清空或归档后恢复空态，继续兼容旧版完整章节。
- standard 和 minimal 默认不复制完整手册及每日日期示例。新增离线 `acf help <topic>` 和 `acf manual export [路径]`。
- `acf upgrade --slim` 默认预览，显式 `--apply` 才替换已识别的原始脚手架、移除未被引用的原版手册及日期示例。逐文件报告保留原因。普通升级不自动瘦身。

### v0.0.3.103 阶段改动（随 v0.0.3.105 发布）

- `archive list`、`continuation list` 及其 directive/effect 列表、feedback/human/knowledge 列表、plan reference/stage 列表、workstream 及其 stage/authorization 列表、`worktree list`、`log projects`、`log tail`、`log issues`、`log issue list` 默认最多 20 条、16 KiB。使用正数 `--limit`，从 `--offset 0` 开始。全量用 `--all`，跨项目范围仍由 `--all-projects` 控制。日志尾部从最新事件向前分页，页内保持时间顺序。
- JSON 增加 `total_count`、`returned_count`、`truncated`、`next_offset`。读取状态的命令保留原有字段，包含空值。
- `log gc --json` 默认返回计数、阻断原因统计和候选页。`--all` 展开全部候选，`--include-kept` 同时展开保留项。执行与回执始终覆盖完整计划。
- `check --budget` 独立阻断硬限，`check --strict` 保持兼容。按实际读取链计算字节、行数与最长行。
- `next` 输出可直接阅读的命令与路径。主帮助分组，`--help-all` 展开命令，拼写建议不会执行命令。保留精简入口并兼容未初始化 Workstream 的项目。

## v0.0.3.102 — 2026-09-29

### Continuation work-selection modes and deterministic artifact-handoff resume contract

- 保持默认兼容：旧 continuation task 缺少 `work_selection_mode` 时仍按 `mission_wide` 读取；该模式继续允许 Agent 在整个 mission 内寻找安全、有价值且非重复的替代工作。
- 新增可选 `authority_cursor_locked` 模式：锁定 authority-selected objective、stage、next action、constraints 与 plan refs 所构成的目标线，但不锁定解法。Agent 在当前 cursor 及直接依赖内仍可诊断问题、调整实现顺序、修复根因与直接依赖、补充必要测试、进行有限重构并验证结果。
- 跨 cursor 必须先持久化 blocker 与证据并刷新 authority；不得静默切换到其他 Gate、组件、广泛扫描、独立文档、dogfood 或发布准备，也不得为了持续运行而制造 busywork。
- WS023 已在隔离 ACF_HOME 与专属 worktree 中完成多轮真实 dogfood，覆盖 cursor 内推进、直接依赖修复、authority refresh、no-action handoff、duplicate wake/live owner 让行以及 challenge/reconcile/recover；默认 `mission_wide` 与可选 locked 模式的 CLI、prompt、doctor、list 和 execution policy 契约均已验证。
- 修复窄机器合同：当 artifact handoff 未完成时，初次 `acf worktree merge --apply --json` 与后续 `acf worktree resume --apply --json` 现在都会以非零退出码返回 `ok=false`、`status=artifact_handoff_required`、`error_code=artifact_handoff_required`；完成 artifact 分类与迁移后仍可继续 resume 并正常合并。
- 回归覆盖同一临时 Git fixture 的初次 merge、未完成 handoff 的 resume，以及 artifact 处理后的成功 resume；未扩展 worktree 生命周期功能或 CLI 参数面。

## v0.0.3.101 — 2026-09-23

### Archive index source path is now written from the same source the sync renderer reads

- 修复「每次归档必然漂移」：`archive current-task` / `archive task-plan` 写入 `archive/Archive_Index.md` 的「原路径」列过去写死为 `无。`，而 `acf archive sync` 的渲染器从归档文件的 ARCHIVE RECORD 标记恢复真实原路径（`active/Current_Task.md` / `active/Task_Plan.md`）。两侧不同源，导致**每执行一次归档，生成块立刻与归档文件不一致**，`acf doctor` 随即报两条 archive drift。现在归档写入传入真实原路径，与渲染同源；Workstream 归档本来就传真实路径，行为不变。
- `doctor` 的 archive 告警证据精准化：`archive_index_missing_workstream` 与 `archive_index_generated_block_out_of_sync` 的 evidence 过去把所有索引行（本仓库 Workstream 20 条、Task/Plan 44 条）逐条列成“should include”，与实际只差几行的事实不符，容易误导是否可安全 repair 的判断。现在只列「应然行集合 − 实然行集合」的真实差集，并区分「缺失/变更」与「索引行已无归档文件支撑」；纯排序或格式差异退化为一条通用 evidence。判定条件、`repair_mode=safe_fix`、`safe_to_apply` 与建议动作均不变。
- 兼容性：生成块之外的内容，以及历史上写入的 5 列旧行，仍保留 `无。` 兜底语义，不被本次修复改写。
- 回归：新增 5 项测试（Task/Plan 归档后索引行记录真实原路径；doctor evidence 只列缺失的 Task/Plan 行、只列缺失的 Workstream 行、排序漂移退化为通用 evidence）；既有 `archive` 14 项与 `doctor` 49 项全绿，命令树快照零漂移（未改 CLI 参数面）。

## v0.0.3.100 — 2026-09-23

### Agent-first takeover of ownerless dirty WIP（v0.0.3.99 的不可变重发）

- 本版本的全部功能内容与 `v0.0.3.99`（commit `5a24ce3`）完全一致：`acf continuation workspace review-handoff` 审查包、`claim --handoff-review-file` 原子接管、`continuation doctor` 的 `workspace_handoff_review_required` 原因码与 `handoff_reviewable` 审查摘要、generated prompt 的继承 WIP 高显著提示，以及新增 `ai_context_framework/continuation_handoff_review.py` 模型层与 `commands/continuation_handoff_review.py`、`commands/continuation_journal.py`、`commands/continuation_setup.py` 三个命令适配器的模块拆分。对外 CLI 契约仍只新增上述两条路径（命令树快照重生成可证）。
- 为什么需要 `.100`：`v0.0.3.99` 的 release workflow #41 在 publish 前必需门禁 `Tests (windows-latest, Python 3.12)` 的 Unit tests 步骤失败（22m33s），`Build, verify, and publish` 未运行，**PyPI 从未产生 0.0.3.99**。同一 commit 在同一分钟触发的 master push CI（run 35773751779）中，同一 Windows 3.12 作业成功（24m15s），ubuntu 两个 Python 版本与 windows 3.10 也全部成功；本机 Windows + Python 3.12 复跑新增的 29 项接管测试（73s）全绿，并以两个并发实例压测 `tests/test_worktree_resilient_merge.py`（各 19 项、各约 490s）也全绿。据此判定为 Windows 上 worktree 关闭时临时目录被刚终止进程瞬时占用的既有偶发噪声，不是本次改动引入的回归。
- tag 不可变：`v0.0.3.99` 保留为历史失败 release tag（与 `v0.0.3.93`、`v0.0.3.94` 同类），不删除、不改写，也不通过重建同名 tag 重新发布；本版本以新的不可变 tag `v0.0.3.100` 发布。
- 发布状态：不可变 tag `v0.0.3.100` 指向 `99f49fd`；release workflow #42 先复用 `ci.yml` 作为 publish 前必需门禁（tests：ubuntu/windows × Python 3.10/3.12 与 package smoke：ubuntu/windows 共 6 项作业全绿），`Build, verify, and publish` 作业 success；PyPI `latest=0.0.3.100`（wheel `a649f87c…34461`、sdist `0b667af6…ce84`）；Windows 全局安装经 `scripts/update_acf.ps1` 升级并验证 `acf v0.0.3.100`、`Get-Command acf` 解析到 `uv tool bin` 下的 `acf.cmd`、同目录无 `acf.exe`，且全局安装的 `acf continuation workspace review-handoff --help` 可用。

## v0.0.3.99 — 2026-09-23

### Agent-first takeover of ownerless dirty WIP

- 新增 `acf continuation workspace review-handoff`：ownerless graceful handoff 后，当已记录的 task-owned WIP 在无人持锁期间发生漂移且仍值得保留时，只读生成按当前 Git HEAD 与逐路径 status/digest 绑定的审查包，并把可编辑决策草稿写到 `--draft-file`（必须在项目工作区之外）。审查包按目录、原 write intent、文件状态与变更类型分组，支持 `--page` / `--page-size` 分页；每个 drift path 需要四种决策之一：`inherit_for_triage`、`preserve_external`、`semantic_clean`、`block`，且所有 drift path 必须恰好出现一次。该命令不修改、提交、stash、revert 或删除任何工作区文件，也不取得 ownership。
- 新增 `acf continuation claim --handoff-review-file`：在同一 state lock 内重读 Git snapshot 并重算 observation digest，通过后一次性应用决策、写入 `last_handoff_takeover.json` 审计 receipt、推进 generation 并创建 lease/owner context；中间不留被抢先 claim 的窗口。digest 失配、runner 不一致、继承路径越出 Workstream direct write scope、external 路径与 scope/intent 重叠、clean 路径仍 dirty、决策未精确解释全部 conflict、HEAD 漂移未显式接受或存在 unresolved effect 都 fail-closed（`workspace_handoff_review_stale` / `_runner_mismatch` / `_scope_conflict` / `_conflict_mismatch` / `_head_unaccepted` / `_effects_unresolved` 等），不建 lease、不部分更新 workspace，并随事务回滚 receipt 文件。
- `continuation doctor` 在漂移全部可解释为 `task_owned_handoff_drift` 时追加稳定原因码 `workspace_handoff_review_required`，并在 `workspace` 段落暴露 `handoff_reviewable`、`review_path_count`、`review_paths`、`source_generation` 与 `observation_digest`，配合指向审查与接管命令的 `next_actions`。默认阻塞语义不变，未新增宽泛 `--force`。
- 接管结果返回 `handoff_takeover`（`accepted_for_triage`、`required_initial_action=triage_inherited_wip` 与 inherited/preserved/cleaned 路径），generated prompt 在新 generation 第一次有效 checkpoint 前保持高显著提示：本轮继承了上一 generation 的未提交 WIP，已确认值得保留但尚未证明正确或完成，请先检查、测试并决定继续、修改、拆分、撤销或删除。接管只表示"值得保留"，不表示内容正确。
- 模块拆分以遵守 agent-friendly 体积上限：新增 `ai_context_framework/continuation_handoff_review.py` 模型层与 `commands/continuation_handoff_review.py`、`commands/continuation_journal.py`、`commands/continuation_setup.py` 三个命令适配器；对外 CLI 契约仅新增上述命令，其余命令零漂移（命令树快照重生成可证）。
- 回归：新增 `tests/test_continuation_handoff_takeover.py` 29 项（成功路径、11 类 fail-closed 与 4 项既有路径回归），continuation CLI 135 项与其余批次全绿；`check template`、`check docs/ai --strict`、升级矩阵与隔离安装门禁通过。

## v0.0.3.98 — 2026-09-22

### MIT / PEP 639 license metadata and release closure

- 新增 PEP 639 许可元数据：`license = "MIT"` 与 `license-files = ["LICENSE"]`。构建产物现在确定地携带许可：wheel METADATA 输出 `License-Expression: MIT`，wheel 内含 `*.dist-info/licenses/LICENSE`，sdist 顶层含 `LICENSE`。
- `[build-system] requires` 从 `setuptools>=61` 抬到 `setuptools>=77.0.3`（首个实现 PEP 639 的下限）。构建不再依赖 setuptools 对 license 的自动探测，`uv build` 就地改写 egg-info 的非确定性被消除。
- `MANIFEST.in` 显式 `include LICENSE`，sdist 收录确定化。
- 新增 `tests/test_release_license_metadata.py`：四项确定性回归——pyproject 的 PEP 639 字段与 setuptools 下限、egg-info 的 `License-Expression` / `License-File` / SOURCES 行、实际构建的 wheel METADATA、wheel 与 sdist 的 LICENSE 收录。
- 修正 v0.0.3.97 的发布事实陈述：`.97` 已完成 PyPI 发布（release workflow #39，attempt 2 / success）与全局安装闭合，但其 wheel/sdist 均不含 LICENSE、METADATA 也没有任何 License 字段，因为 tag `33163fc8` 早于 LICENSE 落地提交 `155480b`。`.98` 是许可完整的发布版本。
- 发布状态：不可变 tag `v0.0.3.98` 指向 `1b115ed`（CI #70 六项作业全绿）；release workflow #40 先复用 `ci.yml` 作为 publish 前必需门禁（6 项作业全绿），再经 Trusted Publishing 发布，PyPI `latest=0.0.3.98`（wheel `8272a986…05c7`、sdist `85743329…ead6`，摘要与 PyPI `digests.sha256` 一致，wheel 含 `dist-info/licenses/LICENSE`、sdist 含顶层 `LICENSE`、METADATA 含 `License-Expression: MIT`）；全局安装经 `scripts/update_acf.ps1` 更新并验证 `acf v0.0.3.98`、`acf clock now` 与 `acf clock now --json` 正常。

## v0.0.3.97 — 2026-09-20

### Runtime debt closure and minute-level clock

- 新增 `acf clock now`：以纯函数命令输出分钟级本地时间 `YYYY-MM-DD HH:MM`，供上下文里的「上次更新 / 上次修改」等时间字段引用，不再手写格式；不依赖上下文目录、不读写任何文件，支持 `--json`（含 `datetime` / `date` / `time` / `utc_offset` / `iso_local` / `utc` 与标准契约字段）。
- 修复 `scripts/worktree_release_smoke.py` 的运行态污染缺口：该脚本此前完全继承调用者环境且结束即删除临时仓库，会在真实用户运行态留下指向已删除路径的孤儿 project namespace；现在每次运行都注入隔离 `ACF_HOME`，并新增「每个 `subprocess.run` 都必须转发隔离 env」与「子进程实际收到隔离 env」两项确定性回归。一次性全链路证据：脚本 `ok=true`、真实 `<ACF_HOME>/projects` 命名空间集合 created=[] / removed=[]。
- 校准 `docs/ai/reference/Top_Level_Implementation_Gap.md` 六域矩阵中与代码、CHANGELOG、workflow 事实矛盾的行：第 4 域运行态隔离（已实现，v0.0.3.93 落地）与跨项目 open issue 计数（4 -> 3）、第 5 域 CI（已实现：checkout 与 setup-uv 固定不可变 SHA、双 OS 矩阵含 Windows package smoke、publish 前必需 CI 门禁）、版本收敛与发布闭合（v0.0.3.96 事实）、第 3 域命令树快照路径数（210 -> 212）。
- 新增命令带来**有意**的命令树快照变更：新增 `acf clock` 与 `acf clock now` 两条路径，其余 210 条路径零漂移；对外 JSON 契约、退出码与既有命令行为不变。
- 发布状态：版本收敛与 CHANGELOG 已完成；不可变 tag `v0.0.3.97` 已推送并触发 release workflow。经账户所有者在 Actions 页面确认，verify 门禁全部 6 个作业（tests：ubuntu/windows × Python 3.10/3.12；package smoke：ubuntu/windows）全部通过；publish 作业未启动的唯一原因是 GitHub 账户计费问题（"recent account payments have failed or your spending limit needs to be increased"），不是代码、制品或打包问题（发行包已本地实证包含新模块 `commands/clock.py`）。由账户所有者在 Billing & plans 处置后 Re-run failed jobs 即可发布，无需 bump 版本。诊断过程中本地补跑 continuation 155 项、worktree 109 项，仅出现一次可自愈的 `worktree_close_timeout` 偶发噪声。

## v0.0.3.96 — 2026-09-19

### Runtime global-injection decoupling

- 内部重构：把 ACF CLI 的 runtime 全局注入替换为显式组合契约，对 CLI 命令、参数、JSON、退出码与 help 文本**零影响**（命令树 210 条路径快照零漂移为证）。决策依据见 `docs/ai/decisions/ADR-0007.md`。
- `runtime_parts/*` 改为用模块级 `__acf_exports__` 显式声明导出，安装期对「未声明导出、声明缺失、同名不同对象」一律 fail-closed；`commands/workstream.py` 的 per-call `_bind` 改为显式 RuntimeContext。
- `runtime.build_parser()` 不再内联任何命令组，改为 31 处 `register_*_parser` 组合；命令组注册与其命令模块同置，超出可审阅规模的组使用独立 `*_parsers` 模块。`ai_context_framework/runtime.py` 从 1988 行降到 838 行。
- 顶层 `acf.py` 不再写 runtime 私有全局或调用私有同步函数：新增公开入口 `runtime.set_root(root)`，shim 只在自身 `ROOT` 与 `runtime.ROOT` 实际不同时同步。
- 新增两道契约护栏：`tests/test_cli_surface_snapshot.py`（命令树形状快照）与 `scripts/runtime_export_audit.py`（导出表/消费者注入/动态访问缺口审计，dunder 协议属性不计为缺口）。
- 共享 argparse helper 与领域常量移到叶子模块 `ai_context_framework/cli_arguments.py` 与 `ai_context_framework/constants.py`，命令模块不再为取得 helper 而反向依赖 runtime。
- 同步 `docs/ai/reference/Architecture.md`（新增「runtime 组合契约」章节）与六域 Gap Matrix；顺带修复 `README.md` 缺失的 `GlobalOnly` 术语（既有文档与验收断言漂移）。
- 发布状态：已取得授权并完成发布闭合。不可变 tag `v0.0.3.96` 指向 `01f2dd8`；release workflow 以 CI（含 Windows package smoke）为必需门禁后发布到 PyPI（`latest=0.0.3.96`）；全局安装经 `scripts/update_acf.ps1` 更新并验证 `acf v0.0.3.96`（canonical `acf.cmd`）。

## v0.0.3.95 — 2026-09-19

### Windows CI release-gate fixes

- 修复 Windows hosted runner 的发布门禁失败：`tests/test_install_scripts.py` 改为按文件身份（`samefile`）校验 `acf.cmd` 调用的工具 Python，不再比较裸路径字符串；安装脚本写入规范长路径的产品行为不变。
- 修复 `tests/test_worktree_resilient_merge.py` 的两个 overlap 竞态用例：测试临时根改用规范路径，并改用文件身份而不是路径字符串判断注入点，使 Windows 8.3 短路径别名（`RUNNER~1` vs `runneradmin`）不再让竞态注入静默失效——此前该用例在 runner 上会空跑，把一个本应被阻断的合并误判为通过。
- 修复 `tests/test_continuation_execution.py` 的 `tearDown`：对被已终止进程短暂占用句柄的临时目录做有界重试（15 秒上限），真实泄漏仍会失败；受监督子进程的终止断言保持不变。
- 以上都是既有 Windows-only 测试夹具缺陷，不是产品行为变更：`v0.0.3.93` 与 `v0.0.3.94` 的发布 run 都因为它们失败（同一 run 的 Ubuntu 作业与两项 package smoke 均通过）。本版本以新的不可变版本号重新发布，不改写既有 tag。

## v0.0.3.94 — 2026-09-18

### Release closure and worktree retire narrow path

- 新增 `acf worktree retire`：为「必要提交已由 reviewed cherry-pick 等保存在别处、但分支因无关历史而刻意不可合并」的已登记 worktree 提供受控退役。默认只输出计划，`--apply` 才执行；退役要求显式 `--disposition curated_handoff` 与非空 `--evidence-ref`，只移除 worktree 工作目录与本地 registry 记录，**永不删除分支或 Git 引用**，也不提供删除分支的开关。
- `retire` 与 `close` 严格分离：`acf worktree close` 的 merged-only 语义与 `branch_not_merged` 硬门完全不变；分支其实已是 primary ancestor 时 `retire` 返回 `worktree_retire_branch_already_merged` 并提示改用 `close`。`retire` 复用既有 lifecycle 锁与 operation journal（`command=worktree.retire`），持久化 disposition、evidence、退役时分支 HEAD 与 primary HEAD 快照，支持同一 operation ID resume 与 `already_retired` 幂等。
- 失败一律 fail-closed 并返回稳定错误码：`worktree_not_registered`、`worktree_dirty`、`artifact_handoff_required`、`worktree_retire_evidence_required`、`worktree_retire_disposition_unsupported`、`worktree_retire_branch_already_merged`，以及既有的 `workstream_human_approval_required` / `workstream_closeout_denied`。
- 同步更新 `docs/Worktree_Lifecycle.md`、项目与模板 `System_Manual.md`、`docs/Automation.md`、`README.md` 与六域 Gap Matrix；新增 `tests/test_worktree_retire.py` 覆盖可退役、各类拒绝、幂等、journal 证据与 `close` 行为不变。
- 发布链状态记录：`v0.0.3.93` tag 已推送到远端且指向 master HEAD，但 PyPI 上仍无该版本；本地制品复现（wheel + sdist 隔离安装）证明失败不在代码与制品层。本版本作为新的不可变版本发布，不改写既有 tag。

## v0.0.3.93 — 2026-09-18

### Post-0.0.3.92 stabilization and product health

- 新增 `acf log gc`：默认干跑报告孤儿 usage-log namespace（记录的项目根已不存在、无 continuation / closeout 状态、命名像 synthetic / smoke / temp 且超过保留期），只有 `--apply` 才删除并写出不含凭据的 receipt；仍可解析到真实项目的 namespace 永不删除。首次对真实用户运行态执行后移除 413 个孤儿 namespace、保留 138 个。
- 最小 smoke runner 现在为每个场景强制隔离 `ACF_HOME`，不再向真实用户运行态写入临时项目日志；新增「运行前后真实 `ACF_HOME` 目录集合不变」回归。
- 新增独立于 continuation 的产品 issue 生命周期：`acf log issue list|show|resolve|supersede|reject|reopen` 维护用户级 append-only 台账 `<ACF_HOME>/issues/ledger.jsonl`，`acf log issues` 叠加台账处置并新增分页（`--offset`）、`--summary-only`、`--include-paths` 与 summary 计数。首轮 triage 把 9 条 open 收口为 3 resolved / 1 superseded / 2 rejected / 4 open。
- 权威文档收敛：`docs/Automation.md` 拆分为「当前有效自动化合同」与「历史演进说明」，不再把已归档 WS012 当作 issue owner、不再要求运行已退役的 Observer narrative 命令，并修正过期的 Trusted Publishing 表述；`active/Context.md` 收敛为渐进式披露结构，移除机器绝对路径、固定版本数字与已被 ADR 覆盖的整段设计；WS013 详细计划归档到 `archive/plans/`。
- 新增 `decisions/ADR-0006`：正式定义 ACF Core 与可选 Operations 控制面的边界与硬约束。
- 新增 `scripts/continuation_owner_fixture.py`：隔离验证 owner-context 传输（`assert-owner` / `progress` / `release --handoff`），真实网页工具链复测记录为待执行验收项。
- CI 收口：`actions/checkout` 固定到不可变 commit SHA；`ci.yml` 暴露 `workflow_call`，发布 workflow 复用同一套必需 CI（含 Windows package smoke）后才允许 publish。

## v0.0.3.92 — 2026-09-17

### Project Observer retirement

- ACF 核心不再包含 Project Observer 产品能力：Observer snapshot / history / semantic / glossary / narrative runtime、Target Registry 与 expected-target recovery、target projection、semantic-review / presentation / transient-patch 生命周期、Dashboard / HTML renderer 与 Observer-owned output 合同全部移除，对应实现模块、专项测试、smoke 场景和 release gate 依赖一并删除。
- `acf observer` 保留为无副作用退役入口：不导入旧实现、不读取或写入 Observer runtime、不创建目录、不删除用户数据；任何旧形式（含旧子命令与位置参数）都稳定返回 `observer_retired` 与 `changed_files: []`，并提示改用 `acf status`、`acf workstream dashboard` 或 `acf continuation doctor`。
- `automation_prompt_execution_contract` 不再携带 `production_observer_scheduler_wrapper`、`observer_semantic_review`、`observer_execution_evidence` 与 `presentation_maintenance` 子树；Writer scheduler / runtime 契约键与行为不变，但 `acf continuation prompt --json` 不再携带 Observer 合同上下文。
- 升级不会自动删除其他机器或项目的用户级 Observer 数据（`~/.acf/projects/*/observer/`）；历史发布记录、CHANGELOG 既有条目与 `docs/ai/archive/` 中的 Observer 事实保留不变。
- 当前产品文档不再把 Observer 列为现有能力：README、`docs/Automation.md`、项目与模板 System Manual 已同步退役口径与替代命令。

## v0.0.3.91 — 2026-09-16

### Binding-first owner-context contract

- 将 owner-protected continuation 的公共校验合同明确为 binding-first：handle 的文件系统边界、schema、workspace/task/runner 绑定以及 lease identity / credential possession 失败统一返回 `owner_context_binding_mismatch`，不向公共边界暴露 `owner_context_invalid`、`lease_mismatch` 或 `fence_token_*` 深层错误码；独立的 generation fencing 状态错误保持原有合同。
- 修正 POSIX 与 Windows 对 capability payload 篡改的回归夹具差异，并补充跨平台一致性覆盖；不改变 credential non-transit、constant-time verifier、generation fencing 或 fail-closed 认证强度。

## v0.0.3.90 — 2026-09-16

### Continuation sensitive-interface hardening

- 定义模型/平台无关的 Sensitive Data / Credential Transport Contract：reusable credential 不进入公共 argv、JSON、generated prompt、usage log、generic diagnostics、child argv 或普通 durable state；UUID、Git SHA、deterministic digest、generation 与普通 external job id 不因高熵外观被误判为秘密。
- Continuation owner transport 目标接口改为本地 `owner_context.handle` capability：handle 绑定 workspace/task/lease/generation/credential，canonical lease 仍只保存不可逆 verifier；缺失、错绑定、stale generation 或 credential 不匹配 fail-closed，delivery 必须先于 fresh owner commit。旧 raw-secret/token-file transport 不作为泄露兼容旁路。
- owner-protected parser 只保留 `--owner-file` 与业务参数，不再暴露 `--fence-token`、`--lease-id`、`--generation`；旧 token-file 环境变量不再是认证入口。pre-.90 active owner 可用显式本地 `owner migrate-legacy-token-file` 在不改变 lease/generation/runner 的前提下验证并迁移，旧文件无法安全退休时回滚新 capability。
- Continuation 公共输出统一移除 ACF reusable credential / auth verifier，并对明确 credential-like 文本做防御性 redaction。`continuation execution run` 不再回显完整 child argv，对明确 credential-bearing argv fail-closed，并在 bounded stdout/stderr 返回前做 credential-like redaction；普通 parent environment 仍为业务兼容继承，因此该边界是 credential containment 而不是通用 sandbox。

## v0.0.3.89 — 2026-09-12

### Agent-first Project Observer Beta

- Production Observer 的机器合同升级为 Agent-first v2：保留 existing-checkout、`read broad / write narrow / control none`、truthful run history、Production anti-masking 与 project/target extension slot，但不再把 Target Registry、semantic-review、Map Review、`primary_visualization` 或 fixed renderer 作为页面生成前置。Agent 可从当前授权的一手资料自主选择展示对象，并直接维护 Observer-owned HTML/CSS/SVG/JS；未知、冲突和证据不足继续 fail-visible。
- Target Registry、semantic-review / presentation lifecycle、transient patch 与 legacy deterministic renderer 继续可用于兼容旧派生状态，但全部降为显式 optional helper。旧 helper 被调用时原有 revision/fingerprint/evidence、optimistic concurrency、foreign-project non-interference 与 fail-closed 规则不变；legacy snapshot/render 不得覆盖 Agent-owned 稳定入口。
- WS012 已用真实 ACF/WS012 authority 生成首份不依赖 ACF renderer/schema 的 Agent-authored candidate 页面，并将 Beta 前人工迁移包固化到正式计划：Beta/global install 后，用户逐个保留现有 ACF/FCC/AStockT_AI Production Observer 的 Project/access/output/safety 块，只替换旧固定 renderer 主体；不得改变 schedule/timezone/enabled/任务 identity。提示包准备不冒充平台任务已经迁移。
- Writer continuation ownership、physical-execution/effect fencing、Git safety 与 Maintenance/Production anti-masking 边界没有因 Observer 大减法而放宽；`.88` 已完成 release/global install 的事实保持历史终态，不重放旧 effect。

## v0.0.3.88 — 2026-09-08

### Same-activation stale-owner takeover

- 新增 `acf continuation coordination wait`（alias `await`）：对已持久化 generation-bound challenge 做单次 tool-backed blocking observation，等待 `owner_active | owner_released | timeout`，等待边界完全来自 challenge 自身 `deadline_at`，不依赖 Scheduled Agent 纯 idle，也不把当前 10 分钟窗口固化成执行预算。wait 永不授予 ownership；timeout 后仍须 fresh evidence + formal reconcile/recover，并在当前 activation 仍存活时继续项目工作。
- generated `continuation prompt --json` / `execution_policy` 明确暴露 `stale_owner_wait_is_tool_backed=true`、`challenge_pending_is_session_end_reason=false`、`pure_idle_wait_required=false`、`coordination_wait_grants_ownership=false` 与 same-activation recovery contract，避免 Agent 发起 challenge 后主动结束本轮、平白等待下一次 scheduler wake。

### v0.0.3.87 release regression fixes

- 修复 POSIX/Python argparse 对 `continuation execution run ... -- <child argv>` 中 child flags 的误解析，literal `--` 之后的命令尾在顶层 parser 前即被原样分离；同时收紧极短 child 的 process-identity race，只对已启动且可能瞬时退出的同一 child 做 0.5 秒 bounded terminal observation。
- supervised physical execution 在取得 durable process identity、把 effect 切换为 `active` 后会立即记录一次 owner keepalive，再进入周期 heartbeat/renew；这样即使高负载 runner 上 process identity 捕获占用了短 child 的大部分生命周期，也不会把“第一次 liveness 刷新”拖到 terminal handling。
- supervised child/descendants 默认不继承父 owner 的 `ACF_CONTINUATION_FENCE_TOKEN_FILE` handle；父 supervisor 仍保留该 credential 用于 heartbeat/renew/terminalize。这样 child 内部的普通 ACF claim/recover、测试或子进程不能无意读取或覆盖父 owner 的 fence-token file，避免父 supervisor 后续因 credential handle 被污染而 `fence_token_mismatch`。该隔离仅针对 continuation owner credential，不扩展为通用环境 sandbox。
- 修复 Python 3.10 Observer nested f-string 兼容性，并把 Windows install/Observer 路径断言改成 filesystem identity (`samefile`) 而不是易受路径大小写/规范化影响的字符串 equality；这些是 `.87` publish 前跨平台 CI 暴露的已确认 regressions。
- 将 continuation workspace/configure 的纯 argparse 注册拆到无状态 `continuation_workspace_parsers.py`，主 command adapter 从 2019 行降到 1857 行，继续满足包内模块 `<=2000` 行的 agent-reviewability Gate；状态语义、JSON contract 与命令路径不变。

### Continuation ownerless handoff reconciliation

- 新增 `acf continuation workspace reconcile-handoff`，用于 graceful running handoff 后一个窄且证据绑定的 provenance deadlock：如果已记录的 task-owned WIP 在 owner 释放后被已审阅 closeout/commit/cleanup 确定性恢复为 semantic-clean，新的 ownerless 命令可以显式收口该 cleanup、更新 workspace baseline 并写 `last_workspace_reconcile.json` 审计 receipt，使后续 `doctor`/claim 不再因 `task_owned_handoff_drift` 永久自锁。
- 该恢复路径不放宽默认 fail-closed：只接受 lease absent、latest round=`released_to_running_handoff`、无 unresolved effects、workspace/handoff generation 一致、原 task-owned + retained intent、当前 semantic-clean 且精确解释全部 handoff conflict 的 path；仍 dirty 的改写、active/expired owner、普通 release、未知 conflict 或 effect ambiguity 都拒绝。若 reviewed closeout 同时推进 Git HEAD，还必须显式传入与当前 HEAD 精确一致的 `--accept-head`，避免借 cleanup 顺带吞掉未知 commit。命令本身不授予 ownership、不执行 recover。

## v0.0.3.87 — 2026-09-07

### Continuation physical-execution liveness

- 新增 `acf continuation execution run`：对可能跨 stale window 的确定性本地命令先占用 generation-bound deterministic effect identity，再记录精确 `PID + process-start identity`，在同一子进程真实存活期间自动 heartbeat/按需 renew，并在退出后把 effect terminalize 为 completed/failed；这样长时间 release/test/build 不再因为调用方正阻塞等待同一物理进程而被下一次 scheduler wake 误判为 abandoned owner。
- physical liveness 继续 fail-closed：PID reuse、dead/zombie、unverifiable process、generation 不匹配、expired lease 或 stale/伪造 effect label 都不能阻止合法 recovery；`pause` 在 child 已启动后不会强杀该进程，而是在同一 child terminal 后返回 `pause_pending`，保留既有 pause/release 语义。该修复不通过放大 stale/TTL 来掩盖问题，也不引入 daemon、数据库或第二套 scheduler。

### Scheduled Writer graceful handoff and overconstraint reduction

- 新增 authenticated `acf continuation release --handoff`：genuine safe session end 可以在持久化准确 progress/next_action/evidence 后结束当前 round、释放 lease/owner，同时保持 long-lived continuation `status=running`；下一 activation 只有看到明确 `released_to_running_handoff` durable marker 才能把 ownerless running mission 视为可 claim，避免故意留下未来会 stale 的 ghost owner，同时保持 fail-closed ownership provenance。
- generated continuation contract 现在明确要求控制面检查与 evidence-backed risk 成比例，优先最便宜、确定且可审计的安全 continuation；wall-clock/liveness timing 只作诊断，active lease、历史异常 generation、task-owned dirty、scheduler wake、checkpoint/test/commit/Gate 或单 blocked lane 都不是独立 stop signal。`execution_observability` 分离 bootstrap/control-plane、project work、physical execution、graceful handoff、abnormal/incomplete termination 与 recovery overhead，telemetry 不形成固定 work quota；verified-live physical execution 仍严格禁止 duplicate。

## v0.0.3.86 — 2026-09-04

### ACF_HOME destructive-target protection

- `acf init` 与 `acf simplify --force` 现在在 destructive replacement 既有 target 前执行 `ACF_HOME` overlap fail-closed 检查：target 等于、位于或包含当前 runtime tree 时返回 `acf_home_target_protected`，阻止删除 continuation、Observer、closeout authorization 或 usage-log state；普通非破坏性 target 行为保持原语义，避免为事故 containment 无必要扩大限制。
- 该保护是 2026-09-03 跨多个真实 Workstream 暴露的 user-level ACF state-loss incident 的 containment hardening。隔离复现已证明旧稳定版允许 active `ACF_HOME` 成为 destructive replacement target，而本版本会 fail-closed；现场证据仍不能证明约 10:30 +08:00 的具体 deleting process，因此不把该 primitive 冒充未取证的实际 actor。

### Canonical Windows source isolation

- canonical Windows `acf.cmd` 现在通过 uv-tool 自身 Python 的 isolated mode 执行 `-I -m acf`，不再把调用方当前目录加入模块解析优先路径；因此从 ACF 源码 worktree、普通项目目录或 `%TEMP%` 调用同一个 installed launcher，都不会被 checkout-local `acf.py` / `ai_context_framework` 源码影子替换。
- install/update fake-uv 回归同步验证 `-I` launcher、`acf.exe` 移除、`Get-Command acf` canonical 解析与 `--version` 调用，保持 `.cmd` 只负责启动、不复制产品逻辑的边界。

### Continuation post-loss workspace recovery

- fenced recovery owner 在 durable evidence、明确 reason 与 Workstream direct write scope 都成立时，可以把当前 exact `baseline_external` 中经审阅确认属于本 continuation task 的 surviving WIP 显式 reclassify 为 `task_owned`；该窄路径解决 user-level continuation state 丢失/重建后，真实任务产出被永久保护成 external baseline、无法继续维护的 recovery dead-end。
- reclassification 仍 fail-closed：已有 conflict、非 reviewable path、scope 越界、缺 evidence 或来源不确定时均拒绝；普通 external baseline 不会被自动接管，也不放宽 ownerless handoff / digest drift / generation fencing。

## v0.0.3.85 — 2026-09-02

### Continuation fenced credential transport

- 新增 `ACF_CONTINUATION_FENCE_TOKEN_FILE` 非明文命令行传递路径：在 `claim` / `recover` 前设置调用方控制的临时文件后，ACF 会在提交新 generation/lease 之前把新 fence token 写入该文件，并在 JSON 中返回 `fence_token=null` 与非敏感 file-transport metadata；后续 fenced owner 命令在省略 `--fence-token` 时从同一文件读取 credential。
- raw `--fence-token` 继续兼容；token file 缺失、非普通文件、为空、超出容量或不可读写时 fail-closed，错误不回显 credential。token file 不写入 canonical continuation state，`~/.acf` 仍只保存 hash；generated prompt、README、Automation 和项目/模板 System Manual 同步引导 credential-redacting scheduler 使用 temp file 并在 release 后清理。
- 新增 claim/assert-owner/heartbeat/workspace-intent/checkpoint/release 与 challenge-backed recover 的真实 file-transport 回归，验证 raw token 不进入 JSON/canonical state 且 recovered owner 可直接继续 authenticated heartbeat。

### Canonical Windows command shim

- Windows `scripts/install_acf.ps1` / `scripts/update_acf.ps1` 在 uv tool mutation 完成后生成 canonical `acf.cmd`，通过该 tool environment 自己的 Python 执行 `-m acf`，随后删除同目录 uv 自动生成的 `acf.exe`，机械避免常见 `PATHEXT` 中 `.EXE` 抢先于 `.CMD`；CMD shim 不复制业务逻辑，也不引入 binary signing/certificate 子系统。
- tool bin 已在 PATH 时，安装/更新脚本要求 `Get-Command acf` 的第一 application 解析为新 `acf.cmd`；fake-uv Windows regression 同时覆盖 install/update、shim 内容、`acf.exe` 移除、`Get-Command` 解析和经 CMD shim 的 `--version` 调用。裸 `uv tool install/upgrade` 仍可作为 bootstrap/debug，但会重新生成 `acf.exe`，正式 Windows installed-state 需要脚本再次 canonicalize。

### Workstream closeout authorization

- 新增用户级 `acf workstream authorization status|list|policy-set|approve|revoke`：把 durable scoped `auto|manual|deny` closeout policy 与具体 Workstream 的 explicit approval evidence 分离，记录 project/Workstream scope、action、authority/evidence、revision/fingerprint、expiry、supersession 与 revocation。更窄、更新的 policy 优先，WS-specific manual/deny 可以覆盖 broad auto；approval 只对一个 Workstream/action/current material authority fingerprint 有效，不能跨 action 或 Workstream 转移。
- `ready / merge / done / archive` 与 worktree merge/close 路径统一经过同一个 resolver，并稳定返回 `auto_authorized | human_approved | approval_required | denied`；裸 `--human-approved` 保留为兼容 assertion，但不能创建批准证据或绕过 Gate。material Workstream authority 改变会使旧 approval stale，Activity Log 追加不会；authorization ledger 保存在用户级 ACF_HOME，不写项目 Git。
- `merge` approval 对同一次 deterministic `ReadyToMerge -> Merging` closeout phase 保持有效：`merge-start` 自身写入的状态与 `当前发现` 不会迫使用户为同一次 merge 重复批准，但 goal/scope/merge request/evidence 等其他 material authority 变化仍会使 approval stale；这样 lifecycle command 与随后 worktree merge 的二次 resolver 检查可以复用同一份明确批准证据，而不会形成双批准死锁。
- ledger load 增加 fail-closed 语义校验：revision/event history、policy action/scope、authority/evidence、supersession/revocation target、approval action/fingerprint 等任何语义损坏或未知 schema 都拒绝继续投影 authority，避免 malformed/tampered JSON 通过偶发异常或宽松投影扩大权限。回归覆盖 broad auto、manual override、deny、non-transfer、stale approval、revoked/superseded、unknown schema/tampered ledger，以及 ready/merge/done/archive CLI/worktree closeout bypass。

### Project Observer V2 and operational dogfood hardening

- Observer V2 新增显式 Target Registry、target-local tabs/run history、条件化 Project Overview，以及 semantic review / one-shot review / durable presentation rule / transient patch 生命周期；Project Narrative、Architecture Map、Milestone Flow 与 target presentation 均保留 source fingerprint、revision、stale/current 与审计历史，避免 derived presentation 被旧 authority 静默复活。
- real-project dogfood 将 target-local `presentation-status` / `semantic-review-apply` 从 full-project snapshot 放大读取改为 bounded、fail-visible 的 target-scoped projection；Windows worker 启动与 cleanup 纳入同一 deadline，并通过可精确终止的 process tree 保证 timeout/session terminality，避免 scheduler 遗留 orphan descendant 或重复 side effect。
- 隔离 candidate `ACF_HOME` 时可显式使用 `ACF_OBSERVER_CONTINUATION_READ_HOME` 只读 canonical continuation evidence：Target Registry / presentation runtime 继续写隔离 home，Writer generation/stage/liveness/effect-risk 则来自真实 stable continuation state；非法 override fail-visible，canonical read home 不被创建、迁移或改写。
- scheduler / Prompt Execution contract 增加 blocked-lane active-alternative-search 语义：已确认的 unchanged failed action 不允许机械重放，但长期 Maintenance 仍必须主动审计 root-cause、adjacent gap、validation/evidence、accessible target dogfood 与 release preparation 等安全替代 lane；checkpoint/commit/Gate 继续只是 persistence/validation evidence，而不是默认 stop signal。

## v0.0.3.84 — 2026-08-26

### Continuation directive lifecycle hardening

- `acf continuation directive` 增加 `lifetime=transient|durable|unspecified` 与 `withdraw`；状态扩展为 `pending / adopted / resolved / superseded / withdrawn`。resolve 明确表示完成，withdraw 表示用户或更高 authority 明确取消，supersede 表示同一 active requirement 被新版本替换，resolved 历史不得重新打开。
- durable/transient directive 的 `adopt` 必须携带 durable evidence；持久 requirement / constraint / priority / plan change 必须先同步到正确 Markdown PLAN / Workstream / Rules / Task authority，再 evidence-backed adopt。transient one-shot 可在证据充分时直接 `pending -> resolved`，不为形式制造无意义 adopt。
- generated continuation prompt/`execution_policy` 增加 consumed-directive disposition obligation；claim/heartbeat/renew 继续用 revision/digest 发现 live steering，并额外暴露 pending/adopted/active count、current journal pressure、archive audit。非 Writer owner 可代表新用户 authority 执行 add/supersede，但不会因此获得 writer lease/generation/fence/workspace write authority。
- `continuation doctor --json` 增加纯机械 directive hygiene：stale adopted、stale high-priority pending、durable adoption evidence 缺失、active-count pressure 与 event/byte rollover pressure；doctor 不按年龄自动 resolve/withdraw/supersede，也不推断自然语言 requirement 已完成。
- 新增 crash-safe terminal directive rollover：current journal 达到 soft event/byte pressure 时，可把任意完整 `resolved|superseded|withdrawn` directive event chains 移入 `directives.archive.NNNNNN.json`，即使其 revision 与更早的 pending/adopted authority 交错也不会被 active 前缀永久阻塞。current journal 保留稀疏但全局单调的 revision；archive + current 必须无 revision gap，exact crash-window duplicate 可按 event identity 去重，不一致 duplicate 直接 fail-closed。
- archived terminal history 继续参与 `directive list/show`、history digest 与 migration-preservation audit；pending/adopted chains 永不归档，active authority 自身耗尽容量时继续 fail-closed。隔离 `ACF_HOME` 回归覆盖 transient resolve、durable evidence-backed adopt、withdraw/supersede lineage、外部 fresh-owner steering、interleaved terminal rollover、crash duplicate recovery、archive query、doctor hygiene、legacy v1 compatibility 与 archive migration digests。
- README、Automation、项目/模板 System Manual 与 WS012 PLAN/Workstream authority 同步更新；新的稳定安装态完成后，WS012 Production Observer 24 次连续 acceptance 从新 baseline 的 `0/24` 重新开始，旧 `v0.0.3.83` 的 `6/24` 仅保留为历史 evidence。

## v0.0.3.83 — 2026-08-26

### Observer source-lineage authority

- Project Observer 不再把 active registered Workstream 的正常 branch-forward authority 误报为 source divergence：当 primary checkout clean，且 primary HEAD 是 bound active worktree HEAD 的 ancestor 时，两份不同 Workstream 文本仍保留 provenance，但 `source_consistency` 判为 consistent，并记录 `active_registered_worktree_descends_clean_primary` basis。
- 真实并发 authority 分叉仍 fail-visible：如果 primary 与 bound active worktree 已形成不可由 ancestor lineage 解释的独立提交，Observer 继续产生 divergence/Alert；primary archive/terminal authority 规则保持不变。
- 新增 forward-lineage 与 true-branch-divergence regression；真实 ACF candidate dry-run 已验证 WS012 的正常 Active/Waiting worktree 相对旧 primary merge baseline 不再触发 critical source-divergent Alert。

## v0.0.3.82 — 2026-08-25

### Project Map and maintenance hardening

- Project Observer 新增 provenance-bound Project Narrative / Project Map：从显式 authority source 生成版本化 derived narrative，在静态 Dashboard 中展示 Overall Goal、Architecture Map、Logical Milestone Flow / Project Evolution 与 Current Position；source fingerprint 变化后旧 narrative 自动 fail-visible stale，仍保留 canonical Workstream、timeline 与 provenance。
- `acf continuation checkpoint` 新增精确、证据绑定的 `--supersede-constraint` 与 `--resolve-open-question`，允许 newer authority 收口已经失效的 compact-state constraint/open question；只允许删除当前确实存在的精确文本，并要求 `--evidence-ref`，避免旧高显著提示在后续 scheduler wake 重新把任务带回错误阻塞。
- Windows `scripts/install_acf.ps1` / `scripts/update_acf.ps1` 在修改全局 `uv` tool 前先检测仍占用 ACF tool environment / launcher 的进程并 fail-closed；更新脚本改用未固定版本的 `uv tool install --force --upgrade`，避免 exact-version receipt 阻止发现新稳定版，并支持 `-Reinstall` 修复中断安装。
- 新增 Windows fake-uv/process-lock regression，覆盖 unpinned latest discovery、reinstall 与“存在真实 tool-env 进程时在任何 uv mutation 之前拒绝更新”；continuation retirement 也加入成功、证据要求和 noncurrent-item 拒绝回归。

## v0.0.3.81 — 2026-08-25

### Dynamic continuation user directives

- 新增 `acf continuation directive add|list|show|adopt|resolve|supersede`，为长时间 continuation 提供用户级、可审计的 live-steering inbox；第一版 kind 固定为 `requirement / priority_change / constraint / plan_change`，CLI 只机械记录、校验和迁移状态，不把自然语言自动裁决成项目事实或第二套 Task Plan。
- directive journal 位于用户级 continuation namespace，事件历史 append-only；原始输入不会被 resolve/supersede 静默覆盖。实现加入 active inbox、事件数、单项和总字节容量边界，并拒绝 credential-like 文本进入 durable state。
- `supersede` 作为单个原子 replacement 保持 active-inbox 净增长为零；即使 inbox 已到 64/64，也可以一换一替代已有 pending/adopted directive，而不会因先创建 replacement 的瞬时中间态误触容量拒绝。
- `continuation prompt --json` 新增 `directive_context`，pending directive 明确高于旧 persisted `next_action`；claim 保存当时看到的 directive revision/digest，heartbeat 与 renew 返回 change signal，使长 session 能在下一次 scheduler wake 前发现用户 steering。
- README、Automation、项目/模板 System Manual 与 continuation schema/inventory 同步；focused directive lifecycle、supersede、prompt/heartbeat/renew steering、secret refusal、active-inbox capacity、inventory/schema 回归以及 WS012 file-scoped guard、template/strict/diff checks 通过。

## v0.0.3.80 — 2026-08-24

### Long-lived Maintenance closeout

- 长期 `Maintenance` Workstream 在 release merge 后可通过 ACF 状态机从 `Merging` 回到 `Active`，不再需要绕过状态机手工恢复，从而消除 post-release reactivation 期间的 lifecycle mismatch。
- `acf worktree merge` 的 integration cleanup 改用 semantic Git status：真实 staged/untracked/delete/rename/mode/unmerged 或内容变化仍 fail-closed 保留；只有 tracked `M` 且 normalized content 无差异的 stat-only 路径会被识别为可再生噪声，并仅在这种语义干净场景下对临时 integration worktree 使用 `git worktree remove --force`。
- Project Observer 的 semantic source fingerprint 现在纳入 continuation ownership generation 与 unresolved effect risk：正式 recovery/owner generation 切换，或 prepared/active/unknown effect 的风险状态变化，都会让可能失真的旧人类语义立即变为 stale；heartbeat 与仅增加的 terminal effect 历史计数仍被排除，避免无意义的语义抖动。
- 新增 deterministic regression 覆盖 `Merging -> Active` Maintenance reactivation，以及 uv/check 风格 stat-only rewrite 后 integration worktree 能被安全清理；完整 555-unit regression 与 WS012 file-scoped guard 通过。

## v0.0.3.79 — 2026-08-24

### Worktree reactivation anchors

- 修复长期 Workstream 在 release merge 后重新 `worktree attach --apply` 时的 reactivation/sync 死锁：重新绑定已有 registry 记录时保留原有 `base_commit` / `reservation_commit` Git anchor，不再把尚未进入 source branch 的最新 primary HEAD 写成新的 reservation authority。
- `worktree sync` 随后可正常把当前 primary 合入长期 source worktree；新增 deterministic regression 覆盖“primary 已前进、existing binding 重新激活、attach 验证通过、sync 成功推进 source”的完整生命周期。

## v0.0.3.78 — 2026-08-24

### Observer Workstream source authority

- 修复 registry-managed 多 worktree 项目中的 ghost Workstream：primary checkout 已将 Workstream 归档后，其他 registered worktree 残留的旧 Active detail 不再把该 Workstream 重新投影为 current；primary archive lifecycle 是终态 authority。
- bound Workstream worktree 只有在其 registry state 为 `active` 时才可作为当前 Workstream source；registry 已 `merged` 等非 active 状态时，primary current/terminal source 优先，避免 stale bound detail 覆盖主线终态。
- unrelated registered worktree 仍保留在 worktree diagnostics/历史证据域，但不再作为其他 Workstream 的 canonical semantic source；真实 primary/bound active source divergence 继续 fail-visible。
- 新增真实 Git worktree/registry 回归，并用 ACF 项目 candidate dry-run 验证：修复后 current 只投影 `WS012:Active`、alerts 为空，旧 WS011 不再 ghost-resurrect。

## v0.0.3.77 — 2026-08-24

### Archived Workstream recovery scope

- 修复 Workstream 已由 `acf workstream archive` 确定性移入 `archive/workstreams/`、但 archive Git checkpoint 前 owner 异常结束时的 continuation 恢复死锁：recovered fenced owner 现在可以从经过 schema 校验的 archived Workstream detail 恢复原 direct write scope，而不要求重新创建 active Workstream。
- 对 archived bound Workstream 只额外开放本次归档所需的四个精确 lifecycle authority 路径：`active/Workstreams.md`、原 `active/workstreams/WSxxx.md`、`archive/Archive_Index.md` 与 `archive/workstreams/WSxxx.md`。这条恢复路径只服务已经发生的 ACF-managed archive WIP，不扩大普通 Task authority，也不放宽 `unexpected_nonoverlap` 的 durable evidence / provenance / conflict 检查。
- 新增回归覆盖 archived detail fallback 与精确 lifecycle scope，并用 WS011 自身 interrupted archive closeout 真实复现验证该缺陷。

### Observer Dashboard 北京时间展示

- Observer structured state、history 与 semantic 的 canonical 时间戳继续统一保存为 UTC，不改写排序、去重、fingerprint 或 provenance；仅在人类可见的静态 `dashboard.html` 中，把“最后观察”和 Meaningful Timeline 等时间统一显示为北京时间 `UTC+08:00`。
- Dashboard 明确标注“北京时间 (UTC+08:00)”，并新增回归验证 `2026-08-24T01:51:10Z` 在可见 HTML 中渲染为 `2026-08-24 09:51:10 北京时间 (UTC+08:00)`，同时内嵌 canonical JSON 仍保留原 UTC 值。

## v0.0.3.76 — 2026-08-24

### Continuation autonomy and recovery-prompt alignment

- 修复长时 Scheduled Task 的自激式续跑：当 authority refresh 后的 `next_action` 明确要求“等待下一次真实外部/项目状态变化”且该条件尚未满足时，generated continuation prompt 不再把 scheduler wake、`coordination attempt` 或 `claim` 本身当作可执行进展；这些动作属于 control-plane bookkeeping，不能用来人为制造一个新的 lifecycle change 再让 Observer 观察自己。
- `execution_policy` 新增 `claim_requires_present_safe_useful_work=true`、`control_plane_activity_satisfies_wait_condition=false` 与 `no_useful_work_may_end_wake_without_claim=true`。如果当前确实没有满足条件的安全、有价值工作，单次 scheduler wake 可以在**不 claim、不改变 task 状态**的前提下结束；一旦真实 authority 变化或存在其他可执行工作，仍按原有 fenced ownership 协议 claim 并持续推进。
- generated prompt 同步当前稳定恢复合同：对于没有外部标识、但已由 durable local evidence 明确证明终态的本地确定性 effect，可按现有 evidence-backed local-terminal 恢复路径处理；不确定或外部 effect 继续保持 fail-closed，避免实现能力和 AI-facing guidance 漂移。

## v0.0.3.75 — 2026-08-23

### Active local-effect ownerless recovery

- 修复 Scheduled Task 在本地确定性 dogfood 动作已经写出 durable state、effect 已推进到 `active`、但 owner 随后异常结束时的恢复死锁：`acf continuation reconcile --effect-local-terminal` 现在可在 owner-ended/forfeiture、`external_id=null` 且 durable local authority evidence 明确证明 terminal 的前提下收口 `prepared|active` effect；`unknown`、已有 external id、证据不足和模式冲突继续 fail-closed。
- 新增回归覆盖 active local effect → owner expiry → evidence-backed reconcile/recover → terminal effect 的完整闭环，并把 CLI help、README、Automation、dogfood/manual 与 template manual 同步到同一合同。

## v0.0.3.74 — 2026-08-22

### Project Observer stable release 与 WS011 integration closeout

- 正式把 WS011 Project Observer 合入稳定产品：新增 `acf observer status|snapshot|interpret|glossary-set|glossary|history`，同一项目 primary checkout 与注册 worktree 共用用户级 Observer namespace，边界固定为 **read broad / write narrow / control none**，不会 claim/challenge/recover continuation，也不会写 Writer 项目文件。
- Observer snapshot 使用稳定重读、一致性 fingerprint、credential-like 值过滤、轻量锁与原子替换；current/history/self-health/semantic/glossary 与自包含 `file://` Dashboard 只写入用户级 ACF_HOME。meaningful history 默认永久保留，通过无损 rotation/index 控制文件规模。
- 语义解释必须绑定当前 `source_fingerprint`；CLI 维护 canonical identity、confidence、provenance、版本历史与 source-drift stale-cache fail-closed。Dashboard 不启动 HTTP/daemon，不依赖外部资源，颜色同时配文字/符号，缺少明确分母时不伪造进度百分比。
- release smoke 现在从 wheel 与 sdist 的隔离安装环境实际验证 Observer status/snapshot/dashboard，而不是只验证源码树；minimal smoke 与专用 Observer abnormal-scenario tests 覆盖锁竞争/废弃锁恢复、unstable snapshot、owner liveness、render last-good、history rotation/reconstruction、source divergence、敏感值拒绝与 effect-risk 语义。
- WS011 dogfood 纠正了旧 `.69` 发布状态漂移：不可变 PyPI `0.0.3.69` wheel 与 Git tag 实际没有 Observer，因此两个历史 `prepared + external_id=null` installed-state Observer effects 在 `.73` 的 `--effect-local-terminal` 路径下凭不可变发布证据原子收口为 `failed`，没有伪造“已完成”事实。
- 将 WS011 发现的 reviewed Workstream lifecycle checkpoint exception 重新适配到 `.72+` 的 state-conditioned generated prompt：只有 authenticated current writer 自己执行确定性 `scope-add|merge-request|ready|merge-start|done` 后，才允许审阅并单独 checkpoint `Workstreams.md + 当前 Workstream detail` 两个 control-plane 文件；不恢复旧的全量协议文本，也不扩大普通 Task write scope。

## v0.0.3.73 — 2026-08-22

### Legacy local-effect terminal reconciliation

- 为旧版 continuation 遗留的 `prepared + external_id=null` 本地确定性 effect 增加显式、证据驱动的 ownerless recovery 路径：`acf continuation reconcile --effect-local-terminal ...`。该模式只在 owner 已结束或已有 ownership-forfeiture evidence、effect 仍为 `prepared`、历史记录没有 external id、且提供非空 durable local authority evidence 时允许声明 `completed|failed`。
- `--effect-local-terminal` 与 `--effect-not-started` / `--effect-external-id` 互斥；已有 external id 的 effect 仍必须 identity-match，`active|unknown` effect 仍 fail-closed。ACF 不根据 effect kind、文件名或项目内容自动判断“本地动作已完成”，事实裁决继续由调用方的可审计 evidence assertion 承担。
- 同一 interrupted generation 可在一个 reconcile receipt 中对多个 legacy local terminal effects 原子收口；receipt 继续绑定完整 observation/effect digest，`recover` 前任何 state/effect/HEAD/workspace 漂移都会触发 `reconciliation_stale`。
- generated prompt 的 unresolved-effect 分支新增该窄恢复提示，避免升级后的 Agent 面对已由 durable local artifacts 证明完成的旧 local effect 时只能在“谎称未启动”和“永久 fail-closed”之间二选一。
- 新增回归覆盖：两个无 external-id 的 prepared local effects 可凭 durable evidence 原子收口；已有 external id、active effect 以及 local-terminal/not-started 模式冲突均继续拒绝。

## v0.0.3.72 — 2026-08-21

### Scheduler bootstrap、owner overlap 与 prompt attention hardening

- Scheduled Task wrapper 的产品合同从“越薄越好”改为 **sufficient high-salience bootstrap**：wrapper 应完整提供精确项目/既有 worktree/connector 入口、DevSpace existing-checkout 打开语义、稳定 ACF 升级/迁移后的继续执行、authority refresh、generated-plan 执行、owner 用户可见说明和项目专用 Runtime/resource/permission/security/scientific/validation/issue-reporting 约束；仍禁止复制 generic claim/challenge/reconcile/workspace/effect 状态机。
- `acf continuation prompt --json` 新增可选 `--runner-id` 与稳定 `owner_context`，将 lease record、当前 owner、verified live other owner、stale/unverified owner、expired owner 与 no-owner 分开。未提供 caller runner identity 时不会把 fresh lease 武断解释为“另一个 owner”；会要求以 runner identity 重新渲染后再判断 duplicate wake。
- healthy hourly overlap 不再自动制造 contention：`coordination attempt` 遇到 **fresh** owner 时登记 `live_owner_observed`，返回 `duplicate_wake_safe_to_yield=true` 且不自动 challenge；只有 stale / legacy-unverified owner 才自动 open/join challenge。显式 `coordination challenge` 仍保留，formal reconcile/recover 与 generation fencing 安全边界不变。
- generated prompt 改为 state-conditioned progressive disclosure：always-on 只突出 overall objective、当前 stage/status、default execution plan、authority refresh、continue-by-default、4 个 hard stop、owner 摘要与当前 relevant action；claim、duplicate-owner、stale recovery、workspace provenance、unresolved effect 等控制细节只在当前状态相关时展开，正常 happy path 不再加载整套 recovery/effect 操作手册。
- `state.next_action` 的机器语义收敛为“**authority refresh 后的默认执行计划，但不是 work quota**”：新增 `next_action_is_default_execution_plan=true`、`next_action_requires_authority_refresh=true` 和 `next_action_may_be_superseded_by_newer_authority=true`，保留 `next_action_is_work_quota=false`。generated prompt 明确要求如果 newer Git/PLAN/Runtime/effect authority 没有覆盖它，就执行而不是只读取/解释/汇报；完成后继续围绕总体目标推进。
- 移除 Agent-facing `<bounded-objective>` 暗示，`--objective-summary` 示例改为 `<current-goal-summary>`；coordination summary 仍保持字节上限和 compact contract，但 bounded 只表示 ownership/write/effect/recovery 风险边界，不再暗示业务工作量边界。
- execution policy 新增 `active_lease_requires_liveness_verification`、`active_lease_is_session_end_reason=false`、`verified_duplicate_owner_may_end_duplicate_wake=true`、`duplicate_wake_exit_is_task_stop=false`、`stale_owner_requires_recovery=true` 与 `contender_must_create_busywork=false`：结束一个 verified duplicate scheduler wake 不等于 mission 的 paused/blocked/done，也不要求 contender 为了延长 session 人为制造 read-only busywork。
- worktree artifact 默认分类补充标准 Python 可再生缓存：`.venv/`、`__pycache__/`、`.pyc/.pyo`、`.pytest_cache/.mypy_cache/.ruff_cache` 直接识别为 `reproducible_cache/acknowledged`，避免每个真实项目都手工声明相同缓存，同时真实 output/result 仍保持 unknown/fail-closed。

### Continuation compact-state capacity self-healing

- 修复 compact `state.json` 的 list capacity 自锁：旧实现允许 `checkpoint` / `recover` 等路径在内存中继续 append `completed / evidence_refs / verification` 等列表，但最终 64 项硬上限会让后续 `prompt / doctor / reconcile` 直接报 `state_invalid`，真实 WS079 曾达到 `evidence_refs=78 / verification=88` 后无法进入 generated continuation protocol。
- 历史型 compact state list（`completed / evidence_refs / verification`）现在采用确定性的 rolling bounded window，写入只保留最近 `MAX_LIST_ITEMS=64` 项；`constraints / open_questions / plan_refs` 属于仍可能有效的语义状态，继续超过 64 就 fail-closed，绝不为容量静默丢掉安全/计划语义。状态仍保持 64 KiB 总量、单项约 4 KiB 与 forbidden raw-history 字段约束，不扩大 transcript/raw-output 持久化边界。
- 对已经由旧版本写出的 current-schema list overflow 增加惰性兼容：`prompt / doctor / reconcile` 读取时先在内存中裁到最近 64 项，因此不会因历史容量溢出形成 control-plane deadlock；下一次合法 state write 会持久化 compact 结果。round/effect/coordination/Git/worklog 等权威历史文件不受裁剪。
- `recover` 在写入新的 control/lease/round/workspace generation 之前先完成最终 state 的 compact + validation，避免旧 `.70` 那种“state 写入失败但 generation/lease 已前移、调用方又拿不到 fence token”的半提交 recovery。
- 新增四条回归：单次 checkpoint 写入 70 条 evidence/verification 仍保持 state 可读；手工构造旧版 70 条 history overflow 后 `doctor / prompt / claim` 可恢复并在下一次写入时落成合法 bounded state；overflow 前缀中的 forbidden raw-history item 不能通过裁剪逃逸校验；semantic `constraints` overflow 仍必须 `state_invalid`。

### Continuation terminal-effect rollover

- long-running continuation 不再靠继续放大 `MAX_EFFECTS` 延后容量自锁：当当前 `effects.json` 因记录数或字节数达到边界而无法接受新 effect 时，ACF 只把 `completed|failed` 的 terminal records 搬入 bounded `effects.archive.NNNNNN.json` segments，再写入新的 current journal；`prepared|active|unknown` 永不归档，若 unresolved records 自身耗尽容量仍继续 fail-closed。
- archived terminal records 保留完整 deterministic `logical_key/kind/external_id/status/evidence` identity；后续 `effect prepare` 会同时检查 current + archive，所以旧 logical key 仍返回 `created=false`，不会因为 rollover 丢失 durable replay protection。`effect update` 与 `effect list` 同样覆盖 archive history。
- rollover 采用 archive-first/current-second 原子文件顺序；若进程恰好在两次原子写之间中断，current/archive 的 exact duplicate 被视为可恢复 alias，不一致 duplicate 则 fail-closed。archive 损坏、包含 unresolved record 或与 current identity 冲突也会进入 continuation journal invalid，而不是被 doctor/recovery 静默忽略。
- continuation state migration receipt 的 preserved-history digests 现在同时纳入 `effects.archive.*.json`。这使原 `.66` 的 64→256 容量 hardening 从“延迟下一次上限”升级为可持续 rollover，而不删除历史防重放 identity。
- merge promotion 的 primary snapshot 现在携带同一套 read-only semantic-Git `stat_only_paths`；collision analyzer 会忽略已经由内容级 Git diff 证明为 stat-only 的普通 tracked `M`，避免 release/build 生成的 line-ending/stat metadata 假 dirty 与候选真实文件更新相交时误报 `wait_or_resolve_primary_paths`。真实 staged、untracked、rename/delete/type/mode/unmerged/submodule 或内容变化仍继续保护。

## v0.0.3.71 — 2026-08-21

### Continuation resume authority / session-end hardening

- generated prompt 将 persisted stage/status/next_action 明确降为 recovery metadata：执行前必须重新读取 local Git/project/Runtime/effect authority；newer authority 可以覆盖旧 hint，不能因为旧 hint 仍存在就重放已发生副作用。
- `continuation prompt --json` 新增 compact `resume_context`，只暴露 state 更新时间、round count、effect count/status 与 unresolved count，不把 raw journal/history 复制进默认 prompt。
- execution policy 明确 startup probe、fresh owner detection 和进度汇报本身都不是 session-end reason；contender 只有在安全、有价值、非冲突工作确实耗尽时才可结束当前 execution session，并必须说明具体 session-end reason。
- 这些 `.71` 规则在 `.72` 中继续保留，但由新的 state-conditioned prompt 与 duplicate-owner 分类降低无关控制面注意力。

## v0.0.3.70 — 2026-08-21

### Continuation workspace handoff status normalization

- 修复 tracked unstaged task-owned WIP 在正常 `continuation release` 后立即被误报 `task_owned_handoff_drift` 的问题。根因是 Git porcelain 状态 `" M"` 参与 digest 计算，而 workspace manifest 持久化时状态被规范化为 `"M"`，导致同一份未改变文件在 ownerless handoff 校验时必然 digest 不一致。
- `git_snapshot()` 现在先 canonicalize workspace status，再将同一 canonical status 同时用于 entry status 和 content digest；不放宽真实 provenance drift 保护，文件内容确实变化时仍继续 fail-closed。
- 对 `.69` 已经写入的旧 manifest 提供窄兼容：只有旧 digest 能由**当前同一文件内容 + 当前 Git 原始 porcelain status**精确重算时，才把它视为状态空白规范化产生的 legacy alias，并在下一次成功 claim 时写回 canonical digest；内容有任何变化都不会命中兼容分支。
- 新增 tracked unstaged handoff 回归测试，并保留 ownerless task-owned 内容真实变化必须阻断下一次 claim 的既有测试。

## v0.0.3.69 — 2026-08-21

### Continuation session-boundary hardening

- 修复 `acf continuation prompt` 仍可能被模型解释成“每次 scheduler wake 是一个需要主动收口的独立回合”的语义漏洞：scheduler wake 现在明确只是持续任务的恢复入口，不定义工作回合、汇报周期或预期停止点。
- generated prompt 明确 final assistant response 本身会终止当前 execution session；进度汇报、elapsed time、tool-call count、context length、完成若干步骤、测试/commit/checkpoint/Gate 成功或主观感觉“该收尾了”都不是 session-end reason。只要总体目标仍 open 且当前仍有安全、非重复、有价值工作，就继续使用工具推进而不是 final。
- generic protocol 从 1→14 顺序 checklist 重构为按条件适用的 startup/ownership、contention/recovery、workspace writes、ownership liveness、effects、progress/checkpoints、actual handoff 与 issue-reporting 规则组；明确规则组不是工作流程，读到最后一节也不产生 session-end 信号。stage/next_action 只作为 resume context/hint，不再形成工作配额暗示。
- timing profile 与 scheduler/TTL/heartbeat/stale/renew 数值降到 ownership-liveness 规则中，并明确只服务 lease liveness，不是 execution-duration target、work quota、reporting interval 或 stop signal；release 也明确不是默认流程最后一步。
- platform boundary 不再允许由 Agent 主观推断；只有平台、系统或工具明确发出当前执行即将终止的信号时才成立。另一个 owner、external wait 或 fail-closed 也只有在实际阻断当前所有安全有价值工作时才允许 handoff。
- 正常自愿 handoff 的 live owner 必须在 final response 前完成必要 workspace refresh/checkpoint 并 release；避免网页回复已经结束、continuation lease 却继续 active，进而让下一次 scheduler wake 误入 stale-owner challenge/recovery。
- `continuation prompt --json` 的 `execution_policy` 新增 session-boundary 机器字段：`scheduler_wake_is_resume_only`、`protocol_is_sequential_checklist=false`、`next_action_is_work_quota=false`、`final_response_is_terminal`、`final_response_requires_session_end_reason`、`progress_report_is_session_end_reason=false`、`elapsed_time_is_session_end_reason=false`、`timing_is_execution_duration_target=false`、`platform_boundary_requires_explicit_signal=true` 和 `release_is_default_end_step=false`。

## v0.0.3.68 — 2026-08-20

### Goal-directed continuous execution prompt

- `acf continuation prompt` 不再要求 Agent “只执行当前 bounded Gate”。bounded 现在明确只约束 ownership、写入范围、外部副作用和恢复风险，不限制一次有效 activation 可连续完成的子任务、测试、修复、commit、checkpoint 或 Gate 数量。
- generated prompt 明确 stage/next_action 是恢复入口而不是唯一微任务；Agent 根据总体目标、本地计划、约束和证据自主决定工作范围、顺序、实现策略和验证深度。checkpoint 只保存进度，Git commit 只形成自然语义检查点，Gate 完成只进入下一次判断，均不构成 release 或退出理由。
- 安全拒绝只阻止具体不安全的 claim、写入、恢复或副作用动作；Agent 应继续安全诊断、证据核查、issue 记录、规划、测试或其他不冲突工作。没有输入、证据、环境或策略变化时，不允许原样重复同一个失败动作。
- 任务级硬停止条件固定为四类：总体目标真正完成；用户明确暂停；需要新的人工授权、凭据或不可替代决策；配置的项目访问工具或连接（例如 DevSpace）经合理重连仍不可用。另一个 owner 正在推进、durable external job 等待、具体动作 fail-closed 或平台 activation 接近边界，只能形成让行、等待或可恢复 handoff，不得擅自把 mission 标为 paused、blocked_human 或 done。
- `continuation prompt --json` 新增稳定 `current`、`execution_policy` 和 `project_context`。`project_context` 渲染 state 中的 `plan_refs`、`constraints`，并通过 `scheduler_wrapper_contract.project_specific_constraints_slot` 预留 tooling、Runtime、resource/VM/node、permission、security、scientific、validation 和 issue-reporting 项目专用约束；外层薄 wrapper 仍不得复制 generic continuation 状态机。

## v0.0.3.67 — 2026-08-20

### Worktree close semantic-clean bridge

- 修复 `acf worktree close` 的最后一跳语义不一致：ACF 已把 content-identical tracked `M` 识别为 `stat_only_paths` / semantic-clean 后，原生 `git worktree remove` 仍可能按 porcelain dirty 拒绝，旧实现会把这个确定性拒绝误当文件占用重试直至 `worktree_close_timeout`。
- close 现在仍先用 canonical semantic-clean 严格拒绝 staged、真实 unstaged、untracked、rename/delete/type/mode/unmerged/submodule 等真实 dirty；只有已经证明 semantic-clean 且存在 `stat_only_paths` 时，内部才给 `git worktree remove` 加 `--force` 作为 raw-Git 兼容桥。branch 仍只用安全 `-d`，artifact handoff 仍必须先 verified，不扩大强制删除权限。

## v0.0.3.66 — 2026-08-19

### Release portability

- 修复 WS009 semantic-Git stat-only 测试的跨平台 fixture：在验证 `eol=crlf` normalization 前先删除工作树文件，再由 Git checkout 强制重建，避免 Linux runner 因原有 LF 文件无需 checkout rewrite 而错误假设 CRLF 已出现。
- fixture 初始内容显式写成 LF bytes，只有删除后由 Git 按 `.gitattributes eol=crlf` 重建才能满足断言，从而不再依赖宿主平台 `write_text` 的换行转换。
- `reconcile --effect-not-started` 为 write-ahead `effect prepare` 尚未跨过外部 submit 边界的中断提供显式收口：只允许 `prepared + external_id=null + failed`，仍要求 owner-ended/forfeiture 与外部 authority evidence；已有 external id、active effect、completed 声明或证据缺失继续 fail-closed。
- ownerless recovery 现在允许在同一个 `reconcile` receipt 中原子收口多个已经由外部 authority 证明 terminal 的既存 durable effects：按相同顺序重复 `--effect-key`、`--effect-terminal-status`、`--effect-external-id`，并共享本次 `--effect-evidence-ref` 集合；数量/identity 不一致继续 fail-closed。`--effect-not-started` 仍保持单 effect 专用分支。
- 修复 Windows hosted runner 的 TEMP 8.3 short-path alias（例如 `RUNNER~1`）与 canonical long path（例如 `runneradmin`）等价性：context containment / relative-display 统一按 resolved path 判定，避免合法 Workstream/ADR 被误报为 context-root 外路径；JSON `changed_files` 与 worktree target 的测试也改为比较 canonical path，而不是把 alias 字符串拼写当成语义。
- `scripts/minimal_smoke.py` 的最终汇总 JSON 改为 ASCII-safe escaping；即使 Windows hosted runner 的父进程 stdout 是 cp1252，也不会因为结果中包含中文/Unicode 路径或文本而在所有 smoke scenario 已执行完成后触发 `UnicodeEncodeError`。
- continuation round journal 达到 16 条上限时，现在会把已经带 `ended_at` 的 recovery-superseded `reconciling` round 视为可安全裁剪历史，与 `released` round 一样为下一 generation 腾出 bounded journal 空间；仍在运行、没有 `ended_at` 的 reconciling round 不会被裁剪，避免长期多次 formal recovery 后出现 `round_journal_full` 自锁。
- 新增 fenced-owner `continuation workspace reclassify`：durable writer 已权威结束后，如果审阅确认某个启动前漏报的真实产出当前处于 `unexpected_nonoverlap`，可以携带 durable evidence 与 reason 显式归入 `task_owned`，或明确保护为 `baseline_external`；命令不能接管已有 conflict/非 unexpected 路径，task-owned 仍受 Workstream direct write scope 约束，来源不确定继续 fail-closed。
- long-running continuation 的 durable effect journal 仍保持硬边界与完整 logical-key 防重放历史，但记录上限由 64 提升到 256、effect-journal 字节上限同步提升到 256 KiB；不会通过删除 terminal effect 来腾容量。该调整直接解除 WS080 已真实达到 64/64 terminal effects、`unresolved=[]` 后仍无法 `effect prepare` 的 `effect_journal_full` 自锁，同时继续由记录数和序列化字节数双重 fail-closed。
- `v0.0.3.65` tag 保持不可变；其 GitHub release run `32256066761` 在 Ubuntu full unittest 中仅因上述两条 CRLF fixture 断言失败而未进入 PyPI publish。`v0.0.3.66` 使用新的 immutable version；本地 full release gate 通过后，以 GitHub Ubuntu release gate 作为跨平台发布权威，不重打 `.65`。

## v0.0.3.65 — 2026-08-19

### Continuation recovery 与 durable writer hardening

- workspace manifest 升级到 v3，并新增 `acf continuation workspace adopt`：legacy pre-manifest WIP 可以在明确分类、digest/evidence 与 Workstream scope 校验后原位纳入 continuation provenance，不再要求为了迁移而强制 commit 或 `init --force`。
- ownerless unresolved effect 支持 receipt-bound terminal observation：只有已有 durable external id、challenge forfeiture / owner 结束证据与外部终态 identity 全部匹配时，`recover` 才会原子收口 effect；unknown、identity mismatch 或 receipt drift 继续 fail-closed，不重放 submit/collect/cancel。
- generated continuation prompt 明确 durable writer/job contract 与 thin Scheduled Task wrapper 边界；可能跨 owner 生命周期继续写项目文件或产生 non-idempotent side effect 的本地 subprocess、DevSpace session、Runtime job 必须先有可持久核对 identity。
- 新增用户级 continuation inventory/schema compatibility 与显式 migration 可见性，保持 `ACF_HOME` 单一状态实现、history-preserving 原位迁移与 future-schema fail-closed。

### Git / Workstream / attention governance

- worktree 与 continuation workspace 共用 semantic Git clean：content-identical/stat-only tracked 变化不再误阻塞 verify/sync/merge/close/recovery，同时 staged、真实 unstaged、untracked、delete/rename 等内容变化仍保持安全门；只读诊断不通过隐式 index refresh 制造 clean。
- Workstream `## Workspace` 只保留稳定 slug 与 local registry/`worktree verify|list` authority，不再持久化易漂移 `mode: none`；reserve/create 在 Open Workstream 上明确给出 Open -> Active 的 bounded next action。
- `review stale` 新增 `current_task_terminal_retained` / `task_plan_terminal_retained`；`doctor` 统一复用这两个 terminal-retention signal 与 `context_missing_review_marker` / `context_review_stale`，仅作为 `attention_hygiene` warning + `draft_only`，不进入 `check --strict`，也不自动判断或改写自然语言事实。

### 验证与兼容性

- WS009 在真实 ACF/FCC dogfood 中覆盖 legacy WIP adoption、ownerless terminal effect、generation fencing、long-lived durable session、Windows stat-only false dirty、active authority drift 与 schema discovery/migration；发布前再次执行 full release gate、upgrade matrix、wheel/sdist 隔离安装 smoke 与 installed-state adoption。
- `v0.0.3.64` 已被应急 control-plane tag 占用但未作为本次完整 WS009 release 复用；本版本使用新的 immutable `v0.0.3.65`。
- `v0.0.3.65` 的 GitHub release run 在 Ubuntu 上暴露两条 Windows-only CRLF fixture 假设并在 publish 前失败，因此该 tag 未发布到 PyPI；修复进入 `v0.0.3.66`，不重打 `.65`。

## v0.0.3.63 — 2026-08-18

### Continuation 长轮次时序与统一协议

- continuation timing 拆分 scheduler interval、lease TTL、renew interval、heartbeat recommendation 与 stale threshold；`doctor` 不再用 renew interval 推导 stale。新增 `standard` / `long-running` profile，其中 long-running 默认 `60/180/45/10/25` 分钟。
- 新增 `acf continuation configure`，已有 task 可原位更新 timing control，不需要 `init --force`；active lease 存在时拒绝 configure，避免运行中改变 owner liveness 语义。
- `acf continuation prompt` 输出当前 timing 并明确 scheduler 只是唤醒频率、Gate 可自然持续 1-2 小时以上；Scheduled Task 应只保留项目 wrapper，每轮消费当前安装态生成协议。
- continuation 不再把 worktree-level `clean/dirty` 作为 claim/release/reconcile/recover 安全门。workspace manifest v2 使用 path/status/digest 区分 external 与 `task_owned` WIP；正常 release 可保留未提交 task WIP，下一 generation 验证 ownerless handoff 期间 digest 未漂移后直接继承。Git commit 只在自然语义 checkpoint 创建；真正的 unknown provenance 报 `workspace_provenance_missing`，同路径/父子路径或 task-owned ownerless drift 才进入 `workspace_conflict`。
- 新增 bounded `coordination attempt|challenge|status`：后来的 runner 可以登记 contender 并针对当前 fenced owner generation open/join challenge，但 challenge 本身不授予写权限。owner-protected continuation 操作在 `lease_id + generation + fence_token` 验证成功后作为 authenticated response；正常 release 解析为 `owner_released`。
- challenge deadline 到期只产生 `ownership_forfeiture_candidate`，不宣称旧 Agent 已死亡。formal reconcile receipt 同时绑定 workspace/effect/HEAD/identity 与 coordination digest；owner ACK 与 recover 的竞态由同一 state lock 和 generation fencing 保证最多一个 writer，旧 generation 复活后确定性失败。
- 所有可定位项目的普通 ACF 命令都会 opportunistic 只读提示当前 owner generation 的 pending challenge，但绝不 ACK 或改变 ownership。`acf continuation prompt` 现在是唯一 generic Scheduled Task protocol 权威，项目 wrapper 只保留固定 project/worktree/branch/task identity 与项目特有 Runtime/科学/权限/验收约束。

### Failure injection 与真实项目兼容性

- 冻结 12 场景 failure matrix，覆盖模拟 2h+ 同 generation heartbeat/renew、clean crash、可归属 task WIP、external dirty、路径 overlap、ownerless digest drift、HEAD advance、unresolved effect、challenge ACK/recover race 与旧 generation resurrection。
- WS008 开发版已对 FCC WS079、WS080、WS086 的真实既有 continuation state 原位生成 v0.0.3.63 协议，无需 force re-init，并保留各自科学/runtime next_action；真实 task-id alias 也会被原样保留。
- AStockT_AI WS003 在 qdspc 的 v0.0.3.61 安装态仍生成旧协议，作为发布后安装/cutover 的明确 adoption 基线；新版本安装前不提前修改生产 Scheduled Task wrapper。

## v0.0.3.62 — 2026-08-17

### Continuation 可恢复执行协议

- 新 claim 使用递增 `generation` 与本轮专属 fence credential；持久态只保存 token hash。新增 `continuation assert-owner|heartbeat`，并让 heartbeat/renew/progress/effect/checkpoint/release 全部受 generation fencing 保护；旧 generation 复活后不能继续写控制面。
- `doctor` 区分 fresh、stale/orphan candidate、legacy-unknown 与 expired lease，不再把 TTL-active 等同于 runner live。stale 只触发 reconciliation，不授权自动 steal。
- 新增 bounded `rounds.json` / `effects.json` journal 与 `continuation progress`、`effect prepare|update|list`。non-idempotent 外部动作先 write-ahead `effect prepare`；只有 `created=true` 才允许首次执行，已存在 identity 必须复用或核对而不是 replay；raw transcript/tool output 禁止进入 journal。
- 新增 `continuation reconcile|recover`：fresh owner、dirty Git、未接受的 HEAD advance、unresolved effect 一律 fail-closed；eligible receipt 记录 observation/evidence，recover 前重新校验 lease/liveness/HEAD/state/round/effect digest，任何 drift 都使 receipt stale；成功后 generation+1 fencing 并写 recovery receipt。

### 兼容性与 dogfooding 修复

- clean release 未显式 `--final-status` 时，只把仍为 `running` 的 state 转回 `ready`；已经 checkpoint 的 `waiting_external`、`blocked_human`、`done` 等非 running 状态保持不变，关闭 WS079 的真实 `waiting_external -> ready` 回归。
- wrong task-id 返回 `continuation_task_not_found` 与 `available_tasks`，避免把拼写错误误判为 control 损坏。
- `continuation issue --resolve-fingerprint` 使用 append-only resolution event 收口已修复 dogfood issue；`log issues --open-only` 只列 open 项，同 fingerprint 再次出现会自动 reopen。
- 旧 v0.0.3.61 control/state/legacy lease 无需 force re-init。WS007 自身 legacy active lease 已在 TTL 到期前通过 formal reconcile/recover 原位恢复；WS086 历史 orphan/finalization 使用真实 state 副本隔离 replay，未重复 Runtime submit/collect；WS079 当前 live/dirty legacy round 被新协议正确拒绝接管。

### 验证

- 冻结的 9-point crash matrix 覆盖 claim、effect prepare、external acknowledgement、terminal、collect、aggregate、Git commit、continuation checkpoint 与 pre-release，并验证旧 generation 的全部 owner-protected 操作被拒绝。
- continuation/state compatibility focused suites 全绿；完整 unittest 在 WS007.5 阶段达到 434/434、零 expected failure；wheel 与 sdist package smoke 均通过。最终 v0.0.3.62 full release gate 在发布前再次执行。

## v0.0.3.61 — 2026-08-17

### Dogfooding 可观测性

- `continuation` 与 `worktree` CLI 命令现在进入用户级 usage event log，记录 command、exit/error code、duration 和 changed files；不再因为缺少 context routing 而静默漏记。
- 新增 `acf continuation issue`：外部 agent 可在发现具体、可复用、证据支持的 ACF / continuation / 自动化工作流缺口时写入结构化 issue event，包含 task/workstream/stage、category、severity、evidence refs、related command 和稳定 fingerprint。
- 新增 `acf log issues [--all-projects]`：按 fingerprint 聚合不同 worktree / task 中的重复 issue occurrence，保留 count、首次/最近出现时间、最高严重度、任务/项目和证据引用，便于多任务并行 dogfood 后直接进入下一轮产品改进。
- `acf continuation prompt` 自动包含 issue 记录协议；正常 active-lease no-op、等待和任务自身业务失败明确不作为产品 issue。

### 验证

- 新增 continuation usage logging、issue 记录/去重聚合和 prompt 协议回归测试。

## v0.0.3.60 — 2026-08-17

### 安全修复

- `acf continuation` 不再把“lease 已过期但 Git HEAD 已从该 lease 的起始 HEAD 前进”的 `running` 轮次自动判定为可恢复。该场景可能表示前一轮已经完成并提交了非幂等写操作、但在 checkpoint/release 前中断；自动重新 claim 会有重复执行风险。
- `doctor` 现在返回 `expired_round_head_changed=true`、`can_claim=false` 和 `blocked_reasons=[..., "expired_round_head_changed"]`；直接 `claim` 返回 `continuation_reconciliation_required`，并提供 lease HEAD 与当前 HEAD 供审计。
- 保留原有安全恢复路径：如果 lease 过期、state 仍为 `running`、worktree clean 且 HEAD 未变化，则仍允许从 clean checkpoint 重新 claim。

### 验证

- 新增 failure-injection 回归测试，覆盖“上一轮提交后崩溃、lease 随后过期”的 clean-but-advanced-HEAD 场景，确认不会重复自动执行。

## v0.0.3.59 — 2026-08-16

### 新增

- 新增 `acf continuation init|doctor|claim|renew|checkpoint|release|pause|resume|prompt`，为外部 Scheduled Task、其他 AI scheduler 和人工多轮任务提供模型无关的 bounded continuation 控制面。
- continuation 运行态保存在用户级 `~/.acf/projects/.../continuation/`，不会因为 lease、pause 或 compact state 更新污染目标 Git worktree；现有 clean worktree 可直接初始化，不需要重建。
- 可选 `--workstream WSNNN` 会复用 ACF worktree registry/path/branch/common-dir 验证；无 Workstream 项目仍可使用独立 `--task-id`。
- 增加单写者 lease、续期、expired recovery、人工 pause/resume、dirty release → reconciling 和 compact state 原始历史字段拒绝。

### 边界

- ACF continuation 不创建 Scheduled Task、不读取聊天历史、不运行常驻 agent、不保存 transcript，也不替代 Task Plan、Workstream、Git/scientific checkpoint 或 evidence。
- 外部调度周期可以固定；本地 lease 只承担并发与恢复安全门，不动态修改 scheduler 时间。

## v0.0.3.58 — 2026-08-10

### 发布与安装

- 新增 `scripts/release_check.py`，覆盖发布前检查、wheel/sdist 构建、隔离安装和 console script smoke。
- 新增 uv 一键安装/更新脚本，以及 GitHub Actions CI 和 `v*` tag PyPI 发布 workflow。

## v0.0.3.57 — 2026-08-10

### 修复

- `acf workstream reserve --apply` 不再因为 primary checkout 存在其他 agent 的无关 staged、unstaged 或 untracked 修改而失败。
- 预约提交改为只提交 reservation detail/index；只有预约路径本身或父子路径发生冲突时才 fail-closed，并保留其他本地修改。
- 补充预约路径冲突、并行 dirty 状态保留和冲突修复后恢复测试及对应 JSON error contract。

### 验证

- 通过 template/strict check、编译检查、diff check 和分片 unittest；分片覆盖 423 项测试。
- 完整 `uv run python -m unittest` 在工具 10 分钟窗口内超时，但各测试分片均通过，未将聚合超时计作通过。

## v0.0.3.56 — 2026-08-06

### 新增

- `acf worktree merge` 统一改为临时 integration worktree 执行：真实 no-ff merge、冲突解决和 post-check 不再发生在 primary checkout；primary 只执行候选验证后的 fast-forward promotion。
- primary checkout 允许保留与候选无碰撞的 staged、unstaged 和 untracked 修改；merge-plan 输出结构化工作区快照、候选写入集合、相同重叠和分歧碰撞。
- 新增有限等待、指数退避、lock heartbeat、stale-lock 安全隔离、primary/source HEAD 自动重规划和 operation v2 resume。
- 新增 `acf worktree artifact-plan|artifact-migrate`，对 ignored/untracked 结果执行显式分类、复制或稳定引用和 SHA-256 验证；普通路径默认 `unknown`，不能静默删除。
- 冲突、post-check 失败和 artifact 未完成时保留 integration worktree；修复或分类后使用原 operation ID 继续。
- close 与 merge 共用来源 lifecycle 锁，支持 Windows 文件占用退避、部分成功 journal 和幂等恢复。

### 配置与安全

- 新增 `primary_dirty_policy = "allow_non_overlapping"|"require_clean"`；两种策略都使用同一 integration 引擎，不恢复旧的 primary direct merge。
- 新增 `artifact_cache_patterns` 和 `artifact_discardable_patterns`；只有项目配置或本次 CLI 明确声明的路径才自动放行。
- 相同 untracked/ignored 重叠只在内容、mode 和类型全部与候选一致时使用可恢复 quarantine；promotion 失败会原子恢复，成功后才删除冗余副本。
- 继续禁止自动 stash、reset、clean、rebase、force、push 和静默冲突选择。

### 验证

- 新增临时真实 Git 仓库场景，覆盖无关 staged/unstaged 保留、相同/不同重叠、ignored 碰撞、短时路径竞争、锁等待、HEAD 推进重规划、冲突解决、post-check 修复、artifact 迁移、close 重试和部分恢复。
- 完整测试、模板/strict check、构建制品、隔离安装和真实 dogfooding 升级记录见 2026-08-06 worklog。

## v0.0.3.55 — 2026-08-04

### 变更

- `acf status|next` 未显式选择 Workstream 时改为 `GlobalOnly`：只披露全局上下文文件指针和 Workstream 摘要，不再因为一个或多个 active-class Workstream 自动进入任务。
- `attention: Now/Next/Waiting/Retained` 降级为 dashboard 管理元数据，不再决定默认上下文入口。
- 新增 `acf status|next --workstream WSNNN` 显式选择；Active `Current_Task` 唯一绑定和经过 registry/path/branch/common-dir 校验的专属 worktree 也可作为明确选择来源。
- 选择结果采用两级渐进式披露：状态命令只返回 pointer-only 入口，必须再调用 `acf workstream context WSNNN` 才读取专属 detail/read_scope，并继续按需读取 reference/output。
- 显式来源冲突或选择不存在、非活动 Workstream 时返回 `SelectionConflict` / `SelectionInvalid`，保持全局上下文并 fail-closed。

### 兼容性与安全

- 原 Workstream/Worktree 生命周期接口和 attention front matter 保持兼容；不要求旧项目批量修改 attention。
- 多个活动 Workstream 是正常项目状态，不再作为 `Ambiguous`；只有真正的显式选择冲突才报错。
- 默认 JSON 不包含任一 Workstream 正文、read_scope、reference、output 或专属 worklog 内容，降低 AI 上下文污染风险。

### 验证

- 新增 global-only、pointer-only、Current Task、显式选择、verified worktree、冲突/无效选择和专属预算隔离测试。
- 完整测试、Python 3.10、升级矩阵、模板/strict check、wheel 隔离安装和生产 console-script smoke 见 WS006 发布证据。

## v0.0.3.54 — 2026-08-04

### 新增

- 新增 `acf workstream reserve`：在 primary branch 上预约并提交唯一 Workstream 编号，扫描 active/archive/index、Git refs、worktree registry 和 operation journal；创建 Workstream 时不隐式创建 branch/worktree。
- 新增 `acf worktree create|attach|verify|list|audit|sync|merge-plan|merge|close|resume`，覆盖正式 Workstream 与分类非 Workstream 的完整 Git worktree 生命周期。
- 新增 `.acf/project.toml` 可选 Git 配置、Git common-dir operation journal、registry 和分层操作锁。
- 新增冲突预演、冻结 source/base commit、`--no-ff` 合并、部分失败恢复和幂等关闭。
- 新增 `docs/Worktree_Lifecycle.md` 教程、真实 Git 仓库测试矩阵和安装态完整生命周期 smoke。

### 兼容性

- 原 `acf workstream add`、状态流转、guard、archive 及不创建 worktree 的项目逻辑保持不变。
- 未配置或未调用 `acf worktree` 时，旧项目不依赖 Git worktree 配置。
- 支持 Python 3.10 及以上；Python 3.10 核心矩阵 46/46 通过。

### 安全边界

- 所有 Git 写命令默认只输出计划，显式 `--apply` 才执行。
- 不自动执行 `stash`、`reset`、`clean`、`rebase`、`branch -D`、`worktree remove --force`、`push` 或冲突解决。
- 错误仓库、detached HEAD、dirty 状态、路径占用、分支占用、primary 前进和内容冲突均 fail-closed。

### 验证

- 完整测试：353/353。
- 新增 worktree 生命周期测试：34/34。
- 完整旧项目 upgrade matrix、模板检查、dogfooding strict check、源码安装态 smoke、wheel 隔离安装 smoke 和生产 `acf.exe` 生命周期 smoke 全部通过。
- 发布 merge commit：`c16e0d1925ae444bec74ecdd4eeea72b74f873e5`。

## v0.0.3.53 — 2026-08-04

- 完善 Workstream guard 文件集强验收、旧项目升级迁移说明和注意力路由。
- 明确裸 `guard` / `--from-git` 仅用于快速查看；完成与状态切换优先使用 `--files`。

## v0.0.3.52 — 2026-06-09

- 发布旧项目升级审计、Workstream-first 上下文入口和模块化 CLI 稳定基线。
- 提供 `upgrade --plan --json`、全局项目日志盘点及稳定安装入口。
