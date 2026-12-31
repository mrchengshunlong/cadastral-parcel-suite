"""Thin Python bridge to native Rust `parcel_fast` extension (with seamless fallback)."""
from math import isfinite
import numpy as np
from shapely.geometry import Point, Polygon, mapping

try:
    import parcel_fast as _pf
    HAS_RUST = True
except Exception:
    _pf = None
    HAS_RUST = False

# Bounded per-process caches keyed by immutable Shapely geometry object identity
_GEOM_TUPLE_CACHE = {}
_RUST_GEOM_CACHE = {}
_POINT_ID_RG_CACHE = {}
_POINT_RG_CACHE = {}
_POINT_OBJ_CACHE = {}
_RING_POLY_CACHE = {}
_BUFFER_CACHE = {}
_SEG_CLEAR_CACHE = {}
_IS_VALID_CACHE = {}
_IS_RING_CACHE = {}
_PREF_VALID_CACHE = {}
_PREF_LIST_CACHE = {}
_MAPPING_CACHE = {}
_SIMPLIFY_CACHE = {}
_EXTRA_CACHE_CLEARERS = []


def register_cache_clearer(fn):
    """Register a module-level transient cache clearer called after each parcel."""
    if fn not in _EXTRA_CACHE_CLEARERS:
        _EXTRA_CACHE_CLEARERS.append(fn)


def clear_transient_caches():
    """Clear bounded per-parcel transient caches to prevent cross-parcel bloat."""
    _SEG_CLEAR_CACHE.clear()
    _PREF_VALID_CACHE.clear()
    _PREF_LIST_CACHE.clear()
    _MAPPING_CACHE.clear()
    _SIMPLIFY_CACHE.clear()
    for fn in _EXTRA_CACHE_CLEARERS:
        try:
            fn()
        except Exception:
            pass
    if len(_POINT_ID_RG_CACHE) > 8192:
        _POINT_ID_RG_CACHE.clear()
    if len(_POINT_RG_CACHE) > 8192:
        _POINT_RG_CACHE.clear()
    if len(_POINT_OBJ_CACHE) > 8192:
        _POINT_OBJ_CACHE.clear()
    if len(_RING_POLY_CACHE) > 2048:
        _RING_POLY_CACHE.clear()
    if len(_BUFFER_CACHE) > 4096:
        _BUFFER_CACHE.clear()
    if len(_GEOM_TUPLE_CACHE) > 8192:
        _GEOM_TUPLE_CACHE.clear()
    if len(_RUST_GEOM_CACHE) > 4096:
        _RUST_GEOM_CACHE.clear()
    if len(_IS_VALID_CACHE) > 4096:
        _IS_VALID_CACHE.clear()
    if len(_IS_RING_CACHE) > 2048:
        _IS_RING_CACHE.clear()


def is_valid_cached(geom) -> bool:
    if geom is None:
        return False
    k = id(geom)
    hit = _IS_VALID_CACHE.get(k)
    if hit is not None and hit[0] is geom:
        return hit[1]
    val = bool(geom.is_valid)
    if len(_IS_VALID_CACHE) > 8192:
        _IS_VALID_CACHE.clear()
    _IS_VALID_CACHE[k] = (geom, val)
    return val


def is_ring_cached(line) -> bool:
    if line is None:
        return False
    k = id(line)
    hit = _IS_RING_CACHE.get(k)
    if hit is not None and hit[0] is line:
        return hit[1]
    val = bool(line.is_ring)
    if len(_IS_RING_CACHE) > 4096:
        _IS_RING_CACHE.clear()
    _IS_RING_CACHE[k] = (line, val)
    return val


def cached_point(xy):
    if hasattr(xy, "geom_type"):
        return xy
    k = (float(xy[0]), float(xy[1]))
    pt = _POINT_OBJ_CACHE.get(k)
    if pt is None:
        if len(_POINT_OBJ_CACHE) > 16384:
            _POINT_OBJ_CACHE.clear()
        pt = Point(k[0], k[1])
        _POINT_OBJ_CACHE[k] = pt
    return pt


