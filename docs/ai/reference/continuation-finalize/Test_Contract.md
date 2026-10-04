# Gate B0 Deterministic Test Contract

本文件定义 Gate B0 的可执行验收族。它冻结后续实现必须满足的测试语义，不代表 Phase B/C 已实现。

## Final P1：首次 publication owner-invalid 与底层 evidence digest

起点 `1d87e6e2e1435b619730260e9fa91842dcdbcecb`，只修两项合同 P1。行为权威为 Protocol §3.2；typed projection/locator/binding 权威为 Schema Catalog。`validation/final_p1_regression.py` 的6族 deterministic oracle 纳入 P1 suite，再由 closure test_18 执行；fixture/verifier verdict 不代表生产锁、签名、采样或 durable executor 已实现。

- 精确 crash state：publication=publish_intent/1、guard absent、原 owner invalid、all-before，分别 clean/no pending 与 exact guard/create pending；fresh 外部批准后 cancelled/2 fence→aborted/externally_cancelled_guard_publication。operation/epoch、initial proposal/package、六项 before-image、reservation 费用保持，business/owner writes=0、formal count=1；没有批准不能自动 abandon/owner abort。
- approval、fence、pending clean、receipt pending、receipt durable 的每个中断前缀；批准在 fence 前失效拒绝且零写，fence 已消费后批准过期仍只完成同 identity terminal 前缀。响应丢失 replay 完整字节/时间戳不变，不重复增加 revisions。live initial guard 先获锁则取消拒绝；取消先获锁则 stale create worker 拒绝；third pending、identity/epoch/CAS drift、目标变为 third state、缺证据/预算均零写拒绝。
- `prepared_workspace_snapshot_digest` 从 raw-content witnesses→七个 component digests→fingerprint/full snapshot→package 底层复算；完整 sorted typed arrays、HEAD、version、fixed locator、fingerprint/package binding 正例。`measurement_digest` 从 typed NTFS evidence→measurement→reservation entry/held total→ledger 底层复算，quota-aware free bytes、volume/task、前驱 revision、同锁 fresh admission 全绑定。
- 固定 canonical wire bytes/hash 正例和逐项 negative vectors：改 leaf 内容、schema-valid entry、组件/父摘要、sample version、HEAD、locator、volume/task/free bytes、测量时刻/source revision、reservation 费用；排除字段保持摘要，included fields 与 domain 改变必须改变摘要。缺 typed input、未知字段、负数/float、坏路径/native schema 不接受；历史 measurement 只可重放已计费前缀，不能授权新 admission。
- `p1_contract_regression.py --final-p1-only --baseline-ref 1d87e6e2e1435b619730260e9fa91842dcdbcecb` 必须 exit=1，两个 existing-contract subtest 分别因缺少外部取消路径、两项精确 typed digest 投影失败；不能以新增文件不存在、解析/工具错误代替负控。

## P1. c3d6e7 whole-Gate 两项精确修复

行为权威为 Protocol §1.2 / §4.1；shape 由实际 PowerShell Test-Json 验证，跨记录 oracle 为 [p1_contract_regression.py](validation/p1_contract_regression.py)，也由 closure regression 的 test_18 调用。固定 canonical bytes/hash 包括 reauthorization unsigned signature payload、包含 signature 的 digest、receipt audit 投影；密码学 verifier 的真/假是显式测试输入，不冒充实际 Ed25519 验证。

