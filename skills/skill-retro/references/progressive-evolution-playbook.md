# Progressive Self-Evolution Playbook (`Probe -> Jev Triage -> Scoped 6D Deep Reasoning`)

> Core Philosophy: Treat runtime friction and `R1 -> R2` convergence as **runtime progressive disclosure**. Keep `SKILL.md` focused on direction and hard redlines; rely on L2 scripts and L1 drawers to disclose details on demand. Owner acts as **Judge**, never **Detective**.

## 1. Three-Stage Execution Architecture (`1 M2 -> 1 Cheap Probe Worker -> K (0..3) Parallel M1 TLs -> Rollup`)

| Stage | Command / Engine | Role & Cost Tier | Output & Routing Contract |
|---|---|---|---|
| **Stage 1 · Fast Probe** | `skill_retro.py probe [--skill <sk>] [--aspect <dim>] --fast --json` | `0` Token · `< 1s` script | **Global Sweep** (all skills) or **Direct Single-Skill (`--skill <sk>`)** (millisecond scoped probe). |
| **Stage 2 · Cheap Worker + Jev Triage (`1 M2`)** | `skill_retro.py triage [--skill <sk>] [--pick-top 3 \| --pick-one] [--use-jev] [--emit-briefs <dir>] --json` | **1 Cheap Worker (`--role explorer` / `--role mechanical`, `worker` tier `mai-code-2-flash` / `gpt-5.6-luna` + Jev `timeout=1.5s`) — NEVER `group/steering`!** | Picks `K` (`0..3` honest cap) disjoint skills: `K=0` -> `HEALTHY_NO_ISSUES` (`0` M1 TLs); `K=1..3` -> writes `K` M1 Goal specs (`<dir>/skill-retro-<sk>/spec.md`) + `m2_dispatch_plan`. |
| **Stage 3 · `1 M2 -> K Parallel M1 TLs -> Rollup`** | `skill_retro.py emit-briefs [--skill <sk>] [--pick-top 3 \| --pick-one] --mode full\|partial [--aspects ...] --emit-briefs <dir> --json` + `skill_retro.py rollup` | **`1 M1-TL per Skill` (`K=1..3` `skill-retro-<sk>-goal-tl-r1`) -> (`Writer -> Reviewer` if needed) -> Rollup to `1 M2`** | Deep reasoning runs in **M1** (`~/Development/worktrees/skill-retro-<sk>`): benign signal -> `HEALTHY_NO_ISSUES` receipt (`0` Writers); real issue -> `Writer -> Reviewer` + PR merge + `skill_retro.py rollup`. |

### Stage 2 Jev Decision & Deterministic Fallback Rules
- `jev_decide` inputs: `route_mode` (`skip` | `partial` | `full`) and `noul` (`[0.0, 1.0]`). `noul > 0.70` confirms action; `< 0.30` forces `skip`; `0.30..0.70` or offline Jev uses deterministic fallback:
  - Only CLI `exit=2`, rubber-stamp, or slow script -> `partial` (`--aspects l2`)
  - Unwired drawer (`exit=1` without reading ref) + script friction -> `partial` (`--aspects l1,l2`)
  - Repeated manual shell probes (`>=5x`) -> `partial` (`--aspects l3`)
  - Variant homogenization or `>=3` aspects triggered -> `full` (`--aspects l0,l1,l2,l3,creative,eval`).

---

## 2. Six Problem-Discovery Dimensions (`l0, l1, l2, l3, creative, eval`)

