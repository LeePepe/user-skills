---
name: skill-retro
description: "3-stage Skill Progressive Self-Evolution: sub-second wide-probe script + Jev fast-thinking triage under 1 M2 into K (0..3) parallel per-skill M1 TL deep-reasoning investigations (each M1 TL runs Writer -> Reviewer only if needed) and rolls up receipts to 1 M2. Not for product crash telemetry or blog extraction."
---
# Skill Retro（三段式渐进式自演进：Fast Probe -> Jev Triage -> `1 M2 -> K (0..3) Parallel M1 TLs -> M2 Rollup`）

`skill-retro` runs a 3-stage loop so Owner never reads raw traces and agents never over-correct global rules from single-scene anecdotes:
1. **Stage 1 · Sub-Second Probe (`probe [--skill <name>] [--aspect <dim>] --fast`)**: Global or direct scans; optional `--falcon-db` adds zero-token Jev health signals.
2. **Stage 2 · Cheap Worker + Jev Triage (`--role explorer` / `--role mechanical` under `1 M2` + `triage [--skill <name>] [--pick-top 3 | --pick-one] --use-jev`)**: Run by **1 Cheap Probe Worker** (`worker` tier `mai-code-2-flash` / `gpt-5.6-luna` + `jev_client.py` `jev_decide`, `0` steering tokens) under **1 M2** with **ZERO Owner gate before fixing** and a **`0..3` Honest Upper Cap (`--pick-top 3` max, NEVER a forced quota)**: `K == 0` -> `HEALTHY_NO_ISSUES` (`0` M1 TLs); `K = 1..3` disjoint skills emit isolated M1 specs (`handoff/skill-retro-<skill>/spec.md`) + `m2_dispatch_plan`.
3. **Stage 3 · `1 M2 -> K (0..3) Parallel M1 TLs -> Rollup to Single M2` (`1 Skill = 1 Independent M1 TL`)**: Deep reasoning belongs to **M1**! **1 M2** spawns **`K` parallel M1 TLs** (`skill-retro-<sk>-goal-tl-r1` in `~/Development/worktrees/skill-retro-<sk>`). If healthy, **M1 TL writes `HEALTHY_NO_ISSUES` without spawning Writer or Reviewer**; if confirmed, M1 TL runs `Writer -> Reviewer` (filtering blind claims via `skill_retro.py verify-findings`), merges its PR, and rolls up receipts (`FIXED_AND_MERGED` | `HEALTHY_NO_ISSUES` | `CROSS_SKILL_RELAY`) via `skill_retro.py rollup` for `[Skill Retro YYYY-MM-DD]`.

## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| Stage 1 wide or single-skill probe | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py probe [--skill <name>] --fast --json` |
| Stage 2 Jev triage (`--pick-top 3` / `--pick-one`) | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py triage [--pick-top 3 \| --pick-one] --use-jev --emit-briefs ~/Development/handoff --json` |
| Cross-repo gate & slow `verify` self-driven loop (`repo-kit`) | `references/progressive-evolution-playbook.md` | `python3 skills/repo-kit/scripts/repo_gate_auditor.py loop-check --dev-root ~/Development --json` |
| Stage 3 emit `K` per-skill M1 specs | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py emit-briefs [--skill <name>] [--pick-top 3 \| --pick-one] --mode full --limit-sessions 60 --emit-briefs ~/Development/handoff --json` |
| Cross-skill Host->Guest relay | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py emit-relay --from <host> --to <guest> --requirement "<spec>" --emit-briefs ~/Development/handoff --json` |
| Blind-review Repro-Filter (`verify-findings`) | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py verify-findings --findings-json <file_or_inline> --json` |
| Decoupled Context Uptake check | `references/uptake_map.json` (Script-Only Data Drawer; query via L2 CLI) | `python3 skills/skill-retro/scripts/skill_retro.py uptake-check [--skill <name>] [--target-dir <dir>] --json` |
| Rollup `K` M1 receipts to single M2 | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py rollup --handoff-root ~/Development/handoff --json` |
| 100% handoff watermark / four quadrants | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py handoff-distill --json` |
| Positive discussion harvest & 30d instinct pool | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro_probe.py harvest-positive --dry-run --json` |
| Weekly declutter | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py weekly-declutter --dry-run --json` |
| Post-T0 efficacy / redundant prior ablation | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py effectiveness-audit --json` |
| `skillopt-sleep` & `/skillopt-loop` / `/harnessopt-loop` | [agentopt-and-harnessopt-playbook.md](references/agentopt-and-harnessopt-playbook.md) | `python3 skills/skill-contract/scripts/skill_contract.py audit --skill <name> --strict` |
| verification | `references/eval-cases.json` (Script-Only Regression Drawer; never view) | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill skill-retro --strict` |

