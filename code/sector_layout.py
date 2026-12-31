"""Exterior separator-sector partitioning and sector-confined label placement."""
import math
import numpy as np
import shapely
from shapely import covers, get_num_coordinates, points, prepare
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points, polylabel, polygonize, unary_union
from shapely.prepared import prep

from adjoining import line_parts
from rust_accel import buffer_cached, register_cache_clearer, simplify_cached

_SECTOR_CAND_CACHE = {}
_SECTOR_BAND_CACHE = {}
_ERODED_SECTOR_CACHE = {}


def clear_sector_caches():
    _SECTOR_CAND_CACHE.clear()
    _SECTOR_BAND_CACHE.clear()
    _ERODED_SECTOR_CACHE.clear()


register_cache_clearer(clear_sector_caches)


def _extend_separator_ray(line, geometry, frame, unit):
    """Follow the separator polyline from its boundary anchor, then extend straight to frame."""
    coords = list(line.coords)
    if len(coords) < 2:
        return None
    anchor = coords[0]
    tip = coords[-1]
    # Direction from last meaningful segment (or chord if very short last segment)
    dx = tip[0] - coords[-2][0]
    dy = tip[1] - coords[-2][1]
    seg_len = math.hypot(dx, dy)
    if seg_len < 0.25 * unit:
        dx, dy = tip[0] - anchor[0], tip[1] - anchor[1]
        seg_len = math.hypot(dx, dy)
    if seg_len <= 1e-9:
        return None
    ux, uy = dx / seg_len, dy / seg_len
    fx0, fy0, fx1, fy1 = frame.bounds
    diag = math.hypot(fx1 - fx0, fy1 - fy0) * 1.5
    far = (tip[0] + ux * diag, tip[1] + uy * diag)
    tail = LineString([tip, far])
    # Clip extension at the frame boundary
    tail_in_frame = tail.intersection(frame)
    tail_parts = [p for p in line_parts(tail_in_frame) if p.distance(Point(tip)) <= 1e-5]
    if tail_parts:
        tail = min(tail_parts, key=lambda p: p.distance(Point(tip)))
        if Point(tail.coords[0]).distance(Point(tip)) > Point(tail.coords[-1]).distance(Point(tip)):
            tail = LineString(list(tail.coords)[::-1])
    else:
        tail = LineString()
    # Also stop before re-entering the parcel interior (e.g., across a concavity)
    if tail.length > 1e-7:
        hits = tail.intersection(geometry.boundary)
        hit_pts = []
        def _collect(g):
            if g.is_empty:
                return
            if g.geom_type == 'Point':
                hit_pts.append(g)
            elif g.geom_type in ('LineString', 'LinearRing'):
                hit_pts.append(Point(g.coords[0]))
                hit_pts.append(Point(g.coords[-1]))
            elif hasattr(g, 'geoms'):
                for c in g.geoms:
                    _collect(c)
        _collect(hits)
        forward = [tail.project(pt) for pt in hit_pts if tail.project(pt) > 1e-5]
        if forward:
            stop = min(forward)
            end_pt = tail.interpolate(stop)
            tail = LineString([tip, (end_pt.x, end_pt.y)])
    full_coords = list(coords)
    if tail.length > 1e-7:
        for pt in list(tail.coords)[1:]:
            if math.dist(full_coords[-1], pt) > 1e-7:
                full_coords.append(pt)
    if len(full_coords) < 2:
        return None
    return LineString(full_coords)