def pref_centers_finite_cached(pref_centers) -> bool:
    if not pref_centers:
        return True
    if isinstance(pref_centers, tuple):
        k = id(pref_centers)
        hit = _PREF_VALID_CACHE.get(k)
        if hit is not None and hit[0] is pref_centers:
            return hit[1]
    try:
        arr = np.asarray(pref_centers, dtype=np.float64)
        ok = bool(arr.size == 0 or np.isfinite(arr).all())
    except Exception:
        ok = all(isfinite(v) for xy in pref_centers for v in xy)
    if isinstance(pref_centers, tuple):
        if len(_PREF_VALID_CACHE) > 4096:
            _PREF_VALID_CACHE.clear()
        _PREF_VALID_CACHE[id(pref_centers)] = (pref_centers, ok)
    return ok


def pref_centers_list_cached(pref_centers):
    if not pref_centers:
        return []
    if isinstance(pref_centers, tuple):
        k = id(pref_centers)
        hit = _PREF_LIST_CACHE.get(k)
        if hit is not None and hit[0] is pref_centers:
            return hit[1]
    res = [tuple(c) for c in pref_centers]
    if isinstance(pref_centers, tuple):
        if len(_PREF_LIST_CACHE) > 4096:
            _PREF_LIST_CACHE.clear()
        _PREF_LIST_CACHE[id(pref_centers)] = (pref_centers, res)
    return res


def mapping_cached(geom):
    if geom is None:
        return None
    k = id(geom)
    hit = _MAPPING_CACHE.get(k)
    if hit is not None and hit[0] is geom:
        return hit[1]
    val = mapping(geom)
    if len(_MAPPING_CACHE) > 4096:
        _MAPPING_CACHE.clear()
    _MAPPING_CACHE[k] = (geom, val)
    return val


def ring_to_poly_cached(ring):
    """Return a cached Polygon for a LinearRing/LineString/Polygon without rebuilding each call."""
    if ring is None:
        return None
    if ring.geom_type == "Polygon":
        return ring
    k = id(ring)
    hit = _RING_POLY_CACHE.get(k)
    if hit is not None and hit[0] is ring:
        return hit[1]
    poly = Polygon(ring.coords)
    if len(_RING_POLY_CACHE) > 2048:
        _RING_POLY_CACHE.clear()
    _RING_POLY_CACHE[k] = (ring, poly)
    return poly


def simplify_cached(geom, tol):
    """Cache topology-preserving simplified proxy geometry keyed by (id, tol)."""
    if geom is None or tol <= 0:
        return geom
    k = (id(geom), round(float(tol), 4))
    hit = _SIMPLIFY_CACHE.get(k)
    if hit is not None and hit[0] is geom:
        return hit[1]
    res = geom.simplify(float(tol), preserve_topology=True)
    if len(_SIMPLIFY_CACHE) > 2048:
        _SIMPLIFY_CACHE.clear()
    _SIMPLIFY_CACHE[k] = (geom, res)
    return res


def buffer_cached(geom, dist, quad_segs=4):
    """Cache immutable geometry buffer results keyed by object identity + (dist, quad_segs)."""
    if not dist:
        return geom
    k = (id(geom), float(dist), int(quad_segs))
    hit = _BUFFER_CACHE.get(k)
    if hit is not None and hit[0] is geom:
        return hit[1]
    res = geom.buffer(dist, quad_segs=quad_segs)
    if len(_BUFFER_CACHE) > 4096:
        _BUFFER_CACHE.clear()
    _BUFFER_CACHE[k] = (geom, res)
    return res


