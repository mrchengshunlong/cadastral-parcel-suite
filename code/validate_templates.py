"""Run independent updated-SHP template fixtures and inspect actual output.

Run through ArcGIS Pro's propy.bat. Subprocesses inherit that interpreter and
the process environment. No global PATH, source SHP, or source DXF is modified.
"""
import argparse
from collections import Counter
from dataclasses import fields
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import shp_to_dxf as converter
from shapely.geometry import Polygon
from shapely.geometry import LineString, Point, shape
from shapely.ops import unary_union
from shapely.affinity import rotate
from labeling import LabelRequest, leader_obstacle_conflicts, request_leader_obstacle_conflicts
from template_dxf import prepare_template, template_spec

ROOT = Path(__file__).resolve().parents[1]


def hashes(shp):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in shp.parent.glob(shp.stem + ".*")}


def inspect_plot_viewport(doc, scale):
    """Verify the actual saved viewport, independently of its QA metadata."""
    from ezdxf import bbox
    errors = []
    page = doc.layouts.active_layout()
    viewports = [entity for entity in page.query("VIEWPORT") if entity.dxf.id > 1]
    result = {"active_layout": page.name, "errors": errors,
              "floating_viewport_count": len(viewports)}
    if len(viewports) != 1:
        errors.append("Expected one active floating viewport")
        return result
    viewport = viewports[0]
    paper_width = page.dxf_layout.dxf.paper_width
    paper_height = page.dxf_layout.dxf.paper_height
    result["paper_mm"] = [paper_width, paper_height]
    result["paper_direction"] = "portrait" if paper_height > paper_width else "landscape"
    if viewport.dxf.status <= 0:
        errors.append("Floating viewport is switched off")
    paper_center = viewport.dxf.center
    if (paper_center.x - viewport.dxf.width / 2 < -1e-7 or
            paper_center.x + viewport.dxf.width / 2 > paper_width + 1e-7 or
            paper_center.y - viewport.dxf.height / 2 < -1e-7 or
            paper_center.y + viewport.dxf.height / 2 > paper_height + 1e-7):
        errors.append("Floating viewport extends beyond the physical paper")
    if viewport.dxf.height <= 0:
        errors.append("Viewport paper height is not positive")
        return result
    ratio = viewport.dxf.view_height / viewport.dxf.height
    result["model_units_per_paper_mm"] = ratio
    if not math.isclose(ratio, scale / 1000, rel_tol=1e-10, abs_tol=1e-9):
        errors.append("Actual viewport scale differs from the stated scale")
    if abs(viewport.dxf.view_twist_angle) > 1e-9 or viewport.dxf.view_direction_vector.distance((0, 0, 1)) > 1e-9:
        errors.append("Viewport is not an untwisted top view")
    center = viewport.dxf.view_center_point
    width = viewport.dxf.view_height * viewport.dxf.width / viewport.dxf.height
    height = viewport.dxf.view_height
    view = [center.x - width / 2, center.y - height / 2, center.x + width / 2, center.y + height / 2]
    extent = bbox.extents(doc.modelspace(), fast=True)
    content = [extent.extmin.x, extent.extmin.y, extent.extmax.x, extent.extmax.y]
    result.update({"actual_model_view_bounds": view, "actual_model_content_bounds": content})
    if any((content[0] < view[0] - 1e-7, content[1] < view[1] - 1e-7,
            content[2] > view[2] + 1e-7, content[3] > view[3] + 1e-7)):
        errors.append("Actual viewport clips model content including the template")
    if doc.header.get("$TILEMODE") != 0:
        errors.append("Document does not open in its paper layout")
    return result


def archive_stale_details(directory, layout, mode="controls"):
    """Archive only earlier generated D# files absent from this run's manifest."""
    directory = directory.resolve()
    if not directory.is_relative_to((ROOT / "output").resolve()):
        raise ValueError("Detail cleanup is restricted to this workspace's output directory")
    details_dir = directory / ("details_" + mode)
    active = {Path(item["path"]).stem for item in layout.get("detail_views", {}).get("details", [])}
    if layout.get("detail_views", {}).get("index"):
        active.add("00_index")
    stale = [p for p in details_dir.glob("*") if p.is_file() and
             re.fullmatch(r"D\d+|00_index", p.stem) and p.suffix.lower() in (".dxf", ".png", ".prj")
             and p.stem not in active]
    if not stale:
        return []
    archive = ROOT / "output/inspection/stale_detail_archive" / directory.name / str(time.time_ns())
    archive = archive.resolve()
    if not archive.is_relative_to((ROOT / "output/inspection/stale_detail_archive").resolve()):
        raise ValueError("Unexpected stale-detail archive location")
    archive.mkdir(parents=True, exist_ok=True)
    moved = []
    for source in stale:
        if source.resolve().parent != details_dir.resolve():
            raise ValueError("Generated detail path escaped its explicit directory")
        destination = archive / source.name
        source.replace(destination)
        moved.append({"from": str(source), "to": str(destination)})
    return moved


