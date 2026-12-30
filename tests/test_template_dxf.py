import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code"))
import shp_to_dxf  # Configure the existing project's CAD dependencies.
from template_dxf import prepare_template, template_spec
from ezdxf import bbox
from shapely.geometry import box


class TemplateTests(unittest.TestCase):
    def test_known_window_and_encoding(self):
        spec = template_spec(ROOT / "data" / "模板.dxf")
        self.assertAlmostEqual(spec["window_mm"][0], 180, places=5)
        self.assertAlmostEqual(spec["window_mm"][1], 200, places=5)
        self.assertAlmostEqual(spec["outer_mm"][1], 230, places=5)
        self.assertEqual(spec["template_entity_count"], 18)

    def test_transform_preserves_template_and_centers_frame(self):
        path = ROOT / "data" / "模板.dxf"
        source_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        center = (35482500, 3189000)
        doc, frame, protected, report = prepare_template(path, 5000, center)
        self.assertEqual(doc.units, 6)
        self.assertEqual(len(doc.modelspace()), 18)
        self.assertAlmostEqual(frame.centroid.x, center[0], places=6)
        self.assertAlmostEqual(frame.centroid.y, center[1], places=6)
        self.assertAlmostEqual(frame.bounds[2] - frame.bounds[0], 900, places=5)
        self.assertAlmostEqual(frame.bounds[3] - frame.bounds[1], 1000, places=5)
        self.assertEqual(len(protected), 3)
        self.assertTrue(all(frame.intersects(p) for p in protected))
        self.assertEqual(set(report["placeholders"]),
                         {"宗地编号：", "地籍图号：", "权利人：", "宗地面积：", "1:"})
        self.assertEqual(doc.styles.get("宋体").dxf.font, "simsun.ttc")
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), source_hash)

    def test_invalid_scale_rejected(self):
        for scale in [0, -100, float("inf")]:
            with self.assertRaises(ValueError):
                prepare_template(ROOT / "data" / "模板.dxf", scale, (0, 0))

    def test_saved_paperspace_contains_complete_template_at_true_scale(self):
        profile = shp_to_dxf.load_profile()
        for scale in (250, 4000, 9000):
            with self.subTest(scale=scale):
                source, frame, _, report = prepare_template(
                    ROOT / "data/模板.dxf", scale, (35482500, 3189000))
                document = shp_to_dxf.new_document(profile, source)
                main = {"oid": 0, "geometry": frame.buffer(-10 * scale / 1000),
                        "attributes": {"ZDTYBM": "VIEWPORT-TEST",
                                       "QLRMC": "打印视口回归村第一村民小组", "SCMJ": 12345}}
                shp_to_dxf.fill_template_values(document.modelspace(), report, main, profile, scale)
                plot = shp_to_dxf.configure_plot_layout(document, frame, scale, profile, report)
                with tempfile.TemporaryDirectory() as temporary:
                    destination = Path(temporary) / "print_layout.dxf"
                    document.saveas(destination)
                    saved = shp_to_dxf.ezdxf.readfile(destination)
                page = saved.layouts.get(plot["layout"])
                self.assertEqual(saved.layouts.active_layout().name, page.name)
                self.assertEqual(saved.header["$TILEMODE"], 0)
                self.assertEqual([page.dxf.paper_width, page.dxf.paper_height], [210, 297])
                viewports = [v for v in page.query("VIEWPORT") if v.dxf.id > 1 and v.dxf.status > 0]
                self.assertEqual(len(viewports), 1)
                viewport = viewports[0]
                self.assertEqual([viewport.dxf.width, viewport.dxf.height], [200, 287])
                units_per_mm = viewport.dxf.view_height / viewport.dxf.height
                self.assertAlmostEqual(units_per_mm * 1000, scale, places=8)
                self.assertEqual(tuple(viewport.dxf.view_direction_vector), (0, 0, 1))
                self.assertEqual(tuple(viewport.dxf.view_target_point), (0, 0, 0))
                center = viewport.dxf.view_center_point
                half_width = viewport.dxf.width * units_per_mm / 2
                half_height = viewport.dxf.view_height / 2
                coverage = box(center.x - half_width, center.y - half_height,
                               center.x + half_width, center.y + half_height)
                # Measure the actual saved template, including captions and filled
                # values: a modelspace preview or a returned True flag is insufficient.
                complete = bbox.extents(saved.modelspace(), fast=False)
                complete_bounds = box(complete.extmin.x, complete.extmin.y,
                                      complete.extmax.x, complete.extmax.y)
                self.assertTrue(coverage.buffer(1e-7).covers(complete_bounds))
                outer = saved.entitydb[report["outer_frame_handle"]]
                outer_points = list(outer.get_points("xy"))
                outer_bounds = box(min(x for x, _ in outer_points), min(y for _, y in outer_points),
                                   max(x for x, _ in outer_points), max(y for _, y in outer_points))
                self.assertTrue(coverage.buffer(1e-7).covers(outer_bounds))
                self.assertTrue(coverage.buffer(1e-7).covers(frame))

    def test_too_small_paper_rejected_instead_of_changing_print_scale(self):
        profile = shp_to_dxf.load_profile()
        profile["drawing"]["paper_mm"] = [100, 100]
        source, frame, _, report = prepare_template(ROOT / "data/模板.dxf", 4000, (35482500, 3189000))
        document = shp_to_dxf.new_document(profile, source)
        with self.assertRaisesRegex(ValueError, "does not fit"):
            shp_to_dxf.configure_plot_layout(document, frame, 4000, profile, report)


if __name__ == "__main__":
    unittest.main()
