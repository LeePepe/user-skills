#!/usr/bin/env python3
"""Positive and counter-case replays for the modular my-designer verifier."""
from __future__ import annotations

import argparse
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
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
VERIFY = REPO_ROOT / "skills/my-designer/scripts/verify_design_cases.py"
EVIDENCE = REPO_ROOT / "skills/my-designer/scripts/design_evidence.py"
DESIGN_STUDIO_VERIFY = REPO_ROOT / "skills/design-studio/scripts/verify_design_cases.py"
CORE = VERIFY.parent / "design_cases_core"


def _load_gate():
    spec = importlib.util.spec_from_file_location("my_designer_retro_gate", VERIFY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run_with(path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(path), *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return _run_with(VERIFY, *args)


def _json_result(result: subprocess.CompletedProcess[str]) -> dict:
    return json.loads(result.stdout)


def _png(path: Path) -> None:
    width, height = 100, 100
    raw = b"".join(b"\x00" + (b"\x00\x00\x00\xff" if row < 80 else b"\xff\xff\xff\xff") * width for row in range(height))
    def chunk(kind: bytes, payload: bytes) -> bytes:
        import binascii
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", binascii.crc32(kind + payload) & 0xffffffff)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _vision_png(path: Path) -> None:
    width, height = 390, 844
    raw = b"".join(b"\x00" + b"\xdc\xdc\xdc\xff" * width for _ in range(height))
    def chunk(kind: bytes, payload: bytes) -> bytes:
        import binascii
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", binascii.crc32(kind + payload) & 0xffffffff)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class MyDesignerRetroTests(unittest.TestCase):
    def test_facade_budget_runtime_symlinks_and_callable_patch_state(self) -> None:
        self.assertLessEqual(len(VERIFY.read_text(encoding="utf-8").splitlines()), 220)
        for path in CORE.glob("*.py"):
            self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), 750, path)
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"base64\.b64decode|zlib\.decompress|exec\(compile")
        self.assertEqual((VERIFY.parent / "skill_runtime").readlink(), Path("../../skill-contract/scripts/skill_runtime"))
        self.assertTrue(DESIGN_STUDIO_VERIFY.is_symlink())
        gate = _load_gate()
        self.assertIs(gate.SF_DATALESS, gate.RUNTIME_SF_DATALESS)
        self.assertTrue(callable(gate.redact_payload))
        with mock.patch.object(gate, "command_route", return_value=7):
            self.assertEqual(gate.main(["route", "--platform", "mobile"]), 7)
        original_root = gate._BASE_VALUES["ROOT"]
        with tempfile.TemporaryDirectory() as tmp:
            patched_root = Path(tmp)
            args = argparse.Namespace(cases_file=str(gate.DEFAULT_CASES), taxonomy=str(gate.DEFAULT_TAXONOMY))
            with mock.patch.object(gate, "ROOT", patched_root):
                with contextlib.redirect_stdout(io.StringIO()):
                    gate.command_flow_map(args)
                self.assertIs(gate.route.ROOT, patched_root)
            with contextlib.redirect_stdout(io.StringIO()):
                gate.command_flow_map(args)
        self.assertIs(gate.ROOT, original_root)
        self.assertIs(gate.route.ROOT, original_root)

    def test_design_studio_symlink_executes_same_json_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spec = Path(tmp) / "handoff.md"
            spec.write_text("Desktop NavigationSplitView; mobile NavigationStack. States empty/loading/error.\nDeprecated Test Clauses: N/A\n", encoding="utf-8")
            for args in (("flow-map",), ("--route", "--platform", "mobile"), ("--audit-spec", str(spec))):
                left, right = _run_with(VERIFY, *args), _run_with(DESIGN_STUDIO_VERIFY, *args)
                self.assertEqual(left.returncode, right.returncode, args)
                self.assertEqual(_json_result(left), _json_result(right), args)

    def test_flow_map_flag_parity_through_both_entry_paths(self) -> None:
        expected = _run("flow-map")
        self.assertEqual(expected.returncode, 0, expected.stderr)
        for entry in (VERIFY, DESIGN_STUDIO_VERIFY):
            for command in ("flow-map", "--flow-map"):
                with self.subTest(entry=entry, command=command):
                    result = _run_with(entry, command)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(_json_result(result), _json_result(expected))

    def test_all_interactivity_and_whitespace_targets_are_validated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty = root / "empty"
            empty.mkdir()
            (empty / "unrelated.txt").write_text("not a Swift source or PNG", encoding="utf-8")
            for command, suffix in (("check-section-interactivity", ".swift"), ("check-whitespace-ratio", ".png")):
                good = root / f"good{suffix}"
                if suffix == ".swift":
                    good.write_text('struct Good: View { @State var on = false; var body: some View { Toggle("On", isOn: $on) } }', encoding="utf-8")
                else:
                    _png(good)
                for invalid in (root / f"missing{suffix}", empty):
                    for selector in (command, f"--{command}"):
                        for targets in ((str(invalid), str(good)), ("--path", str(invalid), "--path", str(good)), ("--dir", str(invalid), "--dir", str(good))):
                            with self.subTest(selector=selector, invalid=invalid, targets=targets):
                                result = _run(selector, *targets)
                                self.assertEqual(result.returncode, 1, result.stderr)
                                payload = _json_result(result)
                                self.assertFalse(payload["ok"])
                                self.assertIn(str(invalid), " ".join(payload["errors"]))
                                records = payload["views"] if suffix == ".swift" else payload["metrics"]
                                self.assertIn(str(good), {record["file"] for record in records})
                missing = root / f"missing{suffix}"
                result = _run(f"--{command}", "--path", str(missing), "--dir", str(empty), str(good))
                self.assertEqual(result.returncode, 1, result.stderr)
                errors = " ".join(_json_result(result)["errors"])
                self.assertIn(str(missing), errors)
                self.assertIn(str(empty), errors)

    def test_i3_output_cap_and_ev020_adversarial_twin(self) -> None:
        route = _run("route", "--platform", "mobile", "--dimensions", "hierarchy,density,motion", "--persona", "default")
        self.assertEqual(route.returncode, 0, route.stderr)
        self.assertLessEqual(len(route.stdout.encode("utf-8")), 16000)
        route_payload = _json_result(route)
        self.assertTrue(route_payload["ok"])
        self.assertEqual(
            set(route_payload),
            {"ok", "platform", "dimensions", "container", "persona", "baseline_mode", "three_tier_spectrum",
             "external_skill_sources", "progressive_disclosure", "plan_a_lenses", "plan_c_active_cases"},
        )

        inspected = _run("inspect-json", "skills/my-designer/references/eval-cases.json")
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        self.assertLessEqual(len(inspected.stdout.encode("utf-8")), 16000)
        inspected_payload = _json_result(inspected)
        self.assertEqual(set(inspected_payload), {"ok", "mode", "artifact_kind", "summary"})
        self.assertEqual(inspected_payload["summary"]["active_case_count"], 15)

        cases = json.loads((REPO_ROOT / "skills/my-designer/references/eval-cases.json").read_text(encoding="utf-8"))
        ev020 = next(case for case in cases["active_cases"] if case["id"] == "EV-020")
        good = _run("audit-code", "--platform", "mobile", "--snippet", ev020["good_snippet"])
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertIn("ContentView", ev020["good_snippet"])
        self.assertIn("contentview", ev020["good_snippet"].lower())
        self.assertGreater(len(ev020["good_snippet"]), 60)
        self.assertNotIn(".designTheme(", ev020["good_snippet"])
        self.assertNotIn("Theme(isDark:", ev020["good_snippet"])
        bad = _run("audit-code", "--platform", "mobile", "--snippet", ev020["bad_snippet"])
        self.assertNotEqual(bad.returncode, 0)
        self.assertRegex(bad.stdout, r"DC-020|UI_CUSTOM_THEME_PLUMBING")

        full = _run("route", "--platform", "mobile", "--dimensions", "hierarchy,density,motion", "--persona", "default", "--full")
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertGreater(len(full.stdout.encode("utf-8")), 16000)

    def test_vision_and_geometry_default_caps_with_full_counter_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_dir = root / "screens"
            image_dir.mkdir()
            source = root / "source.png"
            _vision_png(source)
            for index in range(180):
                (image_dir / f"screen-{index:03}.png").hardlink_to(source)
            response = root / "response.json"
            response.write_text(json.dumps({"pass": True, "defects": []}), encoding="utf-8")
            receipt = root / "report.json"
            capped = _run("vision-audit", "--dir", str(image_dir), "--platform", "ios", "--out", str(receipt), "--mock-response", str(response))
            self.assertEqual(capped.returncode, 0, capped.stderr)
            capped_payload = _json_result(capped)
            self.assertLessEqual(len(capped.stdout.encode("utf-8")), 16000)
            self.assertEqual(capped_payload["checked_count"], 180)
            self.assertTrue(capped_payload["truncated"])
            self.assertLess(capped_payload["omitted_results_count"], 180)
            self.assertEqual(len(json.loads(receipt.read_text(encoding="utf-8"))["results"]), 180)

            expanded = _run("vision-audit", "--dir", str(image_dir), "--platform", "ios", "--mock-response", str(response), "--full")
            self.assertEqual(expanded.returncode, 0, expanded.stderr)
            expanded_payload = _json_result(expanded)
            self.assertGreater(len(expanded.stdout.encode("utf-8")), 16000)
            self.assertEqual(len(expanded_payload["results"]), 180)
            self.assertNotIn("truncated", expanded_payload)

            overlapping = root / "overlapping.json"
            overlapping.write_text(json.dumps({
                "nodes": [{"id": f"node-{index}", "role": "text", "text": f"Node {index}",
                           "frame": {"x": 0, "y": 0, "width": 20, "height": 20}}
                          for index in range(401)]
            }), encoding="utf-8")
            geometry = _run_with(EVIDENCE, "--audit-geometry", str(overlapping))
            self.assertEqual(geometry.returncode, 1)
            geometry_payload = json.loads(geometry.stdout)
            self.assertLessEqual(len(geometry.stdout.encode("utf-8")), 16000)
            self.assertFalse(geometry_payload["ok"])
            self.assertIn("GEOM_SIBLING_OVERLAP", geometry_payload["errors"])
            self.assertTrue(geometry_payload["truncated"])
            self.assertLess(geometry_payload["omitted_details_count"], geometry_payload["total_details_count"])
            self.assertLessEqual(len([line for line in geometry.stderr.splitlines() if line.strip()]), 3)

            expanded_geometry = _run_with(EVIDENCE, "--audit-geometry", str(overlapping), "--full")
            self.assertEqual(expanded_geometry.returncode, 1)
            expanded_geometry_payload = json.loads(expanded_geometry.stdout)
            self.assertGreater(len(expanded_geometry.stdout.encode("utf-8")), 16000)
            self.assertEqual(len(expanded_geometry_payload["details"]), 401 * 400 // 2)
            self.assertNotIn("truncated", expanded_geometry_payload)

            clean = root / "clean.json"
            clean.write_text(json.dumps({
                "nodes": [{"id": f"clean-{index}", "role": "text", "text": "Clean",
                           "frame": {"x": index * 30, "y": 0, "width": 20, "height": 20}}
                          for index in range(4)]
            }), encoding="utf-8")
            clean_result = _run_with(EVIDENCE, "--audit-geometry", str(clean))
            self.assertEqual(clean_result.returncode, 0, clean_result.stderr)
            self.assertTrue(json.loads(clean_result.stdout)["ok"])

    def test_hygiene_and_preview_occlusion_replay(self) -> None:
        hygiene = subprocess.run(
            [sys.executable, "skills/skill-contract/scripts/skill_contract.py", "hygiene-facts",
             "--skill", "my-designer", "--json"],
            cwd=REPO_ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(hygiene.returncode, 0, hygiene.stderr)
        hygiene_payload = json.loads(hygiene.stdout)
        advisories = hygiene_payload.get("advisories", hygiene_payload.get("findings", []))
        self.assertEqual(sum("ast-namespace-pollution" in str(item) for item in advisories), 0)
        self.assertEqual(sum("vacuous-good-snippet" in str(item) for item in advisories), 0)

        preview = _run(
            "audit-code", "--platform", "mobile", "--snippet",
            'struct ContentView: View { var body: some View { Text("Ready") } }\n'
            '#Preview { GeometryReader { proxy in Text("Preview").frame(width: 40, height: 40).clipped() } }',
        )
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(_json_result(preview)["findings"], [])

    def test_inspect_worktrees_and_summary_counter_cases(self) -> None:
        for args in (("inspect-worktrees", "--summary"), ("--inspect-worktrees", "--summary")):
            inspected = _run(*args)
            self.assertEqual(inspected.returncode, 0, inspected.stderr)
            payload = _json_result(inspected)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["gate_tier"], "soft_advisory_exit_0")
            self.assertGreaterEqual(payload["worktree_count"], 1)
            self.assertTrue(payload["worktrees"][0]["path"])
            self.assertIn("skills/my-designer/references/routing-index.md", payload["reference_drawer"])

        invalid = _run("inspect-worktrees", str(REPO_ROOT / "missing-worktree"))
        self.assertEqual(invalid.returncode, 1)
        invalid_payload = _json_result(invalid)
        self.assertIn("skills/my-designer/references/routing-index.md", invalid_payload["reference_drawer"])
        self.assertLessEqual(len([line for line in invalid.stderr.splitlines() if line.strip()]), 3)

        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "tail.png"
            _png(image)
            compact = _run("check-whitespace-ratio", "--persona", "compact", str(image))
            default = _run("check-whitespace-ratio", str(image))
            self.assertEqual(compact.returncode, 0, compact.stderr)
            self.assertEqual(default.returncode, 0, default.stderr)
            self.assertEqual(_json_result(compact)["max_dead_space_ratio"], 0.25)
            self.assertEqual(_json_result(default)["max_dead_space_ratio"], 0.40)

        with tempfile.TemporaryDirectory() as tmp:
            summary_image = Path(tmp) / "summary.png"
            _png(summary_image)
            for args in (("--summary", "flow-map"), ("check-whitespace-ratio", "--summary", str(summary_image))):
                result = _run(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertLessEqual(len(result.stdout.encode("utf-8")), 20000)
                self.assertTrue(_json_result(result)["ok"])

    def test_flag_form_positional_lists_and_mixed_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for command, suffix in (("check-section-interactivity", ".swift"), ("check-whitespace-ratio", ".png")):
                paths = [root / f"{name}{suffix}" for name in ("One", "Two", "Three")]
                for index, path in enumerate(paths):
                    if suffix == ".swift":
                        path.write_text(f'struct Good{index}: View {{ @State var on = false; var body: some View {{ Toggle("On", isOn: $on) }} }}', encoding="utf-8")
                    else:
                        _png(path)
                first, second, third = map(str, paths)
                options = ("--persona", "compact") if suffix == ".png" else ()
                cases = (
                    (f"--{command}", *options, first, second),
                    (f"--{command}", first, *options, second),
                    (f"--{command}", first, "--path", second, *options, third),
                    ("--dir", first, f"--{command}", *options, second, "--path", third),
                )
                for args in cases:
                    with self.subTest(args=args):
                        result = _run(*args)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        payload = _json_result(result)
                        self.assertTrue(payload["ok"])
                        records = payload["views"] if suffix == ".swift" else payload["metrics"]
                        self.assertEqual({record["file"] for record in records}, {path for path in (first, second, third) if path in args})
                missing = str(root / f"missing{suffix}")
                result = _run(f"--{command}", *options, missing, second)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertFalse(_json_result(result)["ok"])
                self.assertIn(missing, " ".join(_json_result(result)["errors"]))
                if suffix == ".swift":
                    paths[0].write_text('struct Bad: View { var body: some View { RoundedRectangle(cornerRadius: 8).fill(.blue) } }', encoding="utf-8")
                else:
                    paths[0].write_bytes(b"not a PNG")
                result = _run(f"--{command}", *options, first, second)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertFalse(_json_result(result)["ok"])
                self.assertIn(paths[0].name, " ".join(_json_result(result)["errors"]))
            snippet = (root / "Two.swift").read_text(encoding="utf-8")
            missing = str(root / "missing.swift")
            for command in ("check-section-interactivity", "--check-section-interactivity"):
                for labels in ((), ("<snippet>",)):
                    result = _run(command, *labels, "--snippet", snippet)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(_json_result(result)["ok"])
                result = _run(command, "<snippet>", "--snippet", snippet, "--path", missing)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(missing, " ".join(_json_result(result)["errors"]))

    def test_deprecated_test_clauses_require_scoped_concrete_evidence(self) -> None:
        prefix = "Desktop NavigationSplitView; mobile NavigationStack.\nStates: empty, loading, error.\n"
        for clause in (
            "## Deprecated Test Clauses\n## Analytics\nN/A\n",
            "Deprecated Test Clauses: tests TBD\n",
            "Deprecated Test Clauses:\nAnalytics: N/A\n",
            "- Obsolete Test Manifest:\nAnalytics: N/A\n",
            "## Obsolete Test Manifest\n  ### Analytics\nN/A\n",
        ):
            with self.subTest(clause=clause):
                self._assert_gap(prefix + clause, "SPEC_GAP_DEPRECATED_TEST_CLAUSES")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "spec.md"
            for clause in (
                "Deprecated Test Clauses: N/A",
                "## Obsolete Test Manifest\n- LegacyTests.swift:42",
                "- Obsolete Test Manifest: test_removeLegacy",
                "Deprecated Test Clauses: testLegacyNavigation",
                "## Deprecated Test Clauses\n- N/A (greenfield)",
                "Deprecated Test Clauses: `assertLegacyCount`",
                "Deprecated Test Clauses: legacy_spec.ts",
                "Deprecated Test Clauses: no deprecated tests",
                "Deprecated Test Clauses: none",
            ):
                with self.subTest(clause=clause):
                    path.write_text(prefix + clause, encoding="utf-8")
                    result = _run("audit-spec", "--strict-spec-gaps", str(path))
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    self.assertEqual(_json_result(result)["spec_gap_warnings"], [])

    def test_dual_forms_and_accumulating_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            swift = root / "View.swift"
            swift.write_text("import SwiftUI\nstruct ViewA: View { @State var on = false; var body: some View { Toggle(\"On\", isOn: $on) } }\n", encoding="utf-8")
            image = root / "screen.png"
            _png(image)
            for args in (("audit-code", "--platform", "mobile", "--dir", str(root)), ("--audit-code", str(swift))):
                result = _run(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
            for args in (("check-section-interactivity", "--dir", str(root)), ("--check-section-interactivity", str(swift))):
                self.assertEqual(_run(*args).returncode, 0)
            for args in (("check-whitespace-ratio", "--dir", str(root)), ("--check-whitespace-ratio", "--path", str(image))):
                self.assertEqual(_run(*args).returncode, 0)
            for command in ("audit-code", "audit-swift", "check-code", "audit"):
                auxiliary = _run(command, "--platform", "mobile", str(swift), "--check-whitespace-ratio", str(image))
                self.assertEqual(auxiliary.returncode, 0, auxiliary.stderr)
                self.assertTrue(_json_result(auxiliary)["ok"])
            artifact = root / "artifact.json"
            artifact.write_text('{"ok": true}', encoding="utf-8")
            for args in (("inspect-json", "--path", str(artifact)), ("--inspect-json", "--path", str(artifact))):
                self.assertEqual(_run(*args).returncode, 0)
            missing = root / "missing.md"
            repeated = _run("--audit-spec", "--path", str(missing), "--path", str(artifact))
            self.assertEqual(repeated.returncode, 1)
            self.assertIn(str(missing), " ".join(_json_result(repeated).get("errors", [])))
            d1, d2 = root / "d1", root / "d2"
            d1.mkdir()
            s1 = d1 / "good.swift"
            s2 = root / "good2.swift"
            s1.write_text("struct Good: View { @State var value = false; var body: some View { Toggle(\"x\", isOn: $value) } }", encoding="utf-8")
            s2.write_text("struct Good2: View { @State var value = true; var body: some View { Toggle(\"y\", isOn: $value) } }", encoding="utf-8")
            sub_two = _run("audit-code", "--platform", "mobile", str(s1), str(s2))
            flag_two = _run("--audit-code", "--platform", "mobile", str(s1), str(s2))
            straddle_two = _run("--audit-code", str(s1), "--platform", "mobile", str(s2))
            self.assertEqual(sub_two.returncode, 0, sub_two.stderr)
            self.assertEqual(flag_two.returncode, 0, flag_two.stderr)
            self.assertEqual(straddle_two.returncode, 0, straddle_two.stderr)
            self.assertEqual(_json_result(flag_two), _json_result(sub_two))
            self.assertEqual(_json_result(straddle_two), _json_result(sub_two))
            bad_first = _run("--audit-code", "--platform", "mobile", str(root / "missing.swift"), str(s2))
            self.assertNotEqual(bad_first.returncode, 0)
            self.assertIn("missing.swift", " ".join(_json_result(bad_first).get("code_errors", [])))
            code = _run("--audit-code", "--platform", "mobile", "--dir", str(d1), str(d2))
            self.assertNotEqual(code.returncode, 0)
            self.assertIn(str(d2), " ".join(_json_result(code).get("code_errors", [])))

    def test_invalid_usage_is_short_and_self_disclosing(self) -> None:
        for args in ((), ("audit-code",), ("audit-spec",), ("--unknown",), ("lookup-defect",), ("--lookup-defect",), ("lookup-defect", "--query", ""), ("lookup-defect", ""), ("--lookup-defect", "")):
            result = _run(*args)
            self.assertEqual(result.returncode, 2, args)
            lines = [line for line in result.stderr.splitlines() if line.strip()]
            self.assertLessEqual(len(lines), 3, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertIn("skills/my-designer/references/routing-index.md", result.stderr)

    def _assert_gap(self, content: str, code: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "spec.md"
            path.write_text(content, encoding="utf-8")
            soft = _run("audit-spec", str(path))
            self.assertEqual(soft.returncode, 0, soft.stderr)
            payload = _json_result(soft)
            self.assertEqual({warning["code"] for warning in payload["spec_gap_warnings"]}, {code})
            for args in (("--strict-spec-gaps", "audit-spec", str(path)), ("audit-spec", "--strict-spec-gaps", str(path))):
                strict = _run(*args)
                self.assertEqual(strict.returncode, 1, strict.stderr)
                self.assertFalse(_json_result(strict)["ok"])

    def test_spec_gap_detectors_are_isolated_and_scoped(self) -> None:
        states = "States: empty, loading, error, success, retry."
        nav = "Desktop NavigationSplitView; mobile NavigationStack."
        dep = "Deprecated Test Clauses: N/A."
        self._assert_gap(f"{states}\n{dep}\n", "SPEC_GAP_PLATFORM_NAVIGATION_DIVERGENCE")
        self._assert_gap(f"{nav}\n{dep}\n", "SPEC_GAP_STATE_COVERAGE")
        self._assert_gap(f"{nav}\n{states}\nAnalytics: N/A\n", "SPEC_GAP_DEPRECATED_TEST_CLAUSES")
        cases = {
            "web": "platform: web\ncontainer: semantic viewport\n" + states + "\n" + dep,
            "scoped-na": "Navigation: N/A\n" + states + "\n" + dep,
            "complete": nav + "\n" + states + "\n" + dep,
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, content in cases.items():
                path = Path(tmp) / f"{name}.md"
                path.write_text(content, encoding="utf-8")
                result = _run("audit-spec", "--strict-spec-gaps", str(path))
                self.assertEqual(result.returncode, 0, (name, result.stderr))
                self.assertEqual(_json_result(result)["spec_gap_warnings"], [])

    def test_facade_in_process_main_preserves_json_contract(self) -> None:
        gate = _load_gate()
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            result = gate.main(["route", "--platform", "ios", "--dimensions", "layout-navigation"])
        self.assertEqual(result, 0, errors.getvalue())
        self.assertEqual(json.loads(output.getvalue())["platform"], "mobile")


if __name__ == "__main__":
    unittest.main()
