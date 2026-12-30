"""Retain reference numbers and add explicitly provisional inner-ring numbers.

Coordinate agreement within 1 mm is only an engineering matching convention;
it does not certify a legal boundary point. Source geometry is never changed.
"""
from copy import deepcopy
from math import dist, isfinite
import re

from shapely.geometry import LineString, MultiPolygon, Point, Polygon

from thinning import select_control_vertices


MATCH_TOLERANCE = 0.001


def _membership(point, part, role, ring, coordinates):
    membership = {"part": part, "role": role, "ring": ring}
    closest = min(range(len(coordinates)), key=lambda i: dist(coordinates[i], point["xy"]))
    gap = dist(coordinates[closest], point["xy"])
    membership["vertex_index"] = closest if gap <= MATCH_TOLERANCE else None
    membership["nearest_vertex_distance_m"] = gap
    memberships = point.setdefault("ring_memberships", [])
    if not any((m["part"], m["ring"]) == (part, ring) for m in memberships):
        memberships.append(membership)
    # The first actual ring membership supplies backwards-compatible rendering
    # metadata; all memberships remain available for shared-coordinate points.
    if len(memberships) == 1:
        for key in ("part", "role", "ring", "vertex_index", "nearest_vertex_distance_m"):
            point[key] = membership[key]


