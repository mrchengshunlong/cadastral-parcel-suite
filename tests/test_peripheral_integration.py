"""Production ring-region regression for a true island inside a parcel hole."""
import hashlib
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from shapely.geometry import MultiPolygon, Polygon, box
from shp_to_dxf import point_allowed_region, point_ring


class PeripheralIntegrationTests(unittest.TestCase):
    def test_island_outside_band_survives_other_parts_holes(self):
        shell = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)],
                        [[(20, 20), (20, 80), (80, 80), (80, 20)]])
        island = box(40, 40, 60, 60)
        source = MultiPolygon([shell, island])
        self.assertTrue(source.is_valid)
        digest = hashlib.sha256(source.wkb).hexdigest()
        point = {"name": "J20", "xy": (60, 50), "part": 1, "ring": 0}
        region = point_allowed_region(point, source, box(-10, -10, 110, 110), 5)
        # Filling every part's exterior incorrectly erases this whole band.
        self.assertTrue(region.covers(box(61, 48, 63, 52)))
        self.assertEqual(region.intersection(source).area, 0)
        self.assertFalse(region.intersects(box(58, 48, 59, 52)))
        self.assertTrue(box(-10, -10, 110, 110).covers(region))
        inferred = {"name": "J20", "xy": point["xy"]}
        self.assertEqual(point_ring(inferred, source)[:2], (1, 0))
        self.assertTrue(region.equals(point_allowed_region(inferred, source,
                                                          box(-10, -10, 110, 110), 5)))
        self.assertEqual(hashlib.sha256(source.wkb).hexdigest(), digest)


if __name__ == "__main__":
    unittest.main()
