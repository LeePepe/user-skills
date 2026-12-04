---
description: "Closed-loop SkillOpt on a user-skills package: edit prose allowlist only (SKILL.md + references/*.md; scripts & eval-cases.json are denylist) with EmbodiSkill SKILL_DEFECT vs EXECUTION_LAPSE anti-castration guard and skill_contract.py strict gates."
agent: "agent"
argument-hint: "skill=<name> rounds=3"
tools: ['codebase', 'editFiles', 'runCommands']
---

Run **${input:rounds:3} rounds** of closed-loop **SkillOpt** on **`skills/${input:skill}/`** inside an isolated Git worktree (for CLI / Claude Code / Codex hosts without `${input:...}` expansion, parse `skill=<name>` and `rounds=<N:-3>` from user arguments).

Treat **only the skill prose surface** (`SKILL.md` and Markdown L1 drawers) as editable in this loop. Executable scripts (`skills/<skill>/scripts/**`), regression drawers (`skills/<skill>/references/eval-cases.json`), and the contract engine (`skills/skill-contract/**`) live in the **Hard Denylist** — script or parser defects must be routed as residuals to [`/harnessopt-loop`](./harnessopt-loop.prompt.md).

```
round 0 (baseline in isolated worktree):
    verify clean worktree   — refuse if unrelated dirty files exist
    git tag baseline        — skill-opt/<skill>/baseline & round-0-best
    baseline contract gate  — audit + eval + uptake-eval + Valve byte/line snapshot

for r in 1..R:
    git tag round-${r}-before   — skill-opt/<skill>/round-${r}-before
    inspect failure signal      — skill_retro.py probe/diagnose or mined skillopt-sleep tasks
    anti-castration triage      — classify each cluster: SKILL_DEFECT vs EXECUTION_LAPSE
    surgical prose patch        — edit allowlist Markdown only (SKILL_DEFECT clusters only)
    hard diff guard             — auto-rollback if any denylist or non-allowlist file moved
    contract + uptake gates     — skill_contract.py audit + eval + uptake-eval + Valve budgets
    decide: accept_new_best | accept | reject | flat  (git reset --hard on reject/flat)
    one-row progress stream

final:
    restore best tag -> ./scripts/verify -> delete local skill-opt/<skill>/* scratch tags
```

## Critical Invariants (Enforced Every Round)

| Invariant | Enforcement |
|---|---|
| **Allowlist only** | `git diff --name-only` + untracked files `⊆ {skills/<skill>/SKILL.md, skills/<skill>/references/*.md}` |
| **Hard Denylist** | Reject & `git reset --hard` immediately if `skills/<skill>/scripts/**`, `skills/<skill>/references/eval-cases.json`, any `*.json`/`*.yaml` data drawer, or `skills/skill-contract/**` is touched |
| **EmbodiSkill Anti-Castration** | Mandatory `SKILL_DEFECT` vs `EXECUTION_LAPSE` test before every edit; never delete or rewrite existing valid body rules on `EXECUTION_LAPSE` |
| **Strict Zero-Regression Gate** | `skill_contract.py audit`, `eval`, `uptake-eval`, and Valve line/byte budgets must all exit `0` with zero new soft advisories |
| **Local-Only Scratch Tags** | Reversible rollback via `git reset --hard skill-opt/<skill>/round-${r}-before`; strip local scratch tags (`git tag -d`) before pushing |

- **Allowlist** (editable):
  - `skills/<skill>/SKILL.md`
  - `skills/<skill>/references/*.md` (explicitly **excluding** `eval-cases.json`)
- **Denylist** (never editable — auto-reject & rollback):
  - `skills/<skill>/scripts/**` (route executable script/CLI defects to `/harnessopt-loop`)
  - `skills/<skill>/references/eval-cases.json` (never weaken held-out eval assertions to pass a gate)
  - `skills/skill-contract/**`

## EmbodiSkill Anti-Castration Rule (`SKILL_DEFECT` vs `EXECUTION_LAPSE`)

Before touching any line in `skills/<skill>/SKILL.md` or `skills/<skill>/references/*.md`, classify every candidate failure cluster with `SkillOpt`'s discrimination test:

