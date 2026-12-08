---
name: workflow-hub
description: "总工作流开放能力图谱与能力雷达盘点 (open workflow capability graph, capability_radar inventory, 6DQ ladder & How-To node routing)：把 Linear Idea、Phase 0 共创、Goal/Task 开发、PR 交付、产品发布、双路复盘与叙事产出连接成可验收闭环。Not for single-app UI implementation or portfolio screening."
---
# Workflow Hub

`workflow-hub` 是总工作流中枢，不替代任何能力节点的专项合同。它负责选择入口、传递冻结的接口与证据，并把节点结果送给下一个需要它的节点；专项规则仍以各 skill 为唯一事实源。

## 如何按需让 CLI / Agent 加载总 Workflow（On-Demand Invocation）

`workflow-hub` 只在修改或审查总 Workflow 时按需加载；正常编码期间不会产生 idle context overhead。Copilot CLI / Claude Code 使用 `/workflow-hub` 或 `skill("workflow-hub")`；Codex CLI 使用 `$workflow-hub`。各 CLI 的 skill 目录保持同步：`~/.agents/skills`、`~/.copilot/skills`、`~/.codex/skills`、`~/.claude/skills`。

## 开放式能力节点与按需直连图谱（Open Capability Graph）

### L4–L1 四层控制论金字塔（4-Layer Cybernetic Pyramid — Harness Engineering）

纵向控制论分层（`howto_flow.py --pyramid`）定义人类与三类 Agent 的控制关系，横向则按需直连推进业务闭环：

| 金字塔层 | 控制论定位 | 职责边界与核心节点 / 技能 |
|---|---|---|
| **L4 人类掌舵层**（Human Helmsman） | Human → System | 独掌 4 项不可替代决策：① Product Direction & Kill-Switch · ② Taste（原生 120Hz 审美）· ③ Oracle & Boundaries（保护裁判与 Owned Paths）· ④ Evidence Acceptance（看截图/指标/R10 回执，不逐行读 Diff）；经 `I5` 拍板与 `G1` 门禁下达契约 |
| **L3 熵减与自演进层**（Meta-Evolution） | Agent Helping Agent Improve | `P2 aidata` → `P3 retro-loop` / `agent-retro`（6 层首错归因）/ `skill-retro` → `P7 skill-contract`（3 把物理锁下沉 CLI 门禁）/ `P8 repo-kit`，将一次拍板的 Taste 与踩坑沉淀为永久确定性护栏 |
| **L2 协同编排层**（Orchestration） | Agent Guiding Agent | `I7 personal-m2-assistant`（M3 分流）→ `m2-dispatcher`（M2 冻结 `spec.md`、盯 PR DAG）→ `team-lead`（M1 波次调度、独立 Worktree + `code-review` 跨厂商独立裁判 + V3 两轮熔断；`E6`/`E10`/`E11`） |
| **L1 专项执行层**（Execution） | Agent Doing the Work | 30+ 标准业务节点专项执行：研发交付 `E1–E5, E7–E9, E12, Q1–Q3`、信息看板 `I1–I6, G1–G2`、个人知识与云/家居底座 `P1, P4–P6, P9, O1–O6` |

图谱不规定固定数量或串行顺序；当前挂载的横向能力域包括：

- **Idea & Goal State** — `linear-board`：TIA `Triage`/`Backlog`、`1 Goal = 1 Issue`、Task checklist 与 `Promote Idea -> Goal`。
- **Co-Design** — `deep-research`、`codebase-design`（含领域建模 `domain-modeling` / `CONTEXT.md` / ADR）、`my-designer`、`design-studio`：收敛事实、领域、架构与视觉决策，冻结 `spec.md`/`design.md`。
- **Autonomous Build, Review & Merge** — `m2-dispatcher`、`team-lead`、`code-review` 与 `ci-monitor.py`（`pr_monitor`）：完成 R1–R11、V1–V5、审查、Job-level Fail-Fast 与合法合并。
- **Product Delivery & Release** — 产品／共享底座交付及真实发布读回。
- **Learning & Narrative** — `retro-loop` 与 `story-craft`：把项目／工程证据和脱敏叙事回流为下一轮 Idea 或 Goal。

节点可以按证据和状态任意直连，例如 `linear-board -> codebase-design -> team-lead`（兼容旧链路表述 `linear-board -> domain-modeling -> team-lead`）、`team-lead -> code-review`，或 `team-lead -> retro-loop -> linear-board`；不要求经过未相关的节点。所有直连共享四类标准合同：冻结决策使用 `spec.md`/`design.md`，执行状态使用 `ledger.md`，交接证据使用 `receipts/*-rN.md`，Goal／Task 绑定使用 Linear `TIA-xx`。

