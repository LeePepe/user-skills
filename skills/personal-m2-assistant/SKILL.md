---
name: personal-m2-assistant
description: "个人跨 M2 唯一入口 (/m2)：拆解派发任务到 M2 窗口，跨 M2 巡检在途任务与同步 TIA-463 看板，展示 Owner Gate 按 wave 派发或清理。Not for Xcode."
---
# Personal M2 Assistant

`personal-m2-assistant` 是跨仓、跨会话唯一总入口：理解指令、绑定业务话题 M2、预览计划并在 Owner 拍板后派发。它不替代单仓 [`m2-dispatcher`](../m2-dispatcher/SKILL.md) 的 M2↔M1 生命周期。

## 触发与边界

- `/personal-m2-assistant <跨 M2 指令>` 与 `/m2 <跨 M2 指令>`（由 [`skill-slash-expander.ts`](../m2-dispatcher/scripts/skill-slash-expander.ts) 展开）。
- **汇总状态直查子命令（`subcommand_only` + `sync_linear_on_status=true`）**：支持 `/personal-m2-assistant status`（`--status`、`汇总`、`查状态`、`汇总状态`、`状态汇总`、`查看状态`，含 `/m2 status`/`/m2 汇总`），仅子参数触发、不增顶层 slash；跳过 `--plan` 与 `ask_user`，直跑 `python3 skills/personal-m2-assistant/scripts/m2-router.py --status --sync-linear` 输出 `unified_rollup_markdown`。
- **宿主无关三层角色契约与 `Default = M2`（`Explicit-M3-Only` 铁律）**：
  - **默认协调角色一律为 `M2`（`Explicit-M3-Only`）**：**只有 Owner 明确指定为 `M3` 的会话/入口（或显式 `/m2` M3 入口）才作为 `M3` 运行；其余所有领域会话、交互窗口或协调者一律默认走 `Domain M2`！** 严禁同级会话（如 `全局视图` 属 `Domain M2`，绝非 `M3`）自封 `M3` 或套娃派生无头假 `M2`。
  - **角色层（Tool-Agnostic，禁等同单一宿主）**：显式 M3 只管按业务话题直接转发给常驻 **`Domain M2`**（领域讨论与 `spec.md`/`design.md` 定标协调者）；**杜绝 `M3 -> headless fake M2 -> M1 TL -> Writer` 四层双包**，代码实现交**单层 `M1`**。M3 不预设 `Hot-Append` 或替 `M2` 拆 Goal，`Hot-Append` vs 新建 `handoff/<goal-2>/spec.md` 归 `M2-Dispatcher` 判定。
  - **运行态派发适配层（`Runtime Dispatch Adapter`）**：按宿主动态绑定（`--transport cindy|herdr|dsh|stdout`），角色禁写死单一工具。
- **M3 补全 Context 与改写 `sub_prompt`**：
  - `sub_prompt`（`[Dispatched instruction]`）：改写为目标 M2 清晰自包含中文指令（执行与 Phase 0 均保留专属 `sub_prompt`，不混发总 `message`）。
  - `rag_context_hint`（`[RAG/context hint]`）：仅补已核实短指针（2~5 行：单据/PR/Build、真实路径、前置结论），禁猜测路径或英文说教。
- 含“新的任务：”“新的讨论：”“单开一个 M2/Agent”（含“开两个新的 agent”）且未指定 `session_id` 时，强制走 `NEW_M2`，不误绑旧长会话。
- Jev 输出四档 `m2_disposition`：`NEW_M2_EXPLICIT`、`NEW_M2_TOPIC_SHIFT`、`REUSE_EXISTING_M2`、`REPLACE_STALE_M2`；新域不因同仓盲绑旧窗，跨话题保留旧窗并建独立 Space。
- 业务话题与仓库映射唯一事实源是 [`m2-domain-map.json`](references/m2-domain-map.json)；`space`/`space_aliases` 为 Space 路由源，issue-cache 缺字段时按 Space、slug 与关键词回填。
- `--plan` 默认读 Linear `TIA-463` 快照（`discovery.source="issue_cache"`），仅 `--live-herdr` 实时扫 Herdr；`agent_status=done` 可复用，`exited/stopped` 不可复用。

## Owner Gate 与 Phase 0

