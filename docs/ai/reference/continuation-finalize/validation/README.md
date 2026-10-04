# WS027 公共合同有界回归

2026-10-04 从 `5f8501817394c542c3ba464cc045e58e20335cf0` 重新核验全局 Task_Plan 针对 `3c72a1567` 的四项历史 P1。后续已有合同修复，本轮补足真实 v1 loader 默认值对照、checkpoint 每字段结构/摘要绑定、abort proof 状态交集与 orphan v2 namespace 反例；保留既有未跟踪 caller fixture helper。证据与交接见 [Four_P1_Reverification.md](Four_P1_Reverification.md)。

```powershell
uv run python -B docs/ai/reference/continuation-finalize/validation/four_p1_reverification.py
$LASTEXITCODE
```

focused 4 tests 也由 closure test_19 调用；所有 task-state 输入仅在内存中，原生 schema 反例不重写 fixture，不作 Phase B/C 或 whole-Gate 通过声明。

最新 whole-Gate P1 follow-up 新增完整 effect-journal coverage 与 original handoff final-state/public-outcome 映射 oracle：

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/effect_handoff_contract_regression.py
$LASTEXITCODE
```

该 focused regression 固定 omitted prepared effect、mixed unresolved contracts、journal revision/semantic drift、257 entries、duplicate effect ID，以及 running/waiting_external/reconciling 的 exact final-state→last_run/receipt/wrapper mapping。它只证明 Gate B0 冻结合同，不证明 Phase B/C runtime durability。

当前 Authority Plan follow-up 的起始 HEAD 为 `4328d53043d0a48480225a1c90375ebd77ce924d`。Authority Plan §5 的 scope/operation IDs 现在逐项引用 ADR-0008 与 Schema Catalog 的 domain-separated canonical typed JSON projections；§15 明确 v1 在 candidate marker、guard-publication record 或 transaction guard 发布前拒绝任何 submodule/gitlink，未来支持须版本化。`authority_plan_regression.py` 固定两项断言并从指定 Git object 读取 baseline：

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/authority_plan_regression.py
$LASTEXITCODE
uv run python docs/ai/reference/continuation-finalize/validation/authority_plan_regression.py --baseline-ref 4328d53043d0a48480225a1c90375ebd77ce924d
$LASTEXITCODE
```

预期 exit=0、1；baseline 必须恰有两项 finding assertions 失败且 errors=0。该回归只核对合同文本与其权威投影，不能证明运行时实现、Phase B/C 或 Gate B0 通过。

上一 checkpoint 从 `e3cf9015a2b9e279117342f9ee37b11450683827` 仅修复 reviewer `exec_01d2b460b7f740eda4c0c2a616682e9b` 的两项 P1：file leaf/content witness 统一 frozen domain，父摘要自底向上更新；v1 prepare/recovery 拒绝任何 submodule/gitlink。当前 native schema 验证为 36 concrete schemas + common、345 instances、5 copy assertions、3 dialect probes。新增 focused 5项及起始 HEAD 精确两项失败负控见 [Workspace_Content_Submodule_Evidence.md](Workspace_Content_Submodule_Evidence.md)。ADR-0008 保持 Proposed，等待 fresh independent whole-Gate review。

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/workspace_content_regression.py
$LASTEXITCODE
uv run python docs/ai/reference/continuation-finalize/validation/workspace_content_regression.py --baseline-ref e3cf9015a2b9e279117342f9ee37b11450683827
$LASTEXITCODE
```

预期依次 exit=0、1；负控必须 tests=2、failures=2、errors=0，并先成功验证 baseline 的既有完整正例。向量固定提交，测试不重生成；raw leaf 即使父摘要自洽也拒绝，dirty internal WIP 的不同 bytes 即使旧 fingerprint 相同也均拒绝。以下保留前次 checkpoint 的有界历史证据。

本轮从 `7b26fe706cc191f9cffd57c626eb084b9a464806` 修复 Protocol §3.1 分支3的 review-only workspace/HEAD/Effect 漂移死端：exact consumed initial guard、identity/lineage、receipt absence 与六项 all-before 保持时，先完成 publication metadata，再经既有 fresh owner abort 或外部 resolution gates 收口。保留真实 review/freeze/no authority。精确证据见 [Initial_Live_Guard_Review_Drift_Evidence.md](Initial_Live_Guard_Review_Drift_Evidence.md)；前次 checkpoint 的历史证据见 [Initial_Live_Guard_Evidence.md](Initial_Live_Guard_Evidence.md)。public result 新增可选 typed effect_observation，package/publication/guard 的 schemas/digest projections 不变。focused 13项为 stdlib-only 合同 oracle，不证明生产执行或 Gate B0 通过。

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/initial_live_guard_regression.py
$LASTEXITCODE
uv run python docs/ai/reference/continuation-finalize/validation/initial_live_guard_regression.py --baseline-ref 7b26fe706cc191f9cffd57c626eb084b9a464806
$LASTEXITCODE
```

