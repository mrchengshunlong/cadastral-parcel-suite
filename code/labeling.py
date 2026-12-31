"""Deterministic candidate layout in map units; never suppress missing labels.

Only explicitly identified own obstacles may be crossed while leaving the
anchor, and only their first connected intersection with the leader is exempt.
"""
from dataclasses import dataclass,field
from math import cos, sin, radians, isfinite, hypot, floor
from typing import Optional, Tuple
from itertools import islice
import numpy as np
import shapely

from shapely.affinity import rotate
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points, unary_union, linemerge
from shapely.strtree import STRtree
from shapely.prepared import prep

DEFAULT_ANGLES = (0, 45, 90, 135, 180, 225, 270, 315)
_UNSET = object()


def _route(coordinates):
    cleaned = []
    for xy in coordinates:
        if not cleaned or tuple(xy) != cleaned[-1]:
            cleaned.append(tuple(xy))
    return LineString(cleaned) if len(cleaned) > 1 else None


@dataclass
class LabelRequest:
    key: str
    text: str
    anchor: Tuple[float, float]
    height: float
    width: float
    priority: int
    preferred_angles: Tuple[float, ...] = DEFAULT_ANGLES
    rotation: float = 0.0
    max_distance: float = 100.0
    allowed_region: object = None
    own_obstacles: Tuple[int, ...] = ()
    allow_leader: bool = True
    required: bool = True
    preferred_centers: Tuple[Tuple[float, float], ...] = ()
    no_leader_distance: float = 0.0
    association_group: Optional[str] = None
    peripheral_ring: object = None
    association_geometry: object = None
    departure_zone: object = None
    departure_obstacles: Tuple[int, ...] = ()
    crossing_obstacles: Tuple[int, ...] = ()
    crossing_geometry: object = None
    crossing_limit: float = 0.0
    routing_ports: Tuple[Tuple[float, float], ...] = ()
    position_step: float = 0.0
    critical: bool = False
    leader_style: str = 'legacy'
    preferred_only: bool = False


@dataclass
class PlacedLabel:
    key: str
    text: str
    center: Tuple[float, float]
    height: float
    width: float
    rotation: float
    box: object
    leader: Optional[LineString]
    distance: float
    departure_zone: object = None
    leader_tail: object = None
    box_bounds: tuple = field(init=False,repr=False)
    leader_bounds: object = field(init=False,repr=False)

    def __post_init__(self):
        self.box_bounds=self.box.bounds
        self.leader_bounds=self.leader.bounds if self.leader is not None else None


def peripheral_region(ring, bounds, band, excluded_regions=()):
    """Outside band of ONE closed ring polygon, clipped to map bounds.

    For both an outer shell and a hole, outside means outside that ring's
    polygon. A hole's outside therefore lies on the parcel side. Callers may
    exclude other rings/territories explicitly. Source geometry is unchanged.
    """
    if ring.geom_type != "Polygon" and not ring.is_ring:
        raise ValueError("peripheral_region requires a closed source ring")
    polygon = ring if ring.geom_type == "Polygon" else Polygon(ring.coords)
    if (not isfinite(band) or band <= 0 or not polygon.is_valid or polygon.is_empty
            or polygon.area <= 0 or len(polygon.interiors)):
        raise ValueError("a valid single closed ring and positive finite band are required")
    region = polygon.buffer(band).difference(polygon).intersection(bounds)
    excluded_regions = list(excluded_regions)
    return region.difference(unary_union(excluded_regions)) if excluded_regions else region


def _blocks_leader(leader, anchor, obstacle, own, anchor_covered=None, known_intersection=False):
    if not own or not (obstacle.covers(anchor) if anchor_covered is None else anchor_covered):
        return True if known_intersection else leader.intersects(obstacle)
    contact = leader.intersection(obstacle)
    if contact.is_empty:
        return False
    pieces = list(contact.geoms) if hasattr(contact, "geoms") else [contact]
    lines = [piece for piece in pieces if piece.geom_type == "LineString"]
    if len(lines) > 1:
        merged = linemerge(lines)
        pieces = ([merged] if merged.geom_type == "LineString" else list(merged.geoms)) + [
            piece for piece in pieces if piece.geom_type != "LineString"]
    # Connected segments at a bend remain one departure component. A distant
    # component after exiting an own obstacle is still forbidden re-entry.
    return any(piece.distance(anchor) > 1e-8 for piece in pieces)


def leader_obstacle_conflicts(leader, anchor, obstacles, own_obstacles=(), clearance=0):
    """Independent audit helper, using exactly the documented departure rule.

    ``own_obstacles`` contains indices in the original obstacle sequence.
    Distant components of the same multipart obstacle are never exempt.
    """
    if leader is None:
        return False
    anchor = Point(anchor)
    return any(_blocks_leader(leader, anchor, obstacle.buffer(clearance) if clearance else obstacle,
                             i in own_obstacles)
               for i, obstacle in enumerate(obstacles))


def _departure_remainder(leader, anchor, zone):
    if not leader.is_simple:
        return None
    if zone is None:
        return leader
    contact = leader.intersection(zone)
    lines = [g for g in (contact.geoms if hasattr(contact, 'geoms') else [contact])
             if g.geom_type == 'LineString']
    if len(lines) > 1:
        merged = linemerge(lines)
        lines = list(merged.geoms) if hasattr(merged, 'geoms') else [merged]
    if any(line.distance(anchor) > 1e-7 for line in lines):
        return None  # Re-entry after departing the explicitly recorded cluster.
    return leader.difference(zone)


def _request_blocks_obstacle(leader, anchor, obstacle, index, request, clearance,
                             own_covered=None, known_intersection=False, departure_remainder=_UNSET):
    own_covered = own_covered or {}
    if index in request.departure_obstacles or index in request.crossing_obstacles:
        if index in request.crossing_obstacles and (request.crossing_geometry is None or
                (leader.intersects(request.crossing_geometry) and
                 leader.intersection(request.crossing_geometry).length > 1e-7)):
            return True
        remaining = (_departure_remainder(leader, anchor, request.departure_zone)
                     if departure_remainder is _UNSET else departure_remainder)
        if remaining is None:
            return True
        if remaining.is_empty:
            return False
        if index in request.crossing_obstacles:
            if not remaining.intersects(obstacle):
                return False
            contact = remaining.intersection(obstacle)
            pieces = list(contact.geoms) if hasattr(contact, 'geoms') else [contact]
            return any(piece.length > request.crossing_limit for piece in pieces)
        return remaining.intersects(obstacle)
    return _blocks_leader(leader, anchor, obstacle, index in request.own_obstacles,
                          own_covered.get(index), known_intersection)


def request_leader_obstacle_conflicts(leader, request, obstacles, clearance=0):
    if leader is None:
        return False
    anchor = Point(request.anchor)
    remainder = _departure_remainder(leader, anchor, request.departure_zone)
    return any(_request_blocks_obstacle(leader, anchor, obstacle.buffer(clearance) if clearance else obstacle,
                                       i, request, clearance, departure_remainder=remainder)
               for i, obstacle in enumerate(obstacles))


