# Test Contracts, Parameterized Evals, Anti-Inflation & Regression Gates (`TK25` + `TK20` + `TK08` / Card 12)

Canonical L1 testing & evaluation drawer for [`SKILL.md`](../SKILL.md) and [`architecture-data-testing-cards.md`](architecture-data-testing-cards.md). Validated via `scripts/audit_arch_testing.py audit-source` (`AT-005`, `AT-006`, `AT-012`, `AT-013`, `AT-014`) and `check-test-contract --strict`.

---

## 1. Pre-Coding Admission Contract & 3-Plane Recovery (`TK25` `K4–K7`, `TC-001/002`)

- **Admission & Failure First (`TC-001`)**: Before writing production code, record accepted input domains, rejected/malformed input boundaries, expected observable outputs/errors, and fail-first test IDs (`RED -> minimal GREEN`). Distinguish genuine pre-fix assertion failures from compiler errors.
- **Task / Data / UI 3-Plane Recovery Table (`TC-002`)**: Every behavioral suite must verify owner, cancellation, and recovery across `task` (cooperative cancel + clean restart), `data` (rollback/preserved cache + idempotent retry), and `ui` (dismissal/error banner + retry restoration)—never rely on `Task.sleep` / `Thread.sleep` sync (`AT-006`).

## 2. Stable Black-Box Seams, Snapshots & Mutation Sensitivity (`TK25` `K9–K28`, `TC-003/004`)

- **Stable Black-Box Input/Output Seams (`TC-003`)**: Bind assertions to public protocol inputs, domain outputs, persisted state, and user-observable route transitions rather than private SwiftUI view hierarchies or internal helper methods. Capture characterization tests **before** refactoring and tighten assertions **after** migration.
- **Risk-Proportional Gate Combination**: Snapshots catch pixel shifts only—always pair snapshots with flow/integration tests (for interaction state machines, Dynamic Type, VoiceOver, and cross-device flows) plus coverage ratchets.
- **Mutation / Fault-Injection Sensitivity & Repeat Policy (`TC-004`)**: Prove tests actually fail when behavior breaks (`AT-005` bans assertionless tests, and vacuous `#expect(true)` never proves sensitivity). Record `>=1` seeded mutation or injected fault (`mutation_or_fault_cases`) caught by an assertion failure, alongside an explicit `repeat_run_policy` (flake/concurrency repeat count or scheduled cadence) so non-deterministic flakes are caught rather than masked.

## 3. Swift Testing Parameterized Evals (`TK20` `K1..K12`, `AT-012`, `AT-013`)

