"""Local same-name labels with short, oblique, source-traceable branch trees."""
from dataclasses import replace
from heapq import heappop, heappush
from itertools import islice
import math
import json
import sys

import shapely
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box, mapping, shape
from shapely.ops import nearest_points, polylabel, substring, unary_union
from shapely.strtree import STRtree
from shapely import get_num_coordinates, prepare

from adjoining import line_parts
from cartographic_text import wrap_owner_name
from labeling import _candidates, _blocks_leader, association_peers, near_anchor_association_valid
from sector_layout import centered_sector_candidate_centers, sector_candidate_centers


def _ring(geometry, part, ring):
    parts = [geometry] if geometry.geom_type=='Polygon' else list(geometry.geoms)
    return parts[part].exterior if ring==0 else parts[part].interiors[ring-1]


def _component(area):
    pieces = [area] if area.geom_type=='Polygon' and not area.is_empty and area.area>0 else [p for p in getattr(area,'geoms',()) if p.geom_type=='Polygon' and not p.is_empty and p.area>0]
    return max(pieces,key=lambda p:p.area) if pieces else None


def _same_outer_sector(members):
    """Inner contacts may share locally; distinct outer directions may not."""
    sectors={(m['part'],m.get('display_direction')) for m in members if m['ring']==0}
    return len(sectors)<=1


OUTER_SIDE_GAPS_MM=(16,20,24,12,10,8,6)


def side_label_centers(contact,direction,width,height,unit,reference=None,center=None):
    """Center on the complete real side, independent of line fragmentation."""
    if contact is None or contact.is_empty or direction is None:return ()
    x0,y0,x1,y1=contact.bounds
    center=center if center is not None else contact.centroid
    if reference is not None and not reference.is_empty:
        rx0,ry0,rx1,ry1=reference.bounds
        if direction in ('north','south'):
            tangent=max(rx0,min(rx1,contact.centroid.x))
            section=reference.convex_hull.boundary.intersection(LineString([(tangent,ry0-unit),(tangent,ry1+unit)]))
            if not section.is_empty:
                x0=x1=tangent;y0=section.bounds[1];y1=section.bounds[3]
        else:
            tangent=max(ry0,min(ry1,contact.centroid.y))
            y0=y1=tangent;x0=rx0;x1=rx1
        center=Point((x0+x1)/2,(y0+y1)/2)
    result=[]
    for gap in OUTER_SIDE_GAPS_MM:
        pad=gap*unit
        result.append({'north':(center.x,y1+height/2+pad),
            'south':(center.x,y0-height/2-pad),
            'east':(x1+width/2+pad,center.y),
            'west':(x0-width/2-pad,center.y)}[direction])
    return tuple(result)


def side_label_region(bounds,centers,direction,width,height,unit):
    """A fallback may move along a real side, never across to the opposite side."""
    if not centers:return bounds
    x0,y0,x1,y1=bounds.bounds
    axis=1 if direction in ('north','south') else 0
    sign=1 if direction in ('north','east') else -1
    extent=height/2 if axis==1 else width/2
    edge=centers[0][axis]-sign*(extent+OUTER_SIDE_GAPS_MM[0]*unit)
    if direction=='north':y0=max(y0,edge+6*unit)
    elif direction=='south':y1=min(y1,edge-6*unit)
    elif direction=='east':x0=max(x0,edge+6*unit)
    else:x1=min(x1,edge-6*unit)
    return box(x0,y0,x1,y1) if x1>x0 and y1>y0 else Polygon()


def outer_space_centers(request,unit):
    """Fill narrow feasible pockets missed by radial angle sampling."""
    import numpy as np
    import shapely
    step=2*unit
    ax,ay=request.anchor
    hw=request.width/2;hh=request.height/2
    md=request.max_distance
    reg=request.allowed_region
    ideal=request.preferred_centers[0] if request.preferred_centers else request.anchor
    if reg is not None:
        prepare(reg)
        rx0,ry0,rx1,ry1=reg.bounds
        x_lo=max(ax-md,rx0+hw-step);x_hi=min(ax+md,rx1-hw+step)
        y_lo=max(ay-md,ry0+hh-step);y_hi=min(ay+md,ry1-hh+step)
        if x_lo>x_hi or y_lo>y_hi:return ()
        gx_v=np.arange(math.floor((x_lo-ax)/step),math.ceil((x_hi-ax)/step)+1,dtype=float)*step
        gy_v=np.arange(math.floor((y_lo-ay)/step),math.ceil((y_hi-ay)/step)+1,dtype=float)*step
    else:
        count=math.ceil(md/step)
        gx_v=np.arange(-count,count+1,dtype=float)*step
        gy_v=gx_v
    if len(gx_v)==0 or len(gy_v)==0:return ()
    gx,gy=np.meshgrid(gx_v,gy_v,indexing='ij')
    dx=gx.ravel();dy=gy.ravel()
    dist_ok=(dx*dx+dy*dy)<=md*md+1e-12
    dx=dx[dist_ok];dy=dy[dist_ok]
    if not len(dx):
        return ()
    xs=ax+dx;ys=ay+dy
    if reg is not None:
        rects=shapely.box(xs-hw,ys-hh,xs+hw,ys+hh)
        valid=shapely.covers(reg,rects)
        xs=xs[valid];ys=ys[valid]
    candidates=[(float(x),float(y)) for x,y in zip(xs,ys)]
    return tuple(sorted(candidates,key=lambda xy:(math.dist(xy,ideal),math.dist(xy,request.anchor),xy)))


def _interior_point(area, blockers, unit, prepared_blockers=None):
    component = _component(area)
    bx0, by0, bx1, by1 = component.bounds
    tol = max(0.4 * unit, min(bx1 - bx0, by1 - by0) * 0.015)
    target = component
    if get_num_coordinates(component) > 200:
        simp = component.simplify(0.2 * unit, preserve_topology=True)
        if not simp.is_empty and simp.area > 0:
            target = simp
    point = polylabel(target, tolerance=tol)
    if target is not component and not component.covers(point):
        point = polylabel(component, tolerance=tol)
    blk_prep = prepared_blockers if prepared_blockers is not None else blockers
    if blk_prep.covers(point):
        clear = _component(area.difference(blockers))
        if clear is not None:
            cx0, cy0, cx1, cy1 = clear.bounds
            ctol = max(0.4 * unit, min(cx1 - cx0, cy1 - cy0) * 0.015)
            ctarget = clear
            if get_num_coordinates(clear) > 200:
                csimp = clear.simplify(0.2 * unit, preserve_topology=True)
                if not csimp.is_empty and csimp.area > 0:
                    ctarget = csimp
            point = polylabel(ctarget, tolerance=ctol)
            if ctarget is not clear and not clear.covers(point):
                point = polylabel(clear, tolerance=ctol)
    return point


def _gentle(line):
    coordinates = list(line.coords)
    vectors = [(b[0]-a[0],b[1]-a[1]) for a,b in zip(coordinates,coordinates[1:])]
    if len(coordinates) == 2 and vectors:
        L = math.hypot(*vectors[0])
        # Allow short straight 2-point leaders (e.g. near vertical wedges) without dogleg bends
        if L > 1e-7 and abs(vectors[0][0]) >= 0.05 * L:
            return True
    if any(abs(dx)<.15*math.hypot(dx,dy) for dx,dy in vectors):
        return False
    return all(a[0]*b[0]+a[1]*b[1] >= .342*math.hypot(*a)*math.hypot(*b)
               for a,b in zip(vectors,vectors[1:]))


