本文件记录当前大任务计划和轻量子任务板。

- 当前阶段事实请查看：`active/Context.md`
- 当前正在执行的小任务请查看：`active/Current_Task.md`
- 本文件只维护当前大任务拆分、子任务状态和下一步，不记录长过程、命令输出或详细推理

---

## 大任务状态

Active

---

## 大任务名称

Scheduled Writer 控制面可靠性增强

---

## 大任务目标

1. 分阶段完成 release exception-atomic、durable finalize 和 finalize-handoff

---

## 成功标准

1. Phase A、Gate B0、Phase B/C、Gate C 和至少五轮连续 dogfood 通过，最终发布门禁后方可发行

---

## 规划依据

列出当前大任务必须对齐的 reference 设计、路线或差距文档；只放路径和一句话用途，不复制详细规划。

- [reference/update-plan/ACF_Scheduled_Writer_Reliability_Final_Plan.md](../reference/update-plan/ACF_Scheduled_Writer_Reliability_Final_Plan.md)：Implementation baseline for Phase A and Gate B0。

---

## 当前焦点

T001

---

## 子任务

| ID | 状态 | 子任务 | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|
| T001 | Active | Phase A release exception-atomic hardening | 无。 | Release write-set source map, atomic plan/executor, and fault-injection tests | Phase A source 已通过 ACF-managed 路径合并到 master：06f44ac（parents 0eab83e + fb29a59），`acf worktree list --json` 同步确认 WS025 registry state=`merged`、merge_commit=`06f44ac...`；exact-source merge authorization 已转为 `authorized=true / human_approved`、ledger rev67。WS026 的 `tests/test_worktree_resilient_merge.py` blob `1ada4dd5...` 与 master 完全一致，而 WS026 HEAD `c831bc6...` 不是 master ancestor，因此不得再次 merge，后续应走 curated handoff/retire。当前新的唯一治理错误是 WS025 与 WS026 对该 fixture 的 active write-scope overlap，导致 `acf status/check` fail。WS025 done/archive 及 WS026 ready/done/archive 尚无当前 fingerprint 的 closeout approval；本轮 WS026 ready 与 WS025 done 两类正规 approval 均分别达到 3 次 bounded retry 上限，全部在执行前被外层安全层阻断，fresh resolver 仍为 ledger rev67 / approval=null；未制造任何部分 closeout effect。 | 本轮不再机械重试 approval。下轮 fresh 核验 rev/fingerprint/claims 后，优先完成 WS026 的正规 ready/done closeout 与 curated-handoff retire（以 master blob `1ada4dd5...` 为 preservation evidence），再以 merge commit `06f44ac...` 完成 WS025 Done/close/archive；随后要求 `acf check --strict` 恢复通过、将 T001 置 Done，并创建正式 WS-B0，把 pre-freeze synthesis 转为 ADR + JSON Schema + protocol/state-machine + test-contract，fresh-context 独立验收通过前不得启动 Phase B/C 编码。 |

---

## 任务阶段

| ID | 状态 | 父任务 | 名称 | 归属 Workstream | 依赖 | 输出物 | 证据 | 下一步 |
|---|---|---|---|---|---|---|---|---|
| 暂无 |  |  |  |  |  |  |  |  |

---

## 使用规则

1. 本文件保持轻量，只放任务板和必要摘要。
2. 子任务完成证据优先引用 worklog、测试结果或输出文件路径。
3. 当前大任务依赖 reference 规划时，必须在 `## 规划依据` 列出路径和一句话用途。
4. 已失效的大任务计划应归档到 `archive/plans/`。
5. 不要把历史过程、完整日志或详细推理写入本文件。