### 可组合 How-To 节点契约与新增路由

每个节点用五元组登记：`Inbound → Internal → Calls → PointsTo → Trigger/Notify`。`Internal` 只写本节点独有逻辑；`Calls` 是调用子节点并取回结果；`PointsTo` 是完成后的条件交接；`Trigger/Notify` 统一区分 Manual、Hook、Pulse 与 P0/P1/P2。

- 复合调用示例：`E2 Bug List --[1:N]--> E4a Triage`（先筛 `BY DESIGN`/`REMOTE CONFIG`，必要时交 I5 P0 拍板）→ `E3 Single Bug`；`E1 Feature` 按需调用 `E5/E6/E7/E4/E3/E10/E12`。
- `P1 AIDash` 汇聚 P2/P3、阻塞拍板、PR 状态、Teams/Email 摘要；`Star/Done/Promote/拍板` 可回流 G1/P7/P8/P6 或解封等待节点。
- 新 How-To 若 Internal 薄、仅串现有节点，登记为本图谱的 Composite Recipe；若含厚领域知识、外部 CLI/API 或可复用确定性门禁，按四层归位并用 `skill-contract` 建独立 Skill。详细目录、断链清册与验收门见 [`how-to-nodes.md`](references/how-to-nodes.md)。

## 自治脉搏：Cron / launchd 定时调度（Precheck-First, Wake-on-Actionable）

### 核心原则（零 Token 确定性预检 → 按需唤醒）

1. **Step 1 — 定时触发与时间窗守卫（Cron / `launchd`）**：通过 `~/Library/LaunchAgents/*.plist`（如 `StartInterval=300`，门控工作日 `09:00–22:00 Asia/Shanghai`）启动定时预检脚本。
2. **Step 2 — 确定性预检（Deterministic Precheck，0 Token）**：先运行纯 Python / Shell 预检（如 `precheck.py` 或 `goal-supervisor.py scan`）。若 `pending == 0`（无待审新 SHA、CI 失败/冲突或阻塞 Agent），直接 `exit 0`，**不唤醒任何 LLM / Bot**。
3. **Step 3 — 精准唤醒与环路派发（Targeted Wake）**：仅当 `pending > 0` 时，通过 `wake-pr-sentry-webhook.sh` 或 `herdr agent prompt` 唤醒对应常驻 Bot / Sticky TL，进入对应工作流节点。

### 定时回路与能力图谱映射

| 定时回路 | 驱动节点 | 触发与动作 |
|---|---|---|
| PR 自动审查与盯梢 | 环 5 | `local.pr-auto-review` 与 `local.my-pr-supervisor-precheck` 扫描 GHE / GitHub / ADO PR；未审 head SHA、CI 失败、评论或冲突时唤醒审查或 Sticky TL。`linear-board/scripts/root_tracker.py refresh` consumes the same scan, reconciles stale owner decisions, and links evidence-matched companion PRs. |
| 多 Goal 租约与阻塞巡检 | 环 3 & 环 4 | `goal-supervisor.py scan --write-alerts` 扫描活动 `ledger.md` 与 Herdr 窗格；发现 `BLOCKED_AGENT` / `ZOMBIE_LEASE` / `ORPHAN_TL_WAIT` 时写告警并唤醒协调者。 |
| 遥测/反馈巡检与任务回流 | 环 7 → 环 1 | 定时拉取性能、Crash、DSAT 与周期维护信号；退化时通过 `linear-board`（`linear-sync.py`）写入 `TIA` 看板，触发下一轮 Goal。 |

## 4-layer product/output matrix

| 层 | 关注对象 | 代表输入 | 代表输出与读回 |
|---|---|---|---|
| 1. Products & Apps | `VitalStride`、`VoxPocket`、`WebIQSearch`、Sapphire | 用户旅程、设计契约、真实数据 | 功能、E2E、PLT/FPS、Crash-Free、DSAT |
| 2. Shared Foundations | `shared-design-system`、`shared-telemetry`、`shared-ci` | Token、遥测、质量契约 | 组件、契约、遥测链、6DQ、版本摘要 |
| 3. Engineering Workflows | `m2-dispatcher`、`team-lead`、PR、发布 | brief、R10、Git、CI | 准确 head、Task 状态、门禁与发布读回 |
| 4. Knowledge & Narrative | 复盘、Story Series、Tech Blog、Deck | 证据、量化 Delta、脱敏映射 | 可迁移机制、公开作品、反馈回流 |

