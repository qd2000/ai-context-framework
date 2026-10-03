# Gate B0 Pre-Freeze Review Synthesis

> 状态：pre-freeze evidence，仅用于 Gate B0 正式 Workstream 启动前的收敛准备；**不是** Gate B0 通过证明，也不授权 Phase B/C 编码。
>
> 依据：`ACF_Scheduled_Writer_Reliability_Final_Plan.md`、近期 `Task_Plan.md` checkpoint Git 历史，以及两轮 fresh-context read-only synthesis/freeze-readiness 审查。

## 1. 当前结论

Gate B0 的 17 个主题已经全部获得 topic-level 独立审阅覆盖，但历史审阅结论均为 `NEEDS_FIX`。当前不存在任何可被视为“已冻结并独立验收通过”的 Gate B0 条目。

因此 Phase A closeout 后，Gate B0 不应继续做宽泛摸底，而应直接把已经识别出的合同缺口落入四类正式交付物，并再做独立 fresh-context Gate review：

1. ADR：不可逆安全边界、信任/权限、Windows durability、资源/retention 策略；
2. JSON Schema：control/package/guard/request/receipt/result/index/migration/resolution/cleanup 等 durable/public records；
3. Protocol / state-machine：original、resolution、abort/recover、migration、lookup/index、cleanup、handoff 的状态与发布顺序；
4. Test Contract：deterministic counterexample、kill-point、response-loss、legacy-writer、Windows/storage/scan 边界矩阵。

## 2. 17 项 Gate B0 合同覆盖

| # | Gate B0 项 | 当前 pre-freeze 结论 | Gate B0 必须冻结的核心问题 |
|---|---|---|---|
| 1 | state transition table | NEEDS_FIX | original/resolution 完整状态枚举、abort/roll-forward 条件、revision/CAS 语义 |
| 2 | original/resolution publication order | NEEDS_FIX | 每一步 durable write、唯一 activation point、stale snapshot 与中断恢复 |
| 3 | committed/aborted terminal receipt | NEEDS_FIX | create-if-absent、immutable digest、terminal replay、post-terminal cleanup recovery |
| 4 | guard ownership/CAS + active plan | NEEDS_FIX | operation/epoch/revision/state/active-plan 全量 CAS；stale worker 不得触碰 successor |
| 5 | caller request persistence | NEEDS_FIX | canonical bytes/digest、`lease_id` locator、ID reuse/conflict、caller retention |
| 6 | historical lookup/index completeness | NEEDS_FIX | receipt/package/guard 查询顺序、coverage watermark、partial/unknown、repair publication |
| 7 | public JSON/exit/wrapper | NEEDS_FIX | checked-in schema、cross-field rules、完整 exit map、非零退出仍解析 JSON、handoff 分流 |
| 8 | workspace fingerprint | NEEDS_FIX | HEAD/index/worktree/untracked/symlink/submodule/stat-only 的稳定采样与 digest |
| 9 | crash-resilient workspace resolution | NEEDS_FIX | durable resolution identity/authority、active-plan binding、response-loss replay、禁止回退 original |
| 10 | resolution Effect Gate/full disposition | NEEDS_FIX | proposed-state 统一规则、`waiting_external`/`reconciling` 一致性、全 target 先分类后写 |
| 11 | cleanup successor isolation | NEEDS_FIX | durable cleanup intent/progress、精确旧 identity、terminal 后可恢复且不影响 successor |
| 12 | target/data classification | NEEDS_FIX | path/field allowlist、unknown third-state fail-closed、raw secret/unsafe path/ACL 边界 |
| 13 | Windows durability level | NEEDS_FIX | E/P/R/L 声明、flush/replace/marker 原语、unsupported filesystem 行为 |
| 14 | storage/retention/scan budget | NEEDS_FIX | N/T、headroom、并发预算、bounded scan、GC、busy/wait/fairness 阈值 |
| 15 | partial migration/activation | NEEDS_FIX | stable migration identity、prepared/activating/enabled truth table、shared-lock activation |
| 16 | legacy writer matrix | NEEDS_FIX | 不兼容 control-v2、旧 binary fail-closed、configure/status/execution-run 与 in-flight subprocess |
| 17 | counterexample matrix | NEEDS_FIX | 跨 request/operation/generation/resolution/index/cleanup/migration 的组合竞争与 response-loss |

