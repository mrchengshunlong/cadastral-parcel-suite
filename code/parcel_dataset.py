"""Read selected DBF fields once and index unchanged source polygons."""
import codecs
import hashlib
import math
from pathlib import Path

import shapefile
from pyproj import CRS
from shapely import force_2d
from shapely.geometry import shape
from shapely.strtree import STRtree
from shapely.validation import explain_validity, make_valid

POLYGON_SHAPE_TYPES = (shapefile.POLYGON, shapefile.POLYGONZ, shapefile.POLYGONM)


def _ensure_2d_polygon(geometry):
    """Flatten PolygonZ / PolygonM geometries to pure 2D polygons."""
    if geometry is None or geometry.is_empty:
        return geometry
    if getattr(geometry, 'has_z', False):
        return force_2d(geometry)
    return geometry


def unchanged_boundary_view(geometry):
    """Accept ring-topology normalization only when every source edge remains.

    This view is used for neighboring-area analysis, never to replace a source
    record or publish an invalid selected parcel as if it had been repaired.
    """
    candidate=make_valid(geometry)
    if (candidate.geom_type!=geometry.geom_type or not candidate.is_valid or candidate.is_empty
            or not math.isclose(candidate.area,geometry.area,rel_tol=1e-12,abs_tol=1e-8)):
        return None
    def vertices(area):
        parts=[area] if area.geom_type=='Polygon' else list(area.geoms)
        return {tuple(xy) for part in parts for ring in [part.exterior,*part.interiors] for xy in ring.coords}
    if vertices(candidate)!=vertices(geometry):return None
    if (geometry.boundary.difference(candidate.boundary).length>1e-8
            or candidate.boundary.difference(geometry.boundary).length>1e-8
            or geometry.boundary.hausdorff_distance(candidate.boundary)>1e-8):return None
    return candidate


def source_encoding(path,override=None):
    path=Path(path)
    cpg=path.with_suffix('.cpg')
    value=override or (cpg.read_text(encoding='utf-8-sig').strip() if cpg.exists() else 'utf-8')
    if value.lower()=='auto':return source_encoding(path)
    if value.isdigit():value='utf-8' if value=='65001' else 'cp'+value
    codecs.lookup(value)
    return value


def inspect_source(path,encoding=None):
    path=Path(path).resolve()
    for suffix in ('.shp','.shx','.dbf','.prj'):
        if not path.with_suffix(suffix).is_file():raise ValueError('缺少配套文件：'+str(path.with_suffix(suffix)))
    codec=source_encoding(path,encoding)
    options=[codec]
    if (not encoding or encoding.lower()=='auto') and not path.with_suffix('.cpg').exists() and codec=='utf-8':
        options.append('gb18030')
    for index,codec in enumerate(options):
        try:
            with shapefile.Reader(str(path),encoding=codec) as reader:
                if reader.shapeType not in POLYGON_SHAPE_TYPES:raise ValueError('需要面状SHP（Polygon/PolygonZ/PolygonM）。')
                fields=[field[0] for field in reader.fields[1:]]
                count=reader.numRecords
                has_z=reader.shapeType in (shapefile.POLYGONZ,shapefile.POLYGONM)
            break
        except UnicodeDecodeError:
            if index==len(options)-1:raise
    candidates={'parcel_id':('ZDTYBM','ZDDM','宗地代码','宗地编号'),
        'owner':('QLRMC','权利人名称','权利人','SYQMC','ZL'),
        'area':('SCMJ','ZDMJ','宗地面积','面积','面积M2')}
    suggested={key:next((name for name in names if name in fields),None) for key,names in candidates.items()}
    suggested.update(village=None,group=None,owner_id=None)
    return {'path':str(path),'fields':fields,'count':count,'encoding':codec,'has_z':has_z,'suggested':suggested}


def source_hashes(path):
    path=Path(path)
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in
            (path.with_suffix(suffix) for suffix in ('.shp','.shx','.dbf','.prj','.cpg')) if p.is_file()}


