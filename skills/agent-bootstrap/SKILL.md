---
name: agent-bootstrap
description: "Self-mounting guide and canonical asset catalog for any new Agent or ADE (Cindy, Claude Code, Codex, Copilot, Cursor): 新客户端/Agent 挂载 ~/.agents、安装配置 Cindy/Copilot/Codex/Claude 接入模型网关与三层资产目录 (AGENT_PROFILE.md, skills, shared, vault; heal symlinks). Not for product implementation."
user-invocable: true
---

# Agent Bootstrap — Cross-Agent Canonical Hub (`~/.agents/`)

Use this skill when onboarding or verifying any Agent / ADE (`Cindy`, `Claude Code`, `Codex`, `Copilot CLI`, `Cursor`, etc.) so it mounts the canonical hub at `~/.agents/` and follows the **Three-Tier Asset Boundary** without duplicating skills or mixing personal vaults into public repos.

## When-to-Read L1 Drawer & Mandatory L2 CLI Routing

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| verify or mount `~/.agents/` hub | `SKILL.md` (`## Canonical Topology & Self-Mounting Protocol`) | `python3 skills/agent-bootstrap/scripts/bootstrap_hub.py verify --json` |
| heal host symlinks (`~/.agents`, `~/.copilot`, `~/.codex`, `~/.claude`) | `SKILL.md` (`## Host ADE Mounting Matrix`) | `python3 skills/agent-bootstrap/scripts/bootstrap_hub.py mount --json` |
| regression evaluation | `[eval-cases.json](references/eval-cases.json)` (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view) | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill agent-bootstrap --strict` |
| dual-Mac/VPN/Herdr recovery | [`dual-mac-connectivity-and-herdr-recovery.md`](references/dual-mac-connectivity-and-herdr-recovery.md) | use the bounded diagnostic loop in the reference |

## 1. Three-Tier Asset Boundary

| Tier | Canonical Location | Scope & Ownership | Routing Rule |
|---|---|---|---|
| **L1 · Public / Shared Engine** | `~/.agents/skills/` -> canonical `~/Development/user-skills/skills/*` plus valid external skills<br>`~/.agents/shared/` -> `~/Development/shared-{ci,design-system,swift-kits,telemetry}` | Pure skill contracts, methodologies, schemas (`taxonomy-v2.json`, `catalog.json`), shared kits/CI, and independently installed upstream skills. (`shared-design-tokens` is retired.) | Load by skill trigger; never store personal taste history or private vault notes inside `user-skills`. |
| **L2 · Project-Scoped Layer** | `<repo>/docs/`, `<repo>/handoff/`, `<repo>/tech-context.md`, `<repo>/AGENTS.md` | Project-specific design taste, UI contracts, and selection receipts traveling with the business repo's Git history. | **Repo-Local Project Taste overrides general defaults** for that project's surfaces and components. |
| **L3 · Personal Private Vault** | `~/.agents/vault/` -> `~/Development/Personal` (`LeePepe/personal-vault` private repo) | 5 categories: `taste/`, `materials/`, `knowledge/`, `tools/`, `archive/` (+ `scripts/`). | Read on demand by category; never preload all vault files into context. |

## 2. Canonical Topology (`~/.agents/`) & 5-Category Vault Map

- `~/.agents/AGENT_PROFILE.md` (`<50` lines): Global entry point loaded or linked by agents (`~/.claude/CLAUDE.md -> ~/.agents/AGENT_PROFILE.md`).
- `~/.agents/skills/<skill>`: 30 canonical symlinks pointing to `~/Development/user-skills/skills/<skill>`, plus valid independently installed external skill directories or symlinks (zero broken or stale local links).
- `~/.agents/shared/{shared-ci,shared-design-system,shared-swift-kits,shared-telemetry}`: 4 symlinks to `~/Development/shared-*`.
- `~/.agents/vault` -> `~/Development/Personal` (`LeePepe/personal-vault`):
  1. `taste/`: **Global** aesthetic principles (`global/taste-principles.md`, `global/typography-density.md`) and `inbox/` for unassigned selection receipts (`preview-selection*.json`).
  2. `materials/`: **Optional reference material library** (`materials/ui-vault/{desktop-macos,mobile-ios,web}.json` — 8D inspiration cards queried via `design_catalog.py --rag-query`, not mandatory rules).
  3. `knowledge/`: Personal knowledge cards (`concepts/`, `craft/`, `thoughts/`, `raw/`, `index.md`, `topic-ledger.json`, `nasm-24-syllabus.json`; compatibility symlink `knowledge-vault -> knowledge`).
  4. `tools/`: Stockpiled tool notes (`README.md`, `*.md`) and `repos-manifest.json` (recording remotes & SHAs of third-party repos cached at `~/Development/vendor-cache/collected-tools-repos/`; Mac mini: `bootstrap_hub.py` auto-links `~/Development/vendor-cache` to the external disk; compatibility symlink `collected-tools -> tools`).
  5. `archive/`: Text-only Goal handoff archive (`<project>/<goal-id>/{spec.md,design.md,ledger.md,preview-selection*.json}`) extracted via `scripts/archive_handoffs.py`.

Vendor repo roots resolve through `VENDOR_REPOS_DIR` / `EXT_REPOS_ROOT`, an existing manifest `vendor_cache_root`, the logical cache, an existing Mac mini SSD cache, then the legacy cache. Fresh machines default to `~/Development/vendor-cache/collected-tools-repos/`, never an unmounted external disk.

## 3. Host ADE Self-Mounting Matrix & Routing Precedence

1. **Inspect Host Config Directory**:
   - **Claude Code / Cindy**: Link `~/.claude/CLAUDE.md -> ~/.agents/AGENT_PROFILE.md` and `~/.claude/skills/<skill> -> ~/Development/user-skills/skills/<skill>`. New Cindy Buddies use `/m2-dispatcher` (`~/.agents/skills/m2-dispatcher/scripts/m2_receipt_watch.py`) for single-`spec.md` headless Herdr M1 dispatch and 0-Token `preRunHook` `receipt.md` follow-up.
   - **Copilot CLI**: Link `~/.copilot/skills/<skill> -> ~/Development/user-skills/skills/<skill>`.
   - **Codex CLI**: Link `~/.codex/skills/<skill> -> ~/Development/user-skills/skills/<skill>` (preserving `.system`).
   - **Any New Agent / ADE**: Point its skill discovery directory to `~/.agents/skills/` and its global profile to `~/.agents/AGENT_PROFILE.md`.
   - **External Skills**: Preserve valid external skill directories and symlinks with `SKILL.md`; mount heals broken links and stale targets inside `user-skills/skills/` without deleting unrelated upstream installations.
2. **Taste & Knowledge Precedence**:
   - **Step 1 (Repo-Local L2)**: Check `<repo>/AGENTS.md`, `<repo>/tech-context.md`, and active `design.md`/`spec.md` first.
   - **Step 2 (Global Taste L3)**: Read `~/.agents/vault/taste/global/` when designing or reviewing UI/UX.
   - **Step 3 (On-Demand Materials / Knowledge / Tools L3)**: Query `~/.agents/vault/materials/ui-vault` via `design-studio`, `~/.agents/vault/knowledge` via `knowledge-digest`, or `~/.agents/vault/tools` via `save-tool` (Hybrid RAG `<=12KB` stdout, strict `VaultIsolationError` across scopes).

## 4. Zero-PII & Role-Abstraction Iron Law

- **Zero Hardcoded PII**: Skills (`user-skills` and local `job skills`), prompts, scripts, and tests must NEVER hardcode real human names, corporate/account aliases, personal or colleague emails, or org-specific whitelists. Use only synthetic fixtures (`alice`, `bob`, `carol`, `alice_corp`, `bob_mgr`, `alice@corp.test`, `mgr@example.com`) in examples and tests.
- **Semantic Role/State Signals Only**: Routing, triage, and priority rules must operate strictly on semantic role/state predicates (`sender.role == "manager"` / `"skip_manager"`, `chat_type == "1:1_direct"`, `@current_user`, `auth_token_expired`, `ci_gate_blocked`).
- **Runtime Local Relationship Table**: Live identities map to roles at runtime via git-ignored `~/.local/state/wat-context/private-relations.json` (`0700` parent directory, `0600` file, graceful empty-set fallback when absent). `skill_contract.py audit --strict` enforces both local sensitive-term abstinence and non-example email hygiene.

```bash
python3 skills/agent-bootstrap/scripts/bootstrap_hub.py verify --json
python3 skills/agent-bootstrap/scripts/bootstrap_hub.py mount --json
```
