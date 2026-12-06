# Jev (System One) & Falcon 使用指南

> L1 reference：对应 `how-to-nodes.md` 的 **`I3 Classify`** 节点与三层漏斗 Layer 1（70–500ms 快思考判断）。

## §1 网关链路与 Source Key 鉴权

1. **标准 Jev / Decision 链路**：
   - 首选：`jev_client.py` → Raven `POST 127.0.0.1:7024/v1/decisions`，模型为 `gpt-6-luna-decisions`；请求 `{model, input, questions:[...]}`，答案归一化为既有 `{q_key: {type, choice/noul/score, confidence, ...}}`，严格 `1.5s` 超时且不跟随重定向。
   - 首选 Raven 失败时，回退到 `Falcon (127.0.0.1:19823/v1/systemone)`，再回退到 `127.0.0.1:7024/v1/systemone`，使用 `microsoft-decision-1-1` → `microsoft-decision-1`；`falcon_only=True` 仅请求 Falcon `:19823/v1/systemone`，不会访问 Raven `:7024`。
   - 逻辑 `jevs` 顺序是 `gpt-6-luna-decisions` → `microsoft-decision-1-1` → `microsoft-decision-1`；Magpie 0.1.3026 的 `raven-decide` 只提供 `/v1/systemone`，因此其 `models`/`pickedFrom` 仅允许两个 Microsoft 模型。
   - **网关配置一键同步**：修改 `runtime-profiles.yaml` 后，运行 `python3 skills/team-lead/scripts/jev_client.py --sync-gateway-config` 即可幂等同步 `~/.config/magpie/providers.json`、`~/.copilot/providers.json`、Raven `raven.db` 与 Falcon `falcon.sqlite`（支持 `--check-gateway-config` 漂移检测）。
2. **Source Key（`FALCON_SOURCE_KEY`）机制**：
   - Falcon 为每个本地来源签发独立令牌（形如 `falcon_...`），数据库中存 SHA-256 摘要与 4 位尾号，明文保存在 `~/.config/falcon/source-keys.json`（权限 `0600`）。
   - `skills/team-lead/scripts/jev_client.py` 按 `agent_role` 自动查找 `source-keys.json` 并内置角色别名回退：

| 调用方 `agent_role` | `source-keys.json` 主键 | 自动回退链（兼容旧键） |
|---|---|---|
| `team-lead` / `personal-m2-assistant` / `m2-dispatcher` | 同名键 | `team-lead` → `goal-task` |
| `writer` / `reviewer` / `explorer` | 同名键 | `team-lead` → `goal-task` |
| `deep-research` / `knowledge-digest` | 同名键 | `deep-research` → `team-lead` |
| `my-designer` / `design-studio` | 同名键 | `my-designer` → `team-lead` |
| `shared-ci` / `retro-loop` | 同名键 | `shared-ci` → `team-lead` |

首次安装或补齐本机 Falcon 来源时，运行：

```bash
python3 skills/team-lead/scripts/jev_client.py --sync-source-keys
```

该命令幂等注册以下 10 个独立 Skill Source（并保留已有旧键）：
`personal-m2-assistant`、`m2-dispatcher`、`team-lead`、`linear-board`、`design-studio`、`knowledge-digest`、`retro-loop`、`skill-retro`、`howto`、`codebase-design`。
每个来源的摘要写入 Falcon `source_keys`，明文只写入 `~/.config/falcon/source-keys.json`，权限强制为 `0600`；角色名中的下划线会归一化为连字符。

## §2 四种题型与写题黄金法则

核心原则：**“Judgments from Jev, decisions in code”**——Jev 只回答可观察的客观事实判断，最终分支动作写在 Python 代码真值表（Truth Table）里。

| 题型 (`type`) | 适用场景 | 必填字段与返回结构 | 默认真值表阈值 |
|---|---|---|---|
| `choice` | 多选一互斥分类（路由、评论意图、引用支持度） | `instructions` + `criteria: {key: desc}`；返回 `choice`, `confidence`, `probabilities` | 必配伴生 `noul` 拦截“都不匹配（Null Case）” |
| `noul` | 二元真假概率（是否噪音、是否死循环、是否保留上下文） | `instructions`；返回 `noul` (`0.0 ~ 1.0`) | `> 0.70` Yes；`< 0.30` No；`0.30 ~ 0.70` 灰区升维 |
| `score` | 2–10 级量表打分（R09 Top-K 检索相关性重排） | `instructions` + 量表范围；返回加权期望分与各级概率 | 按得分降序取 Top-K |
| `box` | 视觉 UI 缺陷定位（R05 四态双外观截图溢出/碰撞框选） | 图像输入 + 检测目标描述；返回归一化坐标框 | 检出框且置信度达标则阻断或标 `IMPL_BUG` |

