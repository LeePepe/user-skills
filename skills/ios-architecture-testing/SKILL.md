---
name: ios-architecture-testing
description: "Design state-driven iOS navigation/migrations, SwiftData VersionedSchema contracts, Swift Testing parameterized evals, behavior/regression gates, bounded refactors, CloudKit/Push/HealthKit seams, and Apple Intelligence/multi-platform fallbacks. Not for Instruments profiling or App Store submission gates."
---

# ios-architecture-testing

End-to-end iOS/macOS architecture, SwiftData persistence migration, Swift Testing & behavior-contract gates, controlled batch refactoring, HealthKit/system protocol seams, and Apple platform capability integration skill distilling **6 `TIA-3` Knowledge Vault cards** plus parameterized eval and sensor-seam contracts.

## `/howto` P7 Global 5-Tuple

| Dimension | Contract |
|---|---|
| **Inbound** | iOS/macOS navigation & deep-link models, SwiftData `@Model` / `VersionedSchema` definitions, Swift Testing / XCTest suites, batch-refactor work packages (`Owned Paths` + DAG), CloudKit/Push/HealthKit/Widget integrations, or Apple Intelligence / Core ML / 5-platform capability matrices. |
| **Internal** | `scripts/audit_arch_testing.py`: deterministic source scanner (`audit-source`), capability & 5-platform fallback validator (`check-capability-matrix`), navigation/OS-migration/a11y verifier (`check-navigation-acceptance`), SwiftData dual-I/O migration checker (`check-swiftdata-contract`), test-contract/sensitivity checker (`check-test-contract`), simplify-refactor evidence checker (`check-refactor-evidence`), 6-card catalog (`list-cards`), and plumbing check (`check-card-coverage`). |
| **Calls** | Zero-token Layer-0 Python CLI (`audit_arch_testing.py`); coordinates with `codebase-design` for deep seams/`CONTEXT.md`, `xcode-cli` for `swift test` / `xcodebuild test`, `apple-qa-explorer` for compressed AX-tree replay, and `skill-contract` for skill deduplication audits. |
| **PointsTo** | State-driven router & per-flow assistive-input contracts, read+write verified SwiftData migrations, parameterized & non-brittle behavior gates, conflict-free refactor waves, `HKHealthStore`/CloudKit/Push seams with `nil` anti-fabrication guards, and 5-platform fallback matrices. |
| **Trigger & Notify** | Invoked during pre-code planning, implementation review, and pre-release acceptance for iOS navigation, SwiftData schema evolution, TDD/parameterized evals/refactor guardrails, CloudKit/Push/HealthKit adapters, or Apple Intelligence / watchOS / visionOS boundaries; exits `2` under `--strict` on violations. |

## When-to-Read & Progressive Disclosure Routing

- **Layer 0 (Deterministic Gate First)**: Run `scripts/audit_arch_testing.py` subcommands (`audit-source`, `check-capability-matrix`, `check-navigation-acceptance`, `check-swiftdata-contract`, `check-test-contract`, `check-refactor-evidence`) before approving plans, diffs, or release sign-offs. Note: `check-card-coverage` verifies catalog/probe plumbing only, never exhaustive semantic article or product migration proof.
- **Layer 1 (6-Card Index & Focused Acceptance Drawers)**:
  - Overview & Cards 10–15: [`references/architecture-data-testing-cards.md`](references/architecture-data-testing-cards.md)
  - Card 10 Navigation, OS Migration & Assistive Input: [`references/navigation-migration-acceptance.md`](references/navigation-migration-acceptance.md)
  - Card 11 SwiftData Schema Evolution & Dual Read/Write Fixtures: [`references/swiftdata-migration-contract.md`](references/swiftdata-migration-contract.md)
  - Card 12 Swift Testing Parameterized Evals, Anti-Inflation & Regression Gates: [`references/test-contract-and-regression-gates.md`](references/test-contract-and-regression-gates.md)
