"""内置国标纯代码排版《不动产权籍调查表》(.docx) 引擎。

特点：
- 零外部 Word 模板依赖，严格固定列宽、纯宋体排版；
- 使用 O(1) OOXML 单元格网格 (_FastTableGrid) 与严格 ECMA-376 <w:tcPr> 元素顺序，防止 Word/WPS/LibreOffice 兼容性警告；
- 界址点成果表附页采用 15.6pt 首末行 + 7.65pt 中间半行，彻底杜绝首行 J1 与末行裁剪压字；
- 板块可自由开关：宗地草图页（自动按真实宽高比适配，支持内图廓裁剪高清图）、末尾附界址点成果表、缺项显示模式（红色【待补】或留空）。
"""
from __future__ import annotations

from pathlib import Path

import docx
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image

from djdcb_docx import compute_grid_tfh, jzbs_pages_for_points
from jzd_xlsx import table_pages_for_points

COLOR_BLACK = RGBColor(0, 0, 0)
COLOR_TODO = RGBColor(192, 0, 0)
FONT_SONG = "宋体"

MARKER_COL_MAP = {
    "钢钉": 1,
    "水泥桩": 2,
    "喷涂": 3,
    "石灰桩": 4,
    "瓷标志": 5,
    "无标志": 6,
    "其他": 7,
}
LINE_COL_MAP = {
    "墙壁": 9,
    "铁丝网": 10,
    "围墙": 11,
    "栅栏": 12,
    "滴水线": 13,
    "其他": 14,
    "路涯线": 15,
    "两点连线": 16,
}
LINE_POS_COL_MAP = {
    "内": 17,
    "中": 18,
    "外": 19,
}

# ECMA-376 <w:tcPr> child element order
_TCPR_ORDER = (
    "w:cnfStyle", "w:tcW", "w:gridSpan", "w:hMerge", "w:vMerge",
    "w:tcBorders", "w:shd", "w:noWrap", "w:tcMar", "w:textDirection",
    "w:tcFitText", "w:vAlign", "w:hideMark",
)
_TCPR_RANK = {qn(tag): idx for idx, tag in enumerate(_TCPR_ORDER)}


def _todo(val: str, placeholder: str, todo_mode: str = "mark") -> tuple[str, bool]:
    text = str(val or "").strip()
    if text:
        return text, False
    if todo_mode == "blank":
        return "", False
    return f"【待补：{placeholder}】", True


def _set_run_font(run, font_name=FONT_SONG, size_pt=10.5, bold=False, is_todo=False, ascii_font=FONT_SONG):
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.font.color.rgb = COLOR_TODO if is_todo else COLOR_BLACK
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), ascii_font)
    rFonts.set(qn("w:hAnsi"), ascii_font)
    rFonts.set(qn("w:eastAsia"), font_name)
    rFonts.set(qn("w:cs"), ascii_font)


def _cm_to_dxa(cm_val: float) -> int:
    return int(round(cm_val * 1440.0 / 2.54))


def _set_tcpr_child(tcPr, new_el):
    """按 ECMA-376 <w:tcPr> 标准顺序替换或插入子元素，确保 Word/LibreOffice 零 schema 违规。"""
    tag = new_el.tag
    old = tcPr.find(tag)
    if old is not None:
        tcPr.remove(old)
    rank = _TCPR_RANK.get(tag, 999)
    for idx, child in enumerate(list(tcPr)):
        if _TCPR_RANK.get(child.tag, 999) > rank:
            tcPr.insert(idx, new_el)
            return
    tcPr.append(new_el)


def _apply_fixed_table_widths(table, widths_cm: list[float]):
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    dxa_list = [_cm_to_dxa(w) for w in widths_cm]
    total_dxa = sum(dxa_list)

    tblPr = table._tbl.tblPr
    for tag in ("w:tblW", "w:tblLayout"):
        el = tblPr.find(qn(tag))
        if el is not None:
            tblPr.remove(el)
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"), str(total_dxa))
    tblW.set(qn("w:type"), "dxa")
    tblPr.append(tblW)

    tblLayout = OxmlElement("w:tblLayout")
    tblLayout.set(qn("w:type"), "fixed")
    tblPr.append(tblLayout)

    tblGrid = table._tbl.tblGrid
    for gc in list(tblGrid):
        tblGrid.remove(gc)
    for dxa in dxa_list:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(dxa))
        tblGrid.append(gc)

    for tr in table._tbl.tr_lst:
        for ci, tc in enumerate(tr.tc_lst):
            tcPr = tc.get_or_add_tcPr()
            tcW = OxmlElement("w:tcW")
            tcW.set(qn("w:w"), str(dxa_list[ci]))
            tcW.set(qn("w:type"), "dxa")
            _set_tcpr_child(tcPr, tcW)


