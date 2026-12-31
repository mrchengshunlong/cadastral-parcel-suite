"""Conservative display geometry for cadastral neighbors; source shapes stay intact.

Measured shared separators take priority. Optional inferred display extensions
are explicitly flagged; near edges are not confirmed adjacency. All distances
use map units.
"""
from math import ceil, hypot, isfinite, atan2, cos, sin, radians
import math
import numpy as np
from shapely import covers, points, prepare
import shapely
from arc_length import ArcLengthIndex

from shapely.geometry import LineString, Point, Polygon, MultiPolygon
from shapely.ops import linemerge, nearest_points, unary_union, substring
from shapely.prepared import prep
from shapely.strtree import STRtree


class _RingProjector:
    """Exact STRtree + NumPy point-to-polyline projector (~60x+ faster than GEOS line_locate_point)."""

    __slots__ = ("ax", "ay", "dx", "dy", "l2", "lens", "cum", "vmap", "total", "seg_tree")

    def __init__(self, coords):
        xy = np.asarray(coords, dtype=np.float64)[:, :2]
        self.ax = xy[:-1, 0]
        self.ay = xy[:-1, 1]
        self.dx = np.diff(xy[:, 0])
        self.dy = np.diff(xy[:, 1])
        raw_l2 = self.dx * self.dx + self.dy * self.dy
        self.l2 = np.maximum(raw_l2, 1e-30)
        self.lens = np.sqrt(raw_l2)
        self.cum = np.concatenate(([0.0], np.cumsum(self.lens)))[:-1]
        self.total = float(self.cum[-1] + self.lens[-1]) if len(self.lens) else 0.0
        self.vmap = {}
        for i in range(len(self.cum)):
            k = (float(self.ax[i]), float(self.ay[i]))
            if k not in self.vmap:
                self.vmap[k] = float(self.cum[i])
        if len(self.lens):
            segs = np.stack((xy[:-1], xy[1:]), axis=1)
            self.seg_tree = STRtree(shapely.linestrings(segs))
        else:
            self.seg_tree = None

    def project_xy(self, pts_xy):
        n = len(pts_xy)
        stations = np.empty(n, dtype=np.float64)
        if n == 0 or self.seg_tree is None:
            return stations
        j = self.seg_tree.nearest(points(pts_xy))
        ax_j = self.ax[j]
        ay_j = self.ay[j]
        dx_j = self.dx[j]
        dy_j = self.dy[j]
        t = np.clip(((pts_xy[:, 0] - ax_j) * dx_j + (pts_xy[:, 1] - ay_j) * dy_j) / self.l2[j], 0.0, 1.0)
        stations[:] = self.cum[j] + t * self.lens[j]
        return stations

    def project_one(self, x, y):
        hit = self.vmap.get((x, y))
        if hit is not None:
            return hit
        return float(self.project_xy(np.array([[x, y]], dtype=np.float64))[0])


def _pt_seg_dist_sq_py(px, py, ax, ay, bx, by):
    dx = bx - ax
    dy = by - ay
    len2 = dx * dx + dy * dy
    if len2 <= 0.0:
        ex = px - ax
        ey = py - ay
        return ex * ex + ey * ey
    t = ((px - ax) * dx + (py - ay) * dy) / len2
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    ex = px - (ax + t * dx)
    ey = py - (ay + t * dy)
    return ex * ex + ey * ey


def _line_close_to_point_py(coords, px, py, gap_sq):
    for i in range(len(coords) - 1):
        a = coords[i]
        b = coords[i + 1]
        if _pt_seg_dist_sq_py(px, py, a[0], a[1], b[0], b[1]) < gap_sq:
            return True
    return False


def _seg_seg_dist_matrix_np(segs_a, segs_b):
    """Exact vectorized 2D segment-segment distance matrix: (M,2,2) x (N,2,2) -> (M,N)."""
    a0 = segs_a[:, 0, :][:, None, :]
    a1 = segs_a[:, 1, :][:, None, :]
    b0 = segs_b[:, 0, :][None, :, :]
    b1 = segs_b[:, 1, :][None, :, :]
    u = a1 - a0
    v = b1 - b0
    eps = 1e-12
    d1 = u[..., 0] * (b0[..., 1] - a0[..., 1]) - u[..., 1] * (b0[..., 0] - a0[..., 0])
    d2 = u[..., 0] * (b1[..., 1] - a0[..., 1]) - u[..., 1] * (b1[..., 0] - a0[..., 0])
    d3 = v[..., 0] * (a0[..., 1] - b0[..., 1]) - v[..., 1] * (a0[..., 0] - b0[..., 0])
    d4 = v[..., 0] * (a1[..., 1] - b0[..., 1]) - v[..., 1] * (a1[..., 0] - b0[..., 0])
    cross_hit = ((d1 > eps) & (d2 < -eps) | (d1 < -eps) & (d2 > eps)) & (
        (d3 > eps) & (d4 < -eps) | (d3 < -eps) & (d4 > eps)
    )
    uu = np.maximum(u[..., 0] * u[..., 0] + u[..., 1] * u[..., 1], 1e-30)
    vv = np.maximum(v[..., 0] * v[..., 0] + v[..., 1] * v[..., 1], 1e-30)

    def _pt_seg_d2(px, py, s0x, s0y, dx, dy, len2):
        t = np.clip(((px - s0x) * dx + (py - s0y) * dy) / len2, 0.0, 1.0)
        ex = px - (s0x + t * dx)
        ey = py - (s0y + t * dy)
        return ex * ex + ey * ey

    dd1 = _pt_seg_d2(a0[..., 0], a0[..., 1], b0[..., 0], b0[..., 1], v[..., 0], v[..., 1], vv)
    dd2 = _pt_seg_d2(a1[..., 0], a1[..., 1], b0[..., 0], b0[..., 1], v[..., 0], v[..., 1], vv)
    dd3 = _pt_seg_d2(b0[..., 0], b0[..., 1], a0[..., 0], a0[..., 1], u[..., 0], u[..., 1], uu)
    dd4 = _pt_seg_d2(b1[..., 0], b1[..., 1], a0[..., 0], a0[..., 1], u[..., 0], u[..., 1], uu)
    min_d2 = np.minimum(np.minimum(dd1, dd2), np.minimum(dd3, dd4))
    min_d2 = np.where(cross_hit, 0.0, min_d2)
    return np.sqrt(min_d2)


def _prune_pool_diverse(rays, anchor_xy, cap=96):
    """Keep top `cap` lowest-cost rays while preserving 2-degree angular diversity."""
    if len(rays) <= cap:
        return rays
    ax, ay = anchor_xy
    kept = []
    seen_buckets = set()
    overflow = []
    for cost_idx, ray in enumerate(rays):
        tx, ty = ray.coords[-1][0] - ax, ray.coords[-1][1] - ay
        bucket = (int(round(math.degrees(atan2(ty, tx)) / 2.0)), len(ray.coords) > 2)
        if bucket not in seen_buckets:
            seen_buckets.add(bucket)
            kept.append((cost_idx, ray))
            if len(kept) >= cap:
                break
        else:
            overflow.append((cost_idx, ray))
    if len(kept) < cap and overflow:
        kept.extend(overflow[: cap - len(kept)])
    kept.sort(key=lambda item: item[0])
    return [ray for _, ray in kept]


def _pool_dist_matrix(pa, pb):
    """Exact distance matrix using vectorized NumPy for 2/3-point polylines, else Shapely fallback."""
    na, nb = len(pa), len(pb)
    if na == 0 or nb == 0:
        return np.zeros((na, nb), dtype=np.float64)
    lens_a = [len(r.coords) for r in pa]
    lens_b = [len(r.coords) for r in pb]
    if max(lens_a) > 3 or max(lens_b) > 3:
        return shapely.distance(np.asarray(pa, dtype=object)[:, None], np.asarray(pb, dtype=object)[None, :])
    segs_a, owner_a = [], []
    for ia, r in enumerate(pa):
        cs = r.coords
        for k in range(len(cs) - 1):
            segs_a.append(((cs[k][0], cs[k][1]), (cs[k + 1][0], cs[k + 1][1])))
            owner_a.append(ia)
    segs_b, owner_b = [], []
    for ib, r in enumerate(pb):
        cs = r.coords
        for k in range(len(cs) - 1):
            segs_b.append(((cs[k][0], cs[k][1]), (cs[k + 1][0], cs[k + 1][1])))
            owner_b.append(ib)
    raw = _seg_seg_dist_matrix_np(np.asarray(segs_a, dtype=np.float64), np.asarray(segs_b, dtype=np.float64))
    if len(segs_a) == na and len(segs_b) == nb:
        return raw
    out = np.full((na, nb), np.inf, dtype=np.float64)
    oa = np.asarray(owner_a, dtype=np.int32)
    ob = np.asarray(owner_b, dtype=np.int32)
    for k_a in range(len(segs_a)):
        ia = int(oa[k_a])
        row = raw[k_a]
        for k_b in range(len(segs_b)):
            ib = int(ob[k_b])
            v = row[k_b]
            if v < out[ia, ib]:
                out[ia, ib] = v
    return out


