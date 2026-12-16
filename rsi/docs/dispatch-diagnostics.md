# Offline dispatch diagnostics

Run the isolated synthetic demo with:

```bash
PYTHONPATH=packages/rsi python3 -m rsi_evolution.dispatch_diagnostics --json
```

Use `--input` for one explicitly selected Cindy JSONL export, `--prefix-limit K` for a blind point-in-time prefix, and `--json-out`/`--summary-out` for atomic `0600` outputs. Inputs are never read from implicit home directories; unknown source keys, traversal, symlinks, live artifacts, and protected names fail closed. Task prose is reduced to structural facets and is not retained in reports. The before/after section describes parser and diagnostic coverage only; it is not an empirical claim of operational benefit. External models and live Cindy are never invoked.
