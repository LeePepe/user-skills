---
name: linear-board
description: "管理 Linear TIA Idea Inbox 与 Global Goal Status Board；把 Idea 提升为 Linear Goal 并同步 ledger.md，运行每日 06:00 Daily Brief（生成今日 Daily Brief 昨日汇总与今日 Todo 四桶、Jev 顺推）、评论 @bot 派发双向桥接和 Project Root Tracker。Not for AIDash SQL or Xcode signing."
---
# Linear Board

`linear-board` 管理 workflow-hub 的 Idea、Goal 状态与个人执行回执。Linear MCP 已禁用；看板读写统一经 canonical [`../team-lead/scripts/linear-sync.py`](../team-lead/scripts/linear-sync.py)，凭据只来自 `~/.config/linear/credentials.json`。RSI v2 的证据与控制边界分别由 `rsi_warehouse`、`rsi_control` 与 `rsi_evolution` 提供。

## 核心边界

- Idea 只记录问题、背景、证据指针与下一步；成熟后才提升为 Goal。
- 遵守 `1 Goal = 1 Issue`（TIA 为团队前缀），description 维护 Task checklist、R8 状态与阻塞证据。
- **个人方向三层层级契约（L1–L3）**：
  - **L1 Project**：`Personal Products & Home`、`Personal Core & Gateways`、`user-skills`（`Work Business` 工作 `[Root]` `TIA-365..TIA-374` 保持原样）。
  - **L2 Project Milestone**：与 `m2-domain-map.json` 模块 1:1 对齐（含 `Personal Core & Gateways` 下的 `Pew CLI Telemetry` 与 `Shared Design System`）。
  - **L3 Stage `[Epic]` vs. 顶层单据（`parentId = null`）**：跨多 Goal 阶段性战役在对应 `Project + Milestone` 下建 `[Epic]` 父单并将子 Goal 挂载其下（`parentId = <Epic ID>`）；不创建 1:1 `[Root]` 或 `[Routine]` 空壳父单；独立单次 Goal 与日常例行单据（`[Daily Brief]`、`[Daily Learn]`、`[M2-Sync]`）一律以 `parentId = null` 直接挂在对应 `Project + Project Milestone` 顶层。
- **Assignee 指派规则：仅在需要 Owner 决策或外部操作时将 `Assignee` 设为 Owner**：
  - ✅ **仅 3 类允许设 `Assignee = Owner`（`@ltp19941128`）**：① 待 Owner 拍板/选型（`In Review` / `NEED_OWNER_DECISION` / `NEED_GO`，拍板转 `In Progress` 立即清空）；② 当天最新一期 `[Daily Brief]` 与 `[Daily Learn]`（新一期生成时自动将前一期标 `Done` 并清空 `Assignee`）；③ 需 Owner 真人外部回复/操作的任务。
  - ❌ **一律 `Assignee = null`**：① 所有 `[Epic]`、`[Root]`、`[M2-Sync]` 容器/中枢单；② AI 后台执行的 `In Progress` / `Todo` Goal；③ 所有 `Done` / `Canceled` 单据。
- **看板四视图、工作流模板与写回护栏**（详见 [kanban-layout-and-guards.md](references/kanban-layout-and-guards.md)）：
  - 四顶层视图：`⚡ Needs Me`（跨全领域 `In Review` + `Assignee = Owner`，仅按 `Priority` 排序）、`⚙️ 工作流`、`📦 项目 / Feature`、`🗂️ 其他`；工作流类项目在 Overview 放人话 Mermaid 闭环图（暖色六边形 `{{👤 ...}}` + `classDef human` 突出人工判断关口）与阶段总表，Milestone 用加粗 + `- [ ]` 过关清单（不另建 Phase Document），Project Update 保持 1 句话真实健康度。
  - **Personal / Work 物理隔离**：Linear 聚焦纯个人领域（`Personal Products & Home` / `user-skills` / `Personal Core & Gateways`）；企业侧 Work 任务与隐私待办存放在独立的企业私有看板中，不再混入个人 Linear，亦禁止反向泄露。
  - 写卡片红线：活跃卡用纯中文三层结构，**禁 `<details>` HTML、禁裸 `cindy://` 串（改用本机 `127.0.0.1:18789/cindy/...` 可点链接 + 原生 Resources/Links 栏）、禁链接 `gim-home/flights`**；`Idea` 开放投递须带 `<!-- topic-node:... -->` 且超 30 天冷沉淀回底账；`In Review` 已指派卡片严禁后台自动降级回 `In Progress`/`Todo`（须 `--owner-approved`）。
- Work Business/Bing/Workplace 与完整祖先链按路由规则处理；不要把 API key 写入仓库。
- OAuth native Delegate/mention 需要管理员明确授予 `app:assignable` 与 `app:mentionable`；文本 `@bot` 不等于 native live handoff。
- Daily Learn、Daily Brief、跨设备 M2 同步中枢 `TIA-463`（`[M2-Sync]` / `<!-- GTT-M2-SYNC-HUB:v1 -->`），以及已有 Bot 参与的个人 TIA issue：Owner 评论可直接触发，`@bot` 可省略；普通 issue 仍需显式 `@bot`/Bot thread。
- Daily Brief 只在验证来源后发布；dry-run 不刷新、不写入、不派发。Teams timeline 必须经过显式 confirmation gate。

