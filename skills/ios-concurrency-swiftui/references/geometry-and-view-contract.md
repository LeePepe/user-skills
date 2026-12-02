# Geometry projection and View ownership contracts

Card 3 / Card 4 extensions; current SDK declarations and actual build evidence override this non-official local skill.

## Card 6: `knowledge-vault/concepts/apple-swiftui-geometry-change-threshold-contract.md`

TK05 K1–K15; source gate `CS-011` in `audit-source` / `verify-view-contract`.

| Points | Observation contract |
|---|---|
| K1–K3 | `onGeometryChange(for:of:action:)`: pure `transform: (GeometryProxy) -> T` reduces raw measurements; `action` is called when projected T compares unequal, not for every continuous geometry change. |
| K4 | Prefer `Bool`, e.g. `visibleHeight / frame.height > 0.75`, with a zero-height guard; use threshold enums/compact size summaries if Bool is insufficient. |
| K5–K7 | Frequent measurement stays in the geometry layer. No raw `CGRect`/`CGSize`/`CGPoint`/proxy writes into long-lived `@State`, no heavy scans in action and no broad parent invalidation. Separate transform (filter) from action (edge relay). |
| K8 | Adopt minimal `Equatable & Sendable` values: equality suppresses redundant transitions; Sendable supports safe transfer. Check exact generic constraints/closure isolation for the chosen SDK overload; this skill's Sendable boundary is not a substitute for compiler declarations. |
| K9 | Use `onScrollGeometryChange(for:of:action:)` with `ScrollGeometry` for container `contentOffset`, `visibleRect`, `contentSize`; use per-view GeometryProxy for its own size/visibility. |
| K10–K13 | Observation isn't autoplay/impression policy. Keep action to narrow local state, debounced events or an owned cancellable task. Separately implement one-time impression IDs, rapid off-screen cancellation, stale-result rejection, lifecycle recovery and Reduce Motion. |
| K14 | Unit-test pure projections around 0.75 (below/equal/above, zero height), repeated equal samples, rapid threshold crossings and off-screen teardown. Verify action counts rather than subjective stutter. |
| K15 | Bind claims to [onGeometryChange](https://developer.apple.com/documentation/swiftui/view/ongeometrychange(for:of:action:)) and [onScrollGeometryChange](https://developer.apple.com/documentation/swiftui/view/onscrollgeometrychange(for:of:action:)); heed Apple's warning against frequent updates to wide application state. |

```swift
.onScrollGeometryChange(for: Bool.self) { geometry in
    geometry.contentOffset.y > 120 // Pure threshold transform.
} action: { _, crossedThreshold in
    showJumpToTop = crossedThreshold // Narrow edge update only.
}
```

For visibility, compute intersection/visible height in a consistent coordinate space before the guarded ratio; scroll contentOffset is not the visibility of an arbitrary child. Add hysteresis only when a measured threshold chatter problem needs it, with explicit entry/exit thresholds and tests. Availability differs between overloads/OS versions: compile the actual deployment targets.

`CS-011` recognizes raw projected geometry type + @State writes, or direct size/frame/offset writes in geometry callbacks. It is conservative, not type inference; model aliases and cross-function writes need manual review. A passing source scan doesn't prove the action's computational cost.

## Card 3 extension: `swiftui-architecture-and-performance.md` (TK22 K1–K41)

Stable identity, explicit ownership and pure `body` precede renderer micro-optimization (K1–K4). Define admission/failure before implementation and obtain reproducible logs/profile evidence (K5, K9). Every plane needs all three columns (K6–K8; also TK02 K7):

| Plane | Owner | Cancellation | Recovery |
|---|---|---|---|
| Task | View `.task(id:)` or model-owned handle | Route/query change and teardown propagate to child I/O/compute | New ID starts fresh task, rejects stale completion, retries with explicit policy |
| Data | Repository/cache actor with value DTOs | Cancel request/subscription; preserve last committed snapshot | Replay/reload/retry idempotently; keep stale data visible on refresh failure |
| UI | `@State`/Observation creator, injected references for children | Dismissal cancels interactions/effects, not the underlying committed state | Restore semantic state/focus after error, return or scene reactivation |

- **K10–K14, K21–K29:** `@State` owns local values/Observation models, `@StateObject` owns legacy ObservableObject; injected children read references / `@Bindable` or `@Binding`, not newly created models. Stable domain `ForEach` IDs retain subtree identity; never indices or fresh UUIDs. Decompose by semantic responsibility and minimal observed inputs, not file-line count. Keep unidirectional actions and explicit dependencies.
- **K15–K20, K30–K32:** List jitter may come from identity churn, sorting, formatter allocation, image decode or repeated measurement. Hoist all heavy computation out of body. Confirm the bottleneck with Instruments/logs **before** restructuring; compare update counts **and frame rate/hitches** after. A prettier source tree is not performance evidence.
- **K33–K36:** This is a local third-party-skill synthesis, **not Apple official API documentation**. Lineage: `dimillian-skills/swiftui-view-refactor/SKILL.md`, `dimillian-skills/swiftui-performance-audit/SKILL.md`, `claude-code-apple-skills/skills/swiftui/data-flow/SKILL.md`.
- **K37–K41:** Apply in pre-code planning, implementation/review and release acceptance. Bind API claims to the **current SDK documentation and real build outputs**, not remembered modifier behavior.

## `verify-view-contract` evidence

Run `verify-view-contract --path Sources --evidence view-contract.json --strict`; all source flags remain compatible with `audit-source`. JSON fields:

- `sdk_documentation`: concrete current SDK URL/version; `build`: `{ "command": "actual build command", "exit": 0, "evidence": "build log path/hash + result" }`.
- `planes`: objects `task`, `data`, `ui`; each must have nonempty concrete `owner`, `cancellation`, `recovery` descriptions matching the table.
- `admission_failure`: allowed inputs and observable failure/retry behavior; `identity`: actual domain ID; `dependencies`: injected inputs/actions and their owners.
- `before_profile`, `after_profile`: reproducible scenario/device, profile/log path and measured update count/frame-time or frame-rate comparison.

The CLI validates source hazards and evidence **shape**, not artifact truth. Source-only runs explicitly return `evidence_checked: false`; planning can use them, but release acceptance requires actual compile/profile/runtime tests. `Loading != Empty != Error != Stale-While-Revalidate`: preserve stale content and controlled retry rather than flashing an empty list on refresh.
