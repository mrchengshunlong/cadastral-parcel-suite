import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from shapely.geometry import Polygon, box
from adjoining import junction_locks, summarize_adjoining
from neighbors import build_neighbor_context
from settings import load_profile


class AdjoiningTests(unittest.TestCase):
    def test_four_sides_use_contact_direction_and_keep_declared_values(self):
        main = {"oid": 0, "geometry": box(0, 0, 100, 100), "attributes": {"SZD": "旧记录"}}
        neighbors = [{"oid": 1, "geometry": box(100, 0, 160, 100), "attributes": {"QLRMC": "甲村一组"}},
                     {"oid": 2, "geometry": box(0, 100, 100, 160), "attributes": {"QLRMC": "乙村二组"}},
                     {"oid": 3, "geometry": box(-60, 100, 0, 160), "attributes": {"QLRMC": "仅点触"}}]
        context = build_neighbor_context(main["geometry"], neighbors, box(-80, -80, 180, 180), 60)
        report = summarize_adjoining(main["geometry"], neighbors, context, load_profile(), main)
        self.assertEqual(report["declared_source_four_sides"]["east"], "旧记录")
        self.assertEqual([p["oid"] for p in report["geometric_four_sides_draft"]["east"]], [1])
        self.assertEqual([p["oid"] for p in report["geometric_four_sides_draft"]["north"]], [2])
        self.assertEqual(report["geometric_four_sides_draft"]["south"], [])
        self.assertIn(3, [p["oid"] for p in report["unconfirmed_contacts"]])

    def test_neighbor_change_vertex_remains_locked_under_coarse_thinning(self):
        geometry = Polygon([(0, 0), (0, 100), (50, 100), (100, 100), (100, 0)])
        neighbors = [{"oid": 1, "geometry": box(0, 100, 50, 150), "attributes": {}},
                     {"oid": 2, "geometry": box(50, 100, 100, 150), "attributes": {}}]
        context = build_neighbor_context(geometry, neighbors, box(-50, -50, 150, 150), 40)
        locked, unresolved = junction_locks(geometry, context, 0.001)
        self.assertIn(2, locked[(0, 0)])
        self.assertEqual(unresolved, [])


if __name__ == "__main__":
    unittest.main()
