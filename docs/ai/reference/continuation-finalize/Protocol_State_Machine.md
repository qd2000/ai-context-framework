# Continuation Finalize v2 Protocol / State Machine

本文件是 Gate B0 跨 record 行为的唯一事实源。Schema 只定义结构；ADR 只定义政策。

## 1. Transaction States

非终态：candidate_published、prepared、committing、needs_recovery、needs_workspace_review、resolution_candidate、resolution_prepared、resolution_committing、needs_review。终态：committed、aborted。preflight_rejected 不是 formal operation state。

普通 mutation 在 guard 存在时冻结。prepared 仅在 commit 尚未开始、guard 的 commit_started=false 且满足 abort 证明时可 owner-auth abort。commit_started=true 是 durable、单调、不可回退事实；一旦发布，后续即使状态进入 needs_recovery / needs_workspace_review / needs_review，也不得恢复 ordinary-abort eligibility。committing 之后只能 roll-forward、进入 review/resolution，或由一个已授权且语义为 restore_original_before 的 resolution 以 resolution terminal-abort 收口。

### 1.1 Frozen transition table

未列出的边一律非法并零写。aborted* 仅在 durable evidence 证明尚未发生不可逆 business write，或显式 resolution plan 的终态就是恢复 before-image 时允许。

| from | allowed next |
|---|---|
| candidate_published | prepared、aborted*、needs_review |
| prepared | committing、aborted*、needs_recovery、needs_workspace_review、resolution_candidate、needs_review |
| committing | committed、needs_recovery、needs_workspace_review、resolution_candidate、needs_review |
| needs_recovery | committing、aborted*、needs_workspace_review、resolution_candidate、needs_review |
| needs_workspace_review | resolution_candidate、needs_review |
| resolution_candidate | resolution_prepared、needs_review |
| resolution_prepared | resolution_committing、needs_review |
| resolution_committing | committed、aborted**、needs_review |
| needs_review | resolution_candidate、aborted* |
| committed | 无；terminal |
| aborted | 无；terminal |

* ordinary aborted 只在 durable guard 明确 commit_started=false 时允许；任何从 commit_started=true 状态派生的 needs_recovery/needs_review 均禁止使用该边。

** resolution_committing→aborted 只表示已验证的 restore_original_before resolution 终态，必须 all-before、effective_plan_kind=resolution、resolution authority/plan digest 精确匹配；它不是普通 owner abort。

任何 recovery 都必须保持同一个 formal operation_id 与 transaction_epoch；不得通过新 operation 逃避旧 guard。candidate_published 在 guard 之前崩溃且 all-before 可证明时，以 aborted + domain_outcome=abandoned_before_guard 终结。

## 2. Guard CAS

每次 guard mutation MUST 在 task state lock 内比较：

operation_id、transaction_epoch、guard_revision、state、active_plan_kind、active_plan_digest、resolution_id。

匹配失败返回 transaction_guard_changed 且零写。成功更新 revision MUST 恰好 +1。历史 receipt/replay、stale worker、旧 resolution、延迟 cleanup MUST NOT 清理或修改 successor guard。

guard record 只允许 common.guard_state 中的非终态；candidate_published 发生在 guard 建立之前，committed/aborted 只存在于 terminal receipt，绝不写入 guard.state。每次 guard publish/revision 都必须计算并 reopen 验证 guard_digest。commit_started 是跨 revision 单调位：一旦 true，任何后续 needs_recovery / needs_workspace_review / needs_review / resolution_* guard 都必须保持 true，直到 own guard 被清除。

## 3. Original Publication Order

1. 锁外 exact direct lookup，仅优化。
2. 取得 state lock；再次 direct lookup + digest compare。
3. owner/auth/lease/generation/HEAD、Effect、workspace、classification、storage、legacy gate 全部 preflight。
4. 写完整 candidate package，达到声明 durability，并计算/reopen 验证 package_digest。package.targets MUST 与 original plan 的完整 business write-set 按 logical_target 一一对应且无重复；只有 classification=canonical_state 且 path_safety=allowlisted 的 business target 可进入 guard publish。owner_context、external_effect、unsupported 或任何遗漏 target 都 fail closed。package 同时持久化 cleanup_intent_source：旧 owner/runner identity、handoff obligation、replayable payload locator/digest 与 cleanup_intent_digest；该 digest 明确不包含 terminal receipt digest。
5. 原子 publish candidate。
6. publish guard=prepared, active plan=original；普通 mutation freeze。
7. 重验 canonical all-before + workspace fingerprint。
8. 单次 CAS guard=committing，同时持久化 commit_started=true 与 commit_started_at；这是 ordinary-abort eligibility 永久关闭点。该事实必须由后续所有 recovery guard revision 继承。
9. 写 original after/delete。
10. 锁内验证 all-after + workspace/effect，并重新验证 package 中 cleanup_intent_source 可解析、payload locator 可 replay、cleanup_intent_digest 与源字段一致。
11. create-if-absent publish terminal receipt=committed，receipt 绑定 finalize_scope_id 与预先计算的 cleanup_intent_digest；这是历史 commit linearization point。
12. 在仍持 own guard 时，使用 package.cleanup_intent_source + terminal receipt digest create-if-absent publish cleanup/handoff record。cleanup_intent_digest 不包含 terminal_receipt_digest，因此无 digest cycle；若 receipt 已 durable 而 cleanup record 尚不存在，recovery 必须从 immutable package seed 重建同一 intent，零 business write，再清 own guard。
13. CAS clear own guard；后继 owner 可进入。
14. unlock。
15. post-terminal responsibilities：只按已持久 cleanup/handoff intent 推进 exact cleanup、receipt-index publish/repair、必要的 reconciling handoff/ack。
16. 输出 JSON；响应丢失用 locator direct replay。

