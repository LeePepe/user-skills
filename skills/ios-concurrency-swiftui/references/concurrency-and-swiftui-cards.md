# Concurrency & SwiftUI Knowledge Cards (`TIA-3` Cards 1–5)

Distilled reference drawer for [`SKILL.md`](../SKILL.md). Every rule maps 1-to-1 to the 5 `TIA-3` cards in `knowledge-vault/concepts/` without leaking personal filesystem paths.

---

## Card 1: `knowledge-vault/concepts/swift-concurrency-expert-coding.md`
- **Source Lineage**: `dimillian-skills/swift-concurrency-expert` + `claude-code-apple-skills/skills/swift/concurrency` & `concurrency-patterns`.
- **Essence**: Swift 6 strict concurrency turns cross-task value transfer, isolation domains, and UI main-thread boundaries into compile-time contracts.
- **Pain-Point FAQs**:
  - *Why can code that compiles in Swift 5 still crash?* Syntax checks do not prove access order on shared mutable state; Swift 6 surfaces cross-actor transfers at compile time.
  - *Is `@MainActor` universal glue?* No. Own UI state there; keep costly parsing/disk work in a deliberately isolated pipeline. Swift 6.2 `nonisolated async` under `NonisolatedNonsendingByDefault` inherits caller isolation, not a background guarantee: use the [Swift 6.2 contract](swift-62-isolation-contract.md). Older Swift 6.0 generic-executor advice must stay version/feature-scoped.
  - *How to handle non-`Sendable` third-party types?* Convert to immutable value DTOs at the boundary; use `@unchecked Sendable` only with documented lock/queue proof (`// SAFETY:`) and tests.
- **Immediate Checklist**:
  1. Enable Swift 6 complete concurrency checking (`-strict-concurrency=complete`) and resolve every isolation/`Sendable` warning.
  2. Define explicit `actor` boundaries for networking, persistence, and caches; deliver immutable results to `@MainActor`.
  3. Migrate completion handlers with `withCheckedThrowingContinuation` (guaranteeing single resume) and test cancellation + actor reentrancy.

---

## Card 2: `knowledge-vault/concepts/swift-concurrency-memory-safety.md`
- **Source Lineage**: `claude-code-apple-skills/skills/swift/concurrency`, `swift/memory`, `swift/concurrency-patterns`.
- **Essence**: Concurrency correctness = isolation boundary + lifecycle ownership + cooperative cancellation; `async` alone never prevents task leaks, reentrancy bugs, or retain cycles.
- **Pain-Point FAQs**:
  - *Task keeps mutating state after screen dismissal?* Prefer SwiftUI `.task(id:)` or store the `Task` handle in the owning model and cancel on `deinit`/disappear; propagate `Task.checkCancellation()` into network/storage layers.
  - *Does `actor` eliminate all races?* Only for actor-isolated properties; shared references passed across actors and state assumptions across `await` suspension points still race (actor reentrancy).
  - *How to audit memory + concurrency together?* Inspect task trees, closure captures (forbid `[unowned self]` in async closures), and retain cycles under Thread Sanitizer (TSan).
- **Immediate Checklist**:
  1. Assign every long-running `Task` an explicit owner, cancellation check, and delivery actor (avoid untracked `Task.detached`).
  2. Combine Thread Sanitizer (`-sanitize=thread`) with lifecycle teardown tests.
  3. Audit async closure captures and post-`await` actor state assumptions during code review.

---

## Card 3: `knowledge-vault/concepts/swiftui-architecture-and-performance.md`
- **Source Lineage**: `dimillian-skills/swiftui-view-refactor`, `swiftui-performance-audit`, `claude-code-apple-skills/skills/swiftui/data-flow`.
- **Essence**: SwiftUI jank stems primarily from unstable view-tree identity, tangled state ownership, or heavy work inside `body`—stabilize identity and data flow before micro-optimizing.
- **Pain-Point FAQs**:
  - *Why do smaller subviews render faster?* Narrower observation scope limits invalidation to the exact subtree reading the mutated `@Observable` property.
  - *Why does `List`/`ScrollView` stutter?* Unstable `ForEach` identity (`.indices` or inline `UUID()`), sorting/formatting/image decoding inside `body`, or repeated layout measurement.
  - *Can `@Observable` and `@StateObject` coexist?* Yes, with strict ownership: creator holds `@State` (for `@Observable`) or `@StateObject` (for `ObservableObject`); injected children read plain references or `@Bindable`—never instantiate models inside `body`.
