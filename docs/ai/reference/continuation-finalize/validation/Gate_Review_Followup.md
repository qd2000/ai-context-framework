# WS027 guard / cleanup 有限复审响应

串行起始 HEAD：`eca72cabdb108ebb836906633fda650e6c9c43a5`。本轮只处理 Host 指定的两个剩余合同阻断和实例覆盖缺口。ADR-0008 保持 Proposed，不裁定 GATE_B0_PASS，不实现 Phase B/C。

| 项目 | 合同修复 / 固定证据 |
|---|---|
| guard state/active-plan | transaction-guard 明确 prepared/committing/resolution_candidate→original/null；resolution_prepared/resolution_committing→resolution/non-null；Protocol §2 保留 recovery/review pointer 与不回退规则，限制不兼容状态边。实例三个 original state 各正/反例，两个 resolution state 各正例及 wrong original/missing ID 反例；closure test_10 直接断言实际 schema 条款 |
| cleanup_intent_digest | Catalog Closure 精确11字段、domain cleanup-intent.v1、record schema_version 排除和 seed 扁平化；package identity + cleanup_intent_source 与 cleanup record 投影必须相同。cleanup_seed_golden.json 冻结 wire_hex/SHA256、package/receipt/cleanup 绑定；closure test_11 重算、逐字段改变、排除字段不变与 identity/intent/receipt mismatch 反例 |
| query no-write / incomplete | operation-result 将既有 queried 只读合同投射为 changed_files/runtime_changed_files maxItems=0；不限制诊断 planned_runtime_changes。operation-result.cases 的 query-no-write 与两个独立写入反例；lookup-incomplete-no-authoritative-result 正例及 wrong existence/routing/exit/formal creation 四反例；保留历史 query 的既有合同 |
| migration stage / activating | migration 的五个 valid early-prefix 原例保留；新增每一前缀独立 staged_control_digest/staged_receipt_digest null↔digest 反例，prepared 缺两个 digest 反例；control activating null 正例与非 null 反例。未改 migration/control schema |
| aborted receipt / resolution modes | terminal-receipt 的 resolution-aborted 正例及 business/domain/authority 三独立反例；resolution-intent/plan 对三种 mode 各有完整正例和 target 反例；未修改既有 mode/domain 合同 |
| before-image / delete-after | original-plan/package、resolution-intent/plan 各独立删除 present-before digest/blob 字段的反例；original-plan delete-after 的 present image、非 null digest/blob 三反例。既有合法 lease delete positive 保留 |

本轮新增实例是完整、可审阅的固定 JSON，不由验证 harness 生成。两个 Python regression 及 closure oracle 均为有界 stdlib 合同断言，不是通用 JSON Schema 引擎；真正实例验证由已安装 PowerShell 7 Test-Json 执行。common 仍只作为 shared defs。

第一次实例复跑拒绝了一个错误构造的正例：已证明 terminal receipt 与 operation_existence=unknown 相矛盾。已改为不带已证明历史结果的 incomplete 正例；未改变既有历史结果→present 规则，原四个独立负例保留。复验156实例通过。

## 命令与验收

在 checkout 根目录执行，下列脚本均位于 `docs/ai/reference/continuation-finalize/validation/`：

```powershell
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File docs/ai/reference/continuation-finalize/validation/schema_instance_validation.ps1
uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py
uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py --followup-only --baseline-ref eca72cabdb108ebb836906633fda650e6c9c43a5
uv run python docs/ai/reference/continuation-finalize/validation/migration_contract_regression.py
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py
uv run acf check --strict --json
git.exe diff --check
```

2026-10-03 实际验证：实例正控已通过（25 concrete + common shared defs、156 instances、3 probes / exit0）；closure 11项、migration 10项、public 16项正控 exit0。eca72cab followup-only 负控两个预期 failure / exit1，明确抓住缺 guard 状态约束与缺精确 cleanup 投影，非新增文件读取失败。strict ACF 无 error/warning / exit0；git diff --check / exit0；显式20文件 WS027 guard / exit0，无越界、冲突或 violation。提交采用下面同一完整文件集，提交前再次检查暂存 diff。

## 文件集与 handoff

本轮仅改 continuation-finalize：Protocol_State_Machine.md、Schema_Catalog.md；schemas 下 transaction-guard/operation-result；validation 下 closure_contract_regression.py、closure_golden_vectors.json、cleanup_seed_golden.json、README.md、Schema_Instance_Evidence.md、本记录；schema-instances 下 cleanup/control-v2/migration/operation-result/original-plan/resolution-intent/resolution-plan/terminal-receipt/transaction-guard/transaction-package 十份 cases。共20文件，使用同一精确清单做 guard 和暂存。原 egg-info stat-only 与 Host probe 保留，不纳入提交。

交给独立 Reviewer 复核本轮两个修复与实例证据，再由 Host 汇入 Gate B0 裁决。签名验权、真正 query 零写、fresh CAS、cleanup replay、kill/reboot/Windows durability 和实际 legacy binary matrix 仍是 Phase B/C 的实现/执行证据；本轮静态向量与 shape 验证不替代它们。

## Whole-Gate final blocker：activated resolution review recovery

Fresh whole-Gate Reviewer 在 `11b46768de909a2c4e066262222e63e5e0ed0387` 发现一项 HIGH：已激活 resolution 可从 `resolution_prepared/resolution_committing` 进入 `needs_review`，但旧转换表没有保持同一 resolution pointer 的合法恢复出口；`commit_started=true` 时 ordinary abort 又被永久禁止，因此可形成 guard/reservation 无法收口的状态机死路。

本轮最小修复冻结两条同 identity 恢复边：已激活 resolution 且 `commit_started=false` 时，fresh review-exit gate 通过后 `needs_review→resolution_prepared`；`commit_started=true` 时 `needs_review→resolution_committing`。两条边均要求同锁 fresh CAS 比较 operation/epoch/revision/resolution/active plan+package，重验 immutable intent→authority→plan→package、authority、workspace/effect 与逐 target resolution-current/approved-after 二态；任一漂移或 unknown third state 都保持 `needs_review`、零业务写。禁止回退 original、重新进入 resolution_candidate、创建替代 resolution 或恢复 ordinary abort eligibility。

`closure_contract_regression.py::test_12_activated_resolution_review_recovery_reachability` 固定该 reachability 合同，并把本项纳入 `--followup-only`；以 `11b4676` 为 baseline 的负控必须失败，当前候选必须通过。此修复只关闭状态机冻结缺口，不代表 Phase B/C runtime 证据或整个 Gate B0 自动通过；仍须 fresh whole-Gate 独立复审。
