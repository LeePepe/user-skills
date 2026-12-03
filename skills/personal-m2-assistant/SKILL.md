---
name: personal-m2-assistant
description: 个人跨 M2 唯一入口：将自然语言拆解到业务话题 M2，展示 Owner Gate 计划，并在明确批准后按 wave 派发或安全清理旧 M2。
---
# Personal M2 Assistant

`personal-m2-assistant` 是跨仓、跨会话的唯一总入口：理解个人指令、绑定业务话题 M2、预览计划，并在 Owner 明确拍板后派发。它不替代单仓 [`m2-dispatcher`](../m2-dispatcher/SKILL.md) 的 M2↔M1 Goal 生命周期。

## 触发与边界

- `/personal-m2-assistant <跨 M2 指令>` 与 `/m2 <跨 M2 指令>`（由 [`skill-slash-expander.ts`](../m2-dispatcher/scripts/skill-slash-expander.ts) 展开）。
- **汇总状态直查子命令（`subcommand_only` + `sync_linear_on_status=true`）**：支持 `/personal-m2-assistant status`（以及 `--status`、`汇总`、`查状态`、`汇总状态`、`状态汇总`、`查看状态`，含 `/m2 status` / `/m2 汇总` 转发），仅通过子参数触发，不新增独立顶层 slash 命令；触发时跳过 `--plan` 与 `ask_user` Owner Gate，直接执行 `python3 skills/personal-m2-assistant/scripts/m2-router.py --status --sync-linear`（默认同步 Linear `TIA-463`），输出 `unified_rollup_markdown`。
- **M3 只管按业务话题直接转发，绝不预设 `Hot-Append` 或越权替 M2 拆 Goal**。是否同页面微调走 `Hot-Append`，还是独立新 Feature（新建 `handoff/<goal-2>/spec.md` + 独立 TL/Task/PR），完全由 `M2-Dispatcher` 判定。
- **M3 负责补全 Context 与改写 `sub_prompt`**：
  - `sub_prompt`（`[Dispatched instruction]`）：将 Owner 简短/多目标口语拆解并改写为针对该 M2 的清晰、自包含中文指令（无论执行还是 Phase 0 讨论，均保留目标专属 `sub_prompt`，不将未拆分的总 `message` 混发给多个 Agent）。
  - `rag_context_hint`（`[RAG/context hint]`）：只补充已核实的短事实指针（2~5 行：关联单据/PR/Build 号、真实存在的路径、跨窗前置结论），禁写未经核实的猜测路径或长篇英文禁令说教。
- 当消息含“新的任务：”“新的讨论：”“单开一个 M2/Agent”等显式新开意图（包括“开两个新的 agent”等量词表达）且未指定复用 `session_id` 时，强制走 `NEW_M2`，不误绑同业务域的旧长会话。
- Jev 统一输出四档 `m2_disposition`：`NEW_M2_EXPLICIT`、`NEW_M2_TOPIC_SHIFT`、`REUSE_EXISTING_M2`、`REPLACE_STALE_M2`；新域不因同仓名相同而盲绑旧 Session，跨话题时保留旧窗并新建独立 Space。
- 业务话题与仓库映射唯一事实源是 [`m2-domain-map.json`](references/m2-domain-map.json)；`space`/`space_aliases` 是 Herdr Space 路由事实源，issue-cache 缺字段时按专属 Space、session slug 与唯一关键词回填。
- `--plan` 默认从 Linear `TIA-463` 快照读取 `spaces`/`agents`（`discovery.source="issue_cache"`），只有 `--live-herdr` 才实时扫描 Herdr；`agent_status=done` 可复用，`exited/stopped` 等终止状态不可复用。

## Owner Gate 与 Phase 0

1. `--plan` 只读发现、Jev/Falcon、Magpie 与缓存，不创建会话、关闭窗格或投递消息；默认展开所有 `~` 路径。当子参数为 `status` / `--status` / `汇总` / `查状态` / `汇总状态`（`is_status_subcommand_query` 命中 `subcommand_only`）时，直接短路至 `supervision_status(..., sync_linear=True)`（`sync_linear_on_status=true`），跳过 `--plan` 拆解与 `ask_user` Owner Gate 并直接输出 `unified_rollup_markdown`。
2. 计划输出 `plan.json`、`preview_markdown` 与终端 `preview_text`，同步 Linear Team TIA；使用 `ask_user` 请求 Owner 确认或修改。
3. 仅 Owner 明确批准后运行 `--apply --plan-file <plan.json> --approve`；缺少 `--approve` 必须 fail-closed。
4. 当消息包含“先讨论”“讨论一下”“先聊聊”“看看有哪些”“先调研”“不改代码”等探索意图时，`--plan` 设置 `phase0_discussion_only=true`，保留 M3 针对各目标拆解改写后的 `sub_prompt`（无专属 `sub_prompt` 时回退原消息），不预锁架构、指标层级或 `Hot-Append`。函数 `is_exploratory_discussion_message` 是确定性入口；“请直接修改代码”不匹配。
5. 派发后可生成 `post_apply_sync_task`，用 `--sync-herdr-to-issue` 更新 `TIA-463`；每个目标独立 `watchdog_tasks` / `watchdog_copilot_cli` / `--watch-target`，结果写入 `target_issue_writes`，累计码可达 `A2BCD`。安全 Allow 仅在合法 `apply_receipt`、目标匹配且命中只读安全基线时自动处理：`Allow path access`、`Curate Memory`、`Confirm folder trust`；业务决策永远交还 Owner。

