# RSI attribution and cycle operations

This note describes the local RSI evidence and runner contracts. A hermetic
four-mode replay is in `tests/rsi/e2e/test_rsi_attrib_four_mode_replay.py`.

## Attribution contract

An observed skill path or event is classified as one of four evidence kinds:

| Evidence kind | Meaning | Counts as a verified execution? |
|---|---|---|
| `text_mention` | A path or skill name appears in text, example, output, or discussion. | No |
| `doc_read` | A structured read targets the skill's documentation. | No |
| `skill_invocation` | A structured skill-invocation event names the skill. | Yes |
| `script_execution` | A structured execution event targets a script under the skill. | Yes |

Tool start/end records are coalesced by session and call identity before
attribution. Matching also respects event order and compatible execution scope
and parent-call metadata. A verified execution can own a failure when the
failure has a matching explicit target or execution scope. An explicit
parent-child link can extend that ownership; a failure is never fanned out to
all earlier exposures. A dispatch/orchestration boundary failure is retained as
`dispatch_runtime_anomaly` with no skill slug. Timing alone is only
session-correlated, unconfirmed evidence; a missing path without a skill target
does not identify a skill.

Keep the measures separate:

* **Error-event count** counts error records, including repeated events.
* **Failed-call count** counts distinct, verified skill execution calls that
  failed after lifecycle merging.
* **Attributable failed-call rate** is failed verified calls divided by the
  verified-call denominator. Reports include that denominator and sample size;
  text mentions and unrelated error events are not the denominator.

`failed_execution_count` counts failed verified execution rows/calls, not the
number of error events. It is therefore bounded by
`verified_execution_count`; repeated failures in one invocation do not inflate
the number of failed executions.

Uncertain or incomplete evidence remains unconfirmed and is routed for review.
It must not be upgraded to a skill failure just to make a metric complete.

## Historical attribution rebuild and rollback

Legacy exposure counters, derived aggregates, or watermarks may contain old
session-wide attribution. Until the warehouse has a verified active attribution
version, auto-heal must not use those values. Do not repair this by deleting
rows, trusting legacy DWS totals, or rescanning a production source.

Use the explicit, isolated rebuild workflow against a local copy or otherwise
approved warehouse:

```sh
PYTHONPATH=packages/rsi python3 -m rsi_warehouse.cli rebuild-attribution \
  --db <explicit-local-database> --verify-only --target-version <version>

PYTHONPATH=packages/rsi python3 -m rsi_warehouse.cli rebuild-attribution \
  --db <explicit-local-database> --apply --target-version <version> \
  --run-id <unique-run-id>

PYTHONPATH=packages/rsi python3 -m rsi_warehouse.cli rebuild-attribution \
  --db <explicit-local-database> --verify-only --run-id <unique-run-id>

PYTHONPATH=packages/rsi python3 -m rsi_warehouse.cli rebuild-attribution \
  --db <explicit-local-database> --rollback --run-id <unique-run-id>
```

`--verify-only --target-version` plans a version; `--verify-only --run-id`
verifies an applied run. `--apply` builds an isolated versioned snapshot and
lineage and activates that version in the same CLI operation; repeating the
same run is idempotent. Verify the run report and use `--rollback` if it is not
accepted. The underlying library also exposes separate execute, verify, and
activate operations for workflows that require a verification gate before
activation. Rollback restores the prior active version while preserving source
events, evidence bundles, adjudications, scores, outcome events, and
verification evidence. Evidence that cannot be proved remains unknown or
ambiguous; it is not guessed. Keep the pre-rebuild database recoverable and
retain the audit lineage.

Rebuild from the canonical collector-ingested facts and source-generation
lineage. Do not repair attribution by rewriting artifact paths or other
warehouse rows with ad-hoc SQL. Auto-heal stays blocked while legacy
attribution is untrusted, becomes eligible only after a verified isolated
version is activated, and returns to the prior trust state on rollback. A
warehouse containing only current collector attribution (`v1`) does not
need a rebuild. Once a rebuild is active, discovery combines its verified
snapshot with partitions containing newly ingested exposures only when those
partitions and their contributing sessions have clean `v1` attribution.
An overlapping clean live partition replaces its snapshot aggregate; mixed
partitions remain snapshot-only.

## L1–L4 cycles and handoff

The four run modes are distinct work cycles, not disclosure levels:

| Mode | Cadence | Owns | Handoff |
|---|---:|---|---|
| `fast-heal` (L1) | 2 hours | Bounded, high-signal local screening: tool failures/loops, dispatch or authorization anomalies, review churn, CI failures, confirmed skill regressions, and coverage gaps. Emit sanitized event basis, counts, and evidence quality. | Confirmed and complete items use the existing path; uncertain items go to daily review. |
| `daily` (L2) | Daily | Cross-event causal reconstruction, evidence completion, unresolved handoffs, slow semantic review, and due outcome verification. | Resolve or explicitly retain evidence gaps; recurring patterns move to weekly. |
| `weekly` (L3) | Weekly | Recurrence clusters and trends, SkillOpt mining, rule-slimming suggestions, and benchmark comparisons. | Send trend-backed lifecycle questions to monthly; do not make package-wide changes. |
| `monthly` (L4) | Monthly | Primary-side package lifecycle and long-term net-benefit review, plus RSI false-positive/negative, coverage, and cost audit. | Package-wide add/remove decisions require the Owner. |

