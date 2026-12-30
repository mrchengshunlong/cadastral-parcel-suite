from copy import deepcopy
from pathlib import Path
import sys
import unittest

from shapely.geometry import MultiPolygon, Polygon, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from numbering import merge_reference_with_hole_candidates


class NumberingTests(unittest.TestCase):
    def setUp(self):
        shell = [(0, 0), (50, 0), (100, 0), (150, 0), (200, 0),
                 (200, 50), (200, 100), (200, 150), (200, 200),
                 (150, 200), (100, 200), (50, 200), (0, 200),
                 (0, 150), (0, 100), (0, 50)]
        self.hexagon = [(30, 30), (50, 30), (60, 45), (50, 60), (30, 60), (20, 45)]
        self.rectangle = list(box(100, 100, 130, 130).exterior.coords)[:-1]
        self.geometry = Polygon(shell, [self.hexagon, self.rectangle])
        self.references = [{"name": "J%d" % (i + 1), "xy": xy, "source": "reference_table"}
                           for i, xy in enumerate(shell)]

    def test_outer_sixteen_and_inner_six_plus_four_continue_seventeen(self):
        points, report = merge_reference_with_hole_candidates(self.geometry, self.references, 0)
        self.assertEqual([p["name"] for p in points], ["J%d" % i for i in range(1, 27)])
        self.assertEqual([r["added_count"] for r in report["rings"]], [0, 6, 4])
        self.assertEqual(report["added_candidate_count"], 10)
        self.assertTrue(all(p["trial_candidate"] for p in points[16:]))
        self.assertEqual(points[16]["xy"], (30, 60))
        self.assertEqual(points[17]["xy"], (50, 60))

    def test_existing_inner_thirty_is_kept_and_next_number_is_thirty_one(self):
        references = self.references + [{"name": "J30", "xy": (30, 60)}]
        points, report = merge_reference_with_hole_candidates(self.geometry, references, 0)
        self.assertEqual(points[16]["name"], "J30")
        self.assertEqual(points[17]["name"], "J31")
        self.assertEqual(report["added_candidate_count"], 9)
        self.assertEqual(report["rings"][1]["preserved_reference_names"], ["J30"])
        self.assertIn("J30", report["rings"][1]["reused_names"])

    def test_reference_anomaly_is_preserved_and_reported(self):
        references = deepcopy(self.references)
        references[4]["xy"] = (200.5, 0.25)
        points, report = merge_reference_with_hole_candidates(self.geometry, references, 0)
        self.assertEqual(points[4]["xy"], (200.5, 0.25))
        self.assertEqual(report["unmatched_reference_points"][0]["name"], "J5")

    def test_duplicate_name_different_coordinates_rejected_even_inside_one_mm(self):
        references = self.references + [{"name": "J1", "xy": (0.0001, 0)}]
        with self.assertRaisesRegex(ValueError, "duplicate reference name"):
            merge_reference_with_hole_candidates(self.geometry, references, 0)

    def test_duplicate_closing_reference_same_name_same_coordinate_is_one_point(self):
        points, report = merge_reference_with_hole_candidates(
            self.geometry, self.references + [deepcopy(self.references[0])], 0)
        self.assertEqual(len(points), 26)
        self.assertEqual(report["duplicate_identical_reference_names"], ["J1"])

    def test_source_geometry_and_nested_reference_data_are_unchanged(self):
        references = deepcopy(self.references)
        references[0]["extra"] = {"values": [1, 2]}
        before = deepcopy(references)
        geometry_before = self.geometry.wkb
        points, _ = merge_reference_with_hole_candidates(self.geometry, references, 0)
        points[0]["extra"]["values"].append(3)
        self.assertEqual(references, before)
        self.assertEqual(self.geometry.wkb, geometry_before)

    def test_numbering_winding_is_independent_from_source_geometry(self):
        clockwise, report = merge_reference_with_hole_candidates(self.geometry, self.references, 0)
        source, source_report = merge_reference_with_hole_candidates(
            self.geometry, self.references, 0, direction="source")
        ccw, _ = merge_reference_with_hole_candidates(
            self.geometry, self.references, 0, direction="counterclockwise")
        self.assertFalse(Polygon([p["xy"] for p in clockwise[16:22]]).exterior.is_ccw)
        self.assertTrue(Polygon([p["xy"] for p in ccw[16:22]]).exterior.is_ccw)
        self.assertEqual([p["xy"] for p in source[16:22]], [p["xy"] for p in ccw[16:22]])
        self.assertEqual(report["rings"][1]["source_winding"], "counterclockwise")
        self.assertEqual(source_report["rings"][1]["numbering_direction"], "counterclockwise")

    def test_t_numbers_do_not_advance_j_sequence(self):
        points, report = merge_reference_with_hole_candidates(
            self.geometry, self.references + [{"name": "T99", "xy": (10, 0)}], 0)
        self.assertEqual(points[17]["name"], "J17")
        self.assertEqual(report["existing_prefix_max"], 16)

    def test_shared_hole_vertex_reuses_one_number(self):
        rectangle = [(60, 45), (80, 45), (80, 65), (60, 65)]
        geometry = Polygon(self.geometry.exterior.coords, [self.hexagon, rectangle])
        self.assertTrue(geometry.is_valid)
        points, report = merge_reference_with_hole_candidates(geometry, self.references, 0)
        shared = [p for p in points if p["xy"] == (60, 45)]
        self.assertEqual(len(shared), 1)
        self.assertEqual(len(shared[0]["ring_memberships"]), 2)
        self.assertEqual(report["added_candidate_count"], 9)

    def test_global_sequence_continues_across_multiple_parts(self):
        other = Polygon(box(300, 0, 400, 100).exterior.coords,
                        [box(320, 20, 340, 40).exterior.coords])
        geometry = MultiPolygon([self.geometry, other])
        points, report = merge_reference_with_hole_candidates(geometry, self.references, 0)
        self.assertEqual(points[-1]["name"], "J30")
        self.assertEqual(len({p["name"] for p in points}), len(points))
        self.assertEqual(report["rings"][-1]["added_names"], ["J27", "J28", "J29", "J30"])

    def test_fully_supplied_inner_candidates_are_not_renumbered(self):
        references = self.references + [{"name": "J%d" % (30 + i), "xy": xy}
                                        for i, xy in enumerate(self.hexagon)]
        points, report = merge_reference_with_hole_candidates(self.geometry, references, 0)
        self.assertEqual(report["rings"][1]["added_count"], 0)
        self.assertEqual(report["rings"][1]["numbering_source"], "reference_only")
        self.assertEqual(points[22]["name"], "J36")

    def test_reference_one_mm_match_keeps_original_coordinate_not_snapped(self):
        reference = {"name": "J30", "xy": (30.0005, 60)}
        points, report = merge_reference_with_hole_candidates(
            self.geometry, self.references + [reference], 0)
        self.assertEqual(points[16]["xy"], (30.0005, 60))
        self.assertEqual(report["rings"][1]["added_count"], 5)
        self.assertEqual(sum(p["name"] == "J30" for p in points), 1)


if __name__ == "__main__":
    unittest.main()