def repair_header_area(directory, report, mode, stem):
    """Apply the authorized area-header correction without moving map content."""
    layout = report["layouts"][mode]
    template = layout.get("template") or {}
    if "宗地面积：" not in template.get("placeholders", {}):
        return None
    source_area = report.get("attribute_area_m2")
    try:
        valid_source = source_area is not None and math.isfinite(float(source_area)) and float(source_area) > 0
    except (TypeError, ValueError):
        valid_source = False
    value = float(source_area) if valid_source else report["geometry_area_m2"]
    expected = "%.2f 平方米%s" % (value, "" if valid_source else "（图算）")
    metadata = {"value_m2": value, "display": expected,
                "basis": "source_attribute" if valid_source else "computed_geometry",
                "source_field": report["profile"]["fields"]["area"] if valid_source else None}
    path = directory / (stem + ".dxf")
    doc = converter.ezdxf.readfile(str(path))
    prefix = template["placeholders"]["宗地面积："]
    px, py = prefix["insert"]
    matches = [text for text in doc.modelspace().query('TEXT[layer=="NOTE"]')
               if abs(text.dxf.insert.y - py) < 1e-7 and text.dxf.insert.x > px
               and "平方米" in text.dxf.text]
    if len(matches) != 1:
        raise AssertionError("Area header must identify one generated NOTE text")
    text = matches[0]
    previous = text.dxf.text
    changed = previous != expected
    if changed:
        text.dxf.text = expected
        unit = layout["scale"] / 1000
        available = template["transformed_window_bounds"][2] - text.dxf.insert.x - 3 * unit
        while text.dxf.height > 1.5 * unit and converter.font_width(expected, text.dxf.height, "CJK", report["profile"]) > available:
            text.dxf.height = max(1.5 * unit, text.dxf.height * .95)
        doc.saveas(str(path))
        if path.with_suffix(".png").exists():
            converter.render_dxf(path)
    metadata_changed = template.get("header_area") != metadata
    template["header_area"] = metadata
    record = {"mode": mode, "previous": previous, "expected": expected,
              "text_changed": changed, "metadata_added_or_changed": metadata_changed}
    if changed or metadata_changed:
        log = directory / "header_area_postprocess.json"
        entries = json.loads(log.read_text(encoding="utf-8")) if log.exists() else []
        entries.append(record)
        log.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
        (directory / "qa_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def inspect_point_symbols(doc, geometry, points, unit, profile, layout):
    """Check actual CAD circles/dots against source rings and the saved exception policy."""
    drawing = profile['drawing']
    ordinary = drawing['point_diameter_mm']
    uniform=drawing.get('point_symbol_mode')=='parcel_uniform'
    enabled = drawing.get('tiny_hole_symbols', False) or uniform
    uniform_diameter=None
    if uniform:
        distances=sorted(min(math.dist(p['xy'],q['xy'])/unit for j,q in enumerate(points) if j!=i)
            for i,p in enumerate(points)) if len(points)>1 else [drawing['parcel_max_point_diameter_mm']]
        spacing=distances[int(.2*(len(distances)-1))]
        proposed=min(drawing['parcel_max_point_diameter_mm'],2*math.sqrt(5000/(1000*unit)),.7*spacing)
        floor=drawing['parcel_min_point_diameter_mm']
        uniform_diameter=max(floor,math.floor(max(floor,proposed)*20+1e-8)/20)
    expected, reduced_rings, errors = {}, {}, []
    for part, role, ring, coords in converter.iter_rings(geometry):
        x0, y0, x1, y1 = Polygon(coords).bounds
        spans = ((x1 - x0) / unit, (y1 - y0) / unit)
        diameter = ordinary
        if uniform:
            diameter=uniform_diameter
        elif enabled and role == 'hole' and max(spans) < drawing['tiny_hole_max_span_mm']:
            diameter = min(ordinary, max(drawing['tiny_hole_min_diameter_mm'],
                min(spans) * drawing['tiny_hole_diameter_fraction']))
        expected[part, ring] = diameter
        if diameter < ordinary and not uniform:
            reduced_rings[part, ring] = diameter
    circles = list(doc.modelspace().query('CIRCLE[layer=="JZD"]'))
    dots = list(doc.modelspace().query('HATCH[layer=="JZD"]'))
    saved = {s['name']: s for s in layout.get('point_symbols', [])}
    for point in points:
        part, ring, _ = converter.point_ring(point, geometry)
        diameter = expected[part, ring]
        found = next((e for e in circles if math.dist(tuple(e.dxf.center)[:2], point['xy']) < 1e-7), None)
        if found is None:
            errors.append({'name': point['name'], 'reason': 'actual source-position circle missing'})
        else:
            circles.remove(found)
            if abs(2 * found.dxf.radius / unit - diameter) > 1e-7:
                errors.append({'name': point['name'], 'reason': 'actual circle diameter differs from ring policy'})
        ratio = diameter / ordinary
        weight = min((5, 9, 13, 15), key=lambda w: abs(w - max(5, 15 * ratio)))
        if found is not None and enabled:
            actual_weight = found.dxf.lineweight
            if actual_weight == -1:
                actual_weight = doc.layers.get('JZD').dxf.lineweight
            if actual_weight != weight:
                errors.append({'name': point['name'], 'reason': 'circle lineweight differs from symbol size'})
        dot = next((e for e in dots if len(e.paths) == 1 and len(e.paths[0].edges) == 1 and
                    math.dist(tuple(e.paths[0].edges[0].center), point['xy']) < 1e-7), None)
        dot_diameter = max(.06, .2 * ratio)
        if dot is None or abs(2 * dot.paths[0].edges[0].radius / unit - dot_diameter) > 1e-7:
            errors.append({'name': point['name'], 'reason': 'actual center dot missing or has wrong diameter'})
        if dot is not None:
            dots.remove(dot)
        record = saved.get(point['name'])
        if enabled and (record is None or record.get('part') != part or record.get('ring') != ring or
                math.dist(record.get('xy', (math.inf, math.inf)), point['xy']) > 1e-7 or
                abs(record.get('diameter_mm', -1) - diameter) > 1e-7):
            errors.append({'name': point['name'], 'reason': 'per-point symbol record missing or inconsistent'})
    if circles or dots:
        errors.append({'reason': 'extra point symbols', 'circles': len(circles), 'dots': len(dots)})
    recorded_exceptions = {(r['part'], r['ring']): r for r in layout.get('tiny_hole_symbol_exceptions', [])}
    if enabled:
        if recorded_exceptions.keys() != reduced_rings.keys():
            errors.append({'reason': 'tiny-hole exception ring inventory differs from source'})
        for identity, diameter in reduced_rings.items():
            record = recorded_exceptions.get(identity, {})
            names = {p['name'] for p in points if converter.point_ring(p, geometry)[:2] == identity}
            if (abs(record.get('diameter_mm', -1) - diameter) > 1e-7 or
                    set(record.get('point_names', [])) != names or
                    record.get('source_coordinates_unchanged') is not True):
                errors.append({'part': identity[0], 'ring': identity[1], 'reason': 'incomplete tiny-hole exception record'})
    return errors


def inspect_owner_branches(doc,layout,layout_input,geometry,features,profile,context):
    """Read actual branch strokes; each original contact must remain accounted for."""
    saved=layout.get('owner_groups')
    if not saved:
        return [] if not list(doc.modelspace().query('LWPOLYLINE[layer=="OWNER_BRANCH"]')) else [{'reason':'untracked owner branch layer'}]
    errors=[]
    unit=layout['scale']/1000
    clearance=layout_input['clearance']
    bounds=shape(layout_input['bounds'])
    targets={t['key']:t for t in saved['targets']}
    placements={p['key']:p for p in layout['placements']}
    strokes=list(doc.modelspace().query('LWPOLYLINE[layer=="OWNER_BRANCH"]'))
    actual=Counter(tuple((round(x,7),round(y,7)) for x,y in e.get_points('xy')) for e in strokes)
    group_lines=[]
    covered=[]
    obstacles=[shape(g) for g in layout_input['obstacles']][1:]
    circles=list(doc.modelspace().query('CIRCLE[layer=="JZD"]'))
    generic=[LineString(p['leader']) for p in placements.values() if p.get('leader')]
    for group in saved['groups']:
        key=group['key']
        label=placements.get(key)
        members=[targets[k] for k in group['members'] if k in targets]
        if label is None or len(members)!=len(group['members']):
            errors.append({'key':key,'reason':'group text or original target missing'})
            continue
        if len(set(group['members']))!=len(group['members']):
            errors.append({'key':key,'reason':'duplicate group target'})
        covered+=group['members']
        text=''.join(label['text'].splitlines())
        for member in members:
            region=shape(member['region'])
            point=Point(member['representative_point'])
            if text!=member['name'] or not region.contains(point):
                errors.append({'key':member['key'],'reason':'name differs or target is not strictly inside its actual region'})
            part,ring,_=converter.point_ring(member,geometry)
            source_ring=converter.point_ring(member,geometry)[2]
            inside=bool(ring and group.get('unled_clear') and region.covers(Polygon(label['box'])))
            if Polygon(source_ring).intersects(Polygon(label['box'])) and not inside:
                errors.append({'key':key,'reason':'shared label enters one of its source rings'})
            if ring and not Polygon(source_ring).contains(point):
                errors.append({'key':member['key'],'reason':'interior target is outside its corresponding hole'})
            oid=member['oid']
            if oid is not None and features[int(oid)]['geometry'].distance(point)>1e-7:
                errors.append({'key':member['key'],'reason':'representative point does not belong to the actual neighbor'})
        span=max((math.dist(a['representative_point'],b['representative_point'])/unit for a in members for b in members),default=0)
        if span>profile['drawing']['owner_group_radius_mm']+1e-7:
            errors.append({'key':key,'reason':'same-name group spans too far'})
        lines=[LineString(edge) for edge in group['edges']]
        for line in lines:
            signature=tuple((round(x,7),round(y,7)) for x,y in line.coords)
            if actual[signature]<=0: errors.append({'key':key,'reason':'actual branch missing or changed'})
            else: actual[signature]-=1
            if not bounds.covers(line) or not line.is_simple:
                errors.append({'key':key,'reason':'branch leaves frame or self-intersects'})
            vectors=[(b[0]-a[0],b[1]-a[1]) for a,b in zip(line.coords,list(line.coords)[1:])]
            if any(abs(dx)<.15*math.hypot(dx,dy) for dx,dy in vectors) or any(
                a[0]*b[0]+a[1]*b[1]<.342*math.hypot(*a)*math.hypot(*b) for a,b in zip(vectors,vectors[1:])):
                errors.append({'key':key,'reason':'branch is vertical or has abrupt elbow'})
            if line.intersection(geometry.boundary).length>1e-7:
                errors.append({'key':key,'reason':'branch follows source boundary'})
            head=Point(line.coords[0])
            departing=next((m for m in members if head.distance(Point(m['representative_point']))<1e-7),None)
            if departing is None:
                errors.append({'key':key,'reason':'branch does not start at one of its actual targets'})
            elif any(line.intersection(Polygon(coords)).length>1e-7 for part,role,ring,coords in converter.iter_rings(geometry)
                     if ring and (part,ring) not in {(m['part'],m['ring']) for m in members}):
                errors.append({'key':key,'reason':'branch passes through a different inner hole'})
            own_circles=[Point(tuple(c.dxf.center)[:2]).buffer(c.dxf.radius) for c in circles
                if Point(tuple(c.dxf.center)[:2]).distance(head)<=c.dxf.radius+clearance+1e-7 and
                any(head.distance(Point(m['representative_point']))<1e-7 and
                    converter.point_ring(m,geometry)[2].distance(Point(tuple(c.dxf.center)[:2]))<1e-7 for m in members)]
            circle_slots={layout['separator_count']+i for i,_ in enumerate(layout.get('point_symbols',[]))}
            for obstacle_index,obstacle in enumerate(obstacles):
                own=any(obstacle.hausdorff_distance(circle)<1e-5 for circle in own_circles)
                local_clearance=min(clearance,.15*unit) if obstacle_index in circle_slots else clearance
                if leader_obstacle_conflicts(line,head.coords[0],[obstacle],(0,) if own else (),local_clearance):
                    errors.append({'key':key,'reason':'branch crosses circle, divider or protected symbol'})
                    break
            for other_key,other in placements.items():
                box=Polygon(other['box'])
                if other_key==key:
                    bad=line.intersection(box).length>1e-7
                else: bad=line.distance(box)<=clearance
                if bad:
                    errors.append({'key':key,'reason':'branch crosses a text envelope','text_key':other_key})
            if any(line.distance(other)<=clearance for other in generic):
                errors.append({'key':key,'reason':'branch crosses another owner leader'})
        if group.get('unled_clear'):
            if lines or len(members)!=1:
                errors.append({'key':key,'reason':'unled target inventory inconsistent'})
            if len(members)==1 and members[0]['ring']:
                member=members[0]
                text_box=Polygon(label['box'])
                if not shape(member['region']).covers(text_box):
                    errors.append({'key':key,'reason':'external inner-ring name lacks its required interior leader'})
        elif not lines:
            errors.append({'key':key,'reason':'group lacks explicit branch tree'})
        else:
            # Check the actual noded graph independently of reported lengths.
            network=unary_union(lines)
            nodes={}
            def node(xy): return tuple(round(v,6) for v in xy[:2])
            for edge in converter.line_parts(network):
                a,b=node(edge.coords[0]),node(edge.coords[-1])
                nodes.setdefault(a,[]).append((b,edge.length))
                nodes.setdefault(b,[]).append((a,edge.length))
            root=Point(group['root'])
            if root.distance(Polygon(label['box']).boundary)>1e-6:
                errors.append({'key':key,'reason':'branch root is not on its name box'})
            distances={node(group['root']):0}
            pending=list(distances)
            while pending:
                at=pending.pop()
                for other,length in nodes.get(at,[]):
                    candidate=distances[at]+length
                    if candidate<distances.get(other,math.inf):
                        distances[other]=candidate
                        pending.append(other)
            branch_budget=profile['drawing']['owner_group_branch_mm']*unit
            if group.get('single_outer_fallback'):
                if len(members)!=1 or members[0]['ring']!=0:
                    errors.append({'key':key,'reason':'outer singleton budget used for a merged group or inner ring'})
                x0,y0,x1,y1=bounds.bounds
                branch_budget=min(profile['drawing']['max_owner_label_offset_mm']*unit,min(x1-x0,y1-y0)/4)
            if any(distances.get(node(m['representative_point']),math.inf)>branch_budget+1e-6 for m in members):
                errors.append({'key':key,'reason':'branch target disconnected or path too long'})
            x0,y0,x1,y1=network.bounds
            if max(x1-x0,y1-y0)>branch_budget+1e-6:
                errors.append({'key':key,'reason':'branch network spans too much of the map'})
            for other_key,other in group_lines:
                if network.distance(other)<=clearance:
                    errors.append({'key':key,'reason':'different branch networks intersect','other':other_key})
            group_lines.append((key,network))
    if any(actual.values()): errors.append({'reason':'untracked actual branch strokes'})
    if len(covered)!=len(set(covered)):
        errors.append({'reason':'original contact assigned to multiple groups'})
    missing={f['key'] for f in layout['unplaced']}
    if set(targets)!=set(covered)|(missing&set(targets)) or saved['targets_expected']!=len(targets):
        errors.append({'reason':'original neighbor contact dropped from group/missing inventory'})
    return errors


def source_junctions(geometry,features,target_oid,tolerance):
    """Find verified three-parcel junctions from source, independent of saved QA."""
    result=[]
    neighbors=[f for f in features if f['oid']!=target_oid and
        f['geometry'].intersection(geometry).area<=max(tolerance*tolerance,1e-12)]
    for part,role,ring,coordinates in converter.iter_rings(geometry):
        boundary=LineString(coordinates+[coordinates[0]])
        contacts=[(f['oid'],boundary.intersection(f['geometry'].boundary)) for f in neighbors]
        contacts=[(oid,line) for oid,line in contacts if line.length>1e-7]
        for i,(oid,first) in enumerate(contacts):
            for other,second in contacts[i+1:]:
                crossing=first.intersection(second)
                if crossing.length>1e-7:continue
                for point in (crossing.geoms if hasattr(crossing,'geoms') else [crossing]):
                    if point.geom_type=='Point' and not point.is_empty and not any(
                        r['part']==part and r['ring']==ring and point.distance(Point(r['anchor']))<1e-7 for r in result):
                        result.append({'part':part,'ring':ring,'anchor':tuple(point.coords[0]),'neighbor_oids':[oid,other]})
        contact_ids={oid for oid,line in contacts}
        nearby=[f for f in neighbors if f['oid'] in contact_ids]
        for i,first in enumerate(nearby):
            for second in nearby[i+1:]:
                shared=first['geometry'].boundary.intersection(second['geometry'].boundary)
                if shared.is_empty or shared.distance(boundary)>tolerance:continue
                pieces=list(shared.geoms) if hasattr(shared,'geoms') else [shared]
                for piece in pieces:
                    projected=converter.nearest_points(boundary,piece)[0]
                    if max(first['geometry'].boundary.distance(projected),second['geometry'].boundary.distance(projected))>tolerance:continue
                    if not any(r['part']==part and r['ring']==ring and projected.distance(Point(r['anchor']))<=tolerance for r in result):
                        result.append({'part':part,'ring':ring,'anchor':tuple(projected.coords[0]),
                            'neighbor_oids':[first['oid'],second['oid']],'source_projection_tolerance_m':tolerance})
    return result


def validate_case(directory, feature_index, baseline_hashes, template_hash, mode="controls"):
    report = json.loads((directory / "qa_report.json").read_text(encoding="utf-8"))
    names = {"controls": "02_controls_trial", "reference": "03_reference_comparison", "complete": "04_complete_trial"}
    if mode not in names:
        raise ValueError("Unknown drawing mode: %s" % mode)
    stem = names[mode]
    header_area_fix = repair_header_area(directory, report, mode, stem)
    layout = report["layouts"][mode]
    layout_input_path = directory / (stem + ".layout.json")
    layout_input = json.loads(layout_input_path.read_text(encoding="utf-8"))
    doc = converter.ezdxf.readfile(str(directory / (stem + ".dxf")))
    plot_check = inspect_plot_viewport(doc, layout["scale"])
    source = Path(report["source"])
    features, _ = converter.read_source(source)
    target = next(item for item in features if item["oid"] == feature_index)
    geometry_check = converter.verify_geometry(doc, [target])
    template = layout.get("template") or {}
    template_geometry_errors = []
    header_fit_errors = []
    template_source_doc = converter.ezdxf.readfile(str(ROOT / "data/模板.dxf"), encoding="gbk")
    original_template_audit = template_source_doc.audit()
    if template.get("center") and template.get("scale"):
        expected_doc, frame, protected, _ = prepare_template(
            ROOT / "data/模板.dxf", template["scale"], template["center"], template.get("base_scale", 4000))
        for expected in expected_doc.modelspace():
            actual = doc.entitydb.get(expected.dxf.handle)
            if actual is None or actual.dxftype() != expected.dxftype():
                template_geometry_errors.append({"handle": expected.dxf.handle, "reason": "missing/type mismatch"})
                continue
            kind = expected.dxftype()
            if kind == "TEXT":
                header = next((f for f in template.get("header_fields", []) if f["prefix"] == expected.dxf.text), None)
                expected_position = (expected.dxf.insert.x, header["baseline"], expected.dxf.insert.z) if header else expected.dxf.insert
                if actual.dxf.text != expected.dxf.text or actual.dxf.insert.distance(expected_position) > 1e-7:
                    template_geometry_errors.append({"handle": expected.dxf.handle, "reason": "text/position changed"})
                if header and (actual.dxf.style != "CJK" or abs(actual.dxf.height / (layout["scale"] / 1000) - header["height_mm"]) > 1e-7):
                    header_fit_errors.append({"text": actual.dxf.text, "reason": "header font/height mismatch"})
            elif kind == "LWPOLYLINE":
                a, b = list(actual.get_points("xy")), list(expected.get_points("xy"))
                if len(a) != len(b) or any(abs(x - y) > 1e-7 for pa, pb in zip(a, b) for x, y in zip(pa, pb)):
                    template_geometry_errors.append({"handle": expected.dxf.handle, "reason": "frame coordinates changed"})
            elif kind == "SOLID":
                if any(actual.dxf.get("vtx%d" % i).distance(expected.dxf.get("vtx%d" % i)) > 1e-7 for i in range(4)):
                    template_geometry_errors.append({"handle": expected.dxf.handle, "reason": "north arrow changed"})
        top = frame.bounds[3]
        outer_top = top + (template["outer_bounds"][3] - template["window_bounds"][3]) * template["transform_factor"]
        for text in doc.modelspace().query('TEXT[layer=="NOTE"]'):
            x, y = text.dxf.insert.x, text.dxf.insert.y
            if y < top or y > outer_top:
                continue
            width = converter.font_width(text.dxf.text, text.dxf.height, "CJK", report["profile"])
            if x < frame.bounds[0] - 1e-7 or x + width > frame.bounds[2] + 1e-7 or y + text.dxf.height > outer_top + 1e-7:
                header_fit_errors.append({"text": text.dxf.text, "insert": [x, y], "width": width})
    else:
        template_geometry_errors.append({"reason": "template transformation report missing"})
    rings = {(part, ring): Polygon(vertices)
             for part, role, ring, vertices in converter.iter_rings(target["geometry"])}
    peripheral_errors = []
    font_errors = []
    owner_alias_errors = []
    if "CJK" not in doc.styles or "simsun" not in doc.styles.get("CJK").dxf.font.lower():
        font_errors.append({"style": "CJK", "reason": "DXF font table is not SimSun"})
    placements = layout["placements"]
    nonadjacent_owner_requests = []
    owner_anchor_association_errors = []
    for request in layout_input["requests"]:
        if not request["key"].startswith("owner:"):
            continue
        identity = request["key"].split(":")[1]
        association = request.get("association_group") or ""
        if not identity.isdigit() or not association.startswith("boundary_owners:"):
            continue
        part, ring = [int(value) for value in association.split(":")[-2:]]
        source_ring = converter.point_ring({"part": part, "ring": ring}, target["geometry"])[2]
        distance = features[int(identity)]["geometry"].boundary.distance(source_ring)
        if distance > report["profile"]["drawing"]["adjacency_tolerance_m"] + 1e-8:
            nonadjacent_owner_requests.append({"key": request["key"], "boundary_distance_m": distance,
                                              "part": part, "ring": ring})
        if request.get("allow_leader"):
            anchor = converter.Point(request["anchor"])
            neighbor_gap = features[int(identity)]["geometry"].boundary.distance(anchor)
            ring_gap = source_ring.distance(anchor)
            if max(neighbor_gap, ring_gap) > report["profile"]["drawing"]["adjacency_tolerance_m"] + 1e-8:
                owner_anchor_association_errors.append({"key": request["key"], "neighbor_gap_m": neighbor_gap,
                                                        "ring_gap_m": ring_gap})
    for label in placements:
        if label.get("peripheral"):
            ring = rings.get((label.get("part"), label.get("ring")))
            if ring is None or ring.intersects(Polygon(label["box"])):
                peripheral_errors.append(label["key"])
        if label["key"].startswith("owner:") and "simsun" not in label.get("font", "").lower():
            font_errors.append({"key": label["key"], "font": label.get("font")})
        if label["key"].startswith("owner:"):
            identity = label["key"].split(":")[1]
            if identity.isdigit() and label.get('peripheral'):
                source_owner = converter.owner_text(features[int(identity)], report["profile"])
                if source_owner in ("", "国有", "国家", "国家所有") and not label["text"].startswith("国有土地"):
                    owner_alias_errors.append({"key": label["key"], "text": label["text"]})
                if source_owner in ("", "国有", "国家", "国家所有") and any(
                        line.strip() in ("国有", "国家", "国家所有") for line in label["text"].splitlines()):
                    owner_alias_errors.append({"key": label["key"], "reason": "generic state-land value repeated as parcel ID"})
    actual_text = Counter(e.dxf.text for e in doc.modelspace().query("TEXT"))
    actual_label_text_errors, target_owner_errors, start_point_errors = [], [], []
    unit = layout['scale'] / 1000
    actual_labels = list(doc.modelspace().query('TEXT'))
    for label in placements:
        lines = label['text'].splitlines()
        height = label['text_height_mm'] * unit
        width=max(converter.font_width(line,height,'LATIN' if label['key'].startswith('point:') else 'CJK',report['profile']) for line in lines)
        envelope_height=height*(1.4 if label['key'].startswith('point:') else 1.5*len(lines)+.2)
        if label['key'].startswith('point:'):
            envelope_height,width=converter.point_text_envelope(label['text'],height,report['profile'])
        x,y=label['center']
        envelope=rotate(converter.box(x-width/2,y-envelope_height/2,x+width/2,y+envelope_height/2),label['rotation'],origin=(x,y))
        if envelope.hausdorff_distance(Polygon(label['box']))>1e-6:
            actual_label_text_errors.append({'key':label['key'],'reason':'actual text dimensions differ from collision envelope'})
        angle = math.radians(label.get('rotation', 0))
        for row, text in enumerate(lines):
            dy = ((len(lines) - 1) / 2 - row) * height * 1.5
            center = (label['center'][0] - dy * math.sin(angle), label['center'][1] + dy * math.cos(angle))
            matches = [entity for entity in actual_labels if entity.dxf.text == text and
                entity.dxf.layer == ('OWNER_LABEL' if label['key'].startswith('owner:') else 'POINT_LABEL') and
                math.dist(tuple(entity.dxf.align_point)[:2], center) < 1e-7 and
                abs(entity.dxf.height - height) < 1e-7 and
                abs(entity.dxf.rotation - label.get('rotation', 0)) < 1e-7]
            if not matches:
                actual_label_text_errors.append({'key': label['key'], 'row': row,
                    'reason': 'actual DXF text position/height/rotation differs from checked envelope'})
        if label['key'].startswith('owner:%d:' % feature_index) and not label.get('peripheral'):
            if ''.join(lines) != ''.join(converter.owner_text(target, report['profile']).splitlines()):
                target_owner_errors.append({'key': label['key'], 'reason': 'target full name differs'})
            if label.get('owner_placement') == 'outside_callout':
                if not label.get('leader') or target['geometry'].intersects(Polygon(label['box'])) or \
                        LineString(label['leader']).distance(target['geometry'].exterior if target['geometry'].geom_type == 'Polygon'
                                                          else target['geometry'].boundary) > 1e-7:
                    target_owner_errors.append({'key': label['key'], 'reason': 'exterior target name lacks valid boundary callout'})
            elif not target['geometry'].covers(Polygon(label['box'])):
                target_owner_errors.append({'key': label['key'], 'reason': 'target name envelope leaves parcel'})
    context = {key: [{k: shape(v) if isinstance(v, dict) and 'type' in v and
                     ('coordinates' in v or 'geometries' in v) else v
                     for k, v in item.items()} for item in items]
               for key, items in report['neighbor_context'].items()}
    direction_request_errors = []
    if report['profile']['drawing'].get('repeat_four_sides'):
        regions = context['label_regions'] + context.get('uncovered_regions', [])
        regions = converter.four_side_regions(regions, context, target['geometry'])
        expected = Counter((str(r['oid']), r.get('part', 0), r.get('ring', 0), r.get('display_direction'))
                           for r in regions)
        original_targets=(layout.get('owner_groups') or {}).get('targets')
        requested = Counter((r['key'].split(':')[1], r.get('part'), r.get('ring'), r.get('display_direction'))
                            for r in (original_targets if original_targets is not None else layout_input['requests'])
                            if r['key'].startswith('owner:') and r.get('part') is not None)
        direction_request_errors = [repr(item) for item in (expected - requested).elements()]
        direction_request_errors += ['unexpected:' + repr(item) for item in (requested - expected).elements()]
    if mode == 'controls' and report['profile']['controls'].get('start_policy') == 'northwest_junction':
        locks, _ = converter.junction_locks(target['geometry'], context, report['profile']['drawing']['adjacency_tolerance_m'])
        if not report['profile']['controls']['lock_neighbor_junctions']:
            locks = {}
        with (directory / 'control_points.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        for part, role, ring, coordinates in converter.iter_rings(target['geometry']):
            expected_start, _ = converter.northwest_start(coordinates, locks.get((part, ring), ()))
            actual = next((row for row in rows if int(row['部件']) == part and int(row['环号']) == ring), None)
            if report['profile']['controls'].get('require_junction_points'):
                west,south,east,north=Polygon(coordinates).bounds
                junctions=[j['anchor'] for j in context['junctions'] if (j['part'],j['ring'])==(part,ring)
                    and j['anchor'][0]<=(west+east)/2 and j['anchor'][1]>=(south+north)/2]
                expected_xy=min(junctions or coordinates,key=lambda xy:((xy[0]-west)**2+(xy[1]-north)**2,xy[0],-xy[1]))
                good=actual is not None and math.dist(expected_xy,(float(actual['Y东坐标_m']),float(actual['X北坐标_m'])))<1e-7
            else:
                good=actual is not None and int(actual['源顶点索引'])==expected_start
            if not good:
                start_point_errors.append({'part': part, 'ring': ring, 'expected_vertex': expected_start})
    missing_j_text = [label["text"] for label in placements
                      if label["key"].startswith("point:") and actual_text[label["text"]] < 1]
    actual_context_errors = []
    request_lookup = {request["key"]: request for request in layout_input["requests"]}
    point_policy_errors = []
    point_offsets = []
    current_drawing = report['profile']['drawing']
    junction_exceptions={e['key']:e for e in layout.get('junction_font_exceptions',[])}
    symbol_points = [{'name': r['key'].split(':', 1)[1], 'xy': r['anchor'],
                      'part': r.get('part'), 'ring': r.get('ring')}
                     for r in layout_input['requests'] if r['key'].startswith('point:')]
    point_symbol_errors = inspect_point_symbols(doc, target['geometry'], symbol_points, unit, report['profile'], layout)
    if mode == 'controls':
        with (directory / 'control_points.csv').open(encoding='utf-8-sig', newline='') as stream:
            point_rows = list(csv.DictReader(stream))
        source_points = {r['试编点号']: (float(r['Y东坐标_m']), float(r['X北坐标_m'])) for r in point_rows}
        for row in point_rows:
            source_ring = converter.point_ring({'part': int(row['部件']), 'ring': int(row['环号'])}, target['geometry'])[2]
            vertex = int(row['源顶点索引']) if row['源顶点索引'] else None
            if vertex is None:
                xy=source_points[row['试编点号']]
                valid=source_ring.distance(Point(xy))<1e-7 and any(
                    (j['part'],j['ring'])==(int(row['部件']),int(row['环号'])) and math.dist(xy,j['anchor'])<1e-7
                    for j in context['junctions'])
            else:
                valid=vertex<len(source_ring.coords)-1 and math.dist(source_points[row['试编点号']], source_ring.coords[vertex])<=1e-7
            if not valid:
                point_symbol_errors.append({'name': row['试编点号'], 'reason': 'point table differs from original source vertex'})
        if set(source_points) != {p['name'] for p in symbol_points}:
            point_symbol_errors.append({'reason': 'CAD point inventory differs from source-point table'})
        for point in symbol_points:
            if point['name'] not in source_points or math.dist(point['xy'], source_points[point['name']]) > 1e-7:
                point_symbol_errors.append({'name': point['name'], 'reason': 'point symbol anchor differs from source-point table'})
    for request in layout_input['requests']:
        if request['key'].startswith('point:') and request.get('allow_leader', True):
            point_policy_errors.append({'key': request['key'], 'reason': 'J request permits a forbidden leader'})
    if current_drawing.get('uniform_J_font'):
        sizes={round(r['font_height']/unit,7) for r in layout_input['requests'] if r['key'].startswith('point:') and r['key'] not in junction_exceptions}
        if len(sizes)>1: point_policy_errors.append({'reason':'parcel J fonts are not uniform'})
        for key,exception in junction_exceptions.items():
            raw=request_lookup.get(key,{})
            if (not current_drawing.get('allow_junction_font_exceptions') or not raw.get('critical') or
                raw.get('font_height',0)/unit<current_drawing.get('junction_minimum_point_text_mm',1)-1e-7 or
                abs(raw.get('font_height',0)/unit-exception.get('font_height_mm',-1))>1e-7):
                point_policy_errors.append({'key':key,'reason':'unapproved or inconsistent rare junction font exception'})
    if report['profile']['controls'].get('require_junction_points'):
        for junction in source_junctions(target['geometry'],features,feature_index,current_drawing['adjacency_tolerance_m']):
            match=next((r for r in layout_input['requests'] if r['key'].startswith('point:') and
                (r.get('part'),r.get('ring'))==(junction['part'],junction['ring']) and math.dist(r['anchor'],junction['anchor'])<1e-7),None)
            if match is None or not any(p['key']==match['key'] for p in placements):
                point_policy_errors.append({'reason':'mandatory junction has no J symbol/text','junction':junction['anchor']})
    for label in placements:
        if label['key'].startswith('owner:') and abs(label['rotation'])>current_drawing.get('owner_max_rotation_deg',90)+1e-7:
            font_errors.append({'key':label['key'],'reason':'owner rotation exceeds configured angle'})
    for label in placements:
        if not label['key'].startswith('point:'):
            continue
        distance = math.dist(label['center'], request_lookup[label['key']]['anchor']) / unit
        point_offsets.append(distance)
        if label.get('leader') or distance > current_drawing['max_point_label_offset_mm'] + 1e-7:
            point_policy_errors.append({'key': label['key'], 'reason': 'J leader or excessive local offset', 'distance_mm': distance})
        allowed_minimum=(current_drawing.get('junction_minimum_point_text_mm',1) if label['key'] in junction_exceptions
                         else current_drawing['minimum_point_text_mm'])
        if label['text_height_mm'] < allowed_minimum - 1e-7:
            point_policy_errors.append({'key': label['key'], 'reason': 'J font below recorded minimum'})
    margin_errors = []
    try:
        _, expected_frame = converter.map_frame(target['geometry'], report['profile'], layout['scale'])
        if expected_frame.buffer(-.5 * unit).hausdorff_distance(shape(layout_input['bounds'])) > 1e-6:
            margin_errors.append('Actual map window differs from the reserved-margin frame')
    except ValueError as error:
        margin_errors.append(str(error))
    input_obstacles = [shape(item) for item in layout_input["obstacles"]]
    clearance = layout_input["clearance"]
    independent_leader_policy_errors = []
    actual_leaders = Counter(tuple((round(x, 7), round(y, 7)) for x, y in entity.get_points('xy'))
        for entity in doc.modelspace().query('LWPOLYLINE[layer=="LEADER"]'))
    for label in placements:
        if not label.get('leader'):
            continue
        raw = request_lookup[label['key']]
        kwargs = {f.name: raw[f.name] for f in fields(LabelRequest) if f.name in raw}
        for key in ('allowed_region', 'association_geometry', 'departure_zone', 'crossing_geometry'):
            if isinstance(kwargs.get(key), dict):
                kwargs[key] = shape(kwargs[key])
        request = LabelRequest(**kwargs)
        line = LineString(label['leader'])
        if request_leader_obstacle_conflicts(line, request, input_obstacles, clearance):
            independent_leader_policy_errors.append({'key': label['key'], 'reason': 'leader violates recorded departure/crossing policy'})
        signature = tuple((round(x, 7), round(y, 7)) for x, y in label['leader'])
        if actual_leaders[signature] <= 0:
            independent_leader_policy_errors.append({'key': label['key'], 'reason': 'actual DXF leader missing or changed'})
        else:
            actual_leaders[signature] -= 1
    if any(actual_leaders.values()):
        independent_leader_policy_errors.append({'reason': 'untracked actual DXF leaders'})
    actual_lines = [LineString(list(entity.get_points('xy')))
                    for entity in doc.modelspace().query('LWPOLYLINE[layer=="LEADER"]')]
    for i, first in enumerate(actual_lines):
        for j, second in enumerate(actual_lines[i + 1:], i + 1):
            if not first.intersects(second):
                continue
            start = converter.Point(first.coords[0])
            if start.distance(converter.Point(second.coords[0])) > 1e-8 or not first.intersection(second).equals(start):
                independent_leader_policy_errors.append({'leaders': [i, j], 'reason': 'actual DXF leaders intersect or overlap'})
    unit = layout["scale"] / 1000
    context_strokes = []
    for entity in doc.modelspace():
        if entity.dxf.layer not in ("NEIGHBOR_SEPARATOR", "SCHEMATIC_SEPARATOR"):
            continue
        if entity.dxftype() == "LWPOLYLINE":
            coordinates = list(entity.get_points("xy"))
        elif entity.dxftype() == "LINE":
            coordinates = [tuple(entity.dxf.start)[:2], tuple(entity.dxf.end)[:2]]
        else:
            actual_context_errors.append({"handle": entity.dxf.handle, "reason": "unsupported actual separator entity"})
            continue
        if len(coordinates) > 1:
            context_strokes.append((entity.dxf.handle, LineString(coordinates).buffer(max(0, clearance + .075 * unit - 1e-6))))
    independent_floating_separator_errors = []
    if report['profile']['drawing']['context_mode'] == 'separators':
        roots = [converter.Point(item.get('source_anchor', item['anchor'])) for item in context['separators']]
        parts = [LineString(e.get_points('xy')) for e in doc.modelspace().query('LWPOLYLINE')
                 if e.dxf.layer in ('NEIGHBOR_SEPARATOR', 'SCHEMATIC_SEPARATOR')]
        tolerance = max(1e-6, .02 * unit)
        connected = [p for p in parts if any(p.distance(root) <= tolerance for root in roots)]
        pending = [p for p in parts if not any(p is c for c in connected)]
        while pending and connected:
            found = [p for p in pending if any(p.distance(c) <= tolerance for c in connected)]
            if not found:
                break
            connected.extend(found)
            pending = [p for p in pending if not any(p is c for c in found)]
        independent_floating_separator_errors = [{'length_mm': p.length / unit, 'geometry': converter.mapping(p)} for p in pending]
    for label in placements:
        text_box = Polygon(label["box"])
        request = request_lookup[label["key"]]
        anchor = converter.Point(request["anchor"])
        owns_incident_context = any(0 < index <= layout["separator_count"]
                                   and input_obstacles[index].buffer(clearance).covers(anchor)
                                   for index in request["own_obstacles"])
        for handle, stroke in context_strokes:
            if stroke.intersects(text_box):
                actual_context_errors.append({"key": label["key"], "handle": handle, "reason": "actual separator overlaps text clearance"})
            if label.get("leader") and leader_obstacle_conflicts(LineString(label["leader"]), request["anchor"],
                    [stroke], (0,) if owns_incident_context and stroke.covers(anchor) else (), clearance=0):
                actual_context_errors.append({"key": label["key"], "handle": handle, "reason": "actual separator crosses leader"})
    detail_errors = []
    owner_branch_errors=inspect_owner_branches(doc,layout,layout_input,target['geometry'],features,report['profile'],context)
    for detail in layout.get("detail_views", {}).get("details", []):
        if detail["source_clip"]["max_coordinate_error_m"] != 0:
            detail_errors.append({"detail": detail["detail_id"], "reason": "source clip changed"})
        for label in detail.get("placements", []):
            ring = rings.get((label["part"], label["ring"]))
            if ring is None or ring.intersects(Polygon(label["box"])):
                detail_errors.append({"detail": detail["detail_id"], "name": label["name"],
                                      "reason": "label is not outside its source ring"})
    result = {
        "feature_index": feature_index, "parcel_id": report["parcel_id"],
        "mode": mode,
        "output": str(directory), "scale": layout["scale"],
        "scale_is_multiple_of_10": abs(layout["scale"] / 10 - round(layout["scale"] / 10)) < 1e-8,
        "source_hashes_unchanged": hashes(source) == baseline_hashes == report["source_hashes"],
        "template_source_unchanged": hashlib.sha256((ROOT / "data/模板.dxf").read_bytes()).hexdigest() == template_hash,
        "geometry_check": geometry_check,
        "original_template_audit_fixes": [{"code": str(item.code), "message": item.message}
                                           for item in original_template_audit.fixes],
        "template_preserved_count": template.get("preserved_template_entities"),
        "template_geometry_errors": template_geometry_errors,
        "header_fit_errors": header_fit_errors,
        "actual_plot_viewport_check": plot_check,
        "header_area_postprocess": header_area_fix,
        "header_area": template.get("header_area"),
        "point_expected": layout["point_labels_expected"], "point_placed": layout["point_labels_placed"],
        "labels_expected": layout["labels_expected"], "labels_placed": layout["labels_placed"],
        "unplaced": layout["unplaced"], "collision_check": layout["collision_check"],
        "independent_peripheral_errors": peripheral_errors,
        "owner_font_errors": font_errors, "missing_j_text": missing_j_text,
        "owner_alias_errors": owner_alias_errors,
        "nonadjacent_owner_requests": nonadjacent_owner_requests,
        "owner_anchor_association_errors": owner_anchor_association_errors,
        "detail_geometry_or_peripheral_errors": detail_errors,
        "actual_context_errors": actual_context_errors,
        'actual_label_text_errors': actual_label_text_errors, 'target_owner_errors': target_owner_errors,
        'direction_request_errors': direction_request_errors, 'start_point_errors': start_point_errors,
        'independent_leader_policy_errors': independent_leader_policy_errors,
        'point_policy_errors': point_policy_errors, 'margin_errors': margin_errors,
        'point_symbol_errors': point_symbol_errors,
        'owner_branch_errors':owner_branch_errors,
        'tiny_hole_symbol_exceptions': layout.get('tiny_hole_symbol_exceptions', []),
        'independent_floating_separator_errors': independent_floating_separator_errors,
        'J_leader_count': sum(p['key'].startswith('point:') and bool(p.get('leader')) for p in placements),
        'J_max_center_distance_mm': max(point_offsets, default=0),
        'point_omissions': layout.get('point_label_omissions', []),
        'map_margins_mm': layout.get('map_margins_mm'),
        "point_names_unavailable_in_main_or_details": layout.get("point_names_unavailable_in_main_or_details",
            [item["key"].split(":", 1)[1] for item in layout["unplaced"] if item["key"].startswith("point:")]),
        "details_count": len(layout.get("detail_views", {}).get("details", [])),
        "owner_request_policy": [{"key": request["key"], "priority": request["priority"],
                                  "required": request["required"]}
                                 for request in layout_input["requests"] if request["key"].startswith("owner:")],
        "execution_snapshot": (json.loads((directory / "execution_snapshot.json").read_text(encoding="utf-8"))
                               if (directory / "execution_snapshot.json").exists() else None),
        "stale_generated_files_archived": archive_stale_details(directory, layout, mode),
    }
    result["passed"] = (result["source_hashes_unchanged"] and result["template_source_unchanged"]
                        and result["scale_is_multiple_of_10"] and not template_geometry_errors and not header_fit_errors
                        and result["template_preserved_count"] == 30
                        and not peripheral_errors and not font_errors and not missing_j_text and not detail_errors
                        and not owner_alias_errors
                        and not nonadjacent_owner_requests
                        and not owner_anchor_association_errors
                        and not actual_context_errors
                        and not actual_label_text_errors and not target_owner_errors
                        and not direction_request_errors and not start_point_errors
                        and not independent_leader_policy_errors
                        and not point_policy_errors and not margin_errors and not point_symbol_errors
                        and not independent_floating_separator_errors and not owner_branch_errors
                        and not plot_check["errors"]
                        and not layout["unplaced"]
                        and layout["collision_check"].get("point_symbol_overlap_pairs", 0) == 0
                        and all(value == 0 for key, value in layout["collision_check"].items()
                                if key != "point_symbol_overlap_pairs" and isinstance(value, (int, float)))
                        and not result["point_names_unavailable_in_main_or_details"])
    result["geometry_passed"] = (result["source_hashes_unchanged"] and result["template_source_unchanged"]
                                 and result["scale_is_multiple_of_10"] and not template_geometry_errors
                                 and result["template_preserved_count"] == 30
                                 and geometry_check["max_coordinate_error_m"] == 0
                                 and geometry_check["dxf_audit_errors"] == 0)
    result["all_point_labels_in_main"] = result["point_placed"] == result["point_expected"]
    result["all_points_accessible_with_details"] = not result["point_names_unavailable_in_main_or_details"]
    result["main_labels_partial"] = bool(layout["unplaced"])
    result["boundary_owners_complete"] = not any(not item["key"].startswith("point:") for item in layout["unplaced"])
    result["strict_layout_constraints_passed"] = (not peripheral_errors and not detail_errors
        and not font_errors and not owner_alias_errors and not missing_j_text and not header_fit_errors
        and not nonadjacent_owner_requests
        and not owner_anchor_association_errors
        and not actual_context_errors
        and not actual_label_text_errors and not target_owner_errors
        and not direction_request_errors and not start_point_errors
        and not independent_leader_policy_errors
        and not point_policy_errors and not margin_errors and not point_symbol_errors
        and not independent_floating_separator_errors and not owner_branch_errors
        and not plot_check["errors"]
        and all(value == 0 for key, value in layout["collision_check"].items()
                if key != "point_symbol_overlap_pairs" and isinstance(value, (int, float))))
    result["verified_with_point_details"] = (result["geometry_passed"] and result["strict_layout_constraints_passed"]
        and result["boundary_owners_complete"] and result["all_points_accessible_with_details"])
    result["status"] = ("complete" if result["passed"] else
                        "verified_with_point_details_main_partial" if result["verified_with_point_details"] else
                        "geometry_verified_layout_partial" if result["geometry_passed"] else "verification_failed")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets", nargs="+", type=int, default=[3, 0, 9, 10, 11, 13])
    parser.add_argument("--render", nargs="*", type=int, default=[3, 10, 11])
    parser.add_argument("--output", type=Path, default=ROOT / "output/template_v3")
    parser.add_argument("--summary-name", default="batch_verification",
                        help="Separate summary name when independent target subsets run concurrently")
    parser.add_argument("--skip-run", action="store_true", help="Inspect already generated outputs only")
    args = parser.parse_args()
    if Path(args.summary_name).name != args.summary_name:
        parser.error("summary-name must be a filename stem without directories")
    shp = ROOT / "data/shp/宗地面.shp"
    baseline = hashes(shp)
    template_hash = template_spec(ROOT / "data/模板.dxf")["source_sha256"]
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    for index in args.targets:
        directory = args.output / ("new_oid%02d" % index)
        directory.mkdir(parents=True, exist_ok=True)
        start = time.monotonic()
        print(json.dumps({"starting_feature_index": index}, ensure_ascii=True), flush=True)
        try:
            if not args.skip_run:
                snapshot = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in list((ROOT / "code").glob("*.py")) +
                            [ROOT / "profiles/generic.json", ROOT / "profiles/updated_vectors.json"]}
                (directory / "execution_snapshot.json").write_text(
                    json.dumps({"code_sha256": snapshot, "started_unix": time.time()}, indent=2), encoding="utf-8")
                command = [sys.executable, str(ROOT / "code/shp_to_dxf.py"),
                           "--shp", str(shp), "--profile", str(ROOT / "profiles/updated_vectors.json"),
                           "--feature-index", str(index), "--output", str(directory)]
                if index not in args.render:
                    command.append("--no-render")
                process = subprocess.run(command, cwd=str(ROOT), stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT,
                                         env=dict(os.environ, PYTHONIOENCODING="utf-8"))
                (directory / "conversion.log").write_bytes(process.stdout)
                if process.returncode:
                    raise RuntimeError("Converter exit %d; see conversion.log" % process.returncode)
            result = validate_case(directory, index, baseline, template_hash)
        except Exception as error:
            result = {"feature_index": index, "passed": False, "error": str(error), "output": str(directory)}
        result["elapsed_seconds"] = round(time.monotonic() - start, 2)
        results.append(result)
        print(json.dumps({k: v for k, v in result.items() if k in
                          ("feature_index", "passed", "error", "scale", "point_expected", "point_placed", "elapsed_seconds")},
                         ensure_ascii=True), flush=True)
        (args.output / (args.summary_name + ".json")).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 新增矢量模板批量核验", "", "由 `code/validate_templates.py` 读取实际 DXF 和 QA 报告核验。",
             "", "| OID | 比例尺 | 主图点号已放/应放 | 详图数量 | 未放村组等注记 | 结果 |",
             "| --- | --- | --- | --- | --- | --- |"]
    for result in results:
        status = ("主图通过" if result["passed"] else
                  "村组齐，密集点由详图补足" if result.get("verified_with_point_details") else
                  "几何通过，排版待补" if result.get("geometry_passed")
                  else "待修复（见 JSON）")
        lines.append("| %s | %s | %s/%s | %s | %s | %s |" %
                     (result["feature_index"], result.get("scale", "—"), result.get("point_placed", "—"),
                      result.get("point_expected", "—"), result.get("details_count", "—"),
                      sum(not item["key"].startswith("point:") for item in result.get("unplaced", [])), status))
    lines.extend(["", "检查源文件哈希、模板原 30 个实体及坐标、比例尺为 10 的倍数、边界几何坐标、宋体村组、环外围位置、实际 J 文字及未放置/压盖报告。",
                  "点圈过近另行记录，若主图无法消除，需要检查生成的放大详图。以上是工程排版检查，不代替地方成果验收。"])
    (args.output / (args.summary_name + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
