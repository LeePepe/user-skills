# Apple QA Explorer Rules, Introspection Schema & `my-designer` Bridge

Reference drawer for [`SKILL.md`](../SKILL.md). Defines the runtime introspection contract, non-intrusive macOS/iOS driving protocol, deterministic `QA-001..QA-005` checks, and `my-designer` visual bridge.

---

## 1. Runtime Introspection State Schema (`qa-runtime-state.json`)

When `--app <AppName>` runs without `--state-file` or `--spec-json`, `apple_qa_explorer.py` resolves `~/Library/Application Support/<AppName>/qa-runtime-state.json` (for `AIDash`: `~/Library/Application Support/AIDash/qa-runtime-state.json`) and supplements it with live macOS `System Events` AX window/menubar metadata when available.

### Canonical Top-Level Sections
- **`overall`** (Main Workspace):
  - `selectedSection`, `selectedDateString`, `todayGrandTotalTokens`, `periodGrandTotalTokens`, `todayTotalCostUSD`, `periodTotalCostUSD`
  - `pendingActionCount`, `completedActionCount`, `windowFrame` (`{x, y, width, height}`)
  - `sidebarBadges`: map of section ID -> badge integer (e.g., `{"goalWorkStream": 3}`)
  - `cliEntries`: list of `{id, displayName, totalTokens, inputTokens, outputTokens, cachedTokens, periodTotalTokens, usedFraction, health, isAvailable}`
- **`goalWorkbench`** (Goal Work Stream):
  - `coverageStatus`, `sampleSize`, `selectedFilter`, `selectedCohortID`, `windowCST`
  - `pulseGoalsCount`, `pulseSessionsCount`, `totalGoalsInArray`, `focusAnomalyCount`, `steadyDeliveredCount`
  - `repoGroupsCount`, `skillCohortsCount`, `unassignedSessionsCount`
  - `firstPassRatePct`, `medianGoalDurationSec`, `spinReworkPct`
  - `filterCounts`: `{all, activeAndBlocked, needsOptimization, delivered}`
  - `focusAnomalyGoals` (optional): list of `{id, status, state}` for focus-bucket staleness verification
- **`statusBar`** (MenuBar `NSStatusItem` + `NSPanel`):
  - `buttonTitle`, `toolTip`, `isPanelOpen` / `isPopoverOpen`, `badgeMetricPreference`, `stateKind` (`populated` | `loading` | `empty` | `error`)
  - `cpuUsagePct`, `memoryUsedBytes`, `memoryTotalBytes`, `memoryPressure`, `storageAvailableBytes`
  - `statusBarTodayTotalTokens` (or `todayTotalTokens`), `statusBarPeriodTotalTokens` (or `periodTotalTokens`)
  - `summaryMenuTitles`: array of rendered `NSMenuItem` summary strings
  - `cliEntries` / `cliEntriesCount`, `panelFrame` (`{x, y, width, height}`), `screenVisibleFrame` (`{x, y, width, height}`)
- **`interactionLog`** (optional action-delta trace from `act` / `explore`):
  - List of `{action, target, before, after, changed}` entries verifying state transitions.

---

## 2. Non-Intrusive Driving Protocol (`snapshot` / `act` / `explore`)

1. **App Introspection Notification Channel (Zero Cursor Hijack)**:
   - Posts `DistributedNotificationCenter` notification `"com.leepepe.<App>.qa.command"` (default `"com.leepepe.AIDash.qa.command"` for `AIDash`, plus `"com.leepepe.AIDash.qa.inspect"` compatibility) via headless `swift -e` without activating foreground mouse focus.
   - Supported commands: `snapshot`, `open_statusbar`, `close_statusbar`, `select_section` (`section` payload), `select_goal_filter` (`filter` payload), `expand_goal` (`goal_id` payload), and `render_live_surfaces`.
2. **macOS AXUIElement & Window Capture**:
   - Reads process windows, `AXRole` / `AXSubrole`, titles, positions, and sizes via `osascript` (`Application("System Events")`) without moving the cursor.
   - Captures window-scoped Retina screenshots via `screencapture -x -o -l <CGWindowID>` when live window IDs are present.