## 3. 必须优先裁定的跨合同矛盾

1. **Guard schema 与状态机不一致**：resolution 状态及 `active_plan_kind / active_plan_digest / resolution_id` 必须成为正式 schema/authority，而不是只存在于流程描述。
2. **Effect Gate 不一致**：resolution 允许 `reconciling`，统一 Gate 又只显式允许 `waiting_external`；必须统一 `allowed_proposed_states` 和 domain outcome。
3. **Migration 与旧 writer 线性化未冻结**：M2 activation 必须与最后一次 legacy/no-active-lease 检查、control v2 发布处于同一 shared state lock 临界区，且处理已启动旧 subprocess。
4. **Authority / credential 信任边界未冻结**：resolution authority 必须具备 issuer/trust/scope/revocation/replay 语义，并与 lease/generation/guard revision/active plan/workspace/effect snapshot 同锁绑定。
5. **Identity/digest 规范未冻结**：request、operation、receipt、resolution 等必须使用版本化 canonical encoding、明确 hash 算法/domain separation 和 create-if-absent 规则。
6. **Terminal 后恢复路径不闭合**：receipt durable、guard clear 后若 cleanup/index update/reconciling handoff 中断，历史 replay 不能因为“只读”而永久丢失剩余责任。
7. **资源与进度合同未冻结**：storage N/T、scan cap、lock wait/busy、fairness、Windows durability 支持级别必须成为可测试的数值/枚举，而不是建议值。

## 4. 追加 deterministic counterexample 集

- Δ1 migration kill-point：prepared/activating/enabled × receipt present/absent 全组合，恢复保持相同 identity。
- Δ2 scope/CAS race：同 scope 不同 request 竞争；stale A 不得清理或覆盖 successor B guard。
- Δ3 terminal→cleanup response-loss：receipt 已 durable、guard 已清后崩溃；只恢复旧 cleanup，不重做业务提交。
- Δ4 caller request crash：request durable write 前后强杀；同 ID 改 digest 必须 conflict，精确 replay 必须稳定。
- Δ5 receipt/index/GC race：receipt 已发布而 index 落后或 repair 并发；不得假 `not_found` 或提前 GC。
- Δ6 result/exit matrix：每个 exit class + parseable nonzero JSON；`released_to_reconciling` 不得被 wrapper 当 normal success。
- Δ7 workspace drift：prepare/lock/recovery 间逐项改变 fingerprint component；不得接受 stale snapshot。
- Δ8 authority/effect drift：resolution draft 后 authority revoke/rotate 或 effect/workspace 改变；CAS 前零写拒绝。
- Δ9 hidden-write/classification：遗漏任一 target disposition 或 guard 下出现隐式 helper write；必须在业务写入前失败。
- Δ10 secret/path/ACL：raw credential、forbidden legacy field、traversal/symlink、invalid ACL 均不得进入 durable package。
- Δ11 legacy subprocess barrier：旧 writer 已启动跨越 M2；所有 mutation entrypoint 必须被阻断或可靠隔离。
- Δ12 Windows durability failpoints：分别验证 E/P/R/L 只声明实际支持的级别，unsupported 必须显式报告。
- Δ13 storage/retention/scan boundary：S-1/S、N/N+1、T-1/T、并发 preflight 与 bounded-scan 公平性。

## 5. Gate B0 正式入口

只有 Phase A 正式集成与 WS025/WS026 closeout 完成后，才创建 `WS-B0`。`WS-B0` 的首要动作应是把本文 backlog 转换为正式 ADR + schemas + protocol/state-machine + test contract，而不是继续重复宽泛只读调查。

Gate B0 通过条件至少包括：

- 17 项均有明确、无矛盾的 frozen contract；
- 所有 schema/状态/结果枚举可机器验证；
- Δ1–Δ13 与 authority plan 既有 counterexamples 均映射到确定性测试合同；
- fresh-context read-only 独立 Reviewer 对完整正式交付物给出通过裁决；
- 在此之前不启动 Phase B/C 编码。
