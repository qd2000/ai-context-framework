# Continuation Finalize v2 Schema Catalog

本目录是 Gate B0 的机器合同入口。JSON Schema 定义 record shape、required 字段和枚举；跨 record 的状态转换、锁、CAS 和发布顺序由 Protocol_State_Machine.md 唯一定义。

## Canonical Encoding

所有持久 identity/digest 使用 ADR-0008 的 canonical JSON 规则和 SHA-256。固定 domain tags：

| 对象 | schema / domain tag | 用途 |
|---|---|---|
| finalize-handoff wire request | schemas/finalize-request-wire.schema.json | Authority Plan §27.1 的外部 API 输入；不是 durable envelope，也不参与 request digest |
| typed request payload | schemas/request-payload.schema.json | 仅 handoff；digest 不包含 durable envelope |
| handoff checkpoint | schemas/checkpoint-payload.schema.json | 完整 checkpoint 作为 request payload 子对象参与 request_digest |
| candidate marker | schemas/candidate-marker.schema.json / acf.finalize.candidate-marker.v1 | formal operation 的 durable publication marker；绑定 package 与 guard-publication lineage |
| guard publication lineage | schemas/guard-publication.schema.json | 候选 guard 发布前/意图/已发布的 durable 单调证明 |
| unsigned resolution intent | schemas/resolution-intent.schema.json | 原始/当前 before-image 与 mixed target dispositions；不含 authority |
| resolution activation package | schemas/resolution-package.schema.json | 绑定 intent/authority/plan/manifest/reservation，供 guard CAS 激活 |
| lookup authority | schemas/lookup-authority.schema.json | durable namespace publication epoch/revision/pending；不是 resolution 权限 |
| guard proposal cancellation | schemas/guard-proposal-cancellation.schema.json | 未消费 pending guard update 的取消 audit；只有 live lookup-authority pointer 链证明取消生效 |
| initial guard cancellation | schemas/initial-guard-cancellation.schema.json | Protocol §3.2 外部签名取消 decision，publication pointer 证明消费 |
| storage measurement | schemas/storage-measurement.schema.json | immutable typed capacity evidence，ledger 复算绑定 |
| workspace components | schemas/workspace-components.schema.json | 各 component 的 typed canonical entries；不是 runtime sampler |
| caller request | acf.finalize.request.v1 | task-instance-wide durable request-ID binding/envelope；payload 与 canonical bytes/digest 一致；locator 不按 lease/generation 分片 |
| finalize scope | acf.finalize.scope.v1 | 固定 kind 的 task/lease/generation authority identity |
| operation | acf.finalize.operation.v1 | 含 client_request_id 的独立 operation identity |
| transaction package | acf.finalize.package.v1 | candidate marker 前的 immutable operation package |
| transaction guard | acf.finalize.guard.v1 | mutable operation/CAS state；terminal receipt 后最终 absent |
| original plan | acf.finalize.plan.v1 | 原始 business target before/after manifest |
| terminal receipt | acf.finalize.receipt.v1 | immutable terminal business/domain outcome |
| receipt index | acf.finalize.receipt-index.v1 | bounded lookup acceleration 与 completeness authority |
| cleanup | acf.finalize.cleanup.v1 | terminal cleanup/index/handoff responsibility observation |
| cleanup intent | acf.finalize.cleanup-intent.v1 | own guard clear 前 durable 的 exact responsibility identity |
| guard publication record | acf.finalize.guard-publication.v1 | 候选 package 绑定的 guard never-published/intent/published lineage |
| effect contract | acf.finalize.effect-contract.v1 | external effect 对 proposed state 的授权条件 |
| effect journal projection | acf.finalize.effect-journal.v1 | complete bounded journal coverage projection；不是单条 effect observation |
| effect snapshot | acf.finalize.effect-snapshot.v1 | fresh external effect evidence snapshot |
| control v2 | acf.finalize.control-v2.v1 | mutable migration/continuation authority |
| migration source-control snapshot | acf.finalize.migration-source-control.v1 / acf.finalize.migration-source-snapshot.v1 | exact typed v1 source 与独立 snapshot identity |
| migration config content | acf.finalize.migration-config-content.v1 | 17 个 semantic config fields 的 source/target projection |
| migration mapping descriptor | acf.finalize.migration-mapping.v1 | 完整且 versioned 的 config 与 runtime-field mapping |
| checkpoint payload | schema_version acf.continuation.checkpoint-payload.v1，随 request digest 绑定 |
| guard publication lineage | schema_version acf.continuation.guard-publication.v1；CAS revision，不可删 |
| config-v2 record | acf.finalize.config-v2.v1 |
| workspace fingerprint | acf.finalize.workspace-fingerprint.v1 |
| file content leaf | acf.finalize.workspace-content.v1 ASCII + NUL + exact file bytes；不使用 canonical JSON 或 raw SHA256(bytes) |
| resolution | acf.finalize.resolution.v1 |
| resolution plan | acf.finalize.resolution-plan.v1 |
| resolution authority | acf.finalize.resolution-authority.v1 |
| resolution reauthorization | acf.finalize.resolution-reauthorization.v1 |
| reauthorization signature payload | acf.finalize.resolution-reauthorization-signature.v1 |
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
| shared types | schemas/common.schema.json | ID、digest、state 与分离的运行期/terminal domain-outcome 枚举 |
| finalize-handoff wire request | schemas/finalize-request-wire.schema.json | Authority Plan §27.1 API wire contract；checkpoint 使用原始字段形状、不含 nested schema_version；normalize 后才注入 durable checkpoint 固定版本；caller 不能直接选择 reconciling disposition |
| handoff checkpoint | schemas/checkpoint-payload.schema.json | complete typed checkpoint input；嵌入 request 而不是另行提交；非 null status 仅 running/waiting_external/reconciling |
| guard publication | schemas/guard-publication.schema.json | candidate marker 的 never-published positive proof 与 guard lineage |
| initial publication cancellation | schemas/initial-guard-cancellation.schema.json | 外部批准/audit；publication cancelled pointer 证明消费，receipt 证明终态 |
| storage measurement | schemas/storage-measurement.schema.json | typed NTFS free-space input；exact measurement locator/digest 绑定 reservation ledger |
| control v2 | schemas/control-v2.schema.json | protocol/migration enablement；必须与 v1 不兼容 |
| migration source-control snapshot | schemas/migration-source-control.schema.json | typed immutable v1 configuration snapshot at migration/source-control.json；v2 recovery never rereads replaced v1 control |
| v2 migration config | schemas/migration-config-v2.schema.json | config-v2.json durable configuration authority；staged revision 1, enabled revision 2 |
| v1→v2 mapping | schemas/migration-mapping.schema.json | immutable mapping version 1；每个 v1 semantic config field exactly maps to v2 |
| caller request | schemas/caller-request.schema.json | caller-first durable request + task-instance-wide client_request_id binding；candidate 前先查该稳定 locator |
| candidate marker | schemas/candidate-marker.schema.json | package + guard-publication lineage 完整后发布；其 durable presence 是 formal operation 存在性的线性化证据 |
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
| resolution reauthorization | schemas/resolution-reauthorization.schema.json | immutable exact-plan authorization; Protocol §4.1 的 durable publish/guard CAS/audit，不是替代 activation package |
| resolution authority | schemas/resolution-authority.schema.json | externally verifiable authorization binding；digest 本身不等于 authenticity |
| authority evidence | schemas/authority-evidence.schema.json | trust-root/key/policy/revocation snapshot；只保存非秘密 verification material |
| effect contract | schemas/effect-contract.schema.json | effect kind 可接受 proposed state 的唯一 typed contract |
| effect snapshot | schemas/effect-snapshot.schema.json | 完整 bounded effect journal 的 revision/digest/count 覆盖证明 + v1 至多一个 unresolved effect 的 typed 摘要；operation-result.effect_observation 可复用该完整 typed shape 报告当前 fresh 观察 |
| cleanup | schemas/cleanup.schema.json | post-terminal hygiene/progress；精确绑定 task-instance/operation/epoch/receipt |
| workspace fingerprint | schemas/workspace-fingerprint.schema.json | stable workspace sample components + fingerprint digest |
| storage reservation | schemas/reservation.schema.json | durable preflight/operation-owned capacity reservation |
| reservation ledger | schemas/reservation-ledger.schema.json | task-level capacity CAS authority / aggregate accounting |

common.domain_outcome 可描述运行中的 blocker；terminal-receipt 与 operation-result.historical_result 只引用 common.terminal_domain_outcome，其精确集合为 released_to_running_handoff、released_to_reconciling、owner_authorized_abort、abandoned_before_guard、externally_cancelled_guard_publication、resolution_restored_original_before。blocked_by_effect、blocked_by_workspace 与 identity_drift 不是 terminal history。

## Digest Projections

所有 projection 使用 ADR-0008 的 byte-unique canonical JSON；未列入 projection 的字段不得影响 identity。

