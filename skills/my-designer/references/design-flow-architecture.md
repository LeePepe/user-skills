# Design Flow Architecture

This entry is handoff-only: `design-studio` Entry A ingests; `my-designer` Entry B authors `design.md`/`spec.md`; the downstream Writer implements product code. The Reviewer performs Visual Traceback and labels `[IMPL_BUG]` versus `[SPEC_GAP]`.

## Design-vs-Worker Skill Boundary (Designer-vs-Worker)

- **Designer Role (`my-designer`)**: Owns pure UX/design specifications, categorized atomic dual-variants (`Variant A/B`), and composite screen reuse topology (`v01..v04`) in `design.md`/`spec.md`.
- **Worker Implementation Boundary**: `my-designer` MUST NEVER contain compiler flags, build settings, Swift package/Xcode project manifests, or source-code implementation knowledge — all code/build execution belongs strictly to the downstream Worker skills (`xcode-cli`, `ios-concurrency-swiftui`, `ios-architecture-testing`, `team-lead`).

| Tier / Eval | Contract |
|---|---|
| Tier 1 Invariants | alignment, grid rhythm, 1 focal P0, zero truncation/overlap, macOS `NavigationSplitView`/TopBar vs iOS `NavigationStack`/BottomDock |
| Tier 2 Persona | context-scoped visual budget (`compact` cockpit vs `default` vs `breathing` companion); never overwrite global defaults from one scene |
| Tier 3 `2+1+1` | `v01..v02` deepen persona, `v03` cross-pollinates `design-studio`, `v04` wildcard topology |
| Atomic Dual-Variant + Composite Reuse | group UI components by category in `design.md`/`spec.md`; each atomic component specifies `>=2` distinct interactive variants (`Variant A/B`), and composite screen variants (`v01..v04`) are composed directly from those atomic variants in the design spec |
| L1 / L2 / L3 Eval | L1 deterministic `verify_design_cases.py` · L2 `jev-gate --stage gallery` differentiation · L3 `preview-selection.json` -> `taste_evolution_loop.py` |

| Phase | Contract |
|---|---|
| Phase 0 | platform, dimensions, Tier 2 persona + VS/CL route, **9-Row Recipe** (`WHAT / STYLE / LAYOUT / TYPE / COLOR / SURFACE / MOTION / INTERACTION / CONSTRAINTS`), **Ref A + Ref B Conflict Pre-Check**, **`Preserve` Boundary List**, **Direct Manipulation First**, **In-App Tunable Tokens** (`Expose -> Tune -> Save -> Lock in`), categorized atomic `Variant A/B` floor + `2+1+1` (`v01..v04`) composite screen reuse, anti-patterns, `spec_sha` |
| Phase 1 | real screenshots, geometry, clipping, CJK, 8-Symptom Diagnostic Menu (`--lookup-defect`), and 6-Dimension Dual-Track Verification (`audit-spec --saber-gates`) |
| close | receipt, obsolete-test manifest, cleanup and reroute |

## Phase 0 · 9-Row Prompt Recipe, Ref A/B Conflict Check & `Preserve` Contract

1. **9-Row Recipe**: Every `design.md` locks `WHAT` (1 primary job/P0), `STYLE` (1 named style; forbid mashups like `Brutalist + Glassmorphic + Y2K`), `LAYOUT` (grid rhythm & navigation), `TYPE` (`Headline / Body / Label` hierarchy, zero truncation/AABB overlap), `COLOR` (`Canvas / Structure / Single Accent` roles + WCAG AA `>=4.5:1` body / `>=3:1` large text; advisory `60:30:10`), `SURFACE` (solid content vs functional-only glass), `MOTION` (pose/state change + `prefers-reduced-motion` fallback; forbid full-screen mechanical `linear` easing), `INTERACTION` (Direct Manipulation on the object + `Default/Active/Disabled` discoverability + `In-App Tunable Tokens`), and `CONSTRAINTS` (`Preserve` boundary list + Negative DOM/View Assertions + Obsolete Test Manifest).
2. **Ref A + Ref B Conflict Pre-Check**: Pair **Ref A (Composition/Proportion)** with **Ref B (Texture/Color)** from physical/cross-domain artifacts and explicitly pre-check that Ref B's surface palette never overrides Ref A's layout geometry.
3. **`Preserve` Boundary List ("Protect what already works")**: Local refinements MUST enumerate untouched geometry, size, padding, position, and behavior so scoped edits never regress surrounding layout.

## 3-Layer Progressive Prototype Funnel & Dual-Variant Reuse

- **Layer 1 · HTML Fast-Explore**: `v01..v04` single-file HTML/CSS/Three.js prototypes for rapid visual/layout direction.
- **Layer 2 · iOS Native `PreviewHostKit` + `#Preview` (`DC-018`)**: Single-viewport 120Hz native preview for the winning 1–2 candidates (supports explicit bypass flag `--skip-layer2-native-demo` when Layer 1 $\rightarrow$ Layer 3 direct conversion quality is sufficient).
- **Layer 3 · Production Implementation + In-App Fine-Tuning Panel**: Downstream Writer ships directly in product/`shared-design-system` code with a Debug-only In-App Fine-Tuning Panel (`Expose -> Tune -> Save -> Lock in`).
- **Categorized Atomic Dual-Variant Floor (`Variant A/B`) & Composite Screen Reuse (`v01..v04`)**: Group UI components by category in `design.md`/`spec.md`; each atomic component specifies `>=2` distinct interactive variants (`Variant A/B`), and composite screen variants (`v01..v04`) are composed directly from those categorized atomic variants.

Native Apple work uses `magpie/group/designer`, `magpie/group/coding`, `PreviewHostKit`, Xcode `#Preview`, and 120Hz. Web evidence uses Playwright; Apple evidence uses ImageRenderer. Never ship a No Code Demo.
