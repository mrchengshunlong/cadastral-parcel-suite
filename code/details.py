"""True-coordinate enlarged details for unresolved labels / intersecting circles.

Details preserve source numbers, geometry and paper symbol sizes. Main-map
placement counts are never rewritten. CAD/font helpers are imported lazily.
"""
import hashlib
import math
from pathlib import Path

from shapely.geometry import LineString, Point, box, mapping
from shapely.ops import unary_union

from labeling import LabelRequest, layout_labels, peripheral_region


def _clip_lines(geometry, frame):
    """Clip each ring independently; never close a clipped open path."""
    parts = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    result = []
    for part, polygon in enumerate(parts):
        for ring, source in enumerate([polygon.exterior, *polygon.interiors]):
            clipped = LineString(source.coords).intersection(frame)
            lines = [clipped] if clipped.geom_type == "LineString" else list(getattr(clipped, "geoms", []))
            for line in lines:
                if line.geom_type == "LineString" and not line.is_empty:
                    coords = list(line.coords)
                    closed = coords[0] == coords[-1]
                    result.append((part, ring, coords[:-1] if closed else coords, closed))
    return result


def _clusters(points, triggered, distance):
    pending, groups = set(triggered), []
    while pending:
        group, queue = [], [min(pending)]
        pending.remove(queue[0])
        while queue:
            index = queue.pop()
            group.append(index)
            neighbors = [j for j in pending if math.dist(points[index]["xy"], points[j]["xy"]) <= distance]
            pending.difference_update(neighbors)
            queue.extend(sorted(neighbors, reverse=True))
        groups.append(sorted(group))
    return groups


