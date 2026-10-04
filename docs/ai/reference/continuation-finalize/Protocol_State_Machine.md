# Continuation Finalize v2 Protocol / State Machine

本文件是 Gate B0 跨 record 行为的唯一事实源。Schema 只定义结构；ADR 只定义政策。

## 1. Transaction States

非终态：candidate_published、prepared、committing、needs_recovery、needs_workspace_review、resolution_candidate、resolution_prepared、resolution_committing、needs_review。终态：committed、aborted。preflight_rejected 不是 formal operation state。

普通 mutation 在 guard 存在时冻结。prepared 仅在 commit 尚未开始、guard 的 commit_started=false 且满足 abort 证明时可 owner-auth abort。commit_started=true 是 durable、单调、不可回退事实；一旦发布，后续即使状态进入 needs_recovery / needs_workspace_review / needs_review，也不得恢复 ordinary-abort eligibility。committing 之后只能 roll-forward、进入 review/resolution，或由一个已授权且语义为 restore_original_before 的 resolution 以 resolution terminal-abort 收口。

### 1.1 Frozen transition table

未列出的边一律非法并零写。四类 abort 的证明彼此不替代：owner abort 必须是 prepared/original 且 commit_started=false、原 owner capability 仍有效、all-before；abandon 必须具有 package 身份相符的 durable guard-publication=not_attempted、没有 guard/receipt 且 all-before；resolution abort 只允许已授权的 restore_original_before plan 完成并证明 all-before；首次 publication cancellation 只允许 §3.2 的 fresh 外部签名批准、all-before 与 cancelled fence。任一证明缺失或冲突均进入 needs_review，禁止从当前 guard absence 推断 guard 从未发布。

| from | allowed next |
|---|---|
| candidate_published | prepared、aborted*、needs_review |
| prepared | committing、aborted*、needs_recovery、needs_workspace_review、resolution_candidate、needs_review |
| committing | committed、needs_recovery、needs_workspace_review、resolution_candidate、needs_review |
| needs_recovery | prepared、committing、needs_workspace_review、resolution_candidate、needs_review |
| needs_workspace_review | prepared、resolution_candidate、needs_review |
| resolution_candidate | resolution_prepared、needs_review |
| resolution_prepared | resolution_committing、needs_review |
| resolution_committing | committed、aborted**、needs_review |
| needs_review | prepared、resolution_candidate、resolution_prepared、resolution_committing、aborted[I] |
| committed | 无；terminal |
| aborted | 无；terminal |

* 表中 prepared→aborted* 仅是 owner-authenticated ordinary abort，且要求 durable guard 的 active_plan_kind=original、commit_started=false；candidate_published→aborted* 是独立的 guard 前 abandon，必须满足本节 durable not_attempted publication proof。needs_recovery 与 needs_review 没有 ordinary abort 边；只能先按上表恢复到 eligible transition，不能借 state label 代替其证明。

** resolution_committing→aborted 只表示已验证的 restore_original_before resolution 终态，必须 all-before、effective_plan_kind=resolution、resolution authority/plan digest 精确匹配；它不是普通 owner abort。

[I] needs_review→aborted 仅限没有 live guard 的首次 publish_intent/1 crash prefix，按 §3.2 消费外部批准并完成取消 fence/receipt；不授予任何有 guard 的 review 状态 ordinary abort。candidate_published→aborted 除既有 abandon 外也可使用同一 §3.2 路径，domain outcome 必须区分。

`needs_review` 的恢复边受 active plan 严格约束。active_plan_kind=original 时，按 §1.2 可恢复到 prepared，或创建 resolution_candidate；active_plan_kind=resolution 时禁止进入 `resolution_candidate`，只能恢复**同一个已激活 resolution**：`commit_started=false` 时可 `needs_review→resolution_prepared`，`commit_started=true` 时可 `needs_review→resolution_committing`。这两个 activated-resolution review exit 不是重新激活，也不得更换 resolution identity、plan 或 package。

离开已激活 resolution 的 `needs_review` 前，MUST 在同一 task state lock 内重新读取并 CAS 比较相同的 operation_id、transaction_epoch、guard_revision、resolution_id、active_plan_digest、active_package_digest，并重新验证 immutable resolution-intent→authority→plan→package 链、authority 当前仍有效、workspace/effect 当前 observation 可接受，以及每个 canonical target 仍严格属于该 resolution 冻结的 `resolution-current before-image` 或 `approved resolution-after`。任一 identity/revision 漂移、authority/workspace/effect 失效或 unknown third target state 都必须保持 `needs_review`、零 business write；不得回退 original、生成替代 resolution，或以 ordinary abort 绕过 `commit_started=true`。

任何 recovery 都必须保持同一个 formal operation_id 与 transaction_epoch；不得通过新 operation 逃避旧 guard。

candidate package create-if-absent 前，先 create-if-absent 写入该 operation 的 guard-publication record=`not_attempted`, revision=0，再发布 candidate marker。该 record 绑定 task/operation/transaction epoch/package digest 且不可删除；任何 candidate 都必须可从 exact package locator 找到它。首次 guard publication 前，state lock 内 CAS 它为 `publish_intent`, revision=1；随后 durable publish/reopen 验证 guard revision=1；最后 CAS record 为 `published`, revision=2，并写入该 guard digest。guard record 与 publication record 均不得被普通 cleanup 删除；terminal recovery 只能验证其 lineage 并保留审计摘要。

candidate_published 无 guard、无 receipt、canonical all-before 仅在 exact publication record 完整有效且 state=`not_attempted`/revision=0 时可自动写入 aborted receipt，domain_outcome=`abandoned_before_guard`；此为唯一 positive never-published proof。`not_attempted` 配现存 guard、`publish_intent` 配无 guard、`published` 配无 guard、record 缺失/损坏/身份不符，或任一 target 不是 all-before，均为 needs_review、零业务写，不得猜测或自动 abandon。`publish_intent` 配 exact initial prepared guard 必须先按 §3.1 分支3补完 publication；published record 的初始 guard digest/revision 必须与首次 durable guard 完全匹配。

Owner-authenticated abort 仅作用于 exact prepared/original guard；锁内 fresh CAS identity/revision，`commit_started=false` 且 `commit_started_at=null`，all-before，原 capability/lease/generation 仍有效，publication record=`published` 且通过 §1.2 的初始 publication lineage 证明。published_guard_revision/digest 绑定首次 durable guard，绝不要求等于已前进的当前 prepared guard revision/digest。严格按以下次序发布：create-if-absent durable receipt（`terminal_outcome=aborted`, `domain_outcome=owner_authorized_abort`）→ durable cleanup observation 与 index/handoff 的 `not_required` 或精确责任终态，并验证 reservation responsibility → CAS 清除 exact own guard。reservation 不存在时记为 `not_required`；reservation 存在时，必须验证 package reservation_id 对应同一 operation/lease/generation 的 reservation record 与 clean ledger entry，其 identity/revision/digest 一致，reservation.state=`operation_owned`、gc_state=`none`，且 held_total_bytes 仍包含 reserved_bytes + resolution_extra_bytes。该 exact reservation/ledger pair 是 durable future-GC responsibility record；无需先转为 terminal、reclaimable 或 released，且在 own guard clear 前不得减计费用。任一步失败或崩溃都只允许同 identity 重读并继续该前缀；责任未 durable 前不得清 guard。不得清 successor guard、开始 commit、删除或 revoke 原 owner-context。

Abandon 不要求 owner capability，但只适用有上述 `not_attempted` proof 的 guard 前 candidate；其 receipt 固定为 aborted/abandoned_before_guard，随后 durable 记录 index/handoff 的 `not_required` 或精确责任终态，并按同一规则保留 exact, fully-accounted operation_owned reservation/ledger pair 作为 future-GC responsibility（无 reservation 时为 `not_required`）。`not_attempted` 与现存 guard、任何缺失/损坏/不匹配证明的组合均进入 needs_review。Resolution terminal abort 固定为 aborted/resolution_restored_original_before，必须保留 effective_plan_kind=resolution、resolution_id 与 authority digest；不得冒充 owner-authenticated abort，并须按同一规则 durable 记录 reservation GC responsibility 后才可清除 exact own guard。两者都不是成功 handoff，不触发 owner-context cleanup 或 revoke。各自 receipt create-if-absent 后只推进同 identity 的责任记录；若有 own guard，责任 durable 前不得清除。

### 1.2 Original recovery → owner abort（Authority Plan §16.3）

仅 active_plan_kind=original、resolution_id=null、commit_started=false/commit_started_at=null 的 needs_recovery / needs_workspace_review / needs_review 可走 prepared 恢复边。同一 task state lock 下重读 exact package/plan/marker/publication/guard/历史 snapshots、receipt absence 和当前 owner capability/credential verifier/lease/generation，比较 §2 完整 CAS tuple + guard_digest，验证完整 canonical targets all-before、原计划/package identity 未变、publication lineage 无冲突。原 owner 不可用、stale revision、successor、已激活 resolution、任一历史 consumed guard commit_started=true 或 third target state，均保持原 recovery/review 状态、零 guard/业务写。恢复不修改 targets、不清 guard、不触碰 successor 或 resolution。

初始 publication proof：marker 初始 revision-0 digest、package 固定 locator、当前 published record 的 task/operation/epoch/package identity 与 digest 均验证；published_guard_revision=1、published_guard_digest 必须等于不可变 `transactions/<operation_id>/guard-history/1/<published_guard_digest>.json` 的完整 transaction-guard digest，且该 snapshot 是同 lineage 的 prepared/original/commit_started=false。首次 publish 及每次 guard CAS 前，在同锁 create-if-absent durable 写入 content-addressed proposal `guard-history/<next_revision>/<guard_digest>.json`（使用 transaction-guard.schema.json），reopen 验证后才更新 live guard；相同 locator 已有则只读复用 exact canonical bytes，冲突拒绝。guard_digest 使用 Catalog 的既有投影（排除 guard_digest、updated_at）；相同投影重试必须保留首次 updated_at 与完整 bytes，不重新生成时间。不同 digest 的 proposals 可在同一目标 revision 共存：未消费 A 不独占 revision、不阻止经 fresh validation 的 B 发布和消费，也不得覆盖/删除 A 来取得进展。预写不代表消费，初始 published revision/digest 永不改写；后续 revision 的 digest 必须独立重算。

guard.previous_guard_digest 在 revision=1 为 null；每个后续 revision 必须是其已消费前驱的 guard_digest，并参与本 revision 的 guard_digest。consumed history 只能从 live guard 的 `(guard_revision, guard_digest)` 定位 snapshot，再按 `(revision-1, previous_guard_digest)` 反向读取至初始 published snapshot；禁止按目录枚举、最大 revision、文件存在或任意 proposal 推断消费。逐项验证连续 revision、固定 operation/epoch/scope/request/lease/generation、合法边、commit_started 单调位、摘要与 locator 相符，拒绝缺失中间 snapshot 或改写 history；live guard 与链末 snapshot 完整 canonical bytes 相等。未被 live guard 链引用的 proposal 不纳入 consumed history、执行权限或 receipt audit。A 预写后若授权失效，B 可基于仍匹配的前驱 fresh CAS 消费；B 消费后 A 必须 stale 拒绝，不得在 B 后自动重绑定批准。该 hash 链补充 immutable create-if-absent 与 ACL 验证，不授予写权限。

证明通过后 CAS recovery/review→prepared，revision 精确 +1，保持所有 original pointers、commit_started=false 和 owner 身份。prepared 之后 abort-if-eligible 重新执行同锁 fresh proof/fresh CAS；若响应丢失，重读同 prepared revision 或 terminal receipt，禁止重复推进或改 receipt。此路径仅恢复 owner-abort eligibility；即使 prepared 的 workspace observation 与原 fingerprint 不同，也无需语义接受新 WIP、无需 resolution authority 才能 abort。任何重新开始 commit 仍必须通过 §3 的 fresh workspace/Effect/preflight gate。commit_started=true 永不得 ordinary abort 或恢复 prepared。

## 2. Guard CAS

每次 guard mutation MUST 在 task state lock 内比较：

operation_id、transaction_epoch、guard_revision、state、active_plan_kind、active_plan_digest、active_package_digest、resolution_id、consumed_reauthorization_digest；同时验证 guard_digest 与 §1.2 snapshots。