def build_exterior_sectors(geometry, separator_lines, frame, unit):
    """Partition `frame - geometry` into disjoint sector polygons using extended separators."""
    exterior_space = frame.difference(geometry)
    if exterior_space.is_empty:
        return []
    if not separator_lines:
        if exterior_space.geom_type == 'Polygon':
            return [exterior_space]
        return [p for p in getattr(exterior_space, 'geoms', ()) if p.geom_type == 'Polygon' and p.area > 0]
    eps_ext = max(0.05, 0.005 * unit)
    cuts = []
    for line in separator_lines:
        if line is None or line.is_empty or line.length <= 1e-7:
            continue
        ext = _extend_separator_ray(line, geometry, frame, unit)
        if ext is not None and ext.length > 1e-7:
            # Extend both ends slightly so CGCS2000 8-digit float64 coordinates always
            # node cleanly with exterior_space.boundary during unary_union/polygonize.
            coords = list(ext.coords)
            if len(coords) >= 2:
                dx0, dy0 = coords[1][0] - coords[0][0], coords[1][1] - coords[0][1]
                l0 = math.hypot(dx0, dy0)
                dx1, dy1 = coords[-1][0] - coords[-2][0], coords[-1][1] - coords[-2][1]
                l1 = math.hypot(dx1, dy1)
                start_pt = (coords[0][0] - dx0 / l0 * eps_ext, coords[0][1] - dy0 / l0 * eps_ext) if l0 > 1e-9 else coords[0]
                end_pt = (coords[-1][0] + dx1 / l1 * eps_ext, coords[-1][1] + dy1 / l1 * eps_ext) if l1 > 1e-9 else coords[-1]
                ext = LineString([start_pt, *coords, end_pt])
            cuts.append(ext)
    if not cuts:
        if exterior_space.geom_type == 'Polygon':
            return [exterior_space]
        return [p for p in getattr(exterior_space, 'geoms', ()) if p.geom_type == 'Polygon' and p.area > 0]
    try:
        network = unary_union([exterior_space.boundary, *cuts])
        raw_polys = list(polygonize(network))
    except Exception:
        return []
    geom_check = prep(geometry)
    frame_check = prep(frame)
    sectors = []
    for poly in raw_polys:
        if poly.is_empty or poly.area <= 1e-6:
            continue
        rep = poly.representative_point()
        if geom_check.covers(rep) or not frame_check.covers(rep):
            continue
        sectors.append(poly)
    return sectors


def match_contact_sector(contact_geom, sectors, geometry, unit):
    """Return the sector polygon(s) whose boundary directly adjoins `contact_geom`."""
    if contact_geom is None or contact_geom.is_empty or not sectors:
        return None
    eps = max(0.05 * unit, 1e-4)
    matched = []
    for poly in sectors:
        shared = poly.boundary.intersection(contact_geom)
        shared_len = sum(p.length for p in line_parts(shared))
        if shared_len > eps:
            matched.append((shared_len, poly))
    if not matched:
        # Tiny rounding tolerance fallback: probe just outside contact midpoint
        for line in sorted(line_parts(contact_geom), key=lambda l: -l.length)[:3]:
            mid = line.interpolate(0.5, normalized=True)
            a = line.interpolate(max(0.0, line.length * 0.5 - 0.1 * unit))
            b = line.interpolate(min(line.length, line.length * 0.5 + 0.1 * unit))
            dx, dy = b.x - a.x, b.y - a.y
            L = math.hypot(dx, dy)
            if L <= 1e-9:
                continue
            for sign in (1, -1):
                nx, ny = -dy / L * sign, dx / L * sign
                probe = Point(mid.x + nx * 0.3 * unit, mid.y + ny * 0.3 * unit)
                if geometry.covers(probe):
                    continue
                for poly in sectors:
                    if poly.covers(probe):
                        return poly
        return None
    # If contact is very short or crosses tiny slivers, keep sectors sharing significant contact
    total_shared = sum(l for l, _ in matched)
    kept = [p for l, p in matched if l >= max(eps, total_shared * 0.15)]
    if not kept:
        kept = [max(matched, key=lambda x: x[0])[1]]
    return unary_union(kept)


def contact_outward_normal(contact_geom, polygon, unit):
    """Return (nx, ny, coherence) weighted average outward unit normal along an exterior arc."""
    prepare(polygon)
    probe_d = max(0.02 * unit, 1e-4)
    a_list, b_list = [], []
    for line in line_parts(contact_geom):
        coords = list(line.coords)
        if len(coords) >= 2:
            a_list.extend(coords[:-1])
            b_list.extend(coords[1:])
    if not a_list:
        return (0.0, 0.0, 0.0)
    a_arr = np.asarray(a_list, dtype=np.float64)[:, :2]
    b_arr = np.asarray(b_list, dtype=np.float64)[:, :2]
    d_arr = b_arr - a_arr
    seg_l = np.hypot(d_arr[:, 0], d_arr[:, 1])
    ok = seg_l > 1e-9
    if not np.any(ok):
        return (0.0, 0.0, 0.0)
    a_arr = a_arr[ok]
    b_arr = b_arr[ok]
    d_arr = d_arr[ok]
    seg_l = seg_l[ok]
    mid = (a_arr + b_arr) * 0.5
    tx = d_arr[:, 0] / seg_l
    ty = d_arr[:, 1] / seg_l
    nx = ty
    ny = -tx
    probes = points(np.column_stack((mid[:, 0] + nx * probe_d, mid[:, 1] + ny * probe_d)))
    inside = covers(polygon, probes)
    nx = np.where(inside, -nx, nx)
    ny = np.where(inside, -ny, ny)
    nx_sum = float(np.sum(nx * seg_l))
    ny_sum = float(np.sum(ny * seg_l))
    l_sum = float(np.sum(seg_l))
    mag = math.hypot(nx_sum, ny_sum)
    if mag <= 1e-9:
        return (0.0, 0.0, 0.0)
    return (nx_sum / mag, ny_sum / mag, mag / l_sum)