def _lines(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type in ("LineString", "LinearRing"):
        return [LineString(geometry.coords)] if geometry.length > 0 else []
    if hasattr(geometry, "geoms"):
        return [line for part in geometry.geoms for line in _lines(part)]
    return []


def _merged_lines(geometry):
    lines = _lines(geometry)
    if not lines:
        return []
    merged = unary_union(lines)
    if merged.geom_type == "MultiLineString":
        merged = linemerge(merged)
    return _lines(merged)


def _owner(neighbor):
    # No guessed village/group parsing: callers can supply a normalized key.
    value = neighbor.get("owner_key")
    if value is None:
        value = neighbor.get("attributes", {}).get("QLRMC")
    return str(value).strip() if value is not None else ""


def _contact_points(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type == "Point":
        return [geometry]
    if geometry.geom_type in ("LineString", "LinearRing"):
        return [Point(geometry.coords[0]), Point(geometry.coords[-1])]
    return [p for part in getattr(geometry, "geoms", ()) for p in _contact_points(part)]


def _outgoing_directions(geometry, anchor, shells, outer_boundary, tolerance):
    directions = []
    epsilon = max(2 * tolerance, 1e-8)
    for ring in _lines(geometry.boundary):
        coordinates = list(ring.coords)
        for p, q in zip(coordinates, coordinates[1:]):
            if LineString([p, q]).distance(anchor) > epsilon:
                continue
            for end in (p, q):
                dx, dy = end[0] - anchor.x, end[1] - anchor.y
                distance = hypot(dx, dy)
                if distance <= epsilon:
                    continue
                ux, uy = dx / distance, dy / distance
                probe_length = min(distance / 2, max(0.1, tolerance * 10))
                probe = Point(anchor.x + ux * probe_length, anchor.y + uy * probe_length)
                if not shells.covers(probe) and outer_boundary.distance(probe) > tolerance / 2:
                    directions.append((ux, uy, distance))
    return directions


def _unique_directions(directions):
    """Collapse repeated collinear source segments, not different branches."""
    unique = []
    for direction in sorted(directions, key=lambda item: -item[2]):
        if all(direction[0] * other[0] + direction[1] * other[1] < 0.9998476951563913
               for other in unique):  # one-degree numerical/source-fragment grouping
            unique.append(direction)
    return unique


def _gap_sector_supported(line, anchor, u, v, dx, dy, oids, buffered, tolerance):
    """Confirm known sectors on each source ray and an uncovered sector between.

    This verifies geometry supporting a display bisector, not a measured common
    edge: ownership immediately beside the bisector is deliberately unknown.
    """
    for fraction in (0.2, 0.5, 0.8):
        distance = line.length * fraction
        center = line.interpolate(fraction, normalized=True)
        if any(polygon.covers(center) for _, polygon in buffered):
            return False
        for direction, expected_oid in zip((u, v), oids):
            nx, ny = -direction[1], direction[0]
            if nx * dx + ny * dy > 0:
                nx, ny = -nx, -ny  # away from the uncovered intervening sector
            offset = max(3 * tolerance, min(0.5, distance * 0.03))
            probe = Point(anchor.x + direction[0] * distance + nx * offset,
                          anchor.y + direction[1] * distance + ny * offset)
            if [oid for oid, polygon in buffered if polygon.covers(probe)] != [expected_oid]:
                return False
    return True


def _ownership_junctions(result, rings, neighbors, confirmed, shells, outer_band,
                         width, tolerance, enabled, same_owner, step, gap_limit, length):
    """Infer stable cyclic ownership transitions, never ownership of ambiguous samples."""
    active = [n for n in neighbors if n["oid"] in confirmed]
    if len(active) < 2:
        return
    by_oid = {n["oid"]: n for n in active}
    buffered = [(n["oid"], n["geometry"].buffer(tolerance)) for n in active]
    for _, polygon in buffered:
        prepare(polygon)
    for part, ring_index, role, ring in rings:
        if role != "exterior":
            continue
        count = max(4, int(ceil(ring.length / step)))
        stride = ring.length / count
        owners = []
        ambiguous = 0
        arc = ArcLengthIndex(ring.coords)
        # Bound temporary memory even for very long parcel boundaries.
        for start in range(0, count, 4096):
            samples = points(arc.interpolate((np.arange(start, min(start + 4096, count)) + 0.5) * stride))
            hits = np.zeros(len(samples), dtype=np.int32)
            unique = [None] * len(samples)
            for oid, polygon in buffered:
                mask = covers(polygon, samples)
                hits += mask
                for index in np.flatnonzero(mask):
                    unique[index] = oid
            owners.extend(oid if hit == 1 else None for oid, hit in zip(unique, hits))
            ambiguous += int(np.count_nonzero(hits > 1))
        if ambiguous:
            result["diagnostics"].append({"kind": "ambiguous_ownership_samples",
                "part": part, "ring": ring_index, "sample_count": ambiguous,
                "sample_step": stride})
        # Stable runs must occupy at least two requested sample steps. Tiny
        # precision fragments cannot create village/group junctions.
        runs = []
        for index, owner in enumerate(owners):
            if not runs or runs[-1]["oid"] != owner:
                runs.append({"oid": owner, "start": index, "end": index})
            else:
                runs[-1]["end"] = index
        if len(runs) > 1 and runs[0]["oid"] == runs[-1]["oid"]:
            runs[0]["start"] = runs[-1]["start"] - count
            runs.pop()
        stable = [r for r in runs if r["oid"] is not None and
                  (r["end"] - r["start"] + 1) * stride >= 2 * step - 1e-9]
        if len(stable) < 2:
            continue
        coordinates = list(ring.coords)[:-1]
        ring_proj = _RingProjector(ring.coords)
        vert_stations = ring_proj.project_xy(np.asarray(coordinates, dtype=np.float64)[:, :2]) if coordinates else np.empty(0, dtype=np.float64)
        ring_inter_cache = {}
        prepare(ring)
        for position, left in enumerate(stable):
            right = stable[(position + 1) % len(stable)]
            if left["oid"] == right["oid"]:
                continue
            lo = (left["end"] + 0.5) * stride
            hi = (right["start"] + 0.5) * stride
            while hi <= lo:
                hi += ring.length
            oids = [left["oid"], right["oid"]]
            if hi - lo > gap_limit + 1e-9:
                result["diagnostics"].append({"kind": "ownership_transition_gap",
                    "neighbor_oids": oids, "gap_along_ring": hi - lo,
                    "part": part, "ring": ring_index})
                continue
            a, b = by_oid[oids[0]], by_oid[oids[1]]
            ring_len = ring.length
            supported = []
            # Fast station filtering on precomputed exterior vertices (O(N) NumPy mask, zero GEOS project)
            if len(vert_stations):
                d_v = vert_stations.copy()
                wrap_m = d_v < lo - 1e-9
                while np.any(wrap_m):
                    d_v[wrap_m] += ring_len
                    wrap_m = d_v < lo - 1e-9
                in_win = np.flatnonzero(d_v <= hi + 1e-9)
                for idx_v in in_win:
                    pt_v = Point(coordinates[int(idx_v)])
                    supports = [pt_v.distance(n["geometry"].boundary) for n in (a, b)]
                    if max(supports) <= max(2 * tolerance, 1e-8):
                        supported.append((max(supports), abs(float(d_v[int(idx_v)]) - (lo + hi) / 2),
                                          False, pt_v, int(idx_v), supports))
            for neighbor in (a, b):
                noid = neighbor["oid"]
                c_pts = ring_inter_cache.get(noid)
                if c_pts is None:
                    c_pts = _contact_points(ring.intersection(neighbor["geometry"].boundary))
                    ring_inter_cache[noid] = c_pts
                for point in c_pts:
                    distance = ring_proj.project_one(float(point.x), float(point.y))
                    while distance < lo - 1e-9:
                        distance += ring_len
                    if distance > hi + 1e-9:
                        continue
                    supports = [point.distance(n["geometry"].boundary) for n in (a, b)]
                    if max(supports) <= max(2 * tolerance, 1e-8):
                        supported.append((max(supports), abs(distance - (lo + hi) / 2),
                                          True, point, None, supports))
            if not supported:
                result["diagnostics"].append({"kind": "unsupported_junction",
                    "neighbor_oids": oids, "part": part, "ring": ring_index})
                continue
            _, _, _, anchor, vertex_index, supports = min(supported, key=lambda x: x[:3])
            junction = {"part": part, "ring": ring_index,
                "neighbor_oids": oids, "anchor": (anchor.x, anchor.y),
                "source_vertex_index": vertex_index, "kind": "ownership_transition",
                "support_distances_m": supports,
                "method": "stable_unique_boundary_ownership_change",
                "engineering_parameters": {"sample_step": step,
                    "minimum_run_length": 2 * step, "junction_gap_limit": gap_limit,
                    "adjacency_tolerance": tolerance}}
            result["junctions"].append(junction)
            if not enabled or (same_owner and _owner(a) and _owner(a) == _owner(b)):
                continue
            if any(set(record["neighbor_oids"]) == set(oids) and
                   Point(record["anchor"]).distance(anchor) <= gap_limit
                   for record in result["separators"]):
                continue
            options_a = _outgoing_directions(a["geometry"], anchor, shells,
                                             shells.boundary, tolerance)
            options_b = _outgoing_directions(b["geometry"], anchor, shells,
                                             shells.boundary, tolerance)
            options = [(u[0] * v[0] + u[1] * v[1], u, v)
                       for u in options_a for v in options_b]
            gap_bisector = False
            if options and max(x[0] for x in options) >= 0.8660254037844386:
                cosine, u, v = max(options, key=lambda x: x[0])
            else:
                unique_a, unique_b = _unique_directions(options_a), _unique_directions(options_b)
                if len(unique_a) == len(unique_b) == 1:
                    u, v = unique_a[0], unique_b[0]
                    cosine = u[0] * v[0] + u[1] * v[1]
                    gap_bisector = cosine > -0.8660254037844386  # less than 150 degrees
            if not options or (not gap_bisector and max(x[0] for x in options) < 0.8660254037844386):
                result["diagnostics"].append({"kind": "junction_direction_unclear",
                    "neighbor_oids": oids, "anchor": junction["anchor"]})
                continue
            dx, dy = u[0] + v[0], u[1] + v[1]
            magnitude = hypot(dx, dy)
            dx, dy = dx / magnitude, dy / magnitude
            extent = min(length or width, u[2], v[2])
            ray = LineString([junction["anchor"],
                              (anchor.x + dx * extent, anchor.y + dy * extent)])
            pieces = [line for line in _lines(ray.intersection(outer_band))
                      if line.distance(anchor) <= max(tolerance, 1e-8)]
            if not pieces:
                continue
            line = max(pieces, key=lambda item: item.length)
            offset = max(2 * tolerance, min(0.5, line.length * 0.01))
            sides_supported = True
            for fraction in (() if gap_bisector else (0.2, 0.5, 0.8)):
                center = line.interpolate(fraction, normalized=True)
                sides = [Point(center.x + sign * -dy * offset,
                               center.y + sign * dx * offset) for sign in (-1, 1)]
                hits = [[oid for oid, polygon in buffered if polygon.covers(point)]
                        for point in sides]
                if not (all(len(hit) == 1 for hit in hits) and
                        {hit[0] for hit in hits} == set(oids)):
                    sides_supported = False
                    break
            if gap_bisector:
                sides_supported = _gap_sector_supported(line, anchor, u, v, dx, dy,
                                                        oids, buffered, tolerance)
            unrelated = any(n["oid"] not in oids and
                            line.intersection(n["geometry"]).length > max(tolerance, 1e-8)
                            for n in neighbors)
            collision = any(line.crosses(item["geometry"]) or
                            line.intersection(item["geometry"]).length > max(tolerance, 1e-8)
                            for item in result["separators"])
            if not sides_supported or unrelated or collision:
                result["diagnostics"].append({"kind": "unsupported_schematic_branch",
                    "neighbor_oids": oids, "anchor": junction["anchor"]})
                continue
            result["separators"].append({"geometry": line, "neighbor_oids": oids,
                "kind": "schematic_extension", "anchor": junction["anchor"],
                "source_anchor": junction["anchor"], "anchor_gap_m": max(supports),
                "non_measurement_boundary": True,
                "inference": ("bisector_across_source_supported_uncovered_sector" if gap_bisector
                              else "mean_of_two_supported_original_outgoing_directions"),
                "original_neighbor_gap_m": a["geometry"].distance(b["geometry"]),
                "direction_cosine": cosine, "two_sided_ownership_checked": not gap_bisector,
                "neighbor_sector_ownership_checked": gap_bisector,
                "uncovered_sector_checked": gap_bisector,
                "legal_owner_inferred": False,
                "engineering_parameters": dict(junction["engineering_parameters"],
                    requested_length=length or width,
                    maximum_direction_difference_deg=150 if gap_bisector else 30)})


def _polygon_parts(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type == "Polygon":
        return [geometry]
    return [polygon for part in getattr(geometry, "geoms", ()) for polygon in _polygon_parts(part)]


def _uncovered_context(result, rings, neighbors, parts, outer_band, frame, tolerance, band_width):
    """User-requested display fallback; never infer a legal state-land owner."""
    conflict_oids = {c["oid"] for c in result["contacts"] if c["relation"] == "overlap_conflict"}
    provided = unary_union([n["geometry"] for n in neighbors if n["oid"] not in conflict_oids])
    main_geometry = unary_union(parts)
    by_oid = {n["oid"]: n for n in neighbors}
    epsilon = max(tolerance ** 2, 1e-12)
    for part_index, ring_index, role, ring in rings:
        confirmed = {c["oid"] for c in result["contacts"] if c.get("confirmed")
                     and c["part"] == part_index and c["ring"] == ring_index}
        coverage = unary_union([by_oid[oid]["geometry"] for oid in confirmed])
        expanded = coverage.buffer(tolerance) if tolerance else coverage
        unknown_arcs = [arc for arc in _merged_lines(ring.difference(expanded))
                        if arc.length > max(2 * tolerance, 1e-8)]
        if not unknown_arcs:
            continue
        source_oids = [n["oid"] for n in neighbors
                       if n["geometry"].distance(ring) <= tolerance]
        common = {"oid": None, "part": part_index, "ring": ring_index,
                  "ringrole": role, "relation": "uncovered_boundary_display_fallback",
                  "display_name": "国有土地", "inferred_name": True,
                  "legal_owner_inferred": False, "source_oids_near_ring": source_oids,
                  "name_source": "explicit_user_display_rule_no_confirmed_neighbor"}
        for arc in unknown_arcs:
            anchor = arc.interpolate(0.5, normalized=True)
            result["uncovered_arcs"].append(dict(common, geometry=arc,
                contact_geometry=arc, contact_length=arc.length, anchor=(anchor.x, anchor.y)))
        if role == "hole":
            mask = (Polygon(parts[part_index].interiors[ring_index - 1]).difference(coverage)
                    .difference(main_geometry).intersection(frame))
        else:
            # Do not place a display fallback over an unrelated, supplied parcel.
            mask = outer_band.difference(provided)
        # One request per disconnected uncovered arc, even when the outside
        # mask connects around several differently named neighbors.
        for arc in unknown_arcs:
            # A large buffer of a closed, concave LineString can retain false
            # inward holes in GEOS. Form a genuine ring band from its polygon.
            if arc.is_ring:
                ring_polygon=Polygon(arc)
                band=ring_polygon.buffer(band_width).difference(ring_polygon.buffer(-band_width))
            else:
                band=arc.buffer(band_width)
            region = mask.intersection(band)
            if region.is_empty or region.area <= epsilon:
                region = band.difference(main_geometry).intersection(frame)
            if region.is_empty or region.area <= epsilon:
                continue
            anchor = region.representative_point()
            result["uncovered_regions"].append(dict(common, geometry=region,
                contact_geometry=arc, contact_length=arc.length,
                anchor=(anchor.x, anchor.y)))
        result["diagnostics"].append({"kind": "uncovered_boundary_display_fallback",
            "part": part_index, "ring": ring_index, "ringrole": role,
            "uncovered_length": sum(arc.length for arc in unknown_arcs),
            "display_name": "国有土地", "inferred_name": True,
            "legal_owner_inferred": False})


def _continuous_source_contacts(ring, raw_contacts, lookup, tolerance, part):
    """Bridge precision fragments without dilating genuine contact endpoints."""
    supported_junctions=[]
    items=list(raw_contacts)
    tol_eff = max(tolerance, 1e-7)
    ring_bounds = ring.bounds
    rx0, ry0, rx1, ry1 = ring_bounds[0] - tol_eff, ring_bounds[1] - tol_eff, ring_bounds[2] + tol_eff, ring_bounds[3] + tol_eff
    prepare(ring)
    bnd_map = {}
    bnd_coords = {}
    for oid in items:
        b = lookup[oid]['geometry'].boundary
        prepare(b)
        bnd_map[oid] = b
        coords_list = []
        for line in _lines(b):
            for xy in line.coords:
                if rx0 <= xy[0] <= rx1 and ry0 <= xy[1] <= ry1:
                    coords_list.append(xy)
        bnd_coords[oid] = coords_list

    for i,oid in enumerate(items):
        first = bnd_map[oid]
        fx0, fy0, fx1, fy1 = first.bounds
        for other in items[i+1:]:
            second = bnd_map[other]
            sx0, sy0, sx1, sy1 = second.bounds
            if fx1 + tol_eff < sx0 or sx1 + tol_eff < fx0 or fy1 + tol_eff < sy0 or sy1 + tol_eff < fy0:
                continue
            common=first.intersection(second)
            candidates=[]
            for branch in _merged_lines(common):
                if branch.is_ring:continue
                candidates.extend((branch.coords[0],branch.coords[-1]))
            # A vertex can split a shared straight edge in only one source
            # polygon. Exact GEOS intersections then end at a later vertex.
            ix0, iy0 = max(fx0, sx0) - tol_eff, max(fy0, sy0) - tol_eff
            ix1, iy1 = min(fx1, sx1) + tol_eff, min(fy1, sy1) + tol_eff
            for xy in bnd_coords[oid]:
                if ix0 <= xy[0] <= ix1 and iy0 <= xy[1] <= iy1:
                    candidates.append(xy)
            for xy in bnd_coords[other]:
                if ix0 <= xy[0] <= ix1 and iy0 <= xy[1] <= iy1:
                    candidates.append(xy)
            if not candidates:
                continue
            cand_pts = points(candidates)
            keep = shapely.dwithin(ring, cand_pts, tol_eff)
            if not np.any(keep):
                continue
            keep &= shapely.dwithin(first, cand_pts, tol_eff)
            if not np.any(keep):
                continue
            keep &= shapely.dwithin(second, cand_pts, tol_eff)
            for idx in np.flatnonzero(keep):
                xy = candidates[idx]
                source = cand_pts[idx]
                distances=[ring.distance(source),first.distance(source),second.distance(source)]
                if max(distances)>tol_eff:continue
                point=ring.interpolate(ring.project(source))
                if any(set(j['neighbor_oids'])=={oid,other} and
                       point.distance(Point(j['anchor']))<1e-7 for j in supported_junctions):continue
                supported_junctions.append({'part':part,'ring':0,'anchor':tuple(point.coords[0]),
                    'neighbor_oids':[oid,other],'support_distances_m':distances,
                    'source_anchor_before_projection':xy,'source_ring_projection_distance_m':distances[0],
                    'method':'three_source_boundaries_supported_at_original_vertex_with_existing_tolerance'})
    contacts={}
    for oid,raw in raw_contacts.items():
        support=ring.intersection(lookup[oid]['geometry'].buffer(tolerance)) if tolerance else raw
        proofs=_contact_points(raw)+[Point(j['anchor']) for j in supported_junctions if oid in j['neighbor_oids']]
        # Almost coincident source edges can share only scattered exact pieces.
        # Their original vertices prove the terminal contact too; buffer-created
        # endpoints cannot, because acute angles amplify the along-edge shift.
        cand_xy = bnd_coords.get(oid, ())
        if cand_xy:
            cand_pts = points(cand_xy)
            near_mask = shapely.dwithin(ring, cand_pts, tol_eff)
            for idx in np.flatnonzero(near_mask):
                point = cand_pts[idx]
                if ring.distance(point) <= tol_eff:
                    proofs.append(ring.interpolate(ring.project(point)))
        pieces=[]
        for line in _merged_lines(support):
            if line.is_ring:
                pieces.append(line)
                continue
            stations=[line.project(point) for point in proofs if line.distance(point)<1e-7]
            if stations and max(stations)-min(stations)>1e-7:
                pieces.append(substring(line,min(stations),max(stations)))
        expanded=unary_union(pieces)
        # Precision continuity must not bridge over a different parcel's
        # actual shared edge, even when that real parcel is very narrow.
        others=unary_union([other for key,other in raw_contacts.items() if key!=oid])
        contacts[oid]=expanded.difference(others.difference(raw))
    return contacts,supported_junctions


def _consistent_separator_assignment(component,counts,graph,compatible,budget):
    """Maintain arc consistency during the bounded difficult-component retry."""
    from collections import deque
    def propagate(domains,arcs):
        queue=deque(arcs)
        while queue:
            first,second=queue.popleft()
            supported=compatible(first,second)[np.ix_(domains[first],domains[second])].any(axis=1)
            if np.all(supported):continue
            domains[first]=domains[first][supported]
            if not len(domains[first]):return False
            queue.extend((other,first) for other in sorted(graph[first]&domains.keys()) if other!=second)
        return True
    def solve(domains):
        budget[0]-=1
        if budget[0]<0:return None
        undecided=[key for key,values in domains.items() if len(values)>1]
        if not undecided:return {key:int(values[0]) for key,values in domains.items()}
        key=min(undecided,key=lambda key:(len(domains[key]),-len(graph[key]),key))
        choices=domains[key];weakest=np.ones(len(choices));total=np.zeros(len(choices))
        for other in sorted(graph[key]&domains.keys()):
            ratio=compatible(key,other)[np.ix_(choices,domains[other])].mean(axis=1)
            weakest=np.minimum(weakest,ratio);total+=ratio
        for at in np.lexsort((choices,-total,-weakest)):
            trial=dict(domains);trial[key]=choices[at:at+1]
            if not propagate(trial,[(other,key) for other in sorted(graph[key]&domains.keys())]):continue
            found=solve(trial)
            if found is not None:return found
        return None
    domains={key:np.arange(counts[key]) for key in sorted(component)}
    if any(not len(values) for values in domains.values()):return None
    if not propagate(domains,[(first,second) for first in domains for second in sorted(graph[first]&domains.keys())]):return None
    return solve(domains)


def complete_boundary_transitions(result, main, neighbors, frame, stub_length, tolerance=.01, display_obstacles=(),
                                  minimum_stub_length=None,soft_label_regions=(),soft_clearance=0.,separator_overrides=None):
    """Require an independent outward divider at every exterior ownership change.

    Uncovered arcs participate as display state-land sectors. Both ends of a
    measured branch can be junctions; each gets its own display stub. Display
    directions may move around reserved J text without editing source shapes.
    """
    parts=[main] if main.geom_type=='Polygon' else list(main.geoms)
    shells=unary_union([Polygon(p.exterior) for p in parts])
    lookup={n['oid']:n for n in neighbors}
    epsilon=max(2*tolerance,1e-6)
    records=[]
    continuous_contacts=[]
    for part,polygon in enumerate(parts):
        ring=LineString(polygon.exterior.coords)
        ring_proj=_RingProjector(ring.coords)
        ring_len=ring.length
        source_vertices=[Point(xy) for xy in polygon.exterior.coords[:-1]]
        vertex_tree=STRtree(source_vertices)
        contacts={}
        for contact in result['contacts']:
            if (contact.get('confirmed') and contact['part']==part and contact['ring']==0
                    and contact['relation']=='shared_edge'):
                contacts.setdefault(contact['oid'],[]).append(contact['contact_geometry'])
        raw_contacts={oid:unary_union(lines) for oid,lines in contacts.items()}
        contacts,supported_junctions=_continuous_source_contacts(ring,raw_contacts,lookup,tolerance,part)
        if supported_junctions:
            result['diagnostics'].append({'kind':'precision_contact_support_vertices','part':part,
                'count':len(supported_junctions),'junctions_inferred':False})
        continuous_contacts += [{'oid':oid,'part':part,'ring':0,'contact_geometry':contact,
            'method':'precision_fragments_joined_between_source_proven_endpoints'}
            for oid,contact in contacts.items()]
        anchors=[]
        for contact in contacts.values():
            for line in _merged_lines(contact):
                if line.is_ring:continue
                for xy in (line.coords[0],line.coords[-1]):
                    point=ring.interpolate(ring_proj.project_one(float(xy[0]),float(xy[1])))
                    vertex=source_vertices[int(vertex_tree.nearest(point))]
                    # Prefer an unchanged source vertex over a sub-centimetre
                    # overlay endpoint representing the same physical corner.
                    if vertex.distance(point)<=tolerance:point=vertex
                    duplicate=False
                    for old in anchors:
                        distance=point.distance(old)
                        if distance<1e-7:duplicate=True;break
                        if distance>epsilon:continue
                        old_vertex=source_vertices[int(vertex_tree.nearest(old))]
                        if vertex.distance(point)<1e-7 and old_vertex.distance(old)<1e-7:continue
                        at=ring_proj.project_one(float(old.x),float(old.y))
                        delta=(ring_proj.project_one(float(point.x),float(point.y))-at+ring_len/2)%ring_len-ring_len/2
                        middle=ring.interpolate((at+delta/2)%ring_len)
                        # Overlay endpoints may leave a microscopic overlap as
                        # well as a gap. Preserve a genuinely short contact
                        # whose two ends lie between these roots, rather than
                        # mistaking a long neighbor's overlap for a third strip.
                        short_contact=any(piece.length<=abs(delta)+2e-7 and
                            piece.distance(middle)<1e-7 and all(
                                min(abs(ring_proj.project_one(float(xy[0]),float(xy[1]))-at),
                                    ring_len-abs(ring_proj.project_one(float(xy[0]),float(xy[1]))-at))<=abs(delta)+1e-7
                                for xy in (piece.coords[0],piece.coords[-1]))
                            for raw in raw_contacts.values() for piece in _merged_lines(raw))
                        if not short_contact:
                            duplicate=True;break
                    if not duplicate:anchors.append(point)
        anchor_stations=[ring_proj.project_one(float(p.x),float(p.y)) for p in anchors]
        for a_idx,anchor in enumerate(anchors):
            station=anchor_stations[a_idx]
            probe=max(4*tolerance,.04)
            distances=[min(abs(station-anchor_stations[j]),ring_len-abs(station-anchor_stations[j]))
                       for j in range(len(anchors)) if j!=a_idx]
            if distances:probe=min(probe,min(distances)/3)
            def owner_at(distance):
                point=ring.interpolate(distance%ring.length)
                hits=[oid for oid,contact in contacts.items() if contact.distance(point)<=max(min(tolerance/4,probe/4),1e-7)]
                return hits[0] if len(hits)==1 else None
            before,after=owner_at(station-probe),owner_at(station+probe)
            if before==after:continue
            oids=[oid for oid in (before,after) if oid is not None]
            if len(oids)==2 and _owner(lookup[oids[0]]) and _owner(lookup[oids[0]])==_owner(lookup[oids[1]]):continue
            record={'part':part,'ring':0,'anchor':tuple(anchor.coords[0]),
                    'neighbor_oids':[before,after],'includes_uncovered_sector':None in (before,after)}
            existing=[s for s in result['separators'] if s['geometry'].distance(anchor)<=epsilon
                      and set(oids).issubset(set(s['neighbor_oids']))]
            if existing:
                source=min(existing,key=lambda s:s['geometry'].distance(anchor))
                if source.get('transition_required') and source['geometry'].distance(anchor)>1e-7:
                    coords=list(source['geometry'].coords)
                    if anchor.distance(Point(coords[0]))<=epsilon:coords.insert(0,record['anchor'])
                    elif anchor.distance(Point(coords[-1]))<=epsilon:coords.append(record['anchor'])
                    source['geometry']=LineString(coords)
                source.setdefault('protected_anchors',[source.get('source_anchor',source['anchor'])])
                if not any(anchor.distance(Point(p))<=epsilon for p in source['protected_anchors']):
                    source['protected_anchors'].append(record['anchor'])
                record['status']='existing_source_branch_protected'
                records.append(record)
                continue
            source=lookup[oids[0]]['geometry'].boundary
            if len(oids)==2:
                other=lookup[oids[1]]['geometry'].boundary
                exact=source.intersection(other)
                if exact.is_empty or exact.distance(anchor)>epsilon:
                    source=unary_union([source.intersection(other.buffer(tolerance)),
                                        other.intersection(source.buffer(tolerance))])
                else:source=exact
            def outgoing(source):
                options=[]
                for line in _merged_lines(source.difference(shells).intersection(frame)):
                    if line.distance(anchor)>epsilon:continue
                    # Split at the proven station; an overlay may join both arms.
                    station=line.project(anchor)
                    for piece in (substring(line,station,line.length),substring(line,station,0)):
                        if piece.geom_type!='LineString' or piece.length<=epsilon:continue
                        branch=LineString([record['anchor'],*piece.coords])
                        probes=[branch.interpolate(min(distance,branch.length/2))
                                for distance in (.1,1,stub_length/4)]
                        if all(shells.covers(probe) or shells.boundary.distance(probe)<=tolerance/2
                               for probe in probes):continue
                        options.append(substring(branch,0,min(stub_length,branch.length)))
                return options
            options=outgoing(source)
            if not options and len(oids)==2:
                # At a four-parcel junction the two neighbors adjoining main
                # may meet only at a point. Their actual outgoing arms instead
                # bound a third incident parcel; use those measured arms.
                incident=[n for n in neighbors if n['geometry'].boundary.distance(anchor)<=epsilon]
                branches=[]
                support=[]
                for i,first in enumerate(incident):
                    for second in incident[i+1:]:
                        if not set(oids)&{first['oid'],second['oid']}:continue
                        common=first['geometry'].boundary.intersection(second['geometry'].boundary)
                        choices=outgoing(common)
                        if choices:
                            branches.extend(choices);support.append([first['oid'],second['oid']])
                if len(incident)>=3 and branches:
                    options=branches
                    record['incident_source_pairs']=support
            if not options:
                blocked_evidence=any(d.get('kind') in ('junction_direction_unclear','unsupported_schematic_branch')
                    and 'anchor' in d and anchor.distance(Point(d['anchor']))<=epsilon
                    for d in result.get('diagnostics',[]))
                if blocked_evidence:
                    record['status']='unresolved_no_source_outgoing_branch'
                    records.append(record)
                    continue
                # Confirmed contact arcs prove the ownership change even when
                # the two neighbors have no exact common outgoing segment.
                # This is a display stub, never a measured property boundary.
                at=ring.project(anchor)
                delta=min(.5,ring.length/1000)
                a,b=ring.interpolate((at-delta)%ring.length),ring.interpolate((at+delta)%ring.length)
                dx,dy=a.y-b.y,b.x-a.x
                norm=hypot(dx,dy)
                if norm:
                    dx,dy=dx/norm,dy/norm
                    if shells.covers(Point(anchor.x+dx*.1,anchor.y+dy*.1)):dx,dy=-dx,-dy
                    options=[LineString([record['anchor'],(anchor.x+dx*stub_length,anchor.y+dy*stub_length)])]
                else:
                    record['status']='unresolved_no_source_outgoing_branch'
                    records.append(record)
                    continue
            branch=max(options,key=lambda line:line.length)
            result['separators'].append({'geometry':branch,'kind':'shared_separator',
                'neighbor_oids':[before,after],'anchor':record['anchor'],'source_anchor':record['anchor'],
                'protected_anchors':[record['anchor']],'anchor_gap_m':0.,
                'transition_required':True,'source_neighbor_oids':oids,
                'includes_uncovered_sector':record['includes_uncovered_sector'],
                'method':'actual_neighbor_outgoing_boundary_at_contact_endpoint'})
            record['status']='added_actual_source_branch'
            records.append(record)
    # A displayed divider belongs to ONE junction. A raw neighbor boundary
    # may connect two junctions; never carry that return path into the map.
    originals=list(result['separators'])
    independent=[]
    pools,source_by_record,bend_factories={},{},{}
    core=shells.buffer(-max(tolerance/5,1e-7))
    core_check=prep(core)
    from rust_accel import HAS_RUST as _HAS_RUST, get_rust_geom as _get_rust_geom
    core_rg=_get_rust_geom(core) if (_HAS_RUST and not core.is_empty) else None
    frame_check=prep(frame)
    outer_boundary=shells.boundary
    neighbor_tree=STRtree([n['geometry'] for n in neighbors])
    display_tree=STRtree(display_obstacles)
    has_display_obs=bool(display_obstacles)
    part_rings=[LineString(p.exterior.coords) for p in parts]
    part_projs=[_RingProjector(r.coords) for r in part_rings]
    all_roots_pts=[Point(rec['anchor']) for rec in records]
    unit_approx=stub_length/12.0
    probe_sizes=np.asarray([len(group) for group in soft_label_regions])
    probe_groups=np.asarray([i for i,group in enumerate(soft_label_regions) for _ in group],dtype=int)
    probe_tree=STRtree([rectangle for group in soft_label_regions for rectangle in group])
    for index,record in enumerate(records):
        if record['status'].startswith('unresolved'):continue
        anchor=all_roots_pts[index]
        ax,ay=float(record['anchor'][0]),float(record['anchor'][1])
        oids={oid for oid in record['neighbor_oids'] if oid is not None}
        sources=[s for s in originals if oids.issubset(set(s['neighbor_oids']))
                 and s['geometry'].distance(anchor)<=epsilon]
        source=min(sources,key=lambda s:s['geometry'].distance(anchor))
        line=source['geometry']
        station=line.project(anchor)
        branches=[substring(line,station,line.length),substring(line,station,0)]
        branches=[b for b in branches if b.geom_type=='LineString' and b.length>epsilon]
        if not branches:
            record['status']='unresolved_no_source_outgoing_branch'
            continue
        branch=max(branches,key=lambda b:b.length)
        if anchor.distance(Point(branch.coords[0]))>1e-7:
            # A measured arm can begin at the tolerated overlay projection.
            # The DISPLAY copy must still start at the exact retained J root.
            branch=LineString([record['anchor'],*branch.coords])
        at=branch.interpolate(min(branch.length*.45,stub_length/4))
        preferred=atan2(at.y-ay,at.x-ax)
        # Compute local outward normal on the exterior ring to prevent red-hugging rays.
        out_normal_angle=preferred
        p_idx=record.get('part')
        if p_idx is not None and p_idx<len(part_rings):
            host_ring=part_rings[p_idx]
            st=part_projs[p_idx].project_one(ax,ay)
            best_normal=None
            for scale_f in (.25,.6,1.0):
                delta=min(max(stub_length*scale_f,epsilon*5),host_ring.length/12)
                p1=host_ring.interpolate((st-delta)%host_ring.length)
                p2=host_ring.interpolate((st+delta)%host_ring.length)
                tx,ty=p2.x-p1.x,p2.y-p1.y
                tlen=hypot(tx,ty)
                if tlen<=1e-9:continue
                nx,ny=ty/tlen,-tx/tlen
                probe_d=min(max(epsilon*4,stub_length*.05),stub_length*.25)
                if shells.covers(Point(ax+nx*probe_d,ay+ny*probe_d)):
                    nx,ny=-nx,-ny
                if not shells.covers(Point(ax+nx*probe_d,ay+ny*probe_d)):
                    best_normal=atan2(ny,nx)
                    break
            if best_normal is not None:
                out_normal_angle=best_normal
        def _ang_diff_deg(a,b):
            d=(a-b+3.141592653589793)%(2*3.141592653589793)-3.141592653589793
            return abs(d)*57.29577951308232
        def _signed_ang_diff(a,b):
            return (a-b+3.141592653589793)%(2*3.141592653589793)-3.141592653589793
        # Target direction: honor source branch when comfortably outward (<=20 deg from normal),
        # otherwise pull smoothly toward local outward normal so separators never hug the red edge.
        raw_signed=_signed_ang_diff(preferred,out_normal_angle)
        raw_dev_deg=abs(raw_signed)*57.29577951308232
        if raw_dev_deg<=20.0:
            target_angle=preferred
        elif raw_dev_deg<=85.0:
            sign=1.0 if raw_signed>=0 else -1.0
            target_angle=out_normal_angle+sign*radians(15.0)
        else:
            target_angle=out_normal_angle
        override=None
        if separator_overrides:
            from parcel_overrides import match_separator_override
            override=match_separator_override(record,preferred,separator_overrides)
            if override is not None and override.get('target_deg') is not None:
                target_angle=radians(float(override['target_deg']))
        choices=[]
        root_zone=anchor.buffer(epsilon)
        local_boundary=outer_boundary.intersection(anchor.buffer(stub_length+epsilon))
        local_boundary_ext=outer_boundary.intersection(anchor.buffer(stub_length*1.25+epsilon))
        local_boundary_outside=local_boundary.difference(root_zone)
        prepare(local_boundary_outside)
        prepare(local_boundary)
        prepare(local_boundary_ext)
        has_local_bnd_out=not local_boundary_outside.is_empty
        has_local_bnd_ext=not local_boundary_ext.is_empty
        other_roots=[pt for j_r,pt in enumerate(all_roots_pts) if j_r!=index]
        nearby_roots_xy=[]
        other_roots_close=[]
        for other in other_roots:
            d_o=hypot(float(other.x)-ax,float(other.y)-ay)
            gap=min(max(epsilon,stub_length*.015),d_o*.4)
            if d_o<=stub_length+gap+1e-7:
                nearby_roots_xy.append((float(other.x),float(other.y),gap*gap))
            if d_o<stub_length:
                other_roots_close.append((float(other.x),float(other.y),d_o,1.0-d_o/stub_length))
        from cartographic_text import display_owner_identity
        raw_names={_owner(lookup[oid]) for oid in oids if _owner(lookup[oid])}
        same_names={display_owner_identity(name) for name in raw_names}
        if record['includes_uncovered_sector']:same_names.add('国有土地')
        foreign_geoms=[
            n['geometry'] for n in neighbors
            if n['oid'] not in oids and display_owner_identity(_owner(n)) not in same_names
        ]
        foreign_tree=STRtree(foreign_geoms) if foreign_geoms else None
        def clear_display(line,local_boundary_outside=local_boundary_outside,
                          _has_lbo=has_local_bnd_out,_nearby=nearby_roots_xy,
                          foreign_geoms=foreign_geoms,foreign_tree=foreign_tree,
                          _has_dobs=has_display_obs):
            if _has_dobs and len(display_tree.query(line,predicate='intersects')):return False
            if not frame_check.covers(line):return False
            if _has_lbo and local_boundary_outside.intersects(line):return False
            cs=list(line.coords)
            if _nearby:
                for ox,oy,g2 in _nearby:
                    if _line_close_to_point_py(cs,ox,oy,g2):return False
            if core_rg is not None:
                for i_seg in range(len(cs)-1):
                    p0,p1=cs[i_seg],cs[i_seg+1]
                    if not core_rg.seg_clear(p0[0],p0[1],p1[0],p1[1],1e-7):return False
            elif core_check.intersects(line) and line.intersection(core).length>1e-7:return False
            if foreign_tree is not None:
                for idx in foreign_tree.query(line,predicate='intersects'):
                    if line.relate_pattern(foreign_geoms[int(idx)],'T********'):return False
            return True
        def direction_cost(line,offset,bend=0,local_boundary=local_boundary,
                           _lbe=local_boundary_ext,_has_lbe=has_local_bnd_ext,
                           target_angle=target_angle,out_normal_angle=out_normal_angle,
                           override=override,_close=other_roots_close,_eps=epsilon):
            # A mathematically external stroke may still visually trace the
            # red edge. Penalize poor separation before preserving source angle.
            cs=line.coords
            n_cs=len(cs)
            c0,c1=cs[0],cs[-1]
            if n_cs==2:
                dx_c,dy_c=c1[0]-c0[0],c1[1]-c0[1]
                c_len=hypot(dx_c,dy_c)
                g0=local_boundary.distance(Point(c0[0]+dx_c*.25,c0[1]+dy_c*.25))/stub_length
                g1=local_boundary.distance(Point(c0[0]+dx_c*.5,c0[1]+dy_c*.5))/stub_length
                tail_xy=(c0[0]+dx_c*.9,c0[1]+dy_c*.9)
            else:
                c_len=line.length
                g0=local_boundary.distance(line.interpolate(.25,normalized=True))/stub_length
                g1=local_boundary.distance(line.interpolate(.5,normalized=True))/stub_length
                tp=line.interpolate(.9,normalized=True)
                tail_xy=(tp.x,tp.y)
            penalty=120*max(0,.0625-g0)/.0625+90*max(0,1/12-g1)/(1/12)
            # Evaluate overall chord angle against ideal outward normal and target angle.
            chord_ang=atan2(c1[1]-c0[1],c1[0]-c0[0])
            ang_to_target=_ang_diff_deg(chord_ang,target_angle)
            ang_to_normal=_ang_diff_deg(chord_ang,out_normal_angle)
            # Strongly penalize rays tilting within <50 deg of the red edge (>40 deg from normal).
            normal_weight=0.5 if override is not None else 3.0
            penalty+=normal_weight*max(0.0,ang_to_normal-40.0)
            # Prefer clean straight 2-point rays over jagged multi-vertex polylines when both are legal.
            if n_cs>2 and bend==0:
                penalty+=28.0
            # Strongly discourage sharp ~90 degree hooks that create triangular overlaps.
            if bend>=75:
                penalty+=180.0
            if override is not None and override.get('prefer_length_mm') is not None:
                pref_len=float(override['prefer_length_mm'])*unit_approx
                penalty+=15.0*abs(c_len-pref_len)/max(unit_approx,1e-6)
            # Prefer a stroke opening into clear outside space over a legal
            # but inward-looking ray that visually hugs another red segment.
            if display_obstacles:
                tail_gap=(_lbe.distance(Point(tail_xy[0],tail_xy[1]))/stub_length) if _has_lbe else 1.0
                penalty+=160*max(0,.2-tail_gap)/.2
                inv_l=1.0/max(c_len,_eps)
                t_x,t_y=c1[0],c1[1]
                for ox,oy,d_o,w_o in _close:
                    gain=(hypot(t_x-ox,t_y-oy)-d_o)*inv_l
                    if gain<0.35:
                        penalty+=60.0*(0.35-gain)*w_o
            if len(probe_groups):
                hits=probe_tree.query(line.buffer(soft_clearance),predicate='intersects')
                counts=np.bincount(probe_groups[hits],minlength=len(probe_sizes))
                penalty+=1000*sum(counts/np.maximum(1,probe_sizes))+10000*sum((counts==probe_sizes)&(probe_sizes>0))
            return ang_to_target+0.25*abs(offset)+penalty+bend
        # Curved measured arms can be valid even when every straight ray cuts
        # into a third parcel. Keep a source prefix as an exact-geometry option.
        for length in dict.fromkeys((stub_length,minimum_stub_length or stub_length)):
            if branch.length+epsilon>=length:
                measured=substring(branch,0,min(length,branch.length))
                if measured.is_simple and clear_display(measured):
                    choices.append((direction_cost(measured,0),measured))
        angle_step=1 if display_obstacles or any(d_o<stub_length/4 for _,_,d_o,_ in other_roots_close) else 5
        # Generate straight rays at both stub_length and minimum_stub_length BEFORE bend_choices
        # so tight adjacent roots never get forced into 90-degree elbow hooks prematurely.
        close_root=bool(other_roots_close)
        ray_lengths=[stub_length]
        if minimum_stub_length is not None and minimum_stub_length<stub_length and close_root:
            ray_lengths.append(minimum_stub_length)
        if override is not None and override.get('prefer_length_mm') is not None:
            olen=float(override['prefer_length_mm'])*unit_approx
            if olen not in ray_lengths and (minimum_stub_length is None or olen>=minimum_stub_length-1e-7):
                ray_lengths.append(olen)
        for ray_len in dict.fromkeys(ray_lengths):
            for offset in (0,*[sign*angle for angle in range(angle_step,181,angle_step) for sign in (1,-1)]):
                angle=preferred+radians(offset)
                ray=LineString([record['anchor'],(ax+cos(angle)*ray_len,ay+sin(angle)*ray_len)])
                if not clear_display(ray):continue
                choices.append((direction_cost(ray,offset),ray))
        if not choices and angle_step>1:
            for offset in (sign*angle for angle in range(1,180) if angle%angle_step for sign in (1,-1)):
                angle=preferred+radians(offset)
                ray=LineString([record['anchor'],(ax+cos(angle)*stub_length,ay+sin(angle)*stub_length)])
                if clear_display(ray):choices.append((direction_cost(ray,offset),ray))
        _first_seg_cache={}
        _seen_first={'seen':False}
        def bend_choices(length,step=5,anchor=anchor,_ax=ax,_ay=ay,other_roots=other_roots,clear_display=clear_display,
                         preferred=preferred,record=record,direction_cost=direction_cost,_has_choices=bool(choices),
                         _fcache=_first_seg_cache,_seen=_seen_first):
            bent=[]
            early=min((anchor.distance(other)/(4*length) for other in other_roots),default=1/24)
            fractions=tuple(dict.fromkeys((min(1/24,early/2),min(1/24,early),1/24,1/12,1/6,.25,.5,.75)))
            turns=(30,-30,45,-45,60,-60) if _has_choices else (30,-30,45,-45,60,-60,90,-90)
            offsets=(0,*[sign*angle for angle in range(step,181,step) for sign in (1,-1)])
            for fraction in fractions:
                l_first=length*fraction
                l_rest=length*(1-fraction)
                for offset in offsets:
                    ck=(round(l_first,3),offset,preferred)
                    hit_f=_fcache.get(ck)
                    angle=preferred+radians(offset)
                    if hit_f is not None:
                        ok_f,bend=hit_f
                        if not ok_f:continue
                    else:
                        bend=(_ax+cos(angle)*l_first,_ay+sin(angle)*l_first)
                        first=LineString([record['anchor'],bend])
                        ok_f=bool(clear_display(first))
                        _fcache[ck]=(ok_f,bend)
                        if not ok_f:continue
                    _seen['seen']=True
                    for turn in turns:
                        ang_t=angle+radians(turn)
                        end=(bend[0]+cos(ang_t)*l_rest,bend[1]+sin(ang_t)*l_rest)
                        line=LineString([record['anchor'],bend,end])
                        if clear_display(line):bent.append((direction_cost(line,offset,abs(turn)),line))
            return bent
        # A close junction may need an early gentle turn, including when its
        # individual straight options all conflict with a neighboring root.
        if not choices:
            choices.extend(bend_choices(stub_length))
        if minimum_stub_length is not None and minimum_stub_length<stub_length and (
                not choices or close_root):
            lengths=([minimum_stub_length] if choices else sorted({minimum_stub_length,max(minimum_stub_length,stub_length*5/6),
                max(minimum_stub_length,stub_length*2/3),*[stub_length*mm/12 for mm in (6,5,4,3,2,1)
                    if minimum_stub_length<stub_length*mm/12<stub_length]},reverse=True))
            for length in lengths:
                for offset in (0,*[sign*angle for angle in range(angle_step,181,angle_step) for sign in (1,-1)]):
                    angle=preferred+radians(offset)
                    ray=LineString([record['anchor'],(ax+cos(angle)*length,ay+sin(angle)*length)])
                    if clear_display(ray):choices.append((direction_cost(ray,offset),ray))
                if not choices and _seen_first['seen']:
                    choices.extend(bend_choices(length))
                if not choices and _seen_first['seen']:
                    choices.extend(bend_choices(length,1))
                if choices:break
        if not choices:
            record['status']='unresolved_no_independent_outward_display_stub'
            continue
        choices.sort(key=lambda option:option[0])
        pools[index]=[ray for _,ray in choices]
        bend_factories[index]=bend_choices
        source_by_record[index]=source['geometry']
    full_pools=dict(pools)
    pools={idx_p:_prune_pool_diverse(rays,records[idx_p]['anchor'],cap=96) for idx_p,rays in pools.items()}
    separation=max(tolerance,stub_length*.015)
    compatible={}
    def compatible_choices(first,second):
        key=min(first,second),max(first,second)
        if key not in compatible:
            a,b=key
            gap=min(separation,all_roots_pts[a].distance(all_roots_pts[b])*.4)
            compatible[key]=_pool_dist_matrix(pools[a],pools[b])>=max(gap,1e-8)
        return compatible[key] if first<second else compatible[key].T
    # Include later bent candidates when constructing the conflict graph.
    envelopes={i:Point(records[i]['anchor']).buffer(stub_length+separation) for i in pools}
    graph={i:{j for j in pools if j!=i and envelopes[i].intersects(envelopes[j])} for i in pools}
    def assign(remaining,selected,budget):
        if not remaining:return selected
        budget[0]-=1
        if budget[0]<0:return None
        available={}
        for i in remaining:
            valid=np.ones(len(pools[i]),dtype=bool)
            for j,other in selected.items():
                if j in graph[i]:valid &= compatible_choices(i,j)[:,other]
            available[i]=np.flatnonzero(valid).tolist()
        index=min(remaining,key=lambda i:len(available[i]))
        choices=available[index]
        for choice in choices:
            found=assign([i for i in remaining if i!=index],{**selected,index:choice},budget)
            if found is not None:return found
        return None
    selected={};pending=set(pools)
    while pending:
        component={min(pending)};front=list(component)
        while front:
            extra=(graph[front.pop()]&pending)-component
            component.update(extra);front.extend(sorted(extra))
        pending-=component
        chosen=assign(sorted(component),{},[2000])
        if chosen is None and minimum_stub_length is not None and minimum_stub_length<stub_length:
            for index in component:
                original=pools[index]
                pools[index]=original+[substring(ray,0,length) for ray in original[:32]
                    for length in sorted({minimum_stub_length,max(minimum_stub_length,ray.length*5/6),
                        max(minimum_stub_length,ray.length*2/3),*[stub_length*mm/12 for mm in (6,5,4,3,2,1)
                            if minimum_stub_length<stub_length*mm/12<ray.length]},reverse=True)
                    if ray.length>length+1e-7]
            for key in list(compatible):
                if set(key)&component:del compatible[key]
            chosen=assign(sorted(component),{},[2000])
        if chosen is None:
            # Cost-first choices can repeatedly block a tightly packed third
            # root. One bounded least-constraining pass tries the alternatives
            # with the most remaining support, without relaxing any geometry.
            chosen=_consistent_separator_assignment(component,{i:len(pools[i]) for i in component},graph,
                compatible_choices,[2000])
        if chosen is None:
            # Expand back to full unpruned straight pools before expensive bends
            expanded_any=False
            for index in component:
                if len(full_pools[index])>len(pools[index]):
                    pools[index]=list(full_pools[index])
                    expanded_any=True
            if expanded_any:
                for key in list(compatible):
                    if set(key)&component:del compatible[key]
                chosen=_consistent_separator_assignment(component,{i:len(pools[i]) for i in component},graph,
                    compatible_choices,[2000])
        if chosen is None:
            # Generate the expensive bends only for a component that actually
            # failed the joint straight and minimum-length searches (bounded for giant parcels).
            for index in component:
                added=[]
                for length in dict.fromkeys((stub_length,minimum_stub_length or stub_length)):
                    added.extend(bend_factories[index](length))
                added.sort(key=lambda option:option[0])
                pools[index]=_prune_pool_diverse(pools[index]+[ray for _,ray in added[:64]],records[index]['anchor'],cap=128)
            for key in list(compatible):
                if set(key)&component:del compatible[key]
            chosen=_consistent_separator_assignment(component,{i:len(pools[i]) for i in component},graph,
                compatible_choices,[2000])
        if chosen is None:
            for index in component:records[index]['status']='unresolved_crossing_independent_display_stubs'
        else:
            selected.update({i:pools[i][choice] for i,choice in chosen.items()})
    for index,display in sorted(selected.items()):
        record=records[index]
        line=source_by_record[index]
        source_names={_owner(lookup[oid]) for oid in record['neighbor_oids'] if oid in lookup}
        aliases=[{'oid':neighbors[int(i)]['oid'],'source_name':_owner(neighbors[int(i)]),
            'display_identity':display_owner_identity(_owner(neighbors[int(i)]))}
            for i in neighbor_tree.query(display) if neighbors[int(i)]['oid'] not in record['neighbor_oids']
            and _owner(neighbors[int(i)]) not in source_names
            and display_owner_identity(_owner(neighbors[int(i)])) in {display_owner_identity(name) for name in source_names}
            and display.relate_pattern(neighbors[int(i)]['geometry'],'T********')]
        independent.append({'geometry':display,'kind':'schematic_extension',
            'neighbor_oids':record['neighbor_oids'],'anchor':record['anchor'],'source_anchor':record['anchor'],
            'anchor_gap_m':0.,'transition_required':True,'independent_display_stub':True,
            'original_source_geometry':line,'non_measurement_boundary':True,
            'display_owner_aliases':aliases,
            'includes_uncovered_sector':record['includes_uncovered_sector'],
            'method':'independent_outward_stub_from_actual_contact_junction'})
        record.update(status='independent_display_stub',divider_index=len(independent)-1,
                      j_required=True,source_unchanged=True,display_owner_aliases=aliases)
    result['continuous_exterior_contacts']=continuous_contacts
    result['separators']=independent
    result['separator_transitions']=records
    return records


def build_neighbor_context(main, neighbors, frame, band_width,
                           adjacency_tolerance=0.01, suppress_same_owner=False,
                           schematic_extensions=True, ownership_sample_step=1.0,
                           junction_gap_limit=None, schematic_length=None, minimum_schematic_length=None,
                           allow_unresolved=False, display_obstacles=(), separator_overrides=None):
    """Return separators, contacts, junctions, labels, uncovered regions and QA.

    Each neighbor requires oid, geometry (Polygon/MultiPolygon), attributes.
    If suppress_same_owner is explicitly enabled, optional owner_key suppresses
    display separators between identical nonempty owners; absent that key,
    exact QLRMC strings are used. This is display suppression, never a legal
    parcel merge. Neighbor records remain separate for all settings.

    Exterior near edges and point touches are recorded but do not receive labels
    or separators. Hole interiors are handled separately from the exterior band.
    No snapping or source repair is performed. Optional schematic extensions
    require either two-sided ownership with consistent source directions, or
    unique source-supported sectors bounding an uncovered exterior gap. Their
    metadata distinguishes a gap bisector from an inferred common-edge direction.
    """
    if (not isinstance(main, (Polygon, MultiPolygon)) or main.is_empty
            or not main.is_valid):
        raise ValueError("main must be a valid nonempty Polygon/MultiPolygon")
    if not isinstance(frame, Polygon) or frame.is_empty or not frame.is_valid:
        raise ValueError("frame must be a valid nonempty Polygon")
    if not isfinite(band_width) or band_width <= 0:
        raise ValueError("band_width must be finite and positive")
    if not isfinite(adjacency_tolerance) or adjacency_tolerance < 0:
        raise ValueError("adjacency_tolerance must be finite and nonnegative")
    if not isfinite(ownership_sample_step) or ownership_sample_step <= 0:
        raise ValueError("ownership_sample_step must be finite and positive")
    if junction_gap_limit is None:
        junction_gap_limit = 2 * ownership_sample_step
    if not isfinite(junction_gap_limit) or junction_gap_limit <= 0:
        raise ValueError("junction_gap_limit must be finite and positive")
    if schematic_length is not None and (not isfinite(schematic_length) or schematic_length <= 0):
        raise ValueError("schematic_length must be finite and positive")

    result = {"separators": [], "contacts": [], "label_regions": [],
              "diagnostics": [], "junctions": [], "uncovered_arcs": [],
              "uncovered_regions": []}
    diagnostics = result["diagnostics"]
    parts = [main] if isinstance(main, Polygon) else list(main.geoms)
    rings, holes = [], []
    for part_index, part in enumerate(parts):
        rings.append((part_index, 0, "exterior", LineString(part.exterior.coords)))
        for ring_index, ring in enumerate(part.interiors, 1):
            line = LineString(ring.coords)
            hole = Polygon(ring)
            rings.append((part_index, ring_index, "hole", line))
            holes.append((part_index, ring_index, hole, line))
    shells = unary_union([Polygon(part.exterior) for part in parts])
    outer_boundary = unary_union([r[3] for r in rings if r[2] == "exterior"])
    outer_band = shells.buffer(band_width).difference(shells).intersection(frame)
    outside_bands_by_part = ([outer_band] if len(parts) == 1 else [
        Polygon(part.exterior).buffer(band_width).difference(shells).intersection(frame)
        for part in parts])
    # Interior rings and detached-part topology are deliberately excluded here.
    area_epsilon = max(adjacency_tolerance ** 2, 1e-12)
    main_core = main.buffer(-adjacency_tolerance) if adjacency_tolerance else main
    valid_neighbors, confirmed_outer = [], set()
    seen_oids = set()

    for neighbor in neighbors:
        oid, geometry = neighbor["oid"], neighbor["geometry"]
        if oid in seen_oids:
            raise ValueError("neighbor oid values must be unique")
        seen_oids.add(oid)
        if (not isinstance(geometry, (Polygon, MultiPolygon)) or geometry.is_empty
                or not geometry.is_valid):
            diagnostics.append({"kind": "invalid_neighbor", "oid": oid})
            continue
        valid_neighbors.append(neighbor)
        overlap = geometry.intersection(main).area
        if overlap > area_epsilon:
            diagnostics.append({"kind": "main_neighbor_overlap", "oid": oid,
                                "area": overlap})
        core_overlap = geometry.intersection(main_core).area
        if core_overlap > area_epsilon:
            conflict = geometry.intersection(main)
            diagnostics.append({"kind": "main_neighbor_core_overlap", "oid": oid,
                                "area": core_overlap,
                                "core_inset_m": adjacency_tolerance})
            result["contacts"].append({
                "oid": oid, "ringrole": "conflict", "part": None, "ring": None,
                "contact_geometry": conflict, "contact_length": 0.0,
                "near_gap_m": 0.0, "relation": "overlap_conflict", "confirmed": False,
                "core_overlap_area": core_overlap,
            })
            continue
        found_contact = False

        for part_index, ring_index, hole, line in holes:
            inside = geometry.intersection(hole)
            if inside.area <= area_epsilon:
                continue
            # Intersection alone is insufficient: an exterior parcel may merely
            # intrude into a hole after crossing the main parcel.
            neighbor_parts = ([geometry] if isinstance(geometry, Polygon)
                              else list(geometry.geoms))
            hole_parts = [part for part in neighbor_parts
                          if hole.covers(part.representative_point())]
            if not hole_parts:
                diagnostics.append({"kind": "partial_hole_intrusion", "oid": oid,
                                    "part": part_index, "ring": ring_index,
                                    "area": inside.area})
                continue
            hole_source = unary_union(hole_parts)
            inside = hole_source.intersection(hole)
            shared = hole_source.boundary.intersection(line)
            gap = hole_source.boundary.distance(line)
            shared_length = sum(x.length for x in _lines(shared))
            # Rounded source edges can cover a long boundary while sharing
            # only tiny exact fragments. A disjoint near edge cannot pass.
            covered=hole_source.intersection(line)
            covered_length=sum(x.length for x in _lines(covered))
            if covered_length>shared_length+max(2*adjacency_tolerance,1e-7):
                shared,shared_length=unary_union([shared,covered]),covered_length
                diagnostics.append({'kind':'precision_band_boundary_coverage','oid':oid,
                    'part':part_index,'ring':ring_index,'covered_length_m':covered_length})
            outside_hole = hole_source.difference(hole).area
            if outside_hole > area_epsilon:
                diagnostics.append({"kind": "hole_geometry_mismatch", "oid": oid,
                                    "part": part_index, "ring": ring_index,
                                    "outside_hole_area": outside_hole,
                                    "boundary_gap_m": gap})
            if shared_length == 0:
                if gap <= adjacency_tolerance:
                    near = (hole_source.boundary.intersection(line.buffer(adjacency_tolerance))
                            if adjacency_tolerance else shared)
                    relation = "near_edge" if near.length > 2 * adjacency_tolerance else "point_touch"
                    result["contacts"].append({
                        "oid": oid, "ringrole": "hole", "part": part_index,
                        "ring": ring_index, "contact_geometry": near,
                        "contact_length": 0.0, "near_gap_m": gap,
                        "relation": relation, "confirmed": False,
                    })
                    found_contact = True
                    diagnostics.append({"kind": "unconfirmed_hole_boundary_contact",
                        "oid": oid, "part": part_index, "ring": ring_index,
                        "relation": relation, "gap_m": gap})
                else:
                    # A hole can enclose a whole cadastral mosaic. Occupancy
                    # contributes to physical coverage, not boundary adjacency.
                    diagnostics.append({"kind": "inside_hole_non_adjoiner", "oid": oid,
                        "part": part_index, "ring": ring_index, "gap_m": gap,
                        "inside_area": inside.area})
                continue
            result["contacts"].append({
                "oid": oid, "ringrole": "hole", "part": part_index,
                "ring": ring_index, "contact_geometry": shared,
                "contact_length": shared_length,
                "near_gap_m": gap, "relation": "inside_hole", "confirmed": True,
            })
            found_contact = True
            adjoining_parts = [component for component in hole_parts
                               if _lines(component.intersection(line))]
            display_region = unary_union(adjoining_parts).intersection(hole).intersection(frame)
            if not display_region.is_empty and display_region.area > area_epsilon:
                anchor = display_region.representative_point()
                result["label_regions"].append({
                    "oid": oid, "geometry": display_region,
                    "anchor": (anchor.x, anchor.y), "relation": "inside_hole",
                    "part": part_index, "ring": ring_index, "ringrole": "hole",
                })

        for part_index, ring_index, role, line in rings:
            if role != "exterior":
                continue
            intersection = geometry.boundary.intersection(line)
            shared_length = sum(x.length for x in _lines(intersection))
            covered=geometry.intersection(line)
            covered_length=sum(x.length for x in _lines(covered))
            if covered_length>shared_length+max(2*adjacency_tolerance,1e-7):
                intersection,shared_length=unary_union([intersection,covered]),covered_length
                diagnostics.append({'kind':'precision_band_boundary_coverage','oid':oid,
                    'part':part_index,'ring':ring_index,'covered_length_m':covered_length})
            gap = geometry.boundary.distance(line)
            near_geometry = None
            if shared_length > 0:
                relation, confirmed = "shared_edge", True
            elif not intersection.is_empty:
                relation, confirmed = "point_touch", False
            elif adjacency_tolerance > 0 and 0 < gap <= adjacency_tolerance:
                near_geometry = geometry.boundary.intersection(
                    line.buffer(adjacency_tolerance))
                # A short arc near a corner does not establish a near edge.
                if near_geometry.length <= 2 * adjacency_tolerance:
                    continue
                relation, confirmed = "near_edge", False
                diagnostics.append({"kind": "unconfirmed_near_edge", "oid": oid,
                                    "part": part_index, "ring": ring_index,
                                    "gap_m": gap})
            else:
                continue
            found_contact = True
            result["contacts"].append({
                "oid": oid, "ringrole": role, "part": part_index,
                "ring": ring_index,
                "contact_geometry": intersection if near_geometry is None else near_geometry,
                "contact_length": shared_length,
                "near_gap_m": gap, "relation": relation, "confirmed": confirmed,
            })
            if confirmed:
                confirmed_outer.add(oid)

        if oid in confirmed_outer:
            components = ([geometry] if isinstance(geometry, Polygon)
                          else list(geometry.geoms))
            confirmed_rings = sorted({(c["part"], c["ring"]) for c in result["contacts"]
                if c["oid"] == oid and c["confirmed"] and c["ringrole"] == "exterior"})
            for part_index, ring_index in confirmed_rings:
                source_ring = LineString(parts[part_index].exterior.coords)
                for component in components:
                    # Contact recognition above includes millimetre rounding
                    # overlaps. Use that same coverage when building labels;
                    # requiring coincident edges here silently lost real names.
                    if not _lines(component.intersection(source_ring)):
                        continue
                    region = component.intersection(outside_bands_by_part[part_index])
                    if not region.is_empty and region.area > area_epsilon:
                        anchor = region.representative_point()
                        result["label_regions"].append({
                            "oid": oid, "geometry": region,
                            "anchor": (anchor.x, anchor.y), "relation": "shared_edge",
                            "part": part_index, "ring": ring_index, "ringrole": "exterior",
                        })
        if not found_contact:
            diagnostics.append({"kind": "no_boundary_contact", "oid": oid,
                                "distance_m": geometry.distance(main)})

    for part_index, ring_index, hole, _ in holes:
        participating = {c["oid"] for c in result["contacts"]
                         if c["ringrole"] == "hole" and c["part"] == part_index
                         and c["ring"] == ring_index and c["confirmed"]}
        physical_sources = [n for n in valid_neighbors if any(
            hole.covers(component.representative_point())
            for component in ([n["geometry"]] if isinstance(n["geometry"], Polygon)
                              else n["geometry"].geoms))]
        coverage = unary_union([n["geometry"] for n in physical_sources])
        if physical_sources and not participating:
            diagnostics.append({"kind": "hole_owner_unconfirmed", "part": part_index,
                                "ring": ring_index,
                                "neighbor_oids": [n["oid"] for n in physical_sources]})
        uncovered = hole.difference(coverage).area
        if uncovered > area_epsilon:
            diagnostics.append({"kind": "hole_uncovered_area", "part": part_index,
                                "ring": ring_index, "area": uncovered,
                                "neighbor_oids": [n["oid"] for n in physical_sources],
                                "coverage_basis": "all_provided_hole_source_geometry"})

    for index, left in enumerate(valid_neighbors):
        for right in valid_neighbors[index + 1:]:
            a, b = left["geometry"], right["geometry"]
            oids = [left["oid"], right["oid"]]
            if not set(oids).issubset(confirmed_outer):
                continue
            if suppress_same_owner and _owner(left) and _owner(left) == _owner(right):
                continue
            overlap = a.intersection(b).area
            if overlap > area_epsilon:
                diagnostics.append({"kind": "neighbor_overlap", "neighbor_oids": oids,
                                    "area": overlap})
                continue
            shared = a.boundary.intersection(b.boundary)
            if not _lines(shared):
                gap = a.distance(b)
                if 0 < gap <= adjacency_tolerance:
                    diagnostics.append({"kind": "neighbor_gap", "neighbor_oids": oids,
                                        "gap_m": gap})
                continue
            clipped = shared.difference(main.boundary).intersection(outer_band)
            for line in _merged_lines(clipped):
                if line.is_ring or line.distance(outer_boundary) > adjacency_tolerance:
                    continue
                main_anchor, source_anchor = nearest_points(outer_boundary, line)
                gap = main_anchor.distance(source_anchor)
                # Preserve the measured branch endpoint; do not bridge a gap.
                if gap > 0:
                    diagnostics.append({"kind": "separator_anchor_gap",
                                        "neighbor_oids": oids, "gap_m": gap})
                result["separators"].append({
                    "geometry": line, "neighbor_oids": oids,
                    "kind": "shared_separator",
                    "anchor": (main_anchor.x, main_anchor.y),
                    "source_anchor": (source_anchor.x, source_anchor.y),
                    "anchor_gap_m": gap,
                })
    _ownership_junctions(result, rings, valid_neighbors, confirmed_outer, shells,
        outer_band, band_width, adjacency_tolerance, schematic_extensions,
        suppress_same_owner, ownership_sample_step, junction_gap_limit, schematic_length)
    _uncovered_context(result, rings, valid_neighbors, parts, outer_band, frame,
                       adjacency_tolerance, band_width)
    if schematic_extensions:
        transitions=complete_boundary_transitions(result,main,valid_neighbors,frame,
            min(band_width,schematic_length or band_width*.5),adjacency_tolerance,
            display_obstacles=display_obstacles,
            minimum_stub_length=minimum_schematic_length,
            separator_overrides=separator_overrides)
        missing=[r for r in transitions if r['status'].startswith('unresolved')]
        if missing and not allow_unresolved:
            raise ValueError('Ownership change has no source-supported display divider: '+repr(missing))
    return result