def generate_dense_details(geometry, points, main_layout, output_dir, profile, render=True):
    """Return details, triggered/resolved/unresolved names and source hash.

    Each detail has id/frame/scale/names/path, explicit unresolved records,
    source-clip coordinate checks and collision checks. ``resolved`` requires
    both a valid label and a full, nonintersecting point circle in that frame.
    Exhausting the explicitly configured finer scales leaves triggers unresolved.
    """
    import shp_to_dxf as cad
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    original_hash = hashlib.sha256(geometry.wkb).hexdigest()
    names, clean = {}, []
    for point in points:
        if point["name"] in names:
            if tuple(names[point["name"]]["xy"]) != tuple(point["xy"]):
                raise ValueError("Conflicting coordinates for point " + point["name"])
            continue
        names[point["name"]] = point
        clean.append({**point, "xy": tuple(point["xy"])})
    points = clean
    parts = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    source_rings = {(part, ring): source for part, polygon in enumerate(parts)
                    for ring, source in enumerate([polygon.exterior, *polygon.interiors])}
    point_rings = {}
    for point in points:
        identity = (point.get("part"), point.get("ring"))
        if identity not in source_rings:
            identity = min(source_rings, key=lambda key: source_rings[key].distance(Point(point["xy"])))
        point_rings[point["name"]] = identity
    drawing = profile["drawing"]
    main_scale = main_layout["scale"]
    main_diameter = drawing["point_diameter_mm"] * main_scale / 1000
    missing = {item["key"].split(":", 1)[1] for item in main_layout.get("unplaced", [])
               if item["key"].startswith("point:")}
    triggered = {i for i, p in enumerate(points) if p["name"] in missing}
    for i, point in enumerate(points):
        for j in range(i):
            if math.dist(point["xy"], points[j]["xy"]) <= main_diameter:
                triggered.update((i, j))
    pending = [(group, main_scale) for group in _clusters(points, triggered, main_diameter * 2)]
    scales = [s for s in drawing["scales"] if s < main_scale]
    width, height = drawing["frame_mm"]
    details, resolved = [], set()
    while pending and scales:
        cluster, scale_limit = pending.pop(0)
        if all(points[i]["name"] in resolved for i in cluster):
            continue
        xs, ys = zip(*(points[i]["xy"] for i in cluster))
        choices = [s for s in scales if s < scale_limit and max(xs) - min(xs) <= (width - 50) * s / 1000
                   and max(ys) - min(ys) <= (height - 50) * s / 1000]
        if not choices:
            axis = 0 if max(xs) - min(xs) >= max(ys) - min(ys) else 1
            ordered = sorted(cluster, key=lambda i: points[i]["xy"][axis])
            if len(ordered) > 1:
                mid = len(ordered) // 2
                pending[:0] = [(ordered[:mid], scale_limit), (ordered[mid:], scale_limit)]
            continue
        conventional = [s for s in choices if s >= 500]
        scale = min(conventional) if conventional else max(choices)
        detail_id = "D%d" % (len(details) + 1)
        unit = scale / 1000
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        frame = box(cx - width * unit / 2, cy - height * unit / 2,
                    cx + width * unit / 2, cy + height * unit / 2)
        radius, clearance = drawing["point_diameter_mm"] * unit / 2, drawing["clearance_mm"] * unit
        included = [p for p in points if Point(p["xy"]).buffer(radius).intersects(frame)]
        clips = _clip_lines(geometry, frame)
        document = cad.new_document(profile)
        document.appids.new("DETAIL_CLIP")
        model = document.modelspace()
        for index, (part, ring, coords, closed) in enumerate(clips):
            entity = model.add_lwpolyline(coords, close=closed, dxfattribs={"layer": "PARCEL_BOUNDARY"})
            entity.set_xdata("DETAIL_CLIP", [(1000, str(index)), (1070, part), (1070, ring)])
        boundary = unary_union([LineString(coords + [coords[0]] if closed else coords)
                                for _, _, coords, closed in clips])
        obstacles = [boundary.buffer(0.15 * unit)]
        for point in included:
            cad.add_point_symbol(model, point["xy"], unit, profile)
            obstacles.append(Point(point["xy"]).buffer(radius))
        x0, y0, x1, y1 = frame.bounds
        nx, ny = x1 - 8 * unit, y1 - 8 * unit
        obstacles.append(box(nx - 3 * unit, ny - 6 * unit, nx + 3 * unit, ny + 3 * unit))
        model.add_line((nx, ny - 5 * unit), (nx, ny), dxfattribs={"layer": "NOTE"})
        model.add_solid([(nx, ny), (nx - 0.8 * unit, ny - 2 * unit),
                         (nx + 0.8 * unit, ny - 2 * unit)], dxfattribs={"layer": "NOTE"})
        cad.add_text(model, "N", (nx, ny + 1.7 * unit), 2.5 * unit, style="LATIN")
        text_height = drawing["point_text_mm"] * unit
        requests = []
        for i, point in enumerate(included):
            part, ring = point_rings[point["name"]]
            source_ring = source_rings[part, ring]
            text_width = cad.font_width(point["name"], text_height, "LATIN", profile)
            maximum = drawing["max_point_label_offset_mm"] * unit
            band = maximum + math.hypot(text_width, text_height * 1.4) / 2 + clearance
            allowed = peripheral_region(source_ring, frame.buffer(-0.5 * unit), band)
            if ring:
                allowed = allowed.intersection(parts[part])
            else:
                allowed = allowed.difference(unary_union([p for j, p in enumerate(parts) if j != part]))
            requests.append(LabelRequest("point:" + point["name"], point["name"], point["xy"],
                                         text_height * 1.4, text_width, 100, max_distance=maximum,
                                         own_obstacles=(0, i + 1), association_group="detail_points",
                                         allowed_region=allowed, peripheral_ring=source_ring,
                                         no_leader_distance=radius + clearance + drawing["point_label_no_leader_gap_mm"] * unit))
        placed, unplaced = layout_labels(requests, obstacles, frame.buffer(-0.5 * unit), clearance)
        for label in placed:
            cad.add_text(model, label.text, label.center, text_height, "POINT_LABEL", "LATIN")
            if label.leader is not None:
                model.add_lwpolyline(list(label.leader.coords), dxfattribs={"layer": "LEADER"})
        model.add_lwpolyline(list(frame.exterior.coords)[:-1], close=True, dxfattribs={"layer": "FRAME"})
        cad.add_text(model, detail_id + " 局部放大详图（编号沿用源图）", (cx, y1 + 6 * unit), 4 * unit)
        cad.add_text(model, "源图 %s 1:%s → 详图 1:%s；模型坐标及单位保持原样" %
                     (main_layout.get("mode", "主图"), main_scale, scale), (cx, y0 - 5 * unit), 2.3 * unit)
        paper_w, paper_h = drawing["paper_mm"]
        page = document.layouts.new(detail_id)
        page.page_setup(size=(paper_w, paper_h), margins=(5, 5, 5, 5), units="mm")
        page.add_viewport(center=(paper_w / 2, paper_h / 2), size=(paper_w - 10, paper_h - 10),
                          view_center_point=(cx, cy), view_height=(paper_h - 10) * unit)
        path = output_dir / (detail_id + ".dxf")
        document.saveas(str(path))
        readback = cad.ezdxf.readfile(str(path))
        exported = [e for e in readback.modelspace().query("LWPOLYLINE") if e.has_xdata("DETAIL_CLIP")]
        if len(exported) != len(clips):
            raise AssertionError("Detail source clip count changed in DXF")
        error = 0.0
        for entity, (_, _, coords, closed) in zip(exported, clips):
            actual = list(entity.get_points("xy"))
            if len(actual) != len(coords) or entity.closed != closed:
                raise AssertionError("Detail source clip vertex count/closure changed")
            error = max(error, max(math.dist(a, b) for a, b in zip(actual, coords)))
        if error > 1e-8 or readback.audit().has_errors:
            raise AssertionError("Detail DXF coordinates or structure failed verification")
        check = cad.audit_placements(placed, obstacles, frame.buffer(-0.5 * unit), clearance, requests)
        overlaps = [(a["name"], b["name"]) for i, a in enumerate(included) for b in included[i + 1:]
                    if math.dist(a["xy"], b["xy"]) <= 2 * radius]
        outside = {p["name"] for p in included if not frame.covers(Point(p["xy"]).buffer(radius))}
        bad_symbols = outside | {name for pair in overlaps for name in pair}
        good = {p.text for p in placed} - bad_symbols
        remaining = [{"key": "point:" + p["name"], "name": p["name"],
                      "reason": "point circle overlaps or crosses frame" if p["name"] in bad_symbols else
                                "no collision-free label candidate"} for p in included if p["name"] not in good]
        resolved.update(good)
        if scale > min(scales):
            # A broad cluster can require 1:1000 to fit, while individual
            # close pairs still need 1:500. Retry only its unresolved triggers
            # at a strictly finer scale; the finite scale list bounds retries.
            still_dense = {i for i in cluster if points[i]["name"] not in resolved}
            pending += [(group, scale) for group in
                        _clusters(points, still_dense, drawing["point_diameter_mm"] * unit * 2)]
        if render:
            cad.render_dxf(path)
        details.append({"detail_id": detail_id, "frame_geojson": mapping(frame), "scale": scale,
                        "included_names": [p["name"] for p in included], "resolved": sorted(good),
                        "unplaced": remaining, "layout_unplaced": unplaced, "path": str(path.resolve()),
                        "placements": [{"name": p.text, "center": p.center,
                                        "box": list(p.box.exterior.coords),
                                        "part": point_rings[p.text][0], "ring": point_rings[p.text][1]}
                                       for p in placed],
                        "source_clip": {"line_count": len(clips), "max_coordinate_error_m": error,
                                        "open_line_count": sum(not item[3] for item in clips)},
                        "collision_check": {**check, "point_symbol_overlap_pairs": overlaps,
                                            "point_symbols_out_of_frame": sorted(outside)}})
    triggered_names = {points[i]["name"] for i in triggered} | missing
    failure_reasons = {item["name"]: item["reason"] for detail in details for item in detail["unplaced"]}
    return {"details": details, "triggered_names": sorted(triggered_names),
            "resolved_names": sorted(triggered_names & resolved),
            "unresolved_names": sorted(triggered_names - resolved),
            "unresolved": [{"name": name, "reason": failure_reasons.get(name,
                            "No finer configured detail scale can display this trigger, or point is absent")}
                           for name in sorted(triggered_names - resolved)],
            "source_geometry_sha256": original_hash,
            "source_geometry_unchanged": hashlib.sha256(geometry.wkb).hexdigest() == original_hash,
            "note": "Details supplement the main-map index; main-map placement counts are unchanged."}