Candidate publish 后、guard 前崩溃且 canonical all-before 可终结为 abandoned_before_guard；若不是 all-before 则 needs_review，禁止 commit。

## 4. Resolution Publication / Activation

1. 只读生成 draft。
2. state lock 内验证 durable resolution authority、guard、workspace/effect snapshot；authority 必须绑定将要发布的 exact resolution_plan_digest + resolution_manifest_digest。
3. 构造覆盖 original write-set 每个 logical target 且 logical_target 唯一的 resolution plan/package；cross-record validator 必须证明 target set 与 original 完全相等、ordinal 唯一、每个 target 的 original before/after state+digest+blob locator 与 original plan 相同，并且 disposition 与 resolution mode 相容。任一遗漏、重复或 mismatch 返回 resolution_plan_incomplete，零写、不得激活。
4. durable publish resolution candidate；此时 original 仍 active。
5. state lock 内重新验证 package、Effect Gate、workspace fingerprint。
6. 唯一激活点：消费 authority 的 approved guard_revision，CAS guard 到 active_plan_kind=resolution，绑定 resolution_id、active_plan_digest，并进入 resolution_prepared。CAS 成功后 authority 视为 consumed_for_activation；后续同 resolution recovery 验证 authority_digest + resolution_id + plan/manifest digest + task/operation/epoch，而不再要求 authority 的旧 guard_revision 等于当前 revision。
7. 激活后只可执行 resolution plan；all-before 不成立则 needs_review，禁止退回 original。
8. CAS resolution_committing。
9. 写 resolution after。
10. 验证 all-after/effect/workspace，发布 terminal receipt，并按 original 流程清 own guard。

Resolution authority 必须验证 issuer/trust-policy、scope、authority epoch、operation/lease/generation/transaction epoch/guard revision、request/plan/fingerprint/effect bindings。撤销或任一 binding 漂移在第一笔 resolution business write 前零写拒绝。

authority_digest 只证明 canonical record identity，不证明 authenticity。验证还必须读取 authorization_evidence_locator 与 revocation_snapshot_locator，验证它们的 digest、trust_root_id、trust_policy_id、issuer、verification_key_id、policy_digest、valid_from/expires_at、authority_epoch/revocation_epoch；signed_authority_record 还必须验证 signature_b64 对 canonical authority bytes 的签名。当前时间超出 validity、evidence/revocation snapshot 不可读取、key/trust root 未知、evidence digest mismatch、revoked、credential epoch 漂移、plan drift 均返回 authority_evidence_invalid 或 authorization_required，第一笔 resolution business write 前零写拒绝。positive path 也必须由 Test Contract 证明，不能只有 rejection cases。

## 5. Unified Effect Gate

Gate 只评估 proposed_state：

- unresolved effect=0：允许。
- 有 durable external effect：只有 effect contract 的 allowed_proposed_states 显式包含目标 waiting_external 或 reconciling，且 external identity/责任归属完整、无依赖旧 owner heartbeat 的 local writer、无 unknown terminality，才允许。
- 其他情况：blocked_by_effect 或 needs_review，禁止借 resolution 绕过。

Effect Gate 的输入必须是可验证的 effect-contract.schema.json + effect-snapshot.schema.json。snapshot.effect_contract_digest 必须指向本次验证的 contract；contract.allowed_proposed_states 是唯一可授权 waiting_external/reconciling 的集合。external identity、responsibility、local_writer_live、terminality 任一 unknown 或与 contract 要求不符即 blocked_by_effect/needs_review，禁止仅凭一个 opaque digest 判定 Gate 通过。

released_to_reconciling 是 committed domain outcome，但 wrapper MUST NOT 将其当作 normal handoff；下一 wake 必须进入 WIP/reconcile responsibility。

## 6. Request / Operation / Lookup

