"""模块化界址点抽稀策略、外部 J1 起点锚定与过密点号“留圈隐号”显示。"""
from __future__ import annotations

import math
from pathlib import Path
import re

import ezdxf
import shapefile
from shapely import force_2d
from shapely.geometry import Point, Polygon, shape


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
            main_geom, tol_m, locks, "J", "northwest_junction", True, float(significant_turn_deg)
        )
        outer = [p for p in pts if (int(p.get("part", 0)), int(p.get("ring", 0))) == (0, 0)]
        n_pts = len(pts)
        if n_pts <= eff_max_pts and first_under_limit is None:
            first_under_limit = tol_m
        if len(outer) < 3:
            continue
        poly = Polygon([p["xy"] for p in outer])
        if not poly.is_valid:
            poly = poly.buffer(0)
        err = abs(float(poly.area) - orig_area) / orig_area
        try:
            sym_err = float(main_geom.symmetric_difference(poly).area) / orig_area
        except Exception:
            sym_err = err
        if n_pts <= eff_max_pts and err <= max_err and sym_err <= max_sym_err and tol_m <= max_tol_m:
            # 优先取同时满足面积误差与对称差限差的最大容差，防止正负面积抵消且兼顾图面整洁与速度
            best_clean_tol = tol_m
        elif n_pts <= eff_max_pts and err <= fb_err and sym_err <= max(fb_err * 3.0, 0.08) and tol_m <= max_tol_m:
            fallback_tol = tol_m
        elif err <= fb_err and tol_m <= max_tol_m:
            best_over_limit_tol = tol_m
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
