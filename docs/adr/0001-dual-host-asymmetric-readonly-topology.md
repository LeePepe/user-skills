---
Status: accepted
---

# Dual-Host Asymmetric Read-Only Topology

We run Recursive Self-Improvement (RSI) across two hosts with different privacy sensitivity: `primary_host` (`PrimaryHost`) and `auxiliary_host` (`AuxiliaryHost`). We adopt an asymmetric topology where `primary_host` acts as the control host, each host runs an independent buddy identity (`primary_rsi_buddy` and `auxiliary_rsi_buddy`) to prevent host-ownership contention, and every host (including `auxiliary_host`) independently executes fast discovery, semantic discovery, and local evaluation on its own host for its own observation data. Only refined code or skill assets flow through physically isolated repositories (`public_skills_repo` and `private_work_skills_repo`) with zero metrics pushed outward and no third sync repository. When cross-host inspection is needed, only `primary_host` may query `auxiliary_host` on demand via a unidirectional, read-only secure channel; such remote queries are strictly limited to `privacy_tier = public` tiered aggregated views, and `auxiliary_host` enforces source-side refusal of any cross-host read or copy of `work`-tier raw evidence (a read-only connection never substitutes for source-side privacy boundary enforcement).

## Considered Options

- **Symmetric peer-to-peer sync with a third shared state repository**: Synchronize observations, metrics, and state bidirectionally across both hosts. Rejected because it breaks `work` vs `public` isolation, creates bidirectional merge conflicts, and introduces a third repository whose retention and access boundaries are hard to audit.
- **Single shared buddy identity across both hosts**: Run one shared agent/buddy identity on both `primary_host` and `auxiliary_host`. Rejected because concurrent control loops contend for session ownership and interleave host-specific state.
- **Completely air-gapped hosts with manual transfer**: Prohibit any cross-host inspection. Rejected because `primary_host` cannot verify cross-host regressions or inspect `auxiliary_host` summaries on demand without brittle manual copy-paste.
- **Asymmetric primary/auxiliary topology with local execution and source-enforced read-only inspection (chosen)**: Separate `primary_rsi_buddy` and `auxiliary_rsi_buddy`, run fast/semantic discovery and local evaluation independently on each host over its own observations, flow only vetted code/skill changes through `public_skills_repo` and `private_work_skills_repo`, and restrict cross-host access to on-demand read-only queries initiated solely by `primary_host` against `privacy_tier = public` aggregated views with source-side rejection of `work`-tier raw evidence.

## Consequences

- **Zero work-data exfiltration with source-side enforcement**: Raw observations, telemetry, and `work`-tier evidence remain strictly resident on `auxiliary_host` where local discovery and evaluation run; source-side access controls reject any cross-host read or copy of `work`-tier raw evidence rather than relying solely on transport read-only mode.
- **No ownership contention**: Independent `primary_rsi_buddy` and `auxiliary_rsi_buddy` identities eliminate lock races and split-brain state between hosts.
- **Minimal repository surface**: Reusing `public_skills_repo` and `private_work_skills_repo` as the sole asset delivery channels avoids maintaining a third sync repository.
- **Operational discipline**: Cross-host synthesis depends on `primary_host` initiating read-only queries against `privacy_tier = public` aggregated views when `auxiliary_host` is reachable, and any insight derived from `auxiliary_host` must pass privacy classification before entering `public_skills_repo`.
