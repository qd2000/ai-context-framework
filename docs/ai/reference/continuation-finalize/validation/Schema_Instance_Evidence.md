# WS027 可执行 JSON Schema 实例证据

## 2026-10-04 两项 P1 的最新增量

本轮起点 `c3d6e7f5d64bd418b1ea137429ad518895b0a20d`，范围及可复跑证据见 [P1_Fix_Evidence.md](P1_Fix_Evidence.md)。本节之后的轮次保留为历史记录。

PowerShell 7.6.4 / Test-Json 7.0.0.0：33 concrete schemas + shared common defs，268 instances、5 copy assertions、3 dialect probes，exit=0。复用既有 schema，未增加 runtime dependency。新增/修订 reauthorization 12 cases（expiry/revocation/credential 正例、签名与证据 shape/CAS digest/state/epoch 反例）、terminal receipt 16 cases（消费链审计、重复 digest、original 禁止审计链）、transaction guard 20 cases（三 recovery/review 的 precommit original 形状、original 禁止消费授权、initial/advanced predecessor hash 反例）。其余历史具体约束继续验证。

跨记录 equality、stale CAS、wrong owner、altered initial publication lineage、plan/package replacement、bad authenticity verifier verdict、response loss/replay 和 audit chain 由 p1 regression 的6项 deterministic tests 承担，closure 的 test_18 同时执行；这些判断不能由 JSON Schema 的 shape 通过替代。signed fixtures 的88字符签名只验证格式，真实 Ed25519、证据读取、same-lock CAS、Windows durability 与 fault injection 仍属 Phase B/C。

首轮实例证据起始 HEAD：`f1326c7190294db3b231452284378c2628e22887`。范围仅补 Gate B0 候选 schemas 的可执行实例证据；schema/Protocol 政策不变，ADR 继续 Proposed，不宣告整个 Gate B0 PASS。

## 运行与判定

在 checkout 根目录运行：

```powershell
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File docs/ai/reference/continuation-finalize/validation/schema_instance_validation.ps1
uv run python docs/ai/reference/continuation-finalize/validation/migration_contract_regression.py
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py
uv run acf check --strict --json
git.exe diff --check
```

每条命令完成后检查 `$LASTEXITCODE`。harness 使用已安装 PowerShell 7.6.4 / Microsoft.PowerShell.Utility Test-Json 7.0.0.0，直接 `-SchemaFile` 解析真实 schema 及相对 `$ref`；不会导入 ACF runtime，也不安装依赖或写文件。harness 对 case 清单和 concrete schema 清单做双向核对；每项至少一正一反，错误 expected 类型、缺失字段或重复 case 名均失败。

Draft 2020-12 探针使用 prefixItems=[const v2]、items=false、minItems=1：`["v2"]` 必须通过，`["v1"]` 和 `["v2",0]` 必须拒绝。忽略 prefixItems 的旧 dialect 无法全部通过。预期反例只接受 Test-Json 正常返回 false；非 InvalidJsonAgainstSchema 的错误或 exception 都使 harness 失败，不能把 broken ref/编译失败当正面证据。

## 静态 fixture 覆盖矩阵

每行 fixture 位于 `schema-instances/<record>.cases.json`，完整 JSON instance 随 expected_valid、case 名与 rationale 一起提交，可直接审阅。除另列行外，均为 1 正 / 1 反；反例从该行正例只改针对约束的字段，不依靠未知 schema_version 拒绝。

| concrete schema / fixture stem | 正 / 反 | 针对性反例 |
|---|---:|---|
| authority-evidence | 1 / 1 | common digest pattern |
| caller-request | 1 / 1 | checkpoint 不得 handoff disposition |
| cleanup | 1 / 1 | acknowledged 必须有 ack digest |
| control-v2 | 1 / 1 | enabled 必须有 receipt digest |
| effect-contract | 1 / 1 | uniqueItems 重复状态 |
| effect-snapshot | 1 / 1 | local_writer_live boolean 类型 |
| migration | 6 / 6 | enabled 缺 receipt；五个早期 prefix 不得 prepared |
| migration-receipt | 1 / 1 | required staged_receipt_digest |
| migration-staged-receipt | 1 / 1 | additionalProperties 拒绝 final-only receipt_digest |
| operation-result | 4 / 4 | query 无写权限；recovery/4 不 retry；recovery+auth/3 须 fail_closed；indeterminate 不伪报 false |
| original-plan | 1 / 1 | write_after 必须有 blob locator |
| receipt-index | 1 / 1 | nested entry_type 枚举 |
| reservation | 1 / 1 | operation_owned 必须有 operation ID |
| reservation-ledger | 1 / 1 | nested reserved_bytes 非负 |
| resolution-authority | 1 / 1 | signed record 必须有 signature |
| resolution-plan | 1 / 1 | mode 与 nested target disposition 必须相容 |
| terminal-receipt | 1 / 1 | committed 必须 business_committed=true |
| transaction-guard | 1 / 1 | committing 不得 commit_started=false |
| transaction-package | 1 / 1 | nested logical_target allowlist pattern |
| workspace-fingerprint | 1 / 1 | HEAD hex pattern |

