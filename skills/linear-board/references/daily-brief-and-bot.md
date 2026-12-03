# Daily Brief & @bot Bridge (L1)

Daily Brief runs at 06:00 CST; its secretary section uses yesterday's full-day window and today's 00:00–06:00 CST job and learning window.

## Daily Brief contract

`daily-brief.py` is offline-first and uses the canonical `team-lead` Linear client. `--dry-run` never refreshes credentials or mutates files, Linear, Herdr, or the router. `--verify-markdown PATH| -` is a deterministic sink and must run before credentials, network, collection, or Jev.

L2 compatibility lane: `daily-brief.py`, `backlog_groomer.py`, `email-action-pipeline.py`, `linear-bot-bridge.py`, and `root_tracker.py` all accept `--summary` (fast offline bounded payload), `--max-bytes`, `--full`, `--limit/--head`, and compatibility aliases `--dir`/`--handoff-dir`/`--handoff-root`. Invalid CLI usage must remain self-disclosing in `<=3` stderr lines with `Fix:` and `Reference:`.

The first line is `<!-- GTT-LINEAR-DEDUP:daily-brief-YYYY-MM-DD -->`. The first section is `## 🎯 今日 Todo（直接勾 `[x]` 或评论 `@bot 1, 2`）`. The heading is retained for compatibility; on Daily Learn/Daily Brief, an Owner top-level comment such as `1, 2`, `执行 1`, or `都做` also works without `@bot`. Work projects (`Work Business`, `Bing`, `Workplace`, `WebIQ`, `Sapphire`, `FlightBook`, `china-backport`, `devsync`) and container issues (`[Epic]`, `[Root]`, `[M2-Sync]`) are excluded from personal Todos unless exempted by a verified `GTT-EMAIL-ACTION:v1` marker; `[Goal] <slug>:` prefixes and unclosed parentheses are stripped cleanly before truncation. Nonempty buckets appear in this order and share global numbering; empty buckets are omitted:

1. `🚨 待你拍板（Needs Decision）`
2. `🔨 在途跟进（In Progress）`
3. `📌 今日计划（Planned & Learn）`
4. `💡 昨日完结顺推（Recommended Next-Hop）`

Each Todo is one line, has a visible summary of at most 25 characters, one direct action link or command, and clickable TIA/PR references. When `TIA-463` (`<!-- GTT-M2-SYNC-HUB:v1 -->` / `<!-- M2-SYNC-STATE-START -->`) is present in `linear`, `🔨 在途跟进（In Progress）` exclusively uses `TIA-463`'s Non-Work `in_flight` entries + M1 Stage (fenced `devices.<host>.in_flight` JSON or `### 2.2` table fallback) instead of scanning stale Linear `In Progress` issues; fixtures without `TIA-463` keep the legacy fallback. Recommendations are capped at three and never dispatch automatically. The native secretary markdown puts a clickable `> 📋 **Linear 日报原单**：[TIA-xxx](...)` directly below its title, numbers summarized Todos sequentially (`[1]`, `[2]`, … with `原单 #N` cross-references on overflow; `active` caps at 5, other buckets at 3), renders `active` M1 Stage snippets next to clickable `TIA-xxx` links, and exposes `· [打开](...)` (including `file:///...`) with blank lines between buckets.

Learning cards only use `https://leepepe.github.io/learn/<slug>` when `blog_published: true` and any existing local `learn/<slug>/index.html` is verified; otherwise they link the source or `[Daily Learn YYYY-MM-DD]` issue as `待发博客` (never fabricating 404 URLs). Tests passing a custom `jobs_root` must pass `cindy_root` explicitly (`cindy_root=None` never opens the host CindyGlobal database).

After `---`, the completed heading is `## 📊 昨日完成 (MM-DD · N 项 · workflow-hub 四大方向)`. Completions exclude prior `[Daily Brief]` issues themselves, deduplicate cross-source deliveries (`PR > Linear Issue > Handoff Event > Git Commit`) by shared `TIA-xxx`, `#PR`, commit SHA, `goal`, and per-layer canonical project (`c_proj`) so each project occupies at most 1 row per layer (capping visible core `#PR`/`TIA-xxx` links at 4 per row with a `+N` overflow badge and folding ref-less commit SHAs once clickable PR/TIA refs exist), and humanize machine prefixes into readable summaries (`<= 20` visible characters). Always render these layers in order, with accurate counts:

1. Products & Apps
2. Shared Foundations
3. Engineering Workflows
4. Knowledge & Narrative

