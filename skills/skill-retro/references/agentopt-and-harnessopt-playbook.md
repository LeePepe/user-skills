# AgentOpt (`skillopt-sleep`) & HarnessOpt Dual-Loop Playbook

> Mine real failure tasks read-only from local session logs via `skillopt-sleep`, then evolve prose (`SKILL.md` / `references/*.md`) and executable scripts (`scripts/**/*.py`) in strictly separated, reversible Git-tagged loops.

## 1. Local `skillopt-sleep` CLI & Anti-Castration Config

Binary: `~/.local/bin/skillopt-sleep` (installed via `uv tool install --python 3.12 git+https://github.com/microsoft/SkillOpt`).

- **Verified subcommands**: `harvest`, `dry-run`, `run`, `status`, `adopt`, `evalkit` (optional cron helpers: `schedule`, `unschedule` — never enable unattended cron without explicit Owner GO).
- **Verified core flags** (`harvest` / `dry-run` / `run` / `status` / `adopt`):
  `--project <dir>`, `--scope all|invoked`, `--source copilot_cli|claude|codex|pi|auto` (also `copilot`, `cursor`, `opencode`), `--backend mock|copilot|handoff` (also `claude`, `codex`, `cursor`, `pi`, `opencode`, `azure_openai`), `--pi-home <dir>`, `--max-sessions <N>`, `--max-tasks <N>`, `--lookback-hours <H>`, `--target-skill-path <SKILL.md>`, `--skill-root <dir>`, `--tasks-file <json>`, `--preferences "<rules>"`, `--progress`, `--output <json>` (`harvest`), `--json`.
- **Stage & A/B flags**: `adopt` accepts `--staging <dir>`, `--skill <name>`, `--all-skills`, `--legacy`; `evalkit` runs paired McNemar + bootstrap CI via `--manifest <path> --a <runA> [--b <runB> | --aa] --json`.

Conservative anti-castration defaults in `~/.skillopt-sleep/config.json`:

```json
{
  "gate_mode": "on",
  "gate_metric": "mixed",
  "gate_no_regression": true,
  "gate_edit_ablation": true,
  "multi_skill_fanout": true,
  "evolve_skill": true,
  "evolve_memory": true,
  "max_tokens_per_night": 120000
}
```

## 2. Five Locked Preferences & Bilingual Feedback Workflow

Apply these preferences to every harvest, dry-run, and run; classify each candidate as `work`, `single_repo`, or `general` before staging:

1. **Imperative Specification Style**: write every rule as `<Trigger/Condition> -> <Deterministic Action>` without slogans, rationale filler, or conversational prefixes.
2. **Technical Asset Preservation**: preserve CLI commands, `--flags`, exit codes, relative `skills/<name>/...` paths, and schema keys exactly.
3. **100% Zero-PII Role Abstraction**: never emit personal names, corporate aliases, absolute user-home paths, internal hostnames, or non-example emails; use semantic roles or RFC 2606 example fixtures.
4. **Private & Single-Repo Domain Isolation**: route work-specific workflows and private mappings to MBP local work skills or 0600 local state; route single-repository UI tokens, symbols, and paths to that repository's `AGENTS.md` or `tech-context.md`; promote only domain-agnostic cross-project rules to public shared skills.
5. **Progressive Disclosure & File Budgets**: keep L0 `SKILL.md` <=180 lines / 16KB (routing and core workflow only, description <=320 chars), sink detailed rules into L1 `references/*.md` (<=160 lines / 16KB), keep fenced code blocks <=25 lines and executable scripts <=800 lines soft / <=1000 lines hard, and apply One-In-One-Out replacement when a reference drawer is at capacity.
6. **Evidence-Backed Single Real Eval (No Mock Pairing)**: when a rule has real historical evidence and an executable CLI/snippet check, add 1 real eval case (`active_cases <= 15` with One-In-One-Out); do not fabricate synthetic mock positive/counter pairs or prose-echo tests.

Pass Chinese/English implicit correction filters when mining local logs, and **never** pass `--auto-adopt` or run `adopt` against an unreviewed main checkout:

```bash
export SKILLOPT_SLEEP_NEG_FEEDBACK="不对,重来,别阉割,还是老问题,假测试,漏了,错了,不要这样,回退"
export SKILLOPT_SLEEP_POS_FEEDBACK="好,可以,完美,通过,没问题,就这样"

~/.local/bin/skillopt-sleep harvest \
  --project "$HOME/Development/user-skills" \
  --source copilot_cli --scope all --max-sessions 30 \
  --output ./harvest-copilot.json --progress

SKILLOPT_SLEEP_HANDOFF_DIR=./handoff-stage ~/.local/bin/skillopt-sleep dry-run \
  --project "$HOME/Development/user-skills" \
  --skill-root "$HOME/Development/user-skills/skills" \
  --tasks-file ./harvest-copilot.json \
  --preferences "Imperative Specification Style: use <Trigger/Condition> -> <Deterministic Action> without slogans; Technical Asset Preservation: preserve CLI commands, --flags, exit codes, relative skills/<name>/... paths, and schema keys; 100% Zero-PII Role Abstraction: use semantic roles and RFC 2606 fixtures; Private & Single-Repo Domain Isolation: classify as work, single_repo, or general and keep work/private mappings local, repo-specific paths in AGENTS.md or tech-context.md, and only domain-agnostic rules in public shared skills; Progressive Disclosure & File Budgets: keep L0 SKILL.md <=180 lines / 16KB, L1 references/*.md <=160 lines / 16KB, fenced code blocks <=25 lines, scripts <=800 lines soft / <=1000 hard, and use One-In-One-Out replacement at capacity." \
  --backend handoff --max-tasks 4 --progress --json
```

