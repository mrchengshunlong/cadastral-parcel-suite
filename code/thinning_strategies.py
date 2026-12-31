"""模块化界址点抽稀策略、外部 J1 起点锚定与过密点号“留圈隐号”显示。"""
from __future__ import annotations

import heapq
import math
from pathlib import Path
import re

import ezdxf
import shapefile
from shapely import force_2d
from shapely.geometry import MultiPolygon, Point, Polygon, shape
from shapely.validation import explain_validity


def _vw_thin_ring(coords: list[tuple[float, float]], locked_set: set[int], target_n: int) -> list[int]:
    """Visvalingam-Whyatt O(N log N) effective-area thinning preserving locked vertices."""
    m = len(coords)
    if m <= target_n or m <= 4:
        return list(range(m))
    prev = [(i - 1) % m for i in range(m)]
    nxt = [(i + 1) % m for i in range(m)]
    alive = [True] * m

    def _tri_area(i: int) -> float:
        if i in locked_set:
            return 1e18
        p0, p1, p2 = coords[prev[i]], coords[i], coords[nxt[i]]
        return 0.5 * abs((p1[0] - p0[0]) * (p2[1] - p0[1]) - (p2[0] - p0[0]) * (p1[1] - p0[1]))

    heap = [(_tri_area(i), i) for i in range(m)]
    heapq.heapify(heap)
    rem = m
    while rem > target_n and heap:
        a, i = heapq.heappop(heap)
        if not alive[i] or i in locked_set:
            continue
        cur_a = _tri_area(i)
        if abs(cur_a - a) > 1e-6:
            continue
        alive[i] = False
        rem -= 1
        pi, ni = prev[i], nxt[i]
        nxt[pi] = ni
        prev[ni] = pi
        if pi not in locked_set:
            heapq.heappush(heap, (_tri_area(pi), pi))
        if ni not in locked_set:
            heapq.heappush(heap, (_tri_area(ni), ni))
    return [i for i in range(m) if alive[i]]


def _dedup_locked_indices(
    coords: list[tuple[float, float]],
    locked: set[int],
    min_dist_m: float,
    protect_idx: int | None = None,
) -> set[int]:
    if min_dist_m <= 0 or len(locked) <= 1:
        return set(locked)
    ordered = sorted(locked)
    kept: list[int] = []
    for idx in ordered:
        if protect_idx is not None and idx == protect_idx:
            kept = [
                k for k in kept
                if math.hypot(coords[k][0] - coords[idx][0], coords[k][1] - coords[idx][1]) >= min_dist_m
            ]
            kept.append(idx)
            continue
        if any(math.hypot(coords[idx][0] - coords[k][0], coords[idx][1] - coords[k][1]) < min_dist_m for k in kept):
            continue
        kept.append(idx)
    return set(kept)


