"""Check a dense set of unled J labels as one point-to-label assignment."""
import math
import numpy as np


def _minimum_assignment_dual(cost):
    """Rectangular Hungarian assignment returning (assignment, total, u, v) dual potentials."""
    cost=np.asarray(cost,dtype=float)
    rows,columns=cost.shape
    if rows>columns:raise ValueError('More labels than source points')
    u=np.zeros(rows+1);v=np.zeros(columns+1)
    matched=np.zeros(columns+1,dtype=int);previous=np.zeros(columns+1,dtype=int)
    for row in range(1,rows+1):
        matched[0]=row;column=0
        best=np.full(columns+1,np.inf);used=np.zeros(columns+1,dtype=bool)
        while True:
            used[column]=True;current=matched[column]
            available=np.flatnonzero(~used[1:])+1
            distance=cost[current-1,available-1]-u[current]-v[available]
            improved=distance<best[available]
            slots=available[improved];best[slots]=distance[improved];previous[slots]=column
            following=int(available[np.argmin(best[available])]);delta=best[following]
            if not np.isfinite(delta):return None,float('inf'),None,None
            u[matched[used]]+=delta;v[used]-=delta;best[~used]-=delta
            column=following
            if matched[column]==0:break
        while column:
            following=previous[column];matched[column]=matched[following];column=following
    assignment=np.full(rows,-1,dtype=int)
    for column in range(1,columns+1):
        if matched[column]:assignment[matched[column]-1]=column-1
    return assignment,float(cost[np.arange(rows),assignment].sum()),u[1:].copy(),v[1:].copy()


def minimum_assignment(cost):
    """Rectangular Hungarian assignment; every row gets a distinct column."""
    assignment,total,_,_=_minimum_assignment_dual(cost)
    return assignment,total


