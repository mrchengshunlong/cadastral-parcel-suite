"""生成标准地籍调查表 (.docx)。

基于模板 `data/地籍调查表模板.docx` 保真填充：
1. 封面（宗地代码、调查单位、调查时间）
2. 宗地基本信息表（权利人、坐落、宗地代码、比例尺、图幅号、宗地四至、宗地面积）
3. 界址标示表（每页 14 点位 / 13 条边，半行错开合并，自动翻页且跨页末点重复衔接）
4. 界址签章表（按三交点/邻宗权利人变化自动分段并闭环，每页 13 行，自动翻页）
5. 界址说明表（基于几何自动生成 8 方位拐角点位说明与闭合界线走向说明）
"""
from copy import deepcopy
import math
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from shapely.geometry import LineString, Point
from shapely.ops import substring, unary_union

from jzd_xlsx import _ordered_rings
from runtime_paths import resource_root

DEFAULT_TEMPLATE = resource_root() / "data/地籍调查表模板.docx"
DEFAULT_SURVEY_UNIT = ""
DEFAULT_SURVEY_DATE = ""

MARKER_COLUMNS = {
    "钢钉": 1,
    "水泥桩": 2,
    "石灰桩": 3,
    "喷涂": 4,
    "瓷标志": 5,
    "无标志": 6,
    "其他": 7,
}
LINE_COLUMNS = {
    "围墙": 9,
    "墙壁": 10,
    "栅栏": 11,
    "铁丝网": 12,
    "滴水线": 13,
    "路涯线": 14,
    "两点连线": 15,
    "其他": 16,
}

JZBS_PAGE_POINTS = 14  # 每页 14 个点位 / 13 条边（对应模板 30x21 表）
JZQZ_PAGE_ROWS = 13    # 每页 13 行签章记录（对应模板 16x7 表）


def compute_grid_tfh(geometry, step_m=250.0):
    """按坐标公里网（默认 1:500 的 250m=0.25km 网格）计算图幅号，如 3251.75-34599.75。"""
    if geometry is None or geometry.is_empty:
        return ""
    minx, miny, _maxx, _maxy = geometry.bounds
    n_km = math.floor(miny / step_m) * (step_m / 1000.0)
    e_km = math.floor(minx / step_m) * (step_m / 1000.0)
    return f"{n_km:.2f}-{e_km:.2f}"


def _octant_name(dx, dy):
    """根据向量 (dx=东, dy=北) 返回 8 方位中文名称。"""
    ang = math.degrees(math.atan2(dy, dx)) % 360.0
    if 337.5 <= ang or ang < 22.5:
        return "正东"
    if 22.5 <= ang < 67.5:
        return "东北"
    if 67.5 <= ang < 112.5:
        return "正北"
    if 112.5 <= ang < 157.5:
        return "西北"
    if 157.5 <= ang < 202.5:
        return "正西"
    if 202.5 <= ang < 247.5:
        return "西南"
    if 247.5 <= ang < 292.5:
        return "正南"
    return "东南"


def _cardinal_dir(dx, dy):
    if abs(dx) >= abs(dy):
        return "east" if dx >= 0 else "west"
    return "north" if dy >= 0 else "south"


def _ring_step_direction(ring_pts, ring_line):
    """判定界址点序号相对 shapely ring_line 弧长的行进方向（+1 同向，-1 反向）。"""
    m = len(ring_pts)
    L = ring_line.length if ring_line is not None else 0.0
    if m < 2 or L <= 1e-9:
        return 1
    stations = [ring_line.project(Point(pt["xy"])) % L for pt in ring_pts]
    fwd = sum((stations[(i + 1) % m] - stations[i]) % L for i in range(m))
    bwd = sum((stations[i] - stations[(i + 1) % m]) % L for i in range(m))
    return 1 if fwd <= bwd else -1