| deterministic trigger | frozen expected result |
|---|---|
| original + commit_started=false + 有效原 owner + all-before，分别从 needs_recovery / needs_workspace_review / needs_review，当前 revision=2、初始 publication revision=1/digest 不同 | fresh proof/fresh CAS 到 prepared（revision+1）后再次 fresh owner abort；无 business writes，不要求接受新 workspace WIP |
| stale guard revision / successor identity | transaction_guard_changed；零 guard/业务写、不得清 successor |
| wrong owner / expired capability / credential drift | authorization_required；保留现场 |
| commit_started=true（包括历史已消费 true、当前伪回退 false）/ active resolution | 拒绝 ordinary abort/prepared recovery；不得回退 monotonic flag 或 original |
| changed publication operation/epoch/package、initial guard digest/revision、marker initial proof 或断裂/缺失 history | invalid lineage；不得把当前 advanced guard digest 当初始 proof 或覆盖 immutable history |
| authority_expired / authority_revoked / credential_epoch_changed，fresh exact-plan 外部批准完整且当前仍有效 | 同锁 fresh CAS 只更新 consumed pointer/revision，保持原 operation/resolution/intent/manifest/plan/package 和 commit_started；随后同 resolution 恢复 |
| stale CAS / 竞争的两个 reauthorization 同 predecessor+revision | 一者消费，另一者零消费；不得在赢家后自动重绑定批准 |
| 替换 plan/package（即使 active alias 一并改）/ intent/manifest/resolution / original re-open | 拒绝；原 immutable chain 必须仍匹配 |
| bad authority、未知 issuer、bad signature、bad evidence、旧 credential/revocation epoch、fresh authority expired/revoked、workspace/effect drift 或 third target state | authority_evidence_invalid 或 needs_review；零消费/业务写 |
| fresh authority durable 前/后、reauthorization durable 前/后、guard-history snapshot 前/后、live guard CAS 前/后、review exit CAS 后、terminal receipt durable 后强杀或 response loss | 恢复相同发布前缀；未消费无权限；已消费历史只读 replay，不重复 CAS/operation count/business writes；terminal 只读 receipt replay |
| 同 ID 相同 canonical bytes vs 同 ID altered bytes/time | 只读 replay vs idempotency_conflict，零覆盖 |
| task_instance 相同、client_request_id 相同，但 lease/generation 改变并得到新的 scope/operation ID | 必须先查 `continuation/requests/<client_request_id>.json` 的 task-instance-wide binding；request_digest 改变固定 idempotency_conflict，formal operation count=0、business write count=0；不得因新 operation exact path absent 而创建第二 operation |
| normalized request envelope 首次 durable 后，blocking preflight 拒绝、candidate 从未发布；随后进程重启并以相同 task_instance/client_request_id/canonical bytes 重试 | 服务端 task-instance-wide binding 仍存在并只读命中；formal operation 仍不存在，formal operation count=0、business write count=0；相同请求可继续 fresh preflight，改 payload 或跨 generation/lease 改变 request_digest 固定 conflict，不得删除 binding 后伪装首次请求 |
| candidate marker 已 durable、guard-publication 已到 publish_intent/1，initial guard proposal 已 durable，但 live guard 尚不存在 | exact proposal + publication lineage + all-before + receipt absence + clean lookup authority + fresh owner authority 全部通过时，只建立同 operation 的 exact guard/create pending并完成 prepared revision=1；若 pending 已 durable则只完成该 pending；最终 publication CAS 到 published/2。缺 proposal、third pending/guard digest、identity/revision 漂移或 fresh authority 不足均 needs_review，绝不自动 abandon |
| consumed chain receipt audit、重复/遗漏/未消费 digest、latest authority 或 package audit 改动 | exact audit 必须入 canonical_result/receipt digest；重复 schema 拒绝，遗漏/未消费跨记录拒绝；terminal 后权限变化不修改历史 |
| proposal A 已 durable、live guard CAS 前中断；A 授权随后失效，B 使用同 predecessor/target revision 的有效 fresh authority | A/B 按不同 guard_digest 共存；B 可 fresh CAS 消费；只有 live guard 反向 hash 链计入 consumed history/权限/receipt audit，A 不阻塞 B |
| B 消费后 A 重试；目录含未消费更高 revision；链引用缺失/错误 digest | A stale 零消费；未引用 proposal 不改变当前状态；缺失/错误引用 fail closed，禁止通过枚举替代链 |
| lookup-authority=publishing + pending guard update A，live guard 仍为 exact predecessor；A authority expiry/revocation/credential rotation | Protocol §6.1.1 同锁验证实际失效、full guard/authority CAS；先 durable immutable cancellation audit，再只 CAS authority clean/pending=null/取消 head，record_revision+1、authority_revision 保持，guard/业务零写；A 保留；B 正常 fresh validation 后推进下一 authority revision |
| pending A 已写 live guard；A auth 失效或 cancellation intent 已 staged | 只完成 A publication clean，不取消、不重写 guard、不挂接取消 intent；后续业务恢复另取 fresh authority |
| cancellation audit 前/后、clean CAS 前/后中断/response loss；B 后或第二次取消后重试旧 A | 未挂接 audit 只有 intent；已消费取消链 exact replay、零 authority revision 推进、零 guard/业务写；复用首次完整 bytes |
| stale source revision/epoch/pending、successor/third guard digest、缺 staged proposal、坏 audit 链、terminal receipt、unknown failure 或预算不足 | 拒绝取消/零写；不把 candidate create、guard delete、receipt publication 或 unknown authority failure 纳入此协议；旧 index 不因取消而重新 complete |

Phase B/C 必须将这些表中每个 kill-point 做真实 durable-write/flush/reopen/CAS fault injection；Gate B0 当前只提供结构、固定字节与行为 oracle。尤其要验证预写 next snapshot 未消费不变为 authority、恢复后 abort 重新检验 owner、最新授权再次失效可追加相同 plan 的新链、receipt 发布失败时不得清 guard。以上不授权 Phase B/C 开始。

当前 pending cancellation 负控为 `p1_contract_regression.py --cancellation-only --baseline-ref 74ed612`：只读既有 Protocol/lookup-authority，因无 C3 取消生效点而 exit=1，不因新增 audit schema/fixture 在 baseline 不存在而失败。当前完整 P1 13项也由 closure test_18 执行；取消投影固定 bytes/hash 与 existing lookup head binding 由 closure golden 检查。真实同锁/durable replacement/reopen/response-loss 仍须后续 Phase B/C 证明。

历史 negative control 固定读取 c3d6e7f5d64bd418b1ea137429ad518895b0a20d 的既有 Protocol、guard-publication、transaction-guard、resolution-reauthorization 与 Catalog：普通 `--baseline-ref` 仅两项 semantic assertions 应 exit=1，分别检测三状态无 prepared 出口/初始 publication proof 错绑，以及旧已存在 reauthorization schema 无消费语义。`--negative-controls` 应 exit=0 并逐项报告旧缺陷仍存在；任何 git show/missing-file 错误必须失败，不算检测成功。

