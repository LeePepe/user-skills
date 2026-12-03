# Interaction Layering

Keep three layers explicit: Content (solid task material), Functional (bars and controls), and Feedback (state, motion, haptics). Liquid Glass belongs only to functional chrome (`DC-011`); content remains readable and state remains recoverable.

| Rule | Evidence |
|---|---|
| ownership | one control owns one transition; never nest `Button` inside a `Button` label or lock expandable rows to collapsed `minHeight` (`DC-012`) |
| expand stability | keep persistent status/priority pills identical across collapsed/expanded states, place expand-only rows below persistent headers, and wrap reveals in `.clipped()` (`DC-016`) |
| orthogonal layers | enforce `L1 Hero Verdict ➔ L2 Metric Tiles ➔ L3 Expanded Detail` with zero cross-layer metric echoing (`UI_CROSS_LAYER_METRIC_ECHO`) and `55%–60%` L1 Hero + L2 Card Peek (`UI_SCROLL_PROMPT_CLUTTER`) |
| section gate | PreviewHost/Section views require real `@State`/`@Binding`/`@Bindable`, `DisclosureGroup`, `ClippedRevealLayout`, or `SW*` (`check-section-interactivity`) |
| state & motion | removal-first purpose verb + 3-column spec (`目的 / 可取消性 / Reduce Motion 替代表现`), `>20/day -> 0ms`, `0.95–0.97` floor, `Touch / Keyboard / Pointer` parity (`DC-022`) |
| touch & preview | >=44pt mobile, >=28pt + keyboard parity on desktop; `PreviewHostKit`, `#Preview`, 120Hz for native Apple |

## Apple HIG Motion & Emil Choreography UX Contract (`DC-022` · `SPEC_GAP_MOTION_*`)

