# WS028 Desktop Automation Plan

## 1. 运行架构

- qd-t113：只运行 `D:\PROJECT\desktop-automation`，负责每 600 秒检查 ChatGPT 桌面对话是否空闲并发送下一提示词。
- qd-scienco：保存 ACF 源码与固定 WS028 worktree，所有源码、测试、Git 和 ACF 操作只通过 `@DevSpace Local` 执行。
- 目标对话：`ACF持续开发中央调度V3`；desktop-automation task id 继续使用 `acf-central-v2`。
- desktop-automation task：`acf-central-v2`，profile=`production`；已在 qd-t113 启动、启用并恢复，初始临时提示词已有自动发送记录。
- 旧 Scheduled Task `6ac1cbb705788190afa666a0741323a3` 保持 disabled，避免两个唤醒入口同时驱动同一 checkout。

10 分钟是检查间隔，不是 agent 的执行期限。对话仍在运行或排队时不追加提示词；错过周期不补发。

准备验收已确认 SSH stop probe 可用，并以只读方式定位目标对话。用户批准后 qd-t113 已执行 `start`、`enable acf-central-v2`、`resume acf-central-v2`。

## 2. 提示词策略

采用“一条临时接管提示词 + 一条固定循环提示词”：

1. 临时提示词 `acf-m31-recover-1` 只发送一次，用于读取固定台账、恢复真实现场并完成第一个独立 M3.1 子任务。
2. 临时提示词确认发送后即消耗，不代表任务成功。后续固定循环必须核验该轮产物、hash、测试、receipt 和 ACF 状态。
3. 不预排多条阶段特定临时提示词，避免前一阶段失败后后续提示词误判已完成。
4. 固定循环始终从 `PROGRESS.md` 的首个未完成且合法项目选择一个独立子任务。

候选文本保存在 `CANDIDATE_PROMPTS.md`。计划、阶段顺序、完成门禁或环境事实变化时，当前执行者必须同步更新 `PROGRESS.md`、本文件和候选提示词。由于 qd-t113 与源码电脑分离，源码侧文件不会自动改写 qd-t113 的已导入 TOML；若固定循环本身已不再安全，必须在 `PROGRESS.md` 记录 `prompt_sync_required=true`、替代文本和原因，等待具备 qd-t113 权限的执行者同步后再继续。普通下一步变化由固定循环动态读取台账，不要求每轮同步配置。

## 3. 每轮协议

1. 进入固定 existing checkout，读取根 `AGENTS.md`、`docs/ai/AGENTS.md`、`PROGRESS.md`、本文件和 `CANDIDATE_PROMPTS.md`。
2. fresh 运行 workstream status/context、Git top-level/common-dir/branch/HEAD/status，并核验 ACF doctor/prompt、Agent、claim、execution、physical process、effect journal。
3. 对前一轮做结果核验：文件存在且 hash/内容符合预期、测试回执可定位、Git/ACF 终态真实存在。不得因为提示词已发送、Agent completed 或 generation 增长就推断产品完成。
4. 若存在健康 Writer，观察并让行；状态不明先恢复或 reconcile。Host 写入和 mutating Codex 都是 Writer，同 checkout 同时只允许一个。
5. 从 `PROGRESS.md` 首个未完成项中选择一个可独立修改、验证和记录的子任务。禁止只返回计划，也禁止一次承担整个阶段。
6. 先完成匹配的精确测试；只按影响补 focused、compile、check、diff、guard。相同 source manifest 不重复跑完整 suite；完整 suite 仅在阶段最终 manifest 冻结后执行一次。
7. 结束前更新 `PROGRESS.md`：实际修改文件与 SHA256、命令与退出码、测试数、Reviewer/receipt、ACF generation/owner/lease/effects、阻塞与唯一下一步。计划变化时再更新本文件和候选提示词。
8. 写入轮必须 ACF checkpoint 并 graceful release/handoff；DevSpace work run 正常 terminal。确认没有 Agent、claim、execution、effect、lease 或物理残留。

## 4. 阶段顺序

### A. M3.1 gate closure