匹配失败返回 transaction_guard_changed 且零写。成功更新 revision MUST 恰好 +1。历史 receipt/replay、stale worker、旧 resolution、延迟 cleanup MUST NOT 清理或修改 successor guard。

prepared、committing、resolution_candidate 必须 active_plan_kind=original、resolution_id=null；resolution_candidate 的候选尚未激活。只有 CAS 到 resolution_prepared 才切换 resolution pointer；resolution_prepared/resolution_committing 必须 active_plan_kind=resolution 且有 resolution_id。needs_recovery/needs_workspace_review/needs_review 继续保留已激活 pointer，不回退。此约束同时限制 §1.1 的状态边：已激活 resolution 的 guard 不得进入 prepared、committing 或 resolution_candidate；例如 needs_review→resolution_candidate 只适用于 original pointer，不能借此回退已激活的 resolution。

guard record 只允许 common.guard_state 中的非终态；candidate_published 发生在 guard 建立之前，committed/aborted 只存在于 terminal receipt，绝不写入 guard.state。每次 guard publish/revision 都必须计算并 reopen 验证 guard_digest。commit_started 是跨 revision 单调位：一旦 true，任何后续 needs_recovery / needs_workspace_review / needs_review / resolution_* guard 都必须保持 true，直到 own guard 被清除。

## 3. Original Publication Order

1. 锁外 exact direct lookup，仅优化。
2. 取得 state lock；再次 direct lookup + digest compare。
3. owner/auth/lease/generation/HEAD、Effect、workspace、classification、storage、legacy gate 全部 preflight。
4. 写完整 candidate package，达到声明 durability，并计算/reopen 验证 package_digest。package.targets MUST 与 original plan 的完整 business write-set 按 logical_target 一一对应且无重复；只有 classification=canonical_state 且 path_safety=allowlisted 的 business target 可进入 guard publish。owner_context、external_effect、unsupported 或任何遗漏 target 都 fail closed。package 持久化 `guard-publication.json` 固定 locator 以及 cleanup_intent_source：旧 owner/runner identity、handoff obligation、replayable payload locator/digest 与 cleanup_intent_digest；该 digest 的精确11字段、schema-version 排除、固定 domain 与 seed 扁平化规则唯一引用 Schema_Catalog 的 Cleanup seed 与 observation 投影；明确不包含 terminal receipt digest。
5. 在 candidate marker 前，以 create-if-absent 写入 exact guard-publication record=`not_attempted`/revision=0，并以 `record_digest=SHA-256(acf.finalize.guard-publication.v1 || NUL || canonical(projection))` 绑定 task/operation/transaction epoch/package digest。candidate marker 的 `guard_publication_digest` 永久冻结为这一初始 not_attempted/revision=0 record_digest；marker create-if-absent 后不得因 publication record 后续更新而重写。每次 publication revision 更新仍按该 revision 的完整 projection 重算并 reopen 验证当前 record_digest。lookup/recovery 必须用 marker 中相同 task/operation/transaction epoch/package 身份重建初始 revision-0 projection并验证 frozen digest，同时独立验证当前 publication record 的 state/revision/current record_digest 与单调 lineage。其 locator 由 immutable package 固定，记录不可删除，且进入 candidate namespace coverage。随后原子 publish candidate marker。若 marker 尚未发布，该 staging record 不是 formal operation；marker 一旦发布，两份记录必须可直接定位且身份相符。publication revision/recovery 不得重新发布 marker，也不得增加 formal_operation_count。
6. 先构造唯一的初始 guard revision=1（prepared/original/commit_started=false），按 §1.2 的 content-addressed `guard-history/1/<guard_digest>.json` create-if-absent 并 reopen 验证；该 proposal 只是 staging，不代表已消费。随后 CAS guard-publication=`publish_intent`/revision=1。只有在该 intent durable 后，才按 §6.1 为 `namespace=guard/action=create` 建立或恢复 exact lookup-authority pending（expected_record_digest=null、new_record_digest=初始 guard digest、staged_record_locator=上述 proposal），durable publish/reopen 验证 live guard=prepared/original/revision=1，再完成 lookup-authority clean，最后 CAS publication record=`published`/revision=2，绑定 guard revision=1 与 digest；此后普通 mutation freeze。该 publication record 单调且不得由 cleanup/GC 删除。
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

Candidate publish 后、guard 前崩溃且 canonical all-before 只有在 exact publication record 完整有效、state=`not_attempted`/revision=0 时可终结为 abandoned_before_guard。`publish_intent` 且 guard 缺失绝不等于 never-published：必须进入下面 §3.1 的同 operation 恢复；`published` 且 guard 缺失、publication record 缺失/损坏/异身份、或 target 非 all-before 均进入 needs_review，禁止猜测 abandon 或 commit。

### 3.1 First guard publication recovery

`publish_intent/revision=1` 是“首次 guard 发布已经开始”的 durable 事实，不可回退到 `not_attempted`，也不可仅凭 guard absence + all-before 自动 abandon。恢复者取得同一 task state lock 后必须重新读取并验证：candidate marker、immutable package、publication record 的 task/operation/epoch/package identity 与 current record_digest、receipt absence、完整 canonical all-before、初始 revision=1 guard proposal 的 locator/canonical bytes/guard_digest，以及 lookup-authority 的 exact task/epoch/revision/state/pending。

恢复只允许以下三个可执行前缀：

1. **intent durable、guard absent、lookup-authority clean/no pending**：只有原 owner capability + credential verifier + lease + generation 仍 fresh 有效，且 workspace/Effect/HEAD/classification/storage/legacy gates 对“建立事务 freeze”仍允许时，才可用既有 initial guard proposal 建立 §6.1 的 exact `guard/create` pending；不得重算 proposal、创建第二 operation 或增加 formal_operation_count。
2. **intent durable、exact guard/create pending 已 durable**：pending 中 operation/locator/expected=null/new digest/staged proposal 必须与 publication intent 和 immutable proposal 完全一致；按 §6.1 只完成这一已持久 publication（或确认 live guard 已等于 new digest），随后把 lookup-authority 恢复 clean。该分支不重新取得另一份业务批准，也不允许改变 guard bytes。
3. **initial-live-guard completion：intent durable、exact initial live guard 已 durable、lookup-authority clean/pending=null**：这是分支2完成 lookup clean 后、publication CAS 前的合法 crash prefix。显式 recovery 必须在同一 task state lock 内 fresh 重读 marker/package/proposal/publication、live guard、lookup 与 receipt absence；独立重算所有 schema/canonical bytes/digest，并验证 marker 冻结的 revision-0 projection、package 固定 locator、proposal 的 content-addressed locator。逐字段绑定 task_instance_id/task_id、operation_id、finalize_scope_id、client_request_id/request_digest、lease_id/generation、transaction_epoch、original plan/package digest；live guard 完整 canonical bytes（包括 updated_at）必须等于该 immutable initial proposal，且 prepared/original/revision=1、previous_guard_digest=null、resolution_id=null、consumed_reauthorization_digest=null、commit_started=false/commit_started_at=null。fresh 比较完整 lookup CAS snapshot（task_instance_id、authority_epoch、authority_revision、record_revision、state、pending、last_guard_cancellation、record_digest），重算 digest 并验证非 null cancellation head/链；必须 clean/pending=null，不得从旧 pending 重建 clean 或假定 revision。逐项 reopen 比较六个 business targets 的当前 bytes/absence 与 package before-images，必须完整 all-before。重采样 workspace/HEAD/Effect 并验证稳定、完整、可独立复算的真实证据；不要求等于 prepare observation。仅引起 review 的已知变化（review-only observation drift，例如新 untracked 用户文件、HEAD/WIP fingerprint 改变，或已知 Effect responsibility/terminality 变化）不阻断已消费 publication 的 metadata completion，不等于批准新 WIP、Effect 或 commit。task/operation/lease/generation/epoch/plan/package identity 或 lineage 漂移、任一 third business target、stale CAS/successor、未知/不稳定/缺失/损坏/超预算 workspace/effect 证据、未验证 external identity、unknown responsibility/terminality 或不能排除 concurrent local writer 均零 metadata/business 写拒绝；不得把这些误归为 review-only drift。验证当前 owner/capability/credential 的有效或失效事实，但完成已消费 publication 不要求失效 owner 重新授权。

fresh review 观察是本次 invocation 的结果证据，不改 immutable prepare snapshot。成功 completion 与只读 replay MUST 在 operation-result 保留真实 workspace_observation（prepared/current fingerprint、stability、review_required），以及完整 typed effect_observation（effect-snapshot.schema.json，当前 digest/责任/external identity/terminality，独立验证）；HEAD 变化由当前 workspace fingerprint 的 HEAD component 证明。任一 review-only drift 设置顶层 review_required=true；guard 仍真实 prepared/original/revision=1，transaction freeze 与 authorization.write_authority_granted=false 保持，按 §12.2 routing=review，不能用 prepare fingerprint/effect 覆盖当前观察、清 review flag 或发布 normal_handoff。不新增 durable observation 文件/指针，不将 observation 写入 publication digest 或 live guard；响应丢失重试重新采样当前证据，返回当前观察而非伪称首次 observation，published/2 的首次 bytes/time/revision 仍只读保留。若 replay 时证据已 unknown，仅报告未知并按 §12 fail closed/review，不撤回已发布事实，也不授予权限。

published/2 后，review observation 本身不禁用 exact prepared guard 的 fresh owner abort：按 §1.1/§1.2 同锁重新验证原 owner/capability/lease/generation、initial publication lineage、commit_started=false 与六项 all-before，即可发布 owner_authorized_abort receipt 并 durable 完成既有责任后 clear exact own guard；不要求 workspace 回到 prepare fingerprint、不需语义接受或改写新 WIP。外部授权 resolution 仍按 §4 对当前 workspace/effect/targets 冻结 intent、fresh authority 与全套 activation/Effect gates；metadata completion 不能替代批准或直接激活。两个后续入口都重新验证各自现有 gates，不因 completion 放宽 identity/targets/Effect/authority，不改变原 operation/epoch。取消仍只适用 guard absent 的 §3.2；不为已有 guard 增加 cancellation/ordinary-abort 绕过。

分支3唯一允许的写是完整 publication CAS tuple（task/operation/transaction epoch/package/state/revision/current record_digest 及 null published/cancellation pointers）`publish_intent/1 → published/2`，设置 published_guard_revision=1、published_guard_digest=exact initial guard digest、重算 record_digest 并 durable/reopen 验证，保留首次成功 updated_at/完整 bytes。lookup、live guard/history、marker/package、business targets、reservation、owner-context 与 formal_operation_count 全部不变；不得重建 pending、重发 proposal/guard/marker、创建新 operation 或执行业务。该 metadata completion 本身 authorization.write_authority_granted=false；publication 已是 published/2 且相同绑定时，仅只读 replay，不更新时间或任何 revision。query/status/find/diagnose 不执行此 CAS；显式 recovery 成功返回 resumed、formal_operation_created=false、exit=0，保留真实 prepared guard 与 owner 观察；无 restricted observation 时 routing=no_action，有 recovery/review 责任（包括 owner 失效待取得 fresh authority）则按 §12.2 路由 recover/review，不能清 flags 强行返回 no_action。普通 owner/授权/Effect/workspace gates 在 published/2 后全部重新执行，不能复用 completion 的观察授予正常 authority。

分支1/2最终都必须进入分支3的 fresh proof 后才 CAS publication record；lookup clean 已成功的响应丢失不得再建立 pending。publication CAS 响应丢失时，只读重验 published/2 的同 identity/digest 与 initial history 绑定并 replay 成功 metadata observation，三项 change lists 为空。若 guard 后续已前进、receipt 已存在或 successor 已接管，则转正常 direct lookup/§1.2 lineage/terminal replay 或 transaction_guard_changed；绝不为了 replay 恢复 initial live guard、清 successor、重建 pending 或重做 publication CAS。published/2 replay 不要求仍 all-before/owner 有效来改写历史，但任何后续业务必须 fresh gates。

