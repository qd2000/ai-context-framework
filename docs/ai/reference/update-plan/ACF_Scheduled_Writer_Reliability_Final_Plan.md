# ACF Scheduled Writer 控制面可靠性增强实施计划（最终实施基线）

> **设计基线：** ACF `v0.0.3.102`  
> **文档版本：** Final Implementation Baseline  
> **日期：** 2026-09-30  
> **状态：** Final Implementation Baseline Pending User Approval  
> **实际实施授权：** `NONE`；本文不代表已经授权修改代码  
> **建议裁决：** `RECOMMEND_APPROVE_PHASE_A_AND_GATE_B0_DESIGN`  
> **替代关系：** 本文完整替代 Revision 5 及所有更早版本  
> **范围结论：** Phase A 的设计已可实施；Phase B/C 必须先通过本文 Gate B0；Acquire 与 DevSpace Bridge 继续后置

---

# 0. 最终修订说明

本版接受最后一轮合同复核，不再改变主架构、Phase A 范围或后续阶段顺序。

总体路线最终固定为：

```text
Phase A：release 普通异常事务加固
→ Gate B0：finalize 协议冻结
→ Phase B：持久 transaction 基础设施
→ Phase C：finalize-handoff + 故障注入 + dogfood
→ Gate C：决定是否进入 acquire
→ Phase D：acquire-or-recover
→ Phase E：DevSpace thin bridge
```

本次仅完成三项 Gate B0 微调：

1. **Resolution plan 自身成为可持久、可激活、可中断恢复的事务子协议；**
2. **Protocol v2 migration 增加半迁移恢复合同和唯一启用生效点；**
3. **历史定位不再依赖可能不完整的 receipt index，caller locator 补充 `lease_id`，新 attempt 前在锁内二次查重。**

同时定稿两项配套规则：

- guard 前自动 abandon 与 owner-authenticated abort 明确分开；
- 公共 JSON 示例升级为 Gate B0 必须产出的正式 schema，而不是实现者可自由解释的示意对象。

到此，整体实施计划停止反复重写。后续发现的源码、Windows、legacy writer、性能或文件系统事实，统一作为 Gate B0/Phase 实施证据处理；除非实测直接推翻安全前提，否则不再新增总体 Revision。

---

# 1. 最终决策摘要

## 1.1 是否值得开发

```text
值得开发，但必须分阶段。
```

| 能力 | 裁决 | 当前建议 |
|---|---|---|
| Release 普通异常多文件回滚 | **MUST** | Phase A 可单独授权 |
| Finalize transaction contract | **SHOULD / 高优先级** | 先完成 Gate B0 |
| Strict status / find / diagnose / recover / resolve | **SHOULD** | Phase B |
| `finalize-handoff` | **SHOULD / MVP 核心** | Phase C |
| `acquire-or-recover` | **SHOULD / 条件进入** | Gate C 后单独授权 |
| DevSpace status/finalize Bridge | **SHOULD** | ACF finalize 稳定后 |
| DevSpace acquire Bridge | **SHOULD / 后置** | ACF acquire 稳定后 |
| ACF 管理 Scheduled Task 启停 | **DO_NOT_IMPLEMENT** | 永不实施 |
| DevSpace 复制 ACF ownership 状态机 | **DO_NOT_IMPLEMENT** | 永不实施 |
| 数据库、daemon、常驻 agent runtime | **DO_NOT_IMPLEMENT** | 永不实施 |

## 1.2 当前建议不是实施授权

建议用户选择：

```text
APPROVE_PHASE_A_AND_GATE_B0_DESIGN
```

含义：

- 授权 Phase A 实现；
- 授权 Gate B0 的 ADR、schema、状态机、发布顺序和测试合同设计；
- Phase B/C 编码仍需 Gate B0 独立评审后再次授权；
- Phase D/E 未授权。

---

# 2. 背景与问题边界

## 2.1 当前控制链

正常 ownership：

```text
list → doctor → prompt → coordination attempt → claim → assert-owner
```

stale-owner：

```text
attempt → challenge → wait → evidence → reconcile → recover → assert-owner
```

结束一轮：

```text
checkpoint → release --handoff → post-release doctor
```

## 2.2 真实故障放大链

```text
checkpoint 成功
→ release 在进入 ACF 前被平台拒绝
→ lease 保留
→ owner stale
→ 下一 wake 需要 challenge/reconcile/recover
→ 调用数量增加
→ 外层随机拒绝机会进一步增加
```

## 2.3 本计划能解决

- release 内部普通异常部分提交；
- caller 分开执行 checkpoint/release 的空窗；
- 命令成功但响应丢失后的历史查询和 replay；
- 进程中断后的可证明 roll-forward / abort / review；
- 低层 mutation 覆盖未决 transaction；
- 后继 generation 覆盖旧 `last_run.json` 后仍能查询旧历史；
- cleanup 与后继 owner 的隔离；
- wrapper 对 ACF 私有状态机的重复实现。

## 2.4 本计划不能解决

- 外层平台一定批准工具调用；
- DevSpace command orphan claim；
- Scheduled Task enabled/disabled；
- 外部编辑器或直接 Git 对 worktree 的物理写入；
- 未知 external effect 的自动裁决；
- 没有证据的 WIP 语义判断；
- 未经验证的机器掉电级强事务保证。

---

# 3. 统一事实模型

## 3.1 Historical Result

回答：

```text
这个 operation 当时以什么终态结束？
```

由 operation 专属 immutable terminal receipt 证明。

终态：

```text
committed
aborted
```

特点：

- terminal 后不可变；
- 不被 `last_run.json` 覆盖；
- 不被后继 generation 覆盖；
- 不依赖当前 lease；
- 不授予当前写权限。

## 3.2 Current Observation

回答：

```text
当前 continuation、transaction、Git 和 workspace 是什么状态？
```

可随时间变化，包括：

- 当前 generation / lease / owner；
- transaction guard；
- 当前 HEAD / index / worktree fingerprint；
- effect 和 workspace summary；
- cleanup observation；
- storage / protocol health。

## 3.3 Authorization

回答：

```text
当前 caller 是否有普通业务写权限？
```

正常写权限要求：

```text
owner-context capability
+ active lease
+ matching generation
+ credential verifier
+ no transaction write-freeze
```

以下不是权限：

```text
runner-id
operation-id
client_request_id
terminal receipt
owner-file 路径字符串本身
```

## 3.4 Transaction Integrity

回答：

```text
持久 package、canonical ACF state 和 staged before/after 是否具有唯一解释？
```

它与 workspace observation、historical result 分开报告。

---

# 4. Phase A：Release Exception-Atomic Hardening

## 4.1 目标

只保证：

```text
同一 Python 进程内发生普通异常时
→ release 尽力恢复全部 canonical before-image
```

## 4.2 不保证

Phase A 不提供：

- 进程退出后的恢复；
- 跨调用 durable guard；
- response-loss replay；
- v2 downgrade fence；
- workspace crash revalidation。

## 4.3 实施要求

1. 审计 release 真实 write-set 和 helper caller graph；
2. 将 coordination timeout/release helper 改为 pure planning；
3. 所有 after-image 在第一次 canonical 写入前构造并验证；
4. 使用 `ExceptionAtomicReleaseExecutor` 执行 snapshot/write/delete/restore；
5. rollback 成功才声明 before-image 恢复；
6. rollback 失败返回精确路径，不宣称跨调用已阻断；
7. owner-context cleanup 放在 canonical commit 后；
8. cleanup 失败不撤销 release、不恢复 lease；
9. 保持旧 release CLI 正常路径兼容。

## 4.4 Phase A 验收

| 故障阶段 | 正确结果 |
|---|---|
| planning / validation | 零 canonical 写入 |
| commit 中失败、rollback 成功 | byte-for-byte before-image |
| rollback 失败 | 当前调用停止；报告失败路径；要求停止自动业务写和 fresh 审计 |
| canonical commit 成功、cleanup 失败 | commit 保持；warning；lease 不恢复 |
| 输出/传输失败 | Phase A 不承诺 replay，不得反向回滚已提交 release |

## 4.5 Phase A Gate

```powershell
uv run acf check template
uv run acf check --strict
uv run python scripts/minimal_smoke.py
uv run python scripts/upgrade_matrix.py --quick
uv run python -m unittest
uv build
```

另加每个真实 write/unlink/rollback 点的 fault injection。

---

# 5. Finalize Identity Model

## 5.1 Task Instance

Protocol v2 为每个 continuation task 增加稳定：

```text
task_instance_id
```

它在 init/migration 时生成，防止 task-id 被复用后历史定位混淆。

所有身份摘要统一使用 ADR-0008 与 Schema Catalog 冻结的版本化 typed JSON 编码：

```text
identity_digest(domain_tag, typed_projection) = lowercase_hex(SHA-256(
  ASCII(domain_tag) || 0x00 || canonical_json_utf8(typed_projection)
))
```

`canonical_json_utf8` 遵循 ADR-0008 的唯一字节规则；每个 identity 的 domain、schema version 和 typed projection 字段以 Schema Catalog 为唯一清单。禁止用字段字符串拼接或未分隔的 `+` 拼接计算身份。

## 5.2 Finalize Scope

```text
finalize_scope_id = identity_digest(
  "acf.finalize.scope.v1",
  {
    "task_instance_id": task_instance_id,
    "lease_id": lease_id,
    "generation": generation,
    "kind": "finalize-handoff"
  }
)
```

投影字段类型、canonical bytes 和 domain 必须与 Schema Catalog 的 `finalize_scope_id` projection 及 golden vector 完全一致。

合同：

- 一个 lease scope 最多成功 finalize 一次；
- 可以有多个 preflight-rejected attempt；
- 可以有多个已经 aborted 的 formal attempt；
- 同时最多一个 active prepared/committing transaction；
- committed 后不能再次 release。

## 5.3 Client Request Identity

Finalize request 必须包含非秘密稳定 ID：

