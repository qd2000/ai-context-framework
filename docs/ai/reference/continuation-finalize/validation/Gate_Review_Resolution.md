# WS027 Whole-Gate findings 有限修复响应

输入是 Host 报告的 fresh whole-Gate NEEDS_FIX（审查固定 f1326c7），本轮串行起始 HEAD 为 `037fe213f219d3f4af1dd00e6e9d54762f1a485e`，保留后续实例 harness。仅修复七项 finding、一个 package schema audit 条件及其证据；不重新审查其他主题，不实现 Phase B/C。ADR-0008 仍 Proposed；不能据此宣告 GATE_B0_PASS。

## Finding → 合同 → 固定正反例

| finding | 本轮修改的规范位置 | focused evidence |
|---|---|---|
| 1 resolution/authority cycle、签名载荷未定义 | Catalog Closure 精确投影；Protocol §4 unsigned intent→manifest→authority→plan→activation package；authority 改绑定 intent/id，signature_algorithm=Ed25519，签名排除自己，guard CAS 绑定 active_package_digest | closure test_1/test_9；重加反向依赖被 DAG 拒绝；改 intent 改 signed bytes，改自身 signature/digest 不改变 signed bytes；22 projection vectors 含固定 wire_hex/SHA-256 链；Schema 反例拒绝 unsigned intent authority 字段、authority final plan 字段 |
| 2 default 全 preserve 无法安全释放，缺 current-before 与 terminal mapping | Protocol §4 mixed dispositions、mode/terminal/domain 表与 reconciling 域后置条件；resolution-intent/plan 保存每项 resolution-current state/digest/blob | closure test_2 mixed 正例、all-preserve active lease/WIP overwritten/third state/restore mismatch 反例；Schema current-before 缺 blob 拒绝；restore mode mixed 拒绝 |
| 3 business allowlist 与 Phase A 不一致 | Catalog 精确六元组 R/path/key/ordinal；common logical_target 枚举；original plan/package full tuple，可选无 after-image 显式 preserve/no-op；metadata 独立 | closure test_3 静态对照实际 Phase A _paths/ReleasePlanBuilder，omission/duplicate/metadata target 拒绝；Test-Json lease/coordination omission、control 混入反例 |
| 4 request/envelope/结果/manifest/workspace identity 不精确 | request-payload schema 与 durable caller envelope 分离；v2 仅 handoff，checkpoint 不声称具备此合同；Catalog fields/domain/exclusions 与各 component typed entries/sort | closure test_4/test_9；exact bytes/base64/derived IDs/digest 正例，wrong bytes/payload change 反例；envelope locator/time 排除；七个 component 独立 golden/改值反例；Schema checkpoint 拒绝 |
| 5 historical authority snapshot 不存在 | lookup-authority schema + Protocol §6.1 init/epoch/两个 revision/clean-publishing-review/pending publication/recovery；index snapshot 必须 equal fresh revision | closure test_5 epoch/watermark/publishing/partial 反例，真实 Schema pending 缺失拒绝；Catalog snapshot/coverage/record 独立投影及 vectors |
| 6 owned terminal release/GC/accounting/crash prefixes | Protocol §8.1 pair pending 与 owned-before-candidate、terminal retained→reclaimable→partial GC→complete→released；ledger/reservation digest与 desired typed intent | closure test_6 每个 GC prerequisite 反例和全额费用（含 reclaimable/extra）；Schema publishing ledger 无 intent/released 未 GC complete 拒绝；fixed reservation/ledger/GC vectors |
| 7 public guard namespace 与 normal handoff cleanup | public schema guard_state 引用 common.guard_state（含 none fallback）；normal handoff 要求 cleanup/index/handoff terminal，held reservation 不通过；Protocol §12 同步 | public新增 test_guard_observation_and_normal_handoff_cleanup + closure test_7；真实 Schema committed guard 和 pending cleanup 拒绝；保留既有 exit4 recover/review、非4 restricted fail_closed、indeterminate/null |
| package audit：disposition 与 after-image 未配对 | transaction-package target write_after→present/blob，delete_after→absent/null；每个 prefix 显式引用完整 target 定义 | closure test_8 + Test-Json delete_after/present 反例；首跑两个反例意外接受是 prefixItems/items scope，修复引用后原反例均拒绝，未弱化测试 |

签名 golden 冻结的是 exact domain+NUL+canonical unsigned authority bytes 与 SHA-256 诊断值；示例 signature 是64字节占位值，只验证 shape/绑定，不声称已证明 Ed25519 authenticity。真正可信 key/evidence/revocation/time 与签名验证必须在 Phase B、激活和第一笔业务写之前实现/验收；不能把 authority_digest 当授权。

Legacy matrix 边界：Gate B0 冻结所有支持 binary/entrypoint 身份、哈希与零写 evidence obligations；actual binary execution 属 Phase B、任何 v2 activation 之前，除非 authority plan 显式前置。此结论已同步 ADR/Protocol/Test Contract，不宣称本轮执行 actual matrix。

