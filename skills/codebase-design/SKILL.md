---
name: codebase-design
description: "Design deep modules and sharpen domain models (深模块架构设计、领域建模 CONTEXT.md/ADR 与分层数仓建模 ODS/DWD/DWS/ADS; multi-grain star schema, SCD, incremental idempotence, interfaces, seams, testability). Not for implementation by itself."
---

# Codebase Design & Domain Modeling

Design **deep modules** — substantial behaviour behind a small interface, placed at a clean seam, testable through that interface — while actively sharpening the project's **domain model** (`CONTEXT.md` and `docs/adr/`). The aim is leverage for callers, locality for maintainers, unambiguous ubiquitous language, and testability for everyone.

## Architectural Glossary

Use these terms exactly — don't substitute "component," "service," "API," or "boundary."

- **Module** — anything with an interface and an implementation (function, class, package, or slice). _Avoid_: unit, component, service.
- **Interface** — everything a caller must know to use the module correctly: type signature, invariants, ordering constraints, error modes, configuration, and performance characteristics. _Avoid_: API, signature.
- **Implementation** — the body of code inside a module. Distinct from **Adapter**: reach for "adapter" when the seam is the topic, "implementation" otherwise.
- **Depth** — leverage at the interface: the amount of behaviour a caller or test exercises per unit of interface learned. **Deep** = large behaviour behind a small interface; **shallow** = interface nearly as complex as the implementation.
- **Seam** _(Michael Feathers)_ — a place where you can alter behaviour without editing in that place; the *location* where a module's interface lives. _Avoid_: boundary (overloaded with DDD bounded context).
- **Adapter** — a concrete thing that satisfies an interface at a seam (describes *role*, not internal substance).
- **Leverage** — what callers get from depth: more capability per unit of interface learned across N call sites and M tests.
- **Locality** — what maintainers get from depth: changes, bugs, and verification concentrate in one place.

## Deep vs Shallow & Principles

```text
Deep Module (Prefer)                  Shallow Module (Avoid)
┌─────────────────────┐               ┌─────────────────────────────────┐
│   Small Interface   │ ← Few methods │         Large Interface         │
├─────────────────────┤               ├─────────────────────────────────┤
│ Deep Implementation │ ← Hidden logic│       Thin Pass-Through         │
└─────────────────────┘               └─────────────────────────────────┘
```

- **Depth is a property of the interface, not implementation line ratio.** A deep module can have internal seams (private to its implementation) as well as the external seam at its interface.
- **The deletion test.** If deleting a module makes complexity vanish, it was a pass-through. If complexity reappears across N callers, it earned its keep.
- **The interface is the test surface.** Callers and tests cross the same seam.
- **One adapter = hypothetical seam; two adapters = real seam.** Don't introduce a seam unless something varies across it.

## Designing for Testability

1. **Accept dependencies, don't create them**; **return results, don't produce side effects**; keep **small surface area**.

```typescript
// Testable: injected seam + pure result
function processOrder(order: Order, paymentGateway: PaymentPort): Receipt {}
function calculateDiscount(cart: Cart): Discount {}

// Hard to test: hidden instantiation + in-place mutation
function processOrderBad(order: Order): void {
  const gateway = new StripeGateway();
  order.total -= discount;
}
```

## Domain Modeling (`CONTEXT.md` & ADRs)

Actively sharpen the domain model as you design: challenge conflicting terms, sharpen vague/overloaded words ("Customer vs User?"), stress-test relationships with concrete edge-case scenarios, and cross-reference user claims against the code.

```text
Single-context repo:                  Multi-context repo (CONTEXT-MAP.md):
/                                     /
├── CONTEXT.md                        ├── CONTEXT-MAP.md
├── docs/adr/0001-slug.md             ├── docs/adr/          ← system-wide ADRs
└── src/                              └── src/<context>/     ← CONTEXT.md + docs/adr/
```

