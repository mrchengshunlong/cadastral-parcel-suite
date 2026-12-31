"""Display candidate clustering and uniform symbols; never edits source rings."""
import math
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union


def complete_junctions(geometry, context, tolerance=.01):
    """Exact confirmed contact changes, including short runs missed by sampling."""
    parts = [geometry] if geometry.geom_type == 'Polygon' else list(geometry.geoms)
    result = []
    for part, polygon in enumerate(parts):
        for ring_index, ring in enumerate([polygon.exterior,*polygon.interiors]):
            contacts = {}
            for contact in context['contacts']:
                if (contact.get('confirmed') and (contact.get('part'),contact.get('ring'))==(part,ring_index)
                        and contact['relation'] in ('shared_edge','inside_hole')):
                    contacts.setdefault(contact['oid'],[]).append(contact['contact_geometry'])
            contacts = {oid:unary_union(lines) for oid,lines in contacts.items()}
            items = list(contacts.items())
            for i,(oid,first) in enumerate(items):
                for other,second in items[i+1:]:
                    intersection = first.intersection(second)
                    if intersection.length > 1e-7:
                        continue  # Overlapping ownership is not a unique junction.
                    candidates = list(intersection.geoms) if hasattr(intersection,'geoms') else [intersection]
                    for point in candidates:
                        if point.geom_type != 'Point' or point.is_empty:
                            continue
                        hit = next((j for j in result if j['part']==part and j['ring']==ring_index and
                                    math.dist(j['anchor'],(point.x,point.y))<1e-7),None)
                        if hit:
                            hit['neighbor_oids'] = sorted(set(hit['neighbor_oids'])|{oid,other})
                            continue
                        coords = list(ring.coords)[:-1]
                        index = min(range(len(coords)),key=lambda k:point.distance(Point(coords[k])))
                        result.append({'part':part,'ring':ring_index,'anchor':(point.x,point.y),
                            'neighbor_oids':[oid,other], 'source_vertex_index': index if point.distance(Point(coords[index]))<1e-7 else None,
                            'kind':'exact_contact_junction','method':'intersection_of_two_confirmed_source_contact_arcs'})
    incoming=[]
    for transition in context.get('separator_transitions',[]):
        if not transition['status'].startswith('unresolved'):
            incoming.append({**transition,'support_distances_m':[0.],
                'source_vertex_index':None,'method':'actual_contact_change_with_required_display_divider'})
    divider_roots=list(incoming)
    incoming+=list(context.get('junctions',[]))
    for junction in incoming:
        if junction.get('method')=='three_source_boundaries_supported_at_original_vertex_with_existing_tolerance':
            # Precision evidence helps join contact fragments; proximity of
            # three boundaries alone does not establish an ownership change.
            if not any(root['part']==junction['part'] and root['ring']==junction['ring']
                and set(root['neighbor_oids'])==set(junction['neighbor_oids'])
                and math.dist(root['anchor'],junction['anchor'])<=tolerance for root in divider_roots):continue
        required=junction.get('method')=='actual_contact_change_with_required_display_divider'
        if required:
            # Approximate sampling must not replace an exact display root.
            # Retain a nearby point only if it is another actual divider root.
            result=[j for j in result if not (j['part']==junction['part'] and j['ring']==junction['ring']
                and set(j.get('neighbor_oids',[]))==set(junction['neighbor_oids'])
                and math.dist(j['anchor'],junction['anchor'])<=tolerance
                and not any(root['part']==j['part'] and root['ring']==j['ring'] and
                    math.dist(root['anchor'],j['anchor'])<1e-7 for root in divider_roots))]
        if not any(junction['part']==j['part'] and junction['ring']==j['ring'] and
                   math.dist(junction['anchor'],j['anchor'])<1e-7 for j in result):
            ring=([parts[junction['part']].exterior,*parts[junction['part']].interiors])[junction['ring']]
            point=Point(junction['anchor'])
            gap=ring.distance(point)
            if max(junction.get('support_distances_m',[math.inf]))<=tolerance and gap<=tolerance:
                item=dict(junction)
                if gap>1e-7:
                    projected=ring.interpolate(ring.project(point))
                    item.update(anchor=tuple(projected.coords[0]),source_anchor_before_projection=junction['anchor'],
                        source_ring_projection_distance_m=gap,method='source_supported_trial_junction_projected_to_unchanged_ring')
                if required or not any(j['part']==item['part'] and j['ring']==item['ring'] and
                    set(j.get('neighbor_oids',[]))==set(item['neighbor_oids']) and math.dist(j['anchor'],item['anchor'])<=tolerance for j in result):
                    result.append(item)
    return result


