"""纯只读质检复算模块：不修改宗地图与任何输出图形，仅统计潜在风险并生成提醒。"""
import math

from shapely.geometry import LineString, MultiPolygon, Point, Polygon

from djdcb_docx import _ring_step_direction, _ring_sub_arc
from jzd_xlsx import _ordered_rings


_DIR_CN = {"north": "北至", "east": "东至", "south": "南至", "west": "西至"}


def _polygon_parts(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return [g for g in geom.geoms if not g.is_empty]
    return [g for g in getattr(geom, "geoms", ()) if g.geom_type == "Polygon" and not g.is_empty]


def _source_vertex_count(geom):
    total = 0
    for poly in _polygon_parts(geom):
        total += max(0, len(poly.exterior.coords) - 1)
        for hole in poly.interiors:
            total += max(0, len(hole.coords) - 1)
    return total


def _arc_coords(arc):
    if arc is None or arc.is_empty:
        return []
    if arc.geom_type in ("MultiLineString", "GeometryCollection"):
        coords = []
        for geom in arc.geoms:
            coords.extend(_arc_coords(geom))
        return coords
    return list(arc.coords)


def _ring_line_for(parts, part_idx, ring_idx, fallback_pts):
    if part_idx < len(parts):
        poly = parts[part_idx]
        if ring_idx == 0:
            return LineString(poly.exterior.coords)
        if ring_idx - 1 < len(poly.interiors):
            return LineString(poly.interiors[ring_idx - 1].coords)
    if len(fallback_pts) >= 2:
        return LineString([tuple(p["xy"]) for p in fallback_pts] + [tuple(fallback_pts[0]["xy"])])
    return None


def audit_geometry_thinning(
    main_geom,
    points,
    scale,
    paper_tolerance_mm=5.0,
    coord_decimals=2,
    edge_decimals=2,
):
    """比对抽稀界址点直连多边形与原始红线，并分离统计两位小数坐标反算差。"""
    source_area = float(main_geom.area) if main_geom is not None else 0.0
    source_perimeter = float(main_geom.length) if main_geom is not None else 0.0
    source_vertices = _source_vertex_count(main_geom)

    rings = _ordered_rings(points)
    part_map = {}
    for (part_idx, ring_idx), ring_pts in rings:
        if len(ring_pts) >= 3:
            coords = [tuple(p["xy"]) for p in ring_pts]
            part_map.setdefault(part_idx, {})[ring_idx] = coords

    poly_parts = []
    for p_idx in sorted(part_map):
        r_dict = part_map[p_idx]
        ext = r_dict.get(0)
        if not ext or len(ext) < 3:
            continue
        holes = [r_dict[r] for r in sorted(r_dict) if r > 0 and len(r_dict[r]) >= 3]
        poly_parts.append(Polygon(ext, holes))

    if not poly_parts:
        thinned_geom = None
        thinned_valid = False
    elif len(poly_parts) == 1:
        thinned_geom = poly_parts[0]
        thinned_valid = bool(thinned_geom.is_valid)
    else:
        thinned_geom = MultiPolygon(poly_parts)
        thinned_valid = bool(thinned_geom.is_valid)

    eval_geom = thinned_geom
    if eval_geom is not None and not thinned_valid:
        repaired = eval_geom.buffer(0)
        if not repaired.is_empty:
            eval_geom = repaired

    thinned_area = float(eval_geom.area) if eval_geom is not None else 0.0
    thinned_perimeter = float(thinned_geom.length) if thinned_geom is not None else 0.0
    area_diff_m2 = thinned_area - source_area
    area_diff_pct = (abs(area_diff_m2) / source_area * 100.0) if source_area > 1e-9 else 0.0
    symdiff_area = (
        float(main_geom.symmetric_difference(eval_geom).area)
        if (main_geom is not None and eval_geom is not None)
        else source_area
    )

    parts = _polygon_parts(main_geom)
    paper_tol_m = float(paper_tolerance_mm) * float(scale or 1000) / 1000.0
    max_chord_dev_m = 0.0
    worst_edge = None
    exceeding_edges = []
    rounding_diff_count = 0
    max_rounding_diff_m = 0.0

    for (part_idx, ring_idx), ring_pts in rings:
        m = len(ring_pts)
        if m < 2:
            continue
        ring_line = _ring_line_for(parts, part_idx, ring_idx, ring_pts)
        step_dir = _ring_step_direction(ring_pts, ring_line)
        for i in range(m):
            p1 = ring_pts[i]
            p2 = ring_pts[(i + 1) % m]
            x1, y1 = float(p1["xy"][0]), float(p1["xy"][1])
            x2, y2 = float(p2["xy"][0]), float(p2["xy"][1])
            chord_len = math.hypot(x2 - x1, y2 - y1)
            rounded_edge = round(chord_len, edge_decimals)
            disp_edge = round(
                math.hypot(round(x2, coord_decimals) - round(x1, coord_decimals),
                           round(y2, coord_decimals) - round(y1, coord_decimals)),
                edge_decimals,
            )
            rdiff = round(abs(rounded_edge - disp_edge), edge_decimals)
            if rdiff > 0:
                rounding_diff_count += 1
                if rdiff > max_rounding_diff_m:
                    max_rounding_diff_m = rdiff

            arc = _ring_sub_arc(ring_line, (x1, y1), (x2, y2), step_dir)
            arc_len = float(arc.length)
            arc_pts = _arc_coords(arc)
            chord_line = LineString([(x1, y1), (x2, y2)])
            seg_dev = 0.0
            if chord_line.length > 1e-9:
                for vx, vy in arc_pts:
                    d = chord_line.distance(Point(vx, vy))
                    if d > seg_dev:
                        seg_dev = d
            elif arc_pts:
                seg_dev = max(math.hypot(vx - x1, vy - y1) for vx, vy in arc_pts)

            edge_name = f"{p1['name']}->{p2['name']}"
            if seg_dev >= max_chord_dev_m:
                max_chord_dev_m = seg_dev
                worst_edge = {
                    "edge": edge_name,
                    "chord_len_m": round(chord_len, 3),
                    "arc_len_m": round(arc_len, 3),
                    "max_dev_m": round(seg_dev, 3),
                }
            if paper_tol_m > 0 and seg_dev > paper_tol_m + 1e-6:
                exceeding_edges.append({
                    "edge": edge_name,
                    "chord_len_m": round(chord_len, 3),
                    "arc_len_m": round(arc_len, 3),
                    "max_dev_m": round(seg_dev, 3),
                })

    summary = {
        "source_area_m2": round(source_area, 2),
        "source_perimeter_m": round(source_perimeter, 2),
        "source_vertex_count": source_vertices,
        "thinned_point_count": len(points),
        "thinned_valid": thinned_valid,
        "thinned_area_m2": round(thinned_area, 2),
        "thinned_perimeter_m": round(thinned_perimeter, 2),
        "area_diff_m2": round(area_diff_m2, 2),
        "area_diff_pct": round(area_diff_pct, 2),
        "symdiff_area_m2": round(symdiff_area, 2),
        "paper_tolerance_m": round(paper_tol_m, 3),
        "max_chord_dev_m": round(max_chord_dev_m, 3),
        "worst_edge": worst_edge,
        "exceeding_tolerance_edges": exceeding_edges,
        "coord_rounding_diff_edges_count": rounding_diff_count,
        "max_coord_rounding_diff_m": round(max_rounding_diff_m, edge_decimals),
    }

    warning = None
    if area_diff_pct > 1.0 or (paper_tol_m > 0 and max_chord_dev_m > paper_tol_m + 1e-6):
        worst_desc = (
            f"最大弦弧偏离 {worst_edge['edge']}={worst_edge['max_dev_m']:.2f} m"
            if worst_edge else f"最大弦弧偏离 {max_chord_dev_m:.2f} m"
        )
        warning = {
            "item": "抽稀几何偏离告警",
            "severity": "warn",
            "reason": (
                f"原红线({source_vertices}点)与抽稀直连({len(points)}点)面积差 {area_diff_m2:+.2f} m² ({area_diff_pct:.2f}%)，"
                f"对称差 {symdiff_area:.2f} m²，{worst_desc}（限差 {paper_tol_m:.2f} m）。"
                "宗地图红线未受影响；界址点表为抽稀控制点，如需降低偏差可调小抽稀阈值。"
            ),
        }
    return summary, warning


def audit_point_label_ambiguity(points, layout, margin_warn_mm=0.2, visible_names=None):
    """只读检查实际可见的 J 标注中心是否比所属界址点更靠近相邻其他点，不改动宗地图。"""
    scale = float((layout or {}).get("scale") or 1000)
    unit = max(scale / 1000.0, 1e-9)
    placements = (layout or {}).get("placements") or []
    pt_xy = {"point:" + str(p["name"]): tuple(p["xy"]) for p in points}
    all_pts = [(str(p["name"]), tuple(p["xy"])) for p in points]
    vis_set = set(visible_names) if visible_names is not None else None

    flagged = []
    if len(all_pts) >= 2:
        for pl in placements:
            key = pl.get("key", "")
            if not key.startswith("point:") or key not in pt_xy:
                continue
            own_name = key.split(":", 1)[1]
            if vis_set is not None and own_name not in vis_set:
                continue
            own_coord = pt_xy[key]
            center = tuple(pl["center"])
            own_dist_mm = math.dist(center, own_coord) / unit
            nearest_name, nearest_dist_mm = min(
                ((nm, math.dist(center, xy) / unit) for nm, xy in all_pts if nm != own_name),
                key=lambda item: item[1],
            )
            margin_mm = nearest_dist_mm - own_dist_mm
            if margin_mm < margin_warn_mm:
                flagged.append({
                    "point": own_name,
                    "own_dist_mm": round(own_dist_mm, 3),
                    "nearest_other": nearest_name,
                    "other_dist_mm": round(nearest_dist_mm, 3),
                    "margin_mm": round(margin_mm, 3),
                })

    flagged.sort(key=lambda item: item["margin_mm"])
    warning = None
    if flagged:
        top = flagged[:8]
        details = "；".join(
            f"{it['point']}(距本点{it['own_dist_mm']:.2f}mm, 距{it['nearest_other']}仅{it['other_dist_mm']:.2f}mm)"
            for it in top
        )
        suffix = f" 等共{len(flagged)}处" if len(flagged) > 8 else ""
        warning = {
            "item": "宗地图局部点号读图歧义提醒",
            "severity": "warn",
            "reason": f"{details}{suffix}。未改动宗地图，建议 CAD 人工复核微调。",
        }
    return flagged, warning


def audit_neighbor_label_placement(layout, neighbor_features, owner_fn):
    """只读检查外围邻宗标注中心是否跨出本宗实面并落入其他邻宗实面内。"""
    placements = {p["key"]: p for p in ((layout or {}).get("placements") or [])}
    owner_groups = (layout or {}).get("owner_groups") or {}
    targets_by_key = {t["key"]: t for t in owner_groups.get("targets") or []}
    groups = owner_groups.get("groups") or []

    nb_by_oid = {f.get("oid"): f for f in (neighbor_features or []) if f.get("oid") is not None}
    flagged = []

    for grp in groups:
        key = grp.get("key", "")
        pl = placements.get(key)
        if not pl or not pl.get("peripheral"):
            continue
        center_pt = Point(pl["center"])
        member_keys = grp.get("members") or [key]
        member_oids = [targets_by_key[mk].get("oid") for mk in member_keys if mk in targets_by_key]
        own_polys = [
            nb_by_oid[oid]["geometry"]
            for oid in member_oids
            if oid in nb_by_oid and nb_by_oid[oid].get("geometry") is not None
        ]
        if not own_polys:
            continue
        if any(poly.covers(center_pt) for poly in own_polys):
            continue

        own_name = str(grp.get("name") or pl.get("text", "").replace("\n", "")).strip()
        other_hit = None
        for feat in neighbor_features or []:
            if feat.get("oid") in member_oids:
                continue
            geom = feat.get("geometry")
            if geom is not None and geom.covers(center_pt):
                other_hit = str(owner_fn(feat) if owner_fn else feat.get("oid"))
                break
        if other_hit and other_hit != own_name:
            dist_own = min(poly.distance(center_pt) for poly in own_polys)
            flagged.append({
                "key": key,
                "owner_name": own_name,
                "inside_other": other_hit,
                "dist_to_own_m": round(float(dist_own), 2),
            })

    warning = None
    if flagged:
        details = "；".join(
            f"「{it['owner_name']}」中心落入「{it['inside_other']}」实面内(距本宗约 {it['dist_to_own_m']:.2f} m)"
            for it in flagged[:6]
        )
        warning = {
            "item": "宗地图邻宗标注落位提醒",
            "severity": "warn",
            "reason": f"{details}。未改动宗地图，建议人工核对。",
        }
    return flagged, warning


def audit_four_sides_ambiguity(four_sides, candidates, manual_sides=None):
    """检查自动四至是否存在极值带与全局法向分歧或双强接近，供人工复核。"""
    manual = manual_sides or {}
    flagged = []
    for d in ("north", "east", "south", "west"):
        if str(manual.get(d) or "").strip():
            continue
        cand = (candidates or {}).get(d)
        if not cand or not cand.get("ambiguous"):
            continue
        band_txt = "、".join(f"{c['neighbor']}({c['weight']:.0f})" for c in cand.get("band_top", [])[:2])
        glob_txt = "、".join(f"{c['neighbor']}({c['length_m']:.0f}m)" for c in cand.get("global_top", [])[:2])
        flagged.append({
            "dir": d,
            "dir_cn": _DIR_CN[d],
            "selected": four_sides.get(d, ""),
            "band_top": cand.get("band_top", []),
            "global_top": cand.get("global_top", []),
            "desc": f"{_DIR_CN[d]}当前取「{four_sides.get(d, '')}」(极值带:{band_txt or '无'}；全局:{glob_txt or '无'})",
        })

    warning = None
    if flagged:
        warning = {
            "item": "四至方向复核提醒",
            "severity": "info",
            "reason": "；".join(it["desc"] for it in flagged) + "。如有异议可在台账 Excel 手工指定四至覆盖。",
        }
    return flagged, warning


def run_readonly_qa(
    main_geom,
    points,
    layout,
    neighbor_features,
    owner_fn,
    paper_tolerance_mm=5.0,
    coord_decimals=2,
    edge_decimals=2,
    four_sides=None,
    four_sides_candidates=None,
    manual_sides=None,
    visible_point_names=None,
):
    """执行全部纯只读质检并返回结构化明细与汇总告警列表。"""
    scale = float((layout or {}).get("scale") or 1000)
    thin_summary, thin_warn = audit_geometry_thinning(
        main_geom,
        points,
        scale=scale,
        paper_tolerance_mm=paper_tolerance_mm,
        coord_decimals=coord_decimals,
        edge_decimals=edge_decimals,
    )
    pt_ambig, pt_warn = audit_point_label_ambiguity(points, layout, visible_names=visible_point_names)
    nb_ambig, nb_warn = audit_neighbor_label_placement(layout, neighbor_features, owner_fn)
    fs_ambig, fs_warn = audit_four_sides_ambiguity(four_sides or {}, four_sides_candidates or {}, manual_sides)

    warnings = [w for w in (thin_warn, pt_warn, nb_warn, fs_warn) if w is not None]
    return {
        "geometry_thinning": thin_summary,
        "point_label_ambiguity": pt_ambig,
        "neighbor_label_placement": nb_ambig,
        "four_sides_ambiguous": fs_ambig,
        "four_sides_candidates": four_sides_candidates or {},
        "warnings": warnings,
    }
