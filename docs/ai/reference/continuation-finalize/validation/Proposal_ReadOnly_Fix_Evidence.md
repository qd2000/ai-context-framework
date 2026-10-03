# WS027 99cfd3f proposal / read-only 两项有界修复证据

起始 HEAD：`99cfd3fe818ac26c0b9afbab0ba24743c5d81185`；branch=`codex/ws027-gate-b0-finalize-contract-freeze`。起始 tracked 工作区干净，两个既有 untracked 文件保留。本轮仅修改 ADR-0008、Decisions_Index 与 continuation-finalize 内的合同、schema、fixture、oracle 和本证据；ADR 保持 Proposed。

## 修复

1. Protocol §1.2 / §4.1：proposal 以 `guard-history/<revision>/<guard_digest>.json` create-if-absent 发布。同 revision 的不同 proposal 共存；只有 live guard 的 revision/digest 与 previous_guard_digest 反向链标识已消费历史。初始 publication locator 使用 revision=1 + published_guard_digest。相同摘要重试保留首次 updated_at/完整 canonical bytes，异 bytes 冲突不覆盖。A 在 CAS 前中断后失效，不阻止不同外部批准 B 基于未变 predecessor fresh validation/CAS；B 消费后 A stale，不纳入权限或 receipt audit。guard-publication schema description 与 Catalog 同步，无新增 digest 投影或 authority plan。
2. Protocol §12 / operation-result schema：queried（status/find/diagnose）及 replayed 的 `changed_files`、`runtime_changed_files`、`planned_runtime_changes` 均必须为空，成功与非零结果一致；诊断建议使用 next_actions。新增13个完整 schema examples，公共 oracle 同步三列表约束及正反例，closure 同步固定 schema 断言。

## 确定性覆盖

P1 新增3项 tests：合同路径约束、original recovery A 中断/B 消费、exact-plan reauthorization A 中断/B 消费。内存中的 proposal store 和 live pointer 是有界合同 oracle；检查 A/B 同 revision 不同 locator、A 的 bytes 保留、fresh proof 失败零消费、B 正常消费、A stale、最大未消费 revision 不影响 live history、chain 缺失/摘要错误拒绝、exact bytes replay/时间冲突、receipt 只审计 B。closure test_18 同时执行全部9项 P1 cases。

operation-result examples 覆盖 operation-status/find/diagnose 的成功和 lookup-incomplete/4，以及 replayed 的成功和 internal_error/70；只改非空 planned_runtime_changes 必须拒绝。已有两项实际变更列表反例保留。公共 oracle 另逐项拒绝三列表的非空值。

## 验证（2026-10-04）

从 checkout 根目录以原生 PowerShell 7 / `uv run` 执行，每个命令检查 `$LASTEXITCODE`。

| command | evidence | exit |
|---|---|---:|
| `pwsh -NoLogo -NoProfile -File docs/ai/reference/continuation-finalize/validation/schema_instance_validation.ps1` | 33 concrete schemas + common；281 instances；5 copy assertions；3 dialect probes | 0 |
| `uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py` | 9 tests | 0 |
| `uv run python docs/ai/reference/continuation-finalize/validation/migration_contract_regression.py` | 11 tests | 0 |
| `uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py` | 18 tests；test_18 包含 P1 9项 | 0 |
| `uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py` | 19 tests | 0 |
| `uv run acf check --strict --json` | ok=true；errors/warnings 为空 | 0 |
| `git.exe diff --check` / `git.exe diff --cached --check` | 无 whitespace error | 0 |
| `uv run acf workstream guard WS027 --files <下列13文件> --json` | mode=files；ok=true；authoritative_for_completion=true；无越界/冲突 | 0 |

closure 首次运行因旧 two-list 结构期望失败，修为 three-list 后通过；没有放宽 schema。P1 首轮新增夹具的 expected_commit_started/previous pointer 与 constructed guard 不一致，已对齐；reauthorization consumption 同状态 revision 边与普通状态迁移分别断言。修复后的完整 P1/closure 重跑通过。

## 固定基线负控

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --followup-only --baseline-ref 99cfd3f
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py --baseline-ref 99cfd3f
```

实际均 exit=1，且各恰好一项具体断言失败。前者检测旧 Protocol 的 revision-only proposal locator；两个有界 A/B oracle 仍通过。后者检测旧 operation-result 实际 queried/replayed schema 条款只有 changed_files/runtime_changed_files 的 maxItems=0。缺失文件、Git 读取失败、坏引用或解析错误不计作负控。只读 `git show`，未 checkout/reset。

## 精确文件集

- `docs/ai/decisions/ADR-0008.md`
- `docs/ai/reference/Decisions_Index.md`
- `docs/ai/reference/continuation-finalize/Protocol_State_Machine.md`
- `docs/ai/reference/continuation-finalize/Schema_Catalog.md`
- `docs/ai/reference/continuation-finalize/Test_Contract.md`
- `docs/ai/reference/continuation-finalize/schemas/guard-publication.schema.json`
- `docs/ai/reference/continuation-finalize/schemas/operation-result.schema.json`
- `docs/ai/reference/continuation-finalize/validation/README.md`
- `docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py`
- `docs/ai/reference/continuation-finalize/validation/contract_regression.py`
- `docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/operation-result.cases.json`
- `docs/ai/reference/continuation-finalize/validation/Proposal_ReadOnly_Fix_Evidence.md`

## 保留与验收边界

既有 untracked 不修改、不执行、不暂存：`.acf-b0-schema-probe.ps1`，SHA256=`DB362D448B4C06FC09922A18D4EA0AB6D2E16F6E392ACF9838CBD167B5F74A5F`；`docs/ai/reference/continuation-finalize/validation/_tmp_refresh_vector.py`，SHA256=`D36EC38FE9739ADB9C8518894924B56D3B2DA5B444A757818A46297B7040B32C`。提交后核对 hash 与剩余状态。

本轮为 documentation/schema/test-contract checkpoint。没有 runtime executor、新依赖、真实签名验证、durable CAS/kill/reboot 或生产 wrapper 证明；不宣称 whole-Gate B0 PASS，不授权 Phase B/C。独立 whole-Gate review 与授权后的实现证据仍待后续完成。旧 P1_Fix_Evidence / Gate_Review_Followup 中的 revision-only locator、two-list 与诊断计划规则仅描述历史基线，当前规则以上述唯一 Protocol/schema 为准。
