import itertools
import sys
import unittest
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'code'))
from point_association import minimum_assignment,check_joint_association


class JointPointAssociationTests(unittest.TestCase):
    def test_a_point_across_the_red_ring_cannot_steal_an_external_label(self):
        from shapely.geometry import box
        anchors={'own':(0,0),'other':(1,4)};centers={'own':(-1,3.8)}
        self.assertFalse(check_joint_association(centers,anchors,{'own'},.1)['valid'])
        self.assertTrue(check_joint_association(centers,anchors,{'own'},.1,box(0,0,1,4).exterior)['valid'])
        self.assertFalse(check_joint_association({'own':(2,3.8)},anchors,{'own'},.1,
            box(0,0,1,4).exterior)['valid'])

    def test_approved_small_ordinary_font_can_free_a_mandatory_j_without_dropping_either(self):
        import shp_to_dxf as cad
        from labeling import LabelRequest,layout_labels
        from shapely.geometry import box
        from shapely.ops import unary_union
        from point_association import recover_joint_points
        profile=cad.load_profile();geometry=box(0,0,20,4);bounds=box(-10,-10,30,20)
        free=unary_union([box(-2.7,2.2,0,4.2),box(-2.2,4.3,-.2,6.3)])
        ordinary=LabelRequest('point:J1','J1',(0,4),1,1,100,allow_leader=False,
            max_distance=8,no_leader_distance=8,association_group='boundary_points:0:0',
            peripheral_ring=geometry.exterior,allowed_region=bounds.difference(geometry),preferred_centers=((-1.3,3.2),))
        critical=LabelRequest('point:J2','J2',(0,0),1,1,150,allow_leader=False,critical=True,
            max_distance=8,no_leader_distance=8,association_group='boundary_points:0:0',
            peripheral_ring=geometry.exterior,allowed_region=bounds.difference(geometry))
        requests=[cad.point_request_at_font(ordinary,1.6,profile),cad.point_request_at_font(critical,1,profile)]
        specs={ordinary.key:{'height':1.6},critical.key:{'height':1}}
        obstacles=[bounds.difference(free)]
        placed,missing=layout_labels(requests,obstacles,bounds,.1)
        self.assertEqual([f['key'] for f in missing],[critical.key])
        _,labels,failed,changes=recover_joint_points(requests,placed,missing,obstacles,[],geometry,bounds,.1,1,specs,profile)
        self.assertFalse(failed)
        self.assertEqual(len(labels),2)
        self.assertEqual(specs[ordinary.key]['height'],1.4)
        self.assertTrue(specs[ordinary.key]['ordinary_font_exception'])
        self.assertTrue(any(c.get('critical_space_recovery')==critical.key for c in changes))

    def test_one_impossible_j_does_not_cancel_the_neighbor_retry(self):
        from shapely.geometry import box
        from labeling import LabelRequest
        from point_association import recover_joint_points
        geometry=box(0,0,20,4);bounds=box(-10,-10,30,20)
        slot=box(-2,4.3,0,5.7)
        requests=[LabelRequest('point:J1','J1',(0,0),.8,20,150,allow_leader=False,critical=True,
            max_distance=8,no_leader_distance=8,association_group='boundary_points:0:0',
            peripheral_ring=geometry.exterior,allowed_region=bounds.difference(geometry)),
            LabelRequest('point:J2','J2',(0,4),.8,1.2,150,allow_leader=False,critical=True,
            max_distance=8,no_leader_distance=8,association_group='boundary_points:0:0',
            peripheral_ring=geometry.exterior,allowed_region=bounds.difference(geometry))]
        missing=[{'key':r.key,'required':True} for r in requests]
        _,labels,failed,_=recover_joint_points(requests,[],missing,[bounds.difference(slot)],[],geometry,bounds,.1,1)
        self.assertEqual([p.key for p in labels],['point:J2'])
        self.assertEqual([f['key'] for f in failed],['point:J1'])

    def test_dense_recovery_preserves_neighbors_and_checks_the_complete_assignment(self):
        from shapely.geometry import box
        from shapely.ops import unary_union
        from labeling import LabelRequest,layout_labels
        from point_association import recover_joint_points
        geometry=box(0,0,20,4);bounds=box(-10,-10,30,20)
        slots=unary_union([box(-2,2.3,0,3.7),box(-2,4.3,0,5.7)])
        obstacles=[bounds.difference(slots)]
        requests=[LabelRequest('point:J10','J10',(0,4),.8,1.2,100,allow_leader=False,
            max_distance=8,no_leader_distance=8,association_group='boundary_points:0:0',
            peripheral_ring=geometry.exterior,allowed_region=bounds.difference(geometry),preferred_centers=((-1,5),)),
            LabelRequest('point:J11','J11',(0,0),.8,1.2,150,allow_leader=False,critical=True,
            max_distance=8,no_leader_distance=8,association_group='boundary_points:0:0',
            peripheral_ring=geometry.exterior,allowed_region=bounds.difference(geometry))]
        placed,missing=layout_labels(requests,obstacles,bounds,.1)
        self.assertEqual([f['key'] for f in missing],['point:J11'])
        placed[0].center=list(placed[0].center)  # Saved JSON centers are lists.
        updated,labels,failed,changes=recover_joint_points(requests,placed,missing,obstacles,[],geometry,bounds,.1,1)
        self.assertFalse(failed)
        self.assertEqual({p.key for p in labels},{'point:J10','point:J11'})
        self.assertTrue(changes[0]['proof']['valid'])
        self.assertTrue(all(not p.box.intersects(geometry) and p.leader is None for p in labels))
        self.assertEqual([(r.height,r.width) for r in updated],[(.8,1.2),(.8,1.2)])

    def test_assignment_matches_exhaustive_rectangular_search(self):
        random=np.random.default_rng(42)
        for rows,columns in ((1,3),(3,3),(4,5)):
            for _ in range(8):
                cost=random.random((rows,columns))*10
                expected=min(sum(cost[i,column] for i,column in enumerate(columns_))
                    for columns_ in itertools.permutations(range(columns),rows))
                assignment,actual=minimum_assignment(cost)
                self.assertAlmostEqual(actual,expected)
                self.assertEqual(len(set(assignment)),rows)

    def test_visible_neighbor_already_labeled_can_disambiguate_a_dense_j(self):
        anchors={'J10':(0,4),'J11':(0,0)}
        centers={'J10':(-1,5),'J11':(1,3)}
        # J11 alone is closer to J10. Together the actual assignments are
        # clearly shorter than swapping the names.
        result=check_joint_association(centers,anchors,{'J10','J11'},.4)
        self.assertTrue(result['valid'])

    def test_missing_neighbor_and_equal_assignments_are_rejected(self):
        anchors={'J10':(0,4),'J11':(0,0)}
        self.assertFalse(check_joint_association({'J11':(1,3)},anchors,{'J11'},.4)['valid'])
        self.assertFalse(check_joint_association({'J10':(-1,2),'J11':(1,2)},anchors,{'J10','J11'},.4)['valid'])

    def test_forbidden_assignment_is_reported_as_impossible(self):
        assignment,cost=minimum_assignment([[float('inf'),float('inf')]])
        self.assertIsNone(assignment)
        self.assertEqual(cost,float('inf'))


if __name__=='__main__':unittest.main()
