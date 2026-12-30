"""Real failure patterns found after the first batch-feedback release."""
import sys
from pathlib import Path
import unittest
import json
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'code'))
from parcel_dataset import unchanged_boundary_view
from neighbors import build_neighbor_context
from shapely.geometry import Polygon,box,Point,GeometryCollection,LineString,MultiPolygon


class RemainingFailureTests(unittest.TestCase):
    def test_late_owner_retry_restores_normal_font_and_preserves_j_positions(self):
        import shp_to_dxf as cad
        from labeling import LabelRequest,PlacedLabel
        profile=cad.load_profile(Path(__file__).resolve().parents[1]/'profiles/j40_trial.json')
        geometry=box(0,0,20,20);bounds=box(-30,-30,50,50);name='甲村第一村民小组农民集体'
        lines=cad.wrap_owner_name(name,8);height=1.2*(1.5*len(lines)+.2)
        width=max(cad.font_width(line,1.2,'CJK',profile) for line in lines)
        owner=LabelRequest('owner:1:0','\n'.join(lines),(10,20),height,width,80,allow_leader=False,
            max_distance=50,no_leader_distance=8,association_group='boundary_owners:0:0',
            association_geometry=LineString([(0,20),(20,20)]),peripheral_ring=geometry.exterior,
            allowed_region=bounds.difference(geometry))
        point=LabelRequest('point:J1','J1',(-10,0),1,1,100,allow_leader=False)
        placed=[PlacedLabel(owner.key,owner.text,(10,35),height,width,0,
            box(10-width/2,35-height/2,10+width/2,35+height/2),None,15),
            PlacedLabel(point.key,point.text,(-10,0),1,1,0,box(-10.5,-.5,-9.5,.5),None,0)]
        specs={owner.key:{'height':1.2,'lines':lines,'peripheral':True,'part':0,'ring':0,'oid':1,
            'region':{'geometry':box(0,20,20,50)},'exterior_allowed':bounds.difference(geometry)},
            point.key:{'peripheral':True,'height':1,'lines':['J1']}}
        groups={'groups':[{'key':owner.key,'members':[owner.key],'edges':[],'unled_clear':True}],
            'targets':[{'key':owner.key}]}
        before=geometry.wkb
        requests,labels,branches,changes=cad.restore_single_owner_sizes([owner,point],specs,placed,
            [geometry.boundary.buffer(.15)],geometry,[],{},bounds,1,profile,groups,
            [{'oid':1,'geometry':box(0,20,20,50),'attributes':{'QLRMC':name}}])
        self.assertTrue(changes)
        self.assertEqual(specs[owner.key]['height'],profile['drawing']['owner_text_mm'])
        self.assertEqual(next(p.center for p in labels if p.key==point.key),(-10,0))
        self.assertEqual(geometry.wkb,before)

    def test_separator_consistency_retry_does_not_miss_a_late_legal_choice(self):
        import numpy as np
        from neighbors import _consistent_separator_assignment
        matrix=np.zeros((1001,1001),dtype=bool);matrix[-1,-1]=True
        graph={0:{1},1:{0}}
        chosen=_consistent_separator_assignment({0,1},{0:1001,1:1001},graph,
            lambda first,second:matrix if first==0 else matrix.T,[2])
        self.assertEqual(chosen,{0:1000,1:1000})
        unequal=np.asarray([[False,True],[True,False]])
        graph={0:{1,2},1:{0,2},2:{0,1}}
        self.assertIsNone(_consistent_separator_assignment({0,1,2},{0:2,1:2,2:2},graph,
            lambda first,second:unequal,[20]))

    def test_group_suffix_display_match_keeps_source_contacts_and_names(self):
        name='甲村第一村民小组'
        neighbors=[{'oid':1,'geometry':box(0,100,50,120),'attributes':{'QLRMC':name}},
            {'oid':2,'geometry':box(50,100,100,120),'attributes':{'QLRMC':'乙村第二村民小组'}},
            {'oid':3,'geometry':box(0,120,100,250),'attributes':{'QLRMC':name+'农民集体'}}]
        original=[(n['geometry'].wkb,n['attributes']['QLRMC']) for n in neighbors]
        context=build_neighbor_context(box(0,0,100,100),neighbors,box(-100,-50,200,250),60,adjacency_tolerance=.02)
        self.assertEqual(len(context['separator_transitions']),3)
        middle=next(s for s in context['separators'] if Point(s['anchor']).distance(Point(50,100))<1e-7)
        self.assertTrue(middle['geometry'].relate_pattern(neighbors[2]['geometry'],'T********'))
        self.assertEqual(middle['display_owner_aliases'][0]['oid'],3)
        self.assertEqual(original,[(n['geometry'].wkb,n['attributes']['QLRMC']) for n in neighbors])

    def test_a_point_hidden_behind_the_red_ring_does_not_steal_a_j_label(self):
        import shp_to_dxf as cad
        from labeling import LabelRequest,near_anchor_association_valid,LayoutContext,_candidates
        data=json.loads((Path(__file__).parent/'fixtures/occluded_J_1343.json').read_text(encoding='utf-8'))
        polygon=cad.shape(data['polygon']);height,width=data['height'],data['width'];x,y=data['center']
        rectangle=box(x-width/2,y-height/2,x+width/2,y+height/2)
        request=LabelRequest('point:J58','J58',(0,0),height,width,100,allow_leader=False,
            no_leader_distance=8,max_distance=8,association_group='boundary_points:0:0',
            peripheral_ring=polygon.exterior,allowed_region=box(-10,-10,10,10).difference(polygon),
            preferred_centers=((x,y),),preferred_only=True)
        self.assertTrue(near_anchor_association_valid(rectangle,request,data['peers'],.4))
        context=LayoutContext([],.4)
        self.assertTrue(list(_candidates(request,context.tree,context.buffered,box(-10,-10,10,10),.4,data['peers'])))

    def test_microscopic_contact_overlap_does_not_make_two_state_land_roots(self):
        context=build_neighbor_context(box(0,0,100,100),[
            {'oid':1,'geometry':box(0,100,50,120),'attributes':{'QLRMC':'a'}},
            {'oid':2,'geometry':box(49.99997,100,100,120),'attributes':{'QLRMC':'b'}}],
            box(-30,-30,130,130),3,adjacency_tolerance=.02)
        self.assertEqual(len(context['separator_transitions']),3)
        junction=next(r for r in context['separator_transitions'] if 1 in r['neighbor_oids'] and 2 in r['neighbor_oids'])
        self.assertAlmostEqual(junction['anchor'][0],50)

    def test_measured_display_branch_is_stitched_to_exact_retained_j_root(self):
        from neighbors import complete_boundary_transitions
        main=box(0,0,100,100)
        neighbors=[{'oid':1,'geometry':box(0,100,50,200),'attributes':{'QLRMC':'a'}},
            {'oid':2,'geometry':box(50,100,100,200),'attributes':{'QLRMC':'b'}}]
        context={'contacts':[{'oid':oid,'part':0,'ring':0,'confirmed':True,'relation':'shared_edge',
            'contact_geometry':LineString([(start,100),(end,100)])} for oid,start,end in ((1,0,50),(2,50,100))],
            'separators':[{'geometry':LineString([(50.00003,100.00003),(50,110),(55,120)]),
                'neighbor_oids':[1,2],'anchor':(50,100),'kind':'shared_separator'}],
            'junctions':[],'diagnostics':[]}
        complete_boundary_transitions(context,main,neighbors,box(-30,-30,130,230),12,.02)
        for line in context['separators']:
            self.assertLess(Point(line['geometry'].coords[0]).distance(Point(line['anchor'])),1e-7)

    def test_point_envelope_contains_actual_dxf_glyphs_without_changing_font(self):
        import shp_to_dxf as cad
        from ezdxf.addons import text2path
        from ezdxf.path import bbox
        profile=cad.load_profile()
        doc=cad.new_document(profile)
        for name in ('J1','J9','J11','J55','J100','J999'):
            cad.add_text(doc.modelspace(),name,(12,34),1.6,'POINT_LABEL','LATIN')
            entity=list(doc.modelspace().query('TEXT'))[-1]
            ink=bbox(text2path.make_paths_from_entity(entity),fast=False)
            height,width=cad.point_text_envelope(name,1.6,profile)
            envelope=box(12-width/2,34-height/2,12+width/2,34+height/2)
            self.assertTrue(envelope.covers(box(ink.extmin.x,ink.extmin.y,ink.extmax.x,ink.extmax.y)))
            self.assertEqual(entity.dxf.height,1.6)
            self.assertLess(height,1.6*1.4)

    def test_precise_j_envelope_uses_a_slot_which_the_old_padding_rejected(self):
        import shp_to_dxf as cad
        from labeling import LabelRequest,layout_labels
        from dataclasses import replace
        original=LabelRequest('point:J1','J1',(0,0),1.4,cad.font_width('J1',1,'LATIN'),100,
            allow_leader=False,no_leader_distance=6,preferred_centers=((0,.95),),preferred_only=True,
            peripheral_ring=box(-10,-10,10,0).exterior,allowed_region=box(-10,0,10,10))
        obstacles=[LineString([(-10,0),(10,0)])]
        self.assertFalse(layout_labels([original],obstacles,box(-10,-10,10,10),.4)[0])
        precise=cad.point_request_at_font(original,1,cad.load_profile())
        labels,missing=layout_labels([precise],obstacles,box(-10,-10,10,10),.4)
        self.assertFalse(missing)
        self.assertEqual(labels[0].center,(0,.95))

    def test_dxf_divider_endpoint_order_does_not_create_a_false_failure(self):
        import shp_to_dxf as cad
        from batch_engine import _audit
        from settings import SEPARATOR_LINEWEIGHT
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/'reversed.dxf';geometry=box(0,0,10,10)
            doc=cad.new_document();model=doc.modelspace()
            cad.write_rings(model,geometry,'PARCEL_BOUNDARY',0)
            cad.add_text(model,'J1',(-2,-2),1,'POINT_LABEL','LATIN')
            model.add_circle((0,0),.2,dxfattribs={'layer':'JZD'})
            model.add_lwpolyline([(-3,0),(0,0)],dxfattribs={'layer':'SCHEMATIC_SEPARATOR','lineweight':SEPARATOR_LINEWEIGHT})
            cad.configure_plot_layout(doc,box(-30,-30,30,30),1000,cad.load_profile())
            doc.saveas(path)
            envelope_height,envelope_width=cad.point_text_envelope('J1',1)
            layout={'scale':1000,'placements':[{'key':'point:J1','text':'J1','center':(-2,-2),
                'text_height_mm':1,'box':list(box(-2-envelope_width/2,-2-envelope_height/2,
                    -2+envelope_width/2,-2+envelope_height/2).exterior.coords)}],
                'owner_groups':{'groups':[],'targets':[]}}
            result=_audit(path,{'oid':0,'geometry':geometry},[{'name':'J1','xy':(0,0),'part':0,'ring':0,'junction_required':True}],
                {'separator_transitions':[{'anchor':(0,0)}]},layout)
            self.assertEqual(len(result['transitions']),1)

    def test_source_precision_support_vertices_are_not_extra_mandatory_junctions(self):
        from geometry_codec import restore_geometry
        from control_rules import complete_junctions
        from shapely.geometry import shape
        fixture=json.loads((Path(__file__).parent/'fixtures/false_junction_769.json').read_text(encoding='utf-8'))
        context={key:[{k:restore_geometry(v) for k,v in row.items()} for row in rows]
            for key,rows in fixture['context'].items()}
        junctions=complete_junctions(shape(fixture['geometry']),context,.02)
        self.assertEqual(len(junctions),5)
        actual=(35480549.6418,3189527.3903)
        self.assertTrue(any(Point(j['anchor']).distance(Point(actual))<1e-7 for j in junctions))
        false=(35480548.674002916,3189544.230713138)
        self.assertFalse(any(Point(j['anchor']).distance(Point(false))<1e-7 for j in junctions))

    def test_precision_continuity_does_not_erase_a_real_narrow_third_parcel(self):
        main=box(0,0,100,100)
        outer=MultiPolygon([box(0,100,50,120),box(50.01,100,100,120)])
        narrow=box(50,100,50.01,120)
        context=build_neighbor_context(main,[{'oid':1,'geometry':outer,'attributes':{'QLRMC':'one'}},
            {'oid':2,'geometry':narrow,'attributes':{'QLRMC':'two'}}],box(-30,-30,130,130),3,
            adjacency_tolerance=.02)
        roots=context['separator_transitions']
        self.assertEqual(len(roots),4)
        self.assertTrue(any(Point(r['anchor']).distance(Point(50,100))<1e-7 for r in roots))
        self.assertTrue(any(Point(r['anchor']).distance(Point(50.01,100))<1e-7 for r in roots))
        self.assertTrue(any(c['oid']==2 and c['confirmed'] for c in context['contacts']))

    def test_rounding_overlap_with_long_covered_boundary_is_not_point_touch(self):
        main=box(0,0,100,100)
        adjacent=Polygon([(0,99.99986),(100,99.99986),(100,120),(0,120)])
        before=(main.wkb,adjacent.wkb)
        context=build_neighbor_context(main,[{'oid':1,'geometry':adjacent,'attributes':{'QLRMC':'one'}}],
            box(-30,-30,130,130),20,adjacency_tolerance=.02)
        contact=next(c for c in context['contacts'] if c['oid']==1)
        self.assertEqual(contact['relation'],'shared_edge')
        self.assertTrue(contact['confirmed'])
        self.assertAlmostEqual(contact['contact_length'],100,delta=.001)
        self.assertEqual(len(context['separator_transitions']),2)
        self.assertEqual({tuple(r['anchor']) for r in context['separator_transitions']},{(0,100),(100,100)})
        self.assertEqual(before,(main.wkb,adjacent.wkb))

    def test_line_only_overlay_uses_the_source_polygon_for_polylabel(self):
        from shp_to_dxf import owner_region_component
        from shapely.ops import polylabel
        source=box(0,0,10,10)
        overlay=GeometryCollection([LineString([(0,0),(10,0)]),LineString([(0,0),(0,10)])])
        component=owner_region_component(overlay,source)
        self.assertTrue(source.contains(polylabel(component,tolerance=.1)))
        polygon=box(1,1,2,2)
        self.assertTrue(owner_region_component(GeometryCollection([overlay,polygon]),source).equals(polygon))

    def test_touching_ring_normalization_preserves_all_edges_and_vertices(self):
        source=Polygon([(0,0),(10,0),(10,10),(5,10),(6,8),(4,8),(5,10),(0,10)])
        self.assertFalse(source.is_valid)
        before=source.wkb
        view=unchanged_boundary_view(source)
        self.assertIsNotNone(view)
        self.assertTrue(view.is_valid)
        self.assertEqual(source.boundary.difference(view.boundary).length,0)
        self.assertEqual(view.boundary.difference(source.boundary).length,0)
        self.assertAlmostEqual(view.area,source.area)
        self.assertEqual(source.wkb,before)

    def test_crossing_area_or_collapsed_edges_are_not_accepted_as_safe_views(self):
        bowtie=Polygon([(0,0),(10,10),(0,10),(10,0)])
        spike=Polygon([(0,0),(10,0),(10,10),(5,10),(5,5),(5,10),(0,10)])
        self.assertIsNone(unchanged_boundary_view(bowtie))
        self.assertIsNone(unchanged_boundary_view(spike))

    def test_existing_true_contact_stays_continuous_across_rounded_centimetre_offsets(self):
        main=box(0,0,100,100)
        adjacent=Polygon([(0,100),(20,100),(40,100.0106),(60,100),
            (80,100.0106),(100,100),(100,120),(0,120)])
        before=(main.wkb,adjacent.wkb)
        context=build_neighbor_context(main,[{'oid':1,'geometry':adjacent,'attributes':{'QLRMC':'one'}}],
            box(-30,-30,130,130),20,adjacency_tolerance=.02)
        roots=context['separator_transitions']
        self.assertEqual(len(roots),2)
        self.assertTrue(all(min(Point(r['anchor']).distance(Point(x,100)) for x in (0,100))<1e-7 for r in roots))
        self.assertEqual(before,(main.wkb,adjacent.wkb))

    def test_two_centimetre_analysis_does_not_promote_a_pure_near_edge(self):
        adjacent=box(0,100.0106,100,120)
        context=build_neighbor_context(box(0,0,100,100),
            [{'oid':1,'geometry':adjacent,'attributes':{'QLRMC':'one'}}],
            box(-30,-30,130,130),20,adjacency_tolerance=.02)
        self.assertFalse(any(c['confirmed'] for c in context['contacts']))
        self.assertFalse(context['label_regions'])


if __name__=='__main__':unittest.main()
