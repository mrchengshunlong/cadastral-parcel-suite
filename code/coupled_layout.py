"""Joint placement of mandatory J, missing names and independent dividers."""
import json
import math
from dataclasses import fields,replace
import shp_to_dxf as cad
from neighbors import complete_boundary_transitions
from geometry_codec import restore_geometry
from labeling import LabelRequest,PlacedLabel,layout_labels
from owner_groups import consolidate_owner_labels
from settings import SEPARATOR_LINEWEIGHT,SEPARATOR_HALF_MM


def _rebuild_nearby_owner_guidance(requests,specs,owners,layout,obstacles,bounds,clearance,unit,
                                   profile,features,main,points,neighbors,qa,blocked):
    """Reserve J and dividers before rebuilding nearby actual owner targets."""
    from point_association import recover_joint_points
    targets={t['key']:t for t in layout['owner_groups']['targets']}
    positions={p.key:p for p in owners}
    roots=[cad.Point(row['anchor']) for row in blocked]
    selected={g['key'] for g in layout['owner_groups']['groups'] if
        g['key'] in positions and any(positions[g['key']].box.distance(root)<=10*unit or
            any(cad.LineString(edge).distance(root)<=10*unit for edge in g['edges']) for root in roots)}
    if not selected:return None
    selected_hosts={member:g['key'] for g in layout['owner_groups']['groups'] if g['key'] in selected
        for member in g['members']}
    other_branches=[cad.LineString(edge) for g in layout['owner_groups']['groups']
        if g['key'] not in selected for edge in g['edges']]
    fixed_owners=[p for p in owners if p.key not in selected]
    fixed=[p.box for p in fixed_owners]+other_branches+[p.leader for p in fixed_owners if p.leader is not None]
    point_requests=[]
    for r in requests:
        if not r.key.startswith('point:'):continue
        part,ring=map(int,r.association_group.split(':')[-2:])
        region=cad.point_allowed_region({'xy':r.anchor,'part':part,'ring':ring},main['geometry'],bounds,
            8*unit+math.hypot(r.width,r.height)/2)
        point_requests.append(replace(r,max_distance=8*unit,no_leader_distance=8*unit,
            preferred_only=False,allowed_region=region))
    guides=[restore_geometry(s['geometry']).buffer(SEPARATOR_HALF_MM*unit) for s in qa['neighbor_context']['separators']]
    for keep_guides in (True,False,'reserve_J_space'):
        point_specs={key:dict(value) for key,value in specs.items()}
        if keep_guides=='reserve_J_space':
            from labeling import LayoutContext,_candidates
            import numpy as np
            scene=LayoutContext(obstacles+fixed,clearance)
            probes=[]
            for r in point_requests:
                if not r.critical:continue
                trial=replace(r,no_leader_distance=0)
                options=list(_candidates(trial,scene.tree,scene.buffered,bounds,clearance))
                ring=r.peripheral_ring
                polygon=ring if ring.geom_type=='Polygon' else cad.Polygon(ring.coords)
                options=[p for p in options if cad.LineString([r.anchor,p.center]).intersection(polygon).length<=1e-7]
                if len(options)>128:options=[options[i] for i in np.linspace(0,len(options)-1,128,dtype=int)]
                if options:probes.append([p.box for p in options])
            soft_context={key:[{k:restore_geometry(v) for k,v in row.items()} for row in rows]
                for key,rows in qa['neighbor_context'].items()}
            soft_transitions=complete_boundary_transitions(soft_context,main['geometry'],neighbors,bounds,12*unit,
                profile['drawing']['adjacency_tolerance_m'],
                [p.box.buffer(clearance+SEPARATOR_HALF_MM*unit) for p in fixed_owners]+
                [line.buffer(clearance+SEPARATOR_HALF_MM*unit) for line in other_branches]+
                list(qa.get('protected_obstacles',())),
                minimum_stub_length=profile['drawing'].get('minimum_separator_length_mm',8)*unit,
                soft_label_regions=probes,soft_clearance=clearance+SEPARATOR_HALF_MM*unit,
                separator_overrides=qa.get('separator_overrides'))
            if any(row['status'].startswith('unresolved') for row in soft_transitions):continue
            guides=[s['geometry'].buffer(SEPARATOR_HALF_MM*unit) for s in soft_context['separators']]
        point_obstacles=obstacles+fixed+(guides if keep_guides else [])
        labels,missing=layout_labels(point_requests,point_obstacles,bounds,clearance,
            candidate_limit=512,improve_budget=800,association_context=point_requests)
        trial_requests,labels,missing,history=recover_joint_points(point_requests,labels,missing,
            point_obstacles,[],main['geometry'],bounds,clearance,unit,point_specs,profile)
        critical={r.key for r in trial_requests if r.critical}
        if any(row['key'] in critical for row in missing):continue
        context={key:[{k:restore_geometry(v) for k,v in row.items()} for row in rows]
            for key,rows in qa['neighbor_context'].items()}
        transitions=complete_boundary_transitions(context,main['geometry'],neighbors,bounds,12*unit,
            profile['drawing']['adjacency_tolerance_m'],
            [p.box.buffer(clearance+SEPARATOR_HALF_MM*unit) for p in labels+fixed_owners]+
            [line.buffer(clearance+SEPARATOR_HALF_MM*unit) for line in other_branches]+
            [p.leader.buffer(clearance+SEPARATOR_HALF_MM*unit) for p in fixed_owners if p.leader is not None]+
            list(qa.get('protected_obstacles',())),
            minimum_stub_length=profile['drawing'].get('minimum_separator_length_mm',8)*unit,
            separator_overrides=qa.get('separator_overrides'))
        if any(row['status'].startswith('unresolved') for row in transitions):continue
        local_specs={key:{**value,'peripheral':False} for key,value in point_specs.items()}
        lookup={r.key:r for r in requests}
        restored=[]
        for key,host in selected_hosts.items():
            target=targets[key]
            local_specs[key]={**point_specs[host],'peripheral':True}
            local_specs[key].update(oid=target['oid'],part=target['part'],ring=target['ring'],
                region={'geometry':cad.shape(target['region'])},display_direction=target.get('display_direction'))
            _,_,ring=cad.point_ring({'part':target['part'],'ring':target['ring']},main['geometry'])
            restored.append(replace(lookup[host],key=key,anchor=tuple(target['anchor_before']),
                association_geometry=cad.shape(target['contact_geometry']) if target.get('contact_geometry') else None,
                peripheral_ring=ring))
        point_keys={r.key for r in trial_requests}
        trial_requests=[r for r in requests if r.key not in point_keys and r.key not in selected]+restored+trial_requests
        circles={s['name']:1+layout['separator_count']+i for i,s in enumerate(layout['point_symbols'])}
        divider_obstacles=[s['geometry'].buffer(SEPARATOR_HALF_MM*unit) for s in context['separators']]
        trial_profile=profile
        updated,fitted,failed,report,new_edges=consolidate_owner_labels(trial_requests,local_specs,
            owners+labels,[],obstacles+other_branches+divider_obstacles,main['geometry'],points,circles,
            bounds,unit,trial_profile,lambda text,height:cad.font_width(text,height,'CJK',profile),features,candidate_limit=16)
        if {member for group in report['groups'] for member in group['members']}!=set(selected_hosts):continue
        trial_owners=[p for p in fitted if not p.key.startswith('point:')]
        branches=other_branches+new_edges
        checks=cad.audit_placements(fitted,obstacles+divider_obstacles,bounds,clearance,updated)
        if any(value for value in checks.values() if isinstance(value,(int,float))):continue
        all_groups=[g for g in layout['owner_groups']['groups'] if g['key'] not in selected]+report['groups']
        if any(cad.LineString(edge).distance(label.box)<=clearance for group in all_groups
            for edge in group['edges'] for label in fitted if label.key!=group['key']):continue
        for key in selected_hosts:
            local_specs[key]['peripheral']=True;specs.setdefault(key,{}).update(local_specs[key])
        for key in point_keys:
            specs[key]['height']=point_specs[key]['height']
            if point_specs[key].get('ordinary_font_exception'):specs[key]['ordinary_font_exception']=True
        layout['owner_groups']['groups']=[g for g in layout['owner_groups']['groups'] if g['key'] not in selected]+report['groups']
        layout['_replaced_owner_keys']=sorted(selected)
        for target in report['targets']:
            slot=next(i for i,t in enumerate(layout['owner_groups']['targets']) if t['key']==target['key'])
            layout['owner_groups']['targets'][slot]=target
        return updated,trial_owners,labels,branches,context,transitions,{g['key'] for g in report['groups']},history
    return None