Falcon `falcon-health`/`jev-health` report anomalies; probe/triage accept --falcon-db

## Role-Based Routing (Role-to-Stage Cost Split)

| Role | Single mandatory L1 drawer | Single mandatory L2 CLI |
|---|---|---|
| Role: Explorer / Mechanical (Stage 1+2 Cheap Probe Worker: `mai-code-2-flash` / `worker` tier + Jev) | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py triage --pick-top 3 --use-jev --emit-briefs ~/Development/handoff --json` |
| Role: M2-Dispatcher (`1 M2` Coordinator: Probe -> `0..3` M1 TLs -> Rollup) | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py rollup --handoff-root ~/Development/handoff --json` |
| Role: M1-TL (`1 M1 TL per skill`: Stage 3 Deep Reasoning in `worktrees/skill-retro-<name>`) | `references/progressive-evolution-playbook.md` | `python3 skills/skill-retro/scripts/skill_retro.py diagnose --skill <name> --mode full --json` |
| Role: Writer | `references/progressive-evolution-playbook.md` | `python3 skills/skill-contract/scripts/skill_contract.py audit --skill <name> --strict` |
| Role: Reviewer | `references/progressive-evolution-playbook.md` | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill <name> --strict` |

## The 6 Problem-Discovery Dimensions (`l0,l1,l2,l3,creative,eval`)

1. **`l0` · L0 Direction vs Healthy `R1->R2` Progressive Convergence (`S0`/`S1`)**: Separate true directional drift (`r3+` / `CHANGE_REQUEST`), trigger misses (domain edits without loading the skill), and L0 over-stuffing from **healthy `R1->R2` detail convergence (exempted from `priority_score`)**.
2. **`l1` · L1 Scenario-Aware Reference Metabolism & Progressive Disclosure Exemption (`S1`)**: Cross-check `references/*` hits vs `scenario_sessions`: **On-Demand Correction Drawers** (`progressive_catch_count`: healthy `exit=1 -> read -> pass`, unpenalized), **Wasted Cold-Start Pre-Reads (`wasted_preread_rate`: `>=3` drawers before script/edit or `0` action)**, **Hot Drawers**, **Unwired Drawers** (`domain_failures > 0`, `hits == 0`, no script pointer), and **Protected (`<5` sessions) vs True Deadwood (`>=5` sessions, `0` hits)**.
3. **`l2` · L2 Script Efficacy, S2 Reality Check, ACI Bloat (`>20KB`) & 4-Angle Speed (`S2`/`S3`)**: Classify **True Catchers (`fail->pass`)**, **Ceremonial Rubber-Stamps (`100% exit=0` with escapes)**, **Rigid Roadblocks (`exit=2` CLI friction)**, **S2 Internal Reality (`internal_doc_cli_drift` scanning `.md` + `scripts/**/*.py` literals vs `argparse` AST + `internal_broken_refs`)**, **ACI Output Bloat (`aci_output_bloat_count`: `>20KB`, capped `<=8KB` + `--summary`)**, **Cross-Repo Gate Drift (`RG-001..006`)**, and **Latency Sinks (`>180s` or `P50>=30s`)** across external wait, nested re-runs, `git diff` scoping, and DAG/watermark cache.
4. **`l3` · L3 Wild Pattern Soft Crystallization**: Detect manual shell probes (`>=5x`) under **3 Soft-Script Principles**: facts-only, self-disclosing error (`<=3` lines + `references/*.md`), and Hard Lock (`exit=1`) vs Soft Advisory (`exit=0`).
5. **`creative` · Cross-Session Creative & Product Spectrum**: Audit `preview-selection.json` stars/notes/rejections for **Variant Homogenization** and enforce **Tier 1 Universal Invariants** + **Tier 2 Persona Weighting** + **Tier 3 `2+1+1` Quota** (`2` persona + `1` cross-domain + `1` wildcard).
6. **`eval` · 3-Tier Eval, S4 Counter-Case Ratio (`>=25%`), Escape Gap & Receipt Grounding (`S4`)**: Audit **L1/L2/L3 Eval** coverage, `eval_counter_case_ratio` (`bad_snippet` / `negative_cmd`, `>=0.25`), `eval_escape_gap` (`domain_failures + skill_escapes >= 3` with `eval_case_weekly_delta == 0`), **Receipt-to-Trace Grounding** (`receipt_grounded` on `FIXED_AND_MERGED` `commit_sha`/`pr_url`), and **Fast (`N=1`) Dual Replay** vs **Slow (`N>=50`)**.

## 3-Layer Architecture Audit & Zero-Owner-Referee Flow (`verify-findings`)

- **Layer A/B (Soft AST, Package & Eval Hygiene -> Periodic `skill-retro` + `eval`)**: Surface `soft_quality_advisories` (`malformed-code-fence`, `ast-namespace-pollution`, `boilerplate-table-decay`, `vacuous-good-snippet`, `fake-prose-echo-test` / `prose_only_test_advisories` — all `soft_advisory_exit_0`) alongside `.py`/`.md` AST `internal_reality_check` and `>=25%` counter-case replay without blocking commits.
- **Layer C (`verify-findings` 3-Gate Repro-Filter)**: Gate 1 (`No Repro, No Fix`, `<=10s` `repro_cmd`) drops unreproduced claims (`FALSE_POSITIVE_UNREPRODUCED` -> `AUTO_DROP`); Gate 2 routes reproduced `contract_breach` -> **Class A `AUTO_FIX`**, `architecture_smell` -> **Class B `AUTO_DROP`**, and reproduced `tradeoff` -> **Class C `OWNER_DECISION_BRIEF`**.

## Scoped execution & historical distillation

Stage 1+2 emits `K=0..3` disjoint skill specs + `m2_dispatch_plan`; never force a quota or use `group/steering` for probes. Single M2 dispatches `skill-retro-<sk>-goal-tl-r1` into `worktrees/skill-retro-<sk>`. M1 runs partial `--aspects` or full 6D reasoning: healthy -> `HEALTHY_NO_ISSUES` without Writers; confirmed -> `Writer -> Reviewer`, PR merge, R10. Lock `skills/<sk>/**` + skill tests; uncoupled Guest changes become a Wave 2 `emit-relay`. Single M2 rolls up all receipts.

`handoff-distill` performs a **100% Layer-0 scan**, never sampling: Tier A design/architecture (including positive co-creation option matrices, explicit redlines/rulings, and converged contracts) outranks Tier B friction; Tier C smooth/empty is ready to archive (no file deletion). Domain filtering only limits `next_batch`; all goals retain watermarks. Four quadrants × seven loops: `experience` ③④, `skill` ①, `tool_shared` ②⑤, `harness` ①⑥⑦. `--write-ledger` writes the full ledger; stdout is bounded. `harvest-positive [--dry-run] [--distill]` incrementally scans Pi/Copilot/aidata/Tier-A handoffs into 30d `0600` `~/.local/state/skill-retro/candidate-instincts.jsonl` (`instincts list|prune|approve|reject`).

`effectiveness-audit` compares post-$T_0$ recurrence/pass rates and 30d rule hits. **Zero-Hint Blind Critique（一句盲测法）**: strong-model blind pass or zero-hit/zero-recurrence prose -> `PRUNE_REDUNDANT_PRIOR`; recurring prose failure -> `UPGRADE_TO_SCRIPT` (<10ms gate); proven drop -> `VERIFIED_EFFECTIVE`. Retain only non-obvious Delta; CLI verdicts never auto-delete rules.

## Runtime and execution guardrails

`diagnose` defaults to `--limit-sessions 60`; use `--deep-all` for historical scans. Generated `spec.md`/`briefs/*.md` embed redacted failing samples, `SKILL.md` ↔ argparse drift, and script paths so M1 never reverse-engineers the scorer. M1 TL must not read `skills/skill-retro/scripts/**` or pre-read target scripts before Writer dispatch; dispatch via `herdr-dispatch.sh --role writer` with an explicit coding model (never `group/steering`) and absolute paths, never `/tmp`.

See [progressive-evolution-playbook.md](references/progressive-evolution-playbook.md), [agentopt-and-harnessopt-playbook.md](references/agentopt-and-harnessopt-playbook.md), [uptake_map.json](references/uptake_map.json) (Script-Only Data Drawer), and [eval-cases.json](references/eval-cases.json) (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view).
