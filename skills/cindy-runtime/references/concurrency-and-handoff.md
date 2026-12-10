# Concurrency and handoff

## Ephemeral work

Use `cindy_subagent` for a bounded, independent task. Set `async: true` so the parent turn remains non-blocking. Fan out no more than 8 tasks. Do not add a same-turn `sleep`, `wait`, or status-poll loop; dispatch and end the turn.

## Persistent teams

Use `cindy_orca` when work needs a persistent Lead+Worker team or a larger batch. Create the team first, then call `create_workers` with 2–32 workers. A quota or model error is a runtime selection problem: call `set_worker_runtime` with a supported runtime and preserve the workers. Do not archive workers to recover from a quota error. Do not poll `read_worker` or `worker_status`; consume callbacks, receipts, or the host's completion signal.

## Session handoff

For an already existing user-visible session, call `cindy_helper.send_to_session` with `jump` and `target_session_id`. `create` is reserved for a new independent workflow that should appear to the user. Keep `use_worktree`, `base_ref`, `silent`, and `model_group` in the request when the caller supplied them.

Return a stable `delivery_id` and a user-facing `[title](sessionUrl)` link. If the result is `DELIVERY_UNKNOWN`, look up delivery history by `delivery_id` before retrying. A resend is allowed only after history proves delivery did not occur. End the turn after dispatch and await a callback or reply.

## Validation

Use the advisor CLI before applying a generated plan:

```bash
python3 skills/cindy-runtime/scripts/cindy_runtime_advisor.py audit-plan --input plan.json --json
```
