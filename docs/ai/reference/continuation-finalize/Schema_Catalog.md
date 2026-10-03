# Continuation Finalize v2 Schema Catalog

本目录是 Gate B0 的机器合同入口。JSON Schema 定义 record shape、required 字段和枚举；跨 record 的状态转换、锁、CAS 和发布顺序由 Protocol_State_Machine.md 唯一定义。

## Canonical Encoding

所有持久 identity/digest 使用 ADR-0008 的 canonical JSON 规则和 SHA-256。固定 domain tags：

| 对象 | domain tag |
|---|---|
| caller request | acf.finalize.request.v1 |
| finalize scope | acf.finalize.scope.v1 |
| operation | acf.finalize.operation.v1 |
| transaction package | acf.finalize.package.v1 |
| transaction guard | acf.finalize.guard.v1 |
| original plan | acf.finalize.plan.v1 |
| terminal receipt | acf.finalize.receipt.v1 |
| receipt index | acf.finalize.receipt-index.v1 |
| cleanup | acf.finalize.cleanup.v1 |
| effect contract | acf.finalize.effect-contract.v1 |
| effect snapshot | acf.finalize.effect-snapshot.v1 |
| control v2 | acf.finalize.control-v2.v1 |
| workspace fingerprint | acf.finalize.workspace-fingerprint.v1 |
| resolution | acf.finalize.resolution.v1 |
| resolution plan | acf.finalize.resolution-plan.v1 |
| resolution authority | acf.finalize.resolution-authority.v1 |
| authority evidence | acf.finalize.authority-evidence.v1 |
| migration mutable record | acf.finalize.migration.v1 |
| migration staged control projection | acf.finalize.migration-staged-control.v1 |
| migration staged receipt | acf.finalize.migration-staged-receipt.v1 |
| migration final receipt | acf.finalize.migration-receipt.v1 |
| storage reservation | acf.finalize.reservation.v1 |
| reservation ledger | acf.finalize.reservation-ledger.v1 |

Typed tuple identity 先编码为带字段名的 JSON object 再 hash，禁止字符串拼接。

## Record Catalog

| record | schema | authority / purpose |
|---|---|---|
| shared types | schemas/common.schema.json | ID、digest、state 枚举 |
| control v2 | schemas/control-v2.schema.json | protocol/migration enablement；必须与 v1 不兼容 |
| caller request | schemas/caller-request.schema.json | caller-first durable request/locator |
| original plan | schemas/original-plan.schema.json | immutable original business write plan |
| transaction package | schemas/transaction-package.schema.json | immutable formal candidate identity + complete classified target manifest + plan/effect/workspace refs |
| transaction guard | schemas/transaction-guard.schema.json | current task mutation gate + active plan pointer |
| terminal receipt | schemas/terminal-receipt.schema.json | immutable historical terminal authority |
| public result | schemas/operation-result.schema.json | CLI/wrapper contract；error/exit/routing 唯一权威见 Protocol §12 |
| receipt index | schemas/receipt-index.schema.json | rebuildable lookup cache；不是历史 authority |
| migration | schemas/migration.schema.json | v1→v2 mutable intent/state；revision/record_digest 用于 CAS；不是 final receipt |
| migration staged receipt | schemas/migration-staged-receipt.schema.json | M1 immutable staging artifact；不证明 migration enabled |
| migration final receipt | schemas/migration-receipt.schema.json | M3 create-if-absent immutable receipt；绑定 staged payload，独立 domain |
| resolution plan | schemas/resolution-plan.schema.json | exact approved resolution target dispositions / blobs |
| resolution authority | schemas/resolution-authority.schema.json | externally verifiable authorization binding；digest 本身不等于 authenticity |
| authority evidence | schemas/authority-evidence.schema.json | trust-root/key/policy/revocation snapshot；只保存非秘密 verification material |
| effect contract | schemas/effect-contract.schema.json | effect kind 可接受 proposed state 的唯一 typed contract |
| effect snapshot | schemas/effect-snapshot.schema.json | 当前 durable effect observation、external identity、responsibility、terminality |
| cleanup | schemas/cleanup.schema.json | post-terminal hygiene/progress；精确绑定 task-instance/operation/epoch/receipt |
| workspace fingerprint | schemas/workspace-fingerprint.schema.json | stable workspace sample components + fingerprint digest |
| storage reservation | schemas/reservation.schema.json | durable preflight/operation-owned capacity reservation |
| reservation ledger | schemas/reservation-ledger.schema.json | task-level capacity CAS authority / aggregate accounting |