def _tree_paths(edges, root, targets):
    """Noding permits real forks; shared strokes are drawn only once."""
    graph = {}
    def node(xy): return tuple(round(float(v),6) for v in xy[:2])
    for edge in line_parts(unary_union(edges)):
        coords = list(edge.coords)
        a,b = node(coords[0]),node(coords[-1])
        graph.setdefault(a,[]).append((b,edge.length))
        graph.setdefault(b,[]).append((a,edge.length))
    start = node(root)
    distances = {start:0}
    pending = [(0,start)]
    while pending:
        distance,current = heappop(pending)
        if distance != distances[current]: continue
        for other,length in graph.get(current,[]):
            if distance+length < distances.get(other,math.inf):
                distances[other]=distance+length
                heappush(pending,(distance+length,other))
    return [distances.get(node(point),math.inf) for point in targets]


def boundary_crossings(line,boundary):
    contact=line.intersection(boundary)
    points=[]
    def collect(part):
        if part.is_empty:return
        if part.geom_type=='Point':points.append((part.x,part.y))
        elif hasattr(part,'geoms'):
            for child in part.geoms:collect(child)
    collect(contact)
    return len({(round(x,7),round(y,7)) for x,y in points})


def _route(head, end, hard, own, boundary, rings, tree, text_box, bounds, unit, limit,index=None,ports=(),minimum_crossings=0,rust_scene=None):
    dx,dy = end[0]-head[0],end[1]-head[1]
    direct_len = math.hypot(dx, dy)
    if direct_len > limit:
        return None
    direct = LineString([head,end])
    if direct_len < 1e-7: return direct
    options_pts = [[head, end]]
    port_cands = []
    for port in ports:
        d1 = math.hypot(port[0] - head[0], port[1] - head[1])
        d2 = math.hypot(end[0] - port[0], end[1] - port[1])
        if d1 > 1e-7 and d2 > 1e-7 and d1 + d2 <= limit:
            port_cands.append((d1 + d2, port))
    port_cands.sort(key=lambda item: item[0])
    for _, port in port_cands[:12]:
        options_pts.append([head, port, end])
    mx, my = (head[0] + end[0]) * 0.5, (head[1] + end[1]) * 0.5
    for factor in (.15, -.15, .3, -.3):
        bx, by = mx - dy * factor, my + dx * factor
        if math.hypot(bx - head[0], by - head[1]) + math.hypot(end[0] - bx, end[1] - by) <= limit:
            options_pts.append([head, (bx, by), end])
    hx3, hy3 = head[0] + dx / 3.0, head[1] + dy / 3.0
    hx23, hy23 = head[0] + 2.0 * dx / 3.0, head[1] + 2.0 * dy / 3.0
    for factor in (.15, .3, .45):
        for sign in (-1, 1):
            for first, second in ((.6, 1), (1, .6)):
                p1x = hx3 - sign * dy * factor * first
                p1y = hy3 + sign * dx * factor * first
                p2x = hx23 - sign * dy * factor * second
                p2y = hy23 + sign * dx * factor * second
                plen = (math.hypot(p1x - head[0], p1y - head[1])
                        + math.hypot(p2x - p1x, p2y - p1y)
                        + math.hypot(end[0] - p2x, end[1] - p2y))
                if plen <= limit:
                    options_pts.append([head, (p1x, p1y), (p2x, p2y), end])
    index = index if index is not None else STRtree(hard)
    collided = list(index.query(direct, predicate='intersects'))
    bends = []
    margin = .2 * unit
    for i in collided[:10]:
        x0, y0, x1, y1 = hard[int(i)].bounds
        for bx in (x0 - margin, x1 + margin):
            for by in (y0 - margin, y1 + margin):
                blen = math.hypot(bx - head[0], by - head[1]) + math.hypot(end[0] - bx, end[1] - by)
                if blen <= limit:
                    bends.append((blen, (bx, by)))
    bends.sort(key=lambda item: item[0])
    for _, bend in bends[:24]:
        options_pts.append([head, bend, end])

    if rust_scene is not None:
        from rust_accel import filter_route_options
        candidates = filter_route_options(options_pts, bounds, text_box, rust_scene, own, unit, limit, bool(tree), minimum_crossings)
        if candidates is not None:
            best, best_score = None, None
            tree_union = unary_union(tree) if tree else None
            for orig_idx, crossings, line_len, hit_own in candidates:
                line = LineString(options_pts[orig_idx])
                if hit_own and any(_blocks_leader(line, Point(head), hard[i], True) for i in hit_own):
                    continue
                if tree_union is not None:
                    contact = line.intersection(tree_union)
                    if contact.length > 1e-7:
                        continue
                    pieces = list(contact.geoms) if hasattr(contact, 'geoms') else [contact]
                    hits = [p for p in pieces if p.geom_type == 'Point' and not p.is_empty]
                    if hits:
                        at = min(hits, key=lambda p: line.project(p))
                        line = substring(line, 0, line.project(at))
                        if line.geom_type != 'LineString' or line.length < 1e-7:
                            continue
                    elif Point(end).distance(tree_union) > 1e-7:
                        continue
                    vector = (line.coords[-1][0] - line.coords[-2][0], line.coords[-1][1] - line.coords[-2][1])
                    incident = [s for s in tree if s.distance(Point(line.coords[-1])) < 1e-7]
                    if incident:
                        tangent = (incident[0].coords[-1][0] - incident[0].coords[0][0], incident[0].coords[-1][1] - incident[0].coords[0][1])
                        if abs(vector[0] * tangent[0] + vector[1] * tangent[1]) < .342 * math.hypot(*vector) * math.hypot(*tangent):
                            continue
                    crossings = boundary_crossings(line, boundary)
                score = (crossings, line.length)
                if best_score is None or score < best_score:
                    best, best_score = line, score
                if crossings <= minimum_crossings:
                    return line
            return best

    options = [LineString(pts) for pts in options_pts]
    best,best_score=None,None
    prepare(text_box); prepare(boundary)
    for mask in rings: prepare(mask)
    tree_union=unary_union(tree) if tree else None
    for line in sorted(options,key=lambda p:p.length):
        if not line.is_simple or line.length>limit or not bounds.covers(line) or not _gentle(line): continue
        if text_box.intersects(line) and line.intersection(text_box).length>1e-7: continue
        if boundary.intersects(line) and line.intersection(boundary).length>1e-7: continue  # Do not run along a source edge.
        if line.length>4*unit and any(mask.intersects(line) and any(p.length>4*unit for p in line_parts(line.intersection(mask))) for mask in rings): continue
        if any(_blocks_leader(line,Point(head),hard[int(i)],int(i) in own)
               for i in index.query(line,predicate='intersects')): continue
        if tree_union is not None:
            contact=line.intersection(tree_union)
            if contact.length>1e-7: continue
            pieces=list(contact.geoms) if hasattr(contact,'geoms') else [contact]
            hits=[p for p in pieces if p.geom_type=='Point' and not p.is_empty]
            if hits:
                at=min(hits,key=lambda p:line.project(p))
                line=substring(line,0,line.project(at))
                if line.geom_type!='LineString' or line.length<1e-7: continue
            elif Point(end).distance(tree_union)>1e-7: continue
            # A branch must join obliquely, rather than form a perpendicular T.
            vector=(line.coords[-1][0]-line.coords[-2][0],line.coords[-1][1]-line.coords[-2][1])
            incident=[s for s in tree if s.distance(Point(line.coords[-1]))<1e-7]
            if incident:
                tangent=(incident[0].coords[-1][0]-incident[0].coords[0][0],incident[0].coords[-1][1]-incident[0].coords[0][1])
                if abs(vector[0]*tangent[0]+vector[1]*tangent[1])<.342*math.hypot(*vector)*math.hypot(*tangent): continue
        crossings=boundary_crossings(line,boundary)
        score=(crossings,line.length)
        if best_score is None or score<best_score:best,best_score=line,score
        if crossings<=minimum_crossings:return line
    return best


