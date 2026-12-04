---
description: "Closed-loop HarnessOpt on a user-skills package: edit executable Python scripts & unit tests only (SKILL.md + references/*.md are denylist; route prose gaps to /skillopt-loop) with Round-0 User Briefing Gate, smoke tests, and ./scripts/verify."
agent: "agent"
argument-hint: "skill=<name> rounds=2"
tools: ['codebase', 'editFiles', 'runCommands']
---

Run **${input:rounds:2} rounds** of closed-loop **HarnessOpt** on **`skills/${input:skill}/`** inside an isolated Git worktree (for CLI / Claude Code / Codex hosts without `${input:...}` expansion, parse `skill=<name>` and `rounds=<N:-2>` from user arguments).

Treat **only executable Python scripts and unit tests** as the optimization target in this loop. Skill prose files (`skills/<skill>/SKILL.md` and `skills/<skill>/references/*.md`) and held-out eval drawers (`skills/<skill>/references/eval-cases.json`) are read-only context and live in the **Hard Denylist** — prose or routing gaps must be flagged as residuals and routed to [`/skillopt-loop`](./skillopt-loop.prompt.md).

```
round 0 (bootstrap — failure scan + <=3 decisions + Owner briefing gate):
    verify clean worktree   — refuse if unrelated dirty files exist
    git tag baseline        — harness-opt/<skill>/baseline
    failure trace scan      — cluster 3–5 concrete script/harness defects
                              (flag prose gaps as residuals for /skillopt-loop)
    design synthesis        — synthesize <=3 explicit code decisions
    *** USER BRIEFING ***   — print brief + PAUSE for Owner reply when interactive:
                              approve | approve with edits | skip <decision>
                              | redesign | abort.  NO patch before approval.
    apply bootstrap patch   — edit allowlist .py scripts & unit tests only
    hard diff guard         — auto-rollback if any denylist/prose file moved
    smoke unittest          — fast targeted unit tests -> commit + tag round-0-best

for r in 1..R:
    git tag round-${r}-before   — harness-opt/<skill>/round-${r}-before
    pick residual surface       — cli-surface | parser-regex | latency-cache | test-twin
    surgical .py + test patch   — allowlist only (+ positive & counter-case assertions)
    hard diff guard             — auto-reject, git reset --hard & git clean -fd if denylist touched
    smoke unittest              — fast fail before full repo suite
    full gate                   — ./scripts/verify + skill_contract.py audit --strict + eval
    decide: accept_new_best | accept | reject | flat  (git reset --hard + git clean -fd on reject/flat)
    one-row progress stream

final:
    restore best tag (git reset --hard + git clean -fd) -> ./scripts/verify -> delete local harness-opt/<skill>/* scratch tags
```

## Critical Invariants (Enforced Every Round)

| Invariant | Enforcement |
|---|---|
| **Allowlist only** | `git diff --no-renames --name-only` + `git diff --cached --no-renames --name-only` + untracked files `⊆ {skills/<skill>/scripts/**/*.py, skills/<skill>/tests/test_*.py, scripts/test_<skill>*.py, tests/test_<skill>*.py}` |
| **Skill Prose & Eval Denylist** | Auto-reject, `git reset --hard`, & `git clean -fd` if `skills/<skill>/SKILL.md`, `skills/<skill>/references/*.md`, `skills/<skill>/references/eval-cases.json`, or `skills/skill-contract/**` (unless `<skill>` is `skill-contract`) moves or is renamed |
| **Round-0 User Briefing Gate** | Cluster 3–5 concrete harness defects, synthesize `<=3` explicit code decisions, and pause for Owner approval when interactive before writing any patch |
| **RSI Zero-PII Anti-Overfitting** | Reject & auto-rollback (`git reset --hard && git clean -fd`) any candidate `.py` or test diff that hardcodes trace-harvested personal names, corporate aliases, or non-example emails (`private-relation-term`, `non-example-email`); use semantic roles (`current_user`, `manager`, `1:1_direct`) and synthetic fixtures (`alice`, `bob`, `mgr@example.com`) |
| **Smoke Before Full Gate** | Targeted `python3 -m unittest` loop propagates first failure (`SMOKE_RC != 0`) before running `./scripts/verify` + `skill_contract.py audit --strict` |
| **Script Size & Hygiene** | Keep `.py` scripts `<= 800` soft / `<= 1,000` hard lines, stdout `<= 20KB` (`--summary`), `<= 3`-line stderr on `exit=2`, and zero `ast-namespace-pollution` |

