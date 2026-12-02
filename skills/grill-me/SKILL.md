---
name: grill-me
description: "A relentless interview to sharpen a plan or design through frontier-first questioning (delegates to grilling)."
disable-model-invocation: true
---

# Grill Me

Call the Skill tool with `"grilling"` (see [`../grilling/SKILL.md`](../grilling/SKILL.md)) to conduct a frontier-first design tree interview in rounds before acting.

## When-to-Read L1 Drawer & Mandatory L2 CLI Routing

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| verification | `[eval-cases.json](references/eval-cases.json)` (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view) | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill grill-me --strict` |
