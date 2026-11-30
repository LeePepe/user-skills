import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "skills/my-designer/scripts/verify_design_cases.py"
APPLE = ROOT / "skills/apple-qa-explorer/scripts/apple_qa_explorer.py"


def _png_bytes(rows):
    width, height = len(rows[0]), len(rows)
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)
    raw = b"".join(b"\0" + b"".join(row) for row in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _png_rows(glyph=False):
    width, height = 80, 100
    bg, card, dock, ink = ((220, 220, 220, 255), (245, 245, 245, 255),
                           (30, 30, 35, 255), (20, 80, 140, 255))
    rows = []
    for y in range(height):
        if glyph and y >= 80:
            row = [dock] * width
        elif glyph and y == 79:
            row = [ink if x % 3 == 0 else card for x in range(width)]
        else:
            color = card if 70 <= y < 78 or y >= 82 else bg
            row = [color] * width
        rows.append([bytes(pixel) for pixel in row])
    return rows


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
            ('Button(action: { go() }, label: { Text("Info") }).frame(width: 44, height: 44).contentShape(Rectangle())', "UI_BLIND_OUTER_FRAME_HIT_TARGET"),
        )
        for snippet, case_id in cases:
            with self.subTest(case_id=case_id):
                code, payload = self.run_verify("audit-code", "--platform", "mobile", "--snippet", snippet)
                self.assertEqual(code, 1)
                self.assertIn(case_id, {item["case_id"] for item in payload["findings"]})

    def test_spec_id_and_sibling_frame_counter_cases(self):
        clean_cases = (
            '#Preview("V01 · Compact") { Text("Today") }',
            'var title: String { switch mode { case .v01: return "Overview" } }',
            '// var title: String { return "Demo R1 · internal" }',
            'VStack { Button("Info") {}; Rectangle().frame(width: 32, height: 32).contentShape(Rectangle()) }',
            'VStack { Rectangle().frame(width: 32, height: 32).contentShape(Rectangle()); Button("Info") {} }',
        )
        for snippet in clean_cases:
            with self.subTest(snippet=snippet):
                code, payload = self.run_verify("audit-code", "--platform", "mobile", "--snippet", snippet)
                self.assertEqual(code, 0, payload)
                self.assertEqual(payload["findings"], [])

    def test_label_padding_is_a_counter_case(self):
        code, payload = self.run_verify(
            "audit-code", "--platform", "mobile", "--snippet",
            'Button { activate() } label: { Text("Info").padding(10).contentShape(Rectangle()) }',
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["findings"], [])

    def test_bridge_reports_real_png_and_sidecar_occlusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png = root / "surface.png"
            png.write_bytes(_png_bytes(_png_rows(glyph=True)))
            sidecar = root / "surface.geometry.json"
            sidecar.write_text(json.dumps({"viewportWidth": 300, "viewportHeight": 600, "nodes": [
                {"id": "bottomDock", "role": "bottomDock", "frame": {"x": 0, "y": 540, "width": 300, "height": 60}},
                {"id": "cardTitle", "role": "text", "frame": {"x": 20, "y": 530, "width": 120, "height": 30}},
            ]}), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(APPLE), "inspect-app", "--spec-json", "{}", "--with-designer", "--screenshots-dir", str(root), "--strict"],
                cwd=ROOT, text=True, capture_output=True,
            )
            self.assertTrue(proc.stdout, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(proc.returncode, 2)
            self.assertIn(str(sidecar.resolve()), payload["designer_bridge"]["geometry_discovered"])
            self.assertGreater(payload["counts_by_rule"].get("QA-005", 0), 0)
            self.assertTrue(any("VISUAL_BOTTOM_DOCK_OCCLUSION" in item["detail"] for item in payload["findings"]))

    def test_real_png_and_sidecar_counter_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "surface.png").write_bytes(_png_bytes(_png_rows()))
            clean_geometry = json.dumps({
                "viewportWidth": 300, "viewportHeight": 600,
                "nodes": [{"id": "bottomDock", "role": "bottomDock", "frame": {"x": 0, "y": 540, "width": 300, "height": 60}}],
            })
            (root / "surface.geometry.json").write_text(clean_geometry, encoding="utf-8")
            (root / "geometry.json").write_text(clean_geometry, encoding="utf-8")
            code, payload = self.run_verify("check-visual-occlusion", str(root))
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["errors"], [])
        self.assertEqual({Path(item["geometry"]).name for item in payload["metrics"] if "geometry" in item}, {"surface.geometry.json", "geometry.json"})


if __name__ == "__main__":
    unittest.main()
