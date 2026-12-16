# Offline dispatch diagnostics

Run the isolated synthetic demo with:

```bash
PYTHONPATH=packages/rsi python3 -m rsi_evolution.dispatch_diagnostics --json
```

Use `--input` for one explicitly selected Cindy JSONL export, `--prefix-limit K` for a blind point-in-time prefix, and `--json-out`/`--summary-out` for atomic `0600` outputs. Inputs are never read from implicit home directories; unknown source keys, traversal, symlinks, live artifacts, and protected names fail closed. SQLite inputs require a `sessions` table for session/privacy binding and fail closed if parsed events cannot be ingested. Session privacy is classified and stamped before dispatch extraction, while JSONL and SQLite `--blind` paths scrub outcome fields and tool-result rows without mutating source data. Task prose is reduced to structural facets and is not retained in reports. The before/after section includes a bounded legacy-parser comparator on the same isolated input; legacy L1/L2/L3 metrics are reported as N/A because those diagnostics were not implemented. Point-in-time screening applies only visible dispatch updates, and controlled recovery remains an in-memory simulation rather than an operational benefit claim. External models and live Cindy are never invoked.

Every report is privacy-audited before terminal output or either output file is written, with defense-in-depth auditing during summary rendering. SQLite `--prefix-limit` and `--blind` runs materialize only the bound, authorized visible prefix into private JSONL, so later rows cannot change the isolated cycle.

L3 compound clauses retain independent responsibility coverage per plane. Explorer slices are always read-only and no-write; stateful slices own only their facet-local write surfaces. Dependency and shared-surface edges are limited to the dispatch's privacy domain and session. Replay reports missing responsibility coverage, duplicate ownership, Pass-1 interrupt behavior, and explicit before/after risk deltas.

For non-empty same-domain L2 diagnoses, the offline path builds resolver-backed `EvidenceDraft` values from sanitized structural observations, promotes real `EvidenceBundle` values with `PrivacyGuard`, and runs the unchanged candidate-admission scorer through `RSIEvalEngine.run_l2_scorers`. The reported score measures evidence-bundle completeness only, not diagnostic correctness; warehouse skill attribution remains separate and is never fabricated.