def check_joint_association(centers,anchors,relaxed_keys,clearance,ring=None):
    """Require the actual names to be the unique closest collective matching.

    Unplaced source points remain competitors. Removing a J from the drawing
    can therefore never make a neighboring J silently inherit its location.
    """
    names=sorted(relaxed_keys);points=sorted(anchors)
    if any(key not in centers for key in names):return {'valid':False,'reason':'joint_label_missing','gaps':[]}
    if not names:return {'valid':not relaxed_keys,'reason':'no_labels','gaps':[]}
    lookup={key:i for i,key in enumerate(points)}
    if any(key not in lookup for key in names):return {'valid':False,'reason':'unknown_source_point','gaps':[]}
    xy=np.asarray([centers[key] for key in names]);source=np.asarray([anchors[key] for key in points])
    cost=np.linalg.norm(xy[:,None,:]-source[None,:,:],axis=2)
    own=np.asarray([lookup[key] for key in names])
    # Precompute exact per-row margins (O(C^2) only once).
    margins={}
    for row,key in enumerate(names):
        spacing=min((math.dist(anchors[key],pt) for other,pt in anchors.items() if other!=key),default=clearance*20)
        margins[key]=min(clearance,max(1e-9,spacing*.05))
    expected_unmasked=float(cost[np.arange(len(names)),own].sum())
    if ring is not None:
        import shapely
        from rust_accel import HAS_RUST, _SEG_CLEAR_CACHE, get_rust_geom, ring_to_poly_cached
        polygon=ring_to_poly_cached(ring)
        ring_rg=get_rust_geom(polygon) if (HAS_RUST and polygon is not None) else None
        if ring_rg is not None:
            r_count,c_count=len(xy),len(source)
            rg_id=id(ring_rg)
            ring_entry=_SEG_CLEAR_CACHE.get(rg_id)
            if ring_entry is not None and ring_entry[0] is ring_rg:
                ring_cache=ring_entry[1]
            else:
                if len(_SEG_CLEAR_CACHE)>32:_SEG_CLEAR_CACHE.clear()
                ring_cache={}
                _SEG_CLEAR_CACHE[rg_id]=(ring_rg,ring_cache)
            if len(ring_cache)>500000:ring_cache.clear()
            src_list=source.tolist();ctr_list=xy.tolist()
            own_miss_s,own_miss_e,own_miss_k=[],[],[]
            own_ok=True
            for ri in range(r_count):
                ci=int(own[ri])
                cx,cy=ctr_list[ri];sx,sy=src_list[ci]
                ck=(sx,sy,cx,cy)
                hit=ring_cache.get(ck)
                if hit is False:
                    own_ok=False;break
                elif hit is None:
                    own_miss_s.append((sx,sy));own_miss_e.append((cx,cy));own_miss_k.append(ck)
            if not own_ok:
                return {'valid':False,'reason':'own_point_occluded_by_ring','gaps':[]}
            if own_miss_s:
                own_res=ring_rg.segs_clear_batch(own_miss_s,own_miss_e,1e-7)
                for ck,val in zip(own_miss_k,own_res):
                    bval=bool(val);ring_cache[ck]=bval
                    if not bval:own_ok=False
                if not own_ok:
                    return {'valid':False,'reason':'own_point_occluded_by_ring','gaps':[]}
            # Exact unmasked-dominance theorem: occlusion only increases non-own
            # edge costs (to +inf). If the unmasked assignment already strictly
            # proves uniqueness and dual gap > margin for every row, the occluded
            # graph is guaranteed valid without tracing r_count * c_count rays!
            u_assign,u_min,u_vec,v_vec=_minimum_assignment_dual(cost)
            if u_assign is not None and u_min>=expected_unmasked-1e-7:
                all_dom=True
                dom_gaps=[]
                for row,key in enumerate(names):
                    col=int(own[row])
                    rc=cost[row]-u_vec[row]-v_vec
                    rc[col]=np.inf
                    lb=float(np.min(rc)) if rc.size else float('inf')
                    if lb<=margins[key]:
                        all_dom=False;break
                    dom_gaps.append({'key':key,'alternative_extra_distance':lb if math.isfinite(lb) else None,
                        'required_margin':margins[key],'alternative_available':math.isfinite(lb)})
                if all_dom:
                    return {'valid':True,'reason':'unique_collective_point_assignment','gaps':dom_gaps,
                        'actual_total':expected_unmasked,'best_total':u_min}
            visible=np.empty((r_count,c_count),dtype=bool)
            miss_s,miss_e,miss_rc=[],[],[]
            for ri,(cx,cy) in enumerate(ctr_list):
                for ci,(sx,sy) in enumerate(src_list):
                    ck=(sx,sy,cx,cy)
                    hit=ring_cache.get(ck)
                    if hit is not None:
                        visible[ri,ci]=hit
                    else:
                        miss_s.append((sx,sy));miss_e.append((cx,cy));miss_rc.append((ri,ci,ck))
            if miss_s:
                res=ring_rg.segs_clear_batch(miss_s,miss_e,1e-7)
                for (ri,ci,ck),val in zip(miss_rc,res):
                    bval=bool(val);visible[ri,ci]=bval;ring_cache[ck]=bval
        else:
            starts=np.broadcast_to(source[None,:,:],(len(xy),len(source),2))
            ends=np.broadcast_to(xy[:,None,:],starts.shape)
            sights=shapely.linestrings(np.stack((starts,ends),axis=2))
            visible=shapely.length(shapely.intersection(sights,polygon))<=1e-7
        if not visible[np.arange(len(names)),own].all():
            return {'valid':False,'reason':'own_point_occluded_by_ring','gaps':[]}
        cost[~visible]=np.inf
    expected=float(cost[np.arange(len(names)),own].sum())
    assignment,minimum,u_vec,v_vec=_minimum_assignment_dual(cost)
    if assignment is None or minimum<expected-1e-7:
        return {'valid':False,'reason':'another_point_assignment_is_closer','gaps':[],
            'actual_total':expected,'best_total':minimum}
    gaps=[]
    for row,key in enumerate(names):
        column=lookup[key]
        margin=margins[key]
        # Exact dual reduced-cost lower bound: forbidding (row, column) increases
        # optimal total cost by at least min_{j != column} (cost[row,j] - u[row] - v[j]).
        rc=cost[row]-u_vec[row]-v_vec
        rc[column]=np.inf
        lb=float(np.min(rc)) if rc.size else float('inf')
        if lb>margin:
            gaps.append({'key':key,'alternative_extra_distance':lb if math.isfinite(lb) else None,
                'required_margin':margin,'alternative_available':math.isfinite(lb)})
            continue
        alternative=cost.copy();alternative[row,column]=np.inf
        _,total=minimum_assignment(alternative)
        gap=total-expected
        gaps.append({'key':key,'alternative_extra_distance':gap if math.isfinite(gap) else None,
            'required_margin':margin,'alternative_available':math.isfinite(total)})
        if gap<=margin:return {'valid':False,'reason':'joint_assignment_not_separated','gaps':gaps}
    return {'valid':True,'reason':'unique_collective_point_assignment','gaps':gaps,
        'actual_total':expected,'best_total':minimum}