def leaders_conflict(a, b, clearance):
    if a.leader is None or b.leader is None:
        return False
    if a.leader.intersects(b.leader):
        start = Point(a.leader.coords[0])
        if start.distance(Point(b.leader.coords[0])) > 1e-8 or not a.leader.intersection(b.leader).equals(start):
            return True
    first, second = a.leader, b.leader
    if a.departure_zone is not None and a.departure_zone is b.departure_zone:
        first = a.leader_tail if a.leader_tail is not None else first.difference(a.departure_zone)
        second = b.leader_tail if b.leader_tail is not None else second.difference(b.departure_zone)
        return not first.is_empty and not second.is_empty and first.distance(second) <= clearance
    if a.departure_zone is not None and b.departure_zone is not None and a.departure_zone.intersects(b.departure_zone):
        zone = a.departure_zone.union(b.departure_zone)
        first, second = first.difference(zone), second.difference(zone)
    return not first.is_empty and not second.is_empty and first.distance(second) <= clearance


def _peripheral_ring_centers(request, clearance):
    if request.peripheral_ring is None:
        return
    ring = request.peripheral_ring
    ring = ring.exterior if ring.geom_type == "Polygon" else ring
    line, polygon = LineString(ring.coords), Polygon(ring.coords)
    start = line.project(Point(request.anchor))
    delta = max(min(line.length / 10000, request.height / 10), 1e-6)
    for fraction in (0, -0.2, 0.2, -0.4, 0.4, -0.6, 0.6, -0.8):
        station = (start + fraction * request.max_distance) % line.length
        at = line.interpolate(station)
        a, b = line.interpolate((station - delta) % line.length), line.interpolate((station + delta) % line.length)
        nx, ny = a.y - b.y, b.x - a.x
        norm = hypot(nx, ny)
        if not norm:
            continue
        nx, ny = nx / norm, ny / norm
        probe = max(clearance / 10, request.height * 0.001, 1e-6)
        if polygon.covers(Point(at.x + nx * probe, at.y + ny * probe)):
            nx, ny = -nx, -ny
        rotation = radians(request.rotation)
        local_x = nx * cos(rotation) + ny * sin(rotation)
        local_y = -nx * sin(rotation) + ny * cos(rotation)
        support = abs(local_x) * request.width / 2 + abs(local_y) * request.height / 2 + clearance
        for multiplier in (1, 1.5, 2, 3):
            center = (at.x + nx * support * multiplier, at.y + ny * support * multiplier)
            distance = Point(center).distance(Point(request.anchor))
            if distance <= request.max_distance:
                yield distance, center


def _centers(request, clearance):
    for center in request.preferred_centers:
        distance = hypot(request.anchor[0]-center[0],request.anchor[1]-center[1])
        if distance <= request.max_distance:
            yield distance, center
    if request.preferred_only:return
    angles = request.preferred_angles
    if angles == DEFAULT_ANGLES:
        angles += tuple(a + 22.5 for a in DEFAULT_ANGLES)
    step = max(min(request.height, request.width) / 2 + clearance,
               request.max_distance / 40, 1e-9)
    if request.position_step > 0:
        step = min(step, request.position_step)
    radii = [0.0]
    radius = min(request.height, request.width) / 2 + clearance
    while radius < request.max_distance:
        radii.append(radius)
        radius += step
    if request.max_distance:
        radii.append(request.max_distance)
    for distance in radii:
        for angle in (angles if distance else angles[:1]):
            yield distance, (request.anchor[0] + distance * cos(radians(angle)),
                             request.anchor[1] + distance * sin(radians(angle)))
    yield from _peripheral_ring_centers(request, clearance)


def _association_context(request,peer_anchors,clearance):
    from rust_accel import cached_point
    own=request.association_geometry if request.association_geometry is not None else cached_point(request.anchor)
    peers=tuple(cached_point(other) for other in peer_anchors)
    margin=clearance
    if (request.association_group or '').startswith('boundary_points:') and peers:
        if isinstance(own, Point) and all(isinstance(other, Point) for other in peers):
            ox,oy=float(request.anchor[0]),float(request.anchor[1])
            spacing=min(
                hypot(ox-(other[0] if isinstance(other,(tuple,list)) else other.x),
                      oy-(other[1] if isinstance(other,(tuple,list)) else other.y))
                for other in peer_anchors
            )
        else:
            spacing=min(own.distance(other) for other in peers)
        margin=min(clearance,max(1e-9,spacing*.05))
    return own,peers,margin


def near_anchor_association_valid(rectangle, request, peer_anchors, clearance, context=None):
    """Allow a short unled label only when its own anchor is unambiguous.

    peer_anchors excludes this request and contains other same-group anchors.
    Prefer the whole text envelope. Dense J may also use a clearly separated
    center direction, provided the sight line stays outside its own ring.
    """
    if request.no_leader_distance<=0:return False
    own,peers,margin=context if context is not None else _association_context(request,peer_anchors,clearance)
    gap = rectangle.distance(own)
    if gap>request.no_leader_distance:return False
    if all(gap+margin<rectangle.distance(other) for other in peers):return True
    return bool(_center_j_association([rectangle],request,own,peers,margin)[0])


