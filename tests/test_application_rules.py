"""Actual failure patterns reported while preparing the desktop application."""
from pathlib import Path
import math
import random
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'code'))
import shp_to_dxf as cad
from labeling import LabelRequest,PlacedLabel,_conflicts,leaders_conflict
from owner_groups import _route,boundary_crossings,consolidate_owner_labels


class ApplicationRulesTests(unittest.TestCase):
    def test_nearest_locked_vertex_does_not_duplicate_one_true_corner_junction(self):
        from control_rules import refine_control_points
        geometry=cad.box(0,0,10,10)
        coordinates=list(geometry.exterior.coords)[:-1]
        points=[{'name':'J'+str(i+1),'xy':xy,'part':0,'ring':0,'role':'outer',
            'vertex_index':i,'source':'trial_thinning',
            'retention_reason':'junction' if xy==(0,10) else 'significant_turn'} for i,xy in enumerate(coordinates)]
        root={'part':0,'ring':0,'anchor':(.003,10),'neighbor_oids':[1,2]}
        refined,report=refine_control_points(points,geometry,[root],1)
        self.assertEqual(len([p for p in refined if p['junction_required']]),1)
        self.assertTrue(any(p['xy']==(.003,10) for p in refined))
        self.assertFalse(any(p['xy']==(0,10) for p in refined))
        self.assertTrue(report['candidate_rings_valid'])

    def test_nearby_sampled_junction_cannot_replace_required_display_root(self):
        from control_rules import complete_junctions
        geometry=cad.box(0,0,10,10)
        context={'contacts':[],
            'junctions':[{'part':0,'ring':0,'anchor':(4.997,10),'neighbor_oids':[1,2],'support_distances_m':[0]}],
            'separator_transitions':[{'part':0,'ring':0,'anchor':(5,10),'neighbor_oids':[1,2],'status':'independent_display_stub'}]}
        points=complete_junctions(geometry,context)
        self.assertEqual(len(points),1)
        self.assertEqual(points[0]['anchor'],(5,10))

    def test_near_coincident_source_branch_is_split_at_internal_root(self):
        from neighbors import complete_boundary_transitions
        main=cad.box(0,0,10,10)
        neighbor={'oid':1,'geometry':cad.box(0,10+1e-9,5,15),'attributes':{}}
        result={'contacts':[{'confirmed':True,'part':0,'ring':0,'relation':'shared_edge',
            'oid':1,'contact_geometry':cad.LineString([(0,10),(5,10)])}], 'separators':[],'junctions':[]}
        complete_boundary_transitions(result,main,[neighbor],cad.box(-5,-5,15,20),3)
        self.assertEqual(len(result['separator_transitions']),2)
        self.assertTrue(all(s['independent_display_stub'] for s in result['separators']))
        self.assertTrue(all(s['geometry'].intersection(main).length<1e-7 for s in result['separators']))

    def test_bbox_acceleration_preserves_exact_collision_decisions(self):
        rng=random.Random(20261022)
        from shapely.affinity import rotate
        for i in range(120):
            labels=[]
            for j in range(2):
                x,y=rng.uniform(-8,8),rng.uniform(-8,8)
                angle=0 if i%3 else 30
                rectangle=rotate(cad.box(x-2,y-1,x+2,y+1),angle,origin=(x,y))
                leader=cad.LineString([(x,y),(x+3,y+2)]) if i%2 else None
                labels.append(PlacedLabel(str(j),'x',(x,y),2,4,angle,rectangle,leader,0))
            a,b=labels;gap=.4
            expected=(a.box.distance(b.box)<=gap or b.leader is not None and a.box.distance(b.leader)<=gap
                or a.leader is not None and a.leader.distance(b.box)<=gap or leaders_conflict(a,b,gap))
            self.assertEqual(_conflicts(a,b,gap),expected)

    def _inner_name(self,name,wide=False):
        profile=cad.load_profile(cad.ROOT/'profiles/j40_trial.json')
        hole=cad.box(35,35,65,65) if wide else cad.box(49,49,51,51)
        geometry=cad.Polygon(cad.box(0,0,100,100).exterior.coords,[hole.exterior.coords])
        request=LabelRequest('owner:1:0',name,(50,50),4,8,110,max_distance=30,
            association_group='boundary_owners:0:1',association_geometry=hole.boundary)
        specs={request.key:{'peripheral':True,'region':{'geometry':hole},'part':0,'ring':1,
            'oid':1,'lines':[name],'height':2.3}}
        result=consolidate_owner_labels([request],specs,[],[],[geometry.boundary.buffer(.15)],geometry,
            [],{},cad.box(-10,-10,110,110),1,profile,lambda t,h:len(t)*h*.65)
        return hole,result

    def test_known_inner_group_outside_small_hole_has_interior_leader(self):
        hole,(_,placed,missing,report,edges)=self._inner_name('第十村民小组')
        self.assertFalse(missing)
        self.assertFalse(hole.covers(placed[0].box))
        self.assertTrue(edges)
        self.assertTrue(hole.contains(cad.Point(edges[0].coords[0])))
        self.assertFalse(report['groups'][0]['unled_clear'])

    def test_large_actual_inner_region_can_contain_whole_unled_name(self):
        hole,(_,placed,missing,report,edges)=self._inner_name('国有土地',True)
        self.assertFalse(missing)
        self.assertTrue(hole.covers(placed[0].box))
        self.assertFalse(edges)
        self.assertTrue(report['groups'][0]['inside_corresponding_region'])

    def test_leader_prefers_fewer_red_intersections_over_shortest_line(self):
        boundary=cad.LineString([(2,-.5),(2,.5)]).union(cad.LineString([(8,-.5),(8,.5)]))
        route=_route((0,0),(10,0),[],set(),boundary,[],[],cad.box(10,-1,12,1),
            cad.box(-5,-5,15,10),1,20,ports=((5,2),))
        self.assertIsNotNone(route)
        self.assertEqual(boundary_crossings(route,boundary),0)
        self.assertGreater(route.length,10)

    def test_divider_turns_away_from_a_nearly_parallel_red_edge(self):
        main=cad.box(0,0,10,10)
        first=cad.Polygon([(0,10),(5,10),(20,10.01),(20,20),(0,20)])
        second=cad.Polygon([(5,10),(10,10),(10,0),(20,0),(20,10.01)])
        neighbors=[{'oid':1,'geometry':first,'attributes':{'QLRMC':'甲组'}},
                   {'oid':2,'geometry':second,'attributes':{'QLRMC':'乙组'}}]
        context=cad.build_neighbor_context(main,neighbors,cad.box(-20,-20,40,40),24,1e-6)
        line=next(s['geometry'] for s in context['separators'] if cad.Point(s['anchor']).distance(cad.Point(5,10))<1e-6)
        self.assertGreater(main.boundary.distance(line.interpolate(.25,normalized=True)),.5)
        self.assertTrue(line.intersection(main).length<1e-7)


if __name__=='__main__':unittest.main()
