import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "skills/my-designer/scripts"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from design_cases_core.occlusion_and_hit_targets import _geometry_occlusion, check_visual_occlusion, scan_swift_defects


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


class VisualHitTargetUnitTests(unittest.TestCase):
    def test_indirect_property_and_safe_counter_case(self):
        findings = scan_swift_defects('var navigationTitle: String { return "Demo H1 · internal" }', "View.swift")
        self.assertIn("UI_SPEC_ID_DEBUG_LEAK", {item["case_id"] for item in findings})
        self.assertEqual(scan_swift_defects('var title: String { return "Today" }', "View.swift"), [])

    def test_blind_frame_and_label_padding(self):
        bad = scan_swift_defects('Button("x") {}.contentShape(Rectangle()).frame(width: 44, height: 44)', "View.swift")
        self.assertIn("UI_BLIND_OUTER_FRAME_HIT_TARGET", {item["case_id"] for item in bad})
        named = scan_swift_defects('Button(action: { go() }, label: { Text("x") }).frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())', "View.swift")
        self.assertIn("UI_BLIND_OUTER_FRAME_HIT_TARGET", {item["case_id"] for item in named})
        good = scan_swift_defects('Button { go() } label: { Text("x").padding(10).contentShape(Rectangle()) }', "View.swift")
        self.assertEqual(good, [])

    def test_pixel_and_sidecar_positive_and_counter_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            positive = root / "positive.png"
            positive.write_bytes(_png_bytes(_png_rows(glyph=True)))
            positive_geom = root / "positive.geometry.json"
            positive_geom.write_text(json.dumps({
                "viewportWidth": 300, "viewportHeight": 600,
                "nodes": [
                    {"id": "bottomDock", "role": "bottomDock", "frame": {"x": 0, "y": 540, "width": 300, "height": 60}},
                    {"id": "cardTitle", "role": "text", "frame": {"x": 20, "y": 530, "width": 120, "height": 30}},
                ],
            }), encoding="utf-8")
            errors, _ = check_visual_occlusion([positive], [positive_geom])
            self.assertIn("VISUAL_BOTTOM_DOCK_OCCLUSION", errors)
            self.assertIn("positive.geometry.json: VISUAL_BOTTOM_DOCK_OCCLUSION", errors)
            self.assertNotIn("positive.png: positive.png:", errors)

            clean = root / "clean.png"
            clean.write_bytes(_png_bytes(_png_rows()))
            clean_geom = root / "clean.geometry.json"
            clean_geom.write_text(json.dumps({
                "viewportWidth": 300, "viewportHeight": 600,
                "nodes": [{"id": "bottomDock", "role": "bottomDock", "frame": {"x": 0, "y": 540, "width": 300, "height": 60}}],
            }), encoding="utf-8")
            clean_errors, _ = check_visual_occlusion([clean], [clean_geom])
            self.assertEqual(clean_errors, [])

    def test_geometry_dock_overlap_is_visual_defect(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "geometry.json"
            path.write_text(json.dumps({
                "viewportWidth": 300, "viewportHeight": 600,
                "nodes": [
                    {"id": "bottomDock", "role": "bottomDock", "frame": {"x": 0, "y": 540, "width": 300, "height": 60}},
                    {"id": "cardTitle", "role": "text", "frame": {"x": 20, "y": 530, "width": 120, "height": 30}},
                ],
            }), encoding="utf-8")
            errors, metrics = check_visual_occlusion([], [path])
        self.assertTrue(any("VISUAL_BOTTOM_DOCK_OCCLUSION" in error for error in errors))
        self.assertFalse(metrics[0]["ok"])

    def test_geometry_dock_ancestor_does_not_collide_with_children(self):
        document = {
            "viewportWidth": 300, "viewportHeight": 600,
            "nodes": [{"id": "bottomDock", "role": "bottomDock", "frame": {"x": 0, "y": 540, "width": 300, "height": 60},
                       "children": [{"id": "dockButton", "role": "button", "frame": {"x": 20, "y": 550, "width": 44, "height": 44}}]}],
        }
        self.assertEqual(_geometry_occlusion(document), [])


if __name__ == "__main__":
    unittest.main()
