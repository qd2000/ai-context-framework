# Gate B0 Legacy Writer Matrix

本文件冻结 Topic 16 / Δ11 的 writer inventory、identity 与 entrypoint evidence 义务。实际旧 binary 的零写运行仍属于 Phase B，并且必须在第一次 v2 activation 之前完成。

## Inventory v1

Gate B0 inventory 至少包含四类：canonical installed stable、Phase A source lineage、当前 contract candidate、unlisted-or-unverifiable。每次 activation 前必须 fresh 重做 PATH、scheduler、fixed-script、live-process、source-checkout discovery；任何新增或漂移 identity 都按 unknown 处理，直到更新 versioned inventory 或证明隔离。

| inventory id | version / lineage | exact identity | disposition |
|---|---|---|---|
| legacy-installed-v0.0.3.102 | v0.0.3.102；tag commit a7604058250b1d6537f688f48ade2f15c1aca96c | canonical acf.cmd SHA-256 38d7004c7f0c19e7dbe9b8bb260281a3b75dc3c4d0ee7e5db8e2c26847918314；tool Python SHA-256 0a864203aee170314ece97beaad6e50e226e76f0a3d73380a93ec472ed74f040；installed runtime.py SHA-256 c09adb850be40e64e2f904b2281b375b1cbf50b1c6da726c7ee64997539fcba7；Git commands-tree 0dd490ecb05641cc6fcb76da9dc737438f08568b | v2-unaware；必须跑完整 actual zero-write matrix 或隔离 |
| phase-a-source-lineage | VERSION v0.0.3.102；Phase A merge 06f44ac36702b508c46551d527285d292f2845db | commands-tree aa46d9b2b90f67051990a095c4df46fb7c396a59；runtime blob d13c3557925ad8b405fd2866e2e8d3bcb345af1b | 任何实际 source-checkout deployment 必须绑定实际 commit/interpreter/launcher 后跑同一矩阵 |
| ws027-contract-candidate | HEAD 012317ef36dd2d0eb0f7b088ea9b323cb46dcf01；VERSION v0.0.3.102 | commands-tree aa46d9b2b90f67051990a095c4df46fb7c396a59；runtime blob d13c3557925ad8b405fd2866e2e8d3bcb345af1b | 本 inventory 捕获时最新已提交的 Gate B0 contract candidate；当前只有合同变化，不得冒充 v2-aware runtime；后续 contract-only 修订不改变 legacy runtime identity，第一次 activation 前仍必须 fresh 发现并更新实际 candidate/source identity；Phase B 后以新 exact identity 取代 |
| unlisted-or-unverifiable | unknown | 无可验证 identity | activation=forbidden，除非先证明该 writer/process 无法定位目标 v2 task store |

本次本机 discovery 中，canonical PATH 只解析到上述 installed v0.0.3.102；Windows Scheduled Task actions 未发现额外 ACF writer 引用；仓库 install/update scripts 只维护 canonical installed state。该观察不是永久 allowlist。

## Entrypoint evidence matrix

每个实际 inventory identity 都必须记录 actual launcher/source identity、version、hash/commit、entrypoint/arguments、v1 control 结果、v2 control 结果、incomplete/unknown 结果、namespace before/after digest、exit/error。

| entrypoint family | v2 / unknown required behavior |
|---|---|
| claim / recover / checkpoint / release | mutation 前 fail closed |
| heartbeat / renew / progress | 零 heartbeat/progress/state 写 |
| effect prepare / update | 零 effect journal 写 |
| workspace / coordination / directive / pause / resume | 零对应 runtime mutation |
| configure | 不得把 v2 control 重写为 v1 |
| continuation init --force 与同义 init/create/reset | 固定 task identity 后先取得与 v2 writer 共用、且不随 task-directory force 重建销毁的 task-state lock；从 lock acquire 到 control/migration/guard-publication/candidate/guard/receipt/reservation/lease/effect/protocol namespace 判定完成并决定 allow/refuse 之前持续持锁；未持锁前及 refusal 路径均必须 `mkdir=write=replace=unlink=0`。任一 v2 authority、active transaction/lease、unresolved effect、incomplete lookup、unknown/corrupt artifact 或 lock 缺失/冲突都 fail closed；`--force` 不得绕过。做不到则隔离，并禁止 activation。 |
| status / doctor-like refresh variant | 仅 proven read-only variant 可跨版本；refresh variant 按 writer 处理 |
| execution run / spawned subprocess | activation 前证明不存在仍可访问 store 的 legacy subprocess，或证明隔离 |
| owner migration | 不得把 v2 authority/state 降回 v1 |

## Activation rule

Gate B0 PASS 只证明 inventory schema、当前已知 identities、entrypoint 集与 fail-closed 判据被冻结。Phase B 第一次 activation 前必须 fresh 盘点并完成 identity × entrypoint actual matrix；任一 writer 无法证明 fail closed 或隔离时，禁止 activation。
