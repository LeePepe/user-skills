# user-skills

面向 Claude Code、Codex 等 CLI agent 的 31 个公开通用 skills，可独立使用，不依赖特定项目。

[`aidash-metrics`](./skills/aidash-metrics/SKILL.md) 是 AIDash AI 指标的独立证据门禁：先探查 aidata L1–L5，再进入 Owner 口径、设计和数据契约阶段。

[`workflow-hub`](./skills/workflow-hub/SKILL.md) 是 1-Hub + Open Capability Graph：
当前挂载 `linear-board`、Phase 0 Co-Design、Autonomous Build, Review & Merge、
Product Delivery/Release，以及 `retro-loop` + `story-craft` 等能力节点。节点按
证据和状态任意直连，不要求固定顺序；它用 4-layer Product/Output Matrix 串起应用、
共享底座、研发工作流和知识叙事，并把复盘结论回流到 TIA。[`howto`](./skills/howto/SKILL.md)
提供个人与工作 How-To 流程梳理、细化、复盘与串联的统一入口，复用 `workflow-hub` 节点图谱，
保持 M2 五元组视角并将 Jev/Falcon 判断、Skill 评测与 M1 细节实现按需路由。

自治调度采用 [`workflow-hub`](./skills/workflow-hub/SKILL.md) 的 Cron / `launchd`
**Precheck-First, Wake-on-Actionable** 心跳：先做零 Token 预检，只有存在可执行
事件时才唤醒对应 Bot 或 Sticky TL。

[`team-lead`](./skills/team-lead/SKILL.md) 是规划或执行开发工作前加载的 `Goal -> Task` 两层执行合同，适用于 Phase 0 交互共创设计与 Phase 1 自治执行（单会话及 subagent 协作）。它定义范围与验收、唯一写者（`1 Task = 1 Writer = 1 Worktree = 1 PR`）、定义冻结、交接和双轴独立审查，并提供 CLI 分工、嵌套限制及执行台账模板；内附全景手册 [`playbook.md`](./skills/team-lead/references/playbook.md) 与交互式飞轮图 [`ai-native-flywheel.html`](./skills/team-lead/assets/ai-native-flywheel.html)。旧目录名 `goal-target-task` 已移除。

[`linear-board`](./skills/linear-board/SKILL.md) 负责 TIA Idea Inbox、`1 Goal = 1 Issue`
全局状态看板、Task checklist 和 Idea promotion；[`issue-brief`](./skills/issue-brief/SKILL.md)
负责 Multica / Linear Issue 的「上半区给人看 `<=15` 行纯中文结论与勾选项 / 下半区给 AI 看 `<details>` 折叠证据 + `<!-- multica-cursor:... -->` 水位线」双区格式渲染与确定性门禁；[`retro-loop`](./skills/retro-loop/SKILL.md)
负责双路复盘与三道物理锁；[`skill-retro`](./skills/skill-retro/SKILL.md) 负责三段式技能渐进式自演进（Stage 1 毫秒级宽探针 `probe` -> Stage 2 廉价 Worker `--role explorer`/`mechanical` + Jev 快思考分流 `triage` 选单技能 `partial`/`full` -> Stage 3 单技能 6 维深推理与跨技能 Wave 2 `emit-relay`）；[`agent-retro`](./skills/agent-retro/SKILL.md) 专注多智能体轨迹的五层指标、首错向上归因、R10/事件证据核对与 `[Agent Retro YYYY-MM-DD]` 独立回滚单据；[`story-craft`](./skills/story-craft/SKILL.md) 负责四元素
素材抽取、脱敏、Story Series、Tech Deep-Dive Blog 与 Deck 发布读回。

[`m2-dispatcher`](./skills/m2-dispatcher/SKILL.md)是 `M2-Dispatcher`（常驻域主 Bot、`Cindy` 与交互式 CLI 入口）与 Goal-level TL 之间的共用生命周期合同，覆盖开 TL、热追加、巡检解卡，以及 `PR_MERGED` Task 回收与 `GOAL_DONE` Goal 清理；Task-level 1-Hop 规则继续由 `team-lead` 提供。

