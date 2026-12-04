#!/usr/bin/env python3
"""Cross-skill end-to-end regression suite for `saber-design-guardrails-v2` (T4).

Covers positive + negative/adversarial cases across:
1. `my-designer` (`spec_preservation.py`, `saber_gates.py`, `verify_design_cases.py`)
2. `design-studio` (`saber_palette_scaffold.py`, `design_catalog.py`)
3. `m2-dispatcher` (`m2_layer1_gate.py`, `m2_preflight.py`)
"""
from __future__ import annotations

import binascii
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"

MY_DESIGNER_SCRIPTS = SKILLS_DIR / "my-designer" / "scripts"
VERIFY_DESIGN_CASES = MY_DESIGNER_SCRIPTS / "verify_design_cases.py"

DESIGN_STUDIO_SCRIPTS = SKILLS_DIR / "design-studio" / "scripts"
DESIGN_CATALOG_PY = DESIGN_STUDIO_SCRIPTS / "design_catalog.py"
SABER_PALETTE_SCAFFOLD_PY = DESIGN_STUDIO_SCRIPTS / "saber_palette_scaffold.py"

M2_DISPATCHER_SCRIPTS = SKILLS_DIR / "m2-dispatcher" / "scripts"
M2_PREFLIGHT_PY = M2_DISPATCHER_SCRIPTS / "m2_preflight.py"

if str(MY_DESIGNER_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(MY_DESIGNER_SCRIPTS))

from design_cases_core.saber_gates import (  # noqa: E402
    SABER_NINE_ROW_RECIPE,
    audit_saber_dual_track,
    build_three_layer_funnel,
    compact_saber_route_t3,
)


def _load_module(name: str, path: Path):
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


DESIGN_CATALOG = _load_module("t4_design_studio_catalog", DESIGN_CATALOG_PY)
SABER_SCAFFOLD = _load_module("t4_saber_palette_scaffold", SABER_PALETTE_SCAFFOLD_PY)


