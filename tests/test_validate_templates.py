from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code"))
from validate_templates import converter, inspect_plot_viewport


class ActualPlotVerificationTests(unittest.TestCase):
    def test_plot_setup_removes_detail_pages_and_extra_viewports(self):
        document=converter.new_document()
        document.layouts.new('D1')
        converter.configure_plot_layout(document,converter.box(0,0,180,230),1000,converter.load_profile())
        page=document.layouts.get('A4_1000')
        page.add_viewport(center=(30,30),size=(20,20),view_center_point=(10,10),view_height=10)
        converter.configure_plot_layout(document,converter.box(0,0,180,230),1000,converter.load_profile())
        self.assertEqual([layout.name for layout in document.layouts if layout.name!='Model'],['A4_1000'])
        self.assertEqual(len([v for v in page.query('VIEWPORT') if v.dxf.id!=1]),1)

    def test_actual_viewport_detects_cropped_template_and_wrong_scale(self):
        document = converter.ezdxf.new()
        document.modelspace().add_lwpolyline([(0, 0), (180, 0), (180, 230), (0, 230)], close=True)
        page = document.layouts.new("A4_1000")
        page.page_setup(size=(210, 297), units="mm")
        viewport = page.add_viewport(center=(105, 148.5), size=(200, 287),
                                     view_center_point=(90, 115), view_height=287)
        document.layouts.set_active_layout(page.name)
        document.header["$TILEMODE"] = 0
        self.assertEqual(inspect_plot_viewport(document, 1000)["errors"], [])
        viewport.dxf.view_height = 200
        errors = inspect_plot_viewport(document, 1000)["errors"]
        self.assertTrue(any("scale" in error for error in errors))
        self.assertTrue(any("clips" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
