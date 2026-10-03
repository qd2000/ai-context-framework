# WS027 74ed612 pending guard cancellation 有界合同修复证据

基线为 `74ed612814bffe306334fc2bbcec0376539fccc3`，branch=`codex/ws027-gate-b0-finalize-contract-freeze`。起始 tracked 工作区干净；两个既有 untracked 保留。本轮只冻结 Gate B0 合同/schema/test，不进入 Phase B/C。

## 修复

Protocol §6.1.1 的 C0–C4 为唯一行为权威。只处理 lookup-authority publishing 的 pending guard update：同一 task state lock 重读完整 authority CAS tuple、staged content-addressed A、原批准/audit、expected predecessor、live guard 与 receipt；确证 live guard 仍为 exact predecessor、A 未消费，且可信当前验证确认 A expiry/revocation/credential rotation。先 durable immutable cancellation audit，再只 CAS authority clean/pending=null/last_guard_cancellation：record_revision+1、authority_revision 保留 publishing 时已经递增的值，guard 与业务零写。A 原 proposal/approval/audit 保留。若 live guard 已等于 A，则只完成原 publication，不取消，不挂接未消费取消 intent，即使授权现在失效也不回滚已消费事实。

`last_guard_cancellation` 是 nullable typed audit head，初始化 null，普通 publication/epoch rotation 保留；后续取消追加 previous_cancellation 链。不可变 `guard-proposal-cancellation.schema.json` 绑定 source authority epoch/revisions/digest、完整 pending、expected guard、reason、previous pointer；cancellation digest 排除自身，published_at 参加摘要。只有 live authority pointer 链证明取消生效，孤立 audit 文件只有 intent；response-loss replay 不推进 revision。所有 clean snapshot 使用者验证 head/链，缺失/损坏/超预算仍 fail closed。guard update publishing 前预留已计费取消 metadata headroom，取消不依赖先 clean 才能分配预算。

取消 audit 使用 source_authority_digest 决定稳定 locator；重试先读该记录，保留首次 reason/published_at/完整 bytes，独立验证 cancellation_digest 和当前失效事实。测试显式在 audit durable 后改变重启时钟，再 replay 相同 bytes；不会因新时间生成另一份 audit 或重复占用预留 headroom。

B 仍通过普通 fresh authority/credential/plan/workspace/Effect gates，随后从 clean 发布新的 pending，authority_revision+1、record_revision+1，消费 B 后 completion 的 record_revision 再+1。取消不授予 B 权限，不改变 operation/guard identity、commit flag、formal operation count 或 reservation ownership，也不恢复旧 index complete。

## 确定性与实例证据

P1 增加4个 tests，现为13项：既有合同负控断言；三失效变体 A publishing→cancel clean→valid B publication/consumption；audit/clean CAS 中断与 response-loss/replay（含 B 后与第二次取消后）；unsafe proof/范围/预算/audit 缺失的零写拒绝。credential rotation 的 B 明确使用新 credential epoch/verifier 与新外部批准，不能复用旧批准。already-consumed A 的 completion 分支保留 guard、新 digest 与 consumed pointer，不消费取消 intent。closure test_18 调用完整13项 P1。

lookup-authority 新增5个完整实例，含 cancelled clean、B publishing 保留取消 head、missing pointer/digest 与 clean+pending 反例；新 cancellation schema 有8个实例，覆盖三种合法 reason 及 candidate/create、guard/delete、缺前驱、坏 reason、缺 source digest。固定取消 wire bytes/hash、lookup digest head binding 与 snapshot 排除字段更新在 closure_golden_vectors；其余 vectors 保留。首次 negative audit mutation 错将已为 null 的 previous pointer 再设 null，现改为实际不同值，未放宽 oracle。

这些是 stdlib-only 有界行为 oracle 与 PowerShell 原生 JSON Schema 实例检查；可信签名/失效验证是显式夹具输入。真实锁、文件系统、原子 replace/reopen、kill/reboot、credential store 和生产执行证明仍属授权后的 Phase B/C。

## 验证（2026-10-04）

原生 PowerShell 7 / `uv run`，每项检查 `$LASTEXITCODE`。

| command | evidence | exit |
|---|---|---:|
| `pwsh -NoLogo -NoProfile -File docs/ai/reference/continuation-finalize/validation/schema_instance_validation.ps1` | 34 concrete schemas + common；294 instances；5 copy assertions；3 dialect probes | 0 |
| `uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py` | 13 tests | 0 |
| `uv run python docs/ai/reference/continuation-finalize/validation/migration_contract_regression.py` | 11 tests | 0 |
| `uv run python docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py` | 18 tests，内含 P1 13项与 golden/partition 检查 | 0 |
| `uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py` | 19 tests | 0 |
| `uv run acf check --strict --json` | ok=true；errors/warnings 为空 | 0 |
| `git.exe diff --check` / `git.exe diff --cached --check` | 无 whitespace error | 0 |
| `uv run acf workstream guard WS027 --files <下列12文件> --json` | mode=files；ok=true；authoritative_for_completion=true；无越界/冲突 | 0 |

固定负控：`uv run python docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py --cancellation-only --baseline-ref 74ed612`，实际 exit=1，单项 existing-contract assertion 指出 publishing pending A 缺 C3 取消生效点。只读既有 Protocol/lookup-authority Git object，不读 baseline 不存在的新 audit schema/fixture，不因 missing-file/解析错误判负控成功。未 checkout/reset。

## 精确文件集

- `docs/ai/reference/Decisions_Index.md`
- `docs/ai/reference/continuation-finalize/Protocol_State_Machine.md`
- `docs/ai/reference/continuation-finalize/Schema_Catalog.md`
- `docs/ai/reference/continuation-finalize/Test_Contract.md`
- `docs/ai/reference/continuation-finalize/schemas/lookup-authority.schema.json`
- `docs/ai/reference/continuation-finalize/schemas/guard-proposal-cancellation.schema.json`
- `docs/ai/reference/continuation-finalize/validation/README.md`
- `docs/ai/reference/continuation-finalize/validation/p1_contract_regression.py`
- `docs/ai/reference/continuation-finalize/validation/closure_golden_vectors.json`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/lookup-authority.cases.json`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/guard-proposal-cancellation.cases.json`
- `docs/ai/reference/continuation-finalize/validation/Pending_Guard_Cancellation_Evidence.md`

## 保留与验收边界

两个已知 untracked 未修改、未执行、未暂存：`.acf-b0-schema-probe.ps1` SHA256=`DB362D448B4C06FC09922A18D4EA0AB6D2E16F6E392ACF9838CBD167B5F74A5F`；`docs/ai/reference/continuation-finalize/validation/_tmp_refresh_vector.py` SHA256=`D36EC38FE9739ADB9C8518894924B56D3B2DA5B444A757818A46297B7040B32C`。生成 golden 的本轮已知一次性 helper 只写指定 vector 文件，运行后已移除，不进入 checkpoint；提交后核对两个保留文件 hash/状态。

ADR-0008 仍为 Proposed。当前有界检查通过不代表 whole-Gate B0 PASS，不授权 Phase B/C；后续独立 whole-Gate review 与实际实施授权仍必须满足。
