---
name: my-designer
description: "Entry B of the Dual-Entry Design Flow:SwiftUI View,UI redesign,界面重设计/留白走查/视觉还原,layout/density/whitespace,PreviewHostKit/#Preview,Liquid Glass,design.md/spec.md,Visual Traceback [IMPL_BUG]/[SPEC_GAP].Not for external inspiration vault ingestion (use design-studio),backend telemetry readers,entitlements,non-UI unit tests"
allowed-tools: Read, Write, Edit, Bash, Skill
---

# my-designer — Entry B

This is a handoff-only design capability. Author the implementation-ready `design.md`/`spec.md` handoff and receipts; the downstream `Writer` implements **directly in the product or `shared-design-system` code**, never a throwaway **No Code Demo**. Entry A (`design-studio`) owns external inspiration ingestion.

**Design-vs-Worker Skill Boundary (Designer-vs-Worker)**: `my-designer` (Designer role) owns pure UX/design specifications, categorized atomic dual-variants (`Variant A/B`), and composite screen reuse topology in `design.md`/`spec.md`. `my-designer` MUST NEVER contain compiler flags, build settings, Swift package/Xcode project manifests, or source-code implementation knowledge — all code/build execution belongs strictly to the downstream Worker skills (`xcode-cli`, `ios-concurrency-swiftui`, `ios-architecture-testing`, `team-lead`).

## Role-Based Routing（按角色唯一必读抽屉 + 唯一必跑 CLI）

| Role | Single mandatory L1 drawer | Single mandatory L2 CLI |
|---|---|---|
| Role: Designer | `references/routing-index.md` | `verify_design_cases.py route --platform <platform> --dimensions <d> [--persona <p>]` |
| Role: Writer | `references/navigation-evidence-contract.md` | `verify_design_cases.py audit-code --platform <platform> <path...>` |
| Role: Reviewer | `references/routing-index.md` | `verify_design_cases.py flow-map` |
| Role: M1-TL | `references/design-flow-architecture.md` | `skill_contract.py eval --skill my-designer --strict` |

## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Read one L1 drawer | Run one L2 CLI |
|---|---|---|
| platform/dimension route | `references/routing-index.md` | `verify_design_cases.py route --platform <platform> --dimensions <d>` |
| implementation/navigation | `references/navigation-evidence-contract.md` | `verify_design_cases.py audit-code --platform <platform> <path...>` |
| interaction/motion/Reduce Motion/glass/expand | `references/interaction-layering.md` | `verify_design_cases.py check-section-interactivity <path_or_--snippet>` |
| persona/appearance tokens | `references/appearance-ledger.md` | `verify_design_cases.py route --platform <platform> --persona <compact\|default\|breathing>` |
| breathing/density/clutter/Web-to-Native False Friends/visual semiotics (Bertin·Tufte·Few·Norman·Shneiderman) | `references/breathing-and-clarity.md` | `verify_design_cases.py check-whitespace-ratio --persona <p> <png_or_dir>` |
| subtractive modernization / 4-state SWR | `references/modernization-dimensions.md` | `verify_design_cases.py audit-spec <design.md...>` |
| Visual Traceback / 4 zero-score vetoes / Worst-of-Platforms | `references/navigation-evidence-contract.md` | `verify_design_cases.py flow-map` |

## Three-Tier Design Spectrum & `2+1+1` Exploration Quota

