# Navigation Evidence Contract

The two-stage route uses `magpie/group/designer` then `magpie/group/coding`. Every design handoff declares platform, container, entry/exit, selection ownership, and recovery. Desktop favors `NavigationSplitView` and Inspector; mobile favors `NavigationStack` with platform-native actions; Web uses a semantic viewport and Playwright evidence.

| Evidence | Required |
|---|---|
| native preview | `PreviewHostKit`, Xcode `#Preview`, 120Hz, single-viewport per `#Preview("...")` tab (`DC-018`) |
| screenshots | ImageRenderer states or Playwright viewport captures (Round 1 includes `Default + Reduce Motion` across `Touch / Keyboard / Pointer`) |
| state | `Loading != Empty != Error != Stale-While-Revalidate` (cached data stays visible on refresh), retry, success, and mid-flight cancellation (`4-state + 10x rapid tap`) |
| geometry | no clipping, overlap, truncated numbers, or hardcoded `50pt`/`34pt` safe-area collisions; sheet grabber + `.presentationDetents` on mobile modals |
| vision grader | 4 Zero-Score Veto Signatures (`blank_screen`, `target_screen_not_opened`, `system_permission_alert_occlusion`, `safe_area_text_clipping`) + `Worst-of-Platforms` (`overall_score = min(platform_scores)`) |
| handoff | `design.md`, `spec_sha`, 3-column motion spec (`目的 / 可取消性 / Reduce Motion 替代表现`), and file:line obsolete tests |

## Single-Viewport Preview Choreography Rule (`DC-018`)

- Never pack a wide multi-column horizontal-scroll board (`FourUpPreviewHostView` or `ScrollView(.horizontal)` wrapping side-by-side device/variant columns) into a single Xcode `#Preview` viewport that requires horizontal panning.
- Decompose multi-variant exploration into **individual single-viewport `#Preview("...")` entries** (one variant per preview tab, or a vertical single-column stack with a top segmented variant switcher for atomic `Variant A/B` comparison).
- Validate deterministically via `verify_design_cases.py audit-code --platform <platform> <path...>` (`DC-018`: `xcode-preview-single-viewport-no-horizontal-host`).

## Hit-Target & Visual UI Separation (`DC-017`)

Geometry evidence must show accessible targets without visual inflation: use `>=44×44pt` on mobile and `>=28×28pt` on desktop, while keeping compact pills/cards at their intended visual size. Put the expansion inside the `Button` label (`content.padding(...).contentShape(Rectangle())`) and reduce outer spacing correspondingly. Do not append a blind outer `frame(44×44)+Rectangle` hit shape to a compact Button or pill; it triggers `UI_BLIND_OUTER_FRAME_HIT_TARGET` and can distort card spacing.

## Scrollable Canvas & Anti-Cramming Preservation Rule

**`SABER_HARD_NO_HERO_OR_CHART_COMPRESSION`**: on scrollable mobile dashboards (`ScrollView`), a clean **L2 Card Peek** above the bottom dock or a full-height scrollable snapshot is valid evidence, not clipping. Workers and Reviewers must preserve declared Hero dimensions, data-ink charts / Stephen Few bullet progress bars, and single-column card topology. They are strictly forbidden from shrinking a `210pt` Hero ring to `152pt`, deleting charts/bullet bars, or cramming 5 full-width cards into a `148pt` 2-column micro-Bento merely to squeeze the page into a fixed `844pt` (`390x844`) non-scrolling snapshot for `--check-edge-clipping` / `vision-audit`.

Respect safe areas and dock clearance for visible text/controls; capture full scroll content or additional scroll positions when needed. This is not a waiver for real text clipping or overlap. Changes to declared geometry require upstream spec revision, never a Reviewer-directed screenshot workaround.

## Preview, viewport edge, and Visual Grader Zero-Score Veto gates

- `UI_HARDCODED_PREVIEW_DEVICE_FRAME`: mobile `#Preview` blocks must not clamp to device-specific `.frame(width: ..., height: ...)` values. Use natural sizing or `.frame(maxWidth: .infinity, maxHeight: .infinity)` so newer 402pt/440pt devices fill edge-to-edge.
- `VISUAL_HORIZONTAL_VIEWPORT_GUTTER`: screenshot evidence fails when matching, near-white vertical strips remain on both active-screen edges and step into a darker/tinted canvas. Check raw viewport and bezel-wrapped captures; this is distinct from normal light-mode content variation.
- **4 Zero-Score Veto Signatures (`vision-audit`)**: any screenshot exhibiting **`blank_screen`**, **`target_screen_not_opened`**, **`system_permission_alert_occlusion`** (OS permission dialog covering app UI), or **`safe_area_text_clipping`** (top Dynamic Island/status bar or bottom Home Indicator slicing text/controls) receives an immediate **`score = 0` / `pass = false` (`P0` veto)** regardless of aesthetic polish.
- **Cross-Platform `Worst-of-Platforms` Aggregation**: when grading multi-platform captures (`--platforms mobile,desktop`), `overall_score = min(platform_scores)`—never use an arithmetic mean that lets desktop polish mask a broken mobile layout.

When verifying rendered UI screenshots during Phase 1 Visual Traceback -> inspect rendered pixel, layout, and semantic content directly, checking hierarchy, alignment, clipping, and visual completeness beyond file existence.

A reviewer must be able to reproduce the route without inventing architecture.
