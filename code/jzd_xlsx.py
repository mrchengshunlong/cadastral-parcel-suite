"""生成符合测绘规范、支持自动翻页与半行错开边长的界址点成果表 (.xlsx)。"""
import math
from pathlib import Path

import xlsxwriter

DEFAULT_PAGE_ROWS = 36
HEADER_SUBROWS = 8
FOOTER_SUBROWS = 1


def _ordered_rings(points):
    """按点列中首次出现的 (part, ring) 顺序分组，保留原始点顺序与 J 编号。"""
    rings = []
    buckets = {}
    for pt in points:
        key = (int(pt.get("part", 0)), int(pt.get("ring", 0)))
        if key not in buckets:
            buckets[key] = []
            rings.append((key, buckets[key]))
        buckets[key].append(pt)
    return rings


def _validate_decimals(value, name):
    try:
        dec = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须为整数") from exc
    if not 0 <= dec <= 6:
        raise ValueError(f"{name} 应在 0 至 6 之间")
    return dec


def _num_fmt(decimals):
    return "0" if decimals == 0 else "0." + ("0" * decimals)


def table_pages_for_points(points, page_rows=DEFAULT_PAGE_ROWS, coord_decimals=2, edge_decimals=2):
    """按测绘规范构造分页行序列。

    规则：
    1. 坐标映射：x(m) = 北坐标 (xy[1])，y(m) = 东坐标 (xy[0])，按 coord_decimals 舍入。
    2. 边长按源坐标计算后按 edge_decimals 舍入。
    3. 每环末尾追加闭合首点（边长为空），形成完整闭环。
    4. 跨页衔接：环内跨越页尾时，本页最后一行输出该点（边长为空），下一页第 1 行重复该点并携带到下一点的边长。
    5. 若当前页仅剩 1 行且即将开始新环，先翻页再输出新环。
    """
    if page_rows < 2:
        raise ValueError("page_rows must be >= 2")
    c_dec = _validate_decimals(coord_decimals, "coord_decimals")
    e_dec = _validate_decimals(edge_decimals, "edge_decimals")
    pages, cur = [], []
    seq_no = 0
    for _key, ring_pts in _ordered_rings(points):
        m = len(ring_pts)
        if m == 0:
            continue
        ring_rows = []
        for i, pt in enumerate(ring_pts):
            seq_no += 1
            e, n = float(pt["xy"][0]), float(pt["xy"][1])
            if m >= 2:
                ne, nn = float(ring_pts[(i + 1) % m]["xy"][0]), float(ring_pts[(i + 1) % m]["xy"][1])
                edge = round(math.hypot(ne - e, nn - n), e_dec)
            else:
                edge = None
            ring_rows.append({
                "序号": seq_no,
                "点号": str(pt["name"]),
                "x": round(n, c_dec),
                "y": round(e, c_dec),
                "edge_after": edge,
            })
        seq = ring_rows + [dict(ring_rows[0], edge_after=None)] if m >= 2 else ring_rows
        if cur and len(cur) >= page_rows - 1:
            pages.append(cur)
            cur = []
        for k, row in enumerate(seq):
            if k < len(seq) - 1 and len(cur) == page_rows - 1:
                cur.append(dict(row, edge_after=None))
                pages.append(cur)
                cur = [dict(row)]
            else:
                cur.append(dict(row))
                if len(cur) == page_rows:
                    pages.append(cur)
                    cur = []
    if cur or not pages:
        pages.append(cur)
    return pages


def _owner_row_height(owner_text):
    text = str(owner_text or "")
    lines = max(1, math.ceil((len(text) + 6) / 34.0))
    return 16.0 if lines <= 1 else min(64.0, 15.0 * lines + 2.0)


