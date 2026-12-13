# RSI v2 Architecture & Seam Contracts

> Canonical architecture specification for the RSI v2 4-Deep-Module refactor. All domain terms (`Observation`, `SessionDossier`, `EvidenceBundle`, `Candidate`, `Scorer`, `BenchmarkTask`, `OutcomeLedger`, `PrivacyTier`, `CleanWorktree`, `PrimaryHost`, `AuxiliaryHost`) and architecture terms (`Module`, `Interface`, `Implementation`, `Depth`, `Seam`, `Adapter`, `Leverage`, `Locality`) align strictly with `CONTEXT.md`, `docs/adr/0001–0004`, `docs/rsi/warehouse-blueprint.md`, and the sole canonical schema registry `rsi/schemas/`.

---

## 1. Three-Layer Architecture Overview

RSI v2 collapses scattered retro, contract, and autopilot scripts into three orthogonal planes backed by four deep `Module`s. Complexity is absorbed inside each `Module`'s `Implementation` behind a narrow `Interface`, explicit `Seam`s (only where genuine runtime variability exists), and sequential pipeline stages (where execution order is fixed).

```text
+-----------------------------------------------------------------------------------+
|                        Control & Evolution Plane                                  |
|  +------------------------------------+   +------------------------------------+  |
|  |            rsi_control             |   |           rsi_evolution            |  |
|  |  Minimal rsi-spec/v1 control core  |-->| Observation -> Candidate (8-state) |  |
|  |  - Foundations (W1-C, leaf):       |   |   -> OutcomeLedger (8x7 dual-axis) |  |
|  |    SpecValidator, evidence_models, |   | - StateStore (0600 atomic + flock) |  |
|  |    PrivacyGuard (RG-01),           |   | - DiscoveryTrack (SQL/Sem/SkillOpt)|  |
|  |    CleanWorktreeManager (RG-04)    |   | - DeliveryAdapter (PR / AGENTS.md) |  |
|  |  - Runtime (W3-C): GateEvaluator   |   +-----------------+------------------+  |
|  |    (5 Hard Constraints RG-01..05 |                     | evaluates Candidates|
|  |    + Soft Advisory + RG-06),     |                     |                     |
|  |    tuning.json, 6DQ & 4-tier     |                     |                     |
|  |    compute routing, Scheduler    |                     |                     |
|  +-----------------+------------------+                     |                     |
+--------------------|----------------------------------------|---------------------+
                     | triggers & gates                       |
                     v                                        v
+-----------------------------------------------------------------------------------+
|                        Eval & Contract Plane                                      |
|  +-----------------------------------------------------------------------------+  |
|  |                                rsi_eval                                     |  |
|  |  Native open-factory-spec v0.1 eval subset (scorers/ & benchmarks/)         |  |
|  |  - PrivacyGuard facade (re-exports sole canonical W1-C implementation       |  |
|  |    `rsi_control.privacy_guard.PrivacyGuard.promote_draft()` ->              |  |
|  |    EvidenceBundle; SOLE legal constructor setting zeroPiiVerified: true)    |  |
|  |  - Open-Factory Execution Profile (fail-closed scope/runner/worker,         |  |
|  |    40-hex lowercase startingRepoRefs + repo_refs_fingerprint_sha256)        |  |
|  |  - ScorerJudgePort 3-tier funnel (L1 <10ms -> L1.5 JevFastJudge ~0.3-1.5s   |  |
|  |    -> L2 LLMJudge grey-zone/high-risk only)                                 |  |
|  |  - TasteClassifier (3-bucket) + ShadowTrialEvaluator (7-14d)                |  |
|  |    (emits structured JevDecision / ScorerReport; cards rendered in W3-A)   |  |
|  |  - BenchmarkWorktreeRunner (calls W1-C CleanWorktreeManager; 40-hex SHA)    |  |
|  +--------------------------------------+--------------------------------------+  |
+-----------------------------------------|-----------------------------------------+
                                          | reads EvidenceDraft & SessionDossierDraft
                                          v
+-----------------------------------------------------------------------------------+
|                              Data Plane                                           |
|  +-----------------------------------------------------------------------------+  |
|  |                              rsi_warehouse                                  |  |
|  |  - WarehouseStore (sole SQLite WAL 5-layer store: ODS/DIM/DWD/DWS/ADS;      |  |
|  |    no DuckDB per ADR-0002; incl. fact_candidate, fact_shadow_evaluation &   |  |
|  |    v_ads_{rsi_meta_health,jev_grey_zone_queue,shadow_rule_readiness})       |  |
|  |  - SourceCollector (7 Adapters: Pi / Cindy / Copilot CLI / Claude Code /    |  |
|  |      Codex / InfoFlow / FalconJevCollector ?mode=ro)                        |  |
|  |  - Exports: SessionDossierDraft, EvidenceDraft (unverified drafts only),    |  |
|  |      read-only `rsi-dw query --level L0|L1|L2`                              |  |
|  +-----------------------------------------------------------------------------+  |
+-----------------------------------------------------------------------------------+

Thin CLI Compatibility Layer (command forwarders only, zero business logic):
  skills/skill-contract/scripts/skill_contract.py  --> rsi_eval / rsi_control
  skills/skill-retro/scripts/skill_retro.py        --> rsi_warehouse / rsi_evolution

Deterministic local execution is provided by the 0-token `rsi_evolution.runner`; the
fixed cross-host read-only public-summary command is `rsi_evolution.cross_host_cli`.
The latter is source-gated on `auxiliary` and transports only public L0/L1 aggregates.
```

### Plane-to-Module Mapping

| Plane | Deep `Module` | Package Root | Core Responsibility | Canonical Artifacts |
| --- | --- | --- | --- | --- |
| Data Plane | `rsi_warehouse` | `packages/rsi/rsi_warehouse/` | Multi-source idempotent ingestion, SQLite WAL 5-layer star schema, unverified draft export, `rsi-dw query` | `Observation`, `SessionDossierDraft`, `EvidenceDraft`, `rsi-dw query` |
| Eval & Contract Plane | `rsi_eval` | `packages/rsi/rsi_eval/` | Canonical Zero-PII promotion (`EvidenceDraft -> EvidenceBundle`), Open-Factory Execution Profile, Tier-1/L2/Tier-2 evaluation | `EvidenceBundle`, `SessionDossier`, `Scorer`, `BenchmarkTask`, `EvalVerdict` |
| Evolution Plane | `rsi_evolution` | `packages/rsi/rsi_evolution/` | Single-file-locked state machine (`Candidate` 8-state, `OutcomeLedger` 8x7 dual-axis), 3 discovery tracks, `PrivacyTier`-routed delivery | `Candidate`, `OutcomeLedger`, `fact_outcome_event`, `fact_outcome_verification_exposure`, Ready PR |
| Control Plane | `rsi_control` | `packages/rsi/rsi_control/` | `rsi-spec/v1` 2-stage validation, deterministic-before-human gate pipeline, 7-schedule unidirectional compilation, `CleanWorktree` lifecycle | `rsi/schemas/*.schema.json`, compiled Cindy schedules (`primary` / `auxiliary`) |

### Cross-Module Dependency & Privacy Invariants

