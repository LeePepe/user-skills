# Bot 与 CLI agent 生命周期

角色权限见 [SKILL.md](../SKILL.md)；个人规则见 [operator-policy.json](../../team-lead/references/operator-policy.json)，模型参数见 [runtime-profiles.yaml](runtime-profiles.yaml)，台账见 [ledger.md](ledger.md)，M2↔TL 见 [m2-dispatcher](../../m2-dispatcher/SKILL.md)。

## 两层与 Linear 绑定

| 层 | 是什么 | 谁开 | 活多久 |
|---|---|---|---|
| bot 层 | 有独立聊天的常驻 bot，各自固定一台机器 | Owner | 长期 |
| CLI agent 层 | bot 或 TL 在 herdr 里启动的 CLI 会话（TL、Reviewer、写者、Explorer） | 协调者 bot / TL | 用完即关 |

`linear-sync.py` 同步 Linear `TIA` Idea／Goal，`ledger.md` 为权威源；见 [linear-board](../../linear-board/SKILL.md)。

## 双阶段与双入口衔接（Phase 0 共创设计 → Phase 1 自治执行）

Phase 0 冻结 `spec.md`，不建业务 Worktree/派代码 Writer（Cindy M2 可用 `cindy_subagent`/`cindy_orca`/`send_to_session(target_session_id=...)` 调查审稿，禁 `freehand` `acp` 及 create 建 M1）。定标明确 Goal + Plan 后，`M2-Dispatcher` 只写 `handoff/**`，**只启无头 Herdr M1**（`herdr-dispatch.sh --new-workspace --role team_lead --name <goal>-goal-tl-r1`）；修改／冲突归 M1。同步宿主跑 `goal-supervisor.py watch --interval 15 --max-wait 600 --json`。子会话导出 `HERDR_SPAWN_ORIGIN`、`HERDR_AGENT_ROLE`、`HERDR_PARENT_PANE`；prompt 含 herdr-origin:v1。

**Single-Steering per Goal rule:** M2 只开一个 `<goal>-goal-tl-r1`，已存在则复用／唤醒。当前 TL 为唯一主控，never spawns a second `Steering` 或独立 `Planner`；选用 `herdr-dispatch.sh` 或原生子任务时使用 `background` 模式，仅派叶子 `Writer`／`Reviewer`，`>8` 文件探查派只读 `Explorer`。
<a id="design-routing-machine-split"></a>
<a id="bot-与-cli-的设计路由-owner-2026-10-24"></a>

### Multi-Goal Lease Watchdog and Contract Telemetry

`goal-supervisor.py scan` 按 TTL 检测 `BLOCKED_AGENT`、`ZOMBIE_LEASE`、`ORPHAN_TL_WAIT`；`check-pins`／`telemetry --write` 查 drift／遥测。等待用 30–60s slices（`herdr agent wait <name> --timeout 60000`），以 ledger／agent／R10 对账。关联 `-goal-tl-`、台账身份及 handoff cwd（`good-des-*`／`gd-e1-*` → `good-designer`）；allowlist 须含 `/Applications/Xcode.app`、`/Volumes/SSD`。

**Blocked notify bridge**：主触发 `pane.agent_status_changed`（`status=blocked`），保底 `goal-supervisor.py scan --write-alerts` `BLOCKED_AGENT`，写 `handoff/<goal_folder>/alerts/blocked-<agent>-<ts>.md`。`ledger.md` `协调者 bot` MUST 读 alert、查 visible prompt，作 Tier A/A′ 决定或 Tier B `NEED_GO`。**通知桥 ≠ 解卡**：禁 auto-Enter 或把 `blocked` 当完成。**GOAL_DONE 关窗与 blocked alerts 两条独立**。

### UI 设计与技术栈 Skill 挂载（Steering / Designer / Writer）

`Steering` 加载 `my-designer`（`L0 -> L1 -> L2`）写 `design.md`／`spec.md`，核对 `Package.resolved` 与 `shared-design-system` upstream。`Writer` 按 Designer Prompt 实现并跑 `shared-ci/scripts/context/design_contract.py`。**Visual Traceback** 保留 `sips -g pixelWidth`、zero numeric truncation `…` 与 `followed the brief verbatim` V2 P1 门禁。`[IMPL_BUG]` 退 Writer；`[SPEC_GAP]` 由 Steering 修 `design.md` 重签 `spec_sha`。通用案例才可 `skill_contract.py sink-rule`。

**Fresh Eyes 独立核验**：`herdr-dispatch.sh --role fresh_eyes`（`fresh-eyes` / `design_reviewer` / `designer_cross_reviewer`）固定 Codex Astra `gpt-6-astra`，不经 reviewing 漂移。不可用时 `--kind copilot` 走 raven-local：排除 google 用 `gpt-6.1-sol`，否则 `gemini-4-carbon`。`--exclude-vendor` 冲突拒绝；禁自审。
- **Discoverability**：逐控件核对 Default/Active/Disabled signifiers，零弱化／隐藏操作。
- **Pose change through movement**：多阶段物理运动须改变姿态／状态，并验证 `prefers-reduced-motion` 替代路径。
- **8-Symptom Diagnostic Menu / Speak Design**：Generic → 换主字体；Cluttered → 删一组控件；Boring → 主对象姿态变化；Cheap → 统一材质；Too slow/floaty → 缩短过渡；Chaotic motion → 删竞争动画；Hard to read → 提高正文对比；Bad on phone → 固定宽改自适应。须给证据、单变量处方与复验条件，禁空泛赞美；数值偏离仅 advisory。
R10 标识 `Astra` / `Fresh Eyes` 及实际模型；Phase 1 仍需 PNG/ImageRenderer/Playwright、空白检查与 Visual Traceback，兼容 `magpie/group/designer` 回执。

