# Breathing and Clarity

Treat whitespace as a task affordance: reserve a clear focal region, protect labels from controls, and keep one primary action per viewport. Validate compact and expanded states, CJK wrapping, Dynamic Type, and reduced motion.

## Context-Scoped Density Triage (Tier 2 Persona Guard)

| Persona (`--persona`) | Max Bottom Dead Space | Breathing Floor | Scope & Intent Weighting |
|---|---|---|---|
| `compact` (cockpit/dense) | `<= 25%` | `0%` | High-density telemetry/ledger cockpit; tight chrome, dense tables/charts. **Never overwrite global defaults.** |
| `default` (balanced) | `<= 40%` | `0%` | Global baseline task workspace; 1 focal P0, zero dead viewport tail. |
| `breathing` (companion/calm) | `<= 55%` | `>= 12%` (soft advisory) | Calm companion/editorial surface; generous margin protecting P0 clarity without overcrowding. |

| Check | Evidence |
|---|---|
| hierarchy | one focal task and one P0 |
| density | context-scoped `--persona` budget; no accidental dead rail or crowded toolbar |
| copy | concrete verbs; zero instructional micro-copy or scroll/expand prompts (`DC-014` / `UI_INSTRUCTIONAL_CLUTTER` / `UI_SCROLL_PROMPT_CLUTTER`) |
| recovery | empty/error states retain a return path |

## Visual Semiotics & Data-Ink Methodology (Bertin · Tufte · Few · Norman · Shneiderman)

Encode state, mutability, baselines, thresholds, and trends through preattentive visual channels instead of explanatory prose labels:

1. **Jacques Bertin's *Retinal Variables* (1967) & Colin Ware's *Preattentive Processing* (2004)**:
   - The visual cortex decodes **7 retinal variables** in 100–200ms before serial text reading:
     - `Position`: metric placement along a shared scale/tick (highest quantitative precision, Cleveland & McGill).
     - `Value / Luminance`: surface depth and opacity encoding hierarchy and read-only/synced vs elevated interactive state.
     - `Hue`: qualitative category or continuous safety spectrum (emerald comfort ➔ sky degradation ➔ amber warning ➔ crimson limit).
     - `Size / Length`: magnitude and proportional weight.
     - `Shape / Glyph`: domain source or entity identity (e.g., `❤️` physiological source, `🧭` wind vector, `🎙️` voice modality).
     - `Orientation`: vector direction and rate-of-change trend (`↗` climb, wind angle).
     - `Texture / Dash`: certainty and commit state (solid line = committed route, dashed line = streaming/draft proposal).
   - **Design Rule**: Any state, source, trend, or certainty that maps to these 7 retinal variables must be encoded visually rather than degraded into explanatory prose labels.
2. **Edward Tufte's *Data-Ink Ratio, Sparklines & Small Multiples* (1983/2006)**:
   - **Maximize Data-Ink Ratio (`Data-Ink Ratio = Data Pixels / Total Card Pixels`)**: strip non-data meta-ink and chartjunk (explanatory rule labels like `"只读"`, `"默认值"`, `"100%自动同步"`, `"点击查看详情"`, internal spec IDs like `"A1 ·"` / `"[24/24格]"`, duplicate unit strings, and rainbow primary numerals). Keep primary large numerals (`>= 24pt`) in high-contrast monochrome `.primary`, reserving chromatic hue for status strips or threshold badges (`UI_COCKPIT_RAINBOW_NUMERAL_NOISE`).
   - **Tonal Vitality Without Rainbow Noise (`Tonal Surface & Graphic Hierarchy`)**: avoid both **Rainbow Clutter** (4 adjacent numerals in 4 bright text colors) and **Dead Gray Monotony** (everything stripped to flat black/white/gray). Keep primary numerals/titles in `.primary` and labels in `.secondary`, while injecting rich warmth through (a) **Tinted Icon Badges** (`tint.opacity(0.12)` background + `tint` symbol per domain: amber sun/time, sky weather/wind, coral/emerald body/heart, indigo/blue hydration/gear), (b) **Tonal Data-Graphic Gradients** (replace flat dead-gray `Color.primary.opacity(0.12)` chart bars with multi-step domain tonal opacities such as `clGood.opacity(0.28)` for normal hours and `clOptimal` + soft area gradient glow for golden hours), and (c) **Subtle Semantic Status Pills** (`tint.opacity(0.10)` fill + `tint` dot on header trailing status).
   - **UI-Agnostic Token Vocabulary vs. Repo-Local Card Master (`<App>CardScaffold`)**: `shared-design-system` (`DesignTokens` / `Strata`) exposes strictly UI-agnostic semantic tokens (`largeTitle / title / title2 / title3 / headline / body / callout / subheadline / footnote / caption / caption2 / number`, `spacing.xs..xxxl`, `radius.small/medium/large/pill`)—never `StrataCardScaffold` or `heroScore`/`bentoHeader`. Product repos define one repo-local `<App>CardScaffold` locking card geometry, header anatomy (tinted icon badge + `footnote`/`subheadline` title + `caption` status pill + `↗` expand button with `DC-017` hit target), and optional `title2` readout. Never apply `design: .monospaced` or `design: .rounded` to CJK text literals (`UI_CJK_FONT_DESIGN_MISUSE`); use semantic typography tokens + `.monospacedDigit()`.
   - **Word-Sized Sparklines, Synchronized Small Multiples & Cell Spatial Fill**: in compact grid cells (`compact` persona `1×1` / `2×1` / `2×2` tiles), avoid hollow cards with a single small number over blank canvas; pair a dominant typographic reading (~50% cell height with `.monospacedDigit()`) with an edge-hugged ambient Sparkline or zone strip. Never overlay `>= 3` multi-unit curves (e.g. elevation + speed + heart rate) in a `< 80pt` box (`UI_MINI_SPAGHETTI_CHART_COLLAPSE`); split them into **Synchronized Small Multiples** (independent single-series micro-sparkline rows sharing the time axis).