def sector_candidate_centers(contact_geom, sector_poly, width, height, unit, geometry, direction=None):
    """Generate clean, centered box positions strictly inside `sector_poly`."""
    if contact_geom is None or contact_geom.is_empty or sector_poly is None or sector_poly.is_empty:
        return ()
    poly = geometry if geometry.geom_type == 'Polygon' else list(geometry.geoms)[0]
    nx, ny, coh = contact_outward_normal(contact_geom, poly, unit)
    if coh < 0.25 and direction:
        nx, ny = {'east': (1.0, 0.0), 'west': (-1.0, 0.0), 'north': (0.0, 1.0), 'south': (0.0, -1.0)}[direction]
    elif coh < 0.25:
        nx, ny = 0.0, 1.0
    tx, ty = -ny, nx  # tangent along contact
    lines = sorted(line_parts(contact_geom), key=lambda l: -l.length)
    primary = lines[0] if lines else None
    if primary is None:
        return ()
    mid = primary.interpolate(0.5, normalized=True)
    support = (abs(nx) * width + abs(ny) * height) / 2.0
    prepare(sector_poly)
    xs, ys, scores = [], [], []
    # Sample outward along the sector normal, plus gentle lateral shifts to fit oblique wedges
    for gap_mm in (10, 14, 18, 8, 22, 6, 26):
        dist = support + gap_mm * unit
        base_x, base_y = mid.x + nx * dist, mid.y + ny * dist
        for shift_mm in (0, 4, -4, 8, -8, 14, -14, 20, -20):
            xs.append(base_x + tx * shift_mm * unit)
            ys.append(base_y + ty * shift_mm * unit)
            scores.append(abs(shift_mm) * 1.2 + abs(gap_mm - 12.0) * 0.6)
    xs_arr = np.asarray(xs, dtype=np.float64)
    ys_arr = np.asarray(ys, dtype=np.float64)
    hw, hh = width * 0.5, height * 0.5
    rects = shapely.box(xs_arr - hw, ys_arr - hh, xs_arr + hw, ys_arr + hh)
    ok_mask = covers(sector_poly, rects)
    candidates = [(scores[i], (float(xs_arr[i]), float(ys_arr[i]))) for i in np.flatnonzero(ok_mask)]
    # Cached simplified erode proxy ONLY for seed point; final rects verified against exact sector_poly
    erode_r = round(min(width, height) * 0.45, 3)
    ek = (id(sector_poly), erode_r)
    hit_e = _ERODED_SECTOR_CACHE.get(ek)
    if hit_e is not None and hit_e[0] is sector_poly:
        eroded = hit_e[1]
    else:
        sec_proxy = simplify_cached(sector_poly, max(0.25 * unit, 1.0)) if get_num_coordinates(sector_poly) > 300 else sector_poly
        eroded = sec_proxy.buffer(-erode_r, quad_segs=4)
        if len(_ERODED_SECTOR_CACHE) > 512:
            _ERODED_SECTOR_CACHE.clear()
        _ERODED_SECTOR_CACHE[ek] = (sector_poly, eroded)
    if not eroded.is_empty:
        parts = [eroded] if eroded.geom_type == 'Polygon' else [
            p for p in getattr(eroded, 'geoms', ()) if p.geom_type == 'Polygon' and p.area > 0]
        if parts:
            ideal = Point(mid.x + nx * (support + 12 * unit), mid.y + ny * (support + 12 * unit))
            for part in parts:
                pt = nearest_points(ideal, part)[1]
                for probe in (pt, part.representative_point()):
                    rect = box(probe.x - hw, probe.y - hh, probe.x + hw, probe.y + hh)
                    if sector_poly.covers(rect):
                        d_mm = probe.distance(ideal) / max(unit, 1e-9)
                        candidates.append((d_mm + 2.0, (probe.x, probe.y)))
    seen = set()
    ordered = []
    for _, xy in sorted(candidates, key=lambda item: item[0]):
        key = (round(xy[0], 3), round(xy[1], 3))
        if key not in seen:
            seen.add(key)
            ordered.append(xy)
    return tuple(ordered[:32])