若 initial proposal 缺失/损坏、lookup pending 指向 third digest/locator、guard 已存在但不等于 proposal、receipt 已存在、owner freshness 在分支1“guard absent + clean/no pending”失效、canonical target 不是 all-before，或任一 identity/revision 漂移，则保持 needs_review、零 business write、零新 operation；不得删除 publication intent、不得把它改写成 `not_attempted`、不得自动 abandon。owner 在完成前失效且 guard 仍 absent 时，仅可显式请求 §3.2 的独立外部授权取消；exact pending 无 fence 时仍按 §6.1 完成或进入 review。guard 已等于 initial proposal 时消费已经发生，即使 owner expiry/revocation/credential rotation，也只能补完分支2/3的 metadata，再保持事务 freeze：普通 commit/owner abort 未通过当前 owner 验证则拒绝，后续仅按既有 prepared/review/resolution 合同取得相应 fresh authority。§3.2 对任何已有 guard（含 exact initial guard）均拒绝，不能取消/清除已消费 guard；completion 与 cancellation 竞争同锁重验 guard absence/exact bytes 和 publication CAS，cancelled fence 禁止 completion，stale approval/worker 零写。没有批准时不得伪造新 pending。

### 3.2 Externally authorized initial-publication cancellation

计划中的 v2 显式入口冻结为 `operation recover <worktree> --task-id <task> --operation-id <operation> --initial-guard-cancellation-file <approval.json> --json`；只接受本节 typed approval，不能由 finalize 自动选择或用 abort-if-eligible 绕过。成功 mutation 返回 resumed、formal_operation_created=false、exit=0、routing=no_action、authorization.write_authority_granted=false；历史 query/replay 返回 queried/replayed 且三项 change lists 为空。fence 未完成 terminal 时仍为 candidate/review recovery observation，按 §12 transaction_restricted/4 报告；失效/缺少批准按 authorization_required 或 authority_evidence_invalid/3，未知证据 fail closed。此处只冻结接口，不实现命令。

本路径只覆盖 candidate marker 已 durable、guard-publication=`publish_intent/revision=1`、live guard absent、receipt absent、原 owner 当前已失效且六个 canonical target 全部 all-before。它是外部授权的 terminal cancellation，不是 automatic abandon、owner abort、resolution activation 或 owner takeover。唯一 outcome 为 `aborted/externally_cancelled_guard_publication`，business_committed=false、effective_plan_kind=original；不写 business targets、不 revoke/cleanup 原 owner-context、不产生 handoff 权限、不创建新 operation。普通 mutation/claim 必须检查有界 active candidate 和 cancelled fence，不能凭 guard absence 放行。

I0（fresh proof）：同一 task state lock 内重读并独立复算 request/plan/package/marker/publication（含 marker 冻结的 revision-0 digest）、initial guard proposal 与 lookup-authority。固定 task_instance/operation/epoch/scope/request/lease/generation/package；publication 必须 exact publish_intent/1/null published pointers，proposal 必须 exact prepared/original/revision=1/commit_started=false。逐 target 比较当前 bytes/absence 与 package 原始 before-image（不是只信一个 all_before 布尔值）；验证当前 workspace/effect snapshot，但取消不要求它们等于 prepare 时的 WIP，也不解释或改写新 WIP。lookup 只允许 exact clean/no pending，或 exact guard/create pending（expected=null、new=initial guard digest、staged=该 proposal、record locator=本 task live guard）。不明 namespace/third pending、已有 guard（即使 exact initial guard）、任一 third target、corrupt/missing/budget-exceeded evidence 均零 metadata/business 写拒绝；已有 guard 走原 prepared/resolution 合同。当前 owner_invalid_reason 必须由可信 verifier 独立证明，不是 caller 自述。

I1（fresh external authorization）：`initial-guard-cancellation.schema.json` 是完整 typed immutable approval/audit。Ed25519 签名的 exact payload/domain/projection 见 Catalog；按 resolution 相同的外部 trust-root/policy/key/evidence 校验规则验证 issuer、key、scope/action、时间窗、当前 authority/revocation epoch 和签名，Scheduled Writer 不得自行批准。approval 绑定 I0 的 source_publication_digest、完整 source_lookup_authority CAS snapshot、initial guard、package 与六项 all_before_targets、当前 workspace/effect snapshot；lease/generation 是旧 operation 的身份而非要求失效 owner 再授权。authority-evidence 自身 digest 必须重算，digest 或路径字符串不等于授权。approval 在 `transactions/<operation_id>/initial-guard-cancellations/<cancellation_digest>.json` create-if-absent durable/reopen；未消费 approval 不授予写权限，过期/撤销后只可取得新的外部 approval，旧 approval 文件不覆盖、不删除。预留的 cancellation metadata headroom 必须在 candidate publication 前计费；容量不足零 fence 写。

I2（不可逆取消 fence / approval consumption）：重新执行 I0/I1 fresh 检查后，CAS exact publication task/operation/epoch/package/state/revision/current digest `publish_intent/1→cancelled/2`，published_guard_revision/digest 仍 null，initial_guard_cancellation 精确指向已 durable approval。重算 record_digest 并 reopen。这是取消 decision consumption 点，尚不是 historical terminal receipt；绝不回退 not_attempted 或改写 marker。任何 guard/create worker（包括 §6.1 重启 pending completion）必须同锁先检查当前 publication；cancelled 禁止创建 guard，published/existing guard 禁止走取消。两者竞争只能一个在锁内消费成功；stale worker 零写。operation 与 epoch、formal_operation_count、reservation ownership 全部保持。

I3（cancel pending / terminal）：cancelled fence 已 durable 后，如 lookup 仍完整等于 approval.source_lookup_authority 且其中是 exact guard/create pending，CAS clean/pending=null、record_revision 精确+1、authority_revision 保留此前 publishing 已递增的值，last_guard_cancellation 原 update audit head 保留；只取消本次未消费 create，不写/删 live guard。该取消由 publication 的 immutable approval pointer 证明，不冒用 §6.1.1 update-cancellation audit。clean/no pending 源不改 lookup。中断后只接受完整 source snapshot 或这一确定性 clean successor；已 clean 再 replay 不递增 revision，其他变动进入 review，不能清 successor pending。随后再次验证 all-before 与 guard absence，以 §6.1 receipt/create 发布 immutable aborted receipt，receipt.initial_guard_cancellation 与 fence pointer 完全相同并进入 canonical_result_digest/receipt_digest；receipt 是 terminal linearization point。receipt publishing pending 的所有前缀只按同 receipt bytes 恢复，禁止重建批准/operation。

receipt/create 沿用 §6.1：从 I3 的 exact clean authority predecessor 以 authority_revision+1、record_revision+1 发布 pending={operation_id,namespace=receipt,action=create,record_locator=`receipts/<operation_id>.json`,expected_record_digest=null,new_record_digest=<receipt_digest>,staged_record_locator=`transactions/<operation_id>/receipt.json`}；receipt durable 后再 CAS clean/pending=null、record_revision+1，保留 authority_revision 与 last_guard_cancellation。该 receipt/create publishing 前缀及 receipt 已 create、authority 尚 publishing 的前缀是合法恢复状态；显式 recovery 只按同一 staged/terminal receipt bytes 完成，其他 pending、CAS tuple 或 digest 不匹配均进入 review、零写拒绝。status/find/diagnose 仍只读。

创建、恢复或 replay 该 receipt 前，除各 schema 与 canonical_result_digest/receipt_digest 均须独立验证外，还须逐字段绑定 immutable package/approval 身份：operation_id、finalize_scope_id、task_instance_id、client_request_id、request_digest、lease_id、generation、transaction_epoch、original_plan_digest；effective_plan_kind 必须为 original，effective_plan_digest 等于 initial_guard.active_plan_digest，cleanup_intent_digest 等于 package.cleanup_intent_source.cleanup_intent_digest，resolution 字段保持 null/空数组，terminal_outcome=aborted、business_committed=false、domain_outcome=externally_cancelled_guard_publication 且 initial_guard_cancellation 精确等于 fence pointer。publication/package digest 仍按前述 I0/I2 与 approval 交叉验证。仅重算出自洽 digest 不能替代这些跨 record equality。

I4（责任 / replay）：receipt 后 durable 记录 cleanup/index/handoff=not_required 或精确责任终态，保留 exact fully-accounted operation_owned reservation/clean ledger pair 为 future-GC responsibility；不减 held_total_bytes，实际 GC 仍受 §8.1。取消 fence、approval、初始 proposal、marker/package 均保留审计，绝不伪称 never-published；新 attempt 只能在 terminal/responsibility 完成后按通常 fresh gates 进入。approval durable 前/后、fence durable 前/后、pending clean 前/后、receipt pending/receipt durable、责任记录之后均可恢复同一 identity。fence 前每次重试要求新的当前有效验证；fence 已消费后，authority 随后过期/撤销不撤回 decision，只允许完成零业务写的精确 terminal/责任前缀，并继续检查 guard absence/all-before（receipt durable 后只信历史、不重做 business）；证据漂移保持 review、不覆盖。保留首次 approval/receipt 的完整 canonical bytes 与时间戳，响应丢失后的 query/replay 只读、不再消费或推进 revision。

## 4. Resolution Publication / Activation

1. 只读生成 resolution-intent.schema.json：覆盖完整六个 business target，复制 original before/after，稳定采样每项 resolution_current_state/digest/blob locator。先 hash exact manifest，再 hash unsigned intent；不含 authority_digest、最终 plan/package digest。
   original_after_blob_locator 必须原样复制：original preserve_current 的 present→present 且 before/after digest 相同可保留 null，不能补造 locator。original write_after 仍由 original plan/package 强制 present+digest+blob，再跨记录精确复制；resolution disposition 不代表 original disposition。resolution 自身的 present after-image 仍必须有 resolution_digest/resolution_blob_locator。缺失字段、非法 original write 或复制不一致均在激活前拒绝。
2. durable authority 绑定 exact resolution_id + resolution_intent_digest + resolution_manifest_digest + original request/plan + approved guard revision + task/operation/lease/generation/transaction/credential epochs + workspace/effect。验证 trust/key/evidence/revocation/validity，Scheduled Writer 不能自己伪造批准。
3. signature_algorithm=Ed25519 时验证 signature_b64 对 Catalog signature_payload 的 domain+NUL+canonical unsigned authority bytes 的直接签名；排除 signature_b64/authority_digest，包含 method/key/issuer/epochs/validity/全部 intent bindings。先验证授权真实性，再重算 authority_digest（包含 signature）。configured_policy/durable_approval_record 按可信持久证据验证，signature/algorithm=null；不能用 digest 冒充 authenticity。
4. 构造 resolution-plan：完整复制 approved intent，绑定 resolution_intent_digest、authority_digest 后计算 resolution_plan_digest；构造 resolution-package 绑定 intent/manifest/authority/plan/operation/lease/epoch/workspace/effect/reservation 并计算 package_digest。所有 copied identity、target 集/ordinal/blob/digest 必须相同，缺失、重复或 mismatched current-before/authority 均 resolution_plan_incomplete/authority_evidence_invalid，零激活/业务写。
5. state lock 内 fresh CAS 比较完整 guard（含 active_package_digest），重新验证 exact authority、reservation accounting、current before-image、workspace/effect。先完成新增 staging reservation accounting，再 durable publish resolution candidate；原计划仍 active。任一外部漂移拒绝，不得静默重算批准载荷。
6. 唯一激活点：消费 authority.approved guard_revision，CAS own guard 到 resolution_prepared、active_plan_kind=resolution、resolution_id、active_plan_digest=resolution_plan_digest、active_package_digest=resolution package_digest。成功 revision+1，继承 commit_started 单调位。原 active plan 永不重新激活。
7. 后续 recovery 验证 immutable intent→authority→plan→package 链、consumed resolution_id 与 task/operation/transaction epoch；不要求批准旧 revision 等于当前 revision。每个 target 只接受 resolution-current before-image 或 approved resolution-after；unknown third state 进入 needs_review，不能拿 original-before 自动覆盖 resolution-current/project WIP。
8. 同锁 CAS resolution_committing（commit_started=true）；逐 ordinal 执行 mixed dispositions，只对有批准差异的 task-local runtime target 写/delete。preserve_current 是 current-before no-op；restore_before 是 exact original-before；apply_resolution_after 是 explicit approved blob/absence。
9. 验证批准的 all-after、mode postconditions、workspace/effect，按 §6.1 authority publication 协议 create-if-absent terminal receipt，再按 §7 持久 cleanup/handoff intent、clear own guard、推进 post-terminal responsibilities。

