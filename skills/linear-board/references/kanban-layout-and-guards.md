# Kanban Layout & Guardrails Contract

> Companion executable gate: `python3 skills/linear-board/scripts/kanban_guard.py --help`

## 1. Dual-Layer Boundary & Four Top-Level Views

- **Dual-Layer Boundary & Personal/Work Split**:
  - **Personal Kanban (Linear)**: dedicated strictly to personal products, personal workflows, and home projects; corporate Work tracking lives in a separate enterprise-private tracker and MUST NOT be mixed into Personal Linear or cross-linked across boundaries.
  - **Full Ledger Layer (Local DB / Handoff)**: stores unbounded run artifacts, screenshots, logs, and archived items.
  - **Kanban Layer**: shows only overall architecture, phase progress, checklists, `Needs Me` decisions, and clickable pointers.
- **Four Top-Level Custom Views** (`kanban_guard.py setup-views --config-json <cfg.json>`):
  1. `⚡ Needs Me`: cross-project `State = In Review` and `Assignee = @current_user`, ordered strictly by `Priority` (`P1..P4`).
  2. `⚙️ 工作流`: workflow / system-evolution projects (Workflow template required).
  3. `📦 项目 / Feature`: product/feature delivery projects (lightweight Feature template).
  4. `🗂️ 其他`: unattached issues, personal misc, and routine items (`project = null`).

## 2. Five-Column State Flow & Write Authority

`Idea (Backlog)` → `Todo` → `In Progress` → **`Needs Me (In Review)`** → `Done`

- **External blockers**: stay in `In Progress` with `Blocked` label (no 6th column).
- **Assignee rule**: `Assignee = @current_user` ONLY in `In Review` (`Needs Me`), active daily brief/learn, or human-only external actions; all AI-running `In Progress`/`Todo`/`Backlog` and `Done`/`Canceled` cards keep `Assignee = null`.
- **Multi-agent write authority**:
  - `Idea (Backlog)`: open for sub-sessions/cron probes with mandatory idempotent anchor (`<!-- topic-node:... -->` or `<!-- card-key:... -->`).
  - `Todo → Done`: lead M2 session or Owner only; background scripts append comments only.
  - **`In Review` Downgrade Lock**: background sync MUST NOT move an assigned `In Review` card back to `In Progress`/`Todo`/`Backlog` without explicit `--owner-approved`.
- **30-day Idea Cold Archival**: `kanban_guard.py check-stale-ideas --input-json <issues.json> --days 30` surfaces unpromoted Ideas older than 30 days for archival to the local ledger.

## 3. Workflow Project Template & Milestone Styling

Workflow projects use **one root Project** (no empty `[Root]` shell parent):
- **Overview (Slow-Changing)**:
  1. Plain-language **Goal** (no internal script/flag names).
  2. Plain-language **Mermaid Flowchart** with human judgment gates visually emphasized via hexagonal nodes `{{👤 ...}}` + `classDef human fill:#FFF7ED,stroke:#D97706,stroke-width:2.5px,color:#7C2D12,font-weight:bold` (readable in light & dark mode; no internal jargon like `*.py`, `Lane A`, `J1–J8`).
  3. **Stage Roadmap & Acceptance Table** mapping `Phase 1 / 2 / 3` goals, criteria, and live links.
  4. **Direction Labels** (multi-select, e.g. `qa:测试`, `qa:修复`, `qa:人机提质`, `loop:反哺测试`) + clickable external entry links.
- **Milestones (`Phase 1 / Phase 2 / Phase 3`)**: styled Markdown with **bold** headers (`**目标**`, `**过关清单**`, `**当前卡点**`) and native `- [x]` / `- [ ]` checklists with clickable links. Do NOT create redundant separate Phase Documents; inspect card details via `Group by: Milestone`.
- **Project Update (Fast-Changing)**: 1-sentence truthful status + KPI snapshot (`At Risk` whenever high-priority Owner gates are open).

## 4. Card Body & Clickable Link Guardrails

Active cards use pure-Chinese 3-layer Markdown (`### 目标 / 已完成 / 当前状态 / 下一步` --- `### 方案与经验` --- `### 进展记录与指针`):
- **No `<details>` / `<summary>` HTML** (Linear does not render collapsible HTML).
- **No raw `cindy://session/...` strings**: rewrite to clickable local redirect links `http://127.0.0.1:18789/cindy/<session-id>?device=<device-id>` plus native Project Resources / Issue Links attachments.
- **No bare tracker IDs**: every referenced work item, PR, or branch must be a clickable `[label](https://...)` link.
- **Cross-system link isolation**: Linear may link external trackers, Git PRs, and Cindy bridge URLs, but MUST NEVER link FlightBook (`gim-home/flights`).

```bash
python3 skills/linear-board/scripts/kanban_guard.py check-card --file card.md --current-state "In Review" --target-state "In Progress" --current-assignee "@current_user"
python3 skills/linear-board/scripts/kanban_guard.py check-project --overview-file overview.md --milestones-json milestones.json --template workflow
python3 skills/linear-board/scripts/kanban_guard.py check-stale-ideas --input-json issues.json --days 30
```
