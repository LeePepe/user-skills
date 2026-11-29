---
name: apple-qa-explorer
description: "Drive macOS apps and iOS simulators non-intrusively via AXUIElement, ScreenCaptureKit, xcrun mcpbridge/simctl, and runtime introspection hooks; hunt cross-surface/statusbar/state bugs (QA-001..QA-005) and bridge screenshots into my-designer. Not for SwiftData schema modeling or App Store privacy manifests."
---

# apple-qa-explorer

Non-intrusive macOS & iOS runtime explorer, deterministic functional/state bug hunter (`QA-001..QA-005`), and live-screenshot bridge into [`my-designer`](../my-designer/SKILL.md).

## `/howto` P7 Global 5-Tuple

| Dimension | Contract |
|---|---|
| **Inbound** | Live macOS app name/bundle (main window + `NSStatusBarWindow` / `NSPanel`), booted iOS Simulator UDID, runtime introspection snapshot (`qa-runtime-state.json` or inline `--spec-json`), and rendered/captured high-DPI PNG screenshots + geometry frames. |
| **Internal** | `scripts/apple_qa_explorer.py`: zero-token rule catalog (`list-rules`), background AX + notification driver (`snapshot`, `act`, `explore`), deterministic cross-surface & invariant auditor (`inspect-app` / `audit-bugs`), and `--with-designer` bridge. |
| **Calls** | macOS `System Events` AX inspection, `DistributedNotificationCenter` (`swift -e` / `osascript` without stealing user cursor focus), `screencapture -x -l`, `xcrun simctl io` / `xcrun mcpbridge`, and `skills/my-designer/scripts/verify_design_cases.py`. |
| **PointsTo** | Unified QA report JSON merging functional/state bugs (`[FUNC_BUG]`: `QA-001..QA-004`) with UI visual/geometry defects (`[UI_DEFECT]`: `QA-005`) plus reproducible surface paths and remediation hints. |
| **Trigger & Notify** | Invoked for live macOS/iOS app exploration, MenuBar vs main-window token/metric parity audits, Goal workbench state-invariant checks, or combined functional + UI visual patrol; exits `2` under `--strict` on blocking findings. |

## Core Responsibility Boundary (Bug Hunter + `my-designer` Bridge)

1. **`apple-qa-explorer` owns hands-on background driving + `[FUNC_BUG]` detection + evidence export**:
   - **`snapshot`**: Reads macOS windows (`NSWindow`, `NSStatusBarWindow`, `NSPanel`) or iOS Simulator AX trees, window coordinates, and app introspection snapshots (`~/Library/Application Support/<App>/qa-runtime-state.json`), and exports high-DPI PNGs.
   - **`act` / `explore`**: Dispatches background actions (switch sidebar section, switch Goal filter, expand/collapse disclosure rows, open/close MenuBar StatusBar panel, smooth scroll) via `DistributedNotificationCenter` or AX actions without hijacking the hardware mouse.
   - **`inspect-app` / `audit-bugs`**: Evaluates deterministic cross-surface parity, MenuBar status/bounds health, Goal stream invariants, and dead interactions / format leaks (`NaN`, `inf`, `null`, `undefined`, `%lld`, `%@`).
2. **`my-designer` owns `[UI_DEFECT]` visual & layout gates (`--with-designer`)**:
   - Automatically forwards captured surface PNGs and optional geometry JSON to `skills/my-designer/scripts/verify_design_cases.py` (`check-whitespace-ratio --persona compact`, `audit-geometry`, optional `vision-audit`) and merges visual failures as `QA-005` (`[UI_DEFECT]`).

## Deterministic QA Rule Matrix (`QA-001` – `QA-005`)

| Rule ID | Code | Kind | Core Invariant & Detection Contract |
|---|---|---|---|
| `QA-001` | `CROSS_SURFACE_DATA_DRIFT` | `[FUNC_BUG]` | StatusBar `todayTotalTokens` / `periodTotalTokens` / `CPU` / `CLI` availability or active token sum (must include `outputTokens`) drifts from `overall`, or `sidebarBadges["goalWorkStream"]` disagrees with Goal Workbench active/anomaly counts. |
| `QA-002` | `STATUSBAR_STATE_OR_TITLE_ANOMALY` | `[FUNC_BUG]` | Populated StatusBar has empty/garbled `buttonTitle`, `toolTip` or `summaryMenuTitles` say `"Status unavailable"` while `overall.cliEntries` has live data, or open popover frame is `<= 10pt` or off-screen. |
| `QA-003` | `GOAL_STREAM_INVARIANT_MISMATCH` | `[FUNC_BUG]` | `pulseGoalsCount` or `focusAnomalyCount + steadyDeliveredCount` contradicts `totalGoalsInArray`, `filterCounts` contradict total/buckets, focus anomaly bucket retains completed/delivered goals, or filter switch leaves state unchanged. |
| `QA-004` | `DEAD_INTERACTION_OR_FORMAT_LEAK` | `[FUNC_BUG]` | Any surface/AX/menu string leaks `NaN`, `inf`, `null`, `undefined`, unformatted `%lld` / `%@` / `%d`, raw localization keys, or an `act`/`explore` interaction produces zero state delta. |
| `QA-005` | `UI_DESIGNER_BRIDGE_DEFECT` | `[UI_DEFECT]` | `verify_design_cases.py` (`check-whitespace-ratio`, `audit-geometry`, or `vision-audit`) reports excessive dead space, AABB text/control collision, clipping, or visual defects on captured screenshots. |

## Guardrails

1. **Zero Cursor Hijack**: Prefer app introspection notifications (`DistributedNotificationCenter`) and background `AXUIElement` actions (`AXPress`, `AXScrollToVisible`) over synthetic Quartz mouse clicks.
2. **Evidence Before Verdict**: Always persist or pass the inspected runtime state JSON and per-surface PNG paths so findings remain replayable offline via `--state-file` or `--spec-json` (regression cases live in [`references/eval-cases.json`](references/eval-cases.json); run via `skill_contract.py eval`, do not view full JSON).
3. **Sibling Routing**:
   - SwiftUI layout redesign, `design.md`/`spec.md` authoring, or standalone Visual Traceback -> `my-designer`.
   - Instruments hitch profiling, crash-swarm isolation, pure-SwiftPM `.app` notarization, or App Store rejection manifests -> `ios-debugging-performance`.
   - `swift build`, `swift test`, `xcodebuild`, or `.xcresult` triage -> `xcode-cli`.

## CLI Quick Reference

```bash
# List all deterministic QA rules (QA-001..QA-005)
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py list-rules

# Inspect a live macOS app (e.g. AIDash), trigger surface rendering, and bridge PNGs to my-designer
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py inspect-app \
  --app AIDash --trigger-actions --with-designer --json --strict

# Offline deterministic audit against a saved runtime state snapshot or inline JSON
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py inspect-app \
  --app AIDash --state-file ~/Library/Application\ Support/AIDash/qa-runtime-state.json --json --strict

# Drive a non-intrusive action or multi-surface exploration patrol
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py act --app AIDash --action open_statusbar --json
python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py explore --app AIDash --with-designer --json
```

## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| primary task | `references/qa-bug-rules.md` | `python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py list-rules` |
| live or snapshot audit | `references/qa-bug-rules.md` | `python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py inspect-app --help` |
| verification | `references/qa-bug-rules.md` | `python3 skills/skill-contract/scripts/skill_contract.py eval --skill apple-qa-explorer --strict` |
