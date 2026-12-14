# Flow RSI B：宿主入口与可验证边界

## 仓内执行合同（已用隔离子进程回放）

| 入口 | 实际接线与验证范围 |
|---|---|
| `skills/team-lead/scripts/workflow_state.py` | 唯一归约器：当前 epoch、规格/执行者边界、定向消解、PR 最新监控、队列及验收证据收口；保留旧回调诊断。 |
| `goal-supervisor.py` | `goal_metadata()` 单读 ledger 并复用 ReducedState；`status` / `status --check` / `scan` / `observe` / `watch` / 根目录 watch / `telemetry` 共享健康状态与四项诊断。 |
| `goal-queue.py` | 初始化、热追加、replacement、receive 和恢复均保留问题身份；首次派发原子占用初轮授权。`authorized_rounds=1` 首次阻塞复审即停；默认 2 表示初轮加一次修复。回调按 task/epoch/round/回执摘要去重，同 PR 新轮不免扣。 |
| `goal-queue.py` 预算入口 | 同一问题的等价重拆立即拒绝、实质重拆最多两次；不赠修复轮。`budget` / `next-wave` 和监督诊断计算 60/20/15/5 分配、50/70/85/95 检查点及未知时限阶段交还，验证/恢复/交接阶段不再派写。 |
| `herdr-dispatch.sh` | 覆盖环境变量前捕获调用方角色；拒绝非 TL 子角色派 Writer。按 `--handoff-dir`、`HERDR_HANDOFF_DIR`、来源 Goal、名称最长 Goal 前缀定位队列，校验当前归约状态与授权。初轮已经领取且仍活跃时，剩余「额外修复轮」为零不误杀本轮启动。测试正例只调用 mock Herdr，不启动真实模型。 |
| `skills/m2-dispatcher/scripts/m2_preflight.py` | `supersede-goal` 在旧 Goal 锁下先写新目录 `.problem-lineage.json`，继承 problem_id、授权/重拆/工具计数；旧队列、ledger 元数据和 SQLite 同步。新 Goal 的 `init-goal` 继承而不重置。既有写边界锁保留。 |
| `skills/workflow-hub/scripts/owner_decision_gate.py` | 常规拍板恢复任务前通过队列记录定向 RULING，避免绕开当前阻塞；硬写锁与耗尽的修复授权不由普通命名/选项拍板解锁。全量回归覆盖此兼容入口。 |

`TEST_FAILED` / `PR_CHECK_FAILED`、阻塞或建议级 `REVIEW_FAIL`、`TOOL_UNAVAILABLE`、`CANCELLED` 和授权等待分别归类。否定式「no P1/P0; two P2」不自动续写；隐私或必需验收失败不能被 P2 / `blocking=false` 降级。工具最多两次独立重试计数，不授予 Writer 权限。

Watch 默认只读；只有显式 `--auto-unblock` 才允许原有 Tier A 解阻，`--dry-run` 仅预览，`--no-auto-unblock` 保留。单 Goal watch、根目录 watch 与通知桥以 `(goal_id, epoch, event_fingerprint)` 在 Goal 内持久化去重。输出 `notify=false` / `notification_count=0` 表示重复状态，不应再次向人发送；状态本身仍可读取。通知桥重复事件不重复写 alert。

## 宿主边界（源码核查，不声称 App 端部署）

| 宿主 | 仓内现状 | 不能由本仓库保证的行为 |
|---|---|---|
| Herdr | shell 入口已接预算/角色守卫；队列与监督 CLI 已联调。 | 直接运行 Herdr 二进制绕过脚本不受此守卫约束；宿主需强制统一入口。 |
| Cindy | `personal-m2-assistant/scripts/m2_router_core/apply_engine.py` 创建/复用 M2；`cindy_bridge.py` 校验来源会话并做自身投递幂等。`m2_receipt_watch.py` 生成 receipt pre-run hook 和 Herdr M1 命令，不自行执行命令。M1 经 Herdr 后才进入上述守卫。 | 这些适配器没有接入 Goal 的 epoch/修复预算归约；本次未改变 Cindy App/runtime 的直调、恢复或后台调度，不能宣称其所有 Writer 路径已被拦截。 |
| Orca | 本次无 Orca 执行器改造，只有 handoff 文件合同可交换。 | Orca App/worker/team 的内部调度、重试及恢复需要宿主实现，仓内 CLI 测试不能代替宿主验证。 |

## 回放与旧测试迁移

`scripts/test_workflow_state_and_supervisor.py` 分六组覆盖：407 重开/旧回调/收口一致性；改名/超替/重拆与回调预算；VoxKit R9 单轮；VoxPocket T1 分类；Watch 去重与诊断；真实 CLI 及 mock-host 正负例。样本保留事件编号、顺序及关键判据，路径、身份和 SHA 已抽象。

旧测试中自动解阻的正例改为显式 `--auto-unblock`；合法 replacement 例补实质不同的 approach。shell 的历史行数测试改为同一上限的棘轮断言，删除尾部 24 行空注释；未提高硬上限、移除覆盖或弱化反馈验收门禁。