| digest | projection |
|---|---|
| finalize_scope_id | SHA-256(acf.finalize.scope.v1 NUL canonical({task_instance_id,lease_id,generation,kind="finalize-handoff"}))，输出小写 64-hex |
| operation_id | SHA-256(acf.finalize.operation.v1 NUL canonical({task_instance_id,lease_id,generation,client_request_id}))，输出小写 64-hex |
| request_digest | 下述 Closure 精确 request-payload 投影；envelope.payload 与 decoded canonical_request_bytes_b64 必须逐字节一致 |
| candidate_marker_digest | 下述 Closure 精确 candidate-marker 投影；排除 marker_digest/published_at |
| original_plan_digest | original-plan 中除 plan_digest、published_at 外全部字段 |
| resolution_plan_digest | 下述 Closure 无环链：unsigned intent → signed authority → plan；authority 不含 resolution_plan_digest |
| target_manifest_digest | ordered target array；每项包含 ordinal/logical_target/classification/disposition/before/after/blob locator+digest |
| workspace_fingerprint | workspace-fingerprint 中除 fingerprint_digest、sampled_at 外全部字段 |
| package_digest | transaction-package 中除 package_digest、published_at 外全部字段；package path 不属于 identity |
| guard_digest | transaction-guard 中除 guard_digest、updated_at 外全部字段；每个 revision 有独立 digest |
| receipt_digest | terminal-receipt 中除 receipt_digest、published_at 外全部字段 |
| receipt_index_digest | receipt-index 中除 index_digest、updated_at 外全部字段，含 authority watermark 与 typed entry set |
| canonical_result_digest | 下述 Closure 精确 terminal-receipt 字段清单；不含自身/receipt digest/发布时间 |
| authority_digest | 下述 Closure authority record 投影；signature_payload 另排除 signature_b64 与 authority_digest |
| authority_evidence_digest | authority-evidence 中除 evidence_digest 外全部字段 |
| effect_contract_digest | effect-contract 中除 contract_digest 外全部字段 |
| effect_journal_digest | SHA-256(acf.finalize.effect-journal.v1 NUL canonical({schema_version="acf.continuation.effect-journal-projection.v1",journal_revision,entries}))；entries 按 effect_id Unicode scalar 排序且 effect_id 唯一，每项精确为 effect_id/effect_contract_digest/status/external_identity/responsibility/local_writer_live/terminality；必须覆盖完整 durable journal，最多 256 项 |
| effect_snapshot_digest | effect-snapshot 中除 snapshot_digest、sampled_at 外全部字段 |
| cleanup_intent_digest | 下述 Closure 精确 fields/domain/excluded；package seed 与 cleanup record 使用同一扁平投影，不包含 record schema_version 或 terminal receipt |
| migration staged_control_digest / staged_receipt_digest / final receipt_digest | 下述 Migration digest projections 的精确 fields/domain；禁止把 staged receipt 当 final receipt |
| control-v2.record_digest / migration.record_digest | 下述 mutable record projections；用于 fresh CAS，不参与 immutable receipt identity |
| guard-publication.record_digest | closure projection `guard_publication_digest`；绑定 package identity、单调 state/revision 与已发布 guard identity |
| prepared_workspace_snapshot_digest | Closure 同名精确投影；typed workspace-components 全部语义字段，排除 sampled_at；domain=acf.finalize.prepared-workspace-snapshot.v1 |
| measurement_digest | Closure 同名精确投影；typed storage-measurement 除自身摘要外全部字段，含测量时刻；domain=acf.finalize.storage-measurement.v1 |
| reservation ledger digest | reservation-ledger 中除 ledger_digest、updated_at 外全部字段 |

### Golden vectors

本轮两项 evidence digest 的固定 canonical bytes/hash 和 negative binding vectors 见 [validation/final_p1_golden_vectors.json](validation/final_p1_golden_vectors.json)；初始外部取消的 digest/signature payload 亦进入 closure_golden_vectors。正控必须从叶子证据向父记录复算，不允许直接相信 stored digest。签名为夹具，不代表真实外部签名验证已实现。

实现必须逐字节通过以下最小向量：

1. domain 为 acf.finalize.scope.v1；唯一 projection fields 为 task_instance_id, lease_id, generation, kind，kind 固定为 finalize-handoff；payload 为 {"generation":7,"kind":"finalize-handoff","lease_id":"lease-1","task_instance_id":"task-1"}。canonical bytes 是该 UTF-8 文本，domain ASCII 与 payload 之间只有一个 NUL。
2. 字符串含 é 时必须输出 UTF-8 c3 a9，不得输出 Unicode escape；U+000A 必须输出六字节 ASCII 形式的反斜杠-u-0-0-0-a。
3. 上述 finalize-scope vector 的 SHA-256 必须为 b3fa02bf4026db28aa38729e1b1fac7d5a145114c68e17d01f96b557fcadc48c；遗漏 kind 的旧向量必须拒绝。
4. operation vector：domain=acf.finalize.operation.v1，payload={"client_request_id":"req-1","generation":7,"lease_id":"lease-1","task_instance_id":"task-1"}，SHA-256 必须为 41c7275e1c173d6bf11d36821a94912e740ba855395ab1acb0ab6dec2b851e5a。
5. Test Contract 必须逐字节断言 domain+NUL+canonical bytes 与这些 digest；任何实现不得依赖默认 JSON encoder 的可变选项。

### Migration digest projections

以下是唯一精确字段清单。每个 digest = SHA-256(domain ASCII || NUL || canonical(fields projection))，小写 64-hex。完整 record digest 的 fields/excluded 与 Schema required/properties 对齐；配置内容 projection 只取 typed v1/v2 record 明列的 semantic config fields，source/target 侧被排除的 envelope fields 分别列出。阶段 control/config 都是 typed durable artifacts；M2 前 config 仅 staged，M2 后 control v2 持有它们的稳定 locator 与 digest。

<!-- MIGRATION:DIGEST-PROJECTIONS:START -->
```json
{
  "source_control_digest": {
    "domain": "acf.finalize.migration-source-control.v1",
    "fields": ["source_control"],
    "excluded": ["schema_version", "migration_id", "task_instance_id", "source_control_schema_version", "source_snapshot_locator", "source_control_digest", "source_snapshot_digest"]
  },
  "source_snapshot_digest": {
    "domain": "acf.finalize.migration-source-snapshot.v1",
    "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_schema_version", "source_snapshot_locator", "source_control_digest", "source_control"],
    "excluded": ["source_snapshot_digest"]
  },
  "source_config_projection_digest": {
    "domain": "acf.finalize.migration-config-content.v1",
    "fields": ["task_id", "title", "objective", "workspace_root", "expected_branch", "bootstrap_head", "workstream_id", "work_selection_mode", "timing_profile", "interval_minutes", "lease_ttl_minutes", "renew_interval_minutes", "heartbeat_interval_minutes", "stale_after_minutes", "history_policy", "created_at", "updated_at"],
    "source_record": "effective control-v1 projection after mapping-v1 default_rules",
    "source_excluded": ["schema_version"]
  },
  "mapping_digest": {
    "domain": "acf.finalize.migration-mapping.v1",
    "fields": ["schema_version", "mapping_version", "source_schema_version", "target_schema_version", "field_mappings", "runtime_field_mappings", "default_rules", "bound_fields", "target_constants", "excluded_source_fields"],
    "excluded": []
  },
  "target_config_digest": {
    "domain": "acf.finalize.migration-config-content.v1",
    "fields": ["task_id", "title", "objective", "workspace_root", "expected_branch", "bootstrap_head", "workstream_id", "work_selection_mode", "timing_profile", "interval_minutes", "lease_ttl_minutes", "renew_interval_minutes", "heartbeat_interval_minutes", "stale_after_minutes", "history_policy", "created_at", "updated_at"],
    "target_record": "migration-config-v2.schema.json",
    "target_excluded": ["schema_version", "migration_id", "task_instance_id", "source_snapshot_digest", "source_snapshot_locator", "source_control_digest", "source_config_projection_digest", "mapping_version", "mapping_digest", "config_state", "revision", "config_locator", "target_config_digest", "record_digest"]
  },
  "staged_control_digest": {
    "domain": "acf.finalize.migration-staged-control.v1",
    "fields": ["schema_version", "protocol_version", "task_instance_id", "migration_id", "preserved_generation", "source_snapshot_digest", "source_snapshot_locator", "target_config_digest", "target_config_locator"],
    "excluded": ["migration_state", "migration_receipt_digest", "revision", "record_digest", "updated_at"]
  },
  "staged_receipt_digest": {
    "domain": "acf.finalize.migration-staged-receipt.v1",
    "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_digest", "source_control_schema_version", "source_config_projection_digest", "mapping_version", "mapping_digest", "source_snapshot_digest", "source_snapshot_locator", "target_config_digest", "target_config_locator", "target_protocol_version", "staged_control_digest", "legacy_writer_matrix_digest", "legacy_binary_manifest_digest"],
    "excluded": ["staged_receipt_digest", "published_at"]
  },
  "receipt_digest": {
    "domain": "acf.finalize.migration-receipt.v1",
    "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_digest", "source_control_schema_version", "source_config_projection_digest", "mapping_version", "mapping_digest", "source_snapshot_digest", "source_snapshot_locator", "target_config_digest", "target_config_locator", "target_protocol_version", "staged_control_digest", "legacy_writer_matrix_digest", "legacy_binary_manifest_digest", "staged_receipt_digest"],
    "excluded": ["receipt_digest", "published_at"]
  },
  "control_record_digest": {
    "domain": "acf.finalize.control-v2.v1",
    "fields": ["schema_version", "protocol_version", "task_instance_id", "migration_state", "migration_id", "preserved_generation", "source_snapshot_digest", "source_snapshot_locator", "target_config_digest", "target_config_locator", "migration_receipt_digest", "revision"],
    "excluded": ["record_digest", "updated_at"]
  },
  "config_record_digest": {
    "domain": "acf.finalize.config-v2.v1",
    "fields": ["schema_version", "migration_id", "task_instance_id", "source_snapshot_digest", "source_snapshot_locator", "source_control_digest", "source_config_projection_digest", "mapping_version", "mapping_digest", "config_state", "revision", "config_locator", "target_config_digest", "task_id", "title", "objective", "workspace_root", "expected_branch", "bootstrap_head", "workstream_id", "work_selection_mode", "timing_profile", "interval_minutes", "lease_ttl_minutes", "renew_interval_minutes", "heartbeat_interval_minutes", "stale_after_minutes", "history_policy", "created_at", "updated_at"],
    "excluded": ["record_digest"]
  },
  "migration_record_digest": {
    "domain": "acf.finalize.migration.v1",
    "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_digest", "source_control_schema_version", "source_config_projection_digest", "mapping_version", "mapping_digest", "target_protocol_version", "source_snapshot_digest", "source_snapshot_locator", "target_config_digest", "target_config_locator", "revision", "state", "staging_prefix", "staged_control_digest", "staged_receipt_digest", "legacy_writer_matrix_digest", "legacy_binary_manifest_digest", "legacy_binary_manifest_locator", "receipt_digest"],
    "excluded": ["record_digest", "updated_at"]
  }
}
```
<!-- MIGRATION:DIGEST-PROJECTIONS:END -->

