import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
import shp_to_dxf as cad
from display_rules import adapt_separator_lengths, remove_clear_owner_leaders, remove_floating_separator_parts
from display_rules import trim_winding_separator_tails
from labeling import LabelRequest, PlacedLabel, layout_labels
from shapely.geometry import box, LineString


class DisplayRuleTests(unittest.TestCase):
    def scene(self, length, height=12, second_x=8):
        requests, placed = [], []
        for oid, x in ((1, -8), (2, second_x)):
            key = 'owner:%d:0' % oid
            rectangle = box(x - 2, height - 2, x + 2, height + 2)
            requests.append(LabelRequest(key, str(oid), (x, 0), 4, 4, 110,
                association_group='boundary_owners:0:0', no_leader_distance=8,
                association_geometry=LineString([(x - 4, 0), (x + 4, 0)])))
            placed.append(PlacedLabel(key, str(oid), (x, height), 4, 4, 0, rectangle, None, height))
        line = LineString([(0, 0), (0, length)])
        sources = [{'kind': 'shared_separator', 'neighbor_oids': [1, 2],
                    'geometry': line, 'anchor': (0, 0), 'source_anchor': (0, 0)}]
        features = [{'oid': 1, 'geometry': box(-30, 0, 0, 40)},
                    {'oid': 2, 'geometry': box(0, 0, 30, 40)}]
        return [line], sources, placed, requests, features, box(-30, -30, 30, 0), box(-40, -35, 40, 45), 1, .4

    def test_only_a_short_separator_between_opposite_names_is_extended(self):
        args = self.scene(4)
        source_before = args[5].wkb
        lines, report = adapt_separator_lengths(*args)
        self.assertTrue(report[0]['changed'])
        self.assertGreaterEqual(lines[0].length, 8)
        self.assertLessEqual(lines[0].length, 12)
        self.assertEqual(args[5].wkb, source_before)
        self.assertTrue(LineString([(0, 0), (0, 40)]).covers(lines[0]))

    def test_a_sufficient_separator_is_not_scaled(self):
        args = self.scene(18, height=10)
        lines, report = adapt_separator_lengths(*args)
        self.assertFalse(report[0]['changed'])
        self.assertTrue(lines[0].equals(args[0][0]))

    def test_same_side_names_do_not_trigger_extension(self):
        lines, report = adapt_separator_lengths(*self.scene(4, second_x=-18))
        self.assertFalse(report[0]['changed'])

    def test_a_long_winding_branch_is_not_mistaken_for_a_short_divider(self):
        args = list(self.scene(4))
        winding = LineString([(0, 0), (0, 6), (10, 6), (0, 8)])
        args[0][0] = winding
        args[1][0]['geometry'] = winding
        lines, report = adapt_separator_lengths(*args)
        self.assertFalse(report[0]['changed'])
        self.assertEqual(report[0]['reason'], 'already_long_or_winding_not_a_short_divider')

    def test_short_expression_requires_rechecked_actual_neighbors_on_both_sides(self):
        args = list(self.scene(4))
        args[1][0].update(kind='schematic_extension', two_sided_ownership_checked=True)
        lines, report = adapt_separator_lengths(*args)
        self.assertTrue(report[0]['changed'])
        self.assertIn('not_a_measured_boundary', report[0]['support_kind'])

    def test_extension_cannot_cross_another_separator(self):
        args = list(self.scene(4))
        args[0].append(LineString([(-4, 8), (4, 8)]))
        args[1].append(None)
        lines, report = adapt_separator_lengths(*args)
        self.assertFalse(report[0]['changed'])
        self.assertEqual(report[0]['reason'], 'extension_would_intersect_another_separator')

    def test_repeated_same_neighbor_does_not_require_a_leader(self):
        requests = [LabelRequest('owner:1:%d' % i, '一组', (0, 0), 2, 4, 110,
                    association_group='boundary_owners:0:0', no_leader_distance=8,
                    association_geometry=LineString([(-10, 0), (10, 0)])) for i in range(2)]
        label = PlacedLabel(requests[0].key, '一组', (0, 4), 2, 4, 0, box(-2, 3, 2, 5),
                            LineString([(0, 0), (0, 3)]), 4)
        placed, report = remove_clear_owner_leaders(requests, [label], .4)
        self.assertIsNone(placed[0].leader)
        self.assertEqual(len(report), 1)

    def test_a_single_label_retry_still_checks_other_actual_neighbors(self):
        request = LabelRequest('owner:1:0', '一组', (0, 0), 1, 1, 110,
            no_leader_distance=8, max_distance=6, allowed_region=box(-1, 2, 1, 3),
            preferred_centers=((0, 2.5),),
            association_group='boundary_owners:0:0', association_geometry=LineString([(-5, 0), (5, 0)]))
        peer = LabelRequest('owner:2:0', '二组', (0, 4), 1, 1, 110,
            association_group='boundary_owners:0:0', association_geometry=LineString([(-5, 4), (5, 4)]))
        placed, missing = layout_labels([request], [], box(-10, -10, 10, 10), .1,
                                       association_context=[request, peer])
        self.assertFalse(missing)
        self.assertIsNotNone(placed[0].leader)

    def test_clearance_remnants_detached_from_real_origin_are_removed(self):
        root = LineString([(0, 0), (0, 3)])
        remnant = LineString([(0, 7), (1, 8), (0, 9)])
        sources = [{'source_anchor': (0, 0), 'anchor': (0, 0)}]
        from shapely.ops import unary_union
        lines, report = remove_floating_separator_parts([unary_union([root, remnant])], sources, 1)
        self.assertTrue(lines[0].equals(root))
        self.assertEqual(report[0]['removed_parts'], 1)
        self.assertFalse(report[0]['source_boundary_changed'])

    def test_long_crooked_tail_keeps_a_source_supported_root_branch(self):
        line = LineString([(0, 0), (0, 10), (10, 10), (10, 20), (2, 20)])
        lines, report = trim_winding_separator_tails([line], [{'source_anchor': (0, 0), 'anchor': (0, 0)}], 1)
        self.assertEqual(lines[0].length, 12)
        self.assertTrue(line.covers(lines[0]))
        self.assertEqual(tuple(lines[0].coords[0]), (0, 0))
        self.assertFalse(report[0]['source_boundary_changed'])

    def test_long_straight_divider_is_not_trimmed_as_clutter(self):
        line = LineString([(0, 0), (0, 30)])
        lines, report = trim_winding_separator_tails([line], [{'source_anchor': (0, 0), 'anchor': (0, 0)}], 1)
        self.assertFalse(report)
        self.assertTrue(lines[0].equals(line))


if __name__ == '__main__':
    unittest.main()
