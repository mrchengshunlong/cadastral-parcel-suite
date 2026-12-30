import sys
import unittest
from pathlib import Path

from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from neighbors import build_neighbor_context


def neighbor(oid, geometry, owner=None):
    return {"oid": oid, "geometry": geometry,
            "attributes": {"QLRMC": owner or str(oid)}}


class NeighborTests(unittest.TestCase):
    def test_soft_j_space_prefers_another_legal_divider_without_moving_source(self):
        from neighbors import complete_boundary_transitions
        main=box(0,0,100,100);frame=box(-30,-30,130,150)
        parcels=[neighbor(1,box(0,100,50,150)),neighbor(2,box(50,100,100,150))]
        before=[main.wkb]+[p['geometry'].wkb for p in parcels]
        context=build_neighbor_context(main,parcels,frame,20,minimum_schematic_length=8)
        probe=box(49,101,51,110)
        rows=complete_boundary_transitions(context,main,parcels,frame,12,minimum_stub_length=8,
            soft_label_regions=[[probe]],soft_clearance=.5)
        root=next(row for row in rows if Point(row['anchor']).distance(Point(50,100))<1e-7)
        line=context['separators'][root['divider_index']]['geometry']
        self.assertGreater(line.distance(probe),.5)
        self.assertGreaterEqual(line.length,8-1e-7)
        self.assertEqual(before,[main.wkb]+[p['geometry'].wkb for p in parcels])

    def test_four_parcel_junction_uses_a_real_incident_source_arm(self):
        main=box(0,0,10,10)
        parcels=[neighbor(1,box(-10,0,0,10)),neighbor(2,box(0,-10,10,0)),
                 neighbor(3,box(-10,-10,0,0))]
        before=[p['geometry'].wkb for p in parcels]
        result=build_neighbor_context(main,parcels,box(-20,-20,20,20),3)
        root=next(r for r in result['separator_transitions'] if Point(r['anchor']).distance(Point(0,0))<1e-7)
        self.assertEqual(root['status'],'independent_display_stub')
        self.assertEqual({tuple(pair) for pair in root['incident_source_pairs']},{(1,3),(2,3)})
        line=result['separators'][root['divider_index']]['geometry']
        self.assertLess(line.distance(Point(0,0)),1e-7)
        self.assertFalse(line.relate_pattern(parcels[2]['geometry'],'T********'))
        self.assertEqual(before,[p['geometry'].wkb for p in parcels])

    def setUp(self):
        self.main = box(0, 0, 10, 10)
        self.frame = box(-20, -20, 30, 30)
        self.neighbors = [
            neighbor("north_west", box(-5, 10, 5, 15)),
            neighbor("north_east", box(5, 10, 15, 15)),
            neighbor("east", box(10, -5, 15, 10)),
            neighbor("south", box(-5, -5, 10, 0)),
            neighbor("west", box(-5, 0, 0, 10)),
        ]

    def build(self, neighbors=None, main=None, frame=None):
        return build_neighbor_context(
            self.main if main is None else main,
            self.neighbors if neighbors is None else neighbors,
            self.frame if frame is None else frame, 3,
            schematic_extensions=False)

    def test_only_outgoing_shared_branches_not_outer_perimeters(self):
        result = self.build()
        self.assertEqual(len(result["separators"]), 5)
        self.assertEqual(len(result["label_regions"]), 5)
        for separator in result["separators"]:
            line = separator["geometry"]
            self.assertFalse(line.is_ring)
            self.assertLessEqual(line.length, 3.000001)
            self.assertEqual(line.intersection(self.main).length, 0)
            self.assertEqual(line.distance(self.main.boundary), 0)
            self.assertEqual(separator["kind"], "shared_separator")
        # The north-west parcel's outer side y=15 is never exported.
        all_lines = unary_union([x["geometry"] for x in result["separators"]])
        self.assertEqual(all_lines.intersection(LineString([(-5, 15), (15, 15)])).length, 0)

    def test_same_owner_multiple_parcels_remain_distinct_without_internal_separator(self):
        parcels = [neighbor(1, box(0, 10, 5, 15), "同一村组"),
                   neighbor(2, box(5, 10, 10, 15), "同一村组")]
        result = build_neighbor_context(self.main, parcels, self.frame, 3,
                                        suppress_same_owner=True)
        self.assertEqual({x["oid"] for x in result["contacts"]}, {1, 2})
        self.assertEqual({x["oid"] for x in result["label_regions"]}, {1, 2})
        self.assertEqual(len(result["separators"]), 2)
        self.assertTrue(all(s['includes_uncovered_sector'] for s in result['separators']))
        self.assertFalse(any(s['geometry'].distance(Point(5,10))<1e-7 for s in result['separators']))

    def test_same_owner_divider_is_retained_by_default(self):
        parcels = [neighbor(1, box(0, 10, 5, 15), "同一村组"),
                   neighbor(2, box(5, 10, 10, 15), "同一村组")]
        self.assertEqual(len(self.build(parcels)["separators"]), 1)

    def test_point_touch_is_not_shared_edge(self):
        result = self.build([neighbor(1, box(10, 10, 12, 12))])
        self.assertEqual(result["contacts"][0]["relation"], "point_touch")
        self.assertFalse(result["contacts"][0]["confirmed"])
        self.assertEqual(result["label_regions"], [])
        self.assertEqual(result["separators"], [])

    def test_hole_is_labeled_without_outgoing_separators(self):
        hole = box(3, 3, 7, 7)
        main = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        result = self.build([neighbor(1, hole)], main=main)
        self.assertEqual(result["contacts"][0]["ringrole"], "hole")
        self.assertEqual(result["contacts"][0]["relation"], "inside_hole")
        region = result["label_regions"][0]
        self.assertEqual(region["ringrole"], "hole")
        self.assertTrue(region["geometry"].equals(hole))
        self.assertTrue(hole.covers(Point(region["anchor"])))
        self.assertEqual(result["separators"], [])

    def test_near_edge_gap_is_review_only_and_not_snapped(self):
        parcel = neighbor(1, box(0, 10.005, 10, 15))
        result = self.build([parcel])
        contact = result["contacts"][0]
        self.assertEqual(contact["relation"], "near_edge")
        self.assertFalse(contact["confirmed"])
        self.assertAlmostEqual(contact["near_gap_m"], 0.005)
        self.assertEqual(result["separators"], [])
        self.assertEqual(result["label_regions"], [])
        self.assertIn("unconfirmed_near_edge", [d["kind"] for d in result["diagnostics"]])

    def test_isolated_corner_proximity_is_not_adjacency(self):
        result = self.build([neighbor(1, box(10.005, 10.005, 12, 12))])
        self.assertEqual(result["contacts"], [])
        self.assertEqual(result["label_regions"], [])
        self.assertEqual(result["diagnostics"][0]["kind"], "no_boundary_contact")

    def test_frame_clipping_and_source_geometry_unchanged(self):
        before = [self.main.wkb] + [x["geometry"].wkb for x in self.neighbors]
        frame = box(-1, -1, 11, 11)
        result = self.build(frame=frame)
        for record in result["separators"] + result["label_regions"]:
            self.assertTrue(frame.covers(record["geometry"]))
        self.assertEqual(before, [self.main.wkb] + [x["geometry"].wkb for x in self.neighbors])

    def test_neighbor_gap_does_not_create_fictitious_separator(self):
        parcels = [neighbor(1, box(0, 10, 5, 15)),
                   neighbor(2, box(5.005, 10, 10, 15))]
        result = self.build(parcels)
        self.assertEqual(len(result["label_regions"]), 2)
        self.assertEqual(result["separators"], [])
        self.assertIn("neighbor_gap", [x["kind"] for x in result["diagnostics"]])

    def test_disconnected_shared_edge_does_not_become_separator(self):
        # Both parcels touch main, but their mutual edge is remote from it.
        left = Polygon([(0, 10), (4, 10), (4, 12), (6, 12),
                        (6, 15), (0, 15)])
        right = Polygon([(6, 10), (10, 10), (10, 15), (6, 15)])
        result = self.build([neighbor(1, left), neighbor(2, right)])
        self.assertEqual(result["separators"], [])

    def test_multiple_main_parts_record_part_indices(self):
        main = MultiPolygon([box(0, 0, 10, 10), box(20, 0, 30, 10)])
        parcels = [neighbor(1, box(0, 10, 10, 15)),
                   neighbor(2, box(20, 10, 30, 15))]
        result = self.build(parcels, main=main)
        self.assertEqual({x["part"] for x in result["contacts"]}, {0, 1})
        self.assertEqual({x["part"] for x in result["label_regions"]}, {0, 1})

    def test_one_neighbor_touching_two_main_parts_gets_two_owned_regions(self):
        main = MultiPolygon([box(0, 0, 10, 10), box(20, 0, 30, 10)])
        parcel = neighbor(1, box(-5, -10, 35, 0))
        before = [main.wkb, parcel["geometry"].wkb]
        result = build_neighbor_context(main, [parcel], box(-20, -20, 50, 30), 3)
        contacts = [c for c in result["contacts"] if c["relation"] == "shared_edge"]
        self.assertEqual({(c["oid"], c["part"], c["ring"]) for c in contacts},
                         {(1, 0, 0), (1, 1, 0)})
        regions = result["label_regions"]
        self.assertEqual(len(regions), 2)
        self.assertEqual({(r["oid"], r["part"], r["ring"]) for r in regions},
                         {(1, 0, 0), (1, 1, 0)})
        for region in regions:
            self.assertEqual(region["ringrole"], "exterior")
            self.assertEqual(region["geometry"].intersection(main).area, 0)
            self.assertLessEqual(region["geometry"].distance(main.geoms[region["part"]]), 1e-8)
            self.assertTrue(region["geometry"].covers(Point(region["anchor"])))
        self.assertEqual(regions[0]["geometry"].intersection(regions[1]["geometry"]).area, 0)
        self.assertEqual(before, [main.wkb, parcel["geometry"].wkb])

    def test_single_main_part_keeps_existing_exterior_region_geometry(self):
        parcel = neighbor(1, box(0, 10, 10, 15))
        result = self.build([parcel])
        self.assertEqual(len(result["label_regions"]), 1)
        region = result["label_regions"][0]
        expected_band = self.main.buffer(3).difference(self.main).intersection(self.frame)
        self.assertTrue(region["geometry"].equals(parcel["geometry"].intersection(expected_band)))
        self.assertEqual((region["part"], region["ring"], region["ringrole"]), (0, 0, "exterior"))

    def test_hole_encroachment_is_reported(self):
        hole = box(3, 3, 7, 7)
        main = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        result = self.build([neighbor(1, box(2.99, 3, 7, 7))], main=main)
        kinds = [d["kind"] for d in result["diagnostics"]]
        self.assertIn("main_neighbor_overlap", kinds)
        self.assertIn("hole_geometry_mismatch", kinds)

    def test_invalid_neighbor_is_diagnosed_not_repaired(self):
        bad = Polygon([(0, 10), (2, 12), (0, 12), (2, 10)])
        result = self.build([neighbor(1, bad)])
        self.assertIn({"kind": "invalid_neighbor", "oid": 1}, result["diagnostics"])
        self.assertEqual(result["contacts"], [])

    def test_hole_with_multiple_neighbor_parcels_checks_combined_coverage(self):
        hole = box(3, 3, 7, 7)
        main = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        parcels = [neighbor(1, box(3, 3, 5, 7)), neighbor(2, box(5, 3, 7, 7))]
        result = self.build(parcels, main=main)
        self.assertEqual(len(result["label_regions"]), 2)
        self.assertNotIn("hole_uncovered_area", [x["kind"] for x in result["diagnostics"]])
        self.assertEqual(result["separators"], [])

    def test_multipart_neighbor_has_separate_hole_and_exterior_regions(self):
        hole = box(3, 3, 7, 7)
        main = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        parcel = neighbor(1, MultiPolygon([hole, box(0, 10, 10, 15)]))
        result = self.build([parcel], main=main)
        self.assertEqual({r["relation"] for r in result["label_regions"]},
                         {"inside_hole", "shared_edge"})

    def test_unfilled_hole_gap_is_reported_without_filling_source(self):
        hole = box(3, 3, 7, 7)
        main = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        result = self.build([neighbor(1, box(3.1, 3, 7, 7))], main=main)
        diagnostic = next(x for x in result["diagnostics"]
                          if x["kind"] == "hole_uncovered_area")
        self.assertAlmostEqual(diagnostic["area"], 0.4)

    def test_schematic_branch_from_supported_tiny_neighbor_gap(self):
        parcels = [neighbor(1, box(0, 10, 5, 15)),
                   neighbor(2, box(5.005, 10, 10, 15))]
        before = [p["geometry"].wkb for p in parcels]
        result = build_neighbor_context(self.main, parcels, self.frame, 3)
        inferred = [s for s in result["separators"] if not s['includes_uncovered_sector']]
        self.assertEqual(len(inferred), 1)
        self.assertTrue(result['junctions'])
        self.assertTrue(all(Point(j['anchor']).distance(Point(5,10))<.01 for j in result['junctions']))
        self.assertTrue(inferred[0]["non_measurement_boundary"])
        self.assertTrue(inferred[0]["independent_display_stub"])
        self.assertLess(inferred[0]['original_source_geometry'].distance(Point(5.005,10)), .01)
        self.assertEqual(inferred[0]["geometry"].intersection(self.main).length, 0)
        self.assertEqual(before, [p["geometry"].wkb for p in parcels])

    def test_measured_branch_precedes_schematic_branch(self):
        parcels = [neighbor(1, box(0, 10, 5, 15)), neighbor(2, box(5, 10, 10, 15))]
        result = build_neighbor_context(self.main, parcels, self.frame, 3)
        self.assertEqual(len(result["separators"]), 3)
        central=next(s for s in result['separators'] if not s['includes_uncovered_sector'])
        self.assertTrue(central['original_source_geometry'].equals(LineString([(5,10),(5,13)])))
        self.assertEqual(central['anchor'], (5,10))
        self.assertEqual(len(result["junctions"]), 1)

    def test_schematic_mode_does_not_bridge_broad_unknown_contact_gap(self):
        parcels = [neighbor(1, box(0, 10, 3, 15)), neighbor(2, box(7, 10, 10, 15))]
        result = build_neighbor_context(self.main, parcels, self.frame, 3)
        self.assertEqual(len(result["separators"]), 4)
        self.assertTrue(all(s['includes_uncovered_sector'] for s in result['separators']))
        self.assertFalse(any(s['geometry'].bounds[0]<5<s['geometry'].bounds[2] for s in result['separators']))
        self.assertEqual(result["junctions"], [])
        self.assertIn("ownership_transition_gap", [x["kind"] for x in result["diagnostics"]])

    def test_supported_uncovered_sector_gets_one_display_bisector(self):
        parcels = [neighbor(1, Polygon([(0, 10), (5, 10), (2, 15), (0, 15)])),
                   neighbor(2, Polygon([(5, 10), (10, 10), (10, 15), (8, 15)]))]
        result = build_neighbor_context(self.main, parcels, self.frame, 3)
        self.assertEqual(len(result["separators"]), 3)
        self.assertEqual(len(result["junctions"]), 1)
        separator = next(s for s in result['separators'] if s['anchor']==(5,10))
        self.assertTrue(separator['independent_display_stub'])
        self.assertTrue(separator['non_measurement_boundary'])
        self.assertTrue(separator["geometry"].equals(LineString([(5, 10), (5, 11.5)])))
        self.assertTrue(separator['original_source_geometry'].equals(LineString([(5,10),(5,13)])))

    def test_nearly_opposite_source_directions_remain_ambiguous(self):
        parcels = [neighbor(1, Polygon([(0, 10), (5, 10), (0, 10.5)])),
                   neighbor(2, Polygon([(5, 10), (10, 10), (10, 10.5)]))]
        with self.assertRaisesRegex(ValueError, 'no source-supported display divider'):
            build_neighbor_context(self.main, parcels, self.frame, 3)

    def test_unrelated_parcel_blocks_schematic_extension(self):
        parcels = [neighbor(1, box(0, 10, 5, 15)),
                   neighbor(2, box(5.005, 10, 10, 15)),
                   neighbor(3, box(4, 11.1, 6, 11.2))]
        result = build_neighbor_context(self.main, parcels, self.frame, 3)
        self.assertTrue(result['separators'])
        self.assertTrue(all(not s['geometry'].relate_pattern(parcels[2]['geometry'],'T********')
                            for s in result['separators']))

    def test_multipart_isolated_component_does_not_receive_adjacency_label(self):
        parcel = neighbor(1, MultiPolygon([box(0, 10, 10, 15), box(11, 2, 12, 3)]))
        result = self.build([parcel])
        self.assertEqual(len(result["label_regions"]), 1)
        self.assertGreaterEqual(result["label_regions"][0]["anchor"][1], 10)

    def test_substantial_core_overlap_cannot_be_confirmed_by_coincident_edges(self):
        main = box(0, 0, 100, 100)
        parcel = neighbor(1, box(50, 0, 120, 100))
        before = parcel["geometry"].wkb
        result = build_neighbor_context(main, [parcel], box(-30, -30, 150, 150), 20)
        self.assertEqual(result["contacts"][0]["relation"], "overlap_conflict")
        self.assertFalse(result["contacts"][0]["confirmed"])
        self.assertEqual(result["label_regions"], [])
        self.assertEqual(result["separators"], [])
        self.assertEqual(result["junctions"], [])
        self.assertEqual(before, parcel["geometry"].wkb)

    def test_micro_edge_error_does_not_exclude_other_real_shared_contacts(self):
        # 5 mm encroachment is entirely inside the explicitly allowed 1 cm band.
        parcel = neighbor(1, Polygon([(0, 10), (5, 10), (5, 9.995),
                                     (10, 9.995), (10, 15), (0, 15)]))
        result = self.build([parcel])
        self.assertEqual(result["contacts"][0]["relation"], "shared_edge")
        self.assertTrue(result["contacts"][0]["confirmed"])
        self.assertIn("main_neighbor_overlap", [x["kind"] for x in result["diagnostics"]])
        self.assertNotIn("main_neighbor_core_overlap", [x["kind"] for x in result["diagnostics"]])

    def test_hole_neighbor_encroaching_into_main_core_is_unconfirmed(self):
        hole = box(3, 3, 7, 7)
        main = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        result = self.build([neighbor(1, box(2.9, 3, 7, 7))], main=main)
        self.assertEqual(result["contacts"][0]["relation"], "overlap_conflict")
        self.assertFalse(result["contacts"][0]["confirmed"])
        self.assertEqual(result["label_regions"], [])

    def test_missing_exterior_boundary_has_explicit_user_display_fallback(self):
        result = self.build([neighbor(1, box(0, 10, 10, 15))])
        self.assertTrue(result["uncovered_arcs"])
        self.assertTrue(result["uncovered_regions"])
        for record in result["uncovered_regions"]:
            self.assertEqual(record["ringrole"], "exterior")
            self.assertEqual(record["part"], 0)
            self.assertEqual(record["ring"], 0)
            self.assertEqual(record["display_name"], "国有土地")
            self.assertTrue(record["inferred_name"])
            self.assertFalse(record["legal_owner_inferred"])
            self.assertEqual(record["geometry"].intersection(self.main).area, 0)

    def test_missing_hole_owner_has_hole_region_not_suppressed(self):
        hole = box(3, 3, 7, 7)
        main = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        result = self.build([], main=main)
        records = [r for r in result["uncovered_regions"] if r["ringrole"] == "hole"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["ring"], 1)
        self.assertTrue(records[0]["geometry"].equals(hole))
        self.assertTrue(records[0]["inferred_name"])

    def test_partial_hole_owner_only_falls_back_in_uncovered_half(self):
        hole = box(3, 3, 7, 7)
        main = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        known = box(3, 3, 5, 7)
        result = self.build([neighbor(1, known)], main=main)
        regions = [r for r in result["uncovered_regions"] if r["ringrole"] == "hole"]
        self.assertEqual(len(regions), 1)
        self.assertAlmostEqual(regions[0]["geometry"].area, 8)
        self.assertEqual(regions[0]["geometry"].intersection(known).area, 0)

    def test_unconfirmed_hole_overlap_still_has_display_fallback_with_diagnostic(self):
        hole = box(3, 3, 7, 7)
        main = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        result = self.build([neighbor(1, box(2.9, 3, 7, 7))], main=main)
        self.assertIn("overlap_conflict", [c["relation"] for c in result["contacts"]])
        self.assertTrue(any(r["ringrole"] == "hole" and r["display_name"] == "国有土地"
                            for r in result["uncovered_regions"]))

    def test_known_all_sides_do_not_generate_unknown_boundary_labels(self):
        parcels = [neighbor(1, box(0, 10, 10, 15)), neighbor(2, box(10, 0, 15, 10)),
                   neighbor(3, box(0, -5, 10, 0)), neighbor(4, box(-5, 0, 0, 10))]
        result = self.build(parcels)
        self.assertEqual(result["uncovered_arcs"], [])
        self.assertEqual(result["uncovered_regions"], [])

    def test_gap_sector_display_bisector_does_not_cross_third_parcel(self):
        parcels = [neighbor(1, Polygon([(0, 10), (5, 10), (2, 15), (0, 15)])),
                   neighbor(2, Polygon([(5, 10), (10, 10), (10, 15), (8, 15)])),
                   neighbor(3, box(4.8, 11.9, 5.2, 12.1))]
        with self.assertRaisesRegex(ValueError, 'no source-supported display divider'):
            build_neighbor_context(self.main, parcels, self.frame, 3)

    def test_j1_ninety_two_degree_gap_has_one_source_supported_northwest_bisector(self):
        # Same source-branch geometry as the reported J1 case, translated locally.
        main = Polygon([(0, 0), (100, 10), (100, -100), (8, -100)])
        north = neighbor(1, Polygon([(0, 0), (100, 10), (100, 100), (-4.4, 100)]))
        west = neighbor(4, Polygon([(0, 0), (8, -100), (-100, -100), (-100, -7.3)]))
        before = [main.wkb, north["geometry"].wkb, west["geometry"].wkb]
        result = build_neighbor_context(main, [north, west], box(-130, -130, 130, 130), 20)
        bisectors = [s for s in result["separators"] if s['anchor']==(0,0)]
        self.assertEqual(len(bisectors), 1)
        line = bisectors[0]["geometry"]
        self.assertEqual(bisectors[0]["anchor"], (0, 0))
        self.assertLess(line.coords[-1][0], 0)
        self.assertGreater(line.coords[-1][1], 0)
        self.assertEqual(line.intersection(main).length, 0)
        self.assertEqual(before, [main.wkb, north["geometry"].wkb, west["geometry"].wkb])

    def test_hole_fallback_excludes_a_main_island_in_another_part(self):
        hole = box(2, 2, 8, 8)
        shell = Polygon(self.main.exterior.coords, [hole.exterior.coords])
        island = box(4, 4, 6, 6)
        main = MultiPolygon([shell, island])
        result = self.build([], main=main)
        hole_regions = [r for r in result["uncovered_regions"] if r["ringrole"] == "hole"]
        self.assertTrue(hole_regions)
        self.assertEqual(sum(r["geometry"].intersection(main).area for r in hole_regions), 0)

    def test_hole_mosaic_occupancy_does_not_make_deep_parcel_an_adjoiner(self):
        hole = box(10, 10, 90, 90)
        main = Polygon(box(0, 0, 100, 100).exterior.coords, [hole.exterior.coords])
        boundary_parcel = neighbor(1, box(10, 10, 30, 90))
        deep_parcel = neighbor(2, box(40, 40, 60, 60))
        before = [main.wkb, boundary_parcel["geometry"].wkb, deep_parcel["geometry"].wkb]
        result = build_neighbor_context(main, [boundary_parcel, deep_parcel], box(-20, -20, 120, 120), 10)
        self.assertEqual({c["oid"] for c in result["contacts"] if c["confirmed"]}, {1})
        self.assertEqual({r["oid"] for r in result["label_regions"]}, {1})
        self.assertFalse(any(c["oid"] == 2 for c in result["contacts"]))
        self.assertIn("inside_hole_non_adjoiner", [d["kind"] for d in result["diagnostics"]])
        coverage = next(d for d in result["diagnostics"] if d["kind"] == "hole_uncovered_area")
        self.assertAlmostEqual(coverage["area"], 4400)
        self.assertEqual(before, [main.wkb, boundary_parcel["geometry"].wkb, deep_parcel["geometry"].wkb])

    def test_hole_near_boundary_without_measured_shared_line_is_review_only(self):
        hole = box(10, 10, 90, 90)
        main = Polygon(box(0, 0, 100, 100).exterior.coords, [hole.exterior.coords])
        parcel = neighbor(1, box(10.005, 20, 20, 40))
        result = build_neighbor_context(main, [parcel], box(-20, -20, 120, 120), 10)
        self.assertEqual(result["contacts"][0]["relation"], "near_edge")
        self.assertFalse(result["contacts"][0]["confirmed"])
        self.assertEqual(result["label_regions"], [])
        self.assertTrue(any(r["ringrole"] == "hole" for r in result["uncovered_regions"]))

    def test_multipart_hole_owner_label_excludes_same_oid_deep_component(self):
        hole = box(10, 10, 90, 90)
        main = Polygon(box(0, 0, 100, 100).exterior.coords, [hole.exterior.coords])
        boundary = box(10, 10, 30, 90)
        deep = box(40, 40, 60, 60)
        result = build_neighbor_context(main, [neighbor(1, MultiPolygon([boundary, deep]))],
                                        box(-20, -20, 120, 120), 10)
        self.assertEqual(len(result["label_regions"]), 1)
        self.assertTrue(result["label_regions"][0]["geometry"].equals(boundary))


if __name__ == "__main__":
    unittest.main()