| Aspect | Dimension | Diagnostic Signal (Multi-Angle Cross-Check) | Mandatory Evolution Action |
|---|---|---|---|
| **`l0`** | **Dim 1 · L0 Direction vs Convergence (`S0`/`S1`)** | Separate **true directional drift** (`r3+` failures, `CHANGE_REQUEST`) and **trigger misses** (`_DOMAIN_HINTS` edits without loading skill) from **healthy `R1 -> R2` convergence (exempted from `priority_score`)**; detect **0-action loads** and L0 bloat (`>140` lines). | Tune `SKILL.md` frontmatter trigger keywords or top routing table only on true drift/miss; never bloat L0 to force R1 perfection on edge cases. |
| **`l1`** | **Dim 2 · L1 Reference Metabolism (`S1`)** | Cross-check `references/*.md` hits against `scenario_sessions`: **On-Demand Correction (`progressive_catch_count`)** (`exit=1 -> read drawer/edit -> exit=0`, exempted), **Wasted Pre-Read (`wasted_preread_rate`)** (`>=3` cold-start drawers before action), **Hot Drawer** (`hit_rate >= 60%`, `>=3` sessions), **Unwired Drawer** (`domain_failures > 0`, `hits == 0`, unlinked in scripts), and **Protected Low-Frequency (`<5` sessions) vs True Deadwood (`>=5` sessions, `0` hits)**. | Preserve on-demand correction drawers; penalize cold-start pre-reads; sink hot-drawer commands into scripts; wire **Self-Disclosing Error** stderr pointers (`<=3` lines + `skills/<sk>/references/<doc>.md`); never delete 0-hit drawers when `scenario_sessions < 5`. |
| **`l2`** | **Dim 3 · L2 Script Efficacy, S2 Reality, ACI Bloat & Speed (`S2`/`S3`)** | Classify: (1) **True Catcher** (`fail -> pass`), (2) **Ceremonial Rubber-Stamp** (`100% exit=0` while Reviewer catches `skill_escapes`), (3) **Rigid Roadblock** (`exit=2` arg friction), (4) **S2 Internal Reality Check** (`internal_reality_check`: Python `ast` `argparse` vs `.md` & script string literals `internal_doc_cli_drift` + `internal_broken_refs`), (5) **ACI Output Bloat (`aci_output_bloat_count`)** (`>20KB`), (6) **Latency Sink (`>180s` or `P50 >= 30s`)** & **Cross-Repo Gate Drift** (`RG-001..006`). | Soften `exit=2` roadblocks & fix `internal_doc_cli_drift` / `internal_broken_refs`; add `--summary` (`<=20KB`); deepen rubber-stamp checks; apply **4-Angle Speedup** (`angle_a_path_scoped`, `angle_b_watermark_cache`, `angle_c_parallel_dag`, `angle_d_tiered_fast_fail`). |
| **`l3`** | **Dim 4 · L3 Wild Pattern Crystallization** | Scan cross-session bash history for repeated manual probes (`>=5x` `python3 -c`, `sqlite3`, `jq`, `git`, `sips`) and recurring review feedback. | Crystallize under **3 Soft-Script Principles**: (1) objective facts only, (2) self-disclosing pointers to `references/*.md`, (3) **Hard Lock (`exit=1`)** vs **Soft Advisory (`exit=0`)**. |
| **`creative`** | **Dim 5 · Creative & Product Spectrum** | Inspect `preview-selection.json` stars, rejections, notes, and variant titles across sessions to detect **Variant Homogenization / Collapse**. | Enforce **3-Tier Creative Spectrum**: Tier 1 Universal Invariants, Tier 2 Product Persona Weighting, Tier 3 Controlled Exploration (`2+1+1` Quota). |
| **`eval`** | **Dim 6 · 3-Tier Eval, S4 Counter-Case, Escape Gap, Grounding & `Outcome Delta` (`S4`)** | Audit L1/L2/L3 Evals, `eval_counter_case_ratio >= 0.25`, `eval_escape_gap` (`domain_failures + skill_escapes >= 3` while `eval_case_weekly_delta == 0`), **Receipt-to-Trace Grounding** (`receipt_grounded`, `grounding_issues`), and **Trigger -> Context Uptake -> Outcome Delta** (`uptake-check` / `uptake_map.json`). | Maintain `>=25%` counter-cases; verify `FIXED_AND_MERGED` M1 receipts carry valid `commit_sha`/`pr_url` (`UNGROUNDED_RECEIPT` if fabricated); diagnose routing vs skill-body failures via the **3-Condition `Outcome Delta` Matrix**. |

### 2.1 Three-Condition `Outcome Delta` Matrix & Decoupled `uptake_map.json` (`TK08`)
- **Decoupled `skill_map` + 4-State Engagement Gating (`references/uptake_map.json`)**: `skill_map` is the sole `skill_id -> [check_id, ...]` mapping, decoupled from atomic `path_exists`/`path_absent`, lexical (`text_any`/`text_absent`), and `python_ast` checkers (including React Native / cross-platform UI anti-patterns `rn_no_dimensions_get` banning `Dimensions.get(` and `rn_no_legacy_safe_area_view` banning `SafeAreaView` from `react-native`). Each check returns 4-state status (`passed`, `failed`, `not_applicable`, `unavailable`), gating negative checks via `engagement_glob` / `engagement_any` so untouched domains do not inflate `uptake_rate = passed / total`.
- **Three-Condition Controlled Harness Matrix (`Outcome Delta = skill_evaluator_pct - baseline_evaluator_pct`)**:
  1. `skills_unavailable`: bare baseline with skills removed (`expected_skills = []`).
  2. `skills_available_unmentioned`: skills mounted in workspace without prompt hints (measures autonomous trigger recall/precision + auto-discovery outcome).
  3. `skills_available_mentioned`: skill explicitly named in prompt (measures upper-bound ceiling when triggered).
  - **Diagnostic Interpretation**: **Routing Failure (`available_unmentioned == unavailable < mentioned`)** means the skill body works when forced, but agents fail to discover it -> fix L0 `SKILL.md` description/trigger keywords; **Skill-Body Failure (`mentioned <= unavailable`)** means even when loaded, the skill fails to improve `build_success` or evaluator score (or `uptake_rate` is low) -> sink deterministic gates into L2 scripts and sharpen L1 drawers.

---

## 3. Fast Flywheel Scope Triage (3 Questions) & Dual-Case Replay

