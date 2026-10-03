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
| control v2 | acf.finalize.control-v2.v1 |
| workspace fingerprint | acf.finalize.workspace-fingerprint.v1 |
| resolution | acf.finalize.resolution.v1 |
| resolution authority | acf.finalize.resolution-authority.v1 |
| migration | acf.finalize.migration.v1 |

Typed tuple identity 先编码为带字段名的 JSON object 再 hash，禁止字符串拼接。

## Record Catalog

| record | schema | authority / purpose |
|---|---|---|
| shared types | schemas/common.schema.json | ID、digest、state 枚举 |
| control v2 | schemas/control-v2.schema.json | protocol/migration enablement；必须与 v1 不兼容 |
| caller request | schemas/caller-request.schema.json | caller-first durable request/locator |
| transaction package | schemas/transaction-package.schema.json | immutable formal candidate identity + complete classified target manifest + plan/effect/workspace refs |
| transaction guard | schemas/transaction-guard.schema.json | current task mutation gate + active plan pointer |
| terminal receipt | schemas/terminal-receipt.schema.json | immutable historical terminal authority |
| public result | schemas/operation-result.schema.json | CLI/wrapper contract |
| receipt index | schemas/receipt-index.schema.json | rebuildable lookup cache；不是历史 authority |
| migration | schemas/migration.schema.json | v1→v2 durable migration state/receipt identity |
| resolution authority | schemas/resolution-authority.schema.json | externally verifiable authorization binding；digest 本身不等于 authenticity |
| cleanup | schemas/cleanup.schema.json | post-terminal hygiene/progress；精确绑定 task-instance/operation/epoch/receipt |

## Required Cross-Record Invariants

这些 invariant 的执行语义只在 Protocol 中定义，schemas 只提供字段：

1. request ID 相同且 request digest 不同必须 idempotency_conflict。
2. guard CAS 比较 operation/epoch/revision/state/active plan；revision 成功后恰好 +1。
3. terminal receipt create-if-absent；已存在且 payload digest 相同为 replay，不同为 fail-closed。
4. receipt index partial/unknown 不能证明 not-found。
5. resolution activation 后 guard active plan 永不回退 original。
6. cleanup identity 必须精确绑定原 operation/lease/generation，不能批量清 successor。
7. raw credential、token、owner-context secret 禁止出现在 package/request/receipt/snapshot/log schema 字段。
8. caller request 在 dispatch 前必须同时持久化 task_id、request locator 与 deterministic operation_id；formal operation 是否已经创建由服务端结果单独报告。
9. transaction package 的 targets 必须覆盖完整 original business write-set；任何 unknown/unsupported classification、unsafe path 或 target omission 都在 guard publish 前 fail closed。
10. resolution authority 只有在 trust_root + verification_method + evidence_digest + credential binding 全部验证后才具有权限语义；authority_digest 只证明 canonical record identity，不证明 issuer authenticity。

## Field Classification

| class | 示例 | durable package |
|---|---|---|
| public_text | stage、domain outcome | 允许 |
| hash_verifier | credential verifier、digest | 允许 |
| path_reference | task-local logical target | 仅 allowlist + path safety 通过后允许 |
| time_identity | timestamps、operation ID | 允许 |
| forbidden_secret | raw credential/token | 禁止 |
| unsupported_legacy | 未分类旧字段 | fail closed |

Path 必须为 task-local logical target；禁止 absolute path、..、symlink/junction/reparse 重定向到 allowlist 外、project 文件和秘密/config。

## Compatibility

- Schema 版本升级必须显式 migration；不得 silently reinterpret 旧 payload。
- control-v2 使用独立 schema_version=acf.continuation.control.v2，旧 binary 必须在任何 mutation 前拒绝未知 schema。
- schemas 使用 JSON Schema 2020-12；相对 ref 必须可在离线 checkout 内解析。
