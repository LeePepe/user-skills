# Offline dispatch diagnostics

Run the isolated synthetic demo with:

```bash
PYTHONPATH=packages/rsi python3 -m rsi_evolution.dispatch_diagnostics --json
```

Use `--input` for one explicitly selected Cindy JSONL export, `--prefix-limit K` for a blind point-in-time prefix, and `--json-out`/`--summary-out` for atomic `0600` outputs. Inputs are never read from implicit home directories; unknown source keys, traversal, symlinks, live artifacts, and protected names fail closed. SQLite inputs require a `sessions` table for session/privacy binding and fail closed if parsed events cannot be ingested. Task prose is reduced to structural facets and is not retained in reports. The before/after section includes a bounded legacy-parser comparator on the same isolated input; legacy L1/L2/L3 metrics are reported as N/A because those diagnostics were not implemented. Point-in-time screening applies only visible dispatch updates, and controlled recovery remains an in-memory simulation rather than an operational benefit claim. External models and live Cindy are never invoked.