Precheck is a repeatable preview and does not consume candidates. It writes
`work-packets/latest-{mode}-precheck.json`, leaving the formal
`work-packets/latest-{mode}.json` untouched. The fast-heal preview reserves its
candidate IDs for L1 until a newer formal fast-heal packet confirms those IDs.
As an explicit L1/L2 overlap, daily may claim new, unreserved deterministic
incidents from `v_ads_workflow_incidents` before fast-heal does. It does not
reassign existing candidates or claim L1-only signals such as
`subagent_depth_exceeded`, tool error loops, or confirmed skill regressions.
Explicit L1 escalations still go to daily. A formal run owns and confirms its
handoff; stable candidate identities prevent fast-heal from duplicating a
workflow incident already claimed by daily.

### L1 → L2 evidence relay

Fast-heal remains an independent, bounded L1 cycle. Candidates with incomplete
or pending evidence are atomically recorded in the private `.rsi-handoffs.json`
relay state with safe IDs, source batch, privacy scope, evidence gaps, and a
recovery condition. Daily remains independently scheduled: its deterministic
selector prioritizes L1 relay items while reserving a bounded autonomous floor
(one item for a limit of five), and excess items remain queued for the next run.
Precheck and formal runs use the same lane plan and batch ID for the same work.
Precheck harvests incrementally into the local warehouse without consuming
candidates or handoffs, writing evidence bundles or outcomes, or advancing
`last_formal_audit_utc_ms`. Only a formal run records a transfer, after writing
its work packet. Daily distinguishes actionable backlog from items
waiting for a changed same-domain evidence fingerprint or a configured scorer.
Privacy tiers and scopes never share evidence; the warehouse also refuses to
promote bundles from `work_quarantine` raw pointers. Such items remain incomplete
rather than changing scope or bypassing the quarantine.

For reconciliation, compare `latest-fast-heal.json` and `latest-daily.json`:
`handoff.relay` contains received, processed, deferred, waiting, and resolved
IDs/counts. The private `.rsi-handoffs.json` `handoffState.relays` map is the
source of truth for transfer status, last batch, evidence fingerprint, and
recovery condition. Packets remain sanitized and are audited before writing.

When local provenance is available, the formal runner persists its promoted
bundle in `dwd_evidence_bundle` and links the same non-null
`evidence_bundle_id` to `fact_candidate` before reaching `scored_ready` or
`pending_eval`. Unprovable or privacy-blocked candidates remain parked with
explicit evidence gaps/reasons. Evidence bundles and shared collectors can be
reused, but each cycle has its own artifact and due-work trigger. Daily,
weekly, and monthly evaluate warehouse ingest against their last formal
audit, so previewing local arrivals does not consume due work. Weekly and
monthly also wake on their elapsed schedule, not merely because runtime
skills were synchronized. Without configured synthesizers,
daily/weekly artifacts report `deterministic_packet_only`; this is a
deterministic local packet, not a claim that semantic/SkillOpt adapters ran.
A genuinely idle cycle can remain silent; an empty L1 does not suppress
independently due L2–L4 handoffs, verification, or audits.

Both hosts keep independent state and local evidence. In this deployment
contract the primary has four local source slots and the secondary (the
`auxiliary` role in manifests) has three; this 4+3 split is not a shared
warehouse or permission to copy raw data. Work-tier evidence stays on its
originating host. Cross-host reads are primary-initiated, read-only, and limited
to allowlisted public `L0`/`L1` aggregates. The auxiliary-side gate rejects
work-tier filters and all raw/L2 evidence. Monthly lifecycle governance is
primary-only; an auxiliary monthly invocation reports `not_owner_host`.

## Handoff and CI coverage

Expected handoff and CI feeds currently have explicit coverage diagnostics:

* `not_configured`: no local adapter is connected.
* `missing_coverage`: configured input is disabled, stale, partial, missing, or
  unavailable.
* `idle`: configured coverage is complete and no new records were observed.
* `busy_lock`: a local source is locked by another run.
* `failed`: the adapter reported an error.

The `handoff` and `ci` diagnostics are intentionally not treated as complete
just because another source is empty. Until those dedicated feeds are wired,
use the existing local `info_flow_event` adapter only as a sanitized ingestion
bridge and keep the dedicated diagnostics at `not_configured`.

For local onboarding, prepare structured records containing opaque event/run
IDs, event time, cycle or workflow state, normalized failure category, and
coverage time. For example, a CI summary may contain `event=STARTUP_FAILURE`,
`conclusion=startup_failure`, `jobs=0`, an opaque `event_id`, and a scoped
privacy label. Use a local manifest and a small synthetic JSONL fixture to
validate parsing, scope, coverage, and deduplication in an isolated database.
Do not ingest transcripts, prompts, full command output, raw CI logs, user or
machine identifiers, home paths, credentials, or tokens. Mark coverage
complete only from adapter evidence, never by editing a diagnostic result.

## Effect boundary

The four-mode replay validates isolated runner behavior, synthetic attribution,
scope enforcement, and rebuild safety only. It does not establish production
coverage or prove that a deployed change improved live outcomes. Online effect
status remains `awaiting_deploy_and_live_observation` until deployment and
separate, privacy-approved live observation are completed.