```text
client_request_id
```

规则：

- 同一逻辑 attempt 的重试复用同一 ID；
- payload、expected HEAD/generation 或目标 disposition 有意改变时使用新 ID；
- 同 request ID + 同 digest：retry/resume/replay；
- 同 request ID + 不同 digest：`idempotency_conflict`；
- request ID 不是认证凭据。

## 5.4 Formal Operation Identity

只有全部 blocking preflight 通过后才创建：

```text
operation_id = identity_digest(
  "acf.finalize.operation.v1",
  {
    "task_instance_id": task_instance_id,
    "lease_id": lease_id,
    "generation": generation,
    "client_request_id": client_request_id
  }
)
```

该 typed projection 与 `finalize_scope_id` 独立，不包含 `kind`；domain、字段类型、canonical bytes 和 SHA-256 输出必须与 Schema Catalog 的 `operation_id` projection 及 golden vector 完全一致。

preflight rejected：

- 不发布 task-level guard；
- 不冻结 formal immutable intent；
- 不占用 lease 的唯一成功 finalize 名额；
- **保留 normalize 成功后已建立的 task-instance-wide 服务端 request-ID→digest binding；**
- caller 若改变请求必须换 ID；
- 相同 task_instance/client_request_id/canonical request 在重启后必须命中同一 binding，再执行 fresh preflight；
- preflight rejection 本身仍不形成 formal operation，也不产生业务写。

服务端持久 request-ID→digest binding 在 normalized caller-request envelope 验证成功后、任何 blocking preflight、operation exact lookup 或 formal package/candidate 发布之前，以 `continuation/requests/<client-request-id>.json` create-if-absent 建立；其 comparison namespace 为 `{task_instance_id, client_request_id}`，不按 lease/generation/scope 分片。该 binding 只证明“此 ID 已绑定到这些 canonical request bytes”，不证明 formal operation 已存在；formal operation 仍以 candidate marker 为唯一 publication authority。活动 task_instance 期间不得 GC 该 binding；相同 ID 改 payload（包括 lease/generation 导致 request_digest 改变）固定 idempotency conflict、零新 formal operation、零业务写。

---

# 6. Caller Request Persistence

## 6.1 Caller 责任

首次调用前，caller 必须原子持久保存：

```text
exact canonical request bytes
client_request_id
task_instance_id
task-id
lease_id
expected generation
expected HEAD
request digest
request file locator
deterministic operation locator inputs
```

其中：

```text
operation_id 按 §5.4 的唯一 typed projection 计算；此处不定义第二种编码。
```

`lease_id` 是非秘密定位字段，必须与 request 一起持久保存。仅保存 generation 和 request ID 不足以在 receipt index 缺失时精确推导历史 operation。

保存期至少覆盖：

```text
首次调用
→ terminal receipt 被 caller 观察
→ guard/cleanup 已达到调用方所需终态
→ 超过配置的 client retention
```

## 6.2 官方 Scheduled Writer

DevSpace Bridge 或 wrapper 使用独立 user-level runtime store，例如：

```text
<scheduler-bridge-state>/
  <project-id>/
    <task-instance-id>/
      requests/
        <client-request-id>.json
```

该记录至少包含：

```json
{
  "task_instance_id": "...",
  "task_id": "...",
  "lease_id": "...",
  "generation": 12,
  "expected_head": "...",
  "client_request_id": "...",
  "request_digest": "...",
  "request_file": "...",
  "operation_id": "..."
}
```

该 store：

- 不是项目事实源；
- 不包含 owner credential；
- 不替代 ACF operation intent；
- 用于 caller 重启后精确找回 operation，而不是搜索“最新 operation”。

Caller-side scheduler store 与 ACF server-side request binding 是两层不同责任：caller 必须在首次 dispatch 前保存自己的 request/locator；ACF 在 wire normalize + typed/canonical 验证成功后，将同一 logical request 以 task-instance-wide locator `continuation/requests/<client-request-id>.json` durable bind，再进入 blocking preflight。即使 preflight rejected、candidate 从未发布，该 server binding 仍跨进程重启保留；它不得被 caller-side store 替代，也不得被误解为 operation existence。重试相同 canonical request 时复用 binding 并重新执行 fresh gates；改变请求必须换 ID，跨 lease/generation 用同 ID 导致 digest 改变则 conflict。

## 6.3 Standalone CLI

Standalone caller 必须保留 `--request-file` 和 operation locator；ACF 不保证从 digest 还原原 request，也不保证从不完整索引猜出历史 operation。

## 6.4 重启恢复

caller 重启后：

1. 读取 durable request locator；
2. 优先使用 deterministic `operation_id` 直接查询；
3. 如只持有 locator inputs，则计算 operation ID 后查询；
4. 找到 committed / aborted / nonterminal，按正式状态处理；
5. 精确路径不存在但索引完整性不可证明时，返回 `operation_lookup_incomplete`，不得返回 `operation_not_found`；
6. 找不到 operation、索引/目录完整性已证明、且 owner capability仍有效，可在锁内二次查重后重发同一 exact request；
7. owner capability已失效时，不能宣称曾成功，也不能创建替代 request 冒充旧结果。

## 6.5 Caller Request 与 Index 的关系

Receipt index 只是查询缓存，不是 response-loss 恢复的唯一入口。

必须保证：

- exact operation ID 可直接映射到 receipt/package 路径；
- index 缺失或落后，不影响 deterministic direct lookup；
- partial-field search 在 index completeness 无法证明时返回 `operation_lookup_incomplete`；
- index repair 使用显式写命令，status/find 保持严格只读。

---

# 7. Immutable Terminal Receipt

## 7.1 唯一终态权威

```text
receipts/<operation-id>.json
```

是唯一 immutable terminal authority。

Receipt schema 至少包含：

```json
{
  "schema_version": "acf.continuation.operation-terminal-receipt.v1",
  "operation_id": "...",
  "task_instance_id": "...",
  "finalize_scope_id": "...",
  "client_request_id": "...",
  "request_digest": "...",
  "lease_id": "...",
  "generation": 12,
  "transaction_epoch": "...",
  "terminal_outcome": "committed | aborted",
  "business_committed": true,
  "domain_outcome": "released_to_running_handoff",
  "original_plan_digest": "...",
  "effective_plan_kind": "original | resolution",
  "effective_plan_digest": "...",
  "resolution_id": null,
  "resolution_authority_digest": null,
  "canonical_result_digest": "...",
  "terminal_at": "...",
  "receipt_digest": "..."
}
```

规则：

- receipt 文件存在不等于 release 成功；
- 只有 `terminal_outcome=committed` 且 `business_committed=true` 才证明业务提交；
- `terminal_outcome=aborted` 证明该 formal attempt 已取消且不得再提交；
- `domain_outcome` 说明实际完成的是正常 handoff、释放到 reconciling，还是其他正式结果；
- 使用 resolution plan 时，receipt 同时绑定原请求和最终 effective plan；
- terminal receipt 不保存 credential。

## 7.2 Committed Receipt

在以下条件全部满足后发布：

- guard 属于当前 operation / epoch / revision；
- 当前 active plan 已完整持久并正式激活；
- canonical after-images 全部验证；
- workspace/effect 合同针对 active plan 的 proposed state 通过；
- staged terminal receipt 内容已冻结。

Receipt 发布是 committed linearization point。

## 7.3 Owner-Authenticated Aborted Receipt

Prepared operation 的主动 abort 必须在 state lock 内验证：

- exact operation / transaction epoch / guard revision；
- guard state=`prepared`；
- `commit_started_at` 不存在；
- canonical targets 全部 all-before；
- 原 owner capability 仍合法认证；
- abort request 与 operation identity匹配。

发布顺序：

```text
验证
→ 原子发布 terminal_outcome=aborted receipt
→ 写 resolution summary
→ CAS 清除属于该 operation 的 guard
→ 保留原 owner-context
```

如果在 receipt 发布后、guard 清除前崩溃：

- 下一轮只允许补清该 operation 的 guard；
- 不得恢复原 finalize commit；
- 不得清理其他 operation 的 guard。

Aborted operation：

- `business_committed=false`；
- `domain_outcome=owner_authorized_abort`；
- `owner_context_cleanup=not_required`；
- guard 清除后，若原 lease仍有效且无其他冻结，正常 owner权限可重新计算；
- 新 formal attempt 必须使用新的 `client_request_id`。

## 7.4 Abandoned-Before-Guard Receipt

Candidate package 已正式发布，但 guard 从未发布、canonical targets 仍 all-before 时，可由恢复器在 state lock 内将其自动终结为：

```text
terminal_outcome=aborted
domain_outcome=abandoned_before_guard
business_committed=false
```

它与 owner-authenticated abort 不同：

- 证明条件是“从未进入 prepared/committing，且 canonical 零业务写”；
- 不需要旧 owner capability；
- 不允许作用于已有 prepared guard 的 operation；
- 不清理 owner-context；
- 不占用该 lease 的成功 finalize 名额；
- 用于清理 guard 发布前崩溃的 formal candidate，不得绕过 prepared abort 条件。

## 7.5 GC 条件

Committed：

- terminal receipt durable；
- own guard 已清除；
- cleanup completed或terminal warning已记录；
- retention满足。

Aborted：

- aborted receipt durable；
- own guard 已清除或从未发布；
- cleanup=`not_required`；
- retention满足。

---

# 8. Transaction Guard Contract

## 8.1 Guard Schema

```json
{
  "schema_version": "acf.continuation.transaction-guard.v1",
  "operation_id": "...",
  "finalize_scope_id": "...",
  "client_request_id": "...",
  "lease_id": "...",
  "generation": 12,
  "transaction_epoch": "...",
  "guard_revision": 3,
  "state": "prepared | committing | needs_recovery | needs_workspace_review | needs_review",
  "plan_digest": "...",
  "commit_started_at": null,
  "updated_at": "..."
}
```

