# Breathing and Clarity

Reserve one focal region/action; separate labels and controls. Verify compact/expanded states, CJK wrapping, Dynamic Type, and reduced motion.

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

Encode state, mutability, baselines, thresholds, and trends through preattentive visual channels instead of prose labels:

1. **Jacques Bertin's *Retinal Variables* (1967) & Colin Ware's *Preattentive Processing* (2004)**:
   - Encode state, source, trend, and certainty via **7 retinal variables** (100–200ms preattentive decoding):
     - `Position`: shared scale/tick (highest precision, Cleveland & McGill).
     - `Value / Luminance`: surface depth, hierarchy, read-only vs elevated interactive state.
     - `Hue`: category or safety spectrum (emerald comfort ➔ sky degradation ➔ amber warning ➔ crimson limit).
     - `Size / Length`: magnitude and weight.
     - `Shape / Glyph`: source/entity (`❤️` physiology, `🧭` wind, `🎙️` voice).
     - `Orientation`: direction/trend (`↗` climb, wind angle).
     - `Texture / Dash`: certainty/commit state (solid = committed, dashed = streaming/draft).
2. **Edward Tufte's *Data-Ink Ratio, Sparklines & Small Multiples* (1983/2006)**:
   - **Maximize Data-Ink Ratio (`Data-Ink Ratio = Data Pixels / Total Card Pixels`)**: strip non-data meta-ink and chartjunk (`"只读"`, `"默认值"`, `"100%自动同步"`, `"点击查看详情"`, spec IDs `"A1 ·"` / `"[24/24格]"`, duplicate units, rainbow primary numerals). Keep primary numerals (`>= 24pt`) in monochrome `.primary`, reserving chromatic hue for status strips or threshold badges (`UI_COCKPIT_RAINBOW_NUMERAL_NOISE`).
   - **Tonal Vitality Without Rainbow Noise (`Tonal Surface & Graphic Hierarchy`)**: avoid **Rainbow Clutter** and **Dead Gray Monotony**. Keep numerals/titles `.primary`, labels `.secondary`; use **Tinted Icon Badges** (`tint.opacity(0.12)` + symbol), **Tonal Data-Graphic Gradients**, and **Subtle Semantic Status Pills** (`tint.opacity(0.10)` + dot) subordinate to **True 60-30-10 Material Separation** (`SABER_HARD_MATERIAL_SEPARATION`: 60% neutral Canvas with 0% accent tint, 30% independent non-accent Structure, 10% P0 Single Accent; forbid monochrome tint soup and `90% dead cement gray`; full table in [appearance-ledger.md](appearance-ledger.md)).
   - **UI-Agnostic Token Vocabulary vs. Repo-Local Card Master (`<App>CardScaffold`)**: `shared-design-system` (`DesignTokens` / `Strata`) owns semantic typography (`largeTitle..caption2`, `number`), `spacing.xs..xxxl`, and `radius.*`; never `StrataCardScaffold`, `heroScore`, or `bentoHeader`. One product-local Card Master locks card geometry and header (`DC-017`). Never apply `design: .monospaced` / `design: .rounded` to CJK literals (`UI_CJK_FONT_DESIGN_MISUSE`); use semantic tokens + `.monospacedDigit()`.
   - **Word-Sized Sparklines, Synchronized Small Multiples & Cell Spatial Fill**: `compact` `1×1` / `2×1` / `2×2` tiles pair a dominant reading (~50% height, `.monospacedDigit()`) with an edge-hugged Sparkline or zone strip. Never overlay `>= 3` multi-unit curves in `< 80pt` (`UI_MINI_SPAGHETTI_CHART_COLLAPSE`); use independent single-series rows sharing a time axis.
3. **Stephen Few's *Bullet Graph Specification* (*Information Dashboard Design*, 2006)**:
   - For metrics combining live reading, baseline, warning threshold, and hard limit, use a **3-layer Bullet Graph (~16–20pt height)** instead of prose rules (`"一票否决"`, `"默认值 39 km/h"`):
     - **Layer 1 · Qualitative Range Bands**: continuous chromatic/luminance bands (Comfort ➔ Degradation ➔ Warning ➔ Hard Limit).
     - **Layer 2 · Primary Measure**: high-contrast bar or live cursor dot (`•`) marking current value.
     - **Layer 3 · Comparative Marker Ticks (`|`)**: vertical ticks for baseline, warning threshold, and hard limit.