- **Spec-First Requirement Change Rule（规格先行）**：需求／UI 变更以 `spec.md`／`design.md` 为上游，测试是派生物。`Steering`／`Explorer` 产带 `file:line` 的 **Obsolete Test Manifest** 与 **Deprecated Test Clauses to Remove/Rewrite**；`Code Writer` 先迁断言再实现，`Code/UI Reviewer` 护非废弃回归测试。

### 任务收集与批量／热追加队列（Batch Mode 姿势 1 & Hot-Append 姿势 3 — Bot 与 TL 协同）

常驻 Bot 与 `TL` 经 [`scripts/goal-queue.py`](../scripts/goal-queue.py) 处理批量与热追加；以 `.queue.lock` 原子更新 `queue.json`／`ledger.md`，按 `(repo, paths)` 生成波次：
1. **Batch Mode**：`enqueue --batch-json` → TL 循环 `next-wave --mark-in-progress` → `set-status --status done`，直至 `drained: true`。
2. **Hot-Append Mode**：已有 TL 禁重开；`enqueue` 记 `EVT=HOT_APPEND`。TL `idle`／`done` 唤醒后若未工作，仅补一次 `herdr agent send-keys "$GOAL-goal-tl-r1" enter`，收口前重跑 `next-wave`。

### 两级完成与清理边界（`1 Goal = 1 分支 / 最多 1 PR` + 本地 `keep / drop`）

- **1-Hop Communication & Lifecycle Ownership**：独立 Goal TL 存在时，Bot 只沟通、唤醒、解卡并在 `GOAL_DONE` 回收 TL pane/workspace；TL 独占下属派发、更新与回收。
- **同 Goal 共用分支与按需子 Worktree**：多 Tasks 默认同分支连续 commit；仅真并发／实验探索建临时子 Worktree，验证后本地 `keep` 合回清理。
- **Writer 干完即退与 `PR_MERGED` 清理**：`Writer` 交付即退并关任务 pane。子 Worktree 已 `keep` 合回或 PR `PR_MERGED` 后，用 `ci-monitor.py pr` 与 `git-gc.py task-clean`（`git worktree remove "$TASK_WORKTREE"`、`git worktree prune`、`git branch -D "$TASK_BRANCH"`）清理。未合并／暂停（HOLD）或 dirty Worktree 保留并报 Owner。
- **Goal / `GOAL_DONE`**：记 `EVT=GOAL_DONE` 后，关窗与 Worktree 分开验收。**A（MUST）**：关 TL pane 并清空 workspace（`herdr workspace close "$GOAL_WORKSPACE"`；未自闭则 Bot 回退关闭），不碰 `w1`、Owner 会话或活动 Goal。**B（与 A 正交）**：未合并、HOLD 或 dirty Worktree 保留并报 Owner；MUST NOT 阻断 A。

### 会话粘性、上下文污染度阈值与原生 Goal 引擎挂载

- **Sticky TL & Context-Noise Threshold**：活动 ledger 下追问继承合同。`≤8` 文件由 Steering 直读；跨仓／全量盘点／长日志 `>8` 文件派只读 `Explorer`（`<15` 行摘要＋R10）。代码修改由 M1 以 `background` 派 `Writer`（`≤3` 文件收尾由 `agent-retro` 软巡检）。
- **Native Goal Continuation Binding**：ledger／brief／Git 为事实源，Goal／Todo 仅投影；验收＋R10 后 complete，阻塞／V3 两轮失败标 `blocked`。

## 每个 Goal 的责任线、Skill 路由与网关角色

台账头写 **Owner、协调者 bot、TL（herdr 名 + 模型）、机器、合同 SHA**。信号：`写者/Reviewer/Explorer → TL → 协调者 bot → Owner`；危险操作／hold 仅 Owner 放行。普通 PR 经 required checks＋独立审查后 auto-merge，`ci-monitor.py` 读回。下属守 **1-Hop Flat Tree**（`You Do Not Dispatch Subagents`）。

| 任务技术栈 | Required Skills |
|---|---|
| SwiftUI 图表、数据联动与可视化 | `my-designer` + `design-studio`（按平台防火墙穿透 `apple-design-skill` 与 `impeccable` Native 子集） |
| SwiftUI 界面、布局与材质（iOS 26／macOS 26） | `my-designer` + `design-studio`（禁载 Web 专属 `taste-skill` 与 Tailwind/Shadcn 规则） |
| UI 视觉现代化与客观评审 | `my-designer`（含 `modernization-dimensions.md` 与 Visual Traceback）+ `design-studio` |
| macOS / iOS SwiftPM 打包、测试与构建 | `xcode-cli` |