- **Immediate Checklist**:
  1. Split monolithic `body` blocks into semantic subviews with unidirectional data flow and explicit inputs.
  2. Supply stable business/domain IDs to every `ForEach`.
  3. Hoist sorting, `DateFormatter`/`NumberFormatter`, and image decoding out of `body`; verify update counts in Instruments.

---

## Card 4: `knowledge-vault/concepts/swiftui-state-layout-and-view-structure.md`
- **Source Lineage**: `claude-code-apple-skills/skills/swiftui/data-flow`, `swiftui/layout`, `swiftui/toolbars`.
- **Essence**: Declarative UI stays predictable when state mutations touch only subscribing nodes and layouts survive compact/regular widths, Dynamic Type, and platform chrome.
- **Property-Wrapper Ownership Matrix**:

| Scenario | Swift 5.9+ Observation | Legacy Combine | Rule |
|---|---|---|---|
| View owns local value state | `@State private var` | `@State private var` | Always `private`; single source of truth |
| Child mutates parent value | `@Binding var` | `@Binding var` | Two-way projection without ownership |
| View creates & owns reference model | `@State private var model = ...` | `@StateObject private var` | Never initialize inside `body` |
| Child binds properties of `@Observable` | `@Bindable var model` | `@ObservedObject var` | Passed explicitly from parent |
| Cross-tree ambient dependency | `@Environment(Model.self)` | `@EnvironmentObject` | Reserve for true app/scene-wide context |

- **Layout & Component Checklist**:
  1. Write the state ownership table before picking wrappers.
  2. Prefer `ViewThatFits`, `containerRelativeFrame`, or `.onGeometryChange` over raw `GeometryReader` to avoid layout thrash.
  3. Cover narrow width, wide/split width, Accessibility XXXL Dynamic Type, and Dark Mode in `#Preview`, keeping side effects in action/model seams; split multi-variant or multi-device previews into individual single-viewport `#Preview("...")` tabs (or a top segmented variant switcher in one vertical viewport) rather than wrapping horizontal-scrolling multi-device boards (`FourUpPreviewHostView`) inside `#Preview`.

---

## Card 5: `knowledge-vault/concepts/apple-design-and-game-feel.md`
- **Source Lineage**: `claude-code-apple-skills/skills/design/game-feel`, `design/animation-patterns`, `design/liquid-glass` + Saber *Speak Design* & *Building and shipping beautiful iOS apps*.
- **Essence**: Native Apple feel comes from feedback timing, tactile direct manipulation, and restraint—touch down, state transition, haptic pulse, and material hierarchy must express one coherent physical event, tuned live on 120Hz hardware and locked into zero-overhead Release constants.
- **Pain-Point FAQs**:
  - *When should feedback be 0ms instant vs animated?* High-frequency or chained actions use `0ms`; micro transitions target `150–200ms`, spatial reveals `500–700ms`, and list/grid cascade stagger `60–80ms` (`<=2` signature motions per screen).
  - *Why do springs snap on gesture interruption?* Starting a fresh static curve discards gesture velocity; hand off live value/velocity into `.spring(response:dampingFraction:)` or `.interactiveSpring`.
  - *When does Liquid Glass look muddy?* Nested glass-on-glass layers (`CS-010`), poor background contrast, or applying `.glassEffect` on dense content surfaces instead of a single floating navigation/toolbar chrome layer.
