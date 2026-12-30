import sys
from pathlib import Path
import unittest
import inspect
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'code'))
from sep_neighbor_harmony import hints_from_placed_labels,refine_azimuths_with_labels,divider_tail_is_readable,TransitionSite
from shapely.geometry import box,LineString
from neighbors import build_neighbor_context
from placement_rules import four_side_regions
from owner_groups import _same_outer_sector,side_label_centers,side_label_region


class IntegratedRevisionTests(unittest.TestCase):
    def test_narrow_tip_uses_one_candidate_but_keeps_source_ring(self):
        import shp_to_dxf as cad
        from control_rules import refine_control_points
        from shapely.geometry import Polygon
        geometry=Polygon([(0,0),(100,0),(100,.2),(60,3),(0,10)])
        original=geometry.wkb
        points,_=cad.make_control_points(geometry,0)
        refined,_=refine_control_points(points,geometry,[],1.8)
        tip=[p for p in refined if p['xy'][0]==100]
        self.assertEqual(len(tip),1)
        self.assertEqual(geometry.wkb,original)

    def test_side_center_does_not_depend_on_contact_segmentation(self):
        from shapely.geometry import MultiLineString
        whole=LineString([(0,0),(100,0)])
        split=MultiLineString([[(0,0),(10,0)],[(10,0),(100,0)]])
        self.assertEqual(side_label_centers(whole,'north',20,6,1),
                         side_label_centers(split,'north',20,6,1))
        self.assertEqual(side_label_centers(split,'north',20,6,1)[0],(50,19))

    def test_wrapped_diagonal_side_projects_to_span_midpoint(self):
        from shapely.geometry import Point
        reference=LineString([(0,0),(100,100),(0,1)])
        center=side_label_centers(reference,'south',20,6,1,reference,Point(20,20))[0]
        self.assertAlmostEqual(center[0],50)
        self.assertAlmostEqual(center[1],31)

    def test_south_fallback_cannot_return_to_north(self):
        contact=LineString([(0,0),(100,0)])
        centers=side_label_centers(contact,'south',20,6,1)
        region=side_label_region(box(-100,-100,200,100),centers,'south',20,6,1)
        self.assertTrue(region.covers(box(40,-25,60,-19)))
        self.assertFalse(region.covers(box(40,10,60,16)))

    def test_preferred_only_has_no_hidden_radial_fallback(self):
        from labeling import LabelRequest,_centers
        request=LabelRequest('a','name',(0,0),2,5,100,preferred_centers=((5,5),),preferred_only=True)
        self.assertEqual(list(_centers(request,.4)),[(5*2**.5,(5,5))])

    def test_uncovered_wraparound_keeps_actual_missing_directions(self):
        main=box(0,0,100,100)
        context=build_neighbor_context(main,[],box(-40,-40,140,140),20)
        regions=four_side_regions(context['uncovered_regions'],context,main)
        self.assertEqual({r['display_direction'] for r in regions},{'east','west','north','south'})
        self.assertTrue(all(r.get('oid') is None for r in regions))

    def test_slender_triangle_can_express_the_real_tip_contact(self):
        from shapely.geometry import Polygon
        for coords in [[(0,0),(100,80),(100,81)],[(0,0),(100,100),(98,100)]]:
            main=Polygon(coords)
            context=build_neighbor_context(main,[],box(-40,-40,140,140),20)
            regions=four_side_regions(context['uncovered_regions'],context,main)
            self.assertEqual({r['display_direction'] for r in regions},{'east','west','north','south'})
            self.assertTrue(all(r['contact_geometry_override'].length>0 for r in regions))

    def test_close_parallel_dividers_need_distal_spacing(self):
        other=LineString([(0,-4),(.1,8)])
        self.assertFalse(divider_tail_is_readable(LineString([(0,0),(0,12)]),[other],1))
        self.assertTrue(divider_tail_is_readable(LineString([(0,0),(6,10)]),[other],1))

    def test_refinement_compares_actual_existing_stroke(self):
        existing=LineString([(0,0),(4,9)])
        checked=[]
        def clear(ray):
            checked.append(ray)
            return True
        site=TransitionSite(0,(0,0),(1,2),(.406,.914),(0,1),existing.length,
                            source_record={'geometry':existing})
        refine_azimuths_with_labels([site],{},LineString([(-20,0),(20,0)]),clear_fn=clear)
        self.assertTrue(checked[0].equals_exact(existing,1e-12))

    def test_local_inner_contact_can_share_without_collapsing_outer_directions(self):
        inner={'part':0,'ring':8,'display_direction':None}
        east={'part':0,'ring':0,'display_direction':'east'}
        north={'part':0,'ring':0,'display_direction':'north'}
        self.assertTrue(_same_outer_sector([inner,east,east]))
        self.assertFalse(_same_outer_sector([inner,east,north]))

    def test_each_cardinal_repeat_has_its_own_contact_sector(self):
        main=box(0,0,100,100)
        neighbor=box(-20,-20,120,120).difference(main)
        context=build_neighbor_context(main,[{'oid':1,'geometry':neighbor,'attributes':{}}],box(-40,-40,140,140),20)
        regions=four_side_regions(context['label_regions'],context,main)
        self.assertEqual({r['display_direction'] for r in regions},{'east','west','north','south'})
        centers={r['display_direction']:r['contact_geometry_override'].centroid for r in regions}
        self.assertGreater(centers['east'].x,centers['west'].x)
        self.assertGreater(centers['north'].y,centers['south'].y)

    def test_harmony_uses_nearby_label_of_same_actual_neighbor(self):
        labels={1:[{'center':(100,100),'name':'same'},{'center':(1,1),'name':'same'}],
                None:[{'center':(2,1),'name':'state'}]}
        left,right=hints_from_placed_labels((1,None),labels,anchor=(0,0))
        self.assertEqual(left.center,(1,1));self.assertEqual(right.center,(2,1))

    def test_harmony_keeps_full_length_by_default(self):
        self.assertEqual(inspect.signature(refine_azimuths_with_labels).parameters['length_factors'].default,(1.0,))


if __name__=='__main__':unittest.main()