- **Create files lazily** only when the first term or ADR is resolved.
- **Decision placement**: canonical terminology (`CONTEXT.md` — glossary only, zero implementation details) uses [CONTEXT-FORMAT.md](references/CONTEXT-FORMAT.md); hard-to-reverse trade-offs (`docs/adr/`) use [ADR-FORMAT.md](references/ADR-FORMAT.md); feature-local investigation lives in `research.md`; outcomes in `spec.md`; implementation design in `plan.md`.
- **Offer ADRs sparingly** — only when all three hold: (1) **Hard to reverse**, (2) **Surprising without context**, and (3) **Result of a real trade-off**.

## Spec-Code Drift Patrol

- Run `scripts/spec_code_drift_patrol.py scan` for deterministic, read-only comparison of associated handoffs, `CONTEXT.md`, `tech-context.md` layer tables/`owns`, and `docs/adr/` headings against tracked `main` snapshots; regression cases live in [`references/eval-cases.json`](references/eval-cases.json) (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view).
- Run `scripts/spec_code_drift_patrol.py loop-check` to triage actionable stale specs versus code-contract bugs and emit a verified Dual-Zone payload; run `scripts/spec_code_drift_patrol.py --flow-map` to inspect drawer inventory and budget health.

## Going Deeper

- **Data warehouse / multi-grain star schema** — see [DATA-WAREHOUSE-MODELING.md](references/DATA-WAREHOUSE-MODELING.md): Phase 0 discovery, ODS/DWD/DIM/DWS/ADS mappings, SSOT, SCD, and incremental idempotence.
- **Deepening a cluster given its dependencies** — see [DEEPENING.md](references/DEEPENING.md): dependency categories, seam discipline, and replace-don't-layer testing.
- **Exploring alternative interfaces** — see [DESIGN-IT-TWICE.md](references/DESIGN-IT-TWICE.md): parallel sub-agent exploration compared on depth, locality, and seam placement.
- **Domain glossary & ADR templates** — see [CONTEXT-FORMAT.md](references/CONTEXT-FORMAT.md) and [ADR-FORMAT.md](references/ADR-FORMAT.md).
- **Phase 0 disagreements & CAS locks** — use the [Proposal -> Checkpoint -> Pop protocol](references/PHASE0-PROPOSAL-CHECKPOINT.md) and `scripts/spec_gate.py` (`push`, `checkpoint`, `pop`, `stamp`, `verify-lock`).

## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| domain glossary / `tech-context.md` | `references/CONTEXT-FORMAT.md` | `python3 skills/codebase-design/scripts/spec_code_drift_patrol.py scan --repos <csv>` |
| data warehouse / star schema / ODS-DWD-DWS-ADS | `references/DATA-WAREHOUSE-MODELING.md` | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill codebase-design --strict` |
| ADR trade-off / `docs/adr/` | `references/ADR-FORMAT.md` | `python3 skills/codebase-design/scripts/spec_code_drift_patrol.py loop-check --repos <csv>` |
| module deepening / interface options | `references/DEEPENING.md` · `references/DESIGN-IT-TWICE.md` | `python3 skills/codebase-design/scripts/spec_code_drift_patrol.py --flow-map` |
| Phase 0 proposals / CAS lock | `references/PHASE0-PROPOSAL-CHECKPOINT.md` | `python3 skills/codebase-design/scripts/spec_gate.py verify-lock --handoff-dir <dir>` |
| verification | `references/eval-cases.json` (Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view) | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill codebase-design --strict` |

## Role-Based Routing

| Role | Single mandatory L1 drawer | Single mandatory L2 CLI |
|---|---|---|
| Explorer | `references/CONTEXT-FORMAT.md` | `python3 skills/codebase-design/scripts/spec_code_drift_patrol.py scan --repos <csv>` |
| Designer | `references/DESIGN-IT-TWICE.md` | `python3 skills/codebase-design/scripts/spec_gate.py status --handoff-dir <dir>` |
| Writer | `references/DEEPENING.md` | `python3 skills/codebase-design/scripts/spec_gate.py verify-lock --handoff-dir <dir>` |
| Reviewer | `references/ADR-FORMAT.md` | `python3 skills/codebase-design/scripts/spec_code_drift_patrol.py --flow-map` |
| M1-TL | `references/PHASE0-PROPOSAL-CHECKPOINT.md` | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill codebase-design --strict` |