scope/source-map、CLI snapshot、bounded enumeration、transaction storage/immutable publication/canonical record decode-read/optional observation/runtime locator safety/exact artifact verification/exact canonical CAS、canonical/transaction-package contracts、guard-publication contract/revision-0 initialization I/O/normal CAS、guard-proposal cancellation pure contract、candidate-marker contract/pure builder/staging/stable publication I/O、candidate lookup pending pure builder、initial-guard lookup pending pure builder、live transaction-guard/live-guard publication I/O、guard-proposal、cancellation-chain I/O、candidate pending publication、lookup-authority CAS、initial-guard publication snapshot verifier、durable snapshot reader、target before-image verifier、branch-1 pending persistence、branch-2 resume 与 branch-3 completion 的 seam-preserving implementation、pure operation identity、pure request payload digest、pure request/checkpoint validation、caller-request locator closure、caller-request envelope contract closure、caller-request decoder closure、caller-request durable bind closure、terminal receipt identity/digest/locator closure、terminal receipt schema constants closure、shared cancellation-pointer validator closure、terminal receipt validator/builder/package/request-binding/publisher closure、cleanup-intent identity/digest、cleanup validator、cleanup builder、reservation responsibility observer、operation-owned validator、own-guard recovery orchestration、direct operation lookup、direct request lookup、terminal preparation replay、runtime Git observation parser、pure workspace-components/fingerprint contract closure、prepared workspace exact reopen verifier 与 immutable publisher、pure effect journal/contract/snapshot closure、operation query command adapter、pure runtime Git status parser closure、stable Git HEAD/index sampler implementation、lookup-authority clean-state、generic transitions/initialization I/O、guard-recovery dataclass/pure classifier closure，以及 initial-guard pure builder 已于 2026-10-10 完成。后续依次执行其余兼容 façade 模块拆分、精确门禁、focused/full validation、Reviewer、bounded commit 和 handoff。每轮只做其中一个可独立验收项。

模块拆分冻结为：transaction storage、transaction contracts、transaction guard、transaction guard recovery、pure operation、runtime workspace、operation command adapter。`continuation_transaction.py` 与 `commands/continuation_recovery.py` 保留兼容 façade/re-export，现有调用方不批量改 import。拆分顺序优先消除共享低层依赖，再移动上层 contract/orchestration；任何轮次不得形成 façade ↔ 新模块循环导入。所有新旧模块都必须低于仓库 2000 行门禁。

