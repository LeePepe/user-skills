# 弹性 Skill 挂载树、角色亲和分层与采纳率遥测

## 1. 三档弹性亲和原则（有结构，但不挂死）

所有 31 个 canonical skills 在 [`scripts/skill_tree.py`](../scripts/skill_tree.py) 声明唯一主干挂点（`attach_to`）、适用栈（`stacks`）、角色分层（`primary_roles` / `reference_roles`）与触发模式（`trigger_mode`）：

| 层级 | 作用 | 行为 |
|---|---|---|
| `primary_roles` | 角色默认必带（1–3 项） | 完整推荐，避免 planner / designer 被底层编码细节刷屏 |
| `reference_roles` | 同技术栈跨界参考 | 仅输出 1 行能力轻索引（含 `hint` + `l1_entry`），随时按需拉取、绝不锁死 |
| `gate_first` | 0-Token 静态门禁优先 | 改代码/提审由 `pre-review-check` 先跑脚本；全绿省 Token，违规才精准指路 |

**规范角色与入口别名彻底分离**：
- `SKILL_TREE_METADATA` 的 `primary_roles` / `reference_roles` **只能使用 `skills/team-lead/references/runtime-profiles.yaml` 的精确规范角色名**（`team_lead`, `planner`, `arbitration`, `explorer`, `writer`, `code_reviewer`, `planner_reviewer`, `designer`, `fresh_eyes`, `pr_monitor`, `mechanical`, `research_primary`, `research_co`, `research_arbiter`）。
- CLI 入口别名仅在参数归一化阶段映射：`m2 -> planner`、`m3 -> planner`、`specialist -> explorer`、`tl/m1 -> team_lead`、`reviewer -> code_reviewer`、`scout -> explorer`。
- `skill_contract.py audit --all --strict` 严格校验 key 集合与 canonical skills 1:1 精确一致、5 个必需字段齐全且类型合法、且禁止非规范别名写入树元数据。
- 未知技术栈 fail-closed：未传 `--repo-dir` 时展示全量树视图；显式传入 `--repo-dir <dir>` 且探测不到已知技术栈时，仅保留通用（`stacks=()`）Skill，对栈专属 Skill 严格 fail-closed。

## 2. 常用 CLI 命令

```bash
# 查看 31 个 canonical skills 全景树（文本 / JSON）
python3 skills/howto/scripts/howto_flow.py --tree
python3 skills/howto/scripts/howto_flow.py --tree --json

# 按角色 + 目标仓库技术栈查看分层视图（primary / reference_index / gate_first / filtered_out）
python3 skills/howto/scripts/howto_flow.py --tree --role designer --repo-dir <repo_dir>

# 事前必复用清单按角色精简分层（不传 --role 时完全向后兼容；m2/m3 自动归一化为 planner）
python3 skills/howto/scripts/howto_flow.py --reuse-manifest "<task>" --role writer --repo-dir <repo_dir> --json
```

## 3. 跨 Surface 采纳率、Gate 命中与 RSI 遥测（Strict Zero-PII）

[`scripts/skill_adoption_log.py`](../scripts/skill_adoption_log.py) 默认以 `0600` 权限写入 `~/.local/state/workflow-hub/skill-adoption.jsonl`（opt-in 开关：`SKILL_ADOPTION_LOG_ENABLE=1`、`--log-adoption` 或 `SKILL_ADOPTION_LOG_PATH=<path>`；默认关闭，永不污染测试目录或仓库内文件）：

- **Strict Zero-PII**：`query_fingerprint` 仅当严格匹配 12 位小写 hex（`^[0-9a-f]{12}$`）才原样保留，其余任意输入一律 SHA-256 截断；`surface` / `role` / `stacks` / `skill` / `gate_script` / `source` 全部经白名单校验清洗。
- **端到端关联（`recommendation_id`）**：`howto_flow` / `m2-router` 产出 `rec-<12-hex>`，跨 Surface 运行时与 `swift_pre_review_audit.py`（`SKILL_ADOPTION_RECOMMENDATION_ID`）关联记录实际调用、跨界拉取与 0-Token Gate 拦截，供 `summarize` 精确统计采纳率、漏触发（`missed_triggers`）与过触发（`over_triggers`）。

```bash
python3 skills/howto/scripts/skill_adoption_log.py record-recommendation --surface m2-router --role designer --stacks swift,apple --primary-skills my-designer --reference-skills ios-concurrency-swiftui --query-fingerprint "<query_or_hex12>" --json
python3 skills/howto/scripts/skill_adoption_log.py record-usage --surface orca --role designer --skill ios-concurrency-swiftui --source reference_pull --recommendation-id rec-<12hex> --json
python3 skills/howto/scripts/skill_adoption_log.py record-gate --surface pre-review-check --role writer --skill ios-concurrency-swiftui --gate-script skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py --violations 2 --rule-ids CS-001,CS-003 --recommendation-id rec-<12hex> --json
python3 skills/howto/scripts/skill_adoption_log.py summarize --days 30 --include-all-canonical --json
```
