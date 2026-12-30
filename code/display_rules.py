"""Auditable display rules learned from reviewed maps; source geometry is immutable."""
from dataclasses import replace
from math import hypot

from shapely.geometry import LineString, Point, mapping
from shapely.ops import linemerge, substring, unary_union

from labeling import association_peers, near_anchor_association_valid, layout_labels
from settings import SEPARATOR_HALF_MM


def repair_owner_associations(requests, placed, obstacles, bounds, clearance):
    """A one-label retry must still consider all different actual neighbors."""
    requests, placed = list(requests), list(placed)
    original_owner_keys = {p.key for p in placed if p.key.startswith('owner:')}
    original_near = {r.key: r.no_leader_distance for r in requests}
    failures, report = [], []
    for label in list(placed):
        index = next(i for i, r in enumerate(requests) if r.key == label.key)
        request = requests[index]
        if (not label.key.startswith('owner:') or label.leader is not None or not request.association_group or
                near_anchor_association_valid(label.box, request, association_peers(request, requests), clearance)):
            continue
        other = [p for p in placed if p.key != label.key]
        fixed = list(obstacles) + [p.box for p in other] + [p.leader for p in other if p.leader is not None]
        alternative = replace(request, no_leader_distance=0, allow_leader=True)
        options, missing = layout_labels([alternative], fixed, bounds, clearance,
            candidate_limit=256, association_context=requests)
        requests[index] = alternative
        if missing:
            placed = other
            failures.append({'key': label.key, 'required': True,
                'reason': 'ambiguous_owner_position_has_no_clear_leader_or_alternative'})
        else:
            placed = [options[0] if p.key == label.key else p for p in placed]
        report.append({'key': label.key, 'reason': 'rechecked_against_all_actual_neighbor_contacts',
                       'resolved': not bool(missing)})
    if failures:
        points = [p for p in placed if not p.key.startswith('owner:')]
        owners = [replace(r, no_leader_distance=original_near[r.key]) for r in requests if r.key in original_owner_keys]
        options, missing = layout_labels(owners, list(obstacles) + [p.box for p in points], bounds, clearance,
            candidate_limit=384, improve_budget=160, association_context=requests)
        if not missing:
            placed = points + options
            failures = []
            report.append({'reason': 'reflowed_owner_names_with_J_text_fixed', 'resolved': True})
    requests = [replace(r, no_leader_distance=original_near[r.key]) for r in requests]
    return requests, placed, failures, report


def remove_clear_owner_leaders(requests, placed, clearance):
    """A retry is not evidence of ambiguity; recheck the finished position."""
    lookup = {r.key: r for r in requests}
    result, changes = [], []
    for label in placed:
        request = lookup[label.key]
        if (label.key.startswith('owner:') and label.leader is not None and request.association_group and
                near_anchor_association_valid(label.box, request, association_peers(request, requests), clearance)):
            changes.append({'key': label.key, 'reason': 'close_to_own_contact_and_clear_of_other_actual_owners',
                            'removed_leader': mapping(label.leader)})
            label = replace(label, leader=None, departure_zone=None, leader_tail=None)
        result.append(label)
    return result, changes