def _ring_sub_arc(ring_line, p1_xy, p2_xy, step_dir):
    """沿真实闭合环提取从 p1_xy 到 p2_xy 的严格界线弧段（避免两点直连偏离弧线）。"""
    if ring_line is None or ring_line.length <= 1e-9:
        return LineString([p1_xy, p2_xy])
    L = ring_line.length
    s0 = ring_line.project(Point(p1_xy)) % L
    s1 = ring_line.project(Point(p2_xy)) % L
    if abs(s1 - s0) <= 1e-7 or abs(abs(s1 - s0) - L) <= 1e-7:
        return LineString([p1_xy, p2_xy])
    pieces = []
    if step_dir >= 0:
        if s1 > s0:
            pieces.append(substring(ring_line, s0, s1))
        else:
            if L - s0 > 1e-7:
                pieces.append(substring(ring_line, s0, L))
            if s1 > 1e-7:
                pieces.append(substring(ring_line, 0.0, s1))
    else:
        if s0 > s1:
            pieces.append(substring(ring_line, s1, s0))
        else:
            if s0 > 1e-7:
                pieces.append(substring(ring_line, 0.0, s0))
            if L - s1 > 1e-7:
                pieces.append(substring(ring_line, s1, L))
    valid = [p for p in pieces if p is not None and not p.is_empty and p.length > 1e-9]
    if not valid:
        return LineString([p1_xy, p2_xy])
    return unary_union(valid) if len(valid) > 1 else valid[0]


def _format_mid_range(ring_pts, start_idx, end_idx):
    """格式化签章表「中间点号」，支持跨环首序号回绕（如 J10-J14、J1-J2）。"""
    m = len(ring_pts)
    if m <= 2:
        return ""
    mids = []
    k = (start_idx + 1) % m
    while k != end_idx:
        mids.append(k)
        k = (k + 1) % m
    if not mids:
        return ""
    chunks = [[mids[0]]]
    for idx in mids[1:]:
        if idx < chunks[-1][-1]:
            chunks.append([idx])
        else:
            chunks[-1].append(idx)
    formatted = []
    for ch in chunks:
        if len(ch) == 1:
            formatted.append(str(ring_pts[ch[0]]["name"]))
        else:
            formatted.append(f"{ring_pts[ch[0]]['name']}-{ring_pts[ch[-1]]['name']}")
    return "、".join(formatted)


def _sub_arc_outward_normal(arc, poly):
    """计算真实弧段的面积加权外法向向量及主要方向。"""
    if arc is None or arc.is_empty or poly is None or poly.is_empty:
        return 0.0, 0.0
    parts = [arc] if arc.geom_type in ("LineString", "LinearRing") else [
        g for g in getattr(arc, "geoms", ()) if g.geom_type in ("LineString", "LinearRing")
    ]
    nx_sum = ny_sum = 0.0
    x0, y0, x1, y1 = poly.bounds
    probe_d = max(min(x1 - x0, y1 - y0) * 1e-4, 0.05)
    for line in parts:
        coords = list(line.coords)
        for a, b in zip(coords, coords[1:]):
            seg_l = math.hypot(b[0] - a[0], b[1] - a[1])
            if seg_l <= 1e-9:
                continue
            mx, my = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
            tx, ty = (b[0] - a[0]) / seg_l, (b[1] - a[1]) / seg_l
            nx, ny = ty, -tx
            if poly.covers(Point(mx + nx * probe_d, my + ny * probe_d)):
                nx, ny = -nx, -ny
            nx_sum += nx * seg_l
            ny_sum += ny * seg_l
    return nx_sum, ny_sum


def _overlap_on_arc(span_arc, target_geom, tol=0.5):
    """计算目标几何沿着真实边界弧段的覆盖长度。"""
    if span_arc is None or span_arc.is_empty or target_geom is None or target_geom.is_empty:
        return 0.0
    try:
        return float(span_arc.intersection(target_geom.buffer(max(tol, 0.25))).length)
    except Exception:
        return 0.0


def _segment_neighbor_owner_arc(arc, main_oid, main_geom, neighbors, owner_fn, tol=0.5):
    """沿真实界线弧段判定外侧紧邻的权利人名称，无邻宗时返回 '国有土地'。"""
    if not neighbors or arc is None or arc.is_empty or arc.length <= 1e-6:
        return "国有土地"
    best_name = None
    best_len = 0.0
    band = arc.buffer(max(tol, 0.25))
    for feat in neighbors:
        if feat.get("oid") == main_oid:
            continue
        geom = feat.get("geometry")
        if geom is None or geom.is_empty or not geom.intersects(band):
            continue
        shared = float(arc.intersection(geom.boundary.buffer(max(tol, 0.25))).length)
        if shared <= best_len:
            shared_poly = float(arc.intersection(geom.buffer(max(tol, 0.25))).length)
            shared = max(shared, shared_poly)
        if shared > best_len:
            best_len = shared
            best_name = owner_fn(feat)
    if best_name and best_len > min(arc.length * 0.2, 0.5):
        return best_name
    mid = arc.interpolate(0.5, normalized=True)
    nx, ny = _sub_arc_outward_normal(arc, main_geom)
    norm = math.hypot(nx, ny)
    if norm > 1e-9:
        step = max(tol, 0.5)
        probe = Point(mid.x + nx / norm * step, mid.y + ny / norm * step)
        for feat in neighbors:
            if feat.get("oid") == main_oid:
                continue
            geom = feat.get("geometry")
            if geom is not None and geom.buffer(tol * 0.5).contains(probe):
                return owner_fn(feat)
    return "国有土地"


