---
name: personal-m2-assistant
description: "个人跨 M2 唯一入口 (/m2)：拆解派发任务到 M2 窗口，跨 M2 巡检在途任务与同步 TIA-463 看板，展示 Owner Gate 按 wave 派发或清理。Not for Xcode."
---
# Personal M2 Assistant

`personal-m2-assistant` 是跨仓、跨会话唯一总入口：理解指令、绑定业务话题 M2、预览计划并在 Owner 拍板后派发。它不替代单仓 [`m2-dispatcher`](../m2-dispatcher/SKILL.md) 的 M2↔M1 生命周期。

## 触发与边界

- `/personal-m2-assistant <跨 M2 指令>` 与 `/m2 <跨 M2 指令>`（由 [`skill-slash-expander.ts`](../m2-dispatcher/scripts/skill-slash-expander.ts) 展开）。
- **汇总状态直查子命令（`subcommand_only` + `sync_linear_on_status=true`）**：支持 `/personal-m2-assistant status`（`--status`、`汇总`、`查状态`、`汇总状态`、`状态汇总`、`查看状态`，含 `/m2 status`/`/m2 汇总`），仅子参数触发、不增顶层 slash；跳过 `--plan` 与 `ask_user`，直跑 `python3 skills/personal-m2-assistant/scripts/m2-router.py --status --sync-linear` 输出 `unified_rollup_markdown`。
- **宿主无关三层角色契约与 `Default = M2`（`Explicit-M3-Only`）**：
  - **默认角色 `M2`（`Explicit-M3-Only`）**：只有 Owner 明确指定为 `M3` 的会话（或显式 `/m2` M3 入口）才作为 `M3`；其余一律默认 `Domain M2`。
  - **角色层（Tool-Agnostic）**：显式 M3 只管按业务话题直接转发给常驻 **`Domain M2`**（讨论与 `spec.md`/`design.md` 定标）；代码实现交**单层 `M1`**。`Hot-Append` vs 新建 `handoff/<goal-2>/spec.md` 归 `M2-Dispatcher` 判定。
  - **运行态派发适配器（`Runtime Dispatch Adapter`）**：`--transport orca|cindy|herdr|dsh|stdout`；由 `--surface-config-dir`/`M2_ROUTER_CONFIG_DIR`（[`policy.yaml`](references/surface-config-example/policy.yaml)+`surfaces/*.yaml`）加载；`--init-surface-config` 幂等落盘不覆盖自定义；`--resolve-role` 解 `role_dispatch`；`--resolve-pr-merge` 联动 `operator-policy.json` 与 `policy.pr_merge` 并注入 `--plan`/派发。
  - **四档分流 + 隐形 Skill + Bunny 预算**：`--plan` 判 `L0`/`L1`/`L2`/`L3`/`M1_code`（`L0` 返 `bypass_global_context=true`），非 `L0` 注入 `howto_flow.py` `reuse_manifest`；`--check-router-budget` 控 `router_max_lookup_rounds`。
- **M3 补全 Context 与改写 `sub_prompt`**：
  - `sub_prompt`（`[Dispatched instruction]`）保持目标专属自包含中文指令；`rag_context_hint`（`[RAG/context hint]`）仅补 2~5 行已核实短指针。
  - **M3 硬规则**：非阻塞、零直接查源码/日志/DB。L1 契约与只读门禁见 [`references/m3-orchestration-contract.md`](references/m3-orchestration-contract.md)（`--check-m3-boundary --events-jsonl <file> --json`）。
  - **Cindy 条件读取**：仅 `transport=cindy` 或需 Cindy 原生 primitive 时读 [`../cindy-runtime/SKILL.md`](../cindy-runtime/SKILL.md)。
- 含“新的任务：”“新的讨论：”“单开一个 M2/Agent”（含“开两个新的 agent”）且未指定 `session_id` 时，强制走 `NEW_M2`，不误绑旧长会话。
- Jev 输出四档 `m2_disposition`：`NEW_M2_EXPLICIT`、`NEW_M2_TOPIC_SHIFT`、`REUSE_EXISTING_M2`、`REPLACE_STALE_M2`；新域不因同仓盲绑旧窗，跨话题保留旧窗并建独立 Space。
- 业务话题与仓库映射唯一事实源是 [`m2-domain-map.json`](references/m2-domain-map.json)；`space`/`space_aliases` 为 Space 路由源，issue-cache 缺字段时按 Space、slug 与关键词回填。
- `--plan` 默认读 Linear `TIA-463` 快照（`discovery.source="issue_cache"`），仅 `--live-herdr` 实时扫 Herdr；`agent_status=done` 可复用，`exited/stopped` 不可复用。

## Owner Gate 与 Phase 0

