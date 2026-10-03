# WS027 c3d6e7 两项 P1 合同修复证据

起始 tracked HEAD：`c3d6e7f5d64bd418b1ea137429ad518895b0a20d`，branch=`codex/ws027-gate-b0-finalize-contract-freeze`。起始 tracked 工作区无修改。范围只在 WS027 的 `docs/ai/reference/continuation-finalize`；无 Phase B/C implementation、无新 runtime dependency。ADR-0008 政策允许原 owner precommit abort、禁止 active resolution 回退及外部 authority 伪造，与本修复相容，保持 Proposed。

## 修复与证据

P1-A：Protocol §1.2 将三个 original recovery/review 状态经 fresh owner/all-before/initial-publication lineage proof + same-lock full CAS 恢复 prepared，再 fresh owner abort。commit_started=true、active resolution、successor 和 stale proof 均拒绝。publication 绑定 initial guard-history/1.json，后续 guard 使用 previous_guard_digest hash 链；不再把初始 revision=1 proof 与当前 advanced prepared digest/revision 误作相等。workspace WIP 不需要被语义接受才能 abort。

P1-B：Protocol §4.1 与 Catalog 精确冻结已激活 exact-plan 的 fresh authority/reauthorization domain、完整签名投影、受信 evidence、credential/revocation epoch、immutable create-if-absent、同锁 fresh-CAS consumption、response-loss/crash replay 与 terminal audit。guard consumed pointer 和 history 标识实际消费；receipt 绑定原 package、原 activation authority、已消费链与最后 effective authority。operation/resolution/intent/manifest/plan/package 均不替换，original 不重开。

## 本轮 gates（2026-10-04）

在 checkout 根目录通过原生 PowerShell 7 / `uv run` 执行；每个外部命令检查 `$LASTEXITCODE`。

| command | evidence | exit |
|---|---|---:|
| PowerShell `schema_instance_validation.ps1` | 33 concrete schemas；268 instances；5 copy assertions；3 dialect probes | 0 |
| `migration_contract_regression.py` | 11 tests | 0 |
| `closure_contract_regression.py` | 18 tests；test_18 执行6项 P1 cases | 0 |
| `contract_regression.py` | 19 tests | 0 |
| `p1_contract_regression.py` | 6 tests + fixed positive/negative mutations | 0 |
| `uv run acf check --strict --json` | ok=true；errors/warnings 为空 | 0 |
| `git.exe diff --check` | 无 whitespace error | 0 |
| `uv run acf workstream guard WS027 --files <下列17个文件> --json` | mode=files；ok=true；authoritative_for_completion=true；violations/out_of_scope/conflicts 为空 | 0 |

显式 WS027 guard 已覆盖下列全部17文件；提交前再检查精确 staged file 集，禁止混入未知/untracked 文件。本文件不代替 CLI 返回的执行证据。

## 固定历史负控

`p1_contract_regression.py --baseline-ref c3d6e7f5d64bd418b1ea137429ad518895b0a20d` 实际 exit=1，恰好两项 semantic assertions 失败：原 needs_recovery 无 prepared 恢复边，以及旧已存在 resolution-reauthorization schema 没有消费协议。`--negative-controls` 实际 exit=0，确认全部三 original recovery/review states 均无 exact prepared 边、published guard schema 固定 revision=1 却要求等于 advanced current guard，以及旧已有 reauthorization record 缺少 canonical projection/guard consumption/audit。只读 Git object；任何 existing-file 缺失或读取错误均失败，不算检测成功。首轮检测器使用 substring 匹配而误把 resolution_prepared 当 prepared 的问题已修为 exact enum token；负控重跑得到上述结果。

## Changed files

所有路径相对于 `docs/ai/reference/continuation-finalize/`：

- [Protocol_State_Machine.md](../Protocol_State_Machine.md)
- [Schema_Catalog.md](../Schema_Catalog.md)
- [Test_Contract.md](../Test_Contract.md)
- `schemas/guard-publication.schema.json`
- `schemas/resolution-reauthorization.schema.json`
- `schemas/terminal-receipt.schema.json`
- `schemas/transaction-guard.schema.json`
- [validation/README.md](README.md)
- [validation/Schema_Instance_Evidence.md](Schema_Instance_Evidence.md)
- [validation/P1_Fix_Evidence.md](P1_Fix_Evidence.md)
- `validation/p1_contract_regression.py`
- `validation/closure_contract_regression.py`
- `validation/closure_golden_vectors.json`
- `validation/cleanup_seed_golden.json`
- `validation/schema-instances/resolution-reauthorization.cases.json`
- `validation/schema-instances/terminal-receipt.cases.json`
- `validation/schema-instances/transaction-guard.cases.json`

## 保留与 handoff

未知/untracked 文件不修改、不暂存：`.acf-b0-schema-probe.ps1`（SHA256 `DB362D448B4C06FC09922A18D4EA0AB6D2E16F6E392ACF9838CBD167B5F74A5F`）、`validation/_tmp_refresh_vector.py`（SHA256 `D36EC38FE9739ADB9C8518894924B56D3B2DA5B444A757818A46297B7040B32C`）。验证脚本没有引入依赖或执行真实事务。

本有界修复无已知未解决失败；仍需 fresh independent whole-Gate review。真实 signature/evidence verification、durable create-if-absent/CAS/kill/reboot、legacy binary、wrapper 与生产 dogfood 证据仍由授权后的 Phase B/C 实现提供。本文件不是 Gate B0 PASS 或 Phase B 授权。
