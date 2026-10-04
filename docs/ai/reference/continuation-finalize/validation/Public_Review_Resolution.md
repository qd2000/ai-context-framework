# WS027 Public H1/H2 复审响应

- 输入：Host 核实的 Reviewer `agt_198062b4` / `exec_a92232e7c98142598bb0bdf192beb2ac`，固定 `5a7301f81aecf19d8b4de266527c1588c307f8e5`，裁决 NEEDS_FIX。
- 按 Host 指令串行执行：先完成 migration commit `badd7387294178f7daaea3c66209a3c4ec89af2d`（其 public 合同保持 5a7301f），再从该 HEAD 修复本轮两项 public HIGH，另成 commit。
- 状态：static 合同修复候选，ADR 继续 Proposed；不实施 Phase B/C，不宣告 Gate B0 通过。

| finding | 最小合同修复 | 有界测试 |
|---|---|---|
| H1：authorization_required/3 refresh_authority 与 existing needs_recovery 的 lane 限制相交为空 | 单一定义 restricted observation；非 4 错误与它并存时保留原 exit/error/全部证据，fail_closed，next_actions 提示先合法处理 review 再刷新；无 restriction 才用原 default routing。覆盖 auth、guard、identity、busy、preflight 与当前其他 transaction 的 exact not-found；正常无 review busy 仍同请求 retry | test_restricted_error_actual_schema_intersections 对实际 mapping/conditional/restriction/priority 条款做固定 routing 集交集；test_complete_recovery_error_examples 补齐 required 的完整场景，保留 needs_recovery/needs_review/workspace/guard-only 证据并拒绝 default retry/refresh、丢失 action |
| H2：unexpected 发布效果未知被 boolean/disposition 强迫报 false | common call_disposition 添加受限 indeterminate；formal_operation_created true/false/null，false 只表示已证明本轮未新建；indeterminate↔null，仅 internal_error/70、fail_closed、unknown 或已证明 present，不授予 retry/权限；已有 immutable history 保留 | test_indeterminate_unknown_publish_schema_and_examples 断言实际 common 枚举、public type、双向 allOf 限制和已知/未知历史正例，拒绝 boolean indeterminate、其他 disposition null、异 error/exit、absence、retry/authority |

## 执行与负控

在 checkout 根目录用原生 PowerShell 执行并逐条检查 `$LASTEXITCODE`：

```powershell
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py
uv run python docs/ai/reference/continuation-finalize/validation/contract_regression.py --baseline-ref badd7387294178f7daaea3c66209a3c4ec89af2d
uv run python docs/ai/reference/continuation-finalize/validation/migration_contract_regression.py
uv run acf check --strict --json
git.exe diff --check
```

预期 public 正控 14 tests / exit=0（包括既有 11 项），focused baseline exit=1；负控的完整 authorization/needs_recovery 场景必须显示实际 schema routing 集为空，三态断言必须显示实际旧 type/枚举/相交条件不满足，不能只有新 oracle 自行通过。migration 10 tests / exit=0，确认其合同未回归。提交前使用本轮完整文件清单的 WS027 显式 files guard。

本脚本只读取具体 schema 条款并断言固定语义及 routing 交集，不解释任意 JSON Schema，不声称完整 Draft 2020-12 实例验证。完整 evidence 样例不是生产 wrapper/事务/权限测试；实际响应丢失、unknown effect、Windows kill 和并发 CAS 证明仍属后续 Phase B/C 实现验收。

## 有限第三项后续响应

Host 核实的独立 Reviewer `agt_198062b4` / `exec_54ef8b00748c46aaa55eb44a3e1afec0`，固定 `99c499d66a74886ad480393a2bc5028ca82be020`，已关闭 public H1/H2；新增 HIGH 是 §12.2 的“双 routing”限定误覆盖 transaction_restricted/4 的 recover / review。

本次仅将该句限定为 exit != 4 的双 routing 行，并显式保留 exit=4 按恢复证据选择 recover 或 review；不改 schema 或其他协议规则。`test_exit_four_recovery_choice_protocol_qualification` 使用完整 needs_recovery + transaction_restricted/4/recover 场景，断言既有 oracle 和实际 schema 条款交集保留 recover/review，再检查规范限定句。聚焦正控预期 exit=0；同一测试以 `--baseline-ref` 等价的只读 BASELINE 指向 99c499d 时，预期仅规范限定句断言失败、exit=1，不切换 checkout。

本次实际验证：`uv run python -c` 通过 runpy/unittest 选择上述新增测试及既有 restricted schema intersection、complete recovery error、indeterminate 三项，共 4 tests / exit=0；仅新增测试的 99c499d 只读负控为 1 个预期限定句失败 / exit=1（recover 场景与 schema 交集仍通过）。`uv run acf check --strict --json`、`git.exe diff --check`、仅上述三文件的 `uv run acf workstream guard WS027 --files ... --json` 均 exit=0。未重跑 migration 或完整测试套件。

第三项修复仍待独立复核；上述关闭与本次回归仅为静态合同结论，不等于完整 Draft 2020-12 实例验证或 Phase B/C 验证。ADR 继续 Proposed，不宣告 Gate B0 通过。
