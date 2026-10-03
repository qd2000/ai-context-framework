# Continuation Finalize v2 Protocol / State Machine

本文件是 Gate B0 跨 record 行为的唯一事实源。Schema 只定义结构；ADR 只定义政策。

## 1. Transaction States

非终态：candidate_published、prepared、committing、needs_recovery、needs_workspace_review、resolution_candidate、resolution_prepared、resolution_committing、needs_review。终态：committed、aborted。preflight_rejected 不是 formal operation state。

普通 mutation 在 guard 存在时冻结。prepared 仅在 commit 尚未开始且满足 abort 证明时可 owner-auth abort；committing 之后只能 roll-forward 或进入 review/resolution。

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
| resolution_committing | committed、aborted*、needs_review |
| needs_review | resolution_candidate、aborted* |
| committed | 无；terminal |
| aborted | 无；terminal |

任何 recovery 都必须保持同一个 formal operation_id 与 transaction_epoch；不得通过新 operation 逃避旧 guard。candidate_published 在 guard 之前崩溃且 all-before 可证明时，以 aborted + domain_outcome=abandoned_before_guard 终结。

## 2. Guard CAS

每次 guard mutation MUST 在 task state lock 内比较：

operation_id、transaction_epoch、guard_revision、state、active_plan_kind、active_plan_digest、resolution_id。

匹配失败返回 transaction_guard_changed 且零写。成功更新 revision MUST 恰好 +1。历史 receipt/replay、stale worker、旧 resolution、延迟 cleanup MUST NOT 清理或修改 successor guard。

## 3. Original Publication Order

1. 锁外 exact direct lookup，仅优化。
2. 取得 state lock；再次 direct lookup + digest compare。
3. owner/auth/lease/generation/HEAD、Effect、workspace、classification、storage、legacy gate 全部 preflight。
4. 写完整 candidate package，达到声明 durability。package.targets MUST 与 original plan 的完整 business write-set 一一对应；只有 classification=canonical_state 且 path_safety=allowlisted 的 business target 可进入 guard publish。owner_context、external_effect、unsupported 或任何遗漏 target 都 fail closed。
5. 原子 publish candidate。
6. publish guard=prepared, active plan=original；普通 mutation freeze。
7. 重验 canonical all-before + workspace fingerprint。
8. CAS guard=committing，持久化 commit_started。
9. 写 original after/delete。
10. 锁内验证 all-after + workspace/effect。
11. create-if-absent publish terminal receipt=committed；这是历史 commit linearization point。
12. CAS clear own guard；后继 owner 可进入。
13. unlock。
14. post-terminal responsibilities：exact cleanup、receipt-index best-effort、必要的 reconciling handoff。
15. 输出 JSON；响应丢失用 locator direct replay。

Candidate publish 后、guard 前崩溃且 canonical all-before 可终结为 abandoned_before_guard；若不是 all-before 则 needs_review，禁止 commit。

## 4. Resolution Publication / Activation

1. 只读生成 draft。
2. state lock 内验证 durable resolution authority、guard、workspace/effect snapshot。
3. 构造覆盖 original write-set 每个 target 的 resolution package。
4. durable publish resolution candidate；此时 original 仍 active。
5. state lock 内重新验证 package、Effect Gate、workspace fingerprint。
6. 唯一激活点：CAS guard 到 active_plan_kind=resolution，绑定 resolution_id、active_plan_digest，并进入 resolution_prepared。
7. 激活后只可执行 resolution plan；all-before 不成立则 needs_review，禁止退回 original。
8. CAS resolution_committing。
9. 写 resolution after。
10. 验证 all-after/effect/workspace，发布 terminal receipt，并按 original 流程清 own guard。

Resolution authority 必须验证 issuer/trust-policy、scope、authority epoch、operation/lease/generation/transaction epoch/guard revision、request/plan/fingerprint/effect bindings。撤销或任一 binding 漂移在第一笔 resolution business write 前零写拒绝。

authority_digest 只证明 canonical record identity，不证明 authenticity。验证还必须解析 trust_root_id + verification_method + authorization_evidence_digest，并绑定当前 credential_verifier_digest/credential_epoch；未知 trust root、evidence 不可验证、credential epoch 漂移或撤销状态无法证明时均零写拒绝。