storage foundation 当前承接 rollback-specific error、`FileSnapshot`、snapshot/write-all/atomic-restore、exact-byte immutable create/replay、strict canonical record decode/read、optional absent/unknown/present observation、runtime locator safety、exact artifact byte verification 与 exact canonical CAS；contracts foundation 承接共享 errors、validation/projection/locator primitives、Windows reserved-name 集合、byte-unique JSON、domain-separated digest、transaction-package pure validation closure、shared `_validate_guard_cancellation_pointer` 与 pure effect journal/contract/snapshot closure；guard foundation 已承接 guard-publication contract/revision-0 initialization I/O/normal CAS、guard-proposal cancellation pure contract、candidate-marker contract/pure builder/operation-local staging/stable publication I/O、candidate lookup-authority pending pure builder、live transaction-guard/live-guard publication I/O，以及 guard-proposal、cancellation-chain I/O、candidate pending publication 与 lookup-authority CAS 的 seam-preserving implementation、canonical live-guard locator、initial-guard pure builder、lookup-authority clean-state、clean epoch-1 initialization I/O与 generic begin-create/complete transitions，并从 contracts 同对象导入 cancellation-pointer helper；guard-recovery foundation 已承接两个 frozen recovery dataclass、candidate-publication lineage、initial package/guard/pending bindings、initial-guard lookup-authority pending pure builder、pure recovery classifier、exact initial proposal/live/lookup snapshot verifier、durable recovery snapshot reader、target before-image verifier、branch-1 pending persistence、branch-2 resume 与 branch-3 completion，均由原 transaction 模块兼容导出。`continuation_operation.py` 已承接 pure finalize-scope/operation identity、request payload digest、request/checkpoint validation、caller-request locator、纯 envelope contract、decoder、durable bind implementation、terminal receipt identity/digest/locator/schema constants、`validate_terminal_receipt`、`build_terminal_receipt`、两项 binding、`_publish_terminal_receipt` durable create/replay implementation，以及 cleanup intent fields/digest、`CLEANUP_RECORD_FIELDS`、`validate_terminal_cleanup`、`build_terminal_cleanup`、`_observe_terminal_reservation_responsibility` 只读 durable implementation 与 `_validate_terminal_reservation_responsibility` operation-owned assertion；transaction façade 对 caller-request bind 动态注入 resolver/publisher，对 terminal publisher 动态注入 resolver/canonical reader/immutable publisher，对 reservation observer 动态注入 resolver/canonical decoder，对 operation-owned validator 动态注入当前公开 observer，其余对象同对象兼容导入，operation 不依赖 storage。`_WINDOWS_RESERVED_BASENAMES` 与 `_validate_guard_cancellation_pointer` 位于 contracts，并由对应模块同对象兼容导入。guard-recovery foundation 另已承接 `_recover_terminal_own_guard` recovery orchestration；transaction façade 动态注入当前 storage/guard/operation seams。`continuation_operation.py` 另已承接 `_direct_lookup_operation`、`_direct_lookup_request` 与 `_replay_terminal_preparation` 三项只读 implementation；transaction façade 保留 public wrappers，并分别动态注入 exact lookup seams，以及 resolver、optional canonical observer、public request lookup 与 package/request binding validator。`continuation_runtime_workspace.py` 已承接 `RuntimeGitIndexStageEntry`、repository-relative path helpers、byte-faithful index-stage parser、fixed-HEAD tree validator，以及九项 workspace constants、structure/copy helpers、component validation/digests、fingerprint build/validation、snapshot digest 与 prepared metadata/binding validators；transaction façade 均保持同对象兼容导入。`continuation_runtime_workspace.py` 另已承接 `_verify_prepared_workspace_components` exact immutable reopen implementation 与 `_publish_prepared_workspace_components` immutable create/reopen implementation；transaction façade 保留 public wrappers，并分别动态注入当前 resolver/exact-artifact 与 resolver/immutable-publisher seams。effect constants/functions 现由 transaction façade 从 contracts 同对象兼容导入，transaction 已降至 1827 行并关闭自身 2000 行门禁。`commands/continuation_operation.py` 已承接 operation query result/observation/command implementation；recovery façade 保留 public command、`_query_record` patch seam 与 parser registration，并逐调用动态注入 current core/query reader/lock timeout，当前为 2790 行。generation 116 已将 `_FULL_GIT_OBJECT_ID_RE`、runtime observation error/candidate/stable-observation dataclasses、HEAD/status parsers 与 index-flag validator 同对象迁入 runtime-workspace；generation 117 已将 `_sample_stable_git_head_index` implementation 迁入 runtime-workspace，并由 recovery public wrapper 动态注入 current capture/monotonic/timeout seams，recovery façade 当前为 2333 行。fresh source-map 显示下一最小独立边界是 `_run_runtime_git_bytes`；下一轮只迁移该 capture implementation，并由 recovery public wrapper 动态注入 current modules/helpers/max-output/cleanup-timeout seams。Windows Job helper implementations、constants、stable/workspace content sampler 与 reconcile/recover orchestration均不动。

Generation 118 已完成 `_run_runtime_git_bytes` bounded binary capture/process cleanup 边界。Generation 119 随后只迁移 234 行 `_build_current_runtime_workspace_components` implementation 至 `continuation_runtime_workspace.py` 私有 helper；recovery façade 保留薄 wrapper，并逐调用动态注入 current deadline/node/staged-blob/workspace-content digest 与 component-validator seams。node/blob implementations、public samplers、Windows Job helpers、常量、reconcile/recover orchestration与其他 durable I/O 均未移动。runtime-workspace 当前 1637 行，recovery façade 当前 1975 行，transaction façade 1827 行；精确 package-size、package import 与 discovery metadata 三项测试均通过，所有 `ai_context_framework/**/*.py` 已低于 2000 行门禁。Generation 120 已完成 post-refactor operation-query focused、CLI snapshot/runtime contract/package skeleton/import/discovery、py_compile/compileall、template/strict/diff，并在无源码修复时冻结 HEAD `c176d2564ae2ba9b7c896c135069c4c13b5138e7` 上的 13-entry source manifest，digest=`ec0fd63107fc1ce941034bfecc3e769f6725717cef5051dd6c96122d62fba979`。Generation 121 在该 frozen input 上单次运行完整 `uv run python -m unittest`；受管命令约 57 分 47 秒、exit `0`，不重跑。Generation 122 已确认 setuptools `83.0.0` 的 manifest writer 使用 `"\n".join(contents)` 且不追加末尾 LF，当前和最近 5 个 Git 历史 `SOURCES.txt` 也都采用该格式；精确 package discovery 门禁 `Ran 1 test ... OK` 且测试前后 bytes 不变。post-suite 13-entry manifest 已冻结为 `21c559c5345ebdbf2ba79376d7cf8d7ae022fc0ddfdf5780b97a40dc4c143ec4`。Generation 123 已复算该 manifest、通过最终 18 文件 exact guard，并仅显式 stage 获准的 M3.1 文件形成 bounded local commit `58afb443672d249afc7e92907135aaf8cd34819d`（`feat(continuation): expose operation query commands`）；外部 `.gitignore` 未纳入，未重跑 full unittest，未 push/tag/publish。Generation 124 已完成 M3.2 recover/abort frozen-contract/source-map。Generation 125 已实现首个 terminal receipt exact own-guard `operation recover` 纵向切片：foundation command 936 行、recovery façade 1983 行，30 项 CLI focused、19 项底层 recovery focused、CLI snapshot 与 package size/import/discovery 门禁通过；initial publication recovery、original recovery→prepared 与 owner-authenticated abort 均保留为后续独立切片。本段替代 generation 124 的“terminal repair CLI 下一步”描述。

