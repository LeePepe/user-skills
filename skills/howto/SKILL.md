---
name: howto
description: 梳理、细化、复盘、串联或新增个人与工作 How-To 流程的统一入口（如 how to fix bug / bug list、check teams、check/classify email、build feature、make a skill、给 AIDash 新增 AI metrics 并扩展 aidata L1–L5、用 Jev / Falcon / System One 写题与排障，或任务节点拆解与断链诊断）。复用 workflow-hub 图谱，保持 M2 全局五元组并将细节调查交由 M1。
---

# How-To 统一入口

## 1. 定位与 L4–L1 四层控制论金字塔（Harness Engineering）

`/howto` 是启动“怎么做某事 / 细化流程 / 复盘任务”的唯一交互入口。**加载 `/howto` 后必须首先运行 [`scripts/howto_flow.py`](scripts/howto_flow.py)**（默认 `--graph --summary`；支持 `--lookup "<场景>" --json`、`--reuse-manifest "<任务>" --json` 事前必复用清单、`--pyramid`、`--list-nodes --json`、`--neighbors <NodeID>`、`--scaffold-tuple "<任务>" --json`、`--map [--output <path>] [--open] [--json]` 极简飞轮图与 `--sink-triage "<异常>" --json` Jev 四级下沉预判），严禁只读文档不跑脚本。标准节点（`E1–E12, Q1–Q3, I1–I7, G1–G2, P1–P9, O1–O6`）与 `TK-01..TK-16` 复用 [`../workflow-hub/references/how-to-nodes.md`](../workflow-hub/references/how-to-nodes.md)；Jev 写题见 [`references/jev-systemone-guide.md`](references/jev-systemone-guide.md)。

| 金字塔层 | 定位与职责边界 | 核心节点 / 技能 |
|---|---|---|
| **L4 人类掌舵**（Human Helmsman） | ① 定方向与砍伪需求（Kill-Switch）· ② 120Hz 原生审美（Taste）· ③ 保护确定性裁判与 Owned Paths（Oracle）· ④ 看截图/指标/R10 回执验收 | `I5` 拍板、`G1` Goal 门禁 |
| **L3 熵减自演进**（Agent Helping Agent Improve） | 把人类拍过的 Taste 与踩过的坑经 6 层首错归因与 3 把物理锁永久下沉为 CLI 护栏 | `P2` `aidata` → `P3` `retro-loop`/`agent-retro`/`skill-retro` → `P7` `skill-contract`/`P8` `repo-kit` |
| **L2 协同编排**（Agent Guiding Agent） | M3 认知分流 → M2 冻结 `spec.md`/盯 PR DAG → M1 波次调度、独立 Worktree + 跨厂商 Reviewer 独立裁判 + V3 熔断 | `I7` `personal-m2-assistant`、`m2-dispatcher`、`team-lead`（`E6`/`E10`/`E11`）、`code-review` |
| **L1 专项执行**（Agent Doing the Work） | 研发交付、信息看板与个人/家居底座专项任务闭环 | `E1–E5, E7–E9, E12, Q1–Q3, I1–I6, G1–G2, P1, P4–P6, P9, O1–O6` |

### 1.5 L0 → L1/L2 按需下钻路由表（When-to-Read & CLI Routing）

