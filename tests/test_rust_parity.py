"""Parity tests ensuring Rust `parcel_fast` matches Python fallback behavior."""
import sys
import unittest
from pathlib import Path
from unittest import mock

from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code"))

import labeling
import owner_groups
import rust_accel


class RustParityTests(unittest.TestCase):
    def test_rust_extension_loaded(self):
        self.assertTrue(rust_accel.HAS_RUST)

    def test_unled_candidates_parity_with_ring_and_association(self):
        bounds = box(0.0, 0.0, 200.0, 200.0)
        outer = Polygon([(40, 40), (160, 40), (160, 160), (40, 160)])
        hole = Polygon([(80, 80), (120, 80), (120, 120), (80, 120)])
        parcel = Polygon(outer.exterior.coords, [hole.exterior.coords])
        obstacles = [
            parcel,
            box(55.0, 15.0, 75.0, 35.0),
            LineString([(20.0, 100.0), (180.0, 100.0)]),
        ]
        clearance = 1.2
        ctx = labeling.LayoutContext(obstacles, clearance)

        allowed = bounds.difference(parcel)
        req1 = labeling.LabelRequest(
            key="n1",
            text="A村一组",
            anchor=(100.0, 40.0),
            height=4.0,
            width=16.0,
            priority=2,
            max_distance=30.0,
            allowed_region=allowed,
            allow_leader=False,
            preferred_centers=((100.0, 30.0), (125.0, 30.0)),
            no_leader_distance=20.0,
            peripheral_ring=outer.exterior,
            association_geometry=LineString([(40.0, 40.0), (160.0, 40.0)]),
            position_step=4.0,
        )
        req2 = labeling.LabelRequest(
            key="n2",
            text="B村二组",
            anchor=(40.0, 100.0),
            height=4.0,
            width=16.0,
            priority=2,
            max_distance=30.0,
            allowed_region=allowed,
            allow_leader=False,
            no_leader_distance=20.0,
            association_geometry=LineString([(40.0, 40.0), (40.0, 160.0)]),
            position_step=4.0,
        )
        peers = labeling.association_peers(req1, [req1, req2])

        cands_rust = list(
            labeling._candidates(
                req1, ctx.tree, ctx.buffered, bounds, clearance, peers, obstacle_context=ctx
            )
        )
        with mock.patch.object(rust_accel, "HAS_RUST", False):
            cands_py = list(
                labeling._candidates(
                    req1, ctx.tree, ctx.buffered, bounds, clearance, peers, obstacle_context=ctx
                )
            )

        self.assertGreater(len(cands_rust), 0)
        self.assertEqual(
            [(round(c.center[0], 6), round(c.center[1], 6), round(c.distance, 6)) for c in cands_rust],
            [(round(c.center[0], 6), round(c.center[1], 6), round(c.distance, 6)) for c in cands_py],
        )

    def test_unled_candidates_parity_with_multi_hole_obstacle(self):
        from shapely.ops import unary_union
        bounds = box(-10.0, -10.0, 30.0, 20.0)
        free = unary_union([box(-2.7, 2.2, 0.0, 4.2), box(-2.2, 4.3, -0.2, 6.3)])
        geom = box(0.0, 0.0, 20.0, 4.0)
        obstacles = [bounds.difference(free)]
        clearance = 0.1
        ctx = labeling.LayoutContext(obstacles, clearance)
        req = labeling.LabelRequest(
            key="point:J2", text="J2", anchor=(0.0, 0.0),
            height=1.0, width=2.2, priority=150,
            allow_leader=False, max_distance=8.0, no_leader_distance=8.0,
            peripheral_ring=geom.exterior, allowed_region=bounds.difference(geom),
            position_step=0.5,
        )
        cands_rust = list(labeling._candidates(req, ctx.tree, ctx.buffered, bounds, clearance, (), obstacle_context=ctx))
        with mock.patch.object(rust_accel, "HAS_RUST", False):
            cands_py = list(labeling._candidates(req, ctx.tree, ctx.buffered, bounds, clearance, (), obstacle_context=ctx))
        self.assertEqual(
            [(round(c.center[0], 6), round(c.center[1], 6), round(c.distance, 6)) for c in cands_rust],
            [(round(c.center[0], 6), round(c.center[1], 6), round(c.distance, 6)) for c in cands_py],
        )

    def test_solve_layout_parity_with_seeds_and_augment(self):
        bounds = box(0.0, 0.0, 100.0, 100.0)
        obstacles = [box(45.0, 45.0, 55.0, 55.0)]
        clearance = 1.0
        ctx = labeling.LayoutContext(obstacles, clearance)

        requests = []
        # Crowded cluster of 10 requests with varying priorities/critical flags
        coords = [
            (20, 20, True, True, 3),
            (23, 20, False, True, 2),
            (26, 20, False, True, 2),
            (20, 24, False, False, 1),
            (23, 24, False, True, 2),
            (65, 65, False, True, 3),
            (68, 65, False, True, 2),
            (71, 65, False, False, 1),
            (80, 20, True, True, 3),
            (82, 22, False, True, 2),
        ]
        for idx, (x, y, crit, req_f, prio) in enumerate(coords):
            requests.append(
                labeling.LabelRequest(
                    key=f"J{idx+1}",
                    text=f"J{idx+1}",
                    anchor=(float(x), float(y)),
                    height=3.0,
                    width=5.0,
                    priority=prio,
                    max_distance=18.0,
                    critical=crit,
                    required=req_f,
                    position_step=3.0,
                )
            )

        seed = [
            labeling.PlacedLabel(
                "J1", "J1", (20.0, 20.0), 3.0, 5.0, 0.0,
                box(17.5, 18.5, 22.5, 21.5), None, 0.0
            )
        ]

        placed_rust, unplaced_rust = labeling.layout_labels(
            requests, obstacles, bounds, clearance,
            search_rounds=3, candidate_limit=32, improve_budget=120,
            obstacle_context=ctx, initial_placements=seed,
        )
        with mock.patch.object(rust_accel, "HAS_RUST", False):
            placed_py, unplaced_py = labeling.layout_labels(
                requests, obstacles, bounds, clearance,
                search_rounds=3, candidate_limit=32, improve_budget=120,
                obstacle_context=ctx, initial_placements=seed,
            )

        sig_rust = sorted((p.key, round(p.center[0], 6), round(p.center[1], 6)) for p in placed_rust)
        sig_py = sorted((p.key, round(p.center[0], 6), round(p.center[1], 6)) for p in placed_py)
        self.assertEqual(sig_rust, sig_py)
        self.assertEqual(
            sorted(u["key"] for u in unplaced_rust),
            sorted(u["key"] for u in unplaced_py),
        )

    def test_route_filter_parity(self):
        bounds = box(0.0, 0.0, 200.0, 200.0)
        boundary = LineString([(20, 50), (180, 50), (180, 150), (20, 150), (20, 50)])
        own_circle = Point(60.0, 50.0).buffer(0.8, quad_segs=4)
        blocker = box(85.0, 60.0, 105.0, 95.0)
        hard = [own_circle, blocker]
        ring_mask = Polygon([(20, 50), (180, 50), (180, 150), (20, 150)]).buffer(0.55, quad_segs=4).difference(
            Polygon([(20, 50), (180, 50), (180, 150), (20, 150)]).buffer(-0.55, quad_segs=4)
        )
        rings = [ring_mask]
        tree = [LineString([(120.0, 110.0), (150.0, 130.0)])]
        head = (60.0, 50.0)
        end = (135.0, 120.0)
        text_box = box(125.0, 125.0, 145.0, 135.0)
        unit = 1.0
        limit = 200.0
        rust_scene = rust_accel.build_rust_route_scene(hard, boundary, rings)

        for use_tree in ([], tree):
            res_rust = owner_groups._route(
                head, end, hard, {0}, boundary, rings, use_tree, text_box, bounds, unit, limit,
                ports=((78.0, 95.0), (110.0, 102.0)), rust_scene=rust_scene,
            )
            res_py = owner_groups._route(
                head, end, hard, {0}, boundary, rings, use_tree, text_box, bounds, unit, limit,
                ports=((78.0, 95.0), (110.0, 102.0)), rust_scene=None,
            )

            self.assertIsNotNone(res_rust)
            self.assertIsNotNone(res_py)
            self.assertAlmostEqual(res_rust.length, res_py.length, places=6)
            self.assertEqual(
                [(round(x, 6), round(y, 6)) for x, y in res_rust.coords],
                [(round(x, 6), round(y, 6)) for x, y in res_py.coords],
            )

    def test_sight_line_and_peripheral_ring_centers_parity(self):
        # Concave polygon with interior hole + boundary-grazing & exterior rays
        outer = [(0.0, 0.0), (100.0, 0.0), (100.0, 40.0), (60.0, 40.0), (60.0, 80.0), (100.0, 80.0), (100.0, 100.0), (0.0, 100.0)]
        hole = [(20.0, 20.0), (45.0, 20.0), (45.0, 45.0), (20.0, 45.0)]
        poly = Polygon(outer, [hole])
        origin = (0.0, 50.0)
        ends = [
            (-15.0, 50.0),   # pure exterior
            (0.0, 90.0),     # grazing left vertical edge (length inside == 0)
            (25.0, 50.0),    # enters polygon -> blocked
            (80.0, 60.0),    # crosses bay -> enters polygon before reaching concavity
            (32.5, 32.5),    # inside hole via polygon -> blocked
            (0.0, 100.0),    # corner grazing
        ]
        got = list(rust_accel.segs_clear_from_origin_fast(poly, origin, ends, 1e-7))
        exp = [LineString([origin, e]).intersection(poly).length <= 1e-7 for e in ends]
        self.assertEqual(got, exp)
        for e, expected in zip(ends, exp):
            self.assertEqual(rust_accel.seg_clear_fast(poly, origin, e, 1e-7), expected)

        # Peripheral ring centers parity on dense ring
        dense_coords = [(float(i), 0.0) for i in range(0, 60)] + [(60.0, float(j)) for j in range(0, 50)] + [
            (float(i), 50.0) for i in range(60, -1, -1)
        ] + [(0.0, float(j)) for j in range(49, 0, -1)]
        ring_poly = Polygon(dense_coords)
        req = labeling.LabelRequest(
            key="p1", text="J1", anchor=(30.0, 0.0),
            height=2.0, width=4.0, priority=100,
            max_distance=16.0, peripheral_ring=ring_poly.exterior,
        )
        rust_centers = rust_accel.peripheral_ring_centers_fast(
            ring_poly, req.anchor, req.width, req.height, req.rotation, req.max_distance, 0.2
        )
        py_centers = list(labeling._peripheral_ring_centers(req, 0.2))
        self.assertEqual(len(rust_centers), len(py_centers))
        for (rd, rx, ry), (pd, (px, py)) in zip(rust_centers, py_centers):
            self.assertAlmostEqual(rd, pd, places=6)
            self.assertAlmostEqual(rx, px, places=6)
            self.assertAlmostEqual(ry, py, places=6)


if __name__ == "__main__":
    unittest.main()