def seg_clear_cached(poly, a, b, eps=1e-7):
    """Cached Rust seg_clear check keyed by polygon identity and endpoints."""
    if not HAS_RUST or poly is None:
        return None
    rg = get_rust_geom(poly)
    if rg is None:
        return None
    pk = id(poly)
    entry = _SEG_CLEAR_CACHE.get(pk)
    if entry is None or entry[0] is not poly:
        cache = {}
        if len(_SEG_CLEAR_CACHE) > 128:
            _SEG_CLEAR_CACHE.clear()
        _SEG_CLEAR_CACHE[pk] = (poly, cache)
    else:
        cache = entry[1]
    sk = (float(a[0]), float(a[1]), float(b[0]), float(b[1]))
    res = cache.get(sk)
    if res is None:
        res = bool(rg.seg_clear(sk[0], sk[1], sk[2], sk[3], float(eps)))
        if len(cache) > 16384:
            cache.clear()
        cache[sk] = res
    return res


def to_geom_tuple(geom):
    """Convert an immutable Shapely geometry into a flat tuple consumed by parcel_fast."""
    if geom is None or geom.is_empty:
        return ("empty",)
    key = id(geom)
    hit = _GEOM_TUPLE_CACHE.get(key)
    if hit is not None and hit[0] is geom:
        return hit[1]
    gt = geom.geom_type
    if gt == "Polygon":
        ext = [tuple(xy[:2]) for xy in geom.exterior.coords]
        holes = [[tuple(xy[:2]) for xy in ring.coords] for ring in geom.interiors]
        res = ("poly", ext, holes)
    elif gt == "MultiPolygon":
        parts = [
            ([tuple(xy[:2]) for xy in p.exterior.coords], [[tuple(xy[:2]) for xy in r.coords] for r in p.interiors])
            for p in geom.geoms
            if not p.is_empty
        ]
        res = ("multi", parts) if parts else ("empty",)
    elif gt == "LineString":
        res = ("line", [tuple(xy[:2]) for xy in geom.coords])
    elif gt == "MultiLineString":
        lines = [g for g in geom.geoms if not g.is_empty]
        if len(lines) == 1:
            res = ("line", [tuple(xy[:2]) for xy in lines[0].coords])
        else:
            res = ("mline", [[tuple(xy[:2]) for xy in g.coords] for g in lines])
    elif gt == "Point":
        res = ("point", float(geom.x), float(geom.y))
    else:
        res = ("empty",)
    if len(_GEOM_TUPLE_CACHE) > 8192:
        _GEOM_TUPLE_CACHE.clear()
    _GEOM_TUPLE_CACHE[key] = (geom, res)
    return res


def get_rust_geom(geom):
    """Return a cached compiled RustGeom handle for an immutable Shapely geometry."""
    if not HAS_RUST or geom is None:
        return None
    key = id(geom)
    pt_hit = _POINT_ID_RG_CACHE.get(key)
    if pt_hit is not None and pt_hit[0] is geom:
        return pt_hit[1]
    hit = _RUST_GEOM_CACHE.get(key)
    if hit is not None and hit[0] is geom:
        return hit[1]
    if isinstance(geom, Point):
        pt_key = (float(geom.x), float(geom.y))
        rg = _POINT_RG_CACHE.get(pt_key)
        if rg is None:
            rg = _pf.RustGeom(("point", pt_key[0], pt_key[1]))
            if len(_POINT_RG_CACHE) > 16384:
                _POINT_RG_CACHE.clear()
            _POINT_RG_CACHE[pt_key] = rg
        if len(_POINT_ID_RG_CACHE) > 16384:
            _POINT_ID_RG_CACHE.clear()
        _POINT_ID_RG_CACHE[key] = (geom, rg)
        return rg
    tup = to_geom_tuple(geom)
    if tup[0] == "mline":
        return None
    rg = _pf.RustGeom(tup)
    if len(_RUST_GEOM_CACHE) > 4096:
        _RUST_GEOM_CACHE.clear()
    _RUST_GEOM_CACHE[key] = (geom, rg)
    return rg


def _flatten_geom_tuples(geoms):
    items = []
    for g in geoms:
        t = to_geom_tuple(g)
        if t[0] == "mline":
            for pts in t[1]:
                items.append(("line", pts))
        else:
            items.append(t)
    return items