## 执行入口与预期

在 checkout 根目录执行并逐条检查 `$LASTEXITCODE`：

```powershell
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File docs/ai/reference/continuation-finalize/validation/schema_instance_validation.ps1
uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py
uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py --baseline-ref 037fe213f219d3f4af1dd00e6e9d54762f1a485e
uv run python docs/ai/reference/continuation-finalize/validation/migration_contract_regression.py
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py
uv run acf check --strict --json
git.exe diff --check
```

正控实例 harness 预期25 concrete schemas + common 16 defs、92 instances +3 dialect probes / exit0；closure 9项、migration 10项、public 16项均 exit0。baseline 只读 git show，不切 checkout；预期9项具体旧缺陷断言失败 / exit1，包含原 reverse authority plan binding、default无current-before、旧 business allowlist、无 typed payload、无 lookup authority、无 terminal owned release、旧 guard ref、package缺pair及无精确投影。不是只因新增文件不存在失败。

最终提交前运行本轮完整文件清单的 WS027 显式 --files guard 和完整暂存 diff check。保留原 `.acf-b0-schema-probe.ps1` 与四项 egg-info stat-only WIP，不纳入提交。

## 本轮实际验证

2026-10-03：schema-instance harness 25 concrete schemas + common shared defs / 92 instances +3 probes，exit=0；closure 9项 exit=0；037fe21 baseline 9个预期 failure（无 missing-file error）exit=1；migration 10项 exit=0；public 16项 exit=0；strict ACF 无 errors/warnings exit=0；git diff --check exit=0；WS027 下列43文件显式 files guard exit=0、无 out-of-scope/conflict/violation。普通失败已修复复验：prefixItems 两个意外通过的反例已被原例拒绝，preserve-present/no-op 条件也有正例，新增响应文档落盘后 broken links 清零。

本轮显式文件集（guard/add 均使用这一完整清单）：

```text
docs/ai/reference/continuation-finalize/schemas/common.schema.json
docs/ai/reference/continuation-finalize/schemas/request-payload.schema.json
docs/ai/reference/continuation-finalize/schemas/caller-request.schema.json
docs/ai/reference/continuation-finalize/schemas/original-plan.schema.json
docs/ai/reference/continuation-finalize/schemas/transaction-package.schema.json
docs/ai/reference/continuation-finalize/schemas/resolution-intent.schema.json
docs/ai/reference/continuation-finalize/schemas/resolution-plan.schema.json
docs/ai/reference/continuation-finalize/schemas/resolution-authority.schema.json
docs/ai/reference/continuation-finalize/schemas/resolution-package.schema.json
docs/ai/reference/continuation-finalize/schemas/transaction-guard.schema.json
docs/ai/reference/continuation-finalize/schemas/operation-result.schema.json
docs/ai/reference/continuation-finalize/schemas/lookup-authority.schema.json
docs/ai/reference/continuation-finalize/schemas/receipt-index.schema.json
docs/ai/reference/continuation-finalize/schemas/reservation.schema.json
docs/ai/reference/continuation-finalize/schemas/reservation-ledger.schema.json
docs/ai/reference/continuation-finalize/schemas/workspace-components.schema.json
docs/ai/reference/continuation-finalize/validation/schema-instances/request-payload.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/caller-request.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/original-plan.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/transaction-package.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/resolution-intent.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/resolution-plan.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/resolution-authority.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/resolution-package.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/transaction-guard.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/receipt-index.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/reservation.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/reservation-ledger.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/lookup-authority.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/operation-result.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/common.cases.json
docs/ai/reference/continuation-finalize/validation/schema-instances/workspace-components.cases.json
docs/ai/decisions/ADR-0008.md
docs/ai/reference/Decisions_Index.md
docs/ai/reference/continuation-finalize/Schema_Catalog.md
docs/ai/reference/continuation-finalize/Protocol_State_Machine.md
docs/ai/reference/continuation-finalize/Test_Contract.md
docs/ai/reference/continuation-finalize/validation/README.md
docs/ai/reference/continuation-finalize/validation/Schema_Instance_Evidence.md
docs/ai/reference/continuation-finalize/validation/Gate_Review_Resolution.md
docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py
docs/ai/reference/continuation-finalize/validation/closure_golden_vectors.json
docs/ai/reference/continuation-finalize/validation/contract_regression.py
```

## 剩余门禁 / handoff

本 checkpoint 仍待 fresh 独立 whole-Gate Reviewer 裁决。Schema instance PASS 不证明跨 record/digest/签名/authority authentic、实际 CAS/kill/GC/recovery、path resolver 或 Windows durability；Python 断言只验证固定合同，未实现 runtime/通用 Schema engine。所有 Phase B/C 实现、实际 legacy binary fence、真实签名验证及生产 wrapper/权限证明仍未执行，不扩大到这轮 scope。
