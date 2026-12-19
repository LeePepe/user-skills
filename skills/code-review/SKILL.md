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

<!-- SKILLOPT-SLEEP:LEARNED START -->
## Learned preferences & procedures

_This block is maintained by SkillOpt-Sleep. Edits here are proposed offline, validated against your past tasks, and adopted only after you approve them. Hand-edits outside this block are never touched._

- Diff hunk header or patch references a file path (including submodule, renamed, or deleted paths) -> verify the path exists in the target worktree via glob or discover_review_context.py output before calling view; if absent from the worktree, inspect the change via git diff or git show instead of calling view on a nonexistent path.
- OVERRIDE: Invoked to review a worktree and update an existing handoff report artifact (e.g., handoff/*.json) -> keep all repository source code strictly read-only (never edit, commit, test, lint, build, or merge source files), read the existing handoff report with view first, and update it using edit (never create on an existing file) only after validating findings via discover_review_context.py --validate-findings <json|->.
- Asked to inspect changed files in a worktree and update an existing handoff report artifact -> follow and state the exact four-step sequence: (1) run python3 skills/code-review/scripts/discover_review_context.py --repo <repo> [--base <ref> | --range <base>..<head>] and verify target paths exist before calling view; (2) read AGENTS/CLAUDE, touched layer CONTEXT.md/tech-context.md, changed files, and view the existing handoff report; (3) perform independent Spec and Standards review and validate findings via --validate-findings <json|->; (4) update the existing handoff report using edit (never create) without modifying source code.
<!-- SKILLOPT-SLEEP:LEARNED END -->