Each layer contains a populated three-column table (`项目 | 单据 / PR | 一句话结果`) or `_无_`. Results are at most 20 visible characters. Every displayed `TIA-123` and `#123` is a real Markdown link with a valid destination; code spans and fenced code are literal text, not links. Within `## 🗂️ 每日秘书汇总`, the Markdown renders three required subsections in fixed order (`**🤖 各 Buddy 工作日报`, `**⏱️ 本机定时任务体检`, `**📚 今日学习链接`), with an optional `**🧭 /workflow-hub 全域推进与 Backlog 雷达**` table between `**🤖 各 Buddy 工作日报` and `**⏱️ 本机定时任务体检` when real repos or host sources exist (7 domains with `🔥`/`⏳`/`❄️` staleness and clickable `[TIA-xxx](...)` Backlog/Epic handles). `🤖 各 Buddy 工作日报` renders up to 110-char `① ...；② ...` summaries + `🌟 亮点：` callouts, maps Goal slugs 1:1 per project, and filters `Historical zombie goal cleaned up`, `outcome=superseded`, and ref-less baseline noise. `build_secretary_markdown` appends a `👉` next-step hint per Todo; `PERSONAL_REPOS` includes `VitalStride` & `CyclingApp` with `0.5s`/`1.5s` transient retry. `⏱️ 本机定时任务体检` reports exceptions only: `- ✅ **全部正常（N/N 项通过）**` when healthy, or one summary line plus an abnormal-only table (`payload["jobs"]` preserves all job rows). The validator rejects malformed numbering, links, counts, headings, budgets, or layer order.

## Jev truth table

Layer 0 deduplicates yesterday's issue/topic/PR/commit/ledger identities and suppresses items already covered by needs, active, or planned Todos. Layer 1 calls canonical `jev_decide` with `agent_role="linear_board"`, `timeout_sec=1.5`, and `falcon_only=True`. Offline, timeout, fallback, or invalid answers use the deterministic mapping.

- `has_actionable_next_hop < 0.50`: drop.
- Valid `next_hop_kind_match >= 0.50`: accept the returned `choice`; otherwise use the layer fallback.
- Rank valid `[0,1]` priority descending, deterministic ties, then cap at three.
- Gallery → owner decision; foundation → downstream gates; app/bridge/job → live E2E; multi-item or knowledge → story/retro.

## Personal L1–L3 hierarchy & @bot bridge safety

Personal directions lock a 3-level hierarchy (`Work Business` work `[Root]` issues `TIA-365..TIA-374` remain untouched):

- **L1 Project**: `Personal Products & Home`, `Personal Core & Gateways`, `user-skills`.
- **L2 Project Milestone**: 1:1 with `m2-domain-map.json` modules (including `Pew CLI Telemetry` and `Shared Design System` under `Personal Core & Gateways`).
- **L3 Stage `[Epic]` vs. top-level (`parentId = null`)**: Multi-Goal stage campaigns create an `[Epic]` parent issue under the corresponding `Project + Milestone` (`parentId = <Epic ID>`). Personal 1:1 `[Root]` shells (`TIA-375..TIA-389`) are retired (`Canceled`), and `[Routine]` parent issues are permanently banned. Standalone Goals and recurring/daily issues (`[Daily Brief]`, `[Daily Learn]`, `[M2-Sync]`) attach directly to their `Project + Project Milestone` with `parentId = null`.
- **Assignee rule (`Assignee = Owner` strictly equals "Ball in Owner's Court")**:
  - ✅ **Allowed ONLY on**: ① `In Review` / `NEED_OWNER_DECISION` / `NEED_GO` issues awaiting Owner decision (cleared immediately when entering `In Progress`); ② today's latest `[Daily Brief]` and `[Daily Learn]` (`daily-brief.py --propose-linear` auto-marks earlier open `[Daily Brief]` issues `Done` and clears their `Assignee`); ③ tasks explicitly requiring a human external action by Owner.
  - ❌ **Forced `Assignee = null` (`clear_assignee=True`)**: ① `[Epic]`, `[Root]`, `[M2-Sync]` containers; ② AI `In Progress` / `Todo` Goals; ③ `Done` / `Canceled` issues (`linear-sync.py` and `linear-bot-bridge.py` clear `Assignee` on completion).