## A. 17 项 Gate B0 覆盖

| family | Gate topic | 核心断言 |
|---|---|---|
| test_b0_01_transition_table | 1 | 每个 state 仅允许 Protocol 声明的边；terminal 不回非终态 |
| test_b0_02_publication_prefix_recovery | 2 | original/resolution 每个持久化前缀都有唯一恢复解释；首次 guard publish_intent 无 live guard 时必须从 durable proposal + exact namespace pending/fresh authority 恢复，不能自动 abandon |
| test_b0_03_terminal_receipt_immutable | 3 | create-if-absent；同 digest replay；不同 digest fail closed |
| test_b0_04_guard_cas_and_freeze | 4 | 全量 CAS；revision +1；stale op 不碰 successor |
| test_b0_05_request_persist_before_dispatch | 5 | dispatch 前 caller durable；normalize 成功后服务端 task-instance-wide request-ID binding 先于 blocking preflight/operation lookup，preflight rejection 也保留 binding；重启 replay 与跨 lease/generation 同 ID 改 digest conflict |
| test_b0_06_lookup_coverage_and_repair | 6 | direct locator 不依赖 index；partial/unknown 不得 not-found |
| test_b0_07_result_exit_wrapper_matrix | 7 | Protocol §12 唯一映射 + exit 0/1/2/3/4/5/70；非零 JSON 仍解析；有界可执行入口见 validation/README.md |
| test_b0_08_workspace_fingerprint_components | 8 | HEAD/index/dirty/untracked/rename/symlink/stat 漂移检测；domain-separated file leaves；任意 submodule/gitlink fail-closed |
| test_b0_09_resolution_activation_and_replay | 9 | 激活前 original；激活后只 resolution；response-loss 同 identity |
| test_b0_10_effect_gate_target_totality | 10 | proposed-state gate；所有 target disposition 完整才激活 |
| test_b0_11_cleanup_successor_isolation | 11 | terminal 后 cleanup 可恢复；只作用 exact old identity |
| test_b0_12_classification_zero_hidden_write | 12 | secret/unsafe path/unknown target 在第一笔业务写前拒绝 |
| test_b0_13_windows_durability_failpoints | 13 | E/P/R/L 只声明实际支持；P kill-point 恢复唯一 |
| test_b0_14_resource_boundaries_and_progress | 14 | storage/scan/retention/lock 边界与并发 reservation |
| test_b0_15_migration_truth_table_resume | 15 | prepared/activating/enabled × receipt/package truth table |
| test_b0_16_legacy_writer_downgrade_fence | 16 | 所有 legacy mutation 入口 v2 副作用前 fail closed |
| test_b0_17_cross_feature_counterexamples | 17 | plan 45 + Δ1–Δ13 全部映射且无矛盾 |

## B. Pre-Freeze Δ1–Δ13

Topic 8 的 v1 submodule 反例必须固定同一 path/head/index_head/dirty=true，两次 internal WIP exact bytes 不同而旧投影/hash 相同；两份 prepared/fresh observation 均拒绝，不能因 dirty boolean 不变而放行。另覆盖 clean/dirty、HEAD/index 差异、缺省/非空 submodule、gitlink mode=160000 即使数组为空、prepared/fresh recovery 拒绝且完整输入不变/零业务写。合法空数组保留字段/domain 并参加 bottom-up parent digest；不要求或实施递归采样。

file content 正控必须固定 actual bytes、domain+NUL wire_hex 与 leaf SHA-256，向上独立复算 component、fingerprint、snapshot、package 和受影响 recovery 记录。负控将所有 leaf 改为 raw SHA256(bytes)，自洽复算全部父摘要仍拒绝；before-byte recovery comparison 和新增 untracked drift 使用同一 frozen domain。`workspace_content_regression.py --baseline-ref e3cf9015a2b9e279117342f9ee37b11450683827` 只读既有脚本/schema/固定向量，应恰好两项行为断言失败（exit=1）：旧 raw leaf 被接受、旧 submodule internal WIP 两态被接受。缺文件、解析或 import 错误不得充当反证。当前 focused/full oracle 为合同证据，独立 whole-Gate review 与 Phase B/C runtime 证明仍待执行。

| delta | acceptance case |
|---|---|
| Δ1 | migration 在 intent/task-instance/source-snapshot/config/control/receipt/M2 replacement/receipt-bind/config-enable/control-enable/intent-enable 每点强杀；复用相同 identity；M2 后仅从 durable source/config recovery |
| Δ2 | 同 scope 并发 request；stale A 永不清 B guard |
| Δ3 | receipt durable + guard clear 后崩溃；只恢复 cleanup/index/handoff，不重做业务 |
| Δ4 | caller request durable write 前/后强杀；同 task_instance 跨 lease/generation 重用同 ID 必须仍命中稳定 binding，同 ID 改 digest conflict、零新 operation |
| Δ5 | receipt/index/GC 并发；index 落后不得假 not-found/提前 GC |
| Δ6 | 每个 exit class + parseable nonzero JSON；reconciling 不当 normal success |
| Δ7 | prepare/lock/recovery 间逐项改变 fingerprint component，stale snapshot 不接受 |
| Δ8 | resolution draft 后 authority revoke/epoch rotate/effect/workspace drift，CAS 前零写拒绝 |
| Δ9 | 缺任一 target disposition 或出现 hidden helper write，业务写前失败 |
| Δ10 | raw secret、traversal/reparse/symlink escape、invalid capability-store protection 拒绝 |
| Δ11 | legacy subprocess 跨越 M2；无法隔离则 activation 失败 |
| Δ12 | Windows 每个 durable publish kill；只允许声明通过 harness 的 level |
| Δ13 | storage S-1/S、scan 64/65、retention T-1/T、并发 reserve、lock 4999/5000+ms |