3. **Stephen Few's *Bullet Graph Specification* (*Information Dashboard Design*, 2006)**:
   - For metrics combining live reading, default baseline, warning threshold, and hard limit, use a compact **3-layer Bullet Graph (~16–20pt height)** instead of prose rules (`"一票否决"`, `"默认值 39 km/h"`):
     - **Layer 1 · Qualitative Range Bands**: continuous chromatic/luminance bands (Comfort ➔ Degradation ➔ Warning Threshold ➔ Hard Limit).
     - **Layer 2 · Primary Measure**: high-contrast bar or live cursor dot (`•`) marking the current measured value.
     - **Layer 3 · Comparative Marker Ticks (`|`)**: crisp vertical tick marks for default baseline, warning threshold, and hard stop limit.
4. **Don Norman's *Perceived Affordances & Signifiers* (*The Design of Everyday Things*, 2013)**:
   - Controls communicate mutability through physical/visual form rather than instructional labels:
     - **Flat Muted Surface + Source Glyph (`❤️` / `⌚️`)** = system-synced read-only telemetry (no stepper/track).
     - **Recessed Track + Elevated Thumb / Segmented Pill / Stepper** = user-mutable parameter.
     - **Baseline Tick Dot (`•`) + Contextual Reset Glyph (`↺`)** = `•` marks the default position on the track; `↺` materializes only when offset from baseline.
5. **Ben Shneiderman's *Visual Information-Seeking Mantra* (IEEE 1996)**:
   - **"Overview first, zoom and filter, then details-on-demand"**:
     - **Overview (Small Multiples / Bento Summary Tiles)**: primary screen tiles preserve high signal-to-noise (1 primary metric + 1 micro-spectrum/sparkline + subtle `↗` expansion signifier; collapse multi-alert items into a single summary badge cluster).
     - **Details-on-Demand (Spatial Drill-Down)**: tapping a summary tile expands spatially into a full-screen detail view or sheet to reveal multi-axis charts, sub-factor breakdowns, and threshold comparison tables.
     - **Three-Layer Orthogonal Information Allocation (`L1 Hero Verdict ➔ L2 Metric Tiles ➔ L3 Expanded Detail`) & `Card Peek`**: for hero-plus-bento dashboards, keep L1 Hero restricted to composite score + verdict + weights, assign concrete metrics exclusively to L2 tiles (`UI_CROSS_LAYER_METRIC_ECHO`), and rely on `55%–60%` Hero + bottom `Card Peek` with zero scroll/expand prompts (`UI_SCROLL_PROMPT_CLUTTER`; full table in [interaction-layering.md](interaction-layering.md)).

## Saber 8-Symptom Diagnostic Menu & 9-Row Clarity Rules

