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


    def test_saber_9row_recipe_6dim_dual_track_8symptom_menu_and_3layer_funnel(self) -> None:
        # 1. Route & Flow-Map expose 9-Row Recipe + 3-Layer Progressive Prototype Funnel + --skip-layer2-native-demo
        route_default = _run("route", "--platform", "mobile", "--persona", "default", "--full")
        self.assertEqual(route_default.returncode, 0, route_default.stderr)
        route_payload = _json_result(route_default)
        t3 = route_payload["three_tier_spectrum"]["tier_3_exploration_quota"]
        recipe = t3["saber_nine_row_recipe"]
        self.assertEqual(
            recipe["rows"],
            ["WHAT", "STYLE", "LAYOUT", "TYPE", "COLOR", "SURFACE", "MOTION", "INTERACTION", "CONSTRAINTS"],
        )
        self.assertIn("Ref A", recipe["ref_ab_conflict_check"]["ref_a"])
        self.assertIn("Preserve", recipe["preserve_contract"])
        self.assertIn("Expose -> Tune -> Save -> Lock in", recipe["in_app_tunable_tokens"])
        funnel_default = t3["three_layer_prototype_funnel"]
        self.assertFalse(funnel_default["skip_layer2_native_demo"])
        self.assertEqual(funnel_default["layers"]["layer_2_ios_native_preview"]["status"], "required")

        route_skip = _run("route", "--platform", "mobile", "--skip-layer2-native-demo", "--full")
        self.assertEqual(route_skip.returncode, 0, route_skip.stderr)
        funnel_skip = _json_result(route_skip)["three_tier_spectrum"]["tier_3_exploration_quota"]["three_layer_prototype_funnel"]
        self.assertTrue(funnel_skip["skip_layer2_native_demo"])
        self.assertEqual(funnel_skip["layers"]["layer_2_ios_native_preview"]["status"], "bypassed")

        fmap_skip = _run("flow-map", "--skip-layer2-native-demo")
        self.assertEqual(fmap_skip.returncode, 0, fmap_skip.stderr)
        self.assertTrue(_json_result(fmap_skip)["entry_b_design"]["three_layer_prototype_funnel"]["skip_layer2_native_demo"])

        # 2. 8-Symptom Diagnostic Menu via lookup-defect / --lookup-defect
        symptoms = {
            "generic": "SYMPTOM-GENERIC",
            "cluttered": "SYMPTOM-CLUTTERED",
            "boring": "SYMPTOM-BORING",
            "cheap": "SYMPTOM-CHEAP",
            "too slow": "SYMPTOM-TOO-SLOW",
            "chaotic motion": "SYMPTOM-CHAOTIC-MOTION",
            "hard to read": "SYMPTOM-HARD-TO-READ",
            "bad on phone": "SYMPTOM-BAD-ON-PHONE",
        }
        for query, expected_id in symptoms.items():
            with self.subTest(symptom=query):
                res = _run("--lookup-defect", query)
                self.assertEqual(res.returncode, 0, res.stderr)
                payload = _json_result(res)
                self.assertGreaterEqual(payload["count"], 1)
                top = payload["matches"][0]
                self.assertEqual(top["id"], expected_id)
                self.assertTrue(top.get("single_variable_lever"))
                self.assertIn("Change one variable:", top.get("fix_rule", ""))

        # 3. 6-Dimension Dual-Track Verification (Hard Structural Gate vs Soft Ratio Advisory)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Case A: Valid Saber 9-Row spec with Soft Ratio Advisories and populated In-App Tunable Tokens table -> exits 0 with soft_advisory_exit_0
            soft_only_spec = root / "saber-soft.md"
            soft_only_spec.write_text(
                "# Design Spec · Saber 9-Row Recipe\n"
                "Desktop NavigationSplitView; mobile NavigationStack.\n"
                "States: empty, loading, error.\n"
                "Deprecated Test Clauses: N/A.\n"
                "- **WHAT**: Single primary P0 readiness verdict per viewport.\n"
                "- **STYLE**: Swiss Editorial Grid. Ref A: Braun ET66 calculator (composition); Ref B: Kinfolk print issue (surface/color). Conflict check: Ref B warm paper tint never overrides Ref A grid geometry. Also compared against a direct competitor app.\n"
                "- **LAYOUT**: 12pt grid rhythm and single-column mobile stack.\n"
                "- **TYPE**: Headline / Body / Label hierarchy with zero truncation and zero AABB overlap. Type scale: 1.33, measure 82ch, line-height: 1.75.\n"
                "- **COLOR**: Canvas / Structure / Single Accent roles with WCAG AA (>=4.5:1 body, >=3:1 large text). Measured ratio 70:25:5.\n"
                "- **SURFACE**: Solid content cards (Z=0), functional-only Liquid Glass bar.\n"
                "- **MOTION**: Spring pose change on expand with prefers-reduced-motion fallback; micro timing: 260ms, reveal timing: 820ms, stagger timing: 110ms, 3 signature motions.\n"
                "- **INTERACTION**: Local refinement with Direct Manipulation on object (plus a detached bottom control bar for legacy tools); Default / Active / Disabled states; In-App Tunable Tokens (Expose -> Tune -> Save -> Lock in) with damping: 0.35 outside Speak Design recommended range.\n"
                "- **CONSTRAINTS**: Preserve: keep top header height (52pt), card padding (16pt), and scroll offset untouched.\n\n"
                "## In-App Tunable Tokens\n"
                "| Token | Default | Range | Locked Output |\n"
                "|---|---|---|---|\n"
                "| `cardExpandSpringDamping` | `0.35` | `0.50..0.95` | `DesignTokens.motion.cardDamping` |\n",
                encoding="utf-8",
            )
            res_soft = _run("audit-spec", "--saber-gates", "--skip-layer2-native-demo", str(soft_only_spec))
            self.assertEqual(res_soft.returncode, 0, res_soft.stdout + res_soft.stderr)
            soft_payload = _json_result(res_soft)
            self.assertTrue(soft_payload["ok"])
            dual = soft_payload["saber_dual_track"]
            self.assertTrue(dual["saber_mode_active"])
            self.assertTrue(dual["skip_layer2_native_demo"])
            self.assertEqual(dual["gate_tier"], "soft_advisory_exit_0")
            self.assertEqual(dual["hard_violations"], [])
            soft_codes = {a["code"] for a in dual["soft_advisories"]}
            self.assertEqual(
                soft_codes,
                {
                    "SABER_SOFT_COLOR_RATIO_DEVIATION",
                    "SABER_SOFT_COMPETITOR_APP_REFERENCE",
                    "SABER_SOFT_TYPOGRAPHY_RATIO_DEVIATION",
                    "SABER_SOFT_MOTION_TIMING_DEVIATION",
                    "SABER_SOFT_DETACHED_CONTROL_BAR",
                    "SABER_SOFT_TOKEN_DEFAULT_RANGE_DEVIATION",
                },
            )
            self.assertTrue(all(a["tier"] == "soft_advisory_exit_0" for a in dual["soft_advisories"]))

            # Case B: Hard Structural Violations (Brutalist + Glassmorphic + Y2K mashup, full-screen linear easing, missing Preserve/WCAG/Tokens) -> exits 1
            hard_fail_spec = root / "saber-hard-fail.md"
            hard_fail_spec.write_text(
                "# Design Spec · 9-Row Recipe\n"
                "Platform: iOS SwiftUI\n"
                "- **WHAT**: Dashboard.\n"
                "- **STYLE**: Brutalist + Glassmorphic + Y2K mashup with Ref A and Ref B.\n"
                "- **MOTION**: Use full-screen mechanical linear easing for page transition.\n"
                "Local refinement of the interactive card header button.\n",
                encoding="utf-8",
            )
            res_hard = _run("audit-spec", str(hard_fail_spec))
            self.assertEqual(res_hard.returncode, 1, res_hard.stdout)
            hard_payload = _json_result(res_hard)
            self.assertFalse(hard_payload["ok"])
            hard_codes = {v["code"] for v in hard_payload["saber_dual_track"]["hard_violations"]}
            self.assertIn("SABER_HARD_STYLE_MASHUP_CONFLICT", hard_codes)
            self.assertIn("SABER_HARD_FULLSCREEN_LINEAR_EASING", hard_codes)
            self.assertIn("SABER_HARD_COLOR_ROLES_OR_WCAG_MISSING", hard_codes)
            self.assertIn("SABER_HARD_STYLE_OR_REF_CONFLICT_CHECK_MISSING", hard_codes)
            self.assertIn("SABER_HARD_TYPOGRAPHY_HIERARCHY_MISSING", hard_codes)
            self.assertIn("SABER_HARD_MOTION_CONTRACT_MISSING", hard_codes)
            self.assertIn("SABER_HARD_PRESERVE_OR_DISCOVERABILITY_MISSING", hard_codes)
            self.assertIn("SABER_HARD_IN_APP_TUNABLE_TOKENS_MISSING", hard_codes)

            # Case C (F1 counter-cases): Sub-threshold WCAG contrast, 2-style mashup, bare AABB without zero/negation, and empty In-App Tunable Tokens header -> all fail
            f1_bad_spec = root / "saber-f1-countercases.md"
            f1_bad_spec.write_text(
                "# Design Spec · Saber 9-Row Recipe\n"
                "Platform: iOS SwiftUI\n"
                "- **WHAT**: Readiness card.\n"
                "- **STYLE**: Y2K + Neumorphic. Ref A: Dieter Rams radio.\n"
                "- **LAYOUT**: 12pt grid.\n"
                "- **TYPE**: Headline / Body / Label hierarchy with AABB and truncation considerations.\n"
                "- **COLOR**: Canvas / Structure / Single Accent with WCAG AA (3.2:1 body contrast, 2.1:1 large text contrast).\n"
                "- **SURFACE**: Solid content.\n"
                "- **MOTION**: Spring pose change with prefers-reduced-motion fallback.\n"
                "- **INTERACTION**: Interactive button with Default / Active / Disabled states.\n"
                "## In-App Tunable Tokens\n"
                "Expose -> Tune -> Save -> Lock in (table TBD).\n",
                encoding="utf-8",
            )
            res_f1 = _run("audit-spec", "--saber-gates", str(f1_bad_spec))
            self.assertEqual(res_f1.returncode, 1, res_f1.stdout)
            f1_codes = {v["code"] for v in _json_result(res_f1)["saber_dual_track"]["hard_violations"]}
            self.assertIn("SABER_HARD_COLOR_ROLES_OR_WCAG_MISSING", f1_codes)
            self.assertIn("SABER_HARD_STYLE_MASHUP_CONFLICT", f1_codes)
            self.assertIn("SABER_HARD_STYLE_OR_REF_CONFLICT_CHECK_MISSING", f1_codes)
            self.assertIn("SABER_HARD_TYPOGRAPHY_HIERARCHY_MISSING", f1_codes)
            self.assertIn("SABER_HARD_IN_APP_TUNABLE_TOKENS_MISSING", f1_codes)

            # Case D (F2 conditional scope pairs):
            # D1: Greenfield static native spec (not a local refinement, MOTION: static only) -> passes --saber-gates WITHOUT Preserve or In-App Tunable Tokens
            greenfield_static_native = root / "greenfield-static-native.md"
            greenfield_static_native.write_text(
                "# Design Spec · Saber 9-Row Recipe\n"
                "Platform: iOS\n"
                "Desktop NavigationSplitView; mobile NavigationStack.\n"
                "States: empty, loading, error.\n"
                "Deprecated Test Clauses: N/A.\n"
                "- **WHAT**: Brand-new greenfield static receipt summary view.\n"
                "- **STYLE**: Swiss Editorial Grid. Ref A: Penguin Classic book cover.\n"
                "- **LAYOUT**: 16pt vertical stack.\n"
                "- **TYPE**: Headline / Body / Label hierarchy with zero truncation and no AABB overlap.\n"
                "- **COLOR**: Canvas / Structure / Single Accent roles with WCAG AA (>=4.5:1 body, >=3:1 large text).\n"
                "- **SURFACE**: Solid paper surface.\n"
                "- **MOTION**: static only\n"
                "- **INTERACTION**: Interactive action button with Default / Active / Disabled states.\n"
                "- **CONSTRAINTS**: Greenfield view.\n",
                encoding="utf-8",
            )
            res_d1 = _run("audit-spec", "--saber-gates", str(greenfield_static_native))
            self.assertEqual(res_d1.returncode, 0, res_d1.stdout + res_d1.stderr)
            self.assertEqual(_json_result(res_d1)["saber_dual_track"]["hard_violations"], [])

            # D2: Local refinement without Preserve -> fails SABER_HARD_PRESERVE_OR_DISCOVERABILITY_MISSING
            local_refine_no_preserve = root / "local-refine-no-preserve.md"
            local_refine_no_preserve.write_text(
                greenfield_static_native.read_text(encoding="utf-8")
                + "\nThis is a local refinement of the existing receipt header padding.\n",
                encoding="utf-8",
            )
            res_d2 = _run("audit-spec", "--saber-gates", str(local_refine_no_preserve))
            self.assertEqual(res_d2.returncode, 1, res_d2.stdout)
            d2_codes = {v["code"] for v in _json_result(res_d2)["saber_dual_track"]["hard_violations"]}
            self.assertEqual(d2_codes, {"SABER_HARD_PRESERVE_OR_DISCOVERABILITY_MISSING"})

            # D3: Web dynamic spec without In-App Tunable Tokens -> passes (In-App Tunable Tokens only required for native dynamic/sensory work)
            web_dynamic_spec = root / "web-dynamic.md"
            web_dynamic_spec.write_text(
                "# Design Spec · Saber 9-Row Recipe\n"
                "Platform: web\n"
                "container: semantic viewport\n"
                "States: empty, loading, error.\n"
                "Deprecated Test Clauses: N/A.\n"
                "- **WHAT**: Web hero gallery.\n"
                "- **STYLE**: Minimalist. Ref A: Museum catalogue.\n"
                "- **LAYOUT**: 12-column CSS grid.\n"
                "- **TYPE**: Headline / Body / Label hierarchy with zero truncation and zero AABB overlap.\n"
                "- **COLOR**: Canvas / Structure / Single Accent with WCAG AA (>=4.5:1 body, >=3:1 large text).\n"
                "- **SURFACE**: Solid cards.\n"
                "- **MOTION**: Spring pose change on hover with prefers-reduced-motion fallback.\n"
                "- **INTERACTION**: Interactive filter pills with Default / Active / Disabled states.\n"
                "- **CONSTRAINTS**: Semantic DOM.\n",
                encoding="utf-8",
            )
            res_d3 = _run("audit-spec", "--saber-gates", str(web_dynamic_spec))
            self.assertEqual(res_d3.returncode, 0, res_d3.stdout + res_d3.stderr)
            self.assertEqual(_json_result(res_d3)["saber_dual_track"]["hard_violations"], [])

            # Case E (F3 order independence): Multi-file audit-spec without --saber-gates keeps Saber opt-in local per file
            legacy_doc = root / "legacy-minimal.md"
            legacy_doc.write_text(
                "Desktop NavigationSplitView; mobile NavigationStack.\n"
                "States: empty, loading, error.\n"
                "Deprecated Test Clauses: N/A.\n",
                encoding="utf-8",
            )
            res_order_1 = _run("audit-spec", str(soft_only_spec), str(legacy_doc))
            res_order_2 = _run("audit-spec", str(legacy_doc), str(soft_only_spec))
            self.assertEqual(res_order_1.returncode, 0, res_order_1.stdout)
            self.assertEqual(res_order_2.returncode, 0, res_order_2.stdout)
            p_order_1 = _json_result(res_order_1)
            p_order_2 = _json_result(res_order_2)
            self.assertTrue(p_order_1["ok"])
            self.assertTrue(p_order_2["ok"])
            self.assertEqual(p_order_1["saber_dual_track"]["hard_violations"], [])
            self.assertEqual(p_order_2["saber_dual_track"]["hard_violations"], [])
            self.assertTrue(p_order_1["saber_dual_track"]["saber_mode_active"])
            self.assertTrue(p_order_2["saber_dual_track"]["saber_mode_active"])


