---
name: cindy-runtime
description: "Select and compose native Cindy runtime primitives for async subagents, persistent worker teams, cross-session handoff, scheduling, remote compute, and rich delivery. Use for Cindy-native orchestration or capability routing. Not for business logic, M2/M3 policy, or product implementation."
---

# Cindy Runtime

Use this skill when the host exposes Cindy-native runtime primitives. Keep the plan portable: select the smallest primitive that satisfies the scenario, validate the plan with the advisor CLI, and end the turn when work is dispatched.

## Routing

- Ephemeral independent task -> `cindy_subagent` with `async: true`; fan out at most 8 tasks. Do not build same-turn `sleep` or `wait` loops.
- Persistent batch/team -> `cindy_orca`: create a Lead+Worker team, then use `create_workers` for 2–32 workers. On quota/model errors use `set_worker_runtime`; do not archive workers. Never poll `read_worker` or `worker_status`.
- Existing user-visible session -> `cindy_helper.send_to_session` with `jump` and `target_session_id`. Use `create` only for an independent workflow the user should see. Preserve `use_worktree`, `base_ref`, `silent`, and `model_group` explicitly when relevant.
- Delayed work -> `cindy_scheduler`; prefer `schedule_set_pre_run_hook` with a zero-token precheck (exit 2 idle, exit 0 actionable). On closeout, call `schedule_delete` before the wake-up. Use `device` for cross-device schedules.
- Remote execution -> call `list_machines` first. Keep logical `device` distinct from `provider_device_id`; use `wake_machine` or `request_remote_control` as needed. Use `cindy_ssh`, never raw `ssh`; report `host_key_changed` as a host-key issue, not a password error.
- Rich output/questions -> read the rich-delivery drawer. Check `get_capabilities({key: "rich-answers"})` before advanced operations.

## Handoff contract

`send_to_session` must return or preserve a `delivery_id`. Render user-visible links as `[title](sessionUrl)`. If delivery is `DELIVERY_UNKNOWN`, consult delivery history by `delivery_id` before resending; never blindly duplicate. End the turn after dispatch and await callback/reply rather than polling.

## CLI gate

```bash
python3 skills/cindy-runtime/scripts/cindy_runtime_advisor.py recommend --scenario ephemeral_check --json
python3 skills/cindy-runtime/scripts/cindy_runtime_advisor.py audit-plan --input plan.json --json
```

`audit-plan` is fail-closed for sync polling, ephemeral session creation, serial worker creation, worker polling, blind unknown-delivery resend, raw SSH, and scheduled polling without a precheck. Read only the drawer that matches the selected primitive:

- [Concurrency and handoff](references/concurrency-and-handoff.md)
- [Scheduling and remote](references/scheduling-and-remote.md)
- [Rich delivery and questions](references/rich-delivery-and-questions.md)
- [eval-cases.json](references/eval-cases.json)