- **Layer 2 (Script-Only Regression Drawer)**: Run [`references/eval-cases.json`](references/eval-cases.json) via `skill_contract.py eval --skill ios-architecture-testing --strict` (never load full JSON into LLM context).
- **Sibling Routing**:
  - Swift 6/6.2 strict concurrency, `Sendable` / actor isolation, task cancellation, SwiftUI `@Observable` view trees, or spring/haptic/Liquid Glass feel -> `ios-concurrency-swiftui`.
  - Bug-hunt swarms, Instruments profiling, pure-SwiftPM macOS MenuBar `.app` signing/notarization, or App Store rejection/privacy manifests -> `ios-debugging-performance`.

## Complete 6-Card Coverage Matrix (`TIA-3` + Parameterized & Sensor Extensions)

| # | Knowledge Vault Card (`knowledge-vault/concepts/`) | Core Engineering Contract | Deterministic Script Rules & Subcommands |
|---|---|---|---|
| 10 | `ios-architecture-navigation-migration.md` | Admission/failure boundary, task/data/UI `owner-cancel-recover`, router state diagram BEFORE views/deep-links, `#if os(macOS)` vs `#if os(iOS)` divergence, per-OS compile + runtime matrix, per-flow VoiceOver/Dynamic Type/keyboard/assistive input & copy-rework guard, SDK authority | `AT-001`, `AT-002`, `AT-011`, `AT-014` (`MISSING_CORE_NAV_A11Y_IDENTIFIER`), `check-navigation-acceptance` |
| 11 | `swiftdata-persistence-and-migration.md` | Pre-change uniqueness/optionality/cycle/deleteRule/composition inventory, store-preserving failure + retry state machine (ban `deleteStore`/`removeItem` recovery), per-version fixture with **post-migration read AND write-save** assertions, SDK authority | `AT-003`, `AT-004` (incl. `deleteStore`/`removeItem` ban), `check-swiftdata-contract` |
| 12 | `test-contracts-and-regression-gates.md` | Pre-coding admission/failure contract, black-box I/O seams, RED -> minimal GREEN, mutation sensitivity & repeat-run policy, 3-stage (`plan/review/release`) evidence, `@Test(arguments:)` 5 boundary buckets (`normal, empty, extreme, invalid, regression`), `zip(a, b)` vs Cartesian, `CustomTestStringConvertible`, `1 Verify = 1 Assertion` & Fatal zeroing | `AT-005`, `AT-006`, `AT-012` (`IMPERATIVE_FOR_LOOP_IN_SWIFT_TEST`), `AT-013` (`UNBOUNDED_CARTESIAN_PARAMETERIZED_TEST`), `check-test-contract` |
| 13 | `refactor-review-and-skill-audit.md` | Disjoint `Owned Paths` + DAG + verify commands, Simplify Review (duplication, dead abstractions, naming, **general readability / caller cognitive load**, **pre/post performance baseline**, conventions), skill dedup audit, non-official disclaimer & SDK authority | `AT-007`, `check-refactor-evidence` |
| 14 | `feature-generators-and-apple-platform-integration.md` | `CloudKit`, `Push`, `HKHealthStore` (`HealthKit`), Deep-Link & Offline behind injected protocol seams; forbid coercing sparse sensor baselines / `NaN` / `!isFinite` / missing samples into fake `0` / `0.0` (require `nil` / `.insufficientBaseline`) | `AT-008` (CloudKit/Push/`HKHealthStore`), `AT-009`, `AT-015` (`SENSOR_BASELINE_FAKE_ZERO_COERCION`) |
| 15 | `apple-intelligence-and-special-platforms.md` | 5-axis OS/device/permission/model/fallback matrix, 5-platform input modalities (`Touch / Pointer / Watch / Spatial` across iPhone/iPad/Mac/Watch/Vision), timeout/cancel task recovery, `>=1` `unsupported -> fallback -> recovery` test evidence, non-official & SDK authority | `AT-010`, `check-capability-matrix` |

