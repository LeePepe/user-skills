# Architecture, SwiftData, Testing & Platform Integration Cards (`TIA-3` Cards 10–15)

Distilled reference drawer for [`SKILL.md`](../SKILL.md). Every rule maps to Cards 10–15 in `knowledge-vault/concepts/` plus parameterized eval and sensor-seam extensions.

> **Authority & Stage Scope**: These cards synthesize third-party local skill descriptions and engineering digests—they are **not official Apple API documentation**. Apply them across **pre-code planning, in-flight implementation review, and pre-release acceptance**, while grounding concrete SDK API claims in **current Apple SDK documentation** and real `xcode-cli` build/test outputs. (`check-card-coverage` checks catalog plumbing only, not semantic product proof.)

---

## Card 10: `knowledge-vault/concepts/ios-architecture-navigation-migration.md`
- **Source Lineage**: `claude-code-apple-skills/skills/ios/coding-best-practices/SKILL.md`, `skills/ios/navigation-patterns/SKILL.md`, `skills/ios/migration-patterns/SKILL.md`, `skills/ios/accessibility-audit/SKILL.md` (local derivative synthesis, not Apple official API documentation).
- **Essence**: Unify state architecture, `NavigationStack`/sheet/tab routing, OS-version API migrations, and accessibility into one verifiable product chain—see full acceptance contract in [`navigation-migration-acceptance.md`](navigation-migration-acceptance.md).
- **Pain-Point FAQs & Checklist**:
  - *Admission, lifecycle & ordering (`K2/K3/K6/K29`)*: Record pre-implementation admission/failure contracts and a task/data/UI `owner-cancel-recover` matrix first; freeze the router state diagram **before** implementing screens or deep-link parsers.
  - *macOS vs iOS divergence (`AT-011`) & OS migration matrix (`K31/K32`)*: Split `#if os(macOS)` (`NavigationSplitView` / Commander `ToolbarItem` + `⌘1..⌘4`, zero mobile bottom capsule dock) vs `#if os(iOS)` (bottom glass capsule dock / `TabView` + `NavigationStack`); verify both compile **and** runtime interaction behavior per declared OS version (`check-navigation-acceptance`).
  - *Accessibility shapes layout AND copy (`K28/K36/K42`, `AT-002`, `AT-014`)*: Retrofitting accessibility forces both layout container **and localized copy** rework; attach `.accessibilityLabel` to icon-only controls, expose `.accessibilityIdentifier` on core nav targets, and run VoiceOver, Dynamic Type, keyboard, and assistive-input checks per core flow.

---

## Card 11: `knowledge-vault/concepts/swiftdata-persistence-and-migration.md`
- **Source Lineage**: `claude-code-apple-skills/skills/macos/swiftdata-architecture/SKILL.md`, `skills/swiftdata/inheritance/SKILL.md`, `skills/generators/persistence-setup/SKILL.md` (local third-party synthesis, not Apple official API documentation).
- **Essence**: SwiftData longevity depends on schema evolution—invariants, `@Relationship(deleteRule:)`, composition vs inheritance, store-preserving recovery, and per-version read+write fixtures precede any View code—see [`swiftdata-migration-contract.md`](swiftdata-migration-contract.md).
- **Pain-Point FAQs & Checklist**:
  - *Pre-change inventory (`K14/K16`)*: Inventory every changed field's type, optionality, `@Attribute(.unique)`, relationship cardinality/cycles, `deleteRule`, and composition over `@Model` inheritance (justified only with stable shared query semantics and a documented migration plan).
  - *Store-preserving recovery state machine (`K10/K12`, `AT-004`)*: Explicit container/context/task/UI owners must preserve the user's existing store on failure, show a visible error, and transition through controlled retry—**never** call `deleteStore` or `try? FileManager.default.removeItem` on a user store as "recovery".
  - *Every-version read + write-save proof (`K25/K26/K32/K33`)*: Retain an immutable SQLite/store fixture for **every** historical schema transition and assert **post-migration read AND write-save** plus relationship/delete/nil integrity (`check-swiftdata-contract`).

---

## Card 12: `knowledge-vault/concepts/test-contracts-and-regression-gates.md`
- **Source Lineage**: `claude-code-apple-skills/skills/testing/test-contract/SKILL.md`, `skills/testing/tdd-refactor-guard/SKILL.md`, `skills/testing/flow-walkthrough/SKILL.md`, plus Apple Developer `testing/parameterizedtesting` and `expo/eval-harness` assertion discipline—see [`test-contract-and-regression-gates.md`](test-contract-and-regression-gates.md).
- **Essence**: Lock user-visible behavior, black-box I/O seams, parameterized boundary datasets, and fault sensitivity across planning, review, and release (`check-test-contract`).
- **Pain-Point FAQs & Checklist**:
  - *Contracts, seams & sensitivity*: Define pre-coding admission/failure rules and task/data/UI recovery; test stable black-box input/output seams (not private view trees); record RED -> minimal GREEN; prove mutation/fault-injection sensitivity under an explicit repeat-run flake policy; avoid `Task.sleep` sync (`AT-005`, `AT-006`).
  - *Swift Testing parameterized evals & anti-inflation (`AT-012`, `AT-013`)*: Sweep 5 named boundary buckets (`normal, empty, extreme, invalid, regression`) via `@Test(arguments:)`, forbid `for ... in` loops inside `@Test` that swallow per-sample diagnostics (`AT-012`), pair 1:1 inputs with `zip(a, b)` instead of unbounded `M × N` Cartesian products (`AT-013`), adopt `CustomTestStringConvertible`, and enforce `1 Verify = 1 Assertion` with Fatal-step zeroing.