## C. Authority Plan 45 Counterexamples

以下 case ID 与 Final Plan 的 Counterexample Acceptance Matrix 1–45 一一对应，测试实现 MUST 保留稳定名称：

1. plan_ce_01_preflight_retry
2. plan_ce_02_abort_then_new_request
3. plan_ce_03_aborted_receipt_guard_lag
4. plan_ce_04_aborted_payload_conflict
5. plan_ce_05_response_loss_owner_missing
6. plan_ce_06_candidate_before_guard_crash
7. plan_ce_07_prepared_before_write_crash
8. plan_ce_08_committing_all_before_rollforward
9. plan_ce_09_known_mixed_rollforward
10. plan_ce_10_committed_guard_lag
11. plan_ce_11_stale_repair_vs_successor
12. plan_ce_12_terminal_history_no_guard
13. plan_ce_13_abandoned_before_guard
14. plan_ce_14_assert_owner_freeze
15. plan_ce_15_mutation_entrypoint_freeze
16. plan_ce_16_index_only_workspace_drift
17. plan_ce_17_committing_workspace_drift
18. plan_ce_18_resolution_without_original_owner
19. plan_ce_19_successor_workspace_does_not_rewrite_history
20. plan_ce_20_delayed_cleanup_vs_successor
21. plan_ce_21_cleanup_monotonicity
22. plan_ce_22_phase_a_rollback_failure
23. plan_ce_23_legacy_writer_v2_fence
24. plan_ce_24_sensitive_state_refusal
25. plan_ce_25_prepared_preflight_disk_full
26. plan_ce_26_post_prepare_disk_pressure
27. plan_ce_27_status_git_concurrency
28. plan_ce_28_diagnose_zero_write
29. plan_ce_29_committed_guard_cleanup_failure
30. plan_ce_30_committed_owner_cleanup_warning
31. plan_ce_31_aborted_gc
32. plan_ce_32_outer_platform_pre_execution_reject
33. plan_ce_33_windows_durability_killpoints
34. plan_ce_34_terminal_history_bounded_scan
35. plan_ce_35_resolution_pre_activation_crash
36. plan_ce_36_resolution_post_activation_killpoints
37. plan_ce_37_resolution_effect_gate
38. plan_ce_38_resolution_receipt_semantics
39. plan_ce_39_resolution_target_incomplete
40. plan_ce_40_migration_all_killpoints
41. plan_ce_41_activating_receipt_missing
42. plan_ce_42_receipt_index_missing_response_loss
43. plan_ce_43_index_incomplete_partial_search
44. plan_ce_44_concurrent_same_request_dedup
45. plan_ce_45_reconciling_wrapper_routing

每个测试 MUST 同时断言适用的 business write count、formal operation count、guard identity/revision、terminal receipt identity、domain outcome、changed/runtime-changed files 以及公开 exit/result contract。

### C.1 Universal count / identity assertions