Caller 在首次 dispatch 前 MUST 原子持久 exact canonical request bytes/digest、client_request_id、task instance、lease、generation、expected HEAD、mode、target_disposition、checkpoint_payload_digest、finalize_scope_id、deterministic operation_id 和 locator。canonical_request_bytes_b64 解码后的 bytes 是 request_digest 的唯一 hash 输入；typed fields 必须与 bytes 解码语义一致。payload 或 disposition 任一变化都改变 request digest；相同 ID+digest 为 resume/replay，ID 相同 digest 不同为 idempotency_conflict。

finalize_scope_id 与 operation_id 必须严格使用 Schema Catalog 的 typed canonical projections和 golden vectors，禁止字符串拼接。caller durable record MUST 同时保存 task_id、request_file_locator 与 deterministic operation_id。这里的 operation_id 是 locator identity；它可以在 formal operation 尚未创建时预先计算，因此不能单独证明服务端已发布 candidate/package。

Formal operation 仅在 blocking preflight 全通过后建立。完整 locator 可直接推导 operation path，不依赖 receipt index。

历史查询顺序：direct receipt → exact candidate/guard → optional index。index 的 complete 不是静态布尔真值：查询必须先获取 authority snapshot revision/epoch，只有 shard 的 coverage_through_authority_revision >= query snapshot revision、authority_epoch 相同、coverage snapshot digest 可验证、且覆盖集合包含 receipts + nonterminal candidate/guard namespace 时，complete 才能证明该 bounded range 内 absence。任一 watermark 落后、epoch 漂移、repair 并发中或 coverage 不完整都按 partial 处理并返回 operation_lookup_incomplete，不得 not-found。

receipt/candidate/guard 的 authoritative publish 必须先推进 authority revision，再使旧 index watermark 自动落后；index repair 在独立 index lock 下基于固定 authority snapshot rebuild，发布前重新确认 authority revision 未变化，否则丢弃 rebuild 结果并重试。status/find/diagnose 零 mutation；repair 只能显式执行。

## 7. Terminal Receipt and Post-Terminal Recovery

Receipt MUST create-if-absent。已有相同 receipt digest = replay；不同 digest = fail closed。

Receipt durable 后禁止重做业务 canonical write-set。own guard 清除前必须已经持久化 cleanup/handoff intent。以下责任可单独恢复：

- clear same-operation stale guard；
- receipt-index publish/repair；
- exact old owner-context cleanup；
- durable reconciling handoff/ack。

恢复动作必须绑定原 task_instance/operation/epoch/lease/generation/receipt/cleanup_intent identity；cleanup revision 只增不减，状态机 not_started→pending→completed|warning，handoff not_started→pending→acknowledged|warning。exact old context/runner identity 和 handoff obligation/payload digest 已在 intent 中持久化；任何 mismatch 零写。后继 generation/owner 不使旧 receipt 失效，也不得被旧 cleanup 干扰。

GC 在 cleanup 未 terminal、handoff pending、index publish 未完成或其恢复仍依赖 heavy blob 时不得删除相关 blob；heavy blob 被 GC 前必须已有足以完成剩余责任的 immutable summary/digest/locator。

## 8. Locks / Liveness / Resource Budgets

- task state lock 等待上限 5000 ms，monotonic deadline；timeout=state_busy，零写/零新 operation；不推断历史不存在。
- state/index/cleanup durable locks 禁止嵌套；局部任务不能持低层 lock 反向获取 state lock。
- active candidate scan 上限 64；第 65 个返回 candidate_scan_limit_exceeded，禁止退化为全历史扫描。
- terminal heavy blob retention 604800 s；caller request retention 2592000 s。
- storage reserve = before+after+metadata+receipt+max(64 MiB, 20% staging estimate)；同 task 并发 preflight MUST 经过 reservation accounting。
- nonterminal package 不因空间压力 GC。空间不足前置于 guard 时零 canonical write；guard 后空间不足保持 package/guard 并只允许 recovery。

公平性不依赖 OS file-lock 的未证明 FIFO。Guard 一旦存在，普通 mutation 立即被 transaction freeze 拒绝，只有 status/recovery/review lane 可推进；这构成 recovery 不被普通业务写饥饿的协议保证。

storage reservation 的 linearization point 是 state lock 内 durable reservation ledger CAS。reservation 使用 reservation_id/revision/state=held|operation_owned|reclaimable|released。candidate publish 时同锁转 operation_owned。进程死亡后不得依赖 finally：后续 recovery 只有在 state lock 内证明无 matching candidate/guard、旧 lease/generation 已失去写权限且 reservation identity 未被新 operation 接管时，才可 CAS held→reclaimable→released。resolution 新增 blob/metadata/headroom 另计 resolution_extra_bytes；预算不足则在 resolution candidate publish 前零 resolution business write。