def merge_reference_with_hole_candidates(geometry, reference_points, tolerance,
                                         prefix="J", direction="clockwise"):
    """Return (copied retained references + new hole candidates, report).

    Existing names and coordinates stay exact, including references that do not
    match any ring. Only holes receive new numbers. Each hole's source-vertex
    candidates start nearest its bounding-box northwest corner; numbering can
    follow source, clockwise, or counterclockwise order without reversing source
    geometry. Partial reference numbering is retained rather than renumbered.

    New numbers follow the largest existing ``prefix`` + integer globally; T
    numbers do not advance J numbers. Candidates within 1 mm of any existing
    output point reuse that point's name, including across rings and parts.
    Existing different-name coordinate aliases are preserved and reported.
    Duplicate reference names with different exact coordinates are rejected.
    """
    if not isinstance(geometry, (Polygon, MultiPolygon)) or geometry.is_empty or not geometry.is_valid:
        raise ValueError("geometry must be a valid nonempty Polygon/MultiPolygon")
    if not isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be finite and nonnegative")
    if not isinstance(prefix, str) or not prefix or prefix.strip() != prefix:
        raise ValueError("prefix must be a nonempty string without outer whitespace")
    if direction not in ("source", "clockwise", "counterclockwise"):
        raise ValueError("direction must be source, clockwise, or counterclockwise")
    points, names, duplicate_names, aliases = [], {}, [], []
    maximum = 0
    pattern = re.compile(re.escape(prefix) + r"(\d+)\Z")
    for original in reference_points:
        point = deepcopy(original)
        name, xy = point.get("name"), point.get("xy")
        if (not isinstance(name, str) or not name.strip() or xy is None or len(xy) != 2
                or not all(isfinite(value) for value in xy)):
            raise ValueError("each reference requires a name and finite XY pair")
        if name in names:
            if tuple(xy) != tuple(names[name]["xy"]):
                raise ValueError("duplicate reference name has different coordinates: " + name)
            duplicate_names.append(name)
            continue
        for previous in points:
            if dist(previous["xy"], xy) <= MATCH_TOLERANCE:
                aliases.append({"names": [previous["name"], name],
                                "distance_m": dist(previous["xy"], xy),
                                "action": "both supplied reference names retained; no new number here"})
        point.setdefault("source", "reference_table")
        point.setdefault("trial_candidate", False)
        point.setdefault("numbering_source", "retained_reference")
        names[name] = point
        points.append(point)
        match = pattern.fullmatch(name)
        if match:
            maximum = max(maximum, int(match.group(1)))
    reference_count = len(points)
    next_number = maximum + 1
    rings_report, unmatched, reused = [], [], []
    parts = [geometry] if isinstance(geometry, Polygon) else list(geometry.geoms)
    for part_index, part in enumerate(parts):
        for ring_index, ring in enumerate([part.exterior] + list(part.interiors)):
            role = "outer" if ring_index == 0 else "hole"
            coordinates = list(ring.coords)[:-1]
            boundary = LineString(ring.coords)
            retained = [p for p in points[:reference_count]
                        if boundary.distance(Point(p["xy"])) <= MATCH_TOLERANCE]
            for point in retained:
                _membership(point, part_index, role, ring_index, coordinates)
            source_direction = "counterclockwise" if ring.is_ccw else "clockwise"
            report = {"part": part_index, "role": role, "ring": ring_index,
                "source_winding": source_direction,
                "preserved_reference_names": [p["name"] for p in retained],
                "added_names": [], "reused_names": [], "trial_candidate": False,
                "numbering_source": "reference_only", "start_source_vertex_index": None,
                "numbering_direction": "preserved_reference_order",
                "original_point_count": len(coordinates)}
            if role == "hole":
                locked = []
                for point in retained:
                    nearest = min(range(len(coordinates)), key=lambda i: dist(coordinates[i], point["xy"]))
                    if dist(coordinates[nearest], point["xy"]) <= MATCH_TOLERANCE:
                        locked.append(nearest)
                selected = select_control_vertices(coordinates, tolerance, locked=locked)
                actual_direction = source_direction if direction == "source" else direction
                if source_direction != actual_direction:
                    selected = selected[:1] + list(reversed(selected[1:]))
                report.update(start_source_vertex_index=selected[0],
                    start_xy=coordinates[selected[0]], numbering_direction=actual_direction,
                    requested_direction=direction, selected_source_vertex_indices=selected,
                    direction_scope="candidate traversal only; existing reference numbers unchanged")
                for index in selected:
                    xy = coordinates[index]
                    matches = [p for p in points if dist(p["xy"], xy) <= MATCH_TOLERANCE]
                    if matches:
                        point = min(matches, key=lambda p: dist(p["xy"], xy))
                        report["reused_names"].append(point["name"])
                        reused.append({"name": point["name"], "part": part_index,
                                       "ring": ring_index, "vertex_index": index,
                                       "distance_m": dist(point["xy"], xy)})
                    else:
                        while prefix + str(next_number) in names:
                            next_number += 1
                        point = {"name": prefix + str(next_number), "xy": xy,
                            "source": "trial_hole_thinning", "trial_candidate": True,
                            "numbering_source": "trial_hole_candidate"}
                        next_number += 1
                        names[point["name"]] = point
                        points.append(point)
                        report["added_names"].append(point["name"])
                    _membership(point, part_index, role, ring_index, coordinates)
                report["trial_candidate"] = bool(report["added_names"])
                if report["added_names"]:
                    report["numbering_source"] = ("reference_and_trial_hole_candidates" if retained
                                                  else "trial_hole_candidates")
            members = [p for p in points if any(m["part"] == part_index and m["ring"] == ring_index
                        for m in p.get("ring_memberships", []))]
            report["point_count"] = len(members)
            report["added_count"] = len(report["added_names"])
            report["preserved_reference_count"] = len(retained)
            report["point_names"] = [p["name"] for p in members]
            if role == "hole":
                start_distance = boundary.project(Point(coordinates[selected[0]]))
                forward = source_direction == actual_direction
                report["ordered_names_along_ring"] = [p["name"] for p in sorted(members,
                    key=lambda p: ((boundary.project(Point(p["xy"])) - start_distance)
                                   if forward else (start_distance - boundary.project(Point(p["xy"]))))
                                   % boundary.length)]
            rings_report.append(report)
    for point in points[:reference_count]:
        if not point.get("ring_memberships"):
            unmatched.append({"name": point["name"], "xy": point["xy"],
                "distance_to_geometry_boundary_m": geometry.boundary.distance(Point(point["xy"])),
                "action": "retained exactly; no snapping or renumbering"})
    return points, {"rings": rings_report, "prefix": prefix,
        "direction_convention": direction, "coordinate_match_tolerance_m": MATCH_TOLERANCE,
        "existing_prefix_max": maximum, "next_number": next_number,
        "preserved_reference_count": reference_count,
        "added_candidate_count": len(points) - reference_count,
        "point_count": len(points), "unmatched_reference_points": unmatched,
        "duplicate_identical_reference_names": duplicate_names,
        "existing_reference_coordinate_aliases": aliases, "coordinate_reuses": reused,
        "source_geometry_changed": False,
        "status": "reference retained; added inner-ring numbers are trial candidates, not certified J points"}
