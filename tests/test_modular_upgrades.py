"""全面验证 V2 核心无损算法修复与 5 大模块化可切换功能（拓扑清洗、自适应抽稀/J1锚定/隐号、摆正去重/视觉四至、双引擎调查表、扩展导出与方案预设）。"""
from __future__ import annotations

import math
from pathlib import Path
import sys
import tempfile
import unittest

import docx
from docx.oxml.ns import qn
import ezdxf
import fitz
from PIL import Image
from python_calamine import CalamineWorkbook
import shapefile
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box

CODE_DIR = Path(__file__).resolve().parents[1] / "code"
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from djdcb_docx import normalize_sign_rows_anchor_j1
from export_extras import build_pdf_print_bundle, write_batch_summary_xlsx
from jzd_xlsx import write_jzd_xlsx
from parcel_ui.presets import active_module_badges, apply_preset_to_form
from parcel_ui.state import JobForm
from placement_rules import clean_four_side_regions
from qjdcb_standard_docx import write_standard_qjdcb_docx
from rendering import (
    detect_inner_map_frame,
    normalize_dxf_cjk_fonts,
    render_dxf_inner_frame_hd,
    render_dxf_vector_pdf,
)
from sector_layout import build_exterior_sectors, centered_sector_candidate_centers
from thinning_strategies import (
    choose_adaptive_paper_tolerance_mm,
    load_j1_anchor_points,
    match_j1_anchor_for_parcel,
    rotate_points_to_anchor,
    thin_dense_point_labels_in_dxf,
    vw_make_control_points,
)
from topology_clean import (
    backfill_open_gaps_from_fallback,
    clean_neighbor_topology,
    compute_visual_four_sides,
    shift_geometry_x,
    strip_degenerate_rings,
)


class CoreGeometryAndSectorTests(unittest.TestCase):
    def test_cgcs2000_8digit_sector_noding_and_centered_candidates(self):
        # 36带 8 位大坐标（历史上在 ~1e-10m 处易发生 polygonize 失败）
        ox, oy = 36684512.345, 3351234.678
        main = box(ox, oy, ox + 100.0, oy + 80.0)
        frame = box(ox - 80.0, oy - 80.0, ox + 180.0, oy + 160.0)
        seps = [
            LineString([(ox, oy + 80.0), (ox, oy + 110.0)]),
            LineString([(ox + 100.0, oy + 80.0), (ox + 100.0, oy + 110.0)]),
            LineString([(ox + 100.0, oy), (ox + 100.0, oy - 30.0)]),
            LineString([(ox, oy), (ox, oy - 30.0)]),
        ]
        unit = 1.0  # 1:1000
        sectors = build_exterior_sectors(main, seps, frame, unit)
        self.assertGreaterEqual(len(sectors), 4)
        north_contact = LineString([(ox, oy + 80.0), (ox + 100.0, oy + 80.0)])
        north_sec = next(s for s in sectors if s.covers(Point(ox + 50.0, oy + 110.0)))
        cands = centered_sector_candidate_centers(
            north_contact, north_sec, width=20.0, height=5.0, unit=unit, geometry=main, direction="north", bounds=frame
        )
        self.assertTrue(len(cands) >= 1)
        cx, cy = cands[0]
        self.assertTrue(north_sec.covers(Point(cx, cy)))
        # 应尽量落在距红线 10mm 外，不侵占 J 点保护圈
        self.assertGreater(Point(cx, cy).distance(main.boundary), 8.0)