## 8.2 Guard Ownership

任何命令修改或删除 task-level guard 前，必须：

1. 取得 task state lock；
2. 提供 expected operation ID；
3. 提供 expected transaction epoch；
4. 提供 expected guard revision；
5. 验证 current guard exact match；
6. CAS/单调更新 revision。

身份不匹配：

```text
transaction_guard_changed
```

零写返回。

## 8.3 Historical Replay 零写

普通历史 query/replay：

- 不清 guard；
- 不修 marker；
- 不更新 receipt；
- 不更新 cleanup；
- 不处理其他 operation。

修 guard 必须使用显式：

```text
operation recover / resolve
```

## 8.4 Guard 清理规则

### Clear Committed Guard

只有：

- terminal receipt=`committed`；
- current guard operation/epoch/revision匹配；
- guard属于同一 committed operation；

才可清除。

### Clear Aborted Guard

只有：

- terminal receipt=`aborted`；
- current guard operation/epoch/revision匹配；

才可清除。

旧 operation A 的 receipt 永远不能清除当前 operation B 的 guard。

## 8.5 Guard 不属于业务 Canonical Write-Set

`transaction_guard.json` 是协议元数据，不进入 release plan 的 business before/after target 集合。

业务 canonical target、protocol metadata、terminal receipt、cleanup observation 必须分别处理。

---

# 9. Package / Guard / Receipt 分类表

| 磁盘情况 | 正确解释 | 允许动作 |
|---|---|---|
| committed receipt，无 guard | 正常成功历史 | 只读 replay |
| owner-auth aborted receipt，无 guard | 正常主动取消历史 | 只读 replay；新 request可开始 |
| abandoned-before-guard receipt，无 guard | guard 发布前候选已安全终结 | 只读 replay；新 request可开始 |
| committed receipt，同 operation guard | commit 已完成但 guard 落后 | 显式 recover清 own guard；不重复业务提交 |
| aborted receipt，同 operation guard | abort 已完成但 guard 落后 | 显式 recover清 own guard；不得commit |
| terminal receipt，guard属于其他 operation | 当前另有 transaction | 保留guard；旧operation零写 |
| 正式 candidate package，无 terminal receipt、无 guard、canonical all-before | guard发布前崩溃的 candidate | 仅 exact not_attempted/0 可自动 `abandoned_before_guard`；publish_intent/1 按 Protocol §3.1 同身份恢复，原 owner 失效时仅可按 §3.2 fresh 外部批准、cancelled fence 与 `externally_cancelled_guard_publication` receipt 终结；不得业务commit |
| 正式 candidate package，无 terminal receipt、无 guard、canonical非all-before | 协议不一致现场 | `needs_review` |
| guard存在，package缺失/损坏 | 恢复证据不完整 | `needs_review`，阻断mutation |
| guard与package operation/epoch不一致 | registry corruption | `needs_review`，不得猜测 |
| resolution package存在但未激活 | resolution candidate | 原 active plan仍有效；可安全终结/重建 resolution candidate |
| guard已指向resolution，但resolution package缺失/损坏 | active plan证据不完整 | `needs_review`，禁止回退原 plan |

常规 mutation 不能只检查 guard 文件后就认定安全；guard absent 时只扫描**有界 active candidate 区**，不扫描全部终态历史。

自动 `abandoned_before_guard` 与 owner-authenticated abort 必须使用不同 `domain_outcome` 和证明条件。

publish_intent/1 且 guard absent 不能自动 abandon。原 owner 失效且 canonical all-before 时，Protocol §3.2 冻结独立外部授权取消：完整 typed approval 绑定 package/publication/lookup/initial proposal/all-before/workspace/effect，同锁消费不可逆 cancelled/2 fence，再完成 aborted/externally_cancelled_guard_publication receipt 与精确责任；business/owner 写为零，operation/epoch 不变。pending guard/create 只能按该 fence 取消，不可复用 guard/update cancellation；有 guard 或 third target/pending 则 review。

---

# 10. Transaction File Layout

```text
<task-dir>/
  transaction_guard.json
  transactions/
    candidates/
      <operation-id>/
        package_state.json
        intent.json
        plan.json
        before/
        after/
        staged_terminal_receipt.json
        resolutions/
          <resolution-id>/
            authority.json
            intent.json
            plan.json
            before/
            after/
            staged_terminal_receipt.json
            resolution_state.json
        resolution.json
        cleanup.json
    archive/
      <shard>/...
  receipts/
    <shard>/
      <operation-id>.json
  receipt_index/
    <shard>.json
  migrations/
    <migration-id>/
      intent.json
      migration_state.json
      staged_control_v2.json
      staged_receipt.json
      receipt.json
```

权威：

| 对象 | 权威用途 |
|---|---|
| `transaction_guard.json` | 当前 task-level mutation Gate和当前 active plan pointer |
| 原 `plan.json` | 原 finalize prepared 后冻结的 recovery write-set |
| `resolutions/<resolution-id>/plan.json` | 正式激活后取代原 plan 的 effective recovery write-set |
| `receipts/.../<operation-id>.json` | 唯一 terminal historical authority |
| `cleanup.json` | per-operation hygiene observation |
| `receipt_index` | 可重建查询缓存，不是历史权威 |
| `migrations/<migration-id>/migration_state.json` | 半迁移恢复状态 |
| `migrations/<migration-id>/receipt.json` | protocol v2 启用终态证据 |

Guard 必须显式记录：

```text
active_plan_kind = original | resolution
active_plan_digest
resolution_id
transaction_epoch
guard_revision
```

恢复器只执行 guard 指向且 digest匹配的 active plan。

---

# 11. State Transition Table

| 状态 | Formal transaction | 普通业务写 | 可换 request | 可 abort | Recovery 方向 | 新 claim | Terminal replay |
|---|---:|---:|---:|---:|---:|---:|---:|
| `none` | 否 | 正常owner规则 | 是 | 不适用 | 无 | 正常规则 | 否 |
| `preflight_rejected` | 否 | 原owner正常权限 | 是，新ID | 不适用 | 无 | 原owner仍在 | 仅返回诊断 |
| `candidate_published` | 尚未guard | state lock外不能视为freeze | 否 | not_attempted/0 才自动abandon；publish_intent/1 原 owner 失效时仅 Protocol §3.2 外部授权取消 | 不得业务commit | 扫描分类后决定 | 否 |
| `prepared` | 是，active plan=original | **冻结** | 否 | 条件允许 | abort或原plan roll-forward | 否 | status可查 |
| `committing` | 是，active plan=original | **冻结** | 否 | 否 | 原plan roll-forward | 否 | status可查 |
| `needs_recovery` | 是 | **冻结** | 否 | 仅prepared eligible | 当前active plan确定性recover | 否 | status可查 |
| `needs_workspace_review` | 是 | **冻结** | 否 | 视commit_started | 建立并激活resolution plan | 否 | status可查 |
| `resolution_candidate` | resolution尚未激活 | **冻结** | 否 | 可丢弃candidate | 原plan仍是active plan | 否 | status可查 |
| `resolution_prepared` | 是，active plan=resolution | **冻结** | 否 | 按resolution合同 | resolution plan roll-forward | 否 | status可查 |
| `resolution_committing` | 是，active plan=resolution | **冻结** | 否 | 否 | resolution plan roll-forward | 否 | status可查 |
| `needs_review` | 是 | **冻结** | 否 | 仅明确安全时 | 显式resolution | 否 | status可查 |
| `committed` | 终态receipt | 当前权限由后继状态决定 | 否 | 否 | 不再业务提交 | own guard清除后 | 是 |
| `aborted` | 终态receipt | own guard清除后重新计算 | 新ID | 已完成 | 不得commit | 正常规则 | 是 |

关键规则：

1. guard 指向 original plan 时，resolution candidate 的存在不会改变恢复方向；
2. 只有 resolution package 完整持久、effect/workspace Gate 重验通过并通过 CAS 激活后，guard 才可切换到 resolution plan；
3. guard 切换到 resolution 后，恢复器不得回退原 plan；
4. terminal receipt 必须记录 original request、original plan 和 effective plan；
5. `released_to_reconciling` 是 committed，但不是 clean handoff。

---

# 12. File Publication Order

## 12.1 原 Finalize 正常发布顺序

| 序号 | 动作 | 持久事实 | 崩溃后唯一解释 |
|---:|---|---|---|
| 0 | 锁外快速精确历史查询 | 无写入 | 仅优化，不作新建最终判据 |
| 1 | 取得state lock后再次精确查询和digest比较 | 无写入 | 并发相同请求在此收敛到replay/resume |
| 2 | owner认证、全部blocking preflight | 无formal transaction | 失败可修正，不锁死lease |
| 3 | 写完整candidate package并fsync | staging | canonical零写 |
| 4 | 原子publish candidate目录 | `candidate_published` | guard缺失时按有界分类处理 |
| 5 | 原子publish guard=`prepared`, active plan=original | 普通业务写冻结 | 可eligible abort或commit |
| 6 | 再核验canonical all-before和workspace fingerprint | guard仍prepared | 漂移则workspace review，不commit |
| 7 | guard=`committing`，记录commit_started_at并持久化 | commit已正式开始 | 禁止普通abort，只能roll-forward |
| 8 | 按original plan写canonical after/delete | 可能known-mixed | original plan staged after恢复 |
| 9 | 在锁内验证canonical all-after和workspace/effect合同 | 完整after | 可发布committed receipt |
| 10 | 原子publish terminal receipt=`committed` | **历史commit linearization point** | 不得重复业务提交 |
| 11 | 写resolution summary并CAS清own guard | 后继owner可进入 | receipt存在时只修own marker |
| 12 | 释放state lock | 当前transaction closed | 历史固定 |
| 13 | 精确旧context cleanup，单调更新cleanup | hygiene | 不影响后继owner |
| 14 | 输出JSON | caller可收到或丢失 | 按request/op replay |

