# WS027 final two P1 contract checkpoint

起始 HEAD：`1d87e6e2e1435b619730260e9fa91842dcdbcecb`。仅处理用户指定两项 Gate B0 P1；ADR-0008 仍 Proposed，没有 Phase B/C runtime，也不作整个 Gate B0 独立通过裁决。

## 合同结果

1. Protocol §3.2 冻结原 owner invalid 的首次 publication crash prefix：publish_intent/1、guard absent、all-before，在 clean/no pending 或 exact guard/create pending 下，以 fresh 外部签名批准→同 operation/epoch 的 cancelled/2 fence→aborted/externally_cancelled_guard_publication receipt 收口。批准与原 proposal、source publication/lookup、完整 before targets、workspace/effect 绑定。fence 前批准失效零写拒绝，fence 后只完成已消费 decision；receipt/责任恢复保持 business/owner writes=0，不 revoke 原 owner、不新建 operation、不冒用 abandon/owner abort/update cancellation。没有批准仍 fail closed，有 live guard 则沿原 prepared/resolution 合同。
2. Schema Catalog 给出 prepared_workspace_snapshot_digest 与 measurement_digest 的完整 typed source、独立 versioned domain、精确 projection/exclusions、locator、bottom-up recompute/binding、fresh admission 与 replay 规则。workspace input 从 content witnesses→七个 component digests→fingerprint/full snapshot→package；capacity input 从同一 NTFS sampler 的 quota-aware证据→measurement→reservation entry/费用→ledger。total_bytes 是 GetDiskFreeSpaceExW 的 caller/quota-aware total，不能错误要求 volume_free_bytes≤total_bytes；fixed 正例故意覆盖该 quota 情形。不可相信已存 parent digest 或跳过缺失 leaf evidence。

## 确定性证据

`final_p1_golden_vectors.json` 固定 full typed records、canonical wire bytes/hash、24 个具体 negative binding vectors。6 族 oracle 纳入 P1，再由 closure test_18 纳入完整运行；native Test-Json 额外验证这些 full leaf/parent/recovery records。覆盖 approval/fence/clean/receipt pending/receipt durable 中断、exact pending 清理、响应丢失只读 replay、stale create worker 与 consumed guard 竞争、third-state/authority/CAS/预算拒绝。新的 signature verdict 明确绑定签名 bytes 与 exact payload hash；self-consistent forged digest 不能代替外部批准。

新增字段使旧 publication/marker/receipt/cleanup golden 需要同步复算。原生负例发现 marker 的 missing-binding 反例在刷新时被误补 required 字段；已恢复该缺失反例，保留原测试目标。所有最终正控均须通过，不能把 native validator/解析错误算作反例成功。

## 验证结果

在本 checkout 使用原生 PowerShell 7.6.4 / uv；各命令显式检查 `$LASTEXITCODE`。

| 检查 | 结果 | exit |
|---|---|---:|
| `pwsh -NoLogo -NoProfile -File .../schema_instance_validation.ps1` | 36 concrete schemas；335 instances；5 copy assertions；3 dialect probes | 0 |
| `uv run python .../closure_contract_regression.py` | 18 tests（内含完整 P1） | 0 |
| `uv run python .../contract_regression.py` | public 19 tests | 0 |
| `uv run python .../migration_contract_regression.py` | 12 tests | 0 |
| `uv run python .../p1_contract_regression.py` | 19 tests（内含 final 6族） | 0 |
| `uv run python .../p1_contract_regression.py --final-p1-only` | 2 tests / final 6族 | 0 |
| `uv run python .../p1_contract_regression.py --final-p1-only --baseline-ref 1d87e6e2e1435b619730260e9fa91842dcdbcecb` | 两项 existing-contract 缺口各自失败；只读旧 Git objects，无 missing-file/工具错误 | 1（预期） |
| `uv run acf check --strict --json` | ok=true；errors/warnings=[] | 0 |
| `git.exe diff --check` / `git.exe diff --cached --check` | 无 whitespace error | 0 |
| `uv run acf workstream guard WS027 --files <下列29文件> --json` | mode=files；ok=true；authoritative_for_completion=true；violations/out_of_scope/conflicts=[] | 0 |

交付最后已执行 strict ACF、working/staged diff checks，再以以下 exact staged tracked 文件集执行 `acf workstream guard WS027 --files ... --json`。本页回填结果后再次执行 strict/diff/同一文件集 guard，再提交 checkpoint；新文件显式暂存后才计入 exact tracked write-set，不将既有 untracked probe/temp 加入 guard 或 index。

## 精确文件集（29）

- `docs/ai/decisions/ADR-0008.md`
- `docs/ai/reference/update-plan/ACF_Scheduled_Writer_Reliability_Final_Plan.md`
- `docs/ai/reference/continuation-finalize/Protocol_State_Machine.md`
- `docs/ai/reference/continuation-finalize/Schema_Catalog.md`
- `docs/ai/reference/continuation-finalize/Test_Contract.md`
- `docs/ai/reference/continuation-finalize/schemas/common.schema.json`
- `docs/ai/reference/continuation-finalize/schemas/guard-publication.schema.json`
- `docs/ai/reference/continuation-finalize/schemas/initial-guard-cancellation.schema.json`
- `docs/ai/reference/continuation-finalize/schemas/storage-measurement.schema.json`
- `docs/ai/reference/continuation-finalize/schemas/reservation-ledger.schema.json`
- `docs/ai/reference/continuation-finalize/schemas/terminal-receipt.schema.json`
- `docs/ai/reference/continuation-finalize/schemas/transaction-package.schema.json`
- `docs/ai/reference/continuation-finalize/validation/README.md`
- `docs/ai/reference/continuation-finalize/validation/Final_P1_Evidence.md`
- `docs/ai/reference/continuation-finalize/validation/cleanup_seed_golden.json`
- `docs/ai/reference/continuation-finalize/validation/closure_golden_vectors.json`
- `docs/ai/reference/continuation-finalize/validation/final_p1_golden_vectors.json`
- `docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py`
- `docs/ai/reference/continuation-finalize/validation/contract_regression.py`
- `docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py`
- `docs/ai/reference/continuation-finalize/validation/final_p1_regression.py`
- `docs/ai/reference/continuation-finalize/validation/schema_instance_validation.ps1`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/candidate-marker.cases.json`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/guard-publication.cases.json`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/initial-guard-cancellation.cases.json`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/storage-measurement.cases.json`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/reservation-ledger.cases.json`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/terminal-receipt.cases.json`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/transaction-package.cases.json`

## 保留与验收边界

既有 `.acf-b0-schema-probe.ps1`、`validation/_tmp_refresh_vector.py` 保持原 bytes、untracked、unstaged，SHA256 分别为 `DB362D448B4C06FC09922A18D4EA0AB6D2E16F6E392ACF9838CBD167B5F74A5F`、`D36EC38FE9739ADB9C8518894924B56D3B2DA5B444A757818A46297B7040B32C`。这是一份可复核合同 checkpoint，实际锁/CAS、Windows kill/reboot、真实外部签名/credential store、sampler 与生产执行证明仍属后续授权的 Phase B/C。合同门禁不替代 fresh whole-Gate 独立评审。
