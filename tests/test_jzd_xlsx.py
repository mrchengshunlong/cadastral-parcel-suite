"""界址点成果表 .xlsx 分页、闭环、错开边长、精度切换、落款与打印分页符测试。"""
import math
from pathlib import Path
import sys
import tempfile
import unittest

CODE_DIR = Path(__file__).resolve().parents[1] / "code"
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from jzd_xlsx import DEFAULT_PAGE_ROWS, FOOTER_SUBROWS, HEADER_SUBROWS, table_pages_for_points, write_jzd_xlsx


def _circle_points(count, part=0, ring=0, start_index=1, radius=100.0, cx=35482000.0, cy=3190000.0):
    pts = []
    for i in range(count):
        ang = 2.0 * math.pi * i / count
        pts.append({
            "name": f"J{start_index + i}",
            "xy": (cx + radius * math.cos(ang), cy + radius * math.sin(ang)),
            "part": part,
            "ring": ring,
        })
    return pts


class JzdXlsxTest(unittest.TestCase):
    def test_single_ring_one_page_closure_and_coords_default_2_decimals(self):
        pts = [
            {"name": "J1", "xy": (35482192.024, 3190101.244), "part": 0, "ring": 0},
            {"name": "J2", "xy": (35482440.416, 3190124.564), "part": 0, "ring": 0},
            {"name": "J3", "xy": (35482509.201, 3190113.411), "part": 0, "ring": 0},
            {"name": "J4", "xy": (35482192.024, 3190001.244), "part": 0, "ring": 0},
        ]
        pages = table_pages_for_points(pts, page_rows=36)
        self.assertEqual(len(pages), 1)
        chunk = pages[0]
        self.assertEqual(len(chunk), 5)
        self.assertEqual([r["点号"] for r in chunk], ["J1", "J2", "J3", "J4", "J1"])
        # Default 2 decimals for both x/y and edge
        self.assertAlmostEqual(chunk[0]["x"], 3190101.24, places=2)
        self.assertAlmostEqual(chunk[0]["y"], 35482192.02, places=2)
        self.assertAlmostEqual(chunk[0]["edge_after"], 249.48, places=2)
        self.assertIsNone(chunk[-1]["edge_after"])

        # Independent precision: 3 decimals for coords, 2 decimals for edge
        pages_32 = table_pages_for_points(pts, page_rows=36, coord_decimals=3, edge_decimals=2)
        self.assertAlmostEqual(pages_32[0][0]["x"], 3190101.244, places=3)
        self.assertAlmostEqual(pages_32[0][0]["edge_after"], 249.48, places=2)

    def test_exact_36_points_spills_with_repeated_boundary_point(self):
        pts = _circle_points(36)
        pages = table_pages_for_points(pts, page_rows=36)
        self.assertEqual(len(pages), 2)
        self.assertEqual(len(pages[0]), 36)
        self.assertEqual(pages[0][-1]["点号"], "J36")
        self.assertIsNone(pages[0][-1]["edge_after"])
        self.assertEqual([r["点号"] for r in pages[1]], ["J36", "J1"])
        self.assertIsNotNone(pages[1][0]["edge_after"])
        self.assertIsNone(pages[1][1]["edge_after"])

    def test_multi_ring_and_new_ring_at_last_slot_flushes_page(self):
        pts = _circle_points(34, part=0, ring=0, start_index=1) + _circle_points(5, part=0, ring=1, start_index=35)
        pages = table_pages_for_points(pts, page_rows=36)
        self.assertEqual(len(pages), 2)
        self.assertEqual(len(pages[0]), 35)
        self.assertEqual(pages[0][-1]["点号"], "J1")
        self.assertEqual([r["点号"] for r in pages[1]], ["J35", "J36", "J37", "J38", "J39", "J35"])

    def test_write_xlsx_multipage_layout_footer_precision_and_page_breaks(self):
        import openpyxl

        pts = _circle_points(80, part=0, ring=0, start_index=1) + _circle_points(10, part=0, ring=1, start_index=81)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "test.界址点成果表.xlsx"
            info = write_jzd_xlsx(
                out,
                pts,
                parcel_id="510000000001JA00002",
                owner="示例市示例区示例街道示例社区第一村民小组农民集体" * 2,
                area=440145.97,
                coord_decimals=3,
                edge_decimals=2,
                preparer="张三",
                reviewer="李四",
                table_date="2026年01月02日",
            )
            self.assertTrue(out.is_file())
            self.assertEqual(info["pages"], 3)
            self.assertEqual(info["points"], 90)
            self.assertEqual(info["block_rows"], 81)

            wb = openpyxl.load_workbook(out)
            ws = wb["界址点成果表"]
            block = HEADER_SUBROWS + 2 * DEFAULT_PAGE_ROWS + FOOTER_SUBROWS
            self.assertEqual(block, 81)
            self.assertEqual([b.id for b in ws.row_breaks.brk], [81, 162])
            for p in range(3):
                r0 = p * block + 1
                self.assertEqual(ws.cell(r0, 1).value, "界 址 点 成 果 表")
                self.assertEqual(ws.cell(r0, 5).value, f"第 {p + 1} 页")
                self.assertEqual(ws.cell(r0 + 1, 5).value, "共 3 页")
                self.assertIn("510000000001JA00002", ws.cell(r0 + 2, 1).value)
                self.assertIn("440145.97", ws.cell(r0 + 4, 1).value)
                self.assertGreater(ws.row_dimensions[r0 + 3].height, 16.0)
                footer_r = r0 + block - 1
                self.assertEqual(ws.cell(footer_r, 1).value, "制表：张三")
                self.assertEqual(ws.cell(footer_r, 3).value, "校审：李四")
                self.assertEqual(ws.cell(footer_r, 5).value, "2026年01月02日")
            merged = {str(r) for r in ws.merged_cells.ranges}
            self.assertIn("A9:A10", merged)
            self.assertIn("E10:E11", merged)
            self.assertEqual(ws["C9"].number_format, "0.000")
            self.assertEqual(ws["D9"].number_format, "0.000")
            self.assertEqual(ws["E10"].number_format, "0.00")
            wb.close()


if __name__ == "__main__":
    unittest.main()
