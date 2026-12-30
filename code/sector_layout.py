"""Exterior separator-sector partitioning and sector-confined label placement."""
import math
import shapely
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points, polylabel, polygonize, unary_union
from shapely.prepared import prep

from adjoining import line_parts
from rust_accel import buffer_cached

_SECTOR_CAND_CACHE = {}
_SECTOR_BAND_CACHE = {}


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
    nx_sum = ny_sum = l_sum = 0.0
    probe_d = max(0.02 * unit, 1e-4)
    for line in line_parts(contact_geom):
        coords = list(line.coords)
        for a, b in zip(coords, coords[1:]):
            seg_l = math.hypot(b[0] - a[0], b[1] - a[1])
            if seg_l <= 1e-9:
                continue
            mx, my = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
            tx, ty = (b[0] - a[0]) / seg_l, (b[1] - a[1]) / seg_l
            nx, ny = ty, -tx
            if polygon.covers(Point(mx + nx * probe_d, my + ny * probe_d)):
                nx, ny = -nx, -ny
            nx_sum += nx * seg_l
            ny_sum += ny * seg_l
            l_sum += seg_l
    if l_sum <= 1e-9:
        return (0.0, 0.0, 0.0)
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
    sector_prep = prep(sector_poly)
    candidates = []
    # Sample outward along the sector normal, plus gentle lateral shifts to fit oblique wedges
    for gap_mm in (10, 14, 18, 8, 22, 6, 26):
        dist = support + gap_mm * unit
        base_x, base_y = mid.x + nx * dist, mid.y + ny * dist
        for shift_mm in (0, 4, -4, 8, -8, 14, -14, 20, -20):
            cx = base_x + tx * shift_mm * unit
            cy = base_y + ty * shift_mm * unit
            rect = box(cx - width / 2.0, cy - height / 2.0, cx + width / 2.0, cy + height / 2.0)
            if sector_prep.covers(rect):
                score = abs(shift_mm) * 1.2 + abs(gap_mm - 12.0) * 0.6
                candidates.append((score, (cx, cy)))
    # Also probe along the eroded sector interior (handles skewed wedges like J6-J8!)
    eroded = sector_poly.buffer(-min(width, height) * 0.45)
    if not eroded.is_empty:
        parts = [eroded] if eroded.geom_type == 'Polygon' else [
            p for p in getattr(eroded, 'geoms', ()) if p.geom_type == 'Polygon' and p.area > 0]
        if parts:
            # Find closest point in eroded sector to the ideal outward point
            ideal = Point(mid.x + nx * (support + 12 * unit), mid.y + ny * (support + 12 * unit))
            for part in parts:
                pt = nearest_points(ideal, part)[1]
                for probe in (pt, part.representative_point()):
                    rect = box(probe.x - width / 2.0, probe.y - height / 2.0,
                               probe.x + width / 2.0, probe.y + height / 2.0)
                    if sector_prep.covers(rect):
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
        band_grid = {}
        if len(_SECTOR_BAND_CACHE) > 512:
            _SECTOR_BAND_CACHE.clear()
        _SECTOR_BAND_CACHE[band_key] = (contact_geom, sector_poly, (usable, soft_avoid, usable_clean, band_grid))

    min_inscribed = min(width, height) * 0.48
    best_band = None
    for inner_gap_mm in (11.5, 9.0, 6.0, 3.0):
        for r_out_mm in (38.0, 52.0, 72.0, 96.0):
            cell_key = (inner_gap_mm, r_out_mm)
            if cell_key in band_grid:
                cell_val = band_grid[cell_key]
            else:
                inner_excl = buffer_cached(geometry, round(inner_gap_mm * unit, 4), 6)
                outer_buf = buffer_cached(contact_geom, round(r_out_mm * unit, 4), 6)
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
            fallback_band = usable.difference(buffer_cached(geometry, round(2.5 * unit, 4), 6))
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

    sector_prep = prep(sector_poly)
    sec_bnd = sector_poly.boundary
    geom_bnd = geometry.boundary
    shapely.prepare(sec_bnd)
    shapely.prepare(geom_bnd)
    if not soft_avoid.is_empty:
        shapely.prepare(soft_avoid)

    scored = []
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

    pole_xy = (best_band[1].x, best_band[1].y) if best_band is not None else None
    hw, hh = width * 0.5, height * 0.5
    for cx, cy in raw_pts:
        rect = box(cx - hw, cy - hh, cx + hw, cy + hh)
        if not sector_prep.covers(rect):
            continue
        d_bnd_mm = rect.distance(geom_bnd) / max(unit, 1e-9)
        d_sec_mm = rect.distance(sec_bnd) / max(unit, 1e-9)
        d_pole_mm = math.hypot(cx - pole_xy[0], cy - pole_xy[1]) / max(unit, 1e-9) if pole_xy is not None else 0.0
        pen_bnd = 5.0 * max(0.0, 11.5 - d_bnd_mm) + 0.50 * max(0.0, d_bnd_mm - 26.0)
        pen_sec = 4.5 * max(0.0, 6.0 - d_sec_mm) - 0.30 * min(d_sec_mm, 18.0)
        pen_avoid = 220.0 if (not soft_avoid.is_empty and soft_avoid.intersects(rect)) else 0.0
        score = pen_bnd + pen_sec + 0.45 * d_pole_mm + pen_avoid
        scored.append((score, (cx, cy)))

    seen = set()
    ordered = []
    for _, xy in sorted(scored, key=lambda item: item[0]):
        k = (round(xy[0], 3), round(xy[1], 3))
        if k not in seen:
            seen.add(k)
            ordered.append(xy)
    res_tup = tuple(ordered[:48])
    if len(_SECTOR_CAND_CACHE) > 2048:
        _SECTOR_CAND_CACHE.clear()
    _SECTOR_CAND_CACHE[cache_key] = (contact_geom, sector_poly, res_tup)
    return res_tup
