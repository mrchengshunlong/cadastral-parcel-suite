"""Ring-level Douglas-Peucker candidate points; never alters source geometry.

Returned indices are trial control points, not legally established J points.
Distances and tolerance use the source coordinate units (projected metres).
"""
from math import isfinite

from shapely.geometry import LineString, Polygon
from shapely.strtree import STRtree


def _ring(coords):
    points = [tuple(map(float, p[:2])) for p in coords]
    while len(points) > 1 and points[-1] == points[0]:
        points.pop()
    if len(set(points)) < 3 or not all(isfinite(v) for p in points for v in p):
        raise ValueError("ring requires at least three distinct finite XY points")
    polygon = Polygon(points)
    if not polygon.is_valid or polygon.area == 0:
        raise ValueError("source ring must be a valid nonzero-area simple polygon")
    return points, polygon


def _indices(indices, count):
    result = set(indices)
    if any(not isinstance(i, int) or isinstance(i, bool) or i < 0 or i >= count
           for i in result):
        raise ValueError("indices must refer to original non-closing vertices")
    return result


def _restore_local_conflicts(points, ordered, selected, source):
    """Split offending candidate chords, instead of restoring an entire ring."""
    count = len(points)
    selected = set(selected)
    while len(selected) < count:
        sequence = [i for i in ordered if i in selected]
        candidate = Polygon([points[i] for i in sequence])
        if candidate.is_valid and candidate.area > 0 and candidate.exterior.is_ccw == source.exterior.is_ccw:
            return sequence
        edges = list(zip(sequence, sequence[1:] + sequence[:1]))
        lines = [LineString([points[a], points[b]]) for a, b in edges]
        tree = STRtree(lines)
        conflicts = set()
        for i, line in enumerate(lines):
            for j in tree.query(line, predicate='intersects'):
                j = int(j)
                if j <= i:
                    continue
                adjacent = j == i + 1 or (i == 0 and j == len(lines) - 1)
                if not adjacent or line.intersection(lines[j]).geom_type != 'Point':
                    conflicts.update((i, j))

        def refinement(edge_index):
            a, b = edges[edge_index]
            interior = [(a + step) % count for step in range(1, (b - a) % count)]
            if not interior:
                return None
            ax, ay = points[a]
            dx, dy = points[b][0] - ax, points[b][1] - ay
            square = dx * dx + dy * dy
            def deviation(index):
                px, py = points[index][0] - ax, points[index][1] - ay
                t = max(0, min(1, (px * dx + py * dy) / square)) if square else 0
                return (px - t * dx) ** 2 + (py - t * dy) ** 2
            index = max(interior, key=deviation)
            return deviation(index), index
        additions = [refinement(i) for i in sorted(conflicts)]
        additions = [item for item in additions if item is not None]
        if not additions:
            # Degenerate area/orientation can lack crossing edges. Refining the
            # greatest remaining source excursion guarantees finite progress.
            options = [refinement(i) for i in range(len(edges))]
            options = [item for item in options if item is not None]
            additions = [max(options)] if options else []
        if not additions:
            break
        selected.update(index for _, index in additions)
    return ordered


def select_control_vertices(coords, tolerance, start=None, locked=()):
    """Return source indices in cyclic source order, beginning at ``start``.

    ``start`` is an original vertex index; None chooses the source vertex
    nearest the bounding-box northwest corner, with coordinate tie breaking.
    Shapely's topology-preserving Douglas-Peucker simplification selects points.
    Start/locked vertices are restored in source order. If restoring these
    vertices would invalidate the ring, add source vertices only around the
    conflicting candidate chords until validity and orientation are restored.
    Zero tolerance retains every original vertex. A repeated closing coordinate
    is omitted from both the output and its index space.
    """
    if not isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be finite and nonnegative")
    points, source = _ring(coords)
    count = len(points)
    required = _indices(locked, count)
    if start is None:
        west, _, _, north = source.bounds
        start = min(range(count), key=lambda i: (
            (points[i][0] - west) ** 2 + (points[i][1] - north) ** 2,
            points[i][0], -points[i][1], i))
    _indices([start], count)
    required.add(start)
    ordered = list(range(start, count)) + list(range(start))
    if tolerance == 0:
        return ordered
    # Canonical rotation makes results independent of the input closing seam.
    simplified = Polygon([points[i] for i in ordered]).simplify(
        tolerance, preserve_topology=True)
    selected_xy = set(simplified.exterior.coords[:-1])
    selected = [i for i in ordered if points[i] in selected_xy or i in required]
    candidate = Polygon([points[i] for i in selected])
    if (len(set(points[i] for i in selected)) < 3 or not candidate.is_valid
            or candidate.area == 0
            or candidate.exterior.is_ccw != source.exterior.is_ccw):
        return _restore_local_conflicts(points, ordered, selected, source)
    return selected


def compute_thinning_report(coords, indices):
    """Measure the trial ring against the unchanged source ring.

    Topology consistency here means a valid nonzero-area simple ring with the
    same orientation. Cross-ring containment and multipart relations must be
    checked by the caller. Hausdorff is GEOS's discrete boundary Hausdorff
    metric; it is not a certified continuous-distance upper bound.
    """
    points, source = _ring(coords)
    selected = list(indices)
    _indices(selected, len(points))
    if len(set(selected)) != len(selected) or len(selected) < 3:
        raise ValueError("select at least three distinct source indices")
    candidate = Polygon([points[i] for i in selected])
    ordered = sorted(selected, key=lambda i: (i - selected[0]) % len(points))
    same_order = selected == ordered
    valid = candidate.is_valid and candidate.area > 0
    return {
        "original_point_count": len(points),
        "selected_point_count": len(selected),
        "hausdorff_distance": source.boundary.hausdorff_distance(candidate.boundary),
        "hausdorff_method": "GEOS discrete boundary Hausdorff",
        "area_original": source.area,
        "area_selected": candidate.area,
        "area_difference": candidate.area - source.area,
        "length_original": source.length,
        "length_selected": candidate.length,
        "length_difference": candidate.length - source.length,
        "source_valid": source.is_valid,
        "selected_valid": bool(valid),
        "source_order_preserved": same_order,
        "topology_consistent": bool(valid and same_order and
            candidate.exterior.is_ccw == source.exterior.is_ccw),
        "scope": "single ring; cross-ring topology requires caller validation",
    }