class _FastTableGrid:
    """对新建未合并表格做 O(1) 单元格索引与标准 OOXML 合并，避免 python-docx table.cell() O(R^2*C^2) 开销。"""

    def __init__(self, table, widths_cm: list[float]):
        self.table = table
        self.dxa = [_cm_to_dxa(w) for w in widths_cm]
        self._tcs = [list(tr.tc_lst) for tr in table._tbl.tr_lst]
        self._cells = [[docx.table._Cell(tc, table) for tc in row_tcs] for row_tcs in self._tcs]

    def cell(self, r: int, c: int):
        return self._cells[r][c]

    def merge(self, r0: int, c0: int, r1: int, c1: int):
        if r0 == r1 and c0 == c1:
            return self._cells[r0][c0]
        span_c = c1 - c0 + 1
        span_w = sum(self.dxa[c0:c1 + 1])
        for r in range(r0, r1 + 1):
            tc_left = self._tcs[r][c0]
            tcPr = tc_left.get_or_add_tcPr()
            if span_c > 1:
                gs = OxmlElement("w:gridSpan")
                gs.set(qn("w:val"), str(span_c))
                _set_tcpr_child(tcPr, gs)
                tcW = OxmlElement("w:tcW")
                tcW.set(qn("w:w"), str(span_w))
                tcW.set(qn("w:type"), "dxa")
                _set_tcpr_child(tcPr, tcW)
                for c in range(c0 + 1, c1 + 1):
                    tc_rem = self._tcs[r][c]
                    parent = tc_rem.getparent()
                    if parent is not None:
                        parent.remove(tc_rem)
            if r1 > r0:
                vm = OxmlElement("w:vMerge")
                if r == r0:
                    vm.set(qn("w:val"), "restart")
                _set_tcpr_child(tcPr, vm)
        return self._cells[r0][c0]


def _set_table_borders(table, outer_sz="8", inner_sz="4", border_val="single"):
    tblPr = table._tbl.tblPr
    old = tblPr.find(qn("w:tblBorders"))
    if old is not None:
        tblPr.remove(old)
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="{border_val}" w:sz="{outer_sz}" w:space="0" w:color="000000"/>'
        f'<w:bottom w:val="{border_val}" w:sz="{outer_sz}" w:space="0" w:color="000000"/>'
        f'<w:left w:val="{border_val}" w:sz="{outer_sz}" w:space="0" w:color="000000"/>'
        f'<w:right w:val="{border_val}" w:sz="{outer_sz}" w:space="0" w:color="000000"/>'
        f'<w:insideH w:val="{border_val}" w:sz="{inner_sz}" w:space="0" w:color="000000"/>'
        f'<w:insideV w:val="{border_val}" w:sz="{inner_sz}" w:space="0" w:color="000000"/>'
        "</w:tblBorders>"
    )
    tblPr.append(borders)


def _set_cell_margins(cell, top=30, bottom=30, left=60, right=60):
    tcPr = cell._tc.get_or_add_tcPr()
    mar = parse_xml(
        f'<w:tcMar {nsdecls("w")}>'
        f'<w:top w:w="{top}" w:type="dxa"/>'
        f'<w:bottom w:w="{bottom}" w:type="dxa"/>'
        f'<w:left w:w="{left}" w:type="dxa"/>'
        f'<w:right w:w="{right}" w:type="dxa"/>'
        "</w:tcMar>"
    )
    _set_tcpr_child(tcPr, mar)


def _set_row_height(row, height_pt, exact=False):
    trPr = row._tr.get_or_add_trPr()
    old = trPr.find(qn("w:trHeight"))
    if old is not None:
        trPr.remove(old)
    trHeight = OxmlElement("w:trHeight")
    trHeight.set(qn("w:val"), str(int(round(height_pt * 20))))
    trHeight.set(qn("w:hRule"), "exact" if exact else "atLeast")
    trPr.append(trHeight)
    if trPr.find(qn("w:cantSplit")) is None:
        trPr.append(OxmlElement("w:cantSplit"))


def _write_cell(
    cell,
    text,
    size_pt=9.5,
    bold=False,
    align=WD_ALIGN_PARAGRAPH.CENTER,
    font_name=FONT_SONG,
    is_todo=False,
    margins=(25, 25, 60, 60),
    line_spacing=1.12,
):
    tcPr = cell._tc.get_or_add_tcPr()
    va = OxmlElement("w:vAlign")
    va.set(qn("w:val"), "center")
    _set_tcpr_child(tcPr, va)
    _set_cell_margins(cell, *margins)
    p = cell.paragraphs[0]
    for extra in list(cell.paragraphs)[1:]:
        extra._p.getparent().remove(extra._p)
    p.alignment = align
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = line_spacing
    for r in list(p.runs):
        r._r.getparent().remove(r._r)
    lines = str(text or "").split("\n")
    for idx, line in enumerate(lines):
        if idx > 0:
            p = cell.add_paragraph()
            p.alignment = align
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = line_spacing
        run = p.add_run(line)
        _set_run_font(run, font_name=font_name, size_pt=size_pt, bold=bold, is_todo=is_todo)


def _write_cell_segments(cell, segments, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.LEFT, font_name=FONT_SONG):
    tcPr = cell._tc.get_or_add_tcPr()
    va = OxmlElement("w:vAlign")
    va.set(qn("w:val"), "center")
    _set_tcpr_child(tcPr, va)
    _set_cell_margins(cell, 45, 45, 80, 80)
    p = cell.paragraphs[0]
    for extra in list(cell.paragraphs)[1:]:
        extra._p.getparent().remove(extra._p)
    p.alignment = align
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.25
    for r in list(p.runs):
        r._r.getparent().remove(r._r)
    for text, bold, is_todo in segments:
        run = p.add_run(text)
        _set_run_font(run, font_name=font_name, size_pt=size_pt, bold=bold, is_todo=is_todo)


