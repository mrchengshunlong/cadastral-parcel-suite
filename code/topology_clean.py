"""模块化邻宗拓扑清洗、空白补漏、坐标带号平移与视觉外法向四至推算。"""
from __future__ import annotations

import math
from shapely.affinity import translate
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union


def strip_degenerate_rings(geom, min_part_area: float = 1e-2, min_hole_area: float = 1e-2):
    """清除几何差集产生的毫厘级退化碎面与零面积内环，防止 pyshp ring_sample 报错。"""
    if geom is None or geom.is_empty:
        return Polygon()
    if not geom.is_valid:
        geom = geom.buffer(0)
    polys = [geom] if geom.geom_type == "Polygon" else [
        g for g in getattr(geom, "geoms", ()) if g.geom_type == "Polygon"
    ]
    cleaned = []
    for p in polys:
        if p.area < min_part_area:
            continue
        holes = [list(h.coords) for h in p.interiors if Polygon(h).area >= min_hole_area]
        cp = Polygon(list(p.exterior.coords), holes)
        if not cp.is_valid:
            cp = cp.buffer(0)
        if not cp.is_empty and cp.area >= min_part_area:
            if cp.geom_type == "Polygon":
                cleaned.append(cp)
            else:
                cleaned.extend(
                    g for g in getattr(cp, "geoms", ())
                    if g.geom_type == "Polygon" and g.area >= min_part_area
                )
    if not cleaned:
        return Polygon()
    return cleaned[0] if len(cleaned) == 1 else MultiPolygon(cleaned)


def shift_geometry_x(geom, dx_m: float):
    """对二维面/线/点执行东坐标带号平移（例如无带号 3 度带 +36000000 m 对齐 36 带）。"""
    if geom is None or geom.is_empty or abs(float(dx_m)) <= 1e-9:
        return geom
    return translate(geom, xoff=float(dx_m), yoff=0.0)