def normalize_sign_rows_anchor_j1(sign_rows, points):
    """确保外环「界址签章表」从 J1 起始并以 J1 收尾；若跨 J1 合并则拆成首尾两段。"""
    if not sign_rows:
        return list(sign_rows)
    import re
    m = sum(1 for p in (points or ()) if (int(p.get("part", 0)), int(p.get("ring", 0))) == (0, 0))
    if m <= 0:
        m = len(points or ())

    def _pt_num(val):
        mt = re.match(r"^[A-Za-z]+(\d+)$", str(val or "").strip())
        return int(mt.group(1)) if mt else None

    def _pt_prefix(val):
        mt = re.match(r"^([A-Za-z]+)\d+$", str(val or "").strip())
        return mt.group(1) if mt else "J"

    outer_rows = []
    inner_rows = []
    prefix = _pt_prefix(points[0]["name"]) if points else "J"
    for row in sign_rows:
        sn = _pt_num(row.get("start", ""))
        en = _pt_num(row.get("end", ""))
        if sn is not None and en is not None and 1 <= sn <= m and 1 <= en <= m:
            outer_rows.append(dict(row))
        else:
            inner_rows.append(dict(row))

    j1 = f"{prefix}1"
    if outer_rows and outer_rows[0].get("start") != j1 and len(outer_rows) >= 2:
        last = outer_rows[-1]
        s = _pt_num(last.get("start", ""))
        e = _pt_num(last.get("end", ""))
        if s is not None and e is not None and s > e > 1 and outer_rows[0].get("start") == last.get("end"):
            head = {
                "start": j1,
                "mid": "" if e == 2 else (f"{prefix}2" if e == 3 else f"{prefix}2-{prefix}{e - 1}"),
                "end": f"{prefix}{e}",
                "neighbor": last["neighbor"],
            }
            tail = {
                "start": f"{prefix}{s}",
                "mid": "" if s == m else (f"{prefix}{m}" if s == m - 1 else f"{prefix}{s + 1}-{prefix}{m}"),
                "end": j1,
                "neighbor": last["neighbor"],
            }
            outer_rows = [head] + outer_rows[:-1] + [tail]
    return outer_rows + inner_rows