正控 exit=0；负控只读起始 HEAD 既有 Protocol，预期 exit=1，具体检出旧分支要求 prepare observation equality、没有 review-only drift 出口；不把缺文件/解析失败算作负控成功。

当前两项 final P1 修复从 `1d87e6e2e1435b619730260e9fa91842dcdbcecb` 开始；权威为 Protocol §3.2 与 Schema Catalog 的 typed evidence projections。精确 changed files/退出码/边界见 [Final_P1_Evidence.md](Final_P1_Evidence.md)。新增外部取消 approval/fence/terminal 路径与 snapshot/measurement 底层复算固定向量，ADR 保持 Proposed，无 Phase B/C runtime。当前 36 concrete schemas、335 instances、5 copy assertions、3 dialect probes；P1 19（内含 final 6族）、closure 18（内含完整 P1）、public 19、migration 12。

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --final-p1-only
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --final-p1-only --baseline-ref 1d87e6e2e1435b619730260e9fa91842dcdbcecb
```

预期依次 exit=0、1；负控只读取旧 Protocol/catalog/既有 schemas，两个 existing-contract subtest 分别检测无外部取消终结边、无两项 typed digest 投影，不能以新增文件缺失冒充失败。fixed golden vectors 不在测试时重生成；native Test-Json 对完整 leaf/parent 正例验证结构，Python oracle 在原生结构正例上验证跨记录与实际 content witness 的底层 binding。

当前 74ed612 whole-Gate P1 pending cancellation 修复见 [Pending_Guard_Cancellation_Evidence.md](Pending_Guard_Cancellation_Evidence.md)，行为唯一权威为 Protocol §6.1.1。后续 task-instance-wide request-ID binding 补充直接复用既有 caller-request envelope/schema：稳定 locator `continuation/requests/<client_request_id>.json` 在 operation lookup 前查重，跨 lease/generation 同 ID 改 digest 固定 conflict。34 concrete schemas / 294 instances / 5 copy assertions / 3 probes，P1 14 tests，migration 11、closure 18（test_18 含完整 P1 suite）、public 19。下方之前轮次是历史证据。

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --request-binding-only
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --request-binding-only --baseline-ref 89229963ed71eb4f731bee1b05435e7c4f5e16ee
```

依次预期 exit=0、1；固定基线必须因缺少 task-instance-wide request binding 规则而失败，不能以 missing-file 充当负控。

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --cancellation-only
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --cancellation-only --baseline-ref 74ed612
```

预期依次 exit=0、1；固定基线只检查已有 Protocol/lookup-authority，准确检测 publishing pending A 缺少取消路径，不读 baseline 新增文件、不改 Git 状态。完整正控继续使用既有 schema/P1/migration/closure/public 命令。

当前 99cfd3f 两项 followup 见 [Proposal_ReadOnly_Fix_Evidence.md](Proposal_ReadOnly_Fix_Evidence.md)：guard-history 按 revision/digest 定位 proposal，只从 live guard 链识别消费；queried/replayed 的三项 change lists 为空。新增原生实例覆盖与 P1 interrupted A→consumed B oracle；当前计数为 281 instances / 5 copy assertions / 3 probes，P1 9 tests，migration 11、closure 18（内含 P1 9项）、public 19。下段与其余旧计数是历史基线。

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --followup-only --baseline-ref 99cfd3f
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py --baseline-ref 99cfd3f
```

两条固定基线负控均预期 exit=1：分别恰好检测 revision-only proposal locator 和只读 schema 缺少 planned_runtime_changes 空约束；不是 missing-file/解析失败。正控使用下方既有全套命令。

