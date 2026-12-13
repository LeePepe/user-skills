# Recursive Self-Improvement (RSI)

The domain of evidence-driven agent self-improvement across dual-host workspaces. It establishes a shared vocabulary for capturing session observations, evaluating improvement candidates under strict privacy boundaries, and recording verified outcomes.

## Language

### Evidence & Observation

**Observation**:
An immutable, structured record of an agent interaction event or execution outcome captured at its original granularity. It serves as the factual source of truth for downstream analysis without presupposing any anomaly or diagnosis.
_Avoid_: raw log, telemetry blob, signal dump

**SessionDossier**:
A complete, coherent portrait of a single agent session that links user intent, key actions, tool results, and final outcomes in chronological context. It is the primary unit of human- and model-readable session review.
_Avoid_: summary snippet, chat digest

**EvidenceDraft**:
A complete, pre-validation evidence package assembled by the data warehouse layer that has not yet passed the privacy guard. It can only be promoted into a persistable and evaluable `EvidenceBundle` after passing the single privacy guard, eliminating any circular dependency between warehouse assembly and evaluation.
_Avoid_: unverified bundle, raw payload

**EvidenceBundle**:
A self-contained, non-truncated, privacy-verified package of every required observation and session record promoted from an `EvidenceDraft` after passing the privacy guard. It is the sole valid input for evaluation or diagnosis; any evaluation missing mandatory evidence is invalid rather than approximated.
_Avoid_: context excerpt, partial trace

### Evolution & Evaluation

**Candidate**:
A concrete, testable improvement change targeting an agent skill, rule, or workflow, backed by traceable evidence and bounded to a single privacy boundary. A candidate remains unpromoted until it passes independent evaluation.
_Avoid_: instinct, proposal, backlog item, staging entry

**Scorer**:
A formal evaluation contract that grades an evidence bundle or candidate outcome against explicit pass criteria and fail-closed rules. It separates measurement standards from the system being improved.
_Avoid_: judge script, heuristic filter

**BenchmarkTask**:
A reproducible, representative evaluation scenario paired with expected grading criteria used to verify whether a candidate improves capability without causing regressions.
_Avoid_: unit eval, mock test

**OutcomeLedger**:
An append-only record of every candidate's lifecycle decisions, evaluation verdicts, promotion results, and observed post-change effects. It preserves institutional memory of what worked and what was rejected.
_Avoid_: evolution log, audit trail

### Isolation & Topology

**PrivacyTier**:
A mandatory data-classification boundary governing where observations and derived improvements may live and travel: `work` (raw work observations and unsanitized evidence remain permanently on the originating host, while approved work-private asset changes are delivered exclusively to that host's bound private work skills repository and never flow to the public repository or to another host), `single_repo` (scoped to one specific repository's conventions, with `scope_id` distinguishing same-named assets across different repositories), and `public` (sanitized, general-purpose knowledge safe for open sharing).
_Avoid_: bucket, scope

**HostRuntimeManifest / PrivacyPolicyMatrix**:
`HostRuntimeManifest` is the authoritative per-host binding of `host_role`,
`warehouse_path`, runtime identity, and warehouse identity; it is the only
metadata source used to identify a host's local RSI warehouse. `PrivacyPolicyMatrix`
is the fail-closed routing contract that maps `(host_role, privacy_tier, scope_id,
target_kind, action_scope)` to an allowed read or delivery boundary. The manifest
and matrix are domain invariants: a cross-host read must be public, aggregate,
read-only, and source-gated, while `work` and `single_repo` data remain on their
own bounded host/repository scope.
_Avoid_: unbound runtime metadata, implicit privacy routing

**CleanWorktree**:
An isolated, pristine workspace rooted at a known clean remote trunk baseline—without binding to a specific branch or detached checkout mechanism—where a candidate change is applied and verified without contaminating active work or inheriting uncommitted state.
_Avoid_: dev checkout, working copy

**PrimaryHost / AuxiliaryHost**:
The asymmetric pair of execution hosts in a dual-host topology: `PrimaryHost` is the central control host that owns cross-host synthesis and promotion decisions, while `AuxiliaryHost` is an independent secondary host operating under stricter data-residency boundaries that never pushes raw observations outward.
_Avoid_: master/slave, symmetric peer

### Governance, Taste & Disclosure

**TasteProfile**:
A structured, evolving contract capturing the owner's engineering and design taste across three buckets: cross-product `universal_taste`, single-product or single-repository `product_taste`, and `one_off_context` that must not be generalized into standing rules.
_Avoid_: style guide, preference list

**HardConstraint / SoftConstraint**:
Two strictly separated constraint tiers: a `HardConstraint` is a blocking guard reserved exclusively for five unbreakable safety and integrity invariants, whereas a `SoftConstraint` is a non-blocking, measurable recommendation that preserves room for anomaly discovery and post-hoc refinement.
_Avoid_: strict lint, warning rule

**ShadowTrial**:
A non-blocking shadow observation window that a **SoftConstraint** must pass before any consideration of promotion into a deterministic rule, measuring both true-positive capture rate and false-positive or blind-spot rate to govern empirical promotion or reverse demotion.
_Avoid_: dry run, staging check

**DisclosureLevel**:
A three-tier progressive disclosure contract spanning verification ladders and information exploration: `L0` minimal verdict, `L1` structured slice, and `L2` complete lossless original artifact.
_Avoid_: verbosity, detail mode

**GreyZoneCard**:
A concise, plain-language human adjudication summary surfaced for recurring ambiguous decisions so the owner can record authoritative ground truth with minimal interruption.
_Avoid_: review dump, raw log alert
