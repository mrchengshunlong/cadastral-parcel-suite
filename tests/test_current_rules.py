import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
import shp_to_dxf as cad
from shapely.geometry import box
from neighbors import build_neighbor_context
from labeling import LabelRequest, PlacedLabel, layout_labels, request_leader_obstacle_conflicts


class CurrentRulesTests(unittest.TestCase):
    def test_departure_from_one_fragment_cannot_cross_another_nearby_fragment(self):
        first = cad.LineString([(0, 0), (0, 3)])
        second = cad.LineString([(.8, 3.4), (3, 3.4)])
        source = cad.unary_union([first, second])
        original = source.wkb
        obstacles = [box(-30, -30, -20, -20), source.buffer(.075)]
        bounds = box(-10, -10, 15, 15)
        request = LabelRequest('owner:1:0', '邻组', (0, 0), 1, 1, 110,
            own_obstacles=(1,), max_distance=10, allowed_region=bounds, preferred_centers=((1.2, 6),))
        leader = cad.LineString([(0, 0), (0, 3), (.8, 3.4), (1.2, 5.5)])
        label = PlacedLabel(request.key, request.text, (1.2, 6), 1, 1, 0,
            box(.7, 5.5, 1.7, 6.5), leader, cad.math.hypot(1.2, 6))
        self.assertFalse(request_leader_obstacle_conflicts(leader, request, obstacles, .4))
        requests, labels, missing, guarded, report = cad.guard_separator_fragments(
            [request], [label], [], obstacles, [source], bounds, 1, .4)
        self.assertEqual(len(report['guards']), 2)
        self.assertTrue(report['repairs'][0]['resolved'])
        self.assertFalse(missing)
        self.assertFalse(request_leader_obstacle_conflicts(labels[0].leader, requests[0], guarded, .4))
        audit = cad.audit_placements(labels, guarded, bounds, .4, requests)
        self.assertFalse(any(v for v in audit.values() if isinstance(v, (int, float))))
        self.assertEqual(source.wkb, original)

    def test_unled_owner_readability_keeps_actual_contact_association(self):
        profile = cad.load_profile()
        height = profile['drawing']['minimum_text_mm']
        bounds = box(-5, -5, 30, 30)
        request = LabelRequest('owner:1:0', '甲村一组', (0, 10), height * 1.7,
            cad.font_width('甲村一组', height, 'CJK', profile), 110, max_distance=20,
            allow_leader=False, allowed_region=bounds, preferred_centers=((10, 10),),
            no_leader_distance=20, association_group='boundary_owners:0:0',
            association_geometry=cad.LineString([(0, 0), (0, 20)]))
        placed, missing = layout_labels([request], [], bounds, .4)
        self.assertFalse(missing)
        specs = {request.key: {'height': height}}
        final, labels, changes = cad.restore_owner_text_size([request], specs, placed, [], bounds, 1, profile)
        self.assertTrue(changes)
        self.assertIsNone(labels[0].leader)
        audit = cad.audit_placements(labels, [], bounds, .4, final)
        self.assertFalse(any(v for v in audit.values() if isinstance(v, (int, float))))

    def test_readability_restoration_keeps_centers_and_trims_own_leader_at_enlarged_text(self):
        profile = cad.load_profile()
        height = profile['drawing']['minimum_text_mm']
        bounds = box(-5, -5, 40, 40)
        obstacles = [cad.Point(0, 10).buffer(1)]
        requests = [LabelRequest('owner:1:0', '甲村一组', (0, 10), height * 1.7,
                        cad.font_width('甲村一组', height, 'CJK', profile), 110,
                        max_distance=25, own_obstacles=(0,), allowed_region=bounds,
                        preferred_centers=((10, 10),)),
                    LabelRequest('point:J1', 'J1', (30, 30), 1, 1, 100,
                        max_distance=0, allow_leader=False, allowed_region=bounds)]
        specs = {r.key: {'height': height} for r in requests}
        placed, missing = layout_labels(requests, obstacles, bounds, .4)
        self.assertFalse(missing)
        original_centers = {p.key: p.center for p in placed}
        leader_length = next(p.leader.length for p in placed if p.key.startswith('owner:'))
        final, labels, changes = cad.restore_owner_text_size(requests, specs, placed, obstacles, bounds, 1, profile)
        self.assertTrue(changes)
        self.assertEqual({p.key: p.center for p in labels}, original_centers)
        self.assertEqual(specs['owner:1:0']['height'], profile['drawing']['owner_text_mm'])
        owner = next(p for p in labels if p.key.startswith('owner:'))
        self.assertLess(owner.leader.length, leader_length)
        self.assertAlmostEqual(cad.Point(owner.leader.coords[-1]).distance(owner.box.boundary), 0)
        audit = cad.audit_placements(labels, obstacles, bounds, .4, final)
        self.assertFalse(any(v for v in audit.values() if isinstance(v, (int, float))))

    def test_joint_owner_retry_shrinks_blocking_name_and_preserves_J_position(self):
        profile = cad.load_profile()
        small, large = profile['drawing']['minimum_text_mm'], profile['drawing']['owner_text_mm']
        text = '甲村一组'
        width_small = cad.font_width(text, small, 'CJK', profile)
        width_large = cad.font_width(text, large, 'CJK', profile)
        gap = (width_small + width_large) / 2 - .2
        ax, bx = width_large / 2 + 1, width_large / 2 + 1 + gap
        bounds = box(0, 0, bx + width_small / 2 + 1, 12)
        requests = [LabelRequest('owner:1:0', text, (ax, 5), large * 1.7, width_large, 110,
                        max_distance=0, allow_leader=False, allowed_region=bounds),
                    LabelRequest('owner:2:0', '乙村一组', (bx, 5), small * 1.7, width_small, 110,
                        max_distance=0, allow_leader=False,
                        allowed_region=box(bx-width_small/2-.01, 3.95, bx+width_small/2+.01, 6.05)),
                    LabelRequest('point:J1', 'J1', (ax, 10), 1, 1, 100,
                        max_distance=0, allow_leader=False, allowed_region=bounds)]
        specs = {r.key: {'lines': r.text.splitlines(), 'height': large if i == 0 else small,
                        'style': 'LATIN' if r.key.startswith('point:') else 'CJK'}
                 for i, r in enumerate(requests)}
        placed, missing = layout_labels(requests, [], bounds, .4)
        self.assertEqual([r['key'] for r in missing], ['owner:2:0'])
        old_J = next(p.center for p in placed if p.key == 'point:J1')
        _, _, unchanged_missing, cached_changes = cad.retry_owners_after_display_cleanup(
            requests, specs, placed, missing, [], bounds, 1, profile, retry_missing=False)
        self.assertEqual([r['key'] for r in unchanged_missing], ['owner:2:0'])
        self.assertFalse(any(c['reason'] == 'joint_owner_reflow_after_display_cleanup' for c in cached_changes))
        final, labels, missing, changes = cad.retry_owners_after_display_cleanup(
            requests, specs, placed, missing, [], bounds, 1, profile)
        self.assertFalse(missing)
        self.assertTrue(any(c['reason'] == 'joint_owner_reflow_after_display_cleanup' for c in changes))
        self.assertEqual(next(p.center for p in labels if p.key == 'point:J1'), old_J)
        audit = cad.audit_placements(labels, [], bounds, .4, final)
        self.assertFalse(any(v for v in audit.values() if isinstance(v, (int, float))))

    def test_each_disconnected_unknown_arc_has_its_own_country_request(self):
        main = box(0, 0, 100, 100)
        neighbors = [{'oid': 1, 'geometry': box(0, 100, 100, 150), 'attributes': {}},
                     {'oid': 2, 'geometry': box(0, -50, 100, 0), 'attributes': {}}]
        context = build_neighbor_context(main, neighbors, box(-40, -40, 140, 140), 30)
        self.assertEqual(len(context['uncovered_arcs']), 2)
        self.assertEqual(len(context['uncovered_regions']), 2)
        for arc in context['uncovered_arcs']:
            self.assertTrue(any(r['contact_geometry'].equals(arc['geometry'])
                                for r in context['uncovered_regions']))

    def test_header_captions_and_values_share_font_height_and_baselines(self):
        profile = cad.load_profile()
        document, _, _, report = cad.prepare_template(cad.template_path(profile), 500, (1000, 1000))
        cad.new_document(profile, document)
        feature = {'geometry': box(0, 0, 10, 10), 'attributes': {
            'ZDTYBM': '510000000001JA00003', 'SCMJ': 581.1,
            'QLRMC': '示例县示例镇示例村第十村民小组农民集体'}}
        cad.fill_template_values(document.modelspace(), report, feature, profile, 500)
        fields = report['header_fields']
        self.assertEqual(len({round(f['height_mm'], 6) for f in fields}), 1)
        self.assertEqual(fields[0]['baseline'], fields[2]['baseline'])
        self.assertEqual(fields[1]['baseline'], fields[3]['baseline'])
        for field in fields:
            caption = document.entitydb[report['placeholders'][field['prefix']]['handle']]
            self.assertEqual(caption.dxf.style, 'CJK')
            for line in field['lines']:
                if line:
                    text = next(t for t in document.modelspace().query('TEXT') if t.dxf.text == line)
                    self.assertEqual(text.dxf.height, caption.dxf.height)
                    self.assertEqual(text.dxf.style, caption.dxf.style)


if __name__ == '__main__':
    unittest.main()