class TopologyCleanTests(unittest.TestCase):
    def test_strip_degenerate_rings_and_shift_x(self):
        good = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)], [[(4, 4), (4.01, 4), (4.01, 4.01), (4, 4.01)]])
        tiny = box(20, 20, 20.01, 20.01)
        mp = MultiPolygon([good, tiny])
        cleaned = strip_degenerate_rings(mp, min_part_area=0.05, min_hole_area=0.05)
        self.assertEqual(cleaned.geom_type, "Polygon")
        self.assertEqual(len(cleaned.interiors), 0)
        shifted = shift_geometry_x(cleaned, 36000000.0)
        self.assertAlmostEqual(shifted.bounds[0], 36000000.0, places=3)

    def test_clean_topology_snaps_sliver_stitches_hole_preserves_open_state_land(self):
        main = box(0, 0, 100, 100)
        # 北邻：紧贴主边界但留了一条 0.4m 平行夹缝（两端被西邻与东北邻封住，未通向 3m 环带外缘）
        north_nb = box(-20, 100.4, 120, 130)
        # 东北邻：封住东侧上半段（y=60..100.4）；东侧下半段（y=0..60）保持完全敞开（真实国有土地，绝不可被吞并！）
        ne_nb = box(100, 60, 130, 100.4)
        # 西邻：紧贴主边界，但内部夹着一个 12 m² 封闭碎洞（6m × 2m）
        west_nb = box(-30, -20, 0, 100.4).difference(box(-2, 40, 0, 46))
        # 南邻：紧贴主边界
        south_nb = box(-20, -30, 100, 0)
        raw = [
            {"ZDDM": "NB1", "QLRMC": "北村一组", "geometry": north_nb},
            {"ZDDM": "NB2", "QLRMC": "西村二组", "geometry": west_nb},
            {"ZDDM": "NB3", "QLRMC": "南村三组", "geometry": south_nb},
            {"ZDDM": "NB4", "QLRMC": "东北村五组", "geometry": ne_nb},
        ]
        cleaned, stats = clean_neighbor_topology(main, raw, gap_tol_m=3.0, hole_max_m2=50.0, open_touch_m=0.5)
        by_name = {r["QLRMC"]: r["geometry"] for r in cleaned}
        self.assertGreaterEqual(stats["slivers_snapped"], 1)
        self.assertGreaterEqual(stats["open_gaps_preserved"], 1)
        # 北侧平行夹缝已吸附，北邻直接贴合主边界
        self.assertLess(by_name["北村一组"].distance(LineString([(10, 100), (90, 100)])), 0.05)
        # 西侧 12m² 碎洞已缝合
        self.assertTrue(by_name["西村二组"].covers(Point(-1.0, 43.0)))
        # 东侧下半段敞开国有土地绝对没有被任何邻宗吞并
        self.assertFalse(any(g.covers(Point(101.5, 30.0)) for g in by_name.values()))

        # 兜底所有权底图按需补漏东侧敞开缺口
        fb = [{"ZDDM": "FB1", "QLRMC": "东村四组", "geometry": box(100, -10, 140, 65)}]
        filled, bf_stats = backfill_open_gaps_from_fallback(main, cleaned, fb, gap_tol_m=3.0)
        self.assertTrue(bf_stats["backfilled"])
        self.assertIn("东村四组", {r["QLRMC"] for r in filled})

    def test_visual_four_sides_handles_deep_concave_u_shape(self):
        # U 形深凹宗地（开口朝北，北侧凹槽内被另一村填充，但真北外缘是北村）
        u_poly = Polygon([
            (0, 0), (100, 0), (100, 100), (75, 100),
            (75, 30), (25, 30), (25, 100), (0, 100),
        ])
        neighbors = [
            {"oid": 1, "geometry": box(-20, 100, 120, 130), "attributes": {"QLRMC": "北村"}},
            {"oid": 2, "geometry": box(100, -20, 130, 120), "attributes": {"QLRMC": "东村"}},
            {"oid": 3, "geometry": box(-20, -30, 120, 0), "attributes": {"QLRMC": "南村"}},
            {"oid": 4, "geometry": box(-30, -20, 0, 120), "attributes": {"QLRMC": "西村"}},
            {"oid": 5, "geometry": box(25, 30, 75, 100), "attributes": {"QLRMC": "内湾村"}},
        ]
        sides = compute_visual_four_sides(u_poly, neighbors)
        self.assertEqual(sides["east"], "东村")
        self.assertEqual(sides["south"], "南村")
        self.assertEqual(sides["west"], "西村")