## 5. Unified Effect Gate

Gate 只评估 proposed_state：

- unresolved effect=0：允许。
- 有 durable external effect：只有 effect contract 的 allowed_proposed_states 显式包含目标 waiting_external 或 reconciling，且 external identity/责任归属完整、无依赖旧 owner heartbeat 的 local writer、无 unknown terminality，才允许。
- 其他情况：blocked_by_effect 或 needs_review，禁止借 resolution 绕过。

released_to_reconciling 是 committed domain outcome，但 wrapper MUST NOT 将其当作 normal handoff；下一 wake 必须进入 WIP/reconcile responsibility。

## 6. Request / Operation / Lookup

Caller 在首次 dispatch 前 MUST 原子持久 request canonical bytes/digest、client_request_id、task instance、lease、generation、expected HEAD、mode 和 locator。相同 ID+digest 为 resume/replay；ID 相同 digest 不同为 conflict。

caller durable record MUST 同时保存 task_id、request_file_locator 与 deterministic operation_id。这里的 operation_id 是 locator identity；它可以在 formal operation 尚未创建时预先计算，因此不能单独证明服务端已发布 candidate/package。

Formal operation 仅在 blocking preflight 全通过后建立。完整 locator 可直接推导 operation path，不依赖 receipt index。

历史查询顺序：direct receipt → exact candidate/guard → optional index。只有 exact direct contract 能证明 absence，或 partial search 的 index completeness=complete 时，才可 not-found；partial/unknown 返回 operation_lookup_incomplete。status/find/diagnose 零 mutation；repair 只能显式执行。

## 7. Terminal Receipt and Post-Terminal Recovery

Receipt MUST create-if-absent。已有相同 receipt digest = replay；不同 digest = fail closed。

Receipt durable 后禁止重做业务 canonical write-set。以下责任可单独恢复：

- clear same-operation stale guard；
- receipt-index publish/repair；
- exact old owner-context cleanup；
- durable reconciling handoff/ack。

恢复动作必须绑定原 operation identity；cleanup 为单调状态机 not_started→pending→completed|warning，禁止从 terminal 回退。后继 generation/owner 不使旧 receipt 失效，也不得被旧 cleanup 干扰。

## 8. Locks / Liveness / Resource Budgets

- task state lock 等待上限 5000 ms，monotonic deadline；timeout=state_busy，零写/零 operation。
- state/index/cleanup durable locks 禁止嵌套；局部任务不能持低层 lock 反向获取 state lock。
- active candidate scan 上限 64；第 65 个返回 candidate_scan_limit_exceeded，禁止退化为全历史扫描。
- terminal heavy blob retention 604800 s；caller request retention 2592000 s。
- storage reserve = before+after+metadata+receipt+max(64 MiB, 20% staging estimate)；同 task 并发 preflight MUST 经过 reservation accounting。
- nonterminal package 不因空间压力 GC。空间不足前置于 guard 时零 canonical write；guard 后空间不足保持 package/guard 并只允许 recovery。

公平性不依赖 OS file-lock 的未证明 FIFO。Guard 一旦存在，普通 mutation 立即被 transaction freeze 拒绝，只有 status/recovery/review lane 可推进；这构成 recovery 不被普通业务写饥饿的协议保证。

storage reservation 的 linearization point 是 state lock 内 reservation ledger 更新；reservation 在 candidate 未发布且调用终止时释放，candidate 发布后转为 operation-owned reservation，直到 terminal heavy-blob GC 条件满足。free-space 无法可靠查询或 reservation ledger 无法原子更新时返回 storage_capacity_unknown，零 guard/零 operation publish。

## 9. Migration v1→v2

States：none→prepared→activating→enabled，异常进入 needs_recovery|needs_review。

M0：state lock 内 fresh gate：无 active lease/transaction/unresolved effect，workspace/storage/legacy gate 通过。

M1：v1 尚有效时 durable 写 migration intent/state、唯一 task_instance_id/migration_id、protocol dirs、staged control-v2/receipt；state=prepared。

M2：同一个 state lock 临界区内再次检查 no-active-lease/no-unresolved-transaction、所有 legacy mutation entrypoint 及已启动 legacy subprocess barrier；随后原子 replace control-v2 state=activating。这是唯一 v2 activation/downgrade fence。

