---
name: skill-contract
description: "Audit and evolve progressive disclosure skill package budgets and contracts (技能包契约审计与演进、eval-cases 评测抽屉 evaluate skill contract drawer 与四道防爆阀门) via SKILL.md, eval-cases.json, plugin.json, references/*.md, skill_contract.py, hygiene-facts, and Valve 1–4. Not for Xcode simulator builds."
allowed-tools: Read, Write, Edit, Bash
---

# skill-contract

Use this meta-skill to keep skill packages small, navigable, executable, and self-disclosing.

## Four valves

1. **Sink rules:** deterministic regex, AST, pixel, localization, and geometry gates belong in executable scripts.
2. **Eval drawers:** use [eval-cases.json](references/eval-cases.json); active cases have zero-token assertions and stay at `<=15`. This is a **Script-Only Regression Drawer**: run it through `skill_contract.py eval`; do not view the full JSON into LLM context.
3. **Budgets & version:** descriptions are `<=320` characters; every skill declares semver in `plugin.json`; L0/L1/code budgets are enforced. Markdown prose line width is not penalized; byte and structural line budgets are the gates.
4. **Metabolism:** One-In-One-Out is verified L1 replacement only; `sink-rule --kind mental-model --fact "<rule>"` defaults to incremental ADD. Write rules in calm, affirmative condition -> action specification style (`<condition/scope> -> <action/command/parameter>`). Explicit `--replace-row` locks hard technical assets (backticked CLI commands, flags, technical identifiers, and `scripts/` or `references/` paths; `preserves_existing_value == 1.0`) unless `--allow-replace-verified`, allowing natural-language wording tightening when all hard assets remain intact; Zero-PII always blocks. L0 overflow routes to an L1 drawer (`routed_to_drawer: true`).

The shared `scripts/skill_runtime/` package provides filesystem guards, bounded CLI output/redaction, Copilot trace pairing, and Git version grounding. Sibling skills may link it with a relative directory symlink; never fork its implementation.

**Zero-PII Role-Abstraction Contract:** Skills (`SKILL.md`, `references/**`, `scripts/**`, `tests/**`) must never hardcode real human names, corporate aliases, or non-example personal/colleague emails (`private-relation-term`, `non-example-email`). Express routing via semantic roles (`current_user`, `manager`, `skip_manager`, `1:1_direct`) resolved at runtime from git-ignored `0600` `~/.local/state/wat-context/private-relations.json` (`current_user`, `roles`, `layer0_rules`, graceful empty-set fallback when absent; env override `SKILL_CONTRACT_PRIVATE_RELATIONS_PATH`).

## CLI

```bash
python3 skills/skill-contract/scripts/skill_contract.py audit --all --strict
python3 skills/skill-contract/scripts/skill_contract.py eval --all --strict
python3 skills/skill-contract/scripts/skill_contract.py hygiene-facts --json
```

Use `hygiene-facts --skill <name>` for scoped facts, or `inspect-json --json-file <file> --key-path <path>` for bounded nested JSON inspection; add `--worktrees` for read-only Git worktree facts.

Falcon calibration & unattended loopback: `calibrate-jev`/`replay-jev --replay-json <json> [--inject-eval]` performs redacted deterministic replay; `auto-harvest-jev --all [--dry-run] --json` (or `sync-jev-stars --all --auto-harvest`) harvests Zero-PII golden positives and boundary counterexamples without manual stars and never evicts hand-authored cases; `enqueue-evolution --skill <name> [--from-roi-report <json>] --json` appends threshold-verified evolution candidates to `~/.local/state/skill-contract/evolution-queue.jsonl`. Zero-token RSI queue consumer loop: `precheck-evolution [--cindy-precheck] [--dry-run] --json` (`exit 0` actionable, `exit 2` idle), `claim-evolution [--max-items 3] [--lease-minutes 60] --json`, `complete-evolution --skill <sk> --outcome verifying_5_runs|healed|healthy_false_alarm --json`, and `list-evolution [--active-only] --json` (`requires_owner=true` locked strictly to `create_new_skill` / `retire_whole_skill`; all `in_skill_autonomous` fixes run autonomously).

`script-lines` caps new/refactored `.py`, `.sh`, and `.ts` files under `skills/*/scripts/**` at 1,000 lines; files over 800 lines receive `script-lines-soft` advisories, listed legacy monoliths are ratcheted by `script-monolith-growth`, and listed paths `<=800` lines emit `stale-legacy-cap`. Layer A/B soft hygiene emits `soft_advisory_exit_0` advisories (never failing `audit --strict`) for `malformed-code-fence`, `ast-namespace-pollution`, `boilerplate-table-decay`, `vacuous-good-snippet` (placeholder `good_snippet` without a Shared-Token Adversarial Twin), and `fake-prose-echo-test` (Markdown-only prose-echo eval cases without CLI/snippet execution), feeding periodic `skill-retro` + `eval` improvement. L0 `SKILL.md` and L1 Markdown drawers receive soft byte advisories above 12KB; machine/config drawers over 16KB are marked Script-Only Data Drawers. `hygiene-facts` and `audit` report soft advisories as `soft_advisory_exit_0`; only hard findings make strict audit fail.

Use `add-case --id auto` for a self-tested drawer case. Bare, flag-first, and unscoped `audit`/`eval` calls default to `--all`. Use `--repo`, `--root`, `--dir`, `--target-dir`, `--path`, `--skill`, `--skills`, `--drawer`, `--summary`, `--no-cache`, and `--json`. Read `references/valves-and-metabolism.md` after a valve failure; run the Script-Only Regression Drawer with `skill_contract.py eval` and do not view the full JSON. Keep deep procedures in references and deterministic gates in scripts.