## Grok Bot quota protection

`grok_bot_no_supervision` 在 `--caller-bot grok`、`--no-supervision`、`--no-routine` 或 Grok 模型环境启用：只执行 `--plan` → `ask_user` → `--apply`，不启动后台 `--watch` 或 Routine；返回 `watchdog_tasks: []`、`watchdog_cmd: null`。误调 `--watch` 会在 0 秒短路并返回 `grok_bot_supervision_disabled`；`--force-watch` 可显式覆盖。

## 派发、监督与安全

- 目标默认 `Gemini 4 Argon · 983K context`（`gemini-4-argon` / `long_context`）；NEW_M2 必须经安全 wrapper 使用 `--new-workspace --workspace-label <space> -- --model gemini-4-argon --context long_context`，不创建 Copilot Tab。人类路由提示以尾部 `<!-- herdr-origin:v1 kind=human_routed ... -->` 标记，并在 Herdr 标题、摘要和 Phase-0 检测前剥离。
- `wave_order` 只表示软顺序；非 Phase 0 探索请求时，`--plan` 通过 `skill_runtime.hybrid_rag`（`M2_HANDOFF_ROOT` / `--handoff-root`）自动检索 Top-3 历史 handoff（`rag_hits`）并注入 `rag_context_hint` / `context_pass`，新旧 M2 立即可见历史 `spec.md` 决策、`Owned Paths` 与踩坑回执（空目录优雅降级）。`stdout` transport 只输出 receipt，不产生副作用。
- 真静默要求最后 8 行无 `background /tasks`、`Working`、`Thinking`、`Running`、`Waiting for` 等活动标记；Goal TL 仍 `in_progress` 时继续监督。当监控的 Herdr Copilot M2 会话（具备合法 `apply_receipt` 且 `auto_unblock_enabled=True`）进入 `idle` 准备判定静默收口前，自动检查 `~/.copilot/session-state/<sid>/events.jsonl` 尾部：若在 `user.message` / `tool.execution_complete` 之后的最后一条 `assistant.message` 满足 `content.strip() == ""` 且 `toolRequests == []`，则在有界重试上限内调用 `herdr agent prompt <target> "刚才模型流在工具执行后返回了空响应中断，请基于已读取的上下文直接继续完成本轮回复。"` 自动唤醒续跑并记录 `auto_resumed` 回执。`--status`、`--watch`、`--plan` 输出 `table_plus_bullets` 风格 `unified_rollup_markdown`：进行中表格、空闲待命项目符号、仅在多波次有依赖时显示 Wave 依赖；人类 Markdown 隐藏 pane ID，JSON 的 `in_flight_details` 与 `remote_devices` 保留机器字段。
- `--cleanup-duplicates` 仅清理安全重复 idle M2；保护 `HERDR_PANE_ID`、`w1:p1`、`w2J:p1`、Cindy/大总管及 working/blocked 窗格。Context Eviction 仅在旧 Goal 完成、无 review/Owner decision 且 Jev 同时确认同 Goal 概率低于 0.35 与旧上下文为噪声时成立。
- `m2-board-hook.sh` 的 `agentStop` / `sessionEnd` hook 以锁、指纹和 60s 节流避免空转；Linear 同步按设备分片保留 Work / Non-Work、Backlog 与最近完成。
- **Cindy 原生 M2 会话与 Buddy 回传桥接（`auto_cindy_when_from_cindy` / `cindy_bridge.py`）**：
  - **`--transport` 与自动选路（`auto_cindy_when_from_cindy`）**：`--transport` 支持 `("auto", "herdr", "cindy", "dsh", "stdout")`。当 `transport="auto"` 且调用方来自 Cindy（传了 `--source-cindy-session-id`、`--auto-detect-cindy-source` 或处于 Cindy MCP 环境）时，自动将目标 M2 `transport` 解析为 `"cindy"`；非 Cindy 终端调用仍默认 `"herdr"`。
  - **🚨 Owner 硬性红线（`Cindy M3 -> Cindy M2 -> Herdr M1`）**：**仅 M3 -> M2 这一层在从 Cindy 发起时开为/复用本机 Cindy 原生 M2 会话**（便于 Owner 在 Cindy 会话内与 M2 深入讨论 `spec.md` / `design.md`）；**一旦在 Cindy M2 中拍板进入代码实现，M1 必须始终在 Herdr 中运行（Cindy M2 必须调用 `herdr-dispatch.sh` 在独立 git worktree 启动 M1 Team Lead），严禁把 M1 开在 Cindy 会话里！**
  - **Cindy 原生 M2 发现、替换与派发**：通过 `cindy_helper.call_tool(name="list_sessions", args={"limit": 50})` 发现本机已有 Cindy M2（`[M2] <space>` / `topic_id` / `working_dir`），**无条件排除发起方 M3 自身的 `source_cindy_session_id` 及 `M3`/`大总管`/`总管` 会话**；复用 Jev Context Eviction（`REPLACE_STALE_M2` 新建干净 Cindy M2 并可经 `archive_sessions` 归档旧会话，严禁对 Cindy 会话调 `herdr pane close`）。`NEW_M2` 走 `create` 模式（严禁传 `target_session_id`，传 `title="[M2] <space>"`, `working_dir`, `device="local"`, `message="/m2-dispatcher\n\n..."` → `cindy.send_to_session.create`）；`EXISTING_M2` 走 `jump` 模式（传 `target_session_id` → `cindy.send_to_session.jump`）。
  - **严禁读写 `cindy-*.db` SQLite**；未提供来源会话时置 `cindy_callback_status="unconfigured"`，绝不把 Herdr Agent/Pane ID（`m2-*-r1`、`wK7:p1`）当作 Cindy Session ID，且本机始终锁定 `local`。严格区分 `accepted`/`resumed`/`already-active`、`queued`（`delivery_state="pending"`）、`unknown`（`DELIVERY_UNKNOWN` 先经 `delivery_id` / `list_session_queue` / `get_chat_history` 对账再决定重发）与 `failed`，按 `event_key = "{plan_id}:{slot_id}:r{run_seq}:{terminal_status}"` 幂等去重。
  - `--watch` 同时支持 Herdr（`herdr agent get <target>` 兜底）与 Cindy M2（轮询 `get_task_digest` + `list_session_queue` + `get_chat_history` + `handoff/<goal>/ledger.md` M1 状态，免 `pane_id` 白名单防误删）；进入 `idle`/`done`/`blocked`/`missing` 时自动向来源 Cindy M3 回传报告并附带 Cindy M2 的 `Session URL`（`sessionUrl`）。

