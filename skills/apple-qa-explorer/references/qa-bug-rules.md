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
- Flat `qa-runtime-state/v1` payloads are valid inputs. `selectedTab`/`activeDetailDestination` map to navigation/detail evidence and simulator keys infer `platform: ios` only for this schema family; source payloads remain unchanged.

## QA-001..QA-005

| Rule | Deterministic invariant |
|---|---|
| QA-001 | StatusBar and Overall token totals agree; CLI totals include `inputTokens + outputTokens + cachedTokens`; CPU/CLI counts and Goal badges do not drift. |
| QA-002 | A populated StatusBar has a usable title and tooltip/menu; live CLIs are not labelled unavailable; an open panel is larger than 10pt and inside the visible screen. |
| QA-003 | Pulse, all-filter, partition, filter-visible, and Goal terminal-state invariants conserve the Goal array. |
| QA-004 | No rendered string contains `NaN`, `inf`, `null`, `undefined`, raw printf placeholders, raw localization keys, or a zero-delta non-idempotent interaction. |
| QA-005 | `--with-designer` forwards PNGs/geometry to `my-designer`, auto-discovers `geometry.json`/PNG sidecars, runs visual-occlusion checks, and maps whitespace, dock/header clipping, geometry, and vision failures to `[UI_DEFECT]`. |

## QA-006 performance thresholds

`hitchCount > 0`, `hitchRateMsPerSec > 5.0`, `droppedFramePct > 5.0`, or `p95FrameTimeMs > 16.67` at 60Hz (`> 8.33` at 120Hz) is a finding. Resolve `targetFps` independently for each source/trace sample, falling back to `perfMetrics.targetFps` then 60. Any action `latencyMs`/`durationMs > 250ms` or `mainThreadBlockedMs > 100ms` is a finding. `viewBodyEvaluationsPerAction > 40` and `redundantStateMutations > 0` identify redraw storms.

The repo/skill boundary is strict: apps emit only `OSSignposter` (`com.leepepe.<App>.qa.signpost`), state snapshots, and command notifications; `apple-qa-explorer` performs `xcrun xctrace record/export`, resolves XML `id`/`ref` values, and merges replay metrics. Run `--flow-steps ... --with-instruments --with-designer` for the chain **action ➜ QA-005 screenshot ➜ state invariant ➜ QA-006 trace**. Use `--xctrace-input` for deterministic XML/JSON or `.trace` replay; it never spawns recording.

Live `--measure-perf` records `ok`, action, and `dispatchLatencyMs`. A runtime file creation, mtime change, or snapshot timestamp update within a bounded 300ms post-dispatch poll yields `latencySource: state_ack` and end-to-end `latencyMs`; this acknowledges state, not actual paint or causality. Successful unacknowledged dispatches expose `latencySource: notification_roundtrip` with transport-only `latencyMs`, excluded from QA-006 UI-latency checks. Failures expose no latency sample and never enter `perfMetrics.actionLatencies`/`interactionLog`. Only compared runtime snapshots produce `changed`; unknown changes set `allowNoOp: true`. Reports include `measured_perf`, `measured_action_latencies`, and `audited_state` for exact offline `--spec-json` replay. `inspect-app` needs `--trigger-actions` to sample; offline/dry-run inputs sample nothing.

## QA-007 behavior thresholds

A loading/skeleton state older than 5 seconds or still visible after local/global data arrives is invalid on each surface; findings retain that surface. Evaluate empty/content/error/blank-viewport tuples within a single surface, never combine unrelated counts and flags. Selected section/tab/route and detail section/selection ID must agree; explicit empty navigation or cleared selection invalidates stale detail, and the top route must match detail unless an explicit matching selection overrides it.

## QA-008 interaction thresholds

`open_statusbar`/`close_statusbar` and `expand_goal`/`collapse_goal` pair by target (`goal_id`, `target`, params, or inline `:id`) and restore that target's pre-open state, leaving unrelated expanded rows intact. Goal filter `A -> B -> A` restores counts; command names normalize to lowercase while IDs/filter values retain case. In-place disclosure/selection must not reset an anchor to zero with `abs(before-after) > 120pt`; independently changed route, section, tab, or filter exempts an intentional reset. A scrollable container (`contentHeight > viewportHeight`) must produce non-zero `scrollDelta`. Interactive AX controls require 24pt targets on macOS and 44pt on iOS; expected focus must have a focused element.

## Safety and evidence

Use background DistributedNotificationCenter and AX actions; do not move the hardware cursor. Keep the state source and screenshot paths in the JSON report. Run the active corpus through `skill_contract.py eval --skill apple-qa-explorer --strict --no-cache`.