| resolution mode | allowed per-target disposition | terminal_outcome | domain_outcome |
|---|---|---|---|
| preserve_current_workspace_and_release_to_reconciling | preserve_current / restore_before / apply_resolution_after；mixed | committed | released_to_reconciling |
| restore_original_before | restore_before；all targets | aborted | resolution_restored_original_before |
| apply_explicit_resolution_after | preserve_current / restore_before / apply_resolution_after；mixed | committed | released_to_reconciling |

默认 mode 中 “preserve current workspace” 指 project WIP 不变，不是强制全部 canonical target no-op。两种 committed/reconciling mode 的最终 task-local after 必须证明 state.status=reconciling、lease.json absent、last_run receipt outcome=released_to_reconciling 且原 task/lease/generation 一致，已有 active round finished/reconciling，workspace 保留原 project provenance 并冻结为待 reconcile，coordination 不再把旧 owner 当 active。可选 artifact absent 时可 preserve；存在时必须有满足这些域后置条件的 approved after-image。若六项全部 preserve 却仍 active lease/state.running，则 resolution_plan_incomplete，禁止发布 committed receipt。project files、effects/credential/owner-context 绝不进入 targets，也不借 resolution 授予普通写权限。

restore_original_before 必须 all-before 与可恢复 Effect 证明，终态仅 aborted；恢复的 lease bytes 不授予权限，后续仍必须 fresh authority/credential/lease/generation/freeze gate；不允许恢复已被 successor 接管的 lease。任何模式的 after-image 或 effect/workspace 不满足其终态映射，进入 review，不能临时换 outcome。

### 4.1 已激活 resolution 的 exact-plan reauthorization

已激活 resolution 因 authority_expired / authority_revoked / credential_epoch_changed 受阻时，保留 guard、commit_started 单调位和 immutable intent→原 authority→plan→package 链，进入/保持 needs_review。§1.1 的 authority 当前有效指原授权仍有效，或本节已消费的 exact-plan 新授权当前有效；旧授权的历史真实性仍必验，过期/撤销不否定已执行历史。不能重回 resolution_candidate、prepared/original 或构造替代计划。

R0：外部可信 issuer（或用户预先批准的 configured_policy）生成 fresh resolution-authority record，绑定原 operation/resolution/intent/manifest、原 request/plan/lease/generation、当前 active_plan_digest、expected guard revision、当前 credential verifier/epoch 与 fresh workspace/effect。原 package 中的 authority_digest、workspace/effect snapshots 保持不变，仅作历史 activation 证明；当前验证使用 fresh authority，不要求旧 credential epoch 再匹配。fresh authority 的 approved guard revision 仅在消费时匹配，不在后续恢复时重新匹配。

R1：独立 resolution-reauthorization record 绑定 original_authority_digest、fresh_authority_digest + safe locator、同一 intent/manifest/plan/package、active pointers、expected guard revision/state/commit_started、previous_reauthorization_digest（首次 null，后续等于 guard 的 consumed pointer）、fresh credential/lease/generation、reason、workspace/effect、issuer/trust/key/evidence/revocation/validity。两组 plan digest 必须相等，两组 package digest 必须相等，并与 activated artifacts 相等。canonical domain/projection 唯一见 Catalog；Ed25519 必须直接验证 `reauthorization_signature_payload` 的 domain+NUL+canonical bytes，不能以 digest 代替签名。durable_approval_record/configured_policy 必须通过受信外部证据明确批准完整 unsigned reauthorization payload（包括 exact plan/package、previous pointer、CAS、reason）；仅对 intent 的旧批准不够。证据使用 authority-evidence.schema.json，交叉验证 issuer/root/policy/key/method/epochs/digest/有效期/当前撤销 snapshot，拒绝自签未知 issuer、坏签名、坏证据或过期 fresh authority。fresh authority 与 reauthorization 两者真实性均必验，有效期取交集，credential/revocation epochs 必须等于当前可信 authority store。raw secrets 永不持久化。

expected_guard_digest 也是 reauthorization 的 required 签名字段，绑定消费前完整 guard（包括 predecessor hash 与 consumed pointer），与 expected_guard_revision/state/commit_started 一起在 R3 重读比较。approved reason 描述当前使用的原授权或最后 consumed fresh authority 的实际失效事实；不得引用一个无关旧授权的失效来刷新仍在使用的另一份授权。

R2：完成预算 accounting 后 create-if-absent durable publish fresh authority，然后 `transactions/<operation_id>/resolutions/<resolution_id>/reauthorizations/<reauthorization_id>.json`，reopen 验证 schema/canonical bytes/self digest/证据链；ID 由外部授权稳定选择。相同 ID + 完整 canonical bytes/digest 为只读 replay（包括首次 published_at）；异 payload/digest 为 idempotency_conflict，零覆盖。此记录为 immutable authorization audit metadata，受 operation reservation、同锁 namespace publication/lookup completeness 与 retention 规则约束；不是新 formal operation、plan、package 或 resolution activation point。

R3（唯一消费点）：同一 task state lock 内先 direct terminal lookup，再重读 current guard + artifacts + fresh authority/evidence/credential/revocation + workspace/effect/每项 current-before 或 approved-after；比较 §2 完整 fresh CAS（含 state/commit_started/previous pointer/guard_digest）与 expected tuple。reason 必须与当前有效授权的 expiry/revocation/credential epoch 失效事实相符；其他失效原因不得用本协议绕过。成功仅 CAS guard consumed_reauthorization_digest=本 record digest、revision+1，保持 state、commit_started、operation/epoch/resolution、intent/manifest、active_plan_digest、active_package_digest 全部不变，写入 §1.2 history。消费本身零 business writes。stale CAS 返回 transaction_guard_changed；bad authority/evidence 返回 authority_evidence_invalid；plan/package/lineage 替换或未知 target 保持 needs_review，零消费/业务写。随后按 §1.1 的同 resolution 恢复边 fresh CAS 到 resolution_prepared 或 resolution_committing；每次业务继续及 terminal publication 再检查当前有效授权。重新失效可按 previous pointer 再授权，不能复活旧 credential 或自动扩大权限。

R4 crash/replay：fresh authority 前、authority 后/record 前、record 后/CAS 前中断，同 ID 重试只恢复相同 immutable 前缀；未消费记录无执行权限。若 A 未消费而其 fresh authority 随后失效，新的外部批准可按 R1/R2 以不同 reauthorization ID 发布 B，基于未变的 expected predecessor/revision 按 R3 fresh validation 消费 B；其 content-addressed guard proposal 不与 A 抢占 revision，不修改 A 的批准或 payload。CAS 后响应丢失以 exact guard-history consumed pointer 识别成功（即使 guard revision 后来前进）；record 已在该链中则只读返回 already_consumed，不再次要求 expected revision 等于当前，不重复 CAS、business write 或历史计数。另一个 record 用同 expected predecessor/revision 竞争只允许一个消费；输者 stale/conflict，不能接到赢家后绕过新批准。snapshot 已预写但 guard 未更新时只按 §1.2 同前驱 fresh CAS 恢复。无 matching guard 或遇 successor，禁止消费；terminal 已存在只读 receipt replay。

R5 terminal/audit：terminal receipt 保留 resolution_authority_digest=原 activation authority；另写 resolution_package_digest=原 immutable package、resolution_reauthorization_digests=从 previous pointer 链展开的已消费顺序 digest 数组（无重复）、effective_resolution_authority_digest=最后 consumed record 的 fresh_authority_digest，无 reauthorization 时为原 authority。original receipt 的 package/effective authority 均 null、数组为空。三个字段进入 canonical_result_digest 和 receipt_digest；receipt 发布前同锁校验完整 audit 链、guard history、有效最新 authority 和原 plan/package/intent/manifest。未消费记录绝不能进入 receipt。receipt durable 后任何 auth expiry/revocation/响应丢失只影响当前权限，不改变历史 result，不重开 original，不重做业务；audit summaries/history/authority/reauthorization 不得被 heavy-blob GC 删除。

## 5. Unified Effect Gate

Gate 只评估 proposed_state：

- unresolved effect=0：允许。
- 有 durable external effect：只有 effect contract 的 allowed_proposed_states 显式包含目标 waiting_external 或 reconciling，且 external identity/责任归属完整、无依赖旧 owner heartbeat 的 local writer、无 unknown terminality，才允许。
- 其他情况：blocked_by_effect 或 needs_review，禁止借 resolution 绕过。

Effect Gate 的输入必须是可验证的 effect-contract.schema.json + effect-snapshot.schema.json。snapshot.effect_contract_digest 必须指向本次验证的 contract；contract.allowed_proposed_states 是唯一可授权 waiting_external/reconciling 的集合。external identity、responsibility、local_writer_live、terminality 任一 unknown 或与 contract 要求不符即 blocked_by_effect/needs_review，禁止仅凭一个 opaque digest 判定 Gate 通过。

v1 的 effect-snapshot 是“完整 journal 覆盖证明 + 至多一个 unresolved effect 的摘要”，不是从 journal 任取一条 observation。producer 必须在同一个 fresh observation boundary 读取完整 durable effect journal，并按 effect_id 的 Unicode scalar 顺序构造 canonical projection；每个 entry 精确包含 effect_id、effect_contract_digest、status、external_identity、responsibility、local_writer_live、terminality。effect_journal_digest = SHA-256("acf.finalize.effect-journal.v1" || NUL || canonical({"schema_version":"acf.continuation.effect-journal-projection.v1","journal_revision":R,"entries":[...]}))。effect_id 必须唯一；journal 不可完整读取、revision 不确定、条目超过 256 或 projection 中任一字段未知/损坏时固定 blocked_by_effect，不能截断、抽样或把 unknown 当 absent。

unresolved 的唯一判定为 status != none && terminality != terminal；unknown terminality 因此仍属于 unresolved。effect_journal_entry_count 必须等于完整 projection entries 数，unresolved_effect_count 必须等于完整 projection 中 unresolved entry 数，covered_effect_ids 必须逐项、按同一顺序等于完整 unresolved effect_id 集合。v1 明确只支持 unresolved_effect_count=0 或 1；大于 1 即 blocked_by_effect，即使多个 contract 分别允许相同 proposed state 也不得合并授权。count=0 时 snapshot 的 effect_id/contract/external identity 为 null、status/responsibility/terminality 为 none；count=1 时其摘要字段必须逐字段等于唯一 unresolved entry，并验证该 entry 的 exact effect contract。这样在 journal A 中加入 prepared effect B、改变任一 contract/identity/responsibility/terminality 或发生 journal revision drift 都必须改变覆盖证明或使 Gate 拒绝，不能保持旧 snapshot 合法。

Effect Gate 在任何 candidate/package publication 前执行一次，并在所有 original/resolution canonical after-image 已确定、terminal publication 前对实际最终 proposed_state.status 和 fresh 完整 journal 再执行一次。第二次 observation 必须重新计算 journal revision/digest/count/unresolved set；与用于 plan 的 snapshot 不一致时不得沿用旧 Gate 结论，进入 blocked_by_effect/needs_review。不得先对 waiting_external 通过 Gate 后再静默把最终 state 改成 reconciling，反之亦然。

released_to_reconciling 是 committed domain outcome，但 wrapper MUST NOT 将其当作 normal handoff；下一 wake 必须进入 WIP/reconcile responsibility。

## 6. Request / Operation / Lookup

Authority Plan §27.1 的外部请求先验证 finalize-request-wire.schema.json，再在 caller 首次 dispatch 前确定性 normalize 为 durable request-payload：expected_lease_id→lease_id、expected_generation→generation，并从当前已选 task authority 填充 task_instance_id/task_id；client_request_id、expected_head、mode 与完整 checkpoint 原样进入 normalized payload。wire checkpoint 精确采用 §27.1 的原始字段形状，不要求也不接受嵌套 schema_version；normalize 时才注入固定 `checkpoint.schema_version=acf.continuation.checkpoint-payload.v1`，随后 normalized checkpoint 必须通过 checkpoint-payload.schema.json。wire request 与 normalized payload 都禁止 caller 提供 target_disposition；released_to_running_handoff / released_to_reconciling 只能由后续 fresh state、Effect Gate 与 resolution 协议决定，不能由 caller 直接选择。normalize 失败零 durable request、零 formal operation。

