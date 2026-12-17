# TL Orchestration Policy Comparison

The harness compares the locked baseline queue entrypoint with the candidate
`tl-orchestration-v2` entrypoint through the same offline, isolated executor.
It creates private `HOME` and workspace directories, disables synchronization,
loads baseline files with `git show`, and performs no network or LLM calls by
default.

## Run

```bash
PYTHONPATH=packages/rsi python3 -B -m rsi_eval.tl_ab_harness \
  --json-out comparison.json \
  --markdown-out comparison.md
```

Run one deterministic fault variant with `--variant S1_timeout`. The suite
contains all six frozen variants: `S1_slow`, `S1_timeout`, `S2_nominal`,
`S2_tight_budget`, `S3_steer_interrupt_replay`, and `S3_double_replay`.

`--baseline-ref` defaults to the frozen baseline commit. The JSON records the
SHA-256 content fingerprint of each loaded Arm A and Arm B file.

## Metric model

`MetricRegistry.default()` registers the 19 pre-registered metrics. Tier-0
correctness, dependency, collision, duplicate-write, Explorer-write, and
privacy gates are evaluated before efficiency. Comparison is directional per
metric, reports `B - A`, keeps failed/timed-out latency as `null`/`unknown`,
and never emits a weighted pass score. Provenance keeps measured,
deterministic-executor, real-model, and synthetic-fault tracks explicit.

JSON and Markdown outputs are audited by `PrivacyGuard` before atomic `0600`
writes. Both arms execute captured queue task payloads through the same offline
executor; Arm A receives only the scenario `unit_ids` annotation that its frozen
`next-wave` format omits.

## Add a metric without changing policy code

Implement the `MetricPlugin` attributes plus
`compute(trial: Mapping[str, Any]) -> dict`. The included
`CheckpointCoverageMetric` is intentionally not part of the default 19.
Register it dynamically:

```bash
PYTHONPATH=packages/rsi python3 -B -m rsi_eval.tl_ab_harness \
  --extra-metric-module rsi_eval.policy_comparison:CheckpointCoverageMetric
```

An external module may expose any zero-argument factory using the same
`module:factory` interface. No edit to `goal-queue.py`,
`orchestration_policy.py`, or the core comparison loop is required.

Externally captured real-model plans can be supplied with
`--real-model-plans-json`; they are allowlist-validated, capped at six trials,
and executed as data. The harness itself never invokes a model.
