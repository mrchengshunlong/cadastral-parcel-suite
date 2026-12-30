import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from thinning import compute_thinning_report, select_control_vertices


class ThinningTests(unittest.TestCase):
    def setUp(self):
        self.ring = [(0, 0), (2, 0), (4, 0), (4, 2), (4, 4),
                     (2, 4), (0, 4), (0, 2), (0, 0)]

    def test_collinear_closed_ring(self):
        indices = select_control_vertices(self.ring, 0.1)
        self.assertEqual(indices, [6, 0, 2, 4])
        report = compute_thinning_report(self.ring, indices)
        self.assertEqual(report["original_point_count"], 8)
        self.assertEqual(report["selected_point_count"], 4)
        self.assertEqual(report["hausdorff_distance"], 0)
        self.assertEqual(report["area_difference"], 0)
        self.assertTrue(report["topology_consistent"])

    def test_concavity_survives_small_tolerance(self):
        ring = [(0, 0), (6, 0), (6, 6), (4, 6), (4, 2),
                (2, 2), (2, 6), (0, 6)]
        selected = select_control_vertices(ring, 0.2)
        self.assertIn(4, selected)
        self.assertIn(5, selected)
        self.assertTrue(compute_thinning_report(ring, selected)["selected_valid"])

    def test_rotated_closing_seam_is_deterministic(self):
        source = self.ring[:-1]
        expected = [source[i] for i in select_control_vertices(source, 0.1)]
        for shift in range(len(source)):
            shifted = source[shift:] + source[:shift]
            actual = [shifted[i] for i in select_control_vertices(shifted, 0.1)]
            self.assertEqual(expected, actual)

    def test_start_and_locked_source_indices(self):
        indices = select_control_vertices(self.ring, 0.1, start=1, locked=(3, 7))
        self.assertEqual(indices[0], 1)
        self.assertTrue({1, 3, 7}.issubset(indices))
        self.assertTrue(compute_thinning_report(self.ring, indices)["topology_consistent"])

    def test_zero_tolerance_retains_all(self):
        self.assertEqual(len(select_control_vertices(self.ring, 0)), 8)

    def test_locked_corner_conflict_refines_locally_instead_of_restoring_every_vertex(self):
        ring = [(6, 0), (3.05, 2.73), (6.48, 9.16), (1.87, 12.04), (2.05, 13.58),
                (-1.7, 12.39), (-1.42, 1.94), (-2.05, 9.48), (-8.8, 1.74), (-6.82, 0),
                (-8.18, -4.97), (-5.52, -2.11), (-1.63, -3.57), (-1.01, -10.29),
                (1.12, -8.92), (3.57, -4.97), (9.17, -7.41), (3.11, -1.77)]
        locked = (6, 11, 13, 15)
        selected = select_control_vertices(ring, 8, start=0, locked=locked)
        self.assertEqual(selected[0], 0)
        self.assertTrue(set(locked).issubset(selected))
        self.assertLess(len(selected), len(ring))
        self.assertTrue(compute_thinning_report(ring, selected)['topology_consistent'])

    def test_extreme_tolerance_still_valid(self):
        indices = select_control_vertices(self.ring, 1000, locked=(1, 3, 7))
        self.assertGreaterEqual(len(indices), 3)
        self.assertTrue(compute_thinning_report(self.ring, indices)["topology_consistent"])

    def test_reject_invalid_ring_and_parameters(self):
        with self.assertRaises(ValueError):
            select_control_vertices([(0, 0), (1, 1), (0, 1), (1, 0)], 1)
        for tolerance in (-1, float("nan")):
            with self.assertRaises(ValueError):
                select_control_vertices(self.ring, tolerance)
        with self.assertRaises(ValueError):
            select_control_vertices(self.ring, 1, locked=(8,))


if __name__ == "__main__":
    unittest.main()
