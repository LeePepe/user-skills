# Flow RSI D2 · V3 Round 2 隔离回放

线上部署与实效：`awaiting_deploy_and_live_observation`。
所有回放使用 `TemporaryDirectory`、独立 manifest/warehouse/state；不访问生产库、会话、定时任务或工作流。

## 数据与真实入口

- 来源为 `vox-flow-audit-20261213` 与 `us-task-decomp` 在脱敏 handoff diagnosis 中记录的结构事实投影；不是私有会话原文，也不声称完整复刻线上日志。标识符均为合成值。
- Replay 正例：1 次授权 / 15 份结论；62 条混合 REVIEW_FAIL；GOAL_DONE → DISPATCHED → TASK_BLOCKED 与 simple_request 意图截断；连续零 job 启动失败与 34/36 fallback。
- 五类负例分别隔离：正常多任务并发、按事件时间合法但投递延迟的信号、真实追加重复投递、同授权不同 PR/task/head 的独立问题、明确新授权 ID 或复用标签的新 Owner GO。
- Holdout 不复用 Replay 的 goal/task/PR/head/授权 ID 或日期：使用新日期的 4 份结论、21 条真实失败、3 次启动失败、3/4 fallback。它是独立结构留出集，不是新增线上有效性证据。
- 前三类走真实 `ledger.md` 的 `EVT=...` 行；CI/PR 序列走 JSONL。规则没有依赖预打标 `anomaly_kind`。
- 修前基线由 `git archive 9788558105354d4a69b6ce8c8b104ad1239a9cdb` 提取实际 RSI 模块及配置/DDL，在子进程执行原始 `runner._run(..., "daily", ...)`，不是手写“恒漏报”替身。测试需要本地保留该 Git 对象，不联网获取。
- 修后使用真实 `runner._run` 的 `fast-heal` 与 `daily`；正例先采集不足以触发的前缀，再追加余下事件，下一次入口即检出。随后实际追加完整重复序列（改变 ingestion metadata），再次执行 `fast-heal`。
- 两侧网络连接均被测试 guard 禁止；确定性路径没有额外 LLM 调用。

## 实跑混淆矩阵

计分单位是事故类别：四类正例、五类负例。状态/意图类与 CI/fallback 类各包含两个子类型，修后每个集合实际产生 6 个 incident candidate；这不等于 6 类正例。

| 集合 / 实现 | TP | FN | FP | TN |
|---|---:|---:|---:|---:|
| Replay / 9788558 基线 | 0 | 4 | 0 | 5 |
| Replay / 修后 | 4 | 0 | 0 | 5 |
| Holdout / 9788558 基线 | 0 | 4 | 0 | 5 |
| Holdout / 修后 | 4 | 0 | 0 | 5 |

| 集合 | 实际追加重复行 | 新增重复 candidate | 去重率 | 额外 LLM token | 检测入口次数 |
|---|---:|---:|---:|---:|---:|
| Replay | 213 | 0 | 100% | 0 | 1 |
| Holdout | 130 | 0 | 100% | 0 | 1 |

## 本次执行样本

下列耗时来自完整 RSI 命令实际输出的 `FLOW_RSI_REPLAY_METRICS`；是一次运行样本，不是固定门槛或线上 SLO。复跑耗时会变化。

| 集合 | 基线执行 ms | 修后 harness ms | 下一次入口检测最大耗时 ms |
|---|---:|---:|---:|
| Replay | 338.87 | 830.66 | 32.573 |
| Holdout | 345.427 | 808.95 | 31.282 |

基线包含 9 个 daily 回放和子进程启动；修后 harness 还包含 fixture/仓库初始化、正例前缀采集、重复追加和再次运行，因此两列不能作为速度对比。检测耗时只测触发后一次真实入口调用；未测量生产调度等待时间。没有将“首次事件”与“满足判定条件”混同。

```bash
PYTHONPATH=packages/rsi python3 -m unittest discover -s tests/rsi -v
```

实跑：423 tests，20.258s，exit 0。迁移事务回滚、旧六值 CHECK + 视图绑定/归档重名、同域 SHA 版本回填、无增量/仅元数据重放分区保留、Cindy 剪枝/子表轮数、日期/host occurrence、终态幂等与静默参数错误均有回归覆盖。会话汇总现在按日期和 host 输出窗口行，保留跨日会话的完整跨度（含中间无事件日期）；跨日防 fan-out 测试相应验证每窗 distinct session 与可加指标合计。