[`personal-m2-assistant`](./skills/personal-m2-assistant/SKILL.md) 是跨仓/跨会话的个人 M2 唯一入口：`/personal-m2-assistant` 与 `/m2` 先生成带话题映射、wave、完整子指令及 `EXISTING_M2`/`NEW_M2` 的 Owner Gate 计划，明确批准后才派发；`m2-dispatcher` 的旧 router 路径保留兼容 wrapper。

### `m2-dispatcher` 与 `team-lead` 脚本及参考文档职责划分

| 类别 | 规范入口与兼容软链路径 | 包含文件与职责 |
|---|---|---|
| **Shared M2+M1 Orchestration Scripts**（M2 调度与 M1 主控共用） | `skills/m2-dispatcher/scripts/<name>` ⇄ `skills/team-lead/scripts/<name>` | `herdr-dispatch.sh`（Workspace/Pane 启动与模型路由）、`goal-supervisor.py`（0-Token `watch`/`scan` 巡检与解卡告警）、`goal-queue.py`（批量/热追加波次队列）、`state_store.py`（SQLite 状态与耐用效果队列）、`jev_client.py`（Jev 决策客户端） |
| **Shared M2+M1 References**（M2 与 M1 共用事实源） | `skills/team-lead/references/<name>`（仅 `bots-and-agents.md` 保留 M2 兼容软链） | `runtime-profiles.yaml`（模型、机器与白名单档位）、`bots-and-agents.md`（角色、启动、监控与回收规则）、`ledger.md`（Goal 台账事件与 R10 证据格式） |
| **M2-Only Harness Scripts**（仅 M2 入口扩展与安装器） | `skills/m2-dispatcher/scripts/<name>` | `skill-slash-expander.ts`（Pi/Cindy 裸 `/skill` 展开 + `M2` 仅写 Spec 的 `tool_call` 硬门禁）、`install-pi-harness.sh`（同步扩展并更新 `cindy-pi-package-fingerprint-v1`） |
| **M1 Task Execution Scripts**（M1 `team-lead` 切片执行与收口） | `skills/team-lead/scripts/<name>` | `ci-monitor.py`（Layer-0 远端 PR/Workflow 监控与合并 GC）、`git-gc.py`（Worktree 清理）、`feedback_guard.py`（反馈验收映射守卫）、`gtt-telemetry-export.py`（遥测导出）、`linear-sync.py`（Linear TIA 同步）、`jev-compact.py`、`jev-skill-router.py` |

[`code-review`](./skills/code-review/SKILL.md) 审查分支、PR、工作树或实现交接，分别核对仓库规范与功能意图，支持实现者自检和独立审查。

[`xcode-cli`](./skills/xcode-cli/SKILL.md) 使用 Swift 与 Xcode 命令行工具进行 Apple 平台构建、测试、模拟器运行和结果检查。

[`repo-kit`](./skills/repo-kit/SKILL.md) 用 `shared-ci` 的模板与 `repo_gate_auditor.py` 检查器让仓库满足统一的 repo 合同（薄 `AGENTS.md`、layer 表、增量/并发 `scripts/verify`、Git Hooks 与 `shared-ci` 门禁），并发现跨仓脚本与门禁漂移瓶颈。

[`ios-concurrency-swiftui`](./skills/ios-concurrency-swiftui/SKILL.md) 面向 Swift 6 严格并发（`Sendable`、actor 隔离、任务生命周期与取消重入）、SwiftUI `@Observable` 状态所有权与稳定视图树身份，以及原生弹簧/触觉/Liquid Glass 交互质感审计。

[`ios-debugging-performance`](./skills/ios-debugging-performance/SKILL.md) 覆盖可复现根因证据链与多角色审查协作、Instruments 五维卡顿剖析、无 `.xcodeproj` 纯 SwiftPM macOS MenuBar `.app` 签名公证打包，以及 App Store 提审前隐私与防拒闸门。

[`ios-architecture-testing`](./skills/ios-architecture-testing/SKILL.md) 负责状态驱动导航与系统迁移、SwiftData `VersionedSchema` 持久化演进、行为契约与重构回归门禁、非重叠工作包拆解、CloudKit/推送协议接缝及 Apple Intelligence/跨端降级矩阵。

