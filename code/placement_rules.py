"""Significant turns, northwest starts and conditional missing-side labels."""
import math
from collections import defaultdict

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union,linemerge
from adjoining import line_parts
from arc_length import ArcLengthIndex
from cartographic_text import display_owner_identity


def _arc_outward_normal(arc, polygon):
    """Weighted average outward unit normal and coherence along an exterior arc."""
    import numpy as np
    from shapely import covers as _covers, points as _points, prepare as _prepare

    _prepare(polygon)
    x0, y0, x1, y1 = polygon.bounds
    probe_d = max(min(x1 - x0, y1 - y0) * 1e-4, 1e-3)
    a_list, b_list = [], []
    for line in line_parts(arc):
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
    probes = _points(np.column_stack((mid[:, 0] + nx * probe_d, mid[:, 1] + ny * probe_d)))
    inside = _covers(polygon, probes)
    nx = np.where(inside, -nx, nx)
    ny = np.where(inside, -ny, ny)
    nx_sum = float(np.sum(nx * seg_l))
    ny_sum = float(np.sum(ny * seg_l))
    l_sum = float(np.sum(seg_l))
    mag = math.hypot(nx_sum, ny_sum)
    if mag <= 1e-9:
        return (0.0, 0.0, 0.0)
    return (nx_sum / mag, ny_sum / mag, mag / l_sum)


def _merge_contiguous_same_owner(continuous, context, owner_resolver):
    """Merge touching exterior arcs of the same display owner when no separator divides them."""
    if not owner_resolver:
        return continuous
    sep_anchors = [Point(s['anchor']) for s in context.get('separators', []) if s.get('anchor')]
    sep_anchors += [Point(t['anchor']) for t in context.get('separator_transitions', []) if t.get('anchor')]
    by_group = defaultdict(list)
    ordered_out = []
    for item in continuous:
        if item.get('ring', 0) != 0:
            ordered_out.append(item)
            continue
        raw_name = owner_resolver(item)
        key = (item.get('part', 0), display_owner_identity(raw_name) if raw_name else ('oid', item.get('oid')))
        by_group[key].append(item)
    for key, items in by_group.items():
        if len(items) == 1:
            ordered_out.extend(items)
            continue
        # Union-find merge of arcs touching within 0.15m whose meeting point is NOT a separator anchor
        parent = list(range(len(items)))
        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        arcs = [it['contact_geometry_override'] for it in items]
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if find(i) == find(j):
                    continue
                if arcs[i].distance(arcs[j]) > 0.15:
                    continue
                # Check if their touching point is blocked by a separator anchor
                inter = arcs[i].buffer(0.2).intersection(arcs[j].buffer(0.2))
                if any(inter.distance(anc) <= 0.25 for anc in sep_anchors):
                    continue
                parent[find(i)] = find(j)
        clusters = defaultdict(list)
        for i, it in enumerate(items):
            clusters[find(i)].append(it)
        for group in clusters.values():
            if len(group) == 1:
                ordered_out.append(group[0])
                continue
            # Keep the longest member as host so oid/metadata stay anchored on the main parcel
            host = max(group, key=lambda it: it['contact_geometry_override'].length)
            merged_arc = unary_union([it['contact_geometry_override'] for it in group])
            if merged_arc.geom_type == 'MultiLineString':
                merged_arc = linemerge(merged_arc)
            merged_geom = unary_union([it['geometry'] for it in group if it.get('geometry') is not None])
            ordered_out.append({
                **host,
                'geometry': merged_geom if not merged_geom.is_empty else host['geometry'],
                'contact_geometry_override': merged_arc,
                'continuous_layout_contact': merged_arc,
                'merged_oids': sorted({it.get('oid') for it in group if it.get('oid') is not None}),
            })
    return ordered_out


def northwest_start(coords, junctions=()):
    west = min(p[0] for p in coords)
    east = max(p[0] for p in coords)
    south = min(p[1] for p in coords)
    north = max(p[1] for p in coords)
    eligible = [i for i in junctions if coords[i][0] <= (west + east) / 2
                and coords[i][1] >= (south + north) / 2]
    candidates = eligible or range(len(coords))
    selected = min(candidates, key=lambda i: ((coords[i][0] - west) ** 2 + (coords[i][1] - north) ** 2,
                                            coords[i][0], -coords[i][1], i))
    return selected, 'northwest_junction' if eligible else 'northwest_corner'


