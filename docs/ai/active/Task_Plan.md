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
| T001 | Active | Phase A release exception-atomic hardening | 无。 | Release write-set source map, atomic plan/executor, and fault-injection tests | Phase A 已由 operation ws025-phase-a-merge-20261003 合入 master（06f44ac），六个 product/test 文件保持与已验候选一致。本轮 fresh 恢复 Primary `3e346d9` clean、strict check PASS、claims/agents 为空。WS025=Done 且 archive resolver 仍 exact-authorized（ledger rev69，record `caa-4d4113140bc44a1bac79`）；带 reason 的 archive dry-run 再次通过、`blocked_by=[]`，但 3 次正式 apply 都在 effect 前被外层安全层阻断，随后确认 active WS025 仍存在、archive 目标未生成、Git clean。WS026 archive resolver 仍 `authorized=false`，fingerprint=`e17f5c902954f69fe8d1047974a7ffa2f7ab8090f9f2c9d58e11d5c6af3c6fcd`、ledger rev69；direct-scope guard 对 `tests/test_worktree_resilient_merge.py` authoritative PASS，master/WS026 blob 仍同为 `1ada4dd5f1bce9b359ad6ad449c14441cd0ea9b4`，branch 仍非 master ancestor。源码核验确认 `curated_handoff` 在 `ready_to_retire` 时正式调用 action=`archive` 的 durable closeout authorization，缺失 approval 时由设计返回 `workstream_human_approval_required`，因此当前没有合法内部旁路。 | 下一轮 fresh 恢复 authority/claims 后，仅对 WS025 已授权 archive 做 bounded retry；不要手工模拟归档。WS026 只在 exact-current archive approval 或适用 durable auto-policy 真正存在后执行 curated-handoff/retire，继续禁止重复 merge。二者 closeout、strict check 保持 PASS 后，再将 T001 标记 Done 并创建正式 WS-B0；按既有 pre-authoring handoff 落地 ADR（候选 ADR-0008）、`reference/continuation-finalize/` 下 schema catalog + 11 schemas、Protocol_State_Machine、Test_Contract，并映射 17 项与 Δ1–Δ13；Gate B0 独立 review 通过前不编码 Phase B/C。 |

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