def _flatten_rust_geoms(geoms):
    out = []
    for g in geoms:
        rg = get_rust_geom(g)
        if rg is not None:
            out.append(rg)
        else:
            t = to_geom_tuple(g)
            if t[0] == "mline":
                for pts in t[1]:
                    out.append(_pf.RustGeom(("line", pts)))
            else:
                out.append(_pf.RustGeom(t))
    return out


def build_rust_scene(buffered_obstacles):
    if not HAS_RUST:
        return None
    return _pf.RustScene(_flatten_rust_geoms(buffered_obstacles))


def extend_rust_scene(base_scene, extra_buffered):
    if not HAS_RUST or base_scene is None:
        return None
    return base_scene.extend(_flatten_rust_geoms(extra_buffered))


def seg_clear_fast(poly, a, b, eps=1e-7):
    if not HAS_RUST:
        return None
    rg = get_rust_geom(poly)
    if rg is None:
        return None
    return bool(rg.seg_clear(float(a[0]), float(a[1]), float(b[0]), float(b[1]), float(eps)))


def segs_clear_from_origin_fast(poly, origin, ends, eps=1e-7):
    if not HAS_RUST:
        return None
    rg = get_rust_geom(poly)
    if rg is None:
        return None
    if isinstance(ends, np.ndarray):
        pts = [(float(x), float(y)) for x, y in ends.tolist()]
    else:
        pts = [(float(p[0]), float(p[1])) for p in ends]
    res = rg.segs_clear_from_origin(float(origin[0]), float(origin[1]), pts, float(eps))
    return np.asarray(res, dtype=bool)


def segs_clear_matrix_fast(poly, sources, centers, eps=1e-7):
    if not HAS_RUST:
        return None
    rg = get_rust_geom(poly)
    if rg is None:
        return None
    r_count = len(centers)
    c_count = len(sources)
    if r_count == 0 or c_count == 0:
        return np.zeros((r_count, c_count), dtype=bool)
    src_list = sources.tolist() if isinstance(sources, np.ndarray) else [(float(p[0]), float(p[1])) for p in sources]
    ctr_list = centers.tolist() if isinstance(centers, np.ndarray) else [(float(p[0]), float(p[1])) for p in centers]
    starts = []
    ends = []
    for cx, cy in ctr_list:
        cy_f = float(cy)
        cx_f = float(cx)
        for sx, sy in src_list:
            starts.append((float(sx), float(sy)))
            ends.append((cx_f, cy_f))
    flat = rg.segs_clear_batch(starts, ends, float(eps))
    return np.asarray(flat, dtype=bool).reshape((r_count, c_count))


def peripheral_ring_centers_fast(ring_poly, anchor, width, height, rotation_deg, max_distance, clearance):
    if not HAS_RUST or ring_poly is None:
        return None
    rg = get_rust_geom(ring_poly)
    if rg is None:
        return None
    return rg.peripheral_ring_centers(
        (float(anchor[0]), float(anchor[1])),
        float(width),
        float(height),
        float(rotation_deg),
        float(max_distance),
        float(clearance),
    )