**五条写题铁律**：
1. **单题单义**：一题只问一件事，题面严禁出现 `and` / `or` 复合条件。
2. **并发扇出（Speculative Fan-Out）**：针对同一份 `state` 的多个正交问题，必须打包在同一个 `questions` 字典里单次 HTTP 请求并发问完。
3. **问事实不问策略**：问 `"Does this comment point out a bug or logic flaw?"`，不要问 `"Should the agent reply or edit code?"`。
4. **`choice` 必配伴生 `noul`**：防止模型在无关输入上强行选一个最高概率项。
5. **Fail-Open / 确定性兜底**：网关超时（默认 `1.5s`）或离线时，调用方必须回退到确定性规则或交由上层模型处理。

## §3 标准调用方式（复用 `jev_client.py`）

Python 脚本内调用：

```python
from jev_client import jev_decide

res = jev_decide(
    state={"comment": "LGTM, ship it!"},
    questions={
        "intent": {
            "type": "choice",
            "instructions": "Classify the PR review comment.",
            "criteria": {
                "requires_code_change": "Requests a code or test change",
                "question_only": "Asks a question without requesting edits",
                "ack_or_noise": "Approval, praise, or bot status noise",
            },
        },
        "is_actionable": {
            "type": "noul",
            "instructions": "Does this comment require the author to take action?",
        },
    },
    agent_role="shared-ci",
    goal_id="pr-128",
)
```

命令行快速探针测试：

```bash
python3 ~/Development/user-skills/skills/team-lead/scripts/jev_client.py \
  --state '{"msg":"先检查通知开关"}' \
  --questions '{"is_multi_repo":{"type":"noul","instructions":"Does this span multiple repos?"}}'
```

## §4 已落地场景与常见排障

| 场景编号 | 技能与脚本位置 | 题型组合 |
|---|---|---|
| `I7` M2 选路 | `personal-m2-assistant/scripts/m2-router.py` | `choice(route_mode)` + `choice(primary_topic)` + `noul(has_unmapped_domain)` |
| `R02` Skill 预筛 | `team-lead/scripts/jev-skill-router.py` | 两阶段 `choice` + 伴生 `noul` |
| `R03` 无损压缩 | `team-lead/scripts/jev-compact.py` | 逐轮 `noul`（后续步骤是否仍需该段工具输出） |
| `R06/R09` 调研核查 | `deep-research/scripts/jev_research_helper.py` | `choice(supports\|contradicts\|unrelated)` + `noul` + `score` |
| `R08` 死循环看门狗 | `team-lead/scripts/goal-supervisor.py` | 3 个并行 `noul`（重复失败 / 向前推进 / 越界） |
| `I3/P3` 异常四级下沉预判 | `howto/scripts/howto_flow.py --sink-triage` | `choice(root_cause)+noul` + `choice(sink_tier)+noul` + `score(reusability_score)` |
| `E5/P7` 事前必复用清单 | `howto/scripts/howto_flow.py --reuse-manifest` | Layer 0 检索 `must_reuse_skills` / `must_reuse_shared_kits` / `must_reuse_scripts` 注入 Brief 顶部 |

**常见故障速查**：
- **Falcon 记录不增长（被绕过）**：检查 `~/.config/falcon/source-keys.json` 是否包含当前 `agent_role`；缺失时旧逻辑会跳过 `:19823` 直连 `:7024`。
- **`Falcon storage is full.`**：并非 `falcon.sqlite` 满了，而是 macOS 磁盘可用空间耗尽触发了 Falcon 的磁盘余量保护；清理 `~/Library/Developer/Xcode/DerivedData` 等缓存即可恢复。

## §5 Skill 标准化接入 Jev 四件套与 Falcon Star 样本回流（TK-07）

1. **零拷贝客户端**：直接复用 `skills/team-lead/scripts/jev_client.py` 的 `jev_decide()`，不复制 HTTP、鉴权或 fallback 实现。
2. **注册来源**：运行 `python3 skills/team-lead/scripts/jev_client.py --sync-source-keys` 幂等补齐 10 个独立 Skill Source 与 Key；客户端的 `ROLE_SOURCE_KEY_FALLBACKS` 负责旧键兼容（含下划线角色别名），文件权限保持 `0600`。可用 `--falcon-db` 与 `--falcon-config-dir` 指向隔离单测路径。
3. **离线自测**：用同一份 state/questions 运行 truth table，并以 `--mock-jev-json` 注入答案，覆盖确定性 fallback、阈值与 Null Case。
4. **Star 回流**：在 Falcon UI 用 `⌘Return` 审阅并点 **Star**；随后执行 `python3 skills/skill-contract/scripts/skill_contract.py sync-jev-stars --skill <name>`，将黄金样本幂等写入该 Skill 的 `references/eval-cases.json`。

