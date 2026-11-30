import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "skills/my-designer/scripts/verify_design_cases.py"
APPLE = ROOT / "skills/apple-qa-explorer/scripts/apple_qa_explorer.py"


class QADesignerVisualHitTargetTests(unittest.TestCase):
    def run_verify(self, *args):
        proc = subprocess.run([sys.executable, str(VERIFY), *args], cwd=ROOT, text=True, capture_output=True)
        self.assertTrue(proc.stdout, proc.stderr)
        return proc.returncode, json.loads(proc.stdout)

    def test_indirect_spec_ids_fake_scroll_and_blind_frame(self):
        cases = (
            ('var title: String { return "V01 · debug" }', "UI_SPEC_ID_DEBUG_LEAK"),
            ('ScrollContainer { GeometryReader { _ in Text("x") }.frame(height: 200).clipped() }', "UI_FAKE_SCROLL_CLIP_CONTAINER"),
            ('Button("Info") {}.frame(width: 44, height: 44).contentShape(Rectangle())', "UI_BLIND_OUTER_FRAME_HIT_TARGET"),
        )
        for snippet, case_id in cases:
            with self.subTest(case_id=case_id):
                code, payload = self.run_verify("audit-code", "--platform", "mobile", "--snippet", snippet)
                self.assertEqual(code, 1)
                self.assertIn(case_id, {item["case_id"] for item in payload["findings"]})

    def test_label_padding_is_a_counter_case(self):
        code, payload = self.run_verify(
            "audit-code", "--platform", "mobile", "--snippet",
            'Button { activate() } label: { Text("Info").padding(10).contentShape(Rectangle()) }',
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["findings"], [])

    def test_bridge_discovers_geometry_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png = root / "surface.png"
            png.write_bytes(b"not-a-png")
            sidecar = root / "surface.geometry.json"
            sidecar.write_text(json.dumps({"nodes": []}), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(APPLE), "inspect-app", "--spec-json", "{}", "--with-designer", "--screenshots-dir", str(root)],
                cwd=ROOT, text=True, capture_output=True,
            )
            self.assertTrue(proc.stdout, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertIn(str(sidecar.resolve()), payload["designer_bridge"]["geometry_discovered"])
            self.assertIn("visual_occlusion", " ".join(payload["designer_bridge"]["checks"]))


if __name__ == "__main__":
    unittest.main()