Grounded in [Apple Developer — Implementing parameterized tests](https://developer.apple.com/documentation/testing/parameterizedtesting). Turn boundary matrices into auditable datasets with per-sample failure diagnostics (parameterization structures input matrices; concurrency isolation still routes to `ios-concurrency-swiftui` and real system seams to Card 14):

| Gate | Engineering Contract | Anti-Pattern & Deterministic Rule |
|---|---|---|
| **1. Collection Gate (`集合门`, `K2/K8`)** | Declare named input collections covering all **5 boundary buckets**: `normal`, `empty`, `extreme`, `invalid`, and `regression` (`@Test(arguments: cases)`), supporting `async throws` actor/network contracts (`K5`). | Padding counts with happy-path samples or duplicating copy-pasted single-input test functions (`K1/K7`). |
| **2. Loop Ban (`K6/K7`, `AT-012`)** | Hoist sample arrays into `@Test(arguments: samples)` so Swift Testing binds each `(input, expectation, failure explanation)` diagnostic independently. | **`AT-012` (`IMPERATIVE_FOR_LOOP_IN_SWIFT_TEST`)**: Writing `for item in samples { #expect(...) }` inside an unparameterized `@Test`, which aborts or swallows exact sample identity on failure. |
| **3. Scale Gate (`规模门`, `K3/K4/K9`, `AT-013`)** | Estimate `|A| × |B|` before passing multiple collections (`5 × 100 = 500` runs). Use **`@Test(arguments: zip(a, b))`** for 1-to-1 paired expectations (`5` pairs), or attach an explicit `.timeLimit(...)` / `// SCALE_BUDGET:` trait when full Cartesian coverage is intentional. | **`AT-013` (`UNBOUNDED_CARTESIAN_PARAMETERIZED_TEST`)**: Passing `@Test(arguments: colA, colB)` without `zip(...)` or an explicit time/scale budget. |
| **4. Diagnostic Gate (`诊断门`, `K10`)** | Conform custom argument structs/enums to **`CustomTestStringConvertible`** (`testDescription`) or descriptive `CaseIterable` enum cases so red runs pinpoint the exact sample without re-running the dataset. | Passing opaque raw tuples or unnamed blobs whose failure log prints unreadable memory/default dumps. |

## 4. Agentic Flow Anti-Inflation, Fatal Zeroing & Accessibility Hooks (`TK08`, `AT-014`, `TC-007`)

Adopted from `expo/eval-harness` `ios_agentic` evaluation discipline (paired with `apple-qa-explorer` compressed accessibility-tree actions):
1. **`1 Verify = 1 Assertion` Anti-Inflation Rule**: Every `Verify:` requirement in a test/flow plan maps **1-to-1** to exactly **one** recorded assertion (`len(verify_lines) == len(assertions)`). Splitting one check into 4 trivial sub-assertions to inflate pass rates—or omitting a check—is a fatal discipline violation.
2. **Hard vs Soft Assertions & Fatal-Step Zeroing**: Prefer structural **Hard Assertions** (`assert_visible` / `assert_not_visible` / `#expect`). Any **Soft Assertion** must include non-empty `evidence` and `why_soft`. If **any** assertion not explicitly marked `(non-fatal)` fails—or if the step times out before completion—the **entire step score is zeroed (`0` points)**.
3. **Core Navigation `accessibilityIdentifier` Hook (`AT-014`)**: Primary `NavigationStack` roots, destination screens, tabs, and sheets must expose stable `.accessibilityIdentifier("...")` hooks so accessibility-tree evaluators never fall back to brittle screen coordinates.

## 5. 3-Stage Evidence & Current SDK Authority (`TK25` `K29–K34`, `TC-005/006`)

- **Provenance & Non-Official Disclaimer (`TC-005`)**: Synthesized from `claude-code-apple-skills/skills/testing/test-contract/SKILL.md`, `skills/testing/tdd-refactor-guard/SKILL.md`, `skills/testing/flow-walkthrough/SKILL.md` (**local skill digest, NOT official Apple API documentation**), plus Apple `testing/parameterizedtesting`. Ground SDK/XCTest/Swift Testing behavior in **current Apple SDK documentation** and real `xcode-cli` test runs.
- **3-Stage Gate (`TC-006`)**: Require test-contract evidence across `plan` (admission + 5 boundary buckets), `review` (RED -> minimal GREEN + `AT-005/006/012/013` clean), and `release` (mutation sensitivity + repeat-run flake check + 1:1 verify/assertion discipline green).

## Minimal `check-test-contract` Manifest Schema

```json
{
  "stage": "release",
  "admission_failure_contract": {"accepted_inputs": ["valid_url"], "rejected_inputs": ["empty_scheme"], "red_to_minimal_green_recorded": true},
  "lifecycle_recovery": {
    "task": {"owner": "SyncActor", "cancel": "Task.checkCancellation()", "recover": "retry fresh task"},
    "data": {"owner": "StoreAdapter", "cancel": "rollback transaction", "recover": "replay queued payload"},
    "ui": {"owner": "ScreenModel", "cancel": "dismiss spinner", "recover": "error banner + Retry CTA"}
  },
  "black_box_seams": {"public_io_boundary": "RouterProtocol.resolve(url:)", "couples_to_private_views": false},
  "parameterized_eval": {"boundary_buckets": ["normal", "empty", "extreme", "invalid", "regression"], "uses_custom_test_string_convertible": true, "pairing_mode": "zip"},
  "sensitivity_and_flake": {"mutation_or_fault_cases": [{"id": "MUT-1", "seeded_defect": "drop nil guard", "caught_by_test": "RouterContractTests.invalidScheme"}], "repeat_run_policy": "swift test --repeat-count 5"},
  "assertion_discipline": {"verify_lines": ["Detail screen visible", "(non-fatal) Subtitle formatted"], "assertions": [{"severity": "hard", "fatal": true, "passed": true, "check": "detail-root"}, {"severity": "soft", "fatal": false, "passed": true, "check": "subtitle", "evidence": "@e4 'Updated'", "why_soft": "text formatting check"}]},
  "stage_evidence": {"plan": "briefs/TK2.md", "review": "swift test exit=0", "release": "mutation + 5x repeat exit=0"},
  "authority": {"non_official_source_acknowledged": true, "sdk_version": "Xcode 16.2 / Swift Testing", "sdk_doc_ref": "Apple testing/parameterizedtesting", "build_test_evidence": "swift test exit=0"}
}
```
