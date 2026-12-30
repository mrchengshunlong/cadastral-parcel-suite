import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
import shp_to_dxf as cad
from labeling import LabelRequest, PlacedLabel, leaders_conflict, request_leader_obstacle_conflicts
from labeling import layout_labels
from shapely.geometry import box, LineString, Point, Polygon


class MainCalloutTests(unittest.TestCase):
    def test_forbidden_J_leader_does_not_bypass_local_association_limit(self):
        request = LabelRequest('point:J1', 'J1', (0, 0), 1, 1, 100,
            allow_leader=False, no_leader_distance=1, max_distance=6,
            association_group='boundary_points:0:0')
        placed, missing = layout_labels([request], [Point(0, 0).buffer(3)], box(-8, -8, 8, 8), .1)
        self.assertFalse(placed)
        self.assertEqual([item['key'] for item in missing], ['point:J1'])

    def test_augmenting_search_relocates_two_labels_without_losing_placed_names(self):
        requests = [LabelRequest(k,k,(0,0),1,1,100) for k in ('a','b','c')]
        def candidate(key,x):
            return PlacedLabel(key,key,(x,0),1,1,0,box(x-.5,-.5,x+.5,.5),None,abs(x))
        pools={'a':[candidate('a',0),candidate('a',3)],
               'b':[candidate('b',3),candidate('b',6)],'c':[candidate('c',0)]}
        with patch('labeling._candidates', side_effect=lambda request,*args,**kwargs: iter(pools[request.key])):
            placed,missing=layout_labels(requests,[],box(-1,-1,8,2),.1,search_rounds=1,improve_budget=20)
        self.assertFalse(missing)
        self.assertEqual(len(placed),3)

    def test_source_edge_may_only_be_crossed_transversely(self):
        source = LineString([(0, -10), (0, 10)])
        request = LabelRequest('a', 'J1', (-2, 0), 2, 2, 100,
            crossing_obstacles=(0,), crossing_geometry=source, crossing_limit=1)
        self.assertFalse(request_leader_obstacle_conflicts(LineString([(-2, 0), (2, 0)]), request,
                                                         [source.buffer(.15)], .1))
        self.assertTrue(request_leader_obstacle_conflicts(LineString([(-2, 0), (0, 0), (0, 3)]), request,
                                                        [source.buffer(.15)], .1))

    def test_leaders_can_fan_out_only_inside_their_recorded_source_cluster(self):
        zone = box(-1, -1, 1, 1)
        def placed(key, coordinates):
            return PlacedLabel(key, key, coordinates[-1], 1, 1, 0, box(4, 4, 5, 5),
                               LineString(coordinates), 3, zone)
        a = placed('a', [(-.1, 0), (2, 0)])
        b = placed('b', [(.1, 0), (0, 2)])
        self.assertTrue(leaders_conflict(a, b, .1))
        noncrossing = placed('d', [(.1, .2), (0, 2)])
        self.assertFalse(leaders_conflict(a, noncrossing, .1))
        c = placed('c', [(.1, 0), (2, 2), (2, -2)])
        self.assertTrue(leaders_conflict(a, c, .1))

    def test_leader_cannot_reenter_source_cluster(self):
        zone = box(-1, -1, 1, 1)
        request = LabelRequest('a', 'J1', (0, 0), 2, 2, 100, departure_zone=zone,
                               departure_obstacles=(0,))
        leader = LineString([(0, 0), (2, 0), (2, 2), (0, 0), (-2, -2)])
        self.assertTrue(request_leader_obstacle_conflicts(leader, request, [Point(0, 0).buffer(.5)]))

    def test_tiny_hole_j_stays_local_without_leaders_or_moving_source_points(self):
        hole = [(50, 50), (50.2, 50), (50, 50.2)]
        geometry = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)], [hole])
        main = {'oid': 0, 'geometry': geometry, 'attributes': {'QLRMC': '本宗村民小组'}}
        points = [{'name': 'J%d' % (i + 1), 'xy': xy, 'part': 0, 'ring': 1} for i, xy in enumerate(hole)]
        with tempfile.TemporaryDirectory() as folder:
            result = cad.annotate([main], main, points, Path(folder) / 'tiny.dxf', 'controls', False)
        self.assertEqual(result['point_labels_placed'], 3)
        for item in result['placements']:
            if item['key'].startswith('point:'):
                self.assertIsNone(item['leader'])
                source = points[int(item['key'].split('J')[1]) - 1]['xy']
                self.assertLessEqual(Point(source).distance(Point(item['center'])) / (result['scale'] / 1000), 6.000001)
                self.assertFalse(Polygon(hole).intersects(Polygon(item['box'])))
        self.assertEqual(result['collision_check']['leader_leader_collisions'], 0)
        self.assertEqual(result['collision_check']['leader_obstacle_collisions'], 0)


if __name__ == '__main__':
    unittest.main()