def clean_neighbor_topology(
    main_geom,
    raw_nb_rows: list[dict],
    gap_tol_m: float = 3.0,
    hole_max_m2: float = 50.0,
    open_touch_m: float = 0.5,
) -> tuple[list[dict], dict]:
    """在不改动主宗地与源 SHP 的前提下清洗邻宗拓扑：
    1) 同名邻宗合并；
    2) 邻宗间重叠按贴合主宗地外扩带面积降序优先裁切；
    3) 精确区分“平行夹缝”与“真实敞开国有/未确权地”：
       - 仅吸附未通向环带外缘（out_touch < open_touch_m）的平行夹缝；
       - 凡向外敞开通往环带外缘（out_touch >= open_touch_m）的真实空白一律原样保留；
    4) 自动缝合（主宗地 ∪ 全部邻宗）内部完全封闭、贴合主边界且面积 < hole_max_m2 的碎洞。
    """
    stats = {"slivers_snapped": 0, "holes_stitched": 0, "open_gaps_preserved": 0}
    if main_geom is None or main_geom.is_empty or not raw_nb_rows:
        return list(raw_nb_rows or ()), stats

    grouped: dict[str, dict] = {}
    for item in raw_nb_rows:
        nm = str(item.get("QLRMC") or "").strip()
        g = item.get("geometry")
        if g is None or g.is_empty:
            continue
        if not g.is_valid:
            g = g.buffer(0)
        if nm in grouped:
            grouped[nm]["geometry"] = unary_union([grouped[nm]["geometry"], g])
        else:
            grouped[nm] = {**item, "QLRMC": nm, "geometry": g}

    if not grouped:
        return [], stats

    outer_buf = main_geom.buffer(float(gap_tol_m))
    collar = outer_buf.difference(main_geom)
    outer_ring = outer_buf.boundary

    # 按与主宗地外扩带共享接触面积降序裁切邻宗间重叠
    order_scores = []
    for it in grouped.values():
        g = it["geometry"]
        if not g.is_valid:
            g = g.buffer(0)
        score = float(g.intersection(collar).area) if not collar.is_empty else 0.0
        order_scores.append((score, it))
    order_scores.sort(key=lambda x: x[0], reverse=True)

    accepted: list[dict] = []
    accepted_union = None
    for _sc, it in order_scores:
        g = it["geometry"].difference(main_geom)
        if accepted_union is not None and not accepted_union.is_empty:
            g = g.difference(accepted_union)
        if not g.is_valid:
            g = g.buffer(0)
        if g.is_empty or g.area <= 1e-2:
            continue
        it["geometry"] = g
        accepted.append(it)
        accepted_union = g if accepted_union is None else unary_union([accepted_union, g])

    if accepted_union is not None and not accepted_union.is_empty and not collar.is_empty:
        # Step A: 仅吸附外缘未触及环带外边界的平行夹缝
        uncovered = collar.difference(accepted_union)
        if not uncovered.is_empty:
            slivers = [uncovered] if uncovered.geom_type == "Polygon" else [
                p for p in getattr(uncovered, "geoms", ()) if p.geom_type == "Polygon"
            ]
            for slv in slivers:
                if slv.is_empty or slv.area <= 1e-3:
                    continue
                if slv.distance(main_geom) > 0.05:
                    continue
                try:
                    out_touch = float(outer_ring.intersection(slv.buffer(0.05)).length)
                except Exception:
                    out_touch = 0.0
                if out_touch >= float(open_touch_m):
                    stats["open_gaps_preserved"] += 1
                    continue
                best_idx, best_touch = None, 0.0
                for idx, it in enumerate(accepted):
                    try:
                        touch = float(slv.buffer(0.08).intersection(it["geometry"]).area)
                    except Exception:
                        touch = 0.0
                    if touch > best_touch:
                        best_touch = touch
                        best_idx = idx
                if best_idx is not None and best_touch > 0.05:
                    mg = unary_union([accepted[best_idx]["geometry"], slv])
                    if not mg.is_valid:
                        mg = mg.buffer(0)
                    accepted[best_idx]["geometry"] = mg
                    stats["slivers_snapped"] += 1

        # Step B: 自动缝合（主宗地 ∪ 全部邻宗）内部完全封闭且贴合主边界的 < hole_max_m2 碎洞
        if float(hole_max_m2) > 0:
            accepted_union_h = unary_union([it["geometry"] for it in accepted])
            tot_u = unary_union([main_geom, accepted_union_h])
            tot_polys = [tot_u] if tot_u.geom_type == "Polygon" else [
                p for p in getattr(tot_u, "geoms", ()) if p.geom_type == "Polygon"
            ]
            for tp in tot_polys:
                for ring in tp.interiors:
                    hp = Polygon(ring)
                    if hp.is_empty or hp.area <= 1e-3 or hp.area >= float(hole_max_m2):
                        continue
                    if hp.distance(main_geom) > 0.05:
                        continue
                    best_idx, best_touch = None, 0.0
                    for idx, it in enumerate(accepted):
                        try:
                            touch = float(hp.buffer(0.08).intersection(it["geometry"]).area)
                        except Exception:
                            touch = 0.0
                        if touch > best_touch:
                            best_touch = touch
                            best_idx = idx
                    if best_idx is not None and best_touch > 0.05:
                        mg = unary_union([accepted[best_idx]["geometry"], hp])
                        if not mg.is_valid:
                            mg = mg.buffer(0)
                        accepted[best_idx]["geometry"] = mg
                        stats["holes_stitched"] += 1

    orig_order = {nm: i for i, nm in enumerate(grouped.keys())}
    accepted.sort(key=lambda it: orig_order.get(it["QLRMC"], 999))
    final_accepted = []
    for it in accepted:
        cg = strip_degenerate_rings(it["geometry"])
        if cg.is_empty or cg.area <= 1e-2:
            continue
        it["geometry"] = cg
        it["SCMJ"] = round(float(cg.area), 2)
        final_accepted.append(it)
    return final_accepted, stats


def measure_open_boundary_gap(main_geom, nb_rows: list[dict], tol_m: float = 0.15) -> float:
    """计算主宗地外边界未被任何邻宗覆盖的总弧长（米）。"""
    if main_geom is None or main_geom.is_empty:
        return 0.0
    polys = [main_geom] if main_geom.geom_type == "Polygon" else [
        g for g in getattr(main_geom, "geoms", ()) if g.geom_type == "Polygon"
    ]
    outer_bnd = unary_union([LineString(p.exterior.coords) for p in polys if not p.is_empty])
    if not nb_rows:
        return float(outer_bnd.length)
    nb_u = unary_union([r["geometry"] for r in nb_rows if r.get("geometry") is not None and not r["geometry"].is_empty])
    if nb_u.is_empty:
        return float(outer_bnd.length)
    uncovered = outer_bnd.difference(nb_u.buffer(float(tol_m)))
    return float(uncovered.length) if not uncovered.is_empty else 0.0