## When-to-Read & CLI 路由

| 需要 | 先读 | 入口 |
|---|---|---|
| Idea Inbox / Goal / ledger | `scripts/linear-sync.py` 与团队台账 | `idea`、`ensure-goal`、`sync-ledger` |
| 每日简报、四桶/四层、Jev | [daily-brief-and-bot.md](references/daily-brief-and-bot.md) | `daily-brief.py --date today --dry-run` |
| Multica + Linear 极简双区简报 | [daily-brief-and-bot.md](references/daily-brief-and-bot.md) | `daily-brief.py --date today --target both --json` |
| Backlog 指纹去重与每日 Top 3 顺推 (Loop 3B) | `scripts/backlog_groomer.py` | `backlog_groomer.py groom\|top3\|loop-check --date today` |
| 邮件深链提取与预落盘 Actionable Issue | [daily-brief-and-bot.md](references/daily-brief-and-bot.md) | `email-action-pipeline.py ingest-workiq --input-json PATH --propose-linear` |
| Markdown 合同验证 | `daily-brief.py` | `daily-brief.py --verify-markdown PATH\| -` |
| `@bot` 选择、重试、Owner 回收 | [daily-brief-and-bot.md](references/daily-brief-and-bot.md) | `linear-bot-bridge.py --once --json` |
| 零 Token 回归抽屉 | [eval-cases.json](references/eval-cases.json) | `skill_contract.py eval --skill linear-board --strict` |
| Project Root Tracker | `scripts/root_tracker.py` | `root_tracker.py refresh` |
| 看板结构、卡片/项目护栏、30 天 Idea 巡检与 4 视图 | [kanban-layout-and-guards.md](references/kanban-layout-and-guards.md) | `kanban_guard.py check-card\|check-project\|check-stale-ideas\|setup-views` |
| Teams China release timeline | `state/teams-china-release-timeline.json` | `sync-teams-timeline --preview` |

## Promote Idea -> Goal

未指定 project 时按 ledger、Goal 与仓库关键词路由到 `Agent Workflow`、`Bing` 或 `Personal project`；成熟 Idea 才提升为 Goal。

```bash
python3 scripts/linear-sync.py idea --title "..." --description "..." --project "Agent Workflow"
python3 scripts/linear-sync.py ensure-goal --handoff-dir <dir> --issue TIA-123
python3 scripts/linear-sync.py sync-ledger --handoff-dir <dir>
```

未指定 project 时按 ledger、Goal 与仓库关键词路由；workflow/skills/编排归入 `Agent Workflow`，产品归入对应个人项目。Goal 发布前核对 parent、team、状态和 Owner。

## Daily Brief

`daily-brief.py` 在 CST 06:00 生成 Plan A（或 `--dual-zone` 极简双区 `issue-brief` 视图，`<=15` 行人看区 + `<details>` 折叠上下文 + `<!-- multica-cursor:daily-brief-YYYY-MM-DD -->` 水位线）。只读消费 `~/.local/state/skill-retro/candidate-instincts.jsonl`（可用 `--instincts-pool <path>` 或 `SKILL_RETRO_INSTINCT_POOL_PATH` 覆盖）中未过期的 `ready_for_review` 项，按 `(recurrence_count, confidence)` 降序最多展示 **`<= 3` 张三行审批卡**（规则/来源证据/建议落点 + `skill_retro.py instincts approve|reject <id>`）；0 条候选时严守 **Zero-Filler Silence**（零标题、零占位）。支持 `--propose-linear`、`--publish-multica`、`--publish-buddy` 或 `--target linear|multica|buddy|both|all`；Buddy 发布仅写入本地 Cindy Native Schedule 快照（`route=cindy_native_schedule`），不会创建或联系 Herdr Space。`--force-buddy` 可重发同日简报；`--dry-run` 不写文件、不调用 Herdr。

L2 CLI 兼容锁：`daily-brief.py`、`backlog_groomer.py`、`email-action-pipeline.py`、`linear-bot-bridge.py`、`root_tracker.py` 统一接受 `--summary`（离线快照，默认 `<=15_500B`）、`--max-bytes`、`--full`、`--limit/--head` 与路径兼容别名 `--dir`/`--handoff-dir`/`--handoff-root`（相关脚本按 handoff root 或 plans dir 解析，其余脚本容错接受不再 `exit=2`）。

```bash
python3 skills/linear-board/scripts/daily-brief.py --date today --dry-run
python3 skills/linear-board/scripts/daily-brief.py --date today --publish-buddy --dry-run --json
python3 skills/linear-board/scripts/daily-brief.py --date today --target all --json
```

## Safety

不要绕过 admin consent、parent membership、Todo 状态、timeline confirmation 或 dedup marker。异常应保留 sanitized warning 与 receipt；不要用终端输出冒充 Linear 证据。详细 bridge 的 ack → dispatch → wait → result-comment → owner-reassign 合同，以及 canonical credential implementation link，统一看 [daily-brief-and-bot.md](references/daily-brief-and-bot.md)。
## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| primary task | `references/daily-brief-and-bot.md` | `python3 skills/linear-board/scripts/backlog_groomer.py --help` |
| verification | `references/daily-brief-and-bot.md` | `skill_contract.py eval --skill linear-board --strict` |