def write_jzd_xlsx(
    output_path,
    points,
    parcel_id="",
    owner="",
    area=0.0,
    page_rows=DEFAULT_PAGE_ROWS,
    coord_decimals=2,
    edge_decimals=2,
    preparer="",
    reviewer="",
    table_date="",
    building_footprint_m2="",
    show_building_footprint=False,
):
    """写出按 A4 纵向分页、边长半行错开居中、每页含制表/校审/日期落款的界址点成果表 .xlsx。"""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    c_dec = _validate_decimals(coord_decimals, "coord_decimals")
    e_dec = _validate_decimals(edge_decimals, "edge_decimals")
    pages = table_pages_for_points(points, page_rows=page_rows, coord_decimals=c_dec, edge_decimals=e_dec)
    total_pages = len(pages)
    extra_hdr = 1 if show_building_footprint else 0
    hdr_subrows = HEADER_SUBROWS + extra_hdr
    block_rows = hdr_subrows + 2 * page_rows + FOOTER_SUBROWS

    wb = xlsxwriter.Workbook(str(output_path))
    ws = wb.add_worksheet("界址点成果表")

    # 列宽：确保 8 位坐标 (如 35482192.024) 在 Excel/WPS 下完整显示不出现 ###
    for col_idx, width in enumerate((10.5, 11.5, 18.5, 18.5, 14.5)):
        ws.set_column(col_idx, col_idx, width)

    base_font = {"font_name": "宋体", "valign": "vcenter"}

    def make_fmt(**kw):
        props = dict(base_font)
        props.update(kw)
        return wb.add_format(props)

    # 外框 medium (2)，内网 thin (1)
    fmt_title = make_fmt(font_size=16, bold=True, align="center", top=2, left=2, right=1, bottom=1)
    fmt_pg_top = make_fmt(font_size=11, align="center", top=2, right=2, left=1, bottom=1)
    fmt_pg_bot = make_fmt(font_size=11, align="center", top=1, right=2, left=1, bottom=1)
    fmt_meta = make_fmt(font_size=11, bold=True, align="left", top=1, bottom=1, left=2, right=2)
    fmt_meta_wrap = make_fmt(font_size=11, bold=True, align="left", text_wrap=True, top=1, bottom=1, left=2, right=2)
    fmt_subhdr = make_fmt(font_size=11, bold=True, align="center", top=1, bottom=1, left=2, right=2)

    fmt_hdr_l = make_fmt(font_size=11, bold=True, align="center", top=1, bottom=1, left=2, right=1)
    fmt_hdr = make_fmt(font_size=11, bold=True, align="center", top=1, bottom=1, left=1, right=1)
    fmt_hdr_r = make_fmt(font_size=11, bold=True, align="center", top=1, bottom=1, left=1, right=2)

    c_fmt = _num_fmt(c_dec)
    e_fmt = _num_fmt(e_dec)

    def data_fmts(bottom_w):
        return (
            make_fmt(font_size=9, align="center", top=1, bottom=bottom_w, left=2, right=1),
            make_fmt(font_size=9, align="center", top=1, bottom=bottom_w, left=1, right=1),
            make_fmt(font_size=9, align="center", num_format=c_fmt, top=1, bottom=bottom_w, left=1, right=1),
            make_fmt(font_size=9, align="center", num_format=c_fmt, top=1, bottom=bottom_w, left=1, right=1),
        )

    df_mid = data_fmts(1)
    df_bot = data_fmts(2)
    fmt_e_top = make_fmt(font_size=9, align="center", top=1, bottom=1, left=1, right=2)
    fmt_e_mid = make_fmt(font_size=9, align="center", num_format=e_fmt, top=1, bottom=1, left=1, right=2)
    fmt_e_bot = make_fmt(font_size=9, align="center", top=1, bottom=2, left=1, right=2)

    # 页脚落款格式（表外无边框，左/中/右三段对齐，A4 打印整齐）
    fmt_foot_l = make_fmt(font_size=10.5, align="left")
    fmt_foot_c = make_fmt(font_size=10.5, align="center")
    fmt_foot_r = make_fmt(font_size=10.5, align="right")

    owner_str = str(owner or "")
    parcel_str = str(parcel_id or "")
    area_val = float(area or 0.0)
    owner_h = _owner_row_height(owner_str)
    prep_str = str(preparer or "").strip()
    rev_str = str(reviewer or "").strip()
    date_str = str(table_date or "").strip()

    page_breaks = []
    for pi, chunk in enumerate(pages):
        base = pi * block_rows
        if pi > 0:
            page_breaks.append(base)

        # 表头行高
        ws.set_row(base + 0, 16.0)
        ws.set_row(base + 1, 16.0)
        ws.set_row(base + 2, 16.0)
        ws.set_row(base + 3, owner_h)
        ws.set_row(base + 4, 16.0)
        if show_building_footprint:
            ws.set_row(base + 5, 16.0)
            ws.set_row(base + 6, 16.0)
            ws.set_row(base + 7, 15.0)
            ws.set_row(base + 8, 15.0)
        else:
            ws.set_row(base + 5, 16.0)
            ws.set_row(base + 6, 15.0)
            ws.set_row(base + 7, 15.0)

        # 标题与页码
        ws.merge_range(base + 0, 0, base + 1, 3, "界 址 点 成 果 表", fmt_title)
        ws.write(base + 0, 4, f"第 {pi + 1} 页", fmt_pg_top)
        ws.write(base + 1, 4, f"共 {total_pages} 页", fmt_pg_bot)

        # 宗地信息行
        ws.merge_range(base + 2, 0, base + 2, 4, f"    宗地号：{parcel_str}", fmt_meta)
        ws.merge_range(base + 3, 0, base + 3, 4, f"    权利人：{owner_str}", fmt_meta_wrap)
        ws.merge_range(base + 4, 0, base + 4, 4, f"    宗地面积(平方米)：{area_val:.2f}", fmt_meta)
        if show_building_footprint:
            bf_str = str(building_footprint_m2 or "").strip()
            ws.merge_range(base + 5, 0, base + 5, 4, f"    建筑占地(平方米)：{bf_str}", fmt_meta)
        ws.merge_range(base + 5 + extra_hdr, 0, base + 5 + extra_hdr, 4, "界  址  点  坐  标", fmt_subhdr)

        # 二级列头
        r_h1 = base + 6 + extra_hdr
        r_h2 = base + 7 + extra_hdr
        ws.merge_range(r_h1, 0, r_h2, 0, "序 号", fmt_hdr_l)
        ws.merge_range(r_h1, 1, r_h2, 1, "点 号", fmt_hdr)
        ws.merge_range(r_h1, 2, r_h1, 3, "坐 标", fmt_hdr)
        ws.write(r_h2, 2, "x(m)", fmt_hdr)
        ws.write(r_h2, 3, "y(m)", fmt_hdr)
        ws.merge_range(r_h1, 4, r_h2, 4, "边 长", fmt_hdr_r)

        # 数据区：36 个点位 × 2 子行 = 72 子行，左 4 列整行合并，第 5 列半行错开合并
        data_start = base + hdr_subrows
        for sr in range(2 * page_rows):
            ws.set_row(data_start + sr, 7.5)

        for i in range(page_rows):
            r1 = data_start + 2 * i
            r2 = r1 + 1
            fmts = df_bot if i == page_rows - 1 else df_mid
            if i < len(chunk):
                row = chunk[i]
                ws.merge_range(r1, 0, r2, 0, row["序号"], fmts[0])
                ws.merge_range(r1, 1, r2, 1, row["点号"], fmts[1])
                ws.merge_range(r1, 2, r2, 2, row["x"], fmts[2])
                ws.merge_range(r1, 3, r2, 3, row["y"], fmts[3])
            else:
                for col_idx in range(4):
                    ws.merge_range(r1, col_idx, r2, col_idx, "", fmts[col_idx])

        # 第 5 列边长：首半行空 + 中间 35 个错开合并格 + 末半行空
        ws.write(data_start, 4, "", fmt_e_top)
        for i in range(page_rows - 1):
            er1 = data_start + 2 * i + 1
            er2 = er1 + 1
            val = chunk[i]["edge_after"] if (i < len(chunk) and chunk[i]["edge_after"] is not None) else ""
            ws.merge_range(er1, 4, er2, 4, val, fmt_e_mid)
        ws.write(data_start + 2 * page_rows - 1, 4, "", fmt_e_bot)

        # 页脚落款行：制表 / 校审 / 日期
        footer_r = data_start + 2 * page_rows
        ws.set_row(footer_r, 18.0)
        ws.merge_range(footer_r, 0, footer_r, 1, f"制表：{prep_str}", fmt_foot_l)
        ws.merge_range(footer_r, 2, footer_r, 3, f"校审：{rev_str}", fmt_foot_c)
        ws.write(footer_r, 4, date_str, fmt_foot_r)

    # 页面打印设置：A4 纵向、居中、显式计算缩放并按每页 block_rows 行手动分页（避免 fit_to_pages 覆盖分页符）
    block_height_pt = (16.0 + 16.0 + 16.0 + owner_h + 16.0 + (16.0 * extra_hdr) + 16.0 + 15.0 + 15.0) + (2 * page_rows * 7.5) + 18.0
    print_scale = min(95, max(50, int(math.floor(665.0 / block_height_pt * 100.0))))
    ws.set_paper(9)
    ws.set_portrait()
    ws.center_horizontally()
    ws.set_margins(left=0.55, right=0.55, top=0.5, bottom=0.5)
    ws.set_print_scale(print_scale)
    if page_breaks:
        ws.set_h_pagebreaks(page_breaks)
    ws.print_area(0, 0, total_pages * block_rows - 1, 4)
    ws.hide_gridlines(2)
    wb.close()

    return {
        "path": str(output_path),
        "pages": total_pages,
        "page_rows": page_rows,
        "block_rows": block_rows,
        "print_scale": print_scale,
        "coord_decimals": c_dec,
        "edge_decimals": e_dec,
        "points": len(points),
        "rows_written": sum(len(p) for p in pages),
    }