normalize 成功后原子持久 caller-request envelope，其 schema_version 固定为 acf.continuation.caller-request-envelope.v1，payload 必须满足 request-payload.schema.json。payload 精确字段/domain/exclusion 在 Catalog Closure JSON 清单；canonical_request_bytes_b64 解码必须逐字节等于 payload 的 canonical bytes。envelope 的 scope/operation ID/locator/timestamp 不参与 request_digest；服务端同锁重算 request_digest、scope_id、operation_id 与 typed identity，任一 mismatch=request_invalid/identity_conflict，零 formal operation。相同 client_request_id+digest resume/replay，异 digest=idempotency_conflict；不能只比较 envelope 自报摘要。

`client_request_id` 的比较 namespace 固定为 **同一 task_instance_id 全生命周期**，不按 lease/generation/finalize_scope 分片。其 durable binding 就是 caller-request envelope 本身：`request_file_locator` 必须确定性等于 task runtime root 下 `continuation/requests/<client_request_id>.json`，不得包含 lease_id、generation、finalize_scope_id 或 operation_id。任何 operation exact lookup、blocking gate 后 candidate publication 或 formal operation 创建之前，必须在同一个 task state lock 内先 direct lookup 该 task-instance-wide locator；禁止通过新 scope 的 operation_id 路径来替代 request-ID 查重。

该 locator 使用 create-if-absent + reopen/hash 验证：不存在时只允许写入本次完整 envelope 并 reopen 验证；已存在时先重算已有 payload/request_digest/scope/operation identity。existing 与 incoming 的 task_instance_id/client_request_id/request_digest/canonical bytes/finalize_scope_id/operation_id 全部相同才是同一 logical attempt 的 resume/replay；任一 digest/canonical payload 不同固定 `idempotency_conflict`，零新 formal operation、零 business write。尤其 lease_id 或 generation 改变会改变 request_digest，即使新的 operation_id exact path 不存在，也必须先在 task-instance-wide request locator 命中旧 binding 并 conflict。existing record 无法完整读取、canonical bytes/digest 不自洽、locator identity 不匹配或 create/reopen 结果不确定时 fail closed 为 request_invalid/operation_lookup_incomplete，不得把 unknown 当 absent。caller-request envelope 在 task_instance 仍可能接受任何 finalize 时禁止 GC/删除；`caller_request_retention_seconds` 是 task_instance 永久 non-runnable/archived 后的**最小**保留时间，不是活动期 binding 的最大寿命。正式 operation 是否存在仍只由 candidate marker 证明；“request 已绑定但 candidate 尚未发布”的 crash prefix 仅允许同 digest/same scope 恢复同一 deterministic operation，不得生成第二 operation。

v2 此合同仅 mode=handoff。normalized payload 必须内嵌 checkpoint-payload.schema.json 的完整 typed checkpoint：status、stage、next_action、completed、constraints、supersede_constraints、evidence_refs、open_questions、resolve_open_questions、plan_refs、verification 全字段参加同一个 request_digest。status/stage/next_action 的 null 表示保留 current state；所有列表字段必须显式提供，空列表表示本次无追加/退休。列表是有序、去重、有界的追加/精确退休输入；retire constraint/open question 必须在本 checkpoint 的 evidence_refs 中提供证据，否则拒绝。caller 在同一 handoff 中将该输入确定性应用到内存 proposed_state，先精确验证 retirement，再执行 Effect Gate、write-set 与 plan 推导；不得调用独立旧 checkpoint，也不得先持久化 checkpoint。payload 缺字段、额外字段、重复列表项、未知 status、秘密内容或错误 retirement 均 request_invalid/preflight_rejected、formal operation=0、canonical write=0。旧 CLI checkpoint 保持旧语义，不由 v2 重解释。

v2 handoff 的非 null checkpoint.status 只接受 running | waiting_external | reconciling；wire 与 durable checkpoint schema 对 ready/blocked_human/paused/done 直接拒绝。status=null 先从 current state 解析 effective checkpoint status；若解析结果不在这三个值中，blocking preflight 返回 preflight_rejected，formal operation=0、canonical business write=0。effective status 一旦进入 original plan 就是最终 task state status，不允许在 Effect Gate 后被 wrapper、plan builder 或 terminal publication 隐式重写。

original handoff 的最终映射唯一如下：

| effective checkpoint / final state.status | final Effect Gate | last_run / terminal receipt domain_outcome | public wrapper |
|---|---|---|---|
| running | fresh unresolved_effect_count 必须为 0 | released_to_running_handoff | exit=0，routing=normal_handoff，review_required=false |
| waiting_external | fresh unresolved_effect_count 必须为 1，且 sole contract 显式允许 waiting_external | released_to_reconciling | exit=4，routing=reconcile，review_required=true |
| reconciling | unresolved=0 可通过；unresolved=1 时 sole contract 必须显式允许 reconciling | released_to_reconciling | exit=4，routing=reconcile，review_required=true |

三种 committed handoff 都要求 final canonical after-images 与该 exact state 一致、lease.json absent，并让 last_run.json 记录同一 task_instance/lease/generation 与上表 domain_outcome。released_to_reconciling 是“本次业务 handoff 已提交但仍有 WIP/reconcile responsibility”的 terminal domain，不声称 final state 必然名为 reconciling；waiting_external 因此允许保留其精确 final status，但 wrapper 仍不得报告 normal success。terminal receipt、operation-result.historical_result 与 last_run outcome 必须三方一致。final Effect Gate 必须针对上表 exact final state 重跑；若第二次 Gate 不通过，不得发布 committed receipt。

finalize_scope_id 与 operation_id 严格沿用 Catalog typed canonical projections/golden vectors，不字符串拼接。scope projection 精确包含 task_instance_id/lease_id/generation 与固定 `kind=finalize-handoff`；operation_id 独立包含 client_request_id，不含该 kind。预计算 operation_id/locator 不证明已发布 formal operation。Formal operation 仅在 blocking gates 全通过且完整 candidate marker durable 后存在。direct lookup 使用 deterministic exact path，不依赖 index；合法 immutable receipt 的历史业务结果可读，不授予当前写权限。

### 6.1 Durable lookup authority 与 namespace publication

lookup-authority.schema.json 位于 R/lookup-authority.json，专用于 receipts/candidates/guard 的历史 completeness，不是 resolution authority。identity={task_instance_id,authority_epoch}；初始 epoch=1、authority_revision=0、record_revision=1、state=clean、pending=null。在 state lock 下 create-if-absent，只在 v2 namespace 被验证为空时初始化（migration 的 protocol completeness 包含它）；若存在 v2 artifact 却丢失 authority，不得重置为零，进入 needs_review，返回 operation_lookup_incomplete。已有 record 必须 identity/schema/digest 验证，不覆写。epoch 不自动轮换；授权离线轮换必须保留 namespace 和非回退 revision，epoch+1、record_revision+1，使旧 index 无效。无法证明旧值则 review，禁止新 epoch 掩盖丢失历史。

每次 candidate/guard/receipt create/update/delete 都在同一 state lock 内串行执行以下序列：
- fresh 比较 task_instance_id/authority_epoch/authority_revision/record_revision/state/record_digest，必须 clean；重算 digest。
- stage 完整新 record bytes（delete 不 stage），生成 pending={operation_id,namespace,action,record_locator,expected_record_digest,new_record_digest,staged_record_locator}。create expected=null，update/delete expected 为当前 verified digest；locator 必须是 exact own namespace path。pending 在业务 mutation/marker 前必须 durable。
- CAS authority 为 publishing：authority_revision 精确+1，record_revision+1，pending intent durable；这先使所有旧 index watermark 落后，再 publish/remove authoritative artifact。
- fresh 验 expected artifact，create-if-absent/update CAS/delete exact matching own identity；reopen 校验 new record digest/schema。最后 CAS authority clean、pending=null、record_revision+1，authority_revision 保留此次值。不得跳过 pending 或在干净 record 中先发布 artifact。
- crash/publishing prefix：只允许 same-identity recovery 同锁验证 pending 和实际 artifact。已等于 new digest/absence 时零 artifact 写完成 clean；仍 expected 时 fresh 验证后执行批准的同一发布，或对 §6.1.1 证明未消费的 guard update 取消 pending。首次 guard/create 必须先同锁重读 guard-publication；cancelled fence 禁止补建 guard，只能按 §3.2 的已消费批准清理 exact pending 并终结；无 fence 时独立外部取消也必须先通过 §3.2 fresh proof，不能直接套用 update cancellation。任何 third digest、missing staged bytes 或 identity conflict → needs_review，不自动 clear/reset。receipt digest 相同只读 replay、异 digest 拒绝；每个 distinct 实际 guard revision/clear 都推进 authority revision。
- status/find/diagnose 不恢复、不写 authority。遇 publishing/needs_review/missing/invalid authority，absence 一律 operation_lookup_incomplete；已验证 exact 历史 receipt 可保留结果，但不能证明其他 range complete、盲目 retry 或授予权限。

query 在 state lock 内取得 verified clean authority snapshot（task_instance/epoch/authority_revision + snapshot_digest），执行 direct receipt→candidate/guard，再验证可选 index。index complete 只在 epoch/task 相同、coverage_through_authority_revision **等于** fresh snapshot revision、coverage_snapshot_digest 重算且完整覆盖 bounded receipts+candidate+guard 集时证明 absence；watermark 小于或大于 snapshot、未知 record、遗漏 namespace、pending publication 均 operation_lookup_incomplete，不得 not-found。

receipt-index 的 covered_path_start/end 固定为 virtual operation key operations/<lowercase64hex-operation-id> 的闭区间，不是仅 receipts 的物理路径区间；每个 key 同时覆盖该 operation 的 candidate/guard/receipt 三个 namespace。range 内的 known-authoritative record set 必须完整进入 entries，entry_count/digest 从实际验证的 records 得出；同一 operation 可同时有 candidate、guard、receipt，不能相互代替。请求 key 不在区间时不使用该 shard 证明 absence。task identity、namespace/record identity/digest 任一不可证明，则 shard partial；区间边界排序按 ASCII virtual key。

index repair：state lock 下捕获 clean snapshot，释放后 rebuild；独立 index lock 下发布带 snapshot 的 cache 后释放，再取得 state lock fresh compare。改变时该结果视为 partial、丢弃 complete 结论；读者自己总验证 clean snapshot/watermark/digest，不能只信 repair 的 success。禁止同时持 state/index lock。仅显式 repair/recovery 允许 mutation；cache/GC 不生成新的历史 authority identity。

### 6.1.1 Unconsumed pending guard proposal cancellation

本节只允许显式 v2 recovery 在同一 task state lock 下结束未消费的 `namespace=guard/action=update` pending。不是 operation abort、guard rollback 或 resolution reauthorization；不要求重新取得已失效 A 的执行批准，也不授权 B。lookup-authority 的 `last_guard_cancellation` 初始为 null；所有普通 namespace publication、completion 和 epoch rotation 保留该 pointer，后续取消仅追加链，不覆盖历史。schema 与精确投影见 Catalog。

C0 先验证 current lookup-authority identity/schema/record_digest，比较 fresh task_instance_id/authority_epoch/authority_revision/record_revision/state/pending/last_guard_cancellation/record_digest 完整 CAS；必须是同一 `publishing` pending A。重读 staged proposal 与其原批准/reauthorization audit、expected predecessor、live guard 和 direct receipt；验证 proposal locator 为 §1.2 的 content-addressed path、pending operation/expected/new digest 与真实记录相符、next revision 精确+1、previous_guard_digest 指向 expected predecessor、identity/plan/单调位与原批准一致。任何 missing/invalid artifact、successor、third digest、stale tuple、terminal receipt 或不能证明 lineage 时保持现场，零 cancellation/guard/business writes，转专用 review/terminal recovery，不猜测未消费。

C1 若 live guard 完整 canonical bytes 已等于 A（pending.new_record_digest），只 resume publication completion：零 guard/business writes，将 authority durable clean/pending=null，record_revision+1，authority_revision 保持；即使 A authority 已 expiry/revoked/credential rotated，也不得取消、回退 A consumed pointer 或撤销历史消费。后续业务继续仍需 fresh authority。否则必须证明 live guard 完整 canonical bytes 与 expected predecessor 相同（含 §2 full CAS、guard_digest、commit_started/at 与 consumed pointer）、live consumed history 未包含 A new guard digest/reauthorization；仅看 state label、guard absence 或目录中的 A 不能作为未消费证明。