Before single-session feedback modifies a skill or script, answer:
1. **Objective global bug or CLI `exit=2` roadblock?** -> Fix global script/alias and add **Positive + Counter-Case Replay**.
2. **Scenario/persona-specific requirement (e.g., "make this dense cockpit compact")?** -> **NEVER mutate global defaults!** Encode as a **scenario-conditioned branch** (`density == "compact"`), replaying **Positive Case** + **Counter-Case**.
3. **Ambiguous evidence (`<3` occurrences, subjective anecdote)?** -> Fix local project code only and hold in `observation_pool` until `>=3` sessions confirm.

---

## 4. Cross-Skill Relay & Multi-Skill Parallel Locks (`--pick-top 3`)

- **Host/Guest Relay Protocol**: Focus on **1 Host Skill** (`skills/<host>/**` + `scripts/test_<host>_*.py`). If a **Guest Skill** is implicated: (1) **Weak Coupling**: add adapters/aliases in Host Skill; (2) **Wave 2 Relay**: run `skill_retro.py emit-relay --from <host> --to <guest> --requirement "..." --emit-briefs <handoff_dir>` (`cross_skill_relays`); (3) **Tightly Coupled (`--coupled-with <guest>`)**: lock both skills into one worktree/task.
- **Parallel Anti-Collision Locks (`0..3` Honest Cap)**:
  - **Zero Owner Gate & Honest Zero-Issue Rule**: No Owner gate before fixing; `K=0` -> `status="HEALTHY_NO_ISSUES"` (`0` M1 TLs); benign M1 TL finding -> `HEALTHY_NO_ISSUES` receipt (`0` Writers/Reviewers).
  - **Lock 1 (Disjoint Owned-Paths)**: Edit only `skills/<skill>/**` and `scripts/test_<skill>_*.py` — never shared root files (`README.md`, `AGENTS.md`, `.claude-plugin/marketplace.json`).
  - **Lock 2 (Active Lease Exclusion)**: Exclude skills leased in active `~/Development/worktrees/*` or `in_progress` `ledger.md`.
  - **Lock 3 (Wave Scheduling)**: Wave 1 runs `0..3` disjoint M1 TLs in parallel; Wave 2 runs `cross_skill_relays` after Wave 1 merges.

---

## 5. `1 M2 -> 1 Probe Worker -> K (0..3) Parallel M1 TLs -> Rollup`

- **`1 M2` + `1 Cheap Probe Worker`**: Spawns 1 `explorer`/`mechanical` worker (`worker` tier + `jev_decide`, `0` steering tokens) for Stage 1+2 (`probe --fast` -> `triage --pick-top 3 --use-jev --emit-briefs ~/Development/handoff`), writing `K` (`0..3`) isolated M1 specs + `m2_dispatch_plan`.
- **`K` Parallel `M1-TL` Slots (`K = 1..3`)**: Single M2 dispatches `K` M1 TLs (`herdr-dispatch.sh --new-workspace --role team_lead --name skill-retro-<sk>-goal-tl-r1 --kind claude --cwd ~/Development/user-skills`) in `~/Development/worktrees/skill-retro-<sk>`. Healthy -> `receipts/m1-tl-receipt.json` (`status="HEALTHY_NO_ISSUES"`, `writers_spawned=0`); confirmed issue -> `Writer -> Reviewer` + `feedback_guard.py pre-review-check` + `./scripts/verify` + PR merge (`status="FIXED_AND_MERGED"` or `"CROSS_SKILL_RELAY"`).
- **Single M2 Rollup**: `python3 skills/skill-retro/scripts/skill_retro.py rollup --handoff-root ~/Development/handoff --json` aggregates all `K` receipts into the daily `[Skill Retro YYYY-MM-DD]` summary.

---

## 6. Three-Layer Architecture Audit & Repro-Filter (`verify-findings`)

1. **Layer A · Static AST & Package Hygiene (`soft_advisory_exit_0`)**: Surface `soft_quality_advisories` (`malformed-code-fence`, `ast-namespace-pollution`, `boilerplate-table-decay`) alongside `internal_reality_check`.
2. **Layer B · Adversarial Twin & Anti-Fake-Test Loop**: Keep `eval_counter_case_ratio >= 0.25`, fail closed (`exit=2`, `<=3` stderr lines) on bad CLI inputs, and surface `vacuous-good-snippet` + `fake-prose-echo-test` (`prose_only_test_advisories`) as `soft_advisory_exit_0`.
3. **Layer C · Automated Repro-Filter (`skill_retro.py verify-findings --findings-json <file_or_inline> --json`)**:
   - **Gate 1 (`No Repro, No Fix`)**: Run `repro_cmd` / `repro_check` (`<=10s` `--timeout`); non-reproducing findings (`exit=0`, missing cmd, `126/127`, timeout) become `FALSE_POSITIVE_UNREPRODUCED` (`action: "AUTO_DROP"` in `dropped_findings`).
   - **Gate 2 (`Class A / B / C Triage`)**: **Class A** (`contract_breach` + reproduced) -> `"AUTO_FIX"` (`confirmed_auto_fix`); **Class B** (`architecture_smell` / subjective) -> `"AUTO_DROP"` (`dropped_findings`); **Class C** (`tradeoff` + reproduced) -> `"OWNER_DECISION_BRIEF"` (`owner_tradeoffs`).
