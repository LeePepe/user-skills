---
name: howto
description: "How-To 流程梳理/细化/复盘入口：fix bug list、check teams、classify email、build feature、make skill、add AI metrics to AIDash / extend aidata L1–L5、use Jev / Falcon / System One、跨平台移植。复用 workflow-hub 图谱；M2 五元组，M1 实现。Not for UI design or tool bookmarking."
---

# How-To 统一入口

## 1. 定位与 L4–L1 四层控制论金字塔（Harness Engineering）

`/howto` 是流程查询/细化/复盘唯一入口。**加载后必须首先运行 [`scripts/howto_flow.py`](scripts/howto_flow.py)**（默认 `--graph --summary`；支持 `--lookup "<场景>" --json`、`--reuse-manifest "<任务>" --json`、`--pyramid`、`--list-nodes --json`、`--neighbors <NodeID>`、`--scaffold-tuple "<任务>" --json`、`--map [--output <path>] [--open] [--json]`、`--sink-triage "<异常>" --json`），禁只读不跑。标准节点（`E1–E12, Q1–Q3, I1–I7, G1–G2, P1–P9, O1–O6`）与 `TK-01..TK-16` 复用 [`../workflow-hub/references/how-to-nodes.md`](../workflow-hub/references/how-to-nodes.md)；Jev 写题见 [`references/jev-systemone-guide.md`](references/jev-systemone-guide.md)。

| 金字塔层 | 定位与职责边界 | 核心节点 / 技能 |
|---|---|---|
| **L4 人类掌舵**（Human Helmsman） | ① 定方向与砍伪需求（Kill-Switch）· ② 120Hz 原生审美（Taste）· ③ 保护确定性裁判与 Owned Paths（Oracle）· ④ 看截图/指标/R10 回执验收 | `I5` 拍板、`G1` Goal 门禁 |
| **L3 熵减自演进**（Agent Helping Agent Improve） | 把人类拍过的 Taste 与踩过的坑经 6 层首错归因与 3 把物理锁永久下沉为 CLI 护栏 | `P2` `aidata` → `P3` `retro-loop`/`agent-retro`/`skill-retro` → `P7` `skill-contract`/`P8` `repo-kit` |
| **L2 协同编排**（Agent Guiding Agent） | M3 认知分流 → M2 冻结 `spec.md`/盯 PR DAG → M1 波次调度、独立 Worktree + 跨厂商 Reviewer 独立裁判 + V3 熔断 | `I7` `personal-m2-assistant`、`m2-dispatcher`、`team-lead`（`E6`/`E10`/`E11`）、`code-review` |
| **L1 专项执行**（Agent Doing the Work） | 研发交付、信息看板与个人/家居底座专项任务闭环 | `E1–E5, E7–E9, E12, Q1–Q3, I1–I6, G1–G2, P1, P4–P6, P9, O1–O6` |

### 1.5 L0 → L1/L2 按需下钻路由表（When-to-Read & CLI Routing）

