# Modernization Dimensions

Modernization is subtractive as well as additive. The deliverable is product code, never a **No Code Demo**.

| Dimension | Question |
|---|---|
| hierarchy | Is the first task visible without explanation? |
| navigation | Is the return path native and stable? |
| state | Are `Loading != Empty != Error != Stale-While-Revalidate` separated so refresh keeps cached data visible without full-screen spinner wipe? |
| density | Does 3-tier Gestalt spacing (`8pt < 12~16pt < 24~32pt`) and `393pt` anti-nested-card grouping protect P0 and numeric content? |
| platform | Does desktop (`NavigationSplitView`/TopBar) differ from mobile (`NavigationStack` large/inline title + sheet grabber/detents, dynamic safe-area insets, `0ms` instant list render, row highlight vs `scale(0.96)` squish)? |
| accessibility | Do contrast, Dynamic Type, `Touch / Keyboard / Pointer` parity (`DC-022`), and Reduce Motion (3-column spec + non-motion cues) pass? |

## 4-State Async Continuity (`Loading != Empty != Error != Stale-While-Revalidate`) & Web-to-Native Modernization

1. **Strict 4-State UX Contract (`SPEC_GAP_STATE_COVERAGE` / `SPEC_GAP_SWR_SPINNER_WIPE`)**:
   - **Initial `Loading`**: skeleton or calm inline progress only when zero cached items exist.
   - **True `Empty`**: `ContentUnavailableView` / clear empty state with primary creation or filter-reset action—never flashed transiently before data arrives.
   - **Actionable `Error`**: inline recovery banner or retry action preserving user input and prior context.
   - **`Stale-While-Revalidate` (Background / Pull-to-Refresh)**: keep existing cached content visible and interactive during refresh with a non-blocking subtle indicator; **strictly forbid wiping populated lists to flash a centered full-screen spinner or empty view** (`Spinner Blink` anti-pattern).
2. **Web-to-Native False-Friends Subtractive Modernization**: During UI redesigns, strip Web DOM carryovers—replace custom top `HStack` headers with native `NavigationStack` large/inline titles, replace `X`-button-only modals with native sheet grabbers + `.presentationDetents`, unbox nested `393pt` cards-in-cards into Inset Grouped Lists or luminance + hairline dividers, replace uniform `16pt`-everything padding with `8pt` intra-item `< 12~16pt` intra-group `< 24~32pt` inter-section Gestalt rhythm, replace full-row `scale(0.96)` squish and `delay(i * 0.1s)` stagger waterfalls with native row highlight and instant list render, and replace hardcoded `50pt`/`34pt` magic offsets with dynamic safe-area insets (full matrix in `references/breathing-and-clarity.md`).

## Replace Meta-Labels with Visual Semiotics (Show, Don't Tell)

Subtractive modernization removes instructional prose and meta-labels by encoding state, baselines, thresholds, and hierarchy visually (see `references/breathing-and-clarity.md`):

| Legacy Meta-Text / Clutter (`DC-014` / Subtractive Target) | Canonical Visual Semiotic Replacement | Methodology Anchor |
|---|---|---|
| `"只读"` / `"100%自动同步"` | Flat muted surface + domain source glyph (`❤️` / `⌚️`), zero interactive track/stepper | **Don Norman** perceived affordances & **Jacques Bertin** shape/luminance variables |
| `"默认值 39 km/h"` / `"恢复默认"` | Recessed track with Elevated Thumb + baseline tick dot (`•`) + offset-only `↺` reset glyph | **Don Norman** signifiers |
| `"一票否决"` / `"超过安全阈值"` | 3-layer Bullet Graph (~16–20pt): Qualitative Range Bands + Primary Measure (`•`) + Comparative Marker Ticks (`\|`) | **Stephen Few** bullet graph & **Jacques Bertin** position/hue variables |
| Hollow numeric tile (small number + >50% blank cell) | Dominant `.monospacedDigit()` reading (~50% cell height) + edge-hugged Sparkline / zone strip | **Edward Tufte** data-ink ratio & word-sized sparklines |
| `"点击卡片查看详情"` + crowded multi-row inline alerts | Single summary badge cluster + subtle `↗` signifier expanding on tap into spatial detail sheet | **Ben Shneiderman** overview-first ➔ details-on-demand |

Write concrete Negative DOM/View Assertions and an Obsolete Test Manifest in `design.md`.

For pre-implementation `audit-spec --strict-spec-gaps`, scope the test decision to a `Deprecated Test Clauses` / `Obsolete Test Manifest` inline clause (one physical line) or heading body (ending before the next Markdown heading, at any level). Cite a concrete test artifact (`LegacyTests.swift:42`, `legacy_spec.ts`), identifier (`test_removeLegacy`, `testLegacyNavigation`, or a backticked assertion), or an explicit scoped N/A/none/greenfield decision. An empty section, unrelated `Analytics: N/A`, or vague `tests TBD` is not evidence. These gap checks are advisory without `--strict-spec-gaps`; existing subtractive hard rules still require concrete obsolete-test references.