1. `--plan` 只读发现、Jev/Falcon、Magpie 与缓存，不建会话、关窗或投递消息；默认展开 `~`。子参数为 `status` / `--status` / `汇总` / `查状态`（`is_status_subcommand_query` 命中 `subcommand_only`）时短路至 `supervision_status(..., sync_linear=True)`（`sync_linear_on_status=true`），跳过 `--plan` 与 `ask_user` 输出 `unified_rollup_markdown`。
2. 计划输出 `plan.json`、`preview_markdown` 与 `preview_text`，同步 Linear Team TIA；用 `ask_user` 请 Owner 确认。
3. 仅 Owner 批准后跑 `--apply --plan-file <plan.json> --approve`；缺 `--approve` 必须 fail-closed。
4. 含“先讨论”“讨论一下”“先聊聊”“看看有哪些”“先调研”“不改代码”等探索意图时，`--plan` 设 `phase0_discussion_only=true`，保留目标专属 `sub_prompt`，不预锁架构/`Hot-Append`。`is_exploratory_discussion_message` 为确定性入口；“请直接修改代码”不匹配。
5. 派发后经 `--sync-herdr-to-issue` 更新 `TIA-463`；各目标独立 `watchdog_tasks` / `watchdog_copilot_cli` / `--watch-target`，写入 `target_issue_writes`，累计码达 `A2BCD`。安全 Allow 仅在合法 `apply_receipt` 且命中只读基线时自动放行：`Allow path access`、`Curate Memory`、`Confirm folder trust`；业务决策交还 Owner。

## Grok Bot quota protection

`grok_bot_no_supervision` 在 `--caller-bot grok`、`--no-supervision`、`--no-routine` 或 Grok 模型环境启用：只执行 `--plan` → `ask_user` → `--apply`，不启动后台 `--watch` 或 Routine；返回 `watchdog_tasks: []`、`watchdog_cmd: null`。误调 `--watch` 会在 0 秒短路并返回 `grok_bot_supervision_disabled`；`--force-watch` 可显式覆盖。

## 派发、监督与安全