def _run_subprocess(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _run_catalog_inproc(*args: str) -> subprocess.CompletedProcess[str]:
    out_buf, err_buf = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        try:
            rc = DESIGN_CATALOG.main(list(args))
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
    return subprocess.CompletedProcess(
        args=[sys.executable, str(DESIGN_CATALOG_PY), *args],
        returncode=int(rc or 0),
        stdout=out_buf.getvalue(),
        stderr=err_buf.getvalue(),
    )


def _make_striped_png(bands: list[tuple[tuple[int, int, int], int]], width: int = 40) -> bytes:
    """Build a deterministic 8-bit RGB PNG from `(rgb, row_count)` horizontal bands."""
    rows: list[bytes] = []
    for (r, g, b), height in bands:
        pixel = bytes((r, g, b))
        for _ in range(height):
            rows.append(b"\x00" + pixel * width)
    raw = b"".join(rows)
    total_height = sum(h for _, h in bands)

    def _chunk(kind: bytes, payload: bytes) -> bytes:
        crc = binascii.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, total_height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


class MyDesignerSaberGuardrailsTests(unittest.TestCase):
    """Test `my-designer` anti-compression, debug jargon ban, True 60-30-10 material rule, and Layer 1 Gate metadata."""

    def test_true_60_30_10_material_separation_and_layer1_gate_metadata(self) -> None:
        sep = SABER_NINE_ROW_RECIPE["material_separation"]
        self.assertEqual(sep["name"], "True 60-30-10 Material Separation Rule")
        self.assertIn("#FAF8F5", sep["canvas_60"])
        self.assertIn("#0E0D0C", sep["canvas_60"])
        self.assertIn("#F2EFE9", sep["structure_30"]["light"])
        self.assertIn("#272522", sep["structure_30"]["light"])
        self.assertIn("#181614", sep["structure_30"]["dark"])
        self.assertIn("#A8A096", sep["structure_30"]["dark"])
        self.assertEqual(sep["ratio_tier"], "soft_advisory_exit_0")
        self.assertEqual(sep["material_independence_tier"], "hard_structural_gate")

        for skip_layer2 in (False, True):
            with self.subTest(skip_layer2=skip_layer2):
                funnel = build_three_layer_funnel(skip_layer2_native_demo=skip_layer2)
                gate = funnel["layer_1_owner_taste_gate"]
                self.assertEqual(gate["event"], "EVT=NEED_OWNER_DECISION")
                self.assertIn("selected_layer1_variant", gate["resume_when"])
                self.assertFalse(gate["layer2_skip_bypasses_gate"])

                compact = {"three_layer_prototype_funnel": funnel}
                compact_saber_route_t3(compact)
                self.assertEqual(compact["three_layer_prototype_funnel"]["layer_1_owner_taste_gate"], gate)

        route_args = ["route", "--platform", "mobile", "--skip-layer2-native-demo", "--summary"]
        route_res = _run_subprocess(VERIFY_DESIGN_CASES, *route_args)
        self.assertEqual(route_res.returncode, 0, route_res.stdout + route_res.stderr)
        self.assertIn("EVT=NEED_OWNER_DECISION", route_res.stdout)
        self.assertIn("selected_layer1_variant", route_res.stdout)

    def test_spec_redlines_positive_negated_twins_and_adversarial_clause_splits(self) -> None:
        # Positive clean spec with explicit shared-token prohibitions must produce zero hard violations
        clean_spec = (
            "Scrollable mobile ScrollView dashboard:\n"
            "- Canvas: #FAF8F5 Warm Cotton Ivory (0% accent tint).\n"
            "- Structure: independent Warm Sandstone #F2EFE9 / #E2DDD3 + Deep Warm Charcoal Ink #272522.\n"
            "- Single Accent: #1E7A46 reserved strictly for P0 Hero arc and verdict badge.\n"
            "- Forbid 60% light green + 30% medium green + 10% dark green monochrome tint soup, "
            "90% dead cement gray, and Color.primary.opacity(0.08) everywhere.\n"
            "- Never expose user-facing navigation pill \"实测 ⇄ 强风演练\" or \"Debug Mode\" toggles.\n"
            "- Never shrink the 210pt Hero ring to 152pt, delete the 4 Stephen Few bullet progress bars, "
            "or collapse 5 full-width cards into a 148pt 2-column micro-Bento to fit a fixed 390x844 snapshot.\n"
        )
        clean_report = audit_saber_dual_track(clean_spec)
        self.assertEqual(clean_report["hard_violations"], [], clean_report)

        # Negative / adversarial counter-cases (including 'but' / '然而' clause breaks & bullet-linked compression)
        adversarial_cases: tuple[tuple[str, set[str]], ...] = (
            (
                "Forbid monochrome green soup,然而画布采用浅绿且次级材质采用强调色染色。",
                {"SABER_HARD_MATERIAL_SEPARATION"},
            ),
            (
                "Avoid tint soup; structure uses Color.primary.opacity(0.08) for every card.",
                {"SABER_HARD_MATERIAL_SEPARATION"},
            ),
            (
                'Never show Debug Mode in settings, but add a user-facing navigation pill "实测 ⇄ 强风演练" in header.',
                {"SABER_HARD_NO_DEBUG_JARGON_IN_UI"},
            ),
            (
                "To pass --check-edge-clipping in a fixed 390x844 viewport:\n"
                "- Shrink the 210pt Hero ring to 152pt and delete the 4 bullet progress bars.",
                {"SABER_HARD_NO_HERO_OR_CHART_COMPRESSION"},
            ),
            (
                "为了塞进单屏 844pt 无滚动截图，把 5 张单列卡片挤进 148pt 两列 Bento。",
                {"SABER_HARD_NO_HERO_OR_CHART_COMPRESSION"},
            ),
        )
        for text, expected_codes in adversarial_cases:
            with self.subTest(text=text):
                rep = audit_saber_dual_track(text)
                got = {v["code"] for v in rep["hard_violations"]}
                self.assertEqual(got, expected_codes, rep)

    def test_cli_audit_spec_and_dc014_audit_code_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_spec = Path(tmp) / "design.md"
            bad_spec.write_text(
                "Desktop NavigationSplitView; mobile NavigationStack.\n"
                "States: empty, loading, error.\n"
                "Deprecated Test Clauses: N/A.\n"
                "Use 90% dead cement gray + 10% green.\n"
                'Display header pill "实测 ⇄ 强风演练".\n'
                "Collapse cards into a 148pt 2-column Bento to fit a fixed 844pt snapshot.\n",
                encoding="utf-8",
            )
            spec_res = _run_subprocess(VERIFY_DESIGN_CASES, "audit-spec", str(bad_spec))
            self.assertEqual(spec_res.returncode, 1, spec_res.stdout + spec_res.stderr)
            spec_payload = json.loads(spec_res.stdout)
            self.assertEqual(
                {v["code"] for v in spec_payload["saber_dual_track"]["hard_violations"]},
                {
                    "SABER_HARD_MATERIAL_SEPARATION",
                    "SABER_HARD_NO_DEBUG_JARGON_IN_UI",
                    "SABER_HARD_NO_HERO_OR_CHART_COMPRESSION",
                },
            )

        # DC-014 code audit: simultaneous scroll prompt + debug jargon must preserve SABER_HARD_NO_DEBUG_JARGON_IN_UI
        bad_swift = (
            'struct RideHeader: View {\n'
            '    var body: some View {\n'
            '        VStack {\n'
            '            Text("向上滑动查看更多")\n'
            '            Button("实测 ⇄ 强风演练") {}\n'
            '        }\n'
            '    }\n'
            '}'
        )
        code_bad = _run_subprocess(VERIFY_DESIGN_CASES, "audit-code", "--platform", "mobile", "--snippet", bad_swift)
        self.assertEqual(code_bad.returncode, 1, code_bad.stdout + code_bad.stderr)
        findings = json.loads(code_bad.stdout)["findings"]
        self.assertTrue(
            any(f.get("case_id") == "DC-014" and f.get("code") == "SABER_HARD_NO_DEBUG_JARGON_IN_UI" for f in findings),
            findings,
        )

        # Positive Swift code + comment-only jargon + scoped design-contract-allow waiver
        clean_swift = (
            'struct RideHeader: View {\n'
            '    var body: some View {\n'
            '        VStack {\n'
            '            Text("今日最佳骑行窗口") // Button("实测 ⇄ 强风演练") {}\n'
            '            Picker("实测 ⇄ 强风演练", selection: .constant(0)) {} // design-contract-allow: preview fixture\n'
            '        }\n'
            '    }\n'
            '}'
        )
        code_ok = _run_subprocess(VERIFY_DESIGN_CASES, "audit-code", "--platform", "mobile", "--snippet", clean_swift)
        self.assertEqual(code_ok.returncode, 0, code_ok.stdout + code_ok.stderr)
        self.assertTrue(json.loads(code_ok.stdout)["ok"])


class DesignStudioMaterialSeparationTests(unittest.TestCase):
    """Test `design-studio` `--measure-palette` hue independence and 30% secondary contrast checks."""

    def test_measure_palette_positive_light_and_dark_material_separation(self) -> None:
        for label, spec in (
            ("light_warm_sandstone", "#FAF8F5:60,#E2DDD3:30,#1E7A46:10"),
            ("dark_warm_basalt", "#0E0D0C:60,#221F1C:30,#34C759:10"),
        ):
            with self.subTest(case=label):
                res = _run_catalog_inproc("--measure-palette", spec)
                self.assertEqual(res.returncode, 0, res.stderr)
                payload = json.loads(res.stdout)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["measured_ratio"], "60:30:10")
                sep = payload["material_separation"]
                self.assertTrue(sep["hue_independent"], sep)
                self.assertTrue(sep["secondary_contrast_ok"], sep)
                self.assertEqual(payload["advisories"], [])

    def test_measure_palette_adversarial_tint_soup_and_dead_cement_gray(self) -> None:
        # 1. Monochrome green soup (both 60% & 30% tinted with green)
        soup_res = _run_catalog_inproc("measure-palette", "#E6F4EA:60,#81C995:30,#137333:10")
        self.assertEqual(soup_res.returncode, 0, soup_res.stderr)
        soup = json.loads(soup_res.stdout)
        self.assertFalse(soup["material_separation"]["hue_independent"])
        soup_codes = [a["code"] for a in soup["advisories"]]
        self.assertIn("palette-monochrome-tint-soup", soup_codes)
        self.assertTrue(all(a["tier"] == "soft_advisory_exit_0" for a in soup["advisories"]))

        # 2. Adversarial partial tint: neutral 60% canvas (#FAF8F5) + accent-tinted 30% structure (#A8DAB5) + green accent
        partial_soup = SABER_SCAFFOLD.classify_palette_roles(
            [{"hex": "#FAF8F5", "pct": 60.0}, {"hex": "#A8DAB5", "pct": 30.0}, {"hex": "#137333", "pct": 10.0}]
        )
        self.assertFalse(partial_soup["material_separation"]["hue_independent"])
        self.assertIn("palette-monochrome-tint-soup", [a["code"] for a in partial_soup["advisories"]])

        # 3. 90% dead cement gray + 10% accent (0% secondary structure) & 60/30 near-identical gray collapse
        for bad_spec in ("#ECECEC:90,#1E7A46:10", "#ECECEC:60,#E6E6E6:30,#1E7A46:10"):
            with self.subTest(bad_spec=bad_spec):
                miss_res = _run_catalog_inproc("--measure-palette", bad_spec)
                self.assertEqual(miss_res.returncode, 0, miss_res.stderr)
                miss = json.loads(miss_res.stdout)
                self.assertFalse(miss["material_separation"]["secondary_contrast_ok"])
                self.assertIn("palette-missing-secondary-contrast", [a["code"] for a in miss["advisories"]])

        # 4. Warm-white paper micro-step shades (#FAF8F5 / #F4F1EA / #EFECE5) must not be misclassified as 29.4% single_accent
        paper_shades = SABER_SCAFFOLD.classify_palette_roles(
            [{"hex": "#FAF8F5", "pct": 58.8}, {"hex": "#F4F1EA", "pct": 29.4}, {"hex": "#EFECE5", "pct": 11.8}]
        )
        self.assertEqual(paper_shades["measured_percentages"]["single_accent"], 0.0)
        self.assertIsNone(paper_shades["palette_roles"]["single_accent"]["hex"])

        # 5. Text(verbatim: "中文...") with .monospaced or .rounded font design is caught by UI_CJK_FONT_DESIGN_MISUSE
        verbatim_cjk_swift = (
            'struct VerbatimTitleView: View {\n'
            '    var body: some View {\n'
            '        Text(verbatim: "心率漂移率偏高")\n'
            '            .font(.system(size: 15, weight: .semibold, design: .rounded))\n'
            '    }\n'
            '}'
        )
        verbatim_res = _run_subprocess(VERIFY_DESIGN_CASES, "audit-code", "--platform", "mobile", "--snippet", verbatim_cjk_swift)
        self.assertEqual(verbatim_res.returncode, 1, verbatim_res.stdout + verbatim_res.stderr)
        verbatim_findings = json.loads(verbatim_res.stdout)["findings"]
        self.assertTrue(any(f.get("case_id") == "UI_CJK_FONT_DESIGN_MISUSE" for f in verbatim_findings), verbatim_findings)

    def test_measure_palette_real_png_image_and_invalid_spec_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Real PNG image measurement: 60 rows #FAF8F5, 30 rows #E2DDD3, 10 rows #1E7A46
            good_png = Path(tmp) / "balanced_saber.png"
            good_png.write_bytes(
                _make_striped_png([((0xFA, 0xF8, 0xF5), 60), ((0xE2, 0xDD, 0xD3), 30), ((0x1E, 0x7A, 0x46), 10)])
            )
            sub_res = _run_subprocess(DESIGN_CATALOG_PY, "--measure-palette", str(good_png))
            self.assertEqual(sub_res.returncode, 0, sub_res.stdout + sub_res.stderr)
            img_payload = json.loads(sub_res.stdout)
            self.assertEqual(img_payload["source_kind"], "image")
            self.assertTrue(img_payload["material_separation"]["hue_independent"])
            self.assertTrue(img_payload["material_separation"]["secondary_contrast_ok"])

            # Adversarial malformed swatch token exits cleanly (exit=1, self-disclosing error, no Python Traceback)
            bad_token = _run_subprocess(DESIGN_CATALOG_PY, "--measure-palette", "#ZZZZZZ:60,#E2DDD3:30")
            self.assertEqual(bad_token.returncode, 1)
            self.assertNotIn("Traceback", bad_token.stderr)
            self.assertIn("invalid hex swatch spec token", bad_token.stderr)