| 触发 | L1 精确抽屉 | L2 CLI / 动作 |
|---|---|---|
| **默认首步（必跑）**：图谱、节点与五元组 | [`workflow-hub/references/how-to-nodes.md`](../workflow-hub/references/how-to-nodes.md) | `python3 skills/howto/scripts/howto_flow.py --lookup "<query>" --json` / `--pyramid` / `--neighbors <NodeID>` / `--scaffold-tuple "<task>" --json` |
| **事前必复用清单（Pre-Flight Reuse Manifest）** | [`references/jev-systemone-guide.md`](references/jev-systemone-guide.md) | `python3 skills/howto/scripts/howto_flow.py --reuse-manifest "<task>" --json`（生成 `## ♻️ 必复用现成资产（禁止重造）` 塞入 `briefs/T*.md` 顶部） |
| **极简业务流与自演化飞轮图（`>70%` 留白）** | [`workflow-hub/references/how-to-nodes.md`](../workflow-hub/references/how-to-nodes.md) | `python3 skills/howto/scripts/howto_flow.py --map --output /tmp/howto-flow-map.html --json`（`--open` 浏览器打开） |
| **人发现异常 ➔ 一句盲测法 + Jev 四级下沉 3 行卡** | [`references/jev-systemone-guide.md`](references/jev-systemone-guide.md) | `python3 skills/howto/scripts/howto_flow.py --sink-triage "<anomaly_or_json>" --json` |
| 校验五元组与 TK-01..16 断链 | [`workflow-hub/references/how-to-nodes.md`](../workflow-hub/references/how-to-nodes.md) | `python3 skills/howto/scripts/howto_guard.py validate-recipe --file <md>` |
| Apple 原生动态系统外观（禁自建 `.designTheme` / 平行主题） | [`../my-designer/references/appearance-ledger.md`](../my-designer/references/appearance-ledger.md) | `python3 skills/howto/scripts/howto_flow.py --lookup "system theme" --json` + `howto_guard.py validate-recipe --file <md>` |
| AIDash 新增/扩展 AI 指标（aidata L1–L5） | [`../aidash-metrics/SKILL.md`](../aidash-metrics/SKILL.md) | 加载 `aidash-metrics`；按 inspector → Owner → designer → data-before-UI gates 路由；实现派 M1 |
| 接入 Layer-1 Jev 快思考 / 排障 | [`references/jev-systemone-guide.md`](references/jev-systemone-guide.md) | `python3 skills/team-lead/scripts/jev_client.py --state '<json>' --questions '<json>'` |
| 新建/审计/评测 Skill 或回流 Falcon Star | [`skill-contract/SKILL.md`](../skill-contract/SKILL.md) | `.../skill_contract.py audit|eval|description-eval|sync-jev-stars --skill <name>` |
| 派发单仓 M1 / 跨仓多 M2 编排 | [`m2-dispatcher/SKILL.md`](../m2-dispatcher/SKILL.md) · [`personal-m2-assistant/SKILL.md`](../personal-m2-assistant/SKILL.md) | 单仓 `herdr-dispatch.sh --pane "$HERDR_PANE_ID" --direction right`；跨仓 `m2-router.py --plan` 后 `--apply` |
| 回归入口与触发边界 | [eval-cases.json](references/eval-cases.json) | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill howto --strict` |

## 2. 新 Session 启动用法（3 种标准姿势）

- **姿势 A（细化/补断链）**：`/howto 细化：<任务描述>` · **姿势 B（查/跑既有流程）**：`/howto <fix bug list / build feature / check teams / how to use jev>` · **姿势 C（复盘/新增）**：`/howto 复盘：<handoff>` 或 `/howto 新增：<场景>`

## 3. M2 全局拆解 → M1 细节落实四步铁律与四级下沉判定漏斗

1. **首步必跑 `howto_flow.py` 查图谱与生成事前必复用清单**：先运行 `--lookup "<场景>" --json`（或 `--pyramid`/`--list-nodes`/`--scaffold-tuple`/`--map`）定位节点与 `TK-xx`（零命中返回 `unresolved: true`）；派单写码前跑 `--reuse-manifest "<任务>" --json`，将匹配出的 `must_reuse_skills`、`must_reuse_shared_kits`、`must_reuse_scripts` 生成 `## ♻️ 必复用现成资产（禁止重造）` 强塞进 `briefs/T*.md` 顶部（事后由 `skill-retro` 查重审计）。
2. **M2 只列全局五元组，不翻代码**：输出 `Inbound → Internal → Calls → PointsTo → Trigger & Notify`（标 `✅ 已具备` / `🔴 待 M1 调查`），用 [`scripts/howto_guard.py`](scripts/howto_guard.py)（`validate-recipe` / `check-nodes` / `audit-5tuple`）零 Token 校验合法节点与红线。
3. **细节调查与实现派给右侧 M1**：拍板后加载 [`m2-dispatcher`](../m2-dispatcher/SKILL.md) 与 [`team-lead`](../team-lead/SKILL.md)，经 `herdr-dispatch.sh --pane "$HERDR_PANE_ID" --direction right` 在独立 Worktree 写 `~/Development/handoff/<goal>/spec.md` 并实现。
4. **一句盲测法（Zero-Hint Blind Critique）+ Jev 四级下沉漏斗**：修完问题后**绝不擅自改全局 Skill**；先用不带提示的极简指令盲测强模型——**强模型自带通用常识（`base_model_blind_pass=true`）绝不入库**，只用 `howto_flow.py --sink-triage "<异常>"` 附 3 行提案卡沉淀模型猜不到的真 Delta（或 Falcon `:19823` 按 `⌘Return` 点 **Star**）：`[0] tier_0_none`（偶发仅修本次）· `[1] tier_1_repo_test`（单仓状态机补 `1–3` 单测）· `[2] tier_2_skill_rule`（扩现有 Skill `references/` 3–5 行案例或 `scripts/` `<10ms` 静态检查；仅满足「触发正交+专属CLI+四阀门超标」才调 [`skill-contract`](../skill-contract/SKILL.md) 拆新 Skill）· `[3] tier_3_qa_or_shared`（运行态入 `apple-qa-explorer` `QA-001..008`，或 `>=2 App 复用+零业务语义` 纯机制入 `shared-*`）。

## 4. 典型拆解示范

- **Email 每日总结 → dsh/Cindy session**：`Inbound`（Pulse/Manual）→ `I2`（`workiq` 只读 watermark）→ `Calls: I3 + I4` → `PointsTo: I5`（session adapter）；`✅ workiq + jev_client` 就绪，`🔴 TK-09 水位` 与 `🔴 投递` 交 M1 调查。