- blocking preflight、state_busy、identity/auth/idempotency conflict：本轮 business_write_count=0；本轮新建 formal_operation_count=0，不代表历史 operation 不存在；present 时保留既有 operation identity。
- candidate 已发布后 response-loss/retry：相同 request 只能观察/恢复同一个 operation_id；不得增加 formal_operation_count。
- terminal receipt 已存在：业务 replay 的 business_write_count=0；同 digest 返回同 receipt identity，不同 digest fail closed。
- status/find/diagnose 的 `call_disposition=queried` 与 `replayed` 均要求 `changed_files=[]`、`runtime_changed_files=[]`、`planned_runtime_changes=[]`；成功及非零结果有完整正例和三字段各自的非空反例；schema 与公共 oracle 必须一致，诊断建议放在 next_actions。
- guard CAS stale：stale actor 的 business_write_count=0，successor guard_revision/identity 不变。
- resolution 激活前（包括 `resolution_candidate`）：active/effective plan 仍为 original 且 `resolution_id=null`；只有 CAS 到 `resolution_prepared` 才激活 exact approved resolution id/digest。激活后任意 retry/recovery 的 effective plan 只能为同 resolution_id/digest。
- `finalize_scope_id` 的 canonical projection 精确为 task_instance_id、lease_id、generation、固定 `kind=finalize-handoff`；必须通过 Schema Catalog/closure golden vector 的 domain+NUL+UTF-8 bytes 与 SHA-256 正反控。`operation_id` 维持独立投影，不引入该 kind。
- Authority Plan §27.1 wire request 必须以原始 checkpoint 形状通过 finalize-request-wire.schema.json：wire checkpoint 不含 nested schema_version；normalize 时才注入固定 `acf.continuation.checkpoint-payload.v1`，再验证 durable checkpoint-payload.schema.json。expected_lease_id→lease_id、expected_generation→generation，task_instance_id/task_id 来自当前已选 task authority；wire/payload 都不得接受 target_disposition。预先向 wire checkpoint 注入 durable schema_version、或向 wire/payload 注入 target_disposition（特别是 release_to_reconciling）必须拒绝且零 durable request/零 formal operation；相同 wire + 相同 task authority 必须得到同一 normalized payload/request_digest，后续 running/reconciling terminal outcome 不能反向改变该 digest。
- handoff request 必须内嵌完整 typed checkpoint：status、stage、next_action、completed、constraints、supersede_constraints、evidence_refs、open_questions、resolve_open_questions、plan_refs、verification 均参与同一个 request_digest；任一字段变化都改变 digest。status/stage/next_action 可为 null（保留现值），列表必须显式出现且空列表无修改。重复列表项、未知非空 status、缺/多字段拒绝；约束/问题退休须逐项匹配当前 checkpoint 且带 evidence_refs，否则 formal_operation_count=0、business_write_count=0。
- v2 handoff status domain 只允许 running/waiting_external/reconciling/null。wire 与 durable checkpoint schema 必须拒绝显式 ready/blocked_human/paused/done；status=null 继承 current state 后若不在三值域，blocking preflight_rejected 且 formal_operation_count=0、business_write_count=0。positive vectors 必须分别覆盖 running、waiting_external、reconciling 和 null→三值域；negative vectors 必须覆盖 null→done/paused/ready。
- original handoff final mapping 必须逐项断言：running -> exact state.status=running、fresh unresolved_effect_count=0、last_run/receipt/historical_result domain_outcome=released_to_running_handoff、exit0/normal_handoff；waiting_external -> exact state.status=waiting_external、fresh sole unresolved effect contract 允许 waiting_external、三方 domain_outcome=released_to_reconciling、exit4/reconcile/review_required；reconciling -> exact state.status=reconciling、final Effect Gate 针对 reconciling 重验、三方 released_to_reconciling、exit4/reconcile/review_required。不得在 Gate 后改写 final status。
- effect snapshot 必须证明完整 journal coverage，而不是只验证 sole effect 摘要。测试必须从完整 bounded journal 重新计算 effect_journal_digest/entry_count/unresolved_count/covered_effect_ids；effect_id 唯一且 ordered，最多 256 项。确定性负控至少包括：A 合法后加入 prepared B 但沿用 A snapshot、两个 unresolved 使用不同 effect contracts、journal revision 或任一 entry semantic field drift、covered IDs 缺项/多项、257 项、重复 effect_id。所有负控都必须 blocked_by_effect/needs_review、formal_operation_count=0、business_write_count=0。
- candidate/guard publication：package 固定 `guard-publication.json` locator；candidate marker 前持久 `not_attempted/revision=0`，marker.guard_publication_digest 永久等于该初始 revision-0 projection digest；首次 guard 前 CAS `publish_intent/revision=1`，发布并重读 guard 后 CAS `published/revision=2` 绑定初始 guard digest/revision。对同一 marker，revision 0/1/2 lookup 都必须重建验证同一个 frozen initial digest，再独立验证当前 publication record digest/state；错误 initial digest、revision 回退或 identity/package drift 均 fail closed，且 revision/recovery 不得重发 marker或增加 formal_operation_count。candidate + no guard 只有完整 not_attempted proof 且 all-before 可确定 abandoned；not_attempted+guard、publish_intent/published+no guard、缺失/损坏/异身份记录或 drift 均 needs_review、零写。
- abort outcome 与恢复：owner abort 仅 exact prepared/original guard、commit_started=false、原 capability 有效、all-before、publication proof 精确匹配；abandon 是 candidate 未发布 guard 的单独终态；resolution restore-before abort 保留 resolution identity/outcome。receipt 后 cleanup/index/handoff 责任须 durable；reservation responsibility 由 exact operation_owned reservation + clean、fully-accounted ledger pair durable 记录，允许 clear exact own guard，但不得提前 reclaim/release 或减计费用。每个 crash prefix 只续同 operation，不重做业务或触碰 successor/owner-context。
- initial-live-guard completion（Protocol §3.1 分支3）：确定性构造 guard/create pending→exact live revision=1→lookup clean→publication 仍 intent/1 的 crash prefix；owner valid/expiry/revocation/credential rotation 均仅补 published/2 metadata，完整 lookup、guard bytes/history、marker/package、reservation/targets 不变、business/owner writes=0、formal_operation_count=1、normal write authority=false。无 guard 且 owner invalid 则只交 §3.2 外部取消；已有 guard 时取消零写拒绝，published 后普通 commit/owner abort 仍需 fresh gates。CAS 前后 kill/response-loss replay 保留首次 bytes/time/revision；stale lookup epoch/revisions/digest/pending/cancellation head、guard identity/bytes/digest/commit flag、marker/package/proposal locator/digest、receipt 出现、每项 target third state、workspace/Effect 未知/损坏/不稳定证据与 successor 均零 metadata/business 写拒绝，不能重建 pending 或清 successor。review-only WIP/HEAD/已知 Effect 漂移仍完成 metadata，保留当前 workspace_observation/typed effect_observation、review_required=true/routing=review/freeze/no authority；不得伪称旧 prepare observation。组合正例须从 untracked WIP/HEAD drift→published/2→fresh owner abort→immutable terminal receipt→durable cleanup/index/handoff/future-GC responsibility→clear exact own guard→只读 replay，全程保留新 WIP/业务目标/费用/operation identity；receipt/责任中断只续同前缀。owner/Effect gate 或责任费用失效不得因 metadata completion 获权。response-loss 后仅重采样当前 review 证据，metadata bytes/time/revisions 不推进。published 后已前进 guard/terminal/successor 只按正常 lineage/direct lookup/replay。focused [initial_live_guard_regression.py](validation/initial_live_guard_regression.py) 及起始 HEAD 负控提供有界合同证据；真实同锁 durability 仍属 Phase B/C。
- `continuation init --force` 是 legacy mutation entrypoint。测试须覆盖 v2 control、任一 migration/transaction marker、active lease、unresolved external effect、incomplete lookup、unknown/corrupt artifact 与 lock 缺失/冲突：均在 mkdir/write/replace/unlink 前拒绝并保持 task namespace 零写；只有完整验证且无 active lease/effect 的 v1-only 状态可走显式 legacy reset。未隔离且不识别 control-v2 的受支持 binary 阻断 activation。
- 已激活 resolution 进入 needs_review：必须存在保持同一 resolution pointer 的确定性恢复出口。commit_started=false 仅可 fresh-revalidate 后回到 resolution_prepared；commit_started=true 仅可 fresh-revalidate 后回到 resolution_committing。revalidation 必须覆盖 exact guard CAS identity/revision、immutable intent→authority→plan→package 链、当前 authority/workspace/effect 与每个 target 的 resolution-current/approved-after 二态；任一 mismatch/unknown third state 留在 needs_review 且本轮 business_write_count=0。不得回退 original、重新进入 resolution_candidate、生成替代 resolution 或恢复 ordinary abort eligibility。
- receipt durable 后 cleanup/index/handoff 恢复：business_write_count=0，且只能改变 cleanup/index/handoff 自身单调状态。
- operation_lookup_incomplete、candidate_scan_limit_exceeded：不得返回 operation_not_found，exit=4，零业务写。
- released_to_reconciling：business_committed=true 可以与 exit=4/review routing 并存；wrapper 不得当 normal success handoff。
- plan_ce_37_resolution_effect_gate 必须同时覆盖 original waiting_external/reconciling final-state mapping 与 resolution revalidation，并显式包含 omitted prepared B：若完整 durable journal 在旧 snapshot 后新增 prepared effect B，fresh journal 的 digest/revision/count/set 必须变化，旧 snapshot 不能继续授权。resolution 形成 exact final after-images 后重新采样完整 journal；旧 snapshot 与 fresh journal digest/revision/count/set 任一不一致均不得发布 terminal receipt。plan_ce_45_reconciling_wrapper_routing 必须覆盖 waiting_external final state 也走 released_to_reconciling/reconcile，而非 normal_handoff。
- existing needs_recovery/review + authorization_required/transaction_guard_changed/identity_conflict/state_busy/preflight_rejected：保留全部 operation/guard/flags，原错误 exit 不变，routing=fail_closed，next_actions 提示合法 review 后刷新；必须验证实际 schema mapping 与 restricted 条款交集非空。无 restricted observation 的 state_busy 同请求 retry 仍通过。
- internal_error/70 + 本轮发布效果未知：indeterminate/formal_operation_created=null；只可 unknown 或已证明的 present，不伪造 false，也不清空已证明历史 receipt。拒绝 indeterminate+boolean、null+其他 disposition、非 internal_error/70、blind retry/权限。