## 12.2 Resolution Plan 发布与激活顺序

当原 operation 处于 `needs_workspace_review`：

| 序号 | 动作 | 当前有效计划 | 崩溃后解释 |
|---:|---|---|---|
| R0 | 只读生成review draft | original | 无写入 |
| R1 | 取得durable resolution authority并在锁内重核operation/guard/fingerprint | original | authority无效则零写拒绝 |
| R2 | 基于当前workspace/effect/proposed resolution state构造resolution package | original | 仅内存 |
| R3 | 为原plan所有target写明最终disposition，写resolution before/after并fsync | original | resolution candidate，尚未生效 |
| R4 | 原子publish完整resolution目录 | original | guard仍指向original，不能执行resolution |
| R5 | 在锁内重新验证effect Gate、workspace fingerprint和package完整性 | original | 漂移则保留review，不激活 |
| R6 | CAS更新guard：`active_plan_kind=resolution`, `resolution_id`, `active_plan_digest`, `state=resolution_prepared` | **resolution** | resolution正式生效点 |
| R7 | 再次确认resolution canonical all-before | resolution | 不符则needs_review |
| R8 | guard=`resolution_committing`并持久化 | resolution | 禁止回退original |
| R9 | 按resolution plan写全部target | resolution | 中断后按resolution staged after恢复 |
| R10 | 验证all-after及resolution effect/workspace合同 | resolution | 可发布terminal receipt |
| R11 | 按 resolution mode 发布 terminal receipt：两种 release/reconciling mode 为 committed；restore_original_before 仅为 aborted / resolution_restored_original_before；均绑定 original + effective resolution | resolution | 历史结果固定 |
| R12 | CAS清own guard、unlock、cleanup | terminal | 后继owner可进入 |

## 12.3 Resolution Plan 全覆盖要求

Resolution plan 必须为原业务 canonical write-set 中**每个 target**指定且冻结一个 disposition：

```text
apply_original_after
apply_resolution_after
retain_current_with_verified_digest
delete_as_original
verify_unchanged
not_applicable_by_source_map
```

禁止遗漏target。

如果任何原target无法安全处置：

```text
resolution_plan_incomplete
```

不得激活resolution plan。

## 12.4 Abort Linearization

```text
prepared + active plan=original + no commit_started + all-before + owner-auth
→ publish terminal receipt=aborted
→ CAS clear own guard
```

Resolution 已激活后不再使用原 plan 的普通 abort 规则；其处置必须服从resolution contract。

---

# 13. Historical Lookup and Digest Order

唯一权威顺序：

```text
1. 使用exact operation ID或完整locator直接定位
2. 比较request digest
3. digest不同 → idempotency_conflict，零写
4. digest相同 → committed / aborted / nonterminal分支
5. 只有完整性可证明的exact absence，才能返回operation_not_found
```

不得在 digest 比较前，因为 receipt 是 aborted 或 committed 就直接返回结果。

## 13.1 查询入口

```powershell
acf continuation operation status <worktree> `
  --task-id <task-id> `
  --operation-id <operation-id> `
  --json
```

```powershell
acf continuation operation find <worktree> `
  --task-id <task-id> `
  --task-instance-id <instance-id> `
  --lease-id <historical-lease-id> `
  --generation <historical-generation> `
  --client-request-id <request-id> `
  --json
```

完整 locator 可确定性推导operation ID，不依赖receipt index。

## 13.2 Index Completeness

`receipt_index` 是可重建缓存。

必须记录：

```text
index schema
shard range
last rebuilt revision
covered receipt path range
completeness = complete | partial | unknown
```

规则：

- exact direct path查询不依赖index；
- partial-field search只有在index completeness=`complete`时，缺失才可返回`operation_not_found`；
- `partial/unknown`必须返回`operation_lookup_incomplete`和repair next action；
- read-only find/status不自动repair；
- 显式 `operation index repair` 才可重建。

## 13.3 Receipt 发布与 Index 更新

Terminal receipt先发布，index后更新。

如果：

```text
receipt已发布
→ index更新失败
→ 首次响应丢失
```

caller仍可使用完整locator直接查询receipt。

Index失败：

- 不改变terminal historical result；
- cleanup/guard按原协议继续；
- 返回warning和显式repair建议；
- 不得将operation报告为不存在。

## 13.4 锁内二次查重

锁外快速查询仅用于减少开销。

准备建立新 formal operation前，必须：

1. 取得task state lock；
2. 使用完整locator重新检查receipt/candidate/guard；
3. 重新比较digest；
4. 若并发调用已经创建或提交，转为resume/replay；
5. 只有再次证明exact absence，才加载owner-file并创建新attempt。

这避免两个相同请求同时看到“无历史”，第二个因owner-file已被第一个清理而产生假失败。

## 13.5 通用规则

- 历史查询不要求旧owner-file；
- 不回退当前lease；
- 不回退最新operation；
- query不授予写权限；
- 索引不完整不是“operation不存在”的证据。

---

# 14. Authorization Freeze

prepared、committing、needs_recovery、needs_workspace_review、needs_review 期间：

```json
{
  "authorization_state": "transaction_restricted",
  "credential_authenticated": true,
  "write_authority_granted": false,
  "allowed_actions": [
    "operation_status",
    "operation_find",
    "operation_diagnose",
    "operation_recover",
    "operation_abort_if_eligible",
    "operation_workspace_review"
  ]
}
```

Guard 覆盖：

```text
claim
recover
checkpoint
release
heartbeat
renew
progress
effect prepare/update
workspace mutation
coordination mutation
pause/resume
directive mutation
owner migration
finalize-handoff
```

Recovery executor：

- 不取得普通owner权限；
- 只能写冻结plan的合法task-local target；
-不能改变request或扩大write-set；
-不能创建generation；
-不能修改项目文件。

---

# 15. Workspace Fingerprint Contract

## 15.1 Prepared Fingerprint 必须覆盖

1. HEAD object ID；
2. index fingerprint：对 `git ls-files --stage -z` 的 mode/blob/stage/path 流做canonical hash；
3. tracked staged/unstaged status；
4. tracked dirty path工作区内容digest；
5. untracked path及内容digest；
6. rename/copy原路径和目标路径；
7. symlink target；
8. `stat_only_paths`；
9. `workspace-components.submodule` typed component；v1 必须为空数组，见下方固定边界；
10. canonical snapshot version。

不能只依赖HEAD或工作树文件内容。

## 15.2 必测场景

- index-only变化，working tree内容不变；
- staged + unstaged双态；
- untracked内容变化；
- rename/copy；
- symlink target变化；
- stat-only变化；
- HEAD变化；
- 任意 submodule entry 或 Git index gitlink（mode `160000`）的 fail-closed 检查。

**v1 submodule/gitlink 固定边界：** v1 明确不支持 submodule。candidate marker、guard-publication record 或 transaction guard 发布之前，prepared evidence 与每次 fresh preflight/recovery observation 都必须验证 `workspace-components.submodule` 严格为 `[]`，且 Git index 中不存在 mode `160000`。任何 submodule entry（无论 clean/dirty、initialized/uninitialized 或其 HEAD/index 状态）及任何 gitlink 都必须 fail-closed；不得删除 entry、伪造空数组、仅比较 path/head/index_head/dirty，或递归采样后放行。拒绝必须发生在任何 candidate/guard publication 前，且为零 formal-operation/business writes。未来 submodule 支持必须作为版本化合同变更，重新冻结对应 schema、typed projection/domain、恢复规则与 golden vectors；实现不得自行放宽 v1。

## 15.3 恢复前重核

terminal receipt未发布前，每次roll-forward都必须重新采样真实workspace。

- fingerprint相同：可继续；
- prepared且commit未开始：原owner可abort、新request；
- committing/known-mixed且fingerprint变化：`needs_workspace_review`；
- receipt已committed后后继workspace变化，只是current observation，不影响旧历史。

---

# 16. Workspace Review Exit Contract

## 16.1 不允许的做法

- 无条件 `force`；
- 只把新fingerprint标成accepted后继续旧plan；
- 覆盖项目文件；
- 偷换原immutable plan；
- 自动把未知WIP判定为task-owned；
- 让新claim绕过guard；
- resolution plan未完整持久就开始写补救结果；
- resolution激活后又回退执行original plan。

## 16.2 Review Draft

```powershell
acf continuation operation workspace-review draft <worktree> `
  --task-id <task-id> `
  --operation-id <operation-id> `
  --json
```

严格只读，输出decision draft，绑定：

```text
operation_id
transaction_epoch
guard_revision
original request digest
original plan digest
active plan kind/digest
prepared workspace fingerprint
current workspace fingerprint
path-level drift
effect summary
current canonical transaction integrity
allowed resolution modes
```

## 16.3 授权来源

### 原 owner 仍有效、original commit未开始

可执行：

```text
abort-if-eligible
```

无需语义接受新WIP；abort后以新request重做preflight。

### Commit 已开始或原owner不可用

需要 durable `transaction_resolution_authority`：

- 由用户或更高项目authority在Scheduled Writer外部明确授权；或
- 由预先配置、用户批准的保守resolution policy授权；
- Scheduled Writer不能根据旧状态自行伪造authority；
- ACF只验证authority receipt绑定和结构，不裁决自然语言事实。

## 16.4 Resolution Package

Resolution 使用独立：

```text
resolution_id
resolution_epoch
resolution_authority_digest
supersedes_plan_digest
resolution_plan_digest
```

Package至少包含：

```text
authority.json
intent.json
plan.json
before/
after/
staged_terminal_receipt.json
resolution_state.json
```

`intent.json` 必须同时说明：

```text
原请求希望完成什么
为何原plan失效
当前workspace/effect observation
授权的resolution mode
最终允许的domain_outcome
```

## 16.5 Resolution Plan 激活

Resolution package完整持久化之前，original plan仍是active plan。

正式生效点只有：

