# Appearance Ledger

Use one platform-native appearance route and one context-scoped **Tier 2 Product Persona** (`compact`, `default`, or `breathing`) per frozen design. The Cross-Domain Archetype Remix Matrix is a compact index, not a second catalog.

## OS-Native Dynamic Appearance Rule (Zero Custom Theme Engine)

- **Automatic System Tracking**: Light and dark appearance MUST track native OS appearance automatically across every window, sheet, popover, and viewport through dynamic semantic tokens (`VS-*` / `CL-*`).
- **Forbidden Custom Theme Plumbing**: Custom in-app theme engines, app-private light/dark theme switchers or toggles, appearance-override state machines, and manual per-root or per-sheet theme injection modifiers are strictly forbidden in `design.md`/`spec.md` and product surfaces.
- **Verification**: Validate handoff specs with `verify_design_cases.py audit-spec --strict-spec-gaps` and audit view surfaces with `verify_design_cases.py audit-code` (`DC-020` / `UI_CUSTOM_THEME_PLUMBING`). Low-level token unit fixtures may waive a single assertion line only when explicitly marked in test scope.

## UI-Agnostic Token Vocabulary vs. Repo-Local Card Master (`<App>CardScaffold`)

- **Cross-Repo Shared Design System (`DesignTokens` / `Strata`)**: Must expose strictly **UI-agnostic semantic typography & spatial tokens** (`largeTitle`, `title`, `title2`, `title3`, `headline`, `body`, `callout`, `subheadline`, `footnote`, `caption`, `caption2`, `number`; `spacing.xs..xxxl`; `radius.small/medium/large/pill`). Never place app-specific card layouts (`StrataCardScaffold`) or UI-component-named typography (`heroScore`, `bentoHeader`) in the shared design system. Never apply `design: .monospaced` or `design: .rounded` directly to CJK text literals (`UI_CJK_FONT_DESIGN_MISUSE`); use UI-agnostic semantic typography (`StrataTextStyle` / `.title2` / `.body` / `.caption`) paired with `.monospacedDigit()`.
- **Repo-Local Unified Card Master (`<App>CardScaffold`)**: Every product repo defines **one repo-local Card Master component** (e.g., `CyclingCardScaffold`, `TodoCardScaffold`) that locks outer card geometry (`cornerRadius`, `padding`, border/shadow), header anatomy (left semantic `footnote`/`subheadline` tinted icon badge + title, right `caption` status pill + unified `↗` expand button with `DC-017` label-internal hit target), and optional `title2` primary readout slot, while allowing diverse `@ViewBuilder` interiors (bars, charts, checklists, grids).

## True 60-30-10 Material Separation Rule

Ratios are advisory; **material independence is structural** (`SABER_HARD_MATERIAL_SEPARATION`). Map these Light/Dark examples to OS-native dynamic semantic tokens, not per-view hex or custom themes:

| Role | Light | Dark | Contract |
|---|---|---|---|
| **60% Dominant Canvas** | `#FAF8F5` Warm Cotton Ivory | `#0E0D0C` Warm Obsidian Carbon | Warm/clean neutral paper or obsidian; **0% accent hue tint**. |
| **30% Secondary Material (Independent Non-Accent Material)** | Warm Sandstone `#F2EFE9` / `#E2DDD3` + Deep Warm Charcoal Ink `#272522` | Warm Basalt `#181614` / `#221F1C` + Warm Stone `#A8A096` | Rich structural contrast, independent of the 10% accent hue. |
| **10% Single Focal Accent** | One product accent | Same semantic accent role | P0 only: Hero progress arc, verdict badge, top 1–2 best time window bars, today's peak bar, active checkmarks. |

Forbid monochrome tint soup (`60% light green + 30% medium green + 10% dark green`), accent-tinted canvas/structure, and `90% dead cement gray` (`Color.primary.opacity(0.08)` everywhere). Neutral does not mean structurally flat: keep the independent 30% material weight.

## Tonal Vitality Without Rainbow Noise (`Tonal Surface & Graphic Hierarchy`)

Balance **Rainbow Clutter** and **Dead Gray Monotony** without overruling material separation:

1. **Calm & Legible Typography**: Primary numerals/titles use `.primary`, labels `.secondary`; never 4 adjacent rainbow numerals (`UI_COCKPIT_RAINBOW_NUMERAL_NOISE`).
2. **Tinted Icon Badges (`tint.opacity(0.12)`)**: Small semantic source badges may identify domains, subordinate to the single P0 accent; never tint the whole canvas/card with the accent.
3. **Tonal Data-Graphic Gradients (Multi-Step Opacity & Soft Area Glow)**: Retain charts and bullet bars. Use independent secondary material for ordinary bars; reserve the focal accent/glow for the top 1–2 best windows or today's peak, not every bar.
4. **Subtle Semantic Status Pills**: Quiet secondary-material fills and semantic dots convey status. Avoid broad ambient accent washes that erase the 60/30/10 separation.

## Single Global Icon Family + High-Legibility Exceptions + Dual-Scale Inspection (`SABER_ICON_FAMILY_AND_SCALE`)

1. **Single Global Icon Family**: Lock **1 global icon family** per app (`SF Symbols` OR `Lucide 1.5px` OR `Hugeicons` — never mix line and filled icon families randomly across ordinary navigation, toolbar, or card controls).
2. **Keep Useful Exceptions (Saber Prompt #10)**: Explicitly allow domain-specific silhouette/glyph exceptions (e.g., workout/exercise/activity silhouettes, anatomical or sport posture glyphs) where silhouettes communicate domain meaning faster than generic line icons, provided ordinary chrome stays locked to the single icon family.
3. **Actual Display Size + Enlarged Dual-Scale Inspection (Saber Prompt #5)**: Check custom icons, badges, and mascots at **both actual small display size (`16–28pt`) and enlarged size**, preserving inner frame breathing room so strokes and silhouettes never muddy or clip at `16–28pt`.

**`DC-014` / `SABER_HARD_NO_DEBUG_JARGON_IN_UI`**: forbid user-facing navigation pills, headers, toggles, or copy such as `实测 ⇄ 强风演练`, `强风演练`, `模拟演练`, `Debug Mode`, `Mock 演练`, `演练模式`, or `Simulation Mode`. Debug instrumentation is not product navigation.

| ID | Archetype | Default Persona Fit | Use |
|---|---|---|---|
| VS-005 | quiet glass | `breathing` / `default` | restrained material and legible hierarchy |
| VS-006 | editorial dark | `breathing` | high-contrast narrative surface |
| VS-007 | warm utility | `default` | task-first friendly density |
| VS-008 | luminous data | `compact` | measured high-density chart/cockpit emphasis |
| CL-006 | soft neutral | `breathing` / `default` | semantic background palette |
| CL-007 | dusk accent | `default` | focused action contrast |
| CL-008 | signal spectrum | `compact` | status-safe data colors |

Record appearance, Tier 2 persona scope, contrast, OS-native light/dark behavior, Dynamic Type, Reduce Motion, and the selected ID in the receipt. When a Tier 3 wildcard (`v04`) wins Owner selection in `preview-selection.json`, absorb its weighting into that product's persona—never mutate global defaults across unrelated apps, and never replace semantic tokens with arbitrary hex values or custom theme engines.
