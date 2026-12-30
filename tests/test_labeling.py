"""Geometry-level regression tests for trial label layout."""
import sys
import unittest
import csv
from pathlib import Path

from shapely.geometry import Point, LineString, Polygon, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from labeling import LabelRequest, layout_labels, leader_obstacle_conflicts, peripheral_region


class LabelLayoutTests(unittest.TestCase):
    def test_candidate_budget_can_include_clear_space_at_the_offset_limit(self):
        requests=[LabelRequest('fixed','fixed',(0,0),4,4,200,allow_leader=False,
            max_distance=0,critical=True),
            LabelRequest('dense','dense',(0,0),1,1,100,allow_leader=False,max_distance=10,
                preferred_centers=tuple((i/1000,0) for i in range(600))+((10,0),),preferred_only=True)]
        bounds=box(-20,-20,20,20)
        _,missing=layout_labels(requests,[],bounds,.1,candidate_limit=16)
        self.assertEqual([row['key'] for row in missing],['dense'])
        labels,missing=layout_labels(requests,[],bounds,.1,candidate_limit=16,candidate_spread=True)
        self.assertFalse(missing)
        self.assertEqual(next(p.center for p in labels if p.key=='dense'),(10,0))

    def test_seeded_repacking_moves_an_existing_label_to_preserve_both(self):
        from labeling import PlacedLabel
        requests=[LabelRequest('A','A',(2,2),1,1,100,allow_leader=False,
            preferred_centers=((2,2),(8,8)),preferred_only=True),
            LabelRequest('B','B',(2,2),1,1,100,allow_leader=False,
            preferred_centers=((2,2),),preferred_only=True)]
        seed=PlacedLabel('A','A',(2,2),1,1,0,box(1.5,1.5,2.5,2.5),None,0)
        labels,missing=layout_labels(requests,[],box(0,0,10,10),.1,search_rounds=1,
            improve_budget=20,initial_placements=[seed],pair_conflicts=lambda a,b:False)
        self.assertFalse(missing)
        self.assertEqual({p.key:p.center for p in labels},{'A':(8,8),'B':(2,2)})

    def test_dense_j_can_use_clear_center_alignment_without_moving_inside_ring(self):
        from labeling import near_anchor_association_valid,LayoutContext,_candidates
        ring=box(-10,-10,10,0)
        request=LabelRequest('point:J2','J2',(0,0),1,2.2,100,allow_leader=False,
            no_leader_distance=8,max_distance=8,association_group='boundary_points:0:0',
            peripheral_ring=ring.exterior,preferred_centers=((0,1.5),))
        rectangle=box(-1.1,1,1.1,2)
        peers=[(-.9,0),(.9,0)]
        self.assertTrue(near_anchor_association_valid(rectangle,request,peers,.1))
        context=LayoutContext([],0)
        candidates=list(_candidates(request,context.tree,context.buffered,box(-10,-10,10,10),.1,peers))
        self.assertTrue(any(p.center==(0,1.5) for p in candidates))
        self.assertFalse(near_anchor_association_valid(box(.1,1,2.3,2),request,peers,.1))
        self.assertFalse(near_anchor_association_valid(box(-1.1,7,1.1,8),request,peers,.1))

    def test_center_alignment_cannot_jump_across_its_own_concave_ring(self):
        from labeling import near_anchor_association_valid
        ring=Polygon([(0,0),(6,0),(6,6),(4,6),(4,2),(2,2),(2,6),(0,6)])
        request=LabelRequest('point:J1','J1',(2,3),1,2,100,allow_leader=False,
            no_leader_distance=8,association_group='boundary_points:0:0',peripheral_ring=ring.exterior)
        self.assertFalse(near_anchor_association_valid(box(6.1,2.5,8.1,3.5),request,[(2,2.5),(2,3.5)],.1))

    def test_concave_notch_uses_bounded_dogleg_without_boundary_reentry(self):
        ring = Polygon([(0, 0), (6, 0), (6, 6), (4, 6), (4, 2), (2, 2), (2, 6), (0, 6)])
        obstacles = [ring.boundary.buffer(.05), Point(2, 3).buffer(.2)]
        request = LabelRequest("J", "J", (2, 3), 2, 2, 100, preferred_angles=(0,),
                               max_distance=10, own_obstacles=(0, 1),
                               allowed_region=box(6.5, 6.5, 8.5, 8.5),
                               preferred_centers=((7.5, 7.5),), peripheral_ring=ring.exterior)
        self.assertTrue(leader_obstacle_conflicts(LineString([(2, 3), (6.5, 6.5)]),
                                                 request.anchor, obstacles, (0, 1), .1))
        placed, missing = layout_labels([request], obstacles, box(-1, -1, 10, 10), .1)
        self.assertFalse(missing)
        leader = placed[0].leader
        self.assertGreater(len(leader.coords), 2)
        self.assertLessEqual(len(leader.coords), 4)
        self.assertLessEqual(leader.length, 20)
        self.assertFalse(leader_obstacle_conflicts(leader, request.anchor, obstacles, (0, 1), .1))
        self.assertEqual(leader.intersection(ring).length, 0)
        # The only open route is blocked by this unrelated obstacle: no own
        # departure exception may waive it, even though it is near the anchor.
        blocked, missing = layout_labels([request], obstacles + [box(2.15, 4, 3.9, 5)],
                                         box(-1, -1, 10, 10), .1)
        self.assertFalse(blocked)
        self.assertEqual(missing[0]["key"], "J")

    def test_bent_own_departure_is_connected_but_reentry_is_forbidden(self):
        own = Point(0, 0).buffer(2)
        departure = LineString([(0, 0), (1, 0), (1, 3)])
        self.assertFalse(leader_obstacle_conflicts(departure, (0, 0), [own], (0,), .1))
        self.assertTrue(leader_obstacle_conflicts(departure, (0, 0),
                                                 [own, Point(1, 2.5).buffer(.1)], (0,), .1))
        reentry = LineString([(0, 0), (3, 0), (3, 3), (0, 3), (0, 1)])
        self.assertTrue(leader_obstacle_conflicts(reentry, (0, 0), [own], (0,), .1))

    def test_shell_and_hole_peripheries_are_outside_their_own_polygons(self):
        shell, hole = box(0, 0, 20, 20), box(8, 8, 12, 12)
        original = (shell.wkb, hole.wkb)
        bounds = box(-10, -10, 30, 30)
        shell_band = peripheral_region(shell.exterior, bounds, 4)
        hole_band = peripheral_region(hole.exterior, bounds, 3).intersection(shell)
        self.assertTrue(shell_band.covers(box(20.5, 8, 22, 10)))
        self.assertFalse(shell_band.covers(box(19.5, 8, 21, 10)))
        self.assertTrue(hole_band.covers(box(9, 12.5, 11, 14)))
        self.assertFalse(hole_band.covers(box(9, 11.5, 11, 13)))
        self.assertEqual(shell_band.intersection(shell).area, 0)
        self.assertEqual(hole_band.intersection(hole).area, 0)
        self.assertEqual((shell.wkb, hole.wkb), original)

    def test_hole_point_box_cannot_cross_into_hole(self):
        shell, hole = box(0, 0, 20, 20), box(8, 8, 12, 12)
        bounds = box(-10, -10, 30, 30)
        region = peripheral_region(hole.exterior, bounds, 4).intersection(shell)
        request = LabelRequest("hole:J7", "J7", (10, 12), 1, 2, 100,
                               allowed_region=region, peripheral_ring=hole.exterior,
                               own_obstacles=(0, 1), max_distance=6)
        placed, missing = layout_labels([request], [hole.boundary, Point(10, 12).buffer(0.3)], bounds, 0.1)
        self.assertFalse(missing)
        self.assertTrue(region.covers(placed[0].box))
        self.assertEqual(placed[0].box.intersection(hole).area, 0)

    def test_along_ring_motion_finds_peripheral_slot_when_radial_direction_is_blocked(self):
        polygon = box(0, 0, 20, 20)
        bounds = box(-10, -10, 30, 30)
        region = peripheral_region(polygon.exterior, bounds, 4)
        request = LabelRequest("group", "东风村\n幸福组", (10, 20), 1, 1, 80,
                               preferred_angles=(90,), allowed_region=region,
                               allow_leader=False, max_distance=8)
        obstacles = [polygon.boundary, box(9, 20.1, 11, 30)]
        placed, missing = layout_labels([request], obstacles, bounds, 0.1)
        self.assertFalse(placed)
        self.assertTrue(missing)
        request.peripheral_ring = polygon.exterior
        placed, missing = layout_labels([request], obstacles, bounds, 0.1)
        self.assertFalse(missing)
        self.assertTrue(region.covers(placed[0].box))
        self.assertEqual(placed[0].text, request.text)
        self.assertEqual((placed[0].height, placed[0].width), (1, 1))
        self.assertLessEqual(Point(placed[0].center).distance(Point(request.anchor)), 8)

    def test_other_ring_exclusion_rejects_pal_seed_in_wrong_ring(self):
        first, second = box(0, 0, 4, 4), box(5, 0, 8, 4)
        bounds = box(-10, -10, 20, 20)
        region = peripheral_region(first.exterior, bounds, 6, excluded_regions=[second])
        request = LabelRequest("J1", "J1", (4, 2), 1, 1, 100, allowed_region=region,
                               peripheral_ring=first.exterior, allow_leader=False,
                               max_distance=5, preferred_centers=((6.5, 2),))
        placed, missing = layout_labels([request], [], bounds, 0.1)
        self.assertFalse(missing)
        self.assertNotEqual(placed[0].center, (6.5, 2))
        self.assertEqual(placed[0].box.intersection(second).area, 0)
        # The explicit ring is a second guard even if a caller accidentally
        # supplies a broader region or an obsolete PAL seed inside the ring.
        request.allowed_region = bounds
        request.preferred_centers = ((2, 2),)
        placed, missing = layout_labels([request], [], bounds, 0.1)
        self.assertFalse(missing)
        self.assertNotEqual(placed[0].center, (2, 2))
        self.assertEqual(placed[0].box.intersection(first).area, 0)
        with self.assertRaisesRegex(ValueError, "closed"):
            peripheral_region(LineString([(0, 0), (4, 0), (4, 4)]), bounds, 2)

    def test_labels_are_inside_frame_and_clear_of_each_other(self):
        frame = box(0, 0, 30, 30)
        anchors = [(7, 7), (10, 7), (13, 7), (7, 13), (10, 13)]
        obstacles = [Point(p).buffer(0.25) for p in anchors]
        requests = [LabelRequest(str(i), "J" + str(i), p, 1, 3, 10,
                                 rotation=30, max_distance=10, own_obstacles=(i,))
                    for i, p in enumerate(anchors)]
        placed, missing = layout_labels(requests, obstacles, frame, 0.2)
        self.assertFalse(missing)
        self.assertEqual(len(placed), len(requests))
        for i, label in enumerate(placed):
            self.assertTrue(frame.covers(label.box))
            self.assertTrue(all(label.box.distance(o) > 0.2 for o in obstacles))
            for other in placed[:i]:
                self.assertGreater(label.box.distance(other.box), 0.2)
                if other.leader is not None:
                    self.assertGreater(label.box.distance(other.leader), 0.2)
                if label.leader is not None:
                    self.assertGreater(label.leader.distance(other.box), 0.2)
                    if other.leader is not None:
                        self.assertGreater(label.leader.distance(other.leader), 0.2)

    def test_impossible_labels_reported_without_omission(self):
        requests = [LabelRequest(str(i), "full", (1, 1), 3, 5, i) for i in range(4)]
        placed, missing = layout_labels(requests, [], box(0, 0, 2, 2), 0.2)
        self.assertEqual(placed, [])
        self.assertEqual({m["key"] for m in missing}, {r.key for r in requests})
        self.assertTrue(all(m["reason"] for m in missing))

    def test_leader_does_not_cross_distant_obstacle(self):
        # Only east is permitted. All admissible text lies beyond the wall,
        # so the leader cannot reach it after leaving its own anchor zone.
        requests = [LabelRequest("J1", "J1", (1, 5), 1, 2, 1,
                                 preferred_angles=(0,), max_distance=8)]
        obstacles = [box(0, 0, 3, 10), LineString([(4, 0), (4, 10)])]
        placed, missing = layout_labels(requests, obstacles, box(0, 0, 12, 10), 0.1)
        self.assertFalse(placed)
        self.assertEqual(missing[0]["key"], "J1")

    def test_priority_is_stable_and_duplicates_rejected(self):
        requests = [LabelRequest("low", "low", (5, 5), 2, 4, 1, max_distance=0),
                    LabelRequest("high", "high", (5, 5), 2, 4, 9, max_distance=0)]
        placed, missing = layout_labels(requests, [], box(0, 0, 10, 10), 0.1)
        self.assertEqual([p.key for p in placed], ["high"])
        self.assertEqual([m["key"] for m in missing], ["low"])
        with self.assertRaises(ValueError):
            layout_labels([requests[0], requests[0]], [], box(0, 0, 10, 10), 0.1)

    def test_nearby_unrelated_symbol_is_not_exempt(self):
        obstacles = [Point(0, 0).buffer(0.1), Point(0.3, 0).buffer(0.05)]
        leader = LineString([(0, 0), (2, 0)])
        self.assertTrue(leader_obstacle_conflicts(leader, (0, 0), obstacles, (0,), 0.1))
        self.assertFalse(leader_obstacle_conflicts(leader, (0, 0), obstacles[:1], (0,), 0.1))

    def test_reordering_recovers_required_label_without_shrinking(self):
        requests = [LabelRequest("flexible", "A", (2, 2), 1, 2, 100,
                                 allow_leader=False, max_distance=3),
                    LabelRequest("fixed", "B", (2, 2), 1, 2, 100,
                                 allow_leader=False, max_distance=0)]
        single, _ = layout_labels(requests, [], box(0, 0, 6, 6), 0.1, search_rounds=1)
        placed, missing = layout_labels(requests, [], box(0, 0, 6, 6), 0.1)
        self.assertEqual(len(single), 1)
        self.assertFalse(missing)
        self.assertEqual({p.key for p in placed}, {"fixed", "flexible"})
        self.assertTrue(all(p.height == 1 and p.width == 2 for p in placed))

    def test_pal_seeds_use_same_strict_obstacle_and_region_checks(self):
        request = LabelRequest("seed", "A", (2, 2), 1, 2, 100, max_distance=6,
                               allow_leader=False, allowed_region=box(0, 0, 10, 5),
                               preferred_centers=((4, 2), (7, 2)))
        placed, missing = layout_labels([request], [box(3, 1, 5, 3)], box(0, 0, 10, 10), 0.1)
        self.assertFalse(missing)
        self.assertEqual(placed[0].center, (7, 2))

    def test_near_unambiguous_point_label_has_no_leader(self):
        request = LabelRequest("J1", "J1", (0, 0), 1, 2, 100, max_distance=4,
                               own_obstacles=(0,), no_leader_distance=2,
                               association_group="points", preferred_centers=((2, 0),))
        placed, missing = layout_labels([request], [Point(0, 0).buffer(0.5)], box(-5, -5, 5, 5), 0.1)
        self.assertFalse(missing)
        self.assertIsNone(placed[0].leader)
        self.assertLessEqual(placed[0].box.distance(Point(request.anchor)), 2)

    def test_nearer_peer_anchor_forces_leader(self):
        # The second request is intentionally too large to place, but remains
        # a real competing anchor when deciding whether J1 may omit its line.
        request = LabelRequest("J1", "J1", (0, 0), 1, 1, 100, max_distance=3,
                               preferred_angles=(0,), own_obstacles=(0,),
                               no_leader_distance=3, association_group="points")
        peer = LabelRequest("J2", "J2", (1, 0), 50, 50, 10,
                            association_group="points", max_distance=0)
        placed, _ = layout_labels([request, peer], [Point(0, 0).buffer(0.4)], box(-5, -5, 5, 5), 0.1)
        self.assertEqual(len(placed), 1)
        self.assertIsNotNone(placed[0].leader)

    def test_far_movement_retains_leader(self):
        request = LabelRequest("J1", "J1", (0, 0), 1, 1, 100, max_distance=5,
                               own_obstacles=(0,), no_leader_distance=1,
                               allowed_region=box(3, -2, 6, 2), preferred_angles=(0,))
        placed, missing = layout_labels([request], [Point(0, 0).buffer(0.5)], box(-6, -6, 6, 6), 0.1)
        self.assertFalse(missing)
        self.assertIsNotNone(placed[0].leader)

    def test_zero_threshold_preserves_existing_leader_behavior(self):
        request = LabelRequest("J1", "J1", (0, 0), 1, 1, 100, max_distance=3,
                               own_obstacles=(0,), no_leader_distance=0)
        placed, missing = layout_labels([request], [Point(0, 0).buffer(0.5)], box(-5, -5, 5, 5), 0.1)
        self.assertFalse(missing)
        self.assertIsNotNone(placed[0].leader)

    def test_own_boundary_cannot_be_reentered(self):
        obstacle = Polygon([(0, 0), (4, 0), (4, 4), (0, 4)]).boundary
        self.assertTrue(leader_obstacle_conflicts(LineString([(0, 2), (6, 2)]),
                                                 (0, 2), [obstacle], (0,), 0.1))

    def test_multiline_owner_cannot_escape_its_narrow_hole(self):
        hole = box(0, 0, 1.5, 12)
        request = LabelRequest("owner", "long\nowner", (0.75, 6), 4, 3, 20,
                               allowed_region=hole, allow_leader=False)
        placed, missing = layout_labels([request], [], box(-20, -20, 20, 20), 0.1)
        self.assertFalse(placed)
        self.assertEqual(missing[0]["key"], "owner")
        request.width = 1
        placed, missing = layout_labels([request], [], box(-20, -20, 20, 20), 0.1)
        self.assertFalse(missing)
        self.assertTrue(hole.covers(placed[0].box))
        self.assertEqual(placed[0].center, request.anchor)

    def test_rotated_owner_entire_box_stays_inside_concave_region(self):
        region = Polygon([(0, 0), (12, 0), (12, 3), (3, 3), (3, 12), (0, 12)])
        request = LabelRequest("owner", "owner", (2, 2), 1, 3, 20, rotation=45,
                               allowed_region=region, allow_leader=False, max_distance=5)
        placed, missing = layout_labels([request], [], box(-1, -1, 15, 15), 0.1)
        self.assertFalse(missing)
        self.assertTrue(region.covers(placed[0].box))

    def test_real_92_points_are_accounted_for_without_shrinking(self):
        # Frozen first-trial candidate set: the original 1:5000 drawing has
        # 92 candidates and four missing point labels. Use its actual metre
        # coordinates, 2.5 mm font, 3.5 mm occupancy and 2 mm point circles.
        root = Path(__file__).resolve().parents[1]
        with (root / "tests/fixtures/real92_control_points.csv").open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        anchors = [(float(r["Y东坐标_m"]), float(r["X北坐标_m"])) for r in rows]
        self.assertEqual(len(anchors), 92)
        from PIL import ImageFont
        font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 1000)
        cap = font.getbbox("X")
        requests = [LabelRequest(r["试编点号"], r["试编点号"], p, 17.5,
                                 font.getlength(r["试编点号"]) / (cap[3] - cap[1]) * 12.5 * 1.08,
                                 100, max_distance=90, own_obstacles=(i,))
                    for i, (r, p) in enumerate(zip(rows, anchors))]
        obstacles = [Point(p).buffer(5) for p in anchors]
        xs, ys = zip(*anchors)
        bounds = box(min(xs) - 100, min(ys) - 100, max(xs) + 100, max(ys) + 100)
        single, _ = layout_labels(requests, obstacles, bounds, 2, search_rounds=1)
        placed, missing = layout_labels(requests, obstacles, bounds, 2)
        self.assertGreaterEqual(len(placed), len(single))
        self.assertEqual({p.key for p in placed} | {m["key"] for m in missing}, {r.key for r in requests})
        self.assertFalse({p.key for p in placed} & {m["key"] for m in missing})
        for i, label in enumerate(placed):
            self.assertEqual(label.height, 17.5)
            self.assertTrue(bounds.covers(label.box))
            request = next(r for r in requests if r.key == label.key)
            self.assertFalse(leader_obstacle_conflicts(label.leader, request.anchor, obstacles,
                                                      request.own_obstacles, 2))
            for previous in placed[:i]:
                self.assertGreater(label.box.distance(previous.box), 2)


if __name__ == "__main__":
    unittest.main()
