---
name: ios-concurrency-swiftui
description: "Audit and engineer Swift 6 strict concurrency, Sendable/actor isolation, task lifecycle cancellation, SwiftUI Observation state/layout identity, and native spring/haptic/Liquid Glass interaction feel. Not for Instruments profiling, App Store rejection gates, or SwiftData schema migrations."
---

---
name: ios-concurrency-swiftui
description: "Audit Swift 6/6.2 isolation, TaskGroup cancellation, AsyncStream buffering/lifetimes, SwiftUI geometry/state ownership, animators and native interaction source contracts. Not for Instruments capture, persistence migrations or App Store submission."
---

# ios-concurrency-swiftui

Expert concurrency/SwiftUI contract: preserves the **5 `TIA-3` cards** and absorbs ten source articles through focused drawers and `CS-001..CS-016`. This local, non-official skill does not replace current SDK documentation or real builds.

## `/howto` P7 Global 5-Tuple

| Dimension | Contract |
|---|---|
| **Inbound** | Swift/SwiftUI source files or snippets containing `async/await`, `actor`, `Sendable`, `@MainActor`, `Task`, `@Observable`, `@State`, `ForEach`, `GeometryReader`, springs, haptics, or Liquid Glass modifiers. |
| **Internal** | `scripts/audit_concurrency_swiftui.py`: deterministic AST/token-masked source scanner (`audit-source`), 5-card catalog (`list-cards`), and 100% card-coverage verifier (`check-card-coverage`). |
| **Calls** | Zero-token Layer-0 Python CLI (`audit_concurrency_swiftui.py`); escalates to `xcode-cli` for `swift test` / Thread Sanitizer runs or `my-designer` for Visual Traceback. |
| **PointsTo** | Structured JSON/Markdown findings with `rule_id`, `card_slug`, `severity`, `line`, and concrete remediation for concurrency races, task leaks, unstable SwiftUI identity, and unguarded motion/glass modifiers. |
| **Trigger & Notify** | Invoked before/during Swift 6 concurrency migration, SwiftUI view decomposition, or native interaction polish; emits fail-closed exit code `2` under `--strict` when blocking violations remain. |

## When-to-Read & Progressive Disclosure Routing

- **Layer 0 (Deterministic Gate First)**: Run `scripts/audit_concurrency_swiftui.py audit-source` on changed `.swift` files before writing manual review prose.
- **Layer 1 (5-Card Rules, FAQs & Checklists)**: Read [`references/concurrency-and-swiftui-cards.md`](references/concurrency-and-swiftui-cards.md) when designing actor boundaries, migrating completion handlers, choosing SwiftUI property wrappers, or tuning native spring/haptic/Liquid Glass restraint.
- **Layer 2 (Script-Only Regression Drawer)**: Run [`references/eval-cases.json`](references/eval-cases.json) through `skill_contract.py eval/description-eval`; never load the full JSON into model context. Focused executable tests live in `tests/test_extended_contracts.py`.
- **New contract drawers**: [AsyncStream](references/asyncstream-backpressure-lifecycle.md), [Swift 6.2 isolation](references/swift-62-isolation-contract.md), [TaskGroup](references/taskgroup-cancellation-contract.md), [geometry and View ownership](references/geometry-and-view-contract.md), [motion/animators/native gates](references/motion-animator-and-native-gates.md).
- **Sibling Routing**:
  - Frame-drop profiling with Instruments, bug-hunt swarms, macOS SwiftPM `.app` packaging, or App Store rejection/privacy manifests -> `ios-debugging-performance`.
  - State-driven navigation/deep links, SwiftData migrations, characterization/snapshot tests, CloudKit/Push seams, or Apple Intelligence fallbacks -> `ios-architecture-testing`.

## Complete 5-Card Coverage Matrix (`TIA-3`)

