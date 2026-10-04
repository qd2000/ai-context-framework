# WS027 initial live guard review-only drift 收口证据

起始 HEAD=`7b26fe706cc191f9cffd57c626eb084b9a464806`，branch=`codex/ws027-gate-b0-finalize-contract-freeze`；tracked 起始干净，仅两份既有 untracked。修复 fresh whole-Gate 余下单项 P1，不标 Gate B0 passed，不激活 ADR-0008，不开始 Phase B/C。

## 最小合同修复

Protocol §3.1 分支3去掉 workspace/HEAD/Effect 必须等于 prepare observation 的要求，继续严格验证 exact consumed initial guard revision=1、marker/package/proposal/identity/lineage、receipt absence、完整 fresh lookup CAS/clean/no pending 与六项 business target bytes/absence all-before。稳定、完整可证明但仅需 review 的新 untracked/WIP/HEAD 或已知 Effect 观察差异，允许唯一 metadata CAS publish_intent/1→published/2。未知/损坏/不稳定/超预算、third target、stale/identity/lineage/successor 漂移、未验证 external identity 与不能排除 concurrent local writer 仍零 metadata/business 写拒绝。

completion 保留真实 workspace_observation 与完整 typed effect_observation，review_required=true、routing=review、transaction freeze 与 write_authority_granted=false；initial guard/immutable prepare observation/package/marker 不变，不创建 operation、pending 或 durable observation record。只给 operation-result 增加一个可选字段引用既有 effect-snapshot schema；无新增 durable schema/字段，无 package/publication/guard digest 投影变更。completion/replay 中该字段由 Protocol 要求，其他结果保持兼容。

fresh review observation 是本 invocation 输出，不是历史批准。响应丢失只读保留首次 publication bytes/time/revisions，重新采样并报告当前真实 observation，三项 change lists 为空；不得用 prepare 观察覆盖当前 WIP/Effect 或清 review flag。未知 replay evidence 只报告未知并 fail closed/review，不撤回历史 metadata，也不授予权限。

published/2 后 exact prepared guard 可经既有 fresh owner abort proof（原 owner/capability/lease/generation、initial lineage、commit_started=false、六项 all-before）发布 owner_authorized_abort receipt 并完成责任、clear exact own guard；不需把新 WIP 改回 prepare fingerprint 或语义接受。外部 resolution 仍按当前 workspace/Effect 冻结 intent 并取得 fresh authority、完整 activation/Effect gates，metadata completion 不替代任何批准。本轮组合终态回归选择 owner abort 路径；不声称已执行外部 resolution 或生产流程。

## 确定性组合证据

focused regression 13项覆盖原8项安全矩阵与本轮5项新增/扩展：

- 真实 untracked content witness→component→fingerprint 变化，以及 HEAD 变化；原 package/digest 与六項 before-images 不变。
- drift→metadata completion→fresh owner abort→receipt durable→责任 durable→exact guard clear→terminal read-only replay。完整 receipt identity、canonical_result_digest/receipt_digest 独立复算；reservation/clean ledger 全额 future-GC responsibility 不减计；新 WIP、Effect、目标、owner-context 与 formal operation count 保留。
- receipt 与责任发布中断后只继续同 prefix；receipt/create 和 guard/delete 的 lookup authority 各 +1 authority revision、各 +2 record revision，最终 clean/pending=null、digest 正确，immutable receipt bytes 不变。
- metadata success 不替代当前 owner/Effect gate 或责任费用；owner 失效、fresh gate 拒绝、费用缺口均零写。
- 已知 submitted/nonterminal/external responsibility Effect 差异仅 metadata + review，未知 status/responsibility/terminality、unverified external identity、local writer 与 contract identity mismatch 均拒绝。
- response-loss 后 WIP/HEAD 再变，仅报告新的真实 review observation，metadata 不推进；public oracle 拒绝 no_action/normal_handoff/normal authority。5个完整 public schema 实例包含 completion/replay 正例及 routing/authority/Effect digest 类型反例。
- WIP review 与每个 third business target 的组合仍拒绝；既有 identity/lineage/proposal/stale lookup/receipt/successor 矩阵保留。

起始 HEAD 负控只 `git show` 读取已有 Protocol §3.1，具体 assertion 检出旧 prepare observation equality 与缺失 review-only drift 出口，exit=1；不是缺新 schema/fixture 的假负控。首次新夹具测试暴露排序后的 untracked witness index 未重绑定，已修正为按实际 path 重新绑定，未放宽底层 hash/witness 验证。初次 strict 检查因本证据文件尚未创建产生 broken link，文件落盘后重跑通过。

这些是 stdlib-only 合同 oracle、明确的外部 verifier fixture verdict 与原生 JSON Schema 验证。真实 state lock/CAS/durability、signature/credential、kill/reboot 和生产执行证明仍留 Phase B/C，不能替代独立 whole-Gate 接受。

## 验证（2026-10-04）

原生 PowerShell 7.6.4；外部命令均核对 `$LASTEXITCODE`。Python 路径前缀为 `docs/ai/reference/continuation-finalize/validation/`。

| command | result | exit |
|---|---|---:|
| `pwsh -NoLogo -NoProfile -File .../schema_instance_validation.ps1` | 36 concrete schemas + common，340 instances，5 copy assertions，3 dialect probes | 0 |
| `uv run python .../initial_live_guard_regression.py` | 13 tests | 0 |
| `uv run python .../initial_live_guard_regression.py --baseline-ref 7b26fe706cc191f9cffd57c626eb084b9a464806` | expected P1 review-drift contract assertion failure | 1（预期） |
| `uv run python .../closure_contract_regression.py` | 18 tests | 0 |
| `uv run python .../contract_regression.py` | 19 tests | 0 |
| `uv run python .../migration_contract_regression.py` | 12 tests | 0 |
| `uv run python .../p1_contract_regression.py` | 19 tests | 0 |
| `uv run acf check --strict --json` | ok=true，errors/warnings=[] | 0 |
| `git.exe diff --check` / `git.exe diff --cached --check` | 无 whitespace errors | 0 |
| `uv run acf workstream guard WS027 --files <下列8文件> --json` | 显式 files guard，ok=true，authoritative_for_completion=true | 0 |

## 精确 checkpoint 文件

- `docs/ai/reference/continuation-finalize/Protocol_State_Machine.md`
- `docs/ai/reference/continuation-finalize/Schema_Catalog.md`
- `docs/ai/reference/continuation-finalize/Test_Contract.md`
- `docs/ai/reference/continuation-finalize/schemas/operation-result.schema.json`
- `docs/ai/reference/continuation-finalize/validation/README.md`
- `docs/ai/reference/continuation-finalize/validation/initial_live_guard_regression.py`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/operation-result.cases.json`
- `docs/ai/reference/continuation-finalize/validation/Initial_Live_Guard_Review_Drift_Evidence.md`

两个既有 untracked 保留、未执行、未暂存：`.acf-b0-schema-probe.ps1` SHA256=`DB362D448B4C06FC09922A18D4EA0AB6D2E16F6E392ACF9838CBD167B5F74A5F`；`docs/ai/reference/continuation-finalize/validation/_tmp_refresh_vector.py` SHA256=`D36EC38FE9739ADB9C8518894924B56D3B2DA5B444A757818A46297B7040B32C`。本轮唯一短期 fixture generator 只写指定 cases 文件，随后已删除，未进入 checkpoint。

本轮有界 P1 修复及指定检查完成；仍待独立 whole-Gate 复审。ADR-0008 保持 Proposed，Gate B0 未标 passed，Phase B/C 未启动。
