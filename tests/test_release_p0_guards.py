"""Regression tests for P0/P1 release guards, PolygonZ, print_scale, and dynamic title block."""
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from pyproj import CRS
from shapely.geometry import Polygon, box

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code"))

import ezdxf
import shapefile
from python_calamine import CalamineWorkbook
from docx import Document

import batch_engine
import jzd_xlsx
import parcel_dataset
import shp_to_dxf
import simple_export
import source_adapter
from template_dxf import prepare_template


GK_120E = CRS.from_epsg(4528).to_wkt() if False else (
    'PROJCS["CGCS2000_3_Degree_GK_CM_120E",GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",'
    'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
    'UNIT["Degree",0.0174532925199433]],PROJECTION["Gauss_Kruger"],PARAMETER["False_Easting",500000.0],'
    'PARAMETER["False_Northing",0.0],PARAMETER["Central_Meridian",120.0],PARAMETER["Scale_Factor",1.0],'
    'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]'
)
GK_117E = (
    'PROJCS["CGCS2000_3_Degree_GK_CM_117E",GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",'
    'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
    'UNIT["Degree",0.0174532925199433]],PROJECTION["Gauss_Kruger"],PARAMETER["False_Easting",500000.0],'
    'PARAMETER["False_Northing",0.0],PARAMETER["Central_Meridian",117.0],PARAMETER["Scale_Factor",1.0],'
    'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]'
)


def _write_poly_shp(path: Path, polys, attrs_list, prj_wkt=GK_120E, shape_type=shapefile.POLYGON):
    fields = list(attrs_list[0].keys())
    with shapefile.Writer(str(path), shapeType=shape_type, encoding="utf-8") as w:
        for f in fields:
            w.field(f, "C", size=60)
        for ring, attrs in zip(polys, attrs_list):
            if shape_type == shapefile.POLYGONZ:
                w.polyz([[(x, y, 100.0) for x, y in ring]])
            else:
                w.poly([ring])
            w.record(*[str(attrs[f]) for f in fields])
    if prj_wkt:
        path.with_suffix(".prj").write_text(prj_wkt, encoding="utf-8")
    path.with_suffix(".cpg").write_text("UTF-8", encoding="ascii")


