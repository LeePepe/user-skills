# Navigation, OS Migration & Assistive-Input Acceptance Contract (`TK12` / Card 10)

Canonical L1 acceptance drawer for [`SKILL.md`](../SKILL.md) and [`architecture-data-testing-cards.md`](architecture-data-testing-cards.md). Validated deterministically via `scripts/audit_arch_testing.py check-navigation-acceptance --strict`.

---

## 1. Pre-Implementation Admission & Failure Boundary (`K2/K3`, `NA-001`)

Define **who/what may enter** each route or flow and **when/how failure occurs** before writing screen views or deep-link parsers:
- **Admission Contract**: Required authentication/entitlement preconditions, valid deep-link URL/payload invariants, and rejected-input handling (redirect to safe fallback route, inline gate prompt, or typed error banner).
- **Failure Signals & Resolution Owner**: Enumerate route-resolution failures, missing entity IDs, expired deep-link tokens, and state-restoration mismatches alongside the owning Coordinator/Router type responsible for deterministic fallback.

## 2. Unified Task / Data / UI `owner-cancel-recover` Matrix (`K4–K12`, `NA-002`)

Every navigation-bound workflow must declare explicit ownership, cancellation propagation, and **post-cancellation / post-failure recovery** across all three planes (delegate actor/cancellation mechanics to `ios-concurrency-swiftui`):

| Plane | Mandatory Owner | Cancellation Trigger & Propagation | Recovery / Retry / Safe Terminal Policy |
|---|---|---|---|
| **Task** | Route/screen model or `.task(id: route)` | Pop, sheet dismiss, tab switch, or superseding deep link cancels active handle | Re-entering route or tapping Retry spawns a fresh task from clean state (teardown alone is not recovery) |
| **Data** | Injected repository / persistence actor | Propagates `Task.checkCancellation()` into network/query calls without corrupting cached state | Preserves last valid snapshot, surfaces typed error, and allows idempotent retry |
| **UI** | Explicit value-type `RouterState` (`NavigationPath`, `sheet`, `selectedTab`) | Dismissing modal or popping stack clears transient presentation state atomically | Restores valid parent/root route and focus anchor without back-stack collision |

## 3. Router State Diagram BEFORE Screen & Deep-Link Code (`K14–K19, K29`, `NA-003`)

- **Strict Ordering Gate**: Author and freeze the state/route transition diagram (covering push stack, sheets/fullScreenCovers, tabs, deep-link projection, state restoration, and back-stack invariants) **before** implementing destination views or URL parsers. Retrospective diagrams drawn after screen code do not satisfy planning order.
- **Cross-Platform Root Divergence (`AT-011`)**: Multi-platform apps split `#if os(macOS)` (`NavigationSplitView` or top Commander `ToolbarItem` + multi-column inspector + `⌘1..⌘4` `.keyboardShortcut`, zero mobile bottom capsule dock) vs `#if os(iOS)` (bottom floating glass capsule dock / `TabView` + single-column `NavigationStack`).
- **Core Navigation Hook (`AT-014`)**: Attach stable `.accessibilityIdentifier(...)` hooks to primary navigation destinations, tab items, and sheet roots so compressed accessibility-tree evaluators (`apple-qa-explorer`) can verify transitions deterministically.

## 4. Per-Declared-OS-Version API Migration & Dual Regression Matrix (`K20–K24, K30–K32`, `NA-004`)

Maintain a living OS API migration inventory rather than a one-off deprecation grep (`AT-001` catches `NavigationView`, not every SDK behavior shift):
1. **Inventory Fields**: Deprecated/changed API, target replacement (`NavigationStack`, `.navigationDestination`, `@Observable`, etc.), behavioral delta across OS releases, minimum deployment target (`deployment_floor`), and declared `supported_os_versions`.
2. **Compile AND Runtime Interaction Regression**: Every version in `supported_os_versions` requires **both** a passing build (`compile_passed: true`) **and** executed user-flow interaction verification (`runtime_behavior_passed: true` + `evidence`). Reject "compiles green, interaction semantics drifted."

