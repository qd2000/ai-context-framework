# WS027 四项历史 P1 重新核验 checkpoint

日期：2026-10-04。起始 HEAD：`5f8501817394c542c3ba464cc045e58e20335cf0`；分支：`codex/ws027-gate-b0-finalize-contract-freeze`。本轮仅在 WS027 已声明的 `docs/ai/reference/continuation-finalize` authority scope 写入。未修改实现、master、全局 Task_Plan、Workstream 状态或发布状态；ADR-0008 仍为 Proposed。

## HEAD / WIP 与实现身份

进入时跟踪文件 staged/unstaged 均无改动，唯一 untracked 为 `validation/_tmp_update_caller_fixture.py`。已逐行检查：脚本只将 caller-request 首个 fixture 的 checkpoint.status 设为 running，然后重算 canonical payload base64 与 domain-separated request_digest 并重写该 fixture。现有 HEAD caller fixture 已为 running，且通过 closure 的完整 bytes/digest 校验。该辅助脚本不是本轮交付物，没有运行、覆盖、删除或暂存；前后 SHA256 必须保持 `1B2073796CF16ED8967752B0AFC64E8DC05BB6B864FB5256C54AC79028F6659A`。

当前实现仍为 Phase A/v1：HEAD 的 `ai_context_framework/commands` tree 为 `aa46d9b2b90f67051990a095c4df46fb7c396a59`，`ai_context_framework/runtime.py` blob 为 `d13c3557925ad8b405fd2866e2e8d3bcb345af1b`，与 Legacy Writer Matrix 的 Phase A lineage 一致。源码 `_load_control` 在 `commands/continuation.py`，读取可缺省 generation、work-selection 和 timing defaults；旧 checkpoint 支持追加及 exact retirement；`commands/continuation_setup.py::continuation_init_command` 的 force 路径仍没有 v2 shared-lock namespace fence。本轮不执行该 mutation，也不把合同中的 fence 当成已实现能力。

主检出全局 Task_Plan 的四项 P1 证据明确绑定旧 HEAD `3c72a1567`。当前 HEAD 已包含 `f18d4e7` 的四项合同修复、后续 publication/recovery/reservation 收口、`2f12e94` 的 loader parity / init-force 临界区补齐及 `5f85018` 的 complete effect/final-handoff 映射。全局旧结论不能直接作为当前候选裁决；该文件不在本轮 write_scope，保持原样。

## 四项逐项结果

| 历史 P1 | 当前合同证据 | 当前有界结论与回归 |
|---|---|---|
| v1 config 保留，generation / legacy defaults | Protocol §9 / §9.3；Catalog Migration projections；migration-source-control 的 raw optional fields；mapping 的 runtime_field_mappings；control-v2.preserved_generation | 合同已闭合。完整 raw snapshot 不补默认，effective 17-field config 重现 loader defaults，generation 缺省仅在 target 取 0。migration H4 覆盖 legacy/custom、原值/缺字段与 M2/M3；新增真实源码内存对照覆盖 standard/long-running、七个 renew 边界及 generation 缺省/0/41、非法输入和自洽错误 generation digest。 |
| complete handoff checkpoint | Protocol §4.1；checkpoint-payload 与 finalize-request-wire；Catalog request_digest | 合同已闭合。11 个 wire fields 全部显式提供，normalization 只注入 durable schema_version。旧 checkpoint AST 字段 inventory 与新字段集合对齐；逐字段改变都改变 request_digest；native validator 新增 23 个缺字段、8 个非法 status、2 个完整正控。修正 wire 反例的过时 rationale：拒绝 target_disposition，但合法 original waiting_external/reconciling 也可映射 released_to_reconciling。 |
| durable abort-vs-abandon / recovery | Protocol §1.1 / §1.2 / §3 / §7 / §8；guard-publication、marker、terminal receipt、cleanup/reservation projections | 合同已闭合。abandon 仅 revision-0 not_attempted + exact identity/all-before/无 guard/receipt；owner abort 仅 prepared/original、fresh owner、commit_started=false/null 和合法 lineage。receipt→责任 durable→exact own guard clear 顺序明确，operation_owned reservation 继续计费作为 future-GC responsibility，避免 guard/GC 循环。closure 6/14/16、完整 P1 suite 及新增交集覆盖；首次 publish_intent 外部 cancellation 保持独立 domain。 |
| legacy continuation init --force fence | Protocol §9.2；Legacy Writer Matrix；ADR；counterexamples | 合同已闭合，实际 binary fence 尚未实施/实跑。共享 lock 必须先于 mkdir/write/replace/unlink 且覆盖完整判定，force 不得绕过；旧 binary 不能证明隔离则禁止 activation。新增 control absent/v1 × 六类遗留 v2 authority 反例，即使 terminal receipt 或 inactive reservation 也不能当作可重置的 v1-only namespace。 |

