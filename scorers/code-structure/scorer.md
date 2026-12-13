---
{
  "name": "code-structure",
  "description": "Deterministic non-blocking advisory for concise, testable code structure.",
  "scopeMode": "task",
  "output": "classification",
  "labels": [
    {"value": "structured", "score": 1.0},
    {"value": "needs_refinement", "score": 0.0}
  ],
  "passingScore": 0.8,
  "samplingRate": 100,
  "runner": "local",
  "x-constraintTier": "soft_advisory",
  "x-blocking": false,
  "x-rules": [
    {"name": "non-empty-diff", "kind": "minLength", "field": "diff", "value": 1}
  ]
}
---

# Code Structure Advisory Rubric

Score evidence for clear boundaries, small interfaces, testability, and bounded side effects. This scorer is soft advisory and can never create a blocking hard gate.