def _add_footer_page_number(section):
    footer = section.footer
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r1 = p.add_run("- ")
    _set_run_font(r1, FONT_SONG, 9.5)
    fld1 = parse_xml(r'<w:fldChar %s w:fldCharType="begin"/>' % nsdecls("w"))
    instr = parse_xml(r'<w:instrText %s xml:space="preserve"> PAGE </w:instrText>' % nsdecls("w"))
    fld2 = parse_xml(r'<w:fldChar %s w:fldCharType="separate"/>' % nsdecls("w"))
    fld3 = parse_xml(r'<w:fldChar %s w:fldCharType="end"/>' % nsdecls("w"))
    r_pg = p.add_run()
    _set_run_font(r_pg, FONT_SONG, 9.5)
    r_pg._r.append(fld1)
    r_pg._r.append(instr)
    r_pg._r.append(fld2)
    r_pg._r.append(fld3)
    r2 = p.add_run(" -")
    _set_run_font(r2, FONT_SONG, 9.5)


def _append_jzdcgb_pages(
    doc: docx.Document,
    parcel_id: str,
    owner: str,
    area_m2: float,
    points: list[dict],
    meta: dict,
    coord_decimals: int = 2,
    edge_decimals: int = 2,
):
    """末尾附出全部界址点成果表（35点/页，首末行 15.6pt + 中间半行 7.65pt，绝不裁切 J1 文字）。"""
    page_rows = 35
    pages = table_pages_for_points(points, page_rows=page_rows, coord_decimals=coord_decimals, edge_decimals=edge_decimals)
    total_pages = len(pages)
    widths = [1.8, 2.4, 4.6, 4.6, 4.0]
    c_fmt = f"{{:.{coord_decimals}f}}"
    e_fmt = f"{{:.{edge_decimals}f}}"
    bf_raw = str(meta.get("building_footprint_m2") or "").strip()

    for pi, chunk in enumerate(pages):
        doc.add_page_break()
        subrows_count = 2 * page_rows - 2
        total_rows = 8 + subrows_count
        tb = doc.add_table(rows=total_rows, cols=5)
        _apply_fixed_table_widths(tb, widths)
        _set_table_borders(tb, outer_sz="8", inner_sz="4")
        grid = _FastTableGrid(tb, widths)

        hdr_heights = [15, 15, 16, 16, 16, 16, 14, 14]
        for r_idx, h in enumerate(hdr_heights):
            _set_row_height(tb.rows[r_idx], h, exact=True)
        # 首行(R08)与末行(Rlast)设为 15.6pt，中间半行设为 7.65pt（合并双行 15.3pt），防止 J1 压字且不串页
        _set_row_height(tb.rows[8], 15.6, exact=True)
        for s_idx in range(1, subrows_count - 1):
            _set_row_height(tb.rows[8 + s_idx], 7.65, exact=True)
        _set_row_height(tb.rows[8 + subrows_count - 1], 15.6, exact=True)

        def m_w(r0, c0, r1, c1, txt, sz=9.0, bold=False, align=WD_ALIGN_PARAGRAPH.CENTER, margins=(0, 0, 40, 40)):
            cell = grid.merge(r0, c0, r1, c1)
            _write_cell(cell, txt, size_pt=sz, bold=bold, align=align, margins=margins, line_spacing=1.0)

        m_w(0, 0, 1, 3, "界  址  点  成  果  表", sz=14, bold=True, margins=(10, 10, 40, 40))
        m_w(0, 4, 0, 4, f"第 {pi + 1} 页", sz=9.5, margins=(10, 10, 40, 40))
        m_w(1, 4, 1, 4, f"共 {total_pages} 页", sz=9.5, margins=(10, 10, 40, 40))
        m_w(2, 0, 2, 4, f"  宗地号：{parcel_id}", sz=9.5, align=WD_ALIGN_PARAGRAPH.LEFT, margins=(10, 10, 40, 40))
        m_w(3, 0, 3, 4, f"  权利人：{owner}", sz=9.5, align=WD_ALIGN_PARAGRAPH.LEFT, margins=(10, 10, 40, 40))
        m_w(4, 0, 4, 4, f"  宗地面积(平方米)：{area_m2:.2f}", sz=9.5, align=WD_ALIGN_PARAGRAPH.LEFT, margins=(10, 10, 40, 40))
        m_w(5, 0, 5, 4, f"  建筑占地(平方米)：{bf_raw}", sz=9.5, align=WD_ALIGN_PARAGRAPH.LEFT, margins=(10, 10, 40, 40))
        m_w(6, 0, 7, 0, "序 号", sz=9.5, bold=True, margins=(10, 10, 40, 40))
        m_w(6, 1, 7, 1, "点 号", sz=9.5, bold=True, margins=(10, 10, 40, 40))
        m_w(6, 2, 6, 3, "坐  标", sz=9.5, bold=True, margins=(10, 10, 40, 40))
        m_w(7, 2, 7, 2, "x(m)", sz=9.0, bold=True, margins=(10, 10, 40, 40))
        m_w(7, 3, 7, 3, "y(m)", sz=9.0, bold=True, margins=(10, 10, 40, 40))
        m_w(6, 4, 7, 4, "边  长", sz=9.5, bold=True, margins=(10, 10, 40, 40))

        base = 8
        for k in range(page_rows):
            if k == 0:
                r0, r1 = base, base
            elif k == page_rows - 1:
                r0, r1 = base + subrows_count - 1, base + subrows_count - 1
            else:
                r0 = base + 2 * k - 1
                r1 = r0 + 1
            if k < len(chunk):
                pt = chunk[k]
                vals = (str(pt["序号"]), str(pt["点号"]), c_fmt.format(pt["x"]), c_fmt.format(pt["y"]))
            else:
                vals = ("", "", "", "")
            for ci, val in enumerate(vals):
                m_w(r0, ci, r1, ci, val, sz=8.5, margins=(0, 0, 40, 40))

        for j in range(page_rows - 1):
            er0 = base + 2 * j
            er1 = er0 + 1
            edge_val = ""
            if j < len(chunk) and chunk[j]["edge_after"] is not None:
                edge_val = e_fmt.format(chunk[j]["edge_after"])
            m_w(er0, 4, er1, 4, edge_val, sz=8.5, margins=(0, 0, 40, 40))

        tf = doc.add_table(rows=1, cols=3)
        _apply_fixed_table_widths(tf, [5.8, 5.8, 5.8])
        _set_table_borders(tf, outer_sz="0", inner_sz="0", border_val="none")
        _set_row_height(tf.rows[0], 18, exact=True)
        _write_cell(tf.rows[0].cells[0], f"制表：{meta.get('preparer', '')}", size_pt=9.5, align=WD_ALIGN_PARAGRAPH.LEFT, margins=(15, 0, 20, 20))
        _write_cell(tf.rows[0].cells[1], f"校审：{meta.get('reviewer', '')}", size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, margins=(15, 0, 20, 20))
        _write_cell(tf.rows[0].cells[2], str(meta.get("table_date") or ""), size_pt=9.5, align=WD_ALIGN_PARAGRAPH.RIGHT, margins=(15, 0, 20, 20))