1. **Strict Acyclic Dependency DAG (Zero Cycles & Zero Forward Wave Dependencies)**:
   - Leaf foundations (`W1-C`, zero upward dependencies): `rsi_control.{spec_validator, evidence_models, privacy_guard, worktree_manager}` depend only on stdlib + `rsi/schemas/` + pure data types. Promoted immutable value types **`EvidenceBundle`**, **`SessionDossier`**, and **`ScorerReport`** live in **`packages/rsi/rsi_control/evidence_models.py`** (W1-C) so `PrivacyGuard.promote_draft() -> EvidenceBundle` has zero forward type dependency on W2-A (`packages/rsi/rsi_eval/models.py` thinly re-exports them).
   - `rsi_warehouse` (`W1-A`/`W1-B`) has **zero upward dependencies** (it never imports `rsi_eval` or `rsi_control`, never runs PII scrubbing, and never mints `EvidenceBundle` with `zeroPiiVerified: true`).
   - `rsi_eval` (`W2`) depends only on `rsi_warehouse` (`EvidenceDraft`/`SessionDossierDraft`) and W1-C leaf foundations (`rsi_control.{evidence_models, privacy_guard, worktree_manager}`), re-exporting/wrapping `rsi_eval.PrivacyGuard` as a thin facade over `packages/rsi/rsi_control/privacy_guard.py` and re-exporting `EvidenceBundle`/`SessionDossier`/`ScorerReport` via `packages/rsi/rsi_eval/models.py` (zero duplicate code).
   - `rsi_control` runtime (`gate_evaluator`, `scheduler_compiler`, `control`, `W3-C`) and `rsi_evolution` (`W3-A`/`W3-B`) consume `rsi_eval` + `rsi_warehouse` + W1-C foundations.
   - `rsi_warehouse` emits only unverified draft types (`EvidenceDraft`, `SessionDossierDraft`) with `zeroPiiVerified: false` (never `true`).
   - **`PrivacyGuard.promote_draft(draft: EvidenceDraft) -> EvidenceBundle`** (implemented once in `packages/rsi/rsi_control/privacy_guard.py` and re-exported by `rsi_eval.PrivacyGuard`) is the **sole legal constructor** that validates required artifacts, verifies source raw-pointer SHA-256 hashes, performs Zero-PII scrubbing/URL-decoded checks, sets `zeroPiiVerified: true`, and computes `evidenceComplete`, `missingArtifacts`, and `scorable`.
2. **Single Source of Truth for Cross-Cutting Guards**:
   - Zero-PII redaction (`RG-01`, `audit_payload()` + `promote_draft()`) and `PrivacyTier` (`work` / `single_repo` / `public`) classification live exclusively in `packages/rsi/rsi_control/privacy_guard.py` (re-exported via `rsi_eval.PrivacyGuard` with zero duplication).
   - Ephemeral Git worktree isolation (`RG-04`) lives exclusively in `packages/rsi/rsi_control/worktree_manager.py` (W1-C) and is called directly by both `rsi_eval.BenchmarkWorktreeRunner` (W2) and `rsi_control` runtime (W3).
   - Atomic `0600` persistence and `flock` serialization live exclusively inside `rsi_evolution.StateStore`.
   - All JSON Schema 2020-12 contracts live exclusively in the **sole schema registry `rsi/schemas/`** (no parallel `schemas/` copy).
3. **Host Role Enum & Dual-Host Local Independence**:
   - Canonical `hostRole` enum is strictly **`primary` | `auxiliary`** (per `rsi/schemas/rsi-common.schema.json#/$defs/hostRole` and `dim_device.host_role`), mapped 1:1 to **`primary_rsi_buddy` | `auxiliary_rsi_buddy`** (no `*_host` suffixed enum aliases).
   - **Both `primary` and `auxiliary` run local warehouse ingestion + fast/slow dual-track discovery + local evaluation independently on their own host.** Raw observations, local `work`/personal logs, and unverified drafts on `auxiliary` NEVER leave `auxiliary` to run discovery on `primary`.
   - `primary` may only perform on-demand read-only pulls of **`privacy_tier = public` aggregated summaries** from `auxiliary` during conflict reconciliation or monthly holistic owner review, enforced by an explicit source-side tier gate on `auxiliary`. Any request for `privacy_tier = work` raw records or non-public details is **hard-rejected at the source (`auxiliary`)**.

---

## 2. Four Deep Modules: Interface Contracts, Seams & Pipeline Stages

We apply the Deletion Test to abstractions: **multi-Adapter `Seam` contract tests are required only for genuine runtime variation points** (`SourceCollector`, `DiscoveryTrack`, `DeliveryAdapter`, `ScorerJudgePort`, `StateStore`). Fixed-order validation/gating logic is modeled as **sequential pipeline stages**, and single-engine infrastructure (`WarehouseStore` on SQLite WAL per ADR-0002, `PrivacyGuard` canonical guard) is implemented directly without fake adapters.

---

### 2.1 `rsi_warehouse` (Data Plane)

#### Module Depth & Leverage
Hides heterogeneous log formats across seven agent/channel/judge runtimes (including read-only Falcon/Jev telemetry), byte-offset watermarks, SCD Type 2 `dim_skill_version` as-of joins, natural idempotency keys, progressive `L0/L1/L2` query projection, and cross-grain anti-fan-out SQL behind four pure operations. Callers never parse raw JSONL traces or write ad-hoc SQL against raw DWD tables.