def _center_j_association(rectangles,request,own,peers,margin,visibility_polygon=None):
    """Resolve side-by-side J whose wide text envelopes tie at the anchors."""
    n = len(rectangles)
    valid = np.zeros(n, dtype=bool)
    if n == 0:
        return valid
    if not (request.association_group or '').startswith('boundary_points:') or own.geom_type!='Point' or any(
            other.geom_type!='Point' for other in peers):
        return valid
    centers = shapely.centroid(rectangles)
    xy = shapely.get_coordinates(centers)
    own_x, own_y = float(own.x), float(own.y)
    dx = own_x - xy[:, 0]
    dy = own_y - xy[:, 1]
    distance = np.hypot(dx, dy)
    valid = distance > 1e-9
    ring = request.peripheral_ring
    ring_rg = None
    fallback_poly = None
    if ring is not None:
        from rust_accel import HAS_RUST, get_rust_geom, ring_to_poly_cached
        full_polygon = ring_to_poly_cached(ring)
        if HAS_RUST and full_polygon is not None:
            ring_rg = get_rust_geom(full_polygon)
        if ring_rg is None:
            fallback_poly = (
                visibility_polygon
                if visibility_polygon is not None
                else full_polygon.intersection(own.buffer(3*request.max_distance+request.width+request.height))
            )
        indices = np.flatnonzero(valid)
        if len(indices):
            if ring_rg is not None:
                pts = [(float(xy[i, 0]), float(xy[i, 1])) for i in indices]
                vis = np.asarray(ring_rg.segs_clear_from_origin(own_x, own_y, pts, 1e-7), dtype=bool)
            else:
                starts = np.repeat(np.array([[own_x, own_y]], dtype=np.float64), len(indices), axis=0)
                lines = shapely.linestrings(np.stack((starts, xy[indices]), axis=1))
                vis = shapely.length(shapely.intersection(lines, fallback_poly)) <= 1e-7
            valid[indices] &= vis
    if not np.any(valid) or not peers:
        return valid
    diag_wh = hypot(request.width, request.height)
    cos10 = cos(radians(10.0))
    peers_x = np.fromiter((other.x for other in peers), dtype=np.float64, count=len(peers))
    peers_y = np.fromiter((other.y for other in peers), dtype=np.float64, count=len(peers))
    rem = np.flatnonzero(valid)
    rx = xy[rem, 0][:, None]
    ry = xy[rem, 1][:, None]
    rdx = dx[rem][:, None]
    rdy = dy[rem][:, None]
    rdist = distance[rem][:, None]
    pdx = peers_x[None, :] - rx
    pdy = peers_y[None, :] - ry
    pdist = np.hypot(pdx, pdy)
    clear = (rdist + margin) < pdist
    near = pdist <= (rdist + diag_wh + 2.0 * margin)
    clear &= (~near) | ((rdx * pdx + rdy * pdy) < (cos10 * rdist * pdist))
    row_ok = np.all(clear, axis=1)
    if ring is not None:
        bad_rows = np.flatnonzero(~row_ok)
        for ri in bad_rows:
            cx, cy = float(xy[rem[ri], 0]), float(xy[rem[ri], 1])
            bad_peers = np.flatnonzero(~clear[ri])
            if ring_rg is not None:
                occluded_all = True
                for pj in bad_peers:
                    if ring_rg.seg_clear(float(peers_x[pj]), float(peers_y[pj]), cx, cy, 1e-7):
                        occluded_all = False
                        break
                if occluded_all:
                    row_ok[ri] = True
            else:
                starts = np.column_stack((peers_x[bad_peers], peers_y[bad_peers]))
                ends = np.repeat(np.array([[cx, cy]], dtype=np.float64), len(bad_peers), axis=0)
                lines = shapely.linestrings(np.stack((starts, ends), axis=1))
                vis_p = shapely.length(shapely.intersection(lines, fallback_poly)) <= 1e-7
                if not np.any(vis_p):
                    row_ok[ri] = True
    valid[rem] = row_ok
    return valid


def association_peers(request, requests):
    """Repeated labels of one actual neighbor do not create a new owner."""
    def same_owner(other):
        return (request.key.startswith('owner:') and other.key.startswith('owner:') and
                request.key.split(':')[1] == other.key.split(':')[1])
    return [other.association_geometry if other.association_geometry is not None else other.anchor
            for other in requests if request.association_group is not None and
            other.association_group == request.association_group and other.key != request.key and not same_owner(other)]


def _leader_options(anchor, end, rectangle, request, tree, buffered, bounds, clearance,
                    own_covered=None, compact=None, routing_guides=None):
    own_covered = own_covered if own_covered is not None else {
        i: buffered[i].covers(anchor) for i in request.own_obstacles}
    departure_limit = compact
    direct_checks = {}
    def clear(line, bent=False):
        if line is None or not line.is_valid or not line.is_simple or line.length > request.max_distance * 2 or not bounds.covers(line):
            return False
        if request.leader_style == 'oblique':
            coords = list(line.coords)
            vectors = [(b[0]-a[0], b[1]-a[1]) for a,b in zip(coords, coords[1:])]
            if any(abs(dx) < .15 * hypot(dx,dy) for dx,dy in vectors):
                return False
            if any((a[0]*b[0]+a[1]*b[1]) < .342 * hypot(*a) * hypot(*b)
                   for a,b in zip(vectors,vectors[1:])):
                return False  # At most seventy degrees of heading change.
        contacts = tree.query(line, predicate="intersects")
        remainder = _departure_remainder(line, anchor, request.departure_zone) if request.departure_zone is not None else line
        for i in contacts:
            blocked = _request_blocks_obstacle(line, anchor, buffered[i], i, request, clearance, own_covered, True, remainder)
            if not bent:
                direct_checks[i] = blocked
            if blocked:
                return False
        if bent:
            if line.intersection(rectangle).length > 1e-8:
                return False
            if any(own_covered[i] and line.intersection(buffered[i]).length > departure_limit
                   for i in request.own_obstacles if i not in request.crossing_obstacles and i not in request.departure_obstacles):
                return False
        return True

    direct = _route([(anchor.x, anchor.y), (end.x, end.y)])
    if clear(direct):
        yield direct
        if not request.crossing_obstacles:
            return
    if request.crossing_obstacles:
        # Keep a few genuinely different routes per text centre, so a bounded
        # pool does not fill with near-identical elbows at its first position.
        ports = sorted(request.routing_ports, key=lambda xy: Point(xy).distance(end))[:2]
        routes = [[tuple(port)] for port in ports]
        routes += [[(anchor.x, end.y)], [(end.x, anchor.y)]]
        if request.leader_style == 'oblique':
            dx,dy = end.x-anchor.x,end.y-anchor.y
            routes = [[((anchor.x+end.x)/2-dy*f,(anchor.y+end.y)/2+dx*f)]
                      for f in (.15,-.15,.3,-.3)] + routes
        yielded = 0
        for waypoints in routes:
            line = _route([(anchor.x, anchor.y), *waypoints, (end.x, end.y)])
            if clear(line, bent=True):
                yield line
                yielded += 1
                if yielded == 2:
                    break
        return
    # Routing is a bounded fallback for source/own-obstacle re-entry only.
    # Ordinary unrelated obstructions retain the usual alternate text centers.
    def direct_blocks_own(i):
        if i not in direct_checks:
            direct_checks[i] = _blocks_leader(direct, anchor, buffered[i], True, own_covered[i])
        return direct_checks[i]
    if request.leader_style != 'oblique' and not request.crossing_obstacles and not any(direct_blocks_own(i) for i in request.own_obstacles):
        return
    if compact is None:
        compact = _departure_size(request, buffered, own_covered, clearance)
    departure_limit = compact
    ax, ay, ex, ey = anchor.x, anchor.y, end.x, end.y
    routes = [[tuple(port)] for port in request.routing_ports]
    if request.leader_style == 'oblique':
        dx,dy = ex-ax,ey-ay
        routes += [[((ax+ex)/2-dy*f,(ay+ey)/2+dx*f)] for f in (.15,-.15,.3,-.3)]
    routes += [[(ax, ey)], [(ex, ay)]]
    if routing_guides is None:
        routing_guides = {}
    if "points" not in routing_guides:
        routing_guides["points"] = _routing_guides(
            anchor, request, tree, buffered, bounds, clearance, own_covered, compact)
    for gx, gy in routing_guides["points"]:
        routes.extend([[(gx, gy), (gx, ey)], [(gx, gy), (ex, gy)]])
    emitted, seen = 0, set()
    for middle in routes:
        coords = [(ax, ay)]
        for point in [*middle, (ex, ey)]:
            if Point(point).distance(Point(coords[-1])) > 1e-8:
                coords.append(point)
        if len(coords) > 1:
            line = LineString(coords)
            signature = tuple(coords)
            if signature not in seen and clear(line, bent=True):
                seen.add(signature)
                yield line
                emitted += 1
                if emitted == 3:
                    return