## CLI

```bash
python3 skills/personal-m2-assistant/scripts/m2-router.py --status --sync-linear
python3 skills/personal-m2-assistant/scripts/m2-router.py status --json
python3 skills/personal-m2-assistant/scripts/m2-router.py --plan \
  --message '先检查通知开关，再写篇学习博客' --json
python3 skills/personal-m2-assistant/scripts/m2-router.py --rag-query 'notification toggle spec' \
  --use-jev --json
python3 skills/personal-m2-assistant/scripts/m2-router.py --apply \
  --plan-file /tmp/m2-plan.json --apply-receipt-file /tmp/m2-apply.json --approve --json
python3 skills/personal-m2-assistant/scripts/m2-router.py --sync-herdr-to-issue \
  --plan-file /tmp/m2-plan.json --apply-receipt-file /tmp/m2-apply.json --hub-issue TIA-463 --json
python3 skills/personal-m2-assistant/scripts/m2-router.py --watch \
  --plan-file /tmp/m2-plan.json --watch-target sapphire-notification --interval 15 --max-wait 2400 --json
```

常用离线参数：`--targets-json`、`--mock-jev-json`、`--mock-magpie-json`、`--mock-cindy-mcp-json`、`--domain-map-file`、`--handoff-root`、`--rag-top-k`、`--preview-md-file`、`--transport cindy|herdr|dsh|stdout`、`--no-herdr`、`--no-dsh`。完整参数以 `--help` 为准。

JSON 输出默认启用 stdout 预算锁：`--json` 默认 `<=12288` bytes，`--summary`/`--compact` 默认 `<=4096` bytes，`--full` 可输出完整负载，`--max-bytes <N>` 可覆盖预算（`N>=1`）。`--plan-out`/`--output` 可将完整 `--plan` JSON 落盘；`--dir`/`--handoff-dir` 是 `--handoff-root` 别名。

## 相关节点与验证

- How-To：[`I7 Unified M2 Ingress`](../workflow-hub/references/how-to-nodes.md)。
- 向后兼容入口：[`m2-dispatcher/scripts/m2-router.py`](../m2-dispatcher/scripts/m2-router.py)；权威 CLI 是本技能 `scripts/m2-router.py`，实现抽屉位于 `scripts/m2_router_core/`。
- 验证抽屉：[`eval-cases.json`](references/eval-cases.json)（Script-Only Data Drawer，使用 L2 CLI，不全量阅读）。
- 入口检查：`sh skills/personal-m2-assistant/scripts/install-m2-board-hook.sh --help`。
- 回归：`python3 -m unittest scripts/test_m2_router_rag.py scripts/test_m2_router.py scripts/test_personal_m2_retro.py scripts/test_verify_skills.py`；`skill_contract.py audit/eval --skill personal-m2-assistant --strict`；`./scripts/verify`。