`common.schema.json` **不是 concrete record**。`common-defs.probe.schema.json` 只是测试 adapter，逐字段 `$ref` 到真实 common 的全部 16 个 `$defs`；`common.cases.json` 为 1 正 / 16 反，逐项破坏一个共享值。adapter required、引用与反例 target 必须覆盖真实 defs 清单；本文件不放入产品 schemas 目录，不创造新 runtime record。

合计 20 concrete schemas + common shared defs，73 instances（29 正 / 44 反），另加 3 dialect probes。Test-Json 对这些完整实例执行 Schema 验证；两个 Python regression 分别保留跨字段合同 oracle、结构及 canonical digest 的独立断言。

## 本轮执行结果

2026-10-03 在上述起始 HEAD 的 WS027 checkout 执行，无新增依赖，真实产品 schema 文件保持不变：

| 命令 | 实际结果 / exit |
|---|---|
| pwsh -NoLogo -NoProfile -File validation/schema_instance_validation.ps1（路径见上方） | 73 instances + 3 probes PASS / 0 |
| uv run python validation/migration_contract_regression.py（路径见上方） | 10 tests PASS / 0 |
| uv run python validation/contract_regression.py（路径见上方） | 15 tests PASS / 0 |
| uv run acf check --strict --json | 无 error/warning / 0 |
| git.exe diff --check | PASS / 0 |
| uv run acf workstream guard WS027 --files 本轮显式 27 文件 --json | 全部 in_scope、无 conflict/violation / 0 |

27 文件为 Schema_Catalog.md、Test_Contract.md、validation/README.md、本证据、harness，加 schema-instances 中 21 个 cases 文件和 1 个 shared-defs adapter。原有未跟踪 `.acf-b0-schema-probe.ps1` 保留且不执行、不纳入文件集/提交；四个 egg-info stat-only 条目也保留。

## 证据限制与 handoff

fixtures 中的 digest/signature/base64 为固定结构值；schema-valid 不等于 cryptographically verified、canonical bytes/digest 相等、签名有效、可信 authority 或可执行事务。format/contentEncoding 可能是 annotation，本证据不声称已验证 timestamp 语义或 base64 解码。跨 record identity/digest equality、fresh CAS、path resolver、Windows durability/kill/reboot、legacy writer matrix 和生产 wrapper/权限行为仍需独立评审及 Phase B/C 实现证明。

这套 fixtures 不穷举所有条件分支，也不等同 validator 官方 Draft 2020-12 conformance suite。独立 Reviewer 应复核本实例证据，再由有权 Host 汇入完整 Gate B0 裁决；不得仅凭本 harness PASS 推进 Phase B/C 或宣告整体 Gate 通过。

## 037fe21 后的合同 closure 扩展

本轮在 037fe213f219d3f4af1dd00e6e9d54762f1a485e 后同步上述七项 finding 修复：当前 25 concrete schemas、92 instances（common 仍单独为 shared defs），加3 dialect probes；上方73项和27文件是首轮历史结果，不误作当前总数。新 concrete record 为 request-payload、resolution-intent、resolution-package、lookup-authority、workspace-components，均提交完整正例与针对性反例。含 optional present artifact 的 preserve_current/no-op 正例，避免与 after-image blob 条件错误相交。

已有 fixtures 同步了六 business target tuple、mixed resolution/current-before、authority unsigned-intent binding、package after/disposition、pending authority/ledger、released reservation GC 条件、public guard|none 与 terminal cleanup。首次复跑拒绝了两个意外接受的反例，原因是 draft-2020-12 的同层 items 不应用于 prefixItems 已覆盖的元素；现在每个 prefix 显式引用完整 target schema，反例保持不变，实际 Test-Json 正反控均通过。Schema/Catalog/Protocol/fixture 的这轮变化与22个 vectors 单独在 [Gate_Review_Resolution.md](Gate_Review_Resolution.md) 对齐，仍不是 runtime 或整个 Gate PASS。

## eca72cab 后的有限复审补证

当前 harness 为25 concrete schemas + common shared defs、156 instances、3 probes。新增64项完整静态实例分别覆盖 guard original/resolution 激活、query no-write/incomplete、migration 各 staging digest/null、control activating、aborted resolution receipt、三种 resolution mode、present-before 缺 digest/blob 和 original-plan delete-after。分组及具体 case 名在 [Gate_Review_Followup.md](Gate_Review_Followup.md)。cleanup seed→receipt→observation 有固定 canonical bytes/SHA-256 链（其他未纳入本链的 digest 仍是结构占位值）；不宣称事务或签名执行有效。