3. **iOS Simulator & Xcode MCP Bridge**:
   - Captures booted Simulator screenshots via `xcrun simctl io <udid|booted> screenshot <out.png>` and checks Xcode MCP availability via `xcrun mcpbridge --help` / `MCP_XCODE_PID`.

---

## 3. Deterministic Rule Catalog (`QA-001` – `QA-005`)

### `QA-001` — `CROSS_SURFACE_DATA_DRIFT` (`[FUNC_BUG]`)
- **Token Totals Parity**: Flags mismatch between `statusBar.statusBarTodayTotalTokens` and `overall.todayGrandTotalTokens`, or between `statusBar.statusBarPeriodTotalTokens` and `overall.periodGrandTotalTokens`.
- **Output-Token Drop Guard**: Recomputes per-CLI token sums (`inputTokens + outputTokens + cachedTokens`) when components are present and flags StatusBar summaries or CLI tiles that silently drop `outputTokens`.
- **Cross-Surface Metric & Badge Drift**: Flags CPU/CLI count divergence between `statusBar` and `overall`, and flags `overall.sidebarBadges["goalWorkStream"]` when it matches neither `goalWorkbench.filterCounts["activeAndBlocked"]` nor `goalWorkbench.focusAnomalyCount` (nor `activeAndBlocked + needsOptimization` when documented).

### `QA-002` — `STATUSBAR_STATE_OR_TITLE_ANOMALY` (`[FUNC_BUG]`)
- **Empty / Garbled Button Title**: Flags `stateKind == "populated"` (or live non-zero tokens/CPU) when `statusBar.buttonTitle` is empty, whitespace-only, or contains replacement characters (`\ufffd`).
- **False Unavailable Tooltip / Summary**: Flags `toolTip` or `summaryMenuTitles` containing `"Status unavailable"` or `"unavailable"` for a CLI while `overall.cliEntries` reports available live data (`isAvailable == true` or `totalTokens > 0`).
- **Popover Bounds Anomaly**: When `isPanelOpen` is true and `panelFrame` is present, flags width or height `<= 10pt` or coordinates extending outside `screenVisibleFrame`.

### `QA-003` — `GOAL_STREAM_INVARIANT_MISMATCH` (`[FUNC_BUG]`)
- **Pulse & Partition Conservation**: Flags `pulseGoalsCount != totalGoalsInArray`, `filterCounts["all"] != totalGoalsInArray`, or `focusAnomalyCount + steadyDeliveredCount > totalGoalsInArray` (and exact partition mismatch when `focusAnomalyCount + steadyDeliveredCount != totalGoalsInArray` on partitioned goal arrays).
- **Stale Terminal Goals in Focus Bucket**: Flags any item in `focusAnomalyGoals` whose `status`/`state` is terminal (`done`, `completed`, `delivered`, `merged`, `closed`, `archived`).
- **Filter Selection Desync**: Flags when `selectedFilter` has count `0` while matching goals exist or when switching filters leaves `selectedFilter` / rendered list invariant stale.

### `QA-004` — `DEAD_INTERACTION_OR_FORMAT_LEAK` (`[FUNC_BUG]`)
- **Format & NaN Leak**: Scans all string leaves across `overall`, `goalWorkbench`, `statusBar`, and `axSnapshot` for standalone `NaN`, `inf` / `-inf` / `Infinity`, `null`, `undefined`, uninterpolated format specifiers (`%lld`, `%ld`, `%d`, `%@`, `%f`, `%.1f`), or leaked raw localization keys (`menubar.*`, `dashboard.*`).
- **No-Op Interaction**: Flags `interactionLog` entries with `changed == false` (unless explicitly marked idempotent) where `before == after` after clicking/toggling a control.

### `QA-005` — `UI_DESIGNER_BRIDGE_DEFECT` (`[UI_DEFECT]`)
- Invokes `skills/my-designer/scripts/verify_design_cases.py check-whitespace-ratio --persona compact <pngs>` (plus `audit-geometry` when `--geometry-json` is supplied, and `vision-audit --mock-response` when supplied) and surfaces every failure as a structured `[UI_DEFECT]` finding in the unified report.
