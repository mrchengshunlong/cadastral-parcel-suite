"""Regression for SimSun 图 contour winding; preview cannot mutate the DXF."""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import shp_to_dxf as cad
from rendering import render_dxf
from PIL import Image
import numpy as np


class RenderingTests(unittest.TestCase):
    def test_simsun_glyph_winding_fix_preserves_dxf_and_hatch_holes(self):
        from ezdxf.addons.drawing import matplotlib as backend
        doc = cad.new_document(cad.load_profile())
        if "宋体" not in doc.styles:
            doc.styles.new("宋体", dxfattribs={"font": "simsun.ttc"})
        for x, style in ((0, "CJK"), (20, "宋体")):
            cad.add_text(doc.modelspace(), "图", (x, 10), 10, style=style)
        hatch = doc.modelspace().add_hatch(color=7)
        hatch.paths.add_polyline_path([(40, 0), (60, 0), (60, 20), (40, 20)], is_closed=True, flags=1)
        hatch.paths.add_polyline_path([(45, 5), (55, 5), (55, 15), (45, 15)], is_closed=True, flags=0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "font.dxf"
            doc.saveas(str(path))
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            backend.qsave(cad.ezdxf.readfile(str(path)).modelspace(), str(path.with_name("old.png")),
                          bg="#ffffff", fg="#222222", dpi=120)
            render_dxf(path, dpi=120)
            with Image.open(path.with_suffix(".png")) as preview:
                self.assertEqual(preview.mode, "RGB")
                self.assertEqual(preview.getpixel((0, 0)), (255, 255, 255))
            old = np.asarray(Image.open(path.with_name("old.png")).convert("L"))
            fixed = np.asarray(Image.open(path.with_suffix(".png")).convert("L"))
            self.assertEqual(old.shape, fixed.shape)
            glyph_end = int(old.shape[1] * 0.55)
            self.assertLess(np.count_nonzero(fixed[:, :glyph_end] < 128),
                            np.count_nonzero(old[:, :glyph_end] < 128) * 0.85)
            np.testing.assert_array_equal(old[:, int(old.shape[1] * 0.7):],
                                          fixed[:, int(fixed.shape[1] * 0.7):])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
            readback = cad.ezdxf.readfile(str(path))
            self.assertEqual([e.dxf.text for e in readback.modelspace().query("TEXT")], ["图", "图"])
            self.assertEqual(len(list(readback.modelspace().query("HATCH"))), 1)


if __name__ == "__main__":
    unittest.main()