def recover_joint_points(requests,placed,unplaced,obstacles,branches,geometry,bounds,clearance,unit,specs=None,profile=None,only_keys=None):
    """Repack a bounded dense neighborhood, preserving all previously drawn J.

    A close label need not individually be nearest to its point when the
    adjacent point already has its own clear label. Accept that arrangement
    only after the complete collective assignment is uniquely verified.
    """
    from dataclasses import replace
    import shapely
    import shp_to_dxf as cad
    from labeling import layout_labels,LayoutContext,_candidates
    requests=list(requests);placed=list(placed);unplaced=list(unplaced)
    lookup={r.key:r for r in requests};changes=[]
    base_context=LayoutContext(list(obstacles)+list(branches),clearance)
    grid_cache={};visibility={}
    missing={f['key'] for f in unplaced if f['key'].startswith('point:')}
    if not missing:return requests,placed,unplaced,[]
    if geometry is not None and not geometry.is_empty and float(geometry.length) > 10000.0:
        pt_reqs = [r for r in requests if r.key.startswith('point:')]
        if len(pt_reqs) > 120 and not any(r.critical and r.key in missing for r in pt_reqs):
            return requests, placed, unplaced, []
    targets=sorted((lookup[key] for key in missing),key=lambda r:(not r.critical,r.key))
    if only_keys is not None:
        only_set = set(only_keys)
        targets = [r for r in targets if r.key in only_set]
        if not targets:
            return requests, placed, unplaced, []
    _is_huge_dense = False
    if geometry is not None and not geometry.is_empty and float(geometry.length) > 10000.0:
        pt_reqs = [r for r in requests if r.key.startswith('point:')]
        if len(pt_reqs) > 120:
            _is_huge_dense = True
            targets = [r for r in targets if r.critical]
            if not targets:
                return requests, placed, unplaced, []
    for target in targets:
        if not any(f['key']==target.key for f in unplaced):continue
        peers=[r for r in requests if r.key.startswith('point:') and r.association_group==target.association_group]
        source_ring=target.peripheral_ring
        ring=source_ring.exterior if source_ring.geom_type=='Polygon' else source_ring
        station=ring.project(cad.Point(target.anchor))
        def ring_gap(request):
            delta=abs(ring.project(cad.Point(request.anchor))-station)
            return min(delta,ring.length-delta)
        local=sorted((r for r in peers if math.dist(r.anchor,target.anchor)<=16*unit),
            key=lambda r:(ring_gap(r),math.dist(r.anchor,target.anchor),r.key))[:12]
        keys={r.key for r in local}
        accepted={p.key:p for p in placed if p.key in keys}
        fixed=[p for p in placed if p.key not in keys]
        extra=[p.box for p in fixed]+[p.leader for p in fixed if p.leader is not None]
        fixed_obstacles=list(obstacles)+list(branches)+extra
        scene=base_context.extend(extra)
        variable=[]
        for r in local:
            grid_key=(r.key,r.height,r.width,tuple(accepted[r.key].center) if r.key in accepted else None)
            if grid_key in grid_cache:
                variable.append(grid_cache[grid_key])
                if r.key==target.key and next(_candidates(variable[-1],scene.tree,scene.buffered,bounds,clearance,obstacle_context=scene,candidate_limit=1),None) is None:
                    variable=[]
                    break
                continue
            # Every trial stays outside this ring and uses no drawn leaders.
            maximum=8*unit;step=.25*unit
            gx=np.arange(-32,33,dtype=np.float64)*step
            ox_m,oy_m=np.meshgrid(gx,gx,indexing='ij')
            ox_f,oy_f=ox_m.ravel(),oy_m.ravel()
            d_sq=ox_f*ox_f+oy_f*oy_f
            in_disk=d_sq<=(maximum*maximum+1e-12)
            cx_arr=r.anchor[0]+ox_f[in_disk]
            cy_arr=r.anchor[1]+oy_f[in_disk]
            ord_disk=np.lexsort((cy_arr,cx_arr,d_sq[in_disk]))
            centers=list(zip(cx_arr[ord_disk].tolist(),cy_arr[ord_disk].tolist()))
            if r.key in accepted:centers.insert(0,tuple(accepted[r.key].center))
            from rust_accel import HAS_RUST, ring_to_poly_cached, segs_clear_from_origin_fast
            polygon=ring_to_poly_cached(r.peripheral_ring)
            visible=segs_clear_from_origin_fast(polygon,r.anchor,centers,1e-7) if HAS_RUST else None
            if visible is None:
                polygon=polygon.intersection(cad.Point(r.anchor).buffer(maximum+1))
                xy=np.asarray(centers);starts=np.repeat(np.asarray(r.anchor)[None,:],len(xy),axis=0)
                sights=shapely.linestrings(np.stack((starts,xy),axis=1))
                visible=shapely.length(shapely.intersection(sights,polygon))<=1e-7
            centers=tuple(centers[i] for i in np.flatnonzero(visible))
            if centers:
                xy=np.asarray(centers)
                own=np.linalg.norm(xy-np.asarray(r.anchor),axis=1)
                others=np.asarray([other.anchor for other in peers if other.key!=r.key])
                nearest=(np.linalg.norm(xy[:,None,:]-others[None,:,:],axis=2).min(axis=1)
                    if len(others) else np.full(len(xy),np.inf))
                # Prefer visibly attributable space before the closest slot.
                # A close but ambiguous slot otherwise repeatedly wins the
                # packing pass and is rejected by the final joint proof.
                order=np.lexsort((own,np.maximum(0,own-nearest+clearance)))
                centers=tuple(centers[i] for i in order)
            part,ring_index=map(int,r.association_group.split(':')[-2:])
            region=cad.point_allowed_region({'xy':r.anchor,'part':part,'ring':ring_index},geometry,bounds,
                maximum+math.hypot(r.width,r.height)/2)
            variable.append(replace(r,max_distance=maximum,no_leader_distance=0,preferred_centers=centers,
                preferred_only=True,allowed_region=region))
            grid_cache[grid_key]=variable[-1]
            if r.key==target.key and next(_candidates(variable[-1],scene.tree,scene.buffered,bounds,clearance,obstacle_context=scene,candidate_limit=1),None) is None:
                # Moving other J cannot free a position blocked by the fixed
                # source, circles, names or branches. Font variants below only
                # change neighboring ordinary J, never this target's font.
                variable=[]
                break
        if not variable:continue
        source_anchors={r.key:r.anchor for r in variable}
        vkeys=list(source_anchors.keys())
        pair_margin={}
        for i_k in range(len(vkeys)):
            ki=vkeys[i_k];ai=source_anchors[ki]
            for j_k in range(i_k+1,len(vkeys)):
                kj=vkeys[j_k];aj=source_anchors[kj]
                m_ij=min(clearance,max(1e-9,math.hypot(ai[0]-aj[0],ai[1]-aj[1])*.05))
                pair_margin[(ki,kj)]=m_ij;pair_margin[(kj,ki)]=m_ij
        from rust_accel import HAS_RUST, get_rust_geom, ring_to_poly_cached
        polygon=ring_to_poly_cached(source_ring)
        ring_rg=get_rust_geom(polygon) if (HAS_RUST and polygon is not None) else None
        assoc_grp=target.association_group
        def visible_to(center,anchor):
            key=(assoc_grp,tuple(center),tuple(anchor))
            res=visibility.get(key)
            if res is None:
                if ring_rg is not None:
                    res=bool(ring_rg.seg_clear(float(center[0]),float(center[1]),float(anchor[0]),float(anchor[1]),1e-7))
                else:
                    res=cad.LineString([center,anchor]).intersection(polygon).length<=1e-7
                visibility[key]=res
            return res
        def reversed_pair(first,second):
            fk,sk=first.key,second.key
            a,b=source_anchors[fk],source_anchors[sk]
            fc,sc=first.center,second.center
            actual=math.hypot(fc[0]-a[0],fc[1]-a[1])+math.hypot(sc[0]-b[0],sc[1]-b[1])
            swapped=math.hypot(fc[0]-b[0],fc[1]-b[1])+math.hypot(sc[0]-a[0],sc[1]-a[1])
            margin=pair_margin.get((fk,sk),clearance)
            return (swapped<=actual+margin and visible_to(fc,b) and visible_to(sc,a))
        def _vec_against_one(fk,fcx,fcy,sk,sc):
            a,b=source_anchors[fk],source_anchors[sk]
            d_sb=math.hypot(sc[0]-b[0],sc[1]-b[1])
            d_sa=math.hypot(sc[0]-a[0],sc[1]-a[1])
            margin=pair_margin.get((fk,sk),clearance)
            actual=np.hypot(fcx-a[0],fcy-a[1])+d_sb
            swapped=np.hypot(fcx-b[0],fcy-b[1])+d_sa
            cand_mask=swapped<=(actual+margin)
            if not np.any(cand_mask):
                return cand_mask
            if not visible_to(sc,a):
                return np.zeros(len(fcx),dtype=bool)
            out=np.zeros(len(fcx),dtype=bool)
            for idx in np.flatnonzero(cand_mask):
                if visible_to((float(fcx[idx]),float(fcy[idx])),b):
                    out[idx]=True
            return out
        reversed_pair._vec_against_one=_vec_against_one
        variants=[{}]
        if target.critical and specs is not None and profile is not None:
            ordinary=[r for r in requests if r.key.startswith('point:') and not r.critical]
            budget=max(1,math.ceil(len(ordinary)*.1))
            used=sum(bool(specs[r.key].get('ordinary_font_exception')) for r in ordinary)
            nearby=sorted((r for r in local if not r.critical and math.dist(r.anchor,target.anchor)<=6*unit
                and specs[r.key]['height']>unit+1e-7),key=lambda r:(r.key not in accepted,ring_gap(r),r.key))
            for size in (1.4,1.2,1.0):
                for count in (1,2):
                    candidates=nearby[:count]
                    if len(candidates)!=count:continue
                    fonts={r.key:min(specs[r.key]['height'],size*unit) for r in candidates
                        if size*unit<specs[r.key]['height']-1e-7}
                    additional=sum(not specs[key].get('ordinary_font_exception') for key in fonts)
                    if fonts and used+additional<=budget and fonts not in variants:variants.append(fonts)
            if _is_huge_dense and len(variants) > 3:
                variants = variants[:3]
        solution=None
        for fonts in variants:
            trials=[cad.point_request_at_font(r,fonts[r.key],profile) if r.key in fonts else r for r in variable]
            labels,failed=layout_labels(trials,fixed_obstacles,bounds,clearance,
                candidate_limit=512,improve_budget=800,initial_placements=list(accepted.values()),
                pair_conflicts=reversed_pair,candidate_spread=True,obstacle_context=scene)
            drawn={p.key for p in labels}
            if not drawn.issuperset(accepted) or target.key not in drawn:continue
            if len(failed)>=sum(f['key'] in keys for f in unplaced):continue
            trial=fixed+labels
            anchors={r.key:r.anchor for r in peers}
            centers={p.key:p.center for p in trial if p.key in anchors}
            relaxed=drawn|{r.key for r in peers if r.no_leader_distance==0 and r.key in centers}
            proof=check_joint_association(centers,anchors,relaxed,clearance,source_ring)
            if not proof['valid']:continue
            solution=trials,labels,failed,drawn,trial,proof,fonts
            break
        if solution is None:continue
        variable,labels,failed,drawn,trial,proof,fonts=solution
        chosen={p.key:p for p in labels}
        updates={r.key:replace(r,preferred_centers=(chosen[r.key].center,)) for r in variable if r.key in drawn}
        requests=[updates.get(r.key,r) for r in requests];lookup={r.key:r for r in requests}
        placed=trial;unplaced=[f for f in unplaced if f['key'] not in keys]+failed
        changes.append({'policy':'unique_joint_J_assignment_without_leaders','keys':sorted(drawn),
            'recovered':sorted(drawn-accepted.keys()),'proof':proof})
        for key,height in fonts.items():
            if key not in drawn:continue
            before=specs[key]['height']/unit
            specs[key].update(height=height,ordinary_font_exception=True)
            changes.append({'key':key,'policy':'user_authorized_rare_ordinary_J_font_exception',
                'before_font_mm':before,'font_mm':height/unit,'critical_space_recovery':target.key,
                'external_ring_only':True,'association_checked':True})
    return requests,placed,unplaced,changes