def build_neighbor_segments_and_four_sides(points, main_oid, main_geom, neighbors, owner_fn, tol=0.5, context=None, anchor_j1=False):
    """严格与 DWG 分界断线同步生成「界址签章表」分段及「自动四至」。"""
    sign_rows = []
    side_votes = {"north": {}, "east": {}, "south": {}, "west": {}}
    parts = (
        [main_geom]
        if (main_geom is not None and main_geom.geom_type == "Polygon")
        else list(getattr(main_geom, "geoms", ()))
        if main_geom is not None
        else []
    )
    nb_by_oid = {f.get("oid"): f for f in (neighbors or []) if f.get("oid") is not None}

    def _oid_owner(oid):
        if oid is None:
            return "国有土地"
        feat = nb_by_oid.get(oid)
        return owner_fn(feat) if feat is not None else "国有土地"

    for part_ring_key, ring_pts in _ordered_rings(points):
        m = len(ring_pts)
        if m < 2:
            continue
        part_idx, ring_idx = int(part_ring_key[0]), int(part_ring_key[1])
        poly = parts[part_idx] if part_idx < len(parts) else main_geom
        if poly is not None and not poly.is_empty:
            if ring_idx == 0:
                ring_line = LineString(poly.exterior.coords)
            elif ring_idx - 1 < len(poly.interiors):
                ring_line = LineString(poly.interiors[ring_idx - 1].coords)
            else:
                ring_line = LineString([pt["xy"] for pt in ring_pts] + [ring_pts[0]["xy"]])
        else:
            ring_line = LineString([pt["xy"] for pt in ring_pts] + [ring_pts[0]["xy"]])

        step_dir = _ring_step_direction(ring_pts, ring_line)
        edge_arcs = [
            _ring_sub_arc(ring_line, tuple(ring_pts[i]["xy"]), tuple(ring_pts[(i + 1) % m]["xy"]), step_dir)
            for i in range(m)
        ]

        # 收集当前环已确认接边（优先来自 DWG context）
        confirmed_contacts = []
        if context is not None:
            if ring_idx == 0 and context.get("continuous_exterior_contacts"):
                for c in context["continuous_exterior_contacts"]:
                    if c.get("part", 0) == part_idx and c.get("ring", 0) == 0:
                        confirmed_contacts.append((c["oid"], c["contact_geometry"]))
            else:
                for c in context.get("contacts", []):
                    if (
                        c.get("confirmed")
                        and c.get("part", 0) == part_idx
                        and c.get("ring", 0) == ring_idx
                        and c.get("relation") in ("shared_edge", "inside_hole")
                    ):
                        confirmed_contacts.append((c["oid"], c["contact_geometry"]))

        transitions = [
            t for t in (context.get("separator_transitions", []) if context else [])
            if int(t.get("part", 0)) == part_idx and int(t.get("ring", 0)) == ring_idx
        ]

        edge_owners = [None] * m
        if ring_idx == 0 and context is not None:
            # 严格按 DWG 分界断线点切分签章表段落，保证图上断线与签章表起止 J 号 100% 一致
            break_map = {}
            for t in transitions:
                anc = t.get("anchor")
                if not anc:
                    continue
                idx = min(range(m), key=lambda i: math.dist(ring_pts[i]["xy"], anc))
                break_map.setdefault(idx, []).append(t)

            breaks = sorted(break_map.keys())
            if len(breaks) <= 1:
                b0 = breaks[0] if breaks else 0
                spans = [(b0, b0)]
            else:
                spans = [(breaks[k], breaks[(k + 1) % len(breaks)]) for k in range(len(breaks))]

            for s_idx, e_idx in spans:
                # 收集该段内的全部边序号
                seg_indices = []
                k = s_idx
                while True:
                    seg_indices.append(k)
                    k = (k + 1) % m
                    if k == e_idx:
                        break
                span_arc = unary_union([edge_arcs[i] for i in seg_indices])
                span_len = max(float(span_arc.length), 1e-6)

                # 按权利人名统计真实弧段覆盖长度
                cov_by_name = {}
                for oid, cg in confirmed_contacts:
                    ol = _overlap_on_arc(span_arc, cg, tol=tol)
                    if ol > 1e-6:
                        nm = _oid_owner(oid)
                        cov_by_name[nm] = cov_by_name.get(nm, 0.0) + ol
                if not cov_by_name:
                    for feat in (neighbors or []):
                        if feat.get("oid") == main_oid:
                            continue
                        geom = feat.get("geometry")
                        if geom is None or geom.is_empty:
                            continue
                        ol = _overlap_on_arc(span_arc, geom.boundary, tol=tol)
                        if ol > 1e-6:
                            nm = owner_fn(feat)
                            cov_by_name[nm] = cov_by_name.get(nm, 0.0) + ol

                start_cands = {_oid_owner(oid) for t in break_map.get(s_idx, []) for oid in t.get("neighbor_oids", ())}
                end_cands = {_oid_owner(oid) for t in break_map.get(e_idx, []) for oid in t.get("neighbor_oids", ())}
                common_cands = start_cands & end_cands

                total_confirmed = min(span_len, sum(cov_by_name.values()))
                uncovered_len = max(0.0, span_len - total_confirmed)
                if cov_by_name:
                    best_name, best_cov = max(cov_by_name.items(), key=lambda kv: (kv[1], kv[0] in common_cands))
                else:
                    best_name, best_cov = "国有土地", 0.0

                if len(breaks) <= 1:
                    span_owner = best_name if best_cov > span_len * 0.25 else "国有土地"
                elif best_cov >= max(uncovered_len * 0.85, min(0.5, span_len * 0.25)):
                    span_owner = best_name
                elif common_cands == {"国有土地"} or uncovered_len > best_cov:
                    span_owner = "国有土地"
                elif len(common_cands) == 1:
                    span_owner = next(iter(common_cands))
                else:
                    span_owner = best_name if best_cov > 0 else "国有土地"

                for i in seg_indices:
                    edge_owners[i] = span_owner

                sign_rows.append({
                    "start": str(ring_pts[s_idx]["name"]),
                    "mid": _format_mid_range(ring_pts, s_idx, e_idx),
                    "end": str(ring_pts[e_idx]["name"]),
                    "neighbor": span_owner,
                })
        else:
            # 内环或无 DWG context 时：按真实边界弧段逐边判定并合并连续段
            for i in range(m):
                arc = edge_arcs[i]
                if confirmed_contacts:
                    best_nm, best_ol = "国有土地", 0.0
                    cov = {}
                    for oid, cg in confirmed_contacts:
                        ol = _overlap_on_arc(arc, cg, tol=tol)
                        if ol > 1e-6:
                            nm = _oid_owner(oid)
                            cov[nm] = cov.get(nm, 0.0) + ol
                    if cov:
                        best_nm, best_ol = max(cov.items(), key=lambda kv: kv[1])
                    nb = best_nm if best_ol > min(0.3, arc.length * 0.2) else "国有土地"
                else:
                    nb = _segment_neighbor_owner_arc(arc, main_oid, poly, neighbors, owner_fn, tol=tol)
                edge_owners[i] = nb

            # 合并相邻同权属边，若首尾同权属则旋转到首个变化点
            first_change = next((i for i in range(1, m) if edge_owners[i] != edge_owners[0]), None)
            if first_change is None:
                sign_rows.append({
                    "start": str(ring_pts[0]["name"]),
                    "mid": _format_mid_range(ring_pts, 0, 0),
                    "end": str(ring_pts[0]["name"]),
                    "neighbor": edge_owners[0],
                })
            else:
                rot_start = first_change if edge_owners[0] == edge_owners[-1] else 0
                cur_s = rot_start
                cur_owner = edge_owners[rot_start]
                for step in range(1, m):
                    idx = (rot_start + step) % m
                    if edge_owners[idx] != cur_owner:
                        sign_rows.append({
                            "start": str(ring_pts[cur_s]["name"]),
                            "mid": _format_mid_range(ring_pts, cur_s, idx),
                            "end": str(ring_pts[idx]["name"]),
                            "neighbor": cur_owner,
                        })
                        cur_s = idx
                        cur_owner = edge_owners[idx]
                sign_rows.append({
                    "start": str(ring_pts[cur_s]["name"]),
                    "mid": _format_mid_range(ring_pts, cur_s, rot_start),
                    "end": str(ring_pts[rot_start]["name"]),
                    "neighbor": cur_owner,
                })

        if ring_idx == 0:
            # 用真实弧段外法向 + 统一后的真实段权属投票计算四至
            for i in range(m):
                arc = edge_arcs[i]
                nx, ny = _sub_arc_outward_normal(arc, poly)
                if math.hypot(nx, ny) <= 1e-9:
                    p1, p2 = ring_pts[i]["xy"], ring_pts[(i + 1) % m]["xy"]
                    cx_p, cy_p = (poly.centroid.x, poly.centroid.y) if (poly is not None and not poly.is_empty) else (0.0, 0.0)
                    d = _cardinal_dir((p1[0] + p2[0]) / 2.0 - cx_p, (p1[1] + p2[1]) / 2.0 - cy_p)
                else:
                    d = _cardinal_dir(nx, ny)
                nb = edge_owners[i] or "国有土地"
                side_votes[d][nb] = side_votes[d].get(nb, 0.0) + max(float(arc.length), 1e-6)

    four_sides = {}
    for d in ("north", "east", "south", "west"):
        votes = side_votes[d]
        if votes:
            four_sides[d] = max(votes.items(), key=lambda kv: kv[1])[0]
        else:
            four_sides[d] = "国有土地"
    if anchor_j1:
        sign_rows = normalize_sign_rows_anchor_j1(sign_rows, points)
    return sign_rows, four_sides