#### Small Interface Surface
```python
@dataclass(frozen=True)
class SessionKey:
    device_id: str
    agent_host: str          # pi | cindy | copilot_cli | claude_code | codex
    external_session_id: str # composite unique key matching fact_session(device_id, agent_host, external_session_id)

class RSIWarehouse(Protocol):
    def ingest(self, request: IngestRequest) -> IngestReceipt: ...
    def build_dossier_draft(self, session_ref: int | SessionKey) -> SessionDossierDraft: ...
    def export_evidence_draft(self, query: EvidenceDraftQuery) -> EvidenceDraft: ...
    def run_query(self, sql_query: WarehouseQuery, *, level: Literal["L0", "L1", "L2"] = "L1") -> QueryResult: ...  # backs `rsi-dw query --level L0|L1|L2`
```
- `build_dossier_draft(session_ref: int | SessionKey)` accepts either the surrogate integer `session_sk` or the full composite `SessionKey(device_id, agent_host, external_session_id)` (100% aligned with `fact_session`'s `UNIQUE(device_id, agent_host, external_session_id)`), eliminating cross-host or cross-agent external session ID collisions.
- `rsi-dw query --level L0|L1|L2` enforces progressive disclosure across all ADS/DWS views: **`L0`** emits compact `<=3`-line human-readable summary cards/totals, **`L1`** emits structured aggregate tables with freshness/sample flags, and **`L2`** drills down into full row-level records and raw pointers (still read-only `mode=ro` + `PRAGMA query_only=ON`).

#### Pure Result Return Types
- `IngestReceipt(batch_id, source_id, scanned_records, inserted_rows, updated_rows, skipped_duplicates, watermark_byte_offset, elapsed_ms)`
- `SessionDossierDraft(schema_version, dossier_id, session_key: SessionKey, host_role, privacy_tier, scope_id, user_intent, tool_summary, skill_exposures, raw_pointers, started_at_utc_ms, ended_at_utc_ms, turn_count, observation_ids, zero_pii_verified: Literal[False] = False)` *(unverified draft; wire `zeroPiiVerified: false`, strictly forbidden to be `true`)*
- `EvidenceDraft(schema_version, draft_id, eval_kind, device_id, privacy_tier, scope_id, source_observation_ids, dossier: SessionDossierDraft | None, user_intent, tool_events, skill_versions, artifacts, zero_pii_verified: Literal[False] = False, scorable: Literal[False] = False, missing_artifacts, assembled_at_utc_ms)` *(wire-aligned with `rsi-evidence-bundle.schema.json#/$defs/evidenceDraft`; `dossier` is `SessionDossierDraft | null`, `zeroPiiVerified: false` is forbidden to be `true`, and `scorable: false`; must pass `PrivacyGuard.promote_draft()` to become `EvidenceBundle`)*
- `QueryResult(level: Literal["L0", "L1", "L2"], columns, rows, row_count, sample_sufficient, freshness_status, grain_verified)`

#### Storage & Injected Seams

| Component / `Seam` | Kind | Responsibility | Concrete `Implementation` / Real `Adapter`s |
| --- | --- | --- | --- |
| `WarehouseStore` | Single authoritative store (ADR-0002) | Sole SQLite WAL 5-layer store (`ODS`, `DIM` with SCD Type 2, DWD fact tables including `fact_session`, `fact_tool_event`, `fact_skill_exposure`, **`fact_candidate`**, **`fact_shadow_evaluation`**, `DWS`, and `ADS` views including **`v_ads_rsi_meta_health`**, **`v_ads_jev_grey_zone_queue`**, **`v_ads_shadow_rule_readiness`**), idempotent upserts, read-only `rsi-dw query --level L0\|L1\|L2` (`mode=ro`, `PRAGMA query_only=ON`) | `SQLiteWALStore` (production file WAL + `:memory:` test mode; **no DuckDB adapter**) |
| `SourceCollector` | Multi-Adapter `Seam` (contract-tested) | Incremental cursor reading and normalization of raw runtime telemetry into canonical `Observation` records | 1. `PiCollectorAdapter`<br>2. `CindyCollectorAdapter`<br>3. `CopilotCLICollectorAdapter`<br>4. `ClaudeCodeCollectorAdapter`<br>5. `CodexCollectorAdapter`<br>6. `InfoFlowCollectorAdapter`<br>7. **`FalconJevCollector`** (read-only `?mode=ro` ingestion of `falcon.sqlite` tables `requests`, `questions`, `reviews`, domain-isolated by `PrivacyTier`) |

#### Test Strategy
- **Unit (`Seam`-isolated)**: Test all 7 `SourceCollector` `Adapter`s (including `FalconJevCollector` read-only `?mode=ro` + `PrivacyTier` isolation) against sanitized golden fixture traces; test `RSIWarehouse` and `--level L0|L1|L2` projection against `SQLiteWALStore(":memory:")`.
- **Gate `G-02` (Double-Replay & SCD2)**: Double-replay `ingest()` on identical fixtures produces `0` new rows on run 2, enforces SCD Type 2 non-overlap triggers, and preserves byte-identical `EvidenceDraft` exports.
- **Gate `G-03` (Cross-Grain Anti-Fan-Out)**: Multi-child fixture across `fact_session x fact_tool_event x fact_skill_exposure` must match independent hand-calculated expected totals with `0` delta.

---

### 2.2 `rsi_eval` (Eval & Contract Plane)

#### Module Depth & Leverage
Centralizes Zero-PII draft promotion, `open-factory-spec v0.1` execution (`scorers/` and `benchmarks/`), and fail-closed evidence verification in one `Module`. Enforces: (1) `PrivacyGuard.promote_draft()` as the sole legal `EvidenceBundle` constructor, (2) Open-Factory Execution Profile fail-closed checks, and (3) mandatory `evidenceComplete: false` / `scorable: false` (`incomplete_evidence`) whenever required evidence or 40-hex lowercase commit SHAs are missing or stale.

#### Small Interface Surface
```python
class RSIEval(Protocol):
    def promote_draft(self, draft: EvidenceDraft) -> EvidenceBundle: ...  # sole legal EvidenceBundle constructor
    def run_tier1_contract(self, skill_path: str, cases_path: str) -> EvalVerdict: ...
    def run_l2_scorers(self, bundle: EvidenceBundle, scorer_ids: tuple[str, ...]) -> ScorerReport: ...
    def run_tier2_benchmark(self, task: BenchmarkTask, profile: OpenFactoryProfile) -> BenchmarkVerdict: ...
```

#### Wire-Aligned Canonical Contracts (`rsi/schemas/rsi-evidence-bundle.schema.json`)

- **`EvidenceBundle`** (100% wire-aligned with `rsi/schemas/rsi-evidence-bundle.schema.json`; no undeclared fields such as `metrics`, `grain_manifest`, or `generated_at`):
  - **Required**: `schemaVersion` (`"rsi-spec/v1"`), `bundleId`, `evalKind`, `deviceId`, `privacyTier`, `scopeId`, `sourceObservationIds` (`minItems: 1`, unique), **`dossier`** (`SessionDossier` non-null when `evidenceComplete: true` with `zeroPiiVerified: true`; `null` permitted only when `evidenceComplete: false`), `userIntent`, `toolEvents` (ordered `{sequence, toolName, status, timestamp?, timestampUtcMs?, durationMs?, exitCode?, summary?}`), `skillVersions` (`{skillSlug, version?, commitSha?, contentSha256?}`), `artifacts` (`{diff, verifyOutput, rawPointers}`), `zeroPiiVerified` (`const: true`, set exclusively by `PrivacyGuard.promote_draft()`), `evidenceComplete`, `scorable`, `missingArtifacts`, `assembledAtUtcMs`.
  - **Optional**: `hostRole` (`primary | auxiliary`), `agentHost` (`pi | cindy | copilot_cli | claude_code | codex`), `truncated` (`const: false`), `capturedAt`.
  - **Physical Invariants**: `evidenceComplete == true => scorable == true and len(missingArtifacts) == 0 and dossier is SessionDossier (zeroPiiVerified: true) and len(artifacts.rawPointers) >= 1`; `evidenceComplete == false => scorable == false and len(missingArtifacts) >= 1`.
- **`EvidenceDraft`** (`rsi-evidence-bundle.schema.json#/$defs/evidenceDraft`):
  - **Required**: `schemaVersion`, `draftId`, `evalKind`, `deviceId`, `privacyTier`, `scopeId`, `sourceObservationIds` (`minItems: 1`), `assembledAtUtcMs`.
  - **Wire Draft Fields**: `dossier: SessionDossierDraft | null`, `zeroPiiVerified: false` (**strictly forbidden to be `true`** in any draft), `scorable: false` (`const: false`), `userIntent`, `toolEvents`, `skillVersions`, `artifacts`, `missingArtifacts`.
- **`SessionDossier`** (`rsi-evidence-bundle.schema.json#/$defs/sessionDossier`):
  - **Required**: `schemaVersion`, `dossierId`, `sessionKey` (`{deviceId, agentHost, externalSessionId}`), `privacyTier`, `scopeId`, `userIntent`, `toolSummary`, `skillExposures`, `rawPointers`, `zeroPiiVerified` (`const: true`).
  - **Optional**: `hostRole`, `startedAtUtcMs`, `endedAtUtcMs`, `turnCount`, `observationIds`.
- **`EvalVerdict` / `ScorerReport` / `BenchmarkVerdict`** *(shared promoted immutable types `EvidenceBundle`, `SessionDossier`, `ScorerReport` live in W1-C `packages/rsi/rsi_control/evidence_models.py` and are thinly re-exported by W2-A `packages/rsi/rsi_eval/models.py`)*:
  - `EvalVerdict(status: Literal["pass", "fail", "incomplete_evidence"], checks, missing_artifacts, duration_ms)`
  - `ScorerReport` (`rsi/schemas/rsi-candidate.schema.json#/$defs/scorerReport`): required wire fields `evidenceBundleId`, `scorerResults` (`minItems: 1`, each conforming to `#/$defs/scorerResult`: required `scorerSlug`, `verdict` (`scored | incomplete_evidence | error`), `label`, `score`, `passingScore`, `passed`; optional `evaluatedAtUtcMs`), `aggregateStatus` (`pass | fail | incomplete_evidence | error`), `evaluatedAtUtcMs`.
  - `BenchmarkVerdict(task_slug, repo_refs_fingerprint_sha256, status: Literal["pass", "fail", "incomplete_evidence"], metrics, worktree_receipt)`

#### Open-Factory Execution Profile (Fail-Closed Local Conformance)
1. **Upstream Syntax Preservation**: `rsi/schemas/{common,scorer,benchmark-suite,benchmark-task}.schema.json` remain 100% verbatim `open-factory-spec v0.1` compatible.
2. **Fail-Closed Capability Check**: Local `rsi_eval` validates declared `scope`, `runner`, and `worker` values against the supported local execution profile allowlist. Any unsupported cloud-shell field, unknown runner, or unsupported worker **fails closed with a hard error** rather than silently ignoring constraints or widening the scoring surface.
3. **Full `startingRepoRefs` Verification**: Every entry in `startingRepoRefs` (both shorthand `<host>:<owner>/<repo>@<sha>` and structured `{codeForge, owner, repo, ref}`) is parsed and verified to carry an exact **40-character lowercase hex** commit SHA (rejecting short SHAs, uppercase hex, or floating refs like `HEAD`/`main`). The runner computes a deterministic **`repo_refs_fingerprint_sha256`** over the canonically sorted normalized ref set and records it with `fact_benchmark_trial`.

#### Components & Injected Seams

| Component / `Seam` | Kind | Responsibility | Concrete `Implementation` / Real `Adapter`s |
| --- | --- | --- | --- |
| `PrivacyGuard` | Single authoritative guard (W1-C foundation + `rsi_eval` thin facade) | **Sole legal `promote_draft(EvidenceDraft) -> EvidenceBundle` constructor**: URL-decodes and scrubs PII, verifies raw-pointer SHA-256 integrity, enforces `PrivacyTier` (`work` / `single_repo` / `public`), and provides non-mutating `audit_payload()` mode for CI `G-05` (`RG-01`) | Canonical implementation in `packages/rsi/rsi_control/privacy_guard.py` (W1-C); `packages/rsi/rsi_eval/privacy_guard.py` re-exports/wraps the facade with **zero duplicated code** |
| `ScorerJudgePort` | Multi-Adapter `Seam` (contract-tested) — **3-Tier Adjudication Funnel** | Executes Tier-1 `eval-cases.json` assertions and L2 `open-factory-spec` `scorers/` against `scorable == true` `EvidenceBundle`s via a **3-tier funnel**: `L1` deterministic fast pass -> `L1.5` Jev fast semantic judge -> `L2` LLM judge only on grey-zone / low-margin / high-risk escalation | 1. **`L1 DeterministicRuleJudgeAdapter`** (`<10ms`; regex, schema, AST, contract-budget `Scorer`s)<br>2. **`L1.5 JevFastJudgeAdapter`** (`~0.3–1.5s`; `noul`/`choice`/`score` + `confidence`/`margin` + `grey_zone` routing)<br>3. **`L2 LLMJudgeAdapter`** (escalated **only** for `L1.5` grey-zone, low-margin, or high-risk PRs; structured rubric `Scorer` with mandatory evidence citations)<br>4. `CalibrationReplayJudgeAdapter` (offline golden-set regression replay) |
| `TasteClassifier` | Dual-domain semantic classifier (`rsi_eval`) | Classifies candidate rules and review feedback via Jev into **3 buckets** (`universal_taste \| product_taste \| one_off_context`) against `rsi/schemas/rsi-taste-rubric.schema.json`, preventing one-off context from polluting universal rules | `JevTasteClassifier` (back-filled & calibrated by `OwnerFeedbackIngestor` gold labels) |
| `ShadowTrialEvaluator` | Empirical rule-readiness evaluator (`rsi_eval`) | Runs **7–14 day Shadow trials** for candidate soft rules (recording `fact_shadow_evaluation` and reading `v_ads_shadow_rule_readiness` backed by `ods_tuning_config`) and governs **bidirectional reversible execution-tier promotion/demotion** (`llm_advisory <-> shadow_trial <-> deterministic_advisory`, changing execution cost/determinism ONLY — **never adding a 6th blocking HardConstraint category beyond `RG-01..RG-05`**) | `WarehouseShadowTrialEvaluator` (reads `ods_tuning_config` synced from `rsi/config/tuning.json`) |
| `BenchmarkWorktreeRunner` | Single local runner (delegates directly to W1-C `CleanWorktreeManager`) | Executes Tier-2 `open-factory-spec` `benchmarks/` under Open-Factory Execution Profile inside an isolated `CleanWorktree` (zero forward dependency on W3) | `GitCleanWorktreeBenchmarkRunner` (calls W1-C `packages/rsi/rsi_control/worktree_manager.py`; pins all `startingRepoRefs` 40-hex lowercase SHAs and computes `repo_refs_fingerprint_sha256`) |

---

### 2.3 `rsi_evolution` (Evolution Plane)

#### Module Depth & Leverage
Unifies all discovery tracks and delivery sinks behind two strict, schema-aligned state machines: **8-state `Candidate`** and **8x7 dual-axis `OutcomeLedger`** backed by append-only `fact_outcome_event` and deduplicated `fact_outcome_verification_exposure`. Absorbs concurrency locking (`0600` atomic write + `flock`), `PrivacyTier` routing, and non-overridable top-level `trialPolicy` (`trialStatus: "active"`, `autoMergeEnabled: false`, `enforcedAtStage: "pre_merge"`, recorded read-only via `trialPolicySnapshot.autoMergeBlockedByTrial = true` and SQL `ods_trial_policy` / `auto_merge_blocked_by_trial = 1`).

#### Small Interface Surface
```python
class RSIEvolution(Protocol):
    def discover(self, dossier_drafts: tuple[SessionDossierDraft, ...], track: str) -> tuple[Candidate, ...]: ...
    def attach_evidence_and_score(self, candidate_id: str, bundle: EvidenceBundle, scorer_result: ScorerResult | None) -> Candidate: ...
    def deliver(self, candidate_id: str, policy: DeliveryPolicy) -> DeliveryReceipt: ...
    def record_outcome_event(self, outcome_id: str, event: OutcomeEvent) -> OutcomeLedgerEntry: ...
```

#### Wire-Aligned Canonical Contracts (`rsi-candidate.schema.json` & `rsi-outcome-ledger.schema.json`)

- **`Candidate`** (strictly aligned with `rsi/schemas/rsi-candidate.schema.json` & contract matrix; `discover()` emits `status = "discovered"` with `scorerResult = None` — **never fabricating a non-empty `scorerResult` during discovery**):
  - **Identity & Provenance**: `candidateId`, `schemaVersion` (`"rsi-spec/v1"`), `originSource`, `discoveryMethod` (the contract-matrix enum: `deterministic_sql | semantic_dossier_miner | skillopt_readonly | info_flow_scanner | human_manual`), `privacyTier` (`work | single_repo | public`), `scopeId`, `targetKind` (`public_skill | private_work_skill | repo_agents_md | whole_skill_create | whole_skill_retire`), `targetRef`, `actionScope` (`in_skill_autonomous | create_new_skill | retire_whole_skill`), `requiresOwner` (physically locked `true` for `create_new_skill` / `retire_whole_skill`, `false` for `in_skill_autonomous`), `imperativeRule`, `ttlExpiresAt`.
  - **Evidence & Scoring (populated after `PrivacyGuard.promote_draft()` + `rsi_eval`)**: `evidenceBundleId` (nullable until `draft_evidence` promoted), `scorerResult` (nullable until `scored_ready` / `needs_owner_decision`).
  - **8-State `Candidate` Lifecycle**:
    ```text
    discovered
      -> draft_evidence               (EvidenceDraft assembled by rsi_warehouse)
           +-> incomplete_evidence    (PrivacyGuard.promote_draft() marks evidenceComplete=false / scorable=false)
           +-> scored_ready           (scorable=true + rsi_eval scorerResult attached, requiresOwner=false)
           +-> needs_owner_decision   (scorable=true + scorerResult attached, requiresOwner=true or human gate)
                 +-> promoted_to_outcome  (approved & linked to OutcomeLedger)
                 +-> rejected             (deterministic hard-gate fail or owner reject)
                 +-> expired              (ttlExpiresAt exceeded)
    ```
    Exact 8 states: `discovered`, `draft_evidence`, `incomplete_evidence`, `scored_ready`, `needs_owner_decision`, `promoted_to_outcome`, `rejected`, `expired`.

- **`OutcomeLedger`** (strictly aligned with `rsi/schemas/rsi-outcome-ledger.schema.json` — **dual-axis 8x7**, never single-axis `ACCEPTED/REVERTED`):
  - **Fields**: `outcomeId`, `candidateId`, `schemaVersion`, `originSource`, `privacyTier`, `scopeId`, `targetKind`, `actionScope`, `requiresOwner`, `evidenceBundleId`, `evaluationState` (8 states), `deploymentState` (7 states), `fixedCommitSha` (40-hex lowercase or `null`), `minVerificationSamples` (`>= 5`), `observedSamples` (`== len(uniqueExposureIds)`), `uniqueExposureIds` (unique), `trialDeadline`, `trialPolicySnapshot` (`autoMergeBlockedByTrial = true` read-only snapshot during 2-week trial; SQL `ods_trial_policy` + column `auto_merge_blocked_by_trial = 1`), `events` (append-only).
  - **Dual-Axis State Space (8 x 7)**:
    - `evaluationState` (8): `observed`, `confirmed`, `intervened`, `awaiting_exposure`, `preliminary`, `verified` (requires `observedSamples >= minVerificationSamples >= 5`), `inconclusive`, `no_action`.
    - `deploymentState` (7): `unchanged`, `pr_opened`, `deployed`, `rollback_requested`, `reverted`, `deploy_blocked`, `rollback_blocked`.
  - **Persistence Tables**:
    - `fact_evolution_outcome` (accumulating snapshot of current dual-axis state),
    - `fact_outcome_event` (**append-only** immutable transition log for every `evaluationState` / `deploymentState` change),
    - `fact_outcome_verification_exposure` (deduplicated `(outcome_id, exposure_id)` verification ledger backing `uniqueExposureIds` and `observedSamples`).

#### Injected Seams & Real Adapters

| `Seam` | Responsibility | Real `Adapter`s (Contract-Tested) |
| --- | --- | --- |
| `StateStore` | **Sole canonical `0600` atomic write + `flock` `Implementation`** for `Candidate` and `OutcomeLedger` persistence | 1. `AtomicFlockFileStoreAdapter` (POSIX `flock` + `0600` temp-file `fsync` + `os.replace`)<br>2. `SQLiteStateStoreAdapter` (transactional relational store backing `fact_evolution_outcome`, `fact_outcome_event`, `fact_outcome_verification_exposure`)<br>3. `InMemoryStateStoreAdapter` (deterministic isolated store for unit tests) |
| `DiscoveryTrack` | Mines local host `Observation`s / `SessionDossierDraft`s into `status="discovered"` `Candidate`s (zero fake `scorerResult`) | 1. `FastSQLDiscoveryAdapter` (deterministic zero-token SQL anomaly & friction mining)<br>2. `SlowSemanticDiscoveryAdapter` (stratified `SessionDossierDraft` semantic synthesis)<br>3. `SkillOptDiscoveryAdapter` (directly consumes warehouse `SessionDossierDraft` — zero redundant rewriting of 35 JSONL traces — with multi-Skill concurrent refinement) |
| `GreyZoneCardRenderer` | Progressive `L0` human-triage renderer (**exclusively owned by `rsi_evolution` W3-A**) | Reads `v_ads_jev_grey_zone_queue` (unioning `fact_jev_observation` and `fact_scorer_judgement`) into Top **`<=5` `L0` human adjudication cards** with `L1`/`L2` drill-down and writes owner one-click rulings back to Falcon / warehouse gold labels | `FingerprintGreyZoneCardRenderer` |
| `OwnerFeedbackIngestor` | Closed-loop taste & calibration ingestor (`rsi_evolution` W3-A) | Ingests owner PR approve / review-comment / reject / manual-edit Diff signals and `GreyZoneCardRenderer` one-click rulings back into `fact_shadow_evaluation`, `fact_jev_observation`, Falcon gold labels, and `TasteClassifier` calibration | `GitHubAndFalconFeedbackIngestor` (domain-isolated by `PrivacyTier`) |
| `DeliveryAdapter` | Routes promoted `Candidate`s to the exact sink permitted by `PrivacyTier`; enforces top-level `trialPolicy.autoMergeEnabled = false` | 1. `PublicSkillsRepoPRAdapter` (`PrivacyTier=public` -> Ready PR to `public_skills_repo`)<br>2. `PrivateWorkSkillsRepoPRAdapter` (`PrivacyTier=work` -> Ready PR to `private_work_skills_repo`)<br>3. `RepoLocalAgentsMDAdapter` (`PrivacyTier=single_repo | work | public` -> repo-local `AGENTS.md` patch/PR; it MUST enforce `target_repo_privacy_tier == candidate.privacy_tier`) |

#### PrivacyTier & Trial-Period Delivery Rules
- `PrivacyTier=work` MUST NEVER route to `public_skills_repo`; `DeliveryAdapter` re-verifies `PrivacyGuard` clearance and `zeroPiiVerified == true` before opening any PR.
- During the 2-week trial period, top-level `trialPolicy` (`trialStatus: "active"`, `autoMergeEnabled: false`, `enforcedAtStage: "pre_merge"`, `rsi-gate.schema.json` + SQL `ods_trial_policy`) locks auto-merge off at `pre_merge` and cannot be overridden by individual `Candidate` or `OutcomeLedger` records (`trialPolicySnapshot.autoMergeBlockedByTrial = true`, SQL `auto_merge_blocked_by_trial = 1`).

---

### 2.4 `rsi_control` (Control Plane)

#### Module Depth & Leverage
Owns `rsi-spec/v1` validation against `rsi/schemas/` (including `rsi-taste-rubric.schema.json` and `rsi-tuning-config.schema.json`), **Hard-vs-Soft dual-track constraint gating** (5 minimal safety/integrity Hard Constraints + non-blocking Scored Advisory Soft Constraints), externalized `rsi/config/tuning.json` knobs, the **6DQ progressive verification ladder**, **4-tier compute routing**, unidirectional compilation of the 7 orthogonal dual-host schedules, and ephemeral `CleanWorktree` lifecycle.

#### Small Interface Surface
```python
class RSIControl(Protocol):
    def validate_spec(self, spec_path: str) -> SpecValidationResult: ...
    def evaluate_gates(self, candidate: Candidate, bundle: EvidenceBundle, verdicts: EvalBundle) -> GateDecision: ...
    def compile_schedules(self, spec: RSISpecV1, target_host: Literal["primary", "auxiliary"], *, dry_run: bool = False) -> CompiledSchedulePlan: ...
    def provision_worktree(self, repo_role: str, ref_sha_40hex: str, *, dry_run: bool = False) -> CleanWorktree: ...
```

#### Sequential Pipeline Stages & Single-Implementation Components (No Pseudo-Adapters)

| Component | Modeling Pattern | Internal Stages / Responsibility |
| --- | --- | --- |
| `SpecValidator` | **2-Stage Sequential Pipeline** (W1-C leaf foundation) | **Stage 1 (Syntax)**: JSON Schema Draft 2020-12 validation strictly against `rsi/schemas/*.schema.json` (including `rsi-taste-rubric.schema.json` & `rsi-tuning-config.schema.json`).<br>**Stage 2 (Semantics & Profile)**: Verifies `hostRole` (`primary`/`auxiliary`) <-> `buddyRole` (`primary_rsi_buddy`/`auxiliary_rsi_buddy`) alignment, 4-template -> 7-instance schedule orthogonality, `PrivacyTier` routing, `actionScope <-> requiresOwner` locks, tuning knob bounds, and Open-Factory Execution Profile allowlist. |
| `evidence_models` | **Shared leaf value types** (W1-C leaf foundation) | `packages/rsi/rsi_control/evidence_models.py`: owns promoted immutable value types `EvidenceBundle`, `SessionDossier`, and `ScorerReport` (zero upward deps; thinly re-exported by W2-A `packages/rsi/rsi_eval/models.py`). |
| `PrivacyGuard` (`RG-01`) | **Single canonical guard** (W1-C leaf foundation) | `packages/rsi/rsi_control/privacy_guard.py`: sole URL-decoded Zero-PII scrubber/auditor (`audit_payload()` for W1 CI `G-05`; `promote_draft(EvidenceDraft) -> EvidenceBundle` returning W1-C `evidence_models.EvidenceBundle`, re-exported by `rsi_eval.PrivacyGuard` with zero duplicate code). |
| `CleanWorktreeManager` (`RG-04`) | **Single Git worktree manager** (W1-C leaf foundation) | `packages/rsi/rsi_control/worktree_manager.py`: creates, verifies cleanliness of, and tears down ephemeral `git worktree add --detach <40-hex-lower>` checkouts (`dry_run=True` emits planned commands without filesystem mutation); consumed directly by W2 `BenchmarkWorktreeRunner` and W3 `RSIControl`. |
| `GateEvaluator` | **Hard / Soft Dual-Track + Human Gate Pipeline** (W3-C runtime) | **Track A — Exactly 5 Blocking Hard Constraints (`RG-01`..`RG-05`, `priority 1..99`, `precedesSemanticJudge: true`)**: strictly capped at 5 safety/integrity invariants (`RG-01` Zero-PII, `RG-02` evidence completeness, `RG-03` autonomy redline, `RG-04` clean worktree, `RG-05` `trial_pr_merge_lock`); short-circuits immediately on fail or `incomplete_evidence`.<br>**Track B — Soft Constraints (Non-Blocking Scored Advisory)**: stylistic/architectural rubrics (e.g., `code-structure`, `owner-taste` `scorer.md`, `file_budget`) emit structured advisory scores and `fact_shadow_evaluation` telemetry **without ever blocking delivery**, preserving post-hoc optimization and discovery headroom; `ShadowTrialEvaluator` governs reversible **execution-tier** promotion/demotion (`llm_advisory <-> shadow_trial <-> deterministic_advisory`) to lower cost/latency **without ever granting blocking authority or adding a 6th HardConstraint**.<br>**Track C — Human Approval Gate (`RG-06`, `priority >= 100`, `enforcer: owner_approval`)**: Evaluated only after Track A passes, restricted to `create_new_skill`, `retire_whole_skill`, and `trial_pr_merge`. |
| `TuningConfig` & **6DQ / 4-Tier Compute Policy** | Externalized policy & routing (`rsi/config/tuning.json`) | 1. **Externalized Knobs (`rsi-tuning-config.schema.json`)**: centralizes L1.5 Jev `confidence`/`margin`/`grey_zone` bands, Shadow trial window (`7–14d`), `<=5` grey-zone card cap, and soft-scorer weights without code edits.<br>2. **6DQ Progressive Verification Ladder**: `D1 (<1s)` static schema/lint/cache hit -> `L1 (<5s)` `verify_runner.py` `rsi/` independent fast lane + `core_eval_cache` Case-level `(mtime, size)` fast path -> `L2 (pre-PR)` targeted `ScorerJudgePort` funnel & unit/gate tests -> `G2/L3/R1` Tier-2 `BenchmarkWorktreeRunner` + independent fresh-context Reviewer Gate + post-merge `OutcomeLedger` verification.<br>3. **4-Tier Compute Routing**: Tier-0 deterministic/SQL (`0` tokens, `<10ms`) -> Tier-1 `L1.5 JevFastJudgeAdapter` (`~0.3–1.5s`, routine triage/classification) -> Tier-2 standard-effort LLM (scoped synthesis & mechanical edits; **explicitly replaces legacy overuse of `effort: high` on mechanical roles**) -> Tier-3 high-effort reasoning (reserved strictly for L1.5 grey-zone escalation, architectural reviews, and high-risk PRs). |
| `SchedulerCompiler` | Parameterized deterministic compiler (W3-C runtime) | Unidirectionally compiles the 4 `rsi-spec/v1` declarative automation templates into 7 host-bound Cindy schedule instances (`primary` -> `primary_rsi_buddy`, `auxiliary` -> `auxiliary_rsi_buddy`); supports `dry_run=True` preflight diff and rollback snapshot export. |

#### Four Declarative Templates -> Seven Compiled Cindy Schedule Instances (Dual-Host Local Independence)

Canonical 4-template -> 7-instance schedule table (`timezone: Asia/Shanghai`, `dual_host` `staggerMinutes: 20`; zero same-Buddy same-minute overlap across any minute of the month: `fast-heal-2h` at `:20`/`:40` even hours, `daily-dw-and-slow-track` at `03:50`/`04:10`, `weekly-mine-prune-bench` at `04:30`/`04:50` Sundays, `monthly-whole-skill-gate` at `09:00` on day 1). Both `primary` and `auxiliary` run local ingest + local fast/slow discovery + local evaluation independently so `auxiliary` `work` data never leaves `auxiliary`:

| # | Compiled `instanceId` | Source `templateId` | `hostScope` | `hostRole` / `buddyRole` | Staggered Cron (`Asia/Shanghai`) | Responsibility & Privacy Boundary |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `fast-heal-2h::primary` | `fast-heal-2h` | `dual_host` | `primary` / `primary_rsi_buddy` | `20 */2 * * *` (`+0m`) | `primary` local incremental ingest + Fast-SQL deterministic healing & Tier-1/L2 local judging |
| 2 | `fast-heal-2h::auxiliary` | `fast-heal-2h` | `dual_host` | `auxiliary` / `auxiliary_rsi_buddy` | `40 */2 * * *` (`+20m`) | `auxiliary` local incremental ingest + Fast-SQL healing & local judging (`work` stays local on `auxiliary`) |
| 3 | `daily-dw-and-slow-track::primary` | `daily-dw-and-slow-track` | `dual_host` | `primary` / `primary_rsi_buddy` | `50 3 * * *` (`+0m`) | `primary` daily SQLite WAL DWS/ADS rollup + Slow-Semantic `SessionDossierDraft` discovery |
| 4 | `daily-dw-and-slow-track::auxiliary` | `daily-dw-and-slow-track` | `dual_host` | `auxiliary` / `auxiliary_rsi_buddy` | `10 4 * * *` (`+20m`) | `auxiliary` daily SQLite WAL DWS/ADS rollup + Slow-Semantic discovery (`work` never sent to `primary`) |
| 5 | `weekly-mine-prune-bench::primary` | `weekly-mine-prune-bench` | `dual_host` | `primary` / `primary_rsi_buddy` | `30 4 * * 0` (`+0m`) | `primary` weekly `SkillOptDiscoveryAdapter` mining, `OutcomeLedger` prune, & `CleanWorktree` Tier-2 benchmark |
| 6 | `weekly-mine-prune-bench::auxiliary` | `weekly-mine-prune-bench` | `dual_host` | `auxiliary` / `auxiliary_rsi_buddy` | `50 4 * * 0` (`+20m`) | `auxiliary` weekly local mining, prune, & isolated 40-hex SHA Tier-2 `BenchmarkTask` run in `CleanWorktree` |
| 7 | `monthly-whole-skill-gate::primary` | `monthly-whole-skill-gate` | `primary_only` | `primary` / `primary_rsi_buddy` | `0 9 1 * *` (`+0m`) | Monthly owner gate (`create_new_skill`/`retire_whole_skill`), dual-axis `OutcomeLedger` reconciliation, & source-gated read-only `privacy_tier = public` DWS/ADS summary pull from `auxiliary` (`work` hard-denied at source) |

---

## 3. Unified Gate Registry: `ciGateRegistry` (`G-01`..`G-06`) & `runtimeGateRegistry` (`RG-01`..`RG-06`)

RSI v2 explicitly separates **static/CI verification gates** (`ciGateRegistry`: `G-01`..`G-06`, executed at Wave Join Barriers in `tests/rsi/ci_gates/`) from **runtime governance gates** (`runtimeGateRegistry`: `RG-01`..`RG-06`, enforced live by `GateEvaluator` & `rsi-gate.schema.json`), matching `rsi/schemas/rsi-contract-matrix.json` 1:1:

### 3.1 CI & Wave-Join Gate Registry (`ciGateRegistry`: `G-01` .. `G-06`)

| Gate ID | Name | Introduced / Expanded | Deterministic Enforcement |
| --- | --- | --- | --- |
| **`G-01`** | No Legacy Imports & No-Drop DDL | W1 (all Waves) | AST + regex scan blocking legacy imports (`aidash`, `aidata`, `raven`, `gecko`, `hermes`, `multica`, `skill_retro_core`, `skill_retro_probe`, `skill_retro_diagnostic`, `multica_skills_autopilot`, `_BASELINE`), `DROP TABLE`/`DROP VIEW`, and upward/circular `rsi_warehouse -> rsi_eval` imports |
| **`G-02`** | Double-Replay Idempotency & SCD2 Integrity | W1; expanded W3 | W1: `rsi_warehouse.ingest()` double-replay (`0` drift), SQLite FK + `dim_skill_version` SCD Type 2 non-overlap triggers + 40-hex lowercase SHA checks + ADS Missing-is-Not-Zero degradation. W3 adds: `Candidate` (8-state) + `OutcomeLedger` (8x7 + `fact_outcome_event` + `fact_outcome_verification_exposure`) double-replay idempotency |
| **`G-03`** | Cross-Grain Anti-Fan-Out | W1 (all Waves) | Multi-child fixture across `fact_session x fact_tool_event x fact_skill_exposure` verified via `rsi-dw query` against independent hand-calculated expected totals (`delta == 0`) |
| **`G-04`** | Single `WarehouseStore` & Sole `rsi/schemas/` Registry | W1 (all Waves) | Blocks direct `sqlite3.connect` outside `WarehouseStore` and blocks any parallel schema files outside `rsi/schemas/` (no `schemas/rsi-spec-v1.schema.json`) |
| **`G-05`** | Full Release File-Set Zero-PII (with URL Decoding) | W1 (all Waves) | Directly invokes W1-C `PrivacyGuard.audit_payload()` (zero forward dependency on W2) over the full release file set after `urllib.parse.unquote` URL decoding for local absolute paths, emails, real UUIDs, and internal identifiers. *(Note: P0 #5 historical PII findings in baseline `origin/main` `linear-board` files are tracked in a dedicated urgent redaction PR outside this architecture foundation PR; `G-05` blocks any re-introduction.)* |
| **`G-06`** | Runtime Profile, Evidence, Dual-Host & CLI Contracts | W2; expanded W3, W4 | W2: Open-Factory Execution Profile fail-closed checks + `startingRepoRefs` 40-hex lowercase & `repo_refs_fingerprint_sha256` + `EvidenceDraft -> EvidenceBundle` anti-empty/anti-spoof `zeroPiiVerified` + non-overridable `trialPolicy` (`trialStatus="active"`, `autoMergeEnabled=false`, `enforcedAtStage="pre_merge"`, read-only `trialPolicySnapshot.autoMergeBlockedByTrial=true`, SQL `auto_merge_blocked_by_trial=1`). W3 adds: 4-template -> 7-instance compilation determinism & `auxiliary` source-side `work` denial negative tests. W4 adds: live execution of the frozen legacy CLI compatibility matrix |

### 3.2 Runtime Governance Gate Registry (`runtimeGateRegistry`: `RG-01` .. `RG-06`)

| Gate ID | Category | Gate Type | Stage | Foundation / Enforcement Wave | Runtime Responsibility |
| --- | --- | --- | --- | --- | --- |
| **`RG-01`** | `zero_pii` | `deterministic_hard_gate` | `pre_ingest` | W1-C (`PrivacyGuard`) | Fail-closed URL-decoded Zero-PII scrubber & sole `promote_draft(EvidenceDraft) -> EvidenceBundle` constructor before persistence or scoring |
| **`RG-02`** | `evidence_completeness` | `deterministic_hard_gate` | `pre_score` | W2 (`rsi_eval`) | Blocks incomplete/empty `EvidenceBundle` (`evidenceComplete=false` / `scorable=false`) from entering semantic scoring |
| **`RG-03`** | `autonomy_redline` | `deterministic_hard_gate` | `pre_dispatch` | W3 (`rsi_control` / `rsi_evolution`) | Enforces 5-row `targetKind x actionScope x privacyTier x requiresOwner` autonomy boundaries |
| **`RG-04`** | `clean_worktree` | `deterministic_hard_gate` | `pre_pr_open` | W1-C (`CleanWorktreeManager`) / W3 gate | Verifies isolated clean git worktree (`40-hex` lowercase detach) and repo verification checks prior to opening a PR |
| **`RG-05`** | `trial_pr_merge_lock` | `deterministic_hard_gate` | `pre_merge` | W3 (`GateEvaluator`) | Enforces top-level `trialPolicy` (`trialStatus="active"`, `autoMergeEnabled=false`, `enforcedAtStage="pre_merge"`) + `auto_merge_blocked_by_trial = 1` |
| **`RG-06`** | `owner_approval` | `human_approval_gate` | `pre_merge` | W3 (`GateEvaluator`) | Explicit owner approval strictly after `RG-01..RG-05` pass, restricted to `create_new_skill`, `retire_whole_skill`, and `trial_pr_merge` |

---

## 4. Frozen Legacy CLI Compatibility Matrix & Debt Retirement Inventory

### 4.1 Retained Thin CLI Compatibility Shims (Full Reconciled Subcommand Matrix)

Reconciled 1:1 against `skills/skill-retro/scripts/retro_core/cli.py` (`COMMANDS`, 19 entries), `skills/skill-retro/scripts/skill_retro_core/cli.py` (`known_subcommands`, 14 entries), and `skills/skill-contract/scripts/contract_core/core_cli.py` (`main()` dispatch table, 19 canonical + 3 aliases). Every active public entrypoint below is verified by real command execution with **argument & exit-code parity** (never `--help`-only) in Wave 4 Gate `G-06`:

| Retained Entrypoint & Source Module | Complete Subcommand Set (100% Reconciled) | Disposition & Verification Policy | Delegation Target |
| --- | --- | --- | --- |
| `skills/skill-retro/scripts/skill_retro.py` *(via `retro_core/cli.py` `COMMANDS`, all 19)* | `handoff-distill`, `effectiveness-audit`, `harvest-positive`, `instincts` (`list`, `prune`, `approve`, `reject`), `weekly-declutter`, `append`, `advance`, `list`, `precheck-exposure`, `precheck-freshness`, `outcome-ledger`, `info-flow-retro`, `ring5-escape`, `record-outcome`, `record-exposure`, `attach-evidence`, `advance-deployment`, `rebuild-outcome-index`, `verify-findings-record-outcome` | **Retained thin forwarders** (`<= 120` LOC shim; argument, JSON schema, and exit-code parity verified in `tests/rsi/compat/test_cli_compat_matrix.py`) | `rsi_warehouse` + `rsi_evolution` |
| `skills/skill-retro/scripts/skill_retro.py` *(via legacy `skill_retro_core/cli.py` `known_subcommands`, all 14)* | `probe`, `triage`, `falcon-health`, `jev-health`, `diagnose` *(also default for flag-only argv)*, `verify-findings`, `uptake-check`, `emit-briefs`, `emit-relay`, `record-m1-receipt`, `rollup`, `skill-retro`, `roi`, `skill-roi` | **Retained thin forwarders** backed by `rsi_warehouse`/`rsi_eval`/`rsi_evolution` (argument & exit-code parity verified in `G-06` W4; zero fallback to deleted `skill_retro_core/`); legacy diagnostic/autopilot scripts (`skill_retro_diagnostic.py`, `multica_skills_autopilot.py`) retired by **W4-B** | `rsi_warehouse` + `rsi_eval` + `rsi_evolution` |
| `skills/skill-contract/scripts/skill_contract.py` *(via `contract_core/core_cli.py` `main()`, all 19 canonical + 3 aliases)* | `init`, `sink-rule`, `add-case`, `eval`, `eval-target`, `description-eval`, `sync-jev-stars`, `auto-harvest-jev`, `enqueue-evolution`, `precheck-evolution`, `claim-evolution`, `complete-evolution`, `list-evolution`, `calibrate-jev` (alias: `replay-jev`), `uptake-eval`, `audit` *(also default for empty/flag-only argv)*, `version`, `versions`, `hygiene-facts` (aliases: `facts`, `inspect-json`) | **Retained thin forwarders** (`<= 120` LOC shim; argument, JSON output, and exit-code parity verified in `tests/rsi/compat/test_cli_compat_matrix.py`; zero inline regexes or direct file locking) | `rsi_eval` + `rsi_control` |

### 4.2 External Caller Migration Ownership (Stage 4.1 `W4-C`, Strictly Before Stage 4.2 `W4-B` Deletion)

| Legacy Call Site | Current Target (To Be Retired in Stage 4.2 `W4-B`) | Migration Target | Sole Owner Track |
| --- | --- | --- | --- |
| `skills/linear-board/scripts/daily_brief_core/proactive_distillation.py:336-337` | `skills/skill-retro/scripts/skill_retro_probe.py instincts approve/reject` | `skills/skill-retro/scripts/skill_retro.py instincts approve/reject` | **Wave 4 Stage 4.1 `W4-C`** |
| `skills/team-lead/scripts/multica_loop_runner.py:99,1029,1542` | Dynamic loading of `skills/retro-loop/scripts/multica_skills_autopilot.py` | Migrate off `multica_skills_autopilot.py` onto `rsi_control` / `rsi_evolution` entrypoint | **Wave 4 Stage 4.1 `W4-C`** |
| `skills/team-lead/scripts/autopilot_watchdog.py:67` | `skills/retro-loop/scripts/multica_skills_autopilot.py` | `rsi_control` / `rsi_evolution` status/schedule interface | **Wave 4 Stage 4.1 `W4-C`** |
| `skills/howto/scripts/howto_flow.py:140` | `skills/retro-loop/scripts/multica_skills_autopilot.py` | `rsi_control` / `skill_retro.py` thin CLI | **Wave 4 Stage 4.1 `W4-C`** |
| `skills/skill-contract/scripts/contract_core/core_facts.py:479` | `skills/retro-loop/scripts/multica_skills_autopilot.py` / `skill_retro_probe.py` reference | Canonical `rsi_control` / `skill_retro.py` reference | **Wave 4 Stage 4.1 `W4-C`** |
| Related unit tests & docs (`scripts/test_linear_daily_brief.py:2622`, `scripts/test_skill_retro.py:1088`, `scripts/test_retro_story_skills.py`, `scripts/test_issue_brief_skill.py`, `scripts/test_retro_loop_retro.py`, `scripts/test_fix_pseudo_skill_skills.py`, `scripts/test_skill_retro_modular.py:599`, etc.) | Legacy `skill_retro_probe.py` / `multica_skills_autopilot.py` invocations | Updated assertions targeting `skill_retro.py` & `rsi_*` interfaces; all smoke-run at W4 Join | **Wave 4 Stage 4.1 `W4-C`** |
| Active shared runtime callers (`personal-m2-assistant/scripts/m2_router_core/cli.py:7`, `knowledge-digest/scripts/digest_vault_core/common.py:42`, `my-designer/scripts/design_cases_core/shared.py:14`, `skill_runtime/git_version.py:11`, `skill_runtime/__init__.py:24`, `scripts/test_shared_skill_runtime.py`) | `skills/skill-contract/scripts/skill_runtime/fs_guard.py` | **Retain `skill_runtime/fs_guard.py` as thin compatibility adapter** (keep `is_safe_local_dir` / `safe_read_text` / `_SF_DATALESS` / `get_cached` / `put_cached`; delegate `atomic_write_json` to sole `StateStore` — zero broken external imports) | **Wave 4 Stage 4.1 `W4-A`** |

### 4.3 Complete Debt Retirement Inventory

| # | Legacy Artifact / Debt Item | Retirement Action | Replacement `Module` / Component | Target Wave |
| --- | --- | --- | --- | --- |
| 1 | `skills/skill-retro/scripts/skill_retro_core/` (all 17 files, incl. `fs_guard.py`) | Delete entire directory and remove dynamic facade re-export glue (after Stage 4.1 verification) | `rsi_warehouse` + `rsi_evolution` | Wave 4 Stage 4.2 (`W4-B`) |
| 2 | `skills/skill-retro/scripts/skill_retro_probe.py` | Delete file only after Stage 4.1 `W4-C` migrates all callers & tests (`proactive_distillation.py:336-337`, `core_facts.py:479`, tests) | `rsi_warehouse.ingest()` + `DiscoveryTrack` + `skill_retro.py` shim | Wave 4 Stage 4.1 (`W4-C`) -> Stage 4.2 (`W4-B`) |
| 3 | `skills/retro-loop/scripts/skill_retro_diagnostic.py` | Delete file; diagnostics served via `rsi-dw query` and `EvalVerdict` | `rsi_warehouse` + `rsi_eval` | Wave 4 Stage 4.2 (`W4-B`) |
| 4 | Duplicated Zero-PII & atomic-write implementations (`contract_core/core_zero_pii.py`, `skill_retro_core/fs_guard.py`, `retro_core/` scattered atomic-write helpers); **`skill_runtime/fs_guard.py` is NOT deleted** | Delete RSI-internal duplicates in Stage 4.2 (`W4-B`); in Stage 4.1 (`W4-A`) convert `skills/skill-contract/scripts/skill_runtime/fs_guard.py` into a thin compatibility adapter (preserving `is_safe_local_dir` / `safe_read_text` / `_SF_DATALESS` / `get_cached` / `put_cached`, delegating `atomic_write_json` to `StateStore`) | `rsi_control.PrivacyGuard` (`rsi_eval.PrivacyGuard` facade) + `rsi_evolution.StateStore` + thin `skill_runtime/fs_guard.py` adapter | Wave 4 Stage 4.1 (`W4-A`) -> Stage 4.2 (`W4-B`) |
| 5 | Discontinued `AIDash` coupling (imports, snapshot exporters, dashboard hooks) | Delete all references; permanently blocked by `G-01` | `rsi-dw query` + `OutcomeLedger` | Wave 4 Stage 4.2 (`W4-B`; gated from W1) |
| 6 | `skills/retro-loop/scripts/multica_skills_autopilot.py` | Delete file only after Stage 4.1 `W4-C` migrates `multica_loop_runner.py:99,1029,1542`, `autopilot_watchdog.py:67`, `howto_flow.py:140`, `core_facts.py:479` & tests | `rsi_control` + `rsi_evolution` | Wave 4 Stage 4.1 (`W4-C`) -> Stage 4.2 (`W4-B`) |
| 7 | `wat-email` / `wat-context` legacy path references (`retro_core/harvester_sources.py` & collector regexes) | Align to canonical role-based source paths and `PrivacyTier=work` routing | `rsi_warehouse.SourceCollector` + `PrivacyGuard` | Wave 1 / Wave 2 |
| 8 | `skills/skill-retro/scripts/retro_core/effectiveness.py` `_BASELINE` fake-data fallback | Delete `_BASELINE` constant and fallback branch completely | `rsi_eval` mandatory `incomplete_evidence` | Wave 4 Stage 4.2 (`W4-B`) |
| 9 | Local `$HOME` pollution (legacy unowned locks, stray caches, deprecated retro state files outside canonical state root) | Idempotent cleanup script (`scripts/rsi_home_cleanup.py`) executed with `--dry-run` then `--apply` during Wave 5 cutover | `rsi_evolution.StateStore` canonical state root | Wave 4 Stage 4.1 (`W4-C`) / Wave 5 |
