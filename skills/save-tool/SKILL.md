---
name: save-tool
description: "Use when users share skills, tools, GitHub repositories, or links to save for later (收藏保存工具/仓库/链接、灵感猎手雷达与已收集工具检索), search/deduplicate collected-tools notes via Hybrid RAG, or run 灵感猎手 visual effect/icon/font repo radar with Zero Execution. Not for knowledge-vault concept cards or UI design."
user-invocable: true
---

# Save Tool

Turn a pasted message (a video script, tweet, list of links, or "check out these tools" dump) into durable, deduplicated notes under one stockpile folder, retrieve saved tools via Hybrid RAG, and run the daily visual effect / icon / font GitHub radar — while strictly maintaining **Zero Execution** (never installing, cloning, or running any collected tool).

## When-to-Read L1 Drawer & Mandatory L2 CLI Routing

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| search saved tools / dedupe | `SKILL.md` (`## Steps`) | `python3 skills/save-tool/scripts/tool_vault_search.py search --query "<tool/capability>" --json` |
| validate stockpile note/index | `SKILL.md` (`## Steps`) | `python3 skills/save-tool/scripts/tool_vault_search.py validate --json` |
| daily visual effect/icon/font radar | `SKILL.md` (`## Redlines & Boundaries`) | `python3 skills/save-tool/scripts/effect_repo_radar.py --date today --dry-run --json` |
| regression evaluation | `[eval-cases.json](references/eval-cases.json)` (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view) | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill save-tool --strict` |

## The Stockpile Folder

`${COLLECTED_TOOLS_DIR:-~/.agents/vault/tools}/` (`~/Development/Personal/tools/`, compatibility symlink `~/Development/Personal/collected-tools/`)

- `README.md` — the index table (`file | kind | one-line summary`) plus usage policy, and `repos-manifest.json` recording remotes & SHAs of third-party repos cached at `~/Development/vendor-cache/collected-tools-repos/` (Mac mini: `bootstrap_hub.py` auto-links `vendor-cache` to the external disk).
- One `.md` file per distinct tool/skill/repo (kebab-case filename), or one grouped `.md` file for a themed set of similar links.
- Memory holds at most one pointer note (`collected-tools-folder`), never one memory entry per tool.

## Steps

1. **Search & Dedupe First.** Before filing a new note or answering "do we already have a tool for X?", run Hybrid RAG over `collected-tools`:
   ```bash
   python3 skills/save-tool/scripts/tool_vault_search.py search --query "<tool/domain/capability>" --top-k 5 --json
   ```
   Also check `README.md` by repo URL or domain. If a matching topic file already exists, **append** to it rather than creating a duplicate.
2. **Extract.** Scan the pasted content for GitHub repos (`github.com/owner/repo`), websites/galleries/docs links, and named tools/skills (mark missing URLs as `unknown — needs lookup`), keeping the user's own surrounding description.
3. **Group.** Give each distinct tool/skill/repo its own `.md` file; group themed link sets (e.g., 8 gallery sites) into a single `.md` table.
4. **Light Enrich (Optional, Read-Only).** If a repo's purpose is unclear from the user's message, you may `WebFetch` its page once for a one-line summary. Skip if already clear.
5. **Write, Index & Validate.** Record what it is, canonical repo/link URL, form (`CLI / skill / plugin / website / library`), documented usage notes, and an empty `実際に使ったメモ` section; add or refresh one `collected-tools/README.md` row, then run `tool_vault_search.py validate --json` and resolve every finding.
6. **Report.** Summarize new vs. appended notes and unresolved links. Offer a next step if helpful, without acting on it unless explicitly asked.

## Redlines & Boundaries

- **Zero Execution (Hard Redline):** Save and index only. Never run `npm install`, `pip install`, `brew install`, `git clone`, `subprocess`, or execute any script inside `collected-tools/`.
- **Vault Isolation:** `tool_vault_search.py` queries `corpus_scope="collected-tools"` via `skill_runtime.hybrid_rag` (`<=12KB` stdout) and rejects cross-vault `design-studio` scopes with `VaultIsolationError`.
- **`灵感猎手` Daily Effect Radar Trial Boundary & Daily Learning Confluence:** `effect_repo_radar.py` queries GitHub REST metadata + READMEs across Apple Native motion, Web/3D micro-interactions, and open-source icon/font libraries (`stars:>=2`) under a mandatory Visual Media Gate (verified GIF/WebP, video, or non-badge screenshot + live demo), and read-only merges `<= 3` curated `04:15 CST daily-learning` topics/cards (`collect_daily_learning_items`, omitting the learning section under Zero-Filler Silence when `no_new_topic`). In Trial Mode it delivers ONLY to the dedicated Cindy Buddy `灵感猎手` (`bot_1796280000000_effectradar`, schedule `effect-radar-0530` at `05:30 CST`, `notify_desktop=0`) and `~/Library/Application Support/AIDash/jobs/effect-radar/` (`seen_repos` dedupe), never executing third-party code, polluting `每日秘书` (`jobs/daily-brief`), or auto-writing daily items into `Personal/tools/`.
- **Preserve User Context:** Retain the user's phrasing on why each item caught their eye.