def vw_make_control_points(
    geometry,
    tolerance: float = 0.0,
    locked_by_ring=None,
    target_max_pts: int = 200,
    max_area_err_pct: float = 1.5,
    extra_locked_count: int = 0,
    junc_dedup_m: float = 0.0,
    prefix: str = "J",
    start_policy: str = "northwest_junction",
    preserve_turns: bool = True,
    turn_threshold: float = 60.0,
):
    """对特大复杂外环（>400 顶点）执行面积优先的 Visvalingam-Whyatt O(N log N) 抽稀。

    仅用于生成候选 J 界址点显示序列，绝不修改原始法律边界。
    """
    import shp_to_dxf as cad

    rings_list = list(cad.iter_rings(geometry))
    outer_entry = next(((p, role, r, coords) for p, role, r, coords in rings_list if (p, r) == (0, 0)), None)
    if outer_entry is None or len(outer_entry[3]) <= 400:
        return cad.make_control_points(
            geometry, tolerance, locked_by_ring=locked_by_ring, prefix=prefix,
            start_policy=start_policy, preserve_turns=preserve_turns, turn_threshold=turn_threshold,
        )

    points, reports = [], []
    selected_rings = {}
    number = 1
    orig_area = max(float(geometry.area), 1.0)
    max_err = max(float(max_area_err_pct), 0.1) / 100.0
    eff_target = max(int(target_max_pts), 200) if orig_area >= 200000.0 else max(int(target_max_pts), 40)
    if extra_locked_count > 0:
        eff_target = max(max(60, eff_target // 2), eff_target - int(extra_locked_count))

    for part, role, ring, coords in rings_list:
        raw_junc = set((locked_by_ring or {}).get((part, ring), ()))
        start, start_reason = cad.northwest_start(coords, raw_junc if start_policy == "northwest_junction" else ())
        if (part, ring) == (0, 0) and len(coords) > 400:
            dedup_junc = (
                _dedup_locked_indices(coords, raw_junc, float(junc_dedup_m), protect_idx=start)
                if (junc_dedup_m > 0 and len(raw_junc) > int(eff_target * 0.75))
                else set(raw_junc)
            )
            locked_set = set(dedup_junc)
            if start is not None and 0 <= start < len(coords):
                locked_set.add(start)
            min_n = len(locked_set) + 10
            # Fast single O(N log N) sweep: search around eff_target first, expand upward only if area err > max_err
            cand_targets = sorted({
                max(min_n, eff_target + d)
                for d in range(-40, 1, 5)
                if max(min_n, eff_target + d) < len(coords)
            }) or [len(coords)]
            best_idx, best_err = None, 1e9
            for tgt in cand_targets:
                idxs = _vw_thin_ring(coords, locked_set, tgt)
                pg = Polygon([coords[i] for i in idxs])
                if not pg.is_valid:
                    pg = pg.buffer(0)
                err = abs(float(pg.area) - orig_area) / orig_area
                if err < best_err:
                    best_err = err
                    best_idx = idxs
            if best_err > max_err:
                for step_up in (25, 50, 100, 200):
                    tgt = min(len(coords), eff_target + step_up)
                    if tgt >= len(coords):
                        break
                    idxs = _vw_thin_ring(coords, locked_set, tgt)
                    pg = Polygon([coords[i] for i in idxs])
                    if not pg.is_valid:
                        pg = pg.buffer(0)
                    err = abs(float(pg.area) - orig_area) / orig_area
                    if err < best_err:
                        best_err = err
                        best_idx = idxs
                    if err <= max_err:
                        break
            indices = sorted(best_idx) if best_idx is not None else list(range(len(coords)))
            if start in indices:
                sk = indices.index(start)
                indices = indices[sk:] + indices[:sk]
            turns = {}
            locked = dedup_junc
        else:
            junctions = raw_junc
            turns = cad.significant_turns(coords, tolerance, turn_threshold) if preserve_turns else {}
            locked = junctions | set(turns)
            indices = cad.select_control_vertices(coords, tolerance, start=start, locked=locked)

        selected_rings.setdefault(part, {})[ring] = [coords[index] for index in indices]
        reports.append({
            "part": part,
            "role": role,
            "ring": ring,
            "locked_vertex_indices": sorted(locked),
            "junction_indices": sorted(locked if (part, ring) == (0, 0) else raw_junc),
            "significant_turns": turns,
            "start_index": start,
            "start_reason": start_reason,
            **cad.compute_thinning_report(coords, indices),
        })
        for index in indices:
            points.append({
                "name": f"{prefix}{number}",
                "xy": coords[index],
                "source": "vw_thinning" if (part, ring) == (0, 0) and len(coords) > 400 else "trial_thinning",
                "part": part,
                "role": role,
                "ring": ring,
                "vertex_index": index,
                "retention_reason": (
                    "junction" if index in locked
                    else "significant_turn" if index in turns
                    else start_reason if index == start
                    else "area_control"
                ),
            })
            number += 1

    candidate_parts = [
        Polygon(rings[0], [rings[i] for i in sorted(rings) if i])
        for rings in selected_rings.values()
    ]
    candidate = candidate_parts[0] if len(candidate_parts) == 1 else MultiPolygon(candidate_parts)
    for report in reports:
        report["combined_candidate_valid"] = bool(candidate.is_valid)
        report["combined_candidate_validity_reason"] = explain_validity(candidate)
        report["combined_check_scope"] = "candidate chords only; exported source boundary is unchanged"
    return points, reports


def choose_adaptive_paper_tolerance_mm(
    main_geom,
    scale_est: float,
    target_max_pts: int = 100,
    max_area_err_pct: float = 1.5,
    fallback_area_err_pct: float = 3.5,
    locked_by_ring=None,
    significant_turn_deg: float = 60.0,
) -> float:
    """根据目标上限点数与面积误差双控，自适应挑选抽稀纸面容差（mm）。"""
    import shp_to_dxf as cad

    if main_geom is None or main_geom.is_empty:
        return 5.0
    orig_area = max(float(main_geom.area), 1.0)
    unit = max(float(scale_est) / 1000.0, 0.1)
    # 对于面积 >= 20万㎡ 的特大/复杂宗地自动放宽点数上限至至少 200，防止被迫落入过密兜底容差
    eff_max_pts = max(int(target_max_pts), 200) if orig_area >= 200000.0 else int(target_max_pts)
    tol_grid = (0.5, 0.8, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0, 7.0, 8.0, 10.0, 12.0, 15.0, 20.0, 25.0, 30.0)
    max_err = max(float(max_area_err_pct), 0.1) / 100.0
    fb_err = max(float(fallback_area_err_pct), max_err * 100.0) / 100.0
    locks = locked_by_ring if locked_by_ring is not None else set()

    fallback_tol = None
    best_over_limit_tol = None
    first_under_limit = None
    best_clean_tol = None
    # 纸面容差不超过 5mm（避免符号面积误差正负抵消导致局部弦弧偏离过大）
    max_tol_m = max(5.0 * unit, 2.0)
    max_sym_err = max(max_err * 3.0, 0.04)
    for tol_m in tol_grid:
        pts, _ = cad.make_control_points(
            main_geom, tol_m, locks, "J", "northwest_junction", True, float(significant_turn_deg),
            include_report=False,
        )
        outer = [p for p in pts if (int(p.get("part", 0)), int(p.get("ring", 0))) == (0, 0)]
        n_pts = len(pts)
        if n_pts <= eff_max_pts and first_under_limit is None:
            first_under_limit = tol_m
        if len(outer) < 3 or tol_m > max_tol_m:
            continue
        poly = Polygon([p["xy"] for p in outer])
        if not poly.is_valid:
            poly = poly.buffer(0)
        err = abs(float(poly.area) - orig_area) / orig_area
        if err > fb_err:
            continue
        if n_pts > eff_max_pts:
            # 仅记录超点数备选，跳过昂贵的 symmetric_difference
            best_over_limit_tol = tol_m
            continue
        try:
            sym_err = float(main_geom.symmetric_difference(poly).area) / orig_area
        except Exception:
            sym_err = err
        if err <= max_err and sym_err <= max_sym_err:
            # 优先取同时满足面积误差与对称差限差的最大容差，防止正负面积抵消且兼顾图面整洁与速度
            best_clean_tol = tol_m
        elif err <= fb_err and sym_err <= max(fb_err * 3.0, 0.08):
            fallback_tol = tol_m
    if best_clean_tol is not None:
        return round(best_clean_tol / unit, 2)
    if fallback_tol is not None:
        return round(fallback_tol / unit, 2)
    if first_under_limit is not None:
        return round(first_under_limit / unit, 2)
    if best_over_limit_tol is not None:
        return round(best_over_limit_tol / unit, 2)
    return round(min(5.0 * unit, 20.0) / unit, 2)


def load_j1_anchor_points(shp_path, encoding: str = "auto") -> list[tuple[float, float]]:
    """读取外部 J1 起点点状 SHP（兼容 Point / PointZ / MultiPoint），返回二维坐标列表。"""
    p = Path(shp_path).resolve()
    if not p.is_file():
        raise ValueError(f"找不到外部 J1 起点 SHP：{p}")
    enc = None if not encoding or str(encoding).lower() == "auto" else str(encoding)
    pts: list[tuple[float, float]] = []
    with shapefile.Reader(str(p), encoding=enc or "utf-8", encodingErrors="replace") as reader:
        for sr in reader.iterShapeRecords():
            if sr.shape.shapeType == shapefile.NULL:
                continue
            g = force_2d(shape(sr.shape.__geo_interface__))
            if g.is_empty:
                continue
            if g.geom_type == "Point":
                pts.append((float(g.x), float(g.y)))
            elif g.geom_type == "MultiPoint":
                for sub in g.geoms:
                    pts.append((float(sub.x), float(sub.y)))
    return pts


def match_j1_anchor_for_parcel(main_geom, anchor_pts: list[tuple[float, float]], max_dist_m: float = 15.0):
    """在外部 J1 点集合中查找最靠近当前主宗地外边界的锚点坐标（超出 max_dist_m 返回 None）。"""
    if main_geom is None or main_geom.is_empty or not anchor_pts:
        return None
    bnd = main_geom.boundary
    best_xy, best_d = None, float("inf")
    for xy in anchor_pts:
        d = float(bnd.distance(Point(xy)))
        if d < best_d:
            best_d = d
            best_xy = xy
    if best_xy is not None and best_d <= float(max_dist_m):
        return best_xy
    return None


def rotate_points_to_anchor(points: list[dict], anchor_xy: tuple[float, float], prefix: str = "J") -> list[dict]:
    """将外环 (part=0, ring=0) 的界址点列表顺次旋转，使最靠近 anchor_xy 的点成为 J1 并重新顺序编号。"""
    if not points or anchor_xy is None:
        return points
    outer_idx = [i for i, p in enumerate(points) if (int(p.get("part", 0)), int(p.get("ring", 0))) == (0, 0)]
    if len(outer_idx) < 2:
        return points
    outer = [dict(points[i]) for i in outer_idx]
    other = [dict(points[i]) for i in range(len(points)) if i not in set(outer_idx)]
    best_k = min(range(len(outer)), key=lambda k: math.hypot(outer[k]["xy"][0] - anchor_xy[0], outer[k]["xy"][1] - anchor_xy[1]))
    rotated = outer[best_k:] + outer[:best_k]
    for idx, pt in enumerate(rotated, start=1):
        pt["name"] = f"{prefix}{idx}"
    # Re-index remaining rings sequentially after outer ring
    seq = len(rotated) + 1
    for pt in other:
        pt["name"] = f"{prefix}{seq}"
        seq += 1
    return rotated + other


def thin_dense_point_labels_in_dxf(
    dxf_path,
    points: list[dict],
    divider_anchors: list[tuple[float, float]],
    scale: float,
    min_dist_mm: float = 4.6,
    target_height_mm: float | None = None,
) -> dict:
    """对过密界址点群在 DXF 中“留圈隐号”：
    - 保留全部 JZD 圆圈实体（坐标与成果表 100% 完整）；
    - 强制必显 J1 与所有分界线三交端点 J；
    - 其余中间点号若与已保留点号文字距离 < min_dist_mm * unit，则隐藏该 POINT_LABEL 文字实体。
    """
    p = Path(dxf_path)
    doc = ezdxf.readfile(str(p))
    msp = doc.modelspace()
    unit = max(float(scale) / 1000.0, 1e-6)
    min_dist = float(min_dist_mm) * unit

    # 识别必显 J 点（J1 + 所有分界锚点对应的 J）
    mandatory_names = set()
    if points:
        mandatory_names.add(str(points[0]["name"]))
    for pinfo in points:
        if pinfo.get("junction_required"):
            mandatory_names.add(str(pinfo["name"]))
    for anc in divider_anchors or ():
        if points:
            nearest = min(points, key=lambda pt: math.hypot(pt["xy"][0] - anc[0], pt["xy"][1] - anc[1]))
            if math.hypot(nearest["xy"][0] - anc[0], nearest["xy"][1] - anc[1]) <= 2.0 * unit:
                mandatory_names.add(str(nearest["name"]))

    # 收集 POINT_LABEL 文本实体
    ent_by_name = {}
    name_order = []
    for ent in msp.query("TEXT"):
        if str(ent.dxf.layer or "") != "POINT_LABEL":
            continue
        txt = str(ent.dxf.text or "").strip()
        if not txt:
            continue
        if target_height_mm is not None and float(target_height_mm) > 0:
            ent.dxf.height = float(target_height_mm) * unit
        ent_by_name[txt] = ent
        name_order.append(txt)

    def _ent_pos(ent):
        ap = getattr(ent.dxf, "align_point", ent.dxf.insert)
        ha = getattr(ent.dxf, "halign", 0)
        if ha != 0 and (float(ap.x) != 0.0 or float(ap.y) != 0.0):
            return (float(ap.x), float(ap.y))
        return (float(ent.dxf.insert.x), float(ent.dxf.insert.y))

    def _j_sort_key(nm):
        mt = re.match(r"^[A-Za-z]+(\d+)$", nm)
        return (0, int(mt.group(1))) if mt else (1, nm)

    kept_positions = []
    kept_names = set()
    hidden_names = []

    # Priority 1: mandatory labels
    for nm in sorted(mandatory_names, key=_j_sort_key):
        ent = ent_by_name.get(nm)
        if ent is not None:
            kept_names.add(nm)
            kept_positions.append(_ent_pos(ent))

    # Priority 2: remaining labels in sequential order
    for nm in sorted(ent_by_name.keys(), key=_j_sort_key):
        if nm in kept_names:
            continue
        ent = ent_by_name[nm]
        px, py = _ent_pos(ent)
        if any(math.hypot(px - kx, py - ky) < min_dist for kx, ky in kept_positions):
            msp.delete_entity(ent)
            hidden_names.append(nm)
        else:
            kept_names.add(nm)
            kept_positions.append((px, py))

    if hidden_names or target_height_mm is not None:
        doc.saveas(str(p))

    return {
        "kept_count": len(kept_names),
        "hidden_count": len(hidden_names),
        "hidden_names": hidden_names,
        "mandatory_names": sorted(mandatory_names, key=_j_sort_key),
    }