def reserve_junction_text(directory,output,qa,layout,features,main,points):
    """Keep required J first, then jointly choose outward divider directions."""
    data=json.loads(output.with_suffix('.layout.json').read_text(encoding='utf-8'))
    requests=[LabelRequest(**{f.name:restore_geometry(row[f.name]) for f in fields(LabelRequest) if f.name in row})
              for row in data['requests']]
    raw={row['key']:row for row in data['requests']}
    specs={r.key:{**raw[r.key],'height':raw[r.key]['font_height'],'lines':r.text.splitlines(),
        'style':'LATIN' if r.key.startswith('point:') else 'CJK'} for r in requests}
    lookup={r.key:r for r in requests}
    old={p['key']:p for p in layout['placements']}
    owners=[PlacedLabel(p['key'],p['text'],tuple(p['center']),lookup[p['key']].height,lookup[p['key']].width,
        0,cad.Polygon(p['box']),cad.LineString(p['leader']) if p.get('leader') else None,0)
        for p in old.values() if not p['key'].startswith('point:')]
    branches=[cad.LineString(edge) for group in layout['owner_groups']['groups'] for edge in group['edges']]
    obstacles=[cad.shape(g) for g in data['obstacles']]
    for i in range(layout['separator_count']):obstacles[i+1]=cad.Polygon()
    fixed=[p.box for p in owners]+branches+[p.leader for p in owners if p.leader is not None]
    bounds=cad.shape(data['bounds']);clearance=data['clearance'];unit=layout['scale']/1000
    required=[replace(r,preferred_centers=(tuple(old[r.key]['center']),)) if r.key in old else r
              for r in requests if r.key.startswith('point:') and r.critical]
    required_sizes={r.key:specs[r.key]['height'] for r in required}
    for i,r in enumerate(required):
        if r.max_distance>=8*unit:continue
        part,ring=map(int,r.association_group.split(':')[-2:])
        region=cad.point_allowed_region({'xy':r.anchor,'part':part,'ring':ring},main['geometry'],bounds,
            8*unit+math.hypot(r.width,r.height)/2)
        required[i]=replace(r,max_distance=8*unit,no_leader_distance=8*unit,allowed_region=region)
    missing_anchors=[r.anchor for r in required if r.key not in old]
    for i,r in enumerate(required):
        if any(math.dist(r.anchor,anchor)<=6*unit for anchor in missing_anchors):
            centers=tuple((r.anchor[0]+radius*unit*math.cos(math.radians(angle)),
                           r.anchor[1]+radius*unit*math.sin(math.radians(angle)))
                          for radius in (5.8,5.2,4.5) for angle in (0,15,-15,30,-30,45,-45,60,-60,90,-90,180))
            required[i]=replace(r,preferred_centers=centers)
    neighbors=[{**f,'owner_key':cad.boundary_owner_text(f,qa['profile'])} for f in features if f is not main]
    new_owner_keys=set()
    extra_edges=[]
    recovered_owner_keys=set()
    owner_recovery_done=False
    blocked=[]
    joint_history=[]
    complete=False
    guidance_rebuilt=False
    movable={g['key'] for g in layout['owner_groups']['groups'] if g['unled_clear'] and len(g['members'])==1}
    movable={key for key in movable if key in lookup and not lookup[key].allow_leader}
    guides=[restore_geometry(s['geometry']).buffer(cad.SEPARATOR_HALF_MM*unit)
        for s in qa['neighbor_context']['separators']]
    # Pre-check: if a mandatory J cannot fit even at minimum 1.0mm font against static boundary/circles alone, fail fast.
    from labeling import LayoutContext, _candidates
    static_ctx = LayoutContext(obstacles, clearance)
    if required:
        tiny_required = []
        for req_j in required:
            tiny_j = cad.point_request_at_font(req_j, min(req_j.height, 1.0 * unit), qa['profile'])
            tiny_j = replace(
                tiny_j,
                no_leader_distance=0,
                position_step=min(req_j.position_step or (0.25 * unit), 0.25 * unit),
            )
            if next(_candidates(tiny_j, static_ctx.tree, static_ctx.buffered, bounds, clearance, (), obstacle_context=static_ctx, candidate_limit=1), None) is None:
                raise ValueError('Required J cannot fit before divider selection: ' + repr([{'key': req_j.key, 'reason': 'impossible_boundary_pinch'}]))
            tiny_required.append(tiny_j)
        _, static_missing = layout_labels(
            tiny_required, obstacles, bounds, clearance,
            search_rounds=3, candidate_limit=256, improve_budget=600,
            obstacle_context=static_ctx,
        )
        if static_missing:
            inner_frame = bounds.buffer(-8 * unit)
            all_interior = all(inner_frame.covers(cad.Point(lookup[row['key']].anchor)) for row in static_missing)
            reason = 'impossible_boundary_pinch' if all_interior else 'impossible_frame_pinch'
            raise ValueError('Required J cannot fit before divider selection: ' + repr([
                {'key': row['key'], 'reason': reason} for row in static_missing
            ]))
    attempts=[(size,keep_guides) for size in (None,1.4,1.2,1.0) for keep_guides in (True,False)]
    tried_states = set()
    for attempt,(size,keep_guides) in enumerate(attempts):
        if size is not None:
            changed={r.key for r in required if any(math.dist(r.anchor,row['anchor'])<=6*unit for row in blocked)
                and size*unit<required_sizes[r.key]}
            required=[cad.point_request_at_font(r,size*unit,qa['profile']) if r.key in changed else r for r in required]
            required_sizes.update({key:size*unit for key in changed})
        state_sig = (
            tuple(round(required_sizes[r.key], 7) for r in required),
            keep_guides,
            tuple(sorted((p.key, round(p.center[0], 4), round(p.center[1], 4)) for p in owners)),
        )
        if attempt < len(attempts) - 1 and state_sig in tried_states:
            continue
        tried_states.add(state_sig)
        current={p.key:p for p in owners}
        movable_requests=[replace(lookup[key],preferred_centers=(current[key].center,)+tuple(lookup[key].preferred_centers))
            for key in sorted(movable) if key in current]
        stationary=[p for p in owners if p.key not in movable]
        stationary_obstacles=[p.box for p in stationary]+branches+[p.leader for p in stationary if p.leader is not None]
        extra_trial = stationary_obstacles + (guides if keep_guides else [])
        trial_obstacles=obstacles+extra_trial
        joint,missing=layout_labels(required+movable_requests,trial_obstacles,bounds,clearance,
            candidate_limit=384,improve_budget=400,association_context=requests,
            initial_placements=[p for p in owners if p.key in movable],
            obstacle_context=static_ctx.extend(extra_trial))
        if any(row['key'] in movable for row in missing):
            extra_fixed = fixed + (guides if keep_guides else [])
            reserved,missing=layout_labels(required,obstacles+extra_fixed,bounds,clearance,
                candidate_limit=384,improve_budget=300,association_context=requests,
                obstacle_context=static_ctx.extend(extra_fixed))
        else:
            reserved=[p for p in joint if p.key.startswith('point:')]
            owners=stationary+[p for p in joint if p.key in movable]
            fixed=[p.box for p in owners]+branches+[p.leader for p in owners if p.leader is not None]
        if missing and attempt==len(attempts)-1:
            from point_association import recover_joint_points
            required_by_key={r.key:r for r in required}
            joint_requests=[required_by_key.get(r.key,r) for r in requests]
            ordinary=[PlacedLabel(p['key'],p['text'],tuple(p['center']),lookup[p['key']].height,
                lookup[p['key']].width,0,cad.Polygon(p['box']),None,0) for p in old.values()
                if p['key'].startswith('point:') and p['key'] not in required_by_key]
            current_points=reserved+ordinary
            present={p.key for p in current_points}
            joint_missing=[{'key':r.key,'required':True,'reason':'not_placed'} for r in joint_requests
                if r.key.startswith('point:') and r.key not in present]
            trial_specs={key:dict(value) for key,value in specs.items()}
            joint_requests,joint_labels,joint_missing,history=recover_joint_points(joint_requests,
                owners+current_points,joint_missing,obstacles,branches,main['geometry'],bounds,clearance,unit,trial_specs,qa['profile'])
            if not any(f['key'] in required_by_key for f in joint_missing):
                for key in trial_specs:
                    if key.startswith('point:'):specs[key].update(trial_specs[key])
                requests=joint_requests;lookup={r.key:r for r in requests}
                required=[lookup[r.key] for r in required]
                reserved=[p for p in joint_labels if p.key.startswith('point:')]
                missing=[];joint_history.extend(history)
        if missing:
            blocked=[{'anchor':lookup[row['key']].anchor,'key':row['key']} for row in missing]
            continue
        reserved_keys={p.key for p in reserved}
        joint_fixed=[PlacedLabel(p['key'],p['text'],tuple(p['center']),lookup[p['key']].height,
            lookup[p['key']].width,0,cad.Polygon(p['box']),None,0) for p in old.values()
            if p['key'].startswith('point:') and p['key'] not in reserved_keys
            and lookup[p['key']].no_leader_distance==0]
        combined=reserved+joint_fixed
        current_required={r.key:r for r in required}
        current_requests=[current_required.get(r.key,r) for r in requests]
        joint_invalid=cad.audit_placements(combined,[],bounds,clearance,current_requests)['ambiguous_unleadered_associations']
        if joint_invalid or any(p.box.distance(q.box)<=clearance for i,p in enumerate(combined)
                for q in combined[i+1:]+owners):
            blocked=[{'anchor':lookup[p.key].anchor,'key':p.key} for p in combined]
            continue
        reserved=combined
        if not owner_recovery_done:
            owner_recovery_done=True
            targets={t['key']:t for t in layout['owner_groups']['targets']}
            missing_owner_keys={f['key'] for f in layout['unplaced'] if f['key'].startswith('owner:') and f['key'] in targets}
            if missing_owner_keys:
                owner_specs={key:{**spec,'peripheral':False} for key,spec in specs.items()}
                for key in missing_owner_keys:
                    target=targets[key]
                    owner_specs[key].update(peripheral=True,oid=target['oid'],part=target['part'],ring=target['ring'],
                        region={'geometry':cad.shape(target['region'])},display_direction=target.get('display_direction'))
                circles={s['name']:1+layout['separator_count']+i for i,s in enumerate(layout['point_symbols'])}
                updated,fitted,failed,groups,extra_edges=consolidate_owner_labels(requests,owner_specs,
                    owners+reserved,[],obstacles+branches,main['geometry'],points,circles,bounds,unit,qa['profile'],
                    lambda text,height:cad.font_width(text,height,'CJK',qa['profile']),features,candidate_limit=16)
                new_owners=[p for p in fitted if p.key in missing_owner_keys]
                recovered_owner_keys={key for group in groups['groups'] for key in group['members']}
                if missing_owner_keys-recovered_owner_keys:
                    print('Neighbor names still require review: '+repr(failed),flush=True)
                owners+=new_owners;branches+=extra_edges
                new_owner_keys={p.key for p in new_owners}
                specs.update({key:owner_specs[key] for key in new_owner_keys})
                requests=[r for r in requests if r.key not in recovered_owner_keys]+[r for r in updated if r.key in new_owner_keys]
                lookup={r.key:r for r in requests}
                layout['owner_groups']['groups']+=groups['groups']
                for target in groups['targets']:
                    slot=next(i for i,t in enumerate(layout['owner_groups']['targets']) if t['key']==target['key'])
                    layout['owner_groups']['targets'][slot]=target
                layout['owner_groups']['targets_covered']+=groups['targets_covered']
                fixed=[p.box for p in owners]+branches+[p.leader for p in owners if p.leader is not None]
        context={key:[{k:restore_geometry(v) for k,v in row.items()} for row in rows]
                 for key,rows in qa['neighbor_context'].items()}
        transitions=complete_boundary_transitions(context,main['geometry'],neighbors,bounds,12*unit,
            qa['profile']['drawing']['adjacency_tolerance_m'],
            [p.box.buffer(clearance+SEPARATOR_HALF_MM*unit) for p in reserved+owners]+
            [line.buffer(clearance+SEPARATOR_HALF_MM*unit) for line in branches]+
            [p.leader.buffer(clearance+SEPARATOR_HALF_MM*unit) for p in owners if p.leader is not None]+
            list(qa.get('protected_obstacles',())),
            minimum_stub_length=qa['profile']['drawing'].get('minimum_separator_length_mm',8)*unit,
            separator_overrides=qa.get('separator_overrides'))
        if not any(r['status'].startswith('unresolved') for r in transitions):
            complete=True;break
        blocked=[row for row in transitions if row['status'].startswith('unresolved')]
    if not complete:
        for r in required:specs[r.key]['height']=required_sizes[r.key]
        required_by_key={r.key:r for r in required}
        requests=[required_by_key.get(r.key,r) for r in requests]
        rebuilt=_rebuild_nearby_owner_guidance(requests,specs,owners,layout,obstacles,bounds,clearance,unit,
            qa['profile'],features,main,points,neighbors,qa,blocked)
        if rebuilt is None:
            if missing:raise ValueError('Required J cannot fit before divider selection: '+repr(missing))
            raise ValueError('No independent dividers around reserved required J: '+repr(blocked))
        requests,owners,reserved,branches,context,transitions,rewritten,history=rebuilt
        lookup={r.key:r for r in requests};required=[lookup[r.key] for r in required]
        new_owner_keys |= rewritten;joint_history.extend(history);guidance_rebuilt=True
        fixed=[p.box for p in owners]+branches+[p.leader for p in owners if p.leader is not None]
    updated={r.key:r for r in required}
    requests=[updated.get(r.key,r) for r in requests]
    for r in required:specs[r.key]['height']=required_sizes[r.key]
    previous_exceptions={row['key']:row for row in layout.get('junction_font_exceptions',[])}
    normal_sizes={r.key:max(raw[r.key]['font_height']/unit,
        previous_exceptions.get(r.key,{}).get('normal_height_mm',0)) for r in required}
    layout['junction_font_exceptions']=[{'key':r.key,'normal_height_mm':normal_sizes[r.key],
        'font_height_mm':specs[r.key]['height']/unit,'anchor':r.anchor,'placed':True,'leader':False,
        'reason':'user_approved_rare_mandatory_junction_font_exception'} for r in required
        if specs[r.key]['height']/unit<normal_sizes[r.key]-1e-7]
    for i,source in enumerate(context['separators']):obstacles[i+1]=source['geometry'].buffer(SEPARATOR_HALF_MM*unit)
    centers={p.key:p.center for p in reserved}
    requests=[replace(r,preferred_centers=(centers[r.key],)) if r.key in centers else r for r in requests]
    point_labels,point_missing=layout_labels([r for r in requests if r.key.startswith('point:')],
        obstacles+fixed,bounds,clearance,candidate_limit=384,improve_budget=300,association_context=requests,
        initial_placements=reserved)
    failed={p['key'] for p in point_missing}
    if any(r.key in failed for r in required):raise ValueError('Required J was displaced after divider selection')
    requests,recovered,all_missing,recovery=cad.recover_point_labels(requests,owners+point_labels,
        [f for f in layout['unplaced'] if not f['key'].startswith('point:')]+point_missing,
        obstacles,branches,main['geometry'],bounds,clearance,unit,layout['owner_groups'],specs,qa['profile'])
    point_labels=[p for p in recovered if p.key.startswith('point:')]
    point_missing=[f for f in all_missing if f['key'].startswith('point:')]
    owners=[p for p in recovered if not p.key.startswith('point:')]
    targets={target['key']:target for target in layout['owner_groups']['targets']}
    for group in layout['owner_groups']['groups']:
        key=group['key']
        if len(group['members'])!=1:continue
        target=targets[key]
        specs[key].update(peripheral=True,oid=target['oid'],part=target['part'],ring=target['ring'],
            region={'geometry':cad.shape(target['region'])},display_direction=target.get('display_direction'))
    circles={s['name']:1+layout['separator_count']+i for i,s in enumerate(layout['point_symbols'])}
    requests,fitted,restored_branches,size_changes=cad.restore_single_owner_sizes(requests,specs,owners+point_labels,
        obstacles,main['geometry'],points,circles,bounds,unit,qa['profile'],layout['owner_groups'],features)
    if size_changes:
        owners=[p for p in fitted if not p.key.startswith('point:')]
        point_labels=[p for p in fitted if p.key.startswith('point:')]
        branches=restored_branches;guidance_rebuilt=True
        new_owner_keys.update(row['key'] for row in size_changes)
        layout.setdefault('owner_normal_size_restoration',[]).extend(size_changes)
    lookup={r.key:r for r in requests}
    layout.setdefault('point_external_grid_recovery',[]).extend(recovery)
    layout['point_external_grid_recovery'].extend(joint_history)
    document=cad.ezdxf.readfile(output);model=document.modelspace()
    moved_owners={p.key for p in owners if p.key in old and not p.key.startswith('point:')
        and (p.key in new_owner_keys or math.dist(p.center,old[p.key]['center'])>1e-7)}
    replaced_owners=set(layout.pop('_replaced_owner_keys',[]))
    for key in (moved_owners|replaced_owners)&old.keys():
        old_lines=old[key]['text'].splitlines();old_height=old[key]['text_height_mm']*unit
        for i,line in enumerate(old_lines):
            center=(old[key]['center'][0],old[key]['center'][1]+((len(old_lines)-1)/2-i)*old_height*1.5)
            matches=[e for e in model.query('TEXT[layer=="OWNER_LABEL"]') if e.dxf.text==line and
                math.dist(tuple(e.dxf.align_point)[:2],center)<1e-7]
            if len(matches)!=1:raise ValueError('Moved neighbor text does not have one matching DXF entity: '+key)
            model.delete_entity(matches[0])
    new_owner_keys |= moved_owners
    for entity in list(model):
        if entity.dxf.layer in ('POINT_LABEL','NEIGHBOR_SEPARATOR','SCHEMATIC_SEPARATOR'):
            model.delete_entity(entity)
    for source in context['separators']:
        model.add_lwpolyline(list(source['geometry'].coords),dxfattribs={'layer':'SCHEMATIC_SEPARATOR','color':7,'lineweight':SEPARATOR_LINEWEIGHT})
    for label in owners:
        if label.key not in new_owner_keys:continue
        spec=specs[label.key]
        for i,line in enumerate(spec['lines']):
            center=(label.center[0],label.center[1]+((len(spec['lines'])-1)/2-i)*spec['height']*1.5)
            cad.add_text(model,line,center,spec['height'],'OWNER_LABEL','CJK',0)
        if label.leader is not None:model.add_lwpolyline(list(label.leader.coords),dxfattribs={'layer':'LEADER'})
    if guidance_rebuilt:
        for entity in list(model.query('LWPOLYLINE[layer=="OWNER_BRANCH"]')):model.delete_entity(entity)
        for edge in branches:model.add_lwpolyline(list(edge.coords),dxfattribs={'layer':'OWNER_BRANCH'})
    elif new_owner_keys:
        for edge in extra_edges:model.add_lwpolyline(list(edge.coords),dxfattribs={'layer':'OWNER_BRANCH'})
    for label in point_labels:
        cad.add_text(model,label.text,label.center,specs[label.key]['height'],'POINT_LABEL','LATIN',0)
    document.saveas(output)
    placements=[p for p in layout['placements'] if not p['key'].startswith('point:') and p['key'] not in moved_owners|replaced_owners]
    for label in owners:
        if label.key not in new_owner_keys:continue
        spec=specs[label.key]
        placements.append({'key':label.key,'text':label.text,'center':label.center,
            'font':qa['profile']['drawing']['cjk_font'],'text_height_mm':spec['height']/unit,
            'part':spec['part'],'ring':spec['ring'],'peripheral':True,'rotation':0,
            'box':list(label.box.exterior.coords),'leader':list(label.leader.coords) if label.leader is not None else None})
    for label in point_labels:
        spec=specs[label.key]
        placements.append({**old.get(label.key,{}),'key':label.key,'text':label.text,'center':label.center,
            'font':qa['profile']['drawing']['latin_font'],'text_height_mm':spec['height']/unit,
            'part':spec['part'],'ring':spec['ring'],'peripheral':True,'rotation':0,
            'association_mode':'joint_minimum_distance' if lookup[label.key].no_leader_distance==0 else 'local',
            'box':list(label.box.exterior.coords),'leader':None,'departure_zone':None})
    layout.update(placements=placements,point_labels_placed=len(point_labels),labels_placed=len(placements),
        unplaced=[f for f in layout['unplaced'] if not f['key'].startswith('point:') and f['key'] not in recovered_owner_keys]+point_missing,
        final_display_separators=[{'geometry':cad.mapping(s['geometry']),
            'source':{k:cad.mapping(v) if hasattr(v,'geom_type') else v for k,v in s.items()}}
            for s in context['separators']],junction_divider_coupling='required_J_reserved_before_outward_dividers')
    layout['junction_owner_reflow']=[{'key':p.key,'before':old[p.key]['center'],'after':p.center,
        'font_height_mm':specs[p.key]['height']/unit,'leader':False} for p in owners if p.key in moved_owners]
    layout['point_label_omissions']=[{**failure,'font_height_mm':specs[failure['key']]['height']/unit,
        'status':'unresolved_ordinary_J_requires_review'} for failure in point_missing]
    for failure in layout['unplaced']:
        failure.update(text=lookup[failure['key']].text,anchor=lookup[failure['key']].anchor)
    layout['collision_check']=cad.audit_placements(owners+point_labels,obstacles,bounds,clearance,requests)
    cad.export_layout_input(output.with_suffix('.layout.json'),requests,obstacles,bounds,layout['scale'],clearance,specs,qa['profile'])
    return layout,context,transitions