> **Source Lineage & Boundary**: Distills [Apple Human Interface Guidelines — Motion](https://developer.apple.com/design/human-interface-guidelines/motion/) (`motion.md`) and Emil Kowalski choreography (`https://github.com/emilkowalski/skills`). HIG Motion is UX guidance and **does not substitute domain-specific medical/vestibular or clinical accessibility compliance testing**; exact durations remain calibrated to platform components and daily trigger frequency.

1. **Removal-First Gate & Mandatory 3-Column Motion Spec (`SPEC_GAP_MOTION_CONTRACT_COLUMNS`)**: Ask *"can this motion be deleted?"* before tuning curves. Every animation convey an explicit **purpose verb** (`orientation` spatial origin/ownership, `causality` state transition, or `direct-manipulation feedback`); ban decorative motion. Every motion entry in `design.md`/`spec.md` MUST declare a **3-column table**: **`目的` (Purpose Verb) | `可取消性` (Mid-Flight Cancellability & Live-Velocity Catch) | `Reduce Motion 替代表现` (Non-Displacement Fallback)**. Never encode critical state or hierarchy solely via spatial translation—when Reduce Motion is active, communicate state via `120–160ms` crossfade/dissolve plus color, icon, opacity, or copy cues instead of large slide/zoom.
2. **Vestibular (`~0.2 Hz`) & Peripheral Motion Ban + Loop 4-Tuple**: Forbid unnecessary continuous motion in peripheral vision (viewport edges) and ban sustained oscillation near **`~0.2 Hz`** (`4–6s` full cycle, vestibular nausea band; if oscillation is unavoidable, drastically cut amplitude and soften opacity). Every looping animation (spinner, breathing badge, live pulse) MUST record the **4-tuple `[频率, 幅度, 持续时间, 关闭方式]`** (`[frequency, amplitude, duration, stop/dismiss control]`).
3. **Emil Quantitative Choreography Budget (`SPEC_GAP_HIGH_FREQ_OR_BALLOON_MOTION` / `UI_MOTION_CHOREOGRAPHY_SLOP`)**:

| Dimension | Quantitative UX Contract | Forbidden Slop Anti-Pattern |
|---|---|---|
| **Frequency Gate** | `>20/day` actions (tabs, sidebar, context menu, live search filter, keyboard shortcuts, command palette) = **`0ms` instant**; first-open / low-frequency drawers & modals = **`180–220ms`** (hard cap **`<300ms`**). | Wrapping tab/sidebar/shortcut switches in `250ms` fades or delaying utility screens (`delay(i * 0.1s)`). |
| **Micro-Scale Floor** | Entry scale floor **`0.95–0.97`** (canonical **`0.96 -> 1.0`** paired with `opacity 0 -> 1`). | `scale(0)`, `scale(0.5)`, or `scale(<0.90)` balloon pop-ins on routine popovers, menus, toasts, or cards; full-row `scale(0.96)` squish. |
| **Interruptibility & Curves** | Mid-flight reversal/re-tap catches live position & velocity without input lockouts (bounce ceiling **`0.0–0.12`** outside drag snap-back); Web uses physical spring or **`cubic-bezier(0.22, 1, 0.36, 1)`**. | Fixed-duration non-interruptible CSS `keyframes` on interactive gestures, jelly overshoot (`bounce > 0.12`), or blocking taps until completion. |
| **Asymmetric Exit** | **`Exit = 70%–80% Enter`** (e.g., `200ms` enter -> `140–160ms` exit; hard cap **`<300ms`**). | Symmetric slow modal close or `>=300ms` exit transitions holding focus hostage. |
| **Translate + Blur Coupling** | Subtle **`4–8px` (`6pt`)** translate coupled with **`2–4px`** micro-blur/material fade. | Dramatic `>=40px` (`translateY(40px)`) offscreen fly-ins jumping the reading eye-line. |

4. **Input Modality Split (`Touch / Keyboard / Pointer` — `DC-022`) & `4-State + 10x Rapid Tap` Pipeline**: Never let pointer hover affordances pollute touch (`DC-022` / `UI_HOVER_POLLUTES_TOUCH`: mobile forbids hover-only reveal/motion; Web CSS `:hover` transitions/transforms MUST wrap inside `@media (hover: hover) and (pointer: fine)`). Phase 1 sign-off walks **`Touch`, `Keyboard`, and `Pointer`** across **4 states (`[Default / Reduce Motion / Interrupt / Rapid Retrigger]`) + `10x rapid tap` stress** (zero input friction or queued animation pileup), including **Reduce Motion in the Round 1 screenshot matrix**.
5. **Four-Stage Pose Change Through Movement (`SABER_POSE_CHANGE_THROUGH_MOVEMENT`)**: When designing character, mascot, or object locomotion/spatial transitions (`jump`, `hop`, `leap`, `travel across`, `drag-to-target`, `flight/drop across surfaces`), `design.md` `MOTION` MUST specify **4-stage pose change through movement**: **`Prepare -> Face travel direction -> Leave surface -> Landing response`** (e.g., anticipation crouch/tilt -> directional orientation -> airborne stretch/arc -> landing compression/settle), and **strictly forbid sliding a static image mechanically along a path** (`static image sliding along a path`). Pair every multi-stage locomotion sequence with a non-displacement **`prefers-reduced-motion`** fallback (`120–160ms` crossfade + state/tint cue at target position).

## Hit-Target & Visual UI Separation (`DC-017`)

Accessibility hit areas must not change the visual layout or card spacing. Use the platform floor (`>=44×44pt` on mobile; `>=28×28pt` on desktop) by moving outer padding into the `Button` label closure, then apply the shape there:

```swift
Button { activate() } label: {
    content.padding(10).contentShape(Rectangle())
}
```

Reduce the surrounding container spacing to account for the internal label padding. Never inflate a compact Button or pill with a blind outer `.frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())` (or the fixed `width: 44, height: 44` form); this is `UI_BLIND_OUTER_FRAME_HIT_TARGET` and distorts adjacent UI.

## Three-Layer Orthogonal Information Allocation Case (L1 Hero Verdict ➔ L2 Metric Tiles ➔ L3 Expanded Detail)

> **Topology Scope**: The `55%–60%` L1 Hero height + bottom `Card Peek` signifier applies to hero-plus-bento dashboard topologies (`L1 Hero Verdict ➔ L2 Metric Tiles ➔ L3 Expanded Detail`).

| Layer | Orthogonal Information Scope (Positive Contract) | Anti-Pattern (`UI_CROSS_LAYER_METRIC_ECHO` / `UI_SCROLL_PROMPT_CLUTTER`) |
|---|---|---|
| **Layer 1 · Top Hero Stage (`55%–60%` viewport height)** | **Qualitative Verdict & Composite Score Only**: single composite score (`86`), core qualitative conclusion (`极佳适宜 · 适合耐力拉练`), and top-level dimension score weights (`环境 88 · 身体 84`). | Echoing concrete telemetry readings (`19°C`, `东北风 14km/h`, `昨骑 35.2km`, `恢复 88%`) across top status pills, summary prose, and 3-up sub-strips before repeating them in L2 tiles. |
| **Inter-Layer Spatial Boundary (`Card Peek`)** | **Norman Spatial Signifier / Card Peek (Above-the-Fold Bleed)**: size L1 Hero to ~`55%–60%` of the viewport height so the first row of L2 Bento tiles naturally bleeds/peeks into the bottom of the initial viewport with **zero instructional copy**. | Printing instructional scroll/expand banners (`"⌄ 下拉查看分项指标与详情"`, `"向上滑动查看更多"`, `"点击卡片展开详情"`) between Layer 1 and Layer 2 (`SPEC_GAP_INSTRUCTIONAL_SCROLL_PROMPT`). |
| **Layer 2 · Below-the-Fold Bento Tiles** | **Domain Key Metrics**: each compact tile claims 1 orthogonal domain's primary measured values (e.g. Environment tile owns `19°C · 14km/h`; Body tile owns `7.6h · 恢复 88%`), with zero duplication against Layer 1. | Repeating L1 summary text or duplicating the same physical reading (`19°C`, `14km/h`, `35.2km`, `7.6h`) across multiple sibling cards. |
| **Layer 3 · Morph Expanded Detail Card** | **Time-Series & Thresholds**: tapping an L2 tile expands in-place or full-screen to reveal 24h hourly curves, Bullet Graph threshold bands, and historical comparisons. | Stuffing 24h multi-axis curves or prose threshold explanations directly into L1 Hero or collapsed L2 summary tiles. |

## Direct Manipulation First, `Preserve` Contract & In-App Tunable Tokens

1. **Direct Manipulation First ("Put interaction in the object")**: Place tap selection, drag translation, and corner scale/rotate handles directly on the canvas object (`WHAT / STYLE / LAYOUT / TYPE / COLOR / SURFACE / MOTION / INTERACTION / CONSTRAINTS` + `Ref A + Ref B` conflict check). Keep the unselected state quiet and eliminate redundant detached bottom control bars; declare `Default / Active / Disabled` discoverability states.
2. **`Preserve` Boundary List ("Protect what already works")**: Every local refinement must explicitly list untouched geometry, size, padding, position, and behavior so surrounding views never shift or regress.
3. **In-App Fine-Tuning Token Declaration (`Expose -> Tune -> Save -> Lock in`)**: For dynamic/sensory native tasks, declare an `In-App Tunable Tokens` table (spring response/damping, duration `150–200ms` micro / `500–700ms` reveal / `60–80ms` stagger, opacity, corner radius) in `design.md` for live Debug-only tuning with `prefers-reduced-motion` fallback (forbid full-screen mechanical `linear` easing).

The `magpie/group/designer` proposal is frozen before `magpie/group/coding` implementation.