recovery progress 不依赖 OS lock FIFO：只要 task 存在 guard 或 unresolved transaction，普通 finalize/configure mutation 在取得 state lock 后必须立即返回 transaction_restricted，不得继续争抢下一轮 state-lock work；recover/review/resolve lane 是唯一允许推进该 transaction 的 writer lane。单次 lock wait 仍以 5000ms bounded deadline 返回 state_busy。

## 9. Migration v1→v2

States：none（无 intent，不是持久 state）→needs_recovery（正常未完成 staging）→prepared→activating→enabled；needs_review 是证据冲突/不可证明的阻断状态。needs_recovery 既可表示正常早期前缀，也可表示异常后可恢复的同 identity staging，不新增 preparing。

M0：state lock 内 fresh gate：无 active lease/transaction/unresolved effect，workspace/storage/legacy gate 通过。

M1：v1 尚有效时按固定前缀 durable 发布：intent_published → task_identity_published → protocol_dirs_published → control_staged → receipt_staged → prepared。五个早期前缀正常 state 均为 needs_recovery；只有 staging artifact 全部验证后 state=prepared/staging_prefix=prepared。每个前缀复用同一 task_instance_id/migration_id，并记录 source_control_digest、source_control_schema_version、source_config_projection_digest 和 legacy_writer_matrix_digest。needs_review 可保留任一最后已验证前缀，但不得自动推进。

| staging_prefix | 正常 migration.state | staged_control_digest | staged_receipt_digest | receipt_digest / authority |
|---|---|---|---|---|
| intent_published | needs_recovery | null | null | null；v1 |
| task_identity_published | needs_recovery | null | null | null；v1 |
| protocol_dirs_published | needs_recovery | null | null | null；v1 |
| control_staged | needs_recovery | verified digest | null | null；v1 |
| receipt_staged | needs_recovery | verified digest | verified digest | null；v1 |
| prepared | prepared | verified digest | verified digest | null；v1 |

前缀只代表 durable marker 之前已完成并重读验证的 artifact。无 marker 的临时文件不提升前缀。任一 early prefix 配 prepared/activating/enabled 均非法；early prefix 配 needs_review 只作阻断记录。恢复必须 fresh 比较当前 v1 source/config 与 intent，验证每个前缀所需 artifact 的 typed identity/digest；不能仅凭 state=needs_recovery 盲目执行。所有前缀更新同 state lock 下 CAS intent 的 migration_id/task_instance_id/state/staging_prefix/revision/record_digest，成功 revision 精确 +1，重算 record_digest；不重建身份。

M2：同一个 state lock 临界区内重新读取当前 v1 source control/config projection，必须与 M1 记录完全一致；若 v1 configure 在 prepared 后合法改变配置，进入 needs_review，不得用旧 staged control 覆盖。随后再次检查 no-active-lease/no-unresolved-transaction、legacy writer matrix 与已启动 subprocess barrier，并原子 replace control-v2 state=activating、migration_receipt_digest=null、revision=1（record_digest 已验证）。这是唯一 v2 activation/downgrade fence。随后同锁 CAS intent prepared→activating、revision+1；在二者之间 kill 的 control activating + intent prepared 是同 identity M3 的可恢复发布前缀，不得重新执行 legacy mapping。

M3：使用下述同一 state lock 内 fresh compare/CAS，验证 protocol/staged artifact，create-if-absent 发布 immutable migration receipt，先绑定 intent.receipt_digest，再 CAS control enabled，最后 CAS intent enabled。每个 record update revision 精确 +1 并重算 record_digest。receipt 后/intent binding 后/control enabled 后的每个 kill 前缀均按 §9.3 恢复；不允许用锁外旧 snapshot 无条件写 enabled。

already_enabled 仅在 control enabled + matching task instance + complete protocol + matching receipt + no recovery marker 全部满足时返回。任何半迁移复用同一 identity；未知第三态进入 review。

Legacy matrix MUST 覆盖 claim/recover/checkpoint/release/heartbeat/renew/progress/effect prepare/update/workspace/coordination/pause/resume/directive/owner migration，以及 configure、status 中具有 refresh 副作用的路径、execution run。任一入口不能证明在 v2 上副作用前 fail closed，则 Gate B0/迁移失败。

### 9.1 Migration recovery truth table

