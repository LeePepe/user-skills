---
name: nas-smart-home
description: "Sanitized operational reference plugin for NAS architecture/storage config, Quark-to-library Alist sync, and smart-home/HomeConnect topology (NAS 配置检查与扩容优化、夸克/Alist 增量媒体同步、智能家居拓扑与 HomeConnect 自动化参考). Private SSH credentials stay outside repo. Not for unapproved device control or media deletion."
---

# NAS & Smart-Home Operational Reference

This is a sanitized operational reference plugin registered in `user-skills`.
Use it for NAS architecture/config inspection, capacity planning (扩容 / 存储配置),
Quark (夸克) → local library Alist incremental media sync, and sanitized smart-home /
HomeConnect topology reference (智能家居拓扑). It does not grant household-control authority.
Private SSH credentials, authentication tokens, household/device inventories,
and concrete private topology stay outside the public repo in the owner's private skill source.
Do not overwrite an existing private skill installation with this public plugin.

## Read-only discovery before approved changes

- Inspect redacted NAS storage, volume/capacity, compose/service dependencies,
  and backup/restore contracts before recommending configuration or expansion.
- Describe smart-home/HomeConnect connections by roles (gateway, bridge,
  appliance, controller), not real device IDs, hostnames, household inventories,
  or cloud credentials. Private access and control require their own explicit approval.
- Use the [media-sync operational reference](references/topology-and-backlog.md)
  for the already-approved deployment contract only. Its legacy deployment-only
  publication disclaimer does not define this plugin's registration or broader read-only scope.
- Run [eval-cases.json](references/eval-cases.json) through `skill_contract.py eval`;
  it is a Script-Only Regression Drawer, not material to load into model context.

Use the reference when checking an already-approved `quark-library-sync`
deployment: startup execution, hourly-after-completion scheduling, Alist native
`/api/fs/copy` task queueing (`:5244/@manage/tasks/copy`), undone/same-size
idempotency, readable files, live progress, and targeted rollback.

Before NAS access, require the owner's authenticated SSH alias and run a single
connectivity check with `ConnectTimeout=5` and `BatchMode=yes`. If it fails, stop;
do not scan alternative ports or bypass SSH. Before approved modifications,
verify a fresh snapshot and separate configuration backup. Never infer
credentials, silently grant approval, delete media, or restart unrelated
services. Keep private verification evidence outside the public repository.
## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| primary task | `references/topology-and-backlog.md` | `skill_contract.py eval --skill nas-smart-home --strict` |
| verification | [eval-cases.json](references/eval-cases.json) (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view) | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill nas-smart-home --strict` |
