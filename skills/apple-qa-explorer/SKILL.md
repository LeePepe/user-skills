---
name: apple-qa-explorer
description: "Drive macOS apps and iOS simulators non-intrusively via AXUIElement, ScreenCaptureKit, simctl, and runtime introspection (macOS/iOS 模拟器无侵入运行态 QA 探查、遮挡截断与交互缺陷检测; No-Walkthrough 3s discoverability, QA-001..QA-009). Not for SwiftData modeling or App Store privacy manifests."
---

# apple-qa-explorer

Non-intrusive macOS/iOS runtime exploration and deterministic QA auditing for nine replayable rules.

## Global 5-tuple

| Dimension | Contract |
|---|---|
| Inbound | App name or simulator UDID, `qa-runtime-state.json`/`--spec-json`, and optional PNG/geometry evidence. |
| Internal | `scripts/apple_qa_explorer.py` facade plus `scripts/qa_explorer_core/` auditors and drivers. |
| Calls | Background DistributedNotificationCenter, System Events AX, `screencapture`, `xcrun simctl`, and the `my-designer` verifier. |
| Output | JSON report with findings, counts, evidence paths, and replayable state source. |
| Exit | `--strict` returns 2 for findings; clean reports return 0. |

## Rule matrix

| Rule | Kind | Gate |
|---|---|---|
| QA-001 `CROSS_SURFACE_DATA_DRIFT` | `[FUNC_BUG]` | StatusBar/Overall totals, CLI output-token sums, CPU/CLI parity, Goal badge. |
| QA-002 `STATUSBAR_STATE_OR_TITLE_ANOMALY` | `[FUNC_BUG]` | Populated title/tooltip, unavailable summaries, and panel bounds. |
| QA-003 `GOAL_STREAM_INVARIANT_MISMATCH` | `[FUNC_BUG]` | Goal partition, filter, stale-terminal, and rendered-count invariants. |
| QA-004 `DEAD_INTERACTION_OR_FORMAT_LEAK` | `[FUNC_BUG]` | Raw values/format strings/localization keys and zero-delta actions. |
| QA-005 `UI_DESIGNER_BRIDGE_DEFECT` | `[UI_DEFECT]` | `my-designer` whitespace/geometry/vision bridge, runtime log × screenshot cross-veto (`log_screenshot_veto`), and `worst_of_platforms` (`min`) score aggregation. |
| QA-006 `UI_PERF_HITCH_AND_REDRAW_STORM` | `[PERF_BUG]` | Hitch/frame budgets, action latency, main-thread stalls, and redraw storms. |
| QA-007 `BEHAVIOR_STATE_MACHINE_DESYNC` | `[BEHAVIOR_BUG]` | Loading, empty/error, navigation, and selection state-machine consistency. |
| QA-008 `INTERACTION_CLOSED_LOOP_FAILURE` | `[INTERACTION_BUG]` | Toggle round trips, scroll anchors, dead scroll, AX targets, focus, and the 8-action Compressed Accessibility Tree agentic protocol (`1 Verify = 1 Assertion`, fatal zeroing). |
| QA-009 `FIRST_TIME_DISCOVERABILITY_OR_UNDERSTATED_CONTROL` | `[DISCOVERABILITY_BUG]` | "No Walkthrough, No Hints" cold-start observation: understated controls disguised as static labels/captions and >3s (`3000ms`) first-time signifier hesitation or walkthrough crutches. |

## CLI

```bash
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py list-rules
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py inspect-app --app AIDash --state-file <state.json> --json --strict
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py inspect-app --app AIDash --spec-json '<json>' --dimension perf --measure-perf
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py explore --app AIDash --measure-perf --with-designer --json
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py explore --app CyclingApp --sim-udid booted --bundle-id com.leepepe.CyclingApp --flow-steps select_tab:today,open_detail:multiHazard --with-designer --json
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py act --app AIDash --action select_section:goalWorkStream --dry-run --json
```

`--dimension` accepts `all`, `func`, `perf`, `behavior`, `interaction`, `discoverability`, and `ui`. Live `explore --measure-perf` (or `inspect-app --trigger-actions --measure-perf`) separates `dispatchLatencyMs` from end-to-end runtime snapshot acknowledgement (`latencySource: state_ack`, polling at most 300ms after dispatch). A snapshot update is not proof of paint completion or action causality. Without acknowledgement, successful dispatches expose `notification_roundtrip` transport timing, excluded from QA-006's UI latency gate; failed dispatches have no `latencyMs` and are not injected into audit logs. `changed` is recorded only for compared snapshots; unobserved changes use `allowNoOp: true`. JSON exposes `measured_perf`, `measured_action_latencies`, and `audited_state`; replay the last object via `--spec-json` for identical QA-006 results. Offline inputs and dry runs never dispatch or manufacture samples.

## Evidence and safety