Generation 126 已把 Protocol §3.1 same-lock context、refresh、durable-proof collector 与 branch1/2/3 helpers 接入显式 recover：branch2、branch3 与 published replay 已闭合；branch1 required-proof enforcement 已接通，但 Gate B0 要求的 fresh PATH/scheduler/fixed-script/live-process/source-checkout legacy-writer verifier 尚不存在，因此默认保持 fail-closed，禁止用 reservation/target classification 冒充该证明。

Generation 127 已新增 `continuation_legacy_writer.py` fresh admission foundation：逐次发现 PATH、Scheduled Task、startup/fixed script、live process 与 editable source deployment，并绑定 frozen global v0.0.3.102 与当前 editable candidate exact identity。当前主机 actual disposable matrix 证明 global v0.0.3.102 `continuation init --force` 会以 exit 0 改写 v2 `control.json/state.json/workspace.json`，所以 branch1 真实 admission 保持 false；unknown/unlisted/incomplete 也全部 fail closed。该 verifier 已通过动态 façade seam 接入 branch1，所有 package 模块继续低于 2000 行。

Generation 128 已实现 original recovery/review → prepared：在同一 task-state lock 内 fresh 验证 current owner、published initial lineage、receipt absence、完整 reverse hash-chain consumed guard history 与六项 all-before；仅按 immutable successor proposal → exact guard/update pending → live guard CAS → lookup clean 的顺序推进 metadata。proposal/pending/live-CAS/completion 四类 response-loss prefix均可安全重放；active resolution、current/historical commit-started、third target state、broken history、unrelated pending、unknown owner与 stale CAS均在业务写前拒绝。operation command / recovery façade继续低于 2000 行，query命令保持只读。

Generation 129 已实现 owner-authenticated abort：新增独立 `commands/continuation_abort.py` command adapter承接 parser与有界 orchestration，避免把既有 operation/recovery façade推过 2000 行。exact prepared/original operation在同一 task-state lock内 fresh验证 owner capability/credential/lease/generation/runner/context-id、published initial lineage、完整 consumed history、六项 all-before与 exact guard/authority CAS；随后严格按 immutable `aborted/owner_authorized_abort` receipt → durable cleanup/index/handoff + fully-accounted operation-owned reservation responsibility → exact own-guard clear 顺序收口。receipt durable后的 response loss允许 ownerless只续同一 terminal responsibility prefix；owner-context不撤销、successor不清、业务targets不写。公开 result已用四类真实实例通过 frozen `operation-result.v1`，所有 package模块继续低于 2000 行。

Generation 130 已完成 M3.2 closure focused/static/exact validation并冻结最终 source manifest：operation query/recover/abort 56/56、terminal responsibility 19/19、CLI/runtime/package 6/6、compile/template/strict/diff与15文件exact guard全部PASS；产品、测试、fixture与package metadata source bytes均未变化。最终16-entry manifest在HEAD `58afb443672d249afc7e92907135aaf8cd34819d`上的digest为`c5f0b0dfee81c3e4ac5405b6d6e1a089eb19156029ab1618e622824c7a8c9751`。下一轮只允许先复算匹配该输入，再单次运行完整unittest。