def _routing_scene(members,base,fixed,other_edges,geometry,points,circle_indices,unit,clearance,source_scene=None):
    from shapely import get_num_coordinates
    from rust_accel import buffer_cached, simplify_cached
    cache={} if source_scene is None else source_scene
    circle_slots={index-1 for index in circle_indices.values()}
    if 'buffers' not in cache:
        cache['buffers']=[buffer_cached(g, min(clearance,.15*unit) if i in circle_slots else clearance, 4)
                          for i,g in enumerate(base[1:])]
    extra=[p.box for p in fixed]+list(other_edges)+[p.leader for p in fixed if p.leader is not None]
    common=cache['buffers']+[buffer_cached(g, clearance, 4) for g in extra]
    # Source areas are exclusion territories, not printed strokes. Inflating
    # adjacent tiny holes can wrongly cover a valid head inside its own hole.
    if 'holes' not in cache:
        cache['holes']=[(p,r,Polygon(hole)) for p,polygon in enumerate([geometry] if geometry.geom_type=='Polygon' else geometry.geoms)
                        for r,hole in enumerate(polygon.interiors,1)]
    holes=cache['holes']
    polygons=cache.setdefault('polygons',{});ring_masks=cache.setdefault('masks',{})
    identities={(m['part'],m['ring']) for m in members}
    for key in identities:
        if key not in polygons:
            pg_new = Polygon(_ring(geometry,*key))
            prepare(pg_new)
            polygons[key] = pg_new
        if key not in ring_masks:
            pg=polygons[key]
            pg_proxy=simplify_cached(pg, max(0.2*unit, 1.0)) if get_num_coordinates(pg)>400 else pg
            ring_masks[key]=pg_proxy.buffer(.55*unit, quad_segs=4).difference(pg_proxy.buffer(-.55*unit, quad_segs=4))
            prepare(ring_masks[key])
    masks=[ring_masks[key] for key in identities]
    targets={}
    member_rings={(m['part'],m['ring']) for m in members}
    hard_all=common+[hole for p,r,hole in holes if (p,r) not in member_rings]
    index_all=STRtree(hard_all)
    for member in members:
        head=Point(member['representative_point'])
        own={circle_indices[p['name']]-1 for p in points if (p['part'],p['ring'])==(member['part'],member['ring'])
            and common[circle_indices[p['name']]-1].covers(head)}
        source=member.get('_contact_geom') if member.get('_contact_geom') is not None else (shape(member['contact_geometry']) if member.get('contact_geometry') else _ring(geometry,member['part'],member['ring']))
        blockers=unary_union([hard_all[int(i)] for i in index_all.query(source,predicate='intersects')])
        free=source.difference(blockers)
        ports=[]
        for line in sorted(line_parts(free),key=lambda p:(p.distance(head),-p.length))[:12]:
            nearest=line.project(head)
            guard=min(.02*unit,line.length/4)
            stations=[max(guard,min(line.length-guard,nearest+offset*unit)) for offset in (0,-.5,.5)]
            stations += [line.length*fraction for fraction in (.5,.25,.75)]
            ports += [tuple(line.interpolate(station).coords[0]) for station in stations]
        targets[member['key']]=(hard_all,own,index_all,ports,polygons[member['part'],member['ring']])
    boundary=geometry.boundary.intersection(MultiPoint([m['representative_point'] for m in members]).buffer(50*unit))
    return targets,boundary,masks


def _network(members, label, scene, bounds, unit, limit, rust_scene=None):
    heads=[m['representative_point'] for m in members]
    center=MultiPoint(heads).centroid
    roots=[nearest_points(center,label.box)[1]]
    roots += [label.box.exterior.interpolate(f,normalized=True) for f in (.1,.3,.5,.7,.9)]
    targets,boundary,source_masks=scene
    if len(members)==1:
        head=tuple(heads[0])
        hx0, hy0 = head
        bx0, by0, bx1, by1 = label.box_bounds
        if not label.rotation:
            for port in targets[members[0]['key']][3]:
                dx, dy = port[0] - hx0, port[1] - hy0
                length = math.hypot(dx, dy)
                if length < 1e-7:
                    continue
                ux, uy = dx / length, dy / length
                # Analytical ray-AABB entry distance (replaces Shapely LineString.intersection)
                tmin, tmax = 0.0, limit
                if abs(ux) < 1e-12:
                    if hx0 < bx0 or hx0 > bx1:
                        continue
                else:
                    inv = 1.0 / ux
                    t1, t2 = (bx0 - hx0) * inv, (bx1 - hx0) * inv
                    if t1 > t2:
                        t1, t2 = t2, t1
                    if t1 > tmin:
                        tmin = t1
                    if t2 < tmax:
                        tmax = t2
                    if tmin > tmax:
                        continue
                if abs(uy) < 1e-12:
                    if hy0 < by0 or hy0 > by1:
                        continue
                else:
                    inv = 1.0 / uy
                    t1, t2 = (by0 - hy0) * inv, (by1 - hy0) * inv
                    if t1 > t2:
                        t1, t2 = t2, t1
                    if t1 > tmin:
                        tmin = t1
                    if t2 < tmax:
                        tmax = t2
                    if tmin > tmax:
                        continue
                t_hit = tmin if tmin >= 0.0 else tmax
                if 0.0 <= t_hit <= limit:
                    roots.append(Point(hx0 + ux * t_hit, hy0 + uy * t_hit))
        else:
            lb_bnd = label.box.boundary
            hpt = Point(head)
            for port in targets[members[0]['key']][3]:
                dx, dy = port[0] - hx0, port[1] - hy0
                length = math.hypot(dx, dy)
                if length < 1e-7:
                    continue
                ray = LineString([head, (hx0 + dx / length * limit, hy0 + dy / length * limit)])
                contact = ray.intersection(lb_bnd)
                hits = [point for point in (contact.geoms if hasattr(contact, 'geoms') else [contact]) if point.geom_type == 'Point']
                if hits:
                    roots.append(min(hits, key=lambda point: point.distance(hpt)))
    seen_roots=set()
    unique_roots=[]
    tol_root=max(1e-6,0.1*unit)
    for r in roots:
        rk=(round(r.x/tol_root),round(r.y/tol_root))
        if rk not in seen_roots:
            seen_roots.add(rk)
            unique_roots.append(r)
    roots=unique_roots
    best,best_score=None,None
    ideal_crossings=len({(m['part'],m['ring']) for m in members if m['ring']})
    head_inside_cache={}
    endpoint_inside_cache={}
    for root in roots:
        if len(members) == 1 and math.hypot(heads[0][0] - root.x, heads[0][1] - root.y) > limit:
            continue
        edges=[]
        successful=True
        for member in sorted(members,key=lambda m:Point(m['representative_point']).distance(root)):
            mk=member['key']
            head=tuple(member['representative_point'])
            if edges and Point(head).distance(unary_union(edges))<1e-7: continue
            hard,own,index,ports,source_polygon=targets[mk]
            if mk not in head_inside_cache:
                prepare(source_polygon)
                head_inside_cache[mk]=bool(source_polygon.contains(Point(head)))
            h_in=head_inside_cache[mk]
            if not edges:
                endpoints=[(root.x,root.y)]
            else:
                candidates=[Point(edge.coords[i]) for edge in edges for i in (0,-1)]
                candidates += [nearest_points(Point(head),edge)[1] for edge in edges]
                candidates += [edge.interpolate(f,normalized=True) for edge in edges for f in (.25,.5,.75)]
                endpoints=[(p.x,p.y) for p in sorted(candidates,key=lambda p:p.distance(Point(head)))[:12]]
            found=None
            for endpoint in endpoints:
                if math.hypot(head[0]-endpoint[0],head[1]-endpoint[1])>limit:
                    continue
                ek=(id(source_polygon),endpoint[0],endpoint[1])
                e_in=endpoint_inside_cache.get(ek)
                if e_in is None:
                    e_in=bool(source_polygon.contains(Point(endpoint)))
                    endpoint_inside_cache[ek]=e_in
                minimum=int(h_in!=e_in)
                found=_route(head,endpoint,hard,own,boundary,source_masks,edges,label.box,bounds,unit,limit,index,ports,minimum,rust_scene=rust_scene)
                if found is not None: break
            if found is None:
                successful=False
                break
            edges.append(found)
        if not successful or not edges: continue
        paths=_tree_paths(edges,(root.x,root.y),heads)
        extent=unary_union(edges).bounds
        if max(paths,default=0)>limit or max(extent[2]-extent[0],extent[3]-extent[1])>limit: continue
        crossings=boundary_crossings(unary_union(edges),boundary)
        score=(crossings,sum(edge.length for edge in edges))
        if best_score is None or score<best_score:
            best,best_score=(edges,(root.x,root.y),paths),score
        if crossings<=ideal_crossings:return best
    return best


