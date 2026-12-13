---
Status: accepted
---

# Three-Layer RSI Spec with Open-Factory Eval Subset

We structure RSI v2 into three minimal planes — **Data Plane** (warehouse and evidence assembly), **Eval/Contract Plane** (scorers, benchmarks, and schemas), and **Control/Evolution Plane** (local dual-host orchestration and deterministic promotion gates). For the Eval/Contract Plane, we separate **Upstream Syntax Compatibility** from the **RSI Execution Profile**: we preserve the four upstream `open-factory-spec v0.1` JSON Schema 2020-12 contracts verbatim for MIT syntax compatibility (`scorers/`, `benchmarks/`, and related eval artifacts), while the local executor enforces a strict **RSI Execution Profile** that explicitly declares the supported subset of `scopeMode`, `workers`, `stages`, and `runner`. Encountering an unsupported cloud runner or unknown blueprint stage fails explicitly with a hard rejection error rather than silently widening the scoring scope. In addition, `startingRepoRefs` is mandatory, fully resolved and normalized to lowercase 40-hex commit SHAs, and every trial is uniquely identified by the fingerprint of its complete normalized ref set. After applying the Deletion Test, we explicitly reject porting `open-factory-spec`'s cloud factory shell (`factory.yaml`, `workers/`, `blueprint`, `runners/`, `webhooks/`) and instead define a minimal, purpose-built `rsi-spec/v1` for local dual-host orchestration and deterministic hard gates.

## Considered Options

- **Full adoption of `open-factory-spec v0.1`**: Import the entire specification including `factory.yaml`, `workers/`, `blueprint`, `runners/`, and `webhooks/`. Rejected after the Deletion Test: these abstractions model multi-tenant cloud job dispatch and webhook pipelines that add indirection without solving local dual-host privacy isolation or `CleanWorktree` verification.
- **Fully bespoke evaluation and orchestration formats**: Invent custom formats for scorers, benchmarks, and orchestration. Rejected because reinventing scorer/benchmark contracts forfeits ecosystem compatibility and weakens schema validation discipline.
- **Three-layer minimal architecture separating upstream syntax compatibility from the RSI Execution Profile (chosen)**: Preserve the four upstream `open-factory-spec v0.1` schemas verbatim for MIT syntax compatibility, enforce an explicit local **RSI Execution Profile** (fail-fast on unsupported `scopeMode`/`workers`/`stages`/`runner` and mandatory lowercase 40-hex `startingRepoRefs` ref-set fingerprinting), and keep local orchestration and deterministic hard gates inside a lean `rsi-spec/v1`.

## Consequences

- **Portable evaluation assets without silent scope drift**: Preserving the four upstream schemas verbatim maintains 100% MIT syntax compatibility with `open-factory-spec v0.1` tooling, while the **RSI Execution Profile** explicitly rejects unsupported cloud runners or unknown blueprint stages instead of silently widening what gets scored.
- **Deterministic trial provenance**: Requiring `startingRepoRefs`, resolving and normalizing every entry to lowercase 40-hex SHAs, and fingerprinting the complete ref set guarantees reproducible `CleanWorktree` baselines across trials.
- **Zero cloud-shell drag**: Rejecting `factory.yaml`, `workers/`, `blueprint`, `runners/`, and `webhooks/` keeps the local control plane small, inspectable, and free of unused distributed-runner boilerplate.
- **Clear plane boundaries**: Data storage (`Data Plane`), grading standards (`Eval/Contract Plane`), and promotion gating (`Control/Evolution Plane`) evolve independently with explicit schema contracts between them.
- **Scoped maintenance commitment**: We maintain strict conformance with both upstream schema syntax and the local **RSI Execution Profile** (enforced by `G-06`), while owning `rsi-spec/v1` internally for dual-host local control.