def centered_sector_candidate_centers(
    contact_geom, sector_poly, width, height, unit, geometry, direction=None,
    bounds=None, protected_zone=None,
):
    """Generate visually centered, separator-balanced label centers strictly inside `sector_poly`.

    Keeps exterior owner labels comfortably outside the 10 mm J-point outer search ring
    whenever the sector has space, using eroded near-parcel bands + polylabel.
    """
    if contact_geom is None or contact_geom.is_empty or sector_poly is None or sector_poly.is_empty:
        return ()

    unit_sig = round(float(unit), 5)
    bounds_sig = (
        tuple(round(float(v), 2) for v in bounds.bounds)
        if (bounds is not None and not bounds.is_empty)
        else None
    )
    prot_sig = (
        tuple(round(float(v), 2) for v in protected_zone.bounds)
        if (protected_zone is not None and not protected_zone.is_empty)
        else None
    )
    cache_key = (
        id(contact_geom),
        id(sector_poly),
        unit_sig,
        bounds_sig,
        int(round(width * 100)),
        int(round(height * 100)),
        direction,
        prot_sig,
    )
    cached_hit = _SECTOR_CAND_CACHE.get(cache_key)
    if cached_hit is not None and cached_hit[0] is contact_geom and cached_hit[1] is sector_poly:
        return cached_hit[2]

    band_key = (id(contact_geom), id(sector_poly), unit_sig, bounds_sig, prot_sig)
    band_hit = _SECTOR_BAND_CACHE.get(band_key)
    if band_hit is not None and band_hit[0] is contact_geom and band_hit[1] is sector_poly:
        usable, soft_avoid, usable_clean, band_grid = band_hit[2]
    else:
        usable = sector_poly.intersection(bounds) if bounds is not None else sector_poly
        if usable.is_empty:
            usable = sector_poly
        soft_avoid = protected_zone if (protected_zone is not None and not protected_zone.is_empty) else Polygon()
        usable_clean = usable.difference(soft_avoid) if not soft_avoid.is_empty else usable
        if usable_clean.is_empty:
            usable_clean = usable
        # Conservative simplified proxy ONLY for coarse polylabel seed band!
        # All final candidate boxes are verified & scored against EXACT sector_poly, geometry.boundary & soft_avoid.
        geom_band = simplify_cached(geometry, max(1.2 * unit, 5.0)) if get_num_coordinates(geometry) > 150 else geometry
        contact_band = simplify_cached(contact_geom, max(2.0 * unit, 10.0)) if get_num_coordinates(contact_geom) > 40 else contact_geom
        if get_num_coordinates(contact_band) > 40:
            contact_band = contact_band.convex_hull
        band_grid = {"_geom_band": geom_band, "_contact_band": contact_band}
        if len(_SECTOR_BAND_CACHE) > 512:
            _SECTOR_BAND_CACHE.clear()
        _SECTOR_BAND_CACHE[band_key] = (contact_geom, sector_poly, (usable, soft_avoid, usable_clean, band_grid))

    geom_band = band_grid["_geom_band"]
    contact_band = band_grid["_contact_band"]
    min_inscribed = min(width, height) * 0.48
    best_band = None
    for inner_gap_mm in (11.5, 9.0, 6.0, 3.0):
        for r_out_mm in (38.0, 52.0, 72.0, 96.0):
            cell_key = (inner_gap_mm, r_out_mm)
            if cell_key in band_grid:
                cell_val = band_grid[cell_key]
            else:
                inner_excl = buffer_cached(geom_band, round(inner_gap_mm * unit, 4), 2)
                outer_buf = buffer_cached(contact_band, round(r_out_mm * unit, 4), 2)
                band = usable_clean.intersection(outer_buf).difference(inner_excl)
                cell_val = None
                if not band.is_empty:
                    parts = [band] if band.geom_type == "Polygon" else [
                        p for p in getattr(band, "geoms", ()) if p.geom_type == "Polygon" and p.area > 0
                    ]
                    if parts:
                        cand_part = max(parts, key=lambda p: p.area)
                        pl = polylabel(cand_part, tolerance=max(0.4 * unit, 1e-3))
                        cell_val = (cand_part, pl, float(pl.distance(cand_part.boundary)))
                band_grid[cell_key] = cell_val
            if cell_val is None:
                continue
            cand_part, pl, pl_dist = cell_val
            if pl_dist >= min_inscribed:
                best_band = (cand_part, pl)
                break
            if best_band is None or cand_part.area > best_band[0].area:
                best_band = (cand_part, pl)
        if best_band is not None and best_band[1].distance(best_band[0].boundary) >= min_inscribed:
            break

    if best_band is None:
        if "fallback" in band_grid:
            best_band = band_grid["fallback"]
        else:
            fallback_band = usable.difference(buffer_cached(geom_band, round(2.5 * unit, 4), 2))
            parts = [] if fallback_band.is_empty else (
                [fallback_band] if (fallback_band.geom_type == "Polygon" and fallback_band.area > 0) else [
                    p for p in getattr(fallback_band, "geoms", ()) if p.geom_type == "Polygon" and p.area > 0
                ]
            )
            fb_val = None
            if parts:
                cand_part = max(parts, key=lambda p: p.area)
                if cand_part.area > 0 and not cand_part.centroid.is_empty:
                    fb_val = (cand_part, polylabel(cand_part, tolerance=max(0.4 * unit, 1e-3)))
            band_grid["fallback"] = fb_val
            best_band = fb_val

    prepare(sector_poly)
    sec_bnd = sector_poly.boundary
    geom_bnd = geometry.boundary
    prepare(sec_bnd)
    prepare(geom_bnd)
    has_avoid = not soft_avoid.is_empty
    if has_avoid:
        prepare(soft_avoid)

    raw_pts = []
    if best_band is not None:
        pole = best_band[1]
        raw_pts.append((pole.x, pole.y))
        for dx_mm in (0, -4, 4, -8, 8, -13, 13, -18, 18, -24, 24):
            for dy_mm in (0, -3, 3, -6, 6, -10, 10, -15, 15, -20, 20):
                if dx_mm == 0 and dy_mm == 0:
                    continue
                raw_pts.append((pole.x + dx_mm * unit, pole.y + dy_mm * unit))

    for xy in sector_candidate_centers(contact_geom, sector_poly, width, height, unit, geometry, direction):
        raw_pts.append(xy)

    if not raw_pts:
        res_tup = ()
    else:
        pts_arr = np.asarray(raw_pts, dtype=np.float64)
        hw, hh = width * 0.5, height * 0.5
        rects = shapely.box(pts_arr[:, 0] - hw, pts_arr[:, 1] - hh, pts_arr[:, 0] + hw, pts_arr[:, 1] + hh)
        ok_idx = np.flatnonzero(covers(sector_poly, rects))
        if len(ok_idx) == 0:
            res_tup = ()
        else:
            ok_rects = rects[ok_idx]
            ok_xy = pts_arr[ok_idx]
            inv_u = 1.0 / max(unit, 1e-9)
            d_bnd_mm = shapely.distance(ok_rects, geom_bnd) * inv_u
            d_sec_mm = shapely.distance(ok_rects, sec_bnd) * inv_u
            if best_band is not None:
                d_pole_mm = np.hypot(ok_xy[:, 0] - best_band[1].x, ok_xy[:, 1] - best_band[1].y) * inv_u
            else:
                d_pole_mm = np.zeros(len(ok_idx), dtype=np.float64)
            avoid_hit = shapely.intersects(soft_avoid, ok_rects) if has_avoid else np.zeros(len(ok_idx), dtype=bool)
            pen_bnd = 5.0 * np.maximum(0.0, 11.5 - d_bnd_mm) + 0.50 * np.maximum(0.0, d_bnd_mm - 26.0)
            pen_sec = 4.5 * np.maximum(0.0, 6.0 - d_sec_mm) - 0.30 * np.minimum(d_sec_mm, 18.0)
            pen_avoid = np.where(avoid_hit, 220.0, 0.0)
            score_arr = pen_bnd + pen_sec + 0.45 * d_pole_mm + pen_avoid
            order = np.argsort(score_arr, kind="stable")
            seen = set()
            ordered = []
            for pos in order:
                cx, cy = float(ok_xy[pos, 0]), float(ok_xy[pos, 1])
                k = (round(cx, 3), round(cy, 3))
                if k not in seen:
                    seen.add(k)
                    ordered.append((cx, cy))
                    if len(ordered) >= 48:
                        break
            res_tup = tuple(ordered)
    if len(_SECTOR_CAND_CACHE) > 2048:
        _SECTOR_CAND_CACHE.clear()
    _SECTOR_CAND_CACHE[cache_key] = (contact_geom, sector_poly, res_tup)
    return res_tup