def build_boundary_descriptions(points, main_geom):
    """基于外环几何自动生成「界址点位说明」与「主要权属界线走向说明」（单页可控字数）。"""
    rings = _ordered_rings(points)
    if not rings:
        return "", ""
    # 取主外环（点数最多的外环）
    outer_pts = rings[0][1]
    m = len(outer_pts)
    if m < 2:
        return "", ""
    if main_geom is not None and not main_geom.is_empty:
        cx, cy = main_geom.centroid.x, main_geom.centroid.y
    else:
        cx = sum(p["xy"][0] for p in outer_pts) / m
        cy = sum(p["xy"][1] for p in outer_pts) / m

    # 1) 点位说明：优先选 J1 + 各 8 方位最远代表拐点（最多 8-10 条，确保单页清爽）
    octant_best = {}
    for idx, pt in enumerate(outer_pts):
        dx, dy = pt["xy"][0] - cx, pt["xy"][1] - cy
        oct_name = _octant_name(dx, dy)
        dist2 = dx * dx + dy * dy
        if idx == 0:
            octant_best[oct_name] = (idx, pt["name"], float("inf"))
        elif oct_name not in octant_best or dist2 > octant_best[oct_name][2]:
            octant_best[oct_name] = (idx, pt["name"], dist2)
    selected = sorted(octant_best.values(), key=lambda x: x[0])
    pt_lines = []
    for idx, name, _ in selected:
        dx, dy = outer_pts[idx]["xy"][0] - cx, outer_pts[idx]["xy"][1] - cy
        pt_lines.append(f"{name}位于该宗地{_octant_name(dx, dy)}方向界址点拐角处；")

    # 2) 走向说明：按每条边中点相对质心的 8 方位分段合并，首尾闭合
    seg_dirs = []
    for i in range(m):
        p1, p2 = outer_pts[i]["xy"], outer_pts[(i + 1) % m]["xy"]
        mx, my = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
        seg_dirs.append(_octant_name(mx - cx, my - cy))
    dir_runs = []
    s = 0
    for i in range(1, m):
        if seg_dirs[i] != seg_dirs[s]:
            dir_runs.append((s, i, seg_dirs[s]))
            s = i
    dir_runs.append((s, m, seg_dirs[s]))
    # 若段数过多（如复杂弯曲宗地超过 12 段），合并最短相邻段以保证单页展示
    while len(dir_runs) > 12:
        shortest = min(range(len(dir_runs)), key=lambda idx: dir_runs[idx][1] - dir_runs[idx][0])
        if shortest > 0:
            prev = dir_runs[shortest - 1]
            cur = dir_runs[shortest]
            dir_runs[shortest - 1] = (prev[0], cur[1], prev[2])
            dir_runs.pop(shortest)
        else:
            cur = dir_runs[0]
            nxt = dir_runs[1]
            dir_runs[0] = (cur[0], nxt[1], nxt[2])
            dir_runs.pop(1)

    line_descs = []
    for s_idx, e_idx, oct_name in dir_runs:
        n1 = str(outer_pts[s_idx]["name"])
        n2 = str(outer_pts[e_idx % m]["name"])
        line_descs.append(f"{n1}到{n2}是从{n1}沿本宗地{oct_name}面界址线走向{n2}；")

    return "\n".join(pt_lines), "\n".join(line_descs)