mapping v1 明确区分 raw source snapshot 与 effective config projection。raw snapshot 保留磁盘上的原始字段存在性和值，不补默认；effective projection 先按 versioned `default_rules` 复现 v1 loader 语义，再得到恰好 17 个 semantic config 字段并逐字段映射到 config-v2 同名字段。固定默认规则为：缺失 work_selection_mode→mission_wide；缺失 heartbeat→min(10,max(1,renew_interval_minutes//2))；缺失 stale_after→renew_interval_minutes；mapping descriptor 中既有 `strip_surrounding_whitespace` token 的精确定义为 v1 `str(value or "").strip()`：缺失/null/false/integer 0/空 array/空 object/空 string 归一为空，string 只按冻结的 Python whitespace 集 U+0009..000D、U+001C..0020、U+0085、U+00A0、U+1680、U+2000..200A、U+2028/U+2029/U+202F/U+205F/U+3000 去首尾；default_rules 中 absent_null_or_blank 的 blank 明确定义为该 normalization 结果为空。归一后非空只接受 standard/long-running/custom/legacy，归一为空时若 effective 五项 timing 精确匹配 standard(60,120,30,10,30) 或 long-running(60,180,45,10,25) 则取对应 profile，否则取 legacy。raw snapshot 保留原值，包括 false 与 U+001C 包裹的 recognized profile；truthy 非 string 和归一后的未知 string 拒绝。`source_control_digest`/`source_snapshot_digest` 绑定 raw source；`source_config_projection_digest` 绑定 default normalization 后的 effective 17-field projection。M2 同时比较当前 raw v1 source 与 immutable raw snapshot，并用相同 default_rules 重算 effective projection/config digest。独立 runtime_field_mappings 将可选 source generation 原值映射至 control-v2.preserved_generation，source field 缺失时 target 取显式常量 0，且原始 source snapshot 保持不变。显式 timing_profile 在 raw source 中按原值保存。额外绑定 migration/task identity、snapshot digest/locator、source digests 与 mapping version/digest。mapping descriptor 的完整 canonical bytes 计算 mapping_digest。任何 raw drift、default-rule 变化或 effective config 字段不一致均在 M2 前进入 needs_review。

source-control artifact 固定位于 task-local `migration/source-control.json`；v2 config authority 固定位于 `config-v2.json`。control-v2、migration intent、staged/final receipt 必须交叉绑定这两个 locator 与 digest。final receipt 从已验证 staged receipt 派生：复制除 staged schema_version、staged_receipt_digest、published_at 外的全部 typed 字段；将 schema_version 改为 acf.continuation.migration-receipt.v1，加入验证后的 staged_receipt_digest，计算最终 receipt_digest，再冻结首次 publish 的 published_at。final receipt 没有 state/revision/control.record_digest/intent.record_digest，也没有 final control 的 migration_receipt_digest。

staged_control_digest 绑定版本、protocol、migration/task identity、preserved_generation 与 source/config locator/digest；activation 前仍 MUST 按 Protocol 验证完整 staged control 结构、activating/null receipt 初值及 source/config/mapping/legacy gates，不能仅凭此投影认为安全。运行时 control.record_digest 覆盖其全部 mutable state、preserved_generation、receipt binding 和 revision，与 staged_control_digest 的用途不同。

依赖 DAG 为 source_control_digest → source_snapshot_digest → staged_control_digest → staged_receipt_digest → receipt_digest → control_record_digest / config_record_digest / migration_record_digest；mapping_digest 与 source/target config content digest 为独立叶节点，被 staged/final receipt 与 mutable authority 绑定。mutable record digest 不反向进入 staged/final 投影；control-v2.migration_receipt_digest、migration.receipt_digest 在完成态都等于 actual final receipt.receipt_digest。locator/time/self digest 的排除不授权改变 immutable record；matching existing receipt 必须只读重用原 bytes/时间。

真实 canonical UTF-8 bytes（无 BOM/结尾换行）与 domain-separated SHA-256 golden vectors 固定在 [validation/migration_golden_vectors.json](validation/migration_golden_vectors.json)，包含 typed source, snapshot, mapping, target config, staged control, staged receipt, final receipt；[migration_contract_regression.py](validation/migration_contract_regression.py) 逐字节验证并检查 source→snapshot→staged→final 关系及反向依赖 mutation。向量固定 typed object/array projection，并冻结递归 key sorting 与 UTF-8 编码规则。

## Required Cross-Record Invariants

这些 invariant 的执行语义只在 Protocol 中定义，schemas 只提供字段：

1. request ID 相同且 request digest 不同必须 idempotency_conflict。
2. guard CAS 比较 operation/epoch/revision/state/active plan；revision 成功后恰好 +1。
3. terminal receipt create-if-absent；已存在且 payload digest 相同为 replay，不同为 fail-closed。
4. receipt index partial/unknown 不能证明 not-found。
5. resolution activation 后 guard active plan 永不回退 original。
6. cleanup identity 必须精确绑定原 operation/lease/generation，不能批量清 successor。
7. raw credential、token、owner-context secret 禁止出现在 package/request/receipt/snapshot/log schema 字段。
8. caller request 在 dispatch 前必须同时持久化 task_id、request locator 与 deterministic operation_id；完整 checkpoint 子对象参加 request_digest，独立 checkpoint 写入不属于 v2 handoff；formal_operation_created=true/false/null 独立报告本轮已证明新建/已证明未新建/无法证明；null 仅对应 internal_error/70 的 indeterminate。operation_existence=present/absent/unknown 独立报告 authoritative 存在性，不能替代调用效果；queried/replayed/resumed 为 false 时仍可 present 并保留 operation，indeterminate 时仍可保留已证明的历史结果。
9. transaction package 的 targets 必须覆盖完整 original business write-set；任何 unknown/unsupported classification、unsafe path 或 target omission 都在 guard publish 前 fail closed。
10. resolution authority 只有在 trust_root + verification_method + evidence_digest + credential binding 全部验证后才具有权限语义；authority_digest 只证明 canonical record identity，不证明 issuer authenticity。
11. commit_started 一旦 durable 发布不可回退；任何由 committing 派生的 recovery state 均继承该事实，普通 abort 永久不再 eligible。
12. resolution authority 绑定 exact unsigned resolution_intent_digest 与 resolution_manifest_digest；最终 plan/package 再绑定 authority_digest。activation 消费 approved guard revision，recovery 绑定完整无环链与 active_package_digest，而不是要求旧 revision 等于当前 revision。
13. complete receipt index 只有 authority watermark 覆盖查询 snapshot 时才能证明 bounded range 内 absence；watermark 落后等价于 partial。
14. cleanup/handoff intent 必须在 own guard clear 前 durable；terminal 后只允许单调推进该 intent。
15. transaction guard 只能使用 common.guard_state；terminal receipt durable 后 own guard 可以短暂保留用于同 operation 的 intent/clear recovery，但 guard 本身永不写 committed/aborted，最终必须 absent。commit_started 一旦由 false 变 true，任何后续 guard revision 不得回 false。
16. resolution targets 必须与 original targets 按 logical_target 一一对应且无重复；mode 决定允许的 disposition。JSON Schema 的 uniqueItems 不足以证明 logical_target 唯一，必须运行 cross-record validator。
17. cleanup top-level completed/warning 只有在 index 与 handoff obligation 都已 terminal/not_required 时成立；否则 heavy-blob GC eligibility=false。
18. Effect Gate 必须同时验证 typed effect-contract 与 effect-snapshot；仅有 digest 不能推导 Effect Gate 通过。effect-snapshot 必须绑定完整 durable journal 的 journal_revision/journal_digest/entry_count，并证明 covered_effect_ids 精确等于完整 unresolved set。unresolved 定义为 status!=none 且 terminality!=terminal；v1 unresolved_count 只允许 0/1，>1、>256 条、重复 effect_id、journal incomplete/unknown/drift 均 fail closed。
19. task-level reservation-ledger 是 capacity authority；held_total_bytes 必须等于 ledger 中 held/operation_owned/reclaimable entry 的有效 reservation bytes 合计，所有成功 CAS revision 精确 +1。
20. finalize_scope_id projection 固定包含 `kind=finalize-handoff`；task/lease/generation 相同但 kind 不同的操作不得共享 scope authority。
21. `resolution_candidate` 尚未激活 authority；guard 的 active_plan_kind 必须仍是 original 且 resolution_id=null，只有 CAS 到 resolution_prepared 才切换 pointer。
22. operation-result 的 queried（status/find/diagnose）与 replayed 都是 read-only：changed_files/runtime_changed_files/planned_runtime_changes 必须为空，成功与失败均如此；诊断建议使用 next_actions。
23. migration source snapshot、source config projection、mapping-v1、staged config、control-v2、intent 与 receipts 的 identity/digest/17 个 mapped values 必须 cross-validate；可选 v1 generation 原值（缺失→明确 default 0）进入 control-v2.preserved_generation，并受 control record digest 与 staged projection 保护。M2 前仅当当前 v1 source 与 intent 精确匹配时，才可用同一 migration/task identity create-if-absent 重建缺失的 snapshot/config；已存在但 corrupt、identity/content drift 或 digest mismatch 的 immutable artifact 必须 needs_review、零覆盖、零 M2。snapshot/config 在 M2 replacement 前 durable；M3 在 v1 control 被替换后只信 durable snapshot/config，不得读取 v2 当 v1 重映射。
24. candidate marker 只有在 exact guard-publication record 预先 durable 后才存在；marker.guard_publication_digest 永久绑定初始 not_attempted/revision=0 projection digest，而不是后续 mutable publication record 的当前 digest。lookup/recovery 必须重建并验证该初始 projection，同时独立验证当前 publication record 的 state/revision/current digest 单调演进；revision 1/2（含 cancelled fence）不重发 marker、不增加 formal operation count。只有完整 not_attempted/revision=0、all-before、无 guard/receipt 才能证明 guard 从未发布。not_attempted+guard、publish_intent+no guard 只能按 Protocol §3.1/§3.2 恢复；published+no guard、record 遗失/损坏/异身份或 target drift 均须 needs_review，不得从 absence 推断。publish_intent/1 + exact initial live guard + clean/pending=null 是 §3.1 分支3的合法前缀，仅补 publication CAS published/2；现有 schema/projection 足以表达，无新增 record/字段。lookup/guard 不变、owner 失效与 response-loss/cancellation 分流及 fresh 正常 authority 均由该分支冻结，schema-valid 不代表满足其同锁跨 record proof。
25. owner abort、abandon-before-guard 与 restore_original_before resolution abort 使用互不替代的 proof/domain outcome；ordinary abort 只能是 prepared/original 且 commit_started=false，resolution restore-abort 保留 resolution/authority identity。receipt 后必须先 durable 写明 cleanup/index/handoff 的 not_required 或精确责任终态；若 reservation 存在，exact operation_owned reservation 与 clean ledger entry 的 identity/revision/digest 必须匹配且完整费用仍计入 held_total_bytes，这一对记录即 future-GC responsibility，可允许 clear exact own guard，不要求先 reclaim/release，也不得减计费用。实际 reclaim/release 仍要求 own guard absent、retention 与 §8.1 其余 GC prerequisites；不得触碰 successor 或 revoke 原 owner-context。
26. `continuation init --force` 是 legacy mutation entrypoint。v2-aware gate 必须在 shared task-state lock 下检查完整 protocol namespace，并先于 mkdir/write/replace/unlink；v2 authority、活动事务、活动 lease、未解决 external effect、不完整 lookup、未知/损坏状态均零 namespace 写拒绝。v2-unaware binary 若不可隔离，禁止 M2 activation。
27. v2 handoff 的 effective checkpoint status 必须最终解析为 running/waiting_external/reconciling。ready/blocked_human/paused/done 不属于 finalize-handoff status domain：显式值在 wire/durable schema 拒绝；status=null 若继承到这些值则 blocking preflight_rejected，formal operation=0、business write=0。
28. original handoff final mapping 固定：running -> state.status=running + fresh unresolved_count=0 + last_run/receipt released_to_running_handoff + wrapper normal_handoff/exit0；waiting_external -> exact final state.status=waiting_external + sole unresolved contract 显式允许 waiting_external + last_run/receipt released_to_reconciling + wrapper reconcile/exit4/review；reconciling -> exact final state.status=reconciling + final Effect Gate 对 reconciling 重验 + last_run/receipt released_to_reconciling + wrapper reconcile/exit4/review。terminal receipt、historical_result、last_run outcome 必须一致，Effect Gate 后不得隐式改 status。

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

business allowlist 是以下精确六元组；logical target 的 ordinal 也是固定顺序。R 为经 registry/root/task_id 身份验证后的 core._paths(root, task_id)["directory"]，不能由 caller 任意选择。

| ordinal | logical_target | Phase A key | physical target |
|---:|---|---|---|
| 0 | state.json | state | R/state.json |
| 1 | rounds.json | rounds | R/rounds.json |
| 2 | workspace.json | workspace | R/workspace.json |
| 3 | last_run.json | receipt | R/last_run.json |
| 4 | coordination.json | coordination | R/coordination.json |
| 5 | lease.json | lease | R/lease.json |

Phase A ReleasePlanBuilder 的 state/receipt 总是 write，lease 总是 delete；rounds/workspace/coordination 仅有非 None after-image 时 write。v2 完整 manifest 必须列出全部六个 target：可选无 after-image 项明确 preserve_current（验证 no-op，before/after state+digest 相同、after_blob_locator=null），不隐式遗漏。ordinal/target 集、classified original plan 与 package 一一相等；对每次实际 write_set omission 都返回 resolution_plan_incomplete/package_invalid 并零写。original-plan 与 package 的 write_after→present+digest+blob，delete_after→absent+null+null；preserve_current 不执行写。

control.json、state.lock、transactions/**、receipts/**、cleanup/**、migration/**、lookup-authority.json、index/**、reservations/** 是 protocol metadata 或锁，由各自发布协议维护，绝不能成为 business target。lease.json 是业务 release deletion，与 capability store/owner-context 清理不同。effects/pause/directives、owner-context、capability store、external effect、project/source 文件同样禁止；扩大 business 六元组必须显式 versioned contract。

path verifier 必须在打开文件前拒绝：absolute/UNC/device/drive-relative、空 segment、dot/dot-dot、ADS、Windows reserved device name、尾随点/空格 alias、case-fold duplicate，以及 symlink/junction/reparse 后越出 task-local runtime root。resolved final path 必须仍在 runtime root；要求 atomic replace 时还必须 same-volume。operation/request locator 使用固定 ASCII-safe identity segment，物理路径不参与 canonical identity。

schema 的 safe_locator 只是第一层语法过滤，不替代 runtime path verifier。caller request、before/after blob、resolution blob、handoff payload、authority evidence、effect snapshot 等所有 locator 都必须走同一 resolver；任何失败都在第一笔 business write 前 fail closed。

caller-request 是 durable envelope，payload 是 request-payload.schema.json 的完整 typed object，内含 checkpoint-payload.schema.json 的 complete checkpoint；canonical_request_bytes_b64 解码后只包含 payload 的 canonical bytes。envelope 的 locator、persisted_at、scope/operation ID 与 request_digest 不参与 payload digest。v2 仅合同化带同事务 checkpoint 的 handoff；单独 checkpoint/checkpoint_only 不属于 v2 request，旧 CLI checkpoint 不由本合同重新解释。

`request_file_locator` 是 client_request_id 的 durable binding locator，唯一格式为 task runtime root 相对路径 `continuation/requests/<ascii-safe-client_request_id>.json`。comparison namespace 是 `{task_instance_id, client_request_id}`，与 lease_id/generation/finalize_scope_id 无关；因此 operation_id 因新 lease/generation 改变时，仍必须先命中同一个 caller-request locator。binding 内容至少由完整 envelope 中的 payload/request_digest/canonical_request_bytes_b64/finalize_scope_id/operation_id 固定；同 locator 同 canonical request 为 replay，任一 request digest/bytes/typed payload 改变为 idempotency_conflict。活动 task_instance 不得 GC 该 envelope；ADR 的 caller_request_retention_seconds 只定义 task_instance 永久 non-runnable/archived 后的最小保留期。该 envelope 的 durable presence 不等于 formal operation 存在，candidate marker 仍是唯一 formal-operation publication authority。

### Capability-store protection

raw credential/token 只允许保存在 capability store。Windows protection contract 要求 inheritance disabled，允许读取/写入的主体仅为当前用户 SID 与 SYSTEM；无法读取 security descriptor、出现额外主体、继承开启或 capability path 本身为 reparse 时视为 protection failure。检查发生在 credential 首次读取前、每次 v2 activation 前和 credential epoch 变化后；失败结果固定为 capability_store_unprotected。

Path 必须为 task-local logical target；禁止 absolute path、..、symlink/junction/reparse 重定向到 allowlist 外、project 文件和秘密/config。

取消 audit 的稳定 locator 为 `transactions/<operation_id>/guard-cancellations/<source_authority_digest>.json`，由 source publishing authority 投影确定；记录自身的 cancellation_digest 独立计算，head pointer 用稳定 locator + cancellation_digest。重启后先读稳定 locator，保留首次 reason/published_at/bytes，再验证记录中的失效原因；不能按新时间或另一个 reason 重建/覆盖同 source audit。

## Compatibility

### Prepared workspace snapshot 与 capacity measurement 的底层绑定

publication 的新增 initial_guard_cancellation pointer 在 not_attempted/0、publish_intent/1、published/2 均为 null，只有 cancelled/2 非 null；从 cancelled record 重建 marker 初始 projection 时必须显式恢复 state=not_attempted/revision=0、published pointers=null、initial_guard_cancellation=null，然后校验 frozen marker digest。取消摘要不引用 cancelled publication/receipt digest；签名载荷不包含 signature_b64/cancellation_digest/published_at，完整 cancellation_digest 包含 signature_b64/published_at 且只排除自身，source_publication_digest 指向消费前 intent/1，故不会形成自引用环。

空 namespace 初始化 ledger revision=0 时，可绑定 source_ledger_revision=0 的初始化 measurement，但 entries 必须为空、held_total_bytes=0、accounting_state=clean/pending=null；它只描述初始化观察。第一次 admission 仍须同锁 fresh measurement（source=0）并 CAS ledger 到 revision=1。之后非初始化 measurement.source_ledger_revision 必须严格小于引用它的当前 ledger_revision。

`prepared_workspace_snapshot_digest` 的唯一 typed input 是 `workspace-components.schema.json`。Closure 同名 projection 包含 schema_version、snapshot_version、head、index_stage、tracked_dirty、untracked、rename_copy、symlink、stat_only、submodule；唯一排除 sampled_at。每个 array 项的全部 schema 属性都参加 digest，没有嵌套排除；不包含 package/operation identity、locator、fingerprint_digest 或任何父摘要，避免循环。domain 固定 `acf.finalize.prepared-workspace-snapshot.v1`，SHA-256(domain ASCII + NUL + canonical projection)，小写 64-hex；与七项 component domains、workspace-fingerprint domain 严格区分。内容摘要使用采样的实际原始文件 bytes；absent→null、symlink→原始 target、Git OID/mode/stage、stat-only 标志均按 typed component 合同，不以 stat size/mtime 代替 content。entries 按原始 UTF-8 path 字节排序；index 按 `(path UTF-8, stage)`，rename_copy 按 `(source UTF-8,destination UTF-8,kind)` 排序；完整 tuple 不重复，path 的 Windows case-fold alias 拒绝，不自动排序/normalize 收到的不合规对象。

immutable locator 固定为 `transactions/<operation_id>/prepared-workspace-components.json`，package.prepared_workspace_snapshot_locator 固定相对于该 operation root 的 `prepared-workspace-components.json`，必须先通过 §10.1 path/reparse/ACL/same-volume 检查。candidate marker 前 create-if-absent/flush/reopen typed input：先验证 actual content witnesses/entries，再复算七个 component digest，构造并复算 fingerprint；components.head 与 fingerprint.head/package.expected_head 相同、snapshot_version 相同、package.prepared_workspace_fingerprint 等于该 fingerprint digest，最后复算完整 snapshot digest并比较 package.prepared_workspace_snapshot_digest，再复算 package/marker。不同 operation 的 evidence 不能通过 locator substitution 替换本 operation 的 fixed input；existing mismatched bytes 为 immutable conflict，绝不 overwrite。snapshot digest 是语义输入 identity，sampled_at 不影响它，但 immutable 同 locator replay 仍要求完整 canonical bytes（含首次 sampled_at）一致。恢复读取 exact locator 并底层复算；fresh workspace 使用新采样与 prepared fingerprint 比较，不把旧 sampled_at 当 freshness。

v1 finalize prepare/recovery 不支持 submodule。`workspace-components.submodule` 必须为 `[]`（schema `maxItems=0`）；保留 required 字段、entry shape 与 `acf.finalize.workspace.submodule.v1` domain，仅允许空 component 参与父摘要。任意 submodule entry（clean/dirty、initialized/uninitialized、任意 HEAD/index 状态）或 HEAD/index 中 gitlink（mode `160000`）都必须在 preflight/recovery fail-closed，零 formal business writes；不得删除 entry、伪造空数组、只比较 path/head/index_head/dirty 或递归采样后放行。prepared evidence 和 fresh observation 都须拒绝；旧非空 snapshot 或 raw-content leaf 不自动迁移/重签为有效 package。合法空数组、现有普通文件/symlink 字段与 domains 保持兼容。具体先后顺序和恢复冻结见 Protocol §10。

所有 file leaf/content witness（tracked staged/unstaged、untracked，以及 before/after 文件 bytes 比较）统一复算 `SHA-256(acf.finalize.workspace-content.v1 ASCII || NUL || exact bytes)`；absent 仍为 null。raw `SHA256(bytes)` 即使为合法 64-hex、所有父摘要已自洽重算也必须拒绝。固定叶 bytes/domain wire/hash 及 bottom-up component→fingerprint/snapshot→package→guard/publication/cancellation 链见 `validation/final_p1_golden_vectors.json`；恢复派生向量同步复算，不能把 stored leaf/parent digest 当证据。

`reservation-ledger.measurement_digest` 的唯一 typed input 是 `storage-measurement.schema.json`；唯一 domain 为 `acf.finalize.storage-measurement.v1`。精确投影包含 schema_version、task_instance_id、measurement_id、source_ledger_revision、storage_root_locator、volume_identity、filesystem、sampler_version、measurement_method、total_bytes、volume_free_bytes、caller_available_bytes、measured_at；只排除 measurement_digest 自身，没有嵌套字段。所有 bytes 数值为非负整数且 `caller_available_bytes ≤ min(volume_free_bytes,total_bytes)`，bool/float/string coercion 不允许。首版仅 NTFS + sampler_version=1 + GetDiskFreeSpaceExW；三个 capacity 值来自同一次调用：caller_available_bytes=lpFreeBytesAvailableToCaller、volume_free_bytes=lpTotalNumberOfFreeBytes、total_bytes=lpTotalNumberOfBytes（调用者 quota-aware total，不是物理 volume total）。volume_free_bytes 可以大于 total_bytes，不能错误要求 volume free ≤ caller total；不拼装不同盘/调用。字段含义依据 [Microsoft GetDiskFreeSpaceExW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getdiskfreespaceexw)。measured_at 是当前锁内测量时刻并参加 digest，时间/volume/source revision 改变不能复用旧摘要。

locator 为 task-local `continuation/storage-measurements/<measurement_id>.json`；ledger.measurement_locator 是相对于 continuation 的 `storage-measurements/<measurement_id>.json`，必须精确匹配 input.measurement_id，路径安全/ACL/same-volume 规则同上。volume_identity 是打开该 continuation root 后解析出的稳定 volume identity（不是 caller 自报 drive letter），storage_root_locator 固定 continuation；根解析 volume 与 evidence 必须相同。先 typed/schema/path/current task/volume/time/三个 capacity 约束，再独立复算 measurement_digest 并比较 evidence 自身与 ledger 两处摘要；ledger.measured_free_bytes 必须逐值等于 caller_available_bytes，再复算所有 reservation records/entry identity/digest、held_total_bytes 与 ledger_digest。输入不含 held_total_bytes/entries/ledger_digest/pending transition 或保留空间结果，source_ledger_revision 只指向被测的前驱 revision，故无父摘要环。

每次 admitting held reservation 或 resolution capacity increase 必须持同一 task state lock fresh 调用 sampler：input.source_ledger_revision 等于 CAS 前的 ledger_revision，输入先 immutable create-if-absent/reopen，再将 locator/digest/free bytes 与 admission publishing ledger revision+1 一起 CAS；capacity 门禁使用 `caller_available_bytes - held_total_bytes`，不得重复减计或引用旧 measurement 替代 fresh capacity。仅 completion/replay、不新增容量的 metadata CAS 可保留这一 immutable measurement；其 source revision 必须早于当前 ledger_revision，不声称该值是当前实时可用空间。重启后旧 publishing prefix 可完成原已计费 reservation；若要另作 admission 必须重新测量。路径缺失、schema-valid 但任一 leaf/volume/value/revision/binding 不同、坏 hash、过期 admission sample、schema version/domain 不同均 fail closed、零 capacity admission 写。task 活动期间保留被 live ledger 引用的 measurement，不能先 GC input 再信 parent digest。

- Schema 版本升级必须显式 migration；不得 silently reinterpret 旧 payload。
- control-v2 使用独立 schema_version=acf.continuation.control.v2，旧 binary 必须在任何 mutation 前拒绝未知 schema。
- schemas 使用 JSON Schema 2020-12；相对 ref 必须可在离线 checkout 内解析。
- Proposed 的 operation-result.v1 尚未发布；本修复补足候选字段和枚举，不重新解释旧 CLI JSON。退出码 1/2/3/70 保持兼容，4/5 仅用于 Protocol §12 明确识别的新 v2 recovery/durability；unexpected=internal_error/70。
- validation/contract_regression.py 与 migration_contract_regression.py 只做 stdlib-only 结构与明确语义检查；所列完整实例另由已安装 PowerShell 7 Test-Json 执行 Draft 2020-12 验证，覆盖全部 concrete schemas 和 common 共享 defs。证据及边界见 [validation/Schema_Instance_Evidence.md](validation/Schema_Instance_Evidence.md)，不等于穷举实例/跨 record 或整个 Gate B0 通过。

## Closure 精确投影与无环绑定

本节替代上表中 request/result/resolution/authority/manifest/component 的摘要，下面 JSON 是这些字段投影的唯一精确清单。每个 digest 为 SHA-256(domain ASCII || NUL || canonical(projected object))；signature_payload 的同一 bytes 是 Ed25519 直接签名输入，其 SHA-256 只作 golden 诊断值，不以摘要代替原始签名载荷。fields 顺序不影响 canonical key 顺序；excluded 与 fields 必须穷尽对应 schema.properties。

<!-- CLOSURE:PROJECTIONS:START -->
```json
{
  "request_digest": {
    "domain": "acf.finalize.request.v1",
    "source": "request-payload.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "task_id",
      "client_request_id",
      "lease_id",
      "generation",
      "expected_head",
      "mode",
      "checkpoint"
    ],
    "excluded": [],
    "envelope_excluded": [
      "schema_version",
      "request_digest",
      "canonical_request_bytes_b64",
      "finalize_scope_id",
      "operation_id",
      "request_file_locator",
      "persisted_at"
    ]
  },
  "candidate_marker_digest": {
    "domain": "acf.finalize.candidate-marker.v1",
    "source": "candidate-marker.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "operation_id",
      "transaction_epoch",
      "package_digest",
      "guard_publication_digest"
    ],
    "excluded": [
      "marker_digest",
      "published_at"
    ]
  },
  "resolution_manifest_digest": {
    "domain": "acf.finalize.resolution-manifest.v1",
    "source": "resolution-intent.schema.json",
    "fields": [
      "schema_version",
      "operation_id",
      "resolution_id",
      "targets"
    ],
    "excluded": [
      "original_plan_digest",
      "mode",
      "resolution_manifest_digest",
      "resolution_intent_digest",
      "published_at"
    ]
  },
  "resolution_intent_digest": {
    "domain": "acf.finalize.resolution-intent.v1",
    "source": "resolution-intent.schema.json",
    "fields": [
      "schema_version",
      "operation_id",
      "resolution_id",
      "original_plan_digest",
      "mode",
      "targets",
      "resolution_manifest_digest"
    ],
    "excluded": [
      "resolution_intent_digest",
      "published_at"
    ]
  },
  "signature_payload": {
    "domain": "acf.finalize.resolution-signature.v1",
    "source": "resolution-authority.schema.json",
    "fields": [
      "schema_version",
      "authority_id",
      "issuer",
      "trust_root_id",
      "trust_policy_id",
      "verification_method",
      "authorization_evidence_digest",
      "authorization_evidence_locator",
      "verification_key_id",
      "revocation_snapshot_digest",
      "revocation_snapshot_locator",
      "authority_epoch",
      "task_instance_id",
      "operation_id",
      "lease_id",
      "generation",
      "credential_verifier_digest",
      "credential_epoch",
      "transaction_epoch",
      "guard_revision",
      "original_request_digest",
      "original_plan_digest",
      "active_plan_digest",
      "resolution_manifest_digest",
      "workspace_fingerprint",
      "effect_snapshot_digest",
      "permitted_resolution_mode",
      "issued_at",
      "expires_at",
      "revocation_epoch",
      "resolution_id",
      "resolution_intent_digest",
      "signature_algorithm"
    ],
    "excluded": [
      "signature_b64",
      "authority_digest"
    ]
  },
  "authority_digest": {
    "domain": "acf.finalize.resolution-authority.v1",
    "source": "resolution-authority.schema.json",
    "fields": [
      "schema_version",
      "authority_id",
      "issuer",
      "trust_root_id",
      "trust_policy_id",
      "verification_method",
      "authorization_evidence_digest",
      "authorization_evidence_locator",
      "verification_key_id",
      "signature_b64",
      "revocation_snapshot_digest",
      "revocation_snapshot_locator",
      "authority_epoch",
      "task_instance_id",
      "operation_id",
      "lease_id",
      "generation",
      "credential_verifier_digest",
      "credential_epoch",
      "transaction_epoch",
      "guard_revision",
      "original_request_digest",
      "original_plan_digest",
      "active_plan_digest",
      "resolution_manifest_digest",
      "workspace_fingerprint",
      "effect_snapshot_digest",
      "permitted_resolution_mode",
      "issued_at",
      "expires_at",
      "revocation_epoch",
      "resolution_id",
      "resolution_intent_digest",
      "signature_algorithm"
    ],
    "excluded": [
      "authority_digest"
    ]
  },
  "resolution_plan_digest": {
    "domain": "acf.finalize.resolution-plan.v1",
    "source": "resolution-plan.schema.json",
    "fields": [
      "schema_version",
      "operation_id",
      "resolution_id",
      "original_plan_digest",
      "mode",
      "targets",
      "resolution_manifest_digest",
      "resolution_intent_digest",
      "authority_digest"
    ],
    "excluded": [
      "published_at",
      "resolution_plan_digest"
    ]
  },
  "resolution_package_digest": {
    "domain": "acf.finalize.resolution-package.v1",
    "source": "resolution-package.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "operation_id",
      "lease_id",
      "generation",
      "transaction_epoch",
      "resolution_id",
      "resolution_intent_digest",
      "resolution_manifest_digest",
      "authority_digest",
      "resolution_plan_digest",
      "prepared_workspace_fingerprint",
      "effect_snapshot_digest",
      "reservation_id"
    ],
    "excluded": [
      "package_digest",
      "published_at"
    ]
  },
  "canonical_result_digest": {
    "domain": "acf.finalize.result.v1",
    "source": "terminal-receipt.schema.json",
    "fields": [
      "schema_version",
      "operation_id",
      "finalize_scope_id",
      "task_instance_id",
      "client_request_id",
      "request_digest",
      "lease_id",
      "generation",
      "transaction_epoch",
      "terminal_outcome",
      "business_committed",
      "domain_outcome",
      "original_plan_digest",
      "effective_plan_kind",
      "effective_plan_digest",
      "resolution_id",
      "resolution_authority_digest",
      "cleanup_intent_digest",
      "resolution_package_digest",
      "effective_resolution_authority_digest",
      "resolution_reauthorization_digests",
      "initial_guard_cancellation"
    ],
    "excluded": [
      "canonical_result_digest",
      "receipt_digest",
      "published_at"
    ]
  },
  "target_manifest_digest": {
    "domain": "acf.finalize.target-manifest.v1",
    "source": "transaction-package.schema.json",
    "fields": [
      "schema_version",
      "operation_id",
      "targets"
    ],
    "excluded": [
      "finalize_scope_id",
      "task_instance_id",
      "task_id",
      "client_request_id",
      "request_digest",
      "lease_id",
      "generation",
      "expected_head",
      "transaction_epoch",
      "package_digest",
      "guard_publication_locator",
      "credential_verifier_digest",
      "effect_contract_digest",
      "effect_snapshot_digest",
      "effect_snapshot_locator",
      "original_plan_digest",
      "original_plan_locator",
      "target_manifest_digest",
      "prepared_workspace_fingerprint",
      "prepared_workspace_snapshot_digest",
      "reservation_id",
      "durability_level",
      "storage_reservation_bytes",
      "cleanup_intent_source",
      "published_at",
      "prepared_workspace_snapshot_locator"
    ]
  },
  "guard_proposal_cancellation_digest": {
    "domain": "acf.finalize.guard-proposal-cancellation.v1",
    "source": "guard-proposal-cancellation.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "operation_id",
      "authority_epoch",
      "source_authority_revision",
      "source_record_revision",
      "source_authority_digest",
      "pending",
      "expected_guard",
      "reason",
      "previous_cancellation",
      "published_at"
    ],
    "excluded": [
      "cancellation_digest"
    ]
  },
  "lookup_record_digest": {
    "domain": "acf.finalize.lookup-authority.v1",
    "source": "lookup-authority.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "authority_epoch",
      "authority_revision",
      "record_revision",
      "state",
      "pending",
      "last_guard_cancellation"
    ],
    "excluded": [
      "record_digest",
      "updated_at"
    ]
  },
  "authority_snapshot_digest": {
    "domain": "acf.finalize.authority-snapshot.v1",
    "source": "lookup-authority.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "authority_epoch",
      "authority_revision"
    ],
    "excluded": [
      "record_revision",
      "state",
      "pending",
      "last_guard_cancellation",
      "record_digest",
      "updated_at"
    ]
  },
  "coverage_snapshot_digest": {
    "domain": "acf.finalize.coverage-snapshot.v1",
    "source": "receipt-index.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "shard",
      "covered_path_start",
      "covered_path_end",
      "authority_epoch",
      "coverage_through_authority_revision",
      "entries"
    ],
    "excluded": [
      "last_rebuilt_revision",
      "coverage_snapshot_digest",
      "completeness",
      "index_digest",
      "updated_at"
    ]
  },
  "reservation_digest": {
    "domain": "acf.finalize.reservation.v1",
    "source": "reservation.schema.json",
    "fields": [
      "schema_version",
      "reservation_id",
      "task_instance_id",
      "client_request_id",
      "operation_id",
      "lease_id",
      "generation",
      "revision",
      "state",
      "reserved_bytes",
      "resolution_extra_bytes",
      "created_at",
      "gc_state",
      "gc_manifest",
      "gc_manifest_digest"
    ],
    "excluded": [
      "updated_at",
      "reservation_digest"
    ]
  },
  "gc_manifest_digest": {
    "domain": "acf.finalize.gc-manifest.v1",
    "source": "reservation.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "operation_id",
      "reservation_id",
      "gc_manifest"
    ],
    "excluded": [
      "client_request_id",
      "lease_id",
      "generation",
      "revision",
      "state",
      "reserved_bytes",
      "resolution_extra_bytes",
      "created_at",
      "updated_at",
      "reservation_digest",
      "gc_state",
      "gc_manifest_digest"
    ]
  },
  "ledger_digest": {
    "domain": "acf.finalize.reservation-ledger.v1",
    "source": "reservation-ledger.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "ledger_revision",
      "measured_free_bytes",
      "measurement_digest",
      "held_total_bytes",
      "entries",
      "accounting_state",
      "pending_transition",
      "measurement_locator"
    ],
    "excluded": [
      "ledger_digest",
      "updated_at"
    ]
  },
  "index_stage_digest": {
    "domain": "acf.finalize.workspace.index-stage.v1",
    "source": "workspace-components.schema.json",
    "fields": [
      "schema_version",
      "snapshot_version",
      "entries"
    ],
    "entries_from": "index_stage",
    "entry_fields": [
      "path",
      "mode",
      "oid",
      "stage"
    ],
    "excluded": [
      "head",
      "tracked_dirty",
      "untracked",
      "rename_copy",
      "symlink",
      "stat_only",
      "submodule",
      "sampled_at"
    ]
  },
  "tracked_dirty_digest": {
    "domain": "acf.finalize.workspace.tracked-dirty.v1",
    "source": "workspace-components.schema.json",
    "fields": [
      "schema_version",
      "snapshot_version",
      "entries"
    ],
    "entries_from": "tracked_dirty",
    "entry_fields": [
      "path",
      "staged_state",
      "staged_digest",
      "unstaged_state",
      "unstaged_digest"
    ],
    "excluded": [
      "head",
      "index_stage",
      "untracked",
      "rename_copy",
      "symlink",
      "stat_only",
      "submodule",
      "sampled_at"
    ]
  },
  "untracked_digest": {
    "domain": "acf.finalize.workspace.untracked.v1",
    "source": "workspace-components.schema.json",
    "fields": [
      "schema_version",
      "snapshot_version",
      "entries"
    ],
    "entries_from": "untracked",
    "entry_fields": [
      "path",
      "kind",
      "content_digest",
      "symlink_target"
    ],
    "excluded": [
      "head",
      "index_stage",
      "tracked_dirty",
      "rename_copy",
      "symlink",
      "stat_only",
      "submodule",
      "sampled_at"
    ]
  },
  "rename_copy_digest": {
    "domain": "acf.finalize.workspace.rename-copy.v1",
    "source": "workspace-components.schema.json",
    "fields": [
      "schema_version",
      "snapshot_version",
      "entries"
    ],
    "entries_from": "rename_copy",
    "entry_fields": [
      "kind",
      "source",
      "destination"
    ],
    "excluded": [
      "head",
      "index_stage",
      "tracked_dirty",
      "untracked",
      "symlink",
      "stat_only",
      "submodule",
      "sampled_at"
    ]
  },
  "symlink_digest": {
    "domain": "acf.finalize.workspace.symlink.v1",
    "source": "workspace-components.schema.json",
    "fields": [
      "schema_version",
      "snapshot_version",
      "entries"
    ],
    "entries_from": "symlink",
    "entry_fields": [
      "path",
      "target"
    ],
    "excluded": [
      "head",
      "index_stage",
      "tracked_dirty",
      "untracked",
      "rename_copy",
      "stat_only",
      "submodule",
      "sampled_at"
    ]
  },
  "stat_only_digest": {
    "domain": "acf.finalize.workspace.stat-only.v1",
    "source": "workspace-components.schema.json",
    "fields": [
      "schema_version",
      "snapshot_version",
      "entries"
    ],
    "entries_from": "stat_only",
    "entry_fields": [
      "path"
    ],
    "excluded": [
      "head",
      "index_stage",
      "tracked_dirty",
      "untracked",
      "rename_copy",
      "symlink",
      "submodule",
      "sampled_at"
    ]
  },
  "submodule_digest": {
    "domain": "acf.finalize.workspace.submodule.v1",
    "source": "workspace-components.schema.json",
    "fields": [
      "schema_version",
      "snapshot_version",
      "entries"
    ],
    "entries_from": "submodule",
    "entry_fields": [
      "path",
      "head",
      "index_head",
      "dirty"
    ],
    "excluded": [
      "head",
      "index_stage",
      "tracked_dirty",
      "untracked",
      "rename_copy",
      "symlink",
      "stat_only",
      "sampled_at"
    ]
  },
  "guard_publication_digest": {
    "domain": "acf.finalize.guard-publication.v1",
    "source": "guard-publication.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "operation_id",
      "transaction_epoch",
      "package_digest",
      "state",
      "revision",
      "published_guard_revision",
      "published_guard_digest",
      "initial_guard_cancellation"
    ],
    "excluded": [
      "record_digest",
      "updated_at"
    ]
  },
  "cleanup_intent_digest": {
    "domain": "acf.finalize.cleanup-intent.v1",
    "source": "cleanup.schema.json",
    "fields": [
      "task_instance_id",
      "operation_id",
      "lease_id",
      "generation",
      "transaction_epoch",
      "owner_context_id",
      "owner_context_digest",
      "runner_id",
      "handoff_obligation_id",
      "handoff_payload_digest",
      "handoff_payload_locator"
    ],
    "excluded": [
      "schema_version",
      "terminal_receipt_digest",
      "cleanup_intent_digest",
      "handoff_ack_digest",
      "cleanup_revision",
      "state",
      "index_state",
      "handoff_state",
      "warning",
      "updated_at"
    ]
  },
  "reauthorization_signature_payload": {
    "domain": "acf.finalize.resolution-reauthorization-signature.v1",
    "source": "resolution-reauthorization.schema.json",
    "fields": [
      "schema_version",
      "reauthorization_id",
      "task_instance_id",
      "operation_id",
      "transaction_epoch",
      "resolution_id",
      "original_authority_digest",
      "fresh_authority_digest",
      "resolution_intent_digest",
      "resolution_manifest_digest",
      "resolution_plan_digest",
      "resolution_package_digest",
      "active_plan_digest",
      "active_package_digest",
      "expected_guard_revision",
      "workspace_fingerprint",
      "effect_snapshot_digest",
      "reason",
      "issued_at",
      "expires_at",
      "issuer",
      "trust_root_id",
      "trust_policy_id",
      "verification_method",
      "authorization_evidence_digest",
      "authorization_evidence_locator",
      "verification_key_id",
      "signature_algorithm",
      "revocation_snapshot_digest",
      "revocation_snapshot_locator",
      "authority_epoch",
      "revocation_epoch",
      "lease_id",
      "generation",
      "credential_verifier_digest",
      "credential_epoch",
      "fresh_authority_locator",
      "previous_reauthorization_digest",
      "expected_guard_state",
      "expected_commit_started",
      "expected_guard_digest"
    ],
    "excluded": [
      "signature_b64",
      "reauthorization_digest",
      "published_at"
    ]
  },
  "reauthorization_digest": {
    "domain": "acf.finalize.resolution-reauthorization.v1",
    "source": "resolution-reauthorization.schema.json",
    "fields": [
      "schema_version",
      "reauthorization_id",
      "task_instance_id",
      "operation_id",
      "transaction_epoch",
      "resolution_id",
      "original_authority_digest",
      "fresh_authority_digest",
      "resolution_intent_digest",
      "resolution_manifest_digest",
      "resolution_plan_digest",
      "resolution_package_digest",
      "active_plan_digest",
      "active_package_digest",
      "expected_guard_revision",
      "workspace_fingerprint",
      "effect_snapshot_digest",
      "reason",
      "issued_at",
      "expires_at",
      "issuer",
      "trust_root_id",
      "trust_policy_id",
      "verification_method",
      "authorization_evidence_digest",
      "authorization_evidence_locator",
      "verification_key_id",
      "signature_algorithm",
      "signature_b64",
      "revocation_snapshot_digest",
      "revocation_snapshot_locator",
      "authority_epoch",
      "revocation_epoch",
      "lease_id",
      "generation",
      "credential_verifier_digest",
      "credential_epoch",
      "fresh_authority_locator",
      "previous_reauthorization_digest",
      "expected_guard_state",
      "expected_commit_started",
      "expected_guard_digest"
    ],
    "excluded": [
      "reauthorization_digest",
      "published_at"
    ]
  },
  "prepared_workspace_snapshot_digest": {
    "domain": "acf.finalize.prepared-workspace-snapshot.v1",
    "source": "workspace-components.schema.json",
    "fields": [
      "schema_version",
      "snapshot_version",
      "head",
      "index_stage",
      "tracked_dirty",
      "untracked",
      "rename_copy",
      "symlink",
      "stat_only",
      "submodule"
    ],
    "excluded": [
      "sampled_at"
    ]
  },
  "measurement_digest": {
    "domain": "acf.finalize.storage-measurement.v1",
    "source": "storage-measurement.schema.json",
    "fields": [
      "schema_version",
      "task_instance_id",
      "measurement_id",
      "source_ledger_revision",
      "storage_root_locator",
      "volume_identity",
      "filesystem",
      "sampler_version",
      "measurement_method",
      "total_bytes",
      "volume_free_bytes",
      "caller_available_bytes",
      "measured_at"
    ],
    "excluded": [
      "measurement_digest"
    ]
  },
  "initial_guard_cancellation_digest": {
    "domain": "acf.finalize.initial-guard-cancellation.v1",
    "source": "initial-guard-cancellation.schema.json",
    "fields": [
      "schema_version",
      "approval_id",
      "task_instance_id",
      "operation_id",
      "transaction_epoch",
      "lease_id",
      "generation",
      "package_digest",
      "source_publication_digest",
      "source_lookup_authority",
      "initial_guard",
      "all_before_targets",
      "workspace_fingerprint",
      "effect_snapshot_digest",
      "action",
      "owner_invalid_reason",
      "issuer",
      "verification_key_id",
      "authority_evidence",
      "valid_from",
      "expires_at",
      "signature_algorithm",
      "signature_b64",
      "published_at"
    ],
    "excluded": [
      "cancellation_digest"
    ]
  },
  "initial_guard_cancellation_signature": {
    "domain": "acf.finalize.initial-guard-cancellation-signature.v1",
    "source": "initial-guard-cancellation.schema.json",
    "fields": [
      "schema_version",
      "approval_id",
      "task_instance_id",
      "operation_id",
      "transaction_epoch",
      "lease_id",
      "generation",
      "package_digest",
      "source_publication_digest",
      "source_lookup_authority",
      "initial_guard",
      "all_before_targets",
      "workspace_fingerprint",
      "effect_snapshot_digest",
      "action",
      "owner_invalid_reason",
      "issuer",
      "verification_key_id",
      "authority_evidence",
      "valid_from",
      "expires_at",
      "signature_algorithm"
    ],
    "excluded": [
      "cancellation_digest",
      "signature_b64",
      "published_at"
    ]
  }
}
```
<!-- CLOSURE:PROJECTIONS:END -->

resolution_manifest_digest 来自 unsigned intent 的完整 targets（含 resolution_current before-image），先按 ordinal 排序；resolution_intent_digest 再绑定它，且不含 authority。authority 绑定 intent+manifest，signature_payload 排除 signature_b64/authority_digest；authority_digest 包含已验证 signature，再生成 plan（完整复制 unsigned intent 内容，schema_version 改为 resolution-plan.v1）和 activation package。顺序 targets → manifest → intent → unsigned signed-payload → signature → authority → plan → package → guard；任何反向字段/不同复制值均拒绝，不能再让 authority 引用最终 plan digest。

resolution-current before-image 是 resolution draft 时当前 task-local canonical bytes，独立于 original before/after；recovery 只能接受 current-before 或批准的 resolution-after。preserve_current 以 current-before 为 after/no-op；restore_before 的 after 精确等于 original-before；apply_resolution_after 使用批准的显式 blob。resolution id 与 approved guard revision 进入 authority binding；active_package_digest 进入 guard CAS，package 同时绑定 exact reservation 与 effect/workspace。

request_digest 的 payload 必须包含完整 typed checkpoint：status、stage、next_action、completed、constraints、supersede_constraints、evidence_refs、open_questions、resolve_open_questions、plan_refs、verification 全字段随 request 一同 canonicalize；status/stage/next_action 的 null 表示保留 current value，列表必须显式提供且空列表表示本次无修改；不接受旧的根级 checkpoint 子集或单独 checkpoint mode。Authority Plan §27.1 的 finalize-request wire 先确定性 normalize：expected_lease_id→lease_id、expected_generation→generation，并由当前已选 task authority 填充 task_instance_id/task_id；caller 不能提供 target_disposition，也不能直接选择 released_to_reconciling。normalized durable request payload 因此同样不含 target_disposition；后续 running/reconciling terminal outcome 由 fresh state/effect/resolution 协议决定，不改变 caller request identity。request envelope 的 base64 decoded bytes 必须恰好为该 payload 的 canonical encoding；domain 不放入 base64，仅在 hashing 时前缀 domain+NUL。finalize scope/operation identity 沿用既有 typed vectors。canonical_result_digest 是 receipt 终态语义；当前 observation/查询 exit/cleanup 进度/后继 owner 不改变历史 digest。

workspace-components 的 entries_from 只换名为 entries；entry_fields 是每个 entry 精确字段，不得漏 staged/unstaged。各 array 按 path 的 Unicode scalar 顺序排序；index_stage 再按 stage；rename_copy 按 source,destination,kind 排序。重复路径（index 允许同 path 不同 stage）/Windows case-fold alias/未知模式/不稳定样本 fail closed。file content digest 为 SHA-256(acf.finalize.workspace-content.v1 ASCII || NUL || exact file bytes)，symlink target 不跟随链接；其 target string 原样 canonical，不 normalize。HEAD 与 snapshot_version 纳入最终 workspace-fingerprint 投影；其余仅已列七个 component digest，排除 fingerprint_digest/sampled_at。changed_during_sample 不生成可用 fingerprint。

coverage_snapshot_digest entries 按 record_locator,entry_type,operation_id 排序，必须是同一 clean authority snapshot 所有 receipts/candidates/guard 记录及 digest 的 complete bounded range；不得只覆盖 receipts。ledger_digest 中 pending_transition.desired_reservation 按 typed record 全部字段编码；reservation_digest 不含任何 ledger digest，故无反向环。gc_manifest 按 safe_locator 排序且无重复；它只准引用 heavy blobs，不能删除 immutable summary/receipt/caller identity 或业务 target。

固定 canonical bytes（含 domain+NUL 的十六进制）与 SHA-256 链见 validation/closure_golden_vectors.json；stdlib regression 只重算固定 typed fixture，不是 JSON Schema 引擎或 Phase B 实现。

### Initial live guard completion 的 fresh observation

Protocol §3.1 分支3的 metadata completion 不要求 workspace/HEAD/Effect 等于 prepare observation；它仍要求 exact consumed initial guard/lineage、receipt absence 与六项 all-before。operation-result 的可选 `effect_observation` 引用既有 effect-snapshot schema，在该 completion/replay 中必须报告完整 fresh 已验证 snapshot；workspace_observation 保留真实当前 fingerprint/review flag，review-only drift 顶层 review_required=true、routing=review、write_authority_granted=false。该字段仅为 invocation evidence，不增 durable record、不改 publication/package/guard digest 投影；未知证据拒绝，正常 abort/resolution gates 不变。

### Cleanup seed 与 observation 的同一 intent

cleanup_intent_digest = SHA-256(`acf.finalize.cleanup-intent.v1` ASCII || NUL || canonical(Closure 中同名 fields))。精确11字段均须出现，null 保留；无字段别名、默认补值或包装层。前五字段从 immutable transaction-package 顶层取得，后六字段从其 cleanup_intent_source 取得；cleanup record 中直接读取同名11字段。owner_context_digest 是唯一 owner digest，runner 仅有 runner_id；不得虚构 runner_digest。

`schema_version` 明确不参与 intent 投影：package 的 acf.continuation.transaction-package.v1 与 observation 的 acf.continuation.cleanup.v1 只负责各 record shape，必须分别验证，不能当作相同 payload schema。intent 编码版本仅由固定 domain cleanup-intent.v1 标识。package/receipt/self digest、所有其他顶层 package 字段及 cleanup 的 schema_version、terminal_receipt_digest、handoff_ack_digest、cleanup_revision、state、index_state、handoff_state、warning、updated_at 均排除；receipt 绑定 intent，而 intent 不反向绑定 receipt。

固定 seed→receipt→cleanup canonical bytes/SHA-256 与闭环一致性证据见 [cleanup_seed_golden.json](validation/cleanup_seed_golden.json)，由 closure regression 独立重算；任一 identity/owner/handoff 字段改变必须改变 intent，observation progress/ack/receipt/schema version 改变不改变 intent，但后者仍受各自 schema 与跨 record identity 验证。

### P1 跨 record 约束

Original recovery→prepared→owner abort 的 fresh proof/CAS 与初始 published guard lineage 唯一见 Protocol §1.2；published_guard_digest 不与当前前进后的 guard_digest 作相等要求。guard-history/<revision>/<guard_digest>.json proposals 使用既有 transaction-guard schema 和 guard_digest 投影；同 revision 不同 digest 可共存，只有 live guard 的 digest/previous_guard_digest 链标识已消费历史，无新增 authority plan。

lookup-authority.last_guard_cancellation 初始 null，后续 namespace publication 保留，取消仅按 Protocol §6.1.1 同锁 full CAS 更新为不可变取消记录的 exact locator/digest。取消记录完整复制 pending 与 expected guard，previous_cancellation 精确复制 source authority 的 pointer；source_authority_digest 绑定取消前 publishing record：从 audit 的 task_instance_id/authority_epoch/source_authority_revision/source_record_revision/pending/previous_cancellation，固定 source schema_version 与 state=publishing，重建 lookup_record_digest 的全部字段并重算；不得只信 audit 自报 source digest。取消 digest 不反向包含 clean authority digest，无循环。cancellation_digest 使用上述固定 domain/full fields（仅排除自身，published_at 参加摘要），首次 bytes 保留；取消链仅从 live lookup-authority pointer 解析，未挂接记录无取消成功含义。clean 的 record_revision=source+1，authority_revision 保持 source 值；guard 不变，旧 index 不恢复 complete。取消 schema 不能证明跨 record equality、fresh 失效原因或 CAS，必须运行确定性 oracle，并由 Phase B/C 在授权后证明真实同锁 durability。

Reauthorization 的 canonical fields/excluded 见 Closure JSON：签名包含 fresh authority、exact plan/package、CAS tuple、previous pointer、credential、reason 与全部 trust/evidence；digest 包含已验证 signature。published_at 不参与 digest，但 immutable replay 不得改写它。active_plan_digest=resolution_plan_digest、active_package_digest=resolution_package_digest 必须与原 activated artifacts 跨记录相等（JSON Schema 不表达值相等）。previous pointer 只能接已消费链；guard consumed_reauthorization_digest=null 表示未 reauthorize，original 始终 null。receipt 的三个 audit 字段进入 canonical_result_digest，resolution_authority_digest 仍是原 activation authority。域与 schema_version 固定 v1；Gate B0 尚未发布，不能把本轮 shape 扩展作为已有生产数据自动迁移。