C2 从当前可信 authority/credential store fresh 验证 A 的实际失效原因，只接受 `authority_expired`、`authority_revoked`、`credential_epoch_changed`，绑定 A 所用批准/credential；unknown issuer、bad signature、未知 reason 或仍有效批准不适用此取消协议。取消是恢复 metadata 的窄权限，不依赖失效 credential 获得业务权限。guard update 进入 publishing 前，MUST 按既有 reservation/storage 规则预留一份取消 audit 的 metadata headroom；取消使用该已计费预算，不得以 lookup-authority 先 clean 为分配前提。create-if-absent durable 写入 `guard-proposal-cancellation.schema.json` 的 `transactions/<operation_id>/guard-cancellations/<source_authority_digest>.json` 并 reopen 校验；locator 由不可变 source pending record digest 稳定决定，record 的 cancellation_digest 独立计算。记录完整 pending、source authority revision/record revision/digest、expected guard、reason 与 previous_cancellation pointer；A proposal、原 authority/reauthorization 和 audit 保留，不改写、不删除、不纳入 consumed guard history/receipt audit。同 source 重试先读该固定 locator，验证完整 identity/payload/self digest，保留首次 reason/published_at/完整 bytes，并 fresh 验证记录中的失效事实仍成立；不因新 timestamp 生成另一份 audit。相同 bytes 只读复用，冲突拒绝。

C3（唯一取消生效点）在同锁重验 C0/C1 predecessor proof 后，CAS lookup-authority 为 `state=clean,pending=null,last_guard_cancellation={record_locator,record_digest=cancellation_digest}`，record_revision 精确+1，authority_revision 保持 publishing 时已递增的值，task/epoch 不变；重算并 durable replace/reopen record_digest。不修改 authoritative guard、business targets、operation identity、计数或 reservation ownership。不可回退 authority_revision；旧 index watermark 仍失效，clean 不自动宣称 index complete。audit durable 而 C3 前中断只有 cancellation intent，无取消成功或执行权限。若重读发现 live=A，必须改走 C1 completion，保留未消费 cancellation intent但不得接入取消链。

C4 response-loss/idempotent replay：audit 前/后、C3 replace 前/后中断，恢复先以 live lookup-authority 的 last_guard_cancellation→previous_cancellation 链查找 exact source tuple/pending/digest。已在该链中则只读返回 `already_cancelled`，即使 B 后来发布或再有取消，也不再比较旧 expected current revision、不再次推进 authority、不触碰 guard。未在链中且仍同 publishing A 仅按 C0–C3 fresh proof 完成；current clean 由 A completion 得来只能 replay completion，不能补造取消。source identity/payload 冲突、缺失链或其他 pending 一律拒绝。回溯遵守既有 bounded scan budget，超预算必须 incomplete，不能当未取消而再次 CAS。status/find/diagnose 仍只读，不执行 C0–C3。

C3 durable clean 后，B 通过普通 §6.1 fresh clean CAS 开始新 publication：authority_revision 精确+1、record_revision+1，保留取消 pointer，并按 §4.1 的最新 authority/credential/Effect/workspace/plan 全部重新验证；A 的失效原因或取消记录不替代 B 的批准。所有 clean snapshot 使用者（query/repair/recovery/新 publication）须验证非 null cancellation head 的 exact locator/digest/schema、已消费链与 source bindings；缺失/损坏/超预算仍 incomplete/fail closed，不重置 pointer。B live guard CAS 后完成 clean，record_revision 再+1。取消 metadata 不证明新的 formal operation、不增加 consumed guard revision；B 正常消费才推进 guard。取消链及 A summaries/audit 受原 retention 保护，不由 heavy-blob GC 删除。

## 7. Terminal Receipt and Post-Terminal Recovery

Receipt MUST create-if-absent。已有相同 receipt digest = replay；不同 digest = fail closed。

Receipt durable 后禁止重做业务 canonical write-set。own guard 清除前必须已经持久化 cleanup/handoff intent。Owner-auth abort、pre-guard abandon、restore_original_before resolution abort 均须 durable 记录 cleanup/index/handoff=`not_required` 或精确责任终态，再清除 exact own guard；保留原 owner-context、不撤销或转移 owner，也不得回收 successor 身份。以下责任可单独恢复：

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

### 8.1 Reservation publication、terminal 与 GC

reservation identity={task_instance_id,reservation_id,client_request_id,lease_id,generation,operation_id}，record revision 单调；ledger entry 同时绑定 exact reservation_digest/revision/identity。有效费用为 reserved_bytes + resolution_extra_bytes，held_total_bytes 必须等于全部 held/operation_owned/reclaimable entries 费用之和，released 不占预算但 tombstone 保留，ID 不复用。publishing/needs_review ledger 时禁止分配或宣称可用 capacity；pending deletion 仍全额计费。

ledger 首次在 state lock 下 create-if-absent，task identity 已验证、reservation/candidate/guard namespace 确认无 orphan，fresh 同 volume free-space measurement 可重验；初始 ledger_revision=0、accounting_state=clean、pending_transition=null、entries=[]、held_total_bytes=0，重算 ledger_digest。存在任何 artifacts 而 ledger 丢失/不可读时，不得初始化空账本或只信 measured_free_bytes，冻结新分配并按下述 recovery 进入 review；status 不隐式重建。

pair publication 在 state lock 内 fresh compare ledger_revision/ledger_digest/accounting_state 与 expected reservation_revision/digest/identity；先 CAS ledger publishing、revision+1、pending_transition 包含 desired typed reservation，entries/total 保持旧已计费值；再 create/CAS reservation revision+1（首次1）并重算 reservation_digest；重读验证后 CAS ledger clean、revision+1、pending=null，安装对应 entry 与重算 total。clean ledger 是容量 linearization point；任何未知 third record/不等费用进入 needs_review，不能靠 finally rollback 或忽略 entry 恢复。ledger publishing 的 recovery 仅 same identity：reservation=expected 则按 desired 写；=desired 则只补 ledger；其他值拒绝，缺失不等于 free space。

| reservation prefix | legal recovery / accounting |
|---|---|
| held；无 candidate/guard | 保持计费；仅证明旧 lease/generation 无写权限且无 matching artifacts/未被接管，才 reclaimable |
| operation_owned；candidate marker 尚未 publish | ownership+budget 必须在 marker 前 durable；无 candidate 且旧 writer 已失权可 reclaimable；writer 仍合法不得回收 |
| matching candidate/guard；ledger/reservation 有 pending pair | fail closed 普通写；同 identity 补完 owned/pair，不得重算为 held 或零费用 |
| nonterminal candidate/guard present | operation_owned，禁止 reclaim/GC；resolution extra 在其 candidate 前完成 pair accounting |
| matching terminal receipt；exact own guard still present | reservation 保持 operation_owned/gc_state=none；clean ledger entry 继续全额计入 reserved_bytes + resolution_extra_bytes；该 pair 是 durable future-GC responsibility record，只允许清除该 own guard；此时仍不得 reclaim/GC/release |
| matching terminal receipt；own guard absent；cleanup/index/handoff 未 terminal 或仍依赖 blob | 保持 operation_owned 与全额费用；只恢复责任，零 business writes |
| terminal + own guard absent + cleanup/index/handoff terminal + retention elapsed + immutable summaries 足够 | CAS operation_owned→reclaimable，先 durable gc_state=deleting + exact gc_manifest/digest，再删 named heavy blobs，仍全额计费 |
| reclaimable；partial blob deletion | 按 durable manifest 验证同 identity，继续删除；禁止释放/缩预算或删除 summary/receipt/business target |
| reclaimable；所有 named blobs verified absent | CAS gc_state=complete；再 pair 发布 released tombstone 并从 ledger 移除 entry，费用才归零 |

GC eligibility 不依赖 live PID/finally；held orphan 也须先 gc_state=deleting 清 staging（空 manifest 仍有批准 digest）、verified complete 再 released。manifest 仅 exact own heavy blob locators，immutable package/plan/authority/receipt/cleanup/lookup summaries、caller identity 不删；若有未知/第三态或 successor binding 保留费用和现场进入 review。terminal release 不得重跑 legacy migration 或 canonical write-set。空 ledger 不证明 orphan reservation/marker 不存在：startup/recovery 必须 bounded 对照 reservations/candidate/guard/retained receipt，任何 orphan/pending/费用差异 fail closed；超过64仍按既有 scan limit。

resolution staging 新增空间先 pair CAS resolution_extra_bytes，再 publish resolution candidate；失败/崩溃也按同 identity 上表 accounting，不能重复扣费或漏算。

recovery progress 不依赖 OS lock FIFO：只要 task 存在 guard 或 unresolved transaction，普通 finalize/configure mutation 在取得 state lock 后必须立即返回 transaction_restricted，不得继续争抢下一轮 state-lock work；recover/review/resolve lane 是唯一允许推进该 transaction 的 writer lane。单次 lock wait 仍以 5000ms bounded deadline 返回 state_busy。

## 9. Migration v1→v2

States：none（无 intent，不是持久 state）→needs_recovery（正常未完成 staging）→prepared→activating→enabled；needs_review 是证据冲突/不可证明的阻断状态。needs_recovery 既可表示正常早期前缀，也可表示异常后可恢复的同 identity staging，不新增 preparing。

M0：state lock 内 fresh gate：无 active lease/transaction/unresolved effect，workspace/storage/legacy gate 通过。

M1：v1 尚有效时按固定前缀 durable 发布：intent_published → task_identity_published → protocol_dirs_published → source_snapshot_published → config_staged → control_staged → receipt_staged → prepared。前七个前缀正常 state 均为 needs_recovery；只有全部 typed staging artifacts 重读验证后 state=prepared/staging_prefix=prepared。source snapshot 必须以 create-if-absent durable publish 到 task-local `migration/source-control.json`，逐字段保存完整 exact typed control-v1；source `generation` 可缺省（仅旧 init 尚未 claim），不得在 snapshot 内补写，runtime mapping 明确将缺省映为 v2 `preserved_generation=0`。显式 generation 必须为非负 integer 并原值映射到 v2 control；timing_profile=legacy 也必须原值保留。其后 mapping-v1 纯函数 create-if-absent 发布 17 个 semantic config 字段到 `config-v2.json`，config_state=staged/revision=1；另将 runtime generation 按 mapping descriptor 写入 control-v2.preserved_generation。两个 locator 若不存在，使用 exclusive create 写入完整 canonical bytes，durable flush 后重读并校验 schema/identity/locator/projection/self-digest，再推进 intent prefix；若已存在，只能在完整 canonical bytes、同 migration/task identity、locator、projection 与 digest 全匹配时只读复用原 bytes，任何不同内容、坏 digest、异 identity 或 config 已 enabled/revision≠1 均进入 needs_review、零覆盖、零 prefix 推进。每个前缀复用同一 task_instance_id/migration_id，并固定 source/config/mapping/locator/legacy digests。needs_review 可保留任一最后已验证前缀，但不得自动推进。