当前 c3d6e7 whole-Gate 的两项 P1 修复见 [P1_Fix_Evidence.md](P1_Fix_Evidence.md)，行为权威为 Protocol §1.2 / §4.1。新增 exact-plan reauthorization signature/digest 投影、initial-publication guard history hash 链、guard 消费 pointer 与 terminal audit；没有 Phase B/C executor。下方各历史轮次的计数/范围只适用于其标注基线；本轮为 268 schema instances / 5 copy assertions / 3 dialect probes，migration 11、closure 18（内含 P1 的6项）、public contract 19 tests。

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --baseline-ref c3d6e7f5d64bd418b1ea137429ad518895b0a20d
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --baseline-ref c3d6e7f5d64bd418b1ea137429ad518895b0a20d --negative-controls
```

逐条检查 `$LASTEXITCODE`：依次预期 0、1（P1-A/P1-B 两项 existing-semantics failures）、0（逐项确认旧缺陷）。baseline 只读 git show，不 checkout/reset；missing-file、坏引用或解析错误不算负控成功。ADR 仍 Proposed，必须 fresh independent whole-Gate review，不能从本轮 gates 自行宣布 Gate B0 通过。

范围仅为 Test Contract topic 7 / Δ6 的公共 JSON、exit、wrapper 合同修复。权威映射为 [Protocol §12](../Protocol_State_Machine.md#12-public-result--exit-contract)；政策见 [ADR-0008 §10](../../../decisions/ADR-0008.md)。ADR 保持 Proposed，本包不宣告 Gate B0 通过，不授权 Phase B/C。

在 WS027 checkout 根目录，用原生 PowerShell 执行：

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py
$LASTEXITCODE
```

正常退出码为 0。脚本 stdlib-only、只读合同与包源码，不导入运行时、不接触 ACF ledger、不写 fixture，也不新增依赖。显式覆盖：

- AST 读取实际旧 EXIT_CHECK_FAILED/INPUT_ERROR/SAFETY_REFUSED/RUNTIME_ERROR 值与 ContinuationError/ContinuationBusy 的默认值；不执行这些类。
- 独立预期逐项对比 Protocol 唯一错误表、Schema 条件、common error 枚举，并检查 ADR 兼容表，能捕获共同的 2/3 反转；23 个具体错误均有退出码及 routing 正反例。
- 所有本目录 schema 的 JSON 解析、离线相对 `$ref`/JSON pointer、required/enums 去重与字段结构检查；对公共 schema 的存在性、调用新建计数、查询、非零状态、权限隔离和 reconciling 关键条件作固定结构断言。
- 公共结果的固定**语义投影**正反例：既有 committed/aborted query/replay、本轮 false + 历史 present、exact absence/unknown、idempotency conflict、非零可解析 JSON、exit=0 review/recovery 无写权限、正常 handoff、reconciling 和 unexpected/70。投影不是完整 result 实例；它测试规范 oracle，不证明生产 wrapper 或事务行为。
- 内存中重新引入 2/3 错误映射的 mutation 必须被断言拒绝。
- public 复审 H1/H2：保留完整 recovery/error evidence，断言实际 schema routing 条款交集与非 4 错误 fail_closed 优先级；正常 busy 仍可 retry。受限 indeterminate/null + internal_error/70 表达本轮发布效果未知，保留已证明历史结果。复审记录见 [Public_Review_Resolution.md](Public_Review_Resolution.md)。当前正控 19 tests，另覆盖 historical/receipt terminal-only domain outcome。

新 H1/H2 的 focused baseline 负控使用 migration 已提交、public 尚未修复的 HEAD（避免把新增 migration schema 的不存在混入该负控）：

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py --baseline-ref badd7387294178f7daaea3c66209a3c4ec89af2d
$LASTEXITCODE
```

预期 exit=1；完整 authorization/recovery 场景必须因实际旧 schema routing 交集为空失败，indeterminate/null 必须因实际旧 schema 类型/枚举/条件缺失失败。

修复前历史负控（读取 Git 对象，不 checkout/reset）：

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py --baseline-ref 311a7b06276ddb6f8c2ed574bfd01f6c62dedec6
$LASTEXITCODE
```

负控预期退出码 1，至少 mapping/ADR/schema critical clauses 必须失败；其旧 state_busy=2、input 类=3 不能通过独立预期。新增字段在旧合同不存在也会导致结构失败，不能把负控失败全部归因于新增字段。

完整交付检查还包括 `git diff --check`、`uv run acf check --strict --json` 与 WS027 的显式 `--files` guard；不要用裸 guard 代替文件集验收。

## 可执行 JSON Schema 实例证据

新增 [schema_instance_validation.ps1](schema_instance_validation.ps1) 使用已安装的 PowerShell 7 `Test-Json` 直接验证真实 schema 文件及离线相对引用，不实现自制 Schema 引擎，不安装 jsonschema 或其他依赖。

```powershell
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File docs/ai/reference/continuation-finalize/validation/schema_instance_validation.ps1
$LASTEXITCODE
```