## Digest Projections

所有 projection 使用 ADR-0008 的 byte-unique canonical JSON；未列入 projection 的字段不得影响 identity。

| digest | projection |
|---|---|
| finalize_scope_id | SHA-256(acf.finalize.scope.v1 NUL canonical({task_instance_id,lease_id,generation}))，输出小写 64-hex |
| operation_id | SHA-256(acf.finalize.operation.v1 NUL canonical({task_instance_id,lease_id,generation,client_request_id}))，输出小写 64-hex |
| request_digest | SHA-256(acf.finalize.request.v1 NUL decoded canonical_request_bytes_b64)；decoded bytes 必须逐字节等于 typed caller payload 的 canonical encoding，typed fields 与 bytes 解码语义不一致即 request_invalid |
| original_plan_digest | original-plan 中除 plan_digest、published_at 外全部字段 |
| resolution_plan_digest | resolution-plan 中除 resolution_plan_digest、published_at 外全部字段 |
| target_manifest_digest | ordered target array；每项包含 ordinal/logical_target/classification/disposition/before/after/blob locator+digest |
| workspace_fingerprint | workspace-fingerprint 中除 fingerprint_digest、sampled_at 外全部字段 |
| package_digest | transaction-package 中除 package_digest、published_at 外全部字段；package path 不属于 identity |
| guard_digest | transaction-guard 中除 guard_digest、updated_at 外全部字段；每个 revision 有独立 digest |
| receipt_digest | terminal-receipt 中除 receipt_digest、published_at 外全部字段 |
| receipt_index_digest | receipt-index 中除 index_digest、updated_at 外全部字段，含 authority watermark 与 typed entry set |
| canonical_result_digest | operation/task/request/lease/generation/epoch/terminal/domain/effective-plan/resolution/authority/cleanup-intent 的终态语义投影 |
| authority_digest | resolution-authority 中除 authority_digest 外全部字段 |
| authority_evidence_digest | authority-evidence 中除 evidence_digest 外全部字段 |
| effect_contract_digest | effect-contract 中除 contract_digest 外全部字段 |
| effect_snapshot_digest | effect-snapshot 中除 snapshot_digest、sampled_at 外全部字段 |
| cleanup_intent_digest | operation/task-instance/lease/generation/epoch + exact old owner/runner identity+digest + handoff obligation/payload digest+locator；明确排除 terminal_receipt_digest、state/revision/warning/ack/updated_at，因此与 receipt_digest 无环 |
| migration staged_control_digest / staged_receipt_digest / final receipt_digest | 下述 Migration digest projections 的精确 fields/domain；禁止把 staged receipt 当 final receipt |
| control-v2.record_digest / migration.record_digest | 下述 mutable record projections；用于 fresh CAS，不参与 immutable receipt identity |
| reservation ledger digest | reservation-ledger 中除 ledger_digest、updated_at 外全部字段 |

### Golden vectors

实现必须逐字节通过以下最小向量：