class SaberContractReviewTests(unittest.TestCase):
    BASE = (
        "# 9-Row Recipe\nPlatform: iOS\n"
        "STYLE: Swiss Editorial Grid + Ref A: Braun radio + Ref B: Kinfolk print. Conflict check: no conflict.\n"
        "TYPE: Headline / Body / Label; zero truncation and zero AABB overlap.\n"
        "COLOR: Canvas / Structure / Single Accent; WCAG AA (body >=4.5:1, large text >=3:1).\n"
        "MOTION: Spring pose change with prefers-reduced-motion fallback.\n"
        "INTERACTION: Button Default / Active / Disabled.\n"
        "## In-App Tunable Tokens\n| Token | Default | Range |\n|---|---|---|\n"
        "| damping | 0.8 | 0.5..0.95 |\n"
    )

    def assert_contract(self, text: str, expected: set[str]) -> None:
        with tempfile.TemporaryDirectory(dir=REPO_ROOT) as directory:
            path = Path(directory) / "design.md"
            path.write_text(text, encoding="utf-8")
            result = _run("audit-spec", "--saber-gates", str(path))
        report = _json_result(result)
        codes = {violation["code"] for violation in report["saber_dual_track"]["hard_violations"]}
        self.assertEqual(codes, expected, report)
        self.assertEqual(result.returncode, int(bool(expected)), result.stderr)

    def test_contrast_values_are_scoped_and_invalid_body_cannot_hide_behind_valid_large(self) -> None:
        color = "SABER_HARD_COLOR_ROLES_OR_WCAG_MISSING"
        for declaration in (
            "WCAG AA (body 3.2:1, large text 3:1)",
            "WCAG AA (3.2:1 body and 3:1 large text)",
            "WCAG AA (body 3.2:1 and large text 3:1)",
            "WCAG AA (body 4.5:1, large text 2.1:1)",
            "WCAG AA (body >=4.5, large text >=3); body 3.2:1",
            "WCAG AA (body <4.5:1, large text >=3:1)",
            "WCAG",
        ):
            with self.subTest(declaration=declaration):
                self.assert_contract(self.BASE.replace("WCAG AA (body >=4.5:1, large text >=3:1)", declaration), {color})
        for declaration in (
            "WCAG AA (4.5:1 body and 3:1 large text)",
            "WCAG AA (body >=4.5, large text >=3)",
            "WCAG AA (body >=7:1, large text >=4.5:1)",
        ):
            with self.subTest(declaration=declaration):
                self.assert_contract(self.BASE.replace("WCAG AA (body >=4.5:1, large text >=3:1)", declaration), set())

    def test_style_mashups_and_empty_style_fail_without_rejecting_named_style_plus_refs(self) -> None:
        self.assert_contract(self.BASE, set())
        for style in ("Brutalist + Glassmorphic", "Y2K / Swiss / Neumorphic", "Glassmorphic and Brutalist"):
            with self.subTest(style=style):
                self.assert_contract(self.BASE.replace("Swiss Editorial Grid", style), {
                    "SABER_HARD_STYLE_MASHUP_CONFLICT", "SABER_HARD_STYLE_OR_REF_CONFLICT_CHECK_MISSING",
                })
        for text in (self.BASE.replace("Swiss Editorial Grid", "TBD"), self.BASE + "STYLE: Neumorphic.\n"):
            self.assert_contract(text, {"SABER_HARD_STYLE_OR_REF_CONFLICT_CHECK_MISSING"})

    def test_typography_requires_both_explicit_zero_contracts_and_rejects_positive_claims(self) -> None:
        for declaration in (
            "AABB and truncation considerations", "zero truncation; AABB checked", "no AABB overlap; truncation checked",
            "zero truncation and no overlap; overlap is allowed", "zero truncation and no overlap; allow truncation",
            "zero truncation and no overlap; AABB overlap: 2", "zero truncation and no overlap; truncation: 0.1",
        ):
            with self.subTest(declaration=declaration):
                self.assert_contract(self.BASE.replace("zero truncation and zero AABB overlap", declaration), {"SABER_HARD_TYPOGRAPHY_HIERARCHY_MISSING"})
        for declaration in ("零截断，零重叠", "no truncation and 0 overlap", "zero truncation/AABB overlap"):
            with self.subTest(declaration=declaration):
                self.assert_contract(self.BASE.replace("zero truncation and zero AABB overlap", declaration), set())

    def test_tokens_must_be_populated_and_scoped_to_native_dynamic_work(self) -> None:
        before_table = self.BASE.split("| Token", 1)[0]
        for empty in (
            "", "| Token | Default | Range |\n|---|---|---|\n",
            "| Token | Default | Range |\n|---|---|---|\n| TBD | 0.8 | 0.5..0.95 |\n",
            "## Unrelated layout\n| Width | Value |\n|---|---|\n| Card | 44 |\n",
        ):
            with self.subTest(empty=empty):
                self.assert_contract(before_table + empty, {"SABER_HARD_IN_APP_TUNABLE_TOKENS_MISSING"})
        self.assert_contract(before_table + "- damping: default 0.8 (range 0.5..0.95)\n", set())
        self.assert_contract(before_table.replace("Platform: iOS", "Platform: web"), set())
        static = before_table.replace("MOTION: Spring pose change with prefers-reduced-motion fallback.", "MOTION: static only")
        self.assert_contract(static, set())
        self.assert_contract(static + "WHAT: Add a haptic response to the button.\n", {
            "SABER_HARD_MOTION_CONTRACT_MISSING", "SABER_HARD_IN_APP_TUNABLE_TOKENS_MISSING",
        })
        no_controls = static.replace("INTERACTION: Button Default / Active / Disabled.", "INTERACTION: none; no controls.")
        self.assert_contract(no_controls, set())
        self.assert_contract(static.replace("Default / Active / Disabled", "tap to activate"), {"SABER_HARD_PRESERVE_OR_DISCOVERABILITY_MISSING"})

    def test_local_refinement_requires_preserve_but_greenfield_does_not(self) -> None:
        for scope in ("Local edit of header.", "Incremental patch of button.", "Replace the single existing control.", "Iterative modification of padding."):
            with self.subTest(scope=scope):
                self.assert_contract(self.BASE + scope, {"SABER_HARD_PRESERVE_OR_DISCOVERABILITY_MISSING"})
                self.assert_contract(self.BASE + scope + "\nPreserve: geometry, size, padding, position, behavior unchanged.", set())

    def test_saber_opt_in_remains_local_in_both_input_orders_and_explicit_flag_remains_global(self) -> None:
        with tempfile.TemporaryDirectory(dir=REPO_ROOT) as directory:
            saber, legacy = (Path(directory) / name for name in ("saber.md", "legacy.md"))
            saber.write_text(self.BASE, encoding="utf-8")
            legacy.write_text("# Standard spec\nKeep standard navigation.\n", encoding="utf-8")
            for files in ((saber, legacy), (legacy, saber)):
                with self.subTest(files=files):
                    automatic = _run("audit-spec", *map(str, files))
                    self.assertEqual(automatic.returncode, 0, automatic.stdout)
                    dual = _json_result(automatic)["saber_dual_track"]
                    self.assertTrue(dual["saber_mode_active"])
                    self.assertEqual(dual["hard_violations"], [])
                    forced = _run("audit-spec", "--saber-gates", *map(str, files))
                    self.assertEqual(forced.returncode, 1, forced.stdout)
                    violations = _json_result(forced)["saber_dual_track"]["hard_violations"]
                    self.assertTrue(violations)
                    self.assertEqual({v["file"] for v in violations}, {str(legacy)})