[schema-instances/](schema-instances/) 内每个 `*.cases.json` 都包含可审阅的完整 instance、明确 expected_valid 和针对具体约束的 rationale；harness 不改写 fixture。当前 33 个 concrete record schema 均须有正例和针对性反例，新增/缺失 schema 或 fixture 会失败，其中 resolution-reauthorization 包含 exact-plan 有效绑定及 reason/required-binding 反例。common 只作为共享 `$defs` 验证，由单独 adapter 引用真实定义，绝不作为 concrete record 计数。另有 prefixItems/items=false 的三项 dialect 探针。解析、编译、引用失败不算反例通过。覆盖矩阵、执行结果与限制见 [Schema_Instance_Evidence.md](Schema_Instance_Evidence.md)。

present no-op locator 修复起点为 `9684b68318ea4c4ca5e17fba92b24fff8eedbdfb`。同一 harness 从既有 `transaction-package/valid-preserve-present-optional` 在内存中确定性派生 original plan、resolution intent 和 final plan，保留 original present→present、相同 digest、null after locator；逐字段校验 original before/after 精确复制及 intent→plan 内容相同。另覆盖 original no-op 后 resolution 真正写入的合法形状；original 的 present-before/same-digest write 与 absent-before write、resolution 自身的 present 写入，缺失或 null locator/digest 都必须拒绝。复制 real original write 时丢 locator、final plan 补造 no-op locator 由跨记录断言拒绝，不能从 resolution disposition 推断 original disposition。原 schema 下先运行新增回归，恰好 intent/plan 两个合法 no-op 正例失败（exit=1）；修复后 156 个静态实例 + 40 个派生实例、5 个复制断言、3 个 dialect 探针通过（exit=0）。这些是有界合同证据，不验证记录的签名真实性或新增真实事务执行。

## 已知剩余 Gate B0 验收边界与 handoff

两个 Python regression 仍不是通用 JSON Schema 引擎，不声称提供完整 Draft 2020-12 实例验证器。新增 PowerShell harness 已提供所列具体实例的原生 Draft 2020-12 验证证据；这不代表穷举所有实例/分支或 validator 官方 conformance suite。跨 record、17 个 topic、45 个 plan counterexamples 和 Δ1–Δ13 的独立 Gate review 仍需后续有权验收者完成，本轮没有重新宽泛审查或裁定其他 topic。

Windows P/R durability kill/reboot harness、actual legacy writer binary matrix、生产 wrapper 非零 JSON 消费、真正的 query/dispatch/transaction 及权限门禁行为仍是 Phase B/C 对已冻结合同的实现与证明责任。合同 regression 不能代替这些实现证据。下一步交给独立 Reviewer 验收本有界修复并汇入完整 Gate B0 评审；独立 Gate 通过及后续授权前不得开始 Phase B/C。

## Whole-Gate 七项合同 closure

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py
uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py --baseline-ref 037fe213f219d3f4af1dd00e6e9d54762f1a485e
```

当前正控预期 17 tests / exit=0；037fe21 历史只读负控覆盖原九项缺陷，eca72cab followup-only 负控捕获 guard/cleanup 两项，普通 abort transition assertion 检查新限制；不 checkout、不删除 WIP。24 个精确投影的固定 canonical wire bytes/hash 见 closure_golden_vectors.json；签名载荷向量不包含真实私钥，也不声称验证示例 signature 的真实性。finding 映射与边界见 [Gate_Review_Resolution.md](Gate_Review_Resolution.md)。实例 harness 当前 33 concrete schemas + common defs / 250 instances + 5 copy assertions + 3 probes；不替代其余跨 record/实际 kill/recovery/Windows 或整个 Gate 裁决。

## Migration config authority recovery

`migration_contract_regression.py` 固定 v1 typed source snapshot、17-field versioned mapping、task-local `migration/source-control.json` 与 `config-v2.json` authority、M2 replacement interruption 和 M3 从 snapshot/config 的恢复；非默认配置以及缺失、损坏、drift、mapping/config omission 均有正反例。当前正控预期 11 tests / exit=0。针对固定基线 `81999cdd50acdde7cf02e3492b9a8bbafd0460c0` 的 `--negative-controls` 检查应以 exit=0 报告检测到旧 migration contracts；它直接读取指定 Git object，检验旧 schema/Protocol 特征，不因 baseline 缺少新增文件而失败。当前合同证据不声称真实文件系统 create-if-absent/CAS、Windows 中断或 legacy binary 行为已经实现。

仅后续 guard 激活/cleanup 投影的 eca72cab 负控：

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py --followup-only --baseline-ref eca72cabdb108ebb836906633fda650e6c9c43a5
```

预期两项具体旧合同断言失败 / exit=1，非 missing-file error。固定 seed→cleanup bytes/hash 见 [cleanup_seed_golden.json](cleanup_seed_golden.json)。本轮响应与实例覆盖索引见 [Gate_Review_Followup.md](Gate_Review_Followup.md)。