| durable observation | required interpretation / action |
|---|---|
| v1 control；无 migration intent | none；允许从 M0 开始 |
| v1 control；仅 intent/task identity/protocol dir/control staged/receipt staged 任一前缀 | 正常 state=needs_recovery；按 M1 矩阵验证最后前缀，从同 migration_id/task_instance_id 继续；needs_review 不自动推进 |
| v1 control；prepared intent；staged control/receipt 完整 | prepared；复用同一 migration_id/task_instance_id，重做 M2 fresh gate |
| v1 control；prepared intent；staged artifact 缺失/坏 digest | needs_recovery；只允许修复同 identity staging，不生成新 task_instance_id |
| control-v2 activating；migration receipt absent | intent prepared/activating 且同 identity；v2 writer 仍 fail closed，只允许 §9.3 同锁 M3 或进入 review |
| control-v2 activating；matching immutable receipt present | activating-completable；按 §9.3 fresh compare/CAS，只读重用 receipt，不重跑 legacy migration |
| control-v2 enabled；matching receipt + task_instance + protocol complete | intent activating 为最后 completion prefix，只允许补完 intent enabled；两者 enabled 且 digest 一致才 already_enabled |
| control-v2 enabled；receipt/task_instance/protocol 任一不匹配 | needs_review；禁止 downgrade 或静默重建 |
| v1/v2 artifact 同时存在且无法证明唯一 authority | needs_review；零 mutation |

prepared 或任一 staging 前缀恢复时，只要当前 v1 source_control_digest 或 source_config_projection_digest 与记录不一致，就进入 needs_review；禁止静默重算 staged v2。v1→v2 映射必须是版本化纯函数并以 mapping digest 纳入 migration receipt。

### 9.2 Legacy entrypoint fence

所有 mutation 入口在解析 control 后、任何 refresh/heartbeat/progress/effect/workspace 写入之前执行 schema/version gate。status 只有在完全只读路径才允许跨 v2；若 legacy status 会 refresh，则按 mutation 入口处理。

| entrypoint family | v2-unaware binary behavior |
|---|---|
| claim / recover / checkpoint / release | unknown control schema → fail closed before write |
| heartbeat / renew / progress | unknown control schema → fail closed before write |
| effect prepare / update | unknown control schema → fail closed before write |
| workspace / coordination / directive / pause / resume | unknown control schema → fail closed before write |
| configure | unknown control schema → fail closed before rewrite |
| status / doctor-like path | only proven read-only variant may proceed；任何 refresh variant fail closed |
| execution run / spawned subprocess | M2 前必须证明未存活；跨越 activation 且无法隔离则 activation 失败 |
| owner migration | unknown control schema → fail closed；不得把 v2 改写回 v1 |

Gate B0 compatibility boundary 固定为：发布前仍受支持的全部 v1 writer 版本 + 当前开发 candidate。每个版本都必须逐 entrypoint 运行 actual binary matrix；仅源码阅读不能声明 legacy fence PASS。control schema/version 检查必须发生在同一 state-lock mutation 临界区、任何 refresh/heartbeat/progress/effect/workspace 写之前。

### 9.3 M3 fresh compare/CAS、receipt replay 与无环发布

M3 expected snapshot 必须包含下表字段；record_digest 必须由实际 record 的 Catalog projection 重算，不能相信所存字符串。caller 锁外 snapshot 只作 expected，取得 state lock 后重新读取 control、intent、exact receipt path、staged artifacts、protocol evidence；任一 expected mismatch 在任何 receipt publish/enable 写前零写拒绝（按既有 public-result 的 identity_conflict/transaction_guard_changed 等明确类别报告），保留现有 needs_review，禁止刷新旧 expected 后静默强制 enabled。

| expected record | 精确比较字段 |
|---|---|
| control | schema_version, protocol_version, migration_id, task_instance_id, migration_state, migration_receipt_digest, revision, record_digest |
| intent (migration) | schema_version, migration_id, task_instance_id, state, staging_prefix, receipt_digest, revision, record_digest |
| receipt | absent sentinel；或 schema_version, migration_id, task_instance_id, receipt_digest + verified canonical semantic payload |

record_digest 同时覆盖 source/config/mapping/staging/legacy bindings 等其余 record 字段；每次 durable update 必须 revision+1，禁止 ABA。control 或 intent 已被另一 worker 置 needs_review 时，不论 receipt 是否 present，stale M3 都不得 enabled。进入 completion 前必须确认两者 identity 一致、intent.staging_prefix=prepared、所有 typed artifact/digest 和原 source/config/mapping/legacy evidence 一致；v2 已 activation 时按 durable source snapshot 验证，绝不把 v2 control 当新的 v1 source 重跑 mapping。

Receipt 由 migration-staged-receipt.schema.json 的 verified payload 派生，按 Catalog 精确投影/domain 计算最终 receipt_digest；staged_receipt_digest 与最终 receipt_digest 是不同对象。final receipt create-if-absent：不存在则 create-new + durable verify；已存在且同 migration_id/task_instance_id、同重算 digest、同 canonical semantic payload则只读 replay/reuse 原 record（含原 published_at），不得 replace、重算新 timestamp 或重跑 legacy migration。相同 ID 但异 digest/语义 payload、坏自报 digest或异 identity均 fail closed，零 enable 写，保留原 receipt/evidence。只检查 ID 或未重算的 digest 不足以 replay。

