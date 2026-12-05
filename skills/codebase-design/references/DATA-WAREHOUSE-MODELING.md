# Data Warehouse Modeling — Discovery Before Prescription

Design a project-specific warehouse blueprint, not implementation code. Start from real models and pipelines; preserve an existing warehouse's naming and working contracts rather than rebuilding it to fit a template.

## Phase 0 — Discover the actual sources

Before any prescription, inspect the authoritative main-branch ORM/DDL and read-only database introspection, ingestion pipelines, deduplication keys, derivation services, existing warehouse models, and consumers. Distinguish deployed evidence from unfinished branch work. Never assume a schema or fill discovery gaps with invented entities.

Record each structure's source, owner, mutability, row grain, natural/technical keys, freshness, privacy requirements, upstream derivation, and downstream consumers. Classify immutable events, checkpoints/snapshots, dimensions/master data, derived facts, and reusable aggregates separately. Weak discovery yields generic blueprints: stop and collect the missing evidence.

## Honest grain and multi-grain star schemas

Declare what one row represents before choosing columns or joins. Default to multiple fact tables at honest grains, supported by conformed dimensions; never join different grains as if they were interchangeable.

| Fact type | Row grain | Update contract |
|---|---|---|
| Transaction/event | One business event or line item | Immutable event key; deduplicate replay |
| Periodic snapshot | One entity per reporting period | Replace/upsert the same entity-period key |
| Accumulating snapshot | One business process instance | Update its explicit milestone dates |

List candidate keys honestly, including known collisions, nulls, and corrections. Prevent join fan-out and double counting with declared cardinalities, dimensional keys, and separate aggregation before cross-grain joins. State whether measures are additive, semi-additive across time, or non-additive; ratios must reuse their numerator/denominator definitions.

**OBT anti-pattern:** a universal One Big Table hides grain mismatches and duplicates business math. Keep reusable DWD/DWS models multi-grain/star-shaped. An ADS consumption-side OBT is acceptable only with an explicit grain, measured performance reason, refresh cost, and dimension-history policy.

## Layer responsibilities and cross-system mappings

| Standard layer | Responsibility | Medallion analogy | dbt analogy |
|---|---|---|---|
| ODS | Immutable source-aligned landing, provenance, schema evolution | bronze | raw sources, often outside dbt |
| DWD | Clean/deduplicated/redacted detailed facts at declared grain | silver | staging → intermediate |
| DIM | Conformed dimensions reused across facts | silver | staging/intermediate → dim marts |
| DWS | Reusable subject aggregates and shared metric definitions | gold, sometimes silver | intermediate → marts |
| ADS | Consumer-specific reports, products, or justified OBTs | gold | marts |

These are **analogies, not official equivalences**. Silver may contain reusable aggregates provided a non-aggregated representation remains. dbt staging is not raw landing. Layering organizes processing; it does not replace dimensional modeling. Preserve established layer names and choose ETL/ELT, batch/CDC/streaming from actual constraints, not claims that one universally replaces another.

## SSOT anti-fork redline

**Materialize from existing derivation services; never fork math.** Inventory the authoritative computation and its interface, then design warehouse adapters around its outputs. Do not copy formulas into SQL/dbt/Python or independently reconstruct derived state. If the interface cannot support materialization, propose an explicit upstream seam change before implementation.

Register each metric's owner, grain, formula source, dimensions, window/time zone, unit, null/coverage semantics, and freshness SLA. Missing collection is not zero. Keep lineage from raw source through derivation, facts, aggregate, and serving model to each consumer; privacy/redaction applies before broader serving access.

## SCD and snapshot strategies

| Strategy | Use when | Key/history contract |
|---|---|---|
| Type 1 | Correction or current-value-only attributes | Upsert natural key; previous value intentionally lost |
| Type 2 | Attribute history affects as-of analysis | Natural key + surrogate version key, valid-from/to, current flag; no overlapping intervals |
| Snapshot | Periodic observed state is sufficient | Entity + observation period/version; explicit retention and missing-period policy |

A checkpoint or fact snapshot is **not automatically a Type 2 dimension**. Distinguish entity-state observations from dimension-version history. For Type 2 joins, resolve the dimension version valid at event time, not simply the current row. Specify late-arriving dimensions and retroactive corrections.

## Incremental idempotence

- Define deterministic keys per grain: source + event ID for events; entity + reporting period for snapshots; entity + effective-from/version for SCD rows. Basenames, arrival time, or random IDs alone are not replay keys.
- Specify deduplication winner rules and stable source offsets/watermarks. Distinguish event time from ingestion time; bound overlap/lookback windows and late-data correction/backfill policies.
- Replay the same batch twice without duplicate facts, dimension versions, or metric drift. Atomically commit writes and checkpoint advancement; on failure, retry from the last committed boundary.
- Upsert or replace a bounded partition using the existing derivation interface. Preserve raw history, record deletes/tombstones and schema evolution, and avoid full destructive rebuilds as a retry strategy.

## Blueprint and phased refinement

1. Classify discovered sources and grains, then map the current structures to layers.
2. Diff current vs desired contracts: duplicated math (highest priority), missing conformed dimensions, justified materializations, SCD, lineage, quality, and idempotence gaps.
3. Produce table/model contracts, a metric register, lineage, project-specific redlines, and an ordered rollout with dependencies, rollback, and acceptance evidence.
4. Require uniqueness, not-null/validity, relationships, freshness/coverage, as-of correctness, replay, and cross-grain aggregation checks. Compare materialized outputs against the existing SSOT on representative fixtures.

Keep the result in the agreed handoff/spec location. This drawer stops at a blueprint; SQL models, materialized tables, and dbt projects require a separately approved implementation task. Different projects must yield different blueprints because their discovered sources and constraints differ.