class GeometryC3AlignmentTests(unittest.TestCase):
    def setUp(self) -> None:
        spec = importlib.util.spec_from_file_location("geom_c3_evidence", EVIDENCE)
        assert spec and spec.loader
        self.evidence = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.evidence)

    def test_empty_tree_and_nonpositive_viewport_fail_closed(self) -> None:
        for label, payload in (
            ("empty_dict", {}),
            ("empty_nodes", {"viewportWidth": 390, "viewportHeight": 844, "nodes": []}),
            ("empty_children", {"viewport": {"width": 390, "height": 844}, "children": []}),
            ("zero_viewport", {"viewportWidth": 0, "nodes": [{"frame": {"x": 0, "y": 0, "width": 50, "height": 20}}]}),
            ("neg_viewport", {"viewport": {"width": -320, "height": 640}, "children": [{"frame": {"x": 0, "y": 0, "width": 50, "height": 20}}]}),
        ):
            with self.subTest(case=label):
                errs, _ = self.evidence.audit_geometry(payload, platform="mobile")
                self.assertIn("GEOM_EMPTY_TREE", errs)

    def test_vertical_viewport_overflow_and_scrollable_or_hidden_exemptions(self) -> None:
        bottom_errs, _ = self.evidence.audit_geometry(
            {"viewportWidth": 390, "viewportHeight": 800, "nodes": [{"role": "card", "frame": {"x": 16, "y": 720, "width": 358, "height": 120}}]},
            platform="mobile",
        )
        self.assertEqual(bottom_errs, ["GEOM_VIEWPORT_OVERFLOW"])
        top_errs, _ = self.evidence.audit_geometry(
            {"viewport": {"width": 390, "height": 800}, "children": [{"role": "card", "frame": {"x": 16, "y": -8, "width": 358, "height": 40}}]},
            platform="mobile",
        )
        self.assertEqual(top_errs, ["GEOM_VIEWPORT_OVERFLOW"])
        exempt_errs, _ = self.evidence.audit_geometry(
            {
                "viewportWidth": 390,
                "viewportHeight": 800,
                "nodes": [
                    {"role": "scrollView", "frame": {"x": 0, "y": 0, "width": 390, "height": 800},
                     "children": [{"role": "card", "frame": {"x": 16, "y": 920, "width": 358, "height": 140}}]},
                    {"scrollable": True, "children": [{"role": "row", "frame": {"x": 16, "y": 1100, "width": 358, "height": 60}}]},
                    {"kind": "list", "nodes": [{"role": "row", "frame": {"x": 16, "y": 1200, "width": 358, "height": 48}}]},
                    {"role": "card", "hidden": True, "frame": {"x": 16, "y": 950, "width": 358, "height": 80}},
                    {"role": "card", "visible": False, "frame": {"x": 16, "y": -20, "width": 358, "height": 40}},
                ],
            },
            platform="mobile",
        )
        self.assertEqual(exempt_errs, [])

    def test_backdrop_layer_exemption_vs_real_sibling_and_text_collision(self) -> None:
        layered_ok, _ = self.evidence.audit_geometry(
            {
                "viewportWidth": 390,
                "viewportHeight": 300,
                "nodes": [
                    {"role": "background", "frame": {"x": 0, "y": 0, "width": 390, "height": 300}},
                    {"kind": "chrome", "frame": {"x": 0, "y": 0, "width": 390, "height": 44}},
                    {"role": "cardBackground", "frame": {"x": 16, "y": 16, "width": 358, "height": 120}},
                    {"kind": "glass", "frame": {"x": 16, "y": 16, "width": 358, "height": 120}},
                    {"role": "decorative", "frame": {"x": 280, "y": 20, "width": 80, "height": 80}},
                    {"role": "title", "text": "Portfolio", "frame": {"x": 32, "y": 32, "width": 200, "height": 28}},
                    {"role": "metric", "text": "$12,480", "frame": {"x": 32, "y": 68, "width": 200, "height": 36}},
                ],
            },
            platform="mobile",
        )
        self.assertEqual(layered_ok, [])
        real_bad, _ = self.evidence.audit_geometry(
            {
                "viewportWidth": 390,
                "viewportHeight": 300,
                "nodes": [
                    {"role": "background", "frame": {"x": 0, "y": 0, "width": 390, "height": 300}},
                    {"role": "title", "text": "Portfolio", "frame": {"x": 32, "y": 32, "width": 200, "height": 28}},
                    {"role": "metric", "text": "$12,480", "frame": {"x": 120, "y": 40, "width": 160, "height": 28}},
                ],
            },
            platform="mobile",
        )
        self.assertIn("GEOM_SIBLING_OVERLAP", real_bad)
        self.assertIn("GEOM_TEXT_COLLISION", real_bad)


if __name__ == "__main__":
    unittest.main()