| fresh control / intent / receipt | 同锁唯一动作 |
|---|---|
| activating / prepared / absent | CAS intent activating，验证并 create-if-absent receipt；继续以下 completion 顺序 |
| activating / activating / absent | 验证并 create-if-absent receipt；不重跑 legacy mapping |
| activating / prepared或activating / matching present | 只读复用 receipt；prepared 先 CAS activating；绑定 intent.receipt_digest=D，CAS control enabled + migration_receipt_digest=D，CAS intent enabled |
| enabled / activating / matching present | 验证 control.migration_receipt_digest=intent.receipt_digest=D；只补 intent enabled |
| enabled / enabled / matching present | digest/identity/protocol 全匹配且无 marker 时 already_enabled，零写 |
| 任一 needs_review / 任意 / 任意，或任一 expected mismatch | 零 completion 写；禁止 stale enabled |
| activating或enabled / 任意 / 同 ID 异 digest或payload | fail closed；零 enable 写，保留 immutable receipt |

intent.receipt_digest=D 的绑定在 control enabled 前 durable；其后 control-v2.migration_receipt_digest、migration.receipt_digest、actual final receipt.receipt_digest 必须完全一致。发布中 control activating 的 digest 可仍为 null，intent 已绑定 D 的前缀可恢复；不因此宣称 enabled。所有更新仍在同 state lock 中按每一步 fresh record digest/revision CAS；重读失败或未知第三态不得推进。已完成本次 own update 后 expected 只能更新为已 durable 重读验证的 own record，不能吞掉外部变化。

依赖顺序固定为 staged control projection → staged receipt → final receipt → intent receipt binding → control enabled → intent enabled。staged control projection 明确排除 migration_receipt_digest；staged receipt 不含自己的 digest/final receipt digest；final receipt projection 不含自己的 digest/可变 control 或 intent record_digest，因此没有反向环。具体字段与 golden bytes/hash 见 Schema Catalog 和 validation/migration_contract_regression.py。

## 10. Workspace Fingerprint

Prepared fingerprint 包含 HEAD、canonical index stage stream、staged/unstaged、tracked dirty content、untracked path/content、rename/copy pair、symlink target、stat-only paths、submodule identity/status（如适用）、snapshot version。terminal receipt 发布前每次 roll-forward 必须重采样；漂移按当前 state 进入 eligible abort 或 workspace review。

完整 record shape 由 workspace-fingerprint.schema.json 冻结。采样必须在单一稳定窗口生成各 component digest；任一 component 在采样首尾发生变化，整个 sample 标记 changed_during_sample 并重试或进入 review。logical path 统一使用 repository-relative UTF-8 NFC-free 原始 code-point sequence；Windows case-fold alias 作为冲突而不是自动归一化。

### 10.1 Target / path / capability boundary

business target 只能来自 Schema Catalog 的 frozen logical-target allowlist。打开文件前必须拒绝 absolute/UNC/device/drive-relative、空 segment、dot/dot-dot、ADS、Windows reserved device name、尾随点/空格 alias、case-fold duplicate，以及 symlink/junction/reparse 解析后越出 task-local runtime root。需要 atomic replace 的 target 还必须保持 same-volume。

raw credential/token/owner-context secret 不得进入 request/package/plan/guard/receipt/index/cleanup/workspace/result/log。只允许 verifier digest 与非秘密 identity。Windows capability store 在 credential read、v2 activation 和 credential epoch rotation 后都必须验证 protection contract；无法证明保护时返回 capability_store_unprotected，零 business write。

## 11. Windows Durability

实现必须报告实际 durability level。Gate B0 只授权 E/P/R/L 枚举：Phase B/C 至少 P；R 需目标 filesystem reboot harness 证据；L unsupported。每个 durable publish 必须明确 file flush、atomic replace、marker order 和 Windows parent-directory durability 限制。无法支持目标 level 时 fail closed 或显式降级，禁止过度承诺。

P 级 publish primitive 冻结为：写同 volume 临时文件 → flush 文件内容/metadata → 原子 replace 目标 → 重新打开并验证 digest/length/schema → 最后发布引用该对象的 marker/guard/receipt。跨 volume rename、无法证明 atomic replace、目标位于 unsupported network/reparse filesystem 时不得声明 P。

各 durable action 的 primitive 固定如下：

| action | P-level primitive / recovery observation |
|---|---|
| candidate/resolution directory publish | 每个 blob 先 temp+flush+replace；最后单独 publish immutable manifest marker；无 marker 的前缀只可 recovery/review，不可执行 |
| guard create/update | temp+flush+atomic replace；reopen 验证 revision/digest 后才允许下一业务步骤 |
| immutable terminal receipt | create-new/create-if-absent；已存在先读验 digest，同 digest replay，不同 digest fail closed；禁止 replace 已存在 receipt |
| cleanup/handoff intent | receipt 后、guard clear 前 create-if-absent；reopen 验 digest |
| canonical delete | 先 durable tombstone/plan marker，再执行 delete；recovery 以 marker + before/after observation 判定，不能仅凭 file absence |
| guard clear | 先确保 receipt + cleanup intent durable；删除 own guard 后重新确认不存在或 successor identity 已不同，绝不删除 mismatch guard |
| index publish | 独立 temp+flush+replace，并绑定 authority watermark；不是 receipt authority |