1. **Tier 1 · Universal Invariants** (100% hard floor): geometric alignment, 3-tier Gestalt spacing (`8pt < 12~16pt < 24~32pt`), single focal P0 hierarchy, zero numeric/CJK truncation or AABB overlap, platform-diverged navigation (`NavigationSplitView`/TopBar on macOS `AT-011` vs `NavigationStack`/BottomDock + sheet grabber/detents on iOS vs Web semantic viewport), 4-state continuity (`Loading != Empty != Error != Stale-While-Revalidate`), removal-first motion choreography (`>20/day -> 0ms`, `0.95–0.97` micro-scale floor, `Exit = 70%–80% Enter`, `Touch / Keyboard / Pointer` parity without hover-polluting-touch `DC-022`, and **4-Stage Pose Change Through Movement**: `Prepare -> Face travel direction -> Leave surface -> Landing response`, forbidding `static image sliding along a path`), **Single Icon Family + Useful Silhouette Exceptions + Dual-Scale Inspection (`16–28pt` + enlarged)**, **Roomy Scene Composition (`Empty / Sparse / Full` + real-world proportion + side-by-side next to real user photos)**, and **Visual Semiotics & Data-Ink Methodology** (`references/breathing-and-clarity.md`: **Bertin** 7 retinal variables, **Tufte** data-ink ratio & sparklines, **Stephen Few** bullet-graph qualitative bands & comparative ticks `|`, **Don Norman** perceived affordances/signifiers, **Ben Shneiderman** overview-first ➔ details-on-demand—encode mutability, baselines, and continuous severity visually rather than via explanatory meta-text).
2. **Tier 2 · Product Persona & Intent Weighting** (context-scoped visual budget): bind each product/scene to an explicit persona (`compact` high-density cockpit `<=25%` dead space vs `default` `<=40%` vs `breathing` companion `<=55%` + `>=12%` breathing floor) with semantic `VS-*` + `CL-*` tokens and OS-native dynamic light/dark appearance (forbid custom in-app theme switchers or manual per-view theme plumbing). **Scope rule**: never overwrite global defaults from a single scene's compactness tweak.
3. **Tier 3 · Controlled Exploration (`2+1+1` quota for `v01..v04`)**: `v01..v02` deepen Product Persona, `v03` cross-pollinates layout/interaction from `design-studio`, and `v04` explores a bold wildcard topology. Validate via **L1** hard compliance (`verify_design_cases.py`), **L2** variant layout/density differentiation (`jev-gate --stage gallery`), and **L3** cross-session Owner taste harvest (`preview-selection.json` -> `taste_evolution_loop.py`).

## Phase 0 · Freeze & Phase 1 · Visual Traceback

