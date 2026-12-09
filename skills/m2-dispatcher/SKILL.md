---
name: m2-dispatcher
description: "M2-Dispatcher 编排内核：管理交互式入口（M2）与后台 Herdr Goal Steering（M1 TL）生命周期合同，涵盖 Phase 0 Spec 对齐、写入边界检查 (check M2 write boundary before editing handoff)、ledger delta / supersede pivoted goal、preflight locks & counter-case evaluation、开 TL、热追加与回收。Not for app business logic."
---

# m2-dispatcher ↔ M1-Steering (TL)

Canonical skill: `m2-dispatcher`; role **M2-Dispatcher**. Task-level 1-Hop execution belongs to [`team-lead`](../team-lead/SKILL.md).

## Role-Based Routing（按角色唯一必读抽屉 + 唯一必跑 CLI）

| Role | Single mandatory L1 drawer | Single mandatory L2 CLI |
|---|---|---|
| Role: M2-Dispatcher | `references/pr-dag-auto-heal.md` | `goal-supervisor.py status --check` |
| Role: M1-TL | `../team-lead/references/ledger.md` | `goal-queue.py next-wave --mark-in-progress` |
| Role: Writer | `../team-lead/references/bots-and-agents.md` | `feedback_guard.py pre-review-check` |
| Role: Reviewer | `../team-lead/references/ledger.md` | `feedback_guard.py pre-review-check` |

## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| Goal lifecycle/DAG | `references/pr-dag-auto-heal.md` | `goal-supervisor.py status --check` |
| TL handoff | `../team-lead/references/ledger.md` | `herdr-dispatch.sh --role team_lead` |
| blocked/review recovery | `../team-lead/references/bots-and-agents.md` | `feedback_guard.py pre-review-check` |
| M2 write-boundary / Goal pivot / incremental ledger read | `references/pr-dag-auto-heal.md` | `python3 skills/m2-dispatcher/scripts/m2_preflight.py ledger-delta --handoff-dir <dir> --json` |
| verification | [eval-cases.json](references/eval-cases.json) (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view) | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill m2-dispatcher --strict` |

## Boundaries

M2 owns Owner Gate, single-file `spec.md` (`<=80` lines), `design.md`, hot append, monitoring, and `blocked-<agent>-<ts>.md` alerts; recovery is fail-closed. **M2 edits only `handoff/**`; it rejects repo code/test/config edits and never spawns code-editing leaf Writers.** M2 writes one concise `handoff/<goal>/spec.md` (`<=80` lines; plus `preview-selection.json` for UI Layer-1) and launches M1 (`team-lead`) in `worktrees/` via `herdr-dispatch.sh --new-workspace --role team_lead --name <goal>-goal-tl-r1`; M2 does not author multi-file `ledger.md / queue.json / briefs/*.md`. Task splitting, conflict resolution, and code execution belong to M1, recorded in `ledger.md`.

- **Host-Agnostic Role Layer (`Explicit-M3-Only` / `Default = M2`) vs. Runtime Dispatch Adapter (`Role != Host Tool`)**:
  - **Default Role is ALWAYS `M2` (`Explicit-M3-Only` Rule)**: 只有 Owner 明确指定为 `M3` 的会话/入口才作为 `M3` 运行；其余所有领域会话、交互窗口或协调者一律默认走 `Domain M2`。
  - **Role Contract (Host-Agnostic)**: 显式 `M3` 跨域分诊并交常驻 **`Domain M2`**（领域讨论与 `spec.md`/`design.md` 定标协调者，宿主无关，禁等同单一工具）。Phase 0 探查 `>5–8` 文件或陌生上游时，`Domain M2` 委托只读 `Explorer` 角色（回 `<=20` 行带引用结论）；定标后代码修改与验证/PR 直交**单层 `M1`**，M2 禁直改代码。
  - **Local-First Schema & Large-JSON Script Rule**: 只读/MVP 消费优先直读本机 L5 JSON 快照与内置指南，禁先爬上游 GitHub 源码或 L4 SQL 生成器。For large JSON/data files (`>1000` lines or `>100 KB`), inspect schema, deduplicate keys, and validate updates via deterministic scripts (`jq` / `python3`) rather than full-file `read` or inline patches.
  - **Runtime Dispatch Binding / Adapter (Tool-Specific Binding)**: 按宿主动态绑定，角色禁写死单一工具（`Domain M2` -> Cindy 会话、Herdr/CLI 窗格或 ADE；`Read-Only Explorer` -> 宿主原生快速只读子代理，如 Pi/Cindy `scout`、Copilot CLI / Claude Code / Codex `explore` / `Task` 或 `herdr-dispatch.sh --role explorer`，配 `gpt-5.4-mini` / `mai-code-2-flash`；`Single-Layer M1` -> 独立 `worktrees/` 下 `herdr-dispatch.sh --role team_lead`）。
- **Cindy 传输适配器、M2 多角色编排与 `M1-in-Herdr` 边界（`auto_cindy_when_from_cindy`）**：
  - **`M1-in-Herdr` 边界**：`auto_cindy_when_from_cindy` / `--transport cindy` 仅承载 `M3 -> Domain M2`。M1 必须始终在 Herdr 中运行：M2 落盘单文件 `handoff/<goal>/spec.md`（`<=80` 行；UI Layer-1 另附 `preview-selection.json`）后，经无头 `herdr-dispatch.sh --new-workspace --role team_lead --name <goal>-goal-tl-r1` 在独立 git worktree 启动/唤醒 Herdr M1；严禁使用 `cindy_helper.send_to_session` 或任何方式把 M1（或 Writer/Reviewer）开在 Cindy 会话里（禁省略 `target_session_id` 的 create 模式建 M1）。
  - **Cindy M2 多角色编排**：调查、起草 `spec.md`/`design.md`、生成 Layer-1 HTML 预览或异厂商审方案可调度：① 原生 `cindy_subagent`（同步仅用于 `limit <= 100` lines 有界只读探查，如 `scout` `mai-code-2-flash`；`planner` `gemini-4-neon`、`reviewer` `gpt-6.1-sol`/`gemini-4-carbon`、仅写 `handoff/**` 的 `worker`；使用 `async: true, notify: false` 启动后立即结束当前回复，不在同一轮循环调用 `action: "wait"`）；② 原生 `cindy_orca`（`start_team` / `create_worker` / `send_to_worker`）；③ 跨伙伴 `get_chat_history` 或 `send_to_session(target_session_id=<existing_buddy_session_id>)`。**当前禁用 `freehand` (`acp`)**，仅用内置引擎（`pi` / `codex` / `claude-code`）。

### Preflight Locks

- Before M2 writes, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-write-path --path <target> --json`; only `handoff/**`, `/tmp/**`, `.copilot/session-state/**`, and Cindy Buddy self-workspaces (`/CindyGlobal/owners/.*/bots/.*/workspace/`) are allowed (`R2`). M2 never dispatches code-editing `writer`/`reviewer` roles directly—only M1 (`team_lead`).
- During Phase 0, audit direct-read bloat via `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-read-budget --events-jsonl <session/events.jsonl> --max-direct-reads 8 --json` (`check-context-read-budget`; `soft_advisory_exit_0`). When `direct_read_count > 8` (`exceeded: true`), delegate `>8` file explorations to fast read-only `Explorer` via active runtime adapter.
- Before cross-domain prompts, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-skill-scope --events-jsonl <session/events.jsonl> --max-skills 3 --json` (`check-session-skills`). `>3` loaded skills fail-closed (`R4_SESSION_SKILL_POLLUTION`) with a wave split plan; `references/*.md` drawer reads for an already-loaded skill are exempt.
- Use `python3 skills/m2-dispatcher/scripts/m2_preflight.py ledger-delta --handoff-dir <dir> --tail 20 --json` for bounded watermark-tracked deltas (`H4`).
- On Goal pivot, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py supersede-goal --old-handoff <dir> --new-goal <slug> --reason <reason> --apply --json` (`EVT=GOAL_SUPERSEDED` + `EVT=GOAL_DONE`, `H1`).
- Before Layer 2/3 UI code on a Layer 1 (`HTML Fast-Explore` `v01..v04`) redesign Goal, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-layer1-gate --handoff-dir <dir> --target-layer layer2 --json` (`check-taste-gate`): open the `v01..v04` HTML gallery and pause at `EVT=NEED_OWNER_DECISION` until `selected_layer1_variant` (or `selectedVariantID` in `preview-selection.json`/`spec.md`/`ledger.md`) is recorded (`LAYER1_OWNER_TASTE_GATE_REQUIRED`).
- Before UI Goal closeout, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-ui-closeout --handoff-dir <dir> --json` (`check-ui-dispatch`) to enforce M1 `herdr-dispatch.sh`, R10 rendered PNG, whitespace check, and `magpie/group/designer` Visual Traceback (`EV-M2-015`).
- For bounded facts, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py facts --worktrees --json` (`--diff-stat`, or `--json-file <path> --key-path <dot.or/slash.path>` / `--query-key`; `soft_advisory_exit_0`; `--worktree`/`--cwd` and `--summary`/`--compact`/`--full` aliases).