def write_standard_qjdcb_docx(
    output_path,
    points,
    parcel_id="",
    owner="",
    area=0.0,
    scale=1000,
    zl="",
    tfh="",
    four_sides=None,
    sign_rows=None,
    main_geom=None,
    marker_type="无标志",
    line_type="两点连线",
    line_pos="中",
    survey_unit="",
    survey_date="",
    coord_decimals=2,
    edge_decimals=2,
    png_path=None,
    meta=None,
    todo_mode="blank",
    include_sketch_map=False,
    include_jzd_appendix=False,
):
    """生成内置国标纯代码排版《不动产权籍调查表》.docx（默认 6 板块；草图与界址点附表可选）。"""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    meta = dict(meta or {})
    area_m2 = float(area or 0.0)
    tfh_val = str(tfh or "").strip() or compute_grid_tfh(main_geom)
    fs = four_sides or {}
    marker_col = MARKER_COL_MAP.get(marker_type, 6)
    line_col = LINE_COL_MAP.get(line_type, 16)
    line_pos_col = LINE_POS_COL_MAP.get(str(line_pos or "中").strip(), 18)

    doc = docx.Document()
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(1.6)
    sec.bottom_margin = Cm(1.6)
    sec.left_margin = Cm(1.8)
    sec.right_margin = Cm(1.8)
    _add_footer_page_number(sec)

    # 1. 封面
    p_cov = doc.add_paragraph()
    p_cov.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_cov.paragraph_format.space_before = Pt(72)
    p_cov.paragraph_format.space_after = Pt(165)
    r_cov = p_cov.add_run("不动产权籍调查表")
    _set_run_font(r_cov, FONT_SONG, 28, bold=False, ascii_font=FONT_SONG)

    for idx, line in enumerate([
        f"宗地/宗海代码：{parcel_id}",
        f"调查单位（机构）：{survey_unit}",
        f"调查时间：{survey_date}",
    ]):
        pc = doc.add_paragraph()
        pc.paragraph_format.left_indent = Cm(2.4)
        pc.paragraph_format.space_before = Pt(18 if idx > 0 else 0)
        pc.paragraph_format.space_after = Pt(22)
        rc = pc.add_run(line)
        _set_run_font(rc, FONT_SONG, 15, bold=False, ascii_font=FONT_SONG)

    doc.add_page_break()

    # 2. 宗地基本信息表（严格单页，总宽 17.4 cm，经实战定稿列宽）
    col_w = [2.10, 1.55, 1.70, 1.55, 1.20, 1.70, 2.00, 1.60, 1.60, 2.40]
    t1 = doc.add_table(rows=29, cols=10)
    _apply_fixed_table_widths(t1, col_w)
    _set_table_borders(t1, outer_sz="8", inner_sz="4")
    g1 = _FastTableGrid(t1, col_w)
    for ri, h in enumerate([23] + [18.5] * 27 + [48]):
        _set_row_height(t1.rows[ri], h, exact=False)

    def m_write(r0, c0, r1, c1, text, size_pt=9.0, bold=False, align=WD_ALIGN_PARAGRAPH.CENTER, is_todo=False):
        cell = g1.merge(r0, c0, r1, c1)
        _write_cell(cell, text, size_pt=size_pt, bold=bold, align=align, is_todo=is_todo, margins=(18, 18, 50, 50), line_spacing=1.08)

    ownership = str(meta.get("ownership") or "").strip()
    owner_str = str(owner or meta.get("owner_name") or "").strip()
    owner_type = str(meta.get("owner_type") or "").strip()
    owner_id_no = str(meta.get("owner_id_no") or "").strip()
    owner_addr = str(meta.get("owner_address") or zl or "").strip()
    legal_rep = str(meta.get("legal_rep") or "").strip()
    legal_id_type = str(meta.get("legal_rep_id_type") or "").strip()
    # P0-4：法人证件号严格独立，不回退为单位信用代码
    legal_id_no = str(meta.get("legal_rep_id_no") or "").strip()
    legal_phone = str(meta.get("legal_rep_phone") or "").strip()
    has_building = bool(str(meta.get("building_footprint_m2") or "").strip())
    bdcdyh_suffix = "F00010001" if has_building else "W00000000"

    m_write(0, 0, 0, 9, "宗地基本信息", size_pt=11.5, bold=True)
    m_write(1, 0, 4, 0, "权\n利\n人", size_pt=9.5)
    m_write(1, 1, 1, 1, "所有权")
    m_write(1, 2, 1, 9, ownership)
    m_write(2, 1, 4, 1, "使用权")
    m_write(2, 2, 4, 4, owner_str)
    m_write(2, 5, 2, 6, "权利人类型")
    m_write(2, 7, 2, 9, owner_type)
    m_write(3, 5, 3, 6, "证件号")
    id_txt, id_todo = _todo(owner_id_no, "证件号", todo_mode)
    m_write(3, 7, 3, 9, id_txt, is_todo=id_todo)
    m_write(4, 5, 4, 6, "通讯地址")
    m_write(4, 7, 4, 9, owner_addr)

    m_write(5, 0, 5, 0, "权利类型")
    m_write(5, 1, 5, 2, str(meta.get("right_type") or ""))
    m_write(5, 3, 5, 3, "权利性质")
    m_write(5, 4, 5, 5, str(meta.get("right_nature") or ""))
    m_write(5, 6, 5, 7, "土地权属来源证明材料", size_pt=8.5)
    src_txt, src_todo = _todo(meta.get("land_source_cert", ""), "权属来源证明", todo_mode)
    m_write(5, 8, 5, 9, src_txt, size_pt=8.5, is_todo=src_todo)

    m_write(6, 0, 6, 0, "坐落")
    m_write(6, 1, 6, 9, str(zl or meta.get("location") or ""))

    m_write(7, 0, 8, 0, "法定代表人或负责人姓名", size_pt=8.5)
    m_write(7, 1, 8, 2, legal_rep)
    m_write(7, 3, 7, 4, "证件类型")
    m_write(7, 5, 7, 6, legal_id_type)
    m_write(7, 7, 8, 7, "电话")
    m_write(7, 8, 8, 9, legal_phone)
    m_write(8, 3, 8, 4, "证件编号")
    l_id_txt, l_id_todo = _todo(legal_id_no, "法人证件号", todo_mode) if legal_rep else ("", False)
    m_write(8, 5, 8, 6, l_id_txt, is_todo=l_id_todo)

    m_write(9, 0, 10, 0, "代理人姓名")
    m_write(9, 1, 10, 2, str(meta.get("agent_name") or ""))
    m_write(9, 3, 9, 4, "证件类型")
    m_write(9, 5, 9, 6, str(meta.get("agent_id_type") or ""))
    m_write(9, 7, 10, 7, "电话")
    m_write(9, 8, 10, 9, str(meta.get("agent_phone") or ""))
    m_write(10, 3, 10, 4, "证件编号")
    m_write(10, 5, 10, 6, str(meta.get("agent_id_no") or ""))

    m_write(11, 0, 11, 0, "权利设定方式")
    m_write(11, 1, 11, 9, str(meta.get("right_setting") or ""))
    m_write(12, 0, 12, 0, "国民经济行业分类代码", size_pt=8.5)
    m_write(12, 1, 12, 9, "")

    m_write(13, 0, 13, 0, "预编宗地代码")
    m_write(13, 1, 13, 3, "")
    m_write(13, 4, 13, 5, "宗地代码")
    m_write(13, 6, 13, 9, str(parcel_id))

    m_write(14, 0, 14, 0, "不动产单元号")
    m_write(14, 1, 14, 9, f"{parcel_id}{bdcdyh_suffix}" if parcel_id else "")

    m_write(15, 0, 16, 0, "所在图幅号")
    m_write(15, 1, 15, 2, "比例尺")
    m_write(15, 3, 15, 9, f"1:{int(round(scale))}" if scale else "")
    m_write(16, 1, 16, 2, "图幅号")
    m_write(16, 3, 16, 9, tfh_val)

    m_write(17, 0, 20, 0, "宗地四至")
    m_write(17, 1, 17, 9, f"北：{fs.get('north', '')}", align=WD_ALIGN_PARAGRAPH.LEFT)
    m_write(18, 1, 18, 9, f"东：{fs.get('east', '')}", align=WD_ALIGN_PARAGRAPH.LEFT)
    m_write(19, 1, 19, 9, f"南：{fs.get('south', '')}", align=WD_ALIGN_PARAGRAPH.LEFT)
    m_write(20, 1, 20, 9, f"西：{fs.get('west', '')}", align=WD_ALIGN_PARAGRAPH.LEFT)

    m_write(21, 0, 21, 0, "等级")
    m_write(21, 1, 21, 3, "")
    m_write(21, 4, 21, 5, "价格（元）")
    m_write(21, 6, 21, 9, "")

    use_code = str(meta.get("land_use_code") or "").strip()
    m_write(22, 0, 23, 0, "批准用途")
    m_write(22, 1, 22, 3, str(meta.get("land_use") or ""))
    m_write(22, 4, 23, 5, "实际用途")
    m_write(22, 6, 22, 9, str(meta.get("actual_use") or meta.get("land_use") or ""))
    m_write(23, 1, 23, 1, "地类编码")
    m_write(23, 2, 23, 3, use_code)
    m_write(23, 6, 23, 7, "地类编码")
    m_write(23, 8, 23, 9, use_code)

    m_write(24, 0, 25, 0, "批准面积(m²)")
    m_write(24, 1, 25, 2, "")
    m_write(24, 3, 25, 4, "宗地面积(m²)")
    m_write(24, 5, 25, 5, f"{area_m2:.2f}")
    m_write(24, 6, 24, 7, "建筑占地面积(m²)", size_pt=8.5)
    bf_txt, bf_todo = _todo(meta.get("building_footprint_m2", ""), "建筑占地", todo_mode)
    m_write(24, 8, 24, 9, bf_txt, size_pt=8.5, is_todo=bf_todo)
    m_write(25, 6, 25, 7, "建筑面积(m²)", size_pt=8.5)
    ba_txt, ba_todo = _todo(meta.get("building_area_m2", ""), "建筑面积", todo_mode)
    m_write(25, 8, 25, 9, ba_txt, size_pt=8.5, is_todo=ba_todo)

    m_write(26, 0, 26, 0, "使用期限")
    m_write(26, 1, 26, 9, "")
    m_write(27, 0, 27, 0, "共有/共用权利人情况", size_pt=8.5)
    m_write(27, 1, 27, 9, "")
    m_write(28, 0, 28, 0, "说明")
    m_write(28, 1, 28, 9, "")

    # 3. 界址标示表（22点位/页，2N-2 首尾齐平，O(1) 网格合并）
    n_pts = 22
    jzbs_pages = jzbs_pages_for_points(points, page_points=n_pts, edge_decimals=edge_decimals)
    jz_widths = [1.45, 0.70, 0.70, 0.70, 0.70, 0.70, 0.70, 0.70, 1.50, 0.66, 0.66, 0.66, 0.66, 0.66, 0.66, 0.66, 0.66, 0.66, 0.66, 0.66, 2.29]

    for chunk in jzbs_pages:
        doc.add_page_break()
        subrows_count = 2 * n_pts - 2
        total_rows = 3 + subrows_count
        tb = doc.add_table(rows=total_rows, cols=21)
        _apply_fixed_table_widths(tb, jz_widths)
        _set_table_borders(tb, outer_sz="8", inner_sz="4")
        gb = _FastTableGrid(tb, jz_widths)
        _set_row_height(tb.rows[0], 22, exact=True)
        _set_row_height(tb.rows[1], 18, exact=True)
        _set_row_height(tb.rows[2], 40, exact=True)
        for r_idx in range(3, total_rows):
            _set_row_height(tb.rows[r_idx], 14.8, exact=True)

        def jb_m(r0, c0, r1, c1, txt, sz=8.0, bold=False):
            cell = gb.merge(r0, c0, r1, c1)
            _write_cell(cell, txt, size_pt=sz, bold=bold, margins=(8, 8, 12, 12), line_spacing=1.0)

        jb_m(0, 0, 0, 20, "界址标示表", sz=11, bold=True)
        jb_m(1, 0, 2, 0, "界址\n点号", sz=8.5)
        jb_m(1, 1, 1, 7, "界标种类", sz=8.5)
        for ci, lbl in enumerate(["钢\n钉", "水\n泥\n柱", "喷\n涂", "石\n灰\n桩", "瓷\n标\n志", "无\n标\n志", "其\n他"], start=1):
            jb_m(2, ci, 2, ci, lbl, sz=7.5)
        jb_m(1, 8, 2, 8, "界址\n间距\n(m)", sz=8.0)
        jb_m(1, 9, 1, 16, "界址线类别", sz=8.5)
        for ci, lbl in enumerate(["墙\n壁", "铁\n丝\n网", "围\n墙", "栅\n栏", "滴\n水\n线", "其\n他", "路\n涯\n线", "两\n点\n连\n线"], start=9):
            jb_m(2, ci, 2, ci, lbl, sz=7.5)
        jb_m(1, 17, 1, 19, "界址线位置", sz=8.0)
        for ci, lbl in enumerate(["内", "中", "外"], start=17):
            jb_m(2, ci, 2, ci, lbl, sz=7.5)
        jb_m(1, 20, 2, 20, "说明", sz=8.0)

        base = 3
        for k in range(n_pts):
            if k == 0:
                r0, r1 = base, base
            elif k == n_pts - 1:
                r0, r1 = base + subrows_count - 1, base + subrows_count - 1
            else:
                r0 = base + 2 * k - 1
                r1 = r0 + 1
            pt_name = chunk[k]["name"] if k < len(chunk) else ""
            jb_m(r0, 0, r1, 0, pt_name, sz=8.0)
            for ci in range(1, 8):
                jb_m(r0, ci, r1, ci, "√" if (pt_name and ci == marker_col) else "", sz=8.0)

        for j in range(n_pts - 1):
            er0 = base + 2 * j
            er1 = er0 + 1
            edge_val = chunk[j]["edge_after"] if (j < len(chunk) and chunk[j]["edge_after"]) else ""
            jb_m(er0, 8, er1, 8, edge_val, sz=8.0)
            for ci in range(9, 21):
                mark = "√" if (edge_val and ci in (line_col, line_pos_col)) else ""
                jb_m(er0, ci, er1, ci, mark, sz=8.0)

    # 4. 界址签章表（8行/页）
    qz_rows = list(sign_rows or [])
    qz_pages = [qz_rows[i:i + 8] for i in range(0, max(1, len(qz_rows)), 8)]
    qz_widths = [1.4, 2.2, 1.4, 3.4, 3.0, 3.0, 3.0]
    for qchunk in qz_pages:
        doc.add_page_break()
        tq = doc.add_table(rows=11, cols=7)
        _apply_fixed_table_widths(tq, qz_widths)
        _set_table_borders(tq, outer_sz="8", inner_sz="4")
        gq = _FastTableGrid(tq, qz_widths)
        _set_row_height(tq.rows[0], 26, exact=True)
        _set_row_height(tq.rows[1], 22, exact=True)
        _set_row_height(tq.rows[2], 34, exact=True)
        for r_idx in range(3, 11):
            _set_row_height(tq.rows[r_idx], 77, exact=True)

        def qz_m(r0, c0, r1, c1, txt, sz=9.5, bold=False):
            cell = gq.merge(r0, c0, r1, c1)
            _write_cell(cell, txt, size_pt=sz, bold=bold)

        qz_m(0, 0, 0, 6, "界址签章表", sz=11.5, bold=True)
        qz_m(1, 0, 1, 2, "界址线")
        qz_m(1, 3, 1, 4, "邻宗地")
        qz_m(1, 5, 1, 5, "本宗地")
        qz_m(1, 6, 2, 6, "日期")
        qz_m(2, 0, 2, 0, "起点号")
        qz_m(2, 1, 2, 1, "中间点号")
        qz_m(2, 2, 2, 2, "终点号")
        qz_m(2, 3, 2, 3, "相邻宗地权利人\n（宗地代码）", sz=9.0)
        qz_m(2, 4, 2, 4, "指界人姓名\n（签章）", sz=9.0)
        qz_m(2, 5, 2, 5, "指界人姓名\n（签章）", sz=9.0)

        for idx in range(8):
            r_idx = 3 + idx
            if idx < len(qchunk):
                item = qchunk[idx]
                vals = [item["start"], item["mid"], item["end"], item["neighbor"], "", "", ""]
            else:
                vals = ["", "", "", "", "", "", ""]
            for ci, v in enumerate(vals):
                _write_cell(gq.cell(r_idx, ci), v, size_pt=9.5)

    # 5. 可选：宗地草图（按真实宽高比等比缩放，防止拉伸或溢出）
    if include_sketch_map:
        doc.add_page_break()
        t_map = doc.add_table(rows=2, cols=1)
        _apply_fixed_table_widths(t_map, [17.4])
        _set_table_borders(t_map, outer_sz="8", inner_sz="4")
        _set_row_height(t_map.rows[0], 26, exact=True)
        _set_row_height(t_map.rows[1], 670, exact=True)
        _write_cell(t_map.rows[0].cells[0], "宗地草图", size_pt=11.5, bold=True)
        map_cell = t_map.rows[1].cells[0]
        map_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_margins(map_cell, 20, 20, 20, 20)
        pm = map_cell.paragraphs[0]
        pm.alignment = WD_ALIGN_PARAGRAPH.CENTER
        pm.paragraph_format.space_before = Pt(0)
        pm.paragraph_format.space_after = Pt(0)
        if png_path and Path(png_path).is_file():
            max_w_cm, max_h_cm = 16.6, 22.4
            try:
                with Image.open(png_path) as im:
                    iw, ih = max(im.size[0], 1), max(im.size[1], 1)
                ratio = ih / iw
                w_cm = max_w_cm
                h_cm = w_cm * ratio
                if h_cm > max_h_cm:
                    h_cm = max_h_cm
                    w_cm = h_cm / ratio
                pm.add_run().add_picture(str(png_path), width=Cm(w_cm))
            except Exception:
                pm.add_run().add_picture(str(png_path), width=Cm(max_w_cm))
        else:
            _write_cell(map_cell, "详见宗地图", size_pt=14.0)

    # 6. 界址说明表
    doc.add_page_break()
    t_desc = doc.add_table(rows=3, cols=2)
    _apply_fixed_table_widths(t_desc, [3.2, 14.2])
    _set_table_borders(t_desc, outer_sz="8", inner_sz="4")
    gd = _FastTableGrid(t_desc, [3.2, 14.2])
    _set_row_height(t_desc.rows[0], 28, exact=True)
    _set_row_height(t_desc.rows[1], 335, exact=True)
    _set_row_height(t_desc.rows[2], 335, exact=True)
    _write_cell(gd.merge(0, 0, 0, 1), "界址说明表", size_pt=11.5, bold=True)
    _write_cell(gd.cell(1, 0), "界址点位说明", size_pt=10.5)
    _write_cell(gd.cell(1, 1), "详见宗地图", size_pt=14.0)
    _write_cell(gd.cell(2, 0), "主要权属界线走向\n说明", size_pt=10.5)
    _write_cell(gd.cell(2, 1), "详见宗地图", size_pt=14.0)

    # 7. 调查审核表
    doc.add_page_break()
    t_aud = doc.add_table(rows=7, cols=3)
    _apply_fixed_table_widths(t_aud, [4.0, 7.4, 6.0])
    _set_table_borders(t_aud, outer_sz="8", inner_sz="4")
    ga = _FastTableGrid(t_aud, [4.0, 7.4, 6.0])
    for ri, h in enumerate([28, 195, 28, 195, 28, 195, 28]):
        _set_row_height(t_aud.rows[ri], h, exact=True)
    _write_cell(ga.merge(0, 0, 0, 2), "调查审核表", size_pt=11.5, bold=True)

    _write_cell(ga.merge(1, 0, 2, 0), "权属调查记事", size_pt=10.5)
    note_extra = str(meta.get("dam_spillway_note") or "").strip()
    segs = [("    1、经现场调查，本宗地权属界限清楚，来源合法，权属无争议。", False, False)]
    if note_extra:
        segs.append((f"\n    2、{note_extra}", False, False))
    _write_cell_segments(ga.merge(1, 1, 1, 2), segs, size_pt=10.5)
    _write_cell(ga.cell(2, 1), "调查员签名：", size_pt=10.0, align=WD_ALIGN_PARAGRAPH.LEFT)
    _write_cell(ga.cell(2, 2), "日期：      年    月    日", size_pt=10.0, align=WD_ALIGN_PARAGRAPH.LEFT)

    _write_cell(ga.merge(3, 0, 4, 0), "地籍调查记事", size_pt=10.5)
    _write_cell(
        ga.merge(3, 1, 3, 2),
        f"    1、界址点检查：本宗地界址点共 {len(points)} 个。\n"
        "    2、采用解析法进行现场实测，采集界址点坐标，界址位置准确无误。\n"
        "    3、内业按规范整理宗地图、界址点成果表及权籍调查表。",
        size_pt=10.5,
        align=WD_ALIGN_PARAGRAPH.LEFT,
    )
    _write_cell(ga.cell(4, 1), "调查员签名：", size_pt=10.0, align=WD_ALIGN_PARAGRAPH.LEFT)
    _write_cell(ga.cell(4, 2), "日期：      年    月    日", size_pt=10.0, align=WD_ALIGN_PARAGRAPH.LEFT)

    _write_cell(ga.merge(5, 0, 6, 0), "权籍调查结果审核意见", size_pt=10.5)
    _write_cell(ga.merge(5, 1, 5, 2), "", size_pt=10.5)
    _write_cell(ga.cell(6, 1), "审核人签名：", size_pt=10.0, align=WD_ALIGN_PARAGRAPH.LEFT)
    _write_cell(ga.cell(6, 2), "日期：      年    月    日", size_pt=10.0, align=WD_ALIGN_PARAGRAPH.LEFT)

    # 8. 可选末尾附页：界址点成果表
    if include_jzd_appendix:
        _append_jzdcgb_pages(
            doc,
            parcel_id=parcel_id,
            owner=owner_str,
            area_m2=area_m2,
            points=points,
            meta=meta,
            coord_decimals=coord_decimals,
            edge_decimals=edge_decimals,
        )

    doc.save(str(output_path))
    return {
        "path": str(output_path),
        "template_mode": "standard",
        "jzbs_pages": len(jzbs_pages),
        "jzqz_pages": len(qz_pages),
        "sign_rows": len(qz_rows),
        "marker_type": marker_type,
        "line_type": line_type,
        "line_pos": str(line_pos or "中").strip() or "中",
        "include_sketch_map": bool(include_sketch_map),
        "include_jzd_appendix": bool(include_jzd_appendix),
    }