```text
CAS更新transaction_guard
active_plan_kind=resolution
active_plan_digest=<resolution digest>
resolution_id=<id>
state=resolution_prepared
```

激活前崩溃：

- 原plan仍有效；
- resolution candidate可以丢弃或重建；
- 不得执行任何resolution after-image。

激活后崩溃：

- 恢复器只执行resolution plan；
- resolution写出的合法中间状态按resolution before/after分类；
- 不得被original plan误判为unknown third-state；
- 不得回退original plan。

## 16.6 Resolution Effect Gate

Resolution必须针对**resolution proposed state**重新验证effect合同。

默认安全出口：

```text
preserve_current_workspace_and_release_to_reconciling
```

只有在以下条件满足时才可激活：

1. 无unresolved effect；或
2. 正式effect合同明确允许`reconciling`状态继续保存：
   - durable external identity；
   -责任归属；
   -下一owner/轮次的监控与reconcile义务；
   -无依赖旧owner heartbeat的local live writer；
   -无unknown terminality。

以下情况必须继续阻断：

- 原`waiting_external`合同只允许waiting_external，不允许reconciling；
- resolution会丢失effect identity或责任；
- unknown external effect；
- local supervised process仍依赖旧owner。

Resolution不得成为绕过Effect Gate的例外入口。

## 16.7 Resolution Plan Target Completeness

Source map确定真实release write-set后，resolution plan必须对每个原target显式给出处置。

不能假设仅修改：

```text
state / round / workspace / lease
```

就一定闭合。

例如若真实write-set还包括：

```text
last_run
coordination
receipt metadata
其他source-map target
```

则resolution必须说明：

```text
沿用original after
使用resolution after
保留current并验证digest
按original删除
或因source-map证明not applicable
```

任何遗漏导致：

```text
resolution_plan_incomplete
```

## 16.8 最小安全出口

`preserve_current_workspace_and_release_to_reconciling`：

1. 不修改项目文件；
2. 保留当前全部WIP字节；
3. 使用正式resolution plan，而不是改写original plan；
4. 将state设置为`reconciling`；
5. 将漂移路径记录为待正式WIP/provenance review；
6. 释放旧lease；
7. 按完整target disposition完成所有原write-set对象；
8. 发布terminal receipt：
   - `terminal_outcome=committed`
   - `business_committed=true`
   - `domain_outcome=released_to_reconciling`
   - `effective_plan_kind=resolution`
9. 后续进入正式workspace handoff review/takeover；
10. 不宣称clean handoff。

## 16.9 Resolution Terminal Receipt

Terminal receipt必须同时记录：

```text
original_request_digest
original_plan_digest
resolution_id
resolution_authority_digest
effective_plan_digest
domain_outcome
canonical_result_digest
```

这样历史能够解释：

```text
原来请求正常handoff
最终因workspace drift经授权释放到reconciling
```

而不是把补救结果冒充原请求完整实现。

## 16.10 Wrapper Consumption

Wrapper除检查：

```text
historical_result.business_committed
authorization.write_authority_granted
transaction.requires_recovery
```

还必须检查：

```text
historical_result.domain_outcome
```

至少分流：

| domain_outcome | Wrapper行为 |
|---|---|
| `released_to_running_handoff` | 正常handoff |
| `released_to_reconciling` | 报告补救释放；下一wake优先WIP/provenance review；不得汇报clean success |
| `owner_authorized_abort` | 原owner可用新request重新preflight |
| `abandoned_before_guard` | 候选已安全终结，不代表业务提交 |
| `externally_cancelled_guard_publication` | 首次 publish_intent/1 在 all-before/无 guard 下由 fresh 外部批准终结；不授予 owner/业务写权限 |
| 其他blocked/review结果 | 按next_actions执行，不得继续普通业务写 |

## 16.11 Workspace Review Apply

```powershell
acf continuation operation workspace-review apply <worktree> `
  --task-id <task-id> `
  --operation-id <operation-id> `
  --decision-file <decision.json> `
  --authority-file <authority-receipt.json> `
  --expected-guard-revision <n> `
  --json
```

所有identity/digest/fingerprint/effect漂移均fail closed。

---

# 17. Cleanup and Successor-Owner Isolation

## 17.1 Cleanup Target

Committed receipt记录：

```text
old context_id
exact old handle
old lease_id
old generation
old runner_id
expected owner-context digest
```

Cleanup：

1. 只处理精确旧handle；
2. 不存在则idempotent completed；
3. 存在时核对全部旧identity和digest；
4. 不匹配不删除，只warning；
5. 延迟cleanup禁止调用批量`revoke_other_owner_contexts`；
6. 不查询“当前owner文件”。

## 17.2 Cleanup Observation

per-operation：

```text
cleanup.json
```

要求：

- `cleanup_revision`；
- 短锁或CAS；
- 状态单调：`pending → warning/completed/not_required`；
- completed不得被迟到callback改回pending；
- 不修改terminal receipt。

## 17.3 Commit Verification

Required all-after verification必须在：

```text
state lock内
terminal committed receipt发布前
```

完成。

解锁后只做：

- exact cleanup；
- 非权威audit/current observation。

后继owner出现不等于旧commit失败。

---

# 18. Public JSON Contract

Gate B0 必须交付正式 JSON Schema：

```text
acf.continuation.operation-result.v1
```

下面字段与枚举为规范性要求，不是示意文本。

## 18.1 Normative Common Object

```json
{
  "schema_version": "acf.continuation.operation-result.v1",
  "command": "continuation finalize-handoff",
  "ok": true,
  "error_code": null,
  "call_disposition": "started",
  "formal_operation_created": true,
  "operation": {
    "operation_id": "...",
    "client_request_id": "...",
    "request_digest": "...",
    "operation_state": "prepared",
    "active_plan_kind": "original",
    "active_plan_digest": "...",
    "resolution_id": null
  },
  "historical_result": {
    "terminal_outcome": null,
    "business_committed": false,
    "domain_outcome": null,
    "receipt_digest": null
  },
  "transaction": {
    "guard_state": "prepared",
    "requires_recovery": false,
    "guard_operation_id": "...",
    "guard_revision": 1,
    "transaction_integrity": "all_before"
  },
  "workspace_observation": {
    "stability": "stable",
    "prepared_fingerprint": "...",
    "current_fingerprint": "...",
    "review_required": false
  },
  "cleanup": {
    "state": "not_started",
    "revision": 0,
    "warning": null
  },
  "current_observation": {
    "generation": 12,
    "lease_state": "active"
  },
  "authorization": {
    "state": "transaction_restricted",
    "credential_authenticated": true,
    "write_authority_granted": false
  },
  "changed_files": [],
  "runtime_changed_files": [],
  "planned_runtime_changes": [],
  "warnings": [],
  "next_actions": []
}
```

## 18.2 Required Enums

### `call_disposition`

```text
started
resumed
replayed
queried
preflight_rejected
conflict
```

### `operation_state`

```text
none
candidate_published
prepared
committing
needs_recovery
needs_workspace_review
resolution_candidate
resolution_prepared
resolution_committing
needs_review
committed
aborted
```

### `terminal_outcome`

```text
committed
aborted
null
```

### `domain_outcome`

最低包括：

```text
released_to_running_handoff
released_to_reconciling
owner_authorized_abort
abandoned_before_guard
externally_cancelled_guard_publication
blocked_by_effect
blocked_by_workspace
identity_drift
null
```

### `transaction_integrity`

```text
not_applicable
all_before
all_after
known_mixed
unknown_third_state
package_missing
package_invalid
```

### `cleanup.state`

```text
not_started
pending
completed
warning
not_required
```

### Null 规则

- 非终态 `terminal_outcome/domain_outcome/receipt_digest` 必须为JSON `null`，不得省略或用空字符串；
- 不存在guard时 `guard_operation_id/guard_revision` 为null；
- cleanup与historical result分开，不得把cleanup warning写入immutable receipt。

## 18.3 `ok` 语义

`ok=true` 只表示命令成功产生有效、可解释的API结果。

它不等于：

- business committed；
- current write authority granted；
- transaction fully closed；
- normal clean handoff。

Wrapper必须检查：

```text
historical_result.business_committed
historical_result.domain_outcome
authorization.write_authority_granted
transaction.requires_recovery
workspace_observation.review_required
```

## 18.4 场景合同

| 场景 | 关键字段 | 语义 |
|---|---|---|
| Preflight rejected | formal_operation_created=false；call_disposition=preflight_rejected | 无正式transaction |
| Aborted replay | terminal_outcome=aborted；business_committed=false | 旧attempt已取消 |
| Committed receipt + own guard未清 | business_committed=true；requires_recovery=true | 不重做业务提交，只修own guard |
| Committed + owner cleanup warning | business_committed=true；cleanup=warning | 提交成功，仅卫生警告 |
| Needs workspace review | business_committed=false；write_authority=false；review_required=true | 必须走resolution |
| Released to reconciling | business_committed=true；domain_outcome=released_to_reconciling | 补救释放，不是normal handoff |
| Historical committed + successor owner | historical generation与current不同 | 旧历史有效，不影响新owner |
| Lookup incomplete | error_code=operation_lookup_incomplete | 不得解释为operation不存在 |

## 18.5 changed_files

- `changed_files`：项目/worktree文件；控制面命令通常为空；
- `runtime_changed_files`：ACF user-level运行态；
- `planned_runtime_changes`：dry-run计划；
- status/find/diagnose必须三者为空。

---

# 19. Exit Code Contract

Gate B0 最终冻结具体数字；建议：

| Exit | 类别 | 例子 |
|---:|---|---|
| 0 | 查询/重放/终态成功 | committed、aborted replay、status成功 |
| 2 | 安全blocked/preflight拒绝 | effect blocked、workspace preflight、operation not found |
| 3 | input/identity/auth/conflict | idempotency conflict、owner mismatch、generation drift |
| 4 | transaction recovery required | guard pending、needs workspace review、needs review |
| 5 | internal transaction/durability failure | rollback failed、package corruption、write failure |

