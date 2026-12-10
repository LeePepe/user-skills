# Scheduling and remote

## Scheduler

Use `cindy_scheduler` instead of `sleep` for delayed checks. Prefer `schedule_set_pre_run_hook`: the hook is zero-token and returns exit 2 when idle or exit 0 when actionable. This avoids keeping a session alive merely to poll. On closeout, call `schedule_delete` first, then perform the wake-up. Set `device` when a schedule must run on another device.

## Remote machines

Call `list_machines` before selecting a remote target. `device` is the logical Cindy device identifier; `provider_device_id` is the provider's underlying identifier. Do not substitute one for the other.

Use `wake_machine` when the selected machine is asleep and `request_remote_control` when an interactive control grant is required. Run commands through `cindy_ssh`, never a raw `ssh` command. A `host_key_changed` result means host identity verification changed; surface that remediation rather than reporting a password error.

## Plan checks

```bash
python3 skills/cindy-runtime/scripts/cindy_runtime_advisor.py recommend --scenario delayed_check --json
python3 skills/cindy-runtime/scripts/cindy_runtime_advisor.py recommend --scenario remote_compute --json
```
