---
{
  "name": "owner-taste",
  "description": "Non-blocking high-risk L2 advisory for owner-aligned maintainability taste.",
  "scopeMode": "task",
  "output": "classification",
  "labels": [
    {"value": "aligned", "score": 1.0},
    {"value": "review_needed", "score": 0.0}
  ],
  "passingScore": 0.8,
  "samplingRate": 100,
  "runner": "local-worktree",
  "x-constraintTier": "soft_advisory",
  "x-blocking": false,
  "x-riskLevel": "high",
  "x-requiresL2": true
}
---

# Owner Taste Advisory Rubric

Assess whether the proposed change preserves owner preferences for deep modules, locality, explicit contracts, and minimal surface area. Require concrete evidence citations. This scorer is non-blocking advisory and cannot create a hard gate.