1. Native Apple exploration uses Local Native 120Hz SwiftUI Preview Host (`PreviewHostKit` + Xcode `#Preview`); Web uses Playwright. Preserve `r5-todo-swiftui-preview` as a native-only firewall. The two-stage pipeline uses `magpie/group/designer` then `magpie/group/coding`. Enforce the **Phase 0 9-Row Prompt Recipe** (`WHAT / STYLE / LAYOUT / TYPE / COLOR / SURFACE / MOTION / INTERACTION / CONSTRAINTS`), **Ref A (Composition/Proportion) + Ref B (Texture/Color) Conflict Pre-Check**, **`Preserve` Boundary List** ("Protect what already works"), **Direct Manipulation First** ("Put interaction in the object" — keep unselected state quiet; eliminate redundant bottom control bars), and **In-App Fine-Tuning Token Declaration** (`Expose -> Tune -> Save -> Lock in`). Follow the **3-Layer Progressive Prototype Funnel**: **Layer 1** HTML Fast-Explore (`v01..v04` single-file HTML/CSS/Three.js), **Layer 2** iOS Native `PreviewHostKit` + `#Preview` (`DC-018`, bypassable via `--skip-layer2-native-demo` when Layer 1 -> Layer 3 conversion quality is sufficient), and **Layer 3** Production implementation + Debug-only In-App Fine-Tuning Panel (`Expose -> Tune -> Save -> Lock in`). Enforce **Categorized Atomic Dual-Variant Floor + Composite Screen Reuse**: group UI components by category in `design.md`/`spec.md`, specify `>=2` distinct interactive variants (`Variant A/B`) per atomic component, and compose full-screen variants (`v01..v04`) directly from those atomic variants in the design spec. Enforce the **Single-Viewport Preview Choreography Rule (`DC-018`)**: in Xcode Canvas preview specifications, never pack a wide multi-column horizontal-scroll board (`FourUpPreviewHostView` or side-by-side 2-Up columns) into a single viewport that requires horizontal scrolling; decompose multi-variant exploration into **individual single-viewport `#Preview("...")` entries** (one variant per preview tab, or a vertical single-column stack with a top segmented variant switcher for atomic `Variant A/B` comparison).
2. **Layer 1 Owner Taste Gate (`EVT=NEED_OWNER_DECISION`)**: whenever UI redesign runs Layer 1 HTML Fast-Explore (`v01..v04`), open the HTML comparison for the Owner and pause before touching any Layer 2/3 native Swift/production code, unless `selected_layer1_variant` is already explicitly recorded by the Owner. `--skip-layer2-native-demo` never bypasses this gate. After each round run `reset-preview-selection`; verify with `check-preview-selection`. Archives are `preview-selection-r<N>.json`; reset fields are `selectedVariantID`, `starredVariantIDs`, and `notesByVariant`. Clean ephemeral demos with `cleanup-demo --goal <goal>`.
3. Capture Negative DOM/View Assertions, an Obsolete Test Manifest, the 3-column Motion Spec Table (`目的 / 可取消性 / Reduce Motion 替代表现`), OS-native appearance compliance, and **6-Dimension Dual-Track Verification** (`Hard Structural Gate` vs `Soft Ratio Advisory` via `audit-spec [--saber-gates]`).
4. In Phase 1 **Visual Traceback**, compare declared constraints with real ImageRenderer (Apple) or Playwright (Web) screenshots across the 4-state motion pipeline (`Default / Reduce Motion / Interrupt / Rapid Retrigger` + `10x rapid tap`), translate subjective feedback via the **8-Symptom Diagnostic Menu** (`--lookup-defect <symptom>`), label every finding `[IMPL_BUG]` or `[SPEC_GAP]`, update `spec_sha` before amending omitted rules, and promote symbol-free recurring defects via `sink-rule`. Runtime check failures emit self-disclosing `guidance` pointers to the exact `references/*.md` drawer—read that drawer on demand to converge R2.
5. **Scrollable Canvas & Anti-Cramming Preservation Rule (`SABER_HARD_NO_HERO_OR_CHART_COMPRESSION`)**: on mobile `ScrollView` dashboards, a clean **L2 Card Peek** above the bottom dock or full-height scrollable snapshot is valid. Workers/Reviewers must not shrink declared Hero dimensions (`210pt -> 152pt`), delete data-ink charts / Stephen Few bullet progress bars, or cram full-width cards into micro-bentos merely to fit a fixed `844pt` (`390x844`) non-scrolling snapshot for `--check-edge-clipping` / `vision-audit`; preserve geometry and scroll intent ([contract](references/navigation-evidence-contract.md)).
6. Before accepting rendered evidence, run `verify_design_cases.py vision-audit --dir <screenshots> --platform <platform> --out <receipt>` (enforcing the 4 Zero-Score Veto Signatures and `--platforms` `Worst-of-Platforms` `min(platform_scores)` grading) and directly inspect the before/after PNG pixels. PNG existence (`ls *.png`) and regex-only code scans are never sufficient visual verification; the gate is fail-closed for missing or malformed vision responses.

## L2 commands

`route`/`--route`, `flow-map`/`--flow-map`, `lookup-defect`/`--lookup-defect`, `audit-code`, `audit-spec`, `check-section-interactivity`, `check-whitespace-ratio`, and `inspect-worktrees` accept subcommand or `--flag` forms; path inputs (including `inspect-json`) accept positional, repeatable/multi-arg `--path`, or `--dir`. Add `--summary` (or `--compact`) to any command for bounded JSON output. `vision-audit` accepts recursive `--dir` discovery and repeatable `--image`; use `--mock-response` for deterministic offline replay. Use `--strict-spec-gaps` or `--saber-gates` with `audit-spec`, and `--skip-layer2-native-demo` on `route`/`flow-map`/`audit-spec` when bypassing Layer 2 native preview demo.

```bash
python3 skills/my-designer/scripts/verify_design_cases.py flow-map
python3 skills/my-designer/scripts/verify_design_cases.py audit-code --platform mobile <path...>
python3 skills/my-designer/scripts/verify_design_cases.py --audit-spec --strict-spec-gaps <design.md...>
python3 skills/my-designer/scripts/verify_design_cases.py check-whitespace-ratio --persona compact <png_or_dir>
python3 skills/my-designer/scripts/verify_design_cases.py --check-section-interactivity <path>
python3 skills/my-designer/scripts/verify_design_cases.py --lookup-defect <keyword>
python3 skills/my-designer/scripts/verify_design_cases.py inspect-json <artifact.json>
python3 skills/my-designer/scripts/verify_design_cases.py inspect-worktrees --summary
```

Regression footer: [eval-cases.json](references/eval-cases.json) — Script-Only Regression Drawer: run via `skill_contract.py eval`, do not view.
