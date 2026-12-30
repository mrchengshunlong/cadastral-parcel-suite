"""Regression checks for the user's 2026-10-23 full batch feedback."""
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'code'))
import batch_engine
import labeling
import shp_to_dxf as cad
from shapely.geometry import Point, Polygon, box
from shapely.strtree import STRtree


class FeedbackTests(unittest.TestCase):
    def test_owner_scene_cache_reuses_only_static_geometry(self):
        from owner_groups import _routing_scene
        geometry=Polygon(box(0,0,30,30).exterior.coords,[box(10,10,20,20).exterior.coords])
        base=[geometry.boundary.buffer(.15),Point(10,10).buffer(.5)]
        points=[{'name':'J1','xy':(10,10),'part':0,'ring':1}]
        member={'key':'owner:1:0','part':0,'ring':1,'representative_point':(15,15)}
        cache={};_routing_scene([member],base,[],[],geometry,points,{'J1':1},1,.4,cache)
        original=cache['buffers'][0]
        fixed=[labeling.PlacedLabel('fixed','fixed',(25,25),2,2,0,box(24,24,26,26),None,0)]
        cached=_routing_scene([member],base,fixed,[],geometry,points,{'J1':1},1,.4,cache)
        direct=_routing_scene([member],base,fixed,[],geometry,points,{'J1':1},1,.4)
        self.assertIs(cache['buffers'][0],original)
        self.assertEqual([g.wkb for g in cached[0][member['key']][0]],[g.wkb for g in direct[0][member['key']][0]])
        self.assertEqual([g.wkb for g in cached[2]],[g.wkb for g in direct[2]])
        self.assertEqual(cached[0][member['key']][1],direct[0][member['key']][1])

    def test_coincident_owner_heads_split_without_repeating_the_same_cluster(self):
        from owner_groups import consolidate_owner_labels
        geometry=Polygon(box(0,0,20,20).exterior.coords,[box(5,5,15,15).exterior.coords])
        bounds=box(-10,-10,30,30);hole=box(5,5,15,15)
        requests=[labeling.LabelRequest('owner:1:'+str(i),'甲村',(10,10),2,4,110,
            allowed_region=hole,allow_leader=False,max_distance=10) for i in range(3)]
        specs={r.key:{'peripheral':True,'region':{'geometry':hole},'part':0,'ring':1,
            'lines':['甲村'],'height':2,'oid':1} for r in requests}
        profile=cad.load_profile('profiles/j40_trial.json')
        _,_,failures,report,_=consolidate_owner_labels(requests,specs,[],[],
            [geometry.boundary,bounds.buffer(1)],geometry,[],{},bounds,1,profile,
            lambda text,height:len(text)*height)
        self.assertEqual(len(failures),3)
        self.assertEqual(report['targets_covered'],0)
        self.assertLessEqual(len(report['decisions']),2)

    def test_extended_context_has_identical_buffers_and_obstacle_indices(self):
        base=[box(0,0,3,3),Point(5,5).buffer(.5)]
        extra=[box(-3,-3,-1,-1)]
        extended=labeling.LayoutContext(base,.4).extend(extra)
        direct=labeling.LayoutContext(base+extra,.4)
        extended.require_match(base+extra,.4)
        self.assertEqual([g.wkb for g in extended.buffered],[g.wkb for g in direct.buffered])
        self.assertIs(extended.obstacles[0],base[0])

    def test_independent_dxf_audit_rejects_J_inside_its_ring(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/'inside.dxf';geometry=box(0,0,10,10)
            doc=cad.new_document();model=doc.modelspace()
            cad.write_rings(model,geometry,'PARCEL_BOUNDARY',0)
            cad.add_text(model,'J1',(5,5),1,'POINT_LABEL','LATIN')
            doc.saveas(path)
            layout={'scale':1000,'placements':[{'key':'point:J1','text':'J1','center':(5,5),
                'text_height_mm':1,'box':list(box(4,4,6,6).exterior.coords)}]}
            with self.assertRaisesRegex(ValueError,'对应环外侧'):
                batch_engine._audit(path,{'oid':0,'geometry':geometry},
                    [{'name':'J1','xy':(0,0),'part':0,'ring':0}],{'separator_transitions':[]},layout)

    def test_vector_unled_candidates_match_scalar_predicates_and_order(self):
        bounds=box(-8,-8,12,12);ring=box(0,0,8,8)
        obstacles=[ring.boundary.buffer(.05),Point(-2,-2).buffer(.4)]
        clearance=.2;buffered=[g.buffer(clearance) for g in obstacles];tree=STRtree(buffered)
        for no_leader_distance in (0,6):
            request=labeling.LabelRequest('J1','J1',(0,0),1,1.4,100,max_distance=6,
                allowed_region=ring.buffer(6).difference(ring),peripheral_ring=ring.exterior,
                allow_leader=False,no_leader_distance=no_leader_distance,preferred_centers=((-2,-2),))
            peers=[(3,0),(0,3)]
            expected=[]
            for distance,center in labeling._centers(request,clearance):
                rectangle=box(center[0]-.7,center[1]-.5,center[0]+.7,center[1]+.5)
                if not bounds.covers(rectangle) or not request.allowed_region.covers(rectangle) or ring.intersects(rectangle):continue
                if len(tree.query(rectangle,predicate='intersects')):continue
                if no_leader_distance and not labeling.near_anchor_association_valid(rectangle,request,peers,clearance):continue
                expected.append((distance,center,rectangle.wkb))
            actual=list(labeling._candidates(request,tree,buffered,bounds,clearance,peers))
            self.assertEqual([(p.distance,p.center,p.box.wkb) for p in actual],expected)

    def test_J_recovery_never_changes_the_associated_ring_or_allowed_region(self):
        ring=box(0,0,10,10);bounds=box(-8,-8,18,18)
        allowed=ring.buffer(6).difference(ring)
        request=labeling.LabelRequest('point:J1','J1',(0,0),2,2,100,max_distance=6,
            allow_leader=False,allowed_region=allowed,peripheral_ring=ring.exterior,no_leader_distance=6,
            association_group='boundary_points:0:0')
        obstacle=ring.boundary.buffer(.15)
        requests,placed,missing,_=cad.recover_point_labels([request],[],[{'key':request.key}],
            [obstacle],[],ring,bounds,.4,1)
        self.assertFalse(missing)
        self.assertIs(requests[0].allowed_region,allowed)
        self.assertIs(requests[0].peripheral_ring,request.peripheral_ring)
        self.assertFalse(Polygon(request.peripheral_ring).intersects(placed[0].box))
        self.assertLessEqual(Point(request.anchor).distance(Point(placed[0].center)),6)
        self.assertIsNone(placed[0].leader)

    def test_seeded_repacking_preserves_every_successful_label(self):
        bounds=box(-8,-8,8,8)
        requests=[labeling.LabelRequest(str(i),str(i),(0,i*2),1,1,100,max_distance=4,
                    allowed_region=bounds,allow_leader=False,preferred_centers=((0,i*2),)) for i in range(3)]
        seeded,_=labeling.layout_labels(requests[:2],[],bounds,.2)
        fitted,missing=labeling.layout_labels(requests,[],bounds,.2,improve_budget=100,initial_placements=seeded)
        self.assertFalse(missing)
        self.assertTrue({p.key for p in seeded}.issubset({p.key for p in fitted}))

    def test_user_authorized_eight_mm_fallback_stays_outside(self):
        ring=box(0,0,10,10);bounds=box(-11,-3,-6.5,3)
        request=labeling.LabelRequest('point:J1','J1',(0,0),1,2,100,max_distance=6,
            allow_leader=False,allowed_region=ring.buffer(6).difference(ring),peripheral_ring=ring.exterior,
            no_leader_distance=6,association_group='boundary_points:0:0')
        profile=cad.load_profile('profiles/j40_trial.json')
        requests,placed,missing,report=cad.recover_point_labels([request],[],[{'key':request.key}],[],[],
            ring,bounds,.2,1,specs={request.key:{'height':1}},profile=profile)
        self.assertFalse(missing)
        self.assertLessEqual(Point(request.anchor).distance(Point(placed[0].center)),8)
        self.assertGreater(Point(request.anchor).distance(Point(placed[0].center)),6)
        self.assertFalse(ring.intersects(placed[0].box))
        self.assertIs(requests[0].peripheral_ring,request.peripheral_ring)

    def test_circle_overlap_alone_does_not_require_review(self):
        with tempfile.TemporaryDirectory() as temporary:
            output=Path(temporary);(output/'记录').mkdir();(output/'日志').mkdir()
            dataset=SimpleNamespace(by_oid={0:{}},crs={'wkt':'test projection'},path=output/'source.shp')
            config={'output':str(output),'sources':[{}],'source_hashes':[{}],'previews':False}
            job={'oid':0,'number':1,'source_index':0,'source':str(dataset.path),'parcel_id':'test','stem':'test','fingerprint':'test'}
            def convert(job,dataset,profile,working):
                path=working/'test.dxf';path.write_bytes(b'test drawing')
                return {'path':path,'points':[],'refinement':{},'neighbor_count':0,'attempts':[],
                    'audit':{'circle_overlaps':5,'mandatory_J':0,'red_crossings':0,'transitions':[]},
                    'layout':{'point_labels_placed':0,'placements':[],'scale':1000,'unplaced':[],
                              'owner_groups':{'targets_expected':0,'targets_covered':0}}}
            with patch.object(batch_engine,'_CONFIG',config),patch.object(batch_engine,'_STOP',threading.Event()),\
                 patch.object(batch_engine,'_dataset',return_value=dataset),patch.object(batch_engine,'_profile',return_value={}),\
                 patch.object(batch_engine,'_convert',side_effect=convert):
                result=batch_engine._run_case(job)
            self.assertEqual(result['status'],'ok',result.get('error'))
            self.assertEqual(result['circle_overlaps'],5)
            self.assertEqual(json.loads((output/'记录/test.json').read_text(encoding='utf-8'))['result']['status'],'ok')