M3：验证 protocol 结构，发布 immutable migration receipt，control/state=enabled。

already_enabled 仅在 control enabled + matching task instance + complete protocol + matching receipt + no recovery marker 全部满足时返回。任何半迁移复用同一 identity；未知第三态进入 review。

Legacy matrix MUST 覆盖 claim/recover/checkpoint/release/heartbeat/renew/progress/effect prepare/update/workspace/coordination/pause/resume/directive/owner migration，以及 configure、status 中具有 refresh 副作用的路径、execution run。任一入口不能证明在 v2 上副作用前 fail closed，则 Gate B0/迁移失败。

### 9.1 Migration recovery truth table

| durable observation | required interpretation / action |
|---|---|
| v1 control；无 migration intent | none；允许从 M0 开始 |
| v1 control；prepared intent；staged control/receipt 完整 | prepared；复用同一 migration_id/task_instance_id，重做 M2 fresh gate |
| v1 control；prepared intent；staged artifact 缺失/坏 digest | needs_recovery；只允许修复同 identity staging，不生成新 task_instance_id |
| control-v2 activating；migration receipt absent | activating；v2 writer 仍 fail closed，只允许同 identity 完成 M3 或进入 review |
| control-v2 activating；matching immutable receipt present | activating-completable；验证全部 protocol artifact 后原子标 enabled |
| control-v2 enabled；matching receipt + task_instance + protocol complete | enabled / already_enabled |
| control-v2 enabled；receipt/task_instance/protocol 任一不匹配 | needs_review；禁止 downgrade 或静默重建 |
| v1/v2 artifact 同时存在且无法证明唯一 authority | needs_review；零 mutation |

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

## 10. Workspace Fingerprint

Prepared fingerprint 包含 HEAD、canonical index stage stream、staged/unstaged、tracked dirty content、untracked path/content、rename/copy pair、symlink target、stat-only paths、submodule identity/status（如适用）、snapshot version。terminal receipt 发布前每次 roll-forward 必须重采样；漂移按当前 state 进入 eligible abort 或 workspace review。

## 11. Windows Durability

实现必须报告实际 durability level。Gate B0 只授权 E/P/R/L 枚举：Phase B/C 至少 P；R 需目标 filesystem reboot harness 证据；L unsupported。每个 durable publish 必须明确 file flush、atomic replace、marker order 和 Windows parent-directory durability 限制。无法支持目标 level 时 fail closed 或显式降级，禁止过度承诺。

P 级 publish primitive 冻结为：写同 volume 临时文件 → flush 文件内容/metadata → 原子 replace 目标 → 重新打开并验证 digest/length/schema → 最后发布引用该对象的 marker/guard/receipt。跨 volume rename、无法证明 atomic replace、目标位于 unsupported network/reparse filesystem 时不得声明 P。Windows 无通用可依赖的 parent-directory fsync 语义，因此仅凭该 primitive 不声明 R/L；R 必须由目标 filesystem 的 reboot harness 额外证明。

## 12. Public Result / Exit Contract

公共字段/枚举见 operation-result schema。固定 exit：0 success/query/replay；2 safe blocked/preflight/not-found；3 input/identity/auth/conflict；4 recovery/review required；5 transaction/durability internal failure。

合法 JSON 在非零退出仍是 authoritative API result。Wrapper 必须以 business_committed、domain_outcome、write_authority_granted、requires_recovery、review_required 分流。

| error/result class | exit | mandatory routing |
|---|---:|---|
| terminal replay / clean query / completed success | 0 | 依据 JSON domain outcome；不得仅看 exit |
| preflight_rejected / state_busy / exact operation_not_found | 2 | 零新 formal operation；caller 可按 request contract 决定 retry |
| operation_lookup_incomplete / candidate_scan_limit_exceeded | 4 | requires_recovery/review；禁止伪装 not_found |
| identity/auth/idempotency/guard-CAS conflict | 3 | 零业务写；必须刷新 authority/identity 后再决定 |
| nonterminal needs_recovery / needs_workspace_review / needs_review | 4 | 进入 recover/review lane；可能 business_committed=true 时仍不得回滚业务 |
| durability/package corruption/internal transaction invariant failure | 5 | fail closed；保留 evidence，禁止普通业务继续 |