- **Allowlist** (editable):
  - `skills/<skill>/scripts/**/*.py`
  - `skills/<skill>/tests/test_*.py`
  - `scripts/test_<skill>*.py` and `tests/test_<skill>*.py`
- **Denylist** (never editable — auto-reject & rollback):
  - `skills/<skill>/SKILL.md` and `skills/<skill>/references/*.md` (route prose rule gaps as residuals to `/skillopt-loop`!)
  - `skills/<skill>/references/eval-cases.json`
  - `skills/skill-contract/**` (unless `<skill>` is `skill-contract`; even when `<skill>` is `skill-contract`, `SKILL.md`, `references/*.md`, and `references/eval-cases.json` remain strictly denylisted)

## Round 0 — Failure Scan, `<=3` Decisions & User Briefing Gate

### 0.1 Prereq check + git baseline
```bash
SKILL="${SKILL:-<skill>}"
ROUNDS="${ROUNDS:-2}"
r=0
ROUND_BEFORE_TAG="harness-opt/${SKILL}/baseline"
BEST_TAG="harness-opt/${SKILL}/baseline"
test -d "skills/${SKILL}" && test -f "skills/${SKILL}/SKILL.md"
test -z "$(git status --porcelain)" || { echo "Dirty worktree — aborting before tag/reset loop" >&2; exit 1; }
git tag -f "${ROUND_BEFORE_TAG}"
python3 skills/skill-contract/scripts/skill_contract.py audit --strict
```

### 0.2 Failure Trace Scan & Clustering (3–5 Concrete Defects)
Read `skills/${SKILL}/SKILL.md` as **read-only context**, then scan recent failure signals (`python3 skills/skill-retro/scripts/skill_retro.py probe --skill "${SKILL}" --fast --json`, `diagnose --skill "${SKILL}" --mode full --json`, `agent-retro` trajectories, or failing `pytest` / `unittest` output).

Cluster findings into **3–5 concrete script/harness defects**, such as:
1. **Over-strict regex / false-positive validator** (`exit=1` on valid syntax or unmasked comments/strings)
2. **CLI roadblock (`exit=2`) or `internal_doc_cli_drift`** (missing flag alias, raw traceback instead of `<=3`-line self-disclosing stderr)
3. **Slow subprocess timeout / latency sink** (`P50 >= 30s`, missing path-scoping, watermark cache, or bounded timeout)
4. **Brittle parser / ACI output bloat** (`stdout > 20KB` missing `--summary`, unhandled edge schema)
5. **Skill-content residuals (out of scope)** — prose/routing gaps that belong to [`/skillopt-loop`](./skillopt-loop.prompt.md)

### 0.3 Design Synthesis (`<=3` Explicit Code Decisions)
Walk four harness lenses inline — **(A) CLI & self-disclosing UX**, **(B) parser/regex precision**, **(C) latency/timeout/caching**, **(D) positive + counter-case unit tests** — and synthesize **at most 3 (`<=3`) explicit code decisions** (`Decision 1`, `Decision 2`, `Decision 3`), naming exact allowlist `.py` files, estimated diff size, and deferred `cluster_residuals`.

### 0.4 User Briefing & Approval Gate (HARD STOP When Interactive)

> **Do NOT apply any patch until Owner approves when running interactively.**

Print this concise Round-0 brief and **end your turn** without calling `editFiles`:

```
=== Round-0 HarnessOpt Brief (awaiting Owner approval) ===

Target skill: <skill>   Baseline: audit/verify=<status>
Observed failure clusters (3–5):
  • <cluster_1 (count)>: <one-line root cause in scripts/>
  • <cluster_2 (count)>: <one-line root cause in scripts/>
  • <cluster_3 (count)>: <one-line root cause in scripts/>

Proposed bootstrap (<=3 explicit code decisions):
  1. DECISION 1: <ADD | FIX | SKIP> — <allowlist file(s) + one-line behavior change>
  2. DECISION 2: <ADD | FIX | SKIP> — <allowlist file(s) + one-line behavior change>
  3. DECISION 3: <ADD | FIX | SKIP> — <allowlist file(s) + one-line behavior change>

Allowlist files to touch: <subset of skills/<skill>/scripts/**/*.py & test_<skill>*.py>
Deferred to Round 1+: <cluster_ids or "none">
Skill-content residuals (route to /skillopt-loop): <cluster_ids or "none">

Reply with one of:
  • approve | approve with edits | skip <decision> | redesign | abort
```