def _box_min_dist_to_bounds(bb1, bb2):
    dx = bb1[0] - bb2[2] if bb2[2] < bb1[0] else (bb2[0] - bb1[2] if bb1[2] < bb2[0] else 0.0)
    dy = bb1[1] - bb2[3] if bb2[3] < bb1[1] else (bb2[1] - bb1[3] if bb1[3] < bb2[1] else 0.0)
    return math.hypot(dx, dy)


def consolidate_owner_labels(requests,specs,placed,unplaced,obstacles,geometry,points,circle_indices,bounds,unit,profile,text_width,features=(),candidate_limit=4):
    from rust_accel import buffer_cached as _bc, simplify_cached as _sc
    drawing=profile['drawing']
    radius=drawing['owner_group_radius_mm']*unit
    clearance=drawing['clearance_mm']*unit
    limit=drawing['owner_group_branch_mm']*unit
    lookup={r.key:r for r in requests}
    original={p.key:p for p in placed}
    target_keys={r.key for r in requests if r.key.startswith('owner:') and specs[r.key].get('peripheral')}
    fixed=[p for p in placed if p.key not in target_keys]
    circle_slots=set(circle_indices.values())
    head_obstacles=[_bc(g, min(clearance,.15*unit) if i in circle_slots else clearance, 4)
                    for i,g in enumerate(obstacles) if i]
    head_obstacles += [_bc(p.box, clearance, 4) for p in fixed]
    head_obstacles += [_bc(p.leader, clearance, 4) for p in fixed if p.leader is not None]
    head_blockers=unary_union(head_obstacles)
    prepare(head_blockers)
    prepare(geometry)
    prepare(bounds)
    part_polys = {}
    part_centroids = {}
    polys_all = [geometry] if geometry.geom_type=='Polygon' else list(geometry.geoms)
    for pidx, pgeom in enumerate(polys_all):
        ext_poly = Polygon(pgeom.exterior.coords)
        prepare(ext_poly)
        part_polys[pidx] = ext_poly
        part_centroids[pidx] = ext_poly.centroid
    # Hoist invariant exterior exclusion polygon ONCE outside attempt().
    holes=unary_union([Polygon(ring) for polygon in polys_all for ring in polygon.interiors])
    holes_empty=holes.is_empty
    if not holes_empty:
        prepare(holes)
    main_ext_union = unary_union(list(part_polys.values())) if len(part_polys) > 1 else part_polys[0]
    exterior_base_allowed = bounds.difference(main_ext_union)
    if not holes_empty:
        exterior_base_allowed = exterior_base_allowed.difference(holes)
    prepare(exterior_base_allowed)
    targets=[]
    for key in sorted(target_keys):
        request,spec=lookup[key],specs[key]
        region=spec['region']
        area=region['geometry']
        contact=request.association_geometry
        if spec['ring']==0 and contact is not None:
            if get_num_coordinates(contact) > 200:
                lp = line_parts(contact)
                c_buf = unary_union(shapely.buffer(lp, 1.4*unit, quad_segs=2)) if lp else contact.buffer(1.4*unit, quad_segs=2)
            else:
                c_buf = contact.buffer(1.4*unit, quad_segs=4)
            local=area.intersection(c_buf)
            if not local.is_empty: area=local
            sec=spec.get('sector_polygon')
            if sec is not None and not sec.is_empty:
                in_sec=area.intersection(sec)
                if not in_sec.is_empty and in_sec.area > 1e-6:
                    area=in_sec
        else:
            area=area.intersection(Polygon(_ring(geometry,spec['part'],spec['ring'])))
        component=_component(area)
        if component is None:
            # A display territory can sit outside the hole. The callout target
            # must come from its actual contact's inward side instead.
            if spec['ring'] and contact is not None and spec['oid'] is None:
                hole=Polygon(_ring(geometry,spec['part'],spec['ring']))
                if contact.is_ring:
                    area=hole
                elif get_num_coordinates(contact) > 200:
                    lp = line_parts(contact)
                    c_buf = unary_union(shapely.buffer(lp, 3*unit, quad_segs=2)) if lp else contact.buffer(3*unit, quad_segs=2)
                    area=hole.intersection(c_buf)
                else:
                    area=hole.intersection(contact.buffer(3*unit, quad_segs=4))
                supplied=unary_union([f['geometry'] for f in features if f['geometry'] is not geometry])
                area=area.difference(supplied)
                component=_component(area)
            if component is None: continue
        interior=_interior_point(area,head_blockers,unit,prepared_blockers=head_blockers)
        targets.append({'key':key,'name':''.join(spec['lines']),'oid':spec['oid'],
            'part':spec['part'],'ring':spec['ring'],'display_direction':spec.get('display_direction'),
            'representative_point':(interior.x,interior.y),'region':mapping(area),
            '_region_poly':area,
            'contact_geometry':mapping(contact) if contact is not None else None,
            '_contact_geom':contact,
            'layout_contact':mapping(region['continuous_layout_contact']) if region.get('wraparound_layout') and region.get('continuous_layout_contact') is not None else None,
            '_layout_contact':region['continuous_layout_contact'] if region.get('wraparound_layout') and region.get('continuous_layout_contact') is not None else None,
            'anchor_before':request.anchor})
    for t in targets:
        prepare(t['_region_poly'])
    missing_targets=target_keys-{m['key'] for m in targets}
    clusters=[]
    for target in sorted(targets,key=lambda m:(m['name'],m['representative_point'])):
        available=[group for group in clusters if group[0]['name']==target['name'] and
                   _same_outer_sector([*group,target]) and
                   all(math.dist(target['representative_point'],m['representative_point'])<=radius for m in group)]
        if available:
            min(available,key=lambda group:sum(math.dist(target['representative_point'],m['representative_point']) for m in group)).append(target)
        else: clusters.append([target])
    final_requests=[r for r in requests if r.key not in target_keys]
    failures=[p for p in unplaced if p['key'] not in target_keys]
    groups,edges,decisions=[],[],[]
    main_safe = geometry.difference(holes) if not holes_empty else geometry
    prepare(main_safe)
    geom_boundary_prep = geometry.boundary
    prepare(geom_boundary_prep)
    base_obstacles_buffered = [_bc(g, clearance, 4) for g in obstacles]
    from rust_accel import build_rust_route_scene, build_rust_scene, extend_rust_scene
    base_rust_scene = build_rust_scene(base_obstacles_buffered)
    class _AttemptObsCtx:
        __slots__ = ('_rs',)
        def __init__(self, rs):
            self._rs = rs
        def get_rust_scene(self):
            return self._rs
    extra_buf_cache = {}
    def _buf_cached(geom):
        gid = id(geom)
        val = extra_buf_cache.get(gid)
        if val is None or val[0] is not geom:
            b = geom.buffer(clearance, quad_segs=4)
            extra_buf_cache[gid] = (geom, b)
            return b
        return val[1]
    def needs_inner_leader(member,text_box):
        if not member['ring']:
            return False
        rp = member.get('_region_poly') or shape(member['region'])
        return not rp.covers(text_box)

    source_scene={}

    def attempt(members,local_limit=None,sizes=None,skip_phase1=False):
        local_limit=local_limit or limit
        host=members[0]['key']
        old=original.get(host)
        extra_static = [p.box for p in fixed] + list(edges) + [p.leader for p in fixed if p.leader is not None]
        static = list(obstacles) + extra_static
        extra_buf = [_buf_cached(g) for g in extra_static]
        buffered = base_obstacles_buffered + extra_buf
        tree = STRtree(buffered)
        attempt_ctx = _AttemptObsCtx(extend_rust_scene(base_rust_scene, extra_buf)) if base_rust_scene is not None else None
        printed=static[1:]
        printed_tree=STRtree(printed) if printed else None
        if len(members)==1 and members[0]['ring']==0:
            allowed=exterior_base_allowed
        else:
            source_polygons=unary_union([Polygon(_ring(geometry,m['part'],m['ring'])) for m in members])
            allowed=bounds.difference(source_polygons)
            if not holes_empty:
                allowed=allowed.difference(holes)
        if len(members)==1 and not members[0]['ring']:
            exterior=specs[host].get('exterior_allowed')
            if exterior is not None:allowed=allowed.intersection(exterior)
        scene = None
        rust_route_scene = None
        if len(members)>1:
            allowed=allowed.difference(MultiPoint([m['representative_point'] for m in members]).convex_hull.buffer(unit, quad_segs=4))
        if allowed is not exterior_base_allowed:
            prepare(allowed)
        if (old is not None and specs[host]['height']>=drawing['owner_text_mm']*unit-1e-8 and
                members[0]['ring']>0 and len(members)==1 and old.leader is None and
                abs(old.rotation)<=drawing['owner_max_rotation_deg'] and not needs_inner_leader(members[0],old.box) and
                allowed.covers(old.box) and not len(tree.query(old.box,predicate='intersects')) and
                near_anchor_association_valid(old.box,lookup[host],association_peers(lookup[host],requests),clearance)):
            return lookup[host],old,[],None,[],True
        center=MultiPoint([m['representative_point'] for m in members]).centroid
        preferred=tuple(p.center for m in members if (p:=original.get(m['key'])) is not None)
        options=[]
        for width in (12,10,8,6,5):
            lines=wrap_owner_name(members[0]['name'],width)
            if lines not in options: options.append(lines)
        # Exhaust movement, wrapping and routing at normal size before shrinking.
        base_allowed=allowed
        sector_poly=specs[host].get('sector_polygon') if (len(members)==1 and not members[0]['ring']) else None
        has_sector=sector_poly is not None and not sector_poly.is_empty
        if has_sector:
            prepare(sector_poly)
            if base_allowed is exterior_base_allowed and bounds.covers(sector_poly) and (holes_empty or not sector_poly.intersects(holes)):
                unled_allowed_base = sector_poly
            else:
                unled_allowed_base = base_allowed.intersection(sector_poly)
                prepare(unled_allowed_base)
        else:
            unled_allowed_base = base_allowed
        all_owner_pairs = [(other.box, other.box_bounds) for other in fixed if other.key.startswith('owner:')]
        same_name_pairs = [(other.box, other.box_bounds) for other in fixed if other.key.startswith('owner:') and other.text.replace('\n','')==members[0]['name']]
        def _any_within(lbl, pairs, thr):
            if not pairs:
                return False
            lb = lbl.box_bounds
            if not lbl.rotation:
                return any(_box_min_dist_to_bounds(lb, obb) < thr for _, obb in pairs)
            return any(_box_min_dist_to_bounds(lb, obb) < thr and lbl.box.distance(ob) < thr for ob, obb in pairs)
        def _any_within_eq(lbl, pairs, thr):
            if not pairs:
                return False
            lb = lbl.box_bounds
            if not lbl.rotation:
                return any(_box_min_dist_to_bounds(lb, obb) <= thr for _, obb in pairs)
            return any(_box_min_dist_to_bounds(lb, obb) <= thr and lbl.box.distance(ob) <= thr for ob, obb in pairs)
        contact_cached = members[0].get('_contact_geom') if len(members)==1 else None
        layout_contact_cached = members[0].get('_layout_contact') if len(members)==1 else None
        part_poly_m0 = part_polys.get(members[0]['part']) if len(members)==1 else None
        part_center_m0 = part_centroids.get(members[0]['part']) if (len(members)==1 and layout_contact_cached is not None) else None
        size_pool = sizes if sizes is not None else (drawing['owner_text_mm'], 1.8, drawing['minimum_text_mm'])
        for size in dict.fromkeys(max(value,drawing['minimum_text_mm']) for value in size_pool):
            height=size*unit
            crossing_fallback=None
            # Phase 1: exhaust ALL unleadered wraps (1-line and 2-line) inside sector before resorting to leaders.
            unled_modes=(() if skip_phase1 else ((True,False) if len(members)==1 and not members[0]["ring"] and members[0].get("display_direction") else ((False,) if len(members)==1 else ())))
            last_near_preferred=()
            same_name_boxes=same_name_pairs
            prep_cache={}
            for side_search in unled_modes:
                for lines in options:
                    allowed=base_allowed
                    if len(members)==1 and members[0]['ring']:
                        area=members[0].get('_region_poly') or shape(members[0]['region'])
                        bx0,by0,bx1,by1=area.bounds
                        width=max(text_width(line,height) for line in lines)
                        text_height=height*(1.5*len(lines)+.2)
                        if bx1-bx0>=width+2*clearance and by1-by0>=text_height+2*clearance:
                            inside=replace(lookup[host],text='\n'.join(lines),anchor=(center.x,center.y),
                                height=text_height,width=width,allowed_region=area,peripheral_ring=None,
                                allow_leader=False,no_leader_distance=0,rotation=0,
                                preferred_centers=((center.x,center.y),))
                            near=next(_candidates(inside,tree,buffered,bounds,clearance,obstacle_context=attempt_ctx,candidate_limit=1),None)
                            if near is not None:
                                specs[host].update(lines=lines,height=height,inner_name_inside=True)
                                return inside,near,[],None,[],True
                    if len(members)==1 and not members[0]['ring']:
                        line_key = tuple(lines)
                        if line_key not in prep_cache:
                            width=max(text_width(line,height) for line in lines)
                            text_height=height*(1.5*len(lines)+.2)
                            contact=contact_cached
                            alternatives=[]
                            for arc in sorted(line_parts(contact), key=lambda a: -a.length)[:16] if contact is not None else []:
                                for fraction in (.5,.4,.6,.25,.75):
                                    at=arc.length*fraction
                                    p=arc.interpolate(at)
                                    a,b=arc.interpolate(max(0,at-unit)),arc.interpolate(min(arc.length,at+unit))
                                    dx,dy=b.x-a.x,b.y-a.y
                                    length=math.hypot(dx,dy)
                                    if not length:continue
                                    for sign in (-1,1):
                                        nx,ny=-dy/length*sign,dx/length*sign
                                        support=(abs(nx)*width+abs(ny)*text_height)/2+unit
                                        if part_poly_m0.covers(Point(p.x+nx*unit,p.y+ny*unit)):continue
                                        support+=6*unit
                                        xy=(p.x+nx*support,p.y+ny*support)
                                        rectangle=box(xy[0]-width/2,xy[1]-text_height/2,xy[0]+width/2,xy[1]+text_height/2)
                                        if not unled_allowed_base.covers(rectangle):continue
                                        gap=rectangle.distance(printed[int(printed_tree.nearest(rectangle))]) if printed_tree is not None else 5*unit
                                        alternatives.append((abs(fraction-.5)*6*unit-min(gap,3*unit),xy))
                            layout_contact=layout_contact_cached
                            side_centers=side_label_centers(contact,members[0].get('display_direction'),width,text_height,unit,layout_contact,part_center_m0)
                            use_centered = drawing.get('owner_label_style', 'classic') == 'sector_centered'
                            if has_sector:
                                if use_centered:
                                    sector_centers = centered_sector_candidate_centers(
                                        contact, sector_poly, width, text_height, unit, geometry,
                                        members[0].get('display_direction'), bounds=bounds,
                                    )
                                else:
                                    sector_centers = sector_candidate_centers(
                                        contact, sector_poly, width, text_height, unit, geometry,
                                        members[0].get('display_direction'),
                                    )
                            else:
                                sector_centers = ()
                            if has_sector:
                                side_centers_use=tuple(xy for xy in side_centers if sector_poly.covers(Point(xy)))
                            else:
                                side_centers_use=side_centers
                            association=layout_contact if layout_contact is not None else contact
                            if use_centered and sector_centers:
                                seed_center = sector_centers[0]
                                pref_tup = sector_centers + side_centers_use + tuple(xy for _, xy in sorted(alternatives)) + tuple(lookup[host].preferred_centers)
                            else:
                                seed_center=(side_centers_use[0] if side_centers_use else (sector_centers[0] if sector_centers else (side_centers[0] if side_centers else None)))
                                pref_tup=side_centers_use+sector_centers+tuple(xy for _,xy in sorted(alternatives))+tuple(lookup[host].preferred_centers)
                            side_anchor=nearest_points(association,Point(seed_center))[0] if (seed_center and association is not None) else None
                            prep_cache[line_key]=(width,text_height,side_centers,side_centers_use,association,seed_center,side_anchor,pref_tup)
                        width,text_height,side_centers,side_centers_use,association,seed_center,side_anchor,pref_tup=prep_cache[line_key]
                        cand_allowed=unled_allowed_base
                        if side_search and members[0].get('display_direction'):
                            side_reg=side_label_region(bounds,side_centers,members[0]['display_direction'],width,text_height,unit)
                            clipped=unled_allowed_base.intersection(side_reg)
                            if not has_sector or (not clipped.is_empty and clipped.area>=width*text_height*1.1):
                                cand_allowed=clipped
                                prepare(cand_allowed)
                        use_centered_mode = drawing.get('owner_label_style', 'classic') == 'sector_centered'
                        near_request=replace(lookup[host], text='\n'.join(lines),
                            anchor=(side_anchor.x,side_anchor.y) if side_anchor is not None else lookup[host].anchor,
                            association_geometry=association,
                            height=text_height,width=width,
                            max_distance=max(lookup[host].max_distance, 65*unit) if (has_sector and use_centered_mode) else lookup[host].max_distance,
                            preferred_centers=pref_tup,
                            allowed_region=cand_allowed, allow_leader=False,
                            no_leader_distance=max(drawing['owner_no_leader_gap_mm'],45 if (has_sector and use_centered_mode) else (28 if members[0].get('display_direction') else 0))*unit)
                        if not side_search:
                            near_request=replace(near_request,preferred_centers=near_request.preferred_centers+outer_space_centers(near_request,unit))
                            if not last_near_preferred:
                                last_near_preferred=near_request.preferred_centers
                        for angle in (0,30,-30,60,-60):
                            if abs(angle)>drawing['owner_max_rotation_deg']: continue
                            alternative=replace(near_request,rotation=angle)
                            near=None
                            fallback=None
                            balanced=[]
                            for label in islice(_candidates(alternative,tree,buffered,bounds,clearance,
                                    association_peers(alternative,requests),obstacle_context=attempt_ctx,candidate_limit=64),64):
                                if needs_inner_leader(members[0],label.box):continue
                                if has_sector and not sector_poly.covers(label.box):continue
                                if side_search and _any_within(label,all_owner_pairs,4*unit):continue
                                if drawing.get('owner_dedup_mode', 'off') == 'smart_cap' and _any_within_eq(label,all_owner_pairs,max(clearance, 2.5 * unit)):
                                    continue
                                if fallback is None:fallback=label
                                ideal=seed_center if seed_center is not None else near_request.anchor
                                aligned=(not side_centers_use or abs(label.center[0 if members[0].get('display_direction') in ('north','south') else 1]-side_centers_use[0][0 if members[0].get('display_direction') in ('north','south') else 1])<=4*unit)
                                if label.box.distance(geom_boundary_prep)>=5*unit and (not side_search or aligned or has_sector):
                                    axis=0 if members[0].get('display_direction') in ('north','south') else 1
                                    repulse=12*unit if _any_within(label,same_name_boxes,8*unit) else 0.0
                                    score=abs(label.center[axis]-ideal[axis])+math.dist(label.center,ideal)*.25+repulse
                                    balanced.append((score,label))
                            if balanced:near=min(balanced,key=lambda pair:pair[0])[1]
                            if near is None and not side_search:near=fallback
                            if near is not None:
                                specs[host].update(lines=lines,height=height)
                                return alternative,near,[],None,[],True
                        # Deep-cove in-sector unleadered fallback (sector_centered mode only, strictly inside sector)
                        if not side_search and has_sector and use_centered_mode and contact_cached is not None:
                            insec_req = replace(near_request, allowed_region=cand_allowed, association_group=None)
                            insec_best = None
                            ideal_insec = seed_center if seed_center is not None else near_request.anchor
                            sec_bnd_i = sector_poly.boundary
                            prepare(sec_bnd_i)
                            for label in islice(_candidates(insec_req, tree, buffered, bounds, clearance, (),
                                    obstacle_context=attempt_ctx, candidate_limit=64), 64):
                                if needs_inner_leader(members[0], label.box):
                                    continue
                                if not sector_poly.covers(label.box):
                                    continue
                                if _any_within_eq(label, all_owner_pairs, clearance):
                                    continue
                                d_bnd = label.box.distance(geom_boundary_prep)
                                if d_bnd < 4.0 * unit:
                                    continue
                                peer_pen = 32.0 * unit if _any_within(label, all_owner_pairs, 3.5 * unit) else 0.0
                                rep_pen = 36.0 * unit if _any_within(label, same_name_boxes, 14.0 * unit) else 0.0
                                d_sec = label.box.distance(sec_bnd_i)
                                sep_pen = max(0.0, 5.0 * unit - d_sec) * 3.0
                                j_pen = max(0.0, 10.5 * unit - d_bnd) * 4.0
                                sc_i = math.dist(label.center, ideal_insec) + sep_pen + j_pen + peer_pen + rep_pen
                                if insec_best is None or sc_i < insec_best[0]:
                                    insec_best = (sc_i, label)
                            if insec_best is not None:
                                specs[host].update(lines=lines, height=height)
                                return insec_req, insec_best[1], [], None, [], True
                        # Pinched-sector outward half-plane unleadered fallback (sector_centered mode only)
                        if not side_search and has_sector and use_centered_mode and contact_cached is not None and part_poly_m0 is not None:
                            from sector_layout import contact_outward_normal
                            nx_o, ny_o, coh_o = contact_outward_normal(contact_cached, part_poly_m0, unit)
                            if coh_o < 0.2 and members[0].get('display_direction'):
                                nx_o, ny_o = {'east': (1.0, 0.0), 'west': (-1.0, 0.0), 'north': (0.0, 1.0), 'south': (0.0, -1.0)}[members[0]['display_direction']]
                            if math.hypot(nx_o, ny_o) > 1e-6:
                                tx_o, ty_o = -ny_o, nx_o
                                c_lines = sorted(line_parts(contact_cached), key=lambda l: -l.length)
                                cmid = c_lines[0].interpolate(0.5, normalized=True) if c_lines else contact_cached.centroid
                                sup_o = (abs(nx_o) * width + abs(ny_o) * text_height) * 0.5
                                out_prefs = []
                                for gap_mm in (14, 20, 26, 34, 44, 56):
                                    bx_o = cmid.x + nx_o * (sup_o + gap_mm * unit)
                                    by_o = cmid.y + ny_o * (sup_o + gap_mm * unit)
                                    for sh_mm in (0, 6, -6, 12, -12, 20, -20, 28, -28):
                                        out_prefs.append((bx_o + tx_o * sh_mm * unit, by_o + ty_o * sh_mm * unit))
                                pinched_req = replace(
                                    near_request,
                                    allowed_region=base_allowed,
                                    preferred_centers=tuple(out_prefs),
                                    max_distance=max(near_request.max_distance, 80 * unit),
                                    no_leader_distance=max(near_request.no_leader_distance, 75 * unit),
                                    association_group=None,
                                )
                                pinched_best = None
                                for label in islice(_candidates(pinched_req, tree, buffered, bounds, clearance, (),
                                        obstacle_context=attempt_ctx, candidate_limit=64), 64):
                                    if needs_inner_leader(members[0], label.box):
                                        continue
                                    if _any_within_eq(label, all_owner_pairs, clearance):
                                        continue
                                    if (label.center[0] - cmid.x) * nx_o + (label.center[1] - cmid.y) * ny_o <= 4.0 * unit:
                                        continue
                                    near_c = nearest_points(contact_cached, Point(label.center))[0]
                                    if LineString([(near_c.x, near_c.y), label.center]).intersection(geometry).length > 0.25 * unit:
                                        continue
                                    if label.box.distance(geom_boundary_prep) < 5.0 * unit:
                                        continue
                                    peer_pen = 36.0 * unit if _any_within(label, all_owner_pairs, 4.0 * unit) else 0.0
                                    rep_pen = 48.0 * unit if _any_within(label, same_name_boxes, 18.0 * unit) else 0.0
                                    sc_p = math.dist(label.center, (cmid.x + nx_o * (sup_o + 22 * unit), cmid.y + ny_o * (sup_o + 22 * unit))) + peer_pen + rep_pen
                                    if pinched_best is None or sc_p < pinched_best[0]:
                                        pinched_best = (sc_p, label)
                                if pinched_best is not None:
                                    specs[host].update(lines=lines, height=height)
                                    return pinched_req, pinched_best[1], [], None, [], True
            # Phase 2: leadered placement (only when NO wrap fits unleadered inside sector).
            if scene is None:
                scene=_routing_scene(members,obstacles,fixed,edges,geometry,points,circle_indices,unit,clearance,source_scene)
                rust_route_scene = build_rust_route_scene(scene[0][host][0], scene[1], scene[2])
            for lines in options:
                allowed=base_allowed
                request=replace(lookup[host],text='\n'.join(lines),anchor=(center.x,center.y),
                    height=height*(1.5*len(lines)+.2),width=max(text_width(line,height) for line in lines),
                    rotation=0,preferred_centers=preferred,allowed_region=allowed,peripheral_ring=None,
                    max_distance=local_limit,allow_leader=False,no_leader_distance=0,association_group=None,
                    own_obstacles=(),departure_obstacles=(),crossing_obstacles=(),departure_zone=None)
                if len(members)==1:
                    centers=[]
                    if members[0]['ring'] > 0:
                        # Prefer placing interior hole callouts cleanly inside open main-parcel whitespace
                        for dist_mm in (8, 12, 16, 22, 28, 6):
                            for deg in range(0, 360, 30):
                                rad = math.radians(deg)
                                cx = center.x + math.cos(rad) * dist_mm * unit
                                cy = center.y + math.sin(rad) * dist_mm * unit
                                rect = box(cx - request.width/2, cy - request.height/2,
                                           cx + request.width/2, cy + request.height/2)
                                if main_safe.covers(rect):
                                    centers.append((cx, cy))
                    for port in scene[0][host][3]:
                        dx,dy=port[0]-center.x,port[1]-center.y
                        length=math.hypot(dx,dy)
                        if length<1e-7:continue
                        vx,vy=dx/length,dy/length
                        support=abs(vx)*request.width/2+abs(vy)*request.height/2
                        centers += [(port[0]+vx*(support+margin*unit),port[1]+vy*(support+margin*unit)) for margin in (1,3,5)]
                    use_centered = drawing.get('owner_label_style', 'classic') == 'sector_centered'
                    if has_sector and contact_cached is not None:
                        sec_c = (
                            centered_sector_candidate_centers(contact_cached, sector_poly, request.width, request.height, unit, geometry, members[0].get('display_direction'), bounds=bounds)
                            if use_centered else
                            sector_candidate_centers(contact_cached, sector_poly, request.width, request.height, unit, geometry, members[0].get('display_direction'))
                        )
                    else:
                        sec_c = ()
                    outer_centers=last_near_preferred if not members[0]['ring'] else ()
                    request=replace(request,preferred_centers=tuple(sec_c)+tuple(outer_centers)+tuple(centers)+request.preferred_centers)
                same_name_boxes=same_name_pairs
                for angle in (0,30,-30,60,-60):
                    if abs(angle)>drawing['owner_max_rotation_deg']: continue
                    alternative=replace(request,rotation=angle)
                    lower_bound=len({(m['part'],m['ring']) for m in members if m['ring']})
                    search_limit=max(candidate_limit,64 if len(members)==1 and not members[0]['ring'] else 8)
                    candidates=_candidates(alternative,tree,buffered,bounds,clearance,obstacle_context=attempt_ctx,candidate_limit=search_limit)
                    # Sharing is optional. Explore a few distinct nearby
                    # positions per wrap/angle/size, then split a difficult
                    # cluster instead of forcing a long, complicated network.
                    best=None
                    for label in islice(candidates,search_limit):
                        network=_network(members,label,scene,bounds,unit,local_limit,rust_scene=rust_route_scene)
                        if network is None: continue
                        paths,root,lengths=network
                        in_sec=0 if (not has_sector or sector_poly.covers(Point(label.center))) else 1
                        hole_outside=0 if (not members[0]['ring'] or geometry.covers(Point(label.center))) else 1
                        stacked=1 if _any_within(label,same_name_boxes,8*unit) else 0
                        score=(boundary_crossings(unary_union(paths),scene[1]),hole_outside,in_sec,stacked,sum(p.length for p in paths))
                        if best is None or score<best[0]:best=(score,label,paths,root,lengths)
                        if score[0]<=lower_bound and hole_outside==0 and in_sec==0 and stacked==0:break
                    if best is not None:
                        score,label,paths,root,lengths=best
                        value=(alternative,label,paths,root,lengths,False,lines)
                        if score[0]<=lower_bound and score[1]==0 and score[2]==0:
                            specs[host].update(lines=lines,height=height,owner_shared=True,inner_name_inside=False)
                            return value[:6]
                        if crossing_fallback is None or score<crossing_fallback[0]:crossing_fallback=(score,value)
            # Do not commit a crossing just because the first wrap/position
            # worked. Exhaust alternatives at this same readable size first.
            if crossing_fallback is not None:
                value=crossing_fallback[1]
                specs[host].update(lines=value[6],height=height,owner_shared=True,inner_name_inside=False)
                return value[:6]
        return None

    pending=sorted(clusters,key=lambda g:(-len(g),-len(g[0]['name'])))
    while pending:
        members=pending.pop(0)
        print(json.dumps({'layout_phase':'local_owner_group','members':len(members),
            'targets_remaining':sum(len(g) for g in pending)},ensure_ascii=True),file=sys.stderr,flush=True)
        # Try readable sizes (>=1.8mm) with nearby_limit BEFORE ever shrinking to minimum_text_mm (1.2mm).
        readable_sizes=tuple(dict.fromkeys(max(v,drawing['minimum_text_mm']) for v in (drawing['owner_text_mm'],1.8)))
        tiny_size=drawing['minimum_text_mm']
        result=attempt(members,sizes=readable_sizes,skip_phase1=False)
        branch_budget=limit
        outer_fallback=False
        x0,y0,x1,y1=bounds.bounds
        nearby_limit=min(drawing['max_owner_label_offset_mm']*unit,min(x1-x0,y1-y0)/4)
        if result is None and len(members)==1 and members[0]['ring']==0 and nearby_limit>limit:
            result=attempt(members,nearby_limit,sizes=readable_sizes,skip_phase1=True)
            if result is not None:
                branch_budget=nearby_limit
                outer_fallback=True
        if result is None and tiny_size not in readable_sizes:
            result=attempt(members,sizes=(tiny_size,),skip_phase1=False)
            if result is None and len(members)==1 and members[0]['ring']==0 and nearby_limit>limit:
                result=attempt(members,nearby_limit,sizes=(tiny_size,),skip_phase1=True)
                if result is not None:
                    branch_budget=nearby_limit
                    outer_fallback=True
        if result is None and len(members)>1:
            # Split the widest cluster, never extend its leader across the map.
            a,b=max(((a,b) for i,a in enumerate(members) for b in members[i+1:]),
                    key=lambda pair:math.dist(pair[0]['representative_point'],pair[1]['representative_point']))
            left,right=[],[]
            for member in members:
                (left if math.dist(member['representative_point'],a['representative_point'])<=math.dist(member['representative_point'],b['representative_point']) else right).append(member)
            if not left or not right:
                # Coincident representative points otherwise reproduce the
                # same failed cluster forever. Both children must be smaller.
                ordered=sorted(members,key=lambda member:member['key'])
                middle=len(ordered)//2
                left,right=ordered[:middle],ordered[middle:]
            pending= [left,right]+pending
            decisions.append({'members':[m['key'] for m in members],'reason':'split_local_cluster_no_clear_short_branch_tree'})
            continue
        if result is None:
            key=members[0]['key']
            final_requests.append(lookup[key])
            failures.append({'key':key,'reason':'no_clear_local_label_and_oblique_interior_branch','required':True})
            continue
        request,label,paths,root,lengths,unled=result
        final_requests.append(request)
        fixed.append(label)
        edges += paths
        groups.append({'key':request.key,'name':members[0]['name'],'members':[m['key'] for m in members],
            'representative_points':[m['representative_point'] for m in members],
            'root':root,'edges':[list(p.coords) for p in paths], 'unled_clear':unled,
            'red_boundary_crossings':boundary_crossings(unary_union(paths),geometry.boundary) if paths else 0,
            'inside_corresponding_region':bool(unled and members[0]['ring'] and shape(members[0]['region']).covers(label.box)),
            'single_outer_fallback':outer_fallback,'branch_budget_mm':branch_budget/unit,
            'max_target_span_mm':max((math.dist(a['representative_point'],b['representative_point'])/unit for a in members for b in members),default=0),
            'path_lengths_mm':[value/unit for value in lengths]})
    for key in missing_targets:
        final_requests.append(lookup[key])
        failures.append({'key':key,'reason':'no_valid_actual_neighbor_interior_region','required':True})
    report={'version':'20261021_local_same_name_branches','targets':targets,'groups':groups,'decisions':decisions,
        'cluster_diameter_mm':radius/unit,'max_branch_mm':limit/unit,
        'targets_expected':len(target_keys),'targets_covered':sum(len(g['members']) for g in groups),
        'inner_name_leader_rule':{'outside_actual_region_requires_leader':True,
            'applies_to_all_names':True,'whole_text_inside_actual_region_may_omit':True},
        'circle_leader_clearance_mm':min(clearance/unit,.15),
        'source_coordinates_unchanged':True}
    return final_requests,fixed,failures,report,edges