命令差异：

- `operation status` 查询到needs_review仍可 exit 0，因为查询本身成功；
- `finalize-handoff` 遇到needs_review应 exit 4；
- committed但guard未清的 finalize invocation应 exit 4，同时明确`business_committed=true`；
- wrapper不得仅凭exit 0或`ok=true`判断提交或权限。

---

# 20. Migration Contract

```powershell
acf continuation migrate --enable-finalize-transactions ... --dry-run --json
acf continuation migrate --enable-finalize-transactions ... --apply --json
acf continuation migrate --enable-finalize-transactions ... --status --json
acf continuation migrate --enable-finalize-transactions ... --resume --json
```

## 20.1 Stable Migration Identity

```text
migration_id = hash(
  task directory identity
  + source control digest
  + target protocol version
)
```

首次prepare时生成并持久保存唯一：

```text
task_instance_id
migration_id
source control digest
target protocol version
```

中断后必须复用同一migration和task instance，禁止重新生成。

## 20.2 Dry-Run

必须：

- 零写入；
- `changed_files=[]`；
- `runtime_changed_files=[]`；
- 输出stable migration plan digest；
- 输出planned runtime changes；
- 检查state lock、active lease、effect、workspace、storage、legacy writers；
- 不创建task_instance_id。

## 20.3 Migration States

```text
none
prepared
activating
enabled
needs_recovery
needs_review
```

## 20.4 Apply / Resume Protocol

### M0：锁内 fresh Gate

每次apply/resume都重新检查：

- state lock；
- no active lease；
- no unresolved transaction；
- effect journal valid且unresolved=0；
- workspace valid或安全absent；
- storage preflight；
- legacy writer Gate。

不得复用过时dry-run结论。

### M1：Prepare

在不改变control v1的情况下：

- 写migration intent/state；
- 分配并持久保存task_instance_id；
- 初始化protocol目录；
- 写staged control v2；
- 写staged migration receipt；
- fsync package；
- state=`prepared`。

此时旧task仍是v1，migration未启用。

### M2：Activation / Downgrade Fence

在Gate再次通过后，原子替换control为：

```text
control v2
migration_state=activating
migration_id
task_instance_id
```

这是protocol v2启用和旧binary fail-closed的生效点。

新binary看到`activating`时：

- 只允许migration status/resume/diagnose；
- 禁止普通continuation mutation。

### M3：Finalize Enablement

- 验证protocol结构完整；
- 发布immutable migration receipt；
- 原子更新control v2 `migration_state=enabled`；
- migration state=`enabled`。

只有以下全部一致，才可返回：

```text
already_enabled
```

- control v2 enabled；
- task_instance_id一致；
- protocol目录完整；
- migration receipt存在且digest匹配；
-无migration recovery marker。

## 20.5 Partial Migration Recovery

### v1 + prepared package

- 迁移尚未生效；
- resume复用同一migration/task instance；
- 重新执行所有Gate；
- 不返回already_enabled。

### v2 activating + receipt缺失

- downgrade fence已生效；
- 普通mutation阻断；
- resume验证package后完成receipt和enabled；
- 不生成新task instance。

### v2 enabled + receipt/structure不一致

```text
migration_incomplete
```

进入migration recovery，不得返回already_enabled。

### Migration package损坏或第三态

```text
migration_needs_review
```

不得猜测或静默重建identity。

## 20.6 Replay

重复apply/resume只有在完整enabled判据满足时：

```text
already_enabled
```

零写、相同task_instance_id、相同migration receipt identity。

## 20.7 Kill-Point Matrix

必须在以下每一步后强杀并重启：

- migration intent；
- task_instance_id持久化；
- protocol目录初始化；
- staged control；
- staged receipt；
- control v2 activating发布；
- migration receipt发布；
- control enabled更新。

每种现场必须有唯一status和resume行为。

---

# 21. Legacy Binary / Downgrade Gate

## 21.1 必须实测

覆盖部署范围内可能运行的所有旧writer：

- v0.0.3.102；
- Phase A 独立发布但尚不支持v2的版本；
- 仍被Scheduled Task/全局PATH/固定脚本引用的其他版本。

逐入口：

```text
claim
recover
checkpoint
release
heartbeat
renew
progress
effect prepare/update
workspace mutation
coordination mutation
pause/resume
directive mutation
owner migration
```

证明：

- 在副作用前读取共同格式/control schema；
- 对v2 task fail closed；
- 零canonical写。

## 21.2 新 Sentinel 不能约束旧程序

如果旧binary从不读取新sentinel：

```text
给新版本增加sentinel
≠
旧binary受约束
```

因此不能把“补新guard”当作旧binary保护退路。

## 21.3 Gate Failure 处理

如果任一旧writer无法证明fail closed：

- Gate B不通过；
- 不迁移canonical task到v2；
- 必须先实现并验证运行环境隔离，例如：
  - pin exact新binary路径；
  - 停止/移除旧Scheduled Writer；
  - 使用只暴露给新Bridge的隔离runtime state root；
  - 确认旧进程不再能定位该v2 task。

无法证明隔离时不得启用v2。

---

# 22. Data Classification and Path Safety

## 22.1 Hard-Coded Target Allowlist

Transaction plan不得接受任意path。

只允许源码定义的task-local logical targets；最终名单由source map冻结。

禁止：

- arbitrary absolute path；
- `..`；
- symlink/junction/reparse redirect；
- owner-context内容；
- 项目文件；
- secrets/config；
- manifest临时扩展未知target。

## 22.2 Field Classification

Gate B0产出字段分类：

```text
public text
hash/verifier
path/reference
time/identity
forbidden secret
unsupported legacy field
```

已知要求：

- lease仅保存credential verifier；
- owner-context内容永不stage；
- raw credential/token永不进入package；
- public request继续credential-like拒绝；
- 不支持的legacy schema不得盲目原样复制。

## 22.3 Raw Preservation

只有通过schema和classification的canonical文件才允许保存raw before/after。

检测到禁止复制的数据：

```text
transaction_sensitive_state_refused
```

不得脱敏后冒充可原样恢复。

---

# 23. Windows Durability Contract

## 23.1 保证等级

| Level | 场景 | 目标 |
|---|---|---|
| E | 同进程普通异常 | Phase A保证exception rollback |
| P | Python进程被kill后重启 | Phase B/C必须通过failpoint恢复 |
| R | Windows正常/异常重启 | 只有测试通过的文件系统/写法才声明支持 |
| L | 突然掉电/存储控制器丢写 | 首版不默认保证 |

## 23.2 Durable Primitive

Gate B0必须冻结：

- file flush/fsync；
- atomic replace/rename；
- marker发布顺序；
- parent directory durability在Windows上的实现或限制；
- receipt与guard删除的持久化边界；
- unsupported filesystem行为。

## 23.3 Kill-Point Matrix

进程在以下每一步后强杀并重启：

- 每个candidate文件写入；
- candidate目录publish；
- guard prepared；
- guard committing；
- 每个canonical target；
- all-after verify；
- terminal receipt publish；
- guard clear；
- cleanup update。

若Windows/文件系统无法证明某层保证，文档和JSON必须降级声明，不得过度承诺。

---

# 24. Storage, Retention, and Scan Cost

## 24.1 Storage Preflight

prepared前估算：

```text
before bytes + after bytes + metadata + receipt + safety headroom
```

全部staging成功并完成目标durability后才可发布guard。

## 24.2 Nonterminal

- 不可删除；
- 不可因空间压力丢弃；
- 空间不足保持guard/package并返回恢复条件；
- 不继续普通业务写。

## 24.3 Terminal GC

满足terminal receipt、own guard clear、cleanup终态和retention后，才可删除large before/after blob。

保留：

- terminal receipt；
- intent摘要；
- plan摘要；
- resolution；
- cleanup终态；
-审计digest。

N/T默认值由Gate B0冻结。

## 24.4 Bounded Scan

正常mutation路径：

```text
O(1)读取transaction_guard.json
```

Guard absent时：

- 只扫描有界 `transactions/candidates`；
- 每task限制候选数量；
- 不扫描全部archive/receipt历史。

Historical find：

- operation ID可直接路径定位；
- request查找使用sharded index；
- index损坏时由显式repair重建，不在每次mutation中全扫。

## 24.5 性能指标

Gate C记录：

- 每wake控制调用数；
- control wall time；
- guard check p50/p95；
- status p50/p95；
- recovery wall time；
- 每package磁盘字节；
- scan path count；
-人工介入次数；
- stale lease内部成因次数。

---

# 25. Strict Read-Only Status / Diagnose

## 25.1 ACF Logical Snapshot

在task state lock内读取：

- guard；
- package/receipt；
- control/state；
- lease；
- round/effect；
- workspace manifest；
- cleanup。

## 25.2 Workspace Sampling

Task lock不能冻结Git。

单独返回：

```json
{
  "workspace_observation": {
    "head": "...",
    "index_fingerprint": "...",
    "worktree_fingerprint": "...",
    "started_at": "...",
    "completed_at": "...",
    "stability": "stable | changed_during_sample | unavailable"
  }
}
```

必要时双采样；不稳定返回`workspace_snapshot_unstable`。

## 25.3 Zero Mutation

status/find/diagnose：

- 不写guard；
- 不写needs_review；
- 不刷新challenge timeout；
- 不ACK owner；
- 不cleanup；
- 不修index；
- 不更新operation timestamp。

真正状态改变只能由recover/abort/resolve。

---

# 26. Phase A Executor vs Durable Executor

共享：

```text
ReleasePlanBuilder
schema validation
logical target allowlist
atomic write/delete primitive
canonical verification
```

分离：

```text
ExceptionAtomicReleaseExecutor
  ordinary exception → rollback before

DurableFinalizeExecutor
  prepared crash → roll-forward staged after
```

Finalize prepared 后禁止调用带自动before rollback语义的Phase A executor。