`four_p1_reverification.py` 只提取并编译选定现有纯 loader/helpers/constants，`_read_json` 替换为返回 deep-copy raw source 的内存 stub；不 import 实现 runtime，不创建/写入 task store。oracle/fixture 的零写预期是合同判据，不能冒充 actual binary namespace before/after 实测。closure test_19 纳入 focused 4 tests；历史 `--baseline-ref` 模式显式跳过此 current-source 对照，避免混用当前源码和旧对象证据。

## 本轮精确文件集（8）

- `docs/ai/reference/continuation-finalize/Test_Contract.md`
- `docs/ai/reference/continuation-finalize/validation/README.md`
- `docs/ai/reference/continuation-finalize/validation/Four_P1_Reverification.md`
- `docs/ai/reference/continuation-finalize/validation/four_p1_reverification.py`
- `docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py`
- `docs/ai/reference/continuation-finalize/validation/legacy-init-force-counterexamples.json`
- `docs/ai/reference/continuation-finalize/validation/schema_instance_validation.ps1`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/finalize-request-wire.cases.json`

## 验证

使用原生 PowerShell 7.6.4 / uv；各外部程序显式检查 `$LASTEXITCODE`。

| 命令（validation 前缀省略） | 结果 | exit |
|---|---|---:|
| `uv run python -B .../four_p1_reverification.py` | 4 tests | 0 |
| `uv run python -B .../closure_contract_regression.py` | 19 tests，内含完整 P1 与新 focused suite | 0 |
| `uv run python -B .../migration_contract_regression.py` | 12 tests | 0 |
| `uv run python -B .../contract_regression.py` | public 19 tests | 0 |
| `pwsh -NoLogo -NoProfile -File .../schema_instance_validation.ps1` | 36 concrete schemas + shared defs；382 instances；5 copy assertions；3 dialect probes | 0 |
| `uv run acf check --strict --json` | ok=true；errors/warnings=[] | 0 |
| `git.exe diff --check` / `git.exe diff --cached --check` | 无 whitespace error；精确暂存文件集复核 | 0 |
| `uv run acf workstream guard WS027 --files <上述8文件> --json` | mode=files；ok=true；authoritative_for_completion=true；violations/out_of_scope/conflicts=[] | 0 |

初次 strict 检查在本页尚未创建时发现 README 的临时 broken link（exit=1）；证据页落盘后最终检查 exit=0，errors/warnings=[]。提交前再次检查最终 evidence bytes、exact staged write-set 与相同显式 guard。

## Handoff

本轮未发现这四项仍成立的 Gate B0 合同 blocker；本页是有界重新核验证据，不是 17-topic fresh independent whole-Gate PASS。下一步应由 fresh whole-Gate reviewer 对 checkpoint 全部状态机交集作独立裁决，再由有权限的主线维护者更新全局 Task_Plan。当前 WS027 保持 Active，未开始 Phase B/C、未发布。Windows kill/reboot、实际 legacy identity × entrypoint zero-write matrix、真实 lock/CAS/credential/durability 证明仍属后续授权阶段，任何实际 activation 都须先完成其门禁。

checkpoint 提交后跟踪文件应 clean，唯一保留的 untracked 应为上述原 helper；以交付报告的实际 commit/status/hash 为准。