## D. Boundary Tables

### Scan

- 64 active candidates：允许 bounded classification。
- 65 active candidates：candidate_scan_limit_exceeded，零业务写，不扫描 archive/receipts。

### Retention

- heavy terminal blob age <604800s：不得 GC。
- age >=604800s 且 receipt durable + own guard clear + cleanup/index/handoff terminal + immutable summaries 足够：按 Protocol §8.1 operation_owned→reclaimable→GC complete→released；partial deletion 全额计费，摘要/receipt/digest 保留。
- caller request age <2592000s：caller locator/digest 必须仍可 replay。

### Lock

- lock 在 5000ms monotonic deadline 前获得：正常继续。
- deadline 到期：state_busy，无 package/guard/operation mutation。

### Storage

- 可用空间 < staging + max(64MiB,20%)：preflight reject，guard absent。
- 等于或高于阈值：可 staging；并发 reservation 总和不能超过一次测得可用预算。

### Migration truth table

- M1 七个 early prefix 正常 state=needs_recovery；逐前缀验证 source snapshot/config/control/receipt artifact 与 nullable digest，拒绝早期 prefix 配 prepared/activating/enabled。source snapshot/config 使用固定 locator exclusive-create；不存在时 durable 发布并重读校验，已存在时只接受 identity、完整 canonical bytes 与全部 digest 精确匹配的只读复用，任何冲突零覆盖、零 prefix 推进。needs_review 为阻断例，不自动推进。
- mapping-v1 必须无遗漏产生 v1 effective 17 个 semantic config fields，并明确区分 raw snapshot 与 normalized effective projection。至少覆盖：raw control 缺失 work_selection_mode/heartbeat_interval_minutes/stale_after_minutes/timing_profile 仍按 v1 loader 固定规则得到 mission_wide、heartbeat=min(10,max(1,renew//2))、stale=renew、timing_profile=standard|long-running|legacy；raw snapshot 保持这些字段缺失，source_config_projection_digest 与 target_config_digest 对 normalized 17-field projection 相等。除 timing_profile 外，显式 non-default/custom/legacy 值必须原值保留；M2 前重算 defaults 或 mapping descriptor 变化必须 needs_review，M2 后仅从 immutable raw snapshot + effective config 恢复。
- 另对 control-v1 optional `generation` 做独立 mapping：present 的 41 必须原值进入 `control-v2.preserved_generation` 并参与 staged/control record digest；缺失时 snapshot 仍缺字段、target 仅取 descriptor 明示的 0。`timing_profile=legacy` 必须通过 snapshot schema 并在 raw snapshot 中原值保留。padded recognized profile 必须通过 raw snapshot schema、在 snapshot 中保持原填充值并于 config-v2 裁剪首尾空白；padded unknown profile 必须被 schema 和 v1 loader 语义拒绝。负数、bool、float generation 拒绝。
- M2 前仅 missing snapshot/config 可在当前 v1 source 与 intent 精确匹配时同 identity create-if-absent 重建；已存在但 corrupt、异 identity、drift、mapping omission 或 digest mismatch 必须 needs_review、零覆盖且 control 不替换。M2 control 替换后再中断，M3 不读 v1，仅以 snapshot/config 完成 recovery；缺失/损坏/漂移均不得 enable。
- staged/final receipt 独立 domain/精确字段投影；验证 canonical bytes + SHA-256 golden vectors、stage→final 字段关系，拒绝 self-reference 与 control receipt 反向环。
- v1 + prepared + staged complete：复用同 migration/task identity，重新执行 M2 fresh gate。
- v1 + prepared + staged immutable artifact already corrupt or digest-mismatched: needs_review；不得覆盖、不得进入 M2、不得生成新 task_instance_id。此规则不改变前一条对 M2 前 missing snapshot/config 在 source 与 intent 精确匹配时用同 identity 重建的例外。
- activating + no receipt：只允许同 identity M3 recovery 或 review，v2 business writer 仍禁止。
- activating + matching receipt：验证结构后 enabled；不得重跑 legacy migration。
- enabled + mismatch：needs_review；不得 downgrade、静默重建或宣称 already_enabled。
- stale M3 snapshot 后另一 worker 将 control 或 intent 置 needs_review：fresh expected compare/CAS 失败，零 enable 写，不能吞掉新 revision。
- existing migration receipt 同 ID/digest/payload：只读重用原 bytes/时间，不重跑 legacy migration；同 ID 异 digest/payload 或坏自报 digest：fail closed，零 enable 写。
- receipt publish → intent bind → config enabled → control enabled → intent enabled 每个 durable 前缀：依 Protocol §9.3 恢复；完成态 receipt/snapshot/config bindings 全一致，config/control/intent revision 精确推进。

H1–H4 的有界 executable/static 验证及 finding→修复→测试记录见 [validation/Migration_Review_Resolution.md](validation/Migration_Review_Resolution.md)。它不证明实际 kill/Windows/legacy 行为，不替代独立复核或完整 Draft 2020-12 实例验证。

### Authority authenticity

- authority_digest 正确但 trust_root 未知：拒绝。
- issuer/trust policy 可识别但 evidence_digest 不可验证：拒绝。
- credential verifier 或 credential_epoch 与 lock 内 fresh snapshot 不一致：拒绝。
- authority epoch 已撤销或 revocation state 不可证明：拒绝。
- 以上拒绝都发生在第一笔 resolution business write 前。

## E. Gate B0 Review Checklist

本轮 topic 7 的 stdlib-only 有界回归见 [validation/README.md](validation/README.md)。它检查实际旧 constants/ContinuationError/Busy、ADR/Protocol/schema 映射、引用与明确的公共结果语义正反例；不是完整 Draft 2020-12 实例验证器、生产 wrapper 或 Phase B 实现。其通过不能替代下面的完整 Gate review。

全部 concrete schemas 的完整实例正反例另由已安装 PowerShell 7 Test-Json 执行，common 仅作为共享 defs 覆盖。执行入口、覆盖矩阵及限制见 [validation/Schema_Instance_Evidence.md](validation/Schema_Instance_Evidence.md)；本证据仅补实例验证项，不改变上述 Python 回归或下面完整 Gate review 的验收边界。

Fresh-context read-only Reviewer 只有在以下全部满足时可给出 PASS：

1. 所有 JSON Schema 可解析，required/enums 与 Protocol 一致。
2. 17 个主题均有唯一规范位置，无互相矛盾定义。
3. Δ1–Δ13 和 plan 1–45 均有 deterministic case。
4. Resolution activation、Effect Gate、post-terminal responsibility、migration legacy fence 与 resource 数值均无开放语义。
5. 文档明确 Gate B0 仅冻结合同，不代表 Phase B/C 已实现或已授权发布。
## Whole-Gate finding closure evidence

固定起点 037fe21 对 fresh whole-Gate reviewer 在 f1326c7 报告的七项合同 finding 与 package audit 单项修复；不重新评审其他 topic。具体 finding→合同→正反例见 [validation/Gate_Review_Resolution.md](validation/Gate_Review_Resolution.md)。执行 closure_contract_regression.py（9 固定项及 baseline 负控）、现有 migration/public 回归与真实 Test-Json 实例 harness；后者覆盖新 request-payload、unsigned resolution-intent、activation package、lookup authority 与 workspace components。

- resolution cycle/signature：authority 只能绑定 unsigned intent；重加反向依赖必须被 DAG 断言拒绝；signature payload bytes 与 domain-separated hash 有固定向量，伪造签名不冒充 authenticity PASS。
- mixed safe release：六 targets mixed 正例可 delete lease/write reconciling state；all preserve + active lease、project WIP fingerprint 改变、current-before third state、mode/terminal mismatch 均拒绝。
- business/protocol 分离：lease/coordination omission、control/receipts metadata 或 project 文件混入、重复/case alias 均零业务写；test 必须静态对照实际 Phase A path map/ReleasePlanBuilder。
- request identity：typed payload 与 envelope 分离；payload change 改 request digest，locator/time change 不改；checkpoint/checkpoint_only 与 float/missing typed 字段拒绝。workspace 七 component 独立域/精确 entry 字段，sample 时间排除；每个 component 有 golden 与改值反例。
- lookup authority：init 非空 namespace、丢 authority 重置、publishing prefix、future/stale/不同 epoch watermark 都不得证明 absence；index lock 与 state lock 不嵌套。
- reservation：owned before candidate marker，terminal receipt 后 exact operation_owned + fully-accounted ledger pair 可作为 durable future-GC responsibility 并允许 clear exact own guard；只有 guard absent、各责任 terminal、retention 足够后才 reclaimable；pair pending/partial GC 不释放预算、额外 resolution bytes 不漏算；released 只有 verified GC complete。由 `closure_contract_regression.py::test_6_reservation_terminal_gc_crash_prefix_and_accounting` 覆盖 receipt/guard/accounting/retention 的交集。
- public：guard observation 拒绝 candidate_published/committed/aborted；normal handoff 必须 cleanup/index/handoff terminal，held reservation 不通过；既有 exit/error/recovery 优先级、indeterminate 三态原样保留。
- package pairing：delete_after+present 或 write_after+absent 拒绝；每个 prefix 必须执行完整 target schema，不能依赖同层 items 去验证 prefixItems 的元素。

Legacy matrix 的 versioned inventory、当前 exact identity 与 unknown/unlisted activation policy 固定见 [Legacy_Writer_Matrix.md](Legacy_Writer_Matrix.md)。矩阵必须单列 `continuation init --force` 的实际 binary/version/identity、入口参数、v1/v2/incomplete/unknown 状态和 namespace 零写证据；旧 binary 无法识别 v2 且不能在 activation 前隔离时，activation 不得开始。实际 binary execution 属 Phase B、任何 activation 之前；authority plan 若显式前置实跑门禁则从其规定。本次 static 正控不代表 actual fence/P/Windows/legacy 已实现。Gate B0 回归必须机械断言 inventory 至少冻结 canonical installed v0.0.3.102、Phase A source lineage、当前 contract candidate 和 unknown/unlisted fail-closed 条目，并断言全部 entrypoint family 有 evidence 义务。

Public result 的 disposition 反例必须至少覆盖：`preflight_rejected + exit=0/error=null/ok=true` 非法、`conflict + exit=0/error=null/ok=true` 非法，以及对应 `preflight_rejected/3`、`identity_conflict|idempotency_conflict/2` 正例。call disposition 不得成为绕开 error→exit/routing 唯一表的第二套成功语义。

## 四项历史 P1 的当前源码对照回归

`validation/four_p1_reverification.py` 对照实际 v1 `_load_control` 与 timing/work-selection helpers：仅从 AST 提取选定纯函数/常量，以内存 `_read_json` 执行，不导入 runtime 或访问 task store。固定 standard/long-running 与 renew=1/2/3/19/20/21/43 的默认边界，generation 缺省/0/41 与非法值；逐值比较 config projection、保留 raw source 字段存在性，并拒绝重算 self-digest 后仍错误的 preserved_generation。

checkpoint 字段清单须与真实旧 checkpoint 的 updates/retirement 对齐，每个字段的改变都改变 request_digest；原生 Test-Json 在完整正控成功后逐项验证 durable/wire 缺字段及 ready/blocked_human/paused/done 反例。abort/abandon 分别验证 revision-0 never-published proof、receipt 优先只读恢复、非 prepared/commit_started_at/坏 lineage 拒绝 owner abort。legacy force 的 control absent/v1 与六类遗留 v2 authority（migration/publication/candidate/guard/receipt/reservation）交集都必须零 namespace 写拒绝；terminal receipt 也不能被 reset 当作 v1-only。该 suite 纳入 closure test_19，只证明冻结合同，不证明 actual legacy binary fence 或 Phase B/C runtime。
