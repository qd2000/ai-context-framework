# WS027 Migration H1–H3 有界修复记录

- 输入：Host 核实的独立评审 `agt_fe9245fb` / `exec_62e5731ee24e491791e5805a67f1f623`，固定审查 HEAD `311a7b06276ddb6f8c2ed574bfd01f6c62dedec6`，裁决 `MIGRATION_CONTRACT_REVIEW_NEEDS_FIX`。
- 本轮起始 HEAD：`5a7301f81aecf19d8b4de266527c1588c307f8e5`。其 migration 段未修改；本轮仅修复以下三个 migration HIGH，不重新审查其他 Gate B0 主题。
- fresh identity：WS027 branch/common-dir/registry/reservation 匹配，ACF verify clean=true，仅原四个 egg-info stat-only；continuation task_count=0，会话无子 agent。本轮不写 runtime ledger。
- 状态：static 合同修复候选，ADR-0008 继续 Proposed；修复仍需独立 Reviewer 复核，不构成 GATE_B0_PASS 或 Phase B/C 实施授权。

| finding | 本轮修复 | 有界可执行证据 |
|---|---|---|
| H1：正常早期 staging 在 Protocol 无持久 state 授权 | Protocol §9 逐一固定五个 early prefix 正常 state=needs_recovery；needs_review 为阻断例；Schema 显式前缀/state/nullability，所有推进须同 identity fresh 验证/CAS | test_h1_protocol_every_normal_early_prefix；test_h1_schema_clause_and_prefix_positive_negative；每个前缀拒绝 prepared/activating/enabled、错误 artifact digest 和 v2 authority |
| H2：staged/final receipt shape、精确投影/domain 未定义，可能自引用或 control 反向环 | 两份 typed receipt schema；Catalog 冻结 staged control、staged/final receipt 精确 fields/domain/exclusions；mutable control/intent record digest 仅用于 CAS；完成态三处 final receipt digest 相等 | test_h2_precise_catalog_projections_and_typed_schemas；test_h2_golden_canonical_bytes_hash_and_stage_to_final；test_h2_no_self_or_reverse_cycle_and_exclusion |
| H3：已有 activating+receipt 分支缺 fresh compare/CAS 和 immutable replay 合同 | 加强现有分支；Protocol §9.3 同锁核对 control+intent+receipt identity/state/revision/record digest；create-if-absent，同 identity/digest/payload 只读重用，异 payload/坏自报 digest 拒绝；另一 worker 的 needs_review 不能被 stale enabled 覆盖 | test_h3_protocol_fresh_expected_and_publication_contract；test_h3_stale_m3_needs_review_identity_and_aba_rejection；test_h3_receipt_replay_and_same_id_different_payload_rejection；test_h3_completion_prefixes_and_three_digest_binding |
| H4：v1 migration 未保存完整 config，M2 后 v1 被替换会丢失 M3 重建来源 | 增加 typed task-local source snapshot、config-v2 authority、17-field mapping-v1、内容 digest 与 revisioned config record；M1 durable publication 在 M2 前完成，M3 只从 snapshot/config 恢复；加入 non-default、missing/corrupt/drift/omission 与 M2 interrupt cases | test_h4_nondefault_mapping_missing_corrupt_drift_omission_and_m2_interrupt；schema-instance cases 覆盖 typed source/config/mapping 正反例 |

## Fixed-candidate 复验命令与预期

在 checkout 根目录用原生 PowerShell 执行，并检查 `$LASTEXITCODE`：

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/migration_contract_regression.py
uv run python docs/ai/reference/continuation-finalize/validation/migration_contract_regression.py --negative-controls --baseline-ref 81999cdd50acdde7cf02e3492b9a8bbafd0460c0
uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py --negative-controls --baseline-ref 81999cdd50acdde7cf02e3492b9a8bbafd0460c0
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py
uv run acf check --strict --json
git.exe diff --check
```

migration H1–H3 的历史正控为 10 tests / exit=0，既有 public regression 当时为 11 tests / exit=0。当前叠加 H4 后，migration 正控为 11 tests / exit=0，public 正控为 18 tests / exit=0；H4 测试实际比较非默认 17-field 映射，拒绝缺失/损坏 source、config omission、mapping omission 与 M2 drift，并从 control-v2 已替换 v1 的中断前缀恢复。当前 fixed-head 负控使用 `--negative-controls --baseline-ref 81999cdd50acdde7cf02e3492b9a8bbafd0460c0`，预期 exit=0 并明确报告旧 formula、旧 migration bindings/发布顺序及 queried-only no-write 被检测；它经 `git show` 读取 baseline 已有合同，不以新增文件缺失作为失败理由。H1–H3 原始 baseline mutation 与 golden 记录仍是历史证据，不覆盖本轮 H4。

golden 文件固定保存真实 canonical UTF-8 文本（115/784/868 bytes，无 BOM/结尾换行）与独立预期 SHA-256：

| digest | SHA-256 |
|---|---|
| staged_control_digest | ddae7da7a22985ff533fcd2f078bd250bafb0c54e3d1b53476ae2470978f921f |
| staged_receipt_digest | 86bf487c80458ed79fa16089c366691a10f31bb7281d5dcc1baeebddee0636a7 |
| final receipt_digest | 06be335c0e6d85ac67b0811bcc109ebf65e1546584cd2ece86b647468d1ea035 |

提交前还需对本轮完整文件清单执行 WS027 显式 `workstream guard --files ... --json`；实际执行结果由本轮交付报告给出。

## 验证边界与 handoff

脚本 stdlib-only，只读已命名 schema 条款/协议矩阵/投影与固定 fixture，不执行 migration，不新增依赖，不提供通用 Schema 引擎或完整 Draft 2020-12 实例验证。固定规范 oracle 的通过只证明本轮合同一致性及负例敏感性，不代表生产实现具备锁/CAS/原子发布能力。

实际 Phase B 的每前缀 kill/restart、Windows durability 和 actual legacy binary/subprocess barrier 尚未实现或执行；并发 stale-M3 和 receipt replay 的真实文件系统测试仍是后续实现证明。Host 下一步安排独立 Reviewer 对 H1–H3 修复复核，再纳入完整 Gate B0 裁决；本记录不替代该裁决。