## Progressive 6DQ Discovery Ladder

6DQ 按开发阶段由浅入深渐进启用检查（**Progressive Discovery Ladder**），不在启动阶段一次性施加全部门禁（**Not an upfront all-at-once constraint**）。

1. **Stage 1 — D1（动工轻检：环境与 Worktree 隔离）**：只做秒级分支、路径、依赖和隔离确认，让 Agent 放心探索编码。
2. **Stage 2 — L1（内环快反：单测与静态检查）**：完成最小代码切片后立刻跑局部单测、语法和静态检查，第一时间暴露函数级逻辑错误。
3. **Stage 3 — L2（边界探查：本地真实集成）**：L1 通过后逐步替换 mock，对接真实序列化、本地存储和接口边界，发现单测掩盖的契约偏差。
4. **Stage 4 — G2（交接扫描：安全与契约对齐）**：提 PR 前运行秘密扫描、权限审计与契约检查，包含 `design_contract.py`、`sync_contract.py --check`。
5. **Stage 5 — L3（端到端终验：关键旅程与运行态 QA）**：验证关键用户旅程 E2E、运行态 QA 与真实边界交互。
6. **Stage 6 — R1 / Release Readback（发布读回）**：发布阶段运行 `release_sync.py readback`，核对 `/api/live`、`SHA256SUMS`、TestFlight / Production Readback。

## Handoff rules

- Ring 之间只传文件指针、精确接口、准确 head、验证命令和 R10 receipt。
- 6DQ 阶梯按风险和交付阶段递进；早期失败先在最近的环内修复，不把所有后置检查伪装成开发前置硬门槛。
- 每次复盘和发布读回都必须能回指一个 Goal/Task 或新的 TIA Idea。

Canonical companions:
- [`seven-rings-and-progressive-6dq.md`](references/seven-rings-and-progressive-6dq.md)
- [`his-fm-nocoo-study-and-roadmap.md`](references/his-fm-nocoo-study-and-roadmap.md)（顶层 `workflow-hub` 架构演进总纲、his.fm & `nocoo`/Multica 全量资料对标与 Sub-Workflow 0–5 汇总）
- [sub-workflow-specs.json](references/sub-workflow-specs.json)
- [skills-drift-check.py](scripts/skills-drift-check.py)
- [owner_decision_gate.py](scripts/owner_decision_gate.py)（`TK-12` 95% `auto_safe_default` 默认自决 + 5% `cindy_single_exit` 四红线阻塞出口，`~/.local/state/workflow-hub/owner-decision-ledger.jsonl` 幂等去重与 `goal-queue.py` 解封）
- [capability_radar.py](scripts/capability_radar.py)（本地零 Token 四层盘点；`--profile auto|personal|work`：auto 优先本地工作技能，再按硬件／主机名识别，默认 personal；Mac mini 个人视图 31 节点／22 话题，MBP 工作视图 35 节点／24 话题；`--json` ≤15KB，`--full` 完整输出，`--write-state` 原子快照）
- 双机彻底分家：personal 的工作技能层为 `excluded_by_profile` / `count=null`，不扫描 job skills；work 只读本机目录，缺失为 `unavailable` / `count=null`；不探查跨机清单。节点、断链与话题按 profile 剔除；带显式 Goal 与叶子角色的会话单独计为 `delegated_leaf_execution`，不计入无技能会话统计；博客站点上的产品 UI demo 按 Goal／分支归因。
- 遥测只读优先使用 `~/.local/share/aidata/warehouse/aidata.duckdb`（需要宿主的 `duckdb` Python 包），文件缺失时兼容本机旧 SQLite `~/Development/AIDash/aidata/L3_merge/warehouse.db`；`--aidata-db` 可显式指定，未支持技能归因的采集源仍独立隔离。
- [otter-workspace.template.json](references/otter-workspace.template.json)
## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| primary task | `references/his-fm-nocoo-study-and-roadmap.md` | `python3 skills/workflow-hub/scripts/skills-drift-check.py --help` |
| capability inventory / node readiness / bare-chat gaps | `references/how-to-nodes.md` | `python3 skills/workflow-hub/scripts/capability_radar.py --profile auto --json --summary` |
| verification | [`eval-cases.json`](references/eval-cases.json)（Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view） | `skill_contract.py eval --skill workflow-hub --strict` |