[`apple-qa-explorer`](./skills/apple-qa-explorer/SKILL.md) 通过 `AXUIElement`、`ScreenCaptureKit`、`simctl` 与运行态内省非侵入式驱动 macOS 应用与 iOS 模拟器，检测跨表面、性能、行为状态、交互闭环、3 秒免导览可发现性及 UI 缺陷（`QA-001..QA-009`）。

[`deep-research`](./skills/deep-research/SKILL.md) 对主题进行多来源调研与交叉核查，输出带引用、按置信度分级的报告。

[`asset-screener`](./skills/asset-screener/SKILL.md) 提供纯客观投资标的评价与筛选（零个人账本耦合）：基于「1 个通用底座 + 4 套分类评估插件」（红利价值、宽基国运 ERP、科技周期成长与风格漂移检测、黄金纯债宏观对冲）输出晨星、WGC、格雷厄姆 ERP、AkShare `f-fund-screener` 与复利时光多源共识与分歧评分卡。

[`portfolio-advisor`](./skills/portfolio-advisor/SKILL.md) 提供个人持仓诊断与调仓建议：读取 `Financial` CLI/JSON 账本并调用 [`asset-screener`](./skills/asset-screener/SKILL.md)，计算全天候哑铃配置偏离度、FIFO `30/180/365` 天免赎回费窗口、前十大重仓赛道重叠度与增量现金流定投开关方案。

[`codebase-design`](./skills/codebase-design/SKILL.md) 提供深模块、接口、接缝和适配器的设计词汇与方法，并整合领域建模（梳理 Ubiquitous Language、按需维护 `CONTEXT.md` 和架构决策记录 ADR）。

`codebase-design` 的 [DATA-WAREHOUSE-MODELING.md](./skills/codebase-design/references/DATA-WAREHOUSE-MODELING.md) 基于真实数据模型与既有派生服务产出多 grain 星型、ODS/DWD/DIM/DWS/ADS（含 Medallion / dbt 类比）分层数仓蓝图、指标口径登记、SCD/幂等策略、SSOT 红线与分阶段演进计划。

[`agent-bootstrap`](./skills/agent-bootstrap/SKILL.md) 提供 `~/.agents/`（`AGENT_PROFILE.md`、`skills/`、`shared/`、`vault/`）唯一跨 Agent 标准中枢自挂载指南与三层资产（L1 公共引擎、L2 随仓项目品味、L3 个人五分类私有 Vault）路由规则；[`skill-contract`](./skills/skill-contract/SKILL.md) 审计并演进渐进式披露技能包（`SKILL.md`、`eval-cases.json`、`plugin.json`、`references/*.md`、共享 `skill_runtime` 与四道防爆阀门）；[`cindy-runtime`](./skills/cindy-runtime/SKILL.md) 选择与审计 Cindy 原生异步子代理、持久 Worker 团队、跨会话交接、调度、远程执行与富交付 primitive；[`save-tool`](./skills/save-tool/SKILL.md) 与 [`knowledge-digest`](./skills/knowledge-digest/SKILL.md) 分别管理 `~/.agents/vault/tools/` 与 `~/.agents/vault/knowledge/` 的沉淀与 Hybrid RAG 检索。

[`my-designer`](./skills/my-designer/SKILL.md) 是双入口设计流的 **Entry B（Product Design, Modernization & Post-Impl Visual Traceback）**：采用渐进式披露（`L0 -> L1 -> L2`）、三端平台防火墙、Plan A 五大透镜、6 维存量界面现代化改版（`No Code Demo`）与 Plan C 缺陷演进机制，产出 `design.md`/`spec.md` 并在实现后结合真实截图执行 `[IMPL_BUG]` vs `[SPEC_GAP]` 视觉回溯；底层 `references/` 与 `scripts/` 与 `design-studio` 100% 软链互通。

