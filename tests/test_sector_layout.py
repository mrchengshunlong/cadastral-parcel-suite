import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))

from shapely.geometry import LineString, Polygon, box
from neighbors import build_neighbor_context
from placement_rules import four_side_regions
from sector_layout import build_exterior_sectors, match_contact_sector, sector_candidate_centers


class SectorLayoutTests(unittest.TestCase):
    def test_south_facing_west_edge_classifies_as_south(self):
        # Elongated parcel whose bottom-left horizontal edge faces straight south
        main = Polygon([(0, 0), (300, 0), (300, 40), (0, 20)])
        south_left = Polygon([(0, -40), (80, -40), (80, 0), (0, 0)])
        south_right = Polygon([(80, -40), (300, -40), (300, 0), (80, 0)])
        frame = box(-60, -60, 360, 100)
        neighbors = [
            {"oid": 1, "geometry": south_left, "attributes": {"QLRMC": "示例甲村一组农民集体"}},
            {"oid": 2, "geometry": south_right, "attributes": {"QLRMC": "示例乙村一组农民集体"}},
        ]
        ctx = build_neighbor_context(main, neighbors, frame, 20, schematic_extensions=True)
        bregs = list(ctx["label_regions"]) + [
            {**r, "relation": "unspecified_boundary", "display_override": "国有土地"}
            for r in ctx.get("uncovered_regions", [])
        ]
        regions = four_side_regions(bregs, ctx, main)
        by_oid = {r.get("oid"): r for r in regions if r.get("oid") in (1, 2)}
        self.assertEqual(by_oid[1]["display_direction"], "south")
        self.assertEqual(by_oid[2]["display_direction"], "south")

    def test_contiguous_same_owner_parcels_merge_when_no_separator_between(self):
        main = Polygon([(0, 0), (100, 0), (100, 30), (0, 30)])
        # Two adjacent north parcels with the exact same display owner name
        n1 = Polygon([(0, 30), (90, 30), (90, 60), (0, 60)])
        n2 = Polygon([(90, 30), (100, 30), (100, 60), (90, 60)])
        frame = box(-40, -40, 140, 100)
        neighbors = [
            {"oid": 2, "geometry": n1, "attributes": {"QLRMC": "示例乙村一组农民集体"}, "owner_key": "示例乙村一组农民集体"},
            {"oid": 3, "geometry": n2, "attributes": {"QLRMC": "示例乙村一组农民集体"}, "owner_key": "示例乙村一组农民集体"},
        ]
        ctx = build_neighbor_context(main, neighbors, frame, 20, suppress_same_owner=True, schematic_extensions=True)
        bregs = list(ctx["label_regions"]) + [
            {**r, "relation": "unspecified_boundary", "display_override": "国有土地"}
            for r in ctx.get("uncovered_regions", [])
        ]
        lookup = {2: "示例乙村一组农民集体", 3: "示例乙村一组农民集体"}
        regions = four_side_regions(
            bregs, ctx, main,
            owner_resolver=lambda r: r.get("display_override") or lookup.get(r.get("oid"), "国有土地"),
        )
        shunhe = [r for r in regions if r.get("oid") in (2, 3)]
        self.assertEqual(len(shunhe), 1)
        self.assertEqual(shunhe[0]["display_direction"], "north")

    def test_exterior_sectors_partition_frame_and_confine_candidates(self):
        main = box(0, 0, 100, 40)
        frame = box(-50, -50, 150, 100)
        seps = [
            LineString([(0, 40), (-12, 52)]),
            LineString([(50, 40), (50, 52)]),
            LineString([(100, 40), (112, 52)]),
        ]
        sectors = build_exterior_sectors(main, seps, frame, 1.0)
        self.assertGreaterEqual(len(sectors), 3)
        left_contact = LineString([(0, 40), (50, 40)])
        right_contact = LineString([(50, 40), (100, 40)])
        s_left = match_contact_sector(left_contact, sectors, main, 1.0)
        s_right = match_contact_sector(right_contact, sectors, main, 1.0)
        self.assertIsNotNone(s_left)
        self.assertIsNotNone(s_right)
        c_left = sector_candidate_centers(left_contact, s_left, 15, 5, 1.0, main, "north")
        c_right = sector_candidate_centers(right_contact, s_right, 15, 5, 1.0, main, "north")
        self.assertTrue(c_left and all(x < 50 for x, _ in c_left))
        self.assertTrue(c_right and all(x > 50 for x, _ in c_right))


if __name__ == "__main__":
    unittest.main()