class ThinningAndJ1Tests(unittest.TestCase):
    def test_adaptive_thinning_and_j1_rotation(self):
        # 构造 120 顶点平滑圆形宗地
        pts_ring = [(100.0 + 50.0 * math.cos(2 * math.pi * i / 120), 200.0 + 50.0 * math.sin(2 * math.pi * i / 120)) for i in range(120)]
        circle = Polygon(pts_ring)
        tol_mm = choose_adaptive_paper_tolerance_mm(circle, scale_est=1000, target_max_pts=40, max_area_err_pct=1.5)
        self.assertGreater(tol_mm, 0.0)
        self.assertLessEqual(tol_mm, 20.0)

        # 外部 J1 锚点 SHP 读取 + 旋转
        with tempfile.TemporaryDirectory() as tmp:
            j1_shp = Path(tmp) / "j1.shp"
            w = shapefile.Writer(str(j1_shp), shapeType=shapefile.POINT)
            w.field("NAME", "C", 20)
            w.point(150.0, 200.0)  # 正东顶点
            w.record("J1")
            w.close()
            anchors = load_j1_anchor_points(j1_shp)
            self.assertEqual(len(anchors), 1)
            hit = match_j1_anchor_for_parcel(circle, anchors, max_dist_m=5.0)
            self.assertIsNotNone(hit)
            raw_pts = [{"name": f"J{i+1}", "xy": xy, "part": 0, "ring": 0} for i, xy in enumerate(pts_ring[:12])]
            rot = rotate_points_to_anchor(raw_pts, (150.0, 200.0))
            self.assertEqual(rot[0]["name"], "J1")
            self.assertAlmostEqual(rot[0]["xy"][0], 150.0, places=3)

    def test_dense_j_label_thinning_keeps_circles_j1_and_junctions(self):
        with tempfile.TemporaryDirectory() as tmp:
            dxf_p = Path(tmp) / "dense.dxf"
            doc = ezdxf.new("R2010")
            msp = doc.modelspace()
            pts = []
            for i in range(10):
                xy = (float(i * 1.5), 0.0)  # 1.5m apart at 1:1000 -> 1.5mm (< 4.6mm)
                pts.append({"name": f"J{i+1}", "xy": xy, "part": 0, "ring": 0, "junction_required": (i == 5)})
                msp.add_circle(xy, 0.7, dxfattribs={"layer": "JZD"})
                msp.add_text(f"J{i+1}", dxfattribs={"layer": "POINT_LABEL", "height": 2.0, "insert": (xy[0], 1.5)})
            doc.saveas(str(dxf_p))

            info = thin_dense_point_labels_in_dxf(dxf_p, pts, divider_anchors=[pts[5]["xy"]], scale=1000, min_dist_mm=4.6)
            self.assertGreater(info["hidden_count"], 0)
            self.assertIn("J1", info["mandatory_names"])
            self.assertIn("J6", info["mandatory_names"])

            doc2 = ezdxf.readfile(str(dxf_p))
            circles = list(doc2.modelspace().query('CIRCLE[layer=="JZD"]'))
            labels = {e.dxf.text for e in doc2.modelspace().query('TEXT[layer=="POINT_LABEL"]')}
            self.assertEqual(len(circles), 10)  # 全部圆圈必须完整保留
            self.assertIn("J1", labels)
            self.assertIn("J6", labels)
            self.assertLess(len(labels), 10)

    def test_vw_make_control_points_large_ring_preserves_area_and_locks(self):
        # 600-vertex sinusoidal ring: VW thinning reduces to target count with <1.5% area error and keeps locks
        pts_ring = [
            (
                1000.0 + (200.0 + 25.0 * math.sin(12 * math.pi * i / 600)) * math.cos(2 * math.pi * i / 600),
                2000.0 + (200.0 + 25.0 * math.sin(12 * math.pi * i / 600)) * math.sin(2 * math.pi * i / 600),
            )
            for i in range(600)
        ]
        poly = Polygon(pts_ring)
        locks = {(0, 0): {100, 300, 450}}
        pts, reports = vw_make_control_points(
            poly, tolerance=5.0, locked_by_ring=locks, target_max_pts=120, max_area_err_pct=1.5,
        )
        self.assertLessEqual(len(pts), 150)
        self.assertGreaterEqual(len(pts), 60)
        kept_indices = {p["vertex_index"] for p in pts}
        self.assertTrue({100, 300, 450}.issubset(kept_indices))
        self.assertTrue(all(p["source"] == "vw_thinning" for p in pts))
        approx = Polygon([p["xy"] for p in pts])
        if not approx.is_valid:
            approx = approx.buffer(0)
        self.assertLessEqual(abs(approx.area - poly.area) / poly.area, 0.015)
        self.assertTrue(reports[0]["combined_candidate_valid"])

        # Small ring (<= 400 vertices) delegates to standard make_control_points
        small = Polygon(pts_ring[::6])
        s_pts, _ = vw_make_control_points(small, tolerance=2.0, target_max_pts=50)
        self.assertTrue(all(p["source"] == "trial_thinning" for p in s_pts))

    def test_adaptive_j_font_mm_and_ui_toggle_roundtrip(self):
        from control_rules import adaptive_j_font_mm
        from point_association import check_joint_association

        self.assertEqual(adaptive_j_font_mm(500), (2.0, 1.6))
        self.assertEqual(adaptive_j_font_mm(2000), (2.0, 1.6))
        self.assertEqual(adaptive_j_font_mm(5000), (1.8, 1.4))
        self.assertEqual(adaptive_j_font_mm(15000), (1.5, 1.2))
        self.assertEqual(adaptive_j_font_mm(50000), (1.3, 1.1))

        # Default j_font_mode is 'auto'; 'manual' survives to_config -> from_config
        f_default = JobForm()
        self.assertEqual(f_default.j_font_mode, "auto")
        self.assertNotIn("j_font_mode", f_default.to_config().get("drawing_options", {}))
        f_manual = JobForm(j_font_mode="manual")
        cfg = f_manual.to_config()
        self.assertEqual(cfg["drawing_options"]["j_font_mode"], "manual")
        f_back = JobForm.from_config(cfg)
        self.assertEqual(f_back.j_font_mode, "manual")

        # Dual lower-bound + unmasked dominance proof matches exact assignment on well-separated ring
        ring = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)]).exterior
        anchors = {"point:J1": (0.0, 50.0), "point:J2": (100.0, 50.0), "point:J3": (50.0, 100.0)}
        centers = {"point:J1": (-5.0, 50.0), "point:J2": (105.0, 50.0), "point:J3": (50.0, 105.0)}
        proof = check_joint_association(centers, anchors, set(anchors), clearance=0.4, ring=ring)
        self.assertTrue(proof["valid"])
        self.assertEqual(len(proof["gaps"]), 3)
        self.assertTrue(all(g["alternative_extra_distance"] > g["required_margin"] for g in proof["gaps"]))


