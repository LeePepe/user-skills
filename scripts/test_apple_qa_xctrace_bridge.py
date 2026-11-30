import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/apple-qa-explorer/scripts"))
import apple_qa_explorer as cli
from qa_explorer_core import merge_xctrace_perf, parse_xctrace_export, run_instruments_xctrace


class XcTraceBridgeTests(unittest.TestCase):
    def test_realistic_xml_refs_nanoseconds_and_metrics(self):
        xml = '''<trace-toc><summary><duration fmt="2.00 s">2000000000</duration></summary><schema name="hitches"><row><duration id="d1" fmt="34.50 ms">34500000</duration></row></schema><schema name="hitches-frame-lifetimes"><row><duration ref="d1"/></row><row><duration fmt="8.00 ms">8000000</duration></row></schema><schema name="potential-hangs"><row><thread fmt="Main Thread"/><duration fmt="140 ms">140000000</duration></row></schema><schema name="swiftui-updates"><row><update-type>ViewBody</update-type><count>41</count></row></schema></trace-toc>'''
        result = parse_xctrace_export(xml, action_count=1)
        self.assertEqual(result["hitchCount"], 1)
        self.assertEqual(result["p95FrameTimeMs"], 34.5)
        self.assertEqual(result["mainThreadBlockedMs"], 140.0)
        self.assertEqual(result["viewBodyEvaluationsPerAction"], 41.0)

    def test_json_tables_and_preextracted_metrics(self):
        result = parse_xctrace_export({"hitchCount": 1, "p95FrameTimeMs": 20, "tables": {"hitches": [{"durationMs": 20}], "swiftui-updates": [{"update-type": "ViewBody", "count": 2}]}, "durationSec": 1})
        self.assertEqual(result["hitchCount"], 1)
        self.assertEqual(result["viewBodyEvaluationsPerAction"], 2.0)
        merged = merge_xctrace_perf({"perfMetrics": {"hitchCount": 0}}, result, trace_path="fixture.xml")
        self.assertEqual(merged["perfMetrics"]["source"], "xctrace")
        self.assertEqual(merged["perfMetrics"]["hitchCount"], 1)

    def test_dry_run_never_spawns_and_template_validation_is_structured(self):
        with patch("qa_explorer_core.xctrace_bridge.subprocess.run") as run:
            result = run_instruments_xctrace("AIDash", template="Animation Hitches,SwiftUI", dry_run=True, output_path="/tmp/test.trace")
        run.assert_not_called()
        self.assertEqual(result["record_cmd"][:4], ["xcrun", "xctrace", "record", "--template"])
        self.assertEqual(result["template"], "Animation Hitches")
        self.assertFalse(result["invoked"])
        invalid = run_instruments_xctrace("AIDash", template="Unknown")
        self.assertFalse(invalid["ok"])
        self.assertIn("unsupported Instruments template", invalid["error"])

    def test_offline_missing_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.trace"
            result = run_instruments_xctrace("AIDash", xctrace_input=missing)
            self.assertTrue(result["invoked"])
            self.assertFalse(result["ok"])
            self.assertIn("not found", result["error"])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main(["inspect-app", "--with-instruments", "--xctrace-input", str(missing)])
            self.assertEqual(rc, 2)
            self.assertFalse(json.loads(out.getvalue())["ok"])

    def test_multi_payload_120hz_trace_bundle_export_and_cli_replay(self):
        toc_xml = '<trace-toc><run number="1"><data><table schema="hitches"/><table schema="hitches-frame-lifetimes"/></data></run></trace-toc>'
        fps_table = '<trace-query-result><node><schema name="device-display-info"/><row><refresh-rate>120 Hz</refresh-rate></row></node></trace-query-result>'
        frames_xml = (
            '<trace-query-result><node><schema name="hitches-frame-lifetimes"/>'
            '<row><start-time fmt="00:00.000.000">0</start-time><duration fmt="10.00 ms">10000000</duration></row>'
            '<row><start-time fmt="00:00.500.000">500000000</start-time><duration fmt="8.00 ms">8000000</duration></row>'
            '</node></trace-query-result>'
        )
        parsed = parse_xctrace_export([toc_xml, fps_table, frames_xml])
        self.assertEqual(parsed["summary"]["targetFps"], 120)
        self.assertAlmostEqual(parsed["summary"]["durationSec"], 0.5, places=2)
        self.assertGreater(parsed["droppedFramePct"], 0.0)

        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "sample.trace"
            bundle.mkdir()
            def fake_export(cmd, **_kwargs):
                stdout = toc_xml if "--toc" in cmd else (frames_xml if "hitches-frame-lifetimes" in cmd[-1] else "<trace-query-result/>")
                return type("Proc", (), {"returncode": 0, "stdout": stdout, "stderr": ""})()
            with patch("qa_explorer_core.xctrace_bridge.subprocess.run", side_effect=fake_export):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    rc = cli.main(["inspect-app", "--with-instruments", "--xctrace-input", str(bundle), "--dimension", "perf", "--strict"])
            first = json.loads(out.getvalue())
            self.assertEqual(rc, 0)
            self.assertTrue(first["instruments_bridge"]["invoked"])
            storm_path = ROOT / "skills/apple-qa-explorer/scripts/fixtures/xctrace_hitch_storm.xml"
            out_storm = io.StringIO()
            with contextlib.redirect_stdout(out_storm):
                rc_storm = cli.main(["inspect-app", "--with-instruments", "--xctrace-input", str(storm_path), "--dimension", "perf", "--strict"])
            storm_report = json.loads(out_storm.getvalue())
            self.assertEqual(rc_storm, 2)
            out_replay = io.StringIO()
            with contextlib.redirect_stdout(out_replay):
                rc_replay = cli.main(["inspect-app", "--spec-json", json.dumps(storm_report["audited_state"]), "--dimension", "perf", "--strict"])
            replay_report = json.loads(out_replay.getvalue())
            self.assertEqual(rc_replay, 2)
            self.assertEqual(replay_report["counts_by_rule"], storm_report["counts_by_rule"])

    def test_fixture_files_are_small_and_parseable(self):
        for name in ("xctrace_clean.xml", "xctrace_hitch_storm.xml"):
            path = ROOT / "skills/apple-qa-explorer/scripts/fixtures" / name
            self.assertLess(path.stat().st_size, 2048)
            self.assertTrue(parse_xctrace_export(path)["ok"])


if __name__ == "__main__":
    unittest.main()
