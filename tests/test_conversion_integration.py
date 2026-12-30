"""Cross-module checks; execute with ArcGIS Pro's propy.bat."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import shp_to_dxf as converter
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry import box, Point, LineString, shape
from shapely.ops import unary_union
from labeling import LabelRequest, layout_labels


class ConversionIntegrationTests(unittest.TestCase):
    def _separator_gap_case(self, blocker=False, full_context=False):
        # A fixed-size owner envelope has precisely one permitted position.
        # The line is deliberately reversed: its protected stub is anchored at
        # the source contact, not blindly at its first coordinate.
        source = LineString([(0, 0), (20, 0)]).buffer(.15)
        separator = LineString([(10, 10), (10, 0)])
        circle = Point(10 if blocker else 18, 6).buffer(.6)
        obstacles = [source, separator.buffer(.075), circle]
        request = LabelRequest("owner:1:1", "邻村一组", (10, 6), 2, 4, 110,
                               allowed_region=box(8, 5, 12, 7), allow_leader=False,
                               max_distance=10)
        record = None if full_context else {"anchor": (10, 0), "kind": "schematic_extension",
                                            "neighbor_oids": [1, 2], "non_measurement_boundary": True}
        bounds = box(-1, -1, 21, 11)
        strict, missing = layout_labels([request], obstacles, bounds, .2)
        self.assertFalse(strict)
        self.assertEqual(missing[0]["key"], request.key)
        return request, obstacles, bounds, separator, record

    def test_separator_gap_allows_fenced_owner_preserving_source_and_contact_stub(self):
        request, obstacles, bounds, separator, record = self._separator_gap_case()
        original = [geometry.wkb for geometry in obstacles]
        placed, missing, final_obstacles, lines, report = converter.layout_with_separator_gaps(
            [request], obstacles, bounds, .2, [separator], [record], 1)
        self.assertFalse(missing)
        self.assertEqual([label.key for label in placed], [request.key])
        self.assertEqual(obstacles[0].wkb, original[0])
        self.assertEqual(final_obstacles[0].wkb, original[0])
        self.assertEqual(final_obstacles[-1].wkb, original[-1])
        self.assertLess(unary_union(lines).length, separator.length)
        self.assertTrue(unary_union(lines).buffer(1e-9).covers(LineString([(10, 0), (10, 3)])))
        self.assertGreater(unary_union(lines).distance(placed[0].box), .2)
        audit = converter.audit_placements(placed, final_obstacles, bounds, .2, [request])
        self.assertEqual(audit["text_obstacle_collisions"], 0)
        self.assertEqual(audit["outside_allowed_region"], 0)

    def test_separator_gap_cannot_remove_unrelated_point_circle(self):
        request, obstacles, bounds, separator, record = self._separator_gap_case(blocker=True)
        originals = [geometry.wkb for geometry in obstacles]
        placed, missing, final_obstacles, _, _ = converter.layout_with_separator_gaps(
            [request], obstacles, bounds, .2, [separator], [record], 1)
        self.assertFalse(placed)
        self.assertEqual(missing[0]["key"], request.key)
        self.assertEqual(final_obstacles[0].wkb, originals[0])
        self.assertEqual(final_obstacles[-1].wkb, originals[-1])
        self.assertEqual([geometry.wkb for geometry in obstacles], originals)

    def test_full_context_with_no_editable_source_cannot_be_cut(self):
        request, obstacles, bounds, separator, record = self._separator_gap_case(full_context=True)
        placed, missing, final_obstacles, lines, _ = converter.layout_with_separator_gaps(
            [request], obstacles, bounds, .2, [separator], [record], 1)
        self.assertFalse(placed)
        self.assertEqual(missing[0]["key"], request.key)
        self.assertTrue(unary_union(lines).equals(separator))
        self.assertEqual(final_obstacles[1].wkb, obstacles[1].wkb)

    def test_separator_protected_stub_cannot_be_masked_for_owner(self):
        request, obstacles, bounds, separator, record = self._separator_gap_case()
        request.anchor = (10, 3)
        request.allowed_region = box(8, 2, 12, 4)
        placed, missing, final_obstacles, lines, report = converter.layout_with_separator_gaps(
            [request], obstacles, bounds, .2, [separator], [record], 1)
        self.assertFalse(placed)
        self.assertEqual(missing[0]["key"], request.key)
        self.assertFalse(report["accepted"])
        self.assertTrue(unary_union(lines).buffer(1e-9).covers(LineString([(10, 0), (10, 3)])))
        self.assertEqual(final_obstacles[0].wkb, obstacles[0].wkb)

    def test_accepted_separator_gaps_match_written_dxf_and_exported_obstacles(self):
        target = {"oid": 0, "geometry": box(0, 0, 100, 100),
                  "attributes": {"ZDTYBM": "TARGET", "QLRMC": "本宗"}}
        neighbor = {"oid": 1, "geometry": box(100, 0, 140, 100),
                    "attributes": {"QLRMC": "东侧村一组"}}
        source = target["geometry"].wkb
        frame = converter.map_frame(target["geometry"], converter.load_profile())[1]
        # A dense editable display fence prevents the entire owner envelope
        # fitting anywhere. Clip to the actual map window, as real context is.
        separators = [{"geometry": LineString([(-200, y), (300, y)]).intersection(frame),
                       "kind": "neighbor_boundary", "anchor": (100, y)}
                      for y in range(-80, 181, 2) if frame.bounds[1] < y < frame.bounds[3]]
        context = {"separators": separators, "contacts": [{"oid": 1, "relation": "shared_edge",
                    "part": 0, "ring": 0, "confirmed": True,
                    "contact_geometry": LineString([(100, 0), (100, 100)])}],
                   "label_regions": [{"oid": 1, "geometry": neighbor["geometry"],
                                      "relation": "shared_edge", "part": 0, "ring": 0}],
                   "uncovered_regions": []}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gaps.dxf"
            result = converter.annotate([target, neighbor], target, [], path, "controls",
                                        render=False, context=context)
            document = converter.ezdxf.readfile(str(path))
            exported = converter.json.loads(path.with_suffix(".layout.json").read_text(encoding="utf-8"))
        report = result["separator_annotation_gaps"]
        self.assertTrue(report["accepted"])
        self.assertTrue(report["changes"])
        self.assertFalse(result["unplaced"])
        expected = [record["geometry"] for record in separators]
        for change in report["changes"]:
            expected[change["separator_index"]] = shape(change["display_geometry"])
            self.assertTrue(shape(change["display_geometry"]).buffer(1e-8).covers(
                shape(change["protected_geometry"])))
        for change in result.get('separator_length_review', []):
            if change.get('changed'):
                expected[change['separator_index']] = shape(change['display_geometry'])
        for change in result.get('separator_fragment_cleanup', []):
            expected[change['separator_index']] = shape(change['display_geometry'])
        actual = unary_union([LineString(entity.get_points("xy")) for entity in
                              document.modelspace().query('LWPOLYLINE[layer=="NEIGHBOR_SEPARATOR"]')])
        self.assertLess(actual.symmetric_difference(unary_union(expected)).length, 1e-8)
        unit = result["scale"] / 1000
        for index, line in enumerate(expected):
            self.assertTrue(shape(exported["obstacles"][index + 1]).equals(line.buffer(converter.SEPARATOR_HALF_MM * unit)))
        self.assertEqual(converter.verify_geometry(document, [target])["max_coordinate_error_m"], 0)
        self.assertEqual(target["geometry"].wkb, source)

    def test_owner_alternate_contact_keeps_existing_label_and_source_obstacles(self):
        source_ring = box(0, -5, 20, 0)
        source = source_ring.boundary.buffer(.05)
        # The initial confirmed contact point is inside an unrelated circle;
        # this symbol must not receive an own-obstacle exemption.
        circle = Point(2, 0).buffer(.7)
        obstacles = [source, circle]
        originals = [geometry.wkb for geometry in obstacles]
        contact = LineString([(0, 0), (20, 0)])
        owner = LabelRequest("owner:1:1", "东村一组", (2, 0), 2, 4, 110,
                             own_obstacles=(0,), max_distance=20,
                             allowed_region=box(7.5, 3.5, 12.5, 6.5), peripheral_ring=source_ring.exterior)
        fixed = LabelRequest("point:J1", "J1", (17, 5), 1, 1, 100,
                             allowed_region=box(16.5, 4.5, 17.5, 5.5), allow_leader=False)
        placed, missing = layout_labels([owner, fixed], obstacles, box(-2, -6, 22, 12), .1)
        self.assertEqual([label.key for label in placed], [fixed.key])
        self.assertEqual(missing[0]["key"], owner.key)
        frozen = placed[0]
        requests, final, missing, changes = converter.place_owner_alternatives(
            [owner, fixed], placed, missing, obstacles, box(-2, -6, 22, 12), .1,
            {owner.key: [{"anchor": (10, 0), "own_obstacles": (0,)}]})
        self.assertFalse(missing)
        moved = next(request for request in requests if request.key == owner.key)
        self.assertEqual(moved.anchor, (10, 0))
        self.assertEqual(contact.distance(Point(moved.anchor)), 0)
        self.assertEqual(contact.distance(Point(owner.anchor)), 0)
        self.assertEqual(owner.anchor, (2, 0))
        self.assertEqual(changes[0]["previous_anchor"], owner.anchor)
        self.assertEqual(changes[0]["anchor"], moved.anchor)
        preserved = next(label for label in final if label.key == fixed.key)
        self.assertIs(preserved, frozen)
        self.assertEqual(preserved.center, (17, 5))
        self.assertIsNotNone(next(label for label in final if label.key == owner.key).leader)
        self.assertEqual([geometry.wkb for geometry in obstacles], originals)
        audit = converter.audit_placements(final, obstacles, box(-2, -6, 22, 12), .1, requests)
        self.assertFalse(any(value for value in audit.values() if isinstance(value, (int, float))))

    def test_paired_owner_box_finds_nearby_confirmed_contact_without_circle_exemption(self):
        polygon = box(0, -10, 150, 0)
        source, circle = polygon.boundary.buffer(.05), Point(130, 0).buffer(3)
        obstacles = [source, circle]
        originals = [geometry.wkb for geometry in obstacles]
        confirmed = LineString([(70, 0), (150, 0)])
        context = {"contacts": [
            {"oid": 1, "part": 0, "ring": 0, "confirmed": True,
             "relation": "shared_edge", "contact_geometry": confirmed},
            {"oid": 1, "part": 0, "ring": 0, "confirmed": False,
             "relation": "near_edge", "contact_geometry": LineString([(0, 0), (10, 0)])}]}
        contacts = converter.owner_contact_lines({"oid": 1}, context, 0, 0)
        self.assertEqual(len(contacts), 1)
        request = LabelRequest("owner:1:1", "东侧村一组", (70, 0), 2, 4, 110,
                               own_obstacles=(0,), max_distance=20,
                               allowed_region=box(120, 5, 145, 15), peripheral_ring=polygon.exterior)
        bounds = box(-5, -15, 155, 25)
        placed, missing = layout_labels([request], obstacles, bounds, .1)
        self.assertFalse(placed)
        blockers = circle.buffer(.1)
        pairs = converter.paired_owner_candidates(request, contacts, blockers, obstacles, [], [], 1)
        self.assertTrue(pairs)
        self.assertLessEqual(len(pairs), 12)
        for pair in pairs:
            self.assertLess(confirmed.distance(Point(pair["anchor"])), 1e-8)
            self.assertGreaterEqual(circle.distance(Point(pair["anchor"])), .1 - 1e-8)
            self.assertNotIn(1, pair["own_obstacles"])
            x, y = pair["preferred_centers"][0]
            rectangle = box(x - 2, y - 1, x + 2, y + 1)
            self.assertTrue(request.allowed_region.covers(rectangle))
            self.assertFalse(any(geometry.intersects(rectangle) for geometry in obstacles))
        requests, final, missing, changes = converter.place_owner_alternatives(
            [request], placed, missing, obstacles, bounds, .1, {request.key: pairs})
        self.assertFalse(missing)
        self.assertTrue(changes)
        self.assertNotEqual(requests[0].anchor, request.anchor)
        self.assertTrue(requests[0].preferred_centers)
        self.assertIn(final[0].center, requests[0].preferred_centers)
        self.assertIsNotNone(final[0].leader)
        audit = converter.audit_placements(final, obstacles, bounds, .1, requests)
        self.assertFalse(any(value for value in audit.values() if isinstance(value, (int, float))))
        self.assertEqual([geometry.wkb for geometry in obstacles], originals)

    def setUp(self):
        # Clockwise shell, counterclockwise hole, and a disjoint second part.
        shell = [(100000, 3000000), (100000, 3000020),
                 (100020, 3000020), (100020, 3000000)]
        hole = [(100005, 3000005), (100010, 3000005),
                (100010, 3000010), (100005, 3000010)]
        other = [(100030, 3000000), (100030, 3000004),
                 (100034, 3000004), (100034, 3000000)]
        self.geometry = MultiPolygon([Polygon(shell, [hole]), Polygon(other)])
        self.feature = {"oid": 7, "geometry": self.geometry, "attributes": {}}

    def test_multipart_hole_survives_saved_dxf_readback_exactly(self):
        document = converter.new_document()
        converter.write_rings(document.modelspace(), self.geometry, "PARCEL_BOUNDARY", 7)
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "rings.dxf"
            document.saveas(str(filename))
            readback = converter.ezdxf.readfile(str(filename))
        report = converter.verify_geometry(readback, [self.feature])
        self.assertEqual(report["ring_count"], 3)
        self.assertEqual(report["max_coordinate_error_m"], 0)
        entities = list(readback.modelspace().query("LWPOLYLINE"))
        self.assertEqual([e.get_xdata("PARCEL_TRIAL")[1].value for e in entities],
                         ["outer", "hole", "outer"])
        self.assertTrue(all(len(e.get_points("xy")) == 4 and e.closed for e in entities))

    def test_trial_numbers_unique_across_holes_parts_and_follow_source_order(self):
        points, reports = converter.make_control_points(self.geometry, 0)
        self.assertEqual([p["name"] for p in points], ["J%d" % i for i in range(1, 13)])
        self.assertEqual(len({p["name"] for p in points}), len(points))
        self.assertEqual(len(reports), 3)
        for part, role, ring, coords in converter.iter_rings(self.geometry):
            selected = [p for p in points if (p["part"], p["role"], p["ring"]) == (part, role, ring)]
            indices = [p["vertex_index"] for p in selected]
            self.assertEqual(len(indices), len(coords))
            self.assertEqual(indices, sorted(indices, key=lambda i: (i - indices[0]) % len(coords)))
            self.assertEqual([p["xy"] for p in selected], [coords[i] for i in indices])
        self.assertTrue(all(r["source_order_preserved"] for r in reports))

    def test_readback_verifier_rejects_displaced_source_vertex(self):
        document = converter.new_document()
        converter.write_rings(document.modelspace(), self.geometry, "PARCEL_BOUNDARY", 7)
        entity = next(iter(document.modelspace().query("LWPOLYLINE")))
        coords = list(entity.get_points("xy"))
        coords[0] = (coords[0][0] + 0.01, coords[0][1])
        entity.set_points(coords, format="xy")
        with self.assertRaisesRegex(AssertionError, "Coordinate mismatch"):
            converter.verify_geometry(document, [self.feature])

    def test_tiny_neighbor_is_counted_and_callout_retains_owner_and_parcel_id(self):
        target = {"oid": 0, "geometry": box(0, 0, 100, 100),
                  "attributes": {"ZDTYBM": "TARGET", "QLRMC": "本宗", "SCMJ": 10000}}
        neighbor = {"oid": 1, "geometry": box(100, 20, 100.02, 80),
                    "attributes": {"ZDTYBM": "NEIGHBOR_1", "QLRMC": "窄邻宗权利人"}}
        before = [item["geometry"].wkb for item in (target, neighbor)]
        profile = converter.load_profile()
        profile["drawing"]["show_neighbor_parcel_ids"] = True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tiny.dxf"
            result = converter.annotate([target, neighbor], target, [], path, "controls", render=False, profile=profile)
            document = converter.ezdxf.readfile(str(path))
            texts = [e.dxf.text for e in document.modelspace().query("TEXT")]
        self.assertGreaterEqual(result["labels_expected"], 2)
        self.assertTrue(any(item["text"] == "国有土地" for item in result["placements"]) or
                        any(item["text"] == "国有土地" for item in result["unplaced"]))
        self.assertEqual(result["collision_check"]["ring_peripheral_violations"], 0)
        # A failure remains explicit; a successful callout must keep both fields.
        owner_failures = [item for item in result["unplaced"] if item["key"].startswith("owner:1:")]
        if not owner_failures:
            self.assertIn("窄邻宗权利人", texts)
            self.assertIn("NEIGHBOR_1", texts)
        self.assertEqual(before, [item["geometry"].wkb for item in (target, neighbor)])

    def test_reference_csv_has_explicit_easting_northing_and_rejects_conflicting_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "points.csv"
            path.write_text("name,easting,northing\nJ1,35482000,3190000\nJ2,35482100,3190010\n", encoding="utf-8")
            points = converter.read_reference_points(path)
            self.assertEqual(points[0]["xy"], (35482000, 3190000))
            path.write_text("name,easting,northing\nJ1,1,2\nJ1,2,3\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                converter.read_reference_points(path)

    def test_generic_country_name_is_displayed_once_without_fake_parcel_code(self):
        target = {"oid": 0, "geometry": box(0, 0, 100, 100),
                  "attributes": {"ZDTYBM": "TARGET", "QLRMC": "本宗"}}
        neighbor = {"oid": 1, "geometry": box(100, 0, 200, 100),
                    "attributes": {"ZDTYBM": "国有", "QLRMC": "国有"}}
        before = dict(neighbor["attributes"])
        with tempfile.TemporaryDirectory() as directory:
            result = converter.annotate([target, neighbor], target, [], Path(directory) / "country.dxf",
                                        "controls", render=False)
        labels = [label for label in result["placements"] if label["key"].startswith("owner:1:")]
        self.assertEqual(len(labels), 1)
        self.assertEqual(labels[0]["text"], "国有土地")
        self.assertEqual(neighbor["attributes"], before)

    def test_same_neighbor_touching_two_parts_creates_two_owner_requests(self):
        target = {"oid": 0, "geometry": MultiPolygon([box(0, 0, 10, 10), box(20, 0, 30, 10)]),
                  "attributes": {"ZDTYBM": "TARGET", "QLRMC": "本宗"}}
        neighbor = {"oid": 1, "geometry": box(-5, -10, 35, 0),
                    "attributes": {"QLRMC": "南侧村一组"}}
        with tempfile.TemporaryDirectory() as directory:
            result = converter.annotate([target, neighbor], target, [], Path(directory) / "two_parts.dxf",
                                        "controls", render=False)
        requests = [item for item in result["placements"] + result["unplaced"]
                    if item["key"].startswith("owner:1:")]
        self.assertEqual(len(requests), 2)
        placed = [item for item in result["placements"] if item["key"].startswith("owner:1:")]
        self.assertEqual({item["part"] for item in placed}, {0, 1})

    def test_template_area_preserves_supplied_area_and_marks_geometry_fallback(self):
        profile = converter.load_profile()
        main = {"geometry": box(0, 0, 10, 10), "attributes": {"SCMJ": 99.5}}
        for source_area in (99.5, 0):
            main["attributes"]["SCMJ"] = source_area
            document, _, _, report = converter.prepare_template(converter.template_path(profile), 500, (5, 5))
            converter.new_document(profile, document)
            converter.fill_template_values(document.modelspace(), report, main, profile, 500)
            self.assertIn("100.00 平方米", [e.dxf.text for e in document.modelspace().query("TEXT")])
            self.assertEqual(report["header_area"]["basis"], "computed_geometry")
            self.assertEqual(main["attributes"]["SCMJ"], source_area)

    def test_two_hole_neighbors_use_their_own_contact_anchors(self):
        target = {"oid": 0, "geometry": Polygon(box(0, 0, 200, 200).exterior.coords,
                                                   [box(50, 50, 150, 150).exterior.coords]),
                  "attributes": {"ZDTYBM": "TARGET", "QLRMC": "本宗"}}
        west = {"oid": 1, "geometry": box(50, 50, 100, 150), "attributes": {"QLRMC": "西侧村一组"}}
        east = {"oid": 2, "geometry": box(100, 50, 150, 150), "attributes": {"QLRMC": "东侧村二组"}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hole_mosaic.dxf"
            result = converter.annotate([target, west, east], target, [], path, "controls", render=False)
            requests = converter.json.loads(path.with_suffix(".layout.json").read_text(encoding="utf-8"))["requests"]
        owners = [item for item in requests if item["key"].startswith(("owner:1:", "owner:2:"))]
        self.assertEqual(len(owners), 2)
        self.assertNotEqual(owners[0]["anchor"], owners[1]["anchor"])
        for item, neighbor in zip(owners, (west, east)):
            self.assertLess(neighbor["geometry"].boundary.distance(converter.Point(item["anchor"])), 1e-8)
        self.assertEqual(len([item for item in result["placements"]
                              if item["key"].startswith(("owner:1:", "owner:2:"))]), 2)
        self.assertEqual(result["collision_check"]["leader_leader_collisions"], 0)

    def test_owner_can_attach_to_its_specific_point_when_circles_cover_the_contact(self):
        hole = box(988, 988, 1012, 1012)
        target = {"oid": 0, "geometry": Polygon(box(0, 0, 2000, 2000).exterior.coords, [hole.exterior.coords]),
                  "attributes": {"ZDTYBM": "TARGET", "QLRMC": "本宗"}}
        neighbor = {"oid": 1, "geometry": hole, "attributes": {"QLRMC": "孔内村一组"}}
        points = [{"name": "J%d" % (i + 1), "xy": xy, "part": 0, "ring": 1}
                  for i, xy in enumerate(list(hole.exterior.coords)[:-1])]
        profile = converter.load_profile()
        # Hold the circle/contact ratio fixed for this anchor-specific test.
        profile['drawing']['side_margin_mm'] = 20
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "covered_contact.dxf"
            result = converter.annotate([target, neighbor], target, points, path, "controls", render=False,
                                        scale_override=15000, profile=profile)
            requests = converter.json.loads(path.with_suffix(".layout.json").read_text(encoding="utf-8"))["requests"]
        owners = [item for item in result["placements"] if item["key"].startswith("owner:1:")]
        self.assertEqual(len(owners), 1)
        self.assertIn(owners[0]["owner_anchor_point"], {p["name"] for p in points})
        request = next(item for item in requests if item["key"] == owners[0]["key"])
        self.assertEqual(len(request["own_obstacles"]), 2)
        self.assertEqual(result["collision_check"]["leader_obstacle_collisions"], 0)


if __name__ == "__main__":
    unittest.main()
