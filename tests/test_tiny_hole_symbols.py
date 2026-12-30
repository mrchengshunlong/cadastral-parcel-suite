"""Tiny-hole authorization never changes ordinary symbols or source coordinates."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
import shp_to_dxf as cad
from validate_templates import inspect_point_symbols


class TinyHoleSymbolTests(unittest.TestCase):
    def setUp(self):
        self.profile = cad.load_profile()
        self.geometry = cad.Polygon([(0, 0), (100, 0), (100, 100), (0, 100)], [
            [(10, 10), (11, 10), (11, 11), (10, 11)],
            [(20, 20), (30, 20), (30, 30), (20, 30)],
            [(40, 40), (42, 40), (42, 42), (40, 42)],
            [(60, 60), (60.5, 60), (60.5, 80), (60, 80)]])
        self.points, _ = cad.make_control_points(self.geometry, 0)

    def test_reduction_only_applies_to_tiny_hole_and_records_every_affected_point(self):
        before = self.geometry.wkb
        symbols, exceptions = cad.point_symbol_plan(self.points, self.geometry, 1, self.profile)
        self.assertEqual([(r['part'], r['ring']) for r in exceptions], [(0, 1)])
        self.assertTrue(all(.4 <= s['diameter_mm'] < 2 for s in symbols if s['ring'] == 1))
        self.assertTrue(all(s['diameter_mm'] == 2 for s in symbols if s['ring'] != 1))
        self.assertEqual(set(exceptions[0]['point_names']), {p['name'] for p in self.points if p['ring'] == 1})
        self.assertEqual([s['xy'] for s in symbols], [p['xy'] for p in self.points])
        self.assertEqual(self.geometry.wkb, before)

    def test_authorized_exception_can_be_disabled_without_affecting_point_identity(self):
        self.profile['drawing']['tiny_hole_symbols'] = False
        symbols, exceptions = cad.point_symbol_plan(self.points, self.geometry, 1, self.profile)
        self.assertFalse(exceptions)
        self.assertTrue(all(s['diameter_mm'] == 2 for s in symbols))
        self.assertEqual([s['name'] for s in symbols], [p['name'] for p in self.points])

    def _drawing(self):
        document = cad.new_document(self.profile)
        symbols, exceptions = cad.point_symbol_plan(self.points, self.geometry, 1, self.profile)
        for symbol in symbols:
            cad.add_point_symbol(document.modelspace(), symbol['xy'], 1, self.profile, symbol)
        layout = {'point_symbols': symbols, 'tiny_hole_symbol_exceptions': exceptions}
        return document, layout

    def test_independent_readback_rejects_moved_or_shrunken_outer_circle(self):
        document, layout = self._drawing()
        self.assertEqual(inspect_point_symbols(document, self.geometry, self.points, 1, self.profile, layout), [])
        circle = next(iter(document.modelspace().query('CIRCLE[layer=="JZD"]')))
        circle.dxf.radius = .2
        errors = inspect_point_symbols(document, self.geometry, self.points, 1, self.profile, layout)
        self.assertTrue(any('diameter' in e['reason'] for e in errors))
        circle.dxf.radius = 1
        circle.dxf.center = (circle.dxf.center.x + 1, circle.dxf.center.y, 0)
        errors = inspect_point_symbols(document, self.geometry, self.points, 1, self.profile, layout)
        self.assertTrue(any('source-position' in e['reason'] for e in errors))

    def test_independent_readback_rejects_missing_exception_record(self):
        document, layout = self._drawing()
        del layout['tiny_hole_symbol_exceptions'][:]
        self.assertTrue(inspect_point_symbols(document, self.geometry, self.points, 1, self.profile, layout))

    def test_unchanged_historical_standard_circles_accept_template_inherited_lineweight(self):
        profile = copy.deepcopy(self.profile)
        for key in ('tiny_hole_symbols', 'tiny_hole_max_span_mm', 'tiny_hole_min_diameter_mm', 'tiny_hole_diameter_fraction'):
            profile['drawing'].pop(key)
        document = cad.new_document(self.profile)
        document.layers.get('JZD').dxf.lineweight = -3
        for point in self.points:
            cad.add_point_symbol(document.modelspace(), point['xy'], 1, profile)
        self.assertEqual(inspect_point_symbols(document, self.geometry, self.points, 1, profile, {}), [])

    def test_complete_export_preserves_all_source_vertices_and_never_adds_J_leaders(self):
        geometry = cad.Polygon([(0, 0), (100, 0), (100, 100), (0, 100)],
                               [[(40, 40), (41, 40), (41, 41), (40, 41)]])
        target = {'oid': 0, 'geometry': geometry, 'attributes': {'ZDTYBM': 'TINY', 'QLRMC': '本宗权利人'}}
        points, _ = cad.make_control_points(geometry, 0)
        before = copy.deepcopy(points)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'drawing.dxf'
            result = cad.annotate([target], target, points, path, 'controls', False, self.profile,
                                  scale_override=1000)
            document = cad.ezdxf.readfile(path)
            self.assertEqual(cad.verify_geometry(document, [target])['max_coordinate_error_m'], 0)
            self.assertEqual(inspect_point_symbols(document, geometry, points, 1, self.profile, result), [])
        self.assertEqual(points, before)
        self.assertEqual(len(result['tiny_hole_symbol_exceptions']), 1)
        self.assertFalse(any(p['leader'] for p in result['placements'] if p['key'].startswith('point:')))


if __name__ == '__main__':
    unittest.main()
