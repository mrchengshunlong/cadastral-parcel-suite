"""地籍调查表 .docx（封面、基本信息、界址标示表翻页、界址签章表翻页、界址说明表）单元测试。"""
import math
from pathlib import Path
import sys
import tempfile
import unittest

from docx import Document
from shapely.geometry import Polygon

CODE_DIR = Path(__file__).resolve().parents[1] / "code"
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from djdcb_docx import (
    build_neighbor_segments_and_four_sides,
    compute_grid_tfh,
    jzbs_pages_for_points,
    write_djdcb_docx,
)


def _circle_pts(count, cx=34599920.0, cy=3251890.0, r=30.0):
    pts = []
    for i in range(count):
        ang = math.pi * 0.75 - 2.0 * math.pi * i / count
        pts.append({
            "name": f"J{i + 1}",
            "xy": (cx + r * math.cos(ang), cy + r * math.sin(ang)),
            "part": 0,
            "ring": 0,
        })
    return pts


class DjdcbDocxTest(unittest.TestCase):
    def test_grid_tfh_matches_250m_kilometer_grid(self):
        poly = Polygon([
            (34599892.85, 3251864.72),
            (34599951.28, 3251864.72),
            (34599951.28, 3251918.81),
            (34599892.85, 3251918.81),
        ])
        self.assertEqual(compute_grid_tfh(poly), "3251.75-34599.75")

    def test_jzbs_pagination_25_points_splits_into_2_pages_with_j14_repeat(self):
        pts = _circle_pts(25)
        pages = jzbs_pages_for_points(pts, page_points=14, edge_decimals=2)
        self.assertEqual(len(pages), 2)
        self.assertEqual(len(pages[0]), 14)
        self.assertEqual(pages[0][-1]["name"], "J14")
        self.assertEqual(pages[0][-1]["edge_after"], "")
        self.assertEqual(pages[1][0]["name"], "J14")
        self.assertNotEqual(pages[1][0]["edge_after"], "")
        self.assertEqual(pages[1][-1]["name"], "J1")
        self.assertEqual(pages[1][-1]["edge_after"], "")

    def test_write_djdcb_docx_full_multipage_and_custom_markers(self):
        pts = _circle_pts(25)
        poly = Polygon([p["xy"] for p in pts])
        sign_rows = [
            {"start": f"J{i}", "mid": "", "end": f"J{i + 1}", "neighbor": f"邻宗{i}"}
            for i in range(1, 16)  # 15 rows -> 2 pages of 界址签章表
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "510000000001JA00001地籍调查表.docx"
            info = write_djdcb_docx(
                out,
                pts,
                parcel_id="510000000001JA00001",
                owner="示例村农民集体",
                area=1772.24,
                scale=500,
                zl="示例省示例市示例区示例乡示例村一组",
                tfh="",  # triggers automatic kilometer-grid TFH
                four_sides={"north": "北邻", "east": "东邻", "south": "南邻", "west": "西邻"},
                sign_rows=sign_rows,
                main_geom=poly,
                marker_type="无标志",
                line_type="两点连线",
                survey_unit="示例测绘单位",
                survey_date="2026年01月01日",
            )
            self.assertTrue(out.is_file())
            self.assertEqual(info["jzbs_pages"], 2)
            self.assertEqual(info["jzqz_pages"], 2)

            doc = Document(str(out))
            # Tables: 1 (基本) + 2 (标示) + 2 (签章) + 1 (说明) + 1 (末尾占位) = 7
            self.assertEqual(len(doc.tables), 7)
            t0 = doc.tables[0]
            self.assertEqual(t0.rows[1].cells[1].text.strip(), "示例村农民集体")
            self.assertEqual(t0.rows[12].cells[4].text.strip(), "510000000001JA00001")
            self.assertEqual(t0.rows[13].cells[2].text.strip(), "1:500")
            self.assertEqual(t0.rows[14].cells[2].text.strip(), "3251.75-34599.75")
            self.assertEqual(t0.rows[15].cells[1].text.strip(), "北：北邻")
            self.assertEqual(t0.rows[21].cells[3].text.strip(), "1772.24")

            # 界址标示表第1页：所有行仅勾无标志(C6)，瓷标志(C5)全空
            t_bs1 = doc.tables[1]
            self.assertEqual(t_bs1.rows[3].cells[0].text.strip(), "J1")
            self.assertEqual(t_bs1.rows[3].cells[6].text.strip(), "√")
            for ri in range(3, len(t_bs1._tbl.tr_lst)):
                self.assertEqual("".join(t_bs1._tbl.tr_lst[ri].tc_lst[5].itertext()).strip(), "")
            self.assertEqual(t_bs1.rows[3].cells[15].text.strip(), "√")
            self.assertEqual(t_bs1.rows[28].cells[0].text.strip(), "J14")

            # 封面「调查时间」保留 16pt 字号与原绘图 run
            date_p = next(p for p in doc.paragraphs if "调查时间：" in p.text)
            text_runs = [r for r in date_p.runs if r.text.strip()]
            self.assertEqual(len(text_runs), 1)
            self.assertEqual(text_runs[0].font.size.pt, 16.0)

            # 界址签章表第2页有第 14、15 条记录
            t_qz2 = doc.tables[4]
            self.assertEqual(t_qz2.rows[3].cells[0].text.strip(), "J14")
            self.assertEqual(t_qz2.rows[4].cells[0].text.strip(), "J15")

            # 界址说明表非空、闭合到 J1、且首行无缩进
            t_sm = doc.tables[5]
            self.assertIn("J1位于该宗地", t_sm.rows[1].cells[1].text)
            self.assertIn("走向J1；", t_sm.rows[2].cells[1].text)
            from docx.oxml.ns import qn
            for ri in (1, 2):
                pPr = t_sm.rows[ri].cells[1].paragraphs[0]._p.pPr
                self.assertIsNone(pPr.find(qn("w:ind")) if pPr is not None else None)

    def test_sign_rows_sync_with_dwg_separators_and_wrap_around_j1(self):
        # 14-point curved parcel where DWG separators sit at J4 and J9 (NOT J1)
        pts = _circle_pts(14)
        poly = Polygon([p["xy"] for p in pts])
        # Build 2 real curved neighbors meeting at J4 (idx 3) and J9 (idx 8)
        coords = list(poly.exterior.coords)[:-1]
        cx, cy = poly.centroid.x, poly.centroid.y
        def _sector_poly(a, b, r_out=80.0):
            # Walk ring coordinates from a -> b, then flare outward to enclose the curved arc
            arc = []
            k = a
            while True:
                arc.append(coords[k])
                if k == b:
                    break
                k = (k + 1) % len(coords)
            outer = []
            for px, py in reversed(arc):
                dx, dy = px - cx, py - cy
                L = math.hypot(dx, dy) or 1.0
                outer.append((cx + dx / L * r_out, cy + dy / L * r_out))
            return Polygon(arc + outer)

        nb_east = {"oid": 10, "geometry": _sector_poly(3, 8), "attributes": {"QLRMC": "东邻村一组"}}
        nb_west = {"oid": 20, "geometry": _sector_poly(8, 3), "attributes": {"QLRMC": "西邻村二组"}}
        context = {
            "separator_transitions": [
                {"part": 0, "ring": 0, "anchor": coords[3], "neighbor_oids": [20, 10]},
                {"part": 0, "ring": 0, "anchor": coords[8], "neighbor_oids": [10, 20]},
            ],
            "continuous_exterior_contacts": [],
            "contacts": [],
        }
        rows, sides = build_neighbor_segments_and_four_sides(
            pts, main_oid=1, main_geom=poly, neighbors=[nb_east, nb_west],
            owner_fn=lambda f: f["attributes"]["QLRMC"], context=context,
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["start"], "J4")
        self.assertEqual(rows[0]["end"], "J9")
        self.assertEqual(rows[0]["mid"], "J5-J8")
        self.assertEqual(rows[0]["neighbor"], "东邻村一组")
        self.assertEqual(rows[1]["start"], "J9")
        self.assertEqual(rows[1]["end"], "J4")
        self.assertEqual(rows[1]["mid"], "J10-J14、J1-J3")
        self.assertEqual(rows[1]["neighbor"], "西邻村二组")
        self.assertTrue(all(sides.values()))


if __name__ == "__main__":
    unittest.main()