Generation 131 已在上述 frozen input 上完成唯一一次完整 unittest：原 DevSpace process receipt exit=`0`、elapsed=`8051240ms`，因此 suite 成功退出已证实；终端文本过回放窗口，精确测试数保持 UNKNOWN 且未重跑。suite 后15个source/test entries不变，只有 tracked `SOURCES.txt` 将 `tests/test_continuation_legacy_writer.py` 从手工插入位置移动到 setuptools 字典序位置；当前 raw post-suite manifest候选为`294b712436c6967d7d8b90a8d853cbee803cbf823c5a40ab6d4858e5d9d1180e`。下一独立轮只做该 metadata canonicalization确认与post-suite manifest freeze。

Generation 132 已以当前 uv 隔离 build environment 的 setuptools `84.0.0` 源码和 exact in-memory replay确认 suite 后 `SOURCES.txt` 是 canonical output：`manifest_maker` 先按 `FileList.sort()` / `remove_duplicates()` 排序，再 normalize为POSIX路径，并以 `"\n".join(contents)` 无末尾LF写入。pre-suite SHA `bb927b...` 经该算法只交换两个相邻测试路径，精确产生 current SHA `2463ad...`，再次排序幂等；其余15个source/test entries与HEAD均未漂移。M3.2 post-suite 16-entry manifest已正式冻结为`294b712436c6967d7d8b90a8d853cbee803cbf823c5a40ab6d4858e5d9d1180e`。

### B. M3.2 operation recover / abort

M3.1 已由 commit `58afb443672d249afc7e92907135aaf8cd34819d` 闭合。M3.2 按以下串行顺序推进，每轮仍只做一个独立子任务：

1. **DONE Generation 125 — Terminal exact own-guard recover CLI（首切片）**：`acf continuation operation recover <path> --task-id ... --operation-id ... --json` 只处理 immutable terminal receipt 已存在而 exact own guard/cleanup responsibility 未完全收口的前缀。复用 direct operation lookup、held task lock、`recover_terminal_own_guard` 和现有 operation-result envelope；只允许 cleanup/lookup-authority/exact guard metadata 变化，business writes=0、formal operation count 不变、normal write authority=false。guard absent 为只读 replay；successor guard保留；不接受 request-id mutation，也不要求 current owner-file。command foundation 与 parser helper 下沉后 recovery façade 仍为 1983 行，所有 package 模块继续 ≤2000 行。
2. **DONE Generations 126–127 — Initial publication metadata recover**：same-lock branch1/branch2/branch3 与 published replay 已接入并验证。branch1 仅在 fresh Gate B0 admission PASS 时建立 pending；当前主机因 exact global v0.0.3.102 legacy writer 可达且 actual `init --force` probe 会改写 v2 namespace而保持零写拒绝。该环境事实不被 reservation/target classification、stored digest 或 pure plan 覆盖。
3. **DONE Generation 128 — Original recovery→prepared**：仅 original plan、resolution_id=null、commit_started=false 的 needs_recovery/needs_workspace_review/needs_review，在同锁验证完整 consumed history、published initial lineage、all-before、current owner capability/credential/lease/generation 后 CAS 到 prepared。response-loss prepared replay不重复 revision或timestamp；commit_started=true、active resolution、third state、broken history、unrelated pending或 unknown evidence均零写拒绝。
4. **DONE Generation 129 — Owner-authenticated abort**：在 exact prepared/original 上重新执行 fresh owner/publication/history/all-before proof；先 immutable 发布 `aborted/owner_authorized_abort` receipt，再 durable 记录 cleanup/index/handoff 与 fully-accounted reservation responsibility，最后清 exact own guard。owner-context保持、successor保护、commit_started不回退、business targets零写；terminal response-loss只续同一 receipt/responsibility前缀。
5. **DONE Generation 130 — M3.2 closure validation / manifest freeze**：operation query/recover/abort focused、terminal responsibility、CLI snapshot、runtime/package、compile/template/strict/diff/exact guard全部通过，且无需源码修复；最终16-entry source manifest已冻结为`c5f0b0dfee81c3e4ac5405b6d6e1a089eb19156029ab1618e622824c7a8c9751`。
6. **DONE Generation 131 — Frozen-manifest full validation**：唯一完整`uv run python -m unittest`受管进程exit=`0`；原始`Ran N tests`摘要不可回放，测试数量保持UNKNOWN，不重跑。suite仅重排tracked `SOURCES.txt`的一行，15个source/test entries与HEAD未漂移。
7. **DONE Generation 132 — Post-suite metadata canonicalization / manifest freeze**：setuptools `84.0.0` source与pure in-memory replay精确证明当前`SOURCES.txt`为canonical sorted/no-final-LF output；15个source/test entries未漂移，post-suite 16-entry manifest已冻结为`294b712436c6967d7d8b90a8d853cbee803cbf823c5a40ab6d4858e5d9d1180e`。
8. **DONE Generation 133 — M3.2 bounded local commit**：复算匹配HEAD/post-suite manifest、通过最终15文件exact guard，仅显式stage获准路径并形成local commit `feat(continuation): add operation recovery and abort`；外部`.gitignore`保持unstaged，未重跑测试、push/tag/publish或进入后续功能。
9. **NEXT — Remaining Phase B source-map**：只做 `operation list/resolve` frozen-contract、调用图、现有 primitive、权限/失败分类、负控 inventory 与首个最小纵向切片 source-map；不得同轮实现 resolve、workspace review、migration 或 Phase C。