class OwnerDedupAndSignTests(unittest.TestCase):
    def test_clean_four_side_regions_smart_cap_preserves_state_land(self):
        main = box(0, 0, 100, 100)
        # 同一村组沿北侧被切出 3 段，外加 1 段真实国有土地开口
        nb_a = box(0, 100, 100, 130)
        c1 = LineString([(0, 100), (25, 100)])
        c2 = LineString([(35, 100), (65, 100)])
        c3 = LineString([(75, 100), (100, 100)])
        c_state = LineString([(25, 100), (35, 100)])
        context = {
            "contacts": [
                {"oid": 1, "part": 0, "ring": 0, "confirmed": True, "relation": "shared_edge", "contact_geometry": c1},
                {"oid": 1, "part": 0, "ring": 0, "confirmed": True, "relation": "shared_edge", "contact_geometry": c2},
                {"oid": 1, "part": 0, "ring": 0, "confirmed": True, "relation": "shared_edge", "contact_geometry": c3},
            ],
        }
        regions = [
            {"oid": 1, "part": 0, "ring": 0, "geometry": nb_a},
            {"oid": None, "part": 0, "ring": 0, "geometry": box(25, 100, 35, 120),
             "contact_geometry_override": c_state, "display_override": "国有土地"},
        ]
        res = clean_four_side_regions(
            regions, context, main,
            owner_resolver=lambda r: "国有土地" if r.get("oid") is None else "测试村一组",
            dedup_mode="smart_cap",
        )
        real_north = [r for r in res if r.get("oid") == 1 and r.get("display_direction") == "north"]
        state_items = [r for r in res if r.get("oid") is None]
        self.assertEqual(len(real_north), 1)  # 同方向同名村组合并为 1 处
        self.assertEqual(len(state_items), 1)  # 真实国有土地开口完整保留

    def test_sign_rows_anchor_j1(self):
        pts = [{"name": f"J{i}", "xy": (float(i), 0.0), "part": 0, "ring": 0} for i in range(1, 15)]
        raw = [
            {"start": "J4", "mid": "J5-J8", "end": "J9", "neighbor": "东邻"},
            {"start": "J9", "mid": "J10-J14、J1-J3", "end": "J4", "neighbor": "西邻"},
        ]
        anchored = normalize_sign_rows_anchor_j1(raw, pts)
        self.assertEqual(len(anchored), 3)
        self.assertEqual((anchored[0]["start"], anchored[0]["mid"], anchored[0]["end"]), ("J1", "J2-J3", "J4"))
        self.assertEqual((anchored[1]["start"], anchored[1]["end"]), ("J4", "J9"))
        self.assertEqual((anchored[2]["start"], anchored[2]["mid"], anchored[2]["end"]), ("J9", "J10-J14", "J1"))


