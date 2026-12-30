"""Enlarged details must preserve source geometry, numbers and failures."""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from shapely.geometry import Polygon, MultiPolygon, box, shape
from details import generate_dense_details
from settings import load_profile


class DetailTests(unittest.TestCase):
    def setUp(self):
        self.profile = load_profile()
        self.main = {"scale": 5000, "mode": "controls", "unplaced": []}

    def test_two_separate_dense_clusters_preserve_point_names_and_resolve(self):
        geometry = box(-100, 0, 1000, 100)
        points = [{"name": name, "xy": xy} for name, xy in
                  [("J50", (0, 0)), ("J51", (2, 0)), ("T31", (500, 0)), ("T32", (502, 0))]]
        digest = hashlib.sha256(geometry.wkb).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            result = generate_dense_details(geometry, points, self.main, Path(directory), self.profile, render=False)
            self.assertEqual(len(result["details"]), 2)
            self.assertEqual(set(result["resolved_names"]), {p["name"] for p in points})
            self.assertFalse(result["unresolved_names"])
            import shp_to_dxf as cad
            for detail in result["details"]:
                self.assertEqual(detail["scale"], 500)
                self.assertEqual(detail["source_clip"]["max_coordinate_error_m"], 0)
                self.assertGreater(detail["source_clip"]["open_line_count"], 0)
                self.assertFalse(detail["unplaced"])
                for placement in detail["placements"]:
                    self.assertEqual(Polygon(placement["box"]).intersection(geometry).area, 0)
                doc = cad.ezdxf.readfile(detail["path"])
                text = [e.dxf.text for e in doc.modelspace().query("TEXT") if e.dxf.layer == "POINT_LABEL"]
                self.assertEqual(set(text), set(detail["included_names"]))
                self.assertTrue(all(p["name"] != "J1" for p in points))
                self.assertTrue(all(abs(e.dxf.radius - 0.5) < 1e-10 for e in
                                    doc.modelspace().query("CIRCLE") if e.dxf.radius > 0.1))
        self.assertEqual(hashlib.sha256(geometry.wkb).hexdigest(), digest)
        self.assertTrue(result["source_geometry_unchanged"])

    def test_hole_and_disjoint_part_clips_do_not_create_connectors(self):
        shell = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)],
                        [[(40, 40), (40, 60), (60, 60), (60, 40)]])
        geometry = MultiPolygon([shell, box(105, 35, 115, 45)])
        points = [{"name": "J7", "xy": (45, 40)}, {"name": "J8", "xy": (47, 40)}]
        with tempfile.TemporaryDirectory() as directory:
            result = generate_dense_details(geometry, points, self.main, directory, self.profile, render=False)
            detail = result["details"][0]
            self.assertGreaterEqual(detail["source_clip"]["line_count"], 3)
            import shp_to_dxf as cad
            doc = cad.ezdxf.readfile(detail["path"])
            entities = [e for e in doc.modelspace().query("LWPOLYLINE") if e.has_xdata("DETAIL_CLIP")]
            self.assertTrue(any(e.closed for e in entities))
            self.assertTrue(any(not e.closed for e in entities))
            frame = shape(detail["frame_geojson"])
            from shapely.geometry import LineString
            from shapely.ops import unary_union
            actual_lines = []
            for entity in entities:
                coords = list(entity.get_points("xy"))
                line = LineString(coords + [coords[0]] if entity.closed else coords)
                self.assertTrue(geometry.boundary.buffer(1e-8).covers(line))
                actual_lines.append(line)
            self.assertLessEqual(unary_union(actual_lines).hausdorff_distance(
                geometry.boundary.intersection(frame)), 1e-8)
            self.assertEqual(detail["source_clip"]["max_coordinate_error_m"], 0)
            for placement in detail["placements"]:
                self.assertEqual((placement["part"], placement["ring"]), (0, 1))
                label_box = Polygon(placement["box"])
                self.assertTrue(shell.covers(label_box))
                self.assertEqual(label_box.intersection(Polygon(shell.interiors[0])).area, 0)

    def test_identical_locations_remain_unresolved_instead_of_deleting_points(self):
        points = [{"name": "J90", "xy": (10, 0)}, {"name": "J91", "xy": (10, 0)}]
        with tempfile.TemporaryDirectory() as directory:
            result = generate_dense_details(box(0, 0, 100, 100), points, self.main,
                                            directory, self.profile, render=False)
        self.assertFalse(result["resolved_names"])
        self.assertEqual(set(result["unresolved_names"]), {"J90", "J91"})
        self.assertEqual(set(result["details"][0]["included_names"]), {"J90", "J91"})

    def test_broad_cluster_retries_unresolved_pairs_at_finer_scale(self):
        # Keep this legacy retry scenario independent of the current main-map
        # scale list, which now includes intermediate A4 scales.
        self.profile['drawing']['scales'] = [s for s in self.profile['drawing']['scales'] if s != 750]
        points = [{"name": "J%d" % (2 * i + j + 1), "xy": (20 * i + 1.5 * j, 0)}
                  for i in range(7) for j in range(2)]
        with tempfile.TemporaryDirectory() as directory:
            result = generate_dense_details(box(-100, 0, 1000, 100), points, self.main,
                                            directory, self.profile, render=False)
        self.assertEqual(result["details"][0]["scale"], 1000)
        self.assertTrue(any(d["scale"] == 500 for d in result["details"]))
        self.assertFalse(result["unresolved_names"])

    def test_unplaced_alone_triggers_detail_and_no_finer_scale_is_explicit(self):
        self.main["scale"] = min(self.profile["drawing"]["scales"])
        self.main["unplaced"] = [{"key": "point:J77", "reason": "dense"}]
        with tempfile.TemporaryDirectory() as directory:
            result = generate_dense_details(box(0, 0, 100, 100), [{"name": "J77", "xy": (0, 0)}],
                                            self.main, directory, self.profile, render=False)
        self.assertEqual(result["details"], [])
        self.assertEqual(result["unresolved_names"], ["J77"])

    def test_submetre_pair_uses_finer_detail_without_shrinking_point_circles(self):
        points = [{"name": "J83", "xy": (10, 0)}, {"name": "J84", "xy": (10.6278, 0)}]
        with tempfile.TemporaryDirectory() as directory:
            result = generate_dense_details(box(0, 0, 100, 100), points, self.main,
                                            directory, self.profile, render=False)
        self.assertFalse(result["unresolved_names"])
        self.assertEqual(set(result["resolved_names"]), {"J83", "J84"})
        self.assertTrue(any(item["scale"] < 500 for item in result["details"]))
        for item in result["details"]:
            if not item["unplaced"]:
                self.assertFalse(item["collision_check"]["point_symbol_overlap_pairs"])

    def test_conflicting_duplicate_number_is_rejected_not_renumbered(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "Conflicting coordinates"):
                generate_dense_details(box(0, 0, 10, 10),
                                       [{"name": "J1", "xy": (0, 0)}, {"name": "J1", "xy": (1, 0)}],
                                       self.main, directory, self.profile, render=False)


if __name__ == "__main__":
    unittest.main()