- **`#if DEBUG` In-App Fine-Tuning Drawer (`Expose -> Tune -> Save -> Lock in`)**:
  - Isolate live parameter tuning inside `@Observable @MainActor final class DebugTuningStore` and `DebugTuningDrawer` strictly behind `#if DEBUG` (unguarded `DebugTuningStore`/`DebugTuningDrawer` in production paths triggers `CS-011`).
  - **1. Expose**: Bind view modifiers to tunable tokens for typography scale, spacing, corner radius, `.spring(response:dampingFraction:)`, stagger `60–80ms`, micro `150–200ms`, reveal `500–700ms`, and `.sensoryFeedback` / audio intensity.
  - **2. Tune**: Adjust sliders/steppers live on a 120Hz ProMotion device while toggling `@Environment(\.accessibilityReduceMotion)` (`CS-009` instant/crossfade fallback).
  - **3. Save**: Export settled values as a JSON/Clipboard token snapshot from the debug sheet.
  - **4. Lock in**: Promote settled snapshot values into static `enum DesignTokens` constants so Release builds compile zero debug chrome or runtime slider overhead.
- **Direct Manipulation Gesture Composition (`Tap Selection + Drag + Corner Scale/Rotate`)**:
  - **Put interaction in the object**: Keep unselected canvas items visually quiet (zero persistent handles, bounding boxes, or detached bottom control bars).
  - **Tap Selection**: `TapGesture` toggles selection state (`selectedID`) and reveals corner scale/rotate handles on the active object only.
  - **120Hz Translation**: Combine `@GestureState` transient offset with `DragGesture(minimumDistance: 2)` so live dragging stays allocation-free at 120Hz without fighting parent `ScrollView` axes, committing final position on `.onEnded` with a velocity-preserving `.spring(response:dampingFraction:)`.
  - **Corner Scale/Rotate & Accessibility Parity**: Compose `.simultaneously(with:)` / `.sequenced(before:)` `MagnifyGesture` + `RotateGesture` (or corner-handle drag vector math) clamped to safe bounds, and pair every direct-manipulation surface with `.accessibilityAdjustableAction`, `.accessibilityAction(named:)`, and `@Environment(\.accessibilityReduceMotion)` parity for VoiceOver and Switch Control.
- **Immediate Checklist**:
  1. Define feedback intent and semantic sound/haptic/spring completion beat (`0ms` instant vs `150–200ms` micro vs `500–700ms` reveal, `60–80ms` stagger) before choosing spring bounce or `.sensoryFeedback`.
  2. Put manipulation directly on the object (`Tap Selection + Drag + Corner Scale/Rotate`) with quiet unselected states and VoiceOver action parity.
  3. Gate `DebugTuningStore` / `DebugTuningDrawer` behind `#if DEBUG` (`Expose -> Tune -> Save -> Lock in`) and verify `accessibilityReduceMotion` + single-layer Liquid Glass contrast.

## Absorbed contract routing (preserves original card headings/slugs)

- **Card 2 / TK19 K1–K14:** [TaskGroup cancellation](taskgroup-cancellation-contract.md), `CS-014`: scope exit waits for all children; cancel losers, observe admission Bool, test first-success/all-fail/parent-cancel via controlled latches.
- **Card 3 / TK22 K1–K41 and Card 6 / TK05 K1–K15:** [Geometry and View ownership](geometry-and-view-contract.md), `CS-011`, `verify-view-contract`: minimal Equatable & Sendable projection; task/data/UI owner/cancellation/recovery; current SDK + real build/profile evidence.
- **Card 5 / TK02 + TK04/TK07 SwiftUI slices, TK23 K1–K13, TK09 source gates:** [Motion, animator and native gates](motion-animator-and-native-gates.md), `CS-009`, `CS-015`, `CS-016`, `check-interaction-contract`: sound/haptic/spring semantic completion, instant conditions, numeric restraint and input/a11y fallbacks.
- **TK06 K1–K33:** [AsyncStream](asyncstream-backpressure-lifecycle.md), `CS-012`, `check-stream-contract`: four stream classes, explicit policy, YieldResult, idempotent observer/timer cleanup and slow-consumer tests.
- **TK16 K1–K35:** [Swift 6.2 isolation](swift-62-isolation-contract.md), `CS-013`, `verify-swift62-migration`: configuration-scoped caller isolation, explicit @concurrent work and four-axis migration evidence.

TK02/TK22 derive from local third-party skills, **not Apple official API documentation**. Apply contracts during planning, implementation/review and release acceptance; bind every concrete API claim to the current SDK docs and actual build outputs. Do not equate a clean source heuristic with runtime correctness.
