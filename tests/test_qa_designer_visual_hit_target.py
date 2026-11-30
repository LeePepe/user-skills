import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "skills/my-designer/scripts"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from design_cases_core.occlusion_and_hit_targets import check_visual_occlusion, scan_swift_defects


class VisualHitTargetUnitTests(unittest.TestCase):
    def test_indirect_property_and_safe_counter_case(self):
        findings = scan_swift_defects('var navigationTitle: String { return "Demo H1 · internal" }', "View.swift")
        self.assertIn("UI_SPEC_ID_DEBUG_LEAK", {item["case_id"] for item in findings})
        self.assertEqual(scan_swift_defects('var title: String { return "Today" }', "View.swift"), [])

    def test_blind_frame_and_label_padding(self):
        bad = scan_swift_defects('Button("x") {}.contentShape(Rectangle()).frame(width: 44, height: 44)', "View.swift")
        self.assertIn("UI_BLIND_OUTER_FRAME_HIT_TARGET", {item["case_id"] for item in bad})
        good = scan_swift_defects('Button { go() } label: { Text("x").padding(10).contentShape(Rectangle()) }', "View.swift")
        self.assertEqual(good, [])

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


if __name__ == "__main__":
    unittest.main()
