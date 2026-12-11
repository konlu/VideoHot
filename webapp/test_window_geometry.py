import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desktop_app


class WindowGeometryTests(unittest.TestCase):
    def test_2k_125pct_first_launch_opens_centered_80pct_logical(self):
        # 2560x1440 monitor with taskbar (work area 2560x1380) at 125% DPI
        geom = desktop_app._resolve_window_geometry(None, (0, 0, 2560, 1380, 1.25))
        self.assertFalse(geom["maximized"])
        logical_w = geom["width"] / 1.25
        logical_h = geom["height"] / 1.25
        self.assertGreaterEqual(logical_w, 1280)
        self.assertLessEqual(logical_w, 1440)
        self.assertGreaterEqual(logical_h, 800)
        self.assertLessEqual(logical_h, 900)
        self.assertEqual(geom["x"], (2560 - geom["width"]) // 2)
        self.assertEqual(geom["y"], (1380 - geom["height"]) // 2)

    def test_14inch_laptop_150pct_auto_maximizes_first_launch(self):
        # 1920x1080 @ 150% -> logical 1280x693 <= 1380 -> auto-maximize
        geom = desktop_app._resolve_window_geometry(None, (0, 0, 1920, 1040, 1.5))
        self.assertTrue(geom["maximized"])
        self.assertLessEqual(geom["width"], 1920)
        self.assertLessEqual(geom["height"], 1040)

    def test_restores_saved_bounds_when_monitor_connected(self):
        saved = {"x": 220, "y": 140, "width": 1520, "height": 940, "maximized": False}
        geom = desktop_app._resolve_window_geometry(
            saved, (0, 0, 2560, 1380, 1.25), [(0, 0, 2560, 1380)]
        )
        self.assertEqual((geom["x"], geom["y"], geom["width"], geom["height"]), (220, 140, 1520, 940))
        self.assertFalse(geom["maximized"])

    def test_resets_when_saved_secondary_monitor_unplugged(self):
        saved = {"x": 3000, "y": 100, "width": 1400, "height": 900, "maximized": False}
        geom = desktop_app._resolve_window_geometry(
            saved, (0, 0, 2560, 1380, 1.25), [(0, 0, 2560, 1380)]
        )
        self.assertGreaterEqual(geom["x"], 0)
        self.assertLess(geom["x"] + geom["width"], 2560)


if __name__ == "__main__":
    unittest.main()