配额、缓存粘性与意图路由由网关 **`Magpie (:3425)`** 逻辑组接管（全局 `effort: high` + `long_context`，离线按 [runtime-profiles.yaml](runtime-profiles.yaml) 回退）：

| 角色 | 逻辑组 / 档位 | 谁开 | 生命周期 |
|---|---|---|---|
| Steering / Team lead (`team_lead`) | `group/steering` (`strong`: `gemini-4-carbon`/`gemini-4-neon`；Mac mini 首选 `claude/opus`)；`planner`: `gemini-4-neon` high | Owner / 协调者 bot | 整个 Goal（探查、规划、Spec/Design、`≤3` 文件收尾、冲突判定与 `EVT=RULING`） |
| Primary Designer (`designer`) | `group/designer` (`mid`: `gemini-4-neon`/`grok-4.7`) | Steering | 仅 UI Demo 阶段产出 10 个原型 Prompt；不改 Spec/Design 或代码 |
| Fresh Eyes Design Cross-Reviewer (`fresh_eyes`) | Astra `gpt-6-astra`；`gemini-4-carbon` 回退 | Steering | Phase 0 Spec / Phase 1 Visual Traceback；仅审查、写 R10 |
| 写者（`writer`） / 升档写者（`writer_escalated`） | `group/coding` (`worker`: `mai-code-2`/`gpt-5.6-luna`/`gpt-6-luna`/`mai-code-2-flash`) / `group/coding-escalated` (`mid`: `gpt-6.1-sol`/`gpt-6.2-sol`) | Steering | 按 Designer Prompt 实现 HTML 原型与生产代码（`writer_escalated` 仅 V3 第 2 轮） |
| 代码 Reviewer (`code_reviewer`) | `group/reviewing` (`mid`: `gemini-4-carbon`/`gemini-4-neon`/`gpt-6.1-sol`，**与写者不同家**） | Steering | Goal 收口单次审查（若仓库 CI 已有 `codex-review-target` 则复用） |
| Explorer（可选） | `group/coding` (`worker`) | Steering | 仅 `>8` 文件探查时按需启动 |
| CI / 发布监控（`ci-monitor.py` / `pr_monitor`） | 默认 Layer 0 `ci-monitor.py`（0 Token）；失败回退 `worker.pr_monitor` | Steering | 异步监控 PR CI、auto-merge 与发布流水线（Job 级 Fail-Fast） |

Jev 首选 `gpt-6-luna-decisions`（Raven `/v1/decisions`），回退 `microsoft-decision-1-1`/`microsoft-decision-1`（Falcon/Raven `/v1/systemone`；Magpie `raven-decide` 仅限两 MS 模型）。

## 生命周期（herdr 7-Step 要点，完整命令见 [dispatch-recipes.json](../../team-lead/references/dispatch-recipes.json)）

1. **优先调用 [`scripts/herdr-dispatch.sh`](../scripts/herdr-dispatch.sh)**：校验 `--name`、`NEW_PANE_ID`；分屏 `herdr pane split --pane "$HERDR_PANE_ID" --direction right --cwd "$TASK_WORKTREE" --no-focus`，禁裸 `--current`。Copilot 默认注入 `--allow-all`（保留 `rm -rf /`、`herdr server stop` `--deny-tool`）并去重 `--add-dir`（Parent ≥ Child），处理 `agent_pane_busy` 与 5s stall；`--` 后不重复传 CLI 名。
2. **5s Foreground-to-Background Rule**：Prompt 仅传 brief／R10 路径；`>5s` 编译／测试走异步或短片，Writer 禁 `gh run watch`／`sleep >= 30`。追问经 `goal-queue.py steer` 达 Writer；超界 `set-status --status handback` 退 TL。CI 默认走 Layer 0（0 Token），后台 `ci-monitor.py workflow|pr`（失败回退 `pr_monitor`），required job Fail-Fast，进行中读 job logs。
3. **Tier A 解卡与 R10 对账**：`working` 读 visible 40 行，`idle`／`done` 读 recent-unwrapped 80 行。`goal-supervisor.py watch` 默认只读并持久化通知去重；显式 `--auto-unblock` 才对 `BLOCKED_AGENT` / `would_accept=True` 执行 `herdr agent send-keys <agent> enter`，记 `auto_unblocked: true`（`--no-auto-unblock` 关；`scan --mode observe` 只读）。flags/operands 逐子命令封闭；未知项 hold。Tier B：`EVT=NEED_GO`／`NEED_OWNER_DECISION`；禁 `--yolo`。R10＋Git SHA 为准。
4. **结束与 UI 门禁**：R10／`DONE` 后 `herdr pane close "$NEW_PANE_ID"`；Worktree 与 GOAL_DONE 关窗独立验收，禁 `herdr server stop`。UI 内环跑 `shared-ci/scripts/context/design_contract.py`（`--audit-code`、`--audit-l10n`、`--check-edge-clipping`、`--audit-geometry`），不走 `xcode-cli`。
