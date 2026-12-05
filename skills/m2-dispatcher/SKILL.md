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

M2 owns Owner Gate, simple `spec.md`/`design.md`, hot append, monitoring, blocked alerts, and `blocked-<agent>-<ts>.md` alerts; Goal recovery is fail-closed. **M2 strictly edits only documentation (`handoff/**`); it rejects all code/test/config edits and never spawns leaf Writers/Reviewers directly.** M2 may only start or wake a single-layer M1 (`team-lead`) in `worktrees/` (no 4-layer `M3 -> headless fake M2 -> M1 TL -> Writer` double-wrapping); how tasks are split, conflict-resolved, or executed in background is owned exclusively by M1. Every route is fail-closed and every event is recorded in `ledger.md`.

- **Host-Agnostic Role Layer (`Explicit-M3-Only` / `Default = M2`) vs. Runtime Dispatch Adapter (`Role != Host Tool`)**:
  - **Default Role is ALWAYS `M2` (`Explicit-M3-Only` Rule)**: **只有 Owner 明确指定为 `M3` 的会话/入口才作为 `M3` 运行；其余所有领域会话、交互窗口或协调者一律默认走 `Domain M2`！** 严禁任何同级领域会话（如 `全局视图` 属于 `Domain M2`，绝不是 `M3`）自封 `M3` 或套娃派生无头假 `M2`（杜绝 `M3 -> headless fake M2 -> M1 TL -> Writer` 四层双包）。
  - **Role Contract (Host-Agnostic)**: 显式 `M3` 负责跨域分诊并交接给常驻 **`Domain M2`**（领域深度讨论与 `spec.md`/`design.md` 定标协调者，宿主无关，严禁等同于单一工具）。Phase 0 / 深度讨论若需探查 `>5–8` 文件或陌生上游代码，**`Domain M2` 必须委托只读 `Explorer` 角色**（回 `<=20` 行带引用结论）防上下文膨胀与 Compaction；定标后所有修改实现（`Writer` + 验证/PR）直交**单层 `M1`**，M2 严禁直改代码。
  - **Local-First Schema Rule for Read-Only / MVP Consumers**: 消费本地数据的只读/MVP 优先直读本机 L5 JSON 快照与内置指南，禁先爬上游 GitHub 源码树或 L4 SQL 生成器。
  - **Runtime Dispatch Binding / Adapter (Tool-Specific Binding)**: 派发按当前宿主适配器动态绑定，角色定义严禁写死单一宿主（`Domain M2` -> Cindy 会话、Herdr/CLI 窗格或 ADE；`Read-Only Explorer` -> 当前宿主原生快速只读子代理，如 Pi/Cindy `scout`、Copilot CLI / Claude Code / Codex `explore` / `Task` 或 `herdr-dispatch.sh --role explorer`，配 `gpt-5.4-mini` / `mai-code-2-flash` 等快速模型；`Single-Layer M1` -> 独立 `worktrees/` 下 `herdr-dispatch.sh --role team_lead`）。
- **Cindy 传输适配器与 M1-in-Herdr 硬性红线（`auto_cindy_when_from_cindy`）**：当从 Cindy M3 经 `personal-m2-assistant` 发起派发时（`auto_cindy_when_from_cindy` / `--transport cindy`），**仅 M3 -> M2 开启或复用本机 Cindy 会话承载 Domain M2** 对齐 `spec.md` / `design.md`。**🚨 硬性红线：M1 必须始终在 Herdr 中运行！一旦拍板进入代码实现，必须调用 `herdr-dispatch.sh`（如 `herdr-dispatch.sh --new-workspace --role team_lead --name <goal>-goal-tl-r1`）在独立 git worktree 启动或唤醒 Herdr M1 Team Lead 执行，严禁使用 `cindy_helper.send_to_session` 或任何方式把 M1（或 Writer/Reviewer）开在 Cindy 会话里！**

### Preflight Locks