| 触发 | L1 精确抽屉 | L2 CLI / 动作 |
|---|---|---|
| **默认首步（必跑）**：图谱、节点与五元组 | [节点图谱](../workflow-hub/references/how-to-nodes.md) | `python3 skills/howto/scripts/howto_flow.py --lookup "<query>" --json` / `--pyramid` / `--neighbors <NodeID>` / `--scaffold-tuple "<task>" --json` |
| **事前必复用清单与弹性 Skill 树** | [挂载树与采纳率](references/skill-tree-and-adoption.md) | `howto_flow.py --tree [--role <r>] [--repo-dir <d>]` / `--reuse-manifest "<task>" [--role <r>] --json` / `skill_adoption_log.py summarize --days 30 --json` |
| **极简飞轮图（`>70%` 留白）** | [节点图谱](../workflow-hub/references/how-to-nodes.md) | `python3 skills/howto/scripts/howto_flow.py --map --output /tmp/howto-flow-map.html --json`（`--open` 浏览器打开） |
| **异常/正向沉淀** | [正向判定](references/positive-discussion-distillation.md) | `python3 skills/howto/scripts/howto_flow.py --sink-triage "<anomaly_or_json>" --json` / `--distill` |
| 校验五元组与 TK-01..16 断链 | [`workflow-hub/references/how-to-nodes.md`](../workflow-hub/references/how-to-nodes.md) | `python3 skills/howto/scripts/howto_guard.py validate-recipe --file <md>` |
| Apple 原生动态外观（禁自建 `.designTheme` / 平行主题） | [外观合同](../my-designer/references/appearance-ledger.md) | `python3 skills/howto/scripts/howto_flow.py --lookup "system theme" --json` + `howto_guard.py validate-recipe --file <md>` |
| Native-to-X / 跨平台移植 | [移植配方](references/native-first-agent-porting.md) | `python3 skills/howto/scripts/howto_flow.py --lookup "native port" --json` + `howto_guard.py validate-recipe --file <md>` |
| AIDash 新增/扩展 AI 指标（aidata L1–L5） | [`../aidash-metrics/SKILL.md`](../aidash-metrics/SKILL.md) | 加载 `aidash-metrics`；按 inspector → Owner → designer → data-before-UI gates 路由；实现派 M1 |
| 接入 Layer-1 Jev / 排障 | [Jev](references/jev-systemone-guide.md) | `python3 skills/team-lead/scripts/jev_client.py --state '<json>' --questions '<json>'` |
| 新建/审计/评测 Skill 或回流 Falcon Star | [`skill-contract/SKILL.md`](../skill-contract/SKILL.md) | `.../skill_contract.py audit|eval|description-eval|sync-jev-stars --skill <name>` |
| 派发单仓 M1 / 跨仓多 M2 编排 | [`m2-dispatcher/SKILL.md`](../m2-dispatcher/SKILL.md) · [`personal-m2-assistant/SKILL.md`](../personal-m2-assistant/SKILL.md) | 单仓 `herdr-dispatch.sh --pane "$HERDR_PANE_ID" --direction right`；跨仓 `m2-router.py --plan` 后 `--apply` |
| 回归入口与触发边界 | [eval-cases.json](references/eval-cases.json) | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill howto --strict` |

## 2. 新 Session 启动用法（3 种标准姿势）

- **姿势 A（细化/补断链）**：`/howto 细化：<任务描述>` · **姿势 B（查/跑既有流程）**：`/howto <fix bug list / build feature / check teams / how to use jev>` · **姿势 C（复盘/新增）**：`/howto 复盘：<handoff>` 或 `/howto 新增：<场景>`

## 3. M2 全局拆解 → M1 细节落实四步铁律与四级下沉判定漏斗

1. **首跑 `howto_flow.py` 查图谱与必复用清单**：`--lookup "<场景>" --json` 定位节点/`TK-xx`（零命中 `unresolved: true`）；派单前 `--reuse-manifest "<任务>" --json` 将 `must_reuse_skills`、`must_reuse_shared_kits`、`must_reuse_scripts` 生成 `## ♻️ 必复用现成资产（禁止重造）` 写入 `briefs/T*.md` 顶部；`skill-retro` 事后查重。
2. **M2 仅全局五元组，不翻代码**：`Inbound → Internal → Calls → PointsTo → Trigger & Notify` 标 `✅ 已具备` / `🔴 待 M1 调查`；[`howto_guard.py`](scripts/howto_guard.py) 的 `validate-recipe` / `check-nodes` / `audit-5tuple` 校验节点与红线。
3. **拍板后派右侧 M1 实现**：加载 [`m2-dispatcher`](../m2-dispatcher/SKILL.md) + [`team-lead`](../team-lead/SKILL.md)；`herdr-dispatch.sh --pane "$HERDR_PANE_ID" --direction right` 在独立 Worktree 写 `~/Development/handoff/<goal>/spec.md` 并实现。
4. **一句盲测法（Zero-Hint Blind Critique）+ Jev 四级下沉**：修后**不得擅改全局 Skill**；无提示盲测强模型，**通用常识（`base_model_blind_pass=true`）绝不入库**。用 `howto_flow.py --sink-triage "<异常>"` 3 行卡沉淀真 Delta，或 Falcon `:19823` `⌘Return` 点 **Star**：`[0] tier_0_none`（仅修本次）· `[1] tier_1_repo_test`（补 `1–3` 状态机单测）· `[2] tier_2_skill_rule`（现有 `references/` 3–5 行案例或 `scripts/` `<10ms` 检查；「触发正交+专属CLI+四阀门超标」才由 [`skill-contract`](../skill-contract/SKILL.md) 拆 Skill）· `[3] tier_3_qa_or_shared`（运行态入 `apple-qa-explorer` `QA-001..008`；`>=2 App 复用+零业务语义` 纯机制入 `shared-*`）。

## 4. 典型拆解示范

- **Email → dsh/Cindy session**：`Inbound` Pulse/Manual → `I2`（`workiq` 只读 watermark）→ `Calls: I3 + I4` → `PointsTo: I5`；`✅ workiq + jev_client`，`🔴 TK-09 水位/投递` 交 M1。

### 4.5 P9/P2 → P1 → E7 → E4 AIDash AI 指标新增与扩展配方

- **Inbound / Internal**：新增/重构指标或 `P3` 提案；aidata L1–L5 血缘、inspector 与门禁由 [`../aidash-metrics/SKILL.md`](../aidash-metrics/SKILL.md) 承载，本处仅做编排交接。
- **Calls / PointsTo / Trigger & Notify**：加载 `aidash-metrics` → `I5` 拍板 → `E7` → `E4` + `E9`（实现派 M1）→ `P1` 快照与 `G1` 读回；Manual/`P3` 触发，口径 P0，合入 P1。