class P0ReleaseGuardTests(unittest.TestCase):
    def test_p0_1_dwg_isolation_duplicate_guard_and_missing_cad_block(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            out.mkdir()
            simple_dir = Path(td) / "out_简易版"

            # Create sample DXF/XLSX/DOCX sets for ok, review, draft_saved
            results = [
                {"number": 1, "oid": 0, "parcel_id": "ZD001", "stem": "001_ZD001", "status": "ok", "source": "a.shp"},
                {"number": 2, "oid": 1, "parcel_id": "ZD002", "stem": "002_ZD002", "status": "review", "source": "a.shp"},
                {"number": 3, "oid": 2, "parcel_id": "ZD003", "stem": "003_ZD003", "status": "failed", "draft_saved": True, "source": "a.shp"},
            ]
            for r in results:
                s = r["stem"]
                (out / f"{s}.dxf").write_text("0\nEOF\n", encoding="ascii")
                (out / f"{s}.界址点成果表.xlsx").write_bytes(b"xlsx")
                (out / f"{s}.地籍调查表.docx").write_bytes(b"docx")
                if r.get("draft_saved"):
                    (out / f"{s}.问题说明.txt").write_text("manual fix", encoding="utf-8")

            # Missing both ODA and AutoCAD must block when require_dwg=True
            with mock.patch("simple_export.find_oda_converter", return_value=None), mock.patch(
                "simple_export.find_accoreconsole", return_value=None
            ):
                with self.assertRaisesRegex(RuntimeError, "ODA|AutoCAD"):
                    simple_export.export_simple_package(out, results, simple_dir=simple_dir, require_dwg=True)

            def fake_conv(src, dst):
                Path(dst).write_bytes(b"AC1018\x00\x00dummy-dwg")
                return True, str(dst)

            audit = simple_export.export_simple_package(
                out, results, simple_dir=simple_dir, require_dwg=True, remove_dxf=True, converter=fake_conv
            )
            self.assertTrue(audit["passed"])
            self.assertEqual(audit["delivered_formal"], 2)
            self.assertEqual(audit["isolated_manual"], 1)
            self.assertEqual(audit["remaining_dxf_count"], 0)
            self.assertEqual(list(out.glob("*.dxf")), [])
            self.assertTrue((simple_dir / "ZD001" / "ZD001.dwg").is_file())
            self.assertEqual((simple_dir / "ZD001" / "ZD001.dwg").read_bytes()[:6], b"AC1018")
            self.assertFalse((simple_dir / "ZD003").exists())
            self.assertTrue((simple_dir / "待人工修改" / "ZD003" / "ZD003.dwg").is_file())
            self.assertTrue((simple_dir / "待人工修改" / "ZD003" / "ZD003.问题说明.txt").is_file())

            # Duplicate parcel_id must refuse silent overwrite
            dup_results = [
                {"number": 1, "oid": 0, "parcel_id": "ZD_DUP", "stem": "001_ZD_DUP", "status": "ok", "source": "a.shp"},
                {"number": 2, "oid": 1, "parcel_id": "ZD_DUP", "stem": "002_ZD_DUP", "status": "failed", "draft_saved": True, "source": "a.shp"},
            ]
            for r in dup_results:
                s = r["stem"]
                (out / f"{s}.dxf").write_text("0\nEOF\n", encoding="ascii")
                (out / f"{s}.界址点成果表.xlsx").write_bytes(b"xlsx")
                (out / f"{s}.地籍调查表.docx").write_bytes(b"docx")
            dup_dir = Path(td) / "dup_simple"
            dup_audit = simple_export.export_simple_package(
                out, dup_results, simple_dir=dup_dir, require_dwg=True, remove_dxf=True, converter=fake_conv
            )
            self.assertFalse(dup_audit["passed"])
            self.assertEqual(len(dup_audit["duplicate_conflicts"]), 1)
            self.assertFalse((dup_dir / "ZD_DUP").exists())

    def test_p0_2_resume_detects_missing_or_edited_deliverables(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            (out / "记录").mkdir()
            (out / "日志").mkdir()
            dwg = out / "case1.dwg"
            xlsx = out / "case1.界址点成果表.xlsx"
            docx = out / "case1.地籍调查表.docx"
            dwg.write_bytes(b"AC1018_orig")
            xlsx.write_bytes(b"xlsx_orig")
            docx.write_bytes(b"docx_orig")
            deliverables = {
                "dwg": batch_engine._file_meta(dwg),
                "xlsx": batch_engine._file_meta(xlsx),
                "docx": batch_engine._file_meta(docx),
            }
            payload = {"fingerprint": "fp1", "deliverables": deliverables, "result": {"status": "ok", "stem": "case1"}}
            (out / "记录" / "case1.json").write_text(json.dumps(payload), encoding="utf-8")
            job = {"stem": "case1", "fingerprint": "fp1", "source_index": 0, "oid": 0, "parcel_id": "P1"}
            cfg = {"output": str(out), "resume": True, "require_dwg": True, "sources": [{}]}

            # All 3 deliverables present & unchanged -> cache hit
            with mock.patch.object(batch_engine, "_CONFIG", cfg), mock.patch.object(batch_engine, "_STOP", threading.Event()):
                res = batch_engine._run_case(job)
            self.assertTrue(res.get("cached"))
            self.assertEqual(res.get("status"), "ok")

            # Missing xlsx -> must NOT return cache hit (triggers rebuild)
            xlsx.unlink()
            with (
                mock.patch.object(batch_engine, "_CONFIG", cfg),
                mock.patch.object(batch_engine, "_STOP", threading.Event()),
                mock.patch.object(batch_engine, "_dataset", side_effect=RuntimeError("rebuilt")),
            ):
                res_rebuild = batch_engine._run_case(job)
            self.assertIn("rebuilt", res_rebuild.get("error", ""))

            # Manually edited docx -> blocked with protection error
            xlsx.write_bytes(b"xlsx_orig")
            docx.write_bytes(b"docx_manual_edit")
            with mock.patch.object(batch_engine, "_CONFIG", cfg), mock.patch.object(batch_engine, "_STOP", threading.Event()):
                res_edit = batch_engine._run_case(job)
            self.assertIn("人工修改", res_edit.get("error", ""))

    def test_p0_3_dual_shp_crs_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            main_shp = p / "main.shp"
            nb_shp = p / "nb.shp"
            ring = [(500000, 3000000), (500000, 3000050), (500050, 3000050), (500050, 3000000), (500000, 3000000)]
            nb_ring = [(500050, 3000000), (500050, 3000050), (500100, 3000050), (500100, 3000000), (500050, 3000000)]
            _write_poly_shp(main_shp, [ring], [{"ZDDM": "P1", "QLRMC": "甲组"}], prj_wkt=GK_120E)
            _write_poly_shp(nb_shp, [nb_ring], [{"ZDDM": "NB1", "QLRMC": "乙组"}], prj_wkt=GK_117E)

            cfg = {
                "sources": [{"path": str(main_shp), "encoding": "UTF-8", "fields": {"parcel_id": "ZDDM", "owner": "QLRMC"}, "oids": ""}],
                "adapter": {"neighbor_source": str(nb_shp), "neighbor_encoding": "UTF-8"},
            }
            with self.assertRaisesRegex(ValueError, "坐标系.*不一致"):
                source_adapter.prepare_run_dataset(cfg, p / "work")

    def test_p0_4_owner_override_modes_and_duplicate_ledger_guard(self):
        import xlsxwriter
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            main_shp = p / "main.shp"
            ring1 = [(500000, 3000000), (500000, 3000050), (500050, 3000050), (500050, 3000000), (500000, 3000000)]
            ring2 = [(500050, 3000000), (500050, 3000050), (500100, 3000050), (500100, 3000000), (500050, 3000000)]
            _write_poly_shp(
                main_shp,
                [ring1, ring2],
                [{"ZDDM": "ZD1", "QLRMC": "原权利人A"}, {"ZDDM": "ZD2", "QLRMC": ""}],
            )

            # Duplicate ledger parcel_id must fail
            dup_xlsx = p / "dup_ledger.xlsx"
            wb = xlsxwriter.Workbook(str(dup_xlsx))
            ws = wb.add_worksheet("台账")
            ws.write_row(0, 0, ["宗地代码", "权利人"])
            ws.write_row(1, 0, ["ZD1", "甲"])
            ws.write_row(2, 0, ["ZD1", "乙"])
            wb.close()
            with self.assertRaisesRegex(ValueError, "重复宗地代码"):
                source_adapter.prepare_run_dataset(
                    {
                        "sources": [{"path": str(main_shp), "encoding": "UTF-8", "fields": {"parcel_id": "ZDDM", "owner": "QLRMC"}, "oids": ""}],
                        "adapter": {"ledger_path": str(dup_xlsx)},
                    },
                    p / "w_dup",
                )

            # fill_empty preserves ZD1='原权利人A' and fills ZD2='默认权利人B'
            _, meta_fill, summary_fill = source_adapter.prepare_run_dataset(
                {
                    "sources": [{"path": str(main_shp), "encoding": "UTF-8", "fields": {"parcel_id": "ZDDM", "owner": "QLRMC"}, "oids": ""}],
                    "adapter": {"owner_override_mode": "fill_empty", "defaults": {"owner": "默认权利人B", "owner_id_no": "91510000001"}},
                },
                p / "w_fill",
            )
            self.assertEqual(meta_fill[0]["owner_name"], "原权利人A")
            self.assertEqual(meta_fill[1]["owner_name"], "默认权利人B")
            self.assertEqual(meta_fill[0]["legal_rep_id_no"], "")  # Must not fall back to owner_id_no
            self.assertEqual(summary_fill["owner_overrides"], [])

            # force_override replaces ZD1 too and records audit entry
            _, meta_force, summary_force = source_adapter.prepare_run_dataset(
                {
                    "sources": [{"path": str(main_shp), "encoding": "UTF-8", "fields": {"parcel_id": "ZDDM", "owner": "QLRMC"}, "oids": ""}],
                    "adapter": {"owner_override_mode": "force_override", "defaults": {"owner": "默认权利人B"}},
                },
                p / "w_force",
            )
            self.assertEqual(meta_force[0]["owner_name"], "默认权利人B")
            self.assertEqual(len(summary_force["owner_overrides"]), 1)

    def test_polygonz_flattening_excel_print_scale_and_title_block(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            z_shp = p / "polyz.shp"
            ring = [(500000, 3000000), (500000, 3000050), (500050, 3000050), (500050, 3000000), (500000, 3000000)]
            _write_poly_shp(z_shp, [ring], [{"ZDDM": "ZD_Z", "QLRMC": "三维权利人"}], shape_type=shapefile.POLYGONZ)
            info = parcel_dataset.inspect_source(z_shp, "UTF-8")
            self.assertTrue(info["has_z"])
            ds = parcel_dataset.ParcelDataset(z_shp, {"parcel_id": "ZDDM", "owner": "QLRMC"})
            self.assertFalse(ds.by_oid[0]["geometry"].has_z)

            # Excel print scale
            pts = [{"name": f"J{i+1}", "xy": (500000 + i, 3000000), "part": 0, "ring": 0} for i in range(4)]
            xlsx_out = p / "jzd.xlsx"
            res = jzd_xlsx.write_jzd_xlsx(xlsx_out, pts, parcel_id="ZD_Z", owner="测试", area=2500.0)
            self.assertIn("print_scale", res)
            self.assertTrue(50 <= res["print_scale"] <= 95)

            # Dynamic title block placeholders in bundled data/模板.dxf
            profile = shp_to_dxf.load_profile()
            profile["drawing"]["dxf_title_block"] = {
                "drawer": "张制图",
                "reviewer": "李审核",
                "draw_date": "2026年12月16日",
                "review_date": "2026年12月16日",
                "survey_note": "2026年12月解析法测图",
            }
            doc, _, _, report = prepare_template(ROOT / "data" / "模板.dxf", 500, (500025, 3000025))
            doc = shp_to_dxf.new_document(profile, doc)
            main = {"oid": 0, "geometry": box(500000, 3000000, 500050, 3000050), "attributes": {"ZDTYBM": "ZD_Z", "QLRMC": "测试"}}
            shp_to_dxf.fill_template_values(doc.modelspace(), report, main, profile, 500)
            texts = {e.dxf.text for e in doc.modelspace().query("TEXT")}
            for expected in ("张制图", "李审核", "2026年12月16日", "2026年12月解析法测图", "2500.00 平方米"):
                self.assertIn(expected, texts)

    def test_p1_non_ascii_temp_dwg_conversion_and_safe_parcel_name(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            non_ascii_tmp = p / "用户 张伟 Temp"
            non_ascii_tmp.mkdir()
            dxf_in = p / "in.dxf"
            dxf_in.write_text("0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n", encoding="utf-8")
            dwg_out = p / "out.dwg"
            fake_exe = p / "accoreconsole.exe"
            fake_exe.write_bytes(b"MZ")

            captured_scr = []

            def fake_run(cmd, **_kwargs):
                scr_path = Path(cmd[cmd.index("/s") + 1])
                captured_scr.append(scr_path.read_text(encoding="mbcs" if os.name == "nt" else "utf-8"))
                out_line = [ln for ln in captured_scr[-1].splitlines() if ln.startswith('"') and ln.endswith('"')][0]
                out_target = Path(out_line.strip('"'))
                out_target.write_bytes(b"AC1018\x00\x00test")
                return mock.Mock(returncode=0)

            with mock.patch.dict(os.environ, {"TEMP": str(non_ascii_tmp), "TMP": str(non_ascii_tmp)}):
                with mock.patch("subprocess.run", side_effect=fake_run):
                    ok, msg = simple_export.convert_dxf_to_dwg(dxf_in, dwg_out, accoreconsole=str(fake_exe))
            self.assertTrue(ok, msg)
            self.assertTrue(dwg_out.is_file())
            self.assertTrue(any('"' in s and "_SAVEAS" in s for s in captured_scr))
            self.assertEqual(simple_export._safe_parcel_name('A/B:C*D?"'), "A_B_C_D__")

    def test_p1_ui_delivery_failure_surfaced(self):
        import tkinter as tk
        from parcel_ui import ParcelApp, enable_hidpi
        from parcel_ui.state import RunStats
        enable_hidpi()
        root = tk.Tk()
        root.withdraw()
        try:
            app = ParcelApp(root)
            run_page = app.pages["run"]
            stats = RunStats()
            row = {"number": 1, "parcel_id": "P1", "status": "ok", "J_placed": 4, "J_expected": 4,
                   "owner_covered": 4, "owner_expected": 4, "scale": 500, "seconds": 1.0}
            stats.add({"done": 1, "total": 1, "seconds": 1.0, "result": row})
            summary = {
                "requested": 1, "generated": 1, "review": 0, "failed": 0, "cancelled": 0,
                "workers": 1, "seconds": 1.0,
                "delivery_audit": {
                    "passed": False,
                    "dwg_version": "AC1018 (AutoCAD 2004)",
                    "duplicate_conflicts": [{"parcel_id": "P1", "stems": ["001", "002"]}],
                    "dwg_failed": [], "missing_files": [], "remaining_dxf_count": 0,
                },
            }
            run_page.finish({"output": "D:/out", "results": [row], "summary": summary}, stats)
            self.assertEqual(run_page.hero_title.cget("text"), "交付校验未通过")
            self.assertIn("重复宗地号", run_page.banner.message.cget("text"))
        finally:
            root.destroy()

    def test_oda_batch_dwg_2004_and_zero_question_mark_fonts(self):
        oda = simple_export.find_oda_converter()
        self.assertIsNotNone(oda, "Bundled tools/oda/ODAFileConverter.exe must exist in V2")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            doc = shp_to_dxf.new_document(shp_to_dxf.load_profile())
            self.assertEqual(doc.header.get("$DWGCODEPAGE"), "ANSI_936")
            self.assertEqual(doc.styles.get("CJK").get_extended_font_data()[0], "宋体")
            self.assertEqual(doc.styles.get("LATIN").get_extended_font_data()[0], "等线")
            sample_texts = ["示例甲村一组农民集体", "示例乙村二组农民集体", "制图者：张三", "104563.92 平方米", "J12"]
            for idx, txt in enumerate(sample_texts):
                shp_to_dxf.add_text(doc.modelspace(), txt, (10, 10 + idx * 5), 2.5, "NOTE", "LATIN" if txt == "J12" else "CJK")
            dxf_in = p / "中文 宗地 测试.dxf"
            dwg_out = p / "中文 宗地 测试.dwg"
            doc.saveas(str(dxf_in))
            ok, msg = simple_export.convert_dxf_to_dwg(dxf_in, dwg_out)
            self.assertTrue(ok, msg)
            self.assertEqual(simple_export.read_dwg_magic(dwg_out), b"AC1018")

            # Round-trip R2004 DWG -> ACAD2010 DXF via ODA without AutoCAD recomputing inserts
            import subprocess
            rt_in = p / "rt_in"
            rt_out = p / "rt_out"
            rt_in.mkdir()
            rt_out.mkdir()
            import shutil
            shutil.copy2(dwg_out, rt_in / "rt.dwg")
            subprocess.run(
                [str(oda), str(rt_in), str(rt_out), "ACAD2010", "DXF", "0", "1", "*.dwg"],
                cwd=str(Path(oda).parent),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            rt_doc = ezdxf.readfile(str(rt_out / "rt.dxf"))
            rt_texts = list(rt_doc.modelspace().query("TEXT"))
            self.assertGreaterEqual(len(rt_texts), len(sample_texts))
            for idx, txt in enumerate(sample_texts):
                cy = 10.0 + idx * 5.0
                ent = next(e for e in rt_texts if e.dxf.text == txt)
                self.assertEqual(ent.dxf.halign, 1)
                self.assertEqual(ent.dxf.valign, 2)
                ap = ent.dxf.align_point
                ins = ent.dxf.insert
                self.assertAlmostEqual(ap.x, 10.0, places=4)
                self.assertAlmostEqual(ap.y, cy, places=4)
                self.assertLess(ins.x, ap.x - 0.5)
                self.assertAlmostEqual(ap.y - ins.y, 2.5 * 0.5, places=3)
                self.assertNotIn("?", ent.dxf.text)
                self.assertNotIn("？", ent.dxf.text)


if __name__ == "__main__":
    unittest.main()