class M2DispatcherLayer1TasteGateTests(unittest.TestCase):
    """Test `m2-dispatcher` `check-layer1-gate` / `check-taste-gate` blocking and unlocking contracts."""

    def _seed_layer1_handoff(self, root: Path, name: str = "cycling-redesign") -> Path:
        handoff = root / name
        (handoff / "briefs").mkdir(parents=True)
        (handoff / "receipts").mkdir(parents=True)
        (handoff / "r1").mkdir(parents=True)
        for vid in ("v01", "v02", "v03", "v04"):
            (handoff / "r1" / f"{vid}.html").write_text(f"<!doctype html><title>{vid}</title>", encoding="utf-8")
        (handoff / "spec.md").write_text(
            "# Spec\nRun Layer 1 HTML Fast-Explore (v01..v04) before native Swift implementation.\n",
            encoding="utf-8",
        )
        (handoff / "briefs" / "T2.md").write_text(
            "# Brief T2\nOwned Paths: `App/Views/CyclingDashboardView.swift` (Layer 3 Production View)\n",
            encoding="utf-8",
        )
        (handoff / "ledger.md").write_text("# Goal: cycling-redesign\n\n## Events\n", encoding="utf-8")
        return handoff

    def test_blocks_layer2_and_layer3_without_owner_selection_and_rejects_placeholders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = self._seed_layer1_handoff(Path(tmp))

            # Layer 1 itself is allowed to run so prototypes can be generated
            l1_ok = _run_subprocess(
                M2_PREFLIGHT_PY, "check-layer1-gate", "--handoff-dir", str(handoff), "--target-layer", "layer1", "--json"
            )
            self.assertEqual(l1_ok.returncode, 0, l1_ok.stdout + l1_ok.stderr)
            self.assertEqual(json.loads(l1_ok.stdout)["gate_status"], "not_applicable_or_layer1_only")

            # Auto-detected Layer 2/3 code target blocks with EVT=NEED_OWNER_DECISION
            blocked = _run_subprocess(M2_PREFLIGHT_PY, "check-layer1-gate", "--handoff-dir", str(handoff), "--json")
            self.assertEqual(blocked.returncode, 1)
            payload = json.loads(blocked.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["gate_status"], "BLOCKED_AWAITING_OWNER_DECISION")
            self.assertEqual(payload["error_code"], "LAYER1_OWNER_TASTE_GATE_REQUIRED")
            self.assertEqual(payload["required_event"], "EVT=NEED_OWNER_DECISION")
            self.assertEqual(payload["missing"], ["selected_layer1_variant"])
            self.assertIn("r1/v01.html", payload["html_prototypes"])

            # Adversarial placeholder values in preview-selection.json / spec.md / CLI must NOT unlock Layer 2/3
            selection_file = handoff / "receipts" / "preview-selection.json"
            for placeholder in ("", "TBD", "pending", "none", "null", "TODO", "—"):
                with self.subTest(placeholder=placeholder):
                    selection_file.write_text(
                        json.dumps({"selectedVariantID": placeholder, "selected_layer1_variant": placeholder}),
                        encoding="utf-8",
                    )
                    adv = _run_subprocess(
                        M2_PREFLIGHT_PY,
                        "check-taste-gate",
                        "--handoff-dir",
                        str(handoff),
                        "--target-layer",
                        "layer3",
                        "--selected-variant",
                        placeholder,
                        "--json",
                    )
                    self.assertEqual(adv.returncode, 1, adv.stdout + adv.stderr)
                    self.assertFalse(json.loads(adv.stdout)["ok"])

    def test_unlocks_via_preview_selection_spec_ledger_cli_and_non_ui_goals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Non-UI backend goal is not blocked even at layer3
            backend = root / "backend-cache-fix"
            (backend / "briefs").mkdir(parents=True)
            (backend / "spec.md").write_text("# Spec\nOptimize SQLite WAL checkpoint interval.\n", encoding="utf-8")
            (backend / "briefs" / "T1.md").write_text("Owned Paths: `Sources/Storage/CacheStore.swift`\n", encoding="utf-8")
            non_ui = _run_subprocess(
                M2_PREFLIGHT_PY, "check-layer1-gate", "--handoff-dir", str(backend), "--target-layer", "layer3", "--json"
            )
            self.assertEqual(non_ui.returncode, 0, non_ui.stdout + non_ui.stderr)
            self.assertFalse(json.loads(non_ui.stdout)["ui_layer1_funnel"])

            # 2. Unlocks when preview-selection.json records selectedVariantID
            handoff_sel = self._seed_layer1_handoff(root, "ui-by-selection-json")
            (handoff_sel / "receipts" / "preview-selection.json").write_text(
                json.dumps({"selectedVariantID": "v03"}), encoding="utf-8"
            )
            res_sel = _run_subprocess(
                M2_PREFLIGHT_PY, "check-layer1-gate", "--handoff-dir", str(handoff_sel), "--target-layer", "layer2", "--json"
            )
            self.assertEqual(res_sel.returncode, 0, res_sel.stdout + res_sel.stderr)
            doc_sel = json.loads(res_sel.stdout)
            self.assertEqual(doc_sel["gate_status"], "UNLOCKED_BY_OWNER_SELECTION")
            self.assertEqual(doc_sel["selected_layer1_variant"], "v03")
            self.assertEqual(doc_sel["selection_source"], "preview-selection.json")

            # 3. Unlocks when spec.md records selected_layer1_variant
            handoff_spec = self._seed_layer1_handoff(root, "ui-by-spec")
            (handoff_spec / "spec.md").write_text(
                "# Spec\nHTML Fast-Explore complete.\nselected_layer1_variant: v02\n", encoding="utf-8"
            )
            res_spec = _run_subprocess(
                M2_PREFLIGHT_PY, "check-taste-gate", "--handoff-dir", str(handoff_spec), "--target-layer", "layer3", "--json"
            )
            self.assertEqual(res_spec.returncode, 0, res_spec.stdout + res_spec.stderr)
            doc_spec = json.loads(res_spec.stdout)
            self.assertEqual((doc_spec["selected_layer1_variant"], doc_spec["selection_source"]), ("v02", "spec.md"))

            # 4. Unlocks when ledger.md records Owner decision event + CLI override check
            handoff_ledger = self._seed_layer1_handoff(root, "ui-by-ledger")
            (handoff_ledger / "ledger.md").write_text(
                "## Events\n- 2026-12-03T09:00:00+08:00 | EVT=OWNER_DECISION | id=E2 | note=Owner approved v04\n",
                encoding="utf-8",
            )
            res_ledger = _run_subprocess(M2_PREFLIGHT_PY, "check-layer1-gate", "--handoff-dir", str(handoff_ledger), "--json")
            self.assertEqual(res_ledger.returncode, 0, res_ledger.stdout + res_ledger.stderr)
            doc_ledger = json.loads(res_ledger.stdout)
            self.assertEqual((doc_ledger["selected_layer1_variant"], doc_ledger["selection_source"]), ("v04", "ledger.md"))

            # 5. Missing handoff directory returns exit=1 with structured JSON error
            missing_dir = root / "does-not-exist"
            res_missing = _run_subprocess(M2_PREFLIGHT_PY, "check-layer1-gate", "--handoff-dir", str(missing_dir), "--json")
            self.assertEqual(res_missing.returncode, 1)
            self.assertEqual(json.loads(res_missing.stdout)["missing"], ["handoff_dir_missing"])


if __name__ == "__main__":
    unittest.main()