### 4.6 E7 → P7 → E4 → E9 Apple OS-Native Dynamic System Appearance（Zero Custom Theme Engine）配方

- **Inbound / Internal**：Apple UI 亮/暗适配交 `my-designer` + `skill-contract`；必须 100% 绑定 Apple OS 原生动态系统外观（`NSAppearance` / `UITraitCollection` / `@Environment(\.colorScheme)` + 语义动态 Token），严禁自建 `.designTheme`、应用内主题切换器或 Web-CSS 平行主题状态机（`howto_guard.py` 拦截）。
- **Calls / PointsTo / Trigger & Notify**：`E7` → `P7` → `E4` → `E9` 双外观核验 → `G1`/`I5` 验收；Manual 触发，边界 P0，门禁/合入 P1。

### 4.7 E7 → E6 → E4 → E9 Native-to-X 小时级 Agent 移植

**Build native. Port with agents.**：打磨 native master（iOS SwiftUI / 交互式单文件 HTML），禁止最大公约数框架妥协；Owner 验收后 freeze `visual_tokens` + `state_machine` + `screenshot_baseline`，再交独立 Worktree Writer 携工作仓库小时级 1:1 移植 HarmonyOS / Web / macOS / Android。适配原生导航；`E9` 核状态/视觉一致性，以 `min(platform_scores)` 最差端验收，禁平均；[配方](references/native-first-agent-porting.md)。

## 5. 三层省 Token 漏斗准入准则（Layer 0 → Layer 1 → Layer 2）

- **Layer 0 Script**：节点规则可由 regex/AST/schema/watermark 表达时使用；目标 `<10ms`、`$0`、确定性筛选与校验。
- **Layer 1 Jev**：`70–500ms` 封闭世界事实判断；经 Falcon `:19823`（`choice+noul`、`noul`、`score`、`box`），Python truth table 落决定，超时 `1.5s` 走确定性 fallback。
- **Layer 2 Heavy LLM**：开放式生成、跨资料综合或 Layer 1 `0.30~0.70` 灰区才唤醒（`5–180s`），禁替代可执行规则。

## 6. 四大标准素材库挂载判定矩阵与隔离红线

素材库准入：**高频累积 × 跨会话 Top-3 复用 × 图文/公开价值**；否则留 Goal/handoff。下表为 `leepepe.github.io` 候选路由，脱敏获批才投递。

| Canonical Vault | 唯一写入技能 / 本地事实源 | Blog 挂载 | 适合内容 |
|---|---|---|---|
| Design & Motion Vault | `design-studio` / `~/.agents/vault/materials/ui-vault/` | `/vault/` | 设计灵感、动效、测量卡 |
| Collected Tools Vault | `save-tool` / `~/.agents/vault/tools/`（兼容 `collected-tools`） | `/vault/` | 工具、Repo、使用入口 |
| Personal Knowledge Vault | `knowledge-digest` / `~/.agents/vault/knowledge/`（兼容 `knowledge-vault`） | `/learn/` | 知识卡、文章/视频拆解 |
| Retro & Story Vault | `retro-loop` → `story-craft` / 已验收叙事 handoff | `/thoughts/` | 复盘、技术叙事、公开素材 |

红线：`knowledge-vault` 永不自动同步 `design-studio`；AIDash `Star` 永不自动发布；`save-tool` 只收藏与索引，**零执行**。

## 7. How to Use Jev & Falcon（`I3 Classify` 毫秒级判断标准姿势）

`Layer 0` 与 `Layer 2` 间需 **70–500ms Layer 1 判断**时，读 [`jev-systemone-guide.md`](references/jev-systemone-guide.md)：

1. **标准链路与鉴权**：`Script -> Falcon (127.0.0.1:19823/v1/systemone, Bearer <FALCON_SOURCE_KEY>) -> Local Raven (127.0.0.1:7024/v1/systemone)`；密钥存 `~/.config/falcon/source-keys.json`（`0600`），调 [`../team-lead/scripts/jev_client.py`](../team-lead/scripts/jev_client.py) 的 `jev_decide()`，禁绕过 `:19823`。
2. **四题型与五铁律**（“Judgments from Jev, decisions in code”）：`choice`（配伴生 `noul`）、`noul`（`>0.70` Yes / `<0.30` No）、`score`（必填 `criteria: ["none", "low", "medium", "high"]` 归一化 `0..1`）、`box`；单题单义、并发扇出、Python Truth Table 落决策、Falcon `⌘Return` 点 **Star** 回流评测集。
## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| primary task | `references/jev-systemone-guide.md` | `python3 skills/howto/scripts/howto_flow.py --help` |
| verification | `references/eval-cases.json` (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view) | `skill_contract.py eval --skill howto --strict` |
