---
name: design-studio
description: "Entry A of Dual-Entry Design Flow: ingest, classify, stockpile design vault inspirations, 60-30-10 measured hex palettes (--measure-palette), cross-domain ref_role (Ref A/Ref B), 8D taxonomy-v2 cards, Layer 1 html-explore + Web galleries, and Remotion video. Not for design.md/spec.md or Visual Traceback (my-designer)."
allowed-tools: Read, Write, Edit, Bash, Skill
---

# design-studio — Entry A

Entry A ingests and stockpiles inspiration, 60-30-10 measured palettes, cross-domain `Ref A`/`Ref B` references, interaction patterns, defect cases, and Video/Offline assets. Product UI modernization, `design.md`/`spec.md`, and Visual Traceback belong to Entry B (`my-designer`); this entry never implements product code.

## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Read exactly one L1 drawer | Run exactly one L2 CLI |
|---|---|---|
| classify or query inspiration | `references/toolchain-20-matrix.md` | `python3 skills/design-studio/scripts/design_catalog.py --rag-query <query> --top-k 5 --json` |
| Layer 1 fast-explore (`2+1+1`) | `references/toolchain-20-matrix.md` | `python3 skills/design-studio/scripts/design_catalog.py scaffold-gallery --platform html-explore --goal <goal>` |
| video/offline export | `references/remotion-video.md` | `python3 skills/design-studio/scripts/design_catalog.py scaffold-gallery --platform web --goal <goal> --round 1` |
| toolchain matrix/render | `references/toolchain-20-matrix.md` | `python3 skills/design-studio/scripts/design_catalog.py render --check` |

## Role-Based Routing（按角色唯一必读抽屉 + 唯一必跑 CLI）

| Role | Single mandatory L1 drawer | Single mandatory L2 CLI |
|---|---|---|
| Designer | `references/toolchain-20-matrix.md` | `design_catalog.py --rag-query <query> --top-k 5 --json` |
| Writer | `references/toolchain-20-matrix.md` | `design_catalog.py render --check` |
| Reviewer | `references/toolchain-20-matrix.md` | `skill_contract.py eval --skill design-studio --strict` |
| M1-TL | `references/toolchain-20-matrix.md` | `design_catalog.py classify --text <text> --no-jev` |

## Workflow

1. Classify `desktop|mobile|web` across `CL,VS,CP,DV,GM,MI,LN,TC` with `scripts/data/taxonomy-v2.json`.
2. Ingest cards into `~/.agents/vault/materials/ui-vault/` (fallback `scripts/data/vault/`); `--measure-palette` classifies `canvas` (~60% neutral base `#FAF8F5`/`#0E0D0C`), `structure` (~30% independent secondary material such as Warm Sandstone `#F2EFE9`/`#E2DDD3` + Charcoal `#272522` or Warm Basalt `#181614`/`#221F1C` + Warm Stone `#A8A096`), and `single_accent` (~10%) with non-blocking `soft_advisory_exit_0` ratio, hue-independence (`palette-monochrome-tint-soup`), and secondary-contrast (`palette-missing-secondary-contrast`) advisories, and `--ref-role composition|surface_color` tags physical/non-app references (`Ref A` composition/proportion vs `Ref B` surface/texture/color). Query inspirations with Hybrid RAG (`--rag-query` / `search --query <query> --json`, isolated to `corpus_scope="design-vault"`, never `knowledge-vault`) or `--query`; do not load raw JSON as an agent shortcut.
3. Follow the 3-Layer Progressive Funnel: Layer 1 uses `scaffold-gallery --platform html-explore --goal <goal>` for single-file HTML/CSS/Three.js-ready `v01..v04` fast direction exploration (`2+1+1` quota: `v01..v02` persona, `v03` cross-domain pollination, `v04` wildcard); Layer 2+ native Apple previews use `PreviewHostKit`, Xcode `#Preview`, and 120Hz (full Web galleries remain for Web platform work). The default gallery root is `leepepe.github.io/demos/<goal>`.
4. Register generic cases through `my-designer/scripts/verify_design_cases.py register-case`; evaluate the Script-Only Regression Drawer with `skill_contract.py eval` without viewing [eval-cases.json](references/eval-cases.json).
5. Load [`remotion-video.md`](references/remotion-video.md) only for `Video/Offline`; use [`toolchain-20-matrix.md`](references/toolchain-20-matrix.md) for matrix/render work.

```bash
python3 skills/design-studio/scripts/design_catalog.py classify --text "..." --no-jev
python3 skills/design-studio/scripts/design_catalog.py --measure-palette "#FAF8F5:60,#E2DDD3:30,#1E7A46:10"
python3 skills/design-studio/scripts/design_catalog.py vault-ingest --text "..." --image <shot.png> --measure-palette --ref-role surface_color
python3 skills/design-studio/scripts/design_catalog.py vault-ingest --text "Swiss museum catalogue grid" --ref-role composition --no-jev --dry-run
python3 skills/design-studio/scripts/design_catalog.py scaffold-gallery --platform html-explore --goal <goal>
python3 skills/design-studio/scripts/design_catalog.py --rag-query "warm paper palette #FAF7F2" --top-k 5 --platform desktop --json
python3 skills/design-studio/scripts/design_catalog.py search --query "gesture" --top-k 3 --platform mobile --json
python3 skills/design-studio/scripts/design_catalog.py render --check
```
