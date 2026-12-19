# M3 Orchestration Contract (L1)

`personal-m2-assistant` is the M3 ingress only when the Owner explicitly selected M3. Otherwise the caller is a Domain M2. This contract is a deterministic boundary check for routed M3 turns; it does not decide whether an M2 should hot-append or create a new Goal.

## Allowed M3 work

1. Classify the business topic and select or create the target **Domain M2**.
2. Add only verified context pointers (`rag_context_hint`) and preserve the target-specific `sub_prompt`.
3. Dispatch through the selected runtime adapter. With `--transport cindy`, M3 may create or jump to a local Cindy **M2** session.
4. Return a plan/receipt and wait for the M2 callback. Cindy delivery must retain `delivery_id`; `DELIVERY_UNKNOWN` is reconciled before any retry.

A routed instruction is formatted as:

```text
[RAG/context hint]
<optional, short, verified pointers>

[Dispatched instruction]
<self-contained instruction for this one Domain M2>
```

The hint is optional and must be factual. The instruction must not silently replace a target-specific prompt with the aggregate M3 message.

## Hard boundaries

- Default role is M2. Only explicit Owner M3 metadata or an explicit M3 entry may activate M3 behavior.
- M3 routes to Domain M2; it does not dispatch a direct M1, writer, reviewer, or Team Lead task.
- M3 does not implement product code, run build/test work as the implementation owner, choose a Layer-1 taste decision, or pre-decide Hot-Append versus a new Goal. Those decisions belong to the receiving M2-Dispatcher/Owner gate.
- A Cindy M2 is not an M1 runtime. Once a Goal and Plan are approved for implementation, M1 runs in Herdr via the normal `herdr-dispatch.sh --role team_lead` path. Never create M1 in Cindy with `send_to_session`.
- `--plan` is read-only. `--apply` requires the existing Owner approval gate and must preserve the same target-specific prompts.

## Config-Driven Surface & Policy Contract

- Shared config priority: split directory (`--surface-config-dir` > `M2_ROUTER_CONFIG_DIR` > `~/.config/m2-router/` loading `policy.yaml` + `surfaces/*.yaml`) > legacy single file (`--surface-config` > `M2_ROUTER_SURFACES_CONFIG` > `~/.config/m2-router/surfaces.yaml`) > built-in defaults (zero-crash fallback). See [`surface-config-example/policy.yaml`](surface-config-example/policy.yaml) + `surface-config-example/surfaces/{orca,cindy,herdr}.yaml` + [`orca-bot-base.md`](surface-config-example/surfaces/orca-bot-base.md) (and legacy [`surfaces.example.yaml`](surfaces.example.yaml)); `--init-surface-config` initializes `.yaml` and `.md` templates idempotently (never YAML-parsing `.md`).
- Canonical roles, `policy.role_enforcement` & per-surface `role_dispatch`: roles inherit from `skills/team-lead/references/runtime-profiles.yaml` (`gateway.groups` / `tiers`, fallback to `policy.yaml` `roles_ref.canonical_roles`). `policy.role_enforcement` declares strict role separation, planner->read-only leaf `explorer` fanout (`max_fanout=4`, no nesting), Two-Level Plan Contract (Level-1 frozen contracts/disjoint `Owned Paths` reviewed by cross-vendor `planner_reviewer`; Level-2 local micro-plan by parallel `writer`s with `self_merge_allowed=false`), and cross-vendor `code_reviewer`. Orca `team_lead` uses native `orca_multi_role` (`bot_base_contract` exposed in `surface_primitives`) with advisory `fallback: delegate_surface(herdr)` (`code_backend_fallback="delegate:herdr"`); `delegate_surface` auto-fallback applies only to delegating bindings whose target surface is disabled. Resolve via `--resolve-role <role> --surface <orca|cindy|herdr> --json` or `plan.role_binding`.
- Four-tier intent routing (`L0` / `L1` / `L2` / `L3` / `M1_code`): `L0` returns `bypass_global_context=true` without creating a Space/M2; non-`L0` automatically calls `howto_flow.py --lookup` and `--reuse-manifest` when `policy.auto_inject_reuse_manifest=true` and injects a concise `[Reuse Manifest]` pointer into dispatched prompts.
- `--transport orca` discovers bots/chats/worktrees via `orca bot list`, `orca bot chats --bot <ingress_bot>`, and `orca worktree ps` (offline `--mock-orca-json`), routes `specialists` (`email`/`teams`) to specialist bots, and isolates L2 Spaces as multi-chats (`--chat <id|new> --subject "[Space] <space>"`) on the ingress bot while emitting `surface_primitives`.
- Pre-flight & runtime Bunny budget gate: `--check-router-budget [--events-jsonl <file>] [--message <text>] [--surface-config <path>] --json` counts dispatch/ledger/reply as 0 rounds, recommends `DISPATCH_FIRST` for heavy research/code/inventory/deliverable prompts, and refuses direct work once `policy.router_max_lookup_rounds` is exceeded.

## Boundary guard

Run the guard against the current event trace and, when available, the exact prompt that will be dispatched:

```bash
python3 skills/personal-m2-assistant/scripts/m2-router.py \
  --check-m3-boundary --events-jsonl "$COPILOT_SESSION_EVENTS" \
  --sub-prompt '请把已核实的通知开关结论转给通知 M2，并等待回传。' --json
```

`m3_boundary_guard.py` is intentionally stdlib-only. It reports `M3_BOUNDARY_OK` or `M3_BOUNDARY_VIOLATION`, names the first offending evidence, and never edits a handoff, event log, or session. Exit `0` means the contract is satisfied; exit `1` means a boundary violation; malformed CLI input exits `2` with a self-disclosing reference.

## Cindy runtime gate

For Cindy plan/apply routes, the router reuses the Cindy runtime advisor rather than duplicating its anti-pattern rules:

```bash
python3 skills/cindy-runtime/scripts/cindy_runtime_advisor.py audit-plan --input - --json
```

The router audits the adapter shape (create/jump, callback, and delivery identity), not arbitrary user prose. A failed advisor result is fail-closed before Cindy dispatch.
