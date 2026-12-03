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
- `runtimeLogs`/`consoleLogs`/`consoleErrors`: simulator/app console lines cross-checked against screenshots (`log_screenshot_veto`).
- `platformScores`/`reportedOverallScore`/`minPlatformScore`: per-platform QA scores aggregated via `worst_of_platforms` (`min(platform_scores)`).
- `agenticSteps`/`iosAgenticSteps`: multi-step Compressed Accessibility Tree records (`compressedTree`, `actions`, `verifyLines`, `assertions`, `completed`).
- `discoverabilityAudit`/`firstTimeObservation`/`controls`: cold-start zero-hint observation records, interactive control affordance metadata, first-action hesitation latencies, and coach-mark/walkthrough flags.
- Flat `qa-runtime-state/v1` payloads are valid inputs. `selectedTab`/`activeDetailDestination` map to navigation/detail evidence and simulator keys infer `platform: ios` only for this schema family; source payloads remain unchanged.

## QA-001..QA-005

| Rule | Deterministic invariant |
|---|---|
| QA-001 | StatusBar and Overall token totals agree; CLI totals include `inputTokens + outputTokens + cachedTokens`; CPU/CLI counts and Goal badges do not drift. |
| QA-002 | A populated StatusBar has a usable title and tooltip/menu; live CLIs are not labelled unavailable; an open panel is larger than 10pt and inside the visible screen. |
| QA-003 | Pulse, all-filter, partition, filter-visible, and Goal terminal-state invariants conserve the Goal array. |
| QA-004 | No rendered string contains `NaN`, `inf`, `null`, `undefined`, raw printf placeholders, raw localization keys, or a zero-delta non-idempotent interaction. |
| QA-005 | `--with-designer` forwards PNGs/geometry to `my-designer`, auto-discovers `geometry.json`/PNG sidecars, runs visual-occlusion checks, and maps whitespace, dock/header clipping, geometry, and vision failures to `[UI_DEFECT]`. Even when screenshots look visually clean, `state_auditor.py` automatically vetoes/fails `QA-005` (`log_screenshot_veto`) if `runtimeLogs`/`consoleLogs`/`consoleErrors` match layout constraint violations (`UIViewAlertForUnsatisfiableConstraints` / `Unable to simultaneously satisfy constraints` / `Layout Constraint Violation`), uncaught exceptions/`fatalError`, or missing-asset warnings (`CUICatalog: Invalid asset name` / `No image named` / `No symbol named` / `missing asset`). Multi-platform evaluations (`platformScores`) enforce `worst_of_platforms` (`overall_score = min(platform_scores)`), flagging any `reportedOverallScore > min(platform_scores)` that averages iPhone + iPad + Mac scores to hide a broken target. |

## QA-006 performance thresholds

`hitchCount > 0`, `hitchRateMsPerSec > 5.0`, `droppedFramePct > 5.0`, or `p95FrameTimeMs > 16.67` at 60Hz (`> 8.33` at 120Hz) is a finding. Resolve `targetFps` independently for each source/trace sample, falling back to `perfMetrics.targetFps` then 60. Any action `latencyMs`/`durationMs > 250ms` or `mainThreadBlockedMs > 100ms` is a finding. `viewBodyEvaluationsPerAction > 40` and `redundantStateMutations > 0` identify redraw storms.

The repo/skill boundary is strict: apps emit only `OSSignposter` (`com.leepepe.<App>.qa.signpost`), state snapshots, and command notifications; `apple-qa-explorer` performs `xcrun xctrace record/export`, resolves XML `id`/`ref` values, and merges replay metrics. Run `--flow-steps ... --with-instruments --with-designer` for the chain **action ➜ QA-005 screenshot ➜ state invariant ➜ QA-006 trace**. Use `--xctrace-input` for deterministic XML/JSON or `.trace` replay; it never spawns recording.

Live `--measure-perf` records `ok`, action, and `dispatchLatencyMs`. A runtime file creation, mtime change, or snapshot timestamp update within a bounded 300ms post-dispatch poll yields `latencySource: state_ack` and end-to-end `latencyMs`; this acknowledges state, not actual paint or causality. Successful unacknowledged dispatches expose `latencySource: notification_roundtrip` with transport-only `latencyMs`, excluded from QA-006 UI-latency checks. Failures expose no latency sample and never enter `perfMetrics.actionLatencies`/`interactionLog`. Only compared runtime snapshots produce `changed`; unknown changes set `allowNoOp: true`. Reports include `measured_perf`, `measured_action_latencies`, and `audited_state` for exact offline `--spec-json` replay. `inspect-app` needs `--trigger-actions` to sample; offline/dry-run inputs sample nothing.

## QA-007 behavior thresholds