这里的 exact typed control-v1 是 **raw snapshot**：保留磁盘上原始字段存在性与值，不把 loader 默认值补回 snapshot。合法旧 control 可缺省 work_selection_mode、heartbeat_interval_minutes、stale_after_minutes、timing_profile 与 generation。mapping-v1 的 versioned default_rules 再从 raw snapshot 计算 effective config：缺失 work_selection_mode→mission_wide；缺失 heartbeat→min(10,max(1,renew_interval_minutes//2))；缺失 stale_after→renew_interval_minutes。mapping descriptor 中既有 normalization token strip_surrounding_whitespace 在 v1 合同里的精确定义就是复现 loader 的 str(value or "").strip()：raw value 缺失/null/false/integer 0/空 array/空 object/空 string 都先归一为 empty；string 使用冻结的 Python str.strip whitespace 集 U+0009..000D、U+001C..0020、U+0085、U+00A0、U+1680、U+2000..200A、U+2028、U+2029、U+202F、U+205F、U+3000 去除首尾字符；default_rules 中 absent_null_or_blank 的 blank 明确定义为该 normalization 结果为空。归一后非空只接受 standard/long-running/custom/legacy，config-v2 使用归一后的 profile，归一后为空则按 effective 五项 timing 匹配 standard(60,120,30,10,30) 或 long-running(60,180,45,10,25)，否则 legacy。raw snapshot 始终保留原值，因此 false 或 U+001C 包裹的 standard 不会被预先改写；truthy 非 string 与裁剪后的未知 string 仍按 v1 loader 拒绝。source_control/source_snapshot digests 绑定 raw snapshot；source_config_projection_digest 与 config-v2 绑定 normalization 后的 effective 17-field projection。generation 的缺省 0 仍只存在于 runtime mapping target。

| staging_prefix | 正常 migration.state | source_snapshot_digest | target_config_digest | staged_control_digest | staged_receipt_digest | receipt_digest / authority |
|---|---|---|---|---|---|---|
| intent_published | needs_recovery | null | null | null | null | null；v1 |
| task_identity_published | needs_recovery | null | null | null | null | null；v1 |
| protocol_dirs_published | needs_recovery | null | null | null | null | null；v1 |
| source_snapshot_published | needs_recovery | verified digest | null | null | null | null；v1 |
| config_staged | needs_recovery | verified digest | verified digest | null | null | null；v1 |
| control_staged | needs_recovery | verified digest | verified digest | verified digest | null | null；v1 |
| receipt_staged | needs_recovery | verified digest | verified digest | verified digest | verified digest | null；v1 |
| prepared | prepared | verified digest | verified digest | verified digest | verified digest | null；v1 |

前缀只代表 durable marker 之前已完成并重读验证的 artifact。无 marker 的临时文件不提升前缀。任一 early prefix 配 prepared/activating/enabled 均非法；early prefix 配 needs_review 只作阻断记录。M1 recovery 必须 fresh 比较当前 v1 source digest 与 intent；若 source snapshot/config 文件缺失，仅当当前 v1 仍与 intent 的 source_control_digest/source_config_projection_digest 精确匹配时，才可同 identity 通过 create-if-absent 确定性重建并重读验证。任何已存在但损坏、digest 错误、identity 不同或内容 drift 的 immutable artifact 都进入 needs_review，零覆盖；不能将“损坏”当作可替换文件。v1 drift 或无法证明原始字节时进入 needs_review，绝不以当前配置静默覆盖旧 mapping。所有前缀更新同 state lock 下 CAS intent 的 migration_id/task_instance_id/state/staging_prefix/revision/record_digest，成功 revision 精确 +1，重算 record_digest；不重建身份。

M2：在同一个 state lock 临界区内重新读取当前 v1 control，并与 durable typed snapshot 的完整 canonical bytes、source_control_digest、source_config_projection_digest、17 个 mapping-v1 config 输出及 runtime generation mapping 逐字段比较；config-v2 必须仍在 `config-v2.json`、identity/digests/17 个 semantic values 全匹配、state=staged/revision=1。任何 drift、missing/corrupt/omitted target field 都转 needs_review 并在替换 control 前零 activation 写。随后重新检查 no-active-lease/no-unresolved-transaction、legacy writer matrix 与已启动 subprocess barrier，再原子 replace control-v2：state=activating、preserved_generation=source generation 或显式 default 0、receipt=null、snapshot/config exact locator+digest、revision=1。随后同锁 CAS intent prepared→activating、revision+1。两次写之间中断时 control activating + intent prepared 是可恢复发布前缀；M3 只读取 durable source snapshot/config authority，禁止再读已替换的 v1 control 或重跑映射。

M2 的比较分成两层且缺一不可：先比较当前 raw v1 control 与 immutable raw snapshot 的字段存在性/value/canonical digest；再用与 snapshot 绑定的同一 mapping-v1/default_rules 重算 effective 17-field projection、source_config_projection_digest、target config digest 与 generation mapping。raw source 相同但 default normalization 或 mapping descriptor 不同仍是 drift，禁止替换 control。M2 后恢复只读取 durable raw snapshot + effective config，不重新读取已替换的 v1 control。

M3：同一 state lock 内 fresh compare/CAS control、intent、config、snapshot、receipt 与 protocol evidence。M2 replacement 与 intent CAS 之间若中断，先将 intent prepared→activating、revision+1；再仅以 durable source snapshot/config 验证映射。随后 create-if-absent 发布 immutable migration receipt；先绑定 intent.receipt_digest=D，再 CAS config staged/revision=1→enabled/revision=2，然后 CAS control activating→enabled/revision=2，最后 CAS intent enabled。每次实际 record update revision 精确 +1 并重算 record_digest；已经 matching 的 receipt/config/control/intent 只读重用，不重复写。prepared→activating、receipt publish、intent bind、config enabled、control enabled 后的每个中断前缀都由 §9.3 同 identity 恢复；v1 control 已替换或缺失时不影响 recoverability，不允许用锁外旧 snapshot 无条件写 enabled。

already_enabled 仅在 control enabled + matching task instance + complete protocol + matching receipt + no recovery marker 全部满足时返回。任何半迁移复用同一 identity；未知第三态进入 review。

Legacy matrix MUST 覆盖 claim/recover/checkpoint/release/heartbeat/renew/progress/effect prepare/update/workspace/coordination/pause/resume/directive/owner migration，以及 configure、init/create/reset（含 `continuation init --force`）、status 中具有 refresh 副作用的路径、execution run。任一入口未定义副作用前 fail-closed fence 则 Gate B0 合同失败；实际 binary 未证明该 fence 则 Phase B activation 失败。

### 9.1 Migration recovery truth table

| durable observation | required interpretation / action |
|---|---|
| v1 control；无 migration intent | none；允许从 M0 开始 |
| v1 control；任一七个早期 M1 prefix | 正常 state=needs_recovery；验证最后 durable marker 与该 prefix 所需的 source/config/control/receipt artifacts，从同 migration_id/task_instance_id 继续；needs_review 不自动推进 |
| v1 control；source snapshot/config 缺失，当前 v1 digest 仍匹配 intent | needs_recovery；同 identity create-if-absent 确定性重建 missing artifact 并重读验证；不匹配或无法证明则 needs_review、零 M2 |
| v1 control；source snapshot/config 已存在但 corrupt、异 identity 或 content drift | needs_review；immutable conflict，零覆盖、零 M2 |
| v1 control；prepared intent；任一已存在的 immutable staged artifact corrupt 或 digest mismatch | needs_review；零覆盖、零 M2；不得按 missing artifact 重建或生成新 identity |
| v1 control；prepared intent；source snapshot/config/staged control/receipt 完整 | prepared；复用同一 migration_id/task_instance_id，fresh gate 后执行 M2 |
| v1 control；prepared intent；配置已 drift、mapping 字段遗漏或 artifact digest 不匹配 | needs_review；不替换 control、不以新配置重算旧 authority |
| control-v2 activating；intent prepared/activating；source snapshot/config 缺失或损坏 | needs_review；v1 已被替换，不能从现行 control 重建 source authority，也不能 enable |
| control-v2 activating；intent prepared/activating；matching source snapshot/config；receipt absent | activating-completable；按 §9.3 M3 发布 receipt 并逐 CAS 完成；不读取 v1 control、不重跑 mapping |
| control-v2 activating；matching receipt present；config staged/rev1 或 enabled/rev2 | activating-completable；只读重用 receipt，并幂等 CAS 剩余 completion records |
| control-v2 enabled；matching receipt + enabled config + task_instance + protocol complete | intent activating 为最后 completion prefix 时只补 intent enabled；三者 enabled 且 bindings 一致才 already_enabled |
| control-v2 enabled；receipt/task_instance/protocol 任一不匹配 | needs_review；禁止 downgrade 或静默重建 |
| v1/v2 artifact 同时存在且无法证明唯一 authority | needs_review；零 mutation |

v1→v2 mapping 必须精确使用 Catalog 中 version=1 的完整 17-field descriptor；v1 source projection 与 v2 target content projection 逐字节同 domain/hash。M2 前 source drift、任何 schema-valid 但 mapped value 不相等、target config omitted field、source snapshot digest mismatch 都 fail closed。M2 后 v1 control 不再是 recovery input；durable source snapshot/config、control-v2、intent 与 receipt 的 exact bindings 才是 M3 recovery authority。

### 9.2 Legacy entrypoint fence

所有 mutation 入口在解析 control 后、任何 refresh/heartbeat/progress/effect/workspace 写入之前执行 schema/version gate。status 只有在完全只读路径才允许跨 v2；若 legacy status 会 refresh，则按 mutation 入口处理。

| entrypoint family | v2-unaware binary behavior |
|---|---|
| claim / recover / checkpoint / release | unknown control schema → fail closed before write |
| heartbeat / renew / progress | unknown control schema → fail closed before write |
| effect prepare / update | unknown control schema → fail closed before write |
| workspace / coordination / directive / pause / resume | unknown control schema → fail closed before write |
| configure | unknown control schema → fail closed before rewrite |
| `init` / `create` / `reset` / `continuation init --force` | 先解析固定 task identity，再取得与 v2 writer 共用、且生命周期不受 task-directory force 重建影响的 task-state lock；未持锁前不得 mkdir、write、replace 或 unlink。锁内检查 control/migration/guard-publication/candidate/guard/receipt/reservation、lease、effects 与完整 protocol namespace；仅完整、可验证且无 active lease/unresolved external effect 的 v1-only 状态可走已列明的 legacy reset 语义。任一 v2 authority、active transaction/lease、unresolved effect、incomplete lookup、unknown/corrupt artifact 或锁缺失/冲突均零 namespace 写拒绝；`--force` 不能绕过。 |
| status / doctor-like path | only proven read-only variant may proceed；任何 refresh variant fail closed |
| execution run / spawned subprocess | M2 前必须证明未存活；跨越 activation 且无法隔离则 activation 失败 |
| owner migration | unknown control schema → fail closed；不得把 v2 改写回 v1 |

Gate B0 compatibility boundary 固定为：发布前仍受支持的全部 v1 writer 版本 + 当前开发 candidate。版本化 exact inventory、当前已知 launcher/source identity、unknown/unlisted 处置与逐 entrypoint evidence schema 唯一见 [Legacy_Writer_Matrix.md](Legacy_Writer_Matrix.md)，不得再用抽象的“所有旧 writer”替代实际 inventory。Gate B0 冻结逐 entrypoint matrix、精确 binary/source identity、零写观察及证据义务；不要求本合同阶段运行尚未实现的 v2 binary。对于无法识别 control-v2 的旧 `init --force` binary，若不能在 activation barrier 前证明从该 task store 隔离，则 activation 必须失败；不得假设它会自行读取或遵守本候选的新 fence。actual binary matrix 必须在 Phase B、任何 v2 activation 前完成；activation 前必须 fresh 重做 PATH / scheduler / fixed-script / live-process / source-checkout discovery，任何未列入或 identity 漂移的 writer 均按 unknown 处理并禁止 activation，直到完成 versioned inventory 更新或可验证隔离。除非 authority plan 显式把实跑证据前置到 B0，否则不得把未执行误判为 B0 合同缺失或宣称 legacy fence 实测 PASS。所有列明入口的 control schema/version/transaction gate 必须在同一 state-lock mutation 临界区、任何 mkdir/replace/unlink/refresh/heartbeat/progress/effect/workspace 写之前发生。

### 9.3 M3 fresh compare/CAS、receipt replay 与无环发布

M3 expected snapshot 必须包含下表字段；每个 mutable record_digest 必须由实际 record 的 Catalog projection 重算，不能相信所存字符串。caller 锁外 snapshot 只作 expected，取得 state lock 后重新读取 control、intent、config、immutable source snapshot、exact receipt path、staged artifacts、protocol evidence；任一 expected mismatch 在任何 receipt publish/enable 写前零写拒绝（按既有 public-result 的 identity_conflict/transaction_guard_changed 等明确类别报告），保留现有 needs_review，禁止刷新旧 expected 后静默强制 enabled。

| expected record | 精确比较字段 |
|---|---|
| control | schema_version, protocol_version, migration_id, task_instance_id, migration_state, preserved_generation, source_snapshot_digest, source_snapshot_locator, target_config_digest, target_config_locator, migration_receipt_digest, revision, record_digest |
| intent (migration) | schema_version, migration_id, task_instance_id, source_control_digest, source_config_projection_digest, mapping_version, mapping_digest, source_snapshot_digest, source_snapshot_locator, target_config_digest, target_config_locator, state, staging_prefix, staged_control_digest, staged_receipt_digest, receipt_digest, revision, record_digest |
| config | schema_version, migration_id, task_instance_id, source_snapshot_digest, source_snapshot_locator, source_control_digest, source_config_projection_digest, mapping_version, mapping_digest, config_state, revision, config_locator, target_config_digest, record_digest, task_id, title, objective, workspace_root, expected_branch, bootstrap_head, workstream_id, work_selection_mode, timing_profile, interval_minutes, lease_ttl_minutes, renew_interval_minutes, heartbeat_interval_minutes, stale_after_minutes, history_policy, created_at, updated_at |
| source snapshot | schema_version, migration_id, task_instance_id, source_control_schema_version, source_snapshot_locator, source_control_digest, source_snapshot_digest + verified exact typed source_control payload |
| receipt | absent sentinel；或 schema_version, migration_id, task_instance_id, receipt_digest + verified canonical semantic payload |

record_digest 同时覆盖 source/config/mapping/staging/legacy bindings、control.preserved_generation 与完整 config content 等其余 record 字段；每次实际 durable update 必须 revision+1，禁止 ABA。control、intent 或 config 已被另一 worker 置 needs_review/changed 时，不论 receipt 是否 present，stale M3 都不得 enable。进入 completion 前必须确认所有 task/migration identity 一致、intent.staging_prefix=prepared、snapshot/config/mapping digest 精确、17 个 config 映射字段逐值相同、control.preserved_generation 等于 source generation（缺省为 0）、staged/final receipt projection 相同。control-v2 一旦替换 v1，M3 只从 durable source snapshot/config 验证，绝不把 v2 control 当新的 v1 source 重跑 mapping；snapshot/config 丢失、坏 digest 或字段缺失则 needs_review、零 enable 写。

Receipt 由 migration-staged-receipt.schema.json 的 verified payload 派生，按 Catalog 精确投影/domain 计算最终 receipt_digest；staged_receipt_digest 与最终 receipt_digest 是不同对象。final receipt create-if-absent：不存在则 create-new + durable verify；已存在且同 migration_id/task_instance_id、同重算 digest、同 canonical semantic payload则只读 replay/reuse 原 record（含原 published_at），不得 replace、重算新 timestamp 或重跑 legacy migration。相同 ID 但异 digest/语义 payload、坏自报 digest或异 identity均 fail closed，零 enable 写，保留原 receipt/evidence。只检查 ID 或未重算的 digest 不足以 replay。

| fresh control / intent / receipt | 同锁唯一动作 |
|---|---|
| activating / prepared / staged rev1 / absent | CAS intent prepared→activating、revision+1；不读 v1、不发布 receipt |
| activating / activating / staged rev1 / absent | fresh verify source/config/mapping；receipt create-if-absent，bind intent D，config CAS enabled rev2，control CAS enabled rev2 + receipt D，intent CAS enabled |
| activating / activating / staged rev1 / matching present | 只读复用原 receipt；bind D，再 config→control→intent CAS |
| activating / activating / enabled rev2 / matching present | config 已 durable enabled；验证 exact content/record digest，只做 control→intent 剩余 CAS |
| enabled / activating / enabled rev2 / matching present | 验证 control.migration_receipt_digest=intent.receipt_digest=receipt.receipt_digest=D；只补 intent enabled |
| enabled / enabled / enabled rev2 / matching present | digest/identity/protocol 全匹配且无 marker 时 already_enabled，零写 |
| 任一 needs_review / 任意 / 任意，或任一 expected mismatch | 零 completion 写；禁止 stale enabled |
| activating/enabled / 任意 / config drift、缺失/corrupt artifact、receipt 同 ID 异 digest/payload | needs_review / fail closed；零 enable 写，保留 immutable evidence |

intent.receipt_digest=D 的绑定在 config/control enabled 前 durable；config `staged/revision=1→enabled/revision=2` 在 control enabled 前 durable。其后 control-v2.migration_receipt_digest、migration.receipt_digest、actual final receipt.receipt_digest 必须完全一致，control/config locator+digest 也须等于 intent。发布中 control activating 的 receipt digest 可仍为 null，intent 已绑定 D 或 config 已 enabled 的前缀均可恢复；不因此宣称 enabled。所有更新仍在同 state lock 中按每一步 fresh record digest/revision CAS；matching present 的 immutable receipt 与已 enabled config/control/intent 只读复用，不重复写。重读失败或未知第三态不得推进。已完成本次 own update 后 expected 只能更新为已 durable 重读验证的 own record，不能吞掉外部变化。

依赖顺序固定为 source control → typed source snapshot → mapped config content + staged control → staged receipt → final receipt → intent receipt binding → config enabled → control enabled → intent enabled。staged control projection 明确排除 migration_state/migration_receipt_digest；staged receipt 不含自己的 digest/final receipt digest；final receipt projection 不含自己的 digest/可变 control/config/intent record_digest，因此无环。具体字段与 golden bytes/hash 见 Schema Catalog 和 validation/migration_contract_regression.py。

## 10. Workspace Fingerprint

Prepared fingerprint 的 exact typed input 为 workspace-components.schema.json，包含 HEAD、canonical index stage stream、staged/unstaged、tracked dirty content、untracked path/content、rename/copy pair、symlink target、stat-only paths、固定空 submodule array、snapshot version。各 component 字段/domain/排序/exclusion 唯一见 Catalog Closure projections。file leaf/content witness 必须从 exact bytes 复算 SHA-256(acf.finalize.workspace-content.v1 ASCII + NUL + exact bytes)，raw SHA256(bytes) 拒绝，即使父摘要自洽。terminal receipt 发布前每次 roll-forward 必须重采样；漂移按当前 state 进入 eligible abort 或 workspace review。

v1 finalize prepare/recovery 不支持 submodule。任何 submodule entry（包括 clean、dirty、未初始化或 HEAD/index 不一致）或 HEAD/index gitlink（mode `160000`）必须在 blocking preflight、formal package/candidate/guard 发布之前拒绝；不生成可用 fingerprint，不发生 formal business writes。request-ID binding 可按既有 normalize 后顺序保留，但不表示 formal operation 存在。采样器必须完整识别 submodule，不得跳过或删除 entry 后提交空数组；不实施递归内容捕获。

任何恢复入口在 prepared snapshot 和 fresh observation 上执行同一拒绝规则，先于业务 roll-forward/abort/resolution writes；遇到 submodule 保持现有 transaction freeze，fail-closed、零 business writes，不以 fingerprint equality 或 dirty=true 放行，也不覆盖旧 package/guard/用户 WIP。terminal 历史查询/replay 仍按既有只读规则，不由该拒绝推翻 immutable receipt。非空旧 snapshot 不兼容；仅保留 `submodule=[]` 的字段、component domain 与空值摘要兼容。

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
- status/find/diagnose 的 `call_disposition=queried` 与只读历史 `replayed` 均要求 `changed_files=[]`、`runtime_changed_files=[]`、`planned_runtime_changes=[]`，成功与失败结果均如此；诊断建议放在 next_actions，不发布 runtime mutation 计划。replay 只重用 immutable receipt/原 bytes，不修复 index、清 guard、推进 cleanup 或重做业务。
- ok 只报告本轮调用完成情况：exit=0 时 true，其他 exit 时 false。historical_result.business_committed 只报告已有 immutable receipt 证明的业务提交；无 terminal receipt 时 false 表示未证明 committed，不能证明未发生部分写。queried/replayed 可 exit=0、ok=true，且历史 committed/aborted 分别为 true/false，绝不重做历史业务。
- terminal-receipt.domain_outcome 与 operation-result.historical_result.domain_outcome MUST 使用 common.terminal_domain_outcome。blocked_by_effect、blocked_by_workspace、identity_drift 是非终态 blocker/observation，只能表达在对应 live/error 字段，不得作为已完成历史结果或 terminal receipt。

### 12.2 Wrapper precedence 与权限

Wrapper MUST 先解析合法 JSON（包括非零退出），核对 schema_version、实际 process exit 与 JSON exit_code；无 JSON、未知版本/枚举或二者不一致均 fail_closed。旧 JSON 不强套新 schema；future error_code 必须显式 versioned contract change。

1. error_code 非空使用唯一表；exit=1/2/3/5/70 必须有对应 error_code。null 只允许 exit=0 或 4；exit=4 必须 review_required 或 requires_recovery，并路由 recover/review/reconcile。error_code=internal_error 不得被 wrapper 当可恢复的已识别 transaction error。表内 exit != 4 的双 routing 行不是可任选：前者仅无 restricted observation 时使用，后者仅 restricted observation 时使用；exit=4 的 transaction_restricted 仍可按恢复证据选择 recover 或 review。
2. restricted observation 定义为 requires_recovery、review_required、workspace_observation.review_required，或 operation.operation_state / transaction.guard_state 任一为 needs_recovery/needs_workspace_review/needs_review/resolution_candidate/resolution_prepared/resolution_committing。必须保留真实 operation/guard/flags，不得为了 routing 清掉。若 error_code 非空且 exit≠4，保持原错误/exit、routing=fail_closed，next_actions 必须包含 review_existing_transaction_before_retry_or_refresh；此提示要求先处理证据/恢复责任，再正式刷新 authority/identity/guard 或重做 fresh gates，不授予当前写权限。授权缺失、stale guard、identity conflict、busy、preflight 与其他非 4 错误全部遵循此优先级。
3. restricted observation 一律 write_authority_granted=false；无具体非 4 错误时使用 recover/review/reconcile（exit=0 的成功只读观察也适用），禁止 normal_handoff/retry_same_request。无具体错误的 released_to_reconciling 固定 exit=4/routing=reconcile，并设置 review_required=true；有具体错误按上述条件优先（例如 unexpected/70/fail_closed）。已有历史提交不回滚。
4. queried/replayed 只读历史结果永不授予普通写权限，clean query/replay 路由 no_action；残余 guard/cleanup/index/handoff responsibility 按前项分流。不得因为历史 released_to_running_handoff 就启动新的 normal handoff。
5. normal_handoff 只用于本轮 started/resumed 完成的 released_to_running_handoff，exit=0、terminal committed、无 review/recovery、own guard absent 且所有 post-terminal responsibility 已 terminal：cleanup.state=completed/warning/not_required，index_state=completed/warning/not_required，handoff_state=acknowledged/warning/not_required。future retention/GC 可仍 operation_owned，不是未完成的当前 handoff；held reservation 不能宣称 normal_handoff。receipt 不授予下一轮写权限，仍需正式 claim/assert-owner。
6. routing=retry_same_request 仅允许无 restricted observation 的 state_busy bounded same-request re-dispatch，不改变 ID/digest，不创建替代 request，不绕过 fresh authority/lookup/Effect/workspace/storage gates；查询 busy（call_disposition=queried）只重查。exact not-found 的 caller 如需首次 dispatch，必须另行在 state lock 内完整查重并通过所有 gates。idempotency_conflict、unknown/incomplete、query existing operation、indeterminate 不进入盲目 retry。
7. `call_disposition=preflight_rejected` 只能与 `error_code=preflight_rejected / exit=3 / ok=false` 共存；`call_disposition=conflict` 只能与 `identity_conflict|idempotency_conflict / exit=2 / ok=false` 共存。两者均要求 `formal_operation_created=false`，不得用 `exit=0,error_code=null,ok=true` 表达拒绝或冲突；restricted observation 仍只改变 routing 优先级，不改变该错误/退出类别。

任何非零 exit、queried/replayed、recover/review/reconcile/fail_closed/no_action/retry_same_request routing、transaction freeze 都不得授予普通写权限。write_authority_granted=true 仍要求 credential_authenticated=true、authorization.state=normal 和 fresh capability+lease+generation+无 freeze 的证明；refresh_authority 只是后续动作提示，不是权限。terminal receipt/domain、own-guard/recovery、存在性和 wrapper flags 的跨 record 一致性必须显式验证，不能因 schema 无法表达跨 record equality 而省略。
