# Navigation Evidence Contract

The two-stage route uses `magpie/group/designer` then `magpie/group/coding`. Every design handoff declares platform, container, entry/exit, selection ownership, and recovery. Desktop favors `NavigationSplitView` and Inspector; mobile favors `NavigationStack` with platform-native actions; Web uses a semantic viewport and Playwright evidence.

| Evidence | Required |
|---|---|
| native preview | `PreviewHostKit`, Xcode `#Preview`, 120Hz, single-viewport per `#Preview("...")` tab (`DC-018`) |
| screenshots | ImageRenderer states or Playwright viewport captures |
| state | loading, empty, error, retry, success and cancellation |
| geometry | no clipping, overlap, or truncated numbers |
| handoff | `design.md`, `spec_sha`, and file:line obsolete tests |

## Single-Viewport Preview Choreography Rule (`DC-018`)

- Never pack a wide multi-column horizontal-scroll board (`FourUpPreviewHostView` or `ScrollView(.horizontal)` wrapping side-by-side device/variant columns) into a single Xcode `#Preview` viewport that requires horizontal panning.
- Decompose multi-variant exploration into **individual single-viewport `#Preview("...")` entries** (one variant per preview tab, or a vertical single-column stack with a top segmented variant switcher for atomic `Variant A/B` comparison).
- Validate deterministically via `verify_design_cases.py audit-code --platform <platform> <path...>` (`DC-018`: `xcode-preview-single-viewport-no-horizontal-host`).

## Hit-Target & Visual UI Separation (`DC-017`)

Geometry evidence must show accessible targets without visual inflation: use `>=44×44pt` on mobile and `>=28×28pt` on desktop, while keeping compact pills/cards at their intended visual size. Put the expansion inside the `Button` label (`content.padding(...).contentShape(Rectangle())`) and reduce outer spacing correspondingly. Do not append a blind outer `frame(44×44)+Rectangle` hit shape to a compact Button or pill; it triggers `UI_BLIND_OUTER_FRAME_HIT_TARGET` and can distort card spacing.

## Preview and viewport edge gates

- `UI_HARDCODED_PREVIEW_DEVICE_FRAME`: mobile `#Preview` blocks must not clamp to device-specific `.frame(width: ..., height: ...)` values. Use natural sizing or `.frame(maxWidth: .infinity, maxHeight: .infinity)` so newer 402pt/440pt devices fill edge-to-edge.
- `VISUAL_HORIZONTAL_VIEWPORT_GUTTER`: screenshot evidence fails when matching, near-white vertical strips remain on both active-screen edges and step into a darker/tinted canvas. Check raw viewport and bezel-wrapped captures; this is distinct from normal light-mode content variation.

A reviewer must be able to reproduce the route without inventing architecture.