## Core Engineering Guardrails

1. **Navigation Graph First, Divergence & Assistive Input**: Freeze admission/failure rules and router state diagrams before view/deep-link code; diverge `#if os(macOS)` (`NavigationSplitView`/Commander toolbar + `⌘1..⌘4`) vs `#if os(iOS)` (bottom capsule dock/`TabView` + `NavigationStack`) (`AT-011`); expose `.accessibilityIdentifier` hooks on core nav targets (`AT-014`) and verify VoiceOver, Dynamic Type, keyboard, and assistive input per flow (`check-navigation-acceptance`).
2. **Schema Evolution, Store Preservation & Dual Read/Write Proof**: Inventory optionality, uniqueness, cycles, `deleteRule`, and composition before UI; preserve user stores on failure with visible error + retry state machine (ban `deleteStore`/`removeItem` recovery, `AT-004`); keep an immutable fixture for **every** historical schema transition with **post-migration read AND write-save** assertions (`check-swiftdata-contract`).
3. **Parameterized Evals, Anti-Inflation & Sensitivity Gates**: Group `@Test(arguments:)` into 5 boundary buckets (`normal, empty, extreme, invalid, regression`), ban imperative `for ... in` loops inside `@Test` (`AT-012`), pair 1:1 inputs via `zip(a, b)` (`AT-013`), adopt `CustomTestStringConvertible`, enforce `1 Verify = 1 Assertion` with Fatal zeroing, and verify mutation/fault sensitivity (`check-test-contract`).
4. **Simplify Refactors, `HKHealthStore` Anti-Fabrication & 5-Platform Fallbacks**: Reconcile readability and pre/post performance baselines on refactors (`check-refactor-evidence`); isolate `CKContainer`, `UNUserNotificationCenter`, and `HKHealthStore` behind protocols (`AT-008`) while returning `nil`/`.insufficientBaseline` rather than fake `0`/`0.0` on missing/`NaN`/`!isFinite` sensor samples (`AT-015`); verify 5-platform input modalities, task recovery, and `>=1` unsupported-device fallback+recovery test (`check-capability-matrix`). Ground API claims in current Apple SDK docs and real `xcode-cli` builds.

## CLI Quick Reference

```bash
# Verify 6-card catalog plumbing and scan Swift source/tests (AT-001..AT-015)
python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-card-coverage
python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py audit-source --snippet 'NavigationView { Text("Legacy") }' --strict

# Validate 5-platform capability fallback/recovery matrix & disjoint refactor packages
python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-capability-matrix --matrix-json '{"capabilities":[{"name":"ai_summary","availability_checked":true,"fallback_mode":"extractive_summary","permission_denied_handled":true,"offline_or_timeout_budget_ms":2500,"memory_budget_mb":96}]}' --strict

# Validate navigation/migration/a11y, SwiftData read+write fixtures, test contracts, and simplify-refactor evidence
python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-navigation-acceptance --manifest-json @nav.json --strict
python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-swiftdata-contract --manifest-json @swiftdata.json --strict
python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-test-contract --contract-json @test-contract.json --strict
python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-refactor-evidence --evidence-json @refactor.json --strict
```

## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| architecture overview / capability matrix / sensor seam | `references/architecture-data-testing-cards.md` | `python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-capability-matrix --strict` |
| navigation state graph / OS migration / assistive input | `references/navigation-migration-acceptance.md` | `python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-navigation-acceptance --strict` |
| SwiftData schema delta / migration read+write / recovery | `references/swiftdata-migration-contract.md` | `python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-swiftdata-contract --strict` |
| parameterized `@Test` / test contract / mutation / anti-inflation | `references/test-contract-and-regression-gates.md` | `python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-test-contract --strict` |
| batch refactor / simplify review / skill dedup / verification | `references/architecture-data-testing-cards.md` | `python3 skills/ios-architecture-testing/scripts/audit_arch_testing.py check-refactor-evidence --strict` |