1. domain 为 acf.finalize.scope.v1；payload 为 {"generation":7,"lease_id":"lease-1","task_instance_id":"task-1"}。canonical bytes 是该 UTF-8 文本，domain ASCII 与 payload 之间只有一个 NUL。
2. 字符串含 é 时必须输出 UTF-8 c3 a9，不得输出 Unicode escape；U+000A 必须输出六字节 ASCII 形式的反斜杠-u-0-0-0-a。
3. 上述 finalize-scope vector 的 SHA-256 必须为 f3a13164f96d8bccd5eef636827a5bfa376b3f827363ffbcf5ed9c7dd8ce1181。
4. operation vector：domain=acf.finalize.operation.v1，payload={"client_request_id":"req-1","generation":7,"lease_id":"lease-1","task_instance_id":"task-1"}，SHA-256 必须为 41c7275e1c173d6bf11d36821a94912e740ba855395ab1acb0ab6dec2b851e5a。
5. Test Contract 必须逐字节断言 domain+NUL+canonical bytes 与这些 digest；任何实现不得依赖默认 JSON encoder 的可变选项。

### Migration digest projections

以下是唯一精确字段清单。每个 digest = SHA-256(domain ASCII || NUL || canonical(fields projection))，小写 64-hex。fields 之外字段均不参与该 digest；excluded 明列相关 record 中的所有其余字段。Schema required/properties 必须与 fields+excluded 对齐。阶段 control 是 typed control-v2 artifact，M2 发布前不属于 authority。

<!-- MIGRATION:DIGEST-PROJECTIONS:START -->
```json
{
  "staged_control_digest": {
    "domain": "acf.finalize.migration-staged-control.v1",
    "fields": ["schema_version", "protocol_version", "task_instance_id", "migration_id"],
    "excluded": ["migration_state", "migration_receipt_digest", "revision", "record_digest", "updated_at"]
  },
  "staged_receipt_digest": {
    "domain": "acf.finalize.migration-staged-receipt.v1",
    "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_digest", "source_control_schema_version", "source_config_projection_digest", "mapping_version", "mapping_digest", "target_protocol_version", "staged_control_digest", "legacy_writer_matrix_digest", "legacy_binary_manifest_digest"],
    "excluded": ["staged_receipt_digest", "published_at"]
  },
  "receipt_digest": {
    "domain": "acf.finalize.migration-receipt.v1",
    "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_digest", "source_control_schema_version", "source_config_projection_digest", "mapping_version", "mapping_digest", "target_protocol_version", "staged_control_digest", "legacy_writer_matrix_digest", "legacy_binary_manifest_digest", "staged_receipt_digest"],
    "excluded": ["receipt_digest", "published_at"]
  },
  "control_record_digest": {
    "domain": "acf.finalize.control-v2.v1",
    "fields": ["schema_version", "protocol_version", "task_instance_id", "migration_state", "migration_id", "migration_receipt_digest", "revision"],
    "excluded": ["record_digest", "updated_at"]
  },
  "migration_record_digest": {
    "domain": "acf.finalize.migration.v1",
    "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_digest", "source_control_schema_version", "source_config_projection_digest", "mapping_version", "mapping_digest", "target_protocol_version", "revision", "state", "staging_prefix", "staged_control_digest", "staged_receipt_digest", "legacy_writer_matrix_digest", "legacy_binary_manifest_digest", "legacy_binary_manifest_locator", "receipt_digest"],
    "excluded": ["record_digest", "updated_at"]
  }
}
```
<!-- MIGRATION:DIGEST-PROJECTIONS:END -->

final receipt 从已验证 staged receipt 派生：复制除 staged schema_version、staged_receipt_digest、published_at 外的全部 typed 字段；将 schema_version 改为 acf.continuation.migration-receipt.v1，加入验证后的 staged_receipt_digest，计算最终 receipt_digest，再冻结首次 publish 的 published_at。final receipt 没有 state/revision/control.record_digest/intent.record_digest，也没有 final control 的 migration_receipt_digest。

staged_control_digest 只绑定版本、protocol 和 migration/task identity；activation 前仍 MUST 按 Protocol 验证完整 staged control 结构、activating/null receipt 初值及 source/config/mapping/legacy gates，不能仅凭此小投影认为安全。运行时 control.record_digest 覆盖其 mutable state、receipt binding 和 revision，与 staged_control_digest 的用途不同。

