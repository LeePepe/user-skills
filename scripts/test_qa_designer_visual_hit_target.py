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
sys.path.insert(0, str(ROOT / "skills/my-designer/scripts"))
from design_cases_core.occlusion_and_hit_targets import scan_swift_defects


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

    def test_hardcoded_preview_frame_is_mobile_only(self):
        finding_ids = {item["case_id"] for item in scan_swift_defects('#Preview { Text("Today").frame(width: 390, height: 844) }', "<snippet>.swift")}
        self.assertIn("UI_HARDCODED_PREVIEW_DEVICE_FRAME", finding_ids)
        self.assertNotIn("UI_HARDCODED_PREVIEW_DEVICE_FRAME", {item["case_id"] for item in scan_swift_defects('#Preview { Text("Today").frame(width: 390, height: 844) }', "<snippet>.swift", platform="desktop")})
        code_desk, payload_desk = self.run_verify("audit-code", "--platform", "desktop", "--snippet", '#Preview { Text("Today").frame(width: 390, height: 844) }')
        self.assertEqual(code_desk, 0, payload_desk)
        code_mac_guard, payload_mac_guard = self.run_verify("audit-code", "--platform", "mobile", "--snippet", '#if os(macOS)\n#Preview { Text("Mac").frame(width: 390, height: 844) }\n#endif')
        self.assertEqual(code_mac_guard, 0, payload_mac_guard)

    def test_raw_and_bezel_wrapped_horizontal_gutters_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, bezel in (("raw", False), ("bezel", True)):
                width, height = 200, 100
                rows = []
                for _ in range(height):
                    row = []
                    for x in range(width):
                        if bezel and (x < 10 or x >= 190): pixel = (30, 30, 30, 255)
                        elif bezel and (10 <= x < 14 or 186 <= x < 190): pixel = (5, 5, 5, 255)
                        elif (14 if bezel else 0) <= x < (20 if bezel else 6) or (180 if bezel else 194) < x <= (186 if bezel else 199): pixel = (248, 248, 248, 255)
                        else: pixel = (235, 240, 245, 255)
                        row.append(bytes(pixel))
                    rows.append(row)
                path = root / f"{name}.png"
                path.write_bytes(_png_bytes(rows))
                code, payload = self.run_verify("check-visual-occlusion", str(path))
                self.assertEqual(code, 1, payload)
                self.assertIn("VISUAL_HORIZONTAL_VIEWPORT_GUTTER", payload["errors"])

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

    def test_bordered_gradient_card_does_not_false_positive_and_sliced_glyphs_still_fail(self):
        width, height = 160, 120
        border = (140, 145, 155, 255)
        card_fill = (250, 250, 252, 255)
        ink = (20, 40, 120, 255)
        dock = (24, 24, 28, 255)

        def build_gradient_card_rows(sliced_top=False, sliced_bottom=False):
            rows = []
            for y in range(height):
                bg_v = min(255, 200 + (y // 2))  # 1-RGB-step smooth vertical gradient
                bg = (bg_v, bg_v, min(255, bg_v + 4), 255)
                row = []
                for x in range(width):
                    grad_x = min(255, bg[0] + (x % 2))  # subtle 1-RGB horizontal gradient
                    pixel = (grad_x, bg[1], bg[2], 255)
                    # Rounded top card border at y=0..2 (changes only at left/right margins unless glyphs are sliced)
                    if y == 0 and sliced_top and 20 <= x < 68:
                        pixel = ink if x % 3 == 0 else pixel
                    elif y == 0 and not sliced_top and 56 <= x < width - 56:
                        pixel = border
                    elif y == 1 and sliced_top and 20 <= x < 68:
                        pixel = ink if x % 2 == 1 else pixel
                    elif y == 2 and sliced_top and 20 <= x < 110:
                        pixel = border
                    elif y == 1 and not sliced_top and 48 <= x < width - 48:
                        pixel = border if x in (48, width - 49) else card_fill
                    elif y == 2 and not sliced_top and 36 <= x < width - 36:
                        pixel = border if x in (36, width - 37) else (249, 249, 251, 255)
                    # Rounded bottom bordered card at y=72..84 above a solid dock/footer
                    elif sliced_bottom and y == 84:
                        pixel = ink if (16 <= x < width - 16 and x % 3 == 0) else card_fill
                    elif sliced_bottom and y >= 85:
                        pixel = dock
                    elif 72 <= y <= 84 and 12 <= x < width - 12:
                        inset = 4 if y in (72, 84) else (2 if y in (73, 83) else 0)
                        if 12 + inset <= x < width - 12 - inset:
                            is_edge = y in (72, 84) or x in (12 + inset, width - 13 - inset)
                            pixel = border if is_edge else (246 - (y - 72), 246 - (y - 72), 248, 255)
                    elif not sliced_bottom and y >= 85:
                        pixel = dock
                    row.append(bytes(pixel))
                rows.append(row)
            return rows

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean_card = root / "bordered_gradient_card.png"
            clean_card.write_bytes(_png_bytes(build_gradient_card_rows()))
            code, payload = self.run_verify("check-visual-occlusion", str(clean_card))
            self.assertEqual(code, 0, payload)
            self.assertEqual(payload["errors"], [])

            smooth_gradient = root / "smooth_gradient_surface.png"
            smooth_rows = []
            for y in range(height):
                if y >= 90:
                    v = 40  # solid dock below 1-RGB smooth background gradient
                    smooth_rows.append([bytes((v, v, v + 4, 255)) for _ in range(width)])
                else:
                    v = 180 + (y % 40)  # 1-RGB-step vertical + horizontal gradient
                    smooth_rows.append([bytes((v + (x % 2), v, min(255, v + 3), 255)) for x in range(width)])
            smooth_gradient.write_bytes(_png_bytes(smooth_rows))
            code_grad, payload_grad = self.run_verify("check-visual-occlusion", str(smooth_gradient))
            self.assertEqual(code_grad, 0, payload_grad)
            self.assertEqual(payload_grad["errors"], [])

            top_clipped = root / "top_clipped_glyphs.png"
            top_clipped.write_bytes(_png_bytes(build_gradient_card_rows(sliced_top=True)))
            code_top, payload_top = self.run_verify("check-visual-occlusion", str(top_clipped))
            self.assertEqual(code_top, 1, payload_top)
            self.assertIn("VISUAL_TOP_EDGE_OR_CONTENT_CLIPPING", payload_top["errors"])

            bottom_occluded = root / "bottom_occluded_glyphs.png"
            bottom_occluded.write_bytes(_png_bytes(build_gradient_card_rows(sliced_bottom=True)))
            code_bot, payload_bot = self.run_verify("check-visual-occlusion", str(bottom_occluded))
            self.assertEqual(code_bot, 1, payload_bot)
            self.assertIn("VISUAL_BOTTOM_DOCK_OCCLUSION", payload_bot["errors"])


if __name__ == "__main__":
    unittest.main()