---

# 27. Finalize-Handoff Algorithm

## 27.1 Request

```json
{
  "schema_version": "acf.continuation.finalize-request.v1",
  "client_request_id": "req-...",
  "mode": "handoff",
  "expected_lease_id": "...",
  "expected_generation": 12,
  "expected_head": "...",
  "checkpoint": {
    "status": "running",
    "stage": "...",
    "next_action": "...",
    "completed": [],
    "constraints": [],
    "supersede_constraints": [],
    "evidence_refs": [],
    "open_questions": [],
    "resolve_open_questions": [],
    "plan_refs": [],
    "verification": []
  }
}
```

## 27.2 权威算法

### Step 1：锁外快速精确定位

- 使用完整locator直接查receipt/candidate；
- 比较digest；
- exact committed/aborted可快速返回；
- index不完整不能返回not found；
- 该步骤仅是优化，不授权创建新operation。

### Step 2：取得state lock后重新定位

在加载owner-file和创建新attempt前：

1. 再次直接查询exact operation path；
2. 检查receipt/candidate/guard；
3. 再次比较digest；
4. 若并发调用已经创建或提交，转resume/replay；
5. 只有再次证明exact absence，才进入新请求preflight。

### Step 3：Replay / Recovery

- committed exact：不读owner-file，返回历史结果+当前观察；
- aborted exact：不读owner-file，返回取消结果；
- own guard pending：按active plan进入recovery；
- other guard：旧operation零写；
- lookup incomplete：返回repair next action，不创建新operation。

### Step 4：新请求 Preflight

- 加载owner-file并认证；
-验证lease/generation/HEAD；
-确认无activeguard；
-读取ACF snapshot；
-采样完整workspace fingerprint；
-在内存应用checkpoint，得到`proposed_state`；
-基于`proposed_state`评估effect Gate；
-计算workspace handoff；
-再次采样workspace；
-数据分类、target allowlist、storage、legacy writer Gate；
-失败则preflight rejected，不创建formal operation。

### Step 5：Prepare

- 创建candidate package；
- durable publish candidate；
- publish guard=`prepared`, active plan=original；
- ordinary write authority冻结。

### Step 6：Pre-Commit Revalidation

- canonical all-before；
- workspace fingerprint；
- package/schema/path/digest；
-漂移则eligible abort或workspace review，不进入commit。

### Step 7：Original Commit

- guard=`committing`；
-持久commit marker；
-写original plan canonical after；
-删除lease；
-验证all-after；
-验证workspace/effect合同；
-publish committed terminal receipt；
-CAS清own guard；
-unlock。

### Step 8：Workspace Resolution

若进入needs_workspace_review：

- 生成只读draft；
-取得durable resolution authority；
-构造、持久、重验resolution package；
-CAS激活resolution plan；
-后续恢复只执行resolution plan；
-重新验证resolution proposed state的Effect Gate；
-完成完整target disposition；
-publish receipt，domain_outcome如`released_to_reconciling`。

### Step 9：Cleanup / Output

- exact old context cleanup；
-单调cleanup update；
-index best-effort update；
-输出；
-响应丢失按request/op direct lookup replay。

---

# 28. Effect Gate

统一基于：

```text
proposed_state
```

Gate 的 fresh effect evidence 必须绑定完整 durable effect journal，而不是只观察某一条 external effect。v1 读取同一 observation boundary 下的完整 journal，effect_id 唯一、按 Unicode scalar 排序，最多 256 项；对每项 normalize effect_id/effect_contract_digest/status/external_identity/responsibility/local_writer_live/terminality，并以 domain `acf.finalize.effect-journal.v1` 对 {schema_version="acf.continuation.effect-journal-projection.v1", journal_revision, entries} 计算 canonical digest。journal 不完整、revision/digest 漂移、重复 ID、条目超界都 fail closed。

unresolved 定义为 status!=none 且 terminality!=terminal。effect snapshot 必须同时报告完整 journal revision/digest/entry_count、unresolved_count、covered_effect_ids；covered_effect_ids 必须精确等于完整 unresolved set。v1 明确只支持 unresolved_count=0 或 1；>1 即 blocked_by_effect，不允许把多 effect 合并成一条摘要。加入第二个 prepared effect、mixed contracts 或任何 journal drift 都必须改变覆盖证明或直接拒绝。

允许：

- 无unresolved effect；
- `proposed_state.status=waiting_external` 且：
  - durable external identity；
  - 正式合同允许跨owner handoff；
  - 无依赖当前owner heartbeat的local writer；
  - workspace provenance安全。

拒绝：

- active/prepared effect无durable identity；
- unknown terminality；
- local live process依赖当前owner；
- effect journal invalid；
- proposed_state与effect disposition冲突。

Effect blocked发生于preflight，不创建formal operation。

Effect Gate 还必须在 final canonical after-images 全部确定后、terminal receipt 发布前针对实际最终 proposed_state.status 重新执行；第二次 observation 必须重算完整 journal proof。不得对 waiting_external 通过 Gate 后再静默改成 reconciling，或反向改写。

v2 handoff 的 effective checkpoint status 只允许 running / waiting_external / reconciling。显式 ready/blocked_human/paused/done 在 wire/durable schema 拒绝；status=null 若从 current state 继承出这些值，则 blocking preflight_rejected，formal operation=0、business write=0。

original handoff 的唯一 committed 映射：

- running：final state.status=running；fresh unresolved_count=0；last_run 与 terminal receipt domain_outcome=released_to_running_handoff；wrapper exit=0、normal_handoff、review_required=false。
- waiting_external：final state.status=waiting_external；fresh unresolved_count=1 且 sole effect contract 显式允许 waiting_external；last_run 与 terminal receipt domain_outcome=released_to_reconciling；wrapper exit=4、reconcile、review_required=true。
- reconciling：final state.status=reconciling；unresolved=0 可通过，unresolved=1 时 sole contract 必须允许 reconciling；last_run 与 terminal receipt domain_outcome=released_to_reconciling；wrapper exit=4、reconcile、review_required=true。

last_run、terminal receipt 与 operation-result historical_result 必须报告一致 domain outcome。released_to_reconciling 表示已提交 handoff 仍保留 reconcile/WIP responsibility，不要求 final status 字面必须为 reconciling，因此 waiting_external 可以保持其 exact final state，但绝不能进入 normal_handoff。

---

# 29. Commands

## Phase B

```text
acf continuation operation find
acf continuation operation status
acf continuation operation list
acf continuation operation diagnose
acf continuation operation abort
acf continuation operation recover
acf continuation operation resolve
acf continuation operation workspace-review draft
acf continuation operation workspace-review apply
acf continuation operation index repair
acf continuation migrate --enable-finalize-transactions
```

## Phase C

```text
acf continuation finalize-handoff
```

---

# 30. Counterexample Acceptance Matrix

| # | 场景 | 必须结果 |
|---:|---|---|
| 1 | R1 preflight blocked，修复后R2 | R1不锁死lease；R2新ID可preflight |
| 2 | prepared合法abort后新request | 旧receipt=aborted；新attempt可建立 |
| 3 | aborted receipt发布后、guard清理前崩溃 | 只清own guard；不得恢复commit |
| 4 | 旧aborted request用不同payload重试 | 先digest conflict，零写 |
| 5 | finalize成功、owner-file已删、响应丢失 | 完整locator direct replay，不要求owner-file |
| 6 | candidate publish、guard未写时崩溃 | canonical零写；终结`abandoned_before_guard`或review |
| 7 | guard=prepared、第一笔canonical前崩溃 | resume；owner-auth可abort |
| 8 | guard=committing但当前all-before | 禁止abort；roll-forward |
| 9 | known-mixed | workspace有效时补齐active plan after |
| 10 | receipt已发布、own guard仍committing | 只修own guard，不重复业务提交 |
| 11 | A committed，B prepared，A旧repair到达 | A不得清B guard |
| 12 | committed/aborted历史目录无guard | 正常历史，不判orphan |
| 13 | package无receipt无guard且all-before | exact not_attempted/0 才 `abandoned_before_guard`；publish_intent/1 原 owner 失效时仅 Protocol §3.2 fresh 外部批准取消，否则 review；不是owner-auth abort |
| 14 | prepared后assert-owner | authenticated但write_authority=false |
| 15 | prepared后heartbeat/renew/checkpoint | 被guard阻断 |
| 16 | index-only变化、working tree相同 | workspace fingerprint检测漂移 |
| 17 | committing后真实WIP漂移 | needs_workspace_review |
| 18 | workspace review原owner不存在 | durable authority+resolution出口可执行 |
| 19 | immutable receipt后新owner修改workspace | 旧历史仍committed；不阻断新owner |
| 20 | A cleanup延迟，B已acquire | A只处理精确旧context，B不受影响 |
| 21 | cleanup callback乱序 | 状态单调，不从completed回退 |
| 22 | Phase A rollback失败 | 只报告当前未知状态，不宣称跨调用guard |
| 23 | 每个legacy writer对v2入口 | 副作用前fail closed或Gate B失败 |
| 24 | staged状态包含禁止复制数据 | prepared前拒绝 |
| 25 | prepared前磁盘不足 | guard不发布、canonical零写 |
| 26 | prepared后空间暂不可用 | package/guard保留，稍后恢复 |
| 27 | status与外部Git并发 | ACF snapshot一致；workspace标unstable |
| 28 | diagnose发现unknown | diagnose零写；resolve才改变状态 |
| 29 | committed但guard清理失败 | JSON明确business committed + requires recovery |
| 30 | committed但owner cleanup warning | exit成功；历史不变；仅warning |
| 31 | aborted GC | cleanup=not_required，不等待revoke |
| 32 | platform拒绝整个finalize前执行 | 不计内部split-window目标；wrapper重试 |
| 33 | Windows每个durability failpoint强杀 | 重启后只有定义内状态 |
| 34 | terminal历史增长 | 常规mutation不全扫历史，p95满足Gate |
| 35 | resolution package正式激活前强杀 | original plan仍active；不执行resolution |
| 36 | resolution激活后每个补救target写入后强杀 | 重启后继续resolution，不回原plan，不误判自身写入 |
| 37 | waiting_external/reconciling final handoff 遇workspace或effect journal drift再resolution | 对 exact final proposed state 重验完整 journal coverage；加入 omitted prepared B、mixed unresolved contracts 或 revision/digest drift 必须阻断；waiting_external 保持 exact final state 但 receipt/wrapper 走 released_to_reconciling/reconcile，不绕过Gate |
| 38 | resolution receipt | 同时解释original request、effective plan和domain_outcome |
| 39 | original write-set存在resolution未列target | `resolution_plan_incomplete`，不得激活 |
| 40 | migration每个持久化步骤后强杀 | 复用同一task_instance；半迁移不返回already_enabled |
| 41 | control v2 activating但receipt缺失 | 普通mutation阻断；resume完成同一migration |
| 42 | receipt存在但index缺失且首次响应丢失 | direct locator查到历史；不得operation_not_found |
| 43 | index completeness unknown的partial search | `operation_lookup_incomplete`，显式repair |
| 44 | 同一request并发到达 | 锁内二次查重；最多一个formal operation；其余resume/replay |
| 45 | wrapper收到released_to_reconciling | 不汇报normal handoff；下一wake进入WIP review |