def _routing_guides(anchor, request, tree, buffered, bounds, clearance, own_covered, compact):
    """At most three legal departure prefixes, reused for all text centers."""
    guides = []
    nudges = (max(clearance * 1.5, compact * .125), compact * .25,
              compact / 2 + max(clearance * .05, 1e-7))
    for nudge in nudges:
        for angle in request.preferred_angles[:8]:
            guide = (anchor.x + nudge * cos(radians(angle)), anchor.y + nudge * sin(radians(angle)))
            if guide in guides:
                continue
            line = LineString([anchor, guide])
            if not bounds.covers(line):
                continue
            if any(_request_blocks_obstacle(line, anchor, buffered[i], i, request, clearance, own_covered, True)
                   for i in tree.query(line, predicate="intersects")):
                continue
            if any(own_covered[i] and line.intersection(buffered[i]).length > compact
                   for i in request.own_obstacles if i not in request.crossing_obstacles and i not in request.departure_obstacles):
                continue
            guides.append(guide)
            if len(guides) == 3:
                return guides
    return guides


def _departure_size(request, buffered, own_covered, clearance):
    diameters = []
    for i in request.own_obstacles:
        obstacle = buffered[i]
        x0, y0, x1, y1 = obstacle.bounds
        w, h = x1 - x0, y1 - y0
        if own_covered[i] and min(w, h) > 0 and max(w, h) / min(w, h) < 1.34 and obstacle.area > .6 * w * h:
            diameters.append(max(w, h))
    return min(diameters, default=max(request.height, clearance * 4) + 2 * clearance)


