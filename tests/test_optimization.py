"""Equivalence checks against GEOS and the uncached layout path."""
import math
from pathlib import Path
import sys
import unittest

import numpy as np
from shapely.geometry import LineString, Point, Polygon, box
from shapely import covers, points, prepare

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
from arc_length import ArcLengthIndex
from labeling import LabelRequest, LayoutContext, layout_labels
from placement_rules import significant_turns
from shp_to_dxf import point_angles
from batch_engine import _geometry_complexity


class OptimizationTests(unittest.TestCase):
    def test_interpolation_matches_geos_at_vertices_and_repeated_segments(self):
        rng = np.random.default_rng(20261023)
        xy = np.cumsum(rng.normal(size=(1500, 2)), axis=0) + (500000, 3000000)
        xy = np.insert(xy, [10, 80], xy[[10, 80]], axis=0)
        line = LineString(xy)
        arc = ArcLengthIndex(xy)
        stations = np.r_[0, arc.total, arc.ends, rng.uniform(0, arc.total, 1000)]
        actual = arc.interpolate(stations)
        expected = np.array([line.interpolate(float(at)).coords[0] for at in stations])
        self.assertLessEqual(float(np.max(np.abs(actual - expected))), 1e-9)
        self.assertEqual(arc.vertex_stations[tuple(xy[0])], 0)

    def test_prepared_vector_predicates_preserve_boundary_and_ambiguity(self):
        polygons = [box(0, 0, 10, 10), box(10, 0, 20, 10)]
        locations = [(0, 0), (10, 5), (11, 5), (30, 5), (5, 10)]
        expected = [[p.covers(Point(xy)) for xy in locations] for p in polygons]
        for p in polygons:
            prepare(p)
        actual = [covers(p, points(locations)).tolist() for p in polygons]
        self.assertEqual(actual, expected)

    def test_cached_layout_matches_and_rejects_stale_obstacle_indices(self):
        obstacles = [box(2, -1, 4, 1), Point(0, 0).buffer(.2)]
        bounds = box(-10, -10, 10, 10)
        requests = [LabelRequest('a', 'a', (0, 0), 1, 2, 100, max_distance=5,
                                 own_obstacles=(1,)),
                    LabelRequest('b', 'b', (0, 3), 1, 2, 100, max_distance=5)]
        context = LayoutContext(obstacles, .1)
        def summary(result):
            placed, missing = result
            return [(p.key, p.center, p.box.wkb, p.leader.wkb if p.leader is not None else None)
                    for p in placed], missing
        self.assertEqual(summary(layout_labels(requests, obstacles, bounds, .1)),
                         summary(layout_labels(requests, obstacles, bounds, .1, obstacle_context=context)))
        for changed, clearance in ((obstacles[::-1], .1), (obstacles, .2), (obstacles + [box(5, 5, 6, 6)], .1)):
            with self.assertRaises(ValueError):
                layout_labels(requests, changed, bounds, clearance, obstacle_context=context)

    def test_turns_and_point_normals_match_reference_geos(self):
        coords = [(500000, 3000000), (500050, 3000000), (500050, 3000020),
                  (500020, 3000020), (500020, 3000050), (500000, 3000050)]
        polygon = Polygon(coords)
        self.assertEqual(set(significant_turns(coords, 5)), set(range(6)))
        ring = polygon.exterior
        line = LineString(ring.coords)
        cache = {}
        for xy in coords + [(500010, 3000000)]:
            at = line.project(Point(xy))
            step = min(.5, line.length / 1000)
            a, b = line.interpolate((at - step) % line.length), line.interpolate((at + step) % line.length)
            nx, ny = (b.y - a.y, a.x - b.x) if ring.is_ccw else (a.y - b.y, b.x - a.x)
            self.assertAlmostEqual(point_angles({'xy': xy}, polygon, cache)[0], math.degrees(math.atan2(ny, nx)), places=7)
        self.assertEqual(len(cache), 1)

    def test_complexity_is_only_a_coordinate_count(self):
        simple = box(0, 0, 10, 10)
        holed = Polygon(simple.exterior.coords, [box(2, 2, 4, 4).exterior.coords])
        self.assertEqual(_geometry_complexity(simple), 5)
        self.assertEqual(_geometry_complexity(holed), 10)