---

## Card 13: `knowledge-vault/concepts/refactor-review-and-skill-audit.md`
- **Source Lineage**: `dimillian-skills/orchestrate-batch-refactor/SKILL.md`, `dimillian-skills/review-and-simplify-changes/SKILL.md`, `dimillian-skills/project-skill-audit/SKILL.md` (local third-party synthesis, **not Apple official API documentation**).
- **Essence**: Decompose refactors into bounded work packages with disjoint `Owned Paths`, explicit DAG serialization for shared interfaces, independent `verify_cmd`, reversible commits, and pre-creation skill deduplication (`AT-007`).
- **Simplify Review & Authority (`K25/K26/K44/K46`, `check-refactor-evidence`)**:
  - *6 Simplify Review Dimensions*: Review (1) duplicated logic, (2) dead/pass-through abstractions, (3) naming clarity, (4) **general readability** (control-flow clarity, explicit invariants, and caller cognitive load—never equate a shorter diff with higher clarity), (5) **pre/post performance baseline reconciliation** (compare latency/allocation/I/O against recorded baselines or document a concrete `not_applicable` rationale; route profiling to `ios-debugging-performance`), and (6) existing repository conventions.
  - *SDK & Skill Authority*: Audit existing skills (`skill-retro` / `skill-contract`) before minting new ones; ground any Apple API refactor claim in **current Apple SDK documentation** (`sdk_version`, `sdk_doc_ref`) and real scoped build/test results (`build_exit = 0`).

---

## Card 14: `knowledge-vault/concepts/feature-generators-and-apple-platform-integration.md`
- **Source Lineage**: `claude-code-apple-skills/skills/generators`, `ci-cd-setup`, `cloudkit-sync`, `push-notifications`, plus generic `HealthKit` sensor-seam & anti-fabrication rules.
- **Essence**: Isolate `CloudKit`, `UNUserNotificationCenter`, `HKHealthStore`, deep links, widgets, and offline sync behind injected protocol seams with tested permission-denied, offline retry, and missing-baseline states (`AT-008`, `AT-009`, `AT-015`).
- **Generic Sensor / `HKHealthStore` Seam & Anti-Fabrication `nil` Guard (`AT-008`, `AT-015`)**:
  - *Protocol Seam (`AT-008`)*: Never call `CKContainer.default()`, `UNUserNotificationCenter.current()`, or raw `HKHealthStore()` directly inside feature/view/calculator logic without an injected protocol adapter enabling deterministic permission-denied, empty-sample, and delayed-delivery fixtures.
  - *No Fake `0` Sensor Readings (`AT-015`)*: When sensor/HealthKit samples are missing, sparse (insufficient rolling baseline window), `NaN`, `!isFinite`, or `<= 0` duration/denominator, return explicit `nil` (`Optional`) or a typed `.insufficientBaseline` / `.noData` enum—**never** coerce missing or non-finite physiological/sensor values into `0` or `0.0` (`?? 0`, `?? 0.0`, `isFinite ? x : 0`), which fabricates healthy/zero readings and corrupts downstream trend ratios. Centralize window/tolerance thresholds as named domain constants; product/clinical recommendations require domain owner sign-off.

---

## Card 15: `knowledge-vault/concepts/apple-intelligence-and-special-platforms.md`
- **Source Lineage**: `claude-code-apple-skills/skills/apple-intelligence/foundation-models/SKILL.md`, `skills/core-ml/SKILL.md`, `skills/watchos/SKILL.md`, `skills/visionos/spatial-design/SKILL.md` (local third-party skill summary, **not Apple official API documentation**).
- **Essence**: Gate `FoundationModels`, `Core ML`, `MapKit`, `watchOS`, and `visionOS` capabilities with an upfront 5-axis matrix (`OS / device / permission / model / fallback`), 5-platform input adaptation, lifecycle recovery, and executed unsupported-device tests (`AT-010`, `check-capability-matrix`).
- **Mandatory Multi-Platform & Fallback Subcontracts (`K6/K29/K45/K46/K47/K55`)**:
  - *Lifecycle Matrix (`owner / cancellation / recovery`, `K6`)*: Every inference, map, or cross-device sync operation declares task/data/UI owners, cooperative cancellation, timeout + peak-memory budgets, **and** a post-timeout/post-cancel task recovery/retry policy (teardown alone is not recovery).
  - *5-Platform Input Modality Matrix (`Touch / Pointer / Watch / Spatial`, `K29`)*: Share domain models and protocol seams across **iPhone, iPad, Mac, Watch, and Vision**, never raw interaction density, window lifecycle, or input assumptions; explicitly declare each target's modality contract (`Touch` on iPhone/iPad, `Pointer + Keyboard` on Mac/iPad trackpad, `Watch` Digital Crown/double-tap/glanceable actions, `Spatial` eye+pinch indirect gestures & depth).
  - *Executed `unsupported -> fallback -> recovery` Proof (`>=1` Scenario, `K45/K46`)*: Require **at least 1** real test scenario on an unsupported device/OS/disabled-model fixture verifying non-crashing deterministic fallback **and** subsequent recovery/continuation (`unsupported_recovery_scenarios`), backed by test ID + exit=0 artifact.
  - *Source & Current SDK Authority (`K47/K55`)*: Treat upstream skill notes as secondary guidance; verify availability/model APIs against **current Apple SDK documentation** and real `xcode-cli` build/test outputs.