def _lines(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type in ('LineString', 'LinearRing'):
        return [LineString(geometry.coords)]
    return [line for part in getattr(geometry, 'geoms', ()) for line in _lines(part)]


def remove_floating_separator_parts(lines, sources, unit):
    """After text clearances, keep only each divider's rooted component."""
    result, report = list(lines), []
    tolerance = max(1e-6, .02 * unit)
    for index, (geometry, source) in enumerate(zip(lines, sources)):
        if source is None:
            continue
        parts = _lines(unary_union(_lines(geometry)))
        anchors=[Point(xy) for xy in source.get('protected_anchors',[source.get('source_anchor',source['anchor'])])]
        anchor=anchors[0]
        kept = [p for p in parts if any(p.distance(root)<=tolerance for root in anchors)]
        pending = [p for p in parts if not any(p.distance(root)<=tolerance for root in anchors)]
        while pending and kept:
            connected = [p for p in pending if any(p.distance(k) <= tolerance for k in kept)]
            if not connected:
                break
            kept.extend(connected)
            pending = [p for p in pending if not any(p is q for q in connected)]
        if pending:
            result[index] = unary_union(kept)
            report.append({'separator_index': index, 'reason': 'not_connected_to_real_separator_origin_after_clearance',
                'removed_parts': len(pending), 'removed_length_mm': sum(p.length for p in pending) / unit,
                'original_geometry': mapping(geometry), 'display_geometry': mapping(result[index]),
                'source_anchor': tuple(anchor.coords[0]), 'source_boundary_changed': False})
    return result, report


def trim_winding_separator_tails(lines, sources, unit):
    """Long crooked neighbor tails are display clutter, not parcel boundaries."""
    result, report = list(lines), []
    for index, (geometry, source) in enumerate(zip(lines, sources)):
        if source is None:
            continue
        merged = unary_union(_lines(geometry))
        if merged.geom_type == 'MultiLineString':
            merged = linemerge(merged)
        if merged.geom_type != 'LineString' or merged.length <= 18 * unit:
            continue
        anchor = Point(source.get('source_anchor', source['anchor']))
        if anchor.distance(Point(merged.coords[-1])) < anchor.distance(Point(merged.coords[0])):
            merged = LineString(list(merged.coords)[::-1])
        if anchor.distance(Point(merged.coords[0])) > max(1e-6, .02 * unit):
            continue
        chord = Point(merged.coords[0]).distance(Point(merged.coords[-1]))
        if chord >= .85 * merged.length:
            continue
        protected=[Point(xy) for xy in source.get('protected_anchors',[])]
        display = substring(merged, 0, 12 * unit)
        if any(root.distance(Point(merged.coords[-1]))<=max(1e-6,.02*unit) for root in protected):
            display=unary_union([display,substring(merged,max(0,merged.length-12*unit),merged.length)])
        result[index] = display
        report.append({'separator_index': index, 'reason': 'long_winding_display_tail_beyond_useful_root_branch',
            'before_length_mm': merged.length / unit, 'after_length_mm': display.length / unit,
            'original_geometry': mapping(geometry), 'display_geometry': mapping(display),
            'source_boundary_changed': False})
    return result, report


def ensure_separator_visibility(lines,sources,features,geometry,bounds,unit,minimum_mm):
    """Restore a visible rooted divider only along an evidenced continuation.

    This precedes label placement. Tiny digitized first segments do not cap a
    useful measured branch to three times their own length.
    """
    result,report=list(lines),[]
    lookup={f['oid']:f['geometry'] for f in features}
    for i,(line,source) in enumerate(zip(lines,sources)):
        if source is None or line.length>=minimum_mm*unit or line.geom_type!='LineString': continue
        record={'separator_index':i,'before_length_mm':line.length/unit,'changed':False}
        report.append(record)
        ids=source.get('neighbor_oids',[])
        if len(ids)!=2 or any(oid not in lookup for oid in ids):
            record['reason']='no_two_known_neighbor_sectors'
            continue
        anchor=Point(source.get('source_anchor',source['anchor']))
        original=line if Point(line.coords[0]).distance(anchor)<=Point(line.coords[-1]).distance(anchor) else LineString(list(line.coords)[::-1])
        if Point(original.coords[0]).distance(anchor)>max(.01,.02*unit):
            record['reason']='no_rooted_continuation'
            continue
        candidate=None
        if source['kind']=='shared_separator':
            measured=lookup[ids[0]].boundary.intersection(lookup[ids[1]].boundary).difference(geometry).intersection(bounds)
            measured=unary_union(_lines(measured))
            if measured.geom_type=='MultiLineString': measured=linemerge(measured)
            options=[]
            for branch in _lines(measured):
                if Point(branch.coords[-1]).distance(anchor)<Point(branch.coords[0]).distance(anchor):
                    branch=LineString(list(branch.coords)[::-1])
                if Point(branch.coords[0]).distance(anchor)<=max(.01,.02*unit) and branch.buffer(1e-6).covers(original):
                    options.append(branch)
            if options:
                branch=max(options,key=lambda p:p.length)
                candidate=substring(branch,0,min(branch.length,minimum_mm*unit))
                record['support_kind']='measured_shared_boundary'
        elif source['kind']=='schematic_extension' and source.get('two_sided_ownership_checked'):
            dx,dy=original.coords[-1][0]-anchor.x,original.coords[-1][1]-anchor.y
            norm=hypot(dx,dy)
            if norm:
                dx,dy=dx/norm,dy/norm
                proposed=LineString([*original.coords,(anchor.x+dx*minimum_mm*unit,anchor.y+dy*minimum_mm*unit)])
                offset=max(.03,min(.5,.05*unit))
                good=True
                for fraction in (.25,.5,.75,1):
                    at=proposed.interpolate(original.length+(proposed.length-original.length)*fraction)
                    hits=[[oid for oid in ids if lookup[oid].buffer(.01).covers(Point(at.x-sign*dy*offset,at.y+sign*dx*offset))] for sign in (-1,1)]
                    if not all(len(hit)==1 for hit in hits) or {hit[0] for hit in hits}!=set(ids):
                        good=False
                        break
                if good and bounds.covers(proposed) and proposed.intersection(geometry).length<1e-6 and not any(
                    oid not in ids and proposed.intersection(area).length>.01 for oid,area in lookup.items()):
                    candidate=proposed
                    record['support_kind']='verified_neighbor_sectors_not_measured'
        if candidate is None or candidate.length<=line.length+.5*unit:
            record['reason']='source_or_sector_support_does_not_allow_visible_extension'
            continue
        added=candidate.difference(line.buffer(1e-6))
        if any(j!=i and added.intersects(other) for j,other in enumerate(result)):
            record['reason']='extension_would_cross_another_divider'
            continue
        result[i]=candidate
        record.update(changed=True,reason='short_root_with_evidenced_continuation',
            after_length_mm=candidate.length/unit,original_geometry=mapping(line),display_geometry=mapping(candidate))
    return result,report


def adapt_separator_lengths(lines, sources, placed, requests, features, geometry, bounds, unit, clearance):
    """Lengthen a short measured separator only when its two labels need it.

    The labels must be on opposite sides. A source-supported continuation must
    reach their separating area; clipping to the frame and all text/leader
    clearances is mandatory. Clear, unsupported and obstructed lines stay put.
    """
    result, report = list(lines), []
    lookup = {f['oid']: f for f in features}
    request_lookup = {r.key: r for r in requests}
    masks = unary_union([p.box.buffer(clearance + .085 * unit) for p in placed] +
                        [p.leader.buffer(clearance + .085 * unit) for p in placed if p.leader is not None])
    for index, source in enumerate(sources):
        if source is None:
            continue
        original = source['geometry']
        record = {'separator_index': index, 'neighbor_oids': source.get('neighbor_oids', []),
                  'before_length_mm': original.length / unit, 'changed': False}
        report.append(record)
        ids = source.get('neighbor_oids', [])
        if source.get('independent_display_stub'):
            record['reason']='independent_outward_transition_stub_is_not_an_adjustable_group_boundary'
            continue
        if source.get('kind') not in ('shared_separator', 'schematic_extension') or len(ids) != 2 or original.geom_type != 'LineString' or original.is_ring:
            record['reason'] = 'no_unique_measured_continuation'
            continue
        anchor = Point(source.get('source_anchor', source['anchor']))
        oriented = original
        if anchor.distance(Point(original.coords[-1])) < anchor.distance(Point(original.coords[0])):
            oriented = LineString(list(original.coords)[::-1])
        if anchor.distance(Point(oriented.coords[0])) > max(.01, unit * .01):
            record['reason'] = 'branch_origin_not_unique'
            continue
        chord = Point(oriented.coords[0]).distance(Point(oriented.coords[-1]))
        if original.length > 18 * unit or chord < .85 * original.length:
            record['reason'] = 'already_long_or_winding_not_a_short_divider'
            continue
        tangent = oriented.interpolate(min(oriented.length, max(3 * unit, oriented.length / 4)))
        dx, dy = tangent.x - anchor.x, tangent.y - anchor.y
        length = hypot(dx, dy)
        if not length:
            continue
        dx, dy = dx / length, dy / length
        neighbors = []
        for oid in ids:
            labels = [p for p in placed if p.key.startswith('owner:%s:' % oid) and
                      (request_lookup[p.key].association_group or '').startswith('boundary_owners:')]
            if not labels:
                break
            neighbors.append(min(labels, key=lambda p: Point(p.center).distance(anchor)))
        if len(neighbors) != 2:
            record['reason'] = 'two_adjacent_names_not_both_placed'
            continue
        side = [(p.center[0] - anchor.x) * -dy + (p.center[1] - anchor.y) * dx for p in neighbors]
        if side[0] * side[1] >= 0:
            record['reason'] = 'names_not_on_opposite_sides_of_this_branch'
            continue
        def projection(xy):
            return (xy[0] - anchor.x) * dx + (xy[1] - anchor.y) * dy
        required = max(min(projection(xy) for xy in p.box.exterior.coords) +
                       min(request_lookup[p.key].height / 2, 5 * unit) for p in neighbors)
        extent = max(projection(xy) for xy in oriented.coords)
        if required <= extent + min(.5 * unit, original.length / 2):
            record['reason'] = 'existing_line_already_separates_the_names'
            continue
        if any(oid not in lookup for oid in ids):
            record['reason'] = 'source_neighbor_missing'
            continue
        desired = min(3 * original.length, max(2 * original.length, required))
        support_kind = 'measured_shared_boundary'
        if source['kind'] == 'shared_separator':
            shared = lookup[ids[0]]['geometry'].boundary.intersection(lookup[ids[1]]['geometry'].boundary)
            shared = shared.difference(geometry).intersection(bounds)
            merged = unary_union(_lines(shared))
            if merged.geom_type == 'MultiLineString':
                merged = linemerge(merged)
            options = []
            for full in _lines(merged):
                if anchor.distance(Point(full.coords[-1])) < anchor.distance(Point(full.coords[0])):
                    full = LineString(list(full.coords)[::-1])
                if anchor.distance(Point(full.coords[0])) <= max(.01, unit * .01) and full.buffer(1e-6).covers(original):
                    options.append(full)
            if not options:
                record['reason'] = 'no_supported_longer_source_branch'
                continue
            full = max(options, key=lambda p: p.length)
            desired = min(desired, full.length)
            candidate = substring(full, 0, desired)
        else:
            # Existing schematic lines remain explicitly non-measured. Only
            # extend a straight one with two known, uniquely supported sides.
            if not source.get('two_sided_ownership_checked'):
                record['reason'] = 'uncovered_sector_has_no_two_sided_extension_proof'
                continue
            candidate = LineString([*oriented.coords, (anchor.x + dx * desired, anchor.y + dy * desired)])
            candidate = candidate.intersection(bounds)
            if candidate.geom_type != 'LineString' or candidate.intersection(geometry).length > 1e-6:
                record['reason'] = 'expression_would_reenter_parcel_or_leave_frame'
                continue
            proof = True
            offset = max(.03, min(.5, original.length * .01))
            for fraction in (.2, .5, .8, 1):
                center = candidate.interpolate(original.length + (candidate.length - original.length) * fraction)
                hits = []
                for sign in (-1, 1):
                    probe = Point(center.x + sign * -dy * offset, center.y + sign * dx * offset)
                    hits.append([oid for oid in ids if lookup[oid]['geometry'].buffer(.01).covers(probe)])
                if not (all(len(hit) == 1 for hit in hits) and {hit[0] for hit in hits} == set(ids)):
                    proof = False
                    break
            if not proof or any(f['oid'] not in ids and candidate.intersection(f['geometry']).length > .01 for f in features):
                record['reason'] = 'extended_expression_lacks_unique_neighbor_sectors'
                continue
            desired = candidate.length
            support_kind = 'verified_neighbor_sectors_not_a_measured_boundary'
        if desired <= original.length + .5 * unit:
            record['reason'] = 'source_or_frame_limits_extension'
            continue
        added = candidate.difference(original.buffer(1e-6))
        if any(j != index and added.intersects(other) for j, other in enumerate(result)):
            record['reason'] = 'extension_would_intersect_another_separator'
            continue
        stub = substring(oriented, 0, min(3 * unit, oriented.length))
        display = unary_union([candidate.difference(masks), stub])
        stroke = display.buffer(clearance + SEPARATOR_HALF_MM * unit - 1e-7)
        if any(stroke.intersects(p.box) or (p.leader is not None and
               added.buffer(clearance + SEPARATOR_HALF_MM * unit).intersects(p.leader)) for p in placed):
            record['reason'] = 'extension_would_obscure_text_or_leader'
            continue
        if display.length <= lines[index].length + .5 * unit:
            record['reason'] = 'clearance_gaps_leave_no_useful_gain'
            continue
        result[index] = display
        record.update(changed=True, reason='short_of_opposite_neighbor_names_with_supported_continuation',
            support_kind=support_kind,
            target_length_mm=desired / unit, after_length_mm=display.length / unit,
            factor=desired / original.length, original_geometry=mapping(lines[index]),
            source_supported_geometry=mapping(candidate), display_geometry=mapping(display),
            label_keys=[p.key for p in neighbors])
    return result, report