### 4.5 P9/P2 → P1 → E7 → E4 AIDash AI 指标新增与扩展配方

- **Inbound / Internal**：新增/重构指标或 `P3` 提案；aidata L1–L5 血缘、inspector 与门禁由 [`../aidash-metrics/SKILL.md`](../aidash-metrics/SKILL.md) 承载，本处仅做编排交接。
- **Calls / PointsTo / Trigger & Notify**：加载 `aidash-metrics` → `I5` 拍板 → `E7` → `E4` + `E9`（实现派 M1）→ `P1` 快照与 `G1` 读回；Manual/`P3` 触发，口径 P0，合入 P1。

### 4.6 E7 → P7 → E4 → E9 Apple OS-Native Dynamic System Appearance（Zero Custom Theme Engine）配方

- **Inbound / Internal**：Apple UI 亮/暗适配交 `my-designer` + `skill-contract`；必须 100% 绑定 Apple OS 原生动态系统外观（`NSAppearance` / `UITraitCollection` / `@Environment(\.colorScheme)` + 语义动态 Token），严禁自建 `.designTheme`、应用内主题切换器或 Web-CSS 平行主题状态机（`howto_guard.py` 拦截）。
- **Calls / PointsTo / Trigger & Notify**：`E7` → `P7` → `E4` → `E9` 双外观核验 → `G1`/`I5` 验收；Manual 触发，边界 P0，门禁/合入 P1。

## 5. 三层省 Token 漏斗准入准则（Layer 0 → Layer 1 → Layer 2）

- **Layer 0 Script**：节点规则可由 regex/AST/schema/watermark 表达时使用；目标 `<10ms`、`$0`、确定性筛选与校验。
- **Layer 1 Jev**：`70–500ms` 封闭世界事实判断；经 Falcon `:19823`（`choice+noul`、`noul`、`score`、`box`），Python truth table 落决定，超时 `1.5s` 走确定性 fallback。
- **Layer 2 Heavy LLM**：开放式生成、跨资料综合或 Layer 1 `0.30~0.70` 灰区才唤醒（`5–180s`），禁替代可执行规则。

## 6. 四大标准素材库挂载判定矩阵与隔离红线

仅同时满足 **高频累积性 × 跨会话 Top-3 检索复用 × 图文/公开沉淀价值** 才挂载素材库；否则留在当前 Goal/handoff。下表为 `leepepe.github.io` 候选消费路由，脱敏并获批后才投递。

| Canonical Vault | 唯一写入技能 / 本地事实源 | Blog 挂载 | 适合内容 |
|---|---|---|---|
| Design & Motion Vault | `design-studio` / `scripts/data/vault/` | `/vault/` | 设计灵感、动效、测量卡 |
| Collected Tools Vault | `save-tool` / `~/Development/Personal/collected-tools/` | `/vault/` | 工具、Repo、使用入口 |
| Personal Knowledge Vault | `knowledge-digest` / `~/Development/Personal/knowledge-vault/` | `/learn/` | 知识卡、文章/视频拆解 |
| Retro & Story Vault | `retro-loop` → `story-craft` / 已验收叙事 handoff | `/thoughts/` | 复盘、技术叙事、公开素材 |

红线：`knowledge-vault` 永不自动同步 `design-studio`；AIDash `Star` 永不自动发布；`save-tool` 只收藏与索引，**零执行**。

## 7. How to Use Jev & Falcon（`I3 Classify` 毫秒级判断标准姿势）

凡节点需在 `Layer 0` 脚本与 `Layer 2` 重型模型间插入 **70–500ms 快思考判断（Layer 1）**，走 [`references/jev-systemone-guide.md`](references/jev-systemone-guide.md)：

1. **标准链路与鉴权**：`Script -> Falcon (127.0.0.1:19823/v1/systemone, Bearer <FALCON_SOURCE_KEY>) -> Local Raven (127.0.0.1:7024/v1/systemone)`；密钥存 `~/.config/falcon/source-keys.json`（`0600`），调 [`../team-lead/scripts/jev_client.py`](../team-lead/scripts/jev_client.py) 的 `jev_decide()`，禁绕过 `:19823`。
2. **四题型与五铁律**（“Judgments from Jev, decisions in code”）：`choice`（配伴生 `noul`）、`noul`（`>0.70` Yes / `<0.30` No）、`score`（必填 `criteria: ["none", "low", "medium", "high"]` 归一化 `0..1`）、`box`；单题单义、并发扇出、Python Truth Table 落决策、Falcon `⌘Return` 点 **Star** 回流评测集。
## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| primary task | `references/jev-systemone-guide.md` | `python3 skills/howto/scripts/howto_flow.py --help` |
| verification | `references/eval-cases.json` (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view) | `skill_contract.py eval --skill howto --strict` |
