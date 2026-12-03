# Progressive Self-Evolution Playbook (`Probe -> Jev Triage -> Scoped 6D Deep Reasoning`)

> Runtime friction and healthy `R1 -> R2` convergence are progressive disclosure, not automatic rule failures. L0 holds direction; L2 gates disclose L1 details on demand. Owner is Judge, not Detective.

## 1. Three-Stage Execution Architecture (`1 M2 -> 1 Cheap Probe Worker -> K (0..3) Parallel M1 TLs -> Rollup`)

| Stage | Command / Engine | Role & Cost Tier | Output & Routing Contract |
|---|---|---|---|
| **Stage 1 · Fast Probe** | `skill_retro.py probe [--skill <sk>] [--aspect <dim>] --fast --json` | `0` Token · `< 1s` script | **Global Sweep** (all skills) or **Direct Single-Skill (`--skill <sk>`)** (millisecond scoped probe). |
| **Stage 2 · Cheap Worker + Jev Triage (`1 M2`)** | `skill_retro.py triage [--skill <sk>] [--pick-top 3 \| --pick-one] [--use-jev] [--emit-briefs <dir>] --json` | **1 Cheap Worker (`--role explorer` / `--role mechanical`, `worker` tier `mai-code-2-flash` / `gpt-5.6-luna` + Jev `timeout=1.5s`) — NEVER `group/steering`!** | Picks `K` (`0..3` honest cap) disjoint skills: `K=0` -> `HEALTHY_NO_ISSUES` (`0` M1 TLs); `K=1..3` -> writes `K` M1 Goal specs (`<dir>/skill-retro-<sk>/spec.md`) + `m2_dispatch_plan`. |
| **Stage 3 · Parallel M1 TLs -> Rollup** | `skill_retro.py emit-briefs --mode full --emit-briefs <dir> --json` + `skill_retro.py rollup` | **1 M1-TL per Skill**, `K=1..3`, `skill-retro-<sk>-goal-tl-r1` | M1 deep-reasons in `worktrees/skill-retro-<sk>`: benign -> `HEALTHY_NO_ISSUES` receipt (0 Writers); fix -> `Writer -> Reviewer`, PR merge, R10, single M2 rollup. |

### Jev decision & deterministic fallback
`jev_decide`: `route_mode=skip|partial|full`, `noul=0..1`. Above .70 confirms; below .30 skips. Offline/.30...70 fallback: CLI `exit=2`/rubber-stamp/slow -> partial `l2`; unwired drawer + script friction -> partial `l1,l2`; >=5 manual probes -> partial `l3`; homogenization or >=3 triggered aspects -> full six dimensions.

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

### 2.1 Three-Condition `Outcome Delta` Matrix (`TK08`)
`uptake-check` queries decoupled `references/uptake_map.json`: `skill_map` maps skills to atomic checks; engagement gating excludes untouched domains. States: `passed`, `failed`, `not_applicable`, `unavailable`. Compare `skills_unavailable` (bare), `skills_available_unmentioned` (autonomous discovery), `skills_available_mentioned` (forced load). `Outcome Delta = skill_evaluator_pct - baseline_evaluator_pct`. **Routing Failure** (`unmentioned == unavailable < mentioned`) -> fix L0 triggers. **Skill-Body Failure** (`mentioned <= unavailable`, or low `uptake_rate`) -> deepen L2 gates/L1 guidance.

---

## 3. Fast Flywheel Scope Triage (3 Questions) & Dual-Case Replay

Before single-session feedback modifies a skill or script, answer:
1. **Objective global bug or CLI `exit=2` roadblock?** -> Fix global script/alias and add **Positive + Counter-Case Replay**.
2. **Scenario/persona-specific requirement (e.g., "make this dense cockpit compact")?** -> **NEVER mutate global defaults!** Encode as a **scenario-conditioned branch** (`density == "compact"`), replaying **Positive Case** + **Counter-Case**.
3. **Ambiguous evidence (`<3` occurrences, subjective anecdote)?** -> Fix local project code only and hold in `observation_pool` until `>=3` sessions confirm.

---

## 4. Cross-Skill Relay & Multi-Skill Parallel Locks (`--pick-top 3`)

- **Host/Guest Relay Protocol**: Focus on **1 Host Skill** (`skills/<host>/**` + `scripts/test_<host>_*.py`). If a **Guest Skill** is implicated: (1) **Weak Coupling**: add adapters/aliases in Host Skill; (2) **Wave 2 Relay**: run `skill_retro.py emit-relay --from <host> --to <guest> --requirement "..." --emit-briefs <handoff_dir>` (`cross_skill_relays`); (3) **Tightly Coupled (`--coupled-with <guest>`)**: lock both skills into one worktree/task.
- **Parallel Anti-Collision Locks (`0..3` Honest Cap)**: No Owner gate before fixing; `K=0` or benign M1 finding -> `HEALTHY_NO_ISSUES`, no Writers/Reviewers. (1) Disjoint `skills/<skill>/**` + skill tests only, never shared root files. (2) Exclude active worktree/`in_progress` ledger leases. (3) Wave 1 runs `0..3` disjoint M1 TLs; Wave 2 relays follow Wave 1 merges.