Translate subjective visual feedback into a single-variable edit (`verify_design_cases.py --lookup-defect <symptom>`) while protecting existing geometry via a `Preserve` boundary list (`WHAT / STYLE / LAYOUT / TYPE / COLOR / SURFACE / MOTION / INTERACTION / CONSTRAINTS` + `Ref A + Ref B` conflict pre-check):

| Symptom (`--lookup-defect`) | Single-Variable Lever | Concrete Prescription |
|---|---|---|
| `Generic` | `STYLE` + `Ref A/B` Anchor | Bind 1 named style + physical/cross-domain `Ref A` (composition) & `Ref B` (texture/color) with conflict check; apply `60:30:10` `Canvas / Structure / Single Accent`. |
| `Cluttered` | `LAYOUT` Whitespace & Object Directness | Enforce 1 focal P0, strip secondary borders/meta-copy, keep unselected state quiet, and move detached bottom toolbars into `Direct Manipulation` on the object. |
| `Boring` | `TYPE` Scale or `MOTION` Pose Change | Increase `Headline / Body / Label` contrast (`~1.25` scale, dominant `.monospacedDigit()` focal readout) or add 1 spring pose change (`150–200ms` micro / `500–700ms` reveal) with `prefers-reduced-motion`. |
| `Cheap` | `COLOR` `60:30:10` & `SURFACE` | Collapse rainbow accents into 1 `Single Accent` (`~10%`), keep content solid (`Z=0`), restrict Liquid Glass to functional chrome, and use `1px` inner hairlines. |
| `Too slow/floaty` | `MOTION` Micro-Timing & Spring | Tighten micro-interactions to `150–200ms` (reveal `500–700ms`, stagger `60–80ms`), ban full-screen mechanical `linear` easing, and tune via `In-App Tunable Tokens` (`Expose -> Tune -> Save -> Lock in`). |
| `Chaotic motion` | `MOTION` Cap (`<=2`) & Clipped Reveal | Cap signature motions at `<=2` per screen, stagger lists by `60–80ms`, lock persistent header pills (`DC-016`), and provide `prefers-reduced-motion` crossfade. |
| `Hard to read` | `TYPE` Measure & WCAG AA Contrast | Enforce WCAG AA (`>=4.5:1` body, `>=3:1` large text), `Headline / Body / Label` hierarchy, `50–75ch` measure, and `1.4–1.6` line-height with zero truncation/AABB overlap. |
| `Bad on phone` | `LAYOUT` Mobile Nav & `>=44pt` Touch | Collapse desktop rails to `NavigationStack`/BottomDock, enforce `>=44×44pt` hit targets via label padding (`DC-017`), and use Direct Manipulation instead of hover/detached bars. |

## Web-to-Native False-Friends Spatial Rules (`expo/skills`)

| False-Friend Slop | Native Spatial Contract |
|---|---|
| **1. Hand-Rolled Header** (hiding nav bar for custom `Back + Title` row) | Native **`NavigationStack`** large/inline title + toolbar (`NavigationSplitView`/TopBar on desktop). |
| **2. X-Button Modal** (centered modal closable only via top-right `X`) | Native sheet **grabber** + **`.presentationDetents`** (`medium`/`large`) for thumb pull-down & keyboard avoidance. |
| **3. Card-in-Card (`393pt`)** (nested bordered/shadowed row cards) | **Inset Grouped List** or surface **luminance + hairline divider** preserving `393pt` width. |
| **4. `16pt`-Everything** (uniform `16pt` padding/row/group/section) | **3-tier Gestalt spacing**: **`8pt` intra-item `< 12~16pt` intra-group `< 24~32pt` inter-section**. |
| **5. Full-Row Squish** (`scale(0.96)` on full-width list rows) | **Row background highlight** on rows; micro-scale (`0.95–0.97`) only on standalone capsule/FAB controls. |
| **6. Stagger Waterfall** (`delay(i * 0.1s)` replaying on tab switches) | **`0ms` instant list render** on routine views; reserve choreography for onboarding or modals. |
| **7. Spinner Wipe** (wiping cached items to flash full-screen spinner) | **`Loading != Empty != Error != Stale-While-Revalidate`**; keep cached content visible on refresh. |
| **8. Magic Safe-Area** (hardcoded `50pt` top / `34pt` bottom padding) | System containers or **dynamic safe-area insets** across rotations and Split View/Stage Manager. |

Capture the persona scope in `design.md`, then let the Writer implement it in product code.