def _unled_candidates(request, obstacle_tree, bounds, clearance, peer_anchors, obstacle_context=None, candidate_limit=0, spread_limit=0, seeded_centers=None):
    """Batch the same box predicates, preserving the scalar candidate order."""
    region = request.allowed_region
    ring = request.peripheral_ring
    from rust_accel import HAS_RUST, get_rust_geom, ring_to_poly_cached, unled_candidates_fast
    polygon = ring_to_poly_cached(ring) if ring is not None else None
    association = _association_context(request, peer_anchors, clearance) if request.no_leader_distance > 0 else None
    visibility_polygon=(polygon.intersection(Point(request.anchor).buffer(
        3*request.max_distance+request.width+request.height)) if (polygon is not None and association is not None and not (HAS_RUST and obstacle_context is not None)) else None)
    if obstacle_context is not None and HAS_RUST:
        rust_scene = obstacle_context.get_rust_scene()
        deferred_assoc = False
        fast_rows = unled_candidates_fast(
            request, rust_scene, bounds, clearance, association,
            candidate_limit=candidate_limit, include_peripheral_ring=True,
        )
        if fast_rows is None and association is not None:
            # Association contains MultiLineString / GeometryCollection (e.g. fragmented reservoir contacts):
            # still run Rust to filter bounds, region, peripheral_ring and ALL obstacles in <1ms,
            # then apply exact association checks in Python ONLY on geometry-clear candidates.
            fast_rows = unled_candidates_fast(
                request, rust_scene, bounds, clearance, None,
                candidate_limit=0, include_peripheral_ring=True,
            )
            if fast_rows is not None:
                deferred_assoc = True
        if fast_rows is not None:
            if not fast_rows:
                return
            hw, hh = request.width * 0.5, request.height * 0.5
            for geometry in (bounds, region):
                if geometry is not None:
                    shapely.prepare(geometry)

            if deferred_assoc and association is not None:
                own_d, peers_d, margin_d = association
                peer_bounds_d = tuple(p.bounds for p in peers_d)
                key_d = request.key
                text_d = request.text
                h_d = request.height
                w_d = request.width
                dep_z_d = request.departure_zone
                emitted_d = 0
                _new_pl_d = object.__new__
                if visibility_polygon is None and polygon is not None:
                    visibility_polygon = polygon.intersection(Point(request.anchor).buffer(
                        3 * request.max_distance + request.width + request.height))
                # Process Rust-cleared rows in chunks of 256, stopping as soon as candidate_limit is met.
                for off in range(0, len(fast_rows), 256):
                    batch = fast_rows[off:off + 256]
                    nb = len(batch)
                    xs_b = np.fromiter((r[1] for r in batch), dtype=np.float64, count=nb)
                    ys_b = np.fromiter((r[2] for r in batch), dtype=np.float64, count=nb)
                    rects_b = shapely.box(xs_b - hw, ys_b - hh, xs_b + hw, ys_b + hh)
                    ok_b = np.ones(nb, dtype=bool)
                    m_flags = [i for i, r in enumerate(batch) if r[4]]
                    if m_flags:
                        mi = np.asarray(m_flags, dtype=np.intp)
                        mr = rects_b[mi]
                        mok = shapely.covers(bounds, mr)
                        if region is not None:
                            mok &= shapely.covers(region, mr)
                        ok_b[mi] = mok
                    el_b = np.flatnonzero(ok_b)
                    if not len(el_b):
                        continue
                    er_b = rects_b[el_b]
                    gap_b = shapely.distance(er_b, own_d)
                    assoc_b = gap_b <= request.no_leader_distance
                    if np.any(assoc_b):
                        ex_b = xs_b[el_b]
                        ey_b = ys_b[el_b]
                        sub_b = np.flatnonzero(assoc_b)
                        for p_idx, other_p in enumerate(peers_d):
                            if not len(sub_b):
                                break
                            px0, py0, px1, py1 = peer_bounds_d[p_idx]
                            sx = ex_b[sub_b]
                            sy = ey_b[sub_b]
                            max_need = float(np.max(gap_b[sub_b])) + margin_d
                            dx_lo = np.maximum(0.0, np.maximum(px0 - (sx + hw), (sx - hw) - px1))
                            dy_lo = np.maximum(0.0, np.maximum(py0 - (sy + hh), (sy - hh) - py1))
                            near_sub = np.flatnonzero((dx_lo * dx_lo + dy_lo * dy_lo) <= max_need * max_need + 1e-12)
                            if not len(near_sub):
                                continue
                            chk = sub_b[near_sub]
                            pd = shapely.distance(er_b[chk], other_p)
                            fail = chk[(gap_b[chk] + margin_d) >= pd]
                            if len(fail):
                                assoc_b[fail] = False
                                sub_b = np.flatnonzero(assoc_b)
                    tied_b = np.flatnonzero(~assoc_b & (gap_b <= request.no_leader_distance))
                    if len(tied_b):
                        assoc_b[tied_b] |= _center_j_association(er_b[tied_b], request, own_d, peers_d, margin_d, visibility_polygon)
                    for pos in np.flatnonzero(assoc_b):
                        ri = int(el_b[pos])
                        dist_val = batch[ri][0]
                        cx = float(xs_b[ri])
                        cy = float(ys_b[ri])
                        pl = _new_pl_d(PlacedLabel)
                        pl.key = key_d
                        pl.text = text_d
                        pl.center = (cx, cy)
                        pl.height = h_d
                        pl.width = w_d
                        pl.rotation = 0
                        pl.box = rects_b[ri]
                        pl.leader = None
                        pl.distance = dist_val
                        pl.departure_zone = dep_z_d
                        pl.leader_tail = None
                        pl.box_bounds = (cx - hw, cy - hh, cx + hw, cy + hh)
                        pl.leader_bounds = None
                        yield pl
                        emitted_d += 1
                        if candidate_limit and emitted_d >= candidate_limit:
                            return
                return

            # Hoist tie-break state ONCE per request (eliminates 40,000+ per-candidate overhead)
            tie_ready = False
            own_x = own_y = margin = diag_wh = cos10 = 0.0
            peers_xy = ()
            ring_rg = None
            tie_fallback_poly = None
            if association is not None:
                own, peers, margin = association
                if (
                    (request.association_group or '').startswith('boundary_points:')
                    and isinstance(own, Point)
                    and all(isinstance(other, Point) for other in peers)
                ):
                    tie_ready = True
                    own_x, own_y = float(own.x), float(own.y)
                    peers_xy = tuple((float(other.x), float(other.y)) for other in peers)
                    diag_wh = hypot(request.width, request.height)
                    cos10 = cos(radians(10.0))
                    if polygon is not None:
                        ring_rg = get_rust_geom(polygon)
                        if ring_rg is None:
                            tie_fallback_poly = (
                                visibility_polygon
                                if visibility_polygon is not None
                                else polygon.intersection(own.buffer(3 * request.max_distance + request.width + request.height))
                            )

            def _fast_tie_ok(cx, cy):
                if not tie_ready:
                    return False
                dx = own_x - cx
                dy = own_y - cy
                dist = hypot(dx, dy)
                if dist <= 1e-9:
                    return False
                if polygon is not None:
                    if ring_rg is not None:
                        if not ring_rg.seg_clear(own_x, own_y, cx, cy, 1e-7):
                            return False
                    elif LineString([(own_x, own_y), (cx, cy)]).intersection(tie_fallback_poly).length > 1e-7:
                        return False
                for px, py in peers_xy:
                    pdx = px - cx
                    pdy = py - cy
                    pdist = hypot(pdx, pdy)
                    clear = (dist + margin) < pdist
                    if clear and pdist <= (dist + diag_wh + 2.0 * margin):
                        clear = (dx * pdx + dy * pdy) < (cos10 * dist * pdist)
                    if not clear:
                        if polygon is not None:
                            if ring_rg is not None:
                                if not ring_rg.seg_clear(px, py, cx, cy, 1e-7):
                                    continue
                            elif LineString([(px, py), (cx, cy)]).intersection(tie_fallback_poly).length > 1e-7:
                                continue
                        return False
                return True

            kept = []
            need_any_multi = False
            for distance, cx, cy, need_tie, need_multi in fast_rows:
                if need_tie and association is not None:
                    if not _fast_tie_ok(cx, cy):
                        continue
                kept.append((distance, cx, cy, need_multi))
                if need_multi:
                    need_any_multi = True
                elif candidate_limit and not need_any_multi and len(kept) >= candidate_limit:
                    break

            if not kept:
                return

            if need_any_multi:
                xs_all = np.fromiter((r[1] for r in kept), dtype=np.float64, count=len(kept))
                ys_all = np.fromiter((r[2] for r in kept), dtype=np.float64, count=len(kept))
                rects_all = shapely.box(xs_all - hw, ys_all - hh, xs_all + hw, ys_all + hh)
                multi_idx = np.fromiter((i for i, r in enumerate(kept) if r[3]), dtype=np.intp)
                ok_mask = np.ones(len(kept), dtype=bool)
                m_rects = rects_all[multi_idx]
                m_ok = shapely.covers(bounds, m_rects)
                if region is not None:
                    m_ok &= shapely.covers(region, m_rects)
                ok_mask[multi_idx] = m_ok
                valid_idx = np.flatnonzero(ok_mask)
                if spread_limit and len(valid_idx) > spread_limit:
                    near = max(1, spread_limit // 4)
                    pick = set(range(near)) | set(
                        np.linspace(near, len(valid_idx) - 1, spread_limit - near, dtype=int).tolist()
                    )
                    if seeded_centers:
                        pick.update(
                            pos for pos, vi in enumerate(valid_idx)
                            if (kept[vi][1], kept[vi][2]) in seeded_centers
                        )
                    indices = [int(valid_idx[pos]) for pos in sorted(pick)]
                else:
                    indices = [int(v) for v in valid_idx]
                rects = rects_all
            else:
                n_kept = len(kept)
                if spread_limit and n_kept > spread_limit:
                    near = max(1, spread_limit // 4)
                    pick = set(range(near)) | set(
                        np.linspace(near, n_kept - 1, spread_limit - near, dtype=int).tolist()
                    )
                    if seeded_centers:
                        pick.update(i for i, r in enumerate(kept) if (r[1], r[2]) in seeded_centers)
                    kept = [kept[i] for i in sorted(pick)]
                    n_kept = len(kept)
                xs = np.fromiter((r[1] for r in kept), dtype=np.float64, count=n_kept)
                ys = np.fromiter((r[2] for r in kept), dtype=np.float64, count=n_kept)
                rects = shapely.box(xs - hw, ys - hh, xs + hw, ys + hh)
                indices = range(n_kept)

            key = request.key
            text = request.text
            h_req = request.height
            w_req = request.width
            dep_z = request.departure_zone
            emitted = 0
            _new_pl = object.__new__
            for idx in indices:
                distance, cx, cy, _ = kept[idx]
                pl = _new_pl(PlacedLabel)
                pl.key = key
                pl.text = text
                pl.center = (cx, cy)
                pl.height = h_req
                pl.width = w_req
                pl.rotation = 0
                pl.box = rects[idx]
                pl.leader = None
                pl.distance = distance
                pl.departure_zone = dep_z
                pl.leader_tail = None
                pl.box_bounds = (cx - hw, cy - hh, cx + hw, cy + hh)
                pl.leader_bounds = None
                yield pl
                emitted += 1
                if candidate_limit and emitted >= candidate_limit:
                    return
            return
    if visibility_polygon is None and polygon is not None and association is not None:
        visibility_polygon=polygon.intersection(Point(request.anchor).buffer(
            3*request.max_distance+request.width+request.height))
    centers = iter(_centers(request, clearance))
    for geometry in (bounds, region, polygon):
        if geometry is not None:
            shapely.prepare(geometry)
    peer_bounds = None
    if association is not None:
        _, _peers_init, _ = association
        peer_bounds = tuple(p.bounds for p in _peers_init)
    while chunk := list(islice(centers, 256)):
        xy = np.asarray([center for _, center in chunk])
        rectangles = shapely.box(xy[:, 0]-request.width/2, xy[:, 1]-request.height/2,
                                xy[:, 0]+request.width/2, xy[:, 1]+request.height/2)
        valid = shapely.covers(bounds, rectangles)
        if region is not None:
            valid &= shapely.covers(region, rectangles)
        if polygon is not None:
            valid &= ~shapely.intersects(polygon, rectangles)
        eligible = np.flatnonzero(valid)
        if not len(eligible):
            continue
        # Run prepared STRtree obstacle filtering BEFORE costly MultiLineString/GC association distance checks.
        contacts = obstacle_tree.query(rectangles[eligible])
        if contacts.size:
            geometries = obstacle_tree.geometries
            shapely.prepare(geometries[np.unique(contacts[1])])
            hits = shapely.intersects(geometries[contacts[1]], rectangles[eligible[contacts[0]]])
            valid[eligible[contacts[0][hits]]] = False
            eligible = np.flatnonzero(valid)
            if not len(eligible):
                continue
        if association is not None:
            own, peers, margin = association
            el_rects = rectangles[eligible]
            gap = shapely.distance(el_rects, own)
            associated = gap <= request.no_leader_distance
            if np.any(associated):
                el_xy = xy[eligible]
                hw_a = request.width * 0.5
                hh_a = request.height * 0.5
                sub = np.flatnonzero(associated)
                for p_idx, other in enumerate(peers):
                    if not len(sub):
                        break
                    px0, py0, px1, py1 = peer_bounds[p_idx]
                    sub_xy = el_xy[sub]
                    max_need = float(np.max(gap[sub])) + margin
                    dx_lo = np.maximum(0.0, np.maximum(px0 - (sub_xy[:, 0] + hw_a), (sub_xy[:, 0] - hw_a) - px1))
                    dy_lo = np.maximum(0.0, np.maximum(py0 - (sub_xy[:, 1] + hh_a), (sub_xy[:, 1] - hh_a) - py1))
                    near_sub = np.flatnonzero((dx_lo * dx_lo + dy_lo * dy_lo) <= max_need * max_need + 1e-12)
                    if not len(near_sub):
                        continue
                    chk = sub[near_sub]
                    pd = shapely.distance(el_rects[chk], other)
                    fail = chk[(gap[chk] + margin) >= pd]
                    if len(fail):
                        associated[fail] = False
                        sub = np.flatnonzero(associated)
            tied = np.flatnonzero(~associated & (gap <= request.no_leader_distance))
            if len(tied):
                associated[tied] |= _center_j_association(el_rects[tied], request, own, peers, margin, visibility_polygon)
            valid[eligible] &= associated
        for index in np.flatnonzero(valid):
            distance, center = chunk[index]
            yield PlacedLabel(request.key, request.text, center, request.height, request.width,
                              0, rectangles[index], None, distance, request.departure_zone, None)


def _candidates(request, obstacle_tree, buffered, bounds, clearance, peer_anchors=(), obstacle_context=None, candidate_limit=0):
    if not request.allow_leader and not request.rotation:
        yield from _unled_candidates(request, obstacle_tree, bounds, clearance, peer_anchors,
                                     obstacle_context=obstacle_context, candidate_limit=candidate_limit)
        return
    anchor = Point(request.anchor)
    own_covered = {i: buffered[i].covers(anchor) for i in request.own_obstacles}
    departure_size = _departure_size(request, buffered, own_covered, clearance)
    routing_guides = {}
    association=_association_context(request,peer_anchors,clearance) if request.no_leader_distance>0 else None
    prepared_bounds = prep(bounds)
    prepared_region = prep(request.allowed_region) if request.allowed_region is not None else None
    ring_polygon = None
    if request.peripheral_ring is not None:
        ring = request.peripheral_ring
        ring_polygon = ring if ring.geom_type == "Polygon" else Polygon(ring.coords)
    prepared_ring = prep(ring_polygon) if ring_polygon is not None else None
    for distance, center in _centers(request, clearance):
        rectangle = box(center[0] - request.width / 2, center[1] - request.height / 2,
                        center[0] + request.width / 2, center[1] + request.height / 2)
        if request.rotation:
            rectangle=rotate(rectangle,request.rotation,origin=center)
        if not prepared_bounds.covers(rectangle):
            continue
        if prepared_region is not None and not prepared_region.covers(rectangle):
            continue
        if prepared_ring is not None and prepared_ring.intersects(rectangle):
            continue  # Even an accidentally broad allowed_region cannot put text inside this ring.
        if len(obstacle_tree.query(rectangle, predicate="intersects")):
            continue
        near = near_anchor_association_valid(rectangle, request, peer_anchors, clearance,association)
        if not request.allow_leader and request.no_leader_distance > 0 and not near:
            continue
        end=nearest_points(anchor,rectangle)[1] if request.allow_leader else None
        gap=anchor.distance(end) if end is not None else 0
        if request.allow_leader and request.no_leader_distance > 0 and not near and gap == 0:
            continue  # An ambiguous label covering its anchor has no drawable leader.
        leader = (LineString([anchor, end]) if request.allow_leader and
                  (gap > clearance or request.no_leader_distance > 0) and not near else None)
        leaders = [None] if leader is None else _leader_options(
            anchor, end, rectangle, request, obstacle_tree, buffered, prepared_bounds, clearance,
            own_covered, departure_size, routing_guides)
        for route in leaders:
            yield PlacedLabel(request.key, request.text, center, request.height,
                              request.width, request.rotation, rectangle, route, distance, request.departure_zone,
                              _departure_remainder(route, anchor, request.departure_zone)
                              if route is not None and request.departure_zone is not None else None)


def _bounds_close(first,second,clearance):
    dx=max(first[0]-second[2],second[0]-first[2],0)
    dy=max(first[1]-second[3],second[1]-first[3],0)
    return dx*dx+dy*dy<=clearance*clearance


def _conflicts(a, b, clearance):
    ab = a.box_bounds
    bb = b.box_bounds
    dx = ab[0] - bb[2]
    if bb[0] - ab[2] > dx:
        dx = bb[0] - ab[2]
    if dx < 0.0:
        dx = 0.0
    dy = ab[1] - bb[3]
    if bb[1] - ab[3] > dy:
        dy = bb[1] - ab[3]
    if dy < 0.0:
        dy = 0.0
    if dx * dx + dy * dy <= clearance * clearance:
        if not a.rotation and not b.rotation or a.box.distance(b.box) <= clearance:
            return True
    al = a.leader
    bl = b.leader
    if al is None and bl is None:
        return False
    if bl is not None and _bounds_close(ab, b.leader_bounds, clearance):
        if a.box.distance(bl) <= clearance:
            return True
    if al is not None and _bounds_close(a.leader_bounds, bb, clearance):
        if al.distance(b.box) <= clearance:
            return True
    return (al is not None and bl is not None
            and _bounds_close(a.leader_bounds, b.leader_bounds, clearance) and leaders_conflict(a, b, clearance))


def _aabb_point_distance(b, px, py):
    dx = max(b[0] - px, px - b[2], 0.0)
    dy = max(b[1] - py, py - b[3], 0.0)
    return hypot(dx, dy)


class LayoutContext:
    """Explicit, per-trial obstacle snapshot; never shared across parcels."""

    def __init__(self, obstacles, clearance):
        if not isfinite(clearance) or clearance < 0:
            raise ValueError("clearance must be finite and nonnegative")
        from rust_accel import buffer_cached
        self.obstacles = tuple(obstacles)
        self.clearance = clearance
        self.buffered = [buffer_cached(g, clearance, 4) if clearance else g for g in self.obstacles]
        self.tree = STRtree(self.buffered)
        self._rust_scene = None

    def get_rust_scene(self):
        if self._rust_scene is None:
            from rust_accel import build_rust_scene
            self._rust_scene = build_rust_scene(self.buffered)
        return self._rust_scene

    def extend(self, obstacles):
        """Append changing text obstacles while reusing the source buffers."""
        from rust_accel import buffer_cached
        extra=tuple(obstacles)
        context=object.__new__(LayoutContext)
        context.obstacles=self.obstacles+extra
        context.clearance=self.clearance
        extra_buf = [buffer_cached(g, self.clearance, 4) if self.clearance else g for g in extra]
        context.buffered=self.buffered+extra_buf
        context.tree=STRtree(context.buffered)
        if self._rust_scene is not None:
            from rust_accel import extend_rust_scene
            context._rust_scene = extend_rust_scene(self._rust_scene, extra_buf)
        else:
            context._rust_scene = None
        return context

    def require_match(self, obstacles, clearance):
        # Shapely geometries are immutable. Identity also preserves obstacle indices.
        if clearance != self.clearance or len(obstacles) != len(self.obstacles) or any(
                a is not b for a, b in zip(obstacles, self.obstacles)):
            raise ValueError("layout context does not match obstacles or clearance")


def layout_labels(requests, obstacles, bounds, clearance, search_rounds=3, candidate_limit=0, improve_budget=0,
                  association_context=None, obstacle_context=None, initial_placements=(),pair_conflicts=None,
                  candidate_spread=False):
    """Return (placed, unplaced), where unplaced contains {key, reason} dicts.

    Text boxes keep ``clearance`` from all obstacles, labels and leader lines.
    No implicit escape distance is used. Explicit own obstacles permit only
    departure from their anchor-connected intersection. All other obstacles
    and re-entry are forbidden. Allowed regions constrain the entire text box.
    Search reorders equal-priority labels deterministically and retains the
    best complete solution; it does not move anchors or shrink text.
    """
    from rust_accel import HAS_RUST, is_ring_cached, is_valid_cached, pref_centers_finite_cached, ring_to_poly_cached
    if not isfinite(clearance) or clearance < 0:
        raise ValueError("clearance must be finite and nonnegative")
    if bounds.is_empty or not is_valid_cached(bounds):
        raise ValueError("bounds must be a valid nonempty geometry")
    if not isinstance(search_rounds, int) or not 1 <= search_rounds <= 3:
        raise ValueError("search_rounds must be an integer from 1 to 3")
    requests = list(requests)
    association_context = requests if association_context is None else list(association_context)
    if len({r.key for r in requests}) != len(requests):
        raise ValueError("label keys must be unique")
    obstacles = list(obstacles)
    context = obstacle_context if obstacle_context is not None else LayoutContext(obstacles, clearance)
    context.require_match(obstacles, clearance)
    buffered, obstacle_tree = context.buffered, context.tree
    pools, invalid = {}, {}
    for request in requests:
        values = (*request.anchor, request.width, request.height,
                  request.rotation, request.max_distance, *request.preferred_angles,
                  request.no_leader_distance, request.position_step)
        if (not all(isfinite(v) for v in values) or not pref_centers_finite_cached(request.preferred_centers)
                or request.width <= 0
                or request.height <= 0 or request.max_distance < 0 or request.no_leader_distance < 0
                or request.position_step < 0 or request.leader_style not in ('legacy','oblique')
                or not request.preferred_angles):
            invalid[request.key] = "invalid dimensions or candidate settings"
            continue
        if any(not isinstance(i, int) or not 0 <= i < len(obstacles) for i in
               (*request.own_obstacles, *request.departure_obstacles, *request.crossing_obstacles)):
            raise ValueError("own_obstacles must contain original obstacle indices")
        region = request.allowed_region
        if region is not None and (region.is_empty or not is_valid_cached(region)):
            invalid[request.key] = "allowed_region is empty or invalid"
            continue
        if request.peripheral_ring is not None:
            ring = request.peripheral_ring
            line = ring.exterior if ring.geom_type == "Polygon" else ring
            rpoly = ring_to_poly_cached(line)
            if not is_ring_cached(line) or rpoly is None or not is_valid_cached(rpoly) or region is None:
                invalid[request.key] = "peripheral_ring requires a closed valid ring and explicit allowed_region"
                continue
        peers = association_peers(request, association_context)
        seeded_for_req = (
            {tuple(p.center) for p in initial_placements if p.key == request.key}
            if (candidate_limit and candidate_spread)
            else None
        )
        if (
            candidate_limit
            and candidate_spread
            and not request.allow_leader
            and not request.rotation
            and HAS_RUST
        ):
            pools[request.key] = list(
                _unled_candidates(
                    request, obstacle_tree, bounds, clearance, peers,
                    obstacle_context=context, candidate_limit=0,
                    spread_limit=candidate_limit, seeded_centers=seeded_for_req,
                )
            )
        else:
            candidates = _candidates(request, obstacle_tree, buffered, bounds, clearance, peers,
                                     obstacle_context=context,
                                     candidate_limit=(0 if candidate_spread else candidate_limit))
            if candidate_limit and candidate_spread:
                all_candidates=list(candidates)
                if len(all_candidates)>candidate_limit:
                    near=max(1,candidate_limit//4)
                    indices=set(range(near))|set(np.linspace(near,len(all_candidates)-1,candidate_limit-near,dtype=int))
                    indices.update(i for i,p in enumerate(all_candidates) if tuple(p.center) in seeded_for_req)
                    pools[request.key]=[all_candidates[i] for i in sorted(indices)]
                else:pools[request.key]=all_candidates
            else:
                pools[request.key] = list(islice(candidates, candidate_limit)) if candidate_limit else list(candidates)
        if request.no_leader_distance:
            centers={tuple(center) for center in request.preferred_centers}
            buckets={}
            for center in centers:
                bucket=(floor(center[0]/1e-7),floor(center[1]/1e-7))
                buckets.setdefault(bucket,[]).append(center)
            def preferred(center):
                if tuple(center) in centers:return True
                x,y=floor(center[0]/1e-7),floor(center[1]/1e-7)
                return any(hypot(center[0]-xy[0],center[1]-xy[1])<1e-8
                    for dx in (-1,0,1) for dy in (-1,0,1) for xy in buckets.get((x+dx,y+dy),()))
            ax, ay = float(request.anchor[0]), float(request.anchor[1])
            anchor_pt = Point(ax, ay)
            pools[request.key].sort(key=lambda p: (
                p.leader is not None,
                not preferred(p.center),
                _aabb_point_distance(p.box_bounds, ax, ay) if not p.rotation else p.box.distance(anchor_pt),
            ))
    priorities = sorted({r.priority for r in requests}, reverse=True)
    lookup = {r.key: r for r in requests}
    def placements_conflict(first,second):
        return _conflicts(first,second,clearance) or (pair_conflicts is not None and pair_conflicts(first,second))
    def solution_score(placed):
        return (sum(lookup[p.key].critical for p in placed), sum(lookup[p.key].required for p in placed),
                tuple(sum(lookup[p.key].priority == priority for p in placed) for priority in priorities),
                len(placed), -sum(p.distance for p in placed))
    rust_best = None
    if pair_conflicts is None:
        from rust_accel import solve_layout_fast
        rust_best = solve_layout_fast(requests, pools, set(), initial_placements, clearance, search_rounds, improve_budget)
    if rust_best is not None:
        best = rust_best
    else:
        c2 = clearance * clearance
        all_unrotated_unled = all(
            (not cand.rotation and cand.leader is None)
            for pool in pools.values() for cand in pool
        )
        pool_arrays = {}
        vec_pair_fn = getattr(pair_conflicts, '_vec_against_one', None) if pair_conflicts is not None else None
        if all_unrotated_unled:
            for k, pool in pools.items():
                if pool:
                    bb = np.asarray([p.box_bounds for p in pool], dtype=np.float64)
                    cc = np.asarray([p.center for p in pool], dtype=np.float64)
                    pool_arrays[k] = (bb[:, 0], bb[:, 1], bb[:, 2], bb[:, 3], cc[:, 0], cc[:, 1])
        conflict_vec_cache = {}

        def get_conflict_vec(target_key, other_key, other_idx):
            ck = (target_key, other_key, other_idx)
            arr = conflict_vec_cache.get(ck)
            if arr is not None:
                return arr
            t_pool = pools.get(target_key, ())
            n_t = len(t_pool)
            if n_t == 0:
                arr = np.zeros(0, dtype=bool)
                conflict_vec_cache[ck] = arr
                return arr
            other = pools[other_key][other_idx]
            if all_unrotated_unled:
                x0, y0, x1, y1, cx, cy = pool_arrays[target_key]
                ox0, oy0, ox1, oy1 = other.box_bounds
                dx = np.maximum(np.maximum(x0 - ox1, ox0 - x1), 0.0)
                dy = np.maximum(np.maximum(y0 - oy1, oy0 - y1), 0.0)
                mask = (dx * dx + dy * dy) <= c2
                if pair_conflicts is not None:
                    rem_idx = np.flatnonzero(~mask)
                    if len(rem_idx):
                        if vec_pair_fn is not None:
                            mask[rem_idx] = vec_pair_fn(target_key, cx[rem_idx], cy[rem_idx], other_key, other.center)
                        else:
                            for ri in rem_idx:
                                if pair_conflicts(t_pool[ri], other):
                                    mask[ri] = True
            else:
                mask = np.fromiter((placements_conflict(cand, other) for cand in t_pool), dtype=bool, count=n_t)
            conflict_vec_cache[ck] = mask
            return mask

        cand_idx_map = {k: {id(p): i for i, p in enumerate(pool)} for k, pool in pools.items()}
        seed=[]
        for label in initial_placements:
            candidate=next((p for p in pools.get(label.key,()) if p.center==label.center),None)
            if candidate is not None and not any(placements_conflict(candidate,other) for other in seed):seed.append(candidate)
        seed_keys={p.key for p in seed}
        best, best_score = seed, solution_score(seed) if seed else None
        for turn in range(search_rounds):
            order = sorted(enumerate(requests), key=lambda pair: (
                not pair[1].critical, not pair[1].required, -pair[1].priority,
                len(pools.get(pair[1].key, [])) if turn == 2 else 0,
                -pair[0] if turn == 1 else pair[0]))
            placed_idx = []
            for _, request in order:
                rk = request.key
                pool = pools.get(rk, ())
                if not pool:
                    continue
                if not placed_idx:
                    placed_idx.append((rk, 0))
                    continue
                blocked = np.zeros(len(pool), dtype=bool)
                for ok, oi in placed_idx:
                    blocked |= get_conflict_vec(rk, ok, oi)
                    if blocked.all():
                        break
                if not blocked.all():
                    placed_idx.append((rk, int(np.argmin(blocked))))
            placed = [pools[rk][ci] for rk, ci in placed_idx]
            score = solution_score(placed)
            if (best_score is None or score > best_score) and seed_keys.issubset({p.key for p in placed}):
                best, best_score = placed, score
            if len(best) == len(requests):
                break
        if improve_budget:
            state_idx = {p.key: cand_idx_map[p.key][id(p)] for p in best}
            remaining = [improve_budget]
            max_conf_depth = 3 if seed else 2

            def augment(key, current_idx, depth, visiting):
                if remaining[0] <= 0:
                    return None
                remaining[0] -= 1
                pool = pools.get(key, ())
                n_p = len(pool)
                if n_p == 0:
                    return None
                cur_items = list(current_idx.items())
                if not cur_items:
                    result = dict(current_idx)
                    result[key] = 0
                    return result
                key_prio = lookup[key].priority
                counts = np.zeros(n_p, dtype=np.int16)
                forbidden = np.zeros(n_p, dtype=bool)
                masks = []
                for ok, oi in cur_items:
                    m = get_conflict_vec(key, ok, oi)
                    masks.append((ok, m))
                    counts += m
                    if ok in visiting or lookup[ok].priority > key_prio:
                        forbidden |= m
                free = np.flatnonzero(counts == 0)
                if free.size:
                    result = dict(current_idx)
                    result[key] = int(free[0])
                    return result
                if not depth:
                    return None
                eligible = np.flatnonzero((~forbidden) & (counts <= max_conf_depth))
                if not eligible.size:
                    return None
                # Stable sort by conflict count matching original sorted(choices, key=lambda item: item[0])[:16]
                elig_counts = counts[eligible]
                order_idx = eligible[np.argsort(elig_counts, kind='mergesort')][:16]
                for ci in order_idx:
                    ci_int = int(ci)
                    conflicts = [ok for ok, m in masks if m[ci_int]]
                    trial = {k: v for k, v in current_idx.items() if k not in conflicts}
                    trial[key] = ci_int
                    for conflict in conflicts:
                        trial = augment(conflict, trial, depth - 1, visiting | {key})
                        if trial is None:
                            break
                    if trial is not None:
                        return trial
                return None

            pending = sorted((r.key for r in requests if r.key not in state_idx), key=lambda k: len(pools.get(k, ())))
            for key in pending:
                result = augment(key, state_idx, 5 if seed else 3, {key})
                if result is not None:
                    state_idx = result
            best = [pools[k][ci] for k, ci in state_idx.items()]
    selected = {p.key for p in best}
    unplaced = [{"key": r.key, "reason": invalid.get(r.key,
                 "no collision-free candidate within constraints after deterministic search"),
                 "required": r.required} for r in requests if r.key not in selected]
    return best, unplaced
