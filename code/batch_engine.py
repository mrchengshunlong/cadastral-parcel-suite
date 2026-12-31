"""Process-based SHP conversion with per-worker datasets and audited publication."""
from concurrent.futures import ProcessPoolExecutor,wait,FIRST_COMPLETED
from contextlib import redirect_stderr,redirect_stdout
from copy import deepcopy
import csv
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import traceback

from runtime_paths import resource_root

_DATASETS={}
_CONFIG=None
_STOP=None


def physical_cpu_cores():
    """Read Windows core records without WMI permissions or extra packages."""
    if os.name=='nt':
        import ctypes
        from ctypes import wintypes
        query=ctypes.WinDLL('kernel32',use_last_error=True).GetLogicalProcessorInformationEx
        query.argtypes=(wintypes.DWORD,ctypes.c_void_p,ctypes.POINTER(wintypes.DWORD))
        query.restype=wintypes.BOOL
        size=wintypes.DWORD()
        query(0,None,ctypes.byref(size))  # RelationProcessorCore
        if size.value:
            buffer=ctypes.create_string_buffer(size.value)
            if query(0,buffer,ctypes.byref(size)):
                offset=cores=0
                while offset+8<=size.value:
                    relation=wintypes.DWORD.from_buffer(buffer,offset).value
                    length=wintypes.DWORD.from_buffer(buffer,offset+4).value
                    if length<8 or offset+length>size.value:break
                    cores+=relation==0
                    offset+=length
                if cores and offset==size.value:return cores
    return os.cpu_count() or 1


def recommended_workers():
    return max(1,(physical_cpu_cores()-1)*2)


def engine_digest():
    names=('batch_engine','parcel_dataset','shp_to_dxf','labeling','neighbors','owner_groups',
        'control_rules','thinning','numbering','adjoining','display_rules','placement_rules',
        'separator_azimuth','sep_neighbor_harmony','sector_layout','parcel_overrides',
        'template_dxf','settings','coupled_layout','cartographic_text','geometry_codec',
        'rendering','arc_length','point_association','jzd_xlsx','djdcb_docx','qjdcb_standard_docx',
        'source_adapter','topology_clean','thinning_strategies','export_extras','qa_audit','simple_export','rust_accel')
    digest=hashlib.sha256()
    for name in names:
        path=Path(__file__).with_name(name+'.py')
        if path.exists():digest.update(path.read_bytes())
    for resource in ('profiles/generic.json','profiles/j40_trial.json','data/模板.dxf'):
        rp=resource_root()/resource
        if rp.exists():digest.update(rp.read_bytes())
    for extra_bin in sorted(Path(__file__).parent.glob('parcel_fast*.pyd')):
        digest.update(extra_bin.read_bytes())
    oda_exe=resource_root()/'tools'/'oda'/'ODAFileConverter.exe'
    if oda_exe.is_file():
        st=oda_exe.stat()
        digest.update(f'oda:{st.st_size}:{st.st_mtime_ns}'.encode())
    if getattr(__import__('sys'),'frozen',False):
        digest.update(Path(__import__('sys').executable).read_bytes())
    return digest.hexdigest()


def parse_oids(text):
    if not text or text.strip().lower() in ('all','全部'):return None
    result=[]
    for token in re.split(r'[,，;；\s]+',text.strip()):
        if not token:continue
        if '-' in token:
            start,end=map(int,token.split('-',1))
            if start<0 or end<start or end-start>100000:raise ValueError('FID范围无效：'+token)
            result.extend(range(start,end+1))
        else:result.append(int(token))
    if any(oid<0 for oid in result):raise ValueError('FID从0开始，不能为负数。')
    return list(dict.fromkeys(result))


def _dataset(source):
    from parcel_dataset import ParcelDataset
    shp_p=Path(source['path'])
    sig=[]
    for ext in ('.shp','.dbf','.shx','.prj'):
        fp=shp_p.with_suffix(ext)
        if fp.is_file():
            st=fp.stat()
            sig.append((ext,st.st_size,st.st_mtime_ns))
    key=json.dumps({k:source.get(k) for k in ('path','fields','encoding')},sort_keys=True,ensure_ascii=False)+'|'+json.dumps(sig)
    if key not in _DATASETS:
        if len(_DATASETS)>16:_DATASETS.clear()
        _DATASETS[key]=ParcelDataset(source['path'],source['fields'],source.get('encoding'))
    return _DATASETS[key]


def _initialize(config,stop):
    global _CONFIG,_STOP
    _CONFIG=config;_STOP=stop
    for variable in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'):
        os.environ[variable]='1'


def _profile(source):
    from settings import load_profile
    profile=load_profile(resource_root()/'profiles/j40_trial.json')
    profile['fields'].update(source['fields'])
    profile['drawing']['template']=str(Path(_CONFIG['template']).resolve())
    profile['drawing']['template_base_scale']=float(_CONFIG.get('template_base_scale',4000))
    profile['drawing']['dxf_title_block']=dict(_CONFIG.get('dxf_title_block') or {})
    profile['controls']['paper_tolerance_mm']=float(_CONFIG.get('paper_tolerance_mm',5))
    draw_opts=_CONFIG.get('drawing_options') or {}
    if draw_opts.get('owner_label_style') in ('classic','sector_centered'):
        profile['drawing']['owner_label_style']=draw_opts['owner_label_style']
    if draw_opts.get('owner_dedup_mode') in ('off','smart_cap'):
        profile['drawing']['owner_dedup_mode']=draw_opts['owner_dedup_mode']
    if str(draw_opts.get('uncovered_owner_label') or '').strip():
        profile['drawing']['uncovered_owner_label']=str(draw_opts['uncovered_owner_label']).strip()
    if draw_opts.get('parcel_boundary_lineweight'):
        profile['drawing']['parcel_boundary_lineweight']=int(draw_opts['parcel_boundary_lineweight'])
    return profile