## Fixed-head migration persistence follow-up

2026-10-03，基于 WS027 固定起点 `81999cdd50acdde7cf02e3492b9a8bbafd0460c0` 的候选文档与 fixtures 完成复验。本节当前计数 supersedes 前述历史总数：PowerShell 7.6.4 `Test-Json` 通过 28 concrete schemas、shared common definitions、219 instances、5 个 preserve/write copy assertions 与 3 个 dialect probes（exit=0）。新增 typed source-control snapshot、config-v2 authority 和 mapping-v1 分别有 3、4、2 个 instance cases；扩展后的 migration schema 有 31 个 cases。

同轮 migration contract regression 为 11 tests PASS / exit=0，closure regression 为 13 tests PASS / exit=0，public regression 为 18 tests PASS / exit=0。两个 fixed-head negative controls 都直接读取 `git show 81999cdd...:<existing path>`：migration 检出旧 scope projection、缺少 snapshot/config bindings 与旧 M1/M2 发布顺序；closure 检出缺少 fixed scope kind 与 queried-only no-write 条款。它们均 PASS / exit=0，且不是因 baseline 缺少新增文件而触发。

这些是设计合同、golden vectors、schema instances 与静态 oracle 证据；不证明真实 create-if-absent/CAS、强杀恢复、Windows durability、legacy binary fence 或 Phase B/C runtime 行为。

## WS027 Gate B0 四项 P1 合同 closure

2026-10-03，基于精确起点 `3c72a1567ad9c998983b11b83fef4fcf6dea33c2` 更新 Gate B0 合同、schema、golden vectors 与验证夹具：v1 optional `generation` 原值/缺省 0 映射到 `control-v2.preserved_generation` 并进入 control/staged digest；完整 typed checkpoint 嵌入 request payload 并参加 request digest；guard publication 采用 `not_attempted → publish_intent → published` 的 durable 单调证明，区分 owner abort、guard 前 abandon 与 restore-before resolution abort，并冻结 receipt→责任终态→clear own guard 恢复顺序；legacy `continuation init --force` 在 shared task-state lock 下、任何 mkdir/write/replace/unlink 前拒绝 v2 authority、active transaction/lease、unresolved external effect、不完整 lookup、未知/损坏状态及锁冲突。

本候选的既有验证结果：

| 命令 | 结果 |
|---|---|
| PowerShell 7 `Test-Json` schema instance harness | 30 concrete schemas + common shared defs；233 instances、5 copy assertions、3 dialect probes PASS / exit=0 |
| `uv run python validation/migration_contract_regression.py`（路径见上） | 11 tests PASS / exit=0 |
| `uv run python validation/closure_contract_regression.py`（路径见上） | 15 tests PASS / exit=0 |
| `uv run python validation/contract_regression.py`（路径见上） | 18 tests PASS / exit=0 |
| `uv run acf check --strict --json` | 无 errors/warnings / exit=0 |
| `git.exe diff --check` | PASS / exit=0 |
| `uv run acf workstream guard WS027 --files <31 explicit contract/schema/validation paths> --json` | 31 files all in scope；无 conflict、violation、out-of-scope 或 unattributed dirty file / exit=0 |

这些结果验证 schema 具体实例、固定 digest vectors 与合同 oracle；不证明真实文件系统 CAS/create-if-absent、crash recovery、Windows durability、旧 binary 隔离或 Phase B/C runtime 实现。

## f18d4e7 后三项 P1 收口

基于 `f18d4e726daa965392798620b2de1d77a8278fb1` 的有界补充：migration-config-v2 把 source 的 `timing_profile=legacy` 原值作为正向映射夹具，并由 migration regression 核对17字段同名映射与 source/target config digest 相等；terminal receipt 与 public historical result 改为只接受五项 terminal_domain_outcome，分别加入 blocked_by_effect、blocked_by_workspace、identity_drift 反例；transition table 删除 needs_recovery→aborted* 和 needs_review→aborted*，closure regression 验证 prepared owner abort、candidate abandon 和 resolution_committing abort 的其他专用边仍在。common shared-def probe 与独立实例同步新增 enum。

本轮 PowerShell 7 Test-Json 覆盖33 concrete schemas、common shared defs、250 instances、5 copy assertions、3 dialect probes；新增 finalize-request-wire 与 candidate-marker 将 Authority Plan API 输入、durable caller envelope/payload 和 formal-operation publication marker 分离，并显式反例验证 wire/payload 均拒绝 caller-supplied target_disposition。新增 resolution-reauthorization 的 exact-plan 正例、非法 reason 与缺少 active package binding 反例。migration 11 tests、closure 17 tests、public 19 tests、strict ACF 与显式文件 guard 均需以本次执行结果为准。它们仍是静态合同/实例证据，不证明实际 migration、receipt publish/recovery 或 runtime transition 执行。