def significant_turns(coords, tolerance, threshold=60):
    """Observe turns at the thinning scale; cluster the same broad corner."""
    line = LineString([*coords, coords[0]])
    total_len = line.length
    window = min(max(tolerance, 1e-6), total_len / 12)
    stations, station = [], 0
    for i, point in enumerate(coords):
        if i:
            station += math.dist(coords[i - 1], point)
        stations.append(station)
    candidates = []
    index = ArcLengthIndex(line.coords)
    before = index.interpolate([(at - window) % total_len for at in stations])
    after = index.interpolate([(at + window) % total_len for at in stations])
    for i, at in enumerate(stations):
        a, b = before[i], after[i]
        ux, uy = coords[i][0] - a[0], coords[i][1] - a[1]
        vx, vy = b[0] - coords[i][0], b[1] - coords[i][1]
        norm = math.hypot(ux, uy) * math.hypot(vx, vy)
        if norm:
            turn = math.degrees(math.acos(max(-1, min(1, (ux * vx + uy * vy) / norm))))
            if turn >= threshold:
                candidates.append((turn, i))
    selected = []
    min_sep = .75 * window
    for turn, i in sorted(candidates, key=lambda pair: (-pair[0], coords[pair[1]])):
        si = stations[i]
        if all(min(abs(si - stations[j]), total_len - abs(si - stations[j])) >= min_sep
               for _, j in selected):
            selected.append((turn, i))
    return {i: turn for turn, i in selected}


def region_contact_lines(region, context):
    if region.get('contact_geometry_override') is not None:
        geometry = region['contact_geometry_override']
        return line_parts(geometry)
    if region.get('oid') is None:
        geometry = region.get('contact_geometry')
        if geometry is None:
            return []
        return line_parts(geometry)
    continuous=[c['contact_geometry'] for c in context.get('continuous_exterior_contacts',[])
        if c['oid']==region['oid'] and c['part']==region.get('part',0) and c['ring']==region.get('ring',0)]
    if continuous:return [line for contact in continuous for line in line_parts(contact)]
    return [line for contact in context['contacts'] if contact['oid'] == region['oid']
        and contact['part'] == region['part'] and contact['ring'] == region['ring']
        and contact.get('confirmed') and contact['relation'] in ('shared_edge', 'inside_hole')
        for line in line_parts(contact['contact_geometry'])]


