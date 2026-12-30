import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
import shp_to_dxf as cad
from placement_rules import northwest_start, significant_turns, four_side_regions
from labeling import LabelRequest, near_anchor_association_valid
from shapely.geometry import box, LineString, Polygon, Point
from shapely.affinity import rotate


class NewRuleTests(unittest.TestCase):
    def test_complex_parcel_keeps_more_horizontal_margin_at_a_multiple_of_ten_scale(self):
        profile = cad.load_profile()
        simple = box(0, 0, 130, 60)
        complex_geometry = Polygon(simple.exterior.coords,
            [[(x, 20), (x + 2, 20), (x + 2, 22), (x, 22)] for x in (20, 60, 100)])
        simple_scale, _ = cad.map_frame(simple, profile)
        scale, frame = cad.map_frame(complex_geometry, profile)
        self.assertGreaterEqual(scale, simple_scale)
        self.assertEqual(scale % 10, 0)
        self.assertGreaterEqual((complex_geometry.bounds[0] - frame.bounds[0]) / (scale / 1000), 24)
        self.assertGreaterEqual((frame.bounds[2] - complex_geometry.bounds[2]) / (scale / 1000), 24)
        profile['drawing']['complex_side_margin_mm'] = 38
        wide_scale, _ = cad.map_frame(complex_geometry, profile)
        self.assertLess(scale, wide_scale)

    def test_northwest_junction_precedes_closer_corner_but_not_southern_junction(self):
        ring = [(0, 0), (0, 100), (25, 100), (100, 100), (100, 0)]
        self.assertEqual(northwest_start(ring, [2]), (2, 'northwest_junction'))
        self.assertEqual(northwest_start(ring, [0]), (1, 'northwest_corner'))

    def test_obvious_corner_survives_very_large_dp_tolerance(self):
        ring = [(0, 0), (0, 50), (0, 100), (100, 100), (100, 0), (50, 0)]
        turns = significant_turns(ring, 50)
        self.assertTrue({0, 2, 3, 4}.issubset(turns))
        points, report = cad.make_control_points(Polygon(ring), 1000, preserve_turns=True)
        self.assertTrue({0, 2, 3, 4}.issubset({p['vertex_index'] for p in points}))

    def test_same_neighbor_is_repeated_on_four_sides_with_true_contact(self):
        main = box(0, 0, 100, 100)
        neighbor = box(-30, -30, 130, 130).difference(main)
        context = cad.build_neighbor_context(main, [{'oid': 1, 'geometry': neighbor, 'attributes': {}}], box(-50, -50, 150, 150), 24)
        regions = four_side_regions(context['label_regions'], context, main)
        self.assertEqual({r['display_direction'] for r in regions}, {'east', 'west', 'north', 'south'})
        for region in regions:
            self.assertEqual(region['oid'], 1)
            self.assertLess(region['contact_geometry_override'].distance(main.boundary), 1e-9)

    def test_unknown_continuous_arc_can_fill_actual_missing_sides(self):
        main = Polygon([(0, 0), (100, 0), (50, 100)])
        context = cad.build_neighbor_context(main, [], box(-50, -50, 150, 150), 24)
        regions = four_side_regions(context['uncovered_regions'], context, main)
        self.assertEqual({r['display_direction'] for r in regions},{'east','west','north','south'})
        self.assertTrue(all(r['contact_geometry_override'].distance(main.boundary)<1e-9 for r in regions))

    def test_north_supplement_is_only_added_once_when_direction_missing(self):
        main = box(0, 0, 100, 100)
        west = box(-30, 0, 0, 100).union(box(-30, 100, 50, 130))
        east = box(100, 0, 130, 100).union(box(50, 100, 130, 130))
        context = cad.build_neighbor_context(main, [{'oid': 1, 'geometry': west, 'attributes': {}},
            {'oid': 2, 'geometry': east, 'attributes': {}}], box(-40, -40, 140, 140), 24)
        regions = four_side_regions(context['label_regions'], context, main)
        self.assertEqual(len([r for r in regions if r.get('display_direction') == 'north']), 1)
        self.assertEqual({r['oid'] for r in regions}, {1, 2})

    def test_unled_owner_uses_full_contact_and_rejects_ambiguous_other_contact(self):
        own = LineString([(0, 0), (100, 0)])
        request = LabelRequest('a', '邻村', (0, 0), 3, 5, 100, no_leader_distance=8, association_geometry=own)
        label = box(80, 2, 90, 5)
        self.assertTrue(near_anchor_association_valid(label, request, [LineString([(0, -20), (100, -20)])], .4))
        self.assertFalse(near_anchor_association_valid(label, request, [LineString([(0, 7), (100, 7)])], .4))

    def test_internal_owner_box_stays_inside_parcel(self):
        main = {'oid': 0, 'geometry': box(0, 0, 100, 100), 'attributes': {'QLRMC': '本宗村农民集体'}}
        with tempfile.TemporaryDirectory() as folder:
            result = cad.annotate([main], main, [], Path(folder) / 'inside.dxf', 'controls', False)
        own = [p for p in result['placements'] if p['key'].startswith('owner:0:')]
        self.assertEqual(len(own), 1)
        self.assertEqual(own[0]['text'], '本宗村农民集体')
        self.assertTrue(main['geometry'].covers(Polygon(own[0]['box'])))

    def test_slender_owner_stays_horizontal_with_actual_dxf_callout(self):
        name = '示例市示例区示例街道示例社区第五村民小组农民集体'
        main = {'oid': 0, 'geometry': rotate(box(0, 0, 120, 5), 35), 'attributes': {'QLRMC': name}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'slender.dxf'
            result = cad.annotate([main], main, [], path, 'controls', False)
            doc = cad.ezdxf.readfile(path)
        own = next(p for p in result['placements'] if p['key'].startswith('owner:0:'))
        self.assertEqual(own['owner_placement'], 'outside_callout')
        self.assertEqual(own['rotation'],0)
        self.assertTrue(own['leader'])
        self.assertTrue(main['geometry'].contains(Point(own['leader'][0])))
        self.assertEqual(LineString(own['leader']).intersection(main['geometry'].boundary).geom_type, 'Point')
        self.assertEqual(''.join(own['text'].splitlines()), name)
        self.assertFalse(main['geometry'].intersects(Polygon(own['box'])))
        texts = [e for e in doc.modelspace().query('TEXT[layer=="OWNER_LABEL"]') if e.dxf.text in own['text'].splitlines()]
        self.assertEqual(len(texts), len(own['text'].splitlines()))
        self.assertTrue(all(abs(e.dxf.rotation - own['rotation']) < 1e-8 for e in texts))

    def test_unfit_owner_uses_exterior_callout_with_leader(self):
        name = '示例市示例区示例街道示例社区第五村民小组农民集体'
        main = {'oid': 0, 'geometry': box(0, 0, 120, .4), 'attributes': {'QLRMC': name}}
        with tempfile.TemporaryDirectory() as folder:
            result = cad.annotate([main], main, [], Path(folder) / 'callout.dxf', 'controls', False)
        own = next(p for p in result['placements'] if p['key'].startswith('owner:0:'))
        self.assertEqual(own['owner_placement'], 'outside_callout')
        self.assertTrue(own['leader'])
        self.assertFalse(main['geometry'].intersects(Polygon(own['box'])))
        self.assertLess(LineString(own['leader']).distance(main['geometry'].boundary), 1e-8)
        self.assertTrue(main['geometry'].contains(Point(own['leader'][0])))
        self.assertEqual(LineString(own['leader']).intersection(main['geometry'].boundary).geom_type, 'Point')
        self.assertEqual(''.join(own['text'].splitlines()), name)


if __name__ == '__main__':
    unittest.main()