> **"If a rule already exists in `SKILL.md` (or its linked `references/*.md`) that prevents the failure, classify as `EXECUTION_LAPSE` — do NOT delete or rewrite existing body rules."**

1. **`SKILL_DEFECT`** (rule is **absent, wrong, or materially underspecified**):
   - Authorized for a **surgical allowlist edit** (`SKILL.md` routing/trigger row or a focused L1 section in `references/*.md`).
   - Preserve One-In-One-Out budget discipline: tighten verbose wording only where redundant; never delete distinct operational invariants.
2. **`EXECUTION_LAPSE`** (a correct rule **already exists**, and the executor ignored or skipped it):
   - **FORBID deleting, weakening, or rewriting existing body rules.**
   - **When unsure, default to `EXECUTION_LAPSE`.**
   - Either keep prose untouched and route recurring deterministic lapses (`>=2` occurrences) as `[HARNESS_RESIDUAL]` to [`/harnessopt-loop`](./harnessopt-loop.prompt.md) (to crystallize a `<10ms` script gate), or append at most a compact 1-line disambiguating example/pointer without altering existing rules.

## Setup (Round 0 — Baseline in Isolated Worktree)

1. **Verify clean isolated worktree & bind parameters**:
   ```bash
   SKILL="${SKILL:-<skill>}"
   ROUNDS="${ROUNDS:-3}"
   test -d "skills/${SKILL}" && test -f "skills/${SKILL}/SKILL.md"
   test -z "$(git status --porcelain)" || { echo "Dirty worktree — aborting before tag/reset loop" >&2; exit 1; }
   git tag -f "skill-opt/${SKILL}/baseline"
   git tag -f "skill-opt/${SKILL}/round-0-best"
   ```

2. **Record baseline contract, eval, uptake, and Valve metrics**:
   ```bash
   python3 skills/skill-contract/scripts/skill_contract.py audit --skill "${SKILL}" --strict --no-cache
   python3 skills/skill-contract/scripts/skill_contract.py eval --skill "${SKILL}" --strict
   python3 skills/skill-contract/scripts/skill_contract.py uptake-eval --skill "${SKILL}" --strict
   wc -l -c "skills/${SKILL}/SKILL.md" "skills/${SKILL}"/references/*.md 2>/dev/null || true
   ```
   Pin `baseline_advisories`, `baseline_uptake_rate`, `baseline_l0_bytes`, `best_round = 0`, `best_tag = skill-opt/${SKILL}/round-0-best`, `noop_streak = 0`, and `regression_streak = 0`.

## Per-Round Procedure (`r` in `1..${input:rounds:3}`)

### 1. Tag the round's starting state
```bash
git tag -f "skill-opt/${SKILL}/round-${r}-before"
```

### 2. Diagnose & classify (`SKILL_DEFECT` vs `EXECUTION_LAPSE`)
Inspect the latest failure evidence from `python3 skills/skill-retro/scripts/skill_retro.py probe --skill "${SKILL}" --fast --json` (or `diagnose --skill "${SKILL}" --mode full --json` / reviewed `~/.local/bin/skillopt-sleep harvest` tasks):
- Print a compact classification table listing each cluster, its verdict (`SKILL_DEFECT` vs `EXECUTION_LAPSE`), and whether it routes to prose (`allowlist`) or `/harnessopt-loop`.
- If **zero** `SKILL_DEFECT` clusters remain, stop early rather than churning healthy prose.
- Apply the smallest surgical patch to `skills/${SKILL}/SKILL.md` and/or `skills/${SKILL}/references/*.md` via `editFiles` (Ensure any newly added `references/*.md` is linked from `SKILL.md` so `orphan-reference` stays zero).

### 3. Hard Diff Guard (Auto-Rollback on Violation)
Run **before** any evaluation gate:
```bash
CHANGED_FILES="$( { git diff --name-only; git diff --cached --name-only; git ls-files --others --exclude-standard; } | sort -u )"
ALLOWED_RE="^skills/${SKILL}/(SKILL\.md|references/[^/]+\.md)$"
DENY_RE="^skills/[^/]+/scripts/|^skills/[^/]+/references/eval-cases\.json$|^skills/skill-contract/"

DENY_HIT="$(printf '%s\n' "${CHANGED_FILES}" | grep -E "${DENY_RE}" || true)"
ALLOW_VIOLATION="$(printf '%s\n' "${CHANGED_FILES}" | grep -v '^$' | grep -v -E "${ALLOWED_RE}" || true)"

if [ -n "${DENY_HIT}" ] || [ -n "${ALLOW_VIOLATION}" ]; then
  echo "HARD DIFF GUARD REJECT: deny=[${DENY_HIT}] outside_allowlist=[${ALLOW_VIOLATION}]" >&2
  git reset --hard "skill-opt/${SKILL}/round-${r}-before"
  git clean -fd -- "skills/${SKILL}"
fi
```
If triggered: increment `regression_streak += 1`, log `action=reject(diff-guard)`, and advance to the next round.

