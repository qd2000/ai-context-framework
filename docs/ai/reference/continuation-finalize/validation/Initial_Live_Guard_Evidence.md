# WS027 initial live guard publication completion 有界证据

起始 HEAD=`5d2d62c157bf85216efe4ebb607ab65e12f4fb30`；branch=`codex/ws027-gate-b0-finalize-contract-freeze`。起始 tracked 干净；两份既有 untracked 保留。仅修复 fresh whole-Gate 单项 P1，不裁定 Gate B0 PASS，不激活 ADR-0008，不开始 Phase B/C。

## 冻结行为

唯一行为权威为 Protocol §3.1 分支3，另同步 §1.1 的旧 prepared-only 表述。确定性前缀为 guard/create pending durable → initial prepared/original guard revision=1 durable → lookup clean/pending=null durable → publication 仍 publish_intent/1。同锁 fresh 验证 identity/marker/package/proposal、完整 guard bytes/digest、lookup full CAS/revision/head chain、receipt absence、每项 target before bytes/absence、workspace/HEAD/Effect observation 后，唯一写入是 publication CAS published/2，绑定 initial revision/digest。lookup/guard/history/marker/package/targets/reservation/owner-context 不变，formal operation 不新增，completion 本身不授予 normal authority。现有 schema 与 digest projection 已覆盖该形状，无 schema/向量格式变更。

owner 有效或 expiry/revocation/credential rotation 已被可信 verifier 确认，均只允许补完已消费 guard 的 publication metadata；失效时保持事务 freeze，拒绝未通过 fresh owner gates 的 commit/owner abort，后续沿既有 prepared/review/resolution 权威路径。guard absent + invalid owner 则显式交 §3.2 外部批准取消；任何已有 guard（即使 exact initial）禁止该取消。cancelled fence 和 stale worker/approval 同锁零写拒绝。metadata completion 的 public result 保留 guard/owner/review 事实，遵守 §12.2 routing 优先级。

CAS 前中断重试仍同一 operation；CAS 后响应丢失只读 replay 首次 published bytes/time，不再推进 lookup/publication/guard revision。业务继续须全部重新验证；已前进 guard、terminal receipt 或 successor 交正常 direct lookup/lineage/replay，窄分支零写拒绝，不恢复旧 guard。

## 确定性回归

[initial_live_guard_regression.py](initial_live_guard_regression.py) 的8项 tests 包含固定可复算 record/bytes 和多项负例：exact crash prefix；owner-valid metadata completion；三类 owner-invalid completion 与现有 clean/pending 无 guard 取消、已有 guard 取消拒绝；CAS/response-loss/replay；lookup 完整 CAS 的字段/epoch/revision/pending/head 漂移；guard/proposal bytes/time/digest/locator 与 marker/package/receipt 变化；重算自洽 successor/替换 package 仍拒绝；六项 target third state、workspace/HEAD/Effect 漂移及 verifier/lock unknown；published 后 advanced/terminal/successor 不重写。成功断言除 publication 外整个输入对象完全不变；拒绝/replay 断言整个对象不变。

新负控只通过 `git show` 读取起始 HEAD 既有 Protocol §3.1，并由独立 branch assertion 检出原合同只有两个恢复前缀，缺少 exact live guard + clean lookup 分支，exit=1；无 checkout/reset，未将新增脚本/fixture 在旧提交中不存在视为成功反证。

这只是 stdlib 合同 oracle；外部 verifier verdict 为显式夹具。真实 state lock、durable CAS/reopen、签名/credential、kill/reboot 与生产业务执行仍是授权后的 Phase B/C 证明责任。

## 验证（2026-10-04，原生 PowerShell 7.6.4）

每条外部命令均检查 `$LASTEXITCODE`，Python/ACF 使用项目 `uv run`。

| command | result | exit |
|---|---|---:|
| `pwsh -NoLogo -NoProfile -File docs/ai/reference/continuation-finalize/validation/schema_instance_validation.ps1` | 36 concrete schemas + common；335 instances；5 copy assertions；3 dialect probes | 0 |
| `uv run python .../closure_contract_regression.py` | 18 tests（内含完整 P1） | 0 |
| `uv run python .../contract_regression.py` | 19 tests | 0 |
| `uv run python .../migration_contract_regression.py` | 12 tests | 0 |
| `uv run python .../p1_contract_regression.py` | 19 tests | 0 |
| `uv run python .../final_p1_regression.py` | 8 tests，核对已有 cancellation flow | 0 |
| `uv run python .../initial_live_guard_regression.py` | 8 tests | 0 |
| `uv run python .../initial_live_guard_regression.py --baseline-ref 5d2d62c157bf85216efe4ebb607ab65e12f4fb30` | expected single P1 branch assertion failure | 1（预期） |
| `uv run acf check --strict --json` | ok=true；errors/warnings=[] | 0 |
| `git.exe diff --check` / `git.exe diff --cached --check` | 无 whitespace errors | 0 |
| `uv run acf workstream guard WS027 --files <下列6文件> --json` | 显式 files scope；ok=true；authoritative_for_completion=true | 0 |

`.../` 在上表统一为 `docs/ai/reference/continuation-finalize/validation/`。

## 精确 checkpoint 文件

- `docs/ai/reference/continuation-finalize/Protocol_State_Machine.md`
- `docs/ai/reference/continuation-finalize/Schema_Catalog.md`
- `docs/ai/reference/continuation-finalize/Test_Contract.md`
- `docs/ai/reference/continuation-finalize/validation/README.md`
- `docs/ai/reference/continuation-finalize/validation/initial_live_guard_regression.py`
- `docs/ai/reference/continuation-finalize/validation/Initial_Live_Guard_Evidence.md`

两个既有 untracked 不修改、不执行、不暂存：`.acf-b0-schema-probe.ps1` SHA256=`DB362D448B4C06FC09922A18D4EA0AB6D2E16F6E392ACF9838CBD167B5F74A5F`；`docs/ai/reference/continuation-finalize/validation/_tmp_refresh_vector.py` SHA256=`D36EC38FE9739ADB9C8518894924B56D3B2DA5B444A757818A46297B7040B32C`。最终提交后复核哈希与 tracked status。

本轮指定 P1 已给出有界修复及回归；独立 whole-Gate 复审仍待进行。ADR-0008 保持 Proposed，Gate B0 未标 passed，Phase B/C 未启动。