- 目标默认 `Gemini 4 Argon · 983K context`（`gemini-4-argon` / `long_context`）；NEW_M2 经安全 wrapper 用 `--new-workspace --workspace-label <space> -- --model gemini-4-argon --context long_context`，不建 Copilot Tab。人类路由提示以尾部 `<!-- herdr-origin:v1 kind=human_routed ... -->` 标记，在标题、摘要和 Phase-0 检测前剥离。
- `wave_order` 为软顺序；非 Phase 0 请求时，`--plan` 经 `skill_runtime.hybrid_rag`（`M2_HANDOFF_ROOT` / `--handoff-root`）检索 Top-3 历史 handoff（`rag_hits`）注入 `rag_context_hint` / `context_pass`，呈现历史 `spec.md`、`Owned Paths` 与回执（空目录降级）。`stdout` 只输出 receipt。
- 真静默要求末 8 行无 `background /tasks`、`Working`、`Thinking`、`Running`、`Waiting for`；Goal TL 仍 `in_progress` 时续盯。监控的 Herdr Copilot M2（具合法 `apply_receipt` 且 `auto_unblock_enabled=True`）进 `idle` 收口前，检查 `~/.copilot/session-state/<sid>/events.jsonl` 尾部：若 `user.message` / `tool.execution_complete` 后末条 `assistant.message` 满足 `content.strip() == ""` 且 `toolRequests == []`，有界重试内调 `herdr agent prompt <target> "刚才模型流在工具执行后返回了空响应中断，请基于已读取的上下文直接继续完成本轮回复。"` 唤醒续跑并记 `auto_resumed`。`--status`、`--watch`、`--plan` 输出 `table_plus_bullets` 风格 `unified_rollup_markdown`（隐藏 pane ID，JSON `in_flight_details` 与 `remote_devices` 保留机器字段）。
- `--cleanup-duplicates` 仅清安全重复 idle M2；保护 `HERDR_PANE_ID`、`w1:p1`、`w2J:p1`、Cindy/大总管及 working/blocked 窗格。Context Eviction 仅在旧 Goal 完成、无 review/Owner decision，且非同 Skill/模块未膨胀（`< 50%`）连续演进，并经 Jev 确认旧上下文为噪声（或已膨胀 `>= 50%` / 跨无关问题）时成立。
- `m2-board-hook.sh` 的 `agentStop` / `sessionEnd` hook 以锁、指纹和 60s 节流防空转；Linear 同步按设备分片保留 Work / Non-Work、Backlog 与最近完成。
- **Cindy 传输适配器与回传桥接（`Runtime Dispatch Adapter: transport=cindy` / `auto_cindy_when_from_cindy` / `cindy_bridge.py`）**：
  - **`--transport` 与自动选路（`auto_cindy_when_from_cindy`）**：`--transport` 支持 `("auto", "herdr", "cindy", "dsh", "stdout")`。当 `transport="auto"` 且调用方来自 Cindy（传 `--source-cindy-session-id`、`--auto-detect-cindy-source` 或处 Cindy MCP 环境）时，将目标 M2 `transport` 解析为 `"cindy"`；非 Cindy 默认 `"herdr"`。
  - **🚨 Owner 硬性红线（`M1-in-Herdr`）与 Cindy M2 非阻塞多角色编排**：走 `transport="cindy"` 时，**仅 M3 -> M2 开启/复用本机 Cindy 会话承载 Domain M2**（主对话 `<=10s` 返回不堵队列；M2 可用 `cindy_subagent` `scout`/`planner`/`reviewer`/`worker`、`>15s` 传 `async: true, notify: false`，`cindy_orca` 右侧抽屉 Worker，或 `get_chat_history`/`send_to_session(target_session_id=...)` 调查起草审方案；当前禁用 `freehand` `acp`）；**一旦定标明确 Goal + Plan 进入代码实现，M1 必须始终在 Herdr 中运行（经无头 `herdr-dispatch.sh --role team_lead`），严禁把 M1 开在 Cindy 会话里（禁 `send_to_session` create 模式建 M1）或套无头伪 M2！**
  - **Cindy M2 发现、替换与派发**：经 `cindy_helper.call_tool(name="list_sessions", args={"limit": 50})` 发现已有会话（`[M2] <space>` / `topic_id` / `working_dir`），**无条件排除发起方 M3 自身的 `source_cindy_session_id` 及 `M3`/`大总管`/`总管` 会话**；`REPLACE_STALE_M2` 新建干净会话并可经 `archive_sessions` 归档旧窗（禁对 Cindy 调 `herdr pane close`）。`NEW_M2` 走 `create`（禁传 `target_session_id`，传 `title="[M2] <space>"`, `working_dir`, `device="local"`, `message="/m2-dispatcher\n\n..."` → `cindy.send_to_session.create`）；`EXISTING_M2` 走 `jump`（传 `target_session_id` → `cindy.send_to_session.jump`）。
  - **严禁读写 `cindy-*.db` SQLite**；未提供来源会话置 `cindy_callback_status="unconfigured"`，不把 Herdr ID（`m2-*-r1`、`wK7:p1`）当 Cindy Session ID，本机锁定 `local`。区分 `accepted`/`resumed`/`already-active`、`queued`（`delivery_state="pending"`）、`unknown`（`DELIVERY_UNKNOWN` 经 `delivery_id` / `list_session_queue` / `get_chat_history` 对账）与 `failed`，按 `event_key = "{plan_id}:{slot_id}:r{run_seq}:{terminal_status}"` 去重。
- `--watch` 支持 Herdr（`herdr agent get <target>`）与 Cindy M2（轮询 `get_task_digest` + `list_session_queue` + `get_chat_history` + `handoff/<goal>/ledger.md` M1 状态，免 `pane_id` 白名单防误删）；进 `idle`/`done`/`blocked`/`missing` 时回传报告附 `Session URL`（`sessionUrl`）。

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

JSON 输出默认启用 stdout 预算锁：`--json` `<=12288` bytes，`--summary`/`--compact` `<=4096` bytes，`--full` 输出完整负载，`--max-bytes <N>` 覆盖预算（`N>=1`）。`--plan-out`/`--output` 将完整 `--plan` JSON 落盘；`--dir`/`--handoff-dir` 为 `--handoff-root` 别名。

## 相关节点与验证

- How-To：[`I7 Unified M2 Ingress`](../workflow-hub/references/how-to-nodes.md)。
- 向后兼容入口：[`m2-dispatcher/scripts/m2-router.py`](../m2-dispatcher/scripts/m2-router.py)；权威 CLI 是本技能 `scripts/m2-router.py`。
- 验证抽屉：[`eval-cases.json`](references/eval-cases.json)（Script-Only Data Drawer）。
- 入口检查：`sh skills/personal-m2-assistant/scripts/install-m2-board-hook.sh --help`。
- 回归：`python3 -m unittest scripts/test_m2_router_rag.py scripts/test_m2_router.py scripts/test_personal_m2_retro.py scripts/test_verify_skills.py`；`skill_contract.py audit/eval --skill personal-m2-assistant --strict`；`./scripts/verify`。