当前 parser 为 find/status/diagnose/recover/abort；query 命令必须永久 read-only。`commands/continuation_operation.py` 承接 query/recover foundation，`commands/continuation_recovery.py` 保留 compatibility façade，`commands/continuation_abort.py` 承接 parser与 owner-abort orchestration；不得形成 façade ↔ foundation 循环导入。当前行数为 abort adapter 664、operation command 1945、recovery façade 1989、guard-recovery foundation 1687、transaction façade 1861、legacy-writer foundation 931，所有 package 模块仍须 ≤2000 行。M3.2已由 bounded local commit闭合；下一轮只做 `operation list/resolve` source-map，不得借规划轮实现 business roll-forward、workspace review、migration、resolution 或 Phase C。

### C. 剩余 Phase B

按冻结计划和最新 authority 逐项完成 operation list/resolve、workspace review、index repair、resumable migration、resolution package、storage/classification/durability 与 counterexample 验证。下一独立轮只对 `operation list/resolve` 做 frozen-contract/source-map，先确定 read-only list 与 crash-resilient resolve 的边界和首个最小切片；具体实现拆分必须以真实代码为准，不把本文件的高层顺序当作已完成事实。

### D. Phase B closure

完成 mission-wide 门禁、文档与证据整理、最后有界提交、ACF release 和无残留检查。Phase C 不属于本任务。

## 5. 阻塞与异常

- 权限不足、关键需求缺失、源码或连接不可用：记录原始错误、影响范围、已尝试动作、需要的人工决策和仍可安全推进项；不得生成完成证据。
- 同一失败反复出现：停止无信息增量的重试，记录稳定复现和需要变更的策略；选择同 Gate 下其他安全子任务，或 checkpoint/release。
- 命令或响应丢失：先根据 operation/request identity、Git、ACF 和物理进程 reconcile；不得盲目重放不确定 mutation。
- 只有外部等待且没有真实缺口：明确记录等待条件并正常 handoff，不制造忙碌工作。
- P0/P1、数据损坏风险或合同冲突：优先修复或 fail closed；P2/P3 记录后不应无故打断当前最小任务。

## 6. Git 与发布边界

- 只显式 stage 获准文件；禁止 `git add .`、`git add -A`、`commit -a`。
- 保留外部 `.gitignore`；egg-info 的 stat/line-ending 噪声不纳入。受版本控制且 package discovery 明确读取的 `SOURCES.txt` 在新增真实模块时必须正式 scope-add 并同步，不能把真实元数据缺口误判为噪声。
- 可以形成经验证的 bounded local commit。
- 不得 push、tag、发布 PyPI、更新全局 ACF、修改其他仓库或生产环境。
- 不得进入 Phase C。

## 7. 停止协议

只有 `PROGRESS.md` 的 mission-wide 完成门禁全部有真实证据后，有权限的 qd-scienco 执行者才可创建：

`D:\PROJECT\Tools\ai-context-framework_worktrees\ws028-phase-b-durable-finalize-infrastructure\.omx\desktop-automation\acf-central-v2\stop.txt`

并把工具附加的停止标识作为最终回答最后一个非空行。监控程序只检查文件，不创建或删除。阻塞、单轮完成、单阶段完成、测试通过或 checkpoint 均不得触发停止。