依赖 DAG 为 staged_control_digest → staged_receipt_digest → receipt_digest → control_record_digest / migration_record_digest；final receipt 同时直接绑定 staged_control_digest。mutable record digest 不反向进入 staged/final 投影；control-v2.migration_receipt_digest、migration.receipt_digest 在完成态都等于 actual final receipt.receipt_digest。物理 locator、时间、自身 digest 的排除不授权改变 immutable record；matching existing receipt 必须只读重用原 bytes/时间。

真实 canonical UTF-8 bytes（无 BOM/结尾换行）与 domain-separated SHA-256 golden vectors 固定在 [validation/migration_golden_vectors.json](validation/migration_golden_vectors.json)，依次包含 staged control、staged receipt、final receipt；[migration_contract_regression.py](validation/migration_contract_regression.py) 逐字节验证并检查 stage→final 关系及反向依赖 mutation。向量是固定 ASCII string/integer 投影，不提供任意对象 canonical encoder。

## Required Cross-Record Invariants

这些 invariant 的执行语义只在 Protocol 中定义，schemas 只提供字段：

1. request ID 相同且 request digest 不同必须 idempotency_conflict。
2. guard CAS 比较 operation/epoch/revision/state/active plan；revision 成功后恰好 +1。
3. terminal receipt create-if-absent；已存在且 payload digest 相同为 replay，不同为 fail-closed。
4. receipt index partial/unknown 不能证明 not-found。
5. resolution activation 后 guard active plan 永不回退 original。
6. cleanup identity 必须精确绑定原 operation/lease/generation，不能批量清 successor。
7. raw credential、token、owner-context secret 禁止出现在 package/request/receipt/snapshot/log schema 字段。
8. caller request 在 dispatch 前必须同时持久化 task_id、request locator 与 deterministic operation_id；formal_operation_created=true/false/null 独立报告本轮已证明新建/已证明未新建/无法证明；null 仅对应 internal_error/70 的 indeterminate。operation_existence=present/absent/unknown 独立报告 authoritative 存在性，不能替代调用效果；queried/replayed/resumed 为 false 时仍可 present 并保留 operation，indeterminate 时仍可保留已证明的历史结果。
9. transaction package 的 targets 必须覆盖完整 original business write-set；任何 unknown/unsupported classification、unsafe path 或 target omission 都在 guard publish 前 fail closed。
10. resolution authority 只有在 trust_root + verification_method + evidence_digest + credential binding 全部验证后才具有权限语义；authority_digest 只证明 canonical record identity，不证明 issuer authenticity。
11. commit_started 一旦 durable 发布不可回退；任何由 committing 派生的 recovery state 均继承该事实，普通 abort 永久不再 eligible。
12. resolution authority 必须绑定 exact resolution_plan_digest 与 resolution_manifest_digest；activation 消费 approved guard revision，后续同 resolution recovery 绑定 authority_digest + resolution_id + plan digest，而不是要求旧 revision 等于当前 revision。
13. complete receipt index 只有 authority watermark 覆盖查询 snapshot 时才能证明 bounded range 内 absence；watermark 落后等价于 partial。
14. cleanup/handoff intent 必须在 own guard clear 前 durable；terminal 后只允许单调推进该 intent。
15. transaction guard 只能使用 common.guard_state；terminal receipt durable 后 own guard 可以短暂保留用于同 operation 的 intent/clear recovery，但 guard 本身永不写 committed/aborted，最终必须 absent。commit_started 一旦由 false 变 true，任何后续 guard revision 不得回 false。
16. resolution targets 必须与 original targets 按 logical_target 一一对应且无重复；mode 决定允许的 disposition。JSON Schema 的 uniqueItems 不足以证明 logical_target 唯一，必须运行 cross-record validator。
17. cleanup top-level completed/warning 只有在 index 与 handoff obligation 都已 terminal/not_required 时成立；否则 heavy-blob GC eligibility=false。
18. Effect Gate 必须同时验证 typed effect-contract 与 effect-snapshot；仅有 digest 不能推导 Effect Gate 通过。
19. task-level reservation-ledger 是 capacity authority；held_total_bytes 必须等于 ledger 中 held/operation_owned/reclaimable entry 的有效 reservation bytes 合计，所有成功 CAS revision 精确 +1。