def jzbs_pages_for_points(points, page_points=JZBS_PAGE_POINTS, edge_decimals=2):
    """为界址标示表构造分页序列（每页最多 14 点位 / 13 条边，每环闭环，跨页末点重复衔接）。"""
    pages, cur = [], []
    for _key, ring_pts in _ordered_rings(points):
        m = len(ring_pts)
        if m == 0:
            continue
        ring_rows = []
        for i, pt in enumerate(ring_pts):
            e, n = float(pt["xy"][0]), float(pt["xy"][1])
            if m >= 2:
                ne, nn = float(ring_pts[(i + 1) % m]["xy"][0]), float(ring_pts[(i + 1) % m]["xy"][1])
                edge = f"{math.hypot(ne - e, nn - n):.{edge_decimals}f}"
            else:
                edge = ""
            ring_rows.append({"name": str(pt["name"]), "edge_after": edge})
        seq = ring_rows + [{"name": ring_rows[0]["name"], "edge_after": ""}] if m >= 2 else ring_rows
        if cur and len(cur) >= page_points - 1:
            pages.append(cur)
            cur = []
        for k, row in enumerate(seq):
            if k < len(seq) - 1 and len(cur) == page_points - 1:
                cur.append({"name": row["name"], "edge_after": ""})
                pages.append(cur)
                cur = [dict(row)]
            else:
                cur.append(dict(row))
                if len(cur) == page_points:
                    pages.append(cur)
                    cur = []
    if cur or not pages:
        pages.append(cur)
    return pages