def _audit(path,main,points,context,layout):
    import shp_to_dxf as cad
    from owner_groups import _tree_paths,boundary_crossings
    from settings import SEPARATOR_LINEWEIGHT,LEADER_LINEWEIGHT
    doc=cad.ezdxf.readfile(path);model=doc.modelspace()
    geometry_check=cad.verify_geometry(doc,[main])
    labels={p['key']:p for p in layout['placements']}
    texts=list(model.query('TEXT'))
    for label in labels.values():
        rows=label['text'].splitlines();height=label['text_height_mm']*layout['scale']/1000
        for row,text in enumerate(rows):
            xy=(label['center'][0],label['center'][1]+((len(rows)-1)/2-row)*height*1.5)
            layer='POINT_LABEL' if label['key'].startswith('point:') else 'OWNER_LABEL'
            actual=next((e for e in texts if e.dxf.layer==layer and e.dxf.text==text and
                math.dist(tuple(e.dxf.align_point)[:2],xy)<1e-7 and abs(e.dxf.height-height)<1e-7
                and abs(e.dxf.rotation)<1e-7),None)
            if actual is None:
                raise ValueError('DXF实际文字与记录不符：'+label['key'])
            if label['key'].startswith('point:'):
                x0,y0,x1,y1=cad.point_ink_bounds(text,actual.font_name())
                ink=cad.box(xy[0]+x0*height,xy[1]+y0*height,xy[0]+x1*height,xy[1]+y1*height)
                if not cad.Polygon(label['box']).buffer(1e-8).covers(ink):
                    raise ValueError('J避让包络没有完整覆盖DXF实际字形：'+label['key'])
    required=[p for p in points if p.get('junction_required')]
    for point in points:
        label=labels.get('point:'+point['name'])
        if label is None:continue
        _,_,ring=cad.point_ring(point,main['geometry'])
        if cad.Polygon(ring.coords).intersects(cad.Polygon(label['box'])):
            raise ValueError('J编号文字必须完整位于其对应环外侧：'+point['name'])
        if math.dist(label['center'],point['xy'])>8*layout['scale']/1000+1e-7:
            raise ValueError('J编号超出8毫米近距范围：'+point['name'])
    if any('point:'+p['name'] not in labels for p in required):raise ValueError('必设三交J仍有缺失。')
    from point_association import check_joint_association
    joint_checks=[]
    joint_groups={(p['part'],p['ring']) for p in points if labels.get('point:'+p['name'],{}).get('association_mode')=='joint_minimum_distance'}
    for group in sorted(joint_groups):
        peers=[p for p in points if (p['part'],p['ring'])==group]
        anchors={'point:'+p['name']:p['xy'] for p in peers}
        centers={key:label['center'] for key,label in labels.items() if key in anchors}
        relaxed={key for key in centers if labels[key].get('association_mode')=='joint_minimum_distance'}
        _,_,source_ring=cad.point_ring(peers[0],main['geometry'])
        proof=check_joint_association(centers,anchors,relaxed,.4*layout['scale']/1000,source_ring)
        if not proof['valid']:raise ValueError('密集J联合对应检查未通过：'+proof['reason'])
        joint_checks.append({'part':group[0],'ring':group[1],**proof})
    if any(p.get('leader') for key,p in labels.items() if key.startswith('point:')):raise ValueError('J编号不得使用引线。')
    circles=list(model.query('CIRCLE[layer=="JZD"]'))
    if len(circles)!=len(points) or len({round(c.dxf.radius,7) for c in circles})!=1:
        raise ValueError('界址点圈数量或整宗统一圈径不符。')
    dividers=[cad.LineString(list(e.get_points('xy'))) for e in model.query('LWPOLYLINE')
        if e.dxf.layer in ('SCHEMATIC_SEPARATOR','NEIGHBOR_SEPARATOR')]
    transitions=context.get('separator_transitions',[])
    if len(dividers)!=len(transitions):raise ValueError('实际分界线数量与接边变化数不符。')
    separators=[]
    for transition in transitions:
        root=cad.Point(transition['anchor'])
        point=min(points,key=lambda p:math.dist(p['xy'],transition['anchor']))
        if math.dist(point['xy'],transition['anchor'])>1e-7 or 'point:'+point['name'] not in labels:
            raise ValueError('分界起点缺少对应J。')
        matches=[line for line in dividers if min(cad.Point(line.coords[0]).distance(root),
            cad.Point(line.coords[-1]).distance(root))<1e-7]
        if len(matches)!=1:raise ValueError('分界必须从一个三交起点独立外伸。')
        line=matches[0]
        if not line.is_simple or not line.intersection(main['geometry'].boundary).difference(root.buffer(.02)).is_empty:
            raise ValueError('分界线回接宗界或自身折返。')
        if line.intersection(main['geometry'].buffer(-.002)).length>1e-7:raise ValueError('分界线进入本宗。')
        separators.append({**transition,'J':point['name']})
    if any(a.intersects(b) for i,a in enumerate(dividers) for b in dividers[i+1:]):raise ValueError('独立分界线互相连接或交叉。')
    for entity in model.query('LWPOLYLINE'):
        if entity.dxf.layer in ('SCHEMATIC_SEPARATOR','NEIGHBOR_SEPARATOR','LEADER','OWNER_BRANCH'):
            weight=entity.dxf.lineweight if entity.dxf.lineweight!=-1 else doc.layers.get(entity.dxf.layer).dxf.lineweight
            expected=SEPARATOR_LINEWEIGHT if 'SEPARATOR' in entity.dxf.layer else LEADER_LINEWEIGHT
            if weight!=expected:raise ValueError('分界/引线的实际线宽错误。')
    groups=layout['owner_groups'];targets={t['key']:t for t in groups['targets']}
    for group in groups['groups']:
        label=labels[group['key']];box=cad.Polygon(label['box'])
        members=[targets[key] for key in group['members']]
        if group['unled_clear']:
            if any(m['ring'] and not cad.shape(m['region']).covers(box) for m in members):
                raise ValueError('内环名称在对应区域外却缺少引线：'+group['key'])
        else:
            lines=[cad.LineString(xy) for xy in group['edges']]
            lengths=_tree_paths(lines,group['root'],group['representative_points'])
            if not lengths or any(not math.isfinite(value) for value in lengths):
                raise ValueError('内环名称未与对应内部代表点连通。')
    actual_leaders=[cad.LineString(list(e.get_points('xy'))) for e in model.query('LWPOLYLINE')
        if e.dxf.layer in ('LEADER','OWNER_BRANCH')]
    for label in labels.values():
        if label['key'].startswith('owner:') and not label.get('peripheral') and label.get('leader'):
            leader=cad.LineString(label['leader']);anchor=cad.Point(leader.coords[0])
            if not main['geometry'].contains(anchor):raise ValueError('本宗权利人外置引线必须指向真实内部点。')
            hit=leader.intersection(main['geometry'].boundary)
            if hit.geom_type!='Point':raise ValueError('本宗权利人引线必须仅穿界一次，不贴界或反复穿界。')
    padding=.525*layout['scale']/1000
    if any(line.intersects(cad.Polygon(label['box']).buffer(padding-1e-7)) for line in dividers for label in labels.values()):
        raise ValueError('分界线与文字相压。')
    if any(line.intersects(leader) for line in dividers for leader in actual_leaders):raise ValueError('分界线与名称引线相交。')
    overlaps=sum(math.dist(tuple(a.dxf.center)[:2],tuple(b.dxf.center)[:2])<a.dxf.radius+b.dxf.radius
        for i,a in enumerate(circles) for b in circles[i+1:])
    pages=[page for page in doc.layouts if page.name!='Model']
    if len(pages)!=1:raise ValueError('成果必须只有一张A4布局，不得附加详图页。')
    page=pages[0]
    paper=sorted((page.dxf.paper_width,page.dxf.paper_height))
    if any(abs(actual-expected)>1e-6 for actual,expected in zip(paper,(210,297))):
        raise ValueError('成果纸张必须为A4。')
    viewports=[v for v in page.query('VIEWPORT') if v.dxf.id!=1]
    if len(viewports)!=1:raise ValueError('A4主图必须统一比例，不得附加局部放大视口。')
    if abs(viewports[0].dxf.view_height/viewports[0].dxf.height-layout['scale']/1000)>1e-7:
        raise ValueError('A4主图实际比例与记录不一致。')
    return {'geometry':geometry_check,'transitions':separators,'mandatory_J':len(required),
        'sheet':{'paper_mm':[page.dxf.paper_width,page.dxf.paper_height],'pages':1,'viewports':1,'scale':layout['scale']},
        'joint_point_associations':joint_checks,
        'circle_overlaps':overlaps,'red_crossings':boundary_crossings(cad.unary_union(actual_leaders),main['geometry'].boundary)
        if actual_leaders else 0,'inner_names_with_required_guidance':True,'main_owner_interior_guidance':True}


def _refine_display_directions(path,main,context,layout,features,frame,profile,protected_obstacles=(),separator_overrides=None):
    """Change only display strokes, holding all accepted text and guidance."""
    import shp_to_dxf as cad
    from geometry_codec import restore_geometry
    from neighbors import complete_boundary_transitions
    if not context.get('separators'):return context
    unit=layout['scale']/1000;padding=(profile['drawing']['clearance_mm']+.125)*unit
    fixed=[cad.Polygon(p['box']).buffer(padding) for p in layout['placements']]
    fixed += [cad.LineString(p['leader']).buffer(padding) for p in layout['placements'] if p.get('leader')]
    fixed += [cad.LineString(edge).buffer(padding) for g in layout['owner_groups']['groups'] for edge in g['edges']]
    fixed += list(protected_obstacles)
    trial=deepcopy(context)
    trial['separators']=[{**{k:restore_geometry(v) for k,v in s['source'].items()},
        'geometry':cad.shape(s['geometry'])} for s in layout['final_display_separators']]
    neighbors=[{**f,'owner_key':cad.boundary_owner_text(f,profile)} for f in features if f is not main]
    transitions=complete_boundary_transitions(trial,main['geometry'],neighbors,frame,12*unit,
        profile['drawing']['adjacency_tolerance_m'],fixed,
        minimum_stub_length=profile['drawing'].get('minimum_separator_length_mm',8)*unit,
        separator_overrides=separator_overrides)
    if any(r['status'].startswith('unresolved') for r in transitions):return context
    document=cad.ezdxf.readfile(path);model=document.modelspace()
    for e in list(model.query('LWPOLYLINE')):
        if e.dxf.layer in ('SCHEMATIC_SEPARATOR','NEIGHBOR_SEPARATOR'):model.delete_entity(e)
    for s in trial['separators']:
        model.add_lwpolyline(list(s['geometry'].coords),dxfattribs={'layer':'SCHEMATIC_SEPARATOR',
            'color':7,'lineweight':cad.SEPARATOR_LINEWEIGHT})
    document.saveas(path)
    layout['final_display_separators']=[{'geometry':cad.mapping(s['geometry']),
        'source':{k:cad.mapping(v) if hasattr(v,'geom_type') else v for k,v in s.items()}} for s in trial['separators']]
    layout['display_direction_refinement']='fixed_text_and_guidance_outward_space_preference'
    return trial