---

## 5. Full handoff watermarks & post-$T_0$ effectiveness

`python3 skills/skill-retro/scripts/skill_retro.py handoff-distill --handoff-root ~/Development/handoff --domain us --batch-size 20 --write-ledger ./handoff-watermarks.json --json`

- **100% Layer-0 coverage, no sampling**: `total_dirs` counts all immediate goal directories except dot/underscore-prefixed non-goals (e.g. `_watch`). Classify every goal; unreadable evidence fails closed. Friction needs one witness; quadrants union all spec/design/ledger/brief/receipt Markdown. `scanned_total == total_dirs` even with `--domain`.
- **A > B > C**: A = `design.md`, >=3 Markdown briefs, or ADR/architecture headings in spec/briefs. B = ledger/receipt event tokens (`REVIEW_FAIL`, `HOT_APPEND`, `RULING`, `BLOCKED`, `FAIL`, `FIX`, etc.); explicit zero counters do not count. A retains friction signals. C = smooth/empty. `tier_counts` exposes `tier_a/b/c` and descriptive aliases.
- A/B -> `tier_ab_queued`; C -> `tier_c_ready_to_archive` (`tier_c_archived` summary alias means eligible, **not moved/deleted**). Reusing `--write-ledger` reloads existing `distilled` entries; mark completed goal entries there after deep reading. Rescans still classify every goal.
- Domain = prefix before first hyphen. `--domain` filters only `next_batch` (A first, stable name order; default batch=20). Without it, batch across domains.
- **4 quadrants × 7 loops**, multi-label candidates: `experience` ③④ (design/product/cognition); `skill` ① (skills/references/workflows); `tool_shared` ②⑤ (`shared-*`, Falcon/Jev); `harness` ①⑥⑦ (scripts/verify/repo-kit, model routing, QA). Unlabelled rulings default to experience. Counts cover every A/B goal; stdout lists show at most 3 per quadrant. `--write-ledger` persists every per-goal watermark; stdout ledger is a preview. Paths are redacted.

`python3 skills/skill-retro/scripts/skill_retro.py effectiveness-audit --watermark-json ./rule-watermarks.json --json`

Input: array or `{"rules":[...]}`, inline JSON or file. Rules require `rule_id`, `skill`, optional `t0`, `recurrence_rate_before/after`, `pass_rate_before/after` (finite 0..1), `hit_count_30d` (integer >=0). Booleans `base_model_blind_pass`/`is_prose_prior` default false. Omit input for a representative baseline, not measured production evidence. Compare equivalent pre/post-$T_0$ windows. Verdict precedence:
1. `PRUNE_REDUNDANT_PRIOR`: **Zero-Hint Blind Critique（一句盲测法）** passes without hints, OR zero hits/zero post-recurrence for a prose prior. Recommend deleting redundant prose to save tokens; retain only non-obvious Delta.
2. `UPGRADE_TO_SCRIPT`: post-recurrence >= pre-recurrence and >0; upgrade ineffective prose to a **<10ms deterministic Python gate** with counter-case replay.
3. `VERIFIED_EFFECTIVE`: recurrence fell AND (hits >0 OR pass rate maintained/improved); keep.
4. Else `INCONCLUSIVE_OBSERVE`; no unjustified deletion/efficacy claim. Results give reasons/actions, never automatic mutations.

---

## 6. Three-Layer Architecture Audit & Repro-Filter (`verify-findings`)

1. **Layer A · Static AST & Package Hygiene (`soft_advisory_exit_0`)**: Surface `soft_quality_advisories` (`malformed-code-fence`, `ast-namespace-pollution`, `boilerplate-table-decay`) alongside `internal_reality_check`.
2. **Layer B · Adversarial Twin & Anti-Fake-Test Loop**: Keep `eval_counter_case_ratio >= 0.25`, fail closed (`exit=2`, `<=3` stderr lines) on bad CLI inputs, and surface `vacuous-good-snippet` + `fake-prose-echo-test` (`prose_only_test_advisories`) as `soft_advisory_exit_0`.
3. **Layer C · Automated Repro-Filter (`skill_retro.py verify-findings --findings-json <file_or_inline> --json`)**:
   - **Gate 1 (`No Repro, No Fix`)**: Run `repro_cmd` / `repro_check` (`<=10s` `--timeout`); non-reproducing findings (`exit=0`, missing cmd, `126/127`, timeout) become `FALSE_POSITIVE_UNREPRODUCED` (`action: "AUTO_DROP"` in `dropped_findings`).
   - **Gate 2 (`Class A / B / C Triage`)**: **Class A** (`contract_breach` + reproduced) -> `"AUTO_FIX"` (`confirmed_auto_fix`); **Class B** (`architecture_smell` / subjective) -> `"AUTO_DROP"` (`dropped_findings`); **Class C** (`tradeoff` + reproduced) -> `"OWNER_DECISION_BRIEF"` (`owner_tradeoffs`).