def unled_candidates_fast(
    request, rust_scene, bounds, clearance, association, candidate_limit=0, include_peripheral_ring=True
):
    if not HAS_RUST or rust_scene is None:
        return None
    if bounds is None or bounds.geom_type not in ("Polygon", "MultiPolygon"):
        return None
    bounds_rg = get_rust_geom(bounds)
    if bounds_rg is None:
        return None
    region = request.allowed_region
    region_rg = None
    if region is not None:
        if region.geom_type not in ("Polygon", "MultiPolygon"):
            return None
        region_rg = get_rust_geom(region)
        if region_rg is None:
            return None
    ring = request.peripheral_ring
    ring_rg = None
    if ring is not None:
        ring_poly = ring_to_poly_cached(ring)
        if ring_poly is None or ring_poly.geom_type not in ("Polygon", "MultiPolygon"):
            return None
        ring_rg = get_rust_geom(ring_poly)
        if ring_rg is None:
            return None

    own_rg = None
    peer_rgs = []
    assoc_margin = 0.0
    if association is not None:
        own, peers, assoc_margin = association
        if own.geom_type not in ("Point", "LineString"):
            return None
        own_rg = get_rust_geom(own)
        if own_rg is None:
            return None
        for other in peers:
            if not isinstance(other, Point) and other.geom_type != "LineString":
                return None
            org = get_rust_geom(other)
            if org is None:
                return None
            peer_rgs.append(org)

    angles = tuple(request.preferred_angles)
    if angles == (0, 45, 90, 135, 180, 225, 270, 315):
        angles = angles + tuple(a + 22.5 for a in angles)

    return _pf.filter_unled_candidates(
        pref_centers_list_cached(request.preferred_centers),
        bool(request.preferred_only),
        tuple(request.anchor),
        float(request.width),
        float(request.height),
        float(request.max_distance),
        float(clearance),
        float(request.position_step),
        [float(a) for a in angles],
        bounds_rg,
        region_rg,
        ring_rg,
        rust_scene,
        own_rg,
        peer_rgs,
        float(request.no_leader_distance),
        float(assoc_margin),
        int(candidate_limit or 0),
        bool(include_peripheral_ring),
    )


def solve_layout_fast(requests, pools, seed_keys, initial_placements, clearance, search_rounds, improve_budget):
    if not HAS_RUST:
        return None
    for req in requests:
        for cand in pools.get(req.key, ()):
            if cand.rotation != 0 or cand.departure_zone is not None:
                return None

    req_idx_by_key = {r.key: i for i, r in enumerate(requests)}
    requests_meta = [(bool(r.critical), bool(r.required), int(r.priority)) for r in requests]
    rust_pools = []
    for r in requests:
        pool = pools.get(r.key, ())
        rpool = []
        for cand in pool:
            x0, y0, x1, y1 = cand.box_bounds
            lpts = [tuple(xy[:2]) for xy in cand.leader.coords] if cand.leader is not None else None
            rpool.append((float(cand.distance), float(x0), float(y0), float(x1), float(y1), lpts))
        rust_pools.append(rpool)

    seed_pairs = []
    for label in initial_placements:
        ri = req_idx_by_key.get(label.key)
        if ri is None:
            continue
        pool = pools.get(label.key, ())
        ci = next((i for i, p in enumerate(pool) if p.center == label.center), None)
        if ci is not None:
            seed_pairs.append((ri, ci))

    chosen = _pf.solve_layout_fast(
        requests_meta,
        rust_pools,
        seed_pairs,
        float(clearance),
        int(search_rounds),
        int(improve_budget),
    )
    return [pools[requests[ri].key][ci] for ri, ci in chosen]


def build_rust_route_scene(hard, boundary, ring_masks):
    if not HAS_RUST:
        return None
    hard_items = []
    for g in hard:
        t = to_geom_tuple(g)
        if t[0] == "mline":
            return None
        hard_items.append(t)
    boundary_items = _flatten_geom_tuples([boundary] if boundary is not None and not boundary.is_empty else [])
    mask_items = _flatten_geom_tuples(ring_masks)
    return _pf.RustRouteScene(hard_items, boundary_items, mask_items)


def filter_route_options(options_pts, bounds, text_box, rust_scene, own_indices, unit, limit, has_tree, min_crossings):
    if not HAS_RUST or rust_scene is None:
        return None
    bounds_t = to_geom_tuple(bounds)
    text_t = to_geom_tuple(text_box)
    if bounds_t[0] not in ("poly", "multi") or text_t[0] not in ("poly", "multi"):
        return None
    return _pf.route_filter_options(
        options_pts,
        bounds_t,
        text_t,
        rust_scene,
        set(int(i) for i in own_indices),
        float(unit),
        float(limit),
        bool(has_tree),
        int(min_crossings),
    )
