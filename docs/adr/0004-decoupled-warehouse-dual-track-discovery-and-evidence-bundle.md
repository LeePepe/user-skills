---
Status: accepted
---

# Decoupled Warehouse, Dual-Track Discovery, and EvidenceBundle Contract

We strictly decouple the data warehouse (structured information organization and on-demand composable supply) from anomaly discovery and self-healing diagnosis. Consumers query the warehouse through three entry points: (1) free-form composable queries across warehouse layers, (2) a zero-token SQL hard-signal fast track over `DWS`/`ADS` for objective regressions and failure spikes, and (3) a low-cost stratified-sampling semantic slow track that scans `SessionDossier` records to surface subtle behavioral or workflow friction invisible to hard metrics. Across candidates and `OutcomeLedger` records, we explicitly separate **data origin** (`origin_source`: `fast_sql | slow_semantic | skillopt_mine | info_flow | manual`) from **discovery method** (`discovery_method`) so that manual or information-flow candidates never lose provenance after entering `OutcomeLedger`.

To eliminate circular dependencies between the warehouse and evaluation layers, evidence promotion follows a strict unidirectional pipeline: `EvidenceDraft -> PrivacyGuard -> EvidenceBundle`. The warehouse assembles an `EvidenceDraft`, the single `PrivacyGuard` validates and promotes it into an immutable, non-truncated `EvidenceBundle`, and only a promoted `EvidenceBundle` may enter persistence or evaluation. The scoring entry point must independently parse and validate all mandatory artifacts and their contents rather than trusting producer self-reported booleans; if any mandatory artifact is missing or fails validation, the evaluator fails closed with `verdict = incomplete_evidence` (`score = null`, `passed = null`).

## Considered Options

- **Embed anomaly detection inside warehouse ETL**: Compute alerts and candidate proposals during ingestion. Rejected because it couples stable storage schemas to volatile heuristics and prevents retroactive discovery when new failure modes are defined.
- **LLM-only scanning over raw logs or truncated excerpts**: Feed raw or clipped transcripts directly into model judges. Rejected because token cost scales poorly and truncated context produces ungrounded, noisy verdicts.
- **SQL-only hard-signal detection**: Trigger candidates exclusively from deterministic metric thresholds. Rejected because semantic drift, redundant tool loops, and subtle instruction misunderstandings rarely trip hard error counters.
- **Collapse origin and discovery method into one field or let producers self-attest bundle completeness**: Overload a single source tag and accept producer boolean flags during scoring. Rejected because `manual` and `info_flow` entries lose provenance in `OutcomeLedger`, and trusting self-reported booleans allows incomplete bundles to bypass fail-closed grading.
- **Decoupled warehouse with dual-track discovery, separated `origin_source`/`discovery_method`, and unidirectional `EvidenceDraft -> PrivacyGuard -> EvidenceBundle` (chosen)**: Keep the warehouse neutral, preserve full provenance across all five `origin_source` channels, enforce acyclic privacy promotion before persistence/evaluation, and require independent artifact verification at the scoring entry point.

## Consequences

- **Reusable, domain-neutral warehouse**: Adding or retiring discovery heuristics never requires rewriting `ODS`/`DWD`/`DIM` pipelines.
- **Balanced cost and recall**: Zero-token SQL fast tracks catch objective regressions immediately at negligible cost, while stratified `SessionDossier` sampling captures qualitative failures within a bounded token budget.
- **Lossless provenance in `OutcomeLedger`**: Separating `origin_source` (`fast_sql | slow_semantic | skillopt_mine | info_flow | manual`) from `discovery_method` guarantees that manual and `info_flow` candidates retain unambiguous lineage alongside automated discovery tracks.
- **Acyclic evidence flow**: Routing `EvidenceDraft -> PrivacyGuard -> EvidenceBundle` unidirectionally removes any circular dependency between warehouse assembly and evaluation contracts.
- **Fail-closed, zero-trust scoring integrity**: Because the scoring entry point independently parses and validates mandatory artifacts and contents—never trusting producer self-reported booleans—missing or malformed evidence always yields `verdict = incomplete_evidence` (`score = null`, `passed = null`), surfacing instrumentation gaps as actionable data-plane defects.