1. `--plan` 只读发现、Jev/Falcon、Magpie 与缓存，不建会话、关窗或投递；默认展开 `~`。子参数为 `status`/`--status`/`汇总`/`查状态`（`is_status_subcommand_query` 命中 `subcommand_only`）时短路至 `supervision_status(..., sync_linear=True)`（`sync_linear_on_status=true`），跳过 `--plan` 与 `ask_user` 输出 `unified_rollup_markdown`。
2. 计划输出 `plan.json`、`preview_markdown` 与 `preview_text`，同步 Linear Team TIA；用 `ask_user` 请 Owner 确认。
3. 仅 Owner 批准后跑 `--apply --plan-file <plan.json> --approve`；缺 `--approve` 必须 fail-closed。
4. 含“先讨论”“讨论一下”“先聊聊”“看看有哪些”“先调研”“不改代码”等探索意图时，`--plan` 设 `phase0_discussion_only=true`，保留目标专属 `sub_prompt`，不预锁架构/`Hot-Append`。`is_exploratory_discussion_message` 为确定性入口；“请直接修改代码”不匹配。
5. 派发后经 `--sync-herdr-to-issue` 更新 `TIA-463`；各目标独立 `watchdog_tasks` / `watchdog_copilot_cli` / `--watch-target`，写入 `target_issue_writes`，累计码达 `A2BCD`。安全 Allow 仅在合法 `apply_receipt` 且命中只读基线时自动放行：`Allow path access`、`Curate Memory`、`Confirm folder trust`；业务决策交还 Owner。

## Grok Bot quota protection

`grok_bot_no_supervision` 在 `--caller-bot grok`、`--no-supervision`、`--no-routine` 或 Grok 环境下启用：仅走 `--plan`→`ask_user`→`--apply`，不启 `--watch`/Routine；返 `watchdog_tasks: []`、`watchdog_cmd: null`。误调 `--watch` 0s 短路返 `grok_bot_supervision_disabled`；`--force-watch` 可覆盖。

## 派发、监督与安全

- 目标默认 `Gemini 4 Argon · 983K context`（`gemini-4-argon` / `long_context`）；NEW_M2 经安全 wrapper 用 `--new-workspace --workspace-label <space> -- --model gemini-4-argon --context long_context`，不建 Copilot Tab。人类路由提示以尾部 `<!-- herdr-origin:v1 kind=human_routed ... -->` 标记，在标题、摘要和 Phase-0 检测前剥离。
- 非 Phase 0 `--plan` 经 `skill_runtime.hybrid_rag`（`M2_HANDOFF_ROOT` / `--handoff-root`）检索 Top-3 handoff，注入 `rag_context_hint` / `context_pass`；`stdout` 只输出 receipt。
- 真静默：末 8 行不出现后台工作态词；Goal TL `in_progress` 时继续监督。Herdr 空响应按事件尾部有界重试并记录 `auto_resumed`；`--status`、`--watch`、`--plan` 输出 `unified_rollup_markdown`（JSON 保留 `in_flight_details` 与 `remote_devices`）。
- `--cleanup-duplicates` 仅清安全重复 idle M2；保护 `HERDR_PANE_ID`、`w1:p1`、`w2J:p1`、Cindy/大总管及 working/blocked 窗格。Context Eviction 仅在旧 Goal 完成、无 review/Owner decision，且非同 Skill/模块未膨胀（`< 50%`）连续演进，并经 Jev 确认旧上下文为噪声（或已膨胀 `>= 50%` / 跨无关问题）时成立。
- `m2-board-hook.sh` 的 `agentStop` / `sessionEnd` hook 以锁、指纹和 60s 节流防空转；Linear 同步按设备分片保留 Work / Non-Work、Backlog 与最近完成。
- **Cindy / Orca 传输适配器**（`cindy_bridge.py` / `orca_bridge.py`）：
  - `--transport` 支持 `("auto", "herdr", "cindy", "orca", "dsh", "stdout")`；来自 Cindy 且为 `auto` 时解析为 `cindy`（`auto_cindy_when_from_cindy`），否则默认 `herdr`；`orca` 命中 `specialists`（如 `email`/`teams`）直路由专职 Bot，L2 话题按 `chat_title_prefix` 复用/新建同 Bot 多 Chat（`--chat <id|new>`），并输出 `surface_primitives`。
  - **`M1-in-Herdr` 与 Cindy M2 多角色编排**：走 `transport="cindy"` 时，仅 M3 -> M2 开启/复用本机 Cindy 会话承载 Domain M2（M2 可用 `cindy_subagent` `scout`/`planner`/`reviewer`/`worker`、`async: true, notify: false`，`cindy_orca`，或 `get_chat_history`/`send_to_session(target_session_id=...)` 调查起草审方案；当前禁用 `freehand` `acp`）；定标明确 Goal + Plan 进入代码实现后，M1 必须始终在 Herdr 中运行（经无头 `herdr-dispatch.sh --role team_lead`），严禁把 M1 开在 Cindy 会话里（禁 `send_to_session` create 模式建 M1）。
  - **Cindy M2 发现、替换与派发**：经 `cindy_helper.call_tool(name="list_sessions", args={"limit": 50})` 发现已有会话（`[M2] <space>` / `topic_id` / `working_dir`），**无条件排除发起方 M3 自身的 `source_cindy_session_id` 及 `M3`/`大总管`/`总管` 会话**；`REPLACE_STALE_M2` 新建干净会话并可经 `archive_sessions` 归档旧窗（禁对 Cindy 调 `herdr pane close`）。`NEW_M2` 走 `create`（禁传 `target_session_id`，传 `title="[M2] <space>"`, `working_dir`, `device="local"`, `message="/m2-dispatcher\n\n..."` → `cindy.send_to_session.create`）；`EXISTING_M2` 走 `jump`（传 `target_session_id` → `cindy.send_to_session.jump`）。
  - **严禁读写 `cindy-*.db` SQLite**；未提供来源会话置 `cindy_callback_status="unconfigured"`，不把 Herdr ID（`m2-*-r1`、`wK7:p1`）当 Cindy Session ID，本机锁定 `local`。区分 `accepted`/`resumed`/`already-active`、`queued`（`delivery_state="pending"`）、`unknown`（`DELIVERY_UNKNOWN` 经 `delivery_id` / `list_session_queue` / `get_chat_history` 对账）与 `failed`，按 `event_key = "{plan_id}:{slot_id}:r{run_seq}:{terminal_status}"` 去重。