- Before any M2 write, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-write-path --path <target> --json`; only `handoff/**`, `/tmp/**`, and `.copilot/session-state/**` are allowed (`R2`). M2 must never dispatch leaf `writer`/`reviewer` roles or run synchronous code modifications—only start/wake M1 (`team_lead`).
- During Phase 0 / deep discussion, audit direct-read bloat with `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-read-budget --events-jsonl <session/events.jsonl> --max-direct-reads 8 --json` (`check-context-read-budget` alias; `soft_advisory_exit_0`). When `direct_read_count > 8` (`exceeded: true`), delegate `>8` file explorations to fast read-only `Explorer` role via active runtime adapter.
- Before composing cross-domain prompts, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-skill-scope --events-jsonl <session/events.jsonl> --max-skills 3 --json` (`check-session-skills` alias). `>3` loaded skills fail-closed with `R4_SESSION_SKILL_POLLUTION` and a mandatory wave split plan; `references/*.md` drawer reads for an already-loaded skill do not increase the skill count.
- Use `python3 skills/m2-dispatcher/scripts/m2_preflight.py ledger-delta --handoff-dir <dir> --tail 20 --json` for bounded watermark-tracked ledger deltas instead of full-file reads (`H4`).
- On a Goal pivot, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py supersede-goal --old-handoff <dir> --new-goal <slug> --reason <reason> --apply --json`; it cancels old tasks and records `EVT=GOAL_SUPERSEDED` plus `EVT=GOAL_DONE` (`H1`).
- Before Layer 2/3 UI code execution on a Layer 1 (`HTML Fast-Explore` `v01..v04`) redesign Goal, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-layer1-gate --handoff-dir <dir> --target-layer layer2 --json` (`check-taste-gate`): M1/M2 MUST open the `v01..v04` HTML comparison gallery for the Owner and pause at `EVT=NEED_OWNER_DECISION` before touching or dispatching any Layer 2/3 product Swift/production code unless `selected_layer1_variant` (or `selectedVariantID` in `preview-selection.json` / `spec.md` / `ledger.md`) is explicitly recorded (`LAYER1_OWNER_TASTE_GATE_REQUIRED`).
- Before UI Goal closeout, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py check-ui-closeout --handoff-dir <dir> --json` (`check-ui-dispatch`) to enforce M1 `herdr-dispatch.sh` evidence plus R10 rendered PNG, whitespace check, and `magpie/group/designer` Visual Traceback (`EV-M2-015`).
- For bounded read-only facts, run `python3 skills/m2-dispatcher/scripts/m2_preflight.py facts --worktrees --json`; add `--diff-stat`, or inspect a JSON payload with `--json-file <path> --key-path <dot.or/slash.path>` (`--query-key` alias). This is a `soft_advisory_exit_0` collector; `--worktree`/`--cwd` and `--summary`/`--compact`/`--full` are compatibility aliases.

Shared references: [`runtime-profiles.yaml`](../team-lead/references/runtime-profiles.yaml) (Script-Only Data Drawer — query via L2 CLI, never full-file view), [`bots-and-agents.md`](../team-lead/references/bots-and-agents.md), [`ledger.md`](../team-lead/references/ledger.md), and [`m2-domain-map.json`](references/m2-domain-map.json) (Script-Only Data Drawer — query via L2 CLI, never full-file view). Shared scripts: [`goal-queue.py`](../team-lead/scripts/goal-queue.py), [`herdr-dispatch.sh`](../team-lead/scripts/herdr-dispatch.sh), plus `goal-supervisor.py`, `state_store.py`, and `jev_client.py`.

## Flows

- `/m2 <跨M2指令>` and `/personal-m2-assistant` use the canonical cross-M2 plan/apply gate; `/status`, `/ingest <text_or_image>`, `/learn <topic_or_url>`, `/dash`, and `/retro` remain explicit shortcuts. `cli.py digest --date today --aidash` and `retro_story_engine.py agent-efficiency --auto-propose` remain explicit commands.
- `/ingest` runs `vault-ingest` with `--measure-palette`; `/status` runs `goal-supervisor.py status --check`; `/learn`, `/dash`, and `/retro` remain explicit shortcuts.
- Product design follows `design-studio` Entry A then `my-designer` Entry B; no auto-publish or direct multi-M2 broadcast.
- **Goal 边界判定（微调 vs. 独立新 Feature）**：Hot-Append reuses a live `<goal>-goal-tl-r1`; a distinct feature creates a distinct Goal with `handoff/<goal-2>/spec.md`; examples include `good-des` and `gd-e1`; 严禁把两个不同 Feature 塞进同一个 `spec.md`. 跨端 iCloud AI 接单引擎属于独立 Goal，Never spawn a second TL.

## Watchdog and blocked protocol

Copilot M1/Worker/Reviewer launches via `herdr-dispatch.sh` and `runtime-profiles.yaml` pass `--allow-all` by default while preserving `--deny-tool 'shell(rm -rf /:*)'` and `--deny-tool 'shell(herdr server stop:*)'`. The Copilot host starts `goal-supervisor.py watch --handoff-dir ~/Development/handoff/<goal> --interval 15 --max-wait 2400 --json` with `detach: true`, `watch-<goal>`, and `session.idle`; a shell host uses the bounded 600-second watch. `Mid-Flight User Question Rule` checks the existing watch before answering. Scan for `ZOMBIE_LEASE`, `ORPHAN_TL_WAIT`, and `BLOCKED_AGENT`; sub-agent waits use `30–60s` slices and the parent baseline includes `/Volumes/SSD`. In `goal-supervisor.py watch`, Tier A `BLOCKED_AGENT` permission prompts (`would_accept == True` — fail-closed `realpath`-contained trusted paths, positively allowlisted read/verify commands, or whitelisted read-only tools) are automatically unblocked via `herdr agent send-keys <agent> enter` (`auto_unblocked: True`, `unblock_action: "send-keys enter"`, opt-out via `--no-auto-unblock`), while explicit `scan --mode observe` stays read-only and missing, noncanonical, destructive, or unrecognized Tier B prompts hold (`would_accept == False`) for Owner. 通知桥 ≠ 解卡（`notify-bridge` alerts remain evidence-only）；GOAL_DONE 关窗与 blocked alerts 两条独立.

```bash
if [ "$TL_STATUS" = "idle" ] || [ "$TL_STATUS" = "done" ]; then
  herdr agent send-keys "$GOAL-goal-tl-r1" enter
fi
```

## Closeout

Writer/Reviewer → TL → M2-Dispatcher → Owner is the only escalation chain; 每次只沟通一层. After `PR_MERGED`, clean the child with `git worktree remove`; after `GOAL_DONE`, close only the Goal pane/workspace. `未合并／暂停（HOLD）` worktrees stay preserved and never block pane close. `pr_monitor` and `ci-monitor.py` provide Layer 0 status; do not treat idle as completion.

M2’s local harness remains [`skill-slash-expander.ts`](scripts/skill-slash-expander.ts) and [`install-pi-harness.sh`](scripts/install-pi-harness.sh) (auto-attaches `m2-dispatcher` only in explicit Buddy-dispatched M2 sessions or personal project directories); canonical shared orchestration stays in the team-lead paths above. Explicit `/grilling` (also `/skill:grilling`) is a backward-compatible alias for the self-contained `/grill-me` interview; no automatic model invocation or second skill hop.