## Field Classification

| class | 示例 | durable package |
|---|---|---|
| public_text | stage、domain outcome | 允许 |
| hash_verifier | credential verifier、digest | 允许 |
| path_reference | task-local logical target | 仅 allowlist + path safety 通过后允许 |
| time_identity | timestamps、operation ID | 允许 |
| forbidden_secret | raw credential/token | 禁止 |
| unsupported_legacy | 未分类旧字段 | fail closed |

### Frozen logical-target allowlist

只有下列 task-local logical roots 可以成为 canonical transaction target：

- control.json
- workspace.json
- continuation/*.json 中已经由 v2 Schema Catalog 明确登记的 canonical state
- transactions/<ascii-safe-operation-id>/...
- receipts/<ascii-safe-operation-id>.json
- cleanup/<ascii-safe-operation-id>.json
- migration/<ascii-safe-migration-id>/...

index/**、owner-context、capability store、external effect、project/source 文件不是 business canonical target，只能由各自独立责任协议维护。

path verifier 必须在打开文件前拒绝：absolute/UNC/device/drive-relative、空 segment、dot/dot-dot、ADS、Windows reserved device name、尾随点/空格 alias、case-fold duplicate，以及 symlink/junction/reparse 后越出 task-local runtime root。resolved final path 必须仍在 runtime root；要求 atomic replace 时还必须 same-volume。operation/request locator 使用固定 ASCII-safe identity segment，物理路径不参与 canonical identity。

schema 的 safe_locator 只是第一层语法过滤，不替代 runtime path verifier。caller request、before/after blob、resolution blob、handoff payload、authority evidence、effect snapshot 等所有 locator 都必须走同一 resolver；任何失败都在第一笔 business write 前 fail closed。

caller-request 的 canonical_request_bytes_b64 保存 exact canonical request bytes；request_file_locator 只定位该 durable caller record。checkpoint_payload_digest 与 target_disposition 都属于 request identity，任一语义变化都必须换新的 client_request_id 或得到 idempotency_conflict。

### Capability-store protection

raw credential/token 只允许保存在 capability store。Windows protection contract 要求 inheritance disabled，允许读取/写入的主体仅为当前用户 SID 与 SYSTEM；无法读取 security descriptor、出现额外主体、继承开启或 capability path 本身为 reparse 时视为 protection failure。检查发生在 credential 首次读取前、每次 v2 activation 前和 credential epoch 变化后；失败结果固定为 capability_store_unprotected。

Path 必须为 task-local logical target；禁止 absolute path、..、symlink/junction/reparse 重定向到 allowlist 外、project 文件和秘密/config。

## Compatibility

- Schema 版本升级必须显式 migration；不得 silently reinterpret 旧 payload。
- control-v2 使用独立 schema_version=acf.continuation.control.v2，旧 binary 必须在任何 mutation 前拒绝未知 schema。
- schemas 使用 JSON Schema 2020-12；相对 ref 必须可在离线 checkout 内解析。
- Proposed 的 operation-result.v1 尚未发布；本修复补足候选字段和枚举，不重新解释旧 CLI JSON。退出码 1/2/3/70 保持兼容，4/5 仅用于 Protocol §12 明确识别的新 v2 recovery/durability；unexpected=internal_error/70。
- validation/contract_regression.py 与 migration_contract_regression.py 只做 stdlib-only 结构与明确语义检查；所列完整实例另由已安装 PowerShell 7 Test-Json 执行 Draft 2020-12 验证，覆盖全部 concrete schemas 和 common 共享 defs。证据及边界见 [validation/Schema_Instance_Evidence.md](validation/Schema_Instance_Evidence.md)，不等于穷举实例/跨 record 或整个 Gate B0 通过。
