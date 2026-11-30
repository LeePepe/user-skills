# Apple QA Explorer runtime contract

`qa-runtime-state.json` is a replayable snapshot. `inspect-app --spec-json` accepts the same object inline. All findings include rule, kind, surface, detail, remediation, and evidence.

## Runtime sections

- `overall`: selected section, token totals, `cliEntries`, sidebar badges, and optional CPU.
- `goalWorkbench`: goal totals, partition/filter counts, selected filter, and focus goals.
- `statusBar`: title/tooltip, state, token totals, CLI summaries, panel/screen frames.
- `perfMetrics`/`scrollTrace`: frame and hitch metrics, action latency records, redraw counters.
- `navigationState`/`loadingState`/`selectionState`: state-machine values and detail pane context.
- `interactionLog`: action records with before/after state, latency, scroll offsets, and deltas.
- `axSnapshot`/`focusState`: interactive AX frames and focus reachability.

## QA-001..QA-005

| Rule | Deterministic invariant |
|---|---|
| QA-001 | StatusBar and Overall token totals agree; CLI totals include `inputTokens + outputTokens + cachedTokens`; CPU/CLI counts and Goal badges do not drift. |
| QA-002 | A populated StatusBar has a usable title and tooltip/menu; live CLIs are not labelled unavailable; an open panel is larger than 10pt and inside the visible screen. |
| QA-003 | Pulse, all-filter, partition, filter-visible, and Goal terminal-state invariants conserve the Goal array. |
| QA-004 | No rendered string contains `NaN`, `inf`, `null`, `undefined`, raw printf placeholders, raw localization keys, or a zero-delta non-idempotent interaction. |
| QA-005 | `--with-designer` forwards PNGs/geometry to `my-designer` and maps whitespace, geometry, and vision failures to `[UI_DEFECT]`. |

## QA-006 performance thresholds

`hitchCount > 0`, `hitchRateMsPerSec > 5.0`, `droppedFramePct > 5.0`, or `p95FrameTimeMs > 16.67` at 60Hz (`> 8.33` at 120Hz) is a finding. Any action `latencyMs`/`durationMs > 250ms` or `mainThreadBlockedMs > 100ms` is a finding. `viewBodyEvaluationsPerAction > 40` and `redundantStateMutations > 0` identify redraw storms.

## QA-007 behavior thresholds

A loading/skeleton state older than 5 seconds or still visible after data arrives is invalid. Empty content with visible rows, a healthy status with a blank error banner, and a blank viewport with no loading/empty/error explanation are invalid. Selected section/tab/route and detail section/selection ID must agree.

## QA-008 interaction thresholds

`open_statusbar`/`close_statusbar`, `expand_goal`/`collapse_goal`, and Goal filter `A -> B -> A` must restore state/counts. In-place disclosure/selection must not reset a scrolled anchor by more than 120pt to zero. A scrollable container (`contentHeight > viewportHeight`) must produce non-zero `scrollDelta`. Interactive AX controls require 24pt targets on macOS and 44pt on iOS; expected focus must have a focused element.

## Safety and evidence

Use background DistributedNotificationCenter and AX actions; do not move the hardware cursor. Keep the state source and screenshot paths in the JSON report. Run the active corpus through `skill_contract.py eval --skill apple-qa-explorer --strict --no-cache`.