def _set_cell_text(cell, text, align=None, font_size=None, clear_indent=False):
    """尽量保留模板单元格原有段落/字体样式并替换文本。"""
    text = str(text)
    if not cell.paragraphs:
        cell.add_paragraph()
    p0 = cell.paragraphs[0]
    # 清除多余段落
    for extra in list(cell.paragraphs)[1:]:
        extra._p.getparent().remove(extra._p)
    if clear_indent and p0._p.pPr is not None:
        ind = p0._p.pPr.find(qn("w:ind"))
        if ind is not None:
            p0._p.pPr.remove(ind)
    lines = text.split("\n")
    if p0.runs:
        r0 = p0.runs[0]
        r0.text = lines[0]
        for r in list(p0.runs)[1:]:
            r._r.getparent().remove(r._r)
        template_rPr = deepcopy(r0._r.rPr) if r0._r.rPr is not None else None
    else:
        r0 = p0.add_run(lines[0])
        r0.font.name = "宋体"
        if font_size:
            r0.font.size = Pt(font_size)
        template_rPr = deepcopy(r0._r.rPr) if r0._r.rPr is not None else None
    if align is not None:
        p0.alignment = align
    for line in lines[1:]:
        p_new = cell.add_paragraph()
        p_new.paragraph_format.space_before = p0.paragraph_format.space_before
        p_new.paragraph_format.space_after = p0.paragraph_format.space_after
        if align is not None:
            p_new.alignment = align
        rn = p_new.add_run(line)
        if template_rPr is not None:
            if rn._r.rPr is not None:
                rn._r.remove(rn._r.rPr)
            rn._r.insert(0, deepcopy(template_rPr))


def _replace_para_text(p, new_text):
    """替换段落文字，跳过图片/绘图 run，保留原文字 run 的字号与字体（如封面 16pt 仿宋）。"""
    text_runs = [
        r for r in p.runs
        if not r._r.findall(".//" + qn("w:drawing")) and not r._r.findall(".//" + qn("w:pict"))
    ]
    if text_runs:
        text_runs[0].text = new_text
        for r in text_runs[1:]:
            r.text = ""
    else:
        p.add_run(new_text)


def _insert_page_break_after(el):
    p = OxmlElement("w:p")
    r = OxmlElement("w:r")
    br = OxmlElement("w:br")
    br.set(qn("w:type"), "page")
    r.append(br)
    p.append(r)
    el.addnext(p)
    return p


def _fill_jzbs_table(tbl, chunk, marker_col, line_col):
    """按模板 30x21 既有合并结构直写底层 <w:tc> 填充单页界址标示表（彻底避免 vMerge 残留勾选）。"""
    from docx.table import _Cell

    trs = tbl._tbl.tr_lst
    for tr in trs[3:]:
        for tc in tr.tc_lst:
            _set_cell_text(_Cell(tc, tbl), "")

    for k, row in enumerate(chunk):
        if k >= JZBS_PAGE_POINTS:
            break
        pt_row = 3 if k == 0 else (2 * k + 2)
        pt_tcs = trs[pt_row].tc_lst
        _set_cell_text(_Cell(pt_tcs[0], tbl), row["name"], align=WD_ALIGN_PARAGRAPH.CENTER)
        _set_cell_text(_Cell(pt_tcs[marker_col], tbl), "√", align=WD_ALIGN_PARAGRAPH.CENTER)
        if row["edge_after"] and k < JZBS_PAGE_POINTS - 1:
            edge_row = 2 * k + 3
            edge_tcs = trs[edge_row].tc_lst
            _set_cell_text(_Cell(edge_tcs[8], tbl), row["edge_after"], align=WD_ALIGN_PARAGRAPH.CENTER)
            _set_cell_text(_Cell(edge_tcs[line_col], tbl), "√", align=WD_ALIGN_PARAGRAPH.CENTER)


def _fill_jzqz_table(tbl, rows):
    """按模板 16x7 结构填充单页界址签章表（最多 13 行）。"""
    for ri in range(3, len(tbl.rows)):
        idx = ri - 3
        item = rows[idx] if idx < len(rows) else None
        vals = (item["start"], item["mid"], item["end"], item["neighbor"], "", "", "") if item else ("", "", "", "", "", "", "")
        for ci, val in enumerate(vals):
            _set_cell_text(tbl.rows[ri].cells[ci], val, align=WD_ALIGN_PARAGRAPH.CENTER)