class DocxXlsxAndExtrasTests(unittest.TestCase):
    def test_standard_qjdcb_docx_with_sketch_and_jzd_appendix_row_heights(self):
        pts = [
            {"name": f"J{i+1}", "xy": (36680000.0 + 30 * math.cos(2 * math.pi * i / 12), 3350000.0 + 30 * math.sin(2 * math.pi * i / 12)), "part": 0, "ring": 0}
            for i in range(12)
        ]
        poly = Polygon([p["xy"] for p in pts])
        sign_rows = [{"start": "J1", "mid": "J2-J12", "end": "J1", "neighbor": "邻村一组"}]
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "map.png"
            Image.new("RGB", (600, 660), "white").save(png)
            out_docx = Path(tmp) / "std_qjdcb.docx"
            info = write_standard_qjdcb_docx(
                out_docx, pts,
                parcel_id="510000000001GB00001",
                owner="示例管理单位",
                area=2800.55,
                scale=1000,
                zl="测试镇测试村",
                four_sides={"north": "北邻", "east": "东邻", "south": "南邻", "west": "西邻"},
                sign_rows=sign_rows,
                main_geom=poly,
                png_path=png,
                meta={"owner_id_no": "11510000000000001X", "legal_rep": "张三", "building_footprint_m2": "85.20"},
                todo_mode="mark",
                include_sketch_map=True,
                include_jzd_appendix=True,
            )
            self.assertTrue(out_docx.is_file())
            self.assertEqual(info["template_mode"], "standard")
            doc = docx.Document(str(out_docx))
            # 验证法人证件号绝不回退为单位信用代码（P0-4）
            t0 = doc.tables[0]
            row8_texts = [c.text.strip() for c in t0.rows[8].cells]
            self.assertNotIn("11511623000000001X", row8_texts)
            # 验证末尾界址点成果表 R08 首行行高 >= 300 twips (15.6pt = 312) 杜绝 J1 压字
            jzd_tbl = next(t for t in doc.tables if "界" in t.rows[0].cells[0].text and "成" in t.rows[0].cells[0].text)
            trPr = jzd_tbl.rows[8]._tr.find(qn("w:trPr"))
            th = trPr.find(qn("w:trHeight"))
            self.assertGreaterEqual(int(th.get(qn("w:val"))), 300)

    def test_jzd_xlsx_with_optional_building_footprint_header(self):
        pts = [
            {"name": "J1", "xy": (500000.0, 3000000.0), "part": 0, "ring": 0},
            {"name": "J2", "xy": (500020.0, 3000000.0), "part": 0, "ring": 0},
            {"name": "J3", "xy": (500020.0, 3000020.0), "part": 0, "ring": 0},
            {"name": "J4", "xy": (500000.0, 3000020.0), "part": 0, "ring": 0},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "jzd_bf.xlsx"
            info = write_jzd_xlsx(
                out, pts, parcel_id="P001", owner="测试单位", area=400.0,
                building_footprint_m2="128.50", show_building_footprint=True,
            )
            self.assertEqual(info["block_rows"], 82)
            rows = CalamineWorkbook.from_path(str(out)).get_sheet_by_index(0).to_python()
            self.assertIn("建筑占地(平方米)：128.50", str(rows[5][0]))

    def test_render_pdf_inner_frame_bundle_and_summary_xlsx(self):
        with tempfile.TemporaryDirectory() as tmp:
            dxf_p = Path(tmp) / "sample.dxf"
            doc = ezdxf.new("R2010")
            doc.styles.new("CJK", dxfattribs={"font": "SimSun.ttf"})
            msp = doc.modelspace()
            # 180 x 200 inner frame
            msp.add_lwpolyline([(0, 0), (180, 0), (180, 200), (0, 200)], close=True, dxfattribs={"layer": "0"})
            msp.add_lwpolyline([(30, 30), (150, 30), (150, 170), (30, 170)], close=True, dxfattribs={"layer": "PARCEL_BOUNDARY", "color": 1})
            doc.saveas(str(dxf_p))

            doc_r = ezdxf.readfile(str(dxf_p))
            self.assertTrue(normalize_dxf_cjk_fonts(doc_r))
            self.assertEqual(doc_r.styles.get("CJK").dxf.font, "simsun.ttc")
            self.assertIsNotNone(detect_inner_map_frame(doc_r))

            inner_png = render_dxf_inner_frame_hd(dxf_p, Path(tmp) / "inner.png", dpi=150, target_width_px=600)
            self.assertTrue(inner_png.is_file())

            pdf_a3 = render_dxf_vector_pdf(dxf_p, Path(tmp) / "a3.pdf", paper="A3")
            pdf_a4 = render_dxf_vector_pdf(dxf_p, Path(tmp) / "a4.pdf", paper="A4")
            with fitz.open(str(pdf_a3)) as d3:
                self.assertEqual(len(d3), 1)
                self.assertTrue(835 <= d3[0].rect.width <= 848 and 1185 <= d3[0].rect.height <= 1197)
            with fitz.open(str(pdf_a4)) as d4:
                self.assertEqual(len(d4), 1)
                self.assertTrue(588 <= d4[0].rect.width <= 602 and 835 <= d4[0].rect.height <= 848)

            bundle = build_pdf_print_bundle([("宗地A", pdf_a3), ("宗地B", pdf_a4)], Path(tmp) / "bundle.pdf")
            self.assertEqual((bundle["parcels"], bundle["pages"], bundle["bookmarks"]), (2, 2, 2))
            with fitz.open(bundle["path"]) as db:
                self.assertEqual([t[1] for t in db.get_toc()], ["宗地A", "宗地B"])

            sum_out = Path(tmp) / "summary.xlsx"
            res = write_batch_summary_xlsx([{"序号": 1, "宗地代码": "P001", "状态": "ok"}], sum_out)
            self.assertEqual(res["rows"], 1)
            srows = CalamineWorkbook.from_path(str(sum_out)).get_sheet_by_index(0).to_python()
            self.assertEqual(srows[1][1], "P001")


class PresetsAndModularStateTests(unittest.TestCase):
    def test_presets_and_full_modular_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            shp = Path(tmp) / "a.shp"
            shp.write_bytes(b"")
            base = JobForm(source=str(shp), output=str(Path(tmp) / "out"),
                           fields={"parcel_id": "ZDDM", "owner": "QLRMC", "area": "", "village": "", "group": ""})
            self.assertEqual(active_module_badges(base), [])

            enh = apply_preset_to_form(base, "complex_enhanced")
            self.assertEqual(enh.source, base.source)
            self.assertEqual(enh.topology_clean_mode, "standard")
            self.assertEqual(enh.thinning_mode, "adaptive")
            self.assertEqual(enh.owner_label_style, "sector_centered")
            self.assertEqual(enh.owner_dedup_mode, "smart_cap")
            self.assertEqual(enh.four_sides_mode, "visual_normal")
            self.assertEqual(enh.djdcb_engine, "standard")
            self.assertTrue(enh.djdcb_anchor_j1)
            self.assertEqual(enh.export_vector_pdf, "A3")
            self.assertGreaterEqual(len(active_module_badges(enh)), 8)

            enh.meta_ownership = "国家"
            enh.meta_land_use = "公共管理与公共服务用地"
            enh.meta_land_use_code = "0801"
            enh.neighbor_crs_shift_x = "36000000"
            cfg = enh.to_config()
            loaded = JobForm.from_config(cfg)
            self.assertEqual(loaded, enh)


class EndToEndModularBatchTests(unittest.TestCase):
    def test_full_batch_with_all_modular_features_enabled(self):
        from batch_engine import run_batch

        prj = (
            'PROJCS["CGCS2000_3_Degree_GK_Zone_36",GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",'
            'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
            'UNIT["Degree",0.0174532925199433]],PROJECTION["Gauss_Kruger"],PARAMETER["False_Easting",36500000.0],'
            'PARAMETER["False_Northing",0.0],PARAMETER["Central_Meridian",108.0],PARAMETER["Scale_Factor",1.0],'
            'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]'
        )
        ox, oy = 36680000.0, 3350000.0
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            main_shp = tmp_p / "main.shp"
            nb_shp = tmp_p / "neighbors.shp"
            out_dir = tmp_p / "batch_out"

            w1 = shapefile.Writer(str(main_shp), shapeType=shapefile.POLYGON, encoding="utf-8")
            w1.field("ZDDM", "C", 40)
            w1.field("QLRMC", "C", 60)
            w1.field("SCMJ", "N", 16, 2)
            # 16-vertex rounded parcel
            ring = [
                (ox + 60.0 * math.cos(2 * math.pi * i / 16), oy + 45.0 * math.sin(2 * math.pi * i / 16))
                for i in range(16)
            ]
            ring.reverse()  # CW outer ring
            w1.poly([ring + [ring[0]]])
            w1.record("510000000001GB00099", "测试管理单位", 8200.0)
            w1.close()
            main_shp.with_suffix(".prj").write_text(prj, encoding="utf-8")
            main_shp.with_suffix(".cpg").write_text("UTF-8", encoding="ascii")

            main_poly = Polygon(ring)
            w2 = shapefile.Writer(str(nb_shp), shapeType=shapefile.POLYGON, encoding="utf-8")
            w2.field("ZDDM", "C", 40)
            w2.field("QLRMC", "C", 60)
            n_poly = box(ox - 120, oy, ox + 120, oy + 120).difference(main_poly)
            s_poly = box(ox - 120, oy - 120, ox + 120, oy).difference(main_poly)
            for idx, (nm, g) in enumerate([("北村一组", n_poly), ("南村二组", s_poly)], start=1):
                ext = list(g.exterior.coords)
                if Polygon(ext).exterior.is_ccw:
                    ext = list(reversed(ext))
                w2.poly([ext])
                w2.record(f"NB00{idx}", nm)
            w2.close()
            nb_shp.with_suffix(".prj").write_text(prj, encoding="utf-8")
            nb_shp.with_suffix(".cpg").write_text("UTF-8", encoding="ascii")

            form = apply_preset_to_form(
                JobForm(
                    source=str(main_shp),
                    output=str(out_dir),
                    neighbor_source=str(nb_shp),
                    fields={"parcel_id": "ZDDM", "owner": "QLRMC", "area": "SCMJ", "village": "", "group": ""},
                    workers="1",
                    require_dwg=False,
                    simple_export=False,
                ),
                "complex_enhanced",
            )
            form.meta_ownership = "国家"
            form.meta_land_use = "公共管理与公共服务用地"
            form.meta_land_use_code = "0801"
            cfg = form.to_config(max_workers=4)
            res = run_batch(cfg)
            summary = res["summary"]
            self.assertEqual(summary["requested"], 1)
            self.assertEqual(summary["generated"], 1)
            self.assertEqual(summary["failed"], 0)
            # 验证全部扩展成果落地
            self.assertTrue((out_dir / "宗地图批量打印合集.pdf").is_file())
            self.assertTrue((out_dir / "批次汇总核对表.xlsx").is_file())
            self.assertEqual(len(list(out_dir.glob("*_框内.png"))), 1)
            pdfs = [p for p in out_dir.glob("*.pdf") if p.name != "宗地图批量打印合集.pdf"]
            self.assertEqual(len(pdfs), 1)
            with fitz.open(str(pdfs[0])) as dp:
                self.assertEqual(len(dp), 1)
                self.assertTrue(835 <= dp[0].rect.width <= 848)


if __name__ == "__main__":
    unittest.main()