| # | Knowledge Vault Card (`knowledge-vault/concepts/`) | Core Engineering Contract | Deterministic Script Rules |
|---|---|---|---|
| 1 | `swift-concurrency-expert-coding.md` | Swift 6 strict concurrency, `Sendable` DTOs, narrow `@MainActor` UI entry, actor-isolated I/O, `async/await` cancellation & reentrancy tests | `CS-001` (`UNCHECKED_SENDABLE_WITHOUT_PROOF`), `CS-002` (`MAINACTOR_BLOCKING_IO`) |
| 2 | `swift-concurrency-memory-safety.md` | Explicit `Task` owner & cancellation points, actor reentrancy state re-check after `await`, retain-cycle & closure capture audits, TSan | `CS-003` (`DETACHED_TASK_WITHOUT_OWNER`), `CS-004` (`UNOWNED_ASYNC_CAPTURE`) |
| 3 | `swiftui-architecture-and-performance.md` | Stable domain `ForEach` identity, `@Observable` / `@StateObject` ownership without `body` re-init, expensive sort/format/decode kept out of `body` | `CS-005` (`UNSTABLE_FOREACH_INDEX_ID`), `CS-006` (`MODEL_INIT_OR_HEAVY_WORK_IN_BODY`) |
| 4 | `swiftui-state-layout-and-view-structure.md` | State ownership matrix (`@State` vs `@Binding` vs `@Environment`), bounded layout instead of unbounded `GeometryReader`, 4-axis single-viewport `#Preview("...")` decomposition (no horizontal multi-device host boards) | `CS-007` (`UNBOUNDED_GEOMETRY_READER`), `CS-008` (`SERVICE_CREATION_IN_VIEW_BODY`) |
| 5 | `apple-design-and-game-feel.md` | Native timing (0ms vs micro `150–200ms` / reveal `500–700ms` / stagger `60–80ms`), `#if DEBUG` In-App Fine-Tuning Drawer (`Expose -> Tune -> Save -> Lock in`), Direct Manipulation (`Tap Selection + Drag + Corner Scale/Rotate`), Liquid Glass restraint, `accessibilityReduceMotion` | `CS-009` (`SPRING_OR_REPEAT_WITHOUT_REDUCE_MOTION`), `CS-010` (`STACKED_LIQUID_GLASS_LAYERS`), `CS-011` (`UNGUARDED_DEBUG_TUNING_CHROME`) |

## Core Engineering Guardrails

1. **Configuration-Scoped Isolation**: Own UI state with `@MainActor` or the target's recorded `-default-isolation MainActor` baseline. Under Swift 6.2 `NonisolatedNonsendingByDefault`, `nonisolated async` inherits caller isolation; it is **not** the older Swift 6.0 background recipe. Use explicit `@concurrent` pure `Sendable` heavy-work boundaries; resolve diagnostics rather than adding unproven `@unchecked Sendable`.
2. **Task Lifecycle & Reentrancy Discipline**: Bind long-lived tasks to SwiftUI `.task(id:)` or cancel stored `Task` handles on teardown. Re-validate actor invariants after every `await` suspension point.
3. **Predictable SwiftUI Trees & Single-Viewport `#Preview("...")` Decomposition**: Give every `ForEach` a stable domain `ID` (never `.indices` or `UUID()` generated inside `body`), hoist sorting/`DateFormatter` allocation out of `body`, and pass minimal value inputs + action closures to leaf views. Decompose Xcode `#Preview("...")` macros into **individual single-device viewports** (one variant per `#Preview("...")` tab, or a top segmented switcher inside a single vertical viewport) instead of horizontal-scrolling multi-device boards (`FourUpPreviewHostView`).
4. **Restrained Native Feel, Direct Manipulation & `#if DEBUG` Tuning**: Pair continuous gestures with velocity-preserving springs, respect `@Environment(\.accessibilityReduceMotion)`, and keep Liquid Glass to a single elevated chrome layer. Put interaction in the object (`TapGesture` selection reveals quiet corner handles; `@GestureState` + `DragGesture` + `MagnifyGesture`/`RotateGesture` with `accessibilityAdjustableAction` parity), and gate live `DebugTuningStore` sliders (`Expose -> Tune -> Save -> Lock in`) strictly behind `#if DEBUG` (`CS-011`).

## CLI Quick Reference