def write_djdcb_docx(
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
    survey_unit=DEFAULT_SURVEY_UNIT,
    survey_date=DEFAULT_SURVEY_DATE,
    edge_decimals=2,
    template_path=None,
):
    """生成单宗地籍调查表 .docx，返回统计信息字典。"""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tpl = Path(template_path) if template_path else DEFAULT_TEMPLATE
    doc = Document(str(tpl))

    marker_col = MARKER_COLUMNS.get(marker_type, MARKER_COLUMNS["无标志"])
    line_col = LINE_COLUMNS.get(line_type, LINE_COLUMNS["两点连线"])

    # 1) 封面
    for p in doc.paragraphs:
        txt = p.text.strip()
        if txt.startswith("宗地/宗海代码："):
            _replace_para_text(p, f"宗地/宗海代码：{parcel_id}")
        elif txt.startswith("调查单位（机构）："):
            _replace_para_text(p, f"调查单位（机构）：{str(survey_unit or '').strip()}")
        elif txt.startswith("调查时间："):
            _replace_para_text(p, f"调查时间：{str(survey_date or '').strip()}")

    # 2) Table 0: 宗地基本信息表
    t0 = doc.tables[0]
    _set_cell_text(t0.rows[1].cells[1], owner)
    _set_cell_text(t0.rows[6].cells[1], zl or "")
    _set_cell_text(t0.rows[12].cells[4], parcel_id)
    _set_cell_text(t0.rows[13].cells[2], f"1:{int(round(scale))}" if scale else "")
    tfh_val = str(tfh or "").strip() or compute_grid_tfh(main_geom)
    _set_cell_text(t0.rows[14].cells[2], tfh_val)

    fs = four_sides or {}
    _set_cell_text(t0.rows[15].cells[1], f"北：{fs.get('north', '')}")
    _set_cell_text(t0.rows[16].cells[1], f"东：{fs.get('east', '')}")
    _set_cell_text(t0.rows[17].cells[1], f"南：{fs.get('south', '')}")
    _set_cell_text(t0.rows[18].cells[1], f"西：{fs.get('west', '')}")
    _set_cell_text(t0.rows[21].cells[3], f"{float(area or 0.0):.2f}")

    # 3) Table 1 & 2: 界址标示表（移除模板多余的第 2 页，按需克隆分页）
    jzbs_pages = jzbs_pages_for_points(points, page_points=JZBS_PAGE_POINTS, edge_decimals=edge_decimals)
    t1 = doc.tables[1]
    t2 = doc.tables[2]
    # 备份空白页 XML 供克隆，再移除模板原第 2 页 Table 2
    t1_template_xml = deepcopy(t1._tbl)
    t2._tbl.getparent().remove(t2._tbl)
    _fill_jzbs_table(t1, jzbs_pages[0], marker_col, line_col)
    cursor_el = t1._tbl
    from docx.table import Table as DocxTable
    for chunk in jzbs_pages[1:]:
        cursor_el = _insert_page_break_after(cursor_el)
        new_tbl_el = deepcopy(t1_template_xml)
        cursor_el.addnext(new_tbl_el)
        _fill_jzbs_table(DocxTable(new_tbl_el, doc), chunk, marker_col, line_col)
        cursor_el = new_tbl_el

    # 4) 界址签章表（移除 Table 2 后现在位于 doc.tables[1 + len(jzbs_pages)]）
    t_qz = doc.tables[1 + len(jzbs_pages)]
    qz_rows = list(sign_rows or [])
    qz_pages = [qz_rows[i:i + JZQZ_PAGE_ROWS] for i in range(0, max(1, len(qz_rows)), JZQZ_PAGE_ROWS)]
    qz_template_xml = deepcopy(t_qz._tbl)
    _fill_jzqz_table(t_qz, qz_pages[0])
    cursor_qz = t_qz._tbl
    for qchunk in qz_pages[1:]:
        cursor_qz = _insert_page_break_after(cursor_qz)
        new_qz_el = deepcopy(qz_template_xml)
        cursor_qz.addnext(new_qz_el)
        _fill_jzqz_table(DocxTable(new_qz_el, doc), qchunk)
        cursor_qz = new_qz_el

    # 5) 界址说明表（清除模板首行缩进，所有行统一左对齐）
    t_sm = doc.tables[1 + len(jzbs_pages) + len(qz_pages)]
    pt_desc, line_desc = build_boundary_descriptions(points, main_geom)
    _set_cell_text(t_sm.rows[1].cells[1], pt_desc, align=WD_ALIGN_PARAGRAPH.LEFT, clear_indent=True)
    _set_cell_text(t_sm.rows[2].cells[1], line_desc, align=WD_ALIGN_PARAGRAPH.LEFT, clear_indent=True)

    doc.save(str(output_path))
    return {
        "path": str(output_path),
        "jzbs_pages": len(jzbs_pages),
        "jzqz_pages": len(qz_pages),
        "sign_rows": len(qz_rows),
        "marker_type": marker_type,
        "line_type": line_type,
    }
