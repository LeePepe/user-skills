# RSI v2 Parallel Implementation Plan (Wave 1 – Wave 5 DAG)

> Execution blueprint for building the four deep `Module`s (`rsi_warehouse`, `rsi_eval`, `rsi_evolution`, `rsi_control`), retiring legacy debt, and safely cutting over `PrimaryHost` (`hostRole = primary`) and `AuxiliaryHost` (`hostRole = auxiliary`) with zero file-ownership overlap inside any Wave.

---

## 1. Execution DAG & Parallelism Invariants

```text
Wave 1: Data Plane (SQLite WAL) & Control Foundations (SpecValidator, evidence_models, PrivacyGuard, CleanWorktreeManager)
  [W1-A: SQLite WarehouseStore, L0/L1/L2 & G-01..G-05] || [W1-B: 7 SourceCollectors (incl. FalconJev)] || [W1-C: Control Foundations — SpecValidator (+taste/tuning schemas), evidence_models.py, PrivacyGuard (RG-01) & CleanWorktreeManager (RG-04)]
                        \                                    |                                    /
                         +----> [Join Barrier 1 + Gates G-01..G-05 (G-05 calls W1-C PrivacyGuard.audit_payload) + Independent Reviewer Gate 1]
                                                             |
Wave 2: Eval Plane (PrivacyGuard Facade, L1.5 Jev, Taste, Shadow, Benchmarks) & Canonical StateStore
  [W2-A: Facade, 6DQ Fast Lane, L1.5 Jev & Taste] || [W2-B: Open-Factory, Shadow, tuning.json, Soft Scorers & Benchmarks] || [W2-C: StateStore (0600+flock)]
                        \                                    |                                    /
                         +----> [Join Barrier 2 + Gates G-01..G-06(W2) + Independent Reviewer Gate 2]
                                                             |
Wave 3: Evolution Plane (8-state Candidate, 8x7 OutcomeLedger, Grey-Zone & Compute Routing) & Control Runtime
  [W3-A: Dual-Axis FSM, Discovery, GreyZone, 4-Tier & Feedback] || [W3-B: 3 DeliveryAdapters] || [W3-C: GateEvaluator (5 Hard + Soft Advisory + RG-06) & SchedulerCompiler (4->7)]
                        \                                    |                                    /
                         +----> [Join Barrier 3 + Gates G-01..G-06(W3) + Independent Reviewer Gate 3]
                                                             |
Wave 4: Frozen CLI Shims, External Caller Migration & Staged Legacy Debt Retirement
  Stage 4.1 (Migrate & Adapt First): [W4-A: CLI Shims & skill_runtime/fs_guard.py Thin Adapter] || [W4-C: Full External Caller Migration, Tests/Docs, E2E & $HOME Cleanup]
                        \                                    |                                    /
                         +----> [Stage 4.1 Smoke Gate] ----> Stage 4.2: [W4-B: Delete Zero-Caller Legacy Files & RSI-Internal Duplicates]
                                                             |
                         +----> [Join Barrier 4 + Gates G-01..G-06(W4) + Independent Reviewer Gate 4]
                                                             |
Wave 5: Pin Pre-Cutover Worktree -> Isolated New CleanWorktree Dry-Run -> Atomic Cutover -> Post-Health Archive & 2-Week Trial
  [W5-A: Pin & Verify Pre-Cutover Legacy Worktree + Save Rollback Snapshot]
       -> [W5-B: Merge main into ISOLATED New CleanWorktree + Dual-Host Dry-Run Compile]
       -> [W5-C: Stop Old -> Start 7 Compiled Schedules -> Live Health Check (Auto-Rollback Both Hosts on Any Failure) -> Archive Old Buddy & $HOME Cleanup ONLY AFTER Healthy]
       -> [W5-D: 2-Week Trial Gate (trialPolicy.trialStatus="active", autoMergeEnabled=false, Ready PR Only)]
```

### Parallelism & Review Rules
1. **Zero File-Ownership Overlap**: Within any Wave, every Track owns a strictly disjoint file/directory set. No two concurrent Tracks may edit the same file.
2. **No Forward Wave Dependencies**: Every Wave Join Barrier executes **only** tests and modules already built in that Wave or earlier (e.g., Wave 1 Join never imports or invokes Wave 3 `rsi_evolution.discover()`).
3. **Mandatory Independent First-Principles Reviewer Gate**: At every Wave Join Barrier, an independent high-tier reviewer model audits the Wave diff in a **fresh context** against `CONTEXT.md`, `docs/adr/0001–0004`, `docs/rsi/warehouse-blueprint.md`, `rsi/schemas/`, and `docs/rsi/architecture-and-seams.md`. **Zero P0 and zero P1 findings** are mandatory before unlocking the next Wave.
4. **Fail-Closed Advancement**: Any failed Gate (`G-01`..`G-06`) or unresolved `incomplete_evidence` in contract fixtures blocks Wave promotion.

---

## 2. Unified Authoritative Gate Registry (`G-01` .. `G-06`)

Wired into `tests/rsi/ci_gates/` and aligned 1:1 with ADR-0002, Warehouse Blueprint, and the Contract Matrix:

| Gate ID | Scope & Activation | Purpose | Deterministic Verification Mechanism |
| --- | --- | --- | --- |
| **`G-01`** | **W1+** (all Waves) | Ban legacy/`AIDash` imports, circular `rsi_warehouse -> rsi_eval` imports, and `DROP TABLE`/`DROP VIEW` rebuild DDL | Static AST + regex scan (`pytest tests/rsi/ci_gates/test_g01_no_legacy_or_drop.py`) over `packages/rsi/**`, `rsi/warehouse/**`, `tests/rsi/**` |
| **`G-02`** | **W1+**; **expanded W3** | Ingestion & SCD2 double-replay idempotency (W1); `Candidate` & `OutcomeLedger` double-replay idempotency (W3) | W1 (`test_g02_warehouse_idempotency_and_scd2.py`): `rsi_warehouse.ingest()` x2 (`0` drift), FK enforcement, `dim_skill_version` SCD2 non-overlap triggers, 40-hex lowercase SHA checks, ADS Missing-is-Not-Zero degradation. W3 (`test_g02_evolution_idempotency.py`): 8-state `Candidate` + 8x7 `OutcomeLedger` + `fact_outcome_event` + `fact_outcome_verification_exposure` double-replay |
| **`G-03`** | **W1+** (all Waves) | Cross-grain anti-fan-out protection | Multi-child fixture across **`fact_session x fact_tool_event x fact_skill_exposure`** (`test_g03_anti_fanout_grains.py`) comparing `rsi-dw query` output against independent hand-calculated expected totals (`delta == 0`) |
| **`G-04`** | **W1+** (all Waves) | Single `WarehouseStore` seam & sole `rsi/schemas/` registry | AST + file-tree scan (`test_g04_single_store_and_schema_registry.py`) banning direct `sqlite3.connect` outside `WarehouseStore` and banning any parallel schema copies outside `rsi/schemas/` (e.g. `schemas/rsi-spec-v1.schema.json`) |
| **`G-05`** | **W1+** (all Waves) | Full release file-set Zero-PII check with URL decoding | Directly invokes W1-C `PrivacyGuard.audit_payload()` (`test_g05_zero_pii_release_set.py`, **zero forward dependency on W2**) over the full release file set after `urllib.parse.unquote` URL decoding for local absolute paths, real emails, hardcoded UUIDs, and internal tokens/IDs. *(Baseline `origin/main` historical PII findings in `linear-board` — P0 #5 — are handled in a dedicated urgent redaction PR outside this architecture foundation PR; `G-05` prevents any re-introduction.)* |
| **`G-06`** | **W2+**; **expanded W3, W4** | Runtime Profile, Evidence, Dual-Host & CLI Contracts | **W2**: Open-Factory Execution Profile fail-closed check (unsupported scope/runner/worker rejected), `startingRepoRefs` all 40-hex lowercase + `repo_refs_fingerprint_sha256`, `EvidenceDraft -> PrivacyGuard.promote_draft() -> EvidenceBundle` anti-empty/anti-spoof `zeroPiiVerified`, non-overridable top-level `trialPolicy` (`trialStatus="active"`, `autoMergeEnabled=false`, `enforcedAtStage="pre_merge"`, read-only `trialPolicySnapshot.autoMergeBlockedByTrial=true`, SQL `ods_trial_policy` / `auto_merge_blocked_by_trial=1`). **W3**: 4-template -> 7-instance compilation determinism (`primary`/`auxiliary` -> `primary_rsi_buddy`/`auxiliary_rsi_buddy`) & `auxiliary` source-side `work` denial negative tests. **W4**: live execution of the full frozen legacy CLI compatibility matrix (all 19 `retro_core` + 14 `skill_retro_core` + 19/22 `contract_core` subcommands) |

---

## 3. Wave-by-Wave Parallel DAG Plan

### Wave 1 — Data Plane (`rsi_warehouse`, SQLite WAL Only) & Control Foundations (`W1-C`)

| Track | Exclusive File / Directory Ownership (Zero Overlap) | Deliverables |
| --- | --- | --- |
| **W1-A: SQLite `WarehouseStore`, `L0/L1/L2` Query & CI Gates `G-01`..`G-05`** | `packages/rsi/rsi_warehouse/models.py`, `packages/rsi/rsi_warehouse/store.py`, `packages/rsi/rsi_warehouse/warehouse.py`, `packages/rsi/rsi_warehouse/cli.py`, `tests/rsi/warehouse/test_store_and_query.py`, `tests/rsi/ci_gates/test_g01_no_legacy_or_drop.py`, `tests/rsi/ci_gates/test_g02_warehouse_idempotency_and_scd2.py`, `tests/rsi/ci_gates/test_g03_anti_fanout_grains.py`, `tests/rsi/ci_gates/test_g04_single_store_and_schema_registry.py`, `tests/rsi/ci_gates/test_g05_zero_pii_release_set.py` | Single authoritative `SQLiteWALStore` (production WAL + `:memory:` test mode; connection-level `PRAGMA foreign_keys=ON` on every connection; read-only `mode=ro` + `PRAGMA query_only=ON` for `rsi-dw query --level L0\|L1\|L2` progressive disclosure; **no DuckDB adapter** per ADR-0002), synchronously carrying **`fact_candidate`**, **`fact_shadow_evaluation`**, and the 3 Meta-RSI / grey-zone / shadow ADS views (**`v_ads_rsi_meta_health`**, **`v_ads_jev_grey_zone_queue`**, **`v_ads_shadow_rule_readiness`**), `build_dossier_draft(session_ref: int \| SessionKey)` & `EvidenceDraft` (`dossier: SessionDossierDraft \| null`, `zeroPiiVerified: false`) unverified draft exporters, and Gates `G-01`..`G-05` (`G-05` invokes W1-C `PrivacyGuard.audit_payload()`) |
| **W1-B: 7 `SourceCollector` Adapters (incl. `FalconJevCollector`)** | `packages/rsi/rsi_warehouse/collectors/**` (incl. `packages/rsi/rsi_warehouse/collectors/falcon_jev.py`), `tests/rsi/warehouse/test_collectors.py`, `tests/rsi/fixtures/traces/**` | Multi-Adapter `SourceCollector` `Seam` + **7** real `Adapter`s (`Pi`, `Cindy`, `CopilotCLI`, `ClaudeCode`, `Codex`, `InfoFlow`, plus 7th adapter **`FalconJevCollector`** in `packages/rsi/rsi_warehouse/collectors/falcon_jev.py` reading `falcon.sqlite` `requests`/`questions`/`reviews` via `?mode=ro` into dedicated **`fact_jev_observation`** without forging `EvidenceBundle`s, quarantining unknown scopes to host-local `work` and never `public`), `wat-email`/`wat-context` legacy path alignment, and sanitized golden fixtures |
| **W1-C: Control Foundations — `SpecValidator`, `evidence_models`, `PrivacyGuard` (`RG-01`) & `CleanWorktreeManager` (`RG-04`)** | `packages/rsi/rsi_control/spec_models.py`, `packages/rsi/rsi_control/evidence_models.py`, `packages/rsi/rsi_control/spec_validator.py`, `packages/rsi/rsi_control/privacy_guard.py`, `packages/rsi/rsi_control/worktree_manager.py`, `tests/rsi/control/test_spec_validator.py`, `tests/rsi/control/test_privacy_guard.py`, `tests/rsi/control/test_worktree_manager.py` | Zero-upstream-dependency leaf foundations: (1) 2-stage sequential `SpecValidator` against sole registry `rsi/schemas/*.schema.json` (**synchronously validating `rsi-taste-rubric.schema.json` and `rsi-tuning-config.schema.json`**); (2) shared leaf immutable value types **`EvidenceBundle`**, **`SessionDossier`**, and **`ScorerReport`** in **`packages/rsi/rsi_control/evidence_models.py`** (eliminating any W1-C -> W2-A forward type dependency); (3) sole canonical `PrivacyGuard` (`RG-01`: `audit_payload()` for W1 `G-05` + sole legal `promote_draft(EvidenceDraft) -> EvidenceBundle` setting `zeroPiiVerified: true`); (4) `CleanWorktreeManager` (`RG-04`: isolated `git worktree add --detach <40-hex-lower>` + `dry_run=True`). **Zero parallel `schemas/` directory; zero internal overlap with W1-A/W1-B** |

- **Join Barrier 1 (Zero Forward Dependencies on W2/W3)**:
  ```bash
  pytest tests/rsi/warehouse/ \
    tests/rsi/control/test_spec_validator.py \
    tests/rsi/control/test_privacy_guard.py \
    tests/rsi/control/test_worktree_manager.py \
    tests/rsi/ci_gates/test_g01_no_legacy_or_drop.py \
    tests/rsi/ci_gates/test_g02_warehouse_idempotency_and_scd2.py \
    tests/rsi/ci_gates/test_g03_anti_fanout_grains.py \
    tests/rsi/ci_gates/test_g04_single_store_and_schema_registry.py \
    tests/rsi/ci_gates/test_g05_zero_pii_release_set.py
  python3 -m rsi_warehouse.cli query --fixture-smoke
  ```
- **Independent Reviewer Gate 1**: Fresh-context audit verifying SQLite-only `WarehouseStore`, acyclic `rsi_warehouse` (`EvidenceDraft` only), W1-C `PrivacyGuard`/`CleanWorktreeManager` leaf foundations, `G-01`..`G-05` green (`G-05` calling W1-C `PrivacyGuard.audit_payload()` with zero W2 dependency), and 0 P0/P1 findings.

---

### Wave 2 — Eval & Contract Plane (`rsi_eval`) & Canonical `StateStore`

| Track | Exclusive File / Directory Ownership (Zero Overlap) | Deliverables |
| --- | --- | --- |
| **W2-A: `rsi_eval` Facade, 6DQ Fast Lane, `JevFastJudgeAdapter` (L1.5) & `TasteClassifier`** | `packages/rsi/rsi_eval/privacy_guard.py`, `packages/rsi/rsi_eval/tier1_contract.py`, `packages/rsi/rsi_eval/models.py`, `packages/rsi/rsi_eval/jev_fast_judge.py`, `packages/rsi/rsi_eval/taste_classifier.py`, `scripts/verify_runner.py`, `skills/skill-contract/scripts/contract_core/core_eval_cache.py`, `tests/rsi/eval/test_privacy_guard_facade.py`, `tests/rsi/eval/test_tier1_contract.py`, `tests/rsi/eval/test_jev_fast_judge_and_taste.py`, `tests/rsi/ci_gates/test_g06_w2_eval_contracts.py` | Thin `rsi_eval.PrivacyGuard` facade re-exporting/wrapping W1-C `packages/rsi/rsi_control/privacy_guard.py` (**zero duplicated code**); `packages/rsi/rsi_eval/models.py` thinly re-exporting W1-C `evidence_models.py`; Tier-1 runner; **`verify_runner.py` `rsi/` independent fast lane (`<5s` 6DQ `D1/L1`)**; **`core_eval_cache.py` Case-level `(mtime, size)` fast path**; **`JevFastJudgeAdapter` (`L1.5`, `~0.3–1.5s`, `noul`/`choice`/`score` + `confidence`/`margin` + `grey_zone`)**; **`TasteClassifier`** (Jev 3-bucket `universal_taste \| product_taste \| one_off_context` against `rsi-taste-rubric.schema.json`); and `G-06` (W2) tests |
| **W2-B: Open-Factory Profile, `ShadowTrialEvaluator`, `tuning.json`, Soft `scorers/` & Tier-2 `benchmarks/`** | `packages/rsi/rsi_eval/open_factory_profile.py`, `packages/rsi/rsi_eval/scorer_port.py`, `packages/rsi/rsi_eval/benchmark_runner.py`, `packages/rsi/rsi_eval/eval_engine.py`, `packages/rsi/rsi_eval/shadow_evaluator.py`, `rsi/config/tuning.json`, `scorers/**`, `benchmarks/**`, `tests/rsi/eval/test_scorers_and_benchmarks.py`, `tests/rsi/eval/test_shadow_evaluator.py` | Open-Factory Execution Profile (fail-closed scope/runner/worker check, all `startingRepoRefs` verified as 40-hex lowercase SHAs + `repo_refs_fingerprint_sha256`), `ScorerRunner` accepting injected `Sequence[ScorerJudgePort]` (**unit-tested with stub `L1.5` adapter in W2-B so W2-B has zero intra-wave dependency on W2-A**; wired to real W2-A `JevFastJudgeAdapter` at Join Barrier 2; `ScorerRunner` calls W1-C `PrivacyGuard.promote_draft()`), **`ShadowTrialEvaluator`** (7–14 day Shadow empirical validation + bidirectional reversible `llm_advisory <-> shadow_trial <-> deterministic_advisory` execution-tier promotion/demotion without ever adding a 6th blocking hard gate), externalized **`rsi/config/tuning.json`** (synced to `ods_tuning_config` and validated against `rsi-tuning-config.schema.json`), soft-constraint (non-blocking Scored Advisory) **`code-structure` and `owner-taste` `scorer.md`**, and `GitCleanWorktreeBenchmarkRunner` calling W1-C `CleanWorktreeManager` directly (**zero forward dependency on W3**) |
| **W2-C: Canonical `StateStore` (`0600` + `flock` + Dual-Axis Tables)** | `packages/rsi/rsi_evolution/state_store.py`, `packages/rsi/rsi_evolution/models.py`, `tests/rsi/evolution/test_state_store.py` | Multi-Adapter `StateStore` `Seam` (`AtomicFlockFileStoreAdapter`, `SQLiteStateStoreAdapter`, `InMemoryStateStoreAdapter`) + wire-aligned 8-state `Candidate` and 8x7 dual-axis `OutcomeLedger` models (`fact_evolution_outcome`, append-only `fact_outcome_event`, deduplicated `fact_outcome_verification_exposure`) + multi-process `0600`/`flock` stress tests |

- **Join Barrier 2**:
  ```bash
  pytest tests/rsi/eval/ tests/rsi/evolution/test_state_store.py \
    tests/rsi/ci_gates/test_g01_*.py tests/rsi/ci_gates/test_g02_warehouse_*.py \
    tests/rsi/ci_gates/test_g03_*.py tests/rsi/ci_gates/test_g04_*.py \
    tests/rsi/ci_gates/test_g05_*.py tests/rsi/ci_gates/test_g06_w2_*.py
  ```
  Verify: (a) `EvidenceBundle` cannot be minted outside W1-C `PrivacyGuard.promote_draft()` (re-exported by `rsi_eval.PrivacyGuard`), (b) unsupported Open-Factory scope/runner/worker or non-40-hex-lowercase `startingRepoRefs` fails closed, (c) `BenchmarkWorktreeRunner` executes cleanly via W1-C `CleanWorktreeManager`, (d) top-level `trialPolicy` (`trialStatus="active"`, `autoMergeEnabled=false`, `enforcedAtStage="pre_merge"`) locks auto-merge off with read-only `trialPolicySnapshot.autoMergeBlockedByTrial=true` and SQL `ods_trial_policy` / `auto_merge_blocked_by_trial=1`.
- **Independent Reviewer Gate 2**: Fresh-context audit verifying zero circular deps, zero forward Wave deps, wire-exact schema conformance, Open-Factory Execution Profile, and 0 P0/P1 findings.

---

### Wave 3 — Evolution Plane (`rsi_evolution`) & Control Runtime (`rsi_control`)

| Track | Exclusive File / Directory Ownership (Zero Overlap) | Deliverables |
| --- | --- | --- |
| **W3-A: 8-State `Candidate`, 8x7 `OutcomeLedger`, Discovery, `GreyZoneCardRenderer`, 4-Tier Compute & `OwnerFeedbackIngestor`** | `packages/rsi/rsi_evolution/state_machine.py`, `packages/rsi/rsi_evolution/discovery/**`, `packages/rsi/rsi_evolution/grey_zone_renderer.py`, `packages/rsi/rsi_evolution/compute_router.py`, `packages/rsi/rsi_evolution/owner_feedback.py`, `tests/rsi/evolution/test_discovery_and_fsm.py`, `tests/rsi/evolution/test_grey_zone_and_feedback.py`, `tests/rsi/ci_gates/test_g02_evolution_idempotency.py` | 8-state `Candidate` FSM (`discovered -> draft_evidence -> incomplete_evidence \| scored_ready \| needs_owner_decision -> promoted_to_outcome \| rejected \| expired`; `discover()` never fabricates `scorerResult`), 8x7 dual-axis `OutcomeLedger` (`fact_outcome_event` + `fact_outcome_verification_exposure`), 3 local-host-independent `DiscoveryTrack` adapters (**refactoring `SkillOptDiscoveryAdapter` to directly consume warehouse `SessionDossierDraft` with zero redundant rewriting of 35 JSONL files + multi-Skill concurrency**), **`GreyZoneCardRenderer`** (fingerprint clustering Top `<=5` `L0` 3-line human-readable cards + one-click write-back to Falcon/warehouse gold labels), **4-tier compute routing** (`compute_router.py`, correcting mechanical roles away from unnecessary `effort: high`), **`OwnerFeedbackIngestor`** (PR approve / review-comment / reject / manual-edit Diff feedback loop), and `G-02` (W3) expansion |
| **W3-B: 3 `PrivacyTier` Delivery Adapters & Source Privacy Gate** | `packages/rsi/rsi_evolution/delivery/**`, `packages/rsi/rsi_evolution/cross_host_reader.py`, `tests/rsi/evolution/test_delivery_adapters.py` | 3 `DeliveryAdapter`s (`PublicSkillsRepoPRAdapter`, `PrivateWorkSkillsRepoPRAdapter`, `RepoLocalAgentsMDAdapter`) enforcing top-level `trialPolicy` (`trialStatus="active"`, `autoMergeEnabled=false`, `enforcedAtStage="pre_merge"`) + `auxiliary` source-side read-only gate that serves only `privacy_tier = public` DWS/ADS aggregates to `primary` and hard-denies any `work` or DWD request |
| **W3-C: Hard/Soft `GateEvaluator` (`RG-01..RG-06`) & `SchedulerCompiler`** | `packages/rsi/rsi_control/gate_evaluator.py`, `packages/rsi/rsi_control/scheduler_compiler.py`, `packages/rsi/rsi_control/control.py`, `tests/rsi/control/test_control_runtime.py`, `tests/rsi/ci_gates/test_g06_w3_dual_host_and_privacy.py` | Hard/Soft dual-track + Human `GateEvaluator` (**5 Minimal Hard Constraints `RG-01..RG-05` `priority 1..99`** strictly before non-blocking **Soft Constraints Scored Advisory** via `rsi/config/tuning.json` and `RG-06` `human_approval_gate` `>= 100`), `SchedulerCompiler` compiling the 4 canonical templates (`fast-heal-2h`, `daily-dw-and-slow-track`, `weekly-mine-prune-bench`, `monthly-whole-skill-gate`) into 7 orthogonal instances (`primary`/`auxiliary` -> `primary_rsi_buddy`/`auxiliary_rsi_buddy`) with `dry_run=True` + rollback snapshot export, wiring W1-C `CleanWorktreeManager` into `RSIControl.provision_worktree()`, and `G-06` (W3) negative tests |

- **Join Barrier 3**:
  ```bash
  pytest tests/rsi/evolution/ tests/rsi/control/ tests/rsi/ci_gates/
  ```
  Verify: (a) `G-02` double-replay passes for both warehouse and `Candidate`/`OutcomeLedger`, (b) `primary` requesting `work` raw data from `auxiliary` is hard-rejected at source, (c) 7 compiled schedules assign local ingest + local dual-track discovery independently to `primary` and `auxiliary` with zero Buddy ID collision.
- **Independent Reviewer Gate 3**: Fresh-context audit verifying dual-axis `OutcomeLedger`, local-host discovery independence, source-side privacy boundary, and 0 P0/P1 findings.

---

### Wave 4 — Frozen CLI Compatibility Shims, External Caller Migration & Staged Legacy Debt Retirement

Wave 4 executes in **two ordered stages** to eliminate delete-before-migrate breakage:
- **Stage 4.1 (Parallel: `W4-A` || `W4-C`)**: Install thin CLI forwarders + convert `skills/skill-contract/scripts/skill_runtime/fs_guard.py` into a thin compatibility adapter (`W4-A`), and migrate **all** verified external callers, unit tests, and docs off `multica_skills_autopilot.py` and `skill_retro_probe.py` (`W4-C`) with smoke verification.
- **Stage 4.2 (Sequential after Stage 4.1 green: `W4-B`)**: Delete only verified zero-caller dead legacy files and RSI-internal duplicate helpers (**never** deleting `skill_runtime/fs_guard.py`).

Every Track in Wave 4 has strictly disjoint file ownership:

| Stage & Track | Exclusive File / Directory Ownership (Zero Overlap) | Deliverables |
| --- | --- | --- |
| **Stage 4.1 · W4-A: Thin CLI Compatibility Shims & `skill_runtime/fs_guard.py` Thin Adapter** | `skills/skill-contract/scripts/skill_contract.py`, `skills/skill-retro/scripts/skill_retro.py`, `skills/skill-contract/scripts/skill_runtime/fs_guard.py`, `tests/rsi/compat/test_cli_compat_matrix.py`, `tests/rsi/ci_gates/test_g06_w4_cli_compat.py` | 1. Replace monolithic facades with thin `<= 120`-LOC forwarders implementing 100% of the reconciled CLI compatibility matrix with argument & exit-code parity: all 19 (+3 alias) `skill_contract.py` subcommands, all 19 `retro_core` subcommands, and all 14 legacy `skill_retro_core` subcommands.<br>2. **Retain `skills/skill-contract/scripts/skill_runtime/fs_guard.py`** (still imported by `personal-m2-assistant/scripts/m2_router_core/cli.py:7`, `knowledge-digest/scripts/digest_vault_core/common.py:42`, `my-designer/scripts/design_cases_core/shared.py:14`, `skill_runtime/git_version.py:11`, `skill_runtime/__init__.py:24`, and `scripts/test_shared_skill_runtime.py`) as a **thin compatibility adapter** preserving `is_safe_local_dir` / `safe_read_text` / `_SF_DATALESS` / `get_cached` / `put_cached` while delegating `atomic_write_json` to the sole canonical `StateStore` implementation (zero broken external imports) |
| **Stage 4.1 · W4-C: Full External Caller Migration, Tests/Docs, E2E & `$HOME` Cleanup** | • `skills/team-lead/scripts/multica_loop_runner.py` (`:99,1029,1542`)<br>• `skills/team-lead/scripts/autopilot_watchdog.py` (`:67`)<br>• `skills/howto/scripts/howto_flow.py` (`:140`)<br>• `skills/skill-contract/scripts/contract_core/core_facts.py` (`:479`)<br>• `skills/linear-board/scripts/daily_brief_core/proactive_distillation.py` (`:336-337`)<br>• Related unit tests & docs: `scripts/test_linear_daily_brief.py:2622`, `scripts/test_skill_retro.py:1088`, `scripts/test_retro_story_skills.py`, `scripts/test_issue_brief_skill.py`, `scripts/test_retro_loop_retro.py`, `scripts/test_fix_pseudo_skill_skills.py`, `scripts/test_skill_retro_modular.py:599`, etc.<br>• `tests/rsi/e2e/**`, `scripts/rsi_home_cleanup.py` | 1. Migrate all verified external callers off `multica_skills_autopilot.py` (including dynamic loading in `multica_loop_runner.py:99,1029,1542`, `autopilot_watchdog.py:67`, `howto_flow.py:140`, `core_facts.py:479`) and migrate `proactive_distillation.py:336-337` from `skill_retro_probe.py instincts approve/reject` to `skills/skill-retro/scripts/skill_retro.py instincts approve/reject`.<br>2. Update all related unit tests/docs and verify zero remaining references to deleted targets before unlocking Stage 4.2.<br>3. Full E2E pipeline suite (`Observation -> EvidenceDraft -> PrivacyGuard.promote_draft() -> EvidenceBundle -> Candidate -> EvalVerdict -> Ready PR -> OutcomeLedger`) & idempotent `$HOME` cleanup script (`--dry-run` / `--apply`) |
| **Stage 4.2 · W4-B: Zero-Caller Legacy & RSI-Internal Duplicate Retirement** *(runs ONLY after Stage 4.1 passes)* | **Verified zero-caller deletion/cleanup inventory** (*excludes* `skill_runtime/fs_guard.py`):<br>• `skills/skill-retro/scripts/skill_retro_core/**` (delete all 17 files incl. `skill_retro_core/fs_guard.py`)<br>• `skills/skill-retro/scripts/skill_retro_probe.py` (delete)<br>• `skills/retro-loop/scripts/skill_retro_diagnostic.py` (delete)<br>• `skills/retro-loop/scripts/multica_skills_autopilot.py` (delete)<br>• `skills/skill-retro/scripts/retro_core/effectiveness.py` (delete `_BASELINE` fake fallback)<br>• RSI-internal duplicate Zero-PII & atomic-write helpers: `skills/skill-contract/scripts/contract_core/core_zero_pii.py` and scattered atomic-write duplicates in `skills/skill-retro/scripts/retro_core/`<br>• Discontinued `AIDash` imports/hooks in `skills/retro-loop/**` & `skills/skill-retro/**` | Complete removal of all zero-caller legacy scripts, `_BASELINE` fake fallback, discontinued `AIDash` coupling, and RSI-internal Zero-PII/atomic-write duplicates while keeping `skill_runtime/fs_guard.py` intact as a thin compatibility adapter |

- **Join Barrier 4 (Live Subcommand & Migrated Caller Smoke Execution — Never `--help`-Only)**:
  ```bash
  pytest tests/rsi/ tests/test_hub_rsi_p0.py tests/test_hub_rsi_p1.py \
    scripts/test_shared_skill_runtime.py \
    scripts/test_linear_daily_brief.py \
    scripts/test_skill_retro.py \
    scripts/test_retro_story_skills.py \
    scripts/test_issue_brief_skill.py \
    scripts/test_retro_loop_retro.py \
    scripts/test_fix_pseudo_skill_skills.py \
    scripts/test_skill_retro_modular.py
  # Real subcommand execution against sanitized temp fixtures (not --help):
  pytest tests/rsi/compat/test_cli_compat_matrix.py tests/rsi/ci_gates/test_g06_w4_cli_compat.py
  python3 skills/skill-retro/scripts/skill_retro.py precheck-freshness --json
  python3 skills/skill-retro/scripts/skill_retro.py instincts list --json
  python3 skills/skill-contract/scripts/skill_contract.py hygiene-facts --json
  ```
  Verify: All 6 Gates (`G-01`..`G-06`) pass, `skill_runtime/fs_guard.py` external callers & `scripts/test_shared_skill_runtime.py` pass, all `W4-C` migrated callers & tests pass smoke verification, and zero retired dead files remain.
- **Independent Reviewer Gate 4**: Fresh-context audit verifying Stage 4.1 -> 4.2 ordering, intact `skill_runtime/fs_guard.py` thin adapter, 100% external caller migration, live CLI compatibility matrix pass, and 0 P0/P1 findings.

---

### Wave 5 — `primary` Merge, Safe Rollback-Guarded Dual-Host Cutover & 2-Week Trial

Wave 5 executes in a strict sequential barrier chain with an explicit **pre-cutover dry-run + rollback snapshot** so any failure restores the previous schedule cleanly:

1. **Step 5.1 — Pin Pre-Cutover Legacy Worktree & Verify Runnable Old Entrypoints BEFORE Updating Any Active Checkout**:
   - **Before** merging or pulling any Wave 4 commit that deletes legacy scripts (`multica_skills_autopilot.py`, `skill_retro_probe.py`, etc.) into an active checkout, pin a dedicated pre-cutover git tag/worktree on both `primary` and `auxiliary` so every currently active legacy schedule continues executing against intact runnable scripts with zero disappearance window.
   - Export and durably persist the restorable **Old Schedule & Executable Target Rollback Snapshot** (`${RSI_DATA_DIR}/cutover/rollback-snapshot-<timestamp>.json`, mode `0600`) on **both** hosts using full POSIX durability — including `fsync()` on every newly created parent/ancestor directory (e.g., `mkdir(cutover)` -> `fsync(RSI_DATA_DIR_fd)`), followed by `temp -> fsync(temp_fd) -> os.replace -> fsync(cutover_dir_fd)` — then read back and verify checksum + JSON parseability on both hosts **before** writing `PRE_COMMIT` or modifying any schedule (crash/power-loss tests cover first-time `cutover/` creation and verify Step 5.3 refuses to start unless both hosts' directory entries and snapshots are durably synced & verified readable).
2. **Step 5.2 — Merge `main` & Pre-Cutover Dual-Host Dry-Run Compile in an ISOLATED New `CleanWorktree`**:
   - Complete Wave 1–4 verification (`G-01`..`G-06` + Reviewer Gate 4), merge PR into `public_skills_repo` `main`, and check out new `main` strictly into a **separate new `CleanWorktree`** on both `primary` and `auxiliary` (never overwriting the pinned legacy worktree while legacy schedules are still active!).
   - Inside the new `CleanWorktree` on **both** `primary` and `auxiliary`, run `rsi_control.compile_schedules(spec, target_host=..., dry_run=True)`.
   - Verify all 7 compiled schedule instances, cron/stagger offsets (including collision-free `weekly-mine-prune-bench` at `30 4 * * 0` / `50 4 * * 0`), and exact 1:1 bindings (`primary` -> `primary_rsi_buddy`; `auxiliary` -> `auxiliary_rsi_buddy`) with zero ID or same-minute collision.
3. **Step 5.3 — Atomic Switch to New `CleanWorktree` + Crash-Safe Durable Cutover State (`PRE_COMMIT` -> `COMMITTED` -> `CLEANED_UP`)**:
   - **Durable Cutover State Protocol & Coordination Lock**: Both cutover writer and crash-recovery reader MUST acquire the same exclusive POSIX `flock` (`${RSI_DATA_DIR}/cutover/cutover.lock`, mode `0600`, after ensuring `cutover/` and any newly created ancestor directories are durably `fsync()`-ed in their parent directories). Every state transition of `${RSI_DATA_DIR}/cutover/cutover-<cutover_id>.json` MUST follow full POSIX crash-safe durability: write temp file in the same directory -> `fsync(temp_fd)` -> `os.replace(temp, target)` -> `fsync(parent_dir_fd)`. Step 5.3a may only begin after both hosts' Step 5.1 directory entries and rollback snapshots have passed ancestor/parent `fsync()` + read-back verification. Crash-injection tests MUST explicitly cover four fault windows: (i) first-time `cutover/` directory creation or incomplete/unsynced rollback snapshot before `PRE_COMMIT`, (ii) power loss after Step 5.3a while `PRE_COMMIT` is visible (verifying both durable snapshots restore cleanly), (iii) **between `os.replace()` and `fsync(parent_dir_fd)` of `COMMITTED`**, and (iv) during Step 5.3c cleanup. Initialize `state: "PRE_COMMIT"` with `cutover_id`, `rollback_snapshot_path`, `rollback_snapshot_sha256`, and empty per-host health receipts before Step 5.3a.
   - **Step 5.3a (Pre-Commit Switch — Legacy Buddies & `$HOME` Untouched)**: Stop legacy schedules cleanly and activate the 7 compiled orthogonal schedule instances pointing at the isolated new `CleanWorktree` (4 on `primary_rsi_buddy`: `fast-heal-2h::primary`, `daily-dw-and-slow-track::primary`, `weekly-mine-prune-bench::primary`, `monthly-whole-skill-gate::primary`; 3 staggered `+20m` on `auxiliary_rsi_buddy`: `fast-heal-2h::auxiliary`, `daily-dw-and-slow-track::auxiliary`, `weekly-mine-prune-bench::auxiliary`).
   - **Step 5.3b (Live Health Checks & Commit Persistence)**: Run live health checks on **both** hosts: (a) local warehouse ingest heartbeat, (b) zero Buddy lock contention, (c) `G-05` Zero-PII verification, and (d) source-side privacy probe confirming `primary` can read `auxiliary` `privacy_tier = public` DWS/ADS summary while `privacy_tier = work` or DWD requests are hard-denied. Once **both** hosts pass all 4 checks, write both verified health receipts and transition `cutover-<cutover_id>.json` to **`state: "COMMITTED"`** via `fsync(temp_fd)` -> `os.replace` -> `fsync(parent_dir_fd)`. No legacy Buddy archiving or `$HOME` cleanup may start until `fsync(parent_dir_fd)` succeeds.
   - **Crash / Failure Recovery Rule (Under Exclusive `cutover.lock`, Driven Strictly by the Visible On-Disk State of `cutover-<cutover_id>.json`)**:
     - If the visible on-disk state is **`PRE_COMMIT`** (crash/power-loss left `PRE_COMMIT` visible): **first stop all newly started schedules on both hosts**, then restore the saved Old Schedule Rollback Snapshot on **both** hosts pointing back to the untouched pre-cutover legacy worktree & still-live legacy Buddies, verify restored legacy entrypoints are executable, durably persist `state: "ROLLED_BACK"` (including `fsync(parent_dir_fd)`), and halt cutover.
     - If the visible on-disk state is **`COMMITTED`** (including if the writer crashed in the window **between `os.replace()` and `fsync(parent_dir_fd)`**): **first execute `fsync(parent_dir_fd)` under `cutover.lock` to seal the directory entry durably**, never roll back the committed new schedules, and resume Step 5.3c cleanup idempotently once hosts are reachable until `state: "CLEANED_UP"` is durably persisted.
   - **Step 5.3c (Post-Commit Idempotent Housekeeping — Strictly After `fsync(parent_dir_fd)` of `COMMITTED`)**: Archive legacy conflicting Buddies on both hosts, run `scripts/rsi_home_cleanup.py --dry-run` then `--apply`, and durably persist `state: "CLEANED_UP"`.
4. **Step 5.4 — 2-Week Trial Observation Gate (`trialPolicy.trialStatus = "active"`, `autoMergeEnabled = false`, Ready PR Only)**:
   - Operate for 14 consecutive days with top-level `trialPolicy` (`trialStatus: "active"`, `autoMergeEnabled: false`, `enforcedAtStage: "pre_merge"`) locking auto-merge off across all `DeliveryAdapter`s (records carry read-only `trialPolicySnapshot.autoMergeBlockedByTrial = true` and SQL `ods_trial_policy` / `auto_merge_blocked_by_trial = 1`).
   - Audit daily against the dual-axis `OutcomeLedger` (`evaluationState x deploymentState`, `observedSamples >= 5` deduplicated via `fact_outcome_verification_exposure`): deterministic hard-gate pass rate, `incomplete_evidence` rate, `0` PII findings (`G-05`), Ready PR human review precision, and live double-replay idempotency (`G-02`).
   - Exit criterion: Independent Reviewer Gate 5 sign-off on 14-day `OutcomeLedger` evidence before considering any scoped merge automation.
