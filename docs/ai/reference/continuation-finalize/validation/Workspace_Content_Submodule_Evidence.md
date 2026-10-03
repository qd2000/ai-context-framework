# WS027 file content domain 与 submodule fail-closed 有界证据

起始 HEAD=`e3cf9015a2b9e279117342f9ee37b11450683827`，起始 tracked 干净。仅修复 fresh reviewer `exec_01d2b460b7f740eda4c0c2a616682e9b` 的 P1-1/P1-2；所有交付在 WS027 显式 authority scope 内。ADR-0008 保持 Proposed，无 Phase B/C runtime 实现，不自裁 whole-Gate PASS。

## 修复与兼容边界

Schema Catalog 的 file content leaf 固定为 SHA-256(acf.finalize.workspace-content.v1 ASCII + NUL + exact bytes)。stdlib helper 统一 workspace staged/unstaged/untracked witness、新增 untracked drift 与 recovery before-byte 比较；absent 保持 null，symlink target 原样且不跟随。fixed leaf domain/wire_hex/hash 在 final_p1_golden_vectors 提交，向上重算 components→fingerprint/full snapshot→package→guard/proposal locator→lookup/publication→cancellation/signature fixture payload；closure 的 workspace 正例改为空 submodule 并更新精确 wire/hash。未变更无关 projection、dependency metadata、CLI/runtime 或 authority 状态。

v1 finalize prepare/recovery 不支持 submodule。Schema 保留 required submodule、entry shape 与 domain，强制 maxItems=0；另拒绝 index gitlink mode=160000。Protocol §10 冻结所有 entry、HEAD/index gitlink 在 formal publication/business writes 前拒绝，prepared/fresh recovery 同样 fail-closed，保持现有 freeze/用户 WIP。不能跳过 entry、只比较 dirty boolean 或递归 capture 放行；旧非空 package/snapshot 与 raw leaf 不自动迁移成可写权限。空数组和普通文件/symlink 兼容；immutable terminal 历史查询仍只读。Topic 8 与 Catalog、native schema fixtures 对齐。

## 聚焦反证

`workspace_content_regression.py` 的5项包括：所有 leaf 替换为 raw SHA256(bytes) 后自洽重算 parents 仍拒绝；同一 submodule path/head/index_head/dirty=true、两组不同 internal WIP exact bytes，旧 typed input/fingerprint 完全相同但两态均拒绝；固定 leaf wire/hash 与空 component 正例；clean/dirty/HEAD mismatch、缺字段与 concealed gitlink；fresh recovery 返回 review_zero_writes，整个输入不变，business_writes=owner_writes=0。

`--baseline-ref e3cf9015a2b9e279117342f9ee37b11450683827` 只用 git show 读取既有 final_p1_regression.py、schema/catalog 与既有 fixed vectors。先成功执行旧完整正例，之后运行同样的两项缺陷断言：tests=2、failures=2、errors=0，exit=1（预期）。P1-1 实际为 `AssertionError not raised`；P1-2 实际为两组不同 internal WIP bytes 都被旧 oracle 接受。不存在 checkout/reset，也不把缺文件、parse/import 错误冒充反证。

## 验证结果（2026-10-04，原生 PowerShell 7.6.4）

Python/ACF 均使用项目 uv；每条外部命令检查 LASTEXITCODE。下表 Python 文件统一位于 `docs/ai/reference/continuation-finalize/validation/`。

| command | result | exit |
|---|---|---:|
| `pwsh -NoLogo -NoProfile -File .../schema_instance_validation.ps1` | 36 concrete schemas + common；345 instances；5 copy assertions；3 dialect probes | 0 |
| `uv run python .../closure_contract_regression.py` | 18 tests（内含完整 P1） | 0 |
| `uv run python .../contract_regression.py` | 19 tests | 0 |
| `uv run python .../migration_contract_regression.py` | 12 tests | 0 |
| `uv run python .../p1_contract_regression.py` | 19 tests | 0 |
| `uv run python .../initial_live_guard_regression.py` | 13 tests | 0 |
| `uv run python .../final_p1_regression.py` | 8 tests | 0 |
| `uv run python .../workspace_content_regression.py` | 5 tests | 0 |
| `uv run python .../workspace_content_regression.py --baseline-ref e3cf9015a2b9e279117342f9ee37b11450683827` | exactly 2 assertion failures、0 errors；two old flaws reproduced | 1（预期） |
| `uv run acf check --strict --json` | ok=true，errors/warnings=[] | 0 |
| `uv run acf workstream guard WS027 --files <下列13文件> --json` | mode=files，ok=true，authoritative_for_completion=true；violations=[] | 0 |
| `git.exe diff --check` / `git.exe diff --cached --check` | 无 whitespace errors；staged inventory 须精确匹配下列13文件 | 0 |

本轮已解决的首次执行问题原样记录：准备阶段 Python read_text 未显式指定 UTF-8 时出现 `UnicodeDecodeError: 'gbk' codec can't decode byte 0xa5 in position 1076: illegal multibyte sequence`，指定 encoding=utf-8 后正常；首次 focused recovery 断言出现 `AssertionError: 'review_zero_writes' != 'refuse_zero_writes'`，核对既有 oracle 后改用其实际 frozen rejection label，并重新通过全部 focused tests。均未作为成功或 baseline 缺陷证据。

## 精确 checkpoint 文件

- `docs/ai/reference/continuation-finalize/Schema_Catalog.md`
- `docs/ai/reference/continuation-finalize/Protocol_State_Machine.md`
- `docs/ai/reference/continuation-finalize/Test_Contract.md`
- `docs/ai/reference/continuation-finalize/schemas/workspace-components.schema.json`
- `docs/ai/reference/continuation-finalize/validation/closure_contract_regression.py`
- `docs/ai/reference/continuation-finalize/validation/initial_live_guard_regression.py`
- `docs/ai/reference/continuation-finalize/validation/final_p1_regression.py`
- `docs/ai/reference/continuation-finalize/validation/workspace_content_regression.py`
- `docs/ai/reference/continuation-finalize/validation/closure_golden_vectors.json`
- `docs/ai/reference/continuation-finalize/validation/final_p1_golden_vectors.json`
- `docs/ai/reference/continuation-finalize/validation/schema-instances/workspace-components.cases.json`
- `docs/ai/reference/continuation-finalize/validation/README.md`
- `docs/ai/reference/continuation-finalize/validation/Workspace_Content_Submodule_Evidence.md`

一次性 vector helper 只写上述两个 golden 和 workspace schema fixtures，运行后已删除，不进入 checkpoint；回归自身不生成向量。两个既有 untracked 不修改、不执行、不暂存：`.acf-b0-schema-probe.ps1` SHA256=`DB362D448B4C06FC09922A18D4EA0AB6D2E16F6E392ACF9838CBD167B5F74A5F`；`docs/ai/reference/continuation-finalize/validation/_tmp_refresh_vector.py` SHA256=`D36EC38FE9739ADB9C8518894924B56D3B2DA5B444A757818A46297B7040B32C`。

以上仅为 Gate B0 contract/schema/stdlib evidence。fresh independent whole-Gate review 尚待交接，真实 Git 采样、同锁执行、durable CAS/reopen/kill/reboot/签名仍是未来获授权 Phase B/C 的证明责任。