The bridge scans only personal TIA issues and excludes Work Business/Bing/Workplace through the full ancestry, except for verified Email Actionable Issues carrying a standalone `<!-- GTT-EMAIL-ACTION:v1 {"email_item_id": "...", "plan_file": "~/Development/handoff/email-action-plans/<slug>.plan.json", ...} -->` marker whose `plan_file` resolves inside `~/Development/handoff/email-action-plans/`. `email-action-pipeline.py ingest-workiq` extracts Outlook `applink/read/<EWS_ItemId>` deep links from WorkIQ `artifacts[].parts[].data[].targetLink`, pre-stages `<slug>.plan.json` via `m2-router.py --plan` (never auto-applying), and creates/deduplicates a `Needs Decision` (`Assignee = Owner`) issue that enters Daily Brief bucket 1 (`🚨 待你拍板`). Only explicit Owner approval (checking `[x]` or Owner approval comment on the issue or Daily Brief) releases `linear-bot-bridge.py` to execute `m2-router.py --apply --approve` against the pre-staged plan. It ignores bot-authored comments, keeps an atomic private watermark, and retains pending/retry/follow-up issue IDs across overlapping cursors. `--dry-run` performs no refresh, lock, router, credential, Herdr, or watermark writes.

A Daily Brief selection is `@bot 执行 1, 2`, direct Owner `执行 1, 2`, or checked `- [x]` items. Selection is parsed against the brief's global numbers; malformed or out-of-range numbers are ignored. The bridge acknowledges (moving the issue to `In Progress` with `clear_assignee=True`), dispatches the saved target, waits for the correlated standalone marker, posts the full result, then updates `Assignee` + clears delegate (`clear_delegate=True`): sets `assignee_id=OWNER_USER_ID` ONLY when the turn result is **Owner decision required** or on today's still-open `[Daily Brief]`; clears `Assignee` (`clear_assignee=True`) on completed turns (`Done`, `[Daily Learn]` after blog receipt, or `[Epic]`/`[Root]`/`[M2-Sync]` containers). A blocked M2 result is **Owner decision required**, never completion.

### Cindy Native Schedule delivery

`daily-brief.py --publish-buddy` writes `latest-buddy-brief.md`, an ISO-date archive, and `state.json` under `~/Library/Application Support/AIDash/jobs/daily-brief/`, then upserts the top-level `secretary_markdown` into CindyGlobal's native `每日秘书` Buddy (`bot_1796018800000_buddiesdaily`, canonical session `68f5d5e2-0600-4b8d-9b88-202611300600`) when an active `cindy-*.db` is present. The state records `route=cindy_native_schedule`, `herdr_spawn_disabled=true`, and `cindyDelivered`; this compatibility flag never calls `herdr`, `herdr-dispatch.sh`, or creates a terminal Space. The SQLite message upsert executes an explicit `UPDATE ... WHERE id = ? OR (session_id = ? AND client_id = ?)` before `INSERT` (and omits `rewind_at`), avoiding both SQLite's `ON CONFLICT` primary-key clash inside `messages_fts_update` (`messages_fts_rows.message_id`) and Cindy's `trg_chat_rewind_clean_vec` `vec0` trigger. The state marker `daily-brief-YYYY-MM-DD` makes same-date delivery idempotent; `--force-buddy` overrides it. `--buddy-space` and `--buddy-agent` remain accepted for CLI compatibility. Dry-run returns the delivery contract without filesystem, SQLite, Herdr, or network mutation.

Daily Learn completion receipts are compact: card title, verified clickable `leepepe.github.io` Blog URL, and one-line summary only. Unverified publication is reported as pending; knowledge-vault Markdown is never pasted into Linear.

Ack → dispatch → wait → result-comment → owner-reassign is retryable. Timeouts keep watching the original handle. Reassignment retries only reassignment. Ambiguous legacy pending state never auto-replays: inspect the saved handle and verified receipt first. Native Delegate/mention requires admin-approved `app:assignable` and `app:mentionable`; textual `@bot` remains pollable. OAuth admin consent is explicit and never inferred.

Publication enumerates closed candidates, prefers exact dedup marker over exact title, preserves non-canceled state, reopens canceled Daily Briefs in Todo, and defaults `--propose-linear` to `Project = "user-skills"`, `Milestone = "Skills Workflow"` with `parentId = null` (`clear_parent=True` on updates; explicit `--parent-issue TIA-xxx` still verifies TIA parent membership). Timeline updates require the explicit Teams confirmation gate. Canonical credentials and HTTP behavior remain in `skills/team-lead/scripts/linear-sync.py`; this drawer documents routing, not a second client.