### 4. Contract, Eval, Uptake & Valve Budget Gate
Run the exact `skill_contract.py` verification triad plus S2 CLI reality check:
```bash
python3 skills/skill-contract/scripts/skill_contract.py audit --skill "${SKILL}" --strict --no-cache && \
python3 skills/skill-contract/scripts/skill_contract.py eval --skill "${SKILL}" --strict && \
python3 skills/skill-contract/scripts/skill_contract.py uptake-eval --skill "${SKILL}" --strict && \
python3 skills/skill-retro/scripts/skill_retro.py probe --skill "${SKILL}" --fast --json
```
Verify Valve budgets on touched Markdown files:
- `SKILL.md`: `<= 180` lines (`<= 130` for design skills) and `<= 12,288` bytes when covered by `MODEL_SURFACE_BYTE_BUDGETS` / `l0-bytes-soft` (zero new `l0-bytes-soft` or `l1-bytes-soft` advisories).
- Each `references/*.md`: `<= 160` lines, `< 16,384` bytes (`<= 12,288` soft target), every fenced code block `<= 25` lines, zero single-line triple-backtick fences (`malformed-code-fence`), and `internal_doc_cli_drift == 0`.

### 5. Gate Decision & Reversible Rollback

| Condition | Action | Git Side Effect |
|---|---|---|
| Gate exit `!= 0`, new advisory/CLI drift, or rule castration detected | **reject** | `git reset --hard "skill-opt/${SKILL}/round-${r}-before"` (`regression_streak += 1`) |
| Gate exit `0` AND resolves a verified `SKILL_DEFECT` (or improves `uptake_rate` / shrinks drift) without regressions | **accept_new_best** | `git add "skills/${SKILL}/SKILL.md" "skills/${SKILL}"/references/*.md && git commit -m "skill-opt(${SKILL}) r${r}: <defect summary>"` + `git tag -f "skill-opt/${SKILL}/round-${r}-best"` |
| Gate exit `0` with cosmetic-only churn (`0` defect delta) | **flat** | `git reset --hard "skill-opt/${SKILL}/round-${r}-before"` (`noop_streak += 1`; avoid history noise) |

### 6. One-Row Progress Stream
```
r=<r>  defects=<D>  lapses_held=<L>  diff=±<N>L  audit=<ok|fail>  eval=<ok|fail>  uptake=<ok|fail>  l0_bytes=<B>  action=<accept_new_best|reject|flat>  best=<best_tag>
```

## Stopping Conditions & Post-Loop Cleanup

Stop when `${input:rounds:3}` rounds finish, `regression_streak >= 3`, `noop_streak >= 3`, zero `SKILL_DEFECT` clusters remain, or the user cancels.

1. **Restore best round & run repository gate**:
   ```bash
   git reset --hard "${BEST_TAG}"
   ./scripts/verify
   ```
   (If `./scripts/verify` or release hygiene requires bumping `skills/${SKILL}/.claude-plugin/plugin.json` patch semver after all prose rounds settle, perform that single manifest version bump in a dedicated post-loop finalize commit.)
2. **Delete local scratch tags before pushing** (keep tags strictly local; never push `skill-opt/*` tags to `origin`):
   ```bash
   git tag -l "skill-opt/${SKILL}/*" | while IFS= read -r t; do
     [ -n "$t" ] && git tag -d "$t"
   done
   ```
3. **Report summary table + `/harnessopt-loop` residuals**: list accepted prose commits, preserved `EXECUTION_LAPSE` rules, and any script/CLI residuals handed off to [`/harnessopt-loop`](./harnessopt-loop.prompt.md).