Windows 无通用可依赖的 parent-directory fsync 语义，因此 P 声明只承诺进程 kill/restart 级别；每个 primitive 必须记录 parent-directory durability limitation。R 必须由目标 filesystem 的 reboot harness 额外证明；L 固定 unsupported，除非未来 versioned contract 明确改变。

## 12. Public Result / Exit Contract

公共字段/枚举见 operation-result schema；兼容性类别见 ADR-0008 §10。下表是具体 error_code → exit/routing 的唯一权威表，schema 是机器表达，不另设分组结果表。旧 CLI 的 1=check、2=input、3=safety、70=unexpected 保持原样；4/5 仅用于明确识别的新 v2 transaction recovery/durability。unexpected exception 使用 internal_error/70，不归入 transaction_corrupt/5。

| error_code | exit | routing | 语义 / 后续条件 |
|---|---:|---|---|
| check_failed | 1 | fail_closed | 检查失败；修正检查缺陷后重新检查 |
| input_invalid | 2 | fail_closed | 输入非法；修正输入，不盲目重发 |
| request_invalid | 2 | fail_closed | canonical bytes / typed request 不一致；修正 caller record |
| operation_not_found | 2 | no_action / fail_closed | exact authoritative absence；如当前另有 restricted observation 则 fail_closed，不授予 dispatch |
| identity_conflict | 2 | refresh_authority / fail_closed | 无 restricted observation 才提示刷新；否则保留证据并 fail_closed |
| idempotency_conflict | 2 | fail_closed | 同 ID 不同 digest；保留原 request，禁止变更 payload 后同 ID 重发 |
| resolution_plan_incomplete | 2 | fail_closed | 修正完整 dispositions 后重新获得 exact plan authority |
| preflight_rejected | 3 | no_action / fail_closed | 安全门禁拒绝；restricted observation 时 fail_closed，保留 blocker/operation |
| state_busy | 3 | retry_same_request / fail_closed | 无 restricted observation 时 bounded same-ID+digest retry；否则 fail_closed，禁止盲目 retry |
| authorization_required | 3 | refresh_authority / fail_closed | restricted observation 时 fail_closed；处理 review 后正式刷新 authority，不能绕过恢复门禁 |
| transaction_guard_changed | 3 | refresh_authority / fail_closed | stale CAS 零业务写；restricted observation 时 fail_closed，保留 exact guard/successor 证据 |
| authority_evidence_invalid | 3 | fail_closed | evidence/trust/revocation 验证失败；禁止自行伪造 authority |
| capability_store_unprotected | 3 | fail_closed | capability 保护不满足；安全拒绝，不属于内部事务失败 |
| storage_capacity_unknown | 3 | fail_closed | 容量不能证明；安全拒绝，禁止盲目 reserve |
| operation_lookup_incomplete | 4 | review | unknown/partial 不证明不存在；显式 diagnose/repair 后重查 |
| candidate_scan_limit_exceeded | 4 | review | bounded scan 不完整；禁止扩大为全历史扫描或新建 attempt |
| blocked_by_effect | 4 | review | 处理 effect responsibility；不绕过 Effect Gate |
| blocked_by_workspace | 4 | review | 处理 workspace evidence / approved resolution |
| transaction_restricted | 4 | recover / review | existing transaction freeze；只推进绑定该 operation 的 lane |
| durability_unsupported | 5 | fail_closed | 明确识别的 v2 publish primitive / level 不支持 |
| package_invalid | 5 | fail_closed | 已识别的 v2 durable package 损坏；保留 package/guard/evidence |
| transaction_corrupt | 5 | fail_closed | 已识别的 v2 transaction invariant 失败；保留现场 |
| internal_error | 70 | fail_closed | unexpected runtime exception；不推断零写或 terminal，不映射 5 |

### 12.1 Invocation、存在性与历史结果