4. **Don Norman's *Perceived Affordances & Signifiers* (*The Design of Everyday Things*, 2013)**:
   - Controls communicate mutability through visual form rather than instructional labels:
     - **Flat Muted Surface + Source Glyph (`❤️` / `⌚️`)** = system-synced read-only telemetry (no stepper/track).
     - **Recessed Track + Elevated Thumb / Segmented Pill / Stepper** = user-mutable parameter.
     - **Baseline Tick Dot (`•`) + Contextual Reset Glyph (`↺`)** = `•` marks default position; `↺` appears only when offset from baseline.
5. **Ben Shneiderman's *Visual Information-Seeking Mantra* (IEEE 1996)**:
   - **"Overview first, zoom and filter, then details-on-demand"**:
     - **Overview (Small Multiples / Bento Summary Tiles)**: 1 primary metric + 1 micro-spectrum/sparkline + subtle `↗` expansion signifier; collapse multi-alert items into 1 badge cluster.
     - **Details-on-Demand (Spatial Drill-Down)**: tapping a tile expands spatially into a detail view/sheet for multi-axis charts and breakdowns.
     - **Three-Layer Orthogonal Information Allocation (`L1 Hero Verdict ➔ L2 Metric Tiles ➔ L3 Expanded Detail`) & `Card Peek`**: restrict L1 Hero to composite score + verdict + weights, assign concrete metrics exclusively to L2 tiles (`UI_CROSS_LAYER_METRIC_ECHO`), and rely on `55%–60%` Hero + bottom `Card Peek` with zero scroll/expand prompts (`UI_SCROLL_PROMPT_CLUTTER`; see [interaction-layering.md](interaction-layering.md)).

## Icon Consistency, Useful Exceptions & Roomy Scene Composition (`SABER_ICON_FAMILY_AND_SCALE` · `SABER_ROOMY_SCENE_COMPOSITION`)

1. **Single Global Icon Family + Useful Exceptions + Dual-Scale Check (Prompts #5, #10)**: Lock **1 global icon family** per app (`SF Symbols` OR `Lucide 1.5px` OR `Hugeicons`; never mix line and filled icon families randomly for ordinary controls). **Keep Useful Exceptions**: allow domain-specific silhouette/glyph exceptions (e.g., exercise/activity silhouettes) when they communicate faster than generic icons. Inspect custom icons/mascots at **both actual display size (`16–28pt`) and enlarged size** so inner frame breathing room prevents muddying or clipping.
2. **Compose a Roomy Scene + Real-World Proportion + Real User Photo Side-by-Side Check (Prompts #4, #6, #8)**: Avoid robotic uniform/even grid spacing in illustrated scenes, sticker boards, and spatial galleries—vary gaps and grouping organically while preserving visual balance, and test **`Empty / Sparse / Full`** density states. Enforce believable **real-world relative proportions** and a **shared camera/horizon perspective** across co-existing objects. When custom illustrated assets, stickers, or frames sit beside user photos/media, require **side-by-side verification next to real user photos** (never studio placeholders alone).

## Saber 8-Symptom Diagnostic Menu & 9-Row Clarity Rules

Use `--lookup-defect <symptom>` for single-variable edits. Protect geometry with `Preserve`; declare the 9 rows (`WHAT / STYLE / LAYOUT / TYPE / COLOR / SURFACE / MOTION / INTERACTION / CONSTRAINTS`) and `Ref A + Ref B` conflict pre-check:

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

**`DC-014` / `SABER_HARD_NO_DEBUG_JARGON_IN_UI`**: forbid user-facing pills/headers/toggles or copy containing `实测 ⇄ 强风演练`, `强风演练`, `模拟演练`, `Debug Mode`, `Mock 演练`, `演练模式`, or `Simulation Mode`. Debug instrumentation is not navigation. Capture persona scope in `design.md`; Writer implements in product code.
