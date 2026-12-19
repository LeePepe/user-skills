---
name: code-review
description: "Review a branch, PR, worktree, or handoff against repository standards and feature intent (代码审查、PR/分支双轴检视与缺陷审查; independent two-axis review with cited findings, Visual Traceback [IMPL_BUG]/[SPEC_GAP]). Not for editing code."
---

# Code Review

Read-only two-axis review of one exact change surface. Pin the diff, gather repository-owned context, and report Spec and Standards findings separately.

## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| changed-surface discovery & context routing | `references/review-rubric.md` | `python3 skills/code-review/scripts/discover_review_context.py --repo <repo> [--base <ref> \| --range <base>..<head>]` |
| packet prompts & UI Visual Traceback | `references/reviewer-prompts.md` | `python3 skills/code-review/scripts/discover_review_context.py --flow-map` |
| findings validation & verdict mapping | `references/output-contract.md` | `python3 skills/code-review/scripts/discover_review_context.py --validate-findings <json\|->` |
| review smells | `references/review-smells.json` | `python3 skills/code-review/scripts/discover_review_context.py --register-smell` |

## Role-Based Routing

| Role | Single mandatory L1 drawer | Single mandatory L2 CLI |
|---|---|---|
| Designer | `references/reviewer-prompts.md` | `discover_review_context.py --flow-map` |
| Writer | `references/output-contract.md` | `discover_review_context.py --repo <repo> --committed-only` |
| Reviewer | `references/review-rubric.md` | `discover_review_context.py --repo <repo> --base <ref>` |
| M1-TL | `references/eval-cases.md` | `skill_contract.py eval --skill code-review --strict` |

## Review contract

1. Run discovery (`--base <ref>`, `--range <base>..<head>`, or `--empty-ok`). Empty review surfaces exit with domain code `1` (or fall back to `HEAD~1` when `HEAD == base_ref` without `--strict-non-empty`).
   - Use `--summary` / `--compact` for a 4KB preview (or `--max-bytes <N>`); use `--full` (`--no-truncate` / `--verbose`) only when full payload detail is required.
   - Batch independent worktrees with repeatable `--repo` or `--repos p1,p2`; pass `--diff-file <path>` for scoped inspection.
   - The bounded payload reports `diff_bytes` and `large_diff`; do not run the unbounded `diff_command` when `large_diff` is true.
2. Read AGENTS/CLAUDE, constitution, active Spec Kit artifacts, and only touched layer `CONTEXT.md` / `tech-context.md` leaves (both JSON and YAML frontmatter).
3. Build one Spec packet, one Standards packet per changed layer, and an explicit unmapped packet when needed.
4. Review intent and standards independently; validate findings JSON and compute verdict via `--validate-findings`.
5. For UI diffs, run `shared-ci` design checks against `design.md` and load `my-designer` only for Visual Traceback. Classify findings `[IMPL_BUG]` or `[SPEC_GAP]`.
6. For `.swift` diffs (iOS/macOS), require `ios-concurrency-swiftui`, `ios-architecture-testing`, and `ios-debugging-performance` 0-token auditors (`audit_concurrency_swiftui.py`, `audit_arch_testing.py`, `audit_debug_perf_release.py` — auto-run via `feedback_guard.py pre-review-check`) to clear blocking `CS-*` / `AT-*` / `DP-*` findings.

Review is content-only: do not edit, commit, test, lint, build, or merge. Every changed file belongs to exactly one packet.

Regression coverage lives in [eval-cases.json](references/eval-cases.json) (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view).