Handle the Owner's reply:
- `approve` -> proceed to 0.5 unchanged.
- `approve with edits` -> incorporate edits, restate the `<=3` decisions in one line each, then proceed to 0.5.
- `skip <decision>` -> drop that decision, keep remaining approved decisions, and proceed to 0.5.
- `redesign` -> re-run 0.3 synthesis with Owner's direction (without re-running expensive scans) and re-present 0.4.
- `abort` -> run `git reset --hard "harness-opt/${SKILL}/baseline" && git clean -fd`, confirm clean rollback (`test -z "$(git status --porcelain)"`), and stop.
*(Non-interactive M1 autonomous subagent note: only proceed past 0.4 without pausing when a locked `spec.md` / `briefs/*.md` `Mandate` already pre-approved the exact code decisions.)*

### 0.5 Apply Bootstrap Patch + Hard Diff Guard + Smoke Test
Apply the approved decisions across allowlist `.py` files with `r=0`, run the **Hard Diff Guard** (step 3 below, which unconditionally sets `ROUND_BEFORE_TAG="harness-opt/${SKILL}/baseline"` when `r=0` and runs `git reset --hard && git clean -fd` on any violation), run the **Fast Smoke Gate** (step 4.1 below; on failure, `git reset --hard "${ROUND_BEFORE_TAG}" && git clean -fd`), then stage verified `${CHANGED_FILES}`, commit, and advance `BEST_TAG="harness-opt/${SKILL}/round-0-best"` (`git tag -f "${BEST_TAG}"`) citing the approved decisions.

## Per-Round Procedure (`r` in `1..${input:rounds:2}`)

### 1. Tag the round's "before" state
```bash
ROUND_BEFORE_TAG="harness-opt/${SKILL}/round-${r}-before"
git tag -f "${ROUND_BEFORE_TAG}"
```

### 2. Pick 1 Residual Surface & Patch Allowlist Code + Tests
Pick one surface from `{cli-surface, parser-regex, latency-cache, test-twin}` addressing the top remaining `cluster_residuals` item (if the prior round was `flat` or `reject`, switch surfaces; if the cluster is prose-only, log `route -> /skillopt-loop` and pick the next code cluster). Include focused positive + counter-case unit tests for every behavior change using synthetic Zero-PII fixtures (`alice`, `bob`, `alice_corp`, `bob_mgr`, `alice@corp.test`, `mgr@example.com`) — never hardcode trace-harvested real names, aliases, or non-example emails.

### 3. Hard Diff Guard (Auto-Reject & Rollback on Violation)
Pass `--no-renames` on both unstaged and staged diffs so `git mv` from a denylisted file (`SKILL.md` / `references/*.md`) into `scripts/` cannot hide deletion of the denylisted source, and rebind `ROUND_BEFORE_TAG` unconditionally for the active round `r`:
```bash
if [ "${r:-0}" = "0" ]; then
  ROUND_BEFORE_TAG="harness-opt/${SKILL}/baseline"
else
  ROUND_BEFORE_TAG="harness-opt/${SKILL}/round-${r}-before"
fi
CHANGED_FILES="$( { git diff --no-renames --name-only; git diff --cached --no-renames --name-only; git ls-files --others --exclude-standard; } | sort -u )"
SKILL_US="${SKILL//-/_}"
ALLOWED_RE="^(skills/${SKILL}/scripts/.+\.py|skills/${SKILL}/tests/test_[^/]+\.py|scripts/test_(${SKILL}|${SKILL_US})[^/]*\.py|tests/test_(${SKILL}|${SKILL_US})[^/]*\.py)$"
if [ "${SKILL}" = "skill-contract" ]; then
  DENY_RE="^skills/[^/]+/(SKILL\.md|references/)"
else
  DENY_RE="^skills/[^/]+/(SKILL\.md|references/)|^skills/skill-contract/"
fi
DENY_HIT="$(printf '%s\n' "${CHANGED_FILES}" | grep -E "${DENY_RE}" || true)"
ALLOW_VIOLATION="$(printf '%s\n' "${CHANGED_FILES}" | grep -v '^$' | grep -v -E "${ALLOWED_RE}" || true)"
if [ -n "${DENY_HIT}" ] || [ -n "${ALLOW_VIOLATION}" ]; then
  echo "HARD DIFF GUARD REJECT: deny=[${DENY_HIT}] outside_allowlist=[${ALLOW_VIOLATION}]" >&2
  git reset --hard "${ROUND_BEFORE_TAG}"
  git clean -fd
  exit 1
fi
```