- Prefer app introspection notifications and AX actions over synthetic mouse or keyboard events; never steal cursor focus.
- **"No Walkthrough, No Hints" First-Time Discoverability Audit (`QA-009` / Saber Lesson 9.03 & Prompt #11)**: Audit every primary and secondary flow from a cold-start, zero-prior-assumption perspective—never mask weak affordance behind onboarding coach marks, tooltip walkthroughs, or `"Tap here to..."` hint overlays. Flag (1) `understated_control_as_static_label`: interactive actions/toggles/pickers/switchers rendered like plain static text/captions without visual signifiers (e.g., *Daypond*'s hidden sound switcher with `looksLikeStaticText` / `affordanceStyle: "plain_text"` / tap-bound `AXStaticText` lacking pill/icon/chevron/elevated chrome), and (2) `three_second_discoverability_breach`: any primary/secondary flow entry where a first-time user lacks a clear non-text visual signifier within `3000ms` (`hesitationMs > 3000` / `timeToFirstSignifierMs > 3000` / `hasClearSignifierWithin3s: false`) or gates discovery behind mandatory walkthrough/coach-mark overlays.
- **Compressed Accessibility Tree 8-action agentic protocol (`TK08`)**: Drive persistent-state simulator/app flows via `capture_screen` (`@eN [role] 'label'`), `tap_element`, `fill_field`, `swipe`, `assert_visible`, `assert_not_visible`, `record_soft_assertion` (requiring non-empty `evidence` + `why_soft`), and `complete_step`. Enforce `1 Verify = 1 Assertion` and fatal-step zeroing (`fatal_failed => overall_score = 0`; missing `complete_step` zeroes the step).
- **Runtime console log × screenshot cross-veto & `worst_of_platforms` (`TK09` / QA-005)**: Visually clean screenshots still fail `QA-005` (`log_screenshot_veto`) when `runtimeLogs`/`consoleLogs`/`consoleErrors` contain `UIViewAlertForUnsatisfiableConstraints` / `Unable to simultaneously satisfy constraints` / `Layout Constraint Violation`, uncaught exceptions/`fatalError`, or `CUICatalog: Invalid asset name` / `No image named` / `No symbol named` missing-asset warnings. Multi-platform scores aggregate strictly as `min(platform_scores)` (`worst_of_platforms`), never averaging iPhone + iPad + Mac scores.
- Keep the inspected state JSON and every PNG/geometry path in the report so findings are replayable.
- `--with-designer` owns only QA-005 visual checks; performance and behavior checks remain deterministic and offline.
- AIDash state, screenshots, and `qa-auth.token` auto-discover under `Application Support/<App>/qa/` before legacy top-level paths. Simulator flows write a command inbox, post Darwin notifications, and capture `sim-step-XX-<slug>.png` evidence for every step.
- Flat `qa-runtime-state/v1` snapshots (including CyclingApp/VitalStride `selectedTab`, readiness, workout, and waypoint keys) are normalized non-destructively for iOS navigation/behavior checks.
- **iOS 26/27 Simulator runtime pitfalls, Flight A/B & Bug-First proof**: Enable full software keyboards via `com.apple.keyboard.preferences` (`AutomaticMinimizationEnabled=false`; Xcode 27 uses `DeviceHub.app`). Grade `WKWebView` blank surfaces, `UIKeyboard` corner bleed, and status-bar contrast (`statusBarContrastProbe`) only on composited `simctl io screenshot` + DOM text + active `topViewController.view` (never `drawHierarchy`), walk `shadowRoot` for Web Component feeds, explicitly reset persisted `InPrivate` state, use `simulator_locale_launch_args` + `compute_flight_ab_attribution` for ExP Flight OFF/ON & Locale/RTL sweeps, generate receipts from JSON, and file screenshot + `simctl io recordVideo` MP4 Bugs before any product fix. See [`ios-simulator-pitfalls.md`](references/ios-simulator-pitfalls.md).
- Use [`qa-bug-rules.md`](references/qa-bug-rules.md) for the runtime schema and thresholds. The active replay corpus is [`eval-cases.json`](references/eval-cases.json).

## Repo capability vs skill utilization

`repo 只做能力，skill 做利用方式和 debug 怎么用`: product/shared-kit repos own only lightweight `OSSignposter` intervals (`com.leepepe.<App>.qa.signpost`), `qa-runtime-state.json`, and command listeners. They never own xctrace wrappers, XML parsers, or QA grading. This skill owns headless record/export, deterministic XML/JSON replay, and QA-006 correlation.

Use `--flow-steps ... --with-instruments --instruments-template "Animation Hitches" --instruments-duration 5 --with-designer` to correlate **action ➜ screenshot occlusion (QA-005) ➜ state & discoverability invariants (QA-001..004, 007..009) ➜ hitch/View-body trace (QA-006)**. For CI, replace live capture with `--xctrace-input scripts/fixtures/xctrace_clean.xml` or an existing `.trace` bundle. `--xctrace-input` is offline and never records.

## Routing boundaries

SwiftUI redesign and standalone visual traceback route to `my-designer`; this skill owns xctrace utilization and debug correlation; Instruments packaging and deeper five-bucket profiling route to `ios-debugging-performance`; Swift build/test and Xcode triage route to `xcode-cli`. Product repositories retain only the runtime hooks above.