回流遵守 One-In-One-Out 与最多 15 条活跃用例；样本必须带 `jev_starred_id`、`mock_jev_response`、可执行 `cmd`/`file`，不得把密钥或私有原文写入仓库。

## §6 事前必复用清单（`--reuse-manifest`）、一句盲测法（Zero-Hint Blind Critique）与异常四级下沉预判器（`--sink-triage`）

1. **事前必复用清单注入（Pre-Flight `--reuse-manifest`）**：
   - 在派发 M1 Writer 写码前，运行 `python3 skills/howto/scripts/howto_flow.py --reuse-manifest "<任务描述>" [--json]`，自动检索本机 3 类必复用资产：`must_reuse_skills`（如 `my-designer`, `xcode-cli`, `team-lead`）、`must_reuse_shared_kits`（`shared-swift-kits` / `PreviewHostKit` 120Hz 容器、`shared-design-system` Strata Tokens、`shared-telemetry`、`shared-ci` `RG-001..006`）与 `must_reuse_scripts`（如 `skills/team-lead/scripts/jev_client.py`、`skills/skill-contract/scripts/skill_contract.py`）。
   - 将生成的 `reuse_manifest_markdown`（以 `## ♻️ 必复用现成资产（禁止重造）` 开头）粘贴进 `briefs/T*.md` 顶部，并在事后由 `skill-retro` 查重审计。
2. **一句盲测法（Zero-Hint Blind Critique）**：
   - 沉淀任何规则前，先用不带规则提示的极简指令对基座强模型做盲测：若强模型凭自身先验即可一次答对（`base_model_blind_pass=true`），属于通用常识，**严禁写入 Skill 文档充数**（在 `skill-retro effectiveness-audit` 中标 `PRUNE_REDUNDANT_PRIOR` 淘汰）。
   - 只有模型猜不到的本机私有拓扑、特定脚本契约或反直觉边界（真 Delta），才进入 `--sink-triage` 下沉。
3. **异常四级下沉预判器（`howto_flow.py --sink-triage`）与「查问题跨仓共用优先」**：
   - 当人类发现异常或打回重做时，Agent 先修好当前问题，再运行 `howto_flow.py --sink-triage "<异常描述或JSON>" [--mock-jev-json <json>] [--json]` 发起单次 Speculative Fan-Out 请求（`agent_role="howto"`）：
   - **`root_cause` (`choice`) + `root_cause_valid` (`noul`)**：枚举 `spec_gap` / `static_antipattern` / `cross_repo_shared_drift` / `runtime_ui_perf` / `domain_state_edge`（严禁写 `type: "number"`）；
   - **`sink_tier` (`choice`) + `sink_tier_valid` (`noul`)**：映射四级下沉漏斗 `[0] tier_0_none`（偶发/笔误仅修本次）、`[1] tier_1_repo_test`（单仓业务状态机边界补 `1–3` 单测）、`[2] tier_2_skill_rule`（扩现有 Skill `references/` 3–5 行案例或 `scripts/` `<10ms` 静态检查）、`[3] tier_3_qa_or_shared`（入 `apple-qa-explorer` `QA-001..008` 探针或 `shared-*` 纯机制组件）；
   - **查问题时跨仓共用优先（Shared-First & Auto-Sync Diagnosis）**：当发现 `>=2 个仓库` 存在同类脚本/门禁/Hook/通用配置缺失或漂移（如 `scripts/verify`、`.githooks/pre-push`、`repo-contract.json`）时，必须判定为 `root_cause="cross_repo_shared_drift"` + `[3] tier_3_qa_or_shared`，收口至 `shared-ci` / `shared-*` 唯一共用脚本 + `repo_gate_auditor.py sync-all`（`repo-kit sync-all`）一键自动同步，**严禁给出逐仓复制粘贴修补的碎片化方案**；
   - **`reusability_score` (`score`)**：必填四级量表 `criteria: ["none", "low", "medium", "high"]`，经 `normalize_score()` 归一化至 `[0.0, 1.0]`。
   - **Truth Table 与 3 行提案卡**：当伴生 `noul < 0.30` 时自动降级为 `[0] tier_0_none`；网关不可达时毫秒级切换离线启发式规则，输出标准 3 行 `proposal_card_markdown` 供人类回复 `yes / 改下沉到 [0-3]` 或在 Falcon (`:19823`) 按 `⌘Return` 点 **Star** 校准。
