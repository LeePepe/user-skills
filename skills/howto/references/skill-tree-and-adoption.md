# 弹性 Skill 挂载树、角色亲和分层与采纳率遥测

## 1. 三档弹性亲和原则（有结构，但不挂死）

所有 31 个 canonical skills 在 [`scripts/skill_tree.py`](../scripts/skill_tree.py) 声明唯一主干挂点（`attach_to`）、适用栈（`stacks`）、角色分层（`primary_roles` / `reference_roles`）与触发模式（`trigger_mode`）：

| 层级 | 作用 | 行为 |
|---|---|---|
| `primary_roles` | 角色默认必带（1–3 项） | 完整推荐，避免 M2 / designer 被底层编码细节刷屏 |
| `reference_roles` | 同技术栈跨界参考 | 仅输出 1 行能力轻索引（含 `hint` + `l1_entry`），随时按需拉取、绝不锁死 |
| `gate_first` | 0-Token 静态门禁优先 | 改代码/提审由 `pre-review-check` 先跑脚本；全绿省 Token，违规才精准指路 |

权威角色名唯一事实源为 `skills/team-lead/references/runtime-profiles.yaml`，外加入口别名 `m3` / `m2` / `specialist`；`skill_contract.py audit --all --strict` 会静态校验覆盖率、合法分支与合法角色名。

## 2. 常用 CLI 命令

```bash
# 查看 31 个 canonical skills 全景树（文本 / JSON）
python3 skills/howto/scripts/howto_flow.py --tree
python3 skills/howto/scripts/howto_flow.py --tree --json

# 按角色 + 目标仓库技术栈查看分层视图（primary / reference_index / gate_first / filtered_out）
python3 skills/howto/scripts/howto_flow.py --tree --role designer --repo-dir <repo_dir>

# 事前必复用清单按角色精简分层（不传 --role 时完全向后兼容）
python3 skills/howto/scripts/howto_flow.py --reuse-manifest "<task>" --role writer --repo-dir <repo_dir> --json
```

## 3. 跨 Surface 采纳率与 RSI 遥测（Zero-PII）

[`scripts/skill_adoption_log.py`](../scripts/skill_adoption_log.py) 默认以 `0600` 权限写入 `~/.local/state/workflow-hub/skill-adoption.jsonl`（可用 `SKILL_ADOPTION_LOG_PATH` 覆盖隔离；绝不写入原始 query 文本或 PII，只记录 12 位 SHA-256 指纹）：

```bash
# 统计近 30 天各 Skill 推荐次数、实际使用次数、采纳率、跨界拉取与 0-Token Gate 拦截
python3 skills/howto/scripts/skill_adoption_log.py summarize --days 30 --json
python3 skills/howto/scripts/skill_adoption_log.py summarize --days 30 --include-all-canonical
```