def backfill_open_gaps_from_fallback(
    main_geom,
    cleaned_nb_rows: list[dict],
    fallback_nb_rows: list[dict],
    gap_tol_m: float = 3.0,
    hole_max_m2: float = 50.0,
    min_open_len_m: float = 0.5,
) -> tuple[list[dict], dict]:
    """仅当清洗后的邻宗仍存在 > min_open_len_m 的真正敞开外边界时，按需从兜底所有权底图补漏。"""
    open_before = measure_open_boundary_gap(main_geom, cleaned_nb_rows)
    if open_before <= float(min_open_len_m) or not fallback_nb_rows:
        return cleaned_nb_rows, {"backfilled": False, "open_before_m": round(open_before, 2), "added_count": 0}

    existing_u = (
        unary_union([r["geometry"] for r in cleaned_nb_rows if r.get("geometry") is not None and not r["geometry"].is_empty])
        if cleaned_nb_rows else Polygon()
    )
    collar = main_geom.buffer(float(gap_tol_m)).difference(main_geom)
    gap_zone = collar.difference(existing_u) if not existing_u.is_empty else collar
    if gap_zone.is_empty or gap_zone.area <= 1e-2:
        return cleaned_nb_rows, {"backfilled": False, "open_before_m": round(open_before, 2), "added_count": 0}

    additions = []
    search_box = main_geom.buffer(max(float(gap_tol_m) * 4.0, 20.0))
    for fb in fallback_nb_rows:
        fg = fb.get("geometry")
        if fg is None or fg.is_empty or not fg.intersects(gap_zone):
            continue
        ov = fg.intersection(gap_zone)
        if ov.is_empty or ov.area <= 0.05:
            continue
        clipped = fg.intersection(search_box).difference(main_geom)
        if not existing_u.is_empty:
            clipped = clipped.difference(existing_u)
        clipped = strip_degenerate_rings(clipped)
        if clipped.is_empty or clipped.area <= 0.1:
            continue
        additions.append({**fb, "geometry": clipped})

    if not additions:
        return cleaned_nb_rows, {"backfilled": False, "open_before_m": round(open_before, 2), "added_count": 0}

    merged, cstats = clean_neighbor_topology(
        main_geom,
        list(cleaned_nb_rows) + additions,
        gap_tol_m=gap_tol_m,
        hole_max_m2=hole_max_m2,
    )
    open_after = measure_open_boundary_gap(main_geom, merged)
    return merged, {
        "backfilled": True,
        "open_before_m": round(open_before, 2),
        "open_after_m": round(open_after, 2),
        "added_count": len(additions),
        **cstats,
    }


def compute_visual_four_sides(
    main_geom,
    neighbors: list[dict],
    owner_fn=None,
    fallback_sides: dict | None = None,
    uncovered_label: str = "国有土地",
) -> dict:
    """按外接矩形中心方位 + 外法向主方向统计真实东/南/西/北四至（避免深凹库湾反折与偏心误判）。"""
    fb = dict(fallback_sides or {})
    if main_geom is None or main_geom.is_empty or not neighbors:
        return {d: fb.get(d, uncovered_label) for d in ("north", "east", "south", "west")}

    poly = main_geom if main_geom.geom_type == "Polygon" else max(main_geom.geoms, key=lambda g: g.area)
    minx, miny, maxx, maxy = poly.bounds
    bx, by = (minx + maxx) * 0.5, (miny + maxy) * 0.5
    half_x = max((maxx - minx) * 0.5, 1.0)
    half_y = max((maxy - miny) * 0.5, 1.0)

    nb_items = []
    for nb in neighbors:
        g = nb.get("geometry")
        if g is None or g.is_empty:
            continue
        nm = owner_fn(nb) if owner_fn is not None else str((nb.get("attributes") or {}).get("QLRMC") or "").strip()
        if not nm:
            nm = uncovered_label
        nb_items.append((nm, g, g.bounds))

    votes = {"east": {}, "north": {}, "west": {}, "south": {}}
    coords = list(poly.exterior.coords)
    for a, b in zip(coords, coords[1:]):
        seg_len = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg_len <= 1e-6:
            continue
        mx, my = (a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5
        nx_box = (mx - bx) / half_x
        ny_box = (my - by) / half_y

        tx, ty = (b[0] - a[0]) / seg_len, (b[1] - a[1]) / seg_len
        onx, ony = ty, -tx
        if poly.covers(Point(mx + onx * 0.2, my + ony * 0.2)):
            onx, ony = -onx, -ony

        if abs(nx_box) >= abs(ny_box):
            side = "east" if nx_box >= 0 else "west"
            if (side == "east" and onx < -0.2) or (side == "west" and onx > 0.2):
                continue
        else:
            side = "north" if ny_box >= 0 else "south"
            if (side == "north" and ony < -0.2) or (side == "south" and ony > 0.2):
                continue

        seg_buf = LineString([a, b]).buffer(0.6)
        sx0, sy0, sx1, sy1 = seg_buf.bounds
        best_owner, best_area = None, 0.0
        for nm, g, gb in nb_items:
            if gb[2] < sx0 or gb[0] > sx1 or gb[3] < sy0 or gb[1] > sy1:
                continue
            ov = float(seg_buf.intersection(g).area)
            if ov > best_area:
                best_area = ov
                best_owner = nm
        if best_owner and best_area > 0.05:
            votes[side][best_owner] = votes[side].get(best_owner, 0.0) + seg_len

    result = {}
    for side in ("north", "east", "south", "west"):
        if votes[side]:
            result[side] = max(votes[side].items(), key=lambda kv: kv[1])[0]
        else:
            result[side] = fb.get(side) or uncovered_label
    return result