- formal_operation_created 只指本轮是否新建服务端 formal candidate：true=已证明本轮新建，false=已证明本轮未新建，null=本轮发布效果无法证明。started 必须 true；queried/replayed/resumed/preflight_rejected/conflict 必须 false，producer 只有证明本轮未新建才可选择它们，不能因 response-loss/unexpected 就猜 false。本轮零新建不能证明 operation 历史不存在。
- indeterminate 仅用于 internal_error/70，必须 formal_operation_created=null、routing=fail_closed、operation_existence=unknown 或已独立证明的 present。null 也反向要求 indeterminate。不得把 indeterminate 当 retry/normal handoff/写权限；保留能证明的 immutable historical_result 和当前 guard/review evidence，不伪造未证明的历史结果。internal_error 若已证明本轮 publish 或已证明零新建，仍可分别使用 started/true 或既有非新建 disposition/false；不能仅凭 existence=unknown 推断调用发布效果。
- operation_existence=present 表示 authoritative candidate/guard/receipt 已存在，必须保留 operation_id/state/active plan；absent 仅在完整 authoritative exact lookup 证明不存在时使用；unknown 表示没有查明（包括 busy、partial/unknown lookup）。absent/unknown 的 operation_state=none、active plan/resolution 字段为空；operation_id 可保留 deterministic locator，不因此成为 existence 证据。
- operation_not_found 要求 queried + absent；operation_lookup_incomplete 要求 queried + unknown。idempotency_conflict 不因本轮零新建而清空已有 operation，若已定位原 operation 则 present。
- ok 只报告本轮调用完成情况：exit=0 时 true，其他 exit 时 false。historical_result.business_committed 只报告已有 immutable receipt 证明的业务提交；无 terminal receipt 时 false 表示未证明 committed，不能证明未发生部分写。queried/replayed 可 exit=0、ok=true，且历史 committed/aborted 分别为 true/false，绝不重做历史业务。

### 12.2 Wrapper precedence 与权限

Wrapper MUST 先解析合法 JSON（包括非零退出），核对 schema_version、实际 process exit 与 JSON exit_code；无 JSON、未知版本/枚举或二者不一致均 fail_closed。旧 JSON 不强套新 schema；future error_code 必须显式 versioned contract change。

1. error_code 非空使用唯一表；exit=1/2/3/5/70 必须有对应 error_code。null 只允许 exit=0 或 4；exit=4 必须 review_required 或 requires_recovery，并路由 recover/review/reconcile。error_code=internal_error 不得被 wrapper 当可恢复的已识别 transaction error。表内 exit != 4 的双 routing 行不是可任选：前者仅无 restricted observation 时使用，后者仅 restricted observation 时使用；exit=4 的 transaction_restricted 仍可按恢复证据选择 recover 或 review。
2. restricted observation 定义为 requires_recovery、review_required、workspace_observation.review_required，或 operation.operation_state / transaction.guard_state 任一为 needs_recovery/needs_workspace_review/needs_review/resolution_candidate/resolution_prepared/resolution_committing。必须保留真实 operation/guard/flags，不得为了 routing 清掉。若 error_code 非空且 exit≠4，保持原错误/exit、routing=fail_closed，next_actions 必须包含 review_existing_transaction_before_retry_or_refresh；此提示要求先处理证据/恢复责任，再正式刷新 authority/identity/guard 或重做 fresh gates，不授予当前写权限。授权缺失、stale guard、identity conflict、busy、preflight 与其他非 4 错误全部遵循此优先级。
3. restricted observation 一律 write_authority_granted=false；无具体非 4 错误时使用 recover/review/reconcile（exit=0 的成功只读观察也适用），禁止 normal_handoff/retry_same_request。无具体错误的 released_to_reconciling 固定 exit=4/routing=reconcile，并设置 review_required=true；有具体错误按上述条件优先（例如 unexpected/70/fail_closed）。已有历史提交不回滚。
4. queried/replayed 只读历史结果永不授予普通写权限，clean query/replay 路由 no_action；残余 guard/cleanup/index/handoff responsibility 按前项分流。不得因为历史 released_to_running_handoff 就启动新的 normal handoff。
5. normal_handoff 只用于本轮 started/resumed 完成的 released_to_running_handoff，exit=0、terminal committed、无 review/recovery、own guard absent 且所有 post-terminal responsibility 已 terminal。receipt 不授予下一轮写权限，仍需正式 claim/assert-owner。
6. routing=retry_same_request 仅允许无 restricted observation 的 state_busy bounded same-request re-dispatch，不改变 ID/digest，不创建替代 request，不绕过 fresh authority/lookup/Effect/workspace/storage gates；查询 busy（call_disposition=queried）只重查。exact not-found 的 caller 如需首次 dispatch，必须另行在 state lock 内完整查重并通过所有 gates。idempotency_conflict、unknown/incomplete、query existing operation、indeterminate 不进入盲目 retry。

任何非零 exit、queried/replayed、recover/review/reconcile/fail_closed/no_action/retry_same_request routing、transaction freeze 都不得授予普通写权限。write_authority_granted=true 仍要求 credential_authenticated=true、authorization.state=normal 和 fresh capability+lease+generation+无 freeze 的证明；refresh_authority 只是后续动作提示，不是权限。terminal receipt/domain、own-guard/recovery、存在性和 wrapper flags 的跨 record 一致性必须显式验证，不能因 schema 无法表达跨 record equality 而省略。
