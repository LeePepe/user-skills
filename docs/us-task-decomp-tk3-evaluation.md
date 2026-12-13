# TK3 deterministic acceptance fixture

This fixture is offline and uses synthetic IDs. The executable replay is
`scripts/test_goal_queue.py::GoalQueueFeedbackGuardTests.test_tk3_o1_to_o7_replay_is_deterministic_and_labels_evidence`.

| Outcome | Acceptance evidence |
|---|---|
| O1 | Six fixed intents produce stable task IDs and dependency waves. |
| O2 | Intent-to-task mapping retains acceptance and owned-path metadata. |
| O3 | Queue execution uses the real `decompose`, `enqueue`, `next-wave`, and `set-status` CLIs. |
| O4 | Dependency ordering, completion, and drained closeout are replayed without remote state. |
| O5 | Budget checkpoints are emitted at 50/70/85/95 percent and remain deduplicated. |
| O6 | Optional batch classification distinguishes accepted JEV, uncertain fallback, and unavailable fallback. |
| O7 | Runtime evidence is redacted, deduplicated, and labeled as `host_measured`, `simulated`, or `unavailable`. |

`host_measured` means observed from the current host, `simulated` means deterministic
synthetic replay, and `unavailable` means the optional source was not reachable. No
private paths, credentials, or personal identifiers are required.

Run the preserved gates:

```text
python3 -m unittest scripts.test_goal_queue scripts.test_m2_dispatcher_retro scripts.test_verify_runner
python3 skills/skill-contract/scripts/skill_contract.py audit --all --strict
python3 skills/skill-contract/scripts/skill_contract.py eval --skill team-lead --strict
python3 skills/skill-contract/scripts/skill_contract.py eval --skill m2-dispatcher --strict
./scripts/verify
```