### 4. Smoke Unittest -> Full Verification Gate
1. **Fast Smoke Gate** (fail fast on the first `ImportError`, `SyntaxError`, or unit test failure; exits `0` cleanly when no test file exists yet):
   ```bash
   SKILL_US="${SKILL//-/_}"
   SMOKE_RC=0
   RAN_ANY=0
   SEEN_TESTS=" "
   for tf in scripts/test_${SKILL}*.py scripts/test_${SKILL_US}*.py tests/test_${SKILL}*.py tests/test_${SKILL_US}*.py "skills/${SKILL}"/tests/test_*.py; do
     if [ -f "$tf" ]; then
       case "${SEEN_TESTS}" in *" ${tf} "*) continue ;; esac
       SEEN_TESTS="${SEEN_TESTS}${tf} "
       RAN_ANY=1
       python3 -m unittest "$tf" || { SMOKE_RC=$?; break; }
     fi
   done
   [ "${SMOKE_RC}" -eq 0 ]
   ```
   On non-zero exit: run `git reset --hard "${ROUND_BEFORE_TAG}" && git clean -fd`, increment `regression_streak += 1`, and continue to next round.
2. **Full Repository & Contract Gate** (including Zero-PII `private-relations.json` & non-example email gate):
   ```bash
   ./scripts/verify && \
   python3 skills/skill-contract/scripts/skill_contract.py audit --strict --no-cache && \
   python3 skills/skill-contract/scripts/skill_contract.py eval --skill "${SKILL}" --strict
   ```

### 5. Gate Decision, Rollback & One-Row Progress

- **Pass + measurable defect fix / latency or roadblock reduction** -> `accept_new_best`: stage verified `${CHANGED_FILES}` only (`printf '%s\n' "${CHANGED_FILES}" | grep -v '^$' | while IFS= read -r f; do git add -- "$f"; done`), commit, and advance `BEST_TAG="harness-opt/${SKILL}/round-${r}-best"` (`git tag -f "${BEST_TAG}"`).
- **Any gate failure (including Zero-PII `private-relation-term` / `non-example-email`), new `script-lines` / `ast-namespace-pollution` / `internal_doc_cli_drift` regression, or no-op churn** -> `reject` / `flat` (rebinds `ROUND_BEFORE_TAG` unconditionally for active round `r` and removes both tracked edits and round-created untracked `.py` files):
  ```bash
  if [ "${r:-0}" = "0" ]; then
    ROUND_BEFORE_TAG="harness-opt/${SKILL}/baseline"
  else
    ROUND_BEFORE_TAG="harness-opt/${SKILL}/round-${r}-before"
  fi
  git reset --hard "${ROUND_BEFORE_TAG}" && git clean -fd
  ```
- Stream progress row: `r=<r> surface=<pick> diff=±<N>L/<F>f smoke=<ok|fail> verify=<ok|fail> audit=<ok|fail> action=<accept_new_best|reject|flat> best=<best_tag>`.

## Stopping Conditions & Post-Loop Cleanup

Stop after `${input:rounds:2}` rounds, `regression_streak >= 3`, `noop_streak >= 3`, empty `cluster_residuals`, or user cancel (on cancel/abort, run `git reset --hard "${BEST_TAG}" && git clean -fd`).
1. Restore best state (`git reset --hard "${BEST_TAG}" && git clean -fd`) and run final `./scripts/verify && python3 skills/skill-contract/scripts/skill_contract.py audit --strict`:
   ```bash
   git reset --hard "${BEST_TAG}" && git clean -fd
   ./scripts/verify && python3 skills/skill-contract/scripts/skill_contract.py audit --strict
   ```
2. Delete local scratch tags (`git tag -l "harness-opt/${SKILL}/*" | while IFS= read -r t; do [ -n "$t" ] && git tag -d "$t"; done`) before pushing, and list any `Skill-content residuals` routed to [`/skillopt-loop`](./skillopt-loop.prompt.md).