def _convert(job,dataset,profile,working):
    import shp_to_dxf as cad
    from adjoining import junction_locks
    from control_rules import complete_junctions,refine_control_points
    from coupled_layout import reserve_junction_text
    main=dataset.by_oid[job['oid']]
    dataset.require_valid_adjoiners(main['geometry'],profile['drawing']['adjacency_tolerance_m'])
    scale,_=cad.map_frame(main['geometry'],profile)
    margin_factor=float((_CONFIG.get('drawing_options') or {}).get('scale_margin_factor',1.0) or 1.0)
    if margin_factor>1.0+1e-6:
        min_scale=max(scale*margin_factor,5000 if scale>=3000 else scale*margin_factor)
        scales_list=profile['drawing'].get('scales') or ()
        scale=next((int(s) for s in scales_list if s>=min_scale),int(math.ceil(min_scale/100)*100))
    attempts=[];best=None;draft=None;last_error=None
    for attempt,factor in enumerate((1,1.1)):
        if _STOP.is_set():return None
        # Eliminate IEEE-754 drift (e.g., 50000 * 1.1 -> 55000, NOT 55010!)
        current_scale=math.ceil(round(scale*factor,6)/10)*10
        from control_rules import adaptive_j_font_mm
        draw_opts_s=_CONFIG.get('drawing_options') or {}
        if str(draw_opts_s.get('j_font_mode') or 'auto').lower()=='auto':
            auto_pt_mm,auto_min_mm=adaptive_j_font_mm(current_scale)
            scale_profile={**profile,'drawing':{**profile['drawing'],'point_text_mm':auto_pt_mm,'minimum_point_text_mm':auto_min_mm}}
        else:
            scale_profile=profile
        _,frame=cad.map_frame(main['geometry'],scale_profile,current_scale)
        protected_obstacles=[]
        tpl=cad.template_path(scale_profile)
        if tpl:
            _,frame,protected,_=cad.prepare_template(tpl,current_scale,(frame.centroid.x,frame.centroid.y),
                scale_profile['drawing']['template_base_scale'])
            unit_m=current_scale/1000
            protected_obstacles=[g.buffer((scale_profile['drawing']['clearance_mm']+1.5)*unit_m) for g in protected]
        from parcel_overrides import overrides_for_parcel
        parcel_id=str(cad.field_value(main,scale_profile,'parcel_id') or '').strip()
        sep_overrides=overrides_for_parcel(parcel_id)
        features=dataset.neighbors_in_frame(frame)
        if not any(f is main for f in features):features.append(main)
        neighbors=[{**f,'owner_key':cad.boundary_owner_text(f,scale_profile)} for f in features if f is not main]
        try:
            phase_totals={}
            phase=time.perf_counter()
            try:
                context=cad.build_neighbor_context(main['geometry'],neighbors,frame,
                    profile['drawing']['neighbor_band_mm']*current_scale/1000,
                    profile['drawing']['adjacency_tolerance_m'],schematic_extensions=True,
                    minimum_schematic_length=profile['drawing'].get('minimum_separator_length_mm',8)*current_scale/1000,
                    allow_unresolved=True,display_obstacles=protected_obstacles,separator_overrides=sep_overrides)
            finally:
                dt=time.perf_counter()-phase
                phase_totals['neighbor_context']=phase_totals.get('neighbor_context',0.0)+dt
                print(json.dumps({'phase':'neighbor_context','seconds':dt}),flush=True)
            phase=time.perf_counter()
            try:
                context['junctions']=complete_junctions(main['geometry'],context,profile['drawing']['adjacency_tolerance_m'])
                locks,_=junction_locks(main['geometry'],context,profile['drawing']['adjacency_tolerance_m'])
                draw_opts=_CONFIG.get('drawing_options') or {}
                thin_mode=str(draw_opts.get('thinning_mode') or 'fixed').lower()
                main_ext_verts=(len(main['geometry'].exterior.coords)-1
                                if main['geometry'].geom_type=='Polygon'
                                else max((len(pg.exterior.coords)-1 for pg in getattr(main['geometry'],'geoms',())),default=0))
                if thin_mode=='none':
                    tolerance=0.0
                    points,_=cad.make_control_points(main['geometry'],tolerance,locks,'J','northwest_junction',True,
                        profile['controls']['significant_turn_deg'])
                elif thin_mode=='adaptive' and main_ext_verts>400:
                    from thinning_strategies import vw_make_control_points
                    extra_junc=sum(1 for j in context['junctions'] if j.get('source_vertex_index') is None)
                    tolerance=max(profile['controls']['tolerance_m'],profile['controls']['paper_tolerance_mm']*current_scale/1000)
                    points,_=vw_make_control_points(
                        main['geometry'],
                        tolerance=tolerance,
                        locked_by_ring=locks,
                        target_max_pts=int(draw_opts.get('adaptive_max_pts',100) or 100),
                        max_area_err_pct=float(draw_opts.get('adaptive_max_area_err_pct',1.5) or 1.5),
                        extra_locked_count=extra_junc,
                        junc_dedup_m=0.5*current_scale/1000.0,
                        prefix=profile['controls'].get('prefix','J'),
                        start_policy='northwest_junction',
                        preserve_turns=True,
                        turn_threshold=profile['controls']['significant_turn_deg'],
                    )
                elif thin_mode=='adaptive':
                    from thinning_strategies import choose_adaptive_paper_tolerance_mm
                    adapt_mm=choose_adaptive_paper_tolerance_mm(
                        main['geometry'],current_scale,
                        target_max_pts=int(draw_opts.get('adaptive_max_pts',100) or 100),
                        max_area_err_pct=float(draw_opts.get('adaptive_max_area_err_pct',1.5) or 1.5),
                        locked_by_ring=locks,
                        significant_turn_deg=profile['controls']['significant_turn_deg'],
                    )
                    tolerance=adapt_mm*current_scale/1000
                    points,_=cad.make_control_points(main['geometry'],tolerance,locks,'J','northwest_junction',True,
                        profile['controls']['significant_turn_deg'])
                else:
                    tolerance=max(profile['controls']['tolerance_m'],profile['controls']['paper_tolerance_mm']*current_scale/1000)
                    points,_=cad.make_control_points(main['geometry'],tolerance,locks,'J','northwest_junction',True,
                        profile['controls']['significant_turn_deg'])
                points,refinement=refine_control_points(points,main['geometry'],context['junctions'],
                    profile['controls']['corner_cluster_mm']*current_scale/1000,
                    inner_direction=profile['controls'].get('inner_numbering_direction','clockwise'))
                j1_anchors=_CONFIG.get('_j1_anchors') or []
                if j1_anchors:
                    from thinning_strategies import match_j1_anchor_for_parcel,rotate_points_to_anchor
                    hit_xy=match_j1_anchor_for_parcel(main['geometry'],j1_anchors)
                    if hit_xy is not None:
                        points=rotate_points_to_anchor(points,hit_xy,prefix=profile['controls'].get('prefix','J'))
            finally:
                dt=time.perf_counter()-phase
                phase_totals['controls']=phase_totals.get('controls',0.0)+dt
                print(json.dumps({'phase':'controls','seconds':dt}),flush=True)
            phase=time.perf_counter()
            destination=working/str(attempt)/(job['stem']+'.dxf');destination.parent.mkdir()
            try:
                layout=cad.annotate(features,main,points,destination,'controls',False,scale_profile,context,scale_override=current_scale)
            finally:
                dt=time.perf_counter()-phase
                phase_totals['annotation']=phase_totals.get('annotation',0.0)+dt
                print(json.dumps({'phase':'annotation','seconds':dt}),flush=True)
            # Keep the complete initial drawing before coupled recovery mutates
            # its metadata. A failed check must not erase the editable result.
            geometry_check=cad.verify_geometry(cad.ezdxf.readfile(destination),[main])
            draft_score=(layout['owner_groups']['targets_expected']-layout['owner_groups']['targets_covered'],
                len(points)-layout['point_labels_placed'],current_scale)
            if draft is None or draft_score<draft[0]:
                checkpoint=working/('draft_'+str(attempt)+'.dxf')
                shutil.copy2(destination,checkpoint)
                draft=(draft_score,{'path':checkpoint,'layout':deepcopy(layout),'points':deepcopy(points),
                    'refinement':deepcopy(refinement),'neighbor_count':len(features)-1,'attempt':attempt+1,
                    'context':context,'phase_seconds':dict(phase_totals),
                    'audit':{'passed':False,'geometry':geometry_check,'mandatory_J':sum(bool(p.get('junction_required')) for p in points),
                        'transitions':[],'circle_overlaps':0,'red_crossings':sum(g.get('red_boundary_crossings',0) for g in layout['owner_groups']['groups'])}})
            unresolved=[r for r in context.get('separator_transitions',[]) if r['status'].startswith('unresolved')]
            if unresolved:raise ValueError('Ownership change has no source-supported display divider: '+repr(unresolved))
            phase=time.perf_counter()
            if _STOP.is_set():return None
            try:
                if (any(p.get('junction_required') and not any(r['key']=='point:'+p['name'] for r in layout['placements']) for p in points)
                        or any(r['key'].startswith('owner:') for r in layout['unplaced'])):
                    qa={'profile':scale_profile,'neighbor_context':context,'protected_obstacles':protected_obstacles,
                        'separator_overrides':sep_overrides}
                    layout,context,_=reserve_junction_text(None,destination,qa,layout,features,main,points)
            finally:
                dt=time.perf_counter()-phase
                phase_totals['junction_recovery']=phase_totals.get('junction_recovery',0.0)+dt
                print(json.dumps({'phase':'junction_recovery','seconds':dt}),flush=True)
            phase=time.perf_counter()
            try:
                context=_refine_display_directions(destination,main,context,layout,features,frame,scale_profile,
                    protected_obstacles=protected_obstacles,separator_overrides=sep_overrides)
            finally:
                dt=time.perf_counter()-phase
                phase_totals['display_direction_refinement']=phase_totals.get('display_direction_refinement',0.0)+dt
                print(json.dumps({'phase':'display_direction_refinement','seconds':dt}),flush=True)
            audit=_audit(destination,main,points,context,layout)
            audit['neighbor_analysis_views']=[{'oid':f['oid'],'method':f['analysis_view']}
                for f in features if f.get('analysis_view')]
            if str((_CONFIG.get('drawing_options') or {}).get('point_label_density_mode') or 'all').lower()=='thin_dense':
                from thinning_strategies import thin_dense_point_labels_in_dxf
                div_anchors=[t['anchor'] for t in context.get('separator_transitions',[]) if t.get('anchor')]
                thin_info=thin_dense_point_labels_in_dxf(
                    destination,points,div_anchors,current_scale,
                    min_dist_mm=float((_CONFIG.get('drawing_options') or {}).get('dense_j_min_dist_mm',4.6) or 4.6),
                )
                audit['dense_j_label_thinning']=thin_info
            missing_owners=layout['owner_groups']['targets_expected']-layout['owner_groups']['targets_covered']
            score=(missing_owners,len(points)-layout['point_labels_placed'],audit['circle_overlaps'],current_scale)
            result={'path':destination,'layout':layout,'points':points,'refinement':refinement,'audit':audit,
                'context':context,'neighbor_count':len(features)-1,'attempt':attempt+1,'phase_seconds':dict(phase_totals)}
            if best is None or score<best[0]:best=(score,result)
            attempts.append({'scale':current_scale,'missing_owners':missing_owners,'missing_J':score[1]})
            if not missing_owners:break
        except (ValueError,RuntimeError,AssertionError) as error:
            last_error=error;attempts.append({'scale':current_scale,'error':str(error)})
            if attempt==0 and draft is not None and 'impossible_boundary_pinch' in str(error):
                break
    if best is None:
        if draft is None:raise ValueError('两次比例尺尝试均未通过必要检查：'+str(last_error))
        best=draft
        best[1]['draft_error']='两次比例尺尝试均未通过必要检查：'+str(last_error)
    best[1]['attempts']=attempts
    return best[1]