def adaptive_j_font_mm(scale):
    """Return visually balanced (point_text_mm, minimum_point_text_mm) by map scale.

    Keeps <= 1:2000 identical to classic 2.0/1.6 mm while preventing oversized J
    labels relative to scaled point circles on large-extent parcels (e.g. 1:50000).
    """
    s = float(scale or 0)
    if s <= 2000:
        return 2.0, 1.6
    if s <= 10000:
        return 1.8, 1.4
    if s <= 25000:
        return 1.5, 1.2
    return 1.3, 1.1


def uniform_point_diameter(points, unit, scale, minimum=.4, maximum=1.4):
    nearest = sorted(min(math.dist(p['xy'], q['xy']) / unit for j, q in enumerate(points) if i != j)
                     for i, p in enumerate(points)) if len(points) > 1 else [maximum]
    # Low-density tail is excluded; one almost coincident real junction must
    # not determine the symbols for every other point on a parcel.
    spacing = nearest[0 if len(points)<20 else int(.2 * (len(nearest) - 1))]
    scale_cap = 2 * math.sqrt(5000 / scale)
    value = min(maximum, scale_cap, .7 * spacing)
    return max(minimum, math.floor(max(minimum, value) * 20 + 1e-8) / 20)


def refine_control_points(points, geometry, junctions, max_gap, prefix='J', inner_direction='clockwise'):
    parts = [geometry] if geometry.geom_type == 'Polygon' else list(geometry.geoms)
    rings = {(p, r): ring for p, polygon in enumerate(parts)
             for r, ring in enumerate([polygon.exterior, *polygon.interiors])}
    groups = {key: [] for key in rings}
    for original in points:
        point = dict(original)
        key = point['part'], point['ring']
        point['junction_required'] = any((j['part'],j['ring'])==key and
            math.dist(j['anchor'],point['xy'])<1e-7 for j in junctions)
        if point.get('retention_reason')=='junction' and not point['junction_required']:
            point['retention_reason']='near_junction_source_vertex'
        point['ring_station_m'] = rings[key].project(Point(point['xy']))
        groups[key].append(point)
    derived, unresolved, merged, close_junctions, restored = [], [], [], [], []
    for junction in junctions:
        key = junction['part'], junction['ring']
        xy = tuple(junction['anchor'])
        if len(set(junction.get('neighbor_oids', []))) < 2 or rings[key].distance(Point(xy)) > 1e-7:
            unresolved.append({**junction, 'reason': 'junction_not_exactly_on_source_ring'})
            continue
        existing = min(groups[key], key=lambda p: math.dist(p['xy'], xy))
        if math.dist(existing['xy'], xy) < 1e-7:
            existing.update(retention_reason='junction', junction_required=True,
                support_neighbor_oids=sorted(set(existing.get('support_neighbor_oids',[]))|set(junction['neighbor_oids']),key=lambda oid:(oid is None,oid or 0)))
            continue
        coordinates = list(rings[key].coords)[:-1]
        index = min(range(len(coordinates)), key=lambda i: math.dist(coordinates[i], xy))
        vertex = index if math.dist(coordinates[index], xy) < 1e-7 else None
        actual = coordinates[vertex] if vertex is not None else xy
        point = {'name': '', 'xy': actual, 'part': key[0], 'ring': key[1],
            'role': 'hole' if key[1] else 'outer', 'vertex_index': vertex,
            'source': 'trial_thinning' if vertex is not None else 'derived_true_junction',
            'retention_reason': 'junction', 'junction_required': True,
            'ring_station_m': rings[key].project(Point(actual)),
            'support_neighbor_oids': junction['neighbor_oids']}
        groups[key].append(point)
        if vertex is None:
            derived.append(dict(point))
    starts = {}
    for key, group in groups.items():
        west, south, east, north = Polygon(rings[key]).bounds
        eligible = [p for p in group if p.get('junction_required') and p['xy'][0] <= (west + east)/2
                    and p['xy'][1] >= (south+north)/2]
        chosen = min(eligible or group, key=lambda p: ((p['xy'][0]-west)**2+(p['xy'][1]-north)**2,
                                                      p['xy'][0], -p['xy'][1]))
        starts[key] = chosen
        group.sort(key=lambda p: (p['ring_station_m']-chosen['ring_station_m']) % rings[key].length)

    def valid_candidates():
        polygons = []
        for part, source in enumerate(parts):
            polygon = Polygon([p['xy'] for p in groups[part, 0]],
                [[p['xy'] for p in groups[part, ring]] for ring in range(1, len(source.interiors)+1)])
            if not polygon.is_valid or polygon.area <= 0 or polygon.exterior.is_ccw != source.exterior.is_ccw:
                return False
            polygons.append(polygon)
        return (polygons[0] if len(polygons)==1 else MultiPolygon(polygons)).is_valid

    # Topology-preserving DP is ring-local. Restore only chords involved in
    # cross-ring conflicts before clustering, rather than reverting every ring.
    while not valid_candidates():
        polygons = {key:Polygon([p['xy'] for p in group]) for key,group in groups.items()}
        conflicts = []
        identities = list(polygons)
        for i,key in enumerate(identities):
            for other in identities[i+1:]:
                crossing = polygons[key].boundary.intersection(polygons[other].boundary)
                if not crossing.is_empty:
                    conflicts.append(crossing)
                elif key[0]==other[0] and key[1]==0 and not polygons[key].covers(polygons[other]):
                    conflicts.append(polygons[other])
        focus = unary_union(conflicts) if conflicts else None
        options = []
        for key,group in groups.items():
            coordinates = list(rings[key].coords)[:-1]
            stations = [rings[key].project(Point(xy)) for xy in coordinates]
            existing = {p.get('vertex_index') for p in group}
            for i,a in enumerate(group):
                b = group[(i+1)%len(group)]
                span = (b['ring_station_m']-a['ring_station_m'])%rings[key].length
                chord = LineString([a['xy'],b['xy']])
                candidates = [j for j,station in enumerate(stations) if j not in existing and
                    1e-8 < (station-a['ring_station_m'])%rings[key].length < span-1e-8]
                if candidates:
                    vertex = max(candidates,key=lambda j:chord.distance(Point(coordinates[j])))
                    options.append((chord.distance(focus) if focus is not None else 0,
                        -chord.distance(Point(coordinates[vertex])), key,i,vertex,stations[vertex],coordinates[vertex]))
        if not options:
            break
        _,_,key,i,vertex,station,xy = min(options)
        point = {'name':'','xy':xy,'part':key[0],'ring':key[1],'role':'hole' if key[1] else 'outer',
                 'vertex_index':vertex,'source':'trial_thinning','retention_reason':'local_topology_guard',
                 'junction_required':False,'ring_station_m':station}
        groups[key].insert(i+1,point)
        restored.append({'part':key[0],'ring':key[1],'vertex_index':vertex,'xy':xy})

    def turn(a, b, c):
        u, v = (b[0]-a[0], b[1]-a[1]), (c[0]-b[0], c[1]-b[1])
        return math.degrees(math.atan2(u[0]*v[1]-u[1]*v[0], u[0]*v[0]+u[1]*v[1]))

    for key, group in groups.items():
        rejected = set()
        while len(group) > 3 and max_gap > 0:
            choices = []
            for i, a in enumerate(group):
                b = group[(i+1) % len(group)]
                pair = tuple(sorted((a['ring_station_m'], b['ring_station_m'])))
                gap = math.dist(a['xy'], b['xy'])
                arc = (b['ring_station_m']-a['ring_station_m']) % rings[key].length
                if pair in rejected or gap > max_gap or arc > max(2*gap, max_gap):
                    continue
                first = turn(group[i-1]['xy'], a['xy'], b['xy'])
                second = turn(a['xy'], b['xy'], group[(i+2) % len(group)]['xy'])
                near_required=(gap<=max_gap*.1 and (a.get('junction_required') or b.get('junction_required')))
                narrow_tip=(gap<=max_gap*.6 and first*second>0 and
                    min(math.dist(group[i-1]['xy'],a['xy']),math.dist(b['xy'],group[(i+2)%len(group)]['xy']))>=5*gap)
                if abs(first+second)>=140 and not (near_required or narrow_tip):
                    continue  # Preserve two distinct corners of a small rectangle.
                if first*second<0 and min(abs(first),abs(second))>=45 and not (a.get('junction_required') or b.get('junction_required')):
                    continue
                hard_a = a.get('junction_required') or a is starts[key]
                hard_b = b.get('junction_required') or b is starts[key]
                if hard_a and hard_b:
                    if a.get('junction_required') and b.get('junction_required'):
                        close_junctions.append({'part': key[0], 'ring': key[1], 'points': [a['xy'], b['xy']], 'distance_m': gap})
                    rejected.add(pair)
                    continue
                keep_a = hard_a or not hard_b and (abs(first),a.get('retention_reason')=='significant_turn') >= (
                                                                  abs(second),b.get('retention_reason')=='significant_turn')
                choices.append((gap, i, keep_a, pair))
            if not choices:
                break
            _, i, keep_a, pair = min(choices)
            a, b = group[i], group[(i+1) % len(group)]
            remove = (i+1) % len(group) if keep_a else i
            dropped = group.pop(remove)
            if not valid_candidates():
                group.insert(remove, dropped)
                rejected.add(pair)
                continue
            kept = a if keep_a else b
            merged.append({'part':key[0], 'ring':key[1], 'kept_xy':kept['xy'], 'removed_xy':dropped['xy'],
                'kept_vertex_index':kept['vertex_index'], 'removed_vertex_index':dropped['vertex_index'],
                'distance_m':math.dist(kept['xy'],dropped['xy']), 'reason':'one_display_candidate_for_one_broad_corner'})
    result = []
    for key, group in groups.items():
        ring_len = rings[key].length
        reverse_hole = (
            key[1] > 0
            and (
                (inner_direction == 'clockwise' and rings[key].is_ccw)
                or (inner_direction == 'counterclockwise' and not rings[key].is_ccw)
            )
        )
        if reverse_hole:
            group.sort(key=lambda p: (starts[key]['ring_station_m'] - p['ring_station_m']) % ring_len)
        else:
            group.sort(key=lambda p: (p['ring_station_m'] - starts[key]['ring_station_m']) % ring_len)
        for point in group:
            point['name'] = '%s%d' % (prefix, len(result)+1)
            result.append(point)
    return result, {'merged_corners':merged, 'derived_junctions':derived,
        'topology_restored_points':restored,
        'unresolved_junctions':unresolved, 'kept_close_junction_pairs':close_junctions,
        'candidate_rings_valid':valid_candidates(), 'max_gap_m':max_gap,
        'source_geometry_unchanged':True}