A loading/skeleton state older than 5 seconds or still visible after local/global data arrives is invalid on each surface; findings retain that surface. Evaluate empty/content/error/blank-viewport tuples within a single surface, never combine unrelated counts and flags. Selected section/tab/route and detail section/selection ID must agree; explicit empty navigation or cleared selection invalidates stale detail, and the top route must match detail unless an explicit matching selection overrides it.

## QA-008 interaction thresholds & 8-Action Agentic Protocol

`open_statusbar`/`close_statusbar` and `expand_goal`/`collapse_goal` pair by target (`goal_id`, `target`, params, or inline `:id`) and restore that target's pre-open state, leaving unrelated expanded rows intact. Goal filter `A -> B -> A` restores counts; command names normalize to lowercase while IDs/filter values retain case. In-place disclosure/selection must not reset an anchor to zero with `abs(before-after) > 120pt`; independently changed route, section, tab, or filter exempts an intentional reset. A scrollable container (`contentHeight > viewportHeight`) must produce non-zero `scrollDelta`. Interactive AX controls require 24pt targets on macOS and 44pt on iOS; expected focus must have a focused element.

### Compressed Accessibility Tree 8-action agentic protocol (`TK08`)
When driving persistent-state simulator/app flows or auditing `agenticSteps`, only eight deterministic primitives are valid:
1. `capture_screen` — dumps the Compressed Accessibility Tree in `@eN [role] 'label'` node format (for example `@e6 [text] 'Notes'`).
2. `tap_element` — activates an interactive accessibility node by `@eN` or identifier.
3. `fill_field` — enters text into a focused/targeted input element.
4. `swipe` — performs directional scroll/gesture navigation while preserving device state across steps.
5. `assert_visible` — structural Hard Assertion (`severity="hard"`) verifying target element presence in the active accessibility tree.
6. `assert_not_visible` — structural Hard Assertion (`severity="hard"`) verifying target element absence/dismissal.
7. `record_soft_assertion` — content Soft Assertion (`severity="soft"`) requiring non-empty accessibility-tree `evidence` citation and `why_soft` justification.
8. `complete_step` — explicitly closes the step before timeout; omitting `complete_step` (`completed=false`) zeroes the step score.

**Assertion discipline**: Every `Verify:` line in a step plan maps 1:1 to a single assertion (`1 Verify = 1 Assertion`, `len(assertions) == len(verifyLines)`). Any assertion not marked `(non-fatal)` is fatal by default (`fatal_failed => overall_score = 0`).

## QA-009 "No Walkthrough, No Hints" First-Time Discoverability Protocol

Audit every primary and secondary flow from a **silent cold-start observation** perspective with zero prior assumptions and zero onboarding walkthrough crutches (Saber Lesson 9.03 & Prompt #11). Never excuse weak perceived affordance with coach marks, tooltip tours, or `"Tap here to..."` hint overlays.

1. **Understated Controls Disguised as Static Labels (`understated_control_as_static_label`)**:
   - Any interactive action, toggle, picker, or switcher (`interactive: true`, `action`/`onTap`/`isSwitch`, interactive role, or tap-bound `StaticText`/`AXStaticText`) must carry a clear non-text visual signifier (`pill`, `icon_button`, `segmented_control`, `chevron_row`, `elevated_surface`, `recessed_track`, etc.).
   - Flag controls styled like plain static text or captions (for example *Daypond*'s hidden sound switcher with `looksLikeStaticLabel`/`looksLikeStaticText: true`, `hasVisualSignifier: false`, `affordanceSignifier`/`affordanceStyle` in `"none"`/`"plain_text"`/`"static_caption"`, tap-bound `AXStaticText` with zero chrome/icon/chevron distinction from adjacent captions, or `requiresWalkthroughHint: true`).
2. **3-Second First-Time Hesitation & Walkthrough Crutch (`three_second_discoverability_breach`)**:
   - Every primary and secondary flow entry must expose a self-evident visual signifier within **3 seconds (`3000ms`)**.
   - Flag any flow/entry where `firstActionHesitationMs`/`hesitationMs`/`timeToFirstSignifierMs`/`firstSignifierLatencyMs > 3000`, `hasClearSignifierWithin3s: false`, primary/secondary flow controls lack non-text signifiers (`button surface`, `chevron/icon badge`, `recessed track`, `segmented pill`, or `contrast elevation`), or core discovery relies on mandatory walkthrough/coach-mark overlays (`requiresWalkthroughHint: true` / `walkthroughOverlayRequired: true` / `"Tap here to..."` hint overlays).
   - Clean controls with clear signifiers (`hesitationMs <= 3000`, `requiresWalkthroughHint: false`) and genuinely non-interactive static labels (`interactive: false` with no action binding) produce 0 findings.

## Safety and evidence

Use background DistributedNotificationCenter and AX actions; do not move the hardware cursor. Keep the state source and screenshot paths in the JSON report. Run the active corpus through `skill_contract.py eval --skill apple-qa-explorer --strict --no-cache`.