def four_side_regions(regions, context, geometry, owner_resolver=None):
    """One name per continuous contact; supplement only an unrepresented side."""
    parts = [geometry] if geometry.geom_type == 'Polygon' else list(geometry.geoms)
    continuous=[]
    for region in regions:
        if region.get('ring',0):
            continuous.append(region)
            continue
        lines=region_contact_lines(region,context)
        merged=unary_union(lines)
        if merged.geom_type=='MultiLineString':merged=linemerge(merged)
        for index,arc in enumerate(line_parts(merged)):
            continuous.append({**region,'contact_geometry_override':arc,'continuous_contact_index':index,
                'continuous_layout_contact':arc})
    regions=_merge_contiguous_same_owner(continuous,context,owner_resolver)
    directional = {}
    normal_primary = {}
    for index, region in enumerate(regions):
        if region.get('ring', 0) != 0:
            continue
        part = region.get('part', 0)
        x0, y0, x1, y1 = parts[part].bounds
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        contact_lines = region_contact_lines(region, context)
        full_arc = unary_union(contact_lines)
        nx, ny, coh = _arc_outward_normal(full_arc, parts[part])
        if coh >= 0.65:
            if abs(ny) >= 1.35 * abs(nx):
                normal_primary[index] = 'north' if ny > 0 else 'south'
            elif abs(nx) >= 1.35 * abs(ny):
                normal_primary[index] = 'east' if nx > 0 else 'west'
        buckets = defaultdict(list)
        for line in contact_lines:
            for a, b in zip(line.coords, list(line.coords)[1:]):
                if a == b:
                    continue
                steps = max(1, math.ceil(max(abs(b[0] - a[0]) / (x1 - x0),
                                             abs(b[1] - a[1]) / (y1 - y0)) * 8))
                for step in range(steps):
                    p = tuple(a[i] + (b[i] - a[i]) * step / steps for i in (0, 1))
                    q = tuple(a[i] + (b[i] - a[i]) * (step + 1) / steps for i in (0, 1))
                    dx = ((p[0] + q[0]) / 2 - cx) / max((x1 - x0) / 2, 1e-9)
                    dy = ((p[1] + q[1]) / 2 - cy) / max((y1 - y0) / 2, 1e-9)
                    if abs(dx) >= abs(dy) * .95:
                        buckets['east' if dx >= 0 else 'west'].append(LineString([p, q]))
                    if abs(dy) >= abs(dx) * .95:
                        buckets['north' if dy >= 0 else 'south'].append(LineString([p, q]))
        for direction, lines in buckets.items():
            contact = unary_union(lines)
            directional[index, direction] = contact
        if index in normal_primary:
            # Ensure the true outward-normal cardinal side owns the full continuous arc
            directional[index, normal_primary[index]] = full_arc
    # At a narrow triangular tip the radial buckets can miss an entire side.
    # Use only real positive-length contacts in its extreme band as fallback.
    for part,polygon in enumerate(parts):
        x0,y0,x1,y1=polygon.bounds
        bands={'north':box(x0,y1-.15*(y1-y0),x1,y1),
            'south':box(x0,y0,x1,y0+.15*(y1-y0)),
            'east':box(x1-.15*(x1-x0),y0,x1,y1),
            'west':box(x0,y0,x0+.15*(x1-x0),y1)}
        for direction,band in bands.items():
            if any(regions[i].get('part',0)==part and d==direction for i,d in directional):continue
            for index,region in enumerate(regions):
                if region.get('part',0)!=part or region.get('ring',0):continue
                contact=unary_union(region_contact_lines(region,context)).intersection(band)
                if contact.length>1e-7:directional[index,direction]=contact
    result,primary,represented = [],{},set()
    for index, region in enumerate(regions):
        directions = [direction for region_index, direction in directional if region_index == index]
        if not directions:
            result.append(region)
            continue
        if index in normal_primary:
            direction = normal_primary[index]
        else:
            direction=max(directions,key=lambda d:directional[index,d].length)
        primary[index]=direction
        represented.add((region.get('part',0),direction))
        is_wrap = len(directions) > 1 and index not in normal_primary
        result.append({**region,'display_direction':direction,'repeat_reason':None,
            'wraparound_layout':is_wrap,
            'contact_geometry_override':directional[index,direction]})
    for part in range(len(parts)):
        for direction in ('east','south','west','north'):
            if (part,direction) in represented:continue
            choices=[i for i,r in enumerate(regions) if r.get('part',0)==part
                     and (i,direction) in directional and primary.get(i)!=direction]
            if not choices:continue
            index=max(choices,key=lambda i:directional[i,direction].length)
            result.append({**regions[index],'display_direction':direction,
                'wraparound_layout':True,
                'contact_geometry_override':directional[index,direction],
                'repeated_source_region':index,'repeat_reason':'actual_side_has_no_primary_neighbor_label'})
            represented.add((part,direction))
    return result