def failure_summary(error):
    """Short UI explanation; preserve the full original error in the report/log."""
    text=str(error)
    if '实际接边的邻宗几何无效' in text:return text
    if 'Required J' in text or '必设三交J' in text:
        return '必设三交J在对应环外侧仍无法清晰放置，已阻止发布缺号成果；详情见该宗日志。'
    if 'no_source_outgoing_branch' in text:
        return '接边变化处缺少可靠的源支路或两侧权属证据，未强行补画分界；详情见该宗日志。'
    if 'independent' in text or 'display divider' in text:
        return '独立分界与宗界、邻宗或已放文字冲突，允许范围内未找到合法方案；详情见该宗日志。'
    return text


def _file_meta(path):
    return {'rel': path.name, 'size': path.stat().st_size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def _run_case(job):
    start=time.perf_counter();output=Path(_CONFIG['output'])
    result={**job,'status':'failed'}
    if _STOP.is_set():return {**result,'status':'cancelled','error':'已停止','seconds':0}
    record=output/'记录'/(job['stem']+'.json');final=output/(job['stem']+'.dxf')
    final_dwg=output/(job['stem']+'.dwg')
    if record.exists():
        saved=json.loads(record.read_text(encoding='utf-8'))
        previous=saved.get('result',{})
        # P0-2：校验所有已登记成果文件，防止人工修改被覆盖
        recorded_deliv=saved.get('deliverables') or {}
        if final.exists() and saved.get('dxf_sha256') and hashlib.sha256(final.read_bytes()).hexdigest()!=saved.get('dxf_sha256'):
            return {**result,'error':'同名DXF已被人工修改，请更换输出目录或先另存。','seconds':0}
        for key,meta in recorded_deliv.items():
            fpath=output/meta['rel']
            if fpath.exists() and hashlib.sha256(fpath.read_bytes()).hexdigest()!=meta.get('sha256'):
                return {**result,'error':f'成果文件 {fpath.name} 已被人工修改，请更换输出目录或先另存。','seconds':0}
        require_dwg=bool(_CONFIG.get('require_dwg',True))
        cad_ready=(final_dwg.exists() if require_dwg else (final_dwg.exists() or final.exists()))
        xlsx_ready=final.with_suffix('.界址点成果表.xlsx').exists()
        docx_ready=final.with_suffix('.地籍调查表.docx').exists()
        hashes_ok=True
        if recorded_deliv:
            req_keys=('dwg' if require_dwg else ('dwg' if 'dwg' in recorded_deliv else 'dxf'),'xlsx','docx')
            for dk in req_keys:
                meta=recorded_deliv.get(dk)
                if not meta:
                    hashes_ok=False;break
                fp=output/meta['rel']
                if not fp.is_file() or hashlib.sha256(fp.read_bytes()).hexdigest()!=meta.get('sha256'):
                    hashes_ok=False;break
        if (_CONFIG.get('resume',True) and saved.get('fingerprint')==job['fingerprint']
                and cad_ready and xlsx_ready and docx_ready and hashes_ok
                and previous.get('status') in ('ok','review')):
            return {**previous,'cached':True,'seconds':time.perf_counter()-start}
        if saved.get('fingerprint')!=job['fingerprint'] and (final.exists() or final_dwg.exists()):
            archive=output/'旧版归档'/str(saved.get('fingerprint','unknown'))[:16]
            archive.mkdir(parents=True,exist_ok=True)
            for suffix in ('.dwg','.dxf','.png','.prj','.界址点.csv','.界址点成果表.xlsx','.地籍调查表.docx','.问题说明.txt'):
                old=final.with_suffix(suffix)
                if old.exists():os.replace(old,archive/old.name)
            os.replace(record,archive/(job['stem']+'.记录.json'))
    elif final.exists() or final_dwg.exists():
        return {**result,'error':'输出目录存在未登记的同名图纸，请更换目录。','seconds':0}
    log=output/'日志'/(job['stem']+'.log')
    with log.open('w',encoding='utf-8') as stream,redirect_stdout(stream),redirect_stderr(stream):
      try:
        import shp_to_dxf as cad
        dataset=_dataset(_CONFIG['sources'][job['source_index']]);profile=_profile(_CONFIG['sources'][job['source_index']])
        if job['oid'] not in dataset.by_oid:raise ValueError('该源FID几何无效或为空，未作自动修复。')
        cache=output/'.工作缓存';cache.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='parcel_',dir=cache) as temporary:
            if not Path(temporary).resolve().is_relative_to(cache.resolve()):raise ValueError('工作缓存路径超出指定成果目录。')
            current=_convert(job,dataset,profile,Path(temporary))
            if current is None:return {**result,'status':'cancelled','error':'已停止','seconds':time.perf_counter()-start}
            path=current['path'];layout=current['layout'];audit=current['audit']
            draft_error=current.get('draft_error')
            if draft_error:
                _,frame=cad.map_frame(dataset.by_oid[job['oid']]['geometry'],profile,layout['scale'])
                unit=layout['scale']/1000
                doc=cad.ezdxf.readfile(path)
                if not doc.layers.has_entry('DRAFT_NOTE'):doc.layers.new('DRAFT_NOTE',dxfattribs={'color':1})
                cad.add_text(doc.modelspace(),'待人工修改：自动检查未通过，详见同名问题说明',
                    (frame.bounds[0]+80*unit,frame.bounds[3]+3*unit),2.1*unit,'DRAFT_NOTE','CJK',0)
                doc.saveas(path)
                layout['draft_notice']='自动检查未通过；保留当前图，必须人工修改后使用。'
                audit['error']=draft_error
            if _CONFIG.get('previews',True):
                from rendering import render_dxf
                render_dxf(path,int(_CONFIG.get('preview_dpi',180)))
            extras_cfg=_CONFIG.get('export_extras') or {}
            djdcb_cfg=_CONFIG.get('djdcb') or {}
            need_inner_png=bool(extras_cfg.get('export_inner_png')) or (
                str(djdcb_cfg.get('engine') or 'template')=='standard'
                and bool(djdcb_cfg.get('include_sketch_map'))
                and str(djdcb_cfg.get('sketch_map_mode') or 'inner_frame')=='inner_frame'
            )
            inner_png_tmp=None
            if need_inner_png:
                from rendering import render_dxf_inner_frame_hd
                inner_png_tmp=render_dxf_inner_frame_hd(path,out_png_path=path.with_name(path.stem+'_框内.png'))
            pdf_paper=str(extras_cfg.get('export_vector_pdf') or 'off').strip().upper()
            if pdf_paper in ('A4','A3'):
                from rendering import render_dxf_vector_pdf
                render_dxf_vector_pdf(path,out_pdf_path=path.with_suffix('.pdf'),paper=pdf_paper)
            # 从最终落盘 DXF 回读实际可见点号，建立严格闭环的最终显示清单（应有 = 有字 + 策略隐号 + 布局未放），不改动图面布局
            import ezdxf as _ezdxf_final
            thin_audit=audit.get('dense_j_label_thinning') or {}
            hidden_j_names=set(thin_audit.get('hidden_names') or ())
            planned_j_names={p['key'][6:] for p in layout['placements'] if p['key'].startswith('point:')}
            try:
                final_doc=_ezdxf_final.readfile(str(path))
                visible_j_names={
                    str(ent.dxf.text or '').strip()
                    for ent in final_doc.modelspace().query('TEXT')
                    if str(ent.dxf.layer or '')=='POINT_LABEL' and str(ent.dxf.text or '').strip()
                }
            except Exception:
                visible_j_names=planned_j_names-hidden_j_names
            unplaced_reasons={f['key'][6:]: f.get('reason','') for f in layout.get('unplaced') or () if f.get('key','').startswith('point:')}
            protected_j_names=set(thin_audit.get('mandatory_names') or ())
            for p in current['points']:
                if p.get('junction_required'):
                    protected_j_names.add(str(p['name']))
            if current['points']:
                protected_j_names.add(str(current['points'][0]['name']))
            manifest_points=[]
            for p in current['points']:
                nm=str(p['name'])
                is_vis=nm in visible_j_names
                is_hid=(not is_vis) and (nm in hidden_j_names)
                if is_vis:
                    st_str,rsn='visible',''
                elif is_hid:
                    st_str,rsn='hidden_by_policy','dense_j_thinning'
                else:
                    st_str,rsn='unplaced',unplaced_reasons.get(nm,'layout_unplaced')
                manifest_points.append({
                    'name':nm,'part':int(p.get('part',0)),'ring':int(p.get('ring',0)),
                    'xy':[float(p['xy'][0]),float(p['xy'][1])],'protected':nm in protected_j_names,
                    'layout_placed':nm in planned_j_names,'visible_in_dxf':is_vis,'status':st_str,'reason':rsn,
                })
            vis_cnt=sum(1 for x in manifest_points if x['status']=='visible')
            hid_cnt=sum(1 for x in manifest_points if x['status']=='hidden_by_policy')
            unp_cnt=sum(1 for x in manifest_points if x['status']=='unplaced')
            display_manifest={
                'expected_count':len(manifest_points),
                'visible_count':vis_cnt,
                'hidden_count':hid_cnt,
                'unplaced_count':unp_cnt,
                'count_balanced':(len(manifest_points)==vis_cnt+hid_cnt+unp_cnt),
                'points':manifest_points,
            }
            groups=layout['owner_groups'];missing=len(current['points'])-layout['point_labels_placed']
            needs_review=missing>0 or groups['targets_covered']<groups['targets_expected']
            result.update(status='failed' if draft_error else 'review' if needs_review else 'ok',
                J_placed=layout['point_labels_placed'],J_visible=vis_cnt,J_hidden=hid_cnt,J_unplaced=unp_cnt,
                J_expected=len(current['points']),
                mandatory_J=audit['mandatory_J'],dividers=len(layout.get('final_display_separators',[])),owner_covered=groups['targets_covered'],
                owner_expected=groups['targets_expected'],scale=layout['scale'],circle_overlaps=audit['circle_overlaps'],
                red_crossings=audit['red_crossings'],neighbor_count=current['neighbor_count'],
                attempts=current['attempts'],phase_seconds=current.get('phase_seconds') or {},cached=False)
            if draft_error:result.update(draft_saved=True,error=draft_error,error_summary='已保留待人工修改图：'+failure_summary(draft_error))
            if draft_error or needs_review:
                path.with_suffix('.问题说明.txt').write_text('\n'.join([
                    '宗地：'+job['parcel_id'],'源FID：'+str(job['oid']),
                    '状态：'+('自动检查未通过，当前图仅供人工修改' if draft_error else '需复核'),
                    draft_error or '',
                    *[f['key']+'：'+f['reason'] for f in layout['unplaced']],
                    '所有真实界址点与点圈保留；省略文字不重新编号。详情和坐标见界址点CSV及记录JSON。']),encoding='utf-8')
            path.with_suffix('.prj').write_text(dataset.crs['wkt'],encoding='utf-8')
            with path.with_suffix('.界址点.csv').open('w',encoding='utf-8-sig',newline='') as file:
                writer=csv.writer(file);writer.writerow(['J号','东坐标','北坐标','部件','环号','三交必设','图上已放','策略隐号'])
                for p,mp in zip(current['points'],manifest_points):
                    writer.writerow([p['name'],*p['xy'],p['part'],p['ring'],p.get('junction_required',False),mp['visible_in_dxf'],mp['status']=='hidden_by_policy'])
            from jzd_xlsx import write_jzd_xlsx
            from settings import owner_text as _owner_text
            from shp_to_dxf import field_value as _field_value
            main_feat=dataset.by_oid[job['oid']]
            tpl_report=layout.get('template') if isinstance(layout.get('template'),dict) else {}
            header_area=tpl_report.get('header_area') or layout.get('header_area') or {}
            geom=main_feat.get('geometry') if isinstance(main_feat,dict) else None
            adapter_meta=(_CONFIG.get('adapter_meta') or {}).get(str(job['oid'])) or (_CONFIG.get('adapter_meta') or {}).get(job['oid']) or {}
            area_mode=str(((_CONFIG.get('adapter') or {}).get('area_mode') or 'geometry')).lower()
            if area_mode=='attribute' and adapter_meta.get('final_area') is not None:
                parcel_area=float(adapter_meta['final_area'])
            elif header_area.get('value_m2') is not None:
                parcel_area=float(header_area['value_m2'])
            else:
                parcel_area=geom.area if geom is not None else 0.0
            parcel_owner=str(adapter_meta.get('owner_name') or '').strip() or (_owner_text(main_feat,profile) if isinstance(profile,dict) and 'fields' in profile and isinstance(main_feat,dict) and 'attributes' in main_feat else '')
            jzd_cfg=_CONFIG.get('jzd_table') or {}
            jzd_info=write_jzd_xlsx(path.with_suffix('.界址点成果表.xlsx'),current['points'],
                parcel_id=job['parcel_id'],owner=parcel_owner,area=parcel_area,
                coord_decimals=int(jzd_cfg.get('coord_decimals',2)),
                edge_decimals=int(jzd_cfg.get('edge_decimals',2)),
                preparer=str(jzd_cfg.get('preparer','') or ''),
                reviewer=str(jzd_cfg.get('reviewer','') or ''),
                table_date=str(jzd_cfg.get('table_date','') or ''),
                building_footprint_m2=str(adapter_meta.get('building_footprint_m2') or ''),
                show_building_footprint=bool(jzd_cfg.get('show_building_footprint',False)))
            result['jzd_table_pages']=jzd_info['pages']
            from djdcb_docx import build_neighbor_segments_and_four_sides,write_djdcb_docx
            from qa_audit import run_readonly_qa
            from settings import boundary_owner_text as _boundary_owner_text
            from source_adapter import compute_robust_four_sides_with_candidates
            from topology_clean import compute_visual_four_sides
            djdcb_cfg=_CONFIG.get('djdcb') or {}
            draw_opts=_CONFIG.get('drawing_options') or {}
            uncovered_lbl=str(draw_opts.get('uncovered_owner_label') or '国有土地').strip() or '国有土地'
            attrs=main_feat.get('attributes') if isinstance(main_feat,dict) else {}
            attrs=attrs if isinstance(attrs,dict) else {}
            nb_feats=[]
            own_fn=(lambda f:_boundary_owner_text(f,profile)) if isinstance(profile,dict) and 'fields' in profile else (lambda f:uncovered_lbl)
            anchor_j1=bool(djdcb_cfg.get('anchor_j1',False))
            if geom is not None and hasattr(dataset,'neighbors_in_frame'):
                nb_feats=dataset.neighbors_in_frame(geom.buffer(max(5.0,float(profile.get('drawing',{}).get('adjacency_tolerance_m',0.01))*10)))
                sign_rows,_=build_neighbor_segments_and_four_sides(
                    current['points'],job['oid'],geom,nb_feats,own_fn,context=current.get('context'),anchor_j1=anchor_j1)
                auto_sides,four_sides_candidates=compute_robust_four_sides_with_candidates(current['points'],job['oid'],geom,nb_feats,own_fn,context=current.get('context'))
                if str(draw_opts.get('four_sides_mode') or 'robust').lower()=='visual_normal':
                    nb_only=[f for f in nb_feats if f.get('oid')!=job['oid']]
                    auto_sides=compute_visual_four_sides(geom,nb_only,owner_fn=own_fn,fallback_sides=auto_sides,uncovered_label=uncovered_lbl)
            else:
                sign_rows,auto_sides,four_sides_candidates=[],{'north':'','east':'','south':'','west':''},{}
            manual_sides=adapter_meta.get('manual_four_sides') or {}
            effective_manual={
                'north':str(manual_sides.get('north') or attrs.get('ZDSZB') or '').strip(),
                'east':str(manual_sides.get('east') or attrs.get('ZDSZD') or '').strip(),
                'south':str(manual_sides.get('south') or attrs.get('ZDSZN') or '').strip(),
                'west':str(manual_sides.get('west') or attrs.get('ZDSZX') or '').strip(),
            }
            four_sides={
                'north':effective_manual['north'] or auto_sides['north'],
                'east':effective_manual['east'] or auto_sides['east'],
                'south':effective_manual['south'] or auto_sides['south'],
                'west':effective_manual['west'] or auto_sides['west'],
            }
            raw_survey_date=djdcb_cfg.get('survey_date')
            survey_date=str(raw_survey_date if raw_survey_date is not None else '').strip()
            djdcb_engine=str(djdcb_cfg.get('engine') or 'template').strip().lower()
            if djdcb_engine=='standard':
                from qjdcb_standard_docx import write_standard_qjdcb_docx
                sketch_png=inner_png_tmp if (inner_png_tmp is not None and inner_png_tmp.is_file()) else (path.with_suffix('.png') if path.with_suffix('.png').is_file() else None)
                meta_for_doc=dict(adapter_meta)
                meta_for_doc.setdefault('preparer',str(jzd_cfg.get('preparer','') or ''))
                meta_for_doc.setdefault('reviewer',str(jzd_cfg.get('reviewer','') or ''))
                meta_for_doc.setdefault('table_date',str(jzd_cfg.get('table_date','') or ''))
                djdcb_info=write_standard_qjdcb_docx(
                    path.with_suffix('.地籍调查表.docx'),current['points'],
                    parcel_id=job['parcel_id'],owner=parcel_owner,area=parcel_area,scale=layout.get('scale',1000),
                    zl=str(adapter_meta.get('location') or attrs.get('ZL') or '').strip(),
                    tfh=str(attrs.get('TFH') or '').strip(),
                    four_sides=four_sides,sign_rows=sign_rows,main_geom=geom,
                    marker_type=str(djdcb_cfg.get('marker_type') or '无标志'),
                    line_type=str(djdcb_cfg.get('line_type') or '两点连线'),
                    line_pos=str(djdcb_cfg.get('line_pos') or '中'),
                    survey_unit=str(djdcb_cfg.get('survey_unit') or '').strip(),
                    survey_date=survey_date,
                    coord_decimals=int(jzd_cfg.get('coord_decimals',2)),
                    edge_decimals=int(jzd_cfg.get('edge_decimals',2)),
                    png_path=sketch_png,meta=meta_for_doc,
                    todo_mode=str(djdcb_cfg.get('todo_mode') or 'blank'),
                    include_sketch_map=bool(djdcb_cfg.get('include_sketch_map',False)),
                    include_jzd_appendix=bool(djdcb_cfg.get('include_jzd_appendix',False)),
                )
            else:
                djdcb_info=write_djdcb_docx(path.with_suffix('.地籍调查表.docx'),current['points'],
                    parcel_id=job['parcel_id'],owner=parcel_owner,area=parcel_area,scale=layout.get('scale',1000),
                    zl=str(adapter_meta.get('location') or attrs.get('ZL') or '').strip(),
                    tfh=str(attrs.get('TFH') or '').strip(),
                    four_sides=four_sides,sign_rows=sign_rows,main_geom=geom,
                    marker_type=str(djdcb_cfg.get('marker_type') or '无标志'),
                    line_type=str(djdcb_cfg.get('line_type') or '两点连线'),
                    survey_unit=str(djdcb_cfg.get('survey_unit') or '').strip(),
                    survey_date=survey_date,
                    edge_decimals=int(jzd_cfg.get('edge_decimals',2)))
            result['djdcb_jzbs_pages']=djdcb_info['jzbs_pages']
            result['parcel_area']=round(float(parcel_area),2)
            result['parcel_owner']=parcel_owner
            result['four_sides']=four_sides
            qa_report=run_readonly_qa(
                geom,current['points'],layout,nb_feats,own_fn,
                paper_tolerance_mm=float(_CONFIG.get('paper_tolerance_mm',5.0)),
                coord_decimals=int(jzd_cfg.get('coord_decimals',2)),
                edge_decimals=int(jzd_cfg.get('edge_decimals',2)),
                four_sides=four_sides,four_sides_candidates=four_sides_candidates,manual_sides=effective_manual,
                visible_point_names=visible_j_names)
            result['qa_warning_count']=len(qa_report.get('warnings') or [])
            for suffix in ('.dxf','.prj','.png','.pdf','.界址点.csv','.界址点成果表.xlsx','.地籍调查表.docx','.问题说明.txt'):
                source=path.with_suffix(suffix)
                if source.exists():os.replace(source,final.with_suffix(suffix))
            if extras_cfg.get('export_inner_png') and inner_png_tmp is not None and inner_png_tmp.is_file():
                os.replace(inner_png_tmp,final.with_name(final.stem+'_框内.png'))
            from rust_accel import clear_transient_caches
            clear_transient_caches()
            deliverables={'dxf':_file_meta(final)}
            for dkey,dsuf in (('xlsx','.界址点成果表.xlsx'),('docx','.地籍调查表.docx')):
                fp=final.with_suffix(dsuf)
                if fp.is_file():deliverables[dkey]=_file_meta(fp)
            result['seconds']=time.perf_counter()-start
            payload={'result':result,'fingerprint':job['fingerprint'],'source':str(dataset.path),'profile':profile,
                'source_hashes':_CONFIG['source_hashes'][job['source_index']],'dxf_sha256':deliverables['dxf']['sha256'],
                'deliverables':deliverables,'qa':qa_report,'display_manifest':display_manifest,
                'audit':audit,'points':current['points'],'refinement':current['refinement'],'layout':layout}
            record.write_text(json.dumps(payload,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
      except Exception as error:
        traceback.print_exc();result.update(error=str(error),error_summary=failure_summary(error),seconds=time.perf_counter()-start)
    return result


def _geometry_complexity(geometry):
    """Cheap scheduling estimate; never changes parcel numbering or search budgets."""
    from shapely import get_num_coordinates
    return int(get_num_coordinates(geometry))


def run_batch(config,progress=None,cancel=None):
    from parcel_dataset import source_hashes
    from gallery_view import write_gallery
    from simple_export import export_simple_package, find_dwg_converter
    from source_adapter import prepare_run_dataset
    config=dict(config);output=Path(config['output']).resolve();config['output']=str(output)
    if not 1<=int(config.get('workers',recommended_workers()))<=recommended_workers():raise ValueError('并行进程数应在1至（CPU核心数-1）×2之间。')
    if not 100<=int(config.get('preview_dpi',180))<=600:raise ValueError('预览DPI应在100至600之间。')
    if not 0<=float(config.get('paper_tolerance_mm',5))<=30:raise ValueError('抽稀纸面尺度应在0至30毫米之间。')
    template=Path(config.get('template') or (resource_root()/'data/模板.dxf')).resolve()
    if not template.is_file():raise ValueError('DXF模板不存在。')
    config['template']=str(template)
    require_dwg=bool(config.get('require_dwg',True))
    accore_path=config.get('accoreconsole_path')
    if require_dwg and not find_dwg_converter(accore_path)[1]:
        raise RuntimeError('未找到内置 ODA 转换引擎或本机 AutoCAD（accoreconsole.exe），无法生成 AutoCAD 2004 DWG 文件。请在高级设置中指定转换器路径。')
    output.mkdir(parents=True,exist_ok=True)
    for name in ('记录','日志'):(output/name).mkdir(exist_ok=True)
    adapted_cfg,adapter_meta,adapter_summary=prepare_run_dataset(config,output/'.工作缓存'/'adapter')
    config=adapted_cfg
    config['adapter_meta']=adapter_meta
    j1_src=str((config.get('adapter') or {}).get('j1_anchor_source') or '').strip()
    if j1_src:
        from thinning_strategies import load_j1_anchor_points
        config['_j1_anchors']=load_j1_anchor_points(j1_src,encoding=str((config.get('adapter') or {}).get('j1_anchor_encoding') or 'auto'))
    else:
        config['_j1_anchors']=[]
    config['source_hashes']=[source_hashes(source['path']) for source in config['sources']]
    engine=engine_digest();jobs=[];invalid=[];complexity={}
    template_hash=hashlib.sha256(template.read_bytes()).hexdigest()
    explicit=config.get('targets')
    for source_index,source in enumerate(config['sources']):
        dataset=_dataset(source);invalid.extend({'source':source['path'],**row} for row in dataset.invalid)
        if explicit is not None:targets=[t for t in explicit if t['source_index']==source_index]
        else:
            ids=source.get('oids')
            if isinstance(ids,str):ids=parse_oids(ids)
            targets=[{'source_index':source_index,'oid':oid} for oid in (ids if ids is not None else dataset.by_oid)]
        for target in targets:
            feature=dataset.by_oid.get(target['oid'])
            complexity[source_index,target['oid']]=_geometry_complexity(feature['geometry']) if feature else 0
            code=str(feature['attributes'].get(source['fields']['parcel_id']) or target['oid']) if feature else str(target['oid'])
            number=target.get('number',len(jobs)+1)
            safe=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',code).strip(' .')[:80]
            stem=target.get('stem') or '%03d_src%04d_%s'%(number,target['oid'],safe)
            if Path(stem).name!=stem or not stem or len(str(output/(stem+'.dxf')))>240:
                raise ValueError('输出文件名或路径过长，请更换较短的输出目录。')
            parcel_meta=adapter_meta.get(target['oid']) or adapter_meta.get(str(target['oid'])) or {}
            j1_hash=hashlib.sha256(json.dumps(config.get('_j1_anchors') or [],separators=(',',':')).encode()).hexdigest() if config.get('_j1_anchors') else ''
            fingerprint=hashlib.sha256(json.dumps({
                'engine':engine,'source':config['source_hashes'][source_index],
                'fields':source['fields'],'encoding':source.get('encoding'),'template':template_hash,
                'scale':config.get('template_base_scale',4000),'thinning':config.get('paper_tolerance_mm',5),
                'dpi':config.get('preview_dpi',180),'previews':config.get('previews',True),
                'jzd_table':config.get('jzd_table') or {},'djdcb':config.get('djdcb') or {},
                'dxf_title_block':config.get('dxf_title_block') or {},
                'drawing_options':config.get('drawing_options') or {},
                'export_extras':config.get('export_extras') or {},
                'require_dwg':require_dwg,'adapter':config.get('adapter') or {},
                'adapter_meta':parcel_meta,'j1_anchors_hash':j1_hash,
            },sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            jobs.append({'number':number,'source_index':source_index,'source':str(dataset.path),'oid':target['oid'],
                'parcel_id':code,'stem':stem,'fingerprint':fingerprint})
    jobs.sort(key=lambda j:j['number'])
    if not jobs:raise ValueError('没有可生成的宗地。')
    if len({job['stem'] for job in jobs})!=len(jobs):raise ValueError('目标文件名重复，请检查FID选择。')
    (output/'出图设置.json').write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
    context=multiprocessing.get_context('spawn');stop=context.Event()
    results=[];start=time.perf_counter()
    # Numerical libraries get one thread per process; CPU parallelism is here.
    for variable in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'):os.environ[variable]='1'
    workers=min(int(config.get('workers',recommended_workers())),len(jobs))
    last_prog_write=0.0
    prog_path=output/'批次进度.json'
    prog_tmp=output/'.批次进度.json.tmp'
    def _flush_progress(force=False):
        nonlocal last_prog_write
        now=time.perf_counter()
        if not force and (now-last_prog_write)<0.8:
            return
        prog_tmp.write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
        os.replace(prog_tmp,prog_path)
        last_prog_write=now
    with ProcessPoolExecutor(max_workers=workers,mp_context=context,initializer=_initialize,initargs=(config,stop)) as pool:
        scheduled=sorted(jobs,key=lambda job:(-complexity[job['source_index'],job['oid']],job['number']))
        futures={pool.submit(_run_case,job):job for job in scheduled}
        pending=set(futures)
        while pending:
            if cancel is not None and cancel.is_set():stop.set()
            completed,pending=wait(pending,timeout=.25,return_when=FIRST_COMPLETED)
            for future in completed:
                try:result=future.result()
                except Exception as error:result={**futures[future],'status':'failed','error':str(error),'seconds':0}
                if result['status']=='failed':result.setdefault('error_summary',failure_summary(result.get('error','')))
                results.append(result)
                _flush_progress(force=not pending)
                if progress:progress({'done':len(results),'total':len(jobs),'result':result,'seconds':time.perf_counter()-start})
    _flush_progress(force=True)
    changed=[source['path'] for i,source in enumerate(config['sources']) if source_hashes(source['path'])!=config['source_hashes'][i]]
    summary={'requested':len(jobs),'generated':sum(r['status'] in ('ok','review') for r in results),
        'review':sum(r['status']=='review' for r in results),'failed':sum(r['status']=='failed' for r in results),
        'cancelled':sum(r['status']=='cancelled' for r in results),'workers':workers,'seconds':time.perf_counter()-start,
        'sum_case_seconds':sum(r['seconds'] for r in results),'invalid_source_rows':invalid,'changed_source_files':changed,
        'engine_digest':engine,'all_annotations_complete':all(r['status']=='ok' for r in results),
        'J_unplaced':sum(r.get('J_expected',0)-r.get('J_placed',0) for r in results),
        'owners_unplaced':sum(r.get('owner_expected',0)-r.get('owner_covered',0) for r in results)}
    summary['draft_saved']=sum(bool(r.get('draft_saved')) for r in results)
    summary['adapter']=adapter_summary
    if require_dwg or config.get('simple_export',True):
        delivery=export_simple_package(
            output,results,
            simple_dir=config.get('simple_output_dir'),
            accoreconsole=accore_path,
            require_dwg=require_dwg,
            remove_dxf=require_dwg,
        )
        summary['simple_export']=delivery
        summary['delivery_audit']=delivery
        summary['seconds']=time.perf_counter()-start
        # 将最终 DWG 哈希同步回记录，保证后续续跑检验真实 DWG 完整性
        for r in results:
            rec_p=output/'记录'/(r['stem']+'.json')
            dwg_p=output/(r['stem']+'.dwg')
            if rec_p.is_file() and dwg_p.is_file():
                rec_data=json.loads(rec_p.read_text(encoding='utf-8'))
                deliv=rec_data.setdefault('deliverables',{})
                deliv['dwg']=_file_meta(dwg_p)
                if require_dwg and not (output/(r['stem']+'.dxf')).is_file():
                    deliv.pop('dxf',None)
                    rec_data.pop('dxf_sha256',None)
                rec_p.write_text(json.dumps(rec_data,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    extras_cfg=config.get('export_extras') or {}
    if extras_cfg.get('export_pdf_bundle'):
        from export_extras import build_pdf_print_bundle
        pdf_entries=[
            (r.get('parcel_id') or r.get('stem'), output/(r['stem']+'.pdf'))
            for r in sorted(results,key=lambda x:x['number'])
            if r.get('status') in ('ok','review') and (output/(r['stem']+'.pdf')).is_file()
        ]
        if pdf_entries:
            summary['pdf_bundle']=build_pdf_print_bundle(pdf_entries,output/'宗地图批量打印合集.pdf')
    if extras_cfg.get('export_summary_xlsx'):
        from export_extras import write_batch_summary_xlsx
        sum_rows=[]
        for r in sorted(results,key=lambda x:x['number']):
            fs=r.get('four_sides') or {}
            sum_rows.append({
                '序号':r.get('number'),
                '源FID':r.get('oid'),
                '宗地代码':r.get('parcel_id',''),
                '权利人':r.get('parcel_owner',''),
                '宗地面积_m2':r.get('parcel_area',''),
                '比例尺':f"1:{r['scale']}" if r.get('scale') else '',
                '状态':r.get('status',''),
                '界址点数':r.get('J_expected',''),
                '图上J数':r.get('J_visible',r.get('J_placed','')),
                '策略隐号数':r.get('J_hidden',0),
                '质检告警数':r.get('qa_warning_count',0),
                '北至':fs.get('north',''),
                '东至':fs.get('east',''),
                '南至':fs.get('south',''),
                '西至':fs.get('west',''),
                '耗时_秒':round(float(r.get('seconds') or 0),2),
                '备注':r.get('error_summary') or r.get('error') or '',
            })
        summary['summary_xlsx']=write_batch_summary_xlsx(sum_rows,output/'批次汇总核对表.xlsx')
    (output/'批次摘要.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    lists=[];issues=[];junctions=[]
    for warn in adapter_summary.get('area_warnings') or []:
        issues.append({'序号':0,'源FID':warn.get('oid'),'项目':'面积差告警('+str(warn.get('parcel_id'))+')',
            '原因':f"几何面积 {warn.get('geom_area')} m² 与属性面积 {warn.get('attr_area')} m² 相差 {warn.get('diff_pct')}%"})
    for warn in adapter_summary.get('overlap_warnings') or []:
        issues.append({'序号':0,'源FID':warn.get('neighbor_oid'),'项目':'邻宗叠置超限裁切',
            '原因':warn.get('note') or f"重叠 {warn.get('overlap_area_m2')} m²"})
    for result in sorted(results,key=lambda r:r['number']):
        lists.append({'序号':result['number'],'源SHP':Path(result['source']).name,'源FID':result['oid'],'宗地代码':result['parcel_id'],
            '状态':result['status'],'图上J':result.get('J_visible',result.get('J_placed')),'策略隐号':result.get('J_hidden',0),'候选J':result.get('J_expected'),'三交必设J':result.get('mandatory_J'),
            '分界线':result.get('dividers'),'临边已放':result.get('owner_covered'),'临边应放':result.get('owner_expected'),
            '点圈相交对':result.get('circle_overlaps'),'引线交红线次数':result.get('red_crossings'),'耗时秒':round(result['seconds'],2),'文件':result['stem']})
        if result['status'] not in ('ok','review'):
            issues.append({'序号':result['number'],'源FID':result['oid'],'项目':'已保留人工修改图' if result.get('draft_saved') else '生成失败或停止','原因':result.get('error','')})
            if not result.get('draft_saved'):continue
        payload=json.loads((output/'记录'/(result['stem']+'.json')).read_text(encoding='utf-8'))
        for failure in payload['layout']['unplaced']:
            issues.append({'序号':result['number'],'源FID':result['oid'],'项目':failure['key'],'原因':failure['reason']})
        for warn in (payload.get('qa') or {}).get('warnings') or []:
            issues.append({'序号':result['number'],'源FID':result['oid'],'项目':warn['item'],'原因':warn['reason']})
        for transition in payload['audit']['transitions']:
            junctions.append({'序号':result['number'],'源FID':result['oid'],'J':transition['J'],
                '东坐标':transition['anchor'][0],'北坐标':transition['anchor'][1],'相邻源FID':str(transition['neighbor_oids'])})
    for name,rows in [('出图清单.csv',lists),('问题清单.csv',issues),('分界与J对照.csv',junctions)]:
        with (output/name).open('w',encoding='utf-8-sig',newline='') as stream:
            if rows:
                writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
            else:stream.write('本轮无对应项目\n')
    write_gallery(output,results,summary,config.get('inline_images',True))
    return {'summary':summary,'results':results,'output':str(output)}