```bash
# List all 5 mapped TIA-3 cards or inspect canonical Saber interaction patterns
python3 skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py list-cards
python3 skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py inspect-pattern --pattern in-app-tune

# Verify 100% 5-card coverage across SKILL.md, references/, and script rules
python3 skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py check-card-coverage

# Audit Swift/SwiftUI source files or inline snippet (fails with exit 2 on --strict violations)
python3 skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py audit-source --snippet 'Task.detached { self.reload() }' --strict
```
## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| primary task | `references/concurrency-and-swiftui-cards.md` | `python3 skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py --help` |
| verification | `references/concurrency-and-swiftui-cards.md` | `skill_contract.py eval --skill ios-concurrency-swiftui --strict` |
| AsyncStream / observer / timer | `references/asyncstream-backpressure-lifecycle.md` | `audit_concurrency_swiftui.py check-stream-contract --path Sources --strict` |
| Swift 6.2 migration | `references/swift-62-isolation-contract.md` | `audit_concurrency_swiftui.py verify-swift62-migration --path Sources --evidence migration.json --strict` |
| TaskGroup race | `references/taskgroup-cancellation-contract.md` | `audit_concurrency_swiftui.py audit-source --path Sources --strict` |
| geometry / View owner | `references/geometry-and-view-contract.md` | `audit_concurrency_swiftui.py verify-view-contract --path Sources --evidence view-contract.json --strict` |
| motion / animator / native false-friends | `references/motion-animator-and-native-gates.md` | `audit_concurrency_swiftui.py check-interaction-contract --path Sources --strict` |

## Added executable contracts and acceptance boundary

- `CS-011`: raw continuous geometry writes to `@State`; transform GeometryProxy/ScrollGeometry into minimal Equatable & Sendable Bool/enum state before lightweight edge action.
- `CS-012`: implicit AsyncStream buffering or missing observer/timer `onTermination` cleanup; test YieldResult, capacity and final-state convergence.
- `CS-013`: Swift 6.2 caller-isolation migration hazards, concurrent mutable-state access and missing cancellation checkpoints.
- `CS-014`: TaskGroup early winner without `cancelAll()` or ignored `addTaskUnlessCancelled` Bool. Scope exit still waits for every child.
- `CS-015`: empty phases, impure per-frame animator content or missing Reduce Motion fallback; semantic Equatable trigger + retargeted velocity continuity.
- `CS-016`: fake navigation headers, X-only sheets, squishing full-width rows, waterfall delays and magic safe-area padding.
- Extended `CS-009`: routine `.spring(duration: 0.28, bounce: 0.08)`, `bounce <= 0.12`, micro-scale `0.95–0.97`, no <0.90 scale, 4–6s repeat/0.2 Hz vestibular risk, input lockouts or mobile hover without guards.

The original five-card catalog remains stable; `check-card-coverage` separately verifies **8 absorbed extensions** and live `CS-011..CS-016` probes. Gate commands accept positional files, repeatable `--path`/`--paths`, `--snippet`, `--strict` (findings -> exit 2). `verify-*` additionally accepts `--evidence` for fail-closed recorded evidence validation: without it, `evidence_checked: false`, never full migration/runtime acceptance. Commands are bounded token/closure heuristics, **not SwiftSyntax/type-checking**. They cannot establish inferred isolation, ownership, runtime timing or artifact truth. Use real SDK builds, cancellation tests and four-axis migration/runtime acceptance from the drawers.

Compatibility: upstream already uses `CS-011` for debug-tuning exposure; retain that behavior and identify findings by `(rule_id, card_slug)` / `diagnostic_key`. Geometry uses `apple-swiftui-geometry-change-threshold-contract:CS-011`; debug tuning keeps `apple-design-and-game-feel:CS-011`. Coverage probes test both families separately.

Card 5 completion sound/haptic/spring beats must agree with the committed semantic event. Choose **0ms** for >20/day, repeated confirmation or no spatial relation. Keep all task/data/UI planes' owner/cancellation/**recovery** explicit; source-only green is not runtime proof.
