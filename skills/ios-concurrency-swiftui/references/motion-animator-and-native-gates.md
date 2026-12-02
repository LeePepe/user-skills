# Native interaction, animators and false-friends source gates

Extends Card 5 (`apple-design-and-game-feel.md`, TK02) with SwiftUI source slices of `apple-motion-reduced-motion-contracts.md` (TK04), `emil-spring-choreography-and-interruptibility.md` (TK07), `expo-visual-grader-and-web-to-native-false-friends.md` (TK09), and `swiftui-keyframe-phase-animator-contract.md` (TK23).

## Card 5: semantic feedback, not decorative delay

Sound + haptic + spring express **one semantic completion beat** (TK02 K3): define intent and the committed-state completion time before picking feedback APIs. Do not play success sound/haptic on touch-down before the operation succeeds. Honour system audio/haptic preferences; state remains understandable with sound/haptics/motion off. Material hierarchy must agree with the same event. Keep task/data/UI owner/cancellation/**recovery** explicit; use the [three-plane table](geometry-and-view-contract.md).

These are local engineering defaults, **not Apple official API guarantees**. Bind concrete APIs, modifier order and availability to current SDK docs and real build/runtime evidence (TK02/TK22 authority boundary). Design-only purpose tables/visual grading belong to `my-designer`; executable source gates belong here.

| Implementation decision | Default / acceptance |
|---|---|
| Instant conditions | **0ms** if action is used **>20/day**, repeats confirmation, **or** conveys no spatial relationship; do not make tab/filter/focus changes wait |
| Routine spring | `.spring(duration: 0.28, bounce: 0.08)`; routine `bounce <= 0.12`, not a jelly effect |
| Micro-scale | `0.95–0.97`, default `0.96 -> 1.0` with opacity; `scaleEffect(<0.90)` is blocked for routine UI; never start at zero |
| Interruptibility | Hand off current value/velocity on reverse/retarget; no waiting for a fixed sequence to finish, no routine `.allowsHitTesting(false)` animation lockouts |
| Continuous motion | Remove unneeded/peripheral oscillation; roughly **0.2 Hz** / **4–6s `.repeatForever`** is a vestibular-risk signal, not a medical-safe threshold |
| Loop contract | Record frequency, amplitude, total duration and stop control; autoreversing animations may double a nominal duration's complete period |
| Input modes | Touch action remains immediate; keyboard/focus works without hover; `.onHover` needs a desktop or active pointer capability guard |
| Accessibility | Read `@Environment(\.accessibilityReduceMotion)` and actually gate displacement/oscillation; provide static/color/low-motion state alternatives |

Legacy Saber reveal/stagger tuning tokens in Card 5 are reserved for explicitly scoped, nonroutine signature/onboarding motion; they do not authorize everyday row cascades or override the 0ms frequency gate. Preserve `inspect-pattern` and the existing DEBUG guard. Its historical `CS-011` identifier is namespaced by `card_slug: apple-design-and-game-feel`; the geometry contract uses a distinct `diagnostic_key` with the same legacy numeric ID.

Use the spec's measured drawer/exit/blur budgets where relevant (low-frequency drawer 180–220ms, exit 70%–80% of enter, short 4–8pt travel); **do not** convert a Web curve into an uninterruptible native keyframe lock. Routine transitions can be removed entirely. Purpose, cancellation and Reduce Motion alternatives are first-pass implementation inputs, not final polish.

`check-interaction-contract --path Sources --strict` selects `CS-009`, `CS-010`, `CS-015`, `CS-016`. It checks risky numeric defaults, hit-testing lockouts near animation, mobile hover, materials and animators. Frequency/semantic completion alignment need runtime/spec evidence; token scans cannot infer action counts/day or physical haptic/audio timing.

## TK23 animator contract (K1–K13), gate `CS-015`

| Need (K8) | Choose | Contract |
|---|---|---|
| Few discrete effects/stages | `PhaseAnimator` / `.phaseAnimator` | Non-empty phases; semantic Equatable trigger; nil animation for an instant hop |
| Continuous numeric trajectories, multiple tracks or velocity-preserving interruption | `KeyframeAnimator` / `.keyframeAnimator` | Pure per-frame content; current interpolated value on retarget |

- **K1, K7, K10:** Bind `trigger: some Equatable` to semantic `idle -> success/error/saved`, not one particular button closure. Tap, keyboard, Shortcuts and programmatic recovery share state transitions. Reassigning an equal trigger does not create a new state change.
- **K2:** iOS/iPadOS/Mac Catalyst/tvOS 17+, macOS 14+, watchOS 10+, visionOS 1+; compile actual overload availability and supply static/legacy fallback below deployment floor.
- **K3, K5, K11:** First keyframe run starts with `initialValue`; later resting runs continue from the prior end state. Mid-flight trigger replacement receives the **current interpolated value**. `SpringKeyframe` / `CubicKeyframe` preserve prior velocity unless an explicit initial velocity overrides it. Don't manually reset to origin; test re-entry midway and check continuous value/velocity.
- **K4:** `content` rebuilds every frame. Only lightweight modifier composition belongs there: **no I/O, network/disk, DateFormatter/NumberFormatter, .sorted(), decoding, logging, geometry probing or state mutation**. Hoist work into model/task seams.
- **K6, K9:** With the documented triggered phase modifier, initial rendering uses the first phase; trigger changes advance to the next, wrapping after the last. `animation` may return `nil` for a nonanimated hop. The no-trigger looping overload is a different mode. Validate the specific overload with SDK/build/runtime behavior, not a generic imperative “play” metaphor. Empty `phases: []` or positional `[]` cause a runtime **and visual warning**, not a legal way to disable motion; guarantee >=1 phase or construct a static fallback.
- **K11–K12:** Test semantic triggers through every entry, mid-flight reversal/rapid retrigger, non-empty model guards, old-OS fallback, and actual `accessibilityReduceMotion` behavior. Merely declaring the environment property doesn't prove it is used.
- **K13:** Current Apple [keyframeAnimator](https://developer.apple.com/documentation/swiftui/view/keyframeanimator(initialvalue:trigger:content:keyframes:)) and [phaseAnimator](https://developer.apple.com/documentation/swiftui/view/phaseanimator(_:trigger:content:animation:)) declarations/behavior are authoritative.

## TK09 SwiftUI false-friends, gate `CS-016`

| Source signature | Replace / verify |
|---|---|
| `.navigationBarHidden(true)` or `.toolbar(.hidden, for: .navigationBar)` with fake back `HStack` | Native NavigationStack + navigationTitle + toolbar; retain swipe-back/title collapse/status-bar semantics |
| `.sheet` with custom `Image(systemName: "xmark")`, missing detents or drag indicator | `.presentationDetents([.medium, .large])` + `.presentationDragIndicator(.visible)` inside presented content; test drag dismissal and keyboard avoidance |
| Full-width `List`/`ForEach` row `.scaleEffect(0.9x)` | Background highlight on rows; micro-scale only isolated capsule/floating controls |
| Routine `.delay(Double(i) * ...)` / index waterfall | Zero-delay list/tab presentation; only explicitly scoped first-run onboarding may choreograph entry |
| `.padding(.top, 50)` / `.padding(.bottom, 34)` | System navigation insets or `.safeAreaInset(edge:)`; rotate and resize split windows |

At phone width (~393pt), avoid nested white card boxes; use inset grouped lists, luminance levels and hairlines. Keep spacing hierarchical (row 8pt < group 12–16pt < section 24–32pt), not 16-everything. These two spatial judgments route to `my-designer`, not numeric Swift lint rules. Four observable states remain distinct: Loading / Empty / Error / Stale-While-Revalidate; refresh retains old content.

## Runtime acceptance and scanner limits

Run normal completion, mid-flight cancellation/reverse, Reduce Motion, and **10x rapid taps**; cover Touch / Keyboard / Pointer. Assert bounded tasks, valid semantic feedback, no jump-to-origin and recovery after cancellation/error. Screenshot/console and cross-platform visual scoring route to `apple-qa-explorer` / `my-designer` (no visual grader claimed here).

The scanner balances tokens/closures and masks nested comments/strings; it is **not SwiftSyntax/type inference or path-sensitive proof**. Comments/string tokens cannot satisfy a new gate. Explicit payload types, aliases, helper-based presentation/cleanup, macros, nonroutine animation intent and active pointer abstractions need manual trace and SDK builds. Conservative row/scale/stagger findings need context review; don't delete a real a11y/interaction safeguard to appease a lexical heuristic. A declared Reduce Motion symbol is only a risk signal, not runtime acceptance.
