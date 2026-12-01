# Appearance Ledger

Use one platform-native appearance route and one context-scoped **Tier 2 Product Persona** (`compact`, `default`, or `breathing`) per frozen design. The Cross-Domain Archetype Remix Matrix is a compact index, not a second catalog.

## OS-Native Dynamic Appearance Rule (Zero Custom Theme Engine)

- **Automatic System Tracking**: Light and dark appearance MUST track native OS appearance automatically across every window, sheet, popover, and viewport through dynamic semantic tokens (`VS-*` / `CL-*`).
- **Forbidden Custom Theme Plumbing**: Custom in-app theme engines, app-private light/dark theme switchers or toggles, appearance-override state machines, and manual per-root or per-sheet theme injection modifiers are strictly forbidden in `design.md`/`spec.md` and product surfaces.
- **Verification**: Validate handoff specs with `verify_design_cases.py audit-spec --strict-spec-gaps` and audit view surfaces with `verify_design_cases.py audit-code` (`DC-020` / `UI_CUSTOM_THEME_PLUMBING`). Low-level token unit fixtures may waive a single assertion line only when explicitly marked in test scope.

## UI-Agnostic Token Vocabulary vs. Repo-Local Card Master (`<App>CardScaffold`)

- **Cross-Repo Shared Design System (`DesignTokens` / `Strata`)**: Must expose strictly **UI-agnostic semantic typography & spatial tokens** (`largeTitle`, `title`, `title2`, `title3`, `headline`, `body`, `callout`, `subheadline`, `footnote`, `caption`, `caption2`, `number`; `spacing.xs..xxxl`; `radius.small/medium/large/pill`). Never place app-specific card layouts (`StrataCardScaffold`) or UI-component-named typography (`heroScore`, `bentoHeader`) in the shared design system. Never apply `design: .monospaced` or `design: .rounded` directly to CJK text literals (`UI_CJK_FONT_DESIGN_MISUSE`); use UI-agnostic semantic typography (`StrataTextStyle` / `.title2` / `.body` / `.caption`) paired with `.monospacedDigit()`.
- **Repo-Local Unified Card Master (`<App>CardScaffold`)**: Every product repo defines **one repo-local Card Master component** (e.g., `CyclingCardScaffold`, `TodoCardScaffold`) that locks outer card geometry (`cornerRadius`, `padding`, border/shadow), header anatomy (left semantic `footnote`/`subheadline` tinted icon badge + title, right `caption` status pill + unified `↗` expand button with `DC-017` label-internal hit target), and optional `title2` primary readout slot, while allowing diverse `@ViewBuilder` interiors (bars, charts, checklists, grids).

## Tonal Vitality Without Rainbow Noise (`Tonal Surface & Graphic Hierarchy`)

Strike the exact balance between **Rainbow Clutter** (unrelated bright colors on primary text/numerals) and **Dead Gray Monotony** (stripping a page to flat black/white/gray):

1. **Calm & Legible Typography**: Keep primary numerals and titles in `.primary` and labels in `.secondary` (never paint 4 adjacent numbers in 4 rainbow text colors, `UI_COCKPIT_RAINBOW_NUMERAL_NOISE`).
2. **Tinted Icon Badges (`tint.opacity(0.12)`)**: Wrap each card's header icon in a soft semantic tinted capsule/circle/rounded-rect (`tint.opacity(0.12)` background + `tint` symbol—e.g., warm amber for time/sun, sky blue for weather/wind, coral/rose or emerald for body/heart, indigo/blue for hydration/gear) so cards carry instant visual identity without rainbow text.
3. **Tonal Data-Graphic Gradients (Multi-Step Opacity & Soft Area Glow)**: In charts and bar strips (12h window, 7-day load, HR zones), never render non-highlighted bars in dead gray (`Color.primary.opacity(0.12)`); use **tonal opacity steps of the domain color** (e.g., `clGood.opacity(0.28)` for normal hours, `clOptimal` + top-to-bottom gradient glow for golden hours) so data graphics look alive and dimensional.
4. **Subtle Semantic Status Pills & Ambient Tint**: Use soft semantic status pills (`tint.opacity(0.10)` fill + `tint` dot) on the header trailing status and optional subtle top-leading card ambient wash so users scan card health at a glance without reading gray text.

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