class ParcelDataset:
    def __init__(self,path,fields,encoding=None):
        self.path=Path(path).resolve()
        self.info=inspect_source(self.path,encoding)
        self.fields=dict(fields)
        needed=sorted({value for value in fields.values() if isinstance(value,str) and value})
        missing=set(needed)-set(self.info['fields'])
        if missing:raise ValueError('选用字段不存在：'+'、'.join(sorted(missing)))
        for extra in ('ZL','TFH','ZDSZD','ZDSZX','ZDSZN','ZDSZB'):
            if extra in self.info['fields'] and extra not in needed:
                needed.append(extra)
        needed.sort()
        if not fields.get('parcel_id'):raise ValueError('请选择宗地代码字段。')
        if not any(fields.get(key) for key in ('owner','village','group')):raise ValueError('请选择权利人或村组字段。')
        text=self.path.with_suffix('.prj').read_text(encoding='utf-8-sig')
        reference=CRS.from_wkt(text)
        if not reference.is_projected or not reference.axis_info or any(
                not math.isclose(axis.unit_conversion_factor,1,abs_tol=1e-10) for axis in reference.axis_info):
            raise ValueError('坐标系必须为已知的米制投影；不会猜测或自动转换坐标系。')
        self.crs={'name':reference.name,'wkt':text,'unit':'metre','encoding':self.info['encoding']}
        self.features=[];self.by_oid={};self.invalid=[];self.invalid_boundaries=[];self.normalized_adjoiners=[]
        # Unused truncated DBF columns are not decoded and cannot corrupt names.
        # Every selected column remains strict; no replacement decoding is used.
        options=[self.info['encoding']]
        if (not encoding or encoding.lower()=='auto') and not self.path.with_suffix('.cpg').exists() and options[0]=='utf-8':
            options.append('gb18030')
        for index,codec in enumerate(options):
          try:
            self.features.clear();self.by_oid.clear();self.invalid.clear();self.invalid_boundaries.clear();self.normalized_adjoiners.clear()
            with shapefile.Reader(str(self.path),encoding=codec) as reader:
                for record in reader.iterShapeRecords(fields=needed):
                    oid=record.record.oid
                    if record.shape.shapeType==shapefile.NULL:
                        self.invalid.append({'oid':oid,'reason':'空几何'});continue
                    geometry=_ensure_2d_polygon(shape(record.shape.__geo_interface__))
                    if geometry.is_empty or geometry.geom_type not in ('Polygon','MultiPolygon') or not geometry.is_valid:
                        issue={'oid':oid,'reason':explain_validity(geometry)}
                        self.invalid.append(issue)
                        if not geometry.is_empty and geometry.geom_type in ('Polygon','MultiPolygon'):
                            view=unchanged_boundary_view(geometry)
                            if view is None:self.invalid_boundaries.append((oid,geometry.boundary))
                            else:
                                self.normalized_adjoiners.append({'oid':oid,'geometry':view,'attributes':record.record.as_dict(),
                                    'analysis_view':'same_vertices_boundary_and_area_ring_topology_only'})
                                issue['neighbor_analysis_view']='same_vertices_boundary_and_area_ring_topology_only'
                        continue
                    feature={'oid':oid,'geometry':geometry,'attributes':record.record.as_dict()}
                    self.features.append(feature);self.by_oid[oid]=feature
            self.info['encoding']=codec;self.crs['encoding']=codec
            break
          except UnicodeDecodeError as error:
            if index==len(options)-1:
                raise ValueError('选用字段解码失败，请核对编码或修复该字段；原数据未改动：'+str(error)) from error
        self.neighbor_features=self.features+self.normalized_adjoiners
        self.tree=STRtree([feature['geometry'] for feature in self.neighbor_features])

    def neighbors_in_frame(self,frame):
        return [self.neighbor_features[int(index)] for index in sorted(self.tree.query(frame))]

    def require_valid_adjoiners(self,geometry,tolerance):
        band=geometry.boundary.buffer(tolerance)
        conflicts=[oid for oid,boundary in self.invalid_boundaries
                   if boundary.intersection(band).length>max(2*tolerance,1e-7)]
        if conflicts:raise ValueError('实际接边的邻宗几何无效，不能据此标为国有土地；请先核对源FID：'+str(conflicts))