- `--watch` 支持 Herdr（`herdr agent get <target>`）与 Cindy M2（轮询 `get_task_digest` + `list_session_queue` + `get_chat_history` + `handoff/<goal>/ledger.md` M1 状态，免 `pane_id` 白名单防误删）；进 `idle`/`done`/`blocked`/`missing` 时回传报告附 `Session URL`（`sessionUrl`）。
- **双轨 SSOT + 本地缓存（v2）**：Work（`work-business`）以 `/work-board` 为 SSOT，Personal 以 `/linear-board` 为 SSOT，强制单向隐私墙；本机 SQLite 缓存（`m2_store.py`）支撑 `space`（Jev `SpaceTidy`）、`library`（PoW）、`inbox`、`reactions.py` 与 `--enforce-round-budget`。

## CLI

```bash
python3 skills/personal-m2-assistant/scripts/m2-router.py --status --sync-linear
python3 skills/personal-m2-assistant/scripts/m2-router.py status --json
python3 skills/personal-m2-assistant/scripts/m2-router.py space --tidy --json   # | library | inbox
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

常用离线参数：`--targets-json`、`--mock-jev-json`、`--mock-magpie-json`、`--mock-cindy-mcp-json`、`--mock-orca-json`、`--surface-config-dir`、`--surface-config`、`--domain-map-file`、`--handoff-root`、`--transport orca|cindy|herdr|dsh|stdout`、`--include-orca`、`--check-router-budget`、`--resolve-role`、`--resolve-pr-merge`、`--init-surface-config`、`--no-herdr`、`--no-dsh`。完整参数以 `--help` 为准。

JSON 输出默认启用 stdout 预算锁：`--json` `<=12288` bytes，`--summary`/`--compact` `<=4096` bytes，`--full` 输出完整负载，`--max-bytes <N>` 覆盖预算（`N>=1`）。`--plan-out`/`--output` 将完整 `--plan` JSON 落盘；`--dir`/`--handoff-dir` 为 `--handoff-root` 别名。

## 相关节点与验证

- How-To：[`I7 Unified M2 Ingress`](../workflow-hub/references/how-to-nodes.md)。
- 向后兼容入口：[`m2-dispatcher/scripts/m2-router.py`](../m2-dispatcher/scripts/m2-router.py)；权威 CLI 是本技能 `scripts/m2-router.py`。
- 验证抽屉：[`eval-cases.json`](references/eval-cases.json)（Script-Only Data Drawer）。
- 入口检查：`sh skills/personal-m2-assistant/scripts/install-m2-board-hook.sh --help`。
- 回归：`python3 -m unittest scripts/test_personal_m2_v2.py scripts/test_m2_router_rag.py scripts/test_m2_router.py scripts/test_personal_m2_retro.py scripts/test_verify_skills.py`；`skill_contract.py audit/eval --skill personal-m2-assistant --strict`；`./scripts/verify`。