def clean_four_side_regions(regions, context, geometry, owner_resolver=None, dedup_mode="off"):
    """Deduplicated, sliver-cleaned `four_side_regions` with optional anti-spam capping (`smart_cap`).

    1. Deduplicates exterior MultiPolygon neighbor regions by (part, oid) before arc splitting.
    2. Suppresses pure micro-sliver arcs when the same owner already has a major kept arc elsewhere.
    3. When `dedup_mode == 'smart_cap'`: caps repetitive same-owner exterior labels across
       adjacent flanks/quadrants (never drops any unique owner, and always preserves genuine
       open state-land gaps >= 4 mm).
    """
    parts = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    hole_items = []
    ext_by_oid = {}
    ext_order = []
    ext_uncovered = []

    for reg in regions:
        if reg.get("ring", 0):
            hole_items.append(reg)
            continue
        oid = reg.get("oid")
        part = reg.get("part", 0)
        if oid is None:
            ext_order.append(("uncov", len(ext_uncovered)))
            ext_uncovered.append(reg)
        else:
            k = (part, oid)
            if k not in ext_by_oid:
                ext_by_oid[k] = []
                ext_order.append(("oid", k))
            ext_by_oid[k].append(reg)

    canonical_ext = []
    for kind, key in ext_order:
        if kind == "uncov":
            canonical_ext.append(ext_uncovered[key])
        else:
            grp = ext_by_oid[key]
            if len(grp) == 1:
                canonical_ext.append(grp[0])
            else:
                geoms = [it["geometry"] for it in grp if it.get("geometry") is not None and not it["geometry"].is_empty]
                merged_geom = unary_union(geoms) if geoms else grp[0]["geometry"]
                canonical_ext.append({**grp[0], "geometry": merged_geom})

    continuous = list(hole_items)
    for region in canonical_ext:
        lines = region_contact_lines(region, context)
        if not lines:
            continue
        merged = unary_union(lines)
        if merged.geom_type == "MultiLineString":
            merged = linemerge(merged)
        for index, arc in enumerate(line_parts(merged)):
            if arc.length <= 1e-6:
                continue
            continuous.append({
                **region,
                "contact_geometry_override": arc,
                "continuous_contact_index": index,
                "continuous_layout_contact": arc,
            })

    merged_regions = _merge_contiguous_same_owner(continuous, context, owner_resolver)

    def _resolve_id(it):
        if owner_resolver is not None:
            raw = owner_resolver(it)
            if raw:
                return (it.get("oid") is None, display_owner_identity(raw))
        return (it.get("oid") is None, ("oid", it.get("oid")))

    # Pass 2: Micro-sliver cleanup per exterior part
    cleaned = [r for r in merged_regions if r.get("ring", 0)]
    ext_by_part = defaultdict(list)
    for r in merged_regions:
        if not r.get("ring", 0):
            ext_by_part[r.get("part", 0)].append(r)

    for part, p_items in ext_by_part.items():
        poly = parts[part]
        px0, py0, px1, py1 = poly.bounds
        approx_unit = max(max(px1 - px0, py1 - py0) / 115.0, 1e-3)
        max_len_by_owner = defaultdict(float)
        item_infos = []
        for it in p_items:
            arc = it.get("contact_geometry_override")
            al = float(arc.length) if arc is not None else 0.0
            oid_key = _resolve_id(it)
            if al > max_len_by_owner[oid_key]:
                max_len_by_owner[oid_key] = al
            item_infos.append((oid_key, al, bool(it.get("oid") is None), it))

        sliver_m = 5.5 * approx_unit
        major_m = 15.0 * approx_unit
        uncov_min_m = 4.0 * approx_unit

        kept_part = []
        for oid_key, al, is_uncov, it in item_infos:
            best_l = max_len_by_owner[oid_key]
            if is_uncov:
                if al < uncov_min_m and best_l >= uncov_min_m:
                    continue
            else:
                if al < sliver_m and best_l >= major_m:
                    continue
            kept_part.append(it)
        cleaned.extend(kept_part)

    # Pass 3: Run standard directional assignment on cleaned regions
    result = four_side_regions(cleaned, context, geometry, owner_resolver=owner_resolver)

    # Pass 4: Anti-spam smart capping for repetitive non-state exterior owners
    if dedup_mode == "smart_cap":
        ext_res = [r for r in result if not r.get("ring", 0)]
        hole_res = [r for r in result if r.get("ring", 0)]
        unique_real_owners = {_resolve_id(r) for r in ext_res if r.get("oid") is not None}
        # For each (part, owner_key, display_direction), keep at most 1 primary longest arc
        # (unless it's genuine open state land oid=None, which is preserved per opening)
        kept_ext = []
        by_owner_dir = {}
        for r in ext_res:
            if r.get("oid") is None:
                kept_ext.append(r)
                continue
            oid_key = _resolve_id(r)
            part = r.get("part", 0)
            ddir = r.get("display_direction") or "any"
            arc = r.get("contact_geometry_override")
            alen = float(arc.length) if arc is not None else 0.0
            bucket_key = (part, oid_key, ddir)
            prev = by_owner_dir.get(bucket_key)
            if prev is None or alen > prev[0]:
                by_owner_dir[bucket_key] = (alen, r)

        # Further cap multi-owner parcels so a single owner doesn't repeat more than 2 flanks
        # (single wraparound owner is allowed up to 4 cardinal directions N/E/S/W)
        max_per_owner = 4 if len(unique_real_owners) <= 1 else 2
        by_owner_all = defaultdict(list)
        for (part, oid_key, _ddir), (alen, r) in by_owner_dir.items():
            by_owner_all[(part, oid_key)].append((alen, r))

        for _k, items_list in by_owner_all.items():
            items_list.sort(key=lambda pair: -pair[0])
            for _alen, r in items_list[:max_per_owner]:
                kept_ext.append(r)
        result = hole_res + kept_ext

    return result