[`design-studio`](./skills/design-studio/SKILL.md) 是双入口设计流的 **Entry A（Ingest, Stockpile & Video）**：专管外部设计/交互/动效灵感、截图色板测量（`--measure-palette`）、交互模式（`IP-*/MP-*`）与共性缺陷卡（`DC-*`）分类入库至共享 JSON 抽屉，并在 `--surface-mode video` 时按需披露 Remotion 与 FFmpeg 视频流水线。

[`codebase-design`](./skills/codebase-design/SKILL.md)（含原 `domain-modeling`）衍生自 [Matt Pocock 的 skills](https://github.com/mattpocock/skills)，按 MIT 许可使用；目录附上原始版权与许可文本。

## 脱敏运维参考插件

[`nas-smart-home`](./skills/nas-smart-home/SKILL.md) 是可安装的脱敏运维参考插件，
覆盖 NAS 架构/存储配置与扩容检查、夸克到本地媒体库的 Alist 增量同步，以及智能家居 /
HomeConnect 拓扑角色参考。私有 SSH 凭据、设备清单和具体家庭拓扑仍留在私有技能仓库；
公开插件不授予设备控制权，也不要用它覆盖既有私有技能安装。

## 安装

Claude Code 使用 plugin marketplace：

```text
/plugin marketplace add LeePepe/user-skills
/plugin install aidash-metrics@user-skills
/plugin install workflow-hub@user-skills
/plugin install linear-board@user-skills
/plugin install issue-brief@user-skills
/plugin install team-lead@user-skills
/plugin install m2-dispatcher@user-skills
/plugin install personal-m2-assistant@user-skills
/plugin install code-review@user-skills
/plugin install xcode-cli@user-skills
/plugin install repo-kit@user-skills
/plugin install ios-concurrency-swiftui@user-skills
/plugin install ios-debugging-performance@user-skills
/plugin install ios-architecture-testing@user-skills
/plugin install deep-research@user-skills
/plugin install asset-screener@user-skills
/plugin install portfolio-advisor@user-skills
/plugin install codebase-design@user-skills
/plugin install nas-smart-home@user-skills
/plugin install my-designer@user-skills
/plugin install design-studio@user-skills
/plugin install retro-loop@user-skills
/plugin install skill-retro@user-skills
/plugin install agent-retro@user-skills
/plugin install story-craft@user-skills
/plugin install howto@user-skills
/plugin install apple-qa-explorer@user-skills
/plugin install skill-contract@user-skills
/plugin install cindy-runtime@user-skills
```

Codex 使用内置 `skill-installer`，在会话中输入：

```text
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/team-lead 安装 team-lead。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/workflow-hub 安装 workflow-hub。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/linear-board 安装 linear-board。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/issue-brief 安装 issue-brief。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/m2-dispatcher 安装 m2-dispatcher。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/personal-m2-assistant 安装 personal-m2-assistant。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/code-review 安装 code-review。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/xcode-cli 安装 xcode-cli。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/repo-kit 安装 repo-kit。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/ios-concurrency-swiftui 安装 ios-concurrency-swiftui。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/ios-debugging-performance 安装 ios-debugging-performance。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/ios-architecture-testing 安装 ios-architecture-testing。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/deep-research 安装 deep-research。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/asset-screener 安装 asset-screener。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/portfolio-advisor 安装 portfolio-advisor。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/codebase-design 安装 codebase-design。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/my-designer 安装 my-designer。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/design-studio 安装 design-studio。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/retro-loop 安装 retro-loop。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/skill-retro 安装 skill-retro。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/agent-retro 安装 agent-retro。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/story-craft 安装 story-craft。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/howto 安装 howto。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/apple-qa-explorer 安装 apple-qa-explorer。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/skill-contract 安装 skill-contract。
请用 skill-installer 从 https://github.com/LeePepe/user-skills/tree/main/skills/cindy-runtime 安装 cindy-runtime。
```

安装后重启 Codex，使新 skill 可被发现；规划或执行开发工作前只加载 `team-lead`。旧目录名 `goal-target-task` 已删除，不再保留兼容安装路径。

## 验证

本地开发或提交前可启用仓库 Git hooks 并运行全量校验门禁：

```bash
git config core.hooksPath .githooks
./scripts/verify --all
```