---

# 31. Phase / Gate Plan

## Phase A

- release source map；
- helper去副作用；
- pure release plan；
- exception rollback executor；
- fault injection；
- 独立测试和发布。

## Gate B0

必须冻结并独立评审：

1. state transition table；
2. original与resolution file publication order；
3. committed/aborted terminal receipt；
4. guard ownership/CAS与active plan pointer；
5. caller request persistence，包含lease_id；
6. direct historical lookup与index completeness；
7. public JSON Schema/exit/wrapper consumption；
8. workspace fingerprint；
9. crash-resilient workspace resolution plan；
10. resolution Effect Gate与全target disposition；
11. cleanup successor isolation；
12. target/data classification；
13. Windows durability level；
14. storage/retention/scan budget；
15. partial migration protocol和activation point；
16. legacy writer matrix；
17. counterexample matrix。

## Phase B

- protocol v2；
- task_instance_id；
- resumable explicit migration；
- transaction package/guard/terminal receipt；
- direct lookup + sharded optional index；
- find/status/diagnose/index repair；
- recover/abort/resolve；
- crash-resilient workspace resolution package；
- downgrade/storage/durability tests。

## Phase C

- finalize-handoff；
- proposed-state effect Gate；
- complete workspace fingerprint/revalidation；
- original与resolution durable roll-forward；
- response-loss direct replay；
- delayed cleanup isolation；
- hard-kill matrix；
- Scheduled Writer dogfood；
- wrapper `domain_outcome`分流。

## Gate C

| 指标 | 目标 |
|---|---|
| ACF内部checkpoint/release拆分窗口制造stale lease | 0 |
| Durable finalize内部不可解释部分提交 | 0 |
| 前置条件满足的可证明状态自动恢复 | 100% |
| Resolution中断后回退错误plan | 0 |
| Response-loss重复release | 0 |
| Receipt index落后导致假not-found | 0 |
| 后继generation使旧receipt失效 | 0 |
| Cleanup影响后继owner | 0 |
| Duplicate formal operation/generation/challenge/effect | 0 |
| Unknown third-state自动覆盖 | 0 |
| `released_to_reconciling`误报normal success | 0 |
| 控制调用数和控制耗时 | 相对baseline下降 |
| 人工介入次数 | 不高于baseline，并只来自真实未知语义 |

外层平台在整个finalize执行前拒绝不属于内部split-window目标0。

## Phase D

Acquire单独ADR、单独授权，解决：

- intent/step input；
- evidence/challenge/generation binding；
- shared challenge；
- capability response-loss交付；
- cross-runner授权；
- request ID跨wake。

## Phase E

DevSpace先接status/finalize，再接acquire；orphan command claim另设Workstream。

---

# 32. Stage-Specific Verification

## Phase A

```powershell
uv run acf check template
uv run acf check --strict
uv run python scripts/minimal_smoke.py
uv run python scripts/upgrade_matrix.py --quick
uv run python -m unittest
uv build
```

加release fault injection。

## Phase B

增加：

- v1→v2 dry-run/apply/replay；
- actual legacy binary matrix；
- package/guard/receipt；
- abort receipt；
- guard CAS；
- workspace review；
- storage/classification；
- Windows process-kill durability；
- bounded scan performance。

## Phase C

增加：

- finalize hard-kill；
- response-loss；
- successor generation replay；
- index/worktree drift；
- delayed cleanup；
- real Scheduled Writer dogfood。

## Release 前

```powershell
uv run python scripts/upgrade_matrix.py --full
```

并执行wheel/sdist、隔离安装、Windows Python 3.10/3.12、CLI surface、package smoke。

---

# 33. Workstream Split

## WS-A：Release Exception-Atomic Hardening

只做Phase A。

## WS-B0：Finalize Transaction Contract

只做ADR/schema/protocol/test合同，不编码Phase B。

## WS-B：Durable Finalize Infrastructure

依赖WS-A和Gate B0。

## WS-C：Finalize-Handoff + Dogfood

依赖WS-B。

## WS-D：Acquire-Or-Recover

依赖Gate C和用户再次授权。

## DevSpace WS-E：Thin Bridge

先status/finalize，后acquire。

## DevSpace WS-F：Subject-First Claim Recovery

独立修复DevSpace command orphan claim。

A/B/C重叠核心continuation文件，应严格串行，不并行Writer。

---

# 34. 为什么上一版仍出现这些问题

1. Revision 5 已经闭合主分层与大部分时序，本轮剩余问题只在**补救流程、迁移流程和历史索引**三个子协议。
2. `needs_workspace_review` 已有正常出口，但上一版没有把 resolution plan 本身做成可激活、可中断恢复的事务，因此补救写入可能被原plan误判。
3. Migration 已有dry-run/apply/replay，却没有定义control v2只写一半时的唯一恢复身份和生效点。
4. Receipt index被定义为缓存，但`find`的not-found语义仍可能把“索引落后”误判成“历史不存在”。
5. 锁外快速查询是合理优化，但上一版缺少新建formal operation前的锁内二次查重。
6. Candidate auto-abandon与owner-auth abort都使用aborted结果，上一版未把证明条件和domain outcome完全分开。
7. JSON对象已经较完整，但仍是示例风格；本版要求Gate B0交付正式schema和完整枚举。
8. 这些是有限的Gate B0合同收口，不需要推翻主架构，也不需要提前实现Acquire或更大runtime。

本文至此停止总体方案版本迭代。后续只在Gate B0 ADR/schema或实施证据中修正局部参数，不再另写新的总体Revision。

---

# 35. 最终用户选项

## 选项 A

```text
APPROVE_PHASE_A
```

只实施release ordinary exception rollback。

## 选项 B（推荐）

```text
APPROVE_PHASE_A_AND_GATE_B0_DESIGN
```

- 实施Phase A；
- 形成Gate B0 ADR/schema/protocol/test合同；
- Phase B代码仍需再次授权。

## 选项 C

```text
APPROVE_FINALIZE_MVP_AFTER_GATE_B0
```

只在Gate B0独立评审通过后使用。

## 选项 D

```text
APPROVE_ALL
```

不推荐。

---

# 36. 最终推荐

```text
RECOMMEND_APPROVE_PHASE_A_AND_GATE_B0_DESIGN
```

理由：

1. Phase A未发现新的设计阻断项；
2. Gate B0剩余问题已经被收敛为明确、有限的合同；
3. 本最终基线已补齐状态表、发布顺序、终态receipt、guard CAS、可恢复resolution、半迁移恢复、direct lookup和公共API合同；
4. Phase B/C仍需Gate B0独立评审后授权；
5. Acquire和DevSpace保持后置；
6. ACF仍保持Operations控制面边界，不成为Scheduler/runtime/database。

---

# 37. 实施前仍需确认

1. 是否授权Phase A；
2. 是否同时授权Gate B0设计；
3. 是否接受terminal receipt统一表达committed/aborted；
4. 是否接受client request由caller跨wake持久保存，并包含lease_id；
5. 是否接受prepared后普通写权限冻结；
6. 是否接受committing后默认roll-forward；
7. 是否接受resolution plan通过guard CAS激活后取代original plan，且自身也必须可中断恢复；
8. 是否接受`released_to_reconciling`由wrapper单独分流，不视为normal handoff；
9. 是否接受migration使用`activating → enabled`小型恢复协议；
10. 是否接受index不完整时返回`operation_lookup_incomplete`而不是not found；
11. 是否接受旧binary无法证明fail-closed时不得迁移v2；
12. 是否接受首版Windows保证以实测Level为准；
13. 是否同意Acquire继续单独授权。

---

# 38. 依据与未确认事项

本文依据：

- ACF `v0.0.3.102` 只读源码复核；
- 当前 release、transaction、owner-context、workspace 和 coordination 边界；
- Revision 4；
- 最终复审提出的resolution恢复、半迁移、历史索引、aborted、guard、workspace-review、API、legacy、Windows、fingerprint和性能问题；
- 真实 Scheduled Writer 的 before-execution refusal 和 stale lease 放大案例。

仍需 Phase A/B source map 和测试确认：

- release完整真实write-set；
-现有workspace review/takeover是否可直接复用；
-所有legacy writer入口的真实副作用顺序；
-Windows NTFS/stdlib持久化等级；
-index/untracked/stat-only fingerprint完整性；
-默认retention和磁盘预算；
-性能Gate阈值。

本文没有修改：

- ACF仓库；
- Workstream；
- Git；
-版本；
-发布；
-全局安装；
- DevSpace。
