# RSI JSON Schema 2020-12 Contracts (`rsi/schemas/`)

This directory holds the complete JSON Schema 2020-12 contract suite and single-source-of-truth contract matrix for RSI v2, combining 4 verbatim upstream schemas from `open-factory-spec` v0.1 with `rsi-contract-matrix.json` and 8 native `rsi-spec/v1` schemas (12 `.schema.json` files in total).

## Upstream Schemas & MIT Attribution (`open-factory-spec` v0.1)

The following 4 files are vendored **verbatim** (zero modifications) from [`warpdotdev/open-factory-spec`](https://github.com/warpdotdev/open-factory-spec) at commit `a2e08ab586c0c962b19a74cec89781c8bd6f88fa` (2026-12-10) under the MIT License (`Copyright (c) 2026 Warp`). Full license text and provenance are preserved in [`LICENSE-OPEN-FACTORY-SPEC.txt`](./LICENSE-OPEN-FACTORY-SPEC.txt):

- `common.schema.json` — Shared Open Factory Spec 0.1 primitive and transport definitions.
- `scorer.schema.json` — Classification scorer frontmatter contract (`labels`, `passingScore`, `unitInterval`).
- `benchmark-suite.schema.json` — Benchmark suite manifest contract (`suite.yaml`).
- `benchmark-task.schema.json` — Benchmark task contract (`tasks/<task-slug>.yaml`).

## Single Source of Truth (`rsi-contract-matrix.json`)

[`rsi-contract-matrix.json`](./rsi-contract-matrix.json) is the authoritative machine-readable contract matrix shared across JSON Schemas, SQL warehouse DDL, documentation, and automated verification tests. It fixes:

- All canonical enums (`hostRoles`, `hostScopes`, `buddyRoles`, `hostToBuddyMap`, `privacyTiers`, `agentHosts`, `sourceKinds` including `falcon_jev`, `originSources`, `discoveryMethods`, `candidateStatuses`, `evaluationStates`, `deploymentStates`, `scorerVerdicts`, `evalKinds`, `gateStages`, `targetKinds`, `actionScopes`, `tasteScopes`, `constraintTiers`, `disclosureLevels`, `jevBands`, `judgeTiers`, `verifyLadderStages`, `shadowStatuses`).
- `targetActionPrivacyMatrix` — all legal `(targetKind, actionScope, allowedPrivacyTiers, requiresOwner, deliveryDestination)` tuples.
- `openFactoryExecutionProfile` — the locally supported execution subset of `open-factory-spec`.
- `ciGateRegistry` — unique CI verification gate IDs `G-01`..`G-06` and active rollout waves.
- `runtimeGateRegistry` — unique runtime safety gate IDs `RG-01`..`RG-06`, categories, stages, mandatory flags, and active waves.

## Open-Factory Execution Profile

While the 4 upstream schemas remain untouched, RSI v2 enforces a strict local execution profile (`openFactoryExecutionProfile` in `rsi-contract-matrix.json`):

- **Scorers**: Only `scopeMode: "task"` or explicitly registered logical targets are accepted locally. Unsupported cloud `runner` configurations and unknown `blueprint` stages are rejected fail-closed.
- **Scorer Runtime Invariants**: Label `value` entries must be unique across `labels[]`, with at least one label scoring `>= passingScore` and at least one `< passingScore`. Every scored output must satisfy the derived invariant `passed === (score >= passingScore)`.
- **Benchmarks**: `startingRepoRefs` must be non-empty and normalized to lowercase 40-hex commit SHAs (`^[0-9a-f]{40}$`). Unsupported cloud `runner` and unknown `blueprint` stage references are rejected.

## Native `rsi-spec/v1` Schemas

All core objects enforce strict extension discipline via `"additionalProperties": false` combined with `"patternProperties": { "^x-": {} }` (except closed discriminated unions such as `cadence` branches and `buddyBindings`, which forbid extra properties completely).

- `rsi-common.schema.json` — Shared `rsi-spec/v1` primitives, enums synchronized with `rsi-contract-matrix.json` (`utcEpochMs`, `cstDate`, lowercase `sha256Hex`, lowercase `commitSha40`), shared `$defs.scopePrivacyRule` (`privacyTier == "public" <=> scopeId == "global_public"`), and lossless `evidenceRef` requiring `sourceGenerationId`, `contentSha256`, `pointerUri`, and `byteStart/byteEnd` or `lineStart/lineEnd`.
- `rsi-automation.schema.json` — Dual-host declarative automation template with `buddyBindings`, dual-host `staggerMinutes` bounds `[5, 55]`, and 3 closed `cadence` `oneOf` branches (`cron`, `interval`, `manual_or_event`).
- `rsi-evidence-bundle.schema.json` — PrivacyGuard-promoted `EvidenceBundle` (root), pre-promotion `evidenceDraft` (`$defs.evidenceDraft`), pre-promotion `sessionDossierDraft` (`$defs.sessionDossierDraft`), and promoted composite-keyed `sessionDossier` (`$defs.sessionDossier`) using `sessionKey {deviceId, agentHost, externalSessionId}`.
- `rsi-candidate.schema.json` — Unified `Candidate` model with `originSource`, `discoveryMethod`, unified 8-state `candidateStatus`, `scopePrivacyRule`, full `targetKind × actionScope × privacyTier × requiresOwner` cross-locks, staged `scorerResult` locks, and optional Phase 1.5 fields (`tasteScope`, `constraintTier`, `jevPrecheck`).
- `rsi-gate.schema.json` — Hybrid gate manifest with non-overridable top-level `trialPolicy` (`trialStatus: active` locks `autoMergeEnabled: false`), `deterministicHardGates` (`minItems: 5` with mandatory `contains` + per-category `stage` locks), `humanApprovalGates` (`minItems: 3` with mandatory `contains` locks for `create_new_skill`, `retire_whole_skill`, `trial_pr_merge` and `post_deploy` physically forbidden), plus optional non-blocking `softAdvisoryGates` (`blocking: false`, `constraintTier: "soft_advisory"`) and `shadowTrialGates` (`blocking: false`, `constraintTier: "shadow_trial"`, `shadowMinDays >= 7`).
- `rsi-outcome-ledger.schema.json` — Unified dual-axis `OutcomeLedger` (8 `evaluationState` × 7 `deploymentState`), `scopePrivacyRule`, read-only `trialPolicySnapshot`, and SQL-round-trip-aligned append-only `events` (`fact_outcome_event`).
- `rsi-taste-rubric.schema.json` — Declarative taste rubric contract (`universal_taste | product_taste`; `one_off_context` forbidden from persistence) with `constraintTier` locked to `soft_advisory`, `scopePrivacyRule` + `tasteScope × privacyTier × scopeId` cross-locks, non-empty `principles`, and structured `jevQuestions` (`noul | choice | score`).
- `rsi-tuning-config.schema.json` — Externalized Meta-RSI tuning profile governing `defaultDisclosureLevel`, `jevGreyZoneBounds` (`0.30/0.70/0.25` defaults), `slowTrackSampling`, `shadowPolicy` (`minShadowDays >= 7`, `maxShadowDays <= 30`, `demoteZeroHitDays >= 14`), `greyZoneCardBudget` (`maxCardsPerBatch` in `1..10`), and 4-tier `modelTierRouting` (`L1_deterministic`, `L15_jev`, `L2_fast_semantic`, `L3_frontier_review`).

## Cross-File Invariants

1. **Dual-Host Role Alignment & Closed Cadence (`rsi-automation.schema.json`)**
   - `primary_only` binds exclusively `buddyBindings.primary = "primary_rsi_buddy"`; `auxiliary_only` binds exclusively `buddyBindings.auxiliary = "auxiliary_rsi_buddy"`; `dual_host` binds both and enforces `staggerMinutes` in `[5, 55]` (forbidding `0` and hourly multiples).
   - `cadence` uses 3 closed `oneOf` object schemas (`cron`, `interval`, `manual_or_event`), rejecting mixed payloads.
2. **Unified `privacyTier × scopeId` Isolation & Anti-Empty-Bundle Promotion (`rsi-common.schema.json`, `rsi-evidence-bundle.schema.json`, `rsi-candidate.schema.json`, `rsi-outcome-ledger.schema.json`)**
   - Shared `rsi-common.schema.json#/$defs/scopePrivacyRule` is enforced on `sessionDossierDraft`, `sessionDossier`, `evidenceDraft`, `EvidenceBundle`, `Candidate`, and `OutcomeLedger`, matching SQL `CHECK` constraints 100%: `privacyTier == "public"` requires `scopeId == "global_public"`, while non-public tiers forbid `scopeId == "global_public"`.
   - Pre-promotion `sessionDossierDraft` and `evidenceDraft` lock `zeroPiiVerified` to `false` (or omitted) and `scorable: false`; `evidenceDraft.dossier` references `sessionDossierDraft` (or `null`), with composite `sessionKey {deviceId, agentHost, externalSessionId}`.
   - Promoted `EvidenceBundle` locks `zeroPiiVerified: true`. When `evidenceComplete == true`, `scorable` is locked to `true`, `missingArtifacts` must be empty, `dossier` must conform to promoted `sessionDossier` (`zeroPiiVerified: true`), and `artifacts.rawPointers` must be non-empty; for `skill_edit_review` and `pr_quality_review`, `artifacts.diff` and `artifacts.verifyOutput` must also be non-empty strings. When `evidenceComplete == false`, `scorable` is locked to `false` and `missingArtifacts` must have `minItems: 1`.
3. **Target × Action × Privacy × Owner & Staged Scorer Locks (`rsi-candidate.schema.json`)**
   - Every `targetKind` is cross-locked against its allowed `privacyTier`, `actionScope`, and `requiresOwner` matching `targetActionPrivacyMatrix`, alongside `scopePrivacyRule`.
   - `status` in `["scored_ready", "promoted_to_outcome"]` requires non-null `evidenceBundleId` and `scorerResult.verdict == "scored"`. `status == "incomplete_evidence"` requires `scorerResult == null` or `verdict == "incomplete_evidence"` with `score == null` and `passed == null`.
   - Runtime validators must additionally enforce unique scorer config/label values and `passed === (score >= passingScore)`.
4. **Deterministic Hard Gates Before Semantic Judges & Non-Overridable Trial Policy (`rsi-gate.schema.json`, `rsi-contract-matrix.json`)**
   - Top-level `trialPolicy` (`trialPeriodDays >= 1`, `trialStatus in ["active", "graduated"]`, `autoMergeEnabled`, `enforcedAtStage == "pre_merge"`) physically locks `autoMergeEnabled: false` whenever `trialStatus == "active"`, and cannot be overridden by individual ledger records.
   - `deterministicHardGates` (`minItems: 5`) uses JSON Schema 2020-12 `allOf` + `contains` and per-category `$defs.deterministicHardGate` locks to guarantee that all 5 mandatory hard gates are present with `mandatory: true`, `enabled: true`, priority in `[1, 99]`, and their exact `runtimeGateRegistry` execution stage: `zero_pii` (`pre_ingest`), `evidence_completeness` (`pre_score`), `autonomy_redline` (`pre_dispatch`), `clean_worktree` (`pre_pr_open`), and `trial_pr_merge_lock` (`pre_merge`).
   - `humanApprovalGates` (`minItems: 3`) physically forbids `post_deploy` on `$defs.humanApprovalGate.stage` (`enum: ["pre_dispatch", "pre_pr_open", "pre_merge"]`), locks `trial_pr_merge` strictly to `pre_merge`, and uses `allOf` + `contains` to guarantee all 3 owner approval scopes (`create_new_skill`, `retire_whole_skill`, `trial_pr_merge`) are present and `enabled: true`, each declaring `requiresHardGateIds` (`minItems: 1`). Runtime validators must enforce globally unique gate IDs and that every referenced hard gate has `stage <= humanGate.stage`.
   - In `rsi-contract-matrix.json#runtimeGateRegistry`, `RG-01` (`zero_pii`) and `RG-04` (`clean_worktree`) activate in `Wave 1`, `RG-02` (`evidence_completeness`) in `Wave 2`, and `RG-03`/`RG-05`/`RG-06` in `Wave 3` to eliminate forward wave dependencies, with `RG-06` explicitly mirroring the allowed `pre_dispatch`/`pre_pr_open`/`pre_merge` stages and `trial_pr_merge -> pre_merge` lock.
5. **Dual-Axis Outcome Verification Floor & Lossless Event Round-Trip (`rsi-outcome-ledger.schema.json`)**
   - `evidenceBundleId` must be non-null for `confirmed`, `intervened`, `awaiting_exposure`, `preliminary`, and `verified` on both the root ledger and each `$defs.ledgerEvent`.
   - `trialDeadline` (`fact_evolution_outcome.trial_deadline_utc_ms`), `$defs.trialPolicySnapshot` (`autoMergeBlockedByTrial`, `trialPeriodDays`, `enforcedAtStage`), and every `$defs.ledgerEvent` (`eventId`, `eventSeq >= 1`, `actor`, `fromEvaluationState`, `toEvaluationState`, `fromDeploymentState`, `toDeploymentState`, `evidenceBundleId`, `occurredAtUtcMs`, plus optional/nullable `reason` and `evidenceRef`) align 1:1 with `fact_evolution_outcome` / `fact_outcome_event` for lossless JSON ↔ SQL round-trips.
   - `evaluationState` in `["preliminary", "verified"]` requires `deploymentState == "deployed"`, non-null lowercase 40-hex `fixedCommitSha`, `uniqueExposureIds.length >= 5`, and `observedSamples >= 5`.
   - Runtime validators must additionally verify `observedSamples == len(uniqueExposureIds)`, `observedSamples >= minVerificationSamples`, and append-only `events` monotonicity.
6. **Taste Rubric Isolation, Soft/Shadow Non-Blocking Locks, & Externalized Meta-RSI Knobs (`rsi-taste-rubric.schema.json`, `rsi-gate.schema.json`, `rsi-tuning-config.schema.json`, `rsi-candidate.schema.json`)**
   - `rsi-taste-rubric.schema.json` restricts `tasteScope` to `universal_taste | product_taste` (physically rejecting `one_off_context`), locks `constraintTier` to `"soft_advisory"` (preventing taste rubrics from bypassing shadow trials into hard blocking), and cross-locks `universal_taste => privacyTier == "public" && scopeId == "global_public"` and `product_taste => privacyTier != "public" && scopeId != "global_public"` alongside `scopePrivacyRule`.
   - `rsi-gate.schema.json` preserves all 5 mandatory `deterministicHardGates` and 3 mandatory `humanApprovalGates` locks unchanged, while adding optional `softAdvisoryGates` (`blocking: false`, `constraintTier: "soft_advisory"`) and `shadowTrialGates` (`blocking: false`, `constraintTier: "shadow_trial"`, `shadowMinDays >= 7`) so advisory and shadow rules can never masquerade as blocking gates.
   - `rsi-tuning-config.schema.json` externalizes all Meta-RSI tuning parameters (`defaultDisclosureLevel`, `jevGreyZoneBounds`, `slowTrackSampling`, `shadowPolicy`, `greyZoneCardBudget`, `modelTierRouting`) with strict range bounds (`minShadowDays >= 7`, `maxShadowDays <= 30`, `demoteZeroHitDays >= 14`, `maxCardsPerBatch` in `1..10`).
   - `rsi-candidate.schema.json` adds optional `tasteScope`, `constraintTier`, and `jevPrecheck` (`jevRequestId`, `jevFingerprintSha256`, `confidence`, `margin`, `band`, `greyZoneEscalated`) while keeping `$defs.scorerResult` and `$defs.scorerReport` 100% backward-compatible.
7. **Zero-PII Boundary (All Files)**
   - No real usernames, absolute local host paths, company/colleague names, or internal session/bot identifiers may appear in schema definitions, examples, or conforming public-tier documents.
