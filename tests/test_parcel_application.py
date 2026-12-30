"""Application data failures must not change FID or silently replace names."""
from pathlib import Path
import sys
import tempfile
import unittest
import json
import hashlib
import threading
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'code'))
import shapefile
import batch_engine
from pyproj import CRS
from batch_engine import parse_oids
from parcel_dataset import ParcelDataset
from shapely.geometry import box


class DatasetTests(unittest.TestCase):
    def test_default_workers_use_twice_physical_cores_minus_one(self):
        for cores,expected in ((1,1),(2,2),(8,14),(16,30),(32,62)):
            with self.subTest(cores=cores),patch.object(batch_engine,'physical_cpu_cores',return_value=cores):
                self.assertEqual(batch_engine.recommended_workers(),expected)

    def test_failed_new_revision_archives_its_tracked_old_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            output=Path(temporary);(output/'记录').mkdir();(output/'日志').mkdir()
            dxf=output/'test.dxf';dxf.write_bytes(b'old tracked output')
            payload={'fingerprint':'old-revision','dxf_sha256':hashlib.sha256(dxf.read_bytes()).hexdigest()}
            (output/'记录/test.json').write_text(json.dumps(payload),encoding='utf-8')
            config={'output':str(output),'sources':[{}]}
            job={'stem':'test','fingerprint':'new-revision','source_index':0}
            with patch.object(batch_engine,'_CONFIG',config),patch.object(batch_engine,'_STOP',threading.Event()),patch.object(batch_engine,'_dataset',side_effect=ValueError('unresolved source')):
                result=batch_engine._run_case(job)
            self.assertEqual(result['status'],'failed')
            self.assertFalse(dxf.exists())
            self.assertTrue((output/'旧版归档/old-revision/test.dxf').exists())

    def test_manually_modified_output_is_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            output=Path(temporary);(output/'记录').mkdir()
            dxf=output/'test.dxf';dxf.write_bytes(b'manual edits')
            payload={'fingerprint':'old','dxf_sha256':hashlib.sha256(b'original').hexdigest()}
            (output/'记录/test.json').write_text(json.dumps(payload),encoding='utf-8')
            with patch.object(batch_engine,'_CONFIG',{'output':str(output)}),patch.object(batch_engine,'_STOP',threading.Event()):
                result=batch_engine._run_case({'stem':'test','fingerprint':'new'})
            self.assertIn('人工修改',result['error'])
            self.assertEqual(dxf.read_bytes(),b'manual edits')
            self.assertFalse((output/'旧版归档').exists())

    def make_source(self,root):
        path=Path(root)/'中文数据.shp'
        with shapefile.Writer(str(path),shapeType=shapefile.POLYGON,encoding='utf-8') as writer:
            writer.field('CODE','C',12);writer.field('OWNER','C',24);writer.field('UNUSED','C',1)
            for index in range(3):
                ring=list(box(index*3,0,index*3+2,2).exterior.coords)[::-1]
                if index==1:ring=[(3,0),(5,2),(3,2),(5,0),(3,0)]
                writer.poly([ring]);writer.record(str(index),'村组','中')
        path.with_suffix('.prj').write_text(CRS.from_epsg(3857).to_wkt(),encoding='utf-8')
        path.with_suffix('.cpg').write_text('UTF-8',encoding='utf-8')
        return path

    def test_selected_fields_decode_strictly_and_preserve_original_fid(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=self.make_source(temporary)
            dataset=ParcelDataset(path,{'parcel_id':'CODE','owner':'OWNER'})
            self.assertEqual(list(dataset.by_oid),[0,2])
            self.assertEqual(dataset.invalid[0]['oid'],1)
            self.assertEqual(dataset.by_oid[2]['attributes']['OWNER'],'村组')
            with self.assertRaisesRegex(ValueError,'选用字段解码失败'):
                ParcelDataset(path,{'parcel_id':'CODE','owner':'UNUSED'})

    def test_fid_range_parser_is_stable(self):
        self.assertEqual(parse_oids('3,1-3，8'),[3,1,2,8])
        self.assertIsNone(parse_oids('全部'))
        for value in ('4-1','-3','0-100001'):
            with self.assertRaises(ValueError):parse_oids(value)


if __name__=='__main__':unittest.main()
