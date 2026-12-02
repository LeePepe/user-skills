#!/usr/bin/env python3
"""Dual-Case Replay & Progressive Evolution Regression Tests for `skills/design-studio`."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"
DESIGN_STUDIO_DIR = SKILLS_DIR / "design-studio"
DESIGN_CATALOG_PATH = DESIGN_STUDIO_DIR / "scripts" / "design_catalog.py"
SKILL_RETRO_PATH = SKILLS_DIR / "skill-retro" / "scripts" / "skill_retro.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


DESIGN_CATALOG = _load_module("test_design_studio_retro_catalog", DESIGN_CATALOG_PATH)
SKILL_RETRO = _load_module("test_design_studio_retro_skill_retro", SKILL_RETRO_PATH)


def _run_catalog_inproc(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    out_buf, err_buf = io.StringIO(), io.StringIO()
    env_ctx = mock.patch.dict(os.environ, env, clear=False) if env is not None else contextlib.nullcontext()
    with env_ctx, contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        try:
            rc = DESIGN_CATALOG.main(list(args))
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
    return subprocess.CompletedProcess(
        args=[sys.executable, str(DESIGN_CATALOG_PATH), *args],
        returncode=int(rc or 0),
        stdout=out_buf.getvalue(),
        stderr=err_buf.getvalue(),
    )


class DesignStudioRetroReplayTests(unittest.TestCase):
    """Positive + Counter-Case Replays for L0/L1/L2/L3/creative/eval remediations in design-studio."""

    def test_no_arg_exit2_self_disclosing_error_vs_positive_query_and_stats(self) -> None:
        # Real subprocess Counter-Case: running design_catalog.py with no args exits 2 without raw Traceback
        no_arg = subprocess.run(
            [sys.executable, str(DESIGN_CATALOG_PATH)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(no_arg.returncode, 2)
        self.assertNotIn("Traceback", no_arg.stderr)
        err_lines = [line for line in no_arg.stderr.strip().splitlines() if line.strip()]
        self.assertLessEqual(len(err_lines), 3, no_arg.stderr)
        for ref in (
            "skills/design-studio/references/toolchain-20-matrix.md",
            "skills/design-studio/references/remotion-video.md",
            "skills/design-studio/references/eval-cases.json",
        ):
            self.assertIn(ref, no_arg.stderr)

        # Positive Case 1: top-level --stats exits 0 with valid JSON
        stats_res = _run_catalog_inproc("--stats")
        self.assertEqual(stats_res.returncode, 0, stats_res.stderr)
        stats_payload = json.loads(stats_res.stdout)
        self.assertEqual(stats_payload["schema"], "design-studio-stats/v1")
        self.assertTrue(stats_payload["ok"])

        # Positive Case 2: top-level -q filter exits 0 with ranked matches
        query_res = _run_catalog_inproc("-q", "filter")
        self.assertEqual(query_res.returncode, 0, query_res.stderr)
        query_payload = json.loads(query_res.stdout)
        self.assertTrue(query_payload["ok"])
        self.assertTrue(query_payload["matches"])

    def test_surface_alias_and_positional_query_positive_and_counter_cases(self) -> None:
        # Positive: --surface ios + positional query on vault-search normalizes to mobile
        vs_res = _run_catalog_inproc("vault-search", "gesture", "--surface", "ios", "--top", "2")
        self.assertEqual(vs_res.returncode, 0, vs_res.stderr)
        vs_data = json.loads(vs_res.stdout)
        self.assertEqual(vs_data["platforms_queried"], ["mobile"])
        self.assertLessEqual(len(vs_data["matches"]), 2)

        # Positive: --surface ios + positional query on search normalizes to mobile
        s_res = _run_catalog_inproc("search", "滑动确认", "--surface", "ios")
        self.assertEqual(s_res.returncode, 0, s_res.stderr)
        s_data = json.loads(s_res.stdout)
        self.assertTrue(s_data["matches"])

        # Positive: --surface ios on classify scopes classified platform to mobile
        cls_res = _run_catalog_inproc("classify", "--text", "glass card layout", "--surface", "ios", "--no-jev")
        self.assertEqual(cls_res.returncode, 0, cls_res.stderr)
        cls_data = json.loads(cls_res.stdout)
        self.assertEqual(cls_data["platform_filter"], "mobile")
        self.assertEqual(cls_data["results"][0]["platforms"], ["mobile"])

        # Positive: --surface video on recommend with --platform macos filters Video/Offline
        rec_res = _run_catalog_inproc("recommend", "--platform", "macos", "--surface", "video")
        self.assertEqual(rec_res.returncode, 0, rec_res.stderr)
        rec_items = json.loads(rec_res.stdout)["recommendations"]
        self.assertTrue(all("Video/Offline" in item["surface_modes"] for item in rec_items))

        # Positive: --surface ios on scaffold-gallery normalizes to mobile
        with tempfile.TemporaryDirectory() as tmp:
            gal_res = _run_catalog_inproc(
                "scaffold-gallery", "--goal", "surface-alias", "--round", "1",
                "--surface", "ios", "--no-blog-mount",
                env=dict(os.environ, HOME=tmp),
            )
            self.assertEqual(gal_res.returncode, 0, gal_res.stderr)
            gal_manifest = json.loads(gal_res.stdout)["manifest"]
            self.assertEqual(gal_manifest["platform"], "mobile")

        # Counter-Cases: invalid --surface and missing search query exit 2 with self-disclosing pointer
        for bad_args in (
            ("vault-search", "--surface", "invalid-surface", "--query", "gesture"),
            ("recommend", "--surface", "invalid-surface"),
            ("search",),
        ):
            with self.subTest(bad_args=bad_args):
                bad_res = _run_catalog_inproc(*bad_args)
                self.assertEqual(bad_res.returncode, 2)
                self.assertNotIn("Traceback", bad_res.stderr)
                self.assertIn("skills/design-studio/references/eval-cases.json", bad_res.stderr)

    def test_l3_stats_inspect_vault_and_ceremonial_helper_entrypoints(self) -> None:
        # Positive: stats and inspect-vault return soft_exit_0 with 2+1+1 creative spectrum facts
        for subcmd in ("stats", "inspect-vault"):
            res = _run_catalog_inproc(subcmd, "--surface", "macos", "--json")
            self.assertEqual(res.returncode, 0, res.stderr)
            payload = json.loads(res.stdout)
            self.assertEqual(payload["schema"], "design-studio-stats/v1")
            self.assertEqual(payload["advisory_mode"], "soft_exit_0")
            self.assertEqual(payload["platform_filter"], "desktop")
            self.assertGreaterEqual(payload["catalog"]["tools_count"], 20)
            self.assertGreaterEqual(payload["eval_cases_count"], 8)
            self.assertTrue(payload["creative_spectrum_2_1_1"]["vs_005_to_008_ready"])
            self.assertEqual(
                payload["creative_spectrum_2_1_1"]["archetypes_present"],
                ["VS-005", "VS-006", "VS-007", "VS-008"],
            )

        # Positive & Counter-Case on gallery_chooser.py, gallery_prompts.py, navigation_demo.py, saber_palette_scaffold.py
        for script_name in ("gallery_chooser.py", "gallery_prompts.py", "navigation_demo.py", "saber_palette_scaffold.py"):
            script_path = DESIGN_STUDIO_DIR / "scripts" / script_name
            mod_name = script_name[:-3]
            with self.subTest(script=script_name):
                pos = subprocess.run(
                    [sys.executable, str(script_path), "--self-check", "--json"],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(pos.returncode, 0, pos.stderr)
                pos_data = json.loads(pos.stdout)
                self.assertTrue(pos_data["ok"])
                self.assertEqual(pos_data["module"], mod_name)

                neg = subprocess.run(
                    [sys.executable, str(script_path), "--unknown-flag"],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(neg.returncode, 2)
                self.assertNotIn("Traceback", neg.stderr)
                self.assertIn("skills/design-studio/references/eval-cases.json", neg.stderr)
                self.assertIn("skills/design-studio/references/toolchain-20-matrix.md", neg.stderr)

    def test_skill_retro_probe_fast_reports_zero_unwired_drawers_and_eight_eval_cases(self) -> None:
        for ref_rel in (
            "references/eval-cases.json",
            "references/remotion-video.md",
            "references/toolchain-20-matrix.md",
        ):
            self.assertTrue(SKILL_RETRO._drawer_linked_in_l0(DESIGN_STUDIO_DIR, ref_rel), ref_rel)
            self.assertTrue(SKILL_RETRO._drawer_linked_in_scripts(DESIGN_STUDIO_DIR, ref_rel), ref_rel)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with (
                mock.patch.object(SKILL_RETRO, "DEFAULT_PROPOSALS_PATH", tmp_path / "proposals.jsonl"),
                mock.patch.object(SKILL_RETRO, "DEFAULT_LOCAL_AIDASH_SKILLS_ROI_PATH", tmp_path / "skills-roi.json"),
                mock.patch.object(SKILL_RETRO, "DEFAULT_WAREHOUSE_DB", tmp_path / "warehouse.db"),
                mock.patch.object(SKILL_RETRO, "DEFAULT_USAGE_JSONL", tmp_path / "usage.jsonl"),
            ):
                probe = SKILL_RETRO.probe_skills(
                    skill="design-studio",
                    skills_root=SKILLS_DIR,
                    handoff_root=tmp_path / "handoff",
                    dev_root=tmp_path,
                    fast=True,
                )
        self.assertTrue(probe["ok"])
        self.assertEqual(len(probe["skills"]), 1)
        entry = probe["skills"][0]
        self.assertEqual(entry["skill"], "design-studio")
        self.assertTrue(entry["budget_ok"])
        self.assertLessEqual(entry["l0_lines"], 80)
        self.assertGreaterEqual(entry["eval_case_count"], 8)
        self.assertEqual(entry["signals"]["l1_unwired_drawers"], 0)

    @staticmethod
    def _write_striped_png(path: Path, rows_rgb: list[tuple[int, int, int]], width: int = 10) -> None:
        import struct
        import zlib

        raw = b"".join(b"\x00" + bytes(rgb) * width for rgb in rows_rgb)

        def _chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

        path.write_bytes(
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, len(rows_rgb), 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw))
            + _chunk(b"IEND", b"")
        )

    def test_saber_60_30_10_measured_palette_roles_and_soft_advisory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1) Balanced 60:30:10 PNG: 6 rows warm paper (#F8F4EC), 3 rows dark ink (#242820), 1 row terracotta (#C84C30)
            balanced_png = tmp_path / "balanced.png"
            self._write_striped_png(
                balanced_png,
                [(0xF8, 0xF4, 0xEC)] * 6 + [(0x24, 0x28, 0x20)] * 3 + [(0xC8, 0x4C, 0x30)] * 1,
            )
            bal_res = _run_catalog_inproc(
                "vault-ingest",
                "--text", "Warm museum exhibition paper card with terracotta focal seal",
                "--image", str(balanced_png),
                "--measure-palette",
                "--no-jev",
                "--dry-run",
            )
            self.assertEqual(bal_res.returncode, 0, bal_res.stderr)
            bal = json.loads(bal_res.stdout)
            self.assertEqual(bal["measured_ratio"], "60:30:10")
            self.assertEqual(bal["advisories"], [])
            self.assertEqual(bal["palette_roles"]["canvas"]["hex"], "#F8F4EC")
            self.assertEqual(bal["palette_roles"]["canvas"]["pct"], 60.0)
            self.assertEqual(bal["palette_roles"]["structure"]["hex"], "#242820")
            self.assertEqual(bal["palette_roles"]["structure"]["pct"], 30.0)
            self.assertEqual(bal["palette_roles"]["single_accent"]["hex"], "#C84C30")
            self.assertEqual(bal["palette_roles"]["single_accent"]["pct"], 10.0)
            self.assertGreaterEqual(bal["palette_roles"]["single_accent"]["contrast_vs_canvas"], 3.0)
            # Backward-compatible measured_palette items retain hex + pct while adding role + ratio
            by_role = {sw["role"]: sw for sw in bal["measured_palette"]}
            self.assertEqual(set(by_role), {"canvas", "structure", "single_accent"})
            self.assertEqual(by_role["canvas"]["pct"], 60.0)
            self.assertEqual(bal["created_cards"][0]["measured_ratio"], "60:30:10")
            self.assertIn("single_accent", bal["created_cards"][0]["palette_roles"])

            # 2) Skewed 70:25:5 PNG (20 rows: 14 canvas, 5 structure, 1 accent) -> exit 0 + soft_advisory_exit_0
            skewed_png = tmp_path / "skewed_70_25_5.png"
            self._write_striped_png(
                skewed_png,
                [(0xF8, 0xF4, 0xEC)] * 14 + [(0x24, 0x28, 0x20)] * 5 + [(0xC8, 0x4C, 0x30)] * 1,
            )
            skew_res = _run_catalog_inproc(
                "vault-ingest",
                "--text", "Over-quiet zine spread with tiny stamp",
                "--measure-palette", str(skewed_png),
                "--no-jev",
                "--dry-run",
            )
            self.assertEqual(skew_res.returncode, 0, skew_res.stderr)
            skew = json.loads(skew_res.stdout)
            self.assertEqual(skew["measured_ratio"], "70:25:5")
            self.assertTrue(skew["advisories"])
            self.assertTrue(all(a["tier"] == "soft_advisory_exit_0" for a in skew["advisories"]))
            self.assertTrue(any(a["code"] == "palette-ratio-deviation" for a in skew["advisories"]))

            # 3) Excessive accent area (50:20:30) + low-contrast pastel accent edge cases
            loud_analysis = DESIGN_CATALOG.SABER.classify_palette_roles(
                [{"hex": "#FAF7F2", "pct": 50.0}, {"hex": "#C84C30", "pct": 30.0}, {"hex": "#242820", "pct": 20.0}]
            )
            loud_codes = {a["code"] for a in loud_analysis["advisories"]}
            self.assertIn("palette-excessive-accent-area", loud_codes)
            low_contrast = DESIGN_CATALOG.SABER.classify_palette_roles(
                [{"hex": "#FAF7F2", "pct": 60.0}, {"hex": "#242820", "pct": 30.0}, {"hex": "#F0E0D0", "pct": 10.0}]
            )
            self.assertIn("palette-low-accent-contrast", {a["code"] for a in low_contrast["advisories"]})

    def test_cross_domain_ref_role_ingest_vault_search_and_rag_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault_dir = Path(tmp) / "vault"
            vault_dir.mkdir(parents=True)
            for name, plat in (("desktop-macos.json", "desktop"), ("mobile-ios.json", "mobile"), ("web.json", "web")):
                (vault_dir / name).write_text(
                    json.dumps({"schema": "design-vault-platform/v2", "platform": plat, "tools": [], "inspirations": []}),
                    encoding="utf-8",
                )

            # Ingest physical book cover as Ref A (composition) and museum ceramic glaze as Ref B (surface_color)
            taxonomy_copy = Path(tmp) / "taxonomy-v2.json"
            taxonomy_copy.write_bytes((DESIGN_STUDIO_DIR / "scripts" / "data" / "taxonomy-v2.json").read_bytes())
            ing_a = _run_catalog_inproc(
                "vault-ingest",
                "--text", "Penguin modern classics book cover asymmetric typographic grid layout",
                "--ref-role", "composition",
                "--no-jev",
                "--taxonomy", str(taxonomy_copy),
                "--vault-dir", str(vault_dir),
            )
            self.assertEqual(ing_a.returncode, 0, ing_a.stderr)
            data_a = json.loads(ing_a.stdout)
            self.assertEqual(data_a["ref_role"], "composition")
            self.assertEqual(data_a["ref_slot"], "Ref A")
            self.assertEqual(data_a["created_cards"][0]["ref_role"], "composition")
            self.assertEqual(data_a["created_cards"][0]["ref_slot"], "Ref A")

            ing_b = _run_catalog_inproc(
                "vault-ingest",
                "--text", "Museum celadon catalogue warm mineral glaze paper color palette #FAF7F2 #2D4A43",
                "--ref-role", "surface_color",
                "--no-jev",
                "--taxonomy", str(taxonomy_copy),
                "--vault-dir", str(vault_dir),
            )
            self.assertEqual(ing_b.returncode, 0, ing_b.stderr)
            data_b = json.loads(ing_b.stdout)
            self.assertEqual(data_b["ref_role"], "surface_color")
            self.assertEqual(data_b["ref_slot"], "Ref B")
            self.assertEqual(data_b["created_cards"][0]["ref_role"], "surface_color")

            # Filter via vault-search --ref-role
            vs_comp = _run_catalog_inproc(
                "vault-search", "--query", "Penguin", "--ref-role", "composition", "--vault-dir", str(vault_dir)
            )
            self.assertEqual(vs_comp.returncode, 0, vs_comp.stderr)
            vs_payload = json.loads(vs_comp.stdout)
            self.assertEqual(vs_payload["ref_role_filter"], "composition")
            self.assertTrue(vs_payload["matches"])
            self.assertTrue(all(m["ref_role"] == "composition" and m["ref_slot"] == "Ref A" for m in vs_payload["matches"]))

            # Filter & expose via Hybrid RAG --rag-query --ref-role surface_color
            rag_surf = _run_catalog_inproc(
                "--rag-query", "celadon glaze #FAF7F2", "--ref-role", "surface_color", "--vault-dir", str(vault_dir), "--json"
            )
            self.assertEqual(rag_surf.returncode, 0, rag_surf.stderr)
            rag_payload = json.loads(rag_surf.stdout)
            self.assertEqual(rag_payload["ref_role_filter"], "surface_color")
            self.assertGreaterEqual(rag_payload["hit_count"], 1)
            self.assertTrue(
                all(h["ref_role"] == "surface_color" and h["ref_slot"] == "Ref B" for h in rag_payload["hits"])
            )

            # Invalid --ref-role exits 2 cleanly
            bad_role = _run_catalog_inproc(
                "vault-ingest", "--text", "Zine", "--ref-role", "competitor_clone", "--no-jev", "--dry-run"
            )
            self.assertEqual(bad_role.returncode, 2)
            self.assertIn("expected --ref-role", bad_role.stderr)

    def test_layer1_html_explore_scaffolds_single_file_2_1_1_prototypes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, HOME=tmp)
            res = _run_catalog_inproc(
                "scaffold-gallery",
                "--platform", "html-explore",
                "--goal", "saber-funnel-l1",
                "--no-blog-mount",
                env=env,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            payload = json.loads(res.stdout)
            gallery = Path(payload["gallery"])
            manifest = payload["manifest"]

            self.assertEqual(manifest["round"], 1)
            self.assertEqual(manifest["platform"], "web")
            self.assertEqual(manifest["requested_platform"], "html-explore")
            self.assertEqual(manifest["funnel_layer"], "layer1-html-explore")
            self.assertEqual(manifest["quota_formula"], "2+1+1")
            self.assertTrue(manifest["single_file_html"])
            self.assertTrue(manifest["threejs_ready"])
            self.assertEqual([v["id"] for v in manifest["variants"]], ["v01", "v02", "v03", "v04"])
            self.assertEqual(
                [v["quota_role"] for v in manifest["variants"]],
                ["persona", "persona", "cross_domain_pollination", "wildcard"],
            )

            for vid in ("v01", "v02", "v03", "v04"):
                html = (gallery / f"{vid}.html").read_text(encoding="utf-8")
                self.assertNotIn('<link rel="stylesheet" href="tokens.css">', html)
                self.assertNotIn('<link rel="stylesheet" href="screen.css">', html)
                self.assertIn("<style>", html)
                self.assertIn('id="three-explore-stage"', html)
                self.assertIn('data-threejs-ready="true"', html)
                self.assertIn("__LAYER1_HTML_EXPLORE__", html)
            self.assertTrue((gallery / "index.html").is_file())


if __name__ == "__main__":
    unittest.main()