## 5. Accessibility Shapes Structure AND Copy — Per-Flow Assistive Evidence (`K25–K28, K33–K36, K42`, `NA-005`)

- **Layout AND Copy Rework Guard (`K28`)**: Treating accessibility as a pre-launch patch forces **both** container layout refactoring (Dynamic Type expansion, hit-target geometry) **and localized copy/label rewriting** (`AT-002`). Plan both upfront (`layout_and_copy_upfront: true`).
- **4 Mandatory Per-Flow Passes**: For **every** `core_flow`, record verification across:
  1. **VoiceOver** reading order, rotor semantics, and meaningful action labels;
  2. **Dynamic Type** reflow (up to accessibility sizes without truncation or clipped controls);
  3. **Hardware Keyboard** focus order, Escape dismissal, and `⌘1..⌘4` shortcuts;
  4. **Assistive Input** beyond keyboard shortcuts (Switch Control, Voice Control, Full Keyboard Access, or Pointer/AssistiveTouch target reachability—`⌘1` shortcuts alone never satisfy assistive input).
- **3-Stage Lifecycle Gate (`K42`)**: Apply during `planning` (scheduled flow matrix), `review` (in-flight diff & simulator check), and `release` (all 4 passes executed and green per core flow).

## 6. Source Lineage & Current Apple SDK Authority (`K37–K41, K43–K44`, `NA-006`)

- **Upstream Lineage & Disclaimer**: Distilled from local skill descriptions (`claude-code-apple-skills/skills/ios/coding-best-practices/SKILL.md`, `skills/ios/navigation-patterns/SKILL.md`, `skills/ios/migration-patterns/SKILL.md`, `skills/ios/accessibility-audit/SKILL.md`). This drawer is **secondary engineering guidance, NOT official Apple API documentation**.
- **Current SDK & Real Build Grounding**: Always verify concrete routing/migration API behavior against **current Apple SDK documentation** (`sdk_version`, `sdk_doc_ref`) and real `xcode-cli` build/test execution (`build_test_evidence`). When observed runtime behavior diverges from local notes, current SDK docs and reproducible build/test evidence win.

## Minimal `check-navigation-acceptance` Manifest Schema

```json
{
  "stage": "release",
  "admission_failure_contract": {"entry_conditions": ["authenticated session"], "failure_modes": ["invalid deep-link -> root banner"], "resolution_owner": "AppRouter"},
  "lifecycle_matrix": {
    "task": {"owner": "RouteViewModel", "cancel": "cancel on pop/dismiss", "recover": "fresh task on re-entry/retry"},
    "data": {"owner": "ItemRepository", "cancel": "Task.checkCancellation()", "recover": "retain cached snapshot + retry"},
    "ui": {"owner": "AppRouter", "cancel": "reset sheet/path atomically", "recover": "restore parent route + focus"}
  },
  "router_graph": {"defined_before_views_and_deeplinks": true, "artifact": "spec.md#router-state-diagram"},
  "deployment_floor": "iOS 17.0",
  "supported_os_versions": ["iOS 17", "iOS 18"],
  "api_migrations": [{"legacy_api": "NavigationView", "replacement_api": "NavigationStack", "behavior_delta": "explicit path value binding"}],
  "os_version_regressions": {"iOS 17": {"compile_passed": true, "runtime_behavior_passed": true, "evidence": "OS=17.5 exit=0"}, "iOS 18": {"compile_passed": true, "runtime_behavior_passed": true, "evidence": "OS=18.2 exit=0"}},
  "accessibility_acceptance": {"layout_and_copy_upfront": true, "core_flows": ["inbox_to_detail"], "flow_results": {"inbox_to_detail": {"voiceover": true, "dynamic_type": true, "keyboard": true, "assistive_input": "Voice Control & Switch Control"}}},
  "authority": {"non_official_source_acknowledged": true, "sdk_version": "iOS 18.2 SDK", "sdk_doc_ref": "Apple NavigationStack docs", "build_test_evidence": "swift test exit=0"}
}
```
