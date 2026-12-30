"""Regressions for observed double corners and short local owner branches."""
import json
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'code'))
import shp_to_dxf as cad
from control_rules import refine_control_points,complete_junctions
from owner_groups import consolidate_owner_labels,_tree_paths,_routing_scene,_interior_point
from labeling import LabelRequest
from validate_templates import inspect_point_symbols,inspect_owner_branches,source_junctions


def profile():
    result=cad.load_profile()
    overrides=json.loads((cad.ROOT/'profiles/j40_trial.json').read_text(encoding='utf-8'))
    for section in ('drawing','controls'): result[section].update(overrides[section])
    return result


class J40RulesTests(unittest.TestCase):
    def test_close_candidates_at_one_broad_corner_merge_without_editing_source(self):
        geometry=cad.Polygon([(0,0),(20,0),(20,18),(19.8,19),(19,20),(0,20)])
        before=geometry.wkb
        points,_=cad.make_control_points(geometry,0)
        refined,report=refine_control_points(points,geometry,[],1.5)
        self.assertLess(len(refined),len(points))
        self.assertTrue(report['candidate_rings_valid'])
        self.assertEqual(geometry.wkb,before)
        self.assertTrue(all(tuple(p['xy']) in list(geometry.exterior.coords) for p in refined))

    def test_small_rectangle_is_not_a_duplicate_corner(self):
        geometry=cad.Polygon([(0,0),(1,0),(1,1),(0,1)])
        points,_=cad.make_control_points(geometry,0)
        refined,_=refine_control_points(points,geometry,[],1.8)
        self.assertEqual(len(refined),4)

    def test_distinct_real_junctions_are_protected_even_when_very_close(self):
        geometry=cad.Polygon([(0,0),(20,0),(20,18),(19.8,19),(19,20),(0,20)])
        points,_=cad.make_control_points(geometry,0)
        junctions=[{'part':0,'ring':0,'anchor':xy,'neighbor_oids':[1,2]} for xy in [(20,18),(19.8,19)]]
        refined,_=refine_control_points(points,geometry,junctions,2)
        self.assertTrue(all(any(math.dist(p['xy'],j['anchor'])<1e-8 and p['junction_required'] for p in refined) for j in junctions))

    def test_a_tiny_returning_lip_defers_to_its_true_junction(self):
        geometry=cad.Polygon([(0,0),(100,0),(100,100),(70,90),(71,90),(69,60),(0,60)])
        points,_=cad.make_control_points(geometry,0)
        junction={'part':0,'ring':0,'anchor':(71,90),'neighbor_oids':[1,2]}
        refined,report=refine_control_points(points,geometry,[junction],1.8)
        self.assertTrue(any(p['xy']==(71,90) and p['junction_required'] for p in refined))
        self.assertFalse(any(p['xy']==(70,90) for p in refined))
        self.assertTrue(report['candidate_rings_valid'])

    def test_exact_contact_junction_can_be_inside_a_source_segment(self):
        geometry=cad.Polygon([(0,0),(20,0),(20,20),(0,20)])
        context={'contacts':[{'oid':oid,'part':0,'ring':0,'confirmed':True,'relation':'shared_edge',
            'contact_geometry':cad.LineString(coords)} for oid,coords in [(1,[(0,20),(8,20)]),(2,[(8,20),(20,20)])]],'junctions':[]}
        junctions=complete_junctions(geometry,context)
        self.assertEqual(len(junctions),1)
        self.assertIsNone(junctions[0]['source_vertex_index'])
        points,_=cad.make_control_points(geometry,0)
        refined,report=refine_control_points(points,geometry,junctions,1.8)
        self.assertTrue(report['derived_junctions'])
        self.assertEqual(refined[0]['xy'],(8,20))

    def test_uniform_symbol_sizes_are_independently_read_back(self):
        geometry=cad.Polygon([(0,0),(100,0),(100,100),(0,100)], [[(20,20),(20.5,20),(20.5,20.5),(20,20.5)]])
        points,_=cad.make_control_points(geometry,0)
        settings=profile()
        symbols,exceptions=cad.point_symbol_plan(points,geometry,10,settings)
        self.assertEqual(len({p['diameter_mm'] for p in symbols}),1)
        self.assertFalse(exceptions)
        document=cad.new_document(settings)
        for symbol in symbols: cad.add_point_symbol(document.modelspace(),symbol['xy'],10,settings,symbol)
        layout={'point_symbols':symbols,'tiny_hole_symbol_exceptions':[]}
        self.assertEqual(inspect_point_symbols(document,geometry,points,10,settings,layout),[])
        next(iter(document.modelspace().query('CIRCLE[layer=="JZD"]'))).dxf.radius*=1.2
        self.assertTrue(inspect_point_symbols(document,geometry,points,10,settings,layout))

    def _groups(self,positions,settings=None):
        holes=[[(x-1,49),(x+1,49),(x+1,51),(x-1,51)] for x in positions]
        geometry=cad.Polygon([(0,0),(100,0),(100,100),(0,100)],holes)
        requests,specs=[],{}
        for i,hole in enumerate(holes,1):
            key='owner:None:%d'%i
            region=cad.Polygon(hole)
            contact=region.boundary
            requests.append(LabelRequest(key,'国有土地',(positions[i-1],49),4,6,110,
                max_distance=30,association_geometry=contact,association_group='boundary_owners:0:%d'%i))
            specs[key]={'peripheral':True,'region':{'geometry':region},'part':0,'ring':i,
                'oid':None,'lines':['国有土地'],'height':2.3}
        result=consolidate_owner_labels(requests,specs,[],[],[geometry.boundary.buffer(.15)],geometry,[],{},
            cad.box(-10,-10,110,110),1,settings or profile(),lambda t,h:len(t)*h*.65)
        return geometry,result

    def test_close_same_name_holes_get_one_short_oblique_branch_tree(self):
        geometry,(requests,placed,missing,report,edges)=self._groups([40,46])
        self.assertFalse(missing)
        self.assertEqual(report['targets_covered'],2)
        self.assertEqual(len(placed),1)
        group=report['groups'][0]
        self.assertEqual(len(group['members']),2)
        self.assertTrue(all(p<=30 for p in group['path_lengths_mm']))
        self.assertEqual(len(_tree_paths(edges,group['root'],group['representative_points'])),2)
        for edge in edges:
            for a,b in zip(edge.coords,list(edge.coords)[1:]):
                self.assertGreaterEqual(abs(b[0]-a[0]),.15*math.dist(a,b))

    def test_same_name_chain_does_not_merge_across_whole_parcel(self):
        _,(_,_,_,report,_)=self._groups([20,35,50,65,80])
        self.assertGreater(len(report['groups']),1)
        self.assertTrue(all(g['max_target_span_mm']<=18 for g in report['groups']))

    def test_nearby_inner_state_labels_need_leaders_even_when_not_merged(self):
        settings=profile()
        settings['drawing']['owner_group_radius_mm']=1
        _,(_,placed,missing,report,edges)=self._groups([40,46],settings)
        self.assertFalse(missing)
        self.assertEqual(len(report['groups']),2)
        self.assertTrue(all(not g['unled_clear'] and g['edges'] for g in report['groups']))
        self.assertTrue(all(p.rotation==0 for p in placed))

    def test_isolated_inner_state_label_outside_region_still_requires_leader(self):
        _,(_,placed,missing,report,_)=self._groups([20,80])
        self.assertFalse(missing)
        self.assertTrue(all(not g['unled_clear'] and g['edges'] for g in report['groups']))
        self.assertTrue(all(p.rotation==0 for p in placed))

    def test_slender_hole_can_exit_at_nearest_clear_side_not_only_quarter_stations(self):
        hole=cad.box(40,30,41,70)
        geometry=cad.Polygon(cad.box(0,0,100,100).exterior.coords,[hole.exterior.coords])
        member={'key':'owner:None:0','part':0,'ring':1,'representative_point':(40.5,32),
            'contact_geometry':cad.mapping(hole.boundary)}
        scene=_routing_scene([member],[geometry.boundary.buffer(.15)],[],[],geometry,[],{},1,.4)
        ports=scene[0][member['key']][3]
        self.assertTrue(any(abs(y-32)<1e-7 and abs(x-40.5)>=.49 for x,y in ports))

    def test_interior_target_avoids_printed_blocker_without_leaving_actual_region(self):
        area=cad.box(0,0,20,4)
        center=cad.polylabel(area,tolerance=.05)
        blocker=center.buffer(2)
        point=_interior_point(area,blocker,1)
        self.assertTrue(area.contains(point))
        self.assertFalse(blocker.intersects(point))
        self.assertTrue(center.equals(_interior_point(area,cad.Polygon(),1)))

    def test_wide_buffer_of_a_small_concave_closed_hole_cannot_erase_its_target_region(self):
        origin=(35467582.5989,3184657.6198)
        relative=[(6.3599,9.8207),(3.82,6.9705),(2.6999,7.9707),(0,4.9504),(5.5602,0),
            (15.9701,11.6905),(10.4798,16.5911),(7.9508,13.8061),(5.2399,10.8208)]
        hole=cad.Polygon([(x+origin[0],y+origin[1]) for x,y in relative])
        shell=cad.box(origin[0]-200,origin[1]-200,origin[0]+200,origin[1]+200)
        geometry=cad.Polygon(shell.exterior.coords,[hole.exterior.coords])
        context=cad.build_neighbor_context(geometry,[],shell.buffer(300),240,.01)
        targets=[r['geometry'] for r in context['uncovered_regions'] if r['ring']==1]
        self.assertTrue(targets)
        self.assertAlmostEqual(cad.unary_union(targets).intersection(hole).area,hole.area,places=5)

    def test_actual_branch_readback_rejects_untracked_cross_map_stroke(self):
        geometry,(_,placed,missing,report,edges)=self._groups([40,46])
        settings=profile()
        document=cad.new_document(settings)
        for edge in edges: document.modelspace().add_lwpolyline(list(edge.coords),dxfattribs={'layer':'OWNER_BRANCH'})
        layout={'scale':1000,'owner_groups':report,'unplaced':missing,'placements':[
            {'key':p.key,'text':p.text,'box':list(p.box.exterior.coords),'leader':None} for p in placed]}
        inputs={'bounds':cad.mapping(cad.box(-10,-10,110,110)),
            'clearance':settings['drawing']['clearance_mm'],'obstacles':[cad.mapping(geometry.boundary.buffer(.15))]}
        self.assertEqual(inspect_owner_branches(document,layout,inputs,geometry,[],settings,{}),[])
        document.modelspace().add_lwpolyline([(0,0),(100,100)],dxfattribs={'layer':'OWNER_BRANCH'})
        errors=inspect_owner_branches(document,layout,inputs,geometry,[],settings,{})
        self.assertTrue(any('untracked' in e['reason'] for e in errors))

    def test_rare_junction_exception_does_not_shrink_ordinary_J_or_add_leaders(self):
        settings=profile()
        requests=[LabelRequest('point:J1','J1',(0,0),2.24,2,150,max_distance=6,
            allow_leader=False,no_leader_distance=6,critical=True,position_step=.35),
            LabelRequest('point:J2','J2',(10,0),2.24,2,100,max_distance=6,
            allow_leader=False,no_leader_distance=6,position_step=.35)]
        specs={r.key:{'height':1.6,'style':'LATIN'} for r in requests}
        obstacles=[cad.box(-20,1.5,30,20),cad.box(-20,-20,30,-1.5)]
        missing=[{'key':r.key,'required':True} for r in requests]
        updated,placed,failed,exceptions=cad.retry_junction_labels(requests,specs,[],missing,
            obstacles,[],cad.box(-20,-20,30,20),1,settings)
        self.assertEqual([e['key'] for e in exceptions],['point:J1'])
        self.assertTrue(any(p.key=='point:J1' for p in placed))
        self.assertEqual(specs['point:J2']['height'],1.6)
        self.assertTrue(all(p.leader is None and math.dist(p.center,next(r.anchor for r in updated if r.key==p.key))<=6 for p in placed))

    def test_junction_font_exceptions_require_the_explicit_profile_switch(self):
        settings=profile()
        settings['drawing']['allow_junction_font_exceptions']=False
        request=LabelRequest('point:J1','J1',(0,0),2.24,2,150,critical=True)
        missing=[{'key':request.key}]
        result=cad.retry_junction_labels([request],{request.key:{'height':1.6}},[],missing,
            [],[],cad.box(-10,-10,10,10),1,settings)
        self.assertEqual(result[2],missing)
        self.assertFalse(result[3])

    def test_independent_junction_inventory_uses_actual_source_parcels(self):
        geometry=cad.box(0,0,20,20)
        features=[{'oid':0,'geometry':geometry},{'oid':1,'geometry':cad.box(0,20,8,30)},
                  {'oid':2,'geometry':cad.box(8,20,20,30)}]
        actual=source_junctions(geometry,features,0,.01)
        self.assertEqual(len(actual),1)
        self.assertEqual(actual[0]['anchor'],(8,20))
        self.assertEqual(actual[0]['neighbor_oids'],[1,2])


if __name__=='__main__': unittest.main()