Use `--backend mock` first to sanity-check `harvest -> mine -> replay -> consolidate -> gate` at zero token cost, then `--backend copilot` or `--backend handoff` (`PROMPTS.md` + `pending.json` inside `SKILLOPT_SLEEP_HANDOFF_DIR`; exits `3` while awaiting external completion) for bounded proposals. Always pass canonical `--skill-root "$HOME/Development/user-skills/skills"` (never symlinked `~/.agents/skills`, which `realpath` containment rejects) and pass all five locked preferences on `dry-run` / `run`; keep `work` and `single_repo` candidates local and mark only `general` candidates as public-promotable. Reject and auto-rollback any proposal failing `python3 skills/skill-contract/scripts/skill_contract.py audit --strict --no-cache`.

## 3. One-Command Read-Only Miner

Run Cindy envelope stripping, dual-source harvest, skill bucketing, Zero-PII review, and isolated staging in one command:

```bash
python3 skills/skill-retro/scripts/skillopt_mine.py run --sources pi,copilot_cli --backend mock --dry-run --json
```

Use `precheck --cindy-precheck` before the command; `run` without `--dry-run` stages accepted rules and advances the local watermark while preserving the live skill files.

## 4. Empirical Harvest Gotchas (Worktrees & Cindy `pi-agent-home`)

1. **Git Worktree `cwd` Mismatch -> Use `--scope all`**:
   Subagents and TLs execute inside `~/Development/worktrees/<wt>` or global bot `cwd` rather than `$HOME/Development/user-skills`. Project-scoped `harvest --project "$HOME/Development/user-skills"` on `claude`, `pi`, or cross-worktree `copilot_cli` sessions can therefore return `0` tasks; pass `--scope all` (bounded with `--max-sessions 30` or `--lookback-hours 168`) to capture worktree transcripts.
2. **Cindy `pi-agent-home` Per-File `*.jsonl` Symlink Adapter (`os.walk` `followlinks=False`)**:
   Cindy writes Pi logs flat to `$HOME/Library/Application Support/CindyGlobal/pi-agent-home/sessions/*.jsonl`, whereas `harvest_pi.py` walks `<pi_home>/agent/sessions/<slug>/*.jsonl` with `os.walk(..., followlinks=False)` (ignoring directory symlinks). Create a real `<slug>` directory with per-file `*.jsonl` symlinks and filter Cindy host markers:

```bash
ADAPTER_DIR="$HOME/.cache/skillopt-pi-adapter/agent/sessions/cindy"
mkdir -p "$ADAPTER_DIR"
ln -sfn "$HOME/Library/Application Support/CindyGlobal/pi-agent-home/sessions/"*.jsonl "$ADAPTER_DIR/"
SKILLOPT_SLEEP_AGENT_MARKERS="<cindy-extra-,[客户端说明],[Task delivery],[From Orca Lead],[系统]" \
  ~/.local/bin/skillopt-sleep harvest \
  --source pi --pi-home "$HOME/.cache/skillopt-pi-adapter" \
  --scope all --max-sessions 30 --output ./harvest-pi.json --progress
```

## 5. `/skillopt-loop` vs `/harnessopt-loop` Separation of Duties

Never co-mutate skill prose and executable scripts in the same optimization round; apples-to-apples attribution requires holding one surface fixed while gating the other in an isolated worktree:

| Dimension | [`/skillopt-loop`](../../../.github/prompts/skillopt-loop.prompt.md) (`skill=<name> rounds=3`) | [`/harnessopt-loop`](../../../.github/prompts/harnessopt-loop.prompt.md) (`skill=<name> rounds=2`) |
|---|---|---|
| **Allowlist** | `skills/<skill>/SKILL.md`, `skills/<skill>/references/*.md` (excluding `eval-cases.json`) | `skills/<skill>/scripts/**/*.py`, `skills/<skill>/tests/test_*.py`, `scripts/test_<skill>*.py`, `tests/test_<skill>*.py` |
| **Hard Denylist** | `skills/<skill>/scripts/**`, `skills/<skill>/references/eval-cases.json`, `skills/skill-contract/**` | `skills/<skill>/SKILL.md`, `skills/<skill>/references/*.md`, `skills/<skill>/references/eval-cases.json`, `skills/skill-contract/**` (unless `<skill>=skill-contract`) |
| **Core Guardrail** | **EmbodiSkill Anti-Castration**: `SKILL_DEFECT` (absent/wrong rule -> surgical edit) vs `EXECUTION_LAPSE` (rule exists -> forbid deleting/rewriting body rules) | **Round-0 User Briefing Gate**: cluster 3–5 concrete script defects, synthesize `<=3` explicit code decisions, pause for Owner `approve \| approve with edits \| skip <decision> \| redesign \| abort` |
| **Residual Handoff** | Route recurring `EXECUTION_LAPSE` / deterministic checks to `/harnessopt-loop` | Flag prose/trigger gaps as `Skill-content residuals` for `/skillopt-loop` |
| **Gate & Rollback** | `python3 skills/skill-contract/scripts/skill_contract.py audit --skill <skill> --strict --no-cache`, `audit --strict --no-cache` (Zero-PII lock), `eval --skill <skill> --strict`, `uptake-eval --skill <skill> --strict`; `git reset --hard skill-opt/<skill>/round-${r}-before && git clean -fd` | Fast smoke `unittest` -> `./scripts/verify` + `python3 skills/skill-contract/scripts/skill_contract.py audit --strict --no-cache` (Zero-PII lock) + `eval --skill <skill> --strict`; `git reset --hard harness-opt/<skill>/round-${r}-before && git clean -fd` |

Delete local `skill-opt/<skill>/*` and `harness-opt/<skill>/*` scratch tags (`git tag -d`) before pushing any branch or opening a PR.