Shared references: [`runtime-profiles.yaml`](../team-lead/references/runtime-profiles.yaml) (Script-Only Data Drawer), [`bots-and-agents.md`](../team-lead/references/bots-and-agents.md), [`ledger.md`](../team-lead/references/ledger.md), and [`m2-domain-map.json`](references/m2-domain-map.json) (Script-Only Data Drawer). Shared scripts: [`goal-queue.py`](../team-lead/scripts/goal-queue.py), [`herdr-dispatch.sh`](../team-lead/scripts/herdr-dispatch.sh), `goal-supervisor.py`, `state_store.py`, and `jev_client.py`.

## Flows

- `/m2 <跨M2指令>` and `/personal-m2-assistant` use the cross-M2 plan/apply gate; `/status`, `/ingest <text_or_image>`, `/learn <topic_or_url>`, `/dash`, and `/retro` remain explicit shortcuts (`cli.py digest --date today --aidash`, `retro_story_engine.py agent-efficiency --auto-propose`).
- `/ingest` runs `vault-ingest` with `--measure-palette`; `/status` runs `goal-supervisor.py status --check`.
- Product design follows `design-studio` Entry A then `my-designer` Entry B; no auto-publish or direct multi-M2 broadcast.
- **Goal 边界判定（微调 vs. 独立新 Feature）**：Hot-Append reuses a live `<goal>-goal-tl-r1`; a distinct feature creates `handoff/<goal-2>/spec.md` (`good-des` vs `gd-e1`); 严禁把两个不同 Feature 塞进同一个 `spec.md`. 跨端 iCloud AI 接单引擎属于独立 Goal，Never spawn a second TL.

## Watchdog and blocked protocol

Copilot launches via `herdr-dispatch.sh` / `runtime-profiles.yaml` pass `--allow-all` by default while preserving `--deny-tool 'shell(rm -rf /:*)'` and `--deny-tool 'shell(herdr server stop:*)'`. Copilot starts `goal-supervisor.py watch --handoff-dir ~/Development/handoff/<goal> --interval 15 --max-wait 2400 --json` with `detach: true`, `watch-<goal>`, and `session.idle`; shell hosts use 600s. `Mid-Flight User Question Rule` checks the existing watch first. Scan for `ZOMBIE_LEASE`, `ORPHAN_TL_WAIT`, and `BLOCKED_AGENT` (`30–60s` slices; parent baseline includes `/Volumes/SSD`). Tier A `BLOCKED_AGENT` prompts (`would_accept == True` — `realpath`-contained trusted paths, allowlisted read/verify commands, or whitelisted read-only tools) auto-unblock via `herdr agent send-keys <agent> enter` (`auto_unblocked: True`, `unblock_action: "send-keys enter"`, `--no-auto-unblock`); `scan --mode observe` stays read-only and Tier B (`would_accept == False`) holds for Owner. 通知桥 ≠ 解卡；GOAL_DONE 关窗与 blocked alerts 两条独立.

```bash
if [ "$TL_STATUS" = "idle" ] || [ "$TL_STATUS" = "done" ]; then
  herdr agent send-keys "$GOAL-goal-tl-r1" enter
fi
```

## Closeout

Writer/Reviewer → TL → M2-Dispatcher → Owner is the only escalation chain; 每次只沟通一层. After `PR_MERGED`, clean the child with `git worktree remove`; after `GOAL_DONE`, close only the Goal pane/workspace. `未合并／暂停（HOLD）` worktrees stay preserved and never block pane close. `pr_monitor` and `ci-monitor.py` provide Layer 0 status; do not treat idle as completion.

For Cindy follow-up (`cindy_scheduler`), run `python3 ~/.agents/skills/m2-dispatcher/scripts/m2_receipt_watch.py --goal <slug> --repo <repo_dir> --json` to set `schedule_set_pre_run_hook` (`exit 0` when `handoff/<goal>/receipt.md` is non-empty, `exit 2` otherwise) on one `*/2 * * * *` (`recurring: true, bindToCurrentSession: true`) schedule (reuse via `schedule_update`); on wake-up after `receipt.md` lands (or any `recurring: false` `expired` run), execute `schedule_delete` first, close any temporary Herdr workspace in `receipt.md`, then read `receipt.md` and report.

M2’s local harness: [`skill-slash-expander.ts`](scripts/skill-slash-expander.ts) and [`install-pi-harness.sh`](scripts/install-pi-harness.sh) (auto-attaches `m2-dispatcher` only in explicit Buddy-dispatched M2 sessions or personal project directories). External skills in `~/.agents/skills/` (such as upstream `/grill-me` and `/grilling`) are discovered and expanded directly, without assuming a local `user-skills` copy.
