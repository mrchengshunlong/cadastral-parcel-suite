"""Traceable neighbor summaries and junction locks; no source edits."""
import math

from shapely.geometry import LineString, Point
from shapely.ops import linemerge, unary_union

from settings import field_value, owner_text


def line_parts(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type in ("LineString", "LinearRing"):
        return [LineString(geometry.coords)]
    return [line for item in getattr(geometry, "geoms", ()) for line in line_parts(item)]


def junction_locks(geometry, context, tolerance):
    """Lock observed contact changes to existing source vertices only."""
    parts = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    locks, unresolved = {}, []
    observed = {}
    if "junctions" in context:
        for junction in context["junctions"]:
            key = (junction["part"], junction["ring"])
            index = junction.get("source_vertex_index")
            if index is not None:
                locks.setdefault(key, set()).add(index)
            else:
                unresolved.append({**junction, "reason": "observed junction is not a source vertex; source not split"})
    for contact in context["contacts"]:
        if contact["relation"] not in ('shared_edge', 'inside_hole') or not contact.get('confirmed', True):
            continue
        key = (contact["part"], contact["ring"])
        polygon = parts[key[0]]
        ring = polygon.exterior if key[1] == 0 else polygon.interiors[key[1] - 1]
        coords = list(ring.coords)[:-1]
        lines = line_parts(contact["contact_geometry"])
        if not lines:
            continue
        merged = unary_union(lines)
        if merged.geom_type == "MultiLineString":
            merged = linemerge(merged)
        for line in line_parts(merged):
            if line.is_ring:
                continue
            for endpoint in (line.coords[0], line.coords[-1]):
                index = min(range(len(coords)), key=lambda i: math.dist(coords[i], endpoint))
                gap = math.dist(coords[index], endpoint)
                if gap <= tolerance:
                    if 'junctions' not in context:
                        locks.setdefault(key, set()).add(index)
                    observed.setdefault((key, index), set()).add(contact['oid'])
                else:
                    unresolved.append({"oid": contact["oid"], "part": key[0], "ring": key[1],
                                       "junction": endpoint, "nearest_vertex_distance_m": gap,
                                       "reason": "junction is not an existing source vertex; source not split"})
    for (key, index), neighbor_oids in observed.items():
        if len(neighbor_oids) >= 2:
            locks.setdefault(key, set()).add(index)
    return locks, unresolved


def summarize_adjoining(geometry, features, context, profile, main):
    """Local outward-normal grouping is a geometric draft, not field evidence.

    Every shared segment contributes its length to a direction; an adjoining
    parcel may appear in several directions. Hole owners are listed separately.
    Declared source four-sides strings are preserved without overwriting them.
    """
    lookup = {feature["oid"]: feature for feature in features}
    polygons = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    directions = {key: {} for key in ("east", "south", "west", "north")}
    holes, uncertain = [], []
    for contact in context["contacts"]:
        item = lookup[contact["oid"]]
        name = owner_text(item, profile)
        identity = {"oid": item["oid"], "owner": field_value(item, profile, "owner"), "display_name": name}
        if contact["relation"] == "inside_hole":
            holes.append({**identity, "part": contact["part"], "ring": contact["ring"],
                          "relation": "inside_hole_spatial_relation"})
            continue
        if contact["relation"] != "shared_edge":
            uncertain.append({**identity, "relation": contact["relation"], "gap_m": contact["near_gap_m"]})
            continue
        polygon = polygons[contact["part"]]
        boundary = LineString(polygon.exterior.coords)
        ccw = polygon.exterior.is_ccw
        for shared in line_parts(contact["contact_geometry"]):
            coords = list(shared.coords)
            for a, b in zip(coords, coords[1:]):
                length = math.dist(a, b)
                if length <= 1e-9:
                    continue
                midpoint = Point((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                distance = boundary.project(midpoint)
                step = min(length / 4, boundary.length / 1000)
                p = boundary.interpolate((distance - step) % boundary.length)
                q = boundary.interpolate((distance + step) % boundary.length)
                dx, dy = q.x - p.x, q.y - p.y
                nx, ny = (dy, -dx) if ccw else (-dy, dx)
                direction = ("east" if nx >= 0 else "west") if abs(nx) >= abs(ny) else ("north" if ny >= 0 else "south")
                bucket = directions[direction].setdefault(item["oid"], {**identity, "shared_length_m": 0.0})
                bucket["shared_length_m"] += length
    declared = {direction: main["attributes"].get(field) if field else None
                for direction, field in profile["fields"]["four_sides"].items()}
    return {"declared_source_four_sides": declared,
            "geometric_four_sides_draft": {key: list(value.values()) for key, value in directions.items()},
            "hole_owners": holes, "unconfirmed_contacts": uncertain,
            "method": "length-weighted local outward normals, four cardinal bins",
            "status": "geometric review aid; does not overwrite declared source four-sides",
            "empty_direction_meaning": "no confirmed shared-edge evidence; no invented road/owner"}
