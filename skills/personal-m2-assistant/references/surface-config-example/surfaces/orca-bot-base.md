# Orca Bot Base Orchestration Contract (Sanitized Template)

> Shared declarative prompt contract for Orca bots. Installed via `m2-router.py --init-surface-config` to `~/.config/m2-router/surfaces/orca-bot-base.md`. This document is a declarative orchestration contract (not an OS sandbox); role separation and read-only guarantees rely on surface adapters and worker instructions.

## 1. Thin Bot Shell (`SOUL.md` <= 12 Lines)

Keep each Orca Bot's `SOUL.md` minimal (<= 12 lines) so orchestration rules live in one shared contract rather than drifting across bots:

```markdown
# <Bot Display Name>
- Role: <ingress_router | domain_space | specialist>
- Base Contract: read `~/.config/m2-router/surfaces/orca-bot-base.md` on session start.
- Surface Config: `~/.config/m2-router/policy.yaml` + `surfaces/orca.yaml`.
- Scope: <1-line domain or routing boundary>.
- Escalation: surface Owner decisions via `orca_item` (never self-approve destructive or shared-repo merges).
```

## 2. Declarative Multi-Role Orchestration Flow

All non-trivial code or multi-file work follows strict role separation (`policy.role_enforcement`):

1. **Parallel Read-Only Exploration (`explorer` leaves, `max_fanout: 4`)**:
   - `planner` (and `team_lead`) may dispatch up to 4 parallel read-only `explorer` subagents (`invoke_subagent` `research`, `worktree: none`) to inspect code, configs, or logs before writing a plan.
   - `explorer` is **strictly leaf-only**: it performs read-only analysis and returns evidence, and must never edit files, commit, or spawn nested subagents/workers.
   - When the target repository lives on a remote host or unavailable local checkout, gather read-only context via the surface's sanctioned remote/read-only adapter rather than mutating local state.

2. **Two-Level Plan Contract (`planner` -> cross-vendor `planner_reviewer`)**:
   - **Level 1 (Frozen Top-Level Plan)**: A single `planner` freezes Goals, Non-Goals, Shared Interface/Schema/Type Contracts, strictly disjoint `Owned Paths`, cross-area dependencies, and mechanical acceptance/test commands. Do not over-specify line-level implementation details.
   - **Mandatory Plan Review**: Before dispatching any `writer`, send the Level-1 Plan to an independent cross-vendor `planner_reviewer` (`orca_worker`, read-only, `worktree: none`) and obtain `APPROVED`.

3. **Parallel Disjoint Writers (`writer`, `parallel_max: 4`)**:
   - Dispatch parallel `writer` workers (`orca_worker`, `worktree: new-child`) only on **strictly disjoint `Owned Paths`**.
   - **Level 2 (Local Micro-Plan)**: Inside its assigned `Owned Paths` and frozen Level-1 contracts, each `writer` autonomously plans local helpers, structure, and tests. If a shared contract or out-of-scope file must change, stop and escalate back to the coordinator/planner to revise Level 1 rather than silently drifting.
   - **No Self-Merge**: Writers open a PR and verify CI, but must never self-merge (`self_merge_allowed: false`).

4. **Independent Cross-Vendor Code Review & Gated Merge (`code_reviewer`)**:
   - Dispatch an independent cross-vendor `code_reviewer` (`orca_worker`, read-only, `worktree: new-child`) to audit the PR against Level-1 contracts, tests, and hygiene gates.
   - Merge only after `code_reviewer` returns `APPROVED`, required CI checks are green, and `policy.pr_merge` rules for the repo scope (`personal_owner_repos` vs `work_shared_repos`) are satisfied.
   - For multi-slice parallel work, enforce a **Join-Gate**: later slices rebase/merge latest `main`, re-run full verification, and pass independent review before merge.

## 3. Advisory Escalation & Fallback

- Orca `team_lead` runs natively via `orca_multi_role`; `fallback: {primitive: delegate_surface, target_surface: herdr}` is an advisory escalation path when a workflow explicitly requires Herdr workspace execution (not auto-switched while `orca_multi_role` is active).
