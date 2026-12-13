---
Status: accepted
---

# Standalone SQLite Layered RSI Warehouse

The legacy single-host warehouse is unsuitable for RSI v2: it lacks Pi and Cindy ingestion, is tightly coupled to a host application's lifecycle, relies on destructive full drop-and-rebuild cycles, and suffers from circular module dependencies. We discard both the legacy warehouse and DuckDB, and instead build a standalone SQLite (WAL mode) five-layer star-schema warehouse (`ODS` → `DWD` → `DIM` with SCD Type 2 → `DWS` → `ADS`) from first principles behind a single `WarehouseStore` seam. Wave 1 ships only one real SQLite WAL `WarehouseStore` implementation—we do not implement a rejected DuckDB adapter to manufacture a dual-adapter abstraction, and instead keep a single-interface seam solely to control locality—protected by the unified CI Gate Registry (`G-01`..`G-06`).

## Considered Options

- **Extend or fork the legacy single-host warehouse**: Patch Pi/Cindy collectors onto the existing warehouse. Rejected because host-app coupling, circular dependencies, and full drop-and-rebuild scripts make incremental, auditable RSI storage fragile and unmaintainable.
- **Adopt DuckDB as the local analytical engine (or maintain a dual SQLite/DuckDB adapter)**: Use DuckDB for columnar analytics on local session data or build a secondary DuckDB adapter behind `WarehouseStore`. Rejected because single-writer concurrency friction under simultaneous ingestion and read-only queries, extra runtime packaging overhead, and speculative multi-engine maintenance outweigh any benefit at local session scale.
- **Standalone SQLite WAL five-layer warehouse behind a single `WarehouseStore` seam with Gate Registry `G-01`..`G-06` (chosen)**: Use stdlib-native SQLite in WAL mode with incremental idempotent layering (`ODS`, `DWD`, `DIM` with SCD Type 2 history, `DWS`, `ADS`), ship a single real SQLite WAL implementation behind `WarehouseStore` in Wave 1, and enforce the unified `G-01`..`G-06` CI gates.

## Consequences

- **Clean architectural boundary without speculative adapters**: Every consumer interacts with the warehouse exclusively through the single `WarehouseStore` interface backed in Wave 1 by one real SQLite WAL implementation, preventing ad-hoc raw SQL sprawl, host-app coupling, and dead adapter code.
- **Historical fidelity without full rebuilds**: Incremental idempotent ingestion into `ODS`/`DWD` paired with SCD Type 2 `DIM` tables preserves point-in-time skill and host attributes across evaluations.
- **Concurrent local reads and writes**: SQLite WAL mode supports safe concurrent read-only inspection (including `primary_host` queries against `public` aggregated views) alongside background ingestion with zero external database daemon.
- **Unified Gate Registry (`G-01`..`G-06`) enforced on every change**:
  - **`G-01` (No legacy sources or destructive DDL)**: Fail CI if any RSI module imports/references legacy warehouse sources or uses destructive `DROP TABLE` / `DROP VIEW` statements.
  - **`G-02` (Double-replay 100% idempotence)**: Fail CI if replaying the same inputs twice alters warehouse state (Wave 1 verifies ingestion/collection; from Wave 3 onward extends to discovery and `OutcomeLedger`).
  - **`G-03` (Cross-grain anti-fan-out)**: Fail CI if joins across `fact_session × fact_tool_event × fact_skill_exposure` diverge from independently hand-computed expectations.
  - **`G-04` (Single store & schema registry)**: Fail CI if code bypasses `WarehouseStore` or defines schemas outside the single canonical `rsi/schemas/` registry.
  - **`G-05` (Zero-PII across published files)**: Fail CI if any file in the published file set contains PII, including after URL decoding.
  - **`G-06` (Execution profile & CLI compatibility)**: Fail CI if the Open-Factory execution profile contract or legacy CLI compatibility matrix is violated.
