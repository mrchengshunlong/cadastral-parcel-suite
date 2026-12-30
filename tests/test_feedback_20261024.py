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
import shp_to_dxf as cad
from neighbors import build_neighbor_context
from shapely.geometry import Polygon,box


class Feedback20261024Tests(unittest.TestCase):
    def test_confirmed_rounding_overlap_keeps_actual_neighbor_name_target(self):
        main=box(0,0,100,100)
        neighbor=Polygon([(0,99.999),(100,99.999),(100,150),(0,150)])
        before=neighbor.wkb
        result=build_neighbor_context(main,[{'oid':1,'geometry':neighbor,'attributes':{'QLRMC':'甲村组'}}],
            box(-30,-30,130,170),40,adjacency_tolerance=.02)
        self.assertTrue(any(c['oid']==1 and c['confirmed'] for c in result['contacts']))
        self.assertTrue(any(r['oid']==1 for r in result['label_regions']))
        self.assertEqual(before,neighbor.wkb)

    def test_failed_audit_keeps_real_editable_dxf_and_issue_record(self):
        root=Path(__file__).resolve().parents[1]
        main={'oid':0,'geometry':box(0,0,100,100),'attributes':{'ZDTYBM':'TEST','QLRMC':'甲村','SCMJ':10000}}
        data=SimpleNamespace(by_oid={0:main},path=Path('input.shp'),crs={'wkt':'test'},
            require_valid_adjoiners=lambda *args:None,neighbors_in_frame=lambda frame:[main])
        source={'path':'input.shp','fields':{'parcel_id':'ZDTYBM','owner':'QLRMC','area':'SCMJ'}}
        with tempfile.TemporaryDirectory() as temporary:
            output=Path(temporary)
            for name in ('记录','日志'):(output/name).mkdir()
            config={'output':temporary,'sources':[source],'template':str(root/'data/模板.dxf'),
                'previews':False,'source_hashes':[{}]}
            with patch.object(batch_engine,'_CONFIG',config),patch.object(batch_engine,'_STOP',threading.Event()),\
                 patch.object(batch_engine,'_dataset',return_value=data),\
                 patch.object(batch_engine,'_audit',side_effect=ValueError('injected failed audit')):
                result=batch_engine._run_case({'number':1,'source_index':0,'oid':0,'source':'input.shp',
                    'parcel_id':'TEST','stem':'test','fingerprint':'test'})
            self.assertEqual(result['status'],'failed',result)
            self.assertTrue(result.get('draft_saved'),result)
            self.assertTrue((output/'test.问题说明.txt').exists())
            doc=cad.ezdxf.readfile(output/'test.dxf')
            self.assertEqual(doc.layers.get('DRAFT_NOTE').dxf.color,1)
            self.assertEqual(cad.verify_geometry(doc,[main])['max_coordinate_error_m'],0)
            self.assertTrue(list(doc.modelspace().query('TEXT[layer=="DRAFT_NOTE"]')))
            payload=json.loads((output/'记录/test.json').read_text(encoding='utf-8'))
            self.assertFalse(payload['audit']['passed'])


if __name__=='__main__':unittest.main()
